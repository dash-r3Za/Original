# analyzers.py (v52.34-R5.13.1 – PATCH-01: Momentum Double Log Fix + PATCH-03: Growth log/raw mixing + FH signature + F-13a: gate semantics)
"""
تحلیل‌گرهای ماژول‌های FIS – نسخه ۵۲.۳۰-R5.10.0

اصلاحات این نسخه (v52.30-R5.10.0 – Consolidated Fixes):
- PATCH-01: رفع Double Log Transform در MomentumAnalyzer
- PATCH-03a: رفع mixing log/raw در GrowthAnalyzer (rev3/rev9)
- PATCH-03b: رفع mixing log/raw در GrowthAnalyzer (vol/prod)
- PATCH-03c: اصلاح ترتیب پارامترهای FinancialHealthAnalyzer.analyze
  → امضای جدید: analyze(data, derived=None, data_trust=50.0)

اصلاحات نسخه قبلی (v52.29-R5.9.16):
"""


# ✅ F‑26: نسخه خود این فایل برای build_module_versions()
MODULE_VERSION = "v52.39-R5.18-B2.10-GROWTH-QUALITY-SEPARATION"  # app4: P2-01 anomaly rejection
import numpy as np
import math
import logging
from typing import Dict, Any, List, Optional, Tuple
from core_base import (
    pearsonr,
    trim_mean,
    ConfigManager,
    NormalizedStockData,
    get_roe_nominal_safe,
    WarningType,
    is_field_eligible,
    get_eligible_value,
)
from derived_metrics import DerivedMetrics, MetricsCalculator, clamp
from score_engine import ScoreEngine, ScoreDirection
from utils import safe_value as _safe_value, get_config_value as _cfg
from threshold_manager import ThresholdManager
from runtime_evidence_collector import get_runtime_collector
from real_growth_engine import RealGrowthEngine, RealGrowthOutput
from growth_quality_engine import GrowthQualityEngine, GrowthQualityOutput
from fallback_contract import FallbackContract, create_fallback, record_fallback, format_fallback_for_audit

logger = logging.getLogger(__name__)


DRIVER_LABELS = {
    'pe': 'ارزش‌گذاری بر مبنای P/E',
    'pb': 'ارزش‌گذاری نسبت به ارزش دفتری',
    'ps_ratio': 'ارزش‌گذاری بر مبنای فروش',
    'ev_ebit': 'ارزش‌گذاری بر مبنای EV/EBIT',
    'p_fcf_company': 'ارزش‌گذاری بر مبنای جریان نقد آزاد',
    'valuation_gap': 'شکاف ارزش‌گذاری',
    'roe': 'بازده حقوق صاحبان سهام (ROE)',
    'roa': 'بازده دارایی‌ها (ROA)',
    'margin_composite': 'حاشیه سود ترکیبی',
    'cash_quality': 'کیفیت جریان نقد (canonical)',
    'debt_asset': 'نسبت بدهی به دارایی',
    'debt_equity': 'نسبت بدهی به حقوق صاحبان',
    'icr': 'پوشش هزینه بهره',
    'rev1': 'رشد فروش ۱ ماهه',
    'rev3': 'رشد فروش ۳ ماهه',
    'rev9': 'رشد فروش ۹ ماهه',
    'vol': 'رشد حجم فروش',
    'prod': 'رشد تولید',
    'quality': 'کیفیت رشد',
    'negative_growth_penalty': 'جریمه رشد منفی',
    'sustainability_factor': 'عامل پایداری مومنتوم',
    'momentum_1m': 'مومنتوم ۱ ماهه',
    'momentum_3m': 'مومنتوم ۳ ماهه',
    'momentum_6m': 'مومنتوم ۶ ماهه',
    'momentum_12m': 'مومنتوم ۱۲ ماهه',
}


def _translate_key(key: str) -> str:
    return DRIVER_LABELS.get(key, key)


# ======================================================================
# BaseAnalyzer
# ======================================================================
class BaseAnalyzer:
    def __init__(self, config: ConfigManager, weights: dict):
        self.config = config
        self.weights = weights
        self.score_engine = None
        self.data_trust_policy = _cfg(config, 'analyzers', 'data_trust_policy', default='moderate')
        self.use_coverage_reliability = _cfg(config, 'analyzers', 'use_coverage_reliability', default=True)

        self.degraded_reliability_factor = _cfg(
            config, 'analyzers', 'degraded_reliability_factor', default=0.5
        )

    @staticmethod
    def _safe_value(val: float, default: float = 0.0) -> float:
        return _safe_value(val, default)

    def _get_field_reliability(self, data: NormalizedStockData, field_name: str) -> float:
        if hasattr(data, '_lineage') and field_name in data._lineage:
            lin = data._lineage[field_name]
            base_reliability = lin.reliability
            status = getattr(lin, 'data_status', 'VALID')
            if status == 'DEGRADED':
                return max(0.3, base_reliability * self.degraded_reliability_factor)
            return base_reliability
        # R-1: explicit diagnostic. Previously silent 0.5 fallback hid
        # schema drift when a new field was added but lineage was not set.
        logger.debug(
            "_get_field_reliability: field %r not in _lineage for %s; "
            "returning fallback 0.5",
            field_name,
            getattr(data, 'symbol', '?'),
        )
        return 0.5

    @staticmethod
    def _get_field_data_status(data: NormalizedStockData, field_name: str) -> str:
        if hasattr(data, '_lineage') and field_name in data._lineage:
            return getattr(data._lineage[field_name], 'data_status', 'VALID')
        return 'UNKNOWN'

    # UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
    @staticmethod
    def _get_field_decision_eligibility(data: NormalizedStockData, field_name: str) -> str:
        if hasattr(data, '_lineage') and field_name in data._lineage:
            return getattr(data._lineage[field_name], 'decision_eligibility', 'free')
        return 'unknown'

    @staticmethod
    def _is_metric_usable(data: NormalizedStockData, field_name: str) -> bool:
        lineage = getattr(data, '_lineage', {}).get(field_name)
        if lineage is not None:
            status = getattr(lineage, 'data_status', 'VALID')
            eligibility = getattr(lineage, 'decision_eligibility', 'free')
            scoring_eligibility = getattr(lineage, 'scoring_eligibility', True)

            # P2-01 FIX: explicitly reject anomaly statuses even
            # when scoring_eligibility is True. Prior code could
            # return True for INVALID_ANOMALY / EXCLUDED_ANOMALY if
            # scoring_eligibility was accidentally True (legacy data
            # path or future change in eligibility rules). This
            # brings the analyzer contract into agreement with
            # core_base.is_input_eligible.
            if status in ('INVALID_ANOMALY', 'EXCLUDED_ANOMALY'):
                return False

            if status == 'VALID' and scoring_eligibility and eligibility != 'blocked':
                return True

            if status in ('CENSORED', 'BLOCKED') or eligibility == 'blocked':
                return False
            if not scoring_eligibility:
                return False
            return True

        return getattr(data, field_name, None) is not None

    # UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
    @staticmethod
    def _get_usable_value(data: NormalizedStockData, field_name: str, default=None):
        if BaseAnalyzer._is_metric_usable(data, field_name):
            return getattr(data, field_name, None)
        return default

    @staticmethod
    def _get_scoring_input(data: NormalizedStockData, field_name: str, default=None):
        # ✅ بررسی usability قبل از هر خواندنی
        if not BaseAnalyzer._is_metric_usable(data, field_name):
            return default
        lineage = getattr(data, '_lineage', {}).get(field_name)
        if lineage and getattr(lineage, 'effective_scoring_input', None) is not None:
            return lineage.effective_scoring_input
        return getattr(data, field_name, default)

    # UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
    @staticmethod
    def _field_has_anomaly(data: NormalizedStockData, field_name: str, min_severity: str = 'moderate') -> bool:
        lineage = getattr(data, '_lineage', {}).get(field_name)
        if not lineage or not getattr(lineage, 'anomaly_detected', False):
            return False
        severity = getattr(lineage, 'anomaly_severity', '')
        severity_order = {'moderate': 1, 'high': 2, 'extreme': 3}
        return severity_order.get(severity, 0) >= severity_order.get(min_severity, 1)

    def _neutral_score(self, coverage: float) -> float:
        return 50.0

    def _compute_effective_coverage(self, components: dict, total_original: float) -> float:
        if total_original == 0:
            return 0.0
        effective_weight_sum = 0.0
        for comp_key, comp in components.items():
            if comp_key.startswith('_'):
                continue
            if comp.get('_diagnostic_only', False):
                continue
            w = comp.get('original_weight', 0.0)
            if self.use_coverage_reliability:
                rel = comp.get('reliability', 1.0)
                effective_weight_sum += w * rel
            else:
                effective_weight_sum += w
        return min(1.0, effective_weight_sum / total_original)

    def _normalize_weights(self, components: dict) -> Tuple[dict, float]:
        total_effective = 0.0
        for comp in components.values():
            if isinstance(comp, dict) and not comp.get('_diagnostic_only', False):
                original_weight = comp.get('original_weight', 0.0)
                reliability = comp.get('reliability', 1.0)
                if self.use_coverage_reliability:
                    comp['effective_weight'] = original_weight * reliability
                else:
                    comp['effective_weight'] = original_weight
                # ✅ E-1: weight derivation audit trail.
                # Records the full path original → after_reliability → effective
                # → normalized. Consumers (audit, AI report) can verify that
                # effective_weight = original * reliability and that
                # normalized = effective / sum_effective without recomputation.
                comp['weight_trace'] = {
                    'original': original_weight,
                    'reliability_factor': reliability,
                    'after_reliability': original_weight * reliability,
                    'dedup_factor': comp.get('dedup_factor', 1.0),
                    'effective': comp['effective_weight'],
                    'normalized': None,  # filled in second pass
                }
                total_effective += comp['effective_weight']

        if total_effective > 0:
            scale = 1.0 / total_effective
            for comp in components.values():
                if isinstance(comp, dict) and not comp.get('_diagnostic_only', False):
                    comp['normalized_weight'] = comp.get('effective_weight', 0.0) * scale
                    comp['weight'] = comp['normalized_weight']
                    if 'weight_trace' in comp:
                        comp['weight_trace']['normalized'] = comp['normalized_weight']
        else:
            for comp in components.values():
                if isinstance(comp, dict) and not comp.get('_diagnostic_only', False):
                    comp['normalized_weight'] = 0.0
                    comp['effective_weight'] = 0.0
                    if 'weight_trace' in comp:
                        comp['weight_trace']['normalized'] = 0.0
        return components, total_effective

    def _compute_raw_score(self, components: dict) -> Optional[float]:
        total = 0.0
        has_weighted_component = False
        for key, v in components.items():
            if key.startswith('_'):
                continue
            weight = v.get('normalized_weight', 0.0)
            if weight > 0:
                has_weighted_component = True
                total += v['score'] * weight
        if not has_weighted_component:
            return None
        return total

    def _finalize_score(self, raw_score: Optional[float], coverage: float) -> float:
        if raw_score is None:
            return 50.0
        return raw_score * coverage + self._neutral_score(coverage) * (1.0 - coverage)

    def _build_contribution(self, contributions_raw: dict, components: dict) -> dict:
        contribution = {}
        for key, raw_scr in contributions_raw.items():
            if key in components and components[key].get('normalized_weight', 0.0) > 0:
                w = components[key]['normalized_weight']
                contribution[key] = round(raw_scr * w - 50.0 * w, 2)
        return contribution

    @staticmethod
    def _classify_root_cause(field: str, data: NormalizedStockData = None) -> str:
        if data is not None and hasattr(data, '_lineage') and field in data._lineage:
            lineage = data._lineage[field]
            if lineage.data_status in ('BLOCKED', 'CENSORED', 'DEGRADED'):
                return "data_issue"
            if lineage.reliability < 0.7:
                return "data_issue"
        structural_fields = {'debt_asset', 'debt_equity', 'roe', 'roa'}
        if field in structural_fields:
            return "structural_issue"
        if field in {'pe', 'ev_ebit', 'pb', 'ps_ratio', 'p_fcf_company', 'valuation_gap'}:
            return "valuation_pressure"
        return "direct_driver"

    def _build_diagnostic(self, contributions: dict, coverage: float,
                          missing_fields: List[str], module_name: str,
                          confidence: float = None, data: NormalizedStockData = None,
                          data_conditions: List[str] = None,
                          extra_notes: List[str] = None) -> dict:
        pos = {k: v for k, v in contributions.items() if v > 1.0}
        neg = {k: v for k, v in contributions.items() if v < -1.0}
        strengths = sorted(pos.items(), key=lambda x: -x[1])[:3]
        weaknesses = sorted(neg.items(), key=lambda x: x[1])[:3]

        if extra_notes is None:
            extra_notes = []

        # ✅ افزودن یادداشت برای فیلدهای حذف‌شده با anomaly
        if data is not None:
            anomaly_fields = ['roe', 'roa', 'cash_quality', 'margin_composite']
            for f in anomaly_fields:
                lineage = getattr(data, '_lineage', {}).get(f)
                if lineage and lineage.data_status in ("EXCLUDED_ANOMALY", "INVALID_ANOMALY"):
                    extra_notes.append(f"Field {f} excluded due to anomaly status {lineage.data_status}")

        warnings = []
        if coverage < 0.5:
            warnings.append(f"پوشش داده‌ها تنها {coverage*100:.0f}٪ است — تحلیل با احتیاط تفسیر شود.")
        if data_conditions:
            warnings.append("شرایط داده‌ای غیرعادی: " + ", ".join(data_conditions))
        if extra_notes:
            warnings.extend(extra_notes)
        if confidence is None:
            confidence = min(1.0, coverage * 1.2)

        root_cause = None
        if neg:
            worst_field, worst_val = min(neg.items(), key=lambda x: x[1])
            root_cause = {
                'field': worst_field,
                'impact': worst_val,
                'type': self._classify_root_cause(worst_field, data)
            }

        strengths_text = []
        weaknesses_text = []
        for field, val in strengths:
            label = _translate_key(field)
            strengths_text.append(f"{label} ({val:+.1f} امتیاز) عامل تقویت‌کننده است.")
        for field, val in weaknesses:
            label = _translate_key(field)
            weaknesses_text.append(f"{label} ({val:+.1f} امتیاز) عامل تضعیف‌کننده است.")

        return {
            'strengths': [{'field': _translate_key(k), 'impact': v} for k, v in strengths],
            'weaknesses': [{'field': _translate_key(k), 'impact': v} for k, v in weaknesses],
            'warnings': warnings,
            'missing_fields': missing_fields,
            'data_conditions': data_conditions or [],
            'confidence': round(confidence, 2),
            'root_cause': root_cause,
            'dominant_reason': module_name,
            'explainable': {
                'strengths_text': strengths_text,
                'weaknesses_text': weaknesses_text,
            }
        }

    # ✅ NEW: متد حذف درایورهای تکراری
    @staticmethod
    def _deduplicate_drivers(drivers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        حذف درایورهای تکراری بر اساس نام فیلد (field) با اولویت دادن به مقادیر غیرصفر و شدت بیشتر.
        """
        unique = {}
        for d in drivers:
            field = d.get('field')
            if field is None:
                continue
            if field not in unique:
                unique[field] = d
            else:
                existing = unique[field]
                # اولویت: تأثیر بزرگ‌تر (abs(impact))
                if abs(d.get('impact', 0)) > abs(existing.get('impact', 0)):
                    unique[field] = d
        return list(unique.values())

    def _compute_module_confidence(self, data: NormalizedStockData, field_names: List[str],
                                   missing_fields: List[str], coverage: float,
                                   all_optional: List[str] = None) -> float:
        if not field_names:
            return coverage * 0.5
        present_count = len([f for f in field_names if f not in missing_fields])
        consistency_factor = present_count / len(field_names) if field_names else 1.0
        return round(coverage * consistency_factor, 2)

    def _build_calibration_detail(self, components: dict, contributions_raw: dict, extra: dict = None) -> dict:
        detail = {}
        for key, raw_score in contributions_raw.items():
            comp = components.get(key, {})
            if comp.get('normalized_weight', 0.0) > 0:
                detail[key] = {
                    'raw_score': round(raw_score, 2),
                    'original_weight': comp.get('original_weight', 0),
                    'reliability': comp.get('reliability', 1.0),
                    'effective_weight': comp.get('effective_weight', 0),
                    'normalized_weight': comp.get('normalized_weight', 0),
                    'contribution': round(raw_score * comp.get('normalized_weight', 0) - 50.0 * comp.get('normalized_weight', 0), 2)
                }
        if extra:
            detail.update(extra)
        return detail


# ======================================================================
# ValuationAnalyzer
# ======================================================================
class ValuationAnalyzer(BaseAnalyzer):
    def __init__(self, annual_inflation=0.0,
                 threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()
        raw_weights = _cfg(self.config, 'weights', 'valuation_original_weights', default={
            'pe': 0.27, 'pb': 0.22, 'ps_ratio': 0.13, 'ev_ebit': 0.18,
            'p_fcf_company': 0.10, 'valuation_gap': 0.10
        })
        weights = {
            'pe': raw_weights.get('pe', 0.27),
            'pb': raw_weights.get('pb', 0.22),
            'ps_ratio': raw_weights.get('ps_ratio', raw_weights.get('ps', 0.13)),
            'ev_ebit': raw_weights.get('ev_ebit', 0.18),
            'p_fcf_company': raw_weights.get('p_fcf_company', raw_weights.get('p_fcf', 0.10)),
            'valuation_gap': raw_weights.get('valuation_gap', 0.10),
        }
        total = sum(weights.values())
        if total > 0:
            weights = {k: v / total for k, v in weights.items()}
        super().__init__(self.config, weights)
        self.annual_inflation = annual_inflation
        self.mid_pe_base = _cfg(self.config, 'valuation', 'pe_midpoint_base', default=5)
        self.mid_pe_infl_factor = _cfg(self.config, 'valuation', 'pe_midpoint_inflation_factor', default=3)

        self.pe_abs_steep = _cfg(self.config, 'valuation', 'pe_abs_steepness', default=-1.0)
        self.pe_rel_steep = _cfg(self.config, 'valuation', 'pe_rel_steepness', default=-5.0)

        self.pb_mid = _cfg(self.config, 'valuation', 'pb_roe_ratio_midpoint', default=8)
        self.pb_steep = _cfg(self.config, 'valuation', 'pb_roe_ratio_steepness', default=-0.8)
        self.pe_negative_threshold = self.tm.get_value("THR_VAL_PE_NEGATIVE", default=0.0)
        self.roe_negative_threshold = self.tm.get_value("THR_VAL_ROE_NEGATIVE", default=0.0)
        self.roe_low_threshold = self.tm.get_value("THR_VAL_ROE_LOW", default=0.05)
        self.pb_roe_high_threshold = self.tm.get_value("THR_VAL_PB_ROE_HIGH", default=1.5)
        self.pb_roe_high_cap = _cfg(self.config, 'valuation', 'pb_roe_high_cap', default=40)
        self.ps_mid = _cfg(self.config, 'valuation', 'ps_ratio_midpoint', default=3)
        self.ps_steep = _cfg(self.config, 'valuation', 'ps_ratio_steepness', default=-0.8)
        self.ev_mid = _cfg(self.config, 'valuation', 'ev_ebit_midpoint', default=10)
        self.ev_steep = _cfg(self.config, 'valuation', 'ev_ebit_steepness', default=-0.6)
        self.p_fcf_mid = 35.0
        self.p_fcf_steep = _cfg(self.config, 'valuation', 'p_fcf_steepness', default=-0.08)
        self.pe_missing_default = _cfg(self.config, 'valuation', 'pe_missing_default', default=15)
        self.pb_default = _cfg(self.config, 'valuation', 'pb_default', default=10)
        self.ev_default = _cfg(self.config, 'valuation', 'ev_default', default=10)
        self.safe_roe_floor = _cfg(self.config, 'valuation', 'safe_roe_floor', default=0.02)
        self.pb_roe_ratio_cap = _cfg(self.config, 'valuation', 'pb_roe_ratio_cap', default=50)
        self.pb_negative_roe_mid = _cfg(self.config, 'valuation', 'pb_negative_roe_mid', default=1.5)
        self.pb_negative_roe_steep = _cfg(self.config, 'valuation', 'pb_negative_roe_steep', default=-1.0)
        self.pb_negative_roe_cap = _cfg(self.config, 'valuation', 'pb_negative_roe_cap', default=25)

    def _record_threshold(self, threshold_id, observed_value, evaluated, triggered,
                          effect_executed=False, effect_value=None, effect_id=None,
                          source_location=""):
        if self.runtime_collector:
            self.runtime_collector.observe_threshold(
                threshold_id=threshold_id,
                evaluated=evaluated,
                triggered=triggered,
                effect_executed=effect_executed,
                observed_value=observed_value,
                effect_value=effect_value,
                effect_id=effect_id,
                source_location=source_location
            )

    def _record_effect(self, effect_id, observed_magnitude, applied, numeric_impact=None,
                       source_threshold_id=None, source_location=""):
        if self.runtime_collector:
            self.runtime_collector.observe_effect(
                effect_id=effect_id,
                observed_magnitude=observed_magnitude,
                applied=applied,
                numeric_impact=numeric_impact,
                source_threshold_id=source_threshold_id,
                source_location=source_location
            )

    # UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
    def analyze(self, data: NormalizedStockData, derived: DerivedMetrics = None, data_trust: float = 50.0):
        if self.score_engine is None:
            raise RuntimeError("ScoreEngine not injected into ValuationAnalyzer")
        components = {}
        contributions_raw = {}
        missing_fields = []
        data_conditions = []
        extra_notes = []
        trace_steps = []
        fallback_contracts = []

        pe_val = self._safe_value(self._get_scoring_input(data, 'pe'), 0)
        pe_rel = self._get_field_reliability(data, 'pe')
        pe_ind_val = self._safe_value(self._get_scoring_input(data, 'pe_industry'), None)
        pe_ind_rel = self._get_field_reliability(data, 'pe_industry')

        pe_industry_fallback_used = False
        if not self._is_metric_usable(data, 'pe_industry'):
            # ✅ NEW: Fallback Contract برای PE Industry
            pe_industry_default_value = self._safe_value(
                _cfg(self.config, 'calibration', 'pe_industry_default', default=5.5), 5.5
            )
            
            pe_industry_fb = create_fallback(
                fallback_id="PE_INDUSTRY_DEFAULT",
                reason="missing_or_invalid_pe_industry",
                source="analyzers.ValuationAnalyzer",
                default_value=pe_industry_default_value,
                reliability_penalty=0.5,
                numeric_effect=None,
                original_value=pe_ind_val,
                field_name='pe_industry',
                config_key='calibration.pe_industry_default'
            )
            
            record_fallback(self.runtime_collector, pe_industry_fb)
            fallback_contracts.append(pe_industry_fb)
            
            pe_ind_val = pe_industry_default_value
            pe_ind_rel = min(pe_ind_rel, 0.5)
            pe_industry_fallback_used = True
            extra_notes.append(
                f"P/E صنعت در دسترس نیست؛ از مقدار پیش‌فرض {pe_industry_default_value} استفاده شد و reliability کاهش یافت. "
                f"[Fallback ID: {pe_industry_fb.fallback_id}, Trace: {pe_industry_fb.trace_id}]"
            )
        combined_pe_rel = min(pe_rel, pe_ind_rel)  # P1-04: per C.2.c
        # DEFECT-CONFIRMED-05 / DECISION_SEMANTICS §C.2.c:
        # Label WHY the combined reliability was reduced.
        # missing pe_industry → industry_uncertainty (not a P/E penalty)
        # P1-04 / DECISION_SEMANTICS C.2.c:
        # The formula `combined_pe_rel = min(pe_rel, pe_ind_rel)` is
        # INTENTIONAL. When pe_industry is missing, pe_ind_rel drops to
        # 0.5, and the combined reliability reflects industry uncertainty
        # (NOT a P/E data penalty). The label below distinguishes this.
        # See DECISION_SEMANTICS.md PART C.2.a/b/c for the full contract.
        if pe_industry_fallback_used:
            _pe_rel_source = 'industry_uncertainty'
            _pe_rel_note = (
                'pe_industry missing; reduced only pe_ind_rel to '
                'fallback reliability; pe_rel unchanged; '
                'combined_pe_rel = min(pe_rel, pe_ind_rel) intentional per C.2.c'
            )
        elif pe_rel < pe_ind_rel:
            _pe_rel_source = 'pe_specific'
            _pe_rel_note = (
                'pe_rel=%.3f < pe_ind_rel=%.3f; source is P/E field'
                % (pe_rel, pe_ind_rel)
            )
        else:
            _pe_rel_source = 'pe_industry_weak'
            _pe_rel_note = (
                'pe_ind_rel=%.3f < pe_rel=%.3f; source is industry'
                % (pe_ind_rel, pe_rel)
            )

        mid_pe = self.mid_pe_base + self.annual_inflation * self.mid_pe_infl_factor

        pe_score = None

        if self._is_metric_usable(data, 'pe'):
            pe_neg_triggered = pe_val <= self.pe_negative_threshold
            self._record_threshold(
                threshold_id="THR_VAL_PE_NEGATIVE",
                observed_value=pe_val,
                evaluated=True,
                triggered=pe_neg_triggered,
                effect_executed=pe_neg_triggered,
                effect_value=10.0 if pe_neg_triggered else None,
                effect_id="EFF_VAL_PE_NEGATIVE",
                source_location="analyzers.py::ValuationAnalyzer.analyze"
            )
            if pe_neg_triggered:
                pe_score = 10.0
                data_conditions.append('negative_pe')
                # app151: define _pe_calc in negative-PE branch to prevent
                # UnboundLocalError when pe_score is later attached to
                # components['pe']['calculation'].
                _pe_calc = {
                    'branch': 'negative_pe',
                    'pe_value': float(pe_val),
                    'threshold': self.pe_negative_threshold,
                    'final_score': 10.0,
                    'note': 'PE <= 0 -> fixed score 10 (EFF_VAL_PE_NEGATIVE)',
                }
                self._record_effect(
                    effect_id="EFF_VAL_PE_NEGATIVE",
                    observed_magnitude=10.0,
                    applied=True,
                    numeric_impact=-90.0,
                    source_threshold_id="THR_VAL_PE_NEGATIVE",
                    source_location="analyzers.py::ValuationAnalyzer.analyze"
                )
            else:
                pe_extreme_threshold = self.tm.get_value("THR_VAL_PE_EXTREME", default=40.0)
                pe_extreme_triggered = pe_val > pe_extreme_threshold
                self._record_threshold(
                    threshold_id="THR_VAL_PE_EXTREME",
                    observed_value=pe_val,
                    evaluated=True,
                    triggered=pe_extreme_triggered,
                    effect_executed=False,
                    effect_id="EFF_VAL_PE_EXTREME",
                    source_location="analyzers.py::ValuationAnalyzer.analyze"
                )
                if pe_extreme_triggered:
                    data_conditions.append('extreme_pe')
                    extra_notes.append(f"P/E بسیار بالا ({pe_val:.1f}) - هشدار تشخیصی")

                pe_low_trap_threshold = self.tm.get_value("THR_VAL_PE_LOW_TRAP", default=3.0)
                pe_low_trap_triggered = pe_val < pe_low_trap_threshold and pe_val > 0
                self._record_threshold(
                    threshold_id="THR_VAL_PE_LOW_TRAP",
                    observed_value=pe_val,
                    evaluated=True,
                    triggered=pe_low_trap_triggered,
                    effect_executed=False,
                    effect_id="EFF_VAL_PE_LOW_TRAP",
                    source_location="analyzers.py::ValuationAnalyzer.analyze"
                )
                if pe_low_trap_triggered:
                    extra_notes.append(f"P/E بسیار پایین ({pe_val:.1f}) - تله ارزشی احتمالی")

                pe_high_warning_threshold = self.tm.get_value("THR_VAL_PE_HIGH_WARNING", default=25.0)
                pe_high_warning_triggered = pe_val > pe_high_warning_threshold
                self._record_threshold(
                    threshold_id="THR_VAL_PE_HIGH_WARNING",
                    observed_value=pe_val,
                    evaluated=True,
                    triggered=pe_high_warning_triggered,
                    effect_executed=False,
                    effect_id="EFF_VAL_PE_HIGH_WARNING",
                    source_location="analyzers.py::ValuationAnalyzer.analyze"
                )
                if pe_high_warning_triggered:
                    extra_notes.append(f"P/E بالا ({pe_val:.1f}) - هشدار ارزش‌گذاری")

                if pe_ind_val > 0 and pe_val > 0:
                    relative_pe = pe_val / pe_ind_val
                    abs_pe_steep = abs(self.pe_abs_steep)
                    abs_rel_steep = abs(self.pe_rel_steep)
                    _abs_c = self.score_engine.score_canonical(
                        value=pe_val, metric_key='valuation.pe.abs',
                        midpoint=mid_pe, steepness=abs_pe_steep,
                        min_score=10, max_score=90,
                        direction=ScoreDirection.LOWER_BETTER)
                    _rel_c = self.score_engine.score_canonical(
                        value=relative_pe, metric_key='valuation.pe.rel',
                        midpoint=1.0, steepness=abs_rel_steep,
                        min_score=10, max_score=90,
                        direction=ScoreDirection.LOWER_BETTER)
                    abs_score = _abs_c['score']
                    rel_score = _rel_c['score']
                    pe_score = abs_score * 0.4 + rel_score * 0.6
                    _pe_calc = {
                        'method': 'weighted_composite',
                        'weights': {'abs': 0.4, 'rel': 0.6},
                        'components': {'abs': _abs_c['trace'], 'rel': _rel_c['trace']},
                        'final_score': round(pe_score, 2),
                    }
                    trace_steps.append({
                        "stage": "pe_score",
                        "pe": pe_val,
                        "pe_industry": pe_ind_val,
                        "relative_pe": relative_pe,
                        "abs_score": abs_score,
                        "rel_score": rel_score,
                        "final_pe_score": pe_score,
                        "note": "0.4*abs_score + 0.6*rel_score"
                    })
                else:
                    pe_score = None
                    missing_fields.append('pe_valid')
        else:
            missing_fields.append('pe_usable')

        if pe_score is not None:
            components['pe'] = {
                'score': round(pe_score, 2),
                'original_weight': self.weights['pe'],
                'reliability': combined_pe_rel,
                'reliability_source': _pe_rel_source,
                'reliability_note': _pe_rel_note,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'calculation': _pe_calc,
            }
            contributions_raw['pe'] = pe_score

        roe = self._safe_value(self._get_scoring_input(data, 'roe'), 0)
        pb_val = self._safe_value(self._get_scoring_input(data, 'pb'), 1.0)
        pb_rel = self._get_field_reliability(data, 'pb')
        roe_rel = self._get_field_reliability(data, 'roe')
        combined_pb_rel = min(pb_rel, roe_rel)
        pb_usable = self._is_metric_usable(data, 'pb') and self._is_metric_usable(data, 'roe')

        if not pb_usable:
            missing_fields.append('pb_usable')
        else:
            roe_neg_triggered = roe < self.roe_negative_threshold
            self._record_threshold(
                threshold_id="THR_VAL_ROE_NEGATIVE",
                observed_value=roe,
                evaluated=True,
                triggered=roe_neg_triggered,
                effect_executed=roe_neg_triggered,
                effect_id="EFF_VAL_ROE_NEGATIVE",
                source_location="analyzers.py::ValuationAnalyzer.analyze"
            )
            roe_low_triggered = (not roe_neg_triggered) and (roe < self.roe_low_threshold)
            self._record_threshold(
                threshold_id="THR_VAL_ROE_LOW",
                observed_value=roe,
                evaluated=True,
                triggered=roe_low_triggered,
                effect_executed=roe_low_triggered,
                effect_id="EFF_VAL_ROE_LOW",
                source_location="analyzers.py::ValuationAnalyzer.analyze"
            )

            if roe_neg_triggered:
                self._record_effect(
                    effect_id="EFF_VAL_ROE_NEGATIVE",
                    observed_magnitude="negative_roe_pb",
                    applied=True,
                    numeric_impact=None,
                    source_threshold_id="THR_VAL_ROE_NEGATIVE",
                    source_location="analyzers.py::ValuationAnalyzer.analyze"
                )
                abs_pb_neg_steep = abs(self.pb_negative_roe_steep)
                _pb_c = self.score_engine.score_canonical(
                    value=pb_val, metric_key='valuation.pb.negative_roe',
                    midpoint=self.pb_negative_roe_mid, steepness=abs_pb_neg_steep,
                    min_score=10, max_score=90,
                    direction=ScoreDirection.LOWER_BETTER)
                pb_raw = _pb_c['score']
                _pb_cap_applied = False
                if pb_raw > self.pb_negative_roe_cap:
                    pb_raw = self.pb_negative_roe_cap
                    _pb_cap_applied = True
                pb_score = pb_raw
                _pb_calc = {'branch': 'negative_roe', 'base': _pb_c['trace'], 'cap_applied': _pb_cap_applied, 'cap': self.pb_negative_roe_cap, 'final_score': round(pb_score, 2)}
                data_conditions.append('negative_roe_pb')
            elif roe_low_triggered:
                self._record_effect(
                    effect_id="EFF_VAL_ROE_LOW",
                    observed_magnitude="low_roe_pb",
                    applied=True,
                    numeric_impact=None,
                    source_threshold_id="THR_VAL_ROE_LOW",
                    source_location="analyzers.py::ValuationAnalyzer.analyze"
                )
                _pb_c = self.score_engine.score_canonical(
                    value=pb_val, metric_key='valuation.pb.low_roe',
                    midpoint=1.0, steepness=1.0,
                    min_score=10, max_score=90,
                    direction=ScoreDirection.LOWER_BETTER)
                pb_raw = min(_pb_c['score'], 45)
                pb_score = pb_raw
                _pb_calc = {'branch': 'low_roe', 'base': _pb_c['trace'], 'cap_applied': True, 'cap': 45, 'final_score': round(pb_score, 2)}
                data_conditions.append('low_roe_pb')
            else:
                safe_roe = max(roe, self.safe_roe_floor)
                pb_roe_ratio = pb_val / safe_roe
                pb_roe_ratio = min(pb_roe_ratio, self.pb_roe_ratio_cap)
                abs_pb_steep = abs(self.pb_steep)
                _pb_c = self.score_engine.score_canonical(
                    value=pb_roe_ratio, metric_key='valuation.pb.normal',
                    midpoint=self.pb_mid, steepness=abs_pb_steep,
                    min_score=10, max_score=90,
                    direction=ScoreDirection.LOWER_BETTER)
                pb_raw = _pb_c['score']

                roe_high_triggered = roe > self.pb_roe_high_threshold
                self._record_threshold(
                    threshold_id="THR_VAL_PB_ROE_HIGH",
                    observed_value=roe,
                    evaluated=True,
                    triggered=roe_high_triggered,
                    effect_executed=roe_high_triggered,
                    effect_value=self.pb_roe_high_cap if roe_high_triggered else None,
                    effect_id="EFF_VAL_PB_ROE_HIGH",
                    source_location="analyzers.py::ValuationAnalyzer.analyze"
                )
                if roe_high_triggered:
                    self._record_effect(
                        effect_id="EFF_VAL_PB_ROE_HIGH",
                        observed_magnitude=self.pb_roe_high_cap,
                        applied=True,
                        numeric_impact=self.pb_roe_high_cap - pb_raw,
                        source_threshold_id="THR_VAL_PB_ROE_HIGH",
                        source_location="analyzers.py::ValuationAnalyzer.analyze"
                    )
                    pb_raw = min(pb_raw, self.pb_roe_high_cap)
                pb_score = pb_raw
                _pb_calc = {'branch': 'normal', 'base': _pb_c['trace'], 'final_score': round(pb_score, 2)}

            components['pb'] = {
                'score': round(pb_score, 2),
                'original_weight': self.weights['pb'],
                'reliability': combined_pb_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'calculation': _pb_calc,
            }
            contributions_raw['pb'] = pb_score
            trace_steps.append({
                "stage": "pb_score",
                "pb": pb_val,
                "roe": roe,
                "pb_score": pb_score,
                "note": "P/B scoring based on ROE regime"
            })

        ps_val = self._safe_value(self._get_scoring_input(data, 'ps_ratio'), None)
        if ps_val is not None and ps_val > 0:
            ps_rel = self._get_field_reliability(data, 'ps_ratio')
            abs_ps_steep = abs(self.ps_steep)
            _ps_c = self.score_engine.score_canonical(
                value=ps_val, metric_key='valuation.ps_ratio',
                midpoint=self.ps_mid, steepness=abs_ps_steep,
                min_score=10, max_score=90,
                direction=ScoreDirection.LOWER_BETTER)
            ps_raw = _ps_c['score']
            components['ps_ratio'] = {
                'score': round(ps_raw, 2),
                'original_weight': self.weights.get('ps_ratio', 0.13),
                'reliability': ps_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'calculation': _ps_c['trace'],
            }
            contributions_raw['ps_ratio'] = ps_raw
        else:
            missing_fields.append('ps_ratio')

        ev_val = self._safe_value(self._get_scoring_input(data, 'ev_ebit'), None)
        if ev_val is not None and ev_val > 0:
            ev_rel = self._get_field_reliability(data, 'ev_ebit')
            abs_ev_steep = abs(self.ev_steep)
            _ev_c = self.score_engine.score_canonical(
                value=ev_val, metric_key='valuation.ev_ebit',
                midpoint=self.ev_mid, steepness=abs_ev_steep,
                min_score=10, max_score=90,
                direction=ScoreDirection.LOWER_BETTER)
            ev_raw = _ev_c['score']
            components['ev_ebit'] = {
                'score': round(ev_raw, 2),
                'original_weight': self.weights.get('ev_ebit', 0.18),
                'reliability': ev_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'calculation': _ev_c['trace'],
            }
            contributions_raw['ev_ebit'] = ev_raw
        else:
            missing_fields.append('ev_ebit')

        fcf_val = self._safe_value(self._get_scoring_input(data, 'p_fcf_company'), None)
        if fcf_val is not None and fcf_val > 0:
            fcf_rel = self._get_field_reliability(data, 'p_fcf_company')
            abs_fcf_steep = abs(self.p_fcf_steep)
            _fcf_c = self.score_engine.score_canonical(
                value=fcf_val, metric_key='valuation.p_fcf_company',
                midpoint=self.p_fcf_mid, steepness=abs_fcf_steep,
                min_score=10, max_score=90,
                direction=ScoreDirection.LOWER_BETTER)
            fcf_raw = _fcf_c['score']
            components['p_fcf_company'] = {
                'score': round(fcf_raw, 2),
                'original_weight': self.weights.get('p_fcf_company', 0.10),
                'reliability': fcf_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'calculation': _fcf_c['trace'],
            }
            contributions_raw['p_fcf_company'] = fcf_raw
        else:
            missing_fields.append('p_fcf_company')

        valuation_gap_status = None
        if derived is not None and derived.valuation_gap is not None:
            gap = derived.valuation_gap
            gap_rel = min(combined_pe_rel, pb_rel)
            if pe_industry_fallback_used:
                gap_rel = min(gap_rel, 0.5)
            if self._is_metric_usable(data, 'pe') and self._is_metric_usable(data, 'pb'):
                _gap_c = self.score_engine.score_canonical(
                    value=gap, metric_key='valuation.valuation_gap',
                    midpoint=0.0, steepness=3.0,
                    min_score=10, max_score=90,
                    direction=ScoreDirection.LOWER_BETTER)
                gap_raw = _gap_c['score']
                components['valuation_gap'] = {
                    'score': round(gap_raw, 2),
                    'original_weight': self.weights.get('valuation_gap', 0.10),
                    'reliability': gap_rel,
                    'effective_weight': 0.0,
                    'normalized_weight': 0.0,
                    'calculation': _gap_c['trace'],
                }
                contributions_raw['valuation_gap'] = gap_raw
                valuation_gap_status = "used"
            else:
                missing_fields.append('valuation_gap')
                valuation_gap_status = "not_used_pe_pb_ineligible"
        else:
            missing_fields.append('valuation_gap')
            valuation_gap_status = "not_available"

        total_original = sum(self.weights.values())
        coverage = self._compute_effective_coverage(components, total_original)
        coverage = min(1.0, max(0.0, coverage))

        components, total_effective = self._normalize_weights(components)
        raw_score = self._compute_raw_score(components)

        final_score = self._finalize_score(raw_score, coverage)

        trace_steps.append({
            "stage": "valuation_coverage_blend",
            "raw_score": raw_score,
            "coverage": coverage,
            "final_score": final_score,
            "delta": final_score - (raw_score if raw_score is not None else 50.0),
            "note": "raw_score * coverage + 50 * (1-coverage)"
        })

        contribution = self._build_contribution(contributions_raw, components)

        coverage_breakdown = {}
        for key, comp in components.items():
            if key.startswith('_'):
                continue
            coverage_breakdown[key] = {
                'present': comp.get('score') is not None,
                'original_weight': comp.get('original_weight', 0.0),
                'reliability': comp.get('reliability', 1.0),
                'effective_weight': comp.get('effective_weight', 0.0),
                'normalized_weight': comp.get('normalized_weight', 0.0),
            }

        field_names = ['pe', 'pe_industry', 'pb', 'ps_ratio', 'ev_ebit', 'p_fcf_company']
        mod_conf = self._compute_module_confidence(data, field_names, missing_fields, coverage)

        diagnostic = self._build_diagnostic(contribution, coverage, missing_fields, 'valuation', mod_conf, data,
                                            data_conditions, extra_notes=extra_notes)
        drivers = [{'field': _translate_key(k), 'impact': v, 'direction': 'positive' if v > 0 else 'negative', 'driver_type': 'economic'}
                   for k, v in contribution.items() if abs(v) > 0.001]

        # ✅ NEW: Deduplicate drivers
        drivers = self._deduplicate_drivers(drivers)

        calibration_detail = self._build_calibration_detail(components, contributions_raw)
        calibration_detail['valuation_gap_status'] = valuation_gap_status
        calibration_detail['pe_industry_fallback_used'] = pe_industry_fallback_used
        calibration_detail['fallback_contracts'] = [format_fallback_for_audit(fb) for fb in fallback_contracts]
        calibration_detail['trace_steps'] = trace_steps

        return {
            'score': final_score,
            'details': {k: v for k, v in components.items() if not k.startswith('_')},
            'raw_score': raw_score,
            'coverage': coverage,
            'coverage_breakdown': coverage_breakdown,
            'contribution': contribution,
            'diagnostic': diagnostic,
            'drivers': drivers,
            'calibration_detail': calibration_detail,
            'trace_steps': trace_steps,
            'fallback_contracts': fallback_contracts
        }


# ======================================================================
# ProfitabilityAnalyzer
# ======================================================================
class ProfitabilityAnalyzer(BaseAnalyzer):
    def __init__(self, annual_inflation,
                 threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.annual_inflation = annual_inflation
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()
        weights = _cfg(self.config, 'weights', 'profitability_original_weights', default={
            'roe': 0.30, 'margin_composite': 0.35, 'roa': 0.20, 'cash_quality': 0.15
        })
        super().__init__(self.config, weights)
        self.roe_mid = _cfg(self.config, 'profitability', 'roe_real_midpoint', default=0.15)
        self.roe_steep = _cfg(self.config, 'profitability', 'roe_steepness', default=2.0)
        self.margin_op_mid = _cfg(self.config, 'profitability', 'margin_operating_midpoint', default=0.15)
        self.margin_op_steep = _cfg(self.config, 'profitability', 'margin_operating_steepness', default=6.0)
        self.margin_net_mid = _cfg(self.config, 'profitability', 'margin_net_midpoint', default=0.12)
        self.margin_net_steep = _cfg(self.config, 'profitability', 'margin_net_steepness', default=6.5)
        self.margin_gross_mid = _cfg(self.config, 'profitability', 'margin_gross_midpoint', default=0.25)
        self.margin_gross_steep = _cfg(self.config, 'profitability', 'margin_gross_steepness', default=5.5)
        self.roa_mid = _cfg(self.config, 'profitability', 'roa_midpoint', default=0.15)
        self.roa_steep = _cfg(self.config, 'profitability', 'roa_steepness', default=6.0)
        self.cash_quality_mid = _cfg(self.config, 'profitability', 'cash_quality_midpoint', default=0.5)
        self.cash_quality_steep = _cfg(self.config, 'profitability', 'cash_quality_steepness', default=5.0)
        self.caps = _cfg(self.config, 'profitability', 'roe_real_caps', default={
            "weak_positive": 0.05, "cap_weak": 45,
            "moderate_positive": 0.10, "cap_moderate": 55,
            "strong_positive": 0.25, "cap_strong": 90
        })
        self.risk_mod_cfg = _cfg(self.config, 'profitability', 'roe_risk_modifier', default={
            "enable": True, "weak_threshold": 0.05, "moderate_threshold": 0.10,
            "weak_penalty_base": 0.25, "moderate_penalty_base": 0.10
        })
        self.use_caps_with_risk_mod = _cfg(self.config, 'profitability', 'use_caps_with_risk_mod', default=False)
        self.roe_default = _cfg(self.config, 'profitability', 'roe_default', default=10)
        self.roe_min_valid = self.tm.get_value("THR_PROF_ROE_MIN_VALID", default=-1.0)
        self.weak_threshold = self.tm.get_value("THR_PROF_ROE_RISK_WEAK", default=0.05)
        self.moderate_threshold = self.tm.get_value("THR_PROF_ROE_RISK_MODERATE", default=0.10)
        self.real_roe_policy = _cfg(self.config, 'profitability', 'real_roe_policy', default='diagnostic_only')
        self.use_real_roe_in_scoring = _cfg(
            self.config, 'profitability', 'use_real_roe_in_scoring', default=False
        )

        self.roe_quality_cfg = _cfg(
            self.config,
            'profitability',
            'roe_quality_check',
            default={
                'roe_high': 0.35,
                'roa_low': 0.10,
                'debt_high': 0.55,
            }
        )
        self.weak_severity_slope = _cfg(
            self.config,
            'profitability',
            'roe_risk_modifier',
            'weak_severity_slope',
            default=0.30
        )
        self.moderate_severity_slope = _cfg(
            self.config,
            'profitability',
            'roe_risk_modifier',
            'moderate_severity_slope',
            default=0.15
        )

    def _record_threshold(self, threshold_id, observed_value, evaluated, triggered,
                          effect_executed=False, effect_value=None, effect_id=None,
                          source_location=""):
        if self.runtime_collector:
            self.runtime_collector.observe_threshold(
                threshold_id=threshold_id,
                evaluated=evaluated,
                triggered=triggered,
                effect_executed=effect_executed,
                observed_value=observed_value,
                effect_value=effect_value,
                effect_id=effect_id,
                source_location=source_location
            )

    def _record_effect(self, effect_id, observed_magnitude, applied, numeric_impact=None,
                       source_threshold_id=None, source_location=""):
        if self.runtime_collector:
            self.runtime_collector.observe_effect(
                effect_id=effect_id,
                observed_magnitude=observed_magnitude,
                applied=applied,
                numeric_impact=numeric_impact,
                source_threshold_id=source_threshold_id,
                source_location=source_location
            )

    def _roe_quality_check(self, data: NormalizedStockData) -> bool:
        # ✅ بررسی usability قبل از استفاده از مقادیر
        if not (
            self._is_metric_usable(data, 'roe') and
            self._is_metric_usable(data, 'roa') and
            self._is_metric_usable(data, 'debt_to_asset')
        ):
            return True

        roe = self._safe_value(self._get_scoring_input(data, 'roe'), 0)
        roa = self._safe_value(self._get_scoring_input(data, 'roa'), 0)
        debt = self._safe_value(self._get_scoring_input(data, 'debt_to_asset'), 0)
        if (
            roe > self.roe_quality_cfg['roe_high'] and
            roa < self.roe_quality_cfg['roa_low'] and
            debt > self.roe_quality_cfg['debt_high']
        ):
            return False
        return True

    # UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
    def analyze(self, data: NormalizedStockData, derived: DerivedMetrics = None, data_trust: float = 50.0):
        if self.score_engine is None:
            raise RuntimeError("ScoreEngine not injected into ProfitabilityAnalyzer")
        components = {}
        contributions_raw = {}
        missing_fields = []
        data_conditions = []
        extra_notes = []
        score_pipeline = {}
        trace_steps = []
        fallback_contracts = []

        roe_usable = self._is_metric_usable(data, 'roe')
        roe_nominal = self._safe_value(self._get_scoring_input(data, 'roe'), None) if roe_usable else None

        roe_scoring_basis = "nominal"
        roe_real_val = None
        roe_rel = self._get_field_reliability(data, 'roe')
        roe_available = True

        # ✅ P1-AN-005: شفاف‌سازی استفاده از ROE degraded
        if roe_usable and self._get_field_data_status(data, 'roe') == 'DEGRADED':
            extra_notes.append(
                f"ROE با وضعیت داده‌ای DEGRADED (reliability={roe_rel:.2f}) در امتیازدهی استفاده شده است. "
                f"این سیاست عمدی است و تأثیر آن با وزن تعدیل‌شده محاسبه می‌شود."
            )

        if self.use_real_roe_in_scoring and derived is not None and getattr(derived, 'roe_real', None) is not None:
            roe_scoring_input = derived.roe_real
            roe_real_val = derived.roe_real
            roe_scoring_basis = "real"
        else:
            roe_scoring_input = self._get_scoring_input(data, 'roe')
            if roe_scoring_input is None:
                roe_available = False
                roe_scoring_basis = "missing"
                missing_fields.append('roe')
            else:
                roe_scoring_input = self._safe_value(roe_scoring_input, 0.0)
                roe_scoring_basis = "nominal"

        if roe_available:
            roe_valid_triggered = roe_scoring_input > self.roe_min_valid
            self._record_threshold(
                threshold_id="THR_PROF_ROE_MIN_VALID",
                observed_value=roe_scoring_input,
                evaluated=True,
                triggered=roe_valid_triggered,
                effect_executed=False,  # F-13a: gate sentinel, no separate effect
                effect_id="EFF_PROF_ROE_MIN_VALID",
                source_location="analyzers.py::ProfitabilityAnalyzer.analyze"
            )
            if roe_valid_triggered:
                _roe_canonical = self.score_engine.score_canonical(
                    value=roe_scoring_input,
                    metric_key='profitability.roe',
                    midpoint=self.roe_mid,
                    steepness=self.roe_steep,
                    min_score=10,
                    max_score=90,
                )
                roe_raw = _roe_canonical['score']
            else:
                _roe_canonical = None
                roe_raw = None
                missing_fields.append('roe_invalid')
        else:
            _roe_canonical = None
            roe_raw = None

        if roe_raw is not None:
            roe_score = roe_raw
            components['roe'] = {
                'score': round(roe_score, 2),
                'original_weight': self.weights['roe'],
                'reliability': roe_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'calculation': _roe_canonical['trace'] if _roe_canonical is not None else None,
            }
            contributions_raw['roe'] = roe_score

        if derived is not None and getattr(derived, 'canonical_cash_quality', None) is not None:
            cq_val = derived.canonical_cash_quality
            _cq_canonical = self.score_engine.score_canonical(
                value=cq_val,
                metric_key='profitability.cash_quality',
                midpoint=self.cash_quality_mid,
                steepness=self.cash_quality_steep,
                min_score=10,
                max_score=90,
            )
            cq_raw = _cq_canonical['score']

            # ✅ حذف سقف CFO/Revenue (منتقل به derived_metrics.py)

            cq_rel = 0.9
            components['cash_quality'] = {
                'score': round(cq_raw, 2),
                'original_weight': self.weights['cash_quality'],
                'reliability': cq_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'dedup_group_id': 'operating_cashflow',
                'source': 'derived.canonical_cash_quality',   # ✅ کلید جدید
                'calculation': _cq_canonical['trace'],
            }
            contributions_raw['cash_quality'] = cq_raw

            # ✅ افزودن trace برای Cash Quality
            score_pipeline['cash_quality_trace'] = {
                'source': 'derived.canonical_cash_quality',
                'value': cq_val,
                'formula': 'from derived_metrics.py::canonical_cash_quality'
            }
        else:
            missing_fields.append('cash_quality')

        # ✅ P1-AN-004: تشخیص کیفیت سود ضعیف (high margin low cash)
        op_margin_high = False
        # ✅ E-4 (Phase B.2): threshold sourced from registry.
        _op_margin_high_thr = self.tm.get_value(
            "THR_HIGH_OP_MARGIN_LOW_CASH", default=0.2
        )
        if self._get_scoring_input(data, 'ttm_operating_margin') is not None:
            op_margin_high = self._get_scoring_input(data, 'ttm_operating_margin') > _op_margin_high_thr
        elif self._get_scoring_input(data, 'operating_margin_q') is not None:
            op_margin_high = self._get_scoring_input(data, 'operating_margin_q') > _op_margin_high_thr

        cash_weak = False
        if derived is not None and derived.canonical_cash_quality is not None:
            # ✅ E-4: threshold sourced from registry (THR_CASH_QUALITY_HIGH_RISK)
            _cash_weak_thr = self.tm.get_value(
                "THR_CASH_QUALITY_HIGH_RISK", default=0.4
            )
            cash_weak = derived.canonical_cash_quality < _cash_weak_thr
        # No fallback to operating_cash_to_revenue per requirement

        if op_margin_high and cash_weak:
            data_conditions.append('high_margin_low_cash')
            extra_notes.append(
                "حاشیه سود عملیاتی بالا اما جریان نقد عملیاتی ضعیف — کیفیت سود نیازمند بررسی است."
            )

        def blend(ttm_key, q_key, mid, steep, label='composite'):
            ttm = self._get_scoring_input(data, ttm_key) if ttm_key else None
            q = self._get_scoring_input(data, q_key) if q_key else None
            ttm = self._safe_value(ttm, None) if ttm is not None else None
            q = self._safe_value(q, None) if q is not None else None
            _mk = f'profitability.margin_composite.{label}'
            if q is not None:
                _c = self.score_engine.score_canonical(value=q, metric_key=_mk, midpoint=mid, steepness=steep, min_score=10, max_score=90)
                return _c['score'], self._get_field_reliability(data, q_key), _c['trace']
            elif ttm is not None:
                _c = self.score_engine.score_canonical(value=ttm, metric_key=_mk, midpoint=mid, steepness=steep, min_score=10, max_score=90)
                return _c['score'], self._get_field_reliability(data, ttm_key), _c['trace']
            return None, 1.0, None

        op_score, op_rel, op_calc = blend('ttm_operating_margin', 'operating_margin_q', self.margin_op_mid, self.margin_op_steep, label='operating')
        net_score, net_rel, net_calc = blend('net_margin_ttm', 'net_margin_q', self.margin_net_mid, self.margin_net_steep, label='net')
        gross_score, gross_rel, gross_calc = blend('gross_margin_ttm', None, self.margin_gross_mid, self.margin_gross_steep, label='gross')

        margins = []
        margin_rels = []
        if op_score is not None:
            margins.append(op_score)
            margin_rels.append(op_rel)
        else:
            missing_fields.append('operating_margin')
        if gross_score is not None:
            margins.append(gross_score)
            margin_rels.append(gross_rel)
        else:
            missing_fields.append('gross_margin')
        if net_score is not None:
            margins.append(net_score)
            margin_rels.append(net_rel)
        else:
            missing_fields.append('net_margin')

        if margins:
            avg_rel = np.mean(margin_rels) if margin_rels else 1.0
            margin_completeness = len(margins) / 3.0
            effective_rel = avg_rel * margin_completeness
            margin_comp_raw = sum(margins) / len(margins)
            _sub_calcs = {}
            if op_score is not None and op_calc is not None:
                _sub_calcs['operating'] = op_calc
            if net_score is not None and net_calc is not None:
                _sub_calcs['net'] = net_calc
            if gross_score is not None and gross_calc is not None:
                _sub_calcs['gross'] = gross_calc
            components['margin_composite'] = {
                'score': round(margin_comp_raw, 2),
                'original_weight': self.weights['margin_composite'],
                'reliability': effective_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                '_completeness': margin_completeness,
                'calculation': {
                    'method': 'mean_of_components',
                    'components_count': len(margins),
                    'components_present': list(_sub_calcs.keys()),
                    'final_score': round(margin_comp_raw, 2),
                },
                'sub_calculations': _sub_calcs,
            }
            contributions_raw['margin_composite'] = margin_comp_raw
        else:
            missing_fields.append('margin_composite')

        roa_val = self._get_scoring_input(data, 'roa')
        if roa_val is not None and self._is_metric_usable(data, 'roa'):
            roa_rel = self._get_field_reliability(data, 'roa')
            _roa_canonical = self.score_engine.score_canonical(
                value=roa_val,
                metric_key='profitability.roa',
                midpoint=self.roa_mid,
                steepness=self.roa_steep,
                min_score=10,
                max_score=90,
            )
            roa_raw = _roa_canonical['score']
            components['roa'] = {
                'score': round(roa_raw, 2),
                'original_weight': self.weights['roa'],
                'reliability': roa_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'calculation': _roa_canonical['trace'],
            }
            contributions_raw['roa'] = roa_raw
        else:
            missing_fields.append('roa')

        total_original = sum(self.weights.values())
        coverage = self._compute_effective_coverage(components, total_original)
        coverage = min(1.0, max(0.0, coverage))

        components, total_effective = self._normalize_weights(components)
        raw_score = self._compute_raw_score(components)

        score_pipeline['component_score'] = raw_score

        if self.risk_mod_cfg.get('enable', True) and roe_usable and roe_nominal is not None:
            weak_threshold = self.weak_threshold
            moderate_threshold = self.moderate_threshold
            before_mod = raw_score if raw_score is not None else 50.0
            modifier_applied = None

            weak_triggered = roe_nominal < weak_threshold
            self._record_threshold(
                threshold_id="THR_PROF_ROE_RISK_WEAK",
                observed_value=roe_nominal,
                evaluated=True,
                triggered=weak_triggered,
                effect_executed=weak_triggered,
                effect_value=raw_score if weak_triggered else None,
                effect_id="EFF_PROF_ROE_RISK_WEAK",
                source_location="analyzers.py::ProfitabilityAnalyzer.analyze"
            )
            if weak_triggered:
                severity = min(1.0, (weak_threshold - roe_nominal) / 0.05)
                penalty = self.risk_mod_cfg.get('weak_penalty_base', 0.25) + self.weak_severity_slope * severity
                raw_score = before_mod * (1.0 - penalty)
                modifier_applied = {'type': 'weak_roe', 'penalty': penalty, 'after': raw_score}
                self._record_effect(
                    effect_id="EFF_PROF_ROE_RISK_WEAK",
                    observed_magnitude=raw_score,
                    applied=True,
                    numeric_impact=raw_score - before_mod,
                    source_threshold_id="THR_PROF_ROE_RISK_WEAK",
                    source_location="analyzers.py::ProfitabilityAnalyzer.analyze"
                )
            else:
                moderate_triggered = roe_nominal < moderate_threshold
                self._record_threshold(
                    threshold_id="THR_PROF_ROE_RISK_MODERATE",
                    observed_value=roe_nominal,
                    evaluated=True,
                    triggered=moderate_triggered,
                    effect_executed=moderate_triggered,
                    effect_value=raw_score if moderate_triggered else None,
                    effect_id="EFF_PROF_ROE_RISK_MODERATE",
                    source_location="analyzers.py::ProfitabilityAnalyzer.analyze"
                )
                if moderate_triggered:
                    severity = min(1.0, (moderate_threshold - roe_nominal) / 0.05)
                    penalty = self.risk_mod_cfg.get('moderate_penalty_base', 0.10) + self.moderate_severity_slope * severity
                    raw_score = before_mod * (1.0 - penalty)
                    modifier_applied = {'type': 'moderate_roe', 'penalty': penalty, 'after': raw_score}
                    self._record_effect(
                        effect_id="EFF_PROF_ROE_RISK_MODERATE",
                        observed_magnitude=raw_score,
                        applied=True,
                        numeric_impact=raw_score - before_mod,
                        source_threshold_id="THR_PROF_ROE_RISK_MODERATE",
                        source_location="analyzers.py::ProfitabilityAnalyzer.analyze"
                    )
            if modifier_applied:
                score_pipeline['risk_modifier'] = modifier_applied
                trace_steps.append({
                    'stage': 'risk_modifier',
                    'roe_nominal': roe_nominal,
                    'before': before_mod,
                    'after': raw_score,
                    'delta': raw_score - before_mod,
                    'type': modifier_applied['type'],
                    'penalty': modifier_applied['penalty'],
                    'note': 'ROE risk modifier applied (nominal ROE for risk)'
                })

        if self.use_caps_with_risk_mod and roe_usable and roe_nominal is not None:
            before_cap = raw_score if raw_score is not None else 50.0
            cap_rule = None
            if roe_nominal < self.caps['weak_positive']:
                raw_score = min(raw_score, self.caps['cap_weak'])
                cap_rule = 'weak_positive'
            elif roe_nominal < self.caps['moderate_positive']:
                raw_score = min(raw_score, self.caps['cap_moderate'])
                cap_rule = 'moderate_positive'
            elif roe_nominal >= self.caps['strong_positive']:
                if not self._roe_quality_check(data):
                    raw_score = min(raw_score, self.caps['cap_strong'])
                    cap_rule = 'strong_positive_quality_fail'
            if raw_score != before_cap:
                score_pipeline['caps'] = {'before': before_cap, 'after': raw_score}
                trace_steps.append({
                    'stage': 'caps',
                    'roe_nominal': roe_nominal,
                    'before': before_cap,
                    'after': raw_score,
                    'delta': raw_score - before_cap,
                    'rule': cap_rule,
                    'note': 'ROE caps applied (nominal ROE for risk)'
                })

        final_score = self._finalize_score(raw_score, coverage)
        score_pipeline['coverage'] = coverage
        score_pipeline['final_score'] = final_score

        contribution = self._build_contribution(contributions_raw, components)

        coverage_breakdown = {}
        for key, comp in components.items():
            if key.startswith('_'):
                continue
            coverage_breakdown[key] = {
                'present': comp.get('score') is not None,
                'original_weight': comp.get('original_weight', 0.0),
                'reliability': comp.get('reliability', 1.0),
                'effective_weight': comp.get('effective_weight', 0.0),
                'normalized_weight': comp.get('normalized_weight', 0.0),
                'dedup_group_id': comp.get('dedup_group_id')
            }

        if roe_nominal is not None and roe_nominal < 0:
            data_conditions.append('negative_roe')

        field_names = ['roe', 'roa', 'gross_margin_ttm', 'ttm_operating_margin', 'net_margin_ttm',
                       'operating_margin_q', 'net_margin_q', 'operating_cash_to_revenue']
        mod_conf = self._compute_module_confidence(data, field_names, missing_fields, coverage)

        diagnostic = self._build_diagnostic(contribution, coverage, missing_fields, 'profitability', mod_conf, data,
                                            data_conditions, extra_notes=extra_notes)
        drivers = [{'field': _translate_key(k), 'impact': v, 'direction': 'positive' if v > 0 else 'negative', 'driver_type': 'economic'}
                   for k, v in contribution.items() if abs(v) > 0.001]

        # ✅ NEW: Deduplicate drivers
        drivers = self._deduplicate_drivers(drivers)

        calibration_detail = self._build_calibration_detail(components, contributions_raw)
        calibration_detail['roe_nominal'] = roe_nominal
        calibration_detail['roe_real'] = roe_real_val
        calibration_detail['score_pipeline'] = score_pipeline
        calibration_detail['real_roe_policy'] = self.real_roe_policy
        calibration_detail['roe_scoring_basis'] = roe_scoring_basis
        calibration_detail['fallback_contracts'] = [format_fallback_for_audit(fb) for fb in fallback_contracts]
        calibration_detail['trace_steps'] = trace_steps

        return {
            'score': final_score,
            'details': {k: v for k, v in components.items() if not k.startswith('_')},
            'raw_score': raw_score,
            'coverage': coverage,
            'coverage_breakdown': coverage_breakdown,
            'contribution': contribution,
            'diagnostic': diagnostic,
            'drivers': drivers,
            'calibration_detail': calibration_detail,
            'score_pipeline': score_pipeline,
            'trace_steps': trace_steps,
            'fallback_contracts': fallback_contracts
        }


# ======================================================================
# Patch17: monotone, zero-anchored negative-growth penalty.
def _negative_growth_penalty_rate(avg_growth, midpoint=-0.05, steepness=30.0, max_rate=0.75):
    """Return a smooth penalty in [0, max_rate] for negative growth only.

    Growth is expressed as a decimal fraction (e.g. -0.05 = -5%). The
    normalized logistic is anchored at exactly zero penalty for growth >= 0,
    increases monotonically as growth becomes more negative, and approaches
    max_rate asymptotically. It avoids the old reversed sigmoid and the
    discontinuous activation jump at the zero-growth threshold.
    """
    try:
        g = float(avg_growth)
        mid = abs(float(midpoint))
        steep = abs(float(steepness))
        cap = min(1.0, max(0.0, float(max_rate)))
    except (TypeError, ValueError, OverflowError):
        return 0.0
    import math
    if not math.isfinite(g) or not math.isfinite(mid) or not math.isfinite(steep) or not math.isfinite(cap):
        return 0.0
    if g >= 0.0 or cap <= 0.0 or steep <= 0.0:
        return 0.0

    def _sigmoid(x):
        x = max(-60.0, min(60.0, x))
        return 1.0 / (1.0 + math.exp(-x))

    baseline = _sigmoid(steep * mid)
    observed = _sigmoid(steep * (mid + g))
    denom = max(1e-12, baseline)
    rate = cap * (baseline - observed) / denom
    return min(cap, max(0.0, rate))


# GrowthAnalyzer
# ======================================================================
class GrowthAnalyzer(BaseAnalyzer):
    def __init__(self, monthly_inflation,
                 threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.mi = monthly_inflation
        self.annual_inflation = (1 + monthly_inflation) ** 12 - 1
        self.i3 = (1 + monthly_inflation) ** 3 - 1
        self.i5 = (1 + monthly_inflation) ** 5 - 1
        self.i9 = (1 + monthly_inflation) ** 9 - 1
        self.i12 = (1 + monthly_inflation) ** 12 - 1
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()
        # Growth Calibration v1 (2026-09-25): fallback aligned with config
        # defaults in core_base.DEFAULT_CONFIG.weights.growth_original_weights.
        # NOTE: in practice, config always provides these; the fallback only
        # applies if the config is missing the key (defensive path).
        weights = _cfg(self.config, 'weights', 'growth_original_weights', default={
            "rev1": 0.10, "rev3": 0.45, "rev9": 0.25, "vol": 0.10, "prod": 0.10
        })
        super().__init__(self.config, weights)

        self.real_growth_engine = RealGrowthEngine(
            monthly_inflation=monthly_inflation,
            threshold_manager=self.tm
        )
        self.growth_quality_engine = GrowthQualityEngine(
            threshold_manager=self.tm,
            runtime_collector=self.runtime_collector
        )

        self.smooth_w = _cfg(self.config, 'growth', 'smoothed_growth_weights', default=[0.1, 0.4, 0.3, 0.2])
        self.trim_prop = _cfg(self.config, 'growth', 'trim_proportion', default=0.2)
        self.rev_steep = _cfg(self.config, 'growth', 'rev_steepness', default=[6.0, 5.0, 4.5, 4.5, 4.5])
        # F-154 (app14): UNREFERENCED_STATIC — AST scan finds no
        # direct readers of self.q_weights in this file. Dynamic
        # access via getattr/import not exhaustively checked.
        # Do NOT remove without dynamic-usage audit. See F-154.
        self.q_weights = _cfg(self.config, 'growth', 'quality_weights',
                              default={"trend": 0.20, "stability": 0.20, "persistence": 0.15,
                                       "volume_reliance": 0.25, "inventory_health": 0.20})
        self.q_score_weight = _cfg(self.config, 'growth', 'quality_score_weight', default=0.6)
        # F-162 (app12): fallback synced to core_base DEFAULT_CONFIG
        # value (0.60); no runtime change when config supplies value.
        self.max_quality_weight = _cfg(self.config, 'growth', 'max_quality_weight', default=0.60)
        self.min_quality_weight = _cfg(self.config, 'growth', 'min_quality_weight', default=0.25)
        self.corr_w = _cfg(self.config, 'growth', 'correlation_weight', default=0.6)
        self.div_w = _cfg(self.config, 'growth', 'divergence_weight', default=0.4)
        self.volume_reliance_critical = self.tm.get_value("THR_GROWTH_VOLUME_RELIANCE_CRITICAL", default=0.05)
        self.volume_reliance_major = self.tm.get_value("THR_GROWTH_VOLUME_RELIANCE_MAJOR", default=0.10)
        self.adj_g1_cap = _cfg(self.config, 'growth', 'adj_g1_cap', default=-0.2)
        self.neg_growth_mid = _cfg(self.config, 'growth', 'negative_growth_midpoint', default=-0.05)
        self.neg_growth_steep = _cfg(self.config, 'growth', 'negative_growth_steepness', default=30.0)
        # Patch17: penalty is zero-anchored and monotone with negative severity.
        self.neg_growth_penalty_min = 0.0
        self.neg_growth_penalty_max = _cfg(self.config, 'growth', 'negative_growth_penalty_max', default=0.75)
        # ✅ اصلاح متن توضیحی
        self.neg_growth_penalty_note = (
            "Zero-anchored normalized logistic penalty: exactly zero at non-negative growth; "
            "monotonically increases with negative-growth severity and asymptotically approaches the configured cap."
        )
        self.exclude_moderate_anomalies = _cfg(self.config, 'analyzers', 'exclude_moderate_anomalies', default=True)
        self.quality_policy = 'economic_component'

        self.negative_growth_threshold = self.tm.get_value("THR_GROWTH_NEGATIVE_PENALTY", default=0.0)

        self.growth_source_mapping = {
            "rev1": "smoothed_rev(1m,3m,5m,9m) با وزن‌های [0.1,0.4,0.3,0.2]",
            "rev3": "revenue_growth_3m (nominal)",
            "rev9": "revenue_growth_9m (nominal)",
            "vol": "sales_vol_growth_1..5 (nominal)",
            "prod": "prod_growth_1..5 (nominal)",
        }

        # DEFECT-CONFIRMED-06 / DECISION_SEMANTICS §C.3:
        #  - growth_decision_source is the DECLARED intent
        #  - growth_real_weight is the ACTUAL applied weight
        #  - They MUST stay consistent.
        self.growth_decision_source = _cfg(
            self.config, 'growth', 'growth_decision_source', default='nominal'
        )
        self.growth_real_weight = _cfg(
            self.config, 'growth', 'growth_real_weight', default=0.0
        )

        self.auto_enable_real_weight_inflation_threshold = _cfg(
            self.config, 'growth', 'auto_enable_real_weight_inflation_threshold', default=0.40
        )
        self.auto_enabled_real_weight = _cfg(
            self.config, 'growth', 'auto_enabled_real_weight', default=0.40
        )

        # §C.3.b: override policy controls auto-enable behavior.
        self.real_weight_override_policy = _cfg(
            self.config, 'growth', 'real_weight_override_policy', default='auto'
        )

        if self.real_weight_override_policy == 'never':
            # §C.3.b: disable real weight entirely; report honestly.
            self.growth_real_weight = 0.0
            self.growth_decision_source = 'nominal'
        elif self.growth_decision_source == 'real':
            self.growth_real_weight = 1.0
        elif self.growth_decision_source == 'hybrid':
            if self.growth_real_weight <= 0.0:
                self.growth_real_weight = 0.5
        else:
            self.growth_real_weight = 0.0

        # §C.3.a: auto-enable only when policy allows.
        if (self.real_weight_override_policy == 'auto'
                and self.growth_real_weight == 0.0
                and self.annual_inflation >= self.auto_enable_real_weight_inflation_threshold):
            self.growth_real_weight = self.auto_enabled_real_weight
            # §C.3.a: canonical source name for auto-enabled real weight.
            self.growth_decision_source = 'real_auto'
            logger.info(
                f"Auto-enabling real growth weight={self.growth_real_weight} "
                f"due to high inflation ({self.annual_inflation:.0%}); "
                f"growth_decision_source='real_auto'"
            )

    def _record_threshold(self, threshold_id, observed_value, evaluated, triggered,
                          effect_executed=False, effect_value=None, effect_id=None,
                          source_location=""):
        if self.runtime_collector:
            self.runtime_collector.observe_threshold(
                threshold_id=threshold_id,
                evaluated=evaluated,
                triggered=triggered,
                effect_executed=effect_executed,
                observed_value=observed_value,
                effect_value=effect_value,
                effect_id=effect_id,
                source_location=source_location
            )

    def _record_effect(self, effect_id, observed_magnitude, applied, numeric_impact=None,
                       source_threshold_id=None, source_location=""):
        if self.runtime_collector:
            self.runtime_collector.observe_effect(
                effect_id=effect_id,
                observed_magnitude=observed_magnitude,
                applied=applied,
                numeric_impact=numeric_impact,
                source_threshold_id=source_threshold_id,
                source_location=source_location
            )

    # ✅ حذف override _get_scoring_input (استفاده از BaseAnalyzer)

    # UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
    def _get_usable_value(self, data, field_name, default=None):
        if not BaseAnalyzer._is_metric_usable(data, field_name):
            return default
        return getattr(data, field_name, None)

    def _get_usable_series(self, data, prefix, count=5):
        vals = []
        for i in range(1, count + 1):
            field = f'{prefix}_{i}'
            if self._is_metric_usable(data, field):
                val = self._get_scoring_input(data, field)
                vals.append(val if val is not None else None)
            else:
                vals.append(None)
        return vals

    # UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
    def analyze(self, data: NormalizedStockData, derived: DerivedMetrics = None, data_trust: float = 50.0):
        if self.score_engine is None:
            raise RuntimeError("ScoreEngine not injected into GrowthAnalyzer")

        if getattr(data, '_missing_growth', False):
            diagnostic = self._build_diagnostic({}, 0.0, ['all_growth_fields'], 'growth')
            return {
                'score': 50.0,
                'details': {'diagnostic': diagnostic},
                'coverage': 0.0,
                'coverage_breakdown': {},
                'contribution': {},
                'diagnostic': diagnostic,
                'drivers': [],
                'raw_score': None,
                'calibration_detail': {'trace_steps': [], 'fallback_contracts': []},
                'trace_steps': [],
                'fallback_contracts': []
            }

        real_growth_output = self.real_growth_engine.compute(data)
        growth_quality_output = self.growth_quality_engine.compute(
            data,
            real_growth=real_growth_output,
            derived=derived
        )

        g1 = self._safe_value(self._get_scoring_input(data, 'revenue_growth_1m'), None)
        g3 = self._safe_value(self._get_scoring_input(data, 'revenue_growth_3m'), None)
        g5 = self._safe_value(self._get_scoring_input(data, 'revenue_growth_5m'), None)
        g9 = self._safe_value(self._get_scoring_input(data, 'revenue_growth_9m'), None)

        rg1 = g1
        rg3 = g3
        rg5 = g5
        rg9 = g9

        rg1_real = real_growth_output.real_revenue_growth_1m if real_growth_output else None
        rg3_real = real_growth_output.real_revenue_growth_3m if real_growth_output else None
        rg5_real = real_growth_output.real_revenue_growth_5m if real_growth_output else None
        rg9_real = real_growth_output.real_revenue_growth_9m if real_growth_output else None
        vol_real = real_growth_output.real_sales_volume_growth if real_growth_output else None
        prod_real = real_growth_output.real_production_growth if real_growth_output else None

        trace_steps = []
        fallback_contracts = []

        if self.growth_real_weight > 0.0:
            # ✅ PATCH-03 FIX (BUG-002a): mixing in log space
            # rg3/rg9 از _get_scoring_input → log1p(real)
            # rg3_real/rg9_real از RealGrowthEngine → raw real
            if rg1 is not None and rg1_real is not None:
                _rg1_real_log = float(np.sign(rg1_real) * np.log1p(abs(rg1_real)))
                rg1 = self.growth_real_weight * _rg1_real_log + (1 - self.growth_real_weight) * rg1
                trace_steps.append({
                    'stage': 'growth_real_adjust_rev1',
                    'nominal_logspace': g1,
                    'real_raw': rg1_real,
                    'real_logspace': _rg1_real_log,
                    'weight': self.growth_real_weight,
                })
            if rg3 is not None and rg3_real is not None:
                _rg3_real_log = float(np.sign(rg3_real) * np.log1p(abs(rg3_real)))
                rg3 = self.growth_real_weight * _rg3_real_log + (1 - self.growth_real_weight) * rg3
                trace_steps.append({
                    'stage': 'growth_real_adjust_rev3',
                    'nominal_logspace': g3,
                    'real_raw': rg3_real,
                    'real_logspace': _rg3_real_log,
                    'weight': self.growth_real_weight,
                })
            if rg5 is not None and rg5_real is not None:
                _rg5_real_log = float(np.sign(rg5_real) * np.log1p(abs(rg5_real)))
                rg5 = self.growth_real_weight * _rg5_real_log + (1 - self.growth_real_weight) * rg5
                trace_steps.append({
                    'stage': 'growth_real_adjust_rev5',
                    'nominal_logspace': g5,
                    'real_raw': rg5_real,
                    'real_logspace': _rg5_real_log,
                    'weight': self.growth_real_weight,
                })
            if rg9 is not None and rg9_real is not None:
                _rg9_trace = (getattr(real_growth_output, 'trace', {}) or {}).get('real_revenue_growth_9m', {})
                _rg9_status = _rg9_trace.get('assumption_status') if isinstance(_rg9_trace, dict) else None
                if _rg9_status == 'PROVISIONAL_REQUIRES_PRODUCER_CONFIRMATION':
                    trace_steps.append({
                        'stage': 'growth_real_adjust_rev9',
                        'nominal_logspace': g9,
                        'real_raw': rg9_real,
                        'weight': 0.0,
                        'applied': False,
                        'status': 'PROVISIONAL_SEMANTICS_NOT_USED_IN_CANONICAL_BLEND',
                    })
                else:
                    _rg9_real_log = float(np.sign(rg9_real) * np.log1p(abs(rg9_real)))
                    rg9 = self.growth_real_weight * _rg9_real_log + (1 - self.growth_real_weight) * rg9
                    trace_steps.append({
                        'stage': 'growth_real_adjust_rev9',
                        'nominal_logspace': g9,
                        'real_raw': rg9_real,
                        'real_logspace': _rg9_real_log,
                        'weight': self.growth_real_weight,
                        'applied': True,
                    })

        available_vals = []
        available_weights = []
        available_rels = []
        if rg1 is not None:
            available_vals.append(max(rg1, self.adj_g1_cap) if self.adj_g1_cap is not None else rg1)
            available_weights.append(self.smooth_w[0])
            available_rels.append(self._get_field_reliability(data, 'revenue_growth_1m'))
        if rg3 is not None:
            available_vals.append(rg3)
            available_weights.append(self.smooth_w[1])
            available_rels.append(self._get_field_reliability(data, 'revenue_growth_3m'))
        if rg5 is not None:
            available_vals.append(rg5)
            available_weights.append(self.smooth_w[2])
            available_rels.append(self._get_field_reliability(data, 'revenue_growth_5m'))
        if rg9 is not None:
            available_vals.append(rg9)
            available_weights.append(self.smooth_w[3])
            available_rels.append(self._get_field_reliability(data, 'revenue_growth_9m'))

        smoothed_rev = None
        rev_aggregate_rel = 0.5
        input_sources_rev1 = []
        if available_vals:
            total_w = sum(available_weights)
            smoothed_rev = sum(w * v for w, v in zip(available_weights, available_vals)) / total_w
            completeness = len(available_vals) / 4.0
            if available_rels:
                rev_aggregate_rel = sum(w * r for w, r in zip(available_weights, available_rels)) / total_w
            else:
                rev_aggregate_rel = 0.5
            rev_aggregate_rel = rev_aggregate_rel * completeness
            if rg1 is not None:
                input_sources_rev1.append('revenue_growth_1m')
            if rg3 is not None:
                input_sources_rev1.append('revenue_growth_3m')
            if rg5 is not None:
                input_sources_rev1.append('revenue_growth_5m')
            if rg9 is not None:
                input_sources_rev1.append('revenue_growth_9m')

        vol_growth = self._get_usable_series(data, 'sales_vol_growth', 5)
        prod_growth = self._get_usable_series(data, 'prod_growth', 5)
        rev_growth = self._get_usable_series(data, 'rev_growth', 5)

        aligned_vol = []
        aligned_rev = []
        for v, r in zip(vol_growth, rev_growth):
            if v is not None and r is not None:
                aligned_vol.append(v)
                aligned_rev.append(r)

        avg_vol = np.mean(aligned_vol) if aligned_vol else None
        avg_prod = np.mean([p for p in prod_growth if p is not None]) if any(p is not None for p in prod_growth) else None

        if self.growth_real_weight > 0.0:
            # ✅ PATCH-03 FIX (BUG-002b): mixing in log space
            if avg_vol is not None and vol_real is not None:
                _vol_real_log = float(np.sign(vol_real) * np.log1p(abs(vol_real)))
                avg_vol = self.growth_real_weight * _vol_real_log + (1 - self.growth_real_weight) * avg_vol
                trace_steps.append({
                    'stage': 'growth_real_adjust_volume',
                    'nominal_avg_logspace': avg_vol,
                    'real_raw': vol_real,
                    'real_logspace': _vol_real_log,
                    'weight': self.growth_real_weight,
                })
            if avg_prod is not None and prod_real is not None:
                _prod_real_log = float(np.sign(prod_real) * np.log1p(abs(prod_real)))
                avg_prod = self.growth_real_weight * _prod_real_log + (1 - self.growth_real_weight) * avg_prod
                trace_steps.append({
                    'stage': 'growth_real_adjust_prod',
                    'nominal_avg_logspace': avg_prod,
                    'real_raw': prod_real,
                    'real_logspace': _prod_real_log,
                    'weight': self.growth_real_weight,
                })

        components = {}
        contributions_raw = {}
        missing_fields = []
        data_conditions = []

        if smoothed_rev is not None:
            _rev1_c = self.score_engine.score_canonical(value=smoothed_rev, metric_key='growth.rev1.smoothed', midpoint=0, steepness=self.rev_steep[0], min_score=10, max_score=90)
            s_raw = _rev1_c['score']
            components['rev1'] = {
                'score': round(s_raw, 2),
                'original_weight': self.weights['rev1'],
                'reliability': rev_aggregate_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                '_completeness': len(available_vals) / 4.0,
                'calculation': _rev1_c['trace'],
            }
            contributions_raw['rev1'] = s_raw
        else:
            missing_fields.append('revenue_growth_1m')

        if rg3 is not None:
            rel = self._get_field_reliability(data, 'revenue_growth_3m')
            _rev3_c = self.score_engine.score_canonical(value=rg3, metric_key='growth.rev3', midpoint=0, steepness=self.rev_steep[1], min_score=10, max_score=90)
            s_raw = _rev3_c['score']
            components['rev3'] = {
                'score': round(s_raw, 2),
                'original_weight': self.weights['rev3'],
                'reliability': rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'calculation': _rev3_c['trace'],
            }
            contributions_raw['rev3'] = s_raw
        else:
            missing_fields.append('revenue_growth_3m')

        if rg9 is not None:
            rel = self._get_field_reliability(data, 'revenue_growth_9m')
            _rev9_c = self.score_engine.score_canonical(value=rg9, metric_key='growth.rev9', midpoint=0, steepness=self.rev_steep[2], min_score=10, max_score=90)
            s_raw = _rev9_c['score']
            components['rev9'] = {
                'score': round(s_raw, 2),
                'original_weight': self.weights['rev9'],
                'reliability': rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'calculation': _rev9_c['trace'],
            }
            contributions_raw['rev9'] = s_raw
        else:
            missing_fields.append('revenue_growth_9m')

        if aligned_vol:
            vol_rels = []
            for i in range(1, 6):
                field = f'sales_vol_growth_{i}'
                if self._is_metric_usable(data, field) and self._get_scoring_input(data, field) is not None:
                    vol_rels.append(self._get_field_reliability(data, field))
            avg_vol_rel = np.mean(vol_rels) if vol_rels else 0.5
            vol_completeness = len(vol_rels) / 5.0
            avg_vol_rel = avg_vol_rel * vol_completeness
            vol_steep = self.rev_steep[3] if len(self.rev_steep) > 3 else self.rev_steep[-1]
            _vol_c = self.score_engine.score_canonical(value=avg_vol, metric_key='growth.vol', midpoint=0, steepness=vol_steep, min_score=10, max_score=90)
            s_raw = _vol_c['score']
            components['vol'] = {
                'score': round(s_raw, 2),
                'original_weight': self.weights['vol'],
                'reliability': avg_vol_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                '_completeness': vol_completeness,
                'calculation': _vol_c['trace'],
            }
            contributions_raw['vol'] = s_raw
        else:
            missing_fields.append('sales_vol_growth')

        if prod_growth and any(p is not None for p in prod_growth):
            prod_rels = []
            for i in range(1, 6):
                field = f'prod_growth_{i}'
                if self._is_metric_usable(data, field) and self._get_scoring_input(data, field) is not None:
                    prod_rels.append(self._get_field_reliability(data, field))
            avg_prod_rel = np.mean(prod_rels) if prod_rels else 0.5
            prod_completeness = len(prod_rels) / 5.0
            avg_prod_rel = avg_prod_rel * prod_completeness
            prod_steep = self.rev_steep[4] if len(self.rev_steep) > 4 else self.rev_steep[-1]
            _prod_c = self.score_engine.score_canonical(value=avg_prod, metric_key='growth.prod', midpoint=0, steepness=prod_steep, min_score=10, max_score=90)
            s_raw = _prod_c['score']
            components['prod'] = {
                'score': round(s_raw, 2),
                'original_weight': self.weights['prod'],
                'reliability': avg_prod_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                '_completeness': prod_completeness,
                'calculation': _prod_c['trace'],
            }
            contributions_raw['prod'] = s_raw
        else:
            missing_fields.append('prod_growth')

        quality_score_from_engine = growth_quality_output.quality_score if growth_quality_output else None
        quality_weight = (growth_quality_output.confidence_score / 100.0 * self.q_score_weight) if growth_quality_output else 0.0
        quality_weight = min(self.max_quality_weight, max(self.min_quality_weight, quality_weight))

        # B2.10: growth-quality / stability is a separate diagnostic and
        # risk input, not a second economic-score component inside Growth.
        # The previous quality subcomponent mixed consistency/persistence
        # into the growth-rate module while RiskEngine and ConstraintEngine
        # already consumed growth_stability. Keep the measurement visible,
        # but do not apply it again to the Growth module score.
        growth_quality_diagnostic = {
            'status': 'DIAGNOSTIC_ONLY_SEPARATE_FROM_GROWTH_SCORE',
            'score': round(quality_score_from_engine, 2) if quality_score_from_engine is not None else None,
            'candidate_weight_not_applied': round(float(quality_weight), 4),
            'applied_to_growth_score': False,
            'separate_risk_source': 'derived_metrics.growth_stability',
        }

        total_original_all = sum(self.weights.values())
        coverage_all = self._compute_effective_coverage(components, total_original_all)
        coverage_all = min(1.0, max(0.0, coverage_all))

        components, _ = self._normalize_weights(components)
        raw_score_all = self._compute_raw_score(components)
        pre_penalty_score = self._finalize_score(raw_score_all, coverage_all)

        # B2.10: penalty is evaluated against average monthly real growth
        # where confirmed 3m/5m semantics are available. 9m semantics remain
        # provisional and are excluded from this decision-grade reference.
        # The module may still display 9m nominal growth as a separate input.
        penalty_reference_source = None
        _real_penalty_values = []
        _nominal_penalty_values = []
        if self.growth_real_weight > 0.0:
            for _horizon, _value in (("3m", rg3_real), ("5m", rg5_real)):
                if isinstance(_value, (int, float)) and math.isfinite(float(_value)) and _value > -1.0:
                    _real_penalty_values.append((
                        _horizon,
                        float(np.sign(_value) * np.log1p(abs(_value)))
                    ))
        if _real_penalty_values:
            avg_growth = sum(v for _, v in _real_penalty_values) / len(_real_penalty_values)
            penalty_reference_source = (
                "mean_real_3m_5m" if len(_real_penalty_values) == 2
                else f"real_{_real_penalty_values[0][0]}_only"
            )
        else:
            for _horizon, _value in (("3m", rg3), ("5m", rg5)):
                if isinstance(_value, (int, float)) and math.isfinite(float(_value)):
                    _nominal_penalty_values.append((_horizon, float(_value)))
            if _nominal_penalty_values:
                avg_growth = sum(v for _, v in _nominal_penalty_values) / len(_nominal_penalty_values)
                penalty_reference_source = (
                    "mean_nominal_3m_5m_fallback" if len(_nominal_penalty_values) == 2
                    else f"nominal_{_nominal_penalty_values[0][0]}_only"
                )
            elif rg1 is not None:
                avg_growth = float(rg1)
                penalty_reference_source = "nominal_1m_fallback"
            else:
                avg_growth = None
                penalty_reference_source = None

        penalty_rate = 0.0
        penalty_factor = 1.0
        final_growth = pre_penalty_score

        neg_growth_triggered = avg_growth is not None and avg_growth < self.negative_growth_threshold
        self._record_threshold(
            threshold_id="THR_GROWTH_NEGATIVE_PENALTY",
            observed_value=avg_growth,
            evaluated=avg_growth is not None,
            triggered=neg_growth_triggered,
            effect_executed=neg_growth_triggered,
            effect_value=final_growth if neg_growth_triggered else None,
            effect_id="EFF_GROWTH_NEGATIVE_PENALTY",
            source_location="analyzers.py::GrowthAnalyzer.analyze"
        )

        if neg_growth_triggered:
            penalty_rate = _negative_growth_penalty_rate(
                avg_growth, self.neg_growth_mid, self.neg_growth_steep,
                self.neg_growth_penalty_max
            )
            penalty_factor = 1.0 - penalty_rate
            final_growth = pre_penalty_score * penalty_factor
            self._record_effect(
                effect_id="EFF_GROWTH_NEGATIVE_PENALTY",
                observed_magnitude=final_growth,
                applied=True,
                numeric_impact=final_growth - pre_penalty_score,
                source_threshold_id="THR_GROWTH_NEGATIVE_PENALTY",
                source_location="analyzers.py::GrowthAnalyzer.analyze"
            )
            penalty_delta = final_growth - pre_penalty_score
            trace_steps.append({
                'stage': 'negative_growth_penalty',
                'avg_growth': avg_growth,
                'reference_source': penalty_reference_source,
                'penalty_rate': penalty_rate,
                'penalty_factor': penalty_factor,
                'before': pre_penalty_score,
                'after': final_growth,
                'delta': penalty_delta,
                'note': 'final_growth = pre_penalty_score * (1 - penalty_rate)',
                'formula': 'mean confirmed real average-monthly 3m/5m log-rates; otherwise available confirmed real horizon; nominal 3m/5m fallback; then nominal 1m fallback; apply zero-anchored logistic penalty',
                'min_rate': self.neg_growth_penalty_min,  # now 0.0
                'max_rate': self.neg_growth_penalty_max,
            })

        final_growth = max(0, min(100, final_growth))

        contribution = self._build_contribution(contributions_raw, components)

        coverage_breakdown = {}
        for key, comp in components.items():
            if key.startswith('_'):
                continue
            coverage_breakdown[key] = {
                'present': comp.get('score') is not None,
                'original_weight': comp.get('original_weight', 0.0),
                'reliability': comp.get('reliability', 1.0),
                'effective_weight': comp.get('effective_weight', 0.0),
                'normalized_weight': comp.get('normalized_weight', 0.0),
            }

        extra_notes = []
        growth_cons = derived.growth_consistency if derived is not None else None
        growth_consistency_trace = derived._trace.get('growth_consistency', {}) if derived else {}

        # ✅ E-4: threshold sourced from registry (THR_GROWTH_CONSISTENCY_LOW)
        _growth_cons_low = self.tm.get_value(
            "THR_GROWTH_CONSISTENCY_LOW", default=0.15
        )
        if growth_cons is not None and growth_cons < _growth_cons_low:
            extra_notes.append(
                f"پایداری رشد بسیار پایین است (consistency={growth_cons:.2f}). "
                f"این می‌تواند نشان‌دهندهٔ نوسان شدید در عملکرد دوره‌ای شرکت باشد."
            )

        if avg_growth is not None and avg_growth < -0.1:
            data_conditions.append('negative_growth')

        growth_weaknesses_notes = []
        if quality_score_from_engine is not None and quality_score_from_engine < 60:
            growth_weaknesses_notes.append(
                f"کیفیت رشد پایین است (quality_score={quality_score_from_engine:.1f})."
            )
        if growth_quality_output is not None:
            if getattr(growth_quality_output, 'volume_reliance_critical', False):
                growth_weaknesses_notes.append(
                    "اتکای بیش از حد به حجم فروش (volume_reliance_critical) شناسایی شده است."
                )
            consistency = getattr(growth_quality_output, 'consistency_score', None)
            if consistency is not None and consistency < 30:
                growth_weaknesses_notes.append(
                    f"پایداری رشد بسیار پایین است (consistency={consistency:.1f})."
                )
            persistence = getattr(growth_quality_output, 'persistence_score', None)
            if persistence is not None and persistence < 30:
                growth_weaknesses_notes.append(
                    f"تداوم رشد ضعیف است (persistence={persistence:.1f})."
                )
        extra_notes.extend(growth_weaknesses_notes)

        field_names = ['revenue_growth_1m', 'revenue_growth_3m', 'revenue_growth_5m', 'revenue_growth_9m',
                       'sales_vol_growth_1', 'sales_vol_growth_2', 'sales_vol_growth_3', 'sales_vol_growth_4', 'sales_vol_growth_5',
                       'prod_growth_1', 'prod_growth_2', 'prod_growth_3', 'prod_growth_4', 'prod_growth_5',
                       'rev_growth_1', 'rev_growth_2', 'rev_growth_3', 'rev_growth_4', 'rev_growth_5']
        mod_conf = self._compute_module_confidence(data, field_names, missing_fields, coverage_all)

        diagnostic = self._build_diagnostic(
            contribution, coverage_all, missing_fields, 'growth', mod_conf, data,
            data_conditions, extra_notes=extra_notes
        )

        # ✅ P1-AN-003: افزودن ضعف‌های رشد بر اساس شواهد واقعی
        growth_weakness_extra = []
        if quality_score_from_engine is not None and quality_score_from_engine < 40:
            growth_weakness_extra.append(f"کیفیت رشد پایین: {quality_score_from_engine:.1f}")
        if growth_cons is not None and growth_cons < 0.35:
            growth_weakness_extra.append(f"پایداری رشد پایین: {growth_cons:.2f}")
        if rg3 is not None and rg3 < 0:
            growth_weakness_extra.append(f"رشد سه‌ماهه منفی: {rg3*100:.1f}%")
        if rg9 is not None and rg9 < 0:
            growth_weakness_extra.append(f"رشد نه‌ماهه منفی: {rg9*100:.1f}%")
        if avg_vol is not None and avg_vol < 0:
            growth_weakness_extra.append(f"رشد حجم فروش منفی: {avg_vol*100:.1f}%")
        if avg_prod is not None and avg_prod < 0:
            growth_weakness_extra.append(f"رشد تولید منفی: {avg_prod*100:.1f}%")

        for w in growth_weakness_extra:
            if not any(item['field'] == w for item in diagnostic['weaknesses']):
                diagnostic['weaknesses'].append({'field': w, 'impact': 0})
                diagnostic['explainable']['weaknesses_text'].append(w)

        drivers = [{'field': _translate_key(k), 'impact': v, 'direction': 'positive' if v > 0 else 'negative', 'driver_type': 'economic'}
                   for k, v in contribution.items() if abs(v) > 0.001]

        if penalty_rate > 0:
            drivers.append({
                'field': 'negative_growth_penalty',
                'impact': round(final_growth - pre_penalty_score, 2),
                'direction': 'negative',
                'driver_type': 'calibration'
            })

        # ✅ NEW: Deduplicate drivers
        drivers = self._deduplicate_drivers(drivers)

        calibration_detail = self._build_calibration_detail(components, contributions_raw)
        calibration_detail['quality'] = {
            'raw_score': round(quality_score_from_engine, 1) if quality_score_from_engine is not None else None,
            'candidate_weight_not_applied': round(quality_weight, 3),
            'applied_weight': 0.0,
            'reliability': round(growth_quality_output.confidence_score / 100.0, 3) if growth_quality_output else 0.0,
            'contribution': 0.0,
            'applied_to_growth_score': False,
            'dedup_group_id': 'growth_quality',
            'policy': 'diagnostic_only_separate_from_growth_score'
        }
        calibration_detail['growth_consistency_trace'] = growth_consistency_trace
        calibration_detail['anomaly_policy'] = 'exclude_moderate' if self.exclude_moderate_anomalies else 'reliability_weighted'
        calibration_detail['growth_source_mapping'] = self.growth_source_mapping
        _missing_penalty_horizons = [
            name for name, value in (("3m", rg3_real if self.growth_real_weight > 0 else rg3),
                                     ("5m", rg5_real if self.growth_real_weight > 0 else rg5))
            if value is None
        ]
        if avg_growth is None:
            _penalty_evaluation_status = "NOT_EVALUATED_NO_VALID_GROWTH_HORIZON"
        elif neg_growth_triggered and _missing_penalty_horizons:
            _penalty_evaluation_status = "APPLIED_USING_AVAILABLE_HORIZONS"
        elif neg_growth_triggered:
            _penalty_evaluation_status = "APPLIED"
        elif _missing_penalty_horizons:
            _penalty_evaluation_status = "EVALUATED_NOT_TRIGGERED_USING_AVAILABLE_HORIZONS"
        else:
            _penalty_evaluation_status = "EVALUATED_NOT_TRIGGERED"
        if _missing_penalty_horizons:
            trace_steps.append({
                "stage": "negative_growth_penalty_evaluation",
                "status": _penalty_evaluation_status,
                "missing_horizons": list(_missing_penalty_horizons),
                "reference_source": penalty_reference_source,
                "reason": "confirmed 3m/5m average-monthly horizons are used; provisional 9m is excluded from penalty reference",
                "scoring_changed": bool(neg_growth_triggered),
            })
        calibration_detail['negative_growth_penalty'] = {
            'status': _penalty_evaluation_status,
            'missing_horizons': list(_missing_penalty_horizons),
            'reference_source': penalty_reference_source,
            'avg_growth': avg_growth,
            'penalty_rate': round(penalty_rate, 4),
            'penalty_factor': round(penalty_factor, 4),
            'impact': round(final_growth - pre_penalty_score, 2),
            'note': self.neg_growth_penalty_note,
            'formula': 'mean confirmed real average-monthly 3m/5m log-rates; otherwise available confirmed real horizon; nominal 3m/5m fallback; then nominal 1m fallback; apply zero-anchored logistic penalty',
            'min_rate': self.neg_growth_penalty_min,  # now 0.0
            'max_rate': self.neg_growth_penalty_max,
            # Patch17 is a shadow candidate, not an OOS-validated replacement.
            # Historical v53 IC evidence belongs to the legacy curve only.
            '_intentional_inversion': False,
            '_candidate_validation_status': 'SHADOW_NOT_OOS_VALIDATED',
            '_historical_legacy_reference': (
                'Legacy inverted curve: IC=+0.135; no-penalty=+0.062; '
                'direct fixed-direction experiment=+0.024 on 53 symbols. '
                'These results do not validate the Patch17 candidate.'
            ),
        }
        calibration_detail['trace_steps'] = trace_steps
        calibration_detail['fallback_contracts'] = [format_fallback_for_audit(fb) for fb in fallback_contracts]
        calibration_detail['real_growth'] = real_growth_output.to_dict() if real_growth_output else {}
        calibration_detail['growth_quality'] = growth_quality_output.to_dict() if growth_quality_output else {}
        calibration_detail['growth_quality_score_diagnostic'] = growth_quality_diagnostic
        calibration_detail['growth_scoring_basis'] = self.growth_decision_source
        calibration_detail['growth_real_weight'] = self.growth_real_weight

        _real_growth_trace = getattr(real_growth_output, 'trace', {}) if real_growth_output else {}
        _real_growth_semantics = {}
        if isinstance(_real_growth_trace, dict):
            for _horizon in ('real_revenue_growth_1m', 'real_revenue_growth_3m',
                             'real_revenue_growth_5m', 'real_revenue_growth_9m'):
                _entry = _real_growth_trace.get(_horizon)
                if isinstance(_entry, dict):
                    _real_growth_semantics[_horizon] = {
                        k: _entry.get(k) for k in (
                            'formula', 'input_semantics', 'assumption_status',
                            'window_months', 'monthly_inflation', 'monthly_inflation_decimal_text'
                        ) if k in _entry
                    }

        details = {
            'pre_quality_score': round(pre_penalty_score, 1),
            'quality_score': round(quality_score_from_engine, 1) if quality_score_from_engine is not None else None,
            'quality_details': growth_quality_output.to_dict() if growth_quality_output else {},
            'dynamic_q_weight': 0.0,
            'dynamic_q_weight_candidate_not_applied': round(quality_weight, 3),
            'growth_quality_score_diagnostic': growth_quality_diagnostic,
            'growth_trace': {
                'pre_quality_score': round(pre_penalty_score, 2),
                'quality_score': round(quality_score_from_engine, 2) if quality_score_from_engine is not None else None,
                'quality_weight': 0.0,
                'quality_weight_candidate_not_applied': round(quality_weight, 3),
                'quality_component_applied': False,
                'raw_score_all': round(raw_score_all, 2) if raw_score_all is not None else None,
                'coverage_all': round(coverage_all, 3),
                'pre_penalty_score': round(pre_penalty_score, 2),
                'penalty_rate': round(penalty_rate, 3),
                'penalty_factor': round(penalty_factor, 3),
                'final_growth': round(final_growth, 2)
            },
            'negative_growth_penalty': calibration_detail['negative_growth_penalty'],
            'rg3': rg3,
            'rg9': rg9,
            'diagnostic': diagnostic,
            'growth_consistency_trace': growth_consistency_trace,
            'anomaly_policy': calibration_detail['anomaly_policy'],
            'growth_source_mapping': self.growth_source_mapping,
            'growth_input_sources': input_sources_rev1,
            'growth_mapping_validation': {
                "status": "ok",
                "missing_keys": [],
                "missing_sources": {},
                "note": "GrowthAnalyzer scores growth rates; GrowthQualityEngine remains diagnostic-only and stability is handled independently by RiskEngine/ConstraintEngine"
            },
            'real_growth': real_growth_output.to_dict() if real_growth_output else {},
            'real_growth_semantics': _real_growth_semantics,
            'growth_quality': growth_quality_output.to_dict() if growth_quality_output else {},
        }

        # P0-2c: expose component details (calculation traces) for Mode A
        _component_details = {
            k: v for k, v in components.items()
            if not k.startswith('_') and isinstance(v, dict)
        }
        return {
            'score': final_growth,
            'coverage': coverage_all,
            'coverage_breakdown': coverage_breakdown,
            'details': details,
            'component_details': _component_details,
            'raw_score': raw_score_all,
            'contribution': contribution,
            'diagnostic': diagnostic,
            'drivers': drivers,
            'calibration_detail': calibration_detail,
            'trace_steps': trace_steps,
            'fallback_contracts': fallback_contracts
        }


# ======================================================================
# FinancialHealthAnalyzer
# ======================================================================
class FinancialHealthAnalyzer(BaseAnalyzer):
    def __init__(self, threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()

        original_weights = _cfg(self.config, 'weights', 'financial_health_original_weights', default={
            "debt_asset": 0.45,
            "icr": 0.55
        })
        diagnostic_weights = _cfg(self.config, 'weights', 'financial_health_diagnostic_weights', default={
            "debt_equity": 0.3125,
            "note": "debt_equity is diagnostic-only and does not participate in scoring."
        })
        self.debt_equity_original_weight = diagnostic_weights.get('debt_equity', 0.3125)

        total_active = original_weights.get('debt_asset', 0.45) + original_weights.get('icr', 0.55)
        if total_active == 0:
            total_active = 1.0
        weights = {
            'debt_asset': original_weights.get('debt_asset', 0.45) / total_active,
            'icr': original_weights.get('icr', 0.55) / total_active,
            'debt_equity': 0.0
        }
        super().__init__(self.config, weights)

        self.debt_high_threshold = self.tm.get_value("THR_DEBT_ASSET_FH_HIGH", default=0.65)
        self.debt_moderate_threshold = _cfg(self.config, 'financial_health', 'debt_asset_moderate_threshold', default=0.50)

        self.da_mid = _cfg(self.config, 'financial_health', 'debt_asset_midpoint', default=0.40)
        self.da_steep = _cfg(self.config, 'financial_health', 'debt_asset_steepness', default=-6.0)
        self.de_mid = _cfg(self.config, 'financial_health', 'debt_equity_midpoint', default=0.6)
        self.de_steep = _cfg(self.config, 'financial_health', 'debt_equity_steepness', default=-3.0)
        self.icr_mid = _cfg(self.config, 'financial_health', 'icr_midpoint', default=3.0)
        self.icr_steep = _cfg(self.config, 'financial_health', 'icr_steepness', default=0.8)
        self.cap_high = _cfg(self.config, 'financial_health', 'debt_asset_cap_high', default=0.70)
        self.cap_medium = _cfg(self.config, 'financial_health', 'debt_asset_cap_medium', default=0.55)
        self.default_score = _cfg(self.config, 'financial_health', 'default_score', default=10)
        self.debt_equity_scoring = 'diagnostic_only'

        self.debt_equity_extreme_threshold = _cfg(
            self.config, 'financial_health', 'debt_equity_extreme_threshold', default=3.0
        )
        self.debt_equity_high_threshold = _cfg(
            self.config, 'financial_health', 'debt_equity_high_threshold', default=2.0
        )
        self.debt_equity_extreme_cap = _cfg(
            self.config, 'financial_health', 'debt_equity_extreme_cap', default=25
        )
        self.debt_equity_high_cap = _cfg(
            self.config, 'financial_health', 'debt_equity_high_cap', default=40
        )

        self.icr_missing_neutral_debt_threshold = _cfg(
            self.config, 'financial_health', 'icr_missing_neutral_debt_threshold', default=0.40
        )
        self.icr_missing_neutral_score = _cfg(
            self.config, 'financial_health', 'icr_missing_neutral_score', default=50.0
        )
        self.icr_missing_neutral_reliability = _cfg(
            self.config, 'financial_health', 'icr_missing_neutral_reliability', default=0.5
        )

    def _record_threshold(self, threshold_id, observed_value, evaluated, triggered,
                          effect_executed=False, effect_value=None, effect_id=None,
                          source_location=""):
        if self.runtime_collector:
            self.runtime_collector.observe_threshold(
                threshold_id=threshold_id,
                evaluated=evaluated,
                triggered=triggered,
                effect_executed=effect_executed,
                observed_value=observed_value,
                effect_value=effect_value,
                effect_id=effect_id,
                source_location=source_location
            )

    def _record_effect(self, effect_id, observed_magnitude, applied, numeric_impact=None,
                       source_threshold_id=None, source_location=""):
        if self.runtime_collector:
            self.runtime_collector.observe_effect(
                effect_id=effect_id,
                observed_magnitude=observed_magnitude,
                applied=applied,
                numeric_impact=numeric_impact,
                source_threshold_id=source_threshold_id,
                source_location=source_location
            )

    # UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
    def analyze(self, data: NormalizedStockData, derived: DerivedMetrics = None, data_trust: float = 50.0):
        if self.score_engine is None:
            raise RuntimeError("ScoreEngine not injected into FinancialHealthAnalyzer")
        components = {}
        contributions_raw = {}
        missing_fields = []
        data_conditions = []
        icr_fallback_used = False
        fallback_contracts = []

        # ✅ استفاده از _get_scoring_input به جای _get_usable_value
        da = self._safe_value(self._get_scoring_input(data, 'debt_to_asset'), None)
        if da is not None and self._is_metric_usable(data, 'debt_to_asset'):
            debt_high_triggered = da > self.debt_high_threshold
            self._record_threshold(
                threshold_id="THR_DEBT_ASSET_FH_HIGH",
                observed_value=da,
                evaluated=True,
                triggered=debt_high_triggered,
                effect_executed=debt_high_triggered,
                effect_value=30 if debt_high_triggered else None,
                effect_id="EFF_FH_DEBT_HIGH_CAP",
                source_location="analyzers.py::FinancialHealthAnalyzer.analyze"
            )
            da_rel = self._get_field_reliability(data, 'debt_to_asset')

            _da_sigmoid_input = abs(self.da_steep) * (da - self.da_mid)
            _da_sigmoid_output = 1.0 / (1.0 + np.exp(-_da_sigmoid_input))
            ds_raw = 90 - 80 * _da_sigmoid_output
            ds_raw = max(10, min(90, ds_raw))
            _da_calc = {
                'method': 'analytical_sigmoid',
                'formula': '90 - 80 / (1 + exp(-|steepness| * (value - midpoint)))',
                'input_value': float(da),
                'midpoint': self.da_mid,
                'steepness': self.da_steep,
                'sigmoid_input': float(_da_sigmoid_input),
                'sigmoid_output': float(_da_sigmoid_output),
                'raw_score': float(ds_raw),
                'cap_applied': False,
                'final_score': float(ds_raw),
            }

            if debt_high_triggered:
                ds_raw_before = ds_raw
                ds_raw = min(ds_raw, 30)
                _da_calc['cap_applied'] = True
                _da_calc['cap_value'] = 30
                _da_calc['final_score'] = float(ds_raw)
                data_conditions.append('high_debt')
                self._record_effect(
                    effect_id="EFF_FH_DEBT_HIGH_CAP",
                    observed_magnitude=30,
                    applied=True,
                    numeric_impact=ds_raw - ds_raw_before,
                    source_threshold_id="THR_DEBT_ASSET_FH_HIGH",
                    source_location="analyzers.py::FinancialHealthAnalyzer.analyze"
                )
            elif da > self.debt_moderate_threshold:
                ds_raw = min(ds_raw, 50)
                _da_calc['cap_applied'] = True
                _da_calc['cap_value'] = 50
                _da_calc['final_score'] = float(ds_raw)

            components['debt_asset'] = {
                'score': round(ds_raw, 2),
                'original_weight': self.weights['debt_asset'],
                'reliability': da_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'dedup_group_id': 'capital_structure_debt',
                'calculation': _da_calc,
            }
            contributions_raw['debt_asset'] = ds_raw
        else:
            missing_fields.append('debt_to_asset')

        de = self._safe_value(self._get_scoring_input(data, 'debt_to_equity'), None)
        if de is not None and self._is_metric_usable(data, 'debt_to_equity'):
            de_rel = self._get_field_reliability(data, 'debt_to_equity')
            _de_c = self.score_engine.score_canonical(
                value=de, metric_key='financial_health.debt_equity',
                midpoint=self.de_mid, steepness=abs(self.de_steep),
                min_score=10, max_score=90,
                direction=ScoreDirection.LOWER_BETTER)
            ds2_raw = _de_c['score']
            _de_cap_applied = False
            _de_cap_value = None
            if de > self.debt_equity_extreme_threshold:
                ds2_raw = min(ds2_raw, self.debt_equity_extreme_cap)
                data_conditions.append('extreme_leverage')
            elif de > self.debt_equity_high_threshold:
                ds2_raw = min(ds2_raw, self.debt_equity_high_cap)
            components['debt_equity'] = {
                'score': round(ds2_raw, 2),
                'original_weight': self.debt_equity_original_weight,
                'reliability': de_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                # M-4 FIX: explicit weight_used marker so AI consumers do
                # not misinterpret original_weight=0.3125 as an active
                # contribution. See DECISION_SEMANTICS for diagnostic_only.
                'weight_used': False,
                'weight_used_note': (
                    'diagnostic_only — original_weight is retained '
                    'for transparency but does NOT participate in scoring'
                ),
                '_diagnostic_only': True,
                'dedup_group_id': 'capital_structure_debt',
                'calculation': {'base': _de_c['trace'], 'cap_applied': _de_cap_applied, 'cap_value': _de_cap_value, 'final_score': round(ds2_raw, 2)},
            }
            contributions_raw['debt_equity'] = ds2_raw

        icr = self._safe_value(self._get_scoring_input(data, 'interest_coverage_ratio'), None)
        if icr is not None and self._is_metric_usable(data, 'interest_coverage_ratio'):
            icr_rel = self._get_field_reliability(data, 'interest_coverage_ratio')
            if icr > 0:
                _icr_c = self.score_engine.score_canonical(
                    value=icr, metric_key='financial_health.icr',
                    midpoint=self.icr_mid, steepness=self.icr_steep,
                    min_score=10, max_score=90)
                icr_raw = _icr_c['score']
                _icr_calc = _icr_c['trace']
            else:
                icr_raw = self.default_score
                _icr_calc = {'method': 'default_for_non_positive_icr', 'default_score': self.default_score, 'icr_value': icr}
            components['icr'] = {
                'score': round(icr_raw, 2),
                'original_weight': self.weights['icr'],
                'reliability': icr_rel,
                'effective_weight': 0.0,
                'normalized_weight': 0.0,
                'calculation': _icr_calc,
            }
            contributions_raw['icr'] = icr_raw
        else:
            if da is not None and da < self.icr_missing_neutral_debt_threshold:
                # ✅ NEW: Fallback Contract برای ICR Missing Neutral
                icr_fb = create_fallback(
                    fallback_id="ICR_MISSING_NEUTRAL_FALLBACK",
                    reason="missing_interest_coverage_ratio_with_low_debt",
                    source="analyzers.FinancialHealthAnalyzer",
                    default_value=self.icr_missing_neutral_score,
                    reliability_penalty=1.0 - self.icr_missing_neutral_reliability,
                    numeric_effect=None,
                    debt_to_asset=da,
                    debt_threshold=self.icr_missing_neutral_debt_threshold,
                    field_name='interest_coverage_ratio',
                    config_key='financial_health.icr_missing_neutral_score'
                )
                
                record_fallback(self.runtime_collector, icr_fb)
                fallback_contracts.append(icr_fb)
                
                icr_fallback_used = True
                icr_fallback_score = self.icr_missing_neutral_score
                icr_fallback_rel = self.icr_missing_neutral_reliability

                components['icr'] = {
                    'score': round(icr_fallback_score, 2),
                    'original_weight': self.weights['icr'],
                    'reliability': icr_fallback_rel,
                    'effective_weight': 0.0,
                    'normalized_weight': 0.0,
                    '_fallback': True,
                    '_fallback_id': icr_fb.fallback_id,
                    '_fallback_trace_id': icr_fb.trace_id,
                    '_fallback_reason': (
                        f"interest_coverage_ratio missing; "
                        f"neutral score={icr_fallback_score} with reduced reliability={icr_fallback_rel} "
                        f"because debt_to_asset={da:.2f} is below threshold={self.icr_missing_neutral_debt_threshold} "
                        f"[Fallback ID: {icr_fb.fallback_id}, Trace: {icr_fb.trace_id}]"
                    )
                }
                contributions_raw['icr'] = icr_fallback_score
                data_conditions.append('missing_icr_low_debt_neutral_fallback')
            else:
                missing_fields.append('interest_coverage_ratio')

        total_original = sum(self.weights.values())
        coverage = self._compute_effective_coverage(components, total_original)
        coverage = min(1.0, max(0.0, coverage))

        components, total_effective = self._normalize_weights(components)
        raw_score = self._compute_raw_score(components)

        final_score = self._finalize_score(raw_score, coverage)

        contribution = self._build_contribution(contributions_raw, components)

        coverage_breakdown = {}
        for key, comp in components.items():
            if key.startswith('_'):
                continue
            coverage_breakdown[key] = {
                'present': comp.get('score') is not None,
                'original_weight': comp.get('original_weight', 0.0),
                'reliability': comp.get('reliability', 1.0),
                'effective_weight': comp.get('effective_weight', 0.0),
                'normalized_weight': comp.get('normalized_weight', 0.0),
                'fallback': comp.get('_fallback', False),
                'fallback_id': comp.get('_fallback_id', ''),
                'fallback_trace_id': comp.get('_fallback_trace_id', ''),
                'fallback_reason': comp.get('_fallback_reason', ''),
                'dedup_group_id': comp.get('dedup_group_id')
            }

        drivers = [{'field': _translate_key(k), 'impact': round(v, 2), 'direction': 'positive' if v > 0 else 'negative', 'driver_type': 'economic'}
                   for k, v in contribution.items() if abs(v) > 0.001]

        # ✅ NEW: Deduplicate drivers
        drivers = self._deduplicate_drivers(drivers)

        field_names = ['debt_to_asset', 'interest_coverage_ratio']
        mod_conf = self._compute_module_confidence(data, field_names, missing_fields, coverage)

        extra_notes = [
            f"نسبت بدهی به حقوق صاحبان (debt_equity) به‌صورت تشخیصی محاسبه می‌شود و وزن مؤثر آن صفر است. "
            f"وزن اصلی آن در پیکربندی {self.debt_equity_original_weight:.4f} بوده است."
        ]
        if icr_fallback_used:
            extra_notes.append(
                f"interest_coverage_ratio در دسترس نبود و بدهی پایین بود؛ "
                f"از نمره خنثی با reliability کاهش‌یافته استفاده شد. "
                f"[Fallback ID: {fallback_contracts[-1].fallback_id}, Trace: {fallback_contracts[-1].trace_id}]"
            )

        diagnostic = self._build_diagnostic(contribution, coverage, missing_fields, 'financial_health', mod_conf, data,
                                            data_conditions, extra_notes=extra_notes)

        calibration_detail = self._build_calibration_detail(components, contributions_raw)
        calibration_detail['debt_equity_scoring'] = self.debt_equity_scoring
        calibration_detail['debt_equity_original_weight'] = self.debt_equity_original_weight
        calibration_detail['effective_weights_after_exclusion'] = {
            k: round(v.get('normalized_weight', 0.0), 4)
            for k, v in components.items()
            if not k.startswith('_')
        }
        calibration_detail['icr_fallback_used'] = icr_fallback_used
        calibration_detail['icr_fallback_threshold'] = self.icr_missing_neutral_debt_threshold
        calibration_detail['icr_fallback_neutral_score'] = self.icr_missing_neutral_score
        calibration_detail['icr_fallback_reliability'] = self.icr_missing_neutral_reliability
        calibration_detail['fallback_contracts'] = [format_fallback_for_audit(fb) for fb in fallback_contracts]
        calibration_detail['trace_steps'] = []

        return {
            'score': final_score,
            'details': {k: v for k, v in components.items() if not k.startswith('_')},
            'raw_score': raw_score,
            'coverage': coverage,
            'coverage_breakdown': coverage_breakdown,
            'contribution': contribution,
            'diagnostic': diagnostic,
            'drivers': drivers,
            'calibration_detail': calibration_detail,
            'fallback_contracts': fallback_contracts
        }


# ======================================================================
# MomentumAnalyzer
# ======================================================================
class MomentumAnalyzer(BaseAnalyzer):
    def __init__(self, monthly_inflation,
                 threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.mi = monthly_inflation
        self.i1 = monthly_inflation
        self.i3 = (1 + monthly_inflation) ** 3 - 1
        self.i6 = (1 + monthly_inflation) ** 6 - 1
        self.i12 = (1 + monthly_inflation) ** 12 - 1
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()
        weights = _cfg(self.config, 'weights', 'momentum_original_weights', default={
            "momentum_1m": 0.10, "momentum_3m": 0.20, "momentum_6m": 0.30, "momentum_12m": 0.40
        })
        super().__init__(self.config, weights)
        self.steep = _cfg(self.config, 'momentum', 'steepness', default=[3.0, 2.5, 2.0, 1.5])
        self.annual_inflation = (1 + monthly_inflation) ** 12 - 1

        self.use_fundamental_in_sustainability = _cfg(
            self.config, 'momentum', 'use_fundamental_in_sustainability', default=False
        )
        self.sustainability_max = _cfg(
            self.config, 'momentum', 'sustainability_max', default=1.15
        )
        self.sus_roe_threshold = _cfg(
            self.config, 'momentum', 'sus_roe_threshold', default=0.15
        )

        self.real_negative_threshold = self.tm.get_value("THR_MOMENTUM_REAL_NEGATIVE", default=0.0)
        self.momentum_real_note = (
            "مومنتوم اسمی با تورم دوره متناظر تعدیل می‌شود. "
            "بنابراین حتی اگر بازده اسمی مثبت باشد، در تورم بالا ممکن است بازده واقعی منفی باشد "
            "و Impact منفی ایجاد کند."
        )
        # ✅ MOM-CAL-v1: توضیح به‌روز شده برای تبدیل لگاریتمی علامت‌دار
        self.momentum_saturation_note = (
            "Signed log transform (sign(x)*log(1+|x|)) is applied before sigmoid "
            "to reduce excessive saturation at extreme positive returns while preserving order and sign."
        )

    def _record_threshold(self, threshold_id, observed_value, evaluated, triggered,
                          effect_executed=False, effect_value=None, effect_id=None,
                          source_location=""):
        if self.runtime_collector:
            self.runtime_collector.observe_threshold(
                threshold_id=threshold_id,
                evaluated=evaluated,
                triggered=triggered,
                effect_executed=effect_executed,
                observed_value=observed_value,
                effect_value=effect_value,
                effect_id=effect_id,
                source_location=source_location
            )

    # ✅ حذف override _get_scoring_input (استفاده از BaseAnalyzer)

    @staticmethod
    def _signed_log1p(x: float) -> float:
        """تبدیل لگاریتمی علامت‌دار برای کاهش فشردگی مقادیر بزرگ."""
        return np.sign(x) * np.log1p(abs(x))

    def _sustainability_factor(self, data: NormalizedStockData, derived: DerivedMetrics = None) -> float:
        if not self.use_fundamental_in_sustainability:
            return 1.0
        roe = self._safe_value(self._get_scoring_input(data, 'roe'), None)
        if roe is None:
            return 1.0
        if roe <= self.sus_roe_threshold:
            return 1.0
        factor = 1.0 + (roe - self.sus_roe_threshold) * 0.5
        return min(self.sustainability_max, factor)

    # UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
    def analyze(self, data: NormalizedStockData, derived: DerivedMetrics = None, data_trust: float = 50.0):
        if self.score_engine is None:
            raise RuntimeError("ScoreEngine not injected into MomentumAnalyzer")
        periods = [
            ('momentum_1m', self.steep[0], self.i1),
            ('momentum_3m', self.steep[1], self.i3),
            ('momentum_6m', self.steep[2], self.i6),
            ('momentum_12m', self.steep[3], self.i12)
        ]
        components = {}
        contributions_raw = {}
        missing_fields = []
        trace_steps = []
        fallback_contracts = []

        for key, steep, infl in periods:
            raw_nominal = self._safe_value(self._get_scoring_input(data, key), None)
            if raw_nominal is not None and self._is_metric_usable(data, key):
                # ✅ PATCH-01 FIX: رفع Double Log Transform
                # داده خام از lineage.final_value (nominal واقعی)
                _lineage = data._lineage.get(key) if hasattr(data, '_lineage') else None
                _raw_nominal = None
                if _lineage is not None and _lineage.final_value is not None:
                    _raw_nominal = self._safe_value(_lineage.final_value, None)

                if _raw_nominal is not None:
                    real_return_pct = (1 + _raw_nominal) / (1 + infl) - 1
                else:
                    real_return_pct = None

                # effective_scoring_input قبلاً real_adjust + log1p شده در SmartDataManager
                transformed_input = self._safe_value(self._get_scoring_input(data, key), None)
                if transformed_input is None:
                    # fallback: اگر pipeline مقدار مؤثر نداده، خودمان محاسبه می‌کنیم
                    if _raw_nominal is not None:
                        _real = (1 + _raw_nominal) / (1 + infl) - 1
                        transformed_input = self._signed_log1p(_real)
                    else:
                        transformed_input = self._signed_log1p(raw_nominal)
                sigmoid_input = steep * transformed_input

                _mom_c = self.score_engine.score_canonical(
                    value=transformed_input, metric_key=f'momentum.{key}',
                    midpoint=0.0, steepness=steep,
                    min_score=0, max_score=100
                )
                s_raw = _mom_c['score']

                rel = self._get_field_reliability(data, key)
                components[key] = {
                    'score': round(s_raw, 2),
                    'original_weight': self.weights[key],
                    'reliability': rel,
                    'effective_weight': 0.0,
                    'normalized_weight': 0.0,
                    'transform_name': 'signed_log1p',
                    'raw_input': _raw_nominal,
                    'transformed_input': transformed_input,
                    'sigmoid_input': sigmoid_input,
                    'component_score': round(s_raw, 2),
                    'raw_nominal_return': _raw_nominal,
                    'real_return_pct': real_return_pct,
                    'scoring_input_nominal': _raw_nominal,
                    'calculation': _mom_c['trace'],
                }
                contributions_raw[key] = s_raw

                if key == 'momentum_12m' and real_return_pct is not None:
                    real_neg_triggered = real_return_pct < self.real_negative_threshold
                    self._record_threshold(
                        threshold_id="THR_MOMENTUM_REAL_NEGATIVE",
                        observed_value=real_return_pct,
                        evaluated=True,
                        triggered=real_neg_triggered,
                        effect_executed=False,
                        effect_id="EFF_MOMENTUM_REAL_NEGATIVE",
                        source_location="analyzers.py::MomentumAnalyzer.analyze"
                    )
            else:
                missing_fields.append(key)

        total_original = sum(self.weights.values())
        coverage = self._compute_effective_coverage(components, total_original)
        coverage = min(1.0, max(0.0, coverage))

        components, total_effective = self._normalize_weights(components)
        raw_price_mom = self._compute_raw_score(components)

        price_mom = self._finalize_score(raw_price_mom, coverage)

        sustainability = self._sustainability_factor(data, derived)
        adjusted_mom = price_mom * sustainability
        adjusted_mom = max(0, min(100, adjusted_mom))

        sustainability_effect = adjusted_mom - price_mom

        trace_steps.append({
            'stage': 'sustainability_factor',
            'factor': sustainability,
            'before': price_mom,
            'after': adjusted_mom,
            'delta': sustainability_effect,
            'note': f'Sustainability factor applied (use_fundamental={self.use_fundamental_in_sustainability})'
        })

        contribution = self._build_contribution(contributions_raw, components)

        coverage_breakdown = {}
        for key, comp in components.items():
            if key.startswith('_'):
                continue
            coverage_breakdown[key] = {
                'present': comp.get('score') is not None,
                'original_weight': comp.get('original_weight', 0.0),
                'reliability': comp.get('reliability', 1.0),
                'effective_weight': comp.get('effective_weight', 0.0),
                'normalized_weight': comp.get('normalized_weight', 0.0),
            }

        field_names = ['momentum_1m', 'momentum_3m', 'momentum_6m', 'momentum_12m']
        mod_conf = self._compute_module_confidence(data, field_names, missing_fields, coverage)

        diagnostic = self._build_diagnostic(contribution, coverage, missing_fields, 'momentum', mod_conf, data)
        drivers = [{'field': _translate_key(k), 'impact': v, 'direction': 'positive' if v > 0 else 'negative', 'driver_type': 'economic'}
                   for k, v in contribution.items() if abs(v) > 0.001]

        if abs(sustainability_effect) > 0.001:
            drivers.append({
                'field': 'sustainability_factor',
                'impact': round(sustainability_effect, 2),
                'direction': 'positive' if sustainability_effect > 0 else 'negative',
                'driver_type': 'calibration'
            })

        # ✅ NEW: Deduplicate drivers
        drivers = self._deduplicate_drivers(drivers)

        calibration_detail = self._build_calibration_detail(components, contributions_raw)
        calibration_detail['sustainability_factor'] = round(sustainability, 2)
        calibration_detail['sustainability_effect'] = round(sustainability_effect, 2)
        calibration_detail['momentum_real_note'] = self.momentum_real_note
        calibration_detail['momentum_saturation_note'] = self.momentum_saturation_note
        calibration_detail['trace_steps'] = trace_steps
        calibration_detail['fallback_contracts'] = [format_fallback_for_audit(fb) for fb in fallback_contracts]
        calibration_detail['reconstruction'] = {
            'raw_price_mom': round(raw_price_mom, 4) if raw_price_mom is not None else None,
            'coverage': round(coverage, 4),
            'price_mom': round(price_mom, 4),
            'sustainability_factor': round(sustainability, 4),
            'final_score': round(adjusted_mom, 4),
            'formula': 'final_score = price_mom * sustainability_factor'
        }

        return {
            'score': adjusted_mom,
            'coverage': coverage,
            'coverage_breakdown': coverage_breakdown,
            'details': {k: v for k, v in components.items() if not k.startswith('_')},
            'raw_score': raw_price_mom,
            'raw_price_mom': raw_price_mom,
            'sustainability_factor': round(sustainability, 2),
            'price_coverage': coverage,
            'contribution': contribution,
            'diagnostic': diagnostic,
            'drivers': drivers,
            'calibration_detail': calibration_detail,
            'trace_steps': trace_steps,
            'fallback_contracts': fallback_contracts
        }