# output_contract.py (v1.4.0 — F.6a)
"""
Output Contract — F.6a.

Defines REQUIRED keys per projection mode. Does NOT mutate output.

Modes:
    Mode A   — audit-grade; full trace; backend-raw
    Mode +   — analytical-plus; comparison-grade; lean
"""
from typing import Any, Dict, List

MODULE_VERSION = "v1.4.7-B2.11-UNIT-CONTRACT-DETAILS"  # PATCH25: Mode-A attribution domain enums + reconstruction semantics
CONTRACT_VERSION = "1.0"  # schema version of Mode A / Mode+ contract

# PATCH-S02 (Cycle 3): §17.6 SEMANTIC OUTPUT FIELDS classification.
# Distinct concepts (must NOT be conflated):
#   SEMANTIC_SCHEMA_VERSION            → meaning of fields (this constant)
#   OUTPUT_SERIALIZATION_SCHEMA_VERSION → format of output (CONTRACT_VERSION)
#   input_schema_version               → expected input format (config)
# Only SEMANTIC changes go into REPRODUCTION_KEY (§17.3).
SEMANTIC_SCHEMA_VERSION = "1.0"
OUTPUT_SERIALIZATION_SCHEMA_VERSION = CONTRACT_VERSION

# Mode A — audit-grade projection
MODE_A_KEYS: List[str] = [
    "metadata",
    "module_scores",
    "score_pipeline",
    "score_waterfall",
    "final_decision",
    "decision_state",
    "decision_confidence",
    "decision_attribution",
    "risk",
    "risk_details",
    "risk_payload",
    "confidence",
    "classification",
    "flags",
    "narrative",
    "runtime_evidence",
    "effect_ledger",
    "constraints",
    "stars_basis",
    "gate_rule",
    "config_context",          # F.6b-prep: audit-critical
    "decision_context",        # P2-07: DECISION_SEMANTICS F.2.c
]

# Mode + — analytical-plus projection
# app375 (2026-10-16): Removed score_summary, decision,
# qualitative from required keys. They were intentionally
# consolidated into headline by app18b. The contract now
# matches the production shape from
# gui_helpers.build_ai_analytical_plus_report.
MODE_PLUS_KEYS: List[str] = [
    "metadata",
    "headline",
    "key_metrics",
    "module_scores",
    "decision_context",   # P1-01: contract-required
    "risk",
    "derived_metrics",
    "real_economics",
]

OPTIONAL_A_KEYS: List[str] = [
    "input_data",
    "data_pipeline",
    "decision_trace_compact",
    "score_trend",
    "score_attribution",
    "reconstruction_audit",
    "final_score_path",
    "invariant_checks",
    "threshold_effects",
    "threshold_registry_snapshot",
    "selection",
    "trend",
    "rank_trajectory",
    "sector_rank_trajectory",
    "decision_features",
    "decision_state_machine",
    "comparison_integrity",
    "data_sufficiency",
    "proof_chain",
    # app18 (C-16): SE4-FINAL-001 — 36 undeclared keys
    "active_flags", "breadth", "classification_status",
    "comparable_score_context", "config_reference",
    "config_snapshot_full_available", "count_scope_declaration",
    "data_quality", "decision_impact_summary", "derived_metric_trace",
    "derived_metrics", "dynamic_weights", "effect_contracts",
    "effect_contracts_count", "effect_summary", "evidence_score",
    "factor_double_counting_audit", "fallbacks", "flag_counts",
    "flag_inventory", "flags_ownership", "interaction", "model_policy",
    "opportunity_state", "output_contract_validation", "policy_modifiers",
    "rank_context", "real_economics", "risk_floor_summary",
    "runtime_manifest", "score_snapshot", "threshold_effects_count",
    "threshold_registry_snapshot_count", "trend_audit", "unit_contract",
    "unit_contract_details",
    "unit_contract_details",
    "weight_profile_resolution",
    # Patch 3 v2: pipeline-produced audit fields for full reproduction
    "score_trail", "raw_module_scores", "raw_module_scores_meta",
    "input_fate", "eligibility_trace", "config_snapshot",
]

# app31 (F-143, D1=B): fields in this list are INTERNAL-ONLY.
# They are NOT part of the public Mode A / Mode+ output contract.
#
# `_comparison_trust` — provenance:
#   PRODUCER: orchestrator._result_to_dict sets it to None by
#             default (L~3883). NOT computed by the pipeline.
#   SETTER:   gui_display._copy_single_stock_summary (L~998)
#             injects a caller-provided value
#             ('verified'/'suspected'/'unverified') from the
#             comparison layer.
#   READER:   gui_helpers.build_ai_analytical_plus_report
#             (L~4496+).
#
# Rationale for NOT promoting to OPTIONAL_A_KEYS:
#   1. Name starts with `_` -> Python private-by-convention.
#   2. Value crosses a GUI boundary, not a pipeline boundary.
#   3. Handshake between GUI modules, not a reproducible
#      output field with an independent schema.
#
# Future rule: if a real external use case appears, promote a
# NON-underscore name (e.g. `comparison_trust`) to
# OPTIONAL_A_KEYS with an explicit schema. Do NOT add
# `_comparison_trust` itself.
INTERNAL_ONLY_KEYS: List[str] = ["_comparison_trust"]

OPTIONAL_PLUS_KEYS: List[str] = [
    "top_positive_drivers",
    "top_negative_drivers",
    "investment_profile",
    "data_quality",
    "flag_counts",
    "flag_inventory",
    "threshold_effects",
    "breadth",
    "opportunity",
    "score_trend",
    "score_attribution",
    "selection",
    "trend",
    "rank_trajectory",
    "sector_rank_trajectory",
    "decision_features",
    "decision_state_machine",
    "comparison_integrity",
    "data_sufficiency",
    "decision_agreement",
    "unit_map",
    "drivers_meta",
    "_reserved_note",
    "components_meta",
    # app18 (C-17): SE4-FINAL-002 — 4 undeclared keys
    "comparison_essentials", "output_type", "peer_context", "schema_version",
    "selection_rank_authority", "selection_rank_eligible_for_decision",
]


# F.6b-prep: canonical aliases (backward compat)
# IMP-08: use list() to avoid shared-mutation aliasing.
MODE_A_REQUIRED_KEYS: List[str] = list(MODE_A_KEYS)
MODE_PLUS_REQUIRED_KEYS: List[str] = list(MODE_PLUS_KEYS)
MODE_A_OPTIONAL_KEYS: List[str] = list(OPTIONAL_A_KEYS)
MODE_PLUS_OPTIONAL_KEYS: List[str] = list(OPTIONAL_PLUS_KEYS)


def threshold_audit_definition() -> Dict[str, Any]:
    """F.6b-prep: canonical aggregate for threshold_audit (future)."""
    return {
        "status": "placeholder",
        "components": [
            "threshold_registry_snapshot",
            "threshold_effects",
            "runtime_evidence.threshold_observations",
        ],
        "note": "future canonical aggregate; use components until implemented.",
    }


def required_keys(mode: str) -> List[str]:
    m = (mode or "").strip().upper()
    if m in ("A", "MODE_A"):
        return MODE_A_KEYS
    if m in ("+", "PLUS", "MODE_PLUS", "MODE+"):
        return MODE_PLUS_KEYS
    raise ValueError(f"Unknown mode: {mode!r}")


def optional_keys(mode: str) -> List[str]:
    m = (mode or "").strip().upper()
    if m in ("A", "MODE_A"):
        return OPTIONAL_A_KEYS
    if m in ("+", "PLUS", "MODE_PLUS", "MODE+"):
        return OPTIONAL_PLUS_KEYS
    raise ValueError(f"Unknown mode: {mode!r}")


# app10_phase6: valid status enum for status-bearing blocks
VALID_STATUS_VALUES = frozenset({
    "computed", "not_computed", "unavailable", "invalid", "error",
    "disabled", "partial", "no_data", "unknown", "not_applicable",
    "history_disabled", "insufficient_data", "no_rule_matched",
    "no_dimensions", "unexpected",
})

# app1 (contract semantics): data_sufficiency has its own status domain.
# data_sufficiency.py produces SUFFICIENT / PROVISIONAL / INSUFFICIENT
# (uppercase). _build_empty_result uses not_evaluated. These must NOT be
# validated against the general status enum.
BLOCK_STATUS_VALUES = {
    "score_attribution": frozenset({"COMPUTED", "PARTIAL_EVIDENCE", "UNAVAILABLE", "INVALID", "ERROR", "NOT_COMPUTED", "UNKNOWN"}),
    "comparison_integrity": frozenset({"computed", "not_computed", "unavailable", "invalid", "error", "partial", "unknown", "RESTRICTED", "FULL", "PARTIAL", "UNKNOWN", "NOT_APPLICABLE"}),
    "runtime_observability_summary": frozenset({"FULL", "PARTIAL", "NO_DATA", "error", "unavailable"}),
}

DATA_SUFFICIENCY_STATUS_VALUES = frozenset({
    "SUFFICIENT",
    "PROVISIONAL",
    "INSUFFICIENT",
    "UNKNOWN",
    "not_evaluated",
    "not_computed",
    "unavailable",
    "no_data",
})


def _validate_semantics(report: Dict[str, Any], mode: str) -> list:
    """app10_phase6: semantic checks beyond key presence.
    Returns list of {path, issue, ...}. Never raises.
    """
    issues = []

    # 1. Status enum for known status-bearing blocks
    _STATUS_BLOCKS = (
        "score_trend", "score_attribution", "comparison_integrity",
        "trend", "trend_audit", "rank_trajectory",
        "sector_rank_trajectory", "runtime_observability_summary",
        # app1: data_sufficiency split out — it has its own domain
    )
    _DATA_SUFFICIENCY_BLOCKS = ("data_sufficiency",)
    for _path in _STATUS_BLOCKS:
        _b = report.get(_path)
        if not isinstance(_b, dict):
            continue
        _st = _b.get("status")
        if _st is None:
            continue
        _allowed_statuses = BLOCK_STATUS_VALUES.get(_path, VALID_STATUS_VALUES)
        if _st not in _allowed_statuses:
            issues.append({
                "path": _path + ".status",
                "issue": "unknown_status_enum",
                "value": _st,
            })
        if _st == "computed":
            _non_status = [k for k in _b.keys() if k != "status"]
            if not _non_status:
                issues.append({
                    "path": _path,
                    "issue": "computed_but_no_payload",
                })

    # app1: validate data_sufficiency against its own domain
    for _path in _DATA_SUFFICIENCY_BLOCKS:
        _b = report.get(_path)
        if not isinstance(_b, dict):
            continue
        _st = _b.get("status")
        if _st is None:
            continue
        if _st not in DATA_SUFFICIENCY_STATUS_VALUES:
            issues.append({
                "path": _path + ".status",
                "issue": "unknown_status_enum",
                "value": _st,
            })

    # PATCH25: Mode-A score attribution has its own uppercase domain enum.
    # A COMPUTED attribution must not claim a failed module reconstruction.
    _sa = report.get("score_attribution")
    if isinstance(_sa, dict):
        _sa_status = _sa.get("status")
        _mr = _sa.get("module_reconstruction")
        if (_sa_status == "COMPUTED" and isinstance(_mr, dict)
                and _mr.get("passed") is False):
            issues.append({
                "path": "score_attribution.module_reconstruction",
                "issue": "computed_attribution_but_module_reconstruction_failed",
                "difference": _mr.get("difference"),
                "tolerance": _mr.get("tolerance"),
            })
        _sr = _sa.get("stage_reconstruction")
        if (_sa_status == "COMPUTED" and isinstance(_sr, dict)
                and _sr.get("passed") is False):
            issues.append({
                "path": "score_attribution.stage_reconstruction",
                "issue": "computed_attribution_but_stage_reconstruction_failed",
                "difference": _sr.get("difference"),
                "tolerance": _sr.get("tolerance"),
            })

    # 2. Score chain consistency
    _fd = (report.get("final_decision") or {}).get("final_score_canonical")
    _sp = (report.get("score_pipeline") or {}).get("final_score_canonical")
    _top = report.get("final_score_canonical")
    _vals = [_v for _v in (_fd, _sp, _top) if isinstance(_v, (int, float))
             and not isinstance(_v, bool)]
    if len(_vals) >= 2:
        if max(_vals) - min(_vals) > 1e-6:
            issues.append({
                "path": "score_chain",
                "issue": "score_mismatch",
                "values": {
                    "final_decision": _fd,
                    "score_pipeline": _sp,
                    "top_level": _top,
                },
            })

    # 3. Required blocks non-empty when present
    _NONEMPTY = ("final_decision", "score_pipeline", "module_scores",
                 "risk_payload")
    for _k in _NONEMPTY:
        if _k in report:
            _v = report.get(_k)
            if not isinstance(_v, dict) or not _v:
                issues.append({
                    "path": _k,
                    "issue": "required_block_empty",
                })

    # 4. decision_attribution self-consistency
    _da = report.get("decision_attribution")
    if isinstance(_da, dict) and _da.get("_projection_status") == "computed":
        _srec = _da.get("stage_reconciliation") or {}
        if isinstance(_srec, dict) and _srec.get("ok") is False:
            issues.append({
                "path": "decision_attribution.stage_reconciliation",
                "issue": "stage_delta_does_not_reconcile",
                "diff": _srec.get("diff"),
            })

    return issues


def validate_output(report: Any, mode: str = "A",
                    strict_semantics: bool = False) -> Dict[str, Any]:
    """Return {ok, mode, missing_required, present_optional, total_keys}.
    app10_phase6: strict_semantics adds semantic_issues / semantic_ok.
    """
    if not isinstance(report, dict):
        return {
            "ok": False,
            "mode": mode,
            "missing_required": [],
            "present_optional": [],
            "error": "report is not a dict",
        }

    try:
        req = required_keys(mode)
    except ValueError as e:
        return {
            "ok": False,
            "mode": mode,
            "missing_required": [],
            "present_optional": [],
            "error": str(e),
        }

    opt = OPTIONAL_PLUS_KEYS if mode.upper() in ("+", "PLUS", "MODE_PLUS", "MODE+") \
        else OPTIONAL_A_KEYS

    missing = [k for k in req if k not in report]
    present_opt = [k for k in opt if k in report]
    missing_opt = [k for k in opt if k not in report]

    result = {
        "ok": len(missing) == 0,
        "mode": mode,
        "contract_version": CONTRACT_VERSION,
        "missing_required": missing,
        "present_optional": present_opt,
        "missing_optional": missing_opt,
        "total_keys": len(report),
        "required_count": len(req),
        "optional_count": len(opt),
    }

    # app10_phase6: semantic validation opt-in
    if strict_semantics:
        try:
            _sem_issues = _validate_semantics(report, mode)
        except Exception as _e_sem:
            _sem_issues = [{
                "path": "_validator",
                "issue": "exception",
                "error": f"{type(_e_sem).__name__}: {_e_sem}",
            }]
        result["semantic_issues"] = _sem_issues
        result["semantic_ok"] = len(_sem_issues) == 0
        result["semantic_issue_count"] = len(_sem_issues)

    return result


def validate_analysis_summary(summary_report: Dict[str, Any],
                              strict_tiers: bool = False) -> Dict[str, Any]:
    """
    DBT-040 resolution: validate analysis_summary against Contract v1.6.0.

    Args:
        summary_report: the analysis_summary dict
        strict_tiers: if True, validates all 4 tiers; if False, only
                      required_in_output

    Returns:
        {ok, missing_required, extra_undeclared, json_only_present,
         tier_violations, encoding_ok, required_count, present_count}
    """
    REQUIRED_IN_OUTPUT = frozenset({
        "comparability_warnings", "current_state", "decision_evolution",
        "evidence_confidence", "final_diagnosis",
        "fundamental_reality_check", "improvement_quality",
        "improvement_signals", "module_trajectory", "risk_evolution",
        "score_trajectory", "weakness_signals", "why_score_changed",
        "vs_index", "vs_gold", "temporal_integrity", "analysis_windows",
    })
    JSON_ONLY = frozenset({
        "key_metrics_trust", "decision_overrides_projection",
        "momentum_decomposition", "rank_trajectory", "comparison_gate",
        "trend_metadata",
    })
    META_KEYS = frozenset({
        "schema_version", "contract_id", "symbol", "generated_at",
        "audience", "analysis_scope",
    })

    if not isinstance(summary_report, dict):
        return {"ok": False, "error": "not_a_dict"}

    present = set(summary_report.keys()) - META_KEYS
    missing = REQUIRED_IN_OUTPUT - present
    extra = present - REQUIRED_IN_OUTPUT - JSON_ONLY

    tier_violations = []
    if strict_tiers and extra:
        for k in extra:
            tier_violations.append({
                "key": k, "issue": "not_declared_in_any_tier",
            })

    # Nested current_state contract validation. Nullable fields must still
    # be present: absence and explicit null are different states.
    CURRENT_STATE_FIELDS = frozenset({
        "classification", "analytical_score", "evidence_quality", "gate",
        "percentile", "rank", "rank_universe", "recommendation",
        "risk_level", "risk_score", "score", "stars",
        "decision_grade_ascii", "decision_grade_stars",
        "decision_trust_level", "decision_grade",
    })
    _cs_raw = summary_report.get("current_state")
    cs = _cs_raw if isinstance(_cs_raw, dict) else {}
    current_state_missing = sorted(CURRENT_STATE_FIELDS - set(cs.keys()))

    # Encoding check
    encoding_ok = True
    dg = cs.get("decision_grade")
    dg_ascii = cs.get("decision_grade_ascii")
    if dg and not dg_ascii:
        if any(ord(c) > 127 for c in str(dg)):
            encoding_ok = False
            tier_violations.append({
                "key": "current_state.decision_grade_ascii",
                "issue": "missing_ascii_companion_for_unicode_field",
            })

    return {
        "ok": len(missing) == 0 and not current_state_missing and encoding_ok,
        "missing_required": sorted(missing),
        "current_state_missing": current_state_missing,
        "extra_undeclared": sorted(extra),
        "json_only_present": sorted(present & JSON_ONLY),
        "tier_violations": tier_violations,
        "encoding_ok": encoding_ok,
        "current_state_required_count": len(CURRENT_STATE_FIELDS),
        "current_state_present_count": len(CURRENT_STATE_FIELDS) - len(current_state_missing),
        "required_count": len(REQUIRED_IN_OUTPUT),
        "present_count": len(present & REQUIRED_IN_OUTPUT),
    }


__all__ = [
    "MODULE_VERSION",
    "CONTRACT_VERSION",
    "SEMANTIC_SCHEMA_VERSION",
    "OUTPUT_SERIALIZATION_SCHEMA_VERSION",
    "MODE_A_KEYS",
    "MODE_PLUS_KEYS",
    "OPTIONAL_A_KEYS",
    "OPTIONAL_PLUS_KEYS",
    "VALID_STATUS_VALUES",
    "required_keys",
    "validate_output",
    "validate_analysis_summary",
    "INTERNAL_ONLY_KEYS",
]
