#!/usr/bin/env python3
"""Prova dal telefono in un comando solo.

Perché esiste: la guida chiedeva tre comandi in tre file diversi, più
`systemctl` e `journalctl` che esistono solo su Linux. Chi è su Windows (o non
sa in che cartella si trova) si fermava al primo comando. Qui il controllo è
uno, non fa rete, non stampa mai un segreto e dice per ogni pezzo se è pronto e
cosa manca, con il percorso esatto dove intervenire.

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
    providers = report["providers"]
    secrets = report["secrets_file"]

    if not providers["ffmpeg"]:
        steps.append("installa ffmpeg:  sudo apt install ffmpeg   (Debian/Ubuntu, anche dentro WSL)")
    if not report["transcribe"]:
        if not (providers["whisper_bin"] and providers["whisper_model"]):
            steps.append(
                "whisper.cpp (gratis, nessuna chiave): imposta GINA_WHISPER_BIN al binario "
                "e GINA_WHISPER_MODEL al file del modello"
            )
        if not providers["transcribe"]["groq"]:
            steps.append(f"oppure aggiungi  GROQ_API_KEY=...  in {secrets}")
        if not providers["transcribe"]["gemini"]:
            steps.append(f"oppure aggiungi  GEMINI_API_KEY=...  in {secrets}  (vale per vocali e foto)")
    if not report["ocr"]:
        if not providers["ocr"]["tesseract"]:
            steps.append(
                "OCR locale (gratis):  sudo apt install tesseract-ocr tesseract-ocr-ita"
            )
        if not providers["ocr"]["gemini"]:
            steps.append(f"oppure aggiungi  GEMINI_API_KEY=...  in {secrets}  (vale per vocali e foto)")
    if not report["pdf"]:
        steps.append("PDF:  python3 -m pip install -r requirements.txt   (serve pypdf)")
    if not report["channel"]["channels"]["openclaw"]["configured"]:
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
    """Fotografia dello stato, senza rete e senza valori dei segreti."""
    providers = providers if providers is not None else media.providers()
    channel = channel if channel is not None else channels.status()
    transcribe = [name for name in ("local", "groq", "gemini") if providers["transcribe"][name]]
    ocr = [name for name in ("tesseract", "gemini") if providers["ocr"][name]]
    report = {
        "os": _system_label(),
        "python": platform.python_version(),
        "folder": str(ROOT),
        "base": str(config.BASE),
        "secrets_file": str(_secrets_file()),
        "secrets_present": _secrets_file().is_file(),
        "config_file": str(config.DEFAULT_CONFIG_PATH),
        "config_present": config.DEFAULT_CONFIG_PATH.is_file(),
        "providers": providers,
        "transcribe": transcribe,
        "ocr": ocr,
        "pdf": pdf_reader_ready(),
        "channel": channel,
    }
    report["ready"] = {
        "audio": bool(transcribe),
        "image": bool(ocr),
        "pdf": report["pdf"],
    }
    report["fixes"] = fixes(report)
    return report


def _mark(ok: bool) -> str:
    return "[x]" if ok else "[ ]"


def render(report: dict) -> str:
    """Versione leggibile: cosa è pronto, cosa manca, cosa fare adesso."""
    providers = report["providers"]
    lines = [
        "Prova dal telefono - stato in un comando",
        f"Cartella:  {report['folder']}",
        f"Sistema:   {report['os']} - Python {report['python']}",
        f"Config:    {report['config_file']} ({'trovato' if report['config_present'] else 'assente'})",
        f"Segreti:   {report['secrets_file']} ({'trovato' if report['secrets_present'] else 'assente'})",
        f"Canale:    {report['channel']['active']}"
        f" ({'configurato' if report['channel']['channels'][report['channel']['active']]['configured'] else 'non configurato'})",
        "",
        "Vocali (trascrizione): " + ("PRONTO" if report["ready"]["audio"] else "NON PRONTO"),
        f"  {_mark(providers['transcribe']['local'])} locale whisper.cpp + ffmpeg",
        f"  {_mark(providers['ffmpeg'])} ffmpeg presente (serve al motore locale)",
        f"  {_mark(providers['transcribe']['groq'])} Groq (GROQ_API_KEY)",
        "",
        "Foto (OCR): " + ("PRONTO" if report["ready"]["image"] else "NON PRONTO"),
        f"  {_mark(providers['ocr']['tesseract'])} tesseract locale",
        f"  {_mark(providers['ocr']['gemini'])} Google (GEMINI_API_KEY)",
        "",
        "PDF: " + ("PRONTO (pypdf installato)" if report["pdf"] else "NON PRONTO (manca pypdf)"),
        "",
    ]
    missing = [label for key, label in (("audio", "vocali"), ("image", "immagini"), ("pdf", "PDF"))
               if not report["ready"][key]]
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
    if args.path:
        try:
            report["file"] = read_file(args.path, args.language)
        except Exception as exc:  # percorso inesistente, troppo grande, tipo ignoto
            report["file"] = {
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
        result = report.get("file")
        if result:
            print("")
            print(f"File {result['path']}: {result['summary']}")

    if report.get("file"):
        return 0 if report["file"]["read"] and not report["file"]["blocked"] else 1
    return 0 if all(report["ready"].values()) else 1


def self_test() -> int:
    """Verifica il rendering con motori finti: niente rete, niente chiavi."""
    empty = {
        "transcribe": {"local": False, "groq": False, "gemini": False},
        "ocr": {"tesseract": False, "gemini": False},
        "ffmpeg": False,
        "whisper_bin": False,
        "whisper_model": False,
    }
    channel = {"active": "openclaw", "channels": {"openclaw": {"configured": False}}}
    report = {
        "os": "Linux",
        "python": "3.x",
        "folder": "/tmp/segreteria",
        "base": "/tmp/segreteria",
        "secrets_file": "/tmp/segreteria/secrets.env",
        "secrets_present": False,
        "config_file": "/tmp/config.json",
        "config_present": False,
        "providers": empty,
        "transcribe": [],
        "ocr": [],
        "pdf": False,
        "channel": channel,
    }
    report["ready"] = {"audio": False, "image": False, "pdf": False}
    report["fixes"] = fixes(report)
    text = render(report)
    checks = [
        ("sezione vocali", "Vocali (trascrizione): NON PRONTO" in text),
        ("sezione foto", "Foto (OCR): NON PRONTO" in text),
        ("esito negativo", "non ancora pronto" in text),
        ("passi presenti", "Cosa fare adesso" in text),
        ("chiavi suggerite", "GROQ_API_KEY" in text and "GEMINI_API_KEY" in text),
    ]
    full = dict(report)
    full["providers"] = {
        "transcribe": {"local": True, "groq": False, "gemini": False},
        "ocr": {"tesseract": True, "gemini": False},
        "ffmpeg": True,
        "whisper_bin": True,
        "whisper_model": True,
    }
    full["transcribe"], full["ocr"], full["pdf"] = ["local"], ["tesseract"], True
    full["ready"] = {"audio": True, "image": True, "pdf": True}
    full["fixes"] = fixes(full)
    ready_text = render(full)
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
