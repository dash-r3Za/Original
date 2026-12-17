# threshold_registry.py (v1.47 – F‑44 Structural Gate + F‑22/F‑11 Helper APIs + PATCH-CFO-03 stability fix)
"""
Canonical Threshold Registry – نسخه ۱.۴۷

اصلاحات این نسخه (R44):
- F‑44: افزودن ۳ Threshold جدید برای Structural Gates:
    THR_STRUCTURAL_GATE_LEVERAGE, THR_STRUCTURAL_GATE_ROE, THR_STRUCTURAL_GATE_CASH
  هم‌راستا با EFF_STRUCTURAL_GATE_LEVERAGE/ROE/CASH_QUALITY در effect_ledger v1.31.
- F‑22: افزودن Helper APIs برای single-source-of-truth:
    * get_threshold_info(threshold_id) → dict کامل
    * get_threshold_value(threshold_id) → مقدار عددی
    * get_operator_evaluator() → تابع ارزیابی operator
- F‑11: افزودن check_effect_exists(threshold_id, effect_ledger) برای هشدار
    Effectهای ناشناخته در زمان Development.
- F‑40: MODULE_VERSION = "v1.45", REGISTRY_VERSION = "v1.44".

اصلاحات نسخه ۱.۴۳ (حفظ‌شده):
- F‑40: MODULE_VERSION + REGISTRY_VERSION.

اصلاحات نسخه ۱.۴۲-F38Fix (حفظ‌شده):
- effect_id در THR_GROWTH_STABILITY_LOW = EFF_GROWTH_STABILITY_LOW_RISK
- حفظ is_diagnostic_only=True برای Growth Stability thresholds.
"""

import os
import re
from datetime import datetime, timezone
from typing import Dict, List, Any, Optional, Callable


# =============================================================================
# ✅ F‑40: نسخه رسمی
# =============================================================================
MODULE_VERSION = "v1.47"  # PATCH-CFO-03: fix THR_STABILITY_FACTOR_MIN consistency
REGISTRY_VERSION = MODULE_VERSION   # PATCH-49: align version strings


THRESHOLD_REGISTRY_SCHEMA_VERSION = "1.44"

THRESHOLD_REGISTRY: Dict[str, Dict[str, Any]] = {}

# -----------------------------------------------------------------------------
# Aggregation Policy Mapping
# -----------------------------------------------------------------------------
AGGREGATION_POLICIES: Dict[str, str] = {
    "capital_structure_debt": "max",
    "earnings_quality": "max",
    "valuation_risk": "max",
    "growth_quality": "max",
    "operating_cashflow": "max",
    "dividend_sustainability": "max",
    "price_divergence": "max",
    "data_consistency": "max",
    "data_anomaly": "max",
    "cash_conversion": "max",
    "risk_level": "sum",
    "stars": "max",
    "gate": "min",
    "stability_factor": "min",
    "data_trust": "min",
    "classification": "max",
    "missing_data": "sum",
    "momentum_persistence": "max",
    "momentum_trend": "max",
    "revenue_trend": "max",
    "cashflow_trend": "max",
    "debt_trend": "max",
    "margin_stability": "max",
    "valuation_trend": "max",
    "roe_trend": "max",
    "dividend_trend": "max",
}

def get_aggregation_policy(group: str) -> str:
    return AGGREGATION_POLICIES.get(group, "max")


def _add_threshold(
    *,
    id: str,
    metric: str,
    operator: str,
    value: Any,
    unit: str,
    display_value: str,
    owner: str,
    layer: str,
    semantic_role: str,
    condition: Dict[str, Any],
    effect_id: Optional[str],
    status: Dict[str, bool],
    source: Dict[str, Optional[str]],
    duplicate_group: str,
    input_dependency: Optional[List[str]] = None,
    test_metric: Optional[str] = "forward_return_12m",
    test_period: Optional[str] = "12M",
    test_direction: Optional[str] = "higher_better",
    historical_testable: bool = True,
    is_diagnostic_only: bool = False,
    notes: Optional[str] = None,
    severity: Optional[str] = None,
    effect_type: Optional[str] = None,
    effect_magnitude: Optional[Any] = None,
    industry_awareness: bool = False,
    regime_awareness: bool = False,
    calibration_status: str = "uncalibrated",
    calibration_notes: Optional[str] = None,
    band_low: Optional[Any] = None,
    band_high: Optional[Any] = None,
    is_multi_factor: bool = False,
    dependent_thresholds: Optional[List[str]] = None,
) -> None:
    # P2-15: guard against silent duplicate overwrite
    if id in THRESHOLD_REGISTRY:
        import logging as _lg
        _lg.getLogger(__name__).warning(
            "P2-15: duplicate threshold_id ignored: %s", id)
        return
    THRESHOLD_REGISTRY[id] = {
        "id": id,
        "metric": metric,
        "operator": operator,
        "value": value,
        "unit": unit,
        "display_value": display_value,
        "owner": owner,
        "layer": layer,
        "semantic_role": semantic_role,
        "condition": condition,
        "effect_id": effect_id,
        "status": status,
        "source": source,
        "duplicate_group": duplicate_group,
        "input_dependency": input_dependency or [metric],
        "test_metric": test_metric,
        "test_period": test_period,
        "test_direction": test_direction,
        "historical_testable": historical_testable,
        "is_diagnostic_only": is_diagnostic_only,
        "notes": notes,
        "severity": severity if severity is not None else ("diagnostic" if is_diagnostic_only else "info"),
        "effect_type": effect_type or ("diagnostic_only" if is_diagnostic_only else "unknown"),
        "effect_magnitude": effect_magnitude,
        "industry_awareness": industry_awareness,
        "regime_awareness": regime_awareness,
        "calibration_status": calibration_status,
        "calibration_notes": calibration_notes,
        "band_low": band_low,
        "band_high": band_high,
        "is_multi_factor": is_multi_factor,
        "dependent_thresholds": dependent_thresholds or [],
        "last_verified": None,
    }


# =============================================================================
# Debt / Asset
# =============================================================================
_add_threshold(
    id="THR_DEBT_ASSET_FLAG_HIGH",
    metric="debt_to_asset",
    operator=">",
    value=0.55,
    unit="ratio",
    display_value="55%",
    owner="FlagEngine",
    layer="flag",
    semantic_role="detection",
    condition={"type": "simple", "metric": "debt_to_asset", "operator": ">", "value": 0.55, "unit": "ratio"},
    effect_id="EFF_FLAG_DEBT_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "flags.thresholds.debt_high", "file": None, "symbol": None, "line": None},
    duplicate_group="capital_structure_debt",
    is_diagnostic_only=False,
    input_dependency=["debt_to_asset"],
    test_metric="max_drawdown_12m",
    test_period="12M",
    test_direction="lower_better",
    severity="minor",
    effect_type="numeric_flag",
    effect_magnitude="dynamic",
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
    calibration_notes="Threshold should be industry-adjusted",
    notes="Debt/Asset > 55% flags high leverage (numeric flag)",
)

_add_threshold(
    id="THR_DEBT_ASSET_RISK_HIGH",
    metric="debt_to_asset",
    operator=">",
    value=0.60,
    unit="ratio",
    display_value="60%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "debt_to_asset", "operator": ">", "value": 0.60, "unit": "ratio"},
    effect_id="EFF_RISK_DEBT_HIGH_DIAGNOSTIC",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.debt_asset_high", "file": None, "symbol": None, "line": None},
    duplicate_group="capital_structure_debt",
    is_diagnostic_only=True,
    input_dependency=["debt_to_asset"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Diagnostic only",
)

_add_threshold(
    id="THR_DEBT_ASSET_FH_HIGH",
    metric="debt_to_asset",
    operator=">",
    value=0.65,
    unit="ratio",
    display_value="65%",
    owner="FinancialHealthAnalyzer",
    layer="analyzer",
    semantic_role="score_cap",
    condition={"type": "simple", "metric": "debt_to_asset", "operator": ">", "value": 0.65, "unit": "ratio"},
    effect_id="EFF_FH_DEBT_HIGH_CAP",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "financial_health.debt_asset_high_threshold", "file": None, "symbol": None, "line": None},
    duplicate_group="capital_structure_debt",
    input_dependency=["debt_to_asset"],
    severity="major",
    effect_type="score_cap",
    effect_magnitude="cap",
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
)

_add_threshold(
    id="THR_DEBT_ASSET_POLICY_HIGH",
    metric="debt_to_asset",
    operator=">",
    value=0.70,
    unit="ratio",
    display_value="70%",
    owner="PolicyEngine",
    layer="policy",
    semantic_role="policy_adjustment",
    condition={"type": "simple", "metric": "debt_to_asset", "operator": ">", "value": 0.70, "unit": "ratio"},
    effect_id="EFF_POLICY_DEBT_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "policy_engine.thresholds.debt_asset_high", "file": None, "symbol": None, "line": None},
    duplicate_group="capital_structure_debt",
    input_dependency=["debt_to_asset"],
    severity="major",
    effect_type="policy_modifier",
    effect_magnitude="modifier",
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
)

_add_threshold(
    id="THR_DEBT_ASSET_CONSTRAINT_CRITICAL",
    metric="debt_to_asset",
    operator=">=",
    value=0.95,
    unit="ratio",
    display_value="95%",
    owner="ConstraintEngine",
    layer="constraint",
    semantic_role="gate_only",
    condition={"type": "simple", "metric": "debt_to_asset", "operator": ">=", "value": 0.95, "unit": "ratio"},
    effect_id="EFF_CONSTRAINT_DEBT_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "constraints.debt_critical_threshold", "file": None, "symbol": None, "line": None},
    duplicate_group="capital_structure_debt",
    input_dependency=["debt_to_asset"],
    severity="critical",
    effect_type="star_cap",
    effect_magnitude={"max_stars": 2},
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
)

_add_threshold(
    id="THR_DEBT_ASSET_RISK_CRITICAL",
    metric="debt_to_asset",
    operator=">=",
    value=1.00,
    unit="ratio",
    display_value="100%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_critical",
    condition={"type": "simple", "metric": "debt_to_asset", "operator": ">=", "value": 1.00, "unit": "ratio"},
    effect_id="EFF_RISK_DEBT_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.debt_asset_critical", "file": None, "symbol": None, "line": None},
    duplicate_group="capital_structure_debt",
    is_diagnostic_only=True,
    input_dependency=["debt_to_asset"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
)

_add_threshold(
    id="THR_FLAG_DEBT_CRITICAL",
    metric="debt_to_asset",
    operator=">=",
    value=1.00,
    unit="ratio",
    display_value="100%",
    owner="FlagEngine",
    layer="flag",
    semantic_role="hard_constraint",
    condition={"type": "simple", "metric": "debt_to_asset", "operator": ">=", "value": 1.00, "unit": "ratio"},
    effect_id="EFF_FLAG_DEBT_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "flags.thresholds.debt_critical", "file": None, "symbol": None, "line": None},
    duplicate_group="capital_structure_debt",
    input_dependency=["debt_to_asset"],
    severity="critical",
    effect_type="numeric_flag",
    effect_magnitude="dynamic",
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
)


# =============================================================================
# ✅ F‑44: Structural Gate Thresholds (3 جدید)
# =============================================================================
_add_threshold(
    id="THR_STRUCTURAL_GATE_LEVERAGE",
    metric="debt_to_asset+interest_coverage_ratio",
    operator="compound",
    value={"leverage_high": 0.65, "icr_tight": 8.0,
           "leverage_moderate": 0.60, "icr_loose": 10.0,
           "leverage_floor": 0.55},
    unit="ratio",
    display_value="lev>=0.65 & icr<8 (high) / lev>=0.55 (medium)",
    owner="RiskEngine",
    layer="risk",
    semantic_role="structural_gate",
    condition={
        "type": "compound",
        "operator": "OR",
        "clauses": [
            {"id": "high", "operator": "AND", "clauses": [
                {"metric": "debt_to_asset", "operator": ">=", "value": 0.65, "unit": "ratio"},
                {"metric": "interest_coverage_ratio", "operator": "<", "value": 8.0, "unit": "ratio"},
            ]},
            {"id": "moderate", "operator": "AND", "clauses": [
                {"metric": "debt_to_asset", "operator": ">=", "value": 0.60, "unit": "ratio"},
                {"metric": "interest_coverage_ratio", "operator": "<", "value": 10.0, "unit": "ratio"},
            ]},
            {"id": "floor", "metric": "debt_to_asset", "operator": ">=", "value": 0.55, "unit": "ratio"},
        ],
    },
    effect_id="EFF_STRUCTURAL_GATE_LEVERAGE",
    status={"declared": True, "code_found": True, "branch_reachable": True, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.structural_gate", "file": "engines_part2.py", "symbol": None, "line": None},
    duplicate_group="capital_structure_debt",
    input_dependency=["debt_to_asset", "interest_coverage_ratio"],
    is_diagnostic_only=True,
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_multi_factor=True,
    notes="F‑44 Structural Gate — leverage/ICR: risk level floor to high/medium based on leverage & ICR.",
)

_add_threshold(
    id="THR_STRUCTURAL_GATE_ROE",
    metric="roe_real",
    operator="<",
    value=0.05,
    unit="ratio",
    display_value="5%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="structural_gate",
    condition={"type": "simple", "metric": "roe_real", "operator": "<", "value": 0.05, "unit": "ratio"},
    effect_id="EFF_STRUCTURAL_GATE_ROE",
    status={"declared": True, "code_found": True, "branch_reachable": True, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.structural_gate.roe_weak", "file": "engines_part2.py", "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe_real", "roe"],
    is_diagnostic_only=True,
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="F‑44 Structural Gate — weak ROE (< 5%) raises risk level floor to at least medium.",
)

_add_threshold(
    id="THR_STRUCTURAL_GATE_CASH",
    metric="canonical_cash_quality",
    operator="<",
    value=0.40,
    unit="ratio",
    display_value="0.40",
    owner="RiskEngine",
    layer="risk",
    semantic_role="structural_gate",
    condition={"type": "simple", "metric": "canonical_cash_quality", "operator": "<", "value": 0.40, "unit": "ratio"},
    effect_id="EFF_STRUCTURAL_GATE_CASH_QUALITY",
    status={"declared": True, "code_found": True, "branch_reachable": True, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.structural_gate.cash_quality_weak", "file": "engines_part2.py", "symbol": None, "line": None},
    duplicate_group="operating_cashflow",
    input_dependency=["canonical_cash_quality"],
    is_diagnostic_only=True,
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="F‑44 Structural Gate — weak cash quality (< 0.40) raises risk level floor to at least medium.",
)


# =============================================================================
# Policy Growth Quality / Momentum Valuation Conflict
# =============================================================================
_add_threshold(
    id="THR_POLICY_GROWTH_QUALITY_LOW",
    metric="growth_quality_score",
    operator="<",
    value=30.0,
    unit="score",
    display_value="30",
    owner="PolicyEngine",
    layer="policy",
    semantic_role="policy_adjustment",
    condition={"type": "simple", "metric": "growth_quality_score", "operator": "<", "value": 30.0, "unit": "score"},
    effect_id="EFF_POLICY_GROWTH_QUALITY_LOW",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "policy_engine.thresholds.quality_score_low", "file": None, "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["growth_quality_score"],
    severity="major",
    effect_type="policy_modifier",
    effect_magnitude="modifier",
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Low growth quality policy modifier",
)

_add_threshold(
    id="THR_POLICY_MOMENTUM_VALUATION_CONFLICT",
    metric="momentum_valuation_gap",
    operator=">",
    value=30.0,
    unit="score",
    display_value="30",
    owner="PolicyEngine",
    layer="policy",
    semantic_role="policy_adjustment",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "mom_high", "metric": "momentum_score", "operator": ">", "value": 70.0, "unit": "score"},
            {"id": "val_low", "metric": "valuation_score", "operator": "<", "value": 35.0, "unit": "score"},
        ],
    },
    effect_id="EFF_POLICY_MOMENTUM_VALUATION_CONFLICT",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "policy_engine.thresholds.mom_high", "file": None, "symbol": None, "line": None},
    duplicate_group="price_divergence",
    input_dependency=["momentum_score", "valuation_score"],
    severity="major",
    effect_type="policy_modifier",
    effect_magnitude="modifier",
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_multi_factor=True,
    dependent_thresholds=["THR_VAL_SCORE_LOW", "THR_MOM_SCORE_HIGH"],
    notes="Momentum high and valuation low conflict policy",
)

# K-30 / J-7 (2026-10-16, app318): The above threshold references
# dependent_thresholds ["THR_VAL_SCORE_LOW", "THR_MOM_SCORE_HIGH"], but
# neither was declared. This broke validation: any consumer resolving
# dependent_thresholds raised ThresholdNotFoundError. Values mirror
# config (policy_engine.thresholds.val_low_flag=35, .mom_high_flag=70).
_add_threshold(
    id="THR_VAL_SCORE_LOW",
    metric="valuation_score",
    operator="<",
    value=35.0,
    unit="score_0_100",
    display_value="35",
    owner="PolicyEngine",
    layer="policy",
    semantic_role="policy_adjustment",
    condition={"type": "simple", "metric": "valuation_score",
               "operator": "<", "value": 35.0, "unit": "score_0_100"},
    effect_id="EFF_POLICY_MOMENTUM_VALUATION_CONFLICT",
    status={"declared": True, "code_found": True,
            "branch_reachable": True, "runtime_observed": False,
            "effect_observed": False},
    source={"config_path": "policy_engine.thresholds.val_low_flag",
            "file": "engines_part1.py", "symbol": None, "line": None},
    duplicate_group="price_divergence",
    input_dependency=["valuation_score"],
    severity="major",
    effect_type="policy_modifier",
    effect_magnitude="modifier",
    calibration_status="uncalibrated",
    notes="K-30: declared to satisfy dependent_thresholds of THR_POLICY_MOMENTUM_VALUATION_CONFLICT.",
)

_add_threshold(
    id="THR_MOM_SCORE_HIGH",
    metric="momentum_score",
    operator=">",
    value=70.0,
    unit="score_0_100",
    display_value="70",
    owner="PolicyEngine",
    layer="policy",
    semantic_role="policy_adjustment",
    condition={"type": "simple", "metric": "momentum_score",
               "operator": ">", "value": 70.0, "unit": "score_0_100"},
    effect_id="EFF_POLICY_MOMENTUM_VALUATION_CONFLICT",
    status={"declared": True, "code_found": True,
            "branch_reachable": True, "runtime_observed": False,
            "effect_observed": False},
    source={"config_path": "policy_engine.thresholds.mom_high_flag",
            "file": "engines_part1.py", "symbol": None, "line": None},
    duplicate_group="price_divergence",
    input_dependency=["momentum_score"],
    severity="major",
    effect_type="policy_modifier",
    effect_magnitude="modifier",
    calibration_status="uncalibrated",
    notes="K-30: declared to satisfy dependent_thresholds of THR_POLICY_MOMENTUM_VALUATION_CONFLICT.",
)


# =============================================================================
# PE
# =============================================================================
_add_threshold(
    id="THR_PE_FLAG_HIGH_WARNING",
    metric="pe",
    operator=">",
    value=25.0,
    unit="ratio",
    display_value="25",
    owner="FlagEngine",
    layer="flag",
    semantic_role="detection",
    condition={"type": "simple", "metric": "pe", "operator": ">", "value": 25.0, "unit": "ratio"},
    effect_id="EFF_FLAG_PE_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "flags.thresholds.pe_high_warning", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["pe"],
    severity="minor",
    effect_type="numeric_flag",
    effect_magnitude="dynamic",
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
)

_add_threshold(
    id="THR_PE_RISK_HIGH",
    metric="pe",
    operator=">",
    value=15.0,
    unit="ratio",
    display_value="15",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "pe", "operator": ">", "value": 15.0, "unit": "ratio"},
    effect_id="EFF_RISK_PE_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.pe_high", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["pe"],
    severity="minor",
    effect_type="risk_points",
    effect_magnitude=8,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
)

_add_threshold(
    id="THR_PE_RISK_VERY_HIGH",
    metric="pe",
    operator=">",
    value=30.0,
    unit="ratio",
    display_value="30",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "pe", "operator": ">", "value": 30.0, "unit": "ratio"},
    effect_id="EFF_RISK_PE_VERY_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.valuation_risk.pe_high", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["pe"],
    severity="major",
    effect_type="risk_points",
    effect_magnitude=15,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
)

_add_threshold(
    id="THR_PE_OPPORTUNITY_MAX",
    metric="pe",
    operator=">",
    value=50.0,
    unit="ratio",
    display_value="50",
    owner="OpportunityBooster",
    layer="diagnostic",
    semantic_role="diagnostic",
    condition={"type": "simple", "metric": "pe", "operator": ">", "value": 50.0, "unit": "ratio"},
    effect_id="EFF_OPPORTUNITY_PE_MAX",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "pipeline.opportunity_booster.pe_max", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    is_diagnostic_only=True,
    input_dependency=["pe"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
)


# =============================================================================
# ValuationAnalyzer PE Thresholds
# =============================================================================
_add_threshold(
    id="THR_VAL_PE_NEGATIVE",
    metric="pe",
    operator="<=",
    value=0.0,
    unit="ratio",
    display_value="0",
    owner="ValuationAnalyzer",
    layer="analyzer",
    semantic_role="score_set",
    condition={"type": "simple", "metric": "pe", "operator": "<=", "value": 0.0, "unit": "ratio"},
    effect_id="EFF_VAL_PE_NEGATIVE",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "valuation.pe_negative_floor", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["pe"],
    severity="critical",
    effect_type="score_set",
    effect_magnitude=10,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="If PE <= 0, score is set to 10",
)

_add_threshold(
    id="THR_VAL_PE_LOW_TRAP",
    metric="pe",
    operator="<",
    value=3.0,
    unit="ratio",
    display_value="3",
    owner="ValuationAnalyzer",
    layer="analyzer",
    semantic_role="detection",
    condition={"type": "simple", "metric": "pe", "operator": "<", "value": 3.0, "unit": "ratio"},
    effect_id="EFF_VAL_PE_LOW_TRAP",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "valuation.pe_low_trap", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["pe"],
    severity="major",
    effect_type="detection",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="PE < 3 indicates possible value trap",
)

_add_threshold(
    id="THR_VAL_PE_HIGH_WARNING",
    metric="pe",
    operator=">",
    value=25.0,
    unit="ratio",
    display_value="25",
    owner="ValuationAnalyzer",
    layer="analyzer",
    semantic_role="detection",
    condition={"type": "simple", "metric": "pe", "operator": ">", "value": 25.0, "unit": "ratio"},
    effect_id="EFF_VAL_PE_HIGH_WARNING",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "valuation.pe_high_warning", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["pe"],
    severity="minor",
    effect_type="detection",
    effect_magnitude=None,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="PE > 25 triggers warning flag",
)

_add_threshold(
    id="THR_VAL_PE_EXTREME",
    metric="pe",
    operator=">",
    value=40.0,
    unit="ratio",
    display_value="40",
    owner="ValuationAnalyzer",
    layer="analyzer",
    semantic_role="detection",
    condition={"type": "simple", "metric": "pe", "operator": ">", "value": 40.0, "unit": "ratio"},
    effect_id="EFF_VAL_PE_EXTREME",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "valuation.pe_extreme", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["pe"],
    severity="major",
    effect_type="detection",
    effect_magnitude=None,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="PE > 40 indicates extreme valuation",
)


# =============================================================================
# ValuationAnalyzer ROE Thresholds
# =============================================================================
_add_threshold(
    id="THR_VAL_ROE_NEGATIVE",
    metric="roe",
    operator="<",
    value=0.0,
    unit="ratio",
    display_value="0%",
    owner="ValuationAnalyzer",
    layer="analyzer",
    semantic_role="branch_selection",
    condition={"type": "simple", "metric": "roe", "operator": "<", "value": 0.0, "unit": "ratio"},
    effect_id="EFF_VAL_ROE_NEGATIVE",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "valuation.pb_negative_roe_mid", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe"],
    severity="major",
    effect_type="branch_selection",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE < 0 triggers negative ROE PB scoring branch",
)

_add_threshold(
    id="THR_VAL_ROE_LOW",
    metric="roe",
    operator="<",
    value=0.05,
    unit="ratio",
    display_value="5%",
    owner="ValuationAnalyzer",
    layer="analyzer",
    semantic_role="branch_selection",
    condition={"type": "simple", "metric": "roe", "operator": "<", "value": 0.05, "unit": "ratio"},
    effect_id="EFF_VAL_ROE_LOW",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "valuation.pb_low_roe", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe"],
    severity="moderate",
    effect_type="branch_selection",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE < 5% triggers low ROE PB scoring branch",
)

_add_threshold(
    id="THR_VAL_PB_ROE_HIGH",
    metric="roe",
    operator=">",
    value=1.5,
    unit="ratio",
    display_value="150%",
    owner="ValuationAnalyzer",
    layer="analyzer",
    semantic_role="score_cap",
    condition={"type": "simple", "metric": "roe", "operator": ">", "value": 1.5, "unit": "ratio"},
    effect_id="EFF_VAL_PB_ROE_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "valuation.pb_roe_high_threshold", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe"],
    severity="major",
    effect_type="score_cap",
    effect_magnitude="cap",
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE > 150% triggers PB score cap",
)


# =============================================================================
# ProfitabilityAnalyzer Thresholds
# =============================================================================
_add_threshold(
    id="THR_PROF_ROE_MIN_VALID",
    metric="roe",
    operator=">",
    value=-1.0,
    unit="ratio",
    display_value="-100%",
    owner="ProfitabilityAnalyzer",
    layer="analyzer",
    semantic_role="branch_selection",
    condition={"type": "simple", "metric": "roe", "operator": ">", "value": -1.0, "unit": "ratio"},
    effect_id="EFF_PROF_ROE_MIN_VALID",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "profitability.roe_min_valid", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe"],
    severity="info",
    effect_type="branch_selection",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE > -100% allows normal scoring; otherwise default score",
)

_add_threshold(
    id="THR_PROF_ROE_RISK_WEAK",
    metric="roe",
    operator="<",
    value=0.05,
    unit="ratio",
    display_value="5%",
    owner="ProfitabilityAnalyzer",
    layer="analyzer",
    semantic_role="risk_modifier",
    condition={"type": "simple", "metric": "roe", "operator": "<", "value": 0.05, "unit": "ratio"},
    effect_id="EFF_PROF_ROE_RISK_WEAK",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "profitability.roe_risk_modifier.weak_threshold", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe"],
    severity="moderate",
    effect_type="risk_modifier",
    effect_magnitude="modifier",
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE < 5% applies weak ROE risk penalty",
)

_add_threshold(
    id="THR_PROF_ROE_RISK_MODERATE",
    metric="roe",
    operator="<",
    value=0.10,
    unit="ratio",
    display_value="10%",
    owner="ProfitabilityAnalyzer",
    layer="analyzer",
    semantic_role="risk_modifier",
    condition={"type": "simple", "metric": "roe", "operator": "<", "value": 0.10, "unit": "ratio"},
    effect_id="EFF_PROF_ROE_RISK_MODERATE",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "profitability.roe_risk_modifier.moderate_threshold", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe"],
    severity="moderate",
    effect_type="risk_modifier",
    effect_magnitude="modifier",
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE < 10% applies moderate ROE risk penalty",
)


# =============================================================================
# GrowthAnalyzer Thresholds
# =============================================================================
_add_threshold(
    id="THR_GROWTH_NEGATIVE_PENALTY",
    metric="avg_growth",
    operator="<",
    value=0.0,
    unit="ratio",
    display_value="0%",
    owner="GrowthAnalyzer",
    layer="analyzer",
    semantic_role="risk_modifier",
    condition={"type": "simple", "metric": "avg_growth", "operator": "<", "value": 0.0, "unit": "ratio"},
    effect_id="EFF_GROWTH_NEGATIVE_PENALTY",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "growth.negative_growth_penalty", "file": None, "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["revenue_growth_3m", "revenue_growth_9m"],
    severity="major",
    effect_type="risk_modifier",
    effect_magnitude="penalty",
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="Average growth < 0 triggers penalty",
)

_add_threshold(
    id="THR_GROWTH_CONSISTENCY_LOW",
    metric="growth_consistency",
    operator="<",
    value=0.15,
    unit="ratio",
    display_value="15%",
    owner="GrowthQualityEngine",
    layer="analyzer",
    semantic_role="detection",
    condition={"type": "simple", "metric": "growth_consistency", "operator": "<", "value": 0.15, "unit": "ratio"},
    effect_id="EFF_GROWTH_CONSISTENCY_LOW",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "growth.consistency_low", "file": None, "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["growth_consistency"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
    notes="Growth consistency < 15% is diagnostic warning",
)

_add_threshold(
    id="THR_GROWTH_CONSISTENCY_DECISION_LOW",
    metric="growth_consistency",
    operator="<",
    value=0.40,
    unit="ratio",
    display_value="40%",
    owner="GrowthQualityEngine",
    layer="diagnostic",
    semantic_role="diagnostic",
    condition={"type": "simple", "metric": "growth_consistency", "operator": "<", "value": 0.40, "unit": "ratio"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "growth.consistency_decision_low", "file": None, "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["growth_consistency"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
    notes="Diagnostic only – does not affect scoring",
)

_add_threshold(
    id="THR_GROWTH_STABILITY_HIGH",
    metric="growth_stability",
    operator="<",
    value=20.0,
    unit="score_0_100",
    display_value="20",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "growth_stability", "operator": "<", "value": 20.0, "unit": "score_0_100"},
    effect_id="EFF_GROWTH_STABILITY_HIGH_RISK",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "engines_part2.py", "file": "engines_part2.py", "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["growth_stability"],
    severity="major",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
    notes="Growth stability below 20 is considered high risk (canonical only; effect not yet in pipeline)",
)

_add_threshold(
    id="THR_GROWTH_STABILITY_MODERATE",
    metric="growth_stability",
    operator="<",
    value=40.0,
    unit="score_0_100",
    display_value="40",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "growth_stability", "operator": "<", "value": 40.0, "unit": "score_0_100"},
    effect_id="EFF_GROWTH_STABILITY_MODERATE_RISK",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "engines_part2.py", "file": "engines_part2.py", "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["growth_stability"],
    severity="moderate",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
    notes="Growth stability below 40 is considered moderate risk (canonical only; effect not yet in pipeline)",
)

# ✅ F‑38 FIX: effect_id از EFF_GROWTH_STABILITY_LOW_RISK استفاده می‌کند
_add_threshold(
    id="THR_GROWTH_STABILITY_LOW",
    metric="growth_stability",
    operator="<",
    value=30.0,
    unit="score_0_100",
    display_value="30",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "growth_stability", "operator": "<", "value": 30.0, "unit": "score_0_100"},
    effect_id="EFF_GROWTH_STABILITY_LOW_RISK",
    status={"declared": True, "code_found": True, "branch_reachable": True, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "engines_part2.py", "file": "engines_part2.py", "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["growth_stability"],
    severity="minor",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
    notes="Growth stability below 30 is considered low risk (canonical only; effect not yet in pipeline)",
)


# =============================================================================
# MomentumAnalyzer Thresholds
# =============================================================================
_add_threshold(
    id="THR_MOMENTUM_REAL_NEGATIVE",
    metric="real_return_pct",
    operator="<",
    value=0.0,
    unit="ratio",
    display_value="0%",
    owner="MomentumAnalyzer",
    layer="analyzer",
    semantic_role="detection",
    condition={"type": "simple", "metric": "real_return_pct", "operator": "<", "value": 0.0, "unit": "ratio"},
    effect_id="EFF_MOMENTUM_REAL_NEGATIVE",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "momentum.real_negative", "file": None, "symbol": None, "line": None},
    duplicate_group="price_divergence",
    input_dependency=["momentum_1m", "momentum_3m", "momentum_6m", "momentum_12m"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
    notes="Real momentum return < 0% is diagnostic warning",
)


# =============================================================================
# Real Growth Engine - Dispersion Low
# =============================================================================
_add_threshold(
    id="THR_REAL_GROWTH_DISPERSION_LOW",
    metric="real_growth_dispersion_ratio",
    operator="<",
    value=0.15,
    unit="ratio",
    display_value="0.15",
    owner="RealGrowthEngine",
    layer="analyzer",
    semantic_role="diagnostic",
    condition={"type": "simple", "metric": "real_growth_dispersion_ratio", "operator": "<", "value": 0.15, "unit": "ratio"},
    effect_id="EFF_REAL_GROWTH_DISPERSION_LOW",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "growth.real_growth_consistency_threshold", "file": None, "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["real_growth_dispersion_ratio"],
    is_diagnostic_only=True,
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="Real growth consistency below threshold (diagnostic only)",
)


# =============================================================================
# RiskEngine ROE Thresholds
# =============================================================================
_add_threshold(
    id="THR_RISK_ROE_NOMINAL_CRITICAL",
    metric="roe",
    operator="<",
    value=0.0,
    unit="ratio",
    display_value="0%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "roe", "operator": "<", "value": 0.0, "unit": "ratio"},
    effect_id="EFF_RISK_ROE_NOMINAL_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.roe_nominal_critical", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe"],
    severity="critical",
    effect_type="risk_points",
    effect_magnitude=30,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE < 0% is critical risk",
)

_add_threshold(
    id="THR_RISK_ROE_NOMINAL_HIGH",
    metric="roe",
    operator="<",
    value=0.05,
    unit="ratio",
    display_value="5%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "roe", "operator": "<", "value": 0.05, "unit": "ratio"},
    effect_id="EFF_RISK_ROE_NOMINAL_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.roe_nominal_high", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe"],
    severity="high",
    effect_type="risk_points",
    effect_magnitude=20,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE < 5% is high risk",
)

_add_threshold(
    id="THR_RISK_ROE_NOMINAL_MODERATE",
    metric="roe",
    operator="<",
    value=0.10,
    unit="ratio",
    display_value="10%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "roe", "operator": "<", "value": 0.10, "unit": "ratio"},
    effect_id="EFF_RISK_ROE_NOMINAL_MODERATE",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.roe_nominal_moderate", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe"],
    severity="moderate",
    effect_type="risk_points",
    effect_magnitude=10,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE < 10% is moderate risk",
)


# =============================================================================
# RiskEngine Real-ROE Thresholds (PHASE 1-A)
# =============================================================================
_add_threshold(
    id="THR_RISK_ROE_REAL_GOOD",
    metric="roe_real",
    operator=">=",
    value=0.05,
    unit="ratio",
    display_value="5%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "roe_real",
               "operator": ">=", "value": 0.05, "unit": "ratio"},
    effect_id="EFF_RISK_ROE_NOMINAL_MODERATE",
    status={"declared": True, "code_found": True,
            "branch_reachable": True, "runtime_observed": False,
            "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.roe_real_good",
            "file": "engines_part2.py", "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe_real"],
    severity="info",
    effect_type="risk_points",
    effect_magnitude=None,
    notes="PHASE 1-A: real ROE good threshold (>=5% real = no risk contribution)",
)

_add_threshold(
    id="THR_RISK_ROE_REAL_BAD",
    metric="roe_real",
    operator="<=",
    value=-0.20,
    unit="ratio",
    display_value="-20%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "roe_real",
               "operator": "<=", "value": -0.20, "unit": "ratio"},
    effect_id="EFF_RISK_ROE_NOMINAL_CRITICAL",
    status={"declared": True, "code_found": True,
            "branch_reachable": True, "runtime_observed": False,
            "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.roe_real_bad",
            "file": "engines_part2.py", "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe_real"],
    severity="critical",
    effect_type="risk_points",
    effect_magnitude=None,
    notes="PHASE 1-A: real ROE bad threshold (<=-20% real = full risk contribution)",
)

# =============================================================================
# RiskEngine CFO Thresholds
# =============================================================================
_add_threshold(
    id="THR_RISK_CFO_SEVERE_NEG",
    metric="operating_cash_to_revenue",
    operator="<",
    value=-0.10,
    unit="ratio",
    display_value="-10%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "operating_cash_to_revenue", "operator": "<", "value": -0.10, "unit": "ratio"},
    effect_id="EFF_RISK_CFO_SEVERE_NEG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.cfo_severe_neg", "file": None, "symbol": None, "line": None},
    duplicate_group="operating_cashflow",
    input_dependency=["operating_cash_to_revenue"],
    severity="critical",
    effect_type="risk_points",
    effect_magnitude=20,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="CFO/Revenue < -10% is severe negative",
)

_add_threshold(
    id="THR_RISK_CFO_NEG",
    metric="operating_cash_to_revenue",
    operator="<",
    value=0.0,
    unit="ratio",
    display_value="0%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "operating_cash_to_revenue", "operator": "<", "value": 0.0, "unit": "ratio"},
    effect_id="EFF_RISK_CFO_NEG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.cfo_neg", "file": None, "symbol": None, "line": None},
    duplicate_group="operating_cashflow",
    input_dependency=["operating_cash_to_revenue"],
    severity="high",
    effect_type="risk_points",
    effect_magnitude=12,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="CFO/Revenue < 0% is negative",
)

_add_threshold(
    id="THR_RISK_CFO_WEAK",
    metric="operating_cash_to_revenue",
    operator="<",
    value=0.05,
    unit="ratio",
    display_value="5%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "operating_cash_to_revenue", "operator": "<", "value": 0.05, "unit": "ratio"},
    effect_id="EFF_RISK_CFO_WEAK",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.cfo_weak", "file": None, "symbol": None, "line": None},
    duplicate_group="operating_cashflow",
    input_dependency=["operating_cash_to_revenue"],
    severity="moderate",
    effect_type="risk_points",
    effect_magnitude=6,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="CFO/Revenue < 5% is weak",
)


# =============================================================================
# RiskEngine DPS/EPS Thresholds
# =============================================================================
_add_threshold(
    id="THR_RISK_DPS_EPS_HIGH",
    metric="dps_eps",
    operator=">",
    value=1.2,
    unit="ratio",
    display_value="120%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "dps_eps", "operator": ">", "value": 1.2, "unit": "ratio"},
    effect_id="EFF_RISK_DPS_EPS_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.dps_eps_high", "file": None, "symbol": None, "line": None},
    duplicate_group="dividend_sustainability",
    input_dependency=["dps", "eps"],
    severity="high",
    effect_type="risk_points",
    effect_magnitude=8,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="DPS/EPS > 1.2 is high risk",
)

_add_threshold(
    id="THR_RISK_DPS_EPS_CRITICAL",
    metric="dps_eps",
    operator=">",
    value=1.5,
    unit="ratio",
    display_value="150%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "dps_eps", "operator": ">", "value": 1.5, "unit": "ratio"},
    effect_id="EFF_RISK_DPS_EPS_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.dps_eps_critical", "file": None, "symbol": None, "line": None},
    duplicate_group="dividend_sustainability",
    input_dependency=["dps", "eps"],
    severity="critical",
    effect_type="risk_points",
    effect_magnitude=15,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="DPS/EPS > 1.5 is critical risk",
)


# =============================================================================
# RiskEngine EV/EBIT Thresholds
# =============================================================================
_add_threshold(
    id="THR_RISK_EV_EBIT_HIGH",
    metric="ev_ebit",
    operator=">",
    value=15.0,
    unit="ratio",
    display_value="15",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "ev_ebit", "operator": ">", "value": 15.0, "unit": "ratio"},
    effect_id="EFF_RISK_EV_EBIT_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.ev_ebit_high", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["ev_ebit"],
    severity="high",
    effect_type="risk_points",
    effect_magnitude=8,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="EV/EBIT > 15 indicates high valuation risk",
)


# =============================================================================
# ConstraintEngine Thresholds
# =============================================================================
_add_threshold(
    id="THR_CONSTRAINT_PROFITABILITY_CRITICAL_ROE",
    metric="roe",
    operator="<",
    value=-0.25,
    unit="ratio",
    display_value="-25%",
    owner="ConstraintEngine",
    layer="constraint",
    semantic_role="gate_only",
    condition={"type": "simple", "metric": "roe", "operator": "<", "value": -0.25, "unit": "ratio"},
    effect_id="EFF_CONSTRAINT_PROFITABILITY_CRITICAL_ROE",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "constraints.profitability_critical_roe", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe"],
    severity="critical",
    effect_type="star_cap",
    effect_magnitude={"max_stars": 2},
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE < -25% triggers critical constraint (star cap only)",
)

_add_threshold(
    id="THR_CONSTRAINT_CASHFLOW_CRITICAL",
    metric="operating_cash_to_revenue",
    operator="<",
    value=-0.20,
    unit="ratio",
    display_value="-20%",
    owner="ConstraintEngine",
    layer="constraint",
    semantic_role="gate_only",
    condition={"type": "simple", "metric": "operating_cash_to_revenue", "operator": "<", "value": -0.20, "unit": "ratio"},
    effect_id="EFF_CONSTRAINT_CASHFLOW_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "constraints.cashflow_critical_threshold", "file": None, "symbol": None, "line": None},
    duplicate_group="operating_cashflow",
    input_dependency=["operating_cash_to_revenue"],
    severity="critical",
    effect_type="star_cap",
    effect_magnitude={"max_stars": 2},
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="CFO/Revenue < -20% triggers critical constraint (star cap only)",
)


# =============================================================================
# BubbleRiskEngine Thresholds
# =============================================================================
_add_threshold(
    id="THR_BUBBLE_RISK_HIGH",
    metric="bubble_score",
    operator=">=",
    value=55.0,
    unit="score",
    display_value="55",
    owner="BubbleRiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "bubble_score", "operator": ">=", "value": 55.0, "unit": "score"},
    effect_id="EFF_BUBBLE_RISK_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "bubble_risk.level_thresholds.high", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["pe", "pb", "ps_ratio", "ev_ebit", "momentum_12m"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
    notes="Bubble score >= 55 indicates high bubble risk (diagnostic)",
)


# =============================================================================
# PrePricedGrowthEngine Thresholds
# =============================================================================
_add_threshold(
    id="THR_PRE_PRICED_GROWTH_HIGH",
    metric="pre_priced_score",
    operator=">=",
    value=55.0,
    unit="score",
    display_value="55",
    owner="PrePricedGrowthEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "pre_priced_score", "operator": ">=", "value": 55.0, "unit": "score"},
    effect_id="EFF_PRE_PRICED_GROWTH_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "pre_priced_growth.level_thresholds.high", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["pe", "pe_industry", "revenue_growth_3m", "revenue_growth_9m"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
    notes="Pre-priced growth score >= 55 indicates high risk (diagnostic)",
)


# =============================================================================
# Payout
# =============================================================================
_add_threshold(
    id="THR_PAYOUT_CAUSAL_DIVIDEND_WITHOUT_CASH",
    metric="payout_ratio",
    operator=">",
    value=0.80,
    unit="ratio",
    display_value="80%",
    owner="CausalAnalyzer",
    layer="diagnostic",
    semantic_role="causal_pattern",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "primary", "metric": "payout_ratio", "operator": ">", "value": 0.80, "unit": "ratio"},
            {"id": "secondary", "metric": "operating_cash_to_revenue", "operator": "<", "value": 0.0, "unit": "ratio"},
        ],
    },
    effect_id="EFF_CAUSAL_DIVIDEND_WITHOUT_CASH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "causal_patterns.dividend_without_cash", "file": None, "symbol": None, "line": None},
    duplicate_group="dividend_sustainability",
    is_diagnostic_only=True,
    input_dependency=["payout_ratio", "operating_cash_to_revenue"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_multi_factor=True,
    dependent_thresholds=["THR_PAYOUT_RISK_HIGH", "THR_RISK_CFO_NEG"],
)

_add_threshold(
    id="THR_PAYOUT_RISK_HIGH",
    metric="payout_ratio",
    operator=">",
    value=0.90,
    unit="ratio",
    display_value="90%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "payout_ratio", "operator": ">", "value": 0.90, "unit": "ratio"},
    effect_id="EFF_RISK_PAYOUT_HIGH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.payout_high", "file": None, "symbol": None, "line": None},
    duplicate_group="dividend_sustainability",
    input_dependency=["payout_ratio"],
    severity="high",
    effect_type="risk_points",
    effect_magnitude=8,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
)

_add_threshold(
    id="THR_PAYOUT_RISK_CRITICAL",
    metric="payout_ratio",
    operator=">",
    value=1.00,
    unit="ratio",
    display_value="100%",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_critical",
    condition={"type": "simple", "metric": "payout_ratio", "operator": ">", "value": 1.00, "unit": "ratio"},
    effect_id="EFF_RISK_PAYOUT_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.payout_critical", "file": None, "symbol": None, "line": None},
    duplicate_group="dividend_sustainability",
    input_dependency=["payout_ratio"],
    severity="critical",
    effect_type="risk_points",
    effect_magnitude=15,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
)

_add_threshold(
    id="THR_PAYOUT_SMART_RULE_CRITICAL",
    metric="payout_ratio",
    operator=">",
    value=1.00,
    unit="ratio",
    display_value="100%",
    owner="RecommendationEngine",
    layer="recommendation",
    semantic_role="recommendation_cap",
    condition={"type": "simple", "metric": "payout_ratio", "operator": ">", "value": 1.00, "unit": "ratio"},
    effect_id="EFF_SMART_RULE_PAYOUT_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "recommendation.smart_rules.payout_critical", "file": None, "symbol": None, "line": None},
    duplicate_group="dividend_sustainability",
    input_dependency=["payout_ratio"],
    severity="critical",
    effect_type="star_cap",
    effect_magnitude=3,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
)


# =============================================================================
# P10: Unrealistic Payout Alert
# =============================================================================
_add_threshold(
    id="THR_PAYOUT_UNREALISTIC",
    metric="payout_ratio",
    operator=">",
    value=2.0,
    unit="ratio",
    display_value="200%",
    owner="FlagEngine",
    layer="flag",
    semantic_role="detection",
    condition={"type": "simple", "metric": "payout_ratio", "operator": ">", "value": 2.0, "unit": "ratio"},
    effect_id="EFF_FLAG_PAYOUT_UNREALISTIC",
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "flags.thresholds.payout_unrealistic",
            "file": "engines_part1.py", "symbol": None, "line": None},
    duplicate_group="dividend_sustainability",
    is_diagnostic_only=True,
    input_dependency=["payout_ratio"],
    severity="major",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Payout ratio > 200% indicates suspicious data or one-off earnings; diagnostic-only.",
)

_add_threshold(
    id="THR_PAYOUT_UNREALISTIC_CRITICAL",
    metric="payout_ratio",
    operator=">",
    value=5.0,
    unit="ratio",
    display_value="500%",
    owner="FlagEngine",
    layer="flag",
    semantic_role="detection",
    condition={"type": "simple", "metric": "payout_ratio", "operator": ">", "value": 5.0, "unit": "ratio"},
    effect_id="EFF_FLAG_PAYOUT_UNREALISTIC_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "flags.thresholds.payout_unrealistic_critical",
            "file": "engines_part1.py", "symbol": None, "line": None},
    duplicate_group="dividend_sustainability",
    is_diagnostic_only=True,
    input_dependency=["payout_ratio"],
    severity="critical",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Payout ratio > 500% is almost certainly a data error; diagnostic-only.",
)


# =============================================================================
# FlagEngine Thresholds
# =============================================================================
_add_threshold(
    id="THR_FLAG_ROE_REAL_SEVERE",
    metric="roe_real",
    operator="<",
    value=-0.20,
    unit="ratio",
    display_value="-20%",
    owner="FlagEngine",
    layer="flag",
    semantic_role="detection",
    condition={"type": "simple", "metric": "roe_real", "operator": "<", "value": -0.20, "unit": "ratio"},
    effect_id="EFF_FLAG_ROE_REAL_SEVERE",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "flags.thresholds.roe_real_severe", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe_real"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
    notes="Diagnostic flag for real ROE severe negative",
)

_add_threshold(
    id="THR_FLAG_ROE_REAL_MODERATE",
    metric="roe_real",
    operator="<",
    value=-0.10,
    unit="ratio",
    display_value="-10%",
    owner="FlagEngine",
    layer="flag",
    semantic_role="detection",
    condition={"type": "simple", "metric": "roe_real", "operator": "<", "value": -0.10, "unit": "ratio"},
    effect_id="EFF_FLAG_ROE_REAL_MODERATE",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "flags.thresholds.roe_real_moderate", "file": None, "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe_real"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
    notes="Diagnostic flag for real ROE moderate negative",
)

_add_threshold(
    id="THR_FLAG_PFCF_CRITICAL",
    metric="p_fcf_company",
    operator=">",
    value=100.0,
    unit="ratio",
    display_value="100",
    owner="FlagEngine",
    layer="flag",
    semantic_role="detection",
    condition={"type": "simple", "metric": "p_fcf_company", "operator": ">", "value": 100.0, "unit": "ratio"},
    effect_id="EFF_FLAG_PFCF_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "flags.thresholds.p_fcf_critical", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["p_fcf_company"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
    notes="Diagnostic flag for P/FCF critical",
)

_add_threshold(
    id="THR_FLAG_EV_EBIT_CRITICAL",
    metric="ev_ebit",
    operator=">",
    value=100.0,
    unit="ratio",
    display_value="100",
    owner="FlagEngine",
    layer="flag",
    semantic_role="detection",
    condition={"type": "simple", "metric": "ev_ebit", "operator": ">", "value": 100.0, "unit": "ratio"},
    effect_id="EFF_FLAG_EV_EBIT_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "flags.thresholds.ev_ebit_critical", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_risk",
    input_dependency=["ev_ebit"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_diagnostic_only=True,
)


# =============================================================================
# Classification
# =============================================================================
for _id, _value, _label in [
    ("THR_CLASSIFICATION_NEAR_BUY", 66.0, "Near Buy"),
    ("THR_CLASSIFICATION_WATCHLIST", 50.0, "Watchlist"),
    ("THR_CLASSIFICATION_HOLD", 42.0, "Hold"),
    ("THR_CLASSIFICATION_NEUTRAL", 30.0, "Neutral"),
]:
    _add_threshold(
        id=_id,
        metric="final_score",
        operator=">=",
        value=_value,
        unit="score",
        display_value=str(_value),
        owner="ClassificationEngine",
        layer="classification",
        semantic_role="classification_boundary",
        condition={"type": "simple", "metric": "final_score", "operator": ">=", "value": _value, "unit": "score"},
        effect_id=f"EFF_CLASSIFICATION_{_label.upper().replace(' ', '_')}",
        status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
        source={"config_path": f"classification.thresholds.{_id.split('_')[-1].lower()}", "file": None, "symbol": None, "line": None},
        duplicate_group="classification",
        input_dependency=["final_score"],
        severity="info",
        effect_type="classification_boundary",
        effect_magnitude=None,
        industry_awareness=False,
        regime_awareness=False,
        calibration_status="uncalibrated",
    )


# =============================================================================
# Stars
# =============================================================================
for _id, _value, _stars in [
    ("THR_STARS_FIVE", 70.0, 5),
    ("THR_STARS_FOUR", 50.0, 4),
    ("THR_STARS_THREE", 45.0, 3),
    ("THR_STARS_TWO", 40.0, 2),
    ("THR_STARS_ONE", 30.0, 1),
]:
    _add_threshold(
        id=_id,
        metric="score",
        operator=">=",
        value=_value,
        unit="score",
        display_value=str(_value),
        owner="RecommendationEngine",
        layer="recommendation",
        semantic_role="star_boundary",
        condition={"type": "simple", "metric": "score", "operator": ">=", "value": _value, "unit": "score"},
        effect_id=f"EFF_STARS_{_stars}",
        status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
        source={"config_path": f"classification.star_boundaries.{['one','two','three','four','five'][_stars-1]}", "file": None, "symbol": None, "line": None},
        duplicate_group="stars",
        input_dependency=["score"],
        severity="info",
        effect_type="star_boundary",
        effect_magnitude=_stars,
        industry_awareness=False,
        regime_awareness=False,
        calibration_status="uncalibrated",
    )


# =============================================================================
# Gate
# =============================================================================
_add_threshold(
    id="THR_GATE_FULL",
    metric="conviction",
    operator=">=",
    value=0.65,
    unit="ratio",
    display_value="0.65",
    owner="Pipeline",
    layer="decision",
    semantic_role="decision_gate",
    condition={"type": "simple", "metric": "conviction", "operator": ">=", "value": 0.65, "unit": "ratio"},
    effect_id="EFF_GATE_FULL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "pipeline.gate.full_threshold", "file": None, "symbol": None, "line": None},
    duplicate_group="gate",
    input_dependency=["conviction"],
    severity="info",
    effect_type="decision_gate",
    effect_magnitude="FULL",
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="FULL gate: conviction >= 0.65",
)

_add_threshold(
    id="THR_GATE_CONDITIONAL",
    metric="conviction",
    operator=">=",
    value=0.50,
    unit="ratio",
    display_value="0.50",
    owner="Pipeline",
    layer="decision",
    semantic_role="decision_gate",
    condition={"type": "simple", "metric": "conviction", "operator": ">=", "value": 0.50, "unit": "ratio"},
    effect_id="EFF_GATE_CONDITIONAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "pipeline.gate.conditional_threshold", "file": None, "symbol": None, "line": None},
    duplicate_group="gate",
    input_dependency=["conviction"],
    severity="info",
    effect_type="decision_gate",
    effect_magnitude="CONDITIONAL",
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="CONDITIONAL gate: 0.50 <= conviction < 0.65",
)

_add_threshold(
    id="THR_GATE_WEAK_BOUNDARY",
    metric="conviction",
    operator=">=",
    value=0.40,
    unit="ratio",
    display_value="0.40",
    owner="Pipeline",
    layer="decision",
    semantic_role="decision_gate_boundary",
    condition={"type": "simple", "metric": "conviction", "operator": ">=", "value": 0.40, "unit": "ratio"},
    effect_id="EFF_GATE_WEAK_BOUNDARY",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "pipeline.gate.weak_threshold", "file": None, "symbol": None, "line": None},
    duplicate_group="gate",
    input_dependency=["conviction"],
    severity="info",
    effect_type="decision_gate",
    effect_magnitude="WEAK",
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="WEAK / NO_VERDICT boundary: conviction < 0.40 = NO_VERDICT",
)


# =============================================================================
# Confidence / Stability
# =============================================================================
_add_threshold(
    id="THR_STABILITY_FACTOR_MIN",
    metric="stability_factor",
    operator=">=",
    value=0.65,  # APP54: lowered to match linear interpolation floor
    unit="factor",
    display_value="0.65",  # PATCH-CFO-03: aligned with value (was 0.75)
    owner="ConfidenceManager",
    layer="confidence",
    semantic_role="stability_floor",
    condition={"type": "simple", "metric": "stability_factor", "operator": ">=", "value": 0.65, "unit": "factor"},  # PATCH-CFO-03: aligned (was 0.75)
    effect_id="EFF_STABILITY_FACTOR_MIN",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "confidence_manager.stability_factor_min", "file": None, "symbol": None, "line": None},
    duplicate_group="stability_factor",
    input_dependency=["analysis_stability"],
    severity="info",
    effect_type="stability_floor",
    effect_magnitude=0.65,  # PATCH-CFO-03: aligned with value (was 0.75)
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
)

_add_threshold(
    id="THR_DATA_TRUST_GATE_THRESHOLD",
    metric="data_trust",
    operator=">=",
    value=60.0,
    unit="data_trust_score",
    display_value="60",
    owner="Pipeline",
    layer="gate",
    semantic_role="data_trust_gate",
    condition={"type": "simple", "metric": "effective_data_trust", "operator": ">=", "value": 60.0, "unit": "data_trust_score"},
    effect_id="EFF_DATA_TRUST_GATE",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "pipeline.data_trust_gate", "file": None, "symbol": None, "line": None},
    duplicate_group="data_trust",
    input_dependency=["effective_data_trust"],
    severity="major",
    effect_type="data_trust_gate",
    effect_magnitude="gate",
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Data trust gate threshold increased to 60 (was 40) due to permissiveness concern",
)


# =============================================================================
# Risk Level
# =============================================================================
for _id, _value, _level in [
    ("THR_RISK_LEVEL_MEDIUM", 10.0, "Medium"),
    ("THR_RISK_LEVEL_HIGH", 20.0, "High"),
    ("THR_RISK_LEVEL_CRITICAL", 30.0, "Critical"),
]:
    _add_threshold(
        id=_id,
        metric="absolute_risk",
        operator=">=",
        value=_value,
        unit="risk_score",
        display_value=str(_value),
        owner="RiskEngine",
        layer="risk",
        semantic_role="risk_level_boundary",
        condition={"type": "simple", "metric": "absolute_risk", "operator": ">=", "value": _value, "unit": "risk_score"},
        effect_id=f"EFF_RISK_LEVEL_{_level.upper()}",
        status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
        source={"config_path": "risk_engine", "file": None, "symbol": None, "line": None},
        duplicate_group="risk_level",
        input_dependency=["absolute_risk"],
        severity="info",
        effect_type="risk_level_boundary",
        effect_magnitude=_level,
        industry_awareness=False,
        regime_awareness=False,
        calibration_status="uncalibrated",
    )


# =============================================================================
# Risk Data Floor (Diagnostic)
# =============================================================================
_add_threshold(
    id="THR_RISK_DATA_FLOOR",
    metric="data_risk_level",
    operator="in",
    value=["high", "critical"],
    unit="categorical",
    display_value="high/critical",
    owner="RiskEngine",
    layer="risk",
    semantic_role="diagnostic",
    condition={
        "type": "simple",
        "metric": "data_risk_level",
        "operator": "in",
        "value": ["high", "critical"],
        "unit": "categorical",
    },
    effect_id="EFF_RISK_DATA_FLOOR_DIAGNOSTIC",
    status={
        "declared": True,
        "code_found": True,
        "branch_reachable": False,
        "runtime_observed": False,
        "effect_observed": False,
    },
    source={
        "config_path": "risk_engine.floor.data_risk_floor",
        "file": None,
        "symbol": None,
        "line": None,
    },
    duplicate_group="data_risk",
    is_diagnostic_only=True,
    input_dependency=["data_risk_level"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Data risk floor trigger diagnostic only; no numeric effect.",
)


# =============================================================================
# Cash Conversion Bands
# =============================================================================
_add_threshold(
    id="THR_CASH_CONVERSION_STRONG",
    metric="cash_conversion",
    operator=">=",
    value=0.70,
    unit="ratio",
    display_value="70%",
    owner="DerivedMetrics",
    layer="analyzer",
    semantic_role="quality_band",
    condition={"type": "simple", "metric": "cash_conversion", "operator": ">=", "value": 0.70, "unit": "ratio"},
    effect_id="EFF_CASH_CONVERSION_STRONG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "derived_metrics.cash_conversion_bands.strong", "file": None, "symbol": None, "line": None},
    duplicate_group="cash_conversion",
    input_dependency=["cash_conversion"],
    severity="info",
    effect_type="quality_band",
    effect_magnitude="strong",
    industry_awareness=True,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="Strong cash conversion >= 70%",
)

_add_threshold(
    id="THR_CASH_CONVERSION_HEALTHY",
    metric="cash_conversion",
    operator=">=",
    value=0.50,
    unit="ratio",
    display_value="50%",
    owner="DerivedMetrics",
    layer="analyzer",
    semantic_role="quality_band",
    condition={"type": "simple", "metric": "cash_conversion", "operator": ">=", "value": 0.50, "unit": "ratio"},
    effect_id="EFF_CASH_CONVERSION_HEALTHY",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "derived_metrics.cash_conversion_bands.healthy", "file": None, "symbol": None, "line": None},
    duplicate_group="cash_conversion",
    input_dependency=["cash_conversion"],
    severity="info",
    effect_type="quality_band",
    effect_magnitude="healthy",
    industry_awareness=True,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="Healthy cash conversion >= 50%",
)

_add_threshold(
    id="THR_CASH_CONVERSION_WEAK",
    metric="cash_conversion",
    operator="<",
    value=0.35,
    unit="ratio",
    display_value="35%",
    owner="DerivedMetrics",
    layer="analyzer",
    semantic_role="quality_band",
    condition={"type": "simple", "metric": "cash_conversion", "operator": "<", "value": 0.35, "unit": "ratio"},
    effect_id="EFF_CASH_CONVERSION_WEAK",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "derived_metrics.cash_conversion_bands.weak", "file": None, "symbol": None, "line": None},
    duplicate_group="cash_conversion",
    input_dependency=["cash_conversion"],
    severity="minor",
    effect_type="quality_band",
    effect_magnitude="weak",
    industry_awareness=True,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="Weak cash conversion < 35%",
)

_add_threshold(
    id="THR_CASH_CONVERSION_CRITICAL",
    metric="cash_conversion",
    operator="<",
    value=0.25,
    unit="ratio",
    display_value="25%",
    owner="DerivedMetrics",
    layer="analyzer",
    semantic_role="quality_band",
    condition={"type": "simple", "metric": "cash_conversion", "operator": "<", "value": 0.25, "unit": "ratio"},
    effect_id="EFF_CASH_CONVERSION_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "derived_metrics.cash_conversion_bands.critical", "file": None, "symbol": None, "line": None},
    duplicate_group="cash_conversion",
    input_dependency=["cash_conversion"],
    severity="critical",
    effect_type="quality_band",
    effect_magnitude="critical",
    industry_awareness=True,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="Critical cash conversion < 25%",
)


# =============================================================================
# Cash Quality Thresholds
# =============================================================================
_add_threshold(
    id="THR_CASH_QUALITY_WEAK",
    metric="canonical_cash_quality",
    operator="<",
    value=0.6,
    unit="ratio",
    display_value="0.6",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "canonical_cash_quality", "operator": "<", "value": 0.6, "unit": "ratio"},
    effect_id="EFF_RISK_CFO_WEAK",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.cash_quality_thresholds.weak", "file": None, "symbol": None, "line": None},
    duplicate_group="operating_cashflow",
    input_dependency=["canonical_cash_quality"],
    severity="moderate",
    effect_type="risk_points",
    effect_magnitude=6,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="Cash quality < 0.6 is weak",
)

_add_threshold(
    id="THR_CASH_QUALITY_HIGH_RISK",
    metric="canonical_cash_quality",
    operator="<",
    value=0.4,
    unit="ratio",
    display_value="0.4",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_detection",
    condition={"type": "simple", "metric": "canonical_cash_quality", "operator": "<", "value": 0.4, "unit": "ratio"},
    effect_id="EFF_RISK_CFO_NEG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.cash_quality_thresholds.high", "file": None, "symbol": None, "line": None},
    duplicate_group="operating_cashflow",
    input_dependency=["canonical_cash_quality"],
    severity="high",
    effect_type="risk_points",
    effect_magnitude=12,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="Cash quality < 0.4 is high risk",
)

_add_threshold(
    id="THR_CASH_QUALITY_CRITICAL",
    metric="canonical_cash_quality",
    operator="<",
    value=0.2,
    unit="ratio",
    display_value="0.2",
    owner="RiskEngine",
    layer="risk",
    semantic_role="risk_critical",
    condition={"type": "simple", "metric": "canonical_cash_quality", "operator": "<", "value": 0.2, "unit": "ratio"},
    effect_id="EFF_RISK_CFO_SEVERE_NEG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.cash_quality_thresholds.critical", "file": None, "symbol": None, "line": None},
    duplicate_group="operating_cashflow",
    input_dependency=["canonical_cash_quality"],
    severity="critical",
    effect_type="risk_points",
    effect_magnitude=20,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    notes="Cash quality < 0.2 is critical",
)


# =============================================================================
# Interaction and Multi-Factor Thresholds
# =============================================================================
_add_threshold(
    id="THR_HIGH_ROE_HIGH_DEBT",
    metric="roe",
    operator=">",
    value=0.20,
    unit="ratio",
    display_value="20%",
    owner="InteractionEngine",
    layer="interaction",
    semantic_role="interaction_penalty",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "roe_high", "metric": "roe", "operator": ">", "value": 0.20, "unit": "ratio"},
            {"id": "debt_high", "metric": "debt_to_asset", "operator": ">", "value": 0.55, "unit": "ratio"},
        ],
    },
    effect_id="EFF_HIGH_ROE_HIGH_DEBT",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "interaction_engine.high_roe_high_debt", "file": None, "symbol": None, "line": None},
    duplicate_group="capital_structure_debt",
    input_dependency=["roe", "debt_to_asset"],
    severity="major",
    effect_type="penalty",
    effect_magnitude="dynamic (base 20, increases with debt)",
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_multi_factor=True,
    dependent_thresholds=["THR_DEBT_ASSET_FLAG_HIGH", "THR_PROF_ROE_RISK_MODERATE"],
    notes="High ROE with high debt indicates unsustainable profitability; penalty dynamic",
)

_add_threshold(
    id="THR_EPS_POSITIVE_CFO_WEAK",
    metric="eps",
    operator=">",
    value=0.0,
    unit="currency",
    display_value=">0",
    owner="FlagEngine",
    layer="flag",
    semantic_role="numeric_flag",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "eps_positive", "metric": "eps", "operator": ">", "value": 0.0, "unit": "currency"},
            {"id": "cfo_weak", "metric": "operating_cash_to_revenue", "operator": "<", "value": 0.05, "unit": "ratio"},
        ],
    },
    effect_id="EFF_FLAG_EPS_POSITIVE_CFO_WEAK",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "flags.eps_positive_cfo_weak", "file": None, "symbol": None, "line": None},
    duplicate_group="operating_cashflow",
    input_dependency=["eps", "operating_cash_to_revenue"],
    severity="major",
    effect_type="numeric_flag",
    effect_magnitude=20,
    industry_awareness=False,
    regime_awareness=True,
    calibration_status="uncalibrated",
    is_multi_factor=True,
    dependent_thresholds=["THR_RISK_CFO_WEAK"],
    notes="EPS positive but CFO weak indicates poor earnings quality",
)

_add_threshold(
    id="THR_HIGH_MARGIN_LOW_CASH",
    metric="net_margin_ttm",
    operator=">",
    value=0.25,
    unit="ratio",
    display_value="25%",
    owner="FlagEngine",
    layer="flag",
    semantic_role="numeric_flag",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "margin_high", "metric": "net_margin_ttm", "operator": ">", "value": 0.25, "unit": "ratio"},
            {"id": "cash_conversion_low", "metric": "cash_conversion", "operator": "<", "value": 0.35, "unit": "ratio"},
        ],
    },
    effect_id="EFF_FLAG_HIGH_MARGIN_LOW_CASH",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "flags.high_margin_low_cash", "file": None, "symbol": None, "line": None},
    duplicate_group="operating_cashflow",
    input_dependency=["net_margin_ttm", "cash_conversion"],
    severity="minor",
    effect_type="numeric_flag",
    effect_magnitude=10,
    industry_awareness=True,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_multi_factor=True,
    dependent_thresholds=["THR_CASH_CONVERSION_WEAK"],
    notes="High accounting margin but low cash conversion indicates quality issue",
)

# ✅ E-4 (Phase B.1): threshold for high operating margin detection in
# ProfitabilityAnalyzer. Previously hardcoded as literal 0.2 in
# analyzers.py::analyze (data_conditions block). Named so that a single
# registry edit controls the analyzer behavior.
_add_threshold(
    id="THR_HIGH_OP_MARGIN_LOW_CASH",
    metric="ttm_operating_margin",
    operator=">",
    value=0.2,
    unit="ratio",
    display_value="20%",
    owner="ProfitabilityAnalyzer",
    layer="analyzer",
    semantic_role="detection",
    condition={"type": "simple", "metric": "ttm_operating_margin",
               "operator": ">", "value": 0.2, "unit": "ratio"},
    effect_id=None,
    status={"declared": True, "code_found": True,
            "branch_reachable": True, "runtime_observed": False,
            "effect_observed": False},
    source={"config_path": None, "file": "analyzers.py",
            "symbol": None, "line": None},
    duplicate_group="operating_cashflow",
    input_dependency=["ttm_operating_margin"],
    is_diagnostic_only=True,
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    notes=(
        "E-4: threshold for high operating margin detection in "
        "ProfitabilityAnalyzer (data_conditions 'high_margin_low_cash'). "
        "Complements THR_HIGH_MARGIN_LOW_CASH (net_margin, FlagEngine)."
    ),
)

_add_threshold(
    id="THR_GROWTH_QUALITY_CRITICAL",
    metric="growth_quality_score",
    operator="<",
    value=30.0,
    unit="score",
    display_value="30",
    owner="GrowthQualityEngine",
    layer="analyzer",
    semantic_role="quality_critical",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "quality_low", "metric": "growth_quality_score", "operator": "<", "value": 30.0, "unit": "score"},
            {"id": "consistency_low", "metric": "growth_consistency", "operator": "<", "value": 0.15, "unit": "ratio"},
        ],
    },
    effect_id="EFF_GROWTH_QUALITY_CRITICAL",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "growth.quality_critical", "file": None, "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["growth_quality_score", "growth_consistency"],
    severity="critical",
    effect_type="star_cap",
    effect_magnitude=3,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    is_multi_factor=True,
    dependent_thresholds=["THR_GROWTH_CONSISTENCY_LOW", "THR_POLICY_GROWTH_QUALITY_LOW"],
    notes="Growth quality critical requires both low quality and low consistency",
)


# =============================================================================
# Missing Data Penalty (parameter holder)
# =============================================================================
_add_threshold(
    id="THR_MISSING_DATA_PENALTY",
    metric="missing_fields_count",
    operator=">",
    value=0,
    unit="count",
    display_value="any",
    owner="Pipeline",
    layer="pipeline",
    semantic_role="missing_data_penalty",
    condition={"type": "simple", "metric": "missing_fields_count", "operator": ">", "value": 0, "unit": "count"},
    effect_id="EFF_MISSING_DATA_PENALTY",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "pipeline.missing_data_penalty", "file": None, "symbol": None, "line": None},
    duplicate_group="missing_data",
    input_dependency=["missing_fields_count"],
    severity="moderate",
    effect_type="policy_modifier",
    effect_magnitude={"penalty_per_field": 0.01, "max_penalty": 0.05},
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Missing data penalty parameters: 1% per missing field, max 5%.",
)


# =============================================================================
# Trend State Engine Thresholds (all diagnostic-only)
# =============================================================================
_add_threshold(
    id="THR_MOMENTUM_WEAK_PERSISTENT_2M",
    metric="momentum_persistence_2m_weak",
    operator="==",
    value=True,
    unit="boolean",
    display_value="True",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "m1_low", "metric": "momentum_1m", "operator": "<", "value": 40.0, "unit": "score"},
            {"id": "m1_prev_low", "metric": "momentum_1m_prev", "operator": "<", "value": 40.0, "unit": "score"},
        ],
    },
    effect_id="EFF_TREND_MOMENTUM_WEAK_PERSISTENT_2M_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.momentum_weak_persistent_2m", "file": None, "symbol": None, "line": None},
    duplicate_group="momentum_persistence",
    is_diagnostic_only=True,
    input_dependency=["momentum_1m", "momentum_1m_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Momentum weak for 2 consecutive months",
)

_add_threshold(
    id="THR_MOMENTUM_STRONG_PERSISTENT_2M",
    metric="momentum_persistence_2m_strong",
    operator="==",
    value=True,
    unit="boolean",
    display_value="True",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "m1_high", "metric": "momentum_1m", "operator": ">=", "value": 65.0, "unit": "score"},
            {"id": "m1_prev_high", "metric": "momentum_1m_prev", "operator": ">=", "value": 65.0, "unit": "score"},
        ],
    },
    effect_id="EFF_TREND_MOMENTUM_STRONG_PERSISTENT_2M_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.momentum_strong_persistent_2m", "file": None, "symbol": None, "line": None},
    duplicate_group="momentum_persistence",
    is_diagnostic_only=True,
    input_dependency=["momentum_1m", "momentum_1m_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Momentum strong for 2 consecutive months",
)

_add_threshold(
    id="THR_MOMENTUM_REGIME_BREAK",
    metric="momentum_regime_break",
    operator="==",
    value=True,
    unit="boolean",
    display_value="True",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "m1_prev_high", "metric": "momentum_1m_prev", "operator": ">=", "value": 65.0, "unit": "score"},
            {"id": "m1_low", "metric": "momentum_1m", "operator": "<", "value": 40.0, "unit": "score"},
        ],
    },
    effect_id="EFF_TREND_MOMENTUM_REGIME_BREAK_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.momentum_regime_break", "file": None, "symbol": None, "line": None},
    duplicate_group="momentum_trend",
    is_diagnostic_only=True,
    input_dependency=["momentum_1m", "momentum_1m_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Momentum regime break: strong to weak",
)

_add_threshold(
    id="THR_MOMENTUM_TREND_IMPROVING",
    metric="momentum_trend",
    operator="==",
    value="improving",
    unit="categorical",
    display_value="improving",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={"type": "simple", "metric": "momentum_trend", "operator": "==", "value": "improving", "unit": "categorical"},
    effect_id="EFF_TREND_MOMENTUM_IMPROVING_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.momentum_trend_improving", "file": None, "symbol": None, "line": None},
    duplicate_group="momentum_trend",
    is_diagnostic_only=True,
    input_dependency=["momentum_1m", "momentum_1m_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Momentum trend improving (delta > +10)",
)

_add_threshold(
    id="THR_MOMENTUM_TREND_DETERIORATING",
    metric="momentum_trend",
    operator="==",
    value="deteriorating",
    unit="categorical",
    display_value="deteriorating",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={"type": "simple", "metric": "momentum_trend", "operator": "==", "value": "deteriorating", "unit": "categorical"},
    effect_id="EFF_TREND_MOMENTUM_DETERIORATING_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.momentum_trend_deteriorating", "file": None, "symbol": None, "line": None},
    duplicate_group="momentum_trend",
    is_diagnostic_only=True,
    input_dependency=["momentum_1m", "momentum_1m_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Momentum trend deteriorating (delta < -10)",
)

_add_threshold(
    id="THR_REVENUE_VOLUME_CONFIRMED",
    metric="revenue_volume_confirmed",
    operator="==",
    value=True,
    unit="boolean",
    display_value="True",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "rev_growth_3m_pos", "metric": "revenue_growth_3m", "operator": ">", "value": 0.0, "unit": "ratio"},
            {"id": "vol_growth_pos", "metric": "sales_vol_growth_avg", "operator": ">", "value": 0.0, "unit": "ratio"},
        ],
    },
    effect_id="EFF_TREND_REVENUE_VOLUME_CONFIRMED_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.revenue_volume_confirmed", "file": None, "symbol": None, "line": None},
    duplicate_group="revenue_trend",
    is_diagnostic_only=True,
    input_dependency=["revenue_growth_3m", "sales_vol_growth"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Revenue growth confirmed by volume growth",
)

_add_threshold(
    id="THR_REVENUE_MARGIN_DIVERGENCE",
    metric="revenue_margin_divergence",
    operator="==",
    value=True,
    unit="boolean",
    display_value="True",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "rev_growth_3m_pos", "metric": "revenue_growth_3m", "operator": ">", "value": 0.0, "unit": "ratio"},
            {"id": "margin_declining", "metric": "margin_trend", "operator": "<", "value": 0.0, "unit": "ratio"},
        ],
    },
    effect_id="EFF_TREND_REVENUE_MARGIN_DIVERGENCE_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.revenue_margin_divergence", "file": None, "symbol": None, "line": None},
    duplicate_group="revenue_trend",
    is_diagnostic_only=True,
    input_dependency=["revenue_growth_3m", "margin_trend"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Revenue growth with declining margin",
)

_add_threshold(
    id="THR_REAL_REVENUE_GROWTH_POSITIVE",
    metric="real_revenue_growth",
    operator=">",
    value=0.0,
    unit="ratio",
    display_value="0%",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={"type": "simple", "metric": "real_revenue_growth", "operator": ">", "value": 0.0, "unit": "ratio"},
    effect_id="EFF_TREND_REAL_REVENUE_GROWTH_POSITIVE_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.real_revenue_growth_positive", "file": None, "symbol": None, "line": None},
    duplicate_group="revenue_trend",
    is_diagnostic_only=True,
    input_dependency=["real_revenue_growth"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Real revenue growth positive",
)

_add_threshold(
    id="THR_NOMINAL_GROWTH_REAL_DECLINE",
    metric="nominal_growth_real_decline",
    operator="==",
    value=True,
    unit="boolean",
    display_value="True",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "nominal_growth_pos", "metric": "revenue_growth_9m", "operator": ">", "value": 0.0, "unit": "ratio"},
            {"id": "real_growth_neg", "metric": "real_revenue_growth", "operator": "<", "value": 0.0, "unit": "ratio"},
        ],
    },
    effect_id="EFF_TREND_NOMINAL_GROWTH_REAL_DECLINE_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.nominal_growth_real_decline", "file": None, "symbol": None, "line": None},
    duplicate_group="revenue_trend",
    is_diagnostic_only=True,
    input_dependency=["revenue_growth_9m", "real_revenue_growth"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Nominal growth positive but real growth negative",
)

_add_threshold(
    id="THR_CASHFLOW_TREND_IMPROVING",
    metric="cashflow_trend",
    operator="==",
    value="improving",
    unit="categorical",
    display_value="improving",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={"type": "simple", "metric": "cashflow_trend", "operator": "==", "value": "improving", "unit": "categorical"},
    effect_id="EFF_TREND_CASHFLOW_IMPROVING_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.cashflow_trend_improving", "file": None, "symbol": None, "line": None},
    duplicate_group="cashflow_trend",
    is_diagnostic_only=True,
    input_dependency=["operating_cash_to_revenue", "operating_cash_to_revenue_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Cashflow trend improving",
)

_add_threshold(
    id="THR_CASHFLOW_TREND_DETERIORATING",
    metric="cashflow_trend",
    operator="==",
    value="deteriorating",
    unit="categorical",
    display_value="deteriorating",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={"type": "simple", "metric": "cashflow_trend", "operator": "==", "value": "deteriorating", "unit": "categorical"},
    effect_id="EFF_TREND_CASHFLOW_DETERIORATING_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.cashflow_trend_deteriorating", "file": None, "symbol": None, "line": None},
    duplicate_group="cashflow_trend",
    is_diagnostic_only=True,
    input_dependency=["operating_cash_to_revenue", "operating_cash_to_revenue_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Cashflow trend deteriorating",
)

_add_threshold(
    id="THR_DEBT_TREND_IMPROVING",
    metric="debt_trend",
    operator="==",
    value="improving",
    unit="categorical",
    display_value="improving",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={"type": "simple", "metric": "debt_trend", "operator": "==", "value": "improving", "unit": "categorical"},
    effect_id="EFF_TREND_DEBT_IMPROVING_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.debt_trend_improving", "file": None, "symbol": None, "line": None},
    duplicate_group="debt_trend",
    is_diagnostic_only=True,
    input_dependency=["debt_to_asset", "debt_to_asset_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Debt trend improving",
)

_add_threshold(
    id="THR_DEBT_TREND_DETERIORATING",
    metric="debt_trend",
    operator="==",
    value="deteriorating",
    unit="categorical",
    display_value="deteriorating",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={"type": "simple", "metric": "debt_trend", "operator": "==", "value": "deteriorating", "unit": "categorical"},
    effect_id="EFF_TREND_DEBT_DETERIORATING_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.debt_trend_deteriorating", "file": None, "symbol": None, "line": None},
    duplicate_group="debt_trend",
    is_diagnostic_only=True,
    input_dependency=["debt_to_asset", "debt_to_asset_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Debt trend deteriorating",
)

_add_threshold(
    id="THR_MARGIN_STABILITY_LOW",
    metric="margin_stability",
    operator="<",
    value=0.5,
    unit="score",
    display_value="0.5",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={"type": "simple", "metric": "margin_stability", "operator": "<", "value": 0.5, "unit": "score"},
    effect_id="EFF_TREND_MARGIN_STABILITY_LOW_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.margin_stability_low", "file": None, "symbol": None, "line": None},
    duplicate_group="margin_stability",
    is_diagnostic_only=True,
    input_dependency=["margin_stability"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Margin stability low",
)

_add_threshold(
    id="THR_VALUATION_COMPRESSION",
    metric="valuation_compression",
    operator="==",
    value=True,
    unit="boolean",
    display_value="True",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "pe_decreasing", "metric": "pe", "operator": "<", "value": "pe_prev", "unit": "ratio"},
            {"id": "roe_stable_or_improving", "metric": "roe", "operator": ">=", "value": "roe_prev", "unit": "ratio"},
        ],
    },
    effect_id="EFF_TREND_VALUATION_COMPRESSION_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.valuation_compression", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_trend",
    is_diagnostic_only=True,
    input_dependency=["pe", "pe_prev", "roe", "roe_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Valuation compression: PE down with stable/improving ROE",
)

_add_threshold(
    id="THR_VALUATION_EXPANSION",
    metric="valuation_expansion",
    operator="==",
    value=True,
    unit="boolean",
    display_value="True",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "pe_increasing", "metric": "pe", "operator": ">", "value": "pe_prev", "unit": "ratio"},
            {"id": "roe_stable_or_declining", "metric": "roe", "operator": "<=", "value": "roe_prev", "unit": "ratio"},
        ],
    },
    effect_id="EFF_TREND_VALUATION_EXPANSION_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.valuation_expansion", "file": None, "symbol": None, "line": None},
    duplicate_group="valuation_trend",
    is_diagnostic_only=True,
    input_dependency=["pe", "pe_prev", "roe", "roe_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Valuation expansion: PE up with stable/declining ROE",
)

_add_threshold(
    id="THR_ROE_IMPROVING",
    metric="roe_trend",
    operator="==",
    value="improving",
    unit="categorical",
    display_value="improving",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={"type": "simple", "metric": "roe_trend", "operator": "==", "value": "improving", "unit": "categorical"},
    effect_id="EFF_TREND_ROE_IMPROVING_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.roe_improving", "file": None, "symbol": None, "line": None},
    duplicate_group="roe_trend",
    is_diagnostic_only=True,
    input_dependency=["roe", "roe_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE trend improving",
)

_add_threshold(
    id="THR_ROE_DETERIORATING",
    metric="roe_trend",
    operator="==",
    value="deteriorating",
    unit="categorical",
    display_value="deteriorating",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={"type": "simple", "metric": "roe_trend", "operator": "==", "value": "deteriorating", "unit": "categorical"},
    effect_id="EFF_TREND_ROE_DETERIORATING_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.roe_deteriorating", "file": None, "symbol": None, "line": None},
    duplicate_group="roe_trend",
    is_diagnostic_only=True,
    input_dependency=["roe", "roe_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="ROE trend deteriorating",
)

_add_threshold(
    id="THR_DIVIDEND_GROWTH_STABILITY",
    metric="dividend_growth_stability",
    operator="==",
    value=True,
    unit="boolean",
    display_value="True",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={
        "type": "compound",
        "operator": "AND",
        "clauses": [
            {"id": "dps_increasing", "metric": "dps", "operator": ">", "value": "dps_prev", "unit": "ratio"},
            {"id": "payout_healthy", "metric": "payout_ratio", "operator": "<=", "value": 0.80, "unit": "ratio"},
        ],
    },
    effect_id="EFF_TREND_DIVIDEND_GROWTH_STABILITY_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.dividend_growth_stability", "file": None, "symbol": None, "line": None},
    duplicate_group="dividend_trend",
    is_diagnostic_only=True,
    input_dependency=["dps", "dps_prev", "payout_ratio"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Dividend growth with healthy payout ratio",
)

_add_threshold(
    id="THR_DIVIDEND_DECLINE",
    metric="dividend_decline_trend",
    operator="==",
    value=True,
    unit="boolean",
    display_value="True",
    owner="TrendStateEngine",
    layer="trend",
    semantic_role="trend_signal",
    condition={"type": "simple", "metric": "dps", "operator": "<", "value": "dps_prev - 0.01", "unit": "ratio"},
    effect_id="EFF_TREND_DIVIDEND_DECLINE_DIAG",
    status={"declared": True, "code_found": True, "branch_reachable": False, "runtime_observed": False, "effect_observed": False},
    source={"config_path": "trend_state_engine.thresholds.dividend_decline", "file": None, "symbol": None, "line": None},
    duplicate_group="dividend_trend",
    is_diagnostic_only=True,
    input_dependency=["dps", "dps_prev"],
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    industry_awareness=False,
    regime_awareness=False,
    calibration_status="uncalibrated",
    notes="Dividend decline trend",
)


# =============================================================================
# ═════════════════════════════════════════════════════════════════════════════
# ✅ Patch 11: Threshold Registry Completion
# ═════════════════════════════════════════════════════════════════════════════
# این بلوک Thresholdهای گم‌شده‌ای را ثبت می‌کند که قبلاً به‌صورت خاموش از
# ThresholdManager.get_value(..., default=X) بازیابی می‌شدند.
# همه‌ی این‌ها Diagnostic هستند و هیچ اثر عددی روی Score ندارند.
#
# مرجع: ممیزی عمیق (بخش ۸ و ۹)

# --- پارامترهای عددی Risk Engine ---
_add_threshold(
    id="THR_RISK_VOLUME_RELIANCE_LOW",
    metric="volume_reliance",
    operator="<", value=0.10, unit="ratio", display_value="0.10",
    owner="RiskEngine", layer="risk", semantic_role="parameter",
    condition={"type": "simple", "metric": "volume_reliance",
               "operator": "<", "value": 0.10, "unit": "ratio"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.volume_reliance_low",
            "file": "engines_part2.py", "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["volume_reliance"],
    is_diagnostic_only=True, severity="info",
    effect_type="diagnostic_only", effect_magnitude=None,
    notes="Patch 11: RiskEngine volume_reliance_low parameter",
)

_add_threshold(
    id="THR_RISK_GROWTH_STABILITY_GOOD",
    metric="growth_stability",
    operator=">=", value=40.0, unit="score_0_100", display_value="40",
    owner="RiskEngine", layer="risk", semantic_role="parameter",
    condition={"type": "simple", "metric": "growth_stability",
               "operator": ">=", "value": 40.0, "unit": "score_0_100"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.growth_stability_good",
            "file": "engines_part2.py", "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["growth_stability"],
    is_diagnostic_only=True, severity="info",
    effect_type="diagnostic_only", effect_magnitude=None,
    notes="Patch 11: RiskEngine growth_stability_good parameter",
)

_add_threshold(
    id="THR_RISK_GROWTH_STABILITY_BAD",
    metric="growth_stability",
    operator="<=", value=20.0, unit="score_0_100", display_value="20",
    owner="RiskEngine", layer="risk", semantic_role="parameter",
    condition={"type": "simple", "metric": "growth_stability",
               "operator": "<=", "value": 20.0, "unit": "score_0_100"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "risk_engine.thresholds.growth_stability_bad",
            "file": "engines_part2.py", "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["growth_stability"],
    is_diagnostic_only=True, severity="info",
    effect_type="diagnostic_only", effect_magnitude=None,
    notes="Patch 11: RiskEngine growth_stability_bad parameter",
)

# --- پارامترهای عددی GrowthQualityEngine ---
_add_threshold(
    id="THR_GROWTH_VOLUME_RELIANCE_MAJOR",
    metric="volume_reliance",
    operator="<", value=0.10, unit="ratio", display_value="0.10",
    owner="GrowthQualityEngine", layer="analyzer", semantic_role="parameter",
    condition={"type": "simple", "metric": "volume_reliance",
               "operator": "<", "value": 0.10, "unit": "ratio"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "growth.volume_reliance_thresholds.major",
            "file": "growth_quality_engine.py", "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["volume_reliance"],
    is_diagnostic_only=True, severity="info",
    effect_type="diagnostic_only", effect_magnitude=None,
    notes="Patch 11: GrowthQualityEngine volume_reliance_major parameter",
)

_add_threshold(
    id="THR_GROWTH_VOLUME_RELIANCE_CRITICAL",
    metric="volume_reliance",
    operator="<", value=0.02, unit="ratio", display_value="0.02",
    owner="GrowthQualityEngine", layer="analyzer", semantic_role="parameter",
    condition={"type": "simple", "metric": "volume_reliance",
               "operator": "<", "value": 0.02, "unit": "ratio"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "growth.volume_reliance_thresholds.critical",
            "file": "growth_quality_engine.py", "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["volume_reliance"],
    is_diagnostic_only=True, severity="info",
    effect_type="diagnostic_only", effect_magnitude=None,
    notes="Patch 11: GrowthQualityEngine volume_reliance_critical parameter",
)

# --- پارامترهای عددی InteractionEngine ---
_add_threshold(
    id="INTERACTION_GWP_PROFIT_THRESHOLD",
    metric="profitability_score",
    operator=">", value=40.0, unit="score", display_value="40",
    owner="InteractionEngine", layer="interaction", semantic_role="parameter",
    condition={"type": "simple", "metric": "profitability_score",
               "operator": ">", "value": 40.0, "unit": "score"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "interaction_engine.gwp_profit_threshold",
            "file": "interaction_engine.py", "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["profitability_score"],
    is_diagnostic_only=True, severity="info",
    effect_type="diagnostic_only", effect_magnitude=None,
    notes="Patch 11: InteractionEngine GWP profit threshold (continuous penalty parameter)",
)

_add_threshold(
    id="INTERACTION_GWP_GROWTH_THRESHOLD",
    metric="growth_score",
    operator=">", value=50.0, unit="score", display_value="50",
    owner="InteractionEngine", layer="interaction", semantic_role="parameter",
    condition={"type": "simple", "metric": "growth_score",
               "operator": ">", "value": 50.0, "unit": "score"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "interaction_engine.gwp_growth_threshold",
            "file": "interaction_engine.py", "symbol": None, "line": None},
    duplicate_group="growth_quality",
    input_dependency=["growth_score"],
    is_diagnostic_only=True, severity="info",
    effect_type="diagnostic_only", effect_magnitude=None,
    notes="Patch 11: InteractionEngine GWP growth threshold",
)

_add_threshold(
    id="ROE_GAP_EPSILON",
    metric="roe_gap_epsilon",
    operator=">=", value=0.01, unit="ratio", display_value="0.01",
    owner="InteractionEngine", layer="interaction", semantic_role="parameter",
    condition={"type": "simple", "metric": "roe_gap_epsilon",
               "operator": ">=", "value": 0.01, "unit": "ratio"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "interaction_engine.roe_gap_epsilon",
            "file": "interaction_engine.py", "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe"],
    is_diagnostic_only=True, severity="info",
    effect_type="diagnostic_only", effect_magnitude=None,
    notes="Patch 11: InteractionEngine epsilon for ROE gap comparison",
)

_add_threshold(
    id="ROE_GAP_SKIP_THRESHOLD",
    metric="roe_gap_ratio",
    operator="<", value=0.5, unit="ratio", display_value="0.5",
    owner="InteractionEngine", layer="interaction", semantic_role="parameter",
    condition={"type": "simple", "metric": "roe_gap_ratio",
               "operator": "<", "value": 0.5, "unit": "ratio"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "interaction_engine.roe_gap_skip_threshold",
            "file": "interaction_engine.py", "symbol": None, "line": None},
    duplicate_group="earnings_quality",
    input_dependency=["roe", "roe_real"],
    is_diagnostic_only=True, severity="info",
    effect_type="diagnostic_only", effect_magnitude=None,
    notes="Patch 11: InteractionEngine skip threshold for ROE gap check",
)

_add_threshold(
    id="STABILITY_IMPACT_THRESHOLD",
    metric="analysis_stability",
    operator=">=", value=70.0, unit="score_0_100", display_value="70",
    owner="InteractionEngine", layer="interaction", semantic_role="parameter",
    condition={"type": "simple", "metric": "analysis_stability",
               "operator": ">=", "value": 70.0, "unit": "score_0_100"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "interaction_engine.stability_impact_threshold",
            "file": "interaction_engine.py", "symbol": None, "line": None},
    duplicate_group="stability_factor",
    input_dependency=["analysis_stability"],
    is_diagnostic_only=True, severity="info",
    effect_type="diagnostic_only", effect_magnitude=None,
    notes="Patch 11: InteractionEngine stability impact threshold",
)

# --- OUTLIER_* به‌صورت خودکار از field_rules ---
try:
    from field_rules import get_field_rules as _get_fr_p11
    from core_base import ConfigManager as _CM_p11
    _field_rules_p11 = _get_fr_p11(_CM_p11.get_instance())
    _added_count_p11 = 0
    for _fname, _rule in _field_rules_p11.items():
        _thr_val = getattr(_rule, "outlier_threshold", None)
        if _thr_val is None:
            continue
        _tid = f"OUTLIER_{_fname.upper()}"
        if _tid in THRESHOLD_REGISTRY:
            continue
        _add_threshold(
            id=_tid,
            metric=_fname,
            operator=">",
            value=_thr_val,
            unit="ratio",
            display_value=str(_thr_val),
            owner="DataValidator",
            layer="analyzer",
            semantic_role="outlier_detection",
            condition={"type": "simple", "metric": _fname,
                       "operator": ">", "value": _thr_val, "unit": "ratio"},
            effect_id=None,
            status={"declared": True, "code_found": True,
                    "branch_reachable": True, "runtime_observed": False,
                    "effect_observed": False},
            source={"config_path": f"field_rules.{_fname}.outlier_threshold",
                    "file": "field_rules.py", "symbol": None, "line": None},
            duplicate_group="data_quality",
            input_dependency=[_fname],
            is_diagnostic_only=True,
            severity="info",
            effect_type="diagnostic_only",
            effect_magnitude=None,
            notes=f"Patch 11: auto-generated from field_rules.{_fname}.outlier_threshold",
        )
        _added_count_p11 += 1
    import logging as _log_p11
    _log_p11.getLogger(__name__).info(
        f"Patch 11: auto-generated {_added_count_p11} OUTLIER_* thresholds"
    )
except Exception as _e_p11:
    import logging as _log_p11b
    _log_p11b.getLogger(__name__).warning(
        f"Patch 11: failed to auto-generate OUTLIER_*: {_e_p11}"
    )

# ═════════════════════════════════════════════════════════════════════════════
# =============================================================================
# ✅ PATCH-29 (CONTRACT-001 completion): Add missing OUTLIER_* entries
# These are used by DataValidator when the rule has an outlier_threshold.
# Reference: PATCH-07 silenced the lookup; this patch completes the registry.
# =============================================================================
_add_threshold(
    id="OUTLIER_EPS",
    metric="eps",
    operator=">",
    value=1000000,
    unit="currency",
    display_value="1000000",
    owner="DataValidator",
    layer="analyzer",
    semantic_role="outlier_detection",
    condition={"type": "simple", "metric": "eps", "operator": ">",
               "value": 1000000, "unit": "currency"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "field_rules.eps.clip_max",
            "file": "field_rules.py", "symbol": None, "line": None},
    duplicate_group="data_quality",
    input_dependency=["eps"],
    is_diagnostic_only=True,
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    notes="PATCH-29: outlier threshold for EPS (from field_rules.eps.clip_max)",
)

_add_threshold(
    id="OUTLIER_DPS",
    metric="dps",
    operator=">",
    value=1000000,
    unit="currency",
    display_value="1000000",
    owner="DataValidator",
    layer="analyzer",
    semantic_role="outlier_detection",
    condition={"type": "simple", "metric": "dps", "operator": ">",
               "value": 1000000, "unit": "currency"},
    effect_id=None,
    status={"declared": True, "code_found": True, "branch_reachable": True,
            "runtime_observed": False, "effect_observed": False},
    source={"config_path": "field_rules.dps.clip_max",
            "file": "field_rules.py", "symbol": None, "line": None},
    duplicate_group="data_quality",
    input_dependency=["dps"],
    is_diagnostic_only=True,
    severity="info",
    effect_type="diagnostic_only",
    effect_magnitude=None,
    notes="PATCH-29: outlier threshold for DPS (from field_rules.dps.clip_max)",
)

# end Patch 11
# ═════════════════════════════════════════════════════════════════════════════

# =============================================================================
# P2-09: Economic Regime Thresholds
# =============================================================================
# These are declared here for canonical reference. Runtime reads them
# via EconomicRegimeEngine's config layer, but declaring them here
# provides a single source of truth for audit.

for _econ_id, _econ_value, _econ_metric, _econ_op, _econ_display in [
    ("THR_ECON_INFLATION_NORMAL_MAX", 0.20, "annual_inflation", "<=", "0.20"),
    ("THR_ECON_INFLATION_VERY_HIGH_MIN", 0.60, "annual_inflation", ">=", "0.60"),
    ("THR_ECON_FX_STABLE_MAX", 0.10, "fx_change", "<=", "0.10"),
    ("THR_ECON_FX_VOLATILE_MAX", 0.30, "fx_change", "<=", "0.30"),
    ("THR_ECON_MARKET_BEAR_TREND", -0.20, "market_trend_12m", "<=", "-0.20"),
]:
    _add_threshold(
        id=_econ_id,
        metric=_econ_metric,
        operator=_econ_op,
        value=_econ_value,
        unit="ratio",
        display_value=_econ_display,
        owner="EconomicRegimeEngine",
        layer="diagnostic",
        semantic_role="regime_threshold",
        condition={"type": "simple", "metric": _econ_metric,
                   "operator": _econ_op, "value": _econ_value, "unit": "ratio"},
        effect_id=None,
        status={"declared": True, "code_found": True, "branch_reachable": True,
                "runtime_observed": False, "effect_observed": False},
        source={"config_path": "economic_regime", "file": "economic_regime_engine.py",
                "symbol": None, "line": None},
        duplicate_group="economic_regime",
        input_dependency=[_econ_metric],
        is_diagnostic_only=True,
        severity="info",
        effect_type="diagnostic_only",
        effect_magnitude=None,
        notes="P2-09: canonical economic regime threshold",
    )


# ✅ F‑22: Helper APIs for single-source-of-truth
# =============================================================================
def get_threshold(threshold_id: str) -> Optional[Dict[str, Any]]:
    """✅ F‑22: کل dict رکورد Threshold را برمی‌گرداند یا None."""
    return THRESHOLD_REGISTRY.get(threshold_id)


def get_threshold_info(threshold_id: str) -> Optional[Dict[str, Any]]:
    """✅ F‑22: Alias صریح برای get_threshold — برای خوانایی بیشتر در Callers."""
    return THRESHOLD_REGISTRY.get(threshold_id)


def get_threshold_value(threshold_id: str) -> Optional[Any]:
    """
    ✅ F‑22: مقدار عددی/عددی-دسته‌ای Threshold را برمی‌گرداند.
    اگر Threshold وجود نداشته باشد → None.
    اگر value از نوع dict باشد (compound threshold)، همان dict برگردانده می‌شود.
    """
    info = THRESHOLD_REGISTRY.get(threshold_id)
    if info is None:
        return None
    return info.get("value")


def get_thresholds_by_group(group: str) -> List[Dict[str, Any]]:
    return [t for t in THRESHOLD_REGISTRY.values() if t.get("duplicate_group") == group]


def get_declared_thresholds() -> List[Dict[str, Any]]:
    return [t for t in THRESHOLD_REGISTRY.values() if t.get("status", {}).get("declared")]


def get_code_verified_thresholds() -> List[Dict[str, Any]]:
    return [t for t in THRESHOLD_REGISTRY.values() if t.get("status", {}).get("code_found")]


def get_unverified_thresholds() -> List[Dict[str, Any]]:
    return [t for t in THRESHOLD_REGISTRY.values() if not t.get("status", {}).get("code_found")]


def get_operator_evaluator() -> Callable[[Any, str, Any], bool]:
    """
    ✅ F‑22: یک Evaluator عمومی برای مقایسهٔ actual_value با threshold_info.

    Usage:
        evaluator = get_operator_evaluator()
        triggered = evaluator(actual_value, ">", threshold_value)
    """
    def _evaluate(actual: Any, operator: str, threshold: Any) -> bool:
        try:
            if actual is None:
                return False
            if operator == ">":
                return float(actual) > float(threshold)
            elif operator == ">=":
                return float(actual) >= float(threshold)
            elif operator == "<":
                return float(actual) < float(threshold)
            elif operator == "<=":
                return float(actual) <= float(threshold)
            elif operator == "==":
                return actual == threshold
            elif operator == "!=":
                return actual != threshold
            elif operator == "in":
                if isinstance(threshold, (list, tuple, set)):
                    return actual in threshold
                return False
            elif operator == "not_in":
                if isinstance(threshold, (list, tuple, set)):
                    return actual not in threshold
                return False
            else:
                return False
        except (TypeError, ValueError):
            return False
    return _evaluate


def check_effect_exists(threshold_id: str, effect_ledger=None,
                        *, strict: bool = False):
    """
    ✅ F‑11: بررسی می‌کند که اگر Threshold به effect_id اشاره می‌کند،
    آن Effect در EFFECT_LEDGER وجود دارد یا نه.

    Args:
        threshold_id: نام Threshold
        effect_ledger: ماژول effect_ledger (اختیاری). اگر None داده شود،
                       از import داینامیک استفاده می‌شود.

    Returns:
        True اگر Threshold diagnostic-only است یا effect_id در Ledger موجود است.
        False اگر effect_id اشاره‌شده در Ledger نیست.
    """
    info = THRESHOLD_REGISTRY.get(threshold_id)
    if info is None:
        return False

    effect_id = info.get("effect_id")
    is_diagnostic = info.get("is_diagnostic_only", False)
    effect_type = info.get("effect_type", "unknown")

    # اگر effect_id=None یا diagnostic-only است، همیشه OK
    if not effect_id:  # PATCH-DEFECT-1.2: skip None AND ""
        return True
    if is_diagnostic or effect_type == "diagnostic_only":
        # اگر Diagnostic است ولی effect_id هم دارد، باز باید در Ledger باشد
        pass

    # بارگذاری پویا در صورت نیاز
    if effect_ledger is None:
        try:
            import effect_ledger as effect_ledger_mod  # type: ignore
            effect_ledger = effect_ledger_mod
        except ImportError:
            # F-153 + app12 (2026-11-03): three-state semantics.
            #   True   = effect verified to exist
            #   False  = threshold missing or effect definitely absent
            #   None   = cannot verify (ledger unavailable)
            # Previously returned True on ImportError (fail-open).
            # strict=False (default) preserves BC. strict=True
            # returns None so the caller can distinguish
            # "unverifiable" from "verified".
            try:
                import logging as _lg153
                _lg153.getLogger(__name__).warning(
                    "check_effect_exists: effect_ledger not importable for "
                    "threshold '%s'; returning %r (strict=%r)",
                    threshold_id,
                    None if strict else True,
                    strict,
                )
            except Exception:
                pass
            return None if strict else True

    # استفاده از is_known_effect (F‑11 در effect_ledger v1.31)
    if hasattr(effect_ledger, "is_known_effect"):
        return bool(effect_ledger.is_known_effect(effect_id))
    if hasattr(effect_ledger, "verify_effect_exists"):
        return bool(effect_ledger.verify_effect_exists(effect_id))
    if hasattr(effect_ledger, "EFFECT_LEDGER"):
        return effect_id in effect_ledger.EFFECT_LEDGER
    # app36 (2026-11-03): strict must also apply here.
    # Previously returned True unconditionally when the ledger
    # object lacked the expected interface. That was the same
    # fail-open pattern F-153 aimed to eliminate; app12 only
    # fixed the ImportError path.
    return None if strict else True


def scan_code_for_thresholds(project_root: str) -> set:
    threshold_patterns = [
        r'get_threshold\(\s*["\']([^"\']+)["\']\s*\)',
        r'\b(THR_[A-Z0-9_]+)\b',
        r'\bthreshold_registry\.get_threshold\(\s*["\']([^"\']+)["\']\s*\)',
    ]
    found = set()
    for root, dirs, files in os.walk(project_root):
        for file in files:
            if file.endswith('.py'):
                path = os.path.join(root, file)
                try:
                    with open(path, 'r', encoding='utf-8') as f:
                        content = f.read()
                        for pattern in threshold_patterns:
                            matches = re.findall(pattern, content)
                            for match in matches:
                                if isinstance(match, tuple):
                                    match = match[0]
                                found.add(match)
                except (IOError, UnicodeDecodeError):
                    continue
    return found


def sync_registry_with_code(project_root: Optional[str] = None) -> None:
    if project_root is None:
        project_root = os.getcwd()
    used_thresholds = scan_code_for_thresholds(project_root)
    now = datetime.now(timezone.utc).isoformat() + "Z"
    for threshold_name, threshold_info in THRESHOLD_REGISTRY.items():
        threshold_info['status']['code_found'] = threshold_name in used_thresholds
        threshold_info['last_verified'] = now


def validate_registry_consistency() -> list:
    issues = []
    for name, info in THRESHOLD_REGISTRY.items():
        if info['status'].get('runtime_observed') and not info['status'].get('code_found'):
            issues.append(f"{name}: runtime_observed=True but code_found=False")
    return issues


# -----------------------------------------------------------------------------
# Initial synchronization
# -----------------------------------------------------------------------------
# FIX-7: intentionally removed bulk overwrite of code_found.
# code_found is declared per-threshold and may be synced via
# sync_registry_with_code() when explicitly requested.


if __name__ == "__main__":
    total = len(THRESHOLD_REGISTRY)
    declared = len(get_declared_thresholds())
    code_verified = len(get_code_verified_thresholds())
    unverified = len(get_unverified_thresholds())
    consistency_issues = validate_registry_consistency()
    print(f"Schema version: {THRESHOLD_REGISTRY_SCHEMA_VERSION}")
    print(f"Module version: {MODULE_VERSION}")
    print(f"Registry version: {REGISTRY_VERSION}")
    print(f"Total thresholds: {total}")
    print(f"Declared: {declared}")
    print(f"Code verified: {code_verified}")
    print(f"Unverified: {unverified}")
    if consistency_issues:
        print("\nConsistency issues:")
        for issue in consistency_issues:
            print(f" - {issue}")
    else:
        print("\nNo consistency issues detected.")