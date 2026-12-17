#!/usr/bin/env python3
"""Read-only weight sensitivity audit for a FIS out_A ZIP archive.

Does not modify scoring weights or outputs. Compares current industry-effective
module weights with a common global vector and equal-weight sensitivity.
"""
import argparse
import json
import math
import statistics
import zipfile
from collections import Counter, defaultdict

BASELINE = {
    "profitability": 0.22,
    "growth": 0.29,
    "valuation": 0.21,
    "financial_health": 0.20,
    "momentum": 0.08,
}
EQUAL = {k: 0.20 for k in BASELINE}


def _rank(values):
    ordered = sorted(values.items(), key=lambda item: (-item[1], item[0]))
    result = {}
    i = 0
    while i < len(ordered):
        j = i + 1
        while j < len(ordered) and ordered[j][1] == ordered[i][1]:
            j += 1
        rank = i + 1
        for k in range(i, j):
            result[ordered[k][0]] = rank
        i = j
    return result


def _spearman(a, b):
    common = sorted(set(a) & set(b))
    if len(common) < 2:
        return None
    ra = _rank({k: a[k] for k in common})
    rb = _rank({k: b[k] for k in common})
    av = [ra[k] for k in common]
    bv = [rb[k] for k in common]
    ma, mb = statistics.mean(av), statistics.mean(bv)
    num = sum((x-ma)*(y-mb) for x, y in zip(av, bv))
    den = math.sqrt(sum((x-ma)**2 for x in av) * sum((y-mb)**2 for y in bv))
    return num / den if den else None


def _score(modules, weights):
    if not isinstance(modules, dict):
        return None
    values = {}
    for key in BASELINE:
        entry = modules.get(key)
        value = entry.get("score") if isinstance(entry, dict) else entry
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        value = float(value)
        if not math.isfinite(value):
            return None
        values[key] = value
    total = sum(float(weights.get(k, 0.0)) for k in BASELINE)
    if total <= 0:
        return None
    return sum(values[k] * float(weights.get(k, 0.0)) for k in BASELINE) / total


def audit_archive(path):
    rows = {}
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if "/out_A/" not in name or not name.endswith(".json"):
                continue
            try:
                obj = json.loads(archive.read(name).decode("utf-8"))
            except Exception:
                continue
            symbol = (obj.get("metadata") or {}).get("symbol")
            if not symbol:
                continue
            modules = obj.get("module_scores") or {}
            snapshot = obj.get("score_snapshot") or {}
            weights = snapshot.get("effective_weights") or (obj.get("comparable_score_context") or {}).get("weights") or {}
            current_score = snapshot.get("raw_score")
            if current_score is None:
                current_score = obj.get("evidence_score")
            common_score = _score(modules, BASELINE)
            equal_score = _score(modules, EQUAL)
            if common_score is None or equal_score is None or not isinstance(current_score, (int, float)):
                continue
            inp = obj.get("input_data") or {}
            rows[symbol] = {
                "industry_raw": inp.get("industry"),
                "module_scores": {k: (modules.get(k) or {}).get("score") for k in BASELINE},
                "effective_weights": weights,
                "current_industry_weighted_raw_score": float(current_score),
                "common_weight_raw_score": common_score,
                "equal_weight_raw_score": equal_score,
            }

    current = {s: r["current_industry_weighted_raw_score"] for s, r in rows.items()}
    common = {s: r["common_weight_raw_score"] for s, r in rows.items()}
    equal = {s: r["equal_weight_raw_score"] for s, r in rows.items()}
    rank_current, rank_common, rank_equal = _rank(current), _rank(common), _rank(equal)

    def compare(candidate, candidate_ranks):
        shifts = {s: abs(rank_current[s] - candidate_ranks[s]) for s in rows}
        top_current = set(sorted(current, key=lambda s: (-current[s], s))[:10])
        top_candidate = set(sorted(candidate, key=lambda s: (-candidate[s], s))[:10])
        return {
            "spearman_rank_correlation_vs_current": _spearman(current, candidate),
            "mean_absolute_rank_shift": round(statistics.mean(shifts.values()), 4),
            "median_absolute_rank_shift": round(statistics.median(shifts.values()), 4),
            "max_absolute_rank_shift": max(shifts.values()),
            "symbols_shifted_at_least_5_ranks": sum(v >= 5 for v in shifts.values()),
            "top_10_overlap_count": len(top_current & top_candidate),
            "rank_shifts": shifts,
        }

    industries = defaultdict(list)
    weight_vectors = Counter()
    for symbol, row in rows.items():
        industries[str(row["industry_raw"] or "UNKNOWN")].append(symbol)
        vector = tuple(sorted((k, round(float(v), 6)) for k, v in (row["effective_weights"] or {}).items()))
        weight_vectors[vector] += 1

    return {
        "schema_version": "fis_weight_sensitivity_audit/v1",
        "source_archive": path,
        "n_symbols": len(rows),
        "method": "read-only reweighting of observed module_scores; no pipeline replay",
        "canonical_common_weights": BASELINE,
        "equal_weight_sensitivity": EQUAL,
        "current_effective_weight_vectors": [
            {"count": count, "weights": dict(vector)}
            for vector, count in weight_vectors.most_common()
        ],
        "industry_sample_counts": {k: len(v) for k, v in sorted(industries.items())},
        "comparisons": {
            "common_weights_vs_current_industry_weights": compare(common, rank_common),
            "equal_weights_vs_current_industry_weights": compare(equal, rank_equal),
        },
        "per_symbol": {
            s: {
                **row,
                "current_rank": rank_current[s],
                "common_weight_rank": rank_common[s],
                "equal_weight_rank": rank_equal[s],
                "common_weight_rank_shift": rank_common[s] - rank_current[s],
                "equal_weight_rank_shift": rank_equal[s] - rank_current[s],
            }
            for s, row in sorted(rows.items())
        },
        "governance": {
            "industry_priors_status": "PROPOSED_NOT_VALIDATED",
            "shrinkage_lambda": 0.25,
            "shrinkage_status": "APPLIED_UNVALIDATED",
            "production_weights_changed": False,
            "decision": "KEEP_CURRENT_CANONICAL_WEIGHTS_UNCHANGED_PENDING_WALK_FORWARD_VALIDATION",
            "note": "Cross-industry rank should use common weights; industry-adjusted scores remain useful within industry. Proposed priors are not validated for Iranian-market out-of-sample returns.",
        },
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", help="Path to V25 or compatible output ZIP")
    parser.add_argument("--output", default="FIS_WEIGHT_SENSITIVITY_AUDIT.json")
    args = parser.parse_args()
    result = audit_archive(args.archive)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps({
        "n_symbols": result["n_symbols"],
        "common_weights": result["comparisons"]["common_weights_vs_current_industry_weights"],
        "equal_weights": result["comparisons"]["equal_weights_vs_current_industry_weights"],
        "output": args.output,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
