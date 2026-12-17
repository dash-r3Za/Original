"""FIS R1.3 Shadow scoring overlay.

This module creates an auditable *candidate* score overlay for diagnostic flags
and dividend yield. It never mutates production scores, production weights,
thresholds, recommendations, or decision authority.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional

MODULE_VERSION = "v1.0.0-SHADOW-R1.3"
AUTHORITY = "SHADOW_ONLY_OWNER_APPROVAL_REQUIRED_FOR_PRODUCTION"

# Flags are routed to their existing economic owner wherever the same cause is
# already represented. Data anomalies are data-quality gates, never company-
# performance penalties. A flag is not an independent effect by default.
FLAG_ROUTES = {
    "debt_high": {"cause": "capital_structure_debt", "owner": "RiskEngine", "path": "risk_components.leverage + financial_health", "role": "REUSE_EXISTING_SCORE_PATH", "reason": "Debt is already represented by leverage risk and financial-health scoring."},
    "high_roe_high_debt": {"cause": "capital_structure_debt", "owner": "RiskEngine", "path": "risk_components.leverage + profitability", "role": "REUSE_EXISTING_SCORE_PATH_WITH_INTERACTION_REVIEW", "reason": "Debt and real profitability are scored; the joint interaction is retained for calibration review, not added as a second debt penalty."},
    "eps_positive_cfo_weak": {"cause": "operating_cashflow", "owner": "RiskEngine", "path": "risk_components.cashflow + financial_health", "role": "REUSE_EXISTING_SCORE_PATH", "reason": "Cash quality/CFO risk already has an economic scoring path."},
    "high_margin_low_cash": {"cause": "operating_cashflow", "owner": "RiskEngine", "path": "risk_components.cashflow + financial_health", "role": "REUSE_EXISTING_SCORE_PATH", "reason": "Same operating-cashflow cause as eps_positive_cfo_weak; deduplicated."},
    "sodavari_real2": {"cause": "earnings_quality", "owner": "RiskEngine", "path": "risk_components.profitability + profitability module", "role": "REUSE_EXISTING_SCORE_PATH", "reason": "Real ROE already enters profitability risk and module scoring."},
    "sodavari_real3": {"cause": "earnings_quality", "owner": "RiskEngine", "path": "risk_components.profitability + profitability module", "role": "REUSE_EXISTING_SCORE_PATH", "reason": "Same earnings-quality cause as sodavari_real2; severity remains diagnostic."},
    "normalized_warning_roa_greater_than_roe": {"cause": "data_consistency", "owner": "DataQuality", "path": "data_quality / trust gate", "role": "DATA_QUALITY_GATE_ONLY", "reason": "Potentially inconsistent inputs must not be treated as poor company performance."},
    "normalized_warning_data_consistency_warning": {"cause": "data_consistency", "owner": "DataQuality", "path": "data_error_penalty / data-quality gate", "role": "REUSE_EXISTING_DATA_QUALITY_PATH", "reason": "Output note reports existing normalized-warning handling; do not add another numeric penalty."},
    "normalized_warning_data_anomaly": {"cause": "data_anomaly", "owner": "DataQuality", "path": "data_quality / trust gate", "role": "DATA_QUALITY_GATE_ONLY", "reason": "Invalid values require validation or reduced trust, not an economic score penalty."},
    "data_anomaly_roa": {"cause": "data_anomaly", "owner": "DataQuality", "path": "data_quality / trust gate", "role": "DATA_QUALITY_GATE_ONLY", "reason": "Invalid ROA input is a data-quality issue."},
    "data_anomaly_operating_margin_q": {"cause": "data_anomaly", "owner": "DataQuality", "path": "data_quality / trust gate", "role": "DATA_QUALITY_GATE_ONLY", "reason": "Invalid quarterly margin input is a data-quality issue."},
    "data_anomaly_revenue_quarterly": {"cause": "data_anomaly", "owner": "DataQuality", "path": "data_quality / trust gate", "role": "DATA_QUALITY_GATE_ONLY", "reason": "Invalid revenue input is a data-quality issue."},
    "data_anomaly_ev_ebit": {"cause": "data_anomaly", "owner": "DataQuality", "path": "data_quality / trust gate", "role": "DATA_QUALITY_GATE_ONLY", "reason": "Do not score an invalid EV/EBIT observation as expensive valuation."},
    "data_anomaly_interest_coverage_ratio": {"cause": "data_anomaly", "owner": "DataQuality", "path": "data_quality / trust gate", "role": "DATA_QUALITY_GATE_ONLY", "reason": "Invalid interest-coverage input is a data-quality issue."},
    "data_anomaly_net_margin_q": {"cause": "data_anomaly", "owner": "DataQuality", "path": "data_quality / trust gate", "role": "DATA_QUALITY_GATE_ONLY", "reason": "Invalid quarterly margin input is a data-quality issue."},
    "ev_ebit_critical": {"cause": "valuation_risk", "owner": "ValuationAnalyzer/RiskEngine", "path": "valuation module + risk_components.valuation", "role": "REUSE_EXISTING_SCORE_PATH", "reason": "Valuation is already scored; no additional flag penalty."},
    "pfcf_bahrani": {"cause": "valuation_risk", "owner": "ValuationAnalyzer/RiskEngine", "path": "valuation module + risk_components.valuation", "role": "REUSE_EXISTING_SCORE_PATH", "reason": "Same valuation-risk cause; deduplicate with EV/EBIT."},
    "growth_stability_low": {"cause": "growth_quality", "owner": "RiskEngine", "path": "risk_components.growth_stability + growth module", "role": "REUSE_EXISTING_SCORE_PATH", "reason": "Growth stability already enters risk and growth scoring."},
    "normalized_warning_dps_exceeds_eps": {"cause": "dividend_sustainability", "owner": "RiskEngine", "path": "risk_components.dividend", "role": "REUSE_EXISTING_SCORE_PATH", "reason": "DPS/EPS sustainability already has a continuous risk path."},
    "payout_unrealistic": {"cause": "dividend_sustainability", "owner": "RiskEngine", "path": "risk_components.dividend + payout-quality review", "role": "REUSE_EXISTING_SCORE_PATH_WITH_DATA_REVIEW", "reason": "Payout extremes require source/period review; do not stack another penalty on DPS/EPS risk."},
}


def _num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def _valid_period(v: Any) -> bool:
    s = str(v or "")
    return s == "M" or bool(re.fullmatch(r"M([1-9][0-9]{0,2})", s))


def _component_names(row: Dict[str, Any]) -> set:
    risk = row.get("risk_payload") or row.get("risk") or {}
    comps = risk.get("risk_components", []) if isinstance(risk, dict) else []
    names = set()
    if isinstance(comps, list):
        for c in comps:
            if isinstance(c, dict) and c.get("component_name"):
                names.add(str(c["component_name"]))
    elif isinstance(comps, dict):
        names.update(str(k) for k in comps)
    return names


def route_diagnostic_flags(flags: Iterable[Dict[str, Any]], output_row: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Route flags to an existing score/data-quality path without double count."""
    output_row = output_row or {}
    components = _component_names(output_row)
    modules = output_row.get("module_scores") or {}
    routed, unknown = [], []
    seen_causes = set()
    for flag in flags or []:
        if not isinstance(flag, dict):
            continue
        fid = str(flag.get("flag_id") or "")
        spec = FLAG_ROUTES.get(fid)
        if not spec:
            unknown.append({"flag_id": fid or None, "status": "UNMAPPED_REQUIRES_REVIEW"})
            continue
        cause = spec["cause"]
        duplicate = cause in seen_causes
        seen_causes.add(cause)
        status = spec["role"]
        evidence = []
        if cause == "capital_structure_debt" and "leverage" in components:
            evidence.append("risk_components.leverage")
        if cause == "operating_cashflow" and "cashflow" in components:
            evidence.append("risk_components.cashflow")
        if cause == "earnings_quality" and "profitability" in components:
            evidence.append("risk_components.profitability")
        if cause == "growth_quality" and "growth_stability" in components:
            evidence.append("risk_components.growth_stability")
        if cause == "dividend_sustainability" and "dividend" in components:
            evidence.append("risk_components.dividend")
        if cause == "valuation_risk" and "valuation" in modules:
            evidence.append("module_scores.valuation")
        if cause == "data_consistency" or cause == "data_anomaly":
            evidence.append("data_quality_channel")
        if duplicate:
            status = "DEDUPLICATED_SAME_ECONOMIC_CAUSE"
        routed.append({
            "flag_id": fid,
            "economic_cause_id": cause,
            "owner": spec["owner"],
            "target_path": spec["path"],
            "routing_status": status,
            "duplicate_cause_in_same_row": duplicate,
            "existing_path_evidence": evidence,
            "direct_flag_score_delta": 0.0,
            "reason": spec["reason"],
        })
    return {
        "schema": "FIS_FLAG_SCORE_ROUTING/v1",
        "authority": AUTHORITY,
        "routed_flags": routed,
        "unmapped_flags": unknown,
        "unique_economic_causes": len(seen_causes),
        "direct_flag_score_delta": 0.0,
        "production_score_changed": False,
    }


def _midrank_percentile(value: float, peers: List[float]) -> float:
    if len(peers) <= 1:
        return 0.5
    less = sum(1 for x in peers if x < value)
    equal = sum(1 for x in peers if x == value)
    return (less + 0.5 * equal - 0.5) / (len(peers) - 1)


def score_dividend_batch(rows: Iterable[Dict[str, Any]], *, max_points: float = 3.0, min_industry_peers: int = 5) -> List[Dict[str, Any]]:
    """Compute provisional dividend-yield bonus for cross-sectional Shadow review.

    Formula: max_points * yield_percentile * payout_quality * earnings_coverage.
    No inflation-adjusted yield is used until its provenance is aligned. Cash
    coverage is explicitly reported unavailable where the input is absent.
    """
    items = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        dps = _num(raw.get("dps")); price = _num(raw.get("price")); eps = _num(raw.get("eps"))
        quality = _num(raw.get("payout_quality")); period = raw.get("period_key")
        valid = dps is not None and dps > 0 and price is not None and price > 0 and eps is not None and eps > 0 and quality is not None and 0 <= quality <= 1 and _valid_period(period)
        yld = dps / price if valid else None
        payout_ratio = dps / eps if valid else None
        earnings_coverage = min(1.0, eps / dps) if valid else 0.0
        items.append({**raw, "_valid": valid, "_yield": yld, "_quality": quality if valid else 0.0, "_coverage": earnings_coverage, "_payout": payout_ratio})
    valid_items = [r for r in items if r["_valid"]]
    all_yields = [r["_yield"] for r in valid_items]
    industry_yields: Dict[str, List[float]] = defaultdict(list)
    for r in valid_items:
        industry_yields[str(r.get("industry") or "UNKNOWN")].append(r["_yield"])
    results = []
    for r in items:
        if not r["_valid"]:
            results.append({"symbol": r.get("symbol"), "status": "BLOCKED_MISSING_OR_INVALID_EVIDENCE", "nominal_yield": None, "yield_percentile": None, "payout_quality": r.get("payout_quality"), "earnings_coverage_factor": 0.0, "cash_coverage_status": "NOT_AVAILABLE_NOT_IN_SOURCE", "shadow_bonus_points": 0.0, "max_points": max_points, "production_score_changed": False})
            continue
        industry = str(r.get("industry") or "UNKNOWN")
        peers = industry_yields[industry]
        if len(peers) >= min_industry_peers:
            peer_scope = "INDUSTRY_PEERS"
        else:
            peers = all_yields
            peer_scope = "GLOBAL_UNIVERSE_FALLBACK_INSUFFICIENT_INDUSTRY_SAMPLE"
        pct = max(0.0, min(1.0, _midrank_percentile(r["_yield"], peers)))
        bonus = max_points * pct * r["_quality"] * r["_coverage"]
        if bool(r.get("critical_dividend_risk")):
            bonus = 0.0
        results.append({
            "symbol": r.get("symbol"), "status": "SHADOW_SCORE_CANDIDATE",
            "period_key": r.get("period_key"), "nominal_yield": r["_yield"],
            "yield_percentile": pct, "peer_scope": peer_scope, "peer_count": len(peers),
            "payout_ratio_dps_to_eps": r["_payout"], "payout_quality": r["_quality"],
            "earnings_coverage_factor": r["_coverage"],
            "history_stability_status": "NOT_USED_PERIOD_ALIGNMENT_NOT_ESTABLISHED",
            "cash_coverage_status": "NOT_AVAILABLE_NOT_IN_SOURCE",
            "critical_dividend_risk": bool(r.get("critical_dividend_risk")),
            "critical_risk_policy": "BONUS_SUPPRESSED_WHEN_CRITICAL_DIVIDEND_RISK",
            "inflation_adjusted_yield_used": False,
            "shadow_bonus_points": round(bonus, 6), "max_points": max_points,
            "formula": "max_points * within_industry_yield_percentile * payout_quality * min(1, EPS/DPS)",
            "production_score_changed": False,
            "calibration_status": "PROVISIONAL_SHADOW_ONLY_NOT_WALK_FORWARD_VALIDATED",
        })
    return results
