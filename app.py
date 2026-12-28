"""OrbitPay web app — Python standard library only.

Run:  python3 app.py            (http://127.0.0.1:8765)
Deps: segno (QR SVG) for /api/qr.svg; everything else is stdlib.
"""
from __future__ import annotations

import io
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from orbitpay import PaymentRequest, find_payment, verify_tx_hash

STATIC = Path(__file__).parent / "static"
PORT = int(os.environ.get("PORT", "8765"))


def qr_svg(text: str) -> bytes:
    import segno

    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=6, border=2)
    return buf.getvalue()


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
        parsed = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        path = parsed.path

        if path in ("/", "/pay", "/index.html"):
            self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/qr.svg":
            text = qs.get("text", "")
            if not text:
                self._json(400, {"error": "missing text"})
            else:
                self._send(200, qr_svg(text), "image/svg+xml")
        elif path == "/api/verify":
            self._handle_verify(qs)
        elif path == "/api/health":
            self._json(200, {"ok": True, "network": "stellar-testnet"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/api/create":
            self._json(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._json(400, {"error": "invalid JSON"})
            return
        req = PaymentRequest(
            destination=str(body.get("destination", "")).strip(),
            amount=str(body.get("amount", "")).strip(),
            memo=str(body.get("memo", "")).strip(),
            label=str(body.get("label", "")).strip(),
            memo_hash=bool(body.get("memo_hash", False)),
            asset_code=str(body.get("asset_code", "XLM")).strip() or "XLM",
            asset_issuer=str(body.get("asset_issuer", "")).strip(),
        )
        errors = req.validate()
        if errors:
            self._json(400, {"errors": errors})
            return
        base = f"http://{self.headers.get('Host', f'127.0.0.1:{PORT}')}"
        out = req.to_dict()
        out["share_link"] = req.share_link(base)
        self._json(200, out)

    def _handle_verify(self, qs: dict) -> None:
        expected = None
        if qs.get("to") and qs.get("amount"):
            expected = PaymentRequest(
                destination=qs["to"], amount=qs["amount"], memo=qs.get("memo", ""),
                memo_hash=qs.get("memo_hash", "") in ("1", "true", "True"),
                asset_code=qs.get("asset_code", "XLM") or "XLM",
                asset_issuer=qs.get("asset_issuer", ""),
            )
            if expected.validate():
                self._json(400, {"errors": expected.validate()})
                return
        if qs.get("hash"):
            self._json(200, verify_tx_hash(qs["hash"], expected))
        elif expected is not None:
            self._json(200, find_payment(expected))
        else:
            self._json(400, {"error": "provide hash, or to+amount(+memo)"})

    def log_message(self, fmt, *args):  # keep console quiet
        pass


if __name__ == "__main__":
    print(f"OrbitPay running at http://127.0.0.1:{PORT}  (Stellar testnet)")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
