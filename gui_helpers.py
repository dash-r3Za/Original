# gui_helpers.py (v48.57-R15.30 – Phase A6: sector_rank_trajectory to Mode A + Mode+)
"""
توابع کمکی برای GUI.
- فقط Presentation Logic. هیچ تصمیم تحلیلی در این فایل گرفته نمی‌شود.
- v48.56-R15.29:
  * افزودن extract_risk_payload, extract_gate_rule, extract_stars_basis, build_decision_context
  * افزودن توابع پاک‌سازی اعداد (_clean_number, _safe_risk_score)
  * به‌روزرسانی تمام گزارش‌سازها برای ساختار تفکیک‌شده ریسک
  * افزودن effect_summary, runtime_evidence, fallbacks به خروجی‌ها
  * اصلاح fallback واحدها در _build_unit_contract برای فیلدهای درصدی
  * debt_to_asset به‌عنوان percent در unit_contract
- حفظ سایر قابلیت‌های R15.4
"""

import copy
import math
import logging
from typing import Dict, Any, List, Optional
import tkinter as tk

from core_base import make_serializable, ConfigManager, WARNING_METADATA, WarningType
from reporting_utils import build_flag_audit, build_score_waterfall
from utils import normalize_risk_level

logger = logging.getLogger(__name__)

# app121: MODULE_VERSION was absent — governance provenance gap.
# Historical fix markers (PATCH-49, PATCH-52, PATCH-59, PATCH-60a)
# were documented in the body without a file-level version.
MODULE_VERSION = "v48.66-R15.41-B2.14-OPERATIONAL-GROWTH-UNIT-MAP"  # Patch22-R1: Android save dialog uses folder picker + filename

# P33: canonical error projection for failed analyses.
def _error_projection(result):
    """Extract real error message from a failed analysis result.

    Prefers metadata.error (set by _build_empty_result) over the
    top-level error key (which is often empty). Includes
    failure_stage, trace_id, and error_details when present.
    """
    meta = result.get("metadata") or {}
    if not isinstance(meta, dict):
        meta = {}
    err = (
        result.get("error")
        or result.get("message")
        or meta.get("error")
        or meta.get("failure_stage")
        or "unknown_error_no_message"
    )
    proj = {
        "metadata": _build_lean_metadata(result),
        "error": err,
    }
    _fs = meta.get("failure_stage")
    if _fs:
        proj["failure_stage"] = _fs
    _tid = meta.get("trace_id") or result.get("trace_id")
    if _tid:
        proj["trace_id"] = _tid
    _ed = result.get("error_details")
    if _ed:
        proj["error_details"] = _ed
    return proj

# PATCH-49: AI-optimized lineage for Mode A
def _ai_optimize_lineage(raw):
    """Convert raw lineage dict to AI-friendly minimal form."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for field, rec in raw.items():
        if not isinstance(rec, dict):
            continue
        entry = {
            "raw": rec.get("original_value"),
            "final": rec.get("final_value"),
            "source": rec.get("source"),
            "status": rec.get("data_status"),
            "scoring_eligible": rec.get("scoring_eligibility"),
            "decision_eligibility": rec.get("decision_eligibility"),
            "reliability": rec.get("reliability"),
        }
        if rec.get("anomaly_detected"):
            entry["anomaly"] = {
                "severity": rec.get("anomaly_severity"),
                "impact_factor": rec.get("anomaly_impact_factor"),
                "confidence": rec.get("anomaly_confidence"),
            }
        tr = rec.get("transformations") or []
        if tr:
            entry["transformations"] = list(tr)[-5:]
        out[field] = entry
    return out

# PATCH-52: build effect_ledger from runtime_evidence.effect_observations
def _build_effect_ledger(result):
    """Canonical source: runtime_evidence.effect_observations.

    FIX-05: diagnostic_only effects (e.g. EFF_BUBBLE_RISK_HIGH,
    EFF_CLASSIFICATION_*) are recorded with applied=True at the collector
    level (they "fired"), but they DO NOT affect score. They are split
    into a separate `diagnostic_observations` bucket so consumers of
    applied_factors only see score-relevant effects.
    """
    try:
        from effect_ledger import EFFECT_LEDGER as _EL
    except Exception:
        _EL = {}

    ledger = {
        "applied_count": 0,
        "rejected_count": 0,
        "diagnostic_count": 0,
        "total_events": 0,
        "applied_factors": [],
        "rejected_factors": [],
        "diagnostic_observations": [],
        "source": "runtime_evidence.effect_observations",
        # FIX-06/17: explicit count scope to disambiguate from
        # effect_summary.applied_count (FactorRegistry scope).
        "count_scope": "runtime_effect_observations",
        "count_scope_note": (
            "All *_count fields in this ledger refer to "
            "runtime_evidence.effect_observations scope. They may exceed "
            "effect_summary.applied_count (FactorRegistry scope) because "
            "runtime observations include effects that bypass "
            "FactorRegistry (diagnostic, structural gates, classification "
            "labels). See effect_summary.effect_summary_scope for the "
            "FactorRegistry-scope counterpart."
        ),
    }
    re_ = (result.get("runtime_evidence") or {}) if isinstance(result, dict) else {}
    obs = re_.get("effect_observations") or []
    if not isinstance(obs, list):
        return ledger
    for o in obs:
        if not isinstance(o, dict):
            continue
        eid = o.get("effect_id")
        effect_def = _EL.get(eid, {}) if eid else {}
        is_diag = bool(effect_def.get("diagnostic_only", False))
        entry = {
            "effect_id": eid,
            "source_thresholds": o.get("source_threshold_ids") or [],
            "target_layer": o.get("target_layer"),
            "target_field": o.get("target_field"),
            "operation": o.get("operation"),
            "observed_magnitude": o.get("observed_magnitude"),
            "numeric_impact": o.get("numeric_impact"),
            "applied": bool(o.get("applied")),
            "diagnostic_only": is_diag,
            # H-03: 6-state attribution fields
            "detected": True,
            "eligible": bool(o.get("applied")) or is_diag,
            "suppressed": not (bool(o.get("applied")) or is_diag),
            "source_location": o.get("source_location"),
            "timestamp": o.get("timestamp"),
        }
        if entry["applied"]:
            if is_diag:
                ledger["diagnostic_observations"].append(entry)
                ledger["diagnostic_count"] += 1
            else:
                ledger["applied_factors"].append(entry)
                ledger["applied_count"] += 1
        else:
            ledger["rejected_factors"].append(entry)
            ledger["rejected_count"] += 1
    ledger["total_events"] = len(obs)
    return ledger

# PATCH-59: Mode A enrichment helpers for AI audit
def _build_threshold_registry_snapshot(result):
    """Build registry snapshot for used thresholds (pure projection).

    Reads used threshold_ids from runtime_evidence.threshold_observations,
    handling both list form and compact dict form. Joins with
    THRESHOLD_REGISTRY to fetch static metadata. No re-evaluation.
    """
    try:
        from threshold_registry import THRESHOLD_REGISTRY
    except ImportError:
        return {}

    re_ = (result.get("runtime_evidence") or {}) if isinstance(result, dict) else {}
    raw = re_.get("threshold_observations")

    used_ids = set()
    if isinstance(raw, list):
        # app3_phase3: filter to TRIGGERED only. A.json real case: 48 entries
        # (14 triggered + 34 not-triggered). Not-triggered thresholds carried
        # zero audit value (they fired nothing) and inflated snapshot 3.4x.
        for o in raw:
            if isinstance(o, dict) and o.get("triggered"):
                tid = o.get("threshold_id")
                if tid:
                    used_ids.add(tid)
    elif isinstance(raw, dict):
        for o in (raw.get("triggered") or []):
            if isinstance(o, dict) and o.get("id"):
                used_ids.add(o["id"])

    snap = {}
    for tid in used_ids:
        entry = THRESHOLD_REGISTRY.get(tid)
        if isinstance(entry, dict):
            item = {
                "value": entry.get("value"),
                "owner": entry.get("owner"),
            }
            if entry.get("effect_id"):
                item["eff_id"] = entry["effect_id"]
            snap[tid] = item
    return snap

def _add_threshold_registry_snapshot(report, result):
    """Filtered snapshot of ONLY-used thresholds from registry."""
    snap = _build_threshold_registry_snapshot(result)
    report["threshold_registry_snapshot"] = snap
    report["threshold_registry_snapshot_count"] = len(snap)

def _extract_threshold_effects(result, include_configured_value=False,
                                registry_snapshot=None):
    """Extract triggered threshold effects from canonical L1.

    Handles both source forms in result["runtime_evidence"]["threshold_observations"]:
      - Full list (fresh L1)
      - Compact dict {"triggered": [...], ...} (after Mode A compaction)

    In compact form, static metadata (metric, operator) is recovered from
    THRESHOLD_REGISTRY by threshold_id. No threshold is re-evaluated here.

    Args:
        result: canonical L1 dict
        include_configured_value: if True, joins configured_value from
            registry_snapshot[threshold_id]["value"]
        registry_snapshot: dict {threshold_id: {"value": ..., ...}}

    Returns:
        list of dicts, one per unique triggered threshold, with fields:
        threshold_id, metric, operator, observed_value, effect_id
        (+ configured_value if requested and available)
    """
    re_ = (result.get("runtime_evidence") or {}) if isinstance(result, dict) else {}
    raw = re_.get("threshold_observations")

    triggered = []

    if isinstance(raw, list):
        for o in raw:
            if not isinstance(o, dict):
                continue
            if not o.get("triggered"):
                continue
            triggered.append({
                "threshold_id": o.get("threshold_id"),
                "metric": o.get("metric"),
                "operator": o.get("operator"),
                "observed_value": o.get("observed_value"),
                "effect_id": o.get("effect_id"),
                # app3_phase3: explicit effect_executed. Separates
                # "fired + numeric effect applied" from "fired + no
                # effect executed" (e.g. THR_STARS_FOUR: score lookup,
                # not score mutation). AI consumers can now filter:
                # [e for e in threshold_effects if e["effect_executed"]]
                "effect_executed": bool(o.get("effect_executed", False)),
            })
    elif isinstance(raw, dict):
        try:
            from threshold_registry import THRESHOLD_REGISTRY as _TR
        except ImportError:
            _TR = {}
        for o in (raw.get("triggered") or []):
            if not isinstance(o, dict):
                continue
            tid = o.get("id")
            reg = _TR.get(tid, {}) if tid else {}
            triggered.append({
                "threshold_id": tid,
                "metric": reg.get("metric"),
                "operator": reg.get("operator"),
                "observed_value": o.get("obs"),
                "effect_id": o.get("eff_id"),
                # app5_phase3c: read eff_exec from compact form (as written
                # by _compact_threshold_observations). Legacy compact data
                # without eff_exec falls back to False.
                "effect_executed": bool(o.get("eff_exec", False)),
            })
    else:
        return []

    seen = set()
    deduped = []
    for e in triggered:
        tid = e.get("threshold_id")
        if tid and tid not in seen:
            seen.add(tid)
            deduped.append(e)

    if include_configured_value and isinstance(registry_snapshot, dict):
        for e in deduped:
            tid = e.get("threshold_id")
            snap = registry_snapshot.get(tid) if tid else None
            if isinstance(snap, dict):
                v = snap.get("value")
                if v is not None:
                    e["configured_value"] = v

    return deduped

def _add_threshold_effects(report, result):
    """Mode A: triggered-only threshold effects.

    app26: include_configured_value=True (symmetric with Mode +).
    """
    effects = _extract_threshold_effects(
        result,
        include_configured_value=True,
        registry_snapshot=_build_threshold_registry_snapshot(result),
    )
    report["threshold_effects"] = effects
    report["threshold_effects_count"] = len(effects)

def _compact_evidence_summary(summary: dict) -> dict:
    """P1-1k: compact runtime_evidence.summary — حذف decision_finalized.effect_summary تکراری."""
    if not isinstance(summary, dict):
        return summary

    out = {}

    # threshold_counts / effect_counts (اگر هستند)
    for k in ("total_threshold_observations", "total_effect_observations",
              "total_general_observations", "total_all_observations",
              "thresholds_evaluated", "thresholds_triggered", "effects_executed",
              "triggered_threshold_ids", "executed_effect_ids",
              "unknown_threshold_count", "unknown_effect_count"):
        if summary.get(k) is not None:
            out[k] = summary[k]

    # decision_finalized: فقط ۵ فیلد ضروری
    df = summary.get("decision_finalized")
    if isinstance(df, dict):
        df_compact = {}
        for k in ("final_score", "stars", "recommendation", "gate", "decision_usable"):
            if df.get(k) is not None:
                df_compact[k] = df[k]
        # حذف: effect_summary, timestamp
        if df_compact:
            out["decision_finalized"] = df_compact

    return out

def _compact_effect_ledger(ledger: dict) -> dict:
    """P1-1k: compact effect_ledger — حذف metadata تکراری."""
    if not isinstance(ledger, dict):
        return ledger

    out = {}
    # FIX-05b / FIX-06/17b: preserve diagnostic scope + count scope
    # through compaction. Previously _build_effect_ledger produced the
    # canonical shape but _compact_effect_ledger stripped it back to the
    # legacy {applied_count, rejected_count, total_events} form.
    for k in ("applied_count", "rejected_count", "diagnostic_count",
              "total_events", "count_scope", "count_scope_note"):
        if ledger.get(k) is not None:
            out[k] = ledger[k]

    applied = ledger.get("applied_factors") or []
    if isinstance(applied, list):
        compact = []
        for e in applied:
            if not isinstance(e, dict):
                continue
            item = {}
            for f in ("effect_id", "target_field", "target_layer", "operation", "observed_magnitude", "numeric_impact", "applied", "detected", "eligible", "suppressed", "source_location", "source_thresholds"):
                v = e.get(f)
                if v is not None:
                    item[f] = v
            if item:
                compact.append(item)
        out["applied_factors"] = compact

    rejected = ledger.get("rejected_factors") or []
    if isinstance(rejected, list):
        compact = []
        for e in rejected:
            if not isinstance(e, dict):
                continue
            item = {}
            for f in ("effect_id", "applied", "detected", "eligible",
                      "suppressed", "source_thresholds",
                      "target_layer", "target_field", "operation",
                      "source_location", "observed_magnitude",
                      "numeric_impact"):
                v = e.get(f)
                if v is not None:
                    item[f] = v
            if item:
                compact.append(item)
        out["rejected_factors"] = compact

    # FIX-05b: preserve the diagnostic_observations bucket (diagnostic-only
    # effects that fired but did not affect score).
    diag = ledger.get("diagnostic_observations") or []
    if isinstance(diag, list):
        compact = []
        for e in diag:
            if not isinstance(e, dict):
                continue
            item = {}
            for f in ("effect_id", "target_field", "target_layer", "operation",
                      "observed_magnitude", "numeric_impact", "applied",
                      "diagnostic_only", "detected", "eligible", "suppressed",
                      "source_location", "source_thresholds"):
                v = e.get(f)
                if v is not None:
                    item[f] = v
            if item:
                compact.append(item)
        out["diagnostic_observations"] = compact

    return out

def _compact_effect_observations(effects: list) -> list:
    """P1-1g + FIX-09: compact effect_observations — schema-stable.

    FIX-09: every entry now carries the SAME four keys:
        effect_id, applied, obs_mag, impact
    Values that are absent become None instead of being omitted. This
    eliminates schema drift between entries in the same list and makes
    the output safe for downstream consumers that assume a fixed shape.
    """
    if not isinstance(effects, list):
        return []

    compact = []
    for e in effects:
        if not isinstance(e, dict):
            continue
        eid = e.get("effect_id")
        if not eid:
            continue
        _obs = e.get("observed_magnitude")
        if _obs is None:
            _obs_type = "missing"
        elif isinstance(_obs, bool):
            _obs_type = "categorical"
        elif isinstance(_obs, (int, float)):
            _obs_type = "numeric"
        elif isinstance(_obs, str):
            _obs_type = "categorical"
        elif isinstance(_obs, dict):
            _obs_type = "structured"
        elif isinstance(_obs, (list, tuple)):
            _obs_type = "structured"
        else:
            _obs_type = "unknown"

        compact.append({
            "effect_id":   eid,
            "applied":     bool(e.get("applied", False)),
            "obs_mag":     _obs,
            # FIX-16: explicit type marker so consumers do not have to
            # infer the observed_magnitude type from the value itself.
            "obs_mag_type": _obs_type,
            "impact":      e.get("numeric_impact"),
        })

    return compact

def _compact_lineage(lineage: dict) -> dict:
    """P1-1f: compact lineage — حذف noise transformations و فیلدهای پیش‌فرض."""
    if not isinstance(lineage, dict):
        return {}

    KEEP_TRANSFORM_PREFIXES = (
        "real_adjust_", "percent_to_ratio", "log1p",
        "ANOMALY_", "CONSISTENCY_", "DIAGNOSTIC:", "CLIP_",
        "PERIOD_ALIGNMENT_WARNING",
    )

    compact = {}
    for field_name, entry in lineage.items():
        if not isinstance(entry, dict):
            continue

        item = {}

        # raw فقط اگر متفاوت از final
        raw = entry.get("raw")
        final = entry.get("final")
        if raw is not None and raw != final:
            item["raw"] = raw

        if final is not None:
            item["final"] = final

        # source فقط اگر reported نباشد
        source = entry.get("source")
        if source and source != "reported":
            item["source"] = source

        # status فقط اگر VALID نباشد
        status = entry.get("status")
        if status and status != "VALID":
            item["status"] = status

        # reliability فقط اگر 1.0 نباشد
        rel = entry.get("reliability")
        if rel is not None and rel != 1.0:
            item["reliability"] = rel

        # transformations فقط موارد مهم
        transformations = entry.get("transformations") or []
        if isinstance(transformations, list):
            filtered = [
                t for t in transformations
                if isinstance(t, str) and any(t.startswith(p) for p in KEEP_TRANSFORM_PREFIXES)
            ]
            if filtered:
                item["transformations"] = filtered

        compact[field_name] = item

    return compact

def _compact_derived_metric_trace(trace: dict) -> dict:
    """P1-1d: compact derived_metric_trace — حفظ value + inputs + constants + raw."""
    if not isinstance(trace, dict):
        return {}

    compact = {}
    for metric_id, entry in trace.items():
        if not isinstance(entry, dict):
            continue

        validity = entry.get("validity", "ok")

        # غیر-ok: فقط validity + reason
        if validity != "ok":
            item = {"validity": validity}
            if entry.get("reason"):
                item["reason"] = entry["reason"]
            compact[metric_id] = item
            continue

        # ok: فقط ضروریات
        item = {}
        if "value" in entry:
            item["value"] = entry["value"]
        if entry.get("inputs"):
            item["inputs"] = entry["inputs"]
        if entry.get("constants"):
            item["constants"] = entry["constants"]
        # فقط برای growth_consistency و metricهای خاص
        if entry.get("raw_inputs"):
            item["raw_inputs"] = entry["raw_inputs"]
        if entry.get("raw_intermediate"):
            item["raw_intermediate"] = entry["raw_intermediate"]
        if entry.get("level"):
            item["level"] = entry["level"]
        if entry.get("signal_values"):
            item["signal_values"] = entry["signal_values"]

        compact[metric_id] = item

    return compact

def _compact_threshold_observations(observations: list) -> dict:
    """P1-1c: compact threshold_observations — split triggered/not_triggered."""
    if not isinstance(observations, list):
        return {"triggered": [], "not_triggered": [], "counts": {"triggered": 0, "not_triggered": 0, "total": 0}}

    triggered = []
    not_triggered = []
    for o in observations:
        if not isinstance(o, dict):
            continue
        tid = o.get("threshold_id")
        if not tid:
            continue
        is_trig = bool(o.get("triggered"))
        obs_val = o.get("observed_value")
        if is_trig:
            entry = {"id": tid, "obs": obs_val}
            if o.get("effect_id"):
                entry["eff_id"] = o["effect_id"]
            if o.get("effect_value") is not None:
                entry["eff_val"] = o["effect_value"]
            if o.get("source_location"):
                entry["src"] = o["source_location"]
            # app5_phase3c: preserve effect_executed through compaction so
            # downstream consumers reading the compact form (e.g. dict-
            # branch of _extract_threshold_effects) can reconstruct it.
            entry["eff_exec"] = bool(o.get("effect_executed", False))
            triggered.append(entry)
        else:
            not_triggered.append({"id": tid, "obs": obs_val})

    return {
        "triggered": triggered,
        "not_triggered": not_triggered,
        "counts": {
            "triggered": len(triggered),
            "not_triggered": len(not_triggered),
            "total": len(triggered) + len(not_triggered),
        },
    }

def _build_final_score_path(result: dict) -> dict:
    """P0-3: projection از full_trace به final_score_path (نه محاسبه جدید)."""
    if not isinstance(result, dict):
        return {}
    full_trace = result.get('full_trace') or []
    if not isinstance(full_trace, list) or not full_trace:
        return {
            'source': 'full_trace',
            'steps': [],
            'final_score': None,
            'reconciled': False,
            'error': 'full_trace_empty_or_missing',
        }
    steps = []
    for seq, step in enumerate(full_trace, start=1):
        if not isinstance(step, dict):
            continue
        steps.append({
            'sequence': seq,
            'stage': step.get('stage'),
            'before': _clean_number(step.get('before')),
            'after': _clean_number(step.get('after')),
            'delta': _clean_number(step.get('delta')),
            'reason_code': step.get('reason_code'),
            'factor_id': step.get('factor_id'),
            'modifier_type': step.get('modifier_type'),
        })
    fd = result.get('final_decision') or {}
    final_score = fd.get('final_score_canonical')
    reconciled = False
    if steps:
        last_after = steps[-1].get('after')
        if isinstance(last_after, (int, float)) and isinstance(final_score, (int, float)):
            # R-14: relative tolerance. Fixed 0.01 was misleading for
            # large scores (e.g. 90.0) where 0.01 is 0.01% — too tight
            # against legit 2-decimal rounding.
            _tol = max(0.01, 0.001 * abs(final_score))
            reconciled = abs(last_after - final_score) < _tol
    return {
        'source': 'full_trace',
        'steps': steps,
        'final_score': _clean_number(final_score),
        'reconciled': reconciled,
    }

def _add_weight_profile_resolution(report, result):
    """Explain how module weights were chosen (regime-driven)."""
    # PATCH-64: read from `result` (canonical raw output) because
    # `calibration` and `module_weights` live there, not in `report`.
    # Fallback to `report` for backward compatibility.
    mp = result.get("model_policy") or report.get("model_policy") or {}
    cal = result.get("calibration") or report.get("calibration") or {}
    regime = cal.get("regime") if isinstance(cal, dict) else None
    regime_audit = cal.get("regime_audit") if isinstance(cal, dict) else None
    ew = None
    if isinstance(cal, dict):
        ew = cal.get("evidence_weights")
    if not isinstance(ew, dict):
        ew = result.get("module_weights") or report.get("module_weights")
    # app7_phase5a (A-15): distinguish regime recommendation from
    # actually-applied weights. Previously weight_source reflected only
    # calibration.regime.weight_source (the regime engine's label), even
    # when pipeline.py::resolve_effective_weights overrode the weights
    # with an industry-specific profile. B_v2 evidence: regime_source
    # said "IRAN_VERY_HIGH_INFLATION" while reconstruction_audit.weight_source
    # said "INDUSTRY:CHEMICALS" — two truthful but inconsistent labels.
    _regime_profile = (regime or {}).get("recommended_weight_profile") if isinstance(regime, dict) else None
    _regime_source = (regime or {}).get("weight_source") if isinstance(regime, dict) else None

    # Resolve the ACTUAL applied source from two independent signals:
    #   1. result["industry_resolution"] (structured, preferred)
    #   2. result["reconstruction_audit"]["weight_source"] (canonical fallback)
    _ind = result.get("industry_resolution") if isinstance(result, dict) else None
    if not isinstance(_ind, dict):
        _ind = {}
    _ind_source = _ind.get("source")
    _ind_industry_source = _ind.get("industry_source", _ind_source)
    _ind_key = _ind.get("industry_key")

    _rec = result.get("reconstruction_audit") if isinstance(result, dict) else None
    _rec_ws = _rec.get("weight_source") if isinstance(_rec, dict) else None

    if _ind_source in ("industry", "industry_shrinkage") and _ind_key:
        _applied_source = "INDUSTRY:" + str(_ind_key)
        _override_applied = True
    elif isinstance(_rec_ws, str) and _rec_ws.startswith("INDUSTRY:"):
        _applied_source = _rec_ws
        _override_applied = True
        if not _ind_key:
            _ind_key = _rec_ws[len("INDUSTRY:"):]
    else:
        _applied_source = _regime_source or _rec_ws or "unknown"
        _override_applied = False

    report["weight_profile_resolution"] = {
        "inflation_regime": mp.get("inflation_regime"),
        # --- regime layer (what economic_regime_engine recommended) ---
        "regime_recommended_profile": _regime_profile,
        "regime_weight_source": _regime_source,
        "profile_selection_reason": (regime or {}).get("profile_selection_reason") if isinstance(regime, dict) else None,
        # --- industry override layer (what was actually applied) ---
        "industry_override_applied": _override_applied,
        "industry_key": _ind_key,
        "industry_source": _ind_industry_source,
        "applied_weight_source": _applied_source,
        # --- backward-compat (legacy field names; preserved meaning) ---
        "recommended_weight_profile": _regime_profile,
        "weight_source": _regime_source,
        "effective_weights": ew if isinstance(ew, dict) else None,
        "regime_evidence": (regime_audit or {}).get("regime_evidence") if isinstance(regime_audit, dict) else None,
        "available_inputs": (regime or {}).get("available_inputs") if isinstance(regime, dict) else None,
        "missing_inputs": (regime or {}).get("missing_inputs") if isinstance(regime, dict) else None,
        "note": (
            "app7_phase5a (A-15): regime_recommended_profile is the "
            "economic_regime_engine recommendation. When "
            "industry_override_applied=True, the pipeline's actual "
            "effective_weights came from industry_profile via "
            "resolve_effective_weights; regime recommendation was "
            "superseded. Consumers must read applied_weight_source for "
            "the truth about which profile governed the run. Legacy "
            "'recommended_weight_profile' and 'weight_source' refer "
            "only to the regime layer and are preserved for backward "
            "compatibility."
        ),
        "_availability": "full" if isinstance(regime, dict) else "partial",
    }

def _add_effect_contracts(report, result):
    """Contracts (registry entries) for all applied/rejected effects."""
    try:
        from effect_ledger import EFFECT_LEDGER
    except ImportError:
        report["effect_contracts"] = {}
        return
    el = report.get("effect_ledger") or {}
    used_ids = set()
    for f in (el.get("applied_factors") or []):
        if isinstance(f, dict) and f.get("effect_id"):
            used_ids.add(f["effect_id"])
    for f in (el.get("rejected_factors") or []):
        if isinstance(f, dict) and f.get("effect_id"):
            used_ids.add(f["effect_id"])
    contracts = {}
    for eid in used_ids:
        entry = EFFECT_LEDGER.get(eid)
        if isinstance(entry, dict):
            contracts[eid] = {
                "effect_id": eid,
                "effect_type": entry.get("effect_type"),
                "magnitude": entry.get("magnitude"),
                "diagnostic_only": entry.get("diagnostic_only", False),
                "numeric_effect": entry.get("numeric_effect", False),
                "double_count_group": entry.get("double_count_group"),
                "source_thresholds": entry.get("source_thresholds", []),
            }
    report["effect_contracts"] = contracts
    report["effect_contracts_count"] = len(contracts)

# PATCH-48: safe iteration for risk_components (dict OR list)
def _safe_risk_components_items(risk_payload):
    """Return list of (name, dict) tuples for risk_components.

    Handles:
      - dict form: {"leverage": {...}, ...}
      - list form: [{"component_name": "...", ...}, ...]
      - empty / missing
    """
    if not isinstance(risk_payload, dict):
        return []
    rc = risk_payload.get("risk_components", {})
    items = []
    if isinstance(rc, dict):
        items = list(rc.items())
    elif isinstance(rc, list):
        for i, c in enumerate(rc):
            if isinstance(c, dict):
                n = (c.get("component_name")
                     or c.get("name")
                     or c.get("field")
                     or f"component_{i}")
                items.append((n, c))
    return items

# ✅ PATCH-15 (CONTRACT-004): Single source of truth for
# classification_status semantics. Fuzzy membership != decision confidence.
CLASSIFICATION_STATUS = "indicative"

# ======================= Persian Helpers ========================
def fa(text):
    if not isinstance(text, str):
        return str(text)
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        reshaped = arabic_reshaper.reshape(text)
        return get_display(reshaped)
    except ImportError:
        return text

def fix_entry_text(entry):
    current = entry.get()
    if not current:
        return
    if any('\u0600' <= c <= '\u06FF' for c in current):
        try:
            import arabic_reshaper
            from bidi.algorithm import get_display
            reshaped = arabic_reshaper.reshape(current)
            fixed = get_display(reshaped)
            entry.delete(0, 'end')
            entry.insert(0, fixed)
        except ImportError:
            pass

# ======================= Numeric Keypad ========================
class NumericKeypad(tk.Toplevel):
    def __init__(self, parent, target_entry=None, on_close=None):
        super().__init__(parent)
        self.parent = parent
        self.target_entry = target_entry
        self.on_close = on_close
        self.title("")
        self.overrideredirect(True)
        self.attributes('-topmost', True)
        self.resizable(False, False)
        self.withdraw()

        buttons = [  
            ['7','8','9','⌫'],  
            ['4','5','6','+/-'],  
            ['1','2','3',','],  
            ['0','.','Enter']  
        ]
        for r, row in enumerate(buttons):
            for c, text in enumerate(row):
                if text == ' ': continue
                colspan = 2 if (text == 'Enter' and r == 3) else 1
                bg, fg = None, None
                if text == '⌫': bg, fg = '#f44336', 'white'
                elif text in ('Enter', ','): bg, fg = '#4CAF50', 'white'
                btn = tk.Button(self, text=text, font=("Tahoma",11), width=5, height=2,
                                bg=bg, fg=fg, command=lambda t=text: self._on_click(t))
                btn.grid(row=r, column=c, columnspan=colspan, padx=2, pady=2, sticky="nsew")
                if colspan > 1: break
        for i in range(4): self.grid_columnconfigure(i, weight=1)
        for i in range(4): self.grid_rowconfigure(i, weight=1)

    def _on_click(self, char):
        if char == '⌫': self._backspace()
        elif char == '+/-': self._toggle_sign()
        elif char in ('Enter','↵'):
            if self.target_entry: self.target_entry.tk_focusNext().focus_set()
        else:
            if self.target_entry: self.target_entry.insert(tk.INSERT, char)

    def _backspace(self):
        if self.target_entry is None: return
        cur = self.target_entry.get()
        idx = self.target_entry.index(tk.INSERT)
        if idx > 0:
            new = cur[:idx-1] + cur[idx:]
            self.target_entry.delete(0, tk.END)
            self.target_entry.insert(0, new)
            self.target_entry.icursor(idx-1)

    def _toggle_sign(self):
        if self.target_entry is None: 
            return
        cur = self.target_entry.get().strip()
        if not cur:
            return
        self.target_entry.delete(0, tk.END)
        if cur.startswith('-'):
            self.target_entry.insert(0, cur[1:])
        else:
            self.target_entry.insert(0, '-' + cur)

    def hide(self):
        self.withdraw()
        if self.on_close: self.on_close()

    def show(self, target_entry=None):
        if target_entry: self.target_entry = target_entry
        self.deiconify()
        self.lift()
        self.update_position()

    def update_position(self):
        self.update_idletasks()
        r = self.parent
        x = r.winfo_rootx() + r.winfo_width()//2 - self.winfo_reqwidth()//2
        y = r.winfo_rooty() + r.winfo_height() - self.winfo_reqheight() - 10
        self.geometry(f"+{x}+{y}")

# ======================= Canonical Helpers ========================
def _canonical_score(result: dict) -> float:
    sp = result.get("score_pipeline", {})
    if not isinstance(sp, dict):
        raise ValueError("P0: score_pipeline must be dict")

    final_score = sp.get("final_score")
    final_score_canonical = sp.get("final_score_canonical")

    if final_score is None or final_score_canonical is None:
        raise ValueError("P0: final_score/final_score_canonical missing in score_pipeline")

    if isinstance(final_score, bool) or not isinstance(final_score, (int, float)):
        raise ValueError("P0: final_score must be numeric")
    if isinstance(final_score_canonical, bool) or not isinstance(final_score_canonical, (int, float)):
        raise ValueError("P0: final_score_canonical must be numeric")

    if not math.isfinite(float(final_score)) or not math.isfinite(float(final_score_canonical)):
        raise ValueError("P0: final_score/final_score_canonical must be finite")

    if not math.isclose(float(final_score), float(final_score_canonical), rel_tol=0.0, abs_tol=1e-9):
        raise ValueError(f"P0: final_score mismatch: {final_score} != {final_score_canonical}")

    return float(final_score_canonical)

def _canonical_stars(final_dec: dict):
    stars_count = final_dec.get("stars_count")
    stars_display = final_dec.get("stars_display")
    if stars_count is None or stars_display is None:
        raise ValueError("P1: canonical stars projection missing")
    if not isinstance(stars_count, int) or stars_count < 0 or stars_count > 5:
        raise ValueError("P1: stars_count invalid")
    expected_display = "★" * stars_count + "☆" * (5 - stars_count)
    if stars_display != expected_display:
        raise ValueError(f"P1: stars_display mismatch: {stars_display} != {expected_display}")
    return stars_count, stars_display

def _canonical_decision_grade(final_dec: dict) -> str:
    grade = final_dec.get("decision_grade")
    if not isinstance(grade, str) or not grade.strip():
        raise ValueError("P1: decision_grade missing or empty")
    return grade

def _get_unit_contract_details(result: dict):
    """Return producer-supplied unit audit details without fabricating them."""
    if not isinstance(result, dict):
        return None
    details = result.get("unit_contract_details")
    if isinstance(details, (dict, list)):
        return details
    model_policy = result.get("model_policy")
    if isinstance(model_policy, dict):
        details = model_policy.get("unit_contract_details")
        if isinstance(details, (dict, list)):
            return details
    return None

def _get_unit_contract(result: dict) -> dict:
    contract = result.get("unit_contract")
    if isinstance(contract, dict):
        return contract
    model_policy = result.get("model_policy", {})
    if isinstance(model_policy, dict):
        contract = model_policy.get("unit_contract")
        if isinstance(contract, dict):
            return contract
    # app122: pure projection contract — return empty dict, not None.
    # Consumers can iterate safely without None checks.
    return {}

def _get_config_snapshot(result) -> dict:
    if hasattr(result, 'config_snapshot'):
        snapshot = getattr(result, 'config_snapshot')
        if isinstance(snapshot, dict):
            return copy.deepcopy(snapshot)
    if isinstance(result, dict):
        snapshot = result.get('config_snapshot')
        if isinstance(snapshot, dict):
            return copy.deepcopy(snapshot)
    # app123: pure projection contract — do NOT read global ConfigManager.
    # Missing snapshot is a contract violation upstream, not a reason
    # to depend on ambient global state.
    return {}

# ======================= Machine ID Mappings ========================
def _machine_risk_level(level):
    """Normalize any case to machine form (lowercase).
    F1-5: delegates to canonical normalize_risk_level from utils."""
    if level is None:
        return None
    return normalize_risk_level(level, style="machine")

def _machine_gate(gate: Optional[str]) -> Optional[str]:
    if gate is None:
        return None
    mapping = {
        "FULL": "full",
        "CONDITIONAL": "conditional",
        "WEAK": "weak",
        "NO_VERDICT": "no_verdict",
    }
    return mapping.get(gate, "unknown")

def _machine_flag_id(flag_name: str, flag_item: dict = None) -> str:
    # ✅ GH-002: اولویت با flag_id واقعی
    if isinstance(flag_item, dict):
        flag_id = flag_item.get("id", flag_item.get("flag_id"))
        if flag_id and isinstance(flag_id, str):
            return flag_id
    mapping = {
        "سودآوری واقعی به‌شدت منفی": "real_roe_severely_negative",
        "سودآوری واقعی نسبتاً منفی": "real_roe_moderately_negative",
        "سودآوری واقعی کمی منفی": "real_roe_slightly_negative",
        "دادهٔ پرت": "data_anomaly",
        "دادهٔ پرت شدید": "data_anomaly_critical",
        "P/FCF بحرانی (شرطی)": "p_fcf_critical_conditional",
    }
    return mapping.get(flag_name, "unknown")

# ======================= Risk / Gate / Stars Extraction ========================
# app124 (F-9): legacy bands for flat-field fallback.
# NOTE: These are NOT the canonical RiskEngine thresholds (30/20/10).
# They mirror the historical fallback path in extract_risk_payload.
_RISK_SCORE_HIGH_THRESHOLD = 70
_RISK_SCORE_MEDIUM_THRESHOLD = 40

def map_risk_score_to_level(score: float) -> str:
    """تبدیل امتیاز ریسک به سطح متنی (low/medium/high)."""
    if score > _RISK_SCORE_HIGH_THRESHOLD:
        return "high"
    elif score > _RISK_SCORE_MEDIUM_THRESHOLD:
        return "medium"
    else:
        return "low"

def extract_risk_payload(result: dict) -> dict:
    """
    PATCH-66c: Priority order for risk extraction:
      1. risk_payload  (canonical structured)
      2. risk_details  (legacy alias, only if uncontaminated)
      3. flat fields   (safe fallback, never assigns dict to level)
    """
    # PATCH-66c: Priority 1 - canonical structured risk_payload
    if 'risk_payload' in result and isinstance(result['risk_payload'], dict):
        rp = result['risk_payload']
        if isinstance(rp.get('fundamental'), dict) and isinstance(rp['fundamental'].get('level'), str):
            # PATCH-44: inject risk_level_trace before early-return
            _rlt = (result.get("risk") or {}).get("risk_level_trace", {})
            if _rlt:
                rp = dict(rp)
                rp["risk_level_trace"] = _rlt
            return rp

    # PATCH-66c: Priority 2 - legacy risk_details (only if not contaminated)
    if 'risk_details' in result and isinstance(result['risk_details'], dict):
        rd = result['risk_details']
        fund = rd.get('fundamental')
        if isinstance(fund, dict) and isinstance(fund.get('level'), str):
            return rd

    # PATCH-66c: Priority 3 - safe fallback from flat fields
    # Never assign a dict as 'level'
    raw_risk = result.get('risk')
    if isinstance(raw_risk, dict):
        level_value = raw_risk.get('risk_level')
        if not isinstance(level_value, str):
            fl = raw_risk.get('fundamental')
            if isinstance(fl, dict) and isinstance(fl.get('level'), str):
                level_value = fl['level']
            else:
                level_value = 'unknown'
    elif isinstance(raw_risk, str):
        level_value = raw_risk
    else:
        level_value = 'unknown'

    fundamental = {
        "score": result.get('risk_score', 0.0) or 0.0,
        "level": level_value,
    }
    data = result.get('data_risk', {}) or {}
    combined_score = max(fundamental["score"], data.get("score", 0.0))
    combined = {
        "score": combined_score,
        "level": map_risk_score_to_level(combined_score)
    }
    return {
        "fundamental": fundamental,
        "data": data,
        "combined": combined,
        "risk_components": result.get('risk_components', []),
        "risk_level_trace": (result.get("risk") or {}).get("risk_level_trace", {}),  # PATCH-43
    }

def extract_gate_rule(result: dict) -> dict:
    """
    استخراج gate_rule از decision_context.
    """
    context = result.get('decision_context', {})
    return context.get('gate_rule', {})

def extract_stars_basis(result: dict) -> dict:
    """
    استخراج stars_basis از نتیجه.
    """
    return result.get('stars_basis', {})

def build_decision_context(result: dict) -> dict:
    """
    ساخت decision_context استاندارد شامل limiting_reasons و gate_rule.
    """
    return {
        "opportunity_state": result.get("opportunity_state", "unknown"),
        "confidence_gate": result.get("confidence_gate", "unknown"),
        "decision_usable": result.get("decision_usable", False),
        "limiting_reasons": result.get("limiting_reasons", []),
        "gate_rule": extract_gate_rule(result)
    }

# ======================= Cleanup Helpers ========================
def _safe_str(v):
    """app19a_b (mode-plus crash fix b): safe string coercion.

    Reason: build_ai_analytical_plus_report referenced _safe_str
    (added by app18b) without its helper being defined in this module.
    This caused NameError on every Mode+ projection request.
    """
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return v
    return str(v)

def _clean_number(value):
    """گرد کردن اعداد اعشاری به دو رقم اعشار برای نمایش تمیز."""
    if isinstance(value, float):
        return round(value, 2)
    return value


def _clean_conviction_number(value):
    """S-2 FIX (P1-05): preserve conviction precision to distinguish
    adjacent decision thresholds (WEAK=0.40, CONDITIONAL=0.50 boundaries).
    The previous 2-digit rounding turned NO_VERDICT conviction 0.3999
    into 0.4, appearing inconsistent with gate='no_verdict'.

    Contract reference: DECISION_SEMANTICS.md PART E (projection precision).
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, float):
        return round(value, 4)
    return value

def _preserve_number(value):
    """app77: keep full float precision (for derived_metrics subtree).

    Unlike _clean_number, this does NOT round. Used by Mode A and Mode+
    projections so that derived_metrics values match the L1 source.
    NaN/Inf are normalized to None to keep JSON safe.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, float):
        import math as _m
        if not _m.isfinite(value):
            return None
        return value
    return value

def _safe_risk_score(score):
    """جلوگیری از null در risk_score و data_risk.score."""
    return score if score is not None else 0.0



def _apply_portfolio_trim(out):
    """Strip cohort-level and audit-only fields for portfolio mode.

    Removes fields identical across all symbols in the same session.
    AI consumers read these from session context (once).
    Returns (out, removed_fields_count).
    """
    if not isinstance(out, dict):
        return out, 0
    removed = 0

    # 1. runtime_manifest: keep identity, strip shared blocks
    rm = out.get("runtime_manifest")
    if isinstance(rm, dict):
        for k in ("modules", "module_roles", "runtime_evidence_summary",
                  "scoring_method_info", "contract_status_registry",
                  "version_contract"):
            if k in rm:
                rm.pop(k); removed += 1
        rm["_portfolio_trimmed"] = True

    # 2. metadata: strip cohort-level fields
    md = out.get("metadata")
    if isinstance(md, dict):
        for k in ("units", "_basis_divergence_note",
                  "canonical_field_authority", "ranking_validity"):
            if k in md:
                md.pop(k); removed += 1
        ci = md.get("comparison_integrity")
        if isinstance(ci, dict):
            for k in ("config_compatible", "model_version_compatible",
                      "threshold_version_compatible",
                      "weight_regime_compatible",
                      "source_period_compatible", "_note"):
                if k in ci:
                    ci.pop(k); removed += 1

    # 3. module_scores: strip _analysis_basis_note + trim drivers
    ms = out.get("module_scores")
    if isinstance(ms, dict):
        if "_analysis_basis_note" in ms:
            ms.pop("_analysis_basis_note"); removed += 1
        for mod, entry in ms.items():
            if not isinstance(entry, dict):
                continue
            drv = entry.get("drivers")
            if isinstance(drv, list):
                trimmed = []
                for d in drv:
                    if isinstance(d, dict):
                        trimmed.append({
                            "id": d.get("id"),
                            "impact": d.get("impact"),
                        })
                entry["drivers"] = trimmed
                removed += 1

    # 4. peer_context: strip medians/means/std
    pc = out.get("peer_context")
    if isinstance(pc, dict):
        ov = pc.get("overall")
        if isinstance(ov, dict):
            for k in ("median", "mean", "std", "rank_scope_note"):
                if k in ov:
                    ov.pop(k); removed += 1
        for mod, entry in (pc.get("by_module") or {}).items():
            if isinstance(entry, dict):
                for k in ("median",):
                    if k in entry:
                        entry.pop(k); removed += 1
        sec = pc.get("sector")
        if isinstance(sec, dict):
            so = sec.get("overall")
            if isinstance(so, dict):
                for k in ("median", "mean", "std"):
                    if k in so:
                        so.pop(k); removed += 1
            for mod, entry in (sec.get("by_module") or {}).items():
                if isinstance(entry, dict):
                    for k in ("median", "range", "compressed"):
                        if k in entry:
                            entry.pop(k); removed += 1

    # 5. headline: strip documentation _notes
    hl = out.get("headline")
    if isinstance(hl, dict):
        for k in ("analytical_score_note", "analytical_vs_final_gap_note",
                  "confidence_metrics_note", "selection_rank_trust_note"):
            if k in hl:
                hl.pop(k); removed += 1
        # compact decision_overrides
        do = hl.get("decision_overrides")
        if isinstance(do, list):
            trimmed = []
            for ov in do:
                if isinstance(ov, dict):
                    trimmed.append({
                        "rule": ov.get("rule"),
                        "effect": ov.get("effect"),
                        "from": ov.get("from_recommendation"),
                        "to": ov.get("to_recommendation"),
                    })
            hl["decision_overrides"] = trimmed
            removed += 1

    # 6. real_economics: strip duplicates (canonical in derived_metrics)
    re_ = out.get("real_economics")
    if isinstance(re_, dict):
        for k in ("roe_real", "real_roa", "real_revenue_growth_3m",
                  "real_revenue_growth_9m"):
            if k in re_:
                re_.pop(k); removed += 1
        re_["_canonical_source"] = "derived_metrics"
        removed += 1

    # 7. key_metrics: strip audit-only raw series
    km = out.get("key_metrics")
    if isinstance(km, dict):
        for k in list(km.keys()):
            if (k.startswith("prod_growth_") or
                k.startswith("sales_vol_growth_") or
                k.startswith("rev_growth_")):
                km.pop(k); removed += 1

    # app21d_priority1_applied
    # -- Additional strips (Phase 1: pure duplicates only) --
    # 1. runtime_manifest.modules (50-module dict, identical per session)
    _rm_p1 = out.get("runtime_manifest")
    if isinstance(_rm_p1, dict) and "modules" in _rm_p1:
        _rm_p1.pop("modules")
        removed += 1

    # 2. comparison_essentials — 100% duplicate projection
    if "comparison_essentials" in out:
        out.pop("comparison_essentials")
        removed += 1

    # 3+4. decision_context.hierarchical_layers + limiting_reasons (duplicates)
    _dc_p1 = out.get("decision_context")
    if isinstance(_dc_p1, dict):
        if "hierarchical_layers" in _dc_p1:
            _dc_p1.pop("hierarchical_layers")
            removed += 1
        if "limiting_reasons" in _dc_p1:
            _dc_p1.pop("limiting_reasons")
            removed += 1

    # 5. key_signals: drop type=opportunity (100% duplicate of positive)
    _ks_p1 = out.get("key_signals")
    if isinstance(_ks_p1, list):
        _filtered_p1 = [
            s for s in _ks_p1
            if isinstance(s, dict) and s.get("type") != "opportunity"
        ]
        if len(_filtered_p1) != len(_ks_p1):
            out["key_signals"] = _filtered_p1
            removed += (len(_ks_p1) - len(_filtered_p1))

    # 6. star_cap_reason: keep only first (rest are redundant)
    _hl_p1 = out.get("headline")
    if isinstance(_hl_p1, dict):
        _scr_p1 = _hl_p1.get("star_cap_reason")
        if isinstance(_scr_p1, list) and len(_scr_p1) > 1:
            _hl_p1["star_cap_reason"] = _scr_p1[:1]
            removed += (len(_scr_p1) - 1)

    out["_portfolio_trimmed"] = True
    out["_portfolio_removed_fields_count"] = removed
    return out, removed


# R-10: _apply_portfolio_strip and _PORTFOLIO_STRIP_KEYS removed.
# The portfolio-strip feature was disabled by app16 (user request), and
# the helper had no call sites. Kept as a comment for audit traceability.
# ======================= AI-Friendly Report Builder ========================
# ⚠️ PATCH-31 (Projection v2.2): DEPRECATED.
# Prefer build_ai_intelligence_report() at the end of this file.
# This function is kept for backward compatibility.
def build_ai_friendly_report(result: dict) -> dict:
    """گزارش کامل و سازگار با ساختار بک‌اند برای مصرف AI."""
    if not isinstance(result, dict):
        return {"error": "Invalid report structure", "raw": str(result)}
    if result.get('error'):
        return {
            "metadata": result.get('metadata', {"symbol": result.get('symbol', 'Unknown')}),
            "error": result.get('message', ''),
            "traceback": result.get('traceback', '')
        }

    meta = result.get('metadata', {})
    if not isinstance(meta, dict):
        meta = {"symbol": result.get('symbol', 'Unknown')}
    else:
        meta = meta.copy()
        meta.setdefault('provenance_missing', False)

    input_data = result.get('input_data', {})
    data_pipeline_result = result.get('data_pipeline', {})
    normalized = data_pipeline_result.get('normalized', {})
    data_pipeline = {
        "input": input_data,
        "normalized": {
            "warnings": normalized.get('warnings', []) if isinstance(normalized, dict) else [],
            "lineage": normalized.get('lineage', {}) if isinstance(normalized, dict) else {},
            "anomaly_details": normalized.get('anomaly_details', []) if isinstance(normalized, dict) else []
        }
    }

    derived = result.get('derived_metrics', {})

    mod_scores = result.get('module_scores', {})
    ms = {}
    for mod in ['profitability', 'growth', 'valuation', 'financial_health', 'momentum']:
        mod_data = mod_scores.get(mod, {})
        if isinstance(mod_data, dict):
            score = mod_data.get('score')
            raw_score = mod_data.get('raw_score')
            coverage = mod_data.get('coverage')
            drivers = mod_data.get('drivers', [])
            diagnostic = mod_data.get('diagnostic', {})
        else:
            score = None
            raw_score = None
            coverage = None
            drivers = []
            diagnostic = {}

        # P0-3: استخراج calculation traces (از component_details یا details)
        calculation_traces = {}
        if isinstance(mod_data, dict):
            # اول component_details (مثل Growth)، بعد details (مثل بقیه)
            for source_key in ('component_details', 'details'):
                source_dict = mod_data.get(source_key) or {}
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
                    calc = comp_data.get('calculation')
                    if calc is not None:
                        entry['calculation'] = calc
                    sub_calcs = comp_data.get('sub_calculations')
                    if sub_calcs:
                        entry['sub_calculations'] = sub_calcs
                    if entry:
                        calculation_traces[comp_name] = entry

        ms[mod] = {
            "score": _clean_number(score) if isinstance(score, (int, float)) else None,
            "raw_score": _clean_number(raw_score),
            "coverage": _clean_number(coverage),
            "drivers": drivers,
            "diagnostic": diagnostic,
            "calculation_traces": calculation_traces if calculation_traces else None,
        }

    evidence_score = _clean_number(result.get('evidence_score'))
    policy_modifiers = result.get('policy_modifiers', {})
    dynamic_weights = result.get('dynamic_weights', {})

    interaction_result = result.get('interaction', {})
    interaction = {
        "interaction_score": _clean_number(interaction_result.get('interaction_score')),
        "harmony_index": _clean_number(interaction_result.get('harmony_index')),
        "cross_penalties": interaction_result.get('cross_penalties', []),
        "causal_chains": interaction_result.get('causal_chains', []),
        "affects_score": interaction_result.get('affects_score', False),
        "role": interaction_result.get('role', "explanation_only"),
        "interaction_missing": interaction_result.get('interaction_missing', False),
    }

    flags = result.get('flags', [])

    conf = result.get('confidence', {})
    confidence_data = {
        "confidence_score": _clean_number(conf.get('confidence_score')),
        "confidence_breakdown": conf.get('confidence_breakdown', {}),
        "conviction": _clean_number(conf.get('conviction')),
        "stability": _clean_number(conf.get('stability')),
        "data_trust": _clean_number(conf.get('data_trust')),
    } if isinstance(conf, dict) else {}

    risk_payload = extract_risk_payload(result)
    risk = result.get('risk', {})
    risk_data = {
        "absolute_risk": _clean_number(risk.get('absolute_risk')),
        "risk_level": risk.get('risk_level'),
        "risk_details": risk_payload,
        "risk_components": risk_payload.get('risk_components', {}),
        "fundamental_risk": risk_payload.get('fundamental', {}),
        "data_risk": risk_payload.get('data', {}),
        "combined_risk": risk_payload.get('combined', {}),
    } if isinstance(risk, dict) else {
        "absolute_risk": None,
        "risk_level": None,
        "risk_details": risk_payload,
        "risk_components": risk_payload.get('risk_components', {}),
        "fundamental_risk": risk_payload.get('fundamental', {}),
        "data_risk": risk_payload.get('data', {}),
        "combined_risk": risk_payload.get('combined', {}),
    }

    cls = result.get('classification', {})
    classification = {
        "label": cls.get('label') if isinstance(cls, dict) else None,
        "membership": _clean_number(cls.get('membership')) if isinstance(cls, dict) else None,
        "memberships": cls.get('memberships', {}) if isinstance(cls, dict) else {},
        "conflicts": cls.get('conflicts', []) if isinstance(cls, dict) else [],
        "classification_basis": cls.get('classification_basis') if isinstance(cls, dict) else None,
    } if isinstance(cls, dict) else {}

    constraints = result.get('constraints')
    if not isinstance(constraints, dict):
        raise ValueError("P1: constraints missing from canonical result")

    sp = result.get('score_pipeline', {})
    final_score = _canonical_score(result)
    final_score_canonical = final_score

    final_dec = result.get('final_decision', {}) or {}
    stars_count, stars_display = _canonical_stars(final_dec)
    canonical_recommendation = final_dec.get('canonical_recommendation')
    display_recommendation = final_dec.get('display_recommendation', final_dec.get('recommendation'))
    if display_recommendation == "" or display_recommendation is None:
        display_recommendation = None
    recommendation_source = final_dec.get('recommendation_source', 'decision_engine')
    decision_grade = _canonical_decision_grade(final_dec)

    final_decision = {
        "final_score": _clean_number(final_score),
        "final_score_canonical": _clean_number(final_score_canonical),
        "canonical_recommendation": canonical_recommendation,
        "display_recommendation": display_recommendation,
        "recommendation": display_recommendation,
        "recommendation_source": recommendation_source,
        "decision_grade": decision_grade,
        "stars_display": stars_display,
        "stars_count": stars_count,
        "blocked_reasons": final_dec.get('blocked_reasons', []),
        "limiting_reasons": final_dec.get('limiting_reasons', []),
    }

    diagnostics = result.get('diagnostics', {})
    full_trace = result.get('full_trace', [])
    causal_audit = result.get('causal_audit', {})
    factor_audit = result.get('factor_double_counting_audit', {})
    narrative = result.get('narrative', {})
    breadth = result.get('breadth', {})
    opportunity_state = result.get('opportunity_state', {})
    decision_state = result.get('decision_state', {})

    report = {
        "metadata": meta,
        "input_data": input_data,
        "data_pipeline": data_pipeline,
        "derived_metrics": derived,
        "module_scores": ms,
        "evidence_score": _clean_number(evidence_score),
        "policy_modifiers": policy_modifiers,
        "dynamic_weights": dynamic_weights,
        "interaction": interaction,
        "flags": flags,
        "confidence": confidence_data,
        "risk": risk_data,
        "risk_details": risk_payload,
        "gate_rule": extract_gate_rule(result),
        "stars_basis": extract_stars_basis(result),
        "effect_summary": result.get("effect_summary", {}),
        "runtime_evidence": result.get("runtime_evidence", []),
        "fallbacks": result.get("fallbacks", []),
        "classification": classification,
        "classification_status": CLASSIFICATION_STATUS,
        "constraints": constraints,
        "score_pipeline": sp,
        "final_score": _clean_number(final_score),
        "final_score_canonical": _clean_number(final_score_canonical),
        "final_decision": final_decision,
        "decision_context": build_decision_context(result),
        "decision_state": decision_state,
        "diagnostics": diagnostics,
        "full_trace": full_trace,
        "decision_trace": result.get('decision_trace', {}),
        "causal_audit": causal_audit,
        "factor_double_counting_audit": factor_audit,
        "narrative": narrative,
        "breadth": breadth,
        "opportunity_state": opportunity_state,
    }

    unit_contract = _get_unit_contract(result)
    if unit_contract is not None:
        report["unit_contract"] = unit_contract

    config_snapshot = _get_config_snapshot(result)
    report["config_snapshot"] = config_snapshot

    return make_serializable(report)

# ======================= Lean AI Report ========================
AI_METADATA_FIELDS = (
    "symbol", "analysis_date", "version", "annual_inflation", "provenance_missing",
)

def _build_lean_metadata(result: dict) -> dict:
    raw_meta = result.get("metadata", {})
    meta = {}
    for key in AI_METADATA_FIELDS:
        if key in raw_meta:
            meta[key] = raw_meta[key]
        elif key == "symbol":
            meta["symbol"] = result.get("symbol", "Unknown")
        elif key == "provenance_missing":
            meta["provenance_missing"] = False
    return meta

def _round_num(val):
    if val is None or isinstance(val, bool):
        return val
    try:
        f = float(val)
        if math.isfinite(f):
            return round(f, 2)
        return None
    except (TypeError, ValueError):
        return val

def _format_warnings(warnings_list):
    formatted = []
    for w in warnings_list:
        if isinstance(w, str):
            w_type = None
            try:
                w_type = WarningType(w)
            except ValueError:
                w_type = None
            if w_type and w_type in WARNING_METADATA:
                meta = WARNING_METADATA[w_type]
                formatted.append({
                    "type": w_type.value,
                    "severity": meta.get("severity", "UNKNOWN"),
                    "message": meta.get("message", w)
                })
            else:
                formatted.append({"type": w, "severity": "UNKNOWN", "message": w})
        elif isinstance(w, dict):
            formatted.append(w)
        else:
            formatted.append({"type": str(w), "severity": "UNKNOWN", "message": str(w)})
    return formatted

# ⚠️ PATCH-31 (Projection v2.2): DEPRECATED.
# Prefer build_ai_intelligence_report() at the end of this file.
# This function is kept for backward compatibility.
def build_ai_lean_report(result: dict) -> dict:
    """گزارش حداقلی برای مصرف‌های سریع AI."""
    if not isinstance(result, dict):
        return {"metadata": {"symbol": "Unknown"}, "error": "Invalid report structure"}
    if result.get("status") == "error" or result.get("error"):
        return _error_projection(result)

    sp = result.get("score_pipeline", {})
    final_score = _round_num(_canonical_score(result))

    fd = result.get("final_decision", {}) or {}
    stars_count, stars_display = _canonical_stars(fd)
    conf = result.get("confidence", {}) or {}
    risk_payload = extract_risk_payload(result)
    risk = result.get("risk", {}) or {}
    cls = result.get("classification", {}) or {}

    recommendation = fd.get("display_recommendation", fd.get("recommendation"))
    if recommendation == "" or recommendation is None:
        recommendation = None

    lean = {
        "metadata": _build_lean_metadata(result),
        "score_pipeline": {"final_score": _clean_number(final_score)},
        "final_score": _clean_number(final_score),
        "final_decision": {
            "final_score": _clean_number(fd.get("final_score")),
            "final_score_canonical": _clean_number(fd.get("final_score_canonical")),
            "canonical_recommendation": fd.get("canonical_recommendation"),
            "display_recommendation": recommendation,
            "recommendation": recommendation,
            "recommendation_source": fd.get("recommendation_source", "decision_engine"),
            "decision_grade": _canonical_decision_grade(fd),
            "stars_display": stars_display,
            "stars_count": stars_count,
        },
        "confidence": {
            "confidence_score": _clean_number(conf.get("confidence_score")),
            "confidence_breakdown": {
                "conviction": _clean_number(conf.get("confidence_breakdown", {}).get("conviction")),
                "stability": _clean_number(conf.get("confidence_breakdown", {}).get("stability")),
                "data_trust": _clean_number(conf.get("confidence_breakdown", {}).get("data_trust")),
            },
        },
        "decision_confidence": result.get("decision_confidence", {}),
        "risk": {
            "risk_level": risk.get("risk_level"),
            "absolute_risk": _clean_number(risk.get("absolute_risk")),
            "risk_modifier_effective": _clean_number(risk.get("risk_modifier_effective")),
            "risk_details": risk_payload,
            "fundamental_risk": risk_payload.get("fundamental", {}),
            "data_risk": risk_payload.get("data", {}),
            "combined_risk": risk_payload.get("combined", {}),
        },
        "risk_details": risk_payload,
        "gate_rule": extract_gate_rule(result),
        "stars_basis": extract_stars_basis(result),
        "effect_summary": result.get("effect_summary", {}),
        "runtime_evidence": result.get("runtime_evidence", []),
        "fallbacks": result.get("fallbacks", []),
        "classification": {
            "label": cls.get("label") if isinstance(cls, dict) else None,
            "membership": _clean_number(cls.get("membership")) if isinstance(cls, dict) else None,
            "conflicts": cls.get("conflicts", []) if isinstance(cls, dict) else [],
        },
        "classification_status": CLASSIFICATION_STATUS,
        "module_scores": {},
        "flags": [],
        "anomalies": [],
        "evidence_score": _clean_number(result.get("evidence_score")),
        "interaction": {},
        "narrative": {},
    }

    ms = result.get("module_scores", {}) or {}
    for mod in ["profitability", "growth", "valuation", "financial_health", "momentum"]:
        detail = ms.get(mod, {})
        if isinstance(detail, dict):
            lean["module_scores"][mod] = {
                "score": _clean_number(detail.get("score")),
                "raw_score": _clean_number(detail.get("raw_score")),
                "coverage": _clean_number(detail.get("coverage")),
                "drivers": detail.get("drivers", []),
            }

    for f in result.get("flags", []):
        if isinstance(f, dict):
            # ✅ GH-001: استفاده از impact_unit واقعی
            impact_unit = f.get("impact_unit")
            if impact_unit is None and f.get("impact") != 0:
                impact_unit = "percent"
            elif f.get("impact") == 0:
                impact_unit = None
            lean["flags"].append({
                "flag": f.get("flag"),
                "severity": f.get("severity"),
                "impact": _clean_number(f.get("impact")),
                "reason": f.get("reason"),
                "diagnostic_only": f.get("diagnostic_only", False),
                "impact_unit": impact_unit,
            })

    anomalies = result.get("anomalies", [])
    if isinstance(anomalies, list):
        for ad in anomalies:
            if isinstance(ad, dict):
                lean["anomalies"].append({
                    "field": ad.get("field"),
                    "severity": ad.get("severity"),
                    "action": ad.get("action"),
                    "normalized_value": _clean_number(ad.get("normalized_value")),
                })

    interaction = result.get("interaction", {})
    if isinstance(interaction, dict):
        harmony = interaction.get("harmony_index", interaction.get("interaction_score"))
        lean["interaction"] = {
            "harmony_index": _clean_number(harmony),
            "affects_score": interaction.get("affects_score", False),
            "role": interaction.get("role", "explanation_only"),
        }

    narrative = result.get("narrative", {})
    if isinstance(narrative, str):
        narrative = {"executive_summary": narrative}
    if not isinstance(narrative, dict):
        narrative = {}
    def _list(v):
        return v if isinstance(v, list) else []
    lean["narrative"] = {
        "executive_summary": narrative.get("executive_summary", ""),
        "key_risks": _list(narrative.get("key_risks")),
        "key_opportunities": _list(narrative.get("key_opportunities")),
        "watch_list": _list(narrative.get("watch_list")),
        "why_not": _list(narrative.get("why_not")),
        "strengths_text": _list(narrative.get("strengths_text")),
        "weaknesses_text": _list(narrative.get("weaknesses_text")),
        "classification_narrative": narrative.get("classification_narrative", ""),
        "strategic_outlook": narrative.get("strategic_outlook", ""),
    }

    unit_contract = _get_unit_contract(result)
    if unit_contract is not None:
        lean["unit_contract"] = unit_contract

    return make_serializable(lean)

# ======================= Analytical Report ========================
AI_ANALYTICAL_DERIVED_METRICS = (
    "roe_real", "canonical_cash_quality", "relative_pe", "payout_quality",
    "intrinsic_growth", "debt_pressure", "earnings_yield", "margin_quality",
    "growth_consistency", "growth_stability", "cash_conversion", "leverage_risk",
    "valuation_gap", "quality_index", "financial_strength",
    "fundamental_strength_composite", "inventory_health", "real_dividend_yield",
    "dividend_yield_nominal", "free_cash_flow_yield", "real_roa",
    "real_revenue_growth", "expectation_risk", "expectation_risk_level",
)

# ⚠️ PATCH-31 (Projection v2.2): DEPRECATED.
# Prefer build_ai_intelligence_report() at the end of this file.
# This function is kept for backward compatibility.
def build_ai_analytical_report(result: dict) -> dict:
    """گزارش تحلیلی با تمرکز بر مشتقات و ریسک‌ها."""
    lean = build_ai_lean_report(result)
    if lean.get("error"):
        return lean

    lean["input_data"] = result.get("input_data", {})

    data_pipeline = result.get("data_pipeline", {})
    if isinstance(data_pipeline, dict):
        normalized = data_pipeline.get("normalized", {})
        if isinstance(normalized, dict):
            lean["data_pipeline"] = {
                "normalized": {
                    "warnings": _format_warnings(normalized.get("warnings", [])),
                    "lineage": normalized.get("lineage", {}),
                    "anomaly_details": normalized.get("anomaly_details", []),
                }
            }

    derived = result.get("derived_metrics", {})
    if isinstance(derived, dict):
        selected = {}
        for key in AI_ANALYTICAL_DERIVED_METRICS:
            if key in derived:
                selected[key] = _clean_number(derived[key])
        lean["derived_metrics"] = selected

    risk_details = extract_risk_payload(result)
    if isinstance(risk_details, dict):
        risk_agg = risk_details.get("risk_aggregation", {})
        if isinstance(risk_agg, dict):
            summary = {}
            for comp in ("business_risk", "valuation_risk", "data_risk"):
                comp_data = risk_agg.get(comp, {})
                if isinstance(comp_data, dict):
                    summary[comp] = {
                        "score": _clean_number(comp_data.get("score")),
                        "level": comp_data.get("level"),
                        "weighted": _clean_number(comp_data.get("weighted")),
                    }
            lean["risk_summary"] = summary

    model_policy = result.get("model_policy", {})
    if isinstance(model_policy, dict):
        lean["model_policy"] = model_policy

    unit_contract = _get_unit_contract(result)
    if unit_contract is not None:
        lean["unit_contract"] = unit_contract

    return make_serializable(lean)

# ======================= Audit Report (AI-Optimized) ========================
# ⚠️ PATCH-31 (Projection v2.2): DEPRECATED.
# Prefer build_ai_intelligence_report() at the end of this file.
# This function is kept for backward compatibility.
# ======================= app27: Invariant Checks ========================
def _compute_invariant_checks(result_dict: dict) -> dict:
    """app27: Perform real invariant checks on the audit report dict.

    Each check returns:
      - passed: bool | None  (None means check could not run)
      - plus check-specific detail fields
      - error: str (only if check crashed)

    A check NEVER raises. If it cannot run, passed=None.
    """
    def _safe_float(v):
        try:
            f = float(v)
            if f == f and abs(f) != float('inf'):
                return f
        except (TypeError, ValueError):
            pass
        return None

    def _get_path(d, path):
        cur = d
        for p in path:
            if not isinstance(cur, dict):
                return None
            cur = cur.get(p)
        return cur

    checks = {}

    # 1. score_consistency_across_layers
    try:
        layers = {
            "final_decision.final_score": _get_path(result_dict, ["final_decision", "final_score"]),
            "final_decision.final_score_canonical": _get_path(result_dict, ["final_decision", "final_score_canonical"]),
            "decision_state.final_score": _get_path(result_dict, ["decision_state", "final_score"]),
            "score_pipeline.final_score": _get_path(result_dict, ["score_pipeline", "final_score"]),
            "score_pipeline.final_score_canonical": _get_path(result_dict, ["score_pipeline", "final_score_canonical"]),
            "top.final_score_canonical": _get_path(result_dict, ["final_score_canonical"]),
        }
        values = {k: _safe_float(v) for k, v in layers.items()}
        present = {k: v for k, v in values.items() if v is not None}
        if len(present) < 2:
            checks["score_consistency_across_layers"] = {
                "passed": None,
                "reason": "insufficient_layers_present",
                "layers_checked": len(present),
            }
        else:
            vals = list(present.values())
            spread = max(vals) - min(vals)
            checks["score_consistency_across_layers"] = {
                "passed": bool(spread <= 1e-6),
                "layers_checked": len(present),
                "spread": round(spread, 8),
            }
    except Exception as e:
        checks["score_consistency_across_layers"] = {
            "passed": None, "error": f"{type(e).__name__}: {e}"
        }

    # 2. stars_vs_cap
    try:
        stars = _get_path(result_dict, ["final_decision", "stars_count"])
        cap = _get_path(result_dict, ["constraints", "max_stars"])
        try:
            stars_i = int(stars) if stars is not None else None
        except (TypeError, ValueError):
            stars_i = None
        try:
            cap_i = int(cap) if cap is not None else None
        except (TypeError, ValueError):
            cap_i = None
        if stars_i is None or cap_i is None:
            checks["stars_vs_cap"] = {
                "passed": None, "reason": "missing_stars_or_cap",
                "stars": stars_i, "cap": cap_i,
            }
        else:
            checks["stars_vs_cap"] = {
                "passed": bool(stars_i <= cap_i),
                "stars": stars_i, "cap": cap_i,
            }
    except Exception as e:
        checks["stars_vs_cap"] = {"passed": None, "error": f"{type(e).__name__}: {e}"}

    # 3. trace_closure
    try:
        trace = _get_path(result_dict, ["full_trace"])
        final = _get_path(result_dict, ["final_decision", "final_score_canonical"])
        if not isinstance(trace, list) or len(trace) == 0:
            checks["trace_closure"] = {
                "passed": None, "reason": "empty_or_missing_full_trace"
            }
        else:
            last_after = _safe_float(trace[-1].get("after"))
            final_f = _safe_float(final)
            if last_after is None or final_f is None:
                checks["trace_closure"] = {
                    "passed": None, "reason": "missing_values",
                    "last_after": last_after, "final": final_f,
                }
            else:
                delta = abs(last_after - final_f)
                checks["trace_closure"] = {
                    "passed": bool(delta <= 1e-6),
                    "last_after": round(last_after, 6),
                    "final": round(final_f, 6),
                    "delta": round(delta, 8),
                }
    except Exception as e:
        checks["trace_closure"] = {"passed": None, "error": f"{type(e).__name__}: {e}"}

    # 4. reconstruction
    try:
        ra = _get_path(result_dict, ["reconstruction_audit"])
        if not isinstance(ra, dict):
            checks["reconstruction"] = {
                "passed": None, "reason": "no_reconstruction_audit"
            }
        else:
            checks["reconstruction"] = {
                "passed": bool(ra.get("reconstruction_passed", False)),
                "delta": _safe_float(ra.get("reconstruction_delta")),
            }
    except Exception as e:
        checks["reconstruction"] = {"passed": None, "error": f"{type(e).__name__}: {e}"}

    # 5. stars_vs_risk_cap
    try:
        stars = _get_path(result_dict, ["final_decision", "stars_count"])
        risk = _get_path(result_dict, ["risk_payload", "fundamental", "level"])
        if risk is None:
            risk = _get_path(result_dict, ["risk", "risk_level"])
        # R-18: canonical mapping from core_base
        from core_base import RISK_TO_STAR_CAP as risk_to_cap
        try:
            stars_i = int(stars) if stars is not None else None
        except (TypeError, ValueError):
            stars_i = None
        risk_key = str(risk).strip().lower() if risk is not None else None
        cap_from_risk = risk_to_cap.get(risk_key)
        if stars_i is None or cap_from_risk is None:
            checks["stars_vs_risk_cap"] = {
                "passed": None, "reason": "missing_stars_or_risk_level",
                "stars": stars_i, "risk_level": risk,
            }
        else:
            checks["stars_vs_risk_cap"] = {
                "passed": bool(stars_i <= cap_from_risk),
                "stars": stars_i,
                "risk_level": risk_key,
                "cap_from_risk": cap_from_risk,
            }
    except Exception as e:
        checks["stars_vs_risk_cap"] = {"passed": None, "error": f"{type(e).__name__}: {e}"}

    # F-GH4 (audit-2026-09-30): distinguish PASSED / FAILED / INCOMPLETE.
    # Prior logic filtered out None (inconclusive), so [True, True, None,...]
    # produced all_passed=True -- false confidence.
    has_any_false = any(c.get("passed") is False for c in checks.values())
    has_any_inconclusive = any(c.get("passed") is None for c in checks.values())

    if has_any_false:
        overall_status = "FAILED"
        all_passed_value = False
    elif has_any_inconclusive:
        overall_status = "INCOMPLETE"
        all_passed_value = False
    else:
        overall_status = "PASSED"
        all_passed_value = True

    summary = {
        "all_passed": all_passed_value,           # backward-compat boolean
        "overall_status": overall_status,         # canonical status (F-GH4)
        "total_checks": len(checks),
        "passed_count": sum(1 for c in checks.values() if c.get("passed") is True),
        "failed_count": sum(1 for c in checks.values() if c.get("passed") is False),
        "inconclusive_count": sum(1 for c in checks.values() if c.get("passed") is None),
    }

    return {"checks": checks, "summary": summary}

def build_ai_audit_report(result: dict, for_portfolio: bool = False) -> dict:
    """گزارش ممیزی کامل و فشرده برای هوش مصنوعی.

    app24: `for_portfolio=True` strips single-stock trend/audit keys.
    """
    if not isinstance(result, dict):
        return {"metadata": {"symbol": "Unknown"}, "error": "Invalid report structure"}
    if result.get("status") == "error" or result.get("error"):
        return _error_projection(result)

    metadata = _build_lean_metadata(result)
    final_score = _round_num(_canonical_score(result))

    config_snapshot = _get_config_snapshot(result)
    # PATCH-60a: config_context is execution-metadata only.
    # model_policy lives at top-level (single source).
    _meta_for_cfg = (result.get("metadata") or {}) if isinstance(result, dict) else {}
    config_context = {
        "analysis_version": metadata.get("version"),
        "config_version": config_snapshot.get("config_version"),
        "input_schema_version": config_snapshot.get("input_schema_version"),
        "config_hash": _meta_for_cfg.get("config_hash"),
        "input_hash": _meta_for_cfg.get("input_hash"),
    }

    factor_audit_raw = result.get("factor_double_counting_audit", {})
    factor_audit_compact = {}
    if isinstance(factor_audit_raw, dict):
        # app4_phase3: rebuild per-factor stats from general_observations
        # "factor" events (which carry complete per-event data) when the
        # canonical 'factors' dict has schema mismatch (event_count=0 but
        # events exist). Root cause: FIX-04 in orchestrator put raw
        # FactorEvent entries (channel/effect fields) into 'factors' while
        # projection reads channels_used/numeric_effects/event_count —
        # canonical schema — yielding all-empty projections.
        _re_gen = result.get("runtime_evidence") or {}
        _gen_obs = _re_gen.get("general_observations") or []
        _ev_by_factor = {}
        for _e in _gen_obs:
            if not isinstance(_e, dict):
                continue
            if _e.get("category") != "factor":
                continue
            _d = _e.get("details") or {}
            _fn = _d.get("factor_name")
            if _fn:
                _ev_by_factor.setdefault(_fn, []).append(_d)

        factors = factor_audit_raw.get("factors", {})
        compact_factors = {}
        double_counting_detected = False
        for factor_id, factor_info in factors.items():
            if not isinstance(factor_info, dict):
                continue
            # If canonical schema already populated, keep as-is.
            if factor_info.get("event_count") or factor_info.get("channels_used"):
                channels = factor_info.get("channels_used") or []
                numeric_effects = factor_info.get("numeric_effects") or {}
                diagnostic_effects = factor_info.get("diagnostic_effects") or {}
                event_count = factor_info.get("event_count") or 0
            else:
                # Rebuild from general_observations
                _evs = _ev_by_factor.get(factor_id) or []
                if _evs:
                    _chs = []
                    _num = {}
                    _diag = {}
                    for _ev in _evs:
                        _ch = _ev.get("channel") or "unknown"
                        if _ch not in _chs:
                            _chs.append(_ch)
                        _eff = _ev.get("effect")
                        _app = bool(_ev.get("applied"))
                        if _app and isinstance(_eff, (int, float)) and _eff != 0:
                            _num[_ch] = _eff
                        elif not _app:
                            _diag[_ch] = 0
                    channels = _chs
                    numeric_effects = _num
                    diagnostic_effects = _diag
                    event_count = len(_evs)
                else:
                    channels = []
                    numeric_effects = {}
                    diagnostic_effects = {}
                    event_count = 0
            compact_factors[factor_id] = {
                "channels_used": channels,
                "numeric_effects": numeric_effects,
                "diagnostic_effects": diagnostic_effects,
                "event_count": event_count,
            }
            if isinstance(numeric_effects, dict):
                nonzero_channels = [
                    ch for ch, val in numeric_effects.items()
                    if isinstance(val, (int, float)) and abs(val) > 0
                ]
                if len(nonzero_channels) > 1:
                    double_counting_detected = True
        _raw_total = factor_audit_raw.get("total_events", 0)
        _rebuilt_total = sum(
            (f.get("event_count") or 0) for f in compact_factors.values()
        )
        factor_audit_compact = {
            "double_counting_detected": double_counting_detected,
            "factors": compact_factors,
            "total_events": _rebuilt_total if _rebuilt_total > 0 else _raw_total,
            "summary": factor_audit_raw.get("summary", {}),
        }

    confidence = copy.deepcopy(result.get("confidence", {}))
    confidence_summary = None
    if isinstance(confidence, dict):
        conf_trace = confidence.get("confidence_trace", {})
        if isinstance(conf_trace, dict):
            conv_trace = conf_trace.get("conviction", {})
            stab_trace = conf_trace.get("stability", {})
            initial_confidence = conv_trace.get("initial_confidence")
            final_conviction = conv_trace.get("final_conviction")
            modifiers = conv_trace.get("modifiers", [])
            key_modifiers = {}
            for mod in modifiers:
                if isinstance(mod, dict):
                    key_modifiers[mod.get("type")] = {
                        "penalty": _clean_number(mod.get("penalty")),
                        "bonus": _clean_number(mod.get("bonus")),
                        "risk_level": mod.get("risk_level"),
                        "status": mod.get("status"),
                    }
            analysis_stability = stab_trace.get("analysis_stability")
            stability_factor = _clean_number(stab_trace.get("stability_factor"))
            adjusted_conviction = _clean_number(stab_trace.get("adjusted_conviction"))
            confidence_summary = {
                "initial_confidence": _clean_number(initial_confidence),
                "final_conviction_before_stability": _clean_number(final_conviction),
                "key_modifiers": key_modifiers,
                "analysis_stability": analysis_stability,
                "stability_factor": stability_factor,
                "final_conviction": adjusted_conviction if adjusted_conviction is not None else _clean_number(confidence.get("conviction")),
            }

        data_trust_trace = confidence.get("data_trust_trace", {})
        if isinstance(data_trust_trace, dict):
            validator = data_trust_trace.get("validator_report", {})
            quality = data_trust_trace.get("quality_report", {})
            warnings = validator.get("consistency_warnings", [])
            # P11.2-FIX: استخراج id از dict بدون stringify کردن کل آن
            # FIX-C (app4): dedupe while preserving order. Previously
            # _check_pair_consistency could emit the same warning type
            # multiple times (one per conflicting pair), producing
            # duplicate entries in major_warning_ids.
            _seen_mwi = set()
            major_warning_ids = []
            for w in warnings:
                if isinstance(w, dict):
                    wid = (
                        w.get("id")
                        or w.get("type")
                        or w.get("warning_id")
                        or w.get("rule")
                        or w.get("code")
                    )
                    if not wid:
                        # skip: dict بدون id معتبر — کلید ناشناخته می‌گذاریم
                        wid = "unknown_warning"
                else:
                    wid = str(w)
                if wid in _seen_mwi:
                    continue
                _seen_mwi.add(wid)
                major_warning_ids.append(wid)

            data_trust_summary = {
                "data_trust": _clean_number(confidence.get("confidence_breakdown", {}).get("data_trust")),
                "source_quality_report": {
                    "overall_quality": quality.get("overall_quality"),
                    "outlier_count": quality.get("outlier_count", 0),
                    "anomaly_count": len(quality.get("anomaly_details", [])) if isinstance(quality.get("anomaly_details"), list) else 0,
                    "completeness": _clean_number(quality.get("completeness_score")),
                    "consistency": _clean_number(quality.get("consistency_score")),
                    "reliability": _clean_number(quality.get("reliability_score")),
                },
                "validation_diagnostic": {
                    "completeness": validator.get("completeness"),
                    "freshness": validator.get("freshness"),
                    "data_consistency_score": _clean_number(validator.get("data_consistency_score")),
                    "format_quality": validator.get("format_quality"),
                    "outlier_score": _clean_number(validator.get("outlier_score")),
                    "business_risk_score": _clean_number(validator.get("business_risk_score")),
                    "module_confidence": validator.get("module_confidence", {}),
                    "consistency_warnings_count": len(warnings),
                    "major_warning_ids": major_warning_ids,
                }
            }
            confidence["data_trust_summary"] = data_trust_summary

        confidence.pop("confidence_trace", None)
        confidence.pop("data_trust_trace", None)
        if confidence_summary:
            confidence["confidence_summary"] = confidence_summary

    decision_confidence = copy.deepcopy(result.get("decision_confidence", {}))
    if isinstance(decision_confidence, dict):
        gate_trace = decision_confidence.get("decision_gate_trace", [])
        blocking_gates = []
        for gate in gate_trace:
            if isinstance(gate, dict) and gate.get("blocking"):
                blocking_gates.append(gate.get("gate_id"))
        decision_confidence["blocking_gates"] = blocking_gates
        decision_confidence.pop("decision_gate_trace", None)

    decision_trace = result.get("decision_trace", {})
    decision_trace_compact = None
    if isinstance(decision_trace, dict):
        cap_resolution = decision_trace.get("cap_resolution", {})
        decision_trace_compact = {
            "base_stars": decision_trace.get("base_stars"),
            "effective_score_for_stars": _clean_number(decision_trace.get("effective_score_for_stars")),
            "cap_candidates": cap_resolution.get("cap_candidates", {}),
            "resolved_cap": cap_resolution.get("resolved_cap"),
            "limiting_sources": cap_resolution.get("limiting_sources", []),
            "limiting_reasons": [],
            "constraint_applied": decision_trace.get("constraint_applied"),
            "final_stars": decision_trace.get("final_stars"),
            "recommendation_label": decision_trace.get("recommendation_label"),
        }
        limiting_factors = decision_trace.get("limiting_factors", {})
        if isinstance(limiting_factors, dict):
            decision_trace_compact["limiting_reasons"] = limiting_factors.get("limiting_reasons", [])

    risk_payload = extract_risk_payload(result)
    risk = copy.deepcopy(result.get("risk", {}))
    risk_floor_summary = None
    if isinstance(risk, dict):
        risk_details = risk_payload
        if isinstance(risk_details, dict):
            risk_agg = risk_details.get("risk_aggregation", {})
            if isinstance(risk_agg, dict):
                floor_events = risk_agg.get("floor_events", [])
                floor_inventory = risk_agg.get("floor_inventory", {})
                inventory_summary = {}
                for key, info in floor_inventory.items():
                    if isinstance(info, dict):
                        inventory_summary[key] = {
                            "triggered": info.get("triggered"),
                            "applied": info.get("applied"),
                            "threshold": _clean_number(info.get("threshold")),
                            "floor": _clean_number(info.get("floor")),
                        }
                risk_floor_summary = {
                    "floor_applied": risk_agg.get("floor_applied", False),
                    "events": floor_events if floor_events else [],
                    "inventory": inventory_summary,
                }

    data_pipeline = copy.deepcopy(result.get("data_pipeline", {}))
    if isinstance(data_pipeline, dict):
        normalized = data_pipeline.get("normalized", {})
        if isinstance(normalized, dict):
            # PATCH-49: keep lineage but AI-optimized
            raw_lin = normalized.pop("lineage", None)
            ai_lin = _ai_optimize_lineage(raw_lin) if raw_lin else {}
            normalized["lineage"] = ai_lin
            data_pipeline["normalized"] = normalized

    # app77: keep full precision for derived_metrics in Mode A
    _dm_raw = result.get("derived_metrics", {}) or {}
    if isinstance(_dm_raw, dict):
        derived_metrics = {
            k: _preserve_number(v)
            for k, v in _dm_raw.items()
            if k != "_trace"
        }
    else:
        derived_metrics = {}

    interaction = copy.deepcopy(result.get("interaction", {}))
    if isinstance(interaction, dict):
        interaction["execution_status"] = interaction.get("execution_status")
        if "execution_status" not in interaction:
            interaction["execution_status"] = None

    dynamic_weights = copy.deepcopy(result.get("dynamic_weights", {}))
    if not isinstance(dynamic_weights, dict):
        dynamic_weights = {}

    sp = result.get("score_pipeline", {})
    score_pipeline_lean = {}
    if isinstance(sp, dict):
        # app2_phase2: _SP_KEYS is DERIVED from Pipeline.CANONICAL_EFFECT_CHAIN
        # (single source of truth). Any stage added to the chain automatically
        # appears as "after_<stage>" in the whitelist. Any stage removed from
        # the chain disappears. Drift is detectable at the bottom.
        #
        # Non-stage keys kept because they are canonical metadata (not after_*):
        #   weighted_module_score, raw_evidence_score, base_evidence — base inputs
        #   raw_final_score, final_score, final_score_canonical — final outputs
        #   evidence_score_semantics, constraint_applied, effect_chain_order — flags
        try:
            from pipeline import Pipeline as _Pipe_
            _CHAIN_STAGES = tuple(
                _s for _s in _Pipe_.CANONICAL_EFFECT_CHAIN
                if _s not in ("module_scores", "recommendation")
            )
        except Exception:
            # Fallback: safe literal if import fails (e.g. during self-test).
            _CHAIN_STAGES = (
                "policy", "interaction", "flags", "missing_data",
                "risk", "growth_recovery", "opportunity_booster",
                "constraint", "finalize", "canonical_gate",
            )
        # app2b_phase2: legacy alias map. Pipeline emits
        # 'after_missing' (not 'after_missing_data') for the 'missing_data'
        # chain stage. This is a documented legacy exception, not drift.
        # Rule: default pattern is "after_<stage>"; overrides live here.
        _SP_KEY_ALIASES = {
            "missing_data": "after_missing",
        }
        _SP_KEYS = (
            # base evidence inputs
            "weighted_module_score",
            "raw_evidence_score",
            "base_evidence",
            # per-stage after_* (derived from chain + alias overrides)
        ) + tuple(
            _SP_KEY_ALIASES.get(_s, "after_" + _s)
            for _s in _CHAIN_STAGES
        ) + (
            # final scoring outputs
            "raw_final_score",
            "final_score",
            "final_score_canonical",
            # metadata flags
            "evidence_score_semantics",
            "constraint_applied",
            "effect_chain_order",
        )
        for key in _SP_KEYS:
            if key in sp:
                v = sp[key]
                # effect_chain_order is a list, keep as-is (not numeric)
                if key == "effect_chain_order":
                    score_pipeline_lean[key] = v
                elif key == "constraint_applied":
                    score_pipeline_lean[key] = bool(v)
                elif key == "evidence_score_semantics":
                    score_pipeline_lean[key] = v
                else:
                    score_pipeline_lean[key] = _clean_number(v)
        # app2_phase2: drift detection — surface silently-dropped source keys
        # and whitelist keys that no longer appear in source.
        _sp_src = set(sp.keys())
        _sp_wl = set(_SP_KEYS)
        _sp_missing_in_wl = sorted(_sp_src - _sp_wl)
        _sp_missing_in_src = sorted(_sp_wl - _sp_src)
        if _sp_missing_in_wl or _sp_missing_in_src:
            score_pipeline_lean["_drift"] = {
                "source_not_in_whitelist": _sp_missing_in_wl,
                "whitelist_not_in_source": _sp_missing_in_src,
                "source_key_count": len(_sp_src),
                "whitelist_key_count": len(_sp_wl),
                "chain_stages": list(_CHAIN_STAGES),
            }
            logger.warning(
                "Phase 2: score_pipeline drift — source keys not projected: %s; "
                "whitelist keys absent from source: %s",
                _sp_missing_in_wl, _sp_missing_in_src,
            )

    flag_audit = build_flag_audit(result)
    score_waterfall = build_score_waterfall(result)
    # FIX-#2b (app5): same decision_affecting correction as orchestrator.
    _flags_fix2b = result.get("flags") if isinstance(result, dict) else None
    if not isinstance(_flags_fix2b, list):
        _flags_fix2b = []
    _cap_reducing_fix2b = [
        _f for _f in _flags_fix2b
        if isinstance(_f, dict) and (
            _f.get("recommendation_cap", 5) < 5
            or (not _f.get("diagnostic_only", False) and _f.get("impact", 0) != 0)
        )
    ]
    if isinstance(flag_audit, dict) and isinstance(flag_audit.get("flag_counts"), dict):
        flag_audit["flag_counts"]["decision_affecting"] = len(_cap_reducing_fix2b)

    fd = result.get("final_decision", {}) or {}
    recommendation = fd.get("display_recommendation", fd.get("recommendation"))
    if recommendation == "" or recommendation is None:
        recommendation = None
    classification = result.get("classification", {})
    classification_label = classification.get("label") if isinstance(classification, dict) else None

    report = {
        "metadata": metadata,
        "config_context": config_context,
        "input_data": result.get("input_data", {}),
        "data_pipeline": data_pipeline,
        # PATCH-45: propagate data_quality (PATCH-29) to Mode A top-level
        "data_quality": {
            "period_alignment_warnings_count": (result.get("data_quality") or {}).get("period_alignment_warnings_count"),
        },
        "derived_metrics": derived_metrics,
        "module_scores": result.get("module_scores", {}),
        "evidence_score": _clean_number(result.get("evidence_score")),
        "policy_modifiers": result.get("policy_modifiers", {}),
        "dynamic_weights": dynamic_weights,
        "interaction": interaction,
        "flags": result.get("flags", []),
        "flag_counts": flag_audit["flag_counts"],
        "active_flags": flag_audit["active_flags"],
        "flag_inventory": flag_audit["flag_inventory"],
        "risk": risk,
        "risk_details": risk_payload,
        "risk_floor_summary": risk_floor_summary,
        # PATCH-43: propagate L1 observability fields
        "decision_impact_summary": result.get("decision_impact_summary", {}),
        "score_snapshot": result.get("score_snapshot", {}),
        "rank_context": result.get("rank_context", {}),
        "comparable_score_context": result.get("comparable_score_context", {}),
        "gate_rule": extract_gate_rule(result),
        "stars_basis": extract_stars_basis(result),
        "effect_summary": result.get("effect_summary", {}),
        "runtime_evidence": result.get("runtime_evidence", []),
        "fallbacks": result.get("fallbacks", []),
        "classification": classification,
        "classification_status": CLASSIFICATION_STATUS,
        "confidence": confidence,
        "decision_confidence": decision_confidence,
        "decision_trace_compact": decision_trace_compact,
        "decision_state": result.get("decision_state", {}),
        "final_decision": {
            "final_score": _clean_number(fd.get("final_score")),
            "final_score_canonical": _clean_number(fd.get("final_score_canonical")),
            "canonical_recommendation": fd.get("canonical_recommendation"),
            "display_recommendation": recommendation,
            "recommendation": recommendation,
            "recommendation_source": fd.get("recommendation_source", "decision_engine"),
            "decision_grade": _canonical_decision_grade(fd),
            "stars_display": _canonical_stars(fd)[1],
            "stars_count": _canonical_stars(fd)[0],
            "blocked_reasons": fd.get("blocked_reasons", []),
            "limiting_reasons": fd.get("limiting_reasons", []),
            "semantic_domains": fd.get("semantic_domains", {}),  # PATCH-39
        },
        "score_pipeline": score_pipeline_lean,
        "score_waterfall": score_waterfall,
        "factor_double_counting_audit": factor_audit_compact,
        "constraints": result.get("constraints", {}),
        "opportunity_state": result.get("opportunity_state", {}),
        "breadth": result.get("breadth", {}),
        "narrative": result.get("narrative", {}),
        "model_policy": result.get("model_policy", {}),
        "runtime_manifest": result.get("runtime_manifest", {}),  # PATCH-43
        # Patch 3 v2: expose pipeline-produced audit fields
        "score_trail": result.get("score_trail", []) or [],
        "raw_module_scores": result.get("raw_module_scores", {}) or {},
        "raw_module_scores_meta": result.get("raw_module_scores_meta", {}) or {},
        "input_fate": result.get("input_fate", {}) or {},
        "eligibility_trace": result.get("eligibility_trace", []) or [],
        "config_snapshot": result.get("config_snapshot", {}) or {},
    }

    # ===== Phase G10: forward governance keys (Mode A) =====
    if isinstance(result.get("data_sufficiency"), dict):
        report["data_sufficiency"] = result["data_sufficiency"]
        report["data_sufficiency_gate"] = result["data_sufficiency_gate"]
    if isinstance(result.get("proof_chain"), dict):
        report["proof_chain"] = result["proof_chain"]
    # ===== end Phase G10 =====

    unit_contract = _get_unit_contract(result)
    if unit_contract is not None:
        report["unit_contract"] = unit_contract
    _unit_details = _get_unit_contract_details(result)
    if _unit_details is not None:
        report["unit_contract_details"] = _unit_details

    # A-06 FIX (Phase 1): explicit status for disabled subsystems.
    # An empty {} is indistinguishable from "active but no output".
    _ST_A = result.get("score_attribution") if isinstance(result, dict) else None
    if isinstance(_ST_A, dict) and _ST_A:
        report["score_attribution"] = _ST_A
    else:
        report["score_attribution"] = {
            "status": "disabled",
            "reason": "score_attribution subsystem removed from active pipeline",
        }
    _ST_T = result.get("score_trend") if isinstance(result, dict) else None
    if isinstance(_ST_T, dict) and _ST_T:
        report["score_trend"] = _ST_T
    else:
        report["score_trend"] = {
            "status": "disabled",
            "reason": "score_trend subsystem removed from active pipeline",
        }

    # PATCH-51b: ensure risk.level (canonical) present in A
    _r = report.get("risk")
    if isinstance(_r, dict) and _r.get("level") is None:
        _r["level"] = _machine_risk_level(_r.get("risk_level"))

    # PATCH-49b: add canonical aliases for Mode A
    # 1) derived_metric_trace: read from result._derived._trace or
    #    result.derived_metrics_trace
    if "derived_metric_trace" not in report:
        trace = None
        # Try result dict first
        if isinstance(result, dict):
            trace = result.get("derived_metrics_trace")
        # Fallback to internal _derived
        if trace is None:
            try:
                dm = result.get("derived_metrics") or {}
                if isinstance(dm, dict):
                    trace = dm.get("_trace")
            except Exception:
                pass
        report["derived_metric_trace"] = trace if isinstance(trace, dict) else {}
    # PATCH-52: effect_ledger from runtime_evidence (canonical source)
    report["effect_ledger"] = _build_effect_ledger(result)

    # ===== PATCH-59: AI-facing meta enrichments =====

    # P1-1a: config_reference جایگزین config_snapshot_full
    # Full config هنوز در L1 (result['config_snapshot']) باقی است.
    _cs = result.get("config_snapshot") if isinstance(result, dict) else None
    if isinstance(_cs, dict) and _cs:
        # PATCH-A6: prefer canonical hash from metadata (single source of truth).
        # Fallback recomputation uses SHA256 (aligned with pipeline).
        _canonical_hash = _meta_for_cfg.get("config_hash")
        if _canonical_hash:
            _hash = _canonical_hash
            _hash_source = "metadata.config_hash"
        else:
            try:
                import hashlib as _hl
                import json as _js
                from core_base import make_serializable as _mserial
                _hash = _hl.sha256(
                    _js.dumps(_mserial(_cs), sort_keys=True, ensure_ascii=False).encode("utf-8")
                ).hexdigest()[:16]
                _hash_source = "recomputed_fallback_sha256"
            except Exception:
                _hash = "unavailable"
                _hash_source = "unavailable"
        report["config_reference"] = {
            "version": _cs.get("config_version"),
            "hash": _hash,
            "schema": _cs.get("input_schema_version"),
            "external_artifact_id": f"config_{_hash}",
            "note": "Full config available in L1: result['config_snapshot']",
            "source": _hash_source,  # PATCH-A6
        }
        report["config_snapshot_full_available"] = True
    else:
        report["config_reference"] = {
            "version": None,
            "hash": None,
            "schema": None,
            "external_artifact_id": None,
        }
        report["config_snapshot_full_available"] = False

    # 2) threshold_registry_snapshot
    _add_threshold_registry_snapshot(report, result)

    # 2b) threshold_effects (triggered-only) - PATCH-66b-2
    _add_threshold_effects(report, result)

    # 3) weight_profile_resolution
    _add_weight_profile_resolution(report, result)

    # 4) full_trace (from result canonical)
    if isinstance(result, dict):
        _ft = result.get("full_trace")
        if isinstance(_ft, list) and _ft:
            report["full_trace"] = _ft
            report["full_trace_length"] = len(_ft)

    # 5) effect_contracts
    _add_effect_contracts(report, result)

    # ===== PATCH-60a: canonical additions =====

    # 6) real_economics (top-level, from canonical)
    _dm = (result.get("derived_metrics") or {}) if isinstance(result, dict) else {}
    # ===== P0-3: calculation propagation + reconstruction + final_score_path =====
    if isinstance(result, dict):
        _ra = result.get('reconstruction_audit')
        if isinstance(_ra, dict) and _ra:
            report['reconstruction_audit'] = _ra
    report['final_score_path'] = _build_final_score_path(result)

    # APP67: surface 'selection' (Phase 2-F) in Mode A.
    # Populated by orchestrator.analyze_portfolio_with_peer (app66).
    # None when called outside a portfolio context.
    report["selection"] = result.get("selection", None)

    report["real_economics"] = {
        "roe_real": _clean_number(_dm.get("roe_real")),
        "real_roa": _clean_number(_dm.get("real_roa")),
        "real_revenue_growth_3m": _clean_number(_dm.get("real_revenue_growth_3m")),
        "real_revenue_growth_9m": _clean_number(_dm.get("real_revenue_growth_9m")),
        "real_dividend_yield": _clean_number(_dm.get("real_dividend_yield")),
        "real_discount_rate": _clean_number(_dm.get("real_discount_rate")),
        "inflation_regime": (report.get("model_policy") or {}).get("inflation_regime"),
    }

    # 7) flags_ownership annotation (semantic clarity)
    report["flags_ownership"] = {
        "note": "The following four keys form ONE semantic domain (flags).",
        "keys": ["flags", "active_flags", "flag_counts", "flag_inventory"],
        "schema_unchanged": True,
    }

    # P1-1c: compact threshold_observations (فقط در Mode A)
    if isinstance(report.get("runtime_evidence"), dict):
        _to = report["runtime_evidence"].get("threshold_observations")
        if isinstance(_to, list):
            report["runtime_evidence"]["threshold_observations"] = _compact_threshold_observations(_to)

    # P1-1d: compact derived_metric_trace
    if isinstance(report.get("derived_metric_trace"), dict):
        report["derived_metric_trace"] = _compact_derived_metric_trace(report["derived_metric_trace"])

    # P1-1f: compact lineage + حذف input تکراری
    if isinstance(report.get("data_pipeline"), dict):
        _dp = report["data_pipeline"]
        # حذف input (کپی از input_data)
        if "input" in _dp:
            _dp.pop("input", None)
        # compact normalized.lineage
        if isinstance(_dp.get("normalized"), dict):
            _norm = _dp["normalized"]
            if isinstance(_norm.get("lineage"), dict):
                _norm["lineage"] = _compact_lineage(_norm["lineage"])

    # P1-1g: compact effect_observations
    if isinstance(report.get("runtime_evidence"), dict):
        _eo = report["runtime_evidence"].get("effect_observations")
        if isinstance(_eo, list):
            report["runtime_evidence"]["effect_observations"] = _compact_effect_observations(_eo)

        # P1-1k: compact summary
        _sm = report["runtime_evidence"].get("summary")
        if isinstance(_sm, dict):
            report["runtime_evidence"]["summary"] = _compact_evidence_summary(_sm)

    # P1-1k: compact effect_ledger
    if isinstance(report.get("effect_ledger"), dict):
        report["effect_ledger"] = _compact_effect_ledger(report["effect_ledger"])

    # app16: portfolio strip disabled per user request (2026-09-24).
    # Portfolio-context A output now matches single-stock A output.
    # All 5 fields preserved: reconstruction_audit, final_score_path,
    # score_trend, score_attribution, invariant_checks.
    # The `for_portfolio` parameter is kept for API compatibility
    # with gui_display.py but is now a no-op.

    # app27: invariant_checks (always computed)
    try:
        report["invariant_checks"] = _compute_invariant_checks(report)
    except Exception as _e:
        report["invariant_checks"] = {
            "checks": {},
            "summary": {"all_passed": None, "error": f"{type(_e).__name__}: {_e}"},
        }

    # F.6b: propagate decision_attribution from result to report.
    # reason: output_contract requires decision_attribution as a
    # required Mode A key, but build_ai_audit_report historically
    # did not expose it. See DECISION_SEMANTICS.md PART A.1.
    if isinstance(result, dict) and "decision_attribution" in result:
        report["decision_attribution"] = result["decision_attribution"]
    else:
        # Safe fallback: explicit empty shape (never None).
        report["decision_attribution"] = {}
    # app9_phase5c (A-17): group decision_changed_by by rule so that
    # duplicate entries from different subsystems (e.g.
    # RecommendationEngine + smart_rule_trace for cash_quality_high_risk)
    # are visible as ONE logical constraint with multiple sources.
    # Mirrors decision_state.decision_constraints_by_rule (app6/A-13).
    _da9 = report.get("decision_attribution")
    if isinstance(_da9, dict):
        _flat9 = _da9.get("decision_changed_by") or []
        if isinstance(_flat9, list) and _flat9:
            _by_rule9 = {}
            for _c9 in _flat9:
                if not isinstance(_c9, dict):
                    continue
                _r9 = _c9.get("rule") or "unknown"
                _e9 = _by_rule9.setdefault(_r9, {
                    "sources": [],
                    "count": 0,
                    "cap": None,
                    "details": [],
                    "effect": _c9.get("effect"),
                })
                _src9 = _c9.get("source") or "unknown"
                if _src9 not in _e9["sources"]:
                    _e9["sources"].append(_src9)
                _e9["count"] += 1
                if _c9.get("cap") is not None:
                    _e9["cap"] = _c9["cap"]
                _det9 = _c9.get("detail")
                if isinstance(_det9, str) and _det9 not in _e9["details"]:
                    _e9["details"].append(_det9)
            _da9["decision_changed_by_grouped"] = _by_rule9
    # app9_phase5c (A-17): group decision_changed_by by rule so that
    # duplicate entries from different subsystems (e.g.
    # RecommendationEngine + smart_rule_trace for cash_quality_high_risk)
    # are visible as ONE logical constraint with multiple sources.
    # Mirrors decision_state.decision_constraints_by_rule (app6/A-13).
    _da9 = report.get("decision_attribution")
    if isinstance(_da9, dict):
        _flat9 = _da9.get("decision_changed_by") or []
        if isinstance(_flat9, list) and _flat9:
            _by_rule9 = {}
            for _c9 in _flat9:
                if not isinstance(_c9, dict):
                    continue
                _r9 = _c9.get("rule") or "unknown"
                _e9 = _by_rule9.setdefault(_r9, {
                    "sources": [],
                    "count": 0,
                    "cap": None,
                    "details": [],
                    "effect": _c9.get("effect"),
                })
                _src9 = _c9.get("source") or "unknown"
                if _src9 not in _e9["sources"]:
                    _e9["sources"].append(_src9)
                _e9["count"] += 1
                if _c9.get("cap") is not None:
                    _e9["cap"] = _c9["cap"]
                _det9 = _c9.get("detail")
                if isinstance(_det9, str) and _det9 not in _e9["details"]:
                    _e9["details"].append(_det9)
            _da9["decision_changed_by_grouped"] = _by_rule9
    # F.6b: alias risk_details -> risk_payload (required key).
    # In pipeline, the canonical key is risk_payload. In Mode A,
    # gui_helpers named it risk_details. Contract requires risk_payload.
    if "risk_payload" not in report:
        report["risk_payload"] = report.get("risk_details", {}) or {}

    # app13: F.6b validation deferred to END of function
    # (so it runs AFTER trend/rank/... are attached → present_optional accurate)

    # A-01 FIX: propagate decision_context to Mode A.
    # output_contract.MODE_A_KEYS requires this key (P2-07).
    # orchestrator._result_to_dict emits it on `result`; this
    # projection ensures Mode A also carries it. Fallback is a
    # canonical empty dict (never None) so consumers can
    # safely index .get(...) without guards.
    if "decision_context" not in report:
        # Support both dict (L1 result) and dataclass (AnalysisResult).
        _dc_source = None
        if isinstance(result, dict) and "decision_context" in result:
            _dc_source = result["decision_context"]
        elif hasattr(result, "decision_context"):
            _dc_source = getattr(result, "decision_context", None)

        if _dc_source is not None:
            report["decision_context"] = _dc_source
        else:
            report["decision_context"] = {
                "opportunity_state": {},
                "confidence_gate": "unknown",
                "decision_usable": False,
                "limiting_reasons": [],
                "gate_rule": {},
                "data_risk_gate_policy": "unknown",
                "data_risk_gate_applied": False,
                "data_risk_warning": None,
                "hierarchical_layers": {},
                "_fallback": "decision_context_missing_on_result",
            }

    # Phase 8 app58: propagate trend to Mode A (forward-compatible)
    report["trend"] = result.get("trend", {}) if isinstance(result, dict) else {}
    # Phase 8 app61: propagate trend_audit (raw per-period series) to Mode A
    report["trend_audit"] = result.get("trend_audit", {}) if isinstance(result, dict) else {}
    # Phase 9 app65: propagate rank_trajectory (cross-symbol rank over time)
    report["rank_trajectory"] = result.get("rank_trajectory", {}) if isinstance(result, dict) else {}
    # Phase A6 (app109): propagate sector_rank_trajectory to Mode A
    report["sector_rank_trajectory"] = result.get("sector_rank_trajectory", {}) if isinstance(result, dict) else {}
    # Phase 10 app70: propagate decision_features (F-1..F-12) to Mode A
    report["decision_features"] = result.get("decision_features", {}) if isinstance(result, dict) else {}
    # Phase 12 app78b: propagate decision state machine (renamed)
    report["decision_state_machine"] = result.get("decision_state_machine", {}) if isinstance(result, dict) else {}
    # A-01..A-04 FIX (Phase 1): propagate canonical blocks from result.
    # Never emit a silent empty default: prefer source dict; else not_computed.
    _AUDIT_PROPAGATE = (
        "score_reconciliation",
        "peer_diagnostic",
        "config_hash_drift",
        "decision_agreement",
    )
    for _k in _AUDIT_PROPAGATE:
        _v = result.get(_k) if isinstance(result, dict) else None
        if _v is not None:
            report[_k] = _v
        else:
            report[_k] = {
                "status": "not_computed",
                "reason": "source_missing_on_result:" + _k,
            }

    # A-05 FIX: comparison_integrity must reflect the engine state.
    # orchestrator already emits {status: not_computed, ...} when the
    # engine is unavailable; do NOT override with {}.
    _ci = result.get("comparison_integrity") if isinstance(result, dict) else None
    if isinstance(_ci, dict) and _ci:
        report["comparison_integrity"] = _ci
    else:
        report["comparison_integrity"] = {
            "status": "not_computed",
            "score": None,
            "reason": "comparison_integrity_engine_unavailable",
            "components": {},
            "warnings": [],
        }

    # ===== app13 (Phase G13): validation now runs AFTER all keys attached =====
    # F.6b: runtime contract validation — evidence-producing, warning-only.
    # NOTE: validate_output() is called HERE (at end of function) so that
    # present_optional accurately reflects the final projection state,
    # including trend / rank_trajectory / sector_rank_trajectory /
    # decision_features / decision_state_machine / comparison_integrity.
    try:
        from output_contract import validate_output
        # app12_phase8a: activate semantic validation. 'ok' remains
        # structural-only (missing_required check). semantic_ok and
        # semantic_issues are additive and do not affect 'ok'.
        _ocv = validate_output(report, mode="A", strict_semantics=True)
        _ocv["stage"] = "build_ai_audit_report"
        _ocv["_app13_note"] = (
            "validation runs after all projection keys are attached"
        )
        report["output_contract_validation"] = _ocv
        if not _ocv.get("ok", False):
            _sym = (report.get("metadata") or {}).get("symbol", "?")
            logger.warning(
                "F.6b: contract validation failed for %s: missing=%s",
                _sym, _ocv.get("missing_required", []),
            )
    except Exception as _ocv_err:
        report["output_contract_validation"] = {
            "ok": False,
            "mode": "A",
            "stage": "build_ai_audit_report",
            "error": f"{type(_ocv_err).__name__}: {_ocv_err}",
        }
        logger.warning(
            "F.6b: output_contract validation raised: %s", _ocv_err,
        )
    # ===== end app13 =====

    # A-05 FIX: canonical count-scope declaration.
    # Three different "applied_count" values appear in Mode A
    # output because three independent producers record effects:
    #   - FactorRegistry  (register_pending + mark_applied)
    #   - RuntimeEvidenceCollector (observe_effect)
    #   - EffectLedger    (record_factor_event)
    # This block makes each scope explicit + states the two
    # invariants they must satisfy. Consumers should read the
    # scope matching their semantic need, not mix them.
    _es_for_scope = report.get("effect_summary") or {}
    # A-05 refinement (app217h): the report['effect_ledger'] key
    # may not yet be populated at this point in build_ai_audit_report.
    # Read from a canonical fallback chain so scope value is real.
    _el_for_scope = (
        report.get("effect_ledger")
        or (result.get("effect_ledger") if isinstance(result, dict) else None)
        or (getattr(result, "effect_ledger", None)
            if not isinstance(result, dict) else None)
        or {}
    )
    if not isinstance(_el_for_scope, dict):
        _el_for_scope = {}
    _reo_for_scope = (_es_for_scope.get("runtime_effect_observations") or {})
    report["count_scope_declaration"] = {
        "schema": "count_scope/v1",
        "scopes": {
            "effect_summary.applied_count": {
                "domain": "FactorRegistry",
                "meaning": "effects that passed register_pending + mark_applied",
                "excludes": ["diagnostic_only", "structural_gates",
                             "runtime_observations"],
                "value": _es_for_scope.get("applied_count"),
            },
            "effect_summary.applied_decision_grade_count": {
                "domain": "FactorRegistry",
                "meaning": "subset of applied_count with role=decision_grade",
                "value": _es_for_scope.get("applied_decision_grade_count"),
            },
            "effect_summary.applied_diagnostic_count": {
                "domain": "FactorRegistry",
                "meaning": "subset of applied_count with role=diagnostic",
                "value": _es_for_scope.get("applied_diagnostic_count"),
            },
            "effect_summary.applied_count_including_diagnostic": {
                "domain": "FactorRegistry + RuntimeEvidenceCollector",
                "meaning": ("strict superset of applied_count; "
                            "includes runtime-observed diagnostic effects"),
                "value": _es_for_scope.get("applied_count_including_diagnostic"),
            },
            "effect_summary.runtime_effect_observations.applied_count": {
                "domain": "RuntimeEvidenceCollector",
                "meaning": "raw applied observations from observe_effect()",
                "value": _reo_for_scope.get("applied_count"),
            },
            "effect_ledger.applied_count": {
                "domain": "EffectLedger (runtime records)",
                "meaning": "records stored via record_factor_event()",
                "value": _el_for_scope.get("applied_count"),
            },
        },
        "invariants": [
            "effect_summary.applied_count == "
            "effect_summary.applied_decision_grade_count + "
            "effect_summary.applied_diagnostic_count",
            "effect_summary.applied_count_including_diagnostic >= "
            "effect_summary.applied_count",
        ],
        "reference": "DECISION_SEMANTICS.md PART J (count scopes)",
        "see_also": "PATCH-S01 (pipeline.py count semantics alignment)",
        "note": (
            "A-05: use the scope matching your semantic need. "
            "Do NOT sum across scopes."
        ),
    }

    # app5_phase3c: reconcile self-referential validation state.
    # The earlier validate_output() call ran BEFORE 'count_scope_declaration'
    # was added, and 'output_contract_validation' is the very field being
    # produced by that call — so both erroneously appear in
    # missing_optional. Fix: filter them out + recount total_keys.
    _ocv_final = report.get("output_contract_validation")
    if isinstance(_ocv_final, dict) and "missing_optional" in _ocv_final:
        _filtered = [
            k for k in _ocv_final["missing_optional"]
            if k not in ("count_scope_declaration", "output_contract_validation")
        ]
        if _filtered != _ocv_final["missing_optional"]:
            _ocv_final["missing_optional"] = _filtered
            _ocv_final["_self_reference_reconciled"] = (
                "Post-validation reconciliation: 'count_scope_declaration' "
                "was added AFTER the original validate_output() call; "
                "'output_contract_validation' is this very field. "
                "Both filtered from missing_optional with this note."
            )
            # total_keys now reflects the fully-populated report
            _ocv_final["total_keys"] = len(report)

    # ===== app6_phase4: decision attribution audit blocks =====
    # A-12: cap_resolution_audit — expose min(cap_candidates) vs the
    # reported resolved_cap. B.json evidence: pipeline reports
    # resolved_cap=4 (from constraints alone) but final_stars=3 because
    # smart_rules=3 AND gate=3 both actually bind. AI cannot explain
    # "why 3 stars?" from the current data. This block exposes the
    # true effective cap and binding sources without re-running pipeline.
    _dtc = report.get("decision_trace_compact")
    if isinstance(_dtc, dict):
        _cands = _dtc.get("cap_candidates") or {}
        if isinstance(_cands, dict) and _cands:
            _numeric_caps = {
                k: v for k, v in _cands.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            }
            if _numeric_caps:
                _eff_cap = min(_numeric_caps.values())
                _binding = sorted([
                    k for k, v in _numeric_caps.items() if v == _eff_cap
                ])
                _reported_resolved = _dtc.get("resolved_cap")
                _reported_limiting = _dtc.get("limiting_sources") or []
                _is_consistent = (
                    _reported_resolved == _eff_cap
                    and set(_reported_limiting) == set(_binding)
                )
                _dtc["cap_resolution_audit"] = {
                    "effective_cap": _eff_cap,
                    "binding_sources": _binding,
                    "reported_resolved_cap": _reported_resolved,
                    "reported_limiting_sources": list(_reported_limiting),
                    "consistent": bool(_is_consistent),
                    "note": (
                        "app6_phase4: effective_cap = min(cap_candidates). "
                        "binding_sources = candidates equal to effective_cap. "
                        "When consistent=False, reported_resolved_cap / "
                        "reported_limiting_sources refer to the constraints "
                        "subsystem only and DO NOT reflect the actual binding "
                        "cap. Use effective_cap and binding_sources to "
                        "explain final stars."
                    ),
                }

    # A-13: decision_constraints_by_rule — group flat list by 'rule'.
    # B.json evidence: 'cash_quality_high_risk' appears twice with
    # different 'source' values (RecommendationEngine +
    # RecommendationEngine.smart_rule_trace). Consumers may misread
    # these as two separate events. Grouping preserves all sources
    # without removing original data.
    _ds = report.get("decision_state")
    if isinstance(_ds, dict):
        _cons = _ds.get("decision_constraints") or []
        if isinstance(_cons, list) and _cons:
            _by_rule = {}
            for _c in _cons:
                if not isinstance(_c, dict):
                    continue
                _r = _c.get("rule") or "unknown"
                _entry = _by_rule.setdefault(_r, {
                    "sources": [],
                    "count": 0,
                    "cap": None,
                    "details": [],
                    "effect": _c.get("effect"),
                })
                _src = _c.get("source") or "unknown"
                if _src not in _entry["sources"]:
                    _entry["sources"].append(_src)
                _entry["count"] += 1
                if _c.get("cap") is not None:
                    _entry["cap"] = _c["cap"]
                _det = _c.get("detail")
                if isinstance(_det, str) and _det not in _entry["details"]:
                    _entry["details"].append(_det)
            _ds["decision_constraints_by_rule"] = _by_rule

        # A-14: cap_semantics_note — clarify 'before=' in details.
        _ds["cap_semantics_note"] = (
            "app6_phase4: In decision_constraints and "
            "star_cap_applied_by, the 'before=N' substring inside "
            "'detail' refers to the CAP value prior to this specific "
            "rule being applied, NOT to the star count. Example: "
            "'cap=3 (before=5)' means the prior cap was 5 (unconstrained) "
            "and this rule lowered it to 3. This is the smart-rule "
            "trace's internal state, not a star count transition."
        )
    # ===== end app6_phase4 =====

    # app8_phase5b (A-16): runtime observability summary.
    # B_v2 evidence: 17 threshold entries with eff_exec=true, but only
    # 2 effect_observations. Root cause: RiskEngine / ConfidenceManager
    # execute effects without calling runtime_collector.observe_effect().
    # This gap weakens runtime proof but does NOT change score or decision.
    try:
        _re8 = report.get("runtime_evidence") or {}
        _thr8 = _re8.get("threshold_observations") or {}
        _trig8 = _thr8.get("triggered") or []
        _eff8 = _re8.get("effect_observations") or []
        _obs_ids8 = set()
        for _o8 in _eff8:
            if isinstance(_o8, dict):
                _eid8 = _o8.get("effect_id")
                if _eid8:
                    _obs_ids8.add(_eid8)
        _exec_ids8 = set()
        _unobs8 = []
        for _t8 in _trig8:
            if not isinstance(_t8, dict):
                continue
            if not (_t8.get("eff_exec") or _t8.get("effect_executed")):
                continue
            _eid8 = _t8.get("eff_id") or _t8.get("effect_id")
            if not _eid8:
                continue
            _exec_ids8.add(_eid8)
            if _eid8 not in _obs_ids8:
                _unobs8.append({
                    "effect_id": _eid8,
                    "threshold_id": _t8.get("id") or _t8.get("threshold_id"),
                    "source_location": _t8.get("src") or _t8.get("source_location"),
                })
        if not _trig8:
            _st8 = "NO_DATA"
        elif not _unobs8:
            _st8 = "FULL"
        else:
            _st8 = "PARTIAL"
        report["runtime_observability_summary"] = {
            "status": _st8,
            "thresholds_with_effect_executed": len(_exec_ids8),
            "effects_observed_via_observe_effect": len(_obs_ids8),
            "unobserved_effect_count": len(_unobs8),
            "unobserved_effects": _unobs8,
            "note": (
                "app8_phase5b (A-16): unobserved_effects fired (per "
                "threshold_observations.effect_executed=true) but were "
                "not recorded via runtime_collector.observe_effect(). "
                "Score and decision are unaffected. This is a runtime "
                "instrumentation coverage gap, not a computation error. "
                "Treat unobserved effects as 'applied per threshold, "
                "without runtime numeric proof'."
            ),
        }
    except Exception as _e8:
        report["runtime_observability_summary"] = {
            "status": "error",
            "error": f"{type(_e8).__name__}: {_e8}",
        }

    # app11_phase7: compaction (4 transformations, atomic guard).
    if not report.get("_compaction_applied"):
        # --- 7a: proof_chain payload -> reference ---
        try:
            _pc = report.get("proof_chain")
            if isinstance(_pc, dict):
                _src_map = {
                    "score": "score_pipeline",
                    "risk": "risk_payload",
                    "decision": "final_decision",
                    "runtime_evidence": "runtime_evidence",
                    "output": "final_decision",
                }
                for _k, _v in _pc.items():
                    if not isinstance(_v, dict):
                        continue
                    _payload = _v.get("payload")
                    if _payload is None:
                        continue
                    try:
                        import json as _json7
                        _psize = len(_json7.dumps(_payload, ensure_ascii=False, default=str))
                    except Exception:
                        _psize = -1
                    _v["payload_summary"] = {
                        "stripped": True,
                        "canonical_source_key": _src_map.get(_k, "unknown"),
                        "original_payload_size_bytes": _psize,
                        "note": "Full payload available at top-level key named in canonical_source_key. output_hash proves identity.",
                    }
                    _v.pop("payload", None)
        except Exception as _e7a:
            report.setdefault("_compaction_errors", []).append(
                {"stage": "7a_proof_chain", "error": f"{type(_e7a).__name__}: {_e7a}"})

        # --- 7b (reverted in app11b): effect_health inventory preserved ---
        try:
            _re7 = report.get("runtime_evidence") or {}
            _eh7 = _re7.get("effect_health_summary") or {}
            _map7 = _eh7.get("effect_health")
            if isinstance(_map7, dict):
                _audit_priority = {
                    "APPLIED", "TRIGGERED_NOT_OBSERVED",
                    "OBSERVED_NOT_APPLIED", "PIPELINE_DIRECT",
                }
                _by_status = {}
                for _eid7, _entry7 in _map7.items():
                    if not isinstance(_entry7, dict):
                        continue
                    _st7 = _entry7.get("status") or "UNKNOWN"
                    _by_status[_st7] = _by_status.get(_st7, 0) + 1
                _eh7["status_counts_by_status"] = _by_status
                _eh7["audit_priority_statuses"] = sorted(_audit_priority)
                _eh7["_compaction_note"] = (
                    "app11b: full inventory preserved (all statuses). "
                    "Consumers may filter by status if only audit-priority "
                    "entries are desired. Semantics: "
                    "APPLIED (fired and applied), "
                    "TRIGGERED_NOT_OBSERVED (fired but runtime_collector "
                    "did not observe), OBSERVED_NOT_APPLIED (observed, no "
                    "numeric effect), PIPELINE_DIRECT (pipeline-level, no "
                    "source threshold), EVALUATED_NOT_TRIGGERED (threshold "
                    "evaluated, effect did NOT fire), UNOBSERVED (effect "
                    "never reached evaluation stage — e.g. upstream gate "
                    "blocked). The last two carry distinct meanings and "
                    "MUST NOT be conflated. See status_counts_by_status "
                    "for aggregate totals."
                )
        except Exception as _e7b:
            report.setdefault("_compaction_errors", []).append(
                {"stage": "7b_effect_health", "error": f"{type(_e7b).__name__}: {_e7b}"})

        # --- 7c: narrative dedup ---
        try:
            _nar7 = report.get("narrative")
            if isinstance(_nar7, dict):
                _exec = _nar7.get("executive_summary")
                _dropped = []
                if isinstance(_exec, str):
                    _exec_body = _exec.split("\n", 1)[-1] if "\n" in _exec else _exec
                    for _k7 in ("thesis", "investment_thesis"):
                        _v7 = _nar7.get(_k7)
                        if isinstance(_v7, str):
                            if _v7.strip() == _exec_body.strip() or _v7.strip() in _exec:
                                _nar7.pop(_k7, None)
                                _dropped.append(_k7)
                _nar7["_compaction_note"] = {
                    "dropped_redundant_fields": _dropped,
                    "canonical_narrative_field": "executive_summary",
                    "reason": "thesis / investment_thesis are identical to executive_summary with symbol prefix stripped. explanation is unique and retained.",
                }
        except Exception as _e7c:
            report.setdefault("_compaction_errors", []).append(
                {"stage": "7c_narrative", "error": f"{type(_e7c).__name__}: {_e7c}"})

        # --- 7d: risk_details alias ---
        try:
            _rp7 = report.get("risk_payload")
            _rd7 = report.get("risk_details")
            if isinstance(_rp7, dict) and isinstance(_rd7, dict):
                if _rp7 == _rd7:
                    report["risk_details"] = {
                        "_alias_of": "risk_payload",
                        "_note": "app11_phase7d: risk_details was structurally identical to risk_payload. Read risk_payload for content. Schema key preserved per MODE_A_KEYS.",
                    }
        except Exception as _e7d:
            report.setdefault("_compaction_errors", []).append(
                {"stage": "7d_risk_details", "error": f"{type(_e7d).__name__}: {_e7d}"})

        report["_compaction_applied"] = True
        report["_compaction_version"] = 2  # app11b: 7b reverted to full inventory

    return make_serializable(report)

# ======================= Stock Intelligence Report (Analytical+) ========================
def _build_stock_input_snapshot(result: dict) -> dict:
    input_data = result.get("input_data", {})
    _snap = {
        "price": input_data.get("price"),
        "eps": input_data.get("eps"),
        "dps": input_data.get("dps"),
        "pe": input_data.get("pe"),
        "pe_industry": input_data.get("pe_industry"),
        "pb": input_data.get("pb"),
        "ps_ratio": input_data.get("ps_ratio"),
        "ev_ebit": input_data.get("ev_ebit"),
        "p_fcf_company": input_data.get("p_fcf_company"),
        "debt_to_asset": input_data.get("debt_to_asset"),
        "debt_to_equity": input_data.get("debt_to_equity"),  # app_fix_04
        # F-125a (app19): industry is required for replay to reproduce
        # industry-aware weights (resolve_effective_weights). Missing
        # it caused Mode+ replay to fall back to regime weights only.
        "industry": input_data.get("industry"),
        "interest_coverage_ratio": input_data.get("interest_coverage_ratio"),
        "roe": input_data.get("roe"),
        "roa": input_data.get("roa"),
        "gross_margin_ttm": input_data.get("gross_margin_ttm"),
        "ttm_operating_margin": input_data.get("ttm_operating_margin"),
        "net_margin_ttm": input_data.get("net_margin_ttm"),
        "operating_margin_q": input_data.get("operating_margin_q"),
        "net_margin_q": input_data.get("net_margin_q"),
        "operating_cash_to_revenue": input_data.get("operating_cash_to_revenue"),
        "revenue_growth_1m": input_data.get("revenue_growth_1m"),
        "revenue_growth_3m": input_data.get("revenue_growth_3m"),
        "revenue_growth_5m": input_data.get("revenue_growth_5m"),
        "revenue_growth_9m": input_data.get("revenue_growth_9m"),
        # PHASE 66a: period-level growth metrics intentionally excluded
        # from Mode + key_metrics due to comparison granularity.
        # They remain available in Mode A input_data for audit.
        # These are not redundant - they are wrong-granularity for
        # cross-stock comparison. See PROJECTION_CONTRACT.md.
        "momentum_1m": input_data.get("momentum_1m"),
        "momentum_3m": input_data.get("momentum_3m"),
        "momentum_6m": input_data.get("momentum_6m"),
        "momentum_12m": input_data.get("momentum_12m"),
        # ✅ app200: 17 new analytical fields for trend pairwise comparison
        # Category: growth_operational (15)
        "prod_growth_1": input_data.get("prod_growth_1"),
        "prod_growth_2": input_data.get("prod_growth_2"),
        "prod_growth_3": input_data.get("prod_growth_3"),
        "prod_growth_4": input_data.get("prod_growth_4"),
        "prod_growth_5": input_data.get("prod_growth_5"),
        "sales_vol_growth_1": input_data.get("sales_vol_growth_1"),
        "sales_vol_growth_2": input_data.get("sales_vol_growth_2"),
        "sales_vol_growth_3": input_data.get("sales_vol_growth_3"),
        "sales_vol_growth_4": input_data.get("sales_vol_growth_4"),
        "sales_vol_growth_5": input_data.get("sales_vol_growth_5"),
        "rev_growth_1": input_data.get("rev_growth_1"),
        "rev_growth_2": input_data.get("rev_growth_2"),
        "rev_growth_3": input_data.get("rev_growth_3"),
        "rev_growth_4": input_data.get("rev_growth_4"),
        "rev_growth_5": input_data.get("rev_growth_5"),
        # Category: cashflow (2)
        "revenue_quarterly": input_data.get("revenue_quarterly"),
        "operating_cash_flow": input_data.get("operating_cash_flow"),
        # F-125c (app19): last_update and analysis_date are needed for
        # period_key derivation and forward-return alignment on replay.
        "last_update": input_data.get("last_update"),
        "analysis_date": input_data.get("analysis_date"),
    }
    # app_fix_04: fallback to derived debt_to_equity when user did not supply it
    if _snap.get("debt_to_equity") is None:
        _norm_4 = (result.get("data_pipeline") or {}).get("normalized") or {}
        _dte_4 = _norm_4.get("debt_to_equity")
        if _dte_4 is not None:
            _snap["debt_to_equity"] = _dte_4
    # PATCH-66c: fill derived fallback for operating_cash_to_revenue
    if _snap.get("operating_cash_to_revenue") is None:
        _norm = (result.get("data_pipeline") or {}).get("normalized") or {}
        _lineage = _norm.get("lineage") or {}
        _ocr = _lineage.get("operating_cash_to_revenue") or {}
        if isinstance(_ocr, dict):
            # PATCH-67a Phase A — canonical provenance lock:
            # L1 lineage stores the derived value under `final_value`.
            # The name `final` only exists AFTER `_ai_optimize_lineage`
            # (Mode A projection rename) and is NOT present in raw L1.
            # Proven via patch_67a_phase0.py trace.
            #
            # No fallback chain, no recompute. If `final_value` is None,
            # projection reports None and audit detects missing provenance.
            _canonical = _ocr.get("final_value")
            if _canonical is not None:
                _snap["operating_cash_to_revenue"] = _canonical
    return _snap

def _build_stock_growth_intelligence(result: dict) -> dict:
    derived = result.get("derived_metrics", {})
    model_policy = result.get("model_policy", {})
    growth_details = result.get("module_scores", {}).get("growth", {}).get("details", {})
    return {
        "growth_consistency": _clean_number(derived.get("growth_consistency")),
        "growth_stability": _clean_number(derived.get("growth_stability")),
        "real_revenue_growth": _clean_number(derived.get("real_revenue_growth")),
        "source_mapping": model_policy.get("growth_source_mapping", {}),
        "growth_input_sources": growth_details.get("growth_input_sources", {}) if isinstance(growth_details, dict) else {},
    }

def _build_stock_module_scores(result: dict) -> dict:
    ms = result.get("module_scores", {})
    scores = {}
    for mod in ["profitability", "growth", "valuation", "financial_health", "momentum"]:
        detail = ms.get(mod, {})
        if isinstance(detail, dict):
            scores[mod] = {
                "score": _clean_number(detail.get("score")),
                "coverage": _clean_number(detail.get("coverage")),
            }
    return scores

def _build_stock_module_drivers(result: dict) -> dict:
    drivers = {}
    ms = result.get("module_scores", {})
    for mod in ["profitability", "growth", "valuation", "financial_health", "momentum"]:
        mod_drivers = ms.get(mod, {}).get("drivers", [])
        drivers[mod] = []
        for d in mod_drivers:
            if not isinstance(d, dict):
                continue
            driver = {
                "id": d.get("id", d.get("field")),
                "source_field": d.get("field"),
                "impact": _clean_number(d.get("impact")),
                "direction": d.get("direction"),
            }
            if "value" in d:
                driver["value"] = _clean_number(d.get("value"))
            if "reason" in d:
                driver["reason"] = d.get("reason")
            drivers[mod].append(driver)
    return drivers

def _build_stock_risk_summary(result: dict) -> dict:
    # ✅ PATCH-33: Normalize risk_components (dict | list | empty) safely.
    # Prior version assumed dict and crashed on list-form payloads.
    risk = result.get("risk", {})
    risk_payload = extract_risk_payload(result)
    raw_components = risk_payload.get("risk_components", {})

    # Normalize to list of (name, data) tuples
    items = []
    if isinstance(raw_components, dict):
        items = list(raw_components.items())
    elif isinstance(raw_components, list):
        for idx, comp in enumerate(raw_components):
            if isinstance(comp, dict):
                # Try common name keys; fall back to index-based label
                name = (
                    comp.get("component_name")
                    or comp.get("name")
                    or comp.get("component")
                    or comp.get("field")
                    or f"component_{idx}"
                )
                items.append((name, comp))
            elif isinstance(comp, str):
                # A bare string is treated as a component name with no data
                items.append((comp, {}))

    summary = {}
    for comp_name, comp_data in items:
        if not isinstance(comp_data, dict):
            continue
        # PATCH-66c: read from nested 'metadata' when top-level missing
        meta = comp_data.get("metadata") or {}
        level = comp_data.get("level")
        if level is None:
            level = meta.get("level")
        raw_score = comp_data.get("score")
        if raw_score is None:
            raw_score = comp_data.get("component_score")
        reason = comp_data.get("reason")
        if reason is None:
            reason = meta.get("reason")
        # app7: preserve effective_modifier and final_effect from
        # RiskEngine.compute_absolute_risk. They were previously
        # dropped in this projection, forcing AI to recompute the
        # weight breakdown from scratch.
        _eff_mod = comp_data.get("effective_modifier")
        if _eff_mod is None:
            _eff_mod = meta.get("effective_modifier")
        _final_eff = comp_data.get("final_effect")
        if _final_eff is None:
            _final_eff = meta.get("final_effect")
        summary[comp_name] = {
            "level": _machine_risk_level(level) if level is not None else None,
            "score": _clean_number(raw_score),
            "reason": reason,
            "effective_weight": _clean_number(_eff_mod),
            "weighted_contribution": _clean_number(_final_eff),
        }

    # app24b_fix: prefer the canonical risk_level_trace produced by
    # RiskEngine._get_risk_level. That trace already distinguishes
    # 'score-based' from 'structural_gate_*' and carries the full
    # promotion chain. Only when the trace is absent do we fall back
    # to a component-scan heuristic.
    _level_trace = None
    try:
        _rlt = risk_payload.get("risk_level_trace") if isinstance(
            risk_payload, dict) else None
        if not isinstance(_rlt, dict) or not _rlt:
            _rlt = risk.get("risk_level_trace") if isinstance(
                risk, dict) else None
        if isinstance(_rlt, dict) and _rlt:
            # Canonical path: trust RiskEngine's own trace.
            _reason = _rlt.get("risk_level_source", "unknown")
            _promoted = _rlt.get("risk_level_promoted_by") or []
            _before = _rlt.get("risk_level_before_promotion")
            _after = _rlt.get("risk_level_final",
                              _rlt.get("risk_level_after_promotion"))
            _final = _rlt.get("risk_level_final",
                              risk.get("risk_level")
                              if isinstance(risk, dict) else None)
            _score = _rlt.get("numeric_score",
                              risk.get("absolute_risk")
                              if isinstance(risk, dict) else None)
            _level_trace = {
                "final_level": _final,
                "numeric_score": _clean_number(_score),
                "reason": _reason,
                "reason_source": "RiskEngine.risk_level_trace",
                "promoted_by": _promoted,
                "before_promotion": _before,
                "after_promotion": _after,
                "note": (
                    "final_level = max(numeric_band, structural_floor). "
                    "A critical component does NOT imply overall critical; "
                    "the numeric score determines the base band. "
                    "reason_source indicates whether the final level came "
                    "from the score band or from a structural gate."
                ),
            }
        else:
            # Fallback: component-scan heuristic (pre-app24b_fix behavior).
            _critical_components = []
            _high_components = []
            for _cn, _cd in (summary or {}).items():
                if not isinstance(_cd, dict):
                    continue
                _clv = _cd.get("level")
                if _clv == "critical":
                    _critical_components.append(_cn)
                elif _clv == "high":
                    _high_components.append(_cn)
            _reason = "score-based"
            if _critical_components:
                _reason = "structural_gate_from_critical_component"
            elif _high_components:
                _reason = "structural_gate_from_high_component"
            _level_trace = {
                "final_level": _machine_risk_level(
                    risk.get("risk_level")
                    if isinstance(risk, dict) else None),
                "numeric_score": _clean_number(
                    risk.get("absolute_risk")
                    if isinstance(risk, dict) else None),
                "reason": _reason,
                "reason_source": "component_scan_fallback",
                "promoted_by": (_critical_components
                                or _high_components or []),
                "before_promotion": None,
                "after_promotion": None,
                "note": (
                    "reason derived from component scan because "
                    "RiskEngine.risk_level_trace was missing. "
                    "This heuristic cannot see structural gates that "
                    "did not surface as a critical/high component."
                ),
            }
    except Exception as _e:
        _level_trace = {
            "error": type(_e).__name__ + ": " + str(_e),
            "reason_source": "error",
        }

    return {
        "risk_level": _machine_risk_level(risk.get("risk_level")),
        "absolute_risk": _clean_number(risk.get("absolute_risk")),
        "risk_modifier_base": _clean_number(risk.get("risk_modifier_base")),
        "risk_modifier_effective": _clean_number(risk.get("risk_modifier_effective")),
        "components": summary,
        "fundamental_risk": risk_payload.get("fundamental", {}),
        "data_risk": risk_payload.get("data", {}),
        "combined_risk": risk_payload.get("combined", {}),
        # app24b_fix: canonical-first reason
        "level_trace": _level_trace,
    }

def _build_stock_real_economics(result: dict) -> dict:
    derived = result.get("derived_metrics", {})
    model_policy = result.get("model_policy", {})
    nominal_roe = result.get("input_data", {}).get("roe")
    real_roe = derived.get("roe_real")

    return {
        "annual_inflation": result.get("metadata", {}).get("annual_inflation"),
        "nominal_roe": nominal_roe,
        "nominal_roe_pct": round(nominal_roe * 100, 2) if nominal_roe is not None else None,
        "real_roe": _clean_number(real_roe),
        "real_roe_pct": round(real_roe * 100, 2) if real_roe is not None else None,
        "real_roa": _clean_number(derived.get("real_roa")),
        "real_dividend_yield": _clean_number(derived.get("real_dividend_yield")),
        "real_roe_policy": model_policy.get("real_roe_policy", "diagnostic_only"),
        "inflation_regime": model_policy.get("inflation_regime", "UNKNOWN"),
    }

def _build_stock_data_quality(result: dict) -> dict:
    module_scores = result.get("module_scores", {})
    coverage = {}
    for mod, detail in module_scores.items():
        if isinstance(detail, dict):
            coverage[mod] = _clean_number(detail.get("coverage"))

    data_pipeline = result.get("data_pipeline", {})
    normalized = data_pipeline.get("normalized", {}) if isinstance(data_pipeline, dict) else {}
    anomaly_count = len(normalized.get("anomaly_details", [])) if isinstance(normalized, dict) else 0

    conf = result.get("confidence", {})
    data_trust = None
    if isinstance(conf, dict):
        breakdown = conf.get("confidence_breakdown", {})
        if isinstance(breakdown, dict):
            data_trust = _clean_number(breakdown.get("data_trust"))

    risk_payload = extract_risk_payload(result)
    data_risk = None
    # FIX-#4 (app5): current risk_payload uses top-level 'data' key, not
    # the nested 'risk_aggregation.data_risk'. Try both, prefer whichever
    # has a non-null level. This is the same path used by
    # _build_stock_risk_summary, so both views will agree after fix.
    if isinstance(risk_payload, dict):
        _dr_fix4 = None
        _risk_agg_fix4 = risk_payload.get("risk_aggregation", {})
        if isinstance(_risk_agg_fix4, dict):
            _dr_nested_fix4 = _risk_agg_fix4.get("data_risk", {})
            if isinstance(_dr_nested_fix4, dict) and _dr_nested_fix4.get("level") is not None:
                _dr_fix4 = _dr_nested_fix4
        if _dr_fix4 is None:
            _dr_direct_fix4 = risk_payload.get("data", {})
            if isinstance(_dr_direct_fix4, dict):
                _dr_fix4 = _dr_direct_fix4
        if isinstance(_dr_fix4, dict):
            data_risk = {
                "level": _dr_fix4.get("level"),
                "score": _safe_risk_score(_dr_fix4.get("score")),
            }

    return {
        "coverage": coverage,
        "anomaly_count": anomaly_count,
        "data_trust": data_trust,
        "data_risk": data_risk,
        # PATCH-43: propagate from L1 data_quality (PATCH-29)
        "period_alignment_warnings_count": (result.get("data_quality") or {}).get("period_alignment_warnings_count"),
    }

def _build_investment_profile(result: dict) -> dict:
    modules = _build_stock_module_scores(result)
    risk_summary = _build_stock_risk_summary(result)
    data_quality = _build_stock_data_quality(result)

    profile = {
        "fundamental_quality": modules.get("profitability", {}).get("score"),
        "growth_quality": modules.get("growth", {}).get("score"),
        "valuation_attractiveness": modules.get("valuation", {}).get("score"),
        "financial_strength": modules.get("financial_health", {}).get("score"),
        "momentum_strength": modules.get("momentum", {}).get("score"),
        "risk_quality": risk_summary.get("absolute_risk"),
        "data_quality": data_quality.get("data_trust"),
    }
    return profile

def _build_unit_contract(result: dict) -> dict:
    """خواندن واحدها از result در صورت وجود، وگرنه fallback بر اساس canonical units."""
    # ✅ GH-003: اولویت با unit_contract موجود در result
    contract = result.get("unit_contract")
    if isinstance(contract, dict):
        return contract
    return {
        "price": "toman",
        "eps": "toman",
        "dps": "toman",
        "pe": "ratio",
        "pe_industry": "ratio",
        "pb": "ratio",
        "ps_ratio": "ratio",
        "ev_ebit": "ratio",
        "p_fcf_company": "ratio",
        "roe": "ratio",
        "roa": "ratio",
        # درصدی‌ها
        "gross_margin_ttm": "percent",
        "ttm_operating_margin": "percent",
        "net_margin_ttm": "percent",
        "operating_margin_q": "percent",
        "net_margin_q": "percent",
        "debt_to_asset": "percent",          # ✅ نسبت
        "debt_to_equity": "ratio",
        "interest_coverage_ratio": "ratio",
        "operating_cash_to_revenue": "ratio",
        "revenue_growth_1m": "percent",
        "revenue_growth_3m": "percent",
        "revenue_growth_5m": "percent",
        "revenue_growth_9m": "percent",
        "prod_growth_1": "percent",
        "prod_growth_2": "percent",
        "prod_growth_3": "percent",
        "prod_growth_4": "percent",
        "prod_growth_5": "percent",
        "sales_vol_growth_1": "percent",
        "sales_vol_growth_2": "percent",
        "sales_vol_growth_3": "percent",
        "sales_vol_growth_4": "percent",
        "sales_vol_growth_5": "percent",
        "rev_growth_1": "percent",
        "rev_growth_2": "percent",
        "rev_growth_3": "percent",
        "rev_growth_4": "percent",
        "rev_growth_5": "percent",
        "momentum_1m": "percent",
        "momentum_3m": "percent",
        "momentum_6m": "percent",
        "momentum_12m": "percent",
        "flag_impact": "percent",
        "score": "score_0_100",
        "risk_score": "risk_0_100",
        "coverage": "ratio_0_1",
        "confidence": "percent",
    }

def _build_peer_context_placeholder(result: dict) -> dict:
    # F-179 (app10, 2026-11-07): the PeerEngine (v1.7) IS integrated.
    # The previous `reason="engine_not_integrated"` was misleading when
    # the caller already had `result["peer_diagnostic"]`. Behaviour:
    #   1. If `result["peer_diagnostic"]` is present -> return it as-is.
    #   2. Else -> placeholder with honest `reason_detail` and preserved
    #      legacy `reason` string (backward compat for external consumers).
    if isinstance(result, dict):
        _peer = result.get("peer_diagnostic")
        if isinstance(_peer, dict) and _peer:
            return _peer
    return {
        "_placeholder": True,
        "available": False,
        # Legacy key preserved (some external consumers may pattern-match).
        "reason": "engine_not_integrated",
        # F-179: honest cause. The engine exists; context is absent
        # because no peer group was computed for this symbol.
        "reason_detail": "single_symbol_context",
        "engine_available": True,
        "peer_group_id": None,
        "peer_group_name": None,
        "universe_size": None,
        "snapshot_date": None,
        "eligibility": None,
        "status": "not_available",
        "note": (
            "F-179: PeerEngine (v1.7) is integrated but peer_context is "
            "only computable in comparison mode (>=MIN_PEERS peers). "
            "This single-symbol context has no peer group. For real peer "
            "analysis, use analysis_summary.session_peer_context after "
            "loading multiple symbols in the comparison view."
        ),
    }

def _build_relative_analysis_placeholder(result: dict) -> dict:
    # ✅ PATCH-35a (ARCH-009): Explicit placeholder markers.
    # NOTE: Relative analysis engine is NOT integrated. Do NOT interpret
    # this block as real analysis. All rank/percentile fields are None.
    return {
        "_placeholder": True,
        "available": False,
        "reason": "engine_not_integrated",
        "overall": {"rank": None, "percentile": None, "relative_score": None},
        "profitability": {"rank": None, "percentile": None, "relative_score": None},
        "growth": {"rank": None, "percentile": None, "relative_score": None},
        "valuation": {"rank": None, "percentile": None, "relative_score": None},
        "financial_health": {"rank": None, "percentile": None, "relative_score": None},
        "momentum": {"rank": None, "percentile": None, "relative_score": None},
        "risk": {"rank": None, "percentile": None},
        "confidence": {"rank": None, "percentile": None},
        "status": "not_available",
        "note": "Relative analysis engine not yet integrated. Values are None by design.",
    }

def _build_group_consistency_placeholder(result: dict) -> dict:
    # ✅ PATCH-35a (ARCH-009): Explicit placeholder markers.
    # NOTE: Group consistency engine is NOT integrated. Do NOT interpret
    # this block as real analysis.
    return {
        "_placeholder": True,
        "available": False,
        "reason": "engine_not_integrated",
        "is_consistent_with_peers": None,
        "deviation_from_peer_median": None,
        "anomalous_fields": [],
        "status": "not_available",
        "note": "Group consistency engine not yet integrated.",
    }

# ⚠️ PATCH-60c3: DEPRECATED for public use.
# Canonical entry points are:
#   - build_ai_intelligence_report(result, lean=False)  (recommended)
#   - build_ai_audit_report(result)                     (full audit)
#   - build_ai_analytical_plus_report(result)           (comparison)
# This function is kept ONLY for legacy callers.
# Do NOT use in new code.
def build_ai_stock_intelligence_report(result: dict) -> dict:
    """گزارش کامل هوشمند سهام (Analytical+)."""
    if not isinstance(result, dict):
        return {"metadata": {"symbol": "Unknown"}, "error": "Invalid report structure"}
    if result.get("status") == "error" or result.get("error"):
        return _error_projection(result)

    final_score = _round_num(_canonical_score(result))

    metadata = _build_lean_metadata(result)
    input_snapshot = _build_stock_input_snapshot(result)
    derived = result.get("derived_metrics", {})
    derived_groups = {
        "profitability": {
            "roe_real": _clean_number(derived.get("roe_real")),
            "real_roa": _clean_number(derived.get("real_roa")),
            "margin_quality": _clean_number(derived.get("margin_quality")),
            "payout_quality": _clean_number(derived.get("payout_quality")),
            "earnings_yield": _clean_number(derived.get("earnings_yield")),
            "roe_to_pe": _clean_number(derived.get("roe_to_pe")),
        },
        "growth": {
            "growth_consistency": _clean_number(derived.get("growth_consistency")),
            "growth_stability": _clean_number(derived.get("growth_stability")),
            "real_revenue_growth": _clean_number(derived.get("real_revenue_growth")),
            "inventory_health": _clean_number(derived.get("inventory_health")),
        },
        "valuation": {
            "relative_pe": _clean_number(derived.get("relative_pe")),
            "valuation_gap": _clean_number(derived.get("valuation_gap")),
            "free_cash_flow_yield": _clean_number(derived.get("free_cash_flow_yield")),
            "peg_relative": _clean_number(derived.get("peg_relative")),
        },
        "financial_health": {
            "debt_pressure": _clean_number(derived.get("debt_pressure")),
            "leverage_risk": _clean_number(derived.get("leverage_risk")),
            "financial_strength": _clean_number(derived.get("financial_strength")),
        },
        "cash_quality": {
            "canonical_cash_quality": _clean_number(derived.get("canonical_cash_quality")),
            "cash_conversion": _clean_number(derived.get("cash_conversion")),
            "revenue_quality_index": _clean_number(derived.get("revenue_quality_index")),
        },
    }

    growth_intel = _build_stock_growth_intelligence(result)
    module_scores = _build_stock_module_scores(result)
    module_drivers = _build_stock_module_drivers(result)
    anomalies = result.get("anomalies", [])

    flag_audit = build_flag_audit(result)
    flags = flag_audit["active_flags"]
    flag_counts = flag_audit["flag_counts"]
    flag_inventory = flag_audit["flag_inventory"]

    risk_summary = _build_stock_risk_summary(result)
    real_econ = _build_stock_real_economics(result)
    data_quality = _build_stock_data_quality(result)

    opp = result.get("opportunity_state", {})
    opp_metrics = opp.get("metrics", {}) if isinstance(opp, dict) else {}
    opportunity = {
        "state": opp.get("status"),
        "reasons": opp.get("reasons", []),
        "missing": opp.get("missing", []),
        "conditional": opp.get("conditional", False),
        "policy": opp.get("policy"),
        "cash_quality": _clean_number(opp_metrics.get("cash_quality")),
        "cash_conversion": _clean_number(opp_metrics.get("cash_conversion")),
        "growth_consistency": _clean_number(opp_metrics.get("growth_consistency")),
    }

    sp = result.get("score_pipeline", {})
    score_pipeline = {}
    if isinstance(sp, dict):
        for key in ("base_evidence", "after_policy", "after_interaction", "after_flags", "after_risk",
                    "after_growth_recovery", "after_constraint", "final_score",
                    "final_score_canonical", "constraint_applied"):
            if key in sp:
                val = sp[key]
                score_pipeline[key] = _clean_number(val) if key != "constraint_applied" else val

    fd = result.get("final_decision", {}) or {}
    stars_count, stars_display = _canonical_stars(fd)
    recommendation = fd.get("display_recommendation", fd.get("recommendation"))
    if recommendation == "" or recommendation is None:
        recommendation = None
    decision = {
        "final_score": _clean_number(fd.get("final_score")),
        "final_score_canonical": _clean_number(fd.get("final_score_canonical")),
        "decision_grade": _canonical_decision_grade(fd),
        "stars_display": stars_display,
        "stars_count": stars_count,
        "blocked_reasons": fd.get("blocked_reasons", []),
        "limiting_reasons": fd.get("limiting_reasons", []),
        "recommendation": recommendation,
    }

    conf = result.get("confidence", {}) or {}
    confidence = {
        "score": _clean_number(conf.get("confidence_score")),
        "breakdown": {
            "data_trust": _clean_number(conf.get("confidence_breakdown", {}).get("data_trust")),
            "stability": _clean_number(conf.get("confidence_breakdown", {}).get("stability")),
        },
    }

    decision_confidence = result.get("decision_confidence", {})

    cls = result.get("classification", {}) or {}
    classification_basis = cls.get("classification_basis") or "post_constraint_score"
    classification = {
        "label": cls.get("label") if isinstance(cls, dict) else None,
        "membership": _clean_number(cls.get("membership")) if isinstance(cls, dict) else None,
        "conflicts": cls.get("conflicts", []) if isinstance(cls, dict) else [],
        "classification_basis": classification_basis,
    }

    narrative = result.get("narrative", {})
    if isinstance(narrative, str):
        narrative = {"executive_summary": narrative}
    if not isinstance(narrative, dict):
        narrative = {}

    strengths = []
    weaknesses = []
    for mod in ["profitability", "growth", "valuation", "financial_health", "momentum"]:
        diag = result.get("module_scores", {}).get(mod, {}).get("diagnostic", {})
        for d in diag.get("strengths", []):
            strengths.append({"field": d.get("field"), "impact": _clean_number(d.get("impact")), "module": mod})
        for d in diag.get("weaknesses", []):
            weaknesses.append({"field": d.get("field"), "impact": _clean_number(d.get("impact")), "module": mod})

    strengths.sort(key=lambda x: -abs(x.get("impact", 0)))
    weaknesses.sort(key=lambda x: abs(x.get("impact", 0)))

    key_risks = narrative.get("key_risks", [])
    key_opportunities = narrative.get("key_opportunities", [])
    watch_items = narrative.get("watch_list", [])

    unit_contract = _build_unit_contract(result)
    normalized_key_metrics = {}
    for k, v in input_snapshot.items():
        unit = unit_contract.get(k)
        if unit == "percent":
            normalized_key_metrics[k] = _clean_number(v / 100.0) if isinstance(v, (int, float)) else v
        else:
            normalized_key_metrics[k] = v

    investment_profile = _build_investment_profile(result)
    peer_context = _build_peer_context_placeholder(result)
    relative_analysis = _build_relative_analysis_placeholder(result)
    group_consistency = _build_group_consistency_placeholder(result)

    risk_payload = extract_risk_payload(result)

    report = {
        "schema_version": "1.0",
        "output_type": "analytical_plus",
        "metadata": metadata,
        # industry removed
        "input_snapshot": input_snapshot,
        "normalized_key_metrics": normalized_key_metrics,
        "unit_contract": unit_contract,
        "derived_metrics": derived_groups,
        "growth_intelligence": growth_intel,
        "module_scores": module_scores,
        "module_drivers": module_drivers,
        "anomalies": anomalies,
        "flags": flags,
        "flag_counts": flag_counts,
        "flag_inventory": flag_inventory,
        "risk": risk_summary,
        "risk_details": risk_payload,
        "gate_rule": extract_gate_rule(result),
        "stars_basis": extract_stars_basis(result),
        "effect_summary": result.get("effect_summary", {}),
        "runtime_evidence": result.get("runtime_evidence", []),
        "fallbacks": result.get("fallbacks", []),
        "real_economics": real_econ,
        "data_quality": data_quality,
        "opportunity": opportunity,
        "score_pipeline": score_pipeline,
        "score_waterfall": build_score_waterfall(result),
        "decision": decision,
        "decision_confidence": decision_confidence,
        "confidence": confidence,
        "classification": classification,
        "classification_status": CLASSIFICATION_STATUS,
        "strengths": strengths,
        "weaknesses": weaknesses,
        "key_risks": key_risks,
        "key_opportunities": key_opportunities,
        "watch_items": watch_items,
        "investment_profile": investment_profile,
        "peer_context": peer_context,
        "relative_analysis": relative_analysis,
        "group_consistency": group_consistency,
        "config_snapshot": _get_config_snapshot(result),
    }

    decision_gate_trace = result.get("decision_confidence", {}).get("decision_gate_trace", [])
    if not isinstance(decision_gate_trace, list):
        decision_gate_trace = []
    report["decision_gate_trace"] = decision_gate_trace

    data_quality_warnings = []
    dp = result.get("data_pipeline", {})
    if isinstance(dp, dict):
        norm = dp.get("normalized", {})
        if isinstance(norm, dict):
            anomaly_details = norm.get("anomaly_details", [])
            lineage = norm.get("lineage", {})
            for ad in anomaly_details:
                if isinstance(ad, dict):
                    field = ad.get("field")
                    normalized_value = _clean_number(ad.get("normalized_value"))
                    severity = ad.get("severity")
                    status = None
                    reliability = None
                    if field in lineage:
                        rec = lineage[field]
                        if isinstance(rec, dict):
                            status = rec.get("data_status")
                            reliability = rec.get("reliability")
                    data_quality_warnings.append({
                        "field": field,
                        "normalized_value": normalized_value,
                        "status": status,
                        "severity": severity,
                        "reliability": reliability,
                    })
    report["data_quality_warnings"] = data_quality_warnings

    # app15_phase10: projection coverage audit.
    # Enforces the MD contract (PROJECT_PATCH_PROTOCOL_v3.5 §14).
    # Compares L1 (canonical result) top-level keys against A (report)
    # top-level keys. Any L1 field missing from A that is NOT in
    # _PROJ_EXCLUDED or _PROJ_KNOWN_GAPS is a NEW gap — surfaced as
    # canonical_not_projected. See gui_helpers module-level definitions.
    try:
        _PROJ_EXCLUDED = frozenset({
            # L1 flags/aliases -> in metadata
            "status", "analysis_valid", "provenance",
            # alias / redundant
            "final_score",
            "risk_score", "risk_components", "data_risk",
            "module_weights", "weight_source", "economic_regime",
            "regime_audit", "industry_resolution",
            "drivers", "star_basis",
            "top_positive", "top_negative", "key_risks",
            # internal-only (deliberately pruned in A)
            "raw_module_scores", "raw_module_scores_meta",
            "evidence_breakdown", "conviction_trace",
            "diagnostics", "calibration",
            "config_snapshot",
            "score_trail", "decision_trace",
            "thresholds",
        })
        _PROJ_KNOWN_GAPS = frozenset({
            # Real gaps accepted as debt — see FIS_INVESTIGATION_LOG.
            "causal_audit",
            "eligibility_trace",
            "input_fate",
            "anomalies",
            "threshold_verification",
            "risk_summary",
            "canonical_gate_status",
            "decision_reliability",
        })
        if isinstance(result, dict):
            _l1_keys = {k for k in result.keys() if isinstance(k, str)}
            _a_keys = {k for k in report.keys() if isinstance(k, str)}
            _l1_public = {k for k in _l1_keys if not k.startswith("_")}
            _excluded = _l1_public & _PROJ_EXCLUDED
            _known = _l1_public & _PROJ_KNOWN_GAPS
            _missing = _l1_public - _a_keys - _excluded - _known
            _projected_only = _a_keys - _l1_keys - {
                "_projection_coverage_audit",
                "_compaction_applied", "_compaction_version",
                "output_contract_validation",
                "config_context", "config_reference",
                "config_snapshot_full_available",
                "count_scope_declaration",
                "unit_contract", "flags_ownership", "invariant_checks",
                "full_trace_length",
                "threshold_registry_snapshot",
                "threshold_registry_snapshot_count",
                "threshold_effects", "threshold_effects_count",
                "weight_profile_resolution",
                "score_waterfall",
                "runtime_observability_summary",
                "effect_contracts", "effect_contracts_count",
                "final_score_path",
                "risk_floor_summary",
                "config_reference",
                "gate_rule",
                "real_economics",
                "effect_ledger",
                "score_trend", "score_attribution",
                "decision_trace_compact",
                "risk_payload",
                "data_sufficiency_gate",
                "flags_ownership",
            }
            _status = "PASS" if not _missing else "GAPS_FOUND"
            report["_projection_coverage_audit"] = {
                "status": _status,
                "canonical_key_count": len(_l1_public),
                "projected_key_count": len(_a_keys),
                "excluded_by_design_count": len(_excluded),
                "known_gap_count": len(_known),
                "canonical_not_projected": sorted(_missing),
                "known_gaps_not_projected": sorted(_known),
                "projected_only_sample": sorted(_projected_only)[:15],
                "note": (
                    "app15_phase10: enforces PROJECT_PATCH_PROTOCOL_v3.5 §14. "
                    "canonical_not_projected is empty on a healthy run. "
                    "Non-empty means a new L1 field was added without A "
                    "propagation. Fix: (1) project it into A, (2) add to "
                    "_PROJ_EXCLUDED if intentionally pruned, or (3) add to "
                    "_PROJ_KNOWN_GAPS if accepted as debt. "
                    "known_gaps_not_projected lists accepted debts; "
                    "projected_only_sample shows A-computed fields (normal)."
                ),
            }
        else:
            report["_projection_coverage_audit"] = {
                "status": "UNKNOWN",
                "reason": "result_not_dict",
            }
    except Exception as _e_pca:
        report["_projection_coverage_audit"] = {
            "status": "ERROR",
            "error": f"{type(_e_pca).__name__}: {_e_pca}",
        }

    # Authoritative validation after every report block has been attached.
    try:
        from output_contract import validate_output
        _final_ocv = validate_output(report, mode="A", strict_semantics=True)
        _final_ocv["stage"] = "final_projection_after_all_fields"
        _final_ocv["validation_scope"] = "complete_report_except_self_reference"
        _final_ocv["total_keys"] = len(report) + 1
        report["output_contract_validation"] = _final_ocv
    except Exception as _final_ocv_err:
        report["output_contract_validation"] = {
            "ok": False, "semantic_ok": False,
            "stage": "final_projection_after_all_fields",
            "error": f"{type(_final_ocv_err).__name__}: {_final_ocv_err}",
        }
    return make_serializable(report)

# ======================= Analytical+ Report ========================
# ⚠️ PATCH-31 (Projection v2.2): DEPRECATED.
# Prefer build_ai_intelligence_report() at the end of this file.
# This function is kept for backward compatibility.
def _compact_flag_inventory(result):
    """Project flag_inventory from L1 with semantic fields only.

    Reads result['flag_inventory'] (already projected by build_flag_audit
    in L1) and drops verbose fields (reason, source_field, dedup_factor,
    impact_unit). No recomputation, no re-evaluation.
    """
    inv = result.get("flag_inventory") if isinstance(result, dict) else None
    if not isinstance(inv, list):
        return []
    compact = []
    for f in inv:
        if not isinstance(f, dict):
            continue
        item = {}
        for k in ("flag", "severity", "category", "impact", "diagnostic_only"):
            v = f.get(k)
            if v is not None:
                item[k] = v
        if item:
            compact.append(item)
    return compact


def _comparison_score_error(result):
    """Validate the score authority for a compact comparison projection.

    Mode A / L1: score_pipeline is authoritative; all published aliases,
    when present, must be finite numeric values equal to that authority.
    Mode+: requires the explicit analytical_plus comparison schema marker;
    headline.final_score is the contract-level source and every additional
    score alias (including score_pipeline when present) must agree.
    Unknown or ambiguous schemas fail closed.
    """
    def _finite_number(value, label):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{label}: score must be numeric")
        value = float(value)
        if not math.isfinite(value):
            raise ValueError(f"{label}: score must be finite")
        if value < 0.0 or value > 100.0:
            raise ValueError(f"{label}: score outside contractual range [0,100]")
        return value

    def _same(value, label, canonical):
        if value is None:
            return
        candidate = _finite_number(value, label)
        if not math.isclose(candidate, canonical, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError(f"{label}: score conflicts with canonical score")

    try:
        output_type = result.get("output_type")
        schema_version = result.get("schema_version")
        has_mode_plus_marker = (
            output_type == "analytical_plus"
            or schema_version == "comparison/2.1"
        )
        is_mode_plus = (
            output_type == "analytical_plus"
            and schema_version == "comparison/2.1"
        )
        if has_mode_plus_marker and not is_mode_plus:
            raise ValueError("Mode+ schema markers are incomplete or inconsistent")

        if is_mode_plus:
            headline = result.get("headline")
            if not isinstance(headline, dict):
                raise ValueError("Mode+ headline block missing or invalid")
            canonical = _finite_number(headline.get("final_score"), "headline.final_score")
            _same(result.get("final_score_canonical"), "final_score_canonical", canonical)
            _same(result.get("final_score"), "final_score", canonical)

            sp = result.get("score_pipeline")
            if sp is not None:
                if not isinstance(sp, dict):
                    raise ValueError("score_pipeline must be an object")
                if "final_score" not in sp or "final_score_canonical" not in sp:
                    raise ValueError("score_pipeline aliases are incomplete")
                _same(sp.get("final_score"), "score_pipeline.final_score", canonical)
                _same(sp.get("final_score_canonical"), "score_pipeline.final_score_canonical", canonical)
            return None, canonical

        # L1 / Mode A. A pipeline block identifies this route; no fallback
        # to headline or legacy root score is allowed for this schema.
        if "score_pipeline" not in result:
            raise ValueError("unknown or unsupported comparison schema")
        canonical = _canonical_score(result)
        fd = result.get("final_decision")
        if not isinstance(fd, dict) or fd.get("final_score_canonical") is None:
            raise ValueError("Mode A final_decision.final_score_canonical missing or invalid")
        _same(fd.get("final_score_canonical"), "final_decision.final_score_canonical", canonical)
        _same(result.get("final_score_canonical"), "final_score_canonical", canonical)
        _same(result.get("final_score"), "final_score", canonical)
        headline = result.get("headline")
        if isinstance(headline, dict):
            _same(headline.get("final_score"), "headline.final_score", canonical)

        ds = result.get("decision_state")
        if isinstance(ds, dict) and ds.get("final_score") is not None:
            _same(ds.get("final_score"), "decision_state.final_score", canonical)
        dt = result.get("decision_trace")
        if isinstance(dt, dict) and dt.get("final_score") is not None:
            _same(dt.get("final_score"), "decision_trace.final_score", canonical)
        return None, canonical
    except (TypeError, ValueError, OverflowError) as exc:
        return str(exc), None


def _build_comparison_compact(result, peer_context=None):
    """Phase 2 (app21e): validated minimal projection for comparison view.

    L1 / Mode A and historical Mode+ have separate score contracts. Invalid,
    ambiguous, conflicting, boolean, or non-finite scores fail closed.
    """
    if not isinstance(result, dict):
        return {"symbol": "?", "error": "invalid"}
    md = result.get("metadata") or {}
    if not isinstance(md, dict):
        md = {}
    symbol = md.get("symbol") or result.get("symbol") or "?"
    if result.get("status") == "error" or result.get("error"):
        return {
            "symbol": symbol,
            "error": str(result.get("error") or "analysis status is error")[:120],
        }

    score_error, score = _comparison_score_error(result)
    if score_error:
        # Do not publish peer ranks or any other decision-looking fields
        # beside a score whose authority could not be established.
        return {"symbol": symbol, "score": None,
                "error": f"invalid_comparison_score: {score_error}"[:180]}

    fd = result.get("final_decision") or {}
    ds = result.get("decision_state") or {}
    dc = result.get("decision_confidence") or {}
    rp = result.get("risk_payload") or {}
    fund = rp.get("fundamental") or {}
    hl = result.get("headline") or {}

    # --- Stars ---
    stars = fd.get("stars_count")
    if stars is None:
        stars = ds.get("stars", {}).get("final")
    if stars is None:
        stars = hl.get("stars")

    # --- Recommendation ---
    rec = fd.get("canonical_recommendation")
    if rec is None:
        rec = ds.get("canonical_recommendation")
    if rec is None:
        rec = hl.get("recommendation")

    # --- Risk ---
    risk_level = fund.get("level")
    if risk_level is None:
        risk_level = (result.get("risk") or {}).get("level")
    if risk_level is None:
        risk_level = (result.get("risk") or {}).get("risk_level")
    if risk_level is None:
        risk_level = hl.get("risk_level")

    # --- Gate ---
    gate = dc.get("gate")
    if gate is None:
        gate = ds.get("confidence", {}).get("gate")
    if gate is None:
        gate = hl.get("confidence_gate")

    usable = ds.get("decision_usable")
    if usable is None:
        usable = fd.get("decision_usable")
    if usable is None:
        usable = hl.get("decision_usable")

    # --- Selection rank ---
    sel = result.get("selection") or {}
    sel_rank = sel.get("selection_rank")

    # --- Peer context (compact) ---
    peer = peer_context if isinstance(peer_context, dict) else (
        result.get("peer_diagnostic") or result.get("peer_context") or {}
    )
    peer_ov = peer.get("overall") or {}
    peer_sec = peer.get("sector") or {}
    peer_sec_ov = peer_sec.get("overall") or {}

    rank_global = None
    _rg = peer_ov.get("rank_in_session")
    if _rg is None:
        _rg = peer_ov.get("rank")
    if _rg is not None:
        rank_global = f"{_rg}/{peer_ov.get('total') or peer.get('universe_size') or '?'}"

    rank_sector = None
    if peer_sec.get("available") or peer_sec.get("status") == "computed":
        _rs = peer_sec_ov.get("rank_in_session")
        if _rs is None:
            _rs = peer_sec_ov.get("rank")
        if _rs is not None:
            rank_sector = f"{_rs}/{peer_sec.get('total') or peer_sec.get('universe_size') or '?'}"

    percentile = peer_ov.get("percentile")

    # --- Module top strength/weakness ---
    ms = result.get("module_scores") or {}
    mods = {}
    for m in ("profitability", "growth", "valuation",
              "financial_health", "momentum"):
        entry = ms.get(m)
        if isinstance(entry, dict):
            v = entry.get("score")
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                mods[m] = float(v)
    top_strength = max(mods, key=mods.get) if mods else None
    top_weakness = min(mods, key=mods.get) if mods else None

    # --- Star cap (< 5 only) ---
    max_stars = (result.get("constraints") or {}).get("max_stars")
    star_cap = max_stars if isinstance(max_stars, int) and max_stars < 5 else None

    # --- Real vs nominal alert (first only, compact) ---
    real_alert = None
    dm = result.get("derived_metrics") or {}
    idata = result.get("input_data") or {}
    if isinstance(dm, dict) and isinstance(idata, dict):
        for field in ("roe", "roa"):
            nominal = idata.get(field)
            real = dm.get("roe_real" if field == "roe" else "real_roa")
            if (isinstance(nominal, (int, float))
                    and not isinstance(nominal, bool)
                    and nominal > 0
                    and isinstance(real, (int, float))
                    and not isinstance(real, bool)
                    and real < 0):
                real_alert = f"{field.upper()}_real={real*100:.0f}%"
                break

    # --- Limiting reason (first only) ---
    limiting = None
    lr = fd.get("limiting_reasons") or ds.get("limiting_reasons") or hl.get("limiting_reasons")
    if isinstance(lr, list) and lr:
        limiting = str(lr[0])[:40]

    # --- Industry ---
    ir = result.get("industry_resolution") or {}
    sector = ir.get("industry_key") if isinstance(ir, dict) else None

    # --- Pre-reconcile (only if changed) ---
    pre_rec = hl.get("pre_reconcile_recommendation")
    if pre_rec == rec:
        pre_rec = None

    return {
        "symbol": symbol,
        "score": round(score, 2) if isinstance(score, (int, float)) else None,
        "stars": stars,
        "recommendation": rec,
        "risk_level": risk_level,
        "gate": gate,
        "decision_usable": usable,
        "selection_rank": sel_rank,
        "selection_rank_authority": (
            sel.get("ranking_authority")
            or ("DIAGNOSTIC_ONLY" if sel.get("ranking_provenance_status") != "SNAPSHOT_BACKED" else "OFFICIAL_SNAPSHOT_BACKED")
        ),
        "selection_rank_eligible_for_decision": bool(sel.get("ranking_eligible_for_decision", False)),
        "rank_global": rank_global,
        "rank_sector": rank_sector,
        "percentile": percentile,
        "top_strength": top_strength,
        "top_weakness": top_weakness,
        "star_cap": star_cap,
        "real_alert": real_alert,
        "limiting_reason": limiting,
        "pre_reconcile": pre_rec,
        "sector": sector,
    }


def build_ai_analytical_plus_report(
        result: dict,
        peer_context: Optional[dict] = None,
        for_portfolio: bool = False,
        output_style: str = "single") -> dict:
    """
    Mode + : Analytical Comparison Projection (PATCH-60b).

    Contract (see PROJECTION_CONTRACT.md):
        - Pure projection: SELECT / RENAME / FORMAT / SERIALIZE only.
        - NO semantic derivation, NO scoring, NO thresholding.
        - Built directly from canonical result (not from another projection).
        - Target size: 6-8 KB.
    """
    # app21e (Phase 2): comparison mode dispatch
    if output_style == "comparison":
        return _build_comparison_compact(result, peer_context)
    if not isinstance(result, dict):
        return {"metadata": {"symbol": "Unknown"}, "error": "Invalid report"}
    if result.get("status") == "error" or result.get("error"):
        return _error_projection(result)

    # --- Canonical pulls (single source of truth) ---
    fd = result.get("final_decision", {}) or {}
    ds = result.get("decision_state", {}) or {}
    dc = result.get("decision_confidence", {}) or {}
    sp = result.get("score_pipeline", {}) or {}
    cls = result.get("classification", {}) or {}
    risk_data = result.get("risk", {}) or {}
    dm = result.get("derived_metrics", {}) or {}
    mp = result.get("model_policy", {}) or {}
    # app19a_b (mode-plus crash fix b): _dt was referenced in headline
    # dict literal but never defined before this patch.
    _dt = result.get("decision_trace") or {}

    # app9: expose pre-reconcile recommendation.
    # Rationale: decision_overrides was empty in M5 while the config_hash
    # was unchanged. The reason is that the pre-reconcile recommendation
    # already equalled 'hold'. Without exposing the pre-value, a consumer
    # cannot distinguish "no override was needed" from "override was
    # applied silently". When recommendation_changes is absent, this
    # value stays None — meaning the final recommendation already equals
    # the pre-reconcile value.
    _pre_rec_9 = None
    _rec_changes_9 = _dt.get("recommendation_changes") if isinstance(_dt, dict) else None
    if isinstance(_rec_changes_9, dict):
        _pre_rec_9 = _rec_changes_9.get("initial")

    canonical_score = _canonical_score(result)
    stars = fd.get("stars_count", 0)
    rec = fd.get("canonical_recommendation")
    qualifier = ds.get("recommendation_qualifier")

    # app6 (Blocking-B): explicit score decomposition.
    # analytical_score  = weighted mean of module raw_scores BEFORE
    #                     per-module coverage blend (raw * cov + 50*(1-cov)).
    #                     Represents "what the model says" independent of
    #                     data completeness.
    # evidence_quality  = weighted mean of module coverages (0..1).
    #                     Represents "how much evidence backs the score".
    # canonical_score   = final_score_canonical (unchanged).
    _mod_scores_block = result.get("module_scores", {}) or {}
    _weights_block = result.get("module_weights", {}) or {}
    _rs_num = 0.0
    _rs_den = 0.0
    _cov_num = 0.0
    _cov_den = 0.0
    for _mod_name in ("profitability", "growth", "valuation",
                      "financial_health", "momentum"):
        _w = _weights_block.get(_mod_name)
        if not isinstance(_w, (int, float)) or isinstance(_w, bool) or _w == 0:
            continue
        _m = _mod_scores_block.get(_mod_name)
        if not isinstance(_m, dict):
            continue
        _rs = _m.get("score_pre_rounding")
        if _rs is None:
            _rs = _m.get("score")
        if isinstance(_rs, (int, float)) and not isinstance(_rs, bool):
            _rs_num += float(_rs) * float(_w)
            _rs_den += float(_w)
        _cv = _m.get("coverage")
        if isinstance(_cv, (int, float)) and not isinstance(_cv, bool):
            _cov_num += float(_cv) * float(_w)
            _cov_den += abs(float(_w))
    analytical_score_val = (
        round(_rs_num / _rs_den, 2) if _rs_den > 0 else None
    )
    evidence_quality_val = (
        round(_cov_num / _cov_den, 4) if _cov_den > 0 else None
    )

    # app10: analytical_vs_final gap = coverage penalty.
    # analytical_score is the raw weighted mean of module raw_scores,
    # before per-module coverage blending (raw * cov + 50 * (1 - cov)).
    # final_score is after blending. A larger positive gap means more
    # missing data, not weaker fundamentals. Exposing the gap and its
    # status makes the difference explicit to consumers.
    _avf_gap_10 = None
    _avf_status_10 = None
    if analytical_score_val is not None:
        try:
            _avf_gap_10 = round(
                float(analytical_score_val) - float(canonical_score), 2
            )
            if abs(_avf_gap_10) >= 5.0:
                _avf_status_10 = "large"
            elif abs(_avf_gap_10) >= 2.0:
                _avf_status_10 = "moderate"
            elif abs(_avf_gap_10) >= 0.5:
                _avf_status_10 = "small"
            else:
                _avf_status_10 = "minimal"
        except (TypeError, ValueError):
            _avf_gap_10 = None
            _avf_status_10 = None

    # --- Metadata (with config_hash) ---
    _meta = _build_lean_metadata(result) or {}
    _raw_meta = result.get("metadata", {}) or {}
    metadata = {
        "symbol": _meta.get("symbol"),
        "analysis_date": _meta.get("analysis_date"),
        "version": _meta.get("version"),
        "annual_inflation": _meta.get("annual_inflation"),
        "config_hash": _raw_meta.get("config_hash"),
        "input_hash": _raw_meta.get("input_hash"),
        "session_id": _raw_meta.get("session_id"),
        "report_type": "analytical_plus",
    }

    # app4: extract star_cap_reason from decision_constraints.
    # Rationale: star cap events (e.g. cash_quality high_risk -> 3 stars)
    # were not visible in headline. AI consumers could not explain why
    # stars dropped from 4 to 3 despite a small score change.
    _star_cap_reasons = []
    _ds_constraints = ds.get("decision_constraints", []) if isinstance(ds, dict) else []
    if isinstance(_ds_constraints, list):
        for _c in _ds_constraints:
            if not isinstance(_c, dict):
                continue
            if _c.get("effect") == "star_cap":
                _star_cap_reasons.append({
                    "rule": _c.get("rule"),
                    "source": _c.get("source"),
                    "detail": _c.get("detail"),
                })
    _cap_res = _dt.get("cap_resolution") if isinstance(_dt, dict) else None
    if isinstance(_cap_res, dict):
        _lim_src = _cap_res.get("limiting_sources") or []
        if _lim_src:
            _star_cap_reasons.append({
                "rule": "cap_resolution_limiting_sources",
                "source": "decision_trace.cap_resolution",
                "detail": "limiting=" + ",".join(str(s) for s in _lim_src),
            })

    # FIX-#3 (app2c): cap_resolution_audit — prefer pre-computed block if
    # present, otherwise compute from cap_candidates (same logic as
    # build_ai_audit_report). Rationale: build_ai_audit_report adds
    # cap_resolution_audit to ITS OWN copy of decision_trace_compact,
    # without mutating the L1 result. So when Mode+ reads the raw L1
    # result, the audit block isn't there yet. This block computes it
    # locally.
    _cap_resolution_audit_mp = None
    _dtc_mp = result.get("decision_trace_compact") if isinstance(result, dict) else None
    if isinstance(_dtc_mp, dict):
        _cra = _dtc_mp.get("cap_resolution_audit")
        if isinstance(_cra, dict):
            _cap_resolution_audit_mp = _cra
        else:
            # Fallback: compute from cap_candidates
            _cands_mp = _dtc_mp.get("cap_candidates")
            if isinstance(_cands_mp, dict) and _cands_mp:
                _numeric_caps_mp = {
                    k: v for k, v in _cands_mp.items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)
                }
                if _numeric_caps_mp:
                    _eff_cap_mp = min(_numeric_caps_mp.values())
                    _binding_mp = sorted([
                        k for k, v in _numeric_caps_mp.items() if v == _eff_cap_mp
                    ])
                    _reported_resolved_mp = _dtc_mp.get("resolved_cap")
                    # FIX-#3 (app5): _build_compact_decision_trace puts resolved_cap
                    # inside 'cap_resolution' (nested), not at top level. Fallback.
                    if _reported_resolved_mp is None:
                        _cap_res_inner_fix3 = _dtc_mp.get("cap_resolution")
                        if isinstance(_cap_res_inner_fix3, dict):
                            _reported_resolved_mp = _cap_res_inner_fix3.get("resolved_cap")
                    _reported_limiting_mp = _dtc_mp.get("limiting_sources") or []
                    if not _reported_limiting_mp:
                        _cap_res_inner_fix3b = _dtc_mp.get("cap_resolution")
                        if isinstance(_cap_res_inner_fix3b, dict):
                            _reported_limiting_mp = _cap_res_inner_fix3b.get("limiting_sources") or []
                    _is_consistent_mp = (
                        _reported_resolved_mp == _eff_cap_mp
                        and set(_reported_limiting_mp) == set(_binding_mp)
                    )
                    _cap_resolution_audit_mp = {
                        "effective_cap": _eff_cap_mp,
                        "binding_sources": _binding_mp,
                        "reported_resolved_cap": _reported_resolved_mp,
                        "reported_limiting_sources": list(_reported_limiting_mp),
                        "consistent": bool(_is_consistent_mp),
                        "note": (
                            "FIX-#3 (app2c): computed in Mode+ from "
                            "decision_trace_compact.cap_candidates. "
                            "Same logic as build_ai_audit_report."
                        ),
                    }

    # app11: real vs nominal alerts (ROE / ROA).
    # Rationale: in very-high-inflation environments (annual=88%),
    # nominal ROE can be positive while real ROE is negative. A
    # consumer reading only headline sees positive profitability
    # while economically the company is losing ground.
    _input_snap_11 = _build_stock_input_snapshot(result)
    _nom_roe_11 = _input_snap_11.get("roe") if isinstance(_input_snap_11, dict) else None
    _nom_roa_11 = _input_snap_11.get("roa") if isinstance(_input_snap_11, dict) else None
    _real_roe_11 = dm.get("roe_real") if isinstance(dm, dict) else None
    _real_roa_11 = dm.get("real_roa") if isinstance(dm, dict) else None
    _alerts_11 = []
    if (isinstance(_nom_roe_11, (int, float))
            and not isinstance(_nom_roe_11, bool)
            and _nom_roe_11 > 0
            and isinstance(_real_roe_11, (int, float))
            and not isinstance(_real_roe_11, bool)
            and _real_roe_11 < 0):
        _alerts_11.append({
            "field": "roe",
            "nominal": round(float(_nom_roe_11), 4),
            "real": round(float(_real_roe_11), 4),
            "message": "nominal ROE positive but real ROE negative",
        })
    if (isinstance(_nom_roa_11, (int, float))
            and not isinstance(_nom_roa_11, bool)
            and _nom_roa_11 > 0
            and isinstance(_real_roa_11, (int, float))
            and not isinstance(_real_roa_11, bool)
            and _real_roa_11 < 0):
        _alerts_11.append({
            "field": "roa",
            "nominal": round(float(_nom_roa_11), 4),
            "real": round(float(_real_roa_11), 4),
            "message": "nominal ROA positive but real ROA negative",
        })

    # --- Headline (SELECT only) ---
    headline = {
        "final_score": _clean_number(canonical_score),
        "stars": stars,
        "recommendation": rec,
        "classification": cls.get("label") if isinstance(cls, dict) else None,
        "risk_level": _machine_risk_level(risk_data.get("risk_level")),
        "confidence_gate": dc.get("gate"),
        "decision_usable": ds.get("decision_usable"),
        # app14: raw conviction and confidence make the categorical
        # gate continuous. AI can distinguish conviction=0.66 from
        # conviction=0.95 even though both are gate="full".
        # S-2 FIX (P1-05): preserve 4-digit conviction to distinguish
        # WEAK/NO_VERDICT boundary at 0.40. See _clean_conviction_number.
        "confidence_conviction": _clean_conviction_number(dc.get("conviction")),
        "confidence_conviction_scale": "0_1",
        # S-3 FIX: explicit scale + source annotation for two distinct metrics.
        "confidence_score": _clean_number(dc.get("score")),
        "confidence_score_scale": "0_100",
        "confidence_metrics_note": (
            "S-3: confidence_score (0-100) and conviction (0-1) are "
            "distinct metrics. Only conviction gates the decision "
            "(see ConfidenceManager.determine_gate). Do NOT compare "
            "them linearly."
        ),
        # app6 (Blocking-B): score decomposition
        "analytical_score": analytical_score_val,
        "evidence_quality": evidence_quality_val,
        # P2-27: explicit semantics for analytical_score
        "analytical_score_basis": "coverage_blended_module_mean_sign_aware_normalization",
        "analytical_score_note": (
            "analytical_score != final_score. It is the weighted "
            "mean of post-coverage module scores, normalized by "
            "sum(w) (sign-aware, matching pipeline). The difference "
            "(analytical_vs_final_gap) reflects all post-evidence "
            "steps: policy, missing_data, risk, growth_recovery, "
            "opportunity_booster."
        ),
        # app18b: consolidated from decision / score_summary / selection
        # (all projections of headline concepts; only unique fields kept)
        "recommendation_qualifier": _safe_str(fd.get("recommendation_qualifier")),
        "decision_grade": _safe_str(fd.get("decision_grade")),
        "limiting_reasons": fd.get("limiting_reasons", []) or [],
        "decision_overrides": _dt.get("policy_overrides", []) or [] if isinstance(_dt, dict) else [],
        "selection_score": (result.get("selection") or {}).get("selection_score"),
        "selection_rank": (result.get("selection") or {}).get("selection_rank"),
        # app15b (F-127l, Q2=yes): trust marker for comparison rank.
        # trust_level is NOT on the pipeline L1 result. It comes from
        # the comparison layer (FIS_INDEX_COMPARISON_MONTHLY via
        # gui_display._get_vs_index_dict). For single-symbol Mode+
        # projection, the caller (gui_display._build_ai_summary_report
        # or _copy_single_stock_ai) may inject result["_comparison_trust"]
        # before calling build_ai_analytical_plus_report. If absent,
        # selection_rank_trust = null (unknown, not verified).
        #
        # Trust semantics:
        #   "verified"   -> rank can be treated as decision-grade
        #   "suspected"  -> rank is diagnostic (split suspects in window)
        #   "unverified" -> rank is diagnostic (source not confirmed)
        #   null         -> trust unknown (caller did not inject)
        #
        # Consumers must NOT assume verified. Default is null.
        "selection_rank_trust": (
            result.get("_comparison_trust")
            if isinstance(result.get("_comparison_trust"), str)
            and result.get("_comparison_trust") in (
                "verified", "suspected", "unverified"
            )
            else None
        ),
        "selection_rank_valid": (
            result.get("_comparison_trust") == "verified"
        ),
        "selection_rank_trust_note": (
            "app15b (F-127l): selection_rank_trust reflects the source "
            "trust_level of the symbol's alpha/rank basis. "
            "null=caller did not provide trust. "
            "selection_rank_valid=True only when trust_level=='verified'. "
            "For RESTRICTED comparisons, check summary['comparison_gate']."
        ),
        "star_cap_reason": _star_cap_reasons,
        "cap_resolution_audit": _cap_resolution_audit_mp,
        "pre_reconcile_recommendation": _pre_rec_9,
        "analytical_vs_final_gap": _avf_gap_10,
        "analytical_vs_final_gap_status": _avf_status_10,
        "analytical_vs_final_gap_note": (
            "Positive gap = analytical > final (net effect of "
            "policy, missing_data, risk, growth_recovery, "
            "opportunity_booster). Negative gap = final > "
            "analytical. Use absolute value for magnitude. "
            "See analytical_vs_final_gap_status."
        ),
        "real_vs_nominal_alerts": _alerts_11,
        "real_vs_nominal_alert_count": len(_alerts_11),
    }

    # --- Module scores (score + coverage + inline drivers) ---
    ms_raw = result.get("module_scores", {}) or {}
    drivers_all = _build_stock_module_drivers(result) or {}
    modules = {}
    # app11: explicit analysis basis per module — critical for AI consumers
    # to distinguish nominal vs real-adjusted scoring. Otherwise the
    # apparent contradiction between module_scores.profitability (nominal ROE)
    # and risk.components.profitability (real ROE) is misread as a bug.
    _ANALYSIS_BASIS = {
        "profitability": "nominal",
        "growth": "real_adjusted",
        "valuation": "nominal",
        "financial_health": "nominal",
        "momentum": "real_adjusted",
    }
    _ANALYSIS_BASIS_NOTE = (
        "app11: nominal = uses raw reported values (ROE, PE, margins). "
        "real_adjusted = input is deflated + log-transformed before "
        "sigmoid scoring (growth, momentum). Risk components may use "
        "real ROE (roe_real) for structural gates INDEPENDENT of "
        "module scoring basis."
    )
    for mod in ["profitability", "growth", "valuation",
                "financial_health", "momentum"]:
        m = ms_raw.get(mod) or {}
        drv = drivers_all.get(mod, [])
        modules[mod] = {
            "score": _clean_number(m.get("score")),
            "coverage": _clean_number(m.get("coverage")),
            "drivers": drv if isinstance(drv, list) else [],
            "analysis_basis": _ANALYSIS_BASIS.get(mod, "unknown"),
        }
    modules["_analysis_basis_note"] = _ANALYSIS_BASIS_NOTE

    # --- Top drivers (from same source) ---
    top_pos, top_neg = [], []
    for mod, drv_list in drivers_all.items():
        if not isinstance(drv_list, list):
            continue
        for d in drv_list:
            if not isinstance(d, dict):
                continue
            try:
                imp = float(d.get("impact", 0))
            except (TypeError, ValueError):
                continue
            entry = {
                "module": mod,
                "id": d.get("id", d.get("source_field")),
                "impact": round(imp, 2),
            }
            if imp > 0:
                top_pos.append(entry)
            elif imp < 0:
                top_neg.append(entry)
    top_pos.sort(key=lambda x: -x["impact"])
    top_neg.sort(key=lambda x: x["impact"])

    # app9: top_*_drivers are projections of module_scores[*].drivers.
    # AI consumers must NOT sum these with module_scores.drivers —
    # they are the same factors viewed at two aggregation levels.
    drivers_meta = {
        "source": "module_scores[*].drivers",
        "aggregation": "top_5_by_absolute_impact",
        "note": (
            "app9: top_positive_drivers and top_negative_drivers are "
            "top-5 projections of module_scores[*].drivers. They are "
            "NOT independent factors; do not sum with module_scores."
        ),
    }

    # --- Key metrics ---
    key_metrics = _build_stock_input_snapshot(result)
    # app4: enrich key_metrics with non-numeric fields needed for trend-input
    # reconstruction. These cannot live inside _build_stock_input_snapshot
    # because Mode A's normalized_key_metrics loop expects numeric values.
    if isinstance(key_metrics, dict):
        _md4 = result.get("metadata") or {}
        if not isinstance(_md4, dict):
            _md4 = {}
        _id4 = result.get("input_data") or {}
        if not isinstance(_id4, dict):
            _id4 = {}
        _ad4 = _id4.get("analysis_date") or _md4.get("analysis_date")
        if isinstance(_ad4, str) and _ad4.strip() and not key_metrics.get("analysis_date"):
            key_metrics["analysis_date"] = _ad4.strip()
        _lu4 = _id4.get("last_update")
        if isinstance(_lu4, str) and _lu4.strip() and not key_metrics.get("last_update"):
            key_metrics["last_update"] = _lu4.strip()
        _ir4 = result.get("industry_resolution") or {}
        if isinstance(_ir4, dict):
            _ikey4 = _ir4.get("industry_key")
            if isinstance(_ikey4, str) and _ikey4.strip() and not key_metrics.get("industry"):
                key_metrics["industry"] = _ikey4.strip()

    # --- Derived (lean: comparable-only subset) ---
    _dm_subset = {
        "roe_real": dm.get("roe_real"),
        "real_roa": dm.get("real_roa"),
        "real_revenue_growth_3m": dm.get("real_revenue_growth_3m"),
        "real_revenue_growth_9m": dm.get("real_revenue_growth_9m"),
        "cash_quality": dm.get("canonical_cash_quality"),
        "growth_consistency": dm.get("growth_consistency"),
        "growth_stability": dm.get("growth_stability"),
        "margin_quality": dm.get("margin_quality"),
        "valuation_gap": dm.get("valuation_gap"),
        "debt_pressure": dm.get("debt_pressure"),
        "financial_strength": dm.get("financial_strength"),
        "payout_ratio": dm.get("payout_ratio"),
    }
    # app77: full precision (was _clean_number)
    derived_metrics = {k: _preserve_number(v) for k, v in _dm_subset.items()
                       if v is not None}

    # --- Real economics (independent semantic domain) ---
    # app8: fields roe_real, real_roa, real_revenue_growth_3m/9m are
    # projections of derived_metrics (canonical source). Fields
    # real_dividend_yield, real_discount_rate, inflation_regime are
    # unique to this block. The cross-reference is documented via
    # _canonical_source + _note so AI consumers do not double-count.
    real_economics = {
        "_canonical_source": "derived_metrics",
        "_note": (
            "app8: roe_real, real_roa, real_revenue_growth_3m/9m are "
            "projections of derived_metrics. real_dividend_yield, "
            "real_discount_rate, inflation_regime are unique to this "
            "block. Do NOT double-count shared fields."
        ),
        # app77: full precision
        "roe_real": _preserve_number(dm.get("roe_real")),
        "real_roa": _preserve_number(dm.get("real_roa")),
        "real_revenue_growth_3m": _preserve_number(dm.get("real_revenue_growth_3m")),
        "real_revenue_growth_9m": _preserve_number(dm.get("real_revenue_growth_9m")),
        "real_dividend_yield": _preserve_number(dm.get("real_dividend_yield")),
        "real_discount_rate": _preserve_number(dm.get("real_discount_rate")),
        "inflation_regime": mp.get("inflation_regime"),
    }

    # --- Risk (clean) ---
    rsum = _build_stock_risk_summary(result) or {}
    risk = {
        "level": _machine_risk_level(risk_data.get("risk_level")),
        "score": _clean_number(risk_data.get("absolute_risk")),
        "components": rsum.get("components") or {},
    }

    # --- Breadth ---
    breadth = result.get("breadth", {}) or {}

    # --- Score deltas (from full_trace) ---
    # app19c (score_summary crash fix): the previous score_summary
    # dict was removed by app18b, but this loop that populated it
    # was left orphaned, causing NameError on every Mode+ call.
    # Deltas are already available via score_pipeline (L1).
    # No consumer remains, so the loop is removed.

    # --- Decision (canonical) ---
    _dt = result.get("decision_trace") or {}
    _policy_overrides = []
    if isinstance(_dt, dict):
        _raw_overrides = _dt.get("policy_overrides") or []
        if isinstance(_raw_overrides, list):
            for _ov in _raw_overrides:
                if not isinstance(_ov, dict):
                    continue
                _policy_overrides.append({
                    "rule": _ov.get("rule"),
                    "authority": _ov.get("authority"),
                    "trigger": _ov.get("trigger"),
                    "effect": _ov.get("effect"),
                    "from_recommendation": _ov.get("from_recommendation"),
                    "to_recommendation": _ov.get("to_recommendation"),
                    "source": _ov.get("source"),
                })

    # app18b: decision block consolidated into headline.
    # Only "final_score", "stars", "recommendation", "decision_grade",
    # "limiting_reasons", "decision_overrides", "recommendation_qualifier"
    # were unique here; all now live in headline.

    # --- Opportunity (short) ---
    opp_full = result.get("opportunity_state", {}) or {}
    opportunity = {
        "status": opp_full.get("status"),
        "reasons": opp_full.get("reasons", []),
    }

    # --- Investment profile ---
    investment_profile = _build_investment_profile(result) or {}

    # --- Qualitative (grouped) ---
    nar = result.get("narrative", {}) or {}
    if isinstance(nar, str):
        nar = {}
    qualitative = {
        "strengths": nar.get("strengths_text", []) if isinstance(nar, dict) else [],
        "weaknesses": nar.get("weaknesses_text", []) if isinstance(nar, dict) else [],
        "key_risks": nar.get("key_risks", []) if isinstance(nar, dict) else [],
        "key_opportunities": nar.get("key_opportunities", []) if isinstance(nar, dict) else [],
    }

    # --- Data quality (lean) ---
    dq_raw = _build_stock_data_quality(result) or {}
    data_quality = {
        "trust": dq_raw.get("data_trust"),
        "anomaly_count": dq_raw.get("anomaly_count", 0),
        "data_risk_level": (dq_raw.get("data_risk") or {}).get("level"),
    }

    # --- Flag counts ---
    flag_counts = result.get("flag_counts", {}) or {}

    # --- Reserved (feature declaration) ---
    # ADR-001 (P1): resolution order for peer_context
    #   1. explicit argument (legacy callers)
    #   2. result["peer_diagnostic"] (canonical, set by orchestrator)
    #   3. explicit "not_implemented" placeholder
    if peer_context is None and isinstance(result, dict):
        peer_context = result.get("peer_diagnostic")

    if isinstance(peer_context, dict) and peer_context:
        _peer_ctx = peer_context
    else:
        _peer_ctx = {
            "status": "not_implemented",
            "available": False,
            "planned_in_schema": "3.0",
        }

    # app2: peer_context is an active, comparison-grade signal and
    # belongs at the top level. Only future-schema placeholders stay
    # under _reserved.
    _reserved = {
        "relative_analysis": {
            "status": "not_implemented",
            "available": False,
            "planned_in_schema": "3.0",
        },
        "group_consistency": {
            "status": "not_implemented",
            "available": False,
            "planned_in_schema": "3.0",
        },
    }

    out = {
        "schema_version": "comparison/2.1",
        "output_type": "analytical_plus",
        
        "metadata": metadata,
        "headline": headline,
        # app18b: "score_decomposition" removed; analytical_score and
        # evidence_quality are in headline; canonical_score ==
        # headline.final_score.
        "key_metrics": key_metrics,
        # app4: explicit unit contract for Mode+ consumers.
        # Previously key_metrics mixed ratio (roe=0.49) and percent
        # (debt_to_asset=41.0) without disclosure; AI could not safely
        # rank across fields.
        "unit_map": {
            "price": "toman",
            "eps": "toman",
            "dps": "toman",
            "pe": "ratio",
            "pe_industry": "ratio",
            "pb": "ratio",
            "ps_ratio": "ratio",
            "ev_ebit": "ratio",
            "p_fcf_company": "ratio",
            "debt_to_asset": "percent",
            "interest_coverage_ratio": "ratio",
            "roe": "ratio",
            "roa": "ratio",
            "gross_margin_ttm": "percent",
            "ttm_operating_margin": "percent",
            "net_margin_ttm": "percent",
            "operating_margin_q": "percent",
            "net_margin_q": "percent",
            "operating_cash_to_revenue": "ratio",
            "revenue_growth_1m": "percent",
            "revenue_growth_3m": "percent",
            "revenue_growth_5m": "percent",
            "revenue_growth_9m": "percent",
            "momentum_1m": "percent",
            "momentum_3m": "percent",
            "momentum_6m": "percent",
            "momentum_12m": "percent",
            # FIS monthly/period growth series: raw input is percentage points;
            # _5 is the latest period in the owner's five-period window.
            "prod_growth_1": "percent",
            "prod_growth_2": "percent",
            "prod_growth_3": "percent",
            "prod_growth_4": "percent",
            "prod_growth_5": "percent",
            "sales_vol_growth_1": "percent",
            "sales_vol_growth_2": "percent",
            "sales_vol_growth_3": "percent",
            "sales_vol_growth_4": "percent",
            "sales_vol_growth_5": "percent",
            "rev_growth_1": "percent",
            "rev_growth_2": "percent",
            "rev_growth_3": "percent",
            "rev_growth_4": "percent",
            "rev_growth_5": "percent",
        },
        "module_scores": modules,
        
        
        
        "derived_metrics": derived_metrics,
        "real_economics": real_economics,
        "risk": risk,
        "breadth": breadth,
        # app18b: "score_summary" removed (consolidated into headline)
        # app18b: "decision" removed (consolidated into headline)
        "opportunity": opportunity,
        
        
        "data_quality": data_quality,
        "flag_counts": flag_counts,
        "peer_context": _peer_ctx,
        
        # app10: explicit warning that _reserved is a placeholder
        # namespace for schema 3.0. AI consumers must NOT interpret
        # these entries as live fields.
        
        # APP67: surface 'selection' (Phase 2-F) in Mode+.
        # Populated by orchestrator.analyze_portfolio_with_peer (app66).
        "selection": result.get("selection", None),
        # APP68: parity with Mode A — surface trend + attribution.
        
        # app19b: project policy_modifiers to Mode+. L1 has it (app16),
        # but it was not exposed to consumers (e.g., shams with
        # policy_delta=-1.39 had no visible rule name).
        "policy_modifiers": result.get("policy_modifiers", {}) or {},
        # Phase 3.5a-cont: surface industry resolution for comparison
        "industry_resolution": result.get("industry_resolution", {}) or {},
        # Phase 8 app58: propagate trend to Mode + (forward-compatible)
        
        # Phase 9 app65: propagate rank_trajectory to Mode +
        
        # Phase A6 (app109): propagate sector_rank_trajectory to Mode +
        
        # Phase 10 app70: propagate decision_features to Mode +
        
        # Phase 12 app78b: propagate decision state machine to Mode +
        
        # app2b: propagate decision_agreement from L1 (app2) to Mode+.
        # Without this, AI consumers cannot see whether pipeline
        # recommendation and DSM state agree.
        
        # app67: propagate comparison_integrity (computed in orchestrator.analyze_single)
        # app18b (consolidate projections): decision, score_summary,
        # score_decomposition were removed; unique fields moved to
        # headline. data_sufficiency_gate removed (mirrors
        # data_sufficiency.status).
        # app18a: audit-only keys and duplicate wrapper drivers were
        # removed. Evidence: app17b_audit_matrix_v2.json.
        #
        # REMOVED KEYS:
        #   _reserved, _reserved_note, comparison_integrity,
        #   decision_agreement, decision_features, decision_state_machine,
        #   final_score_path, policy_modifiers, rank_trajectory,
        #   reconstruction_audit, score_attribution, score_trend,
        #   sector_rank_trajectory, trend,
        #   top_positive_drivers, top_negative_drivers
        #
        # - audit-only: consumed by dev/forensics, not by AI/comparison
        # - top_*_drivers: redundant with module_scores[*].drivers
        #   (same impacts, only wrapped one level up); replaced by
        #   key_signals in app18g
    }

    # R-10: portfolio-strip relocated to end-of-function by app21b.
    # Earlier call was ineffective because metadata.units and other
    # fields are added AFTER this point. See app21b_portfolio_trim_fix.

    # ===== Phase G11: forward data_sufficiency (Mode+) =====
    if isinstance(result.get("data_sufficiency"), dict):
        # Do not alias Mode-A governance evidence into Mode+ projection.
        # Later Mode+ compaction trims its own copy; mutating the source here
        # previously erased m_period_key, PIT and temporal-integrity fields
        # from the authoritative out_A report.
        out["data_sufficiency"] = dict(result["data_sufficiency"])
    # ===== end Phase G11 =====

    # app20a_b (remove audit_only keys via byte-range)
    # app20b (remove redundant keys)
    # app20c (merge into canonical): copy selection_* into headline
    _sel = out.get("selection")
    if isinstance(_sel, dict):
        if _sel.get("selection_score") is not None:
            out["headline"]["selection_score"] = _sel.get("selection_score")
        if _sel.get("selection_rank") is not None:
            out["headline"]["selection_rank"] = _sel.get("selection_rank")
        if _sel.get("ranking_authority") is not None:
            out["headline"]["selection_rank_authority"] = _sel.get("ranking_authority")
        out["headline"]["selection_rank_eligible_for_decision"] = bool(
            _sel.get("ranking_eligible_for_decision", False)
        )
    # drop selection from out (already merged)
    out.pop("selection", None)

    # app20c: drop policy_modifiers if all values are identity (1.0)
    _pm = out.get("policy_modifiers")
    if isinstance(_pm, dict):
        _identity = True
        for _k, _v in _pm.items():
            if _k.startswith("_"):
                continue
            if isinstance(_v, (int, float)) and abs(float(_v) - 1.0) > 1e-9:
                _identity = False
                break
            if _v not in (1.0, 1) and not _k.startswith("_"):
                _identity = False
                break
        if _identity:
            out.pop("policy_modifiers", None)
    # app20d (decision hardening): canonical strength + caveats
    _lim = out["headline"].get("limiting_reasons") or []
    _gate = out["headline"].get("confidence_gate")
    _strength = "clean"
    if _gate and str(_gate).lower() in ("weak", "no_verdict"):
        _strength = "weak"
    elif _lim:
        _strength = "with_caveats"
    out["headline"]["recommendation_strength"] = _strength
    out["headline"]["recommendation_caveats"] = list(_lim)
    # DSM state is diagnostic-only; canonical = pipeline recommendation
    _dsm = out.get("decision_state_machine") or {}
    _dsm_state = _dsm.get("state")
    _rec = out["headline"].get("recommendation")
    if _dsm_state and _rec:
        out["headline"]["_diagnostic_caveat"] = (
            "DSM state=" + str(_dsm_state) +
            " is diagnostic-only; canonical=" + str(_rec)
        )
    # app20e (add comparison_essentials): flat snapshot for table compare
    _hl = out.get("headline") or {}
    _ms = out.get("module_scores") or {}
    _risk = out.get("risk") or {}
    _dq = out.get("data_quality") or {}
    _mods_flat = {}
    for _m in ("profitability", "growth", "valuation",
               "financial_health", "momentum"):
        _entry = _ms.get(_m) or {}
        _mods_flat[_m] = _entry.get("score") if isinstance(_entry, dict) else None
    _mod_scores = [(k, v) for k, v in _mods_flat.items() if v is not None]
    _top_strength = None
    _top_weakness = None
    if _mod_scores:
        _sorted = sorted(_mod_scores, key=lambda x: -x[1])
        _top_strength = _sorted[0][0]
        _top_weakness = _sorted[-1][0]
    _peer = out.get("peer_context") or {}
    _peer_overall = _peer.get("overall") or {}
    _peer_sector = _peer.get("sector") or {}
    _sector_overall = _peer_sector.get("overall") or {}
    _rank_global = None
    _rank_sector = None
    # app44b: `rank` was renamed to `rank_in_session` (app44).
    # Read canonical with fallback for pre-app44 outputs.
    _peer_rank = _peer_overall.get("rank_in_session") or _peer_overall.get("rank")
    if isinstance(_peer_rank, int):
        _rank_global = str(_peer_rank) + "/" + str(_peer.get("universe_size") or "?")
    # app44b: same fallback for sector scope
    _sector_rank = _sector_overall.get("rank_in_session") or _sector_overall.get("rank")
    if isinstance(_sector_rank, int):
        _rank_sector = str(_sector_rank) + "/" + str(_peer_sector.get("universe_size") or "?")
    # P2-13: absolute coverage mean (independent from coverage_affected delta)
    _cov_values = []
    for _mname in ("profitability", "growth", "valuation",
                   "financial_health", "momentum"):
        _m_entry = (_ms or {}).get(_mname) if isinstance(_ms, dict) else None
        if isinstance(_m_entry, dict):
            _cv = _m_entry.get("coverage")
            if isinstance(_cv, (int, float)) and not isinstance(_cv, bool):
                _cov_values.append(float(_cv))
    _absolute_coverage_mean = (
        round(sum(_cov_values) / len(_cov_values), 4)
        if _cov_values else None
    )

    out["comparison_essentials"] = {
        "score": _hl.get("final_score"),
        "rank_global": _rank_global,
        "rank_sector": _rank_sector,
        "recommendation": _hl.get("recommendation"),
        "recommendation_strength": _hl.get("recommendation_strength"),
        "stars": _hl.get("stars"),
        "risk_level": _hl.get("risk_level"),
        "evidence_quality": _hl.get("evidence_quality"),
        "modules": _mods_flat,
        "data_trust": _dq.get("trust"),
        "top_strength": _top_strength,
        "top_weakness": _top_weakness,
        "absolute_coverage_mean": _absolute_coverage_mean,  # P2-13
    }
    # app21f (fix key_signals source): read from narrative directly
    _nar = result.get("narrative", {}) or {}
    if isinstance(_nar, str):
        _nar = {}
    _qual = {
        "strengths": _nar.get("strengths_text", []) or [],
        "weaknesses": _nar.get("weaknesses_text", []) or [],
        "key_risks": _nar.get("key_risks", []) or [],
        "key_opportunities": _nar.get("key_opportunities", []) or [],
    }
    _ks = []
    _max_per_bucket = 2  # app21k: reduced from 3
    for _item in (_qual.get("strengths") or [])[:_max_per_bucket]:
        _ks.append({
            "type": "positive",
            "source": "qualitative.strengths",
            "text": str(_item)[:120],
        })
    for _item in (_qual.get("key_opportunities") or [])[:_max_per_bucket]:
        _ks.append({
            "type": "opportunity",
            "source": "qualitative.key_opportunities",
            "text": str(_item)[:120],
        })
    for _item in (_qual.get("weaknesses") or [])[:_max_per_bucket]:
        _ks.append({
            "type": "negative",
            "source": "qualitative.weaknesses",
            "text": str(_item)[:120],
        })
    # app22a (fix key_signals source): type:risk bucket removed.
    # Rationale: its content (e.g. "leverage: 45.00/100 (سهم: 0.30)")
    # is fully available in risk.components; the source label
    # "qualitative.key_risks" was misleading (actual origin =
    # risk_components). Removing the bucket eliminates both
    # redundancy and label mismatch.
    out["key_signals"] = _ks
    # app20h (semantic linter): drop top-level placeholder-only keys
    # app378 (2026-10-16): contract-required keys are ALWAYS kept,
    # even when empty. Rationale: output_contract.MODE_PLUS_KEYS
    # declares them as required for Mode +; dropping an empty
    # dict triggers a spurious contract violation
    # (SE4-OC-post-002, discovered via app376 on minimal input).
    _PLACEHOLDER_STRINGS = ("not_computed", "not_implemented")
    _CONTRACT_REQUIRED_PLUS = {
        "metadata",
        "headline",
        "key_metrics",
        "module_scores",
        "decision_context",
        "risk",
        "derived_metrics",
        "real_economics",
    }
    _keys_to_drop = []
    for _k, _v in out.items():
        if _k in _CONTRACT_REQUIRED_PLUS:
            continue
        if _v is None:
            _keys_to_drop.append(_k)
        elif isinstance(_v, dict) and not _v:
            _keys_to_drop.append(_k)
        elif isinstance(_v, list) and not _v:
            _keys_to_drop.append(_k)
        elif isinstance(_v, str) and _v in _PLACEHOLDER_STRINGS:
            _keys_to_drop.append(_k)
    for _k in _keys_to_drop:
        out.pop(_k, None)
    # app21a (fix schema unknown keys)
    # app21b (remove qualitative)
    # app21c (remove trend top-level)
    # app21d: fold unit_map into metadata.units
    _um = out.pop("unit_map", None)
    if isinstance(_um, dict) and _um:
        _md = out.get("metadata")
        if isinstance(_md, dict):
            _md["units"] = _um
    # app21d (fold unit_map into metadata)
    # app21h_b (remove data_sufficiency_gate forward)
    # app21j (trim coverage_breakdown): only score/coverage/drivers needed
    _ms = out.get("module_scores") or {}
    if isinstance(_ms, dict):
        for _m_name, _entry in list(_ms.items()):
            if isinstance(_entry, dict):
                _entry.pop("coverage_breakdown", None)
    # app21j (trim coverage_breakdown)
    # app21k (reduce key_signals)
    # app21l (remove top drivers)
    # app21m (trim risk components): keep level, score, weighted_contribution
    _risk_blk = out.get("risk") or {}
    _rc = _risk_blk.get("components")
    if isinstance(_rc, dict):
        for _cname, _cdata in list(_rc.items()):
            if isinstance(_cdata, dict):
                _keep = ("level", "score", "weighted_contribution")
                for _k in list(_cdata.keys()):
                    if _k not in _keep:
                        _cdata.pop(_k, None)
    # app21m (trim risk components)
    # app22b (trim opportunity): drop when not_active (roadmap §7)
    _opp = out.get("opportunity")
    if isinstance(_opp, dict) and _opp.get("status") == "not_active":
        out.pop("opportunity", None)
    # app22b (trim opportunity)
    # app22c (trim data_sufficiency): keep status/decision_grade/blockers
    _ds = out.get("data_sufficiency")
    if isinstance(_ds, dict):
        _keep = ("status", "decision_grade", "blockers")
        for _k in list(_ds.keys()):
            if _k not in _keep:
                _ds.pop(_k, None)
    # app22c (trim data_sufficiency)
    # app22d (remove meta-notes): dev-facing keys in real_economics
    _re = out.get("real_economics")
    if isinstance(_re, dict):
        _re.pop("_canonical_source", None)
        _re.pop("_note", None)
    # app22d (remove meta-notes)
    # app23a (fix opportunity status): downgrade inconsistent active
    _opp2 = out.get("opportunity")
    if isinstance(_opp2, dict):
        if _opp2.get("status") == "active" and not _opp2.get("reasons"):
            _opp2["status"] = "diagnostic_only"
            _opp2["_status_note"] = (
                "downgraded from active: no reasons recorded"
            )
    # app23a (fix opportunity status)
    # app23b (cleanup sector by_module): drop empty by_module when not available
    _pc = out.get("peer_context")
    if isinstance(_pc, dict):
        _sec = _pc.get("sector")
        if isinstance(_sec, dict) and not _sec.get("available"):
            _sec.pop("by_module", None)
    # app23b (cleanup sector by_module)
    # app23c (add basis divergence note): clarify nominal vs real
    _md3 = out.get("metadata")
    if isinstance(_md3, dict):
        _md3["_basis_divergence_note"] = (
            "module_scores use nominal basis (per app11) for "
            "profitability/valuation/financial_health, and real-adjusted "
            "(inflation-deflated + log) for growth/momentum. "
            "risk.components use real (inflation-adjusted) ROE for "
            "structural gates. Therefore a module may score high while its "
            "risk component is critical — this is expected by design."
        )
    # app23c (add basis divergence note)
    # app_f125b (REVERT of app23d): prod/vol growth are NOT audit-only.
    # F-125b proved _build_trend_payload needs these 10 fields to
    # reconstruct the full 45-field input for downstream trend analysis.
    # Removing them caused 25% of stars and 5% of recommendations to
    # differ between 45-field input and 35-field reconstruction.
    # See FIS_INVESTIGATION_LOG.md F-125b.
    # app_f125b (REVERT of app23d) — end
    # app24a (add field authority): canonical field map for AI consumers
    _md24a = out.get("metadata")
    if isinstance(_md24a, dict):
        _md24a["canonical_field_authority"] = {
            "final_score":    {"source": "headline.final_score"},
            "risk_score":     {"source": "risk.score"},
            "risk_level":     {"source": "risk.level"},
            "recommendation": {"source": "headline.recommendation"},
            "stars":          {"source": "headline.stars"},
            "confidence":     {"source": "headline.confidence_score"},
            "module_score":   {"source": "module_scores.*.score"},
            "evidence_quality": {"source": "headline.evidence_quality"},
            "classification": {"source": "headline.classification"},
            "_note": "AI consumers should read the canonical source field. "
                     "Other representations (e.g. decision_grade, "
                     "comparison_essentials.score) are projections only."
        }
    # app24a (add field authority)
    # app24b (add risk basis trace): explain risk.level determination
    _risk24b = out.get("risk")
    if isinstance(_risk24b, dict):
        _lvl = _risk24b.get("level")
        _sc = _risk24b.get("score")
        _cmps = _risk24b.get("components") or {}
        _critical = []
        _high = []
        for _cn, _cd in _cmps.items():
            if not isinstance(_cd, dict):
                continue
            _clv = _cd.get("level")
            if _clv == "critical":
                _critical.append(_cn)
            elif _clv == "high":
                _high.append(_cn)
        _reason = "score-based"
        if _critical:
            _reason = "structural_gate_from_critical_component"
        elif _high:
            _reason = "structural_gate_from_high_component"
        _risk24b["level_trace"] = {
            "final_level": _lvl,
            "numeric_score": _sc,
            "critical_components": _critical,
            "high_components": _high,
            "reason": _reason,
            "note": "final_level = max(numeric_band, structural_floor). "
                    "A critical component does NOT imply overall critical; "
                    "the numeric score determines the base band."
        }
    # app24b (add risk basis trace)
    # app24c (insufficient data null): no misleading numeric values
    _tr24c = out.get("trend")
    if isinstance(_tr24c, dict) and _tr24c.get("status") in (
            "insufficient_data", "identical_data", "volatile"):
        _tr24c["score_slope"] = None
        _tr24c["score_delta_total"] = None
        _tr24c["acceleration"] = None
        _tr24c["_status_note"] = (
            "numeric fields nulled: status=" + str(_tr24c.get("status"))
        )
    _rt24c = out.get("rank_trajectory")
    if isinstance(_rt24c, dict) and _rt24c.get("status") in (
            "insufficient_data", "no_identity"):
        _rt24c["rank_delta"] = None
        _rt24c["percentile_delta"] = None
        _rt24c["rank_slope"] = None
        _rt24c["direction_score"] = None
    # app24c (insufficient data null)
    # app24d (comparison integrity): explicit validity contract
    _md24d = out.get("metadata")
    if isinstance(_md24d, dict):
        _pc24d = out.get("peer_context") or {}
        _sec24d = _pc24d.get("sector") or {}
        _ind24d = out.get("industry_resolution") or {}
        _ind_ok = (_ind24d.get("source") == "industry")
        _sec_ok = bool(_sec24d.get("available"))
        _conf = _md24d.get("config_hash")
        _univ = _pc24d.get("universe_size")
        # app231 / CMP-02: do NOT assert cross-artifact compatibility
        # without an actual comparison. A single-artifact projection
        # cannot confirm these five claims, so they default to None
        # (unknown) instead of the previous hardcoded True.
        _md24d["comparison_integrity"] = {
            "universe_size": _univ,
            "config_compatible": None,
            "model_version_compatible": None,
            "threshold_version_compatible": None,
            "weight_regime_compatible": None,
            "industry_profile_available": _ind_ok,
            "industry_adjusted_comparison": _ind_ok and _sec_ok,
            "source_period_compatible": None,
            "comparison_status": "UNKNOWN",
            "_note": (
                "app231 / CMP-02: cross-artifact flags are None (unknown); "
                "a single-artifact projection cannot assert them. Populate "
                "via a comparison layer before relying on these fields."
            ),
        }
        _md24d["ranking_validity"] = {
            "status": "VALID_CONDITIONAL",
            "valid_for": [
                "global_score_comparison",
                "selection_score_comparison",
            ],
            "not_valid_for": (
                [] if (_ind_ok and _sec_ok)
                else ["industry_adjusted_ranking"]
            ),
            "note": "Ranking is valid for global (universe-wide) "
                    "score comparison. Industry-adjusted ranking "
                    "requires per-sector industry profile."
        }
    # app24d (comparison integrity)
    # P1-01 / app217: emit decision_context (contract-required).
    # Mode A already sets this; Mode+ was missing it. The key
    # is a pure projection of result["decision_context"] — no
    # recomputation. When the source lacks it, emit an explicit
    # empty shape so contract validation sees the key.
    _dc = result.get("decision_context")
    if not isinstance(_dc, dict):
        _dc = {}
    out["decision_context"] = _dc

    # app21c: FINAL portfolio trim — last step, after all fields added.
    # Runs AFTER app23c (basis note), app24a (authority), app24d
    # (comparison integrity) have populated metadata. Strips them all.
    if for_portfolio:
        out, _trim_count = _apply_portfolio_trim(out)

    return make_serializable(out)

def build_comparison_batch(results: List[dict]) -> List[dict]:
    """
    DEPRECATED (ADR-001, P1).

    Peer computation has moved to orchestrator.analyze_portfolio_with_peer().
    This function is retained for backward compatibility with existing
    AI export flows only. Do NOT use in new code.

    Preferred path:
        from orchestrator import analyze_portfolio_with_peer
        results = analyze_portfolio_with_peer(stocks, inflation)
        # Each valid result now carries result["peer_diagnostic"]

    When this function is still valid:
        Only when you already have a list of L1 results and need peer
        context retroactively (e.g., loading historical _trend_ai.json
        files).
    """
    if not isinstance(results, list):
        return []
    try:
        from peer_engine import PeerEngine
    except ImportError as e:
        logger.error("peer_engine import failed: %s", e)
        return [
            build_ai_analytical_plus_report(r)
            for r in results if isinstance(r, dict)
        ]

    engine = PeerEngine()
    peer_ctx_map = engine.compute(results)

    out = []
    for r in results:
        if not isinstance(r, dict):
            continue
        meta = r.get("metadata") or {}
        sym = meta.get("symbol")
        ctx = peer_ctx_map.get(sym) if sym else None
        out.append(build_ai_analytical_plus_report(r, peer_context=ctx))
    return out

def build_ai_limited_report(result: dict) -> dict:
    """گزارش محدود برای مقایسه گروهی."""
    if not isinstance(result, dict):
        return {"symbol": "unknown", "error": "Invalid report structure"}

    decision_state = result.get("decision_state")
    if not isinstance(decision_state, dict) or not decision_state:
        return {"symbol": "unknown", "error": "decision_state missing or empty"}

    symbol = result.get("metadata", {}).get("symbol", "unknown")
    score = _clean_number(decision_state.get("final_score"))
    classification = result.get("classification", {}).get("label")
    recommendation = decision_state.get("display_recommendation")
    if recommendation == "" or recommendation is None:
        recommendation = None
    risk_level = decision_state.get("risk_level")
    confidence = _clean_number(result.get("confidence", {}).get("confidence_score"))
    decision_usable = decision_state.get("decision_usable")
    recommendation_source = decision_state.get("recommendation_source")

    drivers = decision_state.get("decision_drivers", {})
    strengths = drivers.get("strengths", [])[:3]
    weaknesses = drivers.get("weaknesses", [])[:3]
    watch = drivers.get("watch", [])[:2]

    return make_serializable({
        "symbol": symbol,
        "score": score,
        "classification": classification,
        "classification_status": CLASSIFICATION_STATUS,
        "recommendation": recommendation,
        "risk": risk_level,
        "confidence": confidence,
        "decision_usable": decision_usable,
        "recommendation_source": recommendation_source,
        "decision_context": build_decision_context(result),
        "strengths": strengths,
        "weaknesses": weaknesses,
        "watch": watch,
    })

# ======================= Utility Functions ========================
def wrap_text(text, max_width=60):
    lines = text.split('\n')
    wrapped = []
    for line in lines:
        if len(line) <= max_width:
            wrapped.append(line)
        else:
            words = line.split()
            cur = ""
            for w in words:
                if len(cur) + len(w) + 1 <= max_width:
                    cur += (" " if cur else "") + w
                else:
                    wrapped.append(cur)
                    cur = w
            if cur: wrapped.append(cur)
    return '\n'.join(wrapped)

# ======================= Field Definitions ========================
BIWEEKLY_FIELDS = ['price','pe','pe_industry','pb','ps_ratio','ev_ebit',
'momentum_1m','momentum_3m','momentum_6m','momentum_12m']
MONTHLY_FIELDS = ['revenue_growth_1m','revenue_growth_3m','revenue_growth_5m','revenue_growth_9m',
'prod_growth_1','prod_growth_2','prod_growth_3','prod_growth_4','prod_growth_5',
'sales_vol_growth_1','sales_vol_growth_2','sales_vol_growth_3',
'sales_vol_growth_4','sales_vol_growth_5',
'rev_growth_1','rev_growth_2','rev_growth_3','rev_growth_4','rev_growth_5']
STABLE_FIELDS = ['eps','dps','roe','roa','gross_margin_ttm','ttm_operating_margin',
'net_margin_ttm','p_fcf_company','debt_to_asset','interest_coverage_ratio',
'operating_margin_q','net_margin_q','operating_cash_to_revenue']

def _is_valid_stock_dict(obj) -> bool:
    if not isinstance(obj, dict):
        return False
    if 'metadata' in obj:
        return False
    if 'symbol' not in obj or not obj['symbol']:
        return False
    mandatory_candidates = ['price', 'pe', 'eps', 'roe', 'pb']
    if not any(key in obj and obj[key] is not None for key in mandatory_candidates):
        return False
    return True

def _is_trend_or_period_file(obj) -> bool:
    if isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict) and '_period_type' in item:
                return True
    if isinstance(obj, dict):
        if 'periods' in obj or '_period_type' in obj:
            return True
    return False

# =============================================================================
# ✅ PATCH-31 (ARCH-003 / Projection v2.2): Canonical entry point
# =============================================================================
def build_ai_intelligence_report(result: dict, lean: bool = False) -> dict:
    """
    Canonical single entry point for AI projection (Projection v2.2).

    Args:
        result: The backend result dict from orchestrator.
        lean:   If True, strips audit-heavy fields to reduce payload size
                for AI consumers. Default False preserves full payload.

    Audit-heavy fields stripped in lean mode:
        runtime_evidence, fallbacks, config_snapshot,
        decision_gate_trace, data_quality_warnings

    Contract:
        - Pure projection: does not recompute score
        - Deterministic: same input -> same output (except trace_id/timestamp)
        - Forward-compatible: internal delegates may change; API is stable
    """
    full = build_ai_stock_intelligence_report(result)

    if not lean:
        return full

    HEAVY_KEYS = (
        "runtime_evidence",
        "fallbacks",
        "config_snapshot",
        "decision_gate_trace",
        "data_quality_warnings",
    )
    lean_report = {k: v for k, v in full.items() if k not in HEAVY_KEYS}
    lean_report["_projection_mode"] = "lean"
    lean_report["_stripped_keys"] = list(HEAVY_KEYS)
    return lean_report

# =============================================================================
# app59: Canonical Competition Rank
# =============================================================================
def compute_competition_ranks(scores, precision=4):
    """
    Canonical competition ranking with precision-aware tie handling.

    Accepts:
        - dict {symbol: score}
        - list of (symbol, score) tuples
        - list of dicts {"symbol": ..., "score": ...}

    Returns:
        dict {symbol: rank}. Tied scores share the same rank; the
        next distinct score skips (1, 1, 3, 4, ...). rank=1 is best.

    Contract:
        - None / bool / non-finite scores are silently dropped.
        - Deterministic; ties are resolved identically.
        - Never raises (returns {} on unparsable input).
    """
    if scores is None:
        return {}

    entries = []
    if isinstance(scores, dict):
        for key, sc in scores.items():
            entries.append((key, sc))
    else:
        try:
            for it in scores:
                if isinstance(it, tuple) and len(it) == 2:
                    entries.append((it[0], it[1]))
                elif isinstance(it, dict):
                    entries.append((it.get("symbol"), it.get("score")))
        except TypeError:
            return {}

    cleaned = []
    for key, sc in entries:
        if key is None or sc is None:
            continue
        # Ranking accepts only actual numeric score values. Numeric strings,
        # booleans, non-finite values and values outside the Final Score
        # contract are rejected rather than silently coerced.
        if isinstance(sc, bool) or not isinstance(sc, (int, float)):
            continue
        f = float(sc)
        if not math.isfinite(f) or f < 0.0 or f > 100.0:
            continue
        cleaned.append((key, round(f, precision)))

    cleaned.sort(key=lambda x: (-x[1], str(x[0])))

    ranks = {}
    prev_sc = None
    rank = 0
    for i, (key, sc) in enumerate(cleaned):
        if prev_sc is None or sc != prev_sc:
            rank = i + 1
        ranks[key] = rank
        prev_sc = sc
    return ranks
# =============================================================================
# app60: Canonical Period-Slot Alignment
# =============================================================================
def align_scores_to_slots(scores_by_period, period_order, n_slots=5):
    """
    Align per-symbol scores to fixed slots (oldest -> newest).

    Args:
        scores_by_period: dict {symbol: {period_key: score}}
        period_order:     canonical ordered list of period keys
        n_slots:          number of slots (default 5)

    Returns:
        dict with keys:
          slots:    list of length n_slots (oldest first); None for empty
          per_slot: dict {slot_idx: {symbol: score}}
          labels:   dict mapping backward-compat names to slot indices:
                      "overall" (newest), "prev", "prev2", "prev3", "prev4"
                    values are int slot indices, or None if slot missing.

    Contract:
        - Filters empty/non-str period keys.
        - Dedups period_order (preserves first occurrence order).
        - Right-aligns: if fewer than n_slots periods exist, leading
          slots are None.
        - Symbols with no data in a slot are omitted from that slot.
    """
    if not isinstance(scores_by_period, dict):
        scores_by_period = {}
    if not isinstance(period_order, (list, tuple)):
        period_order = []
    try:
        n_slots = max(1, int(n_slots))
    except (TypeError, ValueError):
        n_slots = 5

    cleaned = []
    seen = set()
    for p in period_order:
        if isinstance(p, str) and p.strip() and p not in seen:
            seen.add(p)
            cleaned.append(p)

    last_n = cleaned[-n_slots:]
    slots = [None] * (n_slots - len(last_n)) + list(last_n)

    per_slot = {}
    for slot_idx, pname in enumerate(slots):
        if pname is None:
            per_slot[slot_idx] = {}
            continue
        bucket = {}
        for sym, d in scores_by_period.items():
            if isinstance(d, dict):
                v = d.get(pname)
                if v is not None:
                    bucket[sym] = v
        per_slot[slot_idx] = bucket

    def _slot_or_none(offset_from_end):
        idx = n_slots - 1 - offset_from_end
        return idx if idx >= 0 else None

    labels = {
        "overall": _slot_or_none(0),
        "prev":    _slot_or_none(1),
        "prev2":   _slot_or_none(2),
        "prev3":   _slot_or_none(3),
        "prev4":   _slot_or_none(4),
    }

    return {"slots": slots, "per_slot": per_slot, "labels": labels}



def safe_asksaveasfilename(parent=None, **kwargs):
    """Open the platform file-picker Save dialog.

    Keep Save As on the same native Tk file-dialog mechanism used by the
    Trend tab's "بارگذاری همه" action (FileManager.load_global_files uses
    filedialog.askopenfilenames).  Pydroid3/Android handles this picker more
    consistently than a hand-built Tk Toplevel dialog.  All callers
    (save-all, save-AI, Mode-A export, and single/global save) share this
    wrapper, while desktop behavior remains the standard Tk Save As dialog.
    """
    from tkinter import filedialog

    try:
        return filedialog.asksaveasfilename(parent=parent, **kwargs)
    except TypeError:
        # Some Tk/Pydroid builds reject an optional parent argument even
        # though the corresponding Open dialog works. Retry with the same
        # options minus parent, preserving the selected file type/name.
        retry_kwargs = dict(kwargs)
        retry_kwargs.pop("parent", None)
        return filedialog.asksaveasfilename(**retry_kwargs)
    except Exception as exc:
        logger.exception("Save file picker failed: %s", exc)
        return ""
