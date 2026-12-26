"""SQLite WAL persistence for scans, windows, paper orders, and x402 anti-replay."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.models import Opportunity

_HAIRCUT_BY_KIND = {
    "binary_arb": 0.80,
    "negrisk_bundle": 0.70,
    "cross_venue": 0.75,
    "maker_spread": 0.50,
    "near_expiry_yield": 0.65,
}


class AlphaStorage:
    """Thread-safe SQLite WAL storage for empirical window tracking and telemetry."""

    def __init__(self, db_path: str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS scans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    poly_markets INTEGER NOT NULL,
                    kalshi_markets INTEGER NOT NULL,
                    opportunities_found INTEGER NOT NULL,
                    errors_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS opportunity_windows (
                    opp_key TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    venue TEXT NOT NULL,
                    title TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    cycles_seen INTEGER NOT NULL,
                    max_edge_bps REAL NOT NULL,
                    last_edge_bps REAL NOT NULL,
                    last_profit_usd REAL NOT NULL,
                    status TEXT NOT NULL,
                    details_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS paper_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    opp_key TEXT NOT NULL UNIQUE,
                    kind TEXT NOT NULL,
                    opened_at TEXT NOT NULL,
                    notional_usd REAL NOT NULL,
                    expected_edge_bps REAL NOT NULL,
                    simulated_pnl_usd REAL NOT NULL,
                    status TEXT NOT NULL,
                    notes TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS maker_paper_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    market_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    opened_at TEXT NOT NULL,
                    last_checked_at TEXT NOT NULL,
                    quote_bid REAL NOT NULL,
                    quote_ask REAL NOT NULL,
                    size_shares REAL NOT NULL,
                    bid_filled INTEGER NOT NULL DEFAULT 0,
                    ask_filled INTEGER NOT NULL DEFAULT 0,
                    realized_pnl_usd REAL NOT NULL DEFAULT 0.0,
                    unrealized_mtm_pnl_usd REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS api_revenue_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    path TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    payer TEXT NOT NULL,
                    amount_usdc REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS x402_nonces (
                    nonce_hash TEXT PRIMARY KEY,
                    payer TEXT NOT NULL,
                    used_at TEXT NOT NULL,
                    amount_usdc REAL NOT NULL
                );
                """
            )

    def record_scan(
        self,
        started_at: str,
        finished_at: str,
        poly_markets: int,
        kalshi_markets: int,
        opportunities_found: int,
        errors: list[str],
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO scans (
                    started_at, finished_at, poly_markets, kalshi_markets,
                    opportunities_found, errors_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    started_at,
                    finished_at,
                    poly_markets,
                    kalshi_markets,
                    opportunities_found,
                    json.dumps(errors),
                ),
            )
            return int(cur.lastrowid)

    def upsert_opportunities(self, cycle_ts: str, opps: list[Opportunity]) -> None:
        with self._connect() as conn:
            for opp in opps:
                row = conn.execute(
                    "SELECT cycles_seen, max_edge_bps FROM opportunity_windows WHERE opp_key = ?",
                    (opp.opp_key,),
                ).fetchone()
                details_str = json.dumps(opp.details)
                if row is None:
                    conn.execute(
                        """
                        INSERT INTO opportunity_windows (
                            opp_key, kind, venue, title, first_seen_at, last_seen_at,
                            cycles_seen, max_edge_bps, last_edge_bps, last_profit_usd,
                            status, details_json
                        ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, 'open', ?)
                        """,
                        (
                            opp.opp_key,
                            opp.kind,
                            opp.venue,
                            opp.title,
                            cycle_ts,
                            cycle_ts,
                            opp.expected_edge_bps,
                            opp.expected_edge_bps,
                            opp.expected_profit_usd,
                            details_str,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE opportunity_windows
                        SET last_seen_at = ?,
                            cycles_seen = ?,
                            max_edge_bps = ?,
                            last_edge_bps = ?,
                            last_profit_usd = ?,
                            status = 'open',
                            details_json = ?
                        WHERE opp_key = ?
                        """,
                        (
                            cycle_ts,
                            int(row["cycles_seen"]) + 1,
                            max(float(row["max_edge_bps"]), opp.expected_edge_bps),
                            opp.expected_edge_bps,
                            opp.expected_profit_usd,
                            details_str,
                            opp.opp_key,
                        ),
                    )

                haircut = _HAIRCUT_BY_KIND.get(opp.kind, 0.5)
                sim_pnl = round(opp.expected_profit_usd * haircut, 4)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO paper_trades (
                        opp_key, kind, opened_at, notional_usd,
                        expected_edge_bps, simulated_pnl_usd, status, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, 'simulated', ?)
                    """,
                    (
                        opp.opp_key,
                        opp.kind,
                        cycle_ts,
                        opp.notional_usd,
                        opp.expected_edge_bps,
                        sim_pnl,
                        f"conservative_haircut={haircut}",
                    ),
                )

    def close_stale_windows(self, active_keys: set[str]) -> int:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT opp_key FROM opportunity_windows WHERE status = 'open'"
            ).fetchall()
            to_close = [r["opp_key"] for r in rows if r["opp_key"] not in active_keys]
            if not to_close:
                return 0
            placeholders = ",".join("?" for _ in to_close)
            conn.execute(
                f"UPDATE opportunity_windows SET status = 'closed' WHERE opp_key IN ({placeholders})",
                to_close,
            )
            return len(to_close)

    def insert_maker_order(
        self,
        market_id: str,
        title: str,
        opened_at: str,
        quote_bid: float,
        quote_ask: float,
        size_shares: float,
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO maker_paper_orders (
                    market_id, title, opened_at, last_checked_at,
                    quote_bid, quote_ask, size_shares,
                    bid_filled, ask_filled, realized_pnl_usd, unrealized_mtm_pnl_usd, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0.0, 0.0, 'open')
                """,
                (market_id, title, opened_at, opened_at, quote_bid, quote_ask, size_shares),
            )
            return int(cur.lastrowid)

    def get_open_maker_orders(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM maker_paper_orders WHERE status = 'open'"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_recent_maker_orders(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM maker_paper_orders ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_maker_order(
        self,
        order_id: int,
        last_checked_at: str,
        bid_filled: bool,
        ask_filled: bool,
        realized_pnl_usd: float,
        unrealized_mtm_pnl_usd: float,
        status: str,
        quote_bid: float | None = None,
        quote_ask: float | None = None,
    ) -> None:
        with self._connect() as conn:
            if quote_bid is not None and quote_ask is not None:
                conn.execute(
                    """
                    UPDATE maker_paper_orders
                    SET last_checked_at = ?,
                        bid_filled = ?,
                        ask_filled = ?,
                        realized_pnl_usd = ?,
                        unrealized_mtm_pnl_usd = ?,
                        status = ?,
                        quote_bid = ?,
                        quote_ask = ?
                    WHERE id = ?
                    """,
                    (
                        last_checked_at,
                        int(bid_filled),
                        int(ask_filled),
                        realized_pnl_usd,
                        unrealized_mtm_pnl_usd,
                        status,
                        quote_bid,
                        quote_ask,
                        order_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE maker_paper_orders
                    SET last_checked_at = ?,
                        bid_filled = ?,
                        ask_filled = ?,
                        realized_pnl_usd = ?,
                        unrealized_mtm_pnl_usd = ?,
                        status = ?
                    WHERE id = ?
                    """,
                    (
                        last_checked_at,
                        int(bid_filled),
                        int(ask_filled),
                        realized_pnl_usd,
                        unrealized_mtm_pnl_usd,
                        status,
                        order_id,
                    ),
                )

    def get_maker_broker_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END) AS open_quotes,
                    SUM(CASE WHEN bid_filled = 1 THEN 1 ELSE 0 END) AS bid_fills,
                    SUM(CASE WHEN ask_filled = 1 THEN 1 ELSE 0 END) AS ask_fills,
                    SUM(CASE WHEN status = 'realized' THEN 1 ELSE 0 END) AS completed_round_trips,
                    SUM(CASE WHEN status = 'stopped_out' THEN 1 ELSE 0 END) AS stopped_out,
                    SUM(CASE WHEN status = 'expired' THEN 1 ELSE 0 END) AS expired,
                    COALESCE(SUM(realized_pnl_usd), 0.0) AS realized_pnl_usd,
                    COALESCE(SUM(CASE WHEN status = 'open' THEN unrealized_mtm_pnl_usd ELSE 0.0 END), 0.0) AS unrealized_mtm_pnl_usd
                FROM maker_paper_orders
                """
            ).fetchone()
        return {
            "open_quotes": int(row["open_quotes"] or 0),
            "bid_fills": int(row["bid_fills"] or 0),
            "ask_fills": int(row["ask_fills"] or 0),
            "completed_round_trips": int(row["completed_round_trips"] or 0),
            "stopped_out": int(row["stopped_out"] or 0),
            "expired": int(row["expired"] or 0),
            "realized_pnl_usd": round(float(row["realized_pnl_usd"] or 0.0), 4),
            "unrealized_mtm_pnl_usd": round(float(row["unrealized_mtm_pnl_usd"] or 0.0), 4),
        }

    def consume_x402_nonce(
        self, nonce_hash: str, payer: str, amount_usdc: float
    ) -> bool:
        """Persist nonce_hash atomically; return False if already seen (replay)."""
        used_at = datetime.now(timezone.utc).isoformat()
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO x402_nonces (nonce_hash, payer, used_at, amount_usdc)
                    VALUES (?, ?, ?, ?)
                    """,
                    (nonce_hash, payer, used_at, amount_usdc),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def record_api_event(
        self,
        path: str,
        status_code: int,
        payer: str,
        amount_usdc: float,
    ) -> None:
        ts = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO api_revenue_log (ts, path, status_code, payer, amount_usdc)
                VALUES (?, ?, ?, ?, ?)
                """,
                (ts, path, status_code, payer, amount_usdc),
            )

    def get_api_revenue_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN status_code = 402 THEN 1 ELSE 0 END) AS total_402_challenges,
                    SUM(CASE WHEN status_code = 402 AND payer = 'replay-blocked' THEN 1 ELSE 0 END) AS replays_blocked,
                    SUM(CASE WHEN status_code = 200 AND amount_usdc > 0 THEN 1 ELSE 0 END) AS paid_requests,
                    COALESCE(SUM(CASE WHEN status_code = 200 THEN amount_usdc ELSE 0.0 END), 0.0) AS total_usdc_logged
                FROM api_revenue_log
                """
            ).fetchone()
        return {
            "total_402_challenges": int(row["total_402_challenges"] or 0),
            "replays_blocked": int(row["replays_blocked"] or 0),
            "paid_requests": int(row["paid_requests"] or 0),
            "total_usdc_logged": round(float(row["total_usdc_logged"] or 0.0), 6),
        }

    def get_active_opportunities(
        self, kind: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if kind:
                rows = conn.execute(
                    """
                    SELECT * FROM opportunity_windows
                    WHERE status = 'open' AND kind = ?
                    ORDER BY last_edge_bps DESC
                    LIMIT ?
                    """,
                    (kind, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM opportunity_windows
                    WHERE status = 'open'
                    ORDER BY last_edge_bps DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["details"] = json.loads(item.pop("details_json", "{}"))
            results.append(item)
        return results

    def get_summary_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            scan_row = conn.execute(
                "SELECT COUNT(*) AS total_scans, COALESCE(MAX(poly_markets), 0) AS max_poly, COALESCE(MAX(kalshi_markets), 0) AS max_kalshi FROM scans"
            ).fetchone()
            win_rows = conn.execute(
                "SELECT kind, status, first_seen_at, last_seen_at, cycles_seen, max_edge_bps FROM opportunity_windows"
            ).fetchall()
            paper_row = conn.execute(
                "SELECT COUNT(*) AS count, COALESCE(SUM(simulated_pnl_usd), 0.0) AS total_pnl FROM paper_trades"
            ).fetchone()

        by_kind: dict[str, int] = {}
        durations: list[float] = []
        multi_cycle = 0
        open_count = 0
        for r in win_rows:
            k = str(r["kind"])
            by_kind[k] = by_kind.get(k, 0) + 1
            if r["status"] == "open":
                open_count += 1
            if int(r["cycles_seen"]) > 1:
                multi_cycle += 1
            try:
                t0 = datetime.fromisoformat(str(r["first_seen_at"]))
                t1 = datetime.fromisoformat(str(r["last_seen_at"]))
                durations.append(max(0.0, (t1 - t0).total_seconds()))
            except ValueError:
                pass

        avg_window = round(sum(durations) / len(durations), 2) if durations else 0.0
        return {
            "total_scans": int(scan_row["total_scans"]),
            "max_poly_markets": int(scan_row["max_poly"]),
            "max_kalshi_markets": int(scan_row["max_kalshi"]),
            "total_windows": len(win_rows),
            "open_windows": open_count,
            "multi_cycle_windows": multi_cycle,
            "avg_window_seconds": avg_window,
            "windows_by_kind": by_kind,
            "paper_trades_count": int(paper_row["count"]),
            "paper_simulated_pnl_usd": round(float(paper_row["total_pnl"]), 4),
            "maker_broker": self.get_maker_broker_stats(),
            "api_revenue": self.get_api_revenue_stats(),
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
