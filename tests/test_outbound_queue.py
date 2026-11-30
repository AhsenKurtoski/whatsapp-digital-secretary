"""Coda dei messaggi non consegnati: retry limitato, nessun blocco arretrato."""
import json
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

import support  # noqa: F401

import outbound_queue

ROOT = Path(__file__).resolve().parents[1]
TARGET = "+393331112222"


class OutboundQueueTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="queue-test-")
        self.base = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_enqueue_and_duplicate(self):
        first = outbound_queue.enqueue(TARGET, "Preventivo pronto", "rete giù", base=self.base)
        self.assertTrue(first["queued"])
        self.assertEqual(first["pending"], 1)
        again = outbound_queue.enqueue(TARGET, "Preventivo pronto", "rete giù", base=self.base)
        self.assertFalse(again["queued"])
        self.assertTrue(again["duplicate"])
        self.assertEqual(len(outbound_queue.pending(self.base)), 1)

    def test_empty_message_is_refused(self):
        with self.assertRaises(ValueError):
            outbound_queue.enqueue(TARGET, "   ", base=self.base)

    def test_flush_delivers_and_empties(self):
        outbound_queue.enqueue(TARGET, "Ciao", base=self.base)
        sent = []
        outcome = outbound_queue.flush(
            lambda phone, text: sent.append((phone, text)) or True, base=self.base
        )
        self.assertEqual(outcome, {"attempted": 1, "sent": 1, "dropped": 0, "pending": 0})
        self.assertEqual(sent, [(TARGET, "Ciao")])
        self.assertEqual(outbound_queue.pending(self.base), [])

    def test_failure_counts_attempt_and_waits(self):
        outbound_queue.enqueue(TARGET, "Ciao", base=self.base)
        first = outbound_queue.flush(lambda *_: False, base=self.base)
        self.assertEqual(first["pending"], 1)
        item = outbound_queue.pending(self.base)[0]
        self.assertEqual(item["attempts"], 1)
        self.assertIn("non riuscito", item["last_error"])
        # Intervallo minimo: nessun retry immediato (evita raffiche).
        self.assertEqual(outbound_queue.flush(lambda *_: True, base=self.base)["attempted"], 0)
        later = outbound_queue.flush(
            lambda *_: True, base=self.base, now=datetime.fromtimestamp(time.time() + 121)
        )
        self.assertEqual(later["sent"], 1)

    def test_exception_in_delivery_does_not_break_flush(self):
        outbound_queue.enqueue(TARGET, "Ciao", base=self.base)
        outcome = outbound_queue.flush(
            lambda *_: (_ for _ in ()).throw(RuntimeError("boom")), base=self.base
        )
        self.assertEqual(outcome["pending"], 1)
        self.assertIn("RuntimeError", outbound_queue.pending(self.base)[0]["last_error"])

    def test_message_is_dropped_after_max_attempts(self):
        outbound_queue.enqueue(TARGET, "Vecchio", base=self.base)
        for index in range(outbound_queue.MAX_ATTEMPTS):
            outbound_queue.flush(
                lambda *_: False, base=self.base,
                now=datetime.fromtimestamp(time.time() + 121 * (index + 1)),
            )
        self.assertEqual(outbound_queue.pending(self.base)[0]["attempts"],
                         outbound_queue.MAX_ATTEMPTS)
        dropped = outbound_queue.flush(
            lambda *_: False, base=self.base, now=datetime.fromtimestamp(time.time() + 700)
        )
        self.assertEqual(dropped["dropped"], 1)
        self.assertEqual(outbound_queue.pending(self.base), [])

    def test_stale_message_is_dropped_without_sending(self):
        outbound_queue.enqueue(TARGET, "Troppo vecchio", base=self.base)
        called = []
        outcome = outbound_queue.flush(
            lambda phone, text: called.append(text) or True, base=self.base,
            now=datetime.fromtimestamp(time.time() + outbound_queue.MAX_AGE_SECONDS + 1),
        )
        self.assertEqual(outcome["dropped"], 1)
        self.assertEqual(called, [], "un messaggio vecchio non va inviato in ritardo")

    def test_queue_is_bounded(self):
        for index in range(outbound_queue.MAX_ITEMS + 5):
            outbound_queue.enqueue(TARGET, f"messaggio {index}", base=self.base)
        items = outbound_queue.pending(self.base)
        self.assertEqual(len(items), outbound_queue.MAX_ITEMS)
        self.assertEqual(items[-1]["text"], f"messaggio {outbound_queue.MAX_ITEMS + 4}")

    def test_file_is_private_and_status_reads_it(self):
        outbound_queue.enqueue(TARGET, "Ciao", base=self.base)
        path = self.base / outbound_queue.QUEUE_NAME
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(list(self.base.glob("*.tmp")))
        report = outbound_queue.status(self.base)
        self.assertEqual(report["pending"], 1)
        self.assertTrue(report["oldest"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["items"][0]["target"],
                         TARGET)

    def test_cli_status_exit_code(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "outbound_queue.py"), "--status"],
            capture_output=True, text=True,
            env={"PATH": "/usr/bin:/bin", "HOME": str(self.base),
                 "SECRETARY_BASE": str(self.base)},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("in coda: 0", result.stdout)

    def test_self_test_passes(self):
        self.assertEqual(outbound_queue.self_test(), 0)


if __name__ == "__main__":
    unittest.main()
