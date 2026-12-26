"""Strict passive maker paper broker: risk-capped sizing, inventory skew, and stop-loss."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from src.engine.storage import AlphaStorage
from src.models import MarketSnapshot, Opportunity

if TYPE_CHECKING:
    from src.engine.risk import RiskManager


class MakerPaperBroker:
    """Simulates resting inside-spread two-sided quotes with dynamic inventory skew."""

    def __init__(
        self,
        storage: AlphaStorage,
        max_open_quotes: int = 20,
        stop_loss_usd: float = 8.0,
        max_shares: float = 100.0,
        max_age_minutes: float = 60.0,
        risk_manager: RiskManager | None = None,
    ) -> None:
        self.storage = storage
        self.max_open_quotes = max_open_quotes
        self.stop_loss_usd = abs(stop_loss_usd)
        self.max_shares = max_shares
        self.max_age_minutes = max_age_minutes
        self.risk_manager = risk_manager

    def sync_cycle(
        self,
        cycle_ts: str,
        snapshots: list[MarketSnapshot],
        maker_opps: list[Opportunity],
        notional_usd: float = 100.0,
    ) -> dict[str, Any]:
        """Update open quotes with strict trade-through + inventory skew; open new quotes if risk allows."""
        by_market_id = {s.market_id: s for s in snapshots if s.venue == "polymarket"}
        open_orders = self.storage.get_open_maker_orders()
        now_dt = datetime.fromisoformat(cycle_ts)

        for order in open_orders:
            snap = by_market_id.get(order["market_id"])
            if snap is None:
                continue
            live_bid = snap.yes_bid
            live_ask = snap.yes_ask
            if live_bid is None or live_ask is None:
                continue

            live_mid = (live_bid + live_ask) / 2.0
            bid_filled = bool(order["bid_filled"])
            ask_filled = bool(order["ask_filled"])
            quote_bid = float(order["quote_bid"])
            quote_ask = float(order["quote_ask"])
            size_shares = float(order["size_shares"])

            # Strict trade-through condition: no phantom fills on motionless books
            if not bid_filled and (live_ask <= quote_bid or live_mid <= quote_bid):
                bid_filled = True
            if not ask_filled and (live_bid >= quote_ask or live_mid >= quote_ask):
                ask_filled = True

            if bid_filled and ask_filled:
                realized = round((quote_ask - quote_bid) * size_shares, 4)
                self.storage.update_maker_order(
                    order_id=int(order["id"]),
                    last_checked_at=cycle_ts,
                    bid_filled=True,
                    ask_filled=True,
                    realized_pnl_usd=realized,
                    unrealized_mtm_pnl_usd=0.0,
                    status="realized",
                )
                continue

            # Dynamic inventory skew to unwind single-sided fills faster
            if bid_filled and not ask_filled:
                skewed_ask = round(max(quote_bid + 0.01, min(quote_ask, live_ask - 0.01)), 4)
                if skewed_ask < quote_ask:
                    quote_ask = skewed_ask
            elif ask_filled and not bid_filled:
                skewed_bid = round(min(quote_ask - 0.01, max(quote_bid, live_bid + 0.01)), 4)
                if skewed_bid > quote_bid:
                    quote_bid = skewed_bid

            mtm = 0.0
            if bid_filled and not ask_filled:
                mtm = round((live_mid - quote_bid) * size_shares, 4)
            elif ask_filled and not bid_filled:
                mtm = round((quote_ask - live_mid) * size_shares, 4)

            if (bid_filled or ask_filled) and mtm <= -self.stop_loss_usd:
                self.storage.update_maker_order(
                    order_id=int(order["id"]),
                    last_checked_at=cycle_ts,
                    bid_filled=bid_filled,
                    ask_filled=ask_filled,
                    realized_pnl_usd=mtm,
                    unrealized_mtm_pnl_usd=0.0,
                    status="stopped_out",
                    quote_bid=quote_bid,
                    quote_ask=quote_ask,
                )
                continue

            if not bid_filled and not ask_filled:
                opened_dt = datetime.fromisoformat(str(order["opened_at"]))
                age_minutes = (now_dt - opened_dt).total_seconds() / 60.0
                if age_minutes > self.max_age_minutes:
                    self.storage.update_maker_order(
                        order_id=int(order["id"]),
                        last_checked_at=cycle_ts,
                        bid_filled=False,
                        ask_filled=False,
                        realized_pnl_usd=0.0,
                        unrealized_mtm_pnl_usd=0.0,
                        status="expired",
                    )
                    continue

            self.storage.update_maker_order(
                order_id=int(order["id"]),
                last_checked_at=cycle_ts,
                bid_filled=bid_filled,
                ask_filled=ask_filled,
                realized_pnl_usd=0.0,
                unrealized_mtm_pnl_usd=mtm,
                status="open",
                quote_bid=quote_bid,
                quote_ask=quote_ask,
            )

        allow_new = True
        if self.risk_manager is not None:
            allow_new = bool(self.risk_manager.evaluate()["allow_new_orders"])

        if allow_new:
            current_open = self.storage.get_open_maker_orders()
            open_market_ids = {o["market_id"] for o in current_open}
            slots_left = max(0, self.max_open_quotes - len(current_open))

            for opp in maker_opps:
                if slots_left <= 0:
                    break
                mid_id = str(opp.details.get("market_id", ""))
                if not mid_id or mid_id in open_market_ids:
                    continue
                best_bid = opp.details.get("best_bid")
                best_ask = opp.details.get("best_ask")
                if best_bid is None or best_ask is None:
                    continue
                quote_bid = round(float(best_bid) + 0.01, 4)
                quote_ask = round(float(best_ask) - 0.01, 4)
                if quote_ask - quote_bid < 0.02:
                    continue
                mid = (quote_bid + quote_ask) / 2.0
                size_shares = round(min(notional_usd / mid, self.max_shares), 2)
                self.storage.insert_maker_order(
                    market_id=mid_id,
                    title=opp.title,
                    opened_at=cycle_ts,
                    quote_bid=quote_bid,
                    quote_ask=quote_ask,
                    size_shares=size_shares,
                )
                open_market_ids.add(mid_id)
                slots_left -= 1

        return self.storage.get_maker_broker_stats()
