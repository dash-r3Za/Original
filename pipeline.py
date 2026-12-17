# pipeline.py (v6.11.87-R15.78 – P0 FIX: WEAK gate conviction + FIX-08 + FIX-15 + F-2)
"""
پایپلاین اصلی FIS – نسخه ۶.۱۱.۸۰-R15.71

اصلاحات این نسخه (R15.66):
- P0 FIX: رفع باگ "WEAK gate conviction out of range".
  علت: round(0.499999, 4) = 0.5 باعث عبور از مرز WEAK/CONDITIONAL می‌شد.
  راه‌حل: تابع _floor_conviction() که همیشه به سمت پایین رُند می‌کند
  (floor به‌جای round)، پس conviction هرگز از مرز بالایی عبور نمی‌کند.
  این رفع، هر سه Gate غیر-FULL را پوشش می‌دهد:
    * WEAK:       floor(0.499999) = 0.4999 < 0.50  ✓
    * CONDITIONAL: floor(0.649999) = 0.6499 < 0.65  ✓
    * NO_VERDICT:  floor(0.399999) = 0.3999 < 0.40  ✓

اصلاحات نسخه ۶.۱۱.۷۴-R15.65 (حفظ‌شده):
- PATCH-04: Flag Star Caps + Top Factors + Canonical Gate in Chain + Base Stars Align
- F‑03: reset dedup_engine در ابتدای Pipeline.run
- همگام‌سازی effect_summary با runtime_collector
"""

import logging
import uuid
import copy
import hashlib
import json
import math
import numpy as np
from datetime import datetime, timezone
from typing import Dict, Optional, List, Any, Set

from core_base import (
    ConfigManager, SmartDataManager, NormalizedStockData, RawStockData,
    ModuleScores, AnalysisResult, FlagItem, Classification, Confidence, Evidence,
    WarningType, FISError, make_serializable,
    is_field_eligible as _is_field_eligible,
    get_eligible_value as _get_eligible_value,
    get_field_eligibility_details,
    FieldLineageRecord,
    RISK_TO_STAR_CAP,
    SYSTEM_BUILD_ID,  # app4: model identity
)
from field_rules import get_field_rules
from data_validator import DataValidator
from derived_metrics import MetricsCalculator, DerivedMetrics
from analyzers import (
    ValuationAnalyzer, ProfitabilityAnalyzer, GrowthAnalyzer,
    FinancialHealthAnalyzer, MomentumAnalyzer
)
from engines_part1 import (
    EvidenceEngine, PolicyEngine, FlagEngine, ClassificationEngine,
)
from engines_part2 import (
    RiskEngine, ConstraintEngine, RecommendationEngine, SummaryGenerator
)
from internal_validator import InternalValidator, ValidationError
from narrative_engine import NarrativeEngine
from confidence_manager import ConfidenceManager
from score_engine import ScoreEngine
from interaction_engine import InteractionEngine
from decision_contract import recommendation_to_grade
from runtime_evidence_collector import get_runtime_collector, reset_runtime_collector
from economic_regime_engine import EconomicRegimeEngine
from bubble_risk_engine import BubbleRiskEngine, BubbleRiskOutput
from pre_priced_growth_engine import PrePricedGrowthEngine, PrePricedGrowthOutput
from threshold_manager import ThresholdManager

# ===== New imports for Effect Governance =====
from factor_registry import FactorRegistry, FactorEvent
from deduplication_engine import DeduplicationEngine
from effect_ledger import EffectLedger

logger = logging.getLogger(__name__)

# ✅ F‑40: نسخه خود این فایل
# app137: patch history (post-v6.11.77)
#   v6.11.78-R15.69  + app126 (period_key microsecond fallback)
#                    + app127 (persist diagnostic count log)
# app149: patch history (post-v6.11.78)
#   v6.11.79-R15.70  + app146 (capture finalize/canonical_gate values)
#                    + app147 (emit after_finalize + after_canonical_gate)
#                    closes F-2 (score_pipeline completeness)
MODULE_VERSION = "v6.11.94-R15.85-B2.10-EVIDENCE-GATE"  # Patch15: reject noncanonical explicit monthly keys

# =============================================================================
# ✅ P0 FIX (R15.66): Floor instead of Round for conviction
# =============================================================================
def _floor_conviction(v: float, places: int = 4) -> float:
    """
    P0 FIX: Floor conviction to N decimal places instead of round().

    چرا: round(0.499999, 4) = 0.5، که از مرز WEAK/CONDITIONAL (0.50) عبور
    می‌کند و در orchestrator خطای "P0: WEAK gate conviction out of range"
    می‌دهد. تابع floor تضمین می‌کند که هیچ‌وقت از مرز عبور نکنیم.

    مثال:
        round(0.499999, 4)            = 0.5     ← BUG
        _floor_conviction(0.499999)   = 0.4999  ← safe

    این تابع idempotent است برای مقادیری که از قبل floor شده‌اند.
    """
    if v is None:
        return None
    try:
        factor = 10 ** places
        floored = math.floor(float(v) * factor) / factor
        return max(0.0, min(1.0, floored))
    except (TypeError, ValueError):
        return v

def _cfg(config: ConfigManager, *keys, default=None):
    return config.get(*keys, default=default)

class Pipeline:
    # ثابت کلاس برای ترتیب اجرای اثرات
    # ✅ PATCH-04 FIX (ARCH-002): canonical_gate رسماً در Chain ثبت شد
    CANONICAL_EFFECT_CHAIN = [
        "module_scores",
        "policy",
        "interaction",
        "flags",
        "missing_data",
        "risk",
        "growth_recovery",
        "opportunity_booster",
        "constraint",
        "finalize",
        "canonical_gate",
        "recommendation"
    ]

    # app12 / ISSUE-06: per-stage authority classification.
    # Values:
    #   SCORE      — this stage directly modifies final_score
    #   POLICY     — this stage modifies stars/recommendation, not final_score
    #   DIAGNOSTIC — this stage observes only; no score or decision effect
    #   SAFETY     — this stage can veto (block) the decision
    # Reference: DECISION_SEMANTICS.md PART E + Decision-1=B + Decision-2=B
    STAGE_AUTHORITY = {
        "module_scores":       "SCORE",
        "policy":              "SCORE",
        "interaction":         "DIAGNOSTIC",
        "flags":               "DIAGNOSTIC",
        "missing_data":        "SCORE",
        "risk":                "SCORE",
        "growth_recovery":     "SCORE",
        "opportunity_booster": "POLICY",
        "constraint":          "POLICY",
        "finalize":            "SCORE",
        "canonical_gate":      "POLICY",
        "recommendation":      "POLICY",
    }

    def __init__(self, config: Optional[Dict] = None, annual_inflation: Optional[float] = None,
                 disabled_modules: Optional[List[str]] = None):
        if config is not None:
            self.config = ConfigManager.get_instance(config_dict=config, force_reload=True)
        else:
            self.config = ConfigManager.get_instance()

        self.annual_inflation = self.config.get_annual_inflation(annual_inflation)
        self.monthly_inflation = (1 + self.annual_inflation) ** (1 / 12) - 1

        self.disabled_modules: Set[str] = set(disabled_modules or [])

        # استفاده از ثابت کلاس به‌جای Config
        self.effect_chain_order = self.CANONICAL_EFFECT_CHAIN

        field_rules = get_field_rules(self.config)
        self.data_manager = SmartDataManager(
            config=self.config,
            field_rules=field_rules,
            annual_inflation=self.annual_inflation,
        )

        self.data_validator = DataValidator()
        self.metrics_calc = MetricsCalculator(self.annual_inflation, config=self.config)

        self.evidence_engine = EvidenceEngine(
            monthly_inflation=self.monthly_inflation,
            annual_inflation=self.annual_inflation
        )
        self.policy_engine = PolicyEngine(annual_inflation=self.annual_inflation)
        self.flag_engine = FlagEngine(annual_inflation=self.annual_inflation)
        self.classification_engine = ClassificationEngine(annual_inflation=self.annual_inflation)
        self.risk_engine = RiskEngine()
        self.constraint_engine = ConstraintEngine()
        self.recommendation_engine = RecommendationEngine()
        self.summary_generator = SummaryGenerator()
        self.narrative_engine = NarrativeEngine()
        self.validator = InternalValidator()

        self.regime_engine = EconomicRegimeEngine(self.config)
        self.bubble_risk_engine = BubbleRiskEngine()
        self.pre_priced_growth_engine = PrePricedGrowthEngine()

        self.tm = ThresholdManager()

        self.gate_thresholds = {
            "FULL": self._normalize_gate_threshold(
                self.tm.get_value("THR_GATE_FULL", default=0.65)
            ),
            "CONDITIONAL": self._normalize_gate_threshold(
                self.tm.get_value("THR_GATE_CONDITIONAL", default=0.50)
            ),
            "WEAK": self._normalize_gate_threshold(
                self.tm.get_value("THR_GATE_WEAK_BOUNDARY", default=0.40)
            ),
            "NO_VERDICT": self._normalize_gate_threshold(
                self.tm.get_value("THR_GATE_WEAK_BOUNDARY", default=0.40)
            ),
        }
        self.data_trust_gate_threshold = self.tm.get_value(
            "THR_DATA_TRUST_GATE_THRESHOLD", default=60.0
        )
        logger.info(f"Gate thresholds (0..1): {self.gate_thresholds}")

        self.data_risk_gate_policy = self.config.get(
            'risk_engine', 'data_risk_gate_policy', default='none'
        )
        self.data_risk_high_gate = self.config.get(
            'risk_engine', 'data_risk_high_gate', default='CONDITIONAL'
        )
        self.data_risk_critical_gate = self.config.get(
            'risk_engine', 'data_risk_critical_gate', default='WEAK'
        )
        logger.info(f"Data Risk Gate Policy: {self.data_risk_gate_policy}")

        self.gr_profit_score_min = self.config.get('pipeline', 'growth_recovery', 'profit_score_min', default=60)
        self.gr_health_min = self.config.get('pipeline', 'growth_recovery', 'health_min', default=60)
        self.gr_growth_max = self.config.get('pipeline', 'growth_recovery', 'growth_max', default=40)
        self.gr_bonus = self.config.get('pipeline', 'growth_recovery', 'bonus', default=5)
        self.gr_cfo_min = self.config.get('pipeline', 'growth_recovery', 'cfo_min', default=0.05)
        self.gr_val_min = self.config.get('pipeline', 'growth_recovery', 'val_min', default=30)
        self.gr_health_low = self.config.get('pipeline', 'growth_recovery', 'health_low', default=55)
        self.gr_health_high = self.config.get('pipeline', 'growth_recovery', 'health_high', default=65)
        self.gr_max_recovery_ratio = self.config.get('pipeline', 'growth_recovery', 'max_recovery_ratio', default=0.4)

        self.opp_booster_pe_max = self.config.get('pipeline', 'opportunity_booster', 'pe_max', default=50)
        self.opp_booster_ev_ebit_max = self.config.get('pipeline', 'opportunity_booster', 'ev_ebit_max', default=100)
        self.opp_booster_min_cash_conv = self.config.get('pipeline', 'opportunity_booster', 'min_cash_conversion', default=0.5)
        self.opp_booster_conditional_cash_conv = self.config.get('pipeline', 'opportunity_booster', 'conditional_cash_conversion', default=0.35)
        self.opp_booster_max_debt_pressure = self.config.get('pipeline', 'opportunity_booster', 'max_debt_pressure', default=5.0)
        self.opp_booster_min_confidence = self.config.get('pipeline', 'opportunity_booster', 'min_confidence', default=60.0)
        self.opp_booster_min_breadth = self.config.get('pipeline', 'opportunity_booster', 'min_breadth', default=60.0)
        self.opp_booster_min_data_trust = self.config.get('pipeline', 'opportunity_booster', 'min_data_trust', default=70.0)
        self.opp_booster_min_growth_consistency = self.config.get('pipeline', 'opportunity_booster', 'min_growth_consistency', default=0.4)
        self.opp_missing_policy = self.config.get('pipeline', 'opportunity_booster', 'missing_policy', default='neutral')
        self.opp_booster_policy = self.config.get('pipeline', 'opportunity_booster', 'booster_policy', default='diagnostic_only')
        self.opp_booster_pe_low = self.config.get('pipeline', 'opportunity_booster', 'pe_low', default=5.0)
        self.opp_booster_pe_low_bonus = self.config.get('pipeline', 'opportunity_booster', 'pe_low_bonus', default=0.05)

        self.confidence_weights = self.config.get(
            'pipeline', 'confidence_weights',
            default={"mean_score": 0.5, "data_trust": 0.3, "stability": 0.2}
        )
        self.stability_std_multiplier = self.config.get('pipeline', 'stability_std_multiplier', default=3.0)
        self.stability_mean_divisor = self.config.get('pipeline', 'stability_mean_divisor', default=50.0)
        self.stability_coverage_factor = self.config.get('pipeline', 'stability_coverage_factor', default=0.5)

        self.breadth_cov_threshold = self.config.get('pipeline', 'breadth', 'coverage_threshold', default=0.5)
        self.breadth_above_60 = self.config.get('pipeline', 'breadth', 'above_60', default=60)
        self.breadth_above_50 = self.config.get('pipeline', 'breadth', 'above_50', default=50)
        self.breadth_scores = self.config.get('pipeline', 'breadth', 'scores', default={
            "all_strong": 100,
            "one_missing": 85,
            "two_missing": 70,
            "three_missing": 55,
            "poor": 40,
            "partial_all_strong": 100,
            "partial_half_strong": 70,
            "partial_poor": 40,
        })

        self.runtime_collector = get_runtime_collector()

        # FIX-01 (audit-2026-09-30): wire runtime_collector into
        # ConfigManager so config-level fallbacks propagate to
        # runtime_evidence.
        self.config.set_runtime_collector(self.runtime_collector)
        # FIX-01b (audit-2026-09-30): wire runtime_collector into
        # SmartDataManager so field-level fallbacks (e.g.
        # PE_INDUSTRY_DEFAULT created during validate_and_clean)
        # are ALSO recorded into runtime_evidence.fallbacks.
        self.data_manager.runtime_collector = self.runtime_collector

        # ===== Effect Governance: ساخت FactorRegistry با وابستگی‌ها =====
        self.effect_ledger = EffectLedger()
        self.dedup_engine = DeduplicationEngine(effect_ledger=self.effect_ledger)
        self.factor_registry = FactorRegistry(
            dedup_engine=self.dedup_engine,
            effect_ledger=self.effect_ledger,
            runtime_collector=self.runtime_collector
        )

        # FIX-2 (v3): InteractionEngine needs FactorRegistry,
        # EffectLedger, DedupEngine, and RuntimeCollector to exist first.
        self.interaction_engine = InteractionEngine(
            annual_inflation=self.annual_inflation,
            factor_registry=self.factor_registry,
            effect_ledger=self.effect_ledger,
            deduplication_engine=self.dedup_engine,
            runtime_collector=self.runtime_collector,
        )

    def _normalize_gate_threshold(self, value):
        try:
            v = float(value)
        except (TypeError, ValueError):
            return 0.65
        if v > 1.0:
            return v / 100.0
        return max(0.0, min(1.0, v))

    def _clear_ineligible_fields_in_cleaned(self, cleaned_data: NormalizedStockData):
        if not hasattr(cleaned_data, '_lineage'):
            return

        for field_name, lineage in cleaned_data._lineage.items():
            if not hasattr(cleaned_data, field_name):
                continue
            if (lineage.data_status in ("BLOCKED", "CENSORED", "AMBIGUOUS_UNIT") or
                not lineage.scoring_eligibility):
                setattr(cleaned_data, field_name, None)
                # PATCH-02: prevent anomaly leakage via lineage (mirror of PATCH-01)
                lineage.final_value = None
                lineage.scoring_input = None
                lineage.effective_scoring_input = None

    def _gate_rule(self, gate: str) -> str:
        rules = {
            "FULL": f"conviction >= {self.gate_thresholds['FULL']:.2f}",
            "CONDITIONAL": f"{self.gate_thresholds['CONDITIONAL']:.2f} <= conviction < {self.gate_thresholds['FULL']:.2f}",
            "WEAK": f"{self.gate_thresholds['WEAK']:.2f} <= conviction < {self.gate_thresholds['CONDITIONAL']:.2f}",
            "NO_VERDICT": f"conviction < {self.gate_thresholds['WEAK']:.2f}"
        }
        return rules.get(gate, "unknown")

    def _build_decision_constraints(self, *,
                                    recommendation_initial: str,
                                    recommendation_final: str,
                                    smart_rules_result: dict,
                                    constraint_result: dict,
                                    flag_rec_cap: int,
                                    gate: str,
                                    stars_final: int,
                                    base_stars: Optional[int],
                                    max_allowed_stars: int,
                                    limiting_reasons: list) -> List[Dict[str, Any]]:
        constraints = []
        if gate == "NO_VERDICT":
            constraints.append({
                "rule": "confidence_gate",
                "effect": "blocks_strong_action",
                "source": "DecisionEngine",
                "detail": f"gate={gate}"
            })
        for rule in smart_rules_result.get('rules_applied', []):
            constraints.append({
                "rule": rule.get('rule', 'smart_rule'),
                "effect": "star_cap",
                "source": "RecommendationEngine",
                "detail": rule.get('reason', '')
            })
        # app218 / P1-02: surface every smart rule that carried a
        # numeric cap < 5, including implicit ones not echoed
        # in rules_applied. Preserves attribution for stars.
        for _tr in smart_rules_result.get('smart_rule_trace', []) or []:
            if not isinstance(_tr, dict):
                continue
            _before = _tr.get('before')
            _after = _tr.get('after')
            if not isinstance(_after, int):
                continue
            if _after >= 5:
                continue
            if _before is not None and _after >= _before:
                continue
            constraints.append({
                "rule": _tr.get('rule_id', 'smart_rule'),
                "effect": "star_cap",
                "source": "RecommendationEngine.smart_rule_trace",
                "detail": "cap={} (before={})".format(
                    _after, _before),
                "cap": _after,
            })
        for c in constraint_result.get('applied_constraints', []):
            constraints.append({
                "rule": c.get('name', 'constraint'),
                "effect": "star_cap",
                "source": "ConstraintEngine",
                "detail": c.get('reason', '')
            })
        if flag_rec_cap < 5:
            constraints.append({
                "rule": "flag_based_cap",
                "effect": "star_cap",
                "source": "FlagEngine",
                "detail": f"flag_max_cap={flag_rec_cap}"
            })
        if recommendation_initial in ("strong_buy", "buy") and recommendation_final != recommendation_initial:
            constraints.append({
                "rule": "star_based_recommendation_downgrade",
                "effect": "downgrades_recommendation",
                "source": "DecisionEngine",
                "detail": f"initial={recommendation_initial}, final={recommendation_final}, stars={stars_final}"
            })
        # app218 / P2-18: surface cap_candidates from
        # decision_trace.cap_resolution when provided. This
        # closes the gap where a star_cap was applied but no
        # entry appeared in constraints.
        try:
            _dt_local = getattr(self, '_last_decision_trace', None)
            _cap_res = None
            if isinstance(_dt_local, dict):
                _cap_res = _dt_local.get('cap_resolution')
            if isinstance(_cap_res, dict):
                _cands = _cap_res.get('cap_candidates') or {}
                _srcs = _cap_res.get('limiting_sources') or []
                _seen = {c.get('rule') for c in constraints}
                for _src in _srcs:
                    _cap_val = _cands.get(_src)
                    if not isinstance(_cap_val, int):
                        continue
                    if _cap_val >= 5:
                        continue
                    _rule_id = 'cap_resolution:' + str(_src)
                    if _rule_id in _seen:
                        continue
                    constraints.append({
                        "rule": _rule_id,
                        "effect": "star_cap",
                        "source": "decision_trace.cap_resolution",
                        "detail": "source={}, cap={}".format(
                            _src, _cap_val),
                        "cap": _cap_val,
                    })
                    _seen.add(_rule_id)
        except Exception:
            pass

        if not constraints:
            constraints.append({
                "rule": "no_constraints",
                "effect": "none",
                "source": "DecisionEngine",
                "detail": "decision unrestricted"
            })
        return constraints

    def _build_decision_gate_trace(self, *, conviction: float, gate: str,
                                   conviction_gate_threshold: float,
                                   risk_level: str,
                                   data_trust: float,
                                   smart_rules_result: dict,
                                   constraint_result: dict,
                                   flag_rec_cap: int) -> List[Dict[str, Any]]:
        trace = []

        if not isinstance(data_trust, (int, float)):
            data_trust = 0.0
        if not np.isfinite(data_trust):
            data_trust = 0.0

        if gate == "NO_VERDICT":
            conviction_passed = False
            conviction_reason = "CONVICTION_BELOW_THRESHOLD"
        else:
            conviction_passed = True
            conviction_reason = "CONVICTION_OK"

        trace.append({
            "gate_id": "CONVICTION_GATE",
            "input": round(conviction, 4),
            "threshold": round(conviction_gate_threshold, 6),
            "operator": ">=" if gate != "NO_VERDICT" else "<",
            "passed": conviction_passed,
            "blocking": not conviction_passed,
            "reason_code": conviction_reason,
            "detail": f"conviction={conviction:.3f}"
        })

        # L5-01 (2026-11-01): RiskEngine returns Capitalized levels
        # ("Critical"/"High"/...), but the old comparison used
        # `risk_level != "critical"`. That bug made RISK_GATE say
        # passed=True for risk_level="Critical". Two-part fix:
        #   1. normalize to lowercase for the observation check
        #   2. blocking stays False: critical risk yields
        #      recommendation=sell via APP70 (see pipeline.run), not
        #      decision_usable=False. A sell signal IS a valid
        #      decision; blocking would strip it and leave the user
        #      with NO_VERDICT instead of "sell".
        _risk_key_5 = str(risk_level).strip().lower()
        risk_passed = _risk_key_5 != "critical"
        trace.append({
            "gate_id": "RISK_GATE",
            "input": risk_level,
            "threshold": "critical",
            "operator": "not critical",
            "passed": risk_passed,
            "blocking": False,
            "reason_code": (
                "RISK_CRITICAL_OBSERVED" if not risk_passed else "RISK_OK"
            ),
            "detail": f"risk_level={risk_level}",
            "policy_note": (
                "critical risk -> recommendation=sell via APP70 "
                "force-sell; does NOT set decision_usable=False"
                if not risk_passed else None
            ),
        })

        data_passed = data_trust >= self.data_trust_gate_threshold
        trace.append({
            "gate_id": "DATA_TRUST_GATE",
            "input": round(data_trust, 6),
            "threshold": self.data_trust_gate_threshold,
            "operator": ">=",
            "passed": data_passed,
            "blocking": not data_passed,
            "reason_code": "DATA_TRUST_LOW" if not data_passed else "DATA_TRUST_OK",
            "detail": f"data_trust={data_trust:.1f}"
        })

        smart_max_stars = smart_rules_result.get('max_stars', 5)
        smart_passed = smart_max_stars > 0
        trace.append({
            "gate_id": "SMART_RULES_GATE",
            "input": smart_max_stars,
            "threshold": 0,
            "operator": ">",
            "passed": smart_passed,
            "blocking": not smart_passed,
            "reason_code": "SMART_RULES_BLOCK" if not smart_passed else "SMART_RULES_OK",
            "detail": f"max_stars={smart_max_stars}"
        })

        constraint_max_stars = constraint_result.get('max_stars', 5)
        constraint_passed = constraint_max_stars > 0
        trace.append({
            "gate_id": "CONSTRAINT_GATE",
            "input": constraint_max_stars,
            "threshold": 0,
            "operator": ">",
            "passed": constraint_passed,
            "blocking": not constraint_passed,
            "reason_code": "CONSTRAINT_BLOCK" if not constraint_passed else "CONSTRAINT_OK",
            "detail": f"max_stars={constraint_max_stars}"
        })

        flag_passed = flag_rec_cap > 0
        trace.append({
            "gate_id": "FLAG_GATE",
            "input": flag_rec_cap,
            "threshold": 0,
            "operator": ">",
            "passed": flag_passed,
            "blocking": not flag_passed,
            "reason_code": "FLAG_BLOCK" if not flag_passed else "FLAG_OK",
            "detail": f"flag_max_cap={flag_rec_cap}"
        })

        return trace

    def _apply_canonical_gate(self, score: float, cleaned_data: NormalizedStockData, trace: list) -> float:
        # ✅ PATCH-39b (ARCH-015) — Canonical Score Finalization Gate.
        #
        # ─── Status: OPTIONAL / currently disabled by default ───
        #
        # Behaviour matrix:
        #   strict_blocked_policy=True  (default) + penalty_enabled=False (default)
        #       → only logs a warning when blocked fields exist; no score change
        #   strict_blocked_policy=True  + penalty_enabled=True (opt-in)
        #       → applies a fixed penalty (config) for blocked fields
        #   strict_blocked_policy=False
        #       → does nothing, logs a warning
        #
        # Current default behaviour = no score mutation.
        # The penalty branch is kept for opt-in hardening scenarios and
        # will only be activated via explicit config:
        #     pipeline.canonical_gate.blocked_penalty_enabled = True
        #
        # Any new behaviour MUST go through the canonical effect chain
        # (see CANONICAL_EFFECT_CHAIN) and register a FactorEvent. The
        # penalty branch below already complies.
        #
        # Reference: AUDIT_REPORT.md #ARCH-015.
        if not (0.0 <= score <= 100.0):
            raise FISError(f"Invalid final score before canonical gate: {score}")
        blocked_fields = []
        if hasattr(cleaned_data, '_lineage'):
            for field_name, lineage in cleaned_data._lineage.items():
                if lineage.data_status == "BLOCKED":
                    blocked_fields.append(field_name)
        strict_policy = self.config.get('pipeline', 'canonical_gate', 'strict_blocked_policy', default=True)
        penalty_enabled = self.config.get('pipeline', 'canonical_gate', 'blocked_penalty_enabled', default=False)
        penalty = self.config.get('pipeline', 'canonical_gate', 'blocked_penalty', default=5.0)
        # F0-2a (v3): single canonical init; F0-2e added score_before/after/changed
        self._last_canonical_gate_status = {
            "strict_blocked_policy": bool(strict_policy),
            "blocked_penalty_enabled": bool(penalty_enabled),
            "blocked_fields_detected": len(blocked_fields),
            "penalty_applied": False,
            "penalty_value": None,
            "score_before": float(score),
            "score_after": None,
            "score_changed": False,
            "source_location": "pipeline.py::_apply_canonical_gate",
        }
        if not blocked_fields:
            return score
        if strict_policy and penalty_enabled:
            adjusted_score = max(0.0, score - penalty)
            delta = adjusted_score - score
            if delta != 0.0:
                trace.append({
                    'stage': 'canonical_gate',
                    'before': round(score, 6),
                    'modifier': round(delta, 6),
                    'delta': round(delta, 6),
                    'after': round(adjusted_score, 6),
                    'modifier_type': 'absolute',
                    'modifier_value': round(delta, 6),
                    'reason': f"Canonical Gate: blocked fields penalty ({len(blocked_fields)} fields: {', '.join(blocked_fields[:5])})",
                    'reason_code': 'CANONICAL_GATE_PENALTY',
                    'factor_id': 'CANONICAL_GATE',
                    'calculation_id': str(uuid.uuid4()),
                    'blocked_fields': blocked_fields,
                })

                # ✅ Patch 9: ثبت Effect رسمی برای Canonical Gate
                try:
                    _gate_event = FactorEvent(
                        factor_name="canonical_gate_penalty",
                        channel="pipeline",
                        owner="Pipeline",
                        effect=delta,
                        dedup_group="canonical_gate",
                        role="decision_grade",
                        source="pipeline",
                        source_type="policy_mechanical",
                        direction="negative" if delta < 0 else "positive",
                        severity="major",
                    )
                    _gate_trace_id = self.factor_registry.register_pending(_gate_event)
                    if _gate_event.status != "rejected":
                        _gate_event.mark_score_applied(score, adjusted_score, target_field="canonical_gate_score")
                        self.factor_registry.mark_applied(_gate_trace_id)
                    else:
                        logger.warning(
                            f"Patch 9: canonical_gate event rejected by dedup "
                            f"(trace_id={_gate_trace_id})"
                        )
                except Exception as _e:
                    logger.error(
                        f"Patch 9: failed to register canonical_gate FactorEvent: {_e}",
                        exc_info=True,
                    )

                self._last_canonical_gate_status["penalty_applied"] = True
                self._last_canonical_gate_status["penalty_value"] = float(penalty)
                self._last_canonical_gate_status["score_after"] = float(adjusted_score)
                self._last_canonical_gate_status["score_changed"] = True
                logger.warning(f"Canonical gate applied penalty of {penalty} for blocked fields: {blocked_fields}")
                return adjusted_score
        else:
            logger.warning(f"Canonical gate: blocked fields present but penalty not applied (strict={strict_policy}, penalty_enabled={penalty_enabled}). Blocked fields: {blocked_fields}")
        return score

    def _reconcile_classification_recommendation(self, classification_label, recommendation, stars, max_allowed_stars, classification_membership=0.5):
        """
        تطبیق classification با recommendation و اعمال سقف ستاره.
        """
        classification_to_recommendation = {
            'strong_buy': 'strong_buy', 'buy': 'buy', 'near_buy': 'buy',
            'watchlist': 'hold', 'hold': 'hold', 'neutral': 'hold',
            'reduce': 'reduce', 'sell': 'sell', 'risk': 'sell', 'strong_sell': 'sell',
        }
        if classification_label is not None:
            label_str = str(classification_label).strip().lower().replace(' ', '_').replace('-', '_')
            mapped_recommendation = classification_to_recommendation.get(label_str)
            # BUG-03 FIX: dead branch removed. The 'special' dict was a
            # strict subset of classification_to_recommendation, so the
            # outer None-check was unreachable (primary .get() already
            # found those keys) and the inner not-None-check was
            # unreachable for all other keys. The previously-live else
            # branch is now the sole path.
            if mapped_recommendation is not None:
                rec_rank = {'strong_buy': 5, 'buy': 4, 'hold_cautious': 3, 'hold': 2, 'reduce': 1, 'sell': 0}
                current_rank = rec_rank.get(recommendation, -1)
                mapped_rank = rec_rank.get(mapped_recommendation, -1)
                if mapped_rank > current_rank:
                    logger.info(f"Reconciled classification '{classification_label}' to recommendation '{mapped_recommendation}' (stars unchanged: {stars})")
                    recommendation = mapped_recommendation
                elif mapped_rank < current_rank:
                    if classification_membership > 0.7:
                        logger.info(f"Downgraded recommendation from '{recommendation}' to '{mapped_recommendation}' due to strong classification '{classification_label}' (membership={classification_membership:.2f})")
                        recommendation = mapped_recommendation
                    else:
                        logger.warning(f"Classification '{classification_label}' is weaker than recommendation '{recommendation}'. Keeping recommendation (membership={classification_membership:.2f}).")

        # ===== P0 FIX: اعمال سقف ستاره و تنظیم توصیه =====
        stars = min(stars, max_allowed_stars)

        rec_rank = {'strong_buy':5, 'buy':4, 'hold_cautious':3, 'hold':2, 'reduce':1, 'sell':0}
        star_to_rec = {0:'sell', 1:'reduce', 2:'hold', 3:'hold_cautious', 4:'buy', 5:'strong_buy'}
        if rec_rank.get(recommendation, 2) > stars:
            recommendation = star_to_rec.get(stars, 'hold')

        return recommendation, stars

    def _register_trend_signals(self, factor_registry: FactorRegistry, trend_state: Dict[str, Any]) -> None:
        if not trend_state:
            return
        for key, value in trend_state.items():
            if value is None:
                continue
            if isinstance(value, bool):
                if value:
                    factor_registry.register_trend_signal(signal_name=key, signal_value=value)
            elif isinstance(value, str):
                if value != 'stable':
                    factor_registry.register_trend_signal(signal_name=f"{key}_{value}", signal_value=value)
            else:
                factor_registry.register_trend_signal(signal_name=key, signal_value=value)

    def _compute_base_stars(self, final_score: float, smart_rules_result: dict) -> int:
        # ✅ PATCH-04 FIX (ARCH-005): استفاده از threshold های RecommendationEngine
        # این هم‌راستایی با star_thresholds را تضمین می‌کند و
        # observations مربوط به THR_STARS_* را نیز ثبت می‌کند.
        base = self.recommendation_engine._score_to_stars(final_score)
        smart_max = smart_rules_result.get('max_stars', 5)
        base = min(base, smart_max)
        return max(0, min(5, base))

    def _enrich_narrative_dict(self, narrative_dict: Dict[str, Any],
                                module_scores_dict: Dict[str, Any],
                                result: AnalysisResult,
                                risk_components: List[Dict[str, Any]],
                                flag_impacts_list: List[Any]) -> None:
        """✅ F‑02: Enrich narrative dict with top_positive / top_negative / key_risks."""
        # ----- top_positive / top_negative -----
        if not narrative_dict.get('top_positive') or not narrative_dict.get('top_negative'):
            sorted_modules = []
            for mod_name, mod_data in (module_scores_dict or {}).items():
                if isinstance(mod_data, dict):
                    score = mod_data.get('score')
                else:
                    score = mod_data
                if score is None:
                    continue
                try:
                    score = float(score)
                except (TypeError, ValueError):
                    continue
                if np.isfinite(score):
                    sorted_modules.append((mod_name, score))

            sorted_modules.sort(key=lambda x: x[1], reverse=True)

            if not narrative_dict.get('top_positive') and sorted_modules:
                narrative_dict['top_positive'] = [
                    {"text": f"{name}: {score:.1f}", "source": "module_scores",
                     "module": name, "score": round(score, 2)}
                    for name, score in sorted_modules[:2]
                ]
            if not narrative_dict.get('top_negative') and sorted_modules:
                narrative_dict['top_negative'] = [
                    {"text": f"{name}: {score:.1f}", "source": "module_scores",
                     "module": name, "score": round(score, 2)}
                    for name, score in sorted_modules[-2:][::-1]
                ]

        # ----- key_risks -----
        if not narrative_dict.get('key_risks'):
            key_risks = []

            for comp in (risk_components or []):
                if not isinstance(comp, dict):
                    continue
                dedup_status = comp.get('dedup_status')
                final_effect = comp.get('final_effect', 0)
                level = comp.get('level')
                if dedup_status in ('applied', 'DEDUP_APPLIED') and final_effect not in (0, None):
                    key_risks.append({
                        "text": f"{comp.get('component_name', comp.get('name', 'unknown'))}: "
                                f"{comp.get('component_score', 0):.1f}/100",
                        "source": "risk_components",
                        "level": level,
                    })
                elif level in ('high', 'critical'):
                    key_risks.append({
                        "text": f"{comp.get('component_name', comp.get('name', 'unknown'))} "
                                f"at level {level}",
                        "source": "risk_components",
                        "level": level,
                    })

            for flag in (flag_impacts_list or []):
                severity = getattr(flag, 'severity', None)
                if severity is None and isinstance(flag, dict):
                    severity = flag.get('severity')
                if severity in ('major', 'critical'):
                    flag_name = getattr(flag, 'flag', None) if not isinstance(flag, dict) else flag.get('flag')
                    key_risks.append({
                        "text": f"{flag_name} (severity: {severity})",
                        "source": "flags",
                        "severity": severity,
                    })

            narrative_dict['key_risks'] = key_risks

    # =========================================================================
    # ✅ F‑03 FIX: helper برای reset کردن dedup_engine بین نمادها
    # =========================================================================
    def _reset_dedup_engine(self, scope_id: str = "default") -> None:
        """
        F1-3b + app14c: reset every dedup_engine in the pipeline graph.

        app14c extends the reset to cover:
          - self.dedup_engine
          - self.risk_engine.dedup_engine          (own instance)
          - self.risk_engine.factor_registry.dedup_engine
                                                    (separate instance)
          - self.interaction_engine.deduplication_engine
                                                    (already shared)

        Idempotent: engines already reset (same object) are visited once.
        This closes the leak that caused symbol 2+ in a portfolio to
        wrongly reject one FactorEvent per additional symbol.
        """
        _seen = set()

        def _reset_one(eng):
            if eng is None or id(eng) in _seen:
                return
            _seen.add(id(eng))
            if hasattr(eng, "reset"):
                try:
                    eng.reset(scope_id=scope_id)
                except Exception as _e:
                    logger.warning(
                        "app14c: failed to reset %s: %s",
                        type(eng).__name__, _e,
                    )

        # app16: reset dedup_engines AND effect_ledgers reachable
        # from the pipeline graph.
        def _reset_ledger(led):
            if led is None or id(led) in _seen:
                return
            _seen.add(id(led))
            if hasattr(led, "reset"):
                try:
                    led.reset()
                except Exception as _e:
                    logger.warning(
                        "app16: failed to reset %s: %s",
                        type(led).__name__, _e,
                    )

        _reset_one(getattr(self, "dedup_engine", None))
        _reset_ledger(getattr(self, "effect_ledger", None))
        _re = getattr(self, "risk_engine", None)
        if _re is not None:
            _reset_one(getattr(_re, "dedup_engine", None))
            _reset_ledger(getattr(_re, "effect_ledger", None))
            _fr = getattr(_re, "factor_registry", None)
            if _fr is not None:
                _reset_one(getattr(_fr, "dedup_engine", None))
                _reset_ledger(getattr(_fr, "effect_ledger", None))
        _ie = getattr(self, "interaction_engine", None)
        if _ie is not None:
            _reset_one(getattr(_ie, "deduplication_engine", None))
            _reset_ledger(getattr(_ie, "effect_ledger", None))

        logger.debug(
            "app14c: reset %d dedup_engine instance(s) (scope_id=%r)",
            len(_seen), scope_id,
        )

    def run(self, raw_data: RawStockData) -> AnalysisResult:
        score_engine = None
        try:
            # ===== P0 FIX: ریست کامل state =====
            self.current_symbol = None
            self.cached_metrics = None
            self._phase3_failed = False  # U1: per-run reset
            # F-149 (app6): reset canonical_gate status to avoid stale
            # value from a previous run that may have crashed before
            # setting it. _apply_canonical_gate sets it during the run.
            self._last_canonical_gate_status = None

            reset_runtime_collector()

            # ✅ B-1-PROP (Phase B): compute input_hash FIRST, then register
            # run-scoped trace_id on the runtime collector. Rationale:
            #   • ScoreEngine.__init__ (next block) calls
            #     add_observation(category="scoring", event="method_selected").
            #   • SmartDataManager.validate_and_clean() (below) registers
            #     PE_INDUSTRY_DEFAULT fallbacks.
            # Both must carry the same run-scoped trace_id. Moving input_hash
            # to the top of run() ensures full observation coverage.
            try:
                input_hash = hashlib.sha256(
                    json.dumps(make_serializable(raw_data.__dict__),
                               sort_keys=True, ensure_ascii=False).encode('utf-8')
                ).hexdigest()
            except Exception as e:
                logger.warning(f"B-1-PROP: input_hash computation failed: {e}",
                               exc_info=True)
                input_hash = uuid.uuid4().hex
            self.runtime_collector.set_current_trace_id(input_hash[:16])

            # ✅ PATCH-71b (Cycle 2, F-03): ریست EffectLedger
            #   دلیل: EffectLedger بین نمادها share می‌شود (از
            #   Pipeline.__init__) ولی بدون reset، رکوردهای نماد قبلی
            #   انباشته می‌شوند → memory accumulation در batchهای بزرگ.
            #
            #   Pre-condition (test_patch71_precondition.py):
            #       symbols = ['TEST_A', 'TEST_B', 'TEST_C']
            #       records = [1, 2, 3]  → رشد خطی
            #
            #   Post-condition: بعد از reset، هر نماد از 0 شروع می‌کند.
            #
            #   مرجع: ممیزی Cycle 2 — F-03.
            self.effect_ledger.reset()

            # ✅ F‑03 FIX: ریست dedup_engine برای جلوگیری از leak بین نمادها
            # F1-3b: dedup scope = current symbol
            _dedup_scope = getattr(raw_data, "symbol", "default") or "default"
            self._reset_dedup_engine(scope_id=_dedup_scope)

            score_engine = ScoreEngine(instance_id=str(uuid.uuid4()))
            confidence_manager = ConfidenceManager()

            # APP72: snapshot scoring method info NOW, before the
            # finally-block cleanup runs. Orchestrator will read this
            # from result._scoring_method_snapshot instead of the
            # (already-empty) ScoreEngine registry.
            _scoring_method_snapshot = None
            try:
                if hasattr(score_engine, 'get_scoring_method_info'):
                    _scoring_method_snapshot = score_engine.get_scoring_method_info()
            except Exception as _e72:
                logger.warning("APP72: snapshot scoring_method_info failed: %s", _e72)

            self.factor_registry = FactorRegistry(
                dedup_engine=self.dedup_engine,
                effect_ledger=self.effect_ledger,
                runtime_collector=self.runtime_collector
            )
            factor_registry = self.factor_registry
            # FIX-2: keep InteractionEngine's registry in sync per-run
            self.interaction_engine.factor_registry = self.factor_registry

            # app14c: app14b's attempt to share factor_registry with
            # RiskEngine is REVERTED. RiskEngine's FactorEvent stream is
            # diagnostic (per-component scores, not score-pipeline
            # deltas). Sharing its registry would inject those scores
            # into effect_summary.total_applied_effect, causing
            # internal_validator's effect_score_consistency check to
            # fail (~54 points mismatch). Instead, the dedup_engine
            # reset is extended in _reset_dedup_engine below to walk
            # the pipeline graph and reset RiskEngine's own dedup
            # engines.

            self.data_validator.set_factor_registry(factor_registry)
            self.data_validator.set_confidence_manager(confidence_manager)

            inflation_regime = self.config.get_inflation_regime(self.annual_inflation)

            val_analyzer = ValuationAnalyzer(annual_inflation=self.annual_inflation)
            prof_analyzer = ProfitabilityAnalyzer(annual_inflation=self.annual_inflation)
            growth_analyzer = GrowthAnalyzer(monthly_inflation=self.monthly_inflation)
            fin_health_analyzer = FinancialHealthAnalyzer()
            mom_analyzer = MomentumAnalyzer(monthly_inflation=self.monthly_inflation)

            val_analyzer.score_engine = score_engine
            prof_analyzer.score_engine = score_engine
            growth_analyzer.score_engine = score_engine
            fin_health_analyzer.score_engine = score_engine
            mom_analyzer.score_engine = score_engine

            cleaned_data = self.data_manager.validate_and_clean(raw_data)
            self._clear_ineligible_fields_in_cleaned(cleaned_data)
            # Preserve the input's explicit canonical M key for the
            # sufficiency/alignment gate. No timestamps are used to infer it.
            def _raw_value(_name):
                if isinstance(raw_data, dict):
                    _value = raw_data.get(_name)
                    if _value not in (None, ""):
                        return _value
                    _pi = raw_data.get("period_identity")
                    if isinstance(_pi, dict) and _name in ("period_key", "period_label"):
                        return _pi.get(_name)
                    return None
                _value = getattr(raw_data, _name, None)
                if _value not in (None, ""):
                    return _value
                _pi = getattr(raw_data, "period_identity", None)
                if isinstance(_pi, dict) and _name in ("period_key", "period_label"):
                    return _pi.get(_name)
                return None

            cleaned_data.period_key = _raw_value("period_key")
            cleaned_data.period_label = _raw_value("period_label")
            cleaned_data.period_identity = {
                "period_key": cleaned_data.period_key,
                "period_label": cleaned_data.period_label,
                "status": (
                    "PRESENT_PARTIAL" if cleaned_data.period_key
                    else "ABSENT"
                ),
                "analysis_date": _raw_value("analysis_date"),
                "last_update": _raw_value("last_update"),
            }

            # ===== Phase G7: Data Sufficiency Gate =====
            try:
                from data_sufficiency import evaluate_sufficiency
                self._last_data_sufficiency = evaluate_sufficiency(cleaned_data)
            except Exception as _suff_err:
                logger.warning("Phase G7: data_sufficiency gate failed: %s", _suff_err)
                self._last_data_sufficiency = {
                    "status": "error",
                    "decision_grade": False,
                    "blockers": [
                        "evaluate_sufficiency_raised:" + type(_suff_err).__name__
                    ],
                    "_source": "pipeline.G7.fallback",
                }
            # ===== end Phase G7 =====

            missing_data_summary = self.data_manager.get_missing_data_summary(cleaned_data)

            # ===== B-1-PROP (Phase B): input_hash already computed at top of run() =====

            try:
                config_hash = hashlib.sha256(
                    json.dumps(make_serializable(self.config.config), sort_keys=True, ensure_ascii=False).encode('utf-8')
                ).hexdigest()[:16]
            except Exception as e:
                logger.warning(f"F‑21: config_hash computation failed: {e}", exc_info=True)
                config_hash = "unknown"

            data_validator_report = self.data_validator.validate(cleaned_data)
            # FIX-#6 (app3): attach validator report to cleaned_data so that
            # ConfidenceManager.compute_unified_warnings can merge
            # pair-consistency warnings (IDENTICAL_PAIR_VALUES,
            # CONFLICTING_GROWTH_VALUES) into major_warning_ids. Previously
            # the three warning views (flags, narrative, major_warning_ids)
            # were inconsistent.
            cleaned_data._data_validator_report = data_validator_report
            effective_data_trust = confidence_manager.compute_data_trust(cleaned_data)

            derived = self.metrics_calc.compute(cleaned_data)

            trend_state = getattr(derived, '_trend_state', {}) if derived else {}
            self._register_trend_signals(factor_registry, trend_state)

            fx_change = self.config.get('economic_regime', 'fx_change', default=None)
            market_trend_12m = self.config.get('economic_regime', 'market_trend_12m', default=None)
            market_breadth = self.config.get('economic_regime', 'market_breadth', default=None)
            regime_output = self.regime_engine.evaluate(
                annual_inflation=self.annual_inflation,
                fx_change=fx_change,
                market_trend_12m=market_trend_12m,
                market_breadth=market_breadth,
            )
            logger.info(f"Regime: {regime_output.recommended_weight_profile}")
            logger.info(f"Regime weights: {regime_output.weights}")

            # Phase 3.5a: industry-aware weight resolution (architecture §6.4)
            from industry_profile import resolve_effective_weights
            _industry_key_raw = getattr(raw_data, "industry", None)
            # app67/F-03: shrinkage config — fail-CLOSED on error.
            _sh_config_source = "config"
            try:
                _sh_enabled = bool(self.config.get(
                    "industry_shrinkage", "enabled", default=True))
                _sh_lambda = float(self.config.get(
                    "industry_shrinkage", "lambda", default=0.25))
            except Exception as _sh_err:
                # F-03 fix: NEVER enable shrinkage on config-read failure.
                _sh_enabled = False
                _sh_lambda = None
                _sh_config_source = "fallback_disabled"
                logger.warning(
                    "app67/F-03: shrinkage config read failed (%s); "
                    "DISABLED (fail-closed).", _sh_err)
            if not _sh_enabled:
                _sh_lambda = None
                if _sh_config_source == "config":
                    _sh_config_source = "config_disabled"
            _industry_resolution = resolve_effective_weights(
                regime_output.weights, _industry_key_raw,
                shrinkage_lambda=_sh_lambda,
            )
            logger.info(
                f"Industry weight resolution: source="
                f"{_industry_resolution['source']}, "
                f"industry_key={_industry_resolution['industry_key']}"
            )
            if _industry_resolution.get("audit_note"):
                logger.warning(
                    f"Industry resolution note: "
                    f"{_industry_resolution['audit_note']}"
                )

            self.evidence_engine.set_base_weights(
                _industry_resolution["weights"]
            )
            self._industry_resolution = _industry_resolution
            # app67/F-02: _shrinkage_applied ONLY when UNVALIDATED.
            # NO_PRIOR_AVAILABLE and fallback sources do NOT blend
            # weights, so shrinkage_applied must remain False.
            _sh_status = _industry_resolution.get("shrinkage_status")
            _sh_source = _industry_resolution.get("source", "")
            if _sh_status == "APPLIED_UNVALIDATED" and _sh_source == "industry_shrinkage":
                self._shrinkage_applied = True
                self._shrinkage_lambda = _industry_resolution.get(
                    "shrinkage_lambda")
                self._shrinkage_status = _sh_status
                self._shrinkage_config_source = _sh_config_source
            elif _sh_status == "NO_PRIOR_AVAILABLE":
                # Prior missing; weights = profile default (no blend).
                self._shrinkage_applied = False
                self._shrinkage_lambda = _industry_resolution.get(
                    "shrinkage_lambda")
                self._shrinkage_status = _sh_status
                self._shrinkage_config_source = _sh_config_source
            else:
                self._shrinkage_applied = False
                self._shrinkage_lambda = None
                self._shrinkage_status = None
                self._shrinkage_config_source = _sh_config_source
            # F-83 (app27): mark weights as applied. Previously this
            # flag stayed False in RegimeOutput, misleading audit
            # consumers into thinking regime weights were never used.
            try:
                regime_output.applied_to_modules = True
                regime_output.effective_weights = dict(
                    _industry_resolution["weights"]
                )
            except Exception as _f83_err:
                logger.warning(
                    "F-83: applied_to_modules update failed: %s",
                    _f83_err,
                )

            # app50: explicit missing-industry signal
            if _industry_resolution.get("source") == "regime_fallback_missing":
                logger.warning(
                    "app50: industry MISSING for %s — regime fallback "
                    "weights used. profile=%s. Score may differ "
                    "significantly from an industry-aware run.",
                    getattr(raw_data, "symbol", "?"),
                    regime_output.recommended_weight_profile,
                )
                self._industry_missing_warning = True
                self._industry_missing_reason = (
                    "industry not provided by user; regime fallback weights "
                    "used (see app50)."
                )
            else:
                self._industry_missing_warning = False
                self._industry_missing_reason = None

            if self.disabled_modules:
                for mod in self.disabled_modules:
                    if mod in self.evidence_engine.base_weights:
                        self.evidence_engine.base_weights[mod] = 0.0

            bubble_output = self.bubble_risk_engine.compute(cleaned_data, derived)
            pre_priced_output = self.pre_priced_growth_engine.compute(cleaned_data, derived)

            val_result = val_analyzer.analyze(cleaned_data, derived=derived)
            prof_result = prof_analyzer.analyze(cleaned_data, derived)
            growth_result = growth_analyzer.analyze(cleaned_data, derived)
            fh_result = fin_health_analyzer.analyze(cleaned_data, derived)
            mom_result = mom_analyzer.analyze(cleaned_data, derived)

            module_coverage = {
                'valuation': val_result.get('coverage', 0.0),
                'profitability': prof_result.get('coverage', 0.0),
                'growth': growth_result.get('coverage', 0.0),
                'financial_health': fh_result.get('coverage', 0.0),
                'momentum': mom_result.get('coverage', 0.0)
            }

            module_scores_dict = {
                'valuation': val_result,
                'profitability': prof_result,
                'growth': growth_result,
                'financial_health': fh_result,
                'momentum': mom_result
            }

            for mod_name in module_scores_dict:
                if 'coverage' not in module_scores_dict[mod_name] or module_scores_dict[mod_name]['coverage'] is None:
                    module_scores_dict[mod_name]['coverage'] = module_coverage.get(mod_name)

            divergence = self._calc_divergence(module_scores_dict)
            breadth_result = self._compute_module_breadth(module_scores_dict, module_coverage)

            policy_modifiers = self.policy_engine.apply(cleaned_data, module_scores_dict, divergence, derived)

            raw_evidence_score, evidence_weights = self.evidence_engine.compute_evidence_score_advanced(
                {mod: module_scores_dict[mod] for mod in module_scores_dict}
            )

            if self.disabled_modules:
                active_weights = {k: v for k, v in evidence_weights.items() if k not in self.disabled_modules}
                total = sum(active_weights.values())
                if total > 0:
                    for k in evidence_weights:
                        if k not in self.disabled_modules:
                            evidence_weights[k] = evidence_weights[k] / total
                        else:
                            evidence_weights[k] = 0.0
                else:
                    raise FISError("All modules disabled, cannot compute evidence score")
                self.evidence_engine.base_weights = evidence_weights.copy()
                raw_evidence_score, _ = self.evidence_engine.compute_evidence_score_advanced(
                    {mod: module_scores_dict[mod] for mod in module_scores_dict}
                )

            # ===== P0 FIX: بررسی بازسازی weighted_module_score با مقادیر خام =====
            weighted_reconstructed = sum(
                module_scores_dict[mod]['score'] * evidence_weights.get(mod, 0.0)
                for mod in module_scores_dict
            )
            weighted_delta = abs(weighted_reconstructed - raw_evidence_score)
            if weighted_delta > 1e-6:
                logger.error(
                    f"Weighted score reconstruction failed: raw_evidence={raw_evidence_score:.6f}, "
                    f"reconstructed={weighted_reconstructed:.6f}, delta={weighted_delta:.6f}"
                )
                raise FISError(f"Weighted module score reconstruction failed: delta={weighted_delta}")

            # ===== app407: SHADOW COMPUTE (read-only, diagnostic) =====
            try:
                from core_base import DEFAULT_CONFIG as _shadow_cfg_407
                _shadow_w_407 = (_shadow_cfg_407.get("weights", {}) or {}).get("base_weights_shadow", {}) or {}
                if _shadow_w_407:
                    _shadow_raw_407 = sum(
                        module_scores_dict[_m407]['score'] * _shadow_w_407.get(_m407, 0.0)
                        for _m407 in module_scores_dict
                    )
                    self._shadow_score_raw_407 = float(_shadow_raw_407)
                else:
                    self._shadow_score_raw_407 = None
            except Exception as _e407:
                self._shadow_score_raw_407 = None
                try:
                    logger.warning(f"app407 shadow compute failed: {_e407}")
                except Exception:
                    pass

            policy_modified_scores = {}
            policy_module_effects = {}
            for mod in module_scores_dict:
                score = module_scores_dict[mod]['score']
                modifier = policy_modifiers.get(mod, 1.0)
                policy_modified_scores[mod] = score * modifier
                policy_module_effects[mod] = {
                    'base_module_score': round(float(score), 6),
                    'modifier': round(float(modifier), 8),
                    'after_module_score': round(float(policy_modified_scores[mod]), 6),
                    'module_delta': round(float(policy_modified_scores[mod] - score), 6),
                    'weighted_delta': round(float((policy_modified_scores[mod] - score) * evidence_weights.get(mod, 0.0)), 6),
                    'effective_weight': round(float(evidence_weights.get(mod, 0.0)), 8),
                }
            policy_evidence_score, _ = self.evidence_engine.compute_evidence_score_advanced(
                {mod: {'score': policy_modified_scores[mod]} for mod in module_scores_dict}
            )

            # ✅ PATCH-21 (Decision-1=B cleanup): interaction_result evaluates
            # for diagnostic output only. The downstream score computation
            # (interaction_modified_scores, interaction_evidence_score) is no
            # longer used after PATCH-16 made interaction diagnostic-only.
            interaction_result = self.interaction_engine.evaluate(
                module_scores=module_scores_dict,
                data=cleaned_data,
                derived=derived,
                evidence_score=policy_evidence_score,
                module_details=module_scores_dict
            )
            interaction_modifiers = getattr(interaction_result, 'modifiers', {})

            interaction_missing = not getattr(self.interaction_engine, 'rules_active', True)

            trace = []

            # ===== شروع اعمال Effectها با FactorRegistry =====
            running_score = raw_evidence_score

            # ----- Policy Effect -----
            policy_delta = policy_evidence_score - raw_evidence_score
            if abs(policy_delta) > 1e-12:
                factor_event = FactorEvent(
                    factor_name="policy_effect",
                    channel="policy",
                    owner="PolicyEngine",
                    effect=policy_delta,
                    dedup_group="policy_effect"
                )
                trace_id = factor_registry.register_pending(factor_event)
                if factor_event.status != "rejected":
                    _policy_before = running_score
                    running_score += policy_delta
                    factor_event.mark_score_applied(_policy_before, running_score, target_field="running_score")
                    factor_registry.mark_applied(trace_id)
                    reason_code = 'POLICY_APPLIED'
                    reason = f"Policy: {policy_modifiers}"
                else:
                    reason_code = 'POLICY_REJECTED'
                    reason = "Policy effect rejected by dedup"
                trace.append({
                    'stage': 'policy',
                    'before': round(raw_evidence_score, 6),
                    'modifier': round(policy_delta if factor_event.status != "rejected" else 0.0, 6),
                    'delta': round(policy_delta if factor_event.status != "rejected" else 0.0, 6),
                    'after': round(running_score, 6),
                    'modifier_type': 'absolute',
                    'modifier_value': round(policy_delta if factor_event.status != "rejected" else 0.0, 6),
                    'policy_modifiers': policy_modifiers,
                    'policy_module_effects': policy_module_effects,
                    'policy_rule_trace': list(getattr(self.policy_engine, '_last_rule_trace', [])),
                    'reason': reason,
                    'reason_code': reason_code,
                    'factor_id': 'POLICY',
                    'dedup_factor': 'policy',
                    'calculation_id': f"policy_{uuid.uuid4()}",
                    'status': factor_event.status
                })
            else:
                trace.append({
                    'stage': 'policy',
                    'before': round(running_score, 6),
                    'modifier': 0.0,
                    'delta': 0.0,
                    'after': round(running_score, 6),
                    'modifier_type': 'absolute',
                    'modifier_value': 0.0,
                    'policy_modifiers': policy_modifiers,
                    'policy_module_effects': policy_module_effects,
                    'policy_rule_trace': list(getattr(self.policy_engine, '_last_rule_trace', [])),
                    'reason': "Policy: no change",
                    'reason_code': 'POLICY_NONE',
                    'factor_id': 'POLICY',
                    'dedup_factor': 'policy',
                    'calculation_id': f"policy_{uuid.uuid4()}"
                })

            # ----- Interaction Effect (Decision-1 = B: diagnostic-only) -----
            # ✅ PATCH-16 (Decision-1=B): Interaction has NO score effect.
            # This is a HARD CONTRACT, not config-gated. Interaction produces
            # only cross_penalties, causal_chains, and harmony_index for
            # explanation. Any future need for score effect must go through
            # an official Engine (Policy/Risk), not through this path.
            interaction_delta = 0.0
            interaction_modifiers = getattr(interaction_result, 'modifiers', {})

            trace.append({
                'stage': 'interaction',
                'before': round(running_score, 6),
                'modifier': 0.0,
                'delta': 0.0,
                'after': round(running_score, 6),
                'modifier_type': 'absolute',
                'modifier_value': 0.0,
                'reason': 'Interaction: diagnostic-only (no score effect)',
                'reason_code': 'INTERACTION_DIAGNOSTIC_ONLY',
                'factor_id': 'INTERACTION',
                'calculation_id': f"interaction_{uuid.uuid4()}",
                'interaction_modifiers': interaction_modifiers,
                'cross_penalties': getattr(interaction_result, 'cross_penalties', []),
                'causal_chains': getattr(interaction_result, 'causal_chains', []),
                'harmony_index': getattr(interaction_result, 'harmony_index', None),
                'interaction_missing': interaction_missing,
                'interaction_state': getattr(interaction_result, 'interaction_state', 'UNKNOWN'),
                'diagnostic_only': True,
                'contract': 'decision_1_B',
            })

            # ----- Flag Effects -----
            flag_impacts_list, critical_flags, conf_penalty, flag_rec_cap = \
                self.flag_engine.get_all_flags_with_impacts(
                    cleaned_data, module_scores_dict,
                    effective_data_trust,
                    derived
                )

            if not any(isinstance(f, FlagItem) and f.impact != 0 for f in flag_impacts_list):
                flag_rec_cap = 5

            if not isinstance(flag_rec_cap, int):
                try:
                    flag_rec_cap = int(flag_rec_cap)
                except (TypeError, ValueError):
                    flag_rec_cap = 5
            if flag_rec_cap < 0 or flag_rec_cap > 5:
                flag_rec_cap = 5

            # ----- Flag Effects (Decision-2 = B: diagnostic-only) -----
            # ✅ PATCH-17 (Decision-2=B): Flags have NO direct score effect.
            # This is a HARD CONTRACT, not config-gated. Flags produce:
            #   - flag_rec_cap     : star cap for RecommendationEngine
            #   - conf_penalty     : aggregated severity for ConfidenceManager
            #   - flag_impacts_list: full list for ConstraintEngine & narrative
            # Flag severity effects are already captured through RiskEngine
            # (via risk components) and RecommendationEngine (via FLAG_STAR_CAPS).
            # Any future need for score effect must go through an official
            # Engine (Policy/Risk), not through this path.
            flag_score_before = running_score
            active_flags_diagnostic = []

            for fi in flag_impacts_list:
                if isinstance(fi, FlagItem):
                    active_flags_diagnostic.append({
                        'flag': fi.flag,
                        'flag_id': fi.flag_id,
                        'severity': fi.severity,
                        'impact': fi.impact,
                        'diagnostic_only': fi.diagnostic_only,
                        'dedup_factor': fi.dedup_factor,
                        'reason': fi.reason,
                    })

            trace.append({
                'stage': 'flags',
                'before': round(flag_score_before, 6),
                'modifier': 0.0,
                'delta': 0.0,
                'after': round(running_score, 6),
                'modifier_type': 'absolute',
                'modifier_value': 0.0,
                'reason': f'Flags: diagnostic-only ({len(active_flags_diagnostic)} observed)',
                'reason_code': 'FLAGS_DIAGNOSTIC_ONLY',
                'factor_id': 'FLAGS',
                'dedup_factor': 'flags',
                'calculation_id': f"flags_{uuid.uuid4()}",
                'contract': 'decision_2_B',
                'flag_rec_cap': flag_rec_cap,
                'conf_penalty': round(conf_penalty, 4) if isinstance(conf_penalty, (int, float)) else conf_penalty,
                'flags_observed': active_flags_diagnostic,
                'diagnostic_only': True,
            })

            # ----- Missing Data Effect -----
            missing_fields = []
            if hasattr(cleaned_data, '_lineage'):
                for field, lineage in cleaned_data._lineage.items():
                    if lineage.data_status in ("MISSING", "UNKNOWN"):
                        missing_fields.append(field)

            missing_penalty_threshold = self.tm.threshold_registry.get("THR_MISSING_DATA_PENALTY")
            if missing_penalty_threshold and isinstance(missing_penalty_threshold.get("effect_magnitude"), dict):
                penalty_per_field = missing_penalty_threshold["effect_magnitude"].get("penalty_per_field", 0.01)
                max_penalty = missing_penalty_threshold["effect_magnitude"].get("max_penalty", 0.05)
            else:
                penalty_per_field = 0.01
                max_penalty = 0.05

            if missing_fields:
                missing_penalty = min(max_penalty, penalty_per_field * len(missing_fields))
                before_missing = running_score
                delta = -missing_penalty * before_missing
                factor_event = FactorEvent(
                    factor_name="missing_data_penalty",
                    channel="missing_data",
                    owner="DataQuality",
                    effect=delta,
                    dedup_group="missing_data"
                )
                trace_id = factor_registry.register_pending(factor_event)
                if factor_event.status != "rejected":
                    running_score += delta
                    factor_event.mark_score_applied(before_missing, running_score, target_field="running_score")
                    factor_registry.mark_applied(trace_id)
                    applied_delta = delta
                    reason_code = 'MISSING_DATA_PENALTY'
                    reason = f"Missing fields: {len(missing_fields)} -> penalty {missing_penalty*100:.1f}%"
                else:
                    applied_delta = 0.0
                    reason_code = 'MISSING_DATA_REJECTED'
                    reason = "Missing data penalty rejected by dedup"
                trace.append({
                    'stage': 'missing_data',
                    'before': round(before_missing, 6),
                    'modifier': round(applied_delta, 6),
                    'delta': round(applied_delta, 6),
                    'after': round(running_score, 6),
                    'modifier_type': 'relative',
                    'modifier_value': round(-missing_penalty if factor_event.status != "rejected" else 0.0, 4),
                    'reason': reason,
                    'reason_code': reason_code,
                    'factor_id': 'MISSING_DATA',
                    'dedup_factor': 'missing_data',
                    'calculation_id': f"missing_{uuid.uuid4()}",
                    'missing_fields': missing_fields[:10],
                    'status': factor_event.status
                })
            else:
                trace.append({
                    'stage': 'missing_data',
                    'before': round(running_score, 6),
                    'modifier': 0.0,
                    'delta': 0.0,
                    'after': round(running_score, 6),
                    'modifier_type': 'relative',
                    'modifier_value': 0.0,
                    'reason': 'No missing fields',
                    'reason_code': 'MISSING_DATA_NONE',
                    'factor_id': 'MISSING_DATA',
                    'dedup_factor': 'missing_data',
                    'calculation_id': f"missing_{uuid.uuid4()}",
                })

            # ----- Risk Effect -----
            risk_result = self.risk_engine.compute_absolute_risk(
                cleaned_data, module_scores_dict,
                derived=derived
            )
            absolute_risk = risk_result['absolute_risk']
            raw_risk_score = risk_result.get('raw_risk_score')
            capped_risk_score = risk_result.get('capped_risk_score')
            cap_applied = risk_result.get('cap_applied', False)
            risk_level_str = risk_result['risk_level']

            raw_risk_components = risk_result.get('risk_components', [])
            if isinstance(raw_risk_components, dict):
                risk_components = [
                    comp.to_dict() if hasattr(comp, 'to_dict') else comp
                    for comp in raw_risk_components.values()
                ]
            elif isinstance(raw_risk_components, list):
                risk_components = [
                    comp.to_dict() if hasattr(comp, 'to_dict') else comp
                    for comp in raw_risk_components
                ]
            else:
                risk_components = []

            for comp in risk_components:
                # DEFECT-CONFIRMED-21: preserve RiskEngine's 5-state
                # semantic (DEDUP_APPLIED / DEDUP_REJECTED /
                # DEDUP_NOT_APPLICABLE / DEDUP_NO_COLLISION /
                # DEDUP_NOT_CHECKED) in `dedup_status`.
                # Pipeline-level outcome lives in `pipeline_dedup_status`.
                if comp.get('dedup_status') is None:
                    comp['dedup_status'] = 'DEDUP_NOT_CHECKED'
                comp['pipeline_dedup_status'] = 'pending'

            # K-11 LOCK (2026-10-16, app330): risk_delta is
            # running_score * (risk_modifier_effective - 1.0), i.e.
            # weight-dependent. R8-PENDING-002's claim of
            # "weight-independent modifiers" is REJECTED. Any future
            # ablation must re-run full pipeline; linear projection of
            # modifiers is not a valid approximation. See app313 output.
            risk_modifier_base = risk_result.get('risk_modifier_effective', 1.0)
            risk_modifier_effective = risk_modifier_base
            # app27 (2026-11-03): `risk_forced_penalty_applied` removed.
            # It was always False (F-45 relocated this logic to
            # RiskEngine). The variable and its downstream branch
            # were dead code. Removed in the same patch.

            if risk_modifier_effective < 1.0:
                risk_before = running_score
                risk_delta = running_score * (risk_modifier_effective - 1.0)
                factor_event = FactorEvent(
                    factor_name="risk_penalty",
                    channel="risk",
                    owner="RiskEngine",
                    effect=risk_delta,
                    dedup_group="risk"
                )
                trace_id = factor_registry.register_pending(factor_event)
                if factor_event.status != "rejected":
                    running_score += risk_delta
                    factor_event.mark_score_applied(risk_before, running_score, target_field="running_score")
                    factor_registry.mark_applied(trace_id)
                    applied_delta = risk_delta
                    # ✅ Risk-Transparency: reason با source awareness
                    _rma = (risk_result.get('risk_modifier_audit') or {})
                    _rma_source = _rma.get('source', 'SCORE_BASED')
                    if _rma_source == 'F45_MIN_PENALTY_FLOOR':
                        reason_code = 'RISK_PENALTY_F45_FLOOR'
                        reason = (
                            f"F-45 min penalty floor applied "
                            f"(risk_level={risk_level_str}, "
                            f"risk_score={raw_risk_score:.1f} → "
                            f"modifier floored to {risk_modifier_effective:.4f})"
                        )
                    else:
                        reason_code = 'RISK_PENALTY_APPLIED'
                        reason = f"Risk penalty applied (risk_level={risk_level_str}, risk_score={raw_risk_score:.1f})"
                    # app27 (2026-11-03): removed dead branch
                    # `if risk_forced_penalty_applied:` (always False).
                else:
                    applied_delta = 0.0
                    reason_code = 'RISK_PENALTY_REJECTED'
                    reason = "Risk penalty rejected by dedup"
                for comp in risk_components:
                    comp['pipeline_dedup_status'] = 'applied' if factor_event.status != "rejected" else 'rejected'
                trace.append({
                    'stage': 'risk_total',
                    'before': round(risk_before, 6),
                    'modifier': round(applied_delta, 6),
                    'delta': round(applied_delta, 6),
                    'after': round(running_score, 6),
                    'modifier_type': 'relative',
                    'modifier_value': round((risk_modifier_effective - 1.0) if factor_event.status != "rejected" else 0.0, 4),
                    'reason': reason,
                    'reason_code': reason_code,
                    'factor_id': 'RISK',
                    'dedup_factor': 'risk',
                    'calculation_id': f"risk_{uuid.uuid4()}",
                    'risk_level': risk_level_str,
                    'absolute_risk': round(absolute_risk, 6),
                    'raw_risk_score': round(raw_risk_score, 6) if raw_risk_score is not None else None,
                    'capped_risk_score': round(capped_risk_score, 6) if capped_risk_score is not None else None,
                    'cap_applied': cap_applied,
                    'risk_modifier_base': round(risk_modifier_base, 4),
                    'risk_modifier_effective': round(risk_modifier_effective, 4),
                    'risk_components': risk_components,
                    'risk_floor_events': risk_result.get('risk_aggregation', {}).get('floor_events', []),
                    'status': factor_event.status
                })
            else:
                for comp in risk_components:
                    comp['pipeline_dedup_status'] = 'applied'
                trace.append({
                    'stage': 'risk_total',
                    'before': round(running_score, 6),
                    'modifier': 0.0,
                    'delta': 0.0,
                    'after': round(running_score, 6),
                    'modifier_type': 'relative',
                    'modifier_value': 0.0,
                    'reason': "No risk adjustment",
                    'reason_code': 'RISK_NONE',
                    'factor_id': 'RISK',
                    'dedup_factor': 'risk',
                    'calculation_id': f"risk_{uuid.uuid4()}",
                    'risk_level': risk_level_str,
                    'absolute_risk': round(absolute_risk, 6),
                    'raw_risk_score': round(raw_risk_score, 6) if raw_risk_score is not None else None,
                    'capped_risk_score': round(capped_risk_score, 6) if capped_risk_score is not None else None,
                    'cap_applied': cap_applied,
                    'risk_modifier_base': round(risk_modifier_base, 4),
                    'risk_modifier_effective': round(risk_modifier_effective, 4),
                    'risk_components': risk_components,
                    'risk_floor_events': risk_result.get('risk_aggregation', {}).get('floor_events', []),
                })

            # ===== Growth Recovery =====
            growth_recovery_active = False
            growth_recovery_blocked = False
            severe_threshold = self.config.get('constraints', 'growth_stability_severe_threshold', default=10)
            if derived is not None and getattr(derived, 'growth_stability', None) is not None:
                if derived.growth_stability < severe_threshold:
                    growth_recovery_blocked = True

            growth_recovery_audit = {
                "eligible": False,
                "active": False,
                "reason": "",
                "conditions": {},
                "failed_conditions": {},
                "formula": "recovery_bonus = min(gr_bonus, max_recovery)",
                "max_recovery_formula": "max_recovery = growth_penalty * gr_max_recovery_ratio",
                "growth_penalty_formula": "growth_penalty = max(0, 50 - growth_score) * growth_weight",
            }

            real_growth_3m = getattr(derived, 'real_revenue_growth_3m', None)
            _growth_module_details = (module_scores_dict.get('growth') or {}).get('details', {}) if isinstance(module_scores_dict, dict) else {}
            _growth_real_details = _growth_module_details.get('real_growth', {}) if isinstance(_growth_module_details, dict) else {}
            real_growth_5m = _growth_real_details.get('real_revenue_growth_5m') if isinstance(_growth_real_details, dict) else None
            growth_consistency = getattr(derived, 'growth_consistency', None)

            min_growth_consistency = self.config.get(
                'pipeline', 'growth_recovery', 'min_growth_consistency', default=0.4
            )

            real_growth_condition = (
                real_growth_3m is not None and real_growth_3m > 0 and
                real_growth_5m is not None and real_growth_5m > 0 and
                growth_consistency is not None and growth_consistency >= min_growth_consistency
            )

            growth_recovery_audit["real_growth_condition"] = real_growth_condition
            growth_recovery_audit["real_growth_3m"] = round(real_growth_3m, 4) if real_growth_3m is not None else None
            growth_recovery_audit["real_growth_5m"] = round(real_growth_5m, 4) if real_growth_5m is not None else None
            growth_recovery_audit["real_growth_horizons_used"] = ["3m", "5m"]
            growth_recovery_audit["real_growth_9m"] = None
            growth_recovery_audit["real_growth_9m_status"] = "PROVISIONAL_NOT_USED_IN_RECOVERY_GATE"
            growth_recovery_audit["growth_consistency"] = round(growth_consistency, 4) if growth_consistency is not None else None
            growth_recovery_audit["min_growth_consistency"] = min_growth_consistency

            risk_level_key = str(risk_level_str).strip().lower()
            growth_recovery_audit["blocked_by"] = []
            if risk_level_key not in ('low', 'medium'):
                growth_recovery_audit["blocked_by"].append("risk_not_low_medium")
            if growth_recovery_blocked:
                growth_recovery_audit["blocked_by"].append("growth_stability_severe")
            if not real_growth_condition:
                growth_recovery_audit["blocked_by"].append("real_growth_condition_not_met")

            if (
                risk_level_key in ('low', 'medium')
                and not growth_recovery_blocked
                and real_growth_condition
            ):
                profitability_raw_score = module_scores_dict['profitability']['score']
                health_score = module_scores_dict['financial_health']['score']
                growth_score = module_scores_dict['growth']['score']
                cfo_rev = _get_eligible_value(cleaned_data, 'operating_cash_to_revenue')
                cfo_rev = self._safe_val(cfo_rev, None) if cfo_rev is not None else None
                val_score = module_scores_dict['valuation']['score']

                conditions = {
                    "profitability_raw_score_above_min": profitability_raw_score > self.gr_profit_score_min,
                    "health_above_min": health_score >= self.gr_health_min,
                    "growth_below_max": growth_score < self.gr_growth_max,
                    "cfo_above_min": cfo_rev is not None and cfo_rev >= self.gr_cfo_min,
                    "valuation_above_min": val_score >= self.gr_val_min,
                }
                eligible = all(conditions.values())
                growth_recovery_audit["eligible"] = eligible
                growth_recovery_audit["conditions"] = conditions
                growth_recovery_audit["failed_conditions"] = {k: v for k, v in conditions.items() if not v}
                growth_recovery_audit["profitability_raw_score"] = round(profitability_raw_score, 2)
                growth_recovery_audit["health_score"] = round(health_score, 2)
                growth_recovery_audit["growth_score"] = round(growth_score, 2)
                growth_recovery_audit["cfo_rev"] = round(cfo_rev, 4) if cfo_rev is not None else None
                growth_recovery_audit["valuation_score"] = round(val_score, 2)

                if not eligible:
                    growth_recovery_audit["reason"] = "Growth recovery conditions not met"
                else:
                    if health_score >= self.gr_health_high:
                        recovery_bonus = self.gr_bonus
                    elif health_score <= self.gr_health_low:
                        recovery_bonus = 0.0
                    else:
                        recovery_bonus = self.gr_bonus * (health_score - self.gr_health_low) / (self.gr_health_high - self.gr_health_low)

                    growth_weight = evidence_weights.get('growth', 0.10)
                    growth_penalty = max(0, 50 - growth_score) * growth_weight
                    max_recovery = growth_penalty * self.gr_max_recovery_ratio
                    recovery_bonus = min(recovery_bonus, max_recovery)

                    growth_recovery_audit["growth_weight"] = round(growth_weight, 4)
                    growth_recovery_audit["growth_penalty"] = round(growth_penalty, 4)
                    growth_recovery_audit["max_recovery"] = round(max_recovery, 4)
                    growth_recovery_audit["raw_recovery_bonus"] = round(recovery_bonus, 4)

                    if recovery_bonus > 0:
                        before_gr = running_score
                        factor_event = FactorEvent(
                            factor_name="growth_recovery",
                            channel="growth_recovery",
                            owner="GrowthRecoveryEngine",
                            effect=recovery_bonus,
                            dedup_group="growth_recovery"
                        )
                        trace_id = factor_registry.register_pending(factor_event)
                        if factor_event.status != "rejected":
                            running_score += recovery_bonus
                            factor_event.mark_score_applied(before_gr, running_score, target_field="running_score")
                            factor_registry.mark_applied(trace_id)
                            growth_recovery_active = True
                            applied_delta = recovery_bonus
                            reason_code = 'GROWTH_RECOVERY_APPLIED'
                            reason = f"Growth recovery: bonus={recovery_bonus:.4f}"
                        else:
                            applied_delta = 0.0
                            reason_code = 'GROWTH_RECOVERY_REJECTED'
                            reason = "Growth recovery rejected by dedup"
                        trace.append({
                            'stage': 'growth_recovery',
                            'before': round(before_gr, 6),
                            'modifier': round(applied_delta, 6),
                            'delta': round(applied_delta, 6),
                            'after': round(running_score, 6),
                            'modifier_type': 'absolute',
                            'modifier_value': round(applied_delta, 6),
                            'severity': 'positive',
                            'reason': reason,
                            'reason_code': reason_code,
                            'factor_id': 'GROWTH_RECOVERY',
                            'calculation_id': f"growth_recovery_{uuid.uuid4()}",
                            'basis': {'profitability': round(profitability_raw_score, 6), 'health': round(health_score, 6),
                                      'growth': round(growth_score, 6), 'cfo_rev': round(cfo_rev, 4) if cfo_rev is not None else None, 'valuation': round(val_score, 6)},
                            'raw_delta': round(recovery_bonus, 6),
                            'effective_delta': round(applied_delta, 6),
                            'cap': round(max_recovery, 6),
                            'recovery_rate': round(recovery_bonus / max_recovery if max_recovery > 0 else 0.0, 4),
                            'formula': "min(gr_bonus, max_recovery)",
                            'status': factor_event.status
                        })
                        growth_recovery_audit["active"] = True
                        growth_recovery_audit["reason"] = "Growth recovery applied" if factor_event.status != "rejected" else reason
                    else:
                        growth_recovery_audit["reason"] = "Health score too low for bonus"
            else:
                growth_recovery_audit["reason"] = "Blocked: " + ", ".join(growth_recovery_audit["blocked_by"])

            if not growth_recovery_active:
                trace.append({
                    'stage': 'growth_recovery',
                    'before': round(running_score, 6),
                    'modifier': 0.0,
                    'delta': 0.0,
                    'after': round(running_score, 6),
                    'modifier_type': 'absolute',
                    'modifier_value': 0.0,
                    'severity': 'info',
                    'reason': growth_recovery_audit["reason"],
                    'reason_code': 'GROWTH_RECOVERY_NOT_APPLIED',
                    'factor_id': 'GROWTH_RECOVERY',
                    'calculation_id': f"growth_recovery_{uuid.uuid4()}",
                    'basis': {},
                    'raw_delta': 0.0,
                    'effective_delta': 0.0,
                    'cap': 0.0,
                    'recovery_rate': 0.0,
                })

            # ===== Stability / Confidence =====
            analysis_stability = self._estimate_stability(module_scores_dict, module_coverage)
            # ✅ P0-1-Final: مسیر consistency_warning → stability cap حذف شد.
            # I-1: Relationship diagnostics نباید روی stability/conviction اثر بگذارند.
            # warning هنوز در cleaned_data._warnings ثبت می‌شود (audit trail حفظ).

            base_confidence = self._compute_base_confidence(
                module_scores_dict, effective_data_trust, analysis_stability, module_coverage
            )

            # ===== Opportunity Booster =====
            cash_quality_actual = derived.canonical_cash_quality if derived and derived.canonical_cash_quality is not None else None
            debt_pressure_actual = derived.debt_pressure if derived and derived.debt_pressure is not None else None
            cash_conversion_actual = derived.cash_conversion if derived and derived.cash_conversion is not None else None
            growth_consistency_actual = derived.growth_consistency if derived and derived.growth_consistency is not None else None
            pe_actual = self._safe_val(_get_eligible_value(cleaned_data, 'pe'), None)
            ev_ebit_actual = self._safe_val(_get_eligible_value(cleaned_data, 'ev_ebit'), None)

            opportunity_reasons = []
            opportunity_missing = []
            opportunity_conditional = False
            opportunity_not_active = False

            pe_low_opportunity = pe_actual is not None and pe_actual < self.opp_booster_pe_low
            if pe_low_opportunity:
                opportunity_reasons.append({
                    'factor': 'pe_low', 'value': round(pe_actual, 2), 'threshold': self.opp_booster_pe_low,
                    'direction': 'below', 'severity': 'diagnostic',
                    'message': f'P/E={pe_actual:.1f} < {self.opp_booster_pe_low} (ارزندگی)'
                })

            if pe_actual is None:
                if self.opp_missing_policy == 'fail':
                    opportunity_not_active = True
                    opportunity_reasons.append({'factor': 'pe', 'value': None, 'threshold': self.opp_booster_pe_max, 'direction': 'above', 'severity': 'diagnostic', 'message': 'PE missing'})
                else:
                    opportunity_missing.append({'factor': 'pe', 'reason': 'PE missing'})
            elif pe_actual > self.opp_booster_pe_max:
                opportunity_not_active = True
                opportunity_reasons.append({'factor': 'pe', 'value': round(pe_actual, 2), 'threshold': self.opp_booster_pe_max, 'direction': 'above', 'severity': 'diagnostic', 'message': f'P/E={pe_actual:.1f} > {self.opp_booster_pe_max}'})

            if ev_ebit_actual is None:
                if self.opp_missing_policy == 'fail':
                    opportunity_not_active = True
                    opportunity_reasons.append({'factor': 'ev_ebit', 'value': None, 'threshold': self.opp_booster_ev_ebit_max, 'direction': 'above', 'severity': 'diagnostic', 'message': 'EV/EBIT missing'})
                else:
                    opportunity_missing.append({'factor': 'ev_ebit', 'reason': 'EV/EBIT missing'})
            elif ev_ebit_actual > self.opp_booster_ev_ebit_max:
                opportunity_not_active = True
                opportunity_reasons.append({'factor': 'ev_ebit', 'value': round(ev_ebit_actual, 2), 'threshold': self.opp_booster_ev_ebit_max, 'direction': 'above', 'severity': 'diagnostic', 'message': f'EV/EBIT={ev_ebit_actual:.1f} > {self.opp_booster_ev_ebit_max}'})

            if cash_conversion_actual is None:
                if self.opp_missing_policy == 'fail':
                    opportunity_not_active = True
                    opportunity_reasons.append({'factor': 'cash_conversion', 'value': None, 'threshold': self.opp_booster_conditional_cash_conv, 'direction': 'below', 'severity': 'diagnostic', 'message': 'cash_conversion missing'})
                else:
                    opportunity_missing.append({'factor': 'cash_conversion', 'reason': 'cash_conversion missing'})
            else:
                if cash_conversion_actual < self.opp_booster_conditional_cash_conv:
                    opportunity_not_active = True
                    opportunity_reasons.append({'factor': 'cash_conversion', 'value': round(cash_conversion_actual, 4), 'threshold': self.opp_booster_conditional_cash_conv, 'direction': 'below', 'severity': 'diagnostic', 'message': f'cash_conversion={cash_conversion_actual:.4f} < {self.opp_booster_conditional_cash_conv}'})
                elif cash_conversion_actual < self.opp_booster_min_cash_conv:
                    opportunity_conditional = True

            if debt_pressure_actual is None:
                if self.opp_missing_policy == 'fail':
                    opportunity_not_active = True
                    opportunity_reasons.append({'factor': 'debt_pressure', 'value': None, 'threshold': self.opp_booster_max_debt_pressure, 'direction': 'above', 'severity': 'diagnostic', 'message': 'debt_pressure missing'})
                else:
                    opportunity_missing.append({'factor': 'debt_pressure', 'reason': 'debt_pressure missing'})
            elif debt_pressure_actual > self.opp_booster_max_debt_pressure:
                opportunity_not_active = True
                opportunity_reasons.append({'factor': 'debt_pressure', 'value': round(debt_pressure_actual, 4), 'threshold': self.opp_booster_max_debt_pressure, 'direction': 'above', 'severity': 'diagnostic', 'message': f'debt_pressure={debt_pressure_actual:.4f} > {self.opp_booster_max_debt_pressure}'})

            if effective_data_trust is None:
                if self.opp_missing_policy == 'fail':
                    opportunity_not_active = True
                    opportunity_reasons.append({'factor': 'data_trust', 'value': None, 'threshold': self.opp_booster_min_data_trust, 'direction': 'below', 'severity': 'diagnostic', 'message': 'data_trust missing'})
                else:
                    opportunity_missing.append({'factor': 'data_trust', 'reason': 'data_trust missing'})
            elif effective_data_trust < self.opp_booster_min_data_trust:
                opportunity_not_active = True
                opportunity_reasons.append({'factor': 'data_trust', 'value': round(effective_data_trust, 2), 'threshold': self.opp_booster_min_data_trust, 'direction': 'below', 'severity': 'diagnostic', 'message': f'data_trust={effective_data_trust:.2f} < {self.opp_booster_min_data_trust}'})

            if base_confidence is None:
                if self.opp_missing_policy == 'fail':
                    opportunity_not_active = True
                    opportunity_reasons.append({'factor': 'confidence', 'value': None, 'threshold': self.opp_booster_min_confidence, 'direction': 'below', 'severity': 'diagnostic', 'message': 'confidence missing'})
                else:
                    opportunity_missing.append({'factor': 'confidence', 'reason': 'confidence missing'})
            elif base_confidence < self.opp_booster_min_confidence:
                opportunity_not_active = True
                opportunity_reasons.append({'factor': 'confidence', 'value': round(base_confidence, 2), 'threshold': self.opp_booster_min_confidence, 'direction': 'below', 'severity': 'diagnostic', 'message': f'confidence={base_confidence:.2f} < {self.opp_booster_min_confidence}'})

            breadth_score_val = breadth_result.get('score')
            if breadth_score_val is None:
                if self.opp_missing_policy == 'fail':
                    opportunity_not_active = True
                    opportunity_reasons.append({'factor': 'breadth', 'value': None, 'threshold': self.opp_booster_min_breadth, 'direction': 'below', 'severity': 'diagnostic', 'message': 'breadth missing'})
                else:
                    opportunity_missing.append({'factor': 'breadth', 'reason': 'breadth missing'})
            elif breadth_score_val < self.opp_booster_min_breadth:
                opportunity_not_active = True
                opportunity_reasons.append({'factor': 'breadth', 'value': round(breadth_score_val, 2), 'threshold': self.opp_booster_min_breadth, 'direction': 'below', 'severity': 'diagnostic', 'message': f'breadth={breadth_score_val:.2f} < {self.opp_booster_min_breadth}'})

            if growth_consistency_actual is None:
                if self.opp_missing_policy == 'fail':
                    opportunity_not_active = True
                    opportunity_reasons.append({'factor': 'growth_consistency', 'value': None, 'threshold': self.opp_booster_min_growth_consistency, 'direction': 'below', 'severity': 'diagnostic', 'message': 'growth_consistency missing'})
                else:
                    opportunity_missing.append({'factor': 'growth_consistency', 'reason': 'growth_consistency missing'})
            elif growth_consistency_actual < self.opp_booster_min_growth_consistency:
                opportunity_not_active = True
                opportunity_reasons.append({'factor': 'growth_consistency', 'value': round(growth_consistency_actual, 4), 'threshold': self.opp_booster_min_growth_consistency, 'direction': 'below', 'severity': 'diagnostic', 'message': f'growth_consistency={growth_consistency_actual:.4f} < {self.opp_booster_min_growth_consistency}'})

            before_opportunity = running_score
            opportunity_delta = 0.0
            booster_allowed = (self.opp_booster_policy != 'diagnostic_only')

            if pe_low_opportunity and not opportunity_not_active and booster_allowed:
                delta = running_score * self.opp_booster_pe_low_bonus
                factor_event = FactorEvent(
                    factor_name="opportunity_booster",
                    channel="opportunity_booster",
                    owner="OpportunityBooster",
                    effect=delta,
                    dedup_group="opportunity_booster"
                )
                trace_id = factor_registry.register_pending(factor_event)
                if factor_event.status != "rejected":
                    running_score += delta
                    factor_event.mark_score_applied(before_opportunity, running_score, target_field="running_score")
                    factor_registry.mark_applied(trace_id)
                    opportunity_delta = delta
                    opportunity_reasons.append({
                        'factor': 'pe_low_booster', 'value': round(pe_actual, 2), 'threshold': self.opp_booster_pe_low,
                        'direction': 'below', 'severity': 'positive',
                        'message': f'P/E={pe_actual:.1f} < {self.opp_booster_pe_low} → +{self.opp_booster_pe_low_bonus*100:.0f}% bonus'
                    })
                    opportunity_status = "active"
                else:
                    opportunity_status = "active"
            else:
                if self.opp_booster_policy == 'diagnostic_only' and pe_low_opportunity and not opportunity_not_active:
                    opportunity_status = "diagnostic_only"
                elif opportunity_not_active:
                    opportunity_status = "not_active"
                elif opportunity_missing:
                    opportunity_status = "unknown"
                else:
                    opportunity_status = "active"

            if opportunity_delta != 0:
                opp_reason_code = 'OPPORTUNITY_BOOSTER_APPLIED'
            elif opportunity_status == 'active':
                opp_reason_code = 'OPPORTUNITY_BOOSTER_ACTIVE_NO_DELTA'
            elif opportunity_status == 'diagnostic_only':
                opp_reason_code = 'OPPORTUNITY_BOOSTER_DIAGNOSTIC_ONLY'
            elif opportunity_status == 'not_active':
                opp_reason_code = 'OPPORTUNITY_BOOSTER_NOT_ACTIVE'
            elif opportunity_status == 'unknown':
                opp_reason_code = 'OPPORTUNITY_BOOSTER_UNKNOWN'
            else:
                opp_reason_code = 'OPPORTUNITY_BOOSTER_NOT_ACTIVE'

            # ===== ✅ F‑30: diagnostic_only در waterfall =====
            trace.append({
                'stage': 'opportunity_booster',
                'before': round(before_opportunity, 6),
                'modifier': round(opportunity_delta, 6),
                'delta': round(opportunity_delta, 6),
                'after': round(running_score, 6),
                'modifier_type': 'relative' if opportunity_delta != 0 else 'absolute',
                'modifier_value': round(1 + self.opp_booster_pe_low_bonus, 4) if opportunity_delta != 0 else 0.0,
                'reason': f'Opportunity booster status: {opportunity_status}',
                'reason_code': opp_reason_code,
                'factor_id': 'OPPORTUNITY_BOOSTER',
                'calculation_id': f"opportunity_booster_{uuid.uuid4()}",
                'opportunity_status': opportunity_status,
                'opportunity_reasons': opportunity_reasons,
                'diagnostic_only': (opportunity_status == 'diagnostic_only' and opportunity_delta == 0.0),
            })

            # FIX-#6 (app5): cash_quality is derived (not an input) so it
            # was never added to opportunity_missing, even when null. Add it
            # so the 'missing' list is complete and consistent with 'metrics'.
            if cash_quality_actual is None:
                _cq_already_fix6 = any(
                    isinstance(_m, dict) and _m.get("factor") == "cash_quality"
                    for _m in opportunity_missing
                )
                if not _cq_already_fix6:
                    opportunity_missing.append({
                        "factor": "cash_quality",
                        "reason": "cash_quality missing",
                    })
            opportunity_state = {
                "status": opportunity_status,
                "reasons": opportunity_reasons,
                "missing": opportunity_missing,
                "conditional": opportunity_conditional,
                "policy": self.opp_booster_policy,
                "metrics": {
                    "cash_quality": round(cash_quality_actual, 4) if cash_quality_actual is not None else None,
                    "cash_conversion": round(cash_conversion_actual, 4) if cash_conversion_actual is not None else None,
                    "growth_consistency": round(growth_consistency_actual, 4) if growth_consistency_actual is not None else None,
                }
            }

            # ===== Final Score & Constraint =====
            _pre_clamp_score = running_score
            final_score = max(0.0, min(100.0, running_score))
            score_before_constraint = final_score

            # ✅ Patch 8: Clamp detection + Effect registration
            _clamp_delta = final_score - _pre_clamp_score
            if abs(_clamp_delta) > 1e-12:
                trace.append({
                    'stage': 'clamp',
                    'before': round(_pre_clamp_score, 6),
                    'modifier': round(_clamp_delta, 6),
                    'delta': round(_clamp_delta, 6),
                    'after': round(final_score, 6),
                    'modifier_type': 'absolute',
                    'modifier_value': round(_clamp_delta, 6),
                    'reason': (
                        f'Score clamped to [0, 100]: '
                        f'{_pre_clamp_score:.4f} -> {final_score:.4f}'
                    ),
                    'reason_code': 'SCORE_CLAMP_APPLIED',
                    'factor_id': 'CLAMP',
                    'calculation_id': f"clamp_{uuid.uuid4()}",
                })
                _clamp_event = FactorEvent(
                    factor_name="score_clamp",
                    channel="pipeline",
                    owner="Pipeline",
                    effect=_clamp_delta,
                    dedup_group="score_clamp",
                    role="decision_grade",
                    source="pipeline",
                    source_type="mechanical",
                    direction="negative" if _clamp_delta < 0 else "positive",
                    severity="minor",
                )
                _clamp_trace_id = factor_registry.register_pending(_clamp_event)
                if _clamp_event.status != "rejected":
                    _clamp_event.mark_score_applied(_pre_clamp_score, final_score, target_field="final_score")
                    factor_registry.mark_applied(_clamp_trace_id)

            # ✅ PATCH-39a (CONTRACT-003): Provisional classification (phase 1 of 3).
            # Used only to compute membership probability for ConstraintEngine,
            # which needs a score-derived probability BEFORE applying constraints.
            # This is NOT the final classification. Do not confuse with phases 2/3.
            provisional_classification = self.classification_engine.classify(
                data=cleaned_data, mods=module_scores_dict,
                divergence=divergence, derived=derived,
                final_score=final_score, analysis_stability=analysis_stability,
                confidence=base_confidence
            )
            classification_membership_for_constraint = provisional_classification.memberships.get(
                provisional_classification.best_label, 0.5
            )

            # ===== P0 FIX: ارسال risk_level به ConstraintEngine =====
            constraint_result = self.constraint_engine.apply_constraints(
                data=cleaned_data, mod_scores=module_scores_dict,
                flags=flag_impacts_list, derived=derived,
                valuation_risk=risk_result.get('valuation_risk', {}),
                classification_probability=classification_membership_for_constraint,
                risk_level=risk_level_str,
            )
            max_allowed_stars = constraint_result.get('max_stars', 5)

            field_mapping = {
                'debt_critical': 'debt_to_asset',
                'profitability_critical': 'roe',
                'cashflow_critical': 'operating_cash_to_revenue',
                'growth_quality_critical': None,
                'growth_stability_severe': None,
                'classification_uncertainty': None,
            }
            for trace_entry in constraint_result.get('constraint_trace', []):
                rule_id = trace_entry.get('rule_id', '')
                field_name = field_mapping.get(rule_id)
                if field_name and hasattr(cleaned_data, '_lineage'):
                    details = get_field_eligibility_details(cleaned_data, field_name)
                    trace_entry['eligibility_details'] = details

            constraint_applied = constraint_result.get('max_stars', 5) < 5

            # FIX-15: explicit 'constraint' trace step.
            # Constraint affects STARS only, never score. Emitting this
            # step disambiguates 'not executed' (missing) from 'executed
            # with no score effect' (delta=0) in score_pipeline, and makes
            # after_constraint a real value rather than null.
            trace.append({
                'stage': 'constraint',
                'before': round(running_score, 6),
                'modifier': 0.0,
                'delta': 0.0,
                'after': round(running_score, 6),
                'modifier_type': 'absolute',
                'modifier_value': 0.0,
                'reason': (
                    f"Constraint applies star cap only "
                    f"(max_stars={max_allowed_stars}, "
                    f"applied={constraint_applied}); score unchanged."
                ),
                'reason_code': (
                    'CONSTRAINT_STARS_ONLY' if constraint_applied
                    else 'CONSTRAINT_NONE'
                ),
                'factor_id': 'CONSTRAINT',
                'dedup_factor': 'constraint',
                'calculation_id': f"constraint_{uuid.uuid4()}",
                'constraint_effect_type': 'stars_only',
                'max_allowed_stars': max_allowed_stars,
                'constraint_applied': constraint_applied,
            })

            final_score = max(0.0, min(100.0, final_score))
            final_score_raw = final_score
            final_score_canonical = round(final_score_raw, 2)

            # ✅ PATCH-39a (CONTRACT-003): Main classification (phase 2 of 3).
            # Uses post-constraint score. This is the classification consumed by
            # recommendation, narrative, and result projection.
            classification_obj = self.classification_engine.classify(
                data=cleaned_data, mods=module_scores_dict,
                divergence=divergence, derived=derived,
                final_score=final_score_canonical, analysis_stability=analysis_stability,
                confidence=base_confidence
            )

            trace.append({
                'stage': 'finalize',
                'before': round(final_score_raw, 6),
                'modifier': round(final_score_canonical - final_score_raw, 6),
                'delta': round(final_score_canonical - final_score_raw, 6),
                'after': round(final_score_canonical, 6),
                'modifier_type': 'absolute',
                'modifier_value': round(final_score_canonical - final_score_raw, 6),
                'reason': 'Rounding',
                'reason_code': 'ROUNDING',
                'factor_id': 'FINALIZE',
                'calculation_id': f"finalize_{uuid.uuid4()}",
                'is_rounding': True,
            })

            # app146: capture pre-gate rounded value for score_pipeline
            _after_finalize_value = final_score_canonical

            final_score_canonical = self._apply_canonical_gate(final_score_canonical, cleaned_data, trace)

            # app146: capture post-gate value for score_pipeline
            _after_canonical_gate_value = final_score_canonical

            # ✅ Patch 15-fixed: re-classify after canonical_gate
            # (original classification was computed with pre-gate score)
            # ✅ PATCH-39a (CONTRACT-003): Final classification (phase 3 of 3).
            # Re-runs classification after canonical_gate, because the gate
            # may have changed the score slightly. If canonical_gate is
            # disabled (default), this recompute is a no-op but kept for
            # consistency across all execution paths.
            # F1-7: phase-3 classification runs only when canonical_gate
            # actually changed the score. Otherwise phase-2 classification
            # remains authoritative and phase-3 is redundant.
            _cg_status = getattr(self, '_last_canonical_gate_status', None) or {}
            _should_run_phase3 = bool(_cg_status.get('score_changed', False))
            if _should_run_phase3:
                try:
                    post_gate_classification = self.classification_engine.classify(
                        data=cleaned_data,
                        mods=module_scores_dict,
                        divergence=divergence,
                        derived=derived,
                        final_score=final_score_canonical,
                        analysis_stability=analysis_stability,
                        confidence=base_confidence,
                    )
                    classification_obj = post_gate_classification
                    logger.debug(
                        "PATCH-39a: phase-3 classification (post-gate); "
                        "score=%.2f, label=%s",
                        final_score_canonical,
                        getattr(post_gate_classification, 'best_label', 'unknown'),
                    )
                except Exception as _cg_err:
                    self._phase3_failed = True  # U1
                    logger.error(
                        "PATCH-39a: phase-3 classification failed: %s", _cg_err,
                        exc_info=True,
                    )
            else:
                logger.debug(
                    "F1-7: phase-3 skipped (canonical_gate.score_changed=False); "
                    "phase-2 classification kept: %s",
                    getattr(classification_obj, 'best_label', 'unknown'),
                )
            # app15 (2026-11-03): emit recommendation stage trace.
            # CANONICAL_EFFECT_CHAIN declares 'recommendation' but no
            # trace entry was emitted for it. This is a POLICY-only
            # stage: it produces the recommendation string but does
            # NOT change final_score. A delta=0 trace entry keeps the
            # chain in sync with the trace and prevents audit
            # confusion ("recommendation stage missing").
            trace.append({
                'stage': 'recommendation',
                'before': round(final_score_canonical, 6),
                'modifier': 0.0,
                'delta': 0.0,
                'after': round(final_score_canonical, 6),
                'modifier_type': 'absolute',
                'modifier_value': 0.0,
                'reason': 'Recommendation generation (policy stage, no score effect)',
                'reason_code': 'RECOMMENDATION_POLICY_ONLY',
                'factor_id': 'RECOMMENDATION',
                'calculation_id': f"recommendation_{uuid.uuid4()}",
                'policy_only': True,
            })
            final_trace = trace
            self._validate_pipeline_trace(final_trace, final_score_canonical)

            # ===== Conviction & Gate =====
            # # app22: removed flag_severity_score + classification_probability (F-160 D1=A)
            raw_conviction = confidence_manager.compute_conviction(
                analysis_confidence=base_confidence,
                data=cleaned_data,
                module_scores={mod: module_scores_dict[mod]['score'] for mod in module_scores_dict},
                risk_level=risk_level_str,
                evidence_confidence_mode=True,
            )

            raw_conviction, adjusted_conviction, stability_factor, _ = confidence_manager.apply_stability_confidence(
                conviction=raw_conviction,
                analysis_stability=analysis_stability,
                data=cleaned_data
            )

            conviction = adjusted_conviction

            confidence_obj = Confidence(
                score=round(base_confidence, 1),
                breakdown={
                    'data_trust': round(effective_data_trust, 2),
                    'stability': round(analysis_stability, 2),
                    'conviction': _floor_conviction(conviction, 4)  # ✅ P0 FIX
                }
            )

            if conviction >= self.gate_thresholds["FULL"]:
                gate = "FULL"
            elif conviction >= self.gate_thresholds["CONDITIONAL"]:
                gate = "CONDITIONAL"
            elif conviction >= self.gate_thresholds["WEAK"]:
                gate = "WEAK"
            else:
                gate = "NO_VERDICT"

            data_risk_level = risk_result.get('risk_aggregation', {}).get('data_risk', {}).get('level', 'low')
            if self.data_risk_gate_policy != 'none' and data_risk_level in ('high', 'critical'):
                original_gate = gate
                if self.data_risk_gate_policy == 'cap_full_to_conditional':
                    if data_risk_level == 'high' and gate == 'FULL':
                        gate = self.data_risk_high_gate
                    elif data_risk_level == 'critical' and gate in ('FULL', 'CONDITIONAL'):
                        gate = self.data_risk_critical_gate
                elif self.data_risk_gate_policy == 'cap_to_weak':
                    if data_risk_level in ('high', 'critical') and gate in ('FULL', 'CONDITIONAL'):
                        gate = 'WEAK'
                elif self.data_risk_gate_policy == 'block_decision' and data_risk_level == 'critical':
                    gate = 'NO_VERDICT'
                if gate != original_gate:
                    logger.info(f"Data risk gate override: {original_gate} -> {gate} (data_risk={data_risk_level}, policy={self.data_risk_gate_policy})")

            EPS = 1e-6
            if gate == "FULL":
                conviction = max(self.gate_thresholds["FULL"], conviction)
            elif gate == "CONDITIONAL":
                conviction = min(self.gate_thresholds["FULL"] - EPS, max(self.gate_thresholds["CONDITIONAL"], conviction))
            elif gate == "WEAK":
                conviction = min(self.gate_thresholds["CONDITIONAL"] - EPS, max(self.gate_thresholds["WEAK"], conviction))
            elif gate == "NO_VERDICT":
                conviction = min(self.gate_thresholds["WEAK"] - EPS, conviction)

            adjusted_conviction = conviction
            # F-87 (app28): pass FLOORED conviction to trace so it
            # matches decision_state.confidence.conviction. Previously
            # trace stored the raw float (e.g., 0.649999) while
            # decision_state stored floored (0.6499), creating a
            # spurious mismatch for audit consumers.
            confidence_manager.update_final_conviction(
                _floor_conviction(conviction, 4)
            )

            gate_threshold = self.gate_thresholds.get(gate, self.gate_thresholds["NO_VERDICT"])
            gate_rule = self._gate_rule(gate)

            # ===== A-5 FIX: gate فقط در حالت NO_VERDICT روی star cap اثر می‌گذارد =====
            # star cap صرفاً از ConstraintEngine/RecommendationEngine می‌آید.
            # برای FULL/CONDITIONAL/WEAK هیچ cap اضافه‌ای اعمال نمی‌شود.
            if gate == "NO_VERDICT":
                max_allowed_stars = 0

            # ثبت thresholds observations
            if gate == "FULL":
                self.runtime_collector.observe_threshold(
                    threshold_id="THR_GATE_FULL", observed_value=_floor_conviction(conviction, 4), evaluated=True,
                    triggered=True, effect_executed=True, effect_value="FULL",
                    effect_id="EFF_GATE_FULL", source_location="pipeline.py::Pipeline.run"
                )
            elif gate == "CONDITIONAL":
                self.runtime_collector.observe_threshold(
                    threshold_id="THR_GATE_CONDITIONAL", observed_value=_floor_conviction(conviction, 4), evaluated=True,
                    triggered=True, effect_executed=True, effect_value="CONDITIONAL",
                    effect_id="EFF_GATE_CONDITIONAL", source_location="pipeline.py::Pipeline.run"
                )
            elif gate == "NO_VERDICT":
                self.runtime_collector.observe_threshold(
                    threshold_id="THR_GATE_WEAK_BOUNDARY", observed_value=_floor_conviction(conviction, 4), evaluated=True,
                    triggered=True, effect_executed=True, effect_value="WEAK or NO_VERDICT",
                    effect_id="EFF_GATE_WEAK_BOUNDARY", source_location="pipeline.py::Pipeline.run"
                )
            else:
                self.runtime_collector.observe_threshold(
                    threshold_id="THR_GATE_WEAK_BOUNDARY", observed_value=_floor_conviction(conviction, 4), evaluated=True,
                    triggered=True, effect_executed=True, effect_value=gate,
                    effect_id="EFF_GATE_WEAK_BOUNDARY", source_location="pipeline.py::Pipeline.run"
                )

            data_trust_passed = effective_data_trust >= self.data_trust_gate_threshold
            self.runtime_collector.observe_threshold(
                threshold_id="THR_DATA_TRUST_GATE_THRESHOLD", observed_value=round(effective_data_trust, 2),
                evaluated=True, triggered=data_trust_passed, effect_executed=data_trust_passed,
                effect_value="PASS" if data_trust_passed else "FAIL",
                effect_id="EFF_DATA_TRUST_GATE", source_location="pipeline.py::Pipeline.run"
            )
            # P0-2: emit gate effect observation (completes effect_observations)
            _p0_2_gate_effect_id = {
                "FULL": "EFF_GATE_FULL",
                "CONDITIONAL": "EFF_GATE_CONDITIONAL",
                "WEAK": "EFF_GATE_WEAK_BOUNDARY",
                "NO_VERDICT": "EFF_GATE_WEAK_BOUNDARY",
            }.get(gate)
            if _p0_2_gate_effect_id is not None:
                _p0_2_gate_threshold_id = (
                    "THR_GATE_FULL" if gate == "FULL" else
                    "THR_GATE_CONDITIONAL" if gate == "CONDITIONAL" else
                    "THR_GATE_WEAK_BOUNDARY"
                )
                self.runtime_collector.observe_effect(
                    effect_id=_p0_2_gate_effect_id,
                    observed_magnitude=gate,
                    applied=True,
                    numeric_impact=None,
                    source_threshold_id=_p0_2_gate_threshold_id,
                    source_location="pipeline.py::Pipeline.run",
                )
            # P0-2: emit data trust gate effect observation
            self.runtime_collector.observe_effect(
                effect_id="EFF_DATA_TRUST_GATE",
                observed_magnitude=round(effective_data_trust, 2),
                applied=data_trust_passed,
                numeric_impact=None,
                source_threshold_id="THR_DATA_TRUST_GATE_THRESHOLD",
                source_location="pipeline.py::Pipeline.run",
            )

            # ✅ PATCH-04 FIX (BUG-004): flags پاس داده می‌شود تا FLAG_STAR_CAPS اعمال شوند
            smart_rules_result = self.recommendation_engine.apply_smart_rules(
                data=cleaned_data, mod_scores=module_scores_dict,
                risk_assessment=risk_result,
                classification_label=classification_obj.best_label,
                classification_probability=classification_obj.memberships.get(classification_obj.best_label, 0.5),
                derived=derived,
                flags=flag_impacts_list,
                gate=gate  # P0-1: pass gate for star cap
            )

            decision_gate_trace = self._build_decision_gate_trace(
                conviction=conviction, gate=gate, conviction_gate_threshold=gate_threshold,
                risk_level=risk_level_str, data_trust=effective_data_trust,
                smart_rules_result=smart_rules_result, constraint_result=constraint_result,
                flag_rec_cap=flag_rec_cap
            )

            blocking_gates = [g for g in decision_gate_trace if g.get('blocking')]
            decision_usable = len(blocking_gates) == 0

            # ===== A-09 MODERATE (2026-10-31) =====
            # BLOCKED_FOR_DECISION => decision_usable = False
            # PROVISIONAL          => unchanged (A-07 warning present)
            # FULL                 => no change
            _a09_ds = getattr(self, '_last_data_sufficiency', None)
            _a09_gate = "BLOCKED_FOR_DECISION"
            try:
                if _a09_ds is not None and callable(getattr(_a09_ds, 'to_dict', None)):
                    _a09_dict = _a09_ds.to_dict()
                elif isinstance(_a09_ds, dict):
                    _a09_dict = _a09_ds
                else:
                    _a09_dict = None
                if isinstance(_a09_dict, dict):
                    _a09_status = str(_a09_dict.get('status', '')).upper()
                    _a09_dg = _a09_dict.get('decision_grade')
                    if _a09_status == 'SUFFICIENT' and _a09_dg is True:
                        _a09_gate = "FULL"
                    elif _a09_status == 'PROVISIONAL':
                        _a09_gate = "PROVISIONAL_FOR_DECISION"
                    else:
                        _a09_gate = "BLOCKED_FOR_DECISION"
                else:
                    logger.warning(
                        "A-09 MODERATE: data_sufficiency unnormalizable "
                        "(fail-closed to BLOCKED_FOR_DECISION)"
                    )
                    _a09_gate = "BLOCKED_FOR_DECISION"
            except Exception as _a09_err:
                logger.warning(
                    "A-09 MODERATE: normalization failed (%s) -> fail-closed",
                    _a09_err,
                )
                _a09_gate = "BLOCKED_FOR_DECISION"

            if _a09_gate in ("BLOCKED_FOR_DECISION", "PROVISIONAL_FOR_DECISION"):
                if decision_usable:
                    logger.warning(
                        "Patch22: data_sufficiency=%s overrides decision_usable -> False",
                        _a09_gate,
                    )
                _a09_is_provisional = _a09_gate == "PROVISIONAL_FOR_DECISION"
                _a09_blocker = {
                    "gate_id": "DATA_SUFFICIENCY_GATE",
                    "input": _a09_gate,
                    "threshold": "SUFFICIENT_AND_DECISION_GRADE",
                    "operator": "==",
                    "passed": False,
                    "blocking": True,
                    "reason_code": ("DATA_SUFFICIENCY_PROVISIONAL" if _a09_is_provisional
                                    else "DATA_SUFFICIENCY_BLOCKED"),
                    "detail": ("Score is diagnostic only: data sufficiency is PROVISIONAL"
                               if _a09_is_provisional else
                               "Data sufficiency is BLOCKED_FOR_DECISION"),
                    "source": "pipeline.Patch22_DATA_SUFFICIENCY_GATE",
                }
                decision_gate_trace = list(decision_gate_trace) + [_a09_blocker]
                blocking_gates = list(blocking_gates) + [_a09_blocker]
                decision_usable = False
            # ===== end A-09 MODERATE =====

            risk_level_canonical = risk_level_str.lower()

            # ===== P0 FIX: شفاف‌سازی Data Risk Gate =====
            if self.data_risk_gate_policy == 'none':
                data_risk_gate_applied = False
                data_risk_gate_reason = "diagnostic_only"
                data_risk_warning = "Data risk is high but policy is diagnostic only." if data_risk_level in ('high','critical') else None
            else:
                data_risk_gate_applied = (data_risk_level in ('high','critical') and self.data_risk_gate_policy != 'none')
                data_risk_gate_reason = "applied" if data_risk_gate_applied else "not_applied"
                data_risk_warning = None

            # ===== P0 FIX: محاسبه overall_decision_risk_level =====
            # ✅ PATCH-70 (Cycle 2, F-01):
            #   قبل از این patch، risk_order فقط سه سطح canonical داشت
            #   ('low', 'medium', 'high', 'critical') در حالی که
            #   RiskEngine._compute_data_risk چهار سطح تولید می‌کند:
            #   'low', 'moderate', 'high', 'critical'.
            #
            #   نتیجه: 'moderate' با .get(..., 0) به 'low' تنزل می‌کرد و
            #   overall_decision_risk_level پایین‌تر از واقعیت گزارش می‌شد.
            #
            #   'moderate' در این mapping معادل 'medium' است (alias).
            #
            # مرجع: ممیزی Cycle 2 — F-01.
            risk_order = {
                'low': 0,
                'moderate': 1,   # ← alias of medium (canonical)
                'medium': 1,
                'high': 2,
                'critical': 3,
            }
            # ✅ D-4: derive level from C-3 canonical decision score.
            # Rationale: risk_result['overall_decision_risk_score'] is the
            # canonical decision_risk = max(fundamental, w*data) from C-3
            # (app21). Deriving level from score ensures the two fields
            # never diverge — fix for the te22 mismatch where
            # score=19.56 (Medium band) coexisted with level='Critical'.
            _decision_score = risk_result.get('overall_decision_risk_score')
            if _decision_score is not None:
                # Bands aligned with RiskEngine.risk_level_thresholds.
                _thr_medium = self.tm.get_value("THR_RISK_LEVEL_MEDIUM", default=10.0)
                _thr_high = self.tm.get_value("THR_RISK_LEVEL_HIGH", default=20.0)
                _thr_critical = self.tm.get_value("THR_RISK_LEVEL_CRITICAL", default=30.0)
                # app56b: lowercase (machine style); narrative_engine
                # downstream checks `in ("high", "critical")`
                if _decision_score >= _thr_critical:
                    overall_decision_risk_level = 'critical'
                elif _decision_score >= _thr_high:
                    overall_decision_risk_level = 'high'
                elif _decision_score >= _thr_medium:
                    overall_decision_risk_level = 'medium'
                else:
                    overall_decision_risk_level = 'low'
            else:
                # Fallback: legacy max() logic when C-3 score missing.
                overall_risk_idx = max(
                    risk_order.get(risk_level_str.lower(), 0),
                    risk_order.get(data_risk_level, 0)
                )
                # app56b: lowercase legacy fallback list
                overall_decision_risk_level = ['low', 'medium', 'high', 'critical'][overall_risk_idx]

            # PATCH-S06 (Cycle 3): propagate structural-gate promotion.
            # Root cause (F-06): risk_level_str may have been promoted by
            # structural gates (leverage / roe / cash) inside
            # RiskEngine._get_risk_level. However the D-4 block above
            # derives overall_decision_risk_level from the raw
            # _decision_score, which reflects the PRE-promotion score.
            # Result (observed in dasove + kemanganez):
            #     risk.risk_level = 'medium'
            #     risk_details.combined.level = 'low'  ← inconsistent
            # Fix: ensure overall_decision_risk_level is at least as
            # severe as the (possibly promoted) risk_level_str. This
            # preserves the semantic invariant that combined risk must
            # be >= its fundamental component.
            _s06_order = {'low': 0, 'medium': 1, 'high': 2, 'critical': 3}
            _s06_fund_key = str(risk_level_str).strip().lower()
            _s06_over_key = str(overall_decision_risk_level).strip().lower()
            if _s06_order.get(_s06_fund_key, 0) > _s06_order.get(_s06_over_key, 0):
                _s06_before = overall_decision_risk_level
                # app56b: lowercase for downstream consistency
                overall_decision_risk_level = str(risk_level_str).strip().lower()
                if self.runtime_collector:
                    self.runtime_collector.add_observation(
                        category="risk",
                        event="s06_overall_level_promoted",
                        details={
                            "before": _s06_before,
                            "after": overall_decision_risk_level,
                            "source": "PATCH-S06",
                            "reason": (
                                "structural gate promotion in RiskEngine "
                                "not reflected by score-based derivation"
                            ),
                        },
                    )
                logger.info(
                    "PATCH-S06: overall_decision_risk_level promoted %s -> %s "
                    "(structural gate propagation)",
                    _s06_before, overall_decision_risk_level,
                )

            # ✅ P0 FIX (R15.66): استفاده از _floor_conviction به‌جای round(.,4)
            # دلیل: round(0.499999, 4) = 0.5 از مرز WEAK عبور می‌کند.
            _conviction_stored = _floor_conviction(conviction, 4)
            _raw_conviction_stored = _floor_conviction(raw_conviction, 4)
            _adjusted_conviction_stored = _floor_conviction(adjusted_conviction, 4)

            decision_confidence = {
                "score": confidence_obj.score,
                "conviction": _conviction_stored,                   # ← P0 FIX
                "gate": gate,
                "gate_threshold": round(gate_threshold, 2),
                "gate_rule": gate_rule,
                "decision_usable": decision_usable,
                "full_conviction": gate == "FULL",
                "gate_description": f"Conviction-based gate: {gate} (threshold={gate_threshold:.2f})",
                "source": "pipeline",
                "reason": f"conviction={conviction:.3f} vs threshold={gate_threshold:.2f}; blocking gates: {blocking_gates}",
                "risk_level": risk_level_canonical,
                "data_trust_gate_threshold": self.data_trust_gate_threshold,
                "decision_gate_trace": decision_gate_trace,
                "conviction_scale": "0_1",
                "confidence_scale": "0_100",
                "raw_conviction": _raw_conviction_stored,           # ← P0 FIX
                "adjusted_conviction": _adjusted_conviction_stored, # ← P0 FIX
                "stability_factor": round(stability_factor, 4),
                "stability_application_count": 1,
                "data_risk_level": data_risk_level,
                "data_risk_gate_policy": self.data_risk_gate_policy,
                "data_risk_gate_applied": data_risk_gate_applied,
                "data_risk_gate_reason": data_risk_gate_reason,
                "data_risk_warning": data_risk_warning,
                "overall_decision_risk_level": overall_decision_risk_level,
            }

            # ✅ D-2 (Phase B): project three distinct confidences.
            # Pure projection: no score mutation. Uses the D-2 methods
            # added in app39 (get_data_confidence / get_model_confidence /
            # get_decision_confidence). Values are additive — they do NOT
            # replace the existing 'score' field, which remains the
            # historical 'conviction-weighted confidence'.
            try:
                _d2_data = confidence_manager.get_data_confidence(cleaned_data)
                _d2_model = confidence_manager.get_model_confidence(
                    {k: {'score': v.get('score')}
                     for k, v in module_scores_dict.items()}
                )
                _d2_decision = confidence_manager.get_decision_confidence(
                    _conviction_stored, _d2_data, _d2_model
                )
                decision_confidence["data_confidence"] = _d2_data
                decision_confidence["model_confidence"] = _d2_model
                decision_confidence["decision_confidence"] = _d2_decision
            except Exception as _d2_err:
                logger.warning(
                    f"D-2: three-confidence projection failed: {_d2_err}",
                    exc_info=True,
                )
                decision_confidence["data_confidence"] = None
                decision_confidence["model_confidence"] = None
                decision_confidence["decision_confidence"] = None

            # ===== Recommendation Generation =====
            base_stars = self._compute_base_stars(final_score_canonical, smart_rules_result)

            rec_result = self.recommendation_engine.generate(
                base_stars=base_stars,
                max_allowed_stars=max_allowed_stars
            )
            recommendation = rec_result['recommendation']
            stars = rec_result['final_stars']
            decision_trace = rec_result.get('decision_trace', {})

            # D-01/O-74 (app22): track APP70 forced-sell for limiting_reasons
            _app70_forced_sell_msg = None

            if decision_usable:
                initial_rec = recommendation
                _pre_reconcile_rec = recommendation
                recommendation, stars = self._reconcile_classification_recommendation(
                    classification_obj.best_label,
                    recommendation,
                    stars,
                    max_allowed_stars,
                    classification_membership=classification_obj.memberships.get(classification_obj.best_label, 0.5)
                )
                # RECONCILE_CLASSIFICATION_POLICY_TRACE:
                # _reconcile_classification_recommendation is a POLICY
                # override (see DECISION_SEMANTICS.md PART B.3 + C.5).
                # It may upgrade OR downgrade recommendation based on
                # classification label + membership.
                if recommendation != _pre_reconcile_rec:
                    _rec_rank_map = {
                        'strong_buy': 5, 'buy': 4, 'hold_cautious': 3,
                        'hold': 2, 'reduce': 1, 'sell': 0,
                    }
                    _rec_rank_map_with_gate = {
                        **{k: v for k, v in _rec_rank_map.items()},
                        'buy_conditional': 4,
                        'hold_conditional': 2,
                    }
                    _from_rank = _rec_rank_map_with_gate.get(_pre_reconcile_rec, 2)
                    _to_rank = _rec_rank_map_with_gate.get(recommendation, 2)
                    _reconcile_direction = (
                        "upgrade" if _to_rank > _from_rank
                        else "downgrade" if _to_rank < _from_rank
                        else "lateral"
                    )
                    decision_trace.setdefault(
                        'policy_overrides', []
                    ).append({
                        'rule': 'RECONCILE_CLASSIFICATION_POLICY',
                        'authority': 'POLICY',
                        'trigger': (
                            f"classification={classification_obj.best_label!r}, "
                            f"membership="
                            f"{classification_obj.memberships.get(classification_obj.best_label, 0.5):.2f}"
                        ),
                        'effect': f"recommendation {_reconcile_direction}",
                        'from_recommendation': _pre_reconcile_rec,
                        'to_recommendation': recommendation,
                        'direction': _reconcile_direction,
                        'classification_label': classification_obj.best_label,
                        'source': 'pipeline.py::_reconcile_classification_recommendation',
                        'declared_in': 'DECISION_SEMANTICS.md PART C.5 (upgraded to DECLARED)',
                    })

                stars = min(stars, max_allowed_stars)
                if stars > max_allowed_stars:
                    raise FISError(f"Star cap violated: {stars} > {max_allowed_stars}")

                star_to_rec = {0:'sell', 1:'reduce', 2:'hold', 3:'hold_cautious', 4:'buy', 5:'strong_buy'}
                rec_rank_map = {'strong_buy':5, 'buy':4, 'hold_cautious':3, 'hold':2, 'reduce':1, 'sell':0}
                if rec_rank_map.get(recommendation, 2) > stars:
                    recommendation = star_to_rec.get(stars, 'hold')

                if recommendation != initial_rec:
                    decision_trace['recommendation_changes'] = {
                        'initial': initial_rec,
                        'final': recommendation,
                        'reason': f"Reconciled with classification '{classification_obj.best_label}' and star cap"
                    }
                decision_trace['final_stars'] = stars
                decision_trace['recommendation'] = recommendation
                decision_trace['display_recommendation'] = recommendation
                decision_trace['canonical_recommendation'] = recommendation

                # APP70: P0 invariant — critical risk must yield
                # recommendation in {sell, reduce, None}. Otherwise
                # orchestrator._validate_decision_state raises FISError.
                #
                # Authority: POLICY (see DECISION_SEMANTICS.md PART B.3).
                # Trace: APP70_DECISION_POLICY_TRACE below.
                if str(risk_level_str).strip().lower() == "critical":
                    if recommendation not in ("sell", "reduce", None):
                        _pre_app70_rec = recommendation
                        logger.warning(
                            "APP70: critical risk with rec='%s' "
                            "violates P0 invariant; forcing 'sell'",
                            recommendation,
                        )
                        recommendation = "sell"
                        decision_trace['recommendation'] = recommendation
                        decision_trace['display_recommendation'] = recommendation
                        decision_trace['canonical_recommendation'] = recommendation
                        if 'recommendation_changes' in decision_trace:
                            decision_trace['recommendation_changes']['final'] = "sell"
                            decision_trace['recommendation_changes']['reason'] = (
                                str(decision_trace['recommendation_changes'].get('reason', ''))
                                + " [APP70: critical risk override]"
                            )
                        else:
                            decision_trace['recommendation_changes'] = {
                                'initial': _pre_app70_rec,
                                'final': "sell",
                                'reason': "APP70: critical risk forces sell",
                            }
                        # APP70_DECISION_POLICY_TRACE: explicit declaration
                        # so that downstream consumers (Mode A, audit,
                        # DECISION_SEMANTICS) can see the override.
                        decision_trace.setdefault(
                            'policy_overrides', []
                        ).append({
                            'rule': 'APP70_CRITICAL_RISK_FORCE_SELL',
                            'authority': 'POLICY',
                            'trigger': 'risk_level == critical',
                            'effect': 'recommendation = sell',
                            'from_recommendation': _pre_app70_rec,
                            'to_recommendation': "sell",
                            # I-2 marker (CONTRACT_AMBIGUITY documentation).
                            # Current policy: stars are INDEPENDENT of
                            # recommendation. APP70 modifies only
                            # recommendation, NOT stars. If contract
                            # decision later selects Option B (stars
                            # coupled), this marker must be updated and
                            # stars = min(stars, 1) added.
                            '_stars_independent_of_recommendation': True,
                            '_contract_status': 'CONTRACT_AMBIGUITY',
                            '_contract_resolution_options': [
                                'A: stars independent (current behavior)',
                                'B: stars <= 1 for critical+sell',
                            ],
                            '_resolution_reference': 'DECISION_SEMANTICS pending',
                            'source': 'pipeline.py::APP70',
                            'declared_in': 'DECISION_SEMANTICS.md PART C.6',
                        })
                        # D-01/O-74 (app22): capture for limiting_reasons
                        _app70_forced_sell_msg = (
                            "forced_sell_by_APP70: critical risk override "
                            "({} -> sell)".format(_pre_app70_rec)
                        )

            recommendation_base = decision_trace.get('initial_recommendation', recommendation)
            raw_recommendation = recommendation_base if decision_usable else None

            if decision_usable and gate != "NO_VERDICT":
                canonical_recommendation = recommendation
                display_recommendation = recommendation
                recommendation_source = "decision_engine"
            else:
                canonical_recommendation = None
                display_recommendation = None
                recommendation_source = "NO_VERDICT_FALLBACK"

            if not decision_usable:
                decision_trace['recommendation_label'] = None
                decision_trace['initial_recommendation'] = None
                decision_trace['raw_recommendation'] = None
                decision_trace['canonical_recommendation'] = None
                decision_trace['display_recommendation'] = None
            else:
                decision_trace['recommendation_label'] = recommendation
                decision_trace['initial_recommendation'] = recommendation_base
                decision_trace['raw_recommendation'] = raw_recommendation
                decision_trace['canonical_recommendation'] = canonical_recommendation
                decision_trace['display_recommendation'] = display_recommendation

            # ===== P0 FIX: پر کردن Compact Decision Trace =====
            decision_trace['base_stars'] = base_stars
            decision_trace['effective_score_for_stars'] = round(final_score_canonical, 2)

            decision_trace['final_score'] = round(final_score_canonical, 2)
            decision_trace['final_score_canonical'] = round(final_score_canonical, 2)
            decision_trace['final_score_raw'] = round(final_score_raw, 2)
            decision_trace['classification_basis'] = 'post_constraint_score'
            decision_trace['constraint_applied'] = constraint_applied
            # FIX-08: expose cap_candidates for Mode A / Mode+ projection.
            # Downstream projection reads decision_trace.cap_resolution.cap_candidates,
            # but the pipeline previously never set it on the main path
            # (only RecommendationEngine.generate_recommendation did, which is not called).
            if 'cap_resolution' not in decision_trace:
                _cap_candidates = {
                    'smart_rules': smart_rules_result.get('max_stars', 5),
                    'constraints': constraint_result.get('max_stars', 5),
                    'flags': flag_rec_cap,
                }
                if gate == 'NO_VERDICT':
                    _cap_candidates['no_verdict'] = 2
                elif gate in ('CONDITIONAL', 'WEAK'):
                    _cap_candidates['gate'] = 3
                decision_trace['cap_resolution'] = {
                    'cap_candidates': _cap_candidates,
                    'resolved_cap': max_allowed_stars,
                    'limiting_sources': [
                        k for k, v in _cap_candidates.items()
                        if v == max_allowed_stars and v < 5  # P2-06: exclude 5 (no cap)
                    ],
                }
            # F-010 (finalize): propagate max_allowed_stars for audit traceability
            decision_trace['max_allowed_stars'] = max_allowed_stars
            decision_trace['effect_chain_order'] = self.effect_chain_order
            decision_trace['constraint_trace'] = constraint_result.get('constraint_trace', [])
            decision_trace['growth_recovery_audit'] = growth_recovery_audit
            decision_trace['score_before_constraint'] = round(score_before_constraint, 2)
            decision_trace['final_score_after_constraint'] = round(final_score_canonical, 2)
            decision_trace['interaction_missing'] = interaction_missing
            decision_trace['recommendation_base'] = recommendation_base if decision_usable else None
            decision_trace['raw_recommendation'] = raw_recommendation
            decision_trace['canonical_recommendation'] = canonical_recommendation
            decision_trace['display_recommendation'] = display_recommendation
            decision_trace['recommendation_source'] = recommendation_source
            decision_trace['trend_state'] = trend_state
            decision_trace['flag_rec_cap_source'] = {
                'cap': flag_rec_cap,
                'effective_flags_count': len([f for f in flag_impacts_list if isinstance(f, FlagItem) and f.impact != 0]),
                'zero_impact_flags_count': len([f for f in flag_impacts_list if isinstance(f, FlagItem) and f.impact == 0]),
                'all_flags_count': len(flag_impacts_list),
            }

            # ===== P0 FIX: دریافت limiting_reasons از ConfidenceManager =====
            limiting_reasons = []
            if hasattr(confidence_manager, 'get_limiting_reasons'):
                limiting_reasons = confidence_manager.get_limiting_reasons(
                    confidence=confidence_obj.score,
                    conviction=_conviction_stored,          # ← P0 FIX
                    data_trust=effective_data_trust,
                    stability=analysis_stability
                )

            if gate in ('WEAK', 'NO_VERDICT'):
                limiting_reasons.append(f"Confidence gate is {gate}")
            if data_risk_level in ('high', 'critical') and self.data_risk_gate_policy == 'none':
                limiting_reasons.append("Data risk is high but policy is diagnostic only")
            # D-01/O-74 (app22): include APP70 forced-sell
            if _app70_forced_sell_msg and _app70_forced_sell_msg not in limiting_reasons:
                limiting_reasons.append(_app70_forced_sell_msg)
            if getattr(self, '_phase3_failed', False):
                limiting_reasons.append(
                    "phase3_classification_failed: post-canonical-gate "
                    "reclassification raised; phase-2 classification retained"
                )

            limiting_reasons = list(dict.fromkeys(limiting_reasons))

            # Patch22: cross-check decision_usable vs data_sufficiency.
            # Non-decision-grade inputs may still produce a diagnostic score,
            # but the dedicated A-09 gate below blocks formal recommendation
            # authority unless status=SUFFICIENT and decision_grade=True.
            # PROVISIONAL is never promoted to official decision authority.
            _ds_local = getattr(self, '_last_data_sufficiency', None)
            # A-07 FIX-V2: normalize + fail-closed (start)
            _ds_norm = None
            _ds_normalization_error = None
            _has_to_dict = (
                _ds_local is not None
                and hasattr(_ds_local, 'to_dict')
                and callable(getattr(_ds_local, 'to_dict', None))
            )
            if _has_to_dict:
                try:
                    _ds_candidate = _ds_local.to_dict()
                    if isinstance(_ds_candidate, dict):
                        _ds_norm = _ds_candidate
                    else:
                        _ds_normalization_error = (
                            "to_dict_returned_" + type(_ds_candidate).__name__
                        )
                except Exception as _e:
                    _ds_normalization_error = (
                        "to_dict_raised_" + type(_e).__name__
                    )
            elif isinstance(_ds_local, dict):
                _ds_norm = _ds_local
            else:
                _ds_norm = None

            _ds_status_str = (
                str(_ds_norm.get('status', '')).upper()
                if isinstance(_ds_norm, dict)
                else ''
            )
            _ds_decision_grade = (
                _ds_norm.get('decision_grade')
                if isinstance(_ds_norm, dict)
                else None
            )
            _ds_is_clean = (
                _ds_status_str == 'SUFFICIENT'
                and _ds_decision_grade is True
            )
            if decision_usable and (not _ds_is_clean
                                    or _ds_normalization_error is not None):
                _ds_status = (
                    _ds_norm.get('status', 'UNKNOWN')
                    if isinstance(_ds_norm, dict) else 'UNKNOWN'
                )
                _ds_blockers = (
                    _ds_norm.get('blockers', [])
                    if isinstance(_ds_norm, dict) else []
                )
                if _ds_normalization_error is not None:
                    _ds_msg = (
                        "data_sufficiency_normalization_failed: "
                        "{}, status={}, blockers={}".format(
                            _ds_normalization_error, _ds_status,
                            _ds_blockers[:3] if _ds_blockers else [])
                    )
                else:
                    _ds_msg = (
                        "data_sufficiency_not_decision_grade: "
                        "status={}, decision_grade={}, blockers={}".format(
                            _ds_status, _ds_decision_grade,
                            _ds_blockers[:3] if _ds_blockers else [])
                    )
                if _ds_msg not in limiting_reasons:
                    limiting_reasons.append(_ds_msg)
            # A-07 FIX-V2: end
            # PATCH-APP1: re-dedupe after append to preserve dedup invariant
            limiting_reasons = list(dict.fromkeys(limiting_reasons))

            if 'limiting_factors' not in decision_trace:
                decision_trace['limiting_factors'] = {}
            decision_trace['limiting_factors']['limiting_reasons'] = limiting_reasons

            if decision_usable:
                decision_grade = recommendation_to_grade(canonical_recommendation, stars)
            else:
                decision_grade = "NO_VERDICT"

            # BUG-04 FIX: wire decision_trace for _build_decision_constraints.
            # Previously getattr(self, '_last_decision_trace', None) inside
            # _build_decision_constraints ALWAYS returned None, silently
            # killing the app218/P2-18 cap_resolution surface block. Set
            # the attribute now so cap_candidates are surfaced in
            # decision_constraints.
            self._last_decision_trace = decision_trace

            # ✅ P0 FIX (R15.66): استفاده از _conviction_stored (floored) در همهٔ فیلدها
            decision_state = {
                "final_score": round(final_score_canonical, 2),
                "classification": classification_obj.best_label,
                "risk_level": risk_level_canonical,
                "overall_decision_risk_level": overall_decision_risk_level,
                "confidence": {
                    "conviction": _conviction_stored,               # ← P0 FIX
                    "gate": gate,
                    "gate_threshold": round(gate_threshold, 2),
                    "gate_rule": gate_rule,
                    "data_trust_gate_threshold": self.data_trust_gate_threshold,
                    "conviction_scale": "0_1",
                    "raw_conviction": _raw_conviction_stored,       # ← P0 FIX
                    "adjusted_conviction": _adjusted_conviction_stored,  # ← P0 FIX
                    "stability_factor": round(stability_factor, 4),
                    "stability_application_count": 1,
                },
                "decision_usable": decision_usable,
                "raw_recommendation": raw_recommendation,
                "canonical_recommendation": canonical_recommendation,
                "display_recommendation": display_recommendation,
                "recommendation_source": recommendation_source,
                "decision_grade": decision_grade,
                "stars": {
                    "base": base_stars,
                    "max_allowed": max_allowed_stars,
                    "final": stars,
                },
                "decision_constraints": self._build_decision_constraints(
                    recommendation_initial=recommendation_base if decision_usable else None,
                    recommendation_final=recommendation if decision_usable else None,
                    smart_rules_result=smart_rules_result,
                    constraint_result=constraint_result,
                    flag_rec_cap=flag_rec_cap,
                    gate=gate,
                    stars_final=stars,
                    base_stars=base_stars,
                    max_allowed_stars=max_allowed_stars,
                    limiting_reasons=limiting_reasons,
                ),
                "limiting_reasons": limiting_reasons,
                "data_risk": {
                    "level": data_risk_level,
                    "gate_policy": self.data_risk_gate_policy,
                    "gate_applied": data_risk_gate_applied,
                    "gate_reason": data_risk_gate_reason,
                    "warning": data_risk_warning,
                },
                "missing_data_warnings": {
                    "operating_cash_to_revenue": "operating_cash_to_revenue" in missing_data_summary,
                    "cash_conversion": "cash_conversion" in missing_data_summary,
                    "note": "Some cash flow data is missing; risk assessment may be incomplete."
                }
            }

            module_scores_obj = ModuleScores(
                profitability=round(module_scores_dict['profitability']['score'], 2),
                growth=round(module_scores_dict['growth']['score'], 2),
                valuation=round(module_scores_dict['valuation']['score'], 2),
                financial_health=round(module_scores_dict['financial_health']['score'], 2),
                momentum=round(module_scores_dict['momentum']['score'], 2),
                contribution={mod: module_scores_dict[mod].get('contribution', {}) for mod in module_scores_dict}
            )

            result = AnalysisResult(
                symbol=cleaned_data.symbol,
                version=f"FIS v{self.config.version}",
                analysis_date=datetime.now(timezone.utc).isoformat(),
                annual_inflation=self.annual_inflation,
                final_score_canonical=round(final_score_canonical, 2),
                evidence_score=round(raw_evidence_score, 2),
                module_scores=module_scores_obj,
                recommendation=recommendation if decision_usable else None,
                classification=classification_obj,
                flags=flag_impacts_list,
                narrative="",
                enhanced_narrative="",
                confidence=confidence_obj,
                badges=[],
                absolute_risk=round(absolute_risk, 2),
                relative_risk=None,
                raw_data=raw_data,
                cleaned_data=cleaned_data
            )

            # ===== A-01: source period identity =====
            # Populate source_period_identity from raw_data without
            # guessing. All four fields recorded as-is. Status is
            # derived by explicit rule, not by inference. This block
            # does NOT touch any scoring path.
            _a01_pk = _raw_value("period_key")
            _a01_pl = _raw_value("period_label")
            _a01_sd = _raw_value("analysis_date")
            _a01_lu = _raw_value("last_update")
            _a01_present = sum(
                1 for _v in (_a01_pk, _a01_pl, _a01_sd, _a01_lu)
                if _v is not None
            )
            if _a01_present == 4:
                _a01_status = "PRESENT_COMPLETE"
            elif _a01_present > 0:
                _a01_status = "PRESENT_PARTIAL"
            else:
                _a01_status = "ABSENT"
            def _a01_iso(_v):
                if _v is None:
                    return None
                if isinstance(_v, str):
                    return _v
                try:
                    return (
                        _v.isoformat() if hasattr(_v, "isoformat")
                        else str(_v)
                    )
                except Exception:
                    return None
            # Preserve the approved ordinal M-axis as a first-class value.
            # The M label is the contractual period identity; dates and
            # execution timestamps remain independent metadata.
            result._period_key = _a01_pk
            result.period_key = _a01_pk
            result.source_period_identity = {
                "status": _a01_status,
                "period_key": _a01_pk,
                "period_label": _a01_pl,
                "source_date": _a01_iso(_a01_sd),
                "last_update": _a01_iso(_a01_lu),
                "report_generated_at": result.analysis_date,
                "contract": "SOURCE_PERIOD_IDENTITY",
                "contract_version": "v1.0",
                "canonical_reference": (
                    "MONTHLY_ORDINAL_PERIOD_CONTRACT.json"
                ),
                "note": (
                    "A-01: report_generated_at MUST NOT be treated "
                    "as financial_period. period_key/label may be "
                    "None. This block never guesses; status is "
                    "explicit."
                ),
            }

            # ===== P0 FIX: ست کردن risk_score و فیلدهای مرتبط =====
            result.risk_score = round(absolute_risk, 2)
            # FIX-#1 (app1): propagate data_risk_gate_policy/applied to result.
            # orchestrator._result_to_dict uses
            #   getattr(result, "data_risk_gate_policy", "unknown")
            # which ALWAYS returned "unknown" because the attribute was
            # never set on `result` (it lived on the pipeline instance).
            # Result: decision_context.data_risk_gate_policy = "unknown"
            # while decision_confidence.data_risk_gate_policy = "none".
            result.data_risk_gate_policy = self.data_risk_gate_policy
            result.data_risk_gate_applied = data_risk_gate_applied

            # ===== app407: SHADOW score attach (diagnostic only) =====
            try:
                from core_base import DEFAULT_CONFIG as _shadow_cfg_407b
                _shadow_w_407b = (_shadow_cfg_407b.get("weights", {}) or {}).get("base_weights_shadow", {}) or {}
                _sa_407 = float(weighted_reconstructed)
                _ss_407 = getattr(self, "_shadow_score_raw_407", None)
                result.score_active_raw = round(_sa_407, 4)
                if _ss_407 is not None:
                    result.score_shadow_raw = round(float(_ss_407), 4)
                    result.shadow_divergence_raw = round(abs(_sa_407 - float(_ss_407)), 4)
                    result.shadow_weights_used = dict(_shadow_w_407b)
                else:
                    result.score_shadow_raw = None
                    result.shadow_divergence_raw = None
                    result.shadow_weights_used = None
                try:
                    import json as _json407
                    import datetime as _dt407
                    import os as _os407
                    try:
                        _pipeline_dir_407 = _os407.path.dirname(_os407.path.abspath(__file__))
                    except Exception:
                        _pipeline_dir_407 = _os407.getcwd()
                    _audit_dir = _os407.path.join(_pipeline_dir_407, "audit")
                    try:
                        _os407.makedirs(_audit_dir, exist_ok=True)
                    except Exception:
                        pass
                    _rec407 = {
                        "ts": _dt407.datetime.now(_dt407.timezone.utc).isoformat().replace("+00:00", "Z"),
                        "symbol": getattr(cleaned_data, "symbol", "?"),
                        "score_active_raw": round(_sa_407, 4),
                        "score_shadow_raw": round(float(_ss_407), 4) if _ss_407 is not None else None,
                        "divergence": round(abs(_sa_407 - float(_ss_407)), 4) if _ss_407 is not None else None,
                        "weights_used_active": dict(evidence_weights) if isinstance(evidence_weights, dict) else None,
                        "weights_used_shadow": dict(_shadow_w_407b),
                    }
                    # app10 (2026-10-18): SHADOW_COMPARE writes DISABLED
                    # per user (no analysis persistence). Re-enable by
                    # setting _shadow_audit_enabled = True.
                    _shadow_audit_enabled = False
                    if _shadow_audit_enabled:
                        _log_path_407 = _os407.path.join(_audit_dir, "SHADOW_COMPARE.jsonl")
                        with open(_log_path_407, "a", encoding="utf-8") as _f407:
                            _f407.write(_json407.dumps(_rec407, ensure_ascii=False) + "\n")
                except Exception as _audit_err_407:
                    try:
                        import traceback as _tb407
                        _err_dir = _audit_dir if "_audit_dir" in dir() else "."
                        _err_path = _os407.path.join(_err_dir, "_shadow_errors.txt")
                        with open(_err_path, "a", encoding="utf-8") as _ef407:
                            _ef407.write(str(_audit_err_407) + "\n" + _tb407.format_exc() + "\n")
                    except Exception:
                        pass
            except Exception as _e407b:
                try:
                    logger.warning(f"app407 shadow attach failed: {_e407b}")
                except Exception:
                    pass
            result.risk_level = risk_level_str
            result.data_risk = risk_result.get('risk_aggregation', {}).get('data_risk', {})
            result.overall_decision_risk_level = overall_decision_risk_level
            # ✅ C-3 (Phase A): expose canonical decision risk score.
            # RiskEngine contract (app21): decision_risk = max(fundamental, w*data)
            # orchestrator._build_risk will consume this value in Phase B.
            result.overall_decision_risk_score = risk_result.get('overall_decision_risk_score')

            # ===== P0 FIX: ست کردن final_stars عمومی =====
            result.final_stars = stars
            result._stars = stars

            # ===== افزودن risk_components =====
            result.risk_components = risk_components
            if not result.risk_components:
                logger.warning("risk_components is empty; risk lineage not available.")

            # ===== افزودن gate_rule (با conviction floored) =====
            result.gate_rule = {
                "gate": gate,
                "threshold": round(gate_threshold, 2),
                "decision_usable": decision_usable,
                "reason_code": f"GATE_{gate}" if gate != "NO_VERDICT" else "CONVICTION_BELOW_THRESHOLD",
                "resolved_from": "config_or_threshold",
                "conviction": _conviction_stored,                   # ← P0 FIX
                "raw_conviction": _raw_conviction_stored,           # ← P0 FIX
                "adjusted_conviction": _adjusted_conviction_stored, # ← P0 FIX
                "stability_factor": round(stability_factor, 4),
                "data_risk_level": data_risk_level,
                "data_risk_gate_policy": self.data_risk_gate_policy,
                "data_risk_gate_applied": data_risk_gate_applied,
                "gate_rule_text": gate_rule,
            }

            # ===== افزودن stars_basis =====
            try:
                result.stars_basis = self.tm.get_star_threshold_info()
            except AttributeError:
                result.stars_basis = {
                    "base_stars": {
                        "score_80": 5,
                        "score_60": 4,
                        "score_40": 3,
                        "score_20": 2,
                        "score_0": 1,
                    },
                    "smart_rules_cap": smart_rules_result.get('max_stars', 5),
                    "constraint_cap": max_allowed_stars,
                    "flag_cap": flag_rec_cap,
                    "final_stars": stars,
                }
            if isinstance(result.stars_basis, dict):
                result.stars_basis.update({
                    "base_stars_computed": base_stars,
                    "smart_rules_cap": smart_rules_result.get('max_stars', 5),
                    "constraint_cap": max_allowed_stars,
                    "flag_cap": flag_rec_cap,
                    "final_stars": stars,
                    "final_score": round(final_score_canonical, 2),
                })

            result.trend_state = trend_state

            config_snapshot = make_serializable(copy.deepcopy(self.config.config))
            config_snapshot.setdefault('inflation', {})['annual'] = self.annual_inflation
            result.config_snapshot = config_snapshot

            calculation_id = str(uuid.uuid4())
            # ✅ B-1-PROP (Phase B): single source of truth — prefer the
            # collector's run-scoped trace_id. Fallback to input_hash[:16] only
            # if the collector unexpectedly returns None.
            try:
                _collector_trace_id = self.runtime_collector.get_current_trace_id()
            except Exception:
                _collector_trace_id = None
            result.trace_id = _collector_trace_id or input_hash[:16]
            result.calculation_id = calculation_id
            result.config_hash = config_hash

            result._score_pipeline = {
                'raw_evidence_score': raw_evidence_score,
                'weighted_module_score': raw_evidence_score,
                'evidence_score_semantics': 'raw_pre_policy',
                'base_evidence': raw_evidence_score,
                'after_policy': self._trace_after(final_trace, 'policy'),
                'after_interaction': self._trace_after(final_trace, 'interaction'),
                'after_flags': self._trace_after(final_trace, 'flags'),
                'after_missing': self._trace_after(final_trace, 'missing_data'),
                'after_risk': self._trace_after(final_trace, 'risk_total'),
                'after_growth_recovery': self._trace_after(final_trace, 'growth_recovery'),
                'after_opportunity_booster': self._trace_after(final_trace, 'opportunity_booster'),
                'after_constraint': self._trace_after(final_trace, 'constraint'),
                'raw_final_score': final_score_raw,
                # app147: expose finalize/canonical_gate stages for
                # decision_attribution reconciliation (closes F-2)
                'after_finalize': _after_finalize_value,
                'after_canonical_gate': _after_canonical_gate_value,
                'final_score': final_score_canonical,
                'final_score_canonical': final_score_canonical,
                'constraint_applied': constraint_applied,
                'effect_chain_order': self.effect_chain_order,
            }
            result.score_pipeline = result._score_pipeline

            result._decision_trace = decision_trace
            result._trace = final_trace
            result._risk_level = risk_level_str
            result._risk_details = risk_result
            result._analysis_stability = round(analysis_stability, 2)
            result._data_trust = round(effective_data_trust, 2)
            # CM-1 (app11): expose fallback provenance alongside score.
            # The score alone cannot distinguish "50.0 because good data"
            # from "50.0 because fallback fired". This field closes
            # the Phase B acceptance criterion.
            try:
                result._data_trust_status = confidence_manager.compute_data_trust_and_status(cleaned_data)
            except Exception as _cm11_err:
                logger.warning("CM-1 (app11): data_trust_status failed: %s", _cm11_err)
                result._data_trust_status = {
                    "score": result._data_trust,
                    "status": "unknown",
                    "error": "{0}:{1}".format(type(_cm11_err).__name__, _cm11_err),
                }
            result._conviction = _conviction_stored              # ← P0 FIX
            result._decision_confidence = decision_confidence
            # F0-2b: expose canonical_gate status on result for orchestrator F0-2c
            result._canonical_gate_status = getattr(self, '_last_canonical_gate_status', None)
            # PATCH-57: detect classification-recommendation mismatch.
            # classification is informational (fuzzy/discrete label);
            # recommendation is decision-grade. When they disagree
            # (e.g., classification=watchlist but recommendation=buy),
            # surface this explicitly.
            _cls_to_rec = {
                'strong_buy': 'strong_buy', 'buy': 'buy', 'near_buy': 'buy',
                'watchlist': 'hold', 'hold': 'hold', 'neutral': 'hold',
                'reduce': 'reduce', 'sell': 'sell', 'risk': 'sell', 'strong_sell': 'sell',
            }
            _cls_label = getattr(classification_obj, 'best_label', None)
            _cls_key = str(_cls_label).strip().lower().replace(' ', '_').replace('-', '_') if _cls_label else None
            _expected_rec = _cls_to_rec.get(_cls_key) if _cls_key else None
            _final_rec = decision_state.get('canonical_recommendation')
            _mismatch = bool(
                _expected_rec is not None
                and _final_rec is not None
                and _expected_rec != _final_rec
            )
            decision_state['classification_recommendation_mismatch'] = {
                'classification_label': _cls_label,
                'expected_recommendation_from_classification': _expected_rec,
                'final_recommendation': _final_rec,
                'mismatch': _mismatch,
                'note': (
                    'classification is informational; recommendation is decision-grade. '
                    'mismatch=True means they disagree (e.g., classification=watchlist, '
                    'recommendation=buy).'
                ),
            }

            result._decision_state = decision_state
            result._raw_evidence_score = raw_evidence_score
            # ✅ PATCH-21b: after Decision-1=B, interaction has no score effect,
            # so adjusted base score == policy-adjusted score.
            result._adjusted_base_score = policy_evidence_score
            result._score_trail = score_engine.get_score_trail()
            result._breadth = breadth_result
            result._derived = derived
            result._module_details = module_scores_dict
            result._data_validator_report = data_validator_report
            result._factor_registry = factor_registry
            result._factor_audit = factor_registry.get_audit_report()
            result._final_applied_effects = factor_registry.get_final_applied_effects()
            result._dedup_report = factor_registry.get_dedup_report()
            result._opportunity_state = opportunity_state
            result._inflation_regime = inflation_regime
            result._industry_resolution = _industry_resolution
            result._shrinkage_applied = getattr(
                self, "_shrinkage_applied", False)
            result._shrinkage_lambda = getattr(self, "_shrinkage_lambda", None)
            result._shrinkage_status = getattr(
                self, "_shrinkage_status", None)

            # AUD-003: industry weights audit block (diagnostic only).
            # Records per-run industry weight resolution WITHOUT changing
            # any weight or formula. Prior was applied via shrinkage but
            # was not traceable post-hoc; this block makes it explicit.
            try:
                from industry_profile import _load_priors_weights as _aud_priors_fn
                from industry_profile import get_profile as _aud_get_profile
                _aud_priors_data = _aud_priors_fn() or {}
                _aud_key = _industry_resolution.get("industry_key")
                _aud_prior = _aud_priors_data.get(_aud_key) if _aud_key else None
                _aud_profile = None
                if _aud_key:
                    try:
                        _aud_prof_obj = _aud_get_profile(_aud_key)
                        if _aud_prof_obj is not None:
                            _aud_profile = dict(_aud_prof_obj.weights)
                    except Exception:
                        pass
                _aud_sh_status = _industry_resolution.get("shrinkage_status")
                result._industry_weights_audit = {
                    "industry_key": _aud_key,
                    "source": _industry_resolution.get("source"),
                    "baseline_weights": dict(regime_output.weights),
                    "industry_profile_weights": _aud_profile,
                    "prior_weights": dict(_aud_prior) if _aud_prior else None,
                    "shrinkage_lambda": _industry_resolution.get("shrinkage_lambda"),
                    "shrinkage_status": _aud_sh_status,
                    "shrinkage_applied": bool(_aud_sh_status == "APPLIED_UNVALIDATED"),
                    "final_weights": dict(_industry_resolution["weights"]),
                    "audit_note": _industry_resolution.get("audit_note"),
                    "note": (
                        "AUD-003: diagnostic only. No weight was modified "
                        "by this block. Read-only per-run traceability."
                    ),
                }
            except Exception as _aud_err:
                result._industry_weights_audit = {
                    "error": "{}:{}".format(type(_aud_err).__name__, _aud_err),
                    "note": "AUD-003 audit block failed; no weights changed.",
                }
            result._industry_missing_warning = getattr(
                self, "_industry_missing_warning", False)
            result._industry_missing_reason = getattr(
                self, "_industry_missing_reason", None)
            result._interaction_missing = interaction_missing
            result._policy_modifiers = policy_modifiers
            result._missing_data_summary = missing_data_summary
            # PATCH-66c: expose final applied weights as dynamic_weights
            result._dynamic_weights = (
                dict(evidence_weights) if isinstance(evidence_weights, dict) else {}
            )

            result._confidence_trace = confidence_manager.get_last_trace() if hasattr(confidence_manager, 'get_last_trace') else {}
            result._data_trust_trace = {
                'validator_report': data_validator_report,
                'quality_report': getattr(cleaned_data, '_quality_report', None)
            }

            result._constraint_result = constraint_result

            result._causal_audit = self._build_causal_audit(cleaned_data, derived, module_scores_dict)
            result._calibration = self._build_calibration_block(
                evidence_weights, interaction_result, policy_modifiers, regime_output,
                bubble_output, pre_priced_output
            )
            result._drivers = self._build_drivers(module_scores_dict)

            result._runtime_evidence = self.runtime_collector.snapshot()
            result._threshold_verification = self.runtime_collector.verify_thresholds()

            # ===== P0 FIX: انتقال runtime_evidence =====
            try:
                result.runtime_evidence = self.runtime_collector.to_dict_list()
            except AttributeError:
                result.runtime_evidence = self.runtime_collector.snapshot()

            if factor_registry.has_pending_factors():
                raise FISError("There are pending factors that were not applied or rejected.")

            effect_summary = factor_registry.get_summary()
            # ===== P0 FIX: اطمینان از total_events =====
            total_events = effect_summary.get('applied_count', 0) + effect_summary.get('rejected_count', 0) + effect_summary.get('pending_count', 0)
            effect_summary['total_events'] = total_events
            # گرد کردن مقادیر effect_summary
            if 'total_applied_effect' in effect_summary:
                effect_summary['total_applied_effect'] = round(effect_summary['total_applied_effect'], 2)

            # ✅ باگ‌جدید FIX: همگام‌سازی effect_summary با runtime_collector
            try:
                if self.runtime_collector:
                    rc_effects = getattr(self.runtime_collector, 'effect_observations', []) or []
                    applied_rc = [e for e in rc_effects if getattr(e, 'applied', False)]
                    rejected_rc = [e for e in rc_effects if not getattr(e, 'applied', False)]

                    effect_summary['runtime_effect_observations'] = {
                        "applied_count": len(applied_rc),
                        "rejected_count": len(rejected_rc),
                        "total_observed": len(rc_effects),
                        "applied_effect_ids": [
                            getattr(e, 'effect_id', None) for e in applied_rc
                        ],
                        "rejected_effect_ids": [
                            getattr(e, 'effect_id', None) for e in rejected_rc
                        ],
                        "note": (
                            "This block reflects ALL effect observations recorded "
                            "via runtime_collector.observe_effect(), including those "
                            "that bypass FactorRegistry (e.g., diagnostic effects, "
                            "structural gates, classification labels)."
                        ),
                    }
                    if total_events == 0 and len(rc_effects) > 0:
                        effect_summary['applied_count'] = len(applied_rc)
                        effect_summary['rejected_count'] = len(rejected_rc)
                        effect_summary['total_events'] = len(rc_effects)
                        effect_summary['_source'] = 'runtime_collector_fallback'
            except Exception as e:
                logger.warning(f"Failed to sync effect_summary with runtime_collector: {e}")

            # ===== ✅ F‑32: Determinism note =====
            effect_summary['determinism_note'] = {
                "semantic_deterministic": True,
                "bitwise_identical": False,
                "note": ("Semantic outputs (score, risk, decision) are deterministic; "
                         "trace_id and timestamps are unique per run."),
            }
            result.effect_summary = effect_summary

            # PATCH-S01 (Cycle 3): fix effect_summary count semantics (SCA-065).
            # Correct contract (§22.1 COUNT_SCOPE_DECLARATION):
            #   applied_count                      = total applied in FactorRegistry
            #   applied_decision_grade_count       = role='decision_grade' count
            #   applied_diagnostic_count           = role!='decision_grade' count
            #   decision_grade_applied_count       = ALIAS for applied_decision_grade_count
            #   applied_count_including_diagnostic = strict SUPERSET (>= applied_count)
            # Invariants:
            #   (I-1) applied_count == applied_decision_grade_count + applied_diagnostic_count
            #   (I-2) decision_grade_applied_count == applied_decision_grade_count
            #   (I-3) applied_count_including_diagnostic >= applied_count
            if isinstance(result.effect_summary, dict):
                _reo = result.effect_summary.get('runtime_effect_observations') or {}
                _applied_count = int(result.effect_summary.get('applied_count', 0) or 0)
                _applied_dg = int(result.effect_summary.get('applied_decision_grade_count', 0) or 0)
                _applied_diag = int(result.effect_summary.get('applied_diagnostic_count', 0) or 0)
                _runtime_applied = int(_reo.get('applied_count', 0) or 0)

                # (I-2) canonical alias — NOT a blind copy of applied_count
                result.effect_summary['decision_grade_applied_count'] = _applied_dg

                # (I-3) strict superset: runtime may observe effects that bypass
                # FactorRegistry (structural gates, classification labels).
                result.effect_summary['applied_count_including_diagnostic'] = max(
                    _applied_count, _runtime_applied
                )

                # (I-1) invariant audit
                if _applied_count != _applied_dg + _applied_diag:
                    logger.warning(
                        "S-01 invariant (I-1) failed: applied_count=%d != "
                        "applied_decision_grade_count=%d + applied_diagnostic_count=%d",
                        _applied_count, _applied_dg, _applied_diag,
                    )

                result.effect_summary['effect_summary_scope'] = (
                    "PATCH-S01: aligned with §22.1 COUNT_SCOPE_DECLARATION. "
                    "applied_count = FactorRegistry applied total (decision + diagnostic roles). "
                    "applied_decision_grade_count = role='decision_grade' count. "
                    "applied_diagnostic_count = role!='decision_grade' count. "
                    "decision_grade_applied_count = alias for applied_decision_grade_count. "
                    "applied_count_including_diagnostic = strict superset (>= applied_count); "
                    "includes runtime-observed effects that bypass FactorRegistry "
                    "(classification labels, structural gates, diagnostic effects)."
                )

            if self.runtime_collector:
                self.runtime_collector.add_observation(
                    category="pipeline",
                    event="effects_finalized",
                    details={
                        "applied_count": effect_summary['applied_count'],
                        "rejected_count": effect_summary['rejected_count'],
                        "total_applied_effect": effect_summary['total_applied_effect']
                    }
                )

            # ===== FIX-01 (audit-2026-09-30): canonical fallback aggregation =====
            # Replaced ad-hoc getattr(source, 'fallbacks') loop with the
            # canonical collect_all_fallbacks() helper. The helper reads:
            #   - NormalizedStockData._fallbacks (via .fallbacks property)
            #   - ConfigManager.get_fallbacks() (includes inflation fallback)
            #   - SmartDataManager.get_fallbacks()
            # and deduplicates by (fallback_id, source).
            from core_base import collect_all_fallbacks
            fallbacks_collected = collect_all_fallbacks(
                cleaned_data=cleaned_data,
                config_manager=self.config,
                data_manager=self.data_manager,
            )
            result.fallbacks = fallbacks_collected

            # ===== ✅ F‑32: Determinism note در سطح result =====
            result.determinism_note = {
                "semantic_deterministic": True,
                "bitwise_identical": False,
                "note": ("Semantic outputs (score, risk, decision) are deterministic; "
                         "trace_id and timestamps are unique per run."),
            }

            # ===== Narrative =====
            if self.config.get('narrative_engine', 'enable', default=True):
                real_growth_3m = getattr(derived, 'real_revenue_growth_3m', None)
                real_growth_9m = getattr(derived, 'real_revenue_growth_9m', None)

                narrative_output = None
                narrative_dict = {}
                signature_mismatch = False

                try:
                    if hasattr(self.narrative_engine, 'compose_narrative'):
                        narrative_output = self.narrative_engine.compose_narrative(
                            result=result,
                            risk_components=risk_components,
                            flags=result.flags,
                            module_scores=result.module_scores,
                            # DEFECT-CONFIRMED-18: top_factors was
                            # computed but never consumed by
                            # compose_narrative. Removed for
                            # cleanliness; narrative_engine builds
                            # its own driver_trace via
                            # _driver_contributions.
                            real_revenue_growth_3m=real_growth_3m,
                            real_revenue_growth_9m=real_growth_9m,
                            overall_decision_risk_level=overall_decision_risk_level,
                            module_details=module_scores_dict,  # PATCH-20
                        )
                    else:
                        narrative_output = self.narrative_engine.generate_all(
                            result,
                            interaction_result,
                            module_details=module_scores_dict,
                        )
                except TypeError as te:
                    signature_mismatch = True
                    logger.error(
                        f"F‑37: Narrative signature mismatch: {te}",
                        exc_info=True,
                    )
                    if self.runtime_collector:
                        self.runtime_collector.add_observation(
                            category="narrative_error",
                            event="signature_mismatch",
                            details={
                                "error": str(te),
                                "error_type": "TypeError",
                                "symbol": getattr(cleaned_data, 'symbol', None),
                            }
                        )
                    narrative_output = {
                        "executive_summary": getattr(result, "narrative", "") or "",
                        "status": "fallback_due_to_signature_mismatch",
                    }
                except Exception as e:
                    logger.error(f"Narrative failed: {e}", exc_info=True)
                    if self.runtime_collector:
                        self.runtime_collector.add_observation(
                            category="narrative_error",
                            event="generation_failed",
                            details={
                                "error": str(e),
                                "error_type": type(e).__name__,
                                "symbol": getattr(cleaned_data, 'symbol', None),
                            }
                        )
                    narrative_output = {
                        "executive_summary": getattr(result, "narrative", "") or "",
                        "status": "failed",
                    }

                if isinstance(narrative_output, dict):
                    narrative_dict = dict(narrative_output)
                elif narrative_output is not None:
                    narrative_dict = {'executive_summary': str(narrative_output)}
                else:
                    narrative_dict = {}

                narrative_dict['missing_data_summary'] = missing_data_summary
                narrative_dict['trend_state'] = trend_state
                narrative_dict['real_revenue_growth_3m'] = (
                    round(real_growth_3m, 4) if real_growth_3m is not None else None
                )
                narrative_dict['real_revenue_growth_9m'] = (
                    round(real_growth_9m, 4) if real_growth_9m is not None else None
                )
                narrative_dict['overall_decision_risk_level'] = overall_decision_risk_level

                self._enrich_narrative_dict(
                    narrative_dict=narrative_dict,
                    module_scores_dict=module_scores_dict,
                    result=result,
                    risk_components=risk_components,
                    flag_impacts_list=flag_impacts_list,
                )

                if signature_mismatch:
                    narrative_dict['_signature_mismatch'] = True

                result._narrative_dict = narrative_dict
                result.narrative = narrative_dict.get('executive_summary', '') or ''
            else:
                result._narrative_dict = {}
                result.narrative = ""

            if result.symbol and result.symbol not in (result.narrative or ""):
                result.narrative = f"نماد: {result.symbol}\n{result.narrative or ''}"
            if display_recommendation is not None and display_recommendation not in (result.narrative or ""):
                result.narrative += f"\nتوصیه: {display_recommendation}"

            # ===== P0 FIX: invariant داخلی برای هماهنگی ریسک و ستاره =====
            risk_max_stars = RISK_TO_STAR_CAP.get(risk_level_str.lower(), 5)
            if stars > risk_max_stars:
                logger.error(
                    "RISK_TO_STAR_CAP invariant violation: "
                    "risk_level=%r allows max %d stars, got %d. "
                    "Upstream cap failed (ConstraintEngine/RecommendationEngine). "
                    "Raising per owner decision #3-b=B.",
                    risk_level_str, risk_max_stars, stars,
                )
                raise FISError(
                    f"Internal invariant violation: risk_level '{risk_level_str}' allows "
                    f"max {risk_max_stars} stars, but got {stars}"
                )

            validation_report = self.validator.validate(result)
            if not validation_report.get('valid', False):
                errors = validation_report.get('errors', [])
                raise FISError(f"Internal validation failed: {errors}")

            # DEFECT-CONFIRMED-03 / DECISION_SEMANTICS §C.1:
            # BLOCKED is not FAIL. The analysis continues; blocked
            # fields are recorded in limiting_reasons so the user
            # (and downstream consumers) can see the limitation.
            _blocked = validation_report.get('blocked') or []
            if _blocked:
                _bf_flat = []
                for _b in _blocked:
                    if isinstance(_b, dict):
                        _x = _b.get('blocked_fields')
                        if isinstance(_x, list):
                            _bf_flat.extend(str(v) for v in _x)
                if _bf_flat and isinstance(
                        getattr(result, '_decision_state', None), dict):
                    _lr = result._decision_state.setdefault(
                        'limiting_reasons', [])
                    _note = ('blocked_fields: '
                             + ','.join(_bf_flat[:5]))
                    if _note not in _lr:
                        _lr.append(_note)
                    logger.warning(
                        'DEFECT-CONFIRMED-03: %d blocked field(s) '
                        'detected; recorded in limiting_reasons: %s',
                        len(_bf_flat), _bf_flat[:5],
                    )

            # APP72: attach scoring method snapshot to result
            result._scoring_method_snapshot = _scoring_method_snapshot

            # APP73: build reconciliation block with RAW values for audit.
            # Bypasses _round_floats() so trace/deltas keep full precision.
            try:
                _recon_weighted = float(raw_evidence_score)
                _recon_modules = {}
                for _mod in ['profitability', 'growth', 'valuation',
                             'financial_health', 'momentum']:
                    _s = module_scores_dict.get(_mod, {}).get('score')
                    _w = evidence_weights.get(_mod, 0.0)
                    _recon_modules[_mod] = {
                        "score_raw": float(_s) if _s is not None else None,
                        "weight": float(_w),
                        "contribution": float(_s * _w) if _s is not None else None,
                    }
                _recon_trace = []
                for _step in final_trace:
                    _recon_trace.append({
                        "stage": _step.get("stage"),
                        "before": _step.get("before"),
                        "delta": _step.get("delta"),
                        "after": _step.get("after"),
                        "reason_code": _step.get("reason_code"),
                        "modifier_type": _step.get("modifier_type"),
                        "modifier_value": _step.get("modifier_value"),
                    })
                # APP73c: exclude the 'finalize' step from the delta sum.
                # finalize's delta is (final_score_canonical - final_score_raw)
                # i.e. the 2-decimal rounding step. Including it would shift
                # the reconstruction target from final_score_raw to
                # final_score_canonical, causing a false FAIL.
                _recon_sum_deltas = sum(
                    float(_step.get("delta", 0) or 0) for _step in final_trace
                    if _step.get("stage") != "finalize"
                )
                _recon_reconstructed = _recon_weighted + _recon_sum_deltas
                _recon_diff = abs(_recon_reconstructed - float(final_score_raw))
                result._reconciliation_block = {
                    "schema_version": 1,
                    "weighted_module_score_raw": _recon_weighted,
                    "module_contributions_raw": _recon_modules,
                    "trace": _recon_trace,
                    "trace_deltas_sum": _recon_sum_deltas,
                    "final_score_reconstructed_raw": _recon_reconstructed,
                    "final_score_raw_pipeline": float(final_score_raw),
                    "final_score_reported": float(final_score_canonical),
                    "reconstruction_diff": _recon_diff,
                    "tolerance": 1e-4,
                    "status": "PASS" if _recon_diff <= 1e-4 else "FAIL",
                }
            except Exception as _recon_err:
                logger.warning("APP73: failed to build reconciliation block: %s", _recon_err)
                result._reconciliation_block = None

            # app26 (2026-11-03): explicit observed vs applied semantics.
            # These are DIFFERENT concepts per P2 owner decision (2026-11-03):
            #   observed_effect_ids: effects that were OBSERVED at runtime
            #                        (via runtime_evidence.effect_observations)
            #   applied_effect_ids:  effects that passed dedup AND were APPLIED
            #                        (via FactorRegistry._applied_factors)
            # An effect can be OBSERVED but NOT applied (dedup rejected, or
            # policy did not execute). This marker prevents consumers from
            # erroneously treating the two lists as equivalent.
            try:
                _all_obs = getattr(self.runtime_collector, 'effect_observations', []) or []
                _obs_ids = set()
                _app_ids = set()
                for _o in _all_obs:
                    _eid = getattr(_o, 'effect_id', None)
                    if _eid:
                        _obs_ids.add(_eid)
                        if getattr(_o, 'applied', False):
                            _app_ids.add(_eid)
                result._observed_effect_ids = sorted(_obs_ids)
                result._applied_effect_ids = sorted(_app_ids)
                result._effect_semantics = {
                    'observed_definition': 'effects with runtime_evidence.effect_observations entry (regardless of applied)',
                    'applied_definition': 'effects that passed dedup AND applied flag is True',
                    'invariant': 'applied is a subset of observed; observed may include rejected/non-executed effects',
                    'source': 'app26 (2026-11-03)',
                }
            except Exception:
                pass

            self._persist_snapshot_safe(result)

            return result

        except FISError:
            raise
        except Exception as e:
            logger.exception(f"Pipeline analysis failed for {raw_data.symbol}")
            raise FISError(f"Pipeline analysis failed: {e}") from e
        finally:
            if score_engine is not None:
                with ScoreEngine._registry_lock:
                    ScoreEngine._instances.pop(score_engine.instance_id, None)

    @staticmethod
    def _derive_period_key(result) -> str:
        """Resolve only an explicitly supplied canonical M1..M999 key.

        The approved FIS ordinal axis is authoritative.  period_end,
        source_ref, report timestamps and execution timestamps are NOT
        required to validate an M key and are never used to infer one.
        """
        import re
        from collections.abc import Mapping

        def _read(obj, key):
            if isinstance(obj, Mapping):
                return obj.get(key)
            return getattr(obj, key, None)

        def _candidate(obj):
            if obj is None:
                return None
            direct = _read(obj, "period_key")
            if direct not in (None, ""):
                return direct
            for nested_name in ("period_identity", "source_period_identity",
                                "source_period", "input_data"):
                nested = _read(obj, nested_name)
                if isinstance(nested, Mapping):
                    value = nested.get("period_key")
                    if value not in (None, ""):
                        return value
                    pi = nested.get("period_identity")
                    if isinstance(pi, Mapping) and pi.get("period_key") not in (None, ""):
                        return pi.get("period_key")
            return None

        candidates = [
            ("result._period_key", _read(result, "_period_key")),
            ("result.period_key", _read(result, "period_key")),
            ("result.source_period_identity", _candidate(_read(result, "source_period_identity"))),
            ("result.cleaned_data", _candidate(_read(result, "cleaned_data"))),
            ("result.raw_data", _candidate(_read(result, "raw_data"))),
            ("result.input_data", _candidate(_read(result, "input_data"))),
        ]
        for field_name, value in candidates:
            if value in (None, ""):
                continue
            if not isinstance(value, str) or re.fullmatch(r"M(?:[1-9][0-9]{0,2})?", value) is None:
                raise ValueError(
                    "noncanonical financial period key in %s: %r; expected M or exact M1..M999"
                    % (field_name, value)
                )
            return value

        import logging as _lg314
        _lg314.getLogger(__name__).warning(
            "No explicit M-axis period key for %r; no date or execution-time inference performed.",
            _read(result, "symbol") or "?",
        )
        return "M00"

    def _persist_snapshot_safe(self, result) -> None:
        """Phase 7 app54: persist Snapshot to HistoryStore (non-fatal)."""
        try:
            if not self.config.get('history_store', 'enabled', default=False):
                return
        except Exception:
            return
        try:
            from history_store import Snapshot, HistoryStore, validate_snapshot
            import uuid as _uuid
            import hashlib as _hl
            import json as _js

            store = HistoryStore(db_path=self.config.get(
                'history_store', 'db_path', default='fis_history.db'))

            period_key = self._derive_period_key(result)

            # app10 (2026-11-03): refuse to persist with invalid period_key.
            # M00 = 'unassigned period' sentinel. Persisting such a
            # row creates an orphan with period_sequence=0 (K-16:
            # 220 rows observed historically). SKIP persistence so
            # history stays clean; caller must supply an explicit
            # period label (M1..M999).
            if (not period_key) or (period_key == "M00"):
                logger.error(
                    "app10: refusing to persist snapshot for %r "
                    "with invalid period_key=%r; SKIPPING "
                    "persistence (would create orphan row with "
                    "period_sequence=0)",
                    getattr(result, "symbol", "?"),
                    period_key,
                )
                return

            # D-09 (2026-11-01): period_end intentionally left at its
            # default (None). Diagnostic confirmed NO authoritative
            # source for period_end in RawStockData / DerivedMetrics /
            # AnalysisResult. We do NOT infer a date from Mnn labels
            # (per user rule: "no fabrication from M02/M05").
            #   • Snapshot.period_end = None
            #   • validate_snapshot does NOT enforce it
            #   • audit_status = UNVERIFIED for these rows
            # When a canonical source becomes available, add
            # period_end=<canonical> at Snapshot construction time.

            ms = result.module_scores
            module_scores = {
                k: float(getattr(ms, k, 0.0) or 0.0)
                for k in ("profitability", "growth", "valuation",
                          "financial_health", "momentum")
            }

            weights = getattr(result, "_dynamic_weights", None)
            if not isinstance(weights, dict) or not weights:
                weights = self.config.get("weights", "base_weights", default={})
            weights_effective = {
                str(k): float(v) for k, v in weights.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            }
            if not weights_effective:
                return

            ind = getattr(result, "_industry_resolution", None) or {}
            industry_key = ind.get("industry_key")
            industry_source = ind.get("industry_source", "missing")
            if industry_source not in ("user_input", "default",
                                       "inferred", "missing"):
                industry_source = "missing"
            industry_profile_hash = ind.get("profile_hash")

            config_hash = getattr(result, "config_hash", "") or ""
            try:
                from utils import make_weight_regime_hash as _mwh
                weight_regime_hash = _mwh(weights_effective)
            except Exception:
                weight_regime_hash = ""

            score_val = float(getattr(result, "final_score_canonical", 0.0) or 0.0)
            # U2: final_score = post-gate canonical; final_score_raw = pre-rounding
            _sp = getattr(result, "_score_pipeline", None)
            _raw = _sp.get("raw_final_score") if isinstance(_sp, dict) else None
            if not isinstance(_raw, (int, float)):
                _raw = score_val
            score_raw = float(_raw)

            snapshot = Snapshot(
                snapshot_id=str(_uuid.uuid4()),
                symbol=str(result.symbol).upper(),
                period_type="financial_period",
                period_key=period_key,
                schema_version="snapshot/v1",
                final_score=score_val,
                final_score_raw=score_raw,
                module_scores=module_scores,
                weights_effective=weights_effective,
                weight_regime_profile=getattr(result, "weight_source", None),
                industry_key=industry_key,
                industry_source=industry_source,
                industry_profile_hash=industry_profile_hash,
                config_hash=config_hash,
                weight_regime_hash=weight_regime_hash,
                code_version=getattr(result, "version", "unknown"),
                model_version=SYSTEM_BUILD_ID,  # app4: model identity
                session_id="session_" + datetime.now(
                    timezone.utc).strftime("%Y%m%d"),
                run_id=getattr(result, "trace_id", "") or "",
                created_at=datetime.now(timezone.utc).isoformat(),
                audit_status="UNVERIFIED",
            )

            errs = validate_snapshot(snapshot)
            if errs:
                logger.warning("Phase 7 app54: snapshot invalid: %s", errs)
                return

            store.write_snapshot(snapshot)
            try:
                result._snapshot_id = snapshot.snapshot_id
            except Exception:
                pass
            # app11a (drop count_snapshots): removed an extra
            # count_snapshots() call that opened a 3rd SQLite
            # connection per snapshot write purely for a logger.info.
            # The write itself already logs via EffectLedger.
            logger.info(
                "Phase 7 app54: persisted %s (period_key=%s, id=%s)",
                snapshot.symbol, period_key, snapshot.snapshot_id)
        except Exception as e:
            logger.warning("Phase 7 app54: persist failed (non-fatal): %s", e)

    def _trace_after(self, trace: List[Dict], stage: str) -> Optional[float]:
        for item in reversed(trace):
            if item.get('stage') == stage:
                return item.get('after')
        return None

    def _validate_pipeline_trace(self, trace: List[Dict], canonical: float) -> None:
        if not trace:
            raise FISError("Pipeline trace is empty")
        for i in range(1, len(trace)):
            prev_after = trace[i - 1].get('after')
            curr_before = trace[i].get('before')
            if prev_after is None or curr_before is None:
                raise FISError(f"Trace discontinuity at stage {trace[i].get('stage')}: missing before/after")
            if abs(prev_after - curr_before) > 1e-6:
                raise FISError(
                    f"Trace discontinuity between {trace[i-1].get('stage')} and {trace[i].get('stage')}: "
                    f"{prev_after} != {curr_before}"
                )
        if abs(trace[-1].get('after', 0) - canonical) > 1e-6:
            raise FISError(f"Trace final after != canonical final score")

    def _compute_base_confidence(self, module_scores_dict, data_trust, stability, module_coverage=None):
        """Evidence confidence, deliberately independent of economic scores.

        A low module score is an investment-quality observation, not evidence
        that the underlying data or calculation is unreliable. The legacy
        formula mixed mean module score into confidence and then penalized
        module dispersion again in compute_conviction; that allowed a weak
        growth score to suppress the decision gate even when evidence was
        adequate. B2.10 uses data trust as the base and applies coverage once
        through the separate stability factor.
        """
        try:
            value = float(data_trust) if data_trust is not None else 0.0
        except (TypeError, ValueError):
            value = 0.0
        if not np.isfinite(value):
            value = 0.0
        return round(max(0.0, min(100.0, value)), 1)

    def _calc_divergence(self, mod_dict):
        mom = mod_dict.get('momentum', {}).get('score')
        val = mod_dict.get('valuation', {}).get('score')
        prof = mod_dict.get('profitability', {}).get('score')

        if mom is None or val is None or prof is None:
            return None
        try:
            mom = float(mom)
            val = float(val)
            prof = float(prof)
        except (TypeError, ValueError):
            return None
        if not all(np.isfinite(x) for x in (mom, val, prof)):
            return None
        return mom - (val + prof) / 2.0

    def _estimate_stability(self, mod_dict, module_coverage=None):
        """Coverage-based analysis reliability, not a proxy for score level.

        Economic module scores remain in scoring/divergence diagnostics. They
        must not be re-used as evidence confidence: a low growth score does
        not make a calculation less reliable. In the absence of a separate
        longitudinal reliability series, mean module coverage is the
        conservative observable proxy used for the confidence gate.
        """
        covs = []
        for value in (module_coverage or {}).values():
            if value is None:
                continue
            try:
                value = float(value)
            except (TypeError, ValueError):
                continue
            if np.isfinite(value):
                covs.append(max(0.0, min(1.0, value)))
        if not covs:
            return 0.0
        return round(100.0 * float(np.mean(covs)), 4)

    def _compute_module_breadth(self, mod_dict, module_coverage):
        total_modules = 5
        eligible_modules = 0
        valid_scores = []

        for mod in ['profitability', 'growth', 'valuation', 'financial_health', 'momentum']:
            if mod not in mod_dict or mod not in module_coverage:
                continue
            cov = module_coverage.get(mod)
            if cov is None:
                continue
            try:
                cov = float(cov)
            except (TypeError, ValueError):
                continue
            if not np.isfinite(cov) or cov < self.breadth_cov_threshold:
                continue

            raw_score = mod_dict[mod].get('score')
            if raw_score is None:
                continue
            try:
                score = float(raw_score)
            except (TypeError, ValueError):
                continue
            if not np.isfinite(score):
                continue

            eligible_modules += 1
            valid_scores.append(score)

        if not valid_scores:
            return {
                'score': None,
                'modules_above_60': 0,
                'modules_above_50': 0,
                'total_modules': total_modules,
                'eligible_modules': 0,
                'description': 'No data'
            }

        modules_above_60 = sum(1 for s in valid_scores if s >= self.breadth_above_60)
        modules_above_50 = sum(1 for s in valid_scores if s >= self.breadth_above_50)

        if eligible_modules == total_modules:
            if modules_above_60 == total_modules:
                breadth_score = self.breadth_scores["all_strong"]
                desc = "توازن عالی"
            elif modules_above_60 == total_modules - 1:
                breadth_score = self.breadth_scores["one_missing"]
                desc = "توازن خوب"
            elif modules_above_60 == total_modules - 2:
                breadth_score = self.breadth_scores["two_missing"]
                desc = "توازن نسبتاً خوب"
            elif modules_above_60 == total_modules - 3:
                breadth_score = self.breadth_scores["three_missing"]
                desc = "توازن متوسط – اتکا به چند ماژول قوی"
            else:
                breadth_score = self.breadth_scores["poor"]
                desc = "توازن پایین – ریسک تمرکز"
        else:
            ratio = eligible_modules / total_modules
            if modules_above_60 == eligible_modules:
                base_score = self.breadth_scores["partial_all_strong"]
            elif modules_above_60 >= eligible_modules / 2:
                base_score = self.breadth_scores["partial_half_strong"]
            else:
                base_score = self.breadth_scores["partial_poor"]
            breadth_score = int(base_score * ratio)
            desc = "توازن محدود به‌دلیل پوشش ناقص داده‌ها"

        return {
            'score': breadth_score,
            'modules_above_60': modules_above_60,
            'modules_above_50': modules_above_50,
            'total_modules': total_modules,
            'eligible_modules': eligible_modules,
            'description': desc,
        }

    def _safe_val(self, val, default=None):
        if val is None:
            return default
        try:
            if np.isnan(val) or np.isinf(val):
                return default
        except (TypeError, ValueError):
            return default
        return float(val)

    def _build_causal_audit(self, data, derived, module_scores_dict) -> Dict[str, Any]:
        audit = {'chains': [], 'double_counting_risk': 'low'}
        roe_nom = self._safe_val(_get_eligible_value(data, 'roe'), None)
        roe_real = derived.roe_real if derived else None
        profitability_score = module_scores_dict['profitability']['score']
        roe_contribution = module_scores_dict['profitability'].get('contribution', {}).get('roe', 0)
        audit['chains'].append({
            'chain_id': 'roe_nominal_to_profitability',
            'steps': [
                {'stage': 'roe_nominal', 'value': round(roe_nom, 4) if roe_nom is not None else None},
                {'stage': 'profitability_score', 'value': round(profitability_score, 2)},
                {'stage': 'roe_contribution', 'value': round(roe_contribution, 2)}
            ]
        })
        if roe_real is not None:
            audit['chains'].append({
                'chain_id': 'inflation_to_roe_real_diagnostic',
                'steps': [
                    {'stage': 'roe_nominal', 'value': round(roe_nom, 4) if roe_nom is not None else None},
                    {'stage': 'inflation', 'value': round(self.annual_inflation, 4)},
                    {'stage': 'roe_real', 'value': round(roe_real, 4), 'formula': '(1+nom)/(1+inf)-1'},
                    {'stage': 'role', 'value': 'diagnostic_only'}
                ]
            })
        return audit

    def _build_calibration_block(self, evidence_weights, interaction_result=None,
                                 policy_modifiers=None, regime_output=None,
                                 bubble_output=None, pre_priced_output=None):
        block = {
            'inflation': round(self.annual_inflation, 4),
            'monthly_inflation': round(self.monthly_inflation, 6),
            'inflation_regime': self.config.get_inflation_regime(self.annual_inflation),
            'evidence_weights': {k: round(v, 4) for k, v in evidence_weights.items()},
            'policy_modifiers': {k: round(v, 4) for k, v in (policy_modifiers if policy_modifiers is not None else {}).items()},
            'interaction_modifiers': {k: round(v, 4) for k, v in getattr(interaction_result, 'modifiers', {}).items()} if interaction_result else {},
            'thresholds': {
                'growth_recovery': {
                    'profit_score_min': self.gr_profit_score_min,
                    'health_min': self.gr_health_min,
                    'growth_max': self.gr_growth_max,
                    'cfo_min': self.gr_cfo_min,
                    'val_min': self.gr_val_min,
                    'health_low': self.gr_health_low,
                    'health_high': self.gr_health_high,
                    'max_recovery_ratio': self.gr_max_recovery_ratio,
                },
                'opportunity': {
                    'pe_max': self.opp_booster_pe_max,
                    'pe_low': self.opp_booster_pe_low,
                    'pe_low_bonus': self.opp_booster_pe_low_bonus,
                    'ev_ebit_max': self.opp_booster_ev_ebit_max,
                    'min_cash_conversion': self.opp_booster_min_cash_conv,
                    'conditional_cash_conversion': self.opp_booster_conditional_cash_conv,
                    'max_debt_pressure': self.opp_booster_max_debt_pressure,
                    'min_confidence': self.opp_booster_min_confidence,
                    'min_breadth': self.opp_booster_min_breadth,
                    'min_data_trust': self.opp_booster_min_data_trust,
                    'min_growth_consistency': self.opp_booster_min_growth_consistency,
                },
            },
            'policies': {
                'real_roe_policy': 'diagnostic_only',
                'debt_equity_scoring': 'diagnostic_only',
                'opportunity_booster': self.opp_booster_policy,
                'missing_policy': self.opp_missing_policy,
                'data_risk_gate_policy': self.data_risk_gate_policy,
            },
            'coverage_policy': {
                'use_coverage_reliability': self.data_manager.use_coverage_reliability,
                'note': 'When True, module coverage is weighted by field reliability. When False, coverage may be misleading if data is missing.'
            }
        }

        if regime_output is not None:
            regime_dict = regime_output.to_dict()
            block['regime'] = regime_dict

            block['regime_audit'] = {
                "regime": regime_dict.get("recommended_weight_profile", "UNKNOWN"),
                "available_inputs": regime_dict.get("available_inputs", []),
                "missing_inputs": regime_dict.get("missing_inputs", []),
                "fallback_inputs": regime_dict.get("fallback_inputs", []),
                "regime_evidence": regime_dict.get("regime_evidence", "UNKNOWN"),
                "regime_confidence": regime_dict.get("regime_confidence", "UNKNOWN"),
                "input_audit": regime_dict.get("input_audit", []),
            }

        if bubble_output is not None:
            block['bubble_risk'] = bubble_output.to_dict()
        if pre_priced_output is not None:
            block['pre_priced_growth'] = pre_priced_output.to_dict()

        return block

    def _build_drivers(self, module_scores_dict):
        drivers = []
        seen = set()
        for mod_name, mod_data in module_scores_dict.items():
            for field, impact in mod_data.get('contribution', {}).items():
                key = (mod_name, field)
                if key not in seen and abs(impact) > 0.001:
                    seen.add(key)
                    drivers.append({
                        'module': mod_name,
                        'field': field,
                        'source_field': field,
                        'impact': round(impact, 2),
                        'direction': 'positive' if impact > 0 else 'negative'
                    })
        return drivers
