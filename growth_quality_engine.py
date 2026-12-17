# growth_quality_engine.py (v1.5.1 – B2.9 sample-aware confidence and persistence)
"""
Growth Quality Engine – نسخه ۱.۵.۱

اصلاحات این نسخه:
- حذف کامل Inventory Health از موتور کیفیت رشد (نه فقط غیرفعال‌سازی)
  * فیلد inventory_health_score از GrowthQualityOutput حذف شد
  * هیچ‌گونه محاسبه یا ارجاع به inventory health در کد باقی نمانده است
- وزن‌های کیفیت رشد: trend=0.35، stability=0.35، persistence=0.30 (بدون inventory)
- خروجی صریح None برای volume_reliance_score (غیرفعال به دلیل تعریف نشدن فرمول)
- به‌روزرسانی confidence_score بر اساس اجزای فعال کیفیت (فقط سه مؤلفه)
"""


# ✅ F‑26: نسخه خود این فایل برای build_module_versions()
MODULE_VERSION = "v1.5.1-B2.9-SAMPLE-AWARE"
import math
import logging
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Tuple

import numpy as np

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
class GrowthQualityOutput:
    quality_score: float = 50.0
    volume_reliance_score: Optional[float] = None   # غیرفعال موقت (بدون فرمول)
    consistency_score: float = 50.0
    trend_score: float = 50.0
    persistence_score: float = 50.0
    confidence_score: float = 50.0
    flags: List[str] = field(default_factory=list)
    lineage_trace: Dict[str, Any] = field(default_factory=dict)
    trace: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "quality_score": round(self.quality_score, 2),
            "volume_reliance_score": None if self.volume_reliance_score is None else round(self.volume_reliance_score, 2),
            "consistency_score": round(self.consistency_score, 2),
            "trend_score": round(self.trend_score, 2),
            "persistence_score": round(self.persistence_score, 2),
            "confidence_score": round(self.confidence_score, 2),
            "flags": self.flags,
            "lineage_trace": self.lineage_trace,
            "trace": self.trace,
        }


class GrowthQualityEngine:
    """ارزیابی کیفیت رشد با anomaly-aware processing"""

    def __init__(self, threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.config = ConfigManager.get_instance()
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()

        # مقادیر fallback به ratio (فعلاً برای volume_reliance استفاده نمی‌شود)
        self.consistency_low = self.tm.get_value("THR_GROWTH_CONSISTENCY_LOW", default=0.15)
        self.volume_reliance_critical = self.tm.get_value("THR_GROWTH_VOLUME_RELIANCE_CRITICAL", default=0.02)
        self.volume_reliance_major = self.tm.get_value("THR_GROWTH_VOLUME_RELIANCE_MAJOR", default=0.10)

        growth_cfg = self.config.get('growth', default={})
        self.gap_threshold_high = growth_cfg.get('volume_reliance_gap_threshold_high', 0.20)
        self.gap_threshold_low = growth_cfg.get('volume_reliance_gap_threshold_low', 0.10)
        self.gap_penalty_high = growth_cfg.get('volume_reliance_gap_penalty_high', 200.0)
        self.gap_penalty_low = growth_cfg.get('volume_reliance_gap_penalty_low', 100.0)

        # سقف‌های volume_reliance_score از Config خوانده می‌شوند (فعلاً استفاده نمی‌شود)
        self.volume_reliance_cap_critical = growth_cfg.get('volume_reliance_cap_critical', 50.0)
        self.volume_reliance_cap_major = growth_cfg.get('volume_reliance_cap_major', 70.0)

        # FIX-4: read from config (growth.quality_weights), keep 3 canonical keys,
        # renormalize so sum == 1.0 even if config has extra legacy keys.
        _raw_q = growth_cfg.get('quality_weights', {}) or {}
        self.q_weights = {
            "trend": float(_raw_q.get("trend", 0.35)),
            "stability": float(_raw_q.get("stability", 0.35)),
            "persistence": float(_raw_q.get("persistence", 0.30)),
        }
        _qw_total = sum(self.q_weights.values())
        if _qw_total > 0:
            self.q_weights = {k: v / _qw_total for k, v in self.q_weights.items()}
        else:
            self.q_weights = {"trend": 0.35, "stability": 0.35, "persistence": 0.30}
        self._validate_q_weights(self.q_weights)

    def _validate_q_weights(self, weights: Dict[str, float]) -> None:
        required_keys = {'trend', 'stability', 'persistence'}
        if set(weights.keys()) != required_keys:
            raise ValueError(
                f"growth.quality_weights must contain exactly {sorted(required_keys)}, "
                f"got {sorted(weights.keys())}"
            )
        total = sum(weights.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"growth.quality_weights sum to {total}, expected 1.0")

    def _safe_val(self, val, default=None):
        return safe_value(val, default)

    def _get_effective_input(self, data: NormalizedStockData, field_name: str) -> Optional[float]:
        lineage = data._lineage.get(field_name)
        if lineage is not None:
            if hasattr(lineage, 'effective_scoring_input') and lineage.effective_scoring_input is not None:
                return lineage.effective_scoring_input
            if hasattr(lineage, 'final_value') and lineage.final_value is not None:
                return lineage.final_value
        return get_eligible_value(data, field_name)

    def _series_stability(self, series: List[float]) -> float:
        if not series or len(series) < 2:
            return 50.0
        arr = np.array(series, dtype=float)
        mean = np.mean(arr)
        if abs(mean) < 1e-6:
            return 30.0
        std = np.std(arr)
        cv = std / abs(mean)
        return max(0.0, 100.0 * math.exp(-0.5 * cv))

    def _series_trend(self, series: List[float]) -> float:
        if not series or len(series) < 2:
            return 50.0
        arr = np.array(series, dtype=float)
        x = np.arange(len(arr))
        slope = np.polyfit(x, arr, 1)[0]
        return max(0.0, min(100.0, 50.0 + slope * 100.0))

    def _series_persistence(self, series: List[float]) -> float:
        # One observation indicates direction, not persistence. Keep it
        # neutral until at least two chronological observations exist.
        if not series or len(series) < 2:
            return 50.0
        positive_count = sum(1 for v in series if v > 0)
        return (positive_count / len(series)) * 100.0

    # ═════════════════════════════════════════════════════════════════
    # متدهای _compute_volume_reliance و _compute_inventory_health
    # به دلیل حذف کامل از فرمول، از این ماژول حذف شده‌اند.
    # در صورت نیاز به بازگردانی، از نسخه‌های قبلی بازیابی شوند.
    # ═════════════════════════════════════════════════════════════════

    def compute(self, data: NormalizedStockData, real_growth=None, derived=None) -> GrowthQualityOutput:
        out = GrowthQualityOutput()
        trace = {}

        rev_growths = []
        vol_growths = []
        prod_growths = []
        lineage_trace = {}

        for i in range(1, 6):
            rev_field = f'rev_growth_{i}'
            vol_field = f'sales_vol_growth_{i}'
            prod_field = f'prod_growth_{i}'

            rev = self._get_effective_input(data, rev_field)
            vol = self._get_effective_input(data, vol_field)
            prod = self._get_effective_input(data, prod_field)

            lineage_trace[rev_field] = {
                'raw_value': data._lineage.get(rev_field).original_value if rev_field in data._lineage else None,
                'effective_value': rev,
                'anomaly_adjusted': True if rev_field in data._lineage and getattr(data._lineage[rev_field], 'anomaly_detected', False) else False,
            }

            if rev is not None:
                rev_growths.append(rev)
            if vol is not None:
                vol_growths.append(vol)
            if prod is not None:
                prod_growths.append(prod)

        if real_growth is not None:
            real_rev = getattr(real_growth, 'real_revenue_growth_3m', None)
            real_vol = getattr(real_growth, 'real_sales_volume_growth', None)
            real_prod = getattr(real_growth, 'real_production_growth', None)
            if real_rev is not None and not rev_growths:
                rev_growths = [real_rev]
            if real_vol is not None and not vol_growths:
                vol_growths = [real_vol]
            if real_prod is not None and not prod_growths:
                prod_growths = [real_prod]

        if derived is not None and getattr(derived, 'growth_consistency', None) is not None:
            out.consistency_score = derived.growth_consistency * 100.0
        else:
            out.consistency_score = self._series_stability(rev_growths) if rev_growths else 50.0

        out.trend_score = self._series_trend(rev_growths) if rev_growths else 50.0
        out.persistence_score = self._series_persistence(rev_growths) if rev_growths else 50.0

        # ─────────────────────────────────────────────────────────────
        # Volume Reliance غیرفعال است (فرمول تعریف نشده) و مقدار None دارد.
        # Inventory Health کاملاً حذف شده است (هیچ فیلدی وجود ندارد).
        # ─────────────────────────────────────────────────────────────
        out.volume_reliance_score = None

        weights = self.q_weights
        total_weight = sum(weights.values())
        if total_weight == 0:
            total_weight = 1.0

        # ✅ فرمول نهایی فقط از سه مؤلفه استفاده می‌کند
        quality_score = (
            weights['trend'] * out.trend_score +
            weights['stability'] * out.consistency_score +
            weights['persistence'] * out.persistence_score
        ) / total_weight

        out.quality_score = max(0.0, min(100.0, quality_score))

        # Confidence reflects observation coverage, not merely whether a
        # field family has one value. Each family is capped at the canonical
        # five-observation window; absent values remain missing, never zero.
        family_coverage = [
            min(len(rev_growths), 5) / 5.0,
            min(len(vol_growths), 5) / 5.0,
            min(len(prod_growths), 5) / 5.0,
        ]
        completeness = sum(family_coverage) / 3.0
        out.confidence_score = max(0.0, min(100.0, out.quality_score * (0.5 + 0.5 * completeness)))

        # ✅ P1-GQ-001: مالکیت انحصاری THR_GROWTH_CONSISTENCY_LOW
        if self.runtime_collector:
            consistency_value = out.consistency_score / 100.0
            triggered = consistency_value < self.consistency_low
            self.runtime_collector.observe_threshold(
                threshold_id="THR_GROWTH_CONSISTENCY_LOW",
                observed_value=consistency_value,
                evaluated=True,
                triggered=triggered,
                effect_executed=False,   # diagnostic only
                effect_id="EFF_GROWTH_CONSISTENCY_LOW",
                source_location="growth_quality_engine.py::compute"
            )
            # ✅ P2-GQ-004: ثبت Effect تشخیصی
            if triggered:
                self.runtime_collector.observe_effect(
                    effect_id="EFF_GROWTH_CONSISTENCY_LOW",
                    observed_magnitude=None,
                    applied=True,
                    numeric_impact=0.0,
                    source_threshold_id="THR_GROWTH_CONSISTENCY_LOW",
                    source_location="growth_quality_engine.py::compute"
                )

        out.lineage_trace = lineage_trace
        trace = {
            'rev_growths': rev_growths,
            'vol_growths': vol_growths,
            'prod_growths': prod_growths,
            'consistency_score': out.consistency_score,
            'trend_score': out.trend_score,
            'persistence_score': out.persistence_score,
            'volume_reliance_score': None,
            'quality_score': out.quality_score,
            'confidence_score': out.confidence_score,
            'flags': out.flags,
            'weights': weights,
            'source': 'effective_scoring_input',
        }
        out.trace = trace

        return out