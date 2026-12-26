"""FastAPI server v2.2: 3 paid x402 tiers, Bazaar discovery, remote POST /mcp, and dashboard."""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Header, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from src.api.x402 import build_payment_requirements, usdc_atomic_amount, verify_x402_payment
from src.config import EngineConfig
from src.engine.risk import RiskManager
from src.engine.runner import run_single_scan_async
from src.engine.storage import AlphaStorage
from src.feeds.polymarket_movers import fetch_polymarket_movers
from src.feeds.token_audit import audit_evm_token


def _public_base(request: Request, cfg: EngineConfig) -> str:
    if cfg.public_base_url:
        return cfg.public_base_url.rstrip("/")
    return str(request.base_url).rstrip("/")


def _pick_payment_header(
    x_payment: str | None, payment_signature: str | None
) -> str | None:
    return x_payment or payment_signature


def _x402_challenge_response(
    request: Request,
    cfg: EngineConfig,
    reason: str = "Payment Required",
    price_usdc: str | None = None,
    description: str | None = None,
    method: str = "GET",
    output_example: dict[str, Any] | None = None,
) -> JSONResponse:
    resource_url = f"{_public_base(request, cfg)}{request.url.path}"
    challenge = {
        "x402Version": 1,
        "error": reason,
        "accepts": [
            build_payment_requirements(
                resource_url,
                cfg,
                x402_version=1,
                price_usdc=price_usdc,
                description=description,
                method=method,
                output_example=output_example,
            )
        ],
    }
    return JSONResponse(
        status_code=402,
        content=challenge,
        headers={
            "X-PAYMENT-REQUIRED": "x402",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Expose-Headers": "X-PAYMENT-REQUIRED",
        },
    )


_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Prediction Alpha Engine v2.2 — Live Telemetry</title>
<style>
  body { font-family: system-ui, -apple-system, sans-serif; background: #0b0f17; color: #e5e7eb; margin: 0; padding: 24px; }
  h1 { margin: 0 0 6px; font-size: 1.4rem; color: #60a5fa; }
  h2 { font-size: 1rem; color: #93c5fd; margin: 22px 0 10px; }
  .sub { color: #9ca3af; font-size: 0.85rem; margin-bottom: 18px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; margin-bottom: 18px; }
  .card { background: #131a26; border: 1px solid #1f2937; border-radius: 8px; padding: 14px; }
  .label { font-size: 0.74rem; color: #9ca3af; text-transform: uppercase; letter-spacing: 0.04em; }
  .val { font-size: 1.25rem; font-weight: 700; margin-top: 6px; color: #f9fafb; }
  table { width: 100%; border-collapse: collapse; background: #131a26; border: 1px solid #1f2937; border-radius: 8px; overflow: hidden; margin-bottom: 16px; }
  th, td { text-align: left; padding: 9px 12px; border-bottom: 1px solid #1f2937; font-size: 0.84rem; }
  th { color: #93c5fd; background: #0f1622; }
  .badge { padding: 2px 7px; border-radius: 4px; background: #1e3a8a; color: #bfdbfe; font-size: 0.74rem; }
  code { background: #1f2937; padding: 2px 6px; border-radius: 4px; font-size: 0.8rem; }
</style>
</head>
<body>
  <h1>Prediction Alpha Engine v2.4 (Read-Only / Paper + x402 + Remote MCP)</h1>
  <div class="sub" id="updated">Loading telemetry...</div>
  <div class="grid" id="cards"></div>
  <h2>Top 3 Polymarket 24h Movers (Live Free Demo)</h2>
  <table>
    <thead><tr><th>Market</th><th>Last Price</th><th>24h Shift</th><th>1h Shift</th><th>24h Volume</th></tr></thead>
    <tbody id="movers"><tr><td colspan="5">Loading...</td></tr></tbody>
  </table>
  <h2>Active Opportunity Windows (Toxic Sports Filtered)</h2>
  <table>
    <thead><tr><th>Kind</th><th>Title</th><th>Edge (bps)</th><th>Est. Profit</th><th>Cycles</th></tr></thead>
    <tbody id="rows"><tr><td colspan="5">Loading...</td></tr></tbody>
  </table>
  <h2>Maker Paper Broker Orders (Strict Trade-Through)</h2>
  <table>
    <thead><tr><th>Market</th><th>Quote Bid / Ask</th><th>Fills (B / A)</th><th>Realized / MTM</th><th>Status</th></tr></thead>
    <tbody id="orders"><tr><td colspan="5">Loading...</td></tr></tbody>
  </table>
  <h2>x402 Paid API Tiers & Remote MCP</h2>
  <table>
    <thead><tr><th>Endpoint</th><th>Price (USDC)</th><th>Description</th></tr></thead>
    <tbody>
      <tr><td><code>GET v1/opportunities</code></td><td>$0.005</td><td>All active Polymarket/Kalshi opportunities + window metadata</td></tr>
      <tr><td><code>GET v1/polymarket/movers</code></td><td>$0.005</td><td>Top 1h &amp; 24h Polymarket probability movers ranked by volatility</td></tr>
      <tr><td><code>GET v1/token-audit</code></td><td>$0.005</td><td>Live EVM token honeypot, tax &amp; DEX liquidity audit (GoPlus + DexScreener)</td></tr>
      <tr><td><code>GET v1/market-intelligence</code></td><td>$0.010</td><td>Curated bundle: carry APR, safe maker spreads, cross-venue, risk</td></tr>
      <tr><td><code>GET v1/alerts/high-conviction</code></td><td>$0.020</td><td>Multi-cycle confirmed signals (cycles_seen &gt;= 2)</td></tr>
      <tr><td><code>POST v1/scan</code></td><td>$0.005</td><td>On-demand live Polymarket + Kalshi scan</td></tr>
      <tr><td><code>POST mcp</code></td><td>Free Discovery</td><td>Remote JSON-RPC 2.0 MCP endpoint for AI agents (<code>https://github.com/evandroribeiro94/prediction-alpha-engine</code>)</td></tr>
    </tbody>
  </table>
<script>
async function refresh() {
  try {
    const [statsRes, prevRes, healthRes, moversRes] = await Promise.all([
      fetch('v1/stats'), fetch('v1/public-preview'), fetch('health'), fetch('v1/demo/movers')
    ]);
    const stats = await statsRes.json();
    const prev = await prevRes.json();
    const health = await healthRes.json();
    const movers = await moversRes.json();
    document.getElementById('updated').textContent =
      'Updated: ' + stats.generated_at + ' | API: ' + (health.service_health || 'OK') + ' | Paper Broker: ' + health.paper_broker_risk + ' | PayTo: ' + health.pay_to;
    const mb = stats.maker_broker || {};
    const rev = stats.api_revenue || {};
    const cards = [
      ['API Service Health', health.service_health || 'OK'],
      ['Markets (Poly / Kalshi)', stats.max_poly_markets + ' / ' + stats.max_kalshi_markets],
      ['Open / Multi-Cycle Windows', stats.open_windows + ' / ' + stats.multi_cycle_windows],
      ['Avg Window (s)', stats.avg_window_seconds],
      ['Paper Broker Risk', health.paper_broker_risk || health.risk_status],
      ['Maker PnL (Real / MTM)', '$' + (mb.realized_pnl_usd || 0) + ' / $' + (mb.unrealized_mtm_pnl_usd || 0)],
      ['x402 (402s / Paid / USDC)', (rev.total_402_challenges || 0) + ' / ' + (rev.paid_requests || 0) + ' / $' + (rev.total_usdc_logged || 0)]
    ];
    document.getElementById('cards').innerHTML = cards.map(([l, v]) =>
      `<div class="card"><div class="label">${l}</div><div class="val">${v}</div></div>`
    ).join('');
    const mlist = movers.top_24h_movers || [];
    document.getElementById('movers').innerHTML = mlist.length
      ? mlist.map(m => `<tr><td>${m.question}</td><td>${m.last_price}</td><td>${(m.one_day_change * 100).toFixed(2)}%</td><td>${(m.one_hour_change * 100).toFixed(2)}%</td><td>$${Math.round(m.volume_24h).toLocaleString()}</td></tr>`).join('')
      : '<tr><td colspan="5">Loading movers...</td></tr>';
    const opps = prev.preview || [];
    document.getElementById('rows').innerHTML = opps.length
      ? opps.map(o => `<tr><td><span class="badge">${o.kind}</span></td><td>${o.title}</td><td>${o.last_edge_bps}</td><td>$${o.last_profit_usd}</td><td>${o.cycles_seen}</td></tr>`).join('')
      : '<tr><td colspan="5">No open windows in latest cycle.</td></tr>';
    const ords = prev.maker_orders_preview || [];
    document.getElementById('orders').innerHTML = ords.length
      ? ords.map(m => `<tr><td>${m.title}</td><td>${m.quote_bid} / ${m.quote_ask}</td><td>${m.bid_filled} / ${m.ask_filled}</td><td>$${m.realized_pnl_usd} / $${m.unrealized_mtm_pnl_usd}</td><td><span class="badge">${m.status}</span></td></tr>`).join('')
      : '<tr><td colspan="5">No maker orders yet.</td></tr>';
  } catch (e) {
    document.getElementById('updated').textContent = 'Error refreshing telemetry: ' + e;
  }
}
refresh();
setInterval(refresh, 10000);
</script>
</body>
</html>"""


def create_app(
    config: EngineConfig | None = None,
    enable_background_monitor: bool = False,
    facilitator_http_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    cfg = config or EngineConfig()
    storage = AlphaStorage(cfg.db_path)
    risk_manager = RiskManager(cfg, storage)
    rate_buckets: dict[str, deque[float]] = defaultdict(deque)
    movers_cache: dict[str, Any] = {"ts": 0.0, "data": None}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        stop_event = asyncio.Event()
        task: asyncio.Task[None] | None = None

        async def _bg_loop() -> None:
            while not stop_event.is_set():
                try:
                    await run_single_scan_async(cfg, storage)
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(
                        stop_event.wait(), timeout=cfg.monitor_interval_seconds
                    )
                except asyncio.TimeoutError:
                    continue

        if enable_background_monitor:
            task = asyncio.create_task(_bg_loop())
        try:
            yield
        finally:
            stop_event.set()
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    app = FastAPI(
        title="Prediction Alpha Engine (x402 + MCP)",
        version="2.4.0",
        lifespan=lifespan,
    )

    def _build_manifest(base: str) -> dict[str, Any]:
        return {
            "x402Version": 1,
            "name": "Prediction Alpha Engine",
            "version": "2.4.0",
            "network": cfg.x402_network,
            "asset": cfg.x402_asset,
            "payTo": cfg.x402_pay_to,
            "priceUsdc": cfg.x402_price_usdc,
            "maxAmountRequired": usdc_atomic_amount(cfg.x402_price_usdc),
            "acceptedModes": ["eip3009-facilitator", "base-usdc-txhash"],
            "facilitatorUrl": cfg.x402_facilitator_url or None,
            "baseRpc": cfg.x402_base_rpc_url,
            "mcpEndpoint": f"{base}/mcp",
            "githubRepo": "https://github.com/evandroribeiro94/prediction-alpha-engine",
            "resources": [
                {
                    "method": "GET",
                    "url": f"{base}/v1/opportunities",
                    "priceUsdc": cfg.x402_price_usdc,
                    "maxAmountRequired": usdc_atomic_amount(cfg.x402_price_usdc),
                    "description": "Active prediction market opportunities with window metadata",
                },
                {
                    "method": "GET",
                    "url": f"{base}/v1/polymarket/movers",
                    "priceUsdc": cfg.x402_price_usdc,
                    "maxAmountRequired": usdc_atomic_amount(cfg.x402_price_usdc),
                    "description": "Top 1h & 24h Polymarket probability movers ranked by volatility",
                },
                {
                    "method": "GET",
                    "url": f"{base}/v1/token-audit",
                    "priceUsdc": cfg.x402_price_usdc,
                    "maxAmountRequired": usdc_atomic_amount(cfg.x402_price_usdc),
                    "description": "Live EVM token honeypot, tax, and DEX liquidity audit (GoPlus + DexScreener)",
                },
                {
                    "method": "GET",
                    "url": f"{base}/v1/market-intelligence",
                    "priceUsdc": "0.01",
                    "maxAmountRequired": usdc_atomic_amount("0.01"),
                    "description": "Curated bundle: carry APR, safe maker spreads, cross-venue, risk",
                },
                {
                    "method": "GET",
                    "url": f"{base}/v1/alerts/high-conviction",
                    "priceUsdc": "0.02",
                    "maxAmountRequired": usdc_atomic_amount("0.02"),
                    "description": "Multi-cycle confirmed opportunities (cycles_seen >= 2)",
                },
                {
                    "method": "POST",
                    "url": f"{base}/v1/scan",
                    "priceUsdc": cfg.x402_price_usdc,
                    "maxAmountRequired": usdc_atomic_amount(cfg.x402_price_usdc),
                    "description": "Trigger live Polymarket + Kalshi scan",
                },
            ],
        }

    @app.middleware("http")
    async def security_and_rate_limit(request: Request, call_next: Any) -> Any:
        if request.url.path.startswith("/v1/") and cfg.api_rate_limit_per_min > 0:
            client_ip = request.client.host if request.client else "unknown"
            now = time.monotonic()
            bucket = rate_buckets[client_ip]
            while bucket and now - bucket[0] > 60.0:
                bucket.popleft()
            if len(bucket) >= cfg.api_rate_limit_per_min:
                return JSONResponse(
                    status_code=429,
                    content={"error": "Rate limit exceeded"},
                    headers={"Retry-After": "60"},
                )
            bucket.append(now)

        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/v1/") or request.url.path.startswith("/.well-known/x402"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Access-Control-Expose-Headers"] = "X-PAYMENT-REQUIRED"
        return response

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> HTMLResponse:
        return HTMLResponse(content=_DASHBOARD_HTML)

    @app.get("/health")
    def health() -> dict[str, Any]:
        risk = risk_manager.evaluate()
        return {
            "status": "ok",
            "service_health": "OK",
            "version": "2.4.0",
            "x402_enforce": cfg.x402_enforce,
            "x402_fail_closed": cfg.x402_production_fail_closed,
            "facilitator_configured": bool(cfg.x402_facilitator_url),
            "pay_to": cfg.x402_pay_to,
            "background_monitor": enable_background_monitor,
            "paper_broker_risk": risk["status"],
            "risk_status": risk["status"],
            "db_path": cfg.db_path,
        }

    @app.get("/llms.txt", response_class=PlainTextResponse)
    def llms_txt(request: Request) -> PlainTextResponse:
        base = _public_base(request, cfg)
        text = (
            "# Prediction Alpha Engine v2.4\n"
            "> Read-only & empirical paper-trading intelligence for Polymarket CLOB and Kalshi V2.\n\n"
            "## Free Discovery & Remote MCP\n"
            f"- GET {base}/health : API service health, payTo, fail-closed & paper broker status\n"
            f"- GET {base}/v1/stats : Aggregated scan, window-duration, and maker-broker stats\n"
            f"- GET {base}/v1/demo/movers : Free top 3 Polymarket 24h movers demo\n"
            f"- GET {base}/v1/public-preview : Top 5 redacted opportunities and maker orders\n"
            f"- GET {base}/.well-known/x402 : Machine-readable x402 Bazaar payment manifest\n"
            f"- POST {base}/mcp : Remote JSON-RPC 2.0 MCP server (initialize, tools/list, tools/call)\n\n"
            "## Paid x402 Endpoints (Base USDC)\n"
            f"- GET {base}/v1/opportunities : Active opportunities ({cfg.x402_price_usdc} USDC on {cfg.x402_network})\n"
            f"- GET {base}/v1/polymarket/movers : Top 1h/24h Polymarket probability movers ({cfg.x402_price_usdc} USDC)\n"
            f"- GET {base}/v1/token-audit?chain=base&address=0x... : Live EVM token audit ({cfg.x402_price_usdc} USDC)\n"
            f"- GET {base}/v1/market-intelligence : Curated carry/spread/cross-venue bundle (0.01 USDC)\n"
            f"- GET {base}/v1/alerts/high-conviction : Multi-cycle confirmed alerts (0.02 USDC)\n"
            f"- POST {base}/v1/scan : Trigger live Polymarket+Kalshi scan ({cfg.x402_price_usdc} USDC)\n"
        )
        return PlainTextResponse(content=text)

    @app.get("/.well-known/x402")
    @app.get("/.well-known/x402.json")
    def x402_manifest(request: Request) -> dict[str, Any]:
        return _build_manifest(_public_base(request, cfg))

    @app.get("/v1/stats")
    def get_stats() -> dict[str, Any]:
        stats = storage.get_summary_stats()
        stats["risk_status"] = risk_manager.evaluate()
        return stats

    @app.get("/v1/public-preview")
    def get_public_preview() -> dict[str, Any]:
        items = storage.get_active_opportunities(limit=5)
        redacted = [
            {
                "kind": it["kind"],
                "venue": it["venue"],
                "title": it["title"],
                "last_edge_bps": it["last_edge_bps"],
                "last_profit_usd": it["last_profit_usd"],
                "cycles_seen": it["cycles_seen"],
            }
            for it in items
        ]
        orders = [
            {
                "title": o["title"][:60],
                "quote_bid": o["quote_bid"],
                "quote_ask": o["quote_ask"],
                "bid_filled": o["bid_filled"],
                "ask_filled": o["ask_filled"],
                "realized_pnl_usd": o["realized_pnl_usd"],
                "unrealized_mtm_pnl_usd": o["unrealized_mtm_pnl_usd"],
                "status": o["status"],
            }
            for o in storage.get_recent_maker_orders(limit=5)
        ]
        return {
            "count": len(redacted),
            "preview": redacted,
            "maker_orders_preview": orders,
        }

    async def _gate_x402(
        request: Request,
        path: str,
        x_payment: str | None,
        payment_signature: str | None,
        price_usdc: str | None = None,
        description: str | None = None,
        method: str = "GET",
    ) -> JSONResponse | None:
        if not cfg.x402_enforce:
            storage.record_api_event(path, 200, "free-mode", 0.0)
            return None
        raw_payment = _pick_payment_header(x_payment, payment_signature)
        resource_url = f"{_public_base(request, cfg)}{request.url.path}"
        ok, payer, amount, reason = await verify_x402_payment(
            raw_payment,
            resource_url,
            cfg,
            storage,
            facilitator_http_client,
            price_usdc=price_usdc,
        )
        if not ok:
            storage.record_api_event(path, 402, payer, 0.0)
            err_msg = (
                "Payment replay detected"
                if reason == "replay_detected"
                else f"Payment Required ({reason})"
            )
            return _x402_challenge_response(
                request,
                cfg,
                reason=err_msg,
                price_usdc=price_usdc,
                description=description,
                method=method,
            )
        storage.record_api_event(path, 200, payer, amount)
        return None

    @app.get("/v1/opportunities")
    async def get_opportunities(
        request: Request,
        kind: str | None = Query(default=None),
        limit: int = Query(default=25, ge=1, le=200),
        x_payment: str | None = Header(default=None, alias="X-PAYMENT"),
        payment_signature: str | None = Header(default=None, alias="PAYMENT-SIGNATURE"),
    ) -> JSONResponse:
        denied = await _gate_x402(
            request,
            "/v1/opportunities",
            x_payment,
            payment_signature,
            price_usdc=cfg.x402_price_usdc,
            description="Active prediction market opportunities with window metadata",
        )
        if denied is not None:
            return denied

        items = storage.get_active_opportunities(kind=kind, limit=limit)
        return JSONResponse(
            status_code=200,
            content={
                "count": len(items),
                "opportunities": items,
                "stats": storage.get_summary_stats(),
            },
        )

    @app.get("/v1/market-intelligence")
    async def get_market_intelligence(
        request: Request,
        x_payment: str | None = Header(default=None, alias="X-PAYMENT"),
        payment_signature: str | None = Header(default=None, alias="PAYMENT-SIGNATURE"),
    ) -> JSONResponse:
        denied = await _gate_x402(
            request,
            "/v1/market-intelligence",
            x_payment,
            payment_signature,
            price_usdc="0.01",
            description="Curated bundle: carry APR, safe maker spreads, cross-venue, risk",
        )
        if denied is not None:
            return denied

        all_active = storage.get_active_opportunities(limit=100)
        return JSONResponse(
            status_code=200,
            content={
                "top_carry_apr": [o for o in all_active if o["kind"] == "near_expiry_yield"][:10],
                "top_safe_maker_spreads": [o for o in all_active if o["kind"] == "maker_spread"][:15],
                "cross_venue_opportunities": [o for o in all_active if o["kind"] == "cross_venue"][:10],
                "risk_status": risk_manager.evaluate(),
                "window_analytics": storage.get_summary_stats(),
            },
        )

    @app.get("/v1/alerts/high-conviction")
    async def get_high_conviction_alerts(
        request: Request,
        x_payment: str | None = Header(default=None, alias="X-PAYMENT"),
        payment_signature: str | None = Header(default=None, alias="PAYMENT-SIGNATURE"),
    ) -> JSONResponse:
        denied = await _gate_x402(
            request,
            "/v1/alerts/high-conviction",
            x_payment,
            payment_signature,
            price_usdc="0.02",
            description="Multi-cycle confirmed alerts (cycles_seen >= 2)",
        )
        if denied is not None:
            return denied

        all_active = storage.get_active_opportunities(limit=100)
        confirmed = [o for o in all_active if int(o.get("cycles_seen", 0)) >= 2]
        confirmed.sort(key=lambda o: float(o.get("last_edge_bps", 0.0)), reverse=True)
        return JSONResponse(
            status_code=200,
            content={
                "count": len(confirmed),
                "alerts": confirmed[:25],
                "risk_status": risk_manager.evaluate(),
            },
        )

    @app.post("/v1/scan")
    async def trigger_scan(
        request: Request,
        x_payment: str | None = Header(default=None, alias="X-PAYMENT"),
        payment_signature: str | None = Header(default=None, alias="PAYMENT-SIGNATURE"),
    ) -> JSONResponse:
        denied = await _gate_x402(
            request,
            "/v1/scan",
            x_payment,
            payment_signature,
            price_usdc=cfg.x402_price_usdc,
            description="Trigger live Polymarket + Kalshi scan",
            method="POST",
        )
        if denied is not None:
            return denied

        report = await run_single_scan_async(cfg, storage)
        return JSONResponse(status_code=200, content=report)

    @app.get("/v1/token-audit")
    async def get_token_audit(
        request: Request,
        chain: str = Query(default="base"),
        address: str = Query(...),
        x_payment: str | None = Header(default=None, alias="X-PAYMENT"),
        payment_signature: str | None = Header(default=None, alias="PAYMENT-SIGNATURE"),
    ) -> JSONResponse:
        denied = await _gate_x402(
            request,
            "/v1/token-audit",
            x_payment,
            payment_signature,
            price_usdc=cfg.x402_price_usdc,
            description="Live EVM token honeypot, tax, and DEX liquidity audit (GoPlus + DexScreener)",
        )
        if denied is not None:
            return denied

        try:
            audit = await audit_evm_token(chain=chain, address=address, http_client=facilitator_http_client)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})
        return JSONResponse(status_code=200, content=audit)

    @app.get("/v1/demo/movers")
    async def get_demo_movers() -> JSONResponse:
        now = time.monotonic()
        cached = movers_cache.get("data")
        if cached is not None and (now - float(movers_cache["ts"])) < 60.0:
            data = cached
        else:
            try:
                data = await fetch_polymarket_movers(limit=20, http_client=facilitator_http_client)
                movers_cache["ts"] = now
                movers_cache["data"] = data
            except Exception as exc:
                return JSONResponse(status_code=502, content={"error": f"Upstream error: {type(exc).__name__}"})
        return JSONResponse(
            status_code=200,
            content={
                "count": len(data["top_24h_movers"][:3]),
                "top_24h_movers": data["top_24h_movers"][:3],
                "generated_at": data["generated_at"],
            },
        )

    @app.get("/v1/polymarket/movers")
    async def get_polymarket_movers(
        request: Request,
        limit: int = Query(default=20, ge=1, le=50),
        x_payment: str | None = Header(default=None, alias="X-PAYMENT"),
        payment_signature: str | None = Header(default=None, alias="PAYMENT-SIGNATURE"),
    ) -> JSONResponse:
        denied = await _gate_x402(
            request,
            "/v1/polymarket/movers",
            x_payment,
            payment_signature,
            price_usdc=cfg.x402_price_usdc,
            description="Top 1h & 24h Polymarket probability movers ranked by volatility",
        )
        if denied is not None:
            return denied

        data = await fetch_polymarket_movers(limit=limit, http_client=facilitator_http_client)
        return JSONResponse(status_code=200, content=data)

    @app.post("/mcp")
    async def remote_mcp_rpc(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(
                status_code=400,
                content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
            )
        req_id = body.get("id")
        method = body.get("method", "")
        params = body.get("params") or {}

        if method == "initialize":
            return JSONResponse(
                status_code=200,
                content={
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "prediction-alpha-engine", "version": "2.4.0"},
                    },
                },
            )

        if method == "tools/list":
            tools = [
                {
                    "name": "get_market_stats",
                    "description": "Get live Polymarket/Kalshi scan stats, window duration, and risk status.",
                    "inputSchema": {"type": "object", "properties": {}},
                },
                {
                    "name": "get_public_preview",
                    "description": "Get top 5 redacted prediction market opportunities and maker orders.",
                    "inputSchema": {"type": "object", "properties": {}},
                },
                {
                    "name": "get_x402_pricing",
                    "description": "Get x402 Base USDC pricing, payTo address, and facilitator manifest.",
                    "inputSchema": {"type": "object", "properties": {}},
                },
            ]
            return JSONResponse(
                status_code=200,
                content={"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}},
            )

        if method == "tools/call":
            tool_name = params.get("name", "")
            if tool_name == "get_market_stats":
                res_obj = get_stats()
            elif tool_name == "get_public_preview":
                res_obj = get_public_preview()
            elif tool_name == "get_x402_pricing":
                res_obj = _build_manifest(_public_base(request, cfg))
            else:
                return JSONResponse(
                    status_code=200,
                    content={
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                    },
                )
            return JSONResponse(
                status_code=200,
                content={
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(res_obj)}]
                    },
                },
            )

        return JSONResponse(
            status_code=200,
            content={
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            },
        )

    return app
