# contract_registry.py (v1.4.0 – Phase G3: Contract Registry)
"""
Central Contract Registry for FIS.

این ماژول تنها مرجع رسمی برای معرفی و governance قراردادهای سیستم است.

⚠️ محدوده مسئولیت:
    contract_registry.py  →  WHAT contracts exist? (registration)
    contracts.py          →  HOW is a FactorEvent defined? (schema)
    *_contract.py         →  HOW does each contract behave? (rules)

این ماژول هیچ منطق تحلیلی، محاسباتی، یا تصمیم‌گیری ندارد.
"""

import importlib
import logging
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Any

logger = logging.getLogger(__name__)

MODULE_VERSION = "v1.4.3"  # app14: B-01 fix (isfile for JSON)
SCHEMA_VERSION = "contract_registry/v1"


@dataclass
class ContractSpec:
    contract_id: str
    module: str
    version: str
    status: str = "ACTIVE"
    blocks_decision: bool = False
    certainty_level: str = "PROVEN"
    economic_impact: str = "none"
    start_condition: str = "unconditional"
    close_criterion: str = "all_failure_conditions_absent"
    owner: Optional[str] = None
    canonical_source: Optional[str] = None
    scope: str = ""
    dependencies: List[str] = field(default_factory=list)
    failure_conditions: List[str] = field(default_factory=list)
    notes: Optional[str] = None

    def to_dict(self):
        return asdict(self)


CONTRACT_REGISTRY: Dict[str, ContractSpec] = {

    "FACTOR": ContractSpec(
        contract_id="FACTOR",
        module="contracts.py",
        version="v1.0",
        status="ACTIVE",
        owner="FactorRegistry",
        canonical_source="contracts.py::FactorEvent",
        scope="schema_of_factor_events",
        dependencies=["effect_ledger.py", "factor_registry.py"],
        failure_conditions=["missing_required_field", "invalid_effect_type",
                            "diagnostic_with_applied_impact"],
        notes="Defines what a FactorEvent IS. Registration/validation lives in factor_registry.py.",
    ),

    "DECISION": ContractSpec(
        contract_id="DECISION",
        module="decision_contract.py",
        version="v1.2",
        status="ACTIVE",
        owner="DecisionEngine",
        canonical_source="decision_contract.py::recommendation_to_grade",
        scope="canonical_to_display_grade_mapping",
        dependencies=["decision_engine.py"],
        failure_conditions=["invalid_recommendation", "invalid_stars"],
    ),

    "THRESHOLD": ContractSpec(
        contract_id="THRESHOLD",
        module="threshold_contract.py",
        version="v1.5.7",
        status="ACTIVE",
        owner="ThresholdManager",
        canonical_source="threshold_registry.py",
        scope="threshold_and_effect_declarations",
        dependencies=["threshold_manager.py", "effect_ledger.py"],
        failure_conditions=["threshold_not_in_registry",
                            "effect_id_not_in_ledger",
                            "contradictory_constant_type"],
    ),

    "OUTPUT": ContractSpec(
        contract_id="OUTPUT",
        module="output_contract.py",
        version="v1.4.0",  # P2-03: synced with MODULE_VERSION
        status="ACTIVE",
        owner="Orchestrator",
        canonical_source="output_contract.py",
        scope="mode_a_and_mode_plus_required_keys",
        dependencies=["gui_helpers.py"],
        failure_conditions=["missing_required_key"],
    ),

    "FALLBACK": ContractSpec(
        contract_id="FALLBACK",
        module="fallback_contract.py",
        version="v1.0",
        status="ACTIVE",
        owner="FallbackContract",
        canonical_source="fallback_contract.py::FallbackContract",
        scope="fallback_registration_and_audit",
        dependencies=["runtime_evidence_collector.py"],
        failure_conditions=["invalid_reliability_penalty",
                            "score_effect_applied_at_creation"],
    ),

    "DATA_SUFFICIENCY": ContractSpec(
        contract_id="DATA_SUFFICIENCY",
        module="data_sufficiency.py",
        version="v1.0.0",
        status="ACTIVE",
        owner="DataSufficiencyGate",
        canonical_source="data_sufficiency.py::evaluate_sufficiency",
        scope="input_adequacy_classification",
        dependencies=["data_validator.py", "system_state.py"],
        failure_conditions=["unknown_required_input"],
    ),

    "PROOF_CHAIN": ContractSpec(
        contract_id="PROOF_CHAIN",
        module="proof_chain.py",
        version="v1.0.0",
        status="ACTIVE",
        owner="ProofChain",
        canonical_source="proof_chain.py::build_artifact",
        scope="artifact_integrity_and_lineage",
        dependencies=["runtime_evidence_collector.py", "system_state.py"],
        failure_conditions=["missing_producer", "missing_schema_version",
                            "output_hash_mismatch"],
    ),

    "STATE": ContractSpec(
        contract_id="STATE",
        module="system_state.py",
        version="v1.0.0",
        status="ACTIVE",
        owner="SystemState",
        canonical_source="system_state.py",
        scope="central_state_semantics",
        dependencies=[],
        failure_conditions=["unknown_state_value"],
    ),

    "PRODUCT_OBJECTIVE": ContractSpec(
        contract_id="PRODUCT_OBJECTIVE",
        module="PRODUCT_OBJECTIVE_CONTRACT.json",
        version="v1.0.0",
        status="ACTIVE",
        owner="ProductOwner",
        canonical_source="PRODUCT_OBJECTIVE_CONTRACT.json",
        scope="product_scope_and_non_goals",
        dependencies=[],
        failure_conditions=["scope_creep_detected"],
    ),

    "ANALYSIS_SUMMARY": ContractSpec(
        contract_id="ANALYSIS_SUMMARY",
        module="analysis_summary.py",
        version="v1.1.0",
        status="ACTIVE",
        owner="analyzers",
        canonical_source="analysis_summary.py",
        scope="double_click_analysis_projection",
        dependencies=[
            "ANALYSIS_SUMMARY_CONTRACT.json",
            "score_attribution.py",
            "decision_attribution.py",
        ],
        failure_conditions=[
            "missing_required_section",
            "invalid_evidence_level",
            "non_ascii_output",
        ],
        notes=(
            "AI-facing projection of a symbol's analysis trajectory. "
            "13 sections per ANALYSIS_SUMMARY_CONTRACT.json v1.1.0. "
            "Produced on double-click in comparison view."
        ),
    ),

    "DECISION_STARS_AUTHORITY": ContractSpec(
        contract_id="DECISION_STARS_AUTHORITY",
        module="decision_contract.py",
        version="v1.0",
        status="ACTIVE",
        blocks_decision=False,
        certainty_level="PROVEN",
        economic_impact="high",
        start_condition="pipeline computes final_stars",
        close_criterion="internal_validator cross-layer test passes",
        owner="DecisionEngine",
        canonical_source="decision_contract.py::STARS_AUTHORITY_CONTRACT",
        scope="base_stars__final_stars__action_eligibility_separation",
        dependencies=["pipeline.py", "decision_engine.py"],
        failure_conditions=[
            "final_stars > base_stars",
            "final_stars > policy_cap",
            "action_eligibility conflated with final_stars",
            "safety_veto included as numeric cap inside min()",
        ],
        notes=("app1 / ISSUE-01. final_stars = min(base_stars, policy_cap). "
               "action_eligibility separate. DECISION_SEMANTICS.md PART F.1"),
    ),

    "DATA_RISK_CHANNELS": ContractSpec(
        contract_id="DATA_RISK_CHANNELS",
        module="core_base.py",
        version="v1.0",
        status="ACTIVE",
        blocks_decision=False,
        certainty_level="PROVEN",
        economic_impact="high",
        start_condition="risk_engine config present",
        close_criterion="dual-channel test passes on n>=10 sample",
        owner="RiskEngine",
        canonical_source=("core_base.py::risk_engine.data_risk_gate_policy "
                          "+ core_base.py::risk_engine.decision_risk_data_weight"),
        scope="gate_channel_and_decision_risk_channel_separation",
        dependencies=["pipeline.py", "engines_part2.py"],
        failure_conditions=[
            "single channel without explicit semantics",
            "gate channel alters decision_risk score",
            "decision_risk channel alters gate",
        ],
        notes=("app1 / ISSUE-02. (A) GATE — data_risk_gate_policy. "
               "(B) DECISION-RISK — decision_risk_data_weight. "
               "DECISION_SEMANTICS.md PART F.2"),
    ),

    "ISSUE_14_THRESHOLD_TABLES": ContractSpec(
        contract_id="ISSUE_14_THRESHOLD_TABLES",
        module="core_base.py",
        version="v1.1",
        status="ACTIVE",
        blocks_decision=False,
        certainty_level="PROVEN",
        economic_impact="high",
        start_condition="resolved",
        close_criterion="resolved by app33 on 2026-10-09",
        owner="DecisionEngine",
        canonical_source="core_base.py",
        scope="two_threshold_tables_with_documented_scope",
        dependencies=["engines_part2.py", "core_base.py"],
        failure_conditions=[
            "active path changes without contract update",
        ],
        notes=("RESOLVED 2026-10-09. "
               "recommendation.thresholds is DEPRECATED (dead code). "
               "Evidence (app32): _score_to_recommendation_label has 0 "
               "call sites. Active path: star_boundaries via "
               "_score_to_stars + _stars_to_label. "
               "recommendation.thresholds retained for backward compat only; "
               "it does NOT participate in recommendation decisions. "
               "See DECISION_TABLE_SCOPE for scope."),
    ),

    "ISSUE_15_CONFIG_HASH_DRIFT": ContractSpec(
        contract_id="ISSUE_15_CONFIG_HASH_DRIFT",
        module="orchestrator.py",
        version="v1.0",
        status="ACTIVE",
        blocks_decision=False,
        certainty_level="PROVEN",
        economic_impact="medium",
        start_condition="multi-symbol corpus analyzed",
        close_criterion="drift policy decided (app53: strict mode config)",
        owner="Orchestrator",
        canonical_source="orchestrator.py",
        scope="config_hash_consistency_across_symbols",
        dependencies=["internal_validator.py", "pipeline.py"],
        failure_conditions=[
            "different config_hash across files in same corpus",
            "no runtime warning on drift",
        ],
        notes=("app29 / ISSUE-15. 22 symbols in ./سهام/ show 4 distinct "
               "config_hash values and two FIS versions (v53, v54). "
               "Verified by app28. Diagnostic only."),
    ),

    "DECISION_TABLE_SCOPE": ContractSpec(
        contract_id="DECISION_TABLE_SCOPE",
        module="core_base.py",
        version="v1.1",
        status="ACTIVE",
        blocks_decision=False,
        certainty_level="PROVEN",
        economic_impact="high",
        start_condition="resolved",
        close_criterion="resolved by app33 on 2026-10-09",
        owner="DecisionEngine",
        canonical_source="core_base.py",
        scope="star_boundaries_is_canonical__recommendation_thresholds_deprecated",
        dependencies=["engines_part2.py"],
        failure_conditions=[
            "star_boundaries removed or renamed without contract update",
            "recommendation.thresholds re-enabled without contract update",
        ],
        notes=("RESOLVED 2026-10-09 by app32 evidence + app33 record. "
               "star_boundaries: canonical for star assignment "
               "(classification.star_boundaries.{one..five}). "
               "recommendation.thresholds: deprecated, dead code, "
               "retained for backward compat. "
               "Active path: _score_to_stars -> _stars_to_label."),
    ),

    "STATUS_REGISTRY_INTEGRITY": ContractSpec(
        contract_id="STATUS_REGISTRY_INTEGRITY",
        module="threshold_registry.py",
        version="v1.0",
        status="UNRESOLVED",
        blocks_decision=False,
        certainty_level="UNKNOWN",
        economic_impact="medium",
        start_condition="threshold_registry contains code_found=True entries OR reverse_ref_mismatch",
        close_criterion="all four sub-findings (F-81, F-82, O-68, O-69) resolved with independent evidence",
        owner="ThresholdManager",
        canonical_source="threshold_registry.py",
        scope="threshold_and_effect_registry_integrity",
        dependencies=[
            "threshold_registry.py",
            "effect_ledger.py",
            "runtime_evidence_collector.py",
        ],
        failure_conditions=[
            "F-81: THR_VAL_SCORE_LOW reverse_ref_mismatch",
            "F-82: THR_MOM_SCORE_HIGH reverse_ref_mismatch",
            "O-68: 169/169 thresholds uncalibrated",
            "O-69: 8 double-count groups risky",
        ],
        notes=(
            "app10b (2026-10-19): Aggregates four open findings. "
            "Does NOT block analysis; consumers should treat "
            "thresholds as UNVERIFIED until these close. Per "
            "IC_MEASUREMENT_CONTRACT.json, IC-based decisions on this "
            "registry are invalid until O-68 closes."
        ),
    ),

    "RANK_DELTA_SIGN": ContractSpec(
        contract_id="RANK_DELTA_SIGN",
        module="contract_registry.py",
        version="v1.0",
        status="ACTIVE",
        blocks_decision=False,
        certainty_level="PROVEN",
        economic_impact="high",
        start_condition="rank_delta produced or consumed",
        close_criterion="producers and consumers agree on sign; test passes",
        owner="RelativeTrendEngine",
        canonical_source="contract_registry.py::RANK_DELTA_SIGN",
        scope="rank_delta_sign_convention_across_producers_and_consumers",
        dependencies=["relative_trend_engine.py", "enrich_trend_files.py",
                      "decision_engine.py", "decision_features.py"],
        failure_conditions=[
            "producer computes newest_rank - oldest_rank",
            "consumer expects positive=worsening",
            "sell_sector_deteriorating triggered on improvement",
        ],
        notes=("rank_delta = previous_rank - current_rank. "
               "Positive = improvement (rank number decreased). "
               "Negative = worsening. Zero = unchanged. "
               "Consumers: decision_engine.sell_sector_deteriorating "
               "(lte: -2), decision_features.f13_sector_rank_delta. "
               "Producers: relative_trend_engine.compute_rank_trajectory, "
               "relative_trend_engine.compute_sector_rank_trajectory, "
               "relative_trend_engine.build_trajectory_from_peer_series, "
               "enrich_trend_files.main. "
               "Referenced by DEFECT-CONFIRMED-08 / F-ETF-01. "
               "app9."),
    ),

    "SOURCE_PERIOD_IDENTITY": ContractSpec(
        contract_id="SOURCE_PERIOD_IDENTITY",
        module="core_base.py",
        version="v1.0",
        status="ACTIVE",
        blocks_decision=False,
        certainty_level="PROVEN",
        economic_impact="medium",
        start_condition="every pipeline run",
        close_criterion=(
            "all symbols have explicit status in "
            "{PRESENT_COMPLETE, PRESENT_PARTIAL, ABSENT, UNKNOWN}"
        ),
        owner="Pipeline",
        canonical_source=(
            "core_base.py::AnalysisResult.source_period_identity "
            "+ MONTHLY_ORDINAL_PERIOD_CONTRACT.json"
        ),
        scope="input_data_source_period_identity",
        dependencies=[
            "pipeline.py",
            "core_base.py",
            "MONTHLY_ORDINAL_PERIOD_CONTRACT.json",
        ],
        failure_conditions=[
            "report_generated_at used as financial_period",
            "period_key inferred from analysis_date",
            "status missing from input_data",
            "M00 silently persisted (see K-16)",
        ],
        notes=(
            "A-01 (R1 Remediation Roadmap). Defines the contract "
            "for distinguishing report generation time from "
            "financial period time. References "
            "MONTHLY_ORDINAL_PERIOD_CONTRACT.json as canonical "
            "source for period_label format (Mn). Does NOT "
            "redefine that contract. This entry registers the "
            "identity semantics only."
        ),
    ),


    "METRIC_DEFINITION": ContractSpec(
        contract_id="METRIC_DEFINITION",
        module="metric_registry.py",
        version="v1.0",
        status="ACTIVE",
        blocks_decision=False,
        certainty_level="PROVEN",
        economic_impact="medium",
        start_condition="any metric_definition lookup",
        close_criterion="all 12 FAMILIES metrics have complete metric_definition",
        owner="MetricRegistry",
        canonical_source=(
            "metric_registry.py::_METRIC_DEFINITION_METADATA "
            "+ _apply_metric_definitions()"
        ),
        scope="accounting_definition_versioning_for_12_families_metrics",
        dependencies=[
            "metric_registry.py",
            "business_trend_score.py",
            "field_rules.py",
        ],
        failure_conditions=[
            "metric_definition missing 6 required fields",
            "definition_version not bumped on accounting_basis change",
            "transformation_version conflated with core_base.MODULE_VERSION",
            "unit field mismatched with field_rules.unit.value",
            "FAMILIES member without metric_definition",
        ],
        notes=(
            "A-03 (R1 Remediation). 6-field schema per metric. "
            "Scope is 12 FAMILIES metrics (Phase 1); remaining 33 deferred "
            "to A-03b. transformation_version is SEMANTIC (v1.0), NOT "
            "core_base.MODULE_VERSION. A-03 (2026-11-08): "
            "interest_coverage_ratio corrected from draft 'ratio_derived' "
            "to 'reported'."
        ),
    ),

}


def get_contract(contract_id):
    return CONTRACT_REGISTRY.get(contract_id)


def list_active_contracts():
    return [c for c in CONTRACT_REGISTRY.values() if c.status == "ACTIVE"]


def list_unresolved_contracts():
    """app1: contracts explicitly marked UNRESOLVED.

    Presence in this list does NOT automatically block analysis.
    Blocking is per-contract via ContractSpec.blocks_decision.
    """
    return [c for c in CONTRACT_REGISTRY.values() if c.status == "UNRESOLVED"]


def list_contract_ids():
    return sorted(CONTRACT_REGISTRY.keys())


# # B-01 FIXED (app14, 2026-10-19): previously used find_spec for
# JSON which searched Python modules, not files. Now uses
# os.path.isfile for .json contracts. Closes O-50.
def verify_contract_module_exists(contract_id):
    # B-01 FIX (app14, 2026-10-19): use os.path.isfile for .json
    spec = CONTRACT_REGISTRY.get(contract_id)
    if spec is None or not spec.module:
        return False
    _mod = spec.module
    if _mod.endswith(".json"):
        import os as _os_vcme
        return _os_vcme.path.isfile(_mod)
    mod_name = _mod
    if mod_name.endswith(".py"):
        mod_name = mod_name[:-3]
    try:
        importlib.util.find_spec(mod_name)
        return True
    except (ImportError, ValueError, ModuleNotFoundError):
        return False


def registry_summary():
    return {
        "schema_version": SCHEMA_VERSION,
        "module_version": MODULE_VERSION,
        "total_contracts": len(CONTRACT_REGISTRY),
        "active_contracts": len(list_active_contracts()),
        "contract_ids": list_contract_ids(),
    }


def validate_registry_integrity():
    issues = []
    _vs = ("ACTIVE", "DEPRECATED", "DRAFT", "REMOVED", "UNRESOLVED")
    # DEFECT-CONFIRMED-14 FIX: canonical certainty vocabulary is
    # sourced from system_state.EvidenceStatus (single source of
    # truth per system_state.py docstring). The previous local
    # list overlapped only partially with EvidenceStatus and
    # introduced two names (HYPOTHESIS, CONTRACT) not declared
    # anywhere else.
    #
    # HYPOTHESIS and CONTRACT are retained as legacy aliases so
    # pre-existing entries do not suddenly fail. No new entry
    # should use them. A warning is logged for legacy use.
    from system_state import EvidenceStatus as _EvidenceStatus
    _LEGACY_CERTAINTY_ALIASES = frozenset({"HYPOTHESIS", "CONTRACT"})
    _CANONICAL_CERTAINTY = frozenset(e.value for e in _EvidenceStatus)
    _vc = tuple(sorted(_CANONICAL_CERTAINTY | _LEGACY_CERTAINTY_ALIASES))
    _legacy_in_use = sorted(
        cid for cid, spec in CONTRACT_REGISTRY.items()
        if getattr(spec, "certainty_level", None) in _LEGACY_CERTAINTY_ALIASES
    )
    if _legacy_in_use:
        logger.warning(
            "DEFECT-CONFIRMED-14: %d entry(ies) still use "
            "legacy certainty_level: %s. Migrate to a "
            "canonical EvidenceStatus value.",
            len(_legacy_in_use), _legacy_in_use[:5],
        )
    _vi = ("none", "low", "medium", "high")
    for cid, spec in CONTRACT_REGISTRY.items():
        if cid != spec.contract_id:
            issues.append("Key/id mismatch for " + cid + ": " + spec.contract_id)
        if not spec.module:
            issues.append(cid + ": module is empty")
        if not spec.canonical_source:
            issues.append(cid + ": canonical_source is empty")
        if spec.status not in _vs:
            issues.append(cid + ": invalid status '" + spec.status + "'")
        if spec.certainty_level not in _vc:
            issues.append(cid + ": invalid certainty_level '" + spec.certainty_level + "'")
        if spec.economic_impact not in _vi:
            issues.append(cid + ": invalid economic_impact '" + spec.economic_impact + "'")
    return issues


def compute_contract_versions_hash() -> str:
    """P1-01: deterministic hash of all contract versions.

    Part of canonical REPRODUCTION_KEY (see Master Prompt §23.2).
    Never raises; returns "unavailable" on any error.
    """
    import hashlib as _hl
    import json as _js
    try:
        _payload = sorted(
            (str(c.contract_id), str(c.version))
            for c in CONTRACT_REGISTRY.values()
        )
        return _hl.sha256(
            _js.dumps(_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]
    except Exception:
        return "unavailable"


__all__ = [
    "MODULE_VERSION", "SCHEMA_VERSION",
    "ContractSpec", "CONTRACT_REGISTRY",
    "compute_contract_versions_hash",
    "get_contract", "list_active_contracts", "list_unresolved_contracts",
    "list_contract_ids",
    "verify_contract_module_exists", "registry_summary",
    "validate_registry_integrity",
]
