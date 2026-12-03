#!/usr/bin/env python3
"""Prova dal telefono in un comando solo.

Perché esiste: la guida chiedeva tre comandi in tre file diversi, più
`systemctl` e `journalctl` che esistono solo su Linux. Chi è su Windows (o non
sa in che cartella si trova) si fermava al primo comando. Qui il controllo è
uno, non fa rete, non stampa mai un segreto e dice per ogni pezzo se è pronto e
cosa manca, con il percorso esatto dove intervenire.

Nota per chi legge il codice e per CodeQL: i motori sono scoperti leggendo
anche `secrets.env`, quindi il report contiene **solo le etichette costanti**
`ok`/`manca` (`_label`), mai il valore o un booleano derivato dal valore. È il
motivo per cui i confronti qui sotto sono su stringhe e non su `True`/`False`.

Uso:
    python3 phone_check.py                  # stato: motori, canale, cartelle
    python3 phone_check.py vocale.ogg       # stato + lettura vera del file
    python3 phone_check.py --json
    python3 phone_check.py --self-test
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from pathlib import Path

import channels
import config
import media

ROOT = Path(__file__).resolve().parent

OK = "ok"
MISSING = "manca"


def _label(present: bool) -> str:
    """Etichetta costante: il dato che l'ha decisa non esce da questa funzione."""
    return OK if present else MISSING


def _system_label() -> str:
    """Sistema in una riga: serve a capire se `systemctl` può esistere."""
    system = platform.system()
    if system == "Linux":
        release = platform.release().lower()
        if os.environ.get("WSL_DISTRO_NAME") or "microsoft" in release:
            return "Linux su WSL (Windows)"
        return "Linux"
    return system or "sconosciuto"


def pdf_reader_ready() -> bool:
    """True se `pypdf` è importabile: senza, un PDF di testo non viene letto."""
    try:
        import pypdf  # noqa: F401
    except Exception:
        return False
    return True


def _secrets_file() -> Path:
    return config.BASE / "secrets.env"


def fixes(report: dict) -> list[str]:
    """Cosa fare, in ordine, per rendere leggibili vocale, foto e PDF.

    Ogni voce è un'azione o un comando vero, non un consiglio generico: chi
    legge deve poterlo copiare. Niente carta di credito: le due chiavi citate
    hanno un piano gratuito e il motore locale non richiede alcuna chiave.
    """
    steps: list[str] = []
    engines = report["engines"]
    secrets = report["secrets_file"]

    if engines["ffmpeg"] != OK:
        steps.append("installa ffmpeg:  sudo apt install ffmpeg   (Debian/Ubuntu, anche dentro WSL)")
    if report["ready"]["audio"] != OK:
        if engines["whisper_bin"] != OK or engines["whisper_model"] != OK:
            steps.append(
                "whisper.cpp (gratis, nessuna chiave): imposta GINA_WHISPER_BIN al binario "
                "e GINA_WHISPER_MODEL al file del modello"
            )
        if engines["transcribe"]["groq"] != OK:
            steps.append(f"oppure aggiungi  GROQ_API_KEY=...  in {secrets}")
        if engines["transcribe"]["gemini"] != OK:
            steps.append(f"oppure aggiungi  GEMINI_API_KEY=...  in {secrets}  (vale per vocali, foto e PDF scansionati)")
    if report["ready"]["image"] != OK:
        if engines["ocr"]["tesseract"] != OK:
            steps.append(
                "OCR locale (gratis):  sudo apt install tesseract-ocr tesseract-ocr-ita "
                "poppler-utils"
            )
        if engines["ocr"]["gemini"] != OK:
            steps.append(f"oppure aggiungi  GEMINI_API_KEY=...  in {secrets}  (vale per vocali, foto e PDF scansionati)")
    if report["ready"]["pdf"] != OK:
        steps.append("PDF:  python3 -m pip install -r requirements.txt   (serve pypdf)")
    if report["ready"]["pdf_scan"] != OK:
        if engines["pdf_ocr"]["local"] != OK and engines["ocr"]["tesseract"] == OK:
            # tesseract c'è già: manca solo chi trasforma le pagine in immagini.
            steps.append("PDF scansionati:  sudo apt install poppler-utils")
        if engines["pdf_ocr"]["gemini"] != OK:
            steps.append(f"oppure aggiungi  GEMINI_API_KEY=...  in {secrets}  (vale per vocali, foto e PDF scansionati)")
    if report["channel"]["configured"] != OK:
        steps.append(
            "canale WhatsApp:  bash scripts/install.sh   e poi riavvia il gateway "
            "(su Linux: systemctl --user restart openclaw-gateway)"
        )
    if report["os"].startswith("Windows"):
        steps.append(
            "sei su Windows senza WSL: la segreteria gira su Linux. Apri Ubuntu/WSL e "
            "rilancia lo stesso comando, oppure: wsl -e bash -lc 'cd ~/.openclaw/secretary "
            "&& python3 phone_check.py'"
        )
    # Deduplica mantenendo l'ordine: la chiave Gemini può comparire due volte.
    unique: list[str] = []
    for step in steps:
        if step not in unique:
            unique.append(step)
    return unique


def collect(providers: dict | None = None, channel: dict | None = None) -> dict:
    """Fotografia dello stato: solo etichette costanti, nessun valore di segreto."""
    providers = providers if providers is not None else media.providers()
    channel = channel if channel is not None else channels.status()
    engines = {
        "transcribe": {
            name: _label(providers["transcribe"][name]) for name in ("local", "groq", "gemini")
        },
        "ocr": {name: _label(providers["ocr"][name]) for name in ("tesseract", "gemini")},
        # Assente nei dizionari vecchi (test, chiamate esterne): non si inventa.
        "pdf_ocr": {
            name: _label(bool((providers.get("pdf_ocr") or {}).get(name)))
            for name in ("local", "gemini")
        },
        "ffmpeg": _label(providers["ffmpeg"]),
        "whisper_bin": _label(providers["whisper_bin"]),
        "whisper_model": _label(providers["whisper_model"]),
    }
    active = str(channel.get("active") or "openclaw")
    configured = bool(channel["channels"].get(active, {}).get("configured"))
    report = {
        "os": _system_label(),
        "python": platform.python_version(),
        "folder": str(ROOT),
        "base": str(config.BASE),
        "secrets_file": str(_secrets_file()),
        "secrets_present": "trovato" if _secrets_file().is_file() else "assente",
        "config_file": str(config.DEFAULT_CONFIG_PATH),
        "config_present": "trovato" if config.DEFAULT_CONFIG_PATH.is_file() else "assente",
        "engines": engines,
        "channel": {"active": active, "configured": _label(configured)},
    }
    anysound = [name for name in ("local", "groq", "gemini") if engines["transcribe"][name] == OK]
    anyocr = [name for name in ("tesseract", "gemini") if engines["ocr"][name] == OK]
    report["ready"] = {
        "audio": _label(bool(anysound)),
        "image": _label(bool(anyocr)),
        "pdf": _label(pdf_reader_ready()),
        "pdf_scan": _label(
            engines["pdf_ocr"]["local"] == OK or engines["pdf_ocr"]["gemini"] == OK
        ),
    }
    report["fixes"] = fixes(report)
    return report


def _mark(state: str) -> str:
    return "[x]" if state == OK else "[ ]"


def render(report: dict) -> str:
    """Versione leggibile: cosa è pronto, cosa manca, cosa fare adesso."""
    engines = report["engines"]
    lines = [
        "Prova dal telefono - stato in un comando",
        f"Cartella:  {report['folder']}",
        f"Sistema:   {report['os']} - Python {report['python']}",
        f"Config:    {report['config_file']} ({report['config_present']})",
        f"Segreti:   {report['secrets_file']} ({report['secrets_present']})",
        f"Canale:    {report['channel']['active']}"
        f" ({'configurato' if report['channel']['configured'] == OK else 'non configurato'})",
        "",
        "Vocali (trascrizione): " + ("PRONTO" if report["ready"]["audio"] == OK else "NON PRONTO"),
        f"  {_mark(engines['transcribe']['local'])} locale whisper.cpp + ffmpeg",
        f"  {_mark(engines['ffmpeg'])} ffmpeg presente (serve al motore locale)",
        f"  {_mark(engines['transcribe']['groq'])} Groq (GROQ_API_KEY)",
        "",
        "Foto (OCR): " + ("PRONTO" if report["ready"]["image"] == OK else "NON PRONTO"),
        f"  {_mark(engines['ocr']['tesseract'])} tesseract locale",
        f"  {_mark(engines['ocr']['gemini'])} Google (GEMINI_API_KEY)",
        "",
        "PDF: " + ("PRONTO (pypdf installato)" if report["ready"]["pdf"] == OK
                   else "NON PRONTO (manca pypdf)"),
        "PDF scansionati (solo immagine): "
        + ("PRONTO" if report["ready"]["pdf_scan"] == OK else "NON PRONTO"),
        f"  {_mark(engines['pdf_ocr']['local'])} poppler-utils + tesseract locale",
        f"  {_mark(engines['pdf_ocr']['gemini'])} Google (GEMINI_API_KEY)",
        "",
    ]
    missing = [label for key, label in (("audio", "vocali"), ("image", "immagini"),
                                        ("pdf", "PDF"), ("pdf_scan", "PDF scansionati"))
               if report["ready"][key] != OK]
    if missing:
        lines.append("Esito: non ancora pronto - manca: " + ", ".join(missing) + ".")
    else:
        lines.append(
            "Esito: pronto. Manda un vocale, una foto e un PDF dal telefono; "
            "per provare un file dal PC: python3 phone_check.py /percorso/file"
        )
    if report["fixes"]:
        lines.append("")
        lines.append("Cosa fare adesso, in ordine:")
        for index, step in enumerate(report["fixes"], 1):
            lines.append(f"  {index}. {step}")
    return "\n".join(lines)


def read_file(path: str, language: str = "it") -> dict:
    """Legge davvero il file con la stessa catena della segreteria."""
    verdict = media.process(path, language)
    return {
        "path": str(path),
        "status": verdict.get("status", ""),
        "kind": verdict.get("kind", ""),
        "engine": verdict.get("engine", ""),
        "chars": verdict.get("chars", 0),
        "blocked": bool(verdict.get("blocked")),
        "read": bool(verdict.get("read")),
        "summary": media.summary(verdict),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Un comando per capire perché vocale, foto o PDF non vengono letti"
    )
    parser.add_argument("path", nargs="?", default="", help="file da leggere adesso (facoltativo)")
    parser.add_argument("--language", default="it")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    report = collect()
    result = None
    if args.path:
        try:
            result = read_file(args.path, args.language)
        except Exception as exc:  # percorso inesistente, troppo grande, tipo ignoto
            result = {
                "path": str(args.path),
                "status": "error",
                "summary": f"non leggibile: {str(exc)[:200]}",
                "read": False,
                "blocked": False,
            }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render(report))
        if result:
            print("")
            print(f"File {result['path']}: {result['summary']}")

    if result:
        return 0 if result["read"] and not result["blocked"] else 1
    return 0 if all(state == OK for state in report["ready"].values()) else 1


def self_test() -> int:
    """Verifica il rendering con motori finti: niente rete, niente chiavi."""
    empty = {
        "transcribe": {"local": False, "groq": False, "gemini": False},
        "ocr": {"tesseract": False, "gemini": False},
        "pdf_ocr": {"local": False, "gemini": False},
        "ffmpeg": False,
        "whisper_bin": False,
        "whisper_model": False,
    }
    channel = {"active": "openclaw", "channels": {"openclaw": {"configured": False}}}
    report = collect(empty, channel)
    text = render(report)
    checks = [
        ("sezione vocali", "Vocali (trascrizione): NON PRONTO" in text),
        ("sezione foto", "Foto (OCR): NON PRONTO" in text),
        ("sezione PDF scansionati", "PDF scansionati (solo immagine): NON PRONTO" in text),
        ("esito negativo", "non ancora pronto" in text),
        ("passi presenti", "Cosa fare adesso" in text),
        ("chiavi suggerite", "GROQ_API_KEY" in text and "GEMINI_API_KEY" in text),
    ]
    full = {
        "transcribe": {"local": True, "groq": False, "gemini": False},
        "ocr": {"tesseract": True, "gemini": False},
        "pdf_ocr": {"local": True, "gemini": False},
        "ffmpeg": True,
        "whisper_bin": True,
        "whisper_model": True,
    }
    ready_text = render(collect(full, {"active": "openclaw",
                                       "channels": {"openclaw": {"configured": True}}}))
    checks.append(("esito positivo", "Esito: pronto" in ready_text))

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    if failed:
        print(f"self-test fallito: {', '.join(failed)}")
        return 1
    print(f"self-test ok ({len(checks)} controlli)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
