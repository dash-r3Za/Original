# confidence_manager.py (v52.10-R13.24-B2.10 – F‑19 Limiting Reasons + F‑26 MODULE_VERSION)
"""
مدیریت اطمینان و باور (Confidence Manager) – نسخه ۵۲.۱۰-R13.21

اصلاحات این نسخه (R13.23):
- F‑26: افزودن MODULE_VERSION = "v52.10-R13.20" برای build_module_versions().
- F‑19: گسترش get_limiting_reasons با پارامترهای اختیاری جدید:
    * data_risk_level, consistency_warnings_count, gate,
      fallback_penalty, missing_fields_count, risk_level,
      binding_constraints, threshold_flags
  منطق حالا دقیق‌تر است و با trace یکپارچه.
- حفظ کامل Fallback Governance، Runtime Evidence، و Gate Rule.

اصلاحات نسخه ۵۲.۹-R13.19 (حفظ‌شده):
- انتقال کامل منطق Stability از Pipeline به این ماژول
- ConfidenceResult و compute_full_confidence
- Fallback‌های رسمی با اعمال جریمه reliability
- اتصال کامل به Runtime Evidence Collector
- get_gate_rule، get_limiting_reasons و is_decision_usable
- بارگذاری gate_thresholds از ThresholdManager
"""

import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
import math

from core_base import ConfigManager, NormalizedStockData, WarningType
from threshold_manager import ThresholdManager
from runtime_evidence_collector import get_runtime_collector
from fallback_contract import FallbackContract, create_fallback, record_fallback


# ─── P11 helper: استخراج id از warning (dict یا str) ────────────────
def _p11_extract_warning_id(_p11_w):
    """
    اگر warning یک dict باشد، فقط فیلد id (یا warning_id / rule / code) را برمی‌گرداند.
    اگر str باشد، بدون تغییر برمی‌گرداند.
    اگر چیز دیگری باشد، str() می‌کند.
    """
    if isinstance(_p11_w, dict):
        for _k in ("id", "warning_id", "rule", "code", "flag_id"):
            _v = _p11_w.get(_k)
            if _v:
                return str(_v)
        return str(_p11_w.get("message") or _p11_w)[:120]
    return str(_p11_w)
# ────────────────────────────────────────────────────────────────────


logger = logging.getLogger(__name__)

# ✅ F‑26: نسخه خود این فایل
MODULE_VERSION = "v52.10-R13.24-B2.10-EVIDENCE-GATE"


@dataclass
class ConfidenceResult:
    """خروجی جامع محاسبه Confidence."""
    confidence: float                # 0-100
    conviction: str                  # برچسب سطح باور (مثلاً HIGH, MEDIUM, LOW)
    data_trust: float                # 0-100
    stability: float                 # 0-100
    coverage: float                  # نسبت پوشش (0-1)
    reliability: float               # قابلیت اطمینان (0-1)
    trace: Dict[str, Any]            # جزئیات کامل محاسبات
    fallback_penalties: float        # مجموع جریمه‌های ناشی از Fallback


class ConfidenceManager:
    def __init__(self,
                 threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None,
                 **kwargs):
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()
        self._load_config()
        self._last_trace: Dict[str, Any] = {}
        self._last_unified_warnings: Dict[str, Any] = {}
        # R-20: protect mutable per-instance state from concurrent access
        self._state_lock = threading.RLock()
        # بارگذاری gate_thresholds از ThresholdManager
        self.gate_thresholds = self._load_gate_thresholds()

        # وزن‌های confidence (می‌توانند از کانفیگ خوانده شوند)
        cfg = self.config.get('confidence_manager', default={})
        self.confidence_score_weight = cfg.get('confidence_score_weight', 0.5)
        self.data_trust_weight = cfg.get('data_trust_weight', 0.5)

        # ✅ F‑26: ثبت نسخه در log
        logger.info(
            "ConfidenceManager initialized (MODULE_VERSION=%s, "
            "gate_thresholds=%s)",
            MODULE_VERSION, self.gate_thresholds
        )

    def _load_gate_thresholds(self) -> Dict[str, float]:
        """بارگذاری gate_thresholds از ThresholdManager یا fallback."""
        if self.tm and hasattr(self.tm, 'get_gate_thresholds'):
            try:
                return self.tm.get_gate_thresholds()
            except Exception as e:
                logger.warning(f"Error loading gate_thresholds from ThresholdManager: {e}. Using defaults.")
        return {
            "FULL": 0.65,
            "CONDITIONAL": 0.5,
            "WEAK": 0.4,
            "NO_VERDICT": 0.4
        }

    def _load_config(self):
        cfg = self.config.get('confidence_manager', default={})

        self.warning_reconciliation_policy = cfg.get(
            'warning_reconciliation_policy', 'unified_from_normalized'
        )

        self.stability_factor_min = self.tm.get_value(
            "THR_STABILITY_FACTOR_MIN",
            default=cfg.get('stability_factor_min', 0.65)  # P2-05: aligned with THR_STABILITY_FACTOR_MIN
        )

        self.star_thresholds = {
            5: self.tm.get_value("THR_STARS_FIVE"),
            4: self.tm.get_value("THR_STARS_FOUR"),
            3: self.tm.get_value("THR_STARS_THREE"),
            2: self.tm.get_value("THR_STARS_TWO"),
            1: self.tm.get_value("THR_STARS_ONE"),
        }

        self.module_dispersion_max_penalty = cfg.get('module_dispersion_max_penalty', 15.0)
        self.module_dispersion_spread_divisor = cfg.get('module_dispersion_spread_divisor', 25.0)
        self.module_dispersion_avg_baseline = cfg.get('module_dispersion_avg_baseline', 60.0)
        self.module_dispersion_avg_scale = cfg.get('module_dispersion_avg_scale', 20.0)
        self.classification_bonus_center = cfg.get('classification_bonus_center', 0.7)
        self.classification_bonus_scale = cfg.get('classification_bonus_scale', 0.2)
        self.data_trust_center = cfg.get('data_trust_center', 70.0)
        self.data_trust_scale = cfg.get('data_trust_scale', 20.0)
        self.data_trust_default_missing = cfg.get('data_trust_default_missing', 50.0)
        self.default_overall = cfg.get('default_overall', 0.5)
        self.default_coverage = cfg.get('default_coverage', 0.5)
        self.default_reliability = cfg.get('default_reliability', 0.5)

        self.data_trust_weights = cfg.get('data_trust_weights', {
            'overall': 0.6,
            'coverage': 0.25,
            'reliability': 0.15,
        })
        self._validate_data_trust_weights(self.data_trust_weights)

        self.risk_penalty_map = cfg.get('risk_penalty_map', {
            'low': 0,
            'medium': 5,
            'high': 12,
            'critical': 20,
        })

        self.consistency_stability_cap = cfg.get('consistency_stability_cap', 70.0)

        self.data_risk_penalty_enabled = cfg.get('data_risk_penalty_enabled', True)
        self.data_risk_penalty_map = cfg.get('data_risk_penalty_map', {
            'moderate': 0.03,
            'high': 0.08,
            'critical': 0.15,
        })

        self.consistency_warning_penalty = cfg.get('consistency_warning_penalty', 0.05)
        self.consistency_warning_penalty_max = cfg.get('consistency_warning_penalty_max', 0.10)

        self.data_risk_thresholds = cfg.get('data_risk_thresholds', {
            'critical': 30,
            'high': 20,
            'moderate': 10,
        })
        self.data_risk_warning_penalty = cfg.get('data_risk_warning_penalty', 10.0)

        self.warning_severity_map = {
            'DATA_ANOMALY': 'critical',
            'DATA_CONSISTENCY': 'major',
            'PE_PRICE_EPS_MISMATCH': 'major',
            'DATA_CONTRACT_VIOLATION': 'critical',
            'DEBT_ASSET_CRITICAL': 'critical',
            'DPS_GT_EPS_WARNING': 'major',
            'ROA_GT_ROE': 'major',
            'EPS_NEGATIVE': 'major',
            'VALUE_CLIPPED': 'minor',
            'DEFAULT_USED': 'minor',
            'FIELD_CONVERTED': 'minor',
            'SUSPICIOUS_CONVERSION': 'minor',
            'FIELD_OUT_OF_RANGE': 'major',
            'UNIT_AMBIGUITY': 'critical',
            'CONFIG_DRIFT': 'critical',
        }

        self.warning_penalty_map = cfg.get('warning_penalty_map', {
            'critical': 25,
            'major': 10,
            'minor': 0,
            'info': 0,
        })

        # ✅ D-2: composite weights for get_decision_confidence().
        # These are NOT the same as data_trust_weights (used elsewhere).
        # They define how the three distinct confidences combine.
        self.decision_confidence_weights = cfg.get(
            'decision_confidence_weights',
            {
                'conviction': 0.5,
                'data_trust': 0.25,
                'model': 0.25,
            },
        )

    def _validate_data_trust_weights(self, weights: Dict[str, float]) -> None:
        required_keys = {'overall', 'coverage', 'reliability'}
        if set(weights.keys()) != required_keys:
            raise ValueError(
                f"data_trust_weights must contain exactly {sorted(required_keys)}, got {sorted(weights.keys())}"
            )
        total = sum(weights.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"data_trust_weights sum to {total}, expected 1.0")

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
        """P0-2: emit effect observation. Paired with _record_threshold."""
        if self.runtime_collector:
            self.runtime_collector.observe_effect(
                effect_id=effect_id,
                observed_magnitude=observed_magnitude,
                applied=applied,
                numeric_impact=numeric_impact,
                source_threshold_id=source_threshold_id,
                source_location=source_location,
            )

    def _record_fallback(self, fallback: FallbackContract) -> None:
        """ثبت fallback در runtime collector و نگهداری در trace."""
        # ✅ PATCH-72c (Cycle 2, F-06): افزودن try/except با ERROR log.
        # دلیل: record_fallback خودش try/except داخلی دارد، ولی اگر
        # به هر دلیل raise کند (مثلاً باگ داخلی یا خطای حافظه)، اینجا
        # باید به‌عنوان GOVERNANCE_DEGRADATION ثبت شود — نه silent crash.
        # مرجع: ممیزی Cycle 2 — F-06.
        if self.runtime_collector:
            try:
                record_fallback(self.runtime_collector, fallback)
            except Exception as e:
                logger.error(
                    "GOVERNANCE_DEGRADATION: ConfidenceManager._record_fallback "
                    "failed for fallback_id=%s: %s",
                    fallback.fallback_id,
                    e,
                )
        if 'fallbacks' not in self._last_trace:
            self._last_trace['fallbacks'] = []
        self._last_trace['fallbacks'].append({
            'fallback_id': fallback.fallback_id,
            'reason': fallback.reason,
            'default_value': fallback.default_value,
            'reliability_penalty': fallback.reliability_penalty,
            'source': fallback.source
        })

    def _compute_data_risk_level(self, data: NormalizedStockData) -> str:
        """محاسبه سطح ریسک داده (low/moderate/high/critical)."""
        if not hasattr(data, '_quality_report') or data._quality_report is None:
            return 'unknown'

        qr = data._quality_report
        overall_quality = qr.get('overall_quality')
        if overall_quality is None:
            return 'unknown'

        warning_count = 0
        if hasattr(data, '_warnings'):
            for w in data._warnings:
                w_type = None
                if isinstance(w, dict):
                    _wt_str = w.get('type')
                    if isinstance(_wt_str, str):
                        try:
                            w_type = WarningType(_wt_str)
                        except ValueError:
                            w_type = None
                elif isinstance(w, WarningType):
                    w_type = w
                elif hasattr(w, 'type'):
                    try:
                        w_type = WarningType(w.type)
                    except ValueError:
                        pass
                if w_type in (
                    # ✅ P0-1-Ext: DATA_CONSISTENCY و PE_PRICE_EPS_MISMATCH حذف شدند.
                    # I-1: relationship diagnostics نباید data_risk را افزایش دهند.
                    WarningType.DATA_ANOMALY,
                    WarningType.DATA_CONTRACT_VIOLATION,
                    WarningType.DEBT_ASSET_CRITICAL,
                    WarningType.SUSPICIOUS_CONVERSION
                ):
                    warning_count += 1

        data_risk = (1.0 - overall_quality) * 100.0 + warning_count * self.data_risk_warning_penalty
        data_risk = min(100.0, max(0.0, data_risk))

        if data_risk >= self.data_risk_thresholds['critical']:
            return 'critical'
        elif data_risk >= self.data_risk_thresholds['high']:
            return 'high'
        elif data_risk >= self.data_risk_thresholds['moderate']:
            return 'moderate'
        else:
            return 'low'

    def compute_unified_warnings(self, data: NormalizedStockData,
                                  validator_report: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        warnings = []
        major_warning_ids = []
        consistency_count = 0
        # FIX-#6 (app3): optional validator_report to merge pair-consistency
        # warnings (IDENTICAL_PAIR_VALUES, CONFLICTING_GROWTH_VALUES) that
        # data_validator writes directly to consistency_warnings (not to
        # data._warnings). See merge block below.

        if self.warning_reconciliation_policy != 'unified_from_normalized':
            return {
                'warnings': [],
                'major_warning_ids': [],
                'consistency_warnings_count': 0,
                'policy': self.warning_reconciliation_policy,
            }

        if hasattr(data, '_warnings'):
            for w in data._warnings:
                warning_type = None
                if isinstance(w, dict):
                    _wt = w.get('type')
                    if isinstance(_wt, str):
                        warning_type = _wt
                elif hasattr(w, 'value'):
                    warning_type = w.value
                elif isinstance(w, str):
                    warning_type = w

                if warning_type is None:
                    continue

                severity = self.warning_severity_map.get(warning_type, 'minor')
                penalty = self.warning_penalty_map.get(severity, 0)
                warning_id = f"normalized_warning_{warning_type}"

                warnings.append({
                    'id': warning_id,
                    'type': warning_type,
                    'severity': severity,
                    'penalty': penalty,
                    'diagnostic_only': True,
                    'source': 'SmartDataManager._warnings',
                })

                if severity in ('critical', 'major'):
                    # P11-FIX: فقط id ذخیره شود
                    major_warning_ids.append(_p11_extract_warning_id(warning_id))
                if warning_type in ('DATA_CONSISTENCY', 'PE_PRICE_EPS_MISMATCH'):
                    consistency_count += 1

        if hasattr(data, '_anomaly_details'):
            for anomaly in data._anomaly_details:
                field = anomaly.get('field', 'unknown')
                severity = anomaly.get('severity', 'moderate')
                anomaly_severity_map = {
                    'extreme': 'critical',
                    'high': 'major',
                    'moderate': 'minor',
                }
                mapped_severity = anomaly_severity_map.get(severity, 'minor')
                penalty = self.warning_penalty_map.get(mapped_severity, 0)
                warning_id = f"anomaly_{field}_{severity}"

                warnings.append({
                    'id': warning_id,
                    'type': 'DATA_ANOMALY',
                    'field': field,
                    'severity': mapped_severity,
                    'penalty': penalty,
                    'diagnostic_only': True,
                    'source': 'SmartDataManager._anomaly_details',
                })

                if mapped_severity in ('critical', 'major'):
                    # P11-FIX: فقط id ذخیره شود
                    major_warning_ids.append(_p11_extract_warning_id(warning_id))

        # FIX-#6 (app3): merge data_validator._check_pair_consistency warnings
        # into the unified list. Previously IDENTICAL_PAIR_VALUES and
        # CONFLICTING_GROWTH_VALUES went only into
        # data_validator_report.consistency_warnings, NOT into
        # major_warning_ids. The three lists (flags, narrative,
        # major_warning_ids) disagreed. Now all three share the same
        # warning id space for these two id types.
        _PAIR_WARNING_IDS_FIX6 = ('IDENTICAL_PAIR_VALUES', 'CONFLICTING_GROWTH_VALUES')
        _vr_fix6 = validator_report
        if _vr_fix6 is None:
            _vr_fix6 = getattr(data, '_data_validator_report', None)
        if isinstance(_vr_fix6, dict):
            _pair_warnings_fix6 = _vr_fix6.get('consistency_warnings') or []
            if isinstance(_pair_warnings_fix6, list):
                _seen_ids_fix6 = {w.get('id') for w in warnings if isinstance(w, dict)}
                for _pw in _pair_warnings_fix6:
                    if not isinstance(_pw, dict):
                        continue
                    _ptype_raw = _pw.get('type') or _pw.get('rule')
                    if _ptype_raw not in _PAIR_WARNING_IDS_FIX6:
                        continue
                    _pid = str(_ptype_raw)
                    if _pid in _seen_ids_fix6:
                        continue
                    _psev = _pw.get('severity', 'minor')
                    warnings.append({
                        'id': _pid,
                        'type': _ptype_raw,
                        'severity': _psev,
                        'penalty': _pw.get('penalty', 0),
                        'diagnostic_only': True,
                        'source': 'data_validator.consistency_warnings',
                    })
                    _seen_ids_fix6.add(_pid)
                    if _psev in ('critical', 'major'):
                        major_warning_ids.append(_pid)

        unified = {
            'warnings': warnings,
            'major_warning_ids': major_warning_ids,
            'consistency_warnings_count': consistency_count,
            'policy': self.warning_reconciliation_policy,
        }

        # R-20: atomic write of shared state
        with self._state_lock:
            self._last_unified_warnings = unified
            self._last_trace['unified_warnings'] = unified
        return unified

    def get_last_unified_warnings(self) -> Dict[str, Any]:
        # R-20: read under lock
        with self._state_lock:
            return dict(self._last_unified_warnings)

    def _compute_data_trust_raw(self, overall: float, coverage: float, reliability: float) -> float:
        """محاسبه امتیاز Data Trust (0-100)."""
        overall_norm = max(0.0, min(1.0, overall))
        coverage_norm = max(0.0, min(1.0, coverage))
        reliability_norm = max(0.0, min(1.0, reliability))
        trust = (
            self.data_trust_weights['overall'] * overall_norm +
            self.data_trust_weights['coverage'] * coverage_norm +
            self.data_trust_weights['reliability'] * reliability_norm
        ) * 100.0
        return trust

    def _compute_data_trust_with_status(self, data: NormalizedStockData) -> Dict[str, Any]:
        """محاسبه Data Trust با وضعیت و جزئیات جریمه‌ها."""
        if not hasattr(data, '_quality_report') or data._quality_report is None:
            fb = create_fallback(
                fallback_id="DATA_TRUST_MISSING_QUALITY_REPORT",
                reason="missing_quality_report",
                source="confidence_manager.ConfidenceManager._compute_data_trust_with_status",
                default_value=self.data_trust_default_missing,
                reliability_penalty=0.3,
                numeric_effect=0.0
            )
            self._record_fallback(fb)
            return {
                'score': fb.default_value,
                'status': 'missing',
                'is_default_prior': True,
                'penalties': [{'reason': 'fallback_missing_quality_report', 'penalty': fb.reliability_penalty}],
                'components': {'overall': None, 'coverage': None, 'reliability': None},
                'fallback_id': fb.fallback_id,
            }

        qr = data._quality_report
        overall = qr.get('overall_quality', self.default_overall)
        coverage = qr.get('effective_coverage', qr.get('completeness_score', self.default_coverage))
        reliability = qr.get('reliability_score', self.default_reliability)

        if not all(isinstance(x, (int, float)) for x in (overall, coverage, reliability)):
            fb = create_fallback(
                fallback_id="DATA_TRUST_INVALID_COMPONENTS",
                reason="invalid_quality_report_values",
                source="confidence_manager.ConfidenceManager._compute_data_trust_with_status",
                default_value=self.data_trust_default_missing,
                reliability_penalty=0.3,
                numeric_effect=0.0
            )
            self._record_fallback(fb)
            return {
                'score': fb.default_value,
                'status': 'invalid',
                'is_default_prior': True,
                'penalties': [{'reason': 'fallback_invalid_components', 'penalty': fb.reliability_penalty}],
                'components': {'overall': None, 'coverage': None, 'reliability': None},
                'fallback_id': fb.fallback_id,
            }

        trust = self._compute_data_trust_raw(overall, coverage, reliability)

        penalty_details = []
        penalty_applied = False

        lineage_map = getattr(data, '_lineage', {}) or {}

        # ✅ PATCH-12 FIX (BUG-009): apply PERIOD_ALIGNMENT per-field,
        # not just the first occurrence. Capped to prevent runaway penalty.
        MAX_PERIOD_ALIGNMENT_PENALTY = 20.0
        period_alignment_total = 0.0

        for field, lineage in lineage_map.items():
            transformations = getattr(lineage, 'transformations', []) or []
            for transformation in transformations:
                if 'PERIOD_ALIGNMENT_WARNING' in str(transformation):
                    remaining = MAX_PERIOD_ALIGNMENT_PENALTY - period_alignment_total
                    if remaining <= 0.0:
                        break
                    applied = min(5.0, remaining)
                    trust = max(0.0, trust - applied)
                    period_alignment_total += applied
                    penalty_details.append({
                        'reason': 'PERIOD_ALIGNMENT_WARNING',
                        'field': field,
                        'penalty': applied,
                    })
                    penalty_applied = True
                    # NOTE: no break — multiple warnings in same field allowed
            # NOTE: no outer break — iterate all fields

        last_update = (
            getattr(data, 'last_update', None)
            or getattr(data, '_last_update', None)
        )

        if last_update is None:
            trust = max(0.0, trust - 3.0)
            penalty_details.append({
                'reason': 'freshness_missing',
                'penalty': 3.0
            })
            penalty_applied = True

        status = 'computed_with_penalty' if penalty_applied else 'computed'

        components = {
            'overall': round(max(0.0, min(1.0, overall)) * 100.0, 1),
            'coverage': round(max(0.0, min(1.0, coverage)) * 100.0, 1),
            'reliability': round(max(0.0, min(1.0, reliability)) * 100.0, 1)
        }

        return {
            'score': round(trust, 1),
            'status': status,
            'is_default_prior': False,
            'penalties': penalty_details,
            'components': components
        }

    def compute_data_trust(self,
                           data: Optional[NormalizedStockData] = None,
                           coverage: Optional[float] = None,
                           reliability: Optional[float] = None,
                           overall: Optional[float] = None) -> float:
        """محاسبه Data Trust (0-100)."""
        if data is None and (coverage is None or reliability is None or overall is None):
            fb = create_fallback(
                fallback_id="DATA_TRUST_NO_INPUT",
                reason="missing_all_components",
                source="confidence_manager.ConfidenceManager.compute_data_trust",
                default_value=self.data_trust_default_missing,
                reliability_penalty=0.3,
                numeric_effect=0.0
            )
            self._record_fallback(fb)
            return fb.default_value

        if data is not None and (coverage is None or reliability is None or overall is None):
            result = self._compute_data_trust_with_status(data)
            trust_score = result['score']
        else:
            if overall is None:
                overall = self.default_overall
            if coverage is None:
                coverage = self.default_coverage
            if reliability is None:
                reliability = self.default_reliability
            trust_score = self._compute_data_trust_raw(overall, coverage, reliability)

        self._last_trace['data_trust'] = {
            'score': trust_score,
            'status': 'computed_from_components' if data is None else 'computed_from_data',
            'penalties': [],
            'formula': 'weighted average of overall quality, coverage, reliability',
            'weights': self.data_trust_weights,
            'trust_scale': '0_100',
            'components': {
                'overall': round(overall * 100, 1) if isinstance(overall, (int, float)) else None,
                'coverage': round(coverage * 100, 1) if isinstance(coverage, (int, float)) else None,
                'reliability': round(reliability * 100, 1) if isinstance(reliability, (int, float)) else None,
            }
        }
        return trust_score

    def compute_data_trust_and_status(self, data=None,
                                        coverage=None,
                                        reliability=None,
                                        overall=None):
        """CM-1 (app11): return dict with score + status + fallback_id.

        Bridges the internal _compute_data_trust_with_status() to the
        public API WITHOUT changing compute_data_trust()'s signature.
        Existing callers that read just the score keep working.

        Modes:
          data not None         -> full status from _compute_data_trust_with_status
          components provided   -> synthesized dict, status='computed_from_components'
          nothing provided      -> fallback dict, status='missing'
        """
        if data is not None:
            return self._compute_data_trust_with_status(data)

        if (coverage is not None and reliability is not None
                and overall is not None):
            _score = self._compute_data_trust_raw(
                overall, coverage, reliability)
            return {
                'score': round(float(_score), 1),
                'status': 'computed_from_components',
                'is_default_prior': False,
                'penalties': [],
                'components': {
                    'overall': round(float(overall) * 100.0, 1),
                    'coverage': round(float(coverage) * 100.0, 1),
                    'reliability': round(float(reliability) * 100.0, 1),
                },
                'fallback_id': None,
            }

        return {
            'score': float(self.data_trust_default_missing),
            'status': 'missing',
            'is_default_prior': True,
            'penalties': [{'reason': 'fallback_no_input', 'penalty': 0.3}],
            'components': {'overall': None, 'coverage': None, 'reliability': None},
            'fallback_id': 'DATA_TRUST_NO_INPUT',
        }

    def estimate_stability(self,
                           module_scores: Optional[Dict[str, Any]] = None,
                           historical_scores: Optional[List[float]] = None) -> float:
        """محاسبه Stability Score (0-100)."""
        if historical_scores and len(historical_scores) >= 2:
            mean = sum(historical_scores) / len(historical_scores)
            if mean == 0:
                return 100.0
            std = (sum((x - mean) ** 2 for x in historical_scores) / len(historical_scores)) ** 0.5
            cv = std / abs(mean)
            stability = max(0.0, 100.0 - cv * 100.0)
            return round(stability, 1)

        if module_scores:
            scores = [v.get('score') if isinstance(v, dict) else v for v in module_scores.values()]
            scores = [s for s in scores if isinstance(s, (int, float))]
            if len(scores) >= 2:
                spread = max(scores) - min(scores)
                stability = max(0.0, 100.0 - spread * 2.0)
                return round(stability, 1)
            elif len(scores) == 1:
                return 100.0

        fb = create_fallback(
            fallback_id="STABILITY_ESTIMATE_NO_DATA",
            reason="insufficient_data",
            source="confidence_manager.ConfidenceManager.estimate_stability",
            default_value=50.0,
            reliability_penalty=0.2,
            numeric_effect=0.0
        )
        self._record_fallback(fb)
        return fb.default_value

    def compute_stability_components(self,
                                     module_scores: Optional[Dict[str, Any]] = None,
                                     historical_scores: Optional[List[float]] = None) -> Dict[str, Any]:
        """جزئیات محاسبه stability."""
        stability = self.estimate_stability(module_scores, historical_scores)
        return {
            'stability_score': stability,
            'method': 'historical_cv' if historical_scores else 'module_spread',
            'module_scores_used': bool(module_scores),
            'historical_scores_used': bool(historical_scores),
        }

    def _apply_fallback_penalty_to_reliability(self,
                                               reliability: float,
                                               fallbacks: Optional[List[FallbackContract]]) -> Tuple[float, float]:
        """کاهش reliability بر اساس مجموع جریمه‌های fallback."""
        if not fallbacks:
            return reliability, 0.0
        total_penalty = sum(fb.reliability_penalty for fb in fallbacks)
        adjusted = max(0.0, reliability - total_penalty)
        return adjusted, total_penalty

    def compute_confidence(self,
                           score: float,
                           coverage: float,
                           reliability: float,
                           overall: Optional[float] = None,
                           fallbacks: Optional[List[FallbackContract]] = None) -> float:
        """محاسبه Confidence نهایی (0-100)."""
        adjusted_reliability, total_fallback_penalty = self._apply_fallback_penalty_to_reliability(
            reliability, fallbacks
        )

        data_trust = self.compute_data_trust(
            data=None,
            coverage=coverage,
            reliability=adjusted_reliability,
            overall=overall if overall is not None else self.default_overall
        )

        weight_score = self.confidence_score_weight
        weight_trust = self.data_trust_weight
        total_weight = weight_score + weight_trust
        if abs(total_weight - 1.0) > 1e-6:
            weight_score /= total_weight
            weight_trust /= total_weight

        confidence = score * weight_score + data_trust * weight_trust

        self._last_trace['confidence_calculation'] = {
            'score': score,
            'coverage': coverage,
            'reliability_original': reliability,
            'reliability_adjusted': adjusted_reliability,
            'fallback_penalties': total_fallback_penalty,
            'data_trust': data_trust,
            'confidence': confidence,
            'weights': {
                'score': weight_score,
                'data_trust': weight_trust,
            },
            'fallbacks': [fb.fallback_id for fb in fallbacks] if fallbacks else [],
        }

        return round(max(0.0, min(100.0, confidence)), 1)

    def _conviction_label(self, conviction_score: float) -> str:
        """تبدیل conviction عددی (0-1) به برچسب."""
        if conviction_score >= 0.7:
            return "HIGH"
        elif conviction_score >= 0.5:
            return "MEDIUM"
        else:
            return "LOW"

    # -----------------------------------------------------------------
    # ✅ D-2: three distinct confidences — data, model, decision
    # -----------------------------------------------------------------
    def get_data_confidence(self, data) -> Optional[float]:
        """D-2: data quality confidence (0-100).

        Alias wrapper around compute_data_trust(). Exists to make the
        semantic role explicit at call sites (the number answers the
        question: "how much do we trust the INPUT DATA?").
        """
        if data is None:
            return self.data_trust_default_missing
        try:
            return self.compute_data_trust(data)
        except Exception as e:
            logger.warning(
                "D-2: get_data_confidence failed: %s", e, exc_info=True
            )
            return self.data_trust_default_missing

    def get_model_confidence(self, module_scores) -> Optional[float]:
        """D-2: model consistency confidence (0-100).

        Measures how coherent the module scores are with each other.
        High value = modules agree (low dispersion).
        Low value  = modules disagree (high dispersion).

        Returns None if fewer than 2 valid module scores are available.
        """
        if not module_scores:
            return None

        scores = []
        for v in module_scores.values():
            s = v.get('score') if isinstance(v, dict) else v
            if isinstance(s, (int, float)) and not isinstance(s, bool):
                try:
                    f = float(s)
                    if math.isfinite(f):
                        scores.append(f)
                except (TypeError, ValueError):
                    continue

        if len(scores) < 2:
            return None

        spread = max(scores) - min(scores)
        avg = sum(scores) / len(scores)
        penalty = min(
            self.module_dispersion_max_penalty,
            spread / self.module_dispersion_spread_divisor
            + abs(avg - self.module_dispersion_avg_baseline)
            / self.module_dispersion_avg_scale,
        )
        return round(max(0.0, min(100.0, 100.0 - penalty)), 1)

    def get_decision_confidence(
        self,
        conviction: Optional[float],
        data_trust: Optional[float],
        model_confidence: Optional[float],
    ) -> Optional[float]:
        """D-2: decision-grade confidence (0-100).

        Composite of the three inputs, weighted by
        self.decision_confidence_weights. Missing components are
        excluded and the remaining weights are renormalized.

        Returns None if no component is available.
        """
        w = self.decision_confidence_weights
        pairs = []

        if isinstance(conviction, (int, float)) and not isinstance(conviction, bool):
            pairs.append((float(conviction) * 100.0, w.get('conviction', 0.5)))
        if isinstance(data_trust, (int, float)) and not isinstance(data_trust, bool):
            pairs.append((float(data_trust), w.get('data_trust', 0.25)))
        if isinstance(model_confidence, (int, float)) and not isinstance(model_confidence, bool):
            pairs.append((float(model_confidence), w.get('model', 0.25)))

        if not pairs:
            return None

        total_weight = sum(wt for _, wt in pairs)
        if total_weight <= 0:
            return None

        composite = sum(val * wt for val, wt in pairs) / total_weight
        return round(max(0.0, min(100.0, composite)), 1)

    # F-160 (app22): process-level flag to emit no-op warning once.
    _conviction_noop_warned = False

    def compute_conviction(self,
                           confidence_score: Optional[float] = None,
                           coverage: Optional[float] = None,
                           data_trust: Optional[float] = None,
                           risk_level: str = 'medium',
                           module_scores: Optional[Dict[str, Any]] = None,
                           analysis_confidence: Optional[float] = None,
                           data: Optional[NormalizedStockData] = None,
                           **kwargs) -> float:
        """محاسبه Conviction خام (0-1) بدون اعمال Stability.

        IMP-01 (audit-2026-09-30) — explicit kwarg semantics:

        Accepted-but-IGNORED kwargs (intentional, per Decision-2=B):

          • flag_severity_score (float)
              Passed by pipeline.py but NOT consumed here.
              Rationale: Decision-2=B declares flags as diagnostic-only.
              They do not influence conviction. Flag effects propagate
              via:
                - RecommendationEngine.FLAG_STAR_CAPS (star cap)
                - runtime_evidence observations (audit trail)
                - ConstraintEngine (constraint trace)
              but NOT via conviction.

          • classification_probability (float)
              Passed by pipeline.py but NOT consumed here.
              Rationale: classification is informational only
              (classification_status = "indicative"). It does not
              gate or adjust the conviction score.

        Alias behavior:

          • confidence_score and analysis_confidence are aliases.
            If both are provided, confidence_score wins (explicit
            precedence, not "whichever is non-None").

        Forward compatibility:

          • Any additional **kwargs are silently ignored. This is
            deliberate: callers may pass diagnostic metadata
            without coupling to this implementation.
        """
        # F-160 (app22): these kwargs are accepted for caller
        # compatibility but DO NOT affect computation. Documented in
        # FIS_INVESTIGATION_LOG F-160. Decision: no-op + WARNING.
        _ignored_160 = []
        if 'flag_severity_score' in kwargs and kwargs['flag_severity_score'] is not None:
            _ignored_160.append('flag_severity_score')
        if 'classification_probability' in kwargs and kwargs['classification_probability'] is not None:
            _ignored_160.append('classification_probability')
        if _ignored_160 and not ConfidenceManager._conviction_noop_warned:
            try:
                logger.warning(
                    "F-160: compute_conviction received kwargs that DO NOT "
                    "affect the result: %s. See F-160 for the decision "
                    "(no-op + WARNING, option C).",
                    _ignored_160,
                )
                ConfidenceManager._conviction_noop_warned = True
            except Exception:
                pass

        if confidence_score is None and analysis_confidence is not None:
            confidence_score = analysis_confidence
        if confidence_score is None:
            confidence_score = 50.0

        if data_trust is None and data is not None:
            data_trust = self.compute_data_trust(data)

        trace_steps = []
        current = max(0.0, min(1.0, float(confidence_score) / 100.0))
        base_conviction = current

        trace_steps.append({
            'step': 'data_trust',
            'input': data_trust,
            'modifier': 0.0,
            'before': round(current, 6),
            'after': round(current, 6),
            'delta': 0.0,
            'note': ('base confidence already represents data trust; no second application'
                     if kwargs.get('evidence_confidence_mode') else
                     'data trust is represented by confidence_score; no duplicate modifier'),
        })

        if module_scores:
            scores = [v.get('score') if isinstance(v, dict) else v for v in module_scores.values()]
            scores = [float(s) for s in scores
                      if isinstance(s, (int, float)) and not isinstance(s, bool)
                      and math.isfinite(float(s))]
            if len(scores) >= 2:
                spread = max(scores) - min(scores)
                avg = sum(scores) / len(scores)
                diagnostic_penalty = min(
                    self.module_dispersion_max_penalty,
                    spread / self.module_dispersion_spread_divisor +
                    abs(avg - self.module_dispersion_avg_baseline) / self.module_dispersion_avg_scale
                )
                trace_steps.append({
                    'step': 'module_dispersion',
                    'input': {'spread': spread, 'avg': avg},
                    'modifier': 0.0,
                    'before': round(current, 6),
                    'after': round(current, 6),
                    'delta': 0.0,
                    'diagnostic_penalty_not_applied': round(diagnostic_penalty, 6),
                    'diagnostic_only': True,
                    'note': 'module score dispersion is economic thesis divergence, not evidence unreliability',
                })
            else:
                trace_steps.append({
                    'step': 'module_dispersion', 'input': None,
                    'modifier': 0.0, 'before': round(current, 6),
                    'after': round(current, 6), 'delta': 0.0,
                    'note': 'insufficient modules',
                })
        else:
            trace_steps.append({
                'step': 'module_dispersion', 'input': None,
                'modifier': 0.0, 'before': round(current, 6),
                'after': round(current, 6), 'delta': 0.0,
                'note': 'module_scores missing',
            })

        risk_key = str(risk_level).lower()
        penalty_value = self.risk_penalty_map.get(risk_key)
        trace_steps.append({
            'step': 'risk_penalty',
            'input': risk_level,
            'modifier': 0.0,
            'before': round(current, 6),
            'after': round(current, 6),
            'delta': 0.0,
            'diagnostic_penalty_not_applied': (
                round(float(penalty_value), 6) if isinstance(penalty_value, (int, float)) else None
            ),
            'diagnostic_only': True,
            'note': 'fundamental risk is handled by risk/constraint layers, not evidence-confidence gate',
        })

        data_risk_level = 'low'
        if data is not None:
            data_risk_level = self._compute_data_risk_level(data)

        penalty = 0.0
        if self.data_risk_penalty_enabled and data_risk_level in self.data_risk_penalty_map:
            penalty = self.data_risk_penalty_map.get(data_risk_level, 0.0)

        if penalty > 0:
            before = current
            current = max(0.0, min(1.0, current - penalty))
            trace_steps.append({
                'step': 'data_risk_penalty',
                'input': data_risk_level,
                'modifier': round(-penalty, 6),
                'before': round(before, 6),
                'after': round(current, 6),
                'delta': round(current - before, 6),
                'formula': '-data_risk_penalty',
            })
        else:
            trace_steps.append({
                'step': 'data_risk_penalty',
                'input': data_risk_level,
                'modifier': 0.0,
                'before': round(current, 6),
                'after': round(current, 6),
                'delta': 0.0,
                'note': 'no penalty',
            })

        # ✅ P0-1-Ext: DATA_CONSISTENCY و PE_PRICE_EPS_MISMATCH حذف شدند.
        # I-1: relationship diagnostics نباید conviction را کاهش دهند.
        # app22 (2026-11-03): the previous `if consistency_warning_count > 0`
        # branch was DEAD (count is hardcoded 0 per P0-1-Ext). Removed to
        # eliminate ~15 lines of unreachable code. The zero-impact trace
        # step is preserved (same shape) for downstream trace consumers.
        trace_steps.append({
            'step': 'consistency_warning_penalty',
            'input': 0,
            'modifier': 0.0,
            'before': round(current, 6),
            'after': round(current, 6),
            'delta': 0.0,
            'note': 'no consistency warnings (P0-1-Ext: relationship diagnostics disabled)',
        })

        final_conviction = current

        with self._state_lock:
            self._last_trace['conviction'] = {
                'base_confidence': confidence_score,
                'base_conviction': round(base_conviction, 6),
                'steps': trace_steps,
                'final_conviction_before_stability': round(final_conviction, 6),
                'final_conviction': round(final_conviction, 6),
                'stability_applied': False,
                'stability_application_count': 0,
                'conviction_scale': '0_1',
                'data_risk_level': data_risk_level,
                'data_risk_penalty_enabled': self.data_risk_penalty_enabled,
                'data_risk_penalty_applied': penalty,
            }

        return round(final_conviction, 6)

    def apply_stability_confidence(self, conviction: float, analysis_stability: float,
                                   data: Optional[NormalizedStockData] = None,
                                   **kwargs) -> Tuple[float, float, float, int]:
        raw_conviction = conviction
        observed_stability = analysis_stability / 100.0 if isinstance(analysis_stability, (int, float)) else None

        if observed_stability is None:
            fb = create_fallback(
                fallback_id="STABILITY_FACTOR_MISSING",
                reason="missing_analysis_stability",
                source="confidence_manager.ConfidenceManager.apply_stability_confidence",
                default_value=self.stability_factor_min,
                reliability_penalty=0.2,
                numeric_effect=0.0
            )
            self._record_fallback(fb)
            stability_factor = fb.default_value
            triggered = False
        else:
            # APP54: linear interpolation instead of max() step function.
            # Old: max(floor, observed) — all samples below floor got same value.
            # New: floor + (1 - floor) × observed — smooth differentiation.
            _obs_clamped = max(0.0, min(1.0, observed_stability))
            stability_factor = (
                self.stability_factor_min
                + (1.0 - self.stability_factor_min) * _obs_clamped
            )
            # T-1 FIX: threshold triggers ONLY when stability falls below floor
            triggered = _obs_clamped < self.stability_factor_min

        adjusted_conviction = max(0.0, min(1.0, stability_factor * raw_conviction))
        application_count = 1

        score_for_stars = adjusted_conviction * 100.0
        star_rating = 0
        for stars, threshold in sorted(self.star_thresholds.items(), reverse=True):
            if threshold is not None and score_for_stars >= threshold:
                star_rating = stars
                break

        self._record_threshold(
            threshold_id="THR_STABILITY_FACTOR_MIN",
            observed_value=observed_stability,
            evaluated=True,
            triggered=triggered,
            effect_executed=triggered,
            effect_value=adjusted_conviction if triggered else None,
            effect_id="EFF_STABILITY_FACTOR_MIN",
            source_location="confidence_manager.py::apply_stability_confidence"
        )
        # P0-2: emit paired effect observation for stability factor
        self._record_effect(
            effect_id="EFF_STABILITY_FACTOR_MIN",
            observed_magnitude=observed_stability,
            applied=triggered,
            numeric_impact=None,
            source_threshold_id="THR_STABILITY_FACTOR_MIN",
            source_location="confidence_manager.py::apply_stability_confidence",
        )

        with self._state_lock:
            self._last_trace['stability'] = {
                'raw_conviction': raw_conviction,
                'analysis_stability': analysis_stability,
                'stability_factor_min': self.stability_factor_min,
                'stability_factor': stability_factor,
                'triggered': triggered,
                'adjusted_conviction': adjusted_conviction,
                'decision_conviction': adjusted_conviction,
                'stability_application_count': application_count,
                'star_rating': star_rating,
                'conviction_scale': '0_1',
                'confidence_scale': '0_100',
            }

            if 'conviction' in self._last_trace:
                self._last_trace['conviction']['stability_applied'] = True
                self._last_trace['conviction']['stability_application_count'] = application_count
                self._last_trace['conviction']['final_conviction'] = round(adjusted_conviction, 6)

        return raw_conviction, adjusted_conviction, stability_factor, star_rating

    def update_final_conviction(self, conviction: float) -> None:
        with self._state_lock:
            if 'conviction' in self._last_trace:
                self._last_trace['conviction']['final_conviction'] = round(conviction, 6)
            if 'stability' in self._last_trace:
                self._last_trace['stability']['decision_conviction'] = round(conviction, 6)

    def compute_full_confidence(self,
                                score: float,
                                module_scores: Dict[str, Any],
                                coverage: float,
                                reliability: float,
                                fallbacks: Optional[List[FallbackContract]] = None,
                                historical_scores: Optional[List[float]] = None,
                                data: Optional[NormalizedStockData] = None,
                                risk_level: str = 'medium',
                                **kwargs) -> ConfidenceResult:
        """متد یکپارچه برای محاسبه کامل Confidence و Conviction."""
        adjusted_reliability, total_fallback_penalty = self._apply_fallback_penalty_to_reliability(
            reliability, fallbacks
        )

        if data is not None:
            data_trust = self.compute_data_trust(
                data=None,
                coverage=coverage,
                reliability=adjusted_reliability,
                overall=None
            )
        else:
            data_trust = self.compute_data_trust(
                data=None,
                coverage=coverage,
                reliability=adjusted_reliability,
                overall=kwargs.get('overall', self.default_overall)
            )

        stability = self.estimate_stability(module_scores, historical_scores)

        confidence = self.compute_confidence(
            score=score,
            coverage=coverage,
            reliability=reliability,
            overall=kwargs.get('overall', None),
            fallbacks=fallbacks
        )

        raw_conviction = self.compute_conviction(
            confidence_score=confidence,
            coverage=coverage,
            data_trust=data_trust,
            risk_level=risk_level,
            module_scores=module_scores,
            data=data
        )
        _, adjusted_conviction, _, star_rating = self.apply_stability_confidence(
            raw_conviction, stability, data=data
        )

        conviction_label = self._conviction_label(adjusted_conviction)

        if self.runtime_collector:
            self.runtime_collector.add_observation(
                category="confidence",
                event="confidence_computed",
                details={
                    "confidence": confidence,
                    "conviction": conviction_label,
                    "data_trust": data_trust,
                    "stability": stability,
                    "fallback_penalties": total_fallback_penalty,
                    "trace_id": id(self._last_trace),
                }
            )

        trace = {
            'confidence': confidence,
            'data_trust': data_trust,
            'stability': stability,
            'coverage': coverage,
            'reliability_raw': reliability,
            'reliability_adjusted': adjusted_reliability,
            'fallback_penalties': total_fallback_penalty,
            'fallbacks': [fb.fallback_id for fb in fallbacks] if fallbacks else [],
            'conviction_raw': raw_conviction,
            'conviction_adjusted': adjusted_conviction,
            'conviction_label': conviction_label,
            'star_rating': star_rating,
            'module_scores_used': bool(module_scores),
            'historical_scores_used': bool(historical_scores),
            'timestamp': __import__('datetime').datetime.now().isoformat(),
        }

        self._last_trace['full_confidence'] = trace

        return ConfidenceResult(
            confidence=confidence,
            conviction=conviction_label,
            data_trust=data_trust,
            stability=stability,
            coverage=coverage,
            reliability=adjusted_reliability,
            trace=trace,
            fallback_penalties=total_fallback_penalty,
        )

    def compute_confidence_components(self, data: NormalizedStockData,
                                      module_scores: Dict[str, Any],
                                      analysis_stability: float,
                                      risk_level: str) -> Dict[str, Any]:
        data_trust_result = self._compute_data_trust_with_status(data)
        data_trust = data_trust_result['score']
        data_trust_components = data_trust_result['components']

        data_coverage = data_trust_components['coverage']
        data_reliability = data_trust_components['reliability']

        if hasattr(data, '_quality_report') and data._quality_report:
            qr = data._quality_report
            consistency_score = qr.get('consistency_score')
            plausibility_score = qr.get('plausibility_score')
            if consistency_score is None:
                fb = create_fallback(
                    fallback_id="CONSISTENCY_SCORE_MISSING",
                    reason="missing_consistency_score_in_quality_report",
                    source="confidence_manager.ConfidenceManager.compute_confidence_components",
                    default_value=50.0,
                    reliability_penalty=0.15,
                    numeric_effect=0.0
                )
                self._record_fallback(fb)
                consistency_score = fb.default_value
            else:
                if 0 <= consistency_score <= 1:
                    consistency_score *= 100.0
            if plausibility_score is None:
                fb = create_fallback(
                    fallback_id="PLAUSIBILITY_SCORE_MISSING",
                    reason="missing_plausibility_score_in_quality_report",
                    source="confidence_manager.ConfidenceManager.compute_confidence_components",
                    default_value=50.0,
                    reliability_penalty=0.15,
                    numeric_effect=0.0
                )
                self._record_fallback(fb)
                plausibility_score = fb.default_value
            else:
                if 0 <= plausibility_score <= 1:
                    plausibility_score *= 100.0
        else:
            consistency_score = 50.0
            plausibility_score = 50.0

        data_consistency = round(consistency_score, 1)
        data_plausibility = round(plausibility_score, 1)

        data_risk_level = self._compute_data_risk_level(data)

        data_confidence = data_trust

        model_confidence = 50.0
        if module_scores:
            scores = [v.get('score') if isinstance(v, dict) else v for v in module_scores.values()]
            scores = [s for s in scores if isinstance(s, (int, float))]
            if len(scores) >= 2:
                spread = max(scores) - min(scores)
                avg = sum(scores) / len(scores)
                dispersion_penalty = min(
                    self.module_dispersion_max_penalty,
                    spread / self.module_dispersion_spread_divisor +
                    abs(avg - self.module_dispersion_avg_baseline) / self.module_dispersion_avg_scale
                )
                model_confidence = max(0.0, 100.0 - dispersion_penalty)
            else:
                model_confidence = 50.0
        else:
            model_confidence = 50.0

        economic_conviction = self.compute_conviction(
            confidence_score=None,
            data_trust=data_trust,
            risk_level=risk_level,
            module_scores=module_scores,
            data=data
        )

        components = {
            'data_confidence': round(data_confidence, 1),
            'model_confidence': round(model_confidence, 1),
            'economic_conviction': economic_conviction,
            'data_risk_level': data_risk_level,
            'stability_analysis': analysis_stability,
            'data_trust': round(data_trust, 1),
            'data_consistency': data_consistency,
            'data_plausibility': data_plausibility,
            'data_coverage': data_coverage,
            'data_reliability': data_reliability,
        }

        self._last_trace['components'] = components

        return components

    # ==================== Gate Rule & Limiting Reasons ====================

    def determine_gate(self, confidence: float, conviction: float) -> str:
        # PATCH-43: align gate determination with pipeline (conviction-only).
        #
        # BUGS FIXED (discovered by test_boundaries.py / TEST-002):
        #   1. Previous code used hard-coded 0.7 threshold for FULL,
        #      disagreeing with pipeline gate_thresholds['FULL']=0.65.
        #      Boundary conviction=0.65 returned CONDITIONAL here but
        #      FULL in pipeline -> inconsistent decisions across paths.
        #   2. Previous code returned WEAK whenever confidence>=40,
        #      ignoring low conviction. conviction=0.30 with
        #      confidence=70 gave WEAK instead of NO_VERDICT.
        #
        # Canonical rule (matches pipeline.py::run):
        #   FULL         if conviction >= gate_thresholds["FULL"]
        #   CONDITIONAL  elif conviction >= gate_thresholds["CONDITIONAL"]
        #   WEAK         elif conviction >= gate_thresholds["WEAK"]
        #   NO_VERDICT   else
        #
        # `confidence` argument is retained for API compatibility but
        # is NOT used (pipeline does not gate on confidence).
        #
        # Reference: AUDIT_REPORT.md #TEST-002-finding-A
        full_t = self.gate_thresholds.get("FULL", 0.65)
        cond_t = self.gate_thresholds.get("CONDITIONAL", 0.50)
        weak_t = self.gate_thresholds.get("WEAK", 0.40)

        if conviction >= full_t:
            return "FULL"
        elif conviction >= cond_t:
            return "CONDITIONAL"
        elif conviction >= weak_t:
            return "WEAK"
        else:
            return "NO_VERDICT"

    def is_decision_usable(self, gate: str, confidence: float, conviction: float,
                           data_risk_level: Optional[str] = None,
                           constraints: Optional[List[str]] = None) -> bool:
        """بررسی قابلیت استفاده از تصمیم بر اساس blocking_gates."""
        blocking_gates = []

        if gate == "NO_VERDICT":
            blocking_gates.append("no_verdict_gate")

        if data_risk_level == "critical":
            blocking_gates.append("data_risk_critical")

        if constraints:
            blocking_gates.extend(constraints)

        self._last_trace['blocking_gates'] = blocking_gates
        return len(blocking_gates) == 0

    def get_gate_rule(self, confidence: float, conviction: float,
                      data_risk_level: Optional[str] = None,
                      constraints: Optional[List[str]] = None) -> dict:
        """Returns a structured gate rule based on confidence and conviction."""
        gate = self.determine_gate(confidence, conviction)
        threshold = self.gate_thresholds.get(gate, 0.5)
        decision_usable = self.is_decision_usable(gate, confidence, conviction,
                                                  data_risk_level, constraints)
        reason_code = f"{gate.upper()}_GATE_ALLOWED" if decision_usable else f"{gate.upper()}_GATE_BLOCKED"
        return {
            "gate": gate,
            "threshold": threshold,
            "decision_usable": decision_usable,
            "reason_code": reason_code,
            "resolved_from": "config_or_threshold"
        }

    # =====================================================================
    # ✅ F‑19: get_limiting_reasons — گسترش‌یافته
    # =====================================================================
    def get_limiting_reasons(
        self,
        confidence: float,
        conviction: float,
        data_trust: float,
        stability: float,
        missing_fields_count: int = 0,
        # ✅ F‑19: پارامترهای اختیاری جدید
        data_risk_level: Optional[str] = None,
        consistency_warnings_count: int = 0,
        gate: Optional[str] = None,
        fallback_penalty: float = 0.0,
        risk_level: Optional[str] = None,
        binding_constraints: Optional[List[str]] = None,
        threshold_flags: Optional[List[str]] = None,
    ) -> List[str]:
        """
        ✅ F‑19: جمع‌آوری جامع دلایل محدودیت تصمیم بر اساس عوامل مختلف.

        پارامترهای پایه (backward compatible):
            confidence (0-100), conviction (0-1), data_trust (0-100), stability (0-100),
            missing_fields_count (int)

        پارامترهای جدید (F‑19):
            data_risk_level: 'low'/'moderate'/'high'/'critical'
            consistency_warnings_count: تعداد warnings ناسازگاری داده
            gate: 'FULL'/'CONDITIONAL'/'WEAK'/'NO_VERDICT'
            fallback_penalty: مجموع جریمه fallback (0-1)
            risk_level: سطح ریسک نهایی ('low'/'medium'/'high'/'critical')
            binding_constraints: لیست constraints فعال (مثلاً star_cap)
            threshold_flags: لیست flags فعال از thresholdها

        Returns:
            لیست دلایل با ساختار یکنواخت (lowercase snake_case).
        """
        reasons: List[str] = []

        # --- Conviction ---
        if conviction is not None:
            if conviction < 0.4:
                reasons.append("very_low_conviction")
            elif conviction < 0.5:
                reasons.append("low_conviction")
            elif conviction < 0.6:
                reasons.append("moderate_conviction")

        # --- Confidence ---
        if confidence is not None:
            if confidence < 30:
                reasons.append("very_low_confidence")
            elif confidence < 50:
                reasons.append("low_confidence")
            elif confidence < 65:
                reasons.append("moderate_confidence")

        # --- Data Trust ---
        if data_trust is not None:
            if data_trust < 50:
                reasons.append("very_low_data_trust")
            elif data_trust < 70:
                reasons.append("low_data_trust")
            elif data_trust < 80:
                reasons.append("moderate_data_trust")

        # --- Stability ---
        if stability is not None:
            if stability < 40:
                reasons.append("very_low_stability")
            elif stability < 60:
                reasons.append("low_stability")
            elif stability < 75:
                reasons.append("moderate_stability")

        # --- Missing fields ---
        if missing_fields_count and missing_fields_count > 0:
            if missing_fields_count >= 5:
                reasons.append(f"many_missing_fields ({missing_fields_count})")
            else:
                reasons.append(f"missing_data ({missing_fields_count})")

        # --- ✅ F‑19: Data risk level ---
        if data_risk_level:
            lvl = str(data_risk_level).lower()
            if lvl == 'critical':
                reasons.append("data_risk_critical")
            elif lvl == 'high':
                reasons.append("data_risk_high")
            elif lvl == 'moderate':
                reasons.append("data_risk_moderate")

        # --- ✅ F‑19: Consistency warnings ---
        if consistency_warnings_count and consistency_warnings_count > 0:
            reasons.append(f"consistency_warnings ({consistency_warnings_count})")

        # --- ✅ F‑19: Gate ---
        if gate:
            g = str(gate).upper()
            if g == "NO_VERDICT":
                reasons.append("no_verdict_gate")
            elif g == "WEAK":
                reasons.append("weak_gate")
            elif g == "CONDITIONAL":
                reasons.append("conditional_gate")

        # --- ✅ F‑19: Fallback penalty ---
        if fallback_penalty and fallback_penalty > 0:
            if fallback_penalty >= 0.3:
                reasons.append(f"significant_fallback_penalty ({fallback_penalty:.2f})")
            elif fallback_penalty >= 0.1:
                reasons.append(f"moderate_fallback_penalty ({fallback_penalty:.2f})")

        # --- ✅ F‑19: Risk level ---
        if risk_level:
            rl = str(risk_level).lower()
            if rl == 'critical':
                reasons.append("critical_risk_level")
            elif rl == 'high':
                reasons.append("high_risk_level")
            elif rl == 'medium':
                reasons.append("medium_risk_level")

        # --- ✅ F‑19: Binding constraints ---
        if binding_constraints:
            for c in binding_constraints:
                reasons.append(f"binding_constraint: {c}")

        # --- ✅ F‑19: Threshold flags ---
        if threshold_flags:
            for f in threshold_flags:
                reasons.append(f"threshold_flag: {f}")

        # ثبت در trace
        self._last_trace['limiting_reasons'] = {
            'reasons': reasons,
            'inputs': {
                'confidence': confidence,
                'conviction': conviction,
                'data_trust': data_trust,
                'stability': stability,
                'missing_fields_count': missing_fields_count,
                'data_risk_level': data_risk_level,
                'consistency_warnings_count': consistency_warnings_count,
                'gate': gate,
                'fallback_penalty': fallback_penalty,
                'risk_level': risk_level,
                'binding_constraints_count': len(binding_constraints) if binding_constraints else 0,
                'threshold_flags_count': len(threshold_flags) if threshold_flags else 0,
            },
            'count': len(reasons),
        }

        return reasons

    def get_last_trace(self) -> Dict[str, Any]:
        return self._last_trace

    def _sigmoid(self, x: float) -> float:
        try:
            return 1.0 / (1.0 + math.exp(-x))
        except OverflowError:
            return 0.0 if x < 0 else 1.0


# =============================================================================
# Self-Test (اختیاری)
# =============================================================================
if __name__ == "__main__":
    print(f"ConfidenceManager v{MODULE_VERSION}")
    cm = ConfidenceManager()
    print(f"✅ gate_thresholds: {cm.gate_thresholds}")
    print(f"✅ star_thresholds: {cm.star_thresholds}")

    # Test F-19 new signature
    reasons = cm.get_limiting_reasons(
        confidence=45.0,
        conviction=0.42,
        data_trust=68.0,
        stability=58.0,
        missing_fields_count=2,
        data_risk_level="high",
        consistency_warnings_count=1,
        gate="WEAK",
        fallback_penalty=0.15,
        risk_level="medium",
        binding_constraints=["star_cap:3"],
    )
    print(f"\n✅ F-19 limiting_reasons ({len(reasons)}):")
    for r in reasons:
        print(f"   - {r}")