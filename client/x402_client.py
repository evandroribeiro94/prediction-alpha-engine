"""Minimal x402 discovery and payment client for Prediction Alpha Engine."""

from __future__ import annotations

import argparse
import json

import httpx

DEFAULT_BASE_URL = "https://rexprotocol.duckdns.org/alpha"


def cmd_discover(base_url: str) -> int:
    base = base_url.rstrip("/")
    with httpx.Client(timeout=10.0) as client:
        health = client.get(f"{base}/health").json()
        manifest = client.get(f"{base}/.well-known/x402").json()
        mcp_tools = client.post(
            f"{base}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        ).json()

    print(
        json.dumps(
            {
                "health": health,
                "x402_payTo": manifest.get("payTo"),
                "x402_facilitator": manifest.get("facilitatorUrl"),
                "paid_resources_count": len(manifest.get("resources") or []),
                "resources": manifest.get("resources"),
                "mcp_tools": [t["name"] for t in mcp_tools.get("result", {}).get("tools", [])],
            },
            indent=2,
        )
    )
    return 0


def cmd_call(base_url: str, endpoint: str, tx_hash: str | None) -> int:
    base = base_url.rstrip("/")
    ep = endpoint if endpoint.startswith("/") else f"/{endpoint}"
    headers: dict[str, str] = {}
    if tx_hash:
        headers["X-PAYMENT"] = tx_hash.strip()

    with httpx.Client(timeout=15.0) as client:
        resp = client.get(f"{base}{ep}", headers=headers)
        print(f"HTTP {resp.status_code}")
        print(json.dumps(resp.json(), indent=2))
        return 0 if resp.status_code == 200 else 2


def main() -> int:
    parser = argparse.ArgumentParser(prog="x402_client")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("discover", help="Inspect health, x402 manifest, and remote MCP tools")

    call_p = sub.add_parser("call", help="Call a paid x402 endpoint (402 preview or txHash pay)")
    call_p.add_argument("--endpoint", default="/v1/opportunities")
    call_p.add_argument("--tx-hash", default=None, help="Confirmed Base USDC transfer txHash")

    args = parser.parse_args()
    if args.cmd == "discover":
        return cmd_discover(args.base_url)
    if args.cmd == "call":
        return cmd_call(args.base_url, args.endpoint, args.tx_hash)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
