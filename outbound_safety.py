#!/usr/bin/env python3
"""Difese anti-ban per i messaggi WhatsApp che il progetto invia da solo.

WhatsApp non pubblica le soglie esatte e non garantisce che un numero educato
non venga limitato: queste regole riducono i comportamenti che portano alle
restrizioni (scrivere a freddo, raffiche, testi ripetuti, messaggi notturni) e
non sono una garanzia. Valgono per i punti in cui il progetto invia senza che
un cliente abbia appena scritto: risposta dell'operatore, promemoria, riepilogo
contatti. Le risposte di Gina passano dal gateway e sono limitate dal plugin
`secretary-guard`, che ha le proprie finestre.

Limiti in `config.json` sotto `outbound_safety` (i valori fuori range vengono
riportati nei limiti sicuri, non accettati così come sono):

    min_gap_seconds           3     tra due messaggi allo stesso numero
    max_per_minute            6     tutti i numeri insieme
    max_per_hour_per_number   20
    duplicate_window_seconds  45    stesso testo allo stesso numero
    quiet_hours               ["21:00", "08:00"] solo messaggi proattivi

Uso:
    python3 outbound_safety.py --status
    python3 outbound_safety.py --check +393331112222 --text "..." --kind reply
    python3 outbound_safety.py --self-test
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import threading
from datetime import datetime, timedelta
from datetime import time as clock_time
from pathlib import Path

import config

STATE_NAME = "outbound_state.json"
# Due ore di storico bastano per la finestra oraria e tengono il file piccolo.
HISTORY_SECONDS = 7200
MAX_ENTRIES_PER_TARGET = 400
DEFAULT_LIMITS = {
    "min_gap_seconds": 3,
    "max_per_minute": 6,
    "max_per_hour_per_number": 20,
    "duplicate_window_seconds": 45,
    "quiet_hours": ["21:00", "08:00"],
}
BOUNDS = {
    "min_gap_seconds": (0, 60),
    "max_per_minute": (1, 30),
    "max_per_hour_per_number": (1, 100),
    "duplicate_window_seconds": (0, 600),
}
_LOCK = threading.Lock()


def _digits(value: object) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def _int_in(value: object, key: str) -> int:
    low, high = BOUNDS[key]
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_LIMITS[key]  # type: ignore[return-value]
    return max(low, min(high, number))


def _clock(value: object) -> clock_time | None:
    text = str(value or "").strip()
    if not text or ":" not in text:
        return None
    try:
        hours, minutes = text.split(":", 1)
        return clock_time(int(hours), int(minutes))
    except (TypeError, ValueError):
        return None


def _quiet_window(raw: object) -> tuple[clock_time, clock_time] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    start, end = _clock(raw[0]), _clock(raw[1])
    if start is None or end is None or start == end:
        return None
    return start, end


def limits(cfg: dict | None = None) -> dict:
    """Limiti effettivi, con i valori non validi riportati nei limiti sicuri."""
    cfg = cfg if isinstance(cfg, dict) else config.load()
    raw = cfg.get("outbound_safety")
    raw = raw if isinstance(raw, dict) else {}
    result: dict = {}
    for key in BOUNDS:
        result[key] = _int_in(raw.get(key, DEFAULT_LIMITS[key]), key)
    window = _quiet_window(raw.get("quiet_hours", DEFAULT_LIMITS["quiet_hours"]))
    result["quiet_hours"] = (
        [window[0].strftime("%H:%M"), window[1].strftime("%H:%M")] if window else []
    )
    return result


def in_quiet_hours(moment: datetime, quiet: list[str]) -> bool:
    """True se `moment` cade nella fascia di silenzio (anche a cavallo di mezzanotte)."""
    window = _quiet_window(quiet)
    if window is None:
        return False
    start, end = window
    current = moment.time().replace(tzinfo=None)
    if start < end:
        return start <= current < end
    return current >= start or current < end


def _path(base: Path | None = None) -> Path:
    return Path(base or config.BASE) / STATE_NAME


def _load(base: Path | None = None) -> dict:
    try:
        data = json.loads(_path(base).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {"sends": {}}
    sends = data.get("sends") if isinstance(data.get("sends"), dict) else {}
    return {"sends": sends}


def _save(state: dict, base: Path | None = None) -> None:
    path = _path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _prune(state: dict, now_ts: float) -> None:
    horizon = now_ts - HISTORY_SECONDS
    for target in list(state["sends"]):
        entries = [e for e in state["sends"][target] if float(e.get("ts") or 0) > horizon]
        if entries:
            state["sends"][target] = entries[-MAX_ENTRIES_PER_TARGET:]
        else:
            state["sends"].pop(target, None)


def is_known_target(target: str, cfg: dict | None = None, base: Path | None = None) -> bool:
    """True solo per il titolare o per un numero che ha già una memoria/conversazione.

    È la difesa più importante contro il ban: scrivere a un numero sconosciuto
    (per esempio un refuso nel `owner_number`) è esattamente il pattern che
    WhatsApp tratta come messaggio a freddo.
    """
    digits = _digits(target)
    if len(digits) < 8 or len(digits) > 15:
        return False
    cfg = cfg if isinstance(cfg, dict) else config.load()
    if _digits(cfg.get("owner_number")) == digits:
        return True
    try:
        import memory

        # `memory.profile` restituisce sempre una struttura: "conosciuto" vuol
        # dire che quel numero ha davvero scritto (o che un operatore ci ha già
        # preso il controllo), non che il file esista.
        profile = memory.profile("+" + digits, base)
        if int(profile.get("messages_total") or 0) > 0:
            return True
        return bool((profile.get("handoff") or {}).get("active"))
    except Exception:
        return False


def _digest(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:16]


def check(
    target: str,
    text: str,
    kind: str = "reply",
    cfg: dict | None = None,
    base: Path | None = None,
    now: datetime | None = None,
) -> dict:
    """Decide se un messaggio può partire adesso. Non invia e non scrive stato."""
    if kind not in ("reply", "manual", "proactive"):
        raise ValueError("tipo di invio non valido")
    cfg = cfg if isinstance(cfg, dict) else config.load()
    settings = limits(cfg)
    digits = _digits(target)
    moment = now or datetime.now(config.resolve_timezone())
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=config.resolve_timezone())
    now_ts = moment.timestamp()
    result = {
        "allowed": True, "reason": "", "retry_after_seconds": 0, "target": "+" + digits,
        "kind": kind, "limits": settings,
    }

    def deny(reason: str, wait: float = 0) -> dict:
        result["allowed"] = False
        result["reason"] = reason
        result["retry_after_seconds"] = int(max(0, round(wait)))
        return result

    if len(digits) < 8 or len(digits) > 15:
        return deny("numero non valido: usa il formato +39…")
    if not is_known_target("+" + digits, cfg, base):
        return deny(
            "numero sconosciuto: scrivi solo al titolare o a chi ti ha già scritto "
            "(un numero a caso è un messaggio a freddo)"
        )
    if kind == "proactive" and settings["quiet_hours"] and in_quiet_hours(moment, settings["quiet_hours"]):
        start, end = settings["quiet_hours"]
        return deny(f"orario di silenzio {start}-{end}: il promemoria riparte dopo l'apertura")

    with _LOCK:
        state = _load(base)
        _prune(state, now_ts)
        entries = state["sends"].get("+" + digits, [])
        body_hash = _digest(text)
        duplicate = [e for e in entries if e.get("h") == body_hash]
        if duplicate:
            age = now_ts - float(duplicate[-1].get("ts") or 0)
            if age < settings["duplicate_window_seconds"]:
                return deny(
                    "testo identico già inviato a questo numero poco fa",
                    settings["duplicate_window_seconds"] - age,
                )
        if entries:
            age = now_ts - float(entries[-1].get("ts") or 0)
            if age < settings["min_gap_seconds"]:
                return deny(
                    "attendi qualche secondo tra due messaggi allo stesso numero",
                    settings["min_gap_seconds"] - age,
                )
        all_stamps = sorted(
            float(e.get("ts") or 0) for items in state["sends"].values() for e in items
        )
        recent = [ts for ts in all_stamps if now_ts - ts < 60]
        if len(recent) >= settings["max_per_minute"]:
            return deny(
                f"limite di {settings['max_per_minute']} messaggi al minuto raggiunto",
                60 - (now_ts - recent[0]),
            )
        hourly = [ts for ts in (float(e.get("ts") or 0) for e in entries) if now_ts - ts < 3600]
        if len(hourly) >= settings["max_per_hour_per_number"]:
            return deny(
                f"limite di {settings['max_per_hour_per_number']} messaggi all'ora "
                "raggiunto per questo numero",
                3600 - (now_ts - hourly[0]),
            )
    return result


def record(target: str, text: str, base: Path | None = None, now: datetime | None = None) -> dict:
    """Registra un invio riuscito, per far valere i limiti sui successivi."""
    moment = now or datetime.now(config.resolve_timezone())
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=config.resolve_timezone())
    target_key = "+" + _digits(target)
    with _LOCK:
        state = _load(base)
        _prune(state, moment.timestamp())
        state["sends"].setdefault(target_key, []).append(
            {"ts": moment.timestamp(), "h": _digest(text)}
        )
        state["sends"][target_key] = state["sends"][target_key][-MAX_ENTRIES_PER_TARGET:]
        _save(state, base)
        return state


def status(cfg: dict | None = None, base: Path | None = None,
           now: datetime | None = None) -> dict:
    """Riepilogo leggibile: limiti attivi e traffico delle ultime ore."""
    cfg = cfg if isinstance(cfg, dict) else config.load()
    moment = now or datetime.now(config.resolve_timezone())
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=config.resolve_timezone())
    now_ts = moment.timestamp()
    with _LOCK:
        state = _load(base)
        _prune(state, now_ts)
    per_target = {
        target: {
            "last_minute": sum(1 for e in items if now_ts - float(e.get("ts") or 0) < 60),
            "last_hour": sum(1 for e in items if now_ts - float(e.get("ts") or 0) < 3600),
        }
        for target, items in state["sends"].items()
    }
    return {
        "limits": limits(cfg),
        "quiet_now": bool(limits(cfg)["quiet_hours"]) and in_quiet_hours(moment, limits(cfg)["quiet_hours"]),
        "targets": per_target,
    }


def self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="outbound-safety-") as tmp:
        base = Path(tmp)
        cfg = {
            "owner_number": "+393331112222",
            "outbound_safety": {
                "min_gap_seconds": 3,
                "max_per_minute": 2,
                "max_per_hour_per_number": 3,
                "duplicate_window_seconds": 45,
                "quiet_hours": ["21:00", "08:00"],
            },
        }
        noon = datetime(2026, 11, 30, 12, 0, tzinfo=config.resolve_timezone())
        night = datetime(2026, 11, 30, 23, 0, tzinfo=config.resolve_timezone())

        # Il titolare e un contatto con memoria sono raggiungibili; un numero
        # mai visto no (è il caso del refuso nel owner_number).
        assert is_known_target("+393331112222", cfg, base) is True
        assert is_known_target("+393339998888", cfg, base) is False
        import memory

        memory.record("+393339998888", "user", "Ciao", base=base)
        assert is_known_target("+393339998888", cfg, base) is True

        first = check("+393339998888", "Ciao", kind="reply", cfg=cfg, base=base, now=noon)
        assert first["allowed"] is True, first
        record("+393339998888", "Ciao", base=base, now=noon)

        # Stesso testo entro la finestra: bloccato.
        duplicate = check("+393339998888", "Ciao", cfg=cfg, base=base,
                          now=noon + timedelta(seconds=5))
        assert duplicate["allowed"] is False and "identico" in duplicate["reason"], duplicate
        # Testo diverso ma troppo ravvicinato: bloccato dall'intervallo minimo.
        too_close = check("+393339998888", "Secondo", cfg=cfg, base=base,
                          now=noon + timedelta(seconds=1))
        assert too_close["allowed"] is False and too_close["retry_after_seconds"] > 0, too_close
        after_gap = check("+393339998888", "Secondo", cfg=cfg, base=base,
                          now=noon + timedelta(seconds=4))
        assert after_gap["allowed"] is True, after_gap

        # Tetto per minuto: due invii bastano a saturarlo.
        record("+393339998888", "Secondo", base=base, now=noon + timedelta(seconds=4))
        per_minute = check("+393331112222", "Promemoria", kind="manual", cfg=cfg, base=base,
                           now=noon + timedelta(seconds=10))
        assert per_minute["allowed"] is False and "al minuto" in per_minute["reason"], per_minute

        # Orario di silenzio: solo i messaggi proattivi, non le risposte.
        quiet = check("+393331112222", "Promemoria", kind="proactive", cfg=cfg, base=base, now=night)
        assert quiet["allowed"] is False and "silenzio" in quiet["reason"], quiet
        reply_at_night = check("+393331112222", "Risposta", kind="reply", cfg=cfg, base=base, now=night)
        assert reply_at_night["allowed"] is True, reply_at_night

        # Valori assurdi: riportati nei limiti, non accettati.
        clamped = limits({"outbound_safety": {
            "min_gap_seconds": -5, "max_per_minute": 0,
            "max_per_hour_per_number": 9999, "duplicate_window_seconds": "x",
            "quiet_hours": ["25:00", "08:00"],
        }})
        assert clamped["min_gap_seconds"] == 0, clamped
        assert clamped["max_per_minute"] == 1, clamped
        assert clamped["max_per_hour_per_number"] == 100, clamped
        assert clamped["duplicate_window_seconds"] == 45, clamped
        assert clamped["quiet_hours"] == [], clamped

        # Fascia che attraversa la mezzanotte e fascia diurna.
        assert in_quiet_hours(night, ["21:00", "08:00"]) is True
        assert in_quiet_hours(noon, ["21:00", "08:00"]) is False
        assert in_quiet_hours(noon, ["12:00", "14:00"]) is True
        assert in_quiet_hours(noon, []) is False

        state_file = base / STATE_NAME
        assert state_file.exists(), "lo stato deve essere scritto"
        assert (state_file.stat().st_mode & 0o777) == 0o600, oct(state_file.stat().st_mode)
        assert not list(base.glob("*.tmp")), "nessun file temporaneo lasciato indietro"
    print("OUTBOUND SAFETY SELF-TEST OK")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Regole anti-ban per gli invii WhatsApp")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--check", default="", help="numero da verificare")
    parser.add_argument("--text", default="", help="testo del messaggio")
    parser.add_argument("--kind", default="reply", choices=["reply", "manual", "proactive"])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.check:
        verdict = check(args.check, args.text, kind=args.kind)
        print(json.dumps(verdict, ensure_ascii=False, indent=2) if args.json
              else (("OK: " if verdict["allowed"] else "BLOCCATO: ") + (verdict["reason"] or "può partire")))
        return 0 if verdict["allowed"] else 1
    report = status()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        active = report["limits"]
        print(
            "limiti: {min_gap_seconds}s tra due messaggi · {max_per_minute}/minuto · "
            "{max_per_hour_per_number}/ora per numero · silenzio {quiet}".format(
                quiet="-".join(active["quiet_hours"]) or "disattivato", **active
            )
        )
        for target, counts in sorted(report["targets"].items()):
            print(f"  {target}: {counts['last_minute']} nell'ultimo minuto, {counts['last_hour']} nell'ora")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
