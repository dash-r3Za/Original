"""Period-safe helpers for FIS multi-stock comparison.

Only canonical ordinal labels M1..M999 are eligible for cross-sectional ranks.
Missing periods are never compressed: prev of M7 is M6, not the previous
available record. All outputs are diagnostic unless a separate gate authorizes
an official rank.
"""
from __future__ import annotations
import re
from typing import Any, Callable, Dict, Mapping, Optional, Set, Tuple

MODULE_VERSION = "v1.0.0-B2.13-EXACT-M-COHORTS"
SCHEMA_VERSION = "comparison_period_cohorts/v1"

_M_RE = re.compile(r"^M([1-9][0-9]{0,2})$")


def period_ordinal(period: Any) -> Optional[int]:
    if not isinstance(period, str):
        return None
    m = _M_RE.fullmatch(period.strip())
    return int(m.group(1)) if m else None


def period_label(ordinal: int) -> str:
    if not isinstance(ordinal, int) or ordinal < 1 or ordinal > 999:
        raise ValueError("ordinal must be in M1..M999")
    return f"M{ordinal}"


def build_period_rankings(
    stock_periods: Mapping[str, Mapping[str, Any]],
    rank_fn: Callable[[Mapping[str, float]], Dict[str, int]],
) -> Tuple[Dict[str, Dict[str, int]], Dict[str, Set[str]]]:
    """Return ranks and exact membership sets, independently for each M."""
    scores_by_period: Dict[str, Dict[str, float]] = {}
    for symbol, periods in (stock_periods or {}).items():
        if not isinstance(periods, Mapping):
            continue
        for key, score in periods.items():
            if period_ordinal(key) is None:
                continue
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                scores_by_period.setdefault(key, {})[str(symbol)] = float(score)
    ranks = {key: rank_fn(scores) for key, scores in scores_by_period.items()}
    members = {key: set(scores) for key, scores in scores_by_period.items()}
    return ranks, members


def exact_period_offsets(periods: Mapping[str, Any], latest_period: Optional[str], count: int = 5):
    """Return exact M offsets; missing periods remain None (no gap compression)."""
    n = period_ordinal(latest_period)
    if n is None:
        return [None] * count
    return [period_label(n - offset) if n - offset >= 1 else None
            for offset in range(count)]


def compute_industry_percentiles_by_period(
    stock_periods: Mapping[str, Mapping[str, Any]],
    industry_by_symbol_period: Mapping[Tuple[str, str], str],
    min_n: int = 5,
    stable_n: int = 10,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Percentiles within exact (M, industry) cohorts; small samples are explicit."""
    cohorts: Dict[Tuple[str, str], list] = {}
    for symbol, periods in (stock_periods or {}).items():
        if not isinstance(periods, Mapping):
            continue
        for period, score in periods.items():
            if period_ordinal(period) is None or not isinstance(score, (int, float)) or isinstance(score, bool):
                continue
            industry = industry_by_symbol_period.get((str(symbol), period))
            if not isinstance(industry, str) or not industry.strip():
                continue
            cohorts.setdefault((period, industry.strip()), []).append((str(symbol), float(score)))
    result: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for (period, industry), items in cohorts.items():
        values = sorted(score for _, score in items)
        n = len(values)
        for symbol, score in items:
            if n < min_n:
                pct = None
                status = "LOW_SAMPLE_NA"
            else:
                below = sum(v < score for v in values)
                equal = sum(v == score for v in values)
                pct = round((below + 0.5 * equal) / n * 100, 1)
                status = "LOW_SAMPLE_DESCRIPTIVE" if n < stable_n else "ELIGIBLE"
            result[(symbol, period)] = {
                "industry": industry, "period": period, "n": n,
                "percentile": pct, "status": status,
            }
    return result


def rank_change_is_comparable(
    current_period: Optional[str], previous_period: Optional[str],
    members_by_period: Mapping[str, Set[str]],
) -> bool:
    """Rank deltas require exact period adjacency and identical cohort membership."""
    cur = period_ordinal(current_period)
    prev = period_ordinal(previous_period)
    if cur is None or prev is None or prev != cur - 1:
        return False
    current = members_by_period.get(current_period)
    previous = members_by_period.get(previous_period)
    return bool(current is not None and previous is not None and current == previous)
