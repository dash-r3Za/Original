# orchestrator.py (v3.113-R14.86 – shared Universe Run ID and Snapshot provenance)
"""
Orchestrator خروجی FIS – نسخه ۳.۱۱۳-R14.86

اصلاحات این نسخه (R14.50):
- PATCH-67: افزودن peer_engine به MODULE_VERSIONS_FALLBACK (Phase 66-P).
- PATCH-67: هم‌راستاسازی orchestrator در fallback با MODULE_VERSION واقعی (R14.50).

اصلاحات نسخه ۳.۹۲-R14.32 (حفظ‌شده):
- F‑40: به‌روزرسانی MODULE_VERSIONS_FALLBACK با ۱۱ نسخه جدید + threshold_manager
- F‑19: افزودن runtime_evidence_summary به runtime_manifest از build_manifest_summary()
- F‑33: افزودن scoring_method_info به runtime_manifest از ScoreEngine.get_scoring_method_info()
- F‑19: افزودن decision_contract_version به manifest

اصلاحات نسخه ۳.۹۲-R14.31 (حفظ‌شده):
- F‑42: unified_warnings_dict_warning_ids
- F‑05: گارد combined.level
- F‑14: np.ndarray support

اصلاحات نسخه ۳.۹۲-R14.30 (حفظ‌شده):
- F‑40 Phase 1: Dynamic Module Version Provenance

اصلاحات نسخه ۳.۹۲-R14.29 (حفظ‌شده):
- رفع P0: decision_grade mismatch
"""

import copy
import logging
import uuid
import hashlib
import json
import math
import unicodedata
import numpy as np

from typing import List, Dict, Optional, Any, Tuple, Callable
from datetime import datetime, timezone
from dataclasses import asdict, is_dataclass, fields

from core_base import (
    RawStockData, AnalysisResult, ConfigManager, NormalizedStockData,
    FISError, DataContractViolationError, MissingRequiredDataError,
    FieldCategory, make_serializable, WarningType,  # PATCH-29
    SYSTEM_BUILD_ID  # F.0d
)
from pipeline import Pipeline
from utils import normalize_risk_level, is_valid_risk_level
from reporting_utils import build_flag_audit, build_score_waterfall
from decision_contract import recommendation_to_grade
from threshold_manager import ThresholdManager
from confidence_manager import ConfidenceManager
# PATCH-S02: canonical semantic schema version
try:
    from output_contract import (
        SEMANTIC_SCHEMA_VERSION as _SEMANTIC_SCHEMA_VERSION,
        OUTPUT_SERIALIZATION_SCHEMA_VERSION as _OUTPUT_SERIALIZATION_SCHEMA_VERSION,
    )
except ImportError:
    _SEMANTIC_SCHEMA_VERSION = "1.0"
    _OUTPUT_SERIALIZATION_SCHEMA_VERSION = "1.0"

logger = logging.getLogger(__name__)

# ✅ F‑40: نسخه خود این فایل
# app139: patch history (post-v3.100)
#   v3.101-R14.70  + app130..app133 (db_path + symbol enrichment in
#                   all four history-based helpers: trend, trend_audit,
#                   rank_trajectory, sector_rank_trajectory)
MODULE_VERSION = "v3.122-R14.95-B2.14-PERIOD-IDENTITY-PROPAGATION"  # B2.10: parent analysis run ID + common-weight cross-industry peer ranking

SCORE_FIELDS = ("final_score", "final_score_canonical")

ALLOWED_DECISION_GATES = {"full", "conditional", "weak", "no_verdict", "unknown"}

CLASSIFICATION_LABEL_MAP = {
    "Near Buy": "near_buy",
    "Watchlist": "watchlist",
    "Hold": "hold",
    "Neutral": "neutral",
    "Risk": "risk",
    "near_buy": "near_buy",
    "watchlist": "watchlist",
    "hold": "hold",
    "neutral": "neutral",
    "risk": "risk",
}

INVALID_SYMBOLS = {'nan', 'null', 'none', '', 'undefined', 'na'}


def _build_serialized_unit_contract(raw_data, normalized_data):
    """Build an auditable unit contract from the exact rules used by normalization.

    `unit_contract` remains a flat field -> effective input-unit map for
    backward compatibility. `unit_contract_details` carries the rule,
    override, raw value, and normalized value without guessing units.
    """
    try:
        from field_rules import get_input_unit_contract
        rules = get_input_unit_contract()
    except Exception as exc:
        return {}, {
            "schema": "FIS_INPUT_UNIT_CONTRACT/v1",
            "status": "UNAVAILABLE",
            "reason": type(exc).__name__ + ": " + str(exc),
            "fields": {},
        }

    def _value(obj, name):
        if isinstance(obj, dict):
            return obj.get(name)
        return getattr(obj, name, None)

    overrides = _value(raw_data, "input_unit_overrides") or {}
    if not isinstance(overrides, dict):
        overrides = {}
    flat = {}
    details = {}
    for name, spec in rules.items():
        if not isinstance(spec, dict):
            continue
        expected = spec.get("input_unit") or spec.get("unit_type") or "unknown"
        override = overrides.get(name)
        effective = override if override is not None else expected
        flat[name] = effective
        raw_value = _value(raw_data, name)
        normalized_value = _value(normalized_data, name)
        details[name] = {
            "expected_input_unit": expected,
            "effective_input_unit": effective,
            "canonical_unit": spec.get("canonical_unit", "unknown"),
            "required": bool(spec.get("required", False)),
            "override_applied": override is not None,
            "raw_value_present": raw_value is not None,
            "raw_value": raw_value,
            "normalized_value": normalized_value,
        }

    invalid_overrides = {
        k: v for k, v in overrides.items()
        if k not in rules or v not in ("percent", "ratio", "absolute", "raw")
    }
    details_payload = {
        "schema": "FIS_INPUT_UNIT_CONTRACT/v1",
        "status": "INVALID_OVERRIDE" if invalid_overrides else "COMPLETE",
        "override_count": len(overrides),
        "invalid_overrides": invalid_overrides,
        "fields": details,
        "rule_source": "field_rules.get_input_unit_contract",
        "normalization_source": "SmartDataManager._normalize_field_units",
    }
    return flat, details_payload

# F1-1-m2c: MODULE_VERSIONS_FALLBACK removed.
# Single source of truth is each module's own MODULE_VERSION.
# Use build_module_versions() to read them.


# F1-1-m2a: canonical module name list (single source of truth for iteration)
# Do NOT derive this from MODULE_VERSIONS_FALLBACK — that dict is deprecated.
MODULE_REGISTRY_NAMES = [
    "core_base",
    "field_rules",
    "analyzers",
    "engines_part1",
    "engines_part2",
    "pipeline",
    "orchestrator",
    "confidence_manager",
    "internal_validator",
    "narrative_engine",
    "derived_metrics",
    "economic_regime_engine",
    "bubble_risk_engine",
    "pre_priced_growth_engine",
    "growth_quality_engine",
    "real_growth_engine",
    "factor_registry",
    "deduplication_engine",
    "threshold_registry",
    "effect_ledger",
    "threshold_contract",
    "threshold_manager",
    "runtime_evidence_collector",
    "score_engine",
    "data_validator",
    "decision_contract",
    "reporting_utils",
    "interaction_engine",
    "fallback_contract",
    "utils",
    "peer_engine",
    "universe_snapshot",
    # F.0b: previously missing modules (active in runtime or projection)
    "contracts",
    "decision_attribution",
    "narrative_consistency",
    "output_contract",
    "score_attribution",
    # R1 / app13b: 15 runtime modules added to close registry gap
    # B-04 (app12): GUI-only modules removed from build_module_versions
    # so pipeline does not depend on tkinter. See GUI_MODULES below.
    "analysis_summary",
    "patch23_output_integrity",
    "comparison_session",
    "contract_registry",
    "convention_registry",
    "data_sufficiency",
    "decision_engine",
    "decision_features",
    "industry_profile",
    "metric_registry",
    "proof_chain",
    "trend_engine",
    "relative_trend_engine",
    "history_store",
    "mode_a_score_attribution",
    "business_trend_score_v3_2",
    # B2.10: cross-industry ranking support modules
    "common_weight_scoring",
    "score_selection_engine",
    # B2.12: evidence-only audit for the three deferred comparison axes
    "fis_three_axis_audit",
]

# B-04 (app12): GUI-only modules. Excluded from build_module_versions
# so pipeline does not require tkinter. Can be inspected separately.
GUI_MODULES = [
    "gui_app",
    "analysis_summary_renderer",
    "gui_analysis",
    "gui_core",
    "gui_display",
    "gui_helpers",
]
_MODULE_LIST = MODULE_REGISTRY_NAMES

# F.0b: role annotation for provenance vs execution distinction.
# Default role (when a module is absent from this dict) is "core_runtime".
#   core_runtime    — actively used by the pipeline on every run
#   projection_only — used by GUI / Mode A projection, not by pipeline
#   contract        — schema/contract owner, imported by runtime
MODULE_ROLES = {
    "contracts": "contract",
    "output_contract": "contract",
    "decision_attribution": "core_runtime",
    "narrative_consistency": "core_runtime",
    "score_attribution": "projection_only",
    "mode_a_score_attribution": "projection_only",
    "business_trend_score_v3_2": "projection_only",
    # R1 / app13b: explicit roles for the 15 newly-added registry entries
    "analysis_summary": "projection_only",
    "patch23_output_integrity": "projection_only",
    "analysis_summary_renderer": "projection_only",
    "comparison_session": "projection_only",
    "contract_registry": "contract",
    "convention_registry": "contract",
    "data_sufficiency": "contract",
    "decision_engine": "core_runtime",
    "decision_features": "core_runtime",
    "industry_profile": "core_runtime",
    "metric_registry": "contract",
    "proof_chain": "contract",
    "trend_engine": "core_runtime",
    "relative_trend_engine": "core_runtime",
    "history_store": "core_runtime",
    "common_weight_scoring": "core_runtime",
    "score_selection_engine": "core_runtime",
    "fis_three_axis_audit": "projection_only",
}


# =============================================================================
# ✅ F‑42: Safe Extraction of Warning IDs from Unified Warnings Structure
# =============================================================================
def unified_warnings_dict_warning_ids(unified_warnings_data) -> list:
    """
    F‑42: Extracts warning IDs from unified warnings structure.
    Handles dict, list, or None safely.

    Priority:
      1. Explicit 'warning_ids' key (dict)
      2. 'major_warnings' list (extract warning_id / id from each entry)
      3. 'major_warning_ids' key (dict)
      4. Top-level list of warnings
    """
    if not unified_warnings_data:
        return []

    warning_ids = []

    if isinstance(unified_warnings_data, dict):
        if "warning_ids" in unified_warnings_data:
            ids = unified_warnings_data["warning_ids"]
            if isinstance(ids, list):
                warning_ids.extend(ids)
        major = unified_warnings_data.get("major_warnings", [])
        if isinstance(major, list):
            for w in major:
                if isinstance(w, dict):
                    wid = w.get("warning_id") or w.get("id")
                    if wid:
                        warning_ids.append(wid)
                elif isinstance(w, str):
                    warning_ids.append(w)
        if "major_warning_ids" in unified_warnings_data:
            ids = unified_warnings_data["major_warning_ids"]
            if isinstance(ids, list):
                warning_ids.extend(ids)
    elif isinstance(unified_warnings_data, list):
        for w in unified_warnings_data:
            if isinstance(w, dict):
                wid = w.get("warning_id") or w.get("id")
                if wid:
                    warning_ids.append(wid)
            elif isinstance(w, str):
                warning_ids.append(w)

    return list(dict.fromkeys(warning_ids))


# =============================================================================
# F‑40 Phase 1: Dynamic Module Version Provenance
# =============================================================================
def build_module_versions(strict: bool = False) -> Dict[str, str]:
    """
    F-40 / F1-1-m2c: Reads MODULE_VERSION from each module dynamically.

    No fallback dict. Single source of truth is each module's MODULE_VERSION.

    strict=True: raises ProvenanceError if any module:
        - lacks MODULE_VERSION
        - cannot be imported
        - raises any error during inspection
    strict=False: missing modules get "unknown"; errors get "<error>: <Type>".
    """
    import importlib
    versions: Dict[str, str] = {}
    missing: List[str] = []

    for name in _MODULE_LIST:
        try:
            mod = importlib.import_module(name)
            declared = getattr(mod, "MODULE_VERSION", None)

            if declared is None:
                missing.append(name)
                versions[name] = "unknown"
                if strict:
                    raise ProvenanceError(
                        f"F-40: module '{name}' has no MODULE_VERSION. "
                        f"Add MODULE_VERSION to the module or call with strict=False."
                    )
            else:
                versions[name] = declared
        except ProvenanceError:
            raise
        except ImportError as e:
            if strict:
                raise ProvenanceError(
                    f"F-40: module '{name}' could not be imported: "
                    f"{e.__class__.__name__}: {e}"
                )
            versions[name] = f"import_error: {e.__class__.__name__}"
            logger.warning("F‑40: import failed for '%s': %s", name, e)
        except Exception as e:
            if strict:
                raise ProvenanceError(
                    f"F-40: unexpected error for module '{name}': "
                    f"{e.__class__.__name__}: {e}"
                )
            versions[name] = f"error: {e.__class__.__name__}"
            logger.error("F‑40: unexpected error for '%s': %s", name, e)

    if missing and not strict:
        logger.info(
            "F-40: %d module(s) lack MODULE_VERSION: %s",
            len(missing), missing,
        )

    return versions


def build_module_fingerprints() -> Dict[str, str]:
    """G-03: SHA256[:16] of each module's source file.

    Complements build_module_versions() with content-level identity.
    Two modules can share a version string but differ in bytes; this
    function proves byte-level code identity.
    """
    import os as _os_g03
    import hashlib as _hl_g03
    _fps = {}
    for _name in MODULE_REGISTRY_NAMES:
        _fname = _name + ".py"
        try:
            if _os_g03.path.isfile(_fname):
                with open(_fname, "rb") as _f:
                    _fps[_name] = _hl_g03.sha256(_f.read()).hexdigest()[:16]
            else:
                _fps[_name] = "file_missing"
        except Exception:
            _fps[_name] = "unavailable"
    return _fps


def _canonical_calculation_hash(*, system_build_id, config_version, schema_version,
                                input_hash, config_hash, annual_inflation,
                                module_versions, contract_versions_hash):
    """Return a deterministic SHA-256 identity for calculation semantics.

    Volatile execution timestamps, trace IDs and output payloads are excluded.
    Missing required provenance yields None rather than a misleading hash.
    """
    required = (system_build_id, config_version, schema_version, input_hash,
                config_hash, module_versions, contract_versions_hash)
    if any(v in (None, "", "unavailable", "unknown") for v in required):
        return None
    payload = {
        "schema": "fis_calculation_hash/v1",
        "system_build_id": system_build_id,
        "config_version": int(config_version),
        "schema_version": schema_version,
        "input_hash": input_hash,
        "config_hash": config_hash,
        "annual_inflation": annual_inflation,
        "module_versions": module_versions,
        "contract_versions_hash": contract_versions_hash,
    }
    try:
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False,
                             default=make_serializable).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()
    except Exception as exc:
        logger.warning("calculation_hash unavailable: %s", type(exc).__name__)
        return None


def build_runtime_manifest(
    config: Dict[str, Any],
    config_version: int,
    annual_inflation: float,
    trace_id: Optional[str] = None,
    calculation_id: Optional[str] = None,
    input_hash: Optional[str] = None,
    config_hash: Optional[str] = None,
    analysis_run_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    F‑40: Builds a full Runtime Manifest for provenance tracking.
    PATCH-A6: config_hash is now passed in by the caller (from
    result.config_hash, computed once in pipeline.py) to ensure
    a single source of truth across all report sections.
    If not provided, fallback uses SHA256 (aligned with pipeline)
    instead of the previous MD5 to keep the algorithm consistent.
    """
    if config_hash is None:
        # PATCH-A6: aligned with pipeline.py canonical algorithm (sha256)
        try:
            config_hash = hashlib.sha256(
                json.dumps(make_serializable(config), sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()[:16]
        except Exception:
            config_hash = "unavailable"

    try:
        from threshold_registry import REGISTRY_VERSION as TRV
    except (ImportError, AttributeError):
        TRV = None

    try:
        from effect_ledger import LEDGER_VERSION as ELV
    except (ImportError, AttributeError):
        ELV = None

    if not TRV:
        try:
            import threshold_registry
            TRV = getattr(threshold_registry, "MODULE_VERSION", "unknown")
        except ImportError:
            TRV = "unknown"

    if not ELV:
        try:
            import effect_ledger
            ELV = getattr(effect_ledger, "MODULE_VERSION", "unknown")
        except ImportError:
            ELV = "unknown"

    _module_versions = build_module_versions()
    _contract_versions_hash = _get_contract_versions_hash_safe()
    _calculation_hash = _canonical_calculation_hash(
        system_build_id=SYSTEM_BUILD_ID,
        config_version=config_version,
        schema_version=config.get("input_schema_version", "ratio_input"),
        input_hash=input_hash,
        config_hash=config_hash,
        annual_inflation=annual_inflation,
        module_versions=_module_versions,
        contract_versions_hash=_contract_versions_hash,
    )
    return {
        "system_version": f"FIS v{config_version}",
        "system_build_id": SYSTEM_BUILD_ID,
        "config_version": config_version,
        "config_hash": config_hash,
        "schema_version": config.get("input_schema_version", "ratio_input"),
        # PATCH-S02 (§17.6): distinguish semantic vs serialization schema
        "semantic_schema_version": _SEMANTIC_SCHEMA_VERSION,
        "output_serialization_schema_version": _OUTPUT_SERIALIZATION_SCHEMA_VERSION,
        "annual_inflation": annual_inflation,
        "annual_inflation_unit": "ratio",
        # PATCH23 / FIS-056: distinguish the entered value from a verified
        # public statistical series. Do not invent an as-of date or source.
        "annual_inflation_source": "user_input_from_gui",
        "annual_inflation_entered_at_utc": datetime.now(timezone.utc).isoformat(),
        "annual_inflation_as_of": None,
        "annual_inflation_source_series_id": None,
        "annual_inflation_provenance_status": "UNVERIFIED_USER_INPUT",
        "threshold_registry_version": TRV,
        "effect_ledger_version": ELV,
        "modules": _module_versions,
        "module_fingerprints": build_module_fingerprints(),  # G-03
        "module_roles": dict(MODULE_ROLES),  # F.0b
        "execution_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "trace_id": trace_id,
        "calculation_id": calculation_id,
        "input_hash": input_hash,
        "contract_versions_hash": _contract_versions_hash,  # P1-01: REPRODUCTION_KEY
        "calculation_hash": _calculation_hash,
        "calculation_hash_schema": "fis_calculation_hash/v1",
        "analysis_run_id": analysis_run_id,
        "manifest_version": "1.1",
        # PATCH-31: explicit version contract (ISSUE-37)
        "version_contract": {
            "system_version_is_config_version": True,
            "module_versions_are_independent": True,
            "note": (
                "System version = config_version. Module versions evolve "
                "independently and do not need to match the system version. "
                "Do NOT assume FIS v53 implies all modules are v53."
            ),
        },
    }


class ProvenanceError(FISError):
    """Raised when version provenance validation fails in strict mode."""
    pass


def _get_contract_versions_hash_safe():
    """P1-01: safe wrapper around contract_registry.compute_contract_versions_hash."""
    try:
        from contract_registry import compute_contract_versions_hash
        return compute_contract_versions_hash()
    except Exception as _e:
        logger.warning("P1-01: contract_versions_hash unavailable: %s", _e)
        return "unavailable"


def _deduplicate_risk(result_dict: dict) -> None:
    """P1-1j: حذف risk_components تکراری از risk.risk_details."""
    risk = result_dict.get("risk")
    if not isinstance(risk, dict):
        return

    # risk.risk_details → risk_details (top-level)
    # فقط اگر top-level موجود باشد، نسخه‌ی داخل risk را حذف می‌کنیم
    if isinstance(result_dict.get("risk_details"), dict):
        risk.pop("risk_details", None)

    # risk.risk_components → top-level risk_components
    if isinstance(result_dict.get("risk_components"), list):
        risk.pop("risk_components", None)


def _compact_growth_details(details: dict) -> dict:
    """P1-1j: compact growth details — حذف duplication."""
    if not isinstance(details, dict):
        return details

    out = {}
    # فیلدهای سطح بالا
    for k in ("pre_quality_score", "quality_score", "dynamic_q_weight",
              "dynamic_q_weight_candidate_not_applied", "rg3", "rg9"):
        if details.get(k) is not None:
            out[k] = details[k]

    # B2.10: preserve the explicit quality/stability separation contract.
    qdiag = details.get("growth_quality_score_diagnostic")
    if isinstance(qdiag, dict):
        out["growth_quality_score_diagnostic"] = {
            k: qdiag.get(k) for k in (
                "status", "score", "candidate_weight_not_applied",
                "applied_to_growth_score", "separate_risk_source"
            ) if k in qdiag
        }

    # quality_details: حذف trace تکراری
    qd = details.get("quality_details")
    if isinstance(qd, dict):
        qd_compact = {}
        for k in ("quality_score", "consistency_score", "trend_score",
                  "persistence_score", "confidence_score"):
            if qd.get(k) is not None:
                qd_compact[k] = qd[k]
        if qd_compact:
            out["quality_details"] = qd_compact

    # growth_trace: فقط ۳ فیلد ضروری
    gt = details.get("growth_trace")
    if isinstance(gt, dict):
        gt_compact = {}
        for k in ("pre_quality_score", "final_growth", "penalty_rate",
                  "quality_weight_candidate_not_applied", "quality_component_applied"):
            if gt.get(k) is not None:
                gt_compact[k] = gt[k]
        if gt_compact:
            out["growth_trace"] = gt_compact

    # B2.10: preserve inflation-window semantics and the provisional 9m assumption.
    rgs = details.get("real_growth_semantics")
    if isinstance(rgs, dict) and rgs:
        out["real_growth_semantics"] = rgs

    # Negative-growth penalty evaluation status must survive compaction so
    # missing 3m/9m horizons are visible in the final output artifact.
    ngp = details.get("negative_growth_penalty")
    if isinstance(ngp, dict):
        ngp_compact = {}
        for k in ("status", "missing_horizons", "reference_source", "avg_growth", "penalty_rate",
                  "penalty_factor", "impact"):
            if k in ngp:
                ngp_compact[k] = ngp[k]
        if ngp_compact:
            out["negative_growth_penalty"] = ngp_compact

    # real_growth: preserve confirmed/provisional real growth and stability diagnostics.
    rg = details.get("real_growth")
    if isinstance(rg, dict):
        rg_compact = {}
        for k in ("real_revenue_growth_3m", "real_revenue_growth_5m", "real_revenue_growth_9m",
                  "real_production_growth", "real_sales_volume_growth",
                  "real_growth_stability_score", "real_growth_dispersion_score"):
            if rg.get(k) is not None:
                rg_compact[k] = rg[k]
        if rg_compact:
            out["real_growth"] = rg_compact

    # حذف کامل: growth_consistency_trace (تکراری با quality_details.trace)
    # حذف کامل: growth_quality (تکراری با quality_details)
    # حذف کامل: growth_source_mapping, growth_input_sources, growth_mapping_validation
    # حذف کامل: anomaly_policy

    # diagnostic: حفظ (لازم برای explainability)
    if details.get("diagnostic"):
        out["diagnostic"] = details["diagnostic"]

    return out


def _compact_full_trace(trace: list) -> list:
    """P1-1i: compact full_trace steps — 6 essential fields only."""
    if not isinstance(trace, list):
        return trace
    KEEP = ("stage", "before", "after", "delta", "reason_code", "factor_id")
    out = []
    for step in trace:
        if not isinstance(step, dict):
            continue
        compact = {}
        for k in KEEP:
            v = step.get(k)
            if v is not None:
                compact[k] = v
        if compact:
            out.append(compact)
    return out


def _compact_calc_entry(entry: dict) -> dict:
    """P1-1h: compact a calculation_traces entry — essential fields only."""
    if not isinstance(entry, dict):
        return entry

    out = {}

    sub = entry.get("sub_calculations")
    if isinstance(sub, dict):
        out["sub_calculations"] = {
            k: _compact_calc_entry({"calculation": v}).get("calculation", v)
            for k, v in sub.items()
            if isinstance(v, dict)
        }

    calc = entry.get("calculation")
    if not isinstance(calc, dict):
        return out

    c = {}

    if calc.get("metric_key"):
        c["metric"] = calc["metric_key"]
    if calc.get("method"):
        c["method"] = calc["method"]

    if calc.get("input_value") is not None:
        c["input"] = calc["input_value"]
    elif calc.get("value") is not None:
        c["input"] = calc["value"]

    for k in ("midpoint", "steepness", "threshold", "min_val", "max_val"):
        if calc.get(k) is not None:
            c[k] = calc[k]

    if calc.get("sigmoid_input") is not None:
        c["sigmoid_input"] = calc["sigmoid_input"]
    if calc.get("sigmoid_output") is not None:
        c["sigmoid_output"] = calc["sigmoid_output"]
    if calc.get("distance_from_reference") is not None:
        c["distance"] = calc["distance_from_reference"]

    if calc.get("branch"):
        c["branch"] = calc["branch"]

    if calc.get("score") is not None:
        c["final"] = calc["score"]
    elif calc.get("final_score") is not None:
        c["final"] = calc["final_score"]

    if calc.get("raw_score") is not None:
        c["raw_score"] = calc["raw_score"]

    if calc.get("clamp_applied"):
        c["clamped"] = True
    if calc.get("cap_applied"):
        c["capped"] = True
    if calc.get("cap_value") is not None:
        c["cap"] = calc["cap_value"]
    elif calc.get("cap") is not None:
        c["cap"] = calc["cap"]

    if calc.get("formula_id"):
        c["formula_id"] = calc["formula_id"]
    # Patch 3 v2: preserve calibration provenance (was being dropped)
    for _cf in ("actual_midpoint_source", "actual_steepness_source", "calibration_used"):
        _v = calc.get(_cf)
        if _v is not None:
            c[_cf] = _v

    if calc.get("output_min_score") is not None:
        c["min_score"] = calc["output_min_score"]
    if calc.get("output_max_score") is not None:
        c["max_score"] = calc["output_max_score"]

    if isinstance(calc.get("base"), dict):
        c["base"] = _compact_calc_entry({"calculation": calc["base"]}).get("calculation", calc["base"])

    if isinstance(calc.get("components"), dict):
        c["components"] = {
            k: _compact_calc_entry({"calculation": v}).get("calculation", v)
            for k, v in calc["components"].items()
            if isinstance(v, dict)
        }

    if isinstance(calc.get("weights"), dict):
        c["weights"] = calc["weights"]

    if calc.get("components_present"):
        c["components"] = calc["components_present"]
    if calc.get("components_count") is not None:
        c["components_count"] = calc["components_count"]

    out["calculation"] = c
    return out


def _build_empty_result(
    symbol: str,
    error_msg: str,
    annual_inflation: float = 0.4,
    failure_stage: str = "unknown",
    warnings: list = None,
    lineage: dict = None,
    partial_data: dict = None,
    config_version: int = 52,
    runtime_module_versions: dict = None,  # ✅ PATCH-05b
    session_id: Optional[str] = None,  # app2b
) -> dict:
    trace_id = str(uuid.uuid4())
    # ✅ PATCH-05b: اگر snapshot داده نشده، یک‌بار بساز
    # (فقط به‌عنوان fallback برای standalone calls)
    if runtime_module_versions is None:
        runtime_module_versions = build_module_versions(strict=False)
    out = {
        "status": "error",
        "analysis_valid": False,
        "metadata": {
            "symbol": symbol,
            "report_generated_at": datetime.now(timezone.utc).isoformat(),
            "version": f"FIS v{config_version}",
            "annual_inflation": annual_inflation,
            "annual_inflation_unit": "ratio",
            "error": error_msg,
            "failure_stage": failure_stage,
            "trace_id": trace_id,
            "calculation_id": trace_id,
            "config_hash": None,
            "input_hash": None,
            "session_id": session_id,  # app2b
        },
        "input_data": {},
        "data_pipeline": {
            "input": {},
            "normalized": {
                "warnings": warnings or [],
                "lineage": lineage or {},
                "anomaly_details": [],
            },
        },
        "derived_metrics": {},
        "derived_metrics_trace": {},
        "module_scores": {},
        "evidence_score": None,
        "evidence_breakdown": {},
        "policy_modifiers": {},
        "dynamic_weights": {},
        "interaction": {
            "interaction_score": None,
            "interaction_missing": True,
            "cross_penalties": [],
            "causal_chains": [],
            "affects_score": False,
            "role": "explanation_only",
        },
        "flags": [],
        "flag_counts": {
            "total": 0,
            "positive": 0,
            "negative": 0,
            "informational": 0,
            "diagnostic": 0,
            "critical": 0,
            "major": 0,
            "minor": 0,
            "active_flags_count": 0,
        },
        "active_flags": [],
        "flag_inventory": [],
        "score_waterfall": [],
        "confidence": {
            "confidence_score": None,
            "confidence_breakdown": {},
            "conviction": None,
            "stability": None,
            "data_trust": None,
            "confidence_trace": {},
            "data_trust_trace": {},
            "conviction_scale": "0_1",
            "confidence_scale": "0_100",
        },
        "conviction_trace": {},
        "risk": {
            "absolute_risk": None,
            "risk_level": "unknown",
            "risk_details": {},
            "fundamental": {
                "level": "unknown",
                "score": None,
                "description": "Financial/economic risk that directly affects score"
            },
            "data": {
                "level": None,
                "score": None,
                "diagnostic_only": True,
                "included_in_fundamental_risk": False,
                "description": "Data quality risk; does not directly affect score"
            },
        },
        "risk_payload": {
            "fundamental": {"score": None, "level": "unknown"},
            "data": {"level": None, "score": None, "diagnostic_only": True, "included_in_fundamental_risk": False},
            "combined": {"score": None, "level": "unknown"},
            "risk_components": [],
        },
        "risk_components": [],
        "data_risk": {
            "level": None,
            "score": None,
            "diagnostic_only": True,
            "included_in_fundamental_risk": False,
            "description": "Data quality risk; does not directly affect score"
        },
        "classification": {
            "label": "error",
            "membership": 0,
            "memberships": {},
            "conflicts": [],
            "classification_basis": None,
            "classification_status": "error",
        },
        "constraints": {
            "constraint_trace": [],
            "max_stars": None,
            "constraint_applied": False,
        },
        "score_pipeline": {
            "base_evidence": None,
            "after_policy": None,
            "after_interaction": None,
            "after_flags": None,
            "after_risk": None,
            "raw_final_score": None,
            "final_score": None,
            "final_score_canonical": None,
            "constraint_applied": False,
        },
        "final_decision": {
            "final_score": None,
            "final_score_canonical": None,
            "canonical_recommendation": None,
            "display_recommendation": None,
            "recommendation": None,
            "recommendation_source": "error",
            "decision_grade": "خطا",
            "stars_display": "",
            "stars_count": None,
            "blocked_reasons": [],
            "limiting_reasons": [],
            "decision_usable": False,
            "trace_id": trace_id,
            "calculation_id": trace_id,
            "effect_summary": {},
            "runtime_evidence": {},
            "decision_strength": None,
            "recommendation_qualifier": None,
        },
        "decision_state": None,
        "diagnostics": {
            "score_integrity": {
                "status": "error",
                "canonical_score": None,
                "mismatches": [],
            }
        },
        "calibration": {},
        "config_snapshot": {},
        "full_trace": [],
        "score_trail": [],
        "narrative": {
            "executive_summary": f"تحلیل ناموفق: {error_msg}"
        },
        "breadth": {
            "score": None,
            "modules_above_60": None,
            "modules_above_50": None,
            "total_modules": None,
            "eligible_modules": None,
            "description": "خطا",
        },
        "decision_trace": None,
        "opportunity_state": {},
        "causal_audit": {},
        "eligibility_trace": [],
        "input_fate": {},
        "error_details": partial_data if partial_data else {},
        "factor_double_counting_audit": {},
        "anomalies": [],
        "model_policy": {},
        "decision_reliability": {
            "conviction": None,
            "confidence": None,
            "gate": "unknown",
            "decision_usable": False,
            "stability": None,
            "data_trust": None,
            "description": "How reliable the final decision is"
        },
        "decision_confidence": {
            "score": None,
            "gate": "unknown",
            "decision_usable": False,
            "full_conviction": False,
            "gate_description": "Analysis failed",
            "source": "error",
        },
        "drivers": [],
        "data_quality": {
            "trust": None,
            "trace": {},
            "warning_reconciliation_policy": None,
            "major_warning_ids": [],
            "consistency_warnings_count": 0,
        },
        "runtime_evidence": {},
        "effect_summary": {},
        "threshold_verification": [],
        "risk_summary": {
            "scored_risk_level": "unknown",
            "diagnostic_risk_levels": [],
        },
        "regime_audit": {},
        "star_basis": {
            "score": None,
            "score_thresholds": {
                "5": None,
                "4": None,
                "3": None,
                "2": None,
                "1": None,
            },
            "cap": None,
            "cap_reason": [],
            "effective_stars": None,
        },
        "stars_basis": {
            "threshold_family": "STARS",
            "runtime_resolved": False,
            "thresholds": [0, 45, 55, 65, 75],
            "source": "threshold_registry",
        },
        "decision_context": {
            "opportunity_state": {},
            "confidence_gate": "unknown",
            "decision_usable": False,
            "limiting_reasons": [],
            "gate_rule": {
                "gate": "unknown",
                "threshold": None,
                "decision_usable": False,
                "reason_code": "UNKNOWN",
                "resolved_from": "config_or_threshold",
            },
            "data_risk_gate_policy": "unknown",
            "data_risk_gate_applied": False,
            "data_risk_warning": None,
        },
        "top_positive": [],
        "top_negative": [],
        "key_risks": [],
        "fallbacks": [],
        "provenance": {
            "version": "",
            "system_build_id": SYSTEM_BUILD_ID,  # F.0f
            "config_version": None,
            "trace_id": trace_id,
            "calculation_id": trace_id,
            "input_hash": None,
            "config_hash": None,
            "module_versions": runtime_module_versions,  # ✅ PATCH-05b
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
        "runtime_manifest": {
            "system_version": f"FIS v{config_version}",
            "system_build_id": SYSTEM_BUILD_ID,
            "config_version": config_version,
            "config_hash": None,
            "schema_version": "ratio_input",
            "threshold_registry_version": "unknown",
            "effect_ledger_version": "unknown",
            "modules": build_module_versions(strict=False),
            "execution_timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "trace_id": trace_id,
            "calculation_id": trace_id,
            "input_hash": None,
            "calculation_hash": None,
            "calculation_hash_schema": "fis_calculation_hash/v1",
            "analysis_run_id": trace_id,
            "manifest_version": "1.1",
            "error": error_msg,
        },
        # ── PATCH-DEFECT-CONFIRMED-04: complete empty-result schema ──
        # These 9 fields exist on the success path in _result_to_dict.
        # Adding them here ensures shape-consistent consumers can
        # operate on the error path without KeyError.
        "decision_impact_summary": {
            "score_affected_by": [],
            "score_affected_count": 0,
            "star_cap_applied_by": [],
            "star_cap_count": 0,
            "recommendation_changed_by": [],
            "recommendation_change_count": 0,
            "note": "empty result: analysis did not complete",
        },
        "score_snapshot": {
            "schema_version": "1.1",
            "semantic_schema_version": None,
            "symbol": symbol,
            "final_score": None,
            "raw_score": None,
            "config_hash": None,
            "config_version": config_version,
            "weight_regime_hash": "unavailable",
            "effective_weights": {},
            "regime": "unknown",
            "inflation_regime": "unknown",
            "recommendation": None,
            "risk_level": "unknown",
            "version": f"FIS v{config_version}",
            "note": "empty result: analysis did not complete",
        },
        "rank_context": {
            "available": False,
            "market_rank": None,
            "market_percentile": None,
            "sector_rank": None,
            "note": "empty result: analysis did not complete",
        },
        "comparable_score_context": {
            "weight_regime_hash": "unavailable",
            "weights": {},
            "note": "empty result: analysis did not complete",
        },
        "decision_attribution": {
            "base_score": None,
            "final_score": None,
            "score_delta_total": None,
            "stage_deltas": {},
            "decision_inputs": {},
            "decision_output": {},
            "decision_changed_by": [],
            "separation_note": "empty result: analysis did not complete",
        },
        "data_sufficiency": {
            "status": "not_evaluated",
            "sufficient": False,
            "reason": "analysis_failed_before_sufficiency_evaluation",
        },
        "proof_chain": {},
        # P2-05: attachment status markers so consumers can
        # distinguish "not attempted" (analysis failed)
        # from attached / exception.
        "data_sufficiency_attachment": {
            "status": "not_attempted",
            "reason": "analysis_failed",
            "error": None,
        },
        "proof_chain_attachment": {
            "status": "not_attempted",
            "reason": "analysis_failed",
            "error": None,
        },
        # app25 (Phase 5): shape-consistent comparison_integrity.
        # Pre-app25 the error path was missing this key entirely,
        # so a consumer reading result["comparison_integrity"] on a
        # failed analysis raised KeyError. The success path always
        # emits it (even if only as an envelope). Restored here.
        "comparison_integrity": {
            "status": "not_computed",
            "score": None,
            "reason": "analysis_failed_before_comparison_integrity",
            "components": {},
            "warnings": [],
        },
        "comparison_integrity_status": {
            "state": "not_computed",
            "reason": "analysis_failed_before_comparison_integrity",
            "source": "orchestrator._build_empty_result",
            "consumer_guidance": ("ranking unavailable; "
                                  "analysis did not complete"),
            "schema": "comparison_integrity_status/v1",
        },
        "canonical_gate_status": {
            "strict_blocked_policy": None,
            "blocked_penalty_enabled": None,
            "blocked_fields_detected": 0,
            "penalty_applied": False,
            "penalty_value": None,
            "source_location": "unknown",
            "note": "empty result: gate not evaluated",
        },
    }
    # PATCH-DEFECT-CONFIRMED-04: nested hierarchical_layers inside
    # decision_context (mirrors success-path shape).
    if isinstance(out.get("decision_context"), dict):
        out["decision_context"].setdefault("hierarchical_layers", {
            "score": {"base": None, "final": None, "delta": None},
            "risk": {
                "fundamental_score": None, "fundamental_level": None,
                "decision_score": None, "decision_level": None,
            },
            "confidence": {
                "conviction": None, "confidence_score": None,
                "gate": "unknown", "decision_usable": False,
            },
            "decision": {
                "canonical_recommendation": None,
                "decision_grade": "NO_VERDICT",
                "stars_base": None, "stars_final": None,
                "stars_max_allowed": None,
            },
            "note": "empty result: hierarchical layers not computed",
        })
    return out


def _is_numeric_score(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number)


def _scores_equal(a: Any, b: Any, tolerance: float = 1e-9) -> bool:
    if a is None or b is None:
        return a is b
    if not (_is_numeric_score(a) and _is_numeric_score(b)):
        return a == b
    return abs(float(a) - float(b)) <= tolerance


# app13a (skip-list): subtrees whose precision does NOT need
# rounding — they are diagnostic-only, not consumed by decision/score
# projections, and represent the bulk of report-tree size.
_ROUND_SKIP_KEYS = frozenset({
    "runtime_evidence",
    "full_trace",
    "score_trail",
    "config_snapshot",
    "threshold_verification",
    "eligibility_trace",
    "input_fate",
    "effect_summary",
    # Normalized input lineage is audit evidence. Keep ratio precision so
    # values such as 0.005 are not serialized as 0.01 by display rounding.
    "data_pipeline",
})


def _round_floats(obj, decimals=2, skip_keys=None, _depth=0):
    """
    Recursively round float values in dict/list and convert numpy types.
    ✅ F‑14: Handles np.ndarray, np.floating, np.integer, np.bool_.

    app13a (skip-list): when skip_keys is provided, dict keys matching
    any entry are passed through WITHOUT recursion. This avoids the
    O(N) walk over large diagnostic subtrees. Diagnostic-only blocks
    keep full precision — that is acceptable because they are not
    consumed by any decision/score projection.
    """
    if _depth > 20:
        return obj
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if skip_keys is not None and k in skip_keys:
                out[k] = v
                continue
            out[k] = _round_floats(v, decimals, skip_keys, _depth + 1)
        return out
    elif isinstance(obj, list):
        return [_round_floats(item, decimals, skip_keys, _depth + 1)
                for item in obj]
    elif isinstance(obj, tuple):
        return [_round_floats(item, decimals, skip_keys, _depth + 1)
                for item in obj]
    elif isinstance(obj, np.ndarray):
        return [_round_floats(x, decimals, skip_keys, _depth + 1)
                for x in obj.tolist()]
    elif isinstance(obj, np.bool_):
        return bool(obj)
    elif isinstance(obj, (np.floating, np.integer)):
        return round(float(obj), decimals)
    elif isinstance(obj, float):
        return round(obj, decimals)
    else:
        return obj


def validate_final_decision(report: dict, canonical: Any) -> None:
    if not isinstance(report, dict):
        raise FISError("final_decision validation failed: report is not dict")
    if not _is_numeric_score(canonical):
        raise FISError("final_decision validation failed: canonical score missing/invalid")

    canonical = float(canonical)

    fd = report.get("final_decision", {}) or {}

    if not _is_numeric_score(fd.get("final_score")):
        raise FISError("final_decision validation failed: final_score missing/invalid")
    if not _is_numeric_score(fd.get("final_score_canonical")):
        raise FISError("final_decision validation failed: final_score_canonical missing/invalid")
    if abs(float(fd["final_score"]) - canonical) > 1e-9:
        raise FISError("final_decision validation failed: final_score != canonical")
    if abs(float(fd["final_score_canonical"]) - canonical) > 1e-9:
        raise FISError("final_decision validation failed: final_score_canonical != canonical")

    stars_count = fd.get("stars_count")
    try:
        stars_count = int(stars_count)
    except (TypeError, ValueError):
        raise FISError("final_decision validation failed: stars_count invalid")
    if stars_count < 0 or stars_count > 5:
        raise FISError("final_decision validation failed: stars_count invalid")

    stars_display = fd.get("stars_display", "")
    expected_display = "★" * stars_count + "☆" * (5 - stars_count)
    if stars_display != expected_display:
        raise FISError("final_decision validation failed: stars_display mismatch")

    canonical_recommendation = fd.get("canonical_recommendation")
    display_recommendation = fd.get("display_recommendation")
    decision_grade = fd.get("decision_grade")

    if canonical_recommendation is not None:
        if not isinstance(canonical_recommendation, str) or not canonical_recommendation.strip():
            raise FISError("final_decision validation failed: canonical_recommendation invalid")
        expected_grade = recommendation_to_grade(canonical_recommendation, stars_count)
        if decision_grade != expected_grade:
            raise FISError(
                f"final_decision validation failed: decision_grade mismatch "
                f"expected={expected_grade}, actual={decision_grade}"
            )
    else:
        if decision_grade != "NO_VERDICT":
            raise FISError(
                f"final_decision validation failed: when canonical_recommendation is None, "
                f"decision_grade must be 'NO_VERDICT'. Actual: {decision_grade}"
            )

    if display_recommendation is not None:
        if not isinstance(display_recommendation, str) or not display_recommendation.strip():
            raise FISError("final_decision validation failed: display_recommendation invalid")


class FISAnalyzer:
    def __init__(self, annual_inflation=None, session_id=None):
        config = ConfigManager.get_instance()
        self.config = config
        self.annual_inflation = config.get_annual_inflation(annual_inflation)
        self.config_version = getattr(config, "version", 52)
        # app25: session_id groups all analyses in one FISAnalyzer lifetime
        self.session_id = session_id or str(uuid.uuid4())
        self.pipeline = Pipeline(annual_inflation=self.annual_inflation)
        self.tm = getattr(self.pipeline, "tm", None)
        if self.tm is None:
            self.tm = ThresholdManager()
        self.gate_thresholds = getattr(self.pipeline, "gate_thresholds", {
            "FULL": 0.65,
            "CONDITIONAL": 0.50,
            "WEAK": 0.40,
            "NO_VERDICT": 0.40,
        })
        self.canonical_tolerance = config.get(
            "internal_validator",
            "canonical_tolerance",
            default=1e-4,
        )
        self.effect_chain_order = self.config.get(
            'pipeline', 'canonical_effect_chain_order', default=[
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
                "canonical_gate",  # app30: align with pipeline
                "recommendation"
            ]
        )
        self.runtime_collector = getattr(self.pipeline, "runtime_collector", None)

    def _validate_version_provenance(self, result: Any) -> None:
        """
        ✅ F‑40: Validates that recorded versions match actual module versions.
        """
        actual = build_module_versions()
        recorded = getattr(result, "module_versions", None) or build_module_versions(strict=False)

        mismatches = []
        for name, actual_version in actual.items():
            recorded_version = recorded.get(name, "unknown")
            if recorded_version in ("unknown", None):
                continue
            if recorded_version != actual_version:
                mismatches.append({
                    "module": name,
                    "recorded": recorded_version,
                    "actual": actual_version,
                })

        if mismatches:
            logger.warning(
                "F‑40: Version provenance mismatch detected in %d module(s): %s",
                len(mismatches), [m["module"] for m in mismatches],
            )
            if self.runtime_collector:
                try:
                    self.runtime_collector.add_observation(
                        category="provenance",
                        event="version_mismatch",
                        details={"mismatches": mismatches},
                    )
                except Exception as e:
                    # ✅ PATCH-72b (Cycle 2, F-06): ارتقا از WARNING به ERROR.
                    # دلیل: نسخه‌های متفاوت ماژول‌ها یک نگرانی بحرانی provenance
                    # است. اگر ثبت آن شکست بخورد، عدم تطابق بین کد و manifest
                    # می‌تواند بی‌صدا باقی بماند.
                    # مرجع: ممیزی Cycle 2 — F-06.
                    logger.error(
                        "GOVERNANCE_DEGRADATION: provenance mismatch observation "
                        "failed (mismatches=%d): %s",
                        len(mismatches),
                        e,
                    )

            strict = False
            try:
                strict = bool(self.config.get("strict_provenance", default=False))
            except Exception:
                pass

            if strict:
                raise ProvenanceError(
                    f"F‑40: Version provenance mismatch ({len(mismatches)}): "
                    f"{[m['module'] for m in mismatches]}"
                )
        else:
            logger.debug("F‑40: Version provenance OK — all %d modules aligned.", len(actual))

    def _map_risk_score_to_level(self, score: float) -> str:
        """تبدیل امتیاز ریسک به سطح."""
        if score is None:
            return "unknown"
        if score > 70:
            return "high"
        elif score > 40:
            return "medium"
        else:
            return "low"

    def analyze_single(self, raw_data: RawStockData) -> dict:
        # ✅ PATCH-05b: Runtime Module Versions Snapshot
        # یک snapshot per-execution — نه cache در __init__ (که stale می‌شود)
        runtime_module_versions = build_module_versions(strict=False)
        
        try:
            result: AnalysisResult = self.pipeline.run(raw_data)

            # ✅ F‑40: بررسی drift نسخه‌ها قبل از ساخت report
            self._validate_version_provenance(result)

            # ✅ PATCH-05c: فعال‌سازی Risk Integrity Check
            # Contract: RISK_RECONCILIATION نباید در canonical trace باشد
            _risk_data = getattr(result, "_risk_details", {}) or {}
            self._validate_risk_integrity(result, _risk_data)

            effect_summary = getattr(result, "effect_summary", {})
            if not isinstance(effect_summary, dict):
                effect_summary = {}
            report = self._result_to_dict(
                result, raw_data,
                effect_summary=effect_summary,
                runtime_module_versions=runtime_module_versions,
            )

            # ===== Phase G8: attach data_sufficiency gate result =====
            # P2-05 FIX: expose attachment outcome explicitly so
            # consumers can distinguish attached / not_computed /
            # exception without parsing logs.
            report["data_sufficiency_attachment"] = {
                "status": "not_attempted",
                "reason": None,
                "error": None,
            }
            try:
                from data_sufficiency import apply_to_result
                _suff = getattr(self.pipeline, "_last_data_sufficiency", None)
                if _suff is None:
                    report["data_sufficiency_attachment"] = {
                        "status": "not_computed",
                        "reason": "pipeline_did_not_produce_data_sufficiency",
                        "error": None,
                    }
                    if not isinstance(report.get("data_sufficiency"), dict) \
                            or not report["data_sufficiency"]:
                        report["data_sufficiency"] = {
                            "status": "not_evaluated",
                            "sufficient": False,
                            "reason": "pipeline_did_not_produce_data_sufficiency",
                        }
                else:
                    apply_to_result(report, _suff)
                    report["data_sufficiency_attachment"] = {
                        "status": "attached",
                        "reason": None,
                        "error": None,
                    }
            except Exception as _suff_err:
                _suff_errmsg = "{}: {}".format(
                    type(_suff_err).__name__, _suff_err)
                logger.warning(
                    "Phase G8: attach data_sufficiency failed: %s",
                    _suff_err)
                report["data_sufficiency_attachment"] = {
                    "status": "exception",
                    "reason": "attach_data_sufficiency_failed",
                    "error": _suff_errmsg,
                }
                if not isinstance(report.get("data_sufficiency"), dict) \
                        or not report["data_sufficiency"]:
                    report["data_sufficiency"] = {
                        "status": "not_evaluated",
                        "sufficient": False,
                        "reason": "attachment_exception",
                        "error": _suff_errmsg,
                    }
            # ===== end Phase G8 (suff) =====

            # ===== Phase G8: attach proof chain metadata =====
            # P2-05 FIX: expose attachment outcome explicitly.
            report["proof_chain_attachment"] = {
                "status": "not_attempted",
                "reason": None,
                "error": None,
            }
            try:
                from proof_chain import wrap_canonical_artifacts
                _artifacts = wrap_canonical_artifacts(report)
                report["proof_chain"] = {
                    _k: _a.to_dict() for _k, _a in _artifacts.items()
                }
                report["proof_chain_attachment"] = {
                    "status": "attached",
                    "reason": None,
                    "error": None,
                    "artifact_count": len(_artifacts),
                }
            except Exception as _pc_err:
                _pc_errmsg = "{}: {}".format(
                    type(_pc_err).__name__, _pc_err)
                logger.warning(
                    "Phase G8: proof_chain attach failed: %s", _pc_err)
                report["proof_chain_attachment"] = {
                    "status": "exception",
                    "reason": "attach_proof_chain_failed",
                    "error": _pc_errmsg,
                }
                if not isinstance(report.get("proof_chain"), dict) \
                        or not report["proof_chain"]:
                    report["proof_chain"] = {}
            # ===== end Phase G8 (proof_chain) =====

            # Phase 8 app57: attach absolute trend (non-fatal)
            report["trend"] = self._compute_trend_for_result(result, raw_data)
            # Phase 8 app60: attach raw trend audit series (Mode A only)
            report["trend_audit"] = self._compute_trend_audit_for_result(result, raw_data)
            # Phase 9 app64: attach rank trajectory (cross-symbol)
            report["rank_trajectory"] = self._compute_rank_trajectory_for_result(result, raw_data)
            # Phase A5 (app108): attach sector rank trajectory (within-industry)
            report["sector_rank_trajectory"] = self._compute_sector_rank_trajectory_for_result(result, raw_data)
            # Phase 10 app69: attach decision features (F-1..F-12)
            report["decision_features"] = self._compute_decision_features_for_result(report)
            # Phase 11 app77 + Phase 12 app77b: attach decision state machine
            report["decision_state_machine"] = self._compute_decision_state_for_result(report)

            # app2: canonical decision agreement between pipeline
            # recommendation and diagnostic DSM state. Pipeline is
            # canonical; DSM is diagnostic-only per decision_engine.py.
            _pl_rec = (report.get("final_decision") or {}).get("canonical_recommendation")
            _dsm_state = (report.get("decision_state_machine") or {}).get("state")
            _pl_rec_norm = str(_pl_rec).strip().upper() if _pl_rec else None
            _dsm_norm = str(_dsm_state).strip().upper() if _dsm_state else None
            _pl_to_dsm = {
                "STRONG_BUY": "BUY_CANDIDATE",
                "BUY": "BUY_CANDIDATE",
                "HOLD_CAUTIOUS": "HOLD",
                "HOLD": "HOLD",
                "REDUCE": "REDUCE",
                "SELL": "EXIT",
            }
            if _pl_rec_norm and _dsm_norm and _pl_rec_norm in _pl_to_dsm:
                _expected = _pl_to_dsm[_pl_rec_norm]
                _aligned = (_dsm_norm == _expected)
                _da_note = (
                    "pipeline and DSM aligned"
                    if _aligned
                    else "pipeline=" + _pl_rec_norm
                         + " expected_dsm=" + _expected
                         + " actual_dsm=" + _dsm_norm
                )
            else:
                _aligned = None
                _da_note = "insufficient_data_for_agreement_check"
            report["decision_agreement"] = {
                "pipeline_recommendation": _pl_rec_norm,
                "dsm_state": _dsm_norm,
                "aligned": _aligned,
                "canonical_source": "pipeline",
                "note": _da_note,
            }

            # Phase I step 4 (app121): comparison integrity score
            # app1_historical_2026-10-04: canonical fallback when the engine is unavailable.
            # The comparison_integrity module was removed (v2.0.0-REMOVED);
            # its stub returns {} which breaks the output contract and
            # confuses AI consumers. Substitute a canonical shape.
            try:
                from comparison_integrity import compute_comparison_integrity
                _ci_result = compute_comparison_integrity(report)
                if not _ci_result:
                    _ci_result = {
                        "status": "not_computed",
                        "score": None,
                        "reason": "comparison_integrity_engine_unavailable",
                        "components": {},
                        "warnings": [],
                    }
                report["comparison_integrity"] = _ci_result
            except Exception as _ci_err:
                logger.warning(
                    "Phase I app121: comparison_integrity failed: %s", _ci_err
                )
                report["comparison_integrity"] = {
                    "status": "error",
                    "score": None,
                    "reason": f"compute_failed: {type(_ci_err).__name__}",
                    "components": {},
                    "warnings": [str(_ci_err)],
                }

            # app25 (Phase 5): explicit state envelope.
            # comparison_integrity.py is a stub (v2.0.0-REMOVED) that
            # returns {}. The existing fallback in the try/except above
            # keeps the shape valid, but downstream consumers must NOT
            # treat the empty fallback as "OK". This envelope makes the
            # state non-ambiguous:
            #   - state="computed"     -> engine real, ranking usable
            #   - state="error"        -> engine raised
            #   - state="not_computed" -> engine stub or fallback
            # consumer_guidance states, in plain English, what a reader
            # may do with the ranking from this run.
            _ci_final = report.get("comparison_integrity") or {}
            _ci_state = (_ci_final.get("status")
                         if isinstance(_ci_final, dict) else None)
            if _ci_state == "computed":
                _ci_env_state = "computed"
                _ci_env_hint = "ranking may be used as decision-grade"
                _ci_env_source = "comparison_integrity.py"
            elif _ci_state == "error":
                _ci_env_state = "error"
                _ci_env_hint = ("ranking unavailable due to engine "
                                "error; treat as diagnostic-only")
                _ci_env_source = "comparison_integrity.py (raised)"
            else:
                _ci_env_state = "not_computed"
                _ci_env_hint = ("engine unavailable (stub); "
                                "ranking is diagnostic-only")
                _ci_env_source = ("comparison_integrity.py "
                                  "v2.0.0-REMOVED (stub)")
            report["comparison_integrity_status"] = {
                "state": _ci_env_state,
                "reason": (_ci_final.get("reason")
                           if isinstance(_ci_final, dict) else None),
                "source": _ci_env_source,
                "consumer_guidance": _ci_env_hint,
                "schema": "comparison_integrity_status/v1",
            }

            validate_final_decision(report, result.final_score_canonical)
            self._validate_invariants(report, result)
            self._record_decision_finalized(report)

            # app70: snapshot full-precision subtrees before recursive rounding.
            # Rationale: _round_floats walks the entire report tree and
            # applies 2-decimal rounding to every float. For derived_metrics
            # this creates precision drift vs. the same field sourced from
            # result._derived (full precision). We preserve the listed
            # subtrees by reference, round the rest, then restore. Reference
            # (not deepcopy) is safe: _round_floats returns fresh dicts/lists
            # and never mutates in place.
            _preserve_paths = self.config.get(
                "orchestrator", "preserve_full_precision_paths",
                default=["derived_metrics", "reconstruction_audit"],  # app34: F-132 fix
            )
            # P1-1: audit-critical blocks. Force-preserve regardless of
            # config. Otherwise round(2) drops sum(weights) from 1.00 → 0.99.
            # P1-1b: extended to cover score_snapshot + comparable_score_context.
            if not isinstance(_preserve_paths, (list, tuple)):
                _preserve_paths = ["derived_metrics", "reconstruction_audit"]
            else:
                _preserve_paths = list(_preserve_paths)
            for _p_audit in ("reconstruction_audit", "score_snapshot", "comparable_score_context"):
                if _p_audit not in _preserve_paths:
                    _preserve_paths.append(_p_audit)
            _preserved: Dict[str, Any] = {}
            for _p in _preserve_paths:
                if isinstance(_p, str) and _p in report:
                    _preserved[_p] = report[_p]

            # app13a (skip-list): pass skip_keys to avoid recursing
            # into large diagnostic subtrees. Those keep full precision,
            # which is safe because no decision/score projection reads
            # them, and it eliminates ~27% of portfolio runtime.
            report = _round_floats(
                report, decimals=2, skip_keys=_ROUND_SKIP_KEYS)

            # app70: restore preserved subtrees at full precision
            # P1-1c: wrap with make_serializable — converts numpy types to
            # Python WITHOUT rounding (precision preserved). Required for
            # JSON encodability of preserved subtrees that bypass
            # _round_floats (which normally handles numpy conversion).
            for _p, _v in _preserved.items():
                report[_p] = make_serializable(_v)

            # app6-disabled: score_history / score_trend / score_attribution
            # subsystem removed from active pipeline by user request.
            # (APP57 / APP61 / APP63 calls removed.)

            # APP73: attach reconciliation block AFTER _round_floats so
            # its raw values keep full precision (bypass 2-dec rounding).
            _recon = getattr(result, "_reconciliation_block", None)
            if isinstance(_recon, dict):
                report["score_reconciliation"] = _recon

            return report
        except FISError as e:
            logger.error(f"Analysis FISError for {raw_data.symbol}: {e}")
            return _build_empty_result(
                raw_data.symbol,
                str(e),
                annual_inflation=self.annual_inflation,
                failure_stage="analysis",
                config_version=self.config_version,
                partial_data={"exception_type": type(e).__name__, "error": str(e)},
                runtime_module_versions=runtime_module_versions,  # ✅ PATCH-05b
            )
        except Exception as e:
            logger.exception(f"Analysis failed for {raw_data.symbol}")
            return _build_empty_result(
                raw_data.symbol,
                str(e),
                annual_inflation=self.annual_inflation,
                failure_stage="unknown",
                config_version=self.config_version,
                partial_data={"exception_type": type(e).__name__, "error": str(e)},
                runtime_module_versions=runtime_module_versions,  # ✅ PATCH-05b
            )

    def _is_data_sufficiency_blocked(self) -> bool:
        """A-09 MODERATE helper (2026-10-31): re-derive BLOCKED status.

        Reads self.pipeline._last_data_sufficiency (set at the top of
        Pipeline.run). Official recommendation authority requires exactly
        SUFFICIENT + decision_grade=True. PROVISIONAL data may still produce
        a diagnostic score but cannot authorize a formal recommendation.

        Fail-closed toward the data-authority invariant on normalization errors.
        """
        try:
            ds = getattr(self.pipeline, '_last_data_sufficiency', None)
            if ds is None:
                return True
            if callable(getattr(ds, 'to_dict', None)):
                d = ds.to_dict()
            elif isinstance(ds, dict):
                d = ds
            else:
                return True
            if not isinstance(d, dict):
                return True
            status = str(d.get('status', '')).upper()
            dg = d.get('decision_grade')
            if status == 'SUFFICIENT' and dg is True:
                return False
            return True
        except Exception:
            return True

    def _validate_invariants(self, report: dict, result: AnalysisResult) -> None:
        """Check final invariants that must hold across all outputs."""
        if not _scores_equal(report["final_decision"]["final_score"],
                             report["final_decision"]["final_score_canonical"],
                             self.canonical_tolerance):
            raise FISError("Invariant violation: final_score != final_score_canonical")

        fd = report["final_decision"]
        stars = fd.get("stars_count")
        max_stars = report["constraints"].get("max_stars")
        if stars is not None and max_stars is not None:
            if int(stars) > int(max_stars):
                raise FISError(
                    f"Constraint bypassed: stars={stars}, max_allowed_stars={max_stars}"
                )

        decision_usable = fd.get("decision_usable")
        canonical_recommendation = fd.get("canonical_recommendation")
        gate = report["decision_confidence"].get("gate")

        if gate == "no_verdict":
            if decision_usable is not False:
                raise FISError("Invariant violation: NO_VERDICT gate but decision_usable is not False")
            if canonical_recommendation is not None:
                raise FISError("Invariant violation: NO_VERDICT gate but recommendation is not None")
        else:
            if decision_usable is not True:
                # ===== A-09 MODERATE (2026-10-31) =====
                # BLOCKED_FOR_DECISION legitimately overrides a non-
                # NO_VERDICT gate. Semantically:
                #   gate             = fact about conviction level
                #   data_sufficiency = fact about input adequacy
                # When data is BLOCKED, no decision is valid regardless
                # of conviction. All other invariants remain enforced.
                _a09_blocked = self._is_data_sufficiency_blocked()
                if not _a09_blocked:
                    raise FISError(f"Invariant violation: gate={gate} but decision_usable is not True")
                if canonical_recommendation is not None:
                    raise FISError(
                        f"A-09 MODERATE: BLOCKED_FOR_DECISION but "
                        f"recommendation is {canonical_recommendation!r} (must be None)"
                    )
                # ===== end A-09 MODERATE =====

        risk_level = report["risk_payload"]["fundamental"].get("level")
        if risk_level == "critical":
            if canonical_recommendation not in (None, "sell", "reduce"):
                raise FISError(
                    f"Invariant violation: critical risk with recommendation {canonical_recommendation}"
                )

        if stars is not None and (stars < 0 or stars > 5):
            raise FISError(f"Invariant violation: stars_count out of range: {stars}")

        # R-18: canonical mapping from core_base
        from core_base import RISK_TO_STAR_CAP
        max_allowed_by_risk = RISK_TO_STAR_CAP.get(risk_level, 5)

        if stars is not None and int(stars) > max_allowed_by_risk:
            raise FISError(
                f"Risk-Star inconsistency: risk_level='{risk_level}' allows max "
                f"{max_allowed_by_risk} stars, but got {stars}"
            )

    def _record_decision_finalized(self, report: dict) -> None:
        """Add a decision_finalized observation to runtime evidence and collector."""
        runtime_evidence = report.get("runtime_evidence", {})
        if not isinstance(runtime_evidence, dict):
            runtime_evidence = {}
            report["runtime_evidence"] = runtime_evidence

        summary = runtime_evidence.get("summary", {})
        if not isinstance(summary, dict):
            summary = {}
        summary["decision_finalized"] = {
            "final_score": report["final_decision"]["final_score"],
            "stars": report["final_decision"]["stars_count"],
            "recommendation": report["final_decision"]["canonical_recommendation"],
            "decision_usable": report["final_decision"]["decision_usable"],
            "gate": report["decision_confidence"].get("gate"),
            "effect_summary": report["final_decision"].get("effect_summary", {}),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        runtime_evidence["summary"] = summary

        if self.runtime_collector:
            try:
                self.runtime_collector.add_observation(
                    category="decision",
                    event="finalized",
                    details={
                        "final_score": report["final_decision"]["final_score"],
                        "final_stars": report["final_decision"]["stars_count"],
                        "recommendation": report["final_decision"]["canonical_recommendation"],
                        "max_allowed_stars": report["constraints"].get("max_stars"),
                        "risk_payload": report["risk_payload"],
                        "gate_rule": report["decision_context"]["gate_rule"],
                        "stars_basis": report["stars_basis"],
                        "effect_summary": report["final_decision"].get("effect_summary", {}),
                        "trace_id": report["final_decision"].get("trace_id")
                    }
                )
            except Exception as e:
                logger.warning(f"Failed to add decision_finalized observation: {e}")

    def _validate_raw_score_pipeline(self, raw_pipeline, canonical):
        if not isinstance(raw_pipeline, dict):
            raise FISError("P0: score_pipeline is missing or not dict")
        mismatches = []
        for field in SCORE_FIELDS:
            val = raw_pipeline.get(field)
            if val is None or not _scores_equal(val, canonical, self.canonical_tolerance):
                mismatches.append({
                    "field": f"score_pipeline.{field}",
                    "expected": canonical,
                    "actual": val,
                })
        return mismatches

    def _validate_raw_decision_trace(self, raw_trace, canonical):
        if not isinstance(raw_trace, dict):
            raise FISError("P0: decision_trace is missing or not dict")
        mismatches = []
        for field in SCORE_FIELDS:
            val = raw_trace.get(field)
            if val is None or not _scores_equal(val, canonical, self.canonical_tolerance):
                mismatches.append({
                    "field": f"decision_trace.{field}",
                    "expected": canonical,
                    "actual": val,
                })
        return mismatches

    def _validate_raw_full_trace(self, trace, canonical):
        if not isinstance(trace, list) or not trace:
            raise FISError("P0: full_trace is missing or empty")
        last_after = trace[-1].get('after')
        if last_after is None or not _scores_equal(last_after, canonical, self.canonical_tolerance):
            raise FISError(
                f"P0: full_trace final after ({last_after}) != canonical ({canonical})"
            )

    def _validate_stars(self, stars):
        try:
            stars = int(stars)
        except (TypeError, ValueError):
            raise FISError(f"P0: stars_count invalid: {stars}")
        if stars < 0 or stars > 5:
            raise FISError(f"P0: stars_count invalid: {stars}")
        return stars

    def _validate_risk_level(self, risk_level):
        """F1-5: canonical risk validation via normalize_risk_level."""
        if risk_level is None:
            return "unknown"
        normalized = str(risk_level).strip().lower()
        if normalized == "unknown":
            return "unknown"
        if not is_valid_risk_level(risk_level):
            raise FISError(f"P0: risk_level invalid: {risk_level}")
        return normalize_risk_level(risk_level, style="machine")

    def _normalize_decision_gate(self, gate):
        if not isinstance(gate, str) or not gate.strip():
            raise FISError("P1: decision_confidence.gate must be non-empty string")
        normalized = gate.strip().lower()
        if normalized not in ALLOWED_DECISION_GATES:
            raise FISError(
                f"P1: invalid decision_confidence.gate: {gate!r}. "
                f"Allowed gates: {sorted(ALLOWED_DECISION_GATES)}"
            )
        return normalized

    def _validate_decision_state(self, decision_state: dict, result: AnalysisResult) -> None:
        if not isinstance(decision_state, dict) or not decision_state:
            raise FISError("P0: canonical decision_state missing or empty")

        canonical_final = getattr(result, "final_score_canonical", None)
        if canonical_final is None or not _is_numeric_score(canonical_final):
            raise FISError("P0: result.final_score_canonical missing in DecisionState validation")

        if "final_score" in decision_state:
            if not _scores_equal(decision_state.get("final_score"), canonical_final, self.canonical_tolerance):
                raise FISError("P0: decision_state.final_score mismatch")

        risk_level_canonical = self._validate_risk_level(getattr(result, "_risk_level", None))
        if decision_state.get("risk_level") != risk_level_canonical:
            raise FISError(
                f"P0: decision_state.risk_level mismatch: "
                f"state={decision_state.get('risk_level')}, canonical={risk_level_canonical}"
            )

        stars_in_state = decision_state.get("stars", {}).get("final")
        stars_canonical = getattr(result, "_stars", None)
        if stars_canonical is not None and stars_in_state is not None:
            try:
                stars_in_state = int(stars_in_state)
            except (TypeError, ValueError):
                raise FISError("P0: decision_state.stars.final invalid")
            if stars_in_state != int(stars_canonical):
                raise FISError("P0: decision_state.stars.final mismatch with result._stars")

        usable_state = decision_state.get("decision_usable")
        if usable_state is not None:
            if bool(usable_state) != bool(getattr(result, "_decision_confidence", {}).get("decision_usable", False)):
                raise FISError("P0: decision_state.decision_usable mismatch")

        gate_state = decision_state.get("confidence", {}).get("gate")
        gate_canonical = getattr(result, "_decision_confidence", {}).get("gate")
        if gate_canonical and gate_state:
            if self._normalize_decision_gate(gate_state) != self._normalize_decision_gate(gate_canonical):
                raise FISError("P0: decision_state.gate mismatch")

        conviction_state = decision_state.get("confidence", {}).get("conviction")
        conviction_canonical = getattr(result, "_decision_confidence", {}).get("conviction")
        if conviction_canonical is not None and conviction_state is not None:
            if not _is_numeric_score(conviction_canonical) or not _is_numeric_score(conviction_state):
                raise FISError("P0: conviction values must be numeric")
            if not math.isclose(float(conviction_state), float(conviction_canonical), abs_tol=1e-6):
                raise FISError(
                    f"P0: decision_state.conviction mismatch with decision_confidence.conviction: "
                    f"state={conviction_state}, canonical={conviction_canonical}"
                )

        conviction = decision_state.get("confidence", {}).get("conviction")
        gate = decision_state.get("confidence", {}).get("gate")
        threshold = decision_state.get("confidence", {}).get("gate_threshold")
        if conviction is not None and gate and threshold is not None:
            gate_lower = self._normalize_decision_gate(gate)

            full_threshold = self.gate_thresholds.get("FULL", 0.65)
            conditional_threshold = self.gate_thresholds.get("CONDITIONAL", 0.50)
            weak_threshold = self.gate_thresholds.get("WEAK", 0.40)
            no_verdict_threshold = self.gate_thresholds.get("NO_VERDICT", weak_threshold)

            if gate_lower == "no_verdict":
                expected_threshold = no_verdict_threshold
            elif gate_lower == "weak":
                expected_threshold = weak_threshold
            elif gate_lower == "conditional":
                expected_threshold = conditional_threshold
            elif gate_lower == "full":
                expected_threshold = full_threshold
            else:
                expected_threshold = None

            if expected_threshold is not None and not math.isclose(float(threshold), expected_threshold, abs_tol=1e-6):
                raise FISError(
                    f"P0: decision_state.gate_threshold mismatch: gate={gate}, "
                    f"threshold={threshold}, expected={expected_threshold}"
                )

            EPS = 1e-6

            if gate_lower == "no_verdict":
                # ✅ PATCH-05: Canonical Gate Boundary Fix
                # 1. استفاده از no_verdict_threshold (نه weak_threshold) — semantic درست
                # 2. حذف -EPS — Pipeline خودش conviction را به (< weak) ست می‌کند
                #    Pipeline: conviction = min(weak - EPS, conviction) → 0.399999
                #    Validation قبلی: 0.399999 >= 0.40 - 1e-6 → True → Crash
                #    Validation جدید: 0.399999 >= 0.40 → False → OK
                if float(conviction) >= no_verdict_threshold:
                    raise FISError(
                        f"P0: NO_VERDICT gate but conviction "
                        f"({conviction}) >= no_verdict_threshold "
                        f"({no_verdict_threshold})"
                    )
            elif gate_lower == "weak":
                if not (weak_threshold - EPS <= float(conviction) < conditional_threshold):
                    raise FISError("P0: WEAK gate conviction out of range")
            elif gate_lower == "conditional":
                if not (conditional_threshold - EPS <= float(conviction) < full_threshold):
                    raise FISError("P0: CONDITIONAL gate conviction out of range")
            elif gate_lower == "full":
                if float(conviction) < full_threshold - EPS:
                    raise FISError(f"P0: FULL gate conviction < {full_threshold}")
        else:
            raise FISError("P0: decision_state confidence fields missing")

        risk_level = decision_state.get("risk_level")
        recommendation = decision_state.get("canonical_recommendation")
        if risk_level == "critical" and recommendation not in ("sell", "reduce", None):
            raise FISError(
                f"P0: critical risk with recommendation '{recommendation}' (must be sell/reduce or None)"
            )

        if self._normalize_decision_gate(gate) == "no_verdict" and decision_state.get("decision_usable") is True:
            raise FISError("P0: NO_VERDICT gate but decision_usable=true")

        max_allowed_by_risk = {
            'low': 5,
            'medium': 4,
            'high': 3,
            'critical': 2,
        }.get(risk_level, 5)

        if stars_canonical is not None and int(stars_canonical) > max_allowed_by_risk:
            raise FISError(
                f"P0: Risk-Star inconsistency in decision_state: risk_level='{risk_level}' "
                f"allows max {max_allowed_by_risk} stars, but got {stars_canonical}"
            )

    def _validate_risk_integrity(self, result: AnalysisResult, risk_result: Dict[str, Any]) -> None:
        trace = getattr(result, '_trace', [])
        for entry in trace:
            if entry.get('reason_code') == 'RISK_RECONCILIATION':
                raise FISError("RISK_RECONCILIATION is not allowed in canonical trace")

    def _clean_internal_fields(self, obj):
        if isinstance(obj, dict):
            for key in list(obj.keys()):
                if key.startswith('_') or key == 'ignored_input_fields':
                    obj.pop(key, None)
                else:
                    self._clean_internal_fields(obj[key])
        elif isinstance(obj, list):
            for item in obj:
                self._clean_internal_fields(item)
        return obj

    def _flag_to_dict(self, flag):
        return flag.__dict__ if hasattr(flag, "__dict__") else {"flag": str(flag)}

    def _build_reconstruction_audit(
        self,
        module_scores: Dict[str, float],
        effective_weights: Dict[str, float],
        weighted_module_score_engine: float,
        weight_source: str = "unknown",
    ) -> Optional[Dict[str, Any]]:
        required_modules = {
            "profitability",
            "growth",
            "valuation",
            "financial_health",
            "momentum",
        }

        for mod in required_modules:
            if mod not in module_scores or not isinstance(module_scores[mod], (int, float, np.number)):
                return {
                    "error": f"module_scores[{mod}] missing or non-numeric",
                    "reconstruction_passed": False,
                }
            if not math.isfinite(float(module_scores[mod])):
                return {
                    "error": f"module_scores[{mod}] is not finite",
                    "reconstruction_passed": False,
                }

        missing_weights = required_modules - set(effective_weights)
        if missing_weights:
            return {
                "error": f"Missing effective weights: {sorted(missing_weights)}",
                "reconstruction_passed": False,
            }

        for mod in required_modules:
            weight = effective_weights.get(mod)
            if not isinstance(weight, (int, float, np.number)):
                return {
                    "error": f"effective_weights[{mod}] is non-numeric",
                    "reconstruction_passed": False,
                }
            if not math.isfinite(float(weight)):
                return {
                    "error": f"effective_weights[{mod}] is not finite",
                    "reconstruction_passed": False,
                }

        weight_sum = sum(float(effective_weights[m]) for m in required_modules)
        # app496: loosened tolerance from 1e-6 to 5e-3 to accept
        # 4-digit rounded weights (sum=0.9999 typical). Real errors
        # (>0.5% drift) still caught.
        if abs(weight_sum - 1.0) > 5e-3:
            return {
                "error": f"Effective weights must sum to 1.0, got {weight_sum:.8f}",
                "reconstruction_passed": False,
            }
        if abs(weight_sum - 1.0) > 1e-6:
            logger.warning(
                "app496: effective_weights sum=%.8f (within 5e-3 tolerance, accepted)",
                weight_sum,
            )

        recon = 0.0
        individual = {}
        for mod in required_modules:
            score = float(module_scores[mod])
            w = float(effective_weights[mod])
            contribution = score * w
            individual[mod] = {
                "score": score,
                "effective_weight": w,
                "weighted_contribution": contribution,
                "display_score": round(score, 2),
                "display_weight": round(w, 4),
                "display_contribution": round(contribution, 2),
            }
            recon += contribution

        # app496: loosened delta tolerance from 1e-6 to 5e-2.
        # 4-digit rounded weights produce ~0.01 reconstruction drift;
        # 5e-2 accepts it while catching real reconstruction bugs.
        delta = abs(recon - float(weighted_module_score_engine))
        reconstruction_passed = delta <= 5e-2

        return {
            "module_scores": {m: module_scores[m] for m in required_modules},
            "effective_weights": {m: float(effective_weights[m]) for m in required_modules},
            "individual_weighted_contributions": individual,
            "weighted_module_score_reconstructed": recon,
            "weighted_module_score_engine": float(weighted_module_score_engine),
            "reconstruction_delta": delta,
            "reconstruction_tolerance": 5e-2,  # F-13b: was misleading 1e-6
            "reconstruction_passed": reconstruction_passed,
            "weight_source": weight_source,
            "error": None if reconstruction_passed else (
                f"Reconstruction delta {delta:.10f} exceeds tolerance 5e-2"
            ),
            # P1-1: canonical weight sum (full precision, pre-round)
            "effective_weights_sum": round(float(weight_sum), 10),
            "weight_sum_consistent": bool(abs(weight_sum - 1.0) <= 5e-3),
        }

    def _build_risk(self, result, risk_level):
        data_risk_raw = getattr(result, "data_risk", {}) or {}
        if not isinstance(data_risk_raw, dict):
            data_risk_raw = {}

        risk_components_raw = getattr(result, "risk_components", []) or []
        if isinstance(risk_components_raw, dict):
            risk_components_raw = list(risk_components_raw.values())
        elif not isinstance(risk_components_raw, list):
            risk_components_raw = []

        risk_components_normalized = []
        for comp in risk_components_raw:
            if isinstance(comp, dict):
                risk_components_normalized.append(comp)
            else:
                try:
                    comp_dict = comp.to_dict() if hasattr(comp, "to_dict") else vars(comp)
                    risk_components_normalized.append(comp_dict)
                except Exception:
                    risk_components_normalized.append({"component": str(comp)})

        fundamental_score = float(getattr(result, "risk_score", 0.0) or 0.0)
        fundamental_level = self._validate_risk_level(getattr(result, "risk_level", None) or risk_level)
        fundamental_risk = {
            "score": fundamental_score,
            "level": fundamental_level,
            # FIX-14: explicit style marker.
            # fundamental_level is produced by self._validate_risk_level()
            # which uses utils.normalize_risk_level(style="machine")
            # => lowercase ("low"/"medium"/"high"/"critical").
            "risk_level_style": "machine",
        }

        data_risk = {
            "level": data_risk_raw.get("level"),
            "score": data_risk_raw.get("score"),
            "diagnostic_only": data_risk_raw.get("diagnostic_only", True),
            "included_in_fundamental_risk": data_risk_raw.get("included_in_fundamental_risk", False),
            "description": data_risk_raw.get("description", "Data quality risk; does not directly affect score"),
        }

        overall_risk_level = getattr(result, "overall_decision_risk_level", None)
        if overall_risk_level is None:
            overall_risk_level = fundamental_level
        else:
            overall_risk_level = self._validate_risk_level(overall_risk_level)

        data_score = data_risk.get("score")
        # ✅ C-3 (Phase B): prefer canonical decision risk score from RiskEngine.
        # Contract (app21): decision_risk = max(fundamental, w * data)
        # Emitted by pipeline (app22) as result.overall_decision_risk_score.
        _canonical_decision_score = getattr(result, "overall_decision_risk_score", None)
        if _canonical_decision_score is not None:
            combined_score = float(_canonical_decision_score)
            combined_level = overall_risk_level
        elif data_score is not None and not data_risk.get("included_in_fundamental_risk", False):
            combined_score = max(fundamental_score, float(data_score))
            combined_level = overall_risk_level
        else:
            combined_score = fundamental_score
            combined_level = overall_risk_level

        combined_risk = {
            "score": combined_score,
            "level": combined_level,
            # FIX-14: same style contract as fundamental_risk.
            "risk_level_style": "machine",
        }

        # ✅ F‑05 FIX: اگر ریسک داده بحرانی است، combined.level نباید low بماند
        if data_risk.get("level") == "critical" and combined_risk["level"] == "low":
            combined_risk["level"] = "medium"
            logger.info(
                "F‑05: combined risk level raised from 'low' to 'medium' "
                "due to critical data_risk (fundamental=%s, overall=%s)",
                fundamental_level, overall_risk_level
            )

        risk_payload = {
            "fundamental": fundamental_risk,
            "data": data_risk,
            "combined": combined_risk,
            "risk_components": risk_components_normalized,
        }

        # ✅ Patch 4-fixed: استخراج مستقیم audit از _risk_details بدون متغیر واسط
        _rd = getattr(result, "_risk_details", {}) or {}
        _audit = _rd.get("risk_modifier_audit", {}) if isinstance(_rd, dict) else {}

        # ✅ Patch 5: sanitize _risk_details (defensive against nested references)
        _rd_raw = getattr(result, "_risk_details", {}) or {}
        _rd_safe = {}
        if isinstance(_rd_raw, dict):
            for _k, _v in _rd_raw.items():
                if isinstance(_v, dict) and 'risk_details' in _v and 'fundamental' in _v:
                    _rd_safe[_k] = {
                        _kk: _vv for _kk, _vv in _v.items()
                        if _kk not in ('risk_details', 'fundamental', 'data',
                                       'risk_modifier_audit', 'absolute_risk', 'risk_level')
                    }
                else:
                    _rd_safe[_k] = _v

        # ✅ Risk-Transparency (B): risk_score در سطح بالا
        _risk_score_top = _rd.get("risk_score") if isinstance(_rd, dict) else None
        # ✅ Risk-Transparency (C): risk_components در سطح بالا
        _risk_components_top = _rd.get("risk_components", []) if isinstance(_rd, dict) else []

        # P1-1j-FIX: risk_details و risk_components در top-level نتیجه هستند،
        # در risk_legacy تکرار نمی‌شوند.
        # PATCH-11: surface risk_level_trace from RiskEngine (PATCH-06)
        _risk_level_trace = _rd.get("risk_level_trace", {}) if isinstance(_rd, dict) else {}

        risk_legacy = {
            "absolute_risk": fundamental_score,
            "risk_score": _risk_score_top,
            "risk_level": fundamental_level,
            "risk_level_trace": _risk_level_trace,
            "fundamental": {
                "level": fundamental_level,
                "score": fundamental_score,
                "description": "Financial/economic risk that directly affects score",
            },
            "data": data_risk,
            "risk_modifier_audit": _audit,
        }

        diagnostic_levels = []
        for comp in risk_components_normalized:
            if isinstance(comp, dict) and comp.get("diagnostic_only") and comp.get("level") in ("high", "critical", "moderate"):
                diagnostic_levels.append({
                    "component": comp.get("component_name", comp.get("name", "unknown")),
                    "level": comp.get("level"),
                })

        return {
            "risk_payload": risk_payload,
            "risk_legacy": risk_legacy,
            "risk_components": risk_components_normalized,
            "data_risk": data_risk,
            "diagnostic_levels": diagnostic_levels,
        }

    def _build_compact_decision_trace(self, result, decision_trace, final_decision):
        compact = getattr(result, "decision_trace_compact", None)
        if compact is None or not isinstance(compact, dict):
            base_stars = getattr(result, "base_stars", None)
            effective_score_for_stars = getattr(result, "effective_score_for_stars", None)
            if base_stars is None:
                base_stars = decision_trace.get("base_stars", final_decision.get("stars_count"))
            if effective_score_for_stars is None:
                effective_score_for_stars = decision_trace.get(
                    "effective_score_for_stars", final_decision.get("final_score_canonical")
                )
            # FIX-08b: propagate cap_resolution so Mode A projection
            # consumers see a non-empty cap_candidates in the L1
            # decision_trace_compact as well (Mode A already reads
            # from result["decision_trace"].cap_resolution).
            _cap_res = decision_trace.get("cap_resolution", {}) \
                if isinstance(decision_trace, dict) else {}
            compact = {
                "base_stars": base_stars,
                "effective_score_for_stars": effective_score_for_stars,
                "final_stars": final_decision.get("stars_count"),
                "final_score": final_decision.get("final_score_canonical"),
                "recommendation": final_decision.get("canonical_recommendation"),
                "decision_usable": final_decision.get("decision_usable"),
                "gate": final_decision.get("decision_confidence", {}).get("gate"),
                "cap_candidates": _cap_res.get("cap_candidates", {}),
                "cap_resolution": _cap_res,
            }
        return compact

    def _build_narrative(self, result, narrative_dict):
        narrative = narrative_dict.get("narrative", narrative_dict) if isinstance(narrative_dict, dict) else {}
        if not isinstance(narrative, dict):
            narrative = {"executive_summary": getattr(result, "narrative", "")}

        derived = getattr(result, "_derived", None)
        if derived is not None:
            if hasattr(derived, "real_revenue_growth_3m"):
                val_3m = derived.real_revenue_growth_3m
                narrative["real_revenue_growth_3m"] = val_3m if val_3m is not None else "not_calculated"
            if hasattr(derived, "real_revenue_growth_9m"):
                val_9m = derived.real_revenue_growth_9m
                narrative["real_revenue_growth_9m"] = val_9m if val_9m is not None else "not_calculated"
        elif isinstance(derived, dict):
            narrative["real_revenue_growth_3m"] = derived.get("real_revenue_growth_3m", "not_calculated")
            narrative["real_revenue_growth_9m"] = derived.get("real_revenue_growth_9m", "not_calculated")

        overall_risk_level = getattr(result, "overall_decision_risk_level", None)
        if overall_risk_level is None:
            overall_risk_level = getattr(result, "risk_level", None)
        if overall_risk_level is not None:
            narrative["overall_decision_risk_level"] = overall_risk_level
            if overall_risk_level in ("high", "critical"):
                extra = f"ریسک کلی تصمیم: {overall_risk_level}"
                if "executive_summary" not in narrative:
                    narrative["executive_summary"] = extra
                else:
                    narrative["executive_summary"] += "\n" + extra

        return narrative

    def _compute_decision_state_for_result(self, report: dict) -> dict:
        """Phase 11 app77: compute decision state from features + config rules.

        Non-fatal. Never raises. Returns a dict always.
        """
        try:
            from decision_engine import (
                compute_decision_state, compute_decision_state_with_hysteresis,
            )
            cfg = self.config.get('decision_engine', default={}) or {}
            if not cfg.get('enable', True):
                return {
                    "status": "disabled",
                    "note": "decision_engine.enable=False",
                }
            rules = cfg.get('rules', []) or []
            if not rules:
                return {
                    "status": "no_rules",
                    "note": "decision_engine.rules empty",
                }
            features = report.get("decision_features") or {}
            hz = cfg.get('hysteresis', {}) or {}
            # app48: read previous hysteresis state from persistent store
            _prev_state_hz = None
            _prior_confs_hz = 0
            _store_hz = None
            _symbol_hz = (report.get("metadata") or {}).get("symbol")
            try:
                if _symbol_hz and self.config.get(
                        "history_store", "enabled", default=False):
                    from history_store import HistoryStore as _HS48
                    _store_hz = _HS48(db_path=self.config.get(
                        "history_store", "db_path",
                        default="fis_history.db"))
                    _prev_state_hz, _prior_confs_hz = \
                        _store_hz.get_hysteresis_state(_symbol_hz)
            except Exception as _e_hz48:
                logger.warning("app48: hysteresis read failed: %s", _e_hz48)
            if hz.get('enable', True):
                result = compute_decision_state_with_hysteresis(
                    features, rules,
                    previous_state=_prev_state_hz,
                    prior_confirmations=_prior_confs_hz,
                    confirmation_periods=hz.get('confirmation_periods', 2),
                    enable_hysteresis=True,
                )
                # app48c: persist new state — REFUSE to persist UNKNOWN
                try:
                    if _store_hz is not None and _symbol_hz:
                        _new_state = getattr(result, "state", None)
                        _matched_rule = getattr(result, "matched_rule", None)
                        _blocked = bool(getattr(result, "blocked", False))
                        _errs = list(getattr(result, "errors", []) or [])
                        _new_confs = 0
                        for _e in _errs:
                            if isinstance(_e, str) and \
                                    _e.startswith("hysteresis_confirmations:"):
                                try:
                                    _new_confs = int(_e.split(":", 1)[1])
                                except (ValueError, IndexError):
                                    pass
                        # app48c: strip BEFORE comparing; blank == UNKNOWN
                        _clean = (
                            _new_state.strip()
                            if isinstance(_new_state, str)
                            else ""
                        )
                        _valid = (
                            _clean != ""
                            and _clean.upper() != "UNKNOWN"
                        )
                        if _valid:
                            # app13b (skip-redundant-hysteresis): if the
                            # state and confirmation count have not
                            # changed since the last read, the write is a
                            # no-op semantically (SQLite UPDATE would set
                            # identical values). Skip it to save ~1ms per
                            # symbol; on 20-symbol portfolios this avoids
                            # ~70ms of SQLite round-trips, and more
                            # importantly, it avoids opening a new SQLite
                            # connection per symbol.
                            _hz_changed = (
                                _clean != _prev_state_hz
                                or _new_confs != _prior_confs_hz
                            )
                            if _hz_changed:
                                _store_hz.set_hysteresis_state(
                                    _symbol_hz, _clean, _new_confs)
                                logger.info(
                                    "app48c: persisted state=%s for %s "
                                    "(rule=%s, confs=%d)",
                                    _clean, _symbol_hz,
                                    _matched_rule, _new_confs)
                            else:
                                logger.debug(
                                    "app13b: skipped redundant hysteresis "
                                    "write for %s (state=%s unchanged)",
                                    _symbol_hz, _clean)
                        else:
                            logger.warning(
                                "app48c: REFUSING invalid state for %s: "
                                "state=%r blocked=%s rule=%r errors=%s "
                                "prev=%r — hysteresis table unchanged.",
                                _symbol_hz, _new_state, _blocked,
                                _matched_rule, _errs[:3], _prev_state_hz)
                except Exception as _e_hz48b:
                    logger.warning(
                        "app48c: hysteresis write failed: %s", _e_hz48b)
            else:
                result = compute_decision_state(features, rules)
            if hasattr(result, "to_dict"):
                d = result.to_dict()
                d["status"] = "computed"
                return d
            return {"status": "unexpected", "type": type(result).__name__}
        except Exception as e:
            logger.warning(
                "Phase 11 app77: decision state failed (non-fatal): %s", e,
                exc_info=True,
            )
            return {"status": "error", "error": f"{type(e).__name__}: {e}"}

    def _compute_decision_features_for_result(self, report: dict) -> dict:
        """Phase 10 app69: extract F-1..F-12 from a computed L1 report.

        Non-fatal. Never raises. Returns a dict always.
        """
        try:
            from decision_features import extract_features
            features = extract_features(report)
            if hasattr(features, "to_dict"):
                return features.to_dict()
            return {
                "status": "unexpected_output_type",
                "type": type(features).__name__,
            }
        except Exception as e:
            logger.warning(
                "Phase 10 app69: decision_features failed (non-fatal): %s", e,
                exc_info=True,
            )
            return {
                "status": "error",
                "error": f"{type(e).__name__}: {e}",
            }

    def _compute_rank_trajectory_for_result(self, result, raw_data) -> dict:
        """Phase 9 app64: compute rank trajectory from RelativeTrendEngine.

        Non-fatal. Never raises. Returns a dict always.
        """
        try:
            if not self.config.get('history_store', 'enabled', default=False):
                return {
                    "status": "history_disabled",
                    "note": "history_store.enabled=False; rank trajectory not computed",
                }

            from history_store import HistoryStore
            from relative_trend_engine import RelativeTrendEngine

            window_size = self.config.get(
                'product_layer', 'analysis_window_size', default=5
            )
            try:
                window_size = int(window_size)
            except (TypeError, ValueError):
                window_size = 5
            if window_size < 1:
                window_size = 5

            db_path = self.config.get(
                'history_store', 'db_path', default='fis_history.db'
            )

            symbol = (getattr(result, "symbol", None)
                      or getattr(raw_data, "symbol", None))
            if not symbol:
                return {
                    "status": "no_symbol",
                    "note": "result.symbol and raw_data.symbol both missing",
                }

            store = HistoryStore(db_path=db_path)
            engine = RelativeTrendEngine(
                store, window_size=window_size,
                period_type="financial_period"
            )

            output = engine.compute_rank_trajectory(str(symbol))
            if hasattr(output, "to_dict"):
                # app132: canonical enrichment (parity with app130/131)
                _d = output.to_dict()
                _d["db_path"] = db_path
                return _d
            return {
                "status": "unexpected_output_type",
                "type": type(output).__name__,
            }
        except Exception as e:
            logger.warning(
                "Phase 9 app64: rank trajectory failed (non-fatal): %s", e,
                exc_info=True,
            )
            return {
                "status": "error",
                "error": f"{type(e).__name__}: {e}",
            }

    def _compute_sector_rank_trajectory_for_result(self, result, raw_data) -> dict:
        """Phase A5 (app108): compute sector rank trajectory.

        Non-fatal. Never raises. Returns a dict always.
        Requires:
            - history_store.enabled=True
            - result._industry_resolution.source == "industry"
            - result._industry_resolution.industry_key non-empty
        """
        try:
            if not self.config.get('history_store', 'enabled', default=False):
                return {
                    "status": "history_disabled",
                    "note": "history_store.enabled=False; sector rank trajectory not computed",
                }

            from history_store import HistoryStore
            from relative_trend_engine import RelativeTrendEngine

            window_size = self.config.get(
                'product_layer', 'analysis_window_size', default=5
            )
            try:
                window_size = int(window_size)
            except (TypeError, ValueError):
                window_size = 5
            if window_size < 1:
                window_size = 5

            try:
                min_sector_peers = int(self.config.get(
                    'product_layer', 'min_sector_peers', default=3
                ))
            except (TypeError, ValueError):
                min_sector_peers = 3
            if min_sector_peers < 2:
                min_sector_peers = 3

            db_path = self.config.get(
                'history_store', 'db_path', default='fis_history.db'
            )

            symbol = (getattr(result, "symbol", None)
                      or getattr(raw_data, "symbol", None))
            if not symbol:
                return {
                    "status": "no_symbol",
                    "note": "result.symbol and raw_data.symbol both missing",
                }

            ind = getattr(result, "_industry_resolution", None) or {}
            industry_key = ind.get("industry_key") if isinstance(ind, dict) else None
            source = ind.get("source") if isinstance(ind, dict) else None
            if source != "industry" or not industry_key:
                return {
                    "status": "not_applicable",
                    "note": "industry_key missing or not canonical",
                    "industry_key": industry_key,
                    "industry_source": source,
                }

            store = HistoryStore(db_path=db_path)
            engine = RelativeTrendEngine(
                store, window_size=window_size,
                period_type="financial_period",
                min_sector_peers=min_sector_peers,
            )

            output = engine.compute_sector_rank_trajectory(
                str(symbol), str(industry_key)
            )
            if hasattr(output, "to_dict"):
                # app133: canonical enrichment (parity with app130/131/132)
                _d = output.to_dict()
                _d["db_path"] = db_path
                return _d
            return {
                "status": "unexpected_output_type",
                "type": type(output).__name__,
            }
        except Exception as e:
            logger.warning(
                "Phase A5 (app108): sector rank trajectory failed (non-fatal): %s",
                e, exc_info=True,
            )
            return {
                "status": "error",
                "error": f"{type(e).__name__}: {e}",
            }

    def _compute_trend_audit_for_result(self, result, raw_data) -> dict:
        """Phase 8 app60: raw per-period series for Mode A audit.

        Non-fatal. Never raises. Returns a dict always.
        Includes raw per-period scores + module_scores so AI can
        independently recompute slope / delta / consistency.
        """
        try:
            if not self.config.get('history_store', 'enabled', default=False):
                return {
                    "status": "history_disabled",
                    "note": "history_store.enabled=False; audit not computed",
                }

            from history_store import HistoryStore

            window_size = self.config.get(
                'product_layer', 'analysis_window_size', default=5
            )
            try:
                window_size = int(window_size)
            except (TypeError, ValueError):
                window_size = 5
            if window_size < 1:
                window_size = 5

            db_path = self.config.get(
                'history_store', 'db_path', default='fis_history.db'
            )

            symbol = (getattr(result, "symbol", None)
                      or getattr(raw_data, "symbol", None))
            if not symbol:
                return {
                    "status": "no_symbol",
                    "note": "result.symbol and raw_data.symbol both missing",
                }

            store = HistoryStore(db_path=db_path)
            series_newest_first = store.get_series(
                str(symbol), window_size, period_type="financial_period"
            )
            series = list(reversed(series_newest_first or []))

            raw_series = []
            snapshot_ids = []
            for s in series:
                ms = getattr(s, "module_scores", {}) or {}
                try:
                    ms_clean = {
                        k: float(v) for k, v in ms.items()
                        if isinstance(v, (int, float)) and not isinstance(v, bool)
                    }
                except Exception:
                    ms_clean = {}
                raw_series.append({
                    "period_key": getattr(s, "period_key", ""),
                    "final_score": getattr(s, "final_score", None),
                    "module_scores": ms_clean,
                })
                snapshot_ids.append(getattr(s, "snapshot_id", ""))

            return {
                "status": "computed",
                # app131: canonical enrichment (parity with app130)
                "symbol": str(symbol),
                "period_type": "financial_period",
                "window_size": window_size,
                "db_path": db_path,
                "n_obs": len(raw_series),
                "snapshot_ids": snapshot_ids,
                "raw_series": raw_series,
                "note": (
                    "Raw per-period scores + module_scores from HistoryStore. "
                    "AI can recompute slope/delta/consistency independently."
                ),
            }
        except Exception as e:
            logger.warning(
                "Phase 8 app60: trend audit failed (non-fatal): %s", e,
                exc_info=True,
            )
            return {
                "status": "error",
                "error": f"{type(e).__name__}: {e}",
            }

    def _compute_trend_for_result(self, result, raw_data) -> dict:
        """Phase 8 app57: compute absolute trend from HistoryStore.

        Non-fatal. Never raises. Returns a dict always.
        Statuses:
          - history_disabled        → history_store.enabled=False
          - no_symbol               → symbol not resolvable
          - insufficient_data       → fewer than MIN_OBS snapshots
          - no_change               → trend computed, flat
          - computed                → trend computed
          - store_error             → HistoryStore raised
          - error                   → unexpected failure (non-fatal)
        """
        try:
            if not self.config.get('history_store', 'enabled', default=False):
                return {
                    "status": "history_disabled",
                    "note": "history_store.enabled=False; trend not computed",
                }

            from history_store import HistoryStore
            from trend_engine import compute_absolute_trend

            window_size = self.config.get(
                'product_layer', 'analysis_window_size', default=5
            )
            try:
                window_size = int(window_size)
            except (TypeError, ValueError):
                window_size = 5
            if window_size < 1:
                window_size = 5

            db_path = self.config.get(
                'history_store', 'db_path', default='fis_history.db'
            )

            symbol = (getattr(result, "symbol", None)
                      or getattr(raw_data, "symbol", None))
            if not symbol:
                return {
                    "status": "no_symbol",
                    "note": "result.symbol and raw_data.symbol both missing",
                }

            store = HistoryStore(db_path=db_path)

            output = compute_absolute_trend(
                store, str(symbol),
                window_size=window_size,
                period_type="financial_period",
            )

            if hasattr(output, "to_dict"):
                # app130: enrich with db_path + symbol for diagnostics
                _d = output.to_dict()
                _d["db_path"] = db_path
                _d["symbol"] = str(symbol)
                return _d
            return {
                "status": "unexpected_output_type",
                "type": type(output).__name__,
            }
        except Exception as e:
            logger.warning(
                "Phase 8 app57: trend computation failed (non-fatal): %s", e,
                exc_info=True,
            )
            return {
                "status": "error",
                "error": f"{type(e).__name__}: {e}",
            }

    def _build_audit_metadata(self, config_hash, module_versions, pipeline_version):
        """
        B-11 FIX: Immutable audit metadata for every result.
        Provides a single canonical source of version/hash info.
        """
        import hashlib as _hl
        import json as _js
        try:
            mv_hash = _hl.sha256(
                _js.dumps(module_versions or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()[:16]
        except Exception:
            mv_hash = "unavailable"
        return {
            "system_version": self.config_version,
            "config_hash": config_hash,
            "module_versions_hash": mv_hash,
            "module_versions": dict(module_versions or {}),
            "pipeline_version": pipeline_version,
            "frozen_at": datetime.now(timezone.utc).isoformat(),
        }

    # -----------------------------------------------------------------
    # ✅ B-1-CHAIN: canonical trace chain
    # -----------------------------------------------------------------
    def _build_trace_chain(self, raw_evidence: dict, run_trace_id: str) -> dict:
        """B-1-CHAIN: canonical two-part trace chain from runtime evidence.

        Part 1 — threshold_chain:
            Only TRIGGERED thresholds, mapped to their effect_id / effect_value.

        Part 2 — direct_effect_chain:
            Effects with NO source thresholds (structural gates,
            confidence modifiers, pipeline-direct effects, etc.).

        Pure projection. No re-evaluation. No mutation of inputs.
        """
        threshold_observations = raw_evidence.get("threshold_observations", []) or []
        effect_observations = raw_evidence.get("effect_observations", []) or []

        # ── Part 1: threshold_chain (فقط triggered) ──
        threshold_chain: list = []
        for _idx, th in enumerate(threshold_observations):
            if not isinstance(th, dict):
                continue
            if not th.get("triggered"):
                continue
            threshold_id = th.get("threshold_id")
            if not threshold_id:
                continue
            threshold_chain.append({
                # FIX-19: include _idx in canonical_id so two
                # executions of the same threshold (e.g. provisional
                # vs final classification) get distinct ids. Consumers
                # that want the deduped view should use
                # unique_threshold_ids from the summary block.
                "canonical_id": f"{run_trace_id}:{threshold_id}:{_idx}",
                "threshold_id": threshold_id,
                "execution_index": _idx,
                "effect_id": th.get("effect_id"),
                "effect_value": th.get("effect_value"),
                "observed_value": th.get("observed_value"),
                "source_location": th.get("source_location"),
                "trace_id": th.get("trace_id"),
            })

        # ── Part 2: direct_effect_chain (بدون threshold source) ──
        direct_effect_chain: list = []
        for eff in effect_observations:
            if not isinstance(eff, dict):
                continue
            source_thresholds = eff.get("source_threshold_ids") or []
            if source_thresholds:
                continue
            effect_id = eff.get("effect_id")
            if not effect_id:
                continue
            direct_effect_chain.append({
                "canonical_id": f"{run_trace_id}:{effect_id}",
                "effect_id": effect_id,
                "target_layer": eff.get("target_layer"),
                "target_field": eff.get("target_field"),
                "operation": eff.get("operation"),
                "applied": bool(eff.get("applied")),
                "observed_magnitude": eff.get("observed_magnitude"),
                "numeric_impact": eff.get("numeric_impact"),
                "source_location": eff.get("source_location"),
                "trace_id": eff.get("trace_id"),
            })

        # FIX-19: expose unique-threshold view alongside the full
        # execution-indexed chain. Consumers pick the view they need.
        _unique_threshold_ids = sorted(set(
            e.get("threshold_id") for e in threshold_chain
            if e.get("threshold_id")
        ))
        return {
            "canonical_trace_id": run_trace_id,
            "threshold_chain": threshold_chain,
            "direct_effect_chain": direct_effect_chain,
            "threshold_chain_count": len(threshold_chain),
            "direct_effect_chain_count": len(direct_effect_chain),
            "unique_threshold_ids": _unique_threshold_ids,
            "unique_threshold_count": len(_unique_threshold_ids),
        }

    def _result_to_dict(
        self,
        result: AnalysisResult,
        raw_data: RawStockData,
        effect_summary: Optional[dict] = None,
        runtime_module_versions: Optional[dict] = None,  # ✅ PATCH-05b
    ) -> dict:
        canonical = getattr(result, "final_score_canonical", None)
        if canonical is None or not _is_numeric_score(canonical):
            raise FISError("P0: result.final_score_canonical is missing or non-numeric")

        legacy = getattr(result, "final_score", None)
        if legacy is None or not _is_numeric_score(legacy):
            raise FISError("P0: result.final_score is missing or non-numeric")
        if not _scores_equal(legacy, canonical, self.canonical_tolerance):
            raise FISError(
                f"P0: legacy final_score ({legacy}) != canonical ({canonical})"
            )

        raw_score_pipeline = getattr(result, "_score_pipeline", None)
        raw_decision_trace = getattr(result, "_decision_trace", None)
        raw_trace = getattr(result, "_trace", None)

        pipeline_mismatches = self._validate_raw_score_pipeline(raw_score_pipeline, canonical)
        decision_mismatches = self._validate_raw_decision_trace(raw_decision_trace, canonical)
        self._validate_raw_full_trace(raw_trace, canonical)

        all_mismatches = pipeline_mismatches + decision_mismatches
        if all_mismatches:
            raise FISError(f"P0 SCORE INTEGRITY FAILURE: {all_mismatches}")

        stars = getattr(result, "_stars", None)
        stars = self._validate_stars(stars)

        risk_level = getattr(result, "_risk_level", None)
        risk_level = self._validate_risk_level(risk_level)

        decision_state = getattr(result, "_decision_state", None)
        self._validate_decision_state(decision_state, result)

        risk_data = self._build_risk(result, risk_level)

        final_score = canonical
        final_score_canonical = canonical

        trace_id = getattr(result, "trace_id", None)
        if not trace_id:
            trace_id = str(uuid.uuid4())
            logger.warning("Orchestrator: trace_id not found in AnalysisResult; generated projection trace_id.")
        calculation_id = getattr(result, "calculation_id", trace_id)

        cleaned = getattr(result, "cleaned_data", None)
        lineage = {}
        warnings = []
        anomaly_details = []
        blocked_reasons = []

        unified_warnings_data = {
            'warnings': [],
            'major_warning_ids': [],
            'consistency_warnings_count': 0,
            'policy': None,
        }
        if cleaned is not None:
            raw_lineage = getattr(cleaned, "_lineage", {}) or {}
            for k, v in raw_lineage.items():
                if hasattr(v, "__dict__"):
                    item = vars(v).copy()
                    lineage[k] = item
                else:
                    lineage[k] = str(v)
            warnings = [str(w) for w in (getattr(cleaned, "_warnings", []) or [])]
            anomaly_details = getattr(cleaned, "_anomaly_details", []) or []

            cm = ConfidenceManager()
            unified_warnings_data = cm.compute_unified_warnings(cleaned)

        blocked_reasons = [
            ad for ad in anomaly_details
            if isinstance(ad, dict) and ad.get("action") == "blocked"
        ]

        canonical_recommendation = decision_state.get("canonical_recommendation")
        display_recommendation = decision_state.get("display_recommendation")
        recommendation_source = decision_state.get("recommendation_source", "decision_engine")
        decision_usable = decision_state.get("decision_usable", False)

        gate = decision_state.get("confidence", {}).get("gate")
        qualifier = None
        decision_strength = None
        decision_strength_reason = None
        gate_normalized = None
        if not decision_usable:
            # A FULL evidence gate does not override an independent data-
            # sufficiency or decision-eligibility block. Do not label a
            # blocked NO_VERDICT output as a FULL decision.
            qualifier = "no_verdict"
            decision_strength = "no_verdict"
            decision_strength_reason = "decision_usable_false"
        elif gate is not None:
            gate_normalized = self._normalize_decision_gate(gate)
            if gate_normalized == "conditional":
                qualifier = "conditional"
                decision_strength = "conditional"
            elif gate_normalized == "weak":
                qualifier = "weak"
                decision_strength = "weak"
            elif gate_normalized == "no_verdict":
                qualifier = "no_verdict"
                decision_strength = "no_verdict"
            else:
                qualifier = None
                decision_strength = "full"
                decision_strength_reason = "decision_usable_true_and_gate_full"

            if display_recommendation and qualifier:
                if isinstance(display_recommendation, str) and display_recommendation.strip():
                    if f"({qualifier})" not in display_recommendation:
                        display_recommendation = f"{display_recommendation} ({qualifier})"

        if decision_usable:
            decision_grade = recommendation_to_grade(canonical_recommendation, stars)
        else:
            decision_grade = "NO_VERDICT"

        recommendation_alias = display_recommendation

        runtime_evidence_raw = getattr(result, "_runtime_evidence", {})
        threshold_verification = getattr(result, "_threshold_verification", [])
        config_hash = getattr(result, "config_hash", None)

        input_hash = ""
        try:
            input_hash = hashlib.sha256(
                json.dumps(make_serializable(raw_data.__dict__), sort_keys=True, ensure_ascii=False).encode('utf-8')
            ).hexdigest()
        except Exception:
            input_hash = "unavailable"

        runtime_evidence_full = {
            "trace_id": trace_id,
            "calculation_id": calculation_id,
            "input_hash": input_hash,
            "pipeline_version": getattr(result, "version", "unknown"),
            "config_version": self.config_version,
            "config_hash": config_hash,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "module_versions": runtime_module_versions or build_module_versions(strict=False),  # ✅ PATCH-05b
            "threshold_observations": runtime_evidence_raw.get("threshold_observations", []),
            "effect_observations": runtime_evidence_raw.get("effect_observations", []),
            "summary": runtime_evidence_raw.get("summary", {}),
            # ===== B-5 FIX: propagate previously-missing evidence fields =====
            "validation_issues": runtime_evidence_raw.get("validation_issues", []),
            "consistency_issues": runtime_evidence_raw.get("consistency_issues", []),
            "effect_health_summary": runtime_evidence_raw.get("effect_health_summary", {}),
            # ✅ E-2 (Phase C): runtime verification report (expected vs
            # observed vs applied) for every observed effect.
            "verification_report": runtime_evidence_raw.get("verification_report", {}),
            "general_observations": runtime_evidence_raw.get("general_observations", []),
            "determinism_note": runtime_evidence_raw.get("determinism_note", {}),
            # FIX-01c (audit-2026-09-30): propagate fallbacks recorded by
            # fallback_contract.record_fallback() (via SmartDataManager and
            # ConfigManager) into the runtime_evidence block.
            "fallbacks": runtime_evidence_raw.get("fallbacks", []),
        }
        runtime_evidence_full["effect_chain_order"] = self.effect_chain_order

        # ✅ B-1-CHAIN: attach canonical trace chain
        try:
            runtime_evidence_full["trace_chain"] = self._build_trace_chain(
                runtime_evidence_raw, trace_id
            )
        except Exception as _tce:
            logger.warning(f"B-1-CHAIN: trace_chain build failed: {_tce}", exc_info=True)
            runtime_evidence_full["trace_chain"] = {
                "canonical_trace_id": trace_id,
                "threshold_chain": [],
                "direct_effect_chain": [],
                "threshold_chain_count": 0,
                "direct_effect_chain_count": 0,
                "error": str(_tce),
            }

        if effect_summary is None:
            effect_summary = getattr(result, "effect_summary", {})
            if not isinstance(effect_summary, dict):
                effect_summary = {}
        # FIX-#1 (app5): ensure applied_decision_grade_count equals its alias
        # decision_grade_applied_count, and applied_diagnostic_count is the
        # exact remainder. Otherwise count_scope_declaration (built from one
        # path) and effect_summary (built from the other) disagree.
        if isinstance(effect_summary, dict):
            _dg_fix1 = effect_summary.get("decision_grade_applied_count")
            if _dg_fix1 is None:
                _dg_fix1 = effect_summary.get("applied_decision_grade_count")
            _ac_fix1 = effect_summary.get("applied_count")
            try:
                _dg_i_fix1 = int(_dg_fix1) if _dg_fix1 is not None else None
                _ac_i_fix1 = int(_ac_fix1) if _ac_fix1 is not None else 0
            except (TypeError, ValueError):
                _dg_i_fix1 = None
                _ac_i_fix1 = 0
            if _dg_i_fix1 is not None:
                effect_summary["applied_decision_grade_count"] = _dg_i_fix1
                effect_summary["decision_grade_applied_count"] = _dg_i_fix1
                effect_summary["applied_diagnostic_count"] = max(0, _ac_i_fix1 - _dg_i_fix1)

        final_decision = {
            "final_score": final_score_canonical,
            "final_score_canonical": final_score_canonical,
            "canonical_recommendation": canonical_recommendation,
            "display_recommendation": display_recommendation,
            "recommendation": recommendation_alias,
            "recommendation_source": recommendation_source,
            "decision_grade": decision_grade,
            "stars_display": "★" * stars + "☆" * (5 - stars),
            "stars_count": stars,
            "blocked_reasons": blocked_reasons,
            "limiting_reasons": decision_state.get("limiting_reasons", []),
            "decision_usable": decision_usable,
            "trace_id": trace_id,
            "calculation_id": calculation_id,
            "effect_summary": effect_summary,
            "runtime_evidence": runtime_evidence_full,
            "decision_strength": decision_strength,
            "recommendation_qualifier": qualifier,
            # PATCH-24: explicit semantic domains (ISSUE-38)
            # score/stars/recommendation/confidence/risk_level are
            # independent dimensions. This block documents their
            # meaning for downstream consumers (UI, AI, Audit).
            "semantic_domains": {
                "score":          {"value": final_score_canonical, "meaning": "fundamental economic assessment"},
                "stars":          {"value": stars,                 "meaning": "constrained rating after caps"},
                "recommendation": {"value": canonical_recommendation, "meaning": "decision-grade action"},
                "confidence":     {"value": (getattr(result, "_decision_confidence", None) or {}).get("score"),  # PATCH-38 FIX
                                   "meaning": "trust in analysis"},
                "risk_level":     {"value": risk_level,            "meaning": "business/data risk indicator"},
            },
        }

        limiting_reasons = final_decision["limiting_reasons"]
        if not limiting_reasons:
            result_limiting = getattr(result, "limiting_reasons", [])
            if result_limiting:
                limiting_reasons = result_limiting
            else:
                if gate_normalized and gate_normalized != "full":
                    limiting_reasons.append(f"Confidence gate is {gate_normalized}")
                data_risk_level = risk_data["data_risk"].get("level")
                if data_risk_level in ("high", "critical"):
                    limiting_reasons.append(f"Data risk level is {data_risk_level}")
            final_decision["limiting_reasons"] = limiting_reasons

        score_pipeline = dict(raw_score_pipeline)
        decision_trace = dict(raw_decision_trace)

        narrative_dict = getattr(result, "_narrative_dict", None) or getattr(result, "narrative", None)
        if not isinstance(narrative_dict, dict):
            narrative_dict = {}

        narrative = self._build_narrative(result, narrative_dict)

        top_positive = narrative_dict.get("top_positive", []) if isinstance(narrative_dict, dict) else []
        top_negative = narrative_dict.get("top_negative", []) if isinstance(narrative_dict, dict) else []
        key_risks = narrative_dict.get("key_risks", []) if isinstance(narrative_dict, dict) else []
        if not isinstance(top_positive, list):
            top_positive = []
        if not isinstance(top_negative, list):
            top_negative = []
        if not isinstance(key_risks, list):
            key_risks = []

        flags_list_dict = [self._flag_to_dict(f) for f in result.flags] if result.flags else []

        data_validator_report = getattr(result, "_data_validator_report", {}) or {}
        validator_decision_flags = data_validator_report.get("decision_flags", [])
        for vf in validator_decision_flags:
            if isinstance(vf, dict):
                flags_list_dict.append(vf)

        unique_flags = []
        seen_flag_ids = set()
        for f in flags_list_dict:
            fid = f.get("flag_id") or f.get("flag") or str(f)
            if fid not in seen_flag_ids:
                seen_flag_ids.add(fid)
                unique_flags.append(f)
        flags_list_dict = unique_flags

        flag_audit = build_flag_audit({"flags": flags_list_dict})
        flag_counts = flag_audit["flag_counts"]
        # FIX-#2a (app5): decision_affecting must count cap-reducing flags
        # (recommendation_cap<5), even when diagnostic_only=True. The current
        # build_flag_audit excludes diagnostic-only flags from the count,
        # hiding cap effects on stars. A flag with cap<5 DID affect decision.
        _cap_reducing_fix2a = [
            _f for _f in flags_list_dict
            if isinstance(_f, dict) and (
                _f.get("recommendation_cap", 5) < 5
                or (not _f.get("diagnostic_only", False) and _f.get("impact", 0) != 0)
            )
        ]
        if isinstance(flag_counts, dict):
            flag_counts["decision_affecting"] = len(_cap_reducing_fix2a)
            flag_counts["note"] = (
                "diagnostic_only = flags with diagnostic_only=True (no score effect). "
                "decision_affecting = flags that actually reduced cap or had nonzero "
                "impact (including diagnostic-only flags whose recommendation_cap<5)."
            )
        active_flags = flag_audit["active_flags"]
        flag_inventory = flag_audit["flag_inventory"]

        factor_audit = getattr(result, "_factor_audit", None)
        if not isinstance(factor_audit, dict):
            raise FISError("P1: result._factor_audit must be dict")

        # PATCH-53: rebuild factor audit from runtime evidence if empty.
        # FactorRegistry._applied_factors may be empty because the registry
        # is recreated per-run. Runtime effect_observations are ground truth.
        _fa_empty = (
            not factor_audit.get("factors")
            and not factor_audit.get("applied_factors")
        )
        if _fa_empty:
            _re = getattr(result, "_runtime_evidence", {}) or {}
            _obs = _re.get("effect_observations") or []
            _applied = []
            _rejected = []
            for _o in _obs:
                if not isinstance(_o, dict):
                    continue
                _entry = {
                    "effect_id": _o.get("effect_id"),
                    "channel": _o.get("target_layer") or "unknown",
                    "effect": _o.get("numeric_impact") or 0,
                    "source_thresholds": _o.get("source_threshold_ids") or [],
                    "applied": bool(_o.get("applied")),
                }
                if _entry["applied"]:
                    _applied.append(_entry)
                else:
                    _rejected.append(_entry)
            factor_audit["applied_factors"] = _applied
            factor_audit["rejected_factors"] = _rejected
            factor_audit["total_events"] = len(_obs)
            factor_audit["_rebuilt_from"] = "runtime_evidence.effect_observations"
            factor_audit["_rebuild_note"] = "PATCH-53: registry was empty; rebuilt."

        # FIX-04: canonical 'factors' dict for Mode A / Mode+ projection.
        # The registry's audit_report does not include this key, so the
        # projection sees {}. Populate from applied_factors so downstream
        # consumers (Mode A factor_double_counting_audit.factors) get a
        # non-empty overview keyed by effect_id.
        if not isinstance(factor_audit.get("factors"), dict) or not factor_audit.get("factors"):
            _factors_map = {}
            for _entry in (factor_audit.get("applied_factors") or []):
                if not isinstance(_entry, dict):
                    continue
                _key = _entry.get("effect_id") or _entry.get("factor_name")
                if _key:
                    _factors_map[_key] = _entry
            factor_audit["factors"] = _factors_map

        final_applied_effects = getattr(result, '_final_applied_effects', {})
        if final_applied_effects:
            factor_audit['final_applied_effects'] = final_applied_effects
            factor_audit['dedup_reconciliation_note'] = "Final applied effects after dedup. raw_total_delta vs dedup_total_delta shows the effect of deduplication."

        diagnostics_raw = getattr(result, "_module_details", {}).get("diagnostics", {}) or {}
        diagnostics_clean = self._clean_internal_fields(copy.deepcopy(diagnostics_raw))

        interaction_dict = self._build_interaction(result)

        dynamic_weights = getattr(result, "_dynamic_weights", {})
        if not isinstance(dynamic_weights, dict):
            dynamic_weights = {}

        confidence_trace = getattr(result, "_confidence_trace", {}) or {}
        data_trust_trace = getattr(result, "_data_trust_trace", {}) or {}

        anomalies = getattr(result, "_anomalies", anomaly_details)
        if not isinstance(anomalies, list):
            anomalies = anomaly_details

        calibration = getattr(result, "_calibration", None)
        if not isinstance(calibration, dict):
            calibration = {}
        policies = calibration.get("policies", {}) if isinstance(calibration, dict) else {}

        # FIX-24: bubble_risk and pre_priced_growth are diagnostic layers
        # that live outside RiskEngine's risk_components. Append them to
        # risk_data["diagnostic_levels"] when their level is HIGH/EXTREME so
        # risk_summary.diagnostic_risk_levels is complete for audit and AI.
        try:
            _diag_extras = risk_data.get("diagnostic_levels")
            if not isinstance(_diag_extras, list):
                _diag_extras = []
                risk_data["diagnostic_levels"] = _diag_extras
            _cal_diag = calibration if isinstance(calibration, dict) else {}
            _bubble = _cal_diag.get("bubble_risk") or {}
            if isinstance(_bubble, dict):
                _bl = str(_bubble.get("bubble_level", "")).strip().upper()
                if _bl in ("HIGH", "EXTREME"):
                    _diag_extras.append({
                        "component": "bubble_risk",
                        "level": _bl.lower(),
                        "score": _bubble.get("bubble_score"),
                        "source": "bubble_risk_engine",
                    })
            _ppg = _cal_diag.get("pre_priced_growth") or {}
            if isinstance(_ppg, dict):
                _pl = str(_ppg.get("pre_priced_level", "")).strip().upper()
                if _pl in ("HIGH", "EXTREME"):
                    _diag_extras.append({
                        "component": "pre_priced_growth",
                        "level": _pl.lower(),
                        "score": _ppg.get("pre_priced_score"),
                        "source": "pre_priced_growth_engine",
                    })
        except Exception as _e_dl:
            logger.warning("FIX-24: diagnostic_levels enrichment failed: %s", _e_dl)

        policy_modifiers = getattr(result, "_policy_modifiers", {})
        if not isinstance(policy_modifiers, dict):
            policy_modifiers = {}
        # app16: enrich with applied rule names so AI can attribute
        # policy deltas. The raw multipliers are already present; the
        # rule identity was missing.
        _pm_rules = []
        _pm_raw = getattr(result, "_policy_rules_applied", None)
        if isinstance(_pm_raw, list):
            for _r in _pm_raw:
                if isinstance(_r, dict):
                    _pm_rules.append({
                        "rule": _r.get("rule"),
                        "reason": _r.get("reason"),
                        "modifier": _r.get("modifier"),
                    })
        policy_modifiers["_rules_applied"] = _pm_rules
        policy_modifiers["_rules_count"] = len(_pm_rules)

        evidence_weights = calibration.get("evidence_weights", {})
        if not evidence_weights:
            evidence_weights = self.config.get("weights", "base_weights", default={})

        regime_info = calibration.get("regime", {})
        weight_source = "unknown"
        if isinstance(regime_info, dict):
            weight_source = regime_info.get("recommended_weight_profile", "unknown")

        # app3: if industry-aware weights were actually used, reflect
        # that in weight_source (previously misleading — reported regime
        # profile even when industry profile governed the weighting).
        _ind_ws = getattr(result, "_industry_resolution", None)
        if isinstance(_ind_ws, dict) and _ind_ws.get("source") == "industry":
            _ik = _ind_ws.get("industry_key") or "unknown"
            weight_source = "INDUSTRY:" + str(_ik)
        inflation_regime = calibration.get("inflation_regime", "unknown")

        model_policy = {
            "growth_source_mapping": calibration.get("growth_source_mapping", {}),
            "real_roe_policy": policies.get("real_roe_policy", "diagnostic_only"),
            "inflation_regime": inflation_regime,
            "economic_reality": self.config.get("economic_reality", default={}),
            "real_roe_penalty_enabled": self.config.get(
                "profitability", "real_roe_penalty_enabled", default=False
            ),
            "debt_equity_scoring": policies.get("debt_equity_scoring", "diagnostic_only"),
            "evidence_weighting_policy": calibration.get("evidence_weighting_policy", "fixed_base_weights"),
            "use_coverage_reliability": self.config.get(
                "analyzers", "use_coverage_reliability", default=False
            ),
            "anomaly_policy": calibration.get("anomaly_policy", "reliability_weighted"),
            "data_risk_blocking_policy": "diagnostic_only",
        }
        model_policy["effect_chain_order"] = self.effect_chain_order
        model_policy["dedup_apply_order_note"] = "Dedup is applied AFTER FactorRegistry population. Legacy apply_dedup_results_from_trace hook was removed in J-3; see FactorRegistry.get_audit_report() for reconciliation."
        model_policy["coverage_policy"] = {
            "use_coverage_reliability": self.config.get('analyzers', 'use_coverage_reliability', default=True),
            "note": "When True, module coverage is weighted by field reliability. When False, coverage may be misleading if data is missing."
        }

        threshold_snapshot = getattr(result, "_threshold_snapshot", None)
        if threshold_snapshot:
            star_boundaries = threshold_snapshot.get("star_boundaries")
            classification_thresholds = threshold_snapshot.get("classification_thresholds")
            risk_level_thresholds = threshold_snapshot.get("risk_level_thresholds")
            gate_thresholds_snapshot = threshold_snapshot.get("gate_thresholds")
        else:
            star_boundaries = {
                "five": self.tm.get_value("THR_STARS_FIVE"),
                "four": self.tm.get_value("THR_STARS_FOUR"),
                "three": self.tm.get_value("THR_STARS_THREE"),
                "two": self.tm.get_value("THR_STARS_TWO"),
                "one": self.tm.get_value("THR_STARS_ONE"),
            }
            classification_thresholds = {
                "near_buy": self.tm.get_value("THR_CLASSIFICATION_NEAR_BUY", default=66.0),
                "watchlist": self.tm.get_value("THR_CLASSIFICATION_WATCHLIST", default=50.0),
                "hold": self.tm.get_value("THR_CLASSIFICATION_HOLD", default=42.0),
                "neutral": self.tm.get_value("THR_CLASSIFICATION_NEUTRAL", default=30.0),
            }
            risk_level_thresholds = {
                "critical": self.tm.get_value("THR_RISK_LEVEL_CRITICAL", default=30.0),
                "high": self.tm.get_value("THR_RISK_LEVEL_HIGH", default=20.0),
                "medium": self.tm.get_value("THR_RISK_LEVEL_MEDIUM", default=10.0),
                "low": 0,
            }
            gate_thresholds_snapshot = self.gate_thresholds

        momentum_formula = (
            "real_return = (1 + nominal_return) / (1 + period_inflation) - 1; "
            "scoring_input = copysign(log1p(abs(real_return)), real_return)"
        )

        runtime_evidence = getattr(result, "_runtime_evidence", {})
        threshold_verification = getattr(result, "_threshold_verification", [])
        config_hash = getattr(result, "config_hash", None)

        decision_confidence = getattr(result, "_decision_confidence", None)
        if decision_confidence is None:
            raise FISError("P1: result._decision_confidence missing")
        if not isinstance(decision_confidence, dict):
            raise FISError("P1: result._decision_confidence must be dict")

        raw_gate = decision_confidence.get("gate")
        normalized_gate = self._normalize_decision_gate(raw_gate)
        decision_confidence = dict(decision_confidence)
        decision_confidence["gate"] = normalized_gate

        classification_basis = decision_trace.get("classification_basis")
        if not isinstance(classification_basis, str) or not classification_basis.strip():
            raise FISError("P1: classification_basis missing or empty in decision_trace")
        classification = self._build_classification(result)
        classification["classification_basis"] = classification_basis

        if not decision_usable:
            classification["label"] = "no_verdict"
            classification["classification_status"] = "no_verdict"
            # FIX-18: preserve memberships <-> label invariant when decision is
            # unusable. Ensures memberships has a 'no_verdict' key and that the
            # scalar membership/membership_probability fields reflect it, so
            # external consumers can consistently join label <-> memberships.
            _mems = classification.get("memberships")
            if isinstance(_mems, dict):
                _mems = dict(_mems)
                _mems["no_verdict"] = 1.0
                classification["memberships"] = _mems
                classification["membership"] = 1.0
                classification["membership_probability"] = 1.0

        constraint_applied = decision_trace.get("constraint_applied")
        if not isinstance(constraint_applied, bool):
            raise FISError("P1: decision_trace.constraint_applied must be bool")

        if constraint_applied:
            constraint_trace = decision_trace.get("constraint_trace")
            if not isinstance(constraint_trace, list):
                raise FISError("P1: constraint_trace must be list when constraint_applied=True")
        else:
            constraint_trace = decision_trace.get("constraint_trace", [])
            if constraint_trace is None:
                constraint_trace = []
            elif not isinstance(constraint_trace, list):
                raise FISError("P1: constraint_trace must be list or None")

        causal_audit = getattr(result, "_causal_audit", None)
        if not isinstance(causal_audit, dict):
            raise FISError("P1: result._causal_audit must be dict")

        drivers = getattr(result, "_drivers", None)
        if not isinstance(drivers, list):
            raise FISError("P1: result._drivers must be list")

        data_quality = self._build_data_quality(result, cleaned, unified_warnings_data)
        missing_data_summary = getattr(result, '_missing_data_summary', {})
        if missing_data_summary:
            data_quality['missing_data_summary'] = missing_data_summary
            data_quality['missing_data_note'] = "List of fields with MISSING or DEGRADED status. These fields are excluded from scoring or have reduced reliability."

        config_snapshot = getattr(result, "config_snapshot", {})
        if not isinstance(config_snapshot, dict):
            config_snapshot = {}

        metadata_inflation = getattr(result, "annual_inflation", None)
        snapshot_inflation = config_snapshot.get("inflation", {}).get("annual", None)
        calibration_inflation = calibration.get("inflation", None)

        if metadata_inflation is not None and snapshot_inflation is not None:
            if not math.isclose(float(metadata_inflation), float(snapshot_inflation), abs_tol=1e-9):
                raise FISError(
                    f"P0: Inflation mismatch: metadata={metadata_inflation}, config_snapshot={snapshot_inflation}"
                )
        if metadata_inflation is not None and calibration_inflation is not None:
            if not math.isclose(float(metadata_inflation), float(calibration_inflation), abs_tol=1e-9):
                raise FISError(
                    f"P0: Inflation mismatch: metadata={metadata_inflation}, calibration={calibration_inflation}"
                )

        module_scores_for_recon = {}
        for mod in ["profitability", "growth", "valuation", "financial_health", "momentum"]:
            raw_score = result._module_details.get(mod, {}).get("score")
            if raw_score is None:
                raw_score = getattr(result.module_scores, mod)
            module_scores_for_recon[mod] = raw_score

        weighted_module_score_engine = raw_score_pipeline.get("weighted_module_score")
        if weighted_module_score_engine is None:
            wms = sum(
                module_scores_for_recon[mod] * evidence_weights.get(mod, 0)
                for mod in ["profitability", "growth", "valuation", "financial_health", "momentum"]
            )
            weighted_module_score_engine = wms
            score_pipeline["weighted_module_score"] = weighted_module_score_engine

        reconstruction_audit = self._build_reconstruction_audit(
            module_scores=module_scores_for_recon,
            effective_weights=evidence_weights,
            weighted_module_score_engine=weighted_module_score_engine,
            weight_source=weight_source,
        )

        if not reconstruction_audit.get("reconstruction_passed", True):
            raise FISError(
                "P0: Weighted module score reconstruction failed: "
                f"{reconstruction_audit.get('error')}"
            )

        lineage_trace = {}
        for field_name, rec_dict in lineage.items():
            if field_name in {"roe", "roa", "debt_to_asset", "operating_cash_to_revenue", "gross_margin_ttm", "revenue_growth_1m"}:
                lineage_trace[field_name] = {
                    "original_value": rec_dict.get("original_value"),
                    "final_value": rec_dict.get("final_value"),
                    "unit_type": rec_dict.get("unit_type"),
                    "transformations": rec_dict.get("transformations", [])[-3:],
                    "data_status": rec_dict.get("data_status"),
                    "scoring_eligibility": rec_dict.get("scoring_eligibility"),
                    "decision_eligibility": rec_dict.get("decision_eligibility"),
                    "period_alignment_status": rec_dict.get("period_alignment_status"),
                    "diagnostic_value": rec_dict.get("diagnostic_value"),
                    "effective_scoring_input": rec_dict.get("effective_scoring_input"),
                    "reliability": rec_dict.get("reliability"),
                }

        derived_trace = {}
        derived = getattr(result, "_derived", None)
        if derived is not None and hasattr(derived, "_trace"):
            derived_trace = copy.deepcopy(derived._trace)
        # FIX-#5 (app5): intrinsic_growth and leverage_adjusted_roe compute
        # from roe_real (inflation-adjusted) but trace claims 'roe'. The
        # numeric value is correct; only the label is wrong.
        if isinstance(derived_trace, dict):
            for _fk_fix5 in ("intrinsic_growth", "leverage_adjusted_roe"):
                _fentry_fix5 = derived_trace.get(_fk_fix5)
                if isinstance(_fentry_fix5, dict):
                    _fins_fix5 = _fentry_fix5.get("inputs")
                    if isinstance(_fins_fix5, list) and "roe" in _fins_fix5 and "roe_real" not in _fins_fix5:
                        _fentry_fix5["inputs"] = [
                            "roe_real" if _x == "roe" else _x for _x in _fins_fix5
                        ]
                        _fentry_fix5["_label_fix"] = (
                            "app5: FIX-#5 relabeled roe->roe_real; value computes from roe_real."
                        )

        raw_module_scores = {
            mod: getattr(result.module_scores, mod)
            for mod in ["profitability", "growth", "valuation", "financial_health", "momentum"]
        }
        raw_module_scores_meta = {
            "scale": "0-100",
            "source": "module_scores.<module>",
            "eligible": True,
            "coverage": None,
            "effective_weight": evidence_weights,
        }
        # FIX-#2 (app2b): explicit note for sum =~ 0.99 display block
        raw_module_scores_meta["effective_weight_note"] = (
            "F-138 (app35): effective_weight uses round(v, 2) per module. "
            "sum ~= 0.99 is expected from per-module rounding and is NOT a bug. "
            "For decision-math / full-precision, read "
            "score_reconciliation.module_contributions_raw.*.weight "
            "(FULL RAW, sums exactly to 1.0). "
            "This block is DISPLAY ONLY."
        )

        decision_state_output = copy.deepcopy(decision_state)
        missing_data_warnings = decision_state.get('missing_data_warnings', {})
        if missing_data_warnings:
            decision_state_output['missing_data_warnings'] = missing_data_warnings
        decision_state_output.pop("classification", None)

        decision_state_output["display_recommendation"] = display_recommendation
        decision_state_output["decision_grade"] = decision_grade
        decision_state_output["recommendation_qualifier"] = qualifier
        decision_state_output["decision_strength"] = decision_strength
        decision_state_output["decision_strength_reason"] = decision_strength_reason

        star_thresholds = {
            "5": star_boundaries.get("five"),
            "4": star_boundaries.get("four"),
            "3": star_boundaries.get("three"),
            "2": star_boundaries.get("two"),
            "1": star_boundaries.get("one"),
        }
        star_basis = {
            "method": "confidence_manager_star_thresholds",
            "score_for_stars": final_score_canonical,
            "conviction": decision_confidence.get("conviction"),
            "thresholds": star_thresholds,
            "final_stars": stars,
        }
        final_decision["star_basis"] = star_basis
        if "stars" not in decision_state_output:
            decision_state_output["stars"] = {}
        decision_state_output["stars"]["star_basis"] = star_basis
        result_dict_star_basis = {
            "score": final_score_canonical,
            "score_thresholds": star_thresholds,
            "cap": decision_trace.get('max_allowed_stars'),
            "cap_reason": final_decision.get("limiting_reasons", []),
            "effective_stars": stars,
        }

        compact_trace = self._build_compact_decision_trace(result, decision_trace, final_decision)

        _serialized_unit_contract, _serialized_unit_contract_details = (
            _build_serialized_unit_contract(raw_data, cleaned)
        )

        result_dict = {
            "status": "ok",
            "unit_contract": _serialized_unit_contract,
            "unit_contract_details": _serialized_unit_contract_details,
            "analysis_valid": True,
            "final_score": final_score_canonical,
            "final_score_canonical": final_score_canonical,
            "metadata": {
                "symbol": result.symbol,
                "analysis_date": result.analysis_date,
                "version": f"FIS v{self.config_version}",
                "annual_inflation": metadata_inflation,
                "annual_inflation_unit": "ratio",
                "trace_id": trace_id,
                "calculation_id": calculation_id,
                "config_hash": config_hash,
                "input_hash": input_hash,
                "session_id": self.session_id,
                # PATCH-S02: expose semantic schema version in Mode A metadata
                "semantic_schema_version": _SEMANTIC_SCHEMA_VERSION,
                # Phase 7 app55: surface persisted snapshot_id (None if disabled)
                "snapshot_id": getattr(result, "_snapshot_id", None),
                # A-01: explicit separation of report generation
                # time from financial period. metadata.analysis_date
                # retains its historical meaning (report generation
                # time), but the new fields make the distinction
                # explicit for downstream consumers.
                "report_generated_at": result.analysis_date,
                "financial_period_status": (
                    getattr(result, "source_period_identity", {}) or {}
                ).get("status", "UNKNOWN"),
                "period_key": (
                    (getattr(result, "source_period_identity", {}) or {}).get("period_key")
                    or getattr(result, "period_key", None)
                ),
            },
            # ===== B-11 FIX: Immutable Audit Metadata =====
            "_audit_metadata": self._build_audit_metadata(
                config_hash=config_hash,
                module_versions=runtime_module_versions or build_module_versions(strict=False),
                pipeline_version=MODULE_VERSION,
            ),
            "input_data": self._a01_enrich_input_data(raw_data, result),
            "data_pipeline": {
                "input": self._safe_input(raw_data),
                "normalized": {
                    "warnings": warnings,
                    "lineage": lineage,
                    "lineage_trace": lineage_trace,
                    "anomaly_details": anomaly_details,
                    "debt_to_equity": getattr(cleaned, "debt_to_equity", None) if cleaned else None,
                    "payout_ratio": getattr(cleaned, "payout_ratio", None) if cleaned else None,
                    "p_d": getattr(cleaned, "p_d", None) if cleaned else None,
                    "roe_consistency_audit": copy.deepcopy(getattr(cleaned, "_roe_consistency_audit", {})) if cleaned else {},
                },
            },
            "derived_metrics": self._safe_derived(result),
            "derived_metrics_trace": derived_trace,
            "module_scores": self._extract_module_scores(result, evidence_weights),
            "raw_module_scores": raw_module_scores,
            "raw_module_scores_meta": raw_module_scores_meta,
            "evidence_score": result.evidence_score,
            "evidence_breakdown": getattr(result, "_evidence_breakdown", {}),
            "policy_modifiers": policy_modifiers,
            "dynamic_weights": dynamic_weights,
            "interaction": interaction_dict,
            "flags": flags_list_dict,
            "flag_counts": flag_counts,
            "active_flags": active_flags,
            "flag_inventory": flag_inventory,
            "confidence": self._build_confidence(result, confidence_trace, data_trust_trace),
            "conviction_trace": confidence_trace.get("conviction", {}),
            "decision_confidence": decision_confidence,
            "risk": risk_data["risk_legacy"],
            "risk_payload": risk_data["risk_payload"],
            "risk_score": risk_data["risk_legacy"]["absolute_risk"],
            "risk_components": risk_data["risk_components"],
            "data_risk": risk_data["data_risk"],
            "classification": classification,
            "constraints": {
                "constraint_trace": constraint_trace,
                "max_stars": decision_trace.get("max_allowed_stars"),
                "constraint_applied": constraint_applied,
            },
            "score_pipeline": score_pipeline,
            "final_decision": final_decision,
            "decision_state": decision_state_output,
            "diagnostics": {
                **diagnostics_clean,
                "score_integrity": {
                    "source": "result.final_score_canonical",
                    "canonical_score": canonical,
                    "legacy_score": legacy,
                    "status": "ok",
                    "mismatches": [],
                    "public_score": canonical,
                    "one_final_score": True,
                    "reconstruction_passed": reconstruction_audit.get("reconstruction_passed", True),
                },
                "coverage_policy": {
                    "use_coverage_reliability": self.config.get('analyzers', 'use_coverage_reliability', default=True),
                    "note": "Module coverage may be misleading if use_coverage_reliability is False and critical data is missing."
                }
            },
            "calibration": calibration,
            "config_snapshot": config_snapshot,
            "full_trace": _compact_full_trace(raw_trace or []),
            "score_trail": (getattr(result, "_score_trail", []) or []),
            "narrative": narrative,
            "breadth": self._build_breadth(result),
            "decision_trace": decision_trace,
            "decision_trace_compact": compact_trace,
            "opportunity_state": getattr(result, "_opportunity_state", {}),
            "causal_audit": causal_audit,
            "eligibility_trace": getattr(result, "_eligibility_trace", []),
            "input_fate": self._build_input_fate(raw_data, cleaned),
            "factor_double_counting_audit": factor_audit,
            "anomalies": anomalies,
            "model_policy": model_policy,
            "module_weights": evidence_weights,
            "weight_source": weight_source,
            "economic_regime": {
                "inflation_regime": inflation_regime,
                "recommended_weight_profile": weight_source,
            },
            "reconstruction_audit": reconstruction_audit,
            "thresholds": {
                "star_boundaries": star_boundaries,
                "classification_thresholds": classification_thresholds,
                "risk_level_thresholds": risk_level_thresholds,
                "gate_thresholds": gate_thresholds_snapshot,
                "momentum_formula": momentum_formula,
            },
            "runtime_evidence": runtime_evidence_full,
            "effect_summary": effect_summary,
            "threshold_verification": threshold_verification,
            "drivers": drivers,
            "data_quality": data_quality,
            "risk_summary": {
                "scored_risk_level": risk_level,
                "diagnostic_risk_levels": risk_data["diagnostic_levels"],
            },
            "star_basis": result_dict_star_basis,
            "top_positive": top_positive,
            "top_negative": top_negative,
            "key_risks": key_risks,
            "fallbacks": [
                fb.to_dict() if hasattr(fb, 'to_dict') else fb
                for fb in getattr(result, 'fallbacks', [])
            ],
        }

        star_threshold_values = [
            star_boundaries.get("one"),
            star_boundaries.get("two"),
            star_boundaries.get("three"),
            star_boundaries.get("four"),
            star_boundaries.get("five"),
        ]
        if any(v is None for v in star_threshold_values):
            star_threshold_values = [0, 45, 55, 65, 75]
        stars_basis = {
            "threshold_family": "STARS",
            "runtime_resolved": True,
            "thresholds": star_threshold_values,
            "source": "threshold_registry"
        }
        result_dict["stars_basis"] = stars_basis

        gate = decision_confidence.get("gate")
        threshold = decision_state.get("confidence", {}).get("gate_threshold")
        if threshold is None:
            if gate == "full":
                threshold = self.gate_thresholds.get("FULL", 0.65)
            elif gate == "conditional":
                threshold = self.gate_thresholds.get("CONDITIONAL", 0.50)
            elif gate == "weak":
                threshold = self.gate_thresholds.get("WEAK", 0.40)
            else:
                threshold = self.gate_thresholds.get("NO_VERDICT", 0.40)
        reason_code = getattr(result, "gate_reason_code", None)
        if reason_code is None:
            if gate == "no_verdict":
                reason_code = "NO_VERDICT_GATE"
            elif gate == "weak":
                reason_code = "WEAK_GATE_ALLOWED"
            elif gate == "conditional":
                reason_code = "CONDITIONAL_GATE_ALLOWED"
            else:
                reason_code = "FULL_GATE_PASSED"
        gate_rule = {
            "gate": gate,
            "threshold": threshold,
            "decision_usable": decision_usable,
            "reason_code": reason_code,
            "resolved_from": "config_or_threshold"
        }

        data_risk_gate_policy = getattr(result, "data_risk_gate_policy", "unknown")
        data_risk_gate_applied = getattr(result, "data_risk_gate_applied", False)
        data_risk_warning = None
        data_risk_level_current = risk_data["data_risk"].get("level")
        if data_risk_level_current in ("high", "critical") and data_risk_gate_policy == "none":
            data_risk_warning = f"Data risk level is {data_risk_level_current} but data_risk_gate_policy is 'none'."
            if data_risk_warning not in final_decision["limiting_reasons"]:
                final_decision["limiting_reasons"].append(data_risk_warning)

        decision_context = {
            "opportunity_state": getattr(result, "_opportunity_state", {}),
            "confidence_gate": gate,
            "decision_usable": decision_usable,
            "limiting_reasons": final_decision.get("limiting_reasons", []),
            "gate_rule": gate_rule,
            "data_risk_gate_policy": data_risk_gate_policy,
            "data_risk_gate_applied": data_risk_gate_applied,
            "data_risk_warning": data_risk_warning,
        }
        result_dict["decision_context"] = decision_context

        # Phase 3.5a-cont: surface industry weight resolution for audit
        _industry_resolution = getattr(result, "_industry_resolution", None)
        if isinstance(_industry_resolution, dict):
            result_dict["industry_resolution"] = _industry_resolution
        else:
            result_dict["industry_resolution"] = {
                "source": "unavailable",
                "industry_key": None,
                "industry_source": "unknown",
                "profile_hash": None,
                "audit_note": "pipeline did not expose _industry_resolution",
            }

        # ✅ D-1: hierarchical decision layers.
        # Explicit separation of the four layers that compose a decision.
        # Each layer answers a different question; conflation is a
        # documented source of confusion (see PROJECTION_CONTRACT.md).
        # Pure projection: no recomputation, no scoring.
        try:
            _sp = score_pipeline or {}
            _rp = risk_data.get("risk_payload", {}) or {}
            _fund = _rp.get("fundamental", {}) or {}
            _combined = _rp.get("combined", {}) or {}
            _ds = decision_state or {}
            _stars = _ds.get("stars", {}) or {}

            _score_layer = {
                "base": _sp.get("weighted_module_score"),
                "final": final_score_canonical,
            }
            _b = _score_layer["base"]
            if isinstance(_b, (int, float)) and isinstance(final_score_canonical, (int, float)):
                _score_layer["delta"] = round(final_score_canonical - _b, 4)
            else:
                _score_layer["delta"] = None

            _risk_layer = {
                "fundamental_score": _fund.get("score"),
                "fundamental_level": _fund.get("level"),
                "decision_score": _combined.get("score"),
                "decision_level": _combined.get("level"),
            }

            _conf_layer = {
                "conviction": decision_confidence.get("conviction"),
                "confidence_score": decision_confidence.get("score"),
                "gate": decision_confidence.get("gate"),
                "decision_usable": decision_confidence.get("decision_usable"),
            }

            _decision_layer = {
                "canonical_recommendation": final_decision.get("canonical_recommendation"),
                "decision_grade": final_decision.get("decision_grade"),
                "stars_base": _stars.get("base"),
                "stars_final": final_decision.get("stars_count"),
                "stars_max_allowed": _stars.get("max_allowed"),
            }

            result_dict["decision_context"]["hierarchical_layers"] = {
                "score": _score_layer,
                "risk": _risk_layer,
                "confidence": _conf_layer,
                "decision": _decision_layer,
                "note": (
                    "D-1: hierarchical layers. "
                    "Score -> Risk -> Confidence -> Decision. "
                    "Each layer is derived from the previous, but they "
                    "answer different questions and must not be conflated."
                ),
            }
        except Exception as _dl_err:
            logger.warning(
                f"D-1: hierarchical_layers projection failed: {_dl_err}",
                exc_info=True,
            )
            result_dict["decision_context"]["hierarchical_layers"] = {
                "error": str(_dl_err),
                "note": "D-1: projection failed (non-fatal).",
            }

        # F0-2c: surface canonical_gate status for audit and AI-consumers
        result_dict["canonical_gate_status"] = getattr(result, "_canonical_gate_status", None) or {
            "strict_blocked_policy": None,
            "blocked_penalty_enabled": None,
            "blocked_fields_detected": 0,
            "penalty_applied": False,
            "penalty_value": None,
            "source_location": "unknown",
            "note": "F0-2c fallback: _canonical_gate_status missing on result (F0-2b may not be active)",
        }

        confidence_dict = result_dict["confidence"]
        decision_confidence_dict = result_dict["decision_confidence"]
        result_dict["decision_reliability"] = {
            "conviction": confidence_dict.get("conviction"),
            "confidence": confidence_dict.get("confidence_score"),
            "gate": decision_confidence_dict.get("gate"),
            "decision_usable": decision_confidence_dict.get("decision_usable"),
            "stability": confidence_dict.get("stability"),
            "data_trust": confidence_dict.get("data_trust"),
            "description": "How reliable the final decision is"
        }

        result_dict["provenance"] = {
            "version": f"FIS v{self.config_version}",
            "system_build_id": SYSTEM_BUILD_ID,
            "config_version": self.config_version,
            "runtime": "python",
            "trace_id": trace_id,
            "calculation_id": calculation_id,
            "config_hash": config_hash,
            "input_hash": input_hash,
            "module_versions": runtime_module_versions or build_module_versions(strict=False),  # ✅ PATCH-05b
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "annual_inflation": self.annual_inflation,
            "annual_inflation_source": "user_input_from_gui",
        }

        # ✅ F‑40 + F‑19 + F‑33: افزودن Runtime Manifest کامل
        try:
            config_snapshot_for_manifest = {}
            if hasattr(self.config, "to_dict"):
                try:
                    config_snapshot_for_manifest = self.config.to_dict()
                except Exception:
                    config_snapshot_for_manifest = {}
            elif hasattr(self.config, "get_all"):
                try:
                    config_snapshot_for_manifest = self.config.get_all()
                except Exception:
                    config_snapshot_for_manifest = {}

            # PATCH-48: fallback to already-extracted config_snapshot
            # Fixes: manifest.config_hash was md5({}) = 99914b932bd37a50
            if not config_snapshot_for_manifest:
                if isinstance(config_snapshot, dict) and config_snapshot:
                    config_snapshot_for_manifest = config_snapshot
                elif hasattr(self.config, "config") and isinstance(self.config.config, dict):
                    config_snapshot_for_manifest = self.config.config

            manifest = build_runtime_manifest(
                config=config_snapshot_for_manifest,
                config_version=self.config_version,
                annual_inflation=self.annual_inflation,
                trace_id=trace_id,
                calculation_id=calculation_id,
                input_hash=input_hash,
                config_hash=config_hash,  # PATCH-A6: canonical from pipeline
                analysis_run_id=trace_id,  # standalone identity; batch boundary overrides with parent ID
            )

            # ✅ F‑19: افزودن runtime evidence summary از collector
            try:
                if self.runtime_collector and hasattr(self.runtime_collector, "build_manifest_summary"):
                    manifest["runtime_evidence_summary"] = (
                        self.runtime_collector.build_manifest_summary()
                    )
                elif self.runtime_collector and hasattr(self.runtime_collector, "snapshot"):
                    snap = self.runtime_collector.snapshot()
                    manifest["runtime_evidence_summary"] = {
                        "summary": snap.get("summary", {}),
                        "effect_health_status_counts": (
                            snap.get("effect_health_summary", {}).get("status_counts", {})
                        ),
                        "determinism_note": snap.get("determinism_note", {}),
                    }
            except Exception as e:
                logger.warning(f"F‑19: failed to attach runtime_evidence_summary: {e}")
                manifest["runtime_evidence_summary"] = {"error": str(e)}

            # ✅ F‑33: افزودن Scoring Method از ScoreEngine به manifest
            # APP72: prefer snapshot from pipeline (ScoreEngine registry
            # is already cleared by the time we build the manifest).
            try:
                snapshot = getattr(result, "_scoring_method_snapshot", None)
                if isinstance(snapshot, dict) and snapshot:
                    manifest["scoring_method_info"] = snapshot
                else:
                    from score_engine import ScoreEngine
                    active_engine = None
                    with ScoreEngine._registry_lock:
                        if ScoreEngine._instances:
                            active_engine = next(iter(ScoreEngine._instances.values()))
                    if active_engine is not None and hasattr(active_engine, "get_scoring_method_info"):
                        manifest["scoring_method_info"] = active_engine.get_scoring_method_info()
                    else:
                        manifest["scoring_method_info"] = {
                            "scoring_method": "unknown",
                            "resolved_from": "unavailable",
                            "note": "No scoring_method_snapshot on result and no active ScoreEngine instance.",
                        }
            except Exception as e:
                logger.warning(f"F‑33/APP72: failed to attach scoring_method_info: {e}")
                manifest["scoring_method_info"] = {"error": str(e)}

            manifest["decision_contract_version"] = build_module_versions(strict=False).get(
                "decision_contract", "unknown"
            )

            # app8 / ISSUE-03: surface contract decisions in manifest
            try:
                from contract_registry import (
                    list_active_contracts, list_unresolved_contracts,
                )
                _active = list_active_contracts()
                _unres = list_unresolved_contracts()
                manifest["contract_status_registry"] = {
                    "active_count": len(_active),
                    "unresolved_count": len(_unres),
                    "unresolved_ids": [c.contract_id for c in _unres],
                    "active_ids": [c.contract_id for c in _active],
                }
            except Exception as _e_csr:
                manifest["contract_status_registry"] = {
                    "error": type(_e_csr).__name__ + ": " + str(_e_csr),
                }

            result_dict["runtime_manifest"] = manifest

        except Exception as e:
            logger.warning(f"F‑40: failed to build runtime_manifest: {e}")
            result_dict["runtime_manifest"] = {
                "error": str(e),
                "manifest_version": "1.0",
            }

        if isinstance(calibration, dict) and "regime_audit" in calibration:
            result_dict["regime_audit"] = calibration["regime_audit"]

        # PATCH-46/51: decision impact — score_affected_by from 2 sources
        _score_affected_by = []
        _seen_effect_ids = set()
        try:
            # Source 1: analyzer-level effect_observations (with numeric_impact)
            _el_obs = runtime_evidence_full.get("effect_observations", [])
            for _eff in _el_obs:
                if not _eff.get("applied"):
                    continue
                _impact = _eff.get("numeric_impact")
                if _impact is None:
                    continue
                try:
                    _impact_f = float(_impact)
                except (TypeError, ValueError):
                    continue
                if abs(_impact_f) < 1e-9:
                    continue
                _eid = _eff.get("effect_id")
                if _eid in _seen_effect_ids:
                    continue
                _seen_effect_ids.add(_eid)
                _score_affected_by.append({
                    "effect_id": _eid,
                    # S-5 FIX: explicit identifier_type to distinguish
                    # registered effects (in EffectLedger) from synthetic
                    # aggregation traces. See prompt §9: TRACE:*=aggregation.
                    "identifier_type": "registered_effect",
                    "identifier_in_ledger": True,
                    "numeric_impact": round(_impact_f, 4),
                    "impact_scope": (
                        {
                            "module_score": "module",
                            "risk": "risk_components",
                            "flags": "flags",
                            "final_decision": "decision",
                            "recommendation": "decision",
                            "confidence": "confidence",
                            "classification": "classification",
                            "score": "final_score",
                            "diagnostic": "diagnostic",
                        }.get(_eff.get("target_layer") or "unknown",
                              _eff.get("target_layer") or "unknown")
                    ),
                    "impact_unit": "points",
                    "target_field": _eff.get("target_field"),
                    "source_thresholds": _eff.get("source_threshold_ids", []),
                    "source": "effect_observations",
                })

            # PATCH-51: Source 2 — raw_trace (pipeline-level effects)
            _raw_trace = raw_trace if isinstance(raw_trace, list) else []
            for _step in _raw_trace:
                if not isinstance(_step, dict):
                    continue
                _delta = _step.get("delta")
                if _delta is None:
                    continue
                try:
                    _delta_f = float(_delta)
                except (TypeError, ValueError):
                    continue
                if abs(_delta_f) < 1e-9:
                    continue
                _stage = str(_step.get("stage", "unknown"))
                _rc = str(_step.get("reason_code", ""))
                _fid = str(_step.get("factor_id", ""))
                _synth_id = f"TRACE:{_stage}:{_rc}"
                if _synth_id in _seen_effect_ids:
                    continue
                _seen_effect_ids.add(_synth_id)
                _score_affected_by.append({
                    "effect_id": _synth_id,
                    # S-5 FIX: synthetic trace identifier (not in EffectLedger).
                    "identifier_type": "synthetic_trace",
                    "identifier_in_ledger": False,
                    "numeric_impact": round(_delta_f, 4),
                    "impact_scope": "final_score",
                    "impact_unit": "points",
                    "target_field": f"score.{_stage}",
                    "source_thresholds": [],
                    "source": "raw_trace",
                    "factor_id": _fid,
                    "reason_code": _rc,
                })

            _score_affected_by.sort(key=lambda x: abs(x["numeric_impact"]), reverse=True)
        except Exception:
            _score_affected_by = []

        # PATCH-33: star_cap and recommendation-change breakdown (ISSUE-31b)
        _star_caps = []
        _rec_changes = []
        try:
            _dc = decision_state.get("decision_constraints", []) if isinstance(decision_state, dict) else []
            for _c in _dc:
                _rule = _c.get("rule", "")
                if _c.get("effect") == "star_cap":
                    _star_caps.append({
                        "rule": _rule,
                        "detail": _c.get("detail", ""),
                        "source": _c.get("source", ""),
                    })
                elif _c.get("effect") in ("downgrades_recommendation", "blocks_strong_action"):
                    _rec_changes.append({
                        "rule": _rule,
                        "detail": _c.get("detail", ""),
                        "source": _c.get("source", ""),
                    })
        except Exception:
            pass

        # FIX-#4 (app2b): authoritative score delta from raw_trace.
        # score_affected_by mixes impacts at multiple scopes: 'module' entries
        # (e.g. EFF_GROWTH_NEGATIVE_PENALTY) are already reflected INSIDE
        # module_scores and thus inside weighted_module_score/final_score;
        # 'final_score' entries are top-level changes. Summing them as if
        # additive produced inflated totals (e.g. -0.67 + -1.23 = -1.90,
        # while the true delta was only -1.23). This field gives the
        # AUTHORITATIVE total.
        _score_delta_auth = None
        try:
            if isinstance(raw_trace, list) and len(raw_trace) >= 2:
                _first_before = raw_trace[0].get("before")
                _last_after = raw_trace[-1].get("after")
                if (isinstance(_first_before, (int, float))
                        and not isinstance(_first_before, bool)
                        and isinstance(_last_after, (int, float))
                        and not isinstance(_last_after, bool)):
                    _score_delta_auth = round(_last_after - _first_before, 4)
        except Exception:
            pass

        result_dict["decision_impact_summary"] = {
            "score_affected_by": _score_affected_by,
            "score_affected_count": len(_score_affected_by),
            "star_cap_applied_by": _star_caps,
            "star_cap_count": len(_star_caps),
            "recommendation_changed_by": _rec_changes,
            "recommendation_change_count": len(_rec_changes),
            "score_delta_authoritative": _score_delta_auth,
            "score_affected_by_scope_note": (
                "FIX-#4: score_affected_by mixes impacts at multiple levels. "
                "Entries with impact_scope='module' (e.g. EFF_GROWTH_NEGATIVE_PENALTY) "
                "are already reflected INSIDE module_scores and thus inside "
                "weighted_module_score/final_score. Entries with impact_scope="
                "'final_score' (e.g. TRACE:risk_total, TRACE:finalize) are top-level. "
                "Do NOT sum score_affected_by[*].numeric_impact as the total delta. "
                "Use score_delta_authoritative for the true score change."
            ),
            "note": (
                "PATCH-32/33: score_affected_by lists numeric effects only; "
                "diagnostic effects appear in flag_counts.decision_effect_counts. "
                "star_cap_applied_by and recommendation_changed_by come from "
                "decision_state.decision_constraints."
            ),
        }

        # PATCH-30: comparable score weight-regime hash (ISSUE-46)
        try:
            import hashlib as _hl
            _norm_weights = {
                k: float(v) for k, v in (evidence_weights or {}).items()
                if isinstance(v, (int, float))
            }
            from utils import make_weight_regime_hash as _mwh
            _weights_hash = _mwh(_norm_weights)
        except Exception:
            _weights_hash = "unavailable"
            _norm_weights = {}
        result_dict["comparable_score_context"] = {
            "weight_regime_hash": _weights_hash,
            "weights": _norm_weights,
            "effective_weights_sum": round(sum(_norm_weights.values()), 10) if _norm_weights else None,  # P1-1b
            "weight_sum_consistent": bool(abs(sum(_norm_weights.values()) - 1.0) <= 5e-3) if _norm_weights else False,  # P1-1b
            # app35 (F-138, D1=D): effective weights appear in 4
            # places with different rounding. Intentional design:
            #   1. score_reconciliation.module_contributions_raw.*.weight
            #      = FULL RAW, sums exactly to 1.0. CANONICAL for
            #      verification and decision-math. (Verified: 57.06 =
            #      weighted sum using raw 0.205/0.2625/0.2325.)
            #   2. reconstruction_audit.effective_weights
            #      = round(v, 4) after app34. Matches raw to 4 digits,
            #      sum ≈ 1.0. USE FOR AUDIT DISPLAY.
            #   3. dynamic_weights
            #      = renormalized so sum = 1.0 after round(2).
            #      Per-module drift ≤ 0.01 from raw. USE FOR PIPELINING.
            #   4. score_snapshot.effective_weights =
            #      comparable_score_context.weights =
            #      raw_module_scores_meta.effective_weight
            #      = individual round(v, 2). Sum ≈ 0.99. DISPLAY ONLY.
            # Making these equal would break EITHER sum-integrity
            # (sources 3/4) OR audit precision (sources 1/2).
            # Do NOT "fix" this without a full refactor decision.
            "weight_precision_note": (
                "F-138 (app35, D1=D): four sources, different "
                "purposes. 1) score_reconciliation = FULL RAW "
                "(canonical, sums=1.0). 2) reconstruction_audit "
                "= round(v,4), audit display. 3) dynamic_weights "
                "= renormalized sum=1.0, pipelining. 4) "
                "score_snapshot/comparable_score_context/"
                "raw_module_scores_meta = round(v,2), display only. "
                "Decision-math MUST use source 1."
            ),
            "note": (
                "PATCH-30 (ISSUE-46): if this hash differs across two runs "
                "on the same symbol, weight-regime changed — do NOT interpret "
                "score delta as fundamental change."
            ),
        }

        # app_fix_12 (4.1-B): caller-injectable trust signal for Mode+.
        # gui_helpers.build_ai_analytical_plus_report reads this via
        #   result.get("_comparison_trust")
        # and yields selection_rank_valid = (value == "verified").
        # Expected values: "verified" | "suspected" | "unverified" | None.
        # POPULATED BY: gui_display._get_vs_index_dict()["trust_level"]
        # (or equivalent comparison-context layer).
        # Default None = "caller did not provide trust" -> rank not valid.
        # This is INTENTIONAL: L1 analysis does not know about external
        # comparison context (index trust, split adjustments).
        if "_comparison_trust" not in result_dict:
            result_dict["_comparison_trust"] = None

        # PATCH-34: score_snapshot for future persistence (ISSUE-48)
        _snap_raw_score = None
        if isinstance(raw_score_pipeline, dict):
            _snap_raw_score = raw_score_pipeline.get("weighted_module_score")
        result_dict["score_snapshot"] = {
            "schema_version": "1.1",  # F.2a: added effective_weights/regime
            # PATCH-S02: semantic schema (distinct from snapshot schema_version)
            "semantic_schema_version": _SEMANTIC_SCHEMA_VERSION,
            "symbol": result.symbol,
            "final_score": final_score_canonical,
            "raw_score": _snap_raw_score,
            "config_hash": config_hash,
            "config_version": self.config_version,
            "weight_regime_hash": _weights_hash,
            "effective_weights": dict(_norm_weights),
            "effective_weights_sum": round(sum(_norm_weights.values()), 10) if _norm_weights else None,  # P1-1b
            "weight_sum_consistent": bool(abs(sum(_norm_weights.values()) - 1.0) <= 5e-3) if _norm_weights else False,  # P1-1b
            "regime": weight_source,
            "inflation_regime": inflation_regime,
            "recommendation": canonical_recommendation,
            "risk_level": risk_level,
            "version": f"FIS v{self.config_version}",
            "note": (
                "PATCH-34 + F.2a: snapshot for reproducibility. Includes "
                "effective_weights (dynamic per regime), regime profile, "
                "and config_version. Schema 1.1 adds these three fields."
            ),
        }

        # PATCH-35: rank_context placeholder (ISSUE-47)
        # Rank/percentile are portfolio-level concepts; they require
        # multiple symbols to be analyzed together. This block is a
        # placeholder that downstream orchestrators (analyze_portfolio)
        # may populate when running a batch.
        result_dict["rank_context"] = {
            "available": False,
            "market_rank": None,
            "market_percentile": None,
            "sector_rank": None,
            "note": (
                "PATCH-35 (ISSUE-47): rank/percentile require portfolio-level "
                "aggregation. This block is populated only when a portfolio of "
                "multiple symbols is analyzed together."
            ),
        }

        self._validate_decision_reconciliation(result_dict, result)

        layers_to_check = {
            "final_decision": result_dict["final_decision"].get("final_score"),
            "decision_state": result_dict["decision_state"].get("final_score"),
            "score_pipeline": result_dict["score_pipeline"].get("final_score"),
            "result.final_score": result.final_score,
        }
        for layer_name, layer_score in layers_to_check.items():
            if not _scores_equal(layer_score, final_score_canonical, self.canonical_tolerance):
                raise FISError(f"Score mismatch in layer: {layer_name} = {layer_score}, expected {final_score_canonical}")

        data_risk_info = risk_data["data_risk"]
        if data_risk_info.get("level") in ("high", "critical"):
            data_risk_msg = f"ریسک داده در سطح {data_risk_info['level']} است (diagnostic_only)."
        else:
            data_risk_msg = "ریسک داده در سطح عادی است."

        diagnostic_risk_msgs = []
        for comp in risk_data["risk_components"]:
            if isinstance(comp, dict) and comp.get("level") in ("high", "critical"):
                if comp.get("diagnostic_only"):
                    comp_name = comp.get("component_name", comp.get("name", "unknown"))
                    diagnostic_risk_msgs.append(
                        f"{comp_name} در سطح {comp.get('level')} است (diagnostic_only)."
                    )

        base_summary = narrative.get("executive_summary", "")
        extra_parts = []
        if data_risk_info.get("level") in ("high", "critical"):
            extra_parts.append(data_risk_msg)
        if diagnostic_risk_msgs:
            extra_parts.extend(diagnostic_risk_msgs)
        if anomalies:
            extra_parts.append(f"تعداد داده‌های پرت: {len(anomalies)}")

        narrative_trace = {
            "base_source": "narrative_engine",
            "risk_messages_added": diagnostic_risk_msgs,
            "anomaly_messages_added": [f"تعداد داده‌های پرت: {len(anomalies)}"] if anomalies else [],
        }

        if extra_parts:
            narrative["executive_summary"] = base_summary + "\n" + "\n".join(extra_parts)

        result_dict["narrative"] = narrative
        result_dict["narrative_trace"] = narrative_trace

        result_dict["score_waterfall"] = build_score_waterfall(result_dict)

        # R4: execution-time Score Attribution. Projection only; no scoring feedback.
        try:
            from mode_a_score_attribution import build_mode_a_score_attribution
            result_dict["score_attribution"] = build_mode_a_score_attribution(result_dict)
        except Exception as _sae:
            logger.warning("R4 score_attribution projection failed: %s", _sae, exc_info=True)
            result_dict["score_attribution"] = {
                "schema_version": "1.0", "status": "UNAVAILABLE",
                "source": "canonical_mode_a_runtime_projection",
                "scoring_effect": False,
                "error_type": type(_sae).__name__,
            }

        # ✅ E-3 (Phase B): decision attribution — separate ledger from
        # score_attribution. Pure projection over score_pipeline + final_decision
        # + decision_state. Never raises; falls back to an empty dict on error.
        try:
            from decision_attribution import build_decision_attribution
            result_dict["decision_attribution"] = build_decision_attribution(result_dict)
        except Exception as _dae:
            logger.warning(
                f"E-3: decision_attribution build failed: {_dae}", exc_info=True
            )
            result_dict["decision_attribution"] = {
                "base_score": None,
                "final_score": None,
                "score_delta_total": None,
                "stage_deltas": {},
                "decision_inputs": {},
                "decision_output": {},
                "decision_changed_by": [],
                "separation_note": f"E-3: build failed ({type(_dae).__name__})",
            }

        waterfall = result_dict.get('score_waterfall', [])
        if not any(item.get('stage') == 'opportunity_booster' for item in waterfall if isinstance(item, dict)):
            opportunity_state = getattr(result, '_opportunity_state', {})
            opportunity_status = opportunity_state.get('status', 'unknown')
            opportunity_delta = opportunity_state.get('delta', 0.0)

            if opportunity_delta != 0:
                reason_code = 'OPPORTUNITY_BOOSTER_APPLIED'
            elif opportunity_status == 'active':
                reason_code = 'OPPORTUNITY_BOOSTER_ACTIVE_NO_EFFECT'
            elif opportunity_status == 'diagnostic_only':
                reason_code = 'OPPORTUNITY_BOOSTER_DIAGNOSTIC_ONLY'
            elif opportunity_status == 'not_active':
                reason_code = 'OPPORTUNITY_BOOSTER_NOT_ACTIVE'
            elif opportunity_status == 'unknown':
                reason_code = 'OPPORTUNITY_BOOSTER_UNKNOWN'
            else:
                reason_code = 'OPPORTUNITY_BOOSTER_NOT_ACTIVE'

            waterfall.append({
                'stage': 'opportunity_booster',
                'before': result_dict.get('final_score_canonical', 0),
                'modifier': 0.0,
                'delta': opportunity_delta,
                'after': result_dict.get('final_score_canonical', 0),
                'modifier_type': 'absolute',
                'reason': f"Opportunity booster status: {opportunity_status}",
                'reason_code': reason_code,
                'factor_id': 'OPPORTUNITY_BOOSTER',
            })
            result_dict['score_waterfall'] = waterfall

        if result_dict["constraints"].get("max_stars") is None and isinstance(decision_trace, dict):
            result_dict["constraints"]["max_stars"] = decision_trace.get("max_allowed_stars")

        validate_final_decision(result_dict, canonical)

        # H-01: engine_status (additive, non-scoring)
        _engine_status_h01 = {}
        for _eng_name, _result_key in [
            ("score_engine", "score_pipeline"),
            ("risk_engine", "risk_payload"),
            ("confidence_manager", "decision_confidence"),
            ("decision_engine", "final_decision"),
            ("classification_engine", "classification"),
            ("narrative_engine", "narrative"),
            ("constraint_engine", "constraints"),
        ]:
            _val = result_dict.get(_result_key)
            _has = _val is not None and (
                not isinstance(_val, (dict, list)) or len(_val) > 0
            )
            _engine_status_h01[_eng_name] = {
                "module_status": "AVAILABLE",
                "execution_status": "EXECUTED" if _has else "NOT_EXECUTED",
                "availability_status": "LOADED",
                "data_status": "SUFFICIENT" if _has else "INSUFFICIENT",
                "result_status": "HAS_RESULT" if _has else "NO_RESULT",
                "verification_status": "CODE_VERIFIED",
            }
        result_dict["engine_status"] = _engine_status_h01

        return result_dict

    def _validate_decision_reconciliation(self, result_dict: dict, result: AnalysisResult) -> None:
        fd = result_dict.get("final_decision", {})
        ds = result_dict.get("decision_state", {})
        dt = result_dict.get("decision_trace", {})
        dc = result_dict.get("decision_confidence", {})
        risk = result_dict.get("risk_payload", {}).get("fundamental", {})

        if not _scores_equal(fd.get("final_score"), ds.get("final_score"), self.canonical_tolerance):
            raise FISError("P0: decision reconciliation: final_decision.final_score != decision_state.final_score")
        if not _scores_equal(fd.get("final_score_canonical"), ds.get("final_score"), self.canonical_tolerance):
            raise FISError("P0: decision reconciliation: final_decision.final_score_canonical != decision_state.final_score")
        if not _scores_equal(dt.get("final_score"), ds.get("final_score"), self.canonical_tolerance):
            raise FISError("P0: decision reconciliation: decision_trace.final_score != decision_state.final_score")

        if fd.get("canonical_recommendation") != ds.get("canonical_recommendation"):
            raise FISError("P0: decision reconciliation: final_decision.canonical_recommendation != decision_state.canonical_recommendation")
        if fd.get("display_recommendation") != ds.get("display_recommendation"):
            raise FISError("P0: decision reconciliation: final_decision.display_recommendation != decision_state.display_recommendation")
        if fd.get("recommendation_source") != ds.get("recommendation_source"):
            raise FISError("P0: decision reconciliation: final_decision.recommendation_source != decision_state.recommendation_source")

        fd_stars = fd.get("stars_count")
        ds_stars = ds.get("stars", {}).get("final")
        if fd_stars is not None and ds_stars is not None:
            if int(fd_stars) != int(ds_stars):
                raise FISError("P0: decision reconciliation: stars_count mismatch")
        dt_stars = dt.get("final_stars")
        if dt_stars is not None and fd_stars is not None:
            if int(fd_stars) != int(dt_stars):
                raise FISError("P0: decision reconciliation: decision_trace.final_stars mismatch")

        ds_gate = ds.get("confidence", {}).get("gate")
        dc_gate = dc.get("gate")
        if ds_gate and dc_gate:
            if self._normalize_decision_gate(ds_gate) != self._normalize_decision_gate(dc_gate):
                raise FISError("P0: decision reconciliation: gate mismatch between decision_state and decision_confidence")

        ds_usable = ds.get("decision_usable")
        dc_usable = dc.get("decision_usable")
        if ds_usable is not None and dc_usable is not None:
            if bool(ds_usable) != bool(dc_usable):
                raise FISError("P0: decision reconciliation: decision_usable mismatch")

        if fd.get("decision_grade") == "NO_VERDICT":
            if fd.get("decision_usable") is True:
                raise FISError("P0: decision reconciliation: NO_VERDICT but decision_usable=true")
            if fd.get("canonical_recommendation") is not None:
                raise FISError("P0: decision reconciliation: NO_VERDICT but recommendation not null")

        ds_conv = ds.get("confidence", {}).get("conviction")
        dc_conv = dc.get("conviction")
        if ds_conv is not None and dc_conv is not None:
            if not math.isclose(float(ds_conv), float(dc_conv), abs_tol=1e-6):
                raise FISError("P0: decision reconciliation: conviction mismatch")

        ds_risk = ds.get("risk_level")
        risk_level = risk.get("level")
        if ds_risk and risk_level:
            if ds_risk != risk_level:
                raise FISError("P0: decision reconciliation: risk_level mismatch")

        max_allowed_by_risk = {
            'low': 5,
            'medium': 4,
            'high': 3,
            'critical': 2,
        }.get(risk_level, 5)

        if fd_stars is not None and int(fd_stars) > max_allowed_by_risk:
            raise FISError(
                f"P0: Risk-Star inconsistency in reconciliation: risk_level='{risk_level}' "
                f"allows max {max_allowed_by_risk} stars, but got {fd_stars}"
            )

    def _safe_input(self, raw_data: RawStockData) -> dict:
        if not is_dataclass(raw_data):
            raise FISError("P1: raw_data must be a dataclass")
        out = {}
        for f in fields(raw_data):
            if f.name == "symbol":
                continue
            try:
                val = getattr(raw_data, f.name)
            except Exception as e:
                raise FISError(f"P1: failed reading raw input field '{f.name}': {e}")
            if not callable(val):
                out[f.name] = make_serializable(val)
        return out

    def _safe_derived(self, result):
        derived = getattr(result, "_derived", None)
        if derived is None:
            return {}
        if hasattr(derived, "to_dict"):
            try:
                out = derived.to_dict()
                return out if isinstance(out, dict) else {}
            except Exception:
                return {}
        if isinstance(derived, dict):
            return derived
        try:
            if is_dataclass(derived):
                return asdict(derived)
            return vars(derived)
        except Exception:
            return {}

    def _extract_module_scores(self, result: AnalysisResult, evidence_weights: Dict[str, float]) -> dict:
        ms = result.module_scores
        contributions = getattr(ms, "contribution", {}) or {}
        module_details = getattr(result, "_module_details", {}) or {}
        modules = {}

        for mod in ["profitability", "growth", "valuation", "financial_health", "momentum"]:
            score = getattr(ms, mod, None)

            drivers = []
            for field, impact in (contributions.get(mod, {}) or {}).items():
                if abs(impact) > 0.001:
                    drivers.append({
                        "field": field,
                        "impact": round(impact, 2),
                        "direction": "positive" if impact > 0 else "negative",
                    })

            analyzer_result = module_details.get(mod, {}) if isinstance(module_details, dict) else {}
            if not isinstance(analyzer_result, dict):
                analyzer_result = {}

            details = analyzer_result.get("details", {})
            raw_score = analyzer_result.get("raw_score")
            coverage = analyzer_result.get("coverage")
            coverage_breakdown = analyzer_result.get("coverage_breakdown", {})
            reliability = analyzer_result.get("reliability")

            if reliability is None:
                reliability = "not_defined"

            configured_weight = evidence_weights.get(mod, None)
            effective_weight = configured_weight

            # P0-3b: استخراج calculation_traces (details یا component_details)
            calculation_traces = {}
            for source_key in ("component_details", "details"):
                source_dict = analyzer_result.get(source_key, {})
                if not isinstance(source_dict, dict):
                    continue
                for comp_name, comp_data in source_dict.items():
                    if comp_name.startswith('_'):
                        continue
                    if not isinstance(comp_data, dict):
                        continue
                    if comp_name in calculation_traces:
                        continue
                    entry = {}
                    if comp_data.get('calculation') is not None:
                        entry['calculation'] = comp_data['calculation']
                    if comp_data.get('sub_calculations'):
                        entry['sub_calculations'] = comp_data['sub_calculations']
                    if entry:
                        calculation_traces[comp_name] = _compact_calc_entry(entry)

            # P1-1b: حذف calculation/sub_calculations از details (تکرار با calculation_traces)
            if isinstance(details, dict):
                for comp_name in list(details.keys()):
                    comp_data = details[comp_name]
                    if isinstance(comp_data, dict):
                        comp_data.pop('calculation', None)
                        comp_data.pop('sub_calculations', None)

            # P1-1j: compact growth details
            if mod == "growth" and isinstance(details, dict):
                details = _compact_growth_details(details)

            modules[mod] = {
                "score": round(score, 1) if score is not None else None,
                "score_pre_rounding": float(score) if score is not None else None,  # PATCH-28
                "raw_score": raw_score,
                "configured_weight": configured_weight,
                "effective_weight": effective_weight,
                "coverage": coverage,
                "coverage_breakdown": coverage_breakdown,
                "reliability": reliability,
                "drivers": drivers,
                "details": details,
                "calculation_traces": calculation_traces if calculation_traces else None,
                "diagnostic": analyzer_result.get("diagnostic", {}),
            }
        return modules

    def _build_interaction(self, result):
        trace = getattr(result, "_trace", []) or []
        interaction_missing_result = getattr(result, "_interaction_missing", None)

        interaction_entry = None
        for item in trace:
            if isinstance(item, dict) and item.get("stage") == "interaction":
                interaction_entry = item
                break

        if interaction_entry is not None:
            entry_missing = interaction_entry.get("interaction_missing")
            if entry_missing is None:
                entry_missing = interaction_missing_result if interaction_missing_result is not None else True

            interaction_score = interaction_entry.get("interaction_score")
            harmony_index = interaction_entry.get("harmony_index")

            if interaction_score is None or harmony_index is None:
                inter = getattr(result, "_interaction", None)
                if inter is not None:
                    if hasattr(inter, "harmony_index"):
                        interaction_score = getattr(inter, "harmony_index", None)
                        harmony_index = interaction_score
                    elif isinstance(inter, dict):
                        interaction_score = inter.get("harmony_index", inter.get("interaction_score"))
                        harmony_index = inter.get("harmony_index", inter.get("interaction_score"))

            return {
                "interaction_score": interaction_score,
                "harmony_index": harmony_index,
                "interaction_missing": bool(entry_missing),
                "cross_penalties": interaction_entry.get("cross_penalties", []) or [],
                "causal_chains": interaction_entry.get("causal_chains", []) or [],
                "affects_score": interaction_entry.get("affects_score", interaction_entry.get("delta", 0) != 0),
                "role": interaction_entry.get("role", "explanation_only"),
                "interaction_state": interaction_entry.get("interaction_state", "UNKNOWN"),  # PATCH-47
            }

        inter = getattr(result, "_interaction", None)
        if inter is not None:
            if hasattr(inter, "__dict__"):
                return {
                    "interaction_score": getattr(inter, "harmony_index", None),
                    "harmony_index": getattr(inter, "harmony_index", None),
                    "interaction_missing": False,
                    "cross_penalties": getattr(inter, "cross_penalties", []) or [],
                    "causal_chains": getattr(inter, "causal_chains", []) or [],
                    "affects_score": getattr(inter, "affects_score", False),
                    "role": getattr(inter, "role", "explanation_only"),
                }
            if isinstance(inter, dict):
                return {
                    "interaction_score": inter.get("interaction_score", inter.get("harmony_index")),
                    "harmony_index": inter.get("harmony_index", inter.get("interaction_score")),
                    "interaction_missing": inter.get("interaction_missing", False),
                    "cross_penalties": inter.get("cross_penalties", []) or [],
                    "causal_chains": inter.get("causal_chains", []) or [],
                    "affects_score": inter.get("affects_score", False),
                    "role": inter.get("role", "explanation_only"),
                }

        if interaction_missing_result is None:
            interaction_missing_result = True
        return {
            "interaction_score": None,
            "harmony_index": None,
            "interaction_missing": bool(interaction_missing_result),
            "cross_penalties": [],
            "causal_chains": [],
            "affects_score": False,
            "role": "explanation_only",
        }

    def _build_data_quality(self, result, cleaned, unified_warnings_data=None):
        """
        ✅ F‑42: Uses unified_warnings_dict_warning_ids to safely extract warning IDs.
        """
        trust = getattr(result, "_data_trust", None)
        validator_report = getattr(result, "_data_validator_report", None)
        quality_report = getattr(cleaned, "_quality_report", None) if cleaned else None

        # PATCH-29: count PERIOD_ALIGNMENT_ASSUMED warnings (ISSUE-23c)
        _pa_warnings_count = 0
        if cleaned is not None:
            _warnings_list = getattr(cleaned, "_warnings", []) or []
            _pa_warnings_count = sum(
                1 for w in _warnings_list
                if w == WarningType.PERIOD_ALIGNMENT_ASSUMED
            )

        data_quality_dict = {
            "trust": trust,
            "period_alignment_warnings_count": _pa_warnings_count,  # PATCH-29
            "trace": {
                "validator_report": validator_report,
                "quality_report": quality_report,
                "source": "DataValidator + SmartDataManager",
            },
        }

        if unified_warnings_data:
            major_warning_ids = unified_warnings_dict_warning_ids(unified_warnings_data)

            if not major_warning_ids and isinstance(unified_warnings_data, dict):
                direct = unified_warnings_data.get('major_warning_ids', [])
                if isinstance(direct, list):
                    major_warning_ids = direct

            policy_value = None
            consistency_count = 0
            if isinstance(unified_warnings_data, dict):
                policy_value = unified_warnings_data.get('policy')
                consistency_count = unified_warnings_data.get('consistency_warnings_count', 0) or 0

            data_quality_dict["warning_reconciliation_policy"] = policy_value
            data_quality_dict["major_warning_ids"] = major_warning_ids
            data_quality_dict["consistency_warnings_count"] = consistency_count

        return data_quality_dict

    def _build_confidence(self, result, confidence_trace=None, data_trust_trace=None):
        conf = result.confidence
        return {
            "confidence_score": conf.score if conf else None,
            "confidence_breakdown": conf.breakdown if conf else {},
            "conviction": getattr(result, "_conviction", None),
            "stability": getattr(result, "_analysis_stability", None),
            "data_trust": getattr(result, "_data_trust", None),
            "data_trust_status": getattr(result, "_data_trust_status", None),
            "confidence_trace": confidence_trace if confidence_trace is not None else {},
            "data_trust_trace": data_trust_trace if data_trust_trace is not None else {},
            "conviction_scale": "0_1",
            "confidence_scale": "0_100",
        }

    def _build_classification(self, result):
        cls = result.classification
        if not cls:
            raise FISError("P0: classification missing")
        best_raw = cls.best_label if hasattr(cls, "best_label") else str(cls)
        memberships_raw = cls.memberships if hasattr(cls, "memberships") else {}

        best = CLASSIFICATION_LABEL_MAP.get(best_raw, best_raw.strip().lower().replace(' ', '_'))
        memberships = {}
        for k, v in memberships_raw.items():
            key = CLASSIFICATION_LABEL_MAP.get(k, k.strip().lower().replace(' ', '_'))
            memberships[key] = v

        if not isinstance(memberships, dict):
            raise FISError("P1: classification.memberships must be dict")
        if best not in memberships:
            raise FISError(f"P1: classification membership missing for best_label={best!r}")

        prob = memberships[best]
        if isinstance(prob, bool) or not isinstance(prob, (int, float)) or not math.isfinite(prob):
            raise FISError(f"P1: classification membership for {best!r} is not a finite number")
        if prob < 0.0 or prob > 1.0:
            raise FISError(f"P1: classification membership for {best!r} out of range: {prob}")

        conflicts = cls.conflicts if hasattr(cls, "conflicts") else []

        # PATCH-55: detect discrete vs fuzzy semantics from memberships
        _nonzero = [k for k, v in memberships.items()
                    if isinstance(v, (int, float))
                    and not isinstance(v, bool) and v > 0.0]
        _semantics = "discrete_label" if len(_nonzero) <= 1 else "fuzzy_membership"
        _semantics_note = (
            "single dominant label (softmax-like); not decision confidence"
            if _semantics == "discrete_label"
            else "multi-label fuzzy membership; not decision confidence"
        )

        return {
            "label": best,
            "membership": prob,
            "membership_probability": prob,
            "memberships": memberships,
            "conflicts": conflicts,
            "classification_status": "indicative",
            "classification_semantics": _semantics,
            "classification_semantics_note": _semantics_note,
            "classification_semantics_version": "v2",
        }

    def _build_breadth(self, result):
        breadth = getattr(result, "_breadth", None)
        if breadth is None:
            return {
                "score": None,
                "modules_above_60": None,
                "modules_above_50": None,
                "total_modules": None,
                "eligible_modules": None,
                "description": "نامشخص",
            }
        if not isinstance(breadth, dict):
            raise FISError("P1: result._breadth must be dict or None")
        return breadth

    def _build_input_fate(self, raw_data, cleaned):
        if cleaned is None:
            return {}
        lineage = getattr(cleaned, "_lineage", {}) or {}
        fate = {}
        for field, rec in lineage.items():
            if hasattr(rec, "__dict__"):
                fate[field] = {
                    "data_status": getattr(rec, "data_status", None),
                    "scoring_eligibility": getattr(rec, "scoring_eligibility", None),
                    "decision_eligibility": getattr(rec, "decision_eligibility", None),
                    "reliability": getattr(rec, "reliability", None),
                }
            else:
                fate[field] = {"raw": str(rec)}
        return fate

    def _a01_enrich_input_data(self, raw_data, result):
        """
        A-01: enrich input_data with explicit source_period_identity.

        Base shape = _safe_input(raw_data) (all RawStockData fields).
        Adds one new sub-key `period_identity` (dict). Existing
        top-level fields are preserved unchanged (including the four
        that may be None). If result.source_period_identity is
        missing, emit status UNKNOWN so downstream consumers never
        need to guess.
        """
        base = self._safe_input(raw_data)
        spi = getattr(result, "source_period_identity", None)
        if not isinstance(spi, dict):
            spi = {}
        # M1..M999 is the approved shared ordinal axis. An explicitly
        # supplied RawStockData.period_key is sufficient to preserve M
        # identity even when Pipeline did not emit source_period_identity.
        # It is not a calendar date and must never be replaced by analysis_date.
        period_key = spi.get("period_key") or base.get("period_key")
        import re as _period_identity_re
        _valid_m = isinstance(period_key, str) and bool(
            _period_identity_re.fullmatch(r"M[1-9][0-9]{0,2}", period_key.strip().upper())
        )
        _legacy_m = isinstance(period_key, str) and period_key.strip().upper() == "M"
        if _valid_m and (not spi.get("status") or spi.get("status") == "UNKNOWN"):
            spi = {
                "status": "VALID_OWNER_SUPPLIED_ORDINAL",
                "period_key": period_key.strip().upper(),
                "period_label": base.get("period_label"),
                "source": "raw_data.period_key",
                "source_date": base.get("analysis_date"),
                "last_update": base.get("last_update"),
                "report_generated_at": getattr(result, "analysis_date", None),
                "contract": "SOURCE_PERIOD_IDENTITY",
                "contract_version": "v1.1",
                "note": "Owner-supplied M1..M999 ordinal preserved; no calendar date inference.",
            }
        elif _legacy_m and not spi.get("status"):
            spi = {
                "status": "LEGACY_GENERIC_NOT_RANKABLE",
                "period_key": "M",
                "source": "raw_data.period_key",
                "contract": "SOURCE_PERIOD_IDENTITY",
                "contract_version": "v1.1",
                "note": "Legacy generic M is preserved but has no ordinal and is not rankable with M1..M999.",
            }
        elif not spi.get("status"):
            spi = {
                "status": "UNKNOWN",
                "period_key": period_key,
                "period_label": base.get("period_label"),
                "source_date": base.get("analysis_date"),
                "last_update": base.get("last_update"),
                "report_generated_at": getattr(result, "analysis_date", None),
                "contract": "SOURCE_PERIOD_IDENTITY",
                "contract_version": "v1.1",
                "note": "No valid owner-supplied M ordinal was available; period identity remains UNKNOWN.",
            }
        if period_key not in (None, ""):
            base["period_key"] = period_key.strip().upper() if isinstance(period_key, str) else period_key
        if _valid_m:
            # Keep PIT completeness status separate from ordinal validity.
            spi["period_key"] = period_key.strip().upper()
            spi["ordinal_status"] = "VALID_OWNER_SUPPLIED_ORDINAL"
            spi["ordinal_source"] = "raw_data.period_key"
        elif _legacy_m:
            spi["ordinal_status"] = "LEGACY_GENERIC_NOT_RANKABLE"
            spi["ordinal_source"] = "raw_data.period_key"
        else:
            spi.setdefault("ordinal_status", "UNKNOWN")
        base["period_identity"] = spi
        return base


def analyze_portfolio(
    stocks: List[Dict],
    annual_inflation: float,
    progress_callback: Optional[Callable[[int, int], None]] = None,
    per_result_callback: Optional[Callable[[int, Dict[str, Any]], None]] = None,
) -> List[Dict]:
    """
    تحلیل سبد سهام با پشتیبانی از progress callback.

    ✅ PATCH-73a (Cycle 2, F-07): افزودن progress_callback.
    دلیل: DIAG-3 نشان داد رفتار کد خطی است و "freeze" واقعی نیست.
    آنچه کاربر می‌بیند progress starvation است — progress bar از
    0% به 100% می‌پرد و بین آن هیچ بازخوردی وجود ندارد.

    Args:
        stocks: لیست dictهای سهم
        annual_inflation: نرخ تورم سالانه (ratio)
        progress_callback: (اختیاری) callable(completed, total).
            در همان thread اجرا می‌شود. اگر raise کند، فقط لاگ
            می‌شود و تحلیل ادامه می‌یابد (نمونه‌ای از defensive
            callback).

    Returns:
        لیست گزارش‌های تحلیل، به همان ترتیب stocks ورودی.
    """
    analyzer = FISAnalyzer(annual_inflation)
    results = []
    # One parent identity for every Mode A result in this portfolio call.
    # Child trace_id/calculation_id remain per-symbol and are not overwritten.
    analysis_run_id = "arun_" + uuid.uuid4().hex

    def _attach_analysis_run_identity(report):
        if not isinstance(report, dict):
            return report
        report["analysis_run_id"] = analysis_run_id
        md = report.get("metadata")
        if not isinstance(md, dict):
            md = {}
            report["metadata"] = md
        md["analysis_run_id"] = analysis_run_id
        rm = report.get("runtime_manifest")
        if not isinstance(rm, dict):
            rm = {}
            report["runtime_manifest"] = rm
        rm["analysis_run_id"] = analysis_run_id
        rm["parent_analysis_run_id"] = analysis_run_id
        if rm.get("trace_id"):
            rm["child_analysis_run_id"] = rm.get("trace_id")
        prov = report.get("provenance")
        if isinstance(prov, dict):
            prov["analysis_run_id"] = analysis_run_id
        return report

    # FIS-DATA-02: preserve every input row and fail closed on duplicate
    # symbol identities. Never silently discard an invalid or duplicate row.
    input_stocks = list(stocks or [])
    symbol_counts = {}
    normalized_symbols = []
    for stock in input_stocks:
        raw_symbol = stock.get("symbol") if isinstance(stock, dict) else None
        if not isinstance(raw_symbol, str):
            normalized_symbols.append(None)
            continue
        symbol = unicodedata.normalize("NFKC", raw_symbol).strip()
        if not symbol or symbol.casefold() in INVALID_SYMBOLS:
            normalized_symbols.append(None)
            continue
        identity = symbol.casefold()
        normalized_symbols.append((symbol, identity))
        symbol_counts[identity] = symbol_counts.get(identity, 0) + 1

    n = len(input_stocks)

    def _notify_progress(completed: int) -> None:
        """فراخوانی امن callback — خطا هرگز تحلیل را متوقف نمی‌کند."""
        if progress_callback is None:
            return
        try:
            progress_callback(completed, n)
        except Exception as cb_err:
            logger.warning(
                "progress_callback raised at %d/%d: %s",
                completed, n, cb_err,
            )

    for idx, stock_dict in enumerate(input_stocks):
        normalized = normalized_symbols[idx]
        if not isinstance(stock_dict, dict):
            err = _build_empty_result(
                "unknown",
                "رکورد ورودی باید یک دیکشنری باشد",
                annual_inflation=analyzer.annual_inflation,
                failure_stage="input_validation",
                partial_data={"input_index": idx, "input_type": type(stock_dict).__name__},
                config_version=analyzer.config_version,
            )
            results.append(err)
            _notify_progress(idx + 1)
            continue

        raw_symbol = stock_dict.get("symbol")
        if normalized is None:
            err = _build_empty_result(
                str(raw_symbol) if raw_symbol is not None else "unknown",
                "نماد نامعتبر یا مفقود است",
                annual_inflation=analyzer.annual_inflation,
                failure_stage="input_validation",
                partial_data={"input_index": idx, "invalid_symbol": raw_symbol},
                config_version=analyzer.config_version,
            )
            results.append(err)
            _notify_progress(idx + 1)
            continue

        symbol_str, symbol_identity = normalized
        if symbol_counts.get(symbol_identity, 0) > 1:
            err = _build_empty_result(
                symbol_str,
                "نماد تکراری در ورودی سبد؛ تمام رکوردهای این نماد برای جلوگیری از انتخاب مبهم مسدود شدند",
                annual_inflation=analyzer.annual_inflation,
                failure_stage="input_validation",
                partial_data={
                    "input_index": idx,
                    "duplicate_symbol": symbol_str,
                    "duplicate_identity": symbol_identity,
                    "duplicate_count": symbol_counts[symbol_identity],
                    "duplicate_policy": "block_all_occurrences",
                },
                config_version=analyzer.config_version,
            )
            err["metadata"]["duplicate_symbol_blocked"] = True
            results.append(err)
            _notify_progress(idx + 1)
            continue

        raw = RawStockData(symbol=symbol_str)

        ignored_fields = []
        for k, v in stock_dict.items():
            if k in ("symbol",) or v is None:
                continue
            if hasattr(raw, k):
                setattr(raw, k, v)
            else:
                ignored_fields.append(k)

        try:
            report = analyzer.analyze_single(raw)
            if ignored_fields:
                report.setdefault("diagnostics", {})
                report["diagnostics"]["ignored_input_fields"] = ignored_fields
            results.append(report)
        except Exception as e:
            logger.exception("Portfolio analysis failed for %s", symbol_str)
            results.append(
                _build_empty_result(
                    symbol_str,
                    str(e),
                    annual_inflation=analyzer.annual_inflation,
                    failure_stage="portfolio",
                    partial_data={"exception_type": type(e).__name__, "ignored_input_fields": ignored_fields},
                    config_version=analyzer.config_version,
                )
            )

        _notify_progress(idx + 1)

        # DEFECT-CONFIRMED-23: per_result_callback fires after each
        # symbol. Unlike progress_callback, exceptions raised here
        # PROPAGATE and abort the batch — used for strict-mode
        # early drift detection.
        if results:
            _attach_analysis_run_identity(results[-1])
        if per_result_callback is not None and results:
            per_result_callback(idx, results[-1])

    # Final projection pass ensures successful and failed rows share the
    # same parent run identity. Per-result callbacks above remain backward
    # compatible; consumers of returned artifacts receive the canonical ID.
    for _report in results:
        _attach_analysis_run_identity(_report)
    return results

# ======================================================================
# ADR-001: Peer Diagnostic Layer
# ======================================================================
def analyze_portfolio_with_peer(
    stocks: List[Dict],
    annual_inflation: float,
    peer_config: Optional[Dict[str, Any]] = None,
    progress_callback: Optional[Callable[[int, int], None]] = None,
) -> List[Dict]:
    """
    Canonical portfolio analysis + peer diagnostic enrichment.

    ARCHITECTURAL CONTRACT (ADR-001):
        - peer_diagnostic is attached as a SEPARATE top-level key.
        - Canonical fields are NEVER modified.
        - PeerEngine.compute() is expected pure; a purity guard raises
          FISError on mutation.

    ✅ PATCH-73b (Cycle 2, F-07): progress_callback pass-through.
        callback صرفاً به analyze_portfolio منتقل می‌شود. Peer
        enrichment بعد از آن اجرا می‌شود و در حال حاضر callback
        اختصاصی ندارد (سریع است و بخش کوچکی از کل زمان را می‌گیرد).
    """
    # A single batch identity is created before any symbol is analyzed.
    # It is distinct from each stock's trace_id/calculation_id and is carried
    # unchanged into the Universe Snapshot and peer provenance.
    _universe_run_id = "urun_" + uuid.uuid4().hex

    # DEFECT-CONFIRMED-23: strict-mode drift detection MUST fire
    # DURING analysis, not after all symbols complete. We install
    # a per_result_callback that aborts the batch at the first
    # distinct config_hash. Non-strict mode remains unaffected.
    # B-09 (app12): read strict-mode ONCE, not twice. Prevents
    # inconsistency if config mutates between _strict_pre and later
    # _strict re-read.
    _strict_pre = bool(ConfigManager.get_instance().get(
        "orchestrator", "batch_strict_mode", default=False
    ))
    _strict_cached = _strict_pre  # single source of truth
    _seen_hashes_during = {}

    def _per_result_drift_cb(idx, report):
        if not _strict_pre:
            return
        if not isinstance(report, dict):
            return
        _md = report.get("metadata") or {}
        _h = _md.get("config_hash")
        _sym = _md.get("symbol", "symbol_" + str(idx))
        if not (isinstance(_h, str) and _h):
            return
        _seen_hashes_during[_sym] = _h
        _distinct = set(_seen_hashes_during.values())
        if len(_distinct) > 1:
            raise FISError(
                "ISSUE-15 strict (early): config_hash drift detected "
                "during batch at idx=" + str(idx) + ", symbol="
                + repr(_sym) + ". distinct hashes="
                + repr(sorted(_distinct))
                + ". Batch aborted before peer enrichment."
            )

    # 1) Canonical analysis (unchanged behavior)
    results = analyze_portfolio(
        stocks, annual_inflation,
        progress_callback=progress_callback,
        per_result_callback=_per_result_drift_cb,
    )
    for _r in results:
        if not isinstance(_r, dict):
            continue
        _r["universe_run_id"] = _universe_run_id
        _md = _r.get("metadata")
        if not isinstance(_md, dict):
            _md = {}
            _r["metadata"] = _md
        _md["universe_run_id"] = _universe_run_id

    # 2) Only valid results participate
    valid_results = [
        r for r in results
        if isinstance(r, dict) and r.get("status") == "ok"
    ]

    # B2.10: attach a common-weight score for cross-industry peer ranking.
    # This is diagnostic-only; the industry-adjusted canonical final_score
    # remains unchanged and continues to drive single-stock decisions.
    try:
        from common_weight_scoring import compute_common_weight_score
        for _r in valid_results:
            _cws = compute_common_weight_score(_r)
            _r["global_comparable_score"] = _cws.get("score")
            _r["global_comparable_score_contract"] = _cws
    except Exception as _cws_error:
        logger.warning("B2.10 common-weight score projection failed: %s", _cws_error)
        for _r in valid_results:
            _r["global_comparable_score"] = None
            _r["global_comparable_score_contract"] = {
                "status": "ERROR", "error_type": type(_cws_error).__name__
            }
    if not valid_results:
        _empty_adapter_evidence = {
            "adapter_input_count": len(results),
            "adapter_rejected_count": len(results),
            "engine_input_count": 0,
            "engine_rejected_count": 0,
            "accepted_count": 0,
            "duplicate_symbols": [],
            "blocked": False,
            "adapter_conservation_ok": True,
            "engine_conservation_ok": True,
        }
        for _r in results:
            if isinstance(_r, dict):
                _r["peer_evidence_summary"] = dict(_empty_adapter_evidence)
        return results

    # app38 / ISSUE-15: config_hash drift detection.
    # If batch contains multiple distinct config_hash values, emit
    # warning + attach to each result. Info-only. Never blocks.
    try:
        _hashes = {}
        for _r in valid_results:
            _md = _r.get("metadata") or {}
            _h = _md.get("config_hash")
            _sym = _md.get("symbol", "?")
            if isinstance(_h, str) and _h:
                _hashes.setdefault(_h, []).append(_sym)

        if len(_hashes) > 1:
            # app53 / ISSUE-15: strict mode option
            _strict = _strict_cached  # B-09 (app12): use cached value
            if _strict:
                raise FISError(
                    "ISSUE-15 strict: batch contains {} distinct "
                    "config_hashes: {}".format(
                        len(_hashes), sorted(_hashes.keys()))
                )
            _hash_summary = {
                _h: {"count": len(_syms), "sample": _syms[:3]}
                for _h, _syms in _hashes.items()
            }
            logger.warning(
                "app38/ISSUE-15: config_hash drift detected across "
                "%d distinct hashes in this batch: %s",
                len(_hashes), sorted(_hashes.keys()),
            )
            try:
                from runtime_evidence_collector import get_runtime_collector
                _rc = get_runtime_collector()
                if _rc is not None:
                    _rc.add_observation(
                        category="governance",
                        event="config_hash_drift_batch",
                        details={
                            "n_distinct": len(_hashes),
                            "hashes": _hash_summary,
                            "issue_id": "ISSUE-15",
                        },
                    )
            except Exception:
                pass
            for _r in valid_results:
                _r["config_hash_drift"] = {
                    "detected": True,
                    "n_distinct": len(_hashes),
                    "hashes": _hash_summary,
                    "issue_id": "ISSUE-15",
                }
        else:
            for _r in valid_results:
                _r["config_hash_drift"] = {
                    "detected": False,
                    "n_distinct": len(_hashes),
                }
    except FISError:
        # app66 / ISSUE-15: re-raise strict mode error
        # (previously swallowed by the generic Exception handler)
        raise
    except Exception as _e:
        logger.warning("app38/ISSUE-15: drift detection failed: %s", _e)

    # 3) Resolve config
    cfg = peer_config or {}
    # app53: lower default from 5 to 3 to support small portfolios.
    # peer_engine.MIN_PEERS is already 3, so this brings them in sync.
    try:
        min_peers = max(2, int(cfg.get("min_peers", 3)))
    except (TypeError, ValueError):
        min_peers = 3
    try:
        min_sector_peers = max(2, int(cfg.get("min_sector_peers", min_peers)))
    except (TypeError, ValueError):
        min_sector_peers = min_peers

    # UNIVERSE SNAPSHOT (P27d): persist rank-reproducibility BEFORE peer/selection
    # calculations so both diagnostic layers can carry the exact run identity.
    # Snapshot failure is explicit; it does not fabricate a period or ID.
    _snap = {"success": False, "error": "snapshot_not_attempted"}
    try:
        from universe_snapshot import (
            write_from_orchestrator_results,
            attach_universe_snapshot_provenance,
        )
        _period_groups = {}
        for _row in valid_results:
            _input = _row.get("input_data") or {}
            _period_key = _input.get("period_key") if isinstance(_input, dict) else None
            _period_groups.setdefault(_period_key, []).append(_row)
        if len(_period_groups) > 1:
            _group_snapshot_results = {}
            _successful_snapshots = []
            for _period_key, _group_rows in _period_groups.items():
                if _period_key is not None and len(_group_rows) >= min_peers:
                    _group_snap = write_from_orchestrator_results(_group_rows, _group_rows)
                else:
                    _group_snap = {
                        "success": False,
                        "error": "period_group_below_minimum_or_unlabeled",
                        "member_count": len(_group_rows),
                        "financial_period": _period_key,
                    }
                attach_universe_snapshot_provenance(_group_rows, _group_snap)
                _group_snapshot_results[str(_period_key or "UNKNOWN")] = _group_snap
                if _group_snap.get("success"):
                    _successful_snapshots.append(_group_snap)
            _snap = {
                "success": bool(_successful_snapshots),
                "error": None if _successful_snapshots else "no_period_group_snapshot_created",
                "period_group_snapshots": _group_snapshot_results,
                "member_count": len(valid_results),
                "snapshot_ids": [x.get("snapshot_id") for x in _successful_snapshots],
            }
        elif len(valid_results) >= min_peers:
            _snap = write_from_orchestrator_results(valid_results, results)
            attach_universe_snapshot_provenance(valid_results, _snap)
        else:
            _snap = {
                "success": False,
                "error": "peer_count_below_minimum",
                "member_count": len(valid_results),
            }
            attach_universe_snapshot_provenance(valid_results, _snap)
        if _snap.get("success"):
            logger.info("universe_snapshot written: %s", _snap.get("snapshot_id") or _snap.get("snapshot_ids"))
        else:
            logger.warning("universe_snapshot not written: %s", _snap.get("error"))
    except Exception as _e_snap:
        _snap = {"success": False, "error": "snapshot_exception:" + type(_e_snap).__name__}
        try:
            from universe_snapshot import attach_universe_snapshot_provenance
            attach_universe_snapshot_provenance(valid_results, _snap)
        except Exception:
            pass
        logger.warning("universe_snapshot block failed: %s", _e_snap)

    # 4) Insufficient peers: explicit marker
    if len(valid_results) < min_peers:
        marker = {
            "available": False,
            "status": "insufficient_peers",
            "reason": "peer_count_below_minimum",
            "universe_size": len(valid_results),
            "minimum_required": min_peers,
            "minimum_sector_required": min_sector_peers,
            "peer_group_id": None,
            "peer_group_name": None,
            "universe_id": ( _snap.get("universe_id") if _snap.get("success") else None ),
            "universe_snapshot_id": ( _snap.get("snapshot_id") if _snap.get("success") else None ),
            "universe_run_id": _universe_run_id,
            "ranking_provenance_status": (
                "SNAPSHOT_BACKED" if _snap.get("success")
                else "UNVERIFIED_INPUT_BATCH"
            ),
        }
        for r in valid_results:
            r["peer_diagnostic"] = dict(marker)
        return results

    # 5) Purity snapshot BEFORE
    def _snapshot(items):
        snap = {}
        for r in items:
            sym = (r.get("metadata") or {}).get("symbol")
            if sym is None:
                continue
            fd = r.get("final_decision") or {}
            snap[sym] = fd.get("final_score_canonical")
        return snap

    before_snapshot = _snapshot(valid_results)

    # 6) Run PeerEngine (lazy import)
    from peer_engine import PeerEngine
    engine = PeerEngine(
        min_peers=min_peers,
        config={"min_sector_peers": min_sector_peers},
    )
    _peer_result = engine.compute_with_evidence(valid_results)
    peer_map = _peer_result.get("contexts", {})
    _peer_inputs = (_peer_result.get("evidence") or {}).get("inputs", {})
    _adapter_evidence = {
        "adapter_input_count": len(results),
        "adapter_rejected_count": len(results) - len(valid_results),
        "engine_input_count": len(valid_results),
        "engine_rejected_count": int(_peer_inputs.get("rejected_count", 0)),
        "accepted_count": int(_peer_inputs.get("accepted_count", 0)),
        "duplicate_symbols": list(_peer_inputs.get("duplicate_symbols", [])),
        "blocked": bool((_peer_result.get("evidence") or {}).get("blocked", False)),
        "adapter_conservation_ok": (
            len(results) == (len(results) - len(valid_results)) + len(valid_results)
        ),
        "engine_conservation_ok": (
            len(valid_results) == int(_peer_inputs.get("rejected_count", 0))
            + int(_peer_inputs.get("accepted_count", 0))
        ),
    }
    # Evidence conservation: every adapter input is either rejected by the
    # adapter or passed to the engine; every engine input is either rejected
    # by PeerEngine or accepted. Keep this summary additive and auditable.
    for _r in results:
        if isinstance(_r, dict):
            _r["peer_evidence_summary"] = dict(_adapter_evidence)

    # 7) Purity guard AFTER
    after_snapshot = _snapshot(valid_results)
    if before_snapshot != after_snapshot:
        raise FISError(
            "ADR-001 violation: PeerEngine mutated canonical scores. "
            f"before={before_snapshot}, after={after_snapshot}"
        )

    # 8) Attach peer_diagnostic as SEPARATE key
    for r in valid_results:
        sym = (r.get("metadata") or {}).get("symbol")
        ctx = peer_map.get(sym) if sym is not None else None
        if ctx is None:
            r["peer_diagnostic"] = {
                "available": False,
                "status": "not_computed",
                "reason": "no_peer_context_for_symbol",
            }
        else:
            r["peer_diagnostic"] = ctx
        # The snapshot was persisted before PeerEngine ran. Project its
        # identity onto the peer result without changing any calculation.
        _us = r.get("universe_snapshot")
        if isinstance(_us, dict) and isinstance(r.get("peer_diagnostic"), dict):
            _pd = r["peer_diagnostic"]
            _pd["universe_id"] = _us.get("universe_id")
            _pd["universe_run_id"] = r.get("universe_run_id") or _us.get("universe_run_id")
            _pd["universe_snapshot_id"] = _us.get("snapshot_id")
            _pd["ranking_provenance_status"] = _us.get(
                "ranking_provenance_status", "UNVERIFIED_INPUT_BATCH"
            )

    # APP66: attach selection_score + selection_rank (Phase 2-F step 2).
    # Silent fail. Additive only. Same purity principle as peer enrichment.
    try:
        from score_selection_engine import SelectionEngine
        _engine = SelectionEngine()
        _sel_results = _engine.compute(valid_results)
        _sel_by_sym = {}
        for _s in _sel_results:
            _sym_key = _s.get("symbol")
            if _sym_key:
                _sel_by_sym[_sym_key] = _s
        for r in valid_results:
            _sym = (r.get("metadata") or {}).get("symbol")
            if _sym and _sym in _sel_by_sym:
                r["selection"] = _sel_by_sym[_sym]
            else:
                r["selection"] = {
                    "symbol": _sym,
                    "selection_score": None,
                    "selection_rank": None,
                    "status": "not_computed",
                }
    except Exception as e:
        logger.warning("APP66: failed to attach selection: %s", e)

    # Phase 14 app89: update decision_features with peer + recompute DSM
    try:
        from decision_features import update_features_with_peer
        from decision_engine import (
            compute_decision_state, compute_decision_state_with_hysteresis,
        )
        _cfg = ConfigManager.get_instance()
        _de_cfg = _cfg.get("decision_engine", default={}) or {}
        _de_enable = _de_cfg.get("enable", True)
        _de_rules = _de_cfg.get("rules", []) or []
        _de_hz = _de_cfg.get("hysteresis", {}) or {}
        _hz_enable = _de_hz.get("enable", True)
        _hz_periods = _de_hz.get("confirmation_periods", 2)

        for r in valid_results:
            _sym = (r.get("metadata") or {}).get("symbol")
            try:
                _df = r.get("decision_features")
                if not isinstance(_df, dict):
                    continue
                update_features_with_peer(_df, r)
                r["decision_features"] = _df

                if _de_enable and _de_rules:
                    if _hz_enable:
                        _dsm = compute_decision_state_with_hysteresis(
                            _df, _de_rules,
                            previous_state=None,
                            prior_confirmations=0,
                            confirmation_periods=_hz_periods,
                            enable_hysteresis=True,
                        )
                    else:
                        _dsm = compute_decision_state(_df, _de_rules)
                    if hasattr(_dsm, "to_dict"):
                        _d = _dsm.to_dict()
                        _d["status"] = "computed"
                        r["decision_state_machine"] = _d
            except Exception as _e_inner:
                logger.warning(
                    "app89: peer-update failed for %s: %s", _sym, _e_inner
                )
    except Exception as _e_outer:
        logger.warning("app89: peer-update block failed: %s", _e_outer)

    # app27: recompute comparison_integrity AFTER peer enrichment.
    # Pre-app27 CI was computed in analyze_single before peer data existed,
    # so it never saw f5/f6 updates from app89. Recompute here.
    # app1b: apply the same canonical fallback as app1 (analyze_single).
    # Without this, the removed comparison_integrity engine returns {}
    # and the empty dict propagates to Mode+.
    try:
        from comparison_integrity import compute_comparison_integrity
        for r in valid_results:
            try:
                _ci_r = compute_comparison_integrity(r)
                if not _ci_r:
                    _ci_r = {
                        "status": "not_computed",
                        "score": None,
                        "reason": "comparison_integrity_engine_unavailable",
                        "components": {},
                        "warnings": [],
                    }
                r["comparison_integrity"] = _ci_r
            except Exception as _e_ci:
                logger.warning(
                    "app27: CI recompute failed for %s: %s",
                    (r.get("metadata") or {}).get("symbol"), _e_ci,
                )
                r["comparison_integrity"] = {
                    "status": "error",
                    "score": None,
                    "reason": "recompute_failed: " + type(_e_ci).__name__,
                    "components": {},
                    "warnings": [str(_e_ci)],
                }
    except Exception as _e_ci_outer:
        logger.warning("app27: CI recompute block failed: %s", _e_ci_outer)

    return results
