# threshold_manager.py (v2.0.9 – F‑22 Strict Access + F‑40 Observations + F‑11 Effect Integrity)
"""
مدیریت فعال Threshold و Effect با قرارداد Backtestability.

تغییرات v2.0.9:
- F‑22: افزودن متدهای Strict Access:
    * get_threshold_strict(threshold_id) — بدون silent fallback
    * get_value_strict(threshold_id) — بدون default
    * کلاس‌های ThresholdNotFoundError, ThresholdConfigError
- F‑22: بهبود get_value() — لاگ warning هنگام استفاده از default
    به‌عنوان fallback (برای هشدار به توسعه‌دهنده).
- F‑40: افزودن get_threshold_value_with_observation() — خواندن Threshold
    با ثبت خودکار observation در runtime_collector.
- F‑11: افزودن check_effect_integrity() — بررسی وجود تمام effect_idهای
    ارجاع‌شده در effect_ledger.KNOWN_EFFECT_IDS.
- F‑25: افزودن list_legacy_thresholds() — شناسایی Thresholdهای Legacy.
- F‑40: MODULE_VERSION = "v2.0.9".

تغییرات v2.0.8 (حفظ‌شده):
- افزودن get_star_threshold_info, get_star_thresholds, get_gate_thresholds,
  get_thresholds_by_group, resolve_threshold برای یکپارچه‌سازی آستانه‌ها.
"""

from typing import Any, Dict, List, Optional, Callable
from threshold_registry import THRESHOLD_REGISTRY
from effect_ledger import EFFECT_LEDGER
from threshold_contract import (
    DecisionConstantType,
    ThresholdContract,
    EffectContract,
    BacktestabilityReport,
    OwnerLayer,
    EffectType,
    StaticEvidence,
    RuntimeEvidence,
    validate_no_contradictory_type,
    is_runtime_evidence_valid,
)
from runtime_evidence_collector import get_runtime_collector
from core_base import ConfigManager, ConfigValidationError
import logging

logger = logging.getLogger(__name__)

# ✅ F‑40: نسخه خود این فایل
MODULE_VERSION = "v2.0.9"


# =============================================================================
# ✅ F‑22: Exceptions برای دسترسی Strict
# =============================================================================
class ThresholdNotFoundError(Exception):
    """✅ F‑22: Raised when a requested threshold is not declared in the registry."""
    pass


class ThresholdConfigError(Exception):
    """✅ F‑22: Raised when threshold registry or config is unavailable/misconfigured."""
    pass


# app11d (shared immutable contracts): module-level cache. Populated
# on first ThresholdManager construction. Contents are pure functions
# of the immutable THRESHOLD_REGISTRY constant.
_SHARED_CONTRACTS_CACHE = None
_SHARED_METADATA_CACHE = None


class ThresholdManager:
    def __init__(self, runtime_collector=None, config=None):
        self.config = config if config is not None else ConfigManager.get_instance()
        self.threshold_registry = THRESHOLD_REGISTRY
        self.effect_ledger = EFFECT_LEDGER
        self.runtime_collector = runtime_collector if runtime_collector is not None else get_runtime_collector()

        # app11d (shared immutable contracts): _build_contracts() and
        # _build_metadata() are pure functions of THRESHOLD_REGISTRY
        # (a module-level constant). Six ThresholdManager instances are
        # created per pipeline.run, each rebuilding ~150 contracts.
        # Cache the immutable results once per process.
        #
        # Per-instance state (runtime_collector, _runtime_observations)
        # is NOT shared. The cache holds only pure derivations.
        global _SHARED_CONTRACTS_CACHE, _SHARED_METADATA_CACHE
        if _SHARED_CONTRACTS_CACHE is None:
            _SHARED_CONTRACTS_CACHE = self._build_contracts()
            _SHARED_METADATA_CACHE = self._build_metadata()
        self._contracts = _SHARED_CONTRACTS_CACHE
        self._metadata = _SHARED_METADATA_CACHE

        # ذخیره تمام مشاهدات Runtime برای هر Threshold
        self._runtime_observations: Dict[str, List[Any]] = {}

        # O-65 wiring (app39): run star threshold sync check at init.
        # Ensures config and registry agree on the 5 star boundaries.
        # Previously verify_star_threshold_sync() existed but was never
        # called anywhere (dead API per O-65 criticism). Now runs on
        # every pipeline run (via ~6 instances) as a warning-only check.
        try:
            _sync = self.verify_star_threshold_sync()
            if not _sync.get("synced"):
                _mm = _sync.get("mismatches", [])
                logger.warning(
                    "O-65: star threshold drift at ThresholdManager init: "
                    "%d mismatch(es). Call verify_star_threshold_sync() for details.",
                    len(_mm),
                )
        except Exception as _e:
            logger.debug("O-65: sync check failed (non-fatal): %s", _e)

    def _build_metadata(self) -> Dict[str, Dict[str, Any]]:
        """app11d: build threshold metadata dict (pure function).

        Extracted from __init__ so results can be cached once per
        process instead of rebuilt for every ThresholdManager instance.
        """
        meta: Dict[str, Dict[str, Any]] = {}
        for tid, raw in self.threshold_registry.items():
            meta[tid] = {
                "severity": raw.get("severity", "info"),
                "effect_type": raw.get("effect_type", "unknown"),
                "effect_magnitude": raw.get("effect_magnitude"),
                "industry_awareness": raw.get("industry_awareness", False),
                "regime_awareness": raw.get("regime_awareness", False),
                "calibration_status": raw.get("calibration_status", "uncalibrated"),
                "calibration_notes": raw.get("calibration_notes"),
                "band_low": raw.get("band_low"),
                "band_high": raw.get("band_high"),
                "is_multi_factor": raw.get("is_multi_factor", False),
                "dependent_thresholds": raw.get("dependent_thresholds", []),
                "group": raw.get("group", ""),
            }
        return meta

    def _build_contracts(self) -> Dict[str, ThresholdContract]:
        contracts = {}
        for tid, raw in self.threshold_registry.items():
            effect_id = raw.get("effect_id", "")
            contracts[tid] = ThresholdContract(
                constant_id=raw.get("id", tid),
                constant_type=DecisionConstantType.THRESHOLD,
                owner=raw.get("owner", ""),
                layer=raw.get("layer", ""),
                semantic_role=raw.get("semantic_role", ""),
                value=raw.get("value"),
                unit=raw.get("unit", ""),
                display_value=raw.get("display_value", ""),
                source=raw.get("source", {}),
                notes=raw.get("notes"),
                input_dependency=raw.get("input_dependency", []),
                historical_testable=raw.get("historical_testable", True),
                test_period=raw.get("test_period"),
                test_metric=raw.get("test_metric"),
                test_direction=raw.get("test_direction"),
                is_diagnostic_only=raw.get("is_diagnostic_only", False),
                condition=raw.get("condition", {}),
                effect_id=effect_id,
                duplicate_group=raw.get("duplicate_group", ""),
                static_evidence=StaticEvidence(
                    code_found=raw.get("status", {}).get("code_found", False),
                    file=raw.get("source", {}).get("file"),
                    symbol=raw.get("source", {}).get("symbol"),
                    line=raw.get("source", {}).get("line"),
                ),
                runtime_evidence=RuntimeEvidence(),
            )
        return contracts

    def get_threshold(self, threshold_id: str) -> Optional[ThresholdContract]:
        return self._contracts.get(threshold_id)

    # ======================================================================
    # ✅ F‑22: Strict Access (no silent fallback)
    # ======================================================================
    def get_threshold_strict(self, threshold_id: str) -> ThresholdContract:
        """
        ✅ F‑22: Retrieves a ThresholdContract or raises ThresholdNotFoundError.
        No silent fallback to None.
        """
        if not self._contracts:
            raise ThresholdConfigError("ThresholdManager has no contracts loaded.")
        contract = self._contracts.get(threshold_id)
        if contract is None:
            raise ThresholdNotFoundError(
                f"Threshold '{threshold_id}' is not declared in registry. "
                f"Add it to threshold_registry.py or fix the caller."
            )
        return contract

    def get_value_strict(self, threshold_id: str) -> Any:
        """
        ✅ F‑22: Retrieves the raw value of a threshold.
        Raises ThresholdNotFoundError if not declared.
        Raises ThresholdConfigError if star threshold is missing in config.
        """
        # Star thresholds از Config خوانده می‌شوند
        star_map = {
            "THR_STARS_FIVE": ("classification", "star_boundaries", "five"),
            "THR_STARS_FOUR": ("classification", "star_boundaries", "four"),
            "THR_STARS_THREE": ("classification", "star_boundaries", "three"),
            "THR_STARS_TWO": ("classification", "star_boundaries", "two"),
            "THR_STARS_ONE": ("classification", "star_boundaries", "one"),
        }
        if threshold_id in star_map:
            path = star_map[threshold_id]
            value = self.config.get(*path)
            if value is None:
                raise ThresholdConfigError(
                    f"Missing canonical star threshold value for {threshold_id} "
                    f"(expected classification.star_boundaries.{path[-1]})"
                )
            return value

        # سایر Thresholdها از Registry
        contract = self._contracts.get(threshold_id)
        if contract is None:
            raise ThresholdNotFoundError(
                f"Threshold '{threshold_id}' is not declared in registry."
            )
        return contract.value

    # ======================================================================
    # ✅ F‑40: Retrieval با ثبت Observation
    # ======================================================================
    def get_threshold_value_with_observation(
        self,
        threshold_id: str,
        actual_value: Optional[float] = None,
        source_location: str = "",
    ) -> Any:
        """
        ✅ F‑40: Retrieves a threshold and logs an observation.
        Applies operator evaluation if actual_value is provided.
        """
        value = self.get_value(threshold_id)
        if value is None:
            raise ThresholdNotFoundError(
                f"Threshold '{threshold_id}' could not be resolved."
            )

        # ✅ F‑40: ثبت Observation اگر collector موجود است
        if self.runtime_collector and hasattr(self.runtime_collector, "observe_threshold"):
            try:
                triggered = False
                if actual_value is not None:
                    info = self.threshold_registry.get(threshold_id, {})
                    operator = info.get("operator", ">")
                    evaluator = self._get_operator_evaluator()
                    triggered = evaluator(actual_value, operator, value)

                self.runtime_collector.observe_threshold(
                    threshold_id=threshold_id,
                    observed_value=actual_value,
                    evaluated=True,
                    triggered=triggered,
                    effect_executed=triggered,
                    effect_value=value,
                    source_location=source_location or "threshold_manager.get_threshold_value_with_observation",
                )
            except Exception as e:
                logger.warning(
                    "F‑40: failed to record observation for '%s': %s",
                    threshold_id, e
                )

        return value

    @staticmethod
    def _get_operator_evaluator() -> Callable[[Any, str, Any], bool]:
        """✅ F‑40: Local evaluator for operator comparisons."""
        def _evaluate(actual: Any, operator: str, threshold: Any) -> bool:
            try:
                if actual is None:
                    return False
                if operator == ">":
                    return float(actual) > float(threshold)
                elif operator == ">=":
                    return float(actual) >= float(threshold)
                elif operator == "<":
                    return float(actual) < float(threshold)
                elif operator == "<=":
                    return float(actual) <= float(threshold)
                elif operator == "==":
                    return actual == threshold
                elif operator == "!=":
                    return actual != threshold
                elif operator == "in":
                    return isinstance(threshold, (list, tuple, set)) and actual in threshold
                elif operator == "not_in":
                    return isinstance(threshold, (list, tuple, set)) and actual not in threshold
                else:
                    return False
            except (TypeError, ValueError):
                return False
        return _evaluate

    # ======================================================================
    # Original get_value (backward compatibility — با warning بهبودیافته)
    # ======================================================================
    def get_value(self, threshold_id: str, default: Any = None) -> Any:
        """
        ✅ F‑22 (بهبود): اگر Threshold پیدا نشود، warning صریح ثبت می‌شود.
        اگر default هم داده نشود، None برمی‌گردد.
        """
        # Star Threshold: خواندن از Config
        star_map = {
            "THR_STARS_FIVE": ("classification", "star_boundaries", "five"),
            "THR_STARS_FOUR": ("classification", "star_boundaries", "four"),
            "THR_STARS_THREE": ("classification", "star_boundaries", "three"),
            "THR_STARS_TWO": ("classification", "star_boundaries", "two"),
            "THR_STARS_ONE": ("classification", "star_boundaries", "one"),
        }
        if threshold_id in star_map:
            path = star_map[threshold_id]
            value = self.config.get(*path)
            if value is None:
                raise ConfigValidationError(
                    f"Missing canonical star threshold value for {threshold_id} "
                    f"(expected classification.star_boundaries.{path[-1]})"
                )
            return value

        # سایر Thresholdها از Registry
        t = self.get_threshold(threshold_id)
        if t is not None and t.value is not None:
            return t.value

        # ✅ F‑22: لاگ صریح وقتی default استفاده می‌شود
        if default is not None:
            logger.warning(
                "F‑22: Threshold '%s' not found in registry or value is None; using default=%r. "
                "Add it to threshold_registry.py to avoid silent fallback.",
                threshold_id, default,
            )
        else:
            logger.warning(
                "F‑22: Threshold '%s' not found in registry or value is None; returning None.",
                threshold_id,
            )

        # PATCH-08: record silent fallback as runtime observation for audit
        if self.runtime_collector is not None and hasattr(self.runtime_collector, "add_observation"):
            try:
                self.runtime_collector.add_observation(
                    category="threshold_fallback",
                    event="silent_default_used",
                    details={
                        "threshold_id": threshold_id,
                        "default_value": default,
                        "source_location": "threshold_manager.get_value",
                    },
                )
            except Exception:
                # observability must never break resolution
                pass

        return default

    def get_effect(self, effect_id: str) -> Optional[EffectContract]:
        raw = self.effect_ledger.get(effect_id)
        if not raw:
            return None
        verification = raw.get("verification", {})
        expected_keys = {"code_found", "file", "symbol", "line", "source_location"}
        missing_keys = [k for k in expected_keys if k not in verification]
        if missing_keys:
            logger.warning(
                "Effect '%s' verification is missing keys: %s; defaults will be used.",
                effect_id,
                missing_keys,
            )
        return EffectContract(
            effect_id=raw.get("effect_id", effect_id),
            effect_type=raw.get("effect_type", ""),
            owner=raw.get("owner", ""),
            target_layer=raw.get("target_layer", ""),
            target_field=raw.get("target_field", ""),
            operation=raw.get("operation"),
            magnitude=raw.get("magnitude"),
            source_thresholds=raw.get("source_thresholds", []),
            diagnostic_only=raw.get("diagnostic_only", False),
            numeric_effect=raw.get("numeric_effect", False),
            verification=verification,
            notes=raw.get("notes"),
            double_count_group=raw.get("double_count_group", ""),
            historical_testable=raw.get("historical_testable", True),
            depends_on=raw.get("depends_on", []),
            test_metric=raw.get("test_metric"),
            test_period=raw.get("test_period"),
            static_evidence=StaticEvidence(
                code_found=verification.get("code_found", False),
                file=verification.get("file"),
                symbol=verification.get("symbol"),
                line=verification.get("line"),
                source_location=verification.get("source_location"),
            ),
            runtime_evidence=RuntimeEvidence(),
        )

    def get_all_thresholds(self) -> List[ThresholdContract]:
        return list(self._contracts.values())

    def get_metadata(self, threshold_id: str) -> Optional[Dict[str, Any]]:
        return self._metadata.get(threshold_id)

    def list_uncalibrated_thresholds(self) -> List[str]:
        return [tid for tid, meta in self._metadata.items() if meta["calibration_status"] == "uncalibrated"]

    def get_thresholds_by_severity(self, severity: str) -> List[str]:
        return [tid for tid, meta in self._metadata.items() if meta["severity"] == severity]

    def get_thresholds_by_layer(self, layer: str) -> List[str]:
        return [tid for tid, contract in self._contracts.items() if contract.layer == layer]

    def get_threshold_boundaries(self, metric: str) -> List[Dict[str, Any]]:
        boundaries = []
        for tid, contract in self._contracts.items():
            if contract.input_dependency and metric in contract.input_dependency:
                if contract.input_dependency[0] == metric:
                    boundaries.append({
                        "id": tid,
                        "operator": contract.condition.get("operator", ""),
                        "value": contract.value,
                    })
        try:
            boundaries.sort(key=lambda x: float(x["value"]))
        except (TypeError, ValueError):
            pass
        return boundaries

    # ======================================================================
    # NEW METHODS FOR THRESHOLD INTEGRATION (v2.0.8 preserved)
    # ======================================================================
    def get_thresholds_by_group(self, group_name: str) -> Dict[str, Any]:
        if not isinstance(self.threshold_registry, dict):
            if hasattr(self.threshold_registry, "get_thresholds_by_group"):
                raw_group = self.threshold_registry.get_thresholds_by_group(group_name)
            else:
                logger.warning("threshold_registry is not a dict and lacks get_thresholds_by_group method.")
                return {}
        else:
            raw_group = {}
            for tid, raw in self.threshold_registry.items():
                if raw.get("group") == group_name:
                    raw_group[tid] = raw.get("value")
            if not raw_group:
                for tid, meta in self._metadata.items():
                    if meta.get("group") == group_name:
                        raw_group[tid] = self.get_value(tid)

        resolved = {}
        for name, default_value in raw_group.items():
            resolved[name] = self.resolve_threshold(name, group=group_name, default=default_value)
        return resolved

    def resolve_threshold(self, name: str, group: str = None, default: float = None) -> float:
        value = self.get_value(name, default=None)
        if value is None:
            value = default
        return value

    def get_star_thresholds(self) -> List[float]:
        """
        Returns the resolved star thresholds.
        Note: Since star thresholds in the registry don't have 'group'='STARS',
        we fall back to reading directly from config for reliability.
        """
        star_ids = ["THR_STARS_ONE", "THR_STARS_TWO", "THR_STARS_THREE",
                    "THR_STARS_FOUR", "THR_STARS_FIVE"]
        values = []
        for sid in star_ids:
            try:
                v = self.get_value(sid)
                if isinstance(v, (int, float)):
                    values.append(float(v))
            except Exception as e:
                logger.warning("Star threshold '%s' failed: %s", sid, e)
        if not values:
            # Fallback صریح
            return [30.0, 40.0, 45.0, 50.0, 70.0]
        return sorted(values)

    def get_star_threshold_info(self) -> Dict[str, Any]:
        return {
            "threshold_family": "STARS",
            "runtime_resolved": True,
            "thresholds": self.get_star_thresholds(),
            "source": "threshold_registry",
        }

    def get_config_registry_consistency(self) -> Dict[str, Any]:
        """PATCH-36 (ISSUE-24): report inconsistency between registry and config.

        Compares a small set of known aliases between the two sources.
        Audit-only; nothing is changed.
        """
        aliases = {
            "THR_GATE_FULL": ("pipeline", "gate", "full_threshold"),
            "THR_GATE_CONDITIONAL": ("pipeline", "gate", "conditional_threshold"),
            "THR_GATE_WEAK_BOUNDARY": ("pipeline", "gate", "weak_threshold"),
            "THR_STABILITY_FACTOR_MIN": ("confidence_manager", "stability_factor_min"),
        }
        mismatches = []
        checked = 0
        for rid, cpath in aliases.items():
            rv = self.get_value(rid, default=None)
            try:
                cv = self.config.get(*cpath, default=None)
            except Exception:
                cv = None
            if rv is None or cv is None:
                continue
            checked += 1
            try:
                if abs(float(rv) - float(cv)) > 1e-6:
                    mismatches.append({
                        "registry_id": rid,
                        "config_path": ".".join(cpath),
                        "registry_value": float(rv),
                        "config_value": float(cv),
                    })
            except (TypeError, ValueError):
                mismatches.append({
                    "registry_id": rid,
                    "config_path": ".".join(cpath),
                    "registry_value": rv,
                    "config_value": cv,
                    "note": "non-numeric comparison skipped",
                })
        return {
            "checked_count": checked,
            "mismatch_count": len(mismatches),
            "mismatches": mismatches,
        }

    def verify_star_threshold_sync(self) -> Dict[str, Any]:
        """O-65 FIX (app35, 2026-10-19): verify config and registry agree.

        Two sources of truth exist for star boundaries:
          - ConfigManager: classification.star_boundaries.{five,four,three,two,one}
          - THRESHOLD_REGISTRY: THR_STARS_{FIVE,FOUR,THREE,TWO,ONE}

        get_star_thresholds() reads registry; get_value("THR_STARS_*") reads
        config. If they diverge silently, different APIs return different
        values. This method compares both and returns a mismatch report.

        Call manually or via system_preflight to detect drift.
        """
        config_paths = {
            5: ("classification", "star_boundaries", "five"),
            4: ("classification", "star_boundaries", "four"),
            3: ("classification", "star_boundaries", "three"),
            2: ("classification", "star_boundaries", "two"),
            1: ("classification", "star_boundaries", "one"),
        }
        registry_ids = {
            5: "THR_STARS_FIVE",
            4: "THR_STARS_FOUR",
            3: "THR_STARS_THREE",
            2: "THR_STARS_TWO",
            1: "THR_STARS_ONE",
        }
        mismatches = []
        for star in (5, 4, 3, 2, 1):
            try:
                config_val = self.config.get(*config_paths[star], default=None)
            except Exception:
                config_val = None
            registry_id = registry_ids[star]
            raw = self.threshold_registry.get(registry_id)
            registry_val = raw.get("value") if isinstance(raw, dict) else None
            if config_val is None or registry_val is None:
                mismatches.append({"star": star, "config_value": config_val, "registry_value": registry_val, "reason": "missing"})
                continue
            try:
                if abs(float(config_val) - float(registry_val)) > 1e-6:
                    mismatches.append({"star": star, "config_value": config_val, "registry_value": registry_val, "reason": "mismatch"})
            except (TypeError, ValueError):
                mismatches.append({"star": star, "config_value": config_val, "registry_value": registry_val, "reason": "non_numeric"})
        return {"synced": len(mismatches) == 0, "checked": 5, "mismatches": mismatches}

    def get_gate_thresholds(self) -> Dict[str, float]:
        """Returns the thresholds for decision gates (FULL, CONDITIONAL, WEAK, NO_VERDICT)."""
        gate_ids = {
            "FULL": "THR_GATE_FULL",
            "CONDITIONAL": "THR_GATE_CONDITIONAL",
            "WEAK": "THR_GATE_WEAK_BOUNDARY",
            "NO_VERDICT": "THR_GATE_WEAK_BOUNDARY",
        }
        result = {}
        for key, tid in gate_ids.items():
            try:
                v = self.get_value(tid)
                if isinstance(v, (int, float)):
                    result[key] = float(v)
            except Exception:
                pass
        # Fallback
        if len(result) < 4:
            logger.warning("GATE thresholds incomplete; using fallback defaults.")
            return {"FULL": 0.65, "CONDITIONAL": 0.5, "WEAK": 0.4, "NO_VERDICT": 0.4}
        return result

    # ======================================================================
    # ✅ F‑11: Effect Integrity Check
    # ======================================================================
    def check_effect_integrity(self) -> Dict[str, Any]:
        """
        ✅ F‑11: بررسی می‌کند که تمام effect_idهای ارجاع‌شده در Thresholdها
        در effect_ledger تعریف شده‌اند.

        Returns:
            dict با کلیدهای:
            - total_referenced: تعداد کل effect_idهای یگانه ارجاع‌شده
            - missing: لیست effect_idهایی که در Ledger نیستند
            - diagnostic_only_with_effect: لیست Thresholdهایی که
              is_diagnostic_only=True ولی effect_id غیر None دارند
            - ok: True اگر همه چیز سالم باشد
        """
        missing = []
        diagnostic_only_with_effect = []
        referenced = set()

        try:
            import effect_ledger as effect_ledger_mod
            known = getattr(effect_ledger_mod, "KNOWN_EFFECT_IDS", None)
            if known is None and hasattr(effect_ledger_mod, "is_known_effect"):
                # fallback: استفاده از is_known_effect در query
                known = None
        except ImportError:
            known = None
            logger.warning("F‑11: effect_ledger not importable; cannot check integrity.")

        for tid, raw in self.threshold_registry.items():
            effect_id = raw.get("effect_id")
            if not effect_id:
                continue
            referenced.add(effect_id)

            # بررسی وجود در Ledger
            if known is not None:
                if effect_id not in known:
                    missing.append({"threshold_id": tid, "effect_id": effect_id})
            else:
                # fallback: پرس‌وجوی مستقیم از EFFECT_LEDGER
                if effect_id not in self.effect_ledger:
                    missing.append({"threshold_id": tid, "effect_id": effect_id})

            # بررسی diagnostic-only با effect_id غیر None (احتمال ناسازگاری)
            if raw.get("is_diagnostic_only", False) and effect_id:
                # این حالت ممکن است OK باشد (مثل EFF_GROWTH_STABILITY_LOW_RISK)
                # ولی گاهی نشان‌دهندهٔ ناسازگاری است. فقط گزارش می‌کنیم.
                diagnostic_only_with_effect.append({
                    "threshold_id": tid,
                    "effect_id": effect_id,
                    "notes": raw.get("notes", ""),
                })

        return {
            "total_referenced": len(referenced),
            "missing": missing,
            "diagnostic_only_with_effect": diagnostic_only_with_effect,
            "ok": len(missing) == 0,
        }

    # ======================================================================
    # ✅ F‑25: Legacy Threshold Detection
    # ======================================================================
    def list_legacy_thresholds(self, used_thresholds: Optional[List[str]] = None) -> List[str]:
        """
        ✅ F‑25: شناسایی Thresholdهایی که در Registry هستند ولی در کد استفاده نمی‌شوند.

        Args:
            used_thresholds: لیست Thresholdهای استفاده‌شده در کد (اگر None،
                             از threshold_registry.sync_registry_with_code استفاده می‌شود).

        Returns:
            لیست threshold_idهایی که در Registry تعریف شده‌اند ولی در کد نیستند.
        """
        if used_thresholds is None:
            # تلاش برای scan خودکار
            try:
                import threshold_registry as tr_mod
                if hasattr(tr_mod, "scan_code_for_thresholds"):
                    import os
                    used = tr_mod.scan_code_for_thresholds(os.getcwd())
                    used_thresholds = list(used)
                else:
                    return []
            except Exception as e:
                logger.warning("F‑25: cannot scan code for thresholds: %s", e)
                return []

        declared = set(self.threshold_registry.keys())
        used = set(used_thresholds)
        legacy = sorted(declared - used)
        return legacy

    # ======================================================================
    # Existing methods (v2.0.8 and earlier — preserved)
    # ======================================================================
    def update_runtime_evidence_from_collector(self):
        if not self.runtime_collector:
            return
        observations_attr = getattr(self.runtime_collector, "threshold_observations", None)
        if observations_attr is None:
            logger.warning("Runtime collector does not provide 'threshold_observations'; skipping evidence update.")
            return
        self._runtime_observations.clear()
        for threshold_id, contract in self._contracts.items():
            observations = [
                o for o in observations_attr
                if getattr(o, "threshold_id", None) == threshold_id
            ]
            if not observations:
                continue

            self._runtime_observations[threshold_id] = observations

            evaluated_any = any(getattr(o, "evaluated", False) for o in observations)
            triggered_any = any(getattr(o, "triggered", False) for o in observations)
            effect_executed_any = any(getattr(o, "effect_executed", False) for o in observations)
            observed_values = [getattr(o, "observed_value", None) for o in observations if getattr(o, "observed_value", None) is not None]
            effect_values = [getattr(o, "effect_value", None) for o in observations if getattr(o, "effect_value", None) is not None]

            contract.runtime_evidence = RuntimeEvidence(
                evaluated=evaluated_any,
                triggered=triggered_any,
                effect_executed=effect_executed_any,
                observed_value=observed_values[-1] if observed_values else None,
                effect_value=effect_values[-1] if effect_values else None,
            )

            if not is_runtime_evidence_valid(contract.runtime_evidence):
                logger.warning(
                    "Invalid runtime evidence for threshold '%s': evaluated=%s, triggered=%s, effect_executed=%s",
                    threshold_id,
                    contract.runtime_evidence.evaluated,
                    contract.runtime_evidence.triggered,
                    contract.runtime_evidence.effect_executed,
                )

    def get_runtime_observations(self, threshold_id: str) -> List[Any]:
        return self._runtime_observations.get(threshold_id, [])

    def validate_consistency(self, strict: bool = False) -> List[str]:
        issues = []
        valid_layers = {layer.value for layer in OwnerLayer}
        valid_effect_types = {et.value for et in EffectType}

        contradictory = validate_no_contradictory_type(self._contracts)
        issues.extend(contradictory)

        for t in self._contracts.values():
            errors = t.validate()
            issues.extend(errors)

            # PATCH-DEFECT-1.2b: skip empty effect_id (None or "") —
            # diagnostic-only thresholds are legal. Reporting a second
            # "unknown effect" error here duplicates the message already
            # produced by ThresholdContract.validate().
            if not t.effect_id:
                continue

            effect = self.get_effect(t.effect_id)
            if effect is None:
                issues.append(
                    f"Threshold '{t.constant_id}' references unknown effect_id '{t.effect_id}'"
                )
                continue

            # FIX-05 (audit-2026-09-30): run EffectContract.validate()
            # and collect its errors into the same issue list.
            effect_errors = effect.validate()
            issues.extend(effect_errors)

            if not effect.owner:
                issues.append(f"Effect '{effect.effect_id}' has no owner")

            if isinstance(effect.effect_type, EffectType):
                effect_type_value = effect.effect_type.value
            else:
                effect_type_value = effect.effect_type

            if effect_type_value not in valid_effect_types:
                issues.append(
                    f"Effect '{effect.effect_id}' has invalid type '{effect.effect_type}'"
                )

            if t.constant_id not in effect.source_thresholds:
                msg = f"Reverse reference mismatch: '{t.constant_id}' -> '{effect.effect_id}'"
                if strict:
                    issues.append(msg)
                else:
                    logger.warning(msg)

            if not is_runtime_evidence_valid(t.runtime_evidence):
                issues.append(
                    f"Threshold '{t.constant_id}' has inconsistent runtime evidence: "
                    f"evaluated={t.runtime_evidence.evaluated}, "
                    f"triggered={t.runtime_evidence.triggered}, "
                    f"effect_executed={t.runtime_evidence.effect_executed}"
                )

        all_effect_ids = {t.effect_id for t in self._contracts.values() if t.effect_id}
        for eid in self.effect_ledger:
            if eid not in all_effect_ids:
                msg = f"Orphan effect: '{eid}' is not referenced by any Threshold"
                if strict:
                    issues.append(msg)
                else:
                    logger.warning(msg)

        return issues

    def audit_backtestability(self) -> BacktestabilityReport:
        report = BacktestabilityReport()
        report.total_thresholds = len(self._contracts)

        for t in self._contracts.values():
            if t.is_diagnostic_only:
                report.diagnostic_only_count += 1
                continue

            effect = self.get_effect(t.effect_id) if t.effect_id else None
            is_testable = True

            if not t.historical_testable:
                is_testable = False
                report.missing_historical_testable.append(t.constant_id)

            if not t.input_dependency:
                is_testable = False
                report.missing_input_dependency.append(t.constant_id)

            if not t.effect_id:
                is_testable = False
                report.missing_effect_id.append(t.constant_id)
            elif effect is None:
                is_testable = False
                report.missing_effect_id.append(t.constant_id)
            elif not effect.owner:
                is_testable = False
                report.missing_effect_owner.append(t.constant_id)

            if not t.test_metric:
                is_testable = False
                report.missing_test_metric.append(t.constant_id)

            if not t.test_period:
                is_testable = False
                report.missing_test_period.append(t.constant_id)

            if is_testable:
                report.testable_thresholds += 1
            else:
                report.non_testable_thresholds.append(t.constant_id)

        return report

    def get_runtime_summary(self) -> Dict[str, Any]:
        evaluated_count = 0
        triggered_count = 0
        effect_executed_count = 0

        for contract in self._contracts.values():
            if contract.runtime_evidence.evaluated:
                evaluated_count += 1
            if contract.runtime_evidence.triggered:
                triggered_count += 1
            if contract.runtime_evidence.effect_executed:
                effect_executed_count += 1

        return {
            "evaluated": evaluated_count,
            "triggered": triggered_count,
            "effect_executed": effect_executed_count,
            "observation_count": sum(len(obs) for obs in self._runtime_observations.values()),
        }

    def get_dedup_groups(self) -> Dict[str, List[str]]:
        groups = {}
        for t in self._contracts.values():
            groups.setdefault(t.duplicate_group, []).append(t.constant_id)
        return groups

    def get_potential_double_count_groups(self) -> List[str]:
        groups = self.get_dedup_groups()
        risky = []
        for group, threshold_ids in groups.items():
            numeric_count = 0
            for tid in threshold_ids:
                contract = self.get_threshold(tid)
                if not contract:
                    continue
                raw_effect = self.effect_ledger.get(contract.effect_id)
                if raw_effect and raw_effect.get("numeric_effect"):
                    numeric_count += 1
            if numeric_count > 1:
                risky.append(group)
        return risky


# =============================================================================
# Self-Test (اختیاری)
# =============================================================================
if __name__ == "__main__":
    print(f"ThresholdManager v{MODULE_VERSION}")
    tm = ThresholdManager()
    print(f"Total thresholds: {len(tm.get_all_thresholds())}")

    # F-22 strict test
    try:
        tm.get_value_strict("THR_NONEXISTENT")
        print("❌ F-22 strict should have raised!")
    except ThresholdNotFoundError:
        print("✅ F-22 strict access works (raised ThresholdNotFoundError)")

    # F-11 effect integrity
    integrity = tm.check_effect_integrity()
    print(f"\n✅ F-11 effect integrity: ok={integrity['ok']}, "
          f"referenced={integrity['total_referenced']}, "
          f"missing={len(integrity['missing'])}")
    if integrity['missing']:
        for m in integrity['missing'][:5]:
            print(f"   ⚠️ {m['threshold_id']} → {m['effect_id']}")

    # F-25 legacy detection (بدون scan، لیست خالی)
    legacy = tm.list_legacy_thresholds(used_thresholds=list(tm.threshold_registry.keys()))
    print(f"\n✅ F-25 legacy check: {len(legacy)} unused thresholds")