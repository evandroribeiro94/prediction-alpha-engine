"""Cross-venue (Polymarket <-> Kalshi) divergence arbitrage detector with inverted index."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timezone

from src.models import MarketSnapshot, Opportunity

_STOPWORDS = frozenset({
    "will", "the", "a", "an", "in", "on", "at", "by", "to", "of", "for",
    "be", "is", "are", "was", "were", "before", "after", "during", "this",
    "that", "with", "from", "or", "and", "yes", "no", "who", "what", "which",
})
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_YEAR_RE = re.compile(r"\b20\d{2}\b")
_NUM_TARGET_RE = re.compile(r"\b\d{3,}\b")


def normalize_text(text: str) -> set[str]:
    """Tokenize and strip stopwords for deterministic event matching."""
    tokens = _TOKEN_RE.findall(text.lower())
    return {t for t in tokens if t not in _STOPWORDS and len(t) > 1}


def _years_and_targets_compatible(a: str, b: str) -> bool:
    ya = set(_YEAR_RE.findall(a))
    yb = set(_YEAR_RE.findall(b))
    if ya and yb and ya != yb:
        return False
    na = set(_NUM_TARGET_RE.findall(a)) - ya
    nb = set(_NUM_TARGET_RE.findall(b)) - yb
    if na and nb and not (na & nb):
        return False
    return True


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def detect_cross_venue_arbs(
    poly_snaps: list[MarketSnapshot],
    kalshi_snaps: list[MarketSnapshot],
    notional_usd: float = 100.0,
    poly_fee_bps: float = 100.0,
    kalshi_fee_bps: float = 150.0,
    min_similarity: float = 0.62,
    min_edge_bps: float = 40.0,
) -> list[Opportunity]:
    """Detect cross-venue complete-set arbs between Polymarket and Kalshi using an inverted index."""
    now = datetime.now(timezone.utc).isoformat()
    total_fee_frac = (poly_fee_bps + kalshi_fee_bps) / 20_000.0

    kalshi_indexed: list[tuple[MarketSnapshot, str, set[str]]] = []
    token_doc_freq: Counter[str] = Counter()
    for k in kalshi_snaps:
        if k.yes_ask is None or k.no_ask is None:
            continue
        k_text = f"{k.event_title} {k.question}".strip()
        k_tokens = normalize_text(k_text)
        if not k_tokens:
            continue
        kalshi_indexed.append((k, k_text, k_tokens))
        token_doc_freq.update(k_tokens)

    if not kalshi_indexed:
        return []

    max_df = max(5, int(len(kalshi_indexed) * 0.15))
    token_to_kalshi: dict[str, list[int]] = defaultdict(list)
    for idx, (_, _, k_tokens) in enumerate(kalshi_indexed):
        for tok in k_tokens:
            if token_doc_freq[tok] <= max_df:
                token_to_kalshi[tok].append(idx)

    opportunities: list[Opportunity] = []
    for p in poly_snaps:
        if p.yes_ask is None or p.no_ask is None:
            continue
        p_text = f"{p.event_title} {p.question}".strip()
        p_tokens = normalize_text(p_text)
        if len(p_tokens) < 2:
            continue

        candidate_hits: Counter[int] = Counter()
        for tok in p_tokens:
            for k_idx in token_to_kalshi.get(tok, ()):
                candidate_hits[k_idx] += 1

        for k_idx, hits in candidate_hits.items():
            if hits < 2:
                continue
            k, k_text, k_tokens = kalshi_indexed[k_idx]
            if not _years_and_targets_compatible(p_text, k_text):
                continue
            sim = _jaccard(p_tokens, k_tokens)
            if sim < min_similarity:
                continue

            cost_1 = (p.yes_ask + k.no_ask) * (1.0 + total_fee_frac)
            edge_1_bps = (1.0 - cost_1) * 10_000.0

            cost_2 = (k.yes_ask + p.no_ask) * (1.0 + total_fee_frac)
            edge_2_bps = (1.0 - cost_2) * 10_000.0

            best_dir = None
            best_edge_bps = 0.0
            best_cost = 1.0
            if edge_1_bps >= min_edge_bps and edge_1_bps >= edge_2_bps:
                best_dir = "poly_yes_kalshi_no"
                best_edge_bps = edge_1_bps
                best_cost = cost_1
            elif edge_2_bps >= min_edge_bps:
                best_dir = "kalshi_yes_poly_no"
                best_edge_bps = edge_2_bps
                best_cost = cost_2

            if best_dir is not None:
                edge_frac = 1.0 - best_cost
                opportunities.append(
                    Opportunity(
                        opp_key=f"cross:{p.market_id}:{k.market_id}",
                        kind="cross_venue",
                        venue="polymarket+kalshi",
                        title=f"{p.question} <> {k.question}",
                        expected_edge_bps=round(best_edge_bps, 2),
                        expected_profit_usd=round(edge_frac * notional_usd, 4),
                        notional_usd=notional_usd,
                        confidence=round(min(0.85, sim), 2),
                        details={
                            "direction": best_dir,
                            "similarity": round(sim, 3),
                            "poly_market_id": p.market_id,
                            "kalshi_market_id": k.market_id,
                            "poly_yes_ask": p.yes_ask,
                            "poly_no_ask": p.no_ask,
                            "kalshi_yes_ask": k.yes_ask,
                            "kalshi_no_ask": k.no_ask,
                            "resolution_rule_warning": True,
                        },
                        detected_at=now,
                    )
                )

    return opportunities
