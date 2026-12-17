# shadow_executor.py (v1.0.0 – Stage C skeleton)
"""
Shadow Score Executor — Stage C.

Given a baseline AnalysisResult, computes what the final score would
be if cohort-specific industry weights were used, WITHOUT re-running
the pipeline. Pure projection.

CONSTRAINTS (per _app32_stage_c_shadow_design.json):
  - No pipeline.run() re-execution
  - No ScoreEngine / EvidenceEngine state mutation
  - No fis_history.db writes
  - Diagnostic-only output

GUARD: callers must ensure Stage D.2 is applied (gui_display.py has
`_build_analysis_windows`). This module itself has no runtime check.
"""

import hashlib
import json
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

MODULE_VERSION = "v1.0.0"
SHADOW_SCHEMA_VERSION = "shadow_scores/v1"

VALID_MODULES = ("profitability", "growth", "valuation",
                 "financial_health", "momentum")


@dataclass
class ShadowScores:
    """Per-symbol shadow projection."""
    symbol: str
    industry_key: Optional[str] = None
    profile_hash: Optional[str] = None
    baseline_weights: Dict[str, float] = field(default_factory=dict)
    shadow_weights: Dict[str, float] = field(default_factory=dict)
    baseline_module_scores: Dict[str, float] = field(default_factory=dict)
    baseline_evidence_score: Optional[float] = None
    shadow_evidence_score: Optional[float] = None
    delta_vs_baseline: Optional[float] = None
    config_hash_shadow: str = ""
    status: str = "ok"
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _hash_weights(w: Dict[str, float]) -> str:
    """Deterministic hash of a weight vector."""
    if not isinstance(w, dict):
        return ""
    canon = json.dumps(
        {k: round(float(v), 6) for k, v in sorted(w.items())},
        sort_keys=True,
    )
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:32]


def _extract_module_scores(result: Any) -> Dict[str, float]:
    """Extract raw module scores from a baseline result.

    Accepts either an AnalysisResult object or its dict projection.
    """
    scores: Dict[str, float] = {}

    # AnalysisResult object path
    ms_obj = getattr(result, "_module_details", None) if not isinstance(result, dict) else None
    if isinstance(ms_obj, dict):
        for mod in VALID_MODULES:
            entry = ms_obj.get(mod)
            if isinstance(entry, dict):
                s = entry.get("score")
                if isinstance(s, (int, float)) and not isinstance(s, bool):
                    scores[mod] = float(s)
        if scores:
            return scores

    # Dict path
    ms = None
    if isinstance(result, dict):
        ms = result.get("module_scores")
        if not isinstance(ms, dict):
            ms = result.get("raw_module_scores")
    if isinstance(ms, dict):
        for mod in VALID_MODULES:
            entry = ms.get(mod)
            if isinstance(entry, dict):
                s = entry.get("score")
            else:
                s = entry
            if isinstance(s, (int, float)) and not isinstance(s, bool):
                scores[mod] = float(s)
    return scores


def _extract_industry(result: Any) -> Optional[str]:
    """Extract industry_key from result."""
    if isinstance(result, dict):
        ir = result.get("industry_resolution")
        if not isinstance(ir, dict):
            ir = result.get("_industry_resolution")
        if isinstance(ir, dict):
            k = ir.get("industry_key")
            if isinstance(k, str) and k.strip():
                return k.strip()
    else:
        ir = getattr(result, "_industry_resolution", None)
        if isinstance(ir, dict):
            k = ir.get("industry_key")
            if isinstance(k, str) and k.strip():
                return k.strip()
    return None


def _normalize_weights(w: Dict[str, float]) -> Optional[Dict[str, float]]:
    """Validate and normalize a weight vector. Returns None if invalid."""
    if not isinstance(w, dict):
        return None
    if set(w.keys()) != set(VALID_MODULES):
        return None
    total = 0.0
    out: Dict[str, float] = {}
    for mod in VALID_MODULES:
        v = w.get(mod)
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            return None
        fv = float(v)
        if fv < 0.0:
            return None
        out[mod] = fv
        total += fv
    if abs(total - 1.0) > 1e-3:
        # Try to renormalize
        if total <= 0:
            return None
        out = {k: v / total for k, v in out.items()}
    return out


def compute_shadow_projection(
    result: Any,
    shadow_weights_by_industry: Dict[str, Dict[str, float]],
) -> ShadowScores:
    """Compute shadow scores for one result.

    Args:
        result: AnalysisResult object OR its dict projection.
        shadow_weights_by_industry: {industry_key: {module: weight}}

    Returns:
        ShadowScores with status="ok" or status="skipped" (with error).
    """
    symbol = ""
    if isinstance(result, dict):
        md = result.get("metadata") or {}
        if isinstance(md, dict):
            symbol = md.get("symbol") or ""
        if not symbol:
            symbol = result.get("symbol") or ""
    else:
        symbol = getattr(result, "symbol", "") or ""

    industry = _extract_industry(result)
    if not industry:
        return ShadowScores(
            symbol=symbol, status="skipped",
            error="industry_key_missing",
        )

    if not isinstance(shadow_weights_by_industry, dict):
        return ShadowScores(
            symbol=symbol, status="skipped",
            error="shadow_weights_map_not_dict",
        )

    raw_weights = shadow_weights_by_industry.get(industry)
    if raw_weights is None:
        return ShadowScores(
            symbol=symbol, industry_key=industry,
            status="skipped",
            error="no_shadow_weights_for_industry",
        )

    shadow_weights = _normalize_weights(raw_weights)
    if shadow_weights is None:
        return ShadowScores(
            symbol=symbol, industry_key=industry,
            status="skipped",
            error="shadow_weights_invalid",
        )

    module_scores = _extract_module_scores(result)
    if not module_scores:
        return ShadowScores(
            symbol=symbol, industry_key=industry,
            status="skipped",
            error="module_scores_missing",
        )

    missing = [m for m in VALID_MODULES if m not in module_scores]
    if missing:
        return ShadowScores(
            symbol=symbol, industry_key=industry,
            status="skipped",
            error="module_scores_incomplete:" + ",".join(missing),
        )

    shadow_evidence = 0.0
    for mod in VALID_MODULES:
        shadow_evidence += module_scores[mod] * shadow_weights[mod]

    baseline_evidence = None
    if isinstance(result, dict):
        baseline_evidence = result.get("evidence_score")
        if baseline_evidence is None:
            sp = result.get("score_pipeline")
            if isinstance(sp, dict):
                baseline_evidence = sp.get("raw_evidence_score")
    if not isinstance(baseline_evidence, (int, float)):
        baseline_evidence = None

    delta = None
    if isinstance(baseline_evidence, (int, float)):
        delta = round(shadow_evidence - baseline_evidence, 4)

    return ShadowScores(
        symbol=symbol,
        industry_key=industry,
        baseline_weights={},  # not extracted here; caller supplies
        shadow_weights=shadow_weights,
        baseline_module_scores=dict(module_scores),
        baseline_evidence_score=(round(float(baseline_evidence), 4)
                                  if baseline_evidence is not None else None),
        shadow_evidence_score=round(shadow_evidence, 4),
        delta_vs_baseline=delta,
        config_hash_shadow=_hash_weights(shadow_weights),
        status="ok",
    )


def compute_shadow_for_cohort(
    results: List[Any],
    shadow_weights_by_industry: Dict[str, Dict[str, float]],
) -> List[Dict[str, Any]]:
    """Batch compute for a list of results."""
    out = []
    for r in results or []:
        shadow = compute_shadow_projection(r, shadow_weights_by_industry)
        out.append(shadow.to_dict())
    return out


__all__ = [
    "MODULE_VERSION",
    "SHADOW_SCHEMA_VERSION",
    "VALID_MODULES",
    "ShadowScores",
    "compute_shadow_projection",
    "compute_shadow_for_cohort",
]
