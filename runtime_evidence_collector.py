# runtime_evidence_collector.py (v3.1.4 – PATCH-09 + FIX-02/22/26 verification_report)
"""
Runtime Evidence Collector – نسخه ۳.۱.۳

اصلاحات این نسخه (v3.0.1):
- F‑26: افزودن MODULE_VERSION = "v3.0.1" برای build_module_versions().
- F‑19: افزودن build_manifest_summary() برای یکپارچه‌سازی با runtime_manifest
  orchestrator (شامل نسخه، شمارش مشاهدات، unknown counts، determinism note).
- F‑32: افزودن get_determinism_note() که تفکیک semantic از bitwise determinism را
  روشن می‌کند و در snapshot() هم درج می‌شود.

اصلاحات نسخه ۳.۰.۰ (حفظ‌شده):
- معرفی ساختار یکنواخت Observation برای همه رویدادها
- add_observation با category/event/details/trace_id
- ذخیره‌سازی یکپارچه در all_observations
- get_observations، to_dict_list
- سازگاری با threshold_observations و effect_observations
"""

import logging
import uuid
from typing import Any, Dict, List, Optional
from dataclasses import dataclass, field
from datetime import datetime, timezone

from threshold_contract import (
    RuntimeEvidence,
    StaticEvidence,
    VALID_DEDUP_STATUSES,  # R-8
)
from threshold_registry import THRESHOLD_REGISTRY
from effect_ledger import EFFECT_LEDGER

logger = logging.getLogger(__name__)

# ✅ F‑26: نسخه خود این فایل
MODULE_VERSION = "v3.1.4"  # F-13c: split TRIGGERED_NOT_OBSERVED


# ----------------------------------------------------------------------
# Base Observation dataclass
# ----------------------------------------------------------------------
@dataclass
class Observation:
    """ساختار استاندارد برای هر مشاهده اجرایی."""
    category: str
    event: str
    details: Dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    observation_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    trace_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "category": self.category,
            "event": self.event,
            "details": self.details,
            "timestamp": self.timestamp,
            "trace_id": self.trace_id,
        }


# ----------------------------------------------------------------------
# Specialized observation dataclasses (backward compatibility)
# ----------------------------------------------------------------------
@dataclass
class RuntimeThresholdObservation:
    """یک مشاهده اجرایی برای یک Threshold."""
    threshold_id: str
    metric: str
    operator: str
    configured_value: Any
    observed_value: Optional[Any] = None
    evaluated: bool = False
    triggered: bool = False
    effect_executed: bool = False
    effect_id: Optional[str] = None
    effect_value: Optional[Any] = None
    source_location: str = ""
    timestamp: str = ""
    trace_id: Optional[str] = None

    def to_contract(self) -> RuntimeEvidence:
        return RuntimeEvidence(
            evaluated=self.evaluated,
            triggered=self.triggered,
            effect_executed=self.effect_executed,
            observed_value=self.observed_value,
            effect_value=self.effect_value,
            timestamp=self.timestamp,
            source_location=self.source_location,
        )


@dataclass
class RuntimeEffectObservation:
    """یک مشاهده اجرایی برای یک Effect."""
    effect_id: str
    source_threshold_ids: List[str]
    target_layer: str
    target_field: str
    operation: Optional[str]
    expected_magnitude: Optional[Any]
    observed_magnitude: Optional[Any]
    applied: bool
    numeric_impact: Optional[float] = None
    source_location: str = ""
    timestamp: str = ""
    dedup_status: Optional[str] = None
    trace_id: Optional[str] = None
    unknown_effect: bool = False


# ----------------------------------------------------------------------
# Runtime Evidence Collector
# ----------------------------------------------------------------------
class RuntimeEvidenceCollector:
    """جمع‌آوری شواهد Runtime برای Threshold، Effect و رویدادهای عمومی."""

    # R-8: alias to canonical set defined in threshold_contract
    VALID_DEDUP_STATUS = VALID_DEDUP_STATUSES

    def __init__(self):
        self.threshold_observations: List[RuntimeThresholdObservation] = []
        self.effect_observations: List[RuntimeEffectObservation] = []
        self.all_observations: List[Observation] = []
        self.general_observations: List[Observation] = []

        self.validation_issues: List[Dict[str, Any]] = []
        self.enabled = True
        self._unknown_threshold_count: int = 0
        self._unknown_effect_count: int = 0
        # F.1a: economic dedup for observe_effect
        # key: "{effect_id}:{double_count_group}" -> first applied timestamp
        self._applied_economic_keys: Dict[str, str] = {}
        self._economic_duplicate_skipped: int = 0
        # F.1b: track unique triggered threshold_ids per run
        self._triggered_threshold_ids: set = set()
        self._threshold_trigger_counts: Dict[str, int] = {}
        # ✅ B-1-PROP: run-scoped trace_id for observation propagation.
        # Set via set_current_trace_id() at the start of each pipeline run.
        # Reset to None by clear().
        self._current_trace_id: Optional[str] = None

    # ------------------------------------------------------------------
    # ✅ B-1-PROP: run-scoped trace_id management
    # ------------------------------------------------------------------
    def set_current_trace_id(self, trace_id: str) -> None:
        """B-1-PROP: set run-scoped trace_id for all subsequent observations.

        Called by Pipeline.run() immediately after computing input_hash.
        All observe_threshold / observe_effect / add_observation calls
        that do NOT pass an explicit trace_id will inherit this value.
        """
        self._current_trace_id = trace_id

    def get_current_trace_id(self) -> Optional[str]:
        """B-1-PROP: return the current run trace_id (may be None)."""
        return self._current_trace_id

    # ------------------------------------------------------------------
    # API: observe threshold
    # ------------------------------------------------------------------
    def observe_threshold(
        self,
        threshold_id: str,
        evaluated: bool,
        triggered: bool = False,
        effect_executed: bool = False,
        observed_value: Any = None,
        effect_value: Any = None,
        effect_id: Optional[str] = None,
        source_location: str = "",
        timestamp: str = "",
        trace_id: Optional[str] = None,
    ) -> None:
        if not self.enabled:
            return

        # ✅ B-1-PROP: inherit run-scoped trace_id if not given explicitly
        if trace_id is None:
            trace_id = self._current_trace_id

        threshold = THRESHOLD_REGISTRY.get(threshold_id)
        if threshold is None:
            self._unknown_threshold_count += 1
            logger.warning(f"Unknown threshold_id: {threshold_id}")
            self.validation_issues.append({
                "type": "unknown_threshold",
                "threshold_id": threshold_id,
                "source_location": source_location,
                "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
            })
            return

        if effect_id is None:
            effect_id = threshold.get("effect_id", "")

        if effect_id and effect_id not in EFFECT_LEDGER:
            logger.warning(
                f"Threshold '{threshold_id}' references unknown effect_id '{effect_id}'"
            )
            self.validation_issues.append({
                "type": "unknown_effect",
                "threshold_id": threshold_id,
                "effect_id": effect_id,
                "source_location": source_location,
                "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
            })
            self._unknown_effect_count += 1

        if not timestamp:
            timestamp = datetime.now(timezone.utc).isoformat()

        obs = RuntimeThresholdObservation(
            threshold_id=threshold_id,
            metric=threshold["metric"],
            operator=threshold["operator"],
            configured_value=threshold["value"],
            observed_value=observed_value,
            evaluated=evaluated,
            triggered=triggered,
            effect_executed=effect_executed,
            effect_id=effect_id,
            effect_value=effect_value,
            source_location=source_location,
            timestamp=timestamp,
            trace_id=trace_id,
        )
        self.threshold_observations.append(obs)

        # F.1b: track unique triggered threshold_ids per run
        if triggered:
            self._triggered_threshold_ids.add(threshold_id)
            self._threshold_trigger_counts[threshold_id] = (
                self._threshold_trigger_counts.get(threshold_id, 0) + 1
            )

        details = {
            "threshold_id": threshold_id,
            "metric": threshold["metric"],
            "operator": threshold["operator"],
            "configured_value": threshold["value"],
            "observed_value": observed_value,
            "evaluated": evaluated,
            "triggered": triggered,
            "effect_executed": effect_executed,
            "effect_id": effect_id,
            "effect_value": effect_value,
            "source_location": source_location,
        }
        unified_obs = Observation(
            category="threshold",
            event="threshold_observed",
            details=details,
            timestamp=timestamp,
            trace_id=trace_id,
        )
        self.all_observations.append(unified_obs)

    # ------------------------------------------------------------------
    # API: observe effect
    # ------------------------------------------------------------------
    def observe_effect(
        self,
        effect_id: str,
        observed_magnitude: Any,
        applied: bool,
        numeric_impact: Optional[float] = None,
        source_threshold_id: Optional[str] = None,
        source_location: str = "",
        timestamp: str = "",
        dedup_status: Optional[str] = None,
        trace_id: Optional[str] = None,
    ) -> None:
        if not self.enabled:
            return

        # ✅ B-1-PROP: inherit run-scoped trace_id if not given explicitly
        if trace_id is None:
            trace_id = self._current_trace_id

        # F.1a: economic dedup — same economic effect applied once per run
        if applied:
            _effect_def = EFFECT_LEDGER.get(effect_id)
            if _effect_def is not None:
                _ddg = _effect_def.get("double_count_group", "")
                _econ_key = f"{effect_id}:{_ddg}"
                if _econ_key in self._applied_economic_keys:
                    self._economic_duplicate_skipped += 1
                    logger.info(
                        "F.1a: economic duplicate skipped in observe_effect: "
                        "key=%r, source=%s",
                        _econ_key, source_location,
                    )
                    return
                _first_ts = timestamp or datetime.now(timezone.utc).isoformat()
                self._applied_economic_keys[_econ_key] = _first_ts

        if dedup_status is not None and dedup_status not in self.VALID_DEDUP_STATUS:
            logger.warning(
                f"Invalid dedup_status '{dedup_status}' for effect_id='{effect_id}'. "
                f"Allowed: {sorted(self.VALID_DEDUP_STATUS)}"
            )
            self.validation_issues.append({
                "type": "invalid_dedup_status",
                "effect_id": effect_id,
                "dedup_status": dedup_status,
                "source_location": source_location,
                "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
            })
            dedup_status = "candidate"

        effect = EFFECT_LEDGER.get(effect_id)
        is_unknown_effect = False
        if effect is None:
            self._unknown_effect_count += 1
            logger.error(
                f"Unknown effect_id: {effect_id}; recording SUSPICIOUS reference "
                f"(source_threshold_id={source_threshold_id}, source_location={source_location})"
            )
            self.validation_issues.append({
                "type": "unknown_effect",
                "effect_id": effect_id,
                "source_threshold_id": source_threshold_id,
                "source_location": source_location,
                "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
            })
            # ARCH-014 FIX (BUG-008): record with safe shadow effect; do NOT return
            is_unknown_effect = True
            effect = {
                "source_thresholds": [source_threshold_id] if source_threshold_id else [],
                "target_layer": "UNKNOWN",
                "target_field": "UNKNOWN",
                "operation": None,
                "magnitude": None,
            }

        if not is_unknown_effect and source_threshold_id and source_threshold_id not in effect["source_thresholds"]:
            logger.warning(
                f"Effect '{effect_id}' does not list threshold '{source_threshold_id}' "
                f"in source_thresholds. Observed association may be incorrect."
            )
            self.validation_issues.append({
                "type": "source_threshold_mismatch",
                "effect_id": effect_id,
                "source_threshold_id": source_threshold_id,
                "expected_source_thresholds": effect["source_thresholds"],
                "source_location": source_location,
            })

        expected_mag = None if is_unknown_effect else effect.get("magnitude")
        # FIX-A (app4): skip magnitude comparison for effect_types whose
        # ledger magnitude is measured in "score points" but whose runtime
        # observed value is the raw input (e.g. EFF_RISK_CFO_NEG has
        # magnitude=12 risk points but RiskEngine observes the raw
        # CFO/Revenue ratio -0.0129). Comparing them produces a false
        # magnitude_mismatch. This mirrors the FIX-#5 guard in
        # verify_effect_applied, but for the observe_effect path.
        _effect_type_for_observe = (
            None if is_unknown_effect else effect.get("effect_type")
        )
        _skip_mag_cmp_observe = _effect_type_for_observe in (
            "risk", "confidence_modifier", "risk_modifier",
        )
        if not _skip_mag_cmp_observe:
            if isinstance(expected_mag, dict) and isinstance(observed_magnitude, dict):
                for key in expected_mag:
                    if key in observed_magnitude:
                        exp_val = expected_mag[key]
                        obs_val = observed_magnitude[key]
                        if isinstance(exp_val, (int, float)) and isinstance(obs_val, (int, float)):
                            if abs(exp_val - obs_val) > 1e-6:
                                self.validation_issues.append({
                                    "type": "magnitude_mismatch",
                                    "effect_id": effect_id,
                                    "key": key,
                                    "expected_magnitude": exp_val,
                                    "observed_magnitude": obs_val,
                                    "source_location": source_location,
                                })
            elif isinstance(expected_mag, (int, float)) and isinstance(observed_magnitude, (int, float)):
                if abs(expected_mag - observed_magnitude) > 1e-6:
                    self.validation_issues.append({
                        "type": "magnitude_mismatch",
                        "effect_id": effect_id,
                        "expected_magnitude": expected_mag,
                        "observed_magnitude": observed_magnitude,
                        "source_location": source_location,
                    })

        if not timestamp:
            timestamp = datetime.now(timezone.utc).isoformat()

        obs = RuntimeEffectObservation(
            effect_id=effect_id,
            source_threshold_ids=effect["source_thresholds"],
            target_layer=effect["target_layer"],
            target_field=effect["target_field"],
            operation=effect["operation"],
            expected_magnitude=effect["magnitude"],
            observed_magnitude=observed_magnitude,
            applied=applied,
            numeric_impact=numeric_impact,
            source_location=source_location,
            timestamp=timestamp,
            dedup_status=dedup_status,
            trace_id=trace_id,
            unknown_effect=is_unknown_effect,
        )
        self.effect_observations.append(obs)

        details = {
            "effect_id": effect_id,
            "source_threshold_ids": effect["source_thresholds"],
            "target_layer": effect["target_layer"],
            "target_field": effect["target_field"],
            "operation": effect["operation"],
            "expected_magnitude": effect["magnitude"],
            "observed_magnitude": observed_magnitude,
            "applied": applied,
            "numeric_impact": numeric_impact,
            "source_threshold_id": source_threshold_id,
            "source_location": source_location,
            "dedup_status": dedup_status,
            "unknown_effect": is_unknown_effect,
        }
        unified_obs = Observation(
            category="effect",
            event="effect_observed",
            details=details,
            timestamp=timestamp,
            trace_id=trace_id,
        )
        self.all_observations.append(unified_obs)

    # ------------------------------------------------------------------
    # API: add general observation
    # ------------------------------------------------------------------
    def add_observation(
        self,
        category: str,
        event: str,
        details: Optional[Dict[str, Any]] = None,
        trace_id: Optional[str] = None,
        source_location: str = "",
        timestamp: str = "",
    ) -> str:
        """ثبت یک مشاهده عمومی و بازگرداندن observation_id."""
        if not self.enabled:
            return ""

        # ✅ B-1-PROP (Phase C): inherit run-scoped trace_id if not given
        # explicitly. Priority: explicit argument > _current_trace_id >
        # details['trace_id']. The details['trace_id'] fallback exists only
        # for standalone callers (no ambient run). It MUST NOT override the
        # run-scoped trace_id, because details['trace_id'] is often a
        # domain-local ID (e.g., FactorEvent.trace_id — a UUID), not the
        # run trace_id (sha256 prefix).
        if trace_id is None:
            trace_id = self._current_trace_id
        if trace_id is None and details and 'trace_id' in details:
            trace_id = details['trace_id']

        if details is None:
            details = {}

        if source_location:
            details['source_location'] = source_location

        if not timestamp:
            timestamp = datetime.now(timezone.utc).isoformat()

        obs = Observation(
            category=category,
            event=event,
            details=details,
            timestamp=timestamp,
            trace_id=trace_id,
        )
        self.general_observations.append(obs)
        self.all_observations.append(obs)
        logger.info(f"Runtime observation [{category}] {event}: {details}")
        return obs.observation_id

    # ------------------------------------------------------------------
    # Query methods
    # ------------------------------------------------------------------
    def get_observations(
        self,
        category: Optional[str] = None,
        event: Optional[str] = None,
    ) -> List[Observation]:
        """Returns observations filtered by category and/or event."""
        result = self.all_observations
        if category:
            result = [o for o in result if o.category == category]
        if event:
            result = [o for o in result if o.event == event]
        return result

    def get_all_observations(self) -> List[Observation]:
        return self.all_observations.copy()

    def to_dict_list(self) -> List[Dict[str, Any]]:
        return [obs.to_dict() for obs in self.all_observations]

    # ------------------------------------------------------------------
    # ✅ F‑32: Determinism Note
    # ------------------------------------------------------------------
    def get_determinism_note(self) -> Dict[str, Any]:
        """
        ✅ F‑32: تفکیک semantic از bitwise determinism.

        Returns:
            dict شامل semantic_deterministic, bitwise_identical, note.
        """
        return {
            "semantic_deterministic": True,
            "bitwise_identical": False,
            "note": (
                "Semantic outputs (score, risk, decision, effects) are deterministic "
                "for identical input + config. trace_id, observation_id, and timestamps "
                "are unique per run, so byte-level output is not identical."
            ),
            "unique_per_run_fields": [
                "trace_id",
                "observation_id",
                "timestamp",
                "analysis_date",
                "calculation_id",
            ],
            "deterministic_fields": [
                "final_score_canonical",
                "risk_score",
                "risk_level",
                "decision_grade",
                "recommendation",
                "effect_summary.total_applied_effect",
                "effect_summary.applied_count",
                "effect_summary.rejected_count",
            ],
        }

    # ------------------------------------------------------------------
    # ✅ F‑19: Runtime Manifest Summary
    # ------------------------------------------------------------------
    def build_manifest_summary(self) -> Dict[str, Any]:
        """
        ✅ F‑19: خلاصهٔ Manifest-ready از Runtime Collector.

        شامل: نسخه، شمارش‌ها، unknown counts، determinism_note.
        این متد برای درج در runtime_manifest در orchestrator استفاده می‌شود.
        """
        effect_health = self._compute_effect_health_summary()
        status_counts = effect_health.get("status_counts", {})

        return {
            "collector_version": MODULE_VERSION,
            "enabled": self.enabled,
            "total_observations": len(self.all_observations),
            "counts": {
                "threshold_observations": len(self.threshold_observations),
                "effect_observations": len(self.effect_observations),
                "general_observations": len(self.general_observations),
                "thresholds_evaluated": sum(1 for o in self.threshold_observations if o.evaluated),
                "thresholds_triggered": sum(1 for o in self.threshold_observations if o.triggered),
                "effects_applied": sum(1 for o in self.effect_observations if o.applied),
            },
            "unknown_counts": {
                "unknown_threshold_count": self._unknown_threshold_count,
                "unknown_effect_count": self._unknown_effect_count,
            },
            "effect_health_status_counts": status_counts,
            "validation_issues_count": len(self.validation_issues),
            "determinism_note": self.get_determinism_note(),
        }

    # ------------------------------------------------------------------
    # Consistency: threshold effect_executed vs effect observation applied
    # ------------------------------------------------------------------
    # P35 (F-1): effect types that are structural only. Their execution
    # is captured by observe_threshold; no observe_effect is expected.
    _STRUCTURAL_EFFECT_TYPES = frozenset({
        "branch_selection",
        "gate",
        "gate_boundary",
        "data_trust_gate",
        "stability_floor",
        "risk_level",
    })

    def verify_effect_execution_consistency(self) -> List[Dict[str, Any]]:
        issues = []
        for tob in self.threshold_observations:
            if not tob.effect_executed:
                continue
            if not tob.effect_id:
                issues.append({
                    "type": "threshold_effect_executed_without_effect_id",
                    "threshold_id": tob.threshold_id,
                    "source_location": tob.source_location,
                    "timestamp": tob.timestamp,
                })
                continue

            # P35 (F-1): skip structural-only effect types.
            _eff_def = EFFECT_LEDGER.get(tob.effect_id, {})
            if _eff_def.get("effect_type") in self._STRUCTURAL_EFFECT_TYPES:
                continue

            matching_effect_obs = [
                e for e in self.effect_observations
                if e.effect_id == tob.effect_id and e.applied
            ]
            if not matching_effect_obs:
                issues.append({
                    "type": "missing_effect_observation",
                    "threshold_id": tob.threshold_id,
                    "effect_id": tob.effect_id,
                    "threshold_effect_executed": True,
                    "source_location": tob.source_location,
                    "timestamp": tob.timestamp,
                })
        return issues

    # ------------------------------------------------------------------
    # Effect Health Summary
    # ------------------------------------------------------------------
    def _compute_effect_health_summary(self) -> Dict[str, Any]:
        observed_effect_ids = {o.effect_id for o in self.effect_observations}
        applied_effect_ids = {o.effect_id for o in self.effect_observations if o.applied}

        evaluated_threshold_ids = {
            o.threshold_id for o in self.threshold_observations if o.evaluated
        }
        triggered_threshold_ids = {
            o.threshold_id for o in self.threshold_observations if o.triggered
        }

        effect_health = {}

        for effect_id, effect in EFFECT_LEDGER.items():
            source_thresholds = effect.get("source_thresholds", [])

            if not source_thresholds:
                # J-2 FIX: pipeline_adjustment effects are intentionally
                # threshold-less (direct pipeline logic). Not ORPHAN.
                _effect_type = effect.get("effect_type", "")
                if _effect_type == "pipeline_adjustment":
                    status = "PIPELINE_DIRECT"
                else:
                    status = "ORPHAN"
            else:
                any_evaluated = any(tid in evaluated_threshold_ids for tid in source_thresholds)

                if effect_id in applied_effect_ids:
                    status = "APPLIED"
                elif effect_id in observed_effect_ids:
                    status = "OBSERVED_NOT_APPLIED"
                elif any(tid in triggered_threshold_ids for tid in source_thresholds):
                    # F-13c: distinguish real observer gap from by-design non-execution.
                    _f13c_triggered = [
                        tid for tid in source_thresholds
                        if tid in triggered_threshold_ids
                    ]
                    _f13c_any_executed = any(
                        o.effect_executed
                        for o in self.threshold_observations
                        if o.threshold_id in _f13c_triggered
                    )
                    if _f13c_any_executed:
                        status = "TRIGGERED_NOT_OBSERVED_REAL_GAP"
                    else:
                        status = "TRIGGERED_NOT_EXECUTED_BY_DESIGN"
                elif any_evaluated:
                    status = "EVALUATED_NOT_TRIGGERED"
                else:
                    status = "UNOBSERVED"

            effect_health[effect_id] = {
                "status": status,
                "source_thresholds": source_thresholds,
                "numeric_effect": effect.get("numeric_effect", False),
                "diagnostic_only": effect.get("diagnostic_only", False),
            }

        status_counts = {}
        for info in effect_health.values():
            status = info["status"]
            status_counts[status] = status_counts.get(status, 0) + 1

        # F-13c: umbrella for backward compatibility.
        # Consumers of status_counts["TRIGGERED_NOT_OBSERVED"] get the
        # combined count (REAL_GAP + BY_DESIGN). New consumers can read
        # the two split keys for the breakdown.
        status_counts["TRIGGERED_NOT_OBSERVED"] = (
            status_counts.get("TRIGGERED_NOT_OBSERVED_REAL_GAP", 0)
            + status_counts.get("TRIGGERED_NOT_EXECUTED_BY_DESIGN", 0)
        )
        status_counts["_F13C_SPLIT_AVAILABLE"] = True

        return {
            "effect_health": effect_health,
            "status_counts": status_counts,
            "total_effects_in_ledger": len(EFFECT_LEDGER),
        }

    # ------------------------------------------------------------------
    # Snapshot
    # ------------------------------------------------------------------
    def snapshot(self) -> Dict[str, Any]:
        consistency_issues = self.verify_effect_execution_consistency()
        triggered_threshold_ids = sorted(set(
            o.threshold_id for o in self.threshold_observations if o.triggered
        ))
        executed_effect_ids = sorted(set(
            o.effect_id for o in self.effect_observations if o.applied and o.effect_id
        ))

        effect_health = self._compute_effect_health_summary()

        return {
            "collector_version": MODULE_VERSION,  # ✅ F‑26
            "threshold_observations": [
                {
                    "threshold_id": o.threshold_id,
                    "metric": o.metric,
                    "operator": o.operator,
                    "threshold": o.configured_value,
                    "configured_value": o.configured_value,
                    "actual_value": o.observed_value,
                    "observed_value": o.observed_value,
                    "evaluated": o.evaluated,
                    "triggered": o.triggered,
                    "effect_executed": o.effect_executed,
                    "effect_id": o.effect_id,
                    "effect_value": o.effect_value,
                    "source_location": o.source_location,
                    "timestamp": o.timestamp,
                    "trace_id": o.trace_id,
                }
                for o in self.threshold_observations
            ],
            "effect_observations": [
                {
                    "effect_id": o.effect_id,
                    "source_threshold_ids": o.source_threshold_ids,
                    "target_layer": o.target_layer,
                    "target_field": o.target_field,
                    "operation": o.operation,
                    "expected_magnitude": o.expected_magnitude,
                    "observed_magnitude": o.observed_magnitude,
                    "applied": o.applied,
                    "numeric_impact": o.numeric_impact,
                    "source_location": o.source_location,
                    "timestamp": o.timestamp,
                    "dedup_status": o.dedup_status,
                    "trace_id": o.trace_id,
                    "unknown_effect": getattr(o, "unknown_effect", False),
                }
                for o in self.effect_observations
            ],
            "general_observations": [
                obs.to_dict() for obs in self.general_observations
            ],
            "all_observations": self.to_dict_list(),
            "summary": {
                "total_threshold_observations": len(self.threshold_observations),
                "total_effect_observations": len(self.effect_observations),
                "total_general_observations": len(self.general_observations),
                "total_all_observations": len(self.all_observations),
                "thresholds_evaluated": sum(1 for o in self.threshold_observations if o.evaluated),
                "thresholds_triggered": sum(1 for o in self.threshold_observations if o.triggered),
                "effects_executed": sum(1 for o in self.effect_observations if o.applied),
                "triggered_threshold_ids": triggered_threshold_ids,
                "executed_effect_ids": executed_effect_ids,
                "unknown_threshold_count": self._unknown_threshold_count,
                "unknown_effect_count": self._unknown_effect_count,
            },
            "effect_health_summary": effect_health,
            "validation_issues": self.validation_issues,
            "consistency_issues": consistency_issues,
            # F.1b: unique triggered threshold_ids + duplicate trigger events
            "unique_triggered_thresholds": sorted(self._triggered_threshold_ids),
            "duplicate_trigger_events": [
                {"threshold_id": _tid, "trigger_count": _cnt}
                for _tid, _cnt in sorted(self._threshold_trigger_counts.items())
                if _cnt > 1
            ],
            # ✅ E-2 (Phase B): runtime verification report (expected vs
            # observed vs applied) for every observed effect.
            "verification_report": self.verification_report(),
            # ✅ F‑32: درج determinism note در snapshot
            "determinism_note": self.get_determinism_note(),
            # FIX-01 (audit-2026-09-30): expose fallbacks registered
            # via fallback_contract.record_fallback() (which dynamically
            # creates self.fallbacks list on first call).
            "fallbacks": [
                fb.to_dict() if hasattr(fb, 'to_dict') else fb
                for fb in getattr(self, 'fallbacks', [])
            ],
        }

    # ------------------------------------------------------------------
    # Verification against Registry
    # ------------------------------------------------------------------
    def verify_thresholds(self) -> List[Dict[str, Any]]:
        """IMP-05 (audit-2026-09-30): bidirectional verification.

        Direction 1 (registry → observations):
            For each declared threshold, was it observed at runtime?

        Direction 2 (observations → registry):
            For each observed threshold_id, is it declared in the
            registry? Orphan observations (declared=False) are
            reported with `in_registry=False`.
        """
        verification_results: List[Dict[str, Any]] = []

        applied_effect_ids = {
            e.effect_id for e in self.effect_observations if e.applied and e.effect_id
        }

        # ── Direction 1: registry → observations ──
        for threshold_id, threshold in THRESHOLD_REGISTRY.items():
            observations = [
                o for o in self.threshold_observations
                if o.threshold_id == threshold_id
            ]

            if not observations:
                verification_results.append({
                    "threshold_id": threshold_id,
                    "in_registry": True,
                    "declared": threshold["status"].get("declared", False),
                    "code_found": threshold["status"].get("code_found", False),
                    "branch_reachable": threshold["status"].get("branch_reachable", False),
                    "runtime_observed": False,
                    "effect_observed": False,
                    "observations_count": 0,
                })
                continue

            evaluated_any = any(o.evaluated for o in observations)
            effect_id = threshold.get("effect_id", "")
            effect_observed = effect_id in applied_effect_ids

            verification_results.append({
                "threshold_id": threshold_id,
                "in_registry": True,
                "declared": threshold["status"].get("declared", False),
                "code_found": threshold["status"].get("code_found", False),
                "branch_reachable": threshold["status"].get("branch_reachable", False),
                "runtime_observed": evaluated_any,
                "effect_observed": effect_observed,
                "observations_count": len(observations),
                "effect_id": effect_id,
                "threshold_effect_executed_any": any(o.effect_executed for o in observations),
            })

        # ── Direction 2: observations → registry ──
        # Source A: explicit orphans in threshold_observations
        # (rare — observe_threshold currently early-returns for
        #  unknowns, but keep this loop for future-proofing).
        observed_ids = sorted(
            {o.threshold_id for o in self.threshold_observations}
        )
        emitted_orphan_ids = set()
        for tid in observed_ids:
            if tid in THRESHOLD_REGISTRY:
                continue
            n_obs = sum(
                1 for o in self.threshold_observations
                if o.threshold_id == tid
            )
            verification_results.append({
                "threshold_id": tid,
                "in_registry": False,
                "note": "Unknown threshold observed at runtime "
                        "(not declared in THRESHOLD_REGISTRY).",
                "observations_count": n_obs,
                "source": "threshold_observations",
            })
            emitted_orphan_ids.add(tid)

        # Source B: unknown-threshold attempts recorded in
        # validation_issues by observe_threshold() (canonical).
        for issue in self.validation_issues:
            if not isinstance(issue, dict):
                continue
            if issue.get("type") != "unknown_threshold":
                continue
            tid = issue.get("threshold_id")
            if not tid or tid in THRESHOLD_REGISTRY:
                continue
            if tid in emitted_orphan_ids:
                continue
            n_obs = sum(
                1 for i in self.validation_issues
                if isinstance(i, dict)
                and i.get("type") == "unknown_threshold"
                and i.get("threshold_id") == tid
            )
            verification_results.append({
                "threshold_id": tid,
                "in_registry": False,
                "note": "Unknown threshold observed at runtime "
                        "(not declared in THRESHOLD_REGISTRY).",
                "observations_count": n_obs,
                "source": "validation_issues",
            })
            emitted_orphan_ids.add(tid)

        return verification_results

    # ------------------------------------------------------------------
    # ✅ E-2: Runtime verification — expected vs observed vs applied
    # ------------------------------------------------------------------
    def verify_effect_applied(self, effect_id: str) -> Dict[str, Any]:
        """E-2: compare expected vs observed vs applied for one effect.

        FIX-02 (audit-2026-09-30): explicit 5-state classification.

        Status values:
            NO_OBSERVATION   — no observation recorded at all
            PASS             — both expected & applied present, delta ~ 0
            MISMATCH         — both present, delta != 0
            NOT_VERIFIABLE   — expected=None AND applied=None
            NO_APPLICATION   — expected present, applied=None
            NO_EXPECTATION   — expected=None, applied present
            INVALID_VALUES   — values present but non-numeric
        """
        effect_def = EFFECT_LEDGER.get(effect_id, {})
        expected = effect_def.get("magnitude")

        observations = [o for o in self.effect_observations
                        if getattr(o, "effect_id", None) == effect_id]
        if not observations:
            return {
                "status": "NO_OBSERVATION",
                "effect_id": effect_id,
                "expected": expected,
                "observed": None,
                "applied": None,
                "delta": None,
                "applied_flag": None,
                "source_location": None,
            }

        obs = observations[-1]
        observed = obs.observed_magnitude
        applied = observed if obs.applied else None
        applied_flag = bool(obs.applied)
        source_loc = obs.source_location

        # FIX-02: NOT_VERIFIABLE — neither side has a value.
        if expected is None and applied is None:
            return {
                "status": "NOT_VERIFIABLE",
                "reason": "expected_magnitude_missing_in_ledger",
                "effect_id": effect_id,
                "expected": None,
                "observed": observed,
                "applied": None,
                "delta": None,
                "applied_flag": applied_flag,
                "source_location": source_loc,
            }

        # FIX-02: NO_APPLICATION — declared but never applied.
        if expected is not None and applied is None:
            return {
                "status": "NO_APPLICATION",
                "reason": "effect_declared_but_not_applied",
                "effect_id": effect_id,
                "expected": expected,
                "observed": observed,
                "applied": None,
                "delta": None,
                "applied_flag": applied_flag,
                "source_location": source_loc,
            }

        # FIX-02: NO_EXPECTATION — applied without ledger magnitude.
        if expected is None and applied is not None:
            return {
                "status": "NO_EXPECTATION",
                "reason": "effect_applied_without_ledger_magnitude",
                "effect_id": effect_id,
                "expected": None,
                "observed": observed,
                "applied": applied,
                "delta": None,
                "applied_flag": applied_flag,
                "source_location": source_loc,
            }

        # FIX-26: runtime_multiplier magnitude is not a static scalar.
        # It is computed at execution time from a formula. Therefore it
        # cannot be compared against observed/applied statically; report
        # NOT_VERIFIABLE instead of INVALID_VALUES.
        if (isinstance(expected, dict)
                and expected.get("kind") == "runtime_multiplier"):
            return {
                "status": "NOT_VERIFIABLE",
                "reason": "runtime_multiplier_not_statically_verifiable",
                "effect_id": effect_id,
                "expected": expected,
                "observed": observed,
                "applied": applied,
                "delta": None,
                "applied_flag": applied_flag,
                "source_location": source_loc,
            }

        # FIX-#5 (app1): skip magnitude comparison for effects whose ledger
        # magnitude is in "score points" but whose observed runtime value is
        # the raw input. E.g. EFF_RISK_CFO_NEG has magnitude=12 (risk points)
        # but RiskEngine reports the raw CFO/Revenue ratio (-0.0679).
        # Comparing them produced a false MISMATCH. This block classifies
        # such pairs as NOT_COMPARABLE (a distinct status, not a bug).
        _eff_type = effect_def.get("effect_type")
        if _eff_type in ("risk", "confidence_modifier", "risk_modifier") \
                and isinstance(applied, (int, float)) \
                and not isinstance(applied, bool):
            return {
                "status": "NOT_COMPARABLE",
                "reason": "magnitude_semantics_differ_input_vs_score",
                "effect_id": effect_id,
                "effect_type": _eff_type,
                "expected": expected,
                "observed": observed,
                "applied": applied,
                "delta": None,
                "applied_flag": applied_flag,
                "source_location": source_loc,
            }

        # R1.4-A: schema-aware normalization for single-field structured
        # expectations (e.g. {"max_stars": 2}) observed as the scalar 2.
        # Multi-field dictionaries remain NOT_COMPARABLE rather than being
        # flattened or guessed.
        if isinstance(expected, dict) and not isinstance(applied, dict):
            _scalar_values = [v for v in expected.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
            if len(expected) == 1 and len(_scalar_values) == 1 and isinstance(applied, (int, float)) and not isinstance(applied, bool):
                expected = _scalar_values[0]
            else:
                return {
                    "status": "NOT_COMPARABLE",
                    "reason": "structured_expected_value_cannot_be_compared_to_scalar_observation",
                    "effect_id": effect_id,
                    "expected": expected,
                    "observed": observed,
                    "applied": applied,
                    "delta": None,
                    "applied_flag": applied_flag,
                    "source_location": source_loc,
                }

        # Both present — compare.
        # FIX-22: categorical (string) comparison for non-numeric effects
        # (classification labels, structural gates, diagnostic messages).
        if isinstance(expected, str) and isinstance(applied, str):
            # FIX-B (app4): handle composite expected strings like
            # "WEAK or NO_VERDICT" — if applied matches any option, PASS.
            # Previously EFF_GATE_WEAK_BOUNDARY was reported as MISMATCH
            # when applied="WEAK" and expected="WEAK or NO_VERDICT".
            _composite_pass = (expected == applied)
            if not _composite_pass and " or " in expected:
                _options = [o.strip() for o in expected.split(" or ")]
                _composite_pass = applied.strip() in _options
            if _composite_pass:
                return {
                    "status": "PASS",
                    "effect_id": effect_id,
                    "expected": expected,
                    "observed": observed,
                    "applied": applied,
                    "delta": None,
                    "applied_flag": applied_flag,
                    "source_location": source_loc,
                }
            return {
                "status": "MISMATCH",
                "effect_id": effect_id,
                "expected": expected,
                "observed": observed,
                "applied": applied,
                "delta": None,
                "applied_flag": applied_flag,
                "source_location": source_loc,
            }
        try:
            delta = float(applied) - float(expected)
        except (TypeError, ValueError):
            return {
                "status": "INVALID_VALUES",
                "effect_id": effect_id,
                "expected": expected,
                "observed": observed,
                "applied": applied,
                "delta": None,
                "applied_flag": applied_flag,
                "source_location": source_loc,
            }

        if abs(delta) <= 1e-6:
            return {
                "status": "PASS",
                "effect_id": effect_id,
                "expected": expected,
                "observed": observed,
                "applied": applied,
                "delta": delta,
                "applied_flag": applied_flag,
                "source_location": source_loc,
            }
        return {
            "status": "MISMATCH",
            "effect_id": effect_id,
            "expected": expected,
            "observed": observed,
            "applied": applied,
            "delta": delta,
            "applied_flag": applied_flag,
            "source_location": source_loc,
        }

    def verification_report(self) -> Dict[str, Any]:
        """E-2: verification report across all observed effects.

        FIX-02 (audit-2026-09-30): explicit per-status counts.
        Legacy counters (pass_count, info_count) kept as aliases for
        backward compatibility.
        """
        all_ids = sorted({getattr(o, "effect_id", None)
                          for o in self.effect_observations
                          if getattr(o, "effect_id", None)})

        checks = [self.verify_effect_applied(eid) for eid in all_ids]

        status_counts: Dict[str, int] = {}
        for c in checks:
            s = c.get("status", "UNKNOWN")
            status_counts[s] = status_counts.get(s, 0) + 1

        return {
            "checks": checks,
            "total_checked": len(checks),
            "status_counts": status_counts,
            # Canonical counters (FIX-02)
            "pass_count": status_counts.get("PASS", 0),
            "mismatch_count": status_counts.get("MISMATCH", 0),
            "not_verifiable_count": status_counts.get("NOT_VERIFIABLE", 0),
            "no_application_count": status_counts.get("NO_APPLICATION", 0),
            "no_expectation_count": status_counts.get("NO_EXPECTATION", 0),
            "invalid_values_count": status_counts.get("INVALID_VALUES", 0),
            "no_observation_count": status_counts.get("NO_OBSERVATION", 0),
            # Legacy alias (kept for backward compatibility)
            "info_count": status_counts.get("MISMATCH", 0),
        }

    # ------------------------------------------------------------------
    # Clear
    # ------------------------------------------------------------------
    def clear(self) -> None:
        self.threshold_observations.clear()
        self.effect_observations.clear()
        self.general_observations.clear()
        self.all_observations.clear()
        self.validation_issues.clear()
        self._unknown_threshold_count = 0
        self._unknown_effect_count = 0
        # F.1a: reset economic dedup index
        self._applied_economic_keys.clear()
        self._economic_duplicate_skipped = 0
        # F.1b: reset threshold trigger tracking
        self._triggered_threshold_ids.clear()
        self._threshold_trigger_counts.clear()
        # ✅ B-1-PROP: reset run-scoped trace_id to initial state
        self._current_trace_id = None
        # app58_fallback_clear: reset fallback list to prevent accumulation
        if hasattr(self, 'fallbacks'):
            try:
                self.fallbacks.clear()
            except Exception:
                self.fallbacks = []


# ----------------------------------------------------------------------
# Singleton
# ----------------------------------------------------------------------
_runtime_collector: Optional[RuntimeEvidenceCollector] = None


def get_runtime_collector() -> RuntimeEvidenceCollector:
    global _runtime_collector
    if _runtime_collector is None:
        _runtime_collector = RuntimeEvidenceCollector()
    return _runtime_collector


def reset_runtime_collector() -> None:
    global _runtime_collector
    if _runtime_collector is not None:
        _runtime_collector.clear()