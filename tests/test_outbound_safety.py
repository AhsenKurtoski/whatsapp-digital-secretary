"""Anti-ban: nessun numero a freddo, raffiche o messaggi notturni."""
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import support  # noqa: F401

import config
import memory
import outbound_safety

ROME = config.resolve_timezone()
NOON = datetime(2026, 11, 30, 12, 0, tzinfo=ROME)
NIGHT = datetime(2026, 11, 30, 23, 0, tzinfo=ROME)
OWNER = "+393331112222"
CUSTOMER = "+393339998888"


def make_cfg(**overrides):
    """Limiti larghi tranne quello che il singolo test vuole verificare."""
    safety = {
        "min_gap_seconds": 0,
        "max_per_minute": 20,
        "max_per_hour_per_number": 20,
        "duplicate_window_seconds": 0,
        "quiet_hours": [],
    }
    safety.update(overrides)
    return {"owner_number": OWNER, "outbound_safety": safety}


class OutboundSafetyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="safety-test-")
        self.base = Path(self._tmp.name)
        memory.record(CUSTOMER, "user", "Ciao, vorrei un preventivo", base=self.base)

    def tearDown(self):
        self._tmp.cleanup()

    def test_unknown_number_is_never_messaged(self):
        verdict = outbound_safety.check("+393330001111", "Ciao", cfg=make_cfg(),
                                        base=self.base, now=NOON)
        self.assertFalse(verdict["allowed"])
        self.assertIn("sconosciuto", verdict["reason"])

    def test_owner_and_known_contact_are_allowed(self):
        for target in (OWNER, CUSTOMER):
            verdict = outbound_safety.check(target, "Ciao", cfg=make_cfg(),
                                            base=self.base, now=NOON)
            self.assertTrue(verdict["allowed"], verdict)

    def test_invalid_number_is_rejected(self):
        verdict = outbound_safety.check("123", "Ciao", cfg=make_cfg(), base=self.base, now=NOON)
        self.assertFalse(verdict["allowed"])
        self.assertIn("non valido", verdict["reason"])

    def test_identical_text_is_blocked_inside_the_window(self):
        cfg = make_cfg(duplicate_window_seconds=45)
        outbound_safety.record(CUSTOMER, "Preventivo pronto", base=self.base, now=NOON)
        verdict = outbound_safety.check(CUSTOMER, "Preventivo pronto", cfg=cfg,
                                        base=self.base, now=NOON + timedelta(seconds=10))
        self.assertFalse(verdict["allowed"])
        self.assertIn("identico", verdict["reason"])
        self.assertGreater(verdict["retry_after_seconds"], 0)
        later = outbound_safety.check(CUSTOMER, "Preventivo pronto", cfg=cfg,
                                      base=self.base, now=NOON + timedelta(seconds=46))
        self.assertTrue(later["allowed"], later)

    def test_minimum_gap_between_messages(self):
        cfg = make_cfg(min_gap_seconds=3)
        outbound_safety.record(CUSTOMER, "Primo", base=self.base, now=NOON)
        early = outbound_safety.check(CUSTOMER, "Secondo", cfg=cfg, base=self.base,
                                      now=NOON + timedelta(seconds=1))
        self.assertFalse(early["allowed"])
        self.assertIn("qualche secondo", early["reason"])
        ok = outbound_safety.check(CUSTOMER, "Secondo", cfg=cfg, base=self.base,
                                   now=NOON + timedelta(seconds=4))
        self.assertTrue(ok["allowed"], ok)

    def test_per_minute_cap_counts_every_number(self):
        cfg = make_cfg(max_per_minute=2)
        outbound_safety.record(OWNER, "uno", base=self.base, now=NOON)
        outbound_safety.record(CUSTOMER, "due", base=self.base, now=NOON + timedelta(seconds=1))
        verdict = outbound_safety.check(OWNER, "tre", cfg=cfg, base=self.base,
                                        now=NOON + timedelta(seconds=2))
        self.assertFalse(verdict["allowed"])
        self.assertIn("al minuto", verdict["reason"])
        after = outbound_safety.check(OWNER, "tre", cfg=cfg, base=self.base,
                                      now=NOON + timedelta(seconds=61))
        self.assertTrue(after["allowed"], after)

    def test_per_hour_cap_is_per_number(self):
        cfg = make_cfg(max_per_hour_per_number=2, max_per_minute=20)
        for index in range(2):
            outbound_safety.record(CUSTOMER, f"messaggio {index}", base=self.base,
                                   now=NOON + timedelta(seconds=index * 10))
        verdict = outbound_safety.check(CUSTOMER, "terzo", cfg=cfg, base=self.base,
                                        now=NOON + timedelta(seconds=30))
        self.assertFalse(verdict["allowed"])
        self.assertIn("all'ora", verdict["reason"])
        # Un altro numero non è coinvolto dal limite orario del cliente.
        other = outbound_safety.check(OWNER, "promemoria", cfg=cfg, base=self.base,
                                      now=NOON + timedelta(seconds=30))
        self.assertTrue(other["allowed"], other)

    def test_quiet_hours_block_only_proactive_messages(self):
        cfg = make_cfg(quiet_hours=["21:00", "08:00"])
        proactive = outbound_safety.check(OWNER, "Promemoria", kind="proactive", cfg=cfg,
                                          base=self.base, now=NIGHT)
        self.assertFalse(proactive["allowed"])
        self.assertIn("silenzio", proactive["reason"])
        reply = outbound_safety.check(CUSTOMER, "Risposta", kind="reply", cfg=cfg,
                                      base=self.base, now=NIGHT)
        self.assertTrue(reply["allowed"], reply)
        manual = outbound_safety.check(OWNER, "Riepilogo", kind="manual", cfg=cfg,
                                       base=self.base, now=NIGHT)
        self.assertTrue(manual["allowed"], manual)

    def test_quiet_hours_window_wraps_midnight(self):
        self.assertTrue(outbound_safety.in_quiet_hours(NIGHT, ["21:00", "08:00"]))
        self.assertTrue(outbound_safety.in_quiet_hours(NOON, ["12:00", "14:00"]))
        self.assertFalse(outbound_safety.in_quiet_hours(NOON, ["21:00", "08:00"]))
        self.assertFalse(outbound_safety.in_quiet_hours(NOON, []))

    def test_invalid_kind_is_refused(self):
        with self.assertRaises(ValueError):
            outbound_safety.check(CUSTOMER, "Ciao", kind="bulk", cfg=make_cfg(), base=self.base)

    def test_limits_clamp_hostile_values(self):
        clamped = outbound_safety.limits({"outbound_safety": {
            "min_gap_seconds": -5,
            "max_per_minute": 0,
            "max_per_hour_per_number": 9999,
            "duplicate_window_seconds": "x",
            "quiet_hours": ["25:00", "08:00"],
        }})
        self.assertEqual(clamped["min_gap_seconds"], 0)
        self.assertEqual(clamped["max_per_minute"], 1)
        self.assertEqual(clamped["max_per_hour_per_number"], 100)
        self.assertEqual(clamped["duplicate_window_seconds"], 45)
        self.assertEqual(clamped["quiet_hours"], [])

    def test_state_file_is_private_and_prunes(self):
        state = outbound_safety.record(CUSTOMER, "Ciao", base=self.base, now=NOON)
        path = self.base / outbound_safety.STATE_NAME
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertIn(CUSTOMER, state["sends"])
        # Un invio di tre ore fa non conta più nelle finestre, ma il file resta valido.
        outbound_safety.record(CUSTOMER, "Vecchio", base=self.base,
                               now=NOON - timedelta(hours=3))
        fresh = outbound_safety.status(cfg=make_cfg(), base=self.base, now=NOON)
        self.assertEqual(fresh["targets"][CUSTOMER]["last_hour"], 1)
        self.assertFalse(list(self.base.glob("*.tmp")))

    def test_status_reports_limits_and_quiet(self):
        report = outbound_safety.status(cfg=make_cfg(quiet_hours=["21:00", "08:00"]),
                                        base=self.base, now=NIGHT)
        self.assertTrue(report["quiet_now"])
        self.assertEqual(report["limits"]["quiet_hours"], ["21:00", "08:00"])
        self.assertEqual(report["targets"], {})

    def test_self_test_passes(self):
        self.assertEqual(outbound_safety.self_test(), 0)


if __name__ == "__main__":
    unittest.main()
