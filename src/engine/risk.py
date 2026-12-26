"""Risk manager enforcing kill switch, drawdown circuit breaker, and exposure cap."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.config import EngineConfig
from src.engine.storage import AlphaStorage


class RiskManager:
    """Evaluates whether new paper maker quotes are permitted under risk limits."""

    def __init__(self, config: EngineConfig, storage: AlphaStorage) -> None:
        self.config = config
        self.storage = storage

    def evaluate(self) -> dict[str, Any]:
        mb = self.storage.get_maker_broker_stats()
        net_pnl = round(
            float(mb["realized_pnl_usd"]) + float(mb["unrealized_mtm_pnl_usd"]), 4
        )
        open_notional = round(
            int(mb["open_quotes"]) * float(self.config.target_notional_usd), 2
        )

        kill_path = Path(self.config.kill_switch_path)
        if kill_path.exists():
            status = "KILL_SWITCH_ACTIVE"
            allow = False
        elif net_pnl <= -abs(float(self.config.risk_max_drawdown_usd)):
            status = "CIRCUIT_BREAKER_TRIPPED"
            allow = False
        elif open_notional >= float(self.config.risk_max_total_notional_usd):
            status = "EXPOSURE_CAP_REACHED"
            allow = False
        else:
            status = "OK"
            allow = True

        return {
            "status": status,
            "allow_new_orders": allow,
            "net_pnl_usd": net_pnl,
            "open_notional_usd": open_notional,
            "max_drawdown_usd": float(self.config.risk_max_drawdown_usd),
            "max_total_notional_usd": float(self.config.risk_max_total_notional_usd),
        }
