# data_validator.py (v36.5.4-R12.4 – PATCH-07: Silent Outlier Lookup (CONTRACT-001) + Version Alignment)
"""
اعتبارسنجی داده‌ها – نسخه ۳۶.۵.۲-R12.2

اصلاحات این نسخه (R12.4):
- F‑26: افزودن MODULE_VERSION = "v36.5.2-R12.2" برای build_module_versions().
- F‑22: رفع باگ در _get_outlier_threshold:
    * threshold_manager v2.0.9 متد get_value() را ارائه می‌دهد که float برمی‌گرداند.
    * get_threshold() یک ThresholdContract برمی‌گرداند (نه float).
    * حالا ابتدا get_value() امتحان می‌شود، با fallback به get_threshold().
- F‑20: افزودن Fallback واقعی در _check_freshness:
    * وقتی last_update غایب است، به‌جای بازگشت None، FallbackContract ثبت می‌شود.
    * مقدار پیش‌فرض 50.0 با reliability_penalty=0.2.
- Auto-init: در __init__ حالا خودکار threshold_manager و runtime_collector
  راه‌اندازی می‌شوند تا pipeline نیازی به set_* نداشته باشد.

اصلاحات نسخه ۳۶.۵.۰-R12 (حفظ‌شده):
- پشتیبانی از FallbackContract
- اتصال به ThresholdManager و RuntimeEvidenceCollector
- تفکیک وضعیت Missing / Invalid / Valid / Fallback در خروجی
"""

import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any

from core_base import (NormalizedStockData, ConfigManager, WarningType, is_field_eligible, get_eligible_value, WARNING_METADATA)
from field_rules import get_field_rules, FieldUnit

try:
    from factor_registry import FactorEvent
except ImportError:
    FactorEvent = None

try:
    from fallback_contract import create_fallback, record_fallback
except ImportError:
    def create_fallback(*args, **kwargs):
        return None
    def record_fallback(*args, **kwargs):
        pass

try:
    from threshold_manager import ThresholdManager
except ImportError:
    ThresholdManager = None

try:
    from runtime_evidence_collector import RuntimeEvidenceCollector, get_runtime_collector
except ImportError:
    RuntimeEvidenceCollector = None
    def get_runtime_collector():
        return None


logger = logging.getLogger(__name__)

# ✅ F‑26: نسخه خود این فایل
MODULE_VERSION = "v36.5.7-R12.7-B2.14-ANOMALY-FLAG-STATUS"


class DataValidator:
    def __init__(self, max_data_age_days=90):
        self.config = ConfigManager.get_instance()
        self.max_age_days = max_data_age_days
        self._confidence_manager = None
        self._factor_registry = None
        self._threshold_manager = None
        self._runtime_collector = None
        self._fallbacks = []
        # ✅ F‑20: نگاشت field → set از fallback_idها برای _classify_field_status
        self._fallback_by_field: Dict[str, List[str]] = {}

        # ✅ Auto-init: threshold_manager
        if ThresholdManager is not None:
            try:
                self._threshold_manager = ThresholdManager()
            except Exception as e:
                logger.warning(f"DataValidator: failed to auto-init ThresholdManager: {e}")
                self._threshold_manager = None

        # ✅ Auto-init: runtime_collector
        try:
            self._runtime_collector = get_runtime_collector()
        except Exception as e:
            logger.debug(f"DataValidator: runtime_collector not available: {e}")
            self._runtime_collector = None

        # ── بارگذاری پارامترها از کانفیگ ──
        self.CRITICAL_FIELDS = self.config.get('data_validator', 'critical_fields', default=[
            'price', 'eps', 'roe', 'debt_to_asset', 'revenue_growth_9m'
        ])
        self.HIGH_IMPORTANCE_FIELDS = self.config.get('data_validator', 'high_importance_fields', default=[
            'pe', 'pb', 'ps_ratio', 'ev_ebit', 'p_fcf_company',
            'interest_coverage_ratio', 'operating_cash_to_revenue'
        ])
        self.MODULES = self.config.get('data_validator', 'modules', default=[
            'profitability', 'growth', 'valuation', 'financial_health', 'momentum'
        ])
        self.OUTLIER_PENALTY_PER_UNIT = self.config.get('data_validator', 'outlier_penalty_per_unit', default=5)
        self.MAX_OUTLIER_PENALTY = self.config.get('data_validator', 'max_outlier_penalty', default=100)
        self.FORMAT_PENALTY_PER_ISSUE = self.config.get('data_validator', 'format_penalty_per_issue', default=8)
        self.MODULE_CONFIDENCE_COMPLETENESS_WEIGHT = self.config.get(
            'data_validator', 'module_confidence_completeness_weight', default=0.7
        )
        self.MODULE_CONFIDENCE_QUALITY_WEIGHT = self.config.get(
            'data_validator', 'module_confidence_quality_weight', default=0.3
        )

        self.ENABLE_BUSINESS_RISK_SCORE = self.config.get(
            'data_validator', 'enable_business_risk_score', default=False
        )
        self.BUSINESS_RISK_MAX_PENALTY = self.config.get(
            'data_validator', 'business_risk_max_penalty', default=100.0
        )

        self.NORMALIZED_WARNING_PENALTY = self.config.get(
            'data_validator', 'normalized_warning_penalty', default=self.FORMAT_PENALTY_PER_ISSUE
        )

        # ✅ F‑20: مقدار پیش‌فرض freshness
        self.FRESHNESS_FALLBACK_VALUE = self.config.get(
            'data_validator', 'freshness_fallback_value', default=50.0
        )

        self.RULE_ROOT_CAUSE_MAP = self.config.get('data_validator', 'rule_root_cause_map', default={
            'net_margin_gt_operating': 'data_anomaly',
            'pe_negative_high_growth': 'data_anomaly',
            'high_roe_low_roa': 'capital_structure_debt',
            'dps_gt_eps': 'dividend_sustainability',
            'high_growth_no_volume': 'growth_quality',
            'eps_positive_cfo_weak': 'operating_cashflow',
            'high_roe_high_debt': 'capital_structure_debt',
            'debt_critical': 'capital_structure_debt',
            'momentum_high_fundamentals_weak': 'valuation_risk',
            'pe_low_profitability_low': 'valuation_risk',
            'high_margin_low_cash': 'operating_cashflow',
            'payout_high_fcf_negative': 'dividend_sustainability',
            'growth_revenue_mismatch': 'growth_quality',
        })

        self.field_rules = get_field_rules(self.config)
        self.CONSISTENCY_RULES = self._load_consistency_rules()

        self.RULE_INPUT_FIELDS = {
            'net_margin_gt_operating': ['net_margin_ttm', 'ttm_operating_margin'],
            'pe_negative_high_growth': ['pe', 'revenue_growth_1m'],
            'high_roe_low_roa': ['roe', 'roa'],
            'dps_gt_eps': ['dps', 'eps'],
            'high_growth_no_volume': ['revenue_growth_1m', 'sales_vol_growth_1'],
            'eps_positive_cfo_weak': ['eps', 'operating_cash_to_revenue'],
            'high_roe_high_debt': ['roe', 'debt_to_asset'],
            'debt_critical': ['debt_to_asset'],
            'momentum_high_fundamentals_weak': ['momentum_12m', 'roe'],
            'pe_low_profitability_low': ['pe', 'roe'],
            'high_margin_low_cash': ['ttm_operating_margin', 'operating_cash_to_revenue'],
            'payout_high_fcf_negative': ['payout_ratio', 'operating_cash_to_revenue'],
            'growth_revenue_mismatch': ['revenue_growth_3m', 'sales_vol_growth_3'],
        }
        self.RULE_THRESHOLD_DEFAULTS = {
            'net_margin_gt_operating': {'margin_diff_threshold': 0.1},
            'pe_negative_high_growth': {'growth_threshold_pe_neg': 0.3},
            'high_roe_low_roa': {'roe_high': 1.0, 'roa_low': 0.02},
            'dps_gt_eps': {'dps_eps_ratio': 1.2},
            'high_growth_no_volume': {'rev_growth_high': 0.2, 'vol_growth_low': 0.05},
            'eps_positive_cfo_weak': {'cfo_revenue_weak': 0.05},
            'high_roe_high_debt': {'roe_for_debt': 0.4, 'debt_high': 0.55},
            'debt_critical': {'debt_critical_threshold': 1.0},
            'momentum_high_fundamentals_weak': {'momentum_high': 0.8, 'roe_low': 0.1},
            'pe_low_profitability_low': {'pe_very_low': 5, 'roe_low_pe': 0.05},
            'high_margin_low_cash': {'op_margin_high': 0.2, 'cfo_low': 0.1},
            'payout_high_fcf_negative': {'payout_high': 0.8},
            'growth_revenue_mismatch': {'rev_growth_3m_high': 0.3, 'vol_growth_3m_low': 0.0},
        }

        logger.info(f"DataValidator initialized (MODULE_VERSION={MODULE_VERSION}, "
                    f"threshold_manager={'available' if self._threshold_manager else 'missing'}, "
                    f"runtime_collector={'available' if self._runtime_collector else 'missing'}).")

    # ── Setterها ──
    def set_threshold_manager(self, tm):
        """دریافت ThresholdManager (اختیاری — در __init__ خودکار راه‌اندازی می‌شود)."""
        self._threshold_manager = tm

    def set_runtime_collector(self, rc):
        """دریافت RuntimeEvidenceCollector (اختیاری — در __init__ خودکار راه‌اندازی می‌شود)."""
        self._runtime_collector = rc

    def set_confidence_manager(self, cm):
        self._confidence_manager = cm

    def set_factor_registry(self, fr):
        self._factor_registry = fr

    # ── متد کمکی برای اعمال و ثبت Fallback ──
    def _apply_fallback(self, reason: str, source: str, default_value: Any,
                        reliability_penalty: float = 0.0,
                        numeric_effect: Optional[float] = None,
                        field_name: Optional[str] = None):
        """
        ساخت FallbackContract، ثبت در RuntimeEvidenceCollector و افزودن به لیست fallbackها.
        """
        fb = create_fallback(
            fallback_id=f"DV_{source}_{reason}",
            reason=reason,
            source=source,
            default_value=default_value,
            reliability_penalty=reliability_penalty,
            numeric_effect=numeric_effect
        )
        if fb:
            record_fallback(self._runtime_collector, fb)
            self._fallbacks.append(fb)
            # ✅ F‑20: ثبت field association
            if field_name is not None:
                self._fallback_by_field.setdefault(field_name, []).append(fb.fallback_id)
            if self._runtime_collector:
                try:
                    self._runtime_collector.add_observation(
                        category="fallback",
                        event="fallback_applied",
                        details={
                            "fallback_id": fb.fallback_id,
                            "reason": reason,
                            "source": source,
                            "default_value": default_value,
                            "field_name": field_name
                        }
                    )
                except Exception as e:
                    logger.debug(f"Failed to record fallback observation: {e}")
        return fb

    def _load_consistency_rules(self):
        cfg = self.config.get('data_validator', 'consistency_thresholds', default={})

        def _get_val(d, field_name):
            return get_eligible_value(d, field_name)

        rules = [
            {
                'name': 'net_margin_gt_operating',
                'category': 'data_error',
                'enabled': cfg.get('enable_net_margin_gt_operating', True),
                'condition': lambda d, thr=cfg.get('margin_diff_threshold', 0.1): (
                    _get_val(d, 'net_margin_ttm') is not None and _get_val(d, 'ttm_operating_margin') is not None
                    and _get_val(d, 'net_margin_ttm') > _get_val(d, 'ttm_operating_margin') + thr
                ),
                'severity': 'minor', 'base_penalty': 10,
                'message': lambda d: f'حاشیه سود خالص ({_get_val(d, "net_margin_ttm"):.1%}) بیشتر از عملیاتی ({_get_val(d, "ttm_operating_margin"):.1%}) – غیرعادی',
                'dynamic': False
            },
            {
                'name': 'pe_negative_high_growth',
                'category': 'data_error',
                'enabled': cfg.get('enable_pe_negative_high_growth', True),
                'condition': lambda d, thr=cfg.get('growth_threshold_pe_neg', 0.3): (
                    _get_val(d, 'pe') is not None and _get_val(d, 'pe') <= 0
                    and _get_val(d, 'revenue_growth_1m') is not None and _get_val(d, 'revenue_growth_1m') > thr
                ),
                'severity': 'major', 'base_penalty': 18,
                'message': lambda d: f'P/E منفی ({_get_val(d, "pe")}) با رشد درآمد بالا ({_get_val(d, "revenue_growth_1m"):.1%}) – متناقض',
                'dynamic': False
            },
            {
                'name': 'high_roe_low_roa',
                'category': 'financial_warning',
                'enabled': cfg.get('enable_high_roe_low_roa', True),
                'condition': lambda d, roe_thr=cfg.get('roe_high', 1.0), roa_thr=cfg.get('roa_low', 0.02): (
                    _get_val(d, 'roe') is not None and _get_val(d, 'roa') is not None
                    and _get_val(d, 'roe') > roe_thr and _get_val(d, 'roa') < roa_thr
                ),
                'severity': 'critical', 'base_penalty': 25,
                'message': lambda d: f'ROE بالا ({_get_val(d, "roe"):.1%}) با ROA پایین ({_get_val(d, "roa"):.1%}) – اهرم مالی شدید',
                'dynamic': False
            },
            {
                'name': 'dps_gt_eps',
                'category': 'financial_warning',
                'enabled': cfg.get('enable_dps_gt_eps', True),
                'condition': lambda d, factor=cfg.get('dps_eps_ratio', 1.2): (
                    _get_val(d, 'dps') is not None and _get_val(d, 'eps') is not None
                    and _get_val(d, 'eps') > 0 and _get_val(d, 'dps') > _get_val(d, 'eps') * factor
                ),
                'severity': 'critical', 'base_penalty': 25,
                'message': lambda d: f'DPS ({_get_val(d, "dps"):.0f}) بیشتر از {cfg.get("dps_eps_ratio", 1.2)}× EPS ({_get_val(d, "eps"):.0f}) – تقسیم سود ناپایدار',
                'dynamic': False
            },
            {
                'name': 'high_growth_no_volume',
                'category': 'earnings_quality',
                'enabled': cfg.get('enable_high_growth_no_volume', True),
                'condition': lambda d, rev_g=cfg.get('rev_growth_high', 0.2), vol_g=cfg.get('vol_growth_low', 0.05): (
                    _get_val(d, 'revenue_growth_1m') is not None and _get_val(d, 'revenue_growth_1m') > rev_g
                    and _get_val(d, 'sales_vol_growth_1') is not None and _get_val(d, 'sales_vol_growth_1') < vol_g
                ),
                'severity': 'major', 'base_penalty': 20,
                'message': lambda d: f'رشد درآمد بالا ({_get_val(d, "revenue_growth_1m"):.1%}) بدون رشد حجم فروش ({_get_val(d, "sales_vol_growth_1"):.1%}) – انباشت موجودی احتمالی',
                'dynamic': False
            },
            {
                'name': 'eps_positive_cfo_weak',
                'category': 'earnings_quality',
                'enabled': cfg.get('enable_eps_positive_cfo_weak', True),
                'condition': lambda d, cfo_thr=cfg.get('cfo_revenue_weak', 0.05): (
                    _get_val(d, 'eps') is not None and _get_val(d, 'eps') > 0
                    and _get_val(d, 'operating_cash_to_revenue') is not None and _get_val(d, 'operating_cash_to_revenue') < cfo_thr
                ),
                'severity': 'major', 'base_penalty': 20,
                'message': lambda d: f'EPS مثبت ({_get_val(d, "eps"):.0f}) با جریان نقد عملیاتی ضعیف ({_get_val(d, "operating_cash_to_revenue"):.1%}) – کیفیت سود پایین',
                'dynamic': False
            },
            {
                'name': 'high_roe_high_debt',
                'category': 'financial_warning',
                'enabled': cfg.get('enable_high_roe_high_debt', True),
                'condition': lambda d, roe_thr=cfg.get('roe_for_debt', 0.4), debt_thr=cfg.get('debt_high', 0.55): (
                    _get_val(d, 'roe') is not None and _get_val(d, 'roe') > roe_thr
                    and _get_val(d, 'debt_to_asset') is not None and _get_val(d, 'debt_to_asset') > debt_thr
                ),
                'severity': 'major', 'base_penalty': 20,
                'message': lambda d: f'ROE بالا ({_get_val(d, "roe"):.1%}) با بدهی بالا ({_get_val(d, "debt_to_asset"):.1%}) – سودآوری متکی به اهرم',
                'dynamic': True,
                'dynamic_params': {'field': 'debt_to_asset', 'threshold': cfg.get('debt_high', 0.55),
                                   'factor': cfg.get('debt_dynamic_factor', 20.0),
                                   'max_penalty': 25}
            },
            {
                'name': 'debt_critical',
                'category': 'financial_warning',
                'enabled': cfg.get('enable_debt_critical', True),
                'condition': lambda d, thr=cfg.get('debt_critical_threshold', 1.0): (
                    _get_val(d, 'debt_to_asset') is not None and _get_val(d, 'debt_to_asset') > thr
                ),
                'severity': 'critical', 'base_penalty': 35,
                'message': lambda d: f'بدهی بحرانی: {_get_val(d, "debt_to_asset"):.1%} دارایی – حقوق صاحبان سهام منفی',
                'dynamic': False
            },
            {
                'name': 'momentum_high_fundamentals_weak',
                'category': 'financial_warning',
                'enabled': cfg.get('enable_momentum_high_fundamentals_weak', True),
                'condition': lambda d, mom_thr=cfg.get('momentum_high', 0.8), roe_low=cfg.get('roe_low', 0.1): (
                    _get_val(d, 'momentum_12m') is not None and _get_val(d, 'momentum_12m') > mom_thr
                    and _get_val(d, 'roe') is not None and _get_val(d, 'roe') < roe_low
                ),
                'severity': 'critical', 'base_penalty': 25,
                'message': lambda d: f'مومنتوم بالا ({_get_val(d, "momentum_12m"):.1%}) با بنیاد ضعیف (ROE={_get_val(d, "roe"):.1%}) – حباب قیمتی',
                'dynamic': False
            },
            {
                'name': 'pe_low_profitability_low',
                'category': 'financial_warning',
                'enabled': cfg.get('enable_pe_low_profitability_low', True),
                'condition': lambda d, pe_low=cfg.get('pe_very_low', 5), roe_low=cfg.get('roe_low_pe', 0.05): (
                    _get_val(d, 'pe') is not None and _get_val(d, 'pe') < pe_low
                    and _get_val(d, 'roe') is not None and _get_val(d, 'roe') < roe_low
                ),
                'severity': 'major', 'base_penalty': 18,
                'message': lambda d: f'P/E بسیار پایین ({_get_val(d, "pe"):.1f}) با سودآوری ضعیف (ROE={_get_val(d, "roe"):.1%}) – تله ارزشی',
                'dynamic': False
            },
            {
                'name': 'high_margin_low_cash',
                'category': 'earnings_quality',
                'enabled': cfg.get('enable_high_margin_low_cash', True),
                'condition': lambda d, margin_h=cfg.get('op_margin_high', 0.2), cfo_low=cfg.get('cfo_low', 0.1): (
                    _get_val(d, 'ttm_operating_margin') is not None and _get_val(d, 'ttm_operating_margin') > margin_h
                    and _get_val(d, 'operating_cash_to_revenue') is not None and _get_val(d, 'operating_cash_to_revenue') < cfo_low
                ),
                'severity': 'minor', 'base_penalty': 10,
                'message': lambda d: f'حاشیه سود بالا ({_get_val(d, "ttm_operating_margin"):.1%}) با جریان نقد پایین ({_get_val(d, "operating_cash_to_revenue"):.1%}) – کیفیت سود مشکوک',
                'dynamic': False
            },
            {
                'name': 'payout_high_fcf_negative',
                'category': 'financial_warning',
                'enabled': cfg.get('enable_payout_high_fcf_negative', True),
                'condition': lambda d, payout_h=cfg.get('payout_high', 0.8): (
                    _get_val(d, 'payout_ratio') is not None and _get_val(d, 'payout_ratio') > payout_h
                    and _get_val(d, 'operating_cash_to_revenue') is not None and _get_val(d, 'operating_cash_to_revenue') < 0
                ),
                'severity': 'critical', 'base_penalty': 25,
                'message': lambda d: f'نسبت تقسیم سود بالا ({_get_val(d, "payout_ratio"):.1%}) با جریان نقد منفی ({_get_val(d, "operating_cash_to_revenue"):.1%}) – تقسیم سود ناسالم',
                'dynamic': False
            },
            {
                'name': 'growth_revenue_mismatch',
                'category': 'earnings_quality',
                'enabled': cfg.get('enable_growth_revenue_mismatch', True),
                'condition': lambda d, rev_g=cfg.get('rev_growth_3m_high', 0.3), vol_g=cfg.get('vol_growth_3m_low', 0.0): (
                    _get_val(d, 'revenue_growth_3m') is not None and _get_val(d, 'revenue_growth_3m') > rev_g
                    and _get_val(d, 'sales_vol_growth_3') is not None and _get_val(d, 'sales_vol_growth_3') < vol_g
                ),
                'severity': 'major', 'base_penalty': 20,
                'message': lambda d: f'رشد درآمد ۳م بالا ({_get_val(d, "revenue_growth_3m"):.1%}) با افت حجم فروش ۳م ({_get_val(d, "sales_vol_growth_3"):.1%}) – رشد غیرواقعی',
                'dynamic': False
            },
            # PR-2 (F-113, 2026-10-21): gross < operating is
            # accounting-impossible. Flag-only (base_penalty=0).
            {
                'name': 'dividend_yield_unrealistic',
                'category': 'data_warning',
                'enabled': True,
                'condition': lambda d: (
                    get_eligible_value(d, 'dps') is not None
                    and get_eligible_value(d, 'price') is not None
                    and get_eligible_value(d, 'price') > 0
                    and (get_eligible_value(d, 'dps') /
                         get_eligible_value(d, 'price')) >= 0.5
                ),
                'severity': 'major',
                'base_penalty': 0,  # diagnostic only — no score effect
                'message': lambda d: (
                    'Dividend yield unrealistic: dps/price = '
                    + f"{(get_eligible_value(d, 'dps') / get_eligible_value(d, 'price')):.2%}"
                    + ' (>= 50%, may indicate data error, unadjusted '
                    'split, or one-off dividend). Diagnostic only — '
                    'no score impact. See DBT-054.'
                ),
                'dynamic': False,
            },
            {
                'name': 'gross_margin_lt_operating',
                'category': 'data_error',
                'enabled': True,
                'condition': lambda d: (
                    get_eligible_value(d, 'gross_margin_ttm') is not None
                    and get_eligible_value(d, 'ttm_operating_margin') is not None
                    and get_eligible_value(d, 'gross_margin_ttm') < get_eligible_value(d, 'ttm_operating_margin')
                ),
                'severity': 'critical', 'base_penalty': 0,
                'message': lambda d: 'Gross < Operating margin (accounting impossible, flag only)',
                'dynamic': False
            },
        ]
        return rules

    def _compute_dynamic_penalty(self, rule, data):
        if not rule.get('dynamic'):
            return rule.get('base_penalty', 10)
        params = rule.get('dynamic_params', {})
        field = params.get('field')
        if not field:
            return rule.get('base_penalty', 10)
        actual_val = get_eligible_value(data, field)
        if actual_val is None:
            return rule.get('base_penalty', 10)
        threshold = params.get('threshold', 0)
        factor = params.get('factor', 20)
        max_penalty = params.get('max_penalty', 30)
        deviation = max(0, actual_val - threshold)
        dynamic_penalty = min(max_penalty, rule.get('base_penalty', 10) + deviation * factor)
        return dynamic_penalty

    def validate(self, data: NormalizedStockData) -> Dict[str, Any]:
        # ریست کردن fallbackها برای این اجرا
        self._fallbacks = []
        self._fallback_by_field = {}

        # FIX-5: also pull fallbacks already attached to cleaned_data so
        # _classify_field_status() can mark those fields as 'fallback'.
        _attached = getattr(data, '_fallbacks', None) or []
        for _fb in _attached:
            _field = getattr(_fb, 'field_name', None)
            _fid = getattr(_fb, 'fallback_id', None)
            if _field and _fid:
                self._fallback_by_field.setdefault(_field, []).append(_fid)
        completeness = self._check_completeness(data)
        # IMP-03 (audit-2026-09-30): _check_freshness now returns a
        # structured dict; unpack value + is_fallback.
        freshness_data = self._check_freshness(data)
        freshness = freshness_data["value"]
        freshness_is_fallback = freshness_data["is_fallback"]
        # P1-01 FIX: propagate future-timestamp invalidity
        freshness_is_future = freshness_data.get("is_future_timestamp", False)

        consistency_result = self._check_consistency(data)
        # app57_pair_consistency: merge pair-consistency warnings
        _pair_warns = self._check_pair_consistency(data)
        for _pw in _pair_warns:
            consistency_result['all_warnings'].append(_pw)
            if _pw.get('severity') in ('critical', 'major'):
                consistency_result['data_error_warnings'].append(_pw)
                consistency_result['data_error_penalty_aggregated'] = (
                    consistency_result.get('data_error_penalty_aggregated', 0.0)
                    + _pw.get('penalty', 0)
                )
            else:
                consistency_result['business_warnings'].append(_pw)
                consistency_result['business_penalty_aggregated'] = (
                    consistency_result.get('business_penalty_aggregated', 0.0)
                    + _pw.get('penalty', 0)
                )

        format_quality, unit_violations = self._check_format(data)
        outlier_score = self._check_outliers_weighted(data)
        anomaly_response = self._collect_anomalies(data)

        normalized_warnings = getattr(data, '_warnings', []) or []
        normalized_warning_penalty = len(normalized_warnings) * self.NORMALIZED_WARNING_PENALTY

        data_error_penalty = (
            consistency_result['data_error_penalty_aggregated'] +
            unit_violations.total_penalty +
            normalized_warning_penalty
        )
        business_penalty = consistency_result['business_penalty_aggregated']

        data_consistency_score = max(0.0, 100.0 - data_error_penalty)
        business_quality_score = max(0.0, 100.0 - business_penalty)

        quality_ratio = 1.0
        if hasattr(data, '_quality_report') and data._quality_report:
            quality_ratio = data._quality_report.get('overall_quality', 1.0)
        quality_ratio = max(0.0, min(1.0, quality_ratio))
        module_confidence = self._compute_module_confidence(data, quality_ratio)

        decision_flags = self._generate_decision_flags(anomaly_response)

        if self._factor_registry and FactorEvent:
            for w in consistency_result['all_warnings']:
                root = w.get('root_cause_id')
                if root:
                    try:
                        _factor_event = FactorEvent(
                            factor_name=w.get('rule', 'unknown_rule'),
                            dedup_group=f"data_validator_{w.get('rule', 'unknown_rule')}",
                            root_cause_id=root,
                            source='module',
                            channel='confidence',
                            direction='negative',
                            severity=w['severity'],
                            raw_impact=0.0,
                            applied_impact=0.0,
                            description=w['message'],
                            evidence=w.get('evidence', {}),
                            evidence_id=w.get('evidence_id'),
                            effect_unit='confidence_points'
                        )
                        _trace_id = self._factor_registry.register_pending(_factor_event)
                        if _factor_event.status != 'rejected':
                            self._factor_registry.mark_applied(_trace_id)
                    except Exception as e:
                        logger.debug(f"FactorEvent registration skipped: {e}")

        for w in normalized_warnings:
            # app55: localize WarningType - was str(WarningType.X)
            if isinstance(w, WarningType):
                _w_key = w.value
                _w_meta = WARNING_METADATA.get(w) or {}
                _w_msg = _w_meta.get("message", _w_key)
            else:
                _w_key = str(w)
                _w_msg = str(w)
            decision_flags.append({
                'flag': _w_msg,
                'severity': 'minor',
                'impact': 0.0,
                'reason': _w_msg,
                'diagnostic_only': True,
                'dedup_factor': 'data_consistency',
                'flag_id': f'normalized_warning_{_w_key}',
                'condition_status': 'TRIGGERED',
                'decision_effect': 'NONE',
                'note': 'Already included in data_error_penalty via NORMALIZED_WARNING_PENALTY'
            })

        # F-88 (app36): The hasattr(...) guard below makes this block
        # DEAD unless ConfidenceManager implements register_missing_data.
        # Audit (2026-10-19) confirmed ConfidenceManager has no such
        # method; this block never executes. Preserved as a future hook.
        # If ConfidenceManager adds the method, verify intent with owner
        # before enabling. No behavior change from this comment.
        if self._confidence_manager:
            missing_count = sum(
                1 for f, rule in self.field_rules.items()
                if get_eligible_value(data, f) is None and rule.required
            )
            if missing_count > 0 and hasattr(self._confidence_manager, 'register_missing_data'):
                try:
                    self._confidence_manager.register_missing_data('data_validator', missing_count)
                except Exception as e:
                    logger.debug(f"register_missing_data failed: {e}")

        field_status = self._classify_field_status(data)

        result = {
            'completeness': round(completeness, 1),
            'freshness': round(freshness, 1) if freshness is not None else None,
            # IMP-03 (audit-2026-09-30): explicit fallback flag
            'freshness_is_fallback': freshness_is_fallback,
            # P1-01 FIX: explicit future-timestamp flag
            'freshness_is_future_timestamp': freshness_is_future,
            'data_consistency_score': round(data_consistency_score, 1),
            'business_quality_score': round(business_quality_score, 1),
            'consistency_warnings': consistency_result['all_warnings'],
            'data_error_warnings': consistency_result['data_error_warnings'],
            'business_warnings': consistency_result['business_warnings'],
            'normalized_warnings': [str(w) for w in normalized_warnings],
            'data_error_warnings_count': len(consistency_result['data_error_warnings']),
            'business_warnings_count': len(consistency_result['business_warnings']),
            'consistency_warnings_count': len(consistency_result['data_error_warnings']) + len(normalized_warnings),
            'outlier_score': round(outlier_score, 1),
            'format_quality': round(format_quality, 1),
            'module_confidence': {m: round(c, 1) for m, c in module_confidence.items()},
            'anomaly_response': anomaly_response,
            'unit_violations': unit_violations.to_dict(),
            'decision_flags': decision_flags,
            'fallbacks': [fb.to_dict() if hasattr(fb, 'to_dict') else str(fb) for fb in self._fallbacks],
            'field_status': field_status,
            # ✅ F‑26: نسخه در خروجی
            'validator_version': MODULE_VERSION,
        }

        if self.ENABLE_BUSINESS_RISK_SCORE:
            business_risk_score = self._compute_business_risk_score(consistency_result)
            result['business_risk_score'] = round(business_risk_score, 1)

        return result

    def _generate_decision_flags(self, anomaly_response: Dict) -> List[Dict[str, Any]]:
        flags = []
        for item in anomaly_response.get('activate_flags', []):
            field = item.get('field')
            severity = item.get('severity')
            flag_severity = item.get('flag_severity')
            reason = item.get('reason', '')

            flags.append({
                'flag': f'دادهٔ پرت {field} (severity={severity})',
                'severity': flag_severity,
                'impact': 0.0,
                'reason': reason,
                'diagnostic_only': True,
                'condition_status': 'TRIGGERED',
                'decision_effect': 'NONE',
                'active': False,
                'source': 'data_validator.anomaly_response.activate_flags',
                'evidence': {
                    'field': field,
                    'anomaly_severity': severity,
                    'reason': reason,
                },
                'dedup_factor': 'data_anomaly',
                'flag_id': f'data_anomaly_{field}',
            })
        return flags

    class _UnitViolations:
        def __init__(self):
            self.entries = []
            self.total_penalty = 0.0

        def add(self, field: str, value: float, expected_min: float, expected_max: float, reason: str, penalty: float):
            self.entries.append({
                'field': field,
                'value': value,
                'expected_min': expected_min,
                'expected_max': expected_max,
                'reason': reason,
                'penalty': penalty
            })
            self.total_penalty += penalty

        def to_dict(self):
            return {
                'total_penalty': self.total_penalty,
                'violations': self.entries
            }

    def _check_format(self, data: NormalizedStockData):
        unit_violations = self._UnitViolations()
        penalty_per_issue = self.FORMAT_PENALTY_PER_ISSUE
        issues = 0

        for field_name, rule in self.field_rules.items():
            val = get_eligible_value(data, field_name)
            if val is None:
                continue
            if rule.unit == FieldUnit.DECIMAL_RATIO:
                if rule.max_value is not None and val > rule.max_value:
                    issues += 1
                    unit_violations.add(
                        field=field_name,
                        value=val,
                        expected_min=rule.min_value,
                        expected_max=rule.max_value,
                        reason=f"Value exceeds max allowed ({rule.max_value}) for DECIMAL_RATIO",
                        penalty=penalty_per_issue
                    )
                elif rule.min_value is not None and val < rule.min_value:
                    issues += 1
                    unit_violations.add(
                        field=field_name,
                        value=val,
                        expected_min=rule.min_value,
                        expected_max=rule.max_value,
                        reason=f"Value below min allowed ({rule.min_value}) for DECIMAL_RATIO",
                        penalty=penalty_per_issue
                    )
            elif rule.unit == FieldUnit.RATIO and not rule.allow_negative and val < 0:
                issues += 1
                unit_violations.add(
                    field=field_name,
                    value=val,
                    expected_min=0,
                    expected_max=None,
                    reason="Negative value not allowed for RATIO",
                    penalty=penalty_per_issue
                )

        # app25 (2026-11-03): single source of truth.
        # format_quality and unit_violations.total_penalty are computed
        # from the same `issues * penalty_per_issue` product. Prior
        # code computed format_quality once here (with max(0,...)) and
        # again downstream when data_error_penalty is added — the
        # 'format_quality is the reverse of unit_violations' invariant
        # held only if both paths used identical rounding. They do.
        # We keep the direct path, drop the internal max(0,...) so a
        # >10-issue case honestly reflects the count in the returned
        # value (consumers downstream of `data_error_penalty` already
        # clamp), and tag both fields with a provenance marker.
        format_quality = 100 - issues * penalty_per_issue
        # provenance tag for downstream audit
        try:
            unit_violations._provenance = 'app25:format_quality_from_issues'
        except Exception:
            pass
        return format_quality, unit_violations

    def _check_outliers_weighted(self, data: NormalizedStockData) -> float:
        """محاسبه امتیاز outlier با استفاده از ThresholdManager و ثبت رویدادها."""
        total_penalty = 0.0
        for field_name, rule in self.field_rules.items():
            val = get_eligible_value(data, field_name)
            if val is None:
                continue

            outlier_threshold = self._get_outlier_threshold(field_name, rule)
            if outlier_threshold is None:
                continue

            weight = getattr(rule, 'data_quality_weight', 1.0)
            if abs(val) > outlier_threshold:
                severity = abs(val) / outlier_threshold
                penalty = min(severity * self.OUTLIER_PENALTY_PER_UNIT * weight, self.MAX_OUTLIER_PENALTY / 10)
                total_penalty += penalty

                if self._runtime_collector:
                    try:
                        self._runtime_collector.add_observation(
                            category="data_quality",
                            event="outlier_detected",
                            details={
                                "field": field_name,
                                "value": val,
                                "threshold": outlier_threshold,
                                "severity": severity,
                                "penalty": penalty
                            }
                        )
                    except Exception as e:
                        logger.debug(f"Outlier observation failed: {e}")

        return max(0.0, 100.0 - total_penalty)

    def _get_outlier_threshold(self, field_name: str, rule) -> Optional[float]:
        """
        PATCH-07 FIX (CONTRACT-001): Silent Outlier Lookup.

        Guard rules:
          1. If field has no outlier_threshold -> return None immediately.
          2. If threshold_manager is None -> return rule_thr.
          3. Pre-check registry dict before calling get_value (avoids warning).
          4. If registry lacks the OUTLIER_ entry -> silent return of rule_thr.
        """
        # PATCH-07: early guard - field has no threshold at all
        rule_thr = getattr(rule, 'outlier_threshold', None)
        if rule_thr is None:
            return None

        if self._threshold_manager is None:
            return rule_thr

        threshold_id = f"OUTLIER_{field_name.upper()}"

        # PATCH-07: pre-check in registry dict (no warning emitted)
        existing_contract = None
        if hasattr(self._threshold_manager, 'get_threshold'):
            try:
                existing_contract = self._threshold_manager.get_threshold(threshold_id)
            except Exception:
                existing_contract = None

        if existing_contract is None:
            # Registry has no entry - silent fallback to rule value
            return rule_thr

        try:
            if hasattr(self._threshold_manager, 'get_value'):
                value = self._threshold_manager.get_value(threshold_id, default=None)
                if isinstance(value, (int, float)):
                    return float(value)
            if hasattr(existing_contract, 'value'):
                v = existing_contract.value
                if isinstance(v, (int, float)):
                    return float(v)
            elif isinstance(existing_contract, (int, float)):
                return float(existing_contract)
        except Exception as e:
            logger.debug(f"Threshold lookup failed for '{threshold_id}': {e}")

        return rule_thr

    def _compute_business_risk_score(self, consistency_result: dict) -> float:
        total_penalty = sum(
            w['penalty'] for w in consistency_result['all_warnings']
            if w['category'] in ('financial_warning', 'earnings_quality')
        )
        return min(self.BUSINESS_RISK_MAX_PENALTY, total_penalty)

    def _collect_anomalies(self, data: NormalizedStockData) -> Dict[str, Any]:
        details = getattr(data, '_anomaly_details', [])
        if not details:
            return {
                'details': [],
                'activate_flags': [],
                'summary': 'No anomalies detected',
            }

        active_flags = []
        anomaly_details = []

        for anomaly in details:
            severity = anomaly.get('severity', 'moderate')
            field = anomaly.get('field', 'unknown')
            normalized_value = anomaly.get('normalized_value')
            plausible_range = anomaly.get('plausible_range')

            if plausible_range:
                message = (
                    f"Anomaly in {field}: value {normalized_value} "
                    f"outside plausible range {plausible_range} (severity={severity})"
                )
            else:
                message = f"Anomaly in {field}: value {normalized_value} (severity={severity})"

            anomaly_details.append({
                'field': field,
                'severity': severity,
                'normalized_value': normalized_value,
                'message': message,
                # PATCH-26: propagate dual-role fields from cleaned._anomaly_details
                'score_effect': anomaly.get('score_effect'),
                'confidence_effect': anomaly.get('confidence_effect'),
                'causality_path': anomaly.get('causality_path', []),
            })

            if self._runtime_collector:
                try:
                    self._runtime_collector.add_observation(
                        category="data_quality",
                        event="anomaly_detected",
                        details={
                            "field": field,
                            "severity": severity,
                            "normalized_value": normalized_value,
                            "plausible_range": plausible_range
                        }
                    )
                except Exception as e:
                    logger.debug(f"Anomaly observation failed: {e}")

            if severity in ('high', 'extreme'):
                flag_severity = 'major' if severity == 'high' else 'critical'
                active_flags.append({
                    'field': field,
                    'severity': severity,
                    'flag_severity': flag_severity,
                    'reason': message,
                })

        return {
            'details': anomaly_details,
            'activate_flags': active_flags,
            'summary': f"{len(anomaly_details)} anomaly(ies) processed",
        }

    def _check_completeness(self, data: NormalizedStockData) -> float:
        total_weight = 0.0
        present_weight = 0.0
        for field_name, rule in self.field_rules.items():
            weight = getattr(rule, 'data_quality_weight', 1.0)
            total_weight += weight
            if get_eligible_value(data, field_name) is not None:
                present_weight += weight
        if total_weight == 0:
            return 100.0
        return round(present_weight / total_weight * 100, 1)

    def _check_freshness(self, data: NormalizedStockData) -> Dict[str, Any]:
        """
        ✅ F‑20: در صورت نبود last_update، یک FallbackContract ثبت می‌شود.

        IMP-03 (audit-2026-09-30): structured return.
        Returns a dict with:
            value       (float)         freshness score 0..100
            is_fallback (bool)          True when freshness is a
                                        fallback (missing last_update)
            reason      (str | None)    fallback reason if applicable
        """
        last_update = getattr(data, 'last_update', None) or getattr(data, '_last_update', None)
        if last_update is None:
            # ✅ F‑20: ثبت Fallback
            fb = self._apply_fallback(
                reason="missing_last_update",
                source="data_validator.freshness",
                default_value=self.FRESHNESS_FALLBACK_VALUE,
                reliability_penalty=0.2,
                numeric_effect=0.0,
                field_name="last_update",
            )
            if fb is not None:
                return {
                    "value": float(fb.default_value),
                    "is_fallback": True,
                    "reason": "missing_last_update",
                }
            return {
                "value": float(self.FRESHNESS_FALLBACK_VALUE),
                "is_fallback": True,
                "reason": "missing_last_update",
            }

        if last_update.tzinfo is None:
            last_update = last_update.replace(tzinfo=timezone.utc)
        now_utc = datetime.now(timezone.utc)
        days_old = (now_utc - last_update).days
        # P1-01 FIX: reject future timestamps. Prior code clamped
        # the score to 100 silently, allowing invalid future dates
        # to receive full freshness.
        if days_old < 0:
            fb = self._apply_fallback(
                reason="invalid_future_timestamp",
                source="data_validator.freshness",
                default_value=self.FRESHNESS_FALLBACK_VALUE,
                reliability_penalty=0.3,
                numeric_effect=0.0,
                field_name="last_update",
            )
            _fb_value = (
                float(fb.default_value) if fb is not None
                else float(self.FRESHNESS_FALLBACK_VALUE)
            )
            return {
                "value": _fb_value,
                "is_fallback": True,
                "reason": "invalid_future_timestamp",
                "is_future_timestamp": True,
            }
        # IMP-03d (audit-2026-09-30): clamp to [0, 100]. Prior code
        # used max(0, ...) only — which allowed values > 100 when
        # days_old < 0 (naive datetime + clock skew).
        raw_value = 100 - days_old * (100 / self.max_age_days)
        value = max(0.0, min(100.0, raw_value))
        return {
            "value": float(value),
            "is_fallback": False,
            "reason": None,
            "is_future_timestamp": False,
        }

    # app57_pair_consistency: cross-field pair validation
    def _check_pair_consistency(self, data: NormalizedStockData) -> list:
        """Detect suspicious identical pairs and conflicting dual-source fields."""
        from core_base import get_eligible_value
        warnings = []

        # 1) prod_growth_N vs sales_vol_growth_N
        for i in range(1, 6):
            pf = f"prod_growth_{i}"
            vf = f"sales_vol_growth_{i}"
            try:
                pv = get_eligible_value(data, pf)
                vv = get_eligible_value(data, vf)
            except Exception:
                continue
            if pv is not None and vv is not None and abs(pv - vv) < 1e-9:
                warnings.append({
                    "type": "IDENTICAL_PAIR_VALUES",
                    "severity": "minor",
                    "category": "data_error",
                    "fields": [pf, vf],
                    "value": float(pv),
                    "message": (
                        f"Suspicious: {pf} == {vf} == {pv}. "
                        f"Verify whether production == sales volume is intended."
                    ),
                    "rule": "identical_pair_values",
                    "penalty": 5,
                })

        # 2) revenue_growth_* vs rev_growth_*
        # P1-01 FIX (bt_03, 2026-11-04): D-1 resolved.
        # Phase 1 audit PROVED:
        #   rev_growth_5 == revenue_growth_1m (14/17 symbols, 3 stale)
        #   rev_growth_1,2,3,4 = older months, no equivalent Nm field
        # Only ONE comparable pair exists. The previous 3 pairs
        # compared different time horizons and produced false warnings.
        pairs = [
            ("revenue_growth_1m", "rev_growth_5"),
        ]
        for a, b in pairs:
            try:
                va = get_eligible_value(data, a)
                vb = get_eligible_value(data, b)
            except Exception:
                continue
            if va is None or vb is None:
                continue
            diff = abs(va - vb)
            if diff > 0.10:
                warnings.append({
                    "type": "CONFLICTING_GROWTH_VALUES",
                    "severity": "major",
                    "category": "data_error",
                    "fields": [a, b],
                    "values": [round(va, 4), round(vb, 4)],
                    "diff": round(diff, 4),
                    "message": (
                        f"Conflicting growth: {a}={va:.4f} vs {b}={vb:.4f} "
                        f"(diff={diff:.2%}). One may be wrong."
                    ),
                    "rule": "conflicting_growth_values",
                    "penalty": 15,
                })

        return warnings

    def _check_consistency(self, data: NormalizedStockData) -> Dict[str, Any]:
        data_error_penalty = 0.0
        business_penalty = 0.0
        all_warnings = []
        data_error_warnings = []
        business_warnings = []

        for rule in self.CONSISTENCY_RULES:
            if not rule.get('enabled', True):
                continue
            try:
                if rule['condition'](data):
                    penalty = self._compute_dynamic_penalty(rule, data)
                    cat = rule.get('category', 'uncategorized')
                    is_data = (cat == 'data_error')

                    trace = {
                        'rule_id': rule['name'],
                        'root_cause_id': self.RULE_ROOT_CAUSE_MAP.get(rule['name'], 'UNCATEGORIZED'),
                        'category': cat,
                        'inputs': self._get_rule_inputs(rule, data),
                        'thresholds': self._get_rule_thresholds(rule, data),
                        'formula': rule.get('base_penalty', 10) if not rule.get('dynamic') else 'dynamic',
                        'raw_penalty': rule.get('base_penalty', 10),
                        'capped_penalty': penalty,
                        'final_penalty': penalty,
                    }
                    if rule.get('dynamic'):
                        trace['dynamic_details'] = self._get_dynamic_details(rule, data, penalty)

                    warning = {
                        'rule': rule['name'],
                        'rule_id': rule['name'],
                        'category': cat,
                        'severity': rule['severity'],
                        'message': rule['message'](data) if callable(rule['message']) else rule['message'],
                        'penalty': penalty,
                        'base_penalty': rule.get('base_penalty', 10),
                        'dynamic': rule.get('dynamic', False),
                        'root_cause_id': self.RULE_ROOT_CAUSE_MAP.get(rule['name'], 'UNCATEGORIZED'),
                        # APP53: evidence_id was f"{rule}_{symbol}", which is not a
                        # registered Effect ID. This caused spurious
                        # 'Unknown effect_id' warnings at every validation run.
                        # Symbol context is already preserved in `evidence` dict.
                        'evidence_id': None,
                        'evidence': self._get_evidence(rule, data),
                        'trace': trace,
                        'effect_owner': 'data_consistency_score' if is_data else 'business_quality_score'
                    }

                    all_warnings.append(warning)
                    if is_data:
                        data_error_penalty += penalty
                        data_error_warnings.append(warning)
                    else:
                        business_penalty += penalty
                        business_warnings.append(warning)
            except (TypeError, KeyError, ValueError, AttributeError) as e:
                logger.warning("Rule '%s' failed: %s", rule.get('name', 'unknown'), e)
                continue

        aggregated_data_penalty = self._aggregate_penalties_by_root_cause(data_error_warnings)
        aggregated_business_penalty = self._aggregate_penalties_by_root_cause(business_warnings)

        return {
            'data_error_penalty': data_error_penalty,
            'business_penalty': business_penalty,
            'data_error_penalty_aggregated': aggregated_data_penalty,
            'business_penalty_aggregated': aggregated_business_penalty,
            'all_warnings': all_warnings,
            'business_warnings': business_warnings,
            'data_error_warnings': data_error_warnings
        }

    def _aggregate_penalties_by_root_cause(self, warnings: List[Dict]) -> float:
        """تجمیع حداکثری جریمه‌ها برای هر root_cause_id و جمع آن‌ها"""
        if not warnings:
            return 0.0
        max_by_root = {}
        for w in warnings:
            root = w.get('root_cause_id', 'unknown')
            current_penalty = w.get('penalty', 0)
            if root not in max_by_root or current_penalty > max_by_root[root]:
                max_by_root[root] = current_penalty
        return sum(max_by_root.values())

    def _get_rule_inputs(self, rule, data):
        rule_name = rule.get('name')
        fields = self.RULE_INPUT_FIELDS.get(rule_name, [])
        inputs = {}
        for field in fields:
            value = get_eligible_value(data, field)
            inputs[field] = value
        return inputs

    def _get_rule_thresholds(self, rule, data):
        rule_name = rule.get('name')
        thresholds = self.RULE_THRESHOLD_DEFAULTS.get(rule_name, {})
        cfg_thresholds = self.config.get('data_validator', 'consistency_thresholds', default={})
        for key in list(thresholds.keys()):
            if key in cfg_thresholds:
                thresholds[key] = cfg_thresholds[key]
        return thresholds

    def _get_evidence(self, rule, data):
        rule_name = rule.get('name')
        inputs = self._get_rule_inputs(rule, data)
        thresholds = self._get_rule_thresholds(rule, data)
        return {
            'rule_name': rule_name,
            'input_values': inputs,
            'thresholds': thresholds,
            'symbol': getattr(data, 'symbol', 'unknown')
        }

    def _get_dynamic_details(self, rule, data, penalty):
        params = rule.get('dynamic_params', {})
        field = params.get('field')
        actual_val = get_eligible_value(data, field) if field else None
        threshold = params.get('threshold', 0)
        factor = params.get('factor', 20)
        max_pen = params.get('max_penalty', 30)
        deviation = max(0, actual_val - threshold) if actual_val is not None else 0
        return {
            'field': field,
            'actual_value': actual_val,
            'threshold': threshold,
            'deviation': deviation,
            'factor': factor,
            'capped_penalty': min(max_pen, rule.get('base_penalty', 10) + deviation * factor)
        }

    def _compute_module_confidence(self, data: NormalizedStockData, quality_ratio: float = 1.0) -> Dict[str, float]:
        field_module_map = {}
        for field_name, rule in self.field_rules.items():
            if hasattr(rule, 'category') and rule.category:
                field_module_map[field_name] = rule.category.value

        confidence = {}
        for mod in self.MODULES:
            fields = [f for f, m in field_module_map.items() if m == mod]
            if not fields:
                confidence[mod] = 100.0
                continue

            total_weight = 0.0
            present_weight = 0.0
            for f in fields:
                rule = self.field_rules.get(f)
                weight = getattr(rule, 'data_quality_weight', 1.0) if rule else 1.0
                total_weight += weight
                if get_eligible_value(data, f) is not None:
                    reliability = getattr(rule, 'reliability', 1.0) if rule else 1.0
                    present_weight += weight * reliability

            completeness = present_weight / total_weight if total_weight > 0 else 0.0
            confidence[mod] = round(
                (self.MODULE_CONFIDENCE_COMPLETENESS_WEIGHT * completeness +
                 self.MODULE_CONFIDENCE_QUALITY_WEIGHT * quality_ratio) * 100, 1
            )
        return confidence

    def _classify_field_status(self, data: NormalizedStockData) -> Dict[str, str]:
        """
        تعیین وضعیت هر فیلد: missing / invalid / valid / fallback.
        """
        status = {}
        for field_name, rule in self.field_rules.items():
            val = get_eligible_value(data, field_name)
            if val is None:
                status[field_name] = 'missing'
                continue

            # ✅ F‑20: بررسی Fallback از طریق نگاشت field → fallback_ids
            if field_name in self._fallback_by_field and self._fallback_by_field[field_name]:
                # B-4 (app6): fallback values also undergo format/outlier
                # check. Status becomes fallback_valid or fallback_invalid
                # so consumers can distinguish a fallback that substituted
                # a good value from one that substituted a bad value.
                _fb_is_valid = True
                if rule.unit == FieldUnit.DECIMAL_RATIO:
                    if rule.max_value is not None and val > rule.max_value:
                        _fb_is_valid = False
                    elif rule.min_value is not None and val < rule.min_value:
                        _fb_is_valid = False
                elif rule.unit == FieldUnit.RATIO and not rule.allow_negative and val < 0:
                    _fb_is_valid = False
                _fb_outlier = self._get_outlier_threshold(field_name, rule)
                if _fb_outlier is not None and abs(val) > _fb_outlier:
                    _fb_is_valid = False
                status[field_name] = 'fallback_valid' if _fb_is_valid else 'fallback_invalid'
                continue

            # بررسی format
            is_valid = True
            if rule.unit == FieldUnit.DECIMAL_RATIO:
                if rule.max_value is not None and val > rule.max_value:
                    is_valid = False
                elif rule.min_value is not None and val < rule.min_value:
                    is_valid = False
            elif rule.unit == FieldUnit.RATIO and not rule.allow_negative and val < 0:
                is_valid = False

            # بررسی outlier
            outlier_threshold = self._get_outlier_threshold(field_name, rule)
            if outlier_threshold is not None and abs(val) > outlier_threshold:
                is_valid = False

            status[field_name] = 'valid' if is_valid else 'invalid'

        # F-43 (app10): fields with fallback entries but NOT in
        # field_rules (e.g. 'last_update' via _check_freshness) must
        # also appear as status='fallback'.
        for _fname10, _fbids10 in self._fallback_by_field.items():
            if _fname10 not in status and _fbids10:
                # app6 (B-4): no rule available for these fields (e.g.,
                # last_update via _check_freshness). The fallback value
                # was accepted by the fallback source, so classify as
                # app17 (2026-11-03): field has NO rule, so no
                # format/outlier check was possible. Prior name
                # 'fallback_valid' implied "checked and valid";
                # 'fallback_unchecked' is honest about the missing
                # validation. Consumers needing the checked status
                # must have a rule present (fallback_valid path above).
                status[_fname10] = 'fallback_unchecked'

        return status