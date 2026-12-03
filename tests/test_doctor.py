import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import doctor


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="doctor-test-"))
        self.base = self.tmp / "base"
        self.workspace = self.tmp / "workspace"
        self.base.mkdir()
        self.workspace.mkdir()
        for name in doctor.REQUIRED_FILES:
            (self.base / name).write_text("# fixture\n", encoding="utf-8")
        (self.base / "dashboard.html").write_text(
            'data-tab="quotes" id="quotesBody" data-tab="contacts"', encoding="utf-8"
        )
        # Il controllo runtime esegue davvero il server MCP installato: servono
        # le copie reali dei moduli che il server importa all'avvio.
        source_root = Path(doctor.__file__).parent
        for name in (
            "approval_mcp.py", "approval_store.py", "quote_pdf.py", "email_template.py",
            "config.py", "live.py", "lead_intel.py", "memory.py", "cache.py",
            "prompt_firewall.py", "knowledge.py",
        ):
            (self.base / name).write_text(
                (source_root / name).read_text(encoding="utf-8"), encoding="utf-8"
            )
        (self.base / "plugins" / "secretary-guard").mkdir(parents=True)
        (self.base / "plugins" / "secretary-guard" / "index.js").write_text(
            "duplicate_suppressed duplicate_inbound_suppressed releaseInboundForScope\n",
            encoding="utf-8",
        )
        (self.base / "plugins" / "secretary-guard" / "guard.js").write_text(
            "export const guard = true;\n", encoding="utf-8"
        )
        (self.base / "secrets.env").write_text("GEMINI_API_KEY=placeholder\n", encoding="utf-8")
        (self.workspace / "AGENTS.md").write_text(
            "Non sono abilitato · Messaggi ripetuti · request_quote · "
            "Vocali, immagini e documenti · secretary__read_web_page\n",
            encoding="utf-8",
        )
        self.openclaw_info = {
            "present": True,
            "version": "2026.10.7",
            "version_ok": True,
            "accept_capabilities": True,
            "conversation_access": True,
            "minimum": doctor.OPENCLAW_MINIMUM,
            "error": "",
            "probe_errors": [],
        }
        self.config = self.tmp / "config.json"
        self.config.write_text(json.dumps({
            "business_name": "Officina Demo",
            "owner_number": "+393331112222",
            "google_account": "demo@example.com",
            "vat_rate": 22,
        }), encoding="utf-8")
        self.gateway = self.tmp / "openclaw.json"
        self.gateway.write_text(json.dumps({
            "messages": {
                "inbound": {"byChannel": {"whatsapp": 1800}},
                "queue": {"byChannel": {"whatsapp": "collect"}},
            },
            "plugins": {"entries": {"secretary-guard": {"hooks": {
                "allowConversationAccess": True,
            }}}},
            "mcp": {"servers": {"secretary": {"toolFilter": {"include": [
                "client_brief", "request_email", "request_calendar", "request_quote",
            ]}}}},
        }), encoding="utf-8")

    def run_checks(self):
        with patch.object(doctor, "_probe_openclaw", return_value=self.openclaw_info):
            return doctor.run_checks(
                self.base, self.config, self.gateway, self.workspace,
                services=False, http=False,
            )

    def test_complete_install_has_no_failures(self):
        report = doctor.summarize(self.run_checks())
        failures = [c for c in report["checks"] if c["status"] == "fail"]
        self.assertEqual(failures, [])
        self.assertTrue(report["overall"] in {"ok", "warn"})

    def test_old_openclaw_version_is_critical(self):
        self.openclaw_info.update(version="2026.4.21", version_ok=False)
        checks = self.run_checks()
        version = next(c for c in checks if c["id"] == "openclaw_version")
        self.assertEqual(version["status"], "fail")
        self.assertIn("2026.4.22", version["action"])

    def test_missing_openclaw_features_are_reported_as_warnings(self):
        self.openclaw_info.update(accept_capabilities=False, conversation_access=False)
        checks = self.run_checks()
        accept = next(c for c in checks if c["id"] == "openclaw_accept_capabilities")
        hook = next(c for c in checks if c["id"] == "openclaw_conversation_access")
        self.assertEqual(accept["status"], "warn")
        self.assertIn("legacy", accept["detail"])
        self.assertEqual(hook["status"], "warn")
        self.assertIn("burst-only", hook["detail"])

    def test_missing_cryptography_is_reported_with_requirements_hint(self):
        with patch.object(
            doctor.importlib, "import_module", side_effect=ImportError("cryptography assente")
        ):
            checks = self.run_checks()
        deps = next(c for c in checks if c["id"] == "deps")
        self.assertEqual(deps["status"], "fail")
        self.assertIn("cryptography", deps["detail"])
        self.assertIn("AES-256-GCM", deps["detail"])
        self.assertIn("requirements.txt", deps["action"])

    def test_present_cryptography_is_reported_ok(self):
        deps = next(c for c in self.run_checks() if c["id"] == "deps")
        self.assertEqual(deps["status"], "ok")
        self.assertIn("cryptography", deps["detail"])

    def test_old_dashboard_is_reported_with_remedy(self):
        (self.base / "dashboard.html").write_text("vecchia dashboard", encoding="utf-8")
        checks = self.run_checks()
        ui = next(c for c in checks if c["id"] == "dashboard_ui")
        self.assertEqual(ui["status"], "fail")
        self.assertIn("scripts/install.sh", ui["action"])

    def test_missing_quote_in_mcp_filter_is_reported(self):
        self.gateway.write_text(json.dumps({
            "messages": {"inbound": {"byChannel": {"whatsapp": 1800}}},
            "mcp": {"servers": {"secretary": {"toolFilter": {"include": [
                "request_email", "request_calendar",
            ]}}}},
        }), encoding="utf-8")
        checks = self.run_checks()
        mcp = next(c for c in checks if c["id"] == "mcp_config")
        self.assertEqual(mcp["status"], "fail")
        self.assertIn("approval_setup.py", mcp["action"])

    def test_missing_persona_rules_is_reported(self):
        (self.workspace / "AGENTS.md").write_text("vecchia persona\n", encoding="utf-8")
        checks = self.run_checks()
        persona = next(c for c in checks if c["id"] == "persona")
        self.assertEqual(persona["status"], "fail")

    def test_missing_plugin_retry_permission_is_reported_and_fixable(self):
        data = json.loads(self.gateway.read_text(encoding="utf-8"))
        del data["plugins"]["entries"]["secretary-guard"]["hooks"]["allowConversationAccess"]
        self.gateway.write_text(json.dumps(data), encoding="utf-8")
        checks = self.run_checks()
        hook = next(c for c in checks if c["id"] == "plugin_hook")
        self.assertEqual(hook["status"], "warn")
        plan = doctor.plan_fixes(
            self.base, checks, self.config, self.gateway, can_restart=False
        )
        self.assertEqual([item["key"] for item in plan], ["plugin_hook"])
        self.assertEqual(
            plan[0]["command"],
            ["openclaw", "config", "set",
             "plugins.entries.secretary-guard.hooks.allowConversationAccess", "true"],
        )

    def test_gateway_tools_ok_lists_tools(self):
        check = doctor._gateway_tools_check({
            "available": True, "ok": True, "error": "",
            "tools": ["request_quote", "request_email", "request_calendar"],
        })
        self.assertEqual(check["status"], "ok")
        self.assertIn("request_quote", check["detail"])

    def test_gateway_tools_missing_quote_fails_with_restart_hint(self):
        check = doctor._gateway_tools_check({
            "available": True, "ok": False, "error": "", "tools": ["request_email"],
        })
        self.assertEqual(check["status"], "fail")
        self.assertIn("request_quote", check["detail"])
        self.assertIn("openclaw-gateway", check["action"])

    def test_gateway_tools_server_error_is_reported(self):
        check = doctor._gateway_tools_check({
            "available": True, "ok": False, "error": "boom", "tools": [],
        })
        self.assertEqual(check["status"], "fail")
        self.assertIn("boom", check["detail"])

    def test_gateway_tools_probe_unavailable_is_a_warning(self):
        check = doctor._gateway_tools_check({
            "available": False, "ok": False, "error": "openclaw non trovato", "tools": [],
        })
        self.assertEqual(check["status"], "warn")
        self.assertIn("openclaw mcp probe", check["action"])

    def test_probe_gateway_tools_parses_namespaced_names(self):
        payload = json.dumps({
            "servers": {"secretary": {"error": ""}},
            "tools": ["secretary__request_quote", "mcp__secretary__request_email"],
        })
        with patch.object(doctor.shutil, "which", return_value="/usr/bin/openclaw"), \
                patch.object(doctor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, payload, "")):
            probe = doctor._probe_gateway_tools()
        self.assertTrue(probe["available"])
        self.assertIn("request_quote", probe["tools"])
        self.assertIn("request_email", probe["tools"])
        self.assertFalse(probe["ok"])  # mancano resend e calendar

    def test_linger_state_detects_disabled_boot_start(self):
        with patch.object(doctor.shutil, "which", return_value="/usr/bin/loginctl"), \
                patch.dict(doctor.os.environ, {"USER": "tester"}):
            with patch.object(doctor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "no\n", "")):
                self.assertFalse(doctor._linger_state())
            with patch.object(doctor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "yes\n", "")):
                self.assertTrue(doctor._linger_state())

    def test_linger_state_is_unknown_without_loginctl(self):
        with patch.object(doctor.shutil, "which", return_value=None):
            self.assertIsNone(doctor._linger_state())

    def test_every_check_has_label_and_detail(self):
        for check in self.run_checks():
            self.assertTrue(check["label"])
            self.assertTrue(check["detail"])
            self.assertIn(check["status"], {"ok", "warn", "fail", "info"})

    def break_gateway(self):
        self.gateway.write_text(json.dumps({
            "messages": {"queue": {"mode": "steer"}},
            "plugins": {"entries": {"secretary-guard": {"hooks": {
                "allowConversationAccess": True,
            }}}},
            "mcp": {"servers": {"secretary": {"toolFilter": {"include": [
                "request_email", "request_calendar",
            ]}}}},
        }), encoding="utf-8")

    def test_plan_repairs_quote_allowlist_and_policy(self):
        self.break_gateway()
        plan = doctor.plan_fixes(
            self.base, self.run_checks(), self.config, self.gateway
        )
        keys = [item["key"] for item in plan]
        self.assertEqual(keys[:2], ["approval_setup", "gateway_policy"])
        self.assertEqual(keys[-1], "restart:openclaw-gateway.service")
        self.assertTrue(all(item["prompt"].endswith("[s/N] ") for item in plan))

    def test_plan_is_empty_for_healthy_install(self):
        self.assertEqual(
            doctor.plan_fixes(self.base, self.run_checks(), self.config, self.gateway),
            [],
        )

    def test_plan_skips_restarts_when_offline(self):
        self.break_gateway()
        plan = doctor.plan_fixes(
            self.base, self.run_checks(), self.config, self.gateway, can_restart=False
        )
        self.assertEqual(
            [item["key"] for item in plan], ["approval_setup", "gateway_policy"]
        )

    def test_plan_leaves_unfixable_dashboard_alone(self):
        (self.base / "dashboard.html").write_text("vecchia dashboard", encoding="utf-8")
        plan = doctor.plan_fixes(
            self.base, self.run_checks(), self.config, self.gateway, can_restart=False
        )
        self.assertEqual(plan, [])

    def test_run_fixes_applies_each_step_in_order(self):
        self.break_gateway()
        plan = doctor.plan_fixes(
            self.base, self.run_checks(), self.config, self.gateway
        )
        calls = []

        def fake_run(command, **_kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, "ok", "")

        lines = []
        outcome = doctor.run_fixes(
            plan, assume_yes=True, runner=fake_run, out=lines.append
        )
        self.assertEqual(outcome["applied"], [item["key"] for item in plan])
        self.assertEqual(outcome["failed"], [])
        self.assertEqual(calls[0][-1], str(self.base / "approval_setup.py"))
        self.assertEqual(calls[-1][-1], "openclaw-gateway.service")
        self.assertTrue(any("Ricollega i preventivi" in line for line in lines))
        self.assertTrue(any("✅" in line for line in lines))

    def test_run_fixes_makes_no_change_without_confirmation(self):
        self.break_gateway()
        plan = doctor.plan_fixes(
            self.base, self.run_checks(), self.config, self.gateway
        )

        def must_not_run(*_args, **_kwargs):
            raise AssertionError("nessun comando deve partire senza conferma")

        outcome = doctor.run_fixes(
            plan, confirm=lambda _prompt: False, runner=must_not_run,
            out=lambda *_args: None,
        )
        self.assertEqual(outcome["applied"], [])
        self.assertEqual(outcome["skipped"], [item["key"] for item in plan])

    def test_apply_fix_reports_last_error_line(self):
        item = {"key": "x", "command": ["false"], "done": ""}

        def fake_run(command, **_kwargs):
            return subprocess.CompletedProcess(command, 2, "", "prima\nultima riga")

        ok, message = doctor.apply_fix(item, runner=fake_run)
        self.assertFalse(ok)
        self.assertEqual(message, "ultima riga")

    def test_cli_rejects_json_with_fix(self):
        with patch.object(sys, "argv", ["doctor.py", "--json", "--fix"]):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    doctor.main()
        self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
