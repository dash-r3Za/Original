# relative_trend_engine.py (v1.3.0 – Phase 9 Step 1)
"""
Relative Trend Engine — cross-symbol rank trajectory over time.

For one symbol, compute its rank and percentile across the recent
periods it appears in, using HistoryStore.get_snapshots_by_period().

Pure computation. No persistence. No mutation. Non-fatal.
"""

import math
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

# app145: patch history
#   v1.3.0  baseline (Phase I trend integrity + model compat)
#   v1.4.0  + app142 (insufficient_data action hint)
MODULE_VERSION = "v1.6.1-M-OBSERVED-SEQUENCE"  # Patch14: strict M1..M999 peer trend axis  # app85: TR-25 rank_slope ordinal x-axis
SCHEMA_VERSION = "relative_trend/v1"
MIN_OBS = 2  # minimum periods to compute a trajectory (legacy)
# Phase I (app118): decision-grade thresholds
TREND_DECISION_MIN_OBS = 5        # for reliability_status == "FULL"
TREND_DECISION_MIN_UNIVERSE = 5   # each period must have >= this many peers
# Phase I step 5 (app122): model-compatibility check fields
MODEL_COMPAT_FIELDS = ("config_hash", "weight_regime_hash",
                       "industry_profile_hash", "model_version")


@dataclass
class RankTrajectoryOutput:
    symbol: str
    status: str = "insufficient_data"
    n_obs: int = 0
    period_keys: List[str] = field(default_factory=list)
    ranks: List[int] = field(default_factory=list)
    percentiles: List[float] = field(default_factory=list)
    universes: List[int] = field(default_factory=list)
    rank_delta: Optional[int] = None
    percentile_delta: Optional[float] = None
    pattern: str = ""
    direction_score: Optional[float] = None
    rank_slope: Optional[float] = None
    # app85 / TR-25: which x-axis basis was used for rank_slope
    rank_slope_basis: Optional[str] = None
    error: Optional[str] = None
    scope: str = "global"
    industry_key: Optional[str] = None

    # Phase I (app118): trend integrity
    trend_coverage: float = 0.0
    reliability_status: str = "UNKNOWN"   # FULL | DEGRADED | WEAK | UNUSABLE
    universe_min: Optional[int] = None
    universe_max: Optional[int] = None
    universe_adequate: bool = False

    # Phase I step 5 (app122): model compatibility
    model_compatibility: str = "UNKNOWN"  # SAME | DEGRADED_MODEL_CHANGE | UNKNOWN
    model_compatibility_detail: Dict[str, Any] = field(default_factory=dict)

    # app36: series identity status
    #   "uniform"         - all snapshots share the same identity
    #   "drift_filtered"  - series had mixed identities; filtered to newest
    #   "no_identity"     - filtered set is empty
    #   None              - not computed
    series_identity_status: Optional[str] = None
    # B-08: explicit comparability level (canonical for consumers).
    #   "FULL"       - uniform identity, no rows dropped
    #   "RESTRICTED" - some rows dropped due to identity drift
    #   "UNKNOWN"    - not computed
    comparability_level: str = "UNKNOWN"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _percentile(rank, universe_size):  # F-98: returns Optional[float]
    """rank=1 → 1.0 (best). rank=universe_size → 0.0 (worst)."""
    # F-98 (app7b): return None for U<3. With 1-2 peers, rank
    # carries no ranking info; percentile would be misleading.
    if universe_size is None or universe_size < 3:
        return None
    try:
        rank = int(rank)
        universe_size = int(universe_size)
    except (TypeError, ValueError):
        return None
    if rank < 1:
        rank = 1
    if rank > universe_size:
        rank = universe_size
    return (universe_size - rank) / (universe_size - 1)


def _slope(xs, ys):
    n = len(xs)
    if n < 2 or n != len(ys):
        return None
    sx = sum(xs)
    sy = sum(ys)
    sxy = sum(x * y for x, y in zip(xs, ys))
    sxx = sum(x * x for x in xs)
    denom = n * sxx - sx * sx
    if abs(denom) < 1e-12:
        return None
    return (n * sxy - sx * sy) / denom


def _ordinal_or_position_x_rte(period_keys):
    """Use canonical M labels for ordering, then compact observed positions."""
    import re as _re14
    if not period_keys:
        return [], False, "empty"
    m_re = _re14.compile(r"^M([1-9][0-9]{0,2})$")
    ordinals = []
    for key in period_keys:
        if not isinstance(key, str) or key != key.strip() or key != key.upper():
            return [], False, "invalid_ordinals"
        match = m_re.fullmatch(key)
        if not match:
            return [], False, "invalid_ordinals"
        ordinals.append(float(int(match.group(1))))
    if any(ordinals[i] >= ordinals[i + 1] for i in range(len(ordinals) - 1)):
        return [], False, "non_monotonic_ordinals"
    return [float(i) for i in range(len(ordinals))], True, "observed_sequence"


class RelativeTrendEngine:
    """Stateless. Caller passes a HistoryStore instance."""

    FLAT_THRESHOLD = 0.05

    def __init__(self, store, window_size: int = 5,
                 period_type: str = "financial_period",
                 min_sector_peers: int = 3):
        self.store = store
        try:
            ws = int(window_size)
        except (TypeError, ValueError):
            ws = 5
        self.window_size = max(2, ws)
        self.period_type = period_type
        try:
            self.min_sector_peers = max(2, int(min_sector_peers))
        except (TypeError, ValueError):
            self.min_sector_peers = 3

    @staticmethod
    def _compute_model_compatibility(series):
        """Phase I step 5 (app122): detect config/code/weight drift
        across periods. Returns (status, detail_dict).

        If any snapshot is missing the compat fields → UNKNOWN.
        If all present and identical → SAME.
        If any differ → DEGRADED_MODEL_CHANGE.
        """
        def _is_blank(v):
            if v is None:
                return True
            if isinstance(v, str) and not v.strip():
                return True
            return False

        seen = {}
        partial_missing = {}
        for fld in MODEL_COMPAT_FIELDS:
            vals = []
            missing = 0
            for s in series:
                v = getattr(s, fld, None)
                if _is_blank(v):
                    missing += 1
                else:
                    vals.append(v)
            if missing == len(series) or not vals:
                # app24: all-missing field → UNKNOWN (contract requirement).
                # Pre-app24 fell through to SAME, silently treating
                # absence-of-evidence as evidence-of-uniformity.
                partial_missing[fld] = {
                    "missing_count": missing,
                    "present_count": 0,
                    "reason": "all_periods_missing",
                }
                continue
            if missing > 0:
                # F-A4: partial missing → contract requires UNKNOWN
                partial_missing[fld] = {
                    "missing_count": missing,
                    "present_count": len(vals),
                }
                continue
            uniq = sorted(set(vals))
            if len(uniq) > 1:
                seen[fld] = {"unique_values": uniq,
                             "missing_count": missing}
        # app46: code_version drift (optional; fires only when >=2
        # periods have non-empty code_version AND they differ)
        _cv_seen_46 = set()
        for _s_46 in series:
            _cv_46 = getattr(_s_46, "code_version", None)
            if isinstance(_cv_46, str) and _cv_46.strip():
                _cv_seen_46.add(_cv_46.strip())
        if len(_cv_seen_46) > 1:
            seen["code_version"] = {"unique_values": sorted(_cv_seen_46)}

        if partial_missing:
            # app29 / MODEL_COMPAT_v2: distinguish "all-missing only industry"
            # (legitimate regime fallback) from actual data issues.
            # Rule:
            #   - Only industry_profile_hash all-missing AND
            #     no other field has partial-missing AND
            #     no other field has differing values
            #     => NOT_APPLICABLE (does not block decision)
            #   - Anything else => UNKNOWN (blocks decision)
            _non_industry = {k: v for k, v in partial_missing.items()
                             if k != "industry_profile_hash"}
            _industry_all_missing = (
                "industry_profile_hash" in partial_missing
                and partial_missing["industry_profile_hash"].get("reason")
                == "all_periods_missing"
            )
            if not _non_industry and not seen and _industry_all_missing:
                return "NOT_APPLICABLE", partial_missing
            return "UNKNOWN", partial_missing
        if seen:
            return "DEGRADED_MODEL_CHANGE", seen
        all_missing = all(
            all(_is_blank(getattr(s, fld, None)) for s in series)
            for fld in MODEL_COMPAT_FIELDS
        )
        if all_missing:
            return "UNKNOWN", {}
        return "SAME", {}

    @staticmethod
    def _compute_reliability_status(
        n_obs: int, window_size: int, universe_adequate: bool
    ) -> str:
        """Phase I (app118): map (n_obs, universe) → reliability status.

        FULL       coverage == 1.0 AND universe adequate
        DEGRADED   0.8 <= coverage < 1.0, or universe inadequate
        WEAK       0.6 <= coverage < 0.8
        UNUSABLE   coverage < 0.6 or n_obs < 3
        """
        if n_obs < 3:
            return "UNUSABLE"
        ws = max(window_size, 1)
        coverage = n_obs / ws
        if coverage >= 1.0:
            base = "FULL"
        elif coverage >= 0.8:
            base = "DEGRADED"
        elif coverage >= 0.6:
            base = "WEAK"
        else:
            base = "UNUSABLE"
        # app11: enforce TREND_DECISION_MIN_OBS for FULL.
        # Previously this constant was declared but never read.
        if base == "FULL" and n_obs < TREND_DECISION_MIN_OBS:
            base = "DEGRADED"
        if base == "FULL" and not universe_adequate:
            return "DEGRADED"
        return base

    def compute_rank_trajectory(self, symbol: str) -> RankTrajectoryOutput:
        """Compute rank trajectory for one symbol across recent periods."""
        sym = str(symbol).upper() if isinstance(symbol, str) else str(symbol)
        out = RankTrajectoryOutput(symbol=sym)

        if not symbol:
            out.status = "no_symbol"
            return out

        try:
            series_newest_first = self.store.get_series(
                str(symbol), self.window_size, period_type=self.period_type
            )
            if not series_newest_first:
                out.status = "insufficient_data"
                out.error = "empty series"
                return out

            # app36: canonical identity + series dedup
            _s0_36 = series_newest_first[0]
            _ch_36 = getattr(_s0_36, "config_hash", None) or ""
            _wrh_36 = getattr(_s0_36, "weight_regime_hash", None) or ""
            _iph_36 = getattr(_s0_36, "industry_profile_hash", None) or ""
            canonical_identity = (_ch_36, _wrh_36, _iph_36)
            _seen_pk_36 = set()
            _filtered_36 = []
            _has_drift_36 = False
            for _s_36 in series_newest_first:
                _sch = getattr(_s_36, "config_hash", None) or ""
                _swrh = getattr(_s_36, "weight_regime_hash", None) or ""
                _siph = getattr(_s_36, "industry_profile_hash", None) or ""
                if (_sch, _swrh, _siph) != canonical_identity:
                    _has_drift_36 = True
                    continue
                _pk_36 = getattr(_s_36, "period_key", None)
                if _pk_36 in _seen_pk_36:
                    continue
                _seen_pk_36.add(_pk_36)
                _filtered_36.append(_s_36)
            if not _filtered_36:
                out.status = "no_identity"
                out.series_identity_status = "no_identity"
                return out
            series_newest_first = _filtered_36
            out.series_identity_status = (
                "drift_filtered" if _has_drift_36 else "uniform"
            )
            # B-08: explicit comparability level
            out.comparability_level = (
                "RESTRICTED" if _has_drift_36 else "FULL"
            )

            period_keys_newest_first = [
                getattr(s, "period_key", "") for s in series_newest_first
            ]
            period_keys = list(reversed(period_keys_newest_first))

            ranks: List[int] = []
            percentiles: List[float] = []
            universes: List[int] = []
            used_periods: List[str] = []

            for pk in period_keys:
                if not pk:
                    continue
                peers = self.store.get_snapshots_by_period(
                    pk, period_type=self.period_type,
                    identity=canonical_identity,
                )
                if not peers:
                    continue
                universe = len(peers)
                my_rank = None
                for i, snap in enumerate(peers):
                    if getattr(snap, "symbol", "").upper() == sym:
                        my_rank = i + 1
                        break
                if my_rank is None:
                    continue
                _pct7 = _percentile(my_rank, universe)  # F-98 (app7b)
                if _pct7 is None:
                    # app11 (2026-11-03): skip period when percentile
                    # cannot be computed (universe < 3). Previously
                    # ranks/universes were appended BEFORE this check,
                    # leaving the parallel arrays misaligned with
                    # percentiles. rank_delta and percentile_delta would
                    # then refer to DIFFERENT periods. All four arrays
                    # now stay synchronized.
                    continue
                used_periods.append(pk)
                ranks.append(my_rank)
                universes.append(universe)
                percentiles.append(round(_pct7, 4))

            out.period_keys = used_periods
            out.ranks = ranks
            out.universes = universes
            out.percentiles = percentiles
            out.n_obs = len(ranks)

            # Phase I (app118): trend integrity
            out.trend_coverage = round(out.n_obs / max(self.window_size, 1), 4)
            if universes:
                out.universe_min = min(universes)
                out.universe_max = max(universes)
                out.universe_adequate = (
                    out.universe_min >= TREND_DECISION_MIN_UNIVERSE
                )
            else:
                out.universe_min = None
                out.universe_max = None
                out.universe_adequate = False
            out.reliability_status = self._compute_reliability_status(
                out.n_obs, self.window_size, out.universe_adequate
            )
            # app37: identity drift in own series downgrades reliability
            if out.series_identity_status == "drift_filtered":
                if out.reliability_status == "FULL":
                    out.reliability_status = "DEGRADED"
                elif out.reliability_status == "DEGRADED":
                    out.reliability_status = "WEAK"

            # Phase I step 5 (app122): model compatibility gate
            try:
                _mc_status, _mc_detail = self._compute_model_compatibility(
                    series_newest_first
                )
                out.model_compatibility = _mc_status
                out.model_compatibility_detail = _mc_detail
                if _mc_status == "DEGRADED_MODEL_CHANGE":
                    # Downgrade reliability — trend may be artificial
                    if out.reliability_status == "FULL":
                        out.reliability_status = "DEGRADED"
                    elif out.reliability_status == "DEGRADED":
                        out.reliability_status = "WEAK"
            except Exception:
                out.model_compatibility = "UNKNOWN"
                out.model_compatibility_detail = {}

            if out.n_obs < MIN_OBS:
                out.status = "insufficient_data"
                out.error = "n_obs=" + str(out.n_obs) + " < MIN_OBS=" + str(MIN_OBS)
                # app142: actionable hint for user
                out.error += (
                    " | action: ensure at least "
                    + str(MIN_OBS) + " distinct period_keys exist for "
                    "this symbol in the history store"
                )
                return out

            # RANK_DELTA_SIGN contract (app9):
            #   rank_delta = previous_rank - current_rank.
            #   Positive = improvement; negative = worsening.
            #   Consumers: decision_engine.sell_sector_deteriorating,
            #   decision_features.f13_sector_rank_delta.
            out.rank_delta = ranks[0] - ranks[-1]
            # F-169 (app4b): percentiles may be empty when universe<3
            # while ranks is non-empty; guard before indexing.
            if len(percentiles) >= 2:
                out.percentile_delta = round(
                    percentiles[-1] - percentiles[0], 4)
            else:
                out.percentile_delta = None

            deltas = [
                percentiles[i + 1] - percentiles[i]
                for i in range(len(percentiles) - 1)
            ]
            out.pattern = "".join(
                "▲" if d > self.FLAT_THRESHOLD
                else ("▼" if d < -self.FLAT_THRESHOLD else "━")
                for d in deltas
            )

            if deltas:
                mean_d = sum(deltas) / len(deltas)
                out.direction_score = round(
                    50.0 + 50.0 * math.tanh(mean_d * 3.0), 2
                )
            else:
                out.direction_score = 50.0

            _xs85, _is_ord85, _rsn85 = _ordinal_or_position_x_rte(used_periods)
            slope_val = _slope(_xs85, percentiles)
            out.rank_slope = round(slope_val, 6) if slope_val is not None else None
            out.rank_slope_basis = ("observed_sequence" if _is_ord85
                                    else "unavailable_" + _rsn85)

            out.status = "computed"
            return out
        except Exception as e:
            out.status = "store_error"
            out.error = type(e).__name__ + ": " + str(e)
            return out

    def compute_sector_rank_trajectory(
        self, symbol: str, industry_key: str
    ) -> RankTrajectoryOutput:
        """Phase A4: rank trajectory WITHIN sector (industry_key).

        Same algorithm as compute_rank_trajectory, but peers are filtered
        to those with the SAME industry_key. Periods with fewer than
        min_sector_peers sector peers are skipped.
        """
        sym = str(symbol).upper() if isinstance(symbol, str) else str(symbol)
        out = RankTrajectoryOutput(
            symbol=sym, scope="sector", industry_key=industry_key
        )

        if not symbol:
            out.status = "no_symbol"
            return out
        if not industry_key or not isinstance(industry_key, str):
            out.status = "missing_industry"
            out.error = "industry_key is empty or invalid"
            return out

        try:
            series_newest_first = self.store.get_series(
                str(symbol), self.window_size, period_type=self.period_type
            )
            if not series_newest_first:
                out.status = "insufficient_data"
                out.error = "empty series"
                return out

            # app36: canonical identity + series dedup
            _s0_36b = series_newest_first[0]
            _ch_36b = getattr(_s0_36b, "config_hash", None) or ""
            _wrh_36b = getattr(_s0_36b, "weight_regime_hash", None) or ""
            _iph_36b = getattr(_s0_36b, "industry_profile_hash", None) or ""
            canonical_identity = (_ch_36b, _wrh_36b, _iph_36b)
            _seen_pk_36b = set()
            _filtered_36b = []
            _has_drift_36b = False
            for _s_36b in series_newest_first:
                _sch_b = getattr(_s_36b, "config_hash", None) or ""
                _swrh_b = getattr(_s_36b, "weight_regime_hash", None) or ""
                _siph_b = getattr(_s_36b, "industry_profile_hash", None) or ""
                if (_sch_b, _swrh_b, _siph_b) != canonical_identity:
                    _has_drift_36b = True
                    continue
                _pk_36b = getattr(_s_36b, "period_key", None)
                if _pk_36b in _seen_pk_36b:
                    continue
                _seen_pk_36b.add(_pk_36b)
                _filtered_36b.append(_s_36b)
            if not _filtered_36b:
                out.status = "no_identity"
                out.series_identity_status = "no_identity"
                return out
            series_newest_first = _filtered_36b
            out.series_identity_status = (
                "drift_filtered" if _has_drift_36b else "uniform"
            )
            # B-08: explicit comparability level
            out.comparability_level = (
                "RESTRICTED" if _has_drift_36b else "FULL"
            )

            period_keys_newest_first = [
                getattr(s, "period_key", "") for s in series_newest_first
            ]
            period_keys = list(reversed(period_keys_newest_first))

            ranks: List[int] = []
            percentiles: List[float] = []
            universes: List[int] = []
            used_periods: List[str] = []

            for pk in period_keys:
                if not pk:
                    continue
                peers_all = self.store.get_snapshots_by_period(
                    pk, period_type=self.period_type,
                    identity=canonical_identity,
                )
                if not peers_all:
                    continue
                peers = [
                    s for s in peers_all
                    if getattr(s, "industry_key", None) == industry_key
                ]
                if len(peers) < self.min_sector_peers:
                    continue
                universe = len(peers)
                my_rank = None
                for i, snap in enumerate(peers):
                    if getattr(snap, "symbol", "").upper() == sym:
                        my_rank = i + 1
                        break
                if my_rank is None:
                    continue
                _pct7 = _percentile(my_rank, universe)  # F-98 (app7b)
                if _pct7 is None:
                    # app11 (2026-11-03): skip period when percentile
                    # cannot be computed (universe < 3). Previously
                    # ranks/universes were appended BEFORE this check,
                    # leaving the parallel arrays misaligned with
                    # percentiles. rank_delta and percentile_delta would
                    # then refer to DIFFERENT periods. All four arrays
                    # now stay synchronized.
                    continue
                used_periods.append(pk)
                ranks.append(my_rank)
                universes.append(universe)
                percentiles.append(round(_pct7, 4))

            out.period_keys = used_periods
            out.ranks = ranks
            out.universes = universes
            out.percentiles = percentiles
            out.n_obs = len(ranks)

            # Phase I (app118): trend integrity
            out.trend_coverage = round(out.n_obs / max(self.window_size, 1), 4)
            if universes:
                out.universe_min = min(universes)
                out.universe_max = max(universes)
                out.universe_adequate = (
                    out.universe_min >= TREND_DECISION_MIN_UNIVERSE
                )
            else:
                out.universe_min = None
                out.universe_max = None
                out.universe_adequate = False
            out.reliability_status = self._compute_reliability_status(
                out.n_obs, self.window_size, out.universe_adequate
            )
            # app37: identity drift in own series downgrades reliability
            if out.series_identity_status == "drift_filtered":
                if out.reliability_status == "FULL":
                    out.reliability_status = "DEGRADED"
                elif out.reliability_status == "DEGRADED":
                    out.reliability_status = "WEAK"

            # Phase I step 5 (app122): model compatibility gate
            try:
                _mc_status, _mc_detail = self._compute_model_compatibility(
                    series_newest_first
                )
                out.model_compatibility = _mc_status
                out.model_compatibility_detail = _mc_detail
                if _mc_status == "DEGRADED_MODEL_CHANGE":
                    if out.reliability_status == "FULL":
                        out.reliability_status = "DEGRADED"
                    elif out.reliability_status == "DEGRADED":
                        out.reliability_status = "WEAK"
            except Exception:
                out.model_compatibility = "UNKNOWN"
                out.model_compatibility_detail = {}

            if out.n_obs < MIN_OBS:
                out.status = "insufficient_data"
                out.error = (
                    "n_obs=" + str(out.n_obs) + " < MIN_OBS=" + str(MIN_OBS)
                )
                return out

            # RANK_DELTA_SIGN contract (app9): same sign as
            # compute_rank_trajectory. Positive = improvement.
            out.rank_delta = ranks[0] - ranks[-1]
            # F-169 (app4b): percentiles may be empty when universe<3
            # while ranks is non-empty; guard before indexing.
            if len(percentiles) >= 2:
                out.percentile_delta = round(
                    percentiles[-1] - percentiles[0], 4)
            else:
                out.percentile_delta = None

            deltas = [
                percentiles[i + 1] - percentiles[i]
                for i in range(len(percentiles) - 1)
            ]
            out.pattern = "".join(
                "▲" if d > self.FLAT_THRESHOLD
                else ("▼" if d < -self.FLAT_THRESHOLD else "━")
                for d in deltas
            )

            if deltas:
                mean_d = sum(deltas) / len(deltas)
                out.direction_score = round(
                    50.0 + 50.0 * math.tanh(mean_d * 3.0), 2
                )
            else:
                out.direction_score = 50.0

            _xs85b, _is_ord85b, _rsn85b = _ordinal_or_position_x_rte(used_periods)
            slope_val = _slope(_xs85b, percentiles)
            out.rank_slope = (
                round(slope_val, 6) if slope_val is not None else None
            )
            out.rank_slope_basis = ("observed_sequence" if _is_ord85b
                                    else "unavailable_" + _rsn85b)

            out.status = "computed"
            return out
        except Exception as e:
            out.status = "store_error"
            out.error = type(e).__name__ + ": " + str(e)
            return out


# === app21: CANONICAL IN-MEMORY TRAJECTORY ===
class _SnapshotCompatShim:
    """Minimal snapshot-like wrapper for model compatibility checks.

    Provides MODEL_COMPAT_FIELDS attributes plus period_key.
    app46: added code_version (optional) for drift detection.
    Used only by build_trajectory_from_peer_series.
    """
    __slots__ = ("period_key", "config_hash", "weight_regime_hash",
                 "industry_profile_hash", "code_version")

    def __init__(self, period_key, config_hash, weight_regime_hash,
                 industry_profile_hash, code_version=None):
        self.period_key = period_key
        self.config_hash = config_hash
        self.weight_regime_hash = weight_regime_hash
        self.industry_profile_hash = industry_profile_hash
        self.code_version = code_version


def build_trajectory_from_peer_series(
    symbol, industry_key, periods, scope="sector",
    window_size=5, min_universe=5,
):
    """Canonical trajectory from in-memory per-period peer data.

    SINGLE SOURCE OF TRUTH for trajectory math. Runtime store path and
    enrichment JSON path MUST both route through here.

    Args:
        symbol:        ticker (informational only)
        industry_key:  canonical industry key; may be None for global
        periods:       list of dicts in CHRONOLOGICAL order. Each dict
                       must contain "peer_diagnostic" or "peer_context".
                       Optionally a "metadata" key with config_hash /
                       weight_regime_hash / industry_profile_hash.
        scope:         "sector" | "global"
        window_size:   max periods to consider (default 5)
        min_universe:  threshold for universe_adequate (default 5)

    Returns:
        dict (superset of legacy _build_sector_trajectory shape) with
        reliability_status, universe_adequate, model_compatibility,
        trend_coverage, universes.

    Invariants:
        - No silent sector -> global fallback.
        - reliability_status uses real universe sizes (not hardcoded True).
        - model_compatibility routed via RTE._compute_model_compatibility.
    """
    try:
        window_size = int(window_size)
    except (TypeError, ValueError):
        window_size = 5
    if window_size < 1:
        window_size = 5

    _EMPTY_BASE = {
        "scope": scope,
        "industry_key": industry_key,
        "n_obs": 0,
        "period_keys": [],
        "ranks": [],
        "percentiles": [],
        "universes": [],
        "rank_delta": None,
        "percentile_delta": None,
        "pattern": "",
        "direction_score": None,
        "rank_slope": None,
        "trend_coverage": 0.0,
        "universe_min": None,
        "universe_max": None,
        "universe_adequate": False,
        "reliability_status": "UNUSABLE",
        "model_compatibility": "UNKNOWN",
        "model_compatibility_detail": {},
        "scope_source": "canonical",
        "period_contract": "monthly_ordinal_M1_M999",
        "n_periods_rejected": 0,
        "rejected_periods": [],
    }

    if scope == "sector" and not industry_key:
        out = dict(_EMPTY_BASE)
        out["status"] = "missing_industry"
        return out

    rows = []
    for p in periods or []:
        if not isinstance(p, dict):
            continue
        pc = p.get("peer_diagnostic") or p.get("peer_context")
        if not isinstance(pc, dict):
            continue

        if scope == "sector":
            sec = pc.get("sector") or {}
            if not isinstance(sec, dict) or not sec.get("available"):
                continue
            sec_o = sec.get("overall") or {}
            r = sec_o.get("rank_in_session") or sec_o.get("rank")
            pct = sec_o.get("percentile")
            u = sec.get("universe_size")
        else:
            overall = pc.get("overall") or {}
            r = overall.get("rank_in_session") or overall.get("rank")
            pct = overall.get("percentile")
            u = pc.get("universe_size")

        if not isinstance(r, int) or isinstance(r, bool):
            continue

        md = p.get("metadata") or {}
        rows.append({
            "period_key": p.get("period", ""),
            "rank": int(r),
            "percentile": (float(pct)
                           if isinstance(pct, (int, float))
                           and not isinstance(pct, bool) else None),
            "universe_size": (int(u)
                              if isinstance(u, int)
                              and not isinstance(u, bool) else None),
            "config_hash": md.get("config_hash"),
            "weight_regime_hash": md.get("weight_regime_hash"),
            "industry_profile_hash": md.get("industry_profile_hash"),
            # app46: code_version (fallback to metadata "version")
            "code_version": (md.get("code_version")
                             or md.get("version")),
        })

    # Patch14: enforce monthly ordinals for direct peer-series callers too.
    import re as _re_p14
    _m_contract_re = _re_p14.compile(r"^M[1-9][0-9]{0,2}$")
    _rejected_periods = []
    _accepted_rows = []
    for _row in rows:
        _key = _row.get("period_key")
        if (isinstance(_key, str) and _key == _key.strip()
                and _key == _key.upper() and _m_contract_re.fullmatch(_key)):
            _accepted_rows.append(_row)
        else:
            _rejected_periods.append({"period_key": _key,
                                      "reason": "outside_monthly_ordinal_contract"})
    rows = _accepted_rows
    # Numeric M-order, never lexical order (M10 must follow M9).
    rows.sort(key=lambda _row: int(_row["period_key"][1:]))
    _EMPTY_BASE["n_periods_rejected"] = len(_rejected_periods)
    _EMPTY_BASE["rejected_periods"] = _rejected_periods

    # app34: row-atomicity. An observation is valid ONLY if BOTH rank
    # and percentile are present. Pre-app34, ranks and pcts were
    # filtered independently, allowing n_obs=5 while trajectory math
    # ran on 4 percentiles - producing temporal misalignment
    # (e.g. P1 -> P3 treated as adjacent, skipping P2).
    valid_rows = [r for r in rows
                  if r["rank"] is not None and r["percentile"] is not None]

    # app39: canonical identity filter + period_key dedup.
    # Mirrors RelativeTrendEngine.compute_rank_trajectory semantics:
    # canonical identity from newest valid row; rows with mismatched
    # identity OR duplicate period_key are dropped. _has_drift_39 is
    # True if any row was dropped for either reason.
    _has_drift_39 = False
    if valid_rows:
        _newest_39 = valid_rows[-1]
        _canon_id_39 = (
            _newest_39.get("config_hash") or "",
            _newest_39.get("weight_regime_hash") or "",
            _newest_39.get("industry_profile_hash") or "",
        )
        _seen_pk_39 = set()
        _filtered_39 = []
        for _r39 in valid_rows:
            _rid_39 = (
                _r39.get("config_hash") or "",
                _r39.get("weight_regime_hash") or "",
                _r39.get("industry_profile_hash") or "",
            )
            if _rid_39 != _canon_id_39:
                _has_drift_39 = True
                continue
            _pk_39 = _r39.get("period_key")
            if _pk_39 in _seen_pk_39:
                _has_drift_39 = True
                continue
            _seen_pk_39.add(_pk_39)
            _filtered_39.append(_r39)
        valid_rows = _filtered_39

    if len(valid_rows) > window_size:
        valid_rows = valid_rows[-window_size:]

    if not valid_rows:
        out = dict(_EMPTY_BASE)
        out["status"] = ("missing_sector_data"
                         if scope == "sector" else "insufficient_data")
        return out

    period_keys = [r["period_key"] for r in valid_rows]
    ranks = [r["rank"] for r in valid_rows]
    pcts = [r["percentile"] for r in valid_rows]
    universes = [r["universe_size"] for r in valid_rows]
    n_obs = len(valid_rows)

    if n_obs < 2:
        out = dict(_EMPTY_BASE)
        out["status"] = "insufficient_data"
        out["n_obs"] = n_obs
        out["period_keys"] = period_keys
        out["ranks"] = ranks
        out["percentiles"] = [round(p, 4) for p in pcts]
        out["universes"] = universes
        out["trend_coverage"] = round(n_obs / window_size, 4)
        _u_present = [u for u in universes if u is not None]
        if _u_present:
            out["universe_min"] = min(_u_present)
            out["universe_max"] = max(_u_present)
        return out

    deltas = [pcts[i + 1] - pcts[i] for i in range(len(pcts) - 1)]
    pattern = "".join(
        "\u25b2" if d > 0.05
        else ("\u25bc" if d < -0.05 else "\u2501")
        for d in deltas
    )

    score = 50.0
    if deltas:
        mean_d = sum(deltas) / len(deltas)
        try:
            score = round(50.0 + 50.0 * math.tanh(mean_d * 3.0), 2)
        except Exception:
            score = 50.0

    _xs85c, _is_ord85c, _rsn85c = _ordinal_or_position_x_rte(period_keys)
    slope_val = (_slope(_xs85c, pcts)
                 if len(pcts) >= 2 else None)

    # app34: universe adequacy requires EVERY valid row to carry a
    # universe_size. Missing universe_size in any row -> not adequate.
    _u_present = [u for u in universes if u is not None]
    if len(_u_present) == n_obs and n_obs > 0:
        u_min = min(_u_present)
        u_max = max(_u_present)
        u_ok = (u_min >= min_universe)
    else:
        u_min = min(_u_present) if _u_present else None
        u_max = max(_u_present) if _u_present else None
        u_ok = False

    rel = RelativeTrendEngine._compute_reliability_status(
        n_obs=n_obs,
        window_size=window_size,
        universe_adequate=u_ok,
    )

    shims = [
        _SnapshotCompatShim(
            period_key=r["period_key"],
            config_hash=r["config_hash"],
            weight_regime_hash=r["weight_regime_hash"],
            industry_profile_hash=r["industry_profile_hash"],
            code_version=r.get("code_version"),
        )
        for r in rows
    ]
    mc_status, mc_detail = RelativeTrendEngine._compute_model_compatibility(
        shims
    )

    # app39: drift flag now derives from the identity filter applied
    # above (app39). Matches class-method behavior in
    # compute_rank_trajectory / compute_sector_rank_trajectory.
    _series_id_status_37 = ("drift_filtered" if _has_drift_39
                            else "uniform")
    if _has_drift_39:
        if rel == "FULL":
            rel = "DEGRADED"
        elif rel == "DEGRADED":
            rel = "WEAK"

    return {
        "status": "computed",
        "scope": scope,
        "industry_key": industry_key,
        "n_obs": n_obs,
        "period_keys": period_keys,
        "ranks": ranks,
        "percentiles": [round(p, 4) for p in pcts],
        "universes": universes,
        # RANK_DELTA_SIGN contract (app9): prev - current.
        # rows are chronological; ranks[0]=oldest, ranks[-1]=newest.
        "rank_delta": ranks[0] - ranks[-1],
        "percentile_delta": (round(pcts[-1] - pcts[0], 4)
                             if len(pcts) >= 2 else None),
        "pattern": pattern,
        "direction_score": score,
        "rank_slope": round(slope_val, 6) if slope_val is not None else None,
        "rank_slope_basis": ("observed_sequence" if _is_ord85c
                              else "unavailable_" + _rsn85c),
        "trend_coverage": round(n_obs / window_size, 4),
        "universe_min": u_min,
        "universe_max": u_max,
        "universe_adequate": u_ok,
        "reliability_status": rel,
        "model_compatibility": mc_status,
        "model_compatibility_detail": mc_detail,
        "scope_source": "canonical",
        "period_contract": "monthly_ordinal_M1_M999",
        "n_periods_rejected": len(_rejected_periods),
        "rejected_periods": _rejected_periods,
        "series_identity_status": _series_id_status_37,
        # B-08: explicit comparability level
        "comparability_level": (
            "RESTRICTED" if _has_drift_39 else "FULL"
        ),
    }


__all__ = [
    "MODULE_VERSION",
    "SCHEMA_VERSION",
    "MIN_OBS",
    "TREND_DECISION_MIN_OBS",
    "TREND_DECISION_MIN_UNIVERSE",
    "MODEL_COMPAT_FIELDS",
    "RankTrajectoryOutput",
    "RelativeTrendEngine",
]
