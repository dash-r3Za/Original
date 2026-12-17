#!/usr/bin/env python3
"""Reproduce the B2.10 Shadow replay against a V25 output archive.

Usage:
  python FIS_B2_10_REPLAY_V25.py --input /path/to/خروجیv25.zip --output-dir ./B2_10_V25_REPLAY

This script does not change source input JSON files. It extracts out_A input_data,
uses the latest ordinal period label from the corresponding trend_ai artifact,
executes one parent portfolio run, and writes per-symbol out_A plus peer/selection
and lineage audit summaries. It is a shadow replay, not an economic validation.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import sys
import time
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_json(zf: zipfile.ZipFile, name: str):
    try:
        return json.loads(zf.read(name).decode("utf-8-sig"))
    except Exception:
        return None


def _symbol(obj):
    if not isinstance(obj, dict):
        return None
    meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    return meta.get("symbol") or obj.get("symbol")


def _write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, help="Path to خروجیv25.zip")
    parser.add_argument("--output-dir", required=True, help="Replay output directory")
    parser.add_argument("--annual-inflation", type=float, default=0.88)
    args = parser.parse_args()

    script_dir = Path(__file__).resolve().parent
    input_path = Path(args.input).expanduser().resolve()
    output_dir = Path(args.output_dir).expanduser().resolve()
    os.chdir(script_dir)
    if not input_path.is_file():
        raise SystemExit(f"Input archive not found: {input_path}")
    if output_dir.exists():
        shutil.rmtree(output_dir)
    (output_dir / "out_A").mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(input_path) as zf:
        names = zf.namelist()
        out_a = {}
        trend = {}
        for name in names:
            if "/out_A/" in name and name.endswith(".json"):
                obj = _read_json(zf, name)
                sym = _symbol(obj)
                if sym:
                    out_a[sym] = obj
            elif "/trend_ai/" in name and name.endswith(".json"):
                obj = _read_json(zf, name)
                sym = _symbol(obj)
                if sym:
                    trend[sym] = obj

    if not out_a:
        raise SystemExit("No out_A JSON artifacts found in archive")
    if set(out_a) != set(trend):
        missing_trend = sorted(set(out_a) - set(trend))
        missing_out_a = sorted(set(trend) - set(out_a))
        raise SystemExit(f"Symbol-set mismatch: no trend_ai={missing_trend}; no out_A={missing_out_a}")

    rows = []
    for sym, report in sorted(out_a.items()):
        row = dict(report.get("input_data") or {})
        row["symbol"] = sym
        periods = (trend.get(sym) or {}).get("periods") or []
        latest_period = periods[-1].get("period") if periods and isinstance(periods[-1], dict) else None
        if isinstance(latest_period, str) and latest_period.startswith("M"):
            row["period_key"] = latest_period
            row["period_label"] = latest_period
        rows.append(row)

    import orchestrator

    snapshots_before = set(Path(script_dir).glob("universe_snapshot_*.json"))
    started = time.time()
    results = orchestrator.analyze_portfolio_with_peer(rows, args.annual_inflation)
    elapsed = time.time() - started

    summary = []
    for report in results:
        sym = _symbol(report) or report.get("symbol")
        growth = (report.get("module_scores") or {}).get("growth") or {}
        details = growth.get("details") or {}
        penalty = details.get("negative_growth_penalty") or {}
        quality = details.get("growth_quality_score_diagnostic") or {}
        real_growth = details.get("real_growth") or {}
        decision = report.get("decision_state") or {}
        confidence = report.get("decision_confidence") or {}
        stars = decision.get("stars") or {}
        risk_root = report.get("risk") or {}
        risk = risk_root.get("fundamental") if isinstance(risk_root, dict) else {}
        risk = risk if isinstance(risk, dict) else {}
        peer = report.get("peer_diagnostic") or {}
        overall = peer.get("overall") or {}
        selection = report.get("selection") or {}
        runtime = report.get("runtime_manifest") or {}
        snapshot = report.get("universe_snapshot") or {}
        summary.append({
            "symbol": sym,
            "period_key": (report.get("input_data") or {}).get("period_key"),
            "final_score": report.get("final_score_canonical", report.get("final_score")),
            "global_comparable_score": report.get("global_comparable_score"),
            "growth_score": growth.get("score"),
            "growth_quality_component_applied": quality.get("applied_to_growth_score"),
            "real_growth_stability_score": real_growth.get("real_growth_stability_score"),
            "growth_penalty_status": penalty.get("status"),
            "growth_penalty_rate": penalty.get("penalty_rate"),
            "growth_penalty_reference": penalty.get("reference_source"),
            "gate": confidence.get("gate"),
            "decision_usable": confidence.get("decision_usable"),
            "decision_strength": decision.get("decision_strength"),
            "recommendation": decision.get("canonical_recommendation"),
            "stars": stars.get("final") if isinstance(stars, dict) else stars,
            "risk_level": risk.get("level"),
            "analysis_run_id": report.get("analysis_run_id"),
            "parent_analysis_run_id": report.get("parent_analysis_run_id") or runtime.get("parent_analysis_run_id"),
            "child_analysis_run_id": report.get("child_analysis_run_id") or runtime.get("child_analysis_run_id"),
            "universe_run_id": report.get("universe_run_id"),
            "calculation_hash": runtime.get("calculation_hash"),
            "input_hash": runtime.get("input_hash"),
            "universe_snapshot_id": snapshot.get("snapshot_id"),
            "peer_rank": overall.get("rank_in_session"),
            "peer_percentile": overall.get("percentile"),
            "peer_total": overall.get("total"),
            "peer_rank_scope": overall.get("rank_scope"),
            "peer_score_basis": overall.get("score_basis"),
            "selection_score": selection.get("selection_score"),
            "selection_rank": selection.get("selection_rank"),
            "selection_authority": selection.get("ranking_authority"),
            "selection_eligible": selection.get("ranking_eligible_for_decision"),
            "rank_context": selection.get("rank_context"),
        })
        _write_json(output_dir / "out_A" / f"out_A_{sym}.json", report)

    _write_json(output_dir / "summary.json", summary)
    csv_path = output_dir / "summary.csv"
    if summary:
        fields = [k for k, v in summary[0].items() if not isinstance(v, (dict, list))]
        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(summary)

    snapshot_dir = output_dir / "snapshots"
    snapshot_dir.mkdir(exist_ok=True)
    snapshots_after = set(Path(script_dir).glob("universe_snapshot_*.json"))
    for path in snapshots_after - snapshots_before:
        shutil.copy2(path, snapshot_dir / path.name)

    manifest = {
        "schema_version": "FIS_B2_10_V25_REPLAY_MANIFEST/v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "build_id": "FIS-54.0.0-BUILD-20261213-R1.4B2.10-SHADOW-CANDIDATE",
        "input_archive": input_path.name,
        "input_archive_sha256": _sha256(input_path),
        "annual_inflation_input": args.annual_inflation,
        "input_symbol_count": len(rows),
        "out_a_count": len(out_a),
        "trend_ai_count": len(trend),
        "result_count": len(results),
        "elapsed_seconds": round(elapsed, 3),
        "period_counts": dict(Counter(x.get("period_key") for x in summary)),
        "analysis_run_id_count": len({x.get("analysis_run_id") for x in summary if x.get("analysis_run_id")}),
        "calculation_hash_count": sum(len(x.get("calculation_hash") or "") == 64 for x in summary),
        "selection_score_count": sum(x.get("selection_score") is not None for x in summary),
        "official_selection_eligible_count": sum(x.get("selection_eligible") is True for x in summary),
        "status": "SHADOW_REPLAY_ONLY_NOT_ECONOMIC_VALIDATION",
    }
    _write_json(output_dir / "replay_manifest.json", manifest)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
