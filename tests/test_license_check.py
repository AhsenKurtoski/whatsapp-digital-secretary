"""Licenze: classificazione e gate sulle dipendenze reali."""
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import license_check  # noqa: E402


class ClassifyTests(unittest.TestCase):
    def test_permissive_licenses(self):
        for text in ("MIT License", "Apache Software License", "BSD-3-Clause",
                     "ISC License", "MPL-2.0", "The Unlicense", "Zlib"):
            self.assertEqual(license_check.classify(text), "allowed", text)

    def test_classifier_only(self):
        row = license_check.classify("", ("License :: OSI Approved :: MIT License",))
        self.assertEqual(row, "allowed")

    def test_strong_copyleft_is_forbidden(self):
        for text in ("GNU General Public License v3", "GPL-3.0-or-later",
                     "GNU Affero General Public License v3", "SSPL-1.0",
                     "Commons Clause", "CC-BY-NC-4.0"):
            self.assertEqual(license_check.classify(text), "forbidden", text)

    def test_weak_copyleft_needs_review(self):
        self.assertEqual(license_check.classify("GNU Lesser General Public License v2.1"),
                         "review")

    def test_unknown(self):
        self.assertEqual(license_check.classify(""), "unknown")
        self.assertEqual(license_check.classify("Licenza proprietaria"), "unknown")

    def test_audit_fails_on_forbidden_and_unknown(self):
        good = license_check.audit(["finto"], resolver=lambda name: ("MIT License", ()))
        self.assertTrue(good["ok"], good)
        bad = license_check.audit(["finto"], resolver=lambda name: ("GPL-3.0", ()))
        self.assertFalse(bad["ok"], bad)
        self.assertEqual(bad["problems"][0]["name"], "finto")
        missing = license_check.audit(
            ["finto"],
            resolver=lambda name: (_ for _ in ()).throw(
                license_check.metadata.PackageNotFoundError(name)
            ),
        )
        self.assertFalse(missing["ok"], missing)

    def test_self_test(self):
        self.assertEqual(license_check.self_test(), 0)


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "cryptography non installata")
class RepositoryGateTests(unittest.TestCase):
    def test_real_dependencies_pass(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "license_check.py"), "--json"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_requirements_are_read(self):
        names = license_check.requirements(ROOT / "requirements.txt")
        self.assertIn("cryptography", names)


if __name__ == "__main__":
    unittest.main()
