"""Controllo di produzione: sito finto locale, nessuna rete esterna."""
import contextlib
import io
import json
import socket
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import support  # noqa: F401

import production_check


@contextlib.contextmanager
def fake_site(**flags):
    """Avvia il sito di prova e ripristina i flag alla fine."""
    site = production_check._Site
    keys = ("missing_tag", "broken_sitemap", "robots_missing", "outside_url")
    old = {key: getattr(site, key) for key in keys}
    for key, value in flags.items():
        setattr(site, key, value)
    server = ThreadingHTTPServer(("127.0.0.1", 0), site)
    base = f"http://127.0.0.1:{server.server_port}"
    site.base = base
    site.seen = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield base
    finally:
        server.shutdown()
        server.server_close()
        for key, value in old.items():
            setattr(site, key, value)
        site.outside_url = ""


def write_config(tmp, base):
    path = Path(tmp) / "config.json"
    path.write_text(
        json.dumps({"base_url": base, "verification": {"google": production_check._Site.token}}),
        encoding="utf-8",
    )
    return path


class ProductionCheckTests(unittest.TestCase):
    def test_self_test_passes(self):
        self.assertEqual(production_check.self_test(), 0)

    def test_missing_config_fails_before_any_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = production_check.check(config_path=Path(tmp) / "assente.json")
        self.assertFalse(report["ok"])
        self.assertEqual(report["checks"], [{
            "name": "base_url",
            "ok": False,
            "detail": "manca base_url in site/config.json o --base-url",
        }])

    def test_invalid_config_is_treated_as_missing(self):
        with fake_site() as base, tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text("{non-json", encoding="utf-8")
            report = production_check.check(base, config_path=path)
        self.assertFalse(report["ok"])
        google = next(item for item in report["checks"] if item["name"] == "google-site-verification")
        self.assertIn("token mancante", google["detail"])

    def test_missing_robots_is_a_failure(self):
        with fake_site(robots_missing=True) as base, tempfile.TemporaryDirectory() as tmp:
            report = production_check.check(base, config_path=write_config(tmp, base))
        self.assertFalse(report["ok"])
        robots = next(item for item in report["checks"] if item["name"] == "robots.txt")
        self.assertFalse(robots["ok"])
        self.assertEqual(robots["detail"], "HTTP 404")

    def test_sitemap_url_outside_domain_is_not_fetched(self):
        with fake_site() as base, tempfile.TemporaryDirectory() as tmp:
            port = urlparse(base).port
            production_check._Site.outside_url = f"http://localhost:{port}/evil"
            report = production_check.check(base, config_path=write_config(tmp, base))
            fetched = list(production_check._Site.seen)
        self.assertFalse(report["ok"])
        outside = next(item for item in report["checks"] if item["name"] == "pagina /evil")
        self.assertFalse(outside["ok"])
        self.assertEqual(outside["detail"], "fuori dominio")
        self.assertNotIn("/evil", fetched)

    def test_exit_code_is_zero_on_success_and_one_on_failure(self):
        with fake_site() as base, tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, base)
            argv = ["production_check.py", "--base-url", base, "--config", str(path)]
            with patch("sys.argv", argv), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(production_check.main(), 0)
            self.assertIn("PRODUZIONE OK", out.getvalue())

            with patch("sys.argv", argv + ["--json"]), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(production_check.main(), 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])

            production_check._Site.robots_missing = True
            with patch("sys.argv", argv), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(production_check.main(), 1)
            self.assertIn("PRODUZIONE FALLITA", out.getvalue())

    def test_unknown_page_is_a_404(self):
        with fake_site() as base:
            self.assertEqual(production_check._fetch(base + "/missing")["status"], 404)

    def test_unreachable_host_is_reported_not_raised(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        result = production_check.check(f"http://127.0.0.1:{port}")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["checks"][0]["name"], "home")
        self.assertTrue(result["checks"][0]["detail"].startswith("HTTP 0"), result)


if __name__ == "__main__":
    unittest.main()
