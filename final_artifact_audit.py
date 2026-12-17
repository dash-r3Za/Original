"""Final read-only coherence audit for FIS Summary / Trend AI / Mode-A outputs.

This module does not modify artifacts or scoring. It verifies period identity,
input hash, score, session and release-build consistency across projections.
"""
from __future__ import annotations
import json, os
from collections import Counter
from typing import Any

EXPECTED_BUILD_ID = "FIS-54.0.0-BUILD-20261216-R1.4B2.13-FINAL-SHADOW"
MODULE_VERSION = "v1.2.1-B2.10-PARENT-RUN-CALCHASH-AUDIT"


def _read(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else None
    except Exception:
        return None


def _nested(d, path, default=None):
    x = d
    for part in path.split("."):
        x = x.get(part) if isinstance(x, dict) else None
        if x is None:
            return default
    return x


def _score(obj):
    if not isinstance(obj, dict): return None
    for k in ("final_score_canonical", "final_score"):
        v = obj.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool): return float(v)
    snap = obj.get("score_snapshot")
    if isinstance(snap, dict):
        v = snap.get("final_score")
        if isinstance(v, (int, float)) and not isinstance(v, bool): return float(v)
    return None


def _hash(obj):
    if not isinstance(obj, dict): return None
    m = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    r = obj.get("runtime_manifest") if isinstance(obj.get("runtime_manifest"), dict) else {}
    return m.get("input_hash") or r.get("input_hash")


def audit_directory(directory: str) -> dict:
    summaries, trends, mode_a = {}, {}, {}
    for name in os.listdir(directory):
        path = os.path.join(directory, name)
        if not os.path.isfile(path) or not name.lower().endswith(".json"):
            continue
        if name.endswith("_analysis_summary.json"):
            s = name[:-len("_analysis_summary.json")]; v = _read(path)
            if v is not None: summaries[s] = v
        elif name.endswith("_trend_ai.json"):
            s = name[:-len("_trend_ai.json")]; v = _read(path)
            if v is not None: trends[s] = v
        elif name.startswith("out_A_"):
            s = name[len("out_A_"):-len(".json")]; v = _read(path)
            if v is not None: mode_a[s] = v

    pairs = sorted(set(summaries) & set(trends))
    summary_rows, summary_score_mismatch, summary_config_mismatch = {}, [], []
    summary_session_mismatch, rank_period_mismatch = [], []
    summary_run_id_mismatch, summary_calculation_hash_mismatch = [], []
    summary_parent_run_mismatch, summary_identity_incomplete = [], []
    stale_trend_build, stale_summary_patch = [], []
    history_counts = Counter()
    for s in pairs:
        sm, tr = summaries[s], trends[s]
        cs = sm.get("current_state") if isinstance(sm.get("current_state"), dict) else {}
        tm = tr.get("metadata") if isinstance(tr.get("metadata"), dict) else {}
        smtm = sm.get("trend_metadata") if isinstance(sm.get("trend_metadata"), dict) else {}
        periods = [p for p in tr.get("periods", []) if isinstance(p, dict)] if isinstance(tr.get("periods"), list) else []
        score_key = cs.get("score_period_key") or _nested(sm, "analysis_scope.current_period")
        rank_key = cs.get("rank_period_key")
        target = next((p for p in periods if p.get("period") == score_key), None)
        sscore = cs.get("score")
        tscore = _score(target)
        delta = round(float(sscore) - tscore, 8) if isinstance(sscore, (int,float)) and tscore is not None else None
        score_ok = delta is not None and abs(delta) <= .01
        if not score_ok: summary_score_mismatch.append(s)
        cfg_ok = bool(smtm.get("config_hash") and smtm.get("config_hash") == tm.get("config_hash"))
        if not cfg_ok: summary_config_mismatch.append(s)
        sess_ok = bool(set(smtm.get("session_ids_seen") or []) and
                       set(smtm.get("session_ids_seen") or []) == set(tm.get("session_ids_seen") or []))
        if not sess_ok: summary_session_mismatch.append(s)
        rank_ok = bool(score_key and rank_key and score_key == rank_key)
        if not rank_ok: rank_period_mismatch.append(s)
        rtm = tm.get("runtime_manifest") if isinstance(tm.get("runtime_manifest"), dict) else {}
        trm = target.get("runtime_manifest") if isinstance(target, dict) and isinstance(target.get("runtime_manifest"), dict) else rtm
        sp = sm.get("provenance") if isinstance(sm.get("provenance"), dict) else {}
        srm = sm.get("runtime_manifest") if isinstance(sm.get("runtime_manifest"), dict) else {}
        summary_run_id = sp.get("analysis_run_id") or srm.get("analysis_run_id") or sm.get("analysis_run_id")
        trend_run_id = trm.get("analysis_run_id") or (target.get("analysis_run_id") if isinstance(target, dict) else None)
        summary_parent_id = sp.get("parent_analysis_run_id") or srm.get("parent_analysis_run_id") or sm.get("parent_analysis_run_id")
        trend_parent_id = trm.get("parent_analysis_run_id") or (target.get("parent_analysis_run_id") if isinstance(target, dict) else None)
        summary_calculation_hash = sp.get("calculation_hash") or srm.get("calculation_hash")
        trend_calculation_hash = trm.get("calculation_hash") or (target.get("calculation_hash") if isinstance(target, dict) else None)
        run_id_match = bool(summary_run_id and trend_run_id and summary_run_id == trend_run_id)
        calculation_hash_match = bool(summary_calculation_hash and trend_calculation_hash and summary_calculation_hash == trend_calculation_hash)
        parent_run_match = (summary_parent_id == trend_parent_id) if (summary_parent_id or trend_parent_id) else None
        if summary_run_id and trend_run_id and not run_id_match:
            summary_run_id_mismatch.append(s)
        if summary_calculation_hash and trend_calculation_hash and not calculation_hash_match:
            summary_calculation_hash_mismatch.append(s)
        if parent_run_match is False:
            summary_parent_run_mismatch.append(s)
        identity_status = (
            "PARENT_LINKED" if run_id_match and calculation_hash_match and parent_run_match is True else
            "LOCAL_TRACEABLE" if run_id_match and calculation_hash_match and parent_run_match is None else
            "MISMATCH" if (summary_run_id and trend_run_id and not run_id_match) or
                           (summary_calculation_hash and trend_calculation_hash and not calculation_hash_match) or
                           parent_run_match is False else "INCOMPLETE"
        )
        if identity_status == "INCOMPLETE":
            summary_identity_incomplete.append(s)
        build = rtm.get("system_build_id") or tm.get("system_build_id")
        if build != EXPECTED_BUILD_ID: stale_trend_build.append(s)
        release_patch = _nested(sm, "output_integrity.release_patch")
        if release_patch != "FINAL": stale_summary_patch.append(s)
        hstatus = _nested(sm, "output_integrity.history_coverage.status", "UNKNOWN")
        history_counts[str(hstatus)] += 1
        labels = [p.get("period") for p in periods]
        summary_rows[s] = {
            "score_period_key": score_key, "rank_period_key": rank_key,
            "rank_period_aligned": rank_ok, "summary_score": sscore,
            "trend_score_at_score_period": tscore, "score_delta": delta,
            "summary_trend_score_match": score_ok, "config_hash_match": cfg_ok,
            "session_ids_match": sess_ok,
            "summary_analysis_run_id": summary_run_id, "trend_analysis_run_id": trend_run_id,
            "analysis_run_id_match": run_id_match,
            "summary_parent_analysis_run_id": summary_parent_id,
            "trend_parent_analysis_run_id": trend_parent_id,
            "parent_analysis_run_id_match": parent_run_match,
            "summary_calculation_hash": summary_calculation_hash,
            "trend_calculation_hash": trend_calculation_hash,
            "calculation_hash_match": calculation_hash_match,
            "identity_linkage_status": identity_status,
            "trend_build_id": build,
            "expected_build_id": EXPECTED_BUILD_ID,
            "summary_release_patch": release_patch,
            "history_status": hstatus, "trend_periods": labels,
        }

    out_rows = {}
    out_missing_period, out_hash_mismatch, out_score_mismatch = [], [], []
    out_period_vs_summary, out_stale_build = [], []
    out_score_equals_summary_current, out_score_equals_other_period = [], []
    out_semantic_invalid, out_reprojected_pass = [], []
    for s, a in sorted(mode_a.items()):
        tr, sm = trends.get(s), summaries.get(s)
        periods = [p for p in tr.get("periods", []) if isinstance(p, dict)] if isinstance(tr, dict) and isinstance(tr.get("periods"), list) else []
        key = _nested(a, "input_data.period_key")
        match = next((p for p in periods if p.get("period") == key), None)
        a_runtime = a.get("runtime_manifest") if isinstance(a.get("runtime_manifest"), dict) else {}
        a_hash = a_runtime.get("input_hash") or _nested(a, "runtime_evidence.input_hash")
        p_hash = _hash(match) if match else None
        hash_ok = bool(a_hash and p_hash and a_hash == p_hash)
        a_score = _score(a) or _nested(a, "score_attribution.final_score")
        p_score = _score(match) if match else None
        delta = round(float(a_score)-p_score, 8) if isinstance(a_score,(int,float)) and p_score is not None else None
        score_ok = delta is not None and abs(delta) <= .01
        summary_key = _nested(sm, "current_state.score_period_key") if sm else None
        summary_score = _nested(sm, "current_state.score") if sm else None
        same_as_summary_period = bool(key and summary_key and key == summary_key)
        equals_summary_current = (
            isinstance(a_score, (int, float)) and isinstance(summary_score, (int, float))
            and abs(float(a_score) - float(summary_score)) <= .01
        )
        if equals_summary_current and not same_as_summary_period:
            out_score_equals_summary_current.append(s)
        matching_other = [str(p.get("period")) for p in periods
                          if p.get("period") != key and _score(p) is not None
                          and isinstance(a_score, (int, float))
                          and abs(float(a_score) - _score(p)) <= .01]
        if matching_other:
            out_score_equals_other_period.append(s)
        if not match: out_missing_period.append(s)
        if match and not hash_ok: out_hash_mismatch.append(s)
        if match and not score_ok: out_score_mismatch.append(s)
        if sm and not same_as_summary_period: out_period_vs_summary.append(s)
        build = a_runtime.get("system_build_id")
        if build != EXPECTED_BUILD_ID: out_stale_build.append(s)
        semantic = _nested(a, "output_contract_validation.semantic_ok")
        if semantic is False: out_semantic_invalid.append(s)
        # Read-only re-projection under the corrected PATCH25 attribution contract.
        reproj_status = None
        reproj_ok = None
        try:
            from mode_a_score_attribution import build_mode_a_score_attribution
            from output_contract import validate_output
            projected = build_mode_a_score_attribution(a)
            pa = dict(a); pa["score_attribution"] = projected
            v = validate_output(pa, mode="A", strict_semantics=True)
            reproj_status = projected.get("status")
            reproj_ok = v.get("semantic_ok")
            if reproj_ok is True: out_reprojected_pass.append(s)
        except Exception as exc:
            reproj_status = "ERROR:" + type(exc).__name__
            reproj_ok = False
        out_rows[s] = {
            "mode_a_period_key": key, "summary_current_period_key": summary_key,
            "period_exists_in_trend": match is not None,
            "input_hash_match": hash_ok, "mode_a_input_hash": a_hash,
            "trend_period_input_hash": p_hash,
            "mode_a_score": a_score, "trend_score_at_declared_period": p_score,
            "score_delta_at_declared_period": delta, "score_match_at_declared_period": score_ok,
            "mode_a_period_matches_summary_current_period": same_as_summary_period,
            "mode_a_score_equals_summary_current_score": equals_summary_current,
            "other_trend_periods_with_same_score_diagnostic_only": matching_other,
            "runtime_build_id": build, "build_matches_final": build == EXPECTED_BUILD_ID,
            "stored_semantic_ok": semantic,
            "final_readonly_reprojection_semantic_ok": reproj_ok,
            "final_readonly_reprojection_status": reproj_status,
        }

    diag = {
        "recommendations": dict(Counter(str(_nested(x,"current_state.recommendation","NONE")) for x in summaries.values())),
        "risk_levels": dict(Counter(str(_nested(x,"current_state.risk_level","UNKNOWN")) for x in summaries.values())),
        "classifications": dict(Counter(str(_nested(x,"current_state.classification","UNKNOWN")) for x in summaries.values())),
        "comparison_gate": dict(Counter(str(_nested(x,"comparison_gate.status","UNKNOWN")) for x in summaries.values())),
        "rank_authority": dict(Counter(str(_nested(x,"current_state.rank_authority","UNKNOWN")) for x in summaries.values())),
        "rank_comparable_across_symbols_false": sum(_nested(x,"current_state.rank_comparable_across_symbols") is False for x in summaries.values()),
        "fundamental_trend": dict(Counter(str(_nested(x,"fundamental_reality_check.score_vs_fundamentals.fundamental_trend","UNKNOWN")) for x in summaries.values())),
        "fundamental_support": dict(Counter(str(_nested(x,"improvement_quality.fundamental_support","UNKNOWN")) for x in summaries.values())),
        "score_up_fundamentals_chronic_weak": sum(_nested(x,"fundamental_reality_check.score_vs_fundamentals.score_trend")=="up" and _nested(x,"fundamental_reality_check.score_vs_fundamentals.fundamental_trend")=="chronic_weak" for x in summaries.values()),
        "index_trust": dict(Counter(str(_nested(x,"vs_index.trust_level","UNKNOWN")) for x in summaries.values())),
        "gold_status": dict(Counter(str(_nested(x,"vs_gold.status","UNKNOWN")) for x in summaries.values())),
        "temporal_trust": dict(Counter(str(_nested(x,"temporal_integrity.trust_level","UNKNOWN")) for x in summaries.values())),
        "history_status": dict(history_counts),
    }
    return {
        "schema": "FIS_FINAL_ARTIFACT_COHERENCE_AUDIT/v1",
        "module_version": MODULE_VERSION, "expected_build_id": EXPECTED_BUILD_ID,
        "scoring_effect": False, "source_directory": os.path.basename(os.path.abspath(directory)),
        "counts": {"analysis_summary":len(summaries),"trend_ai":len(trends),"out_A":len(mode_a),"summary_trend_pairs":len(pairs)},
        "summary_trend": {
            "score_mismatch_symbols":summary_score_mismatch,
            "config_hash_mismatch_symbols":summary_config_mismatch,
            "session_id_mismatch_symbols":summary_session_mismatch,
            "analysis_run_id_mismatch_symbols": summary_run_id_mismatch,
            "calculation_hash_mismatch_symbols": summary_calculation_hash_mismatch,
            "parent_analysis_run_id_mismatch_symbols": summary_parent_run_mismatch,
            "identity_linkage_incomplete_symbols": summary_identity_incomplete,
            "score_rank_period_mismatch_symbols":rank_period_mismatch,
            "stale_trend_build_symbols":stale_trend_build,
            "stale_summary_release_patch_symbols":stale_summary_patch,
            "per_symbol":summary_rows,
        },
        "out_A": {
            "period_missing_in_trend_symbols":out_missing_period,
            "input_hash_mismatch_symbols":out_hash_mismatch,
            "score_mismatch_at_declared_period_symbols":out_score_mismatch,
            "period_mismatch_with_summary_current_symbols":out_period_vs_summary,
            "score_equals_summary_current_but_period_mismatch_symbols":out_score_equals_summary_current,
            "score_equals_other_trend_period_diagnostic_symbols":out_score_equals_other_period,
            "stale_runtime_build_symbols":out_stale_build,
            "stored_semantic_invalid_symbols":out_semantic_invalid,
            "final_readonly_reprojection_pass_symbols":out_reprojected_pass,
            "per_symbol":out_rows,
        },
        "summary_diagnostics":diag,
        "build_variance_policy": "INFORMATIONAL_ONLY; BUILD_ID_OR_FILE_DATE_ALONE_DOES_NOT_INVALIDATE_AN_ARTIFACT",
        "release_decision": "REJECT_ARTIFACT_SET_FOR_FINAL_ACCEPTANCE" if (
            summary_score_mismatch or summary_config_mismatch or summary_session_mismatch or
            summary_run_id_mismatch or summary_calculation_hash_mismatch or summary_parent_run_mismatch or
            rank_period_mismatch or out_missing_period or out_hash_mismatch or
            out_score_mismatch or out_period_vs_summary
        ) else "ARTIFACT_COHERENCE_PASS",
        "notes": [
            "This audit is read-only and has no scoring effect.",
            "Build ID, module version and file creation/analysis date are retained as provenance, not exclusion gates.",
            "A period label is not inferred from execution time, score equality or file name.",
            "A matching score without matching period and input hash is not a valid artifact match.",
            "A generic M identity is valid but is not ordinally comparable with M1..M999.",
        ],
    }


def audit_and_write(directory: str, output_path: str | None = None) -> dict:
    report = audit_directory(directory)
    path = output_path or os.path.join(directory, "FIS_FINAL_ARTIFACT_COHERENCE_AUDIT.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    report["report_path"] = path
    return report
