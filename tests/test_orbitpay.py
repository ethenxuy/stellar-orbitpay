"""Offline unit tests: python3 -m unittest discover -s tests -v"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from orbitpay import PaymentRequest, valid_address, valid_amount, valid_memo

ADDR = "G" + "A" * 55  # shape-valid test address (not a real account)


class TestValidation(unittest.TestCase):
    def test_address(self):
        self.assertTrue(valid_address(ADDR))
        self.assertFalse(valid_address("G123"))
        self.assertFalse(valid_address(""))

    def test_amount(self):
        self.assertTrue(valid_amount("1.5"))
        self.assertTrue(valid_amount("0.0000001"))
        self.assertFalse(valid_amount("0"))
        self.assertFalse(valid_amount("-3"))
        self.assertFalse(valid_amount("1.12345678"))  # 8 decimals > Stellar precision

    def test_memo_28_bytes(self):
        self.assertTrue(valid_memo("x" * 28))
        self.assertFalse(valid_memo("x" * 29))
        self.assertFalse(valid_memo("发票" * 10))  # 60 UTF-8 bytes


class TestLinks(unittest.TestCase):
    def test_sep7_uri(self):
        req = PaymentRequest(ADDR, "2.5", "invoice-001", "Design work")
        uri = req.sep7_uri()
        self.assertTrue(uri.startswith("web+stellar:pay?"))
        self.assertIn("destination=" + ADDR, uri)
        self.assertIn("amount=2.5", uri)
        self.assertIn("memo=invoice-001", uri)
        self.assertIn("memo_type=MEMO_TEXT", uri)

    def test_share_link(self):
        req = PaymentRequest(ADDR, "2.5", "invoice-001")
        link = req.share_link("http://127.0.0.1:8765/")
        self.assertTrue(link.startswith("http://127.0.0.1:8765/pay?"))
        self.assertIn("memo=invoice-001", link)

    def test_validate_collects_errors(self):
        self.assertEqual(len(PaymentRequest("bad", "0", "x" * 29).validate()), 3)
        self.assertEqual(PaymentRequest(ADDR, "1", "ok").validate(), [])


if __name__ == "__main__":
    unittest.main()
