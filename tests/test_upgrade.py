"""Installazioni esistenti: la persona e la guardia devono risultare aggiornate.

Il rischio vero non è il repository vecchio: è l'installazione che resta
indietro dopo un `git pull`, continuando a girare con regole che non esistono
più nel codice.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401

import setup
import upgrade

ROOT = Path(__file__).resolve().parents[1]


class UpgradeTests(unittest.TestCase):
    def test_persona_marker_matches_the_module_constant(self):
        template = (ROOT / "persona_template.md").read_text(encoding="utf-8")
        self.assertEqual(upgrade.persona_version(template), upgrade.PERSONA_VERSION)
        rendered = setup.render_persona({"business_name": "Demo", "owner_name": "Mario"})
        self.assertEqual(upgrade.persona_version(rendered), upgrade.PERSONA_VERSION)
        self.assertIn("Contenuto non fidato", rendered)

    def test_installer_regenerates_persona_and_writes_the_record(self):
        installer = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
        self.assertIn("setup.py\" --persona-only", installer)
        self.assertIn("--write-record", installer)
        self.assertIn("pdf_scan upgrade", installer)
        self.assertIn('install -m 700 "$HERE/$module.py"', installer)
        self.assertIn("versions.json", installer)

    def test_setup_has_a_persona_only_mode(self):
        setup_py = (ROOT / "setup.py").read_text(encoding="utf-8")
        self.assertIn("--persona-only", setup_py)
        self.assertIn("def install_persona", setup_py)
        # Non deve riscrivere la configurazione: è un aggiornamento della persona.
        persona_only = setup_py.split("if args.persona_only:", 1)[1].split("if args.non_interactive:", 1)[0]
        self.assertNotIn("DEFAULT_CONFIG_PATH.write_text", persona_only)
        self.assertNotIn("os.replace", persona_only)

    def test_doctor_reports_old_components(self):
        doctor = (ROOT / "doctor.py").read_text(encoding="utf-8")
        self.assertIn("\"upgrade\", \"Persona e guardia aggiornate\"", doctor)
        self.assertIn("import upgrade as upgrade_module", doctor)
        self.assertIn("\"pdf_scan.py\"", doctor)

    def test_status_flags_an_old_install_and_accepts_a_fresh_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            base = root / "base"
            workspace = root / "workspace"
            (repo / upgrade.GUARD_DIR).mkdir(parents=True)
            (base / upgrade.GUARD_DIR).mkdir(parents=True)
            workspace.mkdir()
            (repo / "persona_template.md").write_text(
                f"<!-- persona-version: {upgrade.PERSONA_VERSION} -->\n", encoding="utf-8"
            )
            for name in upgrade.COMPONENTS:
                (repo / name).write_text(f"nuovo {name}\n", encoding="utf-8")
                (base / name).write_text(f"vecchio {name}\n", encoding="utf-8")
            for name in upgrade.GUARD_FILES:
                (repo / upgrade.GUARD_DIR / name).write_text("nuovo\n", encoding="utf-8")
                (base / upgrade.GUARD_DIR / name).write_text("vecchio\n", encoding="utf-8")
            (workspace / "AGENTS.md").write_text("persona vecchia\n", encoding="utf-8")

            report = upgrade.status(base=base, workspace=workspace, repo=repo)
            self.assertFalse(report["ok"], report)
            self.assertEqual(report["persona"]["state"], "outdated")
            self.assertIn("guard/index.js", report["outdated"])

            env = {**os.environ, "GINA_REPO": str(repo)}
            result = subprocess.run(
                [sys.executable, str(ROOT / "upgrade.py"), "--check",
                 "--base", str(base), "--workspace", str(workspace)],
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

            # Dopo l'installazione (copia + record) il controllo passa.
            upgrade.write_record(base=base, repo=repo)
            for name in upgrade.COMPONENTS:
                (base / name).write_bytes((repo / name).read_bytes())
            for name in upgrade.GUARD_FILES:
                (base / upgrade.GUARD_DIR / name).write_bytes((repo / upgrade.GUARD_DIR / name).read_bytes())
            (workspace / "AGENTS.md").write_text(
                f"<!-- persona-version: {upgrade.PERSONA_VERSION} -->\n", encoding="utf-8"
            )
            fresh = upgrade.status(base=base, workspace=workspace, repo=repo)
            self.assertTrue(fresh["ok"], fresh)
            self.assertEqual(fresh["outdated"], [])
            record = json.loads((base / upgrade.RECORD_NAME).read_text(encoding="utf-8"))
            self.assertEqual(record["persona_version"], upgrade.PERSONA_VERSION)

    def test_self_test(self):
        self.assertEqual(upgrade.self_test(), 0)


if __name__ == "__main__":
    unittest.main()
