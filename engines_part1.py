# engines_part1.py (v52.40-R5.9.0 – F‑40 MODULE_VERSION + F‑38 Pattern Uniformity)
"""
موتورهای تحلیلی بخش اول - نسخه ۵۲.۳۸-R5.7.2

اصلاحات این نسخه (R5.7.2):

⚠️ PATCH-23 (Decision-2=B) — Flag ownership contract:
    Flags are DIAGNOSTIC-ONLY for score. The FlagEngine computes
    flag_rec_cap, conf_penalty, and flag_impacts_list — these are
    consumed by ConstraintEngine, RecommendationEngine, and
    narrative, but FlagEngine MUST NOT mutate running_score
    directly. See pipeline.py PATCH-17 for the enforcement.
- F‑40: افزودن MODULE_VERSION = "v52.38-R5.7.2" برای خواندن پویا توسط build_module_versions().
- F‑38 Uniformity: یکدست‌سازی الگوی Diagnostic Effect برای همهٔ Flagهای
  تشخیصی (PE_HIGH, ROE_REAL_SEVERE, ROE_REAL_MODERATE, PFCF_CRITICAL,
  EV_EBIT_CRITICAL, DEBT_HIGH, DEBT_CRITICAL, EPS_POSITIVE_CFO_WEAK,
  HIGH_MARGIN_LOW_CASH, HIGH_ROE_HIGH_DEBT):
    * effect_executed=False (نه True)
    * effect_value=None (بدون مقدار عددی)
    * applied=False (نه True)
  این هم‌راستاسازی، از ثبت اشتباه "effect_applied" برای Flagهای بدون اثر جلوگیری
  می‌کند و با الگوی F‑38 در THR_GROWTH_STABILITY_LOW سازگار است.

اصلاحات نسخه R5.7.1 (حفظ‌شده):
- F‑38 FIX: هم‌راستاسازی effect_id در THR_GROWTH_STABILITY_LOW
  از EFF_GROWTH_STABILITY_LOW به EFF_GROWTH_STABILITY_LOW_RISK
- F‑38 FIX: effect_executed=False و applied=False برای این Threshold (Diagnostic-only)

اصلاحات نسخه R5.7.0 (حفظ‌شده):
- هماهنگ‌سازی fallback وزن‌های پایه با core_base (24/29/22/20/5)

اصلاحات نسخه R5.6.0 (حفظ‌شده):
- حذف جریمه‌های عددی از FlagEngine
- یکسان‌سازی Cash Quality: استفاده انحصاری از derived.canonical_cash_quality
- جداسازی confidence_penalty از کاهش flag_rec_cap برای Flagهای diagnostic
"""

import math
import logging
from typing import Dict, Any, Optional, List, Tuple
from core_base import (
    ConfigManager,
    NormalizedStockData,
    FlagItem,
    WarningType,
    _safe_value as core_safe_value,
    _rankdata,
    get_eligible_value,
)
from utils import safe_value, get_config_value as _cfg
from threshold_manager import ThresholdManager
from runtime_evidence_collector import get_runtime_collector

logger = logging.getLogger(__name__)

# ✅ F‑40: نسخه خود این فایل
MODULE_VERSION = "v52.40-R5.9.0"  # PATCH-CFO-05: conf_penalty guard for diagnostic flags


DRIVER_LABELS = {
    'roe': 'بازده حقوق صاحبان سهام (ROE)',
    'roa': 'بازده دارایی‌ها (ROA)',
    'margin_composite': 'حاشیه سود ترکیبی',
    'canonical_cash_quality': 'کیفیت جریان نقد (canonical)',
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


def _compute_divergence(mod_scores: dict) -> Optional[float]:
    mom = mod_scores.get('momentum', {}).get('score') if isinstance(mod_scores.get('momentum'), dict) else None
    val = mod_scores.get('valuation', {}).get('score') if isinstance(mod_scores.get('valuation'), dict) else None
    prof = mod_scores.get('profitability', {}).get('score') if isinstance(mod_scores.get('profitability'), dict) else None
    if mom is None or val is None or prof is None:
        return None
    try:
        mom = float(mom)
        val = float(val)
        prof = float(prof)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(x) for x in (mom, val, prof)):
        return None
    return mom - (val + prof) / 2.0


class EvidenceEngine:
    def __init__(self, monthly_inflation=0.0, annual_inflation=0.0):
        self.config = ConfigManager.get_instance()
        self.monthly_inflation = monthly_inflation
        self.annual_inflation = annual_inflation
        # ✅ R5.7.0: وزن‌های پایه جدید مطابق core_base
        self.base_weights = _cfg(self.config, 'weights', 'base_weights', default={
            'profitability': 0.22,
            'growth': 0.29,
            'valuation': 0.21,
            'financial_health': 0.20,
            'momentum': 0.08,
        })
        self.min_weight = _cfg(self.config, 'evidence_engine', 'min_weight', default=0.05)
        self.max_weight = _cfg(self.config, 'evidence_engine', 'max_weight', default=0.40)
        self.last_weights = {}
        self.last_meta = {}

    def set_base_weights(self, weights: Dict[str, float]) -> None:
        # app486: normalize weights to sum = 1.0 (fix for old_active float precision)
        _w_norm = dict(weights)
        _w_total = sum(_w_norm.values()) if _w_norm else 0.0
        if _w_total > 0 and abs(_w_total - 1.0) > 1e-9:
            _w_norm = {_k: _v / _w_total for _k, _v in _w_norm.items()}
            logger.warning(
                'app486: normalized base_weights from sum=%.6f to 1.0', _w_total
            )
        if not isinstance(weights, dict):
            raise ValueError("weights must be a dict")
        required = {'profitability', 'growth', 'valuation', 'financial_health', 'momentum'}
        if set(weights.keys()) != required:
            raise ValueError(f"weights must contain exactly keys {required}")
        total = sum(weights.values())
        if abs(total - 1.0) > 0.01:
            raise ValueError(f"weights sum to {total}, expected 1.0")
        # app17 (2026-10-18): F-B2-01 fix — ANY negative weight now rejected.
        # Mirrors app3 fix on industry_profile.validate_profile.
        for k, v in weights.items():
            if not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(f"weight for {k} must be a finite number")
            if v < 0:
                raise ValueError(f"weight for {k} must be non-negative (got {v})")
        self.base_weights = _w_norm
        logger.info(
            'EvidenceEngine base_weights updated (normalized): %s',
            self.base_weights,
        )
    def compute_evidence_score_advanced(self, module_scores: dict, data=None, derived=None) -> Tuple[float, dict]:
        weights = dict(self.base_weights)
        total_weight = 0.0
        weighted_score = 0.0
        component_scores = {}
        for mod, w in weights.items():
            mod_data = module_scores.get(mod, {})
            score = mod_data.get('score') if isinstance(mod_data, dict) else mod_data
            if score is None:
                component_scores[mod] = None
                continue
            try:
                score = float(score)
            except (TypeError, ValueError):
                component_scores[mod] = None
                continue
            if not math.isfinite(score):
                component_scores[mod] = None
                continue
            component_scores[mod] = score
            weighted_score += score * w
            total_weight += w

        evidence_score = weighted_score / total_weight if total_weight > 0 else 0.0

        self.last_weights = weights
        self.last_meta = {
            "formula": "weighted average of module scores using base_weights",
            "weights": weights,
            "component_scores": component_scores,
            "weighted_sum": weighted_score,
            "total_weight": total_weight,
            "evidence_score": evidence_score,
            "normalization": "renormalized over available modules",
        }
        return evidence_score, weights

    # UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
    def get_last_evidence_meta(self) -> Dict[str, Any]:
        return self.last_meta


class PolicyEngine:
    def __init__(self, annual_inflation=0.0,
                 threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.config = ConfigManager.get_instance()
        self.annual_inflation = annual_inflation
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()
        self.factors = _cfg(self.config, 'policy_engine', 'factors', default={})

        self.quality_score_low = self.tm.get_value("THR_POLICY_GROWTH_QUALITY_LOW", default=30)
        self.debt_asset_high = self.tm.get_value("THR_DEBT_ASSET_POLICY_HIGH", default=0.70)

        # ✅ P2-EP1-002: استفاده از Config مستقیم برای mom_high و val_low
        self.mom_high = _cfg(self.config, 'policy_engine', 'thresholds', 'mom_high', default=70)
        self.val_low = _cfg(self.config, 'policy_engine', 'thresholds', 'val_low', default=35)

        self.low_growth_quality_factor = self.factors.get('low_growth_quality_factor', 0.90)
        self.debt_profitability_factor = self.factors.get('debt_profitability_factor', 0.95)
        self.debt_growth_factor = self.factors.get('debt_growth_factor', 0.95)
        self.mom_val_conflict_factor = self.factors.get('mom_val_conflict_factor', 0.85)
        self._last_rule_trace = []

    def _record_threshold(self, threshold_id: str, observed_value: Any,
                          evaluated: bool, triggered: bool,
                          effect_executed: bool = False,
                          effect_value: Any = None,
                          effect_id: Optional[str] = None,
                          source_location: str = ""):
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

    def _record_effect(self, effect_id: str, observed_magnitude: Any,
                       applied: bool, numeric_impact: Optional[float] = None,
                       source_threshold_id: Optional[str] = None,
                       source_location: str = ""):
        if self.runtime_collector:
            self.runtime_collector.observe_effect(
                effect_id=effect_id,
                observed_magnitude=observed_magnitude,
                applied=applied,
                numeric_impact=numeric_impact,
                source_threshold_id=source_threshold_id,
                source_location=source_location
            )

    def apply(self, data: NormalizedStockData, module_scores: dict, divergence: Optional[float], derived=None) -> Dict[str, float]:
        modifiers = {mod: 1.0 for mod in module_scores}
        self._last_rule_trace = []

        growth_details = module_scores.get('growth', {}).get('details', {}) if isinstance(module_scores.get('growth'), dict) else {}
        quality_score = growth_details.get('quality_score')

        quality_low_triggered = quality_score is not None and quality_score < self.quality_score_low
        self._record_threshold(
            threshold_id="THR_POLICY_GROWTH_QUALITY_LOW",
            observed_value=quality_score,
            evaluated=quality_score is not None,
            triggered=quality_low_triggered,
            effect_executed=quality_low_triggered,
            effect_value=self.low_growth_quality_factor if quality_low_triggered else None,
            effect_id="EFF_POLICY_GROWTH_QUALITY_LOW",
            source_location="engines_part1.py::PolicyEngine.apply"
        )
        if quality_low_triggered:
            _before = modifiers['growth']
            modifiers['growth'] *= self.low_growth_quality_factor
            self._last_rule_trace.append({
                'rule_id': 'POLICY_GROWTH_QUALITY_LOW', 'threshold_id': 'THR_POLICY_GROWTH_QUALITY_LOW',
                'effect_id': 'EFF_POLICY_GROWTH_QUALITY_LOW', 'module': 'growth',
                'observed_value': quality_score, 'threshold_value': self.quality_score_low,
                'modifier_before': _before, 'modifier_after': modifiers['growth'],
            })
            self._record_effect(
                effect_id="EFF_POLICY_GROWTH_QUALITY_LOW",
                observed_magnitude=self.low_growth_quality_factor,
                applied=True,
                numeric_impact=None,
                source_threshold_id="THR_POLICY_GROWTH_QUALITY_LOW",
                source_location="engines_part1.py::PolicyEngine.apply"
            )

        if data is not None:
            da = safe_value(get_eligible_value(data, 'debt_to_asset'), None)
            debt_high_triggered = da is not None and da > self.debt_asset_high
            self._record_threshold(
                threshold_id="THR_DEBT_ASSET_POLICY_HIGH",
                observed_value=da,
                evaluated=da is not None,
                triggered=debt_high_triggered,
                effect_executed=debt_high_triggered,
                effect_value=self.debt_profitability_factor if debt_high_triggered else None,
                effect_id="EFF_POLICY_DEBT_HIGH",
                source_location="engines_part1.py::PolicyEngine.apply"
            )
            if debt_high_triggered:
                _before_profitability = modifiers['profitability']
                _before_growth = modifiers['growth']
                modifiers['profitability'] *= self.debt_profitability_factor
                modifiers['growth'] *= self.debt_growth_factor
                self._last_rule_trace.append({
                    'rule_id': 'POLICY_DEBT_ASSET_HIGH', 'threshold_id': 'THR_DEBT_ASSET_POLICY_HIGH',
                    'effect_id': 'EFF_POLICY_DEBT_HIGH', 'observed_value': da,
                    'threshold_value': self.debt_asset_high,
                    'module_effects': [
                        {'module': 'profitability', 'modifier_before': _before_profitability, 'modifier_after': modifiers['profitability']},
                        {'module': 'growth', 'modifier_before': _before_growth, 'modifier_after': modifiers['growth']},
                    ],
                })
                self._record_effect(
                    effect_id="EFF_POLICY_DEBT_HIGH",
                    observed_magnitude=self.debt_profitability_factor,
                    applied=True,
                    numeric_impact=None,
                    source_threshold_id="THR_DEBT_ASSET_POLICY_HIGH",
                    source_location="engines_part1.py::PolicyEngine.apply"
                )

        if divergence is not None:
            mom_score = module_scores.get('momentum', {}).get('score') if isinstance(module_scores.get('momentum'), dict) else None
            val_score = module_scores.get('valuation', {}).get('score') if isinstance(module_scores.get('valuation'), dict) else None
            mom_val_conflict_triggered = (mom_score is not None and val_score is not None and
                                          mom_score > self.mom_high and val_score < self.val_low)

            observed_mom_val = {
                'momentum_score': mom_score,
                'valuation_score': val_score,
                'divergence': divergence
            }
            self._record_threshold(
                threshold_id="THR_POLICY_MOMENTUM_VALUATION_CONFLICT",
                observed_value=observed_mom_val,
                evaluated=mom_score is not None and val_score is not None,
                triggered=mom_val_conflict_triggered,
                effect_executed=mom_val_conflict_triggered,
                effect_value=self.mom_val_conflict_factor if mom_val_conflict_triggered else None,
                effect_id="EFF_POLICY_MOMENTUM_VALUATION_CONFLICT",
                source_location="engines_part1.py::PolicyEngine.apply"
            )
            if mom_val_conflict_triggered:
                _before = modifiers['momentum']
                modifiers['momentum'] *= self.mom_val_conflict_factor
                self._last_rule_trace.append({
                    'rule_id': 'POLICY_MOMENTUM_VALUATION_CONFLICT',
                    'threshold_id': 'THR_POLICY_MOMENTUM_VALUATION_CONFLICT',
                    'effect_id': 'EFF_POLICY_MOMENTUM_VALUATION_CONFLICT',
                    'observed_value': observed_mom_val,
                    'threshold_value': {'momentum_high': self.mom_high, 'valuation_low': self.val_low},
                    'module': 'momentum', 'modifier_before': _before, 'modifier_after': modifiers['momentum'],
                })
                self._record_effect(
                    effect_id="EFF_POLICY_MOMENTUM_VALUATION_CONFLICT",
                    observed_magnitude=self.mom_val_conflict_factor,
                    applied=True,
                    numeric_impact=None,
                    source_threshold_id="THR_POLICY_MOMENTUM_VALUATION_CONFLICT",
                    source_location="engines_part1.py::PolicyEngine.apply"
                )

        return modifiers


# UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
class CausalAnalyzer:
    def __init__(self, runtime_collector=None):
        self.config = ConfigManager.get_instance()
        self.patterns = _cfg(self.config, 'causal_patterns', 'patterns', default=[])
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()

    def _record_observation(self, pattern_name: str, matched: bool, fields: Dict[str, Any]):
        if self.runtime_collector:
            self.runtime_collector.observe_threshold(
                threshold_id=f"CAUSAL_{pattern_name}",
                evaluated=True,
                triggered=matched,
                effect_executed=matched,
                observed_value=fields,
                effect_value=None,
                effect_id=None,
                source_location="engines_part1.py::CausalAnalyzer.analyze"
            )

    def analyze(self, data: NormalizedStockData) -> List[Dict[str, Any]]:
        chains = []
        for pattern in self.patterns:
            conditions = pattern.get('conditions', {})
            if not isinstance(conditions, dict):
                continue
            matched = True
            field_values = {}
            for field, condition in conditions.items():
                if not isinstance(condition, list) or len(condition) < 2:
                    matched = False
                    break
                op = condition[0]
                threshold = condition[1]
                val = safe_value(get_eligible_value(data, field), None)
                field_values[field] = val
                if val is None:
                    matched = False
                    break
                if op == '>' and not (val > threshold):
                    matched = False
                    break
                elif op == '<' and not (val < threshold):
                    matched = False
                    break
                elif op == '>=' and not (val >= threshold):
                    matched = False
                    break
                elif op == '<=' and not (val <= threshold):
                    matched = False
                    break
                else:
                    matched = False
                    break

            self._record_observation(pattern.get('name', 'unknown'), matched, field_values)

            if matched:
                chains.append({
                    'name': pattern.get('name', 'unknown'),
                    'chain': pattern.get('chain', ''),
                    'diagnostic_only': pattern.get('diagnostic_only', True)
                })
        return chains


class FlagEngine:
    def __init__(self, annual_inflation=0.0,
                 threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.config = ConfigManager.get_instance()
        self.annual_inflation = annual_inflation
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()
        self.impact_rules = _cfg(self.config, 'flags', 'impact_rules', default={})
        self.module_penalty_thresholds = _cfg(self.config, 'flags', 'module_penalty_thresholds', default={})

        self.roe_real_severe = self.tm.get_value("THR_FLAG_ROE_REAL_SEVERE", default=-0.20)
        self.roe_real_moderate = self.tm.get_value("THR_FLAG_ROE_REAL_MODERATE", default=-0.10)
        self.p_fcf_critical = self.tm.get_value("THR_FLAG_PFCF_CRITICAL", default=100.0)
        self.ev_ebit_critical = self.tm.get_value("THR_FLAG_EV_EBIT_CRITICAL", default=100.0)
        self.debt_critical = self.tm.get_value("THR_FLAG_DEBT_CRITICAL", default=1.0)
        self.pe_flag_high_warning = self.tm.get_value("THR_PE_FLAG_HIGH_WARNING", default=25.0)
        self.debt_high_flag = self.tm.get_value("THR_DEBT_ASSET_FLAG_HIGH", default=0.55)

        self.cash_quality_weak_threshold = self.tm.get_value(
            "THR_CASH_QUALITY_WEAK",
            default=0.60
        )

        self.high_margin_low_cash_margin_threshold = self.tm.get_value(
            "THR_HIGH_MARGIN_LOW_CASH",
            default=0.25
        )

        self.high_roe_high_debt_thresholds = {
            "roe": self.tm.get_value("THR_HIGH_ROE_HIGH_DEBT", default=0.20),
            "debt": self.debt_high_flag,
        }

        self.growth_stability_low_threshold = self.tm.get_value(
            "THR_GROWTH_STABILITY_LOW", default=20.0
        )

    def _record_threshold(self, threshold_id: str, observed_value: Any,
                          evaluated: bool, triggered: bool,
                          effect_executed: bool = False,
                          effect_value: Any = None,
                          effect_id: Optional[str] = None,
                          source_location: str = ""):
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

    def _record_effect(self, effect_id: str, observed_magnitude: Any,
                       applied: bool, numeric_impact: Optional[float] = None,
                       source_threshold_id: Optional[str] = None,
                       source_location: str = ""):
        if self.runtime_collector:
            self.runtime_collector.observe_effect(
                effect_id=effect_id,
                observed_magnitude=observed_magnitude,
                applied=applied,
                numeric_impact=numeric_impact,
                source_threshold_id=source_threshold_id,
                source_location=source_location
            )

    def _safe_float(self, val, default=0.0):
        return safe_value(val, default)

    def _get_dedup_factor(self, flag_id: str) -> Optional[str]:
        mapping = {
            'pfcf_bahrani': 'valuation_risk',
            'ev_ebit_critical': 'valuation_risk',
            'data_anomaly': 'data_anomaly',
            'data_anomaly_critical': 'data_anomaly',
            'sodavari_real1': 'earnings_quality',
            'sodavari_real2': 'earnings_quality',
            'sodavari_real3': 'earnings_quality',
            'debt_critical': 'capital_structure_debt',
            'debt_high': 'capital_structure_debt',
            'roe_leverage_cash_weakness': 'earnings_quality',
            'momentum_without_profitability': 'price_divergence',
            'revenue_without_volume': 'growth_quality',
            'dividend_without_cash': 'dividend_sustainability',
            'eps_positive_cfo_weak': 'operating_cashflow',
            'high_margin_low_cash': 'operating_cashflow',
            'high_roe_high_debt': 'capital_structure_debt',
            'growth_stability_high': 'growth_quality',
            'growth_stability_low': 'growth_quality',
        }
        return mapping.get(flag_id)

    def _build_flag_item(self, flag: str, severity: str, impact: float, reason: str,
                         flag_id: str, source_field: str = None, source_value=None,
                         diagnostic_only: bool = False) -> FlagItem:
        dedup = self._get_dedup_factor(flag_id)

        # PATCH-13: determine explicit decision_effect (ISSUE-02)
        if diagnostic_only:
            _decision_effect = "NONE"
        elif severity in ("critical", "major") and impact != 0:
            _decision_effect = "CONSTRAINT"
        else:
            _decision_effect = "CONFIDENCE"

        return FlagItem(
            flag=flag,
            severity=severity,
            impact=impact,
            reason=reason,
            dedup_factor=dedup,
            effective_impact=impact,
            confidence_penalty=0,
            confidence_boost=0,
            recommendation_cap=5,
            diagnostic_only=diagnostic_only,
            flag_id=flag_id,
            condition_status="TRIGGERED",   # PATCH-13
            decision_effect=_decision_effect,  # PATCH-13
        )

    def get_all_flags_with_impacts(self, data, mod_scores, data_trust, derived=None):
        flags = []
        # ✅ PATCH-23 (Decision-2=B): FlagEngine is diagnostic-only.
        # This method returns (flags, critical_flags, conf_penalty, flag_rec_cap)
        # for consumption by ConstraintEngine, RecommendationEngine, and narrative.
        # It MUST NOT mutate any score directly. Score mutation is enforced
        # in pipeline.py (see PATCH-17).
        critical_flags = []
        conf_penalty = 0.0
        flag_rec_cap = 5

        canonical_cash_quality = getattr(derived, 'canonical_cash_quality', None) if derived is not None else None

        # ========== P/E بالا ==========
        pe = get_eligible_value(data, 'pe')
        if pe is not None:
            pe_high_triggered = pe > self.pe_flag_high_warning
            # ✅ F‑38 Uniformity: Diagnostic → effect_executed=False
            self._record_threshold(
                threshold_id="THR_PE_FLAG_HIGH_WARNING",
                observed_value=pe,
                evaluated=True,
                triggered=pe_high_triggered,
                effect_executed=False,
                effect_value=None,
                effect_id="EFF_FLAG_PE_HIGH",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )
            if pe_high_triggered:
                flag_item = self._build_flag_item(
                    flag="P/E بالا (هشدار)",
                    severity="minor",
                    impact=0.0,
                    reason=f"P/E = {pe:.1f} (آستانه {self.pe_flag_high_warning})",
                    flag_id="pe_high_warning",
                    source_field="pe",
                    source_value=pe,
                    diagnostic_only=True
                )
                flags.append(flag_item)
                # ✅ F‑38 Uniformity: Diagnostic → applied=False
                self._record_effect(
                    effect_id="EFF_FLAG_PE_HIGH",
                    observed_magnitude=0.0,
                    applied=False,
                    numeric_impact=0.0,
                    source_threshold_id="THR_PE_FLAG_HIGH_WARNING",
                    source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
                )

        # ========== ROE واقعی ==========
        if derived is not None and derived.roe_real is not None:
            roe_real = derived.roe_real

            severe_triggered = roe_real < self.roe_real_severe
            # ✅ F‑38 Uniformity
            self._record_threshold(
                threshold_id="THR_FLAG_ROE_REAL_SEVERE",
                observed_value=roe_real,
                evaluated=True,
                triggered=severe_triggered,
                effect_executed=False,
                effect_value=None,
                effect_id="EFF_FLAG_ROE_REAL_SEVERE",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )
            if severe_triggered:
                flag_item = self._build_flag_item(
                    flag="سودآوری واقعی به‌شدت منفی",
                    severity="minor",
                    impact=0.0,
                    reason=f"ROE واقعی = {roe_real*100:.1f}٪ (diagnostic)",
                    flag_id="sodavari_real3",
                    source_field="roe_real",
                    source_value=roe_real,
                    diagnostic_only=True
                )
                flags.append(flag_item)
                self._record_effect(
                    effect_id="EFF_FLAG_ROE_REAL_SEVERE",
                    observed_magnitude=0.0,
                    applied=False,
                    source_threshold_id="THR_FLAG_ROE_REAL_SEVERE",
                    source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
                )

            moderate_triggered = (not severe_triggered) and (roe_real < self.roe_real_moderate)
            self._record_threshold(
                threshold_id="THR_FLAG_ROE_REAL_MODERATE",
                observed_value=roe_real,
                evaluated=True,
                triggered=moderate_triggered,
                effect_executed=False,
                effect_value=None,
                effect_id="EFF_FLAG_ROE_REAL_MODERATE",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )
            if moderate_triggered:
                flag_item = self._build_flag_item(
                    flag="سودآوری واقعی نسبتاً منفی",
                    severity="minor",
                    impact=0.0,
                    reason=f"ROE واقعی = {roe_real*100:.1f}٪ (diagnostic)",
                    flag_id="sodavari_real2",
                    source_field="roe_real",
                    source_value=roe_real,
                    diagnostic_only=True
                )
                flags.append(flag_item)
                self._record_effect(
                    effect_id="EFF_FLAG_ROE_REAL_MODERATE",
                    observed_magnitude=0.0,
                    applied=False,
                    source_threshold_id="THR_FLAG_ROE_REAL_MODERATE",
                    source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
                )

        # ========== P/FCF بحرانی ==========
        p_fcf = safe_value(get_eligible_value(data, 'p_fcf_company'), None)
        pfcf_triggered = p_fcf is not None and p_fcf > self.p_fcf_critical
        self._record_threshold(
            threshold_id="THR_FLAG_PFCF_CRITICAL",
            observed_value=p_fcf,
            evaluated=p_fcf is not None,
            triggered=pfcf_triggered,
            effect_executed=False,
            effect_value=None,
            effect_id="EFF_FLAG_PFCF_CRITICAL",
            source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
        )
        if pfcf_triggered:
            flag_item = self._build_flag_item(
                flag="P/FCF بحرانی (شرطی)",
                severity="minor",
                impact=0.0,
                reason=f"P/FCF بحرانی: {p_fcf} (آستانه {self.p_fcf_critical})",
                flag_id="pfcf_bahrani",
                source_field="p_fcf_company",
                source_value=p_fcf,
                diagnostic_only=True
            )
            flags.append(flag_item)
            self._record_effect(
                effect_id="EFF_FLAG_PFCF_CRITICAL",
                observed_magnitude=0.0,
                applied=False,
                source_threshold_id="THR_FLAG_PFCF_CRITICAL",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )

        # ========== EV/EBIT بحرانی ==========
        ev_ebit = safe_value(get_eligible_value(data, 'ev_ebit'), None)
        ev_ebit_triggered = ev_ebit is not None and ev_ebit > self.ev_ebit_critical
        self._record_threshold(
            threshold_id="THR_FLAG_EV_EBIT_CRITICAL",
            observed_value=ev_ebit,
            evaluated=ev_ebit is not None,
            triggered=ev_ebit_triggered,
            effect_executed=False,
            effect_value=None,
            effect_id="EFF_FLAG_EV_EBIT_CRITICAL",
            source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
        )
        if ev_ebit_triggered:
            flag_item = self._build_flag_item(
                flag="EV/EBIT غیرعادی",
                severity="minor",
                impact=0.0,
                reason=f"EV/EBIT بحرانی: {ev_ebit} (آستانه {self.ev_ebit_critical})",
                flag_id="ev_ebit_critical",
                source_field="ev_ebit",
                source_value=ev_ebit,
                diagnostic_only=True
            )
            flags.append(flag_item)
            self._record_effect(
                effect_id="EFF_FLAG_EV_EBIT_CRITICAL",
                observed_magnitude=0.0,
                applied=False,
                numeric_impact=0.0,
                source_threshold_id="THR_FLAG_EV_EBIT_CRITICAL",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )

        # ========== بدهی بالا ==========
        da = safe_value(get_eligible_value(data, 'debt_to_asset'), None)

        debt_high_triggered = da is not None and da > self.debt_high_flag
        self._record_threshold(
            threshold_id="THR_DEBT_ASSET_FLAG_HIGH",
            observed_value=da,
            evaluated=da is not None,
            triggered=debt_high_triggered,
            effect_executed=False,
            effect_value=None,
            effect_id="EFF_FLAG_DEBT_HIGH",
            source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
        )
        if debt_high_triggered:
            flag_item = self._build_flag_item(
                flag="بدهی بالا (هشدار)",
                severity="minor",
                impact=0.0,
                reason=f"نسبت بدهی به دارایی {da*100:.0f}٪ (بالا)",
                flag_id="debt_high",
                source_field="debt_to_asset",
                source_value=da,
                diagnostic_only=True
            )
            flags.append(flag_item)
            if flag_item.impact != 0 and not flag_item.diagnostic_only:
                flag_rec_cap = min(flag_rec_cap, self.impact_rules.get('minor', {}).get('recommendation_cap', 5))
            conf_penalty += self.impact_rules.get('minor', {}).get('confidence_penalty', 0)
            self._record_effect(
                effect_id="EFF_FLAG_DEBT_HIGH",
                observed_magnitude=0.0,
                applied=False,
                numeric_impact=0.0,
                source_threshold_id="THR_DEBT_ASSET_FLAG_HIGH",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )

        # ========== بدهی بحرانی ==========
        debt_triggered = da is not None and da >= self.debt_critical
        self._record_threshold(
            threshold_id="THR_FLAG_DEBT_CRITICAL",
            observed_value=da,
            evaluated=da is not None,
            triggered=debt_triggered,
            effect_executed=False,
            effect_value=None,
            effect_id="EFF_FLAG_DEBT_CRITICAL",
            source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
        )
        if debt_triggered:
            flag_item = self._build_flag_item(
                flag="بدهی بحرانی (احتمال ورشکستگی)",
                severity="critical",
                impact=0.0,
                reason=f"نسبت بدهی به دارایی {da*100:.0f}٪ (بحرانی)",
                flag_id="debt_critical",
                source_field="debt_to_asset",
                source_value=da,
                diagnostic_only=True
            )
            flags.append(flag_item)
            critical_flags.append(flag_item)
            if flag_item.impact != 0 and not flag_item.diagnostic_only:
                flag_rec_cap = min(flag_rec_cap, self.impact_rules.get('critical', {}).get('recommendation_cap', 2))
            conf_penalty += self.impact_rules.get('critical', {}).get('confidence_penalty', 15)
            self._record_effect(
                effect_id="EFF_FLAG_DEBT_CRITICAL",
                observed_magnitude=0.0,
                applied=False,
                numeric_impact=0.0,
                source_threshold_id="THR_FLAG_DEBT_CRITICAL",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )

        # ========== EPS مثبت + CFO ضعیف ==========
        eps_val = get_eligible_value(data, 'eps')

        eps_pos_cfo_weak_triggered = (
            eps_val is not None and eps_val > 0 and
            canonical_cash_quality is not None and canonical_cash_quality < self.cash_quality_weak_threshold
        )
        self._record_threshold(
            threshold_id="THR_EPS_POSITIVE_CFO_WEAK",
            observed_value={"eps": eps_val, "canonical_cash_quality": canonical_cash_quality},
            evaluated=(eps_val is not None and canonical_cash_quality is not None),
            triggered=eps_pos_cfo_weak_triggered,
            effect_executed=False,
            effect_value=None,
            effect_id="EFF_FLAG_EPS_POSITIVE_CFO_WEAK",
            source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
        )
        if eps_pos_cfo_weak_triggered:
            flag_item = self._build_flag_item(
                flag="EPS مثبت با جریان نقد ضعیف",
                severity="major",
                impact=0.0,
                reason=f"EPS={eps_val:.0f} اما canonical_cash_quality={canonical_cash_quality:.3f} (آستانه {self.cash_quality_weak_threshold:.2f}) [metric_owner: derived.canonical_cash_quality, source: engines_part1.py]",
                flag_id="eps_positive_cfo_weak",
                source_field="canonical_cash_quality",
                source_value=canonical_cash_quality,
                diagnostic_only=True
            )
            flags.append(flag_item)
            if flag_item.impact != 0 and not flag_item.diagnostic_only:
                flag_rec_cap = min(flag_rec_cap, self.impact_rules.get('major', {}).get('recommendation_cap', 3))
            conf_penalty += self.impact_rules.get('major', {}).get('confidence_penalty_first', 3)
            self._record_effect(
                effect_id="EFF_FLAG_EPS_POSITIVE_CFO_WEAK",
                observed_magnitude=0.0,
                applied=False,
                numeric_impact=0.0,
                source_threshold_id="THR_EPS_POSITIVE_CFO_WEAK",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )

        # ========== حاشیه سود بالا + تبدیل نقدی ضعیف ==========
        margin_val = get_eligible_value(data, 'net_margin_ttm')
        if margin_val is None:
            margin_val = get_eligible_value(data, 'ttm_operating_margin')

        margin_low_cash_triggered = (
            margin_val is not None and margin_val > self.high_margin_low_cash_margin_threshold and
            canonical_cash_quality is not None and canonical_cash_quality < self.cash_quality_weak_threshold
        )
        self._record_threshold(
            threshold_id="THR_HIGH_MARGIN_LOW_CASH",
            observed_value={"margin": margin_val, "canonical_cash_quality": canonical_cash_quality},
            evaluated=(margin_val is not None and canonical_cash_quality is not None),
            triggered=margin_low_cash_triggered,
            effect_executed=False,
            effect_value=None,
            effect_id="EFF_FLAG_HIGH_MARGIN_LOW_CASH",
            source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
        )
        if margin_low_cash_triggered:
            flag_item = self._build_flag_item(
                flag="حاشیه سود بالا اما جریان نقد ضعیف",
                severity="minor",
                impact=0.0,
                reason=f"Margin={margin_val:.0%}, canonical_cash_quality={canonical_cash_quality:.3f} (آستانه {self.cash_quality_weak_threshold:.2f}) [metric_owner: derived.canonical_cash_quality, source: engines_part1.py]",
                flag_id="high_margin_low_cash",
                source_field="canonical_cash_quality",
                source_value=canonical_cash_quality,
                diagnostic_only=True
            )
            flags.append(flag_item)
            if flag_item.impact != 0 and not flag_item.diagnostic_only:
                flag_rec_cap = min(flag_rec_cap, self.impact_rules.get('minor', {}).get('recommendation_cap', 5))
            conf_penalty += self.impact_rules.get('minor', {}).get('confidence_penalty', 0)
            self._record_effect(
                effect_id="EFF_FLAG_HIGH_MARGIN_LOW_CASH",
                observed_magnitude=0.0,
                applied=False,
                numeric_impact=0.0,
                source_threshold_id="THR_HIGH_MARGIN_LOW_CASH",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )

        # ========== ROE بالا + بدهی بالا ==========
        roe_val = get_eligible_value(data, 'roe')
        high_roe_high_debt_triggered = (
            roe_val is not None and roe_val > self.high_roe_high_debt_thresholds["roe"] and
            da is not None and da > self.high_roe_high_debt_thresholds["debt"]
        )
        self._record_threshold(
            threshold_id="THR_HIGH_ROE_HIGH_DEBT",
            observed_value={"roe": roe_val, "debt": da},
            evaluated=(roe_val is not None and da is not None),
            triggered=high_roe_high_debt_triggered,
            effect_executed=False,
            effect_value=None,
            effect_id="EFF_HIGH_ROE_HIGH_DEBT",
            source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
        )
        if high_roe_high_debt_triggered:
            # DEFECT-CONFIRMED-16: dynamic_penalty was computed
            # here but never consumed (flag is diagnostic_only=True,
            # impact=0.0). Per DECISION_SEMANTICS.md Decision-2=B,
            # flags are diagnostic-only. Any future numeric effect
            # must route through PolicyEngine or RiskEngine, not
            # through FlagEngine. Computation removed to prevent
            # accidental reintroduction of an out-of-contract path.
            flag_item = self._build_flag_item(
                flag="سودآوری متکی به بدهی بالا",
                severity="major",
                impact=0.0,
                reason=f"ROE={roe_val:.0%} با بدهی {da:.0%} (diagnostic)",
                flag_id="high_roe_high_debt",
                source_field="roe,debt_to_asset",
                source_value={"roe": roe_val, "debt": da},
                diagnostic_only=True
            )
            flags.append(flag_item)
            if flag_item.impact != 0 and not flag_item.diagnostic_only:
                flag_rec_cap = min(flag_rec_cap, self.impact_rules.get('major', {}).get('recommendation_cap', 3))
            conf_penalty += self.impact_rules.get('major', {}).get('confidence_penalty_first', 3)
            self._record_effect(
                effect_id="EFF_HIGH_ROE_HIGH_DEBT",
                observed_magnitude=0.0,
                applied=False,
                numeric_impact=0.0,
                source_threshold_id="THR_HIGH_ROE_HIGH_DEBT",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )

        # ========== پایداری رشد بسیار پایین ==========
        growth_details = mod_scores.get('growth', {}).get('details', {}) if isinstance(mod_scores.get('growth'), dict) else {}
        quality_details = growth_details.get('quality_details', {}) if isinstance(growth_details, dict) else {}
        growth_stability = quality_details.get('stability')
        if growth_stability is None and derived is not None:
            growth_stability = getattr(derived, 'growth_stability', None)

        growth_stability_triggered = (
            growth_stability is not None and
            growth_stability < self.growth_stability_low_threshold
        )
        self._record_threshold(
            threshold_id="THR_GROWTH_STABILITY_LOW",
            observed_value=growth_stability,
            evaluated=growth_stability is not None,
            triggered=growth_stability_triggered,
            effect_executed=False,
            effect_value=None,
            effect_id="EFF_GROWTH_STABILITY_LOW_RISK",
            source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
        )
        if growth_stability_triggered:
            flag_item = self._build_flag_item(
                flag="پایداری رشد بسیار پایین",
                severity="major",
                impact=0.0,
                reason=f"پایداری رشد {growth_stability:.1f} (آستانه {self.growth_stability_low_threshold})",
                flag_id="growth_stability_low",
                source_field="growth_stability",
                source_value=growth_stability,
                diagnostic_only=True
            )
            flags.append(flag_item)
            if flag_item.impact != 0 and not flag_item.diagnostic_only:
                flag_rec_cap = min(flag_rec_cap, self.impact_rules.get('major', {}).get('recommendation_cap', 3))
            conf_penalty += self.impact_rules.get('major', {}).get('confidence_penalty_first', 3)
            self._record_effect(
                effect_id="EFF_GROWTH_STABILITY_LOW_RISK",
                observed_magnitude=0.0,
                applied=False,
                numeric_impact=0.0,
                source_threshold_id="THR_GROWTH_STABILITY_LOW",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )

        # ========== P10-UNREALISTIC-PAYOUT: نسبت تقسیم سود غیرمعقول ==========
        # ADR-001: diagnostic_only=True، هیچ اثر عددی روی score ندارد
        payout_ratio_val = safe_value(get_eligible_value(data, 'payout_ratio'), None)
        payout_threshold = 2.0
        payout_critical_threshold = 5.0

        payout_unrealistic_triggered = (
            payout_ratio_val is not None and payout_ratio_val > payout_threshold
        )
        self._record_threshold(
            threshold_id="THR_PAYOUT_UNREALISTIC",
            observed_value=payout_ratio_val,
            evaluated=payout_ratio_val is not None,
            triggered=payout_unrealistic_triggered,
            effect_executed=False,
            effect_value=None,
            effect_id="EFF_FLAG_PAYOUT_UNREALISTIC",
            source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
        )
        if payout_unrealistic_triggered:
            payout_critical_triggered = payout_ratio_val > payout_critical_threshold
            self._record_threshold(
                threshold_id="THR_PAYOUT_UNREALISTIC_CRITICAL",
                observed_value=payout_ratio_val,
                evaluated=True,
                triggered=payout_critical_triggered,
                effect_executed=False,
                effect_value=None,
                effect_id="EFF_FLAG_PAYOUT_UNREALISTIC_CRITICAL",
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )
            if payout_critical_triggered:
                sev = "critical"
                msg = f"نسبت تقسیم سود به‌شدت غیرمعقول ({payout_ratio_val*100:.0f}٪) — احتمال قطعی خطای داده"
                eff_id = "EFF_FLAG_PAYOUT_UNREALISTIC_CRITICAL"
                thr_id = "THR_PAYOUT_UNREALISTIC_CRITICAL"
            else:
                sev = "major"
                msg = f"نسبت تقسیم سود غیرمعقول ({payout_ratio_val*100:.0f}٪) — احتمال خطای داده یا سود یکباره"
                eff_id = "EFF_FLAG_PAYOUT_UNREALISTIC"
                thr_id = "THR_PAYOUT_UNREALISTIC"

            payout_flag = self._build_flag_item(
                flag=msg,
                severity=sev,
                impact=0.0,
                reason=f"payout_ratio={payout_ratio_val:.2f} (آستانهٔ غیرمعقول: {payout_threshold})",
                flag_id="payout_unrealistic",
                source_field="payout_ratio",
                source_value=payout_ratio_val,
                diagnostic_only=True
            )
            flags.append(payout_flag)
            if sev == "critical":
                critical_flags.append(payout_flag)
            if payout_flag.impact != 0 and not payout_flag.diagnostic_only:
                flag_rec_cap = min(flag_rec_cap, self.impact_rules.get(sev, {}).get('recommendation_cap', 3))
            conf_penalty += self.impact_rules.get(sev, {}).get('confidence_penalty', 0)
            self._record_effect(
                effect_id=eff_id,
                observed_magnitude=0.0,
                applied=False,
                numeric_impact=0.0,
                source_threshold_id=thr_id,
                source_location="engines_part1.py::FlagEngine.get_all_flags_with_impacts"
            )

        for flag in flags:
            if isinstance(flag, FlagItem) and flag.severity == 'critical':
                if flag not in critical_flags:
                    critical_flags.append(flag)

        # PATCH-CFO-05: Diagnostic flags must not contribute to conf_penalty.
        # All flags created in this function are diagnostic_only=True.
        # Downstream compute_conviction currently discards flag_severity_score,
        # so this is latent rather than active. But semantic intent is:
        #   diagnostic-only flags have ZERO numeric effect.
        # If future code adds non-diagnostic flags, this guard preserves them.
        _numeric_flags = [
            _f for _f in flags
            if isinstance(_f, FlagItem) and not _f.diagnostic_only and _f.impact != 0
        ]
        # app20 (2026-11-03): make the zeroing visible, not silent.
        # All flags created by this engine are diagnostic_only=True
        # (per PATCH-23 Decision-2=B). The ~12 `conf_penalty += ...`
        # accumulations above therefore produce a value that is
        # ALWAYS zeroed here. That is intentional. We store the
        # computed value and flag count on the instance so audits
        # can see what was computed (not just what was emitted).
        # If a future flag is non-diagnostic, the guard below will
        # apply the accumulated penalty (defense-in-depth).
        self._last_conf_penalty_computed = conf_penalty
        self._last_numeric_flag_count = len(_numeric_flags)
        if not _numeric_flags:
            if conf_penalty != 0.0:
                logger.debug(
                    "app20: conf_penalty computed=%s but zeroed "
                    "(all flags diagnostic per Decision-2=B); "
                    "numeric_flags_count=%d",
                    conf_penalty, len(_numeric_flags))
            conf_penalty = 0.0

        return flags, critical_flags, conf_penalty, flag_rec_cap


class ClassificationEngine:
    def __init__(self, annual_inflation=0.0,
                 threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.config = ConfigManager.get_instance()
        self.annual_inflation = annual_inflation
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()

        self.thresholds = {
            'near_buy': self.tm.get_value("THR_CLASSIFICATION_NEAR_BUY", default=66),
            'watchlist': self.tm.get_value("THR_CLASSIFICATION_WATCHLIST", default=50),
            'hold': self.tm.get_value("THR_CLASSIFICATION_HOLD", default=42),
            'neutral': self.tm.get_value("THR_CLASSIFICATION_NEUTRAL", default=30),
        }

        self.star_boundaries = _cfg(self.config, 'classification', 'star_boundaries', default={
            'five': 70, 'four': 50, 'three': 45, 'two': 40, 'one': 30
        })

    def _record_threshold(self, threshold_id: str, observed_value: Any,
                          evaluated: bool, triggered: bool,
                          effect_executed: bool = False,
                          effect_value: Any = None,
                          effect_id: Optional[str] = None,
                          source_location: str = ""):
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

    def _record_effect(self, effect_id: str, observed_magnitude: Any,
                       applied: bool, numeric_impact: Optional[float] = None,
                       source_threshold_id: Optional[str] = None,
                       source_location: str = ""):
        if self.runtime_collector:
            self.runtime_collector.observe_effect(
                effect_id=effect_id,
                observed_magnitude=observed_magnitude,
                applied=applied,
                numeric_impact=numeric_impact,
                source_threshold_id=source_threshold_id,
                source_location=source_location
            )

    def classify(self, data, mods, divergence, derived, final_score, analysis_stability, confidence):
        from core_base import Classification

        near_buy_thresh = self.thresholds.get('near_buy', 66)
        watchlist_thresh = self.thresholds.get('watchlist', 50)
        hold_thresh = self.thresholds.get('hold', 42)
        neutral_thresh = self.thresholds.get('neutral', 30)

        if final_score >= near_buy_thresh:
            best_label = 'Near Buy'
        elif final_score >= watchlist_thresh:
            best_label = 'Watchlist'
        elif final_score >= hold_thresh:
            best_label = 'Hold'
        elif final_score >= neutral_thresh:
            best_label = 'Neutral'
        else:
            best_label = 'Risk'

        memberships = {'Near Buy': 0.0, 'Watchlist': 0.0, 'Hold': 0.0, 'Neutral': 0.0, 'Risk': 0.0}
        memberships[best_label] = 1.0

        threshold_configs = [
            (near_buy_thresh, 'THR_CLASSIFICATION_NEAR_BUY', 'EFF_CLASSIFICATION_NEAR_BUY'),
            (watchlist_thresh, 'THR_CLASSIFICATION_WATCHLIST', 'EFF_CLASSIFICATION_WATCHLIST'),
            (hold_thresh, 'THR_CLASSIFICATION_HOLD', 'EFF_CLASSIFICATION_HOLD'),
            (neutral_thresh, 'THR_CLASSIFICATION_NEUTRAL', 'EFF_CLASSIFICATION_NEUTRAL'),
        ]

        # PATCH-27: only the SELECTED classification fires an effect (ISSUE-36, ISSUE-39)
        _selected_threshold_map = {
            'Near Buy': 'THR_CLASSIFICATION_NEAR_BUY',
            'Watchlist': 'THR_CLASSIFICATION_WATCHLIST',
            'Hold': 'THR_CLASSIFICATION_HOLD',
            'Neutral': 'THR_CLASSIFICATION_NEUTRAL',
        }
        _selected_threshold_id = _selected_threshold_map.get(best_label)

        for threshold_val, threshold_id, effect_id in threshold_configs:
            triggered = final_score >= threshold_val
            _is_selected = (threshold_id == _selected_threshold_id)
            _effect_value = None
            if triggered:
                _effect_value = "SELECTED" if _is_selected else "TRIGGERED_NOT_SELECTED"

            self._record_threshold(
                threshold_id=threshold_id,
                observed_value=final_score,
                evaluated=True,
                triggered=triggered,
                effect_executed=(triggered and _is_selected),
                effect_value=_effect_value,
                effect_id=effect_id,
                source_location="engines_part1.py::ClassificationEngine.classify"
            )
            if triggered and _is_selected:
                self._record_effect(
                    effect_id=effect_id,
                    observed_magnitude=best_label,
                    applied=True,
                    numeric_impact=None,
                    source_threshold_id=threshold_id,
                    source_location="engines_part1.py::ClassificationEngine.classify"
                )

        return Classification(
            best_label=best_label,
            memberships=memberships,
            conflicts=[]
        )
