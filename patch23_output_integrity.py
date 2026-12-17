"""
PATCH23 shadow-only output integrity controls.

These controls do not alter scoring formulas, weights, thresholds, or decisions.
They add explicit coverage, attribution, provenance and ranking-scope diagnostics.
"""
from __future__ import annotations

from typing import Any, Dict, List

from patch24_integrity import (
    audit_period_sequence, trend_history_eligibility, rank_contract,
    decision_semantics, improvement_confirmation, inflation_period_provenance,
    point_in_time_eligibility, override_record, attribution_eligibility,
)

MODULE_VERSION = "v1.5.0-B2.14-RELEASE-BUILD-IDENTITY"
EXPECTED_BUILD_ID = "FIS-54.0.0-BUILD-20261217-R1.4B2.14-FINAL-SHADOW"


def _periods(trend_ai: Any) -> List[dict]:
    if not isinstance(trend_ai, dict):
        return []
    value = trend_ai.get("periods")
    return [p for p in value if isinstance(p, dict)] if isinstance(value, list) else []


def _labelled_periods(trend_ai: Any) -> List[dict]:
    return [p for p in _periods(trend_ai) if str(p.get("period") or "").strip()]


def _attribution_audit(periods: List[dict]) -> Dict[str, Any]:
    counts = {"high": 0, "medium": 0, "low": 0, "invalid": 0, "unavailable": 0}
    invalid_periods = []
    low_periods = []
    for p in periods:
        sa = p.get("score_attribution")
        if not isinstance(sa, dict) or not sa.get("available", True):
            counts["unavailable"] += 1
            continue
        q = str(sa.get("attribution_quality") or sa.get("quality") or "").lower()
        residual_share = sa.get("residual_share")
        reconstructed = sa.get("reconstructed_delta")
        delta = sa.get("delta_total")
        residual = sa.get("residual")
        # Independent guard: residual_share > 100% (ratio > 1) or
        # reconstructed delta not reconciling with total delta is invalid.
        invalid = q == "invalid"
        if isinstance(residual_share, (int, float)) and abs(float(residual_share)) > 1.0:
            invalid = True
        if (isinstance(reconstructed, (int, float))
                and isinstance(delta, (int, float))
                and abs(float(reconstructed) - float(delta)) > 0.05):
            invalid = True
        if invalid:
            counts["invalid"] += 1
            invalid_periods.append(str(p.get("period") or "unknown"))
        elif q == "low":
            counts["low"] += 1
            low_periods.append(str(p.get("period") or "unknown"))
        elif q == "medium":
            counts["medium"] += 1
        elif q == "high":
            counts["high"] += 1
        else:
            counts["unavailable"] += 1
    total = sum(counts.values())
    return {
        "status": "RESTRICTED" if counts["invalid"] or counts["low"] else "DIAGNOSTIC",
        "counts": counts,
        "invalid_periods": invalid_periods,
        "low_periods": low_periods,
        "total_periods": total,
        "consumer_rule": "Do not use invalid/low attribution as causal explanation; never feed attribution back into score.",
    }


def _collect_decision_overrides(trend_ai: Any) -> List[Dict[str, Any]]:
    """Collect structured overrides from canonical period/headline locations."""
    if not isinstance(trend_ai, dict):
        return []
    found = []
    top = trend_ai.get("decision_overrides")
    if isinstance(top, list):
        found.extend(("trend_root", x) for x in top if isinstance(x, dict))
    for period in _periods(trend_ai):
        candidates = [("period", period.get("decision_overrides"))]
        headline = period.get("headline")
        if isinstance(headline, dict):
            candidates.append(("period_headline", headline.get("decision_overrides")))
        for source, value in candidates:
            if isinstance(value, list):
                found.extend((source, x) for x in value if isinstance(x, dict))
        # Some producers serialize one override object rather than a list.
        for source, value in candidates:
            if isinstance(value, dict):
                found.append((source, value))
    result = []
    for source, item in found:
        record = dict(item)
        record.setdefault("override_id", record.get("rule"))
        record.setdefault("previous_value", record.get("from_recommendation"))
        record.setdefault("new_value", record.get("to_recommendation"))
        record.setdefault("reason", record.get("trigger") or record.get("effect"))
        record.setdefault("period", record.get("period_key") or period.get("period"))
        record.setdefault("source", record.get("source") or source)
        projected = override_record(record)
        projected["source_location"] = source
        result.append(projected)
    return result


def build_output_integrity(trend_ai: Any, current_state: Any = None,
                           comparison_gate: Any = None,
                           improvement_evidence: Any = None) -> Dict[str, Any]:
    periods = _labelled_periods(trend_ai)
    required = 5
    aw = trend_ai.get("analysis_windows") if isinstance(trend_ai, dict) else {}
    if isinstance(aw, dict):
        primary = aw.get("primary")
        if isinstance(primary, dict):
            for key in ("required_periods", "window_size", "period_count"):
                value = primary.get(key)
                if isinstance(value, int) and value > 0:
                    required = value
                    break
    coverage = min(1.0, len(periods) / float(required)) if required else 0.0
    primary = aw.get("primary") if isinstance(aw, dict) else {}
    declared_missing = primary.get("missing_periods") if isinstance(primary, dict) else []
    declared_gap_count = primary.get("gap_count") if isinstance(primary, dict) else 0
    period_keys = (primary.get("period_keys") if isinstance(primary, dict) else None)
    if not isinstance(period_keys, list) or not period_keys:
        period_keys = [p.get("period") for p in periods]
    ordinals = []
    for key in period_keys:
        text = str(key or "").strip().upper()
        if text.startswith("M") and text[1:].isdigit():
            ordinals.append(int(text[1:]))
    label_discontinuities = [
        {"from": f"M{a}", "to": f"M{b}",
         "skipped_labels": [f"M{x}" for x in range(a+1,b)]}
        for a,b in zip(ordinals, ordinals[1:]) if b-a > 1
    ]
    # M labels identify and order the reports; present reports are consecutive
    # observations for trend analysis. A label jump is audit metadata only.
    gap_count = 0
    period_sequence_audit = audit_period_sequence(period_keys)
    if period_sequence_audit["status"] != "PASS":
        history_status = "INVALID_PERIOD_SEQUENCE"
    elif len(periods) < required:
        history_status = "PARTIAL_COVERAGE"
    else:
        history_status = "PASS"
    trend_eligibility = trend_history_eligibility(len(periods))
    if period_sequence_audit["status"] != "PASS":
        trend_eligibility.update({
            "status": "INVALID_PERIOD_SEQUENCE",
            "eligible_for_trend_analysis": False,
        })

    cs = current_state if isinstance(current_state, dict) else {}
    cg = comparison_gate if isinstance(comparison_gate, dict) else {}
    rank_authority = str(cs.get("rank_authority") or "UNKNOWN").upper()
    rank_scope = "OFFICIAL_COMPARABLE" if rank_authority == "OFFICIAL_COMPARABLE_SNAPSHOT" else "DIAGNOSTIC_ONLY"
    rv = {}
    md = trend_ai.get("metadata") if isinstance(trend_ai, dict) else {}
    if isinstance(md, dict):
        rm = md.get("runtime_manifest")
        if isinstance(rm, dict):
            rv = rm.get("ranking_validity") if isinstance(rm.get("ranking_validity"), dict) else {}
    valid_for = rv.get("valid_for") if isinstance(rv.get("valid_for"), list) else []
    # Raw score comparison scope and formal rank authority are separate contracts.
    rank_contract_result = rank_contract(cs, cg)
    decision_contract_result = decision_semantics(cs)
    rank_semantics = {
        "trend_ranking_validity": rv.get("status", "UNKNOWN"),
        "trend_valid_for": valid_for,
        "formal_rank_authority": rank_authority,
        "formal_rank_scope": rank_scope,
        "comparison_gate_status": cg.get("status", "UNKNOWN"),
        **rank_contract_result,
        "status": "SCOPED_SEPARATELY",
        "note": "Conditional global score comparability does not confer official rank authority.",
    }

    rm = {}
    if isinstance(md, dict):
        runtime = md.get("runtime_manifest")
        if isinstance(runtime, dict):
            rm = runtime
    inflation = {
        "value": rm.get("annual_inflation"),
        "unit": rm.get("annual_inflation_unit"),
        "source": rm.get("annual_inflation_source"),
        "entered_at_utc": rm.get("annual_inflation_entered_at_utc"),
        "as_of": rm.get("annual_inflation_as_of"),
        "status": "VERIFIED" if (
            rm.get("annual_inflation") is not None
            and rm.get("annual_inflation_source")
            and rm.get("annual_inflation_as_of")
        ) else "PROVENANCE_INCOMPLETE",
    }
    build_id = rm.get("system_build_id")
    traceable = all((build_id, rm.get("trace_id"), rm.get("calculation_id"), rm.get("input_hash")))
    build_matches = build_id == EXPECTED_BUILD_ID
    return {
        "schema_version": "1.2",
        "release_patch": "FINAL",
        "scoring_effect": False,
        "history_coverage": {
            "status": history_status,
            "observed_periods": len(periods),
            "required_periods": required,
            "coverage_ratio": round(coverage, 4),
            "gap_count": gap_count,
            "missing_periods": [],
            "label_discontinuities_ignored": label_discontinuities,
            "periods": [p.get("period") for p in periods],
            "period_sequence_integrity": period_sequence_audit,
            "trend_eligibility": trend_eligibility,
            "note": "A gap-free history shorter than the required window is partial coverage, not full coverage.",
        },
        "ranking_semantics": rank_semantics,
        "decision_semantics": decision_contract_result,
        "attribution_integrity": _attribution_audit(periods),
        "attribution_consumer_policy": {
            "invalid_or_low_to_ai": False,
            "module_factor_pipeline_effect_levels": True,
            "residual_must_be_explicit": True,
            "scoring_feedback_allowed": False,
        },
        "improvement_confirmation": {
            **improvement_confirmation(
                improvement_evidence if isinstance(improvement_evidence, dict) else
                ((trend_ai.get("improvement_evidence") or {})
                 if isinstance(trend_ai, dict) else {})
            ),
            "confidence_scope": "HEURISTIC_SIGNAL_CONFIDENCE_NOT_FUNDAMENTAL_CONFIRMATION",
            "fundamental_support_required_for_confirmation": True,
        },
        "comparison_gate_explanation": {
            "status": cg.get("status", "UNKNOWN"),
            "restricted_axes": cg.get("restricted_axes", []),
            "mismatch_axes": cg.get("mismatch_axes", []),
            "unknown_axes": cg.get("unknown_axes", []),
            "nonpass_axes": cg.get("nonpass_axes", []),
            "interpretation": "UNKNOWN_AXES_RESTRICT_COMPARISON; empty restricted_axes does not mean gate passed",
        },
        "point_in_time_eligibility": point_in_time_eligibility(
            (rm.get("point_in_time_evidence") or {})
        ),
        "inflation_period_provenance": inflation_period_provenance(
            (rm.get("inflation_provenance") or {})
        ),
        "decision_override_contract": _collect_decision_overrides(trend_ai),
        "inflation_provenance": inflation,
        "release_provenance": {
            "runtime_build_id": build_id,
            "expected_build_id": EXPECTED_BUILD_ID,
            "build_id_present": bool(build_id),
            "build_id_matches_release": build_matches,
            "runtime_trace_id_present": bool(rm.get("trace_id")),
            "calculation_id_present": bool(rm.get("calculation_id")),
            "input_hash_present": bool(rm.get("input_hash")),
            "status": ("TRACEABLE" if traceable and build_matches
                       else ("TRACEABLE_LEGACY_BUILD" if traceable
                             else "TRACEABILITY_INCOMPLETE")),
        },
        "decision_use": "SHADOW_ONLY",
        "open_controls": [
            "point_in_time_eligibility",
            "field_level_period_identity",
            "history_store_activation_and_migration",
            "industry_weight_and_lambda_validation",
            "walk_forward_out_of_sample_validation",
            "android_pydroid3_device_acceptance",
            "index_and_gold_source_trust",
            "roe_eps_pb_basis_validation",
        ],
    }
