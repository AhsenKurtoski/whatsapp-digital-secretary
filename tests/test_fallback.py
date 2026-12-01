"""Riserve deterministiche: testi veri, nessun dettaglio tecnico, nessun numero.

La riserva è l'ultimo anello: se anche lei inventasse un prezzo o un orario, la
segreteria mentirebbe al cliente nel momento peggiore.
"""
import re
import unittest

import support  # noqa: F401

import fallback


class FallbackTests(unittest.TestCase):
    def test_every_kind_is_clean_in_both_languages(self):
        for kind in fallback.KINDS:
            for lang in ("it", "en", "italiano", ""):
                text = fallback.reply(kind, lang)
                self.assertTrue(fallback.clean(text), (kind, lang, text))
                self.assertIsNone(re.search(r"\d", text), (kind, lang, text))

    def test_unknown_kind_falls_back_to_unavailable(self):
        self.assertEqual(fallback.reply("boh"), fallback.reply("unavailable"))
        self.assertEqual(
            fallback.for_verdict({"kind": "pdf", "status": "error"}),
            fallback.reply("unavailable"),
        )

    def test_business_name_is_prefixed_only_on_unavailable(self):
        self.assertIn("Officina Demo", fallback.reply("unavailable", "it", "Officina Demo"))
        self.assertNotIn("Officina Demo", fallback.reply("media_unread", "it", "Officina Demo"))

    def test_media_verdicts_map_to_the_right_reserve(self):
        self.assertEqual(
            fallback.for_verdict({"kind": "audio", "status": "unavailable"}),
            fallback.reply("media_unread"),
        )
        self.assertEqual(
            fallback.for_verdict({"kind": "image", "status": "no_text"}),
            fallback.reply("image_unread"),
        )
        self.assertEqual(
            fallback.for_verdict({"blocked": True, "kind": "audio"}),
            fallback.reply("file_blocked"),
        )

    def test_owner_note_contains_customer_and_reason(self):
        note = fallback.owner_note("unavailable", "+393331112222", "timeout del modello", "Mario")
        self.assertIn("+393331112222", note)
        self.assertIn("Mario", note)
        self.assertIn("Motivo tecnico", note)
        self.assertIn("modello", note)

    def test_owner_note_without_customer_still_explains(self):
        note = fallback.owner_note("busy")
        self.assertIn("risposta", note.lower())
        self.assertNotIn("Cliente:", note)

    def test_clean_rejects_technical_details_and_walls_of_text(self):
        self.assertFalse(fallback.clean("Il provider è in rate limit"))
        self.assertFalse(fallback.clean(""))
        self.assertFalse(fallback.clean("\n".join(["riga"] * 4)))
        self.assertTrue(fallback.clean("Ciao, ti rispondo appena possibile."))

    def test_cli_prints_the_reply_and_the_owner_note(self):
        import subprocess
        import sys
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        reply = subprocess.run(
            [sys.executable, str(root / "fallback.py"), "--kind", "media_unread"],
            capture_output=True, text=True,
        )
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertIn("vocale", reply.stdout)
        note = subprocess.run(
            [sys.executable, str(root / "fallback.py"), "--owner-note",
             "--phone", "+393331112222", "--reason", "nessun motore"],
            capture_output=True, text=True,
        )
        self.assertEqual(note.returncode, 0, note.stderr)
        self.assertIn("+393331112222", note.stdout)
        self.assertIn("nessun motore", note.stdout)

    def test_unknown_owner_note_kind_falls_back(self):
        note = fallback.owner_note("sconosciuto", "+39333")
        self.assertIn("risposta", note.lower())

    def test_clean_honours_the_line_budget(self):
        self.assertTrue(fallback.clean("una riga", max_lines=1))
        self.assertFalse(fallback.clean("due\nrighe", max_lines=1))


    def test_owner_note_includes_name_reason_and_language(self):
        note = fallback.owner_note("media_unread", "+39333", "audio illeggibile", name="Anna")
        self.assertIn("Anna", note)
        self.assertIn("Motivo tecnico: audio illeggibile", note)
        english = fallback.owner_note("media_unread", "+39333", "unreadable", lang="en")
        self.assertIn("Technical reason:", english)

    def test_for_verdict_maps_blocked_and_unread_kinds(self):
        self.assertEqual(
            fallback.for_verdict({"kind": "audio", "status": "blocked", "blocked": True}),
            fallback.reply("file_blocked"),
        )
        self.assertEqual(
            fallback.for_verdict({"kind": "audio", "status": "unavailable"}),
            fallback.reply("media_unread"),
        )
        self.assertEqual(
            fallback.for_verdict({"kind": "image", "status": "error"}),
            fallback.reply("image_unread"),
        )

    def test_clean_refuses_technical_details(self):
        self.assertFalse(fallback.clean("Errore: il token non è valido."))
        self.assertFalse(fallback.clean("Il modello non ha risposto."))


if __name__ == "__main__":
    unittest.main()
