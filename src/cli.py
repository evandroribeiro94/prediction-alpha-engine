"""Command-line interface for scanning, monitoring, x402 API, MCP, and unified run-all."""

from __future__ import annotations

import argparse
import json

import uvicorn

from src.api.mcp_server import mcp
from src.api.server import create_app
from src.config import EngineConfig
from src.engine.runner import run_monitor, run_single_scan
from src.engine.storage import AlphaStorage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prediction-alpha-engine")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("scan", help="Run one read-only scan across Polymarket and Kalshi")

    mon = sub.add_parser("monitor", help="Run sequential scans to measure window duration")
    mon.add_argument("--cycles", type=int, default=2, help="Number of cycles (0 = infinite)")
    mon.add_argument("--interval", type=float, default=5.0, help="Seconds between cycles")

    srv = sub.add_parser("serve", help="Start FastAPI server with optional x402 paywall")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8402)
    srv.add_argument("--enforce-x402", action="store_true")

    rall = sub.add_parser("run-all", help="Start FastAPI + Dashboard + background scanner together")
    rall.add_argument("--host", default="127.0.0.1")
    rall.add_argument("--port", type=int, default=8402)
    rall.add_argument("--interval", type=float, default=20.0)
    rall.add_argument("--enforce-x402", action="store_true")

    sub.add_parser("mcp", help="Run MCP server over stdio")

    args = parser.parse_args(argv)
    cfg = EngineConfig()

    if args.command == "scan":
        storage = AlphaStorage(cfg.db_path)
        report = run_single_scan(cfg, storage)
        print(json.dumps(report, indent=2))
        return 0

    if args.command == "monitor":
        storage = AlphaStorage(cfg.db_path)
        report = run_monitor(cfg, storage, cycles=args.cycles, interval_seconds=args.interval)
        print(json.dumps(report, indent=2))
        return 0

    if args.command == "serve":
        if args.enforce_x402:
            cfg.x402_enforce = True
        app = create_app(cfg)
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.command == "run-all":
        cfg.monitor_interval_seconds = args.interval
        if args.enforce_x402:
            cfg.x402_enforce = True
        app = create_app(cfg, enable_background_monitor=True)
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.command == "mcp":
        mcp.run()
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
