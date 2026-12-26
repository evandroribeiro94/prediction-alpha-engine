"""Binary complete-set arbitrage detector (YES + NO < 1 or > 1)."""

from __future__ import annotations

from datetime import datetime, timezone

from src.models import MarketSnapshot, Opportunity


def detect_binary_arbs(
    snapshots: list[MarketSnapshot],
    notional_usd: float = 100.0,
    taker_fee_bps: float = 100.0,
    min_edge_bps: float = 20.0,
) -> list[Opportunity]:
    """Detect intra-market complete-set mispricings using full orderbook VWAP."""
    now = datetime.now(timezone.utc).isoformat()
    fee_frac = taker_fee_bps / 10_000.0
    opportunities: list[Opportunity] = []

    for snap in snapshots:
        if snap.yes_book is None or snap.no_book is None:
            continue

        # Long complete-set: buy 1 YES + 1 NO for < $1.00 after fees
        buy_yes = snap.yes_book.vwap_buy(notional_usd)
        buy_no = snap.no_book.vwap_buy(notional_usd)
        if buy_yes is not None and buy_no is not None:
            yes_vwap, _ = buy_yes
            no_vwap, _ = buy_no
            total_cost = yes_vwap + no_vwap + (yes_vwap + no_vwap) * fee_frac
            edge_frac = 1.0 - total_cost
            edge_bps = edge_frac * 10_000.0
            if edge_bps >= min_edge_bps:
                opportunities.append(
                    Opportunity(
                        opp_key=f"binary_long:{snap.venue}:{snap.market_id}",
                        kind="binary_arb",
                        venue=snap.venue,
                        title=snap.question,
                        expected_edge_bps=round(edge_bps, 2),
                        expected_profit_usd=round(edge_frac * notional_usd, 4),
                        notional_usd=notional_usd,
                        confidence=0.95,
                        details={
                            "direction": "long_complete_set",
                            "market_id": snap.market_id,
                            "yes_vwap": round(yes_vwap, 5),
                            "no_vwap": round(no_vwap, 5),
                            "total_cost_with_fee": round(total_cost, 5),
                        },
                        detected_at=now,
                    )
                )

        # Short/split complete-set: sell 1 YES + 1 NO for > $1.00 after fees
        sell_yes = snap.yes_book.vwap_sell(notional_usd)
        sell_no = snap.no_book.vwap_sell(notional_usd)
        if sell_yes is not None and sell_no is not None:
            yes_vwap, _ = sell_yes
            no_vwap, _ = sell_no
            net_proceeds = yes_vwap + no_vwap - (yes_vwap + no_vwap) * fee_frac
            edge_frac = net_proceeds - 1.0
            edge_bps = edge_frac * 10_000.0
            if edge_bps >= min_edge_bps:
                opportunities.append(
                    Opportunity(
                        opp_key=f"binary_short:{snap.venue}:{snap.market_id}",
                        kind="binary_arb",
                        venue=snap.venue,
                        title=snap.question,
                        expected_edge_bps=round(edge_bps, 2),
                        expected_profit_usd=round(edge_frac * notional_usd, 4),
                        notional_usd=notional_usd,
                        confidence=0.90,
                        details={
                            "direction": "short_split_set",
                            "market_id": snap.market_id,
                            "yes_vwap": round(yes_vwap, 5),
                            "no_vwap": round(no_vwap, 5),
                            "net_proceeds_after_fee": round(net_proceeds, 5),
                        },
                        detected_at=now,
                    )
                )

    return opportunities
