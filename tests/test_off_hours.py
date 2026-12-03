"""Fuori orario: risposta deterministica solo con orari configurati e validi.

Nessuna invenzione: se `opening_hours` manca o è scritto male, non parte
nessun messaggio e la FAQ resta quella di sempre. Le ore sono fissate nei test,
così il risultato non dipende da quando gira la suite.
"""
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import support  # noqa: F401

import cache
import config
import live

CFG = {
    "business_name": "Officina Demo",
    "hours": "Lun–Ven 9:00–18:00",
    "city": "Milano",
    "services": ["riparazioni"],
    "site_url": "https://officina.example",
    "pricing_note": "I prezzi li conferma il titolare.",
    "opening_hours": {"days": [1, 2, 3, 4, 5], "open": "09:00", "close": "18:00"},
}
MONDAY_NOON = datetime(2026, 12, 7, 12, 0)     # lunedì, aperto
MONDAY_NIGHT = datetime(2026, 12, 7, 22, 0)    # lunedì, chiuso
SATURDAY = datetime(2026, 12, 5, 10, 0)        # sabato, chiuso


class OffHoursTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hours-test-"))
        env = mock.patch.dict(os.environ, {"GINA_CACHE_FILE": str(self.tmp / "cache.json")})
        env.start()
        self.addCleanup(env.stop)
        cache.reset_shared()
        self.addCleanup(cache.reset_shared)
        self.configure(CFG)

    def configure(self, data: dict) -> None:
        patch = mock.patch.object(config, "_read_file", return_value=dict(data))
        patch.start()
        self.addCleanup(patch.stop)

    def at(self, moment: datetime) -> None:
        patch = mock.patch.object(live, "_now", lambda value=None: moment)
        patch.start()
        self.addCleanup(patch.stop)

    # ── lettura della configurazione ─────────────────────────────────────────
    def test_without_opening_hours_nothing_is_closed(self):
        self.configure({"hours": "Lun–Ven 9:00–18:00"})
        self.assertFalse(live.is_closed(MONDAY_NIGHT))
        self.assertEqual(live.closed_notice("it", MONDAY_NIGHT), ("", ""))
        self.assertEqual(live.next_opening(MONDAY_NIGHT), None)

    def test_invalid_hours_disable_the_reply_instead_of_inventing(self):
        for broken in (
            {"open": "9", "close": "18:00"},
            {"open": "09:00", "close": "09:00"},
            {"open": "25:00", "close": "18:00"},
            {"days": [0, 9], "open": "09:00", "close": "18:00"},
            "Lun–Ven 9–18",
        ):
            self.configure({"hours": "Lun–Ven 9:00–18:00", "opening_hours": broken})
            self.assertEqual(live.opening_hours(), {}, broken)
            self.assertFalse(live.is_closed(MONDAY_NIGHT), broken)

    def test_open_and_closed_inside_the_configured_week(self):
        self.assertFalse(live.is_closed(MONDAY_NOON))
        self.assertTrue(live.is_closed(MONDAY_NIGHT))
        self.assertTrue(live.is_closed(SATURDAY))

    def test_closed_dates_override_the_weekly_schedule(self):
        self.configure({**CFG, "opening_hours": {**CFG["opening_hours"],
                                                 "closed_dates": ["2026-12-07"]}})
        self.assertTrue(live.is_closed(MONDAY_NOON))

    def test_next_opening_skips_the_weekend(self):
        self.at(SATURDAY)
        opening = live.next_opening(SATURDAY)
        self.assertEqual(opening, datetime(2026, 12, 7, 9, 0, tzinfo=opening.tzinfo))
        self.assertIn("lunedì alle 09:00", live._when(opening, "it", SATURDAY))

    # ── messaggio ────────────────────────────────────────────────────────────
    def test_notice_uses_configured_hours_and_says_when_it_reopens(self):
        text, source = live.closed_notice("it", MONDAY_NIGHT)
        self.assertEqual(source, "hours:closed")
        self.assertIn("Adesso siamo chiusi", text)
        self.assertIn("Orari: Lun–Ven 9:00–18:00", text)
        self.assertIn("Riapriamo domani alle 09:00", text)
        self.assertIn("scrivi qui il messaggio", text)

    def test_notice_in_english(self):
        text, _ = live.closed_notice("en", SATURDAY)
        self.assertIn("We are closed right now", text)
        self.assertIn("We reopen Monday at 09:00", text)

    def test_custom_message_wins_and_is_not_rewritten(self):
        self.configure({**CFG, "opening_hours": {**CFG["opening_hours"],
                                                 "message": "Chiusi per ferie, torniamo il 7."}})
        self.assertEqual(
            live.closed_notice("it", MONDAY_NIGHT)[0],
            "Chiusi per ferie, torniamo il 7.",
        )

    def test_open_hours_never_produce_a_closed_message(self):
        self.assertEqual(live.closed_notice("it", MONDAY_NOON), ("", ""))

    # ── FAQ e brief ──────────────────────────────────────────────────────────
    def test_hours_faq_during_closed_hours_does_not_pretend_to_be_open(self):
        answer, source = live.faq_answer("A che ora siete aperti?", "it", MONDAY_NIGHT)
        self.assertEqual(source, "hours:closed")
        self.assertIn("Adesso siamo chiusi", answer)
        self.assertNotIn("Siamo aperti Lun", answer)

    def test_hours_faq_still_answers_normally_when_open(self):
        self.assertEqual(
            live.faq_answer("A che ora siete aperti?", "it", MONDAY_NOON),
            ("Siamo aperti Lun–Ven 9:00–18:00.", "faq:hours"),
        )

    def test_brief_returns_the_closed_reply_only_when_there_is_no_other_answer(self):
        self.at(MONDAY_NIGHT)
        closed = live.brief("Vorrei un preventivo per un cancello")
        self.assertTrue(closed["hit"])
        self.assertEqual(closed["source"], "hours:closed")
        self.assertIn("Adesso siamo chiusi", closed["answer"])
        prices = live.brief("Quanto costa?")
        self.assertEqual(prices["source"], "faq:prices")
        self.assertIn("prezzi", prices["answer"])

    def test_brief_without_opening_hours_keeps_working_as_before(self):
        self.configure({"hours": "Lun–Ven 9:00–18:00", "pricing_note": "Su richiesta."})
        result = live.brief("Vorrei un preventivo per un cancello")
        self.assertFalse(result["hit"])
        self.assertEqual(result["answer"], "")


if __name__ == "__main__":
    unittest.main()
