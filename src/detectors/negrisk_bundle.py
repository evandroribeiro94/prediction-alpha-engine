"""Multi-outcome negRisk bundle arbitrage detector."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone

from src.models import MarketSnapshot, Opportunity


def detect_negrisk_bundles(
    snapshots: list[MarketSnapshot],
    notional_usd: float = 100.0,
    taker_fee_bps: float = 100.0,
    min_edge_bps: float = 50.0,
) -> list[Opportunity]:
    """Detect mutually-exclusive multi-outcome events where sum(YES asks) < 1."""
    now = datetime.now(timezone.utc).isoformat()
    fee_frac = taker_fee_bps / 10_000.0
    grouped: dict[str, list[MarketSnapshot]] = defaultdict(list)

    for snap in snapshots:
        if snap.neg_risk and snap.event_id:
            grouped[snap.event_id].append(snap)

    opportunities: list[Opportunity] = []
    for event_id, group in grouped.items():
        if len(group) < 3:
            continue
        expected_total = group[0].event_market_count
        if expected_total > 0 and len(group) != expected_total:
            continue
        leg_vwaps: list[float] = []
        valid = True
        for snap in group:
            if snap.yes_book is None:
                valid = False
                break
            vwap = snap.yes_book.vwap_buy(notional_usd)
            if vwap is None:
                valid = False
                break
            leg_vwaps.append(vwap[0])

        if not valid:
            continue

        raw_sum = sum(leg_vwaps)
        total_cost = raw_sum * (1.0 + fee_frac)
        edge_frac = 1.0 - total_cost
        edge_bps = edge_frac * 10_000.0
        if edge_bps >= min_edge_bps:
            opportunities.append(
                Opportunity(
                    opp_key=f"negrisk:{group[0].venue}:{event_id}",
                    kind="negrisk_bundle",
                    venue=group[0].venue,
                    title=group[0].event_title or group[0].question,
                    expected_edge_bps=round(edge_bps, 2),
                    expected_profit_usd=round(edge_frac * notional_usd, 4),
                    notional_usd=notional_usd,
                    confidence=0.75,
                    details={
                        "event_id": event_id,
                        "legs": len(group),
                        "raw_yes_sum": round(raw_sum, 5),
                        "total_cost_with_fee": round(total_cost, 5),
                        "requires_exhaustive_check": True,
                    },
                    detected_at=now,
                )
            )

    return opportunities
