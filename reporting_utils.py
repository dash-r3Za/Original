# reporting_utils.py (v1.5 – Waterfall stage completeness + dedup transparency)
"""
توابع گزارش‌سازی و Projection برای Backend.

این توابع از GUI مستقل هستند و نباید به tkinter یا Presentation وابسته باشند.
- build_flag_audit: ساخت گزارش ممیزی پرچم‌ها
- build_score_waterfall: ساخت waterfall امتیاز از trace با مراحل کامل

v1.3:
- افزودن مراحل opportunity_booster و missing_data به waterfall حتی اگر not_active/بدون جریمه باشند
- افزودن stage ترکیبی dedup برای شفافیت اعمال Deduplication
- هماهنگی با pipeline تغییر یافته (ترتیب جدید مراحل)
"""


# ✅ F‑26: نسخه خود این فایل برای build_module_versions()
# app116: patch history (post-v1.3)
#   v1.3   baseline (B-12, PATCH-14, PATCH-15, PATCH-16 documented in body)
#   v1.4   + app112..app115 (after_dedup removal, fallback symmetry,
#          _waterfall_source marker, _audit_source marker)
#   v1.5   + app117..app119 (finalize stage in ORDERED_STAGES,
#          _ROUNDING_TOLERANCE constant, impact_unit doc)
MODULE_VERSION = "v1.5"
# app118 (F-4): fallback rounding tolerance. Used to distinguish
# "Rounding" from "Adjustment" when delta comes from score_pipeline
# (fallback path, not full_trace). Centralized for auditability.
_ROUNDING_TOLERANCE = 0.01
import math
from typing import Dict, Any, List, Optional

# ترتیب مراحل اصلی برای fallback – با هماهنگی با pipeline جدید
ORDERED_STAGES = [
    ("weighted_module_score", "weighted_module_score"),
    ("after_policy", "policy"),
    ("after_interaction", "interaction"),
    ("after_flags", "flags"),
    ("after_missing", "missing_data"),
    ("after_risk", "risk"),
    # app112 (F-2): 'after_dedup' removed — pipeline does not emit
    # score_pipeline["after_dedup"]. Dedup happens inside
    # FactorRegistry, not as a pipeline stage.
    ("after_growth_recovery", "growth_recovery"),
    ("after_opportunity_booster", "opportunity_booster"),
    ("after_constraint", "constraint"),
    # app117 (F-3): finalize stage — pipeline emits 'raw_final_score'
    # between constraint and final rounding. Without this entry the
    # rounding delta was folded into the final_score row.
    # CONTRACT-01 FIX: app147 emits after_finalize + after_canonical_gate
    # in score_pipeline; ORDERED_STAGES now reflects those steps so the
    # waterfall (fallback path) does not fold canonical_gate penalty
    # into final_score. The rounding step is now labelled "finalize".
    ("raw_final_score", "pre_finalize"),
    ("after_finalize", "finalize"),
    ("after_canonical_gate", "canonical_gate"),
    ("final_score", "final_score"),
]


def build_flag_audit(result: dict) -> dict:
    if not isinstance(result, dict):
        return {
            "flag_counts": {
                "total": 0, "positive": 0, "negative": 0,
                "informational": 0, "diagnostic": 0,
                "critical": 0, "major": 0, "minor": 0,
                "active_flags_count": 0,
            },
            "active_flags": [],
            "flag_inventory": [],
        }

    flags_raw = result.get("flags", [])
    if not isinstance(flags_raw, list):
        flags_raw = []

    positive = 0
    negative = 0
    informational = 0
    diagnostic = 0
    critical = 0
    major = 0
    minor = 0
    # B-12 FIX: diagnostic severity counters
    diag_critical = 0
    diag_major = 0
    diag_minor = 0

    active_flags = []
    flag_inventory = []

    for f in flags_raw:
        if not isinstance(f, dict):
            continue

        severity = f.get("severity", "minor")
        impact = f.get("impact")
        try:
            impact = float(impact)
        except (TypeError, ValueError):
            impact = 0.0
        if not math.isfinite(impact):
            impact = 0.0

        diagnostic_only = bool(f.get("diagnostic_only", False))

        if diagnostic_only:
            category = "diagnostic"
            diagnostic += 1
        elif severity == "positive":
            category = "positive"
            positive += 1
        elif severity in ("critical", "major", "minor") and impact != 0:
            category = "negative"
            negative += 1
        else:
            category = "informational"
            informational += 1

        # B-12 FIX: track diagnostic severity separately
        if diagnostic_only:
            if severity == "critical":
                diag_critical += 1
            elif severity == "major":
                diag_major += 1
            elif severity == "minor":
                diag_minor += 1
        else:
            if severity == "critical":
                critical += 1
            elif severity == "major":
                major += 1
            elif severity == "minor":
                minor += 1

        # impact_unit: از فیلد واقعی فلگ استفاده کن؛ در غیر این صورت percent (اگر غیرصفر) وگرنه None
        # app119 (F-7): fallback mirrors core_base.FlagItem.impact_unit
        # default ("percent"). Kept defensive because downstream
        # payloads may not preserve the field. Classified as
        # by-design in te_reporting_utils F-7 proof.
        impact_unit = f.get("impact_unit")
        if impact_unit is None and impact != 0:
            impact_unit = "percent"
        elif impact == 0:
            impact_unit = None

        if not diagnostic_only and severity != "positive":
            active_flags.append({
                "flag": f.get("flag"),
                "severity": severity,
                "impact": round(impact, 4),
                "reason": f.get("reason", ""),
                "source_field": f.get("source_field"),
                "dedup_factor": f.get("dedup_factor"),
                "diagnostic_only": diagnostic_only,
                "impact_unit": impact_unit,
                # PATCH-16: preserve flag state fields (ISSUE-02)
                "condition_status": f.get("condition_status", "UNKNOWN"),
                "decision_effect": f.get("decision_effect", "NONE"),
            })

        flag_inventory.append({
            "flag": f.get("flag"),
            "severity": severity,
            "impact": round(impact, 4),
            "reason": f.get("reason", ""),
            "diagnostic_only": diagnostic_only,
            "category": category,
            "source_field": f.get("source_field"),
            "dedup_factor": f.get("dedup_factor"),
            "impact_unit": impact_unit,
            # PATCH-14: preserve flag state fields from FlagItem (ISSUE-02)
            "condition_status": f.get("condition_status", "UNKNOWN"),
            "decision_effect": f.get("decision_effect", "NONE"),
        })

    sev_order = {"critical": 0, "major": 1, "minor": 2, "informational": 3}
    active_flags.sort(key=lambda x: (sev_order.get(x["severity"], 9), -abs(x.get("impact", 0))))

    total = len(flag_inventory)

    # PATCH-15: aggregate counts by decision_effect (ISSUE-02)
    decision_effect_counts = {}
    for _fi in flag_inventory:
        _de = _fi.get("decision_effect", "NONE")
        decision_effect_counts[_de] = decision_effect_counts.get(_de, 0) + 1

    return {
        # app115 (F-10): explicit audit source marker
        "_audit_source": "flags_inventory",
        "flag_counts": {
            "total": total,
            "positive": positive,
            "negative": negative,
            "informational": informational,
            "diagnostic": diagnostic,
            "critical": critical,
            "major": major,
            "minor": minor,
            "active_flags_count": len(active_flags),
            "diagnostic_severity_counts": {
                "critical": diag_critical,
                "major": diag_major,
                "minor": diag_minor,
            },
            "decision_effect_counts": decision_effect_counts,
            # app5: explicit decision-semantics counts. Previously the
            # diagnostic count was ambiguous (flags with diagnostic_only=True
            # are not all the same as flags that never influence decisions).
            "diagnostic_only": diagnostic,
            "decision_affecting": sum(
                1 for _f in flag_inventory
                if not _f.get("diagnostic_only", False)
                and _f.get("decision_effect", "NONE") != "NONE"
            ),
            "note": (
                "diagnostic_only = flags with diagnostic_only=True "
                "(no score/decision effect). "
                "decision_affecting = flags that changed star cap or "
                "recommendation (subset of non-diagnostic). "
                "informational = remaining non-diagnostic flags."
            ),
        },
        "active_flags": active_flags,
        "flag_inventory": flag_inventory,
    }


def build_score_waterfall(result: dict) -> list:
    """ساخت waterfall از full_trace به‌عنوان منبع اصلی reason/reason_code.
    
    ✅ v1.3: حذف fallback مصنوعی برای opportunity_booster و missing_data
    در صورت وجود full_trace، فقط مراحل موجود در trace نمایش داده می‌شوند.
    در صورت نبود full_trace، از score_pipeline با ORDERED_STAGES استفاده می‌شود.
    """
    if not isinstance(result, dict):
        return []

    # استفاده از full_trace در صورت وجود
    trace = result.get("full_trace", [])
    if isinstance(trace, list) and trace:
        waterfall = []
        for step in trace:
            if not isinstance(step, dict):
                waterfall.append({
                    "stage": "unknown",
                    "before": None,
                    "after": None,
                    "delta": None,
                    "reason": "Invalid step data (non-dict)",
                    "reason_code": "",
                    "factor_id": "",
                    "modifier_type": None,
                    "incomplete": True,
                })
                continue

            stage = step.get("stage", "unknown")
            before = step.get("before")
            after = step.get("after")
            delta = step.get("delta")

            before_num = None
            after_num = None
            delta_num = None
            incomplete = False

            try:
                if before is not None:
                    before_num = float(before)
                if after is not None:
                    after_num = float(after)
                if delta is not None:
                    delta_num = float(delta)
            except (TypeError, ValueError):
                incomplete = True
                before_num = after_num = delta_num = None

            if not incomplete and after_num is None:
                incomplete = True

            waterfall.append({
                "stage": stage,
                "before": round(before_num, 4) if before_num is not None else None,
                "after": round(after_num, 4) if after_num is not None else None,
                "delta": round(delta_num, 4) if delta_num is not None else None,
                "reason": step.get("reason", "") if not incomplete else step.get("reason", "Invalid or missing step data"),
                "reason_code": step.get("reason_code", ""),
                "factor_id": step.get("factor_id", ""),
                "modifier_type": step.get("modifier_type"),
                "incomplete": incomplete,
                # app114b (F-6): explicit source path marker
                "_waterfall_source": "full_trace",
            })

        # ✅ v1.3: حذف fallback مصنوعی
        # فقط مراحل موجود در full_trace نمایش داده می‌شوند
        return waterfall

    # fallback به score_pipeline وقتی full_trace موجود نیست
    sp = result.get("score_pipeline", {})
    if not isinstance(sp, dict):
        sp = {}

    ordered_stages = ORDERED_STAGES

    sp_present = []
    for key, stage_name in ordered_stages:
        val = sp.get(key)
        if isinstance(val, bool):
            continue
        try:
            numeric = float(val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(numeric):
            continue

        sp_present.append({
            "key": key,
            "stage": stage_name,
            "value": numeric,
            "reason": sp.get("reason", ""),
            "factor_id": sp.get("factor_id", stage_name.upper()),
        })

    if not sp_present:
        return []

    present_keys = {item["key"] for item in sp_present}
    waterfall = []

    for item in sp_present:
        current_idx = next(
            (i for i, (k, _) in enumerate(ordered_stages) if k == item["key"]),
            None,
        )

        before = None
        incomplete = False

        if current_idx is not None:
            prev_item = None
            j = current_idx - 1
            while j >= 0:
                prev_key = ordered_stages[j][0]
                if prev_key in present_keys:
                    prev_item = next(p for p in sp_present if p["key"] == prev_key)
                    break
                j -= 1

            if prev_item is not None:
                before = prev_item["value"]
                missing_between = any(
                    ordered_stages[k][0] not in present_keys
                    for k in range(j + 1, current_idx)
                )
                incomplete = missing_between

        after = item["value"]
        delta = round(after - before, 4) if before is not None else None

        if item["key"] == "final_score":
            incomplete = False
            if delta is not None and abs(delta) < _ROUNDING_TOLERANCE:
                item["reason"] = "Rounding"
            else:
                item["reason"] = "Adjustment"
            item["factor_id"] = "FINALIZE"

        waterfall.append({
            "stage": item["stage"],
            "before": round(before, 4) if before is not None else None,
            "after": round(after, 4),
            "delta": delta,
            "reason": item["reason"],
            # app113 (F-5): symmetric with full_trace path
            "reason_code": "FALLBACK",
            "factor_id": item["factor_id"],
            "modifier_type": "absolute",
            "incomplete": incomplete,
            # app114b (F-6): explicit source path marker
            "_waterfall_source": "fallback",
        })

    # ✅ v1.3: حذف fallback مصنوعی برای opportunity_booster
    # فقط مراحل موجود در score_pipeline نمایش داده می‌شوند

    return waterfall