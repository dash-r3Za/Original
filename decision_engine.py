# decision_engine.py (v1.0.5 – Phase 11 Step 1)
"""
Decision State Machine — maps DecisionFeatures to one of 7 states.

P0-1: no decision is derived directly from rank/score.
Only DecisionFeatures (F-1..F-12) are the input.

Pure rule evaluation. No persistence. Never raises.
"""

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Dict, List, Optional

MODULE_VERSION = "v1.0.5"
SCHEMA_VERSION = "decision/v1"


class DecisionState(str, Enum):
    BUY_CANDIDATE = "BUY_CANDIDATE"
    HOLD = "HOLD"
    WATCH = "WATCH"
    DETERIORATING = "DETERIORATING"
    REDUCE = "REDUCE"
    EXIT = "EXIT"
    UNKNOWN = "UNKNOWN"


VALID_STATES = {s.value for s in DecisionState}


@dataclass
class DecisionResult:
    symbol: Optional[str] = None
    state: str = "UNKNOWN"
    matched_rule: Optional[str] = None
    blocked: bool = False
    block_reason: Optional[str] = None
    hysteresis_applied: bool = False
    previous_state: Optional[str] = None
    schema_version: str = SCHEMA_VERSION
    module_version: str = MODULE_VERSION
    errors: List[str] = field(default_factory=list)
    # P41 (F-6): DSM is an independent diagnostic layer. Its `state`
    # MUST NOT be confused with `final_decision.recommendation`,
    # which comes from the pipeline. Both are correct in their own
    # scope; the two-layer design is intentional.
    scope: str = "diagnostic"
    scope_note: str = (
        "decision_state_machine is post-analysis diagnostic. "
        "It is computed from decision_features and rules, "
        "INDEPENDENT of the pipeline recommendation. "
        "Do NOT treat `state` as a trading signal."
    )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# app51: canonical predicate grammar
VALID_PREDICATE_KEYS = frozenset(("eq", "in", "gte", "gt", "lte", "lt"))


def _eval_condition(features: Dict[str, Any], field: str,
                    spec: Dict[str, Any]) -> bool:
    """Evaluate one condition spec against one feature value.

    Phase B (app111): supports AND semantics when multiple keys present.
        {"gte": 0.40, "lt": 0.80} -> both must be true.
    Backward-compatible with single-key specs (previous behavior).

    app51: strict grammar. Unknown keys -> fail closed (False).
    """
    val = features.get(field)
    if not isinstance(spec, dict) or not spec:
        return False

    # app51: reject unknown keys (fail-closed, prevents "always true")
    if not set(spec.keys()).issubset(VALID_PREDICATE_KEYS):
        return False

    # eq / in: direct comparison
    if "eq" in spec:
        if val != spec["eq"]:
            return False
    if "in" in spec:
        allowed = spec["in"]
        if not isinstance(allowed, list):
            return False
        if val not in allowed:
            return False

    # numeric: every present key must pass
    if val is None:
        if any(k in spec for k in ("gte", "gt", "lte", "lt")):
            return False
        return True

    try:
        v = float(val)
    except (TypeError, ValueError):
        if any(k in spec for k in ("gte", "gt", "lte", "lt")):
            return False
        return True

    for key in ("gte", "gt", "lte", "lt"):
        if key not in spec:
            continue
        try:
            t = float(spec[key])
        except (TypeError, ValueError):
            return False
        if key == "gte" and not (v >= t):
            return False
        if key == "gt" and not (v > t):
            return False
        if key == "lte" and not (v <= t):
            return False
        if key == "lt" and not (v < t):
            return False

    return True


def evaluate_rules(features: Dict[str, Any],
                   rules: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """First-match-wins by priority (ascending). Returns matched rule or None."""
    if not isinstance(rules, list):
        return None
    try:
        ordered = sorted(rules, key=lambda r: r.get("priority", 999))
    except Exception:
        ordered = rules
    for rule in ordered:
        if not isinstance(rule, dict):
            continue
        conds = rule.get("conditions", {}) or {}
        if not isinstance(conds, dict):
            continue
        if not conds:
            return rule
        all_ok = True
        for field, spec in conds.items():
            if not _eval_condition(features, field, spec):
                all_ok = False
                break
        if all_ok:
            return rule
    return None


BLOCKING_AUDIT_STATUSES = {"FAIL", "UNVERIFIED"}
# app25: UNKNOWN model compatibility is not decision-grade.
BLOCKING_MODEL_COMPAT = {"UNKNOWN"}


def compute_decision_state(features: Dict[str, Any],
                           rules: List[Dict[str, Any]]) -> DecisionResult:
    """Map DecisionFeatures to a DecisionState. Never raises."""
    out = DecisionResult()
    try:
        if not isinstance(features, dict):
            out.errors.append("features not a dict")
            return out

        out.symbol = features.get("symbol")

        # Blocking: audit FAIL or UNVERIFIED → UNKNOWN
        audit = features.get("f12_audit_status")
        if isinstance(audit, str) and audit.upper() in BLOCKING_AUDIT_STATUSES:
            out.state = DecisionState.UNKNOWN.value
            out.matched_rule = "blocking_audit"
            out.blocked = True
            out.block_reason = f"audit_status={audit}"
            return out

        # app25: block on UNKNOWN model compatibility
        _mc = features.get("f17_model_compatibility")
        if isinstance(_mc, str) and _mc in BLOCKING_MODEL_COMPAT:
            out.state = DecisionState.UNKNOWN.value
            out.matched_rule = "blocking_model_compatibility"
            out.blocked = True
            out.block_reason = f"model_compatibility={_mc}"
            return out

        matched = evaluate_rules(features, rules)
        if matched is None:
            out.state = DecisionState.UNKNOWN.value
            out.matched_rule = None
            out.errors.append("no_rule_matched")
            return out

        state = matched.get("state", "UNKNOWN")
        if state not in VALID_STATES:
            out.errors.append(f"invalid_state:{state}")
            state = "UNKNOWN"

        out.state = state
        out.matched_rule = matched.get("id")
        return out
    except Exception as e:
        out.errors.append(f"{type(e).__name__}: {e}")
        out.state = DecisionState.UNKNOWN.value
        return out


def apply_hysteresis(new_state: str,
                      previous_state: Optional[str],
                      prior_confirmations: int,
                      confirmation_periods: int,
                      enable: bool = True) -> tuple:
    """Hysteresis: keep previous state unless new_state is confirmed N times.

    Returns (final_state, confirmations_count, hysteresis_applied).
    """
    if not enable or confirmation_periods <= 0:
        return new_state, 0, False
    if previous_state is None:
        return new_state, 1 if new_state else 0, False
    if new_state == previous_state:
        return new_state, 0, False
    # new state differs; count confirmations
    confirmations = int(prior_confirmations) + 1
    if confirmations >= confirmation_periods:
        return new_state, 0, False
    return previous_state, confirmations, True


def compute_decision_state_with_hysteresis(
    features: Dict[str, Any],
    rules: List[Dict[str, Any]],
    previous_state: Optional[str] = None,
    prior_confirmations: int = 0,
    confirmation_periods: int = 2,
    enable_hysteresis: bool = True,
) -> DecisionResult:
    """Wrapper around compute_decision_state that applies hysteresis."""
    base = compute_decision_state(features, rules)
    if base.blocked:
        return base
    final, conf, applied = apply_hysteresis(
        base.state, previous_state, prior_confirmations,
        confirmation_periods, enable_hysteresis
    )
    if applied:
        base.hysteresis_applied = True
        base.previous_state = previous_state
        base.state = final
        base.errors.append(f"hysteresis_confirmations:{conf}")
    return base


__all__ = [
    "MODULE_VERSION", "SCHEMA_VERSION",
    "DecisionState", "VALID_STATES", "DecisionResult",
    "evaluate_rules",
    "compute_decision_state",
    "compute_decision_state_with_hysteresis",
    "apply_hysteresis",
    "BLOCKING_AUDIT_STATUSES",
]
