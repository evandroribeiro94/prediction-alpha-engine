"""Core data models for orderbooks, market snapshots, and detected opportunities."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

OpportunityKind = Literal[
    "binary_arb",
    "negrisk_bundle",
    "maker_spread",
    "cross_venue",
    "near_expiry_yield",
]


@dataclass(frozen=True)
class OrderLevel:
    """Single price/size level in a prediction market orderbook."""

    price: float
    size: float


@dataclass
class OrderBook:
    """Normalized CLOB orderbook with bids sorted descending and asks ascending."""

    token_id: str
    bids: list[OrderLevel] = field(default_factory=list)
    asks: list[OrderLevel] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.bids = sorted(
            (lvl for lvl in self.bids if 0.0 < lvl.price < 1.0 and lvl.size > 0.0),
            key=lambda x: x.price,
            reverse=True,
        )
        self.asks = sorted(
            (lvl for lvl in self.asks if 0.0 < lvl.price < 1.0 and lvl.size > 0.0),
            key=lambda x: x.price,
        )

    def best_bid(self) -> float | None:
        return self.bids[0].price if self.bids else None

    def best_ask(self) -> float | None:
        return self.asks[0].price if self.asks else None

    def vwap_buy(self, target_shares: float) -> tuple[float, float] | None:
        """Return (vwap_price, filled_shares) to buy target_shares from asks."""
        return _compute_vwap(self.asks, target_shares)

    def vwap_sell(self, target_shares: float) -> tuple[float, float] | None:
        """Return (vwap_price, filled_shares) to sell target_shares into bids."""
        return _compute_vwap(self.bids, target_shares)

    def top_bid_depth_usd(self, levels: int = 3) -> float:
        return sum(lvl.price * lvl.size for lvl in self.bids[:levels])

    def top_ask_depth_usd(self, levels: int = 3) -> float:
        return sum(lvl.price * lvl.size for lvl in self.asks[:levels])


def _compute_vwap(
    levels: list[OrderLevel], target_shares: float
) -> tuple[float, float] | None:
    if target_shares <= 0.0 or not levels:
        return None
    remaining = target_shares
    total_cost = 0.0
    filled = 0.0
    for lvl in levels:
        take = min(remaining, lvl.size)
        total_cost += take * lvl.price
        filled += take
        remaining -= take
        if remaining <= 1e-9:
            break
    if filled + 1e-9 < target_shares:
        return None
    return (total_cost / filled, filled)


@dataclass
class MarketSnapshot:
    """Normalized market state across Polymarket and Kalshi."""

    venue: Literal["polymarket", "kalshi"]
    event_id: str
    event_title: str
    market_id: str
    question: str
    neg_risk: bool = False
    event_market_count: int = 0
    gamma_spread: float | None = None
    end_date: str | None = None
    volume_24h: float = 0.0
    liquidity: float = 0.0
    yes_token_id: str | None = None
    no_token_id: str | None = None
    yes_book: OrderBook | None = None
    no_book: OrderBook | None = None
    yes_bid: float | None = None
    yes_ask: float | None = None
    no_bid: float | None = None
    no_ask: float | None = None


@dataclass
class Opportunity:
    """Detected quantitative opportunity with edge and window tracking metadata."""

    opp_key: str
    kind: OpportunityKind
    venue: str
    title: str
    expected_edge_bps: float
    expected_profit_usd: float
    notional_usd: float
    confidence: float
    details: dict[str, Any]
    detected_at: str
