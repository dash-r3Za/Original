# decision_attribution.py (v1.3.0)
"""
E-3 - Decision Attribution.

Goal:
    Separate the Decision Ledger from the Score Ledger.

    score_attribution   : how did the ECONOMIC SCORE move?
    decision_attribution: what INPUTS produced the DECISION?

    Both projections are complementary, not substitutes.

Contract:
    - Pure projection. No re-evaluation. No scoring.
    - Reads only canonical keys already present in result_dict.
    - Never raises on missing keys; returns None-safe fields.

Boundary:
    Do NOT interpret score_delta_total as decision_delta. The two
    ledgers are distinct. decision_attribution describes:
        - inputs  (gate, conviction, risk_level, stars_base, ...)
        - outputs (canonical_recommendation, decision_grade, ...)
        - applied_constraints (from decision_state.decision_constraints)
"""

from typing import Any, Dict, Optional

# app111: patch history
#   v1.1.0  baseline (F.3a: score_ledger + decision_ledger)
#   v1.2.0  + app106..app110 (conviction=0.0 preservation, wrong-type
#           guard, gate source consistency, stars fallback,
#           projection status marker)
# app150: patch history
#   v1.2.0  + app106..app110 (conviction, guard, gate, stars, status)
#   v1.3.0  + app148 (_SCORE_STAGES extended with after_finalize +
#           after_canonical_gate) — closes F-2
MODULE_VERSION = "v1.3.0"  # F.3a + Bug Fixes + F-2


# Order of pipeline stages that affect the SCORE (not the decision).
_SCORE_STAGES = (
    "after_policy",
    "after_interaction",
    "after_flags",
    "after_missing",
    "after_risk",
    "after_growth_recovery",
    "after_opportunity_booster",
    "after_constraint",
    # app148: pipeline now emits these (see app146/app147).
    # Closes F-2 — sum(stage_deltas) reconciles with score_delta_total.
    "after_finalize",
    "after_canonical_gate",
)


# MERGED (MERGE_B, 2026-10-27): canonical at utils._safe_float
from utils import _safe_float  # noqa: F401,F811


def _stage_deltas(score_pipeline: Dict[str, Any],
                  base_score: Optional[float]) -> tuple:
    """Compute per-stage deltas from consecutive score_pipeline keys.

    F.3c: returns (deltas, statuses).
      • statuses[stage] ∈ {NOT_EXECUTED, NOT_PRESENT, EXECUTED}
        - NOT_EXECUTED : stage key absent from score_pipeline
        - NOT_PRESENT  : key present but value None / non-numeric
        - EXECUTED     : key present with numeric value
          (delta may be None when base_score is missing, but
           status remains EXECUTED — the stage did run)
    """
    deltas: Dict[str, Optional[float]] = {}
    statuses: Dict[str, str] = {}
    prev = base_score
    for key in _SCORE_STAGES:
        if key not in score_pipeline:
            deltas[key] = None
            statuses[key] = "NOT_EXECUTED"
            continue
        cur = _safe_float(score_pipeline.get(key))
        if cur is None:
            deltas[key] = None
            statuses[key] = "NOT_PRESENT"
            continue
        if prev is None:
            deltas[key] = None
        else:
            deltas[key] = round(cur - prev, 4)
        statuses[key] = "EXECUTED"
        prev = cur
    return deltas, statuses


def build_decision_attribution(result_dict: Dict[str, Any]) -> Dict[str, Any]:
    """E-3: canonical decision attribution.

    Args:
        result_dict: canonical L1 result dict (contains score_pipeline,
            final_decision, decision_state, decision_confidence, risk_payload).

    Returns:
        dict with keys:
            base_score           - weighted module score (pre-effects)
            final_score          - canonical final score
            score_delta_total    - final - base, or None
            stage_deltas         - per-stage deltas from score_pipeline
            decision_inputs      - gate, conviction, risk_level, stars trio
            decision_output      - recommendation, grade, usable, stars_count
            decision_changed_by  - list of applied constraints
            separation_note      - human-readable scope reminder
    """
    if not isinstance(result_dict, dict):
        return _empty()

    # app107: wrong-type guard — contract promises "never raises"
    _raw = result_dict.get("score_pipeline")
    sp = _raw if isinstance(_raw, dict) else {}
    _raw = result_dict.get("final_decision")
    fd = _raw if isinstance(_raw, dict) else {}
    _raw = result_dict.get("decision_state")
    ds = _raw if isinstance(_raw, dict) else {}
    _raw = result_dict.get("decision_confidence")
    dc = _raw if isinstance(_raw, dict) else {}

    base_score = _safe_float(sp.get("weighted_module_score"))
    final_score = _safe_float(fd.get("final_score_canonical"))
    if final_score is None:
        final_score = _safe_float(result_dict.get("final_score_canonical"))

    score_delta_total: Optional[float] = None
    if base_score is not None and final_score is not None:
        score_delta_total = round(final_score - base_score, 4)

    stage_deltas, stage_status = _stage_deltas(sp, base_score)

    # R-13: reconciliation between sum(stage_deltas) and
    # score_delta_total. Detects silent drift when pipeline stages
    # are added/removed without updating decision_attribution.
    _sum_stage_deltas = sum(
        v for v in stage_deltas.values()
        if isinstance(v, (int, float))
    )
    _recon_delta = None
    _recon_ok = None
    _recon_tol = None
    if score_delta_total is not None:
        _recon_tol = max(0.01, 0.001 * abs(score_delta_total))
        _recon_delta = round(_sum_stage_deltas - score_delta_total, 4)
        _recon_ok = abs(_recon_delta) <= _recon_tol
    stage_reconciliation = {
        "sum_stage_deltas": round(_sum_stage_deltas, 4),
        "score_delta_total": score_delta_total,
        "diff": _recon_delta,
        "ok": _recon_ok,
        "tolerance": _recon_tol,
    }

    stars_block = ds.get("stars") or {}
    confidence_block = ds.get("confidence") or {}

    decision_inputs = {
        # app108: prefer ds-source gate (F.3b consistency with decision_usable)
        "gate": confidence_block.get("gate") or dc.get("gate"),
        # app106: preserve conviction=0.0 (falsy-safe precedence)
        "conviction": (
            dc.get("conviction")
            if dc.get("conviction") is not None
            else confidence_block.get("conviction")
        ),
        "risk_level": ds.get("risk_level"),
        "stars_base": stars_block.get("base"),
        # app109: fallback to top-level constraints.max_stars
        "stars_max_allowed": (
            stars_block.get("max_allowed")
            if stars_block.get("max_allowed") is not None
            else (result_dict.get("constraints") or {}).get("max_stars")
        ),
        "stars_final": stars_block.get("final"),
    }

    # F.3b: decision_usable is canonical in decision_state;
    # final_decision is a projection and used only as fallback.
    _decision_usable = ds.get("decision_usable")
    if _decision_usable is None:
        _decision_usable = fd.get("decision_usable")

    decision_output = {
        "canonical_recommendation": fd.get("canonical_recommendation"),
        "display_recommendation": fd.get("display_recommendation"),
        "decision_grade": fd.get("decision_grade"),
        "decision_usable": _decision_usable,
        "stars_count": fd.get("stars_count"),
    }

    decision_constraints = ds.get("decision_constraints") or []
    if not isinstance(decision_constraints, list):
        decision_constraints = []

    return {
        # app110: explicit projection status marker
        "_projection_status": "computed",
        "base_score": base_score,
        "final_score": final_score,
        "score_delta_total": score_delta_total,
        "stage_deltas": stage_deltas,
        "stage_status": stage_status,
        "stage_reconciliation": stage_reconciliation,
        "decision_inputs": decision_inputs,
        "decision_output": decision_output,
        "decision_changed_by": decision_constraints,
        # F.3a: explicit ledger split.
        # score_ledger    — how the ECONOMIC SCORE moved.
        # decision_ledger — what INPUTS produced the DECISION.
        "score_ledger": {
            "base": base_score,
            "final": final_score,
            "delta_total": score_delta_total,
            "stages": stage_deltas,
            "stage_status": stage_status,
            "stages_order": list(_SCORE_STAGES),
            "note": "F.3a: score_ledger tracks score movement only.",
        },
        "decision_ledger": {
            "inputs": decision_inputs,
            "output": decision_output,
            "changed_by": decision_constraints,
            "note": "F.3a: decision_ledger tracks decision inputs/outputs only.",
        },
        "separation_note": (
            "E-3: decision_attribution is separate from score_attribution. "
            "score_attribution describes how the ECONOMIC SCORE moved; "
            "decision_attribution describes what INPUTS led to the DECISION "
            "(gate, conviction, risk_level, stars, constraints). "
            "Do NOT interpret score_delta_total as decision_delta."
        ),
    }


def _empty() -> Dict[str, Any]:
    return {
        "base_score": None,
        "final_score": None,
        "score_delta_total": None,
        "stage_deltas": {},
        "stage_status": {},
        "stage_reconciliation": {},
        "decision_inputs": {},
        "decision_output": {},
        "decision_changed_by": [],
        "score_ledger": {},
        "decision_ledger": {},
        # app110: explicit projection status marker
        "_projection_status": "empty_fallback",
        "separation_note": "E-3: empty projection (invalid input).",
    }


__all__ = ["build_decision_attribution", "MODULE_VERSION"]
