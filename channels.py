#!/usr/bin/env python3
"""Canali di invio astratti, con fornitori di riserva che funzionano davvero.

Perché esiste: la segreteria parlava con OpenClaw e basta. Se OpenClaw cambia
API, si aggiorna male o non parte, il bot resta muto — e "dipendenza da
OpenClaw" era il rischio dichiarato nel README. Qui l'invio è un contratto
(`send_text`) con tre implementazioni reali:

- **openclaw** — il gateway WhatsApp attuale (`openclaw message send`). È il
  primario perché è l'unico che conosce la sessione WhatsApp già collegata.
- **whatsapp_cloud** — API Cloud di Meta, chiamata HTTP diretta. Ha un livello
  gratuito e non richiede carta di credito; per un numero reale serve la
  verifica business di Meta.
- **telegram** — Bot API, gratuita e senza carta di credito. È il canale di
  riserva che funziona subito: un cliente può essere ricontattato lì se
  WhatsApp non è disponibile, senza pagare nulla.

L'ordine di invio è deterministico e ogni tentativo è riportato. Se nessun
canale consegna, il messaggio va nella coda persistente (`outbound_queue`) e
non viene perso; non viene mai inviato due volte in blocco.

Cosa questo modulo **non** fa: non gestisce la ricezione dei messaggi (webhook
e sessione WhatsApp restano al gateway) e non applica i limiti anti-ban: quelli
vivono in `outbound_safety.py` e vanno chiamati prima di `send_text`.

Uso:
    python3 channels.py --status
    python3 channels.py --send +393331112222 "Ciao, è pronto il preventivo"
    python3 channels.py --self-test
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import urllib.error
import urllib.request

import config

CHANNELS = ("openclaw", "whatsapp_cloud", "telegram")
# Testo massimo accettato dai due fornitori HTTP: oltre, il messaggio viene
# spezzato dal chiamante, non troncato in silenzio qui.
MAX_TEXT = 4096
TIMEOUT = 20.0

NOTES = {
    "openclaw": "gateway WhatsApp collegato (primario): richiede OpenClaw attivo",
    "whatsapp_cloud": "API Cloud di Meta, livello gratuito, nessuna carta; verifica business per i numeri reali",
    "telegram": "Bot API gratuita, nessuna carta di credito: canale di riserva",
}


def _base(name: str, default: str) -> str:
    return str(os.environ.get(name) or default).rstrip("/")


def _graph_base() -> str:
    return _base("GINA_GRAPH_BASE", "https://graph.facebook.com/v21.0")


def _telegram_base() -> str:
    return _base("GINA_TELEGRAM_BASE", "https://api.telegram.org")


def _digits(value) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def _post_json(url: str, payload: dict, headers: dict[str, str] | None = None,
               timeout: float = TIMEOUT) -> tuple[int, dict, str]:
    """POST JSON verso un fornitore. Non solleva: ritorna (stato, dati, errore)."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8",
                 "User-Agent": "Gina-Secretary/1.0", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(200_000)
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                data = {}
            return int(response.status), data if isinstance(data, dict) else {}, ""
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(4000)
            data = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            data = {}
        return int(exc.code), data if isinstance(data, dict) else {}, f"HTTP {exc.code}"
    except Exception as exc:
        return 0, {}, f"rete non disponibile: {str(exc)[:160]}"


def configured(channel: str) -> bool:
    """True se il canale ha credenziali o binari sufficienti, senza fare rete."""
    if channel == "whatsapp_cloud":
        return bool(config.secret("WHATSAPP_TOKEN") and config.secret("WHATSAPP_PHONE_NUMBER_ID"))
    if channel == "telegram":
        return bool(config.secret("TELEGRAM_BOT_TOKEN"))
    if channel == "openclaw":
        # Un percorso esplicito vale solo se esiste davvero: altrimenti
        # l'installazione dichiarerebbe un canale che non può consegnare.
        explicit = str(os.environ.get("OPENCLAW_CLI") or "").strip()
        if explicit:
            return os.path.exists(explicit)
        return bool(shutil.which("openclaw")) or os.path.exists(str(config.openclaw_cli()))
    return False


def status() -> dict:
    """Stato dei canali e canale attivo adesso (nessuna chiamata di rete)."""
    rows = {
        channel: {
            "configured": configured(channel),
            "free": channel in {"whatsapp_cloud", "telegram"},
            "note": NOTES[channel],
        }
        for channel in CHANNELS
    }
    return {"active": active(), "channels": rows}


def order(preferred: str | None = None) -> list[str]:
    """Ordine di tentativo: scelta esplicita, poi il canale configurato, poi i riserva."""
    chosen = str(preferred or config.get("channel", "") or "").strip().lower()
    sequence = [chosen] if chosen in CHANNELS else []
    sequence += [ch for ch in CHANNELS if ch not in sequence]
    return sequence


def active(preferred: str | None = None) -> str:
    """Primo canale configurato nell'ordine di tentativo; `openclaw` se nessuno."""
    for channel in order(preferred):
        if configured(channel):
            return channel
    return "openclaw"


def _send_openclaw(to: str, text: str) -> dict:
    try:
        import conversations
    except Exception as exc:  # modulo non installato: non è un invio riuscito
        return {"ok": False, "error": f"modulo di invio non disponibile: {str(exc)[:120]}"}
    try:
        result = conversations.deliver(to, text)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}
    return {
        "ok": bool(result.get("ok")),
        "message_id": str(result.get("message_id") or ""),
        "error": str(result.get("error") or ""),
    }


def _send_whatsapp_cloud(to: str, text: str) -> dict:
    token = config.secret("WHATSAPP_TOKEN")
    number_id = config.secret("WHATSAPP_PHONE_NUMBER_ID")
    if not (token and number_id):
        return {"ok": False, "error": "WHATSAPP_TOKEN o WHATSAPP_PHONE_NUMBER_ID assenti"}
    target = _digits(to)
    if len(target) < 7:
        return {"ok": False, "error": "numero del destinatario non valido"}
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": target,
        "type": "text",
        "text": {"preview_url": False, "body": text},
    }
    code, data, error = _post_json(
        f"{_graph_base()}/{number_id}/messages", payload,
        {"Authorization": "Bearer " + token},
    )
    if code in {200, 201} and not error:
        messages = data.get("messages") or []
        message_id = str((messages[0] or {}).get("id") or "") if messages else ""
        return {"ok": True, "message_id": message_id, "error": ""}
    # Il messaggio d'errore di Meta non contiene la chiave: si riporta solo il
    # codice e il testo breve, mai l'URL con il numero di telefono.
    detail = ""
    if isinstance(data.get("error"), dict):
        detail = str(data["error"].get("message") or "")[:160]
    # Un fornitore che ripete la chiave nel messaggio d'errore non deve farla
    # finire nei log della dashboard.
    return {"ok": False, "error": (error + (": " + detail if detail else "")).replace(token, "***")[:300]}


def _send_telegram(to: str, text: str) -> dict:
    token = config.secret("TELEGRAM_BOT_TOKEN")
    if not token:
        return {"ok": False, "error": "TELEGRAM_BOT_TOKEN assente"}
    chat_id = str(to or "").strip()
    if not chat_id:
        return {"ok": False, "error": "chat_id del destinatario mancante"}
    code, data, error = _post_json(
        f"{_telegram_base()}/bot{token}/sendMessage",
        {"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
    )
    if code == 200 and data.get("ok"):
        result = data.get("result") or {}
        return {"ok": True, "message_id": str(result.get("message_id") or ""), "error": ""}
    detail = str(data.get("description") or "")[:160]
    return {"ok": False, "error": (error + (": " + detail if detail else "")).replace(token, "***")[:300]}


SENDERS = {
    "openclaw": _send_openclaw,
    "whatsapp_cloud": _send_whatsapp_cloud,
    "telegram": _send_telegram,
}


def send_text(to: str, text: str, channel: str | None = None) -> dict:
    """Invia su un solo canale. Non solleva: ritorna sempre un esito."""
    body = str(text or "").strip()
    if not body:
        raise ValueError("messaggio vuoto: niente da inviare")
    if len(body) > MAX_TEXT:
        raise ValueError(f"messaggio troppo lungo ({len(body)} caratteri, massimo {MAX_TEXT})")
    target = str(to or "").strip()
    if not target:
        raise ValueError("destinatario mancante")
    name = str(channel or "").strip().lower()
    if name not in SENDERS:
        raise ValueError(f"canale sconosciuto: {channel}")
    result = SENDERS[name](target, body)
    return {"channel": name, "ok": bool(result.get("ok")),
            "message_id": str(result.get("message_id") or ""),
            "error": str(result.get("error") or "")[:300]}


def send_with_fallback(to: str, text: str, preferred: str | None = None,
                      channels: list[str] | None = None) -> dict:
    """Prova i canali in ordine e consegna al primo che funziona.

    Se nessuno consegna, il messaggio entra nella coda persistente: un guasto
    totale diventa un ritardo, non un messaggio perso. La coda è già protetta
    contro raffiche e messaggi vecchi.
    """
    body = str(text or "").strip()
    if not body:
        raise ValueError("messaggio vuoto: niente da inviare")
    sequence = [str(item) for item in (channels or order(preferred)) if str(item) in SENDERS]
    attempts: list[dict] = []
    for channel in sequence:
        if not configured(channel):
            attempts.append({"channel": channel, "ok": False, "error": "non configurato"})
            continue
        outcome = send_text(to, body, channel)
        attempts.append(outcome)
        if outcome["ok"]:
            return {"ok": True, "channel": channel, "message_id": outcome["message_id"],
                    "attempts": attempts, "queued": False}
    error = "; ".join(f"{a['channel']}: {a['error']}" for a in attempts)[:300]
    queued = False
    try:
        import outbound_queue

        queued = bool(outbound_queue.enqueue(to, body, error).get("queued"))
    except Exception:
        queued = False
    return {"ok": False, "channel": "", "message_id": "", "attempts": attempts,
            "queued": queued, "error": error or "nessun canale configurato"}


def self_test() -> int:
    """Verifica i fornitori HTTP con server finti locali, più la coda di riserva."""
    import tempfile
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path

    received: list[dict] = []

    class Graph(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            received.append({"path": self.path, "auth": self.headers.get("Authorization") or "",
                             "body": json.loads(body.decode("utf-8") or "{}")})
            if self.path.startswith("/fail"):
                payload = {"error": {"message": "numero non valido"}}
                code = 400
            elif "sendMessage" in self.path:
                payload = {"ok": True, "result": {"message_id": 7}}
                code = 200
            else:
                payload = {"messages": [{"id": "wamid.TEST"}]}
                code = 200
            data = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Graph)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{server.server_port}"
    saved = {key: os.environ.get(key) for key in ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID",
                                                 "TELEGRAM_BOT_TOKEN", "GINA_GRAPH_BASE",
                                                 "GINA_TELEGRAM_BASE", "OPENCLAW_CLI")}
    saved_base = config.BASE
    try:
        with tempfile.TemporaryDirectory(prefix="gina-channels-") as tmp:
            config.BASE = Path(tmp)
            os.environ["WHATSAPP_TOKEN"] = "test-token"
            os.environ["WHATSAPP_PHONE_NUMBER_ID"] = "123456"
            os.environ["TELEGRAM_BOT_TOKEN"] = "test:bot"
            os.environ["GINA_GRAPH_BASE"] = root
            os.environ["GINA_TELEGRAM_BASE"] = root
            os.environ["OPENCLAW_CLI"] = str(Path(tmp) / "openclaw-inesistente")

            report = status()
            if not report["channels"]["whatsapp_cloud"]["configured"] or not report["channels"]["telegram"]["configured"]:
                print(f"CHANNELS SELF-TEST FAIL: configurazione non rilevata {report}", file=sys.stderr)
                return 1
            if report["channels"]["telegram"]["free"] is not True:
                print("CHANNELS SELF-TEST FAIL: Telegram non segnalato come gratuito", file=sys.stderr)
                return 1

            cloud = send_text("+39 333 111 2222", "Ciao, è pronto il preventivo.", "whatsapp_cloud")
            if not cloud["ok"] or cloud["message_id"] != "wamid.TEST":
                print(f"CHANNELS SELF-TEST FAIL: invio Cloud {cloud}", file=sys.stderr)
                return 1
            body = received[-1]["body"]
            if body.get("to") != "393331112222" or body.get("type") != "text":
                print(f"CHANNELS SELF-TEST FAIL: corpo Cloud {body}", file=sys.stderr)
                return 1
            if received[-1]["auth"] != "Bearer test-token":
                print("CHANNELS SELF-TEST FAIL: token non inviato", file=sys.stderr)
                return 1

            telegram = send_text("123456789", "Ciao dal canale di riserva.", "telegram")
            if not telegram["ok"] or telegram["message_id"] != "7":
                print(f"CHANNELS SELF-TEST FAIL: invio Telegram {telegram}", file=sys.stderr)
                return 1
            if not received[-1]["path"].startswith("/bottest:bot/sendMessage"):
                print(f"CHANNELS SELF-TEST FAIL: percorso Telegram {received[-1]['path']}", file=sys.stderr)
                return 1

            # Ordine: il canale preferito viene tentato per primo, poi i riserva.
            if order("telegram")[0] != "telegram" or order("sconosciuto")[0] != "openclaw":
                print(f"CHANNELS SELF-TEST FAIL: ordine {order('telegram')}", file=sys.stderr)
                return 1

            # Fallimento totale: coda persistente, nessun messaggio perso.
            os.environ["GINA_GRAPH_BASE"] = root + "/fail"
            os.environ["GINA_TELEGRAM_BASE"] = root + "/fail"
            outcome = send_with_fallback("+393331112222", "Messaggio da mettere in coda.",
                                         channels=["whatsapp_cloud", "telegram"])
            if outcome["ok"] or not outcome["queued"] or len(outcome["attempts"]) != 2:
                print(f"CHANNELS SELF-TEST FAIL: fallback {outcome}", file=sys.stderr)
                return 1
            import outbound_queue

            if outbound_queue.status()["pending"] != 1:
                print("CHANNELS SELF-TEST FAIL: coda non aggiornata", file=sys.stderr)
                return 1

            for bad in (("+393331112222", "   "), ("", "ciao"), ("+393331112222", "x" * 5000)):
                try:
                    send_text(bad[0], bad[1], "telegram")
                except ValueError:
                    continue
                print(f"CHANNELS SELF-TEST FAIL: input invalido accettato {bad}", file=sys.stderr)
                return 1
    finally:
        config.BASE = saved_base
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        server.shutdown()
        server.server_close()
    print("CHANNELS SELF-TEST OK: Cloud e Telegram reali su server finto, fallback in coda")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Canali di invio e fallback")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--send", nargs=2, metavar=("DESTINATARIO", "TESTO"))
    parser.add_argument("--channel", default="")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.send:
        report = send_with_fallback(args.send[0], args.send[1], args.channel or None)
        print(json.dumps(report, ensure_ascii=False, indent=2)
              if args.json else ("inviato su " + report["channel"] if report["ok"]
                                 else "non inviato" + (" (in coda)" if report["queued"] else "")))
        return 0 if report["ok"] else 1
    print(json.dumps(status(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
