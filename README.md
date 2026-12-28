# OrbitPay — Stellar payment links anyone can verify

**What it does.** OrbitPay turns "please pay me 1.5 XLM for invoice-001" into a
shareable link + QR code. The payer opens the link, scans the QR with any
Stellar wallet (SEP-0007 `web+stellar:pay` URI), and pays. The same link is a
public proof-of-payment page: it queries Horizon and shows **✓ PAID** with the
transaction hash once a matching payment (destination + amount + memo) lands
on-chain. Anyone can check — no login, no wallet-connect, no account for the
receiver.

**Who it is for.** Freelancers, creators, Telegram/X sellers and AI agents who
need to request a Stellar payment and later prove it was paid, without running
a checkout backend or asking the payer for a screenshot.

**Network.** Stellar **testnet** (zero cost, Friendbot-funded). The code points
at `horizon-testnet.stellar.org`; switching to mainnet is a one-line Horizon
URL change plus real funds — not done here.

## How to run

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# 1) Web app (create link / pay page / verify page)
.venv/bin/python app.py            # http://127.0.0.1:8765

# 2) End-to-end on-chain demo: Friendbot-fund two testnet accounts,
#    send a real testnet payment for an OrbitPay request, verify it on Horizon
.venv/bin/python demo_testnet.py --amount 1.5 --memo orbitpay-demo-1

# 3) Unit tests (offline)
.venv/bin/python -m unittest discover -s tests -v
```

No environment variables or secrets are required. The demo keeps its testnet
secret keys in `~/.orbitpay-testnet-keys.json` (chmod 600, **outside** this
repo; override with `ORBITPAY_KEYS=/path`) and never prints them.

## How it works

| Piece | File |
|---|---|
| SEP-0007 URI + share-link building, input validation (address shape, 7-decimal amount, 28-byte memo), Horizon verification by tx hash and by destination+memo scan | `orbitpay.py` |
| Web server (Python standard library only): `/`, `/pay`, `/api/create`, `/api/verify`, `/api/qr.svg` (QR rendered server-side with segno, no CDN) | `app.py`, `static/index.html` |
| Real testnet payment + verification, end to end | `demo_testnet.py` |
| Offline unit tests | `tests/test_orbitpay.py` |

Verification logic: a request counts as paid when Horizon shows a successful
transaction whose memo matches the invoice id and which contains a native XLM
payment to the destination of at least the requested amount. The pay page
scans the destination's 30 most recent transactions; a specific hash can also
be verified directly.

## On-chain evidence (Stellar testnet)

- Demo payer: `GDO562J5ZEBJQE5NITE4MWNIUCDMIEOHYYLKSISZIEFSJRU7MUGIKDWU`
- Demo receiver: `GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX`
- Friendbot funding tx (payer): `ca44ecb758b4cea672c132dba8a578751b0288978d5ed030dd100bdbb511d948`
  — https://stellar.expert/explorer/testnet/tx/ca44ecb758b4cea672c132dba8a578751b0288978d5ed030dd100bdbb511d948
- Payment tx (1.5 XLM, memo `orbitpay-demo-1`):
  `a412546615fea4479a0c408eaa3acf6ee09d7ce99074cb5dbe640b3927ce87e2`
  — https://stellar.expert/explorer/testnet/tx/a412546615fea4479a0c408eaa3acf6ee09d7ce99074cb5dbe640b3927ce87e2
  (reproduce with `demo_testnet.py` above; it prints the hash and asserts
  Horizon verification before exiting 0)

## Honest status — unfinished / mocked

- **Payment submission from the web page is not built.** The pay page hands off
  to the payer's wallet via SEP-0007/QR (by design — OrbitPay never touches
  payer keys). The bundled demo script signs with its own throwaway testnet
  keys to prove the flow end to end.
- XLM only. No USDC/other assets, no path payments, no Soroban contract.
- No persistence: a payment request lives entirely in its URL. No accounts,
  no database, no expiry enforcement (expiry is a planned addition).
- The paid-check scans the destination's 30 most recent transactions; a very
  busy receiving account could push an old payment out of that window
  (verify-by-hash always works).
- Testnet only; not audited; do not use for real funds as-is.

## License

MIT
