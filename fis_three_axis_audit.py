# FIS R1.4B2.13 - Three-axis audit for cross-stock comparison.
"""Conservative, evidence-preserving audit of weight regime, industry profile,
and current-value integrity. This module does not alter scores or weights.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Dict, Mapping, Optional
import json
import os

MODULE_VERSION = "v1.2.0-B2.14-CURRENT-SCHEMA-ADAPTER"
BASELINE_WEIGHTS = {
    "profitability": 0.22,
    "growth": 0.29,
    "valuation": 0.21,
    "financial_health": 0.20,
    "momentum": 0.08,
}
FROZEN_LAMBDA = 0.25


def _dict(v):
    return v if isinstance(v, dict) else {}


def _priors():
    try:
        import industry_profile
        p = industry_profile._load_priors_weights()
        if isinstance(p, dict) and p:
            return p
    except Exception:
        pass
    candidates = [os.path.join(os.getcwd(), "INDUSTRY_GLOBAL_PRIORS_V1.json"),
                  os.path.join(os.path.dirname(__file__), "INDUSTRY_GLOBAL_PRIORS_V1.json")]
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            return {k: {m: float(v[m]) for m in BASELINE_WEIGHTS}
                    for k, v in (raw.get("proposed_weights") or {}).items()
                    if isinstance(v, dict) and all(m in v for m in BASELINE_WEIGHTS)}
        except Exception:
            continue
    return {}


def _symbol_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize both legacy and current B2.13/B2.14 Mode-A schemas.

    Current orchestrator outputs industry_resolution, economic_regime and
    regime_audit; they do not emit the legacy weight_profile_resolution block.
    Value-quality evidence is sourced from data_quality.trace, not guessed.
    """
    wpr = _dict(payload.get("weight_profile_resolution"))
    ir = _dict(payload.get("industry_resolution"))
    er = _dict(payload.get("economic_regime"))
    ra = _dict(payload.get("regime_audit"))
    if not wpr:
        _source = ir.get("source")
        wpr = {
            "industry_key": ir.get("industry_key"),
            "industry_source": ir.get("industry_source"),
            "industry_override_applied": bool(
                isinstance(_source, str) and _source.startswith("industry")
            ),
            "applied_weight_source": _source,
            "regime_recommended_profile": er.get("recommended_weight_profile"),
            "inflation_regime": er.get("inflation_regime"),
            "regime_evidence": ra.get("regime_evidence"),
            "available_inputs": ra.get("available_inputs") or [],
            "missing_inputs": ra.get("missing_inputs") or [],
        }

    ds = _dict(payload.get("data_sufficiency"))
    conf = _dict(payload.get("confidence"))
    snap = _dict(payload.get("score_snapshot"))
    fd = _dict(payload.get("final_decision"))
    dq = _dict(payload.get("data_quality"))
    trace = _dict(dq.get("trace"))
    validator = _dict(trace.get("validator_report"))
    quality = _dict(trace.get("quality_report"))

    anomaly_response = _dict(validator.get("anomaly_response"))
    anomaly_details = anomaly_response.get("details")
    if not isinstance(anomaly_details, list):
        anomaly_details = quality.get("anomaly_details")
    anomaly_count = len(anomaly_details) if isinstance(anomaly_details, list) else None

    legacy_conf = _dict(conf.get("data_trust_summary"))
    legacy_sq = _dict(legacy_conf.get("source_quality_report"))
    legacy_diag = _dict(legacy_conf.get("validation_diagnostic"))
    if anomaly_count is None:
        anomaly_count = legacy_sq.get("anomaly_count")
    outlier_count = quality.get("outlier_count")
    if not isinstance(outlier_count, (int, float)):
        # Legacy schema fallback only; never reinterpret outlier_score as a count.
        outlier_count = legacy_sq.get("outlier_count")

    quality_consistency = quality.get("consistency_score")
    business_consistency = validator.get("data_consistency_score")
    consistency_values = []
    if isinstance(quality_consistency, (int, float)):
        consistency_values.append(float(quality_consistency))
    if isinstance(business_consistency, (int, float)):
        consistency_values.append(float(business_consistency) / 100.0)
    consistency = min(consistency_values) if consistency_values else legacy_sq.get("consistency")

    warnings = validator.get("consistency_warnings")
    warning_count = len(warnings) if isinstance(warnings, list) else validator.get("consistency_warnings_count")
    if not isinstance(warning_count, (int, float)):
        warning_count = dq.get("consistency_warnings_count")
    if not isinstance(warning_count, (int, float)):
        warning_count = legacy_diag.get("consistency_warnings_count")

    meta = _dict(payload.get("metadata"))
    effective_weights = _dict(snap.get("effective_weights"))
    industry_key = wpr.get("industry_key") or ir.get("industry_key")
    source = wpr.get("applied_weight_source") or ir.get("source")
    regime_applied = not (isinstance(source, str) and source.startswith("industry"))

    return {
        "industry_key": industry_key,
        "industry_source": wpr.get("industry_source") or ir.get("industry_source"),
        "industry_override_applied": wpr.get("industry_override_applied"),
        "applied_weight_source": source,
        "regime_profile": wpr.get("regime_recommended_profile") or er.get("recommended_weight_profile"),
        "inflation_regime": wpr.get("inflation_regime") or er.get("inflation_regime"),
        "regime_evidence": wpr.get("regime_evidence") or ra.get("regime_evidence"),
        "available_regime_inputs": wpr.get("available_inputs") or ra.get("available_inputs") or [],
        "missing_regime_inputs": wpr.get("missing_inputs") or ra.get("missing_inputs") or [],
        "annual_inflation": meta.get("annual_inflation"),
        "data_sufficiency": ds.get("status"),
        "decision_grade": ds.get("decision_grade"),
        "blockers": ds.get("blockers") or [],
        "anomaly_count": anomaly_count,
        "outlier_count": outlier_count,
        "outlier_score": validator.get("outlier_score"),
        "consistency": consistency,
        "quality_consistency": quality_consistency,
        "business_consistency": business_consistency,
        "overall_quality": quality.get("overall_quality", dq.get("trust", legacy_sq.get("overall_quality"))),
        "consistency_warnings_count": warning_count,
        "major_warning_ids": dq.get("major_warning_ids") or legacy_diag.get("major_warning_ids") or [],
        "effective_weights": effective_weights,
        "industry_weights": _dict(ir.get("weights")),
        "industry_profile_hash": ir.get("profile_hash"),
        "regime_weights_applied_to_score": regime_applied,
        "baseline_fh_weight": BASELINE_WEIGHTS["financial_health"],
        "effective_fh_weight": effective_weights.get("financial_health"),
        "fh_post_shrinkage_lock_status": (
            "LOCKED" if isinstance(effective_weights.get("financial_health"), (int, float))
            and abs(float(effective_weights.get("financial_health")) - 0.20) <= 1e-6
            else "NOT_LOCKED_AFTER_INDUSTRY_SHRINKAGE"
        ),
        "final_score": fd.get("final_score_canonical", fd.get("final_score", snap.get("final_score"))),
        "confidence_score": conf.get("confidence_score"),
        "conviction": conf.get("conviction"),
    }


def _value_status(p: Dict[str, Any]) -> str:
    if p.get("data_sufficiency") != "SUFFICIENT" or p.get("decision_grade") is not True:
        return "BLOCK"
    an = p.get("anomaly_count")
    out = p.get("outlier_count")
    con = p.get("consistency")
    if not isinstance(an, (int, float)) or not isinstance(out, (int, float)) or not isinstance(con, (int, float)):
        return "UNKNOWN"
    if out > 0 or an > 0 or con < 0.85:
        return "REVIEW"
    return "PASS"


def _weight_vector_matches_prior(p: Dict[str, Any], prior_weights: Mapping[str, Mapping[str, float]]) -> bool:
    """Reconcile applied industry weights against the actual profile baseline.

    The current industry_profile.resolve_effective_weights implementation
    blends the canonical industry's profile weights with its prior. It does
    not blend the selected economic-regime vector for recognized industries.
    This audit therefore checks the actual contract, not the legacy baseline.
    """
    industry = p.get("industry_key")
    actual = p.get("effective_weights") or {}
    if not industry or not actual:
        return False
    try:
        import industry_profile
        profile = industry_profile.get_profile(industry)
        if profile is None or not isinstance(profile.weights, Mapping):
            return False
        resolved = industry_profile.resolve_effective_weights(
            dict(profile.weights), industry, shrinkage_lambda=FROZEN_LAMBDA
        )
        expected = resolved.get("weights") if isinstance(resolved, dict) else None
        if not isinstance(expected, Mapping):
            return False
        for module in BASELINE_WEIGHTS:
            got = actual.get(module)
            exp = expected.get(module)
            if not isinstance(got, (int, float)) or not isinstance(exp, (int, float)):
                return False
            if abs(float(got) - float(exp)) > 0.001:
                return False
        return True
    except Exception:
        return False


def _shadow_regime_industry_weights(regime_profile: Optional[str], industry: Optional[str],
                                    prior_weights: Mapping[str, Mapping[str, float]]):
    """Build a diagnostic-only regime+industry candidate; never applied to score."""
    prior = prior_weights.get(industry) if industry else None
    if not isinstance(prior, Mapping):
        return None
    try:
        import core_base
        cfg = getattr(core_base, "DEFAULT_CONFIG", {})
        profiles = (((cfg or {}).get("economic_regime") or {}).get("weight_profiles") or {})
        regime = profiles.get(regime_profile)
    except Exception:
        regime = None
    if not isinstance(regime, Mapping) or not all(m in regime for m in BASELINE_WEIGHTS):
        return None
    # Keep frozen fh_weight=0.20; redistribute only the other four modules.
    base = {m: float(regime[m]) for m in BASELINE_WEIGHTS}
    other_sum = sum(v for m, v in base.items() if m != "financial_health")
    if other_sum <= 0:
        return None
    base["financial_health"] = 0.20
    for m in BASELINE_WEIGHTS:
        if m != "financial_health":
            base[m] = base[m] * 0.80 / other_sum
    blended = {m: (1.0 - FROZEN_LAMBDA) * base[m] + FROZEN_LAMBDA * float(prior[m])
               for m in BASELINE_WEIGHTS}
    # Re-lock FH after blending, then renormalize the remaining four weights.
    fh = blended["financial_health"]
    others = sum(v for m, v in blended.items() if m != "financial_health")
    if others <= 0:
        return None
    blended["financial_health"] = 0.20
    for m in BASELINE_WEIGHTS:
        if m != "financial_health":
            blended[m] = blended[m] * 0.80 / others
    return {m: round(blended[m], 6) for m in BASELINE_WEIGHTS}


def audit_universe(mode_a_by_symbol: Mapping[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Return universe and per-symbol evidence for the three deferred axes."""
    raw = {str(k): v for k, v in (mode_a_by_symbol or {}).items() if isinstance(v, dict)}
    rows = {k: _symbol_payload(v) for k, v in raw.items()}
    total = len(rows)
    industry_counts = Counter(r.get("industry_key") for r in rows.values() if r.get("industry_key"))
    priors = _priors()
    try:
        import industry_profile
        known_industries = set(industry_profile.DEFAULT_INDUSTRY_PROFILES)
    except Exception:
        known_industries = set(priors)

    per_symbol = {}
    value_counts = Counter()
    prior_match_count = 0
    valid_industry_count = 0
    for symbol, row in rows.items():
        value_status = _value_status(row)
        value_counts[value_status] += 1
        ind = row.get("industry_key")
        ind_valid = bool(ind and ind in known_industries and row.get("industry_source") == "user_input")
        valid_industry_count += int(ind_valid)
        prior_match = _weight_vector_matches_prior(row, priors)
        prior_match_count += int(prior_match)
        shadow_candidate = _shadow_regime_industry_weights(row.get("regime_profile"), ind, priors)
        current_weights = row.get("effective_weights") or {}
        candidate_delta = ({m: round(shadow_candidate[m] - float(current_weights[m]), 6)
                            for m in BASELINE_WEIGHTS
                            if isinstance(current_weights.get(m), (int, float))}
                           if shadow_candidate else None)
        n = industry_counts.get(ind, 0)
        regime_applied = row.get("regime_weights_applied_to_score") is True
        regime_status = "PASS" if row.get("regime_evidence") == "COMPLETE" and regime_applied else "RESTRICTED"
        # Classification can be valid while the applied prior weights remain
        # unvalidated; the axis therefore stays RESTRICTED until OOS evidence.
        industry_status = "RESTRICTED"
        if not ind_valid:
            industry_reason = "industry_key_missing_or_unrecognized"
        elif not prior_match:
            industry_reason = "industry_weight_vector_not_reconciled_to_frozen_lambda_prior"
        elif n < 5:
            industry_reason = "small_watchlist_peer_sample"
        else:
            industry_reason = "classification_valid_prior_applied_but_unvalidated"
        per_symbol[symbol] = {
            "weight_regime": {
                "status": regime_status,
                "regime_profile": row.get("regime_profile"),
                "inflation_regime": row.get("inflation_regime"),
                "annual_inflation": row.get("annual_inflation"),
                "regime_evidence": row.get("regime_evidence"),
                "available_inputs": row.get("available_regime_inputs"),
                "missing_inputs": row.get("missing_regime_inputs"),
                "regime_weights_applied_to_score": regime_applied,
                "applied_weight_source": row.get("applied_weight_source"),
                "reason": ("industry_profile_weights_override_regime_vector" if not regime_applied
                           else "regime_evidence_incomplete"),
                "shadow_candidate_weights": shadow_candidate,
                "shadow_candidate_delta_vs_current": candidate_delta,
                "shadow_candidate_status": "DIAGNOSTIC_ONLY_NOT_APPLIED" if shadow_candidate else "UNAVAILABLE",
                "shadow_candidate_policy": "75_percent_inflation_regime_vector_plus_25_percent_industry_prior; fh_weight_locked_at_0.20",
                "baseline_financial_health_weight": row.get("baseline_fh_weight"),
                "effective_financial_health_weight": row.get("effective_fh_weight"),
                "post_shrinkage_fh_lock_status": row.get("fh_post_shrinkage_lock_status"),
                "regime_weights_applied_to_score": regime_applied,
            },
            "industry_profile": {
                "status": industry_status,
                "industry_key": ind,
                "industry_source": row.get("industry_source"),
                "classification_valid": ind_valid,
                "classification_status": "PASS" if ind_valid else "UNKNOWN",
                "watchlist_peer_count": n,
                "sector_percentile_eligible": n >= 5,
                "industry_prior_present": ind in priors if ind else False,
                "weight_vector_matches_lambda_025_prior": prior_match,
                "weight_validation_status": "APPLIED_UNVALIDATED" if prior_match else "UNRESOLVED",
                "prior_weights": dict(priors.get(ind) or {}),
                "effective_weights": row.get("effective_weights"),
                "industry_profile_hash": row.get("industry_profile_hash"),
                "reason": industry_reason,
            },
            "value_integrity": {
                "status": value_status,
                "data_sufficiency": row.get("data_sufficiency"),
                "decision_grade": row.get("decision_grade"),
                "anomaly_count": row.get("anomaly_count"),
                "outlier_count": row.get("outlier_count"),
                "outlier_score": row.get("outlier_score"),
                "consistency": row.get("consistency"),
                "quality_consistency": row.get("quality_consistency"),
                "business_consistency": row.get("business_consistency"),
                "overall_quality": row.get("overall_quality"),
                "major_warning_ids": row.get("major_warning_ids"),
                "consistency_warnings_count": row.get("consistency_warnings_count"),
                "blockers": row.get("blockers"),
            },
        }

    regime_profiles = Counter(r.get("regime_profile") for r in rows.values())
    inflation_levels = Counter(r.get("inflation_regime") for r in rows.values())
    regime_evidence = Counter(r.get("regime_evidence") for r in rows.values())
    missing_regime_inputs = Counter(x for r in rows.values() for x in r.get("missing_regime_inputs", []))
    n_small_industries = {k: n for k, n in industry_counts.items() if n < 5}
    n_sector_eligible = sum(n for n in industry_counts.values() if n >= 5)

    weight_status = "PASS" if total and all(
        r.get("regime_evidence") == "COMPLETE" and r.get("regime_weights_applied_to_score") is True
        for r in rows.values()
    ) else "RESTRICTED"
    # APPLIED_UNVALIDATED priors cannot promote the industry axis to PASS,
    # even when every applied vector reconciles exactly to its formula.
    industry_status = "RESTRICTED"
    value_status = "PASS" if total and value_counts == Counter({"PASS": total}) else "RESTRICTED"

    return {
        "schema_version": "fis_three_axis_audit/v1",
        "module_version": MODULE_VERSION,
        "status": "RESTRICTED" if any(s != "PASS" for s in (weight_status, industry_status, value_status)) else "PASS",
        "symbols_checked": total,
        "axes": {
            "weight_regime": {
                "status": weight_status,
                "regime_profiles": dict(regime_profiles),
                "inflation_regimes": dict(inflation_levels),
                "regime_evidence": dict(regime_evidence),
                "missing_inputs": dict(missing_regime_inputs),
                "note": "The regime engine classifies inflation, but market trend, market breadth and FX are absent. For recognized industries, industry_profile.resolve_effective_weights applies industry profile weights plus the industry prior; the selected regime vector is not the final scoring weight vector. A separate regime+industry candidate is SHADOW only. Baseline fh_weight remains 0.20; post-shrinkage effective FH is reported separately.",
                "shadow_candidate_method": "75_percent_regime_vector_plus_25_percent_industry_prior; lock_financial_health_at_0.20_and_renormalize_other_modules",
                "shadow_candidate_application": "NOT_APPLIED",
            },
            "industry_profile": {
                "status": industry_status,
                "industry_counts": dict(industry_counts),
                "recognized_user_industry_assignments": valid_industry_count,
                "lambda_prior_vector_matches": prior_match_count,
                "lambda": FROZEN_LAMBDA,
                "prior_status": "APPLIED_UNVALIDATED",
                "sector_percentile_eligible_symbols": n_sector_eligible,
                "small_industry_groups": n_small_industries,
                "note": "Applied industry profile weights plus the 25% industry prior are reconciled against the canonical profile baseline. This confirms implementation consistency only; priors remain unvalidated. Watchlist counts support descriptive peer percentiles only, not statistical calibration of sector weights.",
            },
            "value_integrity": {
                "status": value_status,
                "symbol_status_counts": dict(value_counts),
                "data_sufficiency_counts": dict(Counter(r.get("data_sufficiency") for r in rows.values())),
                "note": "Current cross-sectional value checks use data_sufficiency plus source-quality anomaly/outlier/consistency diagnostics. PIT provenance is not required for this current snapshot comparison, but historical OOS claims remain unauthorized.",
            },
        },
        "symbols": per_symbol,
        "policy": {
            "no_score_or_weight_mutation": True,
            "no_pit_requirement_for_current_cross_section": True,
            "industry_peer_minimum_n": 5,
            "unvalidated_prior_cannot_be_promoted": True,
        },
    }


__all__ = ["MODULE_VERSION", "audit_universe"]
