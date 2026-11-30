#!/usr/bin/env python3
"""Verifica che le tre fonti della versione raccontino la stessa storia.

Il caso v1.1.1 è nato così: `pyproject.toml` e il CHANGELOG erano già alla
1.4.0, `healthcheck.py` rispondeva ancora 1.1.1, e nessun controllo se ne
accorgeva: la dashboard mostrava un numero e la release un altro. Questo
script legge le tre fonti e fallisce se non coincidono:

  * `version` in `[project]` di `pyproject.toml` (via `tomllib`);
  * `VERSION` in `healthcheck.py` (via `ast`, senza eseguire il modulo);
  * la prima sezione rilasciata di `CHANGELOG.md` (`## [X.Y.Z]`), saltando
    `## [Unreleased]` perché è lavoro non ancora pubblicato;
  * la riga **Version** di `README.md` e **Versione** di `README.it.md`: è la
    prima cosa che un utente legge dopo `git pull`, quindi un numero vecchio
    lì manda fuori strada quanto quello in `healthcheck.py`.

Le versioni devono essere nella forma `X.Y.Z`: una `1.4` non è una versione
che il workflow di release accetta, e va scoperta prima del tag, non dopo.

Uso:
    python3 scripts/version_check.py
    python3 scripts/version_check.py --json
    python3 scripts/version_check.py --self-test
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
# La riga della tabella "Project status": `| **Version** | [v1.4.0](CHANGELOG.md) …`.
README_ROW_RE = re.compile(r"^\|\s*\*\*(?:version|versione)\*\*\s*\|(.*)$", re.I)
SEMVER_TOKEN_RE = re.compile(r"\d+\.\d+\.\d+")


class VersionError(ValueError):
    """Una fonte manca, non è leggibile o non contiene una versione valida."""


def read_pyproject(root: Path) -> str:
    path = root / "pyproject.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise VersionError("pyproject.toml non trovato") from None
    except tomllib.TOMLDecodeError as exc:
        raise VersionError(f"pyproject.toml non è TOML valido: {exc}") from None
    version = data.get("project", {}).get("version")
    if not isinstance(version, str):
        raise VersionError("pyproject.toml: manca project.version")
    if not SEMVER_RE.match(version):
        raise VersionError(f"pyproject.toml: version {version!r} non è X.Y.Z")
    return version


def read_healthcheck(root: Path) -> str:
    path = root / "healthcheck.py"
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except FileNotFoundError:
        raise VersionError("healthcheck.py non trovato") from None
    except SyntaxError as exc:
        raise VersionError(f"healthcheck.py non è Python valido: {exc}") from None
    found: str | None = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == "VERSION" for t in targets):
            continue
        # Un VERSION calcolato a runtime non si può verificare: meglio un errore
        # esplicito che un confronto con un valore inventato.
        if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
            raise VersionError("healthcheck.py: VERSION non è una stringa letterale")
        found = value.value
    if found is None:
        raise VersionError("healthcheck.py: VERSION non trovato")
    if not SEMVER_RE.match(found):
        raise VersionError(f"healthcheck.py: VERSION {found!r} non è X.Y.Z")
    return found


def read_changelog(root: Path) -> str:
    path = root / "CHANGELOG.md"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise VersionError("CHANGELOG.md non trovato") from None
    for line in text.splitlines():
        match = re.match(r"^##\s+\[([^\]]+)\]", line, re.M)
        if not match:
            continue
        label = match.group(1).strip()
        # `Unreleased` è il lavoro in corso: la versione pubblicata è la prima
        # sezione sotto di lui (Keep a Changelog, dalla più recente).
        if label.lower() == "unreleased":
            continue
        if not SEMVER_RE.match(label):
            raise VersionError(
                f"CHANGELOG.md: la prima sezione rilasciata è [{label}], non X.Y.Z"
            )
        return label
    raise VersionError("CHANGELOG.md: nessuna sezione rilasciata ## [X.Y.Z]")


def read_readme(root: Path, filename: str) -> str:
    """Versione nella riga Version/Versione della tabella di stato del README."""
    path = root / filename
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise VersionError(f"{filename} non trovato") from None
    for line in text.splitlines():
        match = README_ROW_RE.match(line)
        if not match:
            continue
        found = sorted(set(SEMVER_TOKEN_RE.findall(match.group(1))))
        if not found:
            raise VersionError(f"{filename}: la riga Version non contiene X.Y.Z")
        if len(found) > 1:
            raise VersionError(
                f"{filename}: la riga Version è ambigua ({', '.join(found)})"
            )
        return found[0]
    raise VersionError(f"{filename}: riga **Version**/**Versione** non trovata")


SOURCES = (
    ("pyproject.toml", read_pyproject),
    ("healthcheck.py", read_healthcheck),
    ("CHANGELOG.md", read_changelog),
    ("README.md", lambda base: read_readme(base, "README.md")),
    ("README.it.md", lambda base: read_readme(base, "README.it.md")),
)


def check(root: Path | None = None, tag: str = "") -> dict:
    """Ritorna ``{ok, version, versions, problems}`` sulle fonti, e sul tag."""
    base = Path(root or ROOT)
    versions: dict[str, str | None] = {}
    problems: list[str] = []
    for name, reader in SOURCES:
        try:
            versions[name] = reader(base)
        except VersionError as exc:
            versions[name] = None
            problems.append(str(exc))
    expected = versions.get("pyproject.toml")
    if expected is not None:
        for name, _ in SOURCES:
            version = versions[name]
            if version is not None and version != expected:
                problems.append(
                    f"{name} dice {version}, ma pyproject.toml dice {expected}"
                )
    # Il rilascio parte da un tag: se non coincide con le fonti, la release
    # pubblicata racconta una versione diversa da quella installata.
    if tag:
        clean = tag.strip()
        if clean.lower().startswith("v"):
            clean = clean[1:]
        if not SEMVER_RE.match(clean):
            problems.append(f"tag {tag}: non è una versione X.Y.Z")
        elif expected is not None and clean != expected:
            problems.append(f"tag {tag}: dice {clean}, ma pyproject.toml dice {expected}")
    return {
        "ok": not problems,
        "version": expected,
        "versions": versions,
        "problems": problems,
        "tag": tag,
    }


def _fixture(
    root: Path,
    *,
    pyproject: str,
    healthcheck: str,
    changelog: str,
    readme_en: str | None = None,
    readme_it: str | None = None,
) -> None:
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "prova"\nversion = "{pyproject}"\n', encoding="utf-8"
    )
    (root / "healthcheck.py").write_text(
        f'"""Finto modulo per il self-test."""\nVERSION = "{healthcheck}"\n',
        encoding="utf-8",
    )
    (root / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n" f"## [{changelog}] - 2026-11-28\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text(
        "| **Version** | [v" f"{readme_en or changelog}](CHANGELOG.md) (`pyproject.toml`) |\n",
        encoding="utf-8",
    )
    (root / "README.it.md").write_text(
        "| **Versione** | [v" f"{readme_it or changelog}](CHANGELOG.md) (`pyproject.toml`) |\n",
        encoding="utf-8",
    )


def self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="version-check-") as tmp:
        root = Path(tmp)

        # Le tre fonti d'accordo: il caso sano, con Unreleased davanti.
        _fixture(root, pyproject="1.4.0", healthcheck="1.4.0", changelog="1.4.0")
        report = check(root)
        assert report["ok"] is True, report
        assert report["version"] == "1.4.0", report
        assert report["problems"] == [], report

        # Il caso vero della v1.1.1: healthcheck rimasto indietro.
        _fixture(root, pyproject="1.4.0", healthcheck="1.1.1", changelog="1.4.0")
        report = check(root)
        assert report["ok"] is False, report
        assert report["versions"]["healthcheck.py"] == "1.1.1", report
        assert any("healthcheck.py dice 1.1.1" in item for item in report["problems"]), report

        # pyproject bumpato per primo: il CHANGELOG non è ancora aggiornato.
        _fixture(root, pyproject="1.5.0", healthcheck="1.5.0", changelog="1.4.0")
        report = check(root)
        assert report["ok"] is False, report
        assert any("CHANGELOG.md dice 1.4.0" in item for item in report["problems"]), report

        # Nessuna sezione rilasciata: solo Unreleased non basta.
        _fixture(root, pyproject="1.4.0", healthcheck="1.4.0", changelog="1.4.0")
        (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n", encoding="utf-8")
        report = check(root)
        assert report["ok"] is False, report
        assert any("nessuna sezione rilasciata" in item for item in report["problems"]), report

        # Versione scritta male: non deve passare per "quasi giusta".
        _fixture(root, pyproject="1.4", healthcheck="1.4", changelog="1.4")
        report = check(root)
        assert report["ok"] is False, report
        assert any("non è X.Y.Z" in item for item in report["problems"]), report

        # Il README inglese con il numero vecchio: la documentazione mente.
        _fixture(root, pyproject="1.4.0", healthcheck="1.4.0", changelog="1.4.0", readme_en="1.1.1")
        report = check(root)
        assert report["ok"] is False, report
        assert any("README.md dice 1.1.1" in item for item in report["problems"]), report

        # Stesso caso per il README italiano, che ha l'etichetta "Versione".
        _fixture(root, pyproject="1.4.0", healthcheck="1.4.0", changelog="1.4.0", readme_it="1.1.1")
        report = check(root)
        assert report["ok"] is False, report
        assert any("README.it.md dice 1.1.1" in item for item in report["problems"]), report
        assert report["versions"]["README.md"] == "1.4.0", report

        # Riga assente: senza la riga Version il README non è verificabile.
        _fixture(root, pyproject="1.4.0", healthcheck="1.4.0", changelog="1.4.0")
        (root / "README.it.md").write_text("# Senza riga Version\n", encoding="utf-8")
        report = check(root)
        assert report["ok"] is False, report
        assert any("README.it.md" in item and "non trovata" in item for item in report["problems"]), report

        # Due versioni diverse nella stessa riga: non si sceglie a caso.
        _fixture(root, pyproject="1.4.0", healthcheck="1.4.0", changelog="1.4.0")
        (root / "README.md").write_text(
            "| **Version** | [v1.4.0](CHANGELOG.md) — già 1.5.0 |\n", encoding="utf-8"
        )
        report = check(root)
        assert report["ok"] is False, report
        assert any("ambigua" in item for item in report["problems"]), report

        # VERSION assente: un modulo senza versione non è verificabile.
        (root / "pyproject.toml").write_text(
            '[project]\nname = "prova"\nversion = "1.4.0"\n', encoding="utf-8"
        )
        (root / "healthcheck.py").write_text('"""Senza versione."""\n', encoding="utf-8")
        (root / "CHANGELOG.md").write_text(
            "# Changelog\n\n## [Unreleased]\n\n## [1.4.0] - 2026-11-28\n", encoding="utf-8"
        )
        report = check(root)
        assert report["ok"] is False, report
        assert any("VERSION non trovato" in item for item in report["problems"]), report

        # VERSION su una riga annotata (`VERSION: str = "…"`) è valida, e con
        # la riga Version sistemata tornano d'accordo tutte e cinque le fonti.
        (root / "healthcheck.py").write_text(
            'VERSION: str = "1.4.0"\n', encoding="utf-8"
        )
        (root / "README.md").write_text(
            "| **Version** | [v1.4.0](CHANGELOG.md) |\n", encoding="utf-8"
        )
        assert check(root)["ok"] is True, check(root)
    print("VERSION CHECK SELF-TEST OK")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verifica pyproject.toml, healthcheck.VERSION e CHANGELOG"
    )
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--tag", default="", help="tag di release da confrontare (es. v1.4.0)")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    report = check(Path(args.root), tag=args.tag)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for name, _ in SOURCES:
            print(f"  {name}: {report['versions'][name] or 'non leggibile'}")
        for problem in report["problems"]:
            print(f"  FAIL {problem}")
        if report["ok"]:
            print(f"VERSION CHECK OK: tutte le fonti dicono {report['version']}")
        else:
            print(
                "VERSION CHECK FALLITO: pyproject.toml, healthcheck.py, CHANGELOG.md e le "
                "righe Version di README.md/README.it.md vanno aggiornati insieme"
            )
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
