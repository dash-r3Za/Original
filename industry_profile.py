# industry_profile.py (v1.0.0 – Phase 3 Step 1: foundation)
"""
Industry Profile for FIS Product Layer — Phase 3.

Defines the IndustryProfile dataclass, MVP default profiles, and alias map.
See PRODUCT_ARCHITECTURE_v1.md §6.

MVP SCOPE:
  - weights           : ACTIVE
  - metric_calibration: schema present, empty
  - thresholds        : schema present, empty
  - peer_policy       : ACTIVE
"""

import hashlib
import json
import os
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Any

MODULE_VERSION = "v1.1.4"  # app_fix_14: fix flag + has_active_industry_weighting()
INDUSTRY_PROFILE_SCHEMA_VERSION = "industry_profile/v1"

VALID_MODULES = ("profitability", "growth", "valuation",
                 "financial_health", "momentum")
VALID_PEER_POLICIES = ("global_only", "global_and_sector")

# Phase 3.5a: profile governance (architecture §6)
VALID_PROFILE_STATUSES = {"PROVISIONAL", "VALIDATED", "FROZEN", "DEFERRED"}
VALID_WEIGHT_BASIS = {"heuristic", "empirical", "regulatory"}
REGISTRY_STATUS = "PROVISIONAL"


@dataclass
class IndustryProfile:
    industry_key: str
    display_name: str
    aliases: List[str] = field(default_factory=list)
    weights: Dict[str, float] = field(default_factory=dict)
    metric_calibration: Dict[str, Any] = field(default_factory=dict)  # MVP: empty
    thresholds: Dict[str, Any] = field(default_factory=dict)          # MVP: empty
    peer_policy: str = "global_and_sector"
    schema_version: str = INDUSTRY_PROFILE_SCHEMA_VERSION
    # Phase 3.5a: profile governance (architecture §6)
    status: str = "PROVISIONAL"
    rationale: str = ""
    last_validated_at: Optional[str] = None
    weight_basis: str = "heuristic"
    sensitivity_required: bool = False
    decision_grade: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# MVP starter set — clearly marked as placeholder weights.
# These will be revisited after user validation.
#
# # WARNING-APP6: All 15+ profile weight vectors are IDENTICAL
# (0.22, 0.29, 0.21, 0.20, 0.08). This means industry-specific
# WEIGHTING is a no-op at the weight-vector level.
# Industry selection still affects peer_policy (global_and_sector)
# and may affect thresholds/metric_calibration (currently empty).
# See X-18, O-46 in FIS_INVESTIGATION_LOG.md.
# Do NOT change weights without owner approval + Before/After.
#
# PHASE 5.6-C (app_fix_11): industry weighting is OFFICIALLY a no-op.
# All profiles share the same weight vector; resolve_effective_weights
# returns source="industry" when the industry key resolves, but the
# weights applied are identical to baseline. Downstream consumers
# MUST read INDUSTRY_WEIGHTING_ACTIVE to know weight selection is
# baseline-only. NO behavior change: this flag is informational.
# app_fix_14 (revised from app_fix_11): corrected value.
# Priors in INDUSTRY_GLOBAL_PRIORS_V1.json ARE applied via shrinkage,
# so industry weighting is NOT a no-op in practice.
# Constant is a HINT; for runtime truth use has_active_industry_weighting().
INDUSTRY_WEIGHTING_ACTIVE = True
DEFAULT_INDUSTRY_PROFILES: Dict[str, IndustryProfile] = {
    "METALS": IndustryProfile(
        industry_key="METALS",
        display_name="فلزات اساسی",
        aliases=["فلزات اساسی", "فلزات", "metals", "basic_metals", "me", "mtl"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
    ),
    "CEMENT": IndustryProfile(
        industry_key="CEMENT",
        display_name="سیمان",
        aliases=["سیمان", "cement", "ce", "cmt",
                 "cel", "cem", "siman", "sim", "سيمان"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
    ),
    "BANKING": IndustryProfile(
        industry_key="BANKING",
        display_name="بانک",
        aliases=["بانک", "بانک‌ها", "بانک‌ها و موسسات اعتباری", "banking", "bank", "bk"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        status="DEFERRED",
        decision_grade=False,
        rationale=("خارج از MVP decision-grade: FinancialHealthAnalyzer "
                   "عمومی برای بانک domain mismatch دارد "
                   "(debt_to_asset ساختاراً ~0.9 و ICR عموماً missing)."),
    ),
    "PHARMA": IndustryProfile(
        industry_key="PHARMA",
        display_name="دارو",
        aliases=["دارو", "داروسازی", "pharma", "pharmaceuticals", "ph", "pha"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
    ),
    "FOOD": IndustryProfile(
        industry_key="FOOD",
        display_name="صنایع غذایی",
        aliases=["غذایی", "صنایع غذایی", "food", "fo", "fd"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
    ),
    "AUTO": IndustryProfile(
        industry_key="AUTO",
        display_name="خودرو",
        aliases=["خودرو", "خودروسازی", "auto", "automotive", "au"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        sensitivity_required=True,
        rationale=("HIGH-RISK PROVISIONAL: P/E منفی رایج + سودآوری "
                   "ساختاری پایین + اهرم بالا. وزن‌ها محافظه‌کارانه‌اند "
                   "و نیازمند sensitivity audit هستند."),
    ),
    "PETROCHEM": IndustryProfile(
        industry_key="PETROCHEM",
        display_name="پتروشیمی",
        aliases=["پتروشیمی", "petrochem", "petrochemical", "pc", "pch"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        rationale=("صادرات‌محور و حساس به نرخ ارز و قیمت‌های جهانی؛ "
                   "growth و valuation وزن بالاتری دارند."),
    ),

    # === Phase 4: new industries (9 total) ===
    "IRON_ORE": IndustryProfile(
        industry_key="IRON_ORE",
        display_name="استخراج سنگ آهن",
        aliases=["استخراج سنگ آهن", "سنگ آهن", "معدنی",
                 "iron_ore", "mining", "iro"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        rationale=("معدنی، سیکلیک؛ نسبت به METALS اهرم مالی کمتر "
                   "(fh پایین‌تر) و momentum ملایم‌تر."),
    ),
    "TILE": IndustryProfile(
        industry_key="TILE",
        display_name="کاشی و سرامیک",
        aliases=["کاشی", "کاشی و سرامیک", "tile", "ceramic", "ti"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        rationale=("وابسته به ساخت‌وساز؛ شبیه CEMENT با growth بیشتر "
                   "و momentum کمتر."),
    ),
    "METAL_PRODUCTS": IndustryProfile(
        industry_key="METAL_PRODUCTS",
        display_name="محصولات فلزی",
        aliases=["محصولات فلزی", "metal_products", "mp"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        rationale=("تولید محصولات نهایی فلزی؛ پروفایل متعادل بین "
                   "METALS و صنایع تولیدی."),
    ),
    "NONMETAL_PRODUCTS": IndustryProfile(
        industry_key="NONMETAL_PRODUCTS",
        display_name="محصولات غیر فلزی",
        aliases=["محصولات غیر فلزی", "غیر فلزی",
                 "nonmetal_products", "nm"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        rationale=("دسته متنوع (پلاستیک، لاستیک، سلولوزی)؛ پروفایل "
                   "محافظه‌کارانه. Heterogeneous bucket."),
    ),
    "OIL": IndustryProfile(
        industry_key="OIL",
        display_name="نفت و پالایشی",
        aliases=["نفت", "نفت و گاز", "پالایشی", "نفت و پالایشی",
                 "oil", "petroleum"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        rationale=("کالا-محور و FX-sensitive؛ مشابه PETROCHEM با fh "
                   "کمتر (پالایشگاه‌ها اهرم بالاتر دارند)."),
    ),
    "CHEMICALS": IndustryProfile(
        industry_key="CHEMICALS",
        display_name="شیمیایی",
        aliases=["شیمیایی", "chemicals", "chem", "ch"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        rationale=("بین PETROCHEM و FOOD؛ تنوع محصول، growth متوسط."),
    ),
    "SUGAR": IndustryProfile(
        industry_key="SUGAR",
        display_name="قند",
        aliases=["قند", "sugar", "su"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        rationale=("قیمت‌گذاری تنظیم‌شده، فصلی؛ prof و fh بالا، "
                   "growth محدود."),
    ),
    "AGRICULTURE": IndustryProfile(
        industry_key="AGRICULTURE",
        display_name="زراعت و کشاورزی",
        aliases=["زراعت", "کشاورزی", "زراعت و کشاورزی",
                 "agriculture", "ag"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        rationale=("فصلی، آب-محور، بازار داخلی؛ prof بالا و growth "
                   "متوسط. متفاوت از FOOD در چرخه."),
    ),
    "POWER": IndustryProfile(
        industry_key="POWER",
        display_name="برق و نیروگاه",
        aliases=["برق", "برق و نیروگاه", "نیروگاه",
                 "power", "utility", "pwr"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        rationale=("Utility، سرمایه‌بر با اهرم بالا؛ fh بالاترین وزن. "
                   "growth محدود (قیمت‌گذاری تنظیم‌شده)."),
    ),

    # app234 / CMP-05: RUBBER for pekavir and petayer
    "RUBBER": IndustryProfile(
        industry_key="RUBBER",
        display_name="لاستیک",
        aliases=["لاستیک", "لاستیک و پلاستیک", "تایر",
                 "rubber", "tire", "tyre",
                 "rob", "rb"],
        weights={"profitability": 0.22, "growth": 0.29, "valuation": 0.21, "financial_health": 0.2, "momentum": 0.08},
        rationale=("صنعت خودرو-محور با وابستگی به پتروشیمی؛ "
                   "اهرم معمولاً بالا (fh)، حاشیه سود متوسط."),
    ),
}


def _normalize_alias(raw: str) -> str:
    if not isinstance(raw, str):
        return ""
    s = raw.strip().lower()
    s = " ".join(s.split())
    return s


def build_alias_index(profiles: Optional[Dict[str, IndustryProfile]] = None
                      ) -> Dict[str, str]:
    """Map any alias (normalized) → industry_key.  First writer wins."""
    if profiles is None:
        profiles = DEFAULT_INDUSTRY_PROFILES
    idx: Dict[str, str] = {}
    for key, prof in profiles.items():
        for cand in [key, prof.industry_key, prof.display_name] + list(prof.aliases):
            norm = _normalize_alias(cand)
            if norm and norm not in idx:
                idx[norm] = key
    return idx


_PRIORS_CACHE = {"path": None, "data": None, "loaded_from": None,
                 "searched": [], "found": False, "parse_ok": False}


def _find_priors_file(filename):
    """app48b: search CWD + immediate non-hidden subfolders."""
    searched = []
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = "."
    candidates = [cwd]
    try:
        for entry in sorted(os.listdir(cwd)):
            if entry.startswith("."):
                continue
            d = os.path.join(cwd, entry)
            if os.path.isdir(d):
                candidates.append(d)
    except OSError:
        pass
    for d in candidates:
        p = os.path.join(d, filename)
        searched.append(p)
        if os.path.isfile(p):
            return p, searched
    return None, searched


def _load_priors_weights(path="INDUSTRY_GLOBAL_PRIORS_V1.json"):
    """app48b: load priors with subfolder search. Cached."""
    if _PRIORS_CACHE["path"] == path:
        return _PRIORS_CACHE["data"] or {}
    found, searched = _find_priors_file(path)
    result = {}
    loaded_from = None
    parse_ok = False
    if found:
        try:
            import json as _json
            with open(found, "r", encoding="utf-8") as f:
                priors = _json.load(f)
            if isinstance(priors, dict):
                pw = priors.get("proposed_weights") or {}
                if isinstance(pw, dict):
                    for k, v in pw.items():
                        if isinstance(v, dict) and set(v.keys()) >= set(VALID_MODULES):
                            try:
                                result[k] = {m: float(v[m]) for m in VALID_MODULES}
                            except (TypeError, ValueError):
                                continue
                    loaded_from = found
                    parse_ok = True
        except Exception:
            result = {}
    _PRIORS_CACHE["path"] = path
    _PRIORS_CACHE["data"] = result
    _PRIORS_CACHE["loaded_from"] = loaded_from
    _PRIORS_CACHE["searched"] = searched
    _PRIORS_CACHE["found"] = found is not None
    _PRIORS_CACHE["parse_ok"] = parse_ok
    return result


def _priors_diagnostic():
    """app48b: diagnostic state of priors loading."""
    _load_priors_weights()
    return {
        "path_key": _PRIORS_CACHE.get("path"),
        "found": _PRIORS_CACHE.get("found"),
        "parse_ok": _PRIORS_CACHE.get("parse_ok"),
        "loaded_from": _PRIORS_CACHE.get("loaded_from"),
        "industries_loaded": sorted(
            (_PRIORS_CACHE.get("data") or {}).keys()),
        "count": len(_PRIORS_CACHE.get("data") or {}),
        "searched_count": len(_PRIORS_CACHE.get("searched") or []),
        "searched_sample": list(
            _PRIORS_CACHE.get("searched") or [])[:8],
    }


def has_active_industry_weighting() -> bool:
    """app_fix_14: Runtime check whether industry weighting affects weights.

    Returns True if either:
      (a) priors file (INDUSTRY_GLOBAL_PRIORS_V1.json) is loaded,
          enabling shrinkage to apply industry-specific weights; OR
      (b) any profile weight vector differs from baseline.
    """
    if _load_priors_weights():
        return True
    _baseline = {"profitability": 0.22, "growth": 0.29,
                 "valuation": 0.21, "financial_health": 0.20,
                 "momentum": 0.08}
    return any(
        prof.weights != _baseline
        for prof in DEFAULT_INDUSTRY_PROFILES.values()
    )


def resolve_industry_key(raw: Any,
                          profiles: Optional[Dict[str, IndustryProfile]] = None
                          ) -> Optional[str]:
    """Return canonical industry_key for a raw user input, or None."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        return None
    norm = _normalize_alias(raw)
    if not norm:
        return None
    idx = build_alias_index(profiles)
    return idx.get(norm)


# === HASH + VALIDATION + REGISTRY ===
def validate_profile(profile: IndustryProfile) -> List[str]:
    errors: List[str] = []
    if not isinstance(profile, IndustryProfile):
        errors.append("not an IndustryProfile instance")
        return errors
    if not profile.industry_key or not isinstance(profile.industry_key, str):
        errors.append("industry_key required (str)")
    elif profile.industry_key != profile.industry_key.upper():
        errors.append(f"industry_key must be uppercase: {profile.industry_key!r}")
    if not profile.display_name:
        errors.append("display_name required")
    if not isinstance(profile.weights, dict) or not profile.weights:
        errors.append("weights required (non-empty dict)")
    else:
        missing = [m for m in VALID_MODULES if m not in profile.weights]
        if missing:
            errors.append(f"weights missing modules: {missing}")
        extra = [k for k in profile.weights.keys() if k not in VALID_MODULES]
        if extra:
            errors.append(f"weights has unknown modules: {extra}")
        total = sum(v for v in profile.weights.values()
                    if isinstance(v, (int, float)))
        if abs(total - 1.0) > 0.01:
            errors.append(f"weights sum != 1.0: {total}")
        for k, v in profile.weights.items():
            if not isinstance(v, (int, float)):
                errors.append(f"weights[{k!r}] not numeric: {type(v).__name__}")
            elif v < 0.0:
                errors.append(f"weights[{k!r}] negative: {v}")
    if profile.peer_policy not in VALID_PEER_POLICIES:
        errors.append(f"invalid peer_policy: {profile.peer_policy!r}")
    if profile.status not in VALID_PROFILE_STATUSES:
        errors.append(f"invalid status: {profile.status!r}")
    if profile.weight_basis not in VALID_WEIGHT_BASIS:
        errors.append(f"invalid weight_basis: {profile.weight_basis!r}")
    if not isinstance(profile.sensitivity_required, bool):
        errors.append("sensitivity_required must be bool")
    if not isinstance(profile.decision_grade, bool):
        errors.append("decision_grade must be bool")
    if profile.status == "DEFERRED" and profile.decision_grade:
        errors.append(
            f"DEFERRED profile must have decision_grade=False: "
            f"{profile.industry_key!r}"
        )
    if profile.schema_version != INDUSTRY_PROFILE_SCHEMA_VERSION:
        errors.append(f"schema_version mismatch: {profile.schema_version!r}")
    return errors


def make_profile_hash(profile: IndustryProfile) -> str:
    """Deterministic 32-char hash of semantic content (excludes cosmetics)."""
    canonical = {
        "industry_key": profile.industry_key,
        "weights": {k: round(float(v), 6)
                    for k, v in sorted(profile.weights.items())},
        "metric_calibration": profile.metric_calibration,
        "thresholds": profile.thresholds,
        "peer_policy": profile.peer_policy,
        "schema_version": profile.schema_version,
    }
    payload = json.dumps(canonical, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def get_registry() -> Dict[str, IndustryProfile]:
    """Return a shallow copy of the active registry."""
    return dict(DEFAULT_INDUSTRY_PROFILES)


def list_industry_keys() -> List[str]:
    return sorted(DEFAULT_INDUSTRY_PROFILES.keys())


def get_profile(industry_key: Optional[str],
                registry: Optional[Dict[str, IndustryProfile]] = None
                ) -> Optional[IndustryProfile]:
    if not industry_key or not isinstance(industry_key, str):
        return None
    reg = registry if registry is not None else DEFAULT_INDUSTRY_PROFILES
    return reg.get(industry_key.upper())


def get_industry_weights(industry_key: Optional[str],
                         registry: Optional[Dict[str, IndustryProfile]] = None
                         ) -> Optional[Dict[str, float]]:
    prof = get_profile(industry_key, registry)
    if prof is None:
        return None
    return dict(prof.weights)


# === CANONICAL BRIDGE ===
def resolve_effective_weights(
    regime_weights: Dict[str, float],
    industry_key: Optional[str],
    registry: Optional[Dict[str, IndustryProfile]] = None,
    shrinkage_lambda: Optional[float] = None,
) -> Dict[str, Any]:
    """Canonical bridge for pipeline integration (architecture §6.4).

    Semantics:
      - industry_key present and known → industry weights (source="industry")
      - industry_key present but unknown → regime fallback (source="regime_fallback")
      - industry_key missing → regime fallback (source="regime_fallback_missing")

    Per P0-4: missing industry MUST be visible; a fallback never happens
    silently — it carries an audit_note.

    Returns dict with keys:
        weights, source, industry_key, industry_source,
        profile_hash, audit_note
    """
    if not isinstance(regime_weights, dict) or not regime_weights:
        raise ValueError("regime_weights must be non-empty dict")

    if industry_key is None or (
        isinstance(industry_key, str) and not industry_key.strip()
    ):
        return {
            "weights": dict(regime_weights),
            "source": "regime_fallback_missing",
            "industry_key": None,
            "industry_source": "missing",
            "profile_hash": None,
            "audit_note": ("industry_key missing; regime weights used "
                           "(per P0-4)"),
        }

    # Phase 3.5a: resolve user input (alias/display/exact-key) to canonical key
    canonical_key = resolve_industry_key(industry_key, registry)
    if canonical_key is None:
        return {
            "weights": dict(regime_weights),
            "source": "regime_fallback",
            "industry_key": industry_key,
            "industry_source": "user_input",
            "profile_hash": None,
            "audit_note": (f"industry_key={industry_key!r} not in registry; "
                           f"regime weights used"),
        }

    prof = get_profile(canonical_key, registry)
    if prof is None:
        return {
            "weights": dict(regime_weights),
            "source": "regime_fallback",
            "industry_key": industry_key,
            "industry_source": "user_input",
            "profile_hash": None,
            "audit_note": (f"industry_key={industry_key!r} not in registry; "
                           f"regime weights used"),
        }

    # Phase 3.5a: DEFERRED profiles are visible but not decision-grade.
    if prof.status == "DEFERRED":
        return {
            "weights": dict(regime_weights),
            "source": "regime_fallback",
            "industry_key": prof.industry_key,
            "industry_source": "user_input",
            "profile_hash": None,
            "audit_note": (f"industry_key={prof.industry_key!r} is DEFERRED "
                           f"(not decision-grade); regime weights used"),
        }

    errs = validate_profile(prof)
    if errs:
        return {
            "weights": dict(regime_weights),
            "source": "regime_fallback",
            "industry_key": prof.industry_key,
            "industry_source": "user_input",
            "profile_hash": None,
            "audit_note": (f"profile {prof.industry_key!r} invalid: {errs}; "
                           f"regime weights used"),
        }

    # app48: shrinkage blending (opt-in via shrinkage_lambda)
    if shrinkage_lambda is not None:
        try:
            _lam = float(shrinkage_lambda)
        except (TypeError, ValueError):
            _lam = 0.0
        _lam = max(0.0, min(1.0, _lam))
        if _lam > 0.0:
            priors = _load_priors_weights()
            prior_w = priors.get(prof.industry_key)
            if prior_w:
                blended = {}
                for _mod in VALID_MODULES:
                    _b = float(prof.weights.get(_mod, 0.0))
                    _p = float(prior_w.get(_mod, _b))
                    blended[_mod] = (1.0 - _lam) * _b + _lam * _p
                _tot = sum(blended.values())
                if _tot > 1e-9:
                    blended = {k: v / _tot for k, v in blended.items()}
                return {
                    "weights": blended,
                    "source": "industry_shrinkage",
                    "industry_key": prof.industry_key,
                    "industry_source": "user_input",
                    "profile_hash": make_profile_hash(prof),
                    "shrinkage_lambda": _lam,
                    "shrinkage_status": "APPLIED_UNVALIDATED",
                    "shrinkage_prior_source": "INDUSTRY_GLOBAL_PRIORS_V1.json",
                    "audit_note": (
                        "app48: shrinkage λ=%.2f applied. "
                        "Weights blended baseline+prior. "
                        "NOT OOS-validated." % _lam
                    ),
                }
            else:
                return {
                    "weights": dict(prof.weights),
                    "source": "industry_shrinkage_fallback",
                    "industry_key": prof.industry_key,
                    "industry_source": "user_input",
                    "profile_hash": make_profile_hash(prof),
                    "shrinkage_lambda": _lam,
                    "shrinkage_status": "NO_PRIOR_AVAILABLE",
                    "audit_note": (
                        "app48: no priors for %s; baseline used" % prof.industry_key
                    ),
                }

    return {
        "weights": dict(prof.weights),
        "source": "industry",
        "industry_key": prof.industry_key,
        "industry_source": "user_input",
        "profile_hash": make_profile_hash(prof),
        "audit_note": None,
    }


__all__ = [
    "MODULE_VERSION", "INDUSTRY_PROFILE_SCHEMA_VERSION",
    "INDUSTRY_WEIGHTING_ACTIVE",
    "VALID_MODULES", "VALID_PEER_POLICIES",
    "IndustryProfile", "DEFAULT_INDUSTRY_PROFILES",
    "build_alias_index", "resolve_industry_key",
    "validate_profile", "make_profile_hash",
    "get_registry", "list_industry_keys",
    "get_profile", "get_industry_weights",
    "resolve_effective_weights",
    "has_active_industry_weighting",
]
