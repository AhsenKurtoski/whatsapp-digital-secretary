"""La prova di ripristino: archivio verificato, estratto e confrontato con il manifest."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401

import backup
from scripts import restore_drill

ROOT = Path(__file__).resolve().parents[1]


class RestoreDrillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="drill-test-"))
        self.base = self.tmp / "base"
        source = self.tmp / "sorgente"
        source.mkdir(parents=True)
        (source / "config.json").write_text('{"business_name": "Demo"}\n', encoding="utf-8")
        (source / "memory").mkdir()
        (source / "memory" / "cliente.json").write_text('{"phone": "+39333"}\n', encoding="utf-8")
        os.environ["SECRETARY_BACKUP_PASSPHRASE"] = "passphrase-solo-test"
        self.addCleanup(os.environ.pop, "SECRETARY_BACKUP_PASSPHRASE", None)
        self.created = backup.create(
            self.base, paths=[source / "config.json", source / "memory"],
            out_dir=self.base / "backups",
        )

    def test_latest_archive_is_found_and_drilled(self):
        result = restore_drill.drill(base=self.base)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["verified"])
        self.assertGreater(result["restored_files"], 0)
        self.assertEqual(result["mismatches"], [])
        self.assertFalse(Path(result["target"]).exists())

    def test_a_missing_passphrase_fails_without_restoring(self):
        os.environ.pop("SECRETARY_BACKUP_PASSPHRASE", None)
        result = restore_drill.drill(str(self.created["path"]), base=self.base)
        self.assertFalse(result["ok"], result)
        self.assertFalse(result["verified"])
        self.assertIn("verifica fallita", result["error"])

    def test_self_test_via_cli(self):
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "restore_drill.py"), "--self-test"],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("RESTORE DRILL SELF-TEST OK", done.stdout)


if __name__ == "__main__":
    unittest.main()
