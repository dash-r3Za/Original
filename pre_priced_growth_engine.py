# pre_priced_growth_engine.py (v1.4.1 – Compatibility fix: derived parameter restored)
"""
Pre-Priced Growth Engine – نسخه ۱.۴.۱

اصلاحات این نسخه:
- P2-PPG-001: سیاست Missing (neutral_50) برای رشد
- P2-PPG-002: استفاده از final_value همراه با anomaly impact factor
- P2-PPG-003: پارامتر derived حفظ شد (برای سازگاری با pipeline) ولی استفاده نمی‌شود
- حفظ انتقال امتیازها به Config و سایر قابلیت‌های v1.3
"""


# ✅ F‑26: نسخه خود این فایل برای build_module_versions()
MODULE_VERSION = "v1.4.2"  # app25: F-90 + F-91
import math
import logging
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List

from core_base import (
    ConfigManager,
    NormalizedStockData,
    get_eligible_value,
)
from threshold_manager import ThresholdManager
from utils import safe_value
from runtime_evidence_collector import get_runtime_collector

logger = logging.getLogger(__name__)


@dataclass
class PrePricedGrowthOutput:
    pre_priced_level: str = "NORMAL"
    pre_priced_score: float = 0.0
    valuation_premium_ratio: Optional[float] = None  # F-91 (app25): None when PE missing
    growth_expectation_score: float = 0.0
    flags: List[str] = field(default_factory=list)
    trace: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pre_priced_level": self.pre_priced_level,
            "pre_priced_score": round(self.pre_priced_score, 2),
            "valuation_premium_ratio": (round(self.valuation_premium_ratio, 2) if self.valuation_premium_ratio is not None else None),
            "growth_expectation_score": round(self.growth_expectation_score, 2),
            "flags": self.flags,
            "trace": self.trace,
        }


class PrePricedGrowthEngine:
    """
    تشخیص پیش‌خوری رشد (Valuation Premium vs Growth Expectation).
    """

    def __init__(self, threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()

        # آستانه‌های سطح امتیاز از Config
        self.level_thresholds = self.config.get('pre_priced_growth', 'level_thresholds', default={
            'extreme': 75,
            'high': 55,
            'elevated': 35,
        })

        # آستانه‌های رشد از Config
        self.growth_thresholds = self.config.get('pre_priced_growth', 'growth_thresholds', default={
            'exceptional': 0.50,
            'strong': 0.30,
            'moderate': 0.20,
            'weak': 0.10,
        })

        # آستانه‌های Premium Ratio از Config
        self.premium_ratio_thresholds = self.config.get('pre_priced_growth', 'premium_ratio_thresholds', default={
            'extreme': 1.5,
            'high': 1.2,
            'elevated': 1.0,
        })

        # Score Map از Config
        self.score_map = self.config.get('pre_priced_growth', 'score_map', default={
            'growth': {
                'exceptional': 100.0,
                'strong': 80.0,
                'moderate': 60.0,
                'weak': 40.0,
                'default': 25.0,
                'missing_policy': 'neutral_50',
                'missing_score': 50.0,
            },
            'premium': {
                'extreme': 100.0,
                'high': 75.0,
                'elevated': 50.0,
                'default': 25.0,
            }
        })

        # وزن‌های ترکیب از Config
        self.weights = self.config.get('pre_priced_growth', 'weights', default={
            'valuation_premium': 0.60,
            'growth_expectation': 0.40,
        })
        self._validate_weights(self.weights)

        # سیاست Missing و امتیاز خنثی برای رشد
        self.growth_missing_policy = self.score_map['growth'].get('missing_policy', 'neutral_50')
        self.growth_missing_score = self.score_map['growth'].get('missing_score', 50.0)

    def _validate_weights(self, weights: Dict[str, float]) -> None:
        required_keys = {'valuation_premium', 'growth_expectation'}
        if set(weights.keys()) != required_keys:
            raise ValueError(
                f"Pre-priced growth weights must contain exactly {sorted(required_keys)}, "
                f"got {sorted(weights.keys())}"
            )
        total = sum(weights.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"Pre-priced growth weights sum to {total}, expected 1.0")
        # F-90 (app25): reject negative weights. Negative weight would
        # invert the semantic meaning (higher premium -> lower risk).
        for _k, _v in weights.items():
            if isinstance(_v, bool) or not isinstance(_v, (int, float)):
                raise ValueError(
                    f"Weight for '{_k}' must be numeric, got {type(_v).__name__}"
                )
            if _v < 0:
                raise ValueError(
                    f"Weight for '{_k}' must be >= 0, got {_v}"
                )

    def _safe_val(self, val, default=None):
        return safe_value(val, default)

    def _get_anomaly_adjusted_value(self, data: NormalizedStockData, field_name: str) -> Optional[float]:
        """
        دریافت مقدار نرمال‌شده (final_value) با اعمال ضریب anomaly در صورت وجود.
        این روش از اعمال transform های Scoring (log/real_adjust) اجتناب می‌کند
        و فقط اثر داده‌های پرت را در نظر می‌گیرد.
        """
        lineage = getattr(data, '_lineage', {}).get(field_name)
        if lineage is not None:
            final_val = getattr(lineage, 'final_value', None)
            if final_val is not None:
                if getattr(lineage, 'anomaly_detected', False):
                    impact_factor = getattr(lineage, 'anomaly_impact_factor', None)
                    if impact_factor is not None and isinstance(impact_factor, (int, float)):
                        return final_val * impact_factor
                return final_val
        return get_eligible_value(data, field_name)

    def _level_from_score(self, score: float) -> str:
        if score >= self.level_thresholds['extreme']:
            return "EXTREME"
        elif score >= self.level_thresholds['high']:
            return "HIGH"
        elif score >= self.level_thresholds['elevated']:
            return "ELEVATED"
        else:
            return "NORMAL"

    def compute(self, data: NormalizedStockData, derived=None) -> PrePricedGrowthOutput:
        """
        محاسبه ریسک پیش‌خوری رشد.

        Args:
            data: NormalizedStockData
            derived: (برای سازگاری) استفاده نمی‌شود.

        Returns:
            PrePricedGrowthOutput
        """
        out = PrePricedGrowthOutput()
        trace = {}

        # استفاده از anomaly-aware input
        pe = self._safe_val(self._get_anomaly_adjusted_value(data, 'pe'), None)
        pe_industry = self._safe_val(self._get_anomaly_adjusted_value(data, 'pe_industry'), None)
        revenue_growth_3m = self._safe_val(self._get_anomaly_adjusted_value(data, 'revenue_growth_3m'), None)
        revenue_growth_9m = self._safe_val(self._get_anomaly_adjusted_value(data, 'revenue_growth_9m'), None)

        # --- Valuation Premium ---
        # F-91 (app25): None when missing, not 0.0. 0.0 is a legitimate
        # "no premium" signal (PE == industry PE); missing data is different.
        valuation_premium_ratio = None
        if pe is not None and pe_industry is not None and pe_industry > 0:
            valuation_premium_ratio = pe / pe_industry

        out.valuation_premium_ratio = valuation_premium_ratio
        trace['valuation_premium_ratio'] = valuation_premium_ratio
        trace['valuation_premium_ratio_missing'] = (valuation_premium_ratio is None)

        # --- Growth Expectation Score ---
        avg_growth = None
        growth_values = [g for g in [revenue_growth_3m, revenue_growth_9m] if g is not None]
        if growth_values:
            avg_growth = sum(growth_values) / len(growth_values)

        growth_scores = self.score_map['growth']
        growth_score = growth_scores['default']

        # مدیریت Missing با سیاست neutral
        if avg_growth is None:
            if self.growth_missing_policy == 'neutral_50':
                growth_score = self.growth_missing_score
                trace['growth_missing_policy'] = 'neutral_50 (growth_score set to 50.0)'
            else:
                growth_score = growth_scores['default']
                trace['growth_missing_policy'] = f'default (growth_score={growth_score})'
        else:
            if avg_growth > self.growth_thresholds['exceptional']:
                growth_score = growth_scores['exceptional']
            elif avg_growth > self.growth_thresholds['strong']:
                growth_score = growth_scores['strong']
            elif avg_growth > self.growth_thresholds['moderate']:
                growth_score = growth_scores['moderate']
            elif avg_growth > self.growth_thresholds['weak']:
                growth_score = growth_scores['weak']
            else:
                growth_score = growth_scores['default']

        out.growth_expectation_score = growth_score
        trace['growth_expectation'] = {
            'avg_growth': avg_growth,
            'score': growth_score
        }

        # --- Premium Score ---
        premium_scores = self.score_map['premium']
        premium_score = premium_scores['default']
        # F-91 (app25): explicitly handle None (missing PE/PE_industry)
        if valuation_premium_ratio is not None:
            if valuation_premium_ratio > self.premium_ratio_thresholds['extreme']:
                premium_score = premium_scores['extreme']
            elif valuation_premium_ratio > self.premium_ratio_thresholds['high']:
                premium_score = premium_scores['high']
            elif valuation_premium_ratio > self.premium_ratio_thresholds['elevated']:
                premium_score = premium_scores['elevated']
            else:
                premium_score = premium_scores['default']

        trace['valuation_premium_signal'] = {
            'premium_ratio': valuation_premium_ratio,
            'score': premium_score
        }

        # --- ترکیب نهایی ---
        w = self.weights
        total_weight = sum(w.values())
        if total_weight == 0:
            total_weight = 1.0

        # Risk score: Premium بالا + Growth Expectation پایین = ریسک بیشتر
        risk_score = (
            w['valuation_premium'] * premium_score +
            w['growth_expectation'] * (100.0 - growth_score)
        ) / total_weight

        out.pre_priced_score = max(0.0, min(100.0, risk_score))
        out.pre_priced_level = self._level_from_score(out.pre_priced_score)

        # تولید flags برای سطوح بالا
        if out.pre_priced_level in ("HIGH", "EXTREME"):
            out.flags.append(
                f"پیش‌خوری رشد سطح {out.pre_priced_level} (score={out.pre_priced_score:.1f})"
            )

        # آستانه از ThresholdManager
        pre_priced_threshold = self.tm.get_value("THR_PRE_PRICED_GROWTH_HIGH", default=55.0)
        is_high_risk = out.pre_priced_score >= pre_priced_threshold
        if self.runtime_collector:
            self.runtime_collector.observe_threshold(
                threshold_id="THR_PRE_PRICED_GROWTH_HIGH",
                observed_value=out.pre_priced_score,
                evaluated=True,
                triggered=is_high_risk,
                effect_executed=False,  # diagnostic-only
                effect_id="EFF_PRE_PRICED_GROWTH_HIGH",
                source_location="pre_priced_growth_engine.py::compute"
            )
            if is_high_risk:
                # ===== B-13 FIX: register matching effect observation =====
                self.runtime_collector.observe_effect(
                    effect_id="EFF_PRE_PRICED_GROWTH_HIGH",
                    observed_magnitude=out.pre_priced_score,
                    applied=True,
                    numeric_impact=0.0,
                    source_threshold_id="THR_PRE_PRICED_GROWTH_HIGH",
                    source_location="pre_priced_growth_engine.py::compute"
                )
                logger.info(f"Pre-priced growth HIGH detected: score={out.pre_priced_score:.1f}")

        out.trace = trace
        return out