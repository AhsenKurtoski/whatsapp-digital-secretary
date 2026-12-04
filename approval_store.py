#!/usr/bin/env python3
"""Coda locale delle azioni che il bot propone e il titolare deve approvare.

Il bot non invia email e non crea eventi: scrive solo una richiesta qui.
La dashboard, dopo il login, esegue l'azione approvata tramite gog.
"""
from __future__ import annotations

try:
    import fcntl
except ImportError:  # Windows has no fcntl; use an atomic lock file instead.
    fcntl = None
import hashlib
import json
import os
import re
import secrets
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import config

try:
    from email_template import render_email
except Exception:  # template opzionale: la coda continua a funzionare
    render_email = None
try:
    import quote_pdf
except Exception:  # senza generatore PDF i preventivi restano disattivati
    quote_pdf = None

CFG = config.load()
BASE = config.BASE
QUEUE = BASE / "approvals.jsonl"
LOCK = BASE / "approvals.lock"
QUOTES_DIR = BASE / "quotes"
ROME = config.resolve_timezone()
MAX_PENDING = 30
MAX_ROWS = 500
MAX_QUOTE_BYTES = 1_200_000
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


def now_iso() -> str:
    return datetime.now(ROME).isoformat(timespec="seconds")


def _clean(value, limit: int, newlines: bool = False) -> str:
    text = str(value or "")
    text = text.replace("\x00", "")
    if not newlines:
        text = text.replace("\r", " ").replace("\n", " ")
    text = re.sub(r"[ \t]+", " ", text).strip()
    return text[:limit]


def _email(value) -> str:
    address = str(value or "").strip()
    if len(address) > 254 or "\n" in address or "\r" in address or not EMAIL_RE.match(address):
        raise ValueError("indirizzo email non valido")
    return address


def _emails(value, limit: int = 5) -> list[str]:
    if isinstance(value, list):
        raw = value
    else:
        raw = str(value or "").split(",")
    out: list[str] = []
    for item in raw:
        if not str(item or "").strip():
            continue
        address = _email(item)
        if address.lower() not in [x.lower() for x in out]:
            out.append(address)
    if len(out) > limit:
        raise ValueError(f"massimo {limit} destinatari")
    return out


def _when(value) -> datetime:
    text = str(value or "").strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except Exception as exc:
        raise ValueError(f"data/ora non valida: {text[:40]}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ROME)
    return dt


def validate_email(payload: dict) -> dict:
    to = _emails(payload.get("to"))
    if not to:
        raise ValueError("destinatario mancante")
    subject = _clean(payload.get("subject"), 180)
    body = _clean(payload.get("body"), 8000, newlines=True)
    if not subject:
        raise ValueError("oggetto mancante")
    if not body:
        raise ValueError("testo email mancante")
    return {"to": ", ".join(to), "subject": subject, "body": body}


def _quote_dir() -> Path:
    QUOTES_DIR.mkdir(parents=True, exist_ok=True)
    try:
        QUOTES_DIR.chmod(0o700)
    except OSError:
        pass
    return QUOTES_DIR


def quote_path(request: dict) -> Path | None:
    """Percorso del PDF di un preventivo, sempre dentro la cartella privata."""
    name = str((request.get("payload") or {}).get("pdf") or "")
    if not name:
        return None
    folder = _quote_dir().resolve()
    candidate = (folder / Path(name).name).resolve()
    if candidate.parent != folder:
        return None
    return candidate if candidate.is_file() else None


def _next_quote_number(rows: list[dict], prefix: str) -> str:
    year = datetime.now(ROME).strftime("%Y")
    used = {
        str((row.get("payload") or {}).get("number") or "")
        for row in rows
        if str(row.get("type")) == "quote"
    }
    for index in range(1, 10000):
        candidate = f"{prefix}-{year}-{index:03d}"
        if candidate not in used:
            return candidate
    raise ValueError("troppi preventivi quest'anno")


def _validate_quote(payload: dict) -> dict:
    """Valida il preventivo e il destinatario dell'email con l'allegato."""
    if quote_pdf is None:
        raise ValueError("generatore PDF non disponibile")
    quote = quote_pdf.normalize_quote(payload)
    to = _email(payload.get("to") or quote.get("client_email") or "")
    return {
        "quote": quote,
        "to": to,
        "subject": _clean(payload.get("subject"), 180),
        "body": _clean(payload.get("body"), 8000, newlines=True),
    }


def _quote_email_body(quote: dict) -> str:
    """Testo piano dell'email che accompagna il PDF."""
    name = str(quote.get("client_name") or "ciao").strip()
    currency = str(quote.get("currency") or "EUR")
    totals = quote.get("totals") or {}
    lines = [
        f"Ciao {name},",
        "",
        f"in allegato trovi il preventivo {quote.get('number') or ''} con il dettaglio delle voci e i totali.",
    ]
    items = quote.get("items") or []
    if items:
        lines += ["", "Riepilogo:"]
        for item in items[:12]:
            amount = quote_pdf.money_text(item["total"], currency)
            lines.append(f"- {item['description']}: {item['qty']:g} × {quote_pdf.money_text(item['unit_price'], currency)} = {amount}")
        if len(items) > 12:
            lines.append(f"- e altre {len(items) - 12} voci nel PDF")
    lines += [
        "",
        f"Totale: {quote_pdf.money_text(totals.get('total', 0.0), currency)}",
        "",
        "Se ti torna tutto, rispondi a questa email o scrivimi su WhatsApp.",
        "",
        f"Per accettare scrivi: ACCETTO {quote.get('number') or ''}",
        f"Per rifiutare scrivi: RIFIUTO {quote.get('number') or ''}",
        "",
        "A presto,",
        str(CFG.get("owner_name") or "Il titolare"),
    ]
    return "\n".join(lines)


def validate_calendar(payload: dict) -> dict:
    action = str(payload.get("action") or "create").strip().lower()
    if action not in {"create", "update", "cancel"}:
        raise ValueError("azione calendario non valida")
    event_id = _clean(payload.get("event_id") or payload.get("eventId"), 1024)
    if action in {"update", "cancel"} and not event_id:
        raise ValueError("id evento mancante per modifica o annullamento")
    if action == "cancel":
        return {
            "action": "cancel",
            "event_id": event_id,
            "summary": _clean(payload.get("summary") or payload.get("title"), 160),
            "description": _clean(payload.get("description"), 4000, newlines=True),
        }
    summary = _clean(payload.get("summary") or payload.get("title"), 160)
    if not summary:
        raise ValueError("titolo appuntamento mancante")
    start = _when(payload.get("start") or payload.get("from"))
    end = _when(payload.get("end") or payload.get("to"))
    if end <= start:
        raise ValueError("la fine deve essere dopo l'inizio")
    if start < datetime.now(ROME) - timedelta(hours=2):
        raise ValueError("l'inizio è troppo nel passato")
    if end - start > timedelta(days=7):
        raise ValueError("appuntamento troppo lungo")
    tz = _clean(payload.get("timezone") or "Europe/Rome", 64) or "Europe/Rome"
    attendees = _emails(payload.get("attendees") or [], limit=10)
    location = _clean(payload.get("location"), 240)
    description = _clean(payload.get("description"), 4000, newlines=True)
    return {
        "action": action,
        "event_id": event_id,
        "summary": summary,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "timezone": tz,
        "attendees": attendees,
        "location": location,
        "description": description,
    }


@contextmanager
def _locked():
    BASE.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        deadline = time.monotonic() + 10
        while True:
            try:
                handle = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timeout while waiting for the approval queue lock") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            os.close(handle)
            try:
                LOCK.unlink()
            except FileNotFoundError:
                pass
        return
    with open(LOCK, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read_unlocked() -> list[dict]:
    if not QUEUE.exists():
        return []
    out: list[dict] = []
    for line in QUEUE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except Exception:
            continue
        if isinstance(item, dict) and item.get("id"):
            out.append(item)
    return out[-MAX_ROWS:]


def _write_unlocked(rows: list[dict]) -> None:
    BASE.mkdir(parents=True, exist_ok=True)
    tmp = QUEUE.with_suffix(".jsonl.tmp")
    payload = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows[-MAX_ROWS:])
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(payload + ("\n" if payload else ""))
    os.chmod(tmp, 0o600)
    os.replace(tmp, QUEUE)
    os.chmod(QUEUE, 0o600)


def _fingerprint(kind: str, payload: dict) -> str:
    raw = json.dumps({"type": kind, "payload": payload}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def append_request(
    kind: str,
    payload: dict,
    client_name: str = "",
    client_phone: str = "",
    reason: str = "",
    dedupe: bool = True,
) -> dict:
    kind = str(kind or "").strip().lower()
    if kind not in {"email", "calendar", "quote"}:
        raise ValueError("tipo richiesta non valido")
    payload = payload if isinstance(payload, dict) else {}
    prepared = None
    if kind == "quote":
        prepared = _validate_quote(payload)
        clean_payload = prepared["quote"]
    elif kind == "email":
        clean_payload = validate_email(payload)
        if render_email is not None:
            # L'HTML è generato solo qui, mai preso dal testo non attendibile del bot.
            clean_payload["html"] = render_email(
                clean_payload.get("subject", ""),
                clean_payload.get("body", ""),
                client_name=_clean(client_name, 80),
            )
    else:
        clean_payload = validate_calendar(payload)
    fingerprint = _fingerprint(kind, clean_payload)
    with _locked():
        rows = _read_unlocked()
        pending = [row for row in rows if row.get("status") == "pending"]
        if dedupe:
            # Il bot può ritentare la stessa chiamata: in quel caso la richiesta
            # esistente viene riusata. La dashboard crea invece un nuovo numero
            # quando il titolare duplica un preventivo.
            for row in pending:
                if row.get("fingerprint") == fingerprint:
                    return row
        if len(pending) >= MAX_PENDING:
            raise ValueError("troppe richieste in attesa; attendi l'approvazione del titolare")
        request_id = "apr-" + datetime.now(ROME).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
        if prepared is not None:
            quote = dict(prepared["quote"])
            quote["number"] = quote.get("number") or _next_quote_number(
                rows, str(CFG.get("quote_prefix") or "PREV")
            )
            pdf_bytes = quote_pdf.render_quote_pdf(quote)
            if len(pdf_bytes) > MAX_QUOTE_BYTES:
                raise ValueError("preventivo troppo grande")
            pdf_name = f"{request_id}.pdf"
            target = _quote_dir() / pdf_name
            with open(target, "wb") as handle:
                handle.write(pdf_bytes)
            os.chmod(target, 0o600)
            subject = prepared["subject"] or (
                f"Preventivo {quote['number']} — {CFG.get('business_name') or ''}".strip(" —")
            )
            body = prepared["body"] or _quote_email_body(quote)
            quote["to"] = prepared["to"]
            quote["subject"] = subject
            quote["body"] = body
            if render_email is not None:
                # Il riquadro con numero e totale rende l'email del preventivo
                # riconoscibile a colpo d'occhio; il PDF resta l'allegato.
                try:
                    quote["html"] = render_email(
                        subject, body,
                        client_name=_clean(client_name or quote.get("client_name"), 80),
                        quote=quote,
                    )
                except TypeError:  # template vecchio durante un aggiornamento parziale
                    quote["html"] = render_email(
                        subject, body,
                        client_name=_clean(client_name or quote.get("client_name"), 80),
                    )
            quote["pdf"] = pdf_name
            clean_payload = quote
        request = {
            "id": request_id,
            "type": kind,
            "status": "pending",
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "client_name": _clean(client_name or clean_payload.get("client_name"), 120),
            "client_phone": _clean(client_phone or clean_payload.get("client_phone"), 40),
            "reason": _clean(reason, 500),
            "payload": clean_payload,
            "fingerprint": fingerprint,
            "result": "",
            "error": "",
        }
        rows.append(request)
        _write_unlocked(rows)
        return request


def list_requests(limit: int = 100) -> dict:
    limit = max(1, min(int(limit or 100), 300))
    with _locked():
        rows = list(reversed(_read_unlocked()))
    pending = [row for row in rows if row.get("status") == "pending"]
    return {
        "pending": pending[:limit],
        "recent": rows[:limit],
        "counts": {
            "pending": len(pending),
            "approved": sum(1 for row in rows if row.get("status") == "approved"),
            "rejected": sum(1 for row in rows if row.get("status") == "rejected"),
            "failed": sum(1 for row in rows if row.get("status") == "failed"),
            "quotes": sum(1 for row in rows if row.get("type") == "quote"),
            "quotes_pending": sum(
                1 for row in rows if row.get("type") == "quote" and row.get("status") == "pending"
            ),
            "quotes_accepted": sum(
                1 for row in rows if row.get("type") == "quote"
                and row.get("customer_status") == "accepted"
            ),
            "quotes_declined": sum(
                1 for row in rows if row.get("type") == "quote"
                and row.get("customer_status") == "declined"
            ),
        },
        "limits": {"max_pending": MAX_PENDING},
    }


def get_request(request_id: str) -> dict | None:
    request_id = str(request_id or "").strip()
    if not request_id:
        return None
    with _locked():
        for row in _read_unlocked():
            if row.get("id") == request_id:
                return row
    return None


def set_status(request_id: str, status: str, result: str = "", error: str = "") -> dict:
    if status not in {"approved", "rejected", "failed"}:
        raise ValueError("stato non valido")
    request_id = str(request_id or "").strip()
    with _locked():
        rows = _read_unlocked()
        target = None
        for row in rows:
            if row.get("id") == request_id:
                if row.get("status") != "pending":
                    raise ValueError("richiesta già gestita")
                row["status"] = status
                row["updated_at"] = now_iso()
                row["result"] = _clean(result, 1000)
                row["error"] = _clean(error, 1000)
                target = row
                break
        if target is None:
            raise ValueError("richiesta non trovata")
        _write_unlocked(rows)
        return target


def _phone_digits(value: str) -> str:
    return re.sub(r"\D", "", str(value or ""))


def set_customer_status(quote_number: str, status: str, phone: str = "",
                        source: str = "manual") -> dict:
    """Registra l'accettazione o il rifiuto del cliente su un preventivo inviato.

    Il numero del preventivo e il telefono vengono confrontati con la richiesta:
    un messaggio di un altro numero non può cambiare lo stato. Non riscrive lo
    stato interno della coda (pending/approved/rejected), che resta del titolare.
    """
    if status not in {"accepted", "declined"}:
        raise ValueError("stato cliente non valido")
    target = str(quote_number or "").strip().upper()
    if not target:
        raise ValueError("numero preventivo mancante")
    with _locked():
        rows = _read_unlocked()
        found = None
        for row in reversed(rows):
            payload = row.get("payload") or {}
            if row.get("type") == "quote" and str(payload.get("number") or "").upper() == target:
                found = row
                break
        if found is None:
            raise ValueError("preventivo non trovato")
        if found.get("status") != "approved":
            raise ValueError("il preventivo non è ancora stato inviato")
        expected = _phone_digits(found.get("client_phone") or "")
        actual = _phone_digits(phone)
        if actual and expected and actual != expected:
            raise ValueError("il numero non corrisponde al cliente del preventivo")
        found["customer_status"] = status
        found["customer_responded_at"] = now_iso()
        found["customer_source"] = _clean(source, 40)
        if actual:
            found["customer_phone"] = _clean(phone, 40)
        found["updated_at"] = now_iso()
        _write_unlocked(rows)
        return found


def record_customer_reply(phone: str, text: str) -> dict | None:
    """Riconosce `ACCETTO PREV-...` / `RIFIUTO PREV-...` da un messaggio cliente.

    Il comando è esplicito e contiene il numero: una frase generica non cambia
    lo stato. Il telefono deve combaciare con quello del preventivo.
    """
    match = re.search(r"\b(ACCETTO|RIFIUTO)\s+([A-Za-z0-9][A-Za-z0-9._-]{2,60})", str(text or ""), re.I)
    if not match:
        return None
    before = str(text or "")[:match.start()].rstrip().lower()
    negative = bool(re.search(r"\bnon\s*$", before))
    status = "accepted" if match.group(1).upper() == "ACCETTO" and not negative else "declined"
    number = match.group(2).upper()
    try:
        row = set_customer_status(number, status, phone=phone, source="whatsapp")
    except ValueError as exc:
        return {"ok": False, "number": number, "status": status, "error": str(exc)}
    return {"ok": True, "number": number, "status": status, "request_id": row.get("id")}


def pending_count() -> int:
    with _locked():
        return sum(1 for row in _read_unlocked() if row.get("status") == "pending")
