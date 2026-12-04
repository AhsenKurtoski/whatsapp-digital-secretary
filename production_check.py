#!/usr/bin/env python3
"""Controllo di produzione del sito pubblico, in un comando solo.

Verifica la build realmente pubblicata: home, tag Google Search Console,
canonical, header di sicurezza, robots, sitemap (ogni URL), llms.txt,
security.txt e risposta a Googlebot. Non modifica niente.

Uso:
    python3 production_check.py                 # legge site/config.json
    python3 production_check.py --json
    python3 production_check.py --base-url https://esempio.it
    python3 production_check.py --self-test     # server locale, nessuna rete
"""
from __future__ import annotations

import argparse
import json
import re
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "site" / "config.json"
TIMEOUT = 20
UA = "Mozilla/5.0 (compatible; GinaProductionCheck/1.0)"
GOOGLEBOT = "Googlebot/2.1 (+http://www.google.com/bot.html)"
SITEMAP_NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
HEADERS = (
    "strict-transport-security",
    "content-security-policy",
    "x-frame-options",
    "x-content-type-options",
    "referrer-policy",
)


def _fetch(url: str, user_agent: str = UA) -> dict:
    """GET senza sollevare: un errore diventa uno stato leggibile."""
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return {
                "status": int(response.status),
                "url": response.geturl(),
                "headers": {key.lower(): value for key, value in response.headers.items()},
                "body": response.read(),
                "error": "",
            }
    except urllib.error.HTTPError as exc:
        return {"status": int(exc.code), "url": url, "headers": {}, "body": b"", "error": str(exc)}
    except Exception as exc:
        return {"status": 0, "url": url, "headers": {}, "body": b"", "error": str(exc)[:200]}


def _text(page: dict) -> str:
    return page["body"].decode("utf-8", "replace")


def _same_site(base: str, url: str) -> bool:
    return urlparse(base).netloc.lower() == urlparse(url).netloc.lower()


def check(base_url: str | None = None, config_path: Path | None = None) -> dict:
    """Ritorna `{ok, base_url, checks}`; ogni voce è `{name, ok, detail}`."""
    config: dict = {}
    path = config_path or CONFIG
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            config = loaded if isinstance(loaded, dict) else {}
        except Exception:
            config = {}
    base = str(base_url or config.get("base_url") or "").strip().rstrip("/")
    verification = config.get("verification") or {}
    if not isinstance(verification, dict):
        verification = {}
    tokens = {
        "google-site-verification": str(verification.get("google") or "").strip(),
        "msvalidate.01": str(verification.get("bing") or "").strip(),
        "yandex-verification": str(verification.get("yandex") or "").strip(),
    }
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:200]})

    if not base:
        add("base_url", False, "manca base_url in site/config.json o --base-url")
        return {"ok": False, "base_url": base, "checks": checks}

    home = _fetch(base + "/")
    html = _text(home)
    add(
        "home",
        home["status"] == 200 and _same_site(base, home["url"]),
        f"HTTP {home['status']} {home['error']}".strip(),
    )
    for meta_name, token in tokens.items():
        if meta_name != "google-site-verification" and not token:
            continue
        add(
            meta_name,
            bool(token) and f'name="{meta_name}" content="{token}"' in html,
            "token mancante in config" if not token else f"token {token[:8]}…",
        )
    add("canonical", f'<link rel="canonical" href="{base}/">' in html)
    for header in HEADERS:
        add(f"header {header}", bool(home["headers"].get(header)))
    googlebot = _fetch(base + "/", GOOGLEBOT)
    add("Googlebot", googlebot["status"] == 200 and _same_site(base, googlebot["url"]),
        f"HTTP {googlebot['status']}")

    robots = _fetch(base + "/robots.txt")
    robots_text = _text(robots)
    add(
        "robots.txt",
        robots["status"] == 200 and f"Sitemap: {base}/sitemap.xml" in robots_text,
        f"HTTP {robots['status']}",
    )
    llms = _fetch(base + "/llms.txt")
    add("llms.txt", llms["status"] == 200 and llms["body"].startswith(b"# "), f"HTTP {llms['status']}")
    add("security.txt", _fetch(base + "/.well-known/security.txt")["status"] == 200)

    sitemap = _fetch(base + "/sitemap.xml")
    locs: list[str] = []
    if sitemap["status"] == 200:
        try:
            locs = [
                str(node.text or "").strip()
                for node in ElementTree.fromstring(sitemap["body"]).findall(".//s:loc", SITEMAP_NS)
                if str(node.text or "").strip()
            ]
        except Exception as exc:
            add("sitemap.xml", False, f"XML non valido: {str(exc)[:120]}")
    add(
        "sitemap.xml",
        sitemap["status"] == 200 and bool(locs) and all(_same_site(base, loc) for loc in locs),
        f"HTTP {sitemap['status']}; {len(locs)} URL",
    )
    for loc in locs:
        if not _same_site(base, loc):
            # Un URL della sitemap fuori dominio non si segue: sarebbe una
            # richiesta verso un host scelto da altri.
            add(f"pagina {urlparse(loc).path or '/'}", False, "fuori dominio")
            continue
        page = _fetch(loc)
        page_html = _text(page)
        noindex = bool(re.search(r'name="robots"\s+content="[^"]*noindex', page_html, re.I))
        add(
            f"pagina {urlparse(loc).path or '/'}",
            page["status"] == 200 and not noindex,
            f"HTTP {page['status']}; noindex={noindex}",
        )

    return {"ok": all(item["ok"] for item in checks), "base_url": base, "checks": checks}


class _Site(BaseHTTPRequestHandler):
    """Sito finto per il self-test: nessuna rete esterna."""

    token = "test-token"
    missing_tag = False
    broken_sitemap = False
    robots_missing = False
    outside_url = ""
    base = ""

    def log_message(self, *args):
        return

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        type(self).seen.append(path)
        status, body = 200, ""
        if path in ("/", "/index.html"):
            tag = "" if type(self).missing_tag else (
                f'<meta name="google-site-verification" content="{type(self).token}">'
            )
            body = (
                f'<!doctype html><html><head>{tag}'
                f'<link rel="canonical" href="{type(self).base}/"></head>'
                "<body>Gina</body></html>"
            )
        elif path == "/robots.txt":
            if type(self).robots_missing:
                status, body = 404, "non trovato"
            else:
                body = f"User-agent: *\nAllow: /\nSitemap: {type(self).base}/sitemap.xml\n"
        elif path == "/llms.txt":
            body = "# Gina\n\n> prova\n"
        elif path == "/.well-known/security.txt":
            body = "Contact: mailto:test@example.com\n"
        elif path == "/sitemap.xml":
            locs = [f"{type(self).base}/", f"{type(self).base}/privacy.html"]
            if type(self).outside_url:
                locs.append(type(self).outside_url)
            body = (
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                + "".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
                + "</urlset>"
            )
            if type(self).broken_sitemap:
                body = "<urlset>"
        elif path == "/privacy.html":
            body = "<html><body>Privacy</body></html>"
        else:
            status, body = 404, "non trovato"
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.send_header("Content-Security-Policy", "default-src 'self'")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    seen: list[str] = []


def self_test() -> int:
    """Sito locale: il controllo passa, poi fallisce se manca il tag."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    base = f"http://127.0.0.1:{server.server_port}"
    _Site.base = base
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(prefix="production-check-") as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({
                "base_url": base,
                "verification": {"google": _Site.token},
            }), encoding="utf-8")
            try:
                good = check(base, config_path=path)
                assert good["ok"], good
                _Site.missing_tag = True
                bad = check(base, config_path=path)
                assert not bad["ok"], bad
                assert any(not item["ok"] and "google" in item["name"] for item in bad["checks"])
                _Site.missing_tag = False
                _Site.broken_sitemap = True
                broken = check(base, config_path=path)
                assert not broken["ok"], broken
            finally:
                _Site.missing_tag = False
                _Site.broken_sitemap = False
    finally:
        server.shutdown()
        server.server_close()
    print("PRODUCTION CHECK SELF-TEST OK: sito locale sano, tag mancante e sitemap rotta fermati")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Controllo del sito pubblico in produzione")
    parser.add_argument("--base-url", default="", help="default: base_url di site/config.json")
    parser.add_argument("--config", default=str(CONFIG))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    report = check(args.base_url, Path(args.config))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in report["checks"]:
            mark = "✅" if item["ok"] else "❌"
            suffix = f" · {item['detail']}" if item["detail"] else ""
            print(f"{mark} {item['name']}{suffix}")
        print(("PRODUZIONE OK" if report["ok"] else "PRODUZIONE FALLITA") + f" · {report['base_url']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
