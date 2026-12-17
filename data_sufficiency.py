# data_sufficiency.py (v1.1.0 – Phase G4 + DBT-064/065/066 fix)
"""
Data Sufficiency Gate for FIS.

⚠️ تفاوت با DataValidator:
    DataValidator      →  «آیا داده صحیح است؟»   (VALID / INVALID)
    DataSufficiency    →  «آیا مقدار داده کافی است؟» (SUFFICIENT / PROVISIONAL / INSUFFICIENT)

یک فیلد می‌تواند VALID باشد ولی به‌تنهایی INSUFFICIENT شود.

v1.1.0 changes (DBT-064/065/066):
- Owner decision 2026-11-23: M-axis alignment depends on a valid
  canonical M period key, not publication/ingestion/analysis timestamps.
  Source provenance and PIT eligibility are reported separately.
- DBT-066: freshness_is_fallback surfaced as note.

Public API unchanged:
  - evaluate_sufficiency(data) — signature same
  - apply_to_result(result_dict, suff) — signature same
  - DataSufficiencyResult — 3 new fields (backward compatible)
"""

import logging
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Any

from core_base import NormalizedStockData, RawStockData
from system_state import SufficiencyState, CalibrationState

logger = logging.getLogger(__name__)

MODULE_VERSION = "v1.2.4-B2.13-NESTED-PERIOD-IDENTITY"  # resolve canonical M key from nested input_data
SCHEMA_VERSION = "data_sufficiency/v1"


MIN_REQUIRED_FIELDS = 5
MIN_OPTIONAL_FIELDS = 3
MIN_GROWTH_WINDOWS = 2
MIN_MOMENTUM_WINDOWS = 2
MIN_MARGIN_COMPONENTS = 2
MIN_CASHFLOW_FIELDS = 1


@dataclass
class DataSufficiencyResult:
    status: str = SufficiencyState.INSUFFICIENT.value
    reason: str = ""
    required_inputs_present: int = 0
    required_inputs_total: int = 0
    optional_inputs_present: int = 0
    optional_inputs_total: int = 0
    missing_required: List[str] = field(default_factory=list)
    missing_optional: List[str] = field(default_factory=list)
    blockers: List[str] = field(default_factory=list)
    calibration_status: str = CalibrationState.INSUFFICIENT.value
    decision_grade: bool = False
    notes: List[str] = field(default_factory=list)
    # v1.1.0 additions
    temporal_integrity: str = "UNKNOWN"       # source identity: PRESENT / PARTIAL / ABSENT / UNKNOWN
    period_identity_status: Optional[str] = None
    freshness_is_fallback: bool = False
    period_alignment_status: str = "UNKNOWN"  # MATCHABLE / UNMATCHED
    m_period_key: Optional[str] = None
    pit_eligibility: bool = False
    pit_missing_fields: List[str] = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


REQUIRED_FIELDS = ["price", "pe", "eps", "roe", "pb"]

OPTIONAL_FIELDS = [
    "pe_industry", "ps_ratio", "ev_ebit", "p_fcf_company",
    "debt_to_asset", "interest_coverage_ratio",
    "gross_margin_ttm", "ttm_operating_margin", "net_margin_ttm",
    "roa", "dps",
    "revenue_growth_3m", "revenue_growth_9m",
    "momentum_3m", "momentum_6m", "momentum_12m",
    "sales_vol_growth_1", "prod_growth_1",
]

GROWTH_FIELDS = [
    "revenue_growth_1m", "revenue_growth_3m",
    "revenue_growth_5m", "revenue_growth_9m",
]
MOMENTUM_FIELDS = ["momentum_1m", "momentum_3m", "momentum_6m", "momentum_12m"]
MARGIN_FIELDS = ["gross_margin_ttm", "ttm_operating_margin", "net_margin_ttm",
                 "operating_margin_q", "net_margin_q"]
CASHFLOW_FIELDS = ["operating_cash_to_revenue", "operating_cash_flow"]


def _is_present(data, field_name):
    if data is None:
        return False
    val = getattr(data, field_name, None)
    if val is None:
        return False
    lineage = getattr(data, "_lineage", {}).get(field_name)
    if lineage is not None:
        status = getattr(lineage, "data_status", "VALID")
        if status in ("BLOCKED", "CENSORED", "INVALID_ANOMALY", "EXCLUDED_ANOMALY"):
            return False
        if not getattr(lineage, "scoring_eligibility", True):
            return False
    return True


def _count_present(data, fields):
    return sum(1 for f in fields if _is_present(data, f))


def _get_period_identity_status(data):
    """DBT-064/065: robust extraction of period_identity status.

    Tries multiple storage paths because period_identity may be:
      - direct attribute (period_identity)
      - nested under input_data (input_data.period_identity)
      - nested under _lineage
      - absent entirely
    """
    if data is None:
        return "UNKNOWN"
    # Path 1: direct attribute
    pi = getattr(data, "period_identity", None)
    if isinstance(pi, dict):
        return pi.get("status", "UNKNOWN")
    # Path 2: nested in input_data
    idata = getattr(data, "input_data", None)
    if isinstance(idata, dict):
        pi = idata.get("period_identity")
        if isinstance(pi, dict):
            return pi.get("status", "UNKNOWN")
    # Path 3: _lineage
    lineage = getattr(data, "_lineage", None)
    if isinstance(lineage, dict):
        pi = lineage.get("period_identity")
        if isinstance(pi, dict):
            return pi.get("status", "UNKNOWN")
        if isinstance(pi, str):
            return pi
    # No source identity object is present. This is a provenance state;
    # M-period alignment is checked independently by _get_canonical_m_period_key.
    return "ABSENT"



def _get_canonical_m_period_key(data):
    """Return explicit M or canonical M1..M999 key; never infer it from dates/filenames."""
    if data is None:
        return None
    candidates = []
    pi = getattr(data, "period_identity", None)
    if isinstance(pi, dict):
        candidates.append(pi.get("period_key"))
    # The normalized input contract may retain the source identity under
    # input_data.period_identity. _get_period_identity_status already reads
    # this path; period-key extraction must use the same source hierarchy.
    input_data = getattr(data, "input_data", None)
    if isinstance(input_data, dict):
        nested_pi = input_data.get("period_identity")
        if isinstance(nested_pi, dict):
            candidates.append(nested_pi.get("period_key"))
        candidates.append(input_data.get("period_key"))
    lineage = getattr(data, "_lineage", None)
    if isinstance(lineage, dict):
        lineage_pi = lineage.get("period_identity")
        if isinstance(lineage_pi, dict):
            candidates.append(lineage_pi.get("period_key"))
    candidates.append(getattr(data, "period_key", None))
    for raw_key in candidates:
        if not isinstance(raw_key, str):
            continue
        key = raw_key
        try:
            import re
            from period_semantics import period_ordinal, is_valid_period_key
            if is_valid_period_key(key, "financial_period"):
                ordinal = period_ordinal(key, "financial_period")
                if key == "M" or (isinstance(ordinal, int) and ordinal > 0):
                    return key
        except Exception:
            continue
    return None


def _pit_missing_fields(data):
    """PIT audit metadata; deliberately separate from M-period alignment."""
    pi = getattr(data, "period_identity", None)
    if not isinstance(pi, dict):
        pi = {}
    required = ("period_start", "period_end", "published_at", "received_at",
                "revised_at", "report_version")
    return [k for k in required if pi.get(k) in (None, "")]

def _is_freshness_fallback(data):
    """DBT-066: detect if freshness was computed via fallback.

    Checks _fallbacks for entries with 'freshness' in fallback_id.
    """
    if data is None:
        return False
    fbs = getattr(data, "_fallbacks", None) or []
    for fb in fbs:
        fid = getattr(fb, "fallback_id", None) if not isinstance(fb, dict) else fb.get("fallback_id")
        if isinstance(fid, str) and "freshness" in fid.lower():
            return True
    # Also check _fallback_by_field map
    fb_map = getattr(data, "_fallback_by_field", None) or {}
    if isinstance(fb_map, dict) and fb_map.get("last_update"):
        return True
    return False


def evaluate_sufficiency(data):
    out = DataSufficiencyResult()

    if data is None:
        out.status = SufficiencyState.INSUFFICIENT.value
        out.reason = "data_is_none"
        out.blockers.append("no_normalized_data")
        return out

    out.required_inputs_total = len(REQUIRED_FIELDS)
    for f in REQUIRED_FIELDS:
        if _is_present(data, f):
            out.required_inputs_present += 1
        else:
            out.missing_required.append(f)

    out.optional_inputs_total = len(OPTIONAL_FIELDS)
    for f in OPTIONAL_FIELDS:
        if _is_present(data, f):
            out.optional_inputs_present += 1
        else:
            out.missing_optional.append(f)

    growth_present = _count_present(data, GROWTH_FIELDS)
    momentum_present = _count_present(data, MOMENTUM_FIELDS)
    margin_present = _count_present(data, MARGIN_FIELDS)
    cashflow_present = _count_present(data, CASHFLOW_FIELDS)

    if out.required_inputs_present < MIN_REQUIRED_FIELDS:
        out.blockers.append("required_fields_below_minimum (" +
                            str(out.required_inputs_present) + "/" +
                            str(MIN_REQUIRED_FIELDS) + ")")
    if growth_present < MIN_GROWTH_WINDOWS:
        out.blockers.append("insufficient_growth_periods (" + str(growth_present) + ")")
    if momentum_present < MIN_MOMENTUM_WINDOWS:
        out.blockers.append("insufficient_momentum_periods (" + str(momentum_present) + ")")
    if margin_present < MIN_MARGIN_COMPONENTS:
        out.blockers.append("insufficient_margin_components (" + str(margin_present) + ")")
    if cashflow_present < MIN_CASHFLOW_FIELDS:
        out.blockers.append("insufficient_cashflow_data (" + str(cashflow_present) + ")")

    # Owner decision 2026-11-23: M-axis alignment and PIT provenance are
    # separate dimensions. Only a valid canonical M key enables M matching;
    # publication/ingestion/analysis/revision timestamps never align periods.
    out.period_identity_status = _get_period_identity_status(data)
    out.m_period_key = _get_canonical_m_period_key(data)
    out.period_alignment_status = (
        "MATCHABLE" if out.m_period_key is not None else "UNMATCHED"
    )
    out.temporal_integrity = out.period_identity_status or "UNKNOWN"
    out.pit_missing_fields = _pit_missing_fields(data)
    out.pit_eligibility = len(out.pit_missing_fields) == 0
    if out.period_alignment_status != "MATCHABLE":
        out.blockers.append("m_period_key_absent")
        out.notes.append(
            "No valid canonical M1..M999 period_key is available. "
            "Do not infer M from publication, ingestion, analysis, revision, "
            "file, or execution timestamps. Period matching is UNMATCHED."
        )
    if not out.pit_eligibility:
        out.notes.append(
            "PIT/backtest provenance is incomplete (missing: "
            + ", ".join(out.pit_missing_fields)
            + "). This does not invalidate same-M ordinal alignment, but "
            "historical point-in-time claims are not authorized."
        )

    # --- v1.1.0: DBT-066 freshness fallback ---
    out.freshness_is_fallback = _is_freshness_fallback(data)
    if out.freshness_is_fallback:
        out.notes.append(
            "freshness is a fallback value (last_update missing); "
            "data age cannot be verified."
        )

    _required_ok = out.required_inputs_present >= MIN_REQUIRED_FIELDS
    _optional_ok = out.optional_inputs_present >= MIN_OPTIONAL_FIELDS
    _groups_ok = (growth_present >= MIN_GROWTH_WINDOWS and
                  momentum_present >= MIN_MOMENTUM_WINDOWS)

    _hard_blocker_prefixes = (
        "insufficient_cashflow_data",
        "insufficient_margin_components",
    )
    _has_hard_blocker = any(
        _b.split(" ", 1)[0] in _hard_blocker_prefixes
        for _b in out.blockers
    )

    # M-axis alignment requires a canonical M label; PIT timestamps do not.
    _temporal_ok = (out.period_alignment_status == "MATCHABLE")

    if _required_ok and _optional_ok and _groups_ok \
            and not _has_hard_blocker and _temporal_ok:
        out.status = SufficiencyState.SUFFICIENT.value
        out.reason = "all_sufficiency_criteria_met"
        out.decision_grade = True
        out.calibration_status = CalibrationState.PROVISIONAL.value
    elif _required_ok and (_optional_ok or _groups_ok):
        out.status = SufficiencyState.PROVISIONAL.value
        if not _temporal_ok:
            out.reason = "temporal_integrity_" + out.temporal_integrity.lower()
        else:
            out.reason = "partial_data_supports_provisional_analysis_only"
        out.decision_grade = False
        out.calibration_status = CalibrationState.PROVISIONAL.value
        out.notes.append("Analysis will proceed but decision confidence is reduced.")
    else:
        out.status = SufficiencyState.INSUFFICIENT.value
        out.reason = "below_decision_grade_threshold"
        out.decision_grade = False
        out.calibration_status = CalibrationState.INSUFFICIENT.value
        out.notes.append("Analysis will run for diagnostic purposes only. NO_VERDICT expected.")

    return out


def apply_to_result(result_dict, suff):
    if not isinstance(result_dict, dict):
        return result_dict
    _fallback_base = {
        "status": "error",
        "decision_grade": False,
        "_source": "apply_to_result.fallback",
    }

    def _emit_fallback(reason, extra=None):
        d = dict(_fallback_base)
        d["reason"] = reason
        if extra:
            d.update(extra)
        result_dict["data_sufficiency"] = d
        result_dict["data_sufficiency_gate"] = "BLOCKED_FOR_DECISION"

    if suff is None:
        _emit_fallback("suff_is_none")
        return result_dict

    if isinstance(suff, DataSufficiencyResult):
        try:
            _suff_dict = suff.to_dict()
        except Exception as _e:
            _emit_fallback("to_dict_raised_" + type(_e).__name__)
            return result_dict
        if not isinstance(_suff_dict, dict):
            _emit_fallback("to_dict_returned_" + type(_suff_dict).__name__)
            return result_dict
        _suff_status = getattr(suff, "status", None)
        _suff_decision_grade = getattr(suff, "decision_grade", None)
    elif isinstance(suff, dict):
        _suff_dict = dict(suff)
        _suff_status = _suff_dict.get("status")
        _suff_decision_grade = _suff_dict.get("decision_grade")
    else:
        _emit_fallback(
            "unrecognized_sufficiency_type",
            {"actual_type": type(suff).__name__},
        )
        return result_dict

    _status_upper = str(_suff_status).upper() if _suff_status is not None else ""
    _temporal = _suff_dict.get("temporal_integrity", "UNKNOWN")
    _period_alignment = _suff_dict.get("period_alignment_status")

    # Current owner policy: require an explicit M key for M-axis alignment;
    # do not require timestamp/PIT metadata for same-M comparison.
    _alignment_ok = (
        _period_alignment == "MATCHABLE"
        or (_period_alignment is None and _temporal == "PRESENT")
    )
    _is_clean = (_status_upper == "SUFFICIENT"
                 and _suff_decision_grade is True
                 and _alignment_ok)

    if _is_clean:
        _gate = "FULL"
    elif _status_upper in ("SUFFICIENT", "PROVISIONAL"):
        _gate = "PROVISIONAL"
        if _status_upper == "SUFFICIENT" and _suff_decision_grade is not True:
            _suff_dict["_gate_downgrade_reason"] = (
                "status_sufficient_but_decision_grade_not_true"
            )
        elif _status_upper == "SUFFICIENT" and not _alignment_ok:
            _suff_dict["_gate_downgrade_reason"] = (
                "status_sufficient_but_m_period_not_matchable"
            )
    else:
        _gate = "BLOCKED_FOR_DECISION"
        if _status_upper == "INSUFFICIENT" and _suff_decision_grade is True:
            _suff_dict["_gate_downgrade_reason"] = (
                "status_insufficient_but_decision_grade_true"
            )

    result_dict["data_sufficiency"] = _suff_dict
    result_dict["data_sufficiency_gate"] = _gate
    return result_dict


__all__ = [
    "MODULE_VERSION", "SCHEMA_VERSION",
    "DataSufficiencyResult",
    "evaluate_sufficiency", "apply_to_result",
    "MIN_REQUIRED_FIELDS", "MIN_OPTIONAL_FIELDS",
    "REQUIRED_FIELDS", "OPTIONAL_FIELDS",
]