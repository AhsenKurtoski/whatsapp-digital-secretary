"""Canali di invio: WhatsApp Cloud e Telegram veri su server finto, più il fallback.

Il punto è che la segreteria non resti muta se OpenClaw non risponde: il test
dimostra l'ordine dei tentativi, il corpo della richiesta a ciascun fornitore,
la coda quando nessun canale consegna e che la chiave non finisce negli errori.
"""
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import support  # noqa: F401

import channels
import config
import outbound_queue


class _Provider(BaseHTTPRequestHandler):
    seen: list = []
    reply = {"ok": True}

    def log_message(self, *args):
        return

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        type(self).seen.append({
            "path": self.path,
            "authorization": self.headers.get("Authorization") or "",
            "body": json.loads(body.decode("utf-8") or "{}"),
        })
        status, payload = type(self).reply
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class ChannelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Provider)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="channels-test-"))
        self.saved_env = {key: os.environ.get(key) for key in (
            "WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "TELEGRAM_BOT_TOKEN",
            "GINA_GRAPH_BASE", "GINA_TELEGRAM_BASE", "OPENCLAW_CLI",
        )}
        self.saved_base = config.BASE
        self.saved_config = config.DEFAULT_CONFIG_PATH
        config.BASE = self.tmp
        config.DEFAULT_CONFIG_PATH = self.tmp / "config.json"
        config.DEFAULT_CONFIG_PATH.write_text(json.dumps({"channel": "whatsapp_cloud"}), encoding="utf-8")
        os.environ["WHATSAPP_TOKEN"] = "test-token"
        os.environ["WHATSAPP_PHONE_NUMBER_ID"] = "123456"
        os.environ["TELEGRAM_BOT_TOKEN"] = "123:bot"
        os.environ["GINA_GRAPH_BASE"] = self.base_url
        os.environ["GINA_TELEGRAM_BASE"] = self.base_url
        os.environ["OPENCLAW_CLI"] = str(self.tmp / "openclaw-assente")
        _Provider.seen = []
        _Provider.reply = (200, {"messages": [{"id": "wamid.TEST"}]})

    def tearDown(self):
        config.BASE = self.saved_base
        config.DEFAULT_CONFIG_PATH = self.saved_config
        for key, value in self.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_status_reports_configured_channels_and_free_tiers(self):
        report = channels.status()
        self.assertTrue(report["channels"]["whatsapp_cloud"]["configured"])
        self.assertTrue(report["channels"]["telegram"]["configured"])
        self.assertFalse(report["channels"]["openclaw"]["configured"])
        self.assertTrue(report["channels"]["telegram"]["free"])
        self.assertFalse(report["channels"]["openclaw"]["free"])
        self.assertEqual(report["active"], "whatsapp_cloud")

    def test_only_openclaw_configured_rows(self):
        for key in ("WHATSAPP_TOKEN", "TELEGRAM_BOT_TOKEN"):
            os.environ.pop(key, None)
        report = channels.status()
        self.assertFalse(report["channels"]["whatsapp_cloud"]["configured"])
        self.assertFalse(report["channels"]["telegram"]["configured"])
        self.assertEqual(report["active"], "openclaw")

    def test_order_puts_the_preferred_channel_first(self):
        self.assertEqual(channels.order("telegram")[0], "telegram")
        self.assertEqual(channels.order("sconosciuto")[0], "openclaw")
        self.assertEqual(len(channels.order()), 3)

    def test_whatsapp_cloud_request_and_result(self):
        result = channels.send_text("+39 333 111 2222", "Ciao, è pronto il preventivo.", "whatsapp_cloud")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["message_id"], "wamid.TEST")
        sent = _Provider.seen[-1]
        self.assertEqual(sent["path"], "/123456/messages")
        self.assertEqual(sent["authorization"], "Bearer test-token")
        self.assertEqual(sent["body"]["to"], "393331112222")
        self.assertEqual(sent["body"]["text"]["body"], "Ciao, è pronto il preventivo.")
        self.assertEqual(sent["body"]["type"], "text")

    def test_telegram_request_and_result(self):
        _Provider.reply = (200, {"ok": True, "result": {"message_id": 42}})
        result = channels.send_text("999", "Riserva attiva.", "telegram")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["message_id"], "42")
        sent = _Provider.seen[-1]
        self.assertEqual(sent["path"], "/bot123:bot/sendMessage")
        self.assertEqual(sent["body"]["chat_id"], "999")
        # L'anteprima dei link è disattivata: un link non deve sembrare una
        # notizia verificata in una chat di assistenza.
        self.assertTrue(sent["body"]["disable_web_page_preview"])

    def test_provider_error_never_leaks_the_token(self):
        _Provider.reply = (401, {"error": {"message": "Bad token test-token"}})
        result = channels.send_text("+393331112222", "Ciao", "whatsapp_cloud")
        self.assertFalse(result["ok"])
        self.assertNotIn("test-token", result["error"])
        self.assertIn("***", result["error"])

    def test_telegram_error_is_reported(self):
        _Provider.reply = (400, {"ok": False, "description": "chat not found"})
        result = channels.send_text("999", "Ciao", "telegram")
        self.assertFalse(result["ok"])
        self.assertIn("chat not found", result["error"])

    def test_invalid_inputs_are_rejected_before_sending(self):
        for target, body in (("+393331112222", "   "), ("", "ciao"), ("+393331112222", "x" * 5000)):
            with self.assertRaises(ValueError):
                channels.send_text(target, body, "telegram")
        with self.assertRaises(ValueError):
            channels.send_text("+393331112222", "ciao", "canale-inesistente")
        with self.assertRaises(ValueError):
            channels.send_with_fallback("", "ciao")

    def test_missing_credentials_are_an_error_not_a_crash(self):
        os.environ.pop("WHATSAPP_TOKEN", None)
        result = channels.send_text("+393331112222", "Ciao", "whatsapp_cloud")
        self.assertFalse(result["ok"])
        self.assertIn("WHATSAPP_TOKEN", result["error"])
        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        telegram = channels.send_text("999", "Ciao", "telegram")
        self.assertFalse(telegram["ok"])
        self.assertIn("TELEGRAM_BOT_TOKEN", telegram["error"])

    def test_invalid_destination_number_is_refused(self):
        result = channels.send_text("12", "Ciao", "whatsapp_cloud")
        self.assertFalse(result["ok"])
        self.assertIn("non valido", result["error"])

    def test_fallback_delivers_through_the_next_channel(self):
        # OpenClaw non configurato: il primo tentativo è saltato, il secondo
        # consegna. È il caso reale "il gateway non parte".
        _Provider.reply = (200, {"ok": True, "result": {"message_id": 7}})
        result = channels.send_with_fallback(
            "999", "Messaggio di prova.", channels=["openclaw", "telegram"],
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["channel"], "telegram")
        self.assertEqual(result["attempts"][0]["error"], "non configurato")

    def test_total_failure_queues_the_message(self):
        _Provider.reply = (500, {"error": {"message": "giù"}})
        result = channels.send_with_fallback(
            "+393331112222", "Messaggio da non perdere.", channels=["whatsapp_cloud", "telegram"],
        )
        self.assertFalse(result["ok"])
        self.assertTrue(result["queued"])
        self.assertEqual(len(result["attempts"]), 2)
        self.assertEqual(outbound_queue.status()["pending"], 1)
        queued = outbound_queue.pending()[0]
        self.assertEqual(queued["text"], "Messaggio da non perdere.")

    # ── mittente OpenClaw e percorsi d'errore ────────────────────────────────
    def fake_cli(self, script: str) -> Path:
        folder = self.tmp / "bin"
        folder.mkdir(exist_ok=True)
        path = folder / "openclaw"
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)
        return path

    def test_openclaw_sender_uses_the_gateway_cli(self):
        path = self.fake_cli('#!/bin/sh\necho \'{"messageId": "m-1"}\'\nexit 0\n')
        os.environ["OPENCLAW_CLI"] = str(path)
        result = channels.send_text("+393331112222", "Ciao dal gateway.", "openclaw")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["message_id"], "m-1")

    def test_openclaw_failure_is_reported_not_swallowed(self):
        path = self.fake_cli("#!/bin/sh\necho 'gateway giù' >&2\nexit 3\n")
        os.environ["OPENCLAW_CLI"] = str(path)
        result = channels.send_text("+393331112222", "Ciao", "openclaw")
        self.assertFalse(result["ok"])
        self.assertTrue(result["error"])

    def test_unreachable_provider_is_an_error_not_a_crash(self):
        os.environ["GINA_TELEGRAM_BASE"] = "http://127.0.0.1:1"
        result = channels.send_text("999", "Ciao", "telegram")
        self.assertFalse(result["ok"])
        self.assertIn("rete", result["error"])

    def test_active_channel_follows_configuration(self):
        self.assertEqual(channels.active("telegram"), "telegram")
        config.DEFAULT_CONFIG_PATH.write_text(json.dumps({"channel": "telegram"}), encoding="utf-8")
        self.assertEqual(channels.active(), "telegram")

    def test_cli_reports_status_and_send_outcome(self):
        import contextlib
        import io
        import sys as _sys
        from unittest import mock

        _Provider.reply = (200, {"messages": [{"id": "wamid.1"}]})
        out = io.StringIO()
        with mock.patch.object(_sys, "argv", ["channels.py"]), contextlib.redirect_stdout(out):
            self.assertEqual(channels.main(), 0)
        self.assertIn("whatsapp_cloud", out.getvalue())
        with mock.patch.object(_sys, "argv", ["channels.py", "--send", "+393331112222", "Ciao, è pronto il preventivo.", "--json"]):
            self.assertEqual(channels.main(), 0)
        _Provider.reply = (500, {"error": {"message": "giù"}})
        with mock.patch.object(_sys, "argv", ["channels.py", "--send", "+393331112222", "Ciao, è pronto il preventivo.", "--json"]):
            self.assertEqual(channels.main(), 1)


    def test_post_json_reports_an_unreachable_network(self):
        status, data, error = channels._post_json(
            "http://127.0.0.1:1/messages", {"a": 1}, timeout=2
        )
        self.assertEqual(status, 0)
        self.assertEqual(data, {})
        self.assertIn("rete non disponibile", error)

    def test_openclaw_delivery_error_is_reported(self):
        from unittest import mock

        import conversations

        with mock.patch.object(conversations, "deliver", side_effect=RuntimeError("socket chiuso")):
            result = channels.send_text("+393331112222", "Ciao", "openclaw")
        self.assertFalse(result["ok"])
        self.assertIn("socket chiuso", result["error"])

    def test_openclaw_reply_without_identifier_still_counts(self):
        from unittest import mock

        import conversations

        with mock.patch.object(conversations, "deliver", return_value={"ok": True}):
            result = channels.send_text("+393331112222", "Ciao", "openclaw")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message_id"], "")

    def test_missing_credentials_are_declared_per_channel(self):
        for key in ("WHATSAPP_TOKEN", "TELEGRAM_BOT_TOKEN"):
            os.environ.pop(key, None)
        whatsapp = channels.send_text("+393331112222", "Ciao", "whatsapp_cloud")
        telegram = channels.send_text("999", "Ciao", "telegram")
        self.assertFalse(whatsapp["ok"])
        self.assertFalse(telegram["ok"])
        self.assertIn("assent", (whatsapp["error"] + telegram["error"]).lower())
        self.assertFalse(channels.configured("sconosciuto"))

    def test_http_error_with_unreadable_body_is_reported(self):
        import urllib.error
        from unittest import mock

        error = urllib.error.HTTPError(
            "http://127.0.0.1/messages", 502, "bad gateway", {}, io.BytesIO(b"<html>giu</html>")
        )
        with mock.patch.object(channels.urllib.request, "urlopen", side_effect=error):
            status, data, message = channels._post_json("http://127.0.0.1/messages", {"a": 1})
        self.assertEqual(status, 502)
        self.assertEqual(data, {})
        self.assertIn("502", message)

    def test_openclaw_sender_error_is_reported(self):
        from unittest import mock

        import conversations

        path = self.fake_cli("#!/bin/sh\nexit 0\n")
        os.environ["OPENCLAW_CLI"] = str(path)
        with mock.patch.object(conversations, "deliver", side_effect=RuntimeError("gateway muto")):
            result = channels.send_text("+393331112222", "Ciao", "openclaw")
        self.assertFalse(result["ok"])
        self.assertIn("gateway muto", result["error"])


class ChannelCliTests(unittest.TestCase):
    """La CLI chiamata in processo, così i rami di stampa sono misurati."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="channels-cli-"))
        self.saved_base = config.BASE
        self.saved_config = config.DEFAULT_CONFIG_PATH
        config.BASE = self.tmp
        config.DEFAULT_CONFIG_PATH = self.tmp / "config.json"
        config.DEFAULT_CONFIG_PATH.write_text(json.dumps({"channel": "openclaw"}), encoding="utf-8")

    def tearDown(self):
        config.BASE = self.saved_base
        config.DEFAULT_CONFIG_PATH = self.saved_config

    def test_status_and_unknown_channel(self):
        import contextlib
        import io
        import sys as _sys
        from unittest import mock

        out = io.StringIO()
        with mock.patch.object(_sys, "argv", ["channels.py", "--status"]), contextlib.redirect_stdout(out):
            self.assertEqual(channels.main(), 0)
        self.assertIn("whatsapp_cloud", out.getvalue())
        with mock.patch.object(_sys, "argv", ["channels.py", "--send", "+393331112222", "Ciao", "--channel", "sconosciuto"]):
            self.assertEqual(channels.main(), 1)

    def test_sender_input_errors_are_explicit(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "123:bot"
        empty_chat = channels._send_telegram("", "Ciao")
        self.assertFalse(empty_chat["ok"])
        self.assertIn("chat_id", empty_chat["error"])
        os.environ.pop("WHATSAPP_PHONE_NUMBER_ID", None)
        missing_phone = channels._send_whatsapp_cloud("+393331112222", "Ciao")
        self.assertFalse(missing_phone["ok"])
        os.environ["WHATSAPP_TOKEN"] = "test-token"
        os.environ["WHATSAPP_PHONE_NUMBER_ID"] = "123456"
        invalid_number = channels._send_whatsapp_cloud("12", "Ciao")
        self.assertFalse(invalid_number["ok"])
        self.assertIn("non valido", invalid_number["error"])

    def test_queue_failure_does_not_lose_the_error(self):
        from unittest import mock

        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        with mock.patch.object(outbound_queue, "enqueue", side_effect=RuntimeError("disco pieno")):
            report = channels.send_with_fallback("+393331112222", "Ciao", ["telegram"])
        self.assertFalse(report["ok"])
        self.assertFalse(report["queued"])
        self.assertIn("telegram", report["error"])


if __name__ == "__main__":
    unittest.main()
