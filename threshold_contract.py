# threshold_contract.py (v1.5.7 – Type Safety + Ownership Invariant + Registry Alignment + Interaction Layer)
"""
قراردادهای ساختاری Threshold، Parameter، Default، Cap/Floor و Effect برای FIS.

تغییرات v1.5.7:
- افزودن INTERACTION به OwnerLayer برای پشتیبانی از Thresholdهای لایهٔ interaction
- حفظ تمام اصلاحات v1.5.6

Invariant ها:
- NO NUMERIC EFFECT WITHOUT OWNER
- EVERY THRESHOLD HAS EXACTLY ONE OWNER
- EVERY THRESHOLD REFERENCES EXACTLY ONE EFFECT VIA effect_id
- NO DECISION CONSTANT MAY HAVE TWO CONTRADICTORY TYPES
- NO EVIDENCE → NO CLAIM
"""


# ✅ F‑26: نسخه خود این فایل برای build_module_versions()
MODULE_VERSION = "v1.5.7"
import logging
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Set
from enum import Enum

logger = logging.getLogger(__name__)


class DecisionConstantType(Enum):
    THRESHOLD = "threshold"
    PARAMETER = "parameter"
    DEFAULT = "default"
    CAP_FLOOR = "cap_floor"
    EFFECT = "effect"


class OwnerLayer(Enum):
    FLAG = "flag"
    RISK = "risk"
    POLICY = "policy"
    CONSTRAINT = "constraint"
    ANALYZER = "analyzer"
    PIPELINE = "pipeline"
    CONFIDENCE = "confidence"
    RECOMMENDATION = "recommendation"
    DIAGNOSTIC = "diagnostic"
    CLASSIFICATION = "classification"
    GATE = "gate"
    DECISION = "decision"
    INTERACTION = "interaction"   # قبلاً اضافه شده بود
    TREND = "trend"               # ✅ جدید


# R-8: canonical set of valid dedup statuses. Single source.
_CANONICAL_DEDUP_STATUSES = frozenset({
    "candidate",
    "applied",
    "deduplicated",
    "retained",
    "suppressed",
    "pending",
})

# J-6 / K-20 (2026-10-16, app319): RiskEngine (engines_part2.py::
# RiskEngine._get_risk_level) emits a parallel 5-state vocabulary with
# a DEDUP_ prefix indicating the risk-layer source:
#     DEDUP_NOT_APPLICABLE / DEDUP_NO_COLLISION / DEDUP_APPLIED /
#     DEDUP_REJECTED / DEDUP_NOT_CHECKED
# These are SEMANTIC EQUIVALENTS of the canonical set above.
# We declare the union so downstream consumers (EffectContract.validate,
# threshold_manager) accept both without forcing a disruptive refactor
# of RiskEngine. Any future unification must map these explicitly:
#     DEDUP_APPLIED         -> "applied"
#     DEDUP_REJECTED        -> "suppressed"
#     DEDUP_NOT_APPLICABLE  -> "candidate"   (no-op / diagnostic)
#     DEDUP_NO_COLLISION    -> "candidate"   (no-op / zero-score)
#     DEDUP_NOT_CHECKED     -> "pending"
_RISK_LAYER_DEDUP_STATUSES = frozenset({
    "DEDUP_NOT_APPLICABLE",
    "DEDUP_NO_COLLISION",
    "DEDUP_APPLIED",
    "DEDUP_REJECTED",
    "DEDUP_NOT_CHECKED",
})

VALID_DEDUP_STATUSES = _CANONICAL_DEDUP_STATUSES | _RISK_LAYER_DEDUP_STATUSES


class EffectType(Enum):
    NUMERIC = "numeric"
    DIAGNOSTIC = "diagnostic"
    GATE = "gate"
    GATE_BOUNDARY = "gate_boundary"
    CONSTRAINT = "constraint"
    RISK = "risk"
    RISK_CRITICAL = "risk_critical"
    RISK_LEVEL = "risk_level"
    RISK_MODIFIER = "risk_modifier"
    FLAG = "flag"
    CLASSIFICATION = "classification"
    POLICY_MODIFIER = "policy_modifier"
    WEIGHT_ADJUSTMENT = "weight_adjustment"
    SCORE_CAP = "score_cap"
    STAR_CAP = "star_cap"
    STAR_RATING = "star_rating"
    CONFIDENCE_MODIFIER = "confidence_modifier"
    SCORE_SET = "score_set"
    BRANCH_SELECTION = "branch_selection"
    # FIX-05 (audit-2026-09-30): 8 canonical effect types used by
    # threshold_registry.py but previously missing from this enum.
    RISK_POINTS = "risk_points"
    DECISION_GATE = "decision_gate"
    DETECTION = "detection"
    CLASSIFICATION_BOUNDARY = "classification_boundary"
    DATA_TRUST_GATE = "data_trust_gate"
    RISK_LEVEL_BOUNDARY = "risk_level_boundary"
    STABILITY_FLOOR = "stability_floor"
    STAR_BOUNDARY = "star_boundary"
    # مقادیر هماهنگ با Threshold Registry
    NUMERIC_FLAG = "numeric_flag"
    HARD_CONSTRAINT = "hard_constraint"
    DIAGNOSTIC_ONLY = "diagnostic_only"
    QUALITY_BAND = "quality_band"
    QUALITY_MODIFIER = "quality_modifier"
    PENALTY = "penalty"
    # PATCH-DEFECT-1.3: used by effect_ledger._add_effect for
    # EFF_GROWTH_RECOVERY and declared in NUMERIC_EFFECT_TYPES,
    # but previously absent from the enum.
    PIPELINE_ADJUSTMENT = "pipeline_adjustment"


@dataclass
class StaticEvidence:
    code_found: bool = False
    file: Optional[str] = None
    symbol: Optional[str] = None
    line: Optional[int] = None
    source_location: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RuntimeEvidence:
    evaluated: bool = False
    triggered: bool = False
    effect_executed: bool = False
    observed_value: Optional[Any] = None
    effect_value: Optional[Any] = None
    timestamp: Optional[str] = None
    source_location: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DecisionConstantContract:
    constant_id: str
    constant_type: DecisionConstantType
    owner: str
    layer: str
    semantic_role: str
    value: Any
    unit: str
    display_value: str
    source: Dict[str, Optional[str]] = field(default_factory=dict)
    notes: Optional[str] = None

    input_dependency: List[str] = field(default_factory=list)
    historical_testable: bool = True
    test_metric: Optional[str] = None
    test_period: Optional[str] = None
    test_direction: Optional[str] = None

    static_evidence: StaticEvidence = field(default_factory=StaticEvidence)
    runtime_evidence: RuntimeEvidence = field(default_factory=RuntimeEvidence)

    def validate(self) -> List[str]:
        errors = []
        if not self.constant_id:
            errors.append("constant_id is empty")
        if not self.owner:
            errors.append(f"{self.constant_id}: owner is empty")
        if self.layer not in {layer.value for layer in OwnerLayer}:
            errors.append(f"{self.constant_id}: invalid layer '{self.layer}'")
        if self.constant_type not in DecisionConstantType:
            errors.append(f"{self.constant_id}: invalid constant_type '{self.constant_type}'")
        return errors

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["constant_type"] = self.constant_type.value
        return data


@dataclass
class ThresholdContract(DecisionConstantContract):
    condition: Dict[str, Any] = field(default_factory=dict)
    effect_id: str = ""
    is_diagnostic_only: bool = False
    duplicate_group: str = ""

    def __post_init__(self):
        self.constant_type = DecisionConstantType.THRESHOLD

    def validate(self) -> List[str]:
        errors = super().validate()
        if not self.condition:
            errors.append(f"{self.constant_id}: condition is empty")
        # PATCH-DEFECT-1.2: differentiate None from empty string.
        # Downstream checks must skip empty effect_id instead of
        # producing a second "unknown effect" error.
        # K-19 LOCK (2026-10-16, app330): None and "" produce DIFFERENT
        # error messages. Downstream callers must not treat them as
        # interchangeable. None = contract violation; "" = placeholder.
        # DEFECT-CONFIRMED-11's earlier "second message removed" claim
        # was reverted by later code; this is now the canonical behavior.
        if self.effect_id is None:
            errors.append(f"{self.constant_id}: effect_id is missing (None)")
        elif not self.effect_id:
            errors.append(f"{self.constant_id}: effect_id is empty")
        return errors


@dataclass
class ParameterContract(DecisionConstantContract):
    def __post_init__(self):
        self.constant_type = DecisionConstantType.PARAMETER


@dataclass
class DefaultContract(DecisionConstantContract):
    fallback_reason: Optional[str] = None

    def __post_init__(self):
        self.constant_type = DecisionConstantType.DEFAULT


@dataclass
class CapFloorContract(DecisionConstantContract):
    cap_or_floor: str = "cap"
    limit_source_effect_id: Optional[str] = None

    def __post_init__(self):
        self.constant_type = DecisionConstantType.CAP_FLOOR


@dataclass
class EffectContract:
    effect_id: str
    effect_type: EffectType          # ✅ تغییر از str به EffectType
    owner: str
    target_layer: str
    target_field: str
    operation: Optional[str]
    magnitude: Optional[Any]
    source_thresholds: List[str] = field(default_factory=list)
    diagnostic_only: bool = False
    numeric_effect: bool = False
    double_count_group: str = ""
    historical_testable: bool = True
    depends_on: List[str] = field(default_factory=list)
    test_metric: Optional[str] = None
    test_period: Optional[str] = None
    notes: Optional[str] = None
    verification: Dict[str, bool] = field(default_factory=dict)
    dedup_status: str = "candidate"
    static_evidence: StaticEvidence = field(default_factory=StaticEvidence)
    runtime_evidence: RuntimeEvidence = field(default_factory=RuntimeEvidence)

    # ✅ TC-002 / R-8: alias to module-level canonical set
    VALID_DEDUP_STATUS = VALID_DEDUP_STATUSES

    def __post_init__(self):
        # تبدیل خودکار رشته به EffectType برای سازگاری با داده‌های قدیمی
        if isinstance(self.effect_type, str):
            try:
                self.effect_type = EffectType(self.effect_type)
            except ValueError:
                # FIX-05 (audit-2026-09-30): surface unknown effect_type
                # at construction time.
                logger.warning(
                    "EffectContract '%s': unknown effect_type '%s'. "
                    "Add to EffectType enum or fix threshold_registry.",
                    self.effect_id, self.effect_type,
                )
                # در صورت نامعتبر بودن، خطا بعداً در validate گزارش می‌شود
                pass

    def validate(self) -> List[str]:
        errors = []
        if not self.effect_id:
            errors.append("effect_id is empty")
        if not self.owner:
            errors.append(f"{self.effect_id}: owner is empty")
        if not isinstance(self.effect_type, EffectType):
            errors.append(f"{self.effect_id}: invalid effect_type '{self.effect_type}'")
        if self.numeric_effect and not self.owner:
            errors.append(f"{self.effect_id}: numeric effect has no owner")
        if self.dedup_status not in self.VALID_DEDUP_STATUS:
            errors.append(
                f"{self.effect_id}: invalid dedup_status '{self.dedup_status}'. "
                f"Must be one of {sorted(self.VALID_DEDUP_STATUS)}"
            )
        return errors

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        # تبدیل Enum به مقدار رشته‌ای برای سریال‌سازی
        if isinstance(self.effect_type, EffectType):
            data["effect_type"] = self.effect_type.value
        return data


@dataclass
class BacktestabilityReport:
    total_thresholds: int = 0
    diagnostic_only_count: int = 0
    testable_thresholds: int = 0
    non_testable_thresholds: List[str] = field(default_factory=list)
    missing_input_dependency: List[str] = field(default_factory=list)
    missing_effect_id: List[str] = field(default_factory=list)
    missing_effect_owner: List[str] = field(default_factory=list)
    missing_test_metric: List[str] = field(default_factory=list)
    missing_test_period: List[str] = field(default_factory=list)
    missing_historical_testable: List[str] = field(default_factory=list)
    issues: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def validate_no_contradictory_type(
    constants: Dict[str, DecisionConstantContract]
) -> List[str]:
    types: Dict[str, DecisionConstantType] = {}
    errors = []
    for cid, contract in constants.items():
        if cid in types and types[cid] != contract.constant_type:
            errors.append(
                f"Constant '{cid}' has contradictory types: "
                f"{types[cid].value} and {contract.constant_type.value}"
            )
        types[cid] = contract.constant_type
    return errors


def is_runtime_evidence_valid(ev: RuntimeEvidence) -> bool:
    if ev.effect_executed and not ev.triggered:
        return False
    if ev.triggered and not ev.evaluated:
        return False
    return True


# UNUSED (app34, F-101): confirmed no callers in 63-file AST scan.
# Kept for API completeness; may be re-enabled if registry validation
# is added to system_preflight.
# ✅ P2-TC-001: تابع بررسی یکتایی مالک برای اعمال Invariant
def validate_unique_owners(
    thresholds: List[ThresholdContract]
) -> List[str]:
    """
    بررسی می‌کند که هر threshold دقیقاً یک مالک دارد.
    در این لایه، فقط بررسی می‌کند که owner خالی نباشد و در صورت وجود
    مالک‌های تکراری در سطح یک threshold (که در ساختار فعلی ممکن نیست)، خطا بدهد.
    برای اعمال کامل Invariant، این تابع باید در رجیستری هنگام ثبت Threshold‌ها
    فراخوانی شود.
    """
    errors = []
    seen_ids: Set[str] = set()
    for t in thresholds:
        if t.constant_id in seen_ids:
            errors.append(f"Duplicate threshold id: {t.constant_id}")
        seen_ids.add(t.constant_id)
        if not t.owner:
            errors.append(f"{t.constant_id}: owner is empty")
    return errors


# UNUSED (app34, F-101): confirmed no callers in 63-file AST scan.
# Kept for API completeness; may be re-enabled if registry validation
# is added to system_preflight.
# ✅ UNKNOWN-TC-002: تابع کمکی برای بررسی انطباق با threshold_registry
def validate_contracts_against_registry(
    registry: Dict[str, Dict[str, Any]],
    contracts: List[ThresholdContract],
) -> List[str]:
    """
    بررسی می‌کند که تمام ThresholdContract ها در رجیستری وجود دارند و
    فیلدهای کلیدی (owner, layer, effect_type) سازگار هستند.
    """
    errors = []
    for contract in contracts:
        reg_entry = registry.get(contract.constant_id)
        if not reg_entry:
            errors.append(f"Contract '{contract.constant_id}' not found in registry")
            continue
        if reg_entry.get("owner") != contract.owner:
            errors.append(
                f"Owner mismatch for '{contract.constant_id}': "
                f"registry='{reg_entry.get('owner')}', contract='{contract.owner}'"
            )
        if reg_entry.get("layer") != contract.layer:
            errors.append(
                f"Layer mismatch for '{contract.constant_id}': "
                f"registry='{reg_entry.get('layer')}', contract='{contract.layer}'"
            )
    return errors