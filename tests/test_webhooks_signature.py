"""Webhook: firma con timestamp, finestra anti-replay e transizione."""
import time
import unittest

import support  # noqa: F401

import webhooks

BODY = b'{"event":"lead.created","data":{"phone":"+39333"}}'
SECRET = "s3cret"


class WebhookSignatureTests(unittest.TestCase):
    def test_fresh_signature_is_accepted(self):
        stamp = int(time.time())
        result = webhooks.verify(BODY, webhooks.signature(SECRET, stamp, BODY), stamp, SECRET)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["reason"], "ok")
        self.assertLessEqual(result["age_seconds"], 2)

    def test_replayed_signature_outside_the_window_is_stale(self):
        old = int(time.time()) - webhooks.SIGNATURE_TOLERANCE_SECONDS - 1
        result = webhooks.verify(BODY, webhooks.signature(SECRET, old, BODY), old, SECRET)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason"], "stale")
        self.assertGreater(result["age_seconds"], webhooks.SIGNATURE_TOLERANCE_SECONDS)

    def test_tampered_body_or_wrong_secret_is_invalid(self):
        stamp = int(time.time())
        good = webhooks.signature(SECRET, stamp, BODY)
        self.assertEqual(
            webhooks.verify(BODY + b" ", good, stamp, SECRET)["reason"], "invalid"
        )
        self.assertEqual(webhooks.verify(BODY, good, stamp, "altro")["reason"], "invalid")

    def test_missing_signature_is_rejected(self):
        self.assertEqual(webhooks.verify(BODY, None, int(time.time()), SECRET)["reason"],
                         "missing")
        self.assertFalse(webhooks.verify(BODY, "", int(time.time()), SECRET)["ok"])

    def test_legacy_body_only_signature_during_transition(self):
        legacy = webhooks.legacy_signature(SECRET, BODY)
        accepted = webhooks.verify(BODY, legacy, None, SECRET)
        self.assertTrue(accepted["ok"], accepted)
        self.assertEqual(accepted["reason"], "legacy")
        # Dopo la transizione (30 giorni) si rifiuta la firma vecchia.
        self.assertFalse(webhooks.verify(BODY, legacy, None, SECRET, allow_legacy=False)["ok"])

    def test_garbage_timestamp_is_invalid(self):
        self.assertEqual(
            webhooks.verify(BODY, "sha256=deadbeef", "ieri", SECRET)["reason"], "invalid"
        )

    def test_self_test_sends_timestamp_and_rejects_replay(self):
        self.assertIsNone(webhooks.self_test())


if __name__ == "__main__":
    unittest.main()
