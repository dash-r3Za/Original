# core_base.py (v52.65-R10.59-B2.14-SHADOW-RELEASE)
"""
هسته FIS – نسخه ۵۲.۳۵-R10.28

اصلاحات این نسخه (R10.26):
- F‑20: Fallback Observability:
    * ConfigManager: افزودن set_runtime_collector, _fallbacks list, get_fallbacks
    * SmartDataManager: افزودن get_fallbacks (accessor برای _fallbacks)
    * افزودن تابع کمکی collect_all_fallbacks برای aggregate کردن از چند منبع
    * ConfigManager.get_annual_inflation اکنون در _fallbacks هم ثبت می‌کند
- F‑12: AnalysisResult.__post_init__ برای تضمین non-None بودن risk_score (پیش‌فرض 0.0)
- F‑19: تأیید و تقویت __post_init__ برای gate_rule, stars_basis, narrative,
    effect_summary (تضمین dict/list بودن).
- F‑40: افزودن MODULE_VERSION (alias برای __version__).
- F‑25: (P2 — فاز بعد) حذف legacy config keys.

تغییرات v52.33-R10.25 (حفظ‌شده):
- Fallback Governance به SmartDataManager و ConfigManager
- AnalysisResult با فیلدهای ریسک، تصمیم و روایت شفاف
- تبدیل مقادیر numpy به native Python
"""

# app136: patch history (post-v52.43)
#   v52.44-R10.37  + app125 (history_store.enabled default = True)
MODULE_VERSION = "v52.65-R10.59-B2.14-SHADOW-RELEASE"  # FINAL: release build identity
__version__ = MODULE_VERSION  # Stage A.5: alias for backward compat

# F.0c: System-level build identifier. Appears in every runtime_manifest
# to enable cross-output tracing of a single build.
SYSTEM_BUILD_ID = "FIS-54.0.0-BUILD-20261217-R1.4B2.14-FINAL-SHADOW"  # B2.14 FINAL SHADOW; SHADOW_ONLY; not trading validated

# R-18: single source of truth for risk_level → max_stars mapping.
# Consumers: gui_helpers._compute_invariant_checks,
#            orchestrator._validate_invariants.
RISK_TO_STAR_CAP = {"low": 5, "medium": 4, "high": 3, "critical": 2}

# app_F01 (2026-11-08): Price Integrity Trust Model constants.
# Reference: ADR-026, PRICE_INTEGRITY_CONTRACT v1.4.0.
# Used by Patch E (gui_core._recompute_alpha_after_benchmark).
PRICE_INTEGRITY_TRUST_STATUS_VALUES = (
    "VERIFIED",
    "REVIEW_REQUIRED",
    "SUSPECTED",
    "INVALID",
)

PRICE_INTEGRITY_RETURN_PATTERN_VALUES = (
    "NORMAL",
    "LARGE_CONTINUOUS",
    "LARGE_ISOLATED",
    "EXTREME",
)

# A-01 (R1 Remediation): source period identity status values.
# Mirrors MONTHLY_ORDINAL_PERIOD_CONTRACT.json three_states_defined
# plus two additional statuses for unknown/absent cases.
SOURCE_PERIOD_IDENTITY_STATUS_VALUES = (
    "PRESENT_COMPLETE",   # all four fields present
    "PRESENT_PARTIAL",    # some present, some missing
    "ABSENT",             # caller provided nothing; period unknown
    "UNKNOWN",            # pipeline did not run; status unknown
)

import numpy as np
import math
import copy
import threading
import logging
import re
from datetime import datetime
from enum import Enum
from dataclasses import dataclass, field, is_dataclass, asdict
from typing import Optional, Dict, List, Any, Union, Tuple, Callable

from utils import safe_value as _safe_value
from fallback_contract import FallbackContract, create_fallback, record_fallback


def verify_cfo_revenue_period_alignment(
    field_period_identity: Any,
    *,
    manual_owner_verified: bool = False,
    period_key: Optional[str] = None,
    operating_cash_flow: Optional[float] = None,
    revenue_quarterly: Optional[float] = None,
) -> Dict[str, Any]:
    """Validate CFO/Revenue pairing under the project's manual-input policy.

    FIS is now a manual-entry system. The owner has explicitly confirmed that
    entered financial data are valid. Therefore a same-record CFO/quarterly-
    revenue pair on a canonical common M period may be marked
    MANUAL_VERIFIED for FIS scoring. This is an owner attestation, NOT an
    independent source/provider authentication claim.

    Explicit field-level period/unit conflicts still fail closed. When manual
    mode is not explicitly enabled, the legacy source-attestation behavior is
    retained.
    """
    if manual_owner_verified:
        import math as _math
        # Explicit field-level conflicts are rejected even if the M key is absent.
        _ident = field_period_identity if isinstance(field_period_identity, dict) else {}
        _c = _ident.get("operating_cash_flow")
        _r = _ident.get("revenue_quarterly")
        if isinstance(_c, dict) and isinstance(_r, dict):
            _keys = ("period_id", "period_end_date", "period_basis", "unit", "currency")
            _conflicts = [k for k in _keys if _c.get(k) not in (None, "") and _r.get(k) not in (None, "")
                          and str(_c.get(k)).strip().casefold() != str(_r.get(k)).strip().casefold()]
            if _conflicts:
                return {"status": "MISMATCH", "reason": "manual_pair_explicit_metadata_conflict",
                        "mismatched_fields": _conflicts,
                        "source_authenticity_status": "MANUAL_OWNER_ATTESTED",
                        "scoring_eligible": False}
        _m = re.fullmatch(r"M(?:([1-9][0-9]{0,2}))?", str(period_key or ""))
        if _m is None:
            return {"status": "ASSUMED", "reason": "canonical_m_period_required_for_manual_pair",
                    "source_authenticity_status": "MANUAL_OWNER_ATTESTED",
                    "scoring_eligible": False}
        try:
            _cfo = float(operating_cash_flow)
            _rev = float(revenue_quarterly)
            if not (_math.isfinite(_cfo) and _math.isfinite(_rev)) or _rev <= 0:
                raise ValueError("invalid_cfo_revenue_values")
        except (TypeError, ValueError, OverflowError):
            return {"status": "INVALID", "reason": "invalid_or_nonpositive_revenue_pair",
                    "source_authenticity_status": "MANUAL_OWNER_ATTESTED",
                    "scoring_eligible": False}
        return {
            "status": "MANUAL_VERIFIED",
            "reason": "owner_confirmed_manual_inputs_same_record_same_m_period",
            "period_key": str(period_key),
            "source_authenticity_status": "MANUAL_OWNER_ATTESTED",
            "evidence_scope": "same_record_same_common_m_period",
            "scoring_eligible": True,
        }
    if not isinstance(field_period_identity, dict):
        return {"status": "ASSUMED", "reason": "field_period_identity_missing",
                "source_authenticity_status": "UNATTESTED", "scoring_eligible": False}
    cfo = field_period_identity.get("operating_cash_flow")
    revenue = field_period_identity.get("revenue_quarterly")
    if not isinstance(cfo, dict) or not isinstance(revenue, dict):
        return {"status": "ASSUMED", "reason": "field_level_identity_missing",
                "source_authenticity_status": "UNATTESTED", "scoring_eligible": False}
    required = ("period_id", "period_end_date", "period_basis", "unit", "source_ref")
    for field_name, identity in (("operating_cash_flow", cfo), ("revenue_quarterly", revenue)):
        missing = [key for key in required if not isinstance(identity.get(key), str) or not identity.get(key).strip()]
        if missing:
            return {"status": "ASSUMED", "reason": "incomplete_field_identity",
                    "field": field_name, "missing": missing,
                    "source_authenticity_status": "UNATTESTED", "scoring_eligible": False}
        try:
            from datetime import date as _date
            parsed = _date.fromisoformat(identity["period_end_date"].strip())
            if parsed.isoformat() != identity["period_end_date"].strip():
                raise ValueError("non-canonical ISO date")
        except Exception:
            return {"status": "INVALID", "reason": "invalid_period_end_date",
                    "field": field_name, "source_authenticity_status": "UNATTESTED",
                    "scoring_eligible": False}
    if cfo.get("period_basis", "").strip().lower() != "quarterly" or revenue.get("period_basis", "").strip().lower() != "quarterly":
        return {"status": "MISMATCH", "reason": "non_quarterly_basis",
                "source_authenticity_status": "UNATTESTED", "scoring_eligible": False}
    compare_keys = ("period_id", "period_end_date", "period_basis", "unit", "source_ref")
    mismatches = [key for key in compare_keys if str(cfo.get(key)).strip().casefold() != str(revenue.get(key)).strip().casefold()]
    if mismatches:
        return {"status": "MISMATCH", "reason": "field_period_identity_mismatch",
                "mismatched_fields": mismatches, "source_authenticity_status": "UNATTESTED",
                "scoring_eligible": False}
    return {
        "status": "MATCHED_UNATTESTED",
        "reason": "metadata_matches_but_source_authenticity_not_independently_attested",
        "period_id": cfo["period_id"],
        "period_end_date": cfo["period_end_date"],
        "unit": cfo["unit"],
        "source_ref": cfo["source_ref"],
        "metadata_match_status": "MATCHED",
        "source_authenticity_status": "UNATTESTED",
        "period_semantics_status": "NOT_INDEPENDENTLY_VALIDATED",
        "scoring_eligible": False,
    }


# =====================================================================
# ✅ PATCH-36b (ARCH-016 + ARCH-017) — Concepts & Source of Truth
# =====================================================================
#
# Three-tier configuration concepts (must NOT be confused):
#
#   1. CONFIG DEFAULT
#        A fallback value read from ConfigManager when a key is missing.
#        Stable, rarely changed. e.g., config.get(..., default=0.40)
#
#   2. RUNTIME THRESHOLD
#        A decision boundary that triggers an effect.
#        Canonical source: threshold_registry.py
#        Access via: ThresholdManager.get_value(THR_*)
#        Config MUST NOT duplicate these values.
#
#   3. BUSINESS RULE CONSTANT
#        A magic number embedded in engine logic (e.g., 0.65 leverage floor).
#        Should eventually move to config or registry. Technical debt.
#
# Source of Truth (ARCH-017):
#   - Thresholds        : threshold_registry.py (canonical)
#   - Field units/rules : field_rules.py (canonical)
#   - Weight profiles   : economic_regime.weight_profiles (config)
#   - Star boundaries   : classification.star_boundaries (config)
#
# =====================================================================


# -------------------------------------------------------------------
#  ✅ F‑20: Helper برای aggregate کردن Fallbackها
# -------------------------------------------------------------------
def collect_all_fallbacks(
    cleaned_data=None,
    config_manager=None,
    data_manager=None,
) -> List[FallbackContract]:
    """
    ✅ F‑20: Aggregate کردن Fallbackها از منابع مختلف.

    منابع:
        - cleaned_data._fallbacks (اگر NormalizedStockData باشد)
        - config_manager.get_fallbacks() (اگر متد دارد)
        - data_manager.get_fallbacks() (اگر متد دارد)

    Returns:
        لیست یگانه FallbackContractها (بر اساس fallback_id + source dedupe شده).
    """
    all_fallbacks: List[FallbackContract] = []

    if cleaned_data is not None and hasattr(cleaned_data, '_fallbacks'):
        fb_list = getattr(cleaned_data, '_fallbacks', None) or []
        if isinstance(fb_list, list):
            all_fallbacks.extend(fb_list)

    if data_manager is not None and hasattr(data_manager, 'get_fallbacks'):
        try:
            fb_list = data_manager.get_fallbacks() or []
            if isinstance(fb_list, list):
                all_fallbacks.extend(fb_list)
        except Exception:
            pass

    if config_manager is not None and hasattr(config_manager, 'get_fallbacks'):
        try:
            fb_list = config_manager.get_fallbacks() or []
            if isinstance(fb_list, list):
                all_fallbacks.extend(fb_list)
        except Exception:
            pass

    # Dedupe by (fallback_id, source)
    seen = set()
    unique: List[FallbackContract] = []
    for fb in all_fallbacks:
        key = (
            getattr(fb, 'fallback_id', None),
            getattr(fb, 'source', None),
        )
        if key not in seen:
            seen.add(key)
            unique.append(fb)
    return unique


# -------------------------------------------------------------------
#  تعاریف پایه
# -------------------------------------------------------------------
class FieldUnit(Enum):
    RAW = "raw"
    RATIO = "ratio"
    DECIMAL_RATIO = "decimal_ratio"
    TOMAN = "toman"
    BILLION_TOMAN = "billion_toman"
    COUNT = "count"
    SCORE = "score"

class FieldSource(Enum):
    REPORTED = "reported"
    API = "api"
    DERIVED = "derived"
    DEFAULT = "default"
    ESTIMATED = "estimated"
    MANUAL = "manual"

class FieldCategory(Enum):
    PRICE = "price"
    PROFITABILITY = "profitability"
    GROWTH = "growth"
    FINANCIAL_HEALTH = "financial_health"
    MOMENTUM = "momentum"
    DIVIDEND = "dividend"
    METADATA = "metadata"

@dataclass
class FieldConfidence:
    source: FieldSource = FieldSource.REPORTED
    confidence: float = 1.0
    age_days: Optional[int] = None
    last_updated: Optional[str] = None

@dataclass
class FieldRule:
    field_name: str
    display_name: str
    unit: FieldUnit
    category: FieldCategory
    required: bool = False
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    clip_min: Optional[float] = None
    clip_max: Optional[float] = None
    null_value: Optional[float] = None
    allow_negative: bool = True
    allow_zero: bool = True
    warning_if_out_of_range: bool = True
    severity_if_invalid: str = "major"
    description: str = ""
    example_valid: str = ""
    example_invalid: str = ""
    data_quality_weight: float = 1.0
    reliability: float = 1.0
    outlier_threshold: Optional[float] = None
    critical_threshold: Optional[float] = None
    economic_plausibility_high: Optional[float] = None
    economic_plausibility_low: Optional[float] = None
    unit_type: Optional[str] = None

# -------------------------------------------------------------------
#  توابع کمکی ریاضی
# -------------------------------------------------------------------
try:
    from scipy.stats import pearsonr as _pearsonr, trim_mean as _trim_mean
    _SCIPY = True
except ImportError:
    _SCIPY = False

def pearsonr_fallback(x, y):
    if len(x) < 3 or len(y) < 3 or len(x) != len(y):
        return 0.0, np.nan
    r = np.corrcoef(x, y)[0, 1]
    if np.isnan(r):
        r = 0.0
    return r, np.nan

def trim_mean_fallback(x, proportiontocut):
    if len(x) == 0:
        return np.nan
    n = len(x)
    k = int(np.round(n * proportiontocut / 2))
    if 2 * k >= n:
        return np.mean(x)
    sorted_x = np.sort(x)
    return np.mean(sorted_x[k:n - k])

pearsonr = _pearsonr if _SCIPY else pearsonr_fallback
trim_mean = _trim_mean if _SCIPY else trim_mean_fallback

# -------------------------------------------------------------------
#  توابع عمومی
# -------------------------------------------------------------------
def parse_numeric(x):
    if x is None:
        return None
    if isinstance(x, str):
        x = x.strip()
        persian_table = str.maketrans('۰۱۲۳۴۵۶۷۸۹', '0123456789')
        arabic_table = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')
        x = x.translate(persian_table).translate(arabic_table)
        x = x.replace('٫', '.').replace('٬', '').replace(',', '').replace('،', '')
        x = x.replace('%', '').replace('تومان', '').replace('ریال', '').strip()
        if x == '' or x == '-':
            return None
        try:
            return float(x)
        except ValueError:
            return None
    try:
        if math.isnan(float(x)):
            return None
    except (TypeError, ValueError):
        pass
    return float(x)

def _rankdata(x):
    if len(x) == 0:
        return np.array([])
    x = np.asarray(x, dtype=float)
    n = len(x)
    idx = np.argsort(x)
    ranks = np.empty(n, dtype=float)
    tol = max(1e-12, 1e-12 * (np.nanmax(x) - np.nanmin(x)))
    i = 0
    while i < n:
        j = i
        while j < n and np.abs(x[idx[j]] - x[idx[i]]) <= tol:
            j += 1
        avg_rank = (i + j + 1) / 2
        ranks[idx[i:j]] = avg_rank
        i = j
    return ranks

def make_serializable(obj):
    if isinstance(obj, dict):
        return {k: make_serializable(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [make_serializable(v) for v in obj]
    elif isinstance(obj, (np.integer,)):
        return int(obj)
    elif isinstance(obj, (np.floating,)):
        return float(obj)
    elif isinstance(obj, (np.bool_,)):
        return bool(obj)
    elif isinstance(obj, np.ndarray):
        return obj.tolist()
    elif isinstance(obj, datetime):
        return obj.isoformat()
    elif isinstance(obj, Enum):
        return obj.value
    elif is_dataclass(obj):
        return make_serializable(asdict(obj))
    return obj

def _to_native(value):
    """تبدیل انواع numpy به انواع native پایتون."""
    if isinstance(value, (np.bool_,)):
        return bool(value)
    elif isinstance(value, (np.integer,)):
        return int(value)
    elif isinstance(value, (np.floating,)):
        return float(value)
    elif isinstance(value, np.ndarray):
        return value.tolist()
    return value

# -------------------------------------------------------------------
#  Eligibility Model چندلایه
# -------------------------------------------------------------------
class FieldEligibilityStatus(Enum):
    VALID = "valid"
    DEGRADED = "degraded"
    EXCLUDED_ANOMALY = "excluded_anomaly"
    INVALID_ANOMALY = "invalid_anomaly"
    BLOCKED = "blocked"
    CENSORED = "censored"
    AMBIGUOUS_UNIT = "ambiguous_unit"
    MISSING = "missing"
    DEFAULT = "default"

def get_field_eligibility_status(data, field_name: str) -> FieldEligibilityStatus:
    lineage = getattr(data, '_lineage', {}).get(field_name)
    if lineage is None:
        return FieldEligibilityStatus.MISSING
    status = getattr(lineage, 'data_status', 'VALID')
    # P2-01b FIX: normalize case before enum lookup.
    # FieldEligibilityStatus members are lowercase
    # ("invalid_anomaly", "blocked", ...), but SmartDataManager
    # sets data_status with uppercase strings ("INVALID_ANOMALY",
    # "BLOCKED", ...). Without normalization, enum lookup fails
    # for these statuses and falls through to the scoring_eligibility
    # fallback, which returns VALID when scoring_eligibility=True.
    # That misclassifies INVALID_ANOMALY (and friends) as
    # scoring-eligible — see app4 L2
    # 'canonical_INVALID_ANOMALY_scoring1' for reproduction.
    if isinstance(status, str):
        status = status.strip().lower()
    try:
        return FieldEligibilityStatus(status)
    except ValueError:
        if not lineage.scoring_eligibility:
            return FieldEligibilityStatus.BLOCKED
        return FieldEligibilityStatus.VALID

def get_value_present(data, field_name: str) -> bool:
    return getattr(data, field_name, None) is not None

def get_scoring_eligibility(data, field_name: str) -> bool:
    status = get_field_eligibility_status(data, field_name)
    if not get_value_present(data, field_name):
        return False
    # P2-01b FIX: explicit rejection of anomaly/blocked statuses.
    # Defense-in-depth: these statuses must never be scoring-
    # eligible regardless of the scoring_eligibility flag. This
    # guarantees the canonical contract even if
    # get_field_eligibility_status changes in the future.
    if status in (
        FieldEligibilityStatus.INVALID_ANOMALY,
        FieldEligibilityStatus.EXCLUDED_ANOMALY,
        FieldEligibilityStatus.BLOCKED,
        FieldEligibilityStatus.CENSORED,
        FieldEligibilityStatus.AMBIGUOUS_UNIT,
    ):
        return False
    if status in (FieldEligibilityStatus.VALID, FieldEligibilityStatus.DEGRADED, FieldEligibilityStatus.DEFAULT):
        lineage = data._lineage.get(field_name)
        return bool(lineage.scoring_eligibility) if lineage else True
    return False


def is_input_eligible(data, field_name: str) -> bool:
    """P2-01: canonical input-eligibility check for scoring.

    Single source of truth for the question 'may this field's
    value be used as scoring input?'. Delegates to
    get_scoring_eligibility() which enforces:
      - lineage MUST exist and value MUST be present
      - data_status MUST NOT be in {INVALID_ANOMALY,
        EXCLUDED_ANOMALY, BLOCKED, CENSORED, AMBIGUOUS_UNIT}
      - scoring_eligibility MUST be True

    Strictness: returns False when lineage is absent. Callers
    that need a value-only fallback (pre-lineage data) must
    layer that fallback explicitly.
    """
    return get_scoring_eligibility(data, field_name)


def get_risk_eligibility(data, field_name: str) -> bool:
    status = get_field_eligibility_status(data, field_name)
    lineage = data._lineage.get(field_name)
    if not lineage or not get_value_present(data, field_name):
        return False
    if status in (FieldEligibilityStatus.VALID, FieldEligibilityStatus.DEGRADED):
        return True
    return False

def get_constraint_eligibility(data, field_name: str) -> bool:
    status = get_field_eligibility_status(data, field_name)
    if status == FieldEligibilityStatus.VALID:
        return True
    return False

def get_decision_eligibility(data, field_name: str) -> bool:
    status = get_field_eligibility_status(data, field_name)
    lineage = data._lineage.get(field_name)
    if not lineage:
        return False
    decision = getattr(lineage, 'decision_eligibility', 'free')
    return decision != 'blocked'

def is_field_eligible(data: 'NormalizedStockData', field_name: str, allow_degraded: bool = False) -> bool:
    return get_scoring_eligibility(data, field_name) or (allow_degraded and get_field_eligibility_status(data, field_name) == FieldEligibilityStatus.DEGRADED)

def get_eligible_value(data: 'NormalizedStockData', field_name: str, default=None, allow_degraded=False) -> Optional[float]:
    if is_field_eligible(data, field_name, allow_degraded=allow_degraded):
        val = getattr(data, field_name, None)
        return _safe_value(val, default)
    return default

def get_field_eligibility_details(data: 'NormalizedStockData', field_name: str) -> Dict[str, Any]:
    lineage = data._lineage.get(field_name) if hasattr(data, '_lineage') else None
    if lineage is None:
        return {
            'value_present': False,
            'scoring_eligible': False,
            'risk_eligible': False,
            'constraint_eligible': False,
            'decision_eligible': False,
            'status': FieldEligibilityStatus.MISSING.value,
            'reliability': 0.0,
            'reason': 'No lineage record'
        }
    status = get_field_eligibility_status(data, field_name)
    return {
        'value_present': get_value_present(data, field_name),
        'scoring_eligible': get_scoring_eligibility(data, field_name),
        'risk_eligible': get_risk_eligibility(data, field_name),
        'constraint_eligible': get_constraint_eligibility(data, field_name),
        'decision_eligible': get_decision_eligibility(data, field_name),
        'status': status.value,
        'reliability': lineage.reliability,
        'field_name': field_name
    }

# -------------------------------------------------------------------
#  توابع مالی پایه
# -------------------------------------------------------------------
def derive_debt_to_equity(debt_to_asset):
    if debt_to_asset is None:
        return None
    if debt_to_asset >= 0.95:
        return None
    if debt_to_asset < 1.0:
        return debt_to_asset / (1.0 - debt_to_asset)
    return None

def compute_payout_ratio(dps, eps):
    if dps is not None and eps is not None and eps > 0:
        return dps / eps
    return None

# -------------------------------------------------------------------
#  ROE Real Diagnostic‑Only
# -------------------------------------------------------------------
def get_roe_real_diagnostic(data, annual_inflation) -> Optional[Dict[str, Any]]:
    if data.roe is None:
        return None
    nominal = data.roe
    if nominal <= -1:
        return None
    real = (1 + nominal) / (1 + annual_inflation) - 1
    return {
        'nominal': nominal,
        'real': real,
        'formula': '(1+nominal)/(1+inflation)-1',
        'role': 'diagnostic',
        'warning': 'این metric صرفاً diagnostic است و نباید مستقیماً وارد scoring شود.'
    }

def get_roe_real(data, annual_inflation, derived=None) -> Optional[float]:
    diag = get_roe_real_diagnostic(data, annual_inflation)
    return diag['real'] if diag else None

def get_roe_nominal_safe(data) -> Optional[float]:
    if data.roe is None:
        return None
    return _safe_value(data.roe, None)

# -------------------------------------------------------------------
#  استثناها
# -------------------------------------------------------------------
class FISError(Exception): pass
class MissingRequiredDataError(FISError):
    def __init__(self, missing_fields: List[str]):
        self.missing_fields = missing_fields
        super().__init__(f"Missing required fields: {missing_fields}")
class InvalidDataError(FISError):
    def __init__(self, field: str, value: Any, reason: str):
        self.field = field
        self.value = value
        self.reason = reason
        super().__init__(f"Invalid data for {field}: {value} – {reason}")
class DataContractViolationError(FISError):
    def __init__(self, violations: List[str]):
        self.violations = violations
        super().__init__(f"Data contract violations: {violations}")
class ConfigValidationError(FISError): pass
class ConfigMigrationError(FISError): pass

# -------------------------------------------------------------------
#  Enums
# -------------------------------------------------------------------
class DebtEquityStatus(Enum):
    VALID = "valid"
    MISSING = "missing"
    EXTREME = "extreme"

class FlagSeverity(Enum):
    CRITICAL = 'critical'
    MAJOR = 'major'
    MINOR = 'minor'
    POSITIVE = 'positive'

class FlagType(Enum):
    PFCF_BAHRANI = "P/FCF بحرانی (شرطی)"
    ARZESHGOZARI_BAHRANI = "ارزش‌گذاری بحرانی (چندعاملی)"
    PE_GHEIRE_ADI = "P/E غیرعادی (شرطی)"
    EV_EBIT_GHEIRE_ADI = "EV/EBIT غیرعادی"
    SODEAVARI_BEDEH = "سودآوری متکی به بدهی بالا"
    ANBASHT_MOJODI = "انباشت موجودی (تولید بیش از فروش)"
    TAGHSIM_NAMOZON = "تقسیم سود فراتر از توان سودآوری واقعی"
    DIVERGENCE_SHADID = "واگرایی شدید: قیمت بسیار جلوتر از بنیاد"
    ROE_GHEIRE_ADI = "ROE اسمی غیرعادی"
    DIVERGENCE_MOSBAT = "واگرایی مثبت شدید"
    ROSHD_BEDOONE_HASHIE = "رشد درآمد بدون پشتوانه حاشیه سود"
    ROSHD_BEDOONE_VOLUME = "رشد درآمد بدون پشتوانه حجم فروش"
    DPS_GT_EPS = "DPS > EPS - احتیاط در تقسیم سود"
    PISHKHOR = "پیش‌خور (گران + مومنتوم)"
    NESBATAN_ARZANDE = "نسبتاً ارزنده"
    TAGHSIM_NAPAYDAR = "تقسیم سود ناپایدار"
    DIVERGENCE_PRICE = "واگرایی: قیمت جلوتر از بنیاد"
    DIVERGENCE_BONIAD = "واگرایی: بنیاد جلوتر از قیمت"
    RAVAND_SOUDI = "روند خزشی صعودی"
    RAVAND_NOZULI = "روند خزشی نزولی"
    FORSAT_SHEKAR = "فرصت شکار (بنیاد قوی، بازار بی‌تفاوت)"
    BAZDEH_NAGHDI = "بازده نقدی جذاب"
    ROSHD_REAL1 = "اختلال رشد واقعی (شدت ۱)"
    ROSHD_REAL2 = "اختلال رشد واقعی (شدت ۲)"
    ROSHD_REAL3 = "اختلال رشد واقعی (شدت ۳)"
    SODAVARI_REAL1 = "سودآوری واقعی کمی منفی"
    SODAVARI_REAL2 = "سودآوری واقعی نسبتاً منفی"
    SODAVARI_REAL3 = "سودآوری واقعی به‌شدت منفی"
    NAVASAN_ROSHD = "نوسان شدید رشد همراه با کیفیت پایین"
    HABAB_MOMENTUM = "حباب قیمت (مومنتوم بدون پشتوانه بنیادی)"
    E_TEMAD_PAYIN = "اطمینان پایین به تحلیل"
    DADE_NAKAFI = "داده ناکافی"
    ROE_BA_KIFIT = "ROE باکیفیت (متکی بر حاشیه سود)"
    ROE_BA_AHARAM = "ROE متکی بر اهرم"
    BONIAD_GHOOY = "بنیاد قوی با قیمت نسبتاً پایین"
    SHEKAFE_SOOD_NAGHD = "شکاف سود و جریان نقد"
    DEBT_CRITICAL = "بدهی بحرانی (احتمال ورشکستگی)"
    CFO_EXTREME = "جریان نقد عملیاتی نامتعارف"
    DADE_YA_SHARAYET_BAHRANI = "داده یا شرایط بحرانی (ROE/سود منفی)"
    EPS_MANFI = "EPS منفی – هشدار زیان"
    DATA_CONSISTENCY_WARNING = "هشدار ناسازگاری داده‌ها"
    DATA_ANOMALY = "دادهٔ پرت"

class FieldType(Enum):
    NUMBER = "number"
    PERCENT = "percent"
    RATIO = "ratio"
    TOMAN = "toman"

@dataclass
class WarningInfo:
    type: str
    severity: str
    message: str

class WarningType(Enum):
    DEBT_EQUITY_HIGH = "debt_to_equity_set_to_10"
    FIELD_CONVERTED = "field_converted_from_percent"
    VALUE_CLIPPED = "value_clipped_to_range"
    DEFAULT_USED = "default_value_used"
    ROA_GT_ROE = "roa_greater_than_roe"
    DEBT_ASSET_CRITICAL = "debt_asset_near_1"
    DPS_GT_EPS_WARNING = "dps_exceeds_eps"
    FIELD_OUT_OF_RANGE = "field_out_of_range"
    EPS_NEGATIVE = "eps_negative"
    DATA_CONTRACT_VIOLATION = "data_contract_violation"
    DATA_CONSISTENCY = "data_consistency_warning"
    SUSPICIOUS_CONVERSION = "suspicious_conversion"
    PE_PRICE_EPS_MISMATCH = "pe_price_eps_mismatch"
    DATA_ANOMALY = "data_anomaly"
    CONFIG_DRIFT = "config_drift"
    UNIT_AMBIGUITY = "unit_ambiguity"
    PERIOD_ALIGNMENT_ASSUMED = "period_alignment_assumed"  # PATCH-22

WARNING_METADATA = {
    WarningType.DEBT_EQUITY_HIGH: {"severity": "MAJOR", "message": "بدهی/دارایی ≥ ۱؛ نسبت بدهی به حقوق صاحبان به None تنظیم شد"},
    WarningType.FIELD_CONVERTED: {"severity": "INFO", "message": "فیلد درصدی به نسبت تبدیل شد"},
    WarningType.VALUE_CLIPPED: {"severity": "MINOR", "message": "مقدار به بازهٔ مجاز محدود شد"},
    WarningType.DEFAULT_USED: {"severity": "INFO", "message": "مقدار پیش‌فرض برای فیلد گم‌شده استفاده شد"},
    WarningType.ROA_GT_ROE: {"severity": "MAJOR", "message": "ROA بزرگ‌تر از ROE نشانهٔ ناسازگاری احتمالی داده"},
    WarningType.DEBT_ASSET_CRITICAL: {"severity": "CRITICAL", "message": "بدهی/دارایی ≥ ۰.۹۵ – اهرم بحرانی"},
    WarningType.DPS_GT_EPS_WARNING: {"severity": "MAJOR", "message": "DPS بزرگ‌تر از EPS – ریسک پوشش سود دورهٔ جاری"},
    WarningType.FIELD_OUT_OF_RANGE: {"severity": "MAJOR", "message": "مقدار فیلد خارج از بازهٔ مجاز"},
    WarningType.EPS_NEGATIVE: {"severity": "MAJOR", "message": "EPS منفی – سودآوری تحت فشار"},
    WarningType.DATA_CONTRACT_VIOLATION: {"severity": "CRITICAL", "message": "ورودی، قرارداد داده را نقض می‌کند"},
    WarningType.DATA_CONSISTENCY: {"severity": "MAJOR", "message": "ناسازگاری بین ROE، P/B و EPS تشخیص داده شد"},
    WarningType.SUSPICIOUS_CONVERSION: {"severity": "MINOR", "message": "مقدار درصدی بسیار کوچک به نسبت تبدیل شد؛ احتمالاً از قبل نسبت بوده"},
    WarningType.PE_PRICE_EPS_MISMATCH: {"severity": "MAJOR", "message": "عدم تطابق P/E با قیمت/EPS – احتمال خطای داده"},
    WarningType.DATA_ANOMALY: {"severity": "MAJOR", "message": "بررسی اقتصادپذیری ناموفق – مقدار از بازهٔ معقول فراتر رفته"},
    WarningType.CONFIG_DRIFT: {"severity": "CRITICAL", "message": "پیکربندی به‌طور خودکار تنظیم شده؛ لطفاً به‌صورت دستی بازبینی کنید"},
    WarningType.UNIT_AMBIGUITY: {"severity": "CRITICAL", "message": "واحد مقدار ورودی نامشخص است و به‌طور ایمن قابل تعیین نیست"},
    WarningType.PERIOD_ALIGNMENT_ASSUMED: {"severity": "MAJOR", "message": "هم‌دوره بودن درآمد و جریان نقد تأیید نشده است؛ نسبت فقط تشخیصی است و نباید وارد امتیازدهی شود."},
}

@dataclass
class FieldLineageRecord:
    field_name: str
    original_value: Optional[float]
    final_value: Optional[float]
    transformations: List[str] = field(default_factory=list)
    source: str = "unknown"
    reliability: float = 1.0
    was_clipped: bool = False
    clip_direction: Optional[str] = None
    clip_bound: Optional[float] = None
    data_status: str = "VALID"
    decision_eligibility: str = "free"
    scoring_eligibility: bool = True
    raw_value: Optional[float] = None
    anomaly_detected: bool = False
    anomaly_severity: str = ""
    outlier_threshold: Optional[float] = None
    outlier_deviation: Optional[float] = None
    confidence_penalty: float = 0.0
    anomaly_impact_factor: Optional[float] = None
    anomaly_confidence: Optional[float] = None
    scoring_transform: str = "identity"
    scoring_input: Optional[float] = None
    effective_scoring_input: Optional[float] = None
    unit_type: Optional[str] = None
    # PATCH-CFO-06: explicit period-alignment status for derived metrics
    # that combine multi-period inputs (e.g. operating_cash_to_revenue).
    # Values include VERIFIED (trusted attestation only), MATCHED_UNATTESTED, ASSUMED, INVALID, MISMATCH, NOT_APPLICABLE
    period_alignment_status: str = "UNKNOWN"
    # Retain an unverified derived calculation for audit/display only.
    diagnostic_value: Optional[float] = None

@dataclass
class BaseStockData:
    symbol: str
    price: Optional[float] = None
    pe: Optional[float] = None
    pe_industry: Optional[float] = None
    eps: Optional[float] = None
    dps: Optional[float] = None
    gross_margin_ttm: Optional[float] = None
    ttm_operating_margin: Optional[float] = None
    net_margin_ttm: Optional[float] = None
    p_fcf_company: Optional[float] = None
    ev_ebit: Optional[float] = None
    debt_to_asset: Optional[float] = None
    debt_to_equity: Optional[float] = None  # app_fix_04: promote to input (was derived-only)
    interest_coverage_ratio: Optional[float] = None
    revenue_growth_1m: Optional[float] = None
    revenue_growth_3m: Optional[float] = None
    revenue_growth_5m: Optional[float] = None
    revenue_growth_9m: Optional[float] = None
    momentum_1m: Optional[float] = None
    momentum_3m: Optional[float] = None
    momentum_6m: Optional[float] = None
    momentum_12m: Optional[float] = None
    prod_growth_1: Optional[float] = None
    prod_growth_2: Optional[float] = None
    prod_growth_3: Optional[float] = None
    prod_growth_4: Optional[float] = None
    prod_growth_5: Optional[float] = None
    sales_vol_growth_1: Optional[float] = None
    sales_vol_growth_2: Optional[float] = None
    sales_vol_growth_3: Optional[float] = None
    sales_vol_growth_4: Optional[float] = None
    sales_vol_growth_5: Optional[float] = None
    rev_growth_1: Optional[float] = None
    rev_growth_2: Optional[float] = None
    rev_growth_3: Optional[float] = None
    rev_growth_4: Optional[float] = None
    rev_growth_5: Optional[float] = None
    ps_ratio: Optional[float] = None
    pb: Optional[float] = None
    roe: Optional[float] = None
    roa: Optional[float] = None
    operating_margin_q: Optional[float] = None
    net_margin_q: Optional[float] = None
    revenue_quarterly: Optional[float] = None
    operating_cash_flow: Optional[float] = None
    last_update: Optional[datetime] = None
    # Phase 3.5a: industry key (optional, for weight resolution §6.4)
    industry: Optional[str] = None
    # Stage 5 / Data Infrastructure: analysis_date (per-period)
    # Used for period_key derivation and forward-return alignment.
    analysis_date: Optional[datetime] = None
    # Field-level source-period provenance for multi-field derived metrics.
    # Empty by default; consumers must fail closed when it is absent.
    field_period_identity: Dict[str, Dict[str, Any]] = field(default_factory=dict)

@dataclass
class RawStockData(BaseStockData):
    input_unit_overrides: Dict[str, str] = field(default_factory=dict)
    # Patch15: canonical period label M1..M999; no padded aliases.
    # Populated by GUI in trend mode. None in portfolio mode.
    period_key: Optional[str] = None
    # app1: user-editable display label (tab title). Independent
    # from period_key. Does NOT affect comparison. None if unset.
    period_label: Optional[str] = None
    # app1: user-editable display label (tab title). Independent
    # from period_key. Does NOT affect comparison. None if unset.
    period_label: Optional[str] = None
    # app1: user-editable display label (tab title). Independent
    # from period_key. Does NOT affect comparison. None if unset.
    period_label: Optional[str] = None
    # app1: user-editable display label (tab title). Independent
    # from period_key. Does NOT affect comparison. None if unset.
    period_label: Optional[str] = None

@dataclass
class NormalizedStockData(BaseStockData):
    # app_fix_04: debt_to_equity is INHERITED from BaseStockData now.
    debt_equity_status: Optional[DebtEquityStatus] = None
    payout_ratio: Optional[float] = None
    p_d: Optional[float] = None
    operating_cash_to_revenue: Optional[float] = None
    _lineage: Dict[str, FieldLineageRecord] = field(default_factory=dict)
    _warnings: List[Any] = field(default_factory=list)
    _quality_report: Optional[Dict[str, Any]] = None
    _missing_growth: bool = False
    _last_update: Optional[datetime] = None
    _anomaly_details: List[Dict[str, Any]] = field(default_factory=list)
    _fallbacks: List[FallbackContract] = field(default_factory=list)

    def __post_init__(self):
        if self.last_update is not None:
            self._last_update = self.last_update
        elif self._last_update is not None:
            self.last_update = self._last_update

    @property
    def fallbacks(self) -> List[FallbackContract]:
        """FIX-01 (audit-2026-09-30): public alias for _fallbacks."""
        return list(self._fallbacks)

@dataclass
class ModuleScores:
    profitability: float
    growth: float
    valuation: float
    financial_health: float
    momentum: float
    contribution: Dict[str, Dict[str, float]] = field(default_factory=dict)
    def to_dict(self):
        return {
            'profitability': self.profitability,
            'growth': self.growth,
            'valuation': self.valuation,
            'financial_health': self.financial_health,
            'momentum': self.momentum,
            'contribution': self.contribution
        }

@dataclass
class Evidence:
    score: float
    score_adj: float
    weights: Dict[str, float]
    policy_modifier: float

@dataclass
class FlagItem:
    flag: str
    severity: str
    impact: float
    reason: str
    dedup_factor: Optional[str] = None
    effective_impact: float = 0.0
    confidence_penalty: float = 0.0
    confidence_boost: float = 0.0
    recommendation_cap: int = 5
    diagnostic_only: bool = False
    flag_id: Optional[str] = None
    impact_unit: str = "percent"
    # PATCH-12: explicit state semantics (ISSUE-02)
    # condition_status: "TRIGGERED" | "NOT_TRIGGERED" | "NOT_EVALUATED"
    # decision_effect: "NONE" | "SCORE" | "CONFIDENCE" | "CONSTRAINT" | "GATE"
    condition_status: str = "TRIGGERED"
    decision_effect: str = "NONE"

@dataclass
class Confidence:
    score: float
    breakdown: Dict[str, float]

@dataclass
class Classification:
    best_label: str
    memberships: Dict[str, float]
    archetypes: Dict[str, float] = field(default_factory=dict)
    conflicts: List[str] = field(default_factory=list)

# -------------------------------------------------------------------
#  ✅ F‑12 + F‑19 + F‑20: AnalysisResult با __post_init__ نرمال‌سازی
# -------------------------------------------------------------------
@dataclass
class AnalysisResult:
    symbol: str
    version: str
    analysis_date: str
    annual_inflation: float
    final_score_canonical: float = 0.0
    evidence_score: float = 0.0
    module_scores: Optional[ModuleScores] = None
    recommendation: str = ""
    classification: Optional[Classification] = None
    flags: List[FlagItem] = field(default_factory=list)
    narrative_text: str = ""
    enhanced_narrative: str = ""
    narrative: dict = field(default_factory=dict)
    effect_summary: dict = field(default_factory=dict)
    runtime_evidence: list = field(default_factory=list)
    confidence: Optional[Confidence] = None
    badges: List[str] = field(default_factory=list)
    risk_score: float = 0.0
    risk_level: str = "unknown"
    risk_components: list = field(default_factory=list)
    risk_modifier_effective: float = 0.0
    fundamental_risk: dict = field(default_factory=dict)
    data_risk: dict = field(default_factory=dict)
    overall_decision_risk: dict = field(default_factory=dict)
    gate_rule: dict = field(default_factory=dict)
    stars_basis: dict = field(default_factory=dict)
    decision_usable: bool = False
    limiting_reasons: list = field(default_factory=list)
    absolute_risk: Optional[float] = None
    relative_risk: Optional[float] = None
    raw_data: Optional[RawStockData] = None
    cleaned_data: Optional[NormalizedStockData] = None
    _module_details: Dict[str, Any] = field(default_factory=dict)
    lineage: Dict[str, Any] = field(default_factory=dict)
    pipeline_order: List[str] = field(default_factory=list)
    final_decision: Optional[Dict[str, Any]] = None
    config_snapshot: Optional[Dict[str, Any]] = None
    trend_state: Dict[str, Any] = field(default_factory=dict)
    fallbacks: List[FallbackContract] = field(default_factory=list)
    # A-01: source period identity (see SOURCE_PERIOD_IDENTITY contract).
    # Populated by Pipeline.run; never guessed. Empty dict means
    # pipeline did not run (status implicitly UNKNOWN).
    source_period_identity: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        """
        ✅ F‑12 + F‑19 + F‑20: نرمال‌سازی خودکار.
        """
        # F‑12: risk_score هرگز None نباشد
        # A-01: defensive dict coercion for new field
        if not isinstance(self.source_period_identity, dict):
            self.source_period_identity = {}
        if self.risk_score is None:
            self.risk_score = 0.0
        try:
            self.risk_score = float(self.risk_score)
        except (TypeError, ValueError):
            self.risk_score = 0.0

        # F‑12: absolute_risk و relative_risk هم نباید None باشند (اگر داده شده باشند)
        if self.absolute_risk is None:
            self.absolute_risk = self.risk_score
        # relative_risk می‌تواند None بماند (اختیاری)

        # F‑19: اطمینان از dict بودن فیلدهای ساختاری
        if not isinstance(self.narrative, dict):
            self.narrative = {}
        if not isinstance(self.effect_summary, dict):
            self.effect_summary = {}
        if not isinstance(self.gate_rule, dict):
            self.gate_rule = {}
        if not isinstance(self.stars_basis, dict):
            self.stars_basis = {}
        if not isinstance(self.fundamental_risk, dict):
            self.fundamental_risk = {}
        if not isinstance(self.data_risk, dict):
            self.data_risk = {}
        if not isinstance(self.overall_decision_risk, dict):
            self.overall_decision_risk = {}
        if not isinstance(self.lineage, dict):
            self.lineage = {}
        if not isinstance(self.trend_state, dict):
            self.trend_state = {}

        # F‑19: اطمینان از list بودن فیلدهای لیستی
        if not isinstance(self.runtime_evidence, list):
            self.runtime_evidence = []
        if not isinstance(self.risk_components, list):
            self.risk_components = []
        if not isinstance(self.limiting_reasons, list):
            self.limiting_reasons = []
        if not isinstance(self.flags, list):
            self.flags = []
        if not isinstance(self.badges, list):
            self.badges = []
        if not isinstance(self.pipeline_order, list):
            self.pipeline_order = []

        # F‑20: اطمینان از list بودن fallbacks
        if not isinstance(self.fallbacks, list):
            self.fallbacks = []

    @property
    def final_score(self) -> float:
        return self.final_score_canonical

# -------------------------------------------------------------------
#  تولید پیش‌فرض field_rules برای Config
# -------------------------------------------------------------------
def _build_default_field_rules_config() -> Dict[str, Dict[str, Any]]:
    cfg = {}
    cfg["symbol"] = {"data_quality_weight": 0.0, "reliability": 1.0}
    cfg["price"] = {"clip_min": 1, "clip_max": 100_000_000,
                    "data_quality_weight": 5.0, "reliability": 1.0,
                    "outlier_threshold": 50_000_000,
                    "economic_plausibility_high": 100_000_000,
                    "economic_plausibility_low": 1}
    cfg["pe"] = {"data_quality_weight": 5.0, "reliability": 1.0,
                 "outlier_threshold": 40,
                 "economic_plausibility_high": 100,
                 "economic_plausibility_low": 0.5}
    cfg["pe_industry"] = {"clip_min": 0, "clip_max": 100,
                          "data_quality_weight": 3.0, "reliability": 0.9,
                          "outlier_threshold": 30,
                          "economic_plausibility_high": 50,
                          "economic_plausibility_low": 1.0}
    cfg["pb"] = {"clip_min": 0, "clip_max": 50,
                 "data_quality_weight": 4.0, "reliability": 1.0,
                 "outlier_threshold": 20,
                 "economic_plausibility_high": 30,
                 "economic_plausibility_low": 0.1}
    cfg["ps_ratio"] = {"clip_min": 0, "clip_max": 100,
                       "data_quality_weight": 3.0, "reliability": 1.0,
                       "outlier_threshold": 30,
                       "economic_plausibility_high": 50,
                       "economic_plausibility_low": 0.1}
    cfg["ev_ebit"] = {"clip_min": 0, "clip_max": 500,
                      "data_quality_weight": 4.0, "reliability": 1.0,
                      "outlier_threshold": 100,
                      "economic_plausibility_high": 200,
                      "economic_plausibility_low": 0.5}
    cfg["p_fcf_company"] = {"clip_min": 0, "clip_max": 500,
                            "data_quality_weight": 4.0, "reliability": 0.9,
                            "outlier_threshold": 200,
                            "economic_plausibility_high": 200,
                            "economic_plausibility_low": 0.5}
    cfg["eps"] = {"clip_max": 1_000_000,
                  "data_quality_weight": 5.0, "reliability": 1.0,
                  "economic_plausibility_high": 1_000_000,
                  "economic_plausibility_low": -1_000_000}
    cfg["dps"] = {"clip_min": 0, "clip_max": 1_000_000,
                  "data_quality_weight": 3.0, "reliability": 1.0,
                  "economic_plausibility_high": 1_000_000,
                  "economic_plausibility_low": 0}
    cfg["roe"] = {"data_quality_weight": 5.0, "reliability": 1.0,
                  "outlier_threshold": 5.0,
                  "economic_plausibility_high": 5.0,
                  "economic_plausibility_low": -1.0}
    cfg["roa"] = {"data_quality_weight": 4.0, "reliability": 1.0,
                  "outlier_threshold": 1.5,
                  "economic_plausibility_high": 1.5,
                  "economic_plausibility_low": -1.0}
    margin_fields = {
        "gross_margin_ttm": 4.0,
        "ttm_operating_margin": 4.0,
        "net_margin_ttm": 4.0,
        "operating_margin_q": 3.0,
        "net_margin_q": 3.0,
    }
    for fname, dw in margin_fields.items():
        cfg[fname] = {
            "data_quality_weight": dw,
            "reliability": 1.0 if "ttm" in fname else 0.9,
            "outlier_threshold": 0.8,
            "economic_plausibility_high": 1.0,
            "economic_plausibility_low": -1.0,
        }
    cfg["revenue_quarterly"] = {
        "data_quality_weight": 4.0, "reliability": 1.0,
        "economic_plausibility_high": 10_000_000.0,
        "economic_plausibility_low": 0.0,
    }
    cfg["operating_cash_flow"] = {
        "data_quality_weight": 4.0, "reliability": 1.0,
        "economic_plausibility_high": 10_000_000.0,
        "economic_plausibility_low": -10_000_000.0,
    }
    cfg["debt_to_asset"] = {
        "data_quality_weight": 5.0, "reliability": 1.0,
        "outlier_threshold": 1.0,
        "critical_threshold": 0.95,
        "economic_plausibility_high": 1.5,
        "economic_plausibility_low": 0.0,
    }
    cfg["debt_to_equity"] = {
        "clip_min": 0.0, "clip_max": 20.0,
        "data_quality_weight": 5.0, "reliability": 1.0,
        "outlier_threshold": 10.0,
        "economic_plausibility_high": 20.0,
        "economic_plausibility_low": 0.0,
    }
    cfg["interest_coverage_ratio"] = {
        "clip_min": None, "clip_max": 1000.0,
        "data_quality_weight": 5.0, "reliability": 1.0,
        "outlier_threshold": 500,
        "economic_plausibility_high": 1000.0,
        "economic_plausibility_low": -1000.0,
    }
    growth_momentum_fields = [
        ("revenue_growth_1m", 3.0),
        ("revenue_growth_3m", 4.0),
        ("revenue_growth_5m", 3.0),
        ("revenue_growth_9m", 4.0),
        ("prod_growth_1", 2.0),
        ("prod_growth_2", 2.0),
        ("prod_growth_3", 2.0),
        ("prod_growth_4", 2.0),
        ("prod_growth_5", 2.0),
        ("sales_vol_growth_1", 3.0),
        ("sales_vol_growth_2", 3.0),
        ("sales_vol_growth_3", 3.0),
        ("sales_vol_growth_4", 3.0),
        ("sales_vol_growth_5", 3.0),
        ("rev_growth_1", 3.0),
        ("rev_growth_2", 3.0),
        ("rev_growth_3", 3.0),
        ("rev_growth_4", 3.0),
        ("rev_growth_5", 3.0),
        ("momentum_1m", 2.0),
        ("momentum_3m", 3.0),
        ("momentum_6m", 3.0),
        ("momentum_12m", 4.0),
    ]
    for fname, dw in growth_momentum_fields:
        if "momentum" in fname:
            high, low = 10.0, -1.0
            outlier = 5.0
        else:
            high, low = 5.0, -1.0
            outlier = 2.0
        cfg[fname] = {
            "data_quality_weight": dw,
            "reliability": 0.8 if ("prod" in fname or "rev_growth" in fname or "sales_vol" in fname) else 0.9,
            "outlier_threshold": outlier,
            "economic_plausibility_high": high,
            "economic_plausibility_low": low,
        }
    return cfg

# -------------------------------------------------------------------
#  DEFAULT_CONFIG (بدون تغییر نسبت به v52.33 — F‑25 برای فاز بعد)
# -------------------------------------------------------------------
CONFIG_VERSION = 54
DEFAULT_CONFIG = {
    "config_version": CONFIG_VERSION,
    "input_schema_version": "ratio_input",
    "input_schema_notes": {
        "description": "input_schema_version defines the canonical input format expected by the system.",
        "ratio_input": "All ratio fields (growth, margin, momentum, etc.) must be provided as decimal ratio (e.g., 0.15 for 15%).",
        "percent_input": "All ratio fields must be provided as percentage (e.g., 15 for 15%).",
        "interaction_with_unit_type": "field_rules may override for specific fields using 'unit_type' attribute. Explicit 'input_unit_overrides' in RawStockData always takes precedence.",
        "contradiction_policy": "If input_schema_version=ratio_input but field_rules.unit_type=percent, the unit_type wins for that field. This is intended behavior for legacy percent fields."
    },
    "inflation": {"annual": 0.40},
    "history_store": {
        # app125: enabled to activate trend / rank_trajectory /
        # sector_rank_trajectory / decision_features f2..f8.
        # The caller must provide distinct last_update per period
        # so that period_keys are unique.
        # app9 (2026-10-18): DISABLED per user — no analysis persistence.
        "enabled": False,
        "db_path": "fis_history.db",
        "snapshot_schema_version": "snapshot/v1",
    },
    "product_layer": {
        "industry_regime_combination": "industry_replaces",
        "freeze_industry_weights": False,
        "analysis_window_size": 5,
        "default_combination_policy": "strict",
        "min_sector_peers": 3,
    },
    "decision_engine": {
        "schema_version": "decision/v1",
        "enable": True,
        "hysteresis": {
            "enable": True,
            "confirmation_periods": 2,
        },
        "rules": [
            {
                "id": "exit_audit_fail",
                "priority": 10,
                "conditions": {
                    "f12_audit_status": {"in": ["FAIL"]},
                },
                "state": "UNKNOWN",
            },
            {
                "id": "exit_critical_risk",
                "priority": 20,
                "conditions": {
                    "f10_risk_level": {"eq": "critical"},
                },
                "state": "EXIT",
            },
            {
                "id": "reduce_high_risk",
                "priority": 30,
                "conditions": {
                    "f10_risk_level": {"eq": "high"},
                },
                "state": "REDUCE",
            },
            {
                "id": "sell_sector_deteriorating",
                "priority": 38,
                "conditions": {
                    "f13_sector_rank_delta": {"lte": -2},
                    "f10_risk_level": {"in": ["medium", "high", "critical"]},
                },
                "state": "DETERIORATING",
            },
            {
                "id": "deteriorating_confirmed",
                "priority": 39,
                "conditions": {
                    "f7_rank_delta": {"lte": -2},
                    "f14_trajectory_score": {"lt": 45},
                    "f10_risk_level": {"in": ["medium", "high", "critical"]},
                },
                "state": "DETERIORATING",
            },
            {
                "id": "deteriorating_rank_fall",
                "priority": 40,
                "conditions": {
                    "f7_rank_delta": {"lt": -2},
                    "f10_risk_level": {"in": ["medium", "high"]},
                },
                "state": "DETERIORATING",
            },
            {
                "id": "buy_confirmed_by_trajectory",
                "priority": 45,
                "conditions": {
                    "f7_rank_delta": {"gte": 1},
                    "f14_trajectory_score": {"gte": 55},
                    "f5_global_percentile": {"gte": 0.70},
                    "f10_risk_level": {"in": ["low", "medium"]},
                    "f1_current_score": {"gte": 55},
                },
                "state": "BUY_CANDIDATE",
            },
            {
                "id": "buy_sector_leader",
                "priority": 46,
                "conditions": {
                    "f6_sector_percentile": {"gte": 0.80},
                    "f2_abs_trend_slope": {"gt": 0.0},
                    "f10_risk_level": {"in": ["low", "medium"]},
                    "f1_current_score": {"gte": 55},
                },
                "state": "BUY_CANDIDATE",
            },
            {
                "id": "buy_sector_trending",
                "priority": 47,
                "conditions": {
                    "f13_sector_rank_delta": {"gt": 0},
                    "f5_global_percentile": {"gte": 0.60},
                    "f10_risk_level": {"in": ["low", "medium"]},
                    "f1_current_score": {"gte": 55},
                },
                "state": "BUY_CANDIDATE",
            },
            {
                "id": "buy_rank_and_trend",
                "priority": 48,
                "conditions": {
                    "f5_global_percentile": {"gte": 0.80},
                    "f2_abs_trend_slope": {"gt": 0.0},
                    "f7_rank_delta": {"gte": 0},
                    "f10_risk_level": {"in": ["low", "medium"]},
                    "f1_current_score": {"gte": 55},
                },
                "state": "BUY_CANDIDATE",
            },
            {
                "id": "buy_top_rank_rising",
                "priority": 50,
                "conditions": {
                    "f5_global_percentile": {"gte": 0.80},
                    "f2_abs_trend_slope": {"gt": 0.0},
                    "f7_rank_delta": {"gte": 0},
                    "f10_risk_level": {"in": ["low", "medium"]},
                    "f1_current_score": {"gte": 65},
                },
                "state": "BUY_CANDIDATE",
            },
            {
                "id": "watch_mid_rank_flat",
                "priority": 60,
                "conditions": {
                    "f5_global_percentile": {"gte": 0.40, "lt": 0.80},
                },
                "state": "WATCH",
            },
            {
                "id": "default_hold",
                "priority": 999,
                "conditions": {},
                "state": "HOLD",
            },
        ],
    },
    "calibration": {
        "pe_midpoint_base": 7.2, "pe_midpoint_inflation_factor": 3.0,
        "debt_asset_midpoint": 0.38, "icr_midpoint": 3.0,
        "roe_real_midpoint": 0.15, "gross_margin_midpoint": 0.25,
        "operating_margin_midpoint": 0.15, "net_margin_midpoint": 0.12,
        "roa_midpoint": 0.15, "cfo_revenue_midpoint": 0.10
    },
    "weights": {
        # # WARNING-APP6: base_weights_shadow == base_weights (identical values).
        # Shadow compute (pipeline._shadow_score_raw_407) uses base_weights_shadow.
        # Active compute uses base_weights (or industry_profile override).
        # If both paths receive the same weights, shadow_divergence is
        # structurally ~0. See X-17, O-45 in FIS_INVESTIGATION_LOG.md.
        # Do NOT change this without explicit owner approval + Before/After.
        "base_weights_shadow": {"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        
        "base_weights": {'profitability': 0.22, 'growth': 0.29, 'valuation': 0.21, 'financial_health': 0.2, 'momentum': 0.08},
        "valuation_original_weights": {
            "pe": 0.27, "pb": 0.22, "ps_ratio": 0.13,
            "ev_ebit": 0.18, "p_fcf_company": 0.10, "valuation_gap": 0.10
        },
        # Growth Calibration v1 (2026-09-25)
        # Evidence base: phase7_verify.py on 281 records / 109 symbols.
        #
        # Weight changes:
        #   rev1  0.20 -> 0.10  (redundant with rev3; Pearson r=+0.85)
        #   rev3  0.25 -> 0.45  (strongest IC in M2; plateau robust [0.60-0.80])
        #   rev9  0.25 -> 0.25  (most temporally stable; std=0.09, 0 sign flips)
        #   vol   0.15 -> 0.10  (IC ~ +0.08)
        #   prod  0.15 -> 0.10  (IC ~ 0)
        #
        # Observed results (phase7_compare.py, same 281 records):
        #   Pooled IC          : +0.147 -> +0.173   (delta +0.026)
        #   M1 (n=106)         : +0.020 -> -0.025   (caveat: slight regression)
        #   M2 (n=100)         : +0.371 -> +0.385   (improvement)
        #   M3 (n=75)          : -0.004 -> +0.032   (improvement)
        #   Dispersion std     : 4.669 -> 5.713     (less compression)
        #   Range              : [36.4, 61.8] -> [34.4, 65.3]
        #
        # Verdict: marginal but positive pooled improvement; dispersion
        #          reduced ~22%; M1 slight regression is a documented caveat.
        #          Retained for future re-validation as more data becomes
        #          available.
        #
        # Known unresolved caveat (separate issue):
        #   Actual growth_score IC = -0.061 vs synthetic +0.126 suggests
        #   pipeline compression in the impact -> score path (coverage
        #   blending + negative penalty + quality dynamic). Weight change
        #   mitigates but does not eliminate this.
        #
        # Rollback: cp core_base.py.backup core_base.py   (backup exists
        #           alongside the file after app42 run)
        "growth_original_weights": {"rev1": 0.10, "rev3": 0.45, "rev9": 0.25, "vol": 0.10, "prod": 0.10},
        "financial_health_original_weights": {
            "debt_asset": 0.45,
            "icr": 0.55
        },
        "financial_health_diagnostic_weights": {
            "debt_equity": 0.3125,
            "note": "debt_equity is diagnostic-only and does not participate in scoring. Original weight kept for transparency."
        },
        "momentum_original_weights": {"momentum_1m": 0.10, "momentum_3m": 0.20, "momentum_6m": 0.30, "momentum_12m": 0.40}
    },
    "valuation": {
        "pe_midpoint_base": 7.2, "pe_midpoint_inflation_factor": 3.0,
        "pe_abs_steepness": -0.5, "pe_rel_steepness": -3.0,
        "pb_roe_ratio_midpoint": 8, "pb_roe_ratio_steepness": -0.8,
        "ps_ratio_midpoint": 3, "ps_ratio_steepness": -0.8,
        "ev_ebit_midpoint": 12, "ev_ebit_steepness": -0.3,
        "p_fcf_midpoint": 35.0, "p_fcf_steepness": -0.08,
        "pe_low_trap": 3, "pe_high_warning": 25, "pe_extreme": 40,
        "pe_missing_default": 15, "pb_default": 10, "ev_default": 10,
        "safe_roe_floor": 0.02, "pb_roe_ratio_cap": 50,
        "pb_roe_high_threshold": 1.5, "pb_roe_high_cap": 40,
        "pb_negative_roe_mid": 1.5, "pb_negative_roe_steep": -1.0, "pb_negative_roe_cap": 25,
        "pb_reliability_threshold": 0.6, "pb_reliability_penalty": 0.5,
        "pe_negative_floor": 10.0
    },
    "profitability": {
        "roe_real_midpoint": 0.15, "roe_steepness": 3.0,
        "margin_operating_midpoint": 0.15, "margin_operating_steepness": 6.0,
        "margin_net_midpoint": 0.12, "margin_net_steepness": 10.0,
        "margin_gross_midpoint": 0.25, "margin_gross_steepness": 5.5,
        "roa_midpoint": 0.15, "roa_steepness": 6.0,
        "cfo_revenue_midpoint": 0.10, "cfo_revenue_steepness": 10.0,
        "roe_real_caps": {"weak_positive": 0.05, "cap_weak": 45,
                         "moderate_positive": 0.10, "cap_moderate": 55,
                         "strong_positive": 0.25, "cap_strong": 90},
        "roe_risk_modifier": {
            "enable": True, "weak_threshold": 0.05, "moderate_threshold": 0.10,
            "weak_penalty_base": 0.25, "moderate_penalty_base": 0.10,
            "weak_severity_slope": 0.30, "moderate_severity_slope": 0.15
        },
        "use_caps_with_risk_mod": False,
        "roe_default": 10,
        "roe_min_valid": -1.0,
        "roe_quality_check": {
            "roe_high": 0.35,
            "roa_low": 0.10,
            "debt_high": 0.55,
        },
        "real_roe_penalty_enabled": False,
        "real_roe_penalty_note": "If enabled, applies an additional penalty to raw_score when real ROE is below the severe threshold. Currently disabled: real ROE is diagnostic_only and does not directly affect scoring. Enable only after calibration and validation.",
        "use_real_roe_in_scoring": False
    },
    "growth": {
        "smoothed_growth_weights": [0.1, 0.4, 0.3, 0.2],
        "trim_proportion": 0.2,
        "rev_steepness": [8.0, 8.0, 3.2, 8.0, 8.0],
        "quality_weights": {"trend": 0.20, "stability": 0.20, "persistence": 0.15},  # P2-04: removed dead keys
        "quality_score_weight": 0.6,
        "max_quality_weight": 0.60,  # app_fix_09: align to qsw=0.6 (was dead 0.65)
        "min_quality_weight": 0.25,
        "correlation_weight": 0.6,
        "divergence_weight": 0.4,
        "volume_reliance_thresholds": {"critical": 0.05, "major": 0.10, "minor": 0.20},
        "adj_g1_cap": -0.2,
        "growth_negative_penalty_factor": 2.5,
        # Patch17 SHADOW candidate: zero-anchored normalized logistic.
        # This reverses the legacy severity ordering while preserving a
        # continuous zero boundary. It is NOT yet OOS-validated.
        # Historical v53 evidence (53 symbols): legacy inverted IC=+0.135,
        # no-penalty IC=+0.062, prior direct sign-flip IC=+0.024 and a
        # 16-point mean-score drop. Those results apply to the historical
        # experiment only; they do not validate this normalized curve.
        # Keep this candidate in Shadow until the SAME population and
        # forward-return validation can be reproduced.
        "negative_growth_midpoint": -0.05,
        "negative_growth_steepness": 30.0,
        "negative_growth_penalty_note": (
            "Patch17 Shadow candidate: zero-anchored normalized logistic; "
            "penalty increases with negative-growth severity. NOT OOS-validated."
        ),
        # Patch17: zero floor is the continuity anchor, not an inversion control.
        "negative_growth_penalty_min": 0.0,
        "negative_growth_penalty_max": 0.75,
        "stability_high_threshold": 20.0,
        "quality_trend_steepness": 30,
        "quality_divergence_scale": 2000,
        "quality_inventory_steepness": 15,
        "quality_completeness_max_periods": 5,
        "quality_base_weight": 0.25,
        "quality_stability_scale": 100.0,
        "volume_reliance_gap_threshold_high": 0.20,
        "volume_reliance_gap_threshold_low": 0.10,
        "volume_reliance_gap_penalty_high": 200.0,
        "volume_reliance_gap_penalty_low": 100.0,
        "quality_std_multiplier": 100.0,
        "quality_score_min_components": 2,
        "growth_decision_source": "nominal",
        "growth_real_weight": 0.0,
        "auto_enable_real_weight_inflation_threshold": 0.40,
        "auto_enabled_real_weight": 0.40,
        "real_growth_consistency_threshold": 0.15,
        "volume_reliance_cap_critical": 50.0,
        "volume_reliance_cap_major": 70.0,
    },
    "financial_health": {
        "debt_asset_midpoint": 0.40, "debt_asset_steepness": -6.0,
        "debt_equity_midpoint": 0.6, "debt_equity_steepness": -3.0,
        "icr_midpoint": 5.0, "icr_steepness": 0.4,
        "icr_max_bonus": 10.0,
        "debt_asset_cap_high": 0.70, "debt_asset_cap_medium": 0.55,
        "debt_asset_high_threshold": 0.65, "debt_asset_moderate_threshold": 0.50,
        "debt_asset_high_cap": 30, "debt_asset_moderate_cap": 50,
        "debt_equity_extreme_cap": 25, "debt_equity_high_cap": 40,
        "default_score": 10,
        "icr_missing_neutral_debt_threshold": 0.40,
        "icr_missing_neutral_score": 50.0,
        "icr_missing_neutral_reliability": 0.5
    },
    "momentum": {
        "steepness": [5.0, 4.0, 3.0, 2.0],
        "momentum_max_multiplier": 1.10,
        "use_fundamental_in_sustainability": False,
        "sus_roe_threshold": 0.05, "sus_roe_factor": 2.0,
        "sus_pe_ratio_threshold": 1.5, "sus_pe_factor": 0.3,
        "sustainability_max": 1.15
    },
    "analyzers": {
        "data_trust_policy": "moderate",
        "neutral_policy": "impute_50",
        "neutral_impute_value": 50.0,
        "use_coverage_reliability": True,
        "exclude_moderate_anomalies": True
    },
    "policy_engine": {
        "thresholds": {
            "quality_score_low": 30, "debt_asset_high": 0.70,
            "mom_high": 70, "val_low": 35
        },
        "factors": {
            "low_growth_quality_factor": 0.90,
            "debt_profitability_factor": 0.95,
            "debt_growth_factor": 0.95,
            "mom_val_conflict_factor": 0.85
        }
    },
    "flags": {
        "pe_low_trap": 3, "pe_high_warning": 25, "pe_extreme": 40,
        "payout_high": 0.9, "divergence_major": 25, "divergence_severe": 35, "divergence_positive": 18,
        "thresholds": {
            "pe_low_trap": 3, "pe_high_warning": 25, "pe_extreme": 40,
            "payout_high": 0.9,
            "divergence_major": 25, "divergence_severe": 35, "divergence_positive": 18,
            "p_fcf_critical": 100, "ev_ebit_critical": 100,
            "debt_critical": 1.0,
            "roe_high": 0.40, "roe_extreme": 1.0,
            "debt_high": 0.55, "roa_low": 0.05,
            "rev_growth_high": 0.20, "margin_low": 0.15,
            "roe_real_severe": -0.20, "roe_real_moderate": -0.10,
            "mom_high_flag": 70, "val_low_flag": 35,
            "volume_reliance_critical": 0.05, "volume_reliance_major": 0.10
        },
        "fuzzy_impact_factors": {"quant_base": 0.2, "quant_slope": 0.8,
                                 "minor_base": 0.4, "minor_slope": 0.6},
        "module_penalty_thresholds": {
            "profitability_weakness": ["profitability", 40],
            "debt_overload": ["financial_health", 40],
            "valuation_expensive": ["valuation", 40],
            "earnings_quality": ["profitability", 40],
            "momentum_divergence": ["momentum", 45],
            "growth_weakness": ["growth", 40],
            "financial_distress": ["financial_health", 35]
        },
        "impact_rules": {
            "critical": {"confidence_penalty": 15, "recommendation_cap": 2},
            "major": {"confidence_penalty_first": 3, "confidence_penalty_second": 5,
                     "confidence_penalty_third": 7, "recommendation_cap": 3},
            "minor": {"recommendation_cap": 5},
            "positive": {"confidence_boost": 5}
        }
    },
    "confidence": {
        "weights": {
            "data_quality": 0.30, "consistency": 0.20, "plausibility": 0.15,
            "module_consistency": 0.15, "data_trust": 0.20
        },
        "flag_penalty_weight": 0.5,
        "max_flag_penalty": 0.4
    },
    "classification": {
        "thresholds": {"near_buy": 66, "watchlist": 50, "hold": 42, "neutral": 30},
        "star_boundaries": {"five": 70, "four": 50, "three": 45, "two": 40, "one": 30}
    },
    "breadth": {
        "threshold_60": 60, "threshold_50": 50,
        "score_map": {5: 100, 4: 85, 3: 70, 2: 55, 1: 40, 0: 25}
    },
    "orchestrator": {
        "trace_tolerance": 0.1,
        "driver_impact_threshold": 0.001,
        # app70: subtree paths exempted from the final _round_floats pass.
        # Ensures downstream formatters (narrative_engine, gui_helpers)
        # see identical underlying values for the same field, avoiding
        # display drift like -14.9% vs -15.0% for the same roe_real.
        "preserve_full_precision_paths": ["derived_metrics"]
    },
    "score_engine": {
        "method": "sigmoid",
        "missing_data_policy": "strict",
        "force_trace": False,
        "sigmoid_clip_range": [-500.0, 500.0],
        "min_config_version": 50,
        "metric_calibration": {}
    },
    "derived_metrics": {
        "pe_industry": 5.5,
        "nominal_discount_rate": 0.25,
        "fair_pe_model": "blended",
        "fair_pe_multiplier": 100.0,
        "fair_pe_growth_weight": 1.5,
        "fair_pe_risk_penalty": 5.0,
        "intrinsic_growth_clamp_min": -1.0,
        "intrinsic_growth_clamp_max": 3.0,
        "payout_cfo_threshold": 0.5,
        "payout_cfo_cash_weak": 0.1,
        "payout_high_threshold": 0.8,
        "payout_penalty_factor_1": 2.0,
        "payout_penalty_factor_2": 3.0,
        "payout_roe_negative_factor": 0.5,
        "payout_roe_low_factor": 0.8,
        "payout_debt_high_factor": 0.6,
        "payout_debt_high_threshold": 0.7,
        "lev_adj_midpoint": 0.5,
        "lev_adj_steepness": 10.0,
        "debt_critical_threshold": 1.0,
        "debt_pressure_slope": 20.0,
        "debt_pressure_multiplier": 10.0,
        "debt_pressure_critical_base": 7.0,
        "debt_pressure_critical_excess": 5.0,
        "debt_pressure_icr_relief": 0.08,
        "margin_quality_slope": 8.0,
        "margin_quality_midpoint": 0.15,
        "margin_quality_neg_factor": 0.2,
        "growth_consistency_sign_penalty": 0.1,
        "growth_consistency_sign_max": 0.3,
        "cash_conversion_midpoint": 1.0,
        "cash_conversion_steepness": 2.0,
        "leverage_risk_threshold_1": 0.5,
        "leverage_risk_factor_1": 4.0,
        "leverage_risk_factor_2": 8.0,
        "leverage_risk_factor_3": 10.0,
        "leverage_risk_icr_cap": 4.0,
        "val_gap_growth_min": 0.5,
        "val_gap_growth_max": 2.5,
        "val_gap_risk_debt_high": 0.7,
        "val_gap_risk_debt_factor": 2.0,
        "val_gap_risk_debt_critical": 3.0,
        "val_gap_risk_icr_factor": 0.5,
        "val_gap_risk_cfo_threshold": 0.05,
        "val_gap_risk_cfo_factor": 10.0,
        "val_gap_risk_min": 0.0,
        "val_gap_risk_max": 2.0,
        "fair_pe_max": 20.0,
        "fair_pe_min": 2.0,
        "quality_roe_midpoint": 0.15,
        "quality_roe_steepness": 10.0,
        "quality_roe_weight": 0.4,
        "quality_margin_weight": 0.3,
        "quality_cash_weight": 0.2,
        "quality_growth_weight": 0.1,
        "cash_quality_weight_cfo": 0.4,
        "cash_quality_weight_margin": 0.3,
        "cash_quality_base": 0.3,
        "financial_strength_debt_max": 1.0,
        "financial_strength_icr_cap": 10.0,
        "financial_strength_cfo_mult": 5.0,
        "real_discount_rate_min": 0.02,
        "real_rate_risk_premium": 0.08,
        "default_retention_if_payout_missing": 0.5,
        "rev_quality_consistency_threshold": 0.3,
        "rev_quality_consistency_penalty": 0.5,
        "rev_quality_min_periods": 3,
        "rev_quality_growth_is_real": False,
        "composite_missing_policy": "renormalize",
        "composite_min_components": 2,
        "industry_overrides": {}
    },
    "risk_engine": {
        "weights": {"business": 0.80, "valuation": 0.20},
        "thresholds": {
            "debt_asset_high": 0.60, "debt_asset_critical": 1.0,
            "debt_asset_moderate": 0.55,
            "icr_low": 3, "cfo_negative_penalty": 20,
            "roe_nominal_critical": 0.0,
            "roe_nominal_high": 0.05,
            "roe_nominal_moderate": 0.10,
            "cfo_severe_neg": -0.1, "cfo_neg": 0.0, "cfo_weak": 0.05,
            "volume_reliance_low": 0.10, "pe_high": 15, "ev_ebit_high": 15,
            "payout_high": 0.9, "payout_critical": 1.0,
            "dps_eps_high": 1.2, "dps_eps_critical": 1.5
        },
        "data_risk_levels": {"critical": 30, "high": 20, "moderate": 10},
        "data_risk_penalty_per_warning": 10.0,
        "valuation_risk": {
            "pb_very_high": 5.0, "pb_high": 3.5, "pb_moderate": 2.5,
            "pe_very_high": 50, "pe_high": 30,
            "ev_ebit_critical": 100, "ev_ebit_high": 50,
            "ps_high": 10,
            "score_very_low": 20, "score_low": 45,
            "high_threshold": 15
        },
        "risk_scores": {
            "leverage": {"critical": 35, "high": 25, "moderate": 12},
            "profitability": {"critical": 30, "high": 20, "moderate": 10},
            "cashflow": {"critical": 20, "high": 12, "moderate": 6},
            "dividend": {"critical": 15, "high": 8},
            "valuation": {"very_low": 15, "low": 8},
            "growth_stability": {"critical": 25, "high": 15, "moderate": 8}
        },
        "component_level_thresholds": {"critical": 30, "high": 20, "moderate": 10},
        "valuation_risk_scores": {"very_low": 15, "low": 8},
        "floor": {
            "debt_floor": 50.0,
            "financial_health_floor": 40.0,
            "profitability_critical_floor": 50.0,
            "data_risk_floor": 20.0,
            "financial_health_threshold": 30
        },
        "interaction_severity_boost_map": {"major": "Medium", "high": "Medium", "critical": "High"},
        "risk_adjustment": {
            "Low": 1.0,
            "Medium": 0.95,
            "High": 0.88,
            "Critical": 0.80
        },
        "enable_leverage_in_risk": True,
        "enable_growth_stability_in_risk": True,
        # I-3 FIX (contract clarification): two DISTINCT data_risk channels.
        # Channel A (GATE): whether data_risk can alter the decision gate.
        "data_risk_gate_policy": "none",
        "data_risk_gate_policy_note": (
            "Channel A — GATE semantics only. 'none' = data_risk does NOT "
            "alter the decision gate. Other options: cap_to_weak, "
            "cap_full_to_conditional, block_decision. "
            "IMPORTANT: this does NOT mean data_risk has zero effect on "
            "decision output. See Channel B (decision_risk_data_weight)."
        ),
        "data_risk_high_gate": "CONDITIONAL",
        "data_risk_critical_gate": "WEAK",
        # Channel B (DECISION RISK): contribution to overall_decision_risk_score.
        # Canonical C-3 contract: decision_risk = max(fundamental, w * data)
        "decision_risk_data_weight": 0.5,
        "decision_risk_data_weight_note": (
            "Channel B — DECISION-RISK semantics. C-3 canonical risk "
            "transfer: decision_risk = max(fundamental, w * data_risk). "
            "This weight DOES contribute to overall_decision_risk_score "
            "and (indirectly) to overall_decision_risk_level. "
            "Independent from data_risk_gate_policy. The two channels "
            "must not be conflated in AI/audit interpretation."
        ),
        # app63: optional cashflow dual-path blend (disabled by default).
        # When enabled=True and |score_quality - score_raw| >= gap_threshold,
        # the final risk contribution becomes a weighted blend of the two
        # paths rather than max(). This is the ONLY risk_engine field that
        # alters risk semantics. Enable only after reviewing trace data
        # from RiskEngine.get_cashflow_trace() and calibrating on real
        # populations. Default is disabled = zero behavior change.
        "cashflow_blend": {
            "enabled": False,
            "gap_threshold": 60.0,
            "high_weight": 0.6,
            "low_weight": 0.4,
        },
        "risk_score_mapping": {
            "method": "linear",
            "max_adjustment": 0.20,
            "min_modifier": 0.80
        }
    },
    "constraints": {
        "_note": "max_score fields are deprecated and NOT used in scoring; only max_stars is active.",
        "debt_critical_threshold": 0.95,
        "debt_critical_max_score": 65,
        "debt_critical_max_stars": 2,
        "profitability_critical_roe": -0.25,
        "profitability_critical_max_score": 60,
        "profitability_critical_max_stars": 2,
        "cashflow_critical_threshold": -0.2,
        "cashflow_critical_max_score": 65,
        "cashflow_critical_max_stars": 2,
        "growth_stability_threshold": 15,
        "growth_quality_critical_max_score": 70,
        "growth_quality_critical_max_stars": 3,
        "growth_stability_severe_threshold": 10,
        "growth_stability_severe_max_score": 75,
        "growth_stability_severe_max_stars": 3,
        "classification_uncertainty_threshold": 0.25,
        "classification_uncertainty_max_score": 70,
        "classification_uncertainty_max_stars": 2
    },
    "recommendation": {
        # ─────────────────────────────────────────────────────────
        # DEPRECATED 2026-10-09 (ISSUE-14, resolved by app33)
        # ─────────────────────────────────────────────────────────
        # This "thresholds" key is NOT on the active decision path.
        # Evidence (app32): _score_to_recommendation_label had 0 calls.
        # The active path uses classification.star_boundaries via
        # RecommendationEngine._score_to_stars -> _stars_to_label.
        # Retained for backward compatibility; do NOT rely on it.
        # ─────────────────────────────────────────────────────────
        "thresholds": {
            "strong_buy": 70, "buy": 60, "hold": 52,
            "hold_cautious": 46, "sell": 40,
            "_deprecated": True,
            "_deprecated_since": "2026-10-09",
            "_deprecated_reason": (
                "ISSUE-14: not on active decision path. "
                "See contract DECISION_TABLE_SCOPE in contract_registry.py."
            ),
        },
        "smart_rules": {
            "cfo_severe_neg": -0.1,
            "cfo_neg": 0.0,
            "cfo_weak": 0.05,
            "payout_critical": 1.0,
            "volume_reliance_critical": 0.10,
            "divergence_threshold": 30,
            "classification_uncertainty_threshold": 0.30,
            "uncertainty_max_stars": 3,
            "cash_quality_thresholds": {"critical": 0.2, "high": 0.4, "weak": 0.6},
            "star_caps": {"critical": 2, "high": 3, "weak": 4},
            "health_threshold": 50,
            "profit_threshold": 50,
            "score_threshold": 40,
            "low_stars_threshold": 2
        }
    },
    "narrative_engine": {
        "enable": True,
        "strong_score_threshold": 65,
        "weak_score_threshold": 45,
        "growth_strong_threshold": 60,
        "growth_weak_threshold": 45,
        "momentum_strong_threshold": 65,
        "momentum_weak_threshold": 40,
        "buy_score_threshold": 68,
        "weak_contribution_threshold": -3.0,
        "strong_contribution_threshold": 0.5,
        "low_score_threshold": 40,
        "warning_score_threshold": 50,
        "cautious_score_threshold": 60,
        "growth_consistency_low_threshold": 0.35,
        "excellent_threshold": 80,
        "strong_threshold": 70,
        "good_threshold": 60,
        "average_threshold": 50,
        "weak_threshold": 40,
        "conviction_strong_threshold": 65,
        "watchlist_low_score_threshold": 50,
        "metric_direction": {
            "roe": 1, "roa": 1, "margin_composite": 1, "cash_flow_quality": 1,
            "icr": 1, "debt_asset": -1, "debt_equity": -1,
            "rev1": 1, "rev3": 1, "rev9": 1,
            "vol": 1, "prod": 1, "quality": 1,
            "pe": -1, "pb": -1, "ps": -1, "ev_ebit": -1, "p_fcf": -1,
            "momentum_1m": 1, "momentum_3m": 1, "momentum_6m": 1, "momentum_12m": 1
        }
    },
    "data_quality": {
        "composition_weights": {"completeness": 0.35, "consistency": 0.40, "reliability": 0.25},
        "plausibility_checks": {
            "gross_margin_ttm": {"threshold": 0.9, "penalty": 0.05},
            "ttm_operating_margin": {"threshold": 0.8, "penalty": 0.05},
            "net_margin_ttm": {"threshold": 0.8, "penalty": 0.05},
            "revenue_growth_1m": {"threshold": 5.0, "penalty": 0.05},
            "momentum_12m": {"threshold": 10.0, "penalty": 0.05}
        },
        "anomaly_severity_thresholds": {"extreme_ratio": 10.0, "high_ratio": 5.0},
        "anomaly_impact_factors": {"moderate": 0.85, "high": 0.65, "extreme": 0.45},
        "anomaly_reliability_factors": {"moderate": 0.90, "high": 0.75, "extreme": 0.60},
        "outlier_fields": ["revenue_growth_1m", "revenue_growth_3m", "prod_growth_1", "pe"],
        "missing_penalty_factor": 0.6,
        "importance_weights": {
            "interest_coverage_ratio": 5, "debt_to_asset": 5,
            "ttm_operating_margin": 4, "net_margin_ttm": 4,
            "operating_margin_q": 4, "net_margin_q": 4,
            "gross_margin_ttm": 3, "p_fcf_company": 4, "ev_ebit": 4,
            "revenue_growth_1m": 3, "revenue_growth_3m": 4,
            "revenue_growth_5m": 3, "revenue_growth_9m": 4,
            "momentum_1m": 2, "momentum_3m": 3,
            "momentum_6m": 3, "momentum_12m": 4,
            "ps_ratio": 3, "dps": 3,
            "operating_cash_to_revenue": 4
        }
    },
    "data_requirements": {
        "required_fields": ["price", "pe", "eps", "roe", "pb"],
        "industry_required_fields": {},
        "strict_input_mode": True,
        "compatible_input_versions": {"min": 46, "max": CONFIG_VERSION},
        "compatible_major_versions": {"min": 46, "max": CONFIG_VERSION}
    },
    "data_consistency": {
        "relative_threshold": 0.25,
        "absolute_threshold": 0.04,
        "pe_price_eps_threshold": 0.05,
        "roe_pb_eps_threshold": 0.20,
        "semantic_block_threshold": 0.50
    },
    "deduplication_engine": {
        "source_weights": {
            "module": 1.0,
            "interaction": 0.9,
            "policy": 0.8,
            "risk": 0.7,
            "cross_module": 0.6,
            "divergence": 0.5,
            "flag": 0.4,
            "stability": 0.2,
            "unknown": 0.5
        },
        "source_dedup_factors": {
            "module": 1.0,
            "interaction": 0.7,
            "policy": 0.6,
            "risk": 0.5,
            "flag": 0.5,
            "cross_module": 0.7,
            "divergence": 0.8,
            "stability": 0.0,
            "unknown": 0.6
        },
        "source_directness_order": {
            "module": 0,
            "cross_module": 1,
            "interaction": 2,
            "policy": 3,
            "risk": 4,
            "flag": 5,
            "divergence": 6,
            "stability": 7,
            "unknown": 8
        },
        "severity_values": {
            "CRITICAL": 4,
            "HIGH": 3,
            "MAJOR": 2,
            "MINOR": 1,
            "INFO": 0
        },
        "factor_floors": {
            "capital_structure_debt": 0.8,
            "capital_structure_service": 0.7,
            "earnings_quality": 0.6,
            "valuation_risk": 0.5,
            "price_divergence": 0.5,
            "dividend_sustainability": 0.5,
            "growth_quality": 0.4,
            "data_consistency": 0.3,
            "operating_cashflow": 0.5,
            "data_anomaly": 0.3
        },
        "default_floor": 0.5
    },
    "causal_patterns": {
        "patterns": [
            {"name": "roe_leverage_cash_weakness",
             "conditions": {"roe": [">", 0.6], "debt_to_asset": [">", 0.55], "operating_cash_to_revenue": ["<", 0.0]},
             "chain": "ROE بالا ناشی از اهرم مالی + جریان نقد ضعیف ← ریسک پایداری سود", "diagnostic_only": True},
            {"name": "momentum_without_profitability",
             "conditions": {"momentum_12m": [">", 0.8], "roe": ["<", 0.05]},
             "chain": "مومنتوم شدید بدون پشتوانه سودآوری ← احتمال حباب", "diagnostic_only": True},
            {"name": "revenue_without_volume",
             "conditions": {"revenue_growth_1m": [">", 0.3], "sales_vol_growth_1": ["<", 0.0]},
             "chain": "رشد درآمد بدون رشد حجم فروش ← انباشت موجودی / رشد غیرواقعی", "diagnostic_only": True},
            {"name": "pe_trap",
             "conditions": {"pe": ["<", 5], "roe": ["<", 0.05]},
             "chain": "P/E بسیار پایین با سودآوری ضعیف ← تله ارزشی", "diagnostic_only": True},
            {"name": "dividend_without_cash",
             "conditions": {"dps": [">", 0], "eps": [">", 0], "operating_cash_to_revenue": ["<", 0.0], "payout_ratio": [">", 0.8]},
             "chain": "تقسیم سود بالا بدون جریان نقد ← تقسیم سود ناسالم", "diagnostic_only": True}
        ]
    },
    "dynamic_weights": {
        "momentum_growth_gap_threshold": 40, "momentum_reduce_factor": 0.75, "growth_boost_factor": 1.15,
        "roe_real_severe_threshold": -0.15, "profitability_boost_factor": 1.2,
        "financial_health_low_threshold": 40, "financial_health_boost_factor": 1.2
    },
    "evidence_engine": {"min_weight": 0.05, "max_weight": 0.40},
    "correlation_matrix": {},
    "percent_ratio_boundary": 1.0,
    "field_rules": _build_default_field_rules_config(),
    "interaction_engine": {
        "rules": [],
        "harmony_critical_penalty": 12.0,
        "harmony_major_penalty": 6.0,
        "harmony_minor_penalty": 2.0,
        "harmony_positive_bonus": 5.0,
        "harmony_booster_factor": 50.0,
        "harmony_min": 20.0,
        "harmony_max": 100.0,
        "harmony_default": 100.0,
        "harmony_stability_base": 0.8,
        "harmony_stability_factor": 0.2,
        "max_booster_bonus": 0.04,
        "gwp_profit_threshold": 40.0,
        "gwp_growth_threshold": 50.0,
        "gwp_max_penalty": 0.10,
        "gwp_scale": 10.0,
        "roe_gap_epsilon": 0.01,
        "roe_gap_skip_threshold": 0.5,
        "gwp_consistency_reduction_cap": 0.5,
        "gwp_consistency_penalty_scale": 10.0,
        "meta_bull_momentum_multiplier": 1.05,
        "meta_bull_momentum_cap": 1.15,
        "meta_bear_valuation_multiplier": 0.95,
        "risk_impacts": {
            "Low": 0,
            "Medium": -5,
            "High": -15,
            "Critical": -30
        },
        "stability_impact_threshold": 70.0,
        "stability_impact_multiplier": 0.3
    },
    "economic_regime": {
        "normal_max_inflation": 0.20,
        "high_max_inflation": 0.40,
        "very_high_min_inflation": 0.60,
        "market_bull_trend": 0.30,
        "market_bubble_trend": 0.60,
        "market_bear_trend": -0.20,
        "market_breadth_low": 0.30,
        "market_breadth_high": 0.70,
        "fx_stable_max": 0.10,
        "fx_volatile_max": 0.30,
        "weight_profiles": {
            "IRAN_NORMAL": {
                "profitability": 0.25,
                "growth": 0.22,
                "valuation": 0.25,
                "financial_health": 0.23,
                "momentum": 0.05,
            },
            "IRAN_HIGH_INFLATION": {
                "profitability": 0.24,
                "growth": 0.29,
                "valuation": 0.22,
                "financial_health": 0.20,
                "momentum": 0.05,
            },
            "IRAN_VERY_HIGH_INFLATION": {
                "profitability": 0.23,
                "growth": 0.31,
                "valuation": 0.22,
                "financial_health": 0.19,
                "momentum": 0.05,
            },
            "IRAN_BUBBLE": {
                "profitability": 0.18,
                "growth": 0.32,
                "valuation": 0.30,
                "financial_health": 0.15,
                "momentum": 0.05,
            },
            "IRAN_CRISIS": {
                "profitability": 0.23,
                "growth": 0.25,
                "valuation": 0.20,
                "financial_health": 0.27,
                "momentum": 0.05,
            },
        },
        "liquidity_regime": "unknown",
        "market_valuation_regime": "unknown",
        "fx_regime": "unknown",
        "expectation_regime": "unknown",
    },
    "bubble_risk": {
        "momentum_high": 0.60,
        "momentum_extreme": 1.00,
        "momentum_extreme_cap": 80.0,
        "mismatch_growth_weak": 0.10,
        "mismatch_growth_moderate": 0.20,
        "mismatch_growth_strong": 0.30,
        "growth_valuation_mismatch_threshold": 0.50,
        "weights": {
            "valuation_premium": 0.40,
            "momentum_excess": 0.30,
            "growth_valuation_mismatch": 0.30
        },
        "level_thresholds": {"extreme": 75, "high": 55, "elevated": 35},
        "pb_thresholds": {"extreme": 5.0, "high": 3.5, "elevated": 2.5},
        "ps_thresholds": {"extreme": 10.0, "high": 6.0, "elevated": 3.0},
        "ev_ebit_thresholds": {"extreme": 100.0, "high": 50.0, "elevated": 15.0},
        "score_map": {
            "valuation": {"extreme": 100.0, "high": 75.0, "elevated": 50.0, "normal": 25.0},
            "momentum": {"extreme": 100.0, "high": 60.0, "normal": 20.0},
            "mismatch": {
                "pe_high_growth_weak": 100.0,
                "pe_high_growth_moderate": 75.0,
                "pe_very_high_growth_strong": 80.0,
                "default": 25.0
            }
        }
    },
    "pre_priced_growth": {
        "level_thresholds": {"extreme": 75, "high": 55, "elevated": 35},
        "growth_thresholds": {
            "exceptional": 0.50,
            "strong": 0.30,
            "moderate": 0.20,
            "weak": 0.10
        },
        "premium_ratio_thresholds": {
            "extreme": 1.5,
            "high": 1.2,
            "elevated": 1.0
        },
        "score_map": {
            "growth": {
                "exceptional": 100.0,
                "strong": 80.0,
                "moderate": 60.0,
                "weak": 40.0,
                "default": 25.0
            },
            "premium": {
                "extreme": 100.0,
                "high": 75.0,
                "elevated": 50.0,
                "default": 25.0
            }
        },
        "weights": {
            "valuation_premium": 0.60,
            "growth_expectation": 0.40
        }
    },
    "factor_registry": {
        "flag_mapping": {
            'هشدار ناسازگاری داده‌ها': 'data_consistency',
            'ROE اسمی غیرعادی': 'earnings_quality',
            'ROE متکی بر اهرم': 'capital_structure_debt',
            'سودآوری متکی به بدهی بالا': 'capital_structure_debt',
            'بدهی بحرانی': 'capital_structure_debt',
            'بدهی بحرانی (احتمال ورشکستگی)': 'capital_structure_debt',
            'بدهی بالا (هشدار)': 'capital_structure_debt',
            'انباشت موجودی': 'growth_quality',
            'واگرایی: قیمت جلوتر از بنیاد': 'price_divergence',
            'واگرایی شدید: قیمت بسیار جلوتر از بنیاد': 'price_divergence',
            'پیش‌خور (گران + مومنتوم)': 'price_divergence',
            'حباب قیمت (مومنتوم بدون پشتوانه بنیادی)': 'price_divergence',
            'P/FCF بحرانی': 'valuation_risk',
            'P/FCF بحرانی (شرطی)': 'valuation_risk',
            'جریان نقد عملیاتی نامتعارف': 'operating_cashflow',
            'EPS منفی': 'earnings_quality',
            'داده یا شرایط بحرانی': 'earnings_quality',
            'سودآوری واقعی کمی منفی': 'earnings_quality',
            'سودآوری واقعی نسبتاً منفی': 'earnings_quality',
            'سودآوری واقعی به‌شدت منفی': 'earnings_quality',
            'اختلال رشد واقعی (شدت ۱)': 'growth_quality',
            'اختلال رشد واقعی (شدت ۲)': 'growth_quality',
            'اختلال رشد واقعی (شدت ۳)': 'growth_quality',
            'نوسان شدید رشد': 'growth_quality',
            'بازده نقدی جذاب': 'dividend_sustainability',
            'ROE باکیفیت': 'earnings_quality',
            'بنیاد قوی با قیمت نسبتاً پایین': 'valuation_risk',
            'نسبتاً ارزنده': 'valuation_risk',
            'دادهٔ پرت': 'data_anomaly',
            'EV/EBIT غیرعادی': 'valuation_risk',
            'P/E بالا (هشدار)': 'valuation_risk',
            'EPS مثبت با جریان نقد ضعیف': 'operating_cashflow',
            'حاشیه سود بالا اما جریان نقد ضعیف': 'operating_cashflow',
        },
        "interaction_mapping": {
            'growth_without_profit': 'growth_quality',
            'fragile_profitability': 'capital_structure_debt',
            'leveraged_roe': 'capital_structure_debt',
            'high_debt_penalty': 'capital_structure_debt',
            'strong_growth_weak_financials': 'capital_structure_debt',
            'negative_cfo_despite_profit': 'operating_cashflow',
            'value_trap': 'valuation_risk',
            'expensive_momentum': 'price_divergence',
            'high_momentum_low_quality': 'price_divergence',
            'cheap_value_negative_momentum': 'price_divergence',
            'strong_profit_weak_growth': 'growth_quality',
        },
        "risk_mapping": {
            'leverage': 'capital_structure_debt',
            'growth_stability': 'growth_quality',
            'cashflow': 'operating_cashflow',
            'operating_cashflow': 'operating_cashflow',
            'dividend': 'dividend_sustainability',
            'profitability_nominal': 'earnings_quality',
            'profitability_real': 'earnings_quality',
            'inventory_health': 'growth_quality',
            'volume_reliance': 'growth_quality',
        },
        "analyzer_field_mapping": {
            'rev1': 'growth_quality',
            'rev3': 'growth_quality',
            'rev9': 'growth_quality',
            'vol': 'growth_quality',
            'prod': 'growth_quality',
            'quality': 'growth_quality',
            'negative_growth_penalty': 'growth_quality',
            'roe': 'earnings_quality',
            'roa': 'earnings_quality',
            'margin_composite': 'earnings_quality',
            'cash_quality': 'operating_cashflow',
            'pe': 'valuation_risk',
            'pb': 'valuation_risk',
            'ps_ratio': 'valuation_risk',
            'p_fcf_company': 'valuation_risk',
            'valuation_gap': 'valuation_risk',
            'ev_ebit': 'valuation_risk',
            'momentum_1m': 'price_divergence',
            'momentum_3m': 'price_divergence',
            'momentum_6m': 'price_divergence',
            'momentum_12m': 'price_divergence',
            'sustainability_factor': 'price_divergence',
            'debt_asset': 'capital_structure_debt',
            'debt_equity': 'capital_structure_debt',
            'icr': 'capital_structure_debt',
            'cash_flow_quality': 'operating_cashflow',
        },
        "analyzer_severity_threshold": -3.0,
        "dc_medium_threshold": 1,
        "dc_high_threshold": 3
    },
    "economic_reality": {
        "enabled": True,
        "real_roe_method": "fisher",
        "real_growth_period_aware": True,
        "use_normalized_earnings": False,
        "use_sustainable_growth": False,
        "use_expectation_risk": False,
        "cash_backed_profit_threshold": 0.7,
    },
    "pipeline": {
        "growth_recovery": {
            "profit_score_min": 60,
            "health_min": 60,
            "growth_max": 40,
            "bonus": 5,
            "cfo_min": 0.05,
            "val_min": 30,
            "health_low": 55,
            "health_high": 65,
            "max_recovery_ratio": 0.4
        },
        "opportunity_booster": {
            "pe_max": 50,
            "ev_ebit_max": 100,
            "min_cash_conversion": 0.5,
            "conditional_cash_conversion": 0.35,
            "max_debt_pressure": 5.0,
            "min_confidence": 60.0,
            "min_breadth": 60.0,
            "min_data_trust": 70.0,
            "min_growth_consistency": 0.4,
            "missing_policy": "neutral",
            "booster_policy": "diagnostic_only",
            "pe_low": 5.0,
            "pe_low_bonus": 0.05,
            "show_in_waterfall": True,
            "waterfall_reason_when_not_active": "not_active_or_diagnostic_only",
        },
        "gate": {
            "full_threshold": 0.65,
            "conditional_threshold": 0.50,
            "weak_threshold": 0.40,
            "no_verdict_threshold": 0.40
        },
        "confidence_weights": {"mean_score": 0.5, "data_trust": 0.3, "stability": 0.2},
        "stability_std_multiplier": 3.0,
        "stability_mean_divisor": 50.0,
        "stability_coverage_factor": 0.5,
        "breadth": {
            "coverage_threshold": 0.5,
            "above_60": 60,
            "above_50": 50,
            "scores": {
                "all_strong": 100,
                "one_missing": 85,
                "two_missing": 70,
                "three_missing": 55,
                "poor": 40,
                "partial_all_strong": 100,
                "partial_half_strong": 70,
                "partial_poor": 40
            }
        },
        "anomaly_dedup_factor": 0.5,
        "effect_chain_order": [
            "module_scores",
            "policy",
            "interaction",
            "flags",
            "missing_data",
            "risk",
            "dedup",
            "factor_registry",
            "constraint_stars",
            "recommendation"
        ],
        "dedup_apply_order_note": "Dedup is applied AFTER FactorRegistry population. Legacy apply_dedup_results_from_trace hook was removed in J-3; see FactorRegistry.get_audit_report() for reconciliation.",
        "canonical_effect_chain_order": [
            "module_scores",
            "policy",
            "interaction",
            "flags",
            "missing_data",
            "risk",
            "growth_recovery",
            "opportunity_booster",
            "constraint",
            "finalize",
            "canonical_gate",
            "recommendation",
        ],
    },
    "confidence_manager": {
        "stability_factor_min": 0.65,  # APP54: lowered from 0.75 for linear interpolation
        "data_trust_weights": {
            "overall": 0.6,
            "coverage": 0.25,
            "reliability": 0.15
        },
        "risk_penalty_map": {
            "low": 0,
            "medium": 5,
            "high": 12,
            "critical": 20
        },
        "consistency_stability_cap": 70.0,
        "star_thresholds": {"five": 70, "four": 50, "three": 45, "two": 40, "one": 30},
        "module_dispersion_max_penalty": 15.0,
        "module_dispersion_spread_divisor": 25.0,
        "module_dispersion_avg_baseline": 60.0,
        "module_dispersion_avg_scale": 20.0,
        "classification_bonus_center": 0.7,
        "classification_bonus_scale": 0.2,
        "data_trust_center": 70.0,
        "data_trust_scale": 20.0,
        "data_trust_default_missing": 50.0,
        "default_overall": 0.5,
        "default_coverage": 0.5,
        "default_reliability": 0.5,
        "data_risk_penalty_enabled": True,
        "data_risk_penalty_map": {
            "moderate": 0.03,
            "high": 0.08,
            "critical": 0.15
        },
        "consistency_warning_penalty": 0.05,
        "consistency_warning_penalty_max": 0.10,
        "data_risk_thresholds": {
            "critical": 30,
            "high": 20,
            "moderate": 10
        },
        "data_risk_warning_penalty": 10.0,
    },
    "internal_validator": {
        "min_score": 0.0,
        "max_score": 100.0,
        "pipeline_tolerance": 0.15,
        "step_tolerance": 0.01,
        "min_narrative_length": 50,
        "coverage_warning_threshold": 0.5,
        "recommendation_score_high": 70,
        "recommendation_score_low": 30,
        "membership_sum_tolerance": 0.05,
        "strict_best_label": True,
        "canonical_tolerance": 1e-4
    },
    "data_validator": {
        "weights": {
            "completeness": 0.35,
            "freshness": 0.25,
            "consistency": 0.15,
            "outlier": 0.15,
            "format": 0.10
        },
        "critical_fields": ["price", "eps", "roe", "debt_to_asset", "revenue_growth_9m"],
        "high_importance_fields": [
            "pe", "pb", "ps_ratio", "ev_ebit", "p_fcf_company",
            "interest_coverage_ratio", "operating_cash_to_revenue"
        ],
        "modules": ["profitability", "growth", "valuation", "financial_health", "momentum"],
        "outlier_penalty_per_unit": 5,
        "max_outlier_penalty": 100,
        "format_penalty_per_issue": 8,
        "module_confidence_completeness_weight": 0.7,
        "module_confidence_quality_weight": 0.3,
        "enable_business_risk_score": False,
        "business_risk_max_penalty": 100.0,
        "rule_root_cause_map": {
            "net_margin_gt_operating": "data_anomaly",
            "pe_negative_high_growth": "data_anomaly",
            "high_roe_low_roa": "capital_structure_debt",
            "dps_gt_eps": "dividend_sustainability",
            "high_growth_no_volume": "growth_quality",
            "eps_positive_cfo_weak": "operating_cashflow",
            "high_roe_high_debt": "capital_structure_debt",
            "debt_critical": "capital_structure_debt",
            "momentum_high_fundamentals_weak": "valuation_risk",
            "pe_low_profitability_low": "valuation_risk",
            "high_margin_low_cash": "operating_cashflow",
            "payout_high_fcf_negative": "dividend_sustainability",
            "growth_revenue_mismatch": "growth_quality"
        },
        "consistency_thresholds": {
            "enable_net_margin_gt_operating": True,
            "margin_diff_threshold": 0.1,
            "enable_pe_negative_high_growth": True,
            "growth_threshold_pe_neg": 0.3,
            "enable_high_roe_low_roa": True,
            "roe_high": 1.0,
            "roa_low": 0.02,
            "enable_dps_gt_eps": True,
            "dps_eps_ratio": 1.2,
            "enable_high_growth_no_volume": True,
            "rev_growth_high": 0.2,
            "vol_growth_low": 0.05,
            "enable_eps_positive_cfo_weak": True,
            "cfo_revenue_weak": 0.05,
            "enable_high_roe_high_debt": True,
            "roe_for_debt": 0.4,
            "debt_high": 0.55,
            "debt_dynamic_factor": 20.0,
            "enable_debt_critical": True,
            "debt_critical_threshold": 1.0,
            "enable_momentum_high_fundamentals_weak": True,
            "momentum_high": 0.8,
            "roe_low": 0.1,
            "enable_pe_low_profitability_low": True,
            "pe_very_low": 5,
            "roe_low_pe": 0.05,
            "enable_high_margin_low_cash": True,
            "op_margin_high": 0.2,
            "cfo_low": 0.1,
            "enable_payout_high_fcf_negative": True,
            "payout_high": 0.8,
            "enable_growth_revenue_mismatch": True,
            "rev_growth_3m_high": 0.3,
            "vol_growth_3m_low": 0.0
        }
    },
    "summary": {
        "strength_thresholds": {
            "roe_high_with_low_debt": 0.3,
            "debt_low_for_roe": 0.5,
            "roe_good": 0.2,
            "roa_high": 0.15,
            "cfo_strong": 0.15,
            "net_margin_high": 0.25,
            "debt_low": 0.3,
            "growth_high": 65,
            "valuation_high": 70
        }
    },
    "analysis_summary": {
        "state_classification": {
            "score_up_threshold": 2.0,
            "score_down_threshold": -2.0,
            "recent_window": 3,
            "peak_detection_min_distance": 3.0,
        },
        "improvement_quality": {
            "magnitude": {
                "high": 5.0,
                "moderate": 2.0,
                "low": 0.5,
            },
            "breadth": {
                "high": 0.8,
                "moderate": 0.5,
            },
            "persistence_min_periods": 2,
            "fundamental_support_min_real": 0.0,
        },
        "inflection_detection": {
            "surge_std_multiplier": 2.0,
            "collapse_std_multiplier": -2.0,
        },
        "reversal_detection": {
            "post_peak_drop_min": 3.0,
            "post_trough_rise_min": 3.0,
        },
    },
    "disabled_module_policy": "renormalize_remaining_weights",
    "missing_required_field_policy": "fail_fast",
    "data_risk_blocking_policy": "diagnostic_only",
    # app_F01 (2026-11-08): Price Integrity Trust Model config.
    # Zero behavior change — no module reads this yet.
    # Patch E will consume these thresholds.
    # See ADR-026.
    "price_integrity": {
        "schema_version": "price_integrity/v1",
        "suspect_threshold": 0.50,
        "extreme_threshold": 1.00,
        "isolation_ratio_threshold": 3.0,
        "min_transitions_for_median": 3,
        "verified_exempt_from_fresh_jump": False,
        "_note": (
            "app_F01: config-driven thresholds. Replaces hardcoded "
            "_jump_threshold_11=0.9 in gui_core. The False value of "
            "verified_exempt_from_fresh_jump fixes bug where VERIFIED "
            "symbols skipped fresh-jump check. See ADR-026."
        ),
    },
    "real_adjust_transform_contract": {
        "formula": "real = (1 + nominal) / (1 + period_inflation) - 1; transformed = sign(real) * log1p(abs(real))",
        "applies_to": ["growth_fields", "momentum_fields"],
        "note": "nominal به‌صورت ratio وارد می‌شود؛ period_inflation بر اساس دوره محاسبه می‌شود."
    }
}

# -------------------------------------------------------------------
#  ✅ F‑20: ConfigManager با Fallback Observability
# -------------------------------------------------------------------
class ConfigManager:
    _instance = None
    _lock = threading.Lock()

    def __init__(self, config_dict: Optional[Dict] = None, auto_migrate: bool = True):
        raw = copy.deepcopy(config_dict) if config_dict else copy.deepcopy(DEFAULT_CONFIG)
        if auto_migrate:
            raw = self._migrate_config(raw)
        self.config = raw
        self._validate_weights()
        self._validate_config()
        self._validate_config_version()
        self.runtime_collector = None
        # ✅ F‑20: لیست Fallbackهای ثبت‌شده در سطح ConfigManager
        self._fallbacks: List[FallbackContract] = []

    @classmethod
    def get_instance(cls, config_dict=None, auto_migrate=True, force_reload=False):
        with cls._lock:
            if cls._instance is None or force_reload:
                cls._instance = cls(config_dict, auto_migrate)
        return cls._instance

    @classmethod
    def reset(cls):
        with cls._lock:
            cls._instance = None

    # ✅ F‑20: Setter برای runtime_collector
    def set_runtime_collector(self, collector) -> None:
        """✅ F‑20: Setter برای runtime_collector برای ثبت fallbackها."""
        self.runtime_collector = collector

    # ✅ F‑20: Getter برای fallbacks
    def get_fallbacks(self) -> List[FallbackContract]:
        """✅ F‑20: بازگرداندن لیست fallbackهای ثبت‌شده."""
        return list(self._fallbacks)

    def _record_fallback(self, fallback: FallbackContract) -> None:
        """✅ F‑20: ثبت fallback در لیست داخلی و runtime_collector."""
        self._fallbacks.append(fallback)
        if self.runtime_collector is not None:
            try:
                record_fallback(self.runtime_collector, fallback)
            except Exception as e:
                logging.warning(f"F‑20: failed to record fallback to runtime_collector: {e}")

    @property
    def version(self) -> int:
        return self.config.get("config_version", 0)

    def _validate_config_version(self):
        if self.version != CONFIG_VERSION:
            raise ConfigMigrationError(f"Config version {self.version} is not latest {CONFIG_VERSION}. Migration required.")

    def _migrate_config(self, config: Dict) -> Dict:
        version = config.get("config_version", 0)
        if version == 49:
            config = self._migrate_v49_to_v50(config)
            version = 50
        if version == 50:
            config = self._migrate_v50_to_v51(config)
            version = 51
        if version == 51:
            config = self._migrate_v51_to_v52(config)
            version = 52
        if version == 52:
            config = self._migrate_v52_to_v53(config)
            version = 53
        if version == 53:
            config = self._migrate_v53_to_v54(config)
            version = 54
        return config

    def _migrate_v49_to_v50(self, config: Dict) -> Dict:
        config["config_version"] = 50
        return config

    def _migrate_v50_to_v51(self, config: Dict) -> Dict:
        config["config_version"] = 51
        return config

    def _migrate_v51_to_v52(self, config: Dict) -> Dict:
        config["config_version"] = 52
        all_sections = [
            "analyzers", "valuation", "profitability", "growth", "financial_health",
            "momentum", "breadth", "orchestrator", "classification", "confidence",
            "causal_patterns", "flags", "derived_metrics", "policy_engine", "risk_engine",
            "constraints", "recommendation", "field_rules", "interaction_engine",
            "economic_regime", "economic_reality", "pipeline", "confidence_manager",
            "internal_validator", "bubble_risk", "data_validator", "summary",
            "deduplication_engine", "pre_priced_growth", "factor_registry", "narrative_engine",
            "data_quality", "data_requirements", "data_consistency", "dynamic_weights",
            "evidence_engine", "score_engine", "weights", "calibration", "inflation",
        ]
        for section in all_sections:
            if section in DEFAULT_CONFIG and isinstance(DEFAULT_CONFIG[section], dict):
                config.setdefault(section, {})
                if isinstance(DEFAULT_CONFIG[section], dict):
                    for k, v in DEFAULT_CONFIG[section].items():
                        if k not in config[section]:
                            config[section][k] = copy.deepcopy(v)
        return config

    def _migrate_v52_to_v53(self, config: Dict) -> Dict:
        """Migrate v52 → v53: ICR calibration (P1) + Growth steepness (P3).

        P2 (real ROE) was rejected by semantic gate and is NOT included.
        This migration bumps config_version and backfills any missing keys
        from DEFAULT_CONFIG (v53). It is idempotent.
        """
        config["config_version"] = 53
        all_sections = [
            "analyzers", "valuation", "profitability", "growth", "financial_health",
            "momentum", "breadth", "orchestrator", "classification", "confidence",
            "causal_patterns", "flags", "derived_metrics", "policy_engine", "risk_engine",
            "constraints", "recommendation", "field_rules", "interaction_engine",
            "economic_regime", "economic_reality", "pipeline", "confidence_manager",
            "internal_validator", "bubble_risk", "data_validator", "summary",
            "deduplication_engine", "pre_priced_growth", "factor_registry", "narrative_engine",
            "data_quality", "data_requirements", "data_consistency", "dynamic_weights",
            "evidence_engine", "score_engine", "weights", "calibration", "inflation",
        ]
        for section in all_sections:
            if section in DEFAULT_CONFIG and isinstance(DEFAULT_CONFIG[section], dict):
                config.setdefault(section, {})
                if isinstance(DEFAULT_CONFIG[section], dict):
                    for k, v in DEFAULT_CONFIG[section].items():
                        if k not in config[section]:
                            config[section][k] = copy.deepcopy(v)
        return config

    def _migrate_v53_to_v54(self, config: Dict) -> Dict:
        """Phase 3.1 migration: threshold redefinition per DECISION_v2."""
        config["config_version"] = 54
        all_sections = [
            "analyzers", "valuation", "profitability", "growth", "financial_health",
            "momentum", "breadth", "orchestrator", "classification", "confidence",
            "causal_patterns", "flags", "derived_metrics", "policy_engine", "risk_engine",
            "constraints", "recommendation", "field_rules", "interaction_engine",
            "economic_regime", "economic_reality", "pipeline", "confidence_manager",
            "internal_validator", "bubble_risk", "data_validator", "summary",
            "deduplication_engine", "pre_priced_growth", "factor_registry", "narrative_engine",
            "data_quality", "data_requirements", "data_consistency", "dynamic_weights",
            "evidence_engine", "score_engine", "weights", "calibration", "inflation",
        ]
        for section in all_sections:
            if section in DEFAULT_CONFIG and isinstance(DEFAULT_CONFIG[section], dict):
                config.setdefault(section, {})
                if isinstance(DEFAULT_CONFIG[section], dict):
                    for k, v in DEFAULT_CONFIG[section].items():
                        if k not in config[section]:
                            config[section][k] = copy.deepcopy(v)
        return config

    def _validate_weights(self):
        known_weight_sections = {
            'base_weights', 'valuation_original_weights', 'growth_original_weights',
            'financial_health_original_weights', 'momentum_original_weights'
        }
        for section, weights in self.config.get('weights', {}).items():
            if section in known_weight_sections and isinstance(weights, dict):
                s = sum(weights.values())
                if abs(s - 1.0) > 0.01:
                    raise ConfigValidationError(f"Weights in '{section}' sum to {s}, expected 1.0")
        risk_weights = self.config.get('risk_engine', {}).get('weights', {})
        if risk_weights:
            s = sum(risk_weights.values())
            if s <= 0:
                raise ConfigValidationError("Risk engine weights sum to 0 or negative.")
            if abs(s - 1.0) > 0.01:
                raise ConfigValidationError(f"Risk engine weights sum to {s:.4f}, must be 1.0.")

    def _validate_config(self):
        checks = [
            ("calibration.pe_midpoint_base", 0, 50),
            ("valuation.pe_midpoint_base", 0, 50),
            ("valuation.pe_low_trap", 0, 10),
            ("valuation.pe_high_warning", 10, 50),
            ("valuation.pe_extreme", 20, 100),
            ("valuation.pe_missing_default", 5, 30),
            ("valuation.pb_default", 0, 30),
            ("valuation.ev_default", 0, 30),
            ("valuation.safe_roe_floor", 0.001, 0.1),
            ("profitability.roe_real_midpoint", -0.5, 1.0),
            ("profitability.roe_default", 0, 30),
            ("financial_health.debt_asset_midpoint", 0, 1.0),
            ("financial_health.icr_midpoint", 0.1, 10),
            ("growth.smoothed_growth_weights", None, None),
            ("recommendation.thresholds.strong_buy", 60, 100),
            ("recommendation.thresholds.buy", 50, 95),
        ]
        for path, min_val, max_val in checks:
            keys = path.split(".")
            value = self.config
            try:
                for k in keys:
                    value = value[k]
                if isinstance(value, list):
                    continue
                if min_val is not None and value < min_val:
                    raise ConfigValidationError(f"{path} = {value} < {min_val}")
                if max_val is not None and value > max_val:
                    raise ConfigValidationError(f"{path} = {value} > {max_val}")
            except KeyError:
                raise ConfigValidationError(f"Missing required config key: {path}")

        for path in ["valuation.pe_abs_steepness", "profitability.margin_operating_steepness"]:
            keys = path.split(".")
            value = self.config
            try:
                for k in keys:
                    value = value[k]
                if value == 0:
                    logging.warning(f"Config steepness {path} is 0, sigmoid will be flat.")
            except KeyError:
                raise ConfigValidationError(f"Missing config key: {path}")

        # F0-3: cross-section invariants (gate ordering, weight sums)
        self._validate_structural_invariants()
        # Phase 13 app83: product_layer validation
        self._validate_product_layer()
        # Phase 13 app84: decision_engine validation
        self._validate_decision_engine()
        # R-3: warn if canonical_gate strict policy has no penalty
        self._validate_canonical_gate_effectiveness()

    def _validate_canonical_gate_effectiveness(self) -> None:
        """R-3: surface ineffective canonical_gate configuration.

        If strict_blocked_policy=True but blocked_penalty_enabled=False,
        blocked fields produce only a log warning. That may be intended,
        but is easy to misread as 'strict enforcement'.
        """
        try:
            cg = self.get('pipeline', 'canonical_gate', default={}) or {}
            strict = cg.get('strict_blocked_policy', True)
            penalty = cg.get('blocked_penalty_enabled', False)
            if strict and not penalty:
                # app_fix_10b (4.3-C): default config is INTENTIONAL;
                # log at INFO, not WARNING (removes every-run noise).
                logging.getLogger(__name__).info(
                    "R-3: canonical_gate has strict_blocked_policy=True "
                    "but blocked_penalty_enabled=False. Blocked fields "
                    "will only produce log warnings, not score penalties."
                )
        except Exception:
            # never fail config load due to this diagnostic
            pass

    def _validate_product_layer(self) -> None:
        """Phase 13 app83: validate product_layer config section."""
        pl = self.get("product_layer", default=None)
        if not isinstance(pl, dict):
            raise ConfigValidationError("product_layer must be a dict")
        valid_combo = {"industry_replaces", "weighted_blend", "multiplicative"}
        c = pl.get("industry_regime_combination")
        if c not in valid_combo:
            raise ConfigValidationError(
                f"product_layer.industry_regime_combination must be one of "
                f"{sorted(valid_combo)}, got {c!r}"
            )
        if not isinstance(pl.get("freeze_industry_weights"), bool):
            raise ConfigValidationError(
                "product_layer.freeze_industry_weights must be bool"
            )
        ws = pl.get("analysis_window_size")
        if not isinstance(ws, int) or ws < 1 or ws > 100:
            raise ConfigValidationError(
                f"product_layer.analysis_window_size must be int in [1,100], got {ws!r}"
            )
        pol = pl.get("default_combination_policy")
        if pol not in {"strict", "lenient"}:
            raise ConfigValidationError(
                f"product_layer.default_combination_policy must be "
                f"'strict' or 'lenient', got {pol!r}"
            )

    def _validate_decision_engine(self) -> None:
        """Phase 13 app84: validate decision_engine config section."""
        de = self.get("decision_engine", default=None)
        if not isinstance(de, dict):
            raise ConfigValidationError("decision_engine must be a dict")
        if not isinstance(de.get("enable"), bool):
            raise ConfigValidationError("decision_engine.enable must be bool")
        rules = de.get("rules")
        if not isinstance(rules, list) or not rules:
            raise ConfigValidationError("decision_engine.rules must be non-empty list")
        valid_states = {"BUY_CANDIDATE", "HOLD", "WATCH", "DETERIORATING",
                        "REDUCE", "EXIT", "UNKNOWN"}
        seen_ids = set()
        priorities = []
        for i, r in enumerate(rules):
            if not isinstance(r, dict):
                raise ConfigValidationError(f"decision_engine.rules[{i}] must be dict")
            rid = r.get("id")
            if not isinstance(rid, str) or not rid.strip():
                raise ConfigValidationError(f"decision_engine.rules[{i}].id required")
            if rid in seen_ids:
                raise ConfigValidationError(f"decision_engine.rules duplicate id: {rid!r}")
            seen_ids.add(rid)
            st = r.get("state")
            if st not in valid_states:
                raise ConfigValidationError(
                    f"decision_engine.rules[{i}].state invalid: {st!r}"
                )
            pr = r.get("priority")
            if not isinstance(pr, int) or pr < 0:
                raise ConfigValidationError(
                    f"decision_engine.rules[{i}].priority must be non-negative int"
                )
            priorities.append(pr)
        if len(set(priorities)) != len(priorities):
            # duplicate priorities allowed but warn (not fail)
            pass
        hz = de.get("hysteresis", {})
        if not isinstance(hz, dict):
            raise ConfigValidationError("decision_engine.hysteresis must be dict")
        if not isinstance(hz.get("enable"), bool):
            raise ConfigValidationError("decision_engine.hysteresis.enable must be bool")
        cp = hz.get("confirmation_periods")
        if not isinstance(cp, int) or cp < 0 or cp > 10:
            raise ConfigValidationError(
                f"decision_engine.hysteresis.confirmation_periods "
                f"must be int in [0,10], got {cp!r}"
            )

    def _validate_structural_invariants(self) -> None:
        """F0-3: cross-section config invariants (gate ordering, weight sums)."""
        # Gate thresholds ordering: WEAK < CONDITIONAL < FULL
        full = self.get("pipeline", "gate", "full_threshold", default=None)
        cond = self.get("pipeline", "gate", "conditional_threshold", default=None)
        weak = self.get("pipeline", "gate", "weak_threshold", default=None)
        if full is not None and cond is not None and weak is not None:
            if not (float(weak) < float(cond) < float(full)):
                raise ConfigValidationError(
                    f"F0-3: gate thresholds out of order: "
                    f"weak={weak}, conditional={cond}, full={full} "
                    f"(expected weak < conditional < full)"
                )
        # Weight sections must sum to 1.0
        weight_paths = [
            ("weights", "base_weights"),
            ("weights", "valuation_original_weights"),
            ("weights", "growth_original_weights"),
            ("weights", "financial_health_original_weights"),
            ("weights", "momentum_original_weights"),
            ("risk_engine", "weights"),
        ]
        for path in weight_paths:
            w = self.get(*path, default=None)
            if not isinstance(w, dict):
                continue
            total = sum(
                float(v) for k, v in w.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            )
            if abs(total - 1.0) > 0.01:
                raise ConfigValidationError(
                    f"F0-3: {'/'.join(path)} sum={total:.4f} (expected 1.0)"
                )
        # economic_regime.weight_profiles.* each must sum to 1.0
        wp = self.get("economic_regime", "weight_profiles", default=None)
        if isinstance(wp, dict):
            for name, weights in wp.items():
                if not isinstance(weights, dict):
                    continue
                total = sum(
                    float(v) for k, v in weights.items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)
                )
                if abs(total - 1.0) > 0.01:
                    raise ConfigValidationError(
                        f"F0-3: weight_profile '{name}' sum={total:.4f} (expected 1.0)"
                    )

    def get(self, *keys, default=None):
        try:
            value = self.config
            for key in keys:
                value = value[key]
            return value
        except (KeyError, TypeError, IndexError):
            return default

    def get_overall_quality_factor(self, quality_report: dict) -> float:
        return quality_report.get('overall_quality', 0.8)

    def check_version_compatibility(self, data_version: str) -> bool:
        try:
            ver_str = data_version.replace('FIS v', '').strip()
            data_major = int(float(ver_str))
            ver_range = self.get('data_requirements', 'compatible_input_versions', default=None)
            if ver_range is None:
                ver_range = self.get('data_requirements', 'compatible_major_versions', default={"min": self.version, "max": self.version})
            min_ver = ver_range.get("min", self.version)
            max_ver = ver_range.get("max", self.version)
            # PATCH-DEFECT-3.5: current config version is always
            # compatible with itself, regardless of the declared
            # range. Prevents silent rejection of the system's own
            # config in preflight.
            if data_major == self.version:
                return True
            return min_ver <= data_major <= max_ver
        except (ValueError, AttributeError):
            return False

    def get_field_importance_keys(self) -> List[str]:
        imp = self.get('data_quality', 'importance_weights', default={})
        return list(imp.keys())

    def get_field_importance(self, field_name: str) -> float:
        imp = self.get('data_quality', 'importance_weights', default={})
        return imp.get(field_name, 1.0)

    def get_canonical_inflation(self) -> float:
        import os
        env_inflation = os.environ.get('FIS_CANONICAL_INFLATION')
        config_inflation = float(self.get('inflation', 'annual', default=0.40))
        if env_inflation is not None:
            env_val = float(env_inflation)
            if abs(env_val - config_inflation) > 1e-9:
                raise ConfigValidationError(
                    f"Canonical inflation mismatch: Config={config_inflation}, Environment={env_val}"
                )
        return config_inflation

    def get_annual_inflation(self, override: Optional[float] = None) -> float:
        """
        ✅ F‑20: نسخه بهبودیافته — Fallback در _fallbacks هم ثبت می‌شود.
        """
        if override is not None:
            return float(override)
        try:
            value = self.config['inflation']['annual']
            return float(value)
        except (KeyError, TypeError):
            fb = create_fallback(
                fallback_id="CONFIG_ANNUAL_INFLATION_DEFAULT",
                reason="missing_config_key",
                source="core_base.ConfigManager.get_annual_inflation",
                default_value=0.40,
                reliability_penalty=0.0,
                numeric_effect=None
            )
            # ✅ F‑20: استفاده از _record_fallback (که هم به self._fallbacks و هم به runtime_collector اضافه می‌کند)
            self._record_fallback(fb)
            return fb.default_value

    def get_inflation_regime(self, annual_inflation: Optional[float] = None) -> str:
        if annual_inflation is None:
            annual_inflation = self.get_annual_inflation()
        normal_max = self.get('economic_regime', 'normal_max_inflation', default=0.20)
        high_max = self.get('economic_regime', 'high_max_inflation', default=0.40)
        very_high_min = self.get('economic_regime', 'very_high_min_inflation', default=0.60)
        if annual_inflation <= normal_max:
            return "NORMAL"
        elif annual_inflation <= high_max:
            return "HIGH_INFLATION"
        elif annual_inflation >= very_high_min:
            return "VERY_HIGH_INFLATION"
        else:
            return "HIGH_INFLATION"


# -------------------------------------------------------------------
#  ✅ F‑20: SmartDataManager با Fallback Observability
# -------------------------------------------------------------------
class SmartDataManager:
    """
    Normalizes and cleans raw stock data before analyzers run.

    ⚠️ PATCH-36a (ARCH-018) — SRP TECHNICAL DEBT:
    This class currently carries 15+ responsibilities. Per Single
    Responsibility Principle, it should be split into:

      [SRP-1]  Field validation & contract enforcement
      [SRP-2]  Unit conversion (percent → ratio)
      [SRP-3]  Anomaly detection
      [SRP-4]  Outlier detection
      [SRP-5]  Clipping & bounds enforcement
      [SRP-6]  Scoring-input construction (log/real-adjust)
      [SRP-7]  Derived field computation (payout, debt_to_equity, ...)
      [SRP-8]  Consistency checks (PE/ROE/PB relationships)
      [SRP-9]  Financial plausibility checks
      [SRP-10] Eligibility enforcement (clear blocked fields)
      [SRP-11] Data-quality report generation
      [SRP-12] Fallback registration & audit
      [SRP-13] Reliability computation
      [SRP-14] Coverage computation
      [SRP-15] Lineage tracking

    Refactor is scheduled for a future phase. Current API must
    remain stable — 10+ modules depend on this class.

    See AUDIT_REPORT.md for the full refactor plan.
    """
    UNIVERSE_POSITIVE_FIELDS = ['price']
    INVALID_SYMBOLS = {'nan', 'null', 'none', '', 'undefined', 'na'}

    def __init__(
        self,
        config: Optional[ConfigManager] = None,
        field_rules: Optional[Dict] = None,
        annual_inflation: Optional[float] = None,
        runtime_collector=None,
    ):
        self.config = config if config else ConfigManager.get_instance()
        if field_rules is None:
            from field_rules import get_field_rules
            self.field_rules = get_field_rules(self.config)
        else:
            self.field_rules = field_rules

        self.runtime_collector = runtime_collector
        self.strict_mode = self.config.get('data_requirements', 'strict_input_mode', default=True)
        self.input_schema = self.config.get('input_schema_version', default='ratio_input')
        self.use_coverage_reliability = self.config.get('analyzers', 'use_coverage_reliability', default=True)
        self.exclude_moderate_anomalies = self.config.get('analyzers', 'exclude_moderate_anomalies', default=True)

        self.annual_inflation = self.config.get_annual_inflation(annual_inflation)
        self.monthly_inflation = (1 + self.annual_inflation) ** (1 / 12) - 1
        self.INFLATION_PERIOD_MONTHS = {
            'revenue_growth_1m': 1,
            'revenue_growth_3m': 3,
            'revenue_growth_5m': 5,
            'revenue_growth_9m': 9,
            'momentum_1m': 1,
            'momentum_3m': 3,
            'momentum_6m': 6,
            'momentum_12m': 12,
        }

        self._load_required_fields()
        self.anomaly_impact_factors = self.config.get('data_quality', 'anomaly_impact_factors', default={
            'moderate': 0.85, 'high': 0.65, 'extreme': 0.45
        })
        self.anomaly_reliability_factors = self.config.get('data_quality', 'anomaly_reliability_factors', default={
            'moderate': 0.90, 'high': 0.75, 'extreme': 0.60
        })
        self._fallbacks: List[FallbackContract] = []

    def _load_required_fields(self):
        base_required = self.config.get('data_requirements', 'required_fields', default=['price', 'pe', 'eps', 'roe', 'pb'])
        self.REQUIRED_FIELDS = base_required
        self.INDUSTRY_REQUIRED = self.config.get('data_requirements', 'industry_required_fields', default={})

    DEFAULT_PE_INDUSTRY = 5.5
    OPTIONAL_FIELDS = [
        'pe_industry', 'dps', 'gross_margin_ttm', 'ttm_operating_margin',
        'net_margin_ttm', 'operating_margin_q', 'net_margin_q', 'p_fcf_company', 'ev_ebit',
        'debt_to_asset', 'debt_to_equity', 'interest_coverage_ratio',
        'revenue_growth_1m', 'revenue_growth_3m', 'revenue_growth_5m', 'revenue_growth_9m',
        'momentum_1m', 'momentum_3m', 'momentum_6m', 'momentum_12m',
        'ps_ratio', 'roa',
        'prod_growth_1', 'prod_growth_2', 'prod_growth_3', 'prod_growth_4', 'prod_growth_5',
        'sales_vol_growth_1', 'sales_vol_growth_2', 'sales_vol_growth_3', 'sales_vol_growth_4', 'sales_vol_growth_5',
        'rev_growth_1', 'rev_growth_2', 'rev_growth_3', 'rev_growth_4', 'rev_growth_5',
        'revenue_quarterly',
        'operating_cash_flow',
    ]

    # ✅ F‑20: Getter برای fallbacks
    def get_fallbacks(self) -> List[FallbackContract]:
        """✅ F‑20: بازگرداندن لیست fallbackهای ثبت‌شده در SmartDataManager."""
        return list(self._fallbacks)

    @property
    def fallbacks(self) -> List[FallbackContract]:
        """FIX-01 (audit-2026-09-30): public property alias.

        Provides a stable interface for callers that do
        getattr(sm, 'fallbacks') rather than sm.get_fallbacks().
        Both return the same content (a defensive copy).
        """
        return list(self._fallbacks)

    def _add_fallback_to_audit(self, fallback: FallbackContract) -> None:
        """✅ F‑20: افزودن fallback به لیست داخلی."""
        self._fallbacks.append(fallback)

    def validate_and_clean(self, raw: RawStockData) -> NormalizedStockData:
        sym = str(raw.symbol).strip().lower() if raw.symbol else ''
        if sym in self.INVALID_SYMBOLS:
            raise DataContractViolationError([f"symbol cannot be '{raw.symbol}'"])

        cleaned = NormalizedStockData(symbol=raw.symbol)
        _field_period_identity = getattr(raw, "field_period_identity", {})
        cleaned.field_period_identity = copy.deepcopy(_field_period_identity) if isinstance(_field_period_identity, dict) else {}
        # Preserve the canonical M label for the data-sufficiency and
        # period-alignment gates. Display labels and timestamps are metadata,
        # not substitutes for period_key.
        cleaned.period_key = getattr(raw, "period_key", None)
        cleaned.period_label = getattr(raw, "period_label", None)
        cleaned.period_identity = {
            "period_key": cleaned.period_key,
            "period_label": cleaned.period_label,
            "analysis_date": getattr(raw, "analysis_date", None),
            "last_update": getattr(raw, "last_update", None),
            "status": (
                "PRESENT_PARTIAL" if cleaned.period_key is not None
                else "PRESENT_PARTIAL" if (
                    cleaned.period_label is not None
                    or getattr(raw, "analysis_date", None) is not None
                    or getattr(raw, "last_update", None) is not None
                ) else "ABSENT"
            ),
        }
        cleaned._lineage = {}
        cleaned._roe_consistency_audit = {
            "status": "NOT_EVALUATED",
            "reason_code": "ROE_INPUTS_INCOMPLETE",
            "reported_roe": None,
            "implied_roe_from_eps_pb_price": None,
            "relative_difference": None,
            "absolute_difference": None,
            "relative_threshold": None,
            "absolute_threshold": None,
            "formula": "EPS / (PRICE / PB)",
            "scoring_policy_changed": False,
        }
        if raw.last_update is not None:
            cleaned.last_update = raw.last_update
            cleaned._last_update = raw.last_update

        self._validate_required(raw, cleaned)
        self._check_universe_assumptions(cleaned)
        self._normalize_units(cleaned, raw)
        self._check_anomalies(cleaned)
        self._detect_outliers(cleaned)
        self._clip_fields(cleaned)
        self._build_scoring_inputs(cleaned)
        self._derive_fields(cleaned)
        self._check_consistency(cleaned)
        self._apply_roa_conflict_policy(cleaned)
        if self.strict_mode:
            self._validate_data_contract(cleaned)
        self._financial_checks(cleaned)
        self._clear_ineligible_fields(cleaned)
        self._check_no_invalid_fields_in_output(cleaned)
        self._validate_eligibility_consistency(cleaned)
        cleaned._quality_report = self.data_quality_report(cleaned)

        cleaned._fallbacks = self._fallbacks.copy()
        return cleaned

    def _check_universe_assumptions(self, cleaned: NormalizedStockData):
        violations = []
        for field in self.UNIVERSE_POSITIVE_FIELDS:
            val = getattr(cleaned, field, None)
            if val is not None and val <= 0:
                violations.append(f"{field} = {val} (must be > 0 according to universe assumptions)")
        if violations:
            raise DataContractViolationError(violations)

    def _validate_data_contract(self, cleaned: NormalizedStockData):
        violations = []
        for field_name, rule in self.field_rules.items():
            val = getattr(cleaned, field_name, None)
            if val is None:
                continue
            lineage = cleaned._lineage.get(field_name)
            if lineage and lineage.data_status in ("BLOCKED", "CENSORED", "DEGRADED", "EXCLUDED_ANOMALY", "INVALID_ANOMALY"):
                continue
            if rule.unit == FieldUnit.DECIMAL_RATIO:
                if rule.min_value is not None and val < rule.min_value:
                    violations.append(f"{field_name} = {val} خارج از بازه مجاز (min={rule.min_value})")
                if rule.max_value is not None and val > rule.max_value:
                    violations.append(f"{field_name} = {val} خارج از بازه مجاز (max={rule.max_value})")
            if rule.unit == FieldUnit.RATIO and val < 0 and not rule.allow_negative:
                violations.append(f"{field_name} = {val} نمی‌تواند منفی باشد")
            if not rule.allow_zero and val == 0:
                violations.append(f"{field_name} = {val} نمی‌تواند صفر باشد")
        if violations:
            cleaned._warnings.append(WarningType.DATA_CONTRACT_VIOLATION)
            raise DataContractViolationError(violations)

    def _validate_required(self, raw: RawStockData, cleaned: NormalizedStockData):
        all_fields = self.REQUIRED_FIELDS + self.OPTIONAL_FIELDS
        for field in all_fields:
            val = getattr(raw, field, None)
            if val is not None:
                if isinstance(val, (int, float)):
                    if not np.isfinite(val):
                        val = None
                else:
                    val = parse_numeric(val)
            rule = self.field_rules.get(field)
            base_rel = getattr(rule, 'reliability', 1.0) if rule else 1.0
            lineage = FieldLineageRecord(
                field_name=field,
                original_value=val,
                final_value=val,
                source='reported' if val is not None else 'missing',
                reliability=base_rel,
                data_status="VALID" if val is not None else "MISSING",
                scoring_eligibility=(val is not None)
            )
            if rule and getattr(rule, 'unit_type', None):
                lineage.unit_type = rule.unit_type
            cleaned._lineage[field] = lineage
            if val is not None:
                setattr(cleaned, field, val)

        req_fields = list(self.REQUIRED_FIELDS)
        missing_required = [f for f in req_fields if getattr(cleaned, f, None) is None]
        if missing_required:
            raise MissingRequiredDataError(missing_required)

        if getattr(cleaned, 'pe_industry', None) is None:
            default_pe_ind = self.config.get('calibration', 'pe_industry_default', default=self.DEFAULT_PE_INDUSTRY)
            fb = create_fallback(
                fallback_id="PE_INDUSTRY_DEFAULT",
                reason="missing_pe_industry",
                source="core_base.SmartDataManager._validate_required",
                default_value=default_pe_ind,
                reliability_penalty=0.1,
                numeric_effect=None,
                # ✅ C-7: explicit impact semantics.
                # Missing pe_industry is NOT an anomaly; the field remains
                # usable at reduced reliability (0.5 downstream). No score
                # impact, no anomaly flag, no suppression.
                score_impact=0.0,
                triggers_anomaly_flag=False,
                suppress_field=False,
            )
            # ✅ F‑20: استفاده از _add_fallback_to_audit
            self._add_fallback_to_audit(fb)
            if self.runtime_collector:
                record_fallback(self.runtime_collector, fb)

            cleaned.pe_industry = fb.default_value
            lineage = cleaned._lineage.get('pe_industry')
            if lineage:
                lineage.source = 'default'
                lineage.final_value = fb.default_value
                lineage.data_status = "DEFAULT"
                lineage.scoring_eligibility = True
                lineage.decision_eligibility = "free"
                lineage.reliability = 0.5
                lineage.transformations.append(f'fallback applied: {fb.fallback_id}')

    def _normalize_units(self, cleaned: NormalizedStockData, raw: RawStockData = None):
        for field_name, rule in self.field_rules.items():
            if not hasattr(cleaned, field_name):
                continue
            val = getattr(cleaned, field_name, None)
            if val is None:
                continue

            lineage = cleaned._lineage.get(field_name)
            if lineage is None:
                lineage = FieldLineageRecord(
                    field_name=field_name,
                    original_value=val,
                    final_value=val,
                    source='reported',
                    data_status="VALID"
                )
                cleaned._lineage[field_name] = lineage
            else:
                lineage.final_value = val

            unit_type = getattr(rule, 'unit_type', None)

            if raw is not None and hasattr(raw, 'input_unit_overrides'):
                override = raw.input_unit_overrides.get(field_name)
                if override is not None:
                    if override not in ('percent', 'ratio', 'absolute', 'raw'):
                        raise DataContractViolationError([
                            f"Invalid input_unit_override for '{field_name}': '{override}'. "
                            f"Allowed: 'percent', 'ratio', 'absolute', 'raw'."
                        ])
                    unit_type = override
                    lineage.unit_type = override
                    lineage.transformations.append(f"unit_override: {override}")

            if unit_type is None:
                lineage.transformations.append(f"unit_type not defined; no conversion (value={val})")
                continue

            if unit_type == "percent":
                new_val = val / 100.0
                setattr(cleaned, field_name, new_val)
                lineage.final_value = new_val
                lineage.transformations.append(f"percent_to_ratio: {val}% -> {new_val} (ratio)")
            elif unit_type == "ratio":
                lineage.final_value = val
                lineage.transformations.append(f"unit: ratio, no conversion (value={val})")
            elif unit_type == "absolute":
                lineage.final_value = val
                lineage.transformations.append(f"unit: absolute, no conversion (value={val})")
            elif unit_type == "raw":
                lineage.final_value = val
                lineage.transformations.append(f"unit: raw, no conversion (value={val})")
            else:
                lineage.transformations.append(f"unknown unit_type '{unit_type}'; no conversion (value={val})")

    def _apply_robust_transform(self, value, field_name, rule):
        if rule.category in (FieldCategory.GROWTH, FieldCategory.MOMENTUM):
            months = self.INFLATION_PERIOD_MONTHS.get(field_name)
            if months is not None and value > -1:
                period_inflation = (1 + self.monthly_inflation) ** months - 1
                real_value = (1 + value) / (1 + period_inflation) - 1
                if real_value > -1:
                    transformed = math.copysign(math.log1p(abs(real_value)), real_value)
                    return transformed, f"real_adjust_{months}m+log1p"
            transformed = math.copysign(math.log1p(abs(value)), value)
            return transformed, "log1p"
        return value, "identity"

    def _check_anomalies(self, cleaned):
        anomaly_cfg = self.config.get('data_quality', 'anomaly_severity_thresholds', default={
            "extreme_ratio": 10.0, "high_ratio": 5.0
        })
        extreme_ratio = anomaly_cfg.get("extreme_ratio", 10.0)
        high_ratio = anomaly_cfg.get("high_ratio", 5.0)

        for field_name, rule in self.field_rules.items():
            val = getattr(cleaned, field_name, None)
            if val is None:
                continue
            lineage = cleaned._lineage.get(field_name)
            if lineage is None:
                continue
            final_val = lineage.final_value if lineage.final_value is not None else val
            lineage.raw_value = lineage.original_value
            severity = None

            if rule.category in (FieldCategory.GROWTH, FieldCategory.MOMENTUM):
                if rule.economic_plausibility_high is not None and final_val > rule.economic_plausibility_high:
                    ratio = final_val / rule.economic_plausibility_high
                    if ratio > extreme_ratio: severity = 'extreme'
                    elif ratio > high_ratio: severity = 'high'
                    else: severity = 'moderate'
                elif rule.economic_plausibility_low is not None and final_val < rule.economic_plausibility_low:
                    if final_val >= 0: ratio = rule.economic_plausibility_low / max(abs(final_val), 0.001)
                    else: ratio = abs(final_val / rule.economic_plausibility_low)
                    if ratio > extreme_ratio: severity = 'extreme'
                    elif ratio > high_ratio: severity = 'high'
                    else: severity = 'moderate'
            else:
                if rule.economic_plausibility_high is not None and final_val > rule.economic_plausibility_high:
                    severity = 'extreme'
                elif rule.economic_plausibility_low is not None and final_val < rule.economic_plausibility_low:
                    severity = 'extreme'

            if severity is None:
                continue

            severity = severity.lower() if isinstance(severity, str) else severity

            if self.exclude_moderate_anomalies and severity == 'moderate':
                lineage.anomaly_detected = True
                lineage.anomaly_severity = severity
                lineage.data_status = "EXCLUDED_ANOMALY"
                lineage.scoring_eligibility = False
                lineage.decision_eligibility = "blocked"
                lineage.anomaly_impact_factor = 0.0
                lineage.anomaly_confidence = self._compute_anomaly_confidence(field_name, cleaned)
                lineage.confidence_penalty = {'moderate': 5, 'high': 10, 'extreme': 15}.get(severity, 0.0)
                lineage.transformations.append(
                    f"ANOMALY_{severity.upper()}: EXCLUDED due to exclude_moderate_anomalies=True; "
                    f"scoring_eligibility=False, decision_eligibility=blocked, impact_factor=0.0"
                )
                action = 'excluded'
            elif severity in ('high', 'extreme'):
                lineage.anomaly_detected = True
                lineage.anomaly_severity = severity
                lineage.data_status = "INVALID_ANOMALY"
                lineage.scoring_eligibility = False
                lineage.decision_eligibility = "blocked"
                lineage.anomaly_impact_factor = self.anomaly_impact_factors.get(severity, 1.0)
                lineage.anomaly_confidence = self._compute_anomaly_confidence(field_name, cleaned)
                lineage.confidence_penalty = {'high': 10, 'extreme': 15}.get(severity, 0.0)
                lineage.transformations.append(
                    f"ANOMALY_{severity.upper()}: INVALID_ANOMALY, scoring_eligibility=False, decision_eligibility=blocked"
                )
                action = 'blocked'
            else:
                lineage.anomaly_detected = True
                lineage.anomaly_severity = severity
                lineage.data_status = "VALID_ANOMALOUS"
                lineage.scoring_eligibility = True
                lineage.decision_eligibility = "restricted"
                lineage.anomaly_impact_factor = self.anomaly_impact_factors.get(severity, 1.0)
                lineage.anomaly_confidence = self._compute_anomaly_confidence(field_name, cleaned)
                lineage.confidence_penalty = {'moderate': 5, 'high': 10, 'extreme': 15}.get(severity, 0.0)
                lineage.transformations.append(
                    f"ANOMALY_{severity.upper()}: data_status=VALID_ANOMALOUS, impact_factor={lineage.anomaly_impact_factor:.2f}"
                )
                action = 'impact_reduced'

            cleaned._warnings.append(WarningType.DATA_ANOMALY)
            # PATCH-25: explicit dual-role fields (ISSUE-34)
            _score_effect = 0.0 if action in ('excluded', 'blocked') else None
            _confidence_effect = -float(lineage.confidence_penalty) if lineage.confidence_penalty else 0.0
            _causality_path = []
            if _score_effect == 0.0:
                _causality_path.append("score_blocked")
            if _confidence_effect != 0.0:
                _causality_path.append("confidence")

            cleaned._anomaly_details.append({
                'field': field_name,
                'original_value': lineage.original_value,
                'normalized_value': final_val,
                'anomaly_impact_factor': lineage.anomaly_impact_factor,
                'anomaly_confidence': lineage.anomaly_confidence,
                'plausible_range': [rule.economic_plausibility_low, rule.economic_plausibility_high],
                'severity': severity,
                'action': action,
                'confidence_penalty': lineage.confidence_penalty,
                'score_effect': _score_effect,          # PATCH-25
                'confidence_effect': _confidence_effect,  # PATCH-25
                'causality_path': _causality_path,        # PATCH-25
            })

    def _compute_anomaly_confidence(self, field_name, data):
        confirm_fields = []
        if field_name in ('revenue_growth_1m','revenue_growth_3m','revenue_growth_5m','revenue_growth_9m'):
            confirm_fields = ['sales_vol_growth_1','sales_vol_growth_3','prod_growth_1','prod_growth_3']
        elif field_name.startswith('sales_vol_growth'):
            confirm_fields = ['revenue_growth_1m','revenue_growth_3m']
        elif field_name.startswith('prod_growth'):
            confirm_fields = ['revenue_growth_1m','revenue_growth_3m','sales_vol_growth_1']
        elif field_name == 'momentum_1m': confirm_fields = ['momentum_3m','momentum_6m']
        elif field_name == 'momentum_3m': confirm_fields = ['momentum_1m','momentum_6m']
        elif field_name == 'momentum_6m': confirm_fields = ['momentum_3m','momentum_12m']
        elif field_name == 'momentum_12m': confirm_fields = ['momentum_6m']
        else:
            lineage = data._lineage.get(field_name)
            if lineage and lineage.source in ('reported','api'): return 1.0
            return 0.5
        total = len(confirm_fields)
        if total == 0: return 0.5
        confirmed = sum(1 for f in confirm_fields if data._lineage.get(f) and data._lineage[f].scoring_eligibility)
        economic_confirmation = confirmed / total
        lineage = data._lineage.get(field_name)
        lineage_integrity = 1.0 if lineage and lineage.source in ('reported','api') else 0.5
        anomaly_confidence = 0.4*economic_confirmation + 0.3*lineage_integrity + 0.3
        return round(anomaly_confidence,2)

    def _detect_outliers(self, cleaned):
        outlier_fields = self.config.get('data_quality','outlier_fields',default=[])
        if not outlier_fields: return
        for field in outlier_fields:
            val = getattr(cleaned, field, None)
            if val is None or not np.isfinite(val): continue
            rule = self.field_rules.get(field)
            if rule and (getattr(rule,'clip_min',None) is not None or getattr(rule,'clip_max',None) is not None):
                lineage = cleaned._lineage.get(field)
                threshold = None
                if getattr(rule,'clip_min',None) is not None and val < rule.clip_min: threshold = rule.clip_min
                elif getattr(rule,'clip_max',None) is not None and val > rule.clip_max: threshold = rule.clip_max
                if threshold is not None:
                    deviation = abs(val - threshold)
                    if lineage:
                        lineage.outlier_threshold = threshold
                        lineage.outlier_deviation = deviation
                        lineage.transformations.append(f"outlier detected: value {val} beyond threshold {threshold}, deviation={deviation:.4f}")

    def _clip_fields(self, cleaned):
        for field_name, rule in self.field_rules.items():
            if not hasattr(cleaned, field_name): continue
            val = getattr(cleaned, field_name, None)
            if val is None: continue
            lineage = cleaned._lineage.get(field_name)
            if lineage is None:
                lineage = FieldLineageRecord(field_name=field_name, original_value=val, final_value=val, source='reported', data_status="VALID")
                cleaned._lineage[field_name] = lineage
            if lineage.data_status in ("BLOCKED","CENSORED","INVALID_ANOMALY"): continue
            clipped = False
            if getattr(rule,'clip_min',None) is not None and val < rule.clip_min:
                lineage.was_clipped = True; lineage.clip_direction = 'lower'; lineage.clip_bound = rule.clip_min; val = rule.clip_min; clipped = True
            if getattr(rule,'clip_max',None) is not None and val > rule.clip_max:
                lineage.was_clipped = True; lineage.clip_direction = 'upper'; lineage.clip_bound = rule.clip_max; val = rule.clip_max; clipped = True
            if clipped:
                setattr(cleaned, field_name, val)
                lineage.transformations.append(f"clipped to [{rule.clip_min},{rule.clip_max}]")
                lineage.final_value = val
                cleaned._warnings.append(WarningType.VALUE_CLIPPED)

    def _build_scoring_inputs(self, cleaned):
        for field_name, rule in self.field_rules.items():
            if not hasattr(cleaned, field_name): continue
            val = getattr(cleaned, field_name, None)
            if val is None: continue
            lineage = cleaned._lineage.get(field_name)
            if lineage is None: continue
            if lineage.data_status == "INVALID_ANOMALY" or not lineage.scoring_eligibility:
                lineage.effective_scoring_input = None
                lineage.scoring_input = None
                lineage.transformations.append(
                    "scoring_input: excluded due to INVALID_ANOMALY or ineligibility"
                )
                continue
            final_val = lineage.final_value if lineage.final_value is not None else val
            if rule.category in (FieldCategory.GROWTH, FieldCategory.MOMENTUM):
                scoring_input, transform = self._apply_robust_transform(final_val, field_name, rule)
                lineage.scoring_transform = transform
                lineage.scoring_input = scoring_input
            else:
                lineage.scoring_transform = "identity"
                lineage.scoring_input = final_val
            if lineage.anomaly_detected and lineage.anomaly_impact_factor is not None:
                effective_factor = lineage.anomaly_impact_factor * (0.5 + 0.5 * lineage.anomaly_confidence)
                lineage.effective_scoring_input = lineage.scoring_input * effective_factor
            else:
                lineage.effective_scoring_input = lineage.scoring_input
            scoring_val = lineage.scoring_input
            effective_val = lineage.effective_scoring_input
            try:
                scoring_fmt = f"{float(scoring_val):.4f}" if scoring_val is not None else "None"
            except (TypeError, ValueError):
                scoring_fmt = str(scoring_val)
            try:
                effective_fmt = f"{float(effective_val):.4f}" if effective_val is not None else "None"
            except (TypeError, ValueError):
                effective_fmt = str(effective_val)
            lineage.transformations.append(
                f"scoring_input: transform={lineage.scoring_transform}, scoring={scoring_fmt}, effective={effective_fmt}"
            )

    def _update_lineage_for_derived(self, cleaned, field_name, value, source='derived', status='VALID'):
        lineage = cleaned._lineage.get(field_name)
        if lineage is None:
            lineage = FieldLineageRecord(field_name=field_name, original_value=None, final_value=value, source=source, data_status=status, scoring_eligibility=(status=='VALID'))
            cleaned._lineage[field_name] = lineage
        else:
            lineage.source = source
            lineage.final_value = value
            lineage.data_status = status
            lineage.scoring_eligibility = (status=='VALID')
            lineage.decision_eligibility = 'free' if status=='VALID' else 'blocked'
            if lineage.original_value is None: lineage.original_value = value
            lineage.transformations.append(f"derived: {field_name}={value} (source={source}, status={status})")

    def _derive_fields(self, cleaned):
        if cleaned.debt_to_asset is not None:
            da_lineage = cleaned._lineage.get('debt_to_asset')
            if da_lineage and (da_lineage.data_status in ("BLOCKED","CENSORED","DEGRADED","INVALID_ANOMALY") or not da_lineage.scoring_eligibility):
                # F-134 Branch B fix: preserve user-reported D/E when D/A is
                # blocked. D/E is independent input; D/A anomaly does not
                # invalidate a valid D/E.
                _de_lin_b = cleaned._lineage.get('debt_to_equity')
                _de_pres_b = ('VALID', 'DEFAULT', 'VALID_ANOMALOUS')
                _de_valid_b = (
                    _de_lin_b is not None
                    and getattr(_de_lin_b, 'source', '') == 'reported'
                    and getattr(_de_lin_b, 'data_status', '') in _de_pres_b
                    and getattr(_de_lin_b, 'final_value', None) is not None
                )
                if _de_valid_b:
                    cleaned.debt_equity_status = DebtEquityStatus.VALID
                else:
                    cleaned.debt_to_equity = None
                    cleaned.debt_equity_status = DebtEquityStatus.MISSING
                    self._update_lineage_for_derived(cleaned,'debt_to_equity',None,'derived','MISSING')
            elif cleaned.debt_to_equity is None:
                if cleaned.debt_to_asset >= 0.95:
                    cleaned.debt_to_equity = None; cleaned.debt_equity_status = DebtEquityStatus.EXTREME; self._update_lineage_for_derived(cleaned,'debt_to_equity',None,'derived','EXTREME')
                else:
                    de_val = derive_debt_to_equity(cleaned.debt_to_asset); cleaned.debt_to_equity = de_val; cleaned.debt_equity_status = DebtEquityStatus.VALID; self._update_lineage_for_derived(cleaned,'debt_to_equity',de_val,'derived','VALID')
        else:
            # F-134 fix: preserve user-reported debt_to_equity when
            # debt_to_asset is absent. Only VALID/DEFAULT/VALID_ANOMALOUS
            # from source='reported' is preserved; anomalies stay anomalies.
            _de_lin_134 = cleaned._lineage.get('debt_to_equity')
            _de_preservable = ('VALID', 'DEFAULT', 'VALID_ANOMALOUS')
            _de_is_user_valid = (
                _de_lin_134 is not None
                and getattr(_de_lin_134, 'source', '') == 'reported'
                and getattr(_de_lin_134, 'data_status', '') in _de_preservable
                and getattr(_de_lin_134, 'final_value', None) is not None
            )
            if _de_is_user_valid:
                cleaned.debt_equity_status = DebtEquityStatus.VALID
            else:
                cleaned.debt_equity_status = DebtEquityStatus.MISSING
                cleaned.debt_to_equity = None
                lineage = cleaned._lineage.get('debt_to_equity')
                if lineage:
                    lineage.data_status = "MISSING"
                    lineage.scoring_eligibility = False
                    lineage.source = 'missing'
                else:
                    self._update_lineage_for_derived(
                        cleaned, 'debt_to_equity', None, 'missing', 'MISSING')

        if cleaned.dps is not None and cleaned.eps is not None and cleaned.eps > 0:
            payout = compute_payout_ratio(cleaned.dps, cleaned.eps)
            if payout is not None:
                cleaned.payout_ratio = payout; self._update_lineage_for_derived(cleaned,'payout_ratio',payout,'derived','VALID')
                payout_lineage = cleaned._lineage.get('payout_ratio')
                if payout_lineage: payout_lineage.transformations.append(f"payout_ratio derived as dps / eps = {cleaned.dps:.4f} / {cleaned.eps:.4f} = {payout:.4f}")
            else:
                cleaned.payout_ratio = None; lineage = cleaned._lineage.get('payout_ratio')
                if lineage: lineage.data_status = "MISSING"; lineage.scoring_eligibility = False; lineage.source = 'missing'
                else: self._update_lineage_for_derived(cleaned,'payout_ratio',None,'missing','MISSING')
        else:
            cleaned.payout_ratio = None; lineage = cleaned._lineage.get('payout_ratio')
            if lineage: lineage.data_status = "MISSING"; lineage.scoring_eligibility = False; lineage.source = 'missing'
            else: self._update_lineage_for_derived(cleaned,'payout_ratio',None,'missing','MISSING')

        if cleaned.price is not None and cleaned.dps is not None and cleaned.dps > 0:
            cleaned.p_d = cleaned.price / cleaned.dps; self._update_lineage_for_derived(cleaned,'p_d',cleaned.p_d,'derived','VALID')
            p_d_lineage = cleaned._lineage.get('p_d')
            if p_d_lineage: p_d_lineage.transformations.append(f"p_d derived as price / dps = {cleaned.price:.4f} / {cleaned.dps:.4f} = {cleaned.p_d:.4f}")
        else:
            cleaned.p_d = None; lineage = cleaned._lineage.get('p_d')
            if lineage: lineage.data_status = "MISSING"; lineage.scoring_eligibility = False; lineage.source = 'missing'
            else: self._update_lineage_for_derived(cleaned,'p_d',None,'missing','MISSING')

        if (
            cleaned.revenue_quarterly is not None
            and cleaned.operating_cash_flow is not None
            and cleaned.revenue_quarterly > 0
        ):
            operating_cash_to_revenue = cleaned.operating_cash_flow / cleaned.revenue_quarterly
            cleaned.operating_cash_to_revenue = operating_cash_to_revenue
            self._update_lineage_for_derived(
                cleaned,
                'operating_cash_to_revenue',
                operating_cash_to_revenue,
                source='derived',
                status='VALID'
            )
            lineage_rec = cleaned._lineage.get('operating_cash_to_revenue')
            # Owner safety gate: record-level period labels are not enough.
            # Both line items need matching, field-level quarterly provenance.
            _cfo_alignment = verify_cfo_revenue_period_alignment(
                getattr(cleaned, "field_period_identity", {}),
                manual_owner_verified=True,
                period_key=getattr(cleaned, "period_key", None),
                operating_cash_flow=cleaned.operating_cash_flow,
                revenue_quarterly=cleaned.revenue_quarterly,
            )
            if lineage_rec:
                lineage_rec.transformations.append(
                    f"derived as operating_cash_flow / revenue_quarterly = "
                    f"{cleaned.operating_cash_flow:.4f} / {cleaned.revenue_quarterly:.4f} = {operating_cash_to_revenue:.4f}"
                )
                lineage_rec.transformations.append(
                    "CFO_REVENUE_PERIOD_ALIGNMENT: " + str(_cfo_alignment.get("status"))
                    + " | source=" + str(_cfo_alignment.get("source_authenticity_status"))
                    + " | " + str(_cfo_alignment.get("reason"))
                )
                lineage_rec.diagnostic_value = operating_cash_to_revenue
                if (_cfo_alignment.get("status") == "MANUAL_VERIFIED"
                        and _cfo_alignment.get("source_authenticity_status") == "MANUAL_OWNER_ATTESTED"
                        and _cfo_alignment.get("scoring_eligible") is True):
                    lineage_rec.period_alignment_status = "MANUAL_VERIFIED"
                    lineage_rec.data_status = "VALID"
                    lineage_rec.scoring_eligibility = True
                    lineage_rec.decision_eligibility = "free"
                    lineage_rec.effective_scoring_input = operating_cash_to_revenue
                    lineage_rec.scoring_input = operating_cash_to_revenue
                else:
                    cleaned._warnings.append(WarningType.PERIOD_ALIGNMENT_ASSUMED)
                    lineage_rec.period_alignment_status = _cfo_alignment.get("status", "ASSUMED")
                    lineage_rec.data_status = "BLOCKED"
                    lineage_rec.scoring_eligibility = False
                    lineage_rec.decision_eligibility = "blocked"
                    lineage_rec.reliability = 0.0
        else:
            cleaned.operating_cash_to_revenue = None
            lineage = cleaned._lineage.get('operating_cash_to_revenue')
            if lineage:
                lineage.data_status = "MISSING"
                lineage.scoring_eligibility = False
                lineage.source = 'missing'
                lineage.transformations.append(
                    "derivation failed: revenue_quarterly or operating_cash_flow missing/invalid"
                )
            else:
                self._update_lineage_for_derived(
                    cleaned,
                    'operating_cash_to_revenue',
                    None,
                    source='missing',
                    status='MISSING'
                )

        rev_fields = ['revenue_growth_1m','revenue_growth_3m','revenue_growth_5m','revenue_growth_9m']
        cleaned._missing_growth = all(getattr(cleaned, f, None) is None for f in rev_fields)

    def _check_consistency(self, cleaned):
        if cleaned.pe is not None and cleaned.price is not None and cleaned.eps is not None and cleaned.eps > 0:
            orig_pe = cleaned.pe
            orig_eps = cleaned.eps
            expected_pe = cleaned.price / cleaned.eps
            rel_diff_pe = abs(cleaned.pe - expected_pe) / expected_pe if expected_pe > 0 else 0
            pe_threshold = self.config.get('data_consistency', 'pe_price_eps_threshold', default=0.05)
            pe_pass = rel_diff_pe <= pe_threshold

            if not pe_pass:
                # ✅ P0-1: diagnostic-only. حذف اثرات scoring.
                for f in ['pe', 'eps']:
                    lineage = cleaned._lineage.get(f)
                    if lineage:
                        # (P0-1) DEGRADED و decision_eligibility حذف شدند
                        lineage.transformations.append(
                            f"CONSISTENCY_DIAGNOSTIC: PE mismatch detected "
                            f"(expected={expected_pe:.2f}, reported={orig_pe:.2f}, rel_diff={rel_diff_pe*100:.1f}%)"
                        )
                cleaned._warnings.append(WarningType.PE_PRICE_EPS_MISMATCH)

            for f in ['pe', 'price', 'eps']:
                lineage = cleaned._lineage.get(f)
                if lineage:
                    reported_pe_str = f"{orig_pe:.2f}" if orig_pe is not None else "None"
                    lineage.transformations.append(
                        f"consistency_audit: PE check {'PASS' if pe_pass else 'DIAGNOSTIC_FLAGGED'} "
                        f"(expected={expected_pe:.2f}, reported={reported_pe_str}, diff={rel_diff_pe*100:.1f}%)"
                    )

        if (
            cleaned.roe is not None
            and cleaned.pb is not None
            and cleaned.eps is not None
            and cleaned.price is not None
            and cleaned.pb > 0
        ):
            orig_roe = cleaned.roe
            orig_pb = cleaned.pb
            bvps = cleaned.price / cleaned.pb

            if bvps > 0:
                implied_roe = cleaned.eps / bvps

                if cleaned.roe != 0 or implied_roe != 0:
                    rel_threshold = self.config.get('data_consistency', 'relative_threshold', default=0.25)
                    abs_threshold = self.config.get('data_consistency', 'absolute_threshold', default=0.04)
                    rel_diff = abs(cleaned.roe - implied_roe) / max(abs(cleaned.roe), 0.01)
                    abs_diff = abs(cleaned.roe - implied_roe)
                    roe_consistency_pass = not (rel_diff > rel_threshold and abs_diff > abs_threshold)
                    cleaned._roe_consistency_audit = {
                        "status": "CONSISTENT" if roe_consistency_pass else "MISMATCH",
                        "reason_code": "ROE_PB_EPS_RELATIONSHIP_MISMATCH" if not roe_consistency_pass else "WITHIN_CONFIGURED_TOLERANCE",
                        "reported_roe": float(orig_roe),
                        "implied_roe_from_eps_pb_price": float(implied_roe),
                        "relative_difference": float(rel_diff),
                        "absolute_difference": float(abs_diff),
                        "relative_threshold": float(rel_threshold),
                        "absolute_threshold": float(abs_threshold),
                        "formula": "EPS / (PRICE / PB)",
                        "inputs": {
                            "eps": float(cleaned.eps),
                            "price": float(cleaned.price),
                            "pb": float(cleaned.pb),
                        },
                        "interpretation_limit": "This is a cross-field consistency diagnostic; it does not prove source error because EPS period/basis and PB book-value basis may differ.",
                        "scoring_policy_changed": False,
                    }

                    for f in ['roe', 'pb', 'eps']:
                        lineage = cleaned._lineage.get(f)
                        if lineage:
                            reported_roe_str = f"{orig_roe*100:.1f}%" if orig_roe is not None else "None"
                            lineage.transformations.append(
                                f"DIAGNOSTIC: ROE/PB/EPS relationship {'consistent' if roe_consistency_pass else 'unusual'} "
                                f"(implied_ROE={implied_roe*100:.1f}%, reported={reported_roe_str}, "
                                f"rel_diff={rel_diff*100:.1f}%, abs_diff={abs_diff*100:.1f}%)"
                            )

                    if not roe_consistency_pass:
                        # ✅ P0-1: diagnostic-only. حذف DEGRADED/reliability.
                        roe_lineage = cleaned._lineage.get('roe')
                        if roe_lineage:
                            # (P0-1) DEGRADED، decision_eligibility حذف شدند
                            roe_lineage.transformations.append(
                                f"CONSISTENCY_DIAGNOSTIC: ROE/PB/EPS inconsistent "
                                f"(rel_diff={rel_diff*100:.1f}%, abs_diff={abs_diff*100:.1f}%) "
                                f"[diagnostic-only per P0-1]"
                            )
                            # P40 (F-5): severe inconsistency (by outer condition,
                            # rel_diff > 25% and abs_diff > 4%) → partial reliability
                            # penalty. data_status remains VALID (P0-1 preserved).
                            _rel_before = roe_lineage.reliability
                            roe_lineage.reliability = min(_rel_before, 0.5)
                            if roe_lineage.reliability < _rel_before:
                                roe_lineage.transformations.append(
                                    f"CONSISTENCY_SEVERE_ROE: reliability "
                                    f"{_rel_before:.2f} -> {roe_lineage.reliability:.2f}"
                                )
                        for f in ['pb', 'eps']:
                            lineage = cleaned._lineage.get(f)
                            if lineage:
                                lineage.transformations.append(
                                    f"CONSISTENCY_NOTE: ROE inconsistent with PB/EPS; {f} remains valid."
                                )

                        cleaned._warnings.append(WarningType.DATA_CONSISTENCY)

    def _apply_roa_conflict_policy(self, cleaned):
        roe_lineage = cleaned._lineage.get('roe')
        roa_lineage = cleaned._lineage.get('roa')
        if roe_lineage and roe_lineage.data_status == "BLOCKED":
            if roa_lineage and roa_lineage.data_status != "BLOCKED":
                roe_val = roe_lineage.final_value if roe_lineage.final_value is not None else roe_lineage.original_value
                roa_val = roa_lineage.final_value if roa_lineage.final_value is not None else roa_lineage.original_value
                if roa_val is not None and roe_val is not None and roa_val > roe_val:
                    roa_lineage.reliability = min(roa_lineage.reliability, 0.5)
                    roa_lineage.data_status = "DEGRADED"
                    roa_lineage.scoring_eligibility = False
                    roa_lineage.decision_eligibility = "restricted"
                    roa_lineage.transformations.append(
                        f"ROA_CONFLICT: ROE blocked and ROA > ROE; reliability reduced to {roa_lineage.reliability}"
                    )
                    setattr(cleaned, 'roa', None)
                    roa_lineage.final_value = None
                    cleaned._warnings.append({
                        'type': 'ROA_CONFLICT',
                        'severity': 'major',
                        'message': 'ROA degraded due to ROE/PB/EPS conflict and ROA > ROE'
                    })

    def _financial_checks(self, cleaned):
        if cleaned.roa is not None and cleaned.roe is not None:
            if cleaned.roa > cleaned.roe and cleaned.roe > 0:
                cleaned._warnings.append(WarningType.ROA_GT_ROE)
        if cleaned.debt_to_asset is not None and cleaned.debt_to_asset >= 0.95:
            cleaned._warnings.append(WarningType.DEBT_ASSET_CRITICAL)
        if cleaned.dps is not None and cleaned.eps is not None and cleaned.eps > 0 and cleaned.dps > cleaned.eps:
            cleaned._warnings.append(WarningType.DPS_GT_EPS_WARNING)
        if cleaned.eps is not None and cleaned.eps <= 0:
            cleaned._warnings.append(WarningType.EPS_NEGATIVE)

    def _clear_ineligible_fields(self, cleaned):
        for field_name, lineage in cleaned._lineage.items():
            if not hasattr(cleaned, field_name):
                continue
            if (lineage.data_status in ("BLOCKED", "CENSORED", "AMBIGUOUS_UNIT", "EXCLUDED_ANOMALY", "INVALID_ANOMALY") or not lineage.scoring_eligibility):
                setattr(cleaned, field_name, None)
                # PATCH-01: prevent anomaly leakage via lineage.final_value
                lineage.final_value = None
                lineage.scoring_input = None
                lineage.effective_scoring_input = None

    def _is_metric_usable(self, data, field_name: str) -> bool:
        # ✅ PATCH-25 (BUG-012): delegate to canonical top-level function.
        # BaseAnalyzer has a richer check (status + scoring + decision
        # eligibility). This method keeps a simple delegation because
        # SmartDataManager only cares about scoring eligibility at the
        # normalization stage.
        return is_field_eligible(data, field_name)

    def _get_scoring_input(self, data, field_name: str, default=None):
        if not self._is_metric_usable(data, field_name):
            return default
        lineage = data._lineage.get(field_name)
        if lineage and lineage.effective_scoring_input is not None:
            return lineage.effective_scoring_input
        return getattr(data, field_name, default)

    def _check_no_invalid_fields_in_output(self, cleaned):
        for field_name, lineage in cleaned._lineage.items():
            if lineage.data_status in ("INVALID_ANOMALY", "EXCLUDED_ANOMALY", "BLOCKED") and not lineage.scoring_eligibility:
                if getattr(cleaned, field_name, None) is not None:
                    raise FISError(f"Field {field_name} is ineligible but has value in cleaned data")
                # PATCH-05: regression guard for PATCH-01/02 (anomaly leakage prevention)
                if lineage.final_value is not None:
                    raise FISError(
                        f"Field {field_name} is ineligible (status={lineage.data_status}) "
                        f"but lineage.final_value={lineage.final_value} (expected None). "
                        f"Regression of PATCH-01/02 detected."
                    )

    def _validate_eligibility_consistency(self, cleaned):
        for field_name, lineage in cleaned._lineage.items():
            if not lineage.scoring_eligibility:
                if getattr(cleaned, field_name, None) is not None:
                    raise FISError(f"Field {field_name} is scoring-ineligible but has value {getattr(cleaned, field_name, None)}")

    def get_field_reliability(self, cleaned, field_name):
        lineage = cleaned._lineage.get(field_name)
        return lineage.reliability if lineage else 1.0

    def get_overall_data_reliability(self, cleaned):
        all_fields = self.REQUIRED_FIELDS + self.OPTIONAL_FIELDS
        total_weighted_reliability = 0.0
        total_weight = 0.0
        for f in all_fields:
            rule = self.field_rules.get(f)
            w = rule.data_quality_weight if rule else 1.0
            lineage = cleaned._lineage.get(f)
            rel = 0.0
            if lineage and lineage.source != 'missing':
                if lineage.data_status in ("BLOCKED", "CENSORED", "EXCLUDED_ANOMALY", "INVALID_ANOMALY"):
                    rel = 0.0
                elif lineage.data_status == "DEGRADED":
                    rel = lineage.reliability
                else:
                    rel = lineage.reliability if lineage.scoring_eligibility else 0.0
            total_weighted_reliability += w * rel
            total_weight += w
        return total_weighted_reliability / total_weight if total_weight else 0.5

    def input_completeness(self, cleaned):
        total_weight = 0.0
        present_weight = 0.0
        for f in self.REQUIRED_FIELDS + self.OPTIONAL_FIELDS:
            rule = self.field_rules.get(f)
            w = rule.data_quality_weight if rule else 1.0
            total_weight += w
            val = getattr(cleaned, f, None)
            lineage = cleaned._lineage.get(f)
            if lineage and lineage.source != 'missing' and val is not None:
                present_weight += w
        return present_weight / total_weight if total_weight else 1.0

    def effective_coverage(self, cleaned):
        total_weighted_reliability = 0.0
        total_weight = 0.0
        for f in self.REQUIRED_FIELDS + self.OPTIONAL_FIELDS:
            rule = self.field_rules.get(f)
            w = rule.data_quality_weight if rule else 1.0
            lineage = cleaned._lineage.get(f)
            if lineage and lineage.source != 'missing' and lineage.scoring_eligibility:
                rel = lineage.reliability
            else:
                rel = 0.0
            total_weighted_reliability += w * rel
            total_weight += w
        return total_weighted_reliability / total_weight if total_weight else 1.0

    def data_plausibility(self, cleaned):
        penalties = self.config.get('data_quality', 'plausibility_checks', default=DEFAULT_CONFIG['data_quality']['plausibility_checks'])
        penalty = 0.0
        for field, settings in penalties.items():
            val = getattr(cleaned, field, None)
            if val is not None and abs(val) > settings['threshold']:
                penalty += settings['penalty']
        return min(0.20, penalty)

    def data_quality_report(self, data):
        input_completeness = self.input_completeness(data)
        warning_types = set()
        if hasattr(data, '_warnings'):
            for w in data._warnings:
                if isinstance(w, WarningType):
                    warning_types.add(w)
                elif hasattr(w, 'type'):
                    try:
                        warning_types.add(WarningType(w.type))
                    except ValueError:
                        pass
        consistency_penalty = 0.0
        # ✅ P0-1-Ext: DATA_CONSISTENCY و PE_PRICE_EPS_MISMATCH حذف شدند.
        # I-1: این‌ها relationship diagnostics هستند، نه data errors.
        # warning هنوز در _warnings ثبت می‌شود (audit trail حفظ).
        if WarningType.DATA_ANOMALY in warning_types:
            consistency_penalty += min(0.15 * len(data._anomaly_details), 0.30)
        if WarningType.DATA_CONTRACT_VIOLATION in warning_types:
            consistency_penalty += 0.30
        consistency = max(0.0, 1.0 - consistency_penalty)
        conflict_list = []
        if data.roa is not None and data.roe is not None and data.roa > data.roe and data.roe > 0:
            conflict_list.append("ROA > ROE")
        if data.debt_to_asset is not None and data.debt_to_asset >= 0.95:
            conflict_list.append("Debt/Asset >= 0.95")
        if data.dps is not None and data.eps is not None and data.eps > 0 and data.dps > data.eps:
            conflict_list.append("DPS > EPS")
        if data.eps is not None and data.eps <= 0:
            conflict_list.append("EPS Negative")
        reliability_score = self.get_overall_data_reliability(data)
        comp_weights = self.config.get('data_quality', 'composition_weights', default=DEFAULT_CONFIG['data_quality']['composition_weights'])
        w_comp = comp_weights.get('completeness', 0.35)
        w_cons = comp_weights.get('consistency', 0.40)
        w_rel = comp_weights.get('reliability', 0.25)
        overall = w_comp * input_completeness + w_cons * consistency + w_rel * reliability_score
        overall = max(0.1, overall)
        effective_cov = self.effective_coverage(data)
        plausibility_penalty = self.data_plausibility(data)
        return {
            'input_completeness_score': input_completeness,
            'completeness_score': input_completeness,
            'consistency_score': consistency,
            'reliability_score': reliability_score,
            'effective_coverage': effective_cov,
            'overall_quality': overall,
            'overall_breakdown': {
                'completeness_weight': w_comp,
                'consistency_weight': w_cons,
                'reliability_weight': w_rel,
                'formula': f"{w_comp}*input_completeness + {w_cons}*consistency + {w_rel}*reliability"
            },
            'missing_ratio': 1.0 - input_completeness,
            'conflict_flags': conflict_list,
            'outlier_count': getattr(data, '_outlier_count', 0),
            'anomaly_details': data._anomaly_details,
            'plausibility_penalty_diagnostic': plausibility_penalty
        }

    def get_missing_data_summary(self, cleaned: NormalizedStockData) -> Dict[str, str]:
        summary = {}
        if hasattr(cleaned, '_lineage'):
            for field, lineage in cleaned._lineage.items():
                status = getattr(lineage, 'data_status', None)
                if status == 'MISSING':
                    summary[field] = 'MISSING'
                elif status == 'DEGRADED':
                    summary[field] = 'DEGRADED'
        return summary


# ============================================================================
# app_fix_01c: parse_numeric v2 (comma + Persian/Arabic percent)
# Wraps original: only replaces when original returns None or comma-ambiguity
# ============================================================================
_PARSE_NUMERIC_V1 = parse_numeric

def parse_numeric(raw):
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return _PARSE_NUMERIC_V1(raw)

    _s = s.replace("%", "").replace("\u066a", "").replace("\u066c", "").strip()

    _persian = "\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9"
    _arabic = "\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669"
    _trans = {}
    for _i, _c in enumerate(_persian):
        _trans[ord(_c)] = ord("0") + _i
    for _i, _c in enumerate(_arabic):
        _trans[ord(_c)] = ord("0") + _i
    _s = _s.translate(_trans).replace("\u066c", ",")

    _sign = 1
    if _s.startswith("+"):
        _s = _s[1:]
    elif _s.startswith("-"):
        _sign = -1
        _s = _s[1:]
    _s = _s.strip()
    if not _s:
        return _PARSE_NUMERIC_V1(raw)

    if "," in _s:
        _parts = _s.split(",")
        if len(_parts) >= 2:
            _left = _parts[0].strip()
            _right = _parts[-1].strip()
            _middle_ok = all(len(p.strip()) == 3 and p.strip().isdigit()
                             for p in _parts[1:-1])
            if len(_parts) == 2 and len(_right) in (1, 2) and _right.isdigit() \
                    and _left.replace(".", "").isdigit():
                _s = _left + "." + _right
            elif _right.isdigit() and len(_right) == 3 and _middle_ok:
                _s = "".join(_parts)
            else:
                return _PARSE_NUMERIC_V1(raw)
        else:
            return _PARSE_NUMERIC_V1(raw)

    try:
        _val = float(_s)
    except (ValueError, TypeError):
        return _PARSE_NUMERIC_V1(raw)

    if not math.isfinite(_val):
        return _PARSE_NUMERIC_V1(raw)
    return _sign * _val

# ============================================================================


# ============================================================================
# app_fix_01d: final NaN wrapper — non-finite → None
# ============================================================================
_PARSE_NUMERIC_V2 = parse_numeric

def parse_numeric(raw):
    # FIS-DATA-03: bool is not a financial number (bool subclasses int).
    # Conversion overflow/type failures and all non-finite values are missing,
    # never fatal and never coerced into a scoreable numeric value.
    if isinstance(raw, bool):
        return None
    try:
        _r = _PARSE_NUMERIC_V2(raw)
    except (OverflowError, TypeError, ValueError):
        return None
    if _r is None or isinstance(_r, bool):
        return None
    try:
        _number = float(_r)
    except (OverflowError, TypeError, ValueError):
        return None
    return _number if math.isfinite(_number) else None

# ============================================================================
