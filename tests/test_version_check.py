"""Versioni coerenti: pyproject, healthcheck, CHANGELOG e le righe dei README."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401

from scripts import version_check

ROOT = Path(__file__).resolve().parents[1]


def make_sources(root: Path, **overrides: str) -> None:
    """Scrive le cinque fonti, con override per simulare una che resta indietro."""
    values = {
        "pyproject": "1.4.0",
        "healthcheck": "1.4.0",
        "changelog": "1.4.0",
        "readme_en": "1.4.0",
        "readme_it": "1.4.0",
        **overrides,
    }
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "prova"\nversion = "{values["pyproject"]}"\n', encoding="utf-8"
    )
    (root / "healthcheck.py").write_text(
        f'VERSION = "{values["healthcheck"]}"\n', encoding="utf-8"
    )
    (root / "CHANGELOG.md").write_text(
        f'# Changelog\n\n## [Unreleased]\n\n## [{values["changelog"]}] - 2026-11-28\n',
        encoding="utf-8",
    )
    (root / "README.md").write_text(
        f'| **Version** | [v{values["readme_en"]}](CHANGELOG.md) |\n', encoding="utf-8"
    )
    (root / "README.it.md").write_text(
        f'| **Versione** | [v{values["readme_it"]}](CHANGELOG.md) |\n', encoding="utf-8"
    )


class VersionCheckTests(unittest.TestCase):
    def test_repository_sources_agree(self):
        report = version_check.check(ROOT)
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(
            set(report["versions"]),
            {"pyproject.toml", "healthcheck.py", "CHANGELOG.md", "README.md", "README.it.md"},
        )
        for version in report["versions"].values():
            self.assertEqual(version, report["version"])

    def test_readme_version_rows_are_read_in_both_languages(self):
        expected = version_check.read_pyproject(ROOT)
        self.assertEqual(version_check.read_readme(ROOT, "README.md"), expected)
        self.assertEqual(version_check.read_readme(ROOT, "README.it.md"), expected)

    def test_old_version_in_english_readme_fails(self):
        with tempfile.TemporaryDirectory(prefix="version-readme-") as tmp:
            root = Path(tmp)
            make_sources(root, readme_en="1.1.1")
            report = version_check.check(root)
            self.assertFalse(report["ok"], report)
            self.assertIn(
                "README.md dice 1.1.1, ma pyproject.toml dice 1.4.0",
                report["problems"],
            )

    def test_old_version_in_italian_readme_fails(self):
        with tempfile.TemporaryDirectory(prefix="version-readme-it-") as tmp:
            root = Path(tmp)
            make_sources(root, readme_it="1.1.1")
            report = version_check.check(root)
            self.assertFalse(report["ok"], report)
            self.assertIn(
                "README.it.md dice 1.1.1, ma pyproject.toml dice 1.4.0",
                report["problems"],
            )
            # L'altro README resta leggibile e corretto.
            self.assertEqual(report["versions"]["README.md"], "1.4.0")

    def test_missing_version_row_is_an_error(self):
        with tempfile.TemporaryDirectory(prefix="version-readme-missing-") as tmp:
            root = Path(tmp)
            make_sources(root)
            (root / "README.it.md").write_text("# Documentazione\n", encoding="utf-8")
            report = version_check.check(root)
            self.assertFalse(report["ok"], report)
            self.assertTrue(
                any("README.it.md" in item and "non trovata" in item for item in report["problems"]),
                report["problems"],
            )

    def test_self_test_passes(self):
        self.assertEqual(version_check.self_test(), 0)

    def test_cli_exits_nonzero_on_drift(self):
        with tempfile.TemporaryDirectory(prefix="version-cli-") as tmp:
            root = Path(tmp)
            make_sources(root, healthcheck="1.1.1")
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "version_check.py"), "--root", str(root)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("VERSION CHECK FALLITO", result.stdout)
            self.assertIn("healthcheck.py dice 1.1.1", result.stdout)


if __name__ == "__main__":
    unittest.main()
