"""Controllo di produzione: un comando, un sito finto locale, nessuna rete."""
import socket
import unittest

import support  # noqa: F401

import production_check


class ProductionCheckTests(unittest.TestCase):
    def test_self_test_passes(self):
        self.assertEqual(production_check.self_test(), 0)

    def test_unreachable_host_is_reported_not_raised(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        result = production_check.check(f"http://127.0.0.1:{port}")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["checks"][0]["name"], "home")
        self.assertTrue(result["checks"][0]["detail"].startswith("HTTP 0"), result)


if __name__ == "__main__":
    unittest.main()
