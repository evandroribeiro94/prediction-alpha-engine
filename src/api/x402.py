"""x402 (HTTP 402 Payment Required) fail-closed verification, Bazaar extensions, and Base USDC."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from decimal import Decimal
from typing import Any

import httpx

from src.config import EngineConfig
from src.engine.storage import AlphaStorage

ERC20_TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
_TX_HASH_RE = re.compile(r"^0x[a-fA-F0-9]{64}$")


def usdc_atomic_amount(price_usdc: str) -> str:
    return str(int(Decimal(price_usdc) * Decimal("1000000")))


def _accepted_networks(cfg: EngineConfig) -> set[str]:
    nets = {cfg.x402_network}
    if cfg.x402_network == "eip155:8453":
        nets.add("base")
    return nets


def build_payment_requirements(
    resource_url: str,
    cfg: EngineConfig,
    x402_version: int = 1,
    price_usdc: str | None = None,
    description: str | None = None,
    method: str = "GET",
    output_example: dict[str, Any] | None = None,
) -> dict[str, Any]:
    effective_price = price_usdc or cfg.x402_price_usdc
    atomic = usdc_atomic_amount(effective_price)
    extra = {"name": "USD Coin", "version": "2"}
    bazaar_ext = {
        "bazaar": {
            "info": {
                "input": {"type": "http", "method": method},
                "output": {
                    "type": "json",
                    "example": output_example or {"count": 1, "opportunities": []},
                },
            },
            "schema": {"type": "object"},
        }
    }
    desc = description or "Real-time prediction market arbitrage, spread, and carry signals"

    if x402_version >= 2:
        return {
            "scheme": "exact",
            "network": cfg.x402_network,
            "amount": atomic,
            "resource": resource_url,
            "description": desc,
            "mimeType": "application/json",
            "payTo": cfg.x402_pay_to,
            "maxTimeoutSeconds": 60,
            "asset": cfg.x402_asset,
            "extra": extra,
            "extensions": bazaar_ext,
        }
    v1_network = "base" if cfg.x402_network == "eip155:8453" else cfg.x402_network
    return {
        "scheme": "exact",
        "network": v1_network,
        "maxAmountRequired": atomic,
        "resource": resource_url,
        "description": desc,
        "mimeType": "application/json",
        "payTo": cfg.x402_pay_to,
        "maxTimeoutSeconds": 60,
        "asset": cfg.x402_asset,
        "extra": extra,
        "extensions": bazaar_ext,
    }


async def _verify_base_onchain_tx(
    tx_hash: str,
    cfg: EngineConfig,
    http_client: httpx.AsyncClient | None = None,
    price_usdc: str | None = None,
) -> tuple[bool, str, float, str]:
    """Verify Base mainnet USDC ERC-20 Transfer receipt to cfg.x402_pay_to."""
    if not _TX_HASH_RE.match(tx_hash):
        return False, "anonymous", 0.0, "invalid_tx_hash"

    rpc_body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "eth_getTransactionReceipt",
        "params": [tx_hash],
    }
    try:
        if http_client is not None:
            resp = await http_client.post(cfg.x402_base_rpc_url, json=rpc_body, timeout=8.0)
        else:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(cfg.x402_base_rpc_url, json=rpc_body)
        if resp.status_code != 200:
            return False, "anonymous", 0.0, "rpc_http_error"
        receipt = resp.json().get("result")
    except Exception:
        return False, "anonymous", 0.0, "rpc_request_error"

    if not isinstance(receipt, dict) or receipt.get("status") != "0x1":
        return False, "anonymous", 0.0, "tx_not_confirmed"

    required_atomic = int(usdc_atomic_amount(price_usdc or cfg.x402_price_usdc))
    expected_asset = cfg.x402_asset.lower()
    expected_to_hex = cfg.x402_pay_to.lower().removeprefix("0x")

    for log in receipt.get("logs") or []:
        if not isinstance(log, dict):
            continue
        if str(log.get("address", "")).lower() != expected_asset:
            continue
        topics = log.get("topics") or []
        if len(topics) < 3:
            continue
        if str(topics[0]).lower() != ERC20_TRANSFER_TOPIC:
            continue
        to_topic = str(topics[2]).lower().removeprefix("0x")
        if len(to_topic) < 40 or to_topic[-40:] != expected_to_hex:
            continue
        try:
            amount_atomic = int(str(log.get("data", "0x0")), 16)
        except ValueError:
            continue
        if amount_atomic >= required_atomic:
            from_topic = str(topics[1]).lower().removeprefix("0x")
            payer = "0x" + from_topic[-40:] if len(from_topic) >= 40 else "onchain-payer"
            return True, payer, round(amount_atomic / 1_000_000.0, 6), "ok"

    return False, "anonymous", 0.0, "no_matching_usdc_transfer"


async def verify_x402_payment(
    header_val: str | None,
    resource_url: str,
    cfg: EngineConfig,
    storage: AlphaStorage,
    http_client: httpx.AsyncClient | None = None,
    price_usdc: str | None = None,
) -> tuple[bool, str, float, str]:
    """Validate x402 payment header (verifier token, Base txHash, or EIP-3009 + facilitator)."""
    effective_price = price_usdc or cfg.x402_price_usdc
    if not header_val:
        return False, "anonymous", 0.0, "missing_header"
    token = header_val.strip()
    if not token:
        return False, "anonymous", 0.0, "empty_header"

    if cfg.x402_verifier_token and token == cfg.x402_verifier_token:
        return True, "verifier-token", float(effective_price), "verifier_token"

    if _TX_HASH_RE.match(token):
        ok, payer, amt, reason = await _verify_base_onchain_tx(
            token, cfg, http_client, price_usdc=effective_price
        )
        if not ok:
            return False, payer, 0.0, reason
        nonce_hash = hashlib.sha256(f"tx:{token.lower()}".encode("utf-8")).hexdigest()
        if not storage.consume_x402_nonce(nonce_hash, payer, amt):
            return False, "replay-blocked", 0.0, "replay_detected"
        return True, payer, amt, "ok"

    data: Any = None
    if token.startswith("{"):
        try:
            data = json.loads(token)
        except Exception:
            return False, "anonymous", 0.0, "malformed_json"
    else:
        try:
            padded = token + "=" * (-len(token) % 4)
            raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
            data = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return False, "anonymous", 0.0, "malformed_base64_json"

    if not isinstance(data, dict):
        return False, "anonymous", 0.0, "invalid_payload_type"

    if "txHash" in data and isinstance(data["txHash"], str):
        tx_hash = data["txHash"].strip()
        ok, payer, amt, reason = await _verify_base_onchain_tx(
            tx_hash, cfg, http_client, price_usdc=effective_price
        )
        if not ok:
            return False, payer, 0.0, reason
        nonce_hash = hashlib.sha256(f"tx:{tx_hash.lower()}".encode("utf-8")).hexdigest()
        if not storage.consume_x402_nonce(nonce_hash, payer, amt):
            return False, "replay-blocked", 0.0, "replay_detected"
        return True, payer, amt, "ok"

    x402_ver = data.get("x402Version")
    if x402_ver not in (1, 2) or data.get("scheme") != "exact":
        return False, "anonymous", 0.0, "unsupported_scheme_or_version"
    if data.get("network") not in _accepted_networks(cfg):
        return False, "anonymous", 0.0, "network_mismatch"

    payload = data.get("payload")
    if not isinstance(payload, dict):
        return False, "anonymous", 0.0, "missing_payload"
    sig = str(payload.get("signature", ""))
    if not sig.startswith("0x") or len(sig) < 10:
        return False, "anonymous", 0.0, "invalid_signature"

    auth = payload.get("authorization")
    if not isinstance(auth, dict):
        return False, "anonymous", 0.0, "missing_authorization"
    pay_to = str(auth.get("to", "")).lower()
    if pay_to != cfg.x402_pay_to.lower():
        return False, "anonymous", 0.0, "recipient_mismatch"

    try:
        val_atomic = int(str(auth.get("value", "0")))
    except ValueError:
        return False, "anonymous", 0.0, "invalid_value"

    required_atomic = int(usdc_atomic_amount(effective_price))
    if val_atomic < required_atomic:
        return False, "anonymous", 0.0, "insufficient_amount"

    now_ts = int(time.time())
    if "validAfter" in auth and auth["validAfter"] is not None:
        try:
            if now_ts < int(str(auth["validAfter"])):
                return False, "anonymous", 0.0, "not_yet_valid"
        except ValueError:
            return False, "anonymous", 0.0, "invalid_validAfter"

    if "validBefore" in auth and auth["validBefore"] is not None:
        try:
            if now_ts > int(str(auth["validBefore"])):
                return False, "anonymous", 0.0, "expired"
        except ValueError:
            return False, "anonymous", 0.0, "invalid_validBefore"

    payer = str(auth.get("from", "unknown-payer"))
    amount_usdc = round(val_atomic / 1_000_000.0, 6)

    if cfg.x402_facilitator_url:
        req_body = {
            "x402Version": int(x402_ver),
            "paymentPayload": data,
            "paymentRequirements": build_payment_requirements(
                resource_url, cfg, x402_version=int(x402_ver), price_usdc=effective_price
            ),
        }
        fac_headers = {"Content-Type": "application/json"}
        if cfg.x402_facilitator_auth:
            auth_val = cfg.x402_facilitator_auth.strip()
            fac_headers["Authorization"] = (
                auth_val if auth_val.startswith("Bearer ") else f"Bearer {auth_val}"
            )
        base_fac = cfg.x402_facilitator_url.rstrip("/")
        try:
            if http_client is not None:
                v_resp = await http_client.post(
                    f"{base_fac}/verify", json=req_body, headers=fac_headers, timeout=8.0
                )
            else:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    v_resp = await client.post(
                        f"{base_fac}/verify", json=req_body, headers=fac_headers
                    )
            if v_resp.status_code != 200 or v_resp.json().get("isValid") is not True:
                return False, payer, 0.0, "facilitator_rejected"

            if http_client is not None:
                s_resp = await http_client.post(
                    f"{base_fac}/settle", json=req_body, headers=fac_headers, timeout=12.0
                )
            else:
                async with httpx.AsyncClient(timeout=12.0) as client:
                    s_resp = await client.post(
                        f"{base_fac}/settle", json=req_body, headers=fac_headers
                    )
            s_data = s_resp.json() if s_resp.status_code == 200 else {}
            if not s_data.get("success") or not s_data.get("transaction"):
                return False, payer, 0.0, "facilitator_settle_failed"
        except Exception:
            return False, payer, 0.0, "facilitator_error"
    elif cfg.x402_production_fail_closed:
        return False, payer, 0.0, "facilitator_not_configured"

    nonce_material = f"{sig}:{auth.get('nonce', '')}".encode("utf-8")
    nonce_hash = hashlib.sha256(nonce_material).hexdigest()
    if not storage.consume_x402_nonce(nonce_hash, payer, amount_usdc):
        return False, "replay-blocked", 0.0, "replay_detected"

    return True, payer, amount_usdc, "ok"
