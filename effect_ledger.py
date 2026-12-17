# effect_ledger.py (v1.34 – F‑41 Extended Schema + F‑11 Unknown Effect + F‑44 Structural Gate + D-1 record/effect split)
"""
Effect Ledger – نسخه ۱.۳۴

اصلاحات این نسخه (R31):
- F‑44: افزودن ۳ Effect برای Structural Gates:
    EFF_STRUCTURAL_GATE_LEVERAGE, EFF_STRUCTURAL_GATE_ROE, EFF_STRUCTURAL_GATE_CASH_QUALITY
- F‑41: گسترش EffectRecord با ۱۴ فیلد رسمی (root_cause_id, source, source_field,
  source_type, direction, severity, raw_impact, applied_impact, effect_unit,
  role, diagnostic_only, effect_owner, evidence_id, calculation_id).
- F‑11: افزودن KNOWN_EFFECT_IDS + هشدار برای Effectهای ناشناخته در runtime.
- F‑41: اعتبارسنجی سختگیرانه در record_factor_event (status, effect numeric,
  duplicate trace_id, snapshot immutable).
- افزودن کلاس‌های InvalidFactorEventError و DuplicateTraceIdError.
- F‑40: MODULE_VERSION = "v1.31", LEDGER_VERSION = "v1.31".

اصلاحات نسخه ۱.۳۰ (حفظ‌شده):
- F‑40: MODULE_VERSION + LEDGER_VERSION.

اصلاحات نسخه ۱.۲۹-F38Fix (حفظ‌شده):
- افزودن EFF_GROWTH_STABILITY_LOW_RISK برای هم‌راستایی با THR_GROWTH_STABILITY_LOW.

اصلاحات نسخه ۱.۲۸ (حفظ‌شده):
- حذف Effectهای volume_reliance/inventory_health.
- افزودن EffectRecord و EffectLedger Runtime.
"""

import numpy as np
from typing import Dict, Any, List, Optional, Set
from dataclasses import dataclass, field, asdict
import uuid
from datetime import datetime, timezone

# Import FactorEvent from factor_registry (در صورت وجود)

from contracts import FactorEvent  # F‑45: canonical


# =============================================================================
# ✅ F‑40: نسخه رسمی
# =============================================================================
MODULE_VERSION = "v1.35"  # D-1: split record_id from effect_id
LEDGER_VERSION = "v1.35"  # D-1: aligned with MODULE_VERSION


# =============================================================================
# ✅ F‑41: Exceptions برای EffectLedger
# =============================================================================
class InvalidFactorEventError(Exception):
    """Raised when a FactorEvent fails validation before recording."""
    pass


class DuplicateTraceIdError(Exception):
    """Raised when attempting to record a FactorEvent with a duplicate trace_id."""
    pass


def _to_native(value):
    """Convert numpy types to native Python types recursively."""
    if isinstance(value, (np.bool_,)):
        return bool(value)
    elif isinstance(value, (np.integer,)):
        return int(value)
    elif isinstance(value, (np.floating,)):
        return float(value)
    elif isinstance(value, np.ndarray):
        return value.tolist()
    elif isinstance(value, dict):
        return {k: _to_native(v) for k, v in value.items()}
    elif isinstance(value, (list, tuple)):
        return [_to_native(v) for v in value]
    return value


EFFECT_LEDGER_SCHEMA_VERSION = "1.35"  # R1: aligned with MODULE_VERSION

EFFECT_LEDGER: Dict[str, Dict[str, Any]] = {}

# انواع اثر عددی
NUMERIC_EFFECT_TYPES = {
    "numeric",
    "score_cap",
    "star_cap",
    "star_rating",
    "policy_modifier",
    "risk_modifier",
    "risk",
    "risk_critical",
    "confidence_modifier",
    "score_set",
    "constraint",
    "weight_adjustment",
    "flag",
    "pipeline_adjustment",
}

CATEGORICAL_EFFECT_TYPES = {
    "classification",
    "gate",
    "gate_boundary",
    "risk_level",
    "diagnostic",
    "branch_selection",
}


def _add_effect(
    *,
    effect_id: str,
    effect_type: str,
    owner: str,
    target_layer: str,
    target_field: str,
    operation: Optional[str],
    magnitude: Optional[Any],
    source_thresholds: List[str],
    diagnostic_only: bool = False,
    double_count_group: str = "",
    historical_testable: bool = True,
    depends_on: Optional[List[str]] = None,
    test_metric: Optional[str] = "forward_return_12m",
    test_period: Optional[str] = "12M",
    test_direction: Optional[str] = None,
    notes: Optional[str] = None,
    source_location: Optional[str] = None,
) -> None:
    if diagnostic_only:
        numeric_effect = False
    else:
        numeric_effect = effect_type in NUMERIC_EFFECT_TYPES

    magnitude = _to_native(magnitude)
    source_thresholds = _to_native(source_thresholds)

    EFFECT_LEDGER[effect_id] = {
        "effect_id": effect_id,
        "effect_type": effect_type,
        "owner": owner,
        "target_layer": target_layer,
        "target_field": target_field,
        "operation": operation,
        "magnitude": magnitude,
        "source_thresholds": source_thresholds,
        "diagnostic_only": diagnostic_only,
        "numeric_effect": numeric_effect,
        "verification": {
            "declared": True,
            "code_found": False,
            "runtime_observed": False,
            "effect_observed": False,
            "source_location": source_location,
        },
        "double_count_group": double_count_group,
        "historical_testable": historical_testable,
        "depends_on": depends_on or [],
        "test_metric": test_metric,
        "test_period": test_period,
        "test_direction": test_direction,
        "notes": notes,
    }


# =============================================================================
# Debt/Asset Effects
# =============================================================================
_add_effect(
    effect_id="EFF_FLAG_DEBT_HIGH",
    effect_type="diagnostic",
    owner="FlagEngine",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_DEBT_ASSET_FLAG_HIGH"],
    diagnostic_only=True,
    double_count_group="capital_structure_debt",
    notes="Debt/Asset > 55% diagnostic flag (no numeric penalty)",
    test_metric="max_drawdown_12m",
    test_period="12M",
    test_direction="lower_better",
)

_add_effect(
    effect_id="EFF_RISK_DEBT_HIGH_DIAGNOSTIC",
    effect_type="diagnostic",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.leverage",
    operation=None,
    magnitude=None,
    source_thresholds=["THR_DEBT_ASSET_RISK_HIGH"],
    diagnostic_only=True,
    double_count_group="capital_structure_debt",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="As of R12.4, debt_high floor has no numeric effect.",
)

_add_effect(
    effect_id="EFF_FH_DEBT_HIGH_CAP",
    effect_type="score_cap",
    owner="FinancialHealthAnalyzer",
    target_layer="module_score",
    target_field="financial_health.raw_score",
    operation="cap_score",
    magnitude=30,
    source_thresholds=["THR_DEBT_ASSET_FH_HIGH"],
    diagnostic_only=False,
    double_count_group="capital_structure_debt",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
)

_add_effect(
    effect_id="EFF_POLICY_DEBT_HIGH",
    effect_type="policy_modifier",
    owner="PolicyEngine",
    target_layer="module_score",
    target_field="profitability.score, growth.score",
    operation="multiply",
    magnitude=0.95,
    source_thresholds=["THR_DEBT_ASSET_POLICY_HIGH"],
    diagnostic_only=False,
    double_count_group="capital_structure_debt",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
)

_add_effect(
    effect_id="EFF_CONSTRAINT_DEBT_CRITICAL",
    effect_type="star_cap",
    owner="ConstraintEngine",
    target_layer="final_decision",
    target_field="max_stars",
    operation="cap_stars",
    magnitude={"max_stars": 2},
    source_thresholds=["THR_DEBT_ASSET_CONSTRAINT_CRITICAL"],
    diagnostic_only=False,
    double_count_group="capital_structure_debt",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Constraint فقط ستاره را محدود می‌کند.",
)

_add_effect(
    effect_id="EFF_RISK_DEBT_CRITICAL",
    effect_type="risk_critical",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_level",
    operation="set_risk_level",
    magnitude="critical",
    source_thresholds=["THR_DEBT_ASSET_RISK_CRITICAL"],
    diagnostic_only=True,
    double_count_group="capital_structure_debt",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Currently in diagnostic path; risk floor no longer numeric.",
)

_add_effect(
    effect_id="EFF_FLAG_DEBT_CRITICAL",
    effect_type="diagnostic",
    owner="FlagEngine",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_FLAG_DEBT_CRITICAL"],
    diagnostic_only=True,
    double_count_group="capital_structure_debt",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Critical flag for debt >= 100% (diagnostic only)",
)


# =============================================================================
# PE Effects
# =============================================================================
_add_effect(
    effect_id="EFF_FLAG_PE_HIGH",
    effect_type="diagnostic",
    owner="FlagEngine",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_PE_FLAG_HIGH_WARNING"],
    diagnostic_only=True,
    double_count_group="valuation_risk",
    notes="Diagnostic flag for high PE.",
    test_metric=None,
    test_period=None,
    historical_testable=False,
)

_add_effect(
    effect_id="EFF_RISK_PE_HIGH",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="valuation_risk",
    operation="add_risk_points",
    magnitude=8,
    source_thresholds=["THR_PE_RISK_HIGH"],
    diagnostic_only=False,
    double_count_group="valuation_risk",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
)

_add_effect(
    effect_id="EFF_RISK_PE_VERY_HIGH",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="valuation_risk",
    operation="add_risk_points",
    magnitude=15,
    source_thresholds=["THR_PE_RISK_VERY_HIGH"],
    diagnostic_only=False,
    double_count_group="valuation_risk",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
)

_add_effect(
    effect_id="EFF_OPPORTUNITY_PE_MAX",
    effect_type="diagnostic",
    owner="OpportunityBooster",
    target_layer="opportunity",
    target_field="opportunity_state",
    operation=None,
    magnitude=None,
    source_thresholds=["THR_PE_OPPORTUNITY_MAX"],
    diagnostic_only=True,
    double_count_group="valuation_risk",
    historical_testable=False,
    test_metric=None,
    test_period=None,
)


# =============================================================================
# ValuationAnalyzer PE Effects
# =============================================================================
_add_effect(
    effect_id="EFF_VAL_PE_NEGATIVE",
    effect_type="score_set",
    owner="ValuationAnalyzer",
    target_layer="module_score",
    target_field="valuation.pe_score",
    operation="set",
    magnitude=10.0,
    source_thresholds=["THR_VAL_PE_NEGATIVE"],
    diagnostic_only=False,
    double_count_group="valuation_risk",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Sets PE score to 10 when PE <= 0",
)

_add_effect(
    effect_id="EFF_VAL_PE_LOW_TRAP",
    effect_type="flag",
    owner="ValuationAnalyzer",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_VAL_PE_LOW_TRAP"],
    diagnostic_only=True,
    double_count_group="valuation_risk",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for possible value trap",
)

_add_effect(
    effect_id="EFF_VAL_PE_HIGH_WARNING",
    effect_type="flag",
    owner="ValuationAnalyzer",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_VAL_PE_HIGH_WARNING"],
    diagnostic_only=True,
    double_count_group="valuation_risk",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for high PE",
)

_add_effect(
    effect_id="EFF_VAL_PE_EXTREME",
    effect_type="flag",
    owner="ValuationAnalyzer",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_VAL_PE_EXTREME"],
    diagnostic_only=True,
    double_count_group="valuation_risk",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for extreme PE",
)


# =============================================================================
# ValuationAnalyzer ROE Effects
# =============================================================================
_add_effect(
    effect_id="EFF_VAL_ROE_NEGATIVE",
    effect_type="branch_selection",
    owner="ValuationAnalyzer",
    target_layer="module_score",
    target_field="valuation.pb_score",
    operation="branch",
    magnitude=None,
    source_thresholds=["THR_VAL_ROE_NEGATIVE"],
    diagnostic_only=True,
    double_count_group="earnings_quality",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Selects negative ROE PB scoring branch",
)

_add_effect(
    effect_id="EFF_VAL_ROE_LOW",
    effect_type="branch_selection",
    owner="ValuationAnalyzer",
    target_layer="module_score",
    target_field="valuation.pb_score",
    operation="branch",
    magnitude=None,
    source_thresholds=["THR_VAL_ROE_LOW"],
    diagnostic_only=True,
    double_count_group="earnings_quality",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Selects low ROE PB scoring branch",
)

_add_effect(
    effect_id="EFF_VAL_PB_ROE_HIGH",
    effect_type="score_cap",
    owner="ValuationAnalyzer",
    target_layer="module_score",
    target_field="valuation.pb_score",
    operation="cap",
    magnitude=40.0,
    source_thresholds=["THR_VAL_PB_ROE_HIGH"],
    diagnostic_only=False,
    double_count_group="earnings_quality",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Caps PB score to 40 when ROE > 150%",
)


# =============================================================================
# ProfitabilityAnalyzer Effects
# =============================================================================
_add_effect(
    effect_id="EFF_PROF_ROE_MIN_VALID",
    effect_type="branch_selection",
    owner="ProfitabilityAnalyzer",
    target_layer="module_score",
    target_field="profitability.roe_score",
    operation="branch",
    magnitude=None,
    source_thresholds=["THR_PROF_ROE_MIN_VALID"],
    diagnostic_only=True,
    double_count_group="earnings_quality",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Selects normal scoring vs default score branch",
)

_add_effect(
    effect_id="EFF_PROF_ROE_RISK_WEAK",
    effect_type="risk_modifier",
    owner="ProfitabilityAnalyzer",
    target_layer="module_score",
    target_field="profitability.raw_score",
    operation="multiply",
    magnitude=None,
    source_thresholds=["THR_PROF_ROE_RISK_WEAK"],
    diagnostic_only=False,
    double_count_group="earnings_quality",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Applies weak ROE penalty (base 0.25 + severity)",
)

_add_effect(
    effect_id="EFF_PROF_ROE_RISK_MODERATE",
    effect_type="risk_modifier",
    owner="ProfitabilityAnalyzer",
    target_layer="module_score",
    target_field="profitability.raw_score",
    operation="multiply",
    magnitude=None,
    source_thresholds=["THR_PROF_ROE_RISK_MODERATE"],
    diagnostic_only=False,
    double_count_group="earnings_quality",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Applies moderate ROE penalty (base 0.10 + severity)",
)


# =============================================================================
# GrowthAnalyzer Effects
# =============================================================================
_add_effect(
    effect_id="EFF_GROWTH_NEGATIVE_PENALTY",
    effect_type="risk_modifier",
    owner="GrowthAnalyzer",
    target_layer="module_score",
    target_field="growth.raw_score",
    operation="multiply",
    magnitude={
        # FIX-12: runtime-computed multiplier (not a fixed scalar).
        # Patch17: zero-anchored normalized logistic penalty.
        # Runtime magnitude is computed by GrowthAnalyzer; the formula
        # below documents the candidate contract for verification.
        "kind": "runtime_multiplier",
        "range": [0.25, 1.0],
        "formula": "1 - zero_anchored_normalized_logistic_penalty(avg_growth, midpoint=-0.05, steepness=30, cap=0.75)",
        "applied_via": "observed_magnitude",
    },
    source_thresholds=["THR_GROWTH_NEGATIVE_PENALTY"],
    diagnostic_only=False,
    double_count_group="growth_quality",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Applies negative growth penalty",
)

_add_effect(
    effect_id="EFF_GROWTH_CONSISTENCY_LOW",
    effect_type="diagnostic",
    owner="GrowthAnalyzer",
    target_layer="diagnostic",
    target_field="growth.extra_notes",
    operation="add_note",
    magnitude=None,
    source_thresholds=["THR_GROWTH_CONSISTENCY_LOW"],
    diagnostic_only=True,
    double_count_group="growth_quality",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic warning for low growth consistency",
)


# =============================================================================
# Growth Stability Effects
# =============================================================================
_add_effect(
    effect_id="EFF_GROWTH_STABILITY_HIGH_RISK",
    effect_type="diagnostic",
    owner="RiskEngine",
    target_layer="diagnostic",
    target_field="growth_stability_high_risk",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_GROWTH_STABILITY_HIGH"],
    diagnostic_only=True,
    double_count_group="growth_quality",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for critically low growth stability",
)

_add_effect(
    effect_id="EFF_GROWTH_STABILITY_MODERATE_RISK",
    effect_type="diagnostic",
    owner="RiskEngine",
    target_layer="diagnostic",
    target_field="growth_stability_moderate_risk",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_GROWTH_STABILITY_MODERATE"],
    diagnostic_only=True,
    double_count_group="growth_quality",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for moderately low growth stability",
)

_add_effect(
    effect_id="EFF_GROWTH_STABILITY_LOW_RISK",
    effect_type="diagnostic",
    owner="RiskEngine",
    target_layer="diagnostic",
    target_field="growth_stability_low_risk",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_GROWTH_STABILITY_LOW"],
    diagnostic_only=True,
    double_count_group="growth_quality",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for low growth stability (aligned with HIGH/MODERATE pattern)",
)


# =============================================================================
# ✅ F‑44 FIX: Structural Gate Effects
# =============================================================================
_add_effect(
    effect_id="EFF_STRUCTURAL_GATE_LEVERAGE",
    effect_type="diagnostic",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_level",
    operation="raise_floor",
    magnitude=None,
    source_thresholds=["THR_STRUCTURAL_GATE_LEVERAGE"],
    diagnostic_only=True,
    double_count_group="capital_structure_debt",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes=(
        "F‑44 Structural Gate — leverage/ICR: "
        "leverage>=0.65 & icr<8 → high; "
        "leverage>=0.60 & icr<10 → medium; "
        "leverage>=0.55 → medium."
    ),
    source_location="engines_part2.py::RiskEngine._get_risk_level",
)

_add_effect(
    effect_id="EFF_STRUCTURAL_GATE_ROE",
    effect_type="diagnostic",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_level",
    operation="raise_floor",
    magnitude=None,
    source_thresholds=["THR_STRUCTURAL_GATE_ROE"],
    diagnostic_only=True,
    double_count_group="earnings_quality",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes=(
        "F‑44 Structural Gate — weak ROE: "
        "ROE (real or nominal) < 0.05 → raise risk level to at least medium."
    ),
    source_location="engines_part2.py::RiskEngine._get_risk_level",
)

_add_effect(
    effect_id="EFF_STRUCTURAL_GATE_CASH_QUALITY",
    effect_type="diagnostic",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_level",
    operation="raise_floor",
    magnitude=None,
    source_thresholds=["THR_STRUCTURAL_GATE_CASH"],
    diagnostic_only=True,
    double_count_group="operating_cashflow",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes=(
        "F‑44 Structural Gate — weak cash quality: "
        "canonical_cash_quality < 0.40 → raise risk level to at least medium."
    ),
    source_location="engines_part2.py::RiskEngine._get_risk_level",
)


# =============================================================================
# NEW: Growth Recovery (Pipeline Adjustment)
# =============================================================================
_add_effect(
    effect_id="EFF_GROWTH_RECOVERY",
    effect_type="pipeline_adjustment",
    owner="Pipeline",
    target_layer="score",
    target_field="final_score",
    operation="add",
    magnitude=None,
    source_thresholds=[],
    diagnostic_only=False,
    double_count_group="growth_recovery",
    historical_testable=True,
    depends_on=[],
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Adds recovery amount to final_score; separate from growth_quality to avoid double counting.",
    source_location="pipeline.py::growth_recovery",
)


# =============================================================================
# MomentumAnalyzer Effects
# =============================================================================
_add_effect(
    effect_id="EFF_MOMENTUM_REAL_NEGATIVE",
    effect_type="diagnostic",
    owner="MomentumAnalyzer",
    target_layer="diagnostic",
    target_field="momentum.extra_notes",
    operation="add_note",
    magnitude=None,
    source_thresholds=["THR_MOMENTUM_REAL_NEGATIVE"],
    diagnostic_only=True,
    double_count_group="price_divergence",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic warning for negative real momentum",
)


# =============================================================================
# RiskEngine ROE Effects
# =============================================================================
_add_effect(
    effect_id="EFF_RISK_ROE_NOMINAL_CRITICAL",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.profitability_nominal",
    operation="add_risk_points",
    magnitude=30,
    # PATCH-DEFECT-CONFIRMED-13: THR_RISK_ROE_REAL_BAD also points
    # to this effect (see threshold_registry.py).
    source_thresholds=["THR_RISK_ROE_NOMINAL_CRITICAL",
                        "THR_RISK_ROE_REAL_BAD"],
    diagnostic_only=False,
    double_count_group="earnings_quality",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Critical ROE risk adds 30 points",
)

_add_effect(
    effect_id="EFF_RISK_ROE_NOMINAL_HIGH",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.profitability_nominal",
    operation="add_risk_points",
    magnitude=20,
    source_thresholds=["THR_RISK_ROE_NOMINAL_HIGH"],
    diagnostic_only=False,
    double_count_group="earnings_quality",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="High ROE risk adds 20 points",
)

_add_effect(
    effect_id="EFF_RISK_ROE_NOMINAL_MODERATE",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.profitability_nominal",
    operation="add_risk_points",
    magnitude=10,
    # PATCH-DEFECT-CONFIRMED-13: THR_RISK_ROE_REAL_GOOD also points
    # to this effect (see threshold_registry.py).
    source_thresholds=["THR_RISK_ROE_NOMINAL_MODERATE",
                        "THR_RISK_ROE_REAL_GOOD"],
    diagnostic_only=False,
    double_count_group="earnings_quality",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Moderate ROE risk adds 10 points",
)


# =============================================================================
# RiskEngine CFO Effects
# =============================================================================
_add_effect(
    effect_id="EFF_RISK_CFO_SEVERE_NEG",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.cashflow",
    operation="add_risk_points",
    magnitude=20,
    source_thresholds=["THR_RISK_CFO_SEVERE_NEG", "THR_CASH_QUALITY_CRITICAL"],
    diagnostic_only=False,
    double_count_group="operating_cashflow",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Severe negative CFO risk adds 20 points",
)

_add_effect(
    effect_id="EFF_RISK_CFO_NEG",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.cashflow",
    operation="add_risk_points",
    magnitude=12,
    source_thresholds=["THR_RISK_CFO_NEG", "THR_CASH_QUALITY_HIGH_RISK"],
    diagnostic_only=False,
    double_count_group="operating_cashflow",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Negative CFO risk adds 12 points",
)

_add_effect(
    effect_id="EFF_RISK_CFO_WEAK",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.cashflow",
    operation="add_risk_points",
    magnitude=6,
    source_thresholds=["THR_RISK_CFO_WEAK", "THR_CASH_QUALITY_WEAK"],
    diagnostic_only=False,
    double_count_group="operating_cashflow",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Weak CFO risk adds 6 points",
)


# =============================================================================
# RiskEngine DPS/EPS Effects
# =============================================================================
_add_effect(
    effect_id="EFF_RISK_DPS_EPS_HIGH",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.dividend",
    operation="add_risk_points",
    magnitude=8,
    source_thresholds=["THR_RISK_DPS_EPS_HIGH"],
    diagnostic_only=False,
    double_count_group="dividend_sustainability",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="High DPS/EPS risk adds 8 points",
)

_add_effect(
    effect_id="EFF_RISK_DPS_EPS_CRITICAL",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.dividend",
    operation="add_risk_points",
    magnitude=15,
    source_thresholds=["THR_RISK_DPS_EPS_CRITICAL"],
    diagnostic_only=False,
    double_count_group="dividend_sustainability",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Critical DPS/EPS risk adds 15 points",
)


# =============================================================================
# ConstraintEngine Effects
# =============================================================================
_add_effect(
    effect_id="EFF_CONSTRAINT_PROFITABILITY_CRITICAL_ROE",
    effect_type="star_cap",
    owner="ConstraintEngine",
    target_layer="final_decision",
    target_field="max_stars",
    operation="cap_stars",
    magnitude={"max_stars": 2},
    source_thresholds=["THR_CONSTRAINT_PROFITABILITY_CRITICAL_ROE"],
    diagnostic_only=False,
    double_count_group="earnings_quality",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Constraint فقط ستاره را محدود می‌کند.",
)

_add_effect(
    effect_id="EFF_CONSTRAINT_CASHFLOW_CRITICAL",
    effect_type="star_cap",
    owner="ConstraintEngine",
    target_layer="final_decision",
    target_field="max_stars",
    operation="cap_stars",
    magnitude={"max_stars": 2},
    source_thresholds=["THR_CONSTRAINT_CASHFLOW_CRITICAL"],
    diagnostic_only=False,
    double_count_group="operating_cashflow",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Constraint فقط ستاره را محدود می‌کند.",
)


# =============================================================================
# BubbleRiskEngine Effects
# =============================================================================
_add_effect(
    effect_id="EFF_BUBBLE_RISK_HIGH",
    effect_type="diagnostic",
    owner="BubbleRiskEngine",
    target_layer="risk",
    target_field="bubble_risk",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_BUBBLE_RISK_HIGH"],
    diagnostic_only=True,
    double_count_group="valuation_risk",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic alert for high bubble risk",
)


# =============================================================================
# PrePricedGrowthEngine Effects
# =============================================================================
_add_effect(
    effect_id="EFF_PRE_PRICED_GROWTH_HIGH",
    effect_type="diagnostic",
    owner="PrePricedGrowthEngine",
    target_layer="risk",
    target_field="pre_priced_growth",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_PRE_PRICED_GROWTH_HIGH"],
    diagnostic_only=True,
    double_count_group="valuation_risk",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic alert for high pre-priced growth",
)


# =============================================================================
# Real Growth Engine Effects
# =============================================================================
_add_effect(
    effect_id="EFF_REAL_GROWTH_DISPERSION_LOW",
    effect_type="diagnostic",
    owner="RealGrowthEngine",
    target_layer="diagnostic",
    target_field="real_growth_dispersion",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_REAL_GROWTH_DISPERSION_LOW"],
    diagnostic_only=True,
    double_count_group="growth_quality",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for low real growth consistency",
)


# =============================================================================
# Payout Effects
# =============================================================================
_add_effect(
    effect_id="EFF_CAUSAL_DIVIDEND_WITHOUT_CASH",
    effect_type="diagnostic",
    owner="CausalAnalyzer",
    target_layer="causal_audit",
    target_field="causal_chains",
    operation=None,
    magnitude=None,
    source_thresholds=["THR_PAYOUT_CAUSAL_DIVIDEND_WITHOUT_CASH"],
    diagnostic_only=True,
    double_count_group="dividend_sustainability",
    historical_testable=False,
    test_metric=None,
    test_period=None,
)

_add_effect(
    effect_id="EFF_RISK_PAYOUT_HIGH",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.dividend",
    operation="add_risk_points",
    magnitude=8,
    source_thresholds=["THR_PAYOUT_RISK_HIGH"],
    diagnostic_only=False,
    double_count_group="dividend_sustainability",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
)

_add_effect(
    effect_id="EFF_RISK_PAYOUT_CRITICAL",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.dividend",
    operation="add_risk_points",
    magnitude=15,
    source_thresholds=["THR_PAYOUT_RISK_CRITICAL"],
    diagnostic_only=False,
    double_count_group="dividend_sustainability",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
)

_add_effect(
    effect_id="EFF_SMART_RULE_PAYOUT_CRITICAL",
    effect_type="star_cap",
    owner="RecommendationEngine",
    target_layer="recommendation",
    target_field="max_stars",
    operation="cap_stars",
    magnitude=3,
    source_thresholds=["THR_PAYOUT_SMART_RULE_CRITICAL"],
    diagnostic_only=False,
    double_count_group="dividend_sustainability",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
)


# =============================================================================
# FlagEngine Effects
# =============================================================================
_add_effect(
    effect_id="EFF_FLAG_ROE_REAL_SEVERE",
    effect_type="flag",
    owner="FlagEngine",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=0,
    source_thresholds=["THR_FLAG_ROE_REAL_SEVERE"],
    diagnostic_only=True,
    double_count_group="earnings_quality",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for real ROE severe negative",
)

_add_effect(
    effect_id="EFF_FLAG_ROE_REAL_MODERATE",
    effect_type="flag",
    owner="FlagEngine",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=0,
    source_thresholds=["THR_FLAG_ROE_REAL_MODERATE"],
    diagnostic_only=True,
    double_count_group="earnings_quality",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for real ROE moderate negative",
)

_add_effect(
    effect_id="EFF_FLAG_PFCF_CRITICAL",
    effect_type="flag",
    owner="FlagEngine",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=0,
    source_thresholds=["THR_FLAG_PFCF_CRITICAL"],
    diagnostic_only=True,
    double_count_group="valuation_risk",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for P/FCF critical",
)

_add_effect(
    effect_id="EFF_FLAG_EV_EBIT_CRITICAL",
    effect_type="flag",
    owner="FlagEngine",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=0,
    source_thresholds=["THR_FLAG_EV_EBIT_CRITICAL"],
    diagnostic_only=True,
    double_count_group="valuation_risk",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Diagnostic flag for EV/EBIT critical (fixed to align with threshold)",
)


# =============================================================================
# RiskEngine EV/EBIT Effect
# =============================================================================
_add_effect(
    effect_id="EFF_RISK_EV_EBIT_HIGH",
    effect_type="risk",
    owner="RiskEngine",
    target_layer="risk",
    target_field="risk_components.valuation",
    operation="add_risk_points",
    magnitude=8,
    source_thresholds=["THR_RISK_EV_EBIT_HIGH"],
    diagnostic_only=False,
    double_count_group="valuation_risk",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="High EV/EBIT adds valuation risk points",
)


# =============================================================================
# Policy Effects
# =============================================================================
_add_effect(
    effect_id="EFF_POLICY_GROWTH_QUALITY_LOW",
    effect_type="policy_modifier",
    owner="PolicyEngine",
    target_layer="module_score",
    target_field="growth.score",
    operation="multiply",
    magnitude=0.90,
    source_thresholds=["THR_POLICY_GROWTH_QUALITY_LOW"],
    diagnostic_only=False,
    double_count_group="growth_quality",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Low growth quality reduces growth score by 10%",
)

_add_effect(
    effect_id="EFF_POLICY_MOMENTUM_VALUATION_CONFLICT",
    effect_type="policy_modifier",
    owner="PolicyEngine",
    target_layer="module_score",
    target_field="momentum.score",
    operation="multiply",
    magnitude=0.85,
    source_thresholds=["THR_POLICY_MOMENTUM_VALUATION_CONFLICT"],
    diagnostic_only=False,
    double_count_group="price_divergence",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Momentum-valuation conflict reduces momentum score by 15%",
)


# =============================================================================
# Classification and Stars Effects
# =============================================================================
for _label in ["NEAR_BUY", "WATCHLIST", "HOLD", "NEUTRAL"]:
    _add_effect(
        effect_id=f"EFF_CLASSIFICATION_{_label}",
        effect_type="classification",
        owner="ClassificationEngine",
        target_layer="classification",
        target_field="best_label",
        operation="set_label",
        magnitude=_label.replace("_", " ").title(),
        source_thresholds=[f"THR_CLASSIFICATION_{_label}"],
        diagnostic_only=False,
        double_count_group="classification",
        test_metric="classification_accuracy_12m",
        test_period="12M",
        test_direction="higher_better",
    )

for _star in [5, 4, 3, 2, 1]:
    _add_effect(
        effect_id=f"EFF_STARS_{_star}",
        effect_type="star_rating",
        owner="RecommendationEngine",
        target_layer="final_decision",
        target_field="stars_count",
        operation="set_stars",
        magnitude=_star,
        source_thresholds=[f"THR_STARS_{['ONE','TWO','THREE','FOUR','FIVE'][_star-1]}"],
        diagnostic_only=False,
        double_count_group="stars",
        test_metric="forward_return_12m",
        test_period="12M",
        test_direction="higher_better",
    )


# =============================================================================
# Gate Effects
# =============================================================================
_add_effect(
    effect_id="EFF_GATE_FULL",
    effect_type="gate",
    owner="Pipeline",
    target_layer="decision",
    target_field="decision_confidence.gate",
    operation="set_gate",
    magnitude="FULL",
    source_thresholds=["THR_GATE_FULL"],
    diagnostic_only=False,
    double_count_group="gate",
    test_metric="decision_accuracy_12m",
    test_period="12M",
    test_direction="higher_better",
)

_add_effect(
    effect_id="EFF_GATE_CONDITIONAL",
    effect_type="gate",
    owner="Pipeline",
    target_layer="decision",
    target_field="decision_confidence.gate",
    operation="set_gate",
    magnitude="CONDITIONAL",
    source_thresholds=["THR_GATE_CONDITIONAL"],
    diagnostic_only=False,
    double_count_group="gate",
    test_metric="decision_accuracy_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Conditional gate: 0.50 <= conviction < 0.65",
)

_add_effect(
    effect_id="EFF_GATE_WEAK_BOUNDARY",
    effect_type="gate_boundary",
    owner="Pipeline",
    target_layer="decision",
    target_field="decision_confidence.gate",
    operation="set_gate",
    magnitude="WEAK or NO_VERDICT",
    source_thresholds=["THR_GATE_WEAK_BOUNDARY"],
    diagnostic_only=False,
    double_count_group="gate",
    test_metric="decision_accuracy_12m",
    test_period="12M",
    test_direction="higher_better",
)


# =============================================================================
# Confidence / Stability Effects
# =============================================================================
_add_effect(
    effect_id="EFF_STABILITY_FACTOR_MIN",
    effect_type="confidence_modifier",
    owner="ConfidenceManager",
    target_layer="confidence",
    target_field="conviction",
    operation="linear_interpolation",  # PATCH-CFO-04: aligned with APP54 (was "max")
    magnitude=0.65,                     # PATCH-CFO-04: aligned with APP54 (was 0.75)
    source_thresholds=["THR_STABILITY_FACTOR_MIN"],
    diagnostic_only=False,
    double_count_group="stability_factor",
    test_metric="confidence_accuracy_12m",
    test_period="12M",
    test_direction="higher_better",
)

_add_effect(
    effect_id="EFF_DATA_TRUST_GATE",
    effect_type="gate",
    owner="Pipeline",
    target_layer="decision",
    target_field="decision_gate_trace",
    operation="pass_gate",
    magnitude=None,
    source_thresholds=["THR_DATA_TRUST_GATE_THRESHOLD"],
    diagnostic_only=False,
    double_count_group="data_trust",
    test_metric="decision_accuracy_12m",
    test_period="12M",
    test_direction="higher_better",
)


# =============================================================================
# Risk Level Effects
# =============================================================================
for _level, _score in [("MEDIUM", 20), ("HIGH", 40), ("CRITICAL", 60)]:
    _add_effect(
        effect_id=f"EFF_RISK_LEVEL_{_level}",
        effect_type="risk_level",
        owner="RiskEngine",
        target_layer="risk",
        target_field="risk_level",
        operation="set_risk_level",
        magnitude=_level.capitalize(),
        source_thresholds=[f"THR_RISK_LEVEL_{_level}"],
        diagnostic_only=False,
        double_count_group="risk_level",
        test_metric="max_drawdown_12m",
        test_period="12M",
        test_direction="lower_better",
    )


# =============================================================================
# Data Risk Floor Diagnostic
# =============================================================================
_add_effect(
    effect_id="EFF_RISK_DATA_FLOOR_DIAGNOSTIC",
    effect_type="diagnostic",
    owner="RiskEngine",
    target_layer="risk",
    target_field="data_risk_floor",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_RISK_DATA_FLOOR"],
    diagnostic_only=True,
    double_count_group="data_risk",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic alert for data risk floor trigger",
)


# =============================================================================
# Cash Conversion Bands
# =============================================================================
_add_effect(
    effect_id="EFF_CASH_CONVERSION_STRONG",
    effect_type="diagnostic",
    owner="DerivedMetrics",
    target_layer="derived_metrics",
    target_field="cash_conversion_band",
    operation="set_band",
    magnitude="strong",
    source_thresholds=["THR_CASH_CONVERSION_STRONG"],
    diagnostic_only=True,
    double_count_group="cash_conversion",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Strong cash conversion band (>= 0.70) - informational",
)

_add_effect(
    effect_id="EFF_CASH_CONVERSION_HEALTHY",
    effect_type="diagnostic",
    owner="DerivedMetrics",
    target_layer="derived_metrics",
    target_field="cash_conversion_band",
    operation="set_band",
    magnitude="healthy",
    source_thresholds=["THR_CASH_CONVERSION_HEALTHY"],
    diagnostic_only=True,
    double_count_group="cash_conversion",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Healthy cash conversion band (0.50-0.70) - informational",
)

_add_effect(
    effect_id="EFF_CASH_CONVERSION_WEAK",
    effect_type="diagnostic",
    owner="DerivedMetrics",
    target_layer="derived_metrics",
    target_field="cash_conversion_band",
    operation="set_band",
    magnitude="weak",
    source_thresholds=["THR_CASH_CONVERSION_WEAK"],
    diagnostic_only=True,
    double_count_group="cash_conversion",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Weak cash conversion band (< 0.35) - diagnostic",
)

_add_effect(
    effect_id="EFF_CASH_CONVERSION_CRITICAL",
    effect_type="diagnostic",
    owner="DerivedMetrics",
    target_layer="derived_metrics",
    target_field="cash_conversion_band",
    operation="set_band",
    magnitude="critical",
    source_thresholds=["THR_CASH_CONVERSION_CRITICAL"],
    diagnostic_only=True,
    double_count_group="cash_conversion",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Critical cash conversion band (< 0.25) - diagnostic",
)


# =============================================================================
# Interaction and Multi-Factor Effects
# =============================================================================
_add_effect(
    effect_id="EFF_HIGH_ROE_HIGH_DEBT",
    effect_type="star_cap",
    owner="RecommendationEngine",
    target_layer="recommendation",
    target_field="max_stars",
    operation="cap_stars",
    magnitude={"max_stars": 3},
    source_thresholds=["THR_HIGH_ROE_HIGH_DEBT"],
    diagnostic_only=True,
    double_count_group="capital_structure_debt",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes=(
        "ALIGNED (DBT-005, app15 resolution): runtime behavior "
        "per Decision-2=B (PATCH-17) is diagnostic flag + star "
        "cap 3 via CAP_APPLIES_TO_DIAGNOSTIC_FLAGS whitelist. "
        "NO score effect. NO FactorEvent. Prior ledger entry "
        "(risk_modifier on module_score) was stale."
    ),
    depends_on=["THR_DEBT_ASSET_FLAG_HIGH",
                "THR_PROF_ROE_RISK_MODERATE"],
    source_location="engines_part2.py::RecommendationEngine.CAP_APPLIES_TO_DIAGNOSTIC_FLAGS",
)

_add_effect(
    effect_id="EFF_FLAG_EPS_POSITIVE_CFO_WEAK",
    effect_type="diagnostic",
    owner="FlagEngine",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_EPS_POSITIVE_CFO_WEAK"],
    diagnostic_only=True,
    double_count_group="operating_cashflow",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="EPS positive but CFO weak indicates poor earnings quality (diagnostic only)",
)

_add_effect(
    effect_id="EFF_FLAG_HIGH_MARGIN_LOW_CASH",
    effect_type="diagnostic",
    owner="FlagEngine",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_HIGH_MARGIN_LOW_CASH"],
    diagnostic_only=True,
    double_count_group="operating_cashflow",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="High accounting margin but low cash conversion indicates quality issue (diagnostic only)",
)

_add_effect(
    effect_id="EFF_GROWTH_QUALITY_CRITICAL",
    effect_type="star_cap",
    owner="GrowthQualityEngine",
    target_layer="recommendation",
    target_field="max_stars",
    operation="cap_stars",
    magnitude=3,
    source_thresholds=["THR_GROWTH_QUALITY_CRITICAL"],
    diagnostic_only=False,
    double_count_group="growth_quality",
    test_metric="forward_return_12m",
    test_period="12M",
    test_direction="higher_better",
    notes="Growth quality critical caps stars to 3",
)


# =============================================================================
# Missing Data Penalty
# =============================================================================
_add_effect(
    effect_id="EFF_MISSING_DATA_PENALTY",
    effect_type="diagnostic",
    owner="Pipeline",
    target_layer="score",
    target_field="final_score",
    operation=None,
    magnitude=None,
    source_thresholds=["THR_MISSING_DATA_PENALTY"],
    diagnostic_only=True,
    double_count_group="missing_data",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Holder for missing data penalty parameters; actual penalty applied in pipeline.",
)


# =============================================================================
# Trend State Diagnostic Effects
# =============================================================================
_add_effect(
    effect_id="EFF_TREND_MOMENTUM_WEAK_PERSISTENT_2M_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="momentum_persistence_2m_weak",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_MOMENTUM_WEAK_PERSISTENT_2M"],
    diagnostic_only=True,
    double_count_group="momentum_persistence",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Momentum weak for 2 consecutive months (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_MOMENTUM_STRONG_PERSISTENT_2M_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="momentum_persistence_2m_strong",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_MOMENTUM_STRONG_PERSISTENT_2M"],
    diagnostic_only=True,
    double_count_group="momentum_persistence",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Momentum strong for 2 consecutive months (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_MOMENTUM_REGIME_BREAK_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="momentum_regime_break",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_MOMENTUM_REGIME_BREAK"],
    diagnostic_only=True,
    double_count_group="momentum_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Momentum regime break (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_MOMENTUM_IMPROVING_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="momentum_trend",
    operation="set_flag",
    magnitude="improving",
    source_thresholds=["THR_MOMENTUM_TREND_IMPROVING"],
    diagnostic_only=True,
    double_count_group="momentum_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Momentum trend improving (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_MOMENTUM_DETERIORATING_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="momentum_trend",
    operation="set_flag",
    magnitude="deteriorating",
    source_thresholds=["THR_MOMENTUM_TREND_DETERIORATING"],
    diagnostic_only=True,
    double_count_group="momentum_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Momentum trend deteriorating (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_REVENUE_VOLUME_CONFIRMED_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="revenue_volume_confirmed",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_REVENUE_VOLUME_CONFIRMED"],
    diagnostic_only=True,
    double_count_group="revenue_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Revenue growth confirmed by volume growth (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_REVENUE_MARGIN_DIVERGENCE_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="revenue_margin_divergence",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_REVENUE_MARGIN_DIVERGENCE"],
    diagnostic_only=True,
    double_count_group="revenue_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Revenue growth with declining margin (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_REAL_REVENUE_GROWTH_POSITIVE_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="real_revenue_growth_positive",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_REAL_REVENUE_GROWTH_POSITIVE"],
    diagnostic_only=True,
    double_count_group="revenue_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Real revenue growth positive (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_NOMINAL_GROWTH_REAL_DECLINE_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="nominal_growth_real_decline",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_NOMINAL_GROWTH_REAL_DECLINE"],
    diagnostic_only=True,
    double_count_group="revenue_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Nominal growth positive but real growth negative (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_CASHFLOW_IMPROVING_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="cashflow_trend",
    operation="set_flag",
    magnitude="improving",
    source_thresholds=["THR_CASHFLOW_TREND_IMPROVING"],
    diagnostic_only=True,
    double_count_group="cashflow_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Cashflow trend improving (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_CASHFLOW_DETERIORATING_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="cashflow_trend",
    operation="set_flag",
    magnitude="deteriorating",
    source_thresholds=["THR_CASHFLOW_TREND_DETERIORATING"],
    diagnostic_only=True,
    double_count_group="cashflow_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Cashflow trend deteriorating (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_DEBT_IMPROVING_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="debt_trend",
    operation="set_flag",
    magnitude="improving",
    source_thresholds=["THR_DEBT_TREND_IMPROVING"],
    diagnostic_only=True,
    double_count_group="debt_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Debt trend improving (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_DEBT_DETERIORATING_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="debt_trend",
    operation="set_flag",
    magnitude="deteriorating",
    source_thresholds=["THR_DEBT_TREND_DETERIORATING"],
    diagnostic_only=True,
    double_count_group="debt_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Debt trend deteriorating (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_MARGIN_STABILITY_LOW_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="margin_stability_low",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_MARGIN_STABILITY_LOW"],
    diagnostic_only=True,
    double_count_group="margin_stability",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Margin stability low (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_VALUATION_COMPRESSION_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="valuation_compression",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_VALUATION_COMPRESSION"],
    diagnostic_only=True,
    double_count_group="valuation_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Valuation compression (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_VALUATION_EXPANSION_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="valuation_expansion",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_VALUATION_EXPANSION"],
    diagnostic_only=True,
    double_count_group="valuation_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Valuation expansion (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_ROE_IMPROVING_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="roe_trend",
    operation="set_flag",
    magnitude="improving",
    source_thresholds=["THR_ROE_IMPROVING"],
    diagnostic_only=True,
    double_count_group="roe_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="ROE trend improving (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_ROE_DETERIORATING_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="roe_trend",
    operation="set_flag",
    magnitude="deteriorating",
    source_thresholds=["THR_ROE_DETERIORATING"],
    diagnostic_only=True,
    double_count_group="roe_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="ROE trend deteriorating (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_DIVIDEND_GROWTH_STABILITY_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="dividend_growth_stability",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_DIVIDEND_GROWTH_STABILITY"],
    diagnostic_only=True,
    double_count_group="dividend_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Dividend growth stability (diagnostic)",
)

_add_effect(
    effect_id="EFF_TREND_DIVIDEND_DECLINE_DIAG",
    effect_type="diagnostic",
    owner="TrendStateEngine",
    target_layer="trend_state",
    target_field="dividend_decline_trend",
    operation="set_flag",
    magnitude=None,
    source_thresholds=["THR_DIVIDEND_DECLINE"],
    diagnostic_only=True,
    double_count_group="dividend_trend",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Dividend decline trend (diagnostic)",
)


# =============================================================================
# P10: Unrealistic Payout Effects
# =============================================================================
_add_effect(
    effect_id="EFF_FLAG_PAYOUT_UNREALISTIC",
    effect_type="diagnostic",
    owner="FlagEngine",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_PAYOUT_UNREALISTIC"],
    diagnostic_only=True,
    double_count_group="dividend_sustainability",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for unrealistic payout ratio (>200%)",
    source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts",
)

_add_effect(
    effect_id="EFF_FLAG_PAYOUT_UNREALISTIC_CRITICAL",
    effect_type="diagnostic",
    owner="FlagEngine",
    target_layer="flags",
    target_field="active_flags",
    operation="add_flag",
    magnitude=None,
    source_thresholds=["THR_PAYOUT_UNREALISTIC_CRITICAL"],
    diagnostic_only=True,
    double_count_group="dividend_sustainability",
    historical_testable=False,
    test_metric=None,
    test_period=None,
    notes="Diagnostic flag for critically unrealistic payout ratio (>500%)",
    source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts",
)


# =============================================================================
# ✅ F‑11: KNOWN_EFFECT_IDS set
# =============================================================================
KNOWN_EFFECT_IDS: Set[str] = set(EFFECT_LEDGER.keys())


def is_known_effect(effect_id: str) -> bool:
    """✅ F‑11: بررسی اینکه آیا اثر داده‌شده در Registry تعریف شده است."""
    return effect_id in KNOWN_EFFECT_IDS


# =============================================================================
# Utility Functions
# =============================================================================
def get_effect(effect_id: str) -> Optional[Dict[str, Any]]:
    return EFFECT_LEDGER.get(effect_id)


def get_effects_by_owner(owner: str) -> List[Dict[str, Any]]:
    return [e for e in EFFECT_LEDGER.values() if e.get("owner") == owner]


def get_numeric_effects() -> List[Dict[str, Any]]:
    return [e for e in EFFECT_LEDGER.values() if e.get("numeric_effect")]


def get_diagnostic_effects() -> List[Dict[str, Any]]:
    return [e for e in EFFECT_LEDGER.values() if not e.get("numeric_effect")]


def get_effects_for_threshold(threshold_id: str) -> List[Dict[str, Any]]:
    return [
        e for e in EFFECT_LEDGER.values()
        if threshold_id in e.get("source_thresholds", [])
    ]


def get_effects_by_double_count_group(group: str) -> List[Dict[str, Any]]:
    return [e for e in EFFECT_LEDGER.values() if e.get("double_count_group") == group]


def get_double_count_groups() -> List[str]:
    return list(set(e.get("double_count_group") for e in EFFECT_LEDGER.values() if e.get("double_count_group")))


def get_effect_count() -> int:
    return len(EFFECT_LEDGER)


def get_numeric_effect_count() -> int:
    return len(get_numeric_effects())


def get_diagnostic_effect_count() -> int:
    return len(get_diagnostic_effects())


def verify_effect_exists(effect_id: str) -> bool:
    return effect_id in EFFECT_LEDGER


def verify_effect_owner(effect_id: str, expected_owner: str) -> bool:
    effect = get_effect(effect_id)
    if effect is None:
        return False
    return effect.get("owner") == expected_owner


def get_missing_effect_ids(threshold_ids: List[str]) -> List[str]:
    missing = []
    from threshold_registry import get_threshold
    for tid in threshold_ids:
        threshold = get_threshold(tid)
        if threshold:
            effect_id = threshold.get("effect_id")
            if effect_id and not verify_effect_exists(effect_id):
                missing.append(effect_id)
    return missing


def validate_consistency() -> Dict[str, Any]:
    """بررسی دوطرفه Threshold ↔ Effect."""
    from threshold_registry import THRESHOLD_REGISTRY
    errors = {
        "threshold_to_effect_missing": [],
        "effect_to_threshold_missing": [],
        "threshold_not_in_effect_source": [],
        "orphan_effects": [],
    }

    for tid, t in THRESHOLD_REGISTRY.items():
        effect_id = t.get("effect_id")
        # PATCH-DEFECT-1.2: skip None AND empty string (both mean
        # "no effect assigned", legal for diagnostic-only).
        if not effect_id:
            continue
        if not verify_effect_exists(effect_id):
            errors["threshold_to_effect_missing"].append(f"{tid}: effect_id '{effect_id}' not in EFFECT_LEDGER")

    for eid, e in EFFECT_LEDGER.items():
        for src_tid in e.get("source_thresholds", []):
            if src_tid not in THRESHOLD_REGISTRY:
                errors["effect_to_threshold_missing"].append(f"{eid}: source_threshold '{src_tid}' not in THRESHOLD_REGISTRY")

    for tid, t in THRESHOLD_REGISTRY.items():
        effect_id = t.get("effect_id")
        if effect_id and verify_effect_exists(effect_id):
            effect = get_effect(effect_id)
            if tid not in effect.get("source_thresholds", []):
                errors["threshold_not_in_effect_source"].append(f"{tid} -> {effect_id} but not in source_thresholds")

    for eid, e in EFFECT_LEDGER.items():
        if e.get("source_thresholds") and not any(
            t.get("effect_id") == eid for t in THRESHOLD_REGISTRY.values()
        ):
            errors["orphan_effects"].append(f"{eid}: has source_thresholds but no threshold points to it")

    return errors


# =============================================================================
# ✅ F‑41: Runtime EffectRecord با Schema کامل
# =============================================================================
@dataclass
class EffectRecord:
    """
    ✅ F‑41: Immutable snapshot of a FactorEvent for audit purposes.

    Contains all formal schema fields to ensure consistent audit trail.
    """
    # --- Identity ---
    record_id: str
    factor_name: str
    channel: str
    owner: str
    effect: float
    dedup_group: str
    status: str

    # --- ✅ F‑41: Formal Schema Fields ---
    root_cause_id: Optional[str] = None
    source: Optional[str] = None
    source_field: Optional[str] = None
    source_type: Optional[str] = None
    direction: Optional[str] = None
    severity: Optional[str] = None
    raw_impact: Optional[float] = None
    applied_impact: Optional[float] = None
    effect_unit: Optional[str] = None
    role: str = "decision_grade"
    diagnostic_only: bool = False
    effect_owner: Optional[str] = None
    effect_id: Optional[str] = None
    calculation_id: Optional[str] = None
    # C-2/C-4-PROP FIX: explicit diagnostic/applied contract
    applied_to_score: bool = False
    applied_to_decision: bool = False

    # --- Free-form metadata ---
    metadata: Dict[str, Any] = field(default_factory=dict)

    # --- Traceability ---
    trace_id: str = ""
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def __post_init__(self):
        self.effect = _to_native(self.effect)
        self.metadata = _to_native(self.metadata) if self.metadata else {}
        self.owner = _to_native(self.owner)
        self.factor_name = _to_native(self.factor_name)
        self.channel = _to_native(self.channel)
        self.dedup_group = _to_native(self.dedup_group)
        self.status = _to_native(self.status)
        if self.raw_impact is not None:
            self.raw_impact = _to_native(self.raw_impact)
        if self.applied_impact is not None:
            self.applied_impact = _to_native(self.applied_impact)

    def to_dict(self) -> Dict[str, Any]:
        """✅ F‑41: Return full schema (with formal fields) as JSON-serializable dict."""
        return {
            "record_id": self.record_id,
            "effect_id": self.effect_id,
            "factor_name": self.factor_name,
            "channel": self.channel,
            "owner": self.owner,
            "effect": self.effect,
            "dedup_group": self.dedup_group,
            "status": self.status,
            # Formal Schema
            "root_cause_id": self.root_cause_id,
            "source": self.source,
            "source_field": self.source_field,
            "source_type": self.source_type,
            "direction": self.direction,
            "severity": self.severity,
            "raw_impact": self.raw_impact,
            "applied_impact": self.applied_impact,
            "effect_unit": self.effect_unit,
            "role": self.role,
            "diagnostic_only": self.diagnostic_only,
            "effect_owner": self.effect_owner,
            "calculation_id": self.calculation_id,
            # C-2/C-4-PROP FIX: applied flags in audit trail
            "applied_to_score": self.applied_to_score,
            "applied_to_decision": self.applied_to_decision,
            # Free-form
            "metadata": self.metadata,
            # Traceability
            "trace_id": self.trace_id,
            "timestamp": self.timestamp,
        }


class EffectLedger:
    """
    Runtime ledger for recording FactorEvents as EffectRecords.
    """

    VALID_STATUSES = {"applied", "rejected", "pending"}

    def __init__(self):
        self._records: List[EffectRecord] = []
        self._records_by_trace: Dict[str, EffectRecord] = {}
        self.runtime_collector = None
        self._factor_registry = None

    def reset(self) -> None:
        """
        ✅ PATCH-71a (Cycle 2, F-03): پاک‌سازی رکوردهای runtime.

        چرا لازم است؟
            EffectLedger فقط یک‌بار در Pipeline.__init__ ساخته می‌شود،
            ولی FactorRegistry در هر run() بازسازی می‌شود و همان
            effect_ledger را share می‌کند. بدون reset، رکوردهای نماد
            قبلی به نماد بعدی leak می‌کنند (memory accumulation + risk
            of cross-symbol contamination در _records_by_trace).

        اثبات مشکل (Pre-condition test):
            symbols = ['TEST_A', 'TEST_B', 'TEST_C']
            records = [1, 2, 3]  → رشد خطی به ازای هر نماد

        چه چیزی پاک می‌شود؟
            - _records: لیست EffectRecordهای ثبت‌شده
            - _records_by_trace: index trace_id → EffectRecord

        چه چیزی حفظ می‌شود؟
            - runtime_collector: reference ثابت (از Pipeline تزریق شده)
            - _factor_registry: reference ثابت (از Pipeline تزریق شده)
            - کلاس‌ها، ثابت‌ها، متدها: بدون تغییر
        """
        self._records.clear()
        self._records_by_trace.clear()

    def set_runtime_collector(self, collector) -> None:
        self.runtime_collector = collector

    def set_factor_registry(self, factor_registry) -> None:
        self._factor_registry = factor_registry

    # -----------------------------------------------------------------
    # ✅ F‑41 + F‑11: record_factor_event با اعتبارسنجی کامل
    # -----------------------------------------------------------------
    def record_factor_event(self, factor_event: FactorEvent) -> str:
        """
        ✅ F‑41: Validates, snapshots, and stores a FactorEvent as immutable EffectRecord.
        ✅ F‑11: Warns if evidence_id refers to unknown effect.
        """
        # --- Validation ---
        if factor_event is None:
            raise InvalidFactorEventError("FactorEvent cannot be None.")
        if not getattr(factor_event, 'trace_id', None):
            raise InvalidFactorEventError("FactorEvent must have a trace_id.")
        if getattr(factor_event, 'status', None) not in self.VALID_STATUSES:
            raise InvalidFactorEventError(
                f"Invalid status: {getattr(factor_event, 'status', None)}"
            )
        if not isinstance(getattr(factor_event, 'effect', None), (int, float)):
            raise InvalidFactorEventError(
                f"Effect must be numeric: {type(getattr(factor_event, 'effect', None))}"
            )

        # --- Duplicate check ---
        if factor_event.trace_id in self._records_by_trace:
            # برای سازگاری backward، اگر رکورد قبلی با همان trace_id وجود دارد،
            # همان record_id را برمی‌گردانیم (به‌جای پرتاب استثنا).
            return self._records_by_trace[factor_event.trace_id].record_id

        # --- ✅ F‑11: Warn for unknown effect_id ---
        evidence_id = getattr(factor_event, 'evidence_id', None)
        if evidence_id and not is_known_effect(evidence_id):
            logger_msg = (
                f"Unknown effect_id '{evidence_id}' "
                f"from factor '{getattr(factor_event, 'factor_name', 'unknown')}'. "
                f"Add to EFFECT_LEDGER or fix threshold_registry."
            )
            try:
                import logging
                logging.getLogger(__name__).warning(logger_msg)
            except Exception:
                pass

        # --- Snapshot ---
        metadata_copy = dict(factor_event.metadata) if getattr(factor_event, 'metadata', None) else {}

        record = EffectRecord(
            record_id=factor_event.trace_id,
            factor_name=factor_event.factor_name,
            channel=factor_event.channel,
            owner=factor_event.owner,
            effect=factor_event.effect,
            dedup_group=factor_event.dedup_group,
            status=factor_event.status,
            # ✅ F‑41: Formal schema fields
            root_cause_id=getattr(factor_event, 'root_cause_id', None),
            source=getattr(factor_event, 'source', None),
            source_field=getattr(factor_event, 'source_field', None),
            source_type=getattr(factor_event, 'source_type', None),
            direction=getattr(factor_event, 'direction', None),
            severity=getattr(factor_event, 'severity', None),
            raw_impact=getattr(factor_event, 'raw_impact', None),
            applied_impact=getattr(factor_event, 'applied_impact', None),
            effect_unit=getattr(factor_event, 'effect_unit', None),
            role=getattr(factor_event, 'role', 'decision_grade'),
            diagnostic_only=bool(getattr(factor_event, 'diagnostic_only', False)),
            effect_owner=getattr(factor_event, 'effect_owner', None),
            effect_id=evidence_id,
            calculation_id=getattr(factor_event, 'calculation_id', None),
            # C-2/C-4-PROP FIX: propagate contract flags
            applied_to_score=bool(getattr(factor_event, 'applied_to_score', False)),
            applied_to_decision=bool(getattr(factor_event, 'applied_to_decision', False)),
            # Free-form
            metadata=metadata_copy,
            # Traceability
            trace_id=factor_event.trace_id,
            timestamp=getattr(factor_event, 'timestamp', datetime.now(timezone.utc).isoformat()),
        )

        self._records.append(record)
        self._records_by_trace[record.trace_id] = record

        if self.runtime_collector:
            self.runtime_collector.add_observation(
                category="effect",
                event="recorded",
                details={
                    "effect_id": record.effect_id,
                    "factor_name": record.factor_name,
                    "effect": record.effect,
                    "status": record.status,
                }
            )

        return record.record_id

    # -----------------------------------------------------------------
    # Querying
    # -----------------------------------------------------------------
    def get_effects_by_owner(self, owner: str) -> List[EffectRecord]:
        return [r for r in self._records if r.owner == owner]

    def get_effects_by_group(self, dedup_group: str) -> List[EffectRecord]:
        return [r for r in self._records if r.dedup_group == dedup_group]

    def get_summary(self) -> dict:
        total_applied = sum(_to_native(r.effect) for r in self._records if r.status == "applied")
        total_rejected = sum(_to_native(r.effect) for r in self._records if r.status == "rejected")
        return {
            "total_records": len(self._records),
            "applied_count": sum(1 for r in self._records if r.status == "applied"),
            "rejected_count": sum(1 for r in self._records if r.status == "rejected"),
            "total_applied_effect": _to_native(total_applied),
            "total_rejected_effect": _to_native(total_rejected),
        }

    def to_dict_list(self) -> List[Dict[str, Any]]:
        """✅ F‑41: Full schema output."""
        return [r.to_dict() for r in self._records]

    def get_effect_governance(self) -> Dict[str, Any]:
        governance = {
            "ledger_records": self.to_dict_list(),
            "effect_summary": self.get_summary(),
        }
        if self._factor_registry is not None:
            governance["applied_factors"] = self._factor_registry.get_applied_factors() if hasattr(self._factor_registry, 'get_applied_factors') else []
            governance["rejected_factors"] = self._factor_registry.get_rejected_factors() if hasattr(self._factor_registry, 'get_rejected_factors') else []
        else:
            governance["applied_factors"] = []
            governance["rejected_factors"] = []
        return governance


# =============================================================================
# Self-Test
# =============================================================================
if __name__ == "__main__":
    print("=" * 70)
    print("EFFECT LEDGER v" + MODULE_VERSION)
    print("=" * 70)

    print(f"\n📊 Total Effects: {get_effect_count()}")
    print(f"  Numeric Effects: {get_numeric_effect_count()}")
    print(f"  Diagnostic Effects: {get_diagnostic_effect_count()}")

    print(f"\n📋 Double-Count Groups:")
    for group in sorted(get_double_count_groups()):
        effects = get_effects_by_double_count_group(group)
        print(f"  {group}: {len(effects)} effects")

    print(f"\n👥 Owners:")
    owners = {}
    for effect in EFFECT_LEDGER.values():
        owner = effect.get("owner", "unknown")
        owners[owner] = owners.get(owner, 0) + 1
    for owner, count in sorted(owners.items()):
        print(f"  {owner}: {count}")

    print("\n🔍 Consistency Validation:")
    errors = validate_consistency()
    if not any(errors.values()):
        print("✅ No inconsistencies found.")
    else:
        for category, items in errors.items():
            if items:
                print(f"❌ {category}:")
                for item in items:
                    print(f"   - {item}")

    for eid in [
        "EFF_STRUCTURAL_GATE_LEVERAGE",
        "EFF_STRUCTURAL_GATE_ROE",
        "EFF_STRUCTURAL_GATE_CASH_QUALITY",
        "EFF_GROWTH_STABILITY_LOW_RISK",
        "EFF_GROWTH_RECOVERY",
        "EFF_CONSTRAINT_DEBT_CRITICAL",
        "EFF_MISSING_DATA_PENALTY",
    ]:
        if verify_effect_exists(eid):
            print(f"✅ {eid} found")
        else:
            print(f"❌ {eid} NOT found")

    # ========== Test Runtime Ledger ==========
    print("\n" + "=" * 70)
    print("Testing Runtime EffectLedger (F‑41)")
    print("=" * 70)

    sample_event = FactorEvent(
        trace_id=str(uuid.uuid4()),
        factor_name="debt_to_asset",
        channel="fundamental",
        owner="RiskEngine",
        effect=-5.0,
        dedup_group="capital_structure_debt",
        status="applied",
        metadata={"threshold_id": "THR_DEBT_ASSET_RISK_HIGH"}
    )

    ledger = EffectLedger()
    effect_id = ledger.record_factor_event(sample_event)
    print(f"Recorded effect_id: {effect_id}")

    duplicate_id = ledger.record_factor_event(sample_event)
    print(f"Duplicate attempt returned: {duplicate_id} (should be same)")
    print(f"Total records: {len(ledger._records)} (should be 1)")

    summary = ledger.get_summary()
    print(f"Summary: {summary}")

    records_list = ledger.to_dict_list()
    print(f"to_dict_list returned {len(records_list)} record(s)")
    if records_list:
        print("First record keys:", sorted(records_list[0].keys()))

    print("\n✅ Effect Ledger loaded successfully.")