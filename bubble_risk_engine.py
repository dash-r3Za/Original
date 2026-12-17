# bubble_risk_engine.py (v1.5.2 – Fix Effect ID for Flag Observation)
"""
Bubble Risk Engine – نسخه ۱.۵.۲

اصلاحات این نسخه:
- P2-BRE-003: تغییر effect_id از EFF_BUBBLE_RISK_FLAG به EFF_BUBBLE_RISK_HIGH (ثبت Effect ساختاریافته)
- حفظ تمام قابلیت‌های v1.5.1
"""


# ✅ F‑26: نسخه خود این فایل برای build_module_versions()
MODULE_VERSION = "v1.5.2"
import math
import logging
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List

from core_base import ConfigManager, NormalizedStockData, is_field_eligible, get_eligible_value
from threshold_manager import ThresholdManager
from utils import safe_value
from runtime_evidence_collector import get_runtime_collector

logger = logging.getLogger(__name__)


@dataclass
class BubbleRiskOutput:
    bubble_level: str = "NORMAL"
    bubble_score: float = 0.0
    valuation_premium_score: Optional[float] = None
    momentum_excess_score: Optional[float] = None
    growth_valuation_mismatch_score: Optional[float] = None
    coverage: float = 0.0
    flags: List[str] = field(default_factory=list)
    trace: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "bubble_level": self.bubble_level,
            "bubble_score": round(self.bubble_score, 2),
            "valuation_premium_score": round(self.valuation_premium_score, 2) if self.valuation_premium_score is not None else None,
            "momentum_excess_score": round(self.momentum_excess_score, 2) if self.momentum_excess_score is not None else None,
            "growth_valuation_mismatch_score": round(self.growth_valuation_mismatch_score, 2) if self.growth_valuation_mismatch_score is not None else None,
            "coverage": round(self.coverage, 2),
            "flags": self.flags,
            "trace": self.trace,
        }


class BubbleRiskEngine:
    """
    تشخیص ریسک حباب با ترکیب چند سیگنال.
    """

    def __init__(self, threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()

        # آستانه‌ها از ThresholdManager
        self.pe_risk_high = self.tm.get_value("THR_PE_RISK_HIGH", default=15.0)
        self.pe_risk_very_high = self.tm.get_value("THR_PE_RISK_VERY_HIGH", default=30.0)
        self.val_pe_extreme = self.tm.get_value("THR_VAL_PE_EXTREME", default=40.0)

        # پارامترهای مومنتوم و رشد از Config
        self.momentum_high = self.config.get('bubble_risk', 'momentum_high', default=0.60)
        self.momentum_extreme = self.config.get('bubble_risk', 'momentum_extreme', default=1.00)
        self.growth_valuation_mismatch_threshold = self.config.get(
            'bubble_risk', 'growth_valuation_mismatch_threshold', default=0.50
        )

        self.momentum_extreme_cap = self.config.get(
            'bubble_risk', 'momentum_extreme_cap', default=80.0
        )
        self.mismatch_growth_weak = self.config.get(
            'bubble_risk', 'mismatch_growth_weak', default=0.10
        )
        self.mismatch_growth_moderate = self.config.get(
            'bubble_risk', 'mismatch_growth_moderate', default=0.20
        )
        self.mismatch_growth_strong = self.config.get(
            'bubble_risk', 'mismatch_growth_strong', default=0.30
        )

        # وزن‌های ترکیب از Config
        self.weights = self.config.get('bubble_risk', 'weights', default={
            'valuation_premium': 0.40,
            'momentum_excess': 0.30,
            'growth_valuation_mismatch': 0.30,
        })
        self._validate_weights(self.weights)

        # آستانه‌های سطح امتیاز از Config
        self.level_thresholds = self.config.get('bubble_risk', 'level_thresholds', default={
            'extreme': 75,
            'high': 55,
            'elevated': 35,
        })

        # ✅ P2-BRE-002: هماهنگ‌سازی آستانه HIGH با ThresholdManager
        tm_high = self.tm.get_value("THR_BUBBLE_RISK_HIGH", default=None)
        if tm_high is not None:
            if self.level_thresholds.get('high') != tm_high:
                logger.warning(
                    "Config bubble_risk.level_thresholds.high (%s) differs from THR_BUBBLE_RISK_HIGH (%s). Using TM value.",
                    self.level_thresholds.get('high'),
                    tm_high
                )
            self.level_thresholds['high'] = tm_high

        # آستانه‌های PB/PS/EV/EBIT از Config
        self.pb_thresholds = self.config.get('bubble_risk', 'pb_thresholds', default={
            'extreme': 5.0,
            'high': 3.5,
            'elevated': 2.5,
        })
        self.ps_thresholds = self.config.get('bubble_risk', 'ps_thresholds', default={
            'extreme': 10.0,
            'high': 6.0,
            'elevated': 3.0,
        })
        self.ev_ebit_thresholds = self.config.get('bubble_risk', 'ev_ebit_thresholds', default={
            'extreme': 100.0,
            'high': 50.0,
            'elevated': 15.0,
        })

        # Score Map از Config
        self.score_map = self.config.get('bubble_risk', 'score_map', default={
            'valuation': {
                'extreme': 100.0,
                'high': 75.0,
                'elevated': 50.0,
                'normal': 25.0,
            },
            'momentum': {
                'extreme': 100.0,
                'high': 60.0,
                'normal': 20.0,
            },
            'mismatch': {
                'pe_high_growth_weak': 100.0,
                'pe_high_growth_moderate': 75.0,
                'pe_very_high_growth_strong': 80.0,
                'default': 25.0,
            }
        })

    def _validate_weights(self, weights: Dict[str, float]) -> None:
        required_keys = {'valuation_premium', 'momentum_excess', 'growth_valuation_mismatch'}
        if set(weights.keys()) != required_keys:
            raise ValueError(
                f"Bubble risk weights must contain exactly {sorted(required_keys)}, got {sorted(weights.keys())}"
            )
        total = sum(weights.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"Bubble risk weights sum to {total}, expected 1.0")

    def _safe_val(self, val, default=None):
        return safe_value(val, default)

    def _level_from_score(self, score: float) -> str:
        if score >= self.level_thresholds['extreme']:
            return "EXTREME"
        elif score >= self.level_thresholds['high']:
            return "HIGH"
        elif score >= self.level_thresholds['elevated']:
            return "ELEVATED"
        else:
            return "NORMAL"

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

    def compute(self, data: NormalizedStockData, derived=None) -> BubbleRiskOutput:
        """
        محاسبه ریسک حباب.

        Args:
            data: NormalizedStockData
            derived: DerivedMetrics (اختیاری)

        Returns:
            BubbleRiskOutput
        """
        out = BubbleRiskOutput()
        trace = {}

        # استفاده از Eligibility برای خواندن فیلدها
        pe = self._safe_val(get_eligible_value(data, 'pe'), None)
        pb = self._safe_val(get_eligible_value(data, 'pb'), None)
        ps = self._safe_val(get_eligible_value(data, 'ps_ratio'), None)
        ev_ebit = self._safe_val(get_eligible_value(data, 'ev_ebit'), None)
        mom_12m = self._safe_val(get_eligible_value(data, 'momentum_12m'), None)
        mom_6m = self._safe_val(get_eligible_value(data, 'momentum_6m'), None)
        growth_3m = self._safe_val(get_eligible_value(data, 'revenue_growth_3m'), None)

        valuation_signals = []
        flags = []

        valuation_scores = self.score_map['valuation']

        if pe is not None:
            if pe > self.val_pe_extreme:
                pe_score = valuation_scores['extreme']
            elif pe > self.pe_risk_very_high:
                pe_score = valuation_scores['high']
            elif pe > self.pe_risk_high:
                pe_score = valuation_scores['elevated']
            else:
                pe_score = valuation_scores['normal']
            valuation_signals.append(pe_score)
            trace['pe_signal'] = {'pe': pe, 'score': pe_score}

        if pb is not None:
            if pb > self.pb_thresholds['extreme']:
                pb_score = valuation_scores['extreme']
            elif pb > self.pb_thresholds['high']:
                pb_score = valuation_scores['high']
            elif pb > self.pb_thresholds['elevated']:
                pb_score = valuation_scores['elevated']
            else:
                pb_score = valuation_scores['normal']
            valuation_signals.append(pb_score)
            trace['pb_signal'] = {'pb': pb, 'score': pb_score}

        if ps is not None:
            if ps > self.ps_thresholds['extreme']:
                ps_score = valuation_scores['extreme']
            elif ps > self.ps_thresholds['high']:
                ps_score = valuation_scores['high']
            elif ps > self.ps_thresholds['elevated']:
                ps_score = valuation_scores['elevated']
            else:
                ps_score = valuation_scores['normal']
            valuation_signals.append(ps_score)
            trace['ps_signal'] = {'ps': ps, 'score': ps_score}

        if ev_ebit is not None:
            if ev_ebit > self.ev_ebit_thresholds['extreme']:
                ev_score = valuation_scores['extreme']
            elif ev_ebit > self.ev_ebit_thresholds['high']:
                ev_score = valuation_scores['high']
            elif ev_ebit > self.ev_ebit_thresholds['elevated']:
                ev_score = valuation_scores['elevated']
            else:
                ev_score = valuation_scores['normal']
            valuation_signals.append(ev_score)
            trace['ev_ebit_signal'] = {'ev_ebit': ev_ebit, 'score': ev_score}

        if valuation_signals:
            out.valuation_premium_score = sum(valuation_signals) / len(valuation_signals)
        else:
            out.valuation_premium_score = None

        # --- سیگنال مومنتوم ---
        momentum_scores = self.score_map['momentum']
        momentum_score = None
        if mom_12m is not None:
            if mom_12m > self.momentum_extreme:
                momentum_score = momentum_scores['extreme']
            elif mom_12m > self.momentum_high:
                momentum_score = momentum_scores['high']
            else:
                momentum_score = momentum_scores['normal']

        # FIX-06 (audit-2026-09-30): symmetric cap on max(mom_6m, mom_12m).
        # Previously cap only fired for mom_6m extreme; mom_12m (the primary
        # momentum signal) was ignored, allowing the cap to be bypassed.
        _max_mom = max(
            (v for v in (mom_6m, mom_12m) if v is not None),
            default=None,
        )
        if _max_mom is not None and _max_mom > self.momentum_extreme and momentum_score is not None:
            momentum_score = min(momentum_score, self.momentum_extreme_cap)
            trace['momentum_cap_applied'] = {
                'trigger_value': _max_mom,
                'cap': self.momentum_extreme_cap,
                'source': 'mom_6m' if mom_6m == _max_mom else 'mom_12m',
            }

        out.momentum_excess_score = momentum_score
        trace['momentum_signal'] = {
            'momentum_12m': mom_12m,
            'momentum_6m': mom_6m,
            'score': momentum_score
        }

        # --- سیگنال عدم تطابق رشد و ارزش‌گذاری ---
        mismatch_scores = self.score_map['mismatch']
        mismatch_score = None
        if pe is not None and growth_3m is not None:
            if pe > self.pe_risk_high and growth_3m < self.mismatch_growth_weak:
                mismatch_score = mismatch_scores['pe_high_growth_weak']
            elif pe > self.pe_risk_high and growth_3m < self.mismatch_growth_moderate:
                mismatch_score = mismatch_scores['pe_high_growth_moderate']
            elif pe > self.pe_risk_very_high and growth_3m < self.mismatch_growth_strong:
                mismatch_score = mismatch_scores['pe_very_high_growth_strong']
            else:
                mismatch_score = mismatch_scores['default']

        out.growth_valuation_mismatch_score = mismatch_score
        trace['growth_valuation_mismatch_signal'] = {
            'pe': pe,
            'growth_3m': growth_3m,
            'score': mismatch_score
        }

        # --- ترکیب نهایی با Coverage ---
        available_scores = []
        available_weights = []
        w = self.weights

        if out.valuation_premium_score is not None:
            available_scores.append(out.valuation_premium_score)
            available_weights.append(w['valuation_premium'])
        if out.momentum_excess_score is not None:
            available_scores.append(out.momentum_excess_score)
            available_weights.append(w['momentum_excess'])
        if out.growth_valuation_mismatch_score is not None:
            available_scores.append(out.growth_valuation_mismatch_score)
            available_weights.append(w['growth_valuation_mismatch'])

        total_available_weight = sum(available_weights)
        out.coverage = total_available_weight / sum(w.values()) if sum(w.values()) > 0 else 0.0

        if available_scores and total_available_weight > 0:
            bubble_score = sum(s * weight for s, weight in zip(available_scores, available_weights)) / total_available_weight
        else:
            bubble_score = 0.0

        out.bubble_score = max(0.0, min(100.0, bubble_score))
        out.bubble_level = self._level_from_score(out.bubble_score)

        # F-BRE-003: افزودن flags
        if out.bubble_level in ("HIGH", "EXTREME"):
            flags.append(
                f"حباب قیمتی سطح {out.bubble_level} (score={out.bubble_score:.1f})"
            )

        # F-BRE-005: آستانه از ThresholdManager
        bubble_threshold = self.tm.get_value("THR_BUBBLE_RISK_HIGH", default=55.0)
        is_high_risk = out.bubble_score >= bubble_threshold
        if self.runtime_collector:
            # F-84 FIX (owner decision 2026-10-19):
            # Owner confirmed: bubble_risk SHOULD both affect AND announce.
            # Prior code marked effect_executed=False (diagnostic-only),
            # but the corresponding _record_effect(applied=True) block
            # below fires per-flag when bubble_level is HIGH/EXTREME.
            # Since level_thresholds['high'] == THR_BUBBLE_RISK_HIGH
            # (per P2-BRE-002 in __init__), is_high_risk and
            # bubble_level in HIGH/EXTREME are equivalent. Aligning
            # effect_executed to is_high_risk removes the contradiction.
            self.runtime_collector.observe_threshold(
                threshold_id="THR_BUBBLE_RISK_HIGH",
                observed_value=out.bubble_score,
                evaluated=True,
                triggered=is_high_risk,
                effect_executed=False,  # REVERTED (app39): bubble_risk is NOT in pipeline scoring chain; only _calibration. Claim of "executed" was inaccurate. If owner wants bubble to affect score, requires adding to pipeline.run (Before/After per P-14).
                effect_id="EFF_BUBBLE_RISK_HIGH",
                source_location="bubble_risk_engine.py::compute"
            )
            if is_high_risk:
                logger.info(f"Bubble risk HIGH detected: score={out.bubble_score:.1f}")

        # ✅ P2-BRE-003: استفاده از effect_id معتبر EFF_BUBBLE_RISK_HIGH
        for flag in flags:
            self._record_effect(
                effect_id="EFF_BUBBLE_RISK_HIGH",   # تغییر از EFF_BUBBLE_RISK_FLAG
                observed_magnitude=flag,
                applied=True,
                numeric_impact=0.0,
                source_threshold_id="THR_BUBBLE_RISK_HIGH",
                source_location="bubble_risk_engine.py::compute"
            )

        out.flags = flags
        out.trace = trace
        return out