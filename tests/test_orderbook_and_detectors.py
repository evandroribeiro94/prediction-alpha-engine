"""Tests for Polymarket orderbook sorting, VWAP math, and all 5 detectors."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time

from src.detectors.binary_arb import detect_binary_arbs
from src.detectors.cross_venue import detect_cross_venue_arbs
from src.detectors.maker_spread import detect_maker_spreads
from src.detectors.near_expiry_yield import detect_near_expiry_yields
from src.detectors.negrisk_bundle import detect_negrisk_bundles
from src.feeds.polymarket import parse_clob_book
from src.models import MarketSnapshot, OrderBook, OrderLevel


def test_parse_clob_book_fixes_inverted_polymarket_sorting() -> None:
    payload = {
        "bids": [
            {"price": "0.01", "size": "1000"},
            {"price": "0.42", "size": "50"},
            {"price": "0.45", "size": "60"},
        ],
        "asks": [
            {"price": "0.99", "size": "1000"},
            {"price": "0.52", "size": "80"},
            {"price": "0.48", "size": "40"},
        ],
    }
    book = parse_clob_book("tok1", payload)
    assert book.best_bid() == 0.45
    assert book.best_ask() == 0.48

    vwap_buy = book.vwap_buy(100.0)
    assert vwap_buy is not None
    assert round(vwap_buy[0], 6) == 0.504

    vwap_sell = book.vwap_sell(100.0)
    assert vwap_sell is not None
    assert round(vwap_sell[0], 6) == 0.438

    assert book.vwap_buy(2000.0) is None


def test_detect_binary_arbs_long_short_and_fee_filter() -> None:
    long_snap = MarketSnapshot(
        venue="polymarket",
        event_id="e1",
        event_title="E1",
        market_id="m_long",
        question="Long arb?",
        yes_book=OrderBook("y1", asks=[OrderLevel(0.45, 200.0)]),
        no_book=OrderBook("n1", asks=[OrderLevel(0.48, 200.0)]),
    )
    short_snap = MarketSnapshot(
        venue="polymarket",
        event_id="e2",
        event_title="E2",
        market_id="m_short",
        question="Short arb?",
        yes_book=OrderBook("y2", bids=[OrderLevel(0.55, 200.0)]),
        no_book=OrderBook("n2", bids=[OrderLevel(0.52, 200.0)]),
    )
    fee_erased_snap = MarketSnapshot(
        venue="polymarket",
        event_id="e3",
        event_title="E3",
        market_id="m_flat",
        question="Flat arb?",
        yes_book=OrderBook("y3", asks=[OrderLevel(0.50, 200.0)]),
        no_book=OrderBook("n3", asks=[OrderLevel(0.495, 200.0)]),
    )
    opps = detect_binary_arbs([long_snap, short_snap, fee_erased_snap], notional_usd=100.0, taker_fee_bps=100.0)
    keys = {o.opp_key for o in opps}
    assert "binary_long:polymarket:m_long" in keys
    assert "binary_short:polymarket:m_short" in keys
    assert "binary_long:polymarket:m_flat" not in keys


def test_detect_negrisk_bundles_requires_all_legs() -> None:
    legs = [
        MarketSnapshot(
            venue="polymarket",
            event_id="nr1",
            event_title="Winner 2026",
            market_id=f"m{i}",
            question=f"Candidate {i}",
            neg_risk=True,
            event_market_count=3,
            yes_book=OrderBook(f"y{i}", asks=[OrderLevel(0.30, 150.0)]),
        )
        for i in range(3)
    ]
    opps = detect_negrisk_bundles(legs, notional_usd=100.0, taker_fee_bps=100.0)
    assert len(opps) == 1
    assert opps[0].kind == "negrisk_bundle"
    assert opps[0].details["legs"] == 3

    for leg in legs:
        leg.event_market_count = 5
    assert detect_negrisk_bundles(legs, notional_usd=100.0, taker_fee_bps=100.0) == []

    for leg in legs:
        leg.event_market_count = 3
    legs[2].yes_book = None
    assert detect_negrisk_bundles(legs, notional_usd=100.0, taker_fee_bps=100.0) == []


def test_detect_maker_spreads_filters_extremes_and_low_volume() -> None:
    valid = MarketSnapshot(
        venue="polymarket",
        event_id="e1",
        event_title="E1",
        market_id="m_valid",
        question="Valid MM?",
        volume_24h=25_000.0,
        yes_book=OrderBook(
            "y1",
            bids=[OrderLevel(0.45, 300.0)],
            asks=[OrderLevel(0.50, 300.0)],
        ),
    )
    extreme = MarketSnapshot(
        venue="polymarket",
        event_id="e2",
        event_title="E2",
        market_id="m_ext",
        question="Extreme?",
        volume_24h=50_000.0,
        yes_book=OrderBook(
            "y2",
            bids=[OrderLevel(0.01, 20000.0)],
            asks=[OrderLevel(0.99, 20000.0)],
        ),
    )
    low_vol = MarketSnapshot(
        venue="polymarket",
        event_id="e3",
        event_title="E3",
        market_id="m_low",
        question="Low vol?",
        volume_24h=100.0,
        yes_book=OrderBook(
            "y3",
            bids=[OrderLevel(0.45, 300.0)],
            asks=[OrderLevel(0.50, 300.0)],
        ),
    )
    opps = detect_maker_spreads([valid, extreme, low_vol], notional_usd=100.0)
    assert [o.opp_key for o in opps] == ["maker_spread:polymarket:m_valid"]


def test_detect_cross_venue_arbs_matches_and_guards_years_and_targets() -> None:
    poly = MarketSnapshot(
        venue="polymarket",
        event_id="pe1",
        event_title="Bitcoin 2026",
        market_id="pm1",
        question="Will Bitcoin reach 150000 by December 2026?",
        yes_ask=0.42,
        no_ask=0.60,
    )
    kalshi_match = MarketSnapshot(
        venue="kalshi",
        event_id="ke1",
        event_title="Bitcoin 2026",
        market_id="KM1",
        question="Bitcoin reach 150000 December 2026",
        yes_ask=0.58,
        no_ask=0.48,
    )
    kalshi_wrong_year = MarketSnapshot(
        venue="kalshi",
        event_id="ke2",
        event_title="Bitcoin 2025",
        market_id="KM2",
        question="Bitcoin reach 150000 December 2025",
        yes_ask=0.20,
        no_ask=0.20,
    )
    kalshi_wrong_target = MarketSnapshot(
        venue="kalshi",
        event_id="ke3",
        event_title="Bitcoin 2026",
        market_id="KM3",
        question="Bitcoin reach 200000 December 2026",
        yes_ask=0.20,
        no_ask=0.20,
    )
    opps = detect_cross_venue_arbs(
        [poly],
        [kalshi_match, kalshi_wrong_year, kalshi_wrong_target],
        notional_usd=100.0,
        poly_fee_bps=100.0,
        kalshi_fee_bps=150.0,
    )
    assert len(opps) == 1
    assert opps[0].opp_key == "cross:pm1:KM1"
    assert opps[0].details["direction"] == "poly_yes_kalshi_no"


def test_detect_near_expiry_yields_filters_by_apr_window_and_price() -> None:
    now = datetime(2026, 12, 25, 19, 0, 0, tzinfo=timezone.utc)
    valid = MarketSnapshot(
        venue="polymarket",
        event_id="e1",
        event_title="E1",
        market_id="m_valid",
        question="Valid carry?",
        end_date=(now + timedelta(days=5)).isoformat(),
        volume_24h=10_000.0,
        yes_book=OrderBook("y1", asks=[OrderLevel(0.96, 200.0)]),
    )
    too_far = MarketSnapshot(
        venue="polymarket",
        event_id="e2",
        event_title="E2",
        market_id="m_far",
        question="Too far?",
        end_date=(now + timedelta(days=30)).isoformat(),
        volume_24h=10_000.0,
        yes_book=OrderBook("y2", asks=[OrderLevel(0.96, 200.0)]),
    )
    expired = MarketSnapshot(
        venue="polymarket",
        event_id="e3",
        event_title="E3",
        market_id="m_exp",
        question="Expired?",
        end_date=(now - timedelta(hours=1)).isoformat(),
        volume_24h=10_000.0,
        yes_book=OrderBook("y3", asks=[OrderLevel(0.96, 200.0)]),
    )
    low_price = MarketSnapshot(
        venue="polymarket",
        event_id="e4",
        event_title="E4",
        market_id="m_lowp",
        question="Low price?",
        end_date=(now + timedelta(days=3)).isoformat(),
        volume_24h=10_000.0,
        yes_book=OrderBook("y4", asks=[OrderLevel(0.85, 200.0)]),
    )
    opps = detect_near_expiry_yields(
        [valid, too_far, expired, low_price],
        notional_usd=100.0,
        taker_fee_bps=100.0,
        now_utc=now,
    )
    assert len(opps) == 1
    assert opps[0].opp_key == "near_expiry:polymarket:m_valid:YES"
    assert opps[0].details["implied_apr_pct"] > 40.0


def test_detect_maker_spreads_blocks_inplay_sports_and_short_expiry() -> None:
    now = datetime(2026, 12, 25, 19, 0, 0, tzinfo=timezone.utc)
    far_date = (now + timedelta(days=5)).isoformat()
    short_date = (now + timedelta(hours=6)).isoformat()

    def _mk(mid: str, q: str, end_d: str) -> MarketSnapshot:
        return MarketSnapshot(
            venue="polymarket",
            event_id="e1",
            event_title="",
            market_id=mid,
            question=q,
            end_date=end_d,
            volume_24h=25_000.0,
            yes_book=OrderBook(
                f"y_{mid}",
                bids=[OrderLevel(0.45, 300.0)],
                asks=[OrderLevel(0.50, 300.0)],
            ),
        )

    spurs = _mk("m1", "Spread: Spurs (-5.5)", far_date)
    ou = _mk("m2", "Packers vs. Bears: O/U 42.5", far_date)
    dota = _mk("m3", "Dota 2: Team A vs Team B (BO3)", far_date)
    short_exp = _mk("m4", "Will BTC close above 90000?", short_date)
    clean = _mk("m5", "Houthis capture Taiz city by January 31, 2027?", far_date)

    opps = detect_maker_spreads(
        [spurs, ou, dota, short_exp, clean],
        notional_usd=100.0,
        now_utc=now,
    )
    assert [o.opp_key for o in opps] == ["maker_spread:polymarket:m5"]


def test_cross_venue_inverted_index_performance() -> None:
    poly_snaps = [
        MarketSnapshot(
            venue="polymarket",
            event_id=f"pe{i}",
            event_title="Macro",
            market_id=f"pm{i}",
            question=f"Unrelated poly event number {i} in 2027",
            yes_ask=0.50,
            no_ask=0.51,
        )
        for i in range(999)
    ]
    poly_snaps.append(
        MarketSnapshot(
            venue="polymarket",
            event_id="pe_hit",
            event_title="Fed 2026",
            market_id="pm_hit",
            question="Will Federal Reserve cut interest rates in December 2026?",
            yes_ask=0.40,
            no_ask=0.62,
        )
    )
    kalshi_snaps = [
        MarketSnapshot(
            venue="kalshi",
            event_id=f"ke{j}",
            event_title="Sports",
            market_id=f"km{j}",
            question=f"Random kalshi contract alpha {j} in 2028",
            yes_ask=0.50,
            no_ask=0.51,
        )
        for j in range(2499)
    ]
    kalshi_snaps.append(
        MarketSnapshot(
            venue="kalshi",
            event_id="ke_hit",
            event_title="Fed 2026",
            market_id="km_hit",
            question="Federal Reserve cut interest rates December 2026",
            yes_ask=0.60,
            no_ask=0.48,
        )
    )

    t0 = time.perf_counter()
    opps = detect_cross_venue_arbs(poly_snaps, kalshi_snaps, notional_usd=100.0)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0
    assert len(opps) == 1
    assert opps[0].opp_key == "cross:pm_hit:km_hit"


def test_detect_maker_spreads_blocks_short_crypto_barriers() -> None:
    now = datetime(2026, 12, 25, 19, 0, 0, tzinfo=timezone.utc)
    short_crypto_date = (now + timedelta(hours=48)).isoformat()
    long_horizon_date = (now + timedelta(days=30)).isoformat()

    def _mk(mid: str, q: str, end_d: str) -> MarketSnapshot:
        return MarketSnapshot(
            venue="polymarket",
            event_id="e1",
            event_title="",
            market_id=mid,
            question=q,
            end_date=end_d,
            volume_24h=25_000.0,
            yes_book=OrderBook(
                f"y_{mid}",
                bids=[OrderLevel(0.12, 500.0)],
                asks=[OrderLevel(0.16, 500.0)],
            ),
        )

    eth_short = _mk("m1", "Will Ethereum reach $1,700 December 21-27?", short_crypto_date)
    btc_short = _mk("m2", "Will Bitcoin dip to $48,000 by December 27?", short_crypto_date)
    btc_long = _mk("m3", "Will Satoshi move any Bitcoin by June 30, 2027?", long_horizon_date)

    opps = detect_maker_spreads([eth_short, btc_short, btc_long], notional_usd=100.0, now_utc=now)
    assert [o.opp_key for o in opps] == ["maker_spread:polymarket:m3"]
