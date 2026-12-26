"""End-to-end live HTTP smoke test for v2.0 dashboard, discovery, and x402 anti-replay."""

from __future__ import annotations

import base64
import json
import threading
import time
import uuid

import httpx
import uvicorn

from src.api.server import create_app
from src.config import EngineConfig


def _build_payment_header(pay_to: str, value_atomic: str, network: str) -> str:
    now = int(time.time())
    payload = {
        "x402Version": 1,
        "scheme": "exact",
        "network": network,
        "payload": {
            "signature": "0x" + uuid.uuid4().hex + uuid.uuid4().hex,
            "authorization": {
                "from": "0x1111111111111111111111111111111111111111",
                "to": pay_to,
                "value": value_atomic,
                "nonce": uuid.uuid4().hex,
                "validAfter": str(now - 60),
                "validBefore": str(now + 300),
            },
        },
    }
    return base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


def main() -> int:
    cfg = EngineConfig(x402_enforce=True)
    app = create_app(cfg)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=18402, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = "http://127.0.0.1:18402"
    for _ in range(30):
        try:
            r = httpx.get(f"{base_url}/health", timeout=2.0)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.2)
    else:
        server.should_exit = True
        raise RuntimeError("Server did not start in time")

    try:
        dash = httpx.get(f"{base_url}/", timeout=5.0)
        assert dash.status_code == 200 and "Prediction Alpha Engine v2.1" in dash.text

        health = httpx.get(f"{base_url}/health", timeout=5.0)
        assert health.status_code == 200 and health.json()["risk_status"] == "OK"

        llms = httpx.get(f"{base_url}/llms.txt", timeout=5.0)
        assert llms.status_code == 200 and "/v1/opportunities" in llms.text

        manifest = httpx.get(f"{base_url}/.well-known/x402.json", timeout=5.0)
        assert manifest.status_code == 200 and manifest.json()["x402Version"] == 1

        stats = httpx.get(f"{base_url}/v1/stats", timeout=5.0)
        assert stats.status_code == 200 and stats.json()["total_scans"] >= 1

        unpaid = httpx.get(f"{base_url}/v1/opportunities", timeout=5.0)
        assert unpaid.status_code == 402
        assert unpaid.headers.get("X-PAYMENT-REQUIRED") == "x402"

        hdr = _build_payment_header(cfg.x402_pay_to, "5000", cfg.x402_network)
        paid = httpx.get(
            f"{base_url}/v1/opportunities",
            headers={"X-PAYMENT": hdr},
            timeout=5.0,
        )
        assert paid.status_code == 200
        body = paid.json()

        # Replaying the exact same header must be blocked with 402
        replay = httpx.get(
            f"{base_url}/v1/opportunities",
            headers={"X-PAYMENT": hdr},
            timeout=5.0,
        )
        assert replay.status_code == 402
        assert "replay" in replay.json()["error"].lower()

        print(
            json.dumps(
                {
                    "status": "LIVE_X402_V2_SMOKE_OK",
                    "opportunities_returned": body["count"],
                    "replay_blocked": True,
                    "api_revenue": body["stats"]["api_revenue"],
                },
                indent=2,
            )
        )
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
