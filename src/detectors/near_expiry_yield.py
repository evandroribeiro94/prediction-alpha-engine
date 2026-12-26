"""Near-expiry high-probability carry / yield detector."""

from __future__ import annotations

from datetime import datetime, timezone

from src.models import MarketSnapshot, Opportunity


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


def detect_near_expiry_yields(
    snapshots: list[MarketSnapshot],
    notional_usd: float = 100.0,
    taker_fee_bps: float = 100.0,
    min_hours: float = 2.0,
    max_days: float = 14.0,
    min_price: float = 0.92,
    max_price: float = 0.988,
    min_apr_pct: float = 40.0,
    min_volume_24h: float = 2000.0,
    now_utc: datetime | None = None,
) -> list[Opportunity]:
    """Identify near-expiry high-probability contracts with attractive annualized carry."""
    now = now_utc or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    fee_frac = taker_fee_bps / 10_000.0
    max_hours = max_days * 24.0
    opportunities: list[Opportunity] = []

    for snap in snapshots:
        if snap.venue != "polymarket" or snap.volume_24h < min_volume_24h:
            continue
        expiry = _parse_iso_utc(snap.end_date)
        if expiry is None:
            continue
        hours_to_expiry = (expiry - now).total_seconds() / 3600.0
        if not (min_hours <= hours_to_expiry <= max_hours):
            continue

        sides = [("YES", snap.yes_book), ("NO", snap.no_book)]
        for side_name, book in sides:
            if book is None:
                continue
            vwap_res = book.vwap_buy(notional_usd)
            if vwap_res is None:
                continue
            vwap, _ = vwap_res
            if not (min_price <= vwap <= max_price):
                continue

            cost_with_fee = vwap * (1.0 + fee_frac)
            net_return = 1.0 - cost_with_fee
            if net_return < 0.004:
                continue

            apr_pct = (net_return / cost_with_fee) * (365.0 * 24.0 / hours_to_expiry) * 100.0
            if apr_pct < min_apr_pct:
                continue

            edge_bps = net_return * 10_000.0
            profit_usd = (net_return / cost_with_fee) * notional_usd
            opportunities.append(
                Opportunity(
                    opp_key=f"near_expiry:{snap.venue}:{snap.market_id}:{side_name}",
                    kind="near_expiry_yield",
                    venue=snap.venue,
                    title=f"[{side_name}] {snap.question}",
                    expected_edge_bps=round(edge_bps, 2),
                    expected_profit_usd=round(profit_usd, 4),
                    notional_usd=notional_usd,
                    confidence=0.65,
                    details={
                        "market_id": snap.market_id,
                        "side": side_name,
                        "vwap": round(vwap, 5),
                        "cost_with_fee": round(cost_with_fee, 5),
                        "hours_to_expiry": round(hours_to_expiry, 2),
                        "implied_apr_pct": round(apr_pct, 2),
                        "volume_24h": round(snap.volume_24h, 2),
                        "tail_reversal_warning": True,
                    },
                    detected_at=now_iso,
                )
            )

    return opportunities
