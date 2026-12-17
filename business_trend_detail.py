#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""business_trend_detail.py v1.1.0 — diagnostics only."""

import math

MODULE_VERSION = "v1.1.0-DIAGNOSTIC"

DIAGNOSTIC_METRICS = [
    "revenue_growth_1m", "revenue_growth_3m",
    "revenue_growth_5m", "revenue_growth_9m",
    "roe", "roa",
    "gross_margin_ttm", "ttm_operating_margin", "net_margin_ttm",
    "operating_cash_to_revenue",
    "debt_to_asset", "interest_coverage_ratio",
    "avg_prod_growth", "avg_sales_vol_growth",
]

DEFAULT_MATERIALITY_MAP = {
    "revenue_growth_1m": 3.0, "revenue_growth_3m": 3.0,
    "revenue_growth_5m": 3.0, "revenue_growth_9m": 2.0,
    "roe": 0.03, "roa": 0.03,
    "gross_margin_ttm": 3.0, "ttm_operating_margin": 3.0,
    "net_margin_ttm": 3.0, "operating_cash_to_revenue": 0.02,
    "debt_to_asset": 2.0, "interest_coverage_ratio": 0.5,
    "avg_prod_growth": 5.0, "avg_sales_vol_growth": 5.0,
}


def _is_finite(x):
    if isinstance(x, bool):
        return False
    if not isinstance(x, (int, float)):
        return False
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError, OverflowError):
        return False


def _get_val(period, field):
    if not isinstance(period, dict):
        return None
    v = (period.get("key_metrics") or {}).get(field)
    if not _is_finite(v):
        return None
    return float(v)


def _avg_family(period, family):
    vals = [_get_val(period, family + "_" + str(i)) for i in range(1, 6)]
    present = [v for v in vals if v is not None]
    return sum(present) / len(present) if present else None


def _parse_period_index(period_key):
    if not isinstance(period_key, str):
        return None
    import re
    m = re.match(r"^[MW](\d+)$", period_key.strip().upper())
    if m:
        return int(m.group(1))
    return None


def _collect_points(periods, metric):
    points = []
    for pos, p in enumerate(periods):
        if not isinstance(p, dict):
            continue
        if metric == "avg_prod_growth":
            v = _avg_family(p, "prod_growth")
        elif metric == "avg_sales_vol_growth":
            v = _avg_family(p, "sales_vol_growth")
        else:
            v = _get_val(p, metric)
        if v is None:
            continue
        idx = _parse_period_index(p.get("period"))
        if idx is None:
            idx = pos + 1
        points.append((idx, v))
    return points


def _median(vals):
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    return s[n // 2] if n % 2 == 1 else 0.5 * (s[n // 2 - 1] + s[n // 2])


def _theil_sen(points):
    n = len(points)
    if n < 2:
        return None
    slopes = []
    for i in range(n):
        for j in range(i + 1, n):
            dx = points[j][0] - points[i][0]
            if dx <= 0:
                continue
            slopes.append((points[j][1] - points[i][1]) / dx)
    return _median(slopes)


def _count_significant_deltas(points, materiality):
    if len(points) < 2:
        return 0
    deltas = [points[i + 1][1] - points[i][1] for i in range(len(points) - 1)]
    return sum(1 for d in deltas if abs(d) >= materiality)


def _tdisp_level(value):
    if value is None:
        return "unknown"
    if value < 0.5:
        return "low"
    if value < 2.0:
        return "moderate"
    if value < 10.0:
        return "high"
    return "extreme"


def compute_direction_consistency(points, materiality):
    n = len(points)
    if n < 3:
        return None
    slope = _theil_sen(points)
    if slope is None or abs(slope) < 1e-12:
        return None
    ref_sign = 1 if slope > 0 else -1
    deltas = [points[i + 1][1] - points[i][1] for i in range(n - 1)]
    significant = [d for d in deltas if abs(d) >= materiality]
    if len(significant) < 2:
        return None
    aligned = sum(1 for d in significant if (d > 0) == (ref_sign > 0))
    return round(aligned / len(significant), 4)


def compute_transition_dispersion(points, materiality):
    n = len(points)
    if n < 3:
        return None
    deltas = [points[i + 1][1] - points[i][1] for i in range(n - 1)]
    if len(deltas) < 2:
        return None
    med = _median(deltas)
    if med is None:
        return None
    deviations = [abs(d - med) for d in deltas]
    mad = _median(deviations)
    if mad is None:
        return None
    if materiality <= 0:
        return None
    return round(1.4826 * mad / materiality, 4)


def _pattern_status(n_points):
    if n_points < 3:
        return ("unknown", "insufficient")
    if n_points <= 5:
        return ("unknown", "low")
    if n_points <= 7:
        return ("provisional", "medium")
    return ("usable", "high")


def compute_pattern(points):
    status, conf = _pattern_status(len(points))
    if status == "unknown":
        return {"status": status, "label": "unknown",
                "confidence": conf, "slope_first": None,
                "slope_second": None}
    n = len(points)
    half = n // 2
    first = points[:half + 1]
    second = points[half:]
    if len(first) < 2 or len(second) < 2:
        return {"status": "unknown", "label": "unknown",
                "confidence": "low", "slope_first": None,
                "slope_second": None}
    s1 = _theil_sen(first)
    s2 = _theil_sen(second)
    if s1 is None or s2 is None:
        return {"status": status, "label": "unknown",
                "confidence": conf, "slope_first": s1,
                "slope_second": s2}
    label = "stable"
    if abs(s1) < 1e-9 and abs(s2) < 1e-9:
        label = "stable"
    elif (s1 > 0) != (s2 > 0) and abs(s1) > 1e-9 and abs(s2) > 1e-9:
        label = "reversing"
    elif abs(s1) > 1e-9:
        ratio = s2 / s1
        if ratio > 1.3:
            label = "accelerating"
        elif ratio < 0.7:
            label = "decelerating"
        else:
            label = "stable"
    return {"status": status, "label": label, "confidence": conf,
            "slope_first": s1, "slope_second": s2}


def _metric_diagnostics(periods, metric, materiality):
    points = _collect_points(periods, metric)
    dc = compute_direction_consistency(points, materiality)
    tdisp = compute_transition_dispersion(points, materiality)
    pat = compute_pattern(points)
    n_sig = _count_significant_deltas(points, materiality)
    return {
        "metric": metric,
        "n_points": len(points),
        "n_significant_deltas": n_sig,
        "materiality": materiality,
        "direction_consistency": dc,
        "transition_dispersion": tdisp,
        "tdisp_level": _tdisp_level(tdisp),
        "pattern": pat["label"],
        "pattern_status": pat["status"],
        "pattern_confidence": pat["confidence"],
    }


def _period_continuity(periods):
    indices = []
    for p in periods:
        if not isinstance(p, dict):
            continue
        idx = _parse_period_index(p.get("period"))
        if idx is not None:
            indices.append(idx)
    if len(indices) < 2:
        return 0.0
    indices = sorted(set(indices))
    span = indices[-1] - indices[0] + 1
    if span <= 0:
        return 0.0
    return round(len(indices) / span, 4)


def _period_adequacy(n):
    if n >= 8:
        return "high"
    if n >= 6:
        return "medium"
    if n >= 3:
        return "low"
    return "insufficient"


def _qualitative_level(period_adequacy, metric_cov, continuity):
    if period_adequacy == "insufficient":
        return "insufficient"
    if (period_adequacy == "high"
            and metric_cov >= 0.70
            and continuity >= 0.90):
        return "high"
    if period_adequacy in ("high", "medium") and metric_cov >= 0.50:
        return "medium"
    return "low"


def compute_diagnostics(periods, materiality_map=None):
    if not isinstance(periods, list) or len(periods) < 3:
        return {
            "status": "insufficient_history",
            "n": len(periods) if isinstance(periods, list) else 0,
            "metrics": {},
            "confidence": {
                "period_adequacy": "insufficient",
                "metric_coverage": 0.0,
                "temporal_continuity": 0.0,
                "level": "insufficient",
            },
            "diagnostics_summary": {
                "max_tdisp": None,
                "max_tdisp_metric": None,
                "max_tdisp_level": "unknown",
                "min_dc_n": None,
            },
        }
    mmap = materiality_map if materiality_map is not None else DEFAULT_MATERIALITY_MAP
    per_metric = {}
    total = 0
    with_dc = 0
    for m in DIAGNOSTIC_METRICS:
        mat = mmap.get(m)
        if mat is None:
            continue
        r = _metric_diagnostics(periods, m, mat)
        total += 1
        if r["direction_consistency"] is not None:
            with_dc += 1
        per_metric[m] = r

    max_tdisp = None
    max_tdisp_metric = None
    max_tdisp_level = "unknown"
    min_dc_n = None
    for m, r in per_metric.items():
        td = r["transition_dispersion"]
        if td is not None:
            if max_tdisp is None or td > max_tdisp:
                max_tdisp = td
                max_tdisp_metric = m
                max_tdisp_level = r["tdisp_level"]
        if r["direction_consistency"] is not None:
            n = r["n_significant_deltas"]
            if min_dc_n is None or n < min_dc_n:
                min_dc_n = n

    metric_cov = (with_dc / total) if total > 0 else 0.0
    continuity = _period_continuity(periods)
    pa = _period_adequacy(len(periods))
    level = _qualitative_level(pa, metric_cov, continuity)
    return {
        "status": "computed",
        "n": len(periods),
        "metrics": per_metric,
        "confidence": {
            "period_adequacy": pa,
            "metric_coverage": round(metric_cov, 3),
            "temporal_continuity": continuity,
            "level": level,
        },
        "diagnostics_summary": {
            "max_tdisp": round(max_tdisp, 2) if max_tdisp is not None else None,
            "max_tdisp_metric": max_tdisp_metric,
            "max_tdisp_level": max_tdisp_level,
            "min_dc_n": min_dc_n,
        },
    }


__all__ = [
    "MODULE_VERSION", "DIAGNOSTIC_METRICS", "DEFAULT_MATERIALITY_MAP",
    "compute_direction_consistency", "compute_transition_dispersion",
    "compute_pattern", "compute_diagnostics",
]
