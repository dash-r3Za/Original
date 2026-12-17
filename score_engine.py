# score_engine.py (v2.14.1 – F‑33 Runtime-Resolved Scoring Method + F‑26 MODULE_VERSION)
"""
موتور امتیازدهی مرکزی (ScoreEngine) – نسخه ۲.۱۴

اصلاحات این نسخه (v2.14):
- F‑26: افزودن MODULE_VERSION = "v2.14.1" برای build_module_versions().
- F‑33: Runtime-Resolved Scoring Method:
    * ثبت منبع انتخاب Method (`explicit_argument` vs `config`) در __init__.
    * ثبت Observation در runtime_collector هنگام init (اگر در دسترس باشد).
    * متد جدید get_scoring_method_info() برای export به runtime_manifest.
    * افزودن method_source به get_method_info() و audit_usage().
    * افزودن _method_resolution_log برای audit trail.

اصلاحات نسخه ۲.۱۳ (حفظ‌شده):
- P2-SE-001: اعتبارسنجی محدوده و نوع داده برای sigmoid_clip_range
- P2-SE-002: score() دیگر MissingRequiredDataError را به بیرون پرتاب نمی‌کند؛ None برمی‌گرداند
- P2-SE-003: _canonical_fingerprint ترتیب آرایه‌ها را حفظ می‌کند
- P2-SE-004: industry به ScoreRecord و trace اضافه شد
"""

import numpy as np
import logging
from typing import Dict, Any, Optional, List, Union, Tuple
from enum import Enum
from datetime import datetime, timezone
import threading
import uuid
import hashlib
import json

from core_base import ConfigManager, MissingRequiredDataError, FISError, make_serializable

logger = logging.getLogger(__name__)

# ✅ F‑26: نسخه خود این فایل برای build_module_versions()
# ✅ PATCH-06: همگام‌سازی با MODULE_VERSIONS_FALLBACK (v2.14.1)
# دلایل canonical بودن v2.14.1:
#   1. MODULE_VERSIONS_FALLBACK از قبل v2.14.1 دارد
#   2. changelog داخلی (F‑26) از v2.14.1 نام می‌برد
#   3. header با این تغییر همگام می‌شود
MODULE_VERSION = "v2.14.2"  # app13b: B-12 (structured log on conflict)


def _canonical_fingerprint(data: Any) -> Optional[str]:
    """ساخت fingerprint پایدار و قطعی از داده‌های تاریخی."""
    if data is None:
        return None
    try:
        if isinstance(data, dict):
            canonical = {}
            for k in sorted(data.keys()):
                v = data[k]
                if isinstance(v, (list, tuple, np.ndarray)):
                    arr = [float(x) for x in v if np.isfinite(float(x))]
                    canonical[str(k)] = arr
                else:
                    canonical[str(k)] = float(v) if np.isfinite(float(v)) else None
            payload = json.dumps(canonical, sort_keys=True, ensure_ascii=False)
        elif isinstance(data, (list, tuple, np.ndarray)):
            arr = [float(x) for x in data if np.isfinite(float(x))]
            payload = json.dumps(arr, sort_keys=False)
        else:
            return None
        return hashlib.sha256(payload.encode('utf-8')).hexdigest()
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------------
# Score Status Enum
# ----------------------------------------------------------------------
class ScoreStatus(Enum):
    OK = "OK"
    MISSING = "MISSING"
    INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
    CALIBRATION_ERROR = "CALIBRATION_ERROR"
    COMPUTATION_ERROR = "COMPUTATION_ERROR"
    INVALID_INPUT = "INVALID_INPUT"


# ----------------------------------------------------------------------
# ConfigurationMismatchError
# ----------------------------------------------------------------------
class ConfigurationMismatchError(FISError):
    """خطای ناسازگاری نسخهٔ Config با ScoreEngine."""
    pass


# ----------------------------------------------------------------------
# ScoreDirection & MissingDataPolicy
# ----------------------------------------------------------------------
class ScoreDirection(Enum):
    HIGHER_BETTER = "higher_better"
    LOWER_BETTER = "lower_better"


class MissingDataPolicy(Enum):
    STRICT = "strict"
    NONE = "none"


# ----------------------------------------------------------------------
# ScoreRecord
# ----------------------------------------------------------------------
class ScoreRecord:
    """ثبت کامل یک عملیات امتیازدهی برای Replayability و Explainability."""
    def __init__(self, metric_key: str, value: float, score: Optional[float],
                 method: str, midpoint: Optional[float], steepness: Optional[float],
                 direction: str, calibration_source: str,
                 sigmoid_input: Optional[float] = None,
                 distance_from_reference: Optional[float] = None,
                 clamp_applied: bool = False,
                 config_version: int = None,
                 run_id: str = "",
                 sequence: int = 0,
                 formula_id: str = "",
                 config_source: str = "",
                 threshold_source: str = "",
                 actual_midpoint_source: str = "",
                 actual_steepness_source: str = "",
                 threshold_value: Optional[float] = None,
                 min_val: Optional[float] = None,
                 max_val: Optional[float] = None,
                 historical_data_fingerprint: Optional[str] = None,
                 calibration_used: bool = False,
                 calibration_details: Optional[Dict[str, Any]] = None,
                 calculation_id: Optional[str] = None,
                 industry: Optional[str] = None,
                 input_source: Optional[str] = None,
                 raw_score: Optional[float] = None,
                 output_min_score: Optional[float] = None,
                 output_max_score: Optional[float] = None):
        self.timestamp = datetime.now(timezone.utc).isoformat()
        self.metric_key = metric_key
        self.value = float(value) if value is not None else float('nan')
        self.score = score
        self.method = method
        self.midpoint = midpoint
        self.steepness = steepness
        self.direction = direction
        self.calibration_source = calibration_source
        self.sigmoid_input = sigmoid_input
        self.distance_from_reference = distance_from_reference
        self.clamp_applied = clamp_applied
        self.config_version = config_version
        self.run_id = run_id
        self.sequence = sequence
        self.formula_id = formula_id
        self.config_source = config_source
        self.threshold_source = threshold_source
        self.actual_midpoint_source = actual_midpoint_source
        self.actual_steepness_source = actual_steepness_source
        self.threshold_value = threshold_value
        self.min_val = min_val
        self.max_val = max_val
        self.historical_data_fingerprint = historical_data_fingerprint
        self.calibration_used = calibration_used
        self.calibration_details = calibration_details or {}
        self.calculation_id = calculation_id
        self.industry = industry
        self.input_source = input_source
        self.raw_score = raw_score
        self.output_min_score = output_min_score
        self.output_max_score = output_max_score

    def to_dict(self):
        return make_serializable(self.__dict__)


# ----------------------------------------------------------------------
# ScoreEngine
# ----------------------------------------------------------------------
class ScoreEngine:
    _instances: Dict[str, 'ScoreEngine'] = {}
    _registry_lock = threading.Lock()

    def __init__(self, method: str = None, instance_id: str = "default",
                 raise_on_missing: bool = False, run_id: str = None):
        self.config = ConfigManager.get_instance()
        self.instance_id = instance_id

        allowed_methods = {'sigmoid', 'percentile', 'z_score', 'linear', 'continuous'}

        # ✅ F‑33: ثبت منبع انتخاب Method
        self._method_source = "explicit_argument" if method is not None else "config"
        self._method_argument_value = method
        self._method_config_value = self.config.get('score_engine', 'method')

        raw_method = method or self._method_config_value
        if raw_method is None:
            raise ConfigurationMismatchError("کلید 'score_engine.method' در Config یافت نشد.")
        if raw_method not in allowed_methods:
            raise ValueError(f"روش '{raw_method}' نامعتبر است. روش‌های مجاز: {allowed_methods}")

        policy_str = self.config.get('score_engine', 'missing_data_policy', default='strict')
        if policy_str == 'neutral':
            raise ValueError("سیاست NEUTRAL برای سرمایه‌گذاری واقعی مجاز نیست. از STRICT یا NONE استفاده کنید.")
        try:
            missing_data_policy = MissingDataPolicy(policy_str)
        except ValueError:
            raise ValueError(f"سیاست داده گمشده '{policy_str}' نامعتبر است. گزینه‌ها: {[p.value for p in MissingDataPolicy]}")

        with self._registry_lock:
            existing = self._instances.get(instance_id)
            if existing is not None:
                if getattr(existing, 'method', None) != raw_method:
                    raise ConfigurationMismatchError(
                        f"ScoreEngine با instance_id='{instance_id}' قبلاً با method='{existing.method}' ساخته شده است. "
                        f"درخواست فعلی method='{raw_method}' دارد."
                    )
                if run_id is not None and getattr(existing, 'run_id', None) != run_id:
                    # B-12 (app13b): log structured detail before raise
                    logger.error(
                        "ScoreEngine instance_id=%r conflict: run_id "
                        "expected=%r got=%r",
                        instance_id,
                        getattr(existing, 'run_id', None),
                        run_id,
                    )
                    raise ConfigurationMismatchError(
                        f"ScoreEngine با instance_id='{instance_id}' قبلاً با run_id='{existing.run_id}' ساخته شده است. "
                        f"درخواست فعلی run_id='{run_id}' دارد."
                    )
                if getattr(existing, 'missing_data_policy', None) != missing_data_policy:
                    # B-12 (app13b): log structured detail before raise
                    logger.error(
                        "ScoreEngine instance_id=%r conflict: "
                        "missing_data_policy expected=%r got=%r",
                        instance_id,
                        getattr(existing.missing_data_policy, 'value', None),
                        missing_data_policy.value,
                    )
                    raise ConfigurationMismatchError(
                        f"ScoreEngine با instance_id='{instance_id}' قبلاً با missing_data_policy='{existing.missing_data_policy.value}' ساخته شده است. "
                        f"درخواست فعلی '{missing_data_policy.value}' دارد."
                    )
                if getattr(existing, 'raise_on_missing', None) != raise_on_missing:
                    raise ConfigurationMismatchError(
                        f"ScoreEngine با instance_id='{instance_id}' قبلاً با raise_on_missing={existing.raise_on_missing} ساخته شده است. "
                        f"درخواست فعلی raise_on_missing={raise_on_missing} دارد."
                    )
                existing_config_version = getattr(existing, 'config', None).version if getattr(existing, 'config', None) else None
                current_config_version = self.config.version
                if existing_config_version is not None and existing_config_version != current_config_version:
                    raise ConfigurationMismatchError(
                        f"ScoreEngine با instance_id='{instance_id}' با config_version={existing_config_version} ساخته شده است. "
                        f"درخواست فعلی config_version={current_config_version} دارد."
                    )
                logger.info(f"ScoreEngine با instance_id='{instance_id}' قبلاً ساخته شده است. از نمونهٔ موجود استفاده می‌شود.")
                self.__dict__ = existing.__dict__
                return
            self._instances[instance_id] = self

        self.method = raw_method
        self.missing_data_policy = missing_data_policy
        self.raise_on_missing = raise_on_missing
        self.on_missing_data: Optional[callable] = None

        self._force_trace = self.config.get('score_engine', 'force_trace', default=False)
        clip_cfg = self.config.get('score_engine', 'sigmoid_clip_range', default=[-500.0, 500.0])
        if not (isinstance(clip_cfg, (list, tuple)) and len(clip_cfg) == 2):
            raise ValueError("sigmoid_clip_range باید یک لیست دو عضوی [min, max] باشد.")
        try:
            clip_min, clip_max = float(clip_cfg[0]), float(clip_cfg[1])
        except (TypeError, ValueError):
            raise ValueError("sigmoid_clip_range باید شامل دو عدد باشد.")
        if not (np.isfinite(clip_min) and np.isfinite(clip_max)):
            raise ValueError("sigmoid_clip_range باید مقادیر متناهی باشد.")
        if clip_min >= clip_max:
            raise ValueError("sigmoid_clip_range باید min < max باشد.")
        if abs(clip_min) > 1000 or abs(clip_max) > 1000:
            raise ValueError("sigmoid_clip_range باید در بازه‌ی معقول [-1000, 1000] باشد.")
        self._sigmoid_clip_min = clip_min
        self._sigmoid_clip_max = clip_max

        min_cfg_ver = self.config.get('score_engine', 'min_config_version', default=50)
        actual_ver = getattr(self.config, 'version', None)
        if actual_ver is None:
            raise ConfigurationMismatchError("ConfigManager نسخه‌ای ارائه نمی‌دهد.")
        if actual_ver < min_cfg_ver:
            raise ConfigurationMismatchError(
                f"نسخه کانفیگ ({actual_ver}) کمتر از حداقل مورد نیاز ({min_cfg_ver}) است."
            )

        self.run_id = run_id or str(uuid.uuid4())

        self._lock = threading.Lock()
        self._usage_count = 0
        self._missing_data_count = 0
        self._metrics_used = set()
        self._last_used_time = None
        self._score_trail: List[ScoreRecord] = []
        self._trail_sequence = 0

        # ✅ F‑33: audit trail برای method resolution
        self._method_resolved_at = datetime.now(timezone.utc).isoformat()
        self._method_resolution_log: List[Dict[str, Any]] = [{
            "event": "method_selected",
            "scoring_method": self.method,
            "resolved_from": self._method_source,
            "explicit_argument_value": self._method_argument_value,
            "config_value": self._method_config_value,
            "config_version": actual_ver,
            "instance_id": instance_id,
            "run_id": self.run_id,
            "timestamp_utc": self._method_resolved_at,
        }]

        # ✅ F‑33: تلاش برای ثبت Observation در runtime_collector
        self._record_method_selection_observation()

        logger.info(
            f"ScoreEngine '{instance_id}' با متد '{self.method}' "
            f"(منبع: {self._method_source}) و run_id={self.run_id} راه‌اندازی شد."
        )

    # -----------------------------------------------------------------
    # ✅ F‑33: ثبت Observation در runtime_collector
    # -----------------------------------------------------------------
    def _record_method_selection_observation(self) -> None:
        """
        ✅ F‑33: ثبت رویداد method_selected در runtime_collector.

        این متد در time of init صدا زده می‌شود. اگر runtime_collector در دسترس
        نباشد، بی‌صدا از کار می‌افتد (با debug log).
        """
        try:
            from runtime_evidence_collector import get_runtime_collector
            collector = get_runtime_collector()
            if collector is None:
                logger.debug("F‑33: runtime_collector not available; skipping method_selected observation.")
                return
            if not hasattr(collector, 'add_observation'):
                logger.debug("F‑33: runtime_collector has no add_observation method.")
                return

            collector.add_observation(
                category="scoring",
                event="method_selected",
                details={
                    "scoring_method": self.method,
                    "resolved_from": self._method_source,
                    "config_key": "score_engine.method",
                    "source": "ScoreEngine.__init__",
                    "instance_id": self.instance_id,
                    "config_version": getattr(self.config, 'version', None),
                    "run_id": self.run_id,
                    "explicit_argument_value": self._method_argument_value,
                    "config_value": self._method_config_value,
                    "timestamp_utc": self._method_resolved_at,
                }
            )
            logger.debug(
                f"F‑33: Recorded method_selected observation "
                f"(method='{self.method}', source='{self._method_source}')."
            )
        except Exception as e:
            logger.debug(f"F‑33: Failed to record method_selected observation: {e}")

    # -----------------------------------------------------------------
    # ✅ F‑33: API برای runtime_manifest
    # -----------------------------------------------------------------
    def get_scoring_method_info(self) -> Dict[str, Any]:
        """
        ✅ F‑33: اطلاعات Method Resolved برای درج در runtime_manifest.

        Returns:
            dict شامل scoring_method, resolved_from, config_key, source,
            instance_id, config_version, run_id, resolved_at_utc.
        """
        return {
            "scoring_method": self.method,
            "resolved_from": self._method_source,
            "config_key": "score_engine.method",
            "source": "ScoreEngine.__init__",
            "instance_id": self.instance_id,
            "config_version": getattr(self.config, 'version', None),
            "run_id": self.run_id,
            "explicit_argument_value": self._method_argument_value,
            "config_value": self._method_config_value,
            "resolved_at_utc": self._method_resolved_at,
        }

    def get_method_resolution_log(self) -> List[Dict[str, Any]]:
        """✅ F‑33: بازگرداندن log کامل method resolution برای audit."""
        with self._lock:
            return list(self._method_resolution_log)

    @classmethod
    def get_instance(cls, instance_id: str = "default") -> Optional['ScoreEngine']:
        with cls._registry_lock:
            return cls._instances.get(instance_id)

    # -----------------------------------------------------------------
    # Canonical Score با metadata کامل
    # -----------------------------------------------------------------
    def score_canonical(self, value, metric_key: str, midpoint: float, steepness: float,
                        min_score: float = 0.0, max_score: float = 100.0,
                        direction: ScoreDirection = ScoreDirection.HIGHER_BETTER,
                        method: str = None, industry: str = None,
                        config_path: str = "", threshold_path: str = "",
                        calculation_id: Optional[str] = None) -> Dict[str, Any]:
        effective_method = method or self.method
        formula_id = f"{metric_key}_{effective_method}_{direction.value}_v1"

        result = self.score_with_status(
            value, midpoint=midpoint, steepness=steepness,
            min_score=min_score, max_score=max_score,
            direction=direction, method=method, metric_key=metric_key,
            industry=industry, trace=True,
            formula_id=formula_id,
            config_source=config_path,
            threshold_source=threshold_path,
            return_record=True,
            calculation_id=calculation_id
        )
        _trace_record = result.get('trace_record')
        if _trace_record is not None and hasattr(_trace_record, 'to_dict'):
            _trace_dict = _trace_record.to_dict()
        else:
            _trace_dict = _trace_record

        return {
            'score': result['score'],
            'status': result['status'].value,
            'message': result.get('message', ''),
            'trace': _trace_dict
        }

    # -----------------------------------------------------------------
    # متد اصلی
    # -----------------------------------------------------------------
    def score(self, value, midpoint=None, steepness=None,
              min_score=0.0, max_score=100.0,
              direction=ScoreDirection.HIGHER_BETTER,
              method=None, metric_key=None, industry=None, module=None,
              trace=False,
              formula_id: str = "",
              config_source: str = "",
              threshold_source: str = "",
              calculation_id: Optional[str] = None,
              **kwargs) -> Optional[float]:
        """تبدیل مقدار خام به امتیاز (0-100)."""
        try:
            result = self.score_with_status(
                value, midpoint=midpoint, steepness=steepness,
                min_score=min_score, max_score=max_score,
                direction=direction, method=method, metric_key=metric_key,
                industry=industry, module=module, trace=trace,
                formula_id=formula_id,
                config_source=config_source,
                threshold_source=threshold_source,
                calculation_id=calculation_id,
                **kwargs
            )
            if result['status'] == ScoreStatus.OK:
                return result['score']
            if result['status'] in (ScoreStatus.MISSING, ScoreStatus.INSUFFICIENT_HISTORY,
                                    ScoreStatus.CALIBRATION_ERROR, ScoreStatus.INVALID_INPUT):
                return None
            raise RuntimeError(f"خطای محاسباتی در {metric_key}: {result.get('message')}")
        except MissingRequiredDataError as e:
            logger.warning(f"MissingRequiredDataError در score() برای metric '{metric_key}': {e}")
            return None

    def score_with_status(self, value, midpoint=None, steepness=None,
                          min_score=0.0, max_score=100.0,
                          direction=ScoreDirection.HIGHER_BETTER,
                          method=None, metric_key=None, industry=None, module=None,
                          trace=False,
                          formula_id: str = "",
                          config_source: str = "",
                          threshold_source: str = "",
                          return_record: bool = False,
                          calculation_id: Optional[str] = None,
                          **kwargs) -> Dict[str, Any]:
        if not isinstance(min_score, (int, float)) or not isinstance(max_score, (int, float)):
            raise ValueError("min_score و max_score باید عددی باشند.")
        if not np.isfinite(min_score) or not np.isfinite(max_score):
            raise ValueError("min_score و max_score باید متناهی باشند.")
        if min_score < 0 or max_score > 100:
            raise ValueError("min_score و max_score باید در بازه 0..100 باشند.")
        if min_score >= max_score:
            raise ValueError(f"min_score ({min_score}) باید کوچک‌تر از max_score ({max_score}) باشد.")

        # L4-01 (2026-11-01): reject invalid direction before it
        # silently defaults to HIGHER_BETTER downstream.
        if not isinstance(direction, ScoreDirection):
            return self._status_response(
                ScoreStatus.INVALID_INPUT,
                "direction must be ScoreDirection, got " + type(direction).__name__,
            )

        method = method or self.method
        if method not in {'sigmoid', 'percentile', 'z_score', 'linear', 'continuous'}:
            return self._status_response(ScoreStatus.INVALID_INPUT, f"روش '{method}' نامعتبر است.")

        with self._lock:
            self._usage_count += 1
            self._last_used_time = datetime.now(timezone.utc)
            if metric_key:
                self._metrics_used.add(metric_key)

        if value is None or (isinstance(value, float) and np.isnan(value)):
            with self._lock:
                self._missing_data_count += 1
            if self.on_missing_data:
                try:
                    self.on_missing_data(metric_key or 'unknown', {'module': module})
                except Exception as e:
                    logger.error(f"خطا در callback on_missing_data: {e}")
            if self.raise_on_missing or self.missing_data_policy == MissingDataPolicy.STRICT:
                raise MissingRequiredDataError([metric_key or 'unknown'])
            return self._status_response(ScoreStatus.MISSING, "داده ورودی None/NaN است.")

        if isinstance(value, bool):
            return self._status_response(ScoreStatus.INVALID_INPUT, "نوع داده boolean مجاز نیست.")

        if not isinstance(value, (int, float, np.number)):
            return self._status_response(ScoreStatus.INVALID_INPUT, f"نوع داده نامعتبر: {type(value)}")
        if not np.isfinite(value):
            return self._status_response(ScoreStatus.INVALID_INPUT, f"مقدار نامحدود: {value}")

        calibration_source = "none"
        cal = None
        actual_midpoint_source = "explicit_argument" if midpoint is not None else "unresolved"
        actual_steepness_source = "explicit_argument" if steepness is not None else "unresolved"
        calibration_used = False
        calibration_details = {}
        if metric_key:
            cal = self._get_metric_calibration(metric_key, industry)
            if cal:
                calibration_source = f"calibration:{metric_key}" + (f":{industry}" if industry else "")
                if midpoint is None:
                    midpoint = cal.get('midpoint')
                    if midpoint is not None:
                        actual_midpoint_source = "calibration"
                        calibration_used = True
                        calibration_details['midpoint'] = midpoint
                if steepness is None:
                    steepness = cal.get('steepness')
                    if steepness is not None:
                        actual_steepness_source = "calibration"
                        calibration_used = True
                        calibration_details['steepness'] = steepness
                if method in ('linear', 'percentile', 'z_score'):
                    kwargs.setdefault('historical_data', cal.get('historical_data'))
                    if 'historical_data' in kwargs:
                        calibration_details['historical_data'] = 'provided'
                if method == 'linear':
                    kwargs.setdefault('min_val', cal.get('min_val'))
                    kwargs.setdefault('max_val', cal.get('max_val'))
                    if 'min_val' in kwargs or 'max_val' in kwargs:
                        calibration_details['min_max'] = 'provided'
                elif method == 'continuous':
                    kwargs.setdefault('threshold', cal.get('threshold', midpoint))
                    if 'threshold' in kwargs:
                        calibration_details['threshold'] = kwargs.get('threshold')
        if midpoint is not None and actual_midpoint_source == "unresolved":
            actual_midpoint_source = "explicit_argument"
        if steepness is not None and actual_steepness_source == "unresolved":
            actual_steepness_source = "explicit_argument"

        if method in ('sigmoid', 'continuous'):
            if midpoint is None or not np.isfinite(midpoint):
                return self._status_response(ScoreStatus.CALIBRATION_ERROR,
                                             f"midpoint معتبر برای '{metric_key}' یافت نشد.")
            if steepness is None or not np.isfinite(steepness) or steepness <= 0:
                return self._status_response(ScoreStatus.CALIBRATION_ERROR,
                                             f"steepness معتبر (مثبت) برای '{metric_key}' یافت نشد.")
        elif method == 'linear':
            min_val = kwargs.get('min_val')
            max_val = kwargs.get('max_val')
            if min_val is None or max_val is None:
                return self._status_response(ScoreStatus.CALIBRATION_ERROR,
                                             f"min_val/max_val برای linear '{metric_key}' معتبر نیست.")
            try:
                min_val = float(min_val)
                max_val = float(max_val)
            except (TypeError, ValueError):
                return self._status_response(ScoreStatus.CALIBRATION_ERROR,
                                             f"min_val/max_val برای linear '{metric_key}' عدد نیستند.")
            if not np.isfinite(min_val) or not np.isfinite(max_val):
                return self._status_response(ScoreStatus.CALIBRATION_ERROR,
                                             f"min_val/max_val برای linear '{metric_key}' متناهی نیستند.")
            if min_val >= max_val:
                return self._status_response(ScoreStatus.CALIBRATION_ERROR,
                                             f"min_val باید کوچک‌تر از max_val باشد.")
            kwargs['min_val'] = min_val
            kwargs['max_val'] = max_val
        elif method in ('percentile', 'z_score'):
            historical_data = kwargs.get('historical_data', [])
            if industry and isinstance(historical_data, dict):
                historical_data = historical_data.get(industry, [])
            if not isinstance(historical_data, (list, tuple, np.ndarray)):
                return self._status_response(ScoreStatus.INVALID_INPUT,
                                             f"historical_data برای '{metric_key}' باید لیست/آرایه یا دیکشنری باشد.")
            try:
                arr = np.array(historical_data, dtype=float)
                arr = arr[np.isfinite(arr)]
            except (TypeError, ValueError):
                return self._status_response(ScoreStatus.INVALID_INPUT,
                                             f"historical_data برای '{metric_key}' شامل مقادیر غیرعددی است.")
            if len(arr) < 10:
                return self._status_response(ScoreStatus.INSUFFICIENT_HISTORY,
                                             f"داده تاریخی کافی برای '{metric_key}' نیست (حداقل ۱۰ مقدار).")
            if method == 'z_score' and np.std(arr) == 0:
                return self._status_response(ScoreStatus.CALIBRATION_ERROR,
                                             f"انحراف معیار داده تاریخی برای '{metric_key}' صفر است.")
            kwargs['historical_data'] = arr.tolist()

        try:
            sigmoid_input = None
            dist = None
            threshold_value = None
            min_val_trace = None
            max_val_trace = None
            historical_data_fingerprint = None

            if method == 'sigmoid':
                score_val, clamp_applied = self._score_sigmoid(value, midpoint, steepness, min_score, max_score, direction)
                sigmoid_input = steepness * (value - midpoint) if direction == ScoreDirection.HIGHER_BETTER else steepness * (midpoint - value)
                dist = value - midpoint
            elif method == 'percentile':
                historical_data = kwargs.get('historical_data', [])
                score_val = self._score_percentile(value, historical_data, min_score, max_score, direction)
                if score_val is None:
                    return self._status_response(ScoreStatus.INSUFFICIENT_HISTORY, "داده تاریخی کافی نیست.")
                clamp_applied = False
                historical_data_fingerprint = _canonical_fingerprint(historical_data)
                if historical_data_fingerprint is None:
                    logger.warning(f"historical_data_fingerprint is None for percentile, metric_key='{metric_key}'.")
            elif method == 'z_score':
                historical_data = kwargs.get('historical_data', [])
                score_val = self._score_zscore(value, historical_data, min_score, max_score, direction)
                if score_val is None:
                    return self._status_response(ScoreStatus.INSUFFICIENT_HISTORY, "داده تاریخی کافی نیست.")
                clamp_applied = False
                historical_data_fingerprint = _canonical_fingerprint(historical_data)
                if historical_data_fingerprint is None:
                    logger.warning(f"historical_data_fingerprint is None for z_score, metric_key='{metric_key}'.")
            elif method == 'linear':
                min_val = kwargs['min_val']
                max_val = kwargs['max_val']
                score_val = self._score_linear(value, min_val, max_val, min_score, max_score, direction)
                if score_val is None:
                    return self._status_response(ScoreStatus.CALIBRATION_ERROR, "بازه خطی نامعتبر.")
                clamp_applied = False
                min_val_trace = min_val
                max_val_trace = max_val
            elif method == 'continuous':
                threshold = kwargs.get('threshold', midpoint)
                try:
                    threshold = float(threshold)
                except (TypeError, ValueError):
                    return self._status_response(ScoreStatus.CALIBRATION_ERROR,
                                                 f"threshold برای continuous '{metric_key}' عدد نیست.")
                if not np.isfinite(threshold):
                    return self._status_response(ScoreStatus.CALIBRATION_ERROR,
                                                 f"threshold برای continuous '{metric_key}' متناهی نیست.")
                threshold_value = threshold
                score_val, clamp_applied = self._score_continuous(value, threshold, steepness, min_score, max_score, direction)
                x = steepness * (value - threshold)
                sigmoid_input = x
                dist = value - threshold

            record = self._add_trail(
                metric_key=metric_key,
                value=value,
                score=score_val,
                method=method,
                midpoint=midpoint,
                steepness=steepness,
                direction=direction,
                calibration_source=calibration_source,
                sigmoid_input=sigmoid_input,
                distance=dist,
                clamp_applied=clamp_applied,
                trace=trace,
                formula_id=formula_id,
                config_source=config_source,
                threshold_source=threshold_source,
                actual_midpoint_source=actual_midpoint_source,
                actual_steepness_source=actual_steepness_source,
                threshold_value=threshold_value,
                min_val=min_val_trace,
                max_val=max_val_trace,
                historical_data_fingerprint=historical_data_fingerprint,
                calibration_used=calibration_used,
                calibration_details=calibration_details,
                calculation_id=calculation_id,
                industry=industry,
                input_source=kwargs.get('input_source'),
                raw_score=kwargs.get('raw_score'),
                output_min_score=min_score,
                output_max_score=max_score
            )

            result = {'status': ScoreStatus.OK, 'score': score_val, 'message': ''}
            if return_record:
                result['trace_record'] = record
            return result

        except Exception as e:
            logger.error(f"خطای محاسباتی در '{metric_key}': {e}")
            return self._status_response(ScoreStatus.COMPUTATION_ERROR, str(e))

    def _status_response(self, status: ScoreStatus, message: str) -> Dict[str, Any]:
        return {'status': status, 'score': None, 'message': message, 'trace': None}

    def _add_trail(self, metric_key, value, score, method, midpoint, steepness, direction,
                   calibration_source, sigmoid_input=None, distance=None, clamp_applied=False,
                   trace=False, formula_id="", config_source="", threshold_source="",
                   actual_midpoint_source="", actual_steepness_source="",
                   threshold_value=None, min_val=None, max_val=None,
                   historical_data_fingerprint=None, calibration_used=False,
                   calibration_details=None, calculation_id=None,
                   industry=None, input_source=None, raw_score=None,
                   output_min_score=None, output_max_score=None) -> Optional[ScoreRecord]:
        if trace or self._force_trace:
            with self._lock:
                self._trail_sequence += 1
                record = ScoreRecord(
                    metric_key=metric_key or 'unknown',
                    value=value,
                    score=score,
                    method=method,
                    midpoint=midpoint,
                    steepness=steepness,
                    direction=direction.value if hasattr(direction, 'value') else str(direction),
                    calibration_source=calibration_source,
                    sigmoid_input=sigmoid_input,
                    distance_from_reference=distance,
                    clamp_applied=clamp_applied,
                    config_version=getattr(self.config, 'version', None),
                    run_id=self.run_id,
                    sequence=self._trail_sequence,
                    formula_id=formula_id,
                    config_source=config_source,
                    threshold_source=threshold_source,
                    actual_midpoint_source=actual_midpoint_source,
                    actual_steepness_source=actual_steepness_source,
                    threshold_value=threshold_value,
                    min_val=min_val,
                    max_val=max_val,
                    historical_data_fingerprint=historical_data_fingerprint,
                    calibration_used=calibration_used,
                    calibration_details=calibration_details or {},
                    calculation_id=calculation_id,
                    industry=industry,
                    input_source=input_source,
                    raw_score=raw_score,
                    output_min_score=output_min_score,
                    output_max_score=output_max_score
                )
                self._score_trail.append(record)
                return record
        return None

    def get_score_trail(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [r.to_dict() for r in self._score_trail]

    def _safe_sigmoid(self, x: float) -> Tuple[float, bool]:
        clamped = False
        if x < self._sigmoid_clip_min:
            x = self._sigmoid_clip_min
            clamped = True
        elif x > self._sigmoid_clip_max:
            x = self._sigmoid_clip_max
            clamped = True
        return 1.0 / (1.0 + np.exp(-x)), clamped

    def _score_sigmoid(self, value, midpoint, steepness, min_score, max_score, direction):
        if direction == ScoreDirection.LOWER_BETTER:
            x = steepness * (midpoint - value)
        else:
            x = steepness * (value - midpoint)
        sigmoid_val, clamp_applied = self._safe_sigmoid(x)
        score = min_score + (max_score - min_score) * sigmoid_val
        return score, clamp_applied

    def _score_percentile(self, value, historical_data, min_score, max_score, direction):
        if not historical_data or len(historical_data) < 10:
            return None
        try:
            arr = np.array(historical_data, dtype=float)
            arr = arr[np.isfinite(arr)]
            if len(arr) < 10:
                return None
            if direction == ScoreDirection.LOWER_BETTER:
                percentile = (np.sum(arr >= value) / len(arr)) * 100.0
            else:
                percentile = (np.sum(arr <= value) / len(arr)) * 100.0
            return min_score + (max_score - min_score) * (percentile / 100.0)
        except Exception as e:
            logger.error(f"خطا در محاسبه percentile: {e}")
            return None

    def _score_zscore(self, value, historical_data, min_score, max_score, direction):
        if not historical_data or len(historical_data) < 10:
            return None
        try:
            arr = np.array(historical_data, dtype=float)
            arr = arr[np.isfinite(arr)]
            if len(arr) < 10:
                return None
            if direction == ScoreDirection.LOWER_BETTER:
                arr = -arr
                value = -value
            mean = np.mean(arr)
            std = np.std(arr)
            if std == 0:
                return None
            z = (value - mean) / std
            score_norm, _ = self._safe_sigmoid(z)
            return min_score + (max_score - min_score) * score_norm
        except Exception as e:
            logger.error(f"خطا در محاسبه z-score: {e}")
            return None

    def _score_linear(self, value, min_val, max_val, min_score, max_score, direction):
        if max_val == min_val:
            return None
        if direction == ScoreDirection.LOWER_BETTER:
            normalized = (max_val - value) / (max_val - min_val)
        else:
            normalized = (value - min_val) / (max_val - min_val)
        normalized = max(0.0, min(1.0, normalized))
        return min_score + (max_score - min_score) * normalized

    def _score_continuous(self, value, threshold, steepness, min_score, max_score, direction):
        x = steepness * (value - threshold)
        if direction == ScoreDirection.LOWER_BETTER:
            sigmoid_val, clamp_applied = self._safe_sigmoid(x)
            factor = 1.0 - sigmoid_val
        else:
            sigmoid_val, clamp_applied = self._safe_sigmoid(x)
            factor = sigmoid_val
        score = min_score + (max_score - min_score) * factor
        return score, clamp_applied

    def _get_metric_calibration(self, metric_key: str, industry: Optional[str] = None) -> Optional[Dict[str, Any]]:
        metric_configs = self.config.get('score_engine', 'metric_calibration', default={})
        if industry and industry in metric_configs:
            industry_cal = metric_configs[industry]
            if metric_key in industry_cal:
                return industry_cal[metric_key]
        return metric_configs.get(metric_key)

    def batch_score(self, values: list, metric_key: Optional[str] = None,
                    raise_on_error: bool = False, **kwargs) -> List[Dict[str, Any]]:
        results = []
        for v in values:
            try:
                res = self.score_with_status(v, metric_key=metric_key, **kwargs)
            except Exception as e:
                logger.error(f"خطا در batch_score برای مقدار {v}: {e}")
                if raise_on_error:
                    raise
                res = {'status': ScoreStatus.COMPUTATION_ERROR, 'score': None, 'message': str(e)}
            results.append(res)
        return results

    def get_method_info(self) -> Dict[str, Any]:
        """✅ F‑33: اطلاعات کامل method resolution."""
        return {
            'method': self.method,
            'method_source': self._method_source,                # ✅ F‑33
            'explicit_argument_value': self._method_argument_value,
            'config_value': self._method_config_value,
            'resolved_at_utc': self._method_resolved_at,
            'missing_data_policy': self.missing_data_policy.value,
            'instance_id': self.instance_id,
            'force_trace': self._force_trace,
            'sigmoid_clip_range': [self._sigmoid_clip_min, self._sigmoid_clip_max],
            'run_id': self.run_id,
            'min_config_version': self.config.get('score_engine', 'min_config_version', default=50)
        }

    @classmethod
    def audit_usage(cls) -> Dict[str, Dict[str, Any]]:
        """✅ F‑33: audit شامل method_source."""
        report = {}
        with cls._registry_lock:
            for inst_id, eng in cls._instances.items():
                with eng._lock:
                    report[inst_id] = {
                        'usage_count': eng._usage_count,
                        'last_used_time': eng._last_used_time.isoformat() if eng._last_used_time else None,
                        'metrics_used': list(eng._metrics_used),
                        'missing_data_count': eng._missing_data_count,
                        'method': eng.method,
                        'method_source': eng._method_source,      # ✅ F‑33
                        'method_resolved_at_utc': eng._method_resolved_at,
                        'missing_policy': eng.missing_data_policy.value,
                        'run_id': eng.run_id,
                        'trace_count': len(eng._score_trail)
                    }
        return report


# =============================================================================
# Self-Test (اختیاری)
# =============================================================================
if __name__ == "__main__":
    print(f"ScoreEngine v{MODULE_VERSION}")

    # Test F-33: explicit_argument
    e1 = ScoreEngine(method="sigmoid", instance_id="test_explicit")
    info1 = e1.get_scoring_method_info()
    print(f"✅ explicit_argument: method={info1['scoring_method']}, "
          f"source={info1['resolved_from']}")
    assert info1['resolved_from'] == "explicit_argument"

    # Cleanup
    with ScoreEngine._registry_lock:
        ScoreEngine._instances.clear()

    # Test F-33: config
    e2 = ScoreEngine(instance_id="test_config")
    info2 = e2.get_scoring_method_info()
    print(f"✅ config: method={info2['scoring_method']}, "
          f"source={info2['resolved_from']}")
    assert info2['resolved_from'] == "config"

    # Cleanup
    with ScoreEngine._registry_lock:
        ScoreEngine._instances.clear()

    print("\n✅ All F-33 tests passed.")