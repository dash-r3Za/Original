# utils.py (v1.4 – F1-5 canonical risk level normalization)
"""
توابع کمکی مشترک برای FIS.

تغییرات v1.2:
- افزودن پارامتر strict به get_config_value (P2-UT-001)
- افزودن پارامتر allow_bool به safe_value و مستندسازی رفتار bool (UNKNOWN-UT-001)
- حفظ سایر قابلیت‌ها از v1.1

هدف: جلوگیری از تکرار این توابع در core_base.py، analyzers.py،
derived_metrics.py و engines_part1.py.
"""

import math
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

# F1-5: canonical version marker
MODULE_VERSION = "v1.5"  # app20: F-103 (unknown→Unknown)

# F1-5: canonical risk-level contract
RISK_LEVEL_CANONICAL = {
    'low': 'Low',
    'medium': 'Medium',
    'moderate': 'Medium',   # app78: alias for 'medium' (RiskEngine emits 'moderate')
    'high': 'High',
    'critical': 'Critical',
    # F-103 (app20): 'unknown' is a first-class terminal state, not a
    # fallback to Medium. Comes from orchestrator._build_empty_result
    # on failed analyses. Callers see 'Unknown' (canonical) or
    # 'unknown' (machine) instead of a misleading 'Medium'.
    'unknown': 'Unknown',
}


def normalize_risk_level(value, *, style="canonical"):
    """
    F1-5: canonical risk level normalization.

    Args:
        value: input risk level (any case, None, or arbitrary)
        style:
          - "canonical" → 'Low'/'Medium'/'High'/'Critical'   (default)
          - "machine"   → 'low'/'medium'/'high'/'critical'/'unknown'

    Returns:
        Normalized string.
          - None / arbitrary unrecognized input (legacy path):
              style="canonical" → 'Medium'
              style="machine"   → 'unknown'
          - 'unknown' sentinel string (F-103, app20):
              style="canonical" → 'Unknown'
              style="machine"   → 'unknown'
    """
    if value is None:
        return 'Medium' if style == "canonical" else 'unknown'
    key = str(value).strip().lower()
    canonical = RISK_LEVEL_CANONICAL.get(key)
    if canonical is None:
        return 'Medium' if style == "canonical" else 'unknown'
    if style == "machine":
        return canonical.lower()
    return canonical


def is_valid_risk_level(value):
    """
    F1-5: True only for low/medium/high/critical (case-insensitive).
    'unknown', None, and arbitrary strings → False.

    F-103 (app20): 'unknown' was added to RISK_LEVEL_CANONICAL so
    normalize_risk_level can return 'Unknown'. Excluded here to
    preserve the original contract of this function.
    """
    if value is None:
        return False
    key = str(value).strip().lower()
    if key == 'unknown':
        return False
    return key in RISK_LEVEL_CANONICAL


def safe_value(val: Any, default: Optional[float] = None, allow_bool: bool = False) -> Optional[float]:
    """
    مقدار ورودی را به float تبدیل می‌کند.
    اگر None یا NaN/Inf باشد، مقدار default را برمی‌گرداند.
    اگر val از نوع bool باشد:
        - اگر allow_bool=True باشد، True به 1.0 و False به 0.0 تبدیل می‌شود.
        - در غیر این صورت (پیش‌فرض) مقدار default برگردانده می‌شود.
    """
    if val is None:
        return default
    try:
        if isinstance(val, bool):
            if allow_bool:
                return 1.0 if val else 0.0
            return default
        if isinstance(val, (int, float)):
            if math.isfinite(float(val)):
                return float(val)
            return default
        # تلاش برای تبدیل رشته‌ها یا سایر انواع
        converted = float(val)
        if math.isfinite(converted):
            return converted
        return default
    except (TypeError, ValueError):
        return default


def get_config_value(config, *keys, default=None, strict: bool = False):
    """
    خواندن امن از ConfigManager با default صریح.

    پارامتر strict:
        - اگر False (پیش‌فرض)، در صورت بروز خطا، خطا ثبت شده و default برگردانده می‌شود.
        - اگر True، در صورت بروز هرگونه خطا (مثلاً کلید وجود ندارد یا ساختار ناسازگار است)،
          استثنای RuntimeError صادر می‌شود تا از ادامهٔ اجرا با مقادیر پیش‌فرض نادرست جلوگیری شود.

    از نسخه ۱.۱: در صورت بروز خطا، خطا ثبت شده و default برگردانده می‌شود
    (Fail-Closed با Logging). برای حالت Fail-Closed کامل، strict=True استفاده کنید.
    """
    try:
        return config.get(*keys, default=default)
    except Exception as e:
        logger.error(
            "get_config_value failed for keys=%s; returning default=%s. Error: %s",
            keys, default, e
        )
        if strict:
            raise RuntimeError(
                f"Strict mode: failed to retrieve config for keys={keys}: {e}"
            ) from e
        return default


# -------------------------------------------------------------------
# app44: canonical weight-regime hash
# -------------------------------------------------------------------
def make_weight_regime_hash(weights) -> str:
    """app44: Single source of truth for weight-regime hash.

    Used by HistoryStore snapshots AND comparable_score_context, so
    that two runs with identical effective weights produce identical
    hashes regardless of which producer emitted them.

    Contract:
        - input: dict of {module_name: weight}
        - algorithm: sha256 over sorted-key JSON, truncated to 16 hex
        - deterministic across Python versions (sorted keys, ASCII safe)
        - never raises; returns "unavailable" on any error

    Non-numeric or bool entries are silently dropped from the payload.
    """
    import hashlib as _hl
    import json as _js
    if not isinstance(weights, dict):
        return "unavailable"
    try:
        _norm = {
            str(k): float(v)
            for k, v in weights.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
        }
        _payload = _js.dumps(_norm, sort_keys=True, ensure_ascii=False)
        return _hl.sha256(_payload.encode("utf-8")).hexdigest()[:16]
    except Exception:
        return "unavailable"


# =============================================================================
# app69 / app69b: Canonical Ratio → Percentage Formatter
# =============================================================================
def format_ratio_pct(value, digits=1, signed=False, with_symbol=True):
    """
    Canonical formatter for ratio → percentage strings.

    Args:
        value: ratio (e.g., -0.149 means -14.9%). May be None.
        digits: decimal places (default 1).
        signed: if True, positive values get an explicit '+'.
                Negative values always show '-'.
        with_symbol: if True (default), append Persian percent symbol U+066A.

    Returns:
        str or None. Returns None for None / bool / NaN / inf / non-numeric.

    Examples:
        format_ratio_pct(-0.149)              -> "-14.9٪"
        format_ratio_pct(-0.149, signed=True) -> "-14.9٪"
        format_ratio_pct(0.08, signed=True)   -> "+8.0٪"
        format_ratio_pct(0.08)                -> "8.0٪"
        format_ratio_pct(None)                -> None
        format_ratio_pct(True)                -> None
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    try:
        d = int(digits)
    except (TypeError, ValueError):
        d = 1
    d = max(0, min(d, 6))

    pct = f * 100.0
    fmt = f"{{:+.{d}f}}" if signed else f"{{:.{d}f}}"
    body = fmt.format(pct)
    symbol = "٪" if with_symbol else ""
    return body + symbol


__all__ = [
    "safe_value",
    "get_config_value",
    "normalize_risk_level",
    "is_valid_risk_level",
    "make_weight_regime_hash",
    "format_ratio_pct",
]


# --- MERGE_B canonical (2026-10-27) -------------------------
def _safe_float(v):
    """Safe float coercion. Single canonical copy.

    Previously duplicated in:
    - narrative_consistency.py (removed)
    - decision_attribution.py (removed; had type hints, no runtime effect)

    score_attribution.py has a separate `_safe` (different function,
    out of MERGE_B scope).

    Behavior: returns None for None/bool/NaN/Inf/non-numeric.
    """
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or abs(f) == float("inf"):
        return None
    return f
# --- end MERGE_B ------------------------------------------
