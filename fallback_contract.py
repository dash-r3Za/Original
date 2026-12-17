# fallback_contract.py
"""
FIS Fallback Contract
=====================

مالک رسمی قراردادهای Fallback در زنجیره FIS.

اصول طراحی:
- Fallback جایگزین Input-as-Truth نیست؛ فقط وقتی یک لایه طبق قرارداد خود
  نیاز به مقدار جایگزین دارد ثبت می‌شود.
- استفاده از fallback به‌خودی‌خود نباید score را تغییر دهد.
- هر اثر عددی باید صریحاً با numeric_effect ثبت شود؛ این قرارداد خودش آن
  اثر را روی score اعمال نمی‌کند.
- اثر اصلی fallback در این نسخه، provenance + audit + reliability governance است.
- trace_id برای ردیابی یک رخداد مشخص است و در deterministic output وارد score نمی‌شود.
- metadata/context برای نگهداری اطلاعات رابطه‌ای مانند field_name، config_key،
  threshold و original_value است و در محاسبه score دخالت ندارد.

این ماژول عمداً مستقل از pipeline / score_engine / decision_contract است تا
Fallback بتواند در لایه‌های پایین‌تر بدون ایجاد cycle ثبت شود.
"""

from __future__ import annotations

import logging
import math
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from numbers import Real
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

MODULE_VERSION = "v1.0.1"  # app26: F-109 (NaN→None)
CONTRACT_NAME = "FIS_FALLBACK_CONTRACT"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(float(value))


def _json_safe(value: Any) -> Any:
    """Best-effort serialization without changing the semantic value in memory."""
    if value is None or isinstance(value, (str, int, float, bool)):
        if isinstance(value, float) and not math.isfinite(value):
            # F-109 (app26): None (JSON null), not str('nan')/'inf'.
            # String form was ambiguous; None is unambiguously 'missing'.
            return None
        return value
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    try:
        return value.item()  # numpy scalar
    except Exception:
        return str(value)


@dataclass
class FallbackContract:
    """Canonical, auditable representation of one fallback event."""

    fallback_id: str
    reason: str
    source: str
    default_value: Any

    # Reliability governance. 0 means no reliability penalty; 1 means full loss.
    reliability_penalty: float = 0.0

    # Explicit numeric effect only. None means "no numeric effect declared".
    # The contract NEVER applies this value to a score by itself.
    numeric_effect: Optional[float] = None

    # Provenance / relationship context.
    original_value: Any = None
    field_name: Optional[str] = None
    config_key: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    # Runtime provenance.
    trace_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    created_at: str = field(default_factory=_utc_now)
    contract_name: str = CONTRACT_NAME
    contract_version: str = MODULE_VERSION

    # Semantic marker: fallback itself is not a score modifier.
    score_effect_applied: bool = False

    # ✅ C-7: explicit impact semantics for consumers.
    # These are policy markers, not score mutations. The contract itself
    # NEVER applies them; consumers (SmartDataManager, analyzers) read
    # them to decide their behavior.
    score_impact: float = 0.0            # declared magnitude; 0 = no effect
    triggers_anomaly_flag: bool = False  # should consumer emit DATA_ANOMALY?
    suppress_field: bool = False         # should consumer exclude from scoring?

    def __post_init__(self) -> None:
        self.fallback_id = str(self.fallback_id).strip()
        self.reason = str(self.reason).strip()
        self.source = str(self.source).strip()

        if not self.fallback_id:
            raise ValueError("fallback_id must not be empty")
        if not self.reason:
            raise ValueError("reason must not be empty")
        if not self.source:
            raise ValueError("source must not be empty")

        try:
            self.reliability_penalty = float(self.reliability_penalty)
        except (TypeError, ValueError) as exc:
            raise ValueError("reliability_penalty must be numeric") from exc

        if not math.isfinite(self.reliability_penalty):
            raise ValueError("reliability_penalty must be finite")
        self.reliability_penalty = max(0.0, min(1.0, self.reliability_penalty))

        if self.numeric_effect is not None:
            if not _is_finite_number(self.numeric_effect):
                raise ValueError("numeric_effect must be a finite number or None")
            self.numeric_effect = float(self.numeric_effect)

        if not isinstance(self.metadata, dict):
            self.metadata = {"value": self.metadata}

        # ✅ C-7: validate impact semantics
        if not _is_finite_number(self.score_impact):
            raise ValueError("score_impact must be a finite number")
        self.score_impact = float(self.score_impact)
        self.triggers_anomaly_flag = bool(self.triggers_anomaly_flag)
        self.suppress_field = bool(self.suppress_field)

    @property
    def reliability_factor(self) -> float:
        """Remaining reliability after the declared fallback penalty."""
        return max(0.0, 1.0 - self.reliability_penalty)

    @property
    def has_numeric_effect(self) -> bool:
        return self.numeric_effect is not None

    @property
    def audit_key(self) -> str:
        return f"{self.fallback_id}:{self.trace_id}"

    def validate(self) -> List[str]:
        errors: List[str] = []
        if not self.fallback_id:
            errors.append("fallback_id is empty")
        if not self.reason:
            errors.append(f"{self.fallback_id}: reason is empty")
        if not self.source:
            errors.append(f"{self.fallback_id}: source is empty")
        if not 0.0 <= self.reliability_penalty <= 1.0:
            errors.append(f"{self.fallback_id}: reliability_penalty outside [0,1]")
        if self.numeric_effect is not None and not _is_finite_number(self.numeric_effect):
            errors.append(f"{self.fallback_id}: numeric_effect is not finite")
        if self.score_effect_applied:
            errors.append(
                f"{self.fallback_id}: score_effect_applied must remain False at contract creation; "
                "fallback_contract does not mutate score"
            )
        return errors

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["reliability_factor"] = self.reliability_factor
        data["has_numeric_effect"] = self.has_numeric_effect
        data["audit_key"] = self.audit_key
        # Keep arbitrary contextual relations visible to audit consumers.
        if self.metadata:
            data["metadata"] = _json_safe(self.metadata)
        data["default_value"] = _json_safe(self.default_value)
        data["original_value"] = _json_safe(self.original_value)
        return data


def create_fallback(
    fallback_id: str,
    reason: str,
    source: str,
    default_value: Any,
    reliability_penalty: float = 0.0,
    numeric_effect: Optional[float] = None,
    **context: Any,
) -> FallbackContract:
    """Create one canonical FallbackContract.

    Extra keyword arguments are deliberately preserved as metadata so existing
    callers can attach domain-specific lineage without coupling this contract
    to analyzers or configuration schemas.
    """
    known = {
        "original_value": context.pop("original_value", None),
        "field_name": context.pop("field_name", None),
        "config_key": context.pop("config_key", None),
        # ✅ C-7: explicit impact semantics
        "score_impact": context.pop("score_impact", 0.0),
        "triggers_anomaly_flag": context.pop("triggers_anomaly_flag", False),
        "suppress_field": context.pop("suppress_field", False),
    }

    contract = FallbackContract(
        fallback_id=fallback_id,
        reason=reason,
        source=source,
        default_value=default_value,
        reliability_penalty=reliability_penalty,
        numeric_effect=numeric_effect,
        metadata=context,
        **known,
    )

    errors = contract.validate()
    if errors:
        raise ValueError("Invalid FallbackContract: " + "; ".join(errors))
    return contract


def format_fallback_for_audit(fallback: Optional[FallbackContract]) -> Dict[str, Any]:
    """Return the canonical audit representation used by analyzer traces."""
    if fallback is None:
        return {}
    if not isinstance(fallback, FallbackContract):
        raise TypeError("format_fallback_for_audit expects FallbackContract")

    return {
        "contract": fallback.contract_name,
        "contract_version": fallback.contract_version,
        "fallback_id": fallback.fallback_id,
        "trace_id": fallback.trace_id,
        "reason": fallback.reason,
        "source": fallback.source,
        "field_name": fallback.field_name,
        "config_key": fallback.config_key,
        "original_value": _json_safe(fallback.original_value),
        "default_value": _json_safe(fallback.default_value),
        "reliability_penalty": fallback.reliability_penalty,
        "reliability_factor": fallback.reliability_factor,
        "numeric_effect": fallback.numeric_effect,
        "has_numeric_effect": fallback.has_numeric_effect,
        "score_effect_applied": False,
        # ✅ C-7: explicit impact semantics in audit output
        "score_impact": fallback.score_impact,
        "triggers_anomaly_flag": fallback.triggers_anomaly_flag,
        "suppress_field": fallback.suppress_field,
        "metadata": _json_safe(fallback.metadata),
        "created_at": fallback.created_at,
    }


def record_fallback(runtime_collector: Any, fallback: Optional[FallbackContract]) -> Optional[str]:
    """Register fallback in RuntimeEvidenceCollector without altering score.

    The helper is intentionally duck-typed to keep fallback_contract independent
    from runtime_evidence_collector and prevent an import cycle.
    """
    if fallback is None:
        return None
    if not isinstance(fallback, FallbackContract):
        raise TypeError("record_fallback expects FallbackContract")

    if runtime_collector is None:
        return fallback.trace_id

    # A lightweight canonical collection is useful to pipeline/audit code that
    # accesses collector.fallbacks directly. Never replace an existing list.
    try:
        fallbacks = getattr(runtime_collector, "fallbacks", None)
        if not isinstance(fallbacks, list):
            fallbacks = []
            setattr(runtime_collector, "fallbacks", fallbacks)

        if not any(
            isinstance(item, FallbackContract) and item.trace_id == fallback.trace_id
            for item in fallbacks
        ):
            fallbacks.append(fallback)
    except Exception as exc:
        logger.warning("Fallback list registration failed: %s", exc)

    # Runtime evidence is observational only; it must not mutate score/decision.
    try:
        add_observation = getattr(runtime_collector, "add_observation", None)
        if callable(add_observation):
            add_observation(
                category="fallback",
                event="fallback_applied",
                details=format_fallback_for_audit(fallback),
                trace_id=fallback.trace_id,
                source_location=fallback.source,
            )
    except Exception as exc:
        # ✅ PATCH-72a (Cycle 2, F-06): ارتقا از WARNING به ERROR.
        # دلیل: خرابی governance در محیط production باید قابل مشاهده باشد.
        # توجه: عمداً re-raise نمی‌کنیم چون این مسیر best-effort است
        # (registration در fallbacks list قبلاً موفق شده).
        # مرجع: ممیزی Cycle 2 — F-06 (Silent governance exceptions).
        logger.error(
            "GOVERNANCE_DEGRADATION: record_fallback observation failed "
            "(fallback_id=%s, source=%s, trace_id=%s): %s",
            fallback.fallback_id,
            fallback.source,
            fallback.trace_id,
            exc,
        )

    return fallback.trace_id


__all__ = [
    "MODULE_VERSION",
    "CONTRACT_NAME",
    "FallbackContract",
    "create_fallback",
    "record_fallback",
    "format_fallback_for_audit",
]
