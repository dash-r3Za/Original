# interaction_engine.py (v50.6-R5.7 – F‑41 FactorEvent Schema + F‑43 No Auto-Migration + F‑22 Threshold API + F‑26 MODULE_VERSION)
# + Integrated with FactorRegistry, EffectLedger, ThresholdManager, DeduplicationEngine, RuntimeEvidenceCollector
"""
موتور تحلیل تعاملات (InteractionEngine) – نسخه ۵۰.۴-R5.5 + یکپارچه‌سازی با زیرساخت‌های شفافیت

اصلاحات این نسخه (R5.5):

⚠️ PATCH-19 (Decision-1=B) — Contract clarification:
    Interaction is DIAGNOSTIC-ONLY. This engine computes
    cross_penalties, causal_chains, and harmony_index for
    explanation and audit. The score effect (if any) is NEVER
    applied by pipeline.py (see PATCH-16). Any future need
    for a score effect must go through an official Engine.
- F‑26: افزودن MODULE_VERSION = "v50.4-R5.5".
- F‑41: بازنویسی ساخت FactorEvent برای استفاده از فیلدهای رسمی (role, source,
  source_type, direction, severity, raw_impact, applied_impact, effect_unit)
  به‌جای گذاشتن آن‌ها در metadata.
- F‑43: حذف کامل auto-migration: severity حالا به‌عنوان فیلد رسمی پاس می‌شود.
- F‑22: رفع باگ در _get_threshold_value: استفاده از get_value() که float برمی‌گرداند،
  نه get_threshold() که ThresholdContract برمی‌گرداند.
- Fix: severity mapping (high→major, positive/opportunity_booster→info) برای سازگاری
  با VALID_SEVERITIES = {"info","minor","major","critical"}.
- Fix: self.effect_ledger.record(event) → self.effect_ledger.record_factor_event(event).
- Fix: استفاده از get_runtime_collector() به‌جای RuntimeEvidenceCollector() جدید.
- Fix: ترتیب ساخت وابستگی‌ها اصلاح شد تا dedup_engine/effect_ledger/collector
  به FactorRegistry تزریق شوند.

اصلاحات نسخه ۵۰.۳-R5.4 (حفظ‌شده):
- P1-IE-004: num_high == 0 در بازنشانی harmony_index
- P0-IE-001: annual_inflation از سازنده
- interaction_events در InteractionResult
"""

import logging
from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from core_base import ConfigManager, NormalizedStockData, get_roe_real
from derived_metrics import DerivedMetrics

# --- یکپارچه‌سازی با زیرساخت‌های جدید ---
from factor_registry import FactorRegistry, FactorEvent
from effect_ledger import EffectLedger
from threshold_manager import ThresholdManager
from deduplication_engine import DeduplicationEngine
from runtime_evidence_collector import (
    RuntimeEvidenceCollector,
    get_runtime_collector,
)

logger = logging.getLogger(__name__)

# ✅ F‑26: نسخه خود این فایل برای build_module_versions()
MODULE_VERSION = "v50.6-R5.7"


class ConfigValidationError(Exception):
    """خطای اعتبارسنجی پیکربندی."""
    pass


# ✅ F‑41: نگاشت severity داخلی به VALID_SEVERITIES در factor_registry
_VALID_FE_SEVERITIES = {"info", "minor", "major", "critical"}

def _map_severity_for_factor_event(sev: str) -> str:
    """
    ✅ F‑41: نگاشت severityهای داخلی (high, positive, opportunity_booster) به
    severityهای معتبر FactorEvent (info, minor, major, critical).
    """
    mapping = {
        'critical': 'critical',
        'high': 'major',       # VALID_SEVERITIES 'high' ندارد
        'major': 'major',
        'minor': 'minor',
        'opportunity_booster': 'info',
        'positive': 'info',
    }
    return mapping.get(str(sev).lower(), 'info')


# ----- dataclassها -----
@dataclass
class GraphNode:
    id: str
    label: str
    value: float
    layer: str
    confidence: float = 100.0
    impact: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class GraphEdge:
    source: str
    target: str
    weight: float = 1.0
    label: str = ""
    causal_type: str = ""


@dataclass
class CausalTrace:
    cause: str
    immediate_effect: str
    intermediate_effect: str = ""
    final_effect: str = ""
    consequence: str = ""
    confidence: float = 100.0
    evidence: Dict[str, Any] = field(default_factory=dict)


@dataclass
class InteractionResult:
    modifiers: Dict[str, float]
    cross_penalties: List[Dict[str, Any]]
    causal_chains: List[CausalTrace]
    decision_graph: Dict[str, Any]
    meta_adjustments: Dict[str, float]
    conflict_flags: List[str]
    harmony_index: float
    opportunity_booster_active: bool = False
    opportunity_booster_bonus: float = 0.0
    max_severity: str = "low"
    interaction_events: List[Dict[str, Any]] = field(default_factory=list)
    # PATCH-09: explicit state replacing opaque interaction_missing
    # one of: "EXECUTED" | "DISABLED_NO_RULES" | "UNKNOWN"
    interaction_state: str = "UNKNOWN"


class InteractionEngine:
    def __init__(self,
                 annual_inflation: float,
                 factor_registry: Optional[FactorRegistry] = None,
                 effect_ledger: Optional[EffectLedger] = None,
                 threshold_manager: Optional[ThresholdManager] = None,
                 deduplication_engine: Optional[DeduplicationEngine] = None,
                 runtime_collector: Optional[RuntimeEvidenceCollector] = None):
        """
        سازندهٔ InteractionEngine.

        Args:
            annual_inflation: نرخ تورم سالانه به صورت ratio (مثلاً 0.40).
            factor_registry, effect_ledger, ... : وابستگی‌های اختیاری برای یکپارچه‌سازی.
        """
        self.config = ConfigManager.get_instance()
        self.annual_inflation = annual_inflation

        # ===== زیرساخت‌های شفافیت (ترتیب اصلاح‌شده برای wiring صحیح) =====
        # اول dedup_engine و effect_ledger و collector را بساز، سپس FactorRegistry
        self.deduplication_engine = deduplication_engine if deduplication_engine is not None else DeduplicationEngine()
        self.effect_ledger = effect_ledger if effect_ledger is not None else EffectLedger()
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()

        self.factor_registry = factor_registry if factor_registry is not None else FactorRegistry(
            dedup_engine=self.deduplication_engine,
            effect_ledger=self.effect_ledger,
            runtime_collector=self.runtime_collector,
        )

        self.threshold_manager = threshold_manager if threshold_manager is not None else ThresholdManager()

        # ===== قوانین تعامل =====
        self.rules = self.config.get('interaction_engine', 'rules', default=None)
        if self.rules is None:
            raise ConfigValidationError(
                "interaction_engine.rules در Config یافت نشد. "
                "برای محیط Investment-Grade، قوانین تعامل باید صریحاً در فایل پیکربندی تعریف شوند. "
                "از افزودن کلید 'interaction_engine.rules' به Config اطمینان حاصل کنید."
            )

        if not self.rules:
            logger.debug(
                "interaction_engine.rules is empty. No interaction rules will be applied. "
                "If interaction effects are required, define explicit rules in DEFAULT_CONFIG."
            )
            self.rules_active = False
            # PATCH-09: record why rules are inactive for auditability
            self._inactive_reason = "no_rules_configured"
        else:
            self.rules_active = True
            self._inactive_reason = None

        # پارامترهای harmony
        self.harmony_critical_penalty = self.config.get('interaction_engine', 'harmony_critical_penalty', default=12.0)
        self.harmony_major_penalty = self.config.get('interaction_engine', 'harmony_major_penalty', default=6.0)
        self.harmony_high_penalty = self.config.get('interaction_engine', 'harmony_high_penalty', default=9.0)
        self.harmony_minor_penalty = self.config.get('interaction_engine', 'harmony_minor_penalty', default=2.0)
        self.harmony_positive_bonus = self.config.get('interaction_engine', 'harmony_positive_bonus', default=5.0)
        self.harmony_booster_factor = self.config.get('interaction_engine', 'harmony_booster_factor', default=50.0)
        self.harmony_min = self.config.get('interaction_engine', 'harmony_min', default=20.0)
        self.harmony_max = self.config.get('interaction_engine', 'harmony_max', default=100.0)
        self.harmony_default = self.config.get('interaction_engine', 'harmony_default', default=100.0)
        self.harmony_stability_base = self.config.get('interaction_engine', 'harmony_stability_base', default=0.8)
        self.harmony_stability_factor = self.config.get('interaction_engine', 'harmony_stability_factor', default=0.2)
        self.max_total_booster_bonus = self.config.get('interaction_engine', 'max_booster_bonus', default=0.04)

        # آستانه‌های پیوسته — ✅ F‑22: از helper اصلاح‌شده
        self.gwp_profit_threshold = self._get_threshold_value(
            "INTERACTION_GWP_PROFIT_THRESHOLD",
            self.config.get('interaction_engine', 'gwp_profit_threshold', default=40.0)
        )
        self.gwp_growth_threshold = self._get_threshold_value(
            "INTERACTION_GWP_GROWTH_THRESHOLD",
            self.config.get('interaction_engine', 'gwp_growth_threshold', default=50.0)
        )
        self.gwp_max_penalty = self.config.get('interaction_engine', 'gwp_max_penalty', default=0.10)
        self.gwp_scale = self.config.get('interaction_engine', 'gwp_scale', default=10.0)

        self.roe_gap_epsilon = self._get_threshold_value(
            "ROE_GAP_EPSILON",
            self.config.get('interaction_engine', 'roe_gap_epsilon', default=0.01)
        )
        self.roe_gap_skip_threshold = self._get_threshold_value(
            "ROE_GAP_SKIP_THRESHOLD",
            self.config.get('interaction_engine', 'roe_gap_skip_threshold', default=0.5)
        )

        self.gwp_consistency_reduction_cap = self.config.get(
            'interaction_engine', 'gwp_consistency_reduction_cap', default=0.5
        )
        self.gwp_consistency_penalty_scale = self.config.get(
            'interaction_engine', 'gwp_consistency_penalty_scale', default=10.0
        )

        self.meta_bull_momentum_multiplier = self.config.get(
            'interaction_engine', 'meta_bull_momentum_multiplier', default=1.05
        )
        self.meta_bull_momentum_cap = self.config.get(
            'interaction_engine', 'meta_bull_momentum_cap', default=1.15
        )
        self.meta_bear_valuation_multiplier = self.config.get(
            'interaction_engine', 'meta_bear_valuation_multiplier', default=0.95
        )

        self.risk_impacts = self.config.get('interaction_engine', 'risk_impacts', default={
            'Low': 0, 'Medium': -5, 'High': -15, 'Critical': -30
        })

        self.stability_impact_threshold = self._get_threshold_value(
            "STABILITY_IMPACT_THRESHOLD",
            self.config.get('interaction_engine', 'stability_impact_threshold', default=70.0)
        )
        self.stability_impact_multiplier = self.config.get(
            'interaction_engine', 'stability_impact_multiplier', default=0.3
        )

        logger.info(
            f"InteractionEngine initialized (MODULE_VERSION={MODULE_VERSION}, "
            f"rules_active={self.rules_active})."
        )

    # -----------------------------------------------------------------
    # ✅ F‑22 FIX: _get_threshold_value
    # -----------------------------------------------------------------
    def _get_threshold_value(self, key: str, default_val: float) -> float:
        """
        ✅ F‑22: دریافت مقدار threshold از ThresholdManager با fallback.

        نکته: ThresholdManager v2.0.9 متد get_value() را ارائه می‌دهد که float
        برمی‌گرداند. get_threshold() یک ThresholdContract برمی‌گرداند.
        """
        if self.threshold_manager is None:
            return default_val
        try:
            # اول get_value (float)
            if hasattr(self.threshold_manager, 'get_value'):
                val = self.threshold_manager.get_value(key, default=None)
                if isinstance(val, (int, float)):
                    return float(val)
            # Fallback: get_threshold → extract .value
            if hasattr(self.threshold_manager, 'get_threshold'):
                threshold_obj = self.threshold_manager.get_threshold(key)
                if threshold_obj is not None:
                    if hasattr(threshold_obj, 'value') and isinstance(threshold_obj.value, (int, float)):
                        return float(threshold_obj.value)
                    elif isinstance(threshold_obj, (int, float)):
                        return float(threshold_obj)
        except Exception as e:
            logger.debug(f"Threshold lookup failed for '{key}': {e}")
        logger.debug(f"Threshold '{key}' not found, using default {default_val}.")
        return default_val

    # -----------------------------------------------------------------
    # ✅ F‑41 + F‑43: ساخت FactorEvent با فیلدهای رسمی
    # -----------------------------------------------------------------
    def _build_interaction_factor_event(
        self,
        rule: Dict[str, Any],
        effect_value: float,
        applied: bool,
        dedup_group: str,
        affected_modules: List[str],
        internal_severity: str,
        penalty: float,
        booster_bonus: float,
    ) -> FactorEvent:
        """
        ✅ F‑41 + F‑43: ساخت FactorEvent با فیلدهای رسمی. severity از metadata
        بیرون کشیده می‌شود و به فیلد رسمی نگاشت می‌شود.
        """
        fe_severity = _map_severity_for_factor_event(internal_severity)

        if effect_value > 0:
            direction = "positive"
        elif effect_value < 0:
            direction = "negative"
        else:
            direction = "neutral"

        return FactorEvent(
            factor_name=rule['name'],
            channel="interaction",
            owner="InteractionEngine",
            effect=float(effect_value),
            dedup_group=dedup_group,
            # ✅ F‑43: فیلدهای رسمی مستقیم پاس داده می‌شوند
            role="decision_grade",
            source="rule",
            source_type="computed",
            direction=direction,
            severity=fe_severity,
            raw_impact=float(effect_value),
            applied_impact=float(effect_value) if applied else 0.0,
            effect_unit="score_points",
            # ✅ F‑43: metadata فقط شامل فیلدهای آزاد
            metadata={
                "affected_modules": affected_modules,
                "internal_severity": internal_severity,
                "penalty": penalty,
                "booster_bonus": booster_bonus,
            },
        )

    def evaluate(self,
                 module_scores: Dict[str, Any],
                 data: NormalizedStockData,
                 derived: DerivedMetrics = None,
                 meta_context: Dict[str, Any] = None,
                 module_details: Dict[str, Any] = None,
                 final_score: float = None,
                 recommendation: str = None,
                 flag_impacts: List[Dict] = None,
                 decision_trace: List[Dict] = None,
                 risk_level: Any = None,
                 analysis_stability: float = None,
                 evidence_score: float = None) -> InteractionResult:
        # PATCH-09: determine interaction_state for auditability
        if not self.rules_active:
            _interaction_state = "DISABLED_NO_RULES"
        else:
            _interaction_state = "EXECUTED"

        flat_scores = self._extract_scores(module_scores)

        context = {
            'profitability': flat_scores.get('profitability'),
            'growth': flat_scores.get('growth'),
            'valuation': flat_scores.get('valuation'),
            'financial_health': flat_scores.get('financial_health'),
            'momentum': flat_scores.get('momentum'),
        }

        modifiers = {mod: 1.0 for mod in flat_scores}
        cross_penalties = []
        causal_chains = []
        conflict_flags = []
        graph_nodes = []
        graph_edges = []

        opportunity_booster_active = False
        opportunity_booster_bonus = 0.0

        interaction_events = []

        for mod, score in flat_scores.items():
            if score is not None:
                graph_nodes.append(GraphNode(id=f"module_{mod}", label=mod, value=score, layer="module"))

        num_critical = 0
        num_high = 0
        num_major = 0
        num_minor = 0
        num_positive = 0
        max_severity_level = 0

        for rule in self.rules:
            conditions_met, evidence = self._check_conditions(rule, context)
            if not conditions_met:
                continue

            if rule.get('require_roe_gap_check'):
                roe_eligible = True
                if hasattr(data, '_lineage') and 'roe' in data._lineage:
                    roe_eligible = data._lineage['roe'].scoring_eligibility
                if not roe_eligible:
                    continue
                if derived is not None and derived.roe_real is not None:
                    roe_real = derived.roe_real
                else:
                    roe_real = get_roe_real(data, self.annual_inflation)
                # F-104 (app38): missing ROE (None) currently
                # conflated with zero ROE (0.0). Preserving existing
                # behavior here; a warning is emitted so that audit
                # can quantify how often this path fires. See F-104
                # DESIGN row for owner decision on behavior change.
                if data.roe is None:
                    logger.warning(
                        "F-104: ROE missing; roe_gap_check will proceed "
                        "with assumed roe=0. Owner review pending."
                    )
                roe_nom = data.roe if data.roe else 0
                if roe_real is not None and roe_nom is not None:
                    roe_gap = abs(roe_nom - roe_real) / max(abs(roe_nom), self.roe_gap_epsilon)
                    if roe_gap < self.roe_gap_skip_threshold:
                        continue

            penalty = rule.get('penalty', 0.0)
            affected = rule.get('affected_modules', [])
            causal = rule.get('causal_chain', {})
            severity = rule.get('severity', 'minor')
            booster_bonus = rule.get('booster_bonus', 0.0)
            dedup_factor = rule.get('dedup_factor', '')

            # جریمهٔ پیوسته
            if rule.get('continuous_penalty'):
                profitability = context['profitability']
                growth = context['growth']
                if profitability is not None and growth is not None:
                    profit_factor = max(0.0, min(1.0, (self.gwp_profit_threshold - profitability) / self.gwp_scale))
                    growth_factor = max(0.0, min(1.0, (growth - self.gwp_growth_threshold) / self.gwp_scale))
                    penalty = round(self.gwp_max_penalty * profit_factor * growth_factor, 4)

                    if module_details:
                        roe_consistency_penalty = module_details.get('profitability', {}).get('roe_consistency_penalty', 0)
                        if roe_consistency_penalty > 0:
                            reduction_factor = min(
                                self.gwp_consistency_reduction_cap,
                                roe_consistency_penalty / self.gwp_consistency_penalty_scale
                            )
                            penalty *= (1.0 - reduction_factor)
                            penalty = round(penalty, 4)
                else:
                    continue

            sev_order = {'minor': 1, 'major': 2, 'high': 3, 'critical': 4, 'opportunity_booster': 0, 'positive': 0}
            max_severity_level = max(max_severity_level, sev_order.get(severity, 0))

            # ----- یکپارچه‌سازی: تعیین اثر واقعی، بررسی Dedup، ثبت رویداد -----
            effect_value = 0.0
            applied = False
            dedup_group = dedup_factor if dedup_factor else f"rule_{rule['name']}"

            if severity == 'opportunity_booster':
                effect_value = booster_bonus
            elif penalty != 0:
                if evidence_score is not None:
                    effect_value = -penalty * evidence_score
                else:
                    effect_value = -penalty

            # P1-01 FIX (Decision-1=B): Interaction is diagnostic-only.
            # Previously registered a decision_grade FactorEvent in
            # FactorRegistry, polluting effect_summary.total_applied_effect
            # and breaking internal_validator invariant:
            #   final_score - weighted_module_score == total_applied_effect
            # Fix: do NOT register with FactorRegistry. Diagnostic
            # modifiers (cross_penalties, causal_chains) preserved below
            # for narrative purposes only.
            if effect_value != 0:
                applied = True   # diagnostic marker only (NOT a ledger entry)

            # ثبت در RuntimeEvidenceCollector
            try:
                self.runtime_collector.add_observation(
                    category="interaction",
                    event="interaction_evaluated",
                    details={
                        "rule": rule['name'],
                        "effect_value": effect_value,
                        "applied": applied,
                        "dedup_group": dedup_group,
                        "severity": severity,
                        "owner": "InteractionEngine",
                        "affected_modules": affected,
                    }
                )
            except Exception as e:
                logger.debug(f"add_observation failed for interaction rule: {e}")

            interaction_events.append({
                "interaction_name": rule['name'],
                "effect_value": effect_value,
                "applied": applied,
                "dedup_group": dedup_group,
                "owner": "InteractionEngine",
                "trace_id": self.runtime_collector.get_current_trace_id()
            })

            if not applied:
                penalty = 0.0
                booster_bonus = 0.0

            # ادامهٔ منطق اصلی
            if severity == 'opportunity_booster':
                opportunity_booster_active = True
                opportunity_booster_bonus += booster_bonus
                causal_chains.append(CausalTrace(
                    cause=causal.get('cause', ''),
                    immediate_effect=causal.get('immediate_effect', ''),
                    consequence=causal.get('consequence', ''),
                    confidence=100.0,
                    evidence=evidence
                ))
                continue

            for mod in affected:
                if mod in modifiers:
                    modifiers[mod] *= (1.0 - penalty)

            if penalty > 0:
                delta_points = evidence_score * (-penalty) if evidence_score is not None else None
                cross_penalties.append({
                    'rule': rule['name'],
                    'penalty': penalty,
                    'delta_points': round(delta_points, 4) if delta_points is not None else None,
                    'affected_modules': affected,
                    'severity': severity,
                    'evidence': evidence,
                    'dedup_factor': dedup_factor
                })
                if severity == 'critical':
                    num_critical += 1
                elif severity == 'high':
                    num_high += 1
                elif severity == 'major':
                    num_major += 1
                else:
                    num_minor += 1
            elif severity == 'positive':
                num_positive += 1

            if causal:
                causal_chains.append(CausalTrace(
                    cause=causal.get('cause', ''),
                    immediate_effect=causal.get('immediate_effect', ''),
                    consequence=causal.get('consequence', ''),
                    confidence=100.0 - (penalty * 100),
                    evidence=evidence
                ))

            if severity in ('critical', 'high', 'major'):
                conflict_flags.append(rule['name'])

        if opportunity_booster_bonus > self.max_total_booster_bonus:
            opportunity_booster_bonus = self.max_total_booster_bonus

        harmony_index = self.harmony_default
        harmony_index -= num_critical * self.harmony_critical_penalty
        harmony_index -= num_high * self.harmony_high_penalty
        harmony_index -= num_major * self.harmony_major_penalty
        harmony_index -= num_minor * self.harmony_minor_penalty
        harmony_index += num_positive * self.harmony_positive_bonus
        if opportunity_booster_active:
            harmony_index += opportunity_booster_bonus * self.harmony_booster_factor

        # ✅ P1-IE-004: num_high == 0 در شرط بازنشانی
        if (num_critical == 0 and num_high == 0 and num_major == 0 and
                num_minor == 0 and num_positive == 0 and not opportunity_booster_active):
            harmony_index = self.harmony_default
        else:
            if analysis_stability is not None:
                stab_factor = analysis_stability / 100.0
                harmony_index *= self.harmony_stability_base + self.harmony_stability_factor * stab_factor

        harmony_index = max(self.harmony_min, min(self.harmony_max, harmony_index))

        severity_map = {0: 'low', 1: 'minor', 2: 'major', 3: 'high', 4: 'critical'}
        max_severity = severity_map.get(max_severity_level, 'low')

        self._build_decision_graph(graph_nodes, graph_edges, module_scores, module_details,
                                   evidence_score, final_score, recommendation, flag_impacts,
                                   decision_trace, risk_level, analysis_stability)

        meta_adjustments = {}
        if meta_context:
            market_phase = meta_context.get('market_phase', 'neutral')
            if market_phase == 'bull':
                if 'momentum' in modifiers:
                    before = modifiers['momentum']
                    modifiers['momentum'] = min(
                        self.meta_bull_momentum_cap,
                        modifiers['momentum'] * self.meta_bull_momentum_multiplier
                    )
                    meta_adjustments['momentum'] = round(modifiers['momentum'] - before, 4)
            elif market_phase == 'bear':
                if 'valuation' in modifiers:
                    before = modifiers['valuation']
                    modifiers['valuation'] *= self.meta_bear_valuation_multiplier
                    meta_adjustments['valuation'] = round(modifiers['valuation'] - before, 4)

        decision_graph = {
            'nodes': [{'id': n.id, 'label': n.label, 'value': n.value, 'layer': n.layer,
                       'confidence': n.confidence, 'impact': n.impact, 'metadata': n.metadata}
                      for n in graph_nodes],
            'edges': [{'source': e.source, 'target': e.target, 'weight': e.weight,
                       'label': e.label, 'causal_type': e.causal_type} for e in graph_edges]
        }

        # FIX-10: when interaction rules are disabled, harmony_index is
        # not meaningful. Report None instead of the default 100.0 to
        # avoid false-positive "perfect harmony" signals in downstream
        # projections (Mode A / Mode+) and AI consumers.
        if not self.rules_active:
            harmony_index = None

        return InteractionResult(
            modifiers=modifiers, cross_penalties=cross_penalties,
            causal_chains=causal_chains, decision_graph=decision_graph,
            meta_adjustments=meta_adjustments, conflict_flags=conflict_flags,
            harmony_index=round(harmony_index, 1) if harmony_index is not None else None,
            opportunity_booster_active=opportunity_booster_active,
            opportunity_booster_bonus=opportunity_booster_bonus,
            max_severity=max_severity,
            interaction_events=interaction_events,
            interaction_state=_interaction_state
        )

    def _build_decision_graph(self, graph_nodes, graph_edges, module_scores, module_details,
                              evidence_score, final_score, recommendation, flag_impacts,
                              decision_trace, risk_level, analysis_stability):
        flat_scores = self._extract_scores(module_scores) if module_scores else {}
        base_score_for_graph = evidence_score if evidence_score is not None else (final_score if final_score is not None else 50.0)
        base_node = GraphNode(id="base_score", label="Base Score", value=round(base_score_for_graph, 1), layer="score")
        graph_nodes.append(base_node)

        if module_details:
            for mod, detail in module_details.items():
                if not isinstance(detail, dict):
                    continue
                mod_node_id = f"module_{mod}"
                contrib = detail.get('contribution', {})
                for field, impact in contrib.items():
                    if abs(impact) > 0.01:
                        driver_id = f"driver_{mod}_{field}"
                        graph_nodes.append(GraphNode(id=driver_id, label=field, value=impact, layer="driver", impact=impact))
                        graph_edges.append(GraphEdge(source=driver_id, target=mod_node_id, weight=abs(impact)/10,
                                                     label=f"{impact:+.1f}",
                                                     causal_type="positive" if impact > 0 else "negative"))
                score_val = flat_scores.get(mod)
                if score_val is not None:
                    graph_edges.append(GraphEdge(source=mod_node_id, target="base_score", weight=score_val/100,
                                                 label=f"score {score_val:.0f}"))

        if final_score is not None:
            final_node = GraphNode(id="final_score", label="Final Score", value=final_score, layer="score")
            graph_nodes.append(final_node)
            graph_edges.append(GraphEdge(source="base_score", target="final_score", weight=1.0, label="decision"))
        if recommendation:
            rec_node = GraphNode(id="recommendation", label=recommendation, value=0, layer="decision")
            graph_nodes.append(rec_node)
            graph_edges.append(GraphEdge(source="final_score", target="recommendation", weight=1.0))

        if flag_impacts:
            for idx, f in enumerate(flag_impacts):
                if not isinstance(f, dict):
                    continue
                flag_name = f.get('flag', '')
                severity = f.get('severity', 'minor')
                impact = f.get('impact', 0)
                flag_id = f"flag_{idx}"
                graph_nodes.append(GraphNode(id=flag_id, label=flag_name, value=impact, layer="flag",
                                             impact=impact, metadata={'severity': severity}))
                if any(n.id == "final_score" for n in graph_nodes):
                    graph_edges.append(GraphEdge(source=flag_id, target="final_score", weight=abs(impact)/10,
                                                 label=f"flag {impact}",
                                                 causal_type="negative" if impact < 0 else "positive"))

        if decision_trace:
            for step in decision_trace:
                if not isinstance(step, dict):
                    continue
                stage = step.get('stage', '')
                if stage in ('initial', 'classification', 'cap'):
                    continue
                modifier = step.get('modifier', '0%')
                if modifier in ('0%', 0, '0% (info)'):
                    continue
                try:
                    mod_val = float(str(modifier).replace('%', '').replace('capped at', '')
                                    .replace(' ', '').replace(' (info)', ''))
                except (ValueError, TypeError):
                    continue
                penalty_id = f"penalty_{stage}"
                graph_nodes.append(GraphNode(id=penalty_id, label=step.get('reason', stage), value=mod_val,
                                             layer="penalty", impact=-abs(mod_val)/100,
                                             metadata={'stage': stage, 'reason': step.get('reason', '')}))
                if any(n.id == "final_score" for n in graph_nodes):
                    graph_edges.append(GraphEdge(source=penalty_id, target="final_score",
                                                 weight=abs(mod_val)/100, label=modifier,
                                                 causal_type="negative"))

        business_risk = self._extract_business_risk(risk_level)
        if business_risk:
            risk_id = f"risk_{business_risk}"
            risk_impact = self.risk_impacts.get(business_risk, 0)
            graph_nodes.append(GraphNode(id=risk_id, label=f"Business Risk: {business_risk}",
                                         value=risk_impact, layer="risk", impact=risk_impact))
            if any(n.id == "final_score" for n in graph_nodes):
                graph_edges.append(GraphEdge(source=risk_id, target="final_score",
                                             weight=abs(risk_impact)/100, label=f"{risk_impact}%",
                                             causal_type="negative" if risk_impact < 0 else "neutral"))

        if analysis_stability is not None:
            stability_id = "stability"
            stability_impact = 0 if analysis_stability >= self.stability_impact_threshold else -(
                self.stability_impact_threshold - analysis_stability) * self.stability_impact_multiplier
            graph_nodes.append(GraphNode(id=stability_id,
                                         label=f"Analysis Stability: {analysis_stability:.0f}%",
                                         value=analysis_stability, layer="stability", impact=stability_impact))
            if any(n.id == "final_score" for n in graph_nodes):
                graph_edges.append(GraphEdge(source=stability_id, target="final_score",
                                             weight=abs(stability_impact)/100,
                                             label=f"{stability_impact:+.1f}%",
                                             causal_type="negative" if stability_impact < 0 else "positive"))

    def _check_conditions(self, rule, context):
        evidence = {}
        for field, (op, threshold) in rule.get('conditions', {}).items():
            val = context.get(field)
            if val is None or not isinstance(val, (int, float)):
                return False, {}
            if op == '>' and not (val > threshold):
                return False, {}
            if op == '<' and not (val < threshold):
                return False, {}
            if op == '>=' and not (val >= threshold):
                return False, {}
            if op == '<=' and not (val <= threshold):
                return False, {}
            if op == '==' and not (val == threshold):
                return False, {}
            evidence[field] = {'value': val, 'threshold': threshold, 'op': op}
        return True, evidence

    @staticmethod
    def _extract_scores(module_scores: Dict[str, Any]) -> Dict[str, Optional[float]]:
        if not module_scores:
            return {}
        sample = next(iter(module_scores.values()))
        if isinstance(sample, (int, float)):
            return {k: float(v) if isinstance(v, (int, float)) else None for k, v in module_scores.items()}
        elif isinstance(sample, dict):
            result = {}
            for k, v in module_scores.items():
                if isinstance(v, dict):
                    score = v.get('score')
                    if isinstance(score, (int, float)):
                        result[k] = float(score)
                    else:
                        result[k] = None
                elif isinstance(v, (int, float)):
                    result[k] = float(v)
                else:
                    result[k] = None
            return result
        else:
            # R-11: never-raise contract. Previously raised ValueError,
            # inconsistent with the module's stated philosophy.
            logger.warning(
                "_extract_scores: unknown module_scores structure (%s); "
                "returning empty dict (never-raise contract).",
                type(sample).__name__,
            )
            return {}

    @staticmethod
    def _extract_business_risk(risk_level):
        if risk_level is None:
            return None
        if isinstance(risk_level, dict):
            return str(risk_level.get('risk_level', 'Medium'))
        return str(risk_level)