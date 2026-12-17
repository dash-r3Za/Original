# internal_validator.py (v2.19.0 – F‑21 Exception Isolation + F‑26 MODULE_VERSION)
"""
اعتبارسنجی داخلی (Internal Validator) – نسخه ۲.۱۷.۴

اصلاحات این نسخه (v2.19.0):
- F‑26: افزودن MODULE_VERSION = "v2.17.4" برای build_module_versions().
- F‑21: ایزوله‌سازی خطا در validate() — هر چک در try/except مجزا قرار می‌گیرد.
    یک خطا در یک چک، بقیهٔ چک‌ها را متوقف نمی‌کند و به‌جای کرش pipeline،
    در errors با type='check_crashed' ثبت می‌شود.
- Fix: _check_narrative حالا با هر دو حالت narrative (str یا dict) سازگار است.
- Fix: _extract_conviction_from_state با try/except داخلی محافظت می‌شود.

اصلاحات نسخه ۲.۱۷.۳ (حفظ‌شده):
- P2-IV-001: حذف _check_canonical_tolerance (redundant)
- P2-IV-002: حذف پارامترهای بلااستفاده از Config
- P2-IV-003: بهبود استخراج conviction و لاگ در صورت ساختار نامشخص
- P2-IV-004: اعتبارسنجی پارامترهای Config
- UNKNOWN-IV-001: مستندسازی محدودیت Narrative Consistency
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

from core_base import (
    AnalysisResult,
    ConfigManager,
    NormalizedStockData,
    FISError,
    is_field_eligible,
    get_eligible_value,
    FieldEligibilityStatus,  # R-17
)

logger = logging.getLogger(__name__)

# ✅ F‑26: نسخه خود این فایل
MODULE_VERSION = "v2.19.0"  # DEFECT-CONFIRMED-03: BLOCKED != FAIL


class ValidationError(FISError):
    """خطای اعتبارسنجی داخلی برای هماهنگی با pipeline."""
    pass


class InternalValidator:
    """اعتبارسنجی نهایی برای تضمین یکپارچگی خروجی‌ها."""

    def __init__(self, config: Optional[ConfigManager] = None):
        self.config = config if config else ConfigManager.get_instance()
        self._load_config()
        self._validate_config()
        logger.info(f"InternalValidator initialized (MODULE_VERSION={MODULE_VERSION}).")

    def _load_config(self):
        cfg = self.config.get('internal_validator', default={})
        self.min_score = cfg.get('min_score', 0.0)
        self.max_score = cfg.get('max_score', 100.0)
        self.step_tolerance = cfg.get('step_tolerance', 0.01)
        self.min_narrative_length = cfg.get('min_narrative_length', 50)
        self.membership_sum_tolerance = cfg.get('membership_sum_tolerance', 0.05)
        self.strict_best_label = cfg.get('strict_best_label', True)
        self.canonical_tolerance = cfg.get('canonical_tolerance', 1e-4)

    def _validate_config(self):
        """P2-IV-004: اعتبارسنجی پارامترهای Config"""
        if not isinstance(self.min_score, (int, float)) or not isinstance(self.max_score, (int, float)):
            raise ValidationError("min_score and max_score must be numeric.")
        if self.min_score >= self.max_score:
            raise ValidationError("min_score must be less than max_score.")
        if not isinstance(self.step_tolerance, (int, float)) or self.step_tolerance < 0:
            raise ValidationError("step_tolerance must be non-negative number.")
        if not isinstance(self.min_narrative_length, int) or self.min_narrative_length < 0:
            raise ValidationError("min_narrative_length must be non-negative integer.")
        if not isinstance(self.membership_sum_tolerance, (int, float)) or self.membership_sum_tolerance < 0:
            raise ValidationError("membership_sum_tolerance must be non-negative number.")
        if not isinstance(self.strict_best_label, bool):
            raise ValidationError(
                f"internal_validator.strict_best_label must be bool, got {type(self.strict_best_label).__name__}"
            )
        if not isinstance(self.canonical_tolerance, (int, float)) or self.canonical_tolerance < 0:
            raise ValidationError("canonical_tolerance must be non-negative number.")

    # -----------------------------------------------------------------
    # ✅ F‑21: Helper برای ایزوله‌سازی خطا
    # -----------------------------------------------------------------
    def _safe_check(
        self,
        check_name: str,
        check_callable,
        *args,
        **kwargs,
    ) -> Dict[str, Any]:
        """
        ✅ F‑21: اجرای یک چک اعتبارسنجی با ایزوله‌سازی کامل خطا.

        اگر چک Exception پرتاب کند، به‌جای کرش pipeline، یک dict با کلید
        'error' برگردانده می‌شود که type='check_crashed' دارد.
        """
        try:
            result = check_callable(*args, **kwargs)
            if not isinstance(result, dict):
                logger.warning(
                    f"F‑21: check '{check_name}' returned non-dict ({type(result).__name__}); treating as empty."
                )
                return {}
            return result
        except FISError:
            # خطاهای نوع FISError باید propagate شوند (intentional)
            raise
        except Exception as e:
            logger.exception(f"F‑21: check '{check_name}' crashed with exception.")
            return {
                'error': {
                    'type': 'check_crashed',
                    'check_name': check_name,
                    'message': f"Check '{check_name}' crashed: {type(e).__name__}: {e}",
                }
            }

    def validate(self, result: AnalysisResult) -> Dict[str, Any]:
        """
        اجرای تمام بررسی‌های اعتبارسنجی با ایزوله‌سازی کامل.

        خروجی: dict شامل errors, warnings, info, valid, crashed_checks
        """
        errors: List[Dict[str, Any]] = []
        warnings: List[Dict[str, Any]] = []
        info: List[Dict[str, Any]] = []
        blocked: List[Dict[str, Any]] = []
        crashed_checks: List[str] = []

        # ✅ F‑21: هر چک ایزوله می‌شود
        checks: List[Tuple[str, callable, tuple]] = [
            ('eligibility', self._check_eligibility, (result.cleaned_data,)),
            ('score_range', self._check_score_range, (result,)),
            ('decision_trace_consistency', self._check_decision_trace_consistency, (result,)),
            ('classification_consistency', self._check_classification_consistency, (result,)),
            ('recommendation_consistency', self._check_recommendation_consistency, (result,)),
            ('narrative', self._check_narrative, (result,)),
            # F.4b: narrative ↔ numeric consistency
            ('narrative_consistency', self._check_narrative_consistency, (result,)),
            # E-5 FIX: EffectLedger ↔ ScorePath invariant
            ('effect_score_consistency', self._check_effect_score_consistency, (result,)),
            # Phase G12: AUTHORITY_MATRIX cross-verification
            ('authority_matrix', self._check_authority_matrix, (result,)),
            # app5 / ISSUE-04: contract status consistency
            ('contract_status_consistency', self._check_contract_status_consistency, (result,)),
            # app6 / ISSUE-01: stars authority invariant
            ('stars_authority_invariant', self._check_stars_authority_invariant, (result,)),
            # app7 / ISSUE-02: data_risk channels invariant
            ('data_risk_channels_invariant', self._check_data_risk_channels_invariant, (result,)),
            # app14 / ISSUE-08: cross-layer decision consistency
            ('cross_layer_decision_consistency', self._check_cross_layer_decision_consistency, (result,)),
            # app30 / ISSUE-15: config_hash drift
            ('config_hash_against_current', self._check_config_hash_against_current, (result,)),
        ]

        for check_name, check_callable, check_args in checks:
            try:
                check_result = self._safe_check(check_name, check_callable, *check_args)
            except FISError as e:
                # خطاهای FISError → error
                errors.append({
                    'type': check_name,
                    'message': str(e),
                    'exception_class': type(e).__name__,
                })
                continue
            except Exception as e:
                # این نباید رخ دهد چون _safe_check گرفته؛ ولی برای اطمینان
                logger.exception(f"F‑21: unexpected crash in outer loop for '{check_name}'.")
                crashed_checks.append(check_name)
                errors.append({
                    'type': 'check_crashed',
                    'check_name': check_name,
                    'message': f"Outer loop crash: {type(e).__name__}: {e}",
                })
                continue

            if not isinstance(check_result, dict):
                continue

            if 'error' in check_result and check_result['error']:
                error_entry = check_result['error']
                errors.append(error_entry)
                if error_entry.get('type') == 'check_crashed':
                    crashed_checks.append(check_name)

            if 'warning' in check_result and check_result['warning']:
                warnings.append(check_result['warning'])

            if 'info' in check_result and check_result['info']:
                info_val = check_result['info']
                if isinstance(info_val, list):
                    info.extend(info_val)
                elif isinstance(info_val, dict):
                    info.append(info_val)

            if 'blocked' in check_result and check_result['blocked']:
                blocked.append(check_result['blocked'])

        return {
            'valid': len(errors) == 0,
            'errors': errors,
            'warnings': warnings,
            'info': info,
            'blocked': blocked,
            'crashed_checks': crashed_checks,
            'validator_version': MODULE_VERSION,  # ✅ F‑26: درج نسخه در خروجی
        }

    def _check_eligibility(self, cleaned: Optional[NormalizedStockData]) -> Dict[str, Any]:
        blocked_fields = set()
        missing_required = []

        if cleaned is None or not hasattr(cleaned, '_lineage'):
            return {'blocked_fields': [], 'missing_required': []}

        required_fields = self.config.get('data_requirements', 'required_fields',
                                          default=['price', 'pe', 'eps', 'roe', 'pb'])

        # R-17: canonical enum values (previously hardcoded strings)
        _blocked_values = {
            FieldEligibilityStatus.BLOCKED.value,
            FieldEligibilityStatus.CENSORED.value,
            FieldEligibilityStatus.AMBIGUOUS_UNIT.value,
        }
        _degraded_value = FieldEligibilityStatus.DEGRADED.value

        for name, lineage in cleaned._lineage.items():
            if not hasattr(cleaned, name):
                continue

            final_val = getattr(cleaned, name, None)
            data_status = getattr(lineage, 'data_status', 'VALID')
            scoring_eligible = getattr(lineage, 'scoring_eligibility', True)

            if data_status in _blocked_values and final_val is not None:
                blocked_fields.add(name)
            elif data_status == _degraded_value and not scoring_eligible and final_val is not None:
                blocked_fields.add(name)
            elif scoring_eligible is False and final_val is not None:
                blocked_fields.add(name)

        for field in required_fields:
            if getattr(cleaned, field, None) is None:
                missing_required.append(field)

        result: Dict[str, Any] = {
            'blocked_fields': sorted(blocked_fields),
            'missing_required': missing_required,
        }
        # IMP-02 (audit-2026-09-30): surface eligibility findings to
        # validate() which only inspects 'error' and 'warning' keys.
        if blocked_fields:
            # DEFECT-CONFIRMED-03 / DECISION_SEMANTICS §C.1:
            # BLOCKED does NOT cause FAIL. Emit as a separate
            # 'blocked' category so validate() keeps valid=True.
            result['blocked'] = {
                'type': 'eligibility_blocked',
                'message': (
                    f'Blocked fields still carry values: '
                    f'{sorted(blocked_fields)}'
                ),
                'blocked_fields': sorted(blocked_fields),
            }
        if missing_required:
            result['warning'] = {
                'type': 'missing_required_fields',
                'message': (
                    f'Missing required fields: {missing_required}'
                ),
                'missing_required': missing_required,
            }
        return result

    def _check_score_range(self, result: AnalysisResult) -> Dict[str, Any]:
        score = getattr(result, 'final_score_canonical', None)
        if score is None:
            return {'error': {'type': 'score_range', 'message': 'final_score_canonical is None'}}

        if not (self.min_score <= score <= self.max_score):
            return {
                'error': {
                    'type': 'score_range',
                    'message': f'Final score {score} outside range [{self.min_score}, {self.max_score}]'
                }
            }
        return {}

    def _extract_conviction_from_state(self, decision_state: Dict) -> Optional[float]:
        """P2-IV-003 + F‑21: استخراج یکنواخت conviction با محافظت کامل."""
        if not isinstance(decision_state, dict):
            logger.warning("decision_state is not a dict; conviction extraction unreliable.")
            return None

        try:
            confidence_block = decision_state.get('confidence', {})
            if isinstance(confidence_block, dict):
                conv = confidence_block.get('conviction')
                if conv is not None:
                    return conv

            for key in ('final_conviction', 'conviction'):
                val = decision_state.get(key)
                if val is not None:
                    return val
        except Exception as e:
            logger.warning(f"F‑21: failed to extract conviction from decision_state: {e}")
            return None

        logger.warning(
            "No conviction found in decision_state keys: "
            "confidence.conviction, final_conviction, conviction."
        )
        return None

    def _check_decision_trace_consistency(self, result: AnalysisResult) -> Dict[str, Any]:
        decision_state = getattr(result, '_decision_state', {})
        decision_conviction = self._extract_conviction_from_state(decision_state)

        confidence_trace = getattr(result, '_confidence_trace', {}) or {}
        trace_conviction = None
        if isinstance(confidence_trace, dict):
            stability_trace = confidence_trace.get('stability', {})
            if isinstance(stability_trace, dict):
                trace_conviction = stability_trace.get('decision_conviction')

        if decision_conviction is not None and trace_conviction is not None:
            _diff = abs(decision_conviction - trace_conviction)
            if _diff > self.step_tolerance:
                return {
                    'error': {
                        'type': 'conviction_mismatch',
                        'message': (
                            f"Conviction mismatch: decision_state={decision_conviction}, "
                            f"trace={trace_conviction}"
                        ),
                    }
                }
            # F-106 (app35): sub-tolerance divergence warning.
            # Catches the F-87 class (floor-vs-round, ~1e-4) even when
            # abs diff < step_tolerance. WARNING only — pipeline continues.
            if _diff > 1e-6:
                return {
                    'warning': {
                        'type': 'conviction_divergence_warning',
                        'message': (
                            f'Conviction diff {_diff:.6f} below '
                            f'step_tolerance ({self.step_tolerance}) but '
                            f'above floor (1e-6). Possible floor-vs-round '
                            f'divergence (see F-87).'
                        ),
                        'diff': round(_diff, 8),
                        'tolerance': self.step_tolerance,
                    }
                }
            return {}
        elif decision_conviction is not None and trace_conviction is None:
            logger.warning(
                "Confidence trace does not contain stability.decision_conviction; "
                "conviction consistency is NOT VERIFIABLE."
            )
            return {
                'warning': {
                    'type': 'conviction_trace_missing',
                    'message': 'conviction consistency not verifiable due to missing trace'
                }
            }
        return {}

    def _check_classification_consistency(self, result: AnalysisResult) -> Dict[str, Any]:
        classification = getattr(result, 'classification', None)
        if classification is None:
            return {'warning': {'type': 'classification_missing', 'message': 'Classification missing'}}

        best_label = getattr(classification, 'best_label', None)
        memberships = getattr(classification, 'memberships', {})

        if not isinstance(memberships, dict):
            return {
                'error': {
                    'type': 'classification_memberships',
                    'message': f'memberships is not dict ({type(memberships).__name__})',
                }
            }

        total = sum(memberships.values())
        if abs(total - 1.0) > self.membership_sum_tolerance:
            return {
                'error': {
                    'type': 'membership_sum',
                    'message': f'Membership sum {total:.3f} outside tolerance',
                }
            }

        max_membership = max(memberships.values()) if memberships else 0.0
        max_labels = [k for k, v in memberships.items() if abs(v - max_membership) < 1e-9]

        if self.strict_best_label and best_label not in max_labels:
            return {
                'error': {
                    'type': 'best_label',
                    'message': f'best_label "{best_label}" does not match max membership label(s) {max_labels}',
                }
            }

        info = []
        if len([v for v in memberships.values() if v > 0]) == 1:
            info.append({
                'type': 'classification_deterministic',
                'message': 'Classification is deterministic (single membership).'
            })
        return {'info': info}

    def _check_recommendation_consistency(self, result: AnalysisResult) -> Dict[str, Any]:
        decision_state = getattr(result, '_decision_state', {})
        decision_usable = decision_state.get('decision_usable', True)
        recommendation = (
            decision_state.get('canonical_recommendation')
            or decision_state.get('recommendation')
            or getattr(result, 'recommendation', None)
        )
        gate = (decision_state.get('confidence') or {}).get('gate')

        if not decision_usable or gate == 'NO_VERDICT':
            if recommendation is not None and str(recommendation).strip():
                logger.warning(
                    "Recommendation exists (%s) despite decision_usable=False or NO_VERDICT gate.",
                    recommendation,
                )
                return {
                    'warning': {
                        'type': 'recommendation_no_verdict',
                        'message': f'recommendation "{recommendation}" present in NO_VERDICT state'
                    }
                }
        return {}

    # -----------------------------------------------------------------
    # ✅ Fix: _check_narrative حالا با str و dict هر دو کار می‌کند
    # -----------------------------------------------------------------
    # =====================================================================
    # ✅ E-5 FIX: EffectLedger ↔ ScorePath invariant
    # =====================================================================
    def _check_effect_score_consistency(self, result: AnalysisResult) -> Dict[str, Any]:
        """
        Verify that the score delta (final_score - weighted_module_score)
        equals the total_applied_effect reported by factor_registry.

        Rationale:
            - weighted_module_score = score after all module-level effects
            - final_score = score after pipeline-level effects
              (policy, interaction, flags, missing_data, risk,
               growth_recovery, opportunity_booster, finalize)
            - FactorRegistry's total_applied_effect should sum exactly
              those pipeline-level effects.
            - Any mismatch indicates:
                * a pipeline effect applied without registry
                * a registry effect that failed to apply
                * a rounding/order bug

        Returns:
            {} → check skipped (insufficient data)
            {'error': {...}} → mismatch beyond tolerance
            {'info': {...}} → consistent
        """
        score_pipeline = getattr(result, 'score_pipeline', None)
        if not isinstance(score_pipeline, dict):
            score_pipeline = getattr(result, '_score_pipeline', None)
        if not isinstance(score_pipeline, dict):
            return {'info': [{
                'type': 'effect_score_consistency_skipped',
                'reason': 'score_pipeline missing or non-dict',
            }]}

        effect_summary = getattr(result, 'effect_summary', None)
        if not isinstance(effect_summary, dict):
            return {'info': [{
                'type': 'effect_score_consistency_skipped',
                'reason': 'effect_summary missing or non-dict',
            }]}

        weighted = score_pipeline.get('weighted_module_score')
        final = score_pipeline.get('final_score')
        effect_total = effect_summary.get('total_applied_effect')

        if weighted is None or final is None or effect_total is None:
            return {}

        try:
            weighted_f = float(weighted)
            final_f = float(final)
            effect_total_f = float(effect_total)
        except (TypeError, ValueError):
            return {
                'error': {
                    'type': 'effect_score_consistency',
                    'message': 'Non-numeric values in score_pipeline / effect_summary',
                    'weighted_module_score': weighted,
                    'final_score': final,
                    'total_applied_effect': effect_total,
                }
            }

        score_delta = final_f - weighted_f
        diff = abs(score_delta - effect_total_f)
        tolerance = getattr(self, 'canonical_tolerance', 1e-4)
        # R-6: scale-aware tolerance. Fixed 0.05 was coarse for
        # large effects (e.g. 30.0) and too generous for tiny ones.
        #
        # P34: add 0.01 absolute floor to account for pipeline
        # rounding. pipeline.py rounds `total_applied_effect` and
        # `final_score_canonical` to 2 decimals; combined artifact
        # is up to ±0.01, which exceeds the scale-only tolerance
        # for effects < ~3.0.
        practical_tolerance = max(
            tolerance,
            0.001 * abs(effect_total_f),
            0.01,
        )

        if diff > practical_tolerance:
            return {
                'error': {
                    'type': 'effect_score_consistency',
                    'message': (
                        f"EffectLedger ↔ ScorePath mismatch: "
                        f"score_delta={score_delta:.4f} vs "
                        f"total_applied_effect={effect_total_f:.4f} "
                        f"(diff={diff:.4f} > tol={practical_tolerance})"
                    ),
                    'weighted_module_score': weighted_f,
                    'final_score': final_f,
                    'score_delta': round(score_delta, 6),
                    'total_applied_effect': effect_total_f,
                    'diff': round(diff, 6),
                    'tolerance': practical_tolerance,
                }
            }

        return {
            'info': {
                'type': 'effect_score_consistent',
                'weighted_module_score': round(weighted_f, 4),
                'final_score': round(final_f, 4),
                'score_delta': round(score_delta, 4),
                'total_applied_effect': round(effect_total_f, 4),
                'diff': round(diff, 6),
            }
        }

    def _check_narrative(self, result: AnalysisResult) -> Dict[str, Any]:
        """
        ✅ Fix: از نسخه core_base v52.34، AnalysisResult.narrative می‌تواند
        هم str باشد و هم dict (شامل executive_summary و ...).
        """
        narrative_raw = getattr(result, 'narrative', '')

        # استخراج متن قابل بررسی
        if isinstance(narrative_raw, dict):
            # ترتیب اولویت: executive_summary → thesis → ""
            narrative_text = (
                narrative_raw.get('executive_summary')
                or narrative_raw.get('thesis')
                or ""
            )
            if not isinstance(narrative_text, str):
                narrative_text = str(narrative_text) if narrative_text is not None else ""
        elif isinstance(narrative_raw, str):
            narrative_text = narrative_raw
        else:
            narrative_text = ""

        if len(narrative_text.strip()) < self.min_narrative_length:
            return {
                'warning': {
                    'type': 'narrative_length',
                    'message': (
                        f'Narrative too short ({len(narrative_text)} chars '
                        f'< {self.min_narrative_length}); '
                        f'source type={type(narrative_raw).__name__}'
                    ),
                }
            }
        # UNKNOWN-IV-001: Narrative consistency with numeric evidence is not implemented here.
        # It is assumed to be handled elsewhere or future work.
        return {}

    def _check_narrative_consistency(self, result: AnalysisResult) -> Dict[str, Any]:
        """F.4b: narrative ↔ numeric consistency via NarrativeConsistencyValidator."""
        try:
            from narrative_consistency import NarrativeConsistencyValidator
        except ImportError as e:
            return {
                'info': [{
                    'type': 'narrative_consistency_skipped',
                    'message': f'narrative_consistency not importable: {e}',
                }]
            }

        try:
            ds = getattr(result, '_decision_state', {}) or {}
            fd = {
                'final_score_canonical': getattr(result, 'final_score_canonical', None),
                'canonical_recommendation': ds.get('canonical_recommendation'),
                'display_recommendation': ds.get('display_recommendation'),
            }
            risk_level = getattr(result, '_risk_level', None)
            fake_dict = {
                'final_decision': fd,
                'decision_state': ds,
                'risk_payload': {'fundamental': {'level': risk_level}},
            }
            validator = NarrativeConsistencyValidator()
            report = validator.validate(fake_dict)
        except Exception as e:
            logger.exception('F.4b: narrative consistency validator crashed')
            return {
                'error': {
                    'type': 'check_crashed',
                    'check_name': 'narrative_consistency',
                    'message': f'{type(e).__name__}: {e}',
                }
            }

        if report.get('count', 0) == 0:
            return {
                'info': [{
                    'type': 'narrative_consistency_ok',
                    'message': 'No anomalies detected',
                }]
            }

        # F.4b: emit as warning (not error) in first release.
        return {
            'warning': {
                'type': 'narrative_consistency',
                'message': f"Found {report['count']} anomaly(ies) in narrative consistency",
                'anomalies': report.get('anomalies', []),
            }
        }

    # =====================================================================
    # app5 / ISSUE-04: Contract status consistency
    # =====================================================================
    def _check_contract_status_consistency(self, result: AnalysisResult) -> Dict[str, Any]:
        """
        app5 / ISSUE-04: verify contract_registry and AUTHORITY_MATRIX agree.

        Checks:
            1. ACTIVE + blocks_decision=True in registry MUST appear in
               AUTHORITY_MATRIX.contract_status_registry with status ACTIVE.
            2. UNRESOLVED in registry MUST be UNRESOLVED in AUTHORITY_MATRIX.
            3. All status values MUST be valid ContractStatus members.

        Never raises. Returns {'info': [...]} or {'warning': {...}}.
        """
        import json as _json
        import os as _os

        try:
            from contract_registry import (
                CONTRACT_REGISTRY, validate_registry_integrity,
            )
        except ImportError as _e:
            return {'info': [{
                'type': 'contract_status_skipped',
                'message': 'contract_registry not importable: ' + str(_e),
            }]}

        try:
            from system_state import ContractStatus
            _valid = set(e.value for e in ContractStatus)
        except Exception as _e:
            return {'info': [{
                'type': 'contract_status_skipped',
                'message': 'ContractStatus unavailable: ' + str(_e),
            }]}

        _matrix_reg = {}
        _mp = 'AUTHORITY_MATRIX.json'
        if _os.path.isfile(_mp):
            try:
                with open(_mp, 'r', encoding='utf-8') as _f:
                    _m = _json.load(_f)
                _mr = _m.get('contract_status_registry')
                if isinstance(_mr, dict):
                    _matrix_reg = _mr
            except Exception:
                _matrix_reg = {}

        issues = []
        for cid, spec in CONTRACT_REGISTRY.items():
            if spec.status == 'ACTIVE' and getattr(spec, 'blocks_decision', False):
                if cid not in _matrix_reg:
                    issues.append({'contract_id': cid,
                                   'reason': 'blocks_decision=True but absent from AUTHORITY_MATRIX'})
            if spec.status == 'UNRESOLVED' and cid in _matrix_reg:
                if _matrix_reg[cid].get('status') != 'UNRESOLVED':
                    issues.append({'contract_id': cid,
                                   'reason': 'UNRESOLVED mismatch with AUTHORITY_MATRIX'})
            if spec.status not in _valid:
                issues.append({'contract_id': cid,
                               'reason': 'invalid status ' + repr(spec.status)})

        for cid, entry in _matrix_reg.items():
            if isinstance(entry, dict):
                st = entry.get('status')
                if st not in _valid:
                    issues.append({'contract_id': cid,
                                   'reason': 'invalid status in matrix ' + repr(st)})

        try:
            for _i in validate_registry_integrity():
                issues.append({'contract_id': '?', 'reason': _i})
        except Exception:
            pass

        if issues:
            return {'warning': {
                'type': 'contract_status_inconsistency',
                'message': str(len(issues)) + ' contract status issue(s)',
                'issues': issues[:10],
            }}

        return {'info': [{
            'type': 'contract_status_consistent',
            'message': 'contract_registry / AUTHORITY_MATRIX / system_state consistent',
            'contracts_checked': len(CONTRACT_REGISTRY),
            'matrix_entries_checked': len(_matrix_reg),
        }]}

    # =====================================================================
    # app6 / ISSUE-01: Stars authority invariant
    # =====================================================================
    def _check_stars_authority_invariant(self, result: AnalysisResult) -> Dict[str, Any]:
        """
        app6 / ISSUE-01: enforce STARS_AUTHORITY_CONTRACT invariants.

        Invariants:
            final_stars <= base_stars
            final_stars <= policy_cap (max_allowed_stars in decision_trace)

        Never raises. Returns {'info': [...]} or {'error': {...}}.
        """
        try:
            from decision_contract import STARS_AUTHORITY_CONTRACT
        except ImportError as _e:
            return {'info': [{
                'type': 'stars_authority_skipped',
                'message': 'STARS_AUTHORITY_CONTRACT not importable: ' + str(_e),
            }]}

        dt = getattr(result, '_decision_trace', None)
        if not isinstance(dt, dict) or not dt:
            return {'info': [{
                'type': 'stars_authority_skipped',
                'message': 'decision_trace missing or empty',
            }]}

        base = dt.get('base_stars')
        final = dt.get('final_stars')
        cap = dt.get('max_allowed_stars')

        def _is_int(v):
            return isinstance(v, int) and not isinstance(v, bool)

        if not (_is_int(base) and _is_int(final) and _is_int(cap)):
            return {'info': [{
                'type': 'stars_authority_skipped',
                'message': 'base/final/cap not all ints',
                'base': base, 'final': final, 'cap': cap,
            }]}

        issues = []
        if final > base:
            issues.append({'rule': 'final_stars <= base_stars',
                           'base': base, 'final': final})
        if final > cap:
            issues.append({'rule': 'final_stars <= policy_cap',
                           'cap': cap, 'final': final})

        if issues:
            return {'error': {
                'type': 'stars_authority_violation',
                'message': 'STARS_AUTHORITY_CONTRACT violated',
                'issues': issues,
            }}

        return {'info': [{
            'type': 'stars_authority_ok',
            'base_stars': base,
            'final_stars': final,
            'policy_cap': cap,
        }]}

    # =====================================================================
    # app7 / ISSUE-02: Data risk channels invariant
    # =====================================================================
    def _check_data_risk_channels_invariant(self, result: AnalysisResult) -> Dict[str, Any]:
        """
        app7 / ISSUE-02: verify DATA_RISK_CHANNELS contract invariants.

        Two channels (from core_base.risk_engine):
            A. GATE        — data_risk_gate_policy
            B. DECISION-RISK — decision_risk_data_weight (checked elsewhere)

        Invariants enforced here:
            - data_risk_gate_policy is in valid set
            - if gate_policy == 'none' then gate_applied must be False
            - gate_applied must be bool

        Never raises. Returns {'info': [...]} or {'warning': {...}}.
        """
        dc = getattr(result, '_decision_confidence', None)
        if not isinstance(dc, dict) or not dc:
            return {'info': [{
                'type': 'data_risk_channels_skipped',
                'message': 'decision_confidence missing or empty',
            }]}

        gate_policy = dc.get('data_risk_gate_policy')
        gate_applied = dc.get('data_risk_gate_applied')
        dr_level = dc.get('data_risk_level')

        if gate_policy is None:
            return {'info': [{
                'type': 'data_risk_channels_skipped',
                'message': 'data_risk_gate_policy not present',
            }]}

        _valid = {'none', 'cap_full_to_conditional', 'cap_to_weak', 'block_decision'}
        issues = []
        if gate_policy not in _valid:
            issues.append({'rule': 'gate_policy in valid set',
                           'value': gate_policy, 'valid': sorted(_valid)})
        if not isinstance(gate_applied, bool):
            issues.append({'rule': 'gate_applied must be bool',
                           'value': gate_applied})
        if gate_policy == 'none' and gate_applied is True:
            issues.append({'rule': 'gate_policy=none implies gate_applied=False',
                           'gate_policy': gate_policy,
                           'gate_applied': gate_applied})

        if issues:
            return {'warning': {
                'type': 'data_risk_channels_inconsistency',
                'message': str(len(issues)) + ' channel issue(s)',
                'issues': issues,
            }}

        return {'info': [{
            'type': 'data_risk_channels_ok',
            'gate_policy': gate_policy,
            'gate_applied': gate_applied,
            'data_risk_level': dr_level,
        }]}

    # =====================================================================
    # app14 / ISSUE-08: Cross-layer decision consistency
    # =====================================================================
    def _check_cross_layer_decision_consistency(self, result: AnalysisResult) -> Dict[str, Any]:
        """
        app14 / ISSUE-08: verify final_score / stars / recommendation
        agree across: result, score_pipeline, decision_trace, decision_state.

        Never raises. Returns {'info': [...]} or {'error': {...}}.
        """
        canonical = getattr(result, 'final_score_canonical', None)
        sp = getattr(result, '_score_pipeline', None) or {}
        dt = getattr(result, '_decision_trace', None) or {}
        ds = getattr(result, '_decision_state', None) or {}

        if canonical is None or not isinstance(sp, dict) or not isinstance(dt, dict) or not isinstance(ds, dict):
            return {'info': [{
                'type': 'cross_layer_skipped',
                'message': 'one or more layers unavailable',
                'has_canonical': canonical is not None,
                'has_sp': bool(sp),
                'has_dt': bool(dt),
                'has_ds': bool(ds),
            }]}

        def _num(v):
            if isinstance(v, bool):
                return None
            if isinstance(v, (int, float)):
                return float(v)
            return None

        tol = getattr(self, 'canonical_tolerance', 1e-4)
        issues = []

        # --- 1. score agreement ---
        score_layers = {
            'result.final_score_canonical': _num(canonical),
            'score_pipeline.final_score': _num(sp.get('final_score')),
            'decision_trace.final_score': _num(dt.get('final_score')),
            'decision_state.final_score': _num(ds.get('final_score')),
        }
        present = {k: v for k, v in score_layers.items() if v is not None}
        if len(present) >= 2:
            spread = max(present.values()) - min(present.values())
            if spread > tol:
                issues.append({
                    'rule': 'score_agreement_across_layers',
                    'spread': round(spread, 6),
                    'values': {k: round(v, 4) for k, v in present.items()},
                })

        # --- 2. stars agreement ---
        stars_layers = {
            'decision_trace.final_stars': dt.get('final_stars'),
            'decision_state.stars.final': (ds.get('stars') or {}).get('final'),
            'result._stars': getattr(result, '_stars', None),
        }
        stars_clean = {k: v for k, v in stars_layers.items()
                       if isinstance(v, int) and not isinstance(v, bool)}
        if len(stars_clean) >= 2:
            vals = set(stars_clean.values())
            if len(vals) > 1:
                issues.append({
                    'rule': 'stars_agreement_across_layers',
                    'values': stars_clean,
                })

        # --- 3. recommendation agreement ---
        rec_layers = {
            'decision_trace.canonical_recommendation': dt.get('canonical_recommendation'),
            'decision_state.canonical_recommendation': ds.get('canonical_recommendation'),
            'result.recommendation': getattr(result, 'recommendation', None),
        }
        rec_clean = {k: v for k, v in rec_layers.items()
                     if isinstance(v, str) and v.strip()}
        if len(rec_clean) >= 2:
            vals = set(rec_clean.values())
            if len(vals) > 1:
                issues.append({
                    'rule': 'recommendation_agreement_across_layers',
                    'values': rec_clean,
                })

        _total = len(present) + len(stars_clean) + len(rec_clean)
        if _total < 2:
            return {'info': [{
                'type': 'cross_layer_skipped',
                'reason': 'fewer_than_2_values_across_all_domains',
                'score_layers_checked': len(present),
                'stars_layers_checked': len(stars_clean),
                'recommendation_layers_checked': len(rec_clean),
            }]}

        if issues:
            return {'error': {
                'type': 'cross_layer_decision_inconsistency',
                'message': str(len(issues)) + ' cross-layer issue(s)',
                'issues': issues,
            }}

        return {'info': [{
            'type': 'cross_layer_decision_ok',
            'score_layers_checked': len(present),
            'stars_layers_checked': len(stars_clean),
            'recommendation_layers_checked': len(rec_clean),
        }]}

    # =====================================================================
    # app30 / ISSUE-15: config_hash drift detection
    # =====================================================================
    def _check_config_hash_against_current(self, result: AnalysisResult) -> Dict[str, Any]:
        """app30 / ISSUE-15: compare result.config_hash with current config.

        Info-only. Never raises.
        """
        import hashlib as _hl
        import json as _js
        try:
            from core_base import make_serializable as _ms
        except Exception:
            _ms = None

        result_hash = getattr(result, 'config_hash', None)
        if not result_hash:
            return {'info': [{
                'type': 'config_hash_check_skipped',
                'reason': 'result.config_hash missing',
            }]}

        try:
            current_hash = _hl.sha256(
                _js.dumps(_ms(self.config.config), sort_keys=True,
                          ensure_ascii=False).encode('utf-8')
            ).hexdigest()[:16]
        except Exception as e:
            return {'info': [{
                'type': 'config_hash_check_skipped',
                'reason': 'current hash failed: {}: {}'.format(
                    type(e).__name__, e),
            }]}

        if current_hash == result_hash:
            return {'info': [{
                'type': 'config_hash_consistent',
                'config_hash': result_hash,
            }]}

        return {'info': [{
            'type': 'config_hash_drift',
            'result_hash': result_hash,
            'current_hash': current_hash,
            'issue_id': 'ISSUE-15',
            'note': ('Result was computed with a different config than '
                     'the current one. This is a reproducibility notice, '
                     'NOT a defect. See ISSUE_15_CONFIG_HASH_DRIFT.'),
        }]}

    # =====================================================================
    # Phase G12: AUTHORITY_MATRIX cross-verification
    # =====================================================================
    def _check_authority_matrix(self, result: AnalysisResult) -> Dict[str, Any]:
        """
        Phase G12: cross-verify AUTHORITY_MATRIX.json against actual files.

        Contract:
            - Never raises.
            - Never returns 'error' (governance drift is informational, not fatal).
            - If AUTHORITY_MATRIX.json missing  -> info (skipped)
            - If file unreadable or malformed   -> info (skipped)
            - If canonical_source file missing  -> warning (drift detected)
            - If all present                    -> info (verified count)

        F-107 (app35): This docstring accurately describes POST-app16
        behavior. Historical mismatch: pre-app16 code returned 'error'
        (fatal) despite this docstring saying 'warning'. app16 (F-60)
        corrected the code to match the docstring. Current invariant:
        this check NEVER returns 'error'. If a future change makes it
        fatal, this note MUST be updated and the change approved by owner.
        """
        import json as _json
        import os as _os

        matrix_path = "AUTHORITY_MATRIX.json"
        if not _os.path.isfile(matrix_path):
            return {
                'info': [{
                    'type': 'authority_matrix_skipped',
                    'message': (
                        'AUTHORITY_MATRIX.json not present; '
                        'skipping cross-verification (non-blocking).'
                    ),
                }]
            }

        try:
            with open(matrix_path, "r", encoding="utf-8") as _f:
                matrix = _json.load(_f)
        except Exception as _e:
            return {
                'info': [{
                    'type': 'authority_matrix_unreadable',
                    'message': (
                        'Could not read AUTHORITY_MATRIX.json: '
                        + type(_e).__name__ + ': ' + str(_e)
                    ),
                }]
            }

        if not isinstance(matrix, dict):
            return {
                'info': [{
                    'type': 'authority_matrix_malformed',
                    'message': 'AUTHORITY_MATRIX.json root is not a dict',
                }]
            }

        domains = matrix.get("domains", {})
        if not isinstance(domains, dict) or not domains:
            return {
                'info': [{
                    'type': 'authority_matrix_empty',
                    'message': 'AUTHORITY_MATRIX.json has no domains',
                }]
            }

        missing_files = []
        verified = 0
        for domain_name, spec in domains.items():
            if not isinstance(spec, dict):
                continue
            src = spec.get("canonical_source")
            if not isinstance(src, str) or not src.strip():
                continue
            # canonical_source format: "file.py" or "file.py::symbol"
            file_part = src.split("::", 1)[0].strip()
            if not file_part:
                continue
            if not _os.path.isfile(file_part):
                missing_files.append({
                    "domain": domain_name,
                    "canonical_source": src,
                    "file": file_part,
                })
            else:
                verified += 1

        if missing_files:
            # app16 (F-60): changed from error to warning.
            # A missing governance source file MUST NOT abort
            # pipeline.run. The drift is surfaced in warnings
            # (validate() collects it, valid stays True).
            return {
                'warning': {
                    'type': 'authority_matrix_drift',
                    'message': (
                        str(len(missing_files)) + " domain(s) declare a "
                        "canonical_source file that does not exist. "
                        "Verified=" + str(verified) + ", missing="
                        + str(len(missing_files))
                    ),
                    'missing_files': missing_files[:10],
                }
            }

        return {
            'info': [{
                'type': 'authority_matrix_verified',
                'message': 'All ' + str(verified) + ' canonical_source files present',
                'domains_verified': verified,
            }]
        }