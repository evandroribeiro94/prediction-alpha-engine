"""Passive 0% maker-fee spread capture detector with toxic sports & short-crypto filters."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from src.models import MarketSnapshot, Opportunity

_TOXIC_SPORTS_RE = re.compile(
    r"(?:\bvs\.?\b|\bspread\s*:|\bo/u\b|\bover/under\b|\bmoneyline\b|\bbo[35]\b|"
    r"\bmap\s+\d|\bset\s+\d|\bquarter\b|\binning\b|\bhalf\b|\btouchdown\b|"
    r"\brebounds\b|\bassists\b|\bstrikeouts\b|"
    r"\bnba\b|\bnfl\b|\bnhl\b|\bmlb\b|\bdota\s*2\b|\bcounter-strike\b|\bvalorant\b|\bleague of legends\b)",
    re.IGNORECASE,
)

_CRYPTO_ASSET_RE = re.compile(
    r"\b(bitcoin|btc|ethereum|eth|solana|sol|xrp)\b", re.IGNORECASE
)
_CRYPTO_BARRIER_RE = re.compile(
    r"(?:\b(reach|dip|above|below|hit|close)\b|\$\d)", re.IGNORECASE
)


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def detect_maker_spreads(
    snapshots: list[MarketSnapshot],
    notional_usd: float = 100.0,
    min_spread_bps: float = 300.0,
    max_spread_bps: float = 2500.0,
    min_volume_24h: float = 2000.0,
    exclude_live_sports: bool = True,
    min_hours_to_expiry: float = 24.0,
    now_utc: datetime | None = None,
) -> list[Opportunity]:
    """Identify liquid mid-probability markets suitable for passive two-sided quoting."""
    now = now_utc or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    min_depth = notional_usd * 0.5
    opportunities: list[Opportunity] = []

    for snap in snapshots:
        if snap.venue != "polymarket" or snap.yes_book is None:
            continue
        if snap.volume_24h < min_volume_24h:
            continue

        full_text = f"{snap.event_title} {snap.question}".strip()
        if exclude_live_sports and _TOXIC_SPORTS_RE.search(full_text):
            continue

        hours_left: float | None = None
        if snap.end_date:
            expiry = _parse_iso_utc(snap.end_date)
            if expiry is not None:
                hours_left = (expiry - now).total_seconds() / 3600.0
                if hours_left < min_hours_to_expiry:
                    continue

        if (
            hours_left is not None
            and hours_left < 168.0
            and _CRYPTO_ASSET_RE.search(full_text)
            and _CRYPTO_BARRIER_RE.search(full_text)
        ):
            continue

        best_bid = snap.yes_book.best_bid()
        best_ask = snap.yes_book.best_ask()
        if best_bid is None or best_ask is None:
            continue
        if not (0.08 <= best_bid <= 0.92 and 0.08 <= best_ask <= 0.92):
            continue
        if best_ask <= best_bid:
            continue

        spread = best_ask - best_bid
        spread_bps = spread * 10_000.0
        if not (min_spread_bps <= spread_bps <= max_spread_bps):
            continue

        bid_depth = snap.yes_book.top_bid_depth_usd(levels=3)
        ask_depth = snap.yes_book.top_ask_depth_usd(levels=3)
        if bid_depth < min_depth or ask_depth < min_depth:
            continue

        # Conservative 35% spread capture assumption after adverse-selection haircut
        expected_edge_bps = spread_bps * 0.35
        expected_profit_usd = (expected_edge_bps / 10_000.0) * notional_usd
        opportunities.append(
            Opportunity(
                opp_key=f"maker_spread:{snap.venue}:{snap.market_id}",
                kind="maker_spread",
                venue=snap.venue,
                title=snap.question,
                expected_edge_bps=round(expected_edge_bps, 2),
                expected_profit_usd=round(expected_profit_usd, 4),
                notional_usd=notional_usd,
                confidence=0.60,
                details={
                    "market_id": snap.market_id,
                    "best_bid": round(best_bid, 4),
                    "best_ask": round(best_ask, 4),
                    "raw_spread_bps": round(spread_bps, 2),
                    "volume_24h": round(snap.volume_24h, 2),
                    "top3_bid_depth_usd": round(bid_depth, 2),
                    "top3_ask_depth_usd": round(ask_depth, 2),
                    "toxic_flow_filtered": True,
                    "short_crypto_filtered": True,
                },
                detected_at=now_iso,
            )
        )

    return opportunities
