"""Refresh only the ComparisonSession projection in existing Summary files.

This utility never recalculates or edits scores, ranks, recommendations,
weights, thresholds, or financial metrics. It writes to a separate output
folder so the source artifacts remain immutable.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, Any

from analysis_summary import AnalysisSummaryBuilder
from comparison_session import ComparisonSession

MODULE_VERSION = "v1.0.0-R1.4B2.3"


def _load_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError("JSON root must be an object: %s" % path.name)
    return value


def refresh_summary_comparison_gate(trend_dir, summary_dir, output_dir):
    trend_dir = Path(trend_dir)
    summary_dir = Path(summary_dir)
    output_dir = Path(output_dir)
    if not trend_dir.is_dir() or not summary_dir.is_dir():
        raise ValueError("trend_dir and summary_dir must both exist")
    if output_dir.resolve() in (trend_dir.resolve(), summary_dir.resolve()):
        raise ValueError("output_dir must be separate; source files are immutable")

    trends = {}
    for path in sorted(trend_dir.glob("*_trend_ai.json")):
        data = _load_json(path)
        symbol = str(data.get("symbol") or path.name[:-len("_trend_ai.json")]).strip()
        key = symbol.casefold()
        if not key:
            raise ValueError("empty symbol in %s" % path.name)
        if key in trends:
            raise ValueError("duplicate trend symbol: %s" % symbol)
        if not isinstance(data.get("periods"), list):
            raise ValueError("trend periods must be a list: %s" % path.name)
        trends[key] = (symbol, data)
    if not trends:
        raise ValueError("no *_trend_ai.json files found")

    gate = ComparisonSession([item[1] for item in trends.values()]).check_comparability()
    projection = AnalysisSummaryBuilder()._build_comparison_gate_projection(gate)
    output_dir.mkdir(parents=True, exist_ok=True)

    refreshed, unmatched, errors = [], [], []
    for path in sorted(summary_dir.glob("*_analysis_summary.json")):
        try:
            summary = _load_json(path)
            symbol = str(summary.get("symbol") or path.name[:-len("_analysis_summary.json")]).strip()
            key = symbol.casefold()
            if key not in trends:
                unmatched.append(path.name)
                continue
            old_score = (summary.get("current_state") or {}).get("score")
            old_rank = (summary.get("current_state") or {}).get("rank")
            summary["comparison_gate"] = projection
            summary["comparison_gate_refresh"] = {
                "status": "REFRESHED",
                "module_version": MODULE_VERSION,
                "comparison_universe_fingerprint": gate.get("comparison_universe_fingerprint"),
                "source_trend_symbol_count": len(trends),
                "source_trend_symbols": sorted(item[0] for item in trends.values()),
                "refresh_policy": "GATE_ONLY_NO_SCORE_OR_RANK_MUTATION",
                "score_before": old_score,
                "rank_before": old_rank,
            }
            target = output_dir / path.name
            target.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            refreshed.append(path.name)
        except Exception as exc:
            errors.append({"file": path.name, "error": "%s: %s" % (type(exc).__name__, exc)})

    report = {
        "schema": "FIS_SUMMARY_GATE_REFRESH_REPORT/v1",
        "module_version": MODULE_VERSION,
        "status": "PASS" if refreshed and not errors else "PARTIAL",
        "comparison_gate": projection,
        "source_trend_symbol_count": len(trends),
        "summary_refreshed_count": len(refreshed),
        "summary_unmatched_count": len(unmatched),
        "summary_error_count": len(errors),
        "refreshed_files": refreshed,
        "unmatched_files": unmatched,
        "errors": errors,
        "invariants": {
            "source_files_modified": False,
            "scores_modified": False,
            "ranks_modified": False,
            "recommendations_modified": False,
            "weights_or_thresholds_modified": False,
        },
    }
    (output_dir / "FIS_SUMMARY_GATE_REFRESH_REPORT.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trend-dir", required=True)
    parser.add_argument("--summary-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()
    report = refresh_summary_comparison_gate(args.trend_dir, args.summary_dir, args.output_dir)
    print(json.dumps({
        "status": report["status"],
        "source_trend_symbol_count": report["source_trend_symbol_count"],
        "summary_refreshed_count": report["summary_refreshed_count"],
        "summary_unmatched_count": report["summary_unmatched_count"],
        "summary_error_count": report["summary_error_count"],
        "comparison_gate_status": report["comparison_gate"].get("status"),
        "comparison_universe_fingerprint": report["comparison_gate"].get("comparison_universe_fingerprint"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
