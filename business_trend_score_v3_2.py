#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""business_trend_score_v3_2.py — active M-axis fundamental trend diagnostic engine.

ACTIVE DIAGNOSTIC ENGINE. Integrated into trend output only. trend_adjustment ALWAYS None; final_score is never changed.

B2.14 adds explicit unit normalization, production/sales growth coverage,
actual M-ordinal spacing, and recent-change/jump diagnostics. All remain
DIAGNOSTIC_ONLY; trend_adjustment is always None and final_score is unchanged.
"""

import hashlib
import json
import math
from datetime import datetime, timezone

MODULE_VERSION = "v3.3.0-active-M-axis-unit-normalized-jump-aware"
SCHEMA_VERSION = "business_trend/v1"
FORMULA_VERSION = "v0.2.0"
CONTRACT_VERSION = "v0.3.0-ACTIVE-DIAGNOSTIC-M-AXIS"
INTEGRATION_STATUS = "ACTIVE_DIAGNOSTIC"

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
    # The latest member (_5) is the current period in the owner's M-window
    # contract. These are separate from five-period averages and preserve
    # the latest operational change instead of smoothing it away.
    "production_growth_family": {
        "group": "operational_growth",
        "members": {
            "prod_growth_5": {"importance": "high", "materiality": 0.05, "direction": 1},
        },
    },
    "sales_volume_growth_family": {
        "group": "operational_growth",
        "members": {
            "sales_vol_growth_5": {"importance": "high", "materiality": 0.05, "direction": 1},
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
    "operational_growth": ["revenue_growth_family", "production_growth_family", "sales_volume_growth_family"],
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
    """Active BPT uses the owner-defined M axis; bare M is standalone non-ordinal."""
    import re as _re_p14
    m_re = _re_p14.compile(r"^M([1-9][0-9]{0,2})$")
    ordinals = []
    for p in periods or []:
        key = _get_period_key(p)
        if not isinstance(key, str) or key != key.strip() or key != key.upper():
            return {"basis": "unavailable_invalid_periods", "x_values": [],
                    "caveat": "period key is not canonical M1..M999"}
        if key == "M":
            if len(periods) != 1:
                return {"basis": "unavailable_mixed_generic_M", "x_values": [],
                        "caveat": "bare M is a standalone non-ordinal identity and cannot mix with M1..M999"}
            return {"basis": "generic_M_non_ordinal", "x_values": [],
                    "caveat": "bare M is a valid standalone identity, not an ordinal slot"}
        match = m_re.fullmatch(key)
        if not match:
            return {"basis": "unavailable_invalid_periods", "x_values": [],
                    "caveat": "period key is not canonical M or M1..M999"}
        ordinals.append(int(match.group(1)))
    if len(ordinals) != len(set(ordinals)):
        return {"basis": "unavailable_duplicate_periods", "x_values": [],
                "caveat": "duplicate monthly ordinal"}
    if any(ordinals[i] >= ordinals[i + 1] for i in range(len(ordinals) - 1)):
        return {"basis": "unavailable_non_monotonic_periods", "x_values": [],
                "caveat": "periods must be ordered by monthly ordinal"}
    # Preserve the actual ordinal spacing. M3, M4, M6, M7 must use
    # x=[3,4,6,7], not compressed observation positions [0,1,2,3].
    return {"basis": "owner_defined_m_ordinal_spacing", "x_values": [float(i) for i in ordinals],
            "original_m_ordinals": ordinals, "missing_m_ordinals": [
                i for i in range(ordinals[0], ordinals[-1] + 1) if i not in set(ordinals)
            ], "caveat": None}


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
    """Legacy: returns label string. Use _compute_temporal_order for ordering."""
    return str(p.get("_period_name") or p.get("period") or "")


def _compute_temporal_order(periods):
    """Sort canonical M1..M999 numerically; analysis dates are metadata only."""
    if not isinstance(periods, list) or not periods:
        return [], "temporal_invalid", "empty or invalid periods"
    import re as _re_p14
    m_re = _re_p14.compile(r"^M([1-9][0-9]{0,2})$")
    enriched = []
    seen = set()
    for item in periods:
        if not isinstance(item, dict):
            return list(periods), "temporal_invalid", "period record is not a mapping"
        label = _get_period_key(item)
        if not isinstance(label, str) or label != label.strip() or label != label.upper():
            return list(periods), "temporal_invalid", "period key is not canonical M1..M999"
        if label == "M":
            if len(periods) != 1:
                return list(periods), "temporal_invalid", "bare M cannot mix with ordinal M1..M999"
            return list(periods), "valid", None
        match = m_re.fullmatch(label)
        if not match:
            return list(periods), "temporal_invalid", "period key is not canonical M or M1..M999"
        ordinal = int(match.group(1))
        if ordinal in seen:
            return list(periods), "temporal_invalid", "duplicate monthly ordinal"
        seen.add(ordinal)
        enriched.append((ordinal, item))
    enriched.sort(key=lambda pair: pair[0])
    return [item for _, item in enriched], "valid", None


def _unit_for_metric(period, metric_id):
    unit_map = period.get("unit_map") if isinstance(period, dict) else None
    if isinstance(unit_map, dict) and unit_map.get(metric_id):
        return str(unit_map.get(metric_id)).strip().lower()
    # Explicit FIS Field Rules fallback for legacy Mode+ periods without unit_map.
    if metric_id in {
        "revenue_growth_1m", "revenue_growth_3m", "revenue_growth_5m", "revenue_growth_9m",
        "gross_margin_ttm", "ttm_operating_margin", "net_margin_ttm", "operating_margin_q", "net_margin_q",
        "debt_to_asset", "prod_growth_5", "sales_vol_growth_5",
    }:
        return "percent"
    if metric_id in {"roe", "roa", "interest_coverage_ratio", "operating_cash_to_revenue"}:
        return "ratio"
    return "unknown"


def _normalize_metric_value(period, metric_id, value):
    num = _parse_num(value)
    if num is None:
        return None
    unit = _unit_for_metric(period, metric_id)
    if unit in ("percent", "percentage", "%", "pct"):
        return num / 100.0
    return num


def _extract_series(periods, metric_id):
    """Extract a series with explicit FIS unit normalization.

    Percent fields arrive in Mode+ key_metrics as percentage points (e.g. 15),
    while the engine's materiality registry is ratio-based (0.05 = 5pp).
    Normalize only fields whose unit is explicitly declared or in the fixed
    FIS Field Rules fallback map.
    """
    if metric_id == "operating_cash_to_revenue":
        cfo_vals = [_normalize_metric_value(p, "operating_cash_flow", _get_raw_period_val(p, "operating_cash_flow")) for p in periods]
        rev_vals = [_normalize_metric_value(p, "revenue_quarterly", _get_raw_period_val(p, "revenue_quarterly")) for p in periods]
        # CFO and revenue share the same currency unit; their ratio is unitless.
        return [
            (c / r if c is not None and r is not None and r > 0 else None)
            for c, r in zip(cfo_vals, rev_vals)
        ]
    return [_normalize_metric_value(p, metric_id, _get_raw_period_val(p, metric_id)) for p in periods]


def _recent_change_diagnostic(periods, metric_id, materiality, direction):
    """Expose latest-period change and provisional jump candidates.

    Candidate rule is diagnostic only: recent per-M change must exceed the
    metric's existing materiality and be >=3x the median prior absolute per-M
    change (or exceed materiality when prior median is zero). No score impact.
    """
    points = []
    for p in periods:
        key = _get_period_key(p)
        import re as _re_recent
        m = _re_recent.fullmatch(r"M([1-9][0-9]{0,2})", str(key))
        val = _normalize_metric_value(p, metric_id, _get_raw_period_val(p, metric_id))
        if m and val is not None:
            points.append((int(m.group(1)), key, val))
    points.sort(key=lambda x: x[0])
    if len(points) < 2:
        return {"metric_id": metric_id, "status": "insufficient_pair", "jump_candidate": False,
                "authority": "DIAGNOSTIC_ONLY"}
    deltas = []
    for i in range(1, len(points)):
        gap = points[i][0] - points[i - 1][0]
        if gap <= 0:
            continue
        deltas.append((points[i][1], points[i - 1][1], (points[i][2] - points[i - 1][2]) / gap))
    if not deltas:
        return {"metric_id": metric_id, "status": "invalid_period_gap", "jump_candidate": False,
                "authority": "DIAGNOSTIC_ONLY"}
    latest_to, latest_from, recent_delta = deltas[-1]
    latest_record = next((p for p in reversed(periods) if _get_period_key(p) == latest_to), {})
    latest_quality = latest_record.get("data_quality") if isinstance(latest_record, dict) else {}
    latest_quality = latest_quality if isinstance(latest_quality, dict) else {}
    latest_suff = latest_record.get("data_sufficiency") if isinstance(latest_record, dict) else {}
    latest_suff = latest_suff if isinstance(latest_suff, dict) else {}
    anomaly_count = latest_quality.get("anomaly_count", 0)
    sufficiency_status = latest_suff.get("status")
    decision_grade = latest_suff.get("decision_grade", latest_record.get("decision_grade") if isinstance(latest_record, dict) else None)
    quality_review_required = (
        isinstance(anomaly_count, (int, float)) and anomaly_count > 0
    ) or (sufficiency_status not in (None, "SUFFICIENT")) or decision_grade is False
    prior_abs = [abs(x[2]) for x in deltas[:-1]]
    prior_median = None
    if prior_abs:
        ordered = sorted(prior_abs)
        n = len(ordered)
        prior_median = ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2.0
    abs_recent = abs(recent_delta)
    material_change = abs_recent >= float(materiality)
    if prior_median is None:
        jump_candidate = False
        jump_ratio = None
    elif prior_median <= 1e-12:
        jump_candidate = material_change
        jump_ratio = None
    else:
        jump_ratio = abs_recent / prior_median
        jump_candidate = material_change and jump_ratio >= 3.0
    return {
        "metric_id": metric_id,
        "status": "computed",
        "from_period": latest_from,
        "to_period": latest_to,
        "recent_delta_per_m": round(recent_delta, 8),
        "direction": "positive" if recent_delta * direction > 0 else ("negative" if recent_delta * direction < 0 else "flat"),
        "materiality_threshold_ratio": float(materiality),
        "material_change": bool(material_change),
        "historical_abs_delta_median_per_m": round(prior_median, 8) if prior_median is not None else None,
        "jump_ratio_vs_prior_median": round(jump_ratio, 4) if jump_ratio is not None else None,
        "jump_candidate": bool(jump_candidate),
        "quality_screened_candidate": bool(jump_candidate and not quality_review_required),
        "jump_candidate_status": ("REVIEW_REQUIRED" if jump_candidate and quality_review_required else ("QUALITY_SCREENED_CANDIDATE" if jump_candidate else "NO_CANDIDATE")),
        "quality_review_required": bool(quality_review_required),
        "latest_data_anomaly_count": anomaly_count,
        "latest_data_sufficiency_status": sufficiency_status,
        "latest_decision_grade": decision_grade,
        "jump_rule": "abs(recent_per_M_delta)>=materiality AND >=3x prior median abs per-M delta; prior-zero uses materiality only",
        "authority": "DIAGNOSTIC_ONLY",
    }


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
            recent = _recent_change_diagnostic(periods, mid, meta["materiality"], meta["direction"])
            ms.append({"metric_id": mid, "importance": meta["importance"],
                       "signal": r["signal"], "reliability": r["reliability"],
                       "recent_change": recent})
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
    temporal_cov = 1.0 if time_basis.get("basis") == "owner_defined_m_ordinal_spacing" else 0.0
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
    _cfg_hash = config_hash or _compute_config_hash()
    _inp_hash = input_hash or "unavailable"
    return {
        "schema": SCHEMA_VERSION, "formula_version": FORMULA_VERSION,
        "contract_version": CONTRACT_VERSION, "metric_registry_version": "v1.1.0",
        "engine_version": MODULE_VERSION, "data_schema_version": "snapshot/v1",
        "computed_at": computed_at or datetime.now(timezone.utc).isoformat(),
        "config_hash": _cfg_hash, "input_hash": _inp_hash,
        "identity_hash": _compute_identity_hash(_inp_hash, _cfg_hash),
    }


def _canonical_input_hash(periods, symbol):
    """v3.2 P1-02 fix: use real flat structure.
    Covers symbol, period label+type+date, all metrics (flat + key_metrics).
    Excludes computed_at.
    """
    canon_periods = []
    for p in periods:
        label = str(p.get("_period_name") or p.get("period") or "")
        ptype = str(p.get("_period_type") or "")
        date_str = str((p.get("metadata") or {}).get("analysis_date") or p.get("analysis_date") or "")
        metrics = {}
        for k, v in p.items():
            if k.startswith("_"): continue
            if k in ("metadata", "analysis_date"): continue
            if isinstance(v, dict): continue
            num = _parse_num(v)
            if num is not None: metrics[k] = round(num, 10)
            elif v is None or v == "": metrics[k] = None
            else: metrics[k] = str(v)
        km = p.get("key_metrics")
        if isinstance(km, dict):
            for k, v in km.items():
                num = _parse_num(v)
                if num is not None: metrics["km:" + k] = round(num, 10)
                elif v is None or v == "": metrics["km:" + k] = None
        canon_periods.append({"label": label, "type": ptype,
                              "analysis_date": date_str,
                              "metrics": {k: metrics[k] for k in sorted(metrics)}})
    s = json.dumps({"symbol": str(symbol), "periods": canon_periods},
                   sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _compute_config_hash():
    """v3.2: hash of engine config (not input data)."""
    canon = {
        "module_version": MODULE_VERSION, "formula_version": FORMULA_VERSION,
        "contract_version": CONTRACT_VERSION, "metric_registry_version": "v1.1.0",
        "group_weights": GROUP_WEIGHTS, "importance_weights": IMPORTANCE_WEIGHTS,
        "families": FAMILIES,
        "recent_jump_ratio_threshold": 3.0,
        "recent_jump_diagnostic_only": True,
    }
    s = json.dumps(canon, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _compute_identity_hash(input_hash, config_hash):
    """v3.2: hash(input + config + engine)."""
    if not input_hash or not config_hash: return "unavailable"
    s = "{}|{}|{}".format(input_hash, config_hash, MODULE_VERSION)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def compute_business_trend(periods, symbol="unknown", config_hash=None):
    """Main entry. v3.2: _compute_temporal_order (P1-01 fix). trend_adjustment=None."""
    if not isinstance(periods, list) or len(periods) < 3:
        return {
            "schema_version": SCHEMA_VERSION, "status": "insufficient_history",
            "integration_status": INTEGRATION_STATUS, "symbol": symbol,
            "n_periods": len(periods) if isinstance(periods, list) else 0,
            "trend_score": None, "trend_signal": None, "trend_adjustment": None,
            "coverage": None, "temporal_basis": None, "temporal_caveat": None,
            "input_hash": _canonical_input_hash(periods, symbol) if isinstance(periods, list) else None,
            "provenance": build_provenance(config_hash=config_hash),
        }
    ordered_periods, temporal_status, temporal_caveat = _compute_temporal_order(periods)
    if temporal_status == "temporal_invalid":
        return {
            "schema_version": SCHEMA_VERSION, "status": "temporal_invalid",
            "integration_status": INTEGRATION_STATUS, "symbol": symbol,
            "n_periods": len(periods),
            "trend_score": None, "trend_signal": None, "trend_adjustment": None,
            "coverage": None,
            "temporal_basis": "index_missing_dates",
            "temporal_status": temporal_status,
            "temporal_caveat": temporal_caveat,
            "input_hash": _canonical_input_hash(ordered_periods, symbol),
            "provenance": build_provenance(config_hash=config_hash),
        }
    periods = ordered_periods
    tb = compute_time_basis(periods)
    xv = tb["x_values"]
    groups = {}
    for gn, fns in GROUP_FAMILIES.items():
        frs = [aggregate_family(f, periods, xv) for f in fns]
        groups[gn] = aggregate_group(gn, frs)
    cov = compute_coverage(periods, groups, tb)
    ts = compute_trend_score(groups, cov)
    t_signal = (ts - 50.0) / 50.0 if ts is not None else None
    status = "computed" if ts is not None else "insufficient_coverage"
    recent_change_diagnostics = []
    for family in FAMILIES.values():
        for metric_id, meta in family["members"].items():
            recent_change_diagnostics.append(
                _recent_change_diagnostic(periods, metric_id, meta["materiality"], meta["direction"])
            )
    recent_change_alerts = [x for x in recent_change_diagnostics
                            if x.get("status") == "computed" and x.get("material_change")]
    jump_candidates = [x for x in recent_change_diagnostics if x.get("jump_candidate") is True]
    quality_screened_jump_candidates = [x for x in jump_candidates if x.get("quality_screened_candidate") is True]
    review_required_jump_candidates = [x for x in jump_candidates if x.get("quality_review_required") is True]
    return {
        "schema_version": SCHEMA_VERSION, "status": status,
        "integration_status": INTEGRATION_STATUS, "symbol": symbol,
        "n_periods": len(periods),
        "trend_score": ts, "trend_signal": t_signal, "trend_adjustment": None,
        "coverage": cov, "groups": groups,
        "recent_change_diagnostics": recent_change_diagnostics,
        "recent_change_alerts": recent_change_alerts,
        "jump_candidates": jump_candidates,
        "quality_screened_jump_candidates": quality_screened_jump_candidates,
        "review_required_jump_candidates": review_required_jump_candidates,
        "jump_diagnostic_authority": "DIAGNOSTIC_ONLY_NO_SCORE_EFFECT",
        "temporal_basis": tb["basis"], "temporal_caveat": tb["caveat"],
        "temporal_missing_m_ordinals": tb.get("missing_m_ordinals") or [],
        "temporal_status": temporal_status,
        "input_hash": _canonical_input_hash(periods, symbol),
        "provenance": build_provenance(config_hash=config_hash),
    }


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
    """Compatibility wrapper; canonical extraction already normalizes units.

    Historical R11b divided a restricted set by 100 after extraction. B2.14
    moves normalization into the field-unit-aware extractor, so applying the
    old division here would double-normalize percentage fields.
    """
    return _original_extract_series_v1(periods, metric_id)


# R11B fix provenance (app37): clarify what R11B_FIX_VERSION means.
# The string below is the HISTORICAL ORIGIN (where the fix was first introduced),
# NOT the current version of this file. For the current file version, see
# MODULE_VERSION above.
R11B_FIX_ACTIVE = True
R11B_FIX_VERSION = "v2.1.0-experimental-r11b"  # ORIGIN version (historical)
R11B_FIX_INTEGRATED_IN_CANONICAL = "v1.0.0-flat-promoted"  # canonical containing it
R11B_FIX_STATUS = "active_inherited_from_canonical"
R11B_FIX_SOURCE = _r11b_source
R11B_PERCENT_METRICS = sorted(_PROVEN_PERCENT_METRICS)
_R11B_WATCH_SET_INTERNAL = _R11B_WATCH_SET
