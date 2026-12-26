"""Engine configuration loaded from environment variables or defaults."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class EngineConfig(BaseSettings):
    """Configuration for feeds, detectors, risk controls, storage, and x402 paywall."""

    model_config = SettingsConfigDict(env_prefix="ALPHA_", extra="ignore")

    db_path: str = "data/alpha_engine.db"
    polymarket_market_pages: int = 3
    polymarket_event_pages: int = 2
    polymarket_max_books: int = 120
    kalshi_max_pages: int = 3
    target_notional_usd: float = 100.0
    polymarket_taker_fee_bps: float = 100.0
    kalshi_taker_fee_bps: float = 150.0
    min_maker_volume_24h: float = 2000.0
    min_maker_spread_bps: float = 300.0
    max_maker_spread_bps: float = 2500.0
    near_expiry_min_hours: float = 2.0
    near_expiry_max_days: float = 14.0
    near_expiry_min_price: float = 0.92
    near_expiry_max_price: float = 0.988
    near_expiry_min_apr_pct: float = 40.0
    http_timeout_seconds: float = 12.0

    # Maker Paper Broker & Risk Controls
    maker_max_open_quotes: int = 20
    maker_stop_loss_usd: float = 8.0
    maker_max_shares: float = 100.0
    maker_max_age_minutes: float = 60.0
    risk_max_total_notional_usd: float = 2000.0
    risk_max_drawdown_usd: float = 50.0
    kill_switch_path: str = "data/KILL_SWITCH"
    api_rate_limit_per_min: int = 60
    monitor_interval_seconds: float = 20.0

    # x402 (HTTP 402 Payment Required) settings - no private keys ever stored
    x402_enforce: bool = False
    x402_production_fail_closed: bool = False
    x402_price_usdc: str = "0.005"
    x402_pay_to: str = "0xc0631209FB3d3B718d8842BC987320e6CBF7F664"
    x402_network: str = "eip155:8453"
    x402_asset: str = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
    x402_base_rpc_url: str = "https://mainnet.base.org"
    x402_verifier_token: str = ""
    x402_facilitator_url: str = ""
    x402_facilitator_auth: str = ""
    public_base_url: str = ""
