"""FIS dividend reward evidence engine (SHADOW ONLY).

This module deliberately does not modify final_score, module weights, risk,
recommendation, stars, or production thresholds. It exposes auditable dividend
reward evidence so that a later calibrated scoring policy can be tested without
silently changing the production model.
"""
from __future__ import annotations

import re
from math import isfinite
from typing import Any, Dict, Iterable, Optional

MODULE_VERSION = "v0.2.0-SHADOW"
AUTHORITY = "SHADOW_DIAGNOSTIC_ONLY"
TRUSTED_MANUAL_STATUSES = {"MANUAL_VERIFIED", "MANUAL_OWNER_ATTESTED", "VERIFIED"}


def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if isfinite(out) else None


def _period_number(value: Any) -> Optional[int]:
    m = re.fullmatch(r"M([1-9][0-9]{0,2})", str(value or ""))
    return int(m.group(1)) if m else None


def _validate_history(history: Optional[Iterable[Any]]) -> Dict[str, Any]:
    rows = list(history) if history is not None else []
    if not rows:
        return {"valid": False, "count": 0, "direction": "unknown", "reason": "missing_history", "periods": []}
    if not all(isinstance(row, dict) for row in rows):
        return {"valid": False, "count": len(rows), "direction": "unknown", "reason": "period_identity_required", "periods": []}
    periods = [str(row.get("period", "")) for row in rows]
    if periods == ["M"]:
        nums = [None]
    else:
        nums = [_period_number(p) for p in periods]
        if any(n is None for n in nums):
            return {"valid": False, "count": len(rows), "direction": "unknown", "reason": "invalid_or_mixed_M_identity", "periods": periods}
        if len(nums) != len(set(nums)):
            return {"valid": False, "count": len(rows), "direction": "unknown", "reason": "duplicate_M_period", "periods": periods}
        if nums != sorted(nums):
            return {"valid": False, "count": len(rows), "direction": "unknown", "reason": "out_of_order_M_period", "periods": periods}
    vals = [_number(row.get("dps")) for row in rows]
    if any(v is None or v < 0 for v in vals):
        return {"valid": False, "count": len(rows), "direction": "unknown", "reason": "invalid_dps_history_value", "periods": periods}
    direction = "unknown"
    if len(vals) >= 2:
        if vals[-1] > vals[0]: direction = "increased"
        elif vals[-1] < vals[0]: direction = "decreased"
        else: direction = "unchanged"
    return {"valid": True, "count": len(rows), "direction": direction, "reason": None, "periods": periods, "values": vals}


def assess_dividend_reward(
    *, dps: Any = None, price: Any = None, annual_inflation: Any = None,
    inflation_provenance_status: Optional[str] = None,
    inflation_source: Optional[str] = None,
    inflation_period_key: Optional[str] = None,
    period_key: Optional[str] = None,
    dps_period_key: Optional[str] = None,
    price_period_key: Optional[str] = None,
    payout_ratio: Any = None, payout_quality: Any = None,
    cash_dividend_coverage: Any = None,
    dividend_history: Optional[Iterable[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return dividend reward evidence; never return an applied score.

    Inflation is accepted when it is explicitly owner-attested/manual-verified
    or independently verified, has a source reference, and is aligned to the
    same canonical M period as the analysis. dps and price must also share that
    period. Cash coverage must be a comparable ratio supplied by the caller.
    """
    dps_v, price_v = _number(dps), _number(price)
    inflation_v = _number(annual_inflation)
    payout_v, quality_v = _number(payout_ratio), _number(payout_quality)
    coverage_v = _number(cash_dividend_coverage)
    period_aligned = bool(period_key and dps_period_key == period_key and price_period_key == period_key)
    inflation_trusted = bool(
        str(inflation_provenance_status or "").upper() in TRUSTED_MANUAL_STATUSES
        and str(inflation_source or "").strip()
        and inflation_period_key == period_key
        and period_key
    )

    nominal_yield = None
    if dps_v is not None and price_v is not None and dps_v >= 0 and price_v > 0 and period_aligned:
        nominal_yield = dps_v / price_v
    real_yield = None
    if nominal_yield is not None and inflation_v is not None and inflation_v > -1.0 and inflation_trusted:
        real_yield = (1.0 + nominal_yield) / (1.0 + inflation_v) - 1.0

    hist = _validate_history(dividend_history)
    history_period_aligned = bool(hist["valid"] and period_key and hist["periods"] and hist["periods"][-1] == period_key)
    evidence = {
        "nominal_yield": nominal_yield,
        "real_yield": real_yield,
        "payout_ratio": payout_v,
        "payout_quality": quality_v if quality_v is not None and 0 <= quality_v <= 1 else None,
        "cash_dividend_coverage": coverage_v if coverage_v is not None and coverage_v >= 0 else None,
        "period_key": period_key,
        "period_aligned": period_aligned,
        "inflation_provenance_status": inflation_provenance_status,
        "inflation_source_recorded": bool(str(inflation_source or "").strip()),
        "inflation_period_aligned": inflation_trusted,
        "dividend_history_count": hist["count"],
        "dividend_history_valid": hist["valid"],
        "dividend_history_direction": hist["direction"],
        "dividend_history_reason": hist["reason"],
        "dividend_history_periods": hist["periods"],
        "dividend_history_period_aligned": history_period_aligned,
    }
    availability = {
        "yield": nominal_yield is not None,
        "real_yield": real_yield is not None,
        "payout_quality": evidence["payout_quality"] is not None,
        "cash_coverage": evidence["cash_dividend_coverage"] is not None,
        "history": hist["valid"] and hist["count"] >= 3 and history_period_aligned,
        "period_identity": period_aligned,
        "inflation_provenance": inflation_trusted,
    }
    missing = [k for k, ok in availability.items() if not ok]
    status = "EVIDENCE_PARTIAL" if missing else "READY_FOR_CALIBRATION_REVIEW"
    return {
        "schema": "FIS_DIVIDEND_REWARD_EVIDENCE/v1",
        "module_version": MODULE_VERSION,
        "authority": AUTHORITY,
        "status": status,
        "evidence": evidence,
        "availability": availability,
        "missing_evidence": missing,
        "policy": {
            "high_nominal_yield_alone_is_not_reward_eligible": True,
            "payout_over_100_percent_is_not_automatic_failure": True,
            "real_yield_requires_inflation_provenance_and_period_alignment": True,
            "cash_coverage_requires_comparable_units": True,
            "history_requires_ordered_canonical_M_periods": True,
            "industry_and_regime_calibration_required_before_scoring": True,
        },
        "score_impact": 0.0,
        "final_score_changed": False,
        "recommendation_changed": False,
        "production_authority": False,
    }
