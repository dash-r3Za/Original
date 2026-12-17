# score_selection_engine.py (v1.0.0)
"""
Score Selection Engine — Phase 2-F

Portfolio-level selection scoring. Distinct from final_score:
    final_score  = how good is THIS stock economically?
    selection_score = how attractive is THIS stock vs the peer universe,
                      considering ranking, risk, and confidence?

Input:  list of L1 reports (canonical output of FISAnalyzer.analyze_single).
        Each report should ideally include peer_diagnostic.
Output: list of dicts, one per symbol, sorted by selection_rank (1 = best).

Pure, stateless. Never raises on invalid input; returns None-safe values.

Dimensions:
    score      : global_comparable_score (common module weights) (0-100)
    peer       : peer_diagnostic.overall.percentile × 100          (0-100)
    risk       : 100 - risk_payload.fundamental.score         (0-100)
    conviction : decision_confidence.conviction × 100         (0-100)

Completeness policy (candidate P51 decision):
    All four declared dimensions are required for a formal selection score.
    Missing dimensions remain visible in diagnostics; the symbol is not ranked.
    No silent weight renormalization is performed for incomplete records.
"""

import math
import unicodedata
from typing import Optional, List, Dict, Any

MODULE_VERSION = "v1.3.1-B2.10-PERIOD-GROUP-RANK-CONTEXT"
SCHEMA_VERSION = 1

# app13 / ISSUE-11: formal contract distinguishing selection vs final score.
# Reference: AUTHORITY_MATRIX.json SELECTION vs SCORING domains.
SELECTION_VS_FINAL_CONTRACT = {
    "contract_id": "SELECTION_VS_FINAL",
    "version": "v1.0",
    "status": "ACTIVE",
    "issue_id": "ISSUE-11",
    "final_score": {
        "canonical_source": "orchestrator.py::final_decision.final_score_canonical",
        "purpose": "economic quality of a single stock, independent of peers",
        "used_for": ["recommendation", "stars", "classification", "gate"],
        "depends_on_peer_universe": False,
    },
    "selection_score": {
        "canonical_source": "score_selection_engine.py::SelectionEngine.compute",
        "purpose": "portfolio-level ranking across the peer universe",
        "used_for": ["selection_rank", "portfolio_ordering"],
        "depends_on_peer_universe": True,
        "not_used_for": ["recommendation", "stars", "classification"],
    },
    "invariants": [
        "final_score does NOT depend on peer universe",
        "selection_score DOES depend on peer universe",
        "selection_score MUST NOT alter recommendation",
        "final_score MUST NOT be used as sole portfolio ranking key",
        "comparison of two selection_scores is only valid within the same peer universe",
    ],
}

# Default weights (sum = 1.0)
# B-06: canonical ranking algorithm identifier. Downstream consumers
# may assert on this value; do NOT change without a version bump.
_RANKING_ALGORITHM = "standard_competition"

DEFAULT_WEIGHTS = {
    "score":      0.40,
    "peer":       0.25,
    "risk":       0.20,
    "conviction": 0.15,
}

# ============================================================
# S8-FIND-02a: Coverage Penalty Flag (Owner-Controlled)
# ============================================================
# When False (default): current redistribution behavior is preserved.
#   Missing dimensions are removed from denominator; weights scaled up.
#   Known issue: biases ranking toward symbols with missing weak dims.
#
# When True: coverage penalty applied.
#   final_score = base_score * (present_weight / total_weight)
#   Symbols with missing dimensions rank lower, fixing bias.
#
# Owner controls activation via FIS_OWNER_DECISION_RECORD_2026-11-16
# P33b evidence: _stage10_p33b_evidence.json
# Finding: S8-FIND-02a
# ============================================================
_COVERAGE_PENALTY_ENABLED = False



# Risk level → inverse score (fallback when risk_score missing)
RISK_LEVEL_TO_INVERSE = {
    "low":       100.0,
    "medium":     75.0,
    "high":       40.0,
    "critical":   10.0,
    "unknown":    None,
}


class SelectionEngine:
    """Stateless selection scoring across portfolio."""

    def __init__(self, weights: Optional[Dict[str, float]] = None):
        w = dict(weights) if isinstance(weights, dict) else dict(DEFAULT_WEIGHTS)
        # validate keys
        if set(w.keys()) != set(DEFAULT_WEIGHTS.keys()):
            raise ValueError(
                f"weights must contain exactly {sorted(DEFAULT_WEIGHTS.keys())}, "
                f"got {sorted(w.keys())}"
            )
        # SS-01 (2026-11-01): per-weight validation. Prior code only
        # checked sum>0, accepting NaN, inf, negative, or bool.
        # Negative weights produced negative contributions to
        # selection_score; NaN propagated to NaN score.
        for k, v in w.items():
            if isinstance(v, bool):
                raise ValueError(f"weight[{k}] must be numeric, not bool")
            if not isinstance(v, (int, float)):
                raise ValueError(
                    f"weight[{k}] must be numeric, got {type(v).__name__}"
                )
            if not math.isfinite(float(v)):
                raise ValueError(f"weight[{k}] must be finite, got {v}")
            if float(v) < 0:
                raise ValueError(f"weight[{k}] must be non-negative, got {v}")
        # normalize
        total = sum(w.values())
        if total <= 0:
            raise ValueError("weights must have positive sum")
        self.weights = {k: v / total for k, v in w.items()}

    # ------------------------------------------------------------------
    # Dimension extractors (each returns float or None)
    # ------------------------------------------------------------------

    @staticmethod
    def _safe_float(v: Any) -> Optional[float]:
        if v is None or isinstance(v, bool):
            return None
        try:
            f = float(v)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(f):
            return None
        return f

    @classmethod
    def _dim_score(cls, report: dict) -> Optional[float]:
        # Cross-industry selection must not mix industry-adjusted final scores.
        # The common-weight score is diagnostic and leaves canonical scoring intact.
        return cls._safe_float(report.get("global_comparable_score"))

    @classmethod
    def _dim_peer(cls, report: dict) -> Optional[float]:
        pd = report.get("peer_diagnostic") or {}
        if not isinstance(pd, dict) or not pd.get("available"):
            return None
        overall = pd.get("overall") or {}
        pct = cls._safe_float(overall.get("percentile"))
        if pct is None:
            return None
        return max(0.0, min(100.0, pct * 100.0))

    @classmethod
    def _dim_risk(cls, report: dict) -> Optional[float]:
        """Higher is better (low risk → 100)."""
        rp = report.get("risk_payload") or {}
        fund = rp.get("fundamental") or {}
        score = cls._safe_float(fund.get("score"))
        if score is not None:
            return max(0.0, min(100.0, 100.0 - score))
        # fallback by level
        level = str(fund.get("level") or "unknown").strip().lower()
        return RISK_LEVEL_TO_INVERSE.get(level)

    @classmethod
    def _dim_conviction(cls, report: dict) -> Optional[float]:
        dc = report.get("decision_confidence") or {}
        conv = cls._safe_float(dc.get("conviction"))
        if conv is None:
            return None
        return max(0.0, min(100.0, conv * 100.0))

    # ------------------------------------------------------------------
    # Per-report computation
    # ------------------------------------------------------------------

    def _compute_one(self, report: dict) -> Dict[str, Any]:
        symbol = ((report.get("metadata") or {}).get("symbol")
                  or report.get("symbol") or "?")

        raw_dims = {
            "score":      self._dim_score(report),
            "peer":       self._dim_peer(report),
            "risk":       self._dim_risk(report),
            "conviction": self._dim_conviction(report),
        }

        available = {k: v for k, v in raw_dims.items() if v is not None}
        missing = [k for k, v in raw_dims.items() if v is None]

        # Formal selection ranks require complete dimensions. Missing inputs
        # remain visible in diagnostics but are never silently reweighted.
        if missing:
            return {
                "symbol": symbol,
                "selection_score": None,
                "selection_rank": None,
                "components": {k: (round(v, 2) if v is not None else None)
                               for k, v in raw_dims.items()},
                "components_meta": {
                    "scale": "0_100",
                    "note": "Formal selection score withheld because required dimensions are incomplete.",
                },
                "weight_contributions": {k: 0.0 for k in DEFAULT_WEIGHTS},
                "available_dimensions": sorted(available.keys()),
                "missing_dimensions": sorted(missing),
                "weight_renormalized": False,
                "status": "incomplete_dimensions",
            }

        if not available:
            return {
                "symbol": symbol,
                "selection_score": None,
                "selection_rank": None,
                "components": {k: None for k in DEFAULT_WEIGHTS},
                "components_meta": {
                    "scale": "0_100",
                    "score": "global_comparable_score (common module weights)",
                    "peer": "peer_diagnostic.overall.percentile * 100",
                    "risk": "100 - risk_payload.fundamental.score",
                    "conviction": "decision_confidence.conviction * 100",
                    "note": (
                        "app12: all components normalized to 0-100; "
                        "higher is better."
                    ),
                },
                "weight_contributions": {k: 0.0 for k in DEFAULT_WEIGHTS},
                "available_dimensions": [],
                "missing_dimensions": sorted(missing),
                "weight_renormalized": False,
                "status": "no_dimensions",
            }

        # With the completeness gate above, all dimensions are available here.
        # Keep the existing weighted calculation unchanged for complete records.
        available_weight = sum(self.weights[k] for k in available)
        # P2-03b FIX: if every available dimension has weight 0
        # (possible with custom weights + a report that only
        # populates zero-weight fields), available_weight == 0
        # and the loop below would divide by zero. Return a
        # structured 'no weighted dimensions' result instead
        # of crashing.
        if available_weight <= 0:
            return {
                "symbol": symbol,
                "selection_score": None,
                "selection_rank": None,
                "components": {
                    k: (round(v, 2) if v is not None else None)
                    for k, v in raw_dims.items()
                },
                "components_meta": {
                    "scale": "0_100",
                    "score": "global_comparable_score (common module weights)",
                    "peer": "peer_diagnostic.overall.percentile * 100",
                    "risk": "100 - risk_payload.fundamental.score",
                    "conviction": "decision_confidence.conviction * 100",
                    "note": (
                        "P2-03b: dimensions present but all have "
                        "weight 0; selection_score cannot be "
                        "computed."
                    ),
                },
                "weight_contributions": {k: 0.0 for k in DEFAULT_WEIGHTS},
                "available_dimensions": sorted(available.keys()),
                "missing_dimensions": sorted(missing),
                "weight_renormalized": False,
                "status": "zero_weight_available_dimensions",
            }
        renorm = available_weight < 1.0 - 1e-9

        weighted_sum = 0.0
        contributions = {}
        for k in DEFAULT_WEIGHTS:
            if k in available:
                w_norm = self.weights[k] / available_weight
                contrib = available[k] * w_norm
                contributions[k] = round(contrib, 4)
                weighted_sum += contrib
            else:
                contributions[k] = 0.0

        return {
            "symbol": symbol,
            "selection_score": round(weighted_sum, 2),
            "selection_rank": None,  # filled later
            "components": {k: (round(v, 2) if v is not None else None)
                            for k, v in raw_dims.items()},
            "components_meta": {
                "scale": "0_100",
                "score": "global_comparable_score (common module weights)",
                "peer": "peer_diagnostic.overall.percentile * 100",
                "risk": "100 - risk_payload.fundamental.score",
                "conviction": "decision_confidence.conviction * 100",
                "note": (
                    "app12: all components normalized to 0-100; "
                    "higher is better."
                ),
            },
            "weight_contributions": contributions,
            "available_dimensions": sorted(available.keys()),
            "missing_dimensions": sorted(missing),
            "weight_renormalized": renorm,
            "status": "computed",
        }

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def compute(self, reports: List[dict]) -> List[Dict[str, Any]]:
        """Score all reports, rank by selection_score (1 = best).

        - Invalid entries (non-dict, status != 'ok') are skipped.
        - Symbols with selection_score = None get selection_rank = None
          and appear at the end.
        - Ranking is STANDARD COMPETITION (B-06):
              [90, 90, 80, 80, 80, 70]
           -> ranks [1, 1, 3, 3, 3, 6]
           Tied entries share a rank; the next distinct entry
           skips the tied positions (no dense compaction).
        - Matches peer_engine._competition_ranks exactly.
        - Deterministic given the same input (stable sort by symbol).
        - _RANKING_ALGORITHM = "standard_competition"
        """
        if not isinstance(reports, list):
            return []

        # B2.10: selection scores are cross-sectional only within one ordinal
        # financial period. Partition mixed M6/M7 universes instead of
        # ranking them together or failing the whole batch.
        _period_groups = {}
        for _report in reports:
            if not isinstance(_report, dict) or _report.get("status") != "ok":
                continue
            _input = _report.get("input_data") or {}
            _peer = _report.get("peer_diagnostic") or {}
            _overall = _peer.get("overall") if isinstance(_peer, dict) else {}
            _pk = (_input.get("period_key") if isinstance(_input, dict) else None)
            _pk = _pk or (_overall.get("period_key") if isinstance(_overall, dict) else None)
            _period_groups.setdefault(_pk, []).append(_report)
        if len(_period_groups) > 1:
            _combined = []
            for _pk, _group in _period_groups.items():
                _group_results = self.compute(_group)
                for _item in _group_results:
                    _item["period_key"] = _pk
                    _item["rank_scope"] = "common_period_group"
                    _item["period_group_size"] = len(_group)
                _combined.extend(_group_results)
            return _combined

        # A persisted snapshot ID is the reproducibility boundary for a
        # cross-run rank. If any row supplies one, every ranked row must
        # carry the same ID; mixed or partial snapshot identities fail closed.
        _snapshot_ids = []
        _snapshot_identity_seen = False
        for _report in reports:
            if not isinstance(_report, dict) or _report.get("status") != "ok":
                continue
            _us = _report.get("universe_snapshot")
            _sid = (_us.get("snapshot_id") if isinstance(_us, dict) else None)
            _sid = _sid or _report.get("universe_snapshot_id")
            if _sid:
                _snapshot_identity_seen = True
            _snapshot_ids.append(_sid)
        if _snapshot_identity_seen:
            _nonempty_snapshot_ids = {x for x in _snapshot_ids if x}
            if len(_nonempty_snapshot_ids) != 1 or any(not x for x in _snapshot_ids):
                _reason = (
                    "mixed_universe_snapshots"
                    if len(_nonempty_snapshot_ids) > 1
                    else "universe_snapshot_identity_incomplete"
                )
                return [{
                    "symbol": (((_r.get("metadata") or {}).get("symbol")
                                if isinstance(_r.get("metadata"), dict) else None)
                               or _r.get("symbol") or "?"),
                    "selection_score": None,
                    "selection_rank": None,
                    "available_dimensions": [],
                    "missing_dimensions": list(DEFAULT_WEIGHTS),
                    "weight_renormalized": False,
                    "status": _reason,
                    "universe_snapshot_ids": sorted(_nonempty_snapshot_ids),
                } for _r in reports if isinstance(_r, dict) and _r.get("status") == "ok"]

        # Duplicate symbols cannot be represented unambiguously by the
        # downstream symbol-keyed adapter. Refuse the whole selection batch.
        _symbol_identities = []
        _identity_display = {}
        for _report in reports:
            if isinstance(_report, dict) and _report.get("status") == "ok":
                _meta = _report.get("metadata") or {}
                _sym = (_meta.get("symbol") if isinstance(_meta, dict) else None) or _report.get("symbol")
                if isinstance(_sym, str) and _sym.strip():
                    _identity = unicodedata.normalize("NFKC", _sym).strip().casefold()
                    _symbol_identities.append(_identity)
                    _identity_display.setdefault(_identity, _sym.strip())
        _duplicates = sorted(
            _identity_display[x] for x in set(_symbol_identities)
            if _symbol_identities.count(x) > 1
        )
        if _duplicates:
            return [{
                "symbol": ((_r.get("metadata") or {}).get("symbol")
                           if isinstance(_r.get("metadata"), dict) else None)
                          or _r.get("symbol") or "?",
                "selection_score": None,
                "selection_rank": None,
                "available_dimensions": [],
                "missing_dimensions": list(DEFAULT_WEIGHTS),
                "weight_renormalized": False,
                "status": "duplicate_symbols",
                "duplicate_symbols": _duplicates,
            } for _r in reports if isinstance(_r, dict) and _r.get("status") == "ok"]

        results = []
        for r in reports:
            if not isinstance(r, dict):
                continue
            if r.get("status") != "ok":
                continue
            results.append(self._compute_one(r))

        if not results:
            return []

        # Rank: sort by selection_score DESC, then symbol ASC (deterministic tiebreak)
        scored = [r for r in results if r["selection_score"] is not None]
        unscored = [r for r in results if r["selection_score"] is None]

        scored.sort(key=lambda r: (-r["selection_score"], r["symbol"]))

        # Standard competition ranking (B-06): tied share rank, next skips.
        # e.g. [90, 90, 80, 80, 80, 70] -> [1, 1, 3, 3, 3, 6]
        prev_score = None
        rank = 0
        for i, r in enumerate(scored):
            if prev_score is None or r["selection_score"] != prev_score:
                rank = i + 1
            r["selection_rank"] = rank
            prev_score = r["selection_score"]

        for r in unscored:
            r["selection_rank"] = None

        _source_by_symbol = {}
        for _source in reports:
            if not isinstance(_source, dict) or _source.get("status") != "ok":
                continue
            _meta = _source.get("metadata") or {}
            _sym = (_meta.get("symbol") if isinstance(_meta, dict) else None) or _source.get("symbol")
            if _sym:
                _source_by_symbol[str(_sym)] = _source
        for r in results:
            _source = _source_by_symbol.get(str(r.get("symbol"))) or {}
            _us = _source.get("universe_snapshot") if isinstance(_source, dict) else None
            _row_snapshot_id = (_us.get("snapshot_id") if isinstance(_us, dict) else None)
            _row_snapshot_id = _row_snapshot_id or _source.get("universe_snapshot_id")
            r["universe_snapshot_id"] = _row_snapshot_id
            _source_input = _source.get("input_data") if isinstance(_source, dict) else {}
            _source_peer = _source.get("peer_diagnostic") if isinstance(_source, dict) else {}
            _source_peer = _source_peer if isinstance(_source_peer, dict) else {}
            _source_overall = _source_peer.get("overall") if isinstance(_source_peer.get("overall"), dict) else {}
            r["rank_context"] = {
                "period_key": (_source_input.get("period_key") if isinstance(_source_input, dict) else None)
                               or _source_overall.get("period_key"),
                "rank_scope": _source_overall.get("rank_scope") or r.get("rank_scope"),
                "peer_universe_size": _source_overall.get("total"),
                "score_basis": "global_comparable_score_common_weights",
                "selection_rank": r.get("selection_rank"),
                "selection_score": r.get("selection_score"),
                "authority": "DIAGNOSTIC_ONLY",
            }
            r["ranking_provenance_status"] = (
                "SNAPSHOT_BACKED_REQUIRES_COMPARISON_GATE" if _row_snapshot_id
                else "UNVERIFIED_INPUT_BATCH"
            )
            r["ranking_authority"] = "DIAGNOSTIC_ONLY"
            r["ranking_eligible_for_decision"] = False
            r["ranking_authority_note"] = (
                "A universe snapshot proves reproducibility, not cross-symbol comparability. "
                "Official ranking requires the multi-axis Comparison Gate to PASS."
            )

        return scored + unscored


__all__ = ["SelectionEngine", "MODULE_VERSION", "SCHEMA_VERSION",
           "DEFAULT_WEIGHTS", "RISK_LEVEL_TO_INVERSE",
           "_RANKING_ALGORITHM"]
