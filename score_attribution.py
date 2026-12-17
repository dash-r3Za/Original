# score_attribution.py (v1.1.1)
"""
Score Attribution — Phase 2-C

Decompose score change between two snapshots into per-module contributions.

Approximation note
------------------
FIS economic_regime can change effective module weights between runs.
We do NOT store weights per row in score_history (schema v1).
Therefore attribution uses fixed base weights and reports a residual
that captures weight-drift + non-module effects (policy, risk, flags,
growth_recovery, opportunity_booster).

Field `approximate=True` is always set.

Inputs:
    previous_row: dict from ScoreHistoryStore (has module columns)
    current_row:  dict from ScoreHistoryStore
    weights:      optional dict of module weights (defaults to BASE_WEIGHTS)

Output:
    {
        "available": bool,
        "status": str,              # 'computed' | 'insufficient_data' | 'no_change' | 'invalid_input'
        "approximate": bool,
        "previous_score": float | None,
        "current_score": float | None,
        "delta_total": float | None,
        "per_module": {
            "<module>": {
                "previous": float | None,
                "current": float | None,
                "delta": float | None,
                "weight": float,
                "contribution": float | None,
            }, ...
        },
        "reconstructed_delta": float | None,
        "residual": float | None,
        "residual_share": float | None,
        "attribution_quality": str,     # 'high' | 'medium' | 'low' | 'unknown'
        "dominant_driver": str | None,  # module with largest positive contribution
        "dominant_drag": str | None,    # module with largest negative contribution
    }
"""

import math
from typing import Optional, Dict, Any

MODULE_VERSION = "v1.2.0"  # R1: validated regime-aware historical attribution

MODULES = ("profitability", "growth", "valuation",
           "financial_health", "momentum")

# Default base weights (sum = 1.0)
# app14 (2026-10-18): aligned with core_base.DEFAULT_CONFIG.weights.base_weights
# (the actual active weights). Previously approximated IRAN_HIGH_INFLATION
# profile, causing systematic non-zero residual in attribution.
# Callers that want regime-specific attribution should pass weights=... explicitly.
BASE_WEIGHTS = {
    "profitability":    0.22,
    "growth":           0.29,
    "valuation":        0.21,
    "financial_health": 0.20,
    "momentum":         0.08,
}

# Quality thresholds (residual_share bands)
RESIDUAL_HIGH_THRESHOLD = 0.15
RESIDUAL_MEDIUM_THRESHOLD = 0.40


class ScoreAttributionCalculator:
    """Stateless attribution calculator for two history snapshots."""

    # app12: frozen contract (v1.1.1)
    STATUS_FIRST_PERIOD = "first_period"
    STATUS_COMPUTED = "computed"
    STATUS_NO_CHANGE = "no_change"
    STATUS_INVALID_INPUT = "invalid_input"
    VALID_STATUSES = frozenset({
        "first_period",
        "computed",
        "no_change",
        "invalid_input",
    })

    @staticmethod
    def _safe(v: Any) -> Optional[float]:
        if v is None or isinstance(v, bool):
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(f):
            return None
        return f

    @classmethod
    def _empty(cls, status: str) -> Dict[str, Any]:
        return {
            "available": False,
            "status": status,
            "approximate": True,
            "previous_score": None,
            "current_score": None,
            "delta_total": None,
            "per_module": {},
            "reconstructed_delta": None,
            "residual": None,
            "residual_share": None,
            "attribution_quality": "unknown",
            "dominant_driver": None,
            "dominant_drag": None,
        }

    @classmethod
    def _first_period(cls, curr_score: float) -> Dict[str, Any]:
        """v1.1.0: first period in session — no previous baseline."""
        return {
            "available": True,
            "status": "first_period",
            "approximate": False,
            "previous_score": None,
            "current_score": round(curr_score, 4),
            "delta_total": None,
            "per_module": {},
            "reconstructed_delta": None,
            "residual": None,
            "residual_share": None,
            "attribution_quality": "unknown",
            "dominant_driver": None,
            "dominant_drag": None,
        }

    @classmethod
    def _quality_from_residual_share(cls, share: Optional[float]) -> str:
        if share is None:
            return "unknown"
        # app3: residual_share >= 1.0 means the residual is larger than
        # the total delta. This is not "low quality" — it is invalid
        # attribution (likely coverage change or methodological shift).
        if share >= 1.0:
            return "invalid"
        if share < RESIDUAL_HIGH_THRESHOLD:
            return "high"
        if share < RESIDUAL_MEDIUM_THRESHOLD:
            return "medium"
        return "low"

    @classmethod
    def compute(cls,
                previous_row: Optional[Dict[str, Any]],
                current_row: Optional[Dict[str, Any]],
                weights: Optional[Dict[str, float]] = None,
                previous_weights: Optional[Dict[str, float]] = None
                ) -> Dict[str, Any]:
        """Compute attribution between two snapshots.

        Both rows must have keys: final_score, profitability, growth,
        valuation, financial_health, momentum.

        Never raises.
        """
        if not isinstance(current_row, dict):
            return cls._empty("invalid_input")

        curr_score = cls._safe(current_row.get("final_score"))
        if curr_score is None:
            return cls._empty("invalid_input")

        # v1.1.0: first period in session — no previous baseline
        if previous_row is None:
            return cls._first_period(curr_score)

        if not isinstance(previous_row, dict):
            return cls._empty("invalid_input")

        prev_score = cls._safe(previous_row.get("final_score"))
        if prev_score is None:
            return cls._empty("invalid_input")

        delta_total = curr_score - prev_score

        # R1: validate rather than silently accepting malformed regimes.
        required = set(MODULES)
        def _validated_weights(raw):
            if not isinstance(raw, dict) or set(raw) != required:
                return None, "invalid_keys_or_missing"
            vals = {k: cls._safe(raw.get(k)) for k in MODULES}
            if any(v is None or v < 0 for v in vals.values()):
                return None, "non_finite_or_negative"
            total = sum(vals.values())
            if not math.isfinite(total) or total <= 0 or abs(total - 1.0) > 1e-4:
                return None, "invalid_sum"
            return vals, None

        explicit_current = isinstance(weights, dict)
        current_w, current_err = _validated_weights(weights) if explicit_current else (dict(BASE_WEIGHTS), None)
        if current_err:
            out = cls._empty("invalid_input")
            out.update({"reason": "invalid_current_weights", "weights_source": "invalid",
                        "weights_validation_error": current_err})
            return out
        explicit_previous = isinstance(previous_weights, dict)
        if explicit_previous:
            previous_w, previous_err = _validated_weights(previous_weights)
            if previous_err:
                out = cls._empty("invalid_input")
                out.update({"reason": "invalid_previous_weights", "weights_source": "invalid",
                            "weights_validation_error": previous_err})
                return out
        else:
            previous_w = dict(current_w)
        _weights_source = "explicit_both_periods" if explicit_current and explicit_previous else (
            "explicit_current_only" if explicit_current else "default")
        regime_complete = explicit_current and explicit_previous

        per_module = {}
        reconstructed = 0.0
        all_present = True
        contributions_nonzero = []

        for m in MODULES:
            weight_prev = previous_w.get(m, 0.0)
            weight_curr = current_w.get(m, 0.0)
            weight_m = (weight_prev + weight_curr) / 2.0
            prev_m = cls._safe(previous_row.get(m))
            curr_m = cls._safe(current_row.get(m))

            if prev_m is None or curr_m is None:
                all_present = False
                per_module[m] = {
                    "previous": prev_m,
                    "current": curr_m,
                    "delta": None,
                    "weight": round(weight_m, 6),
                    "contribution": None,
                }
                continue

            delta_m = curr_m - prev_m
            # Exact two-factor bridge for weighted module contribution:
            # Δ(score×weight) = Δscore×avg(weight) + Δweight×avg(score).
            performance_contribution = delta_m * weight_m
            weight_contribution = (weight_curr - weight_prev) * ((curr_m + prev_m) / 2.0)
            contrib_m = performance_contribution + weight_contribution
            reconstructed += contrib_m

            per_module[m] = {
                "previous": round(prev_m, 4),
                "current": round(curr_m, 4),
                "delta": round(delta_m, 4),
                "previous_weight": round(weight_prev, 6),
                "current_weight": round(weight_curr, 6),
                "weight": round(weight_m, 6),
                "performance_contribution": round(performance_contribution, 4),
                "weight_change_contribution": round(weight_contribution, 4),
                "contribution": round(contrib_m, 4),
            }
            if abs(contrib_m) > 1e-9:
                contributions_nonzero.append((m, contrib_m))

        if not all_present:
            # Still allow, but flag lower quality
            pass

        # app13: detect coverage change between snapshots.
        # Rationale: module_scores in score_history are already
        # coverage-blended (final = raw * cov + 50 * (1 - cov)).
        # When coverage changes between periods (e.g. new cash_quality
        # data arrives), the score delta partly reflects COVERAGE,
        # not fundamental change. Attribution in such cases is
        # unreliable. We flag it explicitly rather than recompute.
        _COVERAGE_CHANGE_THRESHOLD = 0.05
        coverage_changed_modules = []
        for m in MODULES:
            ck = "coverage_" + m
            pcov = previous_row.get(ck) if isinstance(previous_row, dict) else None
            ccov = current_row.get(ck) if isinstance(current_row, dict) else None
            if (isinstance(pcov, (int, float)) and not isinstance(pcov, bool)
                    and isinstance(ccov, (int, float)) and not isinstance(ccov, bool)):
                if abs(float(ccov) - float(pcov)) > _COVERAGE_CHANGE_THRESHOLD:
                    coverage_changed_modules.append({
                        "module": m,
                        "from_coverage": round(float(pcov), 4),
                        "to_coverage": round(float(ccov), 4),
                        "delta": round(float(ccov) - float(pcov), 4),
                    })
        coverage_affected = len(coverage_changed_modules) > 0

        residual = delta_total - reconstructed
        # residual_share
        if abs(delta_total) < 1e-9:
            residual_share = None  # avoid div-by-zero
        else:
            residual_share = abs(residual) / abs(delta_total)

        # No change case
        if abs(delta_total) < 1e-9:
            return {
                "available": True,
                "status": "no_change",
                "weights_source": _weights_source,
                "approximate": True,
                "previous_score": round(prev_score, 4),
                "current_score": round(curr_score, 4),
                "delta_total": 0.0,
                "per_module": per_module,
                "reconstructed_delta": round(reconstructed, 4),
                "residual": round(residual, 4),
                "residual_share": None,
                "attribution_quality": "unknown",
                "dominant_driver": None,
                "dominant_drag": None,
            }

        # Find dominant driver / drag
        dominant_driver = None
        dominant_drag = None
        if contributions_nonzero:
            max_pos = max(contributions_nonzero, key=lambda x: x[1])
            min_neg = min(contributions_nonzero, key=lambda x: x[1])
            if max_pos[1] > 0:
                dominant_driver = max_pos[0]
            if min_neg[1] < 0:
                dominant_drag = min_neg[0]

        quality = cls._quality_from_residual_share(residual_share)
        quality_reason = (
            "default_weights_used" if not explicit_current else
            "previous_weight_regime_unavailable" if not explicit_previous else
            "residual_exceeds_delta" if residual_share is not None and residual_share >= 1.0 else
            "residual_high" if residual_share is not None and residual_share >= RESIDUAL_MEDIUM_THRESHOLD else
            "residual_moderate" if residual_share is not None and residual_share >= RESIDUAL_HIGH_THRESHOLD else
            "residual_low" if residual_share is not None else "unknown"
        )
        if not explicit_current:
            quality = "low"
        elif not explicit_previous:
            quality = "low"
        if not all_present or coverage_affected:
            quality = "low" if quality in ("high", "medium") else quality

        return {
            "available": True,
            "status": "computed",
            "weights_source": _weights_source,
            "weight_regime_complete": regime_complete,
            "approximate": True,
            "previous_score": round(prev_score, 4),
            "current_score": round(curr_score, 4),
            "delta_total": round(delta_total, 4),
            "per_module": per_module,
            "reconstructed_delta": round(reconstructed, 4),
            "residual": round(residual, 4),
            "residual_share": round(residual_share, 4)
                if residual_share is not None else None,
            # app3: explicit flag for residual_share >= 1.0
            "residual_exceeds_delta": (
                residual_share is not None and residual_share >= 1.0
            ),
            "residual_exceeds_delta_reason": (
                "residual > delta_total; attribution incomplete. "
                "likely causes: coverage blending, methodological shift, "
                "or pipeline-level effects not captured by module deltas."
                if (residual_share is not None and residual_share >= 1.0)
                else None
            ),
            "attribution_quality": quality,
            "attribution_quality_reason": quality_reason,
            "attribution_quality_actions": (
                ["consult_score_attribution", "check_coverage_change"]
                if coverage_affected
                else ["consult_score_attribution"]
            ),
            "coverage_affected": coverage_affected,
            "coverage_changed_modules": coverage_changed_modules,
            "coverage_affected_note": (
                "Module coverage changed between periods. "
                "The score delta may partly reflect coverage change, "
                "not fundamental improvement. Treat attribution with "
                "caution."
                if coverage_affected else None
            ),
            "dominant_driver": dominant_driver if quality in ("high", "medium") and all_present and not coverage_affected else None,
            "dominant_drag": dominant_drag if quality in ("high", "medium") and all_present and not coverage_affected else None,
        }


__all__ = ["ScoreAttributionCalculator", "MODULE_VERSION",
           "BASE_WEIGHTS", "MODULES"]
