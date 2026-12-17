# derived_metrics.py (v52.38-R6.22 – bounded financial-strength normalization for non-positive ICR)
"""
متریک‌های مشتق‌شده برای FIS – نسخه ۵۲.۳۸-R6.۲۲

اصلاحات این نسخه (R6.12):

⚠️ PATCH-27 (BUG-007) — _trend_state diagnostic-only:
    _compute_trend_state produces diagnostic-only signals. Many of
    its outputs remain None because the input schema (BaseStockData)
    does not yet define *_prev fields (momentum_1m_prev,
    debt_to_asset_prev, pe_prev, roe_prev, dps_prev, etc.).
    The function is kept for future extension and is NOT used in
    scoring. It is safe to ignore all None trend signals in the
    current output.
- F‑26: افزودن MODULE_VERSION = "v52.28-R6.12" برای build_module_versions().
- F‑10/B2.10: real_growth_stability_score is reserved for inflation-adjusted real-growth series
  به DerivedMetrics؛ nominal growth_stability remains a separate risk metric.
  narrative_engine.py به این فیلدها نیاز دارد.
- F‑34: افزودن real_revenue_growth_3m و real_revenue_growth_9m با period-aware
  inflation (به‌جای annualized 9m → 12m). حفظ real_revenue_growth (12m annualized)
  برای backward compat. narrative_engine.py به این فیلدها نیاز دارد.

اصلاحات نسخه ۵۲.۲۷-R6.11 (حفظ‌شده):
- اعمال بررسی اعتبار ورودی‌ها (INVALID_ANOMALY، BLOCKED، CENSORED، AMBIGUOUS_UNIT)
- غیرفعال‌سازی Inventory Health
- استانداردسازی Cash Quality: canonical_cash_quality
"""

import math
import logging
import numpy as np
from typing import Dict, Any, Optional, Tuple, List
from dataclasses import dataclass, field

from core_base import (
    ConfigManager,
    NormalizedStockData,
    get_roe_real,
    get_eligible_value,
    is_input_eligible,
)
from utils import safe_value

logger = logging.getLogger(__name__)

# ✅ F‑26: نسخه خود این فایل برای build_module_versions()
MODULE_VERSION = "v52.39-R6.24-B2.10-NOMINAL-REAL-STABILITY-SEPARATION"  # Patch5: DBT-061 real ROE / DBT-062 PEG disabled


def clamp(val, min_val=0.0, max_val=100.0):
    if val is None:
        return None
    try:
        val = float(val)
    except (TypeError, ValueError):
        return None
    return max(min_val, min(max_val, val))


def sigmoid(x: float) -> float:
    try:
        return 1.0 / (1.0 + math.exp(-x))
    except OverflowError:
        return 0.0 if x < 0 else 1.0


@dataclass
class DerivedMetrics:
    roe_real: Optional[float] = None
    canonical_cash_quality: Optional[float] = None
    relative_pe: Optional[float] = None
    payout_quality: Optional[float] = None
    leverage_adjusted_roe: Optional[float] = None
    intrinsic_growth: Optional[float] = None
    debt_pressure: Optional[float] = None
    earnings_yield: Optional[float] = None
    roe_to_pe: Optional[float] = None
    margin_quality: Optional[float] = None
    growth_consistency: Optional[float] = None
    growth_consistency_raw: Optional[float] = None
    growth_stability: Optional[float] = None
    cash_conversion: Optional[float] = None          # intermediate only
    leverage_risk: Optional[float] = None
    valuation_gap: Optional[float] = None
    quality_index: Optional[float] = None
    financial_strength: Optional[float] = None
    real_discount_rate: Optional[float] = None
    free_cash_flow_yield: Optional[float] = None
    peg_relative: Optional[float] = None
    real_dividend_yield: Optional[float] = None
    dividend_yield_nominal: Optional[float] = None
    margin_stability: Optional[float] = None
    revenue_quality_index: Optional[float] = None
    fundamental_strength_composite: Optional[float] = None
    real_roa: Optional[float] = None
    real_revenue_growth: Optional[float] = None
    expectation_risk: Optional[float] = None
    expectation_risk_level: Optional[str] = None

    # ✅ F‑10: فیلدهای canonical برای Growth Stability/Dispersion
    real_growth_stability_score: Optional[float] = None       # only from inflation-adjusted real-growth series
    real_growth_dispersion_score: Optional[float] = None      # only from inflation-adjusted real-growth series

    # ✅ F‑34: رشد حقیقی period-aware
    real_revenue_growth_3m: Optional[float] = None            # period-aware 3m
    real_revenue_growth_9m: Optional[float] = None            # period-aware 9m

    # PATCH-CFO-01: Explicit CFO severity (additive, non-scoring).
    # Values: None | "healthy" | "weak" | "negative" | "severe_negative"
    # Thresholds align with Registry:
    #   THR_RISK_CFO_WEAK=0.05, THR_RISK_CFO_NEG=0.0, THR_RISK_CFO_SEVERE_NEG=-0.10
    cfo_severity: Optional[str] = None

    _trace: Dict[str, Any] = field(default_factory=dict)
    _trend_state: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            'roe_real': self.roe_real,
            'canonical_cash_quality': self.canonical_cash_quality,
            'relative_pe': self.relative_pe,
            'payout_quality': self.payout_quality,
            'leverage_adjusted_roe': self.leverage_adjusted_roe,
            'intrinsic_growth': self.intrinsic_growth,
            'debt_pressure': self.debt_pressure,
            'earnings_yield': self.earnings_yield,
            'roe_to_pe': self.roe_to_pe,
            'margin_quality': self.margin_quality,
            'growth_consistency': self.growth_consistency,
            'growth_consistency_raw': self.growth_consistency_raw,
            'growth_stability': self.growth_stability,
            'cash_conversion': self.cash_conversion,
            'leverage_risk': self.leverage_risk,
            'valuation_gap': self.valuation_gap,
            'quality_index': self.quality_index,
            'financial_strength': self.financial_strength,
            'real_discount_rate': self.real_discount_rate,
            'free_cash_flow_yield': self.free_cash_flow_yield,
            'peg_relative': self.peg_relative,
            'real_dividend_yield': self.real_dividend_yield,
            'dividend_yield_nominal': self.dividend_yield_nominal,
            'margin_stability': self.margin_stability,
            'revenue_quality_index': self.revenue_quality_index,
            'fundamental_strength_composite': self.fundamental_strength_composite,
            'real_roa': self.real_roa,
            'real_revenue_growth': self.real_revenue_growth,
            'expectation_risk': self.expectation_risk,
            'expectation_risk_level': self.expectation_risk_level,
            # ✅ F‑10: aliasها
            'real_growth_stability_score': self.real_growth_stability_score,
            'real_growth_dispersion_score': self.real_growth_dispersion_score,
            # ✅ F‑34: رشد period-aware
            'real_revenue_growth_3m': self.real_revenue_growth_3m,
            'real_revenue_growth_9m': self.real_revenue_growth_9m,
            'cfo_severity': self.cfo_severity,  # PATCH-CFO-01
            'trend_state': self._trend_state,
        }


class MetricsCalculator:
    def __init__(self, annual_inflation: float = 0.0, config: Optional[ConfigManager] = None):
        self.annual_inflation = annual_inflation
        self.config = config if config else ConfigManager.get_instance()
        self._load_thresholds()
        # ✅ F‑34: monthly inflation برای period-aware adjustment
        try:
            self.monthly_inflation = (1.0 + float(self.annual_inflation)) ** (1.0 / 12.0) - 1.0
        except (TypeError, ValueError, ZeroDivisionError):
            self.monthly_inflation = 0.0

    def _load_thresholds(self):
        dcfg = self.config.get('derived_metrics', default={})
        self.default_pe_industry = dcfg.get('pe_industry', 5.5)
        self.nominal_discount_rate = dcfg.get('nominal_discount_rate', 0.25)
        self.fair_pe_model = dcfg.get('fair_pe_model', 'blended')
        self.fair_pe_multiplier = dcfg.get('fair_pe_multiplier', 100.0)
        self.fair_pe_growth_weight = dcfg.get('fair_pe_growth_weight', 1.5)
        self.fair_pe_risk_penalty = dcfg.get('fair_pe_risk_penalty', 5.0)
        self.intrinsic_growth_clamp_min = dcfg.get('intrinsic_growth_clamp_min', -1.0)
        self.intrinsic_growth_clamp_max = dcfg.get('intrinsic_growth_clamp_max', 3.0)
        self.payout_cfo_threshold = dcfg.get('payout_cfo_threshold', 0.5)
        self.payout_cfo_cash_weak = dcfg.get('payout_cfo_cash_weak', 0.1)
        self.payout_high_threshold = dcfg.get('payout_high_threshold', 0.8)
        self.payout_penalty_factor_1 = dcfg.get('payout_penalty_factor_1', 2.0)
        self.payout_penalty_factor_2 = dcfg.get('payout_penalty_factor_2', 3.0)
        self.payout_roe_negative_factor = dcfg.get('payout_roe_negative_factor', 0.5)
        self.payout_roe_low_factor = dcfg.get('payout_roe_low_factor', 0.8)
        self.payout_debt_high_factor = dcfg.get('payout_debt_high_factor', 0.6)
        self.payout_debt_high_threshold = dcfg.get('payout_debt_high_threshold', 0.7)
        self.lev_adj_midpoint = dcfg.get('lev_adj_midpoint', 0.5)
        self.lev_adj_steepness = dcfg.get('lev_adj_steepness', 10.0)
        self.debt_critical_threshold = dcfg.get('debt_critical_threshold', 1.0)
        self.debt_pressure_slope = dcfg.get('debt_pressure_slope', 20.0)
        self.debt_pressure_multiplier = dcfg.get('debt_pressure_multiplier', 10.0)
        self.debt_pressure_critical_base = dcfg.get('debt_pressure_critical_base', 7.0)
        self.debt_pressure_critical_excess = dcfg.get('debt_pressure_critical_excess', 5.0)
        self.debt_pressure_icr_relief = dcfg.get('debt_pressure_icr_relief', 0.08)
        self.margin_quality_slope = dcfg.get('margin_quality_slope', 8.0)
        self.margin_quality_midpoint = dcfg.get('margin_quality_midpoint', 0.15)
        self.margin_quality_neg_factor = dcfg.get('margin_quality_neg_factor', 0.2)
        self.growth_consistency_sign_penalty = dcfg.get('growth_consistency_sign_penalty', 0.1)
        self.growth_consistency_sign_max = dcfg.get('growth_consistency_sign_max', 0.3)
        self.cash_conversion_midpoint = dcfg.get('cash_conversion_midpoint', 1.0)
        self.cash_conversion_steepness = dcfg.get('cash_conversion_steepness', 2.0)
        self.leverage_risk_threshold_1 = dcfg.get('leverage_risk_threshold_1', 0.5)
        self.leverage_risk_factor_1 = dcfg.get('leverage_risk_factor_1', 4.0)
        self.leverage_risk_factor_2 = dcfg.get('leverage_risk_factor_2', 8.0)
        self.leverage_risk_factor_3 = dcfg.get('leverage_risk_factor_3', 10.0)
        self.leverage_risk_icr_cap = dcfg.get('leverage_risk_icr_cap', 4.0)
        self.val_gap_growth_min = dcfg.get('val_gap_growth_min', 0.5)
        self.val_gap_growth_max = dcfg.get('val_gap_growth_max', 2.5)
        self.val_gap_risk_debt_high = dcfg.get('val_gap_risk_debt_high', 0.7)
        self.val_gap_risk_debt_factor = dcfg.get('val_gap_risk_debt_factor', 2.0)
        self.val_gap_risk_debt_critical = dcfg.get('val_gap_risk_debt_critical', 3.0)
        self.val_gap_risk_icr_factor = dcfg.get('val_gap_risk_icr_factor', 0.5)
        self.val_gap_risk_cfo_threshold = dcfg.get('val_gap_risk_cfo_threshold', 0.05)
        self.val_gap_risk_cfo_factor = dcfg.get('val_gap_risk_cfo_factor', 10.0)
        self.val_gap_risk_min = dcfg.get('val_gap_risk_min', 0.0)
        self.val_gap_risk_max = dcfg.get('val_gap_risk_max', 2.0)
        self.fair_pe_max = dcfg.get('fair_pe_max', 20.0)
        self.fair_pe_min = dcfg.get('fair_pe_min', 2.0)
        self.quality_roe_midpoint = dcfg.get('quality_roe_midpoint', 0.15)
        self.quality_roe_steepness = dcfg.get('quality_roe_steepness', 10.0)
        self.quality_roe_weight = dcfg.get('quality_roe_weight', 0.4)
        self.quality_margin_weight = dcfg.get('quality_margin_weight', 0.3)
        self.quality_cash_weight = dcfg.get('quality_cash_weight', 0.2)
        self.quality_growth_weight = dcfg.get('quality_growth_weight', 0.1)
        self.financial_strength_debt_max = dcfg.get('financial_strength_debt_max', 1.0)
        self.financial_strength_icr_cap = dcfg.get('financial_strength_icr_cap', 10.0)
        self.financial_strength_cfo_mult = dcfg.get('financial_strength_cfo_mult', 5.0)
        self.real_discount_rate_min = dcfg.get('real_discount_rate_min', 0.02)
        self.real_rate_risk_premium = dcfg.get('real_rate_risk_premium', 0.08)
        self.default_retention_if_payout_missing = dcfg.get('default_retention_if_payout_missing', 0.5)
        self.rev_quality_consistency_threshold = dcfg.get('rev_quality_consistency_threshold', 0.3)
        self.rev_quality_consistency_penalty = dcfg.get('rev_quality_consistency_penalty', 0.5)
        self.rev_quality_min_periods = dcfg.get('rev_quality_min_periods', 3)
        self.rev_quality_growth_is_real = dcfg.get('rev_quality_growth_is_real', False)
        self.composite_missing_policy = dcfg.get('composite_missing_policy', 'renormalize')
        self.composite_min_components = dcfg.get('composite_min_components', 2)
        self.industry_overrides = dcfg.get('industry_overrides', {})
        self.cash_quality_weight_cfo = dcfg.get('cash_quality_weight_cfo', 0.5)
        self.cash_quality_weight_margin = dcfg.get('cash_quality_weight_margin', 0.2)
        self.cash_quality_base = dcfg.get('cash_quality_base', 0.1)
        self.cash_quality_margin_default = dcfg.get('cash_quality_margin_default', 0.5)
        self.growth_consistency_cv_transform = dcfg.get('growth_consistency_cv_transform', 'log1p')

    def _is_input_valid(self, data: NormalizedStockData, field_name: str) -> bool:
        """P2-01 FIX: delegate to canonical is_input_eligible.

        Behavior is identical to the previous inline check in
        the normal data path. The contract now lives in
        core_base.is_input_eligible and is shared with every
        other consumer that needs the same semantics.
        """
        return is_input_eligible(data, field_name)

    def _get_effective_value(self, data: NormalizedStockData, field_name: str):
        lineage = data._lineage.get(field_name)
        if lineage and hasattr(lineage, 'effective_scoring_input') and lineage.effective_scoring_input is not None:
            return lineage.effective_scoring_input, True
        return get_eligible_value(data, field_name), False

    def _safe_get_valid_value(self, data: NormalizedStockData, field_name: str) -> Optional[float]:
        if not self._is_input_valid(data, field_name):
            return None
        val, _ = self._get_effective_value(data, field_name)
        return val

    def _get_nominal_value(self, data: NormalizedStockData, field_name: str) -> Optional[float]:
        """
        Return the nominal (untransformed) value of a field.

        For growth/momentum fields, `_safe_get_valid_value` returns
        `effective_scoring_input` which is log1p(real) after real-adjustment.
        That value MUST NOT be fed into real-growth computations again
        (would be double-transform). This helper returns `final_value`
        (nominal ratio) instead, matching the semantics expected by
        real_revenue_growth_* consumers.
        """
        if not self._is_input_valid(data, field_name):
            return None
        lineage = data._lineage.get(field_name)
        if lineage is not None and getattr(lineage, 'final_value', None) is not None:
            return lineage.final_value
        return get_eligible_value(data, field_name)

    def _set_trace_entry(self, trace: Dict[str, Any], metric_id: str, value: Any,
                         validity: str, reason: Optional[str] = None,
                         inputs: Optional[List[str]] = None,
                         formula: Optional[str] = None,
                         constants: Optional[Dict[str, Any]] = None,
                         source_location: str = "derived_metrics.py::MetricsCalculator.compute"):
        trace[metric_id] = {
            'metric_id': metric_id,
            'value': value,
            'validity': validity,
            'reason': reason,
            'inputs': inputs or [],
            'formula': formula,
            'constants': constants or {},
            'output': value,
            'source_location': source_location,
        }

    def _compute_period_inflation(self, months: int) -> float:
        """
        ✅ F‑34: محاسبهٔ تورم دورهٔ مشخص بر اساس monthly_inflation.
        """
        try:
            return (1.0 + self.monthly_inflation) ** months - 1.0
        except (TypeError, ValueError, OverflowError):
            return 0.0

    def compute(self, data: NormalizedStockData) -> DerivedMetrics:
        out = DerivedMetrics()
        trace = {}

        da = self._safe_get_valid_value(data, 'debt_to_asset')
        cfo_rev = self._safe_get_valid_value(data, 'operating_cash_to_revenue')
        roe = self._safe_get_valid_value(data, 'roe')
        pe = self._safe_get_valid_value(data, 'pe')
        pe_industry = self._safe_get_valid_value(data, 'pe_industry')
        payout_ratio = self._safe_get_valid_value(data, 'payout_ratio')
        roa = self._safe_get_valid_value(data, 'roa')
        icr = self._safe_get_valid_value(data, 'interest_coverage_ratio')

        # PATCH-CFO-01: Compute explicit CFO severity (additive, non-scoring).
        # This does NOT modify canonical_cash_quality or any existing score.
        # Thresholds align with Registry:
        #   THR_RISK_CFO_WEAK=0.05, THR_RISK_CFO_NEG=0.0, THR_RISK_CFO_SEVERE_NEG=-0.10
        if cfo_rev is not None:
            if cfo_rev >= 0.05:
                out.cfo_severity = "healthy"
            elif cfo_rev >= 0.0:
                out.cfo_severity = "weak"
            elif cfo_rev >= -0.10:
                out.cfo_severity = "negative"
            else:
                out.cfo_severity = "severe_negative"
        else:
            out.cfo_severity = None

        self._set_trace_entry(
            trace, 'cfo_severity', out.cfo_severity,
            'ok' if out.cfo_severity is not None else 'missing_input',
            inputs=['operating_cash_to_revenue'],
            formula='categorical(cfo_rev): healthy>=0.05, weak>=0.0, negative>=-0.10, severe_negative<-0.10',
            constants={'weak': 0.05, 'neg': 0.0, 'severe_neg': -0.10},
        )

        # ---------- ROE real ----------
        if roe is not None:
            roe_real = get_roe_real(data, self.annual_inflation)
            out.roe_real = roe_real
            self._set_trace_entry(trace, 'roe_real', roe_real, 'ok',
                                  inputs=['roe'],
                                  formula='(1+nominal)/(1+inflation)-1',
                                  constants={'annual_inflation': self.annual_inflation})
        else:
            out.roe_real = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'roe') else 'missing_input'
            reason = 'roe input is invalid or missing' if not self._is_input_valid(data, 'roe') else 'roe is missing'
            self._set_trace_entry(trace, 'roe_real', None, validity, reason, inputs=['roe'])

        # ---------- Relative PE ----------
        if pe is not None and pe_industry is not None and pe_industry > 0:
            out.relative_pe = pe / pe_industry
            self._set_trace_entry(trace, 'relative_pe', out.relative_pe, 'ok',
                                  inputs=['pe', 'pe_industry'],
                                  formula='pe / pe_industry')
        else:
            out.relative_pe = None
            invalid_fields = []
            if not self._is_input_valid(data, 'pe'):
                invalid_fields.append('pe')
            if not self._is_input_valid(data, 'pe_industry'):
                invalid_fields.append('pe_industry')
            validity = 'invalid_input_anomaly' if invalid_fields else 'missing_input'
            reason = f"invalid fields: {invalid_fields}" if invalid_fields else 'pe or pe_industry missing'
            self._set_trace_entry(trace, 'relative_pe', None, validity, reason, inputs=['pe', 'pe_industry'])

        # ---------- Earnings yield ----------
        if pe is not None and pe > 0:
            out.earnings_yield = 1.0 / pe
            self._set_trace_entry(trace, 'earnings_yield', out.earnings_yield, 'ok',
                                  inputs=['pe'], formula='1/pe')
        else:
            out.earnings_yield = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'pe') else 'missing_input'
            reason = 'pe input is invalid or missing'
            self._set_trace_entry(trace, 'earnings_yield', None, validity, reason, inputs=['pe'])

        # ---------- Real ROE to PE (DBT-061 resolution) ----------
        # Nominal ROE is inflation-distorted. This is a diagnostic derived
        # metric only; it does not enter the canonical scoring pipeline.
        if pe is not None and pe > 0 and out.roe_real is not None:
            out.roe_to_pe = out.roe_real / pe
            self._set_trace_entry(
                trace, 'roe_to_pe', out.roe_to_pe, 'ok',
                inputs=['pe', 'roe_real'], formula='roe_real / pe'
            )
        else:
            out.roe_to_pe = None
            invalid_fields = []
            if not self._is_input_valid(data, 'pe'):
                invalid_fields.append('pe')
            if not self._is_input_valid(data, 'roe'):
                invalid_fields.append('roe')
            validity = 'invalid_input_anomaly' if invalid_fields else 'missing_input'
            reason = (
                f"invalid fields: {invalid_fields}" if invalid_fields
                else 'pe or real ROE missing; nominal ROE is not used'
            )
            self._set_trace_entry(
                trace, 'roe_to_pe', None, validity, reason,
                inputs=['pe', 'roe_real']
            )

        # ---------- Debt pressure ----------
        if da is not None:
            if da >= self.debt_critical_threshold:
                excess = da - self.debt_critical_threshold
                out.debt_pressure = self.debt_pressure_critical_base + excess * self.debt_pressure_critical_excess * 10
            else:
                x = self.debt_pressure_slope * (da - self.lev_adj_midpoint)
                out.debt_pressure = self.debt_pressure_multiplier / (1.0 + math.exp(-x))
            if icr is not None and icr > 0:
                relief = min(self.debt_pressure_icr_relief, icr / 100.0)
                out.debt_pressure = max(0.0, out.debt_pressure - relief)
            self._set_trace_entry(trace, 'debt_pressure', out.debt_pressure, 'ok',
                                  inputs=['debt_to_asset', 'interest_coverage_ratio'],
                                  formula='if da >= critical: base + excess*k1 else sigmoid-based; with ICR relief',
                                  constants={'critical_threshold': self.debt_critical_threshold,
                                             'slope': self.debt_pressure_slope,
                                             'multiplier': self.debt_pressure_multiplier,
                                             'critical_base': self.debt_pressure_critical_base,
                                             'critical_excess': self.debt_pressure_critical_excess,
                                             'icr_relief': self.debt_pressure_icr_relief})
        else:
            out.debt_pressure = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'debt_to_asset') else 'missing_input'
            reason = 'debt_to_asset input is invalid or missing'
            self._set_trace_entry(trace, 'debt_pressure', None, validity, reason, inputs=['debt_to_asset', 'interest_coverage_ratio'])

        # ---------- Leverage risk ----------
        if da is not None:
            risk = 0.0
            if da > self.leverage_risk_threshold_1:
                risk += self.leverage_risk_factor_1 * (da - self.leverage_risk_threshold_1)
            if da > self.debt_critical_threshold:
                risk += self.leverage_risk_factor_2 * (da - self.debt_critical_threshold)
            if da >= 1.5:
                risk += self.leverage_risk_factor_3 * (da - 1.5)
            if icr is not None and icr > 0:
                relief = min(icr / self.leverage_risk_icr_cap, 1.0)
                risk *= (1.0 - relief * 0.5)
            out.leverage_risk = max(0.0, risk)
            self._set_trace_entry(trace, 'leverage_risk', out.leverage_risk, 'ok',
                                  inputs=['debt_to_asset', 'interest_coverage_ratio'],
                                  formula='piecewise penalty with ICR relief',
                                  constants={'threshold_1': self.leverage_risk_threshold_1,
                                             'factor_1': self.leverage_risk_factor_1,
                                             'critical_threshold': self.debt_critical_threshold,
                                             'factor_2': self.leverage_risk_factor_2,
                                             'factor_3': self.leverage_risk_factor_3,
                                             'icr_cap': self.leverage_risk_icr_cap})
        else:
            out.leverage_risk = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'debt_to_asset') else 'missing_input'
            reason = 'debt_to_asset input is invalid or missing'
            self._set_trace_entry(trace, 'leverage_risk', None, validity, reason, inputs=['debt_to_asset', 'interest_coverage_ratio'])

        # ---------- Cash conversion (intermediate) ----------
        # F-3 FIX: use net_margin (dimensionally comparable to cfo_rev)
        # instead of roe. cfo_rev = cfo/revenue; net_margin = net_income/revenue.
        # Their ratio approximates cash-flow-to-profitability conversion.
        _net_margin_ref = self._safe_get_valid_value(data, 'net_margin_ttm')
        if _net_margin_ref is None:
            _net_margin_ref = self._safe_get_valid_value(data, 'net_margin_q')

        if cfo_rev is not None and _net_margin_ref is not None and _net_margin_ref > 0:
            x = (cfo_rev / max(_net_margin_ref, 0.05)) / self.cash_conversion_midpoint
            out.cash_conversion = sigmoid(self.cash_conversion_steepness * (x - 1.0))
            self._set_trace_entry(trace, 'cash_conversion', out.cash_conversion, 'ok',
                                  inputs=['operating_cash_to_revenue', 'net_margin_ttm'],
                                  formula='sigmoid(steepness * (cfo_rev/net_margin / midpoint - 1))',
                                  constants={'midpoint': self.cash_conversion_midpoint,
                                             'steepness': self.cash_conversion_steepness},
                                  source_location="derived_metrics.py::MetricsCalculator.compute [INTERMEDIATE]")
        else:
            out.cash_conversion = None
            reason = "missing or invalid inputs (operating_cash_to_revenue, net_margin)"
            self._set_trace_entry(trace, 'cash_conversion', None, 'missing_input', reason,
                                  inputs=['operating_cash_to_revenue', 'net_margin_ttm'])

        # ---------- Margin quality ----------
        margins = []
        margin_fields_status = {}
        gross_margin = self._safe_get_valid_value(data, 'gross_margin_ttm')
        ttm_op_margin = self._safe_get_valid_value(data, 'ttm_operating_margin')
        op_margin_q = self._safe_get_valid_value(data, 'operating_margin_q')
        net_margin_ttm = self._safe_get_valid_value(data, 'net_margin_ttm')
        net_margin_q = self._safe_get_valid_value(data, 'net_margin_q')

        # P2-02 FIX: distinguish MISSING from INVALID.
        # Prior code called self._is_input_valid() for every margin
        # field, which returns False for BOTH missing (no lineage)
        # and invalid (anomaly/blocked). A symbol whose optional
        # margin field is simply absent from lineage was therefore
        # treated as if it had an INVALID input, blocking
        # margin_quality computation even when enough valid margins
        # were present.
        #
        # Three-state classification:
        #   'VALID'   — present + eligible → may feed margin_quality
        #   'MISSING' — no lineage record → does NOT block
        #   'INVALID' — anomaly/blocked  → DOES block
        for _mf in (
            'gross_margin_ttm', 'ttm_operating_margin',
            'operating_margin_q', 'net_margin_ttm', 'net_margin_q',
        ):
            _lin = getattr(data, '_lineage', {}).get(_mf)
            if _lin is None:
                margin_fields_status[_mf] = 'MISSING'
                continue
            _st = getattr(_lin, 'data_status', 'VALID')
            if isinstance(_st, str):
                _st = _st.strip().upper()
            if _st in (
                'INVALID_ANOMALY', 'EXCLUDED_ANOMALY',
                'BLOCKED', 'CENSORED', 'AMBIGUOUS_UNIT',
            ):
                margin_fields_status[_mf] = 'INVALID'
            elif not _lin.scoring_eligibility:
                margin_fields_status[_mf] = 'INVALID'
            else:
                margin_fields_status[_mf] = 'VALID'

        if gross_margin is not None:
            margins.append(gross_margin)
        if ttm_op_margin is not None:
            margins.append(ttm_op_margin)
        elif op_margin_q is not None:
            margins.append(op_margin_q)
        if net_margin_ttm is not None:
            margins.append(net_margin_ttm)
        elif net_margin_q is not None:
            margins.append(net_margin_q)

        # P2-02 FIX: only INVALID blocks computation. MISSING does not.
        has_invalid_margin = any(
            _v == 'INVALID' for _v in margin_fields_status.values()
        )

        if margins and not has_invalid_margin:
            avg_margin = sum(margins) / len(margins)
            out.margin_quality = sigmoid(self.margin_quality_slope * (avg_margin - self.margin_quality_midpoint))
            if len(margins) > 1:
                mean_m = sum(margins) / len(margins)
                cv = np.std(margins) / (abs(mean_m) + 0.01)
                out.margin_stability = 1.0 / (1.0 + cv)
            self._set_trace_entry(trace, 'margin_quality', out.margin_quality, 'ok',
                                  inputs=[f for f, v in margin_fields_status.items() if v == 'VALID'],
                                  formula='sigmoid(slope*(avg_margin - midpoint))',
                                  constants={'slope': self.margin_quality_slope,
                                             'midpoint': self.margin_quality_midpoint})
            if out.margin_stability is not None:
                self._set_trace_entry(trace, 'margin_stability', out.margin_stability, 'ok',
                                      inputs=[f for f, v in margin_fields_status.items() if v == 'VALID'],
                                      formula='1/(1+CV)')
        else:
            out.margin_quality = None
            out.margin_stability = None
            invalid_fields = [f for f, v in margin_fields_status.items() if v == 'INVALID']
            validity = 'invalid_input_anomaly' if invalid_fields else 'missing_input'
            reason = f"invalid margin fields: {invalid_fields}" if invalid_fields else 'no valid margin data'
            self._set_trace_entry(trace, 'margin_quality', None, validity, reason, inputs=['gross_margin_ttm', 'ttm_operating_margin', 'operating_margin_q', 'net_margin_ttm', 'net_margin_q'])
            self._set_trace_entry(trace, 'margin_stability', None, validity, reason, inputs=['gross_margin_ttm', 'ttm_operating_margin', 'operating_margin_q', 'net_margin_ttm', 'net_margin_q'])

        # ---------- Payout quality ----------
        if payout_ratio is not None:
            q = 1.0
            if payout_ratio > self.payout_high_threshold:
                excess = payout_ratio - self.payout_high_threshold
                q *= math.exp(-self.payout_penalty_factor_1 * excess)
            if cfo_rev is not None and cfo_rev < self.payout_cfo_cash_weak:
                cash_factor = max(0.0, min(1.0, cfo_rev / self.payout_cfo_cash_weak))
                q *= max(self.payout_cfo_cash_weak, cash_factor * (1.0 - self.payout_cfo_cash_weak) + self.payout_cfo_cash_weak)
                # P39 (F-8): negative CFO erodes the payout floor.
                if cfo_rev < 0.0:
                    _neg_penalty = max(0.0, min(1.0, 1.0 + cfo_rev / 0.05))
                    q *= _neg_penalty
            if roe is not None and roe < 0:
                q *= self.payout_roe_negative_factor
            elif roe is not None and roe < 0.1:
                q *= self.payout_roe_low_factor
            if da is not None and da > self.payout_debt_high_threshold:
                q *= self.payout_debt_high_factor
            out.payout_quality = clamp(q, 0.0, 1.0)
            self._set_trace_entry(trace, 'payout_quality', out.payout_quality, 'ok',
                                  inputs=['payout_ratio', 'operating_cash_to_revenue', 'roe', 'debt_to_asset'],
                                  formula='penalty multiplication',
                                  constants={'high_threshold': self.payout_high_threshold,
                                             'penalty_factor_1': self.payout_penalty_factor_1,
                                             'cfo_cash_weak': self.payout_cfo_cash_weak,
                                             'roe_negative_factor': self.payout_roe_negative_factor,
                                             'roe_low_factor': self.payout_roe_low_factor,
                                             'debt_high_threshold': self.payout_debt_high_threshold,
                                             'debt_high_factor': self.payout_debt_high_factor})
        else:
            out.payout_quality = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'payout_ratio') else 'missing_input'
            reason = 'payout_ratio input is invalid or missing'
            self._set_trace_entry(trace, 'payout_quality', None, validity, reason, inputs=['payout_ratio'])

        # ---------- Leverage adjusted ROE ----------
        if out.roe_real is not None and da is not None:
            out.leverage_adjusted_roe = out.roe_real * sigmoid(self.lev_adj_steepness * (da - self.lev_adj_midpoint))
            self._set_trace_entry(trace, 'leverage_adjusted_roe', out.leverage_adjusted_roe, 'ok',
                                  inputs=['roe', 'debt_to_asset'],
                                  formula='roe_real * sigmoid(steepness*(da - midpoint))',
                                  constants={'steepness': self.lev_adj_steepness, 'midpoint': self.lev_adj_midpoint})
        else:
            out.leverage_adjusted_roe = None
            validity = 'invalid_input_anomaly' if (not self._is_input_valid(data, 'roe') or not self._is_input_valid(data, 'debt_to_asset')) else 'missing_input'
            reason = 'roe_real or debt_to_asset invalid or missing'
            self._set_trace_entry(trace, 'leverage_adjusted_roe', None, validity, reason, inputs=['roe', 'debt_to_asset'])

        # ---------- Intrinsic growth ----------
        if out.roe_real is not None:
            retention = 1.0 - payout_ratio if payout_ratio is not None and 0 < payout_ratio < 1 else self.default_retention_if_payout_missing
            intrinsic = out.roe_real * retention
            out.intrinsic_growth = clamp(intrinsic, self.intrinsic_growth_clamp_min, self.intrinsic_growth_clamp_max)
            self._set_trace_entry(trace, 'intrinsic_growth', out.intrinsic_growth, 'ok',
                                  inputs=['roe', 'payout_ratio'],
                                  formula='roe_real * retention, clamped',
                                  constants={'default_retention': self.default_retention_if_payout_missing,
                                             'clamp_min': self.intrinsic_growth_clamp_min,
                                             'clamp_max': self.intrinsic_growth_clamp_max})
        else:
            out.intrinsic_growth = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'roe') else 'missing_input'
            reason = 'roe_real is invalid or missing'
            self._set_trace_entry(trace, 'intrinsic_growth', None, validity, reason, inputs=['roe', 'payout_ratio'])

        # ---------- Canonical cash quality ----------
        if cfo_rev is not None:
            if out.margin_quality is not None:
                margin_q = out.margin_quality
                margin_source = 'computed'
            else:
                margin_q = self.cash_quality_margin_default
                margin_source = f'default_{self.cash_quality_margin_default}'
            if cfo_rev >= 0:
                cfo_component = min(1.0, cfo_rev / 0.1)
                base_term = self.cash_quality_base
            else:
                cfo_component = 0.0
                # P38 (F-4): erode base with negative CFO magnitude.
                # base_term → 0 when cfo_rev ≤ -0.10.
                base_term = self.cash_quality_base * max(
                    0.0, 1.0 + (cfo_rev / 0.10)
                )
            out.canonical_cash_quality = clamp(
                self.cash_quality_weight_cfo * cfo_component +
                self.cash_quality_weight_margin * margin_q +
                base_term,
                0.0, 1.0
            )
            trace['canonical_cash_quality'] = {
                'metric_id': 'canonical_cash_quality',
                'value': out.canonical_cash_quality,
                'validity': 'ok',
                'reason': None,
                'inputs': ['operating_cash_to_revenue', 'margin_quality'],
                'formula': f'{self.cash_quality_weight_cfo}*cfo_component + {self.cash_quality_weight_margin}*margin_quality + {self.cash_quality_base}',
                'constants': {
                    'weight_cfo': self.cash_quality_weight_cfo,
                    'weight_margin': self.cash_quality_weight_margin,
                    'base': self.cash_quality_base,
                    'cfo_threshold': 0.1,
                    'margin_default': self.cash_quality_margin_default,
                },
                'output': out.canonical_cash_quality,
                'source_location': "derived_metrics.py::MetricsCalculator.compute",
                'cfo_component': cfo_component,
                'margin_quality_source': margin_source,
                'margin_quality_value': margin_q,
                'cfo_rev_input': cfo_rev,
            }
        else:
            out.canonical_cash_quality = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'operating_cash_to_revenue') else 'missing_input'
            reason = 'operating_cash_to_revenue input is invalid or missing'
            self._set_trace_entry(trace, 'canonical_cash_quality', None, validity, reason,
                                  inputs=['operating_cash_to_revenue', 'margin_quality'])

        # ---------- Growth consistency ----------
        rev_fields = ['rev_growth_1', 'rev_growth_2', 'rev_growth_3', 'rev_growth_4', 'rev_growth_5']
        rev_values = []
        used_fields = []
        skipped_fields = []
        invalid_fields = []

        for f in rev_fields:
            if not self._is_input_valid(data, f):
                invalid_fields.append(f)
                skipped_fields.append(f)
                continue
            val, _ = self._get_effective_value(data, f)
            if val is not None:
                rev_values.append(val)
                used_fields.append(f)
            else:
                skipped_fields.append(f)

        # Use the independent 1m/3m/5m/9m horizon fields when the
        # five-point rev_growth sequence is unavailable. These horizons
        # are useful inputs, but they overlap and are NOT consecutive
        # observations; therefore do not infer chronological sign changes
        # or a time-series slope from their order.
        _app51_fallback_used = False
        _growth_consistency_source = "rev_growth_observed_sequence"
        if len(rev_values) < self.rev_quality_min_periods:
            _fb = ['revenue_growth_1m', 'revenue_growth_3m',
                   'revenue_growth_5m', 'revenue_growth_9m']
            horizon_values = []
            horizon_fields = []
            for f in _fb:
                if not self._is_input_valid(data, f):
                    continue
                val, _ = self._get_effective_value(data, f)
                if val is not None:
                    horizon_values.append(val)
                    horizon_fields.append(f)
            # Never mix a short rev_growth sequence with overlapping horizon
            # fields. Use one coherent source family at a time.
            if len(horizon_values) >= self.rev_quality_min_periods:
                rev_values = horizon_values
                used_fields = horizon_fields
                _app51_fallback_used = True
                _growth_consistency_source = "independent_overlapping_horizon_profile"

        if len(rev_values) >= self.rev_quality_min_periods:
            mean_val = sum(rev_values) / len(rev_values)
            cv = (np.std(rev_values) / (abs(mean_val) + 0.001)) if mean_val != 0 else 1.0
            # Sign-change penalty is meaningful only for an ordered sequence.
            sign_changes = (sum(1 for i in range(1, len(rev_values))
                                if rev_values[i] * rev_values[i-1] < 0)
                            if not _app51_fallback_used else 0)
            sign_penalty = (min(self.growth_consistency_sign_max,
                                sign_changes * self.growth_consistency_sign_penalty)
                            if not _app51_fallback_used else 0.0)
            if self.growth_consistency_cv_transform == 'log1p':
                cv_transformed = math.log1p(cv)
            else:
                cv_transformed = cv
            raw_consistency = 1.0 / (1.0 + cv_transformed + sign_penalty)
            out.growth_consistency_raw = round(raw_consistency, 4)
            out.growth_consistency = round(raw_consistency, 4)
            out.growth_stability = round(raw_consistency * 100.0, 2)

            # B2.10: growth_stability is derived from nominal rev_growth_1..5.
            # Never alias it as REAL growth stability. The real metric is
            # computed separately by RealGrowthEngine from inflation-adjusted
            # revenue/production/volume series and is projected by GrowthAnalyzer.
            out.real_growth_stability_score = None
            out.real_growth_dispersion_score = None

            self._set_trace_entry(trace, 'growth_consistency', out.growth_consistency, 'ok',
                                  inputs=used_fields,
                                  formula=f'1 / (1 + {cv_transformed} + {sign_penalty})',
                                  constants={'min_periods': self.rev_quality_min_periods,
                                             'sign_penalty_per_change': self.growth_consistency_sign_penalty,
                                             'sign_max': self.growth_consistency_sign_max,
                                             'cv_transform': self.growth_consistency_cv_transform},
                                  )
            # app51: record whether fallback was used
            trace['growth_consistency']['app51_fallback_used'] = _app51_fallback_used
            trace['growth_consistency']['source_semantics'] = _growth_consistency_source
            trace['growth_consistency']['chronological_sign_penalty_applied'] = not _app51_fallback_used
            trace['growth_consistency'].update({
                'raw_value': out.growth_consistency_raw,
                'unit': 'ratio',
                'range': [0.0, 1.0],
                'raw_inputs': {'rev_growths': rev_values, 'fields': used_fields},
                'raw_intermediate': {'mean': mean_val, 'cv': cv, 'cv_transformed': cv_transformed,
                                     'sign_changes': sign_changes, 'sign_penalty': sign_penalty},
                'source_fields': used_fields,
                'skipped_fields': skipped_fields,
                'skipped_reasons': [f"{f}: not eligible or missing" for f in skipped_fields],
                'calculation_id': 'growth_consistency:v52.28',
                'role': 'decision_grade',
                'anomaly_aware': True,
            })

            # APP71: explicit trace for growth_consistency_raw and
            # growth_stability. Previously these were only accessible as
            # nested fields inside trace['growth_consistency'], causing the
            # top-level entry to fall through to the 'not_calculated'
            # default at the end of compute().
            self._set_trace_entry(
                trace, 'growth_consistency_raw',
                out.growth_consistency_raw, 'ok',
                inputs=used_fields,
                formula='same formula as growth_consistency (raw, before aliasing)',
            )
            self._set_trace_entry(
                trace, 'growth_stability',
                out.growth_stability, 'ok',
                inputs=['growth_consistency_raw'],
                formula='growth_consistency_raw * 100 (0-100 scale alias)',
            )
            trace['growth_stability']['source_semantics'] = 'nominal_rev_growth_1..5'
            trace['growth_stability']['inflation_adjusted'] = False

            self._set_trace_entry(
                trace, 'real_growth_stability_score', None, 'not_calculated',
                'nominal rev_growth_1..5 series is not inflation-adjusted; real stability is calculated by RealGrowthEngine',
                inputs=used_fields,
                formula='not aliased from nominal growth_stability',
            )
            self._set_trace_entry(
                trace, 'real_growth_dispersion_score', None, 'not_calculated',
                'no inflation-adjusted real-growth dispersion series available in DerivedMetrics',
                inputs=used_fields,
                formula='not aliased from nominal growth dispersion',
            )
        else:
            out.growth_consistency = None
            out.growth_consistency_raw = None
            out.growth_stability = None
            out.real_growth_stability_score = None
            out.real_growth_dispersion_score = None
            validity = 'invalid_input_anomaly' if invalid_fields else 'missing_input'
            reason = f"invalid fields: {invalid_fields}" if invalid_fields else 'insufficient eligible periods'
            self._set_trace_entry(trace, 'growth_consistency', None, validity, reason, inputs=rev_fields)
            self._set_trace_entry(trace, 'growth_consistency_raw', None, validity, reason, inputs=rev_fields)
            self._set_trace_entry(trace, 'growth_stability', None, validity, reason, inputs=rev_fields)
            self._set_trace_entry(trace, 'real_growth_stability_score', None, validity, reason, inputs=rev_fields)
            self._set_trace_entry(trace, 'real_growth_dispersion_score', None, validity, reason, inputs=rev_fields)

        # ---------- Valuation gap ----------
        if pe is not None and pe_industry is not None and pe_industry > 0:
            rel_pe = pe / pe_industry
            out.valuation_gap = math.log(max(rel_pe, 0.001))
            self._set_trace_entry(trace, 'valuation_gap', out.valuation_gap, 'ok',
                                  inputs=['pe', 'pe_industry'],
                                  formula='log(rel_pe)')
        else:
            out.valuation_gap = None
            validity = 'invalid_input_anomaly' if (not self._is_input_valid(data, 'pe') or not self._is_input_valid(data, 'pe_industry')) else 'missing_input'
            reason = 'pe or pe_industry invalid or missing'
            self._set_trace_entry(trace, 'valuation_gap', None, validity, reason, inputs=['pe', 'pe_industry'])

        # ---------- Quality index ----------
        components = []
        weights = []
        if out.margin_quality is not None:
            components.append(out.margin_quality)
            weights.append(self.quality_margin_weight)
        if out.canonical_cash_quality is not None:
            components.append(out.canonical_cash_quality)
            weights.append(self.quality_cash_weight)
        if out.growth_consistency is not None:
            components.append(out.growth_consistency)
            weights.append(self.quality_growth_weight)
        if out.roe_real is not None and out.roe_real > 0:
            roe_quality = sigmoid(self.quality_roe_steepness * (out.roe_real - self.quality_roe_midpoint))
            components.append(roe_quality)
            weights.append(self.quality_roe_weight)

        if components and any(weights):
            out.quality_index = sum(w * v for w, v in zip(weights, components)) / sum(weights)
            self._set_trace_entry(trace, 'quality_index', out.quality_index, 'ok',
                                  inputs=['margin_quality', 'canonical_cash_quality', 'growth_consistency', 'roe_real'],
                                  formula='weighted average of components',
                                  constants={'weights': {
                                      'margin': self.quality_margin_weight,
                                      'cash': self.quality_cash_weight,
                                      'growth': self.quality_growth_weight,
                                      'roe': self.quality_roe_weight,
                                  }})
        else:
            out.quality_index = None
            self._set_trace_entry(trace, 'quality_index', None, 'missing_input',
                                  'no valid components for quality index',
                                  inputs=['margin_quality', 'canonical_cash_quality', 'growth_consistency', 'roe_real'])

        # ---------- Financial strength ----------
        if da is not None or icr is not None or cfo_rev is not None:
            strength_parts = []
            if da is not None:
                strength_parts.append(1.0 - min(1.0, da / self.financial_strength_debt_max))
            if icr is not None:
                # ICR may legitimately be zero or negative when operating
                # earnings do not cover interest. Preserve the distress signal
                # as zero financial strength; do not allow a negative ratio to
                # create a negative normalized strength component.
                strength_parts.append(max(0.0, min(1.0, icr / self.financial_strength_icr_cap)))
            if cfo_rev is not None:
                strength_parts.append(min(1.0, max(0.0, cfo_rev * self.financial_strength_cfo_mult)))
            if strength_parts:
                out.financial_strength = sum(strength_parts) / len(strength_parts)
                self._set_trace_entry(trace, 'financial_strength', out.financial_strength, 'ok',
                                      inputs=['debt_to_asset', 'interest_coverage_ratio', 'operating_cash_to_revenue'],
                                      formula='average of normalized components',
                                      constants={'debt_max': self.financial_strength_debt_max,
                                                 'icr_cap': self.financial_strength_icr_cap,
                                                 'cfo_mult': self.financial_strength_cfo_mult})
            else:
                out.financial_strength = None
                self._set_trace_entry(trace, 'financial_strength', None, 'missing_input',
                                      'no valid components for financial strength',
                                      inputs=['debt_to_asset', 'interest_coverage_ratio', 'operating_cash_to_revenue'])
        else:
            out.financial_strength = None
            validity = 'invalid_input_anomaly' if any(not self._is_input_valid(data, f) for f in ['debt_to_asset', 'interest_coverage_ratio', 'operating_cash_to_revenue']) else 'missing_input'
            reason = 'required inputs invalid or missing'
            self._set_trace_entry(trace, 'financial_strength', None, validity, reason,
                                  inputs=['debt_to_asset', 'interest_coverage_ratio', 'operating_cash_to_revenue'])

        # ---------- Free cash flow yield ----------
        p_fcf = self._safe_get_valid_value(data, 'p_fcf_company')
        if p_fcf is not None and p_fcf > 0:
            out.free_cash_flow_yield = 1.0 / p_fcf
            self._set_trace_entry(trace, 'free_cash_flow_yield', out.free_cash_flow_yield, 'ok',
                                  inputs=['p_fcf_company'], formula='1/p_fcf')
        else:
            out.free_cash_flow_yield = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'p_fcf_company') else 'missing_input'
            reason = 'p_fcf_company input is invalid or missing'
            self._set_trace_entry(trace, 'free_cash_flow_yield', None, validity, reason, inputs=['p_fcf_company'])

        # ---------- PEG relative (DBT-062 rejected definition) ----------
        # PEG requires comparable EPS growth. Revenue growth is not EPS
        # growth, so PE / revenue_growth is not a valid PEG ratio. Keep the
        # legacy field for schema compatibility, but never publish a numeric
        # value until a reliable EPS-growth input and definition are added.
        out.peg_relative = None
        self._set_trace_entry(
            trace, 'peg_relative', None, 'rejected_definition',
            'Disabled: revenue_growth_3m is not EPS growth; no comparable '
            'EPS-growth input is available for a valid PEG calculation.',
            inputs=['pe', 'revenue_growth_3m'], formula=None
        )

        # ---------- Dividend yield ----------
        dps = self._safe_get_valid_value(data, 'dps')
        price = self._safe_get_valid_value(data, 'price')
        if dps is not None and price is not None and price > 0:
            nominal_yield = dps / price
            real_yield = (1.0 + nominal_yield) / (1.0 + self.annual_inflation) - 1.0
            out.dividend_yield_nominal = nominal_yield
            out.real_dividend_yield = real_yield
            self._set_trace_entry(trace, 'dividend_yield_nominal', nominal_yield, 'ok',
                                  inputs=['dps', 'price'], formula='dps/price')
            self._set_trace_entry(trace, 'real_dividend_yield', real_yield, 'ok',
                                  inputs=['dps', 'price', 'annual_inflation'],
                                  formula='(1+nominal)/(1+inflation)-1',
                                  constants={'annual_inflation': self.annual_inflation})
        else:
            out.dividend_yield_nominal = None
            out.real_dividend_yield = None
            validity = 'invalid_input_anomaly' if (not self._is_input_valid(data, 'dps') or not self._is_input_valid(data, 'price')) else 'missing_input'
            reason = 'dps or price invalid or missing'
            self._set_trace_entry(trace, 'dividend_yield_nominal', None, validity, reason, inputs=['dps', 'price'])
            self._set_trace_entry(trace, 'real_dividend_yield', None, validity, reason, inputs=['dps', 'price'])

        # ---------- Real discount rate ----------
        if self.nominal_discount_rate is not None:
            out.real_discount_rate = (1.0 + self.nominal_discount_rate) / (1.0 + self.annual_inflation) - 1.0
            self._set_trace_entry(trace, 'real_discount_rate', out.real_discount_rate, 'ok',
                                  inputs=[], formula='(1+nominal)/(1+inflation)-1',
                                  constants={'nominal_discount_rate': self.nominal_discount_rate,
                                             'annual_inflation': self.annual_inflation})
        else:
            out.real_discount_rate = None
            self._set_trace_entry(trace, 'real_discount_rate', None, 'missing_input',
                                  'nominal_discount_rate not set', inputs=[])

        # ---------- Revenue quality index (proxy = canonical_cash_quality) ----------
        if out.canonical_cash_quality is not None:
            out.revenue_quality_index = out.canonical_cash_quality
            self._set_trace_entry(trace, 'revenue_quality_index', out.revenue_quality_index, 'ok',
                                  inputs=['operating_cash_to_revenue', 'margin_quality'],
                                  formula='canonical_cash_quality')
        else:
            out.revenue_quality_index = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'operating_cash_to_revenue') else 'missing_input'
            reason = 'canonical_cash_quality is invalid or missing'
            self._set_trace_entry(trace, 'revenue_quality_index', None, validity, reason,
                                  inputs=['operating_cash_to_revenue', 'margin_quality'])

        # ---------- Inventory health REMOVED (S-6) ----------
        # Field removed from DerivedMetrics per S-6 cleanup.
        # Historical reference: see PROJECT_LESSONS for removal rationale.

        # ---------- Fundamental strength composite ----------
        if out.quality_index is not None and out.financial_strength is not None:
            out.fundamental_strength_composite = (out.quality_index + out.financial_strength) / 2.0
            self._set_trace_entry(trace, 'fundamental_strength_composite', out.fundamental_strength_composite, 'ok',
                                  inputs=['quality_index', 'financial_strength'],
                                  formula='(quality_index + financial_strength)/2')
        elif out.quality_index is not None:
            out.fundamental_strength_composite = out.quality_index
            self._set_trace_entry(trace, 'fundamental_strength_composite', out.fundamental_strength_composite, 'ok',
                                  inputs=['quality_index'],
                                  reason='only quality_index available')
        elif out.financial_strength is not None:
            out.fundamental_strength_composite = out.financial_strength
            self._set_trace_entry(trace, 'fundamental_strength_composite', out.fundamental_strength_composite, 'ok',
                                  inputs=['financial_strength'],
                                  reason='only financial_strength available')
        else:
            out.fundamental_strength_composite = None
            self._set_trace_entry(trace, 'fundamental_strength_composite', None, 'missing_input',
                                  'both quality_index and financial_strength are missing',
                                  inputs=['quality_index', 'financial_strength'])

        # ---------- Real ROA ----------
        if roa is not None:
            out.real_roa = (1.0 + roa) / (1.0 + self.annual_inflation) - 1.0
            self._set_trace_entry(trace, 'real_roa', out.real_roa, 'ok',
                                  inputs=['roa'], formula='(1+roa)/(1+inflation)-1',
                                  constants={'annual_inflation': self.annual_inflation})
        else:
            out.real_roa = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'roa') else 'missing_input'
            reason = 'roa input is invalid or missing'
            self._set_trace_entry(trace, 'real_roa', None, validity, reason, inputs=['roa'])

        # ---------- Real revenue growth (12m annualized, backward compat) ----------
        # FIX (Patch A): use nominal value, not effective_scoring_input (log1p(real))
        rev_growth_9m = self._get_nominal_value(data, 'revenue_growth_9m')
        if rev_growth_9m is not None and rev_growth_9m > -1:
            try:
                annualized_nominal = (1.0 + rev_growth_9m) ** (12.0 / 9.0) - 1.0
            except (OverflowError, ValueError):
                annualized_nominal = None
            if annualized_nominal is not None:
                out.real_revenue_growth = (1.0 + annualized_nominal) / (1.0 + self.annual_inflation) - 1.0
                self._set_trace_entry(trace, 'real_revenue_growth', out.real_revenue_growth, 'ok',
                                      inputs=['revenue_growth_9m'],
                                      formula='((1+nominal_9m)^(12/9)-1) adjusted for annual inflation',
                                      constants={'annual_inflation': self.annual_inflation,
                                                 'annualized_nominal': annualized_nominal})
            else:
                out.real_revenue_growth = None
                self._set_trace_entry(trace, 'real_revenue_growth', None, 'calculation_error',
                                      'annualization calculation error', inputs=['revenue_growth_9m'])
        else:
            out.real_revenue_growth = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'revenue_growth_9m') else 'missing_input'
            reason = 'revenue_growth_9m input is invalid or missing'
            self._set_trace_entry(trace, 'real_revenue_growth', None, validity, reason, inputs=['revenue_growth_9m'])

        # ---------- ✅ F‑34: Real revenue growth 3m (period-aware) ----------
        # FIX (Patch A): use nominal value, not effective_scoring_input
        rev_growth_3m = self._get_nominal_value(data, 'revenue_growth_3m')
        if rev_growth_3m is not None and rev_growth_3m > -1:
            period_infl_3m = self._compute_period_inflation(3)
            try:
                out.real_revenue_growth_3m = (1.0 + rev_growth_3m) / (1.0 + period_infl_3m) - 1.0
                self._set_trace_entry(trace, 'real_revenue_growth_3m', out.real_revenue_growth_3m, 'ok',
                                      inputs=['revenue_growth_3m'],
                                      formula='(1+nominal_3m)/(1+period_inflation_3m)-1',
                                      constants={'period_inflation_3m': period_infl_3m,
                                                 'monthly_inflation': self.monthly_inflation,
                                                 'annual_inflation': self.annual_inflation})
            except (OverflowError, ValueError, ZeroDivisionError):
                out.real_revenue_growth_3m = None
                self._set_trace_entry(trace, 'real_revenue_growth_3m', None, 'calculation_error',
                                      'period-aware 3m adjustment failed', inputs=['revenue_growth_3m'])
        else:
            out.real_revenue_growth_3m = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'revenue_growth_3m') else 'missing_input'
            reason = 'revenue_growth_3m input is invalid or missing'
            self._set_trace_entry(trace, 'real_revenue_growth_3m', None, validity, reason,
                                  inputs=['revenue_growth_3m'])

        # ---------- ✅ F‑34: Real revenue growth 9m (period-aware) ----------
        if rev_growth_9m is not None and rev_growth_9m > -1:
            period_infl_9m = self._compute_period_inflation(9)
            try:
                out.real_revenue_growth_9m = (1.0 + rev_growth_9m) / (1.0 + period_infl_9m) - 1.0
                self._set_trace_entry(trace, 'real_revenue_growth_9m', out.real_revenue_growth_9m, 'ok',
                                      inputs=['revenue_growth_9m'],
                                      formula='(1+nominal_9m)/(1+period_inflation_9m)-1',
                                      constants={'period_inflation_9m': period_infl_9m,
                                                 'monthly_inflation': self.monthly_inflation,
                                                 'annual_inflation': self.annual_inflation})
            except (OverflowError, ValueError, ZeroDivisionError):
                out.real_revenue_growth_9m = None
                self._set_trace_entry(trace, 'real_revenue_growth_9m', None, 'calculation_error',
                                      'period-aware 9m adjustment failed', inputs=['revenue_growth_9m'])
        else:
            out.real_revenue_growth_9m = None
            validity = 'invalid_input_anomaly' if not self._is_input_valid(data, 'revenue_growth_9m') else 'missing_input'
            reason = 'revenue_growth_9m input is invalid or missing'
            self._set_trace_entry(trace, 'real_revenue_growth_9m', None, validity, reason,
                                  inputs=['revenue_growth_9m'])

        # ---------- Expectation risk ----------
        risk_signals = []
        available_risk_signals = []
        if out.valuation_gap is not None:
            available_risk_signals.append('valuation_gap')
            risk_signals.append(1 if out.valuation_gap > 0.3 else 0)
        if out.roe_real is not None:
            available_risk_signals.append('roe_real')
            risk_signals.append(1 if out.roe_real < 0 else 0)
        momentum_12m = self._get_nominal_value(data, 'momentum_12m')
        if momentum_12m is not None:
            available_risk_signals.append('momentum_12m')
            risk_signals.append(1 if momentum_12m > 1.0 else 0)
        if out.debt_pressure is not None:
            available_risk_signals.append('debt_pressure')
            risk_signals.append(1 if out.debt_pressure > 5.0 else 0)

        if len(risk_signals) >= 2:
            out.expectation_risk = sum(risk_signals) / len(risk_signals)
            if out.expectation_risk < 0.25:
                out.expectation_risk_level = 'low'
            elif out.expectation_risk < 0.5:
                out.expectation_risk_level = 'moderate'
            elif out.expectation_risk < 0.75:
                out.expectation_risk_level = 'high'
            else:
                out.expectation_risk_level = 'critical'
            self._set_trace_entry(trace, 'expectation_risk', out.expectation_risk, 'ok',
                                  inputs=available_risk_signals,
                                  formula='fraction of positive risk signals',
                                  constants={'thresholds': {'low': 0.25, 'moderate': 0.5, 'high': 0.75}})
            trace['expectation_risk'].update({
                'level': out.expectation_risk_level,
                'signals': available_risk_signals,
                'signal_values': risk_signals,
            })

            # APP71: explicit trace for expectation_risk_level.
            self._set_trace_entry(
                trace, 'expectation_risk_level',
                out.expectation_risk_level, 'ok',
                inputs=['expectation_risk'],
                formula='categorical mapping of expectation_risk '
                        '(low <0.25, moderate <0.5, high <0.75, critical >=0.75)',
            )
        else:
            out.expectation_risk = None
            out.expectation_risk_level = None
            self._set_trace_entry(trace, 'expectation_risk', None, 'missing_input',
                                  'insufficient risk signals', inputs=['valuation_gap', 'roe_real', 'momentum_12m', 'debt_pressure'])

        # اطمینان از وجود کلیدهای trace برای تمام متریک‌ها
        metric_names = [
            'roe_real', 'canonical_cash_quality', 'relative_pe', 'payout_quality',
            'leverage_adjusted_roe', 'intrinsic_growth', 'debt_pressure',
            'earnings_yield', 'roe_to_pe', 'margin_quality', 'growth_consistency',
            'growth_consistency_raw', 'growth_stability', 'cash_conversion',
            'leverage_risk', 'valuation_gap', 'quality_index', 'financial_strength',
            'real_discount_rate', 'free_cash_flow_yield', 'peg_relative',
            'real_dividend_yield', 'dividend_yield_nominal', 'margin_stability',
            'revenue_quality_index', 'fundamental_strength_composite',
            'real_roa', 'real_revenue_growth',
            'expectation_risk', 'expectation_risk_level',
            # ✅ F‑10
            'real_growth_stability_score', 'real_growth_dispersion_score',
            # ✅ F‑34
            'real_revenue_growth_3m', 'real_revenue_growth_9m',
        ]
        for name in metric_names:
            if name not in trace:
                trace[name] = {
                    'metric_id': name,
                    'value': getattr(out, name, None),
                    'validity': 'not_calculated',
                    'reason': 'metric not calculated in this version',
                    'inputs': [],
                    'formula': None,
                    'constants': {},
                    'output': None,
                    'source_location': "derived_metrics.py::MetricsCalculator.compute",
                }

        out._trace = trace
        out._trend_state = self._compute_trend_state(data, out, trace)

        return out

    def _compute_trend_state(self, data: NormalizedStockData, out: DerivedMetrics, trace: Dict[str, Any]) -> Dict[str, Any]:
        """محاسبهٔ سیگنال‌های روند (Trend State) — diagnostic."""
        # ✅ PATCH-27 (BUG-007): diagnostic-only. Most signals None
        # because *_prev fields are not yet in BaseStockData schema.
        # app21 (2026-11-03): detect *_prev availability at entry.
        # Status is attached to `out` (NOT to trend dict) so pipeline's
        # _register_trend_signals, which iterates trend.items(), is not
        # polluted by non-signal keys.
        _prev_candidates = [
            'momentum_1m_prev', 'debt_to_asset_prev', 'pe_prev',
            'roe_prev', 'dps_prev', 'operating_cash_to_revenue_prev',
            'net_margin_ttm_prev', 'ttm_operating_margin_prev',
            'gross_margin_ttm_prev',
        ]
        _has_any_prev = any(
            getattr(data, f, None) is not None for f in _prev_candidates
        )
        trend = {}

        momentum_1m = self._safe_get_valid_value(data, 'momentum_1m')
        momentum_1m_prev = self._safe_get_valid_value(data, 'momentum_1m_prev')
        if momentum_1m is not None and momentum_1m_prev is not None:
            trend['momentum_persistence_2m_weak'] = (momentum_1m < 40.0 and momentum_1m_prev < 40.0)
            trend['momentum_persistence_2m_strong'] = (momentum_1m >= 65.0 and momentum_1m_prev >= 65.0)
            trend['momentum_regime_break'] = (momentum_1m_prev >= 65.0 and momentum_1m < 40.0)
            delta = momentum_1m - momentum_1m_prev
            if delta > 10.0:
                trend['momentum_trend'] = 'improving'
            elif delta < -10.0:
                trend['momentum_trend'] = 'deteriorating'
            else:
                trend['momentum_trend'] = 'stable'
        else:
            trend['momentum_persistence_2m_weak'] = None
            trend['momentum_persistence_2m_strong'] = None
            trend['momentum_regime_break'] = None
            trend['momentum_trend'] = None

        rev_growth_3m = self._safe_get_valid_value(data, 'revenue_growth_3m')
        rev_growth_1m = self._safe_get_valid_value(data, 'revenue_growth_1m')
        sales_vol_growth_avg = self._get_average_vol_growth(data)
        margin_trend = self._get_margin_trend(data)
        real_rev_growth = out.real_revenue_growth
        rev_growth_9m = self._get_nominal_value(data, 'revenue_growth_9m')

        if rev_growth_3m is not None and sales_vol_growth_avg is not None:
            trend['revenue_volume_confirmed'] = (rev_growth_3m > 0.0 and sales_vol_growth_avg > 0.0)
        else:
            trend['revenue_volume_confirmed'] = None

        if rev_growth_3m is not None and margin_trend is not None:
            trend['revenue_margin_divergence'] = (rev_growth_3m > 0.0 and margin_trend < 0.0)
        else:
            trend['revenue_margin_divergence'] = None

        # ✅ F‑34: استفاده از period-aware 9m
        real_rev_growth_for_trend = out.real_revenue_growth_9m if out.real_revenue_growth_9m is not None else real_rev_growth
        # R-7b: None when input missing (was: False, misleading)
        if real_rev_growth_for_trend is not None:
            trend['real_revenue_growth_positive'] = (real_rev_growth_for_trend > 0.0)
        else:
            trend['real_revenue_growth_positive'] = None

        if rev_growth_9m is not None and real_rev_growth_for_trend is not None:
            trend['nominal_growth_real_decline'] = (rev_growth_9m > 0.0 and real_rev_growth_for_trend < 0.0)
        else:
            trend['nominal_growth_real_decline'] = None

        cfo_rev = self._safe_get_valid_value(data, 'operating_cash_to_revenue')
        cfo_rev_prev = self._safe_get_valid_value(data, 'operating_cash_to_revenue_prev')
        if cfo_rev is not None and cfo_rev_prev is not None:
            delta_cfo = cfo_rev - cfo_rev_prev
            if delta_cfo > 0.01:
                trend['cashflow_trend'] = 'improving'
            elif delta_cfo < -0.01:
                trend['cashflow_trend'] = 'deteriorating'
            else:
                trend['cashflow_trend'] = 'stable'
        else:
            trend['cashflow_trend'] = None

        da = self._safe_get_valid_value(data, 'debt_to_asset')
        da_prev = self._safe_get_valid_value(data, 'debt_to_asset_prev')
        if da is not None and da_prev is not None:
            delta_da = da - da_prev
            if delta_da < -0.02:
                trend['debt_trend'] = 'improving'
            elif delta_da > 0.02:
                trend['debt_trend'] = 'deteriorating'
            else:
                trend['debt_trend'] = 'stable'
        else:
            trend['debt_trend'] = None

        margin_stability = out.margin_stability
        # R-7b: None when input missing (was: False, misleading)
        if margin_stability is not None:
            trend['margin_stability_low'] = (margin_stability < 0.5)
        else:
            trend['margin_stability_low'] = None

        trend['inventory_trend'] = None

        pe = self._safe_get_valid_value(data, 'pe')
        pe_prev = self._safe_get_valid_value(data, 'pe_prev')
        roe_val = self._safe_get_valid_value(data, 'roe')
        roe_prev = self._safe_get_valid_value(data, 'roe_prev')
        if pe is not None and pe_prev is not None and roe_val is not None and roe_prev is not None:
            trend['valuation_compression'] = (pe < pe_prev and roe_val >= roe_prev)
            trend['valuation_expansion'] = (pe > pe_prev and roe_val <= roe_prev)
        else:
            trend['valuation_compression'] = None
            trend['valuation_expansion'] = None

        if roe_val is not None and roe_prev is not None:
            delta_roe = roe_val - roe_prev
            if delta_roe > 0.02:
                trend['roe_trend'] = 'improving'
            elif delta_roe < -0.02:
                trend['roe_trend'] = 'deteriorating'
            else:
                trend['roe_trend'] = 'stable'
        else:
            trend['roe_trend'] = None

        dps = self._safe_get_valid_value(data, 'dps')
        dps_prev = self._safe_get_valid_value(data, 'dps_prev')
        payout_ratio = self._safe_get_valid_value(data, 'payout_ratio')
        if dps is not None and dps_prev is not None:
            if payout_ratio is not None:
                trend['dividend_growth_stability'] = (dps > dps_prev and payout_ratio <= 0.80)
            else:
                trend['dividend_growth_stability'] = (dps > dps_prev)
            trend['dividend_decline_trend'] = (dps < dps_prev - 0.01)
        else:
            trend['dividend_growth_stability'] = None
            trend['dividend_decline_trend'] = None

        # R-7: emit diagnostic when all signals are None. This is
        # expected for current schema — *_prev fields are not yet
        # defined in BaseStockData (see PATCH-27).
        _total_signals = len(trend)
        _none_count = sum(1 for v in trend.values() if v is None)
        if _total_signals > 0 and _none_count == _total_signals:
            logger.warning(
                "trend_state: all %d signal(s) are None. "
                "*_prev fields are not yet defined in BaseStockData "
                "(see PATCH-27). This is expected for current schema.",
                _total_signals,
            )

        # app21 (2026-11-03): explicit status on `out` so consumers
        # can distinguish "computed, all None" from "no schema".
        # Attached to `out` (NOT to trend) to avoid polluting the
        # signal dict consumed by _register_trend_signals.
        if not _has_any_prev:
            try:
                out._trend_state_status = 'no_prev_fields'
                out._trend_state_note = (
                    'BaseStockData provides none of the *_prev fields; '
                    'all trend signals are None (PATCH-27).'
                )
            except Exception:
                pass
        else:
            try:
                out._trend_state_status = 'computed'
            except Exception:
                pass

        return trend

    def _get_average_vol_growth(self, data: NormalizedStockData) -> Optional[float]:
        vals = []
        for i in range(1, 6):
            field_name = f'sales_vol_growth_{i}'
            if self._is_input_valid(data, field_name):
                v, _ = self._get_effective_value(data, field_name)
                if v is not None:
                    vals.append(v)
        if vals:
            return float(np.mean(vals))
        return None

    def _get_margin_trend(self, data: NormalizedStockData) -> Optional[float]:
        margin_current = None
        margin_prev = None
        for field, prev_field in [
            ('net_margin_ttm', 'net_margin_ttm_prev'),
            ('ttm_operating_margin', 'ttm_operating_margin_prev'),
            ('gross_margin_ttm', 'gross_margin_ttm_prev')
        ]:
            if self._is_input_valid(data, field) and self._is_input_valid(data, prev_field):
                cur, _ = self._get_effective_value(data, field)
                prev, _ = self._get_effective_value(data, prev_field)
                if cur is not None and prev is not None:
                    margin_current = cur
                    margin_prev = prev
                    break
        if margin_current is not None and margin_prev is not None:
            return margin_current - margin_prev
        return None