"""Live Polymarket 1h/24h probability movers feed from Gamma API."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

GAMMA_MARKETS_URL = "https://gamma-api.polymarket.com/markets"


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


async def fetch_polymarket_movers(
    limit: int = 20,
    min_volume_24h: float = 10_000.0,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Fetch top active Polymarket markets and rank by 24h and 1h probability shifts."""
    params = {
        "active": "true",
        "closed": "false",
        "limit": "100",
        "order": "volume24hr",
        "ascending": "false",
    }
    if http_client is not None:
        resp = await http_client.get(GAMMA_MARKETS_URL, params=params, timeout=10.0)
    else:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(GAMMA_MARKETS_URL, params=params)
    resp.raise_for_status()
    rows = resp.json()
    if not isinstance(rows, list):
        rows = []

    parsed: list[dict[str, Any]] = []
    for m in rows:
        if not isinstance(m, dict):
            continue
        vol_24h = _to_float(m.get("volume24hr", m.get("volumeNum", 0.0)))
        if vol_24h < min_volume_24h:
            continue
        parsed.append(
            {
                "market_id": str(m.get("id", "")),
                "question": str(m.get("question", "")).strip(),
                "last_price": round(_to_float(m.get("lastTradePrice")), 4),
                "one_hour_change": round(_to_float(m.get("oneHourPriceChange")), 4),
                "one_day_change": round(_to_float(m.get("oneDayPriceChange")), 4),
                "volume_24h": round(vol_24h, 2),
                "liquidity_usd": round(_to_float(m.get("liquidityNum", m.get("liquidity", 0.0))), 2),
                "end_date": m.get("endDate"),
            }
        )

    by_24h = sorted(parsed, key=lambda x: abs(x["one_day_change"]), reverse=True)[:limit]
    by_1h = sorted(parsed, key=lambda x: abs(x["one_hour_change"]), reverse=True)[: min(limit, 10)]

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "markets_evaluated": len(parsed),
        "top_24h_movers": by_24h,
        "top_1h_movers": by_1h,
        "source": "polymarket-gamma",
    }
