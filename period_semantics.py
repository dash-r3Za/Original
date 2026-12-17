# period_semantics.py (v1.0.0 — reconstructed)
"""
Period semantics for FIS — defines how period_key / period_type work.

Decision log:
  A-1=O3  O-prefix legacy. is_valid_period_key("O5")=False. period_ordinal("O5")=None.
  B-4b    M00 is sentinel (pipeline fallback), not a valid period.
  B-5c    Strict uppercase. period_ordinal("m5") raises ValueError.
  B-3c    compare_periods across families (M vs W, etc.) -> None.
  B-2c    shift_period at range boundary -> None.
  C-3a    PERIOD_TYPES = {"financial_period", "market_snapshot"}.
"""
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

MODULE_VERSION = "v1.2.0-PATCH24"
RECOVERED_FROM = "v0.0.0-RECOVERED-STUB"
RECOVERY_NOTE = (
    "Original file was absent. API reconstructed from usage patterns "
    "in pipeline.py::_derive_period_key, trend_engine.py::_M_RE, "
    "history_store.py::_period_key_to_sequence. Decision A-1=O3: "
    "O-prefix treated as legacy (invalid); migration scheduled for "
    "phase 4.rest."
)
IS_STUB = False
IS_STUB_LEGACY = True

try:
    from datetime import datetime, timezone as _tz
    RECOVERED_STUB_FILE_AT = datetime.now(_tz.utc).isoformat()
except Exception:
    RECOVERED_STUB_FILE_AT = "unknown"

PERIOD_TYPES = frozenset({"financial_period", "market_snapshot"})
VALID_FORMATS = ["M", "M1..M999", "YYYYQn", "YYYYHn", "YYYY-MM-DD"]
SENTINEL_KEY = "M00"

# F-176: canonical period_key contract (2026-11-01)
#   Canonical: M1, M2, ..., M999 (no padding)
#   Sentinel:  M00 (unassigned/fallback only)
#   Removed:   Wnn, Onn (invalid)
#   Legacy:    YYYYQn, YYYYHn, YYYY-MM-DD (unchanged)
_M_RE = re.compile(r"^M([1-9]\d{0,2})$")       # M1..M999 (no padding)
_M_GENERIC_RE = re.compile(r"^M$")               # Explicit owner-approved generic M label
_Q_RE = re.compile(r"^(\d{4})Q([1-4])$")
_H_RE = re.compile(r"^(\d{4})H([1-2])$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")

PERIOD_KEY_PATTERNS = {
    "financial_period": [
        ("Mnn", _M_RE),
        ("YYYYQn", _Q_RE), ("YYYYHn", _H_RE),
    ],
    "market_snapshot": [("YYYY-MM-DD", _DATE_RE)],
}

# ---------- internal helpers ----------
def _family(key):
    """Return family code for a key, or None if unparsable."""
    if not isinstance(key, str):
        return None
    _k = key.strip()
    if _M_RE.match(_k): return "M"
    if _M_GENERIC_RE.match(_k): return "M_GENERIC"
    if _Q_RE.match(_k): return "Q"
    if _H_RE.match(_k): return "H"
    if _DATE_RE.match(_k): return "DATE"
    return None

def _ensure_uppercase(key):
    """B-5c: raises ValueError on lowercase; TypeError on non-str."""
    if not isinstance(key, str):
        raise TypeError("period key must be str, got " + type(key).__name__)
    if key != key.strip():
        raise ValueError("period key must not contain surrounding whitespace")
    _k = key
    if not _k:
        raise ValueError("period key must be non-empty")
    if _k != _k.upper():
        raise ValueError("period key must be uppercase; got " + repr(key))

# ---------- Public API ----------
def is_sentinel(key):
    """M00 = pipeline fallback. B-4b."""
    if not isinstance(key, str):
        return False
    return key.strip() == SENTINEL_KEY

def is_valid_period_key(key, period_type="financial_period"):
    """True for explicit M label, canonical M1..M999, YYYYQn, YYYYHn, YYYY-MM-DD.
    False for M00, padded M01..M09, O*, garbage, lowercase, non-str."""
    if period_type not in PERIOD_TYPES:
        return False
    if not isinstance(key, str) or not key or key != key.strip():
        return False
    _k = key
    if is_sentinel(_k):
        return False
    if _k != _k.upper():
        return False
    if period_type == "market_snapshot":
        _md = _DATE_RE.match(_k)
        if _md:
            try:
                from datetime import date
                date(int(_md.group(1)), int(_md.group(2)),
                     int(_md.group(3)))
                return True
            except Exception:
                return False
        return False
    if _M_RE.match(_k) or _M_GENERIC_RE.match(_k): return True
    if _Q_RE.match(_k): return True
    if _H_RE.match(_k): return True
    return False

def period_ordinal(key, period_type="financial_period"):
    """Return int ordinal or None. B-5c: lowercase raises ValueError."""
    if period_type not in PERIOD_TYPES:
        return None
    _ensure_uppercase(key)
    _k = key.strip()
    if is_sentinel(_k):
        return None
    if period_type == "market_snapshot":
        _md = _DATE_RE.match(_k)
        if _md:
            try:
                from datetime import date
                return date(int(_md.group(1)), int(_md.group(2)),
                            int(_md.group(3))).toordinal()
            except Exception:
                return None
        return None
    _mm = _M_RE.match(_k)
    if _mm:
        return int(_mm.group(1))
    _mq = _Q_RE.match(_k)
    if _mq:
        return int(_mq.group(1)) * 4 + int(_mq.group(2))
    _mh = _H_RE.match(_k)
    if _mh:
        return int(_mh.group(1)) * 2 + int(_mh.group(2))
    return None

def period_sequence(key, period_type="financial_period"):
    """Alias for period_ordinal (roadmap §7 API name)."""
    return period_ordinal(key, period_type)

def compare_periods(k1, k2, period_type="financial_period"):
    """-1/0/1 if comparable, None if not. B-3c: cross-family -> None."""
    if period_type not in PERIOD_TYPES:
        return None
    try:
        _f1 = _family(k1)
        _f2 = _family(k2)
    except Exception:
        return None
    if _f1 is None or _f2 is None or _f1 != _f2:
        return None
    try:
        o1 = period_ordinal(k1, period_type)
        o2 = period_ordinal(k2, period_type)
    except (ValueError, TypeError):
        return None
    if o1 is None or o2 is None:
        return None
    if o1 < o2: return -1
    if o1 > o2: return 1
    return 0

def period_label(key):
    """Return canonical display label. Sentinel annotated."""
    if not isinstance(key, str):
        return str(key)
    _k = key.strip()
    if is_sentinel(_k):
        return "M00 (unassigned)"
    return _k

def shift_period(key, n, period_type="financial_period"):
    """Shift forward by n. B-2c: boundary -> None."""
    if period_type not in PERIOD_TYPES:
        return None
    try:
        _n = int(n)
    except (TypeError, ValueError):
        return None
    try:
        _ord = period_ordinal(key, period_type)
    except (ValueError, TypeError):
        return None
    if _ord is None:
        return None
    _target = _ord + _n
    _fam = _family(key)
    if _fam == "M":
        if 1 <= _target <= 999:
            return "M" + str(_target)
        logger.warning(
            "shift_period(%r, %d) out of M range 1..999; None", key, n)
        return None
    logger.warning("shift_period: no shift support for %r; None", key)
    return None

def parse_period_key(key, period_type="financial_period"):
    """Return dict. Never raises."""
    _k = key.strip() if isinstance(key, str) else None
    _fam = _family(_k) if _k else None
    try:
        _seq = period_ordinal(key, period_type) if isinstance(key, str) else None
    except (ValueError, TypeError):
        _seq = None
    _is_sent = is_sentinel(_k) if _k else False
    _is_valid = is_valid_period_key(key, period_type) if isinstance(key, str) else False
    return {
        "type": _fam,
        "sequence": _seq,
        "label": period_label(key) if _k else None,
        "is_sentinel": _is_sent,
        "is_valid": _is_valid,
    }

# ---------- Phase 4.rest hooks ----------
def _warn_if_local_implementations():
    """Scan for duplicated period logic. Never raises."""
    result = {}
    try:
        import trend_engine
        attrs = [a for a in ("_M_RE", "_W_RE", "_Q_RE", "_H_RE",
                             "period_ordinal")
                 if hasattr(trend_engine, a)]
        if attrs: result["trend_engine"] = attrs
    except ImportError:
        pass
    try:
        import history_store
        if hasattr(history_store, "_period_key_to_sequence"):
            result["history_store"] = ["_period_key_to_sequence"]
    except ImportError:
        pass
    try:
        import pipeline
        if hasattr(pipeline.Pipeline, "_derive_period_key"):
            result["pipeline"] = ["Pipeline._derive_period_key"]
    except (ImportError, AttributeError):
        pass
    for mod, attrs in result.items():
        logger.info(
            "MIGRATION_PENDING: %s still has local impls: %s",
            mod, attrs)
    return result

def migrate_o_prefix_to_m(store):
    """Phase 4.rest hook. Not called by this module."""
    if store is None:
        return {"migrated": 0, "skipped": 0, "errors": 1,
                "reason": "store is None"}
    logger.warning(
        "migrate_o_prefix_to_m called — phase 4.rest implementation required")
    return {"migrated": 0, "skipped": 0, "errors": 0,
            "reason": "not_implemented_in_v1.0.0"}

__all__ = [
    "MODULE_VERSION", "RECOVERED_STUB_FILE_AT", "RECOVERED_FROM",
    "RECOVERY_NOTE", "IS_STUB", "IS_STUB_LEGACY",
    "PERIOD_TYPES", "VALID_FORMATS", "PERIOD_KEY_PATTERNS",
    "SENTINEL_KEY",
    "is_sentinel", "is_valid_period_key", "parse_period_key",
    "compare_periods", "period_ordinal", "period_sequence",
    "period_label", "shift_period",
    "_warn_if_local_implementations", "migrate_o_prefix_to_m",
]
