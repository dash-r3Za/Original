# real_growth_engine.py (v1.4.2-B2.10 – F‑10 Alias + F‑34 Reliability Flags + F‑26 MODULE_VERSION)
"""
Real Growth Engine – نسخه ۱.۳.۳

اصلاحات این نسخه (v1.3.3):
- F‑26: افزودن MODULE_VERSION = "v1.3.3" برای build_module_versions().
- F‑10: نام‌گذاری canonical:
    * real_growth_stability_score (0-100، بیشتر = پایدارتر) — فیلد اصلی.
    * real_growth_dispersion_score = 1 - stability/100 (0-1، بیشتر = پراکنده‌تر)
      هم‌راستا با derived_metrics.py v52.28-R6.12.
    این تغییر ناسازگاری معنایی نام قبلی (dispersion با مقدار consistency) را رفع می‌کند.
- F‑34: افزودن پرچم‌های صریح عدم اطمینان به price_growth_estimate:
    * price_growth_estimate_3m_reliable: bool
    * price_growth_estimate_9m_reliable: bool
    این تخمین‌ها از میانگین رشد حجم فروش (دوره‌های ۱..۵) استفاده می‌کنند که با
    دوره‌های ۳ماهه و ۹ماهه درآمد (revenue_growth_3m/9m) هم‌خوان نیستند.
    اکنون در trace به‌صورت صریح گزارش می‌شود.

اصلاحات نسخه ۱.۳.۲ (حفظ‌شده):
- P0-RGE-001: ثبت صحیح THR_REAL_GROWTH_DISPERSION_LOW در Threshold Registry
- P0-RGE-002: استفاده از Effect ID معتبر EFF_REAL_GROWTH_DISPERSION_LOW
- P2-RGE-001: مستندسازی ناسازگاری دوره‌ای
- P2-RGE-002: افزودن پارامتر real_growth_consistency_threshold به Config
"""

import math
import logging
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List

from core_base import ConfigManager, NormalizedStockData, is_field_eligible, get_eligible_value
from threshold_manager import ThresholdManager
from runtime_evidence_collector import get_runtime_collector
from utils import safe_value

logger = logging.getLogger(__name__)

# ✅ F‑26: نسخه خود این فایل
MODULE_VERSION = "v1.4.2-AVG-MONTHLY-DEFLATION-B2.10"  # app_fix_08b: physical no-inflation


@dataclass
class RealGrowthOutput:
    real_revenue_growth_1m: Optional[float] = None
    real_revenue_growth_3m: Optional[float] = None
    real_revenue_growth_5m: Optional[float] = None
    real_revenue_growth_9m: Optional[float] = None
    real_production_growth: Optional[float] = None
    real_sales_volume_growth: Optional[float] = None
    price_growth_estimate_3m: Optional[float] = None
    price_growth_estimate_9m: Optional[float] = None

    # ✅ F‑10: نام‌گذاری canonical
    real_growth_stability_score: Optional[float] = None      # 0-100، بیشتر = پایدارتر
    real_growth_dispersion_score: Optional[float] = None     # 0-1، بیشتر = پراکنده‌تر (=1 - stability/100)

    # ✅ F‑34: پرچم‌های عدم اطمینان (period mismatch)
    price_growth_estimate_3m_reliable: bool = False
    price_growth_estimate_9m_reliable: bool = False

    flags: List[str] = field(default_factory=list)
    lineage_trace: Dict[str, Any] = field(default_factory=dict)
    trace: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "real_revenue_growth_1m": self.real_revenue_growth_1m,
            "real_revenue_growth_3m": self.real_revenue_growth_3m,
            "real_revenue_growth_5m": self.real_revenue_growth_5m,
            "real_revenue_growth_9m": self.real_revenue_growth_9m,
            "real_production_growth": self.real_production_growth,
            "real_sales_volume_growth": self.real_sales_volume_growth,
            "price_growth_estimate_3m": self.price_growth_estimate_3m,
            "price_growth_estimate_9m": self.price_growth_estimate_9m,
            # ✅ F‑10
            "real_growth_stability_score": self.real_growth_stability_score,
            "real_growth_dispersion_score": self.real_growth_dispersion_score,
            # ✅ F‑34
            "price_growth_estimate_3m_reliable": self.price_growth_estimate_3m_reliable,
            "price_growth_estimate_9m_reliable": self.price_growth_estimate_9m_reliable,
            "flags": self.flags,
            "lineage_trace": self.lineage_trace,
            "trace": self.trace,
        }


class RealGrowthEngine:
    """محاسبه رشد واقعی با رعایت anomaly-aware processing"""

    def __init__(self, monthly_inflation: float,
                 threshold_manager: Optional[ThresholdManager] = None,
                 runtime_collector=None):
        self.monthly_inflation = monthly_inflation
        self.annual_inflation = (1 + monthly_inflation) ** 12 - 1
        self.tm = threshold_manager if threshold_manager is not None else ThresholdManager()
        self.config = ConfigManager.get_instance()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()

        self.i1 = (1 + monthly_inflation) ** 1 - 1
        self.i3 = (1 + monthly_inflation) ** 3 - 1
        self.i5 = (1 + monthly_inflation) ** 5 - 1
        self.i9 = (1 + monthly_inflation) ** 9 - 1

        growth_cfg = self.config.get('growth', default={})
        self.real_growth_consistency_threshold = growth_cfg.get(
            'real_growth_consistency_threshold', 0.15
        )
        self.quality_std_multiplier = growth_cfg.get('quality_std_multiplier', 100.0)
        self.quality_score_min_components = growth_cfg.get('quality_score_min_components', 2)

    def _real_growth(self, nominal_growth: float, period_inflation: float) -> Optional[float]:
        if nominal_growth is None:
            return None
        try:
            return (1 + nominal_growth) / (1 + period_inflation) - 1
        except Exception:
            return None

    def _safe_val(self, val, default=None):
        return safe_value(val, default)

    def _get_effective_input(self, data: NormalizedStockData, field_name: str) -> Optional[float]:
        """
        دریافت ورودی نرمال‌شده (final_value) برای محاسبهٔ رشد واقعی.
        توجه: از effective_scoring_input استفاده نمی‌شود تا از دوبار تعدیل تورم و log جلوگیری شود.
        """
        lineage = getattr(data, '_lineage', {}).get(field_name)
        if lineage is not None:
            # F-96 (app29b): when lineage exists, use final_value as the
            # SOLE source — even when None (BLOCKED/CENSORED). Previous
            # fallback to get_eligible_value() could return
            # effective_scoring_input (already log1p/real_adjusted),
            # causing double-transformation in real-growth math.
            if hasattr(lineage, 'final_value'):
                return lineage.final_value
            return None
        # No lineage: backward-compat fallback for raw (un-normalized)
        # input. Safe only because raw data has not been transformed.
        return get_eligible_value(data, field_name)

    def compute(self, data: NormalizedStockData) -> RealGrowthOutput:
        out = RealGrowthOutput()
        trace = {}
        lineage_trace = {}

        # --- رشد واقعی درآمد در هر چهار افق معتبر ---
        # Contract: revenue_growth_1m/3m/5m/9m are monthly-rate fields;
        # the N-month fields represent arithmetic average monthly growth
        # over their respective windows (not cumulative N-month returns).
        # Therefore each field must be deflated by ONE month of inflation.
        # Cumulative inflation over N months would mix incompatible units.
        rev_growth_1m = self._get_effective_input(data, 'revenue_growth_1m')
        rev_growth_3m = self._get_effective_input(data, 'revenue_growth_3m')
        rev_growth_5m = self._get_effective_input(data, 'revenue_growth_5m')
        rev_growth_9m = self._get_effective_input(data, 'revenue_growth_9m')

        lineage = getattr(data, '_lineage', {})
        lineage_trace['revenue_growth_1m'] = {
            'raw_value': lineage.get('revenue_growth_1m').original_value if 'revenue_growth_1m' in lineage else None,
            'effective_value': rev_growth_1m,
            'anomaly_adjusted': True if lineage.get('revenue_growth_1m') and getattr(lineage['revenue_growth_1m'], 'anomaly_detected', False) else False,
        }
        lineage_trace['revenue_growth_5m'] = {
            'raw_value': lineage.get('revenue_growth_5m').original_value if 'revenue_growth_5m' in lineage else None,
            'effective_value': rev_growth_5m,
            'anomaly_adjusted': True if lineage.get('revenue_growth_5m') and getattr(lineage['revenue_growth_5m'], 'anomaly_detected', False) else False,
        }
        lineage_trace['revenue_growth_3m'] = {
            'raw_value': lineage.get('revenue_growth_3m').original_value if 'revenue_growth_3m' in lineage else None,
            'effective_value': rev_growth_3m,
            'anomaly_adjusted': True if lineage.get('revenue_growth_3m') and getattr(lineage['revenue_growth_3m'], 'anomaly_detected', False) else False,
        }

        if rev_growth_1m is not None:
            out.real_revenue_growth_1m = self._real_growth(rev_growth_1m, self.i1)
            trace['real_revenue_growth_1m'] = {
                'nominal': rev_growth_1m, 'inflation_1m': self.i1,
                'real': out.real_revenue_growth_1m,
                'formula': '(1+nominal)/(1+inflation_1m)-1',
                'input_semantics': 'single_month_rate',
                'source': 'final_value',
            }

        if rev_growth_3m is not None:
            out.real_revenue_growth_3m = self._real_growth(rev_growth_3m, self.i1)
            trace['real_revenue_growth_3m'] = {
                'nominal_average_monthly': rev_growth_3m,
                'monthly_inflation': self.i1,
                'monthly_inflation_decimal_text': format(self.i1, '.8f'),
                'real_average_monthly': out.real_revenue_growth_3m,
                'formula': '(1+average_monthly_nominal)/(1+monthly_inflation)-1',
                'window_months': 3,
                'input_semantics': 'arithmetic_average_monthly_rate',
                'assumption_status': 'SUPPORTED_BY_V25_INPUT_RECONSTRUCTION',
                'source': 'final_value',
            }

        if rev_growth_5m is not None:
            out.real_revenue_growth_5m = self._real_growth(rev_growth_5m, self.i1)
            trace['real_revenue_growth_5m'] = {
                'nominal_average_monthly': rev_growth_5m,
                'monthly_inflation': self.i1,
                'monthly_inflation_decimal_text': format(self.i1, '.8f'),
                'real_average_monthly': out.real_revenue_growth_5m,
                'formula': '(1+average_monthly_nominal)/(1+monthly_inflation)-1',
                'window_months': 5,
                'input_semantics': 'arithmetic_average_monthly_rate',
                'assumption_status': 'SUPPORTED_BY_V25_INPUT_RECONSTRUCTION',
                'source': 'final_value',
            }

        if rev_growth_9m is not None:
            out.real_revenue_growth_9m = self._real_growth(rev_growth_9m, self.i1)
            trace['real_revenue_growth_9m'] = {
                'nominal_average_monthly': rev_growth_9m,
                'monthly_inflation': self.i1,
                'monthly_inflation_decimal_text': format(self.i1, '.8f'),
                'real_average_monthly': out.real_revenue_growth_9m,
                'formula': '(1+average_monthly_nominal)/(1+monthly_inflation)-1',
                'window_months': 9,
                'input_semantics': 'arithmetic_average_monthly_rate',
                'assumption_status': 'PROVISIONAL_REQUIRES_PRODUCER_CONFIRMATION',
                'source': 'final_value',
            }

        # --- رشد واقعی تولید با anomaly-aware ---
        prod_nominal = []
        prod_effective = []
        prod_real = []
        prod_lineage = []
        for i in range(1, 6):
            field = f'prod_growth_{i}'
            raw_val = lineage.get(field).original_value if field in lineage else None
            effective_val = self._get_effective_input(data, field)
            # FIX-5.3 (app_fix_08b): prod_growth is PHYSICAL.
            # Do NOT apply inflation; it is a quantity, not a price.
            real_val = effective_val

            anomaly_info = None
            if field in lineage:
                lin = lineage[field]
                if getattr(lin, 'anomaly_detected', False):
                    anomaly_info = {
                        'severity': getattr(lin, 'anomaly_severity', 'unknown'),
                        'impact_factor': getattr(lin, 'anomaly_impact_factor', None),
                    }

            prod_lineage.append({
                'field': field,
                'raw_value': raw_val,
                'effective_value': effective_val,
                'real_value': real_val,
                'anomaly_detected': bool(anomaly_info),
                'anomaly_info': anomaly_info,
            })

            if effective_val is not None:
                prod_nominal.append(raw_val)
                prod_effective.append(effective_val)
                if real_val is not None:
                    prod_real.append(real_val)

        if prod_real:
            out.real_production_growth = sum(prod_real) / len(prod_real)
            trace['real_production_growth'] = {
                'effective_avg': sum(prod_effective) / len(prod_effective) if prod_effective else None,
                'real_avg': out.real_production_growth,
                'periods': len(prod_real),
                'source': 'final_value',
                'lineage': prod_lineage,
            }

        # --- رشد واقعی حجم فروش با anomaly-aware ---
        vol_nominal = []
        vol_effective = []
        vol_real = []
        vol_lineage = []
        for i in range(1, 6):
            field = f'sales_vol_growth_{i}'
            raw_val = lineage.get(field).original_value if field in lineage else None
            effective_val = self._get_effective_input(data, field)
            # FIX-5.3 (app_fix_08b): sales_vol_growth is PHYSICAL (volume).
            # Do NOT apply inflation; it is a quantity, not a price.
            real_val = effective_val

            anomaly_info = None
            if field in lineage:
                lin = lineage[field]
                if getattr(lin, 'anomaly_detected', False):
                    anomaly_info = {
                        'severity': getattr(lin, 'anomaly_severity', 'unknown'),
                        'impact_factor': getattr(lin, 'anomaly_impact_factor', None),
                    }

            vol_lineage.append({
                'field': field,
                'raw_value': raw_val,
                'effective_value': effective_val,
                'real_value': real_val,
                'anomaly_detected': bool(anomaly_info),
                'anomaly_info': anomaly_info,
            })

            if effective_val is not None:
                vol_nominal.append(raw_val)
                vol_effective.append(effective_val)
                if real_val is not None:
                    vol_real.append(real_val)

        if vol_real:
            out.real_sales_volume_growth = sum(vol_real) / len(vol_real)
            trace['real_sales_volume_growth'] = {
                'effective_avg': sum(vol_effective) / len(vol_effective) if vol_effective else None,
                'real_avg': out.real_sales_volume_growth,
                'periods': len(vol_real),
                'source': 'final_value',
                'lineage': vol_lineage,
            }

        # --- ✅ F‑34: تخمین رشد قیمت با پرچم‌های صریح عدم اطمینان ---
        # توجه: real_sales_volume_growth میانگین دوره‌های ۱..۵ است و با revenue_growth_3m/9m
        # هم‌دوره نیست. لذا این تخمین‌ها با پرچم `_reliable=False` علامت‌گذاری می‌شوند.
        volume_avg_reliable = False  # structural limitation

        if out.real_revenue_growth_3m is not None and out.real_sales_volume_growth is not None:
            if rev_growth_3m is not None:
                denominator_3m = 1 + out.real_sales_volume_growth
                if denominator_3m > 0:
                    out.price_growth_estimate_3m = (1 + rev_growth_3m) / denominator_3m - 1
                else:
                    out.price_growth_estimate_3m = None
                out.price_growth_estimate_3m_reliable = False
                trace['price_growth_estimate_3m'] = {
                    'formula': '(1+nominal_revenue_3m)/(1+real_volume_avg)-1',
                    'value': out.price_growth_estimate_3m,
                    'nominal_revenue_3m': rev_growth_3m,
                    'real_volume_avg': out.real_sales_volume_growth,
                    'reliable': False,
                    'note': (
                        '⚠️ F‑34 Period mismatch: real_volume_avg is average of periods 1..5, '
                        'NOT specifically 3M. The estimate is informational only; do NOT use for decisions.'
                    ),
                }

        if out.real_revenue_growth_9m is not None and out.real_sales_volume_growth is not None:
            if rev_growth_9m is not None:
                denominator_9m = 1 + out.real_sales_volume_growth
                if denominator_9m > 0:
                    out.price_growth_estimate_9m = (1 + rev_growth_9m) / denominator_9m - 1
                else:
                    out.price_growth_estimate_9m = None
                out.price_growth_estimate_9m_reliable = False
                trace['price_growth_estimate_9m'] = {
                    'formula': '(1+nominal_revenue_9m)/(1+real_volume_avg)-1',
                    'value': out.price_growth_estimate_9m,
                    'nominal_revenue_9m': rev_growth_9m,
                    'real_volume_avg': out.real_sales_volume_growth,
                    'reliable': False,
                    'note': (
                        '⚠️ F‑34 Period mismatch: real_volume_avg is average of periods 1..5, '
                        'NOT specifically 9M. The estimate is informational only; do NOT use for decisions.'
                    ),
                }

        # --- ✅ F‑10: کیفیت رشد واقعی با نام‌گذاری canonical ---
        quality_components = []
        if out.real_revenue_growth_3m is not None:
            quality_components.append(out.real_revenue_growth_3m)
        if out.real_production_growth is not None:
            quality_components.append(out.real_production_growth)
        if out.real_sales_volume_growth is not None:
            quality_components.append(out.real_sales_volume_growth)

        if len(quality_components) >= self.quality_score_min_components:
            mean = sum(quality_components) / len(quality_components)
            variance = sum((x - mean) ** 2 for x in quality_components) / len(quality_components)
            std = math.sqrt(variance)
            consistency_score = max(0.0, 100.0 - std * self.quality_std_multiplier)

            # ✅ F‑10: مقداردهی canonical
            out.real_growth_stability_score = consistency_score  # 0-100، بیشتر = پایدارتر
            out.real_growth_dispersion_score = round(1.0 - (consistency_score / 100.0), 4)  # 0-1، بیشتر = پراکنده‌تر

            trace['real_growth_stability_score'] = {
                'components': quality_components,
                'mean': mean,
                'std': std,
                'score': consistency_score,
                'range': [0.0, 100.0],
                'meaning': 'higher = more stable/consistent',
                'formula': f'100 - std * {self.quality_std_multiplier}',
                'source': 'final_value',
            }
            trace['real_growth_dispersion_score'] = {
                'value': out.real_growth_dispersion_score,
                'range': [0.0, 1.0],
                'meaning': 'higher = more dispersed (reverse of stability)',
                'formula': '1 - stability/100',
                'aliases': ['real_growth_stability_score'],
                'note': 'F‑10 canonical: prefer real_growth_stability_score for decisions.',
            }

            consistency_ratio = consistency_score / 100.0

            if consistency_ratio < self.real_growth_consistency_threshold:
                out.flags.append(
                    f"Real growth stability low: {consistency_ratio:.2f} < {self.real_growth_consistency_threshold:.2f}"
                )
                if self.runtime_collector:
                    self.runtime_collector.observe_threshold(
                        threshold_id="THR_REAL_GROWTH_DISPERSION_LOW",
                        observed_value=consistency_ratio,
                        evaluated=True,
                        triggered=True,
                        effect_executed=False,
                        effect_id="EFF_REAL_GROWTH_DISPERSION_LOW",
                        source_location="real_growth_engine.py::compute"
                    )
            else:
                if self.runtime_collector:
                    self.runtime_collector.observe_threshold(
                        threshold_id="THR_REAL_GROWTH_DISPERSION_LOW",
                        observed_value=consistency_ratio,
                        evaluated=True,
                        triggered=False,
                        effect_executed=False,
                        effect_id="EFF_REAL_GROWTH_DISPERSION_LOW",
                        source_location="real_growth_engine.py::compute"
                    )
        else:
            out.real_growth_stability_score = None
            out.real_growth_dispersion_score = None
            trace['real_growth_stability_score'] = {
                'reason': 'not enough components',
                'required': self.quality_score_min_components,
            }
            trace['real_growth_dispersion_score'] = {
                'reason': 'not enough components',
                'required': self.quality_score_min_components,
            }

        out.lineage_trace = lineage_trace
        out.trace = trace
        return out