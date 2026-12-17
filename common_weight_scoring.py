"""Cross-industry common-weight scoring contract for FIS comparisons.

This score is diagnostic-only and never replaces the industry-adjusted
canonical final_score. It exists to make cross-industry peer ranking use one
consistent module-weight vector.
"""
import math

MODULE_VERSION = "v1.1.0-B2.13-PERIOD-COHORT-CWS"
SCHEMA_VERSION = "common_weight_score/v1"

COMMON_WEIGHTS = {
    "profitability": 0.22,
    "growth": 0.29,
    "valuation": 0.21,
    "financial_health": 0.20,
    "momentum": 0.08,
}


def compute_common_weight_score(report):
    if not isinstance(report, dict):
        return {"score": None, "status": "INVALID_REPORT"}
    modules = report.get("module_scores")
    if not isinstance(modules, dict):
        return {"score": None, "status": "MODULE_SCORES_MISSING"}
    values = {}
    for key in COMMON_WEIGHTS:
        entry = modules.get(key)
        value = entry.get("score") if isinstance(entry, dict) else entry
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return {"score": None, "status": "INCOMPLETE_MODULE_SET", "missing_module": key}
        value = float(value)
        if not math.isfinite(value):
            return {"score": None, "status": "NONFINITE_MODULE_SCORE", "module": key}
        values[key] = value
    score = sum(values[k] * COMMON_WEIGHTS[k] for k in COMMON_WEIGHTS)
    return {
        "score": round(score, 6),
        "status": "COMPUTED",
        "schema_version": SCHEMA_VERSION,
        "weights": dict(COMMON_WEIGHTS),
        "module_scores": values,
        "purpose": "cross_industry_diagnostic_ranking_only",
        "canonical_final_score_unchanged": True,
    }
