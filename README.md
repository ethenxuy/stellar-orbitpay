# OrbitPay — Verifiable Payments on Stellar

### Public Proof of Payment for Stellar Invoices

**Request a payment. Share a link. Prove it on-chain.**

Unlike a payment link alone, OrbitPay lets anyone independently verify
whether an invoice was actually paid, using on-chain transaction data.

OrbitPay turns a simple invoice into a shareable Stellar payment request with a
SEP-0007 QR code and a public verification page. The same link shows whether
the payment has been made — anyone can check, no login, no wallet-connect, no
account for the receiver, and OrbitPay never handles private keys.

**▶ Live demo (no install): https://ethenxuy.github.io/stellar-orbitpay/**
Create a payment link in your browser, or open a demo invoice that was really
paid on Stellar testnet and watch the page verify it live against Horizon:
[1.5 XLM demo](https://ethenxuy.github.io/stellar-orbitpay/?to=GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX&amount=1.5&memo=orbitpay-demo-1&label=OrbitPay+live+demo+invoice)
· [1 USDC demo](https://ethenxuy.github.io/stellar-orbitpay/?to=GCMRJYGLSBWVQYVBQHQ2TTDKKN4ILTYB5ZTOAJTRA3NJNOYTSNB6XBOF&amount=1&memo=orbitpay-usdc-1&asset_code=USDC&asset_issuer=GBBD47IF6LWK7P7MDEVSCWR7DPUWV3NY3DTQEVFL4NAT4AQH3ZLLFLA5&label=OrbitPay+live+USDC+demo+invoice)

**🎬 Demo video (78s, voiceover + subtitles):** https://github.com/ethenxuy/stellar-orbitpay/releases/download/v1.0/orbitpay-demo-v2.mp4

| 1. Request | 2. Pay | 3. Verify |
|---|---|---|
| Create a link + SEP-0007 QR in seconds | Payer pays from their own Stellar wallet | Same link shows ✓ PAID from Horizon |
| ![Create a payment link](docs/create-link.png) | ![Pay page with QR code](docs/pay-qr.png) | ![Live verification: PAID on Horizon](docs/live-demo.png) |

Screenshots are the real app against Stellar testnet — the PAID state and tx
hashes come from live Horizon queries for the payments in "On-chain evidence"
below, not mocks.

## Use cases

Target scenarios (not existing customers — OrbitPay has no users yet; the
demo invoices below are our own testnet payments):

| Who | Scenario | What OrbitPay proves |
|---|---|---|
| Freelancer | Sends a client an invoice link for design/dev work | The client paid exactly that invoice — no screenshot needed, either side can re-check the link |
| Independent seller | Lists a digital good with a payment link + QR | A buyer who paid can be matched to the order by memo, publicly and after the fact |
| AI agent | Creates invoices and polls verification via the JSON API (`agent_demo.py`) | Machine-readable `PAID` / `UNPAID` / `UNKNOWN` status with the tx hash, no human in the loop |

No checkout backend, no account for the receiver, no wallet-connect — the
invoice lives in the URL and proof lives on-chain.

## Why Stellar

Two Stellar standards do the heavy lifting. SEP-0007 gives a wallet URI
(`web+stellar:pay?…`) that any Stellar wallet can open from a link or QR
code, so OrbitPay never touches the payer's keys. Horizon, Stellar's public
API, lets anyone verify a payment by destination + amount + asset + memo with
no account and no API key — the memo doubles as the invoice id, and an
optional mode puts only a hash of the invoice id on-chain, keeping the id itself off-chain. Native XLM
and issued assets (e.g. testnet USDC) are both supported; low fees and fast
finality make small invoices practical, and Friendbot-funded testnet accounts
make the whole flow reproducible at zero cost.

Verification is strict and honest about its limits: bounded Horizon cursor
pagination (50/page, up to 500 transactions), exact asset matching (code +
issuer), and four states — `PAID` / `CHECKING` / `UNPAID` (within the scanned
range, which is always stated) / `UNKNOWN` (query failed; never reported as
unpaid).

## How to run

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# 1) Web app (create link / pay page / verify page + JSON API)
.venv/bin/python app.py            # http://127.0.0.1:8765

# 2) Agent demo: create an invoice via the API and poll verification
.venv/bin/python agent_demo.py

# 3) End-to-end on-chain demo: Friendbot-fund two testnet accounts,
#    send a real testnet payment for an OrbitPay request, verify on Horizon
.venv/bin/python demo_testnet.py --amount 1.5 --memo orbitpay-demo-1

# 4) Unit tests (offline, 47 tests)
.venv/bin/python -m unittest discover -s tests -v
```

The static live demo in `docs/` is the same flow with no backend at all:
invoice in the URL, QR generated in-browser (vendored qrcode-generator, MIT),
status read live from Horizon.

### Agent API in 30 seconds

```bash
curl -X POST http://127.0.0.1:8765/api/create -H 'Content-Type: application/json' \
  -d '{"destination":"GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX","amount":"1.5","memo":"orbitpay-demo-1"}'
# -> {"sep7_uri":"web+stellar:pay?...","share_link":".../pay?to=...&amount=1.5&memo=orbitpay-demo-1", ...}

curl "http://127.0.0.1:8765/api/verify?to=GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX&amount=1.5&memo=orbitpay-demo-1"
# -> {"status":"PAID","paid":true,"tx_hash":"a4125466...","scan":{"max_transactions":500,...}, ...}
```

Full request/response reference, the four verification states, and polling
guidance: [docs/API.md](docs/API.md). Plain HTTP/JSON + SEP-0007 + Horizon —
not an x402 implementation, and it does not claim to be.

No environment variables or secrets are required. The demo keeps its testnet
secret keys in `~/.orbitpay-testnet-keys.json` (chmod 600, **outside** this
repo; override with `ORBITPAY_KEYS=/path`) and never prints them.

## How it works

| Piece | File |
|---|---|
| SEP-0007 URI + share-link building, input validation, asset-aware Horizon verification (bounded pagination, four states, memo-hash privacy mode) | `orbitpay.py` |
| Web server (Python standard library only): `/`, `/pay`, `/api/create`, `/api/verify`, `/api/qr.svg` | `app.py`, `static/index.html` |
| Static live demo (GitHub Pages, no backend) | `docs/index.html`, `docs/qrcode.js` |
| Agent invoice creation + verification polling | `agent_demo.py`, [docs/API.md](docs/API.md) |
| Real testnet payment + verification, end to end | `demo_testnet.py` |
| Offline unit tests (47) | `tests/test_orbitpay.py` |

## On-chain evidence (Stellar testnet)

- XLM payment tx (1.5 XLM, memo `orbitpay-demo-1`):
  `a412546615fea4479a0c408eaa3acf6ee09d7ce99074cb5dbe640b3927ce87e2`
  — https://stellar.expert/explorer/testnet/tx/a412546615fea4479a0c408eaa3acf6ee09d7ce99074cb5dbe640b3927ce87e2
  (payer `GDO562J5ZEBJQE5NITE4MWNIUCDMIEOHYYLKSISZIEFSJRU7MUGIKDWU` →
  receiver `GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX`;
  reproduce with `demo_testnet.py` above)
- USDC payment tx (1 USDC, memo `orbitpay-usdc-1`, testnet USDC issuer
  `GBBD47IF6LWK7P7MDEVSCWR7DPUWV3NY3DTQEVFL4NAT4AQH3ZLLFLA5` — the issuer
  listed in Circle's and Stellar's official testnet docs):
  `ed3b40c2713c15137139b08d32077f5acf118db2a35655aa1ab3875d8d1fe2e0`
  — https://stellar.expert/explorer/testnet/tx/ed3b40c2713c15137139b08d32077f5acf118db2a35655aa1ab3875d8d1fe2e0
  (receiver needs a USDC trustline before it can be paid in USDC)

![USDC demo invoice verified PAID on the live page](docs/usdc-verified.png)

## Honest status — unfinished / mocked

- **Payment submission from the web page is not built.** The pay page hands
  off to the payer's wallet via SEP-0007/QR (by design — OrbitPay never
  touches payer keys). The bundled demo script signs with its own throwaway
  testnet keys to prove the flow end to end.
- Assets: native XLM and classic issued assets (testnet USDC verified above).
  No path payments, no Soroban contract — SEP-0007 + Horizon do the work.
- No persistence: a payment request lives entirely in its URL. No accounts,
  no database, no expiry enforcement.
- Verification scans at most the receiver's 500 most recent transactions and
  always states the scanned range; older payments verify by tx hash.
- Testnet only; not audited; do not use for real funds as-is. Switching to
  mainnet is a Horizon URL change plus real funds — not done here.

## License

MIT. The vendored QR library in `docs/qrcode.js` is qrcode-generator by
Kazuhiko Arase, also MIT (see its file header).
