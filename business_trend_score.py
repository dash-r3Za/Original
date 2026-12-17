#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""business_trend_score.py — Phase 3b standalone engine v1.0.0-flat-promoted.

STANDALONE. No pipeline integration. trend_adjustment ALWAYS None.
integration_status ALWAYS "NOT_INTEGRATED".

Known limitations (per risks register R15, R16):
  - Theil-Sen median slope=0 for jump patterns → reliability=1.0
  - V-shape / symmetric data → slope=0 → reliability=1.0
  Phase 4 will add shape detection (trend_gradual vs trend_jump).
"""

import hashlib
import json
import math
from datetime import datetime, timezone

MODULE_VERSION = "v1.0.2-flat-promoted-observed-M-sequence"  # Patch14: monthly ordinal axis
SCHEMA_VERSION = "business_trend/v1"
FORMULA_VERSION = "v0.2.0"
CONTRACT_VERSION = "v0.2.3-DRAFT"
INTEGRATION_STATUS = "NOT_INTEGRATED"

GROUP_WEIGHTS = {
    "operational_growth": 0.30,
    "profitability": 0.25,
    "cashflow": 0.25,
    "financial_strength": 0.20,
}
IMPORTANCE_WEIGHTS = {"very_high": 3.0, "high": 2.0, "medium": 1.5, "low": 1.0}

FAMILIES = {
    "revenue_growth_family": {
        "group": "operational_growth",
        "members": {
            "revenue_growth_1m": {"importance": "high", "materiality": 0.05, "direction": 1},
            "revenue_growth_3m": {"importance": "high", "materiality": 0.05, "direction": 1},
            "revenue_growth_5m": {"importance": "medium", "materiality": 0.05, "direction": 1},
            "revenue_growth_9m": {"importance": "very_high", "materiality": 0.03, "direction": 1},
        },
    },
    "margins_family": {
        "group": "profitability",
        "members": {
            "gross_margin_ttm": {"importance": "high", "materiality": 0.05, "direction": 1},
            "ttm_operating_margin": {"importance": "very_high", "materiality": 0.05, "direction": 1},
            "net_margin_ttm": {"importance": "very_high", "materiality": 0.05, "direction": 1},
        },
    },
    "roe_roa_family": {
        "group": "profitability",
        "members": {
            "roe": {"importance": "very_high", "materiality": 0.03, "direction": 1},
            "roa": {"importance": "high", "materiality": 0.03, "direction": 1},
        },
    },
    "cashflow_family": {
        "group": "cashflow",
        "members": {
            "operating_cash_to_revenue": {"importance": "very_high", "materiality": 0.02, "direction": 1},
        },
    },
    "debt_family": {
        "group": "financial_strength",
        "members": {
            "debt_to_asset": {"importance": "very_high", "materiality": 0.02, "direction": -1},
            "interest_coverage_ratio": {"importance": "high", "materiality": 0.5, "direction": 1},
        },
    },
}

GROUP_FAMILIES = {
    "operational_growth": ["revenue_growth_family"],
    "profitability": ["margins_family", "roe_roa_family"],
    "cashflow": ["cashflow_family"],
    "financial_strength": ["debt_family"],
}


def _is_finite_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _parse_date(s):
    if not isinstance(s, str) or not s.strip():
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def compute_time_basis(periods):
    """Use approved M1..M999 ordinal; calendar dates are metadata only."""
    import re as _re_p14
    m_re = _re_p14.compile(r"^M([1-9][0-9]{0,2})$")
    ordinals = []
    for p in periods or []:
        key = _get_period_key(p)
        if not isinstance(key, str) or key != key.strip() or key != key.upper():
            return {"basis": "unavailable_invalid_periods", "x_values": [],
                    "caveat": "period key is not canonical M1..M999"}
        match = m_re.fullmatch(key)
        if not match:
            return {"basis": "unavailable_invalid_periods", "x_values": [],
                    "caveat": "period key is not canonical M1..M999"}
        ordinals.append(int(match.group(1)))
    if len(ordinals) != len(set(ordinals)):
        return {"basis": "unavailable_duplicate_periods", "x_values": [],
                "caveat": "duplicate monthly ordinal"}
    if any(ordinals[i] >= ordinals[i + 1] for i in range(len(ordinals) - 1)):
        return {"basis": "unavailable_non_monotonic_periods", "x_values": [],
                "caveat": "periods must be ordered by monthly ordinal"}
    # M labels determine chronological order, but observed records are
    # consecutive analysis observations. A skipped label is not penalized.
    return {"basis": "observed_m_sequence", "x_values": [float(i) for i in range(len(ordinals))],
            "original_m_ordinals": ordinals, "caveat": None}


def _theil_sen_slope(x, y):
    n = len(x)
    if n < 2:
        return None
    slopes = []
    for i in range(n):
        for j in range(i+1, n):
            dx = x[j] - x[i]
            if abs(dx) < 1e-12:
                continue
            slopes.append((y[j] - y[i]) / dx)
    if not slopes:
        return None
    slopes.sort()
    m = len(slopes)
    return slopes[m//2] if m % 2 == 1 else 0.5 * (slopes[m//2 - 1] + slopes[m//2])


def compute_direction_consistency(values, slope):
    n = len(values)
    if n < 3:
        return 0.0
    if abs(slope) < 1e-12:
        return 1.0
    target = 1 if slope > 0 else -1
    deltas = [values[i+1] - values[i] for i in range(n-1)]
    aligned = sum(1 for d in deltas if d * target > 0)
    total = sum(1 for d in deltas if abs(d) > 1e-12)
    if total == 0:
        return 0.5
    return aligned / total


def compute_per_metric_signal(values, x_values, materiality, direction):
    if len(values) < 3 or len(x_values) != len(values):
        return None
    if not all(_is_finite_num(v) for v in values):
        return None
    if materiality <= 0:
        return None
    slope = _theil_sen_slope(x_values, values)
    if slope is None:
        return None
    signed = (slope * direction) / materiality
    clipped = max(-5.0, min(5.0, signed))
    reliability = compute_direction_consistency(values, slope)
    return {"slope": slope, "signed_intensity": signed,
            "clipped": clipped, "reliability": reliability,
            "signal": math.tanh(clipped) * reliability}


def _parse_num(v):
    """F2: string-to-float for flat format."""
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(float(v)) else None
    if isinstance(v, str):
        s = v.strip().replace(",", "").replace("%", "")
        if not s or s.lower() in ("nan", "none", "null", "na"):
            return None
        try:
            f = float(s)
            return f if math.isfinite(f) else None
        except (ValueError, TypeError):
            return None
    return None


def _get_raw_period_val(p, metric_id):
    """F1: flat schema (nested key_metrics fallback preserved)."""
    km = p.get("key_metrics")
    if isinstance(km, dict):
        v = km.get(metric_id)
        if v is not None:
            return v
    return p.get(metric_id)


def _get_period_key(p):
    """F3: period extraction (flat via _period_name)."""
    return str(p.get("_period_name") or p.get("period") or "")


def _extract_series(periods, metric_id):
    """F1+F2+F4: flat + string parse + cashflow derive."""
    if metric_id == "operating_cash_to_revenue":
        cfo_vals = [_parse_num(_get_raw_period_val(p, "operating_cash_flow")) for p in periods]
        rev_vals = [_parse_num(_get_raw_period_val(p, "revenue_quarterly")) for p in periods]
        return [
            (c / r if c is not None and r is not None and r > 0 else None)
            for c, r in zip(cfo_vals, rev_vals)
        ]
    return [_parse_num(_get_raw_period_val(p, metric_id)) for p in periods]


def aggregate_family(family_name, periods, x_values):
    fam = FAMILIES.get(family_name)
    if not fam:
        return {"family": family_name, "status": "unknown_family", "signal": None, "available": 0, "total": 0}
    members = fam["members"]
    ms = []
    for mid in sorted(members.keys()):
        meta = members[mid]
        vals = _extract_series(periods, mid)
        if any(v is None for v in vals):
            continue
        r = compute_per_metric_signal(vals, x_values, meta["materiality"], meta["direction"])
        if r is not None:
            ms.append({"metric_id": mid, "importance": meta["importance"],
                       "signal": r["signal"], "reliability": r["reliability"]})
    total = len(members)
    avail = len(ms)
    if total == 0 or avail / total < 0.5:
        return {"family": family_name, "status": "insufficient_coverage",
                "signal": None, "available": avail, "total": total, "members": ms}
    w = []; tw = 0.0
    for m in ms:
        iw = IMPORTANCE_WEIGHTS.get(m["importance"], 1.5)
        w.append(m["signal"] * iw); tw += iw
    if tw <= 0:
        return {"family": family_name, "status": "no_weight", "signal": None, "available": avail, "total": total}
    fsig = math.fsum(w) / tw
    imp = max((m["importance"] for m in ms), key=lambda x: IMPORTANCE_WEIGHTS.get(x, 1.5))
    return {"family": family_name, "status": "computed", "signal": fsig,
            "available": avail, "total": total, "importance": imp, "members": ms}


def aggregate_group(group_name, family_results):
    avail = [f for f in family_results if f.get("status") == "computed"]
    total = len(family_results)
    if total == 0 or len(avail) / total < 0.5:
        return {"group": group_name, "status": "insufficient_coverage",
                "signal": None, "available": len(avail), "total": total}
    w = []; tw = 0.0
    for f in avail:
        iw = IMPORTANCE_WEIGHTS.get(f.get("importance", "medium"), 1.5)
        w.append(f["signal"] * iw); tw += iw
    if tw <= 0:
        return {"group": group_name, "status": "no_weight", "signal": None, "available": len(avail), "total": total}
    return {"group": group_name, "status": "computed",
            "signal": math.fsum(w) / tw, "available": len(avail), "total": total}


def compute_coverage(periods, group_results, time_basis):
    total_metrics = sum(len(f["members"]) for f in FAMILIES.values())
    present = sum(1 for fam in FAMILIES.values() for mid in fam["members"]
                  if all(v is not None for v in _extract_series(periods, mid)))
    metric_cov = present / total_metrics if total_metrics > 0 else 0.0
    avail_groups = sum(1 for g in group_results.values() if g.get("status") == "computed")
    group_cov = avail_groups / 4.0
    temporal_cov = 1.0 if time_basis.get("basis") == "observed_m_sequence" else 0.0
    evidence_cov = min(1.0, avail_groups / 4.0)
    return {"metric_coverage": round(metric_cov, 4),
            "group_coverage": round(group_cov, 4),
            "temporal_coverage": round(temporal_cov, 4),
            "evidence_coverage": round(evidence_cov, 4)}


def compute_trend_score(group_results, coverage):
    if coverage.get("metric_coverage", 0) < 0.5:
        return None
    avail = {g: r for g, r in group_results.items() if r.get("status") == "computed"}
    if len(avail) < 2:
        return None
    w = []; tw = 0.0
    for g, r in avail.items():
        gw = GROUP_WEIGHTS.get(g, 0.25)
        w.append(r["signal"] * gw); tw += gw
    if tw <= 0:
        return None
    signal = math.fsum(w) / tw
    return round(max(0.0, min(100.0, 50.0 + 50.0 * signal)), 2)


def build_provenance(config_hash=None, input_hash=None, computed_at=None):
    return {
        "schema": SCHEMA_VERSION,
        "formula_version": FORMULA_VERSION,
        "contract_version": CONTRACT_VERSION,
        "metric_registry_version": "v1.1.0",
        "engine_version": MODULE_VERSION,
        "data_schema_version": "snapshot/v1",
        "computed_at": computed_at or datetime.now(timezone.utc).isoformat(),
        "config_hash": config_hash or "unavailable",
        "input_hash": input_hash or "unavailable",
    }


def _canonical_input_hash(periods, symbol):
    canon = {
        "symbol": str(symbol),
        "periods": [
            {"period": str(p.get("period", "")),
             "analysis_date": str((p.get("metadata") or {}).get("analysis_date") or ""),
             "key_metrics": {k: (round(float(v), 10) if _is_finite_num(v) else None)
                             for k, v in sorted((p.get("key_metrics") or {}).items())}}
            for p in periods
        ],
    }
    s = json.dumps(canon, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def compute_business_trend(periods, symbol="unknown", config_hash=None):
    """Compute diagnostic BPT on canonical monthly ordinals only."""
    original_periods = periods if isinstance(periods, list) else []
    import re as _re_p14
    m_re = _re_p14.compile(r"^M([1-9][0-9]{0,2})$")
    by_ordinal = {}
    rejected = []
    for item in original_periods:
        key = _get_period_key(item) if isinstance(item, dict) else None
        if not isinstance(key, str) or key != key.strip() or key != key.upper():
            rejected.append({"period_key": key, "reason": "invalid_monthly_period_key"})
            continue
        match = m_re.fullmatch(key)
        if not match:
            rejected.append({"period_key": key, "reason": "outside_monthly_ordinal_contract"})
            continue
        ordinal = int(match.group(1))
        by_ordinal.setdefault(ordinal, []).append(item)
    valid_periods = []
    for ordinal in sorted(by_ordinal):
        group = by_ordinal[ordinal]
        if len(group) != 1:
            rejected.extend({"period_key": _get_period_key(x),
                             "reason": "duplicate_monthly_ordinal"} for x in group)
            continue
        valid_periods.append(group[0])
    periods = valid_periods
    common = {
        "schema_version": SCHEMA_VERSION, "integration_status": INTEGRATION_STATUS,
        "symbol": symbol, "n_periods": len(periods),
        "period_keys": [_get_period_key(p) for p in periods],
        "n_periods_rejected": len(rejected), "rejected_periods": rejected,
        "trend_score": None, "trend_signal": None, "trend_adjustment": None,
        "coverage": None, "temporal_basis": None, "temporal_caveat": None,
        "input_hash": _canonical_input_hash(original_periods, symbol),
        "provenance": build_provenance(config_hash=config_hash),
    }
    if len(periods) < 3:
        common["status"] = "insufficient_history"
        common["temporal_caveat"] = "fewer than 3 valid canonical monthly periods"
        return common
    tb = compute_time_basis(periods)
    if tb["basis"] != "observed_m_sequence":
        common["status"] = "temporal_invalid"
        common["temporal_basis"] = tb["basis"]
        common["temporal_caveat"] = tb["caveat"]
        return common
    groups = {}
    for gn, fns in GROUP_FAMILIES.items():
        frs = [aggregate_family(f, periods, tb["x_values"]) for f in fns]
        groups[gn] = aggregate_group(gn, frs)
    cov = compute_coverage(periods, groups, tb)
    ts = compute_trend_score(groups, cov)
    common.update({
        "status": "computed" if ts is not None else "insufficient_coverage",
        "trend_score": ts,
        "trend_signal": (ts - 50.0) / 50.0 if ts is not None else None,
        "coverage": cov, "groups": groups,
        "temporal_basis": tb["basis"], "temporal_caveat": tb["caveat"],
    })
    return common


__all__ = [
    "MODULE_VERSION", "SCHEMA_VERSION", "FORMULA_VERSION", "CONTRACT_VERSION",
    "INTEGRATION_STATUS", "GROUP_WEIGHTS", "FAMILIES", "GROUP_FAMILIES",
    "compute_time_basis", "compute_direction_consistency", "compute_per_metric_signal",
    "aggregate_family", "aggregate_group", "compute_coverage", "compute_trend_score",
    "build_provenance", "compute_business_trend",
]


# ═══════════════════════════════════════════════════════════
# app20b (2026-11-06): R11b REFINED fix — SEQUENTIAL + EXPLICIT SET
# ═══════════════════════════════════════════════════════════
# Refinement vs app20:
#   - app20 used field_rules ALL 30 percent metrics
#   - app20b restricts to (field_rules ∩ WATCH_SET) = 8 metrics
#   - Reason: reviewer said "conversion only for metrics with proven unit"
#   - Safety: if a metric is added to FAMILIES without re-audit, it is NOT
#             auto-normalized (must be added to _R11B_WATCH_SET explicitly)
#
# Normalizes percent-scale inputs to ratio scale BEFORE slope calculation.
# Example: revenue_growth_1m = 12.0 (i.e. 12%) -> becomes 0.12 (i.e. 0.12).

_R11B_WATCH_SET = frozenset({
    "revenue_growth_1m", "revenue_growth_3m",
    "revenue_growth_5m", "revenue_growth_9m",
    "gross_margin_ttm", "ttm_operating_margin", "net_margin_ttm",
    "roe", "roa", "operating_cash_to_revenue",
    "debt_to_asset", "interest_coverage_ratio",
})

try:
    from field_rules import get_field_rules as _gfr_r11b
    _rules_r11b = _gfr_r11b()
    _PROVEN_PERCENT_METRICS = frozenset(
        _m for _m in _rules_r11b
        if getattr(_rules_r11b[_m], 'unit_type', None) == 'percent'
        and _m in _R11B_WATCH_SET
    )
    _r11b_source = "field_rules∩WATCH_SET"
    if not _PROVEN_PERCENT_METRICS:
        raise ValueError("empty intersection")
except Exception as _e_r11b:
    _PROVEN_PERCENT_METRICS = frozenset({
        "revenue_growth_1m", "revenue_growth_3m",
        "revenue_growth_5m", "revenue_growth_9m",
        "gross_margin_ttm", "ttm_operating_margin", "net_margin_ttm",
        "debt_to_asset",
    })
    _r11b_source = "explicit_fallback:" + type(_e_r11b).__name__

_original_extract_series_v1 = _extract_series


def _extract_series(periods, metric_id):
    """R11b-normalized wrapper (restricted to explicit proven set)."""
    raw = _original_extract_series_v1(periods, metric_id)
    if metric_id in _PROVEN_PERCENT_METRICS:
        return [(v / 100.0 if v is not None else None) for v in raw]
    return raw


R11B_FIX_ACTIVE = True
R11B_FIX_VERSION = "v2.1.0-experimental-r11b"
R11B_FIX_SOURCE = _r11b_source
R11B_PERCENT_METRICS = sorted(_PROVEN_PERCENT_METRICS)
_R11B_WATCH_SET_INTERNAL = _R11B_WATCH_SET
