#!/usr/bin/env python3
"""Webhook verso Zapier, Make, HubSpot o endpoint propri.

Ogni consegna è firmata `X-Gina-Signature: sha256=<hmac>` su
`<timestamp>.<corpo esatto>`, con il timestamp in `X-Gina-Timestamp`: senza il
timestamp una firma valida può essere riprodotta all'infinito. Il ricevente
verifica con `webhooks.verify(...)`, che controlla firma e finestra (5 minuti di
default); la vecchia firma sul solo corpo resta accettata per la transizione,
ma `allow_legacy=False` la rifiuta. Gli endpoint sono solo HTTPS, oppure HTTP
su loopback per i test. Le consegne non bloccano la dashboard: timeout breve,
due tentativi, log senza segreti.

Documentazione per chi riceve i webhook: `docs/WEBHOOKS.md`.

Uso:
    python3 webhooks.py --list
    python3 webhooks.py --add https://hooks.zapier.com/... --events lead.created,quote.created
    python3 webhooks.py --test 1
    python3 webhooks.py --self-test
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import config

EVENTS = ("lead.created", "quote.created", "quote.approved", "appointment.created",
          "appointment.updated", "appointment.cancelled", "handoff.started")
MAX_ENDPOINTS = 20
TIMEOUT = 5.0
RETRIES = 1
SIGNATURE_TOLERANCE_SECONDS = 300
MAX_ATTEMPTS = 6
MAX_AGE_SECONDS = 24 * 60 * 60
_QUEUE_LOCK = threading.RLock()


def signature(secret: str, timestamp: int, body: bytes) -> str:
    """Firma Stripe-style: HMAC-SHA256 di `<timestamp>.<corpo esatto>`."""
    message = str(int(timestamp)).encode("ascii") + b"." + body
    return "sha256=" + hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def legacy_signature(secret: str, body: bytes) -> str:
    """Firma della versione precedente (solo corpo), per la transizione."""
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify(
    body: bytes,
    signature_value: str | None,
    timestamp: str | int | None,
    secret: str,
    tolerance: int = SIGNATURE_TOLERANCE_SECONDS,
    now: float | None = None,
    allow_legacy: bool = True,
) -> dict:
    """Verifica firma e freschezza di una consegna. Non eccepisce mai.

    Ritorna `{ok, reason, age_seconds}` con reason in `ok`, `legacy`, `stale`,
    `invalid`, `missing`. `stale` significa firma valida ma vecchia: è un replay
    (o un retry troppo lento) e va rifiutato con 400, non riprocessato.
    """
    if not signature_value:
        return {"ok": False, "reason": "missing", "age_seconds": 0}
    if timestamp in (None, ""):
        if not allow_legacy:
            return {"ok": False, "reason": "invalid", "age_seconds": 0}
        expected = legacy_signature(secret, body)
        ok = hmac.compare_digest(str(signature_value), expected)
        return {"ok": ok, "reason": "legacy" if ok else "invalid", "age_seconds": 0}
    try:
        stamp = int(str(timestamp))
    except (TypeError, ValueError):
        return {"ok": False, "reason": "invalid", "age_seconds": 0}
    expected = signature(secret, stamp, body)
    if not hmac.compare_digest(str(signature_value), expected):
        return {"ok": False, "reason": "invalid", "age_seconds": 0}
    age = int(abs((now if now is not None else time.time()) - stamp))
    if age > max(1, int(tolerance)):
        return {"ok": False, "reason": "stale", "age_seconds": age}
    return {"ok": True, "reason": "ok", "age_seconds": age}


def _base(base: Path | None = None) -> Path:
    folder = Path(base or config.BASE)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def config_path(base: Path | None = None) -> Path:
    return _base(base) / "webhooks.json"


def log_path(base: Path | None = None) -> Path:
    return _base(base) / "webhooks.log"


def queue_path(base: Path | None = None) -> Path:
    return _base(base) / "webhooks_queue.json"


def _load(base: Path | None = None) -> dict:
    try:
        data = json.loads(config_path(base).read_text(encoding="utf-8"))
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    endpoints = data.get("endpoints")
    data["endpoints"] = endpoints if isinstance(endpoints, list) else []
    return data


def _save(data: dict, base: Path | None = None) -> None:
    path = config_path(base)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _valid_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except Exception:
        return False
    if parsed.scheme == "https" and parsed.netloc:
        return True
    if parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
        return True
    return False


def add_endpoint(url: str, events: list[str] | None = None, secret: str | None = None,
                 base: Path | None = None) -> dict:
    url = str(url or "").strip()
    if not _valid_url(url):
        raise ValueError("URL non valido: serve https (o http solo su loopback)")
    chosen = [str(e).strip() for e in (events or list(EVENTS)) if str(e).strip() in EVENTS]
    if not chosen:
        raise ValueError("nessun evento valido")
    data = _load(base)
    if len(data["endpoints"]) >= MAX_ENDPOINTS:
        raise ValueError(f"massimo {MAX_ENDPOINTS} endpoint")
    if any(item.get("url") == url for item in data["endpoints"]):
        raise ValueError("endpoint già configurato")
    entry = {
        "id": len(data["endpoints"]) + 1,
        "url": url,
        "events": chosen,
        "secret": str(secret or secrets.token_hex(24)),
        "active": True,
        "created_at": datetime.now(config.resolve_timezone()).isoformat(timespec="seconds"),
    }
    data["endpoints"].append(entry)
    _save(data, base)
    return dict(entry)


def list_endpoints(base: Path | None = None) -> list[dict]:
    return [
        {
            "id": item.get("id"),
            "url": item.get("url"),
            "events": item.get("events"),
            "active": item.get("active", True),
            "signature": "sha256",
        }
        for item in _load(base)["endpoints"]
    ]


def remove_endpoint(endpoint_id: int, base: Path | None = None) -> bool:
    data = _load(base)
    before = len(data["endpoints"])
    data["endpoints"] = [item for item in data["endpoints"] if int(item.get("id") or 0) != int(endpoint_id)]
    if len(data["endpoints"]) != before:
        _save(data, base)
        return True
    return False


def _post(url: str, body: bytes, secret: str, delivery_id: str = "") -> tuple[bool, int, str]:
    timestamp = int(time.time())
    payload = json.loads(body.decode("utf-8"))
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "Gina-Secretary/1.0",
        "X-Gina-Signature": signature(secret, timestamp, body),
        "X-Gina-Timestamp": str(timestamp),
        "X-Gina-Event": str(payload.get("event") or ""),
    }
    if delivery_id:
        headers["X-Gina-Delivery"] = delivery_id
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return 200 <= response.status < 300, int(response.status), ""
    except urllib.error.HTTPError as exc:
        return False, int(exc.code), f"http {exc.code}"
    except Exception as exc:
        return False, 0, str(exc)[:200]


def _queue_load(base: Path | None = None) -> dict:
    try:
        data = json.loads(queue_path(base).read_text(encoding="utf-8"))
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    items = data.get("items")
    data["items"] = items if isinstance(items, list) else []
    return data


def _queue_save(data: dict, base: Path | None = None) -> None:
    path = queue_path(base)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _enqueue(item: dict, base: Path | None = None) -> None:
    with _QUEUE_LOCK:
        data = _queue_load(base)
        data["items"].append(item)
        _queue_save(data, base)


def queue_status(base: Path | None = None) -> dict:
    with _QUEUE_LOCK:
        items = _queue_load(base)["items"]
    oldest = min((float(item.get("created_ts") or 0) for item in items), default=0)
    return {
        "pending": len(items),
        "oldest": datetime.fromtimestamp(oldest).isoformat(timespec="seconds") if oldest else "",
        "attempts": sum(int(item.get("attempts") or 0) for item in items),
    }


def flush(base: Path | None = None, now: float | None = None,
          max_attempts: int = MAX_ATTEMPTS) -> dict:
    """Ritenta le consegne fallite senza cambiare l'id dell'evento.

    Lo stesso `X-Gina-Delivery` viene rimandato: chi riceve può scartare il
    duplicato. Dopo 24 ore o il numero massimo di tentativi l'evento viene
    scartato e registrato, non inviato in blocco.
    """
    stamp = float(now if now is not None else time.time())
    outcome = {"attempted": 0, "sent": 0, "dropped": 0, "pending": 0}
    with _QUEUE_LOCK:
        data = _queue_load(base)
        keep: list[dict] = []
        for item in data["items"]:
            age = stamp - float(item.get("created_ts") or stamp)
            attempts = int(item.get("attempts") or 0)
            if age > MAX_AGE_SECONDS or attempts >= max_attempts:
                outcome["dropped"] += 1
                _log(base, str(item.get("event") or ""), str(item.get("url") or ""),
                     False, 0, "scartato: troppi tentativi o troppo vecchio")
                continue
            if stamp < float(item.get("next_attempt_ts") or 0):
                keep.append(item)
                continue
            outcome["attempted"] += 1
            ok, status, error = _post(
                str(item.get("url") or ""),
                str(item.get("body") or "").encode("utf-8"),
                str(item.get("secret") or ""),
                str(item.get("delivery_id") or ""),
            )
            if ok:
                outcome["sent"] += 1
                _log(base, str(item.get("event") or ""), str(item.get("url") or ""), True, status, "")
                continue
            item["attempts"] = attempts + 1
            item["last_error"] = str(error or "")[:200]
            # Backoff crescente, ma il watchdog passa ogni due minuti.
            delay = min(3600, 60 * (2 ** max(0, attempts)))
            item["next_attempt_ts"] = stamp + delay
            keep.append(item)
            _log(base, str(item.get("event") or ""), str(item.get("url") or ""), False, status, error)
        data["items"] = keep
        _queue_save(data, base)
        outcome["pending"] = len(keep)
    return outcome


def emit(event: str, data: dict | None = None, base: Path | None = None) -> dict:
    """Consegna un evento a tutti gli endpoint attivi interessati.

    Se un endpoint non risponde, l'evento resta in coda con lo stesso id:
    il retry è idempotente e il ricevente può scartare il duplicato.
    """
    if event not in EVENTS:
        raise ValueError(f"evento sconosciuto: {event}")
    delivery_id = "evt-" + secrets.token_hex(8)
    payload = {
        "id": delivery_id,
        "event": event,
        "sent_at": datetime.now(config.resolve_timezone()).isoformat(timespec="seconds"),
        "data": data if isinstance(data, dict) else {},
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    results = []
    for item in _load(base)["endpoints"]:
        if not item.get("active", True) or event not in (item.get("events") or []):
            continue
        ok = False
        status = 0
        error = ""
        for attempt in range(RETRIES + 1):
            ok, status, error = _post(
                str(item.get("url")), body, str(item.get("secret") or ""), delivery_id
            )
            if ok:
                break
            time.sleep(0.2 * (attempt + 1))
        if not ok:
            _enqueue({
                "delivery_id": delivery_id,
                "endpoint_id": item.get("id"),
                "url": item.get("url"),
                "secret": item.get("secret"),
                "event": event,
                "body": body.decode("utf-8"),
                "attempts": 0,
                "created_ts": time.time(),
                "next_attempt_ts": time.time() + 60,
                "last_error": str(error or "")[:200],
            }, base)
        results.append({"id": item.get("id"), "ok": ok, "status": status, "error": error})
        _log(base, event, item.get("url"), ok, status, error)
    return {
        "ok": all(r["ok"] for r in results) if results else True,
        "delivery_id": delivery_id,
        "queued": queue_status(base)["pending"],
        "deliveries": results,
    }


def _log(base: Path | None, event: str, url: str, ok: bool, status: int, error: str) -> None:
    try:
        path = log_path(base)
        entry = {
            "ts": datetime.now(config.resolve_timezone()).isoformat(timespec="seconds"),
            "event": event,
            "host": urllib.parse.urlparse(url).netloc[:120],
            "ok": ok,
            "status": status,
            "error": str(error or "")[:200],
        }
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        os.chmod(path, 0o600)
        if path.stat().st_size > 500_000:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-1000:]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def deliveries(limit: int = 50, base: Path | None = None) -> list[dict]:
    try:
        lines = log_path(base).read_text(encoding="utf-8", errors="replace").splitlines()[-max(1, limit):]
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            item = json.loads(line)
        except Exception:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def test_endpoint(endpoint_id: int, base: Path | None = None) -> dict:
    data = _load(base)
    target = next((item for item in data["endpoints"] if int(item.get("id") or 0) == int(endpoint_id)), None)
    if target is None:
        raise ValueError("endpoint non trovato")
    payload = {
        "event": "test.ping",
        "sent_at": datetime.now(config.resolve_timezone()).isoformat(timespec="seconds"),
        "data": {"message": "Gina webhook test"},
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ok, status, error = _post(str(target.get("url")), body, str(target.get("secret") or ""))
    _log(base, "test.ping", str(target.get("url")), ok, status, error)
    return {"ok": ok, "status": status, "error": error}


def self_test() -> None:
    received: list[dict] = []

    class Sink(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        fail = True

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            received.append({
                "path": urllib.parse.urlparse(self.path).path,
                "body": body,
                "signature": self.headers.get("X-Gina-Signature"),
                "timestamp": self.headers.get("X-Gina-Timestamp"),
                "event": self.headers.get("X-Gina-Event"),
                "delivery": self.headers.get("X-Gina-Delivery"),
            })
            status = 500 if self.path == "/fail" and type(self).fail else 200
            self.send_response(status)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            url = f"http://127.0.0.1:{server.server_port}/hook"
            created = add_endpoint(url, ["lead.created"], secret="s3cret", base=base)
            assert created["id"] == 1
            assert list_endpoints(base)[0]["url"] == url
            assert "secret" not in list_endpoints(base)[0]

            result = emit("lead.created", {"phone": "+39333", "score": 80}, base=base)
            assert result["ok"] is True, result
            assert len(received) == 1, received
            body = received[0]["body"]
            stamp = received[0]["timestamp"]
            assert stamp, "ogni consegna deve portare X-Gina-Timestamp"
            assert received[0]["signature"] == signature("s3cret", int(stamp), body), received[0]["signature"]
            fresh = verify(body, received[0]["signature"], stamp, "s3cret")
            assert fresh["ok"] is True and fresh["reason"] == "ok", fresh
            assert fresh["age_seconds"] <= 2, fresh
            # Replay: la stessa firma con un timestamp vecchio non è più valida.
            old = int(stamp) - SIGNATURE_TOLERANCE_SECONDS - 1
            replay = verify(body, signature("s3cret", old, body), str(old), "s3cret")
            assert replay["ok"] is False and replay["reason"] == "stale", replay
            # Corpo alterato: firma diversa.
            tampered = verify(body + b" ", received[0]["signature"], stamp, "s3cret")
            assert tampered["ok"] is False and tampered["reason"] == "invalid", tampered
            # Firma della versione precedente (solo corpo): accettata in transizione.
            legacy = verify(body, legacy_signature("s3cret", body), None, "s3cret")
            assert legacy == {"ok": True, "reason": "legacy", "age_seconds": 0}, legacy
            assert verify(body, legacy_signature("s3cret", body), None, "s3cret",
                          allow_legacy=False)["ok"] is False
            # Senza firma: rifiutato, mai processato.
            assert verify(body, None, stamp, "s3cret")["reason"] == "missing"
            # Secret sbagliato: rifiutato.
            assert verify(body, received[0]["signature"], stamp, "altro")["reason"] == "invalid"
            assert json.loads(body)["event"] == "lead.created"

            # Evento non sottoscritto: nessuna consegna.
            emit("quote.created", {}, base=base)
            assert len(received) == 1, received

            # Endpoint guasto: l'evento va in coda con lo stesso id, non si perde.
            fail_url = f"http://127.0.0.1:{server.server_port}/fail"
            add_endpoint(fail_url, ["quote.created"], secret="s3cret", base=base)
            failed = emit("quote.created", {"number": "PREV-1"}, base=base)
            assert failed["ok"] is False and failed["queued"] == 1, failed
            queued = [row for row in received if row["path"] == "/fail"]
            assert queued and queued[0]["delivery"], queued
            assert json.loads(queued[0]["body"])["id"] == queued[0]["delivery"]
            Sink.fail = False
            flushed = flush(base=base, now=time.time() + 61)
            assert flushed["sent"] == 1 and flushed["pending"] == 0, flushed
            assert [row for row in received if row["path"] == "/fail"][-1]["delivery"] == queued[0]["delivery"]
            assert queue_status(base)["pending"] == 0

            assert test_endpoint(1, base)["ok"] is True
            assert deliveries(10, base)
            assert remove_endpoint(1, base) is True
            assert remove_endpoint(1, base) is False
            try:
                add_endpoint("http://example.com/hook", base=base)
                raise AssertionError("http pubblico accettato")
            except ValueError:
                pass
    finally:
        server.shutdown()
        server.server_close()
    print("SELF-TEST OK")


def main() -> int:
    parser = argparse.ArgumentParser(description="Webhook eventi Gina")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--add", default="")
    parser.add_argument("--events", default=",".join(EVENTS))
    parser.add_argument("--remove", type=int, default=0)
    parser.add_argument("--test", type=int, default=0)
    parser.add_argument("--deliveries", action="store_true")
    parser.add_argument("--queue", action="store_true")
    parser.add_argument("--flush", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    try:
        if args.add:
            entry = add_endpoint(args.add, [e.strip() for e in args.events.split(",")])
            print(json.dumps(entry, ensure_ascii=False))
            print("Salva il secret ora: serve per verificare la firma.", file=sys.stderr)
            return 0
        if args.remove:
            print("rimosso" if remove_endpoint(args.remove) else "endpoint non trovato")
            return 0
        if args.test:
            print(json.dumps(test_endpoint(args.test), ensure_ascii=False))
            return 0
        if args.flush:
            print(json.dumps(flush(), ensure_ascii=False))
            return 0
        if args.queue:
            print(json.dumps(queue_status(), ensure_ascii=False, indent=2))
            return 0
    except ValueError as exc:
        print(f"webhooks: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(deliveries(50) if args.deliveries else list_endpoints(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
