# contracts.py (v1.0 — F‑45: canonical FactorEvent, breaks circular import)
"""
Canonical contracts for FIS.

This module holds shared data contracts used across multiple layers
(factor_registry, effect_ledger, pipeline, etc.) WITHOUT creating
circular imports.

F‑45 (Cycle 1 Patch #8): extracted FactorEvent from factor_registry
to break the circular import between factor_registry and effect_ledger.

Architectural boundary:
    contracts.py         →  WHAT IS a FactorEvent?        (schema)
    factor_registry.py   →  IS IT VALID? CAN IT BE USED?  (governance)
    effect_ledger.py     →  HOW is it stored / queried?   (storage)
"""
import uuid
import logging
import threading
import numpy as np
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any

logger = logging.getLogger(__name__)

# ✅ F‑45: version of this canonical contract module
MODULE_VERSION = "v1.0"


# =====================================================================
# Extracted content from factor_registry.py (F‑45)
# =====================================================================


STRICT_SCHEMA = False

# شمارندهٔ auto-migration‌ها (برای پیگیری و observability)
_MIGRATION_COUNT = 0
_MIGRATION_LOCK = threading.Lock()


def get_migration_count() -> int:
    """✅ F‑23: تعداد کل auto-migration‌های رخ‌داده از زمان import."""
    with _MIGRATION_LOCK:
        return _MIGRATION_COUNT


def reset_migration_count() -> None:
    """✅ F‑23: ریست شمارنده (برای تست)."""
    global _MIGRATION_COUNT
    with _MIGRATION_LOCK:
        _MIGRATION_COUNT = 0


def set_strict_schema(enabled: bool) -> None:
    """✅ F‑23: فعال/غیرفعال کردن Strict Schema در runtime."""
    global STRICT_SCHEMA
    STRICT_SCHEMA = bool(enabled)
    logger.info("FactorRegistry STRICT_SCHEMA set to %s", STRICT_SCHEMA)


# =====================================================================
# Schema Constants
# =====================================================================
REQUIRED_FIELDS = {"factor_name", "channel", "owner", "effect", "dedup_group"}

# فیلدهایی که باید در سطح Contract باشند، نه در metadata
FORMAL_FIELDS = {
    "root_cause_id", "source", "source_field", "source_type",
    "direction", "severity", "raw_impact", "applied_impact",
    "effect_unit", "role", "diagnostic_only", "effect_owner",
    "evidence", "evidence_id", "calculation_id",
    # C-2/C-4 FIX: explicit diagnostic/applied contract
    "applied_to_score", "applied_to_decision",
}

# Alias برای سازگاری با تحلیل F‑41
CONTRACT_FIELDS = FORMAL_FIELDS

VALID_ROLES = {"decision_grade", "diagnostic", "informational"}
VALID_DIRECTIONS = {"positive", "negative", "neutral"}
VALID_SEVERITIES = {"info", "minor", "major", "critical"}

# فقط برای هشدار (Soft check) — نه Validation سختگیرانه
VALID_CHANNELS = {
    "policy", "interaction", "flag", "flags", "risk", "missing_data",
    "growth_recovery", "opportunity_booster", "confidence", "trend",
    "risk_leverage", "risk_cashflow", "risk_growth_stability", "risk_valuation",
    "risk_profitability_nominal", "policy_effect", "valuation", "earnings_quality",
    "analyzer", "data_consistency", "opportunity", "unknown",
}

# دلایل رد که در شمارش Duplicate لحاظ می‌شوند
_DUPLICATE_REASONS = ("duplicate", "duplicate_at_apply", "already_pending")


def _to_native(value):
    """Convert numpy types to native Python types recursively."""
    if isinstance(value, (np.bool_,)):
        return bool(value)
    elif isinstance(value, (np.integer,)):
        return int(value)
    elif isinstance(value, (np.floating,)):
        return float(value)
    elif isinstance(value, np.ndarray):
        return value.tolist()
    elif isinstance(value, dict):
        return {k: _to_native(v) for k, v in value.items()}
    elif isinstance(value, (list, tuple)):
        return [_to_native(v) for v in value]
    return value


# =====================================================================
# FactorEvent — با Schema رسمی
# =====================================================================
class FactorEvent:
    """
    ساختار رویداد Factor با Schema رسمی (F‑41).

    Backward compatibility:
        - پارامترهای قدیمی (factor_name, channel, ...) دست‌نخورده باقی مانده‌اند.
        - اگر فیلدهای Contract در metadata داده شوند:
            * در حالت عادی (STRICT_SCHEMA=False): خودکار به فیلد رسمی منتقل می‌شوند
              با ثبت warning و افزایش شمارندهٔ migration.
            * در حالت strict (STRICT_SCHEMA=True): ValueError پرتاب می‌شود.
        - kwargs ناشناخته همچنان در metadata و به‌عنوان attribute ذخیره می‌شوند.
    """

    def __init__(
        self,
        # --- Core Identity ---
        factor_name: Optional[str] = None,
        channel: str = "unknown",
        owner: Optional[str] = None,
        effect: Optional[float] = 0.0,
        dedup_group: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        trace_id: Optional[str] = None,
        status: str = "pending",
        timestamp: Optional[str] = None,
        # --- Formal Schema Fields ---
        root_cause_id: Optional[str] = None,
        source: Optional[str] = None,
        source_field: Optional[str] = None,
        source_type: Optional[str] = None,
        direction: Optional[str] = None,
        severity: Optional[str] = None,
        raw_impact: Optional[float] = None,
        applied_impact: Optional[float] = None,
        effect_unit: Optional[str] = None,
        role: str = "decision_grade",
        diagnostic_only: bool = False,
        # C-2/C-4 FIX: explicit contract flags
        applied_to_score: bool = False,
        applied_to_decision: bool = False,
        effect_owner: Optional[str] = None,
        evidence: Optional[Dict[str, Any]] = None,
        evidence_id: Optional[str] = None,
        calculation_id: Optional[str] = None,
        **kwargs
    ):
        global _MIGRATION_COUNT

        # --- Core Identity ---
        self.factor_name = factor_name if factor_name is not None else "legacy_factor"
        self.channel = channel
        self.owner = owner if owner is not None else "unknown"

        # ✅ Patch 6: Numeric Contract — bool نباید به‌عنوان عدد پذیرفته شود
        if effect is None:
            self.effect = 0.0
        elif isinstance(effect, bool):
            raise ValueError(
                f"FactorEvent '{factor_name}': effect must be numeric, "
                f"not bool. Got: {effect!r}. "
                f"Convert bool to explicit numeric value first."
            )
        else:
            self.effect = _to_native(effect)

        self.dedup_group = dedup_group if dedup_group is not None else "legacy_group"

        # --- Metadata (free-form) ---
        self.metadata = _to_native(metadata) if metadata else {}

        # --- Explicit values for formal fields ---
        explicit = {
            "root_cause_id": root_cause_id,
            "source": source,
            "source_field": source_field,
            "source_type": source_type,
            "direction": direction,
            "severity": severity,
            "raw_impact": raw_impact,
            "applied_impact": applied_impact,
            "effect_unit": effect_unit,
            "role": role,
            "diagnostic_only": diagnostic_only,
            "effect_owner": effect_owner,
            "evidence": evidence,
            "evidence_id": evidence_id,
            "calculation_id": calculation_id,
            # C-2/C-4 FIX: propagate contract flags
            "applied_to_score": applied_to_score,
            "applied_to_decision": applied_to_decision,
        }

        # --- ✅ F‑23: Auto-migration یا Strict Error ---
        overlap = FORMAL_FIELDS & set(self.metadata.keys())

        if overlap and STRICT_SCHEMA:
            # حالت strict: خطا صریح
            raise ValueError(
                f"FactorEvent '{self.factor_name}': contract fields found in metadata: "
                f"{sorted(overlap)}. Pass them as explicit arguments instead. "
                f"(STRICT_SCHEMA=True; set_strict_schema(False) to allow auto-migration)"
            )

        _defaults = {
            "role": "decision_grade",
            "diagnostic_only": False,
            "evidence": None,
        }
        migrated_keys = []
        for key in list(self.metadata.keys()):
            if key in FORMAL_FIELDS:
                migrated_val = self.metadata.pop(key)
                cur = explicit.get(key)
                if key in _defaults:
                    if cur == _defaults[key]:
                        explicit[key] = migrated_val
                        migrated_keys.append(key)
                    else:
                        logger.debug(
                            f"Explicit {key}={cur!r} wins over metadata value."
                        )
                elif cur is None:
                    explicit[key] = migrated_val
                    migrated_keys.append(key)
                else:
                    logger.debug(
                        f"Explicit {key}={cur!r} wins over metadata value."
                    )

        if migrated_keys:
            with _MIGRATION_LOCK:
                _MIGRATION_COUNT += 1
                _local_count = _MIGRATION_COUNT
            logger.warning(
                f"FactorEvent '{self.factor_name}': auto-migrated "
                f"{sorted(migrated_keys)} from metadata to formal schema fields. "
                f"Please update the caller to pass them as explicit arguments. "
                f"(Migration count: {_local_count})"
            )

        # --- Assign Formal Schema Fields ---
        self.root_cause_id = explicit["root_cause_id"]
        self.source = explicit["source"]
        self.source_field = explicit["source_field"]
        self.source_type = explicit["source_type"]
        self.direction = explicit["direction"]
        self.severity = explicit["severity"]
        self.raw_impact = (
            _to_native(explicit["raw_impact"])
            if explicit["raw_impact"] is not None else None
        )
        self.applied_impact = (
            _to_native(explicit["applied_impact"])
            if explicit["applied_impact"] is not None else None
        )
        self.effect_unit = explicit["effect_unit"]
        self.role = explicit["role"]
        self.diagnostic_only = bool(explicit["diagnostic_only"])
        self.effect_owner = explicit["effect_owner"]
        ev = explicit["evidence"]
        self.evidence = _to_native(ev) if isinstance(ev, dict) else (ev if ev is not None else {})
        self.evidence_id = explicit["evidence_id"]
        self.calculation_id = explicit["calculation_id"]
        # C-2/C-4 FIX: applied flags + enforcement
        self.applied_to_score = bool(explicit["applied_to_score"])
        self.applied_to_decision = bool(explicit["applied_to_decision"])
        if self.diagnostic_only:
            self.applied_to_score = False
            self.applied_to_decision = False

        # --- Extra kwargs (backward compat) ---
        if kwargs:
            extra = _to_native(kwargs)
            for key, value in extra.items():
                if key in FORMAL_FIELDS:
                    # اگر کاربر فیلد contract را در kwargs داده باشد،
                    # روی فیلد رسمی اعمال کن (اولویت دارد)
                    setattr(self, key, value)
                else:
                    self.metadata[key] = value
                    setattr(self, key, value)

        # --- Traceability ---
        self.trace_id = trace_id if trace_id else str(uuid.uuid4())
        self.status = status
        self.timestamp = timestamp if timestamp else datetime.now(timezone.utc).isoformat()

        # --- Soft Warnings (نه Raise) ---
        if self.channel not in VALID_CHANNELS:
            logger.debug(f"Unknown channel '{self.channel}' in FactorEvent {self.factor_name}.")

    # -----------------------------------------------------------------
    def mark_score_applied(self, before: float, after: float,
                           target_field: str = "running_score") -> float:
        """ثبت اثر واقعی روی امتیاز، فقط پس از mutation موفق Pipeline.

        این متد عمداً از FactorRegistry.mark_applied جداست: عبور از Dedup به‌تنهایی
        اثبات نمی‌کند که امتیاز تغییر کرده است. فراخواننده باید بعد از تغییر واقعی
        score آن را صدا بزند.
        """
        if self.diagnostic_only:
            raise ValueError("diagnostic_only FactorEvent cannot mutate score")
        try:
            before_f = float(before)
            after_f = float(after)
        except (TypeError, ValueError):
            raise ValueError("score before/after must be numeric")
        delta = after_f - before_f
        if abs(delta) <= 1e-12:
            self.applied_to_score = False
            self.applied_impact = 0.0
            self.metadata.pop("score_application", None)
            return 0.0
        self.applied_to_score = True
        self.applied_impact = float(delta)
        self.effect_unit = "score_points"
        self.metadata["score_application"] = {
            "target_field": str(target_field),
            "before": before_f,
            "after": after_f,
            "delta": float(delta),
            "verified_after_mutation": True,
        }
        return float(delta)

    # -----------------------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        """خروجی کامل Schema برای Audit Trail."""
        return {
            "factor_name": self.factor_name,
            "channel": self.channel,
            "owner": self.owner,
            "effect": self.effect,
            "dedup_group": self.dedup_group,
            "root_cause_id": self.root_cause_id,
            "source": self.source,
            "source_field": self.source_field,
            "source_type": self.source_type,
            "direction": self.direction,
            "severity": self.severity,
            "raw_impact": self.raw_impact,
            "applied_impact": self.applied_impact,
            "effect_unit": self.effect_unit,
            "role": self.role,
            "diagnostic_only": self.diagnostic_only,
            "effect_owner": self.effect_owner,
            "evidence": (
                self.evidence.copy() if isinstance(self.evidence, dict) else self.evidence
            ),
            "evidence_id": self.evidence_id,
            "trace_id": self.trace_id,
            "calculation_id": self.calculation_id,
            # C-2/C-4 FIX: applied flags in audit trail
            "applied_to_score": self.applied_to_score,
            "applied_to_decision": self.applied_to_decision,
            "status": self.status,
            "timestamp": self.timestamp,
            "metadata": self.metadata.copy() if isinstance(self.metadata, dict) else self.metadata,
        }

    # -----------------------------------------------------------------
    def governance_key(self) -> str:
        """کلید یکتای Effect در Governance Layer."""
        return f"{self.dedup_group}:{self.owner}:{self.factor_name}"


# =====================================================================
# Schema Validator
# =====================================================================
def validate_factor_event(event: FactorEvent) -> None:
    """
    Strict validation of a FactorEvent before registration.
    Raises ValueError if any contract is violated.
    """
    # 1) Required fields
    for f in REQUIRED_FIELDS:
        value = getattr(event, f, None)
        if value is None or (isinstance(value, str) and not value.strip()):
            raise ValueError(f"Missing required field: {f}")

    # 2) Effect must be numeric
    if not isinstance(event.effect, (int, float)):
        raise ValueError(f"effect must be numeric, got {type(event.effect)}")

    # 3) Role validation
    if event.role not in VALID_ROLES:
        raise ValueError(f"Invalid role: {event.role}")

    # 4) Direction validation
    if event.direction is not None and event.direction not in VALID_DIRECTIONS:
        raise ValueError(f"Invalid direction: {event.direction}")

    # 5) Severity validation
    if event.severity is not None and event.severity not in VALID_SEVERITIES:
        raise ValueError(f"Invalid severity: {event.severity}")

    # 6) Diagnostic consistency
    if event.diagnostic_only and event.applied_impact not in (None, 0.0):
        raise ValueError("diagnostic_only must have applied_impact in (None, 0.0)")

    # 6b) C-2/C-4 FIX: diagnostic_only → no applied_to_score/decision
    if event.diagnostic_only:
        if getattr(event, 'applied_to_score', False) or getattr(event, 'applied_to_decision', False):
            raise ValueError(
                f"diagnostic_only=True forbids applied_to_score=True "
                f"and applied_to_decision=True. Got applied_to_score="
                f"{getattr(event, 'applied_to_score', None)}, applied_to_decision="
                f"{getattr(event, 'applied_to_decision', None)}"
            )

    # 7) Metadata should NOT contain contract fields (هم‌چنان enforce می‌شود)
    overlap = FORMAL_FIELDS & set(event.metadata.keys())
    if overlap:
        raise ValueError(
            f"metadata contains contract fields (should be moved out): {sorted(overlap)}"
        )


# =====================================================================
# FactorRegistry
# =====================================================================

