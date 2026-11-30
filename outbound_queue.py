#!/usr/bin/env python3
"""Coda persistente dei messaggi WhatsApp che non sono partiti.

Se OpenClaw è momentaneamente giù o WhatsApp si sta riconnettendo, un invio
fallito non deve sparire: il messaggio viene salvato e ritentato dal watchdog
a intervalli crescenti, con un tetto di tentativi. La coda contiene il testo
del cliente, quindi vive in un file `0600` accanto alla memoria e viene svuotata
al primo successo; un messaggio vecchio viene scartato (mai inviato in blocco
dopo ore) per non trasformare un guasto in una raffica.

Uso:
    python3 outbound_queue.py --status
    python3 outbound_queue.py --flush
    python3 outbound_queue.py --self-test
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import config

QUEUE_NAME = "outbound_queue.json"
MAX_ITEMS = 50
MAX_ATTEMPTS = 5
# Un messaggio fermo da più di un'ora non ha più senso: il cliente ha già
# ricevuto una risposta diversa o ha scritto di nuovo.
MAX_AGE_SECONDS = 3600
_LOCK = threading.Lock()


def _path(base: Path | None = None) -> Path:
    return Path(base or config.BASE) / QUEUE_NAME


def _load(base: Path | None = None) -> dict:
    try:
        data = json.loads(_path(base).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {"items": []}
    items = data.get("items") if isinstance(data.get("items"), list) else []
    return {"items": [item for item in items if isinstance(item, dict)]}


def _save(state: dict, base: Path | None = None) -> None:
    path = _path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _epoch(moment: datetime | None = None) -> float:
    return (moment.timestamp() if moment else time.time())


def enqueue(target: str, text: str, error: str = "", base: Path | None = None,
            now: datetime | None = None) -> dict:
    """Mette in coda un invio fallito; lo stesso testo non viene accodato due volte."""
    body = str(text or "").strip()
    if not body:
        raise ValueError("messaggio vuoto: niente da accodare")
    stamp = _epoch(now)
    with _LOCK:
        state = _load(base)
        for item in state["items"]:
            if item.get("target") == target and item.get("text") == body:
                return {"queued": False, "duplicate": True, "pending": len(state["items"]),
                        "id": item.get("id", "")}
        item = {
            "id": uuid.uuid4().hex[:12],
            "target": str(target),
            "text": body,
            "attempts": 0,
            "created_at": datetime.fromtimestamp(stamp).isoformat(timespec="seconds"),
            "created_ts": stamp,
            "last_attempt_ts": 0,
            "last_error": str(error or "")[-300:],
        }
        state["items"].append(item)
        state["items"] = state["items"][-MAX_ITEMS:]
        _save(state, base)
        return {"queued": True, "duplicate": False, "pending": len(state["items"]),
                "id": item["id"]}


def pending(base: Path | None = None) -> list[dict]:
    with _LOCK:
        return list(_load(base)["items"])


def flush(deliver, base: Path | None = None, now: datetime | None = None,
          min_age_seconds: int = 120, max_attempts: int = MAX_ATTEMPTS) -> dict:
    """Ritenta gli invii dovuti. `deliver(target, text)` deve tornare un bool."""
    stamp = _epoch(now)
    outcome = {"attempted": 0, "sent": 0, "dropped": 0, "pending": 0}
    with _LOCK:
        state = _load(base)
        keep: list[dict] = []
        for item in state["items"]:
            age = stamp - float(item.get("created_ts") or stamp)
            due = stamp - float(item.get("last_attempt_ts") or 0) >= min_age_seconds
            if age > MAX_AGE_SECONDS or int(item.get("attempts") or 0) >= max_attempts:
                # Scartato, non inviato: dopo un'ora il contesto è cambiato e un
                # blocco di messaggi arretrati è proprio ciò che porta al ban.
                outcome["dropped"] += 1
                continue
            if not due:
                keep.append(item)
                continue
            outcome["attempted"] += 1
            try:
                ok = bool(deliver(item["target"], item["text"]))
                error = "" if ok else "invio non riuscito"
            except Exception as exc:  # nessun guasto deve fermare il flush
                ok, error = False, f"{type(exc).__name__}: {exc}"[-300:]
            if ok:
                outcome["sent"] += 1
                continue
            item["attempts"] = int(item.get("attempts") or 0) + 1
            item["last_attempt_ts"] = stamp
            item["last_error"] = error
            keep.append(item)
        state["items"] = keep
        _save(state, base)
        outcome["pending"] = len(keep)
    return outcome


def status(base: Path | None = None) -> dict:
    items = pending(base)
    oldest = min((float(i.get("created_ts") or 0) for i in items), default=0)
    return {
        "pending": len(items),
        "oldest": datetime.fromtimestamp(oldest).isoformat(timespec="seconds") if oldest else "",
        "attempts": sum(int(i.get("attempts") or 0) for i in items),
    }


def self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="outbound-queue-") as tmp:
        base = Path(tmp)
        target = "+393331112222"
        first = enqueue(target, "Ciao, è pronto il preventivo", "rete giù", base=base)
        assert first["queued"] is True and first["pending"] == 1, first
        # Lo stesso testo non entra due volte.
        again = enqueue(target, "Ciao, è pronto il preventivo", "rete giù", base=base)
        assert again["queued"] is False and again["duplicate"] is True, again
        assert len(pending(base)) == 1
        try:
            enqueue(target, "   ", "vuoto", base=base)
        except ValueError:
            pass
        else:
            raise AssertionError("un messaggio vuoto non deve entrare in coda")

        # Primo giro: consegna fallita, tentativo contato, resta in coda.
        attempts: list[str] = []

        def failing(phone: str, text: str) -> bool:
            attempts.append(text)
            return False

        outcome = flush(failing, base=base)
        assert outcome == {"attempted": 1, "sent": 0, "dropped": 0, "pending": 1}, outcome
        assert pending(base)[0]["attempts"] == 1
        # Non riprova subito: l'intervallo minimo protegge da una raffica di retry.
        assert flush(failing, base=base)["attempted"] == 0
        # Dopo l'attesa riprova e, se il canale è tornato, consegna e svuota.
        delivered: list[tuple[str, str]] = []

        def working(phone: str, text: str) -> bool:
            delivered.append((phone, text))
            return True

        outcome = flush(working, base=base, now=datetime.fromtimestamp(time.time() + 121))
        assert outcome["sent"] == 1 and outcome["pending"] == 0, outcome
        assert delivered == [(target, "Ciao, è pronto il preventivo")], delivered

        # Dopo troppi tentativi il messaggio viene scartato, non inviato.
        enqueue(target, "Vecchio", base=base)
        for index in range(MAX_ATTEMPTS):
            flush(failing, base=base, now=datetime.fromtimestamp(time.time() + 121 * (index + 1)))
        assert len(pending(base)) == 1, pending(base)
        assert pending(base)[0]["attempts"] == MAX_ATTEMPTS, pending(base)
        dropped = flush(failing, base=base, now=datetime.fromtimestamp(time.time() + 700))
        assert dropped["dropped"] == 1 and dropped["pending"] == 0, dropped
        assert pending(base) == [], pending(base)

        # File privato, nessun temporaneo lasciato indietro.
        queue_file = base / QUEUE_NAME
        assert queue_file.exists()
        assert (queue_file.stat().st_mode & 0o777) == 0o600, oct(queue_file.stat().st_mode)
        assert not list(base.glob("*.tmp"))
        assert status(base)["pending"] == 0
    print("OUTBOUND QUEUE SELF-TEST OK")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Coda dei messaggi WhatsApp non consegnati")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--flush", action="store_true", help="ritenta adesso i messaggi in coda")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.flush:
        import conversations

        outcome = flush(conversations.deliver)
        print(json.dumps(outcome, ensure_ascii=False) if args.json
              else (f"coda: {outcome['sent']} inviati, {outcome['dropped']} scartati, "
                    f"{outcome['pending']} ancora in attesa"))
        return 0 if not outcome["pending"] else 1
    report = status()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"in coda: {report['pending']} messaggi" +
              (f" (il più vecchio {report['oldest']})" if report["oldest"] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
