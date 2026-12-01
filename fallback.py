#!/usr/bin/env python3
"""Risposte di riserva deterministiche: quando qualcosa non funziona.

Perché esiste: con un modello lento, un fornitore in errore o un vocale che non
si riesce a trascrivere, il rischio non è "nessuna risposta" ma **una risposta
inventata**. Questo modulo produce testi brevi, veri e ripetibili, presi solo
dalla configurazione dell'attività: nessun prezzo, nessun orario, nessuna
disponibilità, nessuna promessa di tempi. Sono l'ultimo anello della catena,
dopo il modello e dopo i fornitori di riserva.

Regole:

- **Niente dettagli tecnici al cliente.** Mai "provider", "modello", "API",
  "rate limit", "errore 500": il cliente deve sapere cosa succede e cosa fare.
- **Niente dati inventati.** I testi non contengono numeri, prezzi o orari: solo
  l'attività e la richiesta di ripetere o scrivere.
- **Una nota per il titolare.** Ogni riserva produce anche un riepilogo
  operativo, con il numero del cliente e il motivo, per la dashboard.

Uso:
    python3 fallback.py --kind unavailable --lang it
    python3 fallback.py --self-test
"""
from __future__ import annotations

import argparse
import json
import re
import sys

MAX_LINES = 3

# Chiavi: ciò che è andato storto, non il nome del componente che è andato
# storto. Il cliente riceve un testo umano, la dashboard il motivo tecnico.
KINDS = ("unavailable", "media_unread", "image_unread", "busy", "off_hours", "file_blocked")

REPLIES: dict[str, dict[str, str]] = {
    "unavailable": {
        "it": (
            "Ciao, in questo momento non riesco a completare la risposta. "
            "Ho preso nota della tua richiesta: ti rispondo appena possibile."
        ),
        "en": (
            "Hi, I can't complete the reply right now. "
            "I've noted your request: I'll get back to you as soon as I can."
        ),
    },
    "media_unread": {
        "it": (
            "Ho ricevuto il vocale ma non riesco ad ascoltarlo bene. "
            "Puoi scrivermi in due righe cosa ti serve? Così non perdo nessun dettaglio."
        ),
        "en": (
            "I got your voice note but I can't listen to it properly. "
            "Could you write what you need in two lines? That way I won't miss anything."
        ),
    },
    "image_unread": {
        "it": (
            "Ho ricevuto l'immagine ma non riesco a leggerla. "
            "Puoi scrivermi cosa c'è scritto, oppure rimandarla più nitida?"
        ),
        "en": (
            "I got the picture but I can't read it. "
            "Could you type what it says, or send a clearer one?"
        ),
    },
    "busy": {
        "it": (
            "Sto ricevendo molte richieste in questo momento. "
            "Ho preso nota della tua e ti rispondo appena possibile."
        ),
        "en": (
            "I'm getting a lot of requests right now. "
            "I've noted yours and I'll reply as soon as I can."
        ),
    },
    "off_hours": {
        "it": "Fuori orario: ho preso nota della tua richiesta. Ti rispondiamo appena possibile.",
        "en": "We're closed right now: I've noted your request. We'll reply as soon as we can.",
    },
    "file_blocked": {
        "it": (
            "Ho ricevuto il file ma non posso usarlo per questa richiesta. "
            "Scrivimi in due righe cosa ti serve e procediamo."
        ),
        "en": (
            "I got the file but I can't use it for this request. "
            "Tell me in two lines what you need and we'll go ahead."
        ),
    },
}

OWNER_NOTES: dict[str, dict[str, str]] = {
    "unavailable": {
        "it": "Il modello non ha risposto: il cliente ha ricevuto la risposta di riserva. Serve una risposta a mano.",
        "en": "The model didn't answer: the customer got the fallback reply. A manual reply is needed.",
    },
    "media_unread": {
        "it": "Vocale non trascritto: il cliente è stato invitato a scrivere. Se il messaggio era urgente, serve ascoltarlo a mano.",
        "en": "Voice note not transcribed: the customer was asked to write. If it was urgent, listen to it manually.",
    },
    "image_unread": {
        "it": "Immagine non letta: il cliente è stato invitato a scrivere cosa contiene.",
        "en": "Image not read: the customer was asked to type what it contains.",
    },
    "busy": {
        "it": "Troppe richieste in parallelo: il cliente ha ricevuto la risposta di attesa.",
        "en": "Too many parallel requests: the customer got the holding reply.",
    },
    "off_hours": {
        "it": "Messaggio fuori orario: il cliente ha ricevuto la risposta di chiusura.",
        "en": "Out-of-hours message: the customer got the closing reply.",
    },
    "file_blocked": {
        "it": "File bloccato dal controllo di sicurezza: non è stato eseguito nulla. Verifica con il cliente cosa conteneva.",
        "en": "File blocked by the security check: nothing was executed. Check with the customer what it contained.",
    },
}

# Parole che non devono mai comparire in un messaggio al cliente: sono dettagli
# dell'infrastruttura e, nella migliore delle ipotesi, confondono.
FORBIDDEN = (
    "provider", "modello", "model", "api", "rate limit", "token", "server",
    "errore 5", "error 5", "eccezione", "exception", "timeout", "openclaw",
)


def language(value: str | None) -> str:
    return "en" if str(value or "").strip().lower().startswith("en") else "it"


def reply(kind: str, lang: str = "it", business: str = "") -> str:
    """Testo di riserva per `kind`; `unavailable` per chiavi sconosciute.

    Il nome dell'attività viene usato solo se presente in configurazione e non
    contiene già il testo di riserva: nessun segnaposto lasciato al cliente.
    """
    chosen = str(kind or "").strip()
    lang = language(lang)
    texts = REPLIES.get(chosen) or REPLIES["unavailable"]
    text = texts[lang]
    name = str(business or "").strip()
    if name and chosen == "unavailable":
        text = f"{name}: {text}"
    return text


def for_verdict(verdict: dict, lang: str = "it", business: str = "") -> str:
    """Sceglie la riserva giusta da un verdetto di `media.py` o `pdf_scan.py`."""
    kind = str((verdict or {}).get("kind") or "")
    status = str((verdict or {}).get("status") or "")
    if (verdict or {}).get("blocked"):
        return reply("file_blocked", lang, business)
    if kind == "audio":
        return reply("media_unread", lang, business)
    if kind == "image":
        return reply("image_unread", lang, business)
    if status in {"unavailable", "error", "no_text"}:
        return reply("unavailable", lang, business)
    return reply("unavailable", lang, business)


def owner_note(kind: str, phone: str = "", reason: str = "", name: str = "",
               lang: str = "it") -> str:
    """Riepilogo per il titolare: numero, nome e motivo, senza contenuto letto.

    Il motivo tecnico resta tra parentesi e non contiene mai il testo del
    cliente: la dashboard mostra che serve un intervento, non il materiale.
    """
    lang = language(lang)
    texts = OWNER_NOTES.get(str(kind or "").strip()) or OWNER_NOTES["unavailable"]
    parts = [texts[lang]]
    who = " ".join(part for part in (str(name or "").strip(), str(phone or "").strip()) if part)
    if who:
        parts.append(("Cliente: " if lang == "it" else "Customer: ") + who)
    detail = re.sub(r"\s+", " ", str(reason or "")).strip()[:200]
    if detail:
        parts.append(("Motivo tecnico: " if lang == "it" else "Technical reason: ") + detail)
    return "\n".join(parts)


def clean(text: str, max_lines: int = MAX_LINES) -> bool:
    """True se il testo è utilizzabile come risposta al cliente.

    Usato dai test e da chi vuole validare un testo prima dell'invio: niente
    dettagli tecnici, niente muri di testo, niente righe vuote in mezzo.
    """
    body = str(text or "").strip()
    if not body:
        return False
    lowered = body.lower()
    if any(word in lowered for word in FORBIDDEN):
        return False
    lines = [line for line in body.splitlines() if line.strip()]
    return 0 < len(lines) <= max_lines


def self_test() -> int:
    failures: list[str] = []
    for kind in KINDS:
        for lang in ("it", "en"):
            text = reply(kind, lang)
            if not clean(text):
                failures.append(f"{kind}/{lang}: non pulito → {text!r}")
            if re.search(r"\d", text):
                failures.append(f"{kind}/{lang}: contiene numeri → {text!r}")
            if kind != "off_hours" and len(text) > 220:
                failures.append(f"{kind}/{lang}: troppo lungo ({len(text)})")
    if reply("sconosciuto") != REPLIES["unavailable"]["it"]:
        failures.append("chiave sconosciuta non ricade su unavailable")
    if for_verdict({"kind": "audio", "status": "unavailable"}) != REPLIES["media_unread"]["it"]:
        failures.append("vocale non letto non usa la riserva audio")
    if for_verdict({"kind": "image", "status": "no_text"}) != REPLIES["image_unread"]["it"]:
        failures.append("immagine non letta non usa la riserva immagine")
    if for_verdict({"kind": "pdf", "status": "blocked", "blocked": True}) != REPLIES["file_blocked"]["it"]:
        failures.append("file bloccato non usa la riserva dedicata")
    note = owner_note("media_unread", "+393331112222", "nessun motore", "Mario")
    if "+393331112222" not in note or "Mario" not in note or "Motivo tecnico" not in note:
        failures.append(f"nota per il titolare incompleta → {note!r}")
    if clean("Il provider ha risposto con un errore 500"):
        failures.append("testo con dettagli tecnici considerato pulito")
    if clean("\n".join(["riga"] * 5)):
        failures.append("muro di testo considerato pulito")
    if failures:
        for item in failures:
            print("FALLBACK SELF-TEST FAIL: " + item, file=sys.stderr)
        return 1
    print(f"FALLBACK SELF-TEST OK: {len(KINDS)} riserve in due lingue, senza numeri né dettagli tecnici")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Risposte di riserva deterministiche")
    parser.add_argument("--kind", default="unavailable", choices=KINDS)
    parser.add_argument("--lang", default="it")
    parser.add_argument("--phone", default="")
    parser.add_argument("--reason", default="")
    parser.add_argument("--owner-note", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.owner_note:
        text = owner_note(args.kind, args.phone, args.reason, lang=args.lang)
    else:
        text = reply(args.kind, args.lang)
    print(json.dumps({"kind": args.kind, "text": text}, ensure_ascii=False)
          if args.json else text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
