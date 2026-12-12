"""Deterministic, evidence-checked scoring for extracted investment signals."""

from __future__ import annotations

import html
import re
from typing import Any

SIGNAL_WEIGHTS = {
    "regulatory_driver": 1,
    "structural_demand": 1,
    "process_embedding": 1,
    "data_flywheel": 1,
    "vertical_specificity": 1,
    "named_customers": 1,
    "strategic_investor": 1,
    "geography_fit": 1,
    "vague_target": -1,
    "undifferentiated": -1,
}

POSITIVE_SIGNALS = tuple(name for name, weight in SIGNAL_WEIGHTS.items() if weight > 0)


def _normalise_quote(value: str) -> str:
    value = html.unescape(value).casefold()
    return re.sub(r"\s+", " ", value).strip()


def evidence_is_verifiable(evidence: str, article_title: str, article_summary: str) -> bool:
    """Require the model's evidence quote to occur in the supplied source text."""
    quote = _normalise_quote(evidence)
    title = _normalise_quote(article_title)
    summary = _normalise_quote(article_summary)
    return bool(quote) and (quote in title or quote in summary)


def calculate_signals(
    raw_signals: Any,
    article_title: str,
    article_summary: str,
) -> dict[str, Any]:
    """Recompute the score in Python; never trust a model-generated score."""
    verified: list[dict[str, str]] = []
    unverified: list[dict[str, str]] = []
    seen: set[str] = set()

    if not isinstance(raw_signals, list):
        raw_signals = []

    for item in raw_signals:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        evidence = str(item.get("evidence", "")).strip()
        if name not in SIGNAL_WEIGHTS or name in seen or not evidence:
            continue
        seen.add(name)
        signal = {"name": name, "evidence": evidence}
        if evidence_is_verifiable(evidence, article_title, article_summary):
            verified.append(signal)
        else:
            unverified.append(signal)

    score = sum(SIGNAL_WEIGHTS[item["name"]] for item in verified)
    verified_names = {item["name"] for item in verified}
    missing = [name for name in POSITIVE_SIGNALS if name not in verified_names]
    return {
        "net_score": score,
        "signals_hit": verified,
        "signals_unverified": unverified,
        "signals_missing": missing,
    }


def classify_tier(stage: str | None, net_score: int) -> str:
    stage_key = (stage or "").strip().casefold().replace("-", " ")
    if stage_key in {"series b", "series b+"}:
        return "series_b"
    if stage_key in {"pre seed", "preseed", "seed", "series a"}:
        if net_score >= 3:
            return "priority"
        if net_score >= 1:
            return "watch"
        return "pending"
    return "review"
