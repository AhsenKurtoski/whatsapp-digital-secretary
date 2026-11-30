"""Script operativi: backup giornaliero, unità systemd, versione del plugin."""
import json
import os
import subprocess
import tempfile
import time
import tomllib
import unittest
from pathlib import Path

import support  # noqa: F401

import doctor

ROOT = Path(__file__).resolve().parents[1]


class BackupScriptTests(unittest.TestCase):
    def test_backup_daily_has_valid_syntax(self):
        script = ROOT / "scripts" / "backup-daily.sh"
        self.assertTrue(script.is_file())
        result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_backup_daily_verifies_and_links_latest(self):
        text = (ROOT / "scripts" / "backup-daily.sh").read_text(encoding="utf-8")
        self.assertIn("backup.py\" --create", text)
        self.assertIn("backup.py\" --verify", text)
        self.assertIn("gina-latest.ginabk", text)
        self.assertIn("SECRETARY_BACKUP_KEEP", text)

    def test_installer_renders_and_optionally_enables_the_timer(self):
        install = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
        self.assertIn("--with-timer", install)
        self.assertIn("openclaw-backup.service.in", install)
        self.assertIn("openclaw-backup.timer", install)

    def test_service_unit_points_at_the_script(self):
        service = (ROOT / "scripts" / "systemd" / "openclaw-backup.service.in").read_text(
            encoding="utf-8"
        )
        self.assertIn("@HERE@/scripts/backup-daily.sh", service)
        self.assertIn("@HERE@", service)

    def test_timer_is_daily_and_persistent(self):
        timer = (ROOT / "scripts" / "systemd" / "openclaw-backup.timer").read_text(
            encoding="utf-8"
        )
        self.assertIn("OnCalendar=", timer)
        self.assertIn("Persistent=true", timer)
        self.assertIn("Unit=openclaw-backup.service", timer)
        self.assertIn("WantedBy=timers.target", timer)


class BackupHealthCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="backup-check-"))

    def test_no_backup_is_a_warning(self):
        check = doctor._check_backup(self.tmp)
        self.assertEqual(check["id"], "backup_recent")
        self.assertEqual(check["status"], "warn")
        self.assertIn("backup-daily.sh", check["action"])

    def test_fresh_backup_is_ok(self):
        backups = self.tmp / "backups"
        backups.mkdir()
        (backups / "gina-20261130-031700.ginabk").write_bytes(b"x" * 2048)
        check = doctor._check_backup(self.tmp)
        self.assertEqual(check["status"], "ok", check)
        self.assertIn("gina-20261130-031700.ginabk", check["detail"])

    def test_old_backup_is_a_warning(self):
        backups = self.tmp / "backups"
        backups.mkdir()
        archive = backups / "gina-20261101-031700.ginabk"
        archive.write_bytes(b"x" * 1024)
        old = time.time() - 10 * 24 * 3600
        os.utime(archive, (old, old))
        check = doctor._check_backup(self.tmp)
        self.assertEqual(check["status"], "warn", check)
        self.assertIn("openclaw-backup.timer", check["action"])


class PluginVersionTests(unittest.TestCase):
    def test_plugin_version_matches_project(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        plugin = json.loads(
            (ROOT / "plugins" / "secretary-guard" / "package.json").read_text(encoding="utf-8")
        )
        self.assertEqual(plugin["version"], project["project"]["version"])


if __name__ == "__main__":
    unittest.main()
