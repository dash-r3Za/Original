# deduplication_engine.py (v3.19.0 – ARCH-010: Canonical reset API + F-40 MODULE_VERSION)
"""
جلوگیری از جریمه مضاعف بر اساس Factorهای بنیادی – نسخه ۳.۱۷.۰

اصلاحات این نسخه:
- افزودن فاکتورهای روند (Trend State) به DedupFactor
- افزودن منبع 'trend' به تنظیمات source
- افزودن کلاس DeduplicationEngine برای هماهنگی با FactorRegistry و EffectLedger
- حفظ تمام قابلیت‌های نسخه ۳.۱۶.۴ (P0-DD-001 و غیره)
"""

from __future__ import annotations  # ← اضافه شد

import copy
import math
import logging
import threading
from enum import Enum
from typing import List, Dict, Any, Optional, Set, TYPE_CHECKING

from core_base import ConfigManager

# Import کلاس EffectLedger برای استفاده در DeduplicationEngine
from effect_ledger import EffectLedger

# O-72 FIX (app35): FactorEvent type hint requires explicit import for
# IDE/refactor safety. TYPE_CHECKING guard avoids circular import with
# factor_registry.py (which imports deduplication_engine).
if TYPE_CHECKING:
    from factor_registry import FactorEvent

logger = logging.getLogger(__name__)

# F-40: module version for build_module_versions()
MODULE_VERSION = "v3.19.0"


class DedupFactor(Enum):
    """عوامل بنیادی برای گروه‌بندی جریمه‌ها"""
    CAPITAL_STRUCTURE_DEBT = "capital_structure_debt"
    CAPITAL_STRUCTURE_SERVICE = "capital_structure_service"
    EARNINGS_QUALITY = "earnings_quality"
    VALUATION_RISK = "valuation_risk"
    PRICE_DIVERGENCE = "price_divergence"
    DIVIDEND_SUSTAINABILITY = "dividend_sustainability"
    GROWTH_QUALITY = "growth_quality"
    GROWTH_QUALITY_VOLUME = "growth_quality_volume"
    DATA_CONSISTENCY = "data_consistency"
    OPERATING_CASHFLOW = "operating_cashflow"
    DATA_ANOMALY = "data_anomaly"
    INVENTORY_HEALTH = "inventory_health"

    # ✅ عوامل روند جدید
    MOMENTUM_PERSISTENCE = "momentum_persistence"
    MOMENTUM_TREND = "momentum_trend"
    REVENUE_TREND = "revenue_trend"
    CASHFLOW_TREND = "cashflow_trend"
    DEBT_TREND = "debt_trend"
    MARGIN_STABILITY = "margin_stability"
    INVENTORY_TREND = "inventory_trend"
    VALUATION_TREND = "valuation_trend"
    ROE_TREND = "roe_trend"
    DIVIDEND_TREND = "dividend_trend"


class SeverityLevel(Enum):
    CRITICAL = 4
    HIGH = 3
    MAJOR = 2
    MINOR = 1
    INFO = 0


VALID_DEDUP_STATUS = {'candidate', 'confirmed'}
# app17: FactorBasedDeduplicator removed (was ~300 lines)
class DeduplicationEngine:
    """
    دروازه‌بان جلوگیری از Double Counting در معماری جدید Governance.
    این کلاس به‌صورت پیش‌از اعمال Factor بررسی می‌کند که آیا FactorEvent مجاز است یا خیر.
    """

    def __init__(self, effect_ledger: Optional[EffectLedger] = None):
        self.effect_ledger = effect_ledger
        self._applied_dedup_keys: Set[str] = set()   # مجموعه کلیدهای dedup اعمال‌شده
        self._rejected_events: List[FactorEvent] = []
        self._applied_events: List[FactorEvent] = []
        self._runtime_collector = None   # اختیاری: برای ثبت رویدادها در EvidenceCollector
        self._scope_id: str = "default"  # F1-3a: dedup scope (per-symbol)
        self._lock = threading.Lock()    # D-5: thread-safe check-and-set

    def reset(self, scope_id: str = "default") -> None:
        """
        ARCH-010: Canonical reset API.

        Clears all internal state so the engine can be safely reused
        across symbols in the same pipeline process. Called by
        pipeline._reset_dedup_engine() at the start of each run.

        This replaces the fragile hasattr cascade that previously
        tried reset/clear/_seen/seen and finally fell back to
        constructing a fresh instance.
        """
        with self._lock:
            self._scope_id = scope_id
            n_keys = len(self._applied_dedup_keys)
            n_applied = len(self._applied_events)
            n_rejected = len(self._rejected_events)
            self._applied_dedup_keys.clear()
            self._applied_events.clear()
            self._rejected_events.clear()
        logger.debug(
            "DeduplicationEngine.reset(): cleared %d keys, %d applied, %d rejected.",
            n_keys, n_applied, n_rejected,
        )

    def set_runtime_collector(self, collector) -> None:
        """
        اتصال یک RuntimeEvidenceCollector برای ثبت رویدادهای dedup (مجاز/رد).
        """
        self._runtime_collector = collector

    def is_allowed(self, factor_event: FactorEvent) -> bool:
        """
        تعیین می‌کند که آیا FactorEvent بر اساس قوانین deduplication مجاز به اعمال است یا خیر.
        """
        # ایجاد کلید dedup بر اساس گروه و مالک (و factor_name)
        dedup_key = self._make_dedup_key(factor_event)

        if dedup_key in self._applied_dedup_keys:
            # قبلاً همین ترکیب اعمال شده است -> رد
            return False
        return True

    def is_allowed_by_ids(self, factor_id: str, dedup_group_id: str) -> bool:
        """
        Check if a factor with given factor_id and dedup_group_id is allowed.
        This is a compatibility method for call sites that do not construct a full FactorEvent.
        """
        # F1-3a: align with _make_dedup_key. factor_id kept for API compat, not used in key.
        dedup_key = self._build_key(dedup_group_id)
        return dedup_key not in self._applied_dedup_keys

    def _build_key(self, dedup_group: str) -> str:
        """F1-3a: canonical dedup key = {scope}:{dedup_group}."""
        return f"{self._scope_id}:{dedup_group}"

    # app17: try_register removed (was unused)
    def _make_dedup_key(self, factor_event: FactorEvent) -> str:
        """
        ساخت کلید یکتا برای تشخیص تداخل. می‌توان منطق را سفارشی کرد.
        در نسخه پایه: dedup_group + owner + factor_name
        """
        # F1-3a: dedup_group alone is the semantic key.
        # owner/factor_name are intentionally excluded to enable
        # cross-channel dedup within the same scope.
        return self._build_key(factor_event.dedup_group)

    def mark_applied(self, factor_event: FactorEvent) -> None:
        """
        ثبت FactorEvent به‌عنوان اعمال‌شده و افزودن کلید dedup به مجموعه.
        در صورت وجود EffectLedger، رویداد را در آنجا نیز ثبت می‌کند.
        """
        dedup_key = self._make_dedup_key(factor_event)
        with self._lock:
            self._applied_dedup_keys.add(dedup_key)
            self._applied_events.append(factor_event)

        if self.effect_ledger:
            self.effect_ledger.record_factor_event(factor_event)

        # ثبت رویداد در RuntimeCollector (در صورت وجود)
        if self._runtime_collector:
            self._runtime_collector.add_observation(
                category="dedup",
                event="allowed",
                details={
                    "factor_name": factor_event.factor_name,
                    "dedup_group": factor_event.dedup_group,
                    "trace_id": factor_event.trace_id
                }
            )

        logger.info(f"FactorEvent {factor_event.trace_id} (dedup_key={dedup_key}) ثبت شد به‌عنوان applied.")

    def mark_rejected(self, factor_event: FactorEvent, reason: str = "duplicate") -> None:
        """
        ثبت FactorEvent به‌عنوان رد شده با دلیل مشخص.
        در صورت وجود EffectLedger، رویداد را در آنجا نیز ثبت می‌کند.
        """
        factor_event.status = "rejected"
        factor_event.metadata['reject_reason'] = reason
        self._rejected_events.append(factor_event)

        if self.effect_ledger:
            self.effect_ledger.record_factor_event(factor_event)

        # ثبت رویداد در RuntimeCollector (در صورت وجود)
        if self._runtime_collector:
            self._runtime_collector.add_observation(
                category="dedup",
                event="rejected",
                details={
                    "factor_name": factor_event.factor_name,
                    "dedup_group": factor_event.dedup_group,
                    "trace_id": factor_event.trace_id,
                    "reject_reason": reason
                }
            )

        logger.warning(f"FactorEvent {factor_event.trace_id} رد شد: {reason}")

    def get_summary(self) -> Dict[str, Any]:
        """
        گزارش خلاصه از وضعیت dedup: تعداد applied/rejected و کلیدهای dedup اعمال‌شده.
        """
        return {
            "applied_count": len(self._applied_events),
            "rejected_count": len(self._rejected_events),
            "applied_dedup_keys": list(self._applied_dedup_keys),
        }