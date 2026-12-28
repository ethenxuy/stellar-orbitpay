"""OrbitPay core logic: SEP-0007 payment links + Horizon verification.

Pure functions where possible so judges can unit-test without network.
Network calls go to Stellar testnet Horizon only.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, asdict

HORIZON_TESTNET = "https://horizon-testnet.stellar.org"
FRIENDBOT = "https://friendbot.stellar.org"
EXPLORER_TX = "https://stellar.expert/explorer/testnet/tx/{hash}"

# Stellar public keys are 56-char base32 starting with G.
_ADDRESS_RE = re.compile(r"^G[A-Z2-7]{55}$")
_AMOUNT_RE = re.compile(r"^\d+(\.\d{1,7})?$")


def valid_address(addr: str) -> bool:
    return bool(_ADDRESS_RE.match(addr or ""))


def valid_amount(amount: str) -> bool:
    return bool(_AMOUNT_RE.match(amount or "")) and float(amount) > 0


def valid_memo(memo: str) -> bool:
    # MEMO_TEXT is limited to 28 bytes on Stellar.
    return len((memo or "").encode("utf-8")) <= 28


@dataclass
class PaymentRequest:
    destination: str
    amount: str            # XLM, decimal string, up to 7 dp
    memo: str = ""         # invoice id, <=28 bytes
    label: str = ""        # human label shown on the pay page

    def validate(self) -> list[str]:
        errors = []
        if not valid_address(self.destination):
            errors.append("destination must be a Stellar public key (G..., 56 chars)")
        if not valid_amount(self.amount):
            errors.append("amount must be a positive XLM amount with up to 7 decimals")
        if not valid_memo(self.memo):
            errors.append("memo must be at most 28 bytes (Stellar MEMO_TEXT limit)")
        return errors

    def sep7_uri(self) -> str:
        """SEP-0007 `web+stellar:pay` URI any Stellar wallet can open."""
        params = {"destination": self.destination, "amount": self.amount}
        if self.memo:
            params["memo"] = self.memo
            params["memo_type"] = "MEMO_TEXT"
        if self.label:
            params["msg"] = self.label[:300]
        return "web+stellar:pay?" + urllib.parse.urlencode(params)

    def share_link(self, base_url: str) -> str:
        params = {"to": self.destination, "amount": self.amount}
        if self.memo:
            params["memo"] = self.memo
        if self.label:
            params["label"] = self.label
        return base_url.rstrip("/") + "/pay?" + urllib.parse.urlencode(params)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["sep7_uri"] = self.sep7_uri()
        return d


def _get_json(url: str, timeout: int = 20) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def verify_tx_hash(tx_hash: str, expected: PaymentRequest | None = None) -> dict:
    """Verify one transaction on testnet Horizon.

    Returns a plain dict: found, successful, memo, payments[], matches_expected.
    """
    tx_hash = (tx_hash or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", tx_hash):
        return {"found": False, "error": "tx hash must be 64 hex characters"}
    try:
        tx = _get_json(f"{HORIZON_TESTNET}/transactions/{tx_hash}")
        ops = _get_json(f"{HORIZON_TESTNET}/transactions/{tx_hash}/operations?limit=50")
    except Exception as exc:  # Horizon 404 etc.
        return {"found": False, "tx_hash": tx_hash, "error": str(exc)}

    payments = [
        {
            "from": op.get("from"),
            "to": op.get("to"),
            "amount": op.get("amount"),
            "asset": "XLM" if op.get("asset_type") == "native" else op.get("asset_code"),
        }
        for op in ops.get("_embedded", {}).get("records", [])
        if op.get("type") == "payment"
    ]
    result = {
        "found": True,
        "tx_hash": tx_hash,
        "successful": tx.get("successful"),
        "ledger": tx.get("ledger"),
        "created_at": tx.get("created_at"),
        "memo": tx.get("memo", ""),
        "memo_type": tx.get("memo_type"),
        "source_account": tx.get("source_account"),
        "payments": payments,
        "explorer_url": EXPLORER_TX.format(hash=tx_hash),
    }
    if expected is not None:
        result["matches_expected"] = bool(
            tx.get("successful")
            and (not expected.memo or tx.get("memo", "") == expected.memo)
            and any(
                p["to"] == expected.destination
                and p["asset"] == "XLM"
                and float(p["amount"]) >= float(expected.amount)
                for p in payments
            )
        )
    return result


def find_payment(expected: PaymentRequest, scan: int = 30) -> dict:
    """Scan recent incoming transactions of the destination for a match.

    This powers the public "has this invoice been paid?" page: no login,
    no wallet connect, anyone can check.
    """
    url = (
        f"{HORIZON_TESTNET}/accounts/{expected.destination}"
        f"/transactions?order=desc&limit={scan}"
    )
    try:
        data = _get_json(url)
    except Exception as exc:
        return {"paid": False, "error": str(exc)}
    for tx in data.get("_embedded", {}).get("records", []):
        if not tx.get("successful"):
            continue
        if expected.memo and tx.get("memo", "") != expected.memo:
            continue
        check = verify_tx_hash(tx["hash"], expected)
        if check.get("matches_expected"):
            return {"paid": True, "tx": check}
    return {"paid": False, "scanned": scan}
