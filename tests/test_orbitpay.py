"""Offline unit tests: python3 -m unittest discover -s tests -v

All Horizon access is mocked (orbitpay._get_json is patched), so the
suite runs with no network.
"""
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent))

import orbitpay
from orbitpay import (
    TESTNET_USDC_ISSUER,
    PaymentRequest,
    find_payment,
    memo_hash_for,
    valid_address,
    valid_amount,
    valid_memo,
    verify_tx_hash,
)

ADDR = "G" + "A" * 55  # shape-valid test address (not a real account)
OTHER = "G" + "B" * 55
PAYER = "G" + "C" * 55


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


# ---------------------------------------------------------------------------
# Fake Horizon
# ---------------------------------------------------------------------------

def make_hash(i: int) -> str:
    return f"{i:064x}"


def make_tx(i: int, memo: str = "invoice-001", successful: bool = True,
            memo_type: str = "text") -> dict:
    return {
        "hash": make_hash(i),
        "successful": successful,
        "memo": memo,
        "memo_type": memo_type,
        "ledger": 1000 + i,
        "created_at": "2026-12-28T00:00:00Z",
        "source_account": PAYER,
        "paging_token": str(100000 - i),
    }


def pay_op(to: str = ADDR, amount: str = "1.5", asset_type: str = "native",
           asset_code: str | None = None, asset_issuer: str | None = None) -> dict:
    op = {"type": "payment", "from": PAYER, "to": to,
          "amount": amount, "asset_type": asset_type}
    if asset_code:
        op["asset_code"] = asset_code
    if asset_issuer:
        op["asset_issuer"] = asset_issuer
    return op


def usdc_op(to: str = ADDR, amount: str = "1.0000000",
            issuer: str = TESTNET_USDC_ISSUER) -> dict:
    return pay_op(to=to, amount=amount, asset_type="credit_alphanum4",
                  asset_code="USDC", asset_issuer=issuer)


class FakeHorizon:
    """Stand-in for orbitpay._get_json serving a fixed transaction list.

    ``txs`` is newest-first, like Horizon's order=desc. Operations default
    to one native payment of 1.5 XLM to ADDR unless overridden per hash.
    """

    def __init__(self, txs, ops_by_hash=None, account_error=None,
                 account_error_with_cursor=None, fail_tx_hashes=(),
                 fail_ops_hashes=()):
        self.txs = txs
        self.ops_by_hash = ops_by_hash or {}
        self.account_error = account_error
        self.account_error_with_cursor = account_error_with_cursor
        self.fail_tx_hashes = set(fail_tx_hashes)
        self.fail_ops_hashes = set(fail_ops_hashes)

    def __call__(self, url, timeout=20):
        parsed = urllib.parse.urlparse(url)
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        parts = [p for p in parsed.path.split("/") if p]

        if parts[:1] == ["accounts"] and parts[2:] == ["transactions"]:
            if self.account_error is not None:
                raise self.account_error
            if qs.get("cursor") and self.account_error_with_cursor is not None:
                raise self.account_error_with_cursor
            return {"_embedded": {"records": self._page(self.txs, qs)}}

        if parts[:1] == ["transactions"] and len(parts) == 2:
            tx_hash = parts[1]
            if tx_hash in self.fail_tx_hashes:
                raise TimeoutError("horizon timed out")
            for tx in self.txs:
                if tx["hash"] == tx_hash:
                    return tx
            raise Exception("HTTP Error 404: Not Found")

        if parts[:1] == ["transactions"] and parts[2:] == ["operations"]:
            tx_hash = parts[1]
            if tx_hash in self.fail_ops_hashes:
                raise TimeoutError("horizon timed out")
            ops = self.ops_by_hash.get(tx_hash, [pay_op()])
            ops = [dict(op, paging_token=str(5000 - n)) for n, op in enumerate(ops)]
            return {"_embedded": {"records": self._page(ops, qs)}}

        raise AssertionError(f"unexpected URL in test: {url}")

    @staticmethod
    def _page(records, qs):
        limit = int(qs.get("limit", 10))
        start = 0
        if qs.get("cursor"):
            for idx, rec in enumerate(records):
                if rec.get("paging_token") == qs["cursor"]:
                    start = idx + 1
                    break
        return records[start:start + limit]


def expected_req(**kw) -> PaymentRequest:
    kw.setdefault("memo", "invoice-001")
    return PaymentRequest(ADDR, "1.5", **kw)


def filler(n: int, start: int = 1) -> list[dict]:
    """n newest-first transactions that do not match (wrong memo)."""
    return [make_tx(i, memo=f"other-{i}") for i in range(start, start + n)]


class TestFindPayment(unittest.TestCase):
    def run_find(self, fake, req=None, **kw):
        with patch.object(orbitpay, "_get_json", fake):
            return find_payment(req or expected_req(), **kw)

    def test_31st_payment_found(self):
        # The old scan stopped at 30; the payment is the 31st newest.
        txs = filler(30) + [make_tx(31)]
        result = self.run_find(FakeHorizon(txs))
        self.assertEqual(result["status"], "PAID")
        self.assertTrue(result["paid"])
        self.assertEqual(result["scanned"], 31)
        self.assertEqual(result["network"], "stellar-testnet")
        self.assertEqual(result["amount"], "1.5")
        self.assertEqual(result["memo"], "invoice-001")
        self.assertTrue(result["memo_matched"])
        self.assertEqual(result["tx_hash"], make_hash(31))
        self.assertIn(make_hash(31), result["explorer_url"])

    def test_payment_beyond_first_page_found(self):
        txs = filler(60) + [make_tx(61)]  # 61st: needs cursor page 2
        result = self.run_find(FakeHorizon(txs))
        self.assertEqual(result["status"], "PAID")
        self.assertEqual(result["scanned"], 61)
        self.assertEqual(result["scan"]["pages"], 2)
        self.assertEqual(result["scan"]["page_size"], 50)

    def test_wrong_memo_unpaid_with_scan_explanation(self):
        txs = [make_tx(1, memo="invoice-999")]
        result = self.run_find(FakeHorizon(txs))
        self.assertEqual(result["status"], "UNPAID")
        self.assertFalse(result["paid"])
        self.assertEqual(result["scanned"], 1)
        self.assertTrue(result["scan"]["exhausted"])
        self.assertIn("Scanned all 1", result["explanation"])

    def test_wrong_address_unpaid(self):
        txs = [make_tx(1)]
        fake = FakeHorizon(txs, {make_hash(1): [pay_op(to=OTHER)]})
        result = self.run_find(fake)
        self.assertEqual(result["status"], "UNPAID")
        self.assertFalse(result["paid"])

    def test_amount_insufficient_unpaid(self):
        txs = [make_tx(1)]
        fake = FakeHorizon(txs, {make_hash(1): [pay_op(amount="1.4999999")]})
        result = self.run_find(fake)
        self.assertEqual(result["status"], "UNPAID")
        self.assertFalse(result["paid"])

    def test_horizon_timeout_unknown_never_unpaid(self):
        fake = FakeHorizon([], account_error=TimeoutError("timed out"))
        result = self.run_find(fake)
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertFalse(result["paid"])
        self.assertIn("timed out", result["error"])
        self.assertIn("do not treat", result["explanation"])

    def test_horizon_error_on_second_page_unknown(self):
        txs = filler(60)  # first page fine, second page fails
        fake = FakeHorizon(txs, account_error_with_cursor=Exception("HTTP 500"))
        result = self.run_find(fake)
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["scanned"], 50)

    def test_duplicate_memo_first_insufficient_second_matches(self):
        txs = [make_tx(1), make_tx(2)]  # same memo, newest first
        fake = FakeHorizon(txs, {
            make_hash(1): [pay_op(amount="0.5")],   # duplicate memo, short
            make_hash(2): [pay_op(amount="1.5")],   # the real payment
        })
        result = self.run_find(fake)
        self.assertEqual(result["status"], "PAID")
        self.assertEqual(result["tx_hash"], make_hash(2))

    def test_duplicate_memo_none_matches_unpaid(self):
        txs = [make_tx(1), make_tx(2)]
        fake = FakeHorizon(txs, {
            make_hash(1): [pay_op(amount="0.5")],
            make_hash(2): [pay_op(to=OTHER)],
        })
        result = self.run_find(fake)
        self.assertEqual(result["status"], "UNPAID")
        self.assertEqual(result["scanned"], 2)

    def test_unpaid_truncated_range_explanation(self):
        result = self.run_find(FakeHorizon(filler(600)))
        self.assertEqual(result["status"], "UNPAID")
        self.assertEqual(result["scanned"], 500)  # 10 pages x 50, bounded
        self.assertEqual(result["scan"]["pages"], 10)
        self.assertTrue(result["scan"]["truncated"])
        self.assertFalse(result["scan"]["exhausted"])
        self.assertIn("500 most recent", result["explanation"])
        self.assertIn("older", result["explanation"])

    def test_timeout_budget_zero_unknown(self):
        result = self.run_find(FakeHorizon([make_tx(1)]), timeout_budget=0)
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["scanned"], 0)

    def test_candidate_verify_failure_unknown(self):
        # Memo matches but the candidate tx itself cannot be read.
        fake = FakeHorizon([make_tx(1)], fail_tx_hashes={make_hash(1)})
        result = self.run_find(fake)
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertFalse(result["paid"])

    def test_legacy_scan_cap_still_bounds(self):
        txs = filler(30) + [make_tx(31)]
        result = self.run_find(FakeHorizon(txs), scan=30)
        self.assertEqual(result["status"], "UNPAID")
        self.assertEqual(result["scanned"], 30)


class TestVerifyTxHash(unittest.TestCase):
    def run_verify(self, fake, tx_hash=None, req=None):
        with patch.object(orbitpay, "_get_json", fake):
            return verify_tx_hash(tx_hash or make_hash(1), req or expected_req())

    def test_true_match_paid(self):
        result = self.run_verify(FakeHorizon([make_tx(1)]))
        self.assertTrue(result["matches_expected"])
        self.assertEqual(result["status"], "PAID")
        self.assertEqual(result["network"], "stellar-testnet")
        self.assertEqual(result["amount"], "1.5")
        self.assertTrue(result["memo_matched"])
        self.assertIn(make_hash(1), result["explorer_url"])

    def test_wrong_memo_no_match(self):
        result = self.run_verify(FakeHorizon([make_tx(1, memo="invoice-999")]))
        self.assertFalse(result["matches_expected"])
        self.assertEqual(result["status"], "UNPAID")
        self.assertFalse(result["memo_matched"])

    def test_wrong_address_no_match(self):
        fake = FakeHorizon([make_tx(1)], {make_hash(1): [pay_op(to=OTHER, amount="99")]})
        result = self.run_verify(fake)
        self.assertFalse(result["matches_expected"])

    def test_amount_insufficient_no_match(self):
        fake = FakeHorizon([make_tx(1)], {make_hash(1): [pay_op(amount="1.49")]})
        result = self.run_verify(fake)
        self.assertFalse(result["matches_expected"])
        self.assertIsNone(result["amount"])

    def test_multi_op_wrong_plus_insufficient_no_match(self):
        fake = FakeHorizon([make_tx(1)], {make_hash(1): [
            pay_op(to=OTHER, amount="99"),
            pay_op(to=ADDR, amount="0.5"),
            {"type": "manage_data", "name": "x"},
        ]})
        result = self.run_verify(fake)
        self.assertFalse(result["matches_expected"])

    def test_multi_op_split_amounts_not_summed(self):
        fake = FakeHorizon([make_tx(1)], {make_hash(1): [
            pay_op(amount="0.75"), pay_op(amount="0.75"),
        ]})
        result = self.run_verify(fake)
        self.assertFalse(result["matches_expected"])

    def test_multi_op_one_true_match_counts(self):
        fake = FakeHorizon([make_tx(1)], {make_hash(1): [
            pay_op(to=OTHER, amount="0.1"),
            pay_op(to=ADDR, amount="2.0"),
        ]})
        result = self.run_verify(fake)
        self.assertTrue(result["matches_expected"])
        self.assertEqual(result["amount"], "2.0")

    def test_issued_xlm_asset_not_counted(self):
        fake = FakeHorizon([make_tx(1)], {make_hash(1): [
            pay_op(amount="99", asset_type="credit_alphanum4", asset_code="XLM"),
        ]})
        result = self.run_verify(fake)
        self.assertFalse(result["matches_expected"])

    def test_horizon_error_unknown(self):
        fake = FakeHorizon([make_tx(1)], fail_tx_hashes={make_hash(1)})
        result = self.run_verify(fake)
        self.assertFalse(result["found"])
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertFalse(result["matches_expected"])

    def test_ops_error_unknown_not_unpaid(self):
        fake = FakeHorizon([make_tx(1)], fail_ops_hashes={make_hash(1)})
        result = self.run_verify(fake)
        self.assertTrue(result["found"])
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertFalse(result["matches_expected"])

    def test_failed_tx_no_match(self):
        result = self.run_verify(FakeHorizon([make_tx(1, successful=False)]))
        self.assertFalse(result["matches_expected"])

    def test_memo_type_hash_no_match(self):
        tx = make_tx(1, memo_type="hash")  # same string, wrong memo type
        result = self.run_verify(FakeHorizon([tx]))
        self.assertFalse(result["matches_expected"])
        self.assertFalse(result["memo_matched"])


class TestMemoHash(unittest.TestCase):
    def test_hash_format_and_sep7_hides_plaintext(self):
        req = PaymentRequest(ADDR, "1.5", "invoice-001", memo_hash=True)
        self.assertEqual(req.onchain_memo, memo_hash_for("invoice-001"))
        self.assertTrue(req.onchain_memo.startswith("op1:"))
        self.assertLessEqual(len(req.onchain_memo.encode()), 28)
        uri = req.sep7_uri()
        self.assertIn("memo=" + urllib.parse.quote(req.onchain_memo, safe=""), uri)
        self.assertNotIn("invoice-001", uri)

    def test_long_invoice_id_validates_only_in_hash_mode(self):
        long_id = "invoice-2026-12-28-customer-abcdef-0001"  # >28 bytes
        self.assertEqual(
            PaymentRequest(ADDR, "1.5", long_id, memo_hash=True).validate(), [])
        self.assertTrue(PaymentRequest(ADDR, "1.5", long_id).validate())
        self.assertTrue(
            PaymentRequest(ADDR, "1.5", "", memo_hash=True).validate())

    def test_share_link_and_dict_carry_flag(self):
        req = PaymentRequest(ADDR, "1.5", "invoice-001", memo_hash=True)
        link = req.share_link("http://127.0.0.1:8765/")
        self.assertIn("memo=invoice-001", link)
        self.assertIn("memo_hash=1", link)
        d = req.to_dict()
        self.assertTrue(d["memo_hash"])
        self.assertEqual(d["onchain_memo"], memo_hash_for("invoice-001"))

    def test_verify_matches_hashed_memo_not_plaintext(self):
        req = PaymentRequest(ADDR, "1.5", "invoice-001", memo_hash=True)
        hashed = FakeHorizon([make_tx(1, memo=memo_hash_for("invoice-001"))])
        with patch.object(orbitpay, "_get_json", hashed):
            self.assertTrue(verify_tx_hash(make_hash(1), req)["matches_expected"])
        plaintext = FakeHorizon([make_tx(1, memo="invoice-001")])
        with patch.object(orbitpay, "_get_json", plaintext):
            self.assertFalse(verify_tx_hash(make_hash(1), req)["matches_expected"])

    def test_find_payment_hashed_memo_paid(self):
        req = PaymentRequest(ADDR, "1.5", "invoice-001", memo_hash=True)
        fake = FakeHorizon(filler(5) + [make_tx(6, memo=memo_hash_for("invoice-001"))])
        with patch.object(orbitpay, "_get_json", fake):
            result = find_payment(req)
        self.assertEqual(result["status"], "PAID")
        self.assertEqual(result["memo"], memo_hash_for("invoice-001"))
        self.assertTrue(result["memo_matched"])

    def test_plaintext_default_backwards_compatible(self):
        req = PaymentRequest(ADDR, "1.5", "invoice-001")
        self.assertFalse(req.memo_hash)
        self.assertEqual(req.onchain_memo, "invoice-001")
        self.assertIn("memo=invoice-001", req.sep7_uri())
        self.assertNotIn("memo_hash", req.share_link("http://127.0.0.1:8765/"))


class TestAsset(unittest.TestCase):
    """Issued-asset (e.g. testnet USDC) requests; XLM stays the default."""

    def usdc_req(self, **kw) -> PaymentRequest:
        kw.setdefault("memo", "orbitpay-usdc-1")
        return PaymentRequest(ADDR, "1", asset_code="USDC",
                              asset_issuer=TESTNET_USDC_ISSUER, **kw)

    def test_testnet_usdc_issuer_pinned(self):
        # Circle's testnet USDC issuer, per Circle/Stellar developer docs.
        self.assertEqual(
            TESTNET_USDC_ISSUER,
            "GBBD47IF6LWK7P7MDEVSCWR7DPUWV3NY3DTQEVFL4NAT4AQH3ZLLFLA5")

    def test_default_is_native_xlm_backwards_compatible(self):
        req = PaymentRequest(ADDR, "2.5", "invoice-001")
        self.assertTrue(req.is_native)
        self.assertEqual(req.validate(), [])
        self.assertNotIn("asset_code", req.sep7_uri())
        self.assertNotIn("asset_issuer", req.sep7_uri())
        self.assertNotIn("asset_code", req.share_link("http://127.0.0.1:8765/"))

    def test_usdc_sep7_and_share_link_carry_asset(self):
        req = self.usdc_req()
        self.assertFalse(req.is_native)
        self.assertEqual(req.validate(), [])
        uri = req.sep7_uri()
        self.assertIn("asset_code=USDC", uri)
        self.assertIn("asset_issuer=" + TESTNET_USDC_ISSUER, uri)
        self.assertIn("amount=1", uri)
        link = req.share_link("http://127.0.0.1:8765/")
        self.assertIn("asset_code=USDC", link)
        self.assertIn("asset_issuer=" + TESTNET_USDC_ISSUER, link)
        self.assertEqual(req.to_dict()["asset_code"], "USDC")

    def test_asset_validation(self):
        # Issued asset without / with a malformed issuer is rejected.
        self.assertTrue(PaymentRequest(ADDR, "1", asset_code="USDC").validate())
        self.assertTrue(PaymentRequest(
            ADDR, "1", asset_code="USDC", asset_issuer="not-a-key").validate())
        # Malformed asset code is rejected.
        self.assertTrue(PaymentRequest(
            ADDR, "1", asset_code="US DC!",
            asset_issuer=TESTNET_USDC_ISSUER).validate())
        self.assertTrue(PaymentRequest(
            ADDR, "1", asset_code="TOOLONGCODE13",
            asset_issuer=TESTNET_USDC_ISSUER).validate())
        # "XLM" WITH an issuer is an issued look-alike, not native.
        issued_xlm = PaymentRequest(ADDR, "1", asset_code="XLM",
                                    asset_issuer=TESTNET_USDC_ISSUER)
        self.assertFalse(issued_xlm.is_native)
        self.assertEqual(issued_xlm.validate(), [])
        self.assertIn("asset_issuer=", issued_xlm.sep7_uri())

    def test_verify_usdc_payment_paid(self):
        fake = FakeHorizon([make_tx(1, memo="orbitpay-usdc-1")],
                           {make_hash(1): [usdc_op()]})
        with patch.object(orbitpay, "_get_json", fake):
            result = verify_tx_hash(make_hash(1), self.usdc_req())
        self.assertTrue(result["matches_expected"])
        self.assertEqual(result["status"], "PAID")
        self.assertEqual(result["expected_asset_code"], "USDC")
        self.assertEqual(result["expected_asset_issuer"], TESTNET_USDC_ISSUER)
        self.assertEqual(result["matched_payment"]["asset_code"], "USDC")
        self.assertEqual(result["matched_payment"]["asset_issuer"],
                         TESTNET_USDC_ISSUER)
        self.assertEqual(result["amount"], "1.0000000")

    def test_verify_usdc_wrong_issuer_no_match(self):
        fake = FakeHorizon([make_tx(1, memo="orbitpay-usdc-1")],
                           {make_hash(1): [usdc_op(issuer=OTHER)]})
        with patch.object(orbitpay, "_get_json", fake):
            result = verify_tx_hash(make_hash(1), self.usdc_req())
        self.assertFalse(result["matches_expected"])
        self.assertEqual(result["status"], "UNPAID")

    def test_verify_native_xlm_does_not_satisfy_usdc(self):
        fake = FakeHorizon([make_tx(1, memo="orbitpay-usdc-1")],
                           {make_hash(1): [pay_op(amount="99")]})  # native
        with patch.object(orbitpay, "_get_json", fake):
            result = verify_tx_hash(make_hash(1), self.usdc_req())
        self.assertFalse(result["matches_expected"])

    def test_verify_usdc_does_not_satisfy_native_xlm(self):
        fake = FakeHorizon([make_tx(1)], {make_hash(1): [usdc_op(amount="99")]})
        with patch.object(orbitpay, "_get_json", fake):
            result = verify_tx_hash(make_hash(1), expected_req())
        self.assertFalse(result["matches_expected"])

    def test_find_payment_usdc_paid(self):
        fake = FakeHorizon(
            filler(3) + [make_tx(4, memo="orbitpay-usdc-1")],
            {make_hash(4): [usdc_op()]})
        with patch.object(orbitpay, "_get_json", fake):
            result = find_payment(self.usdc_req())
        self.assertEqual(result["status"], "PAID")
        self.assertEqual(result["expected_asset_code"], "USDC")
        self.assertEqual(result["expected_asset_issuer"], TESTNET_USDC_ISSUER)


if __name__ == "__main__":
    unittest.main()


class TestPathPaymentOps(unittest.TestCase):
    def test_path_payment_strict_receive_counts(self):
        import orbitpay
        tx = {"successful": True, "memo": "invoice-001", "memo_type": "text",
              "ledger": 1, "created_at": "2026-12-28T00:00:00Z", "source_account": ADDR}
        ops = {"_embedded": {"records": [{
            "type": "path_payment_strict_receive", "from": ADDR, "to": ADDR,
            "amount": "2.5", "asset_type": "native", "paging_token": "1"}]},
            "_links": {"next": {"href": ""}}}
        orig = orbitpay._get_json
        orbitpay._get_json = lambda url, timeout=20: tx if "/operations" not in url else ops
        try:
            r = orbitpay.verify_tx_hash("a" * 64, PaymentRequest(ADDR, "2.5", "invoice-001"))
        finally:
            orbitpay._get_json = orig
        self.assertTrue(r["matches_expected"])
        self.assertEqual(r["status"], "PAID")
