#!/usr/bin/env python3
"""Agent demo: create an OrbitPay invoice as JSON, then poll for payment.

This is the machine-facing counterpart of the web page. An AI agent (or
any program) can:

  1. create a payment request (destination + amount + memo invoice id),
  2. hand the SEP-0007 URI / share link to a payer, and
  3. poll verification until ``status`` is ``PAID`` -- treating
     ``UNPAID`` as "not seen in the scanned range yet" and ``UNKNOWN``
     as "Horizon could not be read, retry" (never as unpaid).

No keys are held and no transaction is sent by this script; it only
creates the request description and reads Horizon.

Usage:
    python3 agent_demo.py                 # defaults: existing demo invoice
    python3 agent_demo.py --direct        # skip HTTP, use orbitpay.py
    python3 agent_demo.py --destination G... --amount 2.5 --memo inv-42
    python3 agent_demo.py --memo-hash     # on-chain memo = invoice hash

By default it talks to a locally running app (``python3 app.py``) at
http://127.0.0.1:8765 (override with --base-url or ORBITPAY_BASE_URL):
POST /api/create, then GET /api/verify polling. If the app is not
reachable it falls back to calling orbitpay.py functions directly, and
says so in the output (``mode`` field). ``--memo-hash`` always uses the
direct path, because the HTTP endpoints do not accept the flag yet.

Output is a single JSON document on stdout. Exit code 0 iff PAID.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from orbitpay import PaymentRequest, find_payment

# Existing on-chain demo invoice (see README "On-chain evidence"):
# 1.5 XLM to this receiver with memo "orbitpay-demo-1" is already paid
# on Stellar testnet, so the default run verifies PAID without sending
# any new transaction.
DEMO_DESTINATION = "GADGYZQJAL4Z5VKCE6EVKGIRU6JMZUMYSMZQP4WNLE7GSYE5KEDFDFXX"
DEMO_AMOUNT = "1.5"
DEMO_MEMO = "orbitpay-demo-1"


def http_json(method: str, url: str, body: dict | None = None,
              timeout: float = 35) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def app_reachable(base_url: str) -> bool:
    try:
        return http_json("GET", base_url + "/api/health", timeout=3).get("ok") is True
    except Exception:
        return False


def create_invoice_http(base_url: str, req: PaymentRequest) -> dict:
    return http_json("POST", base_url + "/api/create", {
        "destination": req.destination,
        "amount": req.amount,
        "memo": req.memo,
        "label": req.label,
    })


def verify_http(base_url: str, req: PaymentRequest) -> dict:
    qs = urllib.parse.urlencode(
        {"to": req.destination, "amount": req.amount, "memo": req.memo})
    return http_json("GET", f"{base_url}/api/verify?{qs}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Create an OrbitPay invoice (JSON) and poll verification.")
    parser.add_argument("--destination", default=DEMO_DESTINATION)
    parser.add_argument("--amount", default=DEMO_AMOUNT, help="XLM amount")
    parser.add_argument("--memo", default=DEMO_MEMO, help="invoice id")
    parser.add_argument("--label", default="OrbitPay agent demo")
    parser.add_argument("--memo-hash", action="store_true",
                        help="on-chain memo is a short hash of the invoice id")
    parser.add_argument("--base-url",
                        default=os.environ.get("ORBITPAY_BASE_URL",
                                               "http://127.0.0.1:8765"))
    parser.add_argument("--direct", action="store_true",
                        help="use orbitpay.py functions instead of the HTTP app")
    parser.add_argument("--polls", type=int, default=3,
                        help="max verification attempts (default 3)")
    parser.add_argument("--interval", type=float, default=2.0,
                        help="seconds between polls (default 2)")
    args = parser.parse_args(argv)

    req = PaymentRequest(
        destination=args.destination.strip(),
        amount=str(args.amount).strip(),
        memo=args.memo.strip(),
        label=args.label.strip(),
        memo_hash=args.memo_hash,
    )
    errors = req.validate()
    if errors:
        print(json.dumps({"status": "UNKNOWN", "errors": errors}, indent=2))
        return 2

    base_url = args.base_url.rstrip("/")
    use_http = not args.direct and not args.memo_hash and app_reachable(base_url)
    mode = "http" if use_http else "direct"
    notes = []
    if args.memo_hash and not args.direct:
        notes.append("memo_hash is not accepted by the HTTP endpoints yet; "
                     "used orbitpay.py directly")
    elif not args.direct and not use_http:
        notes.append(f"local app not reachable at {base_url}; "
                     "used orbitpay.py directly")

    # 1) Agent creates the invoice.
    if use_http:
        invoice = create_invoice_http(base_url, req)
    else:
        invoice = req.to_dict()
        invoice["share_link"] = req.share_link(base_url)

    # 2) Agent polls verification. PAID stops; UNPAID/UNKNOWN retry
    #    within the poll budget (UNKNOWN = could not read Horizon).
    attempts = []
    verification: dict = {"status": "UNKNOWN", "paid": False}
    for attempt in range(1, max(1, args.polls) + 1):
        try:
            verification = (verify_http(base_url, req) if use_http
                            else find_payment(req))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            verification = {"status": "UNKNOWN", "paid": False, "error": str(exc)}
        attempts.append({"attempt": attempt, "status": verification.get("status")})
        if verification.get("status") == "PAID":
            break
        if attempt < args.polls:
            time.sleep(args.interval)

    out = {
        "mode": mode,
        "network": "stellar-testnet",
        "invoice": invoice,
        "verification": verification,
        "attempts": attempts,
        "status": verification.get("status"),
        "paid": verification.get("paid") is True,
    }
    if notes:
        out["notes"] = notes
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if out["status"] == "PAID" else 1


if __name__ == "__main__":
    sys.exit(main())
