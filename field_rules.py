# field_rules.py (v53.24-R1.4B2.5 – ICR negative/zero eligibility)
# نسخه اصلاح‌شده بر اساس گزارش ممیزی فارنزیک (FR-01, FR-02)
"""
قوانین فیلدهای FIS – نسخه ۵۳.۲۴-R1.4B2.5

اصلاحات این نسخه:
- اصلاح ناسازگاری واحد آستانه‌ها برای فیلدهای درصدی (P1)
  - حاشیه‌های سود: outlier_threshold و critical_threshold از 80 به 0.8
  - debt_to_asset: outlier_threshold=1.0، critical_threshold=0.95، max_value=1.5، economic_plausibility_high=1.5
- هماهنگی کامل مقادیر آستانه با واحد canonical (ratio)
- سایر قوانین از v53.19 حفظ شد.
"""

from core_base import FieldUnit, FieldCategory, FieldRule, ConfigManager
from typing import Optional, List, Tuple, Dict, Any

# ✅ F1-1-prep: expose MODULE_VERSION for provenance / build_module_versions
MODULE_VERSION = "v53.24-R1.4B2.5-ICR-NEGATIVE"


def _get_config_value(config: Optional[ConfigManager], field_name: str, key: str, default: Any) -> Any:
    if config is None:
        return default
    return config.get('field_rules', field_name, key, default=default)


def get_field_rules(config: Optional[ConfigManager] = None) -> Dict[str, FieldRule]:
    if config is None:
        config = ConfigManager.get_instance()
    rules = {}

    # ===================================================================
    # متادیتا
    # ===================================================================
    rules["symbol"] = FieldRule(
        field_name="symbol", display_name="نماد", unit=FieldUnit.RAW,
        category=FieldCategory.METADATA, required=True,
        allow_negative=False, allow_zero=False,
        description="نماد معاملاتی سهم در بورس",
        example_valid="فولاد", example_invalid="",
        data_quality_weight=_get_config_value(config, "symbol", "data_quality_weight", 0.0),
        reliability=_get_config_value(config, "symbol", "reliability", 1.0),
        unit_type="raw"
    )

    # Phase 3.5b: industry (raw string, non-numeric, metadata)
    rules["industry"] = FieldRule(
        field_name="industry", display_name="صنعت", unit=FieldUnit.RAW,
        category=FieldCategory.METADATA, required=False,
        allow_negative=False, allow_zero=False,
        description="صنعت سهم (فارسی یا انگلیسی). به industry profile map می‌شود.",
        example_valid="فلزات اساسی", example_invalid="",
        data_quality_weight=_get_config_value(
            config, "industry", "data_quality_weight", 0.0
        ),
        reliability=_get_config_value(config, "industry", "reliability", 1.0),
        unit_type="raw",
    )

    # Stage 5 / Data Infrastructure: analysis_date (metadata, date string)
    # Metadata only. It MUST NOT be used to infer financial period_key.
    rules["analysis_date"] = FieldRule(
        field_name="analysis_date", display_name="تاریخ تحلیل",
        unit=FieldUnit.RAW,
        category=FieldCategory.METADATA, required=False,
        allow_negative=False, allow_zero=False,
        description="تاریخ تحلیل/ثبت داده (YYYY-MM-DD)؛ جایگزین شناسه دوره مالی نیست",
        example_valid="1404-05-31", example_invalid="",
        data_quality_weight=_get_config_value(
            config, "analysis_date", "data_quality_weight", 0.0
        ),
        reliability=_get_config_value(
            config, "analysis_date", "reliability", 1.0
        ),
        unit_type="raw",
    )

    # Explicit monthly financial-period identity. Optional at input time,
    # but required by the data-sufficiency gate for decision-grade M alignment.
    # In trend mode the period tab label is authoritative, so GUI hides this field.
    rules["period_key"] = FieldRule(
        field_name="period_key", display_name="شناسه دوره مالی (M1..M999)",
        unit=FieldUnit.RAW, category=FieldCategory.METADATA, required=True,
        allow_negative=False, allow_zero=False,
        description=("شناسه صریح دوره گزارش ماهانه؛ مانند M6. برای تحلیل بنیادی تصمیم‌محور الزامی است. "
                     "از تاریخ تحلیل، انتشار یا بارگذاری استنتاج نمی‌شود."),
        example_valid="M6", example_invalid="2026-11-26",
        data_quality_weight=0.0, reliability=1.0, unit_type="raw",
    )

    # ===================================================================
    # قیمت و نسبت‌های قیمتی
    # ===================================================================
    rules["price"] = FieldRule(
        field_name="price", display_name="قیمت", unit=FieldUnit.TOMAN,
        category=FieldCategory.PRICE, required=True,
        min_value=1, max_value=100_000_000,
        allow_negative=False, allow_zero=False,
        clip_min=_get_config_value(config, "price", "clip_min", 1),
        clip_max=_get_config_value(config, "price", "clip_max", 100_000_000),
        description="قیمت هر سهم به تومان",
        example_valid="5000", example_invalid="-100",
        data_quality_weight=_get_config_value(config, "price", "data_quality_weight", 5.0),
        reliability=_get_config_value(config, "price", "reliability", 1.0),
        outlier_threshold=_get_config_value(config, "price", "outlier_threshold", 50_000_000),
        economic_plausibility_high=_get_config_value(config, "price", "economic_plausibility_high", 100_000_000),
        economic_plausibility_low=_get_config_value(config, "price", "economic_plausibility_low", 1),
        unit_type="absolute"
    )
    rules["pe"] = FieldRule(
        field_name="pe", display_name="نسبت P/E", unit=FieldUnit.RATIO,
        category=FieldCategory.PRICE, required=True,
        min_value=0, max_value=500,
        allow_negative=False, allow_zero=False,
        clip_min=None, clip_max=None,
        description="نسبت قیمت به سود (P/E)",
        example_valid="6.5", example_invalid="-5",
        data_quality_weight=_get_config_value(config, "pe", "data_quality_weight", 5.0),
        reliability=_get_config_value(config, "pe", "reliability", 1.0),
        outlier_threshold=_get_config_value(config, "pe", "outlier_threshold", 40),
        critical_threshold=100,
        economic_plausibility_high=_get_config_value(config, "pe", "economic_plausibility_high", 100),
        economic_plausibility_low=_get_config_value(config, "pe", "economic_plausibility_low", 0.5),
        unit_type="ratio"
    )
    rules["pe_industry"] = FieldRule(
        field_name="pe_industry", display_name="P/E صنعت", unit=FieldUnit.RATIO,
        category=FieldCategory.PRICE, required=False,
        min_value=0, max_value=100,
        allow_negative=False, allow_zero=False,
        clip_min=_get_config_value(config, "pe_industry", "clip_min", 0),
        clip_max=_get_config_value(config, "pe_industry", "clip_max", 100),
        null_value=5.5,
        description="میانگین P/E صنعت مربوطه",
        example_valid="5.5", example_invalid="-1",
        data_quality_weight=_get_config_value(config, "pe_industry", "data_quality_weight", 3.0),
        reliability=_get_config_value(config, "pe_industry", "reliability", 0.9),
        outlier_threshold=_get_config_value(config, "pe_industry", "outlier_threshold", 30),
        economic_plausibility_high=_get_config_value(config, "pe_industry", "economic_plausibility_high", 50),
        economic_plausibility_low=_get_config_value(config, "pe_industry", "economic_plausibility_low", 1.0),
        unit_type="ratio"
    )
    rules["pb"] = FieldRule(
        field_name="pb", display_name="نسبت P/B", unit=FieldUnit.RATIO,
        category=FieldCategory.PRICE, required=True,
        min_value=0, max_value=50,
        allow_negative=False, allow_zero=False,
        clip_min=_get_config_value(config, "pb", "clip_min", 0),
        clip_max=_get_config_value(config, "pb", "clip_max", 50),
        description="نسبت قیمت به ارزش دفتری",
        example_valid="1.2", example_invalid="-0.5",
        data_quality_weight=_get_config_value(config, "pb", "data_quality_weight", 4.0),
        reliability=_get_config_value(config, "pb", "reliability", 1.0),
        outlier_threshold=_get_config_value(config, "pb", "outlier_threshold", 20),
        economic_plausibility_high=_get_config_value(config, "pb", "economic_plausibility_high", 30),
        economic_plausibility_low=_get_config_value(config, "pb", "economic_plausibility_low", 0.1),
        unit_type="ratio"
    )
    rules["ps_ratio"] = FieldRule(
        field_name="ps_ratio", display_name="نسبت P/S", unit=FieldUnit.RATIO,
        category=FieldCategory.PRICE, required=False,
        min_value=0, max_value=100,
        allow_negative=False, allow_zero=False,
        clip_min=_get_config_value(config, "ps_ratio", "clip_min", 0),
        clip_max=_get_config_value(config, "ps_ratio", "clip_max", 100),
        description="نسبت قیمت به فروش",
        example_valid="2.0", example_invalid="-1",
        data_quality_weight=_get_config_value(config, "ps_ratio", "data_quality_weight", 3.0),
        reliability=_get_config_value(config, "ps_ratio", "reliability", 1.0),
        outlier_threshold=_get_config_value(config, "ps_ratio", "outlier_threshold", 30),
        economic_plausibility_high=_get_config_value(config, "ps_ratio", "economic_plausibility_high", 50),
        economic_plausibility_low=_get_config_value(config, "ps_ratio", "economic_plausibility_low", 0.1),
        unit_type="ratio"
    )
    rules["ev_ebit"] = FieldRule(
        field_name="ev_ebit", display_name="نسبت EV/EBIT", unit=FieldUnit.RATIO,
        category=FieldCategory.PRICE, required=False,
        min_value=0, max_value=500,
        allow_negative=False, allow_zero=True,
        clip_min=_get_config_value(config, "ev_ebit", "clip_min", 0),
        clip_max=_get_config_value(config, "ev_ebit", "clip_max", 500),
        description="ارزش شرکت به سود عملیاتی",
        example_valid="8", example_invalid="-10",
        data_quality_weight=_get_config_value(config, "ev_ebit", "data_quality_weight", 4.0),
        reliability=_get_config_value(config, "ev_ebit", "reliability", 1.0),
        outlier_threshold=_get_config_value(config, "ev_ebit", "outlier_threshold", 100),
        economic_plausibility_high=_get_config_value(config, "ev_ebit", "economic_plausibility_high", 200),
        economic_plausibility_low=_get_config_value(config, "ev_ebit", "economic_plausibility_low", 0.5),
        unit_type="ratio"
    )
    rules["p_fcf_company"] = FieldRule(
        field_name="p_fcf_company", display_name="نسبت P/FCF", unit=FieldUnit.RATIO,
        category=FieldCategory.PRICE, required=False,
        min_value=0, max_value=500,
        allow_negative=False, allow_zero=True,
        clip_min=_get_config_value(config, "p_fcf_company", "clip_min", 0),
        clip_max=_get_config_value(config, "p_fcf_company", "clip_max", 500),
        description="قیمت به جریان نقد آزاد",
        example_valid="15", example_invalid="-5",
        data_quality_weight=_get_config_value(config, "p_fcf_company", "data_quality_weight", 4.0),
        reliability=_get_config_value(config, "p_fcf_company", "reliability", 0.9),
        outlier_threshold=_get_config_value(config, "p_fcf_company", "outlier_threshold", 200),
        economic_plausibility_high=_get_config_value(config, "p_fcf_company", "economic_plausibility_high", 200),
        economic_plausibility_low=_get_config_value(config, "p_fcf_company", "economic_plausibility_low", 0.5),
        unit_type="ratio"
    )

    # ===================================================================
    # سودآوری
    # ===================================================================
    rules["eps"] = FieldRule(
        field_name="eps", display_name="سود هر سهم", unit=FieldUnit.TOMAN,
        category=FieldCategory.PROFITABILITY, required=True,
        min_value=-1_000_000, max_value=1_000_000,
        allow_negative=True, allow_zero=True,
        clip_min=None,
        clip_max=_get_config_value(config, "eps", "clip_max", 1_000_000),
        description="سود خالص هر سهم به تومان (مقادیر منفی = پرچم EPS منفی)",
        example_valid="500", example_invalid="1000001",
        data_quality_weight=_get_config_value(config, "eps", "data_quality_weight", 5.0),
        reliability=_get_config_value(config, "eps", "reliability", 1.0),
        economic_plausibility_high=_get_config_value(config, "eps", "economic_plausibility_high", 1_000_000),
        economic_plausibility_low=_get_config_value(config, "eps", "economic_plausibility_low", -1_000_000),
        unit_type="absolute"
    )
    rules["dps"] = FieldRule(
        field_name="dps", display_name="تقسیم سود هر سهم", unit=FieldUnit.TOMAN,
        category=FieldCategory.DIVIDEND, required=False,
        min_value=0, max_value=1_000_000,
        allow_negative=False, allow_zero=True,
        clip_min=_get_config_value(config, "dps", "clip_min", 0),
        clip_max=_get_config_value(config, "dps", "clip_max", 1_000_000),
        description="سود تقسیمی هر سهم به تومان",
        example_valid="300", example_invalid="-50",
        data_quality_weight=_get_config_value(config, "dps", "data_quality_weight", 3.0),
        reliability=_get_config_value(config, "dps", "reliability", 1.0),
        economic_plausibility_high=_get_config_value(config, "dps", "economic_plausibility_high", 1_000_000),
        economic_plausibility_low=_get_config_value(config, "dps", "economic_plausibility_low", 0),
        unit_type="absolute"
    )

    # ROE و ROA: ratio
    rules["roe"] = FieldRule(
        field_name="roe", display_name="بازده حقوق صاحبان سهام",
        unit=FieldUnit.DECIMAL_RATIO, category=FieldCategory.PROFITABILITY,
        required=True,
        min_value=-2.0, max_value=10.0,
        allow_negative=True, allow_zero=True,
        clip_min=None, clip_max=None,
        description="نسبت سود خالص به حقوق صاحبان سهام (canonical ratio). ورودی ratio است.",
        example_valid="0.85 (یعنی ۸۵٪)", example_invalid="1100 (درصد)",
        data_quality_weight=_get_config_value(config, "roe", "data_quality_weight", 5.0),
        reliability=_get_config_value(config, "roe", "reliability", 1.0),
        outlier_threshold=_get_config_value(config, "roe", "outlier_threshold", 5.0),
        critical_threshold=-0.25,
        economic_plausibility_high=_get_config_value(config, "roe", "economic_plausibility_high", 5.0),
        economic_plausibility_low=_get_config_value(config, "roe", "economic_plausibility_low", -1.0),
        unit_type="ratio"
    )
    rules["roa"] = FieldRule(
        field_name="roa", display_name="بازده دارایی‌ها",
        unit=FieldUnit.DECIMAL_RATIO, category=FieldCategory.PROFITABILITY,
        required=False,
        min_value=-2.0, max_value=10.0,
        allow_negative=True, allow_zero=True,
        clip_min=None, clip_max=None,
        description="نسبت سود خالص به کل دارایی‌ها (canonical ratio). ورودی ratio است.",
        example_valid="0.53 (یعنی ۵۳٪)", example_invalid="1100 (درصد)",
        data_quality_weight=_get_config_value(config, "roa", "data_quality_weight", 4.0),
        reliability=_get_config_value(config, "roa", "reliability", 1.0),
        outlier_threshold=_get_config_value(config, "roa", "outlier_threshold", 1.5),
        economic_plausibility_high=_get_config_value(config, "roa", "economic_plausibility_high", 1.5),
        economic_plausibility_low=_get_config_value(config, "roa", "economic_plausibility_low", -1.0),
        unit_type="ratio"
    )

    # حاشیه‌های سود: percent
    # FIX: outlier_threshold و critical_threshold به ratio تبدیل شدند (80 → 0.8)
    margin_fields = {
        "gross_margin_ttm": ("حاشیه سود ناخالص (TTM)", 4.0),
        "ttm_operating_margin": ("حاشیه سود عملیاتی (TTM)", 4.0),
        "net_margin_ttm": ("حاشیه سود خالص (TTM)", 4.0),
        "operating_margin_q": ("سود عملیاتی فصل", 3.0),
        "net_margin_q": ("سود خالص فصل", 3.0),
    }
    for fname, (disp, dw) in margin_fields.items():
        rules[fname] = FieldRule(
            field_name=fname, display_name=disp,
            unit=FieldUnit.DECIMAL_RATIO, category=FieldCategory.PROFITABILITY,
            required=False,
            min_value=None, max_value=None,
            allow_negative=True, allow_zero=True,
            clip_min=None, clip_max=None,
            description=f"{disp}. canonical ratio. ورودی درصدی است؛ در core_base تقسیم بر ۱۰۰ می‌شود. آستانه‌ها در مقیاس ratio هستند.",
            example_valid="35 (درصد)", example_invalid="600 (درصد)",
            data_quality_weight=_get_config_value(config, fname, "data_quality_weight", dw),
            reliability=_get_config_value(config, fname, "reliability", 1.0) if "ttm" in fname else _get_config_value(config, fname, "reliability", 0.9),
            outlier_threshold=_get_config_value(config, fname, "outlier_threshold", 0.8),
            critical_threshold=0.8,
            economic_plausibility_high=_get_config_value(config, fname, "economic_plausibility_high", 1.0),
            economic_plausibility_low=_get_config_value(config, fname, "economic_plausibility_low", -1.0),
            unit_type="percent"
        )

    # ✅ ورودی خام: درآمد کل فصل
    rules["revenue_quarterly"] = FieldRule(
        field_name="revenue_quarterly",
        display_name="درامد کل فصل",
        unit=FieldUnit.BILLION_TOMAN,
        category=FieldCategory.PROFITABILITY,
        required=False,
        min_value=0.0,
        max_value=10_000_000.0,
        allow_negative=False,
        allow_zero=False,
        clip_min=None,
        clip_max=None,
        description="درآمد کل فصل به میلیارد تومان. ورودی خام است و برای محاسبه CFO/Revenue استفاده می‌شود.",
        example_valid="1500",
        example_invalid="abc",
        data_quality_weight=_get_config_value(config, "revenue_quarterly", "data_quality_weight", 4.0),
        reliability=_get_config_value(config, "revenue_quarterly", "reliability", 1.0),
        economic_plausibility_high=10_000_000.0,
        economic_plausibility_low=0.0,
        unit_type="absolute"
    )

    # ✅ ورودی خام: جریان وجه نقد عملیاتی
    rules["operating_cash_flow"] = FieldRule(
        field_name="operating_cash_flow",
        display_name="جریان وجه نقد عملیاتی (میلیارد تومان)",
        unit=FieldUnit.BILLION_TOMAN,
        category=FieldCategory.PROFITABILITY,
        required=False,
        min_value=None,
        max_value=10_000_000.0,
        allow_negative=True,
        allow_zero=True,
        clip_min=None,
        clip_max=None,
        description="جریان وجه نقد عملیاتی به میلیارد تومان. ورودی خام است و برای محاسبه CFO/Revenue استفاده می‌شود.",
        example_valid="-500",
        example_invalid="abc",
        data_quality_weight=_get_config_value(config, "operating_cash_flow", "data_quality_weight", 4.0),
        reliability=_get_config_value(config, "operating_cash_flow", "reliability", 1.0),
        economic_plausibility_high=10_000_000.0,
        economic_plausibility_low=-10_000_000.0,
        unit_type="absolute"
    )

    # ✅ Derived Metric: operating_cash_to_revenue
    rules["operating_cash_to_revenue"] = FieldRule(
        field_name="operating_cash_to_revenue",
        display_name="جریان وجه نقد عملیاتی به درآمد فصل",
        unit=FieldUnit.DECIMAL_RATIO,
        category=FieldCategory.PROFITABILITY,
        required=False,
        allow_negative=True,
        allow_zero=True,
        clip_min=None,
        clip_max=None,
        description="نسبت CFO/Revenue. این فیلد از دو ورودی خام محاسبه می‌شود و ورودی مستقیم نیست.",
        example_valid="0.46",
        example_invalid="abc",
        data_quality_weight=0.0,
        reliability=1.0,
        economic_plausibility_high=5.0,
        economic_plausibility_low=-5.0,
        unit_type="derived"
    )

    # ===================================================================
    # سلامت مالی
    # ===================================================================
    # ✅ اصلاح‌شده: debt_to_asset ورودی درصدی، خروجی ratio توسط core_base
    # FIX: آستانه‌ها و حدود به ratio تبدیل شدند
    rules["debt_to_asset"] = FieldRule(
        field_name="debt_to_asset", display_name="نسبت بدهی به دارایی",
        unit=FieldUnit.DECIMAL_RATIO, category=FieldCategory.FINANCIAL_HEALTH,
        required=False,
        min_value=0.0, max_value=1.5,          # 150% → 1.5
        allow_negative=False, allow_zero=True,
        clip_min=None, clip_max=None,
        description="نسبت بدهی به دارایی. ورودی درصدی است؛ core_base آن را بر ۱۰۰ تقسیم می‌کند و خروجی ratio می‌شود. حدود و آستانه‌ها در مقیاس ratio هستند.",
        example_valid="45 (درصد)", example_invalid="250 (درصد)",
        data_quality_weight=_get_config_value(config, "debt_to_asset", "data_quality_weight", 5.0),
        reliability=_get_config_value(config, "debt_to_asset", "reliability", 1.0),
        outlier_threshold=_get_config_value(config, "debt_to_asset", "outlier_threshold", 1.0),   # 100% → 1.0
        critical_threshold=0.95,                 # 95% → 0.95
        economic_plausibility_high=_get_config_value(config, "debt_to_asset", "economic_plausibility_high", 1.5),  # 150% → 1.5
        economic_plausibility_low=_get_config_value(config, "debt_to_asset", "economic_plausibility_low", 0.0),
        unit_type="percent"
    )
    rules["debt_to_equity"] = FieldRule(
        field_name="debt_to_equity", display_name="نسبت بدهی به حقوق صاحبان سهام",
        unit=FieldUnit.RATIO, category=FieldCategory.FINANCIAL_HEALTH,
        required=False, min_value=0.0, max_value=20.0,
        allow_negative=False, allow_zero=True,
        clip_min=_get_config_value(config, "debt_to_equity", "clip_min", 0.0),
        clip_max=_get_config_value(config, "debt_to_equity", "clip_max", 20.0),
        description="کل بدهی‌ها تقسیم بر حقوق صاحبان سهام (نسبت)",
        example_valid="0.8", example_invalid="80",
        data_quality_weight=_get_config_value(config, "debt_to_equity", "data_quality_weight", 5.0),
        reliability=_get_config_value(config, "debt_to_equity", "reliability", 1.0),
        outlier_threshold=_get_config_value(config, "debt_to_equity", "outlier_threshold", 10.0),
        economic_plausibility_high=_get_config_value(config, "debt_to_equity", "economic_plausibility_high", 20.0),
        economic_plausibility_low=_get_config_value(config, "debt_to_equity", "economic_plausibility_low", 0.0),
        unit_type="ratio"
    )
    rules["interest_coverage_ratio"] = FieldRule(
        field_name="interest_coverage_ratio", display_name="نسبت پوشش هزینه بهره",
        unit=FieldUnit.RATIO, category=FieldCategory.FINANCIAL_HEALTH,
        required=False, min_value=-1000.0, max_value=1000.0,
        allow_negative=True, allow_zero=True,
        clip_min=_get_config_value(config, "interest_coverage_ratio", "clip_min", None),
        clip_max=_get_config_value(config, "interest_coverage_ratio", "clip_max", 1000.0),
        description="سود عملیاتی تقسیم بر هزینه بهره (نسبت؛ مقدار صفر یا منفی یک مشاهده اقتصادی معتبر است)",
        example_valid="5.0 یا -1.0", example_invalid="-1001",
        data_quality_weight=_get_config_value(config, "interest_coverage_ratio", "data_quality_weight", 5.0),
        reliability=_get_config_value(config, "interest_coverage_ratio", "reliability", 1.0),
        outlier_threshold=_get_config_value(config, "interest_coverage_ratio", "outlier_threshold", 500),
        economic_plausibility_high=_get_config_value(config, "interest_coverage_ratio", "economic_plausibility_high", 1000.0),
        economic_plausibility_low=_get_config_value(config, "interest_coverage_ratio", "economic_plausibility_low", -1000.0),
        unit_type="ratio"
    )

    # ===================================================================
    # رشد و مومنتوم: percent
    # ===================================================================
    growth_momentum_fields = [
        ("revenue_growth_1m", "رشد درآمد ۱ ماهه", 3.0),
        ("revenue_growth_3m", "رشد درآمد ۳ ماهه", 4.0),
        ("revenue_growth_5m", "رشد درآمد ۵ ماهه", 3.0),
        ("revenue_growth_9m", "رشد درآمد ۹ ماهه", 4.0),
        ("prod_growth_1", "درصد رشد تولید ماه 1", 2.0),
        ("prod_growth_2", "درصد رشد تولید ماه 2", 2.0),
        ("prod_growth_3", "درصد رشد تولید ماه 3", 2.0),
        ("prod_growth_4", "درصد رشد تولید ماه 4", 2.0),
        ("prod_growth_5", "درصد رشد تولید ماه 5", 2.0),
        ("sales_vol_growth_1", "درصد رشد مقدار فروش ماه 1", 3.0),
        ("sales_vol_growth_2", "درصد رشد مقدار فروش ماه 2", 3.0),
        ("sales_vol_growth_3", "درصد رشد مقدار فروش ماه 3", 3.0),
        ("sales_vol_growth_4", "درصد رشد مقدار فروش ماه 4", 3.0),
        ("sales_vol_growth_5", "درصد رشد مقدار فروش ماه 5", 3.0),
        ("rev_growth_1", "درصد رشد مبلغ فروش ماه 1", 3.0),
        ("rev_growth_2", "درصد رشد مبلغ فروش ماه 2", 3.0),
        ("rev_growth_3", "درصد رشد مبلغ فروش ماه 3", 3.0),
        ("rev_growth_4", "درصد رشد مبلغ فروش ماه 4", 3.0),
        ("rev_growth_5", "درصد رشد مبلغ فروش ماه 5", 3.0),
        ("momentum_1m", "مومنتوم ۱ ماهه", 2.0),
        ("momentum_3m", "مومنتوم ۳ ماهه", 3.0),
        ("momentum_6m", "مومنتوم ۶ ماهه", 3.0),
        ("momentum_12m", "مومنتوم ۱۲ ماهه", 4.0),
    ]
    for fname, disp, dw in growth_momentum_fields:
        if "momentum" in fname:
            high_plaus_ratio = 10.0
            low_plaus_ratio = -1.0
            outlier_thr_ratio = 5.0
        else:
            high_plaus_ratio = 5.0
            low_plaus_ratio = -1.0
            outlier_thr_ratio = 2.0

        rules[fname] = FieldRule(
            field_name=fname, display_name=disp,
            unit=FieldUnit.DECIMAL_RATIO,
            category=FieldCategory.GROWTH if "momentum" not in fname else FieldCategory.MOMENTUM,
            required=False,
            allow_negative=True, allow_zero=True,
            clip_min=None, clip_max=None,
            min_value=None, max_value=None,
            description=f"{disp}. canonical ratio. ورودی درصدی است؛ در core_base تقسیم بر ۱۰۰ می‌شود. آستانه‌ها در مقیاس ratio هستند.",
            example_valid="10 (درصد)", example_invalid="2000 (درصد)",
            data_quality_weight=_get_config_value(config, fname, "data_quality_weight", dw),
            reliability=_get_config_value(config, fname, "reliability", 0.8) if "prod" in fname or "rev_growth" in fname or "sales_vol" in fname else _get_config_value(config, fname, "reliability", 0.9),
            outlier_threshold=_get_config_value(config, fname, "outlier_threshold", outlier_thr_ratio),
            economic_plausibility_high=_get_config_value(config, fname, "economic_plausibility_high", high_plaus_ratio),
            economic_plausibility_low=_get_config_value(config, fname, "economic_plausibility_low", low_plaus_ratio),
            unit_type="percent"
        )

    # فیلد جدید (item 20): نرخ رشد تجمیعی ماهانه YoY - فعلاً بدون پردازش
    rules["revenue_growth_yoy"] = FieldRule(
        field_name="revenue_growth_yoy",
        display_name="نرخ رشد تجمیعی ماهانه نسبت به مدت مشابه سال قبل",
        unit=FieldUnit.DECIMAL_RATIO,
        category=FieldCategory.GROWTH,
        required=False,
        allow_negative=True, allow_zero=True,
        min_value=None, max_value=None,
        clip_min=None, clip_max=None,
        description=("نرخ رشد تجمیعی ماهانه نسبت به مدت مشابه سال قبل (YoY). "
                     "ورودی درصدی؛ در core_base تقسیم بر 100 می‌شود. "
                     "این فیلد فعلاً در هیچ محاسبه‌ای استفاده نمی‌شود."),
        example_valid="15 (درصد)", example_invalid="2000 (درصد)",
        data_quality_weight=0.0,
        reliability=1.0,
        outlier_threshold=_get_config_value(config, "revenue_growth_yoy", "outlier_threshold", 2.0),
        economic_plausibility_high=_get_config_value(config, "revenue_growth_yoy", "economic_plausibility_high", 5.0),
        economic_plausibility_low=_get_config_value(config, "revenue_growth_yoy", "economic_plausibility_low", -1.0),
        unit_type="percent",
    )

    return rules


# ===================================================================
# توابع کمکی
# ===================================================================
def get_field_definitions() -> List[Tuple[str, str, bool]]:
    cfg = ConfigManager.get_instance()
    rules = get_field_rules(cfg)
    return [(rule.display_name, name, rule.required) for name, rule in rules.items()]

def get_outlier_threshold(field_name: str) -> Optional[float]:
    cfg = ConfigManager.get_instance()
    rules = get_field_rules(cfg)
    rule = rules.get(field_name)
    if rule is None:
        return None
    return rule.outlier_threshold

def get_required_fields() -> List[str]:
    cfg = ConfigManager.get_instance()
    rules = get_field_rules(cfg)
    return [name for name, rule in rules.items() if rule.required]

def get_fields_by_category(category: FieldCategory) -> List[str]:
    cfg = ConfigManager.get_instance()
    rules = get_field_rules(cfg)
    return [name for name, rule in rules.items() if rule.category == category]

# =====================================================================
# ✅ PATCH-38 (CONTRACT-002) — Input Units Contract
# =====================================================================
def get_input_unit_contract():
    """
    Explicit input-unit contract for every registered field.

    Purpose (CONTRACT-002):
        Provide a single, deterministic source of truth for what unit
        each field expects at raw input and what unit it becomes after
        SmartDataManager normalization.

    Structure:
        {
            "<field>": {
                "input_unit":     "ratio"|"percent"|"absolute"|"raw"|"derived",
                "canonical_unit": "decimal_ratio"|"ratio"|"toman"|"raw"|...,
                "required":       bool,
                "unit_type":      alias for input_unit
            },
            ...
        }

    Semantics:
        ratio     : 0.25 means 25%
        percent   : 25 means 25% (SmartDataManager divides by 100)
        absolute  : raw value (price in toman, eps in toman, ...)
        raw       : string / non-numeric
        derived   : computed internally; not part of raw input

    Consumers:
        - Audit report
        - AI projection (informational)
        - Input validation tools

    Purely read-only. No existing behavior is changed.
    """
    config = ConfigManager.get_instance()
    rules = get_field_rules(config)

    contract = {}
    for name, rule in rules.items():
        input_unit = getattr(rule, "unit_type", None) or "unknown"
        canonical_unit = (
            rule.unit.value if getattr(rule, "unit", None) is not None else "unknown"
        )
        contract[name] = {
            "input_unit": input_unit,
            "canonical_unit": canonical_unit,
            "required": bool(getattr(rule, "required", False)),
            "unit_type": input_unit,
        }
    return contract


def summarize_input_unit_contract():
    """
    Summary of the input-unit contract, useful for audit dashboards.

    Returns a dict of counts per input_unit category.
    """
    contract = get_input_unit_contract()
    summary = {}
    for entry in contract.values():
        key = str(entry.get("input_unit", "unknown"))
        summary[key] = summary.get(key, 0) + 1
    return summary


