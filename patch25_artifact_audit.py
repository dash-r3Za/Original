"""PATCH25 cross-artifact integrity audit for FIS Trend AI / Summary / Mode A.

Read-only: never mutates source artifacts and never changes scoring.
"""
from __future__ import annotations
import json
import os
import re
from collections import Counter
from typing import Any, Dict, List, Optional
from mode_a_score_attribution import build_mode_a_score_attribution
from output_contract import validate_output
from patch24_integrity import override_record

MODULE_VERSION = "v1.0.1-PATCH25-M-OBSERVED-SEQUENCE"
SCORING_EFFECT = False


def _read(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            value = json.load(fh)
        return value if isinstance(value, dict) else None
    except Exception:
        return None


def _m_ordinal(label: Any) -> Optional[int]:
    if not isinstance(label, str):
        return None
    match = re.fullmatch(r"M([1-9][0-9]{0,2})", label.strip())
    return int(match.group(1)) if match else None


def _trend_periods(trend: dict) -> List[dict]:
    periods = trend.get("periods")
    return [p for p in periods if isinstance(p, dict)] if isinstance(periods, list) else []


def _period_hash(period: dict) -> Optional[str]:
    meta = period.get("metadata") if isinstance(period.get("metadata"), dict) else {}
    value = meta.get("input_hash")
    if value:
        return value
    manifest = period.get("runtime_manifest")
    return manifest.get("input_hash") if isinstance(manifest, dict) else None


def _period_score(period: dict) -> Optional[float]:
    for key in ("final_score_canonical", "final_score"):
        value = period.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    snapshot = period.get("score_snapshot")
    if isinstance(snapshot, dict):
        value = snapshot.get("final_score")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def _sequence_audit(labels: List[str]) -> dict:
    duplicates = sorted({x for x in labels if labels.count(x) > 1})
    ordinals = [_m_ordinal(x) for x in labels]
    numeric = [x for x in ordinals if x is not None]
    order_violation = any(numeric[i] > numeric[i + 1] for i in range(len(numeric) - 1))
    label_discontinuities = []
    if numeric and not order_violation:
        label_discontinuities = [
            {"from": f"M{a}", "to": f"M{b}",
             "skipped_labels": [f"M{i}" for i in range(a + 1, b)]}
            for a, b in zip(numeric, numeric[1:]) if b - a > 1
        ]
    invalid = [x for x in labels if not (x == "M" or _m_ordinal(x) is not None)]
    return {
        "labels": labels,
        "duplicate_periods": duplicates,
        "order_violation": order_violation,
        "invalid_periods": invalid,
        "missing_periods_between_observed": [],
        "label_discontinuities_ignored": label_discontinuities,
        "status": "INVALID" if duplicates or order_violation or invalid else "PASS",
        "contract": "MONTHLY_ORDINAL_PERIOD_CONTRACT_v1.1.0; compact available observations, preserve original labels",
    }


def audit_artifact_directory(directory: str) -> dict:
    summaries, trends, mode_a = {}, {}, {}
    for name in os.listdir(directory):
        path = os.path.join(directory, name)
        if not os.path.isfile(path) or not name.lower().endswith(".json"):
            continue
        if name.endswith("_analysis_summary.json"):
            symbol = name[:-len("_analysis_summary.json")]
            value = _read(path)
            if value is not None:
                summaries[symbol] = value
        elif name.endswith("_trend_ai.json"):
            symbol = name[:-len("_trend_ai.json")]
            value = _read(path)
            if value is not None:
                trends[symbol] = value
        elif name.startswith("out_A_"):
            symbol = name[len("out_A_"):-len(".json")]
            value = _read(path)
            if value is not None:
                mode_a[symbol] = value

    paired = sorted(set(summaries) & set(trends))
    symbol_rows = {}
    summary_trend_score_mismatch = []
    summary_trend_hash_mismatch = []
    summary_trend_session_mismatch = []
    rank_period_mismatch = []
    legacy_builds = []
    trend_period_gaps = []
    for symbol in paired:
        summary, trend = summaries[symbol], trends[symbol]
        state = summary.get("current_state") if isinstance(summary.get("current_state"), dict) else {}
        smeta = summary.get("trend_metadata") if isinstance(summary.get("trend_metadata"), dict) else {}
        tmeta = trend.get("metadata") if isinstance(trend.get("metadata"), dict) else {}
        score_period = state.get("score_period_key") or (summary.get("analysis_scope") or {}).get("current_period")
        rank_period = state.get("rank_period_key")
        score = state.get("score")
        periods = _trend_periods(trend)
        labels = [str(p.get("period") or "") for p in periods]
        seq = _sequence_audit(labels)
        period_by_label = {str(p.get("period")): p for p in periods if p.get("period")}
        current_period = period_by_label.get(score_period)
        trend_score = _period_score(current_period) if current_period else None
        score_delta = (round(float(score) - trend_score, 8)
                       if isinstance(score, (int, float)) and trend_score is not None else None)
        score_match = score_delta is not None and abs(score_delta) <= 0.01
        if score_delta is not None and not score_match:
            summary_trend_score_mismatch.append(symbol)
        shash, thash = smeta.get("config_hash"), tmeta.get("config_hash")
        hash_match = bool(shash and thash and shash == thash)
        if not hash_match:
            summary_trend_hash_mismatch.append(symbol)
        ssessions = set(smeta.get("session_ids_seen") or [])
        tsessions = set(tmeta.get("session_ids_seen") or [])
        session_match = bool(ssessions and tsessions and ssessions == tsessions)
        if not session_match:
            summary_trend_session_mismatch.append(symbol)
        rank_aligned = bool(score_period and rank_period and score_period == rank_period)
        if not rank_aligned:
            rank_period_mismatch.append(symbol)
        runtime = tmeta.get("runtime_manifest") if isinstance(tmeta.get("runtime_manifest"), dict) else {}
        build_id = runtime.get("system_build_id") or tmeta.get("system_build_id")
        if build_id and "PATCH23" in str(build_id):
            legacy_builds.append(symbol)
        if seq["status"] == "GAPPED":
            trend_period_gaps.append(symbol)
        symbol_rows[symbol] = {
            "score_period_key": score_period,
            "rank_period_key": rank_period,
            "rank_period_alignment": "ALIGNED" if rank_aligned else "MISMATCH_OR_UNKNOWN",
            "summary_score": score,
            "trend_score_at_score_period": trend_score,
            "score_delta": score_delta,
            "summary_trend_score_match": score_match if score_delta is not None else None,
            "config_hash_match": hash_match,
            "session_ids_match": session_match,
            "trend_build_id": build_id,
            "period_sequence": seq,
        }

    out_a_rows = {}
    out_a_matched = []
    out_a_period_missing = []
    out_a_hash_mismatch = []
    out_a_score_mismatch = []
    out_a_semantic_invalid = []
    out_a_module_reconstruction_failed = []
    for symbol, artifact in sorted(mode_a.items()):
        trend = trends.get(symbol)
        periods = _trend_periods(trend) if trend else []
        period_key = ((artifact.get("input_data") or {}).get("period_key")
                      if isinstance(artifact.get("input_data"), dict) else None)
        matched_period = next((p for p in periods if p.get("period") == period_key), None)
        a_runtime = artifact.get("runtime_manifest") if isinstance(artifact.get("runtime_manifest"), dict) else {}
        a_hash = a_runtime.get("input_hash")
        t_hash = _period_hash(matched_period) if matched_period else None
        hash_match = bool(a_hash and t_hash and a_hash == t_hash)
        a_score = ((artifact.get("score_attribution") or {}).get("final_score")
                   if isinstance(artifact.get("score_attribution"), dict) else None)
        t_score = _period_score(matched_period) if matched_period else None
        delta = (round(float(a_score) - t_score, 8)
                 if isinstance(a_score, (int, float)) and t_score is not None else None)
        score_match = delta is not None and abs(delta) <= 0.01
        if matched_period and hash_match and score_match:
            out_a_matched.append(symbol)
        if not matched_period:
            out_a_period_missing.append(symbol)
        elif not hash_match:
            out_a_hash_mismatch.append(symbol)
        elif delta is not None and not score_match:
            out_a_score_mismatch.append(symbol)
        validation = artifact.get("output_contract_validation") if isinstance(artifact.get("output_contract_validation"), dict) else {}
        semantic_ok = validation.get("semantic_ok")
        if semantic_ok is False:
            out_a_semantic_invalid.append(symbol)
        attribution = artifact.get("score_attribution") if isinstance(artifact.get("score_attribution"), dict) else {}
        module_recon = attribution.get("module_reconstruction") if isinstance(attribution.get("module_reconstruction"), dict) else {}
        if module_recon.get("passed") is False:
            out_a_module_reconstruction_failed.append(symbol)
        # Non-destructive PATCH25 re-projection: verifies whether the current
        # source artifact becomes semantically valid under the corrected
        # exact-precision attribution projector and domain enum contract.
        projected = build_mode_a_score_attribution(artifact)
        projected_artifact = dict(artifact)
        projected_artifact["score_attribution"] = projected
        projected_validation = validate_output(projected_artifact, mode="A", strict_semantics=True)
        out_a_rows[symbol] = {
            "period_key": period_key,
            "period_exists_in_trend": matched_period is not None,
            "input_hash_match": hash_match,
            "mode_a_input_hash": a_hash,
            "trend_period_input_hash": t_hash,
            "mode_a_score": a_score,
            "trend_period_score": t_score,
            "score_delta": delta,
            "semantic_ok": semantic_ok,
            "semantic_issues": validation.get("semantic_issues", []),
            "module_reconstruction": module_recon,
            "patch25_reprojected_attribution_status": projected.get("status"),
            "patch25_reprojected_module_reconstruction": projected.get("module_reconstruction"),
            "patch25_reprojected_semantic_ok": projected_validation.get("semantic_ok"),
            "patch25_reprojected_semantic_issues": projected_validation.get("semantic_issues", []),
        }

    def _nested(obj, path, default=None):
        value = obj
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
            if value is None:
                return default
        return value

    summary_diagnostics = {
        "history_status_counts": dict(Counter(str(_nested(x, "output_integrity.history_coverage.status", "UNKNOWN")) for x in summaries.values())),
        "trend_eligibility_counts": dict(Counter(str(_nested(x, "output_integrity.history_coverage.trend_eligibility.status", "UNKNOWN")) for x in summaries.values())),
        "recommendation_counts": dict(Counter(str(_nested(x, "current_state.recommendation", "NONE")) for x in summaries.values())),
        "classification_counts": dict(Counter(str(_nested(x, "current_state.classification", "UNKNOWN")) for x in summaries.values())),
        "risk_level_counts": dict(Counter(str(_nested(x, "current_state.risk_level", "UNKNOWN")) for x in summaries.values())),
        "decision_trust_counts": dict(Counter(str(_nested(x, "current_state.decision_trust_level", "UNKNOWN")) for x in summaries.values())),
        "improvement_quality_counts": dict(Counter(str(_nested(x, "improvement_quality.overall", "UNKNOWN")) for x in summaries.values())),
        "fundamental_improvement_support_counts": dict(Counter(str(_nested(x, "improvement_quality.fundamental_support", "UNKNOWN")) for x in summaries.values())),
        "score_fundamental_gap_flag_count": sum(bool(_nested(x, "fundamental_reality_check.score_vs_fundamentals.flag", False)) for x in summaries.values()),
        "score_up_but_fundamentals_chronic_weak_count": sum(
            _nested(x, "fundamental_reality_check.score_vs_fundamentals.score_trend") == "up"
            and _nested(x, "fundamental_reality_check.score_vs_fundamentals.fundamental_trend") == "chronic_weak"
            for x in summaries.values()),
        "momentum_key_metric_issue_symbols": [s for s, x in sorted(summaries.items()) if (_nested(x, "key_metrics_trust.issues_found", 0) or 0) > 0],
        "momentum_key_metric_issue_count": sum(_nested(x, "key_metrics_trust.issues_found", 0) or 0 for x in summaries.values()),
        "index_trust_counts": dict(Counter(str(_nested(x, "vs_index.trust_level", "UNKNOWN")) for x in summaries.values())),
        "gold_trust_counts": dict(Counter(str(_nested(x, "vs_gold.status", "UNKNOWN")) for x in summaries.values())),
        "attribution_period_counts": {
            key: sum((_nested(x, f"output_integrity.attribution_integrity.counts.{key}", 0) or 0) for x in summaries.values())
            for key in ("high", "medium", "low", "invalid", "unavailable")
        },
        "decision_override_status_counts": dict(Counter(
            ("CONTRACT_AMBIGUITY" if str(raw.get("_contract_status") or "").upper() == "CONTRACT_AMBIGUITY" else "CANONICAL_CANDIDATE")
            for trend in trends.values()
            for period in _trend_periods(trend)
            for raw in ((period.get("decision_overrides") or []) + ((period.get("headline") or {}).get("decision_overrides") or []))
            if isinstance(raw, dict)
        )),
        "decision_override_contract_ambiguity_symbols": sorted({
            symbol for symbol, trend in trends.items()
            for period in _trend_periods(trend)
            for raw in ((period.get("decision_overrides") or []) + ((period.get("headline") or {}).get("decision_overrides") or []))
            if isinstance(raw, dict) and str(raw.get("_contract_status") or "").upper() == "CONTRACT_AMBIGUITY"
        }),
    }

    out_a_diagnostics = {
        "pit_eligibility_counts": dict(Counter(str(_nested(x, "data_sufficiency.pit_eligibility", "UNKNOWN")) for x in mode_a.values())),
        "inflation_provenance_counts": dict(Counter(str(_nested(x, "runtime_manifest.annual_inflation_provenance_status", "UNKNOWN")) for x in mode_a.values())),
        "cfo_period_alignment_counts": dict(Counter(str(_nested(x, "data_pipeline.normalized.lineage_trace.operating_cash_to_revenue.period_alignment_status", "UNKNOWN")) for x in mode_a.values())),
        "roe_consistency_counts": dict(Counter(str(_nested(x, "data_pipeline.normalized.roe_consistency_audit.status", "UNKNOWN")) for x in mode_a.values())),
        "pit_missing_field_counts": dict(Counter(
            field for x in mode_a.values()
            for field in (_nested(x, "data_sufficiency.pit_missing_fields", []) or [])
        )),
    }

    return {
        "schema": "FIS_PATCH25_ARTIFACT_COHERENCE_AUDIT/v1",
        "module_version": MODULE_VERSION,
        "scoring_effect": SCORING_EFFECT,
        "directory": os.path.basename(os.path.normpath(directory)),
        "counts": {
            "analysis_summary": len(summaries),
            "trend_ai": len(trends),
            "out_A": len(mode_a),
            "summary_trend_pairs": len(paired),
        },
        "summary_trend": {
            "score_mismatch_symbols": summary_trend_score_mismatch,
            "config_hash_mismatch_symbols": summary_trend_hash_mismatch,
            "session_id_mismatch_symbols": summary_trend_session_mismatch,
            "rank_score_period_mismatch_symbols": rank_period_mismatch,
            "legacy_patch23_build_symbols": legacy_builds,
            "gapped_history_symbols": trend_period_gaps,
            "per_symbol": symbol_rows,
        },
        "summary_diagnostics": summary_diagnostics,
        "out_A_diagnostics": out_a_diagnostics,
        "out_A": {
            "hash_and_score_matched_symbols": out_a_matched,
            "period_missing_from_trend_symbols": out_a_period_missing,
            "input_hash_mismatch_symbols": out_a_hash_mismatch,
            "score_mismatch_with_same_hash_symbols": out_a_score_mismatch,
            "semantic_invalid_symbols": out_a_semantic_invalid,
            "module_reconstruction_failed_symbols": out_a_module_reconstruction_failed,
            "patch25_reprojection_semantic_pass_symbols": [s for s, row in out_a_rows.items() if row.get("patch25_reprojected_semantic_ok") is True],
            "patch25_reprojection_semantic_fail_symbols": [s for s, row in out_a_rows.items() if row.get("patch25_reprojected_semantic_ok") is False],
            "per_symbol": out_a_rows,
        },
        "interpretation": {
            "matching_rule": "Compare Mode A to Trend only when symbol and exact M period match; require exact input_hash match before comparing scores.",
            "history_rule": "Available M observations are analyzed consecutively; original labels are retained for audit.",
            "authority": "SHADOW_ONLY; this audit does not authorize ranking or trading.",
        },
    }


def audit_and_write(directory: str, output_path: Optional[str] = None) -> dict:
    report = audit_artifact_directory(directory)
    if output_path:
        with open(output_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    return report
