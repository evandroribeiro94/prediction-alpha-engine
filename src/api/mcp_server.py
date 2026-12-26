"""MCP server exposing prediction market intelligence tools."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from src.config import EngineConfig
from src.engine.runner import run_single_scan_async
from src.engine.storage import AlphaStorage

mcp = MCPServer("prediction-alpha-engine")


@mcp.tool()
def get_live_opportunities(kind: str = "", limit: int = 20) -> dict[str, Any]:
    """Return active prediction market opportunities stored in SQLite."""
    cfg = EngineConfig()
    storage = AlphaStorage(cfg.db_path)
    items = storage.get_active_opportunities(kind=kind or None, limit=limit)
    return {"count": len(items), "opportunities": items}


@mcp.tool()
def get_window_analytics() -> dict[str, Any]:
    """Return empirical survival-window analytics and paper-trading summary."""
    cfg = EngineConfig()
    storage = AlphaStorage(cfg.db_path)
    return storage.get_summary_stats()


@mcp.tool()
async def trigger_fresh_scan() -> dict[str, Any]:
    """Trigger a live read-only scan across Polymarket and Kalshi."""
    cfg = EngineConfig()
    storage = AlphaStorage(cfg.db_path)
    return await run_single_scan_async(cfg, storage)
