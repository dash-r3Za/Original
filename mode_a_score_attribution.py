"""Mode A execution-time score attribution (non-scoring projection).

This module only projects scores/weights/stage values already produced by the
canonical pipeline. It never recalculates, modifies, or feeds back into score.
"""
from __future__ import annotations
from typing import Any, Dict, Optional
import math

MODULE_VERSION = "1.1.0-R1-SHADOW"

STAGES = (
    "after_policy", "after_interaction", "after_flags", "after_missing",
    "after_risk", "after_growth_recovery", "after_opportunity_booster",
    "after_constraint", "after_finalize", "after_canonical_gate",
)


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _module_score(value: Any) -> Optional[float]:
    if isinstance(value, dict):
        return _num(value.get("score"))
    return _num(value)


def build_mode_a_score_attribution(result: Dict[str, Any], tolerance: float = 0.02) -> Dict[str, Any]:
    """Create a traceable module + stage ledger from canonical output fields."""
    if not isinstance(result, dict):
        result = {}
    modules = result.get("module_scores") or {}
    weights = result.get("module_weights") or result.get("effective_weights") or {}
    pipeline = result.get("score_pipeline") or {}
    reconciliation = result.get("score_reconciliation") or {}
    raw_contributions = reconciliation.get("module_contributions_raw") if isinstance(reconciliation, dict) else None
    reconstruction_audit = result.get("reconstruction_audit") or {}
    if not isinstance(reconstruction_audit, dict): reconstruction_audit = {}
    audit_scores = reconstruction_audit.get("module_scores")
    audit_weights = reconstruction_audit.get("effective_weights")
    if not isinstance(audit_scores, dict): audit_scores = {}
    if not isinstance(audit_weights, dict): audit_weights = {}
    if not isinstance(modules, dict): modules = {}
    if not isinstance(weights, dict): weights = {}
    if not isinstance(pipeline, dict): pipeline = {}
    if not isinstance(raw_contributions, dict): raw_contributions = {}

    module_rows = {}
    missing = []
    weighted_sum = 0.0
    names = set(modules) | set(weights) | set(raw_contributions) | set(audit_scores) | set(audit_weights)
    for name in sorted(names):
        score = _num(audit_scores.get(name))
        if score is None:
            score = _module_score(modules.get(name))
        raw_entry = raw_contributions.get(name) if isinstance(raw_contributions.get(name), dict) else {}
        raw_score = _num(raw_entry.get("score_raw"))
        if raw_score is not None:
            score = raw_score
        weight = _num(audit_weights.get(name))
        if weight is None:
            weight = _num(raw_entry.get("weight"))
        if weight is None:
            weight = _num(weights.get(name))
        if weight is None and isinstance(modules.get(name), dict):
            weight = _num(modules[name].get("effective_weight"))
        # Never sum display-rounded weighted contributions when exact score
        # and weight are available. This avoids false PARTIAL_EVIDENCE caused
        # by summing 2-decimal UI projections instead of canonical values.
        contribution = (score * weight if score is not None and weight is not None
                        else _num(raw_entry.get("contribution")))
        if score is None or weight is None or contribution is None:
            missing.append(name)
            module_rows[name] = {
                "score": score, "effective_weight": weight,
                "weighted_points": None, "status": "INCOMPLETE_EVIDENCE",
            }
            continue
        weighted_sum += contribution
        module_rows[name] = {
            "score": score, "effective_weight": weight,
            "weighted_points": round(contribution, 8), "status": "COMPUTED",
        }

    base_score = _num(reconstruction_audit.get("weighted_module_score_engine"))
    if base_score is None:
        base_score = _num(reconstruction_audit.get("weighted_module_score_reconstructed"))
    if base_score is None:
        base_score = _num(pipeline.get("weighted_module_score"))
    if base_score is None:
        base_score = _num(pipeline.get("base_evidence"))
    module_recon_diff = None if base_score is None or missing else round(weighted_sum - base_score, 8)
    module_recon_ok = None if module_recon_diff is None else abs(module_recon_diff) <= tolerance

    stage_rows = {}
    previous = base_score
    unallocated_interval_open = False
    for stage in STAGES:
        if stage not in pipeline:
            stage_rows[stage] = {"status": "NOT_EMITTED", "score": None, "delta": None}
            unallocated_interval_open = True
            continue
        current = _num(pipeline.get(stage))
        if current is None:
            stage_rows[stage] = {"status": "NO_NUMERIC_VALUE", "score": None, "delta": None}
            unallocated_interval_open = True
            continue
        if unallocated_interval_open:
            stage_rows[stage] = {
                "status": "UNALLOCATED_INTERVAL", "score": current, "delta": None,
                "reason": "one_or_more_previous_stage_checkpoints_missing",
            }
            previous = current
            unallocated_interval_open = False
            continue
        delta = None if previous is None else round(current - previous, 8)
        stage_rows[stage] = {"status": "COMPUTED", "score": current, "delta": delta}
        previous = current

    final_score = _num(result.get("final_score_canonical"))
    if final_score is None:
        final_score = _num((result.get("final_decision") or {}).get("final_score_canonical"))
    stage_delta_sum = sum(row["delta"] for row in stage_rows.values()
                          if isinstance(row.get("delta"), (int, float)))
    stage_recon_diff = None if base_score is None or final_score is None else round(
        (base_score + stage_delta_sum) - final_score, 8
    )
    stage_recon_ok = None if stage_recon_diff is None else abs(stage_recon_diff) <= tolerance

    stage_complete = all(
        row.get("status") in {"COMPUTED", "NOT_EMITTED"} for row in stage_rows.values()
    ) and stage_recon_ok is True
    complete = not missing and module_recon_ok is True and stage_complete
    return {
        "schema_version": "1.0",
        "status": "COMPUTED" if complete else "PARTIAL_EVIDENCE",
        "source": "canonical_mode_a_runtime_projection",
        "scoring_effect": False,
        "module_contributions": module_rows,
        "module_contribution_sum": round(weighted_sum, 8) if not missing else None,
        "weighted_module_score": base_score,
        "module_reconstruction": {
            "difference": module_recon_diff, "passed": module_recon_ok,
            "tolerance": tolerance, "missing_modules": missing,
        },
        "stage_contributions": stage_rows,
        "final_score": final_score,
        "stage_reconstruction": {
            "sum_of_emitted_deltas": round(stage_delta_sum, 8),
            "difference": stage_recon_diff, "passed": stage_recon_ok,
            "tolerance": tolerance,
            "complete": stage_complete,
            "unallocated_stages": [k for k, v in stage_rows.items() if v.get("status") == "UNALLOCATED_INTERVAL"],
        },
        "limitations": [
            "Module weighted contributions and score-stage deltas are separate ledgers.",
            "A missing stage is reported as NOT_EMITTED; the next checkpoint is UNALLOCATED_INTERVAL and is not assigned the bridged delta.",
            "This projection does not infer causal factor-level effects absent from runtime evidence.",
        ],
    }
