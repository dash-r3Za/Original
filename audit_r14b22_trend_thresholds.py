#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R1.4-B2.2 Trend AI threshold evidence audit.

Read-only audit. It does not execute FIS scoring and does not modify inputs.
Usage:
  python audit_r14b22_trend_thresholds.py --trend-dir ./trend_ai --out-dir ./out_A --output-dir ./B2_2_REPLAY
"""
import argparse
import csv
import json
import os
from collections import Counter

def load_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)

def write_csv(path, rows):
    rows = list(rows)
    if not rows:
        return
    fields = list(rows[0].keys())
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

def audit(trend_dir, out_dir=None):
    trend_files = sorted(
        os.path.join(trend_dir, n) for n in os.listdir(trend_dir)
        if n.endswith("_trend_ai.json")
    )
    trend_by_symbol = {}
    trend_rows = []
    for path in trend_files:
        data = load_json(path)
        symbol = str(data.get("symbol") or os.path.basename(path).replace("_trend_ai.json", ""))
        trend_by_symbol[symbol] = data
        md = data.get("metadata") or {}
        rm = md.get("runtime_manifest") or {}
        ev = rm.get("runtime_evidence_summary") or {}
        counts = ev.get("counts") or {}
        periods = data.get("periods") or []
        labels = [p.get("period") for p in periods if isinstance(p, dict)]
        agg = data.get("aggregate_trend") or {}
        bpt = data.get("business_performance_trend") or {}
        b32 = data.get("business_performance_trend_v32") or {}
        vi = data.get("vs_index") or {}
        vg = data.get("vs_gold") or {}
        trend_rows.append({
            "symbol": symbol,
            "period_count": len(periods),
            "first_period": labels[0] if labels else "",
            "last_period": labels[-1] if labels else "",
            "file_status": md.get("status"),
            "validation_error_count": len(md.get("validation_errors") or []),
            "config_version": rm.get("config_version"),
            "threshold_registry_version": rm.get("threshold_registry_version"),
            "collector_version": ev.get("collector_version"),
            "threshold_observations": counts.get("threshold_observations"),
            "thresholds_evaluated": counts.get("thresholds_evaluated"),
            "thresholds_triggered": counts.get("thresholds_triggered"),
            "effects_applied": counts.get("effects_applied"),
            "unknown_threshold_count": (ev.get("unknown_counts") or {}).get("unknown_threshold_count"),
            "runtime_validation_issues": ev.get("validation_issues_count"),
            "trend_significance": (data.get("trend_significance") or {}).get("level"),
            "aggregate_direction_status": agg.get("direction_status"),
            "temporal_trust": (data.get("temporal_integrity") or {}).get("trust_level"),
            "bpt_status": bpt.get("status"),
            "bpt_authority": bpt.get("score_authority"),
            "bpt_final_score_influence": bpt.get("final_score_influence"),
            "bpt_v32_engine_status": b32.get("engine_status"),
            "bpt_v32_final_score_influence": b32.get("final_score_influence"),
            "index_decision_usable": vi.get("decision_usable"),
            "gold_trust": vg.get("trust_level"),
            "rank_trajectory_status": (data.get("rank_trajectory") or {}).get("status"),
        })

    out_files = []
    out_by_symbol = {}
    if out_dir and os.path.isdir(out_dir):
        out_files = sorted(
            os.path.join(out_dir, n) for n in os.listdir(out_dir)
            if n.startswith("out_A_") and n.endswith(".json")
        )
        for path in out_files:
            d = load_json(path)
            symbol = str((d.get("metadata") or {}).get("symbol") or os.path.basename(path)[6:-5])
            out_by_symbol[symbol] = d

    compare_rows = []
    for symbol in sorted(set(out_by_symbol) & set(trend_by_symbol)):
        od = out_by_symbol[symbol]
        td = trend_by_symbol[symbol]
        oscore = (od.get("final_decision") or {}).get("final_score_canonical")
        okey = (od.get("input_data") or {}).get("period_key")
        periods = td.get("periods") or []
        latest = periods[-1] if periods else {}
        tscore = latest.get("final_score_canonical")
        tkey = latest.get("period")
        equal = (
            isinstance(oscore, (int, float)) and not isinstance(oscore, bool)
            and isinstance(tscore, (int, float)) and not isinstance(tscore, bool)
            and abs(float(oscore) - float(tscore)) < 1e-9
        )
        compare_rows.append({
            "symbol": symbol,
            "outA_period_key": okey,
            "trend_ai_latest_period": tkey,
            "outA_final_score_canonical": oscore,
            "trend_ai_latest_score_canonical": tscore,
            "numeric_score_equal": equal,
            "period_identity_comparable": bool(okey and tkey and okey == tkey and okey != "M"),
        })

    counts = Counter(r["period_count"] for r in trend_rows)
    runtime_counts = {}
    for key in ("threshold_observations", "thresholds_evaluated", "thresholds_triggered", "effects_applied"):
        vals = [r[key] for r in trend_rows if isinstance(r[key], (int, float))]
        runtime_counts[key] = {
            "n": len(vals), "min": min(vals) if vals else None,
            "max": max(vals) if vals else None,
            "mean": round(sum(vals) / len(vals), 4) if vals else None,
        }
    summary = {
        "trend_ai_file_count": len(trend_rows),
        "outA_file_count": len(out_files),
        "overlap_symbol_count": len(compare_rows),
        "trend_only_symbol_count": len(set(trend_by_symbol) - set(out_by_symbol)),
        "trend_period_count_distribution": dict(counts),
        "trend_valid_files": sum(r["file_status"] == "valid" for r in trend_rows),
        "trend_validation_error_files": sum(r["validation_error_count"] > 0 for r in trend_rows),
        "runtime_unknown_threshold_total": sum((r["unknown_threshold_count"] or 0) for r in trend_rows),
        "runtime_validation_issues_total": sum((r["runtime_validation_issues"] or 0) for r in trend_rows),
        "runtime_threshold_counts": runtime_counts,
        "numeric_score_equal_count": sum(bool(r["numeric_score_equal"]) for r in compare_rows),
        "period_identity_comparable_count": sum(bool(r["period_identity_comparable"]) for r in compare_rows),
        "note": "Aggregate runtime counters are not threshold-ID-level lineage. Do not infer individual threshold execution from aggregate counts."
    }
    return summary, trend_rows, compare_rows

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trend-dir", required=True)
    ap.add_argument("--out-dir")
    ap.add_argument("--output-dir", required=True)
    args = ap.parse_args()
    os.makedirs(args.output_dir, exist_ok=True)
    summary, trend_rows, compare_rows = audit(args.trend_dir, args.out_dir)
    with open(os.path.join(args.output_dir, "B2_2_REPLAY_SUMMARY.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)
    write_csv(os.path.join(args.output_dir, "B2_2_REPLAY_TREND_AI.csv"), trend_rows)
    write_csv(os.path.join(args.output_dir, "B2_2_REPLAY_OUTA_COMPARISON.csv"), compare_rows)
    print(json.dumps(summary, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
