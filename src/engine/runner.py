"""Engine orchestration: non-blocking live scan, multi-cycle monitor, risk manager, and reports."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from src.config import EngineConfig
from src.detectors.binary_arb import detect_binary_arbs
from src.detectors.cross_venue import detect_cross_venue_arbs
from src.detectors.maker_spread import detect_maker_spreads
from src.detectors.near_expiry_yield import detect_near_expiry_yields
from src.detectors.negrisk_bundle import detect_negrisk_bundles
from src.engine.paper_broker import MakerPaperBroker
from src.engine.risk import RiskManager
from src.engine.storage import AlphaStorage
from src.feeds.kalshi import fetch_kalshi_snapshots
from src.feeds.polymarket import fetch_polymarket_snapshots
from src.models import MarketSnapshot, Opportunity


def _process_cycle_sync(
    config: EngineConfig,
    storage: AlphaStorage,
    started_at: str,
    poly_snaps: list[MarketSnapshot],
    kalshi_snaps: list[MarketSnapshot],
    errors: list[str],
) -> dict[str, Any]:
    """Run detectors, SQLite writes, broker sync, and report generation off the event loop."""
    maker_opps = detect_maker_spreads(
        poly_snaps,
        notional_usd=config.target_notional_usd,
        min_spread_bps=config.min_maker_spread_bps,
        max_spread_bps=config.max_maker_spread_bps,
        min_volume_24h=config.min_maker_volume_24h,
    )
    all_opps: list[Opportunity] = []
    all_opps.extend(
        detect_binary_arbs(
            poly_snaps,
            notional_usd=config.target_notional_usd,
            taker_fee_bps=config.polymarket_taker_fee_bps,
        )
    )
    all_opps.extend(
        detect_negrisk_bundles(
            poly_snaps,
            notional_usd=config.target_notional_usd,
            taker_fee_bps=config.polymarket_taker_fee_bps,
        )
    )
    all_opps.extend(maker_opps)
    all_opps.extend(
        detect_cross_venue_arbs(
            poly_snaps,
            kalshi_snaps,
            notional_usd=config.target_notional_usd,
            poly_fee_bps=config.polymarket_taker_fee_bps,
            kalshi_fee_bps=config.kalshi_taker_fee_bps,
        )
    )
    all_opps.extend(
        detect_near_expiry_yields(
            poly_snaps,
            notional_usd=config.target_notional_usd,
            taker_fee_bps=config.polymarket_taker_fee_bps,
            min_hours=config.near_expiry_min_hours,
            max_days=config.near_expiry_max_days,
            min_price=config.near_expiry_min_price,
            max_price=config.near_expiry_max_price,
            min_apr_pct=config.near_expiry_min_apr_pct,
            min_volume_24h=config.min_maker_volume_24h,
        )
    )

    finished_at = datetime.now(timezone.utc).isoformat()
    storage.record_scan(
        started_at=started_at,
        finished_at=finished_at,
        poly_markets=len(poly_snaps),
        kalshi_markets=len(kalshi_snaps),
        opportunities_found=len(all_opps),
        errors=errors,
    )
    storage.upsert_opportunities(finished_at, all_opps)
    closed_count = storage.close_stale_windows({o.opp_key for o in all_opps})

    risk_manager = RiskManager(config, storage)
    broker = MakerPaperBroker(
        storage,
        max_open_quotes=config.maker_max_open_quotes,
        stop_loss_usd=config.maker_stop_loss_usd,
        max_shares=config.maker_max_shares,
        max_age_minutes=config.maker_max_age_minutes,
        risk_manager=risk_manager,
    )
    broker.sync_cycle(
        cycle_ts=finished_at,
        snapshots=poly_snaps,
        maker_opps=maker_opps,
        notional_usd=config.target_notional_usd,
    )

    risk_status = risk_manager.evaluate()
    stats = storage.get_summary_stats()
    active = storage.get_active_opportunities(limit=25)
    report = {
        "cycle_finished_at": finished_at,
        "poly_markets_scanned": len(poly_snaps),
        "kalshi_markets_scanned": len(kalshi_snaps),
        "opportunities_found_this_cycle": len(all_opps),
        "windows_closed_this_cycle": closed_count,
        "errors_count": len(errors),
        "errors_sample": errors[:10],
        "risk_status": risk_status,
        "summary_stats": stats,
        "top_active_opportunities": active[:10],
    }
    _write_reports(storage.db_path.parent, report)
    return report


async def run_single_scan_async(
    config: EngineConfig,
    storage: AlphaStorage,
) -> dict[str, Any]:
    """Execute one full read-only scan across Polymarket and Kalshi without blocking HTTP."""
    started_at = datetime.now(timezone.utc).isoformat()
    timeout = httpx.Timeout(config.http_timeout_seconds)
    headers = {"User-Agent": "prediction-alpha-engine/2.2 (read-only-research)"}

    async with httpx.AsyncClient(timeout=timeout, headers=headers) as client:
        (poly_snaps, poly_errs), (kalshi_snaps, kalshi_errs) = await asyncio.gather(
            fetch_polymarket_snapshots(
                client,
                market_pages=config.polymarket_market_pages,
                event_pages=config.polymarket_event_pages,
                max_books=config.polymarket_max_books,
            ),
            fetch_kalshi_snapshots(
                client,
                max_pages=config.kalshi_max_pages,
            ),
        )

    errors = poly_errs + kalshi_errs
    return await asyncio.to_thread(
        _process_cycle_sync,
        config,
        storage,
        started_at,
        poly_snaps,
        kalshi_snaps,
        errors,
    )


def run_single_scan(config: EngineConfig, storage: AlphaStorage) -> dict[str, Any]:
    return asyncio.run(run_single_scan_async(config, storage))


async def run_monitor_async(
    config: EngineConfig,
    storage: AlphaStorage,
    cycles: int = 2,
    interval_seconds: float = 5.0,
) -> dict[str, Any]:
    """Run sequential scan cycles to measure opportunity survival windows."""
    last_report: dict[str, Any] = {}
    cycle_idx = 0
    while cycles == 0 or cycle_idx < cycles:
        cycle_idx += 1
        last_report = await run_single_scan_async(config, storage)
        if cycles != 0 and cycle_idx >= cycles:
            break
        await asyncio.sleep(interval_seconds)
    return last_report


def run_monitor(
    config: EngineConfig,
    storage: AlphaStorage,
    cycles: int = 2,
    interval_seconds: float = 5.0,
) -> dict[str, Any]:
    return asyncio.run(
        run_monitor_async(
            config,
            storage,
            cycles=cycles,
            interval_seconds=interval_seconds,
        )
    )


def _write_reports(data_dir: Path, report: dict[str, Any]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "live_report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    stats = report["summary_stats"]
    mb = stats["maker_broker"]
    rev = stats["api_revenue"]
    risk = report["risk_status"]
    lines = [
        "# Prediction Alpha Engine v2.2 — Live Status (Read-Only / Paper)",
        "",
        f"- **Updated:** {report['cycle_finished_at']}",
        f"- **Risk Status:** {risk['status']} | allow_new_orders={risk['allow_new_orders']} | net_pnl=${risk['net_pnl_usd']} | open_notional=${risk['open_notional_usd']}",
        f"- **Polymarket markets scanned:** {report['poly_markets_scanned']}",
        f"- **Kalshi markets scanned:** {report['kalshi_markets_scanned']}",
        f"- **Opportunities this cycle:** {report['opportunities_found_this_cycle']}",
        f"- **Total scans:** {stats['total_scans']}",
        f"- **Open windows:** {stats['open_windows']} / {stats['total_windows']} total",
        f"- **Multi-cycle windows:** {stats['multi_cycle_windows']}",
        f"- **Avg window duration (s):** {stats['avg_window_seconds']}",
        f"- **Windows by kind:** {json.dumps(stats['windows_by_kind'])}",
        f"- **Paper trades (conservative haircut):** {stats['paper_trades_count']} | Simulated PnL: ${stats['paper_simulated_pnl_usd']}",
        f"- **Maker Paper Broker (strict trade-through):** open_quotes={mb['open_quotes']} | bid_fills={mb['bid_fills']} | ask_fills={mb['ask_fills']} | round_trips={mb['completed_round_trips']} | stopped_out={mb['stopped_out']} | expired={mb['expired']} | realized=${mb['realized_pnl_usd']} | unrealized_mtm=${mb['unrealized_mtm_pnl_usd']}",
        f"- **x402 API Revenue:** challenges_402={rev['total_402_challenges']} | replays_blocked={rev['replays_blocked']} | paid_requests={rev['paid_requests']} | logged_usdc=${rev['total_usdc_logged']}",
        f"- **Feed errors this cycle:** {report['errors_count']}",
        "",
        "## Top Active Opportunities",
    ]
    if not report["top_active_opportunities"]:
        lines.append("- None detected in this cycle.")
    else:
        for item in report["top_active_opportunities"]:
            lines.append(
                f"- `[{item['kind']}]` {item['title'][:80]} | edge={item['last_edge_bps']} bps | est_profit=${item['last_profit_usd']} | cycles={item['cycles_seen']}"
            )
    (data_dir / "STATUS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
