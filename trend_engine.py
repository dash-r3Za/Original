# trend_engine.py (v1.0.0 – Phase 2 Step 1: Absolute Trend Contract)
"""
Absolute Trend Engine for FIS Product Layer — Phase 2.

Computes time-series trends of a single symbol from its snapshot history.
See PRODUCT_ARCHITECTURE_v1.md §8.

CONSTRAINTS (architecture):
  - No Decision.
  - No Rank.
  - Only score & module trends.
"""

import math
import re
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Any

# app144: patch history
#   v1.0.0  baseline (Phase 2 Absolute Trend)
#   v1.1.0  + app141 (insufficient_data action hint),
#           + app143 (diagnostic block on TrendOutput)
MODULE_VERSION = "v1.7.2-M-OBSERVED-SEQUENCE"  # FINAL: generic M identity plus canonical ordinal axis validation
MIN_OBS = 3
VOLATILITY_RANGE_THRESHOLD = 5.0   # P36 (F-2)
VALID_MODULES = ("profitability", "growth", "valuation",
                 "financial_health", "momentum")
VALID_PERIOD_TYPES = {"financial_period", "market_snapshot"}


@dataclass
class TrendOutput:
    symbol: str
    period_type: str
    window_size: int
    n_obs: int = 0
    status: str = "insufficient_data"

    score_slope: Optional[float] = None
    score_delta_total: Optional[float] = None
    score_first: Optional[float] = None
    score_last: Optional[float] = None
    acceleration: Optional[float] = None

    consistency_score: Optional[float] = None
    continuity_score: float = 100.0

    per_module_trend: Dict[str, Dict[str, Optional[float]]] = field(
        default_factory=dict
    )
    period_keys: List[str] = field(default_factory=list)
    error: Optional[str] = None
    # app143: diagnostic block for UI/auto-retry
    diagnostic: Dict[str, Any] = field(default_factory=dict)
    model_compatibility: str = "UNKNOWN"
    decision_grade: bool = False

    # Stage D (app7): explicit temporal audit fields.
    # Safe defaults preserve backward compatibility.
    n_changes: int = 0                      # actual consecutive transitions
    period_coverage: Optional[float] = None  # n_obs / window_size
    gap_count: int = 0                      # non-consecutive ordinal pairs
    missing_periods: List[str] = field(default_factory=list)

    # app70 / TR-03: explicit shape signal.
    # flat | volatile | monotone_up | monotone_down | mixed | unknown
    shape: str = "unknown"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# === PERIOD HELPERS ===
_Q_RE = re.compile(r"^(\d{4})Q([1-4])$")
_H_RE = re.compile(r"^(\d{4})H([1-2])$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")  # F-179
# Patch15: canonical monthly ordinal labels only; padded M labels are rejected.
_M_RE = re.compile(r"^M([1-9]\d{0,2})$")


def _period_key_is_valid_for_axis(period_type: str, period_key: Any) -> bool:
    """Enforce the approved temporal axis at the trend-engine boundary.

    financial_period: canonical M1..M999 only (no Q/H/date/padded M/M00).
    market_snapshot: valid ISO calendar date only.
    """
    if not isinstance(period_key, str):
        return False
    key = period_key
    if period_type == "financial_period":
        # Generic M is a valid standalone identity, but has no ordinal and
        # cannot be mixed with M1..M999 in a temporal trend sequence.
        return key == "M" or re.fullmatch(r"M[1-9][0-9]{0,2}", key) is not None
    if period_type == "market_snapshot":
        if _DATE_RE.fullmatch(key) is None:
            return False
        try:
            from datetime import date
            date.fromisoformat(key)
            return True
        except (TypeError, ValueError):
            return False
    return False


def period_ordinal(period_type: str, period_key: str) -> Optional[int]:
    """Return an integer ordinal for a period_key, or None if unparsable.

    Phase 0 A-12: canonical labels Mnn / Wnn.
    Legacy YYYYQn / YYYYHn / YYYY-MM-DD still accepted for migration.
    """
    if not isinstance(period_key, str) or not period_key:
        return None
    if period_type == "financial_period":
        # Canonical monthly ordinal M1..M999 only.
        m = _M_RE.match(period_key)
        if m:
            return int(m.group(1))
        # Legacy YYYYQn / YYYYHn (migration)
        m = _Q_RE.match(period_key)
        if m:
            return int(m.group(1)) * 4 + int(m.group(2))
        m = _H_RE.match(period_key)
        if m:
            return int(m.group(1)) * 2 + int(m.group(2))
        return None
    if period_type == "market_snapshot":
        try:
            y, mo, d = period_key.split("-")
            from datetime import date
            return date(int(y), int(mo), int(d)).toordinal()
        except Exception:
            return None
    return None


# === MATH HELPERS ===
def _slope(xs: List[float], ys: List[float]) -> Optional[float]:
    """Ordinary least-squares slope for equally-spaced xs."""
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


def _delta_total(ys: List[float]) -> Optional[float]:
    if len(ys) < 2:
        return None
    return ys[-1] - ys[0]


def _acceleration(ys: List[float]) -> Optional[float]:
    """Slope of successive deltas. Positive = accelerating upward."""
    if len(ys) < 3:
        return None
    deltas = [ys[i + 1] - ys[i] for i in range(len(ys) - 1)]
    xs = list(range(len(deltas)))
    return _slope(xs, deltas)


def _variation_consistency(ys: List[float]) -> Optional[float]:
    """0..100. High = values close to mean. Low = high dispersion.

    app71 / TR-17: renamed from `_consistency` to reflect that this
    is a coefficient-of-variation inverse (0-100 scale), NOT the same
    as gui_display._bt_consistency (R-squared, 0-1) or
    business_trend_score.compute_direction_consistency (directional
    agreement ratio, 0-1). Alias `_consistency` kept for backward compat.
    """
    if len(ys) < 2:
        return None
    n = len(ys)
    mean = sum(ys) / n
    var = sum((y - mean) ** 2 for y in ys) / n
    std = math.sqrt(var)
    cv = std / max(abs(mean), 1e-6)
    return round(100.0 / (1.0 + cv), 4)


# app71 / TR-17: backward-compat alias (do not use in new code)
_consistency = _variation_consistency


def _classify_shape(scores, status, diagnostic):
    """app70 / TR-03: derive explicit shape from scores + status.

    Values: flat | volatile | monotone_up | monotone_down | mixed | unknown

    For status in {no_change, identical_data}: flat
    For status == volatile: volatile
    For status == computed: monotone_up / monotone_down / mixed
    Any other status: unknown
    """
    if status in ("no_change", "identical_data"):
        return "flat"
    if status == "volatile":
        return "volatile"
    if status != "computed":
        return "unknown"
    n = len(scores) if scores else 0
    if n < 2:
        return "unknown"
    eps = 1e-9
    deltas = [scores[i + 1] - scores[i] for i in range(n - 1)]
    if all(d > eps for d in deltas):
        return "monotone_up"
    if all(d < -eps for d in deltas):
        return "monotone_down"
    return "mixed"


def _continuity(period_type: str, period_keys: List[str],
                window_size: int) -> float:
    """0..100. Reflects available-observation coverage; M label jumps are audit-only.

    F-179 (2026-11-01): family-aware
      - M00 sentinel excluded from coverage and ordinal counting
      - Duplicate canonical ordinals are collapsed to one observation
      - Mixed period families (M / Q / H / DATE) -> return 0.0 (invalid)
      - Unparsable keys ignored
      - Fewer than 2 distinct ordinals -> 0.0
    """
    if window_size <= 0:
        return 0.0

    parsed = []
    families = set()
    for k in period_keys:
        if not isinstance(k, str):
            continue
        pk = k.strip()
        if not pk:
            continue
        if pk == "M00":
            continue  # F-179: sentinel excluded
        if _M_RE.match(pk):
            fam = "M"
        elif _Q_RE.match(pk):
            fam = "Q"
        elif _H_RE.match(pk):
            fam = "H"
        elif _DATE_RE.match(pk):
            fam = "DATE"
        else:
            continue
        o = period_ordinal(period_type, pk)
        if o is None:
            continue
        parsed.append((fam, o))
        families.add(fam)

    if len(families) > 1:
        # F-179: mixed families -> invalid, do NOT emit a misleading number
        return 0.0

    seen = set()
    unique_ords = []
    for _, o in parsed:
        if o in seen:
            continue
        seen.add(o)
        unique_ords.append(o)

    n = len(unique_ords)
    if n < 2:
        return 0.0

    coverage = min(1.0, n / float(window_size))
    # Owner-approved M contract v1.1: observed M periods are consecutive
    # observations for analysis. A skipped label is not a missing data slot
    # and must not reduce continuity or slope. Original labels remain in
    # period_keys/diagnostics for provenance.
    if period_type == "financial_period" and families == {"M"}:
        return round(100.0 * coverage, 4)
    gaps = sum(
        1 for i in range(1, n)
        if (unique_ords[i] - unique_ords[i - 1]) != 1
    )
    gap_penalty = 0.7 ** gaps
    return round(100.0 * coverage * gap_penalty, 4)


def _ordinal_or_position_x(
    period_type,
    period_keys,
    diag,
):
    """app69 / TR-04+TR-22+TR-25: choose ordinal vs position x-axis.

    Returns (xs, is_ordinal, ordinals).
      xs          : [float, ...] x-axis (length == len(period_keys))
      is_ordinal  : True when every period_key mapped to a valid ordinal
                    AND all keys belong to the same family
      ordinals    : list of ints (empty when not ordinal)

    Side effects:
      diag['x_axis_basis']         = 'observed_m_sequence' | 'ordinal' | 'unavailable' | 'empty'
      diag['x_axis_reason']        = None | 'invalid_ordinals' | 'mixed_families' |
                                     'non_monotonic_ordinals' | 'no_periods'
      diag['x_axis_invalid_keys']  = [{index, period_key}, ...]
      diag['x_axis_families']      = sorted family list (mixed only)
    """
    n = len(period_keys)
    if n == 0:
        diag["x_axis_basis"] = "empty"
        diag["x_axis_reason"] = "no_periods"
        return [], False, []

    ordinals = []
    invalid = []
    families = set()

    for i, pk in enumerate(period_keys):
        o = period_ordinal(period_type, pk)
        if o is None:
            invalid.append({"index": i, "period_key": pk})
            ordinals.append(None)
            continue
        ordinals.append(o)
        if isinstance(pk, str):
            pk_s = pk.strip()
            if _M_RE.match(pk_s):
                families.add("M")
            elif _Q_RE.match(pk_s):
                families.add("Q")
            elif _H_RE.match(pk_s):
                families.add("H")
            elif _DATE_RE.match(pk_s):
                families.add("DATE")

    if invalid:
        diag["x_axis_basis"] = "unavailable"
        diag["x_axis_reason"] = "invalid_ordinals"
        diag["x_axis_invalid_keys"] = invalid
        return [], False, []

    if len(families) > 1:
        diag["x_axis_basis"] = "unavailable"
        diag["x_axis_reason"] = "mixed_families"
        diag["x_axis_families"] = sorted(families)
        return [], False, []

    if any(ordinals[i] >= ordinals[i + 1] for i in range(len(ordinals) - 1)):
        diag["x_axis_basis"] = "unavailable"
        diag["x_axis_reason"] = "non_monotonic_ordinals"
        return [], False, []

    # For owner-defined monthly M periods, the available observations form
    # the analysis sequence. M6,M7,M9,M10 therefore maps to 0,1,2,3.
    # Keep numeric ordinals separately for provenance and monotonic checks.
    if period_type == "financial_period" and families == {"M"}:
        diag["x_axis_basis"] = "observed_m_sequence"
        diag["x_axis_reason"] = None
        diag["original_m_ordinals"] = [int(o) for o in ordinals]
        diag["label_discontinuities_ignored"] = [
            {"from": f"M{int(ordinals[i])}", "to": f"M{int(ordinals[i+1])}",
             "skipped_labels": [f"M{x}" for x in range(int(ordinals[i])+1, int(ordinals[i+1]))]}
            for i in range(len(ordinals)-1) if ordinals[i+1] - ordinals[i] > 1
        ]
        return [float(i) for i in range(n)], True, [int(o) for o in ordinals]
    diag["x_axis_basis"] = "ordinal"
    diag["x_axis_reason"] = None
    return [float(o) for o in ordinals], True, [int(o) for o in ordinals]


def _acceleration_ordinal(xs_ord, ys):
    """app69: ordinal-aware acceleration.

    For each adjacent pair, rate = (y[i+1]-y[i]) / (x[i+1]-x[i]).
    Return OLS slope of rate vs midpoint of the pair.

    For complete (no-gap) series this equals _acceleration(ys) because
    ordinals step by 1 (slope is offset-invariant).
    """
    n = len(ys)
    if n < 3 or len(xs_ord) != n:
        return None
    rates = []
    midpoints = []
    for i in range(n - 1):
        gap = xs_ord[i + 1] - xs_ord[i]
        if gap <= 0:
            return None
        rate = (ys[i + 1] - ys[i]) / gap
        mid = (xs_ord[i] + xs_ord[i + 1]) / 2.0
        rates.append(rate)
        midpoints.append(mid)
    return _slope(midpoints, rates)


def _per_module_trend(
    series,
    period_type="financial_period",
):
    """Per-module slope and delta over the series (chronological).

    B-10: x-axis uses the ACTUAL position of each present value.
    app69 / TR-04+TR-22+TR-25: ordinal when possible.
    app81 fix (external review): compute axis ATOMICALLY once for the
    whole series (via _ordinal_or_position_x), then each module uses
    a subset. Previously this function mixed ordinal + position
    per-iteration, which silently broke TR-25 when SOME period_keys
    were invalid. Now no mixed axis is possible.
    """
    result: Dict[str, Dict[str, Optional[float]]] = {}
    _n = len(series) if series else 0
    _all_pks: List[str] = []
    for s in series:
        pk_s = getattr(s, "period_key", "")
        _all_pks.append(pk_s if isinstance(pk_s, str) else "")
    _axis_diag: Dict[str, Any] = {}
    _axis_xs, _axis_is_ordinal, _ = _ordinal_or_position_x(
        period_type, _all_pks, _axis_diag,
    )
    _axis_reason = _axis_diag.get("x_axis_reason")

    for mod in VALID_MODULES:
        xs: List[float] = []
        ys: List[float] = []
        pks: List[str] = []
        for i, s in enumerate(series):
            v = (s.module_scores or {}).get(mod)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                ys.append(float(v))
                pks.append(_all_pks[i])
                if _axis_is_ordinal and len(_axis_xs) == _n:
                    xs.append(_axis_xs[i])
        _slope_value = (_slope(xs, ys)
                        if len(ys) >= 2 and len(xs) == len(ys) else None)
        result[mod] = {
            "slope": (round(_slope_value, 6)
                      if _slope_value is not None else None),
            "delta": (round(ys[-1] - ys[0], 6) if len(ys) >= 2 else None),
            "n_obs": len(ys),
            "period_keys": pks,
            "x_axis_uses_ordinal": _axis_is_ordinal,
            "x_axis_basis": _axis_diag.get("x_axis_basis"),
            "x_axis_reason": _axis_reason,
        }
    return result


# === STAGE D HELPERS (app7) ===
def _label_from_ordinal(ordinal, period_type):
    """Stage D + F-176 (2026-11-01): ordinal -> label. M (1..999, no padding)."""
    if not isinstance(ordinal, int):
        return str(ordinal)
    if period_type == "financial_period":
        if 1 <= ordinal <= 999:
            return "M" + str(ordinal)
    return str(ordinal)


def _dedupe_by_period(series):
    """Stage D: last-wins dedupe by period_key; first-occurrence order.

    app7b fix: previously the surviving entry was placed at its
    LAST-occurrence position, which re-ordered the series when
    duplicates were interleaved (e.g., M1, M2, M1, M3 -> M2, M1, M3).
    That broke chronological order for compute_from_series.

    Correct semantic:
        position = FIRST occurrence of the period_key
        value    = LAST snapshot for that period_key
    Example:
        [M1=10, M2=20, M1=99, M3=30]  ->  [M1=99, M2=20, M3=30]

    Rows without period_key are kept in place (cannot dedupe safely).
    """
    if not isinstance(series, list):
        return series
    first_pos = {}
    last_value = {}
    for i, s in enumerate(series):
        pk = getattr(s, "period_key", None)
        if isinstance(pk, str) and pk:
            if pk not in first_pos:
                first_pos[pk] = i
            last_value[pk] = s
    if not first_pos:
        return series
    out = []
    for i, s in enumerate(series):
        pk = getattr(s, "period_key", None)
        if isinstance(pk, str) and pk:
            if first_pos.get(pk) == i:
                out.append(last_value[pk])
        else:
            out.append(s)
    return out


def _audit_sequence(period_type, period_keys):
    """Stage D: (n_changes, gap_count, missing_periods).

    Under the owner-approved M contract, skipped labels do not represent
    missing observations. For M sequences, report observed transitions only;
    preserve original labels elsewhere for audit.
    """
    ordinals = []
    for pk in period_keys:
        o = period_ordinal(period_type, pk)
        if isinstance(o, int):
            ordinals.append(o)
    n_changes = 0
    gap_count = 0
    missing = []
    if len(ordinals) >= 2:
        for i in range(1, len(ordinals)):
            delta = ordinals[i] - ordinals[i - 1]
            if delta > 0:
                n_changes += 1
                # M label jumps are ignored under contract v1.1.
                if period_type != "financial_period" and delta > 1:
                    gap_count += 1
                    for missing_o in range(ordinals[i - 1] + 1, ordinals[i]):
                        missing.append(_label_from_ordinal(missing_o, period_type))
    return n_changes, gap_count, missing


def compute_trend_pair(store, symbol,
                        period_type="financial_period"):
    """Stage D: return (primary_5, extended_8) without merging.

    primary_5  : window_size=5, BASELINE_ASSUMPTION (always attempted)
    extended_8 : window_size=8, may return status='insufficient_data'
    """
    primary = compute_absolute_trend(
        store, symbol, window_size=5, period_type=period_type,
    )
    extended = compute_absolute_trend(
        store, symbol, window_size=8, period_type=period_type,
    )
    # P1-2: enforce strict window contract for extended
    if extended.status == "computed" and extended.n_obs < 8:
        extended.status = "insufficient_data"
        extended.error = "strict_window: n_obs={} < window_size=8".format(
            extended.n_obs)
        extended.diagnostic["strict_window_applied"] = True
        extended.diagnostic["required_window_size"] = 8
    return primary, extended


# === MAIN FUNCTIONS ===
def compute_from_series(series: List[Any], symbol: str,
                        window_size: int,
                        period_type: str = "financial_period",
                        require_full_window: bool = False) -> TrendOutput:
    """Pure trend computation from a chronological list of Snapshots.

    `series` must be ordered oldest→newest. `series` may be shorter than
    `window_size`; the shorter length is honored and reflected in
    continuity_score.
    """
    out = TrendOutput(
        symbol=symbol.upper() if isinstance(symbol, str) else str(symbol),
        period_type=period_type,
        window_size=window_size,
    )

    # app143: populate diagnostic block
    out.diagnostic = {
        "window_size": window_size,
        "min_obs_required": MIN_OBS,
        "period_type": period_type,
    }

    if period_type not in VALID_PERIOD_TYPES:
        out.status = "invalid_input"
        out.error = f"invalid period_type: {period_type!r}"
        out.diagnostic["n_obs_found"] = 0
        out.diagnostic["reason"] = "invalid_period_type"
        return out

    if not isinstance(series, list) or not series:
        out.status = "insufficient_data"
        out.error = "empty series"
        return out

    # FIS M-axis contract: duplicate period IDs for one symbol are invalid.
    # Never silently collapse duplicates (last-wins hides data corruption).
    seen_periods = set()
    duplicate_periods = []
    for item in series:
        key = getattr(item, "period_key", None)
        if isinstance(key, str) and key:
            if key in seen_periods:
                duplicate_periods.append(key)
            else:
                seen_periods.add(key)
    if duplicate_periods:
        out.status = "invalid_input"
        out.error = "duplicate period identifiers for one symbol"
        out.diagnostic["reason"] = "duplicate_symbol_period"
        out.diagnostic["duplicate_period_keys"] = sorted(
            set(duplicate_periods),
            key=lambda x: int(x[1:]) if x.startswith("M") and x[1:].isdigit() else 10**9,
        )
        out.diagnostic["n_obs_found"] = len(series)
        return out

    # Patch14: enforce the approved period contract here as a second line
    # of defence. Historical legacy rows remain in storage for audit, but
    # cannot enter a financial-period trend calculation.
    rejected_periods = []
    accepted_series = []
    for item in series:
        key = getattr(item, "period_key", None)
        if _period_key_is_valid_for_axis(period_type, key):
            accepted_series.append(item)
        else:
            rejected_periods.append({
                "period_key": key,
                "reason": "period_key_outside_approved_axis",
            })
    series = accepted_series
    out.diagnostic["period_contract"] = (
        "monthly_ordinal_M1_M999" if period_type == "financial_period"
        else "valid_iso_calendar_date"
    )
    out.diagnostic["n_periods_rejected"] = len(rejected_periods)
    if rejected_periods:
        out.diagnostic["rejected_periods"] = rejected_periods

    period_keys = [getattr(s, "period_key", "") for s in series]
    out.period_keys = period_keys
    out.n_obs = len(series)
    out.continuity_score = _continuity(period_type, period_keys, window_size)

    if len(series) < MIN_OBS:
        out.status = "insufficient_data"
        out.error = (
            f"valid_periods={len(series)} < MIN_OBS={MIN_OBS}; "
            "legacy or invalid period keys are excluded"
        )
        out.diagnostic["n_obs_found"] = len(series)
        out.diagnostic["reason"] = "insufficient_valid_periods"
        out.diagnostic["min_obs_required"] = MIN_OBS
        out.per_module_trend = _per_module_trend(series, period_type)
        return out

    # A time series must be supplied oldest-to-newest with strictly
    # increasing original M identities. For computation, present M records
    # are treated as consecutive observations; skipped labels are not gaps.
    ordinals_for_order = [period_ordinal(period_type, key) for key in period_keys]
    if any(v is None for v in ordinals_for_order) or any(
        ordinals_for_order[i] >= ordinals_for_order[i + 1]
        for i in range(len(ordinals_for_order) - 1)
    ):
        out.status = "invalid_input"
        out.error = "period keys are not strictly increasing on the approved axis"
        out.diagnostic["n_obs_found"] = len(series)
        out.diagnostic["reason"] = "non_monotonic_period_sequence"
        out.diagnostic["x_axis_basis"] = "unavailable"
        out.diagnostic["x_axis_reason"] = "non_monotonic_ordinals"
        return out

    # Stage D (app7): temporal audit fields (best-effort)
    try:
        _nc, _gc, _miss = _audit_sequence(period_type, period_keys)
        out.n_changes = _nc
        out.gap_count = _gc
        out.missing_periods = _miss
        if period_type == "financial_period":
            _ords = [period_ordinal(period_type, key) for key in period_keys]
            out.diagnostic["label_discontinuities_ignored"] = [
                {"from": f"M{int(_ords[i])}", "to": f"M{int(_ords[i+1])}",
                 "skipped_labels": [f"M{x}" for x in range(int(_ords[i])+1, int(_ords[i+1]))]}
                for i in range(len(_ords)-1)
                if _ords[i] is not None and _ords[i+1] is not None and _ords[i+1]-_ords[i] > 1
            ]
        if window_size > 0:
            out.period_coverage = round(len(series) / float(window_size), 4)
        else:
            out.period_coverage = 0.0
    except Exception:
        out.n_changes = 0
        out.gap_count = 0
        out.missing_periods = []
        out.period_coverage = None

    scores: List[float] = []
    valid_period_keys: List[str] = []
    rejected_scores = []
    for s in series:
        v = getattr(s, "final_score", None)
        key = getattr(s, "period_key", "")
        valid = (not isinstance(v, bool) and isinstance(v, (int, float))
                 and math.isfinite(float(v)) and 0.0 <= float(v) <= 100.0)
        if valid:
            scores.append(float(v))
            valid_period_keys.append(key)
        else:
            rejected_scores.append({"period_key": key, "value": repr(v),
                                    "reason": "score_must_be_finite_non_boolean_0_100"})
    if rejected_scores:
        out.diagnostic["rejected_scores"] = rejected_scores
        out.diagnostic["n_scores_rejected"] = len(rejected_scores)

    if len(scores) < MIN_OBS:
        out.status = "insufficient_data"
        out.error = (f"n_obs={len(scores)} < MIN_OBS={MIN_OBS}")
        # app141: actionable hint for user
        out.error += (
            " | action: run analysis multiple times with distinct "
            "last_update values (one per period) to accumulate snapshots"
        )
        out.diagnostic["n_obs_found"] = len(scores)
        out.diagnostic["reason"] = "insufficient_observations"
        out.per_module_trend = _per_module_trend(series, period_type)
        return out

    # P1-2: strict window check (extended=8 requires full window)
    if require_full_window and len(series) < window_size:
        out.status = "insufficient_data"
        out.error = "strict_window: n_obs={} < window_size={}".format(
            len(series), window_size)
        out.diagnostic["n_obs_found"] = len(scores)
        out.diagnostic["reason"] = "strict_window_unsatisfied"
        out.diagnostic["strict_window_applied"] = True
        out.diagnostic["required_window_size"] = window_size
        out.per_module_trend = _per_module_trend(series, period_type)
        return out

    # app106 / external review: build x-axis from VALID-score periods only.
    # Bug (pre-app106): xs from all period_keys, scores from valid subset.
    # Mismatch → _slope None → coerced to 0.0 → flat trend falsely reported.
    if len(valid_period_keys) < len(period_keys):
        out.diagnostic["valid_score_periods"] = len(valid_period_keys)
        out.diagnostic["missing_score_periods"] = [
            pk for pk in period_keys
            if pk not in set(valid_period_keys)
        ]
    xs, _is_ordinal_x, _ordinals_x = _ordinal_or_position_x(
        period_type, valid_period_keys, out.diagnostic,
    )
    out.score_first = round(scores[0], 4)
    out.score_last = round(scores[-1], 4)
    out.score_delta_total = round(scores[-1] - scores[0], 6)
    if _is_ordinal_x and len(xs) == len(scores):
        _slope_value = _slope(xs, scores)
        out.score_slope = (round(_slope_value, 6)
                           if _slope_value is not None else None)
        _accel_value = _acceleration_ordinal(xs, scores)
        out.acceleration = (round(_accel_value, 6)
                            if _accel_value is not None else None)
        out.diagnostic["acceleration_basis"] = out.diagnostic.get("x_axis_basis", "ordinal")
    else:
        # Do not manufacture a time axis from list positions. Keep the
        # chronological first-to-last delta, but withhold time-normalized
        # slope and acceleration until period identity is valid.
        out.score_slope = None
        out.acceleration = None
        out.diagnostic["acceleration_basis"] = "unavailable_invalid_periods"
        out.diagnostic["time_axis_metrics_available"] = False
    out.consistency_score = _variation_consistency(scores)
    out.per_module_trend = _per_module_trend(series, period_type)

    # app59_identical_data: detect synthetic/same data
    _distinct_prefixes = set()
    for _pk in period_keys:
        if isinstance(_pk, str) and len(_pk) >= 10:
            _distinct_prefixes.add(_pk[:10])
    _all_same_day = len(_distinct_prefixes) == 1 and len(period_keys) >= 3
    _all_same_scores = (max(scores) - min(scores)) < 1e-9 if scores else False
    if _all_same_day and _all_same_scores:
        out.status = "identical_data"
        out.error = (
            "All snapshots share the same calendar day AND identical "
            "final_score. Likely synthetic or repeated input."
        )
        out.diagnostic["reason"] = "identical_data_detected"
        out.diagnostic["distinct_days"] = len(_distinct_prefixes)
    else:
        # P36 (F-2): distinguish true flat from volatile-flat.
        _range = (max(scores) - min(scores)) if scores else 0.0
        out.diagnostic["score_range"] = round(_range, 4)
        if abs(out.score_delta_total) < 1e-9:
            if _range > VOLATILITY_RANGE_THRESHOLD:
                out.status = "volatile"
                out.error = (
                    f"first==last but range={_range:.2f} > "
                    f"{VOLATILITY_RANGE_THRESHOLD}; series is volatile"
                )
                out.diagnostic["reason"] = "volatile_flat_series"
                out.diagnostic["identical_data_suspected"] = False
            else:
                out.status = "no_change"
                # app6: distinguish a genuinely flat trend from a
                # synthetic series (all snapshots on the same calendar
                # day with identical score). AI consumers need this to
                # decide whether the flat signal is informative.
                _pk_prefixes = set()
                for _pk in period_keys:
                    if isinstance(_pk, str) and len(_pk) >= 10:
                        _pk_prefixes.add(_pk[:10])
                _all_same_day = (
                    len(_pk_prefixes) == 1 and len(period_keys) >= 3
                )
                if _all_same_day and _range == 0.0:
                    out.diagnostic["identical_data_suspected"] = True
                    out.diagnostic["distinct_days"] = len(_pk_prefixes)
                    out.error = (
                        "all snapshots share the same calendar day and "
                        "identical final_score; trend is not informative"
                    )
                else:
                    out.diagnostic["identical_data_suspected"] = False
                    out.diagnostic["distinct_days"] = len(_pk_prefixes)
        else:
            out.status = "computed"

    # app143: populate success diagnostic
    out.diagnostic["n_obs_found"] = len(scores)
    out.diagnostic["reason"] = "computed_ok"

    # app70 / TR-03: explicit shape classification
    try:
        out.shape = _classify_shape(scores, out.status, out.diagnostic)
        out.diagnostic["shape_basis"] = "explicit"
    except Exception:
        out.shape = "unknown"
        out.diagnostic["shape_basis"] = "error"

    # Model/build compatibility is separate from the M-axis identity.
    # Execution timestamps are never used as a substitute for model identity.
    model_versions = []
    for _snap in series:
        _mv = getattr(_snap, "scoring_logic_hash", None)
        if _mv in (None, ""):
            _mv = getattr(_snap, "model_version", None)
        model_versions.append(_mv)
    present_versions = [v for v in model_versions if v not in (None, "")]
    if not present_versions or len(present_versions) != len(model_versions):
        out.model_compatibility = "UNKNOWN"
        out.decision_grade = False
    elif len(set(map(str, present_versions))) > 1:
        out.model_compatibility = "DEGRADED_MODEL_CHANGE"
        out.decision_grade = False
    else:
        out.model_compatibility = "SAME"
        out.decision_grade = True
    out.diagnostic["model_compatibility"] = out.model_compatibility
    out.diagnostic["decision_grade"] = out.decision_grade
    return out


def compute_absolute_trend(store: Any, symbol: str,
                            window_size: int = 5,
                            period_type: str = "financial_period"
                            ) -> TrendOutput:
    """Convenience wrapper: query HistoryStore, then compute_from_series.

    Store must expose `.get_series(symbol, n, period_type=...) -> list`
    returning snapshots ordered newest-first (canonical contract of
    HistoryStore.get_series).
    """
    try:
        series_newest_first = store.get_series(
            symbol, window_size, period_type=period_type
        )
    except Exception as e:
        out = TrendOutput(
            symbol=symbol.upper() if isinstance(symbol, str) else str(symbol),
            period_type=period_type,
            window_size=window_size,
        )
        out.status = "store_error"
        out.error = f"{type(e).__name__}: {e}"
        return out

    series_chronological = list(reversed(series_newest_first or []))
    return compute_from_series(
        series_chronological, symbol, window_size, period_type
    )


__all__ = [
    "MODULE_VERSION", "MIN_OBS", "VALID_MODULES", "VALID_PERIOD_TYPES",
    "TrendOutput", "compute_trend_pair",
]
