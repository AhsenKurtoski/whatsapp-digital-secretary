#!/usr/bin/env python3
"""Controllo licenze delle dipendenze dichiarate.

Il progetto distribuisce il software: una dipendenza copyleft forte (GPL, AGPL,
SSPL, Commons Clause, CC-BY-NC) cambierebbe le condizioni di distribuzione
dell'intero prodotto, e una licenza "sconosciuta" è un rischio che nessuno ha
valutato. Questo script legge le dipendenze Python di ``requirements.txt`` e le
dipendenze JavaScript dei ``package.json`` del repository, chiede i metadati
installati e fallisce su licenze vietate o non riconosciute.

Le licenze ammesse sono permissive (MIT, Apache, BSD, ISC, PSF, Unlicense,
Zlib, 0BSD) più MPL-2.0, che è copyleft a livello di file e non si propaga al
codice che la usa. LGPL è segnalata per revisione, non vietata: dipende da come
viene distribuita la libreria.

Uso:
    python3 scripts/license_check.py
    python3 scripts/license_check.py --json
    python3 scripts/license_check.py --self-test
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENT_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

ALLOWED = (
    "mit", "apache", "bsd", "isc", "psf", "python software foundation",
    "unlicense", "mpl-2.0", "mozilla public license 2.0", "0bsd", "zlib",
)
FORBIDDEN = (
    "agpl", "sspl", "server side public license", "commons clause",
    "cc-by-nc", "noncommercial", "non-commercial",
)
REVIEW = ("lgpl", "lesser general public license")


def classify(license_text: str, classifiers: tuple[str, ...] = ()) -> str:
    """Ritorna ``allowed``, ``forbidden``, ``review`` o ``unknown``."""
    blob = " ".join([license_text or "", *classifiers]).lower()
    if not blob.strip():
        return "unknown"
    if any(token in blob for token in FORBIDDEN):
        return "forbidden"
    if any(token in blob for token in REVIEW):
        return "review"
    if any(token in blob for token in ALLOWED):
        return "allowed"
    # GPL da solo dopo AGPL/LGPL: "gpl" è contenuto in "lgpl" e "agpl",
    # quindi si controlla per ultimo.
    if re.search(r"\bgpl\b|general public license", blob):
        return "forbidden"
    return "unknown"


def requirements(path: Path) -> list[str]:
    names: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        body = line.split("#", 1)[0].strip()
        if not body or body.startswith("-"):
            continue
        match = REQUIREMENT_RE.match(body)
        if match:
            names.append(match.group(1))
    return names


def js_dependencies(path: Path) -> list[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    deps = dict(data.get("dependencies") or {})
    deps.update(data.get("optionalDependencies") or {})
    return sorted(deps)


def _metadata_license(name: str) -> tuple[str, tuple[str, ...]]:
    dist = metadata.distribution(name)
    meta = dist.metadata
    text = ""
    for key in ("License-Expression", "License"):
        value = meta.get(key)
        if value and len(str(value)) < 500:
            text = str(value)
            break
    classifiers = tuple(
        str(item) for item in meta.get_all("Classifier") or ()
        if str(item).startswith("License ::")
    )
    return text, classifiers


def audit(
    names: list[str],
    resolver=_metadata_license,
) -> dict:
    rows = []
    for name in names:
        try:
            text, classifiers = resolver(name)
        except metadata.PackageNotFoundError:
            rows.append({"name": name, "status": "unknown", "license": "",
                         "detail": "distribuzione non installata"})
            continue
        except Exception as exc:  # metadati rotti: non si indovina
            rows.append({"name": name, "status": "unknown", "license": "",
                         "detail": str(exc)[:160]})
            continue
        status = classify(text, classifiers)
        rows.append({
            "name": name,
            "status": status,
            "license": (text or "; ".join(classifiers))[:200],
            "detail": "",
        })
    problems = [row for row in rows if row["status"] in {"forbidden", "unknown"}]
    return {"ok": not problems, "rows": rows, "problems": problems}


def check(root: Path | None = None) -> dict:
    base = Path(root or ROOT)
    names = requirements(base / "requirements.txt") if (base / "requirements.txt").is_file() else []
    for package in sorted(base.glob("*/package.json")) + sorted(base.glob("package.json")):
        names.extend(js_dependencies(package))
    seen: list[str] = []
    for name in names:
        if name not in seen:
            seen.append(name)
    return audit(seen)


def self_test() -> int:
    assert classify("MIT License") == "allowed"
    assert classify("Apache Software License") == "allowed"
    assert classify("BSD-3-Clause") == "allowed"
    assert classify("", ("License :: OSI Approved :: MIT License",)) == "allowed"
    assert classify("GNU General Public License v3") == "forbidden"
    assert classify("GNU Affero General Public License v3") == "forbidden"
    assert classify("GNU Lesser General Public License v2.1") == "review"
    assert classify("") == "unknown"
    assert audit(["finto"], resolver=lambda name: ("MIT License", ()))["ok"] is True
    assert audit(["finto"], resolver=lambda name: ("GPL-3.0", ()))["ok"] is False
    print("LICENSE CHECK SELF-TEST OK")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Licenze delle dipendenze")
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    report = check(Path(args.root))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for row in report["rows"]:
            print(f"  {row['status']:<9} {row['name']}: {row['license'] or row['detail']}")
        if report["ok"]:
            print(f"LICENSE CHECK OK: {len(report['rows'])} dipendenze permissive")
        else:
            for row in report["problems"]:
                print(f"  FAIL {row['name']}: {row['status']} ({row['license'] or row['detail']})")
            print("LICENSE CHECK FALLITO: licenza vietata o sconosciuta da valutare")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
