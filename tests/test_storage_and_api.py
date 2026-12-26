"""Tests for SQLite, strict MakerPaperBroker, RiskManager, x402 anti-replay, and FastAPI v2.0."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from src.api.mcp_server import mcp
from src.api.server import create_app
from src.api.x402 import ERC20_TRANSFER_TOPIC, verify_x402_payment
from src.config import EngineConfig
from src.engine.paper_broker import MakerPaperBroker
from src.engine.risk import RiskManager
from src.engine.storage import AlphaStorage
from src.feeds.polymarket_movers import fetch_polymarket_movers
from src.feeds.token_audit import audit_evm_token
from src.models import MarketSnapshot, Opportunity


def _encode_x402_payment(
    pay_to: str,
    value_atomic: str,
    network: str = "eip155:8453",
    nonce: str = "n1",
    valid_after: int | None = None,
    valid_before: int | None = None,
) -> str:
    auth: dict[str, object] = {
        "from": "0x1111111111111111111111111111111111111111",
        "to": pay_to,
        "value": value_atomic,
        "nonce": nonce,
    }
    if valid_after is not None:
        auth["validAfter"] = str(valid_after)
    if valid_before is not None:
        auth["validBefore"] = str(valid_before)

    payload = {
        "x402Version": 1,
        "scheme": "exact",
        "network": network,
        "payload": {
            "signature": "0x" + "ab" * 32,
            "authorization": auth,
        },
    }
    raw = json.dumps(payload).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def test_storage_window_lifecycle_and_single_paper_trade(tmp_path: Path) -> None:
    db_file = tmp_path / "test_alpha.db"
    storage = AlphaStorage(str(db_file))

    opp = Opportunity(
        opp_key="binary_long:polymarket:m1",
        kind="binary_arb",
        venue="polymarket",
        title="Test Market",
        expected_edge_bps=250.0,
        expected_profit_usd=2.5,
        notional_usd=100.0,
        confidence=0.95,
        details={"direction": "long_complete_set"},
        detected_at="2026-12-25T19:00:00+00:00",
    )

    storage.upsert_opportunities("2026-12-25T19:00:00+00:00", [opp])
    storage.upsert_opportunities("2026-12-25T19:00:10+00:00", [opp])

    stats = storage.get_summary_stats()
    assert stats["total_windows"] == 1
    assert stats["open_windows"] == 1
    assert stats["multi_cycle_windows"] == 1
    assert stats["avg_window_seconds"] == 10.0
    assert stats["paper_trades_count"] == 1

    closed = storage.close_stale_windows(set())
    assert closed == 1
    assert storage.get_summary_stats()["open_windows"] == 0


def test_maker_broker_zero_phantom_fills_on_motionless_book(tmp_path: Path) -> None:
    storage = AlphaStorage(str(tmp_path / "motionless.db"))
    broker = MakerPaperBroker(storage)

    opp = Opportunity(
        opp_key="maker_spread:polymarket:m_mm",
        kind="maker_spread",
        venue="polymarket",
        title="Motionless Market",
        expected_edge_bps=175.0,
        expected_profit_usd=1.75,
        notional_usd=100.0,
        confidence=0.6,
        details={"market_id": "m_mm", "best_bid": 0.45, "best_ask": 0.55},
        detected_at="2026-12-25T19:00:00+00:00",
    )
    broker.sync_cycle("2026-12-25T19:00:00+00:00", [], [opp], notional_usd=100.0)

    motionless_snap = MarketSnapshot(
        venue="polymarket",
        event_id="e1",
        event_title="E1",
        market_id="m_mm",
        question="Motionless Market",
        yes_bid=0.45,
        yes_ask=0.55,
    )
    for sec in ("10", "20", "30"):
        stats = broker.sync_cycle(
            f"2026-12-25T19:00:{sec}+00:00", [motionless_snap], [], notional_usd=100.0
        )
        assert stats["bid_fills"] == 0
        assert stats["ask_fills"] == 0
        assert stats["completed_round_trips"] == 0
        assert stats["realized_pnl_usd"] == 0.0


def test_maker_broker_true_trade_through_and_round_trip(tmp_path: Path) -> None:
    storage = AlphaStorage(str(tmp_path / "broker_alpha.db"))
    broker = MakerPaperBroker(storage)

    opp = Opportunity(
        opp_key="maker_spread:polymarket:m_mm",
        kind="maker_spread",
        venue="polymarket",
        title="MM Market",
        expected_edge_bps=175.0,
        expected_profit_usd=1.75,
        notional_usd=100.0,
        confidence=0.6,
        details={"market_id": "m_mm", "best_bid": 0.45, "best_ask": 0.55},
        detected_at="2026-12-25T19:00:00+00:00",
    )
    stats1 = broker.sync_cycle("2026-12-25T19:00:00+00:00", [], [opp], notional_usd=100.0)
    assert stats1["open_quotes"] == 1

    # Market drops through quote_bid=0.46 (live_mid=0.405 <= 0.46)
    snap_drop = MarketSnapshot(
        venue="polymarket",
        event_id="e1",
        event_title="E1",
        market_id="m_mm",
        question="MM Market",
        yes_bid=0.40,
        yes_ask=0.41,
    )
    stats2 = broker.sync_cycle("2026-12-25T19:00:10+00:00", [snap_drop], [], notional_usd=100.0)
    assert stats2["bid_fills"] == 1
    assert stats2["ask_fills"] == 0
    assert stats2["unrealized_mtm_pnl_usd"] < 0.0

    # Market rallies through quote_ask=0.54 (live_mid=0.555 >= 0.54)
    snap_rebound = MarketSnapshot(
        venue="polymarket",
        event_id="e1",
        event_title="E1",
        market_id="m_mm",
        question="MM Market",
        yes_bid=0.55,
        yes_ask=0.56,
    )
    stats3 = broker.sync_cycle("2026-12-25T19:00:20+00:00", [snap_rebound], [], notional_usd=100.0)
    assert stats3["completed_round_trips"] == 1
    assert stats3["realized_pnl_usd"] == 1.0  # skewed ask 0.47 - bid 0.46 * 100 shares


def test_maker_broker_stop_loss_and_risk_circuit_breaker(tmp_path: Path) -> None:
    db_file = tmp_path / "risk.db"
    kill_file = tmp_path / "KILL_SWITCH"
    cfg = EngineConfig(
        db_path=str(db_file),
        maker_stop_loss_usd=10.0,
        risk_max_drawdown_usd=15.0,
        kill_switch_path=str(kill_file),
    )
    storage = AlphaStorage(str(db_file))
    rm = RiskManager(cfg, storage)
    broker = MakerPaperBroker(
        storage,
        stop_loss_usd=cfg.maker_stop_loss_usd,
        risk_manager=rm,
    )

    opp1 = Opportunity(
        opp_key="maker_spread:polymarket:m1",
        kind="maker_spread",
        venue="polymarket",
        title="Crash Market",
        expected_edge_bps=200.0,
        expected_profit_usd=2.0,
        notional_usd=100.0,
        confidence=0.6,
        details={"market_id": "m1", "best_bid": 0.45, "best_ask": 0.55},
        detected_at="2026-12-25T19:00:00+00:00",
    )
    broker.sync_cycle("2026-12-25T19:00:00+00:00", [], [opp1], notional_usd=100.0)

    # Crash fills bid at 0.46 and pushes mid to 0.30 -> MTM = (0.30 - 0.46)*200 = -32.0 <= -10 stop loss
    crash_snap = MarketSnapshot(
        venue="polymarket",
        event_id="e1",
        event_title="E1",
        market_id="m1",
        question="Crash Market",
        yes_bid=0.29,
        yes_ask=0.31,
    )
    stats = broker.sync_cycle("2026-12-25T19:00:10+00:00", [crash_snap], [], notional_usd=100.0)
    assert stats["stopped_out"] == 1
    assert stats["realized_pnl_usd"] == -16.0  # capped 100 shares * (0.30 - 0.46)

    # Circuit breaker now tripped because -32 <= -15
    eval_cb = rm.evaluate()
    assert eval_cb["status"] == "CIRCUIT_BREAKER_TRIPPED"
    assert eval_cb["allow_new_orders"] is False

    # Kill switch overrides everything when file exists
    kill_file.write_text("halt", encoding="utf-8")
    assert rm.evaluate()["status"] == "KILL_SWITCH_ACTIVE"


def test_x402_anti_replay_and_expiry_guards(tmp_path: Path) -> None:
    db_file = tmp_path / "x402_replay.db"
    storage = AlphaStorage(str(db_file))
    storage.upsert_opportunities(
        "2026-12-25T19:00:00+00:00",
        [
            Opportunity(
                opp_key="maker_spread:polymarket:m9",
                kind="maker_spread",
                venue="polymarket",
                title="Spread Market",
                expected_edge_bps=140.0,
                expected_profit_usd=1.4,
                notional_usd=100.0,
                confidence=0.6,
                details={},
                detected_at="2026-12-25T19:00:00+00:00",
            )
        ],
    )

    pay_to = "0x2222222222222222222222222222222222222222"
    cfg = EngineConfig(
        db_path=str(db_file),
        x402_enforce=True,
        x402_price_usdc="0.005",
        x402_pay_to=pay_to,
    )
    client = TestClient(create_app(cfg))

    now = int(time.time())
    expired_hdr = _encode_x402_payment(pay_to, "5000", nonce="exp1", valid_before=now - 60)
    assert client.get("/v1/opportunities", headers={"X-PAYMENT": expired_hdr}).status_code == 402

    valid_hdr = _encode_x402_payment(pay_to, "5000", nonce="uniq-1", valid_before=now + 300)
    first = client.get("/v1/opportunities", headers={"X-PAYMENT": valid_hdr})
    assert first.status_code == 200
    assert first.json()["count"] == 1

    # Replay of same valid header must be blocked!
    replay = client.get("/v1/opportunities", headers={"X-PAYMENT": valid_hdr})
    assert replay.status_code == 402
    assert "replay" in replay.json()["error"].lower()

    rev = storage.get_api_revenue_stats()
    assert rev["paid_requests"] == 1
    assert rev["replays_blocked"] == 1
    assert rev["total_usdc_logged"] == 0.005


def test_x402_facilitator_callback_verification(tmp_path: Path) -> None:
    db_file = tmp_path / "fac.db"
    storage = AlphaStorage(str(db_file))
    pay_to = "0xc0631209FB3d3B718d8842BC987320e6CBF7F664"
    cfg = EngineConfig(
        db_path=str(db_file),
        x402_enforce=True,
        x402_pay_to=pay_to,
        x402_facilitator_url="https://facilitator.example.test",
    )

    async def _run() -> None:
        hdr_ok = _encode_x402_payment(pay_to, "5000", nonce="fac-1")

        def _ok_handler(req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/verify"):
                return httpx.Response(200, json={"isValid": True})
            if req.url.path.endswith("/settle"):
                return httpx.Response(200, json={"success": True, "transaction": "0x" + "11" * 32})
            return httpx.Response(404)

        ok_transport = httpx.MockTransport(_ok_handler)
        async with httpx.AsyncClient(transport=ok_transport) as hc:
            ok, payer, amt, reason = await verify_x402_payment(
                hdr_ok, "http://test/v1/opportunities", cfg, storage, hc
            )
            assert ok is True and reason == "ok" and amt == 0.005 and payer.startswith("0x")

        hdr_bad = _encode_x402_payment(pay_to, "5000", nonce="fac-2")
        bad_transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"isValid": False})
        )
        async with httpx.AsyncClient(transport=bad_transport) as hc:
            ok2, _, _, reason2 = await verify_x402_payment(
                hdr_bad, "http://test/v1/opportunities", cfg, storage, hc
            )
            assert ok2 is False and reason2 == "facilitator_rejected"

    asyncio.run(_run())


def test_x402_onchain_base_txhash_verification_and_replay(tmp_path: Path) -> None:
    db_file = tmp_path / "onchain.db"
    storage = AlphaStorage(str(db_file))
    pay_to = "0xc0631209FB3d3B718d8842BC987320e6CBF7F664"
    cfg = EngineConfig(
        db_path=str(db_file),
        x402_enforce=True,
        x402_production_fail_closed=True,
        x402_pay_to=pay_to,
        x402_price_usdc="0.005",
    )
    tx_hash = "0x" + "aa" * 32
    from_topic = "0x" + "0" * 24 + "1111111111111111111111111111111111111111"
    to_topic = "0x" + "0" * 24 + pay_to.removeprefix("0x")
    wrong_to_topic = "0x" + "0" * 24 + "9999999999999999999999999999999999999999"

    async def _run() -> None:
        ok_transport = httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "status": "0x1",
                        "logs": [
                            {
                                "address": cfg.x402_asset,
                                "topics": [ERC20_TRANSFER_TOPIC, from_topic, to_topic],
                                "data": hex(5000),
                            }
                        ],
                    },
                },
            )
        )
        async with httpx.AsyncClient(transport=ok_transport) as hc:
            ok1, payer1, amt1, reason1 = await verify_x402_payment(
                tx_hash, "http://test/v1/opportunities", cfg, storage, hc
            )
            assert ok1 is True and reason1 == "ok" and amt1 == 0.005
            assert payer1 == "0x1111111111111111111111111111111111111111"

            # Replay of same txHash must be blocked
            ok2, payer2, _, reason2 = await verify_x402_payment(
                tx_hash, "http://test/v1/opportunities", cfg, storage, hc
            )
            assert ok2 is False and reason2 == "replay_detected" and payer2 == "replay-blocked"

        wrong_transport = httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "status": "0x1",
                        "logs": [
                            {
                                "address": cfg.x402_asset,
                                "topics": [ERC20_TRANSFER_TOPIC, from_topic, wrong_to_topic],
                                "data": hex(5000),
                            }
                        ],
                    },
                },
            )
        )
        async with httpx.AsyncClient(transport=wrong_transport) as hc:
            ok3, _, _, reason3 = await verify_x402_payment(
                "0x" + "bb" * 32, "http://test/v1/opportunities", cfg, storage, hc
            )
            assert ok3 is False and reason3 == "no_matching_usdc_transfer"

    asyncio.run(_run())


def test_x402_production_fail_closed_rejects_unsettled_eip3009(tmp_path: Path) -> None:
    db_file = tmp_path / "fail_closed.db"
    pay_to = "0xc0631209FB3d3B718d8842BC987320e6CBF7F664"
    cfg = EngineConfig(
        db_path=str(db_file),
        x402_enforce=True,
        x402_production_fail_closed=True,
        x402_pay_to=pay_to,
        x402_facilitator_url="",
    )
    client = TestClient(create_app(cfg))
    hdr = _encode_x402_payment(pay_to, "5000", nonce="fc-1")
    resp = client.get("/v1/opportunities", headers={"X-PAYMENT": hdr})
    assert resp.status_code == 402
    assert "facilitator_not_configured" in resp.json()["error"]


def test_discovery_endpoints_security_headers_and_rate_limit(tmp_path: Path) -> None:
    cfg = EngineConfig(
        db_path=str(tmp_path / "disc.db"),
        api_rate_limit_per_min=3,
    )
    client = TestClient(create_app(cfg))

    r_dash = client.get("/")
    assert r_dash.status_code == 200
    assert r_dash.headers.get("X-Content-Type-Options") == "nosniff"
    assert r_dash.headers.get("X-Frame-Options") == "DENY"

    r_llms = client.get("/llms.txt")
    assert r_llms.status_code == 200
    assert "/v1/opportunities" in r_llms.text

    r_well = client.get("/.well-known/x402.json")
    assert r_well.status_code == 200
    assert r_well.json()["network"] == "eip155:8453"

    # Rate limit: 3 allowed, 4th returns 429
    assert client.get("/v1/stats").status_code == 200
    assert client.get("/v1/stats").status_code == 200
    assert client.get("/v1/stats").status_code == 200
    assert client.get("/v1/stats").status_code == 429


def test_mcp_server_registers_expected_tools() -> None:
    tool_names = set(mcp._tool_manager._tools.keys())
    assert {"get_live_opportunities", "get_window_analytics", "trigger_fresh_scan"} <= tool_names


def test_v22_tiered_x402_pricing_bazaar_extension_and_remote_mcp(tmp_path: Path) -> None:
    db_file = tmp_path / "v22_api.db"
    storage = AlphaStorage(str(db_file))
    opp = Opportunity(
        opp_key="maker_spread:polymarket:m_v22",
        kind="maker_spread",
        venue="polymarket",
        title="Clean Macro Market",
        expected_edge_bps=210.0,
        expected_profit_usd=2.1,
        notional_usd=100.0,
        confidence=0.6,
        details={"market_id": "m_v22"},
        detected_at="2026-12-25T19:00:00+00:00",
    )
    storage.upsert_opportunities("2026-12-25T19:00:00+00:00", [opp])
    storage.upsert_opportunities("2026-12-25T19:00:10+00:00", [opp])

    cfg = EngineConfig(
        db_path=str(db_file),
        x402_enforce=True,
        x402_production_fail_closed=True,
        x402_pay_to="0xc0631209FB3d3B718d8842BC987320e6CBF7F664",
    )
    client = TestClient(create_app(cfg))

    # Discovery alias /.well-known/x402
    wk = client.get("/.well-known/x402")
    assert wk.status_code == 200
    assert len(wk.json()["resources"]) == 6

    # 3 paid tiers return 402 with exact atomic amounts and Bazaar extensions
    r1 = client.get("/v1/opportunities")
    assert r1.status_code == 402
    assert r1.json()["accepts"][0]["maxAmountRequired"] == "5000"
    assert "bazaar" in r1.json()["accepts"][0]["extensions"]

    r2 = client.get("/v1/market-intelligence")
    assert r2.status_code == 402
    assert r2.json()["accepts"][0]["maxAmountRequired"] == "10000"
    assert "bazaar" in r2.json()["accepts"][0]["extensions"]

    r3 = client.get("/v1/alerts/high-conviction")
    assert r3.status_code == 402
    assert r3.json()["accepts"][0]["maxAmountRequired"] == "20000"
    assert "bazaar" in r3.json()["accepts"][0]["extensions"]

    # Remote MCP JSON-RPC 2.0
    m_init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert m_init.status_code == 200
    assert m_init.json()["result"]["serverInfo"]["version"] == "2.4.0"

    m_list = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert m_list.status_code == 200
    names = {t["name"] for t in m_list.json()["result"]["tools"]}
    assert names == {"get_market_stats", "get_public_preview", "get_x402_pricing"}

    m_call = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_x402_pricing"}},
    )
    assert m_call.status_code == 200
    pricing_json = json.loads(m_call.json()["result"]["content"][0]["text"])
    assert pricing_json["payTo"] == "0xc0631209FB3d3B718d8842BC987320e6CBF7F664"


def test_maker_broker_caps_shares_and_applies_inventory_skew(tmp_path: Path) -> None:
    storage = AlphaStorage(str(tmp_path / "skew.db"))
    broker = MakerPaperBroker(storage, max_shares=100.0)
    opp = Opportunity(
        opp_key="maker_spread:polymarket:m_cheap",
        kind="maker_spread",
        venue="polymarket",
        title="Cheap Contract",
        expected_edge_bps=175.0,
        expected_profit_usd=1.75,
        notional_usd=100.0,
        confidence=0.6,
        details={"market_id": "m_cheap", "best_bid": 0.10, "best_ask": 0.15},
        detected_at="2026-12-25T19:00:00+00:00",
    )
    broker.sync_cycle("2026-12-25T19:00:00+00:00", [], [opp], notional_usd=100.0)
    orders = storage.get_open_maker_orders()
    assert len(orders) == 1
    assert orders[0]["size_shares"] == 100.0  # capped, not 800 shares!
    assert orders[0]["quote_bid"] == 0.11
    assert orders[0]["quote_ask"] == 0.14

    # Bid fills at 0.11 (live_mid=0.11 <= 0.11) while live_ask drops to 0.13 -> quote_ask skews down to 0.12
    snap_skew = MarketSnapshot(
        venue="polymarket",
        event_id="e1",
        event_title="E1",
        market_id="m_cheap",
        question="Cheap Contract",
        yes_bid=0.09,
        yes_ask=0.13,
    )
    broker.sync_cycle("2026-12-25T19:00:10+00:00", [snap_skew], [], notional_usd=100.0)
    updated = storage.get_open_maker_orders()
    assert len(updated) == 1
    assert updated[0]["bid_filled"] == 1
    assert updated[0]["quote_ask"] == 0.12


def test_token_audit_endpoint_x402_and_real_scoring(tmp_path: Path) -> None:
    usdc = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
    honeypot = "0x9999999999999999999999999999999999999999"

    async def _run() -> None:
        def _handler(req: httpx.Request) -> httpx.Response:
            u = str(req.url)
            if "gopluslabs.io" in u:
                if usdc in u:
                    return httpx.Response(
                        200,
                        json={
                            "result": {
                                usdc: {
                                    "token_symbol": "USDC",
                                    "token_name": "USD Coin",
                                    "is_honeypot": "0",
                                    "is_mintable": "0",
                                    "buy_tax": "0",
                                    "sell_tax": "0",
                                }
                            }
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "result": {
                            honeypot: {
                                "token_symbol": "SCAM",
                                "token_name": "Scam Token",
                                "is_honeypot": "1",
                                "sell_tax": "0.99",
                            }
                        }
                    },
                )
            if "dexscreener.com" in u:
                liq = 500000.0 if usdc in u else 100.0
                return httpx.Response(
                    200,
                    json={
                        "pairs": [
                            {
                                "chainId": "base",
                                "dexId": "aerodrome",
                                "pairAddress": "0xpair",
                                "priceUsd": "1.0",
                                "liquidity": {"usd": liq},
                                "volume": {"h24": 1000000.0},
                            }
                        ]
                    },
                )
            return httpx.Response(404)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as hc:
            safe_res = await audit_evm_token("base", usdc, http_client=hc)
            assert safe_res["verdict"] == "SAFE" and safe_res["risk_score"] == 0
            bad_res = await audit_evm_token("base", honeypot, http_client=hc)
            assert bad_res["verdict"] == "HIGH_RISK" and bad_res["risk_score"] >= 70

    asyncio.run(_run())

    cfg = EngineConfig(
        db_path=str(tmp_path / "audit_api.db"),
        x402_enforce=True,
        x402_production_fail_closed=True,
        x402_pay_to="0xc0631209FB3d3B718d8842BC987320e6CBF7F664",
    )
    client = TestClient(create_app(cfg))
    r402 = client.get(f"/v1/token-audit?chain=base&address={usdc}")
    assert r402.status_code == 402
    assert r402.json()["accepts"][0]["maxAmountRequired"] == "5000"
    assert "bazaar" in r402.json()["accepts"][0]["extensions"]


def test_polymarket_movers_endpoint_and_demo(tmp_path: Path) -> None:
    sample_markets = [
        {
            "id": "m1",
            "question": "Small Mover",
            "lastTradePrice": 0.50,
            "oneHourPriceChange": 0.01,
            "oneDayPriceChange": 0.02,
            "volume24hr": 50000,
            "liquidityNum": 10000,
        },
        {
            "id": "m2",
            "question": "Big Mover",
            "lastTradePrice": 0.35,
            "oneHourPriceChange": -0.05,
            "oneDayPriceChange": -0.18,
            "volume24hr": 80000,
            "liquidityNum": 20000,
        },
        {
            "id": "m3",
            "question": "Illiquid Ignored",
            "lastTradePrice": 0.20,
            "oneHourPriceChange": 0.40,
            "oneDayPriceChange": 0.50,
            "volume24hr": 100,
            "liquidityNum": 50,
        },
    ]

    async def _run() -> None:
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json=sample_markets)
        )
        async with httpx.AsyncClient(transport=transport) as hc:
            res = await fetch_polymarket_movers(limit=10, http_client=hc)
            assert res["markets_evaluated"] == 2
            assert res["top_24h_movers"][0]["market_id"] == "m2"
            assert res["top_1h_movers"][0]["market_id"] == "m2"

    asyncio.run(_run())

    mock_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=sample_markets))
    )
    cfg = EngineConfig(
        db_path=str(tmp_path / "movers.db"),
        x402_enforce=True,
        x402_pay_to="0xc0631209FB3d3B718d8842BC987320e6CBF7F664",
    )
    client = TestClient(create_app(cfg, facilitator_http_client=mock_client))

    health = client.get("/health").json()
    assert health["service_health"] == "OK"
    assert health["version"] == "2.4.0"

    demo = client.get("/v1/demo/movers")
    assert demo.status_code == 200
    assert demo.json()["count"] == 2
    assert demo.json()["top_24h_movers"][0]["market_id"] == "m2"

    paid_402 = client.get("/v1/polymarket/movers")
    assert paid_402.status_code == 402
    assert paid_402.json()["accepts"][0]["maxAmountRequired"] == "5000"
    assert paid_402.json()["accepts"][0]["payTo"] == "0xc0631209FB3d3B718d8842BC987320e6CBF7F664"
    assert "bazaar" in paid_402.json()["accepts"][0]["extensions"]
