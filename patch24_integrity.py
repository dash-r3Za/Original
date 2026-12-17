"""
PATCH24 shadow-only policy helpers.

This module formalizes output semantics without changing Production scoring.
It is intentionally side-effect free and safe for Python/Pydroid runtimes.
"""
from __future__ import annotations
import re
from typing import Any, Dict, Iterable, List

MODULE_VERSION = "v1.2.0-R1-P1"
PRODUCTION_SCORING_EFFECT = False


def is_valid_m_label(value: Any) -> bool:
    """M and M1..M999 are valid shared-axis labels; M00 is never valid."""
    return isinstance(value, str) and bool(
        re.fullmatch(r"M(?:[1-9][0-9]{0,2})?", value)
    )


def ordinal(value: Any):
    if not isinstance(value, str):
        return None
    m = re.fullmatch(r"M([1-9][0-9]{0,2})", value)
    return int(m.group(1)) if m else None


def audit_period_sequence(periods: Iterable[Any]) -> Dict[str, Any]:
    labels = []
    for item in periods or []:
        if isinstance(item, dict):
            label = item.get("period")
        else:
            label = item
        if isinstance(label, str) and label.strip():
            labels.append(label.strip())
    duplicates = sorted({x for x in labels if labels.count(x) > 1})
    ordinals = [ordinal(x) for x in labels]
    numeric = [x for x in ordinals if x is not None]
    order_violation = any(
        numeric[i] > numeric[i + 1] for i in range(len(numeric) - 1)
    )
    invalid = [x for x in labels if not is_valid_m_label(x)]
    return {
        "status": "INVALID" if duplicates or order_violation or invalid else "PASS",
        "labels": labels,
        "duplicate_periods": duplicates,
        "order_violation": bool(order_violation),
        "invalid_periods": invalid,
        "ordinal_order_check": "NOT_APPLICABLE_FOR_BARE_M" if "M" in labels else "APPLIED",
        "comparison_rule": "COMMON_M_LABEL_ONLY; HISTORY_LENGTH_IS_NOT_A_COMPARABILITY_GATE",
    }


def trend_history_eligibility(valid_period_count: int) -> Dict[str, Any]:
    try:
        n = max(0, int(valid_period_count))
    except (TypeError, ValueError):
        n = 0
    if n >= 4:
        status, eligible = "USABLE", True
    elif n == 3:
        status, eligible = "LIMITED", True
    elif n == 2:
        status, eligible = "PRELIMINARY", True
    else:
        status, eligible = "INSUFFICIENT_HISTORY", False
    return {
        "status": status,
        "eligible_for_trend_analysis": eligible,
        "valid_period_count": n,
        "minimum_usable_periods": 2,
        "standard_periods": 4,
        "limited_periods": 3,
        "preliminary_periods": 2,
        "note": "2 periods are preliminary; 3 limited; 4+ standard. Cross-symbol comparison uses common M identity, not total history length.",
    }


def rank_contract(current_state: Dict[str, Any], comparison_gate: Dict[str, Any]) -> Dict[str, Any]:
    cs = current_state if isinstance(current_state, dict) else {}
    gate = comparison_gate if isinstance(comparison_gate, dict) else {}
    raw = cs.get("raw_rank")
    diagnostic = cs.get("diagnostic_rank", cs.get("rank"))
    authority = str(cs.get("rank_authority") or "").upper()
    score_period = cs.get("score_period_key")
    rank_period = cs.get("rank_period_key")
    period_aligned = bool(score_period and rank_period and score_period == rank_period)
    allowed = (
        authority == "OFFICIAL_COMPARABLE_SNAPSHOT"
        and str(gate.get("status") or "").upper() == "PASS"
        and period_aligned
    )
    return {
        "raw_rank": raw,
        "diagnostic_rank": diagnostic,
        "official_rank": cs.get("official_rank") if allowed else None,
        "official_rank_authorized": bool(allowed),
        "official_rank_status": "AUTHORIZED" if allowed else "NOT_AUTHORIZED",
        "score_period_key": score_period,
        "rank_period_key": rank_period,
        "period_alignment_status": "ALIGNED" if period_aligned else "MISMATCH_OR_UNKNOWN",
        "rank_comparable": bool(cs.get("rank_comparable", False)) and period_aligned,
        "rank_period_mismatch_reason": None if period_aligned else "score_period_key_does_not_match_rank_period_key",
        "rule": "official_rank is null unless rank authority, comparison gate, and score/rank period alignment all pass",
    }


def decision_semantics(source: Dict[str, Any]) -> Dict[str, Any]:
    d = source if isinstance(source, dict) else {}
    return {
        "decision_classification": d.get("decision_classification"),
        "fundamental_classification": d.get("fundamental_classification"),
        "risk_classification": d.get("risk_classification", d.get("risk_level")),
        "recommendation": d.get("recommendation", d.get("canonical_recommendation")),
        "semantic_contract": "FOUR_INDEPENDENT_DIMENSIONS",
    }


def attribution_eligibility(attribution: Dict[str, Any]) -> Dict[str, Any]:
    a = attribution if isinstance(attribution, dict) else {}
    quality = str(a.get("attribution_quality", a.get("quality", ""))).lower()
    residual = a.get("residual_share")
    invalid = quality == "invalid"
    if isinstance(residual, (int, float)):
        invalid = invalid or abs(float(residual)) > 1.0
    reconstructed, total = a.get("reconstructed_delta"), a.get("delta_total")
    if isinstance(reconstructed, (int, float)) and isinstance(total, (int, float)):
        invalid = invalid or abs(float(reconstructed) - float(total)) > 0.05
    usable = not invalid and quality in {"high", "medium"}
    return {
        "status": "INVALID" if invalid else ("USABLE" if usable else "DIAGNOSTIC_ONLY"),
        "ai_causal_explanation_allowed": bool(usable),
        "score_feedback_allowed": False,
        "residual": a.get("residual"),
        "levels": ["MODULE", "FACTOR", "PIPELINE_EFFECT"],
    }


def key_metric_lineage(original: Any, reconstructed: Any, consumed: Any,
                       tolerance: float = 0.01) -> Dict[str, Any]:
    divergence = None
    if isinstance(original, (int, float)) and isinstance(reconstructed, (int, float)):
        divergence = abs(float(original) - float(reconstructed))
    status = "UNKNOWN"
    if divergence is not None:
        status = "DIVERGENT" if divergence > tolerance else "ALIGNED"
    return {
        "original_value": original,
        "reconstructed_value": reconstructed,
        "consumed_value": consumed,
        "divergence": divergence,
        "status": status,
        "scoring_effect": False,
    }


def common_m_periods(symbol_periods: Dict[str, Iterable[Any]]) -> List[str]:
    """Intersection of explicit M labels; never compare by history length."""
    sets = []
    for _, values in (symbol_periods or {}).items():
        labels = set()
        for value in values or []:
            label = value.get("period") if isinstance(value, dict) else value
            if is_valid_m_label(label):
                labels.add(label)
        sets.append(labels)
    if not sets:
        return []
    return sorted(set.intersection(*sets), key=lambda x: (ordinal(x) is None, ordinal(x) or 0, x))


def improvement_confirmation(source: Dict[str, Any]) -> Dict[str, Any]:
    """Classify improvement without allowing an unconfirmed signal to look healthy.

    No score/weight/threshold effect. Evidence is categorical and comes from the
    existing improvement-quality projection; no missing axis is imputed.
    """
    d = source if isinstance(source, dict) else {}
    magnitude = d.get("magnitude")
    breadth = d.get("breadth")
    persistence = d.get("persistence")
    fundamental = d.get("fundamental_confirmation", d.get("fundamental_improvement_support"))

    missing = []
    if magnitude in (None, ""):
        missing.append("magnitude")
    if not isinstance(breadth, dict) or not all(
            isinstance(breadth.get(k), (int, float)) and not isinstance(breadth.get(k), bool)
            for k in ("improving_count", "weakening_count", "total_count")) or float(breadth.get("total_count", 0)) <= 0:
        missing.append("breadth")
    if persistence in (None, ""):
        missing.append("persistence")
    if fundamental in (None, ""):
        missing.append("fundamental_confirmation")

    magnitude_state = str(magnitude or "").strip().lower()
    persistence_state = str(persistence or "").strip().lower()
    fundamental_state = str(fundamental or "").strip().lower()
    breadth_positive = False
    if "breadth" not in missing:
        breadth_positive = float(breadth["improving_count"]) > float(breadth["weakening_count"])

    magnitude_positive = magnitude_state in {"moderate", "high"}
    persistence_positive = persistence_state in {"moderate", "strong", "persistent", "true"}
    fundamental_positive = fundamental_state in {"moderate", "strong", "confirmed", "true"}
    fundamental_partial = fundamental_state in {"weak", "partial"}
    momentum_delta = d.get("momentum_delta")
    momentum_led = (d.get("momentum_led") is True or
                    (isinstance(momentum_delta, (int, float)) and not isinstance(momentum_delta, bool)
                     and float(momentum_delta) > 0 and not fundamental_positive))

    if missing:
        classification = "UNCONFIRMED_IMPROVEMENT"
    elif d.get("recovery") is True:
        classification = "RECOVERY"
    elif (magnitude_positive and breadth_positive and persistence_positive
          and fundamental_positive):
        classification = "HEALTHY_IMPROVEMENT"
    elif (magnitude_positive and persistence_positive and fundamental_partial):
        classification = "PARTIAL_FUNDAMENTAL_IMPROVEMENT"
    elif magnitude_positive and persistence_positive and momentum_led:
        classification = "MOMENTUM_LED_IMPROVEMENT"
    else:
        classification = "UNCONFIRMED_IMPROVEMENT"

    confirmed = classification == "HEALTHY_IMPROVEMENT"
    return {
        "status": "CONFIRMED" if confirmed else "HEURISTIC_OR_INCOMPLETE",
        "classification": classification,
        "magnitude": magnitude,
        "breadth": breadth,
        "persistence": persistence,
        "fundamental_confirmation": fundamental,
        "fundamental_confirmation_positive": fundamental_positive,
        "missing_evidence": missing,
        "decision_use": "DIAGNOSTIC_ONLY" if not confirmed else "EVIDENCE_SUPPORTED",
        "scoring_effect": False,
    }


def inflation_period_provenance(source: Dict[str, Any]) -> Dict[str, Any]:
    d = source if isinstance(source, dict) else {}
    required = ("source", "published_at", "as_of", "series_type", "period_start", "period_end")
    missing = [k for k in required if d.get(k) in (None, "")]
    return {
        "status": "VERIFIED_PROVENANCE" if not missing else "PROVENANCE_INCOMPLETE",
        "missing_fields": missing,
        "period_rates": d.get("period_rates") if isinstance(d.get("period_rates"), dict) else {},
        "no_implicit_conversion": True,
        "note": "Do not derive 3/6/9-month inflation from an annual rate without an explicit approved method and source.",
    }


def point_in_time_eligibility(source: Dict[str, Any]) -> Dict[str, Any]:
    d = source if isinstance(source, dict) else {}
    required = ("published_at", "retrieved_at", "revision_id", "source_id")
    missing = [k for k in required if d.get(k) in (None, "")]
    return {
        "current_computation_eligible": bool(d.get("current_value") is not None),
        "historical_pit_eligible": not missing,
        "status": "PIT_VERIFIED" if not missing else "PIT_INELIGIBLE",
        "missing_fields": missing,
    }


def override_record(source: Dict[str, Any]) -> Dict[str, Any]:
    d = source if isinstance(source, dict) else {}
    required = ("override_id", "previous_value", "new_value", "reason", "period", "source")
    missing = [k for k in required if d.get(k) in (None, "")]
    contract_status = d.get("_contract_status") or d.get("contract_status")
    status = ("INCOMPLETE" if missing else
              ("CONTRACT_AMBIGUITY" if str(contract_status or "").upper() == "CONTRACT_AMBIGUITY"
               else "CANONICAL"))
    return {
        "status": status,
        "override_id": d.get("override_id"),
        "previous_value": d.get("previous_value"),
        "new_value": d.get("new_value"),
        "reason": d.get("reason"),
        "period": d.get("period"),
        "source": d.get("source"),
        "contract_status": contract_status,
        "resolution_options": d.get("_contract_resolution_options") or d.get("resolution_options"),
        "resolution_reference": d.get("_resolution_reference") or d.get("resolution_reference"),
        "missing_fields": missing,
    }
