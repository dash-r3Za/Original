# engines_part2.py (v52.61-R12.17.0 – PATCH-06: Data Risk Consistency Fix (BUG-005) + Version Alignment)
"""
موتورهای تصمیم‌گیری FIS – نسخه ۵۲.۵۳-R12.9.0

اصلاحات این نسخه (R12.9.0):
- F‑43: حذف 'role' از metadata در fallback path _register_factor_event
  تا هشدار auto-migrated از بین برود.
- F‑05: overall_decision_risk_level حالا data_risk را هم لحاظ می‌کند
  (اگر data_risk=critical → combined حداقل Medium).
- F‑44: Structural Gate گسترش یافت — ROE واقعی ضعیف (< 0.05) و
  cash quality پایین (< 0.40) حداقل Medium می‌گیرند.
- F‑45 (پیشگیری): کف penalty برای medium/high/critical در risk engine
  تا modifier هرگز 1.0 نشود وقتی risk_level >= Medium.

اصلاحات نسخه ۵۲.۵۲-R12.6.0 (حفظ‌شده):
- F‑44 (کالیبراسیون): Structural Gate برای leverage/ICR
- F‑43 (Schema): FactorEvent با فیلدهای رسمی در primary path
- F‑08: Flag-driven star caps در RecommendationEngine
- F‑05: combined از overall_decision_risk گرفته می‌شد (بازنگری‌شده در R12.9.0)
- F‑01: risk_components با RiskComponentRecord کامل
- F‑13/F‑14: تمام اعداد round2 و native
"""

import logging
from typing import Optional, Dict, Any, Tuple, List
from dataclasses import dataclass, field

from core_base import (
    ConfigManager,
    WarningType,
    NormalizedStockData,
    get_roe_nominal_safe,
    is_field_eligible,
    get_eligible_value,
)
from engines_part1 import _cfg, _compute_divergence
from deduplication_engine import DeduplicationEngine
from factor_registry import FactorRegistry
try:
    from factor_registry import FactorEvent  # type: ignore
except Exception:  # pragma: no cover
    FactorEvent = None  # type: ignore

from threshold_manager import ThresholdManager
from runtime_evidence_collector import get_runtime_collector

logger = logging.getLogger(__name__)

from core_base import _safe_value as core_safe_value

# ✅ F‑40: نسخه خود این فایل
MODULE_VERSION = "v52.62-R12.19-B2.10-NOMINAL-STABILITY-RISK"  # app51 (F-185): diagnostic flag whitelist for cap

def round2(value: Optional[float]) -> Optional[float]:
    """گرد کردن اعداد به دو رقم اعشار و تبدیل به float"""
    if value is None:
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None

# رتبه‌بندی سطوح ریسک برای gate ساختاری (F-44)
_RISK_LEVEL_RANK = {'low': 0, 'medium': 1, 'high': 2, 'critical': 3}
_RANK_TO_LEVEL = {0: 'low', 1: 'medium', 2: 'high', 3: 'critical'}

def _max_risk_level(a: str, b: str) -> str:
    """بازگرداندن شدیدترین سطح ریسک بین دو سطح (lowercase)"""
    ra = _RISK_LEVEL_RANK.get(str(a).lower(), 0)
    rb = _RISK_LEVEL_RANK.get(str(b).lower(), 0)
    return _RANK_TO_LEVEL[max(ra, rb)]

@dataclass
class RiskComponentRecord:
    """رکورد اطلاعات کامل یک مؤلفه ریسک برای ممیزی"""
    component_name: str
    raw_value: Any
    component_score: float
    dedup_status: str
    owner: str
    effective_modifier: float
    final_effect: float
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "component_name": self.component_name,
            "raw_value": self.raw_value,
            "component_score": round2(self.component_score),
            "dedup_status": self.dedup_status,
            "owner": self.owner,
            "effective_modifier": round2(self.effective_modifier),
            "final_effect": round2(self.final_effect),
            "metadata": self.metadata,
        }

class StarCapViolation(Exception):
    """خطای نقض سقف ستاره"""
    pass

class RiskEngine:
    """موتور محاسبه ریسک – نسخه ۵۲.۵۳-R12.9.0"""

    def __init__(self, threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None, dedup_engine: Optional[DeduplicationEngine] = None,
                 factor_registry: Optional[FactorRegistry] = None, **kwargs):
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()

        self.dedup_engine = dedup_engine if dedup_engine is not None else DeduplicationEngine()
        self.factor_registry = factor_registry if factor_registry is not None else FactorRegistry()

        # --- بارگذاری آستانه‌ها از ThresholdManager ---
        self.debt_high = self.tm.get_value("THR_DEBT_ASSET_RISK_HIGH", default=0.60)
        self.debt_critical = self.tm.get_value("THR_DEBT_ASSET_RISK_CRITICAL", default=1.00)
        self.debt_moderate = self.tm.get_value("THR_DEBT_ASSET_FLAG_HIGH", default=0.55)
        self.roe_nom_critical = self.tm.get_value("THR_RISK_ROE_NOMINAL_CRITICAL", default=0.0)
        self.roe_nom_high = self.tm.get_value("THR_RISK_ROE_NOMINAL_HIGH", default=0.05)
        self.roe_nom_moderate = self.tm.get_value("THR_RISK_ROE_NOMINAL_MODERATE", default=0.10)
        # PHASE 1-A: real ROE thresholds for calibrated risk scoring
        self.roe_real_good = self.tm.get_value("THR_RISK_ROE_REAL_GOOD", default=0.05)
        self.roe_real_bad  = self.tm.get_value("THR_RISK_ROE_REAL_BAD",  default=-0.20)
        self.cfo_severe_neg = self.tm.get_value("THR_RISK_CFO_SEVERE_NEG", default=-0.10)
        self.cfo_neg = self.tm.get_value("THR_RISK_CFO_NEG", default=0.0)
        self.cfo_weak = self.tm.get_value("THR_RISK_CFO_WEAK", default=0.05)
        self.payout_critical = self.tm.get_value("THR_PAYOUT_RISK_CRITICAL", default=1.00)
        self.dps_eps_critical = self.tm.get_value("THR_RISK_DPS_EPS_CRITICAL", default=1.5)
        self.payout_high = self.tm.get_value("THR_PAYOUT_RISK_HIGH", default=0.90)
        self.dps_eps_high = self.tm.get_value("THR_RISK_DPS_EPS_HIGH", default=1.20)
        self.volume_reliance_low = self.tm.get_value("THR_RISK_VOLUME_RELIANCE_LOW", default=0.10)
        self.ev_ebit_high = self.tm.get_value("THR_RISK_EV_EBIT_HIGH", default=15.0)

        self.cash_quality_critical = self.tm.get_value("THR_CASH_QUALITY_CRITICAL", default=0.2)
        self.cash_quality_high = self.tm.get_value("THR_CASH_QUALITY_HIGH_RISK", default=0.4)
        self.cash_quality_weak = self.tm.get_value("THR_CASH_QUALITY_WEAK", default=0.6)

        # app65: cashflow dual-path observability (per-run trace)
        self._cashflow_trace: List[Dict[str, Any]] = []
        self._max_cashflow_trace = 50

        self.growth_stability_good = self.tm.get_value("THR_RISK_GROWTH_STABILITY_GOOD", default=40.0)
        self.growth_stability_bad = self.tm.get_value("THR_RISK_GROWTH_STABILITY_BAD", default=20.0)
        self.roe_nominal_bad = self.tm.get_value("THR_RISK_ROE_NOMINAL_CRITICAL", default=-0.10)

        dr = _cfg(self.config, 'risk_engine', 'data_risk_levels', default={
            'critical': 30, 'high': 20, 'moderate': 10
        })
        self.data_risk_critical = dr.get('critical', 30)
        self.data_risk_high = dr.get('high', 20)
        self.data_risk_moderate = dr.get('moderate', 10)

        self.data_risk_penalty_per_warning = _cfg(
            self.config, 'risk_engine', 'data_risk_penalty_per_warning', default=10.0
        )

        vcfg = _cfg(self.config, 'risk_engine', 'valuation_risk', default={})
        self.val_score_very_low = vcfg.get('score_very_low', 20)
        self.val_score_low = vcfg.get('score_low', 35)
        self.val_risk_high_threshold = vcfg.get('high_threshold', 15)

        self.risk_score_mapping = _cfg(self.config, 'risk_engine', 'risk_score_mapping', default={
            "method": "linear",
            "max_adjustment": 0.20,
            "min_modifier": 0.80
        })

        # وزن‌ها
        risk_weights = _cfg(self.config, 'risk_engine', 'weights', default={})
        self.w_business = risk_weights.get('business', 0.80)
        self.w_valuation = risk_weights.get('valuation', 0.20)
        total_macro = self.w_business + self.w_valuation
        if total_macro <= 0:
            self.w_business, self.w_valuation = 0.8, 0.2
            total_macro = 1.0
        self.w_business = self.w_business / total_macro
        self.w_valuation = self.w_valuation / total_macro

        business_component_weights = risk_weights.get('business_components', {
            'leverage': 0.30,
            'profitability': 0.20,
            'cashflow': 0.20,
            'growth_stability': 0.20,
            'dividend': 0.10
        })
        total_comp = sum(business_component_weights.values())
        if total_comp <= 0:
            business_component_weights = {k: 1.0 / len(business_component_weights) for k in business_component_weights}
            total_comp = 1.0
        self.component_weights = {k: v / total_comp for k, v in business_component_weights.items()}

        self.enable_leverage_in_risk = _cfg(
            self.config, 'risk_engine', 'enable_leverage_in_risk', default=True
        )
        self.enable_growth_stability_in_risk = _cfg(
            self.config, 'risk_engine', 'enable_growth_stability_in_risk', default=True
        )

        # --- F-44 Structural gate thresholds ---
        self.structural_leverage_high = _cfg(
            self.config, 'risk_engine', 'structural_gate', 'leverage_high', default=0.65
        )
        self.structural_leverage_moderate = _cfg(
            self.config, 'risk_engine', 'structural_gate', 'leverage_moderate', default=0.60
        )
        self.structural_leverage_floor = _cfg(
            self.config, 'risk_engine', 'structural_gate', 'leverage_floor', default=0.55
        )
        self.structural_icr_tight = _cfg(
            self.config, 'risk_engine', 'structural_gate', 'icr_tight', default=8.0
        )
        self.structural_icr_loose = _cfg(
            self.config, 'risk_engine', 'structural_gate', 'icr_loose', default=10.0
        )
        # F-44 جدید: thresholds برای ROE و cash quality (محافظه‌کارانه)
        self.structural_roe_weak = _cfg(
            self.config, 'risk_engine', 'structural_gate', 'roe_weak', default=0.05
        )
        self.structural_cash_quality_weak = _cfg(
            self.config, 'risk_engine', 'structural_gate', 'cash_quality_weak', default=0.40
        )

        # F-45 پیشگیری: کف penalty برای هر سطح ریسک
        self.min_penalty_by_level = _cfg(
            self.config, 'risk_engine', 'min_penalty_by_level',
            default={'medium': 0.005, 'high': 0.010, 'critical': 0.020}
        )

        self.w_data = 0.0
        self.data_risk_enabled = False

        # ✅ C-3: canonical risk transfer contract —
        #   decision_risk = max(fundamental, decision_risk_data_weight * data)
        # 0.5 means data risk must be >2× fundamental to dominate.
        self.decision_risk_data_weight = _cfg(
            self.config, 'risk_engine', 'decision_risk_data_weight', default=0.5
        )

        self.risk_level_thresholds = {
            "Critical": self.tm.get_value("THR_RISK_LEVEL_CRITICAL", default=30.0),
            "High": self.tm.get_value("THR_RISK_LEVEL_HIGH", default=20.0),
            "Medium": self.tm.get_value("THR_RISK_LEVEL_MEDIUM", default=10.0),
        }
        logger.info(f"Risk level thresholds loaded from TM: {self.risk_level_thresholds}")
        logger.info(f"Cash quality thresholds: critical={self.cash_quality_critical}, high={self.cash_quality_high}, weak={self.cash_quality_weak}")
        logger.info("R12.9.0: F‑43 metadata fix + F‑05 combined level + F‑44 ROE/Cash gates + F‑45 min penalty active.")

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------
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

    def _to_native(self, value):
        """تبدیل numpy به native برای JSON"""
        if value is None:
            return None
        if hasattr(value, 'item'):
            try:
                return value.item()
            except Exception:
                return value
        return value

    # -------------------------------------------------------------------------
    # توابع پیوسته برای هر مؤلفه (بازگشت امتیاز 0-100)
    # -------------------------------------------------------------------------
    def _leverage_risk_score(self, debt_to_asset: Optional[float]) -> float:
        if debt_to_asset is None:
            return 0.0
        start = self.debt_high
        end = self.debt_critical
        if debt_to_asset <= start:
            return 0.0
        if debt_to_asset >= end:
            return 100.0
        return ((debt_to_asset - start) / (end - start)) * 100.0

    def _profitability_risk_score(self, roe_for_scoring: Optional[float]) -> float:
        # F-152 (app13): parameter renamed from roe_nom for accuracy.
        # The passed value is the ROE used for scoring (real or nominal),
        # not necessarily nominal. Thresholds are calibrated for real ROE.
        if roe_for_scoring is None:
            return 0.0
        good = self.roe_real_good
        bad = self.roe_real_bad
        if roe_for_scoring >= good:
            return 0.0
        if roe_for_scoring <= bad:
            return 100.0
        return ((good - roe_for_scoring) / (good - bad)) * 100.0

    @staticmethod
    def _classify_cfo_severity(
        cfo_rev_raw: Optional[float],
        severe_neg: float = -0.10,
        neg: float = 0.0,
        weak: float = 0.05,
    ) -> Dict[str, Any]:
        """PATCH-CFO-03: Unified CFO severity classification.

        Single source of truth for interpreting raw CFO/Revenue.
        RiskEngine and (future) ConstraintEngine should read from this
        classification to avoid semantic divergence.

        Returns a dict with keys:
            level      : 'healthy' | 'weak' | 'negative'
                         | 'severe_negative' | 'missing'
            score      : float 0-100 (risk-score equivalent)
            raw_value  : input echoed back
            thresholds : dict of the 3 boundaries used
        """
        thresholds = {'severe_neg': severe_neg, 'neg': neg, 'weak': weak}
        if cfo_rev_raw is None:
            return {
                'level': 'missing',
                'score': 0.0,
                'raw_value': None,
                'thresholds': thresholds,
            }
        if cfo_rev_raw < severe_neg:
            level, score = 'severe_negative', 100.0
        elif cfo_rev_raw < neg:
            level, score = 'negative', 65.0
        elif cfo_rev_raw < weak:
            level, score = 'weak', 30.0
        else:
            level, score = 'healthy', 0.0
        return {
            'level': level,
            'score': score,
            'raw_value': cfo_rev_raw,
            'thresholds': thresholds,
        }

    def _cashflow_risk_score(self, cash_quality: Optional[float],
                             cfo_rev_raw: Optional[float] = None) -> float:
        """PATCH-CFO-02: uses both cash_quality and raw CFO.

        Returns max(quality_path, raw_path). Preserves existing
        behavior when quality dominates, but catches negative raw CFO
        that quality may mask (e.g. strong margins inflating cash_quality).

        app65: appends a trace record (observability only) and posts
        it to the runtime collector when available. The returned score
        is UNCHANGED (still max(score_quality, score_raw)).
        """
        # --- Path A: quality-based (existing behavior) ---
        score_quality = 0.0
        if cash_quality is not None:
            good = self.cash_quality_weak
            bad = self.cash_quality_critical
            if cash_quality >= good:
                score_quality = 0.0
            elif cash_quality <= bad:
                score_quality = 100.0
            else:
                score_quality = ((good - cash_quality) / (good - bad)) * 100.0

        # --- Path B: raw CFO severity (PATCH-CFO-02) ---
        score_raw = 0.0
        if cfo_rev_raw is not None:
            if cfo_rev_raw < self.cfo_severe_neg:
                score_raw = 100.0
            elif cfo_rev_raw < self.cfo_neg:
                score_raw = 65.0
            elif cfo_rev_raw < self.cfo_weak:
                score_raw = 30.0

        # app65: observability-only trace. Return value below is
        # identical to pre-patch behavior. Wrapped in try/except so
        # a trace failure can never break risk computation.
        _final = max(score_quality, score_raw)
        _raw_max = _final  # app63: preserve un-blended value for trace

        # app63: optional cashflow blend (disabled by default via config).
        # Default (enabled=False or config missing) yields _final == _raw_max,
        # exactly matching pre-patch behavior. Blend only activates when
        # both enabled=True and gap >= gap_threshold.
        _blend_meta = {"applied": False, "enabled": False}
        try:
            _cfg_blend = self.config.get(
                "risk_engine", "cashflow_blend", default={}
            )
            if isinstance(_cfg_blend, dict) and _cfg_blend.get("enabled", False):
                _blend_meta["enabled"] = True
                _gap_blend = abs(score_quality - score_raw)
                _gap_thr = float(_cfg_blend.get("gap_threshold", 60.0))
                if _gap_blend >= _gap_thr:
                    _w_hi = float(_cfg_blend.get("high_weight", 0.6))
                    _w_lo = float(_cfg_blend.get("low_weight", 0.4))
                    _tw = _w_hi + _w_lo
                    if _tw > 0:
                        _w_hi /= _tw
                        _w_lo /= _tw
                        _hi = max(score_quality, score_raw)
                        _lo = min(score_quality, score_raw)
                        _blended = _w_hi * _hi + _w_lo * _lo
                        _blend_meta.update({
                            "applied": True,
                            "gap": round(_gap_blend, 4),
                            "gap_threshold": _gap_thr,
                            "w_high": round(_w_hi, 4),
                            "w_low": round(_w_lo, 4),
                            "raw_max": round(_raw_max, 4),
                            "blended": round(_blended, 4),
                        })
                        _final = _blended
        except Exception as _e_blend:
            _blend_meta["applied"] = False
            _blend_meta["error"] = type(_e_blend).__name__

        _trace = None
        try:
            _cfo_sev = self._classify_cfo_severity(
                cfo_rev_raw,
                severe_neg=self.cfo_severe_neg,
                neg=self.cfo_neg,
                weak=self.cfo_weak,
            )
            _trace = {
                "score_quality": round(score_quality, 4),
                "score_raw": round(score_raw, 4),
                "final_score": round(_final, 4),
                "raw_max_score": round(_raw_max, 4),  # app63
                "blend": dict(_blend_meta),           # app63
                "gap": round(abs(score_quality - score_raw), 4),
                "cash_quality_input": cash_quality,
                "cfo_rev_raw_input": cfo_rev_raw,
                "dominant_path": (
                    "quality" if score_quality >= score_raw else "raw"
                ),
                "branch_used": (
                    "both"
                    if score_quality == score_raw
                    else "max"
                ),
                "cfo_severity": (
                    _cfo_sev.get("level")
                    if isinstance(_cfo_sev, dict) else None
                ),
            }
            self._cashflow_trace.append(_trace)
            _cap = getattr(self, "_max_cashflow_trace", 50)
            if len(self._cashflow_trace) > _cap:
                self._cashflow_trace = self._cashflow_trace[-_cap:]
        except Exception:
            pass

        _collector = getattr(self, "runtime_collector", None)
        if _collector is not None and _trace is not None:
            try:
                _collector.add_observation(
                    category="risk_cashflow",
                    event="dual_path_trace",
                    details=_trace,
                    source_location=(
                        "engines_part2.py::RiskEngine._cashflow_risk_score"
                    ),
                )
            except Exception:
                pass

        return _final

    def _growth_stability_risk_score(self, growth_stability: Optional[float]) -> float:
        if growth_stability is None:
            return 0.0
        good = self.growth_stability_good
        bad = self.growth_stability_bad
        if growth_stability >= good:
            return 0.0
        if growth_stability <= bad:
            return 100.0
        return ((good - growth_stability) / (good - bad)) * 100.0

    def _dividend_risk_score(self, dps_eps_ratio: Optional[float]) -> float:
        if dps_eps_ratio is None:
            return 0.0
        start = self.dps_eps_high
        end = self.dps_eps_critical
        if dps_eps_ratio <= start:
            return 0.0
        if dps_eps_ratio >= end:
            return 100.0
        return ((dps_eps_ratio - start) / (end - start)) * 100.0

    def _valuation_risk_score(self, val_score: Optional[float]) -> float:
        if val_score is None:
            return 0.0
        very_low = self.val_score_very_low
        low = self.val_score_low
        if val_score >= low:
            return 0.0
        if val_score <= very_low:
            return 100.0
        return ((low - val_score) / (low - very_low)) * 100.0

    # -------------------------------------------------------------------------
    # نگاشت risk_score به modifier
    # -------------------------------------------------------------------------
    def _risk_score_to_modifier(self, risk_score: float) -> float:
        method = self.risk_score_mapping.get("method", "linear")
        min_modifier = self.risk_score_mapping.get("min_modifier", 0.80)
        max_adjustment = self.risk_score_mapping.get("max_adjustment", 0.20)
        risk_score = max(0.0, min(100.0, risk_score))
        if method == "linear":
            modifier = 1.0 - (risk_score / 100.0) * max_adjustment
        elif method == "sigmoid":
            import numpy as np
            x = (risk_score - 50.0) / 15.0
            sigmoid = 1.0 / (1.0 + np.exp(-x))
            modifier = 1.0 - sigmoid * max_adjustment
        else:
            modifier = 1.0 - (risk_score / 100.0) * max_adjustment
        return max(min_modifier, modifier)

    # -------------------------------------------------------------------------
    # ✅ C-3: canonical decision risk transfer
    # -------------------------------------------------------------------------
    def _build_decision_risk(
        self,
        fundamental_score: Optional[float],
        data_risk_score: Optional[float],
    ) -> float:
        """C-3: compute decision-grade risk from fundamental and data components.

        Contract:
            decision_risk = max(fundamental, weight * data_risk)

        Semantics:
            • fundamental_score: business/economic risk (0-100)
            • data_risk_score: diagnostic data-quality risk (0-100)
            • weight: default 0.5 — data risk must be >2× fundamental
              to dominate the decision. This preserves the "data risk is
              diagnostic" principle from F-05 while still allowing data
              quality to escalate decision risk when extreme.

        Returns:
            float in [0, 100]. Never None.
        """
        f = 0.0 if fundamental_score is None else float(fundamental_score)
        d = 0.0 if data_risk_score is None else float(data_risk_score)
        weighted_data = self.decision_risk_data_weight * d
        return max(f, weighted_data)

    # -------------------------------------------------------------------------
    # سطح ریسک از امتیاز + Structural Gate (F-44)
    # -------------------------------------------------------------------------
    def _get_risk_level(self, risk_score: float,
                        leverage: Optional[float] = None,
                        icr: Optional[float] = None,
                        roe: Optional[float] = None,
                        cash_quality: Optional[float] = None,
                        trace_out: Optional[Dict[str, Any]] = None) -> str:
        """
        تعیین سطح ریسک با استفاده از score و شرایط ساختاری (F-44).

        Structural gates:
        - leverage >= 0.65 و icr < 8  → حداقل high
        - leverage >= 0.60 و icr < 10 → حداقل medium
        - leverage >= 0.55             → حداقل medium
        - ROE ضعیف (< 0.05)            → حداقل medium  (F-44 جدید، محافظه‌کارانه)
        - cash quality ضعیف (< 0.40)   → حداقل medium  (F-44 جدید، محافظه‌کارانه)
        """
        thresholds = self.risk_level_thresholds
        # PATCH-A5: use lowercase internally for consistent comparison.
        # _max_risk_level() returns lowercase, so canonicalize initial level
        # to the same case to prevent false positives in the
        # "if level != original_level" checks below.
        if risk_score >= thresholds["Critical"]:
            level = 'critical'
        elif risk_score >= thresholds["High"]:
            level = 'high'
        elif risk_score >= thresholds["Medium"]:
            level = 'medium'
        else:
            level = 'low'

        original_level = level  # PATCH-A5: lowercase, matches level's case
        level_source = "score_based"

        # --- Structural gate (F-44) — leverage/ICR ---
        if leverage is not None:
            try:
                lev = float(leverage)
            except (TypeError, ValueError):
                lev = None
            if lev is not None:
                icr_val: Optional[float]
                if icr is None:
                    icr_val = None
                else:
                    try:
                        icr_val = float(icr)
                    except (TypeError, ValueError):
                        icr_val = None

                floor_level = None
                if lev >= self.structural_leverage_high and icr_val is not None and icr_val < self.structural_icr_tight:
                    floor_level = 'high'
                elif lev >= self.structural_leverage_moderate and icr_val is not None and icr_val < self.structural_icr_loose:
                    floor_level = 'medium'
                elif lev >= self.structural_leverage_floor:
                    floor_level = 'medium'

                if floor_level is not None:
                    level = _max_risk_level(level, floor_level)
                    if level != original_level:
                        level_source = "structural_gate_leverage"
                        self._record_effect(
                            effect_id="EFF_STRUCTURAL_GATE_LEVERAGE",
                            observed_magnitude={"leverage": lev, "icr": icr_val, "floor": floor_level},
                            applied=True,
                            numeric_impact=None,
                            source_threshold_id="THR_STRUCTURAL_GATE_LEVERAGE",
                            source_location="engines_part2.py::RiskEngine._get_risk_level"
                        )

        # --- F-44 جدید: Structural gate برای ROE ضعیف ---
        if roe is not None:
            try:
                roe_val = float(roe)
            except (TypeError, ValueError):
                roe_val = None
            if roe_val is not None and roe_val < self.structural_roe_weak:
                before = level
                level = _max_risk_level(level, 'medium')
                if level != before:
                    level_source = "structural_gate_roe"
                    self._record_effect(
                        effect_id="EFF_STRUCTURAL_GATE_ROE",
                        observed_magnitude={"roe": roe_val, "threshold": self.structural_roe_weak},
                        applied=True,
                        numeric_impact=None,
                        source_threshold_id="THR_STRUCTURAL_GATE_ROE",
                        source_location="engines_part2.py::RiskEngine._get_risk_level"
                    )
                    logger.info(
                        "F‑44: ROE weak (%.4f < %.4f) raised risk level from %s to %s",
                        roe_val, self.structural_roe_weak, before, level
                    )

        # --- F-44 جدید: Structural gate برای cash quality ضعیف ---
        if cash_quality is not None:
            try:
                cq_val = float(cash_quality)
            except (TypeError, ValueError):
                cq_val = None
            if cq_val is not None and cq_val < self.structural_cash_quality_weak:
                before = level
                level = _max_risk_level(level, 'medium')
                if level != before:
                    level_source = "structural_gate_cash_quality"
                    self._record_effect(
                        effect_id="EFF_STRUCTURAL_GATE_CASH_QUALITY",
                        observed_magnitude={"cash_quality": cq_val, "threshold": self.structural_cash_quality_weak},
                        applied=True,
                        numeric_impact=None,
                        source_threshold_id="THR_STRUCTURAL_GATE_CASH",
                        source_location="engines_part2.py::RiskEngine._get_risk_level"
                    )
                    logger.info(
                        "F‑44: Cash quality weak (%.4f < %.4f) raised risk level from %s to %s",
                        cq_val, self.structural_cash_quality_weak, before, level
                    )

        # PATCH-07: normalize casing for all paths (score_based + structural_gate)
        # _max_risk_level returns lowercase; base threshold returns Capitalized.
        # Canonical form = Capitalized (matches risk_map keys below).
        canonical_map = {
            'Critical': 'Critical', 'High': 'High', 'Medium': 'Medium', 'Low': 'Low',
            'critical': 'Critical', 'high': 'High', 'medium': 'Medium', 'low': 'Low',
        }
        level = canonical_map.get(level, level)

        risk_map = {
            'Critical': ("THR_RISK_LEVEL_CRITICAL", "EFF_RISK_LEVEL_CRITICAL"),
            'High': ("THR_RISK_LEVEL_HIGH", "EFF_RISK_LEVEL_HIGH"),
            'Medium': ("THR_RISK_LEVEL_MEDIUM", "EFF_RISK_LEVEL_MEDIUM"),
        }
        if level in risk_map:
            threshold_id, effect_id = risk_map[level]
            self._record_threshold(
                threshold_id=threshold_id,
                observed_value=risk_score,
                evaluated=True,
                triggered=True,
                effect_executed=True,
                effect_value=level,
                effect_id=effect_id,
                source_location="engines_part2.py::RiskEngine._get_risk_level"
            )
            # P0-2: emit paired effect observation
            self._record_effect(
                effect_id=effect_id,
                observed_magnitude=level,
                applied=True,
                numeric_impact=None,
                source_threshold_id=threshold_id,
                source_location="engines_part2.py::RiskEngine._get_risk_level",
            )

        # PATCH-06: expose source of level determination
        # PATCH-A5: canonicalize original_level for trace_out (was lowercase after fix).
        if trace_out is not None:
            trace_out['risk_level_source'] = level_source
            trace_out['risk_level_original'] = canonical_map.get(original_level, original_level)
            trace_out['risk_level_final'] = level
            # S-4 FIX: explicit promotion_history chain.
            _orig_canonical = canonical_map.get(original_level, original_level)
            if _orig_canonical != level:
                trace_out.setdefault('promotion_history', []).append({
                    'layer': level_source,
                    'before': _orig_canonical,
                    'after': level,
                    'source': 'engines_part2.py::RiskEngine._get_risk_level',
                })

        return level

    def _get_component_level_from_score(self, score: float) -> str:
        if score >= 70:
            return 'critical'
        elif score >= 50:
            return 'high'
        elif score >= 30:
            return 'moderate'
        else:
            return 'low'

    def _risk_level_to_severity(self, level: str) -> str:
        mapping = {
            "low": "info",
            "moderate": "moderate",
            "high": "high",
            "critical": "critical",
            "unknown": "info",
        }
        return mapping.get(level, "info")

    # -------------------------------------------------------------------------
    # F‑43 FIX: ثبت FactorEvent با Schema رسمی — بدون 'role' در metadata
    # -------------------------------------------------------------------------
    def _register_factor_event(self, factor_id: str, channel: str, effect: float,
                               role: str, dedup_group_id: Optional[str],
                               source_fields: Optional[List[str]],
                               allowed: bool) -> None:
        """
        ثبت FactorEvent با Schema رسمی (F-43).

        ⚠️ F‑43 FIX: در هیچ‌کدام از مسیرها (primary یا fallback)، 'role' نباید
        داخل metadata قرار بگیرد — همیشه به‌عنوان فیلد رسمی جداگانه پاس می‌شود.
        """
        if self.factor_registry is None:
            return

        severity = "major" if abs(effect) > 15 else ("minor" if abs(effect) > 5 else "info")
        direction = "negative" if effect > 0 else "neutral"
        source_fields = source_fields or []

        # --- Primary path: Schema رسمی FactorEvent ---
        if FactorEvent is not None:
            try:
                factor_event = FactorEvent(
                    factor_name=factor_id,
                    channel=channel,
                    owner="RiskEngine",
                    effect=float(effect),
                    dedup_group=dedup_group_id,
                    role=role,
                    source="module",
                    source_field=source_fields[0] if source_fields else None,
                    source_type="input",
                    direction=direction,
                    severity=severity,
                    raw_impact=float(effect),
                    applied_impact=float(effect) if allowed else 0.0,
                    effect_unit="risk_points",
                    metadata={"source_fields": source_fields},
                )

                if hasattr(self.factor_registry, "register_pending") and \
                   hasattr(self.factor_registry, "mark_applied") and \
                   hasattr(self.factor_registry, "mark_rejected"):
                    trace_id = self.factor_registry.register_pending(factor_event)
                    # APP55 FIX: if register_pending already rejected the event
                    # (dedup or already_pending), do NOT call mark_applied/mark_rejected.
                    # The event is already in _rejected_factors; calling them would
                    # raise ValueError, which is caught by the outer except and
                    # triggers a spurious fallback to legacy API (auto-migration warning).
                    if factor_event.status == "rejected":
                        return
                    if allowed:
                        self.factor_registry.mark_applied(trace_id)
                    else:
                        self.factor_registry.mark_rejected(trace_id, reason="duplicate")
                    return
            except Exception as exc:
                logger.warning(
                    "FactorEvent new schema failed for %s (%s); falling back to legacy API.",
                    factor_id, exc
                )

        # --- Fallback: API قدیمی — ⚠️ F‑43: role داخل metadata نمی‌رود ---
        try:
            # F‑43: metadata فقط شامل فیلدهای آزاد، نه role
            fallback_metadata = {
                'channel': channel,
                'source_fields': source_fields,
                'severity': severity,
                'direction': direction,
                'raw_impact': float(effect),
                'applied_impact': float(effect) if allowed else 0.0,
                'effect_unit': 'risk_points',
                # ⚠️ 'role' عمداً حذف شده است تا auto-migration warning ندهد
            }

            if allowed:
                # تلاش برای پاس دادن role به‌عنوان kwarg جداگانه اگر API پشتیبانی کند
                try:
                    self.factor_registry.register_factor_event(
                        factor_id=factor_id,
                        dedup_group_id=dedup_group_id,
                        allowed=True,
                        effect=float(effect),
                        role=role,
                        metadata=fallback_metadata,
                    )
                except TypeError:
                    # API قدیمی‌تر که role را نمی‌پذیرد — بدون role
                    self.factor_registry.register_factor_event(
                        factor_id=factor_id,
                        dedup_group_id=dedup_group_id,
                        allowed=True,
                        effect=float(effect),
                        metadata=fallback_metadata,
                    )
            else:
                try:
                    self.factor_registry.register_pending(
                        factor_id=factor_id,
                        dedup_group_id=dedup_group_id,
                        status='rejected',
                        role=role,
                        metadata=fallback_metadata,
                    )
                except TypeError:
                    self.factor_registry.register_pending(
                        factor_id=factor_id,
                        dedup_group_id=dedup_group_id,
                        status='rejected',
                        metadata=fallback_metadata,
                    )
        except Exception as exc:
            logger.warning("Legacy factor_registry call also failed for %s: %s", factor_id, exc)

    # -------------------------------------------------------------------------
    # افزودن factor exposure و ثبت در FactorRegistry
    # -------------------------------------------------------------------------
    def _add_factor_exposure(self, factor_exposures, factor_id, channel, effect,
                             role='decision_grade', dedup_group_id=None,
                             source_fields=None, diagnostic_only=False):
        if diagnostic_only:
            return

        allowed = self.dedup_engine.is_allowed_by_ids(factor_id, dedup_group_id)
        dedup_status = 'applied' if allowed else 'rejected'

        source_fields = source_fields or []

        factor_exposures.append({
            'factor_id': factor_id,
            'channel': channel,
            'effect': round2(effect),
            'effect_unit': 'risk_points',
            'role': role,
            'dedup_group_id': dedup_group_id,
            'dedup_status': dedup_status,
            'source_fields': source_fields,
        })

        self._register_factor_event(
            factor_id=factor_id,
            channel=channel,
            effect=float(effect),
            role=role,
            dedup_group_id=dedup_group_id,
            source_fields=source_fields,
            allowed=allowed,
        )
        return dedup_status

    # -------------------------------------------------------------------------
    # محاسبه ریسک اصلی
    # -------------------------------------------------------------------------
    def compute_absolute_risk(self, data: NormalizedStockData, mod_scores,
                              derived=None, interaction_severity: str = 'low') -> Dict[str, Any]:
        # app65: reset per-run trace so each symbol starts clean
        self._cashflow_trace = []

        risk_components_dict = {}
        factor_exposures = []

        # --- استخراج مقادیر خام ---
        da = get_eligible_value(data, 'debt_to_asset')
        roe_nom = get_roe_nominal_safe(data) if is_field_eligible(data, 'roe') else None
        cash_quality = derived.canonical_cash_quality if derived is not None else None
        # PATCH-CFO-02: extract raw CFO for severity-based risk assessment
        cfo_rev_raw = get_eligible_value(data, 'operating_cash_to_revenue')
        # app76: extract growth_stability from the CANONICAL location.
        # GrowthAnalyzer writes its output directly at the module level
        # (quality_details, quality_score, ...), not under a 'details'
        # sub-key. The previous code assumed 'details' and always got {}.
        _growth_module = mod_scores.get('growth', {}) if isinstance(mod_scores, dict) else {}
        if not isinstance(_growth_module, dict):
            _growth_module = {}
        # try every plausible location for quality_details
        _quality = (
            _growth_module.get('quality_details')
            or _growth_module.get('details', {}).get('quality_details')
            or {}
        )
        if not isinstance(_quality, dict):
            _quality = {}

        # app76: prefer derived (authoritative) then quality_details
        if derived is not None and getattr(derived, 'growth_stability', None) is not None:
            growth_stability = derived.growth_stability
        elif _quality.get('stability') is not None:
            growth_stability = _quality.get('stability')
        elif _quality.get('consistency_score') is not None:
            growth_stability = _quality.get('consistency_score')
        else:
            # PATCH-07 (BUG-005): explicit None fallback to prevent
            # UnboundLocalError when derived is None AND mod_scores has
            # neither stability nor consistency_score. Reached on minimal
            # test fixtures and degraded inputs; risk score contribution
            # is intentionally 0.0 (handled by caller).
            growth_stability = None
        dps = get_eligible_value(data, 'dps')
        eps = get_eligible_value(data, 'eps')
        dps_eps_ratio = None
        if dps is not None and eps is not None and eps > 0:
            dps_eps_ratio = dps / eps
        val_score = mod_scores.get('valuation', {}).get('score') if isinstance(mod_scores, dict) else None

        # --- ICR (Interest Coverage Ratio) ---
        icr_raw = None
        for icr_field in ('interest_coverage_ratio', 'icr', 'interest_coverage'):
            try:
                if is_field_eligible(data, icr_field):
                    icr_raw = get_eligible_value(data, icr_field)
                    if icr_raw is not None:
                        break
            except Exception:
                continue

        # --- ROE real (برای F-44) ---
        roe_real = None
        if derived is not None:
            roe_real = getattr(derived, 'roe_real', None)

        # --- محاسبه امتیازهای پیوسته ---
        leverage_score = self._leverage_risk_score(da) if da is not None else 0.0
        # PHASE 1-A: prefer real ROE for profitability risk; fallback to nominal
        # PATCH-A12: track which ROE was used so reason reflects actual input.
        _roe_for_prof = roe_nom
        _roe_used_label = "roe_nominal" if roe_nom is not None else "missing"
        if derived is not None:
            _real = getattr(derived, 'roe_real', None)
            if _real is not None:
                _roe_for_prof = _real
                _roe_used_label = "roe_real"
        profitability_score = self._profitability_risk_score(_roe_for_prof) if _roe_for_prof is not None else 0.0
        cashflow_score = self._cashflow_risk_score(cash_quality, cfo_rev_raw)
        growth_stability_score = self._growth_stability_risk_score(growth_stability) if growth_stability is not None else 0.0
        dividend_score = self._dividend_risk_score(dps_eps_ratio)
        valuation_score = self._valuation_risk_score(val_score) if val_score is not None else None

        # --- leverage ---
        if da is None:
            leverage_level = 'unknown'
        else:
            leverage_level = self._get_component_level_from_score(leverage_score)
        risk_components_dict['leverage'] = {
            'score': leverage_score,
            'level': leverage_level,
            'severity': self._risk_level_to_severity(leverage_level),
            'reason': f'debt_to_asset={da:.2f}' if da is not None else 'missing debt_to_asset',
            'missing': da is None,
            'role': 'decision_grade' if self.enable_leverage_in_risk else 'diagnostic',
            'diagnostic_only': not self.enable_leverage_in_risk,
            'included_in_risk_score': self.enable_leverage_in_risk,
            'dedup_group_id': 'capital_structure_debt',
        }
        if self.enable_leverage_in_risk and leverage_score > 0:
            self._add_factor_exposure(
                factor_exposures, factor_id='capital_structure_debt',
                channel='risk_leverage', effect=leverage_score,
                role='decision_grade', dedup_group_id='capital_structure_debt',
                source_fields=['debt_to_asset']
            )

        # --- profitability ---
        if roe_nom is None:
            profitability_level = 'unknown'
        else:
            profitability_level = self._get_component_level_from_score(profitability_score)
        # PATCH-A12: reflect actual ROE used (was always 'roe_nominal')
        if _roe_for_prof is None:
            _prof_reason = 'missing roe'
        elif _roe_used_label == "roe_real":
            if roe_nom is not None:
                _prof_reason = f'roe_real={_roe_for_prof:.3f} (nominal={roe_nom:.3f})'
            else:
                _prof_reason = f'roe_real={_roe_for_prof:.3f}'
        else:
            _prof_reason = f'roe_nominal={_roe_for_prof:.3f}'

        risk_components_dict['profitability'] = {
            'score': profitability_score,
            'level': profitability_level,
            'severity': self._risk_level_to_severity(profitability_level),
            'reason': _prof_reason,
            'missing': _roe_for_prof is None,
            'role': 'decision_grade',
            'diagnostic_only': False,
            'included_in_risk_score': True,
            'dedup_group_id': 'earnings_quality',
        }
        if profitability_score > 0:
            self._add_factor_exposure(
                factor_exposures, factor_id='profitability.roe',
                channel='risk_profitability_nominal', effect=profitability_score,
                role='decision_grade', dedup_group_id='earnings_quality',
                source_fields=['roe']
            )

        # --- cashflow ---
        if cash_quality is None:
            cashflow_level = 'unknown'
        else:
            cashflow_level = self._get_component_level_from_score(cashflow_score)

        # PATCH-CFO-02: record observations for the 3 CFO raw thresholds
        if cfo_rev_raw is not None:
            self._record_threshold(
                threshold_id="THR_RISK_CFO_SEVERE_NEG",
                observed_value=cfo_rev_raw,
                evaluated=True,
                triggered=(cfo_rev_raw < self.cfo_severe_neg),
                effect_executed=(cfo_rev_raw < self.cfo_severe_neg),
                effect_id="EFF_RISK_CFO_SEVERE_NEG",
                source_location="engines_part2.py::RiskEngine._cashflow_risk_score",
            )
            self._record_threshold(
                threshold_id="THR_RISK_CFO_NEG",
                observed_value=cfo_rev_raw,
                evaluated=True,
                triggered=(cfo_rev_raw < self.cfo_neg),
                effect_executed=(cfo_rev_raw < self.cfo_neg),
                effect_id="EFF_RISK_CFO_NEG",
                source_location="engines_part2.py::RiskEngine._cashflow_risk_score",
            )
            self._record_threshold(
                threshold_id="THR_RISK_CFO_WEAK",
                observed_value=cfo_rev_raw,
                evaluated=True,
                triggered=(cfo_rev_raw < self.cfo_weak),
                effect_executed=(cfo_rev_raw < self.cfo_weak),
                effect_id="EFF_RISK_CFO_WEAK",
                source_location="engines_part2.py::RiskEngine._cashflow_risk_score",
            )
            # P0-2: emit paired effect observations for triggered CFO thresholds
            if cfo_rev_raw < self.cfo_severe_neg:
                self._record_effect(
                    effect_id="EFF_RISK_CFO_SEVERE_NEG",
                    observed_magnitude=cfo_rev_raw,
                    applied=True,
                    numeric_impact=None,
                    source_threshold_id="THR_RISK_CFO_SEVERE_NEG",
                    source_location="engines_part2.py::RiskEngine._cashflow_risk_score",
                )
            if cfo_rev_raw < self.cfo_neg:
                self._record_effect(
                    effect_id="EFF_RISK_CFO_NEG",
                    observed_magnitude=cfo_rev_raw,
                    applied=True,
                    numeric_impact=None,
                    source_threshold_id="THR_RISK_CFO_NEG",
                    source_location="engines_part2.py::RiskEngine._cashflow_risk_score",
                )
            if cfo_rev_raw < self.cfo_weak:
                self._record_effect(
                    effect_id="EFF_RISK_CFO_WEAK",
                    observed_magnitude=cfo_rev_raw,
                    applied=True,
                    numeric_impact=None,
                    source_threshold_id="THR_RISK_CFO_WEAK",
                    source_location="engines_part2.py::RiskEngine._cashflow_risk_score",
                )
        # PATCH-CFO-03: unified CFO severity from single source of truth
        _cfo_severity = self._classify_cfo_severity(
            cfo_rev_raw,
            severe_neg=self.cfo_severe_neg,
            neg=self.cfo_neg,
            weak=self.cfo_weak,
        )
        _cash_quality_reason = (
            f'canonical_cash_quality={cash_quality:.3f}'
            if cash_quality is not None else 'missing cash_quality'
        )
        _cfo_raw_reason = (
            f'cfo_rev_raw={cfo_rev_raw:.4f}'
            if cfo_rev_raw is not None else 'missing cfo_rev_raw'
        )
        risk_components_dict['cashflow'] = {
            'score': cashflow_score,
            'level': cashflow_level,
            'severity': self._risk_level_to_severity(cashflow_level),
            'reason': f'{_cash_quality_reason}; {_cfo_raw_reason}',
            'missing': cash_quality is None,
            'role': 'decision_grade',
            'diagnostic_only': False,
            'included_in_risk_score': True,
            'dedup_group_id': 'operating_cashflow',
            'cfo_severity': _cfo_severity,  # PATCH-CFO-03
        }
        if cashflow_score > 0:
            self._add_factor_exposure(
                factor_exposures, factor_id='operating_cashflow',
                channel='risk_cashflow', effect=cashflow_score,
                role='decision_grade', dedup_group_id='operating_cashflow',
                source_fields=['canonical_cash_quality']
            )

        # --- growth_stability ---
        # app74: bind level to score (not to raw presence)
        if growth_stability_score is not None and growth_stability_score > 0:
            growth_stability_level = self._get_component_level_from_score(growth_stability_score)
        elif growth_stability is not None:
            growth_stability_level = 'low'
        else:
            growth_stability_level = 'unknown'
        risk_components_dict['growth_stability'] = {
            'score': growth_stability_score,
            'level': growth_stability_level,
            'severity': self._risk_level_to_severity(growth_stability_level),
            'reason': f'growth_stability={growth_stability:.0f}' if growth_stability is not None else 'missing growth_stability',
            'missing': growth_stability is None,
            'role': 'decision_grade' if self.enable_growth_stability_in_risk else 'diagnostic',
            'diagnostic_only': not self.enable_growth_stability_in_risk,
            'included_in_risk_score': self.enable_growth_stability_in_risk,
            'dedup_group_id': 'growth_quality',
            'source_semantics': 'nominal_rev_growth_1..5_consistency',
            'inflation_adjusted': False,
            'note': 'Independent nominal stability risk input; not the real_growth_stability_score from RealGrowthEngine.',
        }
        if self.enable_growth_stability_in_risk and growth_stability_score > 0:
            self._add_factor_exposure(
                factor_exposures, factor_id='growth_quality',
                channel='risk_growth_stability', effect=growth_stability_score,
                role='decision_grade', dedup_group_id='growth_quality',
                source_fields=['growth_stability']
            )

        # --- dividend ---
        if dps_eps_ratio is None:
            dividend_level = 'unknown'
        else:
            dividend_level = self._get_component_level_from_score(dividend_score)
        risk_components_dict['dividend'] = {
            'score': dividend_score,
            'level': dividend_level,
            'severity': self._risk_level_to_severity(dividend_level),
            'reason': f'dps_eps_ratio={dps_eps_ratio:.2f}' if dps_eps_ratio is not None else 'missing dps or eps',
            'missing': dps_eps_ratio is None,
            'role': 'decision_grade',
            'diagnostic_only': False,
            'included_in_risk_score': True,
            'dedup_group_id': 'dividend_sustainability',
        }
        if dividend_score > 0:
            self._add_factor_exposure(
                factor_exposures, factor_id='dividend_sustainability',
                channel='risk_dividend', effect=dividend_score,
                role='decision_grade', dedup_group_id='dividend_sustainability',
                source_fields=['dps', 'eps']
            )

        # --- valuation exposure ---
        if valuation_score is not None and valuation_score > 0 and val_score is not None:
            self._add_factor_exposure(
                factor_exposures, factor_id='valuation',
                channel='risk_valuation', effect=valuation_score,
                role='decision_grade', dedup_group_id='valuation',
                source_fields=['val_score']
            )

        # --- business_risk با نرمال‌سازی مجدد وزن مؤلفه‌های فعال ---
        active_weights = {}
        for name, weight in self.component_weights.items():
            comp = risk_components_dict.get(name)
            if comp and comp.get('score') is not None and not comp.get('diagnostic_only', False):
                active_weights[name] = weight

        business_components = {}
        business_risk = 0.0
        if active_weights:
            total_active_weight = sum(active_weights.values())
            for name, weight in active_weights.items():
                normalized_weight = weight / total_active_weight
                business_components[name] = risk_components_dict[name]['score']
                business_risk += normalized_weight * risk_components_dict[name]['score']

        valuation_risk = valuation_score

        # --- جمع‌بندی total_risk_score ---
        if valuation_score is not None:
            total_risk_score = self.w_business * business_risk + self.w_valuation * valuation_score
        else:
            total_risk_score = business_risk
        total_risk_score = max(0.0, min(100.0, total_risk_score))

        # --- سطح ریسک با Structural Gate (F-44) ---
        # PATCH-06: capture source of risk_level for observability
        _risk_level_trace: Dict[str, Any] = {}
        risk_level = self._get_risk_level(
            total_risk_score,
            leverage=da,
            icr=icr_raw,
            roe=roe_real if roe_real is not None else roe_nom,
            cash_quality=cash_quality,
            trace_out=_risk_level_trace,
        )

        # P8b-CRITICAL-PROMOTION: اگر هر مؤلفه decision-grade سطح critical داشته باشد،
        # risk_level به حداقل «high» ارتقا می‌یابد (سازگاری با intent F-44).
        # مؤلفه‌های diagnostic_only (مثل data_risk) نادیده گرفته می‌شوند.
        _critical_decision_components = [
            _k for _k, _v in risk_components_dict.items()
            if isinstance(_v, dict)
            and _v.get('level') == 'critical'
            and not _v.get('diagnostic_only', False)
        ]
        if _critical_decision_components:
            _before = risk_level
            # PATCH-P8B-01: reduce critical promotion from 'high' to 'medium'.
            # Rationale: prof_score already applies a numeric penalty
            # (weighted into total_risk_score). Promoting risk_level
            # further to 'high' is a second-order penalty on the SAME
            # observation. Reducing to 'medium' keeps the floor while
            # avoiding double-counting. Verified against 46-stock
            # universe: 9 stocks shift from 'high' to 'medium'.
            risk_level = _max_risk_level(risk_level, 'medium').capitalize()
            if risk_level != _before:
                # PATCH-B13: reflect promotion in trace so downstream sees
                # the true reason for the final level (not score_based).
                _risk_level_trace['risk_level_source'] = 'component_promotion_critical'
                _risk_level_trace['risk_level_promoted_by'] = list(_critical_decision_components)
                _risk_level_trace['risk_level_before_promotion'] = _before
                _risk_level_trace['risk_level_after_promotion'] = risk_level
                # S-4 FIX: append to promotion_history.
                _risk_level_trace.setdefault('promotion_history', []).append({
                    'layer': 'component_promotion_critical',
                    'before': _before,
                    'after': risk_level,
                    'trigger': list(_critical_decision_components),
                    'source': 'engines_part2.py::RiskEngine.compute_absolute_risk',
                })
                logger.info(
                    "P8b: critical decision component(s) %s → risk_level %s → %s",
                    _critical_decision_components, _before, risk_level
                )

        # P8b: همچنین اگر هر مؤلفه decision-grade سطح high داشته باشد، حداقل «medium»
        _high_decision_components = [
            _k for _k, _v in risk_components_dict.items()
            if isinstance(_v, dict)
            and _v.get('level') == 'high'
            and not _v.get('diagnostic_only', False)
        ]
        if _high_decision_components:
            _before = risk_level
            risk_level = _max_risk_level(risk_level, 'medium').capitalize()
            if risk_level != _before:
                # PATCH-B13: reflect promotion in trace.
                if _risk_level_trace.get('risk_level_source') == 'component_promotion_critical':
                    _risk_level_trace['risk_level_source'] = 'component_promotion_critical_and_high'
                else:
                    _risk_level_trace['risk_level_source'] = 'component_promotion_high'
                    _risk_level_trace['risk_level_promoted_by'] = list(_high_decision_components)
                    _risk_level_trace['risk_level_before_promotion'] = _before
                    _risk_level_trace['risk_level_after_promotion'] = risk_level
                logger.info(
                    "P8b: high decision component(s) %s → risk_level %s → %s",
                    _high_decision_components, _before, risk_level
                )

        # --- modifier با کف penalty برای medium+ (F-45 پیشگیری) ---
        # ✅ Patch 3: نگه‌داشتن base value برای audit
        risk_modifier_base_val = self._risk_score_to_modifier(total_risk_score)
        risk_modifier_effective = risk_modifier_base_val
        level_key = str(risk_level).lower()
        _min_penalty_floor_audit = self.min_penalty_by_level.get(level_key, 0.0)
        # P8a-F45-SKIP-ZERO: کف penalty فقط وقتی اعمال شود که امتیاز ریسک واقعی > 0 باشد
        # (اگر score=0 و فقط structural gate باعث level=medium شده، نباید ۱٪ جریمه تحمیل کند)
        _has_meaningful_risk = total_risk_score > 1e-6
        if level_key in self.min_penalty_by_level and _has_meaningful_risk:
            min_penalty = self.min_penalty_by_level[level_key]
            max_allowed_modifier = 1.0 - min_penalty
            if risk_modifier_effective > max_allowed_modifier:
                logger.info(
                    "F‑45: modifier %.4f for level=%s raised penalty to min=%.4f → %.4f",
                    risk_modifier_effective, risk_level, min_penalty, max_allowed_modifier
                )
                risk_modifier_effective = max_allowed_modifier

        # --- data risk ---
        data_risk_score, data_risk_level = self._compute_data_risk(data)

        # --- C-3: canonical decision risk transfer ---
        # decision_risk = max(fundamental, decision_risk_data_weight * data)
        overall_decision_risk = self._build_decision_risk(
            total_risk_score, data_risk_score
        )
        base_level_lower = str(risk_level).lower()
        if data_risk_level == 'critical':
            merged_lower = _max_risk_level(base_level_lower, 'medium')
        elif data_risk_level == 'high':
            merged_lower = _max_risk_level(base_level_lower, 'low')
        else:
            merged_lower = base_level_lower

        _LOWER_TO_CAP = {'low': 'Low', 'medium': 'Medium', 'high': 'High', 'critical': 'Critical'}
        overall_decision_risk_level = _LOWER_TO_CAP.get(merged_lower, risk_level)

        # --- ساخت risk_components (F-01) ---
        risk_component_records = []
        dedup_map = {fe['factor_id']: fe['dedup_status'] for fe in factor_exposures if 'dedup_status' in fe}

        def get_dedup_status(comp_name, comp_data, factor_id):
            # PATCH-17: explicit semantic dedup states (ISSUE-08)
            # Replaces opaque 'not_attempted' with 5 distinct states:
            #   DEDUP_NOT_APPLICABLE  — component is diagnostic-only
            #   DEDUP_NO_COLLISION    — score is 0, nothing to dedupe
            #   DEDUP_APPLIED         — dedup engine accepted
            #   DEDUP_REJECTED        — dedup engine rejected (collision)
            #   DEDUP_NOT_CHECKED     — factor_id absent from dedup_map
            if comp_data.get('diagnostic_only', False):
                return 'DEDUP_NOT_APPLICABLE'
            if comp_data.get('score', 0.0) <= 0.0:
                return 'DEDUP_NO_COLLISION'
            raw_status = dedup_map.get(factor_id)
            if raw_status == 'applied':
                return 'DEDUP_APPLIED'
            if raw_status == 'rejected':
                return 'DEDUP_REJECTED'
            return 'DEDUP_NOT_CHECKED'

        component_list = [
            ('leverage', da, 'capital_structure_debt'),
            ('profitability', _roe_for_prof, 'profitability.roe'),
            ('cashflow', cash_quality, 'operating_cashflow'),
            ('growth_stability', growth_stability, 'growth_quality'),
            ('dividend', dps_eps_ratio, 'dividend_sustainability'),
        ]

        # R1.4-A shadow lineage: identifiers describe the calculation path;
        # effect_ids are registry references, not claims of a separate additive delta.
        _risk_lineage = {
            'leverage': {
                'component_id': 'RISK_LEVERAGE', 'source_fields': ['debt_to_asset'],
                'threshold_ids': ['THR_DEBT_ASSET_RISK_HIGH', 'THR_DEBT_ASSET_RISK_CRITICAL'],
                'threshold_sources': {'start': 'RiskEngine.debt_high', 'end': 'RiskEngine.debt_critical'},
                'effect_ids': ['EFF_RISK_DEBT_HIGH_DIAGNOSTIC'],
                'effect_relation': 'DIAGNOSTIC_REGISTRY_REFERENCE; numeric contribution is through aggregate risk score',
                'scoring_formula': 'linear_ramp_0_100(debt_to_asset, debt_high, debt_critical)',
            },
            'profitability': {
                'component_id': 'RISK_PROFITABILITY', 'source_fields': ['roe_real_or_nominal'],
                'threshold_ids': ['THR_RISK_ROE_REAL_GOOD', 'THR_RISK_ROE_REAL_BAD'],
                'threshold_sources': {'good': 'RiskEngine.roe_real_good', 'bad': 'RiskEngine.roe_real_bad'},
                'effect_ids': ['EFF_RISK_ROE_NOMINAL_CRITICAL', 'EFF_RISK_ROE_NOMINAL_HIGH', 'EFF_RISK_ROE_NOMINAL_MODERATE'],
                'effect_relation': 'LEGACY_REGISTRY_REFERENCE; continuous real-ROE ramp supplies component score, not fixed ledger points',
                'scoring_formula': 'linear_ramp_0_100(roe_used, roe_real_good, roe_real_bad)',
            },
            'cashflow': {
                'component_id': 'RISK_CASHFLOW', 'source_fields': ['canonical_cash_quality', 'operating_cash_to_revenue'],
                'threshold_ids': ['THR_CASH_QUALITY_CRITICAL', 'THR_CASH_QUALITY_HIGH_RISK', 'THR_CASH_QUALITY_WEAK', 'THR_RISK_CFO_SEVERE_NEG', 'THR_RISK_CFO_NEG', 'THR_RISK_CFO_WEAK'],
                'threshold_sources': {'quality': 'RiskEngine.cash_quality_*', 'raw_cfo': 'RiskEngine.cfo_*'},
                'effect_ids': ['EFF_RISK_CFO_SEVERE_NEG', 'EFF_RISK_CFO_NEG', 'EFF_RISK_CFO_WEAK'],
                'effect_relation': 'BRANCH_EVIDENCE; final component score is max(quality_path, raw_cfo_path), with optional configured blend',
                'scoring_formula': 'max(cash_quality_risk_score, raw_cfo_severity_score) [optional blend if enabled]',
            },
            'growth_stability': {
                'component_id': 'RISK_GROWTH_STABILITY', 'source_fields': ['growth_stability'],
                'threshold_ids': ['THR_RISK_GROWTH_STABILITY_GOOD', 'THR_RISK_GROWTH_STABILITY_BAD'],
                'threshold_sources': {'good': 'RiskEngine.growth_stability_good', 'bad': 'RiskEngine.growth_stability_bad'},
                'effect_ids': ['EFF_GROWTH_STABILITY_HIGH_RISK', 'EFF_GROWTH_STABILITY_MODERATE_RISK', 'EFF_GROWTH_STABILITY_LOW_RISK'],
                'effect_relation': 'DIAGNOSTIC_REGISTRY_REFERENCES; continuous ramp supplies numeric component score',
                'scoring_formula': 'linear_ramp_0_100(growth_stability, good, bad)',
            },
            'dividend': {
                'component_id': 'RISK_DIVIDEND_SUSTAINABILITY', 'source_fields': ['dps', 'eps'],
                'threshold_ids': ['THR_RISK_DPS_EPS_HIGH', 'THR_RISK_DPS_EPS_CRITICAL'],
                'threshold_sources': {'high': 'RiskEngine.dps_eps_high', 'critical': 'RiskEngine.dps_eps_critical'},
                'effect_ids': ['EFF_RISK_DPS_EPS_HIGH', 'EFF_RISK_DPS_EPS_CRITICAL'],
                'effect_relation': 'THRESHOLD_REFERENCE; continuous payout-ratio ramp supplies component score',
                'scoring_formula': 'linear_ramp_0_100(dps_eps_ratio, high, critical)',
            },
        }

        for name, raw_value, factor_id in component_list:
            comp = risk_components_dict[name]
            dedup_status = get_dedup_status(name, comp, factor_id)

            # app52: accept both 'applied' and 'DEDUP_APPLIED' (get_dedup_status prefixes with DEDUP_)
            if name in active_weights and comp.get('score', 0.0) > 0 and dedup_status in ('applied', 'DEDUP_APPLIED'):
                normalized_weight = active_weights[name] / sum(active_weights.values())
                effective_modifier = normalized_weight
                final_effect = comp['score'] * normalized_weight
            else:
                effective_modifier = 0.0
                final_effect = 0.0

            # PATCH-CFO-03: propagate cfo_severity into metadata if present
            _comp_meta = {
                'lineage': dict(_risk_lineage.get(name, {})),
                'source_values': {
                    'profitability': {'roe_used_for_scoring': self._to_native(_roe_for_prof), 'roe_used_label': _roe_used_label, 'roe_nominal': self._to_native(roe_nom)},
                    'cashflow': {'canonical_cash_quality': self._to_native(cash_quality), 'operating_cash_to_revenue': self._to_native(cfo_rev_raw)},
                    'leverage': {'debt_to_asset': self._to_native(da)},
                    'growth_stability': {'growth_stability': self._to_native(growth_stability)},
                    'dividend': {'dps_eps_ratio': self._to_native(dps_eps_ratio)},
                }.get(name, {}),
                'level': comp.get('level'),
                'severity': comp.get('severity'),
                'reason': comp.get('reason'),
                'missing': bool(comp.get('missing', False)),
                'role': comp.get('role'),
                'diagnostic_only': bool(comp.get('diagnostic_only', False)),
                'included_in_risk_score': bool(comp.get('included_in_risk_score', False)),
                'dedup_group_id': comp.get('dedup_group_id'),
            }
            if comp.get('cfo_severity') is not None:
                _comp_meta['cfo_severity'] = comp['cfo_severity']
            risk_component_records.append(RiskComponentRecord(
                component_name=name,
                raw_value=self._to_native(raw_value),
                component_score=float(comp['score']),
                dedup_status=dedup_status,
                owner="RiskEngine",
                effective_modifier=float(effective_modifier),
                final_effect=float(final_effect),
                metadata=_comp_meta
            ))

        # valuation record
        if val_score is not None:
            _raw_val_dedup = dedup_map.get('valuation')
            if _raw_val_dedup == 'applied':
                valuation_dedup = 'DEDUP_APPLIED'
            elif _raw_val_dedup == 'rejected':
                valuation_dedup = 'DEDUP_REJECTED'
            elif valuation_score <= 0:
                valuation_dedup = 'DEDUP_NO_COLLISION'
            else:
                valuation_dedup = 'DEDUP_NOT_CHECKED'
            if valuation_score > 0 and valuation_dedup == 'DEDUP_APPLIED':
                eff_mod = self.w_valuation
                fin_effect = valuation_score * self.w_valuation
            else:
                eff_mod = 0.0
                fin_effect = 0.0
            risk_component_records.append(RiskComponentRecord(
                component_name="valuation",
                raw_value=float(val_score),
                component_score=float(valuation_score),
                dedup_status=valuation_dedup,
                owner="RiskEngine",
                effective_modifier=float(eff_mod),
                final_effect=float(fin_effect),
                metadata={
                    'lineage': {
                        'component_id': 'RISK_VALUATION',
                        'source_fields': ['val_score'],
                        'threshold_ids': [],
                        'threshold_sources': {'very_low': 'risk_engine.valuation_risk.score_very_low', 'low': 'risk_engine.valuation_risk.score_low'},
                        'effect_ids': [],
                        'effect_relation': 'AGGREGATE_RISK_ONLY; no dedicated component Effect ID declared',
                        'scoring_formula': 'linear_ramp_0_100(val_score, score_very_low, score_low)',
                    },
                    'source_values': {'val_score': self._to_native(val_score)},
                    'level': self._get_component_level_from_score(valuation_score),
                    'severity': self._risk_level_to_severity(self._get_component_level_from_score(valuation_score)),
                    'reason': f'val_score={val_score:.0f}',
                    'missing': False,
                    'role': 'decision_grade',
                    'diagnostic_only': False,
                    'included_in_risk_score': True,
                    'dedup_group_id': 'valuation',
                }
            ))
        else:
            risk_component_records.append(RiskComponentRecord(
                component_name="valuation",
                raw_value=None,
                component_score=0.0,
                dedup_status="DEDUP_NOT_APPLICABLE",
                owner="RiskEngine",
                effective_modifier=0.0,
                final_effect=0.0,
                metadata={
                    'lineage': {
                        'component_id': 'RISK_VALUATION', 'source_fields': ['val_score'],
                        'threshold_ids': [], 'threshold_sources': {'very_low': 'risk_engine.valuation_risk.score_very_low', 'low': 'risk_engine.valuation_risk.score_low'},
                        'effect_ids': [], 'effect_relation': 'AGGREGATE_RISK_ONLY; no dedicated component Effect ID declared',
                        'scoring_formula': 'linear_ramp_0_100(val_score, score_very_low, score_low)',
                    },
                    'source_values': {'val_score': None},
                    'level': 'unknown',
                    'severity': 'info',
                    'reason': 'missing val_score',
                    'missing': True,
                    'role': 'decision_grade',
                    'diagnostic_only': False,
                    'included_in_risk_score': False,
                    'dedup_group_id': 'valuation',
                }
            ))

        # data risk record
        risk_component_records.append(RiskComponentRecord(
            component_name="data_risk",
            raw_value=float(data_risk_score) if data_risk_score is not None else None,
            component_score=float(data_risk_score) if data_risk_score is not None else 0.0,
            dedup_status="DEDUP_NOT_APPLICABLE",
            owner="RiskEngine",
            effective_modifier=0.0,
            final_effect=0.0,
            metadata={
                'lineage': {'component_id': 'RISK_DATA_QUALITY_DIAGNOSTIC', 'source_fields': ['data_quality_warnings'], 'threshold_ids': [], 'effect_ids': [], 'effect_relation': 'DIAGNOSTIC_ONLY; excluded from fundamental risk score'},
                'level': data_risk_level,
                'severity': self._risk_level_to_severity(data_risk_level),
                'reason': 'data quality risk (diagnostic)',
                'missing': data_risk_score is None,
                'role': 'diagnostic',
                'diagnostic_only': True,
                'included_in_risk_score': False,
                'dedup_group_id': None,
            }
        ))

        # --- خروجی نهایی ---
        result = {
            'risk_score': round2(total_risk_score),
            'absolute_risk': round2(total_risk_score),
            'raw_risk_score': round2(total_risk_score),
            'capped_risk_score': round2(total_risk_score),
            # BUG-02 FIX: explicit cap_applied signal. Cap logic is NOT
            # implemented in this version (raw_risk_score == capped_risk_score
            # always). Exposing the field explicitly prevents consumers
            # (pipeline._build_decision_state) from relying on getattr
            # defaults and makes the current absence of capping honest.
            'cap_applied': False,
            'risk_level': risk_level,
            'risk_level_trace': _risk_level_trace,
            'risk_modifier_effective': round2(risk_modifier_effective),
            'risk_modifier': round2(risk_modifier_effective),
            'risk_modifier_source': f'risk_engine.risk_score_mapping.{self.risk_score_mapping.get("method", "linear")}',
            'risk_modifier_source_effective': f'risk_engine.risk_score_mapping.{self.risk_score_mapping.get("method", "linear")}',
            # ✅ Patch 3: audit کامل برای risk_modifier
            'risk_modifier_audit': {
                'base': round2(risk_modifier_base_val),
                'from_risk_score': round2(risk_modifier_base_val),
                'level_floor': round2(1.0 - _min_penalty_floor_audit) if _min_penalty_floor_audit else None,
                'effective': round2(risk_modifier_effective),
                'source': (
                    'F45_MIN_PENALTY_FLOOR'
                    if risk_modifier_effective < risk_modifier_base_val
                    else 'SCORE_BASED'
                ),
                'risk_level': risk_level,
                'penalty_floor_ratio': _min_penalty_floor_audit,
            },
            'risk_components': [rec.to_dict() for rec in risk_component_records],
            'overall_decision_risk': {
                'score': round2(overall_decision_risk),
                'level': overall_decision_risk_level,
            },
            'overall_decision_risk_score': round2(overall_decision_risk),
            'overall_decision_risk_level': overall_decision_risk_level,
            'combined': {
                'score': round2(overall_decision_risk),
                'level': overall_decision_risk_level,
            },
            'fundamental_risk': {
                'score': round2(total_risk_score),
                'level': risk_level,
            },
            'data_risk': {
                'score': round2(data_risk_score) if data_risk_score is not None else None,
                'level': data_risk_level,
                'diagnostic_only': True,
            },
            'valuation_risk': {
                'score': round2(valuation_score),
                'level': self._get_component_level_from_score(valuation_score) if valuation_score is not None else 'unknown',
                'reasons': [f'val_score={val_score:.0f}' if val_score is not None else 'missing'],
                'missing': val_score is None,
            },
            'component_severity_map': self.get_component_severity_map(risk_components_dict),
            'risk_triggers': self._build_risk_triggers(risk_components_dict, data_risk_level),
            'risk_aggregation': {
                'business_risk': {
                    'total': round2(business_risk),
                    'components': {k: round2(v) for k, v in business_components.items()},
                    'missing_components': [name for name, comp in risk_components_dict.items()
                                           if not comp.get('diagnostic_only') and comp.get('score') is None],
                    'weight': round2(self.w_business),
                    'weighted': round2(self.w_business * business_risk),
                },
                'valuation_risk': {
                    'score': round2(valuation_score),
                    'level': self._get_component_level_from_score(valuation_score) if valuation_score is not None else 'unknown',
                    'weight': round2(self.w_valuation),
                    'weighted': round2(self.w_valuation * valuation_score) if valuation_score is not None else None,
                    'details': [f'val_score={val_score:.0f}' if val_score is not None else 'missing'],
                    'missing': valuation_score is None,
                },
                'data_risk': {
                    'score': round2(data_risk_score) if data_risk_score is not None else None,
                    'level': data_risk_level,
                    'role': 'diagnostic',
                    'diagnostic_only': True,
                    'missing': data_risk_score is None,
                },
                'composite_risk': round2(total_risk_score),
                'decision_risk': round2(total_risk_score),
                'overall_decision_risk': round2(overall_decision_risk),
                'effective_weights': {'business': round2(self.w_business), 'valuation': round2(self.w_valuation)},
                'missing_components': [],
                'formula': "continuous weighted sum of business components and valuation; data_risk is diagnostic and only affects overall_decision_risk_level when critical",
                'factor_exposures': factor_exposures,
                'risk_score_explanation': self._build_risk_score_explanation(risk_components_dict, valuation_score, data_risk_level, total_risk_score),
                'risk_modifier_effective': round2(risk_modifier_effective),
            },
            'risk_override_log': [],
        }
        return result

    def _build_risk_triggers(self, risk_components_dict, data_risk_level):
        triggers = []
        for comp_name, comp_data in risk_components_dict.items():
            if isinstance(comp_data, dict):
                level = comp_data.get('level')
                if level in ('critical', 'high') and not comp_data.get('diagnostic_only'):
                    triggers.append({'component': comp_name, 'level': level, 'effect': 'diagnostic'})
        if data_risk_level in ('high', 'critical'):
            triggers.append({'component': 'data_risk', 'level': data_risk_level, 'effect': 'diagnostic'})
        return triggers

    def _build_risk_score_explanation(self, risk_components_dict, valuation_risk_score, data_risk_level, absolute_risk):
        included = []
        excluded = []
        for name, comp in risk_components_dict.items():
            if isinstance(comp, dict):
                if comp.get('diagnostic_only', False):
                    excluded.append(f"{name} (level={comp.get('level')})")
                else:
                    if comp.get('score') is not None and comp['score'] > 0:
                        included.append(f"{name} (score={comp['score']:.1f})")
        if valuation_risk_score is not None and valuation_risk_score > 0:
            included.append(f"valuation (score={valuation_risk_score:.1f})")
        if data_risk_level in ('high', 'critical'):
            excluded.append(f"data_risk (level={data_risk_level})")
        msg = f"Risk score {absolute_risk:.1f} includes: {', '.join(included) if included else 'none'}. Excluded (diagnostic only): {', '.join(excluded) if excluded else 'none'}."
        return msg

    def get_component_severity_map(self, risk_components_dict: Dict[str, Any]) -> Dict[str, str]:
        mapping = {}
        for comp_name, comp_data in risk_components_dict.items():
            if isinstance(comp_data, dict):
                level = comp_data.get('level', 'low')
                if level in ('critical', 'high', 'moderate') and not comp_data.get('diagnostic_only'):
                    mapping[comp_name] = level
        return mapping

    def _compute_data_risk(self, data: NormalizedStockData) -> Tuple[Optional[float], str]:
        if not hasattr(data, '_quality_report') or data._quality_report is None:
            return None, 'unknown'
        qr = data._quality_report
        overall_quality = qr.get('overall_quality')
        if overall_quality is None:
            return None, 'unknown'
        warning_count = 0
        if hasattr(data, '_warnings'):
            for w in data._warnings:
                w_type = None
                if isinstance(w, WarningType):
                    w_type = w
                elif hasattr(w, 'type'):
                    try:
                        w_type = WarningType(w.type)
                    except ValueError:
                        pass
                # ✅ PATCH-06 FIX (BUG-005): relationship diagnostics حذف شدند
                # I-1: DATA_CONSISTENCY و PE_PRICE_EPS_MISMATCH نباید data_risk را افزایش دهند.
                # هم‌راستا با ConfidenceManager._compute_data_risk_level (P0-1-Ext).
                if w_type in (WarningType.DATA_ANOMALY, WarningType.DATA_CONTRACT_VIOLATION,
                              WarningType.DEBT_ASSET_CRITICAL, WarningType.SUSPICIOUS_CONVERSION):
                    warning_count += 1
        data_risk = (1.0 - overall_quality) * 100.0 + warning_count * self.data_risk_penalty_per_warning
        data_risk = min(100.0, max(0.0, data_risk))
        if data_risk >= self.data_risk_critical:
            level = 'critical'
        elif data_risk >= self.data_risk_high:
            level = 'high'
        elif data_risk >= self.data_risk_moderate:
            level = 'moderate'
        else:
            level = 'low'
        return float(data_risk), level

# =============================================================================
# ConstraintEngine
# =============================================================================
class ConstraintEngine:
    """موتور محدودیت‌ها – نسخه ۵۲.۵۳-R12.9.0"""

    def __init__(self, threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None, **kwargs):
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()
        ccfg = _cfg(self.config, 'constraints', default={})
        self.uncertainty_threshold = ccfg.get('classification_uncertainty_threshold', 0.25)
        self.debt_critical_threshold = self.tm.get_value("THR_DEBT_ASSET_CONSTRAINT_CRITICAL", default=ccfg.get('debt_critical_threshold', 0.95))
        self.profitability_critical_roe = self.tm.get_value("THR_CONSTRAINT_PROFITABILITY_CRITICAL_ROE", default=ccfg.get('profitability_critical_roe', -0.25))
        self.cashflow_critical_threshold = self.tm.get_value("THR_CONSTRAINT_CASHFLOW_CRITICAL", default=ccfg.get('cashflow_critical_threshold', -0.20))
        self.growth_stability_threshold = ccfg.get('growth_stability_threshold', 15)
        self.growth_stability_severe_threshold = ccfg.get('growth_stability_severe_threshold', 10)
        self.growth_consistency_low = self.tm.get_value("THR_GROWTH_CONSISTENCY_LOW", default=0.15)

        # PATCH-CFO-03b: read CFO severity thresholds from ThresholdManager
        # to share the SAME values as RiskEngine (single source of truth).
        self.cfo_severe_neg = self.tm.get_value("THR_RISK_CFO_SEVERE_NEG", default=-0.10)
        self.cfo_neg = self.tm.get_value("THR_RISK_CFO_NEG", default=0.0)
        self.cfo_weak = self.tm.get_value("THR_RISK_CFO_WEAK", default=0.05)

        self.risk_level_caps = {
            'critical': 2, 'high': 3, 'medium': 4, 'low': 5,
        }
        self.gate_caps = {
            'conditional': 3, 'weak': 3,
        }

        self.structural_leverage_high = _cfg(
            self.config, 'risk_engine', 'structural_gate', 'leverage_high', default=0.65
        )
        self.structural_icr_tight = _cfg(
            self.config, 'risk_engine', 'structural_gate', 'icr_tight', default=8.0
        )

        self.effect_id_map = {
            "THR_DEBT_ASSET_CONSTRAINT_CRITICAL": "EFF_CONSTRAINT_DEBT_CRITICAL",
            "THR_CONSTRAINT_PROFITABILITY_CRITICAL_ROE": "EFF_CONSTRAINT_PROFITABILITY_CRITICAL_ROE",
            "THR_CONSTRAINT_CASHFLOW_CRITICAL": "EFF_CONSTRAINT_CASHFLOW_CRITICAL",
        }

        self.constraints = {
            'debt_critical': {
                'max_stars': ccfg.get('debt_critical_max_stars', 2),
                'reason': 'بدهی بحرانی',
                'condition': lambda data, mod, flags, derived, class_prob: (
                    get_eligible_value(data, 'debt_to_asset') is not None and
                    core_safe_value(get_eligible_value(data, 'debt_to_asset'), None) is not None and
                    core_safe_value(get_eligible_value(data, 'debt_to_asset'), None) >= self.debt_critical_threshold
                )
            },
            'profitability_critical': {
                'max_stars': ccfg.get('profitability_critical_max_stars', 2),
                'reason': 'سودآوری اسمی بسیار منفی',
                'condition': lambda data, mod, flags, derived, class_prob: (
                    is_field_eligible(data, 'roe') and
                    get_roe_nominal_safe(data) is not None and
                    get_roe_nominal_safe(data) < self.profitability_critical_roe
                )
            },
            'cashflow_critical': {
                'max_stars': ccfg.get('cashflow_critical_max_stars', 2),
                'reason': 'جریان نقد عملیاتی به‌شدت منفی',
                'condition': lambda data, mod, flags, derived, class_prob: (
                    get_eligible_value(data, 'operating_cash_to_revenue') is not None and
                    core_safe_value(get_eligible_value(data, 'operating_cash_to_revenue'), None) is not None and
                    core_safe_value(get_eligible_value(data, 'operating_cash_to_revenue'), None) < self.cashflow_critical_threshold
                )
            },
            'growth_quality_critical': {
                'max_stars': ccfg.get('growth_quality_critical_max_stars', 3),
                'reason': 'کیفیت رشد بسیار پایین (چندعاملی)',
                'condition': lambda data, mod, flags, derived, class_prob: (
                    self._get_growth_stability(data, mod, derived) is not None and
                    self._get_growth_stability(data, mod, derived) < self.growth_stability_threshold and
                    self._get_growth_consistency(data, mod, derived) is not None and
                    self._get_growth_consistency(data, mod, derived) < self.growth_consistency_low
                )
            },
            'growth_stability_severe': {
                'max_stars': ccfg.get('growth_stability_severe_max_stars', 3),
                'reason': 'پایداری رشد به‌شدت پایین',
                'condition': lambda data, mod, flags, derived, class_prob: (
                    self._get_growth_stability(data, mod, derived) is not None and
                    self._get_growth_stability(data, mod, derived) < self.growth_stability_severe_threshold
                )
            },
            'classification_uncertainty': {
                'max_stars': ccfg.get('classification_uncertainty_max_stars', 2),
                'reason': 'عدم اطمینان طبقه‌بندی',
                'condition': lambda data, mod, flags, derived, class_prob: (
                    class_prob is not None and class_prob < self.uncertainty_threshold
                )
            },
        }

        self.constraint_units = {
            'debt_critical': ('ratio', 'debt_to_asset'),
            'profitability_critical': ('ratio', 'roe'),
            'cashflow_critical': ('ratio', 'operating_cash_to_revenue'),
            'growth_quality_critical': ('score_0_100', 'growth_stability'),
            'growth_stability_severe': ('score_0_100', 'growth_stability'),
            'classification_uncertainty': ('probability', 'classification_probability'),
        }

        logger.info("R12.9.0: ConstraintEngine applies risk-level, gate, and leverage/ICR based star caps.")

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

    def _get_growth_stability(self, data, mod_scores, derived):
        if derived is not None and getattr(derived, 'growth_stability', None) is not None:
            return derived.growth_stability
        growth_details = (mod_scores.get('growth', {}) if isinstance(mod_scores, dict) else {}).get('details', {})
        return growth_details.get('quality_details', {}).get('stability')

    def _get_growth_consistency(self, data, mod_scores, derived):
        if derived is not None and getattr(derived, 'growth_consistency', None) is not None:
            return derived.growth_consistency
        growth_details = (mod_scores.get('growth', {}) if isinstance(mod_scores, dict) else {}).get('details', {})
        return growth_details.get('quality_details', {}).get('consistency')

    def _get_actual_threshold(self, name, data, mod_scores, flags, derived, class_prob):
        if name == 'debt_critical':
            val = get_eligible_value(data, 'debt_to_asset')
            val = core_safe_value(val, None)
            threshold = self.debt_critical_threshold
            return val, threshold
        elif name == 'profitability_critical':
            val = get_roe_nominal_safe(data) if is_field_eligible(data, 'roe') else None
            threshold = self.profitability_critical_roe
            return val, threshold
        elif name == 'cashflow_critical':
            val = get_eligible_value(data, 'operating_cash_to_revenue')
            val = core_safe_value(val, None)
            threshold = self.cashflow_critical_threshold
            return val, threshold
        elif name == 'growth_quality_critical':
            val = self._get_growth_stability(data, mod_scores, derived)
            threshold = self.growth_stability_threshold
            return val, threshold
        elif name == 'growth_stability_severe':
            val = self._get_growth_stability(data, mod_scores, derived)
            threshold = self.growth_stability_severe_threshold
            return val, threshold
        elif name == 'classification_uncertainty':
            val = class_prob
            threshold = self.uncertainty_threshold
            return val, threshold
        return None, None

    def _get_unit(self, name):
        return self.constraint_units.get(name, (None, None))

    def _observe_cfo_severity(self, data) -> Optional[Dict[str, Any]]:
        """PATCH-CFO-03b: observe CFO severity using the canonical
        RiskEngine classifier. Audit-only — does not affect any threshold.
        
        Returns None if operating_cash_to_revenue is not available.
        Otherwise returns RiskEngine._classify_cfo_severity's output dict.
        """
        try:
            cfo_raw = get_eligible_value(data, 'operating_cash_to_revenue')
        except Exception:
            return None
        if cfo_raw is None:
            return None
        try:
            return RiskEngine._classify_cfo_severity(
                cfo_raw,
                severe_neg=getattr(self, 'cfo_severe_neg', -0.10),
                neg=getattr(self, 'cfo_neg', 0.0),
                weak=getattr(self, 'cfo_weak', 0.05),
            )
        except Exception:
            return None

    def apply_constraints(self, data, mod_scores, flags, derived=None, valuation_risk=None,
                          classification_probability=None, risk_level=None, gate=None,
                          leverage=None, icr=None):
        """اعمال محدودیت‌ها و برگرداندن سقف ستاره."""
        limits = []
        applied_constraints = []
        constraint_trace = []
        constraint_errors = []

        # --- سقف مبتنی بر سطح ریسک ---
        if risk_level is not None:
            risk_key = str(risk_level).lower()
            risk_cap = self.risk_level_caps.get(risk_key, 5)
            if risk_cap < 5:
                limits.append(risk_cap)
                applied_constraints.append({
                    'name': 'risk_level_cap',
                    'reason': f'سطح ریسک {risk_level} سقف {risk_cap} ستاره را اعمال می‌کند',
                    'max_stars': risk_cap,
                    'actual_value': risk_level,
                    'threshold': risk_key,
                    'unit': 'categorical',
                    'value_type': 'risk_level',
                    'constraint_type': 'risk_cap',
                    'status': 'TRIGGERED',
                })
                constraint_trace.append({
                    'rule_id': 'risk_level_cap',
                    'condition': f'risk_level == {risk_level}',
                    'actual_value': risk_level,
                    'threshold': risk_key,
                    'unit': 'categorical',
                    'value_type': 'risk_level',
                    'condition_met': True,
                    'status': 'TRIGGERED',
                    'action': f'max_stars={risk_cap}',
                    'before': {'stars': 5},
                    'after': {'stars': risk_cap},
                })

        # --- سقف مبتنی بر gate ---
        if gate is not None:
            gate_key = str(gate).lower()
            gate_cap = self.gate_caps.get(gate_key)
            if gate_cap is not None:
                limits.append(gate_cap)
                applied_constraints.append({
                    'name': 'gate_cap',
                    'reason': f'Gate {gate} سقف {gate_cap} ستاره را اعمال می‌کند',
                    'max_stars': gate_cap,
                    'actual_value': gate,
                    'threshold': gate_key,
                    'unit': 'categorical',
                    'value_type': 'gate',
                    'constraint_type': 'gate_cap',
                    'status': 'TRIGGERED',
                })
                constraint_trace.append({
                    'rule_id': 'gate_cap',
                    'condition': f'gate == {gate}',
                    'actual_value': gate,
                    'threshold': gate_key,
                    'unit': 'categorical',
                    'value_type': 'gate',
                    'condition_met': True,
                    'status': 'TRIGGERED',
                    'action': f'max_stars={gate_cap}',
                    'before': {'stars': 5},
                    'after': {'stars': gate_cap},
                })

        # --- سقف اضافی مبتنی بر leverage/ICR ---
        if leverage is not None:
            try:
                lev_val = float(leverage)
            except (TypeError, ValueError):
                lev_val = None
            if lev_val is not None:
                icr_val = None
                if icr is not None:
                    try:
                        icr_val = float(icr)
                    except (TypeError, ValueError):
                        icr_val = None
                if lev_val >= self.structural_leverage_high and icr_val is not None and icr_val < self.structural_icr_tight:
                    structural_cap = 3
                    limits.append(structural_cap)
                    applied_constraints.append({
                        'name': 'leverage_icr_cap',
                        'reason': f'اهرم بالا ({lev_val:.2f}) و ICR پایین ({icr_val:.1f}) → حداکثر {structural_cap} ستاره',
                        'max_stars': structural_cap,
                        'actual_value': {'leverage': lev_val, 'icr': icr_val},
                        'threshold': {'leverage': self.structural_leverage_high, 'icr': self.structural_icr_tight},
                        'unit': 'ratio',
                        'value_type': 'structural',
                        'constraint_type': 'structural_cap',
                        'status': 'TRIGGERED',
                    })
                    constraint_trace.append({
                        'rule_id': 'leverage_icr_cap',
                        'condition': 'leverage >= high AND icr < tight',
                        'actual_value': {'leverage': lev_val, 'icr': icr_val},
                        'threshold': {'leverage': self.structural_leverage_high, 'icr': self.structural_icr_tight},
                        'unit': 'ratio',
                        'value_type': 'structural',
                        'condition_met': True,
                        'status': 'TRIGGERED',
                        'action': f'max_stars={structural_cap}',
                        'before': {'stars': 5},
                        'after': {'stars': structural_cap},
                    })

        critical_constraints_for_safe_fallback = {'debt_critical', 'profitability_critical', 'cashflow_critical'}

        for constraint_name, constraint in self.constraints.items():
            try:
                actual_value, threshold = self._get_actual_threshold(
                    constraint_name, data, mod_scores, flags, derived, classification_probability
                )

                if actual_value is None:
                    condition_met = False
                    status = 'UNKNOWN'
                elif threshold is None:
                    condition_met = False
                    status = 'UNKNOWN'
                else:
                    condition_met = constraint['condition'](data, mod_scores, flags, derived, classification_probability)
                    status = 'TRIGGERED' if condition_met else 'NOT_TRIGGERED'

                unit, value_type = self._get_unit(constraint_name)

                threshold_id = None
                if constraint_name == 'debt_critical':
                    threshold_id = "THR_DEBT_ASSET_CONSTRAINT_CRITICAL"
                elif constraint_name == 'profitability_critical':
                    threshold_id = "THR_CONSTRAINT_PROFITABILITY_CRITICAL_ROE"
                elif constraint_name == 'cashflow_critical':
                    threshold_id = "THR_CONSTRAINT_CASHFLOW_CRITICAL"

                if threshold_id and actual_value is not None:
                    effect_id = self.effect_id_map.get(threshold_id)
                    self._record_threshold(
                        threshold_id=threshold_id,
                        observed_value=actual_value,
                        evaluated=True,
                        triggered=condition_met,
                        effect_executed=condition_met,
                        effect_value=constraint['max_stars'] if condition_met else None,
                        effect_id=effect_id,
                        source_location="engines_part2.py::ConstraintEngine.apply_constraints"
                    )
                    if condition_met:
                        self._record_effect(
                            effect_id=effect_id,
                            observed_magnitude=constraint['max_stars'],
                            applied=True,
                            numeric_impact=None,
                            source_threshold_id=threshold_id,
                            source_location="engines_part2.py::ConstraintEngine.apply_constraints"
                        )

                trace_entry = {
                    'rule_id': constraint_name,
                    'condition': constraint['reason'],
                    'actual_value': actual_value,
                    'threshold': threshold,
                    'unit': unit,
                    'value_type': value_type,
                    'condition_met': condition_met,
                    'status': status,
                    'action': None,
                    'before': {'stars': 5},
                    'after': None,
                }
                # PATCH-CFO-03b: attach CFO severity observation to the
                # cashflow_critical rule. Audit-only, no threshold change.
                if constraint_name == 'cashflow_critical':
                    _cfo_sev = self._observe_cfo_severity(data)
                    if _cfo_sev is not None:
                        trace_entry['cfo_severity_observed'] = _cfo_sev
                        trace_entry['cfo_alignment_note'] = (
                            f"ConstraintEngine threshold={threshold}; "
                            f"RiskEngine severe_neg={self.cfo_severe_neg}; "
                            f"observed_level={_cfo_sev.get('level')}"
                        )
                if condition_met:
                    max_stars = constraint['max_stars']
                    limits.append(max_stars)
                    applied_constraints.append({
                        'name': constraint_name,
                        'reason': constraint['reason'],
                        'max_stars': max_stars,
                        'actual_value': actual_value,
                        'threshold': threshold,
                        'unit': unit,
                        'value_type': value_type,
                        'constraint_type': 'star_cap',
                        'status': 'TRIGGERED',
                    })
                    trace_entry['action'] = f'max_stars={max_stars}'
                    trace_entry['after'] = {'stars': max_stars}
                else:
                    trace_entry['after'] = trace_entry['before']
                    trace_entry['action'] = 'no_action'
                constraint_trace.append(trace_entry)

            except Exception as exc:
                constraint_errors.append({
                    'name': constraint_name,
                    'error': str(exc),
                    'status': 'ERROR'
                })
                logger.error(f"Constraint '{constraint_name}' failed: {exc}", exc_info=True)

                if constraint_name in critical_constraints_for_safe_fallback:
                    actual_value_for_check, threshold_for_check = self._get_actual_threshold(
                        constraint_name, data, mod_scores, flags, derived, classification_probability
                    )
                    if actual_value_for_check is None:
                        trace_entry = {
                            'rule_id': constraint_name,
                            'condition': constraint['reason'],
                            'actual_value': None, 'threshold': None,
                            'unit': None, 'value_type': None,
                            'condition_met': False, 'status': 'UNKNOWN',
                            'action': 'no_action (unknown data)',
                            'before': {'stars': 5}, 'after': {'stars': 5},
                        }
                        constraint_trace.append(trace_entry)
                    else:
                        max_stars = 0
                        limits.append(max_stars)
                        applied_constraints.append({
                            'name': constraint_name,
                            'reason': f"ERROR: {constraint['reason']} (safe fallback)",
                            'max_stars': max_stars,
                            'actual_value': None, 'threshold': None,
                            'unit': None, 'value_type': None,
                            'constraint_type': 'star_cap',
                            'status': 'ERROR_SAFE_FALLBACK',
                        })
                        trace_entry = {
                            'rule_id': constraint_name,
                            'condition': constraint['reason'],
                            'actual_value': None, 'threshold': None,
                            'unit': None, 'value_type': None,
                            'condition_met': True, 'status': 'ERROR_SAFE_FALLBACK',
                            'action': f'max_stars=0 (safe fallback due to error)',
                            'before': {'stars': 5}, 'after': {'stars': 0},
                        }
                        constraint_trace.append(trace_entry)
                else:
                    trace_entry = {
                        'rule_id': constraint_name,
                        'condition': constraint['reason'],
                        'actual_value': None, 'threshold': None,
                        'unit': None, 'value_type': None,
                        'condition_met': False, 'status': 'ERROR_SKIPPED',
                        'action': 'no_action (error)',
                        'before': {'stars': 5}, 'after': {'stars': 5},
                    }
                    constraint_trace.append(trace_entry)

        worst_max_stars = min(limits) if limits else 5

        if self.runtime_collector:
            self.runtime_collector.add_observation(
                category="constraint",
                event="applied",
                details={
                    "max_allowed_stars": worst_max_stars,
                    "reasons": [c['reason'] for c in applied_constraints],
                    "applied_constraints": applied_constraints,
                }
            )

        return {
            'max_stars': worst_max_stars,
            'applied_constraints': list(applied_constraints),
            'constraint_trace': list(constraint_trace),
            'constraint_errors': list(constraint_errors),
        }

# =============================================================================
# RecommendationEngine
# =============================================================================
class RecommendationEngine:
    """موتور توصیه – نسخه ۵۲.۵۳-R12.9.0"""

    FLAG_STAR_CAPS = {
        'payout_high_fcf_negative': ('critical', 2),
        'high_roe_high_debt': ('major', 3),
        'eps_positive_cfo_weak': ('major', 3),
    }

    # app51 (F-185): explicit whitelist of diagnostic-only flags
    # that CAN trigger a star cap. Rationale (app50b audited):
    # `high_roe_high_debt` is diagnostic_only=True to avoid
    # double-counting the debt penalty (already applied to
    # financial_health). However, the economic risk (ROE driven
    # by leverage) justifies a POLICY star cap. Star caps are
    # recommendation ceilings, NOT score mutations, so the
    # diagnostic_only contract for SCORE is preserved.
    #
    # Non-whitelisted diagnostic flags remain skipped by PATCH-A11.
    CAP_APPLIES_TO_DIAGNOSTIC_FLAGS = {
        'high_roe_high_debt': ('major', 3),
    }

    def __init__(self, threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None, **kwargs):
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()

        self.star_thresholds = {
            5: self.tm.get_value("THR_STARS_FIVE"),
            4: self.tm.get_value("THR_STARS_FOUR"),
            3: self.tm.get_value("THR_STARS_THREE"),
            2: self.tm.get_value("THR_STARS_TWO"),
            1: self.tm.get_value("THR_STARS_ONE"),
        }
        logger.info(f"Star thresholds loaded from TM: {self.star_thresholds}")

        # app35: rec_thresholds (recommendation.thresholds config key)
        # was removed as dead code (ISSUE-14). The active path uses
        # classification.star_boundaries. See contract DECISION_TABLE_SCOPE.

        srt = _cfg(self.config, 'recommendation', 'smart_rules', default={})
        self.cfo_severe_neg = self.tm.get_value("THR_RISK_CFO_SEVERE_NEG", default=srt.get('cfo_severe_neg', -0.1))
        self.cfo_neg = self.tm.get_value("THR_RISK_CFO_NEG", default=srt.get('cfo_neg', 0.0))
        self.cfo_weak = self.tm.get_value("THR_RISK_CFO_WEAK", default=srt.get('cfo_weak', 0.05))
        self.payout_critical = self.tm.get_value("THR_PAYOUT_SMART_RULE_CRITICAL", default=srt.get('payout_critical', 1.0))
        self.volume_reliance_critical = self.tm.get_value("THR_GROWTH_VOLUME_RELIANCE_MAJOR", default=srt.get('volume_reliance_critical', 0.10))
        self.divergence_threshold = srt.get('divergence_threshold', 30)
        self.uncertainty_threshold = _cfg(self.config, 'constraints', 'classification_uncertainty_threshold', default=0.25)
        self.uncertainty_max_stars = srt.get('uncertainty_max_stars', 3)

        self.cash_quality_thresholds = {
            'critical': self.tm.get_value("THR_CASH_QUALITY_CRITICAL", default=0.2),
            'high': self.tm.get_value("THR_CASH_QUALITY_HIGH_RISK", default=0.4),
            'weak': self.tm.get_value("THR_CASH_QUALITY_WEAK", default=0.6),
        }
        self.smart_rule_star_caps = srt.get('star_caps', {
            'critical': 2, 'high': 3, 'weak': 4,
        })
        self.smart_rule_health_threshold = srt.get('health_threshold', 50)
        self.smart_rule_profit_threshold = srt.get('profit_threshold', 50)
        self.smart_rule_score_threshold = srt.get('score_threshold', 40)
        self.smart_rule_low_stars = srt.get('low_stars_threshold', 2)

        logger.info("R12.9.0: RecommendationEngine applies flag-driven star caps.")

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

    def _score_to_stars(self, score):
        thresholds = self.star_thresholds
        if score >= thresholds[5]:
            star_count = 5
        elif score >= thresholds[4]:
            star_count = 4
        elif score >= thresholds[3]:
            star_count = 3
        elif score >= thresholds[2]:
            star_count = 2
        elif score >= thresholds[1]:
            star_count = 1
        else:
            star_count = 0

        star_thresholds = {5: "THR_STARS_FIVE", 4: "THR_STARS_FOUR", 3: "THR_STARS_THREE", 2: "THR_STARS_TWO", 1: "THR_STARS_ONE"}
        star_effect_map = {5: "EFF_STARS_5", 4: "EFF_STARS_4", 3: "EFF_STARS_3", 2: "EFF_STARS_2", 1: "EFF_STARS_1"}

        threshold_id = star_thresholds.get(star_count)
        effect_id = star_effect_map.get(star_count)

        if threshold_id and effect_id:
            self._record_threshold(
                threshold_id=threshold_id,
                observed_value=score,
                evaluated=True,
                triggered=True,
                effect_executed=False,
                effect_value=star_count,
                effect_id=effect_id,
                source_location="engines_part2.py::RecommendationEngine._score_to_stars"
            )

        return star_count

    # app35: _score_to_recommendation_label was removed as dead code
    # (ISSUE-14). It read self.rec_thresholds, which is now also gone.
    # The active path is: _score_to_stars -> _stars_to_label.

    def _stars_to_label(self, stars):
        if stars is None:
            return 'unknown'
        if stars >= 5:
            return 'strong_buy'
        elif stars == 4:
            return 'buy'
        elif stars == 3:
            return 'hold'
        elif stars == 2:
            return 'hold_cautious'
        elif stars == 1:
            return 'reduce'
        else:
            return 'sell'

    def generate(self, base_stars: Optional[int], max_allowed_stars: int) -> Dict[str, Any]:
        if base_stars is None:
            final_stars = None
            recommendation_label = 'unknown'
        else:
            final_stars = min(base_stars, max_allowed_stars)
            recommendation_label = self._stars_to_label(final_stars)

        if final_stars is not None:
            self.validate_star_cap(final_stars, max_allowed_stars)

        result = {
            'base_stars': base_stars,
            'max_allowed_stars': max_allowed_stars,
            'final_stars': final_stars,
            'recommendation': recommendation_label,
        }
        return result

    def validate_star_cap(self, final_stars: int, max_allowed_stars: int) -> None:
        if final_stars > max_allowed_stars:
            raise StarCapViolation(
                f"final_stars={final_stars} exceeds max_allowed_stars={max_allowed_stars}"
            )

    def apply_smart_rules(self, data, mod_scores, risk_assessment, classification_label=None,
                          classification_probability=None, derived=None, flags=None,
                          gate=None):
        rules_applied = []
        smart_rule_trace = []
        max_stars_from_rules = 5
        _m3_skipped_flags = []  # M-3: explicit skip telemetry

        cash_quality = derived.canonical_cash_quality if derived is not None else None

        def add_trace(rule_id, condition, actual, threshold, action, before_stars, after_stars, unit=None):
            smart_rule_trace.append({
                'rule_id': rule_id,
                'condition': condition,
                'actual': actual,
                'threshold': threshold,
                'unit': unit,
                'action': action,
                'before': before_stars,
                'after': after_stars,
            })

        if cash_quality is not None:
            if cash_quality < self.cash_quality_thresholds['critical']:
                old_stars = max_stars_from_rules
                max_stars_from_rules = min(max_stars_from_rules, self.smart_rule_star_caps['critical'])
                add_trace('cash_quality_critical', 'cash_quality < critical', cash_quality,
                          self.cash_quality_thresholds['critical'],
                          f'حداکثر {self.smart_rule_star_caps["critical"]} ستاره', old_stars, max_stars_from_rules, unit='ratio')
                rules_applied.append({'rule': 'cash_quality_critical', 'action': f'حداکثر {self.smart_rule_star_caps["critical"]} ستاره',
                                      'reason': f'کیفیت جریان نقد بحرانی ({cash_quality:.2f})'})
            elif cash_quality < self.cash_quality_thresholds['high']:
                old_stars = max_stars_from_rules
                max_stars_from_rules = min(max_stars_from_rules, self.smart_rule_star_caps['high'])
                add_trace('cash_quality_high_risk', 'cash_quality < high', cash_quality,
                          self.cash_quality_thresholds['high'],
                          f'حداکثر {self.smart_rule_star_caps["high"]} ستاره', old_stars, max_stars_from_rules, unit='ratio')
                rules_applied.append({'rule': 'cash_quality_high_risk', 'action': f'حداکثر {self.smart_rule_star_caps["high"]} ستاره',
                                      'reason': f'کیفیت جریان نقد پایین ({cash_quality:.2f})'})
            elif cash_quality < self.cash_quality_thresholds['weak']:
                old_stars = max_stars_from_rules
                max_stars_from_rules = min(max_stars_from_rules, self.smart_rule_star_caps['weak'])
                add_trace('cash_quality_weak', 'cash_quality < weak', cash_quality,
                          self.cash_quality_thresholds['weak'],
                          f'حداکثر {self.smart_rule_star_caps["weak"]} ستاره', old_stars, max_stars_from_rules, unit='ratio')
                rules_applied.append({'rule': 'cash_quality_weak', 'action': f'حداکثر {self.smart_rule_star_caps["weak"]} ستاره',
                                      'reason': f'کیفیت جریان نقد ضعیف ({cash_quality:.2f})'})
        else:
            cfo_rev = get_eligible_value(data, 'operating_cash_to_revenue')
            if cfo_rev is not None:
                cfo_rev = core_safe_value(cfo_rev, None)
                if cfo_rev is not None:
                    if cfo_rev < self.cfo_severe_neg:
                        old_stars = max_stars_from_rules
                        max_stars_from_rules = min(max_stars_from_rules, self.smart_rule_star_caps['critical'])
                        add_trace('cash_flow_critical', 'cfo_revenue < severe_neg', cfo_rev, self.cfo_severe_neg,
                                  f'حداکثر {self.smart_rule_star_caps["critical"]} ستاره', old_stars, max_stars_from_rules, unit='ratio')
                        rules_applied.append({'rule': 'cash_flow_critical', 'action': f'حداکثر {self.smart_rule_star_caps["critical"]} ستاره',
                                              'reason': f'جریان نقد عملیاتی به‌شدت منفی ({cfo_rev*100:.0f}٪ درآمد)'})
                    elif cfo_rev < self.cfo_neg:
                        old_stars = max_stars_from_rules
                        max_stars_from_rules = min(max_stars_from_rules, self.smart_rule_star_caps['high'])
                        add_trace('cash_flow_negative', 'cfo_revenue < 0', cfo_rev, 0,
                                  f'حداکثر {self.smart_rule_star_caps["high"]} ستاره', old_stars, max_stars_from_rules, unit='ratio')
                        rules_applied.append({'rule': 'cash_flow_negative', 'action': f'حداکثر {self.smart_rule_star_caps["high"]} ستاره',
                                              'reason': f'جریان نقد عملیاتی منفی ({cfo_rev*100:.0f}٪ درآمد)'})
                    elif cfo_rev < self.cfo_weak:
                        old_stars = max_stars_from_rules
                        max_stars_from_rules = min(max_stars_from_rules, self.smart_rule_star_caps['weak'])
                        add_trace('cash_flow_weak', 'cfo_revenue < weak', cfo_rev, self.cfo_weak,
                                  f'حداکثر {self.smart_rule_star_caps["weak"]} ستاره', old_stars, max_stars_from_rules, unit='ratio')
                        rules_applied.append({'rule': 'cash_flow_weak', 'action': f'حداکثر {self.smart_rule_star_caps["weak"]} ستاره',
                                              'reason': f'جریان نقد عملیاتی ضعیف ({cfo_rev*100:.0f}٪ درآمد)'})

        payout = get_eligible_value(data, 'payout_ratio')
        payout_triggered = payout is not None and payout > self.payout_critical
        self._record_threshold("THR_PAYOUT_SMART_RULE_CRITICAL", observed_value=payout, evaluated=payout is not None,
                               triggered=payout_triggered, effect_executed=payout_triggered,
                               effect_value=3 if payout_triggered else None,
                               effect_id="EFF_SMART_RULE_PAYOUT_CRITICAL",
                               source_location="engines_part2.py::RecommendationEngine.apply_smart_rules")
        if payout_triggered:
            old_stars = max_stars_from_rules
            max_stars_from_rules = min(max_stars_from_rules, 3)
            add_trace('dividend_exceeds_earnings', 'payout > critical', payout, self.payout_critical,
                      'حداکثر ۳ ستاره', old_stars, max_stars_from_rules, unit='ratio')
            rules_applied.append({'rule': 'dividend_exceeds_earnings', 'action': 'حداکثر ۳ ستاره',
                                  'reason': f'تقسیم سود ({payout*100:.0f}٪) بیش از سود خالص دوره است'})
            self._record_effect(effect_id="EFF_SMART_RULE_PAYOUT_CRITICAL", observed_magnitude=3, applied=True,
                                numeric_impact=None, source_threshold_id="THR_PAYOUT_SMART_RULE_CRITICAL",
                                source_location="engines_part2.py::RecommendationEngine.apply_smart_rules")

        if classification_probability is not None and classification_probability < self.uncertainty_threshold:
            old_stars = max_stars_from_rules
            max_stars_from_rules = min(max_stars_from_rules, self.uncertainty_max_stars)
            add_trace('classification_uncertainty', 'probability < threshold', classification_probability,
                      self.uncertainty_threshold, f'حداکثر {self.uncertainty_max_stars} ستاره',
                      old_stars, max_stars_from_rules, unit='probability')
            rules_applied.append({'rule': 'classification_uncertainty', 'action': f'حداکثر {self.uncertainty_max_stars} ستاره',
                                  'reason': f'عدم اطمینان طبقه‌بندی (probability={classification_probability:.2f})'})

        growth_details = mod_scores.get('growth', {}).get('details', {}) if isinstance(mod_scores, dict) else {}
        quality = growth_details.get('quality_details', {}) if isinstance(growth_details, dict) else {}
        volume_reliance = quality.get('volume_reliance')

        if volume_reliance is not None and volume_reliance < self.volume_reliance_critical:
            old_stars = max_stars_from_rules
            max_stars_from_rules = min(max_stars_from_rules, 3)
            add_trace('growth_quality_critical', 'volume_reliance < critical', volume_reliance,
                      self.volume_reliance_critical, 'حداکثر ۳ ستاره', old_stars, max_stars_from_rules, unit='percentage')
            rules_applied.append({'rule': 'growth_quality_critical', 'action': 'حداکثر ۳ ستاره',
                                  'reason': f'رشد فاقد پشتوانه حجمی ({volume_reliance:.0%} اتکا به حجم)'})

        divergence = _compute_divergence(mod_scores)
        if divergence is not None and divergence > self.divergence_threshold and max_stars_from_rules > 3:
            old_stars = max_stars_from_rules
            max_stars_from_rules = 3
            add_trace('momentum_divergence', 'divergence > threshold', divergence,
                      self.divergence_threshold, 'حداکثر ۳ ستاره', old_stars, max_stars_from_rules, unit='score')
            rules_applied.append({'rule': 'momentum_divergence', 'action': 'حداکثر ۳ ستاره',
                                  'reason': f'واگرایی شدید مومنتوم-ارزش‌گذاری ({divergence:.0f})'})

        valuation_risk = risk_assessment.get('valuation_risk', {}) if isinstance(risk_assessment, dict) else {}
        if isinstance(valuation_risk, dict) and valuation_risk.get('level') == 'high' and max_stars_from_rules > 4:
            old_stars = max_stars_from_rules
            max_stars_from_rules = 4
            add_trace('valuation_expensive', 'valuation_risk.level == high', valuation_risk.get('level'),
                      'high', 'حداکثر ۴ ستاره', old_stars, max_stars_from_rules, unit='categorical')
            rules_applied.append({'rule': 'valuation_expensive', 'action': 'حداکثر ۴ ستاره',
                                  'reason': 'ارزش‌گذاری بسیار گران'})

        if classification_label:
            if classification_label in ['Distressed', 'Risk']:
                old_stars = max_stars_from_rules
                max_stars_from_rules = min(max_stars_from_rules, 1)
                add_trace('classification_risk_constraint', 'label in [Distressed, Risk]', classification_label,
                          None, 'حداکثر ۱ ستاره', old_stars, max_stars_from_rules, unit='categorical')
                rules_applied.append({'rule': 'classification_risk_constraint', 'action': 'حداکثر ۱ ستاره',
                                      'reason': f'طبقه‌بندی {classification_label}'})
            elif classification_label in ['Neutral', 'Hold'] and max_stars_from_rules > 2:
                prof = mod_scores.get('profitability', {}).get('score') if isinstance(mod_scores, dict) else None
                health = mod_scores.get('financial_health', {}).get('score') if isinstance(mod_scores, dict) else None
                if (health is not None and prof is not None) and (health < self.smart_rule_health_threshold or prof < self.smart_rule_profit_threshold):
                    old_stars = max_stars_from_rules
                    max_stars_from_rules = min(max_stars_from_rules, 2)
                    add_trace('classification_moderate', 'label Neutral/Hold and (health<50 or prof<50)',
                              f'health={health}, prof={prof}', None, 'حداکثر ۲ ستاره',
                              old_stars, max_stars_from_rules, unit='categorical')
                    rules_applied.append({'rule': 'classification_moderate', 'action': 'حداکثر ۲ ستاره',
                                          'reason': f'طبقه‌بندی {classification_label} با ریسک بالا'})

        if flags:
            for flag in flags:
                if isinstance(flag, dict):
                    flag_id = flag.get('flag_id') or flag.get('flag') or flag.get('name')
                    severity = flag.get('severity')
                    reason = flag.get('reason', '')
                    diagnostic_only = bool(flag.get('diagnostic_only', False))
                else:
                    flag_id = getattr(flag, 'flag_id', None) or getattr(flag, 'flag', None) or getattr(flag, 'name', None)
                    severity = getattr(flag, 'severity', None)
                    reason = getattr(flag, 'reason', '')
                    diagnostic_only = bool(getattr(flag, 'diagnostic_only', False))

                if not flag_id:
                    continue

                # app51 (F-185): whitelisted diagnostic flags CAN
                # trigger a star cap. Rationale (see the
                # CAP_APPLIES_TO_DIAGNOSTIC_FLAGS doc above):
                # `high_roe_high_debt` is diagnostic to avoid score
                # double-counting, but its economic risk warrants
                # a POLICY star cap. Star caps are ceilings on
                # recommendation, not score mutations.
                #
                # Non-whitelisted diagnostic flags remain skipped
                # (PATCH-A11 preserved).
                if diagnostic_only:
                    _whitelist_info = self.CAP_APPLIES_TO_DIAGNOSTIC_FLAGS.get(str(flag_id))
                    if _whitelist_info is None:
                        logger.debug(
                            "PATCH-A11: skipped diagnostic_only flag %s in "
                            "FLAG_STAR_CAPS (no numeric effect permitted)",
                            flag_id,
                        )
                        _m3_skipped_flags.append({
                            'flag_id': str(flag_id),
                            'reason': 'diagnostic_only_skip',
                            'was_in_FLAG_STAR_CAPS': str(flag_id) in self.FLAG_STAR_CAPS,
                            'potential_cap': (self.FLAG_STAR_CAPS.get(str(flag_id))
                                              or (None, None))[1],
                        })
                        continue
                    cap_info = _whitelist_info
                else:
                    cap_info = self.FLAG_STAR_CAPS.get(str(flag_id))
                    if cap_info is None:
                        continue

                expected_severity, cap = cap_info
                if severity is not None and str(severity).lower() != expected_severity:
                    sev_rank = {'info': 0, 'minor': 1, 'moderate': 1, 'major': 2, 'critical': 3}
                    if sev_rank.get(str(severity).lower(), 0) < sev_rank.get(expected_severity, 0):
                        continue

                old_stars = max_stars_from_rules
                max_stars_from_rules = min(max_stars_from_rules, cap)
                if max_stars_from_rules < old_stars:
                    add_trace(
                        f'flag_{flag_id}',
                        f'severity={expected_severity}',
                        flag_id, None,
                        f'حداکثر {cap} ستاره',
                        old_stars, max_stars_from_rules,
                        unit='categorical'
                    )
                    rules_applied.append({
                        'rule': f'flag_{flag_id}',
                        'action': f'حداکثر {cap} ستاره',
                        'reason': reason or f'پرچم {flag_id} (severity={expected_severity})',
                    })

        # P0-1 FIX: Apply gate cap to max_stars_from_rules
        # Full audit trail: gate_cap rule appears in rules_applied
        # and smart_rule_trace; flows to decision_constraints.
        if gate is not None:
            _gate_key = str(gate).lower()
            _gate_cap = {'conditional': 3, 'weak': 3, 'no_verdict': 0}.get(_gate_key)
            if _gate_cap is not None:
                _old_max = max_stars_from_rules
                max_stars_from_rules = min(max_stars_from_rules, _gate_cap)
                if max_stars_from_rules < _old_max:
                    add_trace(
                        'gate_cap',
                        'gate == ' + str(gate),
                        gate,
                        _gate_cap,
                        'حداکثر ' + str(_gate_cap) + ' ستاره',
                        _old_max,
                        max_stars_from_rules,
                        unit='categorical',
                    )
                    rules_applied.append({
                        'rule': 'gate_cap',
                        'action': 'حداکثر ' + str(_gate_cap) + ' ستاره',
                        'reason': 'Gate ' + str(gate) + ' سقف ' + str(_gate_cap) + ' ستاره را اعمال می‌کند',
                    })

        return {
            'rules_applied': rules_applied,
            'max_stars': max_stars_from_rules,
            'smart_rule_trace': smart_rule_trace,
            # M-3 FIX: explicit record of diagnostic-only flags that were
            # skipped per Decision-2=B. Consumers see WHY a flag in
            # FLAG_STAR_CAPS was not applied, instead of silent skip.
            'skipped_flags': _m3_skipped_flags,
        }

# =============================================================================
# SummaryGenerator
# =============================================================================
# UNUSED -- see O-42 in FIS_INVESTIGATION_LOG.md
class SummaryGenerator:
    """تولید خلاصه – نسخه ۵۲.۵۳-R12.9.0"""

    def __init__(self, **kwargs):
        self.config = ConfigManager.get_instance()
        self.strength_thresholds = _cfg(self.config, 'summary', 'strength_thresholds', default={
            'roe_high_with_low_debt': 0.3,
            'debt_low_for_roe': 0.5,
            'roe_good': 0.2,
            'roa_high': 0.15,
            'cfo_strong': 0.15,
            'net_margin_high': 0.25,
            'debt_low': 0.3,
            'growth_high': 65,
            'valuation_high': 70,
        })

    def generate(self, module_details, critical_flags, data, final_score,
                 derived, classification, module_scores, recommendation=None):
        risk_assessment = getattr(data, '_risk_assessment', {})
        if recommendation is None:
            recommendation = {
                'final_stars': None,
                'recommendation': 'unknown',
                'limiting_factors': {},
            }
        flags = critical_flags if isinstance(critical_flags, list) else []

        return self.generate_summary(
            data=data,
            mod_scores=module_scores,
            classification=classification,
            risk_assessment=risk_assessment,
            recommendation=recommendation,
            flags=flags,
            confidence=None,
            conviction=None,
        ), ""

    def generate_summary(self, data, mod_scores, classification, risk_assessment,
                        recommendation, flags, confidence, conviction):
        summary_parts = []

        best_label = classification.best_label if hasattr(classification, 'best_label') else classification
        stars = recommendation.get('final_stars')
        if stars is not None:
            summary_parts.append(f"توصیه: {recommendation.get('recommendation', 'نامشخص')} ({'★' * stars}{'✕' * (5 - stars)})")
        else:
            summary_parts.append("توصیه: نامشخص")
        summary_parts.append(f"دسته تحلیلی: {best_label}")

        if isinstance(mod_scores, dict):
            score_items = []
            for module, data_mod in mod_scores.items():
                if isinstance(data_mod, dict):
                    score = data_mod.get('score')
                elif isinstance(data_mod, (int, float)):
                    score = data_mod
                else:
                    score = None
                if score is not None:
                    score_items.append(f"{module}: {score:.0f}")
                else:
                    score_items.append(f"{module}: نامشخص")
            if score_items:
                summary_parts.append("امتیازات: " + " | ".join(score_items))

        overall = risk_assessment.get('overall_decision_risk') if isinstance(risk_assessment, dict) else None
        if isinstance(overall, dict):
            overall_level = overall.get('level', 'Unknown')
            overall_score = overall.get('score')
        else:
            overall_level = risk_assessment.get('risk_level', 'Unknown') if isinstance(risk_assessment, dict) else 'Unknown'
            overall_score = risk_assessment.get('absolute_risk') if isinstance(risk_assessment, dict) else None

        if overall_score is not None:
            summary_parts.append(f"ریسک تصمیم (overall): {overall_level} ({overall_score:.0f}/100)")
        else:
            summary_parts.append(f"ریسک تصمیم (overall): {overall_level}")

        risk_components = risk_assessment.get('risk_components', []) if isinstance(risk_assessment, dict) else []
        if isinstance(risk_components, list):
            for rec in risk_components:
                if isinstance(rec, RiskComponentRecord):
                    comp_data = rec.metadata
                    if comp_data.get('level') in ['critical', 'high'] and not comp_data.get('diagnostic_only'):
                        summary_parts.append(f"⚠️ {comp_data.get('reason', '')}")
                elif isinstance(rec, dict):
                    meta = rec.get('metadata', {}) if isinstance(rec, dict) else {}
                    if isinstance(meta, dict) and meta.get('level') in ['critical', 'high'] and not meta.get('diagnostic_only'):
                        summary_parts.append(f"⚠️ {meta.get('reason', '')}")
        elif isinstance(risk_components, dict):
            for comp_name, comp_data in risk_components.items():
                if isinstance(comp_data, dict) and comp_data.get('level') in ['critical', 'high'] and not comp_data.get('diagnostic_only'):
                    summary_parts.append(f"⚠️ {comp_data.get('reason', '')}")

        valuation_risk = risk_assessment.get('valuation_risk', {}) if isinstance(risk_assessment, dict) else {}
        if isinstance(valuation_risk, dict) and valuation_risk.get('level') == 'high':
            summary_parts.append(f"📊 هشدار ارزش‌گذاری: {' | '.join(valuation_risk.get('reasons', []))}")

        critical_flags = [f for f in flags if hasattr(f, 'severity') and f.severity == 'critical']
        if critical_flags:
            summary_parts.append("🚩 هشدارهای بحرانی:")
            for flag in critical_flags[:3]:
                flag_reason = getattr(flag, 'reason', '')
                flag_name = getattr(flag, 'flag', getattr(flag, 'flag_id', ''))
                summary_parts.append(f"   • {flag_name}: {flag_reason}")

        interaction_weakness = []
        for f in flags:
            if hasattr(f, 'severity') and f.severity in ('critical', 'major'):
                flag_name = getattr(f, 'flag', getattr(f, 'flag_id', ''))
                flag_reason = getattr(f, 'reason', '')
                interaction_weakness.append(f"{flag_name}: {flag_reason}")
        if interaction_weakness:
            summary_parts.append("⚠️ ضعف‌های شناسایی‌شده:")
            for w in interaction_weakness[:3]:
                summary_parts.append(f"   • {w}")

        strengths = self._identify_strengths(data, mod_scores)
        if strengths:
            summary_parts.append("✅ نقاط قوت:")
            for strength in strengths[:3]:
                summary_parts.append(f"   • {strength}")

        if confidence is not None:
            conf_score = confidence.score if hasattr(confidence, 'score') else confidence
            summary_parts.append(f"اطمینان: {conf_score:.0f}٪")
        if conviction is not None:
            summary_parts.append(f"باور: {conviction:.0f}٪")

        limiting = recommendation.get('limiting_factors', {})
        if any(limiting.values()):
            limit_reasons = []
            if limiting.get('smart_rules'): limit_reasons.append('قوانین هوشمند')
            if limiting.get('constraints'): limit_reasons.append('محدودیت‌های بنیادی')
            if limiting.get('flags'): limit_reasons.append('پرچم‌های ریسک')
            if limiting.get('no_verdict'): limit_reasons.append('عدم قطعیت (NO_VERDICT)')
            if limiting.get('gate_conditional'): limit_reasons.append('gate شرطی')
            summary_parts.append(f"🔒 ستاره‌ها توسط: {' | '.join(limit_reasons)} محدود شده‌اند")

        if hasattr(classification, 'conflicts') and classification.conflicts:
            summary_parts.append("⚠️ تضادهای شناسایی شده:")
            for conflict in classification.conflicts[:2]:
                summary_parts.append(f"   • {conflict}")

        return "\n".join(summary_parts)

    def _identify_strengths(self, data, mod_scores):
        strengths = []
        th = self.strength_thresholds

        def get_score(module_name):
            val = mod_scores.get(module_name)
            if isinstance(val, dict):
                return val.get('score')
            return val if isinstance(val, (int, float)) else None

        roe = core_safe_value(get_eligible_value(data, 'roe'), None)
        roa = core_safe_value(get_eligible_value(data, 'roa'), None)
        da = core_safe_value(get_eligible_value(data, 'debt_to_asset'), None)
        cfo_rev = core_safe_value(get_eligible_value(data, 'operating_cash_to_revenue'), None)
        net_margin_val = (core_safe_value(get_eligible_value(data, 'net_margin_ttm'), None)
                          if get_eligible_value(data, 'net_margin_ttm') is not None
                          else core_safe_value(get_eligible_value(data, 'net_margin_q'), None))
        growth = get_score('growth')
        val = get_score('valuation')

        if roe is not None:
            if roe > th['roe_high_with_low_debt'] and da is not None and da < th['debt_low_for_roe']:
                strengths.append(f"سودآوری بالا (ROE={roe*100:.0f}٪) با اهرم کنترل‌شده")
            elif roe > th['roe_good']:
                strengths.append(f"سودآوری مناسب (ROE={roe*100:.0f}٪)")

        if roa is not None and roa > th['roa_high']:
            strengths.append(f"بازده دارایی بالا (ROA={roa*100:.0f}٪)")

        if cfo_rev is not None and cfo_rev > th['cfo_strong']:
            strengths.append(f"جریان نقد عملیاتی قوی ({cfo_rev*100:.0f}٪ درآمد)")

        if net_margin_val is not None and net_margin_val > th['net_margin_high']:
            strengths.append(f"حاشیه سود بالا ({net_margin_val*100:.0f}٪)")

        if da is not None and da < th['debt_low']:
            strengths.append(f"ساختار سرمایه محافظه‌کارانه (بدهی {da*100:.0f}٪)")

        if growth is not None and growth > th['growth_high']:
            strengths.append("امتیاز رشد بالا")

        if val is not None and val > th['valuation_high']:
            strengths.append("امتیاز ارزش‌گذاری بالا")

        return strengths
