"""Polymarket two-stage Gamma + CLOB async feed with strict orderbook normalization."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from src.models import MarketSnapshot, OrderBook, OrderLevel

GAMMA_MARKETS_URL = "https://gamma-api.polymarket.com/markets"
GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
CLOB_BOOK_URL = "https://clob.polymarket.com/book"


def _parse_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except json.JSONDecodeError:
            return []
    return []


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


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


def parse_clob_book(token_id: str, payload: dict[str, Any]) -> OrderBook:
    """Parse CLOB /book response and sort bids desc, asks asc.

    Polymarket CLOB returns bids ascending (worst first) and asks descending
    (worst first). OrderBook.__post_init__ normalizes both sides.
    """
    bids = [
        OrderLevel(price=_to_float(lvl.get("price")), size=_to_float(lvl.get("size")))
        for lvl in (payload.get("bids") or [])
        if isinstance(lvl, dict)
    ]
    asks = [
        OrderLevel(price=_to_float(lvl.get("price")), size=_to_float(lvl.get("size")))
        for lvl in (payload.get("asks") or [])
        if isinstance(lvl, dict)
    ]
    return OrderBook(token_id=token_id, bids=bids, asks=asks)


async def _fetch_book(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    token_id: str,
) -> tuple[str, OrderBook | None, str | None]:
    async with sem:
        try:
            resp = await client.get(CLOB_BOOK_URL, params={"token_id": token_id})
            resp.raise_for_status()
            return token_id, parse_clob_book(token_id, resp.json()), None
        except Exception as exc:
            return token_id, None, f"book:{token_id[:10]}:{type(exc).__name__}"


def _market_to_snapshot(
    m: dict[str, Any],
    event_id: str = "",
    event_title: str = "",
    event_neg_risk: bool = False,
    event_market_count: int = 0,
) -> MarketSnapshot | None:
    if m.get("closed") is True or m.get("active") is False:
        return None
    if m.get("acceptingOrders") is False or m.get("enableOrderBook") is False:
        return None
    clob_ids = _parse_json_list(m.get("clobTokenIds"))
    if len(clob_ids) != 2:
        return None

    events_list = m.get("events") or []
    if not event_id and isinstance(events_list, list) and events_list:
        ev0 = events_list[0]
        if isinstance(ev0, dict):
            event_id = str(ev0.get("id", ""))
            event_title = str(ev0.get("title", "")).strip()

    yes_bid = _opt_price(m.get("bestBid"))
    yes_ask = _opt_price(m.get("bestAsk"))
    no_bid = round(1.0 - yes_ask, 4) if yes_ask is not None else None
    no_ask = round(1.0 - yes_bid, 4) if yes_bid is not None else None
    gamma_spread = _to_float(m.get("spread"), default=-1.0)
    spread_opt = gamma_spread if gamma_spread >= 0.0 else None

    return MarketSnapshot(
        venue="polymarket",
        event_id=event_id,
        event_title=event_title,
        market_id=str(m.get("id", "")),
        question=str(m.get("question", event_title)).strip(),
        neg_risk=bool(m.get("negRisk", event_neg_risk)),
        event_market_count=event_market_count,
        gamma_spread=spread_opt,
        end_date=m.get("endDate"),
        volume_24h=_to_float(m.get("volume24hr", m.get("volumeNum", 0.0))),
        liquidity=_to_float(m.get("liquidityNum", m.get("liquidity", 0.0))),
        yes_token_id=clob_ids[0],
        no_token_id=clob_ids[1],
        yes_bid=yes_bid,
        yes_ask=yes_ask,
        no_bid=no_bid,
        no_ask=no_ask,
    )


async def fetch_polymarket_snapshots(
    client: httpx.AsyncClient,
    market_pages: int = 3,
    event_pages: int = 2,
    max_books: int = 120,
) -> tuple[list[MarketSnapshot], list[str]]:
    """Two-stage Polymarket ingestion: paginated Gamma discovery + prioritized CLOB books."""
    errors: list[str] = []
    by_market_id: dict[str, MarketSnapshot] = {}

    # Stage 1A: Paginated /markets sorted by 24h volume
    for page in range(market_pages):
        offset = page * 100
        try:
            resp = await client.get(
                GAMMA_MARKETS_URL,
                params={
                    "active": "true",
                    "closed": "false",
                    "limit": "100",
                    "offset": str(offset),
                    "order": "volume24hr",
                    "ascending": "false",
                },
            )
            resp.raise_for_status()
            rows = resp.json()
            if isinstance(rows, list):
                for m in rows:
                    if isinstance(m, dict):
                        snap = _market_to_snapshot(m)
                        if snap and snap.market_id:
                            by_market_id[snap.market_id] = snap
        except Exception as exc:
            errors.append(f"gamma_markets_p{page}:{type(exc).__name__}:{exc}")

    # Stage 1B: Paginated /events (limit=50 with gzip) for complete negRisk bundles
    negrisk_groups: list[list[MarketSnapshot]] = []
    for page in range(event_pages):
        offset = page * 50
        try:
            resp = await client.get(
                GAMMA_EVENTS_URL,
                params={
                    "active": "true",
                    "closed": "false",
                    "limit": "50",
                    "offset": str(offset),
                    "order": "volume24hr",
                    "ascending": "false",
                },
                headers={"Accept-Encoding": "gzip"},
            )
            resp.raise_for_status()
            events = resp.json()
            if not isinstance(events, list):
                continue
            for ev in events:
                if not isinstance(ev, dict) or ev.get("negRisk") is not True:
                    continue
                event_id = str(ev.get("id", ""))
                event_title = str(ev.get("title", "")).strip()
                raw_markets = ev.get("markets") or []
                active_snaps: list[MarketSnapshot] = []
                for m in raw_markets:
                    if isinstance(m, dict):
                        s = _market_to_snapshot(
                            m,
                            event_id=event_id,
                            event_title=event_title,
                            event_neg_risk=True,
                            event_market_count=0,
                        )
                        if s and s.market_id:
                            active_snaps.append(s)
                count = len(active_snaps)
                for s in active_snaps:
                    s.event_market_count = count
                    by_market_id[s.market_id] = s
                if 3 <= count <= 12:
                    negrisk_groups.append(active_snaps)
        except Exception as exc:
            errors.append(f"gamma_events_p{page}:{type(exc).__name__}:{exc}")

    # Stage 2: Prioritize CLOB orderbook fetches up to max_books // 2 market pairs
    max_pairs = max(1, max_books // 2)
    selected_ids: list[str] = []
    selected_set: set[str] = set()

    def _add_candidate(snap: MarketSnapshot) -> None:
        if len(selected_ids) >= max_pairs:
            return
        if snap.market_id not in selected_set:
            selected_set.add(snap.market_id)
            selected_ids.append(snap.market_id)

    # Priority 1: Complete small negRisk bundles (up to 3 events)
    for grp in negrisk_groups[:3]:
        if len(selected_ids) + len(grp) <= max_pairs:
            for s in grp:
                _add_candidate(s)

    all_snaps = list(by_market_id.values())

    # Priority 2: Maker-spread candidates (mid-prob, wide spread * volume)
    mm_candidates = [
        s for s in all_snaps
        if s.yes_bid is not None
        and s.yes_ask is not None
        and 0.08 <= s.yes_bid < s.yes_ask <= 0.92
        and (s.yes_ask - s.yes_bid) >= 0.015
        and s.volume_24h >= 2000.0
    ]
    mm_candidates.sort(
        key=lambda s: ((s.yes_ask or 0.0) - (s.yes_bid or 0.0)) * s.volume_24h,
        reverse=True,
    )
    for s in mm_candidates[:25]:
        _add_candidate(s)

    # Priority 3: Near-expiry yield candidates (high prob, active volume)
    expiry_candidates = [
        s for s in all_snaps
        if s.end_date
        and s.volume_24h >= 2000.0
        and ((s.yes_ask is not None and s.yes_ask >= 0.90) or (s.yes_bid is not None and s.yes_bid <= 0.10))
    ]
    expiry_candidates.sort(key=lambda s: s.volume_24h, reverse=True)
    for s in expiry_candidates[:15]:
        _add_candidate(s)

    # Priority 4: Remaining top-volume markets for binary arb coverage
    by_vol = sorted(all_snaps, key=lambda s: (s.volume_24h, s.liquidity), reverse=True)
    for s in by_vol:
        if len(selected_ids) >= max_pairs:
            break
        _add_candidate(s)

    token_ids: list[str] = []
    for mid in selected_ids:
        snap = by_market_id[mid]
        if snap.yes_token_id:
            token_ids.append(snap.yes_token_id)
        if snap.no_token_id:
            token_ids.append(snap.no_token_id)

    sem = asyncio.Semaphore(12)
    results = await asyncio.gather(*(_fetch_book(client, sem, tid) for tid in token_ids))
    books_by_id: dict[str, OrderBook] = {}
    for tid, book, err in results:
        if err:
            errors.append(err)
        elif book is not None:
            books_by_id[tid] = book

    for mid in selected_ids:
        snap = by_market_id[mid]
        if snap.yes_token_id and snap.yes_token_id in books_by_id:
            snap.yes_book = books_by_id[snap.yes_token_id]
            snap.yes_bid = snap.yes_book.best_bid()
            snap.yes_ask = snap.yes_book.best_ask()
        if snap.no_token_id and snap.no_token_id in books_by_id:
            snap.no_book = books_by_id[snap.no_token_id]
            snap.no_bid = snap.no_book.best_bid()
            snap.no_ask = snap.no_book.best_ask()

    return all_snaps, errors
