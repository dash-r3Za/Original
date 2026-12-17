"""
gold_validation.py — Per-window gold comparison validator (v1.0.0).

Implements per-window eligibility.
Fixes the group-null bug in gui_display._get_gold_alpha
(where any single extreme window nulled all three windows).

Design constraints:
  - No imports from gui_display / analysis_summary (avoid circular)
  - Pure function: caller provides all inputs
  - Returns structured dict, never raises
  - All checks explicit and reportable
"""

import math

MODULE_VERSION = "v1.0.0"


def _is_finite(x):
    if isinstance(x, bool):
        return False
    if not isinstance(x, (int, float)):
        return False
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _transitions_in_window(transitions, window_definition):
    """Return split-audit transitions inside the given window.

    Example: window {'from':'M2','to':'M5'} includes M2->M3, M3->M4, M4->M5.
    Returns [] on any ambiguity (conservative).
    """
    if not isinstance(window_definition, dict):
        return []
    if not isinstance(transitions, list):
        return []
    w_from = window_definition.get("from")
    w_to = window_definition.get("to")
    if not w_from or not w_to:
        return []

    labels = []
    for t in transitions:
        if not isinstance(t, dict):
            continue
        fp = t.get("from_period")
        tp = t.get("to_period")
        if fp and fp not in labels:
            labels.append(fp)
        if tp and tp not in labels:
            labels.append(tp)

    if w_from not in labels or w_to not in labels:
        return []

    i_from = labels.index(w_from)
    i_to = labels.index(w_to)
    if i_from >= i_to:
        return []

    relevant = []
    for t in transitions:
        if not isinstance(t, dict):
            continue
        fp = t.get("from_period")
        tp = t.get("to_period")
        if fp in labels and tp in labels:
            fi = labels.index(fp)
            ti = labels.index(tp)
            if fi >= i_from and ti <= i_to:
                relevant.append(t)
    return relevant


def classify_gold_window(
    window,
    value,
    *,
    trust_level=None,
    alpha_status=None,
    window_definition=None,
    gold_prices=None,
    split_status=None,
    split_transitions=None,
    threshold=0.9,
):
    """Per-window classification of gold relative return.

    Args:
      window:             '1m' | '3m' | '5m'
      value:              computed gold_relative_return for this window
      trust_level:        'verified' | 'suspected' | 'unverified' | None
      alpha_status:       alias for trust_level (either works)
      window_definition:  {'from': 'M4', 'to': 'M5'}
      gold_prices:        {'M4': 18890000, 'M5': 23100000, ...}
      split_status:       'VERIFIED' | 'SUSPECTED' | None
      split_transitions:  list from split audit
      threshold:          abs(value) threshold for extreme (default 0.9)

    Returns:
      {
        'window': str,
        'eligible': bool,
        'value': float | None,
        'raw': float | None,
        'reason': str,
        'checks': {
          'source_trusted': bool,
          'period_aligned': bool,
          'gold_price_valid': bool,
          'numeric_finite': bool,
          'denominator_valid': bool,
          'split_status_available': bool,
          'window_splits_clean': bool,
          'within_threshold': bool,
        },
      }
    """
    out = {
        "window": window,
        "eligible": False,
        "value": None,
        "raw": value if _is_finite(value) else None,
        "reason": None,
        "checks": {
            "source_trusted": False,
            "period_aligned": False,
            "gold_price_valid": False,
            "numeric_finite": False,
            "denominator_valid": False,
            "split_status_available": False,
            "window_splits_clean": False,
            "within_threshold": False,
        },
    }

    # 1. Source trust
    tl = trust_level if trust_level is not None else alpha_status
    out["checks"]["source_trusted"] = (tl == "verified")

    # 2. Period alignment
    if (isinstance(window_definition, dict)
            and window_definition.get("from")
            and window_definition.get("to")):
        out["checks"]["period_aligned"] = True

    # 3. Gold price valid
    if isinstance(gold_prices, dict) and isinstance(window_definition, dict):
        fp = gold_prices.get(window_definition.get("from"))
        tp = gold_prices.get(window_definition.get("to"))
        out["checks"]["gold_price_valid"] = (
            _is_finite(fp) and _is_finite(tp) and float(fp) != 0
        )

    # 4. Numeric finite
    out["checks"]["numeric_finite"] = _is_finite(value)

    # 5. Denominator valid
    if (out["checks"]["gold_price_valid"]
            and isinstance(window_definition, dict)):
        fp = gold_prices.get(window_definition.get("from"))
        tp = gold_prices.get(window_definition.get("to"))
        g_ret = (float(tp) / float(fp)) - 1.0
        out["checks"]["denominator_valid"] = (1.0 + g_ret) != 0

    # 6. Split status available
    out["checks"]["split_status_available"] = (
        split_status in ("VERIFIED", "SUSPECTED")
    )

    # 7. Window splits clean
    if split_status == "VERIFIED":
        out["checks"]["window_splits_clean"] = True
    elif split_status == "SUSPECTED":
        relevant = _transitions_in_window(split_transitions, window_definition)
        has_suspect_in_window = any(
            isinstance(t, dict) and t.get("flag") in ("SUSPECT", "EXTREME")
            for t in relevant
        )
        out["checks"]["window_splits_clean"] = not has_suspect_in_window
    else:
        out["checks"]["window_splits_clean"] = False

    # 8. Within threshold
    if _is_finite(value):
        out["checks"]["within_threshold"] = abs(float(value)) <= threshold

    all_pass = all(out["checks"].values())
    if all_pass:
        out["eligible"] = True
        out["value"] = float(value)
        out["reason"] = "eligible"
    else:
        for name, passed in out["checks"].items():
            if not passed:
                out["reason"] = name
                break

    return out


__all__ = ["MODULE_VERSION", "classify_gold_window", "_transitions_in_window"]
