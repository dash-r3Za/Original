# economic_regime_engine.py (v1.10 – Runtime Proof for Weight Selection)
"""
موتور تشخیص رژیم اقتصادی ایران و ارائه وزن‌های پویا.

تغییرات این نسخه:
- افزودن فیلدهای جدید به RegimeOutput برای اثبات انتخاب پروفایل و وزن‌های مؤثر
- بازگشت دلیل انتخاب پروفایل از _select_weight_profile
- ثبت رویداد در Runtime Evidence Collector (در صورت وجود)
- تولید trace_id یکتا برای هر ارزیابی
- حفظ تمام قابلیت‌های v1.8
"""


# ✅ F‑26: نسخه خود این فایل برای build_module_versions()
MODULE_VERSION = "v1.10.1"  # app24: F-86 (weight_source sync)
import logging
import uuid
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, Tuple, List

from core_base import ConfigManager

logger = logging.getLogger(__name__)


REQUIRED_MODULES = {
    "profitability",
    "growth",
    "valuation",
    "financial_health",
    "momentum",
}


@dataclass
class RegimeOutput:
    inflation_level: str = "MODERATE"
    market_phase: str = "NEUTRAL"
    fx_regime: str = "STABLE"
    recommended_weight_profile: str = "IRAN_NORMAL"
    weights: Dict[str, float] = field(default_factory=dict)
    weight_source: str = f"economic_regime_engine:IRAN_NORMAL:{MODULE_VERSION}"
    liquidity_regime: Optional[str] = None
    expectation_regime: Optional[str] = None

    # --- فیلدهای Regime Audit ---
    available_inputs: List[str] = field(default_factory=list)
    missing_inputs: List[str] = field(default_factory=list)
    fallback_inputs: List[str] = field(default_factory=list)
    regime_evidence: str = "COMPLETE"
    regime_confidence: str = "HIGH"

    # --- فیلد Data Completeness Audit ---
    input_audit: List[Dict[str, Any]] = field(default_factory=list)

    # --- فیلدهای جدید برای Runtime Proof ---
    effective_weights: Dict[str, float] = field(default_factory=dict)  # وزن‌های مؤثر نهایی
    profile_selection_reason: str = ""          # دلیل انتخاب پروفایل
    applied_to_modules: bool = False            # آیا وزن‌ها به ماژول‌ها اعمال شده‌اند؟
    trace_id: str = ""                          # شناسه یکتای اجرا

    def to_dict(self) -> Dict[str, Any]:
        return {
            "inflation_level": self.inflation_level,
            "market_phase": self.market_phase,
            "fx_regime": self.fx_regime,
            "recommended_weight_profile": self.recommended_weight_profile,
            "weights": self.weights,
            "weight_source": self.weight_source,
            "liquidity_regime": self.liquidity_regime,
            "expectation_regime": self.expectation_regime,
            "available_inputs": self.available_inputs,
            "missing_inputs": self.missing_inputs,
            "fallback_inputs": self.fallback_inputs,
            "regime_evidence": self.regime_evidence,
            "regime_evidence_confident": self.regime_evidence == "COMPLETE",  # PATCH-21
            "regime_confidence": self.regime_confidence,
            "input_audit": self.input_audit,
            "effective_weights": self.effective_weights,
            "profile_selection_reason": self.profile_selection_reason,
            "applied_to_modules": self.applied_to_modules,
            "trace_id": self.trace_id,
        }


class EconomicRegimeEngine:
    """
    موتور تشخیص رژیم اقتصادی.

    سطوح تورم پیاده‌سازی‌شده:
        LOW
        HIGH_INFLATION
        VERY_HIGH_INFLATION

    وزن‌ها از ConfigManager خوانده می‌شوند.
    هیچ fallback داخلی برای weight_profiles وجود ندارد.
    """

    def __init__(
        self,
        config: Optional[ConfigManager] = None,
        runtime_evidence_collector: Optional[Any] = None,  # تزریق اختیاری
    ):
        self.config = config if config else ConfigManager.get_instance()
        self.runtime_evidence_collector = runtime_evidence_collector

        # Thresholdها از Config
        self.inflation_normal_max = self.config.get(
            'economic_regime', 'normal_max_inflation', default=0.20
        )
        # F-170 (app15): fallback synced to core_base DEFAULT_CONFIG
        # (0.60). No runtime change when config supplies value; only
        # affects the theoretical default path.
        self.inflation_very_high_min = self.config.get(
            'economic_regime', 'very_high_min_inflation', default=0.60
        )

        # ✅ اعتبارسنجی ترتیب آستانه‌های تورم
        if not (0 < self.inflation_normal_max < self.inflation_very_high_min):
            raise ValueError(
                "Thresholds must satisfy: 0 < normal_max_inflation < very_high_min_inflation"
            )

        self.market_bull_trend = self.config.get(
            'economic_regime', 'market_bull_trend', default=0.30
        )
        self.market_bubble_trend = self.config.get(
            'economic_regime', 'market_bubble_trend', default=0.60
        )
        self.market_bear_trend = self.config.get(
            'economic_regime', 'market_bear_trend', default=-0.20
        )
        self.market_breadth_high = self.config.get(
            'economic_regime', 'market_breadth_high', default=0.70
        )

        self.fx_stable_max = self.config.get(
            'economic_regime', 'fx_stable_max', default=0.10
        )
        self.fx_volatile_max = self.config.get(
            'economic_regime', 'fx_volatile_max', default=0.30
        )

        # ✅ P2-ERE-003: اعتبارسنجی ترتیب آستانه‌های FX
        if not (0 < self.fx_stable_max < self.fx_volatile_max):
            raise ValueError(
                "FX thresholds must satisfy: 0 < fx_stable_max < fx_volatile_max"
            )

        # ✅ بارگذاری مستقیم از Config بدون fallback
        self.weight_profiles = self.config.get(
            'economic_regime',
            'weight_profiles',
            default=None
        )
        if self.weight_profiles is None:
            raise ValueError(
                "economic_regime.weight_profiles در Config یافت نشد. "
                "این کلید باید در DEFAULT_CONFIG تعریف شده باشد."
            )

        # ✅ اعتبارسنجی وزن‌ها
        self._validate_weight_profiles(self.weight_profiles)

    def _validate_weight_profiles(self, profiles: Dict[str, Dict[str, float]]) -> None:
        if not isinstance(profiles, dict):
            raise ValueError("economic_regime.weight_profiles must be a dict")
        for name, weights in profiles.items():
            if set(weights.keys()) != REQUIRED_MODULES:
                raise ValueError(
                    f"Weight profile '{name}' must contain exactly {sorted(REQUIRED_MODULES)}, "
                    f"got {sorted(weights.keys())}"
                )
            total = sum(weights.values())
            if abs(total - 1.0) > 1e-6:
                raise ValueError(
                    f"Weight profile '{name}' sums to {total}, expected 1.0"
                )
            for mod, w in weights.items():
                if not isinstance(w, (int, float)) or w < 0:
                    raise ValueError(f"Weight for '{mod}' in profile '{name}' is invalid")

    def _classify_inflation(self, annual_inflation: float) -> str:
        if annual_inflation <= self.inflation_normal_max:
            return "LOW"
        if annual_inflation >= self.inflation_very_high_min:
            return "VERY_HIGH_INFLATION"
        return "HIGH_INFLATION"

    def _classify_market_phase(
        self,
        market_trend_12m: Optional[float],
        market_breadth: Optional[float],
    ) -> Tuple[str, List[str]]:
        missing = []
        trend = market_trend_12m
        breadth = market_breadth

        if trend is None:
            missing.append('market_trend_12m')
            trend = 0.0
        if breadth is None:
            missing.append('market_breadth')
            breadth = 0.5

        if trend >= self.market_bubble_trend and breadth > self.market_breadth_high:
            phase = "BUBBLE_RISK"
        elif trend >= self.market_bull_trend:
            phase = "BULL"
        elif trend <= self.market_bear_trend:
            phase = "BEAR"
        else:
            phase = "NEUTRAL"
        return phase, missing

    def _classify_fx_regime(self, fx_change: Optional[float]) -> Tuple[str, List[str]]:
        missing = []
        if fx_change is None:
            missing.append('fx_change')
            return "UNKNOWN", missing
        abs_change = abs(fx_change)
        if abs_change <= self.fx_stable_max:
            return "STABLE", missing
        elif abs_change <= self.fx_volatile_max:
            return "VOLATILE", missing
        else:
            return "CRISIS", missing

    def _select_weight_profile(
        self,
        inflation_level: str,
        market_phase: str,
        fx_regime: str,
    ) -> Tuple[str, Dict[str, float], str]:
        """
        انتخاب پروفایل وزن و بازگرداندن دلیل انتخاب.
        """
        if fx_regime == "CRISIS" or market_phase == "BEAR":
            profile_name = "IRAN_CRISIS"
            reason = "FX_CRISIS_OR_MARKET_BEAR"
        elif market_phase == "BUBBLE_RISK":
            profile_name = "IRAN_BUBBLE"
            reason = "MARKET_BUBBLE_RISK"
        elif inflation_level == "VERY_HIGH_INFLATION":
            profile_name = "IRAN_VERY_HIGH_INFLATION"
            reason = "VERY_HIGH_INFLATION"  # app60_reason_fix: distinct from HIGH
        elif inflation_level == "HIGH_INFLATION":
            profile_name = "IRAN_HIGH_INFLATION"
            reason = "HIGH_INFLATION"
        else:
            profile_name = "IRAN_NORMAL"
            reason = "NORMAL_CONDITIONS"

        if profile_name not in self.weight_profiles:
            raise ValueError(f"Unknown weight profile: {profile_name}")

        weights = dict(self.weight_profiles[profile_name])
        return profile_name, weights, reason

    def _build_input_audit(self, *, annual_inflation, fx_change, market_trend_12m, market_breadth,
                           liquidity_regime, expectation_regime) -> List[Dict[str, Any]]:
        audit = []

        if annual_inflation is not None and isinstance(annual_inflation, (int, float)):
            audit.append({
                "input": "annual_inflation",
                "presence": "PRESENT",
                "source_status": "REAL",
                "value": float(annual_inflation),
                "unit": "ratio",
                "freshness": None,
                "provenance": "argument",
            })
        else:
            audit.append({
                "input": "annual_inflation",
                "presence": "MISSING",
                "source_status": "UNKNOWN",
                "value": None,
                "unit": "ratio",
                "freshness": None,
                "provenance": "argument",
            })

        if market_trend_12m is not None:
            audit.append({
                "input": "market_trend_12m",
                "presence": "PRESENT",
                "source_status": "REAL",
                "value": float(market_trend_12m),
                "unit": "ratio",
                "freshness": None,
                "provenance": "config/argument",
            })
        else:
            audit.append({
                "input": "market_trend_12m",
                "presence": "FALLBACK",
                "source_status": "FALLBACK",
                "value": 0.0,
                "unit": "ratio",
                "freshness": None,
                "provenance": "fallback",
            })

        if market_breadth is not None:
            audit.append({
                "input": "market_breadth",
                "presence": "PRESENT",
                "source_status": "REAL",
                "value": float(market_breadth),
                "unit": "ratio",
                "freshness": None,
                "provenance": "config/argument",
            })
        else:
            audit.append({
                "input": "market_breadth",
                "presence": "FALLBACK",
                "source_status": "FALLBACK",
                "value": 0.5,
                "unit": "ratio",
                "freshness": None,
                "provenance": "fallback",
            })

        if fx_change is not None:
            audit.append({
                "input": "fx_change",
                "presence": "PRESENT",
                "source_status": "REAL",
                "value": float(fx_change),
                "unit": "ratio",
                "freshness": None,
                "provenance": "config/argument",
            })
        else:
            audit.append({
                "input": "fx_change",
                "presence": "FALLBACK",
                "source_status": "FALLBACK",
                "value": None,
                "unit": "ratio",
                "freshness": None,
                "provenance": "fallback",
            })

        if liquidity_regime is not None:
            audit.append({
                "input": "liquidity_regime",
                "presence": "PRESENT",
                "source_status": "REAL",
                "value": liquidity_regime,
                "unit": None,
                "freshness": None,
                "provenance": "argument",
            })

        if expectation_regime is not None:
            audit.append({
                "input": "expectation_regime",
                "presence": "PRESENT",
                "source_status": "REAL",
                "value": expectation_regime,
                "unit": None,
                "freshness": None,
                "provenance": "argument",
            })

        return audit

    def evaluate(
        self,
        annual_inflation: float,
        fx_change: Optional[float] = None,
        market_trend_12m: Optional[float] = None,
        market_breadth: Optional[float] = None,
        liquidity_regime: Optional[str] = None,
        expectation_regime: Optional[str] = None,
    ) -> RegimeOutput:
        inflation_level = self._classify_inflation(annual_inflation)

        available_inputs = ['annual_inflation']
        missing_inputs = []
        fallback_inputs = []

        if market_trend_12m is not None:
            available_inputs.append('market_trend_12m')
        else:
            missing_inputs.append('market_trend_12m')
            fallback_inputs.append('market_trend_12m=0.0 [FALLBACK]')

        if market_breadth is not None:
            available_inputs.append('market_breadth')
        else:
            missing_inputs.append('market_breadth')
            fallback_inputs.append('market_breadth=0.5 [FALLBACK]')

        if fx_change is not None:
            available_inputs.append('fx_change')
        else:
            missing_inputs.append('fx_change')
            fallback_inputs.append('fx_change=UNKNOWN [FALLBACK]')

        if liquidity_regime is not None:
            available_inputs.append('liquidity_regime')
        if expectation_regime is not None:
            available_inputs.append('expectation_regime')

        input_audit = self._build_input_audit(
            annual_inflation=annual_inflation,
            fx_change=fx_change,
            market_trend_12m=market_trend_12m,
            market_breadth=market_breadth,
            liquidity_regime=liquidity_regime,
            expectation_regime=expectation_regime,
        )

        market_phase, missing_market = self._classify_market_phase(market_trend_12m, market_breadth)
        fx_regime, missing_fx = self._classify_fx_regime(fx_change)

        for m in missing_market + missing_fx:
            if m not in missing_inputs:
                missing_inputs.append(m)

        if not missing_inputs:
            regime_evidence = "COMPLETE"
            regime_confidence = "HIGH"
        elif annual_inflation is not None:
            regime_evidence = "PARTIAL"
            regime_confidence = "LOW"
        else:
            regime_evidence = "NONE"
            regime_confidence = "LOW"

        # انتخاب پروفایل و دریافت دلیل
        profile_name, weights, selection_reason = self._select_weight_profile(
            inflation_level, market_phase, fx_regime
        )

        # تولید trace_id یکتا برای این ارزیابی
        trace_id = str(uuid.uuid4())

        # ساخت RegimeOutput با فیلدهای جدید
        regime_output = RegimeOutput(
            inflation_level=inflation_level,
            market_phase=market_phase,
            fx_regime=fx_regime,
            recommended_weight_profile=profile_name,
            weights=weights,
            weight_source=f"economic_regime_engine:{profile_name}:{MODULE_VERSION}",
            liquidity_regime=liquidity_regime,
            expectation_regime=expectation_regime,
            available_inputs=available_inputs,
            missing_inputs=missing_inputs,
            fallback_inputs=fallback_inputs,
            regime_evidence=regime_evidence,
            regime_confidence=regime_confidence,
            input_audit=input_audit,
            # فیلدهای جدید
            effective_weights=weights,  # کپی از وزن‌های انتخابی (بدون تعدیل بیشتر)
            profile_selection_reason=selection_reason,
            applied_to_modules=False,   # در Pipeline بعد از اعمال True می‌شود
            trace_id=trace_id,
        )

        # ثبت رویداد در Runtime Evidence Collector (در صورت وجود)
        if self.runtime_evidence_collector is not None:
            try:
                self.runtime_evidence_collector.add_observation(
                    category="economic_regime",
                    event="profile_selected",
                    details={
                        "profile": regime_output.recommended_weight_profile,
                        "reason": regime_output.profile_selection_reason,
                        "effective_weights": regime_output.effective_weights,
                        "trace_id": regime_output.trace_id,
                    }
                )
            except Exception as e:
                logger.warning("Failed to record evidence: %s", e)

        if missing_inputs:
            logger.info(
                "Economic regime evaluation has missing inputs: %s. Evidence=%s, Confidence=%s",
                missing_inputs, regime_evidence, regime_confidence
            )

        return regime_output


# Singleton (اختیاری)
_regime_engine_singleton: Optional[EconomicRegimeEngine] = None


def get_regime_engine() -> EconomicRegimeEngine:
    global _regime_engine_singleton
    if _regime_engine_singleton is None:
        _regime_engine_singleton = EconomicRegimeEngine()
    return _regime_engine_singleton