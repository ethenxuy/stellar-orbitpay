# OrbitPay API — machine-readable reference

OrbitPay lets a program (including an AI agent) create a Stellar payment
request as JSON, hand the payer a SEP-0007 URI / share link, and then
poll a verification endpoint until the payment is seen on-chain.
Verification reads public Horizon data only: no login, no API key, no
wallet connection, and OrbitPay never holds keys or submits payments.

- **Network:** Stellar **testnet** (`stellar-testnet`,
  `https://horizon-testnet.stellar.org`). Amounts are XLM unless an
  issued asset is explicitly requested through the Python API (below).
- **Base URL (local):** `http://127.0.0.1:8765` (`python3 app.py`)
- This is a plain HTTP/JSON + SEP-0007 + Horizon design. It is **not**
  an x402 implementation and does not claim x402 compatibility.

## Verification states

Every verification result carries a `status` field with one of four
states. `CHECKING` is front-end-only; the API returns the other three.

| `status` | Meaning | What a caller should do |
|---|---|---|
| `CHECKING` | Front-end state while a verification request is in flight. Never returned by the API. | Wait for the response. |
| `PAID` | A matching on-chain payment was found (successful tx, memo matches, a single payment operation to the destination of at least the requested amount). | Treat the invoice as paid; record `tx_hash`. |
| `UNPAID` | The bounded scan **completed** and no matching payment was found **in the scanned range** (the result's `scan` block and `explanation` state that range). | Keep polling, or verify by tx hash if the payer provides one. A payment older than the scanned range is not ruled out. |
| `UNKNOWN` | Horizon errored, timed out, or the scan could not be completed, so paid-ness **could not be determined**. | Retry with backoff. **Never** present `UNKNOWN` to a payer as "unpaid". |

Backwards compatibility: results also carry the legacy `paid` boolean,
which is `true` **only** when `status == "PAID"`. Note `paid: false`
therefore covers both `UNPAID` and `UNKNOWN` — always branch on
`status`, not on `paid` alone.

### Scan bounds

Destination scans use Horizon cursor pagination, newest first:
**50 transactions per page, at most 10 pages (500 transactions),
within a 30-second overall budget** (10s per Horizon request;
transient connection drops are retried). Any Horizon error, timeout,
or unreadable candidate transaction mid-scan yields `UNKNOWN`, never
`UNPAID`.

## Create an invoice

`POST /api/create` — JSON body:

```json
{
  "destination": "GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX",
  "amount": "1.5",
  "memo": "orbitpay-demo-1",
  "label": "OrbitPay agent demo"
}
```

| Field | Required | Notes |
|---|---|---|
| `destination` | yes | Stellar public key (`G...`, 56 chars) |
| `amount` | yes | Decimal string, > 0, up to 7 decimal places |
| `memo` | no | Invoice id, ≤ 28 bytes (Stellar `MEMO_TEXT` limit) |
| `label` | no | Human label shown to the payer (SEP-0007 `msg`) |

Response `200` (real response for the demo invoice above):

```json
{
  "destination": "GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX",
  "amount": "1.5",
  "memo": "orbitpay-demo-1",
  "label": "OrbitPay agent demo",
  "memo_hash": false,
  "asset_code": "XLM",
  "asset_issuer": "",
  "onchain_memo": "orbitpay-demo-1",
  "sep7_uri": "web+stellar:pay?destination=GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX&amount=1.5&memo=orbitpay-demo-1&memo_type=MEMO_TEXT&msg=OrbitPay+agent+demo",
  "share_link": "http://127.0.0.1:8765/pay?to=GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX&amount=1.5&memo=orbitpay-demo-1&label=OrbitPay+agent+demo"
}
```

Hand `sep7_uri` (wallet URI / QR payload) or `share_link` (web pay
page) to the payer. Nothing is stored server-side: the request lives
entirely in these strings, so keep `destination` + `amount` + `memo`
to verify later.

Invalid input returns `400`:

```json
{"errors": ["destination must be a Stellar public key (G..., 56 chars)"]}
```

## Verify by destination + amount + memo (scan)

`GET /api/verify?to=<destination>&amount=<amount>&memo=<invoice-id>`

```bash
curl "http://127.0.0.1:8765/api/verify?to=GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX&amount=1.5&memo=orbitpay-demo-1"
```

`PAID` response (real, trimmed — the full response also embeds the
verified transaction under `tx`):

```json
{
  "paid": true,
  "status": "PAID",
  "network": "stellar-testnet",
  "destination": "GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX",
  "expected_amount": "1.5",
  "amount": "1.5000000",
  "memo": "orbitpay-demo-1",
  "onchain_memo": "orbitpay-demo-1",
  "memo_matched": true,
  "tx_hash": "a412546615fea4479a0c408eaa3acf6ee09d7ce99074cb5dbe640b3927ce87e2",
  "explorer_url": "https://stellar.expert/explorer/testnet/tx/a412546615fea4479a0c408eaa3acf6ee09d7ce99074cb5dbe640b3927ce87e2",
  "scanned": 1,
  "scan": {"order": "desc", "scanned": 1, "pages": 1, "page_size": 50,
           "max_pages": 10, "max_transactions": 500,
           "exhausted": false, "truncated": false},
  "explanation": "Matching payment found within the 1 most recent transaction(s) scanned."
}
```

`UNPAID` response — note the scanned-range explanation. Two shapes:
`scan.exhausted: true` means the account's whole history was scanned;
`scan.truncated: true` means the 500-transaction bound was hit and
older payments were not seen:

```json
{
  "paid": false,
  "status": "UNPAID",
  "network": "stellar-testnet",
  "destination": "GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX",
  "expected_amount": "1.5",
  "onchain_memo": "invoice-not-paid-yet",
  "scanned": 500,
  "scan": {"order": "desc", "scanned": 500, "pages": 10, "page_size": 50,
           "max_pages": 10, "max_transactions": 500,
           "exhausted": false, "truncated": true},
  "explanation": "Scanned the 500 most recent transaction(s) of the destination account (newest first, bounded scan: up to 500 transactions / 10 pages); no matching payment was found in that range. A payment older than that range would not be seen here -- verify by tx hash if the payer provides one."
}
```

`UNKNOWN` response (Horizon failure / timeout — retry, do not treat
as unpaid):

```json
{
  "paid": false,
  "status": "UNKNOWN",
  "network": "stellar-testnet",
  "destination": "GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX",
  "expected_amount": "1.5",
  "onchain_memo": "orbitpay-demo-1",
  "scanned": 0,
  "scan": {"order": "desc", "scanned": 0, "pages": 0, "page_size": 50,
           "max_pages": 10, "max_transactions": 500,
           "exhausted": false, "truncated": false},
  "error": "Remote end closed connection without response",
  "explanation": "Horizon request failed after checking 0 transaction(s); paid-ness could not be determined. Retry; do not treat this invoice as unpaid."
}
```

## Verify by transaction hash

`GET /api/verify?hash=<64-hex>[&to=<destination>&amount=<amount>&memo=<invoice-id>]`

With `to`+`amount`(+`memo`) the result judges that one transaction
against the invoice (`matches_expected`, `status` `PAID`/`UNPAID`;
`UNPAID` here means *this* transaction does not satisfy the invoice —
another transaction still might). Without an expectation, the
transaction is described and `status` is `UNKNOWN` (not judged).
A Horizon failure is `found: false`, `status: "UNKNOWN"`.

```json
{
  "found": true,
  "network": "stellar-testnet",
  "tx_hash": "a412546615fea4479a0c408eaa3acf6ee09d7ce99074cb5dbe640b3927ce87e2",
  "successful": true,
  "ledger": 6331476,
  "created_at": "2026-12-19T11:50:35Z",
  "memo": "orbitpay-demo-1",
  "memo_type": "text",
  "source_account": "GDO562J5ZEBJQE5NITE4MWNIUCDMIEOHYYLKSISZIEFSJRU7MUGIKDWU",
  "payments": [
    {"from": "GDO562J5ZEBJQE5NITE4MWNIUCDMIEOHYYLKSISZIEFSJRU7MUGIKDWU",
     "to": "GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX",
     "amount": "1.5000000", "asset": "XLM", "asset_type": "native"}
  ],
  "operations_scanned": 1,
  "explorer_url": "https://stellar.expert/explorer/testnet/tx/a412546615fea4479a0c408eaa3acf6ee09d7ce99074cb5dbe640b3927ce87e2",
  "memo_matched": true,
  "amount": "1.5000000",
  "matches_expected": true,
  "status": "PAID"
}
```

### Matching rules (strict)

A transaction satisfies an invoice only if **all** hold:

- the transaction succeeded on-chain;
- its memo is a `MEMO_TEXT` memo equal to the expected on-chain memo
  (a `MEMO_HASH`/`MEMO_ID` transaction never satisfies a text invoice);
- **one single** payment operation pays the exact destination at
  least the requested amount (Decimal comparison) in the exact asset
  — native XLM by default, so an issued asset merely coded `XLM`
  does not count. Amounts are **never summed** across operations:
  two 0.75 XLM operations do not satisfy a 1.5 XLM invoice, and a
  multi-operation transaction counts only if one operation truly
  matches on its own;
- duplicate memos are fine: the scan keeps going past a same-memo
  transaction that is short/wrong-address until a true match (or the
  scan bound) is reached.

## Health

`GET /api/health` → `{"ok": true, "network": "stellar-testnet"}`

## Python API (`orbitpay.py`)

The same logic is importable; `agent_demo.py` is a working example.

```python
from orbitpay import PaymentRequest, find_payment, verify_tx_hash

req = PaymentRequest(
    destination="GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX",
    amount="1.5",
    memo="orbitpay-demo-1",      # invoice id
    label="OrbitPay agent demo",
)
assert req.validate() == []
invoice = req.to_dict()          # + onchain_memo, sep7_uri
result = find_payment(req)       # bounded scan, status PAID/UNPAID/UNKNOWN
# find_payment(req, page_size=50, max_pages=10, timeout_budget=30.0)
# find_payment(req, scan=30)     # legacy cap on transactions scanned
check = verify_tx_hash("a4125466...", req)   # matches_expected + status
```

Issued assets (Python API): `PaymentRequest(..., asset_code="USDC",
asset_issuer="G...")` names a classic issued asset; verification then
matches code **and** issuer exactly, and the SEP-0007 URI carries
`asset_code`/`asset_issuer`. The receiver needs a trustline for that
asset before it can be received. The HTTP endpoints above currently
create/verify native-XLM requests only.

## Memo-hash mode (invoice-id privacy)

By default the invoice id itself is the on-chain memo (plaintext,
backwards compatible with existing links and the demo invoice).
With `memo_hash=True` (Python API / `agent_demo.py --memo-hash`), the
on-chain memo is instead a short deterministic hash of the invoice id:

```
onchain_memo = "op1:" + sha256(invoice_id.encode()).hexdigest()[:16]
# e.g. invoice "orbitpay-demo-1" -> "op1:17dc171bc053f767"  (20 bytes)
```

- The SEP-0007 URI carries only the hash; verification recomputes the
  hash from the invoice id and matches that. A plaintext-memo payment
  does **not** satisfy a memo-hash invoice, and vice versa.
- Invoice ids longer than 28 bytes become usable (the hash is always
  20 bytes); plaintext mode still enforces the 28-byte limit.
- Privacy scope, honestly: this hides the invoice id **on-chain**
  only. The invoice JSON and share link still contain the id (the
  verifier needs it), so do not publish those if the id is sensitive,
  and do not put the id in `label` (it becomes the SEP-0007 `msg`).
  Anyone who knows/guesses the id can recompute the hash.
- The HTTP `/api/create` and `/api/verify` endpoints do not accept a
  `memo_hash` flag yet; use the Python API or
  `python3 agent_demo.py --memo-hash` (direct mode) for hash invoices.

## Agent demo

```bash
python3 app.py            # terminal 1: local HTTP app (optional)
python3 agent_demo.py     # terminal 2: create invoice JSON, poll verify
```

`agent_demo.py` (standard library only) creates the invoice via
`POST /api/create` and polls `GET /api/verify`, printing one JSON
document (`mode`, `invoice`, `verification`, `attempts`, `status`,
`paid`). If the local app is unreachable — or with `--direct`, or
`--memo-hash` — it calls `orbitpay.py` directly and says so in
`mode`/`notes`. Defaults are the existing demo invoice above, which
is already paid on testnet, so the default run verifies `PAID`
without sending any transaction. Exit code is `0` iff `PAID`.

Polling guidance for agents:

```text
loop:
  result = GET /api/verify?to=...&amount=...&memo=...
  if result.status == "PAID":    done; record result.tx_hash
  if result.status == "UNPAID":  wait, then poll again (mind scan.truncated:
                                 very old payments need verify-by-hash)
  if result.status == "UNKNOWN": back off and retry; never report unpaid
```
