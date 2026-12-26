"""Kalshi Trade API v2 async feed with cursor pagination and MVE/parlay filtering."""

from __future__ import annotations

from typing import Any

import httpx

from src.models import MarketSnapshot

KALSHI_EVENTS_URL = "https://api.elections.kalshi.com/trade-api/v2/events"


def _opt_price(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if 0.0 < num < 1.0:
        return num
    return None


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


async def fetch_kalshi_snapshots(
    client: httpx.AsyncClient,
    max_pages: int = 3,
    page_limit: int = 100,
) -> tuple[list[MarketSnapshot], list[str]]:
    """Fetch open Kalshi events across pages using cursor pagination."""
    errors: list[str] = []
    snapshots: list[MarketSnapshot] = []
    cursor: str | None = None

    for page in range(max_pages):
        params: dict[str, str] = {
            "status": "open",
            "with_nested_markets": "true",
            "limit": str(page_limit),
        }
        if cursor:
            params["cursor"] = cursor
        try:
            resp = await client.get(KALSHI_EVENTS_URL, params=params)
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            errors.append(f"kalshi_events_p{page}:{type(exc).__name__}:{exc}")
            break

        for ev in payload.get("events") or []:
            event_ticker = str(ev.get("event_ticker", ""))
            event_title = str(ev.get("title", "")).strip()
            for m in ev.get("markets") or []:
                ticker = str(m.get("ticker", ""))
                if not ticker or ticker.startswith("KXMVE") or m.get("mve_collection_ticker"):
                    continue
                if m.get("status") not in (None, "open", "active"):
                    continue
                yes_bid = _opt_price(m.get("yes_bid_dollars"))
                yes_ask = _opt_price(m.get("yes_ask_dollars"))
                no_bid = _opt_price(m.get("no_bid_dollars"))
                no_ask = _opt_price(m.get("no_ask_dollars"))
                if yes_bid is None and yes_ask is None and no_bid is None and no_ask is None:
                    continue

                question = str(m.get("title") or m.get("yes_sub_title") or event_title).strip()
                snapshots.append(
                    MarketSnapshot(
                        venue="kalshi",
                        event_id=event_ticker,
                        event_title=event_title,
                        market_id=ticker,
                        question=question,
                        neg_risk=bool(ev.get("mutually_exclusive", False)),
                        end_date=m.get("close_time") or m.get("expiration_time"),
                        volume_24h=_to_float(m.get("volume_24h", 0.0)),
                        liquidity=_to_float(m.get("liquidity_dollars", 0.0)),
                        yes_bid=yes_bid,
                        yes_ask=yes_ask,
                        no_bid=no_bid,
                        no_ask=no_ask,
                    )
                )

        cursor = payload.get("cursor")
        if not cursor:
            break

    return snapshots, errors
