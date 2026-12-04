"""Preventivo: il cliente accetta o rifiuta con un comando esplicito.

Il comando contiene il numero del preventivo e viene accettato solo dal
telefono registrato su quella richiesta. Una frase generica o un altro numero
non cambiano lo stato.
"""
import unittest

import support  # noqa: F401

import approval_store
import live
import quote_pdf


class QuoteAcceptanceTests(unittest.TestCase):
    PHONE = "+393331112222"

    def setUp(self):
        approval_store.QUEUE.unlink(missing_ok=True)

    def _approved_quote(self):
        quote = quote_pdf.demo_quote(approval_store.CFG)
        quote["client_phone"] = self.PHONE
        row = approval_store.append_request(
            "quote", quote, client_name="Cliente Demo", client_phone=self.PHONE
        )
        approval_store.set_status(row["id"], "approved", result="email inviata")
        return row["payload"]["number"]

    def test_customer_accepts_from_the_registered_phone(self):
        number = self._approved_quote()
        reply = approval_store.record_customer_reply(self.PHONE, f"ACCETTO {number}")
        self.assertTrue(reply["ok"], reply)
        row = approval_store.get_request(reply["request_id"])
        self.assertEqual(row["customer_status"], "accepted")
        self.assertEqual(row["customer_source"], "whatsapp")
        self.assertTrue(row["customer_responded_at"])

    def test_customer_refuses_from_the_registered_phone(self):
        number = self._approved_quote()
        reply = approval_store.record_customer_reply(self.PHONE, f"RIFIUTO {number}")
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(
            approval_store.get_request(reply["request_id"])["customer_status"], "declined"
        )

    def test_another_phone_cannot_change_the_quote(self):
        number = self._approved_quote()
        reply = approval_store.record_customer_reply("+393339999999", f"ACCETTO {number}")
        self.assertFalse(reply["ok"])
        self.assertIn("non corrisponde", reply["error"])

    def test_non_accetto_is_a_refusal_not_an_acceptance(self):
        number = self._approved_quote()
        reply = approval_store.record_customer_reply(self.PHONE, f"NON ACCETTO {number}")
        self.assertTrue(reply["ok"], reply)
        row = approval_store.get_request(reply["request_id"])
        self.assertEqual(row["customer_status"], "declined")

    def test_generic_text_does_not_change_the_quote(self):
        self._approved_quote()
        self.assertIsNone(approval_store.record_customer_reply(self.PHONE, "Va bene, grazie"))

    def test_inbound_pipeline_records_the_customer_reply(self):
        number = self._approved_quote()
        result = live.record_inbound(self.PHONE, f"ACCETTO {number}")
        self.assertEqual(result["quote"]["status"], "accepted")
        self.assertTrue(result["quote"]["ok"])


if __name__ == "__main__":
    unittest.main()
