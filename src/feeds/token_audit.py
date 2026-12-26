"""Live EVM token risk & liquidity audit via GoPlus Security + DexScreener."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx

CHAIN_TO_GOPLUS_ID: dict[str, str] = {
    "base": "8453",
    "ethereum": "1",
    "arbitrum": "42161",
    "optimism": "10",
    "polygon": "137",
    "bsc": "56",
}

_EVM_ADDR_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


async def audit_evm_token(
    chain: str,
    address: str,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Audit an EVM token using live GoPlus security flags and DexScreener liquidity."""
    norm_chain = chain.strip().lower()
    if norm_chain not in CHAIN_TO_GOPLUS_ID:
        raise ValueError(f"Unsupported chain: {chain}. Supported: {sorted(CHAIN_TO_GOPLUS_ID)}")

    norm_addr = address.strip().lower()
    if not _EVM_ADDR_RE.match(norm_addr):
        raise ValueError(f"Invalid EVM address: {address}")

    chain_id = CHAIN_TO_GOPLUS_ID[norm_chain]
    goplus_url = f"https://api.gopluslabs.io/api/v1/token_security/{chain_id}"
    dex_url = f"https://api.dexscreener.com/latest/dex/tokens/{norm_addr}"

    async def _fetch(c: httpx.AsyncClient) -> tuple[dict[str, Any], dict[str, Any]]:
        gp_task = c.get(goplus_url, params={"contract_addresses": norm_addr})
        dx_task = c.get(dex_url)
        gp_res, dx_res = await asyncio.gather(gp_task, dx_task, return_exceptions=True)

        gp_data: dict[str, Any] = {}
        if isinstance(gp_res, httpx.Response) and gp_res.status_code == 200:
            result_map = gp_res.json().get("result") or {}
            if isinstance(result_map, dict):
                gp_data = result_map.get(norm_addr) or {}

        dx_data: dict[str, Any] = {}
        if isinstance(dx_res, httpx.Response) and dx_res.status_code == 200:
            dx_data = dx_res.json() or {}

        return gp_data, dx_data

    if http_client is not None:
        gp_data, dx_data = await _fetch(http_client)
    else:
        async with httpx.AsyncClient(timeout=8.0) as client:
            gp_data, dx_data = await _fetch(client)

    pairs = [
        p for p in (dx_data.get("pairs") or [])
        if isinstance(p, dict) and str(p.get("chainId", "")).lower() == norm_chain
    ]
    if not pairs:
        pairs = [p for p in (dx_data.get("pairs") or []) if isinstance(p, dict)]
    pairs.sort(key=lambda p: _to_float((p.get("liquidity") or {}).get("usd")), reverse=True)
    top_pair = pairs[0] if pairs else {}

    liquidity_usd = _to_float((top_pair.get("liquidity") or {}).get("usd"))
    volume_24h_usd = _to_float((top_pair.get("volume") or {}).get("h24"))
    price_usd = _to_float(top_pair.get("priceUsd"))
    symbol = str(
        gp_data.get("token_symbol")
        or (top_pair.get("baseToken") or {}).get("symbol")
        or "UNKNOWN"
    )
    name = str(
        gp_data.get("token_name")
        or (top_pair.get("baseToken") or {}).get("name")
        or "Unknown Token"
    )

    is_honeypot = str(gp_data.get("is_honeypot", "0")) == "1"
    cannot_sell_all = str(gp_data.get("cannot_sell_all", "0")) == "1"
    is_mintable = str(gp_data.get("is_mintable", "0")) == "1"
    can_take_ownership = str(gp_data.get("can_take_back_ownership", "0")) == "1"
    buy_tax = _to_float(gp_data.get("buy_tax"))
    sell_tax = _to_float(gp_data.get("sell_tax"))

    risk_score = 0
    warnings: list[str] = []
    if is_honeypot:
        risk_score += 70
        warnings.append("Honeypot detected by GoPlus")
    if cannot_sell_all:
        risk_score += 40
        warnings.append("Holder cannot sell full balance")
    if is_mintable:
        risk_score += 20
        warnings.append("Token supply is mintable")
    if can_take_ownership:
        risk_score += 25
        warnings.append("Owner can reclaim contract ownership")
    if buy_tax > 0.05 or sell_tax > 0.05:
        risk_score += 20
        warnings.append(f"High transfer tax (buy={buy_tax:.2%}, sell={sell_tax:.2%})")
    if liquidity_usd < 10_000.0:
        risk_score += 15
        warnings.append(f"Low DEX liquidity (${liquidity_usd:,.2f})")
    if not gp_data:
        warnings.append("GoPlus security record unavailable; verify contract manually")

    risk_score = min(100, risk_score)
    if risk_score >= 50:
        verdict = "HIGH_RISK"
    elif risk_score >= 20:
        verdict = "CAUTION"
    else:
        verdict = "SAFE"

    return {
        "chain": norm_chain,
        "address": norm_addr,
        "symbol": symbol,
        "name": name,
        "risk_score": risk_score,
        "verdict": verdict,
        "security": {
            "is_honeypot": is_honeypot,
            "cannot_sell_all": cannot_sell_all,
            "is_mintable": is_mintable,
            "can_take_back_ownership": can_take_ownership,
            "buy_tax_pct": round(buy_tax * 100.0, 2),
            "sell_tax_pct": round(sell_tax * 100.0, 2),
        },
        "market": {
            "price_usd": price_usd,
            "liquidity_usd": round(liquidity_usd, 2),
            "volume_24h_usd": round(volume_24h_usd, 2),
            "top_dex": top_pair.get("dexId"),
            "pair_address": top_pair.get("pairAddress"),
        },
        "warnings": warnings,
        "sources": ["goplus", "dexscreener"],
    }
