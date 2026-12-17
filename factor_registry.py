"""
Factor Registry – Execution Governance Layer

نسخه v1.28 (F‑39 Deprecation + F‑23 Strict Schema Option)

تغییرات نسبت به v1.25:
- F‑39: افزودن DeprecationWarning به متد register() برای هدایت Callers
  به استفاده از register_pending() + mark_applied().
- F‑39 (تأیید): mark_applied() همچنان re-check dedup را انجام می‌دهد.
- F‑23: افزودن پرچم ماژولی STRICT_SCHEMA:
    * اگر False (پیش‌فرض): auto-migration با هشدار (backward compat)
    * اگر True: auto-migration به ValueError تبدیل می‌شود
  برای محیط‌های Development/CI که می‌خواهند Schema را سختگیرانه enforce کنند.
- F‑23: افزودن شمارندهٔ ماژولی _MIGRATION_COUNT و تابع get_migration_count()
  برای پیگیری تعداد auto-migration‌های رخ‌داده.
- F‑40: MODULE_VERSION = "v1.27".
- حفظ کامل Schema رسمی F‑41، Legacy Compatibility F‑43، و auto-migration.

تضمین می‌کند که هیچ Effectی بدون ثبت و بررسی Dedup اعمال نشود.

Governance Invariant:
    ONE EFFECT → ONE OWNER → ONE DEDUP → ONE APPLICATION

Schema Contract (F‑41):
    FactorEvent دارای فیلدهای رسمی برای Audit است؛ metadata فقط برای
    فیلدهای experimental/free-form استفاده می‌شود.
"""

import uuid
import logging
import warnings
import numpy as np
from datetime import datetime
from typing import Dict, List, Optional, Any

from deduplication_engine import DeduplicationEngine
from effect_ledger import EffectLedger

# F‑45: FactorEvent, validate_factor_event and schema constants moved to contracts
from contracts import (
    FactorEvent,
    validate_factor_event,
    STRICT_SCHEMA,
    get_migration_count,
    reset_migration_count,
    set_strict_schema,
    REQUIRED_FIELDS,
    FORMAL_FIELDS,
    CONTRACT_FIELDS,
    VALID_ROLES,
    VALID_DIRECTIONS,
    VALID_SEVERITIES,
    VALID_CHANNELS,
    _DUPLICATE_REASONS,
    _to_native,
)

logger = logging.getLogger(__name__)

# ✅ F‑40: نسخه خود این فایل
MODULE_VERSION = "v1.29"  # Patch11: internal callers use explicit pending/apply flow

# =====================================================================
# ✅ F‑23: Strict Schema Flag
# =====================================================================
# اگر True شود: auto-migration از metadata → formal fields به ValueError تبدیل می‌شود.
# پیش‌فرض False برای backward compatibility.
# در Development/CI می‌توان این را True کرد تا Schema سختگیرانه enforce شود.
# F‑45: FactorEvent + schema constants moved to contracts.py.
# See contracts.py for definitions.


class FactorRegistry:
    """ثبت‌کنندهٔ مرکزی Factorها با Enforcement کامل Dedup."""

    def __init__(
        self,
        dedup_engine: Optional[DeduplicationEngine] = None,
        effect_ledger: Optional[EffectLedger] = None,
        runtime_collector: Optional[Any] = None,
    ):
        self.dedup_engine = dedup_engine if dedup_engine is not None else DeduplicationEngine()
        self.effect_ledger = effect_ledger if effect_ledger is not None else EffectLedger()
        self.runtime_collector = runtime_collector

        self._pending_factors: List[FactorEvent] = []
        self._applied_factors: List[FactorEvent] = []
        self._rejected_factors: List[FactorEvent] = []

        self.analyzer_field_to_root_cause: Dict[str, str] = {}

    # -----------------------------------------------------------------
    # Runtime Observability
    # -----------------------------------------------------------------
    def _record_runtime(self, category: str, event: str, details: dict) -> None:
        if self.runtime_collector and hasattr(self.runtime_collector, 'add_observation'):
            try:
                self.runtime_collector.add_observation(
                    category=category, event=event, details=details
                )
            except Exception as e:
                logger.warning(f"Failed to record runtime observation: {e}")

    # -----------------------------------------------------------------
    # Lookup Helpers
    # -----------------------------------------------------------------
    def _find_pending(self, trace_id: str) -> Optional[FactorEvent]:
        for event in self._pending_factors:
            if event.trace_id == trace_id:
                return event
        return None

    def _find_pending_by_key(self, factor_event: FactorEvent) -> Optional[FactorEvent]:
        key = factor_event.governance_key()
        for p in self._pending_factors:
            if p.governance_key() == key:
                return p
        return None

    # -----------------------------------------------------------------
    # Core Governance: register_pending
    # -----------------------------------------------------------------
    def register_pending(self, factor_event: FactorEvent) -> str:
        """
        ثبت FactorEvent به‌عنوان pending.
        پیش از ثبت، سه چک انجام می‌شود:
            0. validate_factor_event (Schema Contract)
            1. Dedup Engine (نسبت به Appliedهای قبلی)
            2. _find_pending_by_key (نسبت به Pendingهای فعلی)
        """
        # 0) Schema Validation
        validate_factor_event(factor_event)

        # 1) چک Dedup
        if self.dedup_engine and not self.dedup_engine.is_allowed(factor_event):
            factor_event.status = "rejected"
            factor_event.metadata['reject_reason'] = "duplicate"
            self._rejected_factors.append(factor_event)
            if self.effect_ledger:
                self.effect_ledger.record_factor_event(factor_event)
            self._record_runtime(
                category="factor", event="rejected_duplicate",
                details=factor_event.to_dict(),
            )
            logger.warning(
                f"FactorEvent {factor_event.trace_id} به دلیل تکراری بودن (dedup) رد شد."
            )
            return factor_event.trace_id

        # 2) چک تکرار در Pending
        existing = self._find_pending_by_key(factor_event)
        if existing is not None:
            factor_event.status = "rejected"
            factor_event.metadata['reject_reason'] = "already_pending"
            factor_event.metadata['conflicting_trace_id'] = existing.trace_id
            self._rejected_factors.append(factor_event)
            if self.effect_ledger:
                self.effect_ledger.record_factor_event(factor_event)
            self._record_runtime(
                category="factor", event="rejected_already_pending",
                details=factor_event.to_dict(),
            )
            logger.warning(
                f"FactorEvent {factor_event.trace_id} به دلیل وجود نسخهٔ "
                f"pending قبلی ({existing.trace_id}) رد شد."
            )
            return factor_event.trace_id

        # 3) پذیرش به‌عنوان Pending
        factor_event.status = "pending"
        self._pending_factors.append(factor_event)
        self._record_runtime(
            category="factor", event="registered_pending",
            details=factor_event.to_dict(),
        )
        logger.debug(f"FactorEvent {factor_event.trace_id} ثبت شد به‌عنوان pending.")
        return factor_event.trace_id

    # -----------------------------------------------------------------
    # Core Governance: mark_applied
    # -----------------------------------------------------------------
    def mark_applied(self, trace_id: str) -> None:
        """
        انتقال FactorEvent از pending → applied.
        ✅ F‑39 (تأیید): چک نهایی Dedup به‌عنوان Fail‑Safe.
        """
        factor_event = self._find_pending(trace_id)
        if factor_event is None:
            raise ValueError(
                f"FactorEvent با trace_id={trace_id} در لیست pending یافت نشد."
            )

        # ✅ F‑39: Fail-Safe — چک نهایی Dedup
        if self.dedup_engine and not self.dedup_engine.is_allowed(factor_event):
            factor_event.status = "rejected"
            factor_event.metadata['reject_reason'] = "duplicate_at_apply"
            self._pending_factors.remove(factor_event)
            self._rejected_factors.append(factor_event)
            if self.effect_ledger:
                self.effect_ledger.record_factor_event(factor_event)
            self._record_runtime(
                category="factor", event="rejected_at_apply",
                details=factor_event.to_dict(),
            )
            logger.warning(
                f"FactorEvent {trace_id} در لحظهٔ Apply رد شد (Dedup Fail‑Safe)."
            )
            return

        # اعمال اثر — ثبت applied_impact اگر تعیین نشده بود
        if factor_event.applied_impact is None:
            factor_event.applied_impact = factor_event.effect
        if factor_event.raw_impact is None:
            factor_event.raw_impact = factor_event.effect

        factor_event.status = "applied"
        self._pending_factors.remove(factor_event)
        self._applied_factors.append(factor_event)
        self.dedup_engine.mark_applied(factor_event)
        if self.effect_ledger:
            self.effect_ledger.record_factor_event(factor_event)
        self._record_runtime(
            category="factor", event="applied",
            details=factor_event.to_dict(),
        )
        logger.info(f"FactorEvent {trace_id} اعمال شد و ثبت گردید.")

    def mark_rejected(self, trace_id: str, reason: str = "manual") -> None:
        factor_event = self._find_pending(trace_id)
        if factor_event is None:
            raise ValueError(
                f"FactorEvent با trace_id={trace_id} در لیست pending یافت نشد."
            )
        factor_event.status = "rejected"
        factor_event.metadata['reject_reason'] = reason
        self._pending_factors.remove(factor_event)
        self._rejected_factors.append(factor_event)
        self.dedup_engine.mark_rejected(factor_event, reason)
        if self.effect_ledger:
            self.effect_ledger.record_factor_event(factor_event)
        self._record_runtime(
            category="factor", event="rejected_manual",
            details=factor_event.to_dict(),
        )
        logger.info(f"FactorEvent {trace_id} رد شد: {reason}")

    # -----------------------------------------------------------------
    # Immediate registration helper (same semantics as legacy register)
    # -----------------------------------------------------------------
    def _register_and_apply(self, factor_event: FactorEvent) -> str:
        """Register pending, then apply only if dedup did not reject it."""
        trace_id = self.register_pending(factor_event)
        if factor_event.status != "rejected":
            self.mark_applied(trace_id)
        return trace_id

    # -----------------------------------------------------------------
    # Legacy Compatibility: register() — ✅ F‑39: DeprecationWarning
    # -----------------------------------------------------------------
    def register(self, factor_event: FactorEvent) -> str:
        """
        DEPRECATED (F‑39): Use register_pending() + mark_applied() instead.

        این متد همچنان از Dedup عبور می‌کند (register_pending + mark_applied)
        اما به‌عنوان legacy در نظر گرفته می‌شود و DeprecationWarning می‌دهد.

        برای کد جدید همیشه استفاده کنید:
            trace_id = registry.register_pending(event)
            if event.status != "rejected":
                registry.mark_applied(trace_id)
        """
        warnings.warn(
            "FactorRegistry.register() is deprecated. "
            "Use register_pending() + mark_applied() for proper dedup enforcement.",
            DeprecationWarning,
            stacklevel=2,
        )

        # ✅ مسیر صحیح — همچنان Dedup را اجبار می‌کند
        return self._register_and_apply(factor_event)

    def register_factor_event(
        self,
        factor_id: str,
        effect: float,
        dedup_group_id: str,
        owner: str = "unknown",
        metadata: Optional[Dict[str, Any]] = None,
        channel: Optional[str] = None,
        allowed: bool = True,
        status: Optional[str] = None,
        role: Optional[str] = None,
        **kwargs,
    ) -> str:
        """
        Compatibility method (F‑43 Legacy Fix):
            - factor_id → factor_name
            - dedup_group_id → dedup_group
            - پارامترهای صریح allowed/status/role
            - استخراج خودکار فیلدهای رسمی (FIELDS) از kwargs و metadata
              قبل از ساخت FactorEvent → جلوگیری از auto-migration warning.

        اگر allowed=False یا status='rejected' داده شود، Effect ثبت و سپس
        بلافاصله رد می‌شود (بدون اعمال عددی).
        """
        metadata = dict(metadata) if metadata else {}

        # ✅ F‑43 Legacy Fix: پارامترهای رسمی را از kwargs جدا کن
        formal_kwargs: Dict[str, Any] = {}
        for key in list(kwargs.keys()):
            if key in FORMAL_FIELDS:
                formal_kwargs[key] = kwargs.pop(key)

        # channel: از پارامتر صریح، سپس metadata، سپس kwargs، سپس unknown
        if channel is None:
            channel = metadata.pop('channel', kwargs.pop('channel', 'unknown'))
        else:
            metadata.pop('channel', None)
            kwargs.pop('channel', None)

        # status از kwargs (اگر کسی آن را به این شکل فرستاده باشد)
        if status is None:
            status = kwargs.pop('status', None)
        else:
            kwargs.pop('status', None)

        # role: پارامتر صریح wins، سپس formal_kwargs، سپس default
        if role is None:
            role = formal_kwargs.pop('role', 'decision_grade')
        else:
            formal_kwargs.pop('role', None)

        # هر remaining kwarg به metadata می‌رود
        if kwargs:
            metadata.update(kwargs)

        # ✅ ساخت FactorEvent با فیلدهای رسمی جداگانه (بدون auto-migration)
        factor_event = FactorEvent(
            factor_name=factor_id,
            channel=channel,
            owner=owner,
            effect=float(effect),
            dedup_group=dedup_group_id,
            role=role,
            metadata=metadata,
            **formal_kwargs,
        )

        # اگر caller خواسته بود که rejected شود
        if status == 'rejected' or not allowed:
            trace_id = self.register_pending(factor_event)
            # اگر توسط dedup رد نشد، ما به‌صورت صریح رد می‌کنیم
            if factor_event.status != 'rejected':
                reject_reason = metadata.get('reject_reason', 'legacy_disallowed')
                self.mark_rejected(trace_id, reason=reject_reason)
            return trace_id

        # مسیر عادی: register (pending + applied)
        return self._register_and_apply(factor_event)

    # -----------------------------------------------------------------
    # Helper registration methods (backward compatibility)
    # -----------------------------------------------------------------
    def register_trend_signal(self, signal_name: str, signal_value: float,
                              **kwargs) -> str:
        # ✅ Patch 6: Trend signals نباید effect عددی داشته باشند
        # صرفاً observation ثبت می‌شود، نه numeric effect
        event = FactorEvent(
            factor_name=signal_name, channel="trend", owner="Pipeline",
            effect=0.0,                       # ← صریحاً صفر
            dedup_group=f"trend_{signal_name}",
            role="informational",             # ← نه decision_grade
            diagnostic_only=True,             # ← تشخیصی
            **kwargs,
        )
        return self._register_and_apply(event)

    def register_risk_component(
        self, component_name: str, value: Optional[float] = None, **kwargs
    ) -> str:
        if value is None:
            for key in ('score', 'effect', 'risk_score', 'value'):
                if key in kwargs and isinstance(kwargs[key], (int, float)):
                    value = kwargs.pop(key)
                    break
            if value is None:
                value = 0.0
        event = FactorEvent(
            factor_name=component_name, channel="risk", owner="RiskEngine",
            effect=value, dedup_group=f"risk_{component_name}", **kwargs,
        )
        return self._register_and_apply(event)

    def register_analyzer_contribution(
        self, field: str, module: str, contribution: float,
        dedup_group: Optional[str] = None, **kwargs,
    ) -> str:
        event = FactorEvent(
            factor_name=f"analyzer_{field}", channel="analyzer", owner=module,
            effect=contribution,
            dedup_group=dedup_group or f"analyzer_{field}",
            **kwargs,
        )
        return self.register(event)

    def register_flag_impact(
        self, flag_name: str, effect_value: float,
        dedup_group: Optional[str] = None, **kwargs,
    ) -> str:
        event = FactorEvent(
            factor_name=flag_name, channel="flag", owner="Pipeline",
            effect=effect_value,
            dedup_group=dedup_group or f"flag_{flag_name}",
            **kwargs,
        )
        return self.register(event)

    def register_risk_factor(
        self, risk_component: str, effect_value: float,
        dedup_group: Optional[str] = None, **kwargs,
    ) -> str:
        event = FactorEvent(
            factor_name=f"risk_{risk_component}", channel="risk", owner="RiskEngine",
            effect=effect_value,
            dedup_group=dedup_group or f"risk_{risk_component}",
            **kwargs,
        )
        return self.register(event)

    def register_interaction_effect(
        self, interaction_name: str, effect_value: float,
        dedup_group: Optional[str] = None, **kwargs,
    ) -> str:
        event = FactorEvent(
            factor_name=interaction_name, channel="interaction",
            owner="InteractionEngine", effect=effect_value,
            dedup_group=dedup_group or f"interaction_{interaction_name}",
            **kwargs,
        )
        return self.register(event)

    def register_growth_recovery_effect(
        self, effect_value: float,
        dedup_group: str = "growth_recovery", **kwargs,
    ) -> str:
        event = FactorEvent(
            factor_name="growth_recovery", channel="growth_recovery",
            owner="Pipeline", effect=effect_value,
            dedup_group=dedup_group, **kwargs,
        )
        return self.register(event)

    def register_opportunity_booster_effect(
        self, effect_value: float,
        dedup_group: str = "opportunity_booster", **kwargs,
    ) -> str:
        event = FactorEvent(
            factor_name="opportunity_booster", channel="opportunity",
            owner="Pipeline", effect=effect_value,
            dedup_group=dedup_group, **kwargs,
        )
        return self.register(event)

    def register_data_consistency(self, *args, **kwargs) -> str:
        field_name = kwargs.pop('field_name', None) or (args[0] if args else 'data_consistency')
        effect_value = kwargs.pop('effect_value', None) or (args[1] if len(args) > 1 else 0.0)
        dedup_group = kwargs.pop('dedup_group', 'data_consistency')
        if effect_value == 0.0:
            for key in ('value', 'effect', 'score'):
                if key in kwargs and isinstance(kwargs[key], (int, float)):
                    effect_value = kwargs.pop(key)
                    break
        event = FactorEvent(
            factor_name=str(field_name), channel="data_consistency",
            owner="Pipeline", effect=float(effect_value),
            dedup_group=dedup_group, **kwargs,
        )
        return self.register(event)

    # -----------------------------------------------------------------
    # Summary & Reporting
    # -----------------------------------------------------------------
    def _compute_effect_summary(self) -> Dict[str, Any]:
        applied_events = self._applied_factors.copy()
        duplicate_rejections = [
            e for e in self._rejected_factors
            if e.metadata.get('reject_reason') in _DUPLICATE_REASONS
        ]
        manual_rejections = [
            e for e in self._rejected_factors
            if e.metadata.get('reject_reason') not in _DUPLICATE_REASONS
        ]

        def safe_float(value):
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0

        total_applied_effect = sum(safe_float(e.effect) for e in applied_events)
        raw_total_delta = total_applied_effect + sum(
            safe_float(e.effect) for e in duplicate_rejections
        )
        dedup_total_delta = total_applied_effect

        return {
            "total_applied_effect": _to_native(total_applied_effect),
            "total_effect": _to_native(total_applied_effect),
            "raw_total_delta": _to_native(raw_total_delta),
            "dedup_total_delta": _to_native(dedup_total_delta),
            "applied_count": len(applied_events),
            "rejected_duplicate_count": len(duplicate_rejections),
            "rejected_manual_count": len(manual_rejections),
            "applied_factors": [e.to_dict() for e in applied_events],
            "rejected_duplicates": [e.to_dict() for e in duplicate_rejections],
        }

    def get_final_applied_effects(self) -> Dict[str, Any]:
        return self._compute_effect_summary()

    def get_effect_summary(self) -> Dict[str, Any]:
        return self._compute_effect_summary()

    def get_effect_summary_dict(self) -> Dict[str, Any]:
        return self._compute_effect_summary()

    def get_dedup_report(self) -> Dict[str, Any]:
        duplicate_rejections = [
            e.to_dict() for e in self._rejected_factors
            if e.metadata.get('reject_reason') in _DUPLICATE_REASONS
        ]
        return {
            "dedup_engine_summary": (
                self.dedup_engine.get_summary()
                if hasattr(self.dedup_engine, 'get_summary') else {}
            ),
            "applied_count": len(self._applied_factors),
            "rejected_duplicate_count": len(duplicate_rejections),
            "rejected_manual_count": len(self._rejected_factors) - len(duplicate_rejections),
            "rejected_duplicates": duplicate_rejections,
            "applied_factors": [e.to_dict() for e in self._applied_factors],
        }

    def get_applied_factors(self) -> list:
        return [f.to_dict() for f in self._applied_factors]

    def get_rejected_factors(self) -> list:
        return [f.to_dict() for f in self._rejected_factors]

    def get_summary(self) -> Dict[str, Any]:
        total_applied_effect = sum(_to_native(e.effect) for e in self._applied_factors)
        total_rejected_effect = sum(_to_native(e.effect) for e in self._rejected_factors)

        # PATCH-18: role-based separation (ISSUE-19/35)
        # FactorRegistry only contains effects that went through
        # register_pending + mark_applied (i.e. decision-grade by contract).
        # Diagnostic effects (classification labels, structural gates)
        # bypass FactorRegistry and go directly to RuntimeEvidenceCollector.
        applied_decision_grade = sum(
            1 for e in self._applied_factors
            if getattr(e, 'role', 'decision_grade') == 'decision_grade'
        )
        applied_diagnostic = sum(
            1 for e in self._applied_factors
            if getattr(e, 'role', 'decision_grade') != 'decision_grade'
        )

        return {
            "pending_count": len(self._pending_factors),
            "applied_count": len(self._applied_factors),
            "rejected_count": len(self._rejected_factors),
            "applied_decision_grade_count": applied_decision_grade,
            "applied_diagnostic_count": applied_diagnostic,
            "total_effect": _to_native(total_applied_effect),
            "total_applied_effect": _to_native(total_applied_effect),
            "total_rejected_effect": _to_native(total_rejected_effect),
        }

    def get_audit_report(self) -> Dict[str, Any]:
        return {
            "summary": self.get_summary(),
            "applied_factors": self.get_applied_factors(),
            "rejected_factors": self.get_rejected_factors(),
            "pending_factors": [e.to_dict() for e in self._pending_factors],
            "analyzer_field_to_root_cause": self.analyzer_field_to_root_cause,
            "dedup_engine": (
                self.dedup_engine.get_summary()
                if hasattr(self.dedup_engine, 'get_summary') else {}
            ),
        }

    def has_pending_factors(self) -> bool:
        return len(self._pending_factors) > 0

    def clear_all(self) -> None:
        self._pending_factors.clear()
        self._applied_factors.clear()
        self._rejected_factors.clear()