"""OrbitPay core logic: SEP-0007 payment links + Horizon verification.

Pure functions where possible so judges can unit-test without network.
Network calls go to Stellar testnet Horizon only.

Verification states (``status`` field):

- ``PAID``    -- a matching on-chain payment was found.
- ``UNPAID``  -- the bounded scan completed and no matching payment was
  found in the scanned range (see the ``scan`` explanation in the result;
  older payments outside that range are not ruled out).
- ``UNKNOWN`` -- Horizon errored / timed out / the scan could not be
  completed, so paid-ness cannot be determined. ``UNKNOWN`` is never
  reported as ``UNPAID``: callers should retry instead of telling the
  payer the invoice is unpaid.
- ``CHECKING`` is a front-end-only state (shown while a verification
  request is in flight); the API itself returns one of the three above.

The legacy ``paid`` boolean is kept for backwards compatibility and is
``True`` only when ``status == "PAID"``.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, asdict
from decimal import Decimal, InvalidOperation

HORIZON_TESTNET = "https://horizon-testnet.stellar.org"
FRIENDBOT = "https://friendbot.stellar.org"
EXPLORER_TX = "https://stellar.expert/explorer/testnet/tx/{hash}"
NETWORK = "stellar-testnet"

# Circle-issued USDC on Stellar testnet (classic asset). Cross-checked
# against Circle's and Stellar's developer docs; a USDC payment only
# counts when BOTH code and issuer match -- anyone can issue a token
# coded "USDC". https://developers.circle.com/stablecoins/quickstarts/transfer-usdc-stellar
# https://developers.stellar.org/docs/build/agentic-payments/x402
TESTNET_USDC_ISSUER = "GBBD47IF6LWK7P7MDEVSCWR7DPUWV3NY3DTQEVFL4NAT4AQH3ZLLFLA5"

# Bounded-scan defaults for find_payment: 50 transactions per Horizon
# page, at most 10 pages (500 transactions), within a wall-clock budget.
DEFAULT_PAGE_SIZE = 50
DEFAULT_MAX_PAGES = 10
DEFAULT_TIMEOUT_BUDGET = 30.0  # seconds, whole scan
_PER_REQUEST_TIMEOUT = 10.0    # seconds, single Horizon request

# Stellar public keys are 56-char base32 starting with G.
_ADDRESS_RE = re.compile(r"^G[A-Z2-7]{55}$")
_AMOUNT_RE = re.compile(r"^\d+(\.\d{1,7})?$")
# Stellar asset codes are 1-12 alphanumeric characters, case-sensitive.
_ASSET_CODE_RE = re.compile(r"^[A-Za-z0-9]{1,12}$")


def valid_address(addr: str) -> bool:
    return bool(_ADDRESS_RE.match(addr or ""))


def valid_amount(amount: str) -> bool:
    return bool(_AMOUNT_RE.match(amount or "")) and float(amount) > 0


def valid_memo(memo: str) -> bool:
    # MEMO_TEXT is limited to 28 bytes on Stellar.
    return len((memo or "").encode("utf-8")) <= 28


def memo_hash_for(memo: str) -> str:
    """Short on-chain memo for an invoice id: ``op1:<16 hex>`` (20 bytes).

    Lets the invoice id stay off-chain (privacy) and lets invoice ids
    longer than Stellar's 28-byte MEMO_TEXT limit be used. Deterministic:
    anyone who knows the invoice id can recompute and verify it.
    """
    digest = hashlib.sha256((memo or "").encode("utf-8")).hexdigest()
    return "op1:" + digest[:16]


@dataclass
class PaymentRequest:
    destination: str
    amount: str            # decimal string, up to 7 dp, in asset_code units
    memo: str = ""         # invoice id; <=28 bytes unless memo_hash is set
    label: str = ""        # human label shown on the pay page
    # When True, the on-chain memo is memo_hash_for(memo) instead of the
    # invoice id itself. Default False = plaintext memo (backwards
    # compatible with existing links and the demo invoice).
    memo_hash: bool = False
    # Asset to be paid in. Default "XLM" with no issuer = native XLM
    # (backwards compatible: SEP-0007 omits the asset params). Any other
    # code -- or "XLM" WITH an issuer, an issued look-alike -- is a
    # classic issued asset and asset_issuer is required; verification
    # then matches code AND issuer exactly. Note the receiver needs a
    # trustline for an issued asset before it can be received.
    asset_code: str = "XLM"
    asset_issuer: str = ""

    @property
    def is_native(self) -> bool:
        """True only for native XLM (code XLM and no issuer)."""
        return self.asset_code == "XLM" and not self.asset_issuer

    @property
    def onchain_memo(self) -> str:
        """The memo value that must appear on-chain for this request."""
        if not self.memo:
            return ""
        return memo_hash_for(self.memo) if self.memo_hash else self.memo

    def validate(self) -> list[str]:
        errors = []
        if not valid_address(self.destination):
            errors.append("destination must be a Stellar public key (G..., 56 chars)")
        if not valid_amount(self.amount):
            errors.append("amount must be a positive amount with up to 7 decimals")
        if not _ASSET_CODE_RE.match(self.asset_code or ""):
            errors.append("asset_code must be 1-12 alphanumeric characters")
        elif not self.is_native and not valid_address(self.asset_issuer):
            errors.append(
                "asset_issuer must be a Stellar public key (G..., 56 chars) "
                "for a non-native asset"
            )
        if self.memo_hash:
            if not self.memo:
                errors.append("memo (invoice id) is required when memo_hash is set")
            elif len(self.memo.encode("utf-8")) > 512:
                errors.append("memo (invoice id) must be at most 512 bytes in memo_hash mode")
            # onchain_memo is 20 bytes by construction, within MEMO_TEXT.
        elif not valid_memo(self.memo):
            errors.append("memo must be at most 28 bytes (Stellar MEMO_TEXT limit)")
        return errors

    def sep7_uri(self) -> str:
        """SEP-0007 `web+stellar:pay` URI any Stellar wallet can open."""
        params = {"destination": self.destination, "amount": self.amount}
        if not self.is_native:
            # SEP-0007: asset_code/asset_issuer name the issued asset;
            # omitted entirely for native XLM.
            params["asset_code"] = self.asset_code
            params["asset_issuer"] = self.asset_issuer
        if self.onchain_memo:
            params["memo"] = self.onchain_memo
            params["memo_type"] = "MEMO_TEXT"
        if self.label:
            params["msg"] = self.label[:300]
        return "web+stellar:pay?" + urllib.parse.urlencode(params)

    def share_link(self, base_url: str) -> str:
        params = {"to": self.destination, "amount": self.amount}
        if not self.is_native:
            params["asset_code"] = self.asset_code
            params["asset_issuer"] = self.asset_issuer
        if self.memo:
            params["memo"] = self.memo
        if self.memo_hash:
            params["memo_hash"] = "1"
        if self.label:
            params["label"] = self.label
        return base_url.rstrip("/") + "/pay?" + urllib.parse.urlencode(params)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["onchain_memo"] = self.onchain_memo
        d["sep7_uri"] = self.sep7_uri()
        return d


def _get_json(url: str, timeout: float = 20) -> dict:
    """GET JSON from Horizon, retrying transient connection drops.

    HTTP errors (404 etc.) and timeouts are not retried here; callers
    turn them into status UNKNOWN and the agent/front-end polls again.
    A real User-Agent matters: some Horizon front-ends drop the default
    Python-urllib agent.
    """
    last_exc: Exception | None = None
    for attempt in range(3):
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "OrbitPay/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError:
            raise
        except (ConnectionError, http.client.HTTPException) as exc:
            last_exc = exc
        except urllib.error.URLError as exc:
            if not isinstance(exc.reason, (ConnectionError, http.client.HTTPException)):
                raise
            last_exc = exc
        if attempt < 2:
            time.sleep(0.4 * (attempt + 1))
    raise last_exc  # type: ignore[misc]


def _decimal_or_none(value) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _memo_matches(tx: dict, expected: PaymentRequest) -> bool | None:
    """True/False if the request carries a memo, else None (not applicable)."""
    want = expected.onchain_memo
    if not want:
        return None
    # A MEMO_HASH / MEMO_ID transaction must not satisfy a MEMO_TEXT
    # invoice id even if the rendered memo string happens to collide.
    if tx.get("memo_type") not in (None, "text"):
        return False
    return tx.get("memo", "") == want


def _matched_payment(payments: list[dict], expected: PaymentRequest) -> dict | None:
    """First single payment operation that truly satisfies the request.

    Deliberately strict, per operation (amounts are never summed across
    operations): exact asset (native XLM only for a native request -- an
    issued asset coded "XLM" does not count; code AND issuer must match
    for an issued-asset request, so a same-code token from another
    issuer does not count), exact destination, amount >= requested
    (Decimal compare).
    """
    want = _decimal_or_none(expected.amount)
    if want is None:
        return None
    for p in payments:
        if p.get("to") != expected.destination:
            continue
        if expected.is_native:
            if p.get("asset_type") != "native":
                continue
        elif not (
            p.get("asset_type") not in (None, "native")
            and p.get("asset_code") == expected.asset_code
            and p.get("asset_issuer") == expected.asset_issuer
        ):
            continue
        got = _decimal_or_none(p.get("amount"))
        if got is not None and got >= want:
            return p
    return None


def verify_tx_hash(
    tx_hash: str,
    expected: PaymentRequest | None = None,
    timeout: float = 20,
) -> dict:
    """Verify one transaction on testnet Horizon.

    Returns a plain dict: found, successful, memo, payments[],
    matches_expected (when ``expected`` is given), plus ``status``:
    ``PAID`` if this transaction satisfies ``expected``, ``UNPAID`` if it
    was found but does not satisfy it (another transaction still might),
    ``UNKNOWN`` if Horizon could not be read or no expectation was given
    to judge against. A Horizon failure is never reported as a
    definitive non-match beyond ``matches_expected=False`` + ``UNKNOWN``.
    """
    tx_hash = (tx_hash or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", tx_hash):
        result = {
            "found": False,
            "status": "UNKNOWN",
            "network": NETWORK,
            "error": "tx hash must be 64 hex characters",
        }
        if expected is not None:
            result["matches_expected"] = False
        return result
    try:
        tx = _get_json(f"{HORIZON_TESTNET}/transactions/{tx_hash}", timeout=timeout)
    except Exception as exc:  # Horizon 404, timeout, network error, ...
        result = {
            "found": False,
            "status": "UNKNOWN",
            "network": NETWORK,
            "tx_hash": tx_hash,
            "explorer_url": EXPLORER_TX.format(hash=tx_hash),
            "error": str(exc),
        }
        if expected is not None:
            result["matches_expected"] = False
        return result

    # Fetch payment operations with bounded cursor pagination so a
    # many-operation transaction is judged on all of its operations,
    # not just the first page.
    payments: list[dict] = []
    operations_scanned = 0
    operations_truncated = False
    ops_error = None
    cursor = None
    for _page in range(DEFAULT_MAX_PAGES):
        url = f"{HORIZON_TESTNET}/transactions/{tx_hash}/operations?limit={DEFAULT_PAGE_SIZE}"
        if cursor:
            url += "&cursor=" + urllib.parse.quote(str(cursor))
        try:
            ops = _get_json(url, timeout=timeout)
        except Exception as exc:
            ops_error = str(exc)
            break
        records = ops.get("_embedded", {}).get("records", [])
        operations_scanned += len(records)
        payments.extend(
            {
                "from": op.get("from"),
                "to": op.get("to"),
                "amount": op.get("amount"),
                "asset": "XLM" if op.get("asset_type") == "native" else op.get("asset_code"),
                "asset_type": op.get("asset_type"),
                "asset_code": op.get("asset_code"),
                "asset_issuer": op.get("asset_issuer"),
            }
            for op in records
            if op.get("type") in ("payment", "path_payment_strict_receive", "path_payment_strict_send")
        )
        next_href = ((ops.get("_links") or {}).get("next") or {}).get("href")
        if len(records) < DEFAULT_PAGE_SIZE or not next_href:
            break
        cursor = records[-1].get("paging_token") if records else None
        if not cursor:
            operations_truncated = True
            break
    else:
        operations_truncated = True

    result = {
        "found": True,
        "network": NETWORK,
        "tx_hash": tx_hash,
        "successful": tx.get("successful"),
        "ledger": tx.get("ledger"),
        "created_at": tx.get("created_at"),
        "memo": tx.get("memo", ""),
        "memo_type": tx.get("memo_type"),
        "source_account": tx.get("source_account"),
        "payments": payments,
        "operations_scanned": operations_scanned,
        "explorer_url": EXPLORER_TX.format(hash=tx_hash),
    }
    if operations_truncated:
        result["operations_truncated"] = True
    if ops_error is not None:
        result["error"] = ops_error

    if expected is None:
        # No expectation to judge against, so paid-ness for any specific
        # invoice is UNKNOWN (never UNPAID). See docs/API.md.
        result["status"] = "UNKNOWN"
        result["memo_matched"] = None
        result["amount"] = None
        return result

    memo_matched = _memo_matches(tx, expected)
    matched = _matched_payment(payments, expected)
    matches = bool(tx.get("successful") is True and memo_matched is not False and matched)
    result["expected_asset_code"] = expected.asset_code
    result["expected_asset_issuer"] = expected.asset_issuer or None
    result["memo_matched"] = memo_matched
    result["amount"] = matched["amount"] if matched else None
    result["matched_payment"] = matched
    result["matches_expected"] = matches
    if matches:
        result["status"] = "PAID"
    elif ops_error is not None or operations_truncated:
        # We could not see every operation, so a non-match is not proven.
        result["status"] = "UNKNOWN"
    else:
        result["status"] = "UNPAID"
    return result


def _next_cursor(data: dict, records: list[dict]) -> str | None:
    if records and records[-1].get("paging_token"):
        return str(records[-1]["paging_token"])
    href = (data.get("_links", {}).get("next", {}) or {}).get("href", "")
    if href:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        if qs.get("cursor"):
            return qs["cursor"][0]
    return None


def find_payment(
    expected: PaymentRequest,
    scan: int | None = None,
    *,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_pages: int = DEFAULT_MAX_PAGES,
    timeout_budget: float = DEFAULT_TIMEOUT_BUDGET,
) -> dict:
    """Scan recent incoming transactions of the destination for a match.

    This powers the public "has this invoice been paid?" page: no login,
    no wallet connect, anyone can check.

    The scan is bounded: Horizon cursor pagination at ``page_size``
    transactions per page, at most ``max_pages`` pages, within
    ``timeout_budget`` seconds overall. ``scan`` (legacy parameter) caps
    the total number of transactions scanned, still within those bounds.

    Returns ``status`` PAID / UNPAID / UNKNOWN (see module docstring),
    the legacy ``paid`` boolean, and a ``scan`` block describing exactly
    what range was covered. UNPAID always carries that range explanation;
    any Horizon error or timeout yields UNKNOWN, never UNPAID.
    """
    page_size = max(1, min(int(page_size), 200))
    max_pages = max(1, int(max_pages))
    max_transactions = page_size * max_pages
    if scan is not None:
        max_transactions = max(0, min(int(scan), max_transactions))
    deadline = time.monotonic() + float(timeout_budget)

    scanned = 0
    pages = 0
    exhausted = False  # reached the end of the account's history

    def scan_block() -> dict:
        return {
            "order": "desc",
            "scanned": scanned,
            "pages": pages,
            "page_size": page_size,
            "max_pages": max_pages,
            "max_transactions": max_transactions,
            "exhausted": exhausted,
            "truncated": not exhausted and scanned >= max_transactions,
        }

    def unknown(error: str, explanation: str) -> dict:
        return {
            "paid": False,
            "status": "UNKNOWN",
            "network": NETWORK,
            "destination": expected.destination,
            "expected_amount": expected.amount,
            "expected_asset_code": expected.asset_code,
            "expected_asset_issuer": expected.asset_issuer or None,
            "onchain_memo": expected.onchain_memo,
            "scanned": scanned,
            "scan": scan_block(),
            "error": error,
            "explanation": explanation,
        }

    if max_transactions <= 0 or timeout_budget <= 0:
        return unknown(
            "scan bound or timeout budget is zero",
            "No transactions could be scanned within the given bounds; "
            "paid-ness could not be determined. Retry with a positive "
            "scan bound / timeout budget.",
        )

    cursor = None
    while pages < max_pages and scanned < max_transactions:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return unknown(
                "timeout budget exceeded",
                f"Scan timed out after checking {scanned} transaction(s); "
                "paid-ness could not be determined. Retry; do not treat "
                "this invoice as unpaid.",
            )
        limit = min(page_size, max_transactions - scanned)
        url = (
            f"{HORIZON_TESTNET}/accounts/{expected.destination}"
            f"/transactions?order=desc&limit={limit}"
        )
        if cursor:
            url += "&cursor=" + urllib.parse.quote(str(cursor))
        try:
            data = _get_json(url, timeout=min(_PER_REQUEST_TIMEOUT, remaining))
        except Exception as exc:
            return unknown(
                str(exc),
                f"Horizon request failed after checking {scanned} "
                "transaction(s); paid-ness could not be determined. "
                "Retry; do not treat this invoice as unpaid.",
            )
        records = data.get("_embedded", {}).get("records", [])
        pages += 1
        if not records:
            exhausted = True
            break

        for tx in records:
            scanned += 1
            if tx.get("successful") is not True:
                continue
            if _memo_matches(tx, expected) is False:
                continue
            # Candidate (memo matches, or no memo required): judge its
            # payment operations. Duplicate memos are handled naturally:
            # a non-matching candidate does not stop the scan.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return unknown(
                    "timeout budget exceeded",
                    f"Scan timed out while checking candidate transaction "
                    f"{tx.get('hash')}; paid-ness could not be determined. "
                    "Retry; do not treat this invoice as unpaid.",
                )
            check = verify_tx_hash(
                tx["hash"], expected, timeout=min(_PER_REQUEST_TIMEOUT, remaining)
            )
            if check.get("matches_expected"):
                return {
                    "paid": True,
                    "status": "PAID",
                    "network": NETWORK,
                    "destination": expected.destination,
                    "expected_amount": expected.amount,
                    "expected_asset_code": expected.asset_code,
                    "expected_asset_issuer": expected.asset_issuer or None,
                    "amount": check.get("amount"),
                    "memo": check.get("memo", ""),
                    "onchain_memo": expected.onchain_memo,
                    "memo_matched": check.get("memo_matched"),
                    "tx_hash": check.get("tx_hash"),
                    "explorer_url": check.get("explorer_url"),
                    "scanned": scanned,
                    "scan": scan_block(),
                    "explanation": (
                        f"Matching payment found within the {scanned} most "
                        "recent transaction(s) scanned."
                    ),
                    "tx": check,
                }
            if check.get("status") == "UNKNOWN":
                # This candidate might be the payment; we just could not
                # read it. That is UNKNOWN, never UNPAID.
                return unknown(
                    check.get("error", "candidate transaction could not be verified"),
                    f"Candidate transaction {tx.get('hash')} (matching memo) "
                    "could not be fully verified; paid-ness could not be "
                    "determined. Retry; do not treat this invoice as unpaid.",
                )

        if len(records) < limit:
            exhausted = True
            break
        cursor = _next_cursor(data, records)
        if not cursor and scanned < max_transactions and pages < max_pages:
            return unknown(
                "Horizon page carried no cursor",
                f"Scan stopped after {scanned} transaction(s) because "
                "Horizon returned no pagination cursor; older payments "
                "could not be ruled out. Retry or verify by tx hash.",
            )

    if exhausted:
        explanation = (
            f"Scanned all {scanned} transaction(s) in the destination "
            "account's history (newest first); no successful payment "
            "matching destination + asset + amount + memo was found."
        )
    else:
        explanation = (
            f"Scanned the {scanned} most recent transaction(s) of the "
            f"destination account (newest first, bounded scan: up to "
            f"{max_transactions} transactions / {max_pages} pages); no "
            "matching payment was found in that range. A payment older "
            "than that range would not be seen here -- verify by tx hash "
            "if the payer provides one."
        )
    return {
        "paid": False,
        "status": "UNPAID",
        "network": NETWORK,
        "destination": expected.destination,
        "expected_amount": expected.amount,
        "expected_asset_code": expected.asset_code,
        "expected_asset_issuer": expected.asset_issuer or None,
        "onchain_memo": expected.onchain_memo,
        "scanned": scanned,
        "scan": scan_block(),
        "explanation": explanation,
    }
