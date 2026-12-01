#!/usr/bin/env python3
"""Rileva installazioni vecchie: persona del bot e guardia aggiornata.

`git pull` aggiorna il repository, **non** la copia installata in
`~/.openclaw/secretary` né la persona generata in `~/.openclaw/workspace/AGENTS.md`.
Senza un controllo, un'installazione esistente continua a girare con la persona
vecchia e con il plugin di guardia vecchio: il bot non conosce le nuove regole
sul contenuto non fidato e i messaggi di cortesia tornano a partire a vuoto.

Due sorgenti di verità, in quest'ordine:

1. **Il repository**, se disponibile (`--repo` o `GINA_REPO`): confronto diretto
   degli hash dei file installati con i sorgenti. È il controllo da lanciare
   dopo `git pull`, prima di reinstallare.
2. **`versions.json`** scritto da `scripts/install.sh`: hash e versione persona
   al momento dell'installazione. Serve quando il repository non c'è più (la
   copia installata è autonoma) e rileva file modificati o installazioni
   incomplete.

La persona ha un marcatore leggibile (`<!-- persona-version: N -->`) così la
versione si legge dal file installato senza indovinare.

Uso:
    python3 upgrade.py --check                 # exit 1 se qualcosa è vecchio
    python3 upgrade.py --check --repo ~/whatsapp-digital-secretary
    python3 upgrade.py --write-record --repo . # lo fa scripts/install.sh
    python3 upgrade.py --self-test
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

# Va incrementato quando cambia una regola della persona. Un test verifica che
# coincida con il marcatore in persona_template.md.
PERSONA_VERSION = 3
PERSONA_MARKER = re.compile(r"persona-version:\s*(\d+)")
RECORD_NAME = "versions.json"
SCHEMA = 1

# File che contengono le difese dimostrabili: se restano indietro, il bot
# racconta un comportamento che il codice non ha più.
COMPONENTS = (
    "prompt_firewall.py",
    "pdf_scan.py",
    "media.py",
    "channels.py",
    "fallback.py",
    "browser.py",
    "live.py",
    "approval_mcp.py",
    "gdpr.py",
)
GUARD_DIR = Path("plugins") / "secretary-guard"
GUARD_FILES = ("index.js", "guard.js", "package.json")


def _sha256(path: Path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def persona_version(text: str) -> int | None:
    match = PERSONA_MARKER.search(str(text or ""))
    return int(match.group(1)) if match else None


def _default_base() -> Path:
    import config

    return Path(config.BASE)


def _default_workspace() -> Path:
    import config

    return Path(config.workspace_dir())


def _valid_repo(path) -> Path | None:
    """Un repository è valido solo se contiene davvero la persona."""
    try:
        resolved = Path(path).expanduser().resolve()
    except OSError:
        return None
    return resolved if (resolved / "persona_template.md").is_file() else None


def _repo_from_env(base: Path) -> Path | None:
    raw = os.environ.get("GINA_REPO", "").strip()
    candidates = []
    if raw:
        candidates.append(Path(raw))
    # Quando questo modulo viene eseguito dal repository (non dalla copia
    # installata) la cartella del file è già il repo.
    candidates.append(Path(__file__).resolve().parent)
    for candidate in candidates:
        resolved = _valid_repo(candidate)
        if resolved and resolved != base:
            return resolved
    return None


def _expected_from_repo(repo: Path) -> dict:
    components: dict[str, str] = {}
    for name in COMPONENTS:
        digest = _sha256(repo / name)
        if digest:
            components[name] = digest
    guard: dict[str, str] = {}
    for name in GUARD_FILES:
        digest = _sha256(repo / GUARD_DIR / name)
        if digest:
            guard[name] = digest
    template = repo / "persona_template.md"
    try:
        template_text = template.read_text(encoding="utf-8")
    except OSError:
        template_text = ""
    return {
        "source": "repo",
        "components": components,
        "guard": guard,
        "persona_version": persona_version(template_text),
    }


def record_path(base: Path | None = None) -> Path:
    return Path(base or _default_base()) / RECORD_NAME


def read_record(base: Path | None = None) -> dict:
    try:
        data = json.loads(record_path(base).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_record(base: Path | None = None, repo: Path | None = None) -> dict:
    """Registra hash e versione persona della copia appena installata."""
    folder = Path(base or _default_base())
    source = _valid_repo(repo) if repo else None
    expected = _expected_from_repo(source or Path(__file__).resolve().parent)
    record = {
        "schema": SCHEMA,
        "persona_version": expected["persona_version"] or PERSONA_VERSION,
        "components": expected["components"],
        "guard": expected["guard"],
    }
    path = record_path(folder)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return record


def _component_state(installed: Path, expected_hash: str) -> str:
    if not installed.is_file():
        return "missing"
    if not expected_hash:
        return "unverifiable"
    return "ok" if _sha256(installed) == expected_hash else "outdated"


def status(
    base: Path | None = None,
    workspace: Path | None = None,
    repo: Path | None = None,
) -> dict:
    """Confronta installazione, persona e guardia con i sorgenti o il record."""
    base_path = Path(base or _default_base())
    workspace_path = Path(workspace or _default_workspace())
    repo_path = _valid_repo(repo) if repo else _repo_from_env(base_path)
    record = read_record(base_path)

    if repo_path and repo_path != base_path:
        expected = _expected_from_repo(repo_path)
        source = "repo"
    else:
        expected = {
            "components": record.get("components") or {},
            "guard": record.get("guard") or {},
            "persona_version": record.get("persona_version"),
        }
        source = "record" if record else "none"

    rows: list[dict] = []
    for name in COMPONENTS:
        rows.append({
            "name": name,
            "kind": "module",
            "state": _component_state(base_path / name, str((expected["components"] or {}).get(name) or "")),
        })
    for name in GUARD_FILES:
        rows.append({
            "name": f"guard/{name}",
            "kind": "guard",
            "state": _component_state(
                base_path / GUARD_DIR / name,
                str((expected["guard"] or {}).get(name) or ""),
            ),
        })

    installed_persona = workspace_path / "AGENTS.md"
    if not installed_persona.is_file():
        installed_persona = base_path / "persona.md"
    installed_version = None
    try:
        installed_version = persona_version(installed_persona.read_text(encoding="utf-8"))
    except OSError:
        installed_version = None
    expected_persona = expected.get("persona_version")
    if not installed_persona.is_file():
        persona_state = "missing"
    elif not expected_persona:
        persona_state = "unverifiable"
    elif installed_version != int(expected_persona):
        persona_state = "outdated"
    else:
        persona_state = "ok"
    rows.append({"name": "persona", "kind": "persona", "state": persona_state})

    outdated = [row["name"] for row in rows if row["state"] == "outdated"]
    missing = [row["name"] for row in rows if row["state"] == "missing"]
    unverifiable = [row["name"] for row in rows if row["state"] == "unverifiable"]
    checked = any(row["state"] in {"ok", "outdated"} for row in rows)
    return {
        "ok": not outdated and not missing,
        "checked": checked,
        "source": source,
        "repo": str(repo_path) if repo_path and source == "repo" else "",
        "base": str(base_path),
        "workspace": str(workspace_path),
        "persona": {
            "installed": installed_version,
            "expected": int(expected_persona) if expected_persona else None,
            "state": persona_state,
        },
        "outdated": outdated,
        "missing": missing,
        "unverifiable": unverifiable,
        "components": rows,
        "hint": (
            "Aggiorna l'installazione: bash scripts/install.sh (rigenera la persona e "
            "reinstalla la guardia). Poi: systemctl --user restart openclaw-gateway"
        ),
    }


def self_test() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "repo"
        base = root / "base"
        workspace = root / "workspace"
        (repo / GUARD_DIR).mkdir(parents=True)
        base.mkdir()
        workspace.mkdir()
        (repo / "persona_template.md").write_text(
            "<!-- persona-version: 2 -->\ntesto\n", encoding="utf-8"
        )
        for name in COMPONENTS:
            (repo / name).write_text(f"# nuovo {name}\n", encoding="utf-8")
        for name in GUARD_FILES:
            (repo / GUARD_DIR / name).write_text(f"// nuovo {name}\n", encoding="utf-8")
        (workspace / "AGENTS.md").write_text("<!-- persona-version: 1 -->\nvecchia\n", encoding="utf-8")
        # Installazione esistente, con le copie vecchie dei componenti.
        (base / GUARD_DIR).mkdir(parents=True)
        for name in COMPONENTS:
            (base / name).write_text(f"# vecchio {name}\n", encoding="utf-8")
        for name in GUARD_FILES:
            (base / GUARD_DIR / name).write_text(f"// vecchio {name}\n", encoding="utf-8")

        fresh = status(base=base, workspace=workspace, repo=repo)
        assert fresh["source"] == "repo", fresh
        assert fresh["persona"]["state"] == "outdated", fresh
        assert set(fresh["outdated"]) >= {"prompt_firewall.py", "guard/index.js"}, fresh

        # Un componente assente è `missing`, non `outdated`: sono due rimedi
        # diversi (installazione incompleta vs installazione vecchia).
        (base / "live.py").unlink()
        assert "live.py" in status(base=base, workspace=workspace, repo=repo)["missing"]

        # Installazione aggiornata: copia i sorgenti e la persona corrente.
        for name in COMPONENTS:
            (base / name).write_bytes((repo / name).read_bytes())
        for name in GUARD_FILES:
            (base / GUARD_DIR / name).write_bytes((repo / GUARD_DIR / name).read_bytes())
        (workspace / "AGENTS.md").write_text("<!-- persona-version: 2 -->\nnuova\n", encoding="utf-8")
        up_to_date = status(base=base, workspace=workspace, repo=repo)
        assert up_to_date["ok"] is True and up_to_date["outdated"] == [], up_to_date

        # Senza repository vale il record scritto dall'installer.
        write_record(base=base, repo=repo)
        detached = status(base=base, workspace=workspace, repo=root / "assente")
        assert detached["source"] == "record", detached
        assert detached["ok"] is True, detached

        # Un file modificato dopo l'installazione è rilevato dal record.
        (base / "live.py").write_text("# manomesso\n", encoding="utf-8")
        tampered = status(base=base, workspace=workspace, repo=root / "assente")
        assert tampered["ok"] is False and "live.py" in tampered["outdated"], tampered

        # Una persona senza marcatore è vecchia, non "sconosciuta".
        (workspace / "AGENTS.md").write_text("persona senza versione\n", encoding="utf-8")
        assert status(base=base, workspace=workspace, repo=repo)["persona"]["state"] == "outdated"
    print("UPGRADE SELF-TEST OK: persona e guardia vecchie rilevate, record e manomissioni distinte")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Verifica installazioni vecchie")
    parser.add_argument("--check", action="store_true", help="exit 1 se qualcosa è da aggiornare")
    parser.add_argument("--repo", default="")
    parser.add_argument("--base", default="")
    parser.add_argument("--workspace", default="")
    parser.add_argument("--write-record", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    base = Path(args.base) if args.base else None
    workspace = Path(args.workspace) if args.workspace else None
    repo = Path(args.repo) if args.repo else None
    if args.write_record:
        record = write_record(base=base, repo=repo)
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0
    report = status(base=base, workspace=workspace, repo=repo)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"Origine del confronto: {report['source']}")
        for row in report["components"]:
            print(f"  {row['state']:<12} {row['name']}")
        print(
            "  persona      installata "
            f"{report['persona']['installed']} / attesa {report['persona']['expected']} "
            f"({report['persona']['state']})"
        )
        if report["ok"] and report["checked"]:
            print("Installazione aggiornata.")
        elif not report["checked"]:
            print("Non verificabile: nessun repository e nessun versions.json.", file=sys.stderr)
        else:
            print(report["hint"], file=sys.stderr)
    if args.check and report["checked"] and not report["ok"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
