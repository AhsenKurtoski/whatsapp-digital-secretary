#!/usr/bin/env python3
"""Prova di ripristino: verifica un backup, lo estrae e ricontrolla ogni hash.

Perché esiste: `backup.py create/verify/restore` è testato, ma "ripristinare su
un'altra macchina" restava una promessa. Questo script fa la parte ripetibile:
prende l'ultimo archivio cifrato, lo verifica, lo ripristina in una cartella
temporanea e confronta i file ripristinati con il manifest. Non tocca
l'installazione viva e non sovrascrive nulla: la cartella di destinazione è
temporanea e viene cancellata alla fine.

La prova su un host diverso resta da fare a mano: questo dice solo che
l'archivio è completo e che il ripristino produce file identici.

Uso:
    python3 scripts/restore_drill.py                 # ultimo backup
    python3 scripts/restore_drill.py --archive FILE  # un archivio preciso
    python3 scripts/restore_drill.py --self-test
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import backup  # noqa: E402
import config  # noqa: E402


def latest_archive(base: Path | None = None) -> str:
    folder = Path(base or config.BASE) / "backups"
    rows = backup.list_backups(base)
    return str(folder / str(rows[0]["name"])) if rows else ""


def _integrity(destination: Path) -> dict:
    """Confronta i file ripristinati con il manifest dell'archivio."""
    manifest_path = destination / backup.MANIFEST
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"manifest mancante: {str(exc)[:120]}",
                "files": 0, "mismatches": []}
    checked = 0
    mismatches: list[str] = []
    for item in manifest.get("files") or []:
        name = str(item.get("name") or "")
        target = (destination / name)
        if not target.is_file():
            mismatches.append(name)
            continue
        if int(item.get("size") or -1) != target.stat().st_size:
            mismatches.append(name)
            continue
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if digest != item.get("sha256"):
            mismatches.append(name)
            continue
        checked += 1
    return {
        "ok": not mismatches,
        "files": checked,
        "mismatches": mismatches[:10],
        "created_at": manifest.get("created_at"),
        "error": "" if not mismatches else f"{len(mismatches)} file non corrispondono",
    }


def drill(archive: str = "", target: str = "", base: Path | None = None,
          keep: bool = False, allow_existing: bool = False) -> dict:
    folder = Path(base or config.BASE)
    path = Path(archive) if archive else Path(latest_archive(folder))
    result = {
        "ok": False, "archive": str(path), "verified": False,
        "restored_files": 0, "manifest_files": 0, "mismatches": [],
        "target": "", "error": "",
    }
    if not path.is_file():
        result["error"] = "nessun backup da provare"
        return result
    verified = backup.verify(path, folder)
    result["verified"] = bool(verified.get("ok"))
    if not verified.get("ok"):
        result["error"] = "verifica fallita: " + str(verified.get("error") or "")
        return result

    destination = Path(target).expanduser() if target else Path(tempfile.mkdtemp(prefix="gina-restore-"))
    if target:
        if destination.exists() and any(destination.iterdir()) and not allow_existing:
            result["error"] = "la cartella esiste e non è vuota: usa --allow-existing"
            return result
        destination.mkdir(parents=True, exist_ok=True)
    result["target"] = str(destination)
    try:
        restored = backup.restore(path, destination, folder)
        if not restored.get("ok"):
            result["error"] = "ripristino fallito: " + str(restored.get("error") or "")
            return result
        result["restored_files"] = int(restored.get("files") or 0)
        integrity = _integrity(destination)
        result["manifest_files"] = int(integrity.get("files") or 0)
        result["mismatches"] = integrity.get("mismatches") or []
        if not integrity.get("ok"):
            result["error"] = str(integrity.get("error") or "file non corrispondenti")
            return result
        result["ok"] = True
        return result
    finally:
        if not target and not keep:
            shutil.rmtree(destination, ignore_errors=True)


def self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="gina-drill-") as tmp:
        root = Path(tmp)
        base = root / "base"
        source = root / "da-salvare"
        source.mkdir(parents=True)
        (source / "config.json").write_text('{"business_name": "Demo"}\n', encoding="utf-8")
        (source / "memoria.txt").write_text("contenuto cifrato finto\n", encoding="utf-8")
        os.environ["SECRETARY_BACKUP_PASSPHRASE"] = "passphrase-solo-per-il-test"
        try:
            created = backup.create(base, paths=[source], out_dir=root / "out")
            result = drill(str(created["path"]), base=base)
            assert result["ok"], result
            assert result["verified"] is True, result
            assert result["restored_files"] > 0, result
            assert not result["mismatches"], result
            assert not Path(result["target"]).exists(), "la cartella temporanea doveva sparire"

            missing = drill("", base=base)
            assert missing["ok"] is False and "nessun backup" in missing["error"], missing

            nonempty = root / "destinazione"
            nonempty.mkdir()
            (nonempty / "altro.txt").write_text("x", encoding="utf-8")
            refused = drill(str(created["path"]), target=str(nonempty), base=base)
            assert refused["ok"] is False and "non è vuota" in refused["error"], refused
        finally:
            os.environ.pop("SECRETARY_BACKUP_PASSPHRASE", None)
    print("RESTORE DRILL SELF-TEST OK: verifica, ripristino, hash e protezione della cartella")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Prova di ripristino di un backup della segreteria")
    parser.add_argument("--archive", default="")
    parser.add_argument("--target", default="")
    parser.add_argument("--keep", action="store_true", help="conserva la cartella temporanea")
    parser.add_argument("--allow-existing", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    result = drill(args.archive, args.target, keep=args.keep,
                   allow_existing=args.allow_existing)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result["ok"]:
        print(
            f"PROVA RIPRISTINO OK · {result['restored_files']} file ripristinati, "
            f"{result['manifest_files']} con hash corretto\n"
            f"Archivio: {result['archive']}\n"
            "Resta da provare il ripristino su un'altra macchina (altra cartella home)."
        )
    else:
        print(f"PROVA RIPRISTINO FALLITA · {result['error']}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
