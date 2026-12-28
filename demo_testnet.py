"""End-to-end testnet demo: fund -> pay via OrbitPay request -> verify.

Zero cost: both accounts are funded by Friendbot on Stellar testnet.
Secret keys are NEVER printed and never stored inside this repo. They are
kept in a chmod-600 JSON file outside the project (default
~/.orbitpay-testnet-keys.json, override with ORBITPAY_KEYS=/path).

Usage:
    python3 demo_testnet.py            # reuse or create testnet accounts
    python3 demo_testnet.py --amount 2.5 --memo invoice-001
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import urllib.request
from pathlib import Path

from stellar_sdk import Asset, Keypair, Network, Server, TransactionBuilder

from orbitpay import FRIENDBOT, HORIZON_TESTNET, PaymentRequest, find_payment, verify_tx_hash

KEYS_PATH = Path(os.environ.get("ORBITPAY_KEYS", "~/.orbitpay-testnet-keys.json")).expanduser()


def load_or_create_keys() -> tuple[Keypair, Keypair]:
    if KEYS_PATH.exists():
        data = json.loads(KEYS_PATH.read_text())
        return Keypair.from_secret(data["payer_secret"]), Keypair.from_secret(
            data["receiver_secret"]
        )
    payer, receiver = Keypair.random(), Keypair.random()
    KEYS_PATH.parent.mkdir(parents=True, exist_ok=True)
    KEYS_PATH.write_text(
        json.dumps({"payer_secret": payer.secret, "receiver_secret": receiver.secret})
    )
    KEYS_PATH.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 600
    print(f"Created testnet keys at {KEYS_PATH} (chmod 600, outside repo)")
    return payer, receiver


def ensure_funded(server: Server, kp: Keypair) -> None:
    try:
        server.load_account(kp.public_key)
    except Exception:
        print(f"Funding {kp.public_key} via Friendbot ...")
        # Friendbot's edge returns 403 for the default Python-urllib UA.
        req = urllib.request.Request(
            f"{FRIENDBOT}?addr={kp.public_key}",
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--amount", default="1.5")
    ap.add_argument("--memo", default="orbitpay-demo-1")
    ap.add_argument("--label", default="OrbitPay demo payment")
    args = ap.parse_args()

    payer, receiver = load_or_create_keys()
    server = Server(HORIZON_TESTNET)
    ensure_funded(server, payer)
    ensure_funded(server, receiver)
    print(f"Payer:    {payer.public_key}")
    print(f"Receiver: {receiver.public_key}")

    request = PaymentRequest(
        destination=receiver.public_key,
        amount=args.amount,
        memo=args.memo,
        label=args.label,
    )
    errors = request.validate()
    assert not errors, errors
    print(f"SEP-7 URI: {request.sep7_uri()}")

    account = server.load_account(payer.public_key)
    tx = (
        TransactionBuilder(account, Network.TESTNET_NETWORK_PASSPHRASE, base_fee=100)
        .append_payment_op(receiver.public_key, Asset.native(), args.amount)
        .add_text_memo(args.memo)
        .set_timeout(60)
        .build()
    )
    tx.sign(payer)
    resp = server.submit_transaction(tx)
    tx_hash = resp["hash"]
    print(f"Submitted. Tx hash: {tx_hash}")

    check = verify_tx_hash(tx_hash, request)
    print("Horizon verify:", json.dumps(check, indent=2))
    assert check["successful"] and check["matches_expected"], "verification failed"

    found = find_payment(request)
    print("Public paid-check (destination+memo scan):", json.dumps(found, indent=2))
    assert found["paid"], "find_payment did not locate the payment"
    print("OK: payment sent and publicly verifiable on Stellar testnet.")


if __name__ == "__main__":
    main()
