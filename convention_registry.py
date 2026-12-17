# CONVENTION_REGISTRY.py (v1.1.2 — F-176: M1..M999 canonical; W/O removed)
"""
Canonical Convention Registry for FIS.

Reference: DECISION_SEMANTICS.md
Reference: roadmap §0.4

Each CONVENTION is an executable contract:
    - id            — unique identifier
    - description   — what the convention asserts
    - value         — canonical value (a string, dict, list, etc.)
    - enforced_by   — callable that raises ConventionViolation on mismatch
    - consumers     — list of module paths that MUST honour this convention
    - since         — version at which this convention was frozen

Consumers MUST import and read at module import time:
    from convention_registry import CONVENTIONS
    PERIOD_KEY_FORMAT = CONVENTIONS["period_key_format"].value

Any drift detected in `enforce_all()` aborts with ConventionViolation.
"""
MODULE_VERSION = "v1.1.3"  # Patch15: strict canonical M keys; reject padded aliases


class ConventionViolation(Exception):
    """Raised when a declared convention is not honored by an observed value."""


class Convention:
    def __init__(self, id_, description, value, enforced_by=None,
                 consumers=None, since="v1.0.0"):
        self.id = id_
        self.description = description
        self.value = value
        self.enforced_by = enforced_by
        self.consumers = list(consumers or [])
        self.since = since

    def __repr__(self):
        return "Convention(%s)" % self.id


# ─────────────────────────────────────────────────────────────────────
#  Convention 1: period_key_format
# ─────────────────────────────────────────────────────────────────────
PERIOD_KEY_FORMAT_MARKET = "%Y-%m-%d"
PERIOD_KEY_FORMAT_FINANCIAL = "%YQn"  # n = 1..4


def _enforce_period_key_format(observed, kind="canonical"):
    """CR-05 FIX: explicit kind-based dispatch.

    kind="canonical" (default): M1..M999 + M00 sentinel
        - M1..M999 accepted (no padding)
        - M01..M09 rejected (no silent normalization)
        - M00 accepted (unassigned-period sentinel)
        - W/O prefixes rejected (removed in F-176, 2026-11-01)
        - calendar dates and YYYYQn/YYYYHn REJECTED

    kind="legacy" (opt-in): YYYYQn (n=1..4) or YYYYHn (n=1..2)
        - only for migration from pre-Phase-0 artifacts

    kind="market" (opt-in): YYYY-MM-DD
        - real calendar validation via datetime.date
        - 2026-02-30 or 2026-99-99 REJECTED
    """
    import re
    from datetime import date as _date

    if not isinstance(observed, str) or not observed:
        raise ConventionViolation(
            "period_key_format[%s]: input must be non-empty str, got %r"
            % (kind, observed)
        )

    if kind == "canonical":
        # Patch15: exact M1..M999 canonical labels; M00 is sentinel only.
        ok_canonical = re.fullmatch(r"M[1-9]\d{0,2}", observed)
        ok_sentinel = (observed == "M00")
        if not (ok_canonical or ok_sentinel):
            raise ConventionViolation(
                "period_key_format[canonical]: %r does not match "
                "exact M1..M999 (M00 = sentinel); padded M01..M09 are rejected; "
                "W/O prefixes removed; calendar dates and legacy YYYYQn/YYYYHn are NOT canonical"
                % observed
            )
        return True

    if kind == "legacy":
        ok_q = re.match(r"^[0-9]{4}Q[1-4]$", observed)
        ok_h = re.match(r"^[0-9]{4}H[12]$", observed)
        if not (ok_q or ok_h):
            raise ConventionViolation(
                "period_key_format[legacy]: %r does not match "
                "YYYYQn (n=1..4) or YYYYHn (n=1..2)"
                % observed
            )
        return True

    if kind == "market":
        m = re.match(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$", observed)
        if not m:
            raise ConventionViolation(
                "period_key_format[market]: %r does not match YYYY-MM-DD"
                % observed
            )
        try:
            _date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError as e:
            raise ConventionViolation(
                "period_key_format[market]: %r is not a valid "
                "calendar date: %s" % (observed, e)
            )
        return True

    raise ConventionViolation(
        "period_key_format: unknown kind %r "
        "(expected 'canonical' / 'legacy' / 'market')" % kind
    )


# ─────────────────────────────────────────────────────────────────────
#  Convention 2: rank_delta_sign
# ─────────────────────────────────────────────────────────────────────
RANK_DELTA_SIGN_RULE = "previous_rank - current_rank (positive = improvement)"


def _enforce_rank_delta_sign(prev_rank, curr_rank, observed_delta):
    expected = prev_rank - curr_rank
    if observed_delta != expected:
        raise ConventionViolation(
            "rank_delta_sign: expected %d, observed %d "
            "(rule: prev - curr)" % (expected, observed_delta)
        )
    return True


# ─────────────────────────────────────────────────────────────────────
#  Convention 3: evidence_status vocabulary
# ─────────────────────────────────────────────────────────────────────
EVIDENCE_STATUS_VALUES = frozenset({
    "PROVEN", "PARTIALLY_PROVEN", "PLAUSIBLE",
    "UNPROVEN", "NOT_EXECUTED", "NOT_APPLICABLE",
    "UNKNOWN", "BLOCKED",
})


def _enforce_evidence_status(observed):
    if observed not in EVIDENCE_STATUS_VALUES:
        raise ConventionViolation(
            "evidence_status: %r not in %s"
            % (observed, sorted(EVIDENCE_STATUS_VALUES))
        )
    return True


# ─────────────────────────────────────────────────────────────────────
#  Convention 4: effect_type enum (mirrors threshold_contract.EffectType)
# ─────────────────────────────────────────────────────────────────────
EFFECT_TYPE_VALUES = frozenset({
    "numeric", "diagnostic", "gate", "gate_boundary", "constraint",
    "risk", "risk_critical", "risk_level", "risk_modifier",
    "flag", "classification", "policy_modifier", "weight_adjustment",
    "score_cap", "star_cap", "star_rating", "confidence_modifier",
    "score_set", "branch_selection", "risk_points", "decision_gate",
    "detection", "classification_boundary", "data_trust_gate",
    "risk_level_boundary", "stability_floor", "star_boundary",
    "numeric_flag", "hard_constraint", "diagnostic_only",
    "quality_band", "quality_modifier", "penalty", "pipeline_adjustment",
})


def _enforce_effect_type(observed):
    if observed not in EFFECT_TYPE_VALUES:
        raise ConventionViolation(
            "effect_type: %r not in %s"
            % (observed, sorted(EFFECT_TYPE_VALUES))
        )
    return True


# ─────────────────────────────────────────────────────────────────────
#  Convention 5: reliability semantics
# ─────────────────────────────────────────────────────────────────────
RELIABILITY_SEMANTICS = {
    "scale": "0..1",
    "combination_rule": "min(components) unless a weighted rule is declared",
    "fallback_reliability": 0.5,
    "below_threshold_action": "mark_degraded",
    "threshold": 0.5,
}


def _enforce_reliability(observed):
    if not isinstance(observed, (int, float)):
        raise ConventionViolation(
            "reliability: non-numeric %r" % (observed,)
        )
    if not (0.0 <= observed <= 1.0):
        raise ConventionViolation(
            "reliability: out of [0,1] range %r" % (observed,)
        )
    return True


# ─────────────────────────────────────────────────────────────────────
#  Convention 6: result_schema_version
# ─────────────────────────────────────────────────────────────────────
RESULT_SCHEMA_VERSION = "1.0"
SEMANTIC_SCHEMA_VERSION = "1.0"
OUTPUT_SERIALIZATION_SCHEMA_VERSION = "1.0"


def _enforce_schema_version(observed):
    if observed not in (RESULT_SCHEMA_VERSION,):
        raise ConventionViolation(
            "result_schema_version: expected %r, observed %r"
            % (RESULT_SCHEMA_VERSION, observed)
        )
    return True


# ─────────────────────────────────────────────────────────────────────
#  Convention 7: module_version_source
# ─────────────────────────────────────────────────────────────────────
MODULE_VERSION_SOURCE = "each module's own MODULE_VERSION attribute"
MODULE_VERSION_EXTRACTION = "ast.parse -> Module.body Assign -> str Constant"
MODULE_VERSION_FALLBACKS = ["__version__"]


# ─────────────────────────────────────────────────────────────────────
#  Convention 8: comparability_warning_sources
# ─────────────────────────────────────────────────────────────────────
COMPARABILITY_WARNING_SOURCES = {
    "primary": "comparison_session.check_comparability (10 axes)",
    "projection": "analysis_summary._build_comparability_warnings (3 types)",
    "rule": "projection must be a view of primary; no independent computation",
    "resolution": "GAP-03 pending — see register",
}


# ─────────────────────────────────────────────────────────────────────
#  Convention 9: blocked_handling_policy
# ─────────────────────────────────────────────────────────────────────
BLOCKED_HANDLING_POLICY = {
    "BLOCKED": "continue with decision_usable=False, reason recorded",
    "FAIL": "raise FISError — analysis cannot proceed",
    "UNPROVEN": "continue with reduced reliability",
    "PASS": "continue normally",
}


def _enforce_blocked_policy(observed, behavior):
    expected = BLOCKED_HANDLING_POLICY.get(observed)
    if expected is None:
        raise ConventionViolation(
            "blocked_handling_policy: unknown state %r" % observed
        )
    if behavior != expected:
        raise ConventionViolation(
            "blocked_handling_policy[%s]: expected %r, observed %r"
            % (observed, expected, behavior)
        )
    return True


# ─────────────────────────────────────────────────────────────────────
#  Convention 10: consumer_producer_boundaries
# ─────────────────────────────────────────────────────────────────────
CONSUMER_PRODUCER_BOUNDARIES = {
    "threshold_registry": {
        "producers": ["threshold_registry.py"],
        "consumers": ["threshold_manager.py", "pipeline.py", "engines_part2.py"],
        "write_authority": "threshold_registry.py::_add_threshold only",
    },
    "effect_ledger": {
        "producers": ["effect_ledger.py"],
        "consumers": ["threshold_manager.py", "factor_registry.py", "pipeline.py"],
        "write_authority": "effect_ledger.py::_add_effect only",
    },
    "decision_features": {
        "producers": ["decision_features.py::extract_features"],
        "consumers": ["decision_engine.py", "orchestrator.py"],
        "write_authority": "decision_features.py only",
    },
    "sector_rank_trajectory": {
        "producers": [
            "relative_trend_engine.py::compute_sector_rank_trajectory",
            "relative_trend_engine.py::build_trajectory_from_peer_series",
            "enrich_trend_files.py::main",
        ],
        "consumers": [
            "decision_features.py::extract_features",
            "orchestrator.py::_compute_sector_rank_trajectory_for_result",
        ],
        "write_authority": "relative_trend_engine.py",
    },
}


# ─────────────────────────────────────────────────────────────────────
#  REGISTRY
# ─────────────────────────────────────────────────────────────────────
# ───────────────────────────────────────────────────────
#  CR-02 / CR-06: Cross-registry consistency enforcement
# ───────────────────────────────────────────────────────
def _normalize_rule_phrase(text):
    """Lowercase + collapse whitespace for tolerant matching."""
    import re as _re
    if not isinstance(text, str):
        return ""
    return _re.sub(r"\s+", " ", text.strip().lower())


def _enforce_rank_delta_sync(observed=None):
    """CR-02: convention_registry and contract_registry must
    agree on the rank_delta sign rule.

    SKIP when contract_registry is not importable.
    FAIL when both are present but phrases diverge.
    """
    try:
        from contract_registry import CONTRACT_REGISTRY
    except Exception:
        return True  # counterpart unavailable; skip

    spec = CONTRACT_REGISTRY.get("RANK_DELTA_SIGN")
    if spec is None:
        raise ConventionViolation(
            "rank_delta_sign_sync: contract_registry has no "
            "RANK_DELTA_SIGN contract; nothing to agree with."
        )

    notes = getattr(spec, "notes", "") or ""
    norm_notes = _normalize_rule_phrase(notes)
    norm_rule = _normalize_rule_phrase(RANK_DELTA_SIGN_RULE)

    required_tokens = ("previous_rank - current_rank", "positive = improvement")
    missing = [t for t in required_tokens
               if t not in norm_notes or t not in norm_rule]
    if missing:
        raise ConventionViolation(
            "rank_delta_sign_sync: rules diverge; "
            "missing token(s): %r" % (missing,)
        )
    return True


def _enforce_effect_type_sync(observed=None):
    """CR-06: EFFECT_TYPE_VALUES must equal threshold_contract.EffectType.

    SKIP when threshold_contract is not importable.
    FAIL on any symmetric difference.
    """
    try:
        from threshold_contract import EffectType
    except Exception:
        return True  # counterpart unavailable; skip

    canonical = frozenset(e.value for e in EffectType)
    drift = EFFECT_TYPE_VALUES.symmetric_difference(canonical)
    if drift:
        only_conv = sorted(EFFECT_TYPE_VALUES - canonical)
        only_enum = sorted(canonical - EFFECT_TYPE_VALUES)
        raise ConventionViolation(
            "effect_type_sync: drift detected; "
            "only_in_convention=%r; only_in_enum=%r"
            % (only_conv, only_enum)
        )
    return True


# ───────────────────────────────────────────────────────
#  CR-08: Consumers-list consistency scanner
# ───────────────────────────────────────────────────────
def _split_consumer_entry(entry):
    """Return (module_part, symbol_part_or_None).

    'module.py'                 -> ('module.py', None)
    'module.py::symbol'         -> ('module.py', 'symbol')
    'module.py::Class.method'   -> ('module.py', 'Class.method')
    """
    if not isinstance(entry, str) or not entry.strip():
        return (None, None)
    if "::" in entry:
        mod, sym = entry.split("::", 1)
        return (mod.strip(), sym.strip() or None)
    return (entry.strip(), None)


def _consumer_module_name(module_part):
    """Convert 'path/to/foo.py' or 'foo.py' to 'foo'."""
    if not module_part:
        return None
    base = module_part.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if base.endswith(".py"):
        base = base[:-3]
    return base or None


def scan_consumers_reality():
    """CR-08: walk every Convention.consumers entry and classify:
        importable           — module imports successfully
        module_not_imported  — ImportError / ModuleNotFoundError
        symbol_missing       — module OK, attribute path not found
        invalid_format       — empty / non-str

    Never raises.
    """
    import importlib
    report = {}
    for conv_id, conv in CONVENTIONS.items():
        declared = list(getattr(conv, "consumers", []) or [])
        importable = []
        module_not_imported = []
        symbol_missing = []
        invalid_format = []

        for entry in declared:
            # CR-08: entries prefixed with "doc:" are
            # documentation markers, not importable consumers.
            # Skip silently (they are intentionally non-resolvable).
            if isinstance(entry, str) and entry.startswith("doc:"):
                continue

            mod_part, sym_part = _split_consumer_entry(entry)
            if mod_part is None:
                invalid_format.append(entry)
                continue

            mod_name = _consumer_module_name(mod_part)
            if not mod_name:
                invalid_format.append(entry)
                continue

            try:
                mod = importlib.import_module(mod_name)
            except (ImportError, ModuleNotFoundError):
                module_not_imported.append(entry)
                continue
            except Exception as e:
                module_not_imported.append(
                    entry + " (import_error: " + type(e).__name__ + ")"
                )
                continue

            if sym_part is None:
                importable.append(entry)
                continue

            # Dotted attribute lookup
            obj = mod
            ok = True
            for attr in sym_part.split("."):
                if not attr:
                    ok = False
                    break
                obj = getattr(obj, attr, None)
                if obj is None:
                    ok = False
                    break
            if ok:
                importable.append(entry)
            else:
                symbol_missing.append(entry)

        report[conv_id] = {
            "declared": declared,
            "importable": importable,
            "module_not_imported": module_not_imported,
            "symbol_missing": symbol_missing,
            "invalid_format": invalid_format,
        }
    return report


def _enforce_consumers_consistency(observed=None, strict=False):
    """CR-08: report drift between declared consumers and reality.

    strict=False (default, used by enforce_all):
        Log drift; always return True.
    strict=True:
        Raise ConventionViolation on any drift.

    Never raises on import errors — those are drift DATA.
    """
    import logging as _lg
    log = _lg.getLogger(__name__)

    report = scan_consumers_reality()

    drift_lines = []
    for cid, info in report.items():
        if (info["module_not_imported"] or
                info["symbol_missing"] or
                info["invalid_format"]):
            parts = []
            if info["module_not_imported"]:
                parts.append("module_not_imported=" + repr(info["module_not_imported"]))
            if info["symbol_missing"]:
                parts.append("symbol_missing=" + repr(info["symbol_missing"]))
            if info["invalid_format"]:
                parts.append("invalid_format=" + repr(info["invalid_format"]))
            drift_lines.append(cid + ": " + "; ".join(parts))

    if not drift_lines:
        return True

    msg = (
        "consumers_consistency: %d convention(s) have drift "
        "between declared consumers and reality:\n  %s"
        % (len(drift_lines), "\n  ".join(drift_lines))
    )

    if strict:
        raise ConventionViolation(msg)

    log.warning(msg)
    return True


CONVENTIONS = {
    "period_key_format": Convention(
        id_="period_key_format",
        description="Canonical period_key formats (Phase 0 A-12 + F-176)",
        value={
            "canonical": {
                "financial": "M1..M999",
                "sentinel": "M00",
                "legacy_padded": "REJECTED",
                "accepts_single_digit": True,
            },
            "legacy_migration": {
                "quarter": "YYYYQn",
                "half": "YYYYHn",
            },
            "market_snapshot": "YYYY-MM-DD",
            "kinds": ["canonical", "legacy", "market"],
            "rule": (
                "canonical keys are exact M1..M999 (no padding or normalization). "
                "Calendar dates are NOT canonical; they exist "
                "solely as market_snapshot kind (opt-in via kind='market'). "
                "Legacy YYYYQn / YYYYHn accepted only via kind='legacy'. "
                "M00 is the unassigned-period sentinel. "
                "W/O prefixes removed (2026-11-01 F-176)."
            ),
            "order": "M1=oldest ... M999=newest (monotonic with time)",
        },
        enforced_by=_enforce_period_key_format,
        consumers=[
            "pipeline.py::Pipeline._derive_period_key",
            "trend_engine.py::period_ordinal",
            "history_store.py",
            "relative_trend_engine.py",
            "enrich_trend_files.py",
            "gui_display.py",
            "gui_core.py",
        ],
        since="v1.1.3",
    ),
    "rank_delta_sign": Convention(
        id_="rank_delta_sign",
        description="rank_delta = previous_rank - current_rank",
        value=RANK_DELTA_SIGN_RULE,
        enforced_by=_enforce_rank_delta_sign,
        consumers=[
            "relative_trend_engine.py",
            "enrich_trend_files.py",
            "decision_engine.py",
            "decision_features.py::extract_features",
        ],
        since="v1.0.0",
    ),
    "rank_delta_sign_sync": Convention(
        id_="rank_delta_sign_sync",
        description=(
            "rank_delta rule in convention_registry must agree "
            "with RANK_DELTA_SIGN in contract_registry (CR-02)"
        ),
        value={
            "canonical_phrase": RANK_DELTA_SIGN_RULE,
            "counterpart": "contract_registry.RANK_DELTA_SIGN.notes",
            "required_tokens": [
                "previous_rank - current_rank",
                "positive = improvement",
            ],
        },
        enforced_by=_enforce_rank_delta_sync,
        consumers=[
            "contract_registry.py",
            "decision_features.py",
            "relative_trend_engine.py",
            "enrich_trend_files.py",
        ],
        since="v1.1.2",
    ),
    "effect_type_sync": Convention(
        id_="effect_type_sync",
        description=(
            "EFFECT_TYPE_VALUES must equal threshold_contract.EffectType (CR-06)"
        ),
        value={
            "canonical_enum": "threshold_contract.EffectType",
            "mirror_frozenset": "convention_registry.EFFECT_TYPE_VALUES",
            "drift_action": "raise ConventionViolation",
        },
        enforced_by=_enforce_effect_type_sync,
        consumers=[
            "threshold_contract.py",
            "effect_ledger.py",
            "threshold_registry.py",
            "threshold_manager.py",
        ],
        since="v1.1.2",
    ),
    "consumers_consistency": Convention(
        id_="consumers_consistency",
        description=(
            "each Convention's declared `consumers` list must "
            "correspond to importable modules/symbols (CR-08); "
            "advisory by default, strict via strict=True"
        ),
        value={
            "scanner": "scan_consumers_reality",
            "default_mode": "advisory",
            "strict_kwarg": "strict=True",
            "scope": (
                "module_import + attribute_existence; "
                "NOT rule-compliance (that needs integration tests)"
            ),
        },
        enforced_by=_enforce_consumers_consistency,
        consumers=[
            "convention_registry.py",
            "system_preflight.py",
        ],
        since="v1.1.3",
    ),
    "strict_enforcement": Convention(
        id_="strict_enforcement",
        description=(
            "strict_enforce_all() runs every validator plus "
            "strict consumer resolution; used by preflight "
            "and release-gate paths (CR-01/CR-04)"
        ),
        value={
            "api": "strict_enforce_all",
            "used_by": ["system_preflight.py::_check_convention_registry"],
            "mode": "strict",
            "raises": "ConventionViolation",
        },
        enforced_by=None,
        consumers=[
            "system_preflight.py",
        ],
        since="v1.1.4",
    ),
    "evidence_status": Convention(
        id_="evidence_status",
        description="Canonical EvidenceStatus vocabulary",
        value=EVIDENCE_STATUS_VALUES,
        enforced_by=_enforce_evidence_status,
        consumers=[
            "system_state.py",
            "contract_registry.py",
            "internal_validator.py",
        ],
        since="v1.0.0",
    ),
    "effect_type": Convention(
        id_="effect_type",
        description="Canonical EffectType enum values",
        value=EFFECT_TYPE_VALUES,
        enforced_by=_enforce_effect_type,
        consumers=[
            "threshold_contract.py::EffectType",
            "effect_ledger.py",
            "threshold_registry.py",
        ],
        since="v1.0.0",
    ),
    "reliability_semantics": Convention(
        id_="reliability_semantics",
        description="Reliability scale 0..1, combination via min()",
        value=RELIABILITY_SEMANTICS,
        enforced_by=_enforce_reliability,
        consumers=[
            "core_base.py::FieldLineageRecord",
            "confidence_manager.py",
            "internal_validator.py",
        ],
        since="v1.0.0",
    ),
    "result_schema_version": Convention(
        id_="result_schema_version",
        description="Result schema version",
        value=RESULT_SCHEMA_VERSION,
        enforced_by=_enforce_schema_version,
        consumers=[
            "output_contract.py",
            "orchestrator.py",
        ],
        since="v1.0.0",
    ),
    "module_version_source": Convention(
        id_="module_version_source",
        description="MODULE_VERSION is authoritative for each module",
        value={
            "attribute": MODULE_VERSION_SOURCE,
            "extraction": MODULE_VERSION_EXTRACTION,
            "fallbacks": MODULE_VERSION_FALLBACKS,
        },
        enforced_by=None,
        consumers=[
            "orchestrator.py::build_module_versions",
            "system_preflight.py::_check_manifest_content_against_actual",
            "doc:app5.py / app6.py / app18b.py (baseline / drift)",
        ],
        since="v1.0.0",
    ),
    "comparability_warning_sources": Convention(
        id_="comparability_warning_sources",
        description="Single canonical source for comparability warnings",
        value=COMPARABILITY_WARNING_SOURCES,
        enforced_by=None,
        consumers=[
            "comparison_session.py",
            "analysis_summary.py",
        ],
        since="v1.0.0",
    ),
    "blocked_handling_policy": Convention(
        id_="blocked_handling_policy",
        description="BLOCKED vs FAIL semantics (per DECISION_SEMANTICS §C.1)",
        value=BLOCKED_HANDLING_POLICY,
        enforced_by=_enforce_blocked_policy,
        consumers=[
            "internal_validator.py",
            "pipeline.py",
        ],
        since="v1.0.0",
    ),
    "consumer_producer_boundaries": Convention(
        id_="consumer_producer_boundaries",
        description="Explicit producer/consumer map for shared artefacts",
        value=CONSUMER_PRODUCER_BOUNDARIES,
        enforced_by=None,
        consumers=[
            "doc:all modules listed in CONSUMER_PRODUCER_BOUNDARIES",
        ],
        since="v1.0.0",
    ),
    "period_sequence_field": Convention(
        id_="period_sequence_field",
        description="Integer sequence column alongside period_key for ORDER BY",
        value={
            "column": "period_sequence",
            "type": "INTEGER",
            "rule": "M<n> -> int(n); ties by period_type",
            "purpose": "deterministic ORDER BY in history_store.get_series",
        },
        enforced_by=None,
        consumers=["history_store.py", "pipeline.py::Pipeline._persist_snapshot_safe"],
        since="v1.1.0",
    ),

    "period_label_order": Convention(
        id_="period_label_order",
        description="Ordering direction of M-labels",
        value={
            "rule": "M1=oldest, M5=newest (monotonic ascending with time)",
            "example": "if only 3 periods exist, they are M1, M2, M3",
        },
        enforced_by=None,
        consumers=["gui_core.py::TabManager._dynamic_field_order", "gui_display.py", "enrich_trend_files.py"],
        since="v1.1.0",
    ),

    "index_comparison_rule": Convention(
        id_="index_comparison_rule",
        description="M-to-M index comparison policy",
        value={
            "rule": "symbol M_n compares ONLY with index M_n",
            "missing_index_period": "alpha=None, reason='index_period_missing'",
            "rationale": "do not compare apples to oranges",
        },
        enforced_by=None,
        consumers=["gui_display.py::DisplayMixin._render_vs_index", "gui_display.py::DisplayMixin._load_index_comparison_data"],
        since="v1.1.0",
    ),

    "tie_breaker_order": Convention(
        id_="tie_breaker_order",
        description="Deterministic ordering for ties in ranking queries",
        value={
            "get_series": "ORDER BY period_sequence DESC",
            "get_snapshots_by_period": "ORDER BY final_score DESC, symbol ASC",
            "rationale": "SQLite default for equal keys is arbitrary",
        },
        enforced_by=None,
        consumers=["history_store.py", "relative_trend_engine.py", "peer_engine.py", "score_selection_engine.py"],
        since="v1.1.0",
    ),
}


# ─────────────────────────────────────────────────────────────────────
#  Public API
# ─────────────────────────────────────────────────────────────────────
def get_convention(conv_id):
    return CONVENTIONS.get(conv_id)


def verify_contract(conv_id, observed_value=None, **kwargs):
    """Runtime check: enforce a convention at import-time.

    Usage (three call shapes):
        from convention_registry import verify_contract

        # 1-arg enforcer
        verify_contract("period_key_format", "M05")
        verify_contract("effect_type", "diagnostic")

        # multi-arg enforcer
        verify_contract("rank_delta_sign",
                        prev_rank=5, curr_rank=3, observed_delta=2)
        verify_contract("blocked_handling_policy",
                        observed="BLOCKED",
                        behavior="continue with decision_usable=False, reason recorded")

        # existence-only probe (no value to check)
        verify_contract("period_key_format")   # -> True if convention exists

    Semantics (CR-03 / CR-07):
        - unknown conv_id              -> ConventionViolation
        - enforced_by is None          -> True (nothing to check)
        - observed_value=None AND no kwargs
          -> existence-only probe, returns True
        - observed_value given         -> 1-arg enforcer path
        - kwargs given                 -> multi-arg enforcer path
        - signature mismatch (TypeError)
          -> ConventionViolation (NOT a raw TypeError)

    Rationale for kwargs path:
        Two conventions need >1 input to be verifiable:
            rank_delta_sign         (prev, curr, delta)
            blocked_handling_policy (observed, behavior)
        The previous implementation raised TypeError on these.
        The kwargs path is explicit and avoids signature introspection.
    """
    conv = CONVENTIONS.get(conv_id)
    if conv is None:
        raise ConventionViolation(
            "verify_contract: unknown convention %r" % conv_id
        )
    if conv.enforced_by is None:
        return True

    # CR-07: explicit existence-only probe.
    # If neither a value nor any kwargs were supplied, the caller
    # is asking "does this convention exist?" -- not "is this
    # value valid?". Return True. This is distinct from:
    #   verify_contract(cid, None)            -- also treated as probe
    #   verify_contract(cid, observed_value)  -- value check
    #   verify_contract(cid, **kwargs)        -- multi-arg check
    if observed_value is None and not kwargs:
        return True

    try:
        if kwargs:
            return conv.enforced_by(**kwargs)
        return conv.enforced_by(observed_value)
    except TypeError as e:
        raise ConventionViolation(
            "verify_contract(%r): enforcer signature mismatch: %s"
            % (conv_id, e)
        )


def list_conventions():
    return sorted(CONVENTIONS.keys())


def enforce_all():
    """Run every enforcement that has an enforced_by callable, with
    a nominal probe value. Returns True on success. Raises
    ConventionViolation on the first failure."""
    # period_key_format (Phase 0 A-12 + CR-05 + F-176): explicit kinds
    # canonical (strict; default)
    _enforce_period_key_format("M1",   kind="canonical")   # canonical single-digit
    _enforce_period_key_format("M5",   kind="canonical")   # canonical
    _enforce_period_key_format("M100", kind="canonical")   # F-176 new range
    _enforce_period_key_format("M999", kind="canonical")   # F-176 upper bound
    try:
        _enforce_period_key_format("M05", kind="canonical")
    except ConventionViolation:
        pass
    else:
        raise AssertionError("padded M05 must be rejected by canonical period contract")
    _enforce_period_key_format("M00",  kind="canonical")   # sentinel
    # legacy migration (opt-in)
    _enforce_period_key_format("2026Q3", kind="legacy")
    _enforce_period_key_format("2026H1", kind="legacy")
    # market snapshot (opt-in)
    _enforce_period_key_format("2026-10-12", kind="market")

    # rank_delta_sign: probe with 5 → 3 (improvement)
    _enforce_rank_delta_sign(5, 3, 2)
    _enforce_rank_delta_sign(3, 5, -2)
    _enforce_rank_delta_sign(4, 4, 0)

    # evidence_status
    for v in ("PROVEN", "BLOCKED", "UNKNOWN"):
        _enforce_evidence_status(v)

    # effect_type
    for v in ("diagnostic", "risk_points", "pipeline_adjustment"):
        _enforce_effect_type(v)

    # reliability
    for v in (0.0, 0.5, 1.0):
        _enforce_reliability(v)

    # schema version
    _enforce_schema_version(RESULT_SCHEMA_VERSION)

    # blocked_handling_policy
    _enforce_blocked_policy("BLOCKED",
                            "continue with decision_usable=False, reason recorded")
    _enforce_blocked_policy("FAIL", "raise FISError — analysis cannot proceed")

    # CR-02: cross-registry rank_delta rule
    _enforce_rank_delta_sync()

    # CR-06: EffectType enum / frozenset parity
    _enforce_effect_type_sync()

    # CR-08: advisory consumers-list consistency (never raises)
    _enforce_consumers_consistency(strict=False)

    return True


def strict_enforce_all():
    """CR-01/CR-04: strict verification.

    Runs every check enforced by enforce_all(), then runs the
    consumers-consistency scanner in STRICT mode so that any
    drift between declared consumers and reality raises
    ConventionViolation.

    Use in preflight / CI / release-gate paths where a
    non-zero drift must FAIL rather than merely log.

    Returns True on success.
    Raises ConventionViolation on any drift.
    """
    enforce_all()
    _enforce_consumers_consistency(strict=True)
    return True


def verification_summary():
    """CR-04: per-convention verification report.

    Returns:
        {
          'total_conventions': int,
          'with_enforcer': int,
          'without_enforcer': int,
          'with_consumers': int,
          'consumers_all_resolved': bool,
          'drift_report': {<conv_id>: {importable, missing, ...}},
          'advisory_conventions': [<conv_id>, ...],
        }

    Never raises.
    """
    total = len(CONVENTIONS)
    with_enforcer = sum(1 for c in CONVENTIONS.values()
                        if c.enforced_by is not None)
    without_enforcer = total - with_enforcer
    with_consumers = sum(1 for c in CONVENTIONS.values()
                         if getattr(c, 'consumers', None))

    try:
        drift = scan_consumers_reality()
    except Exception as e:
        drift = {'_scanner_error': type(e).__name__ + ': ' + str(e)}

    drift_ids = []
    if isinstance(drift, dict) and '_scanner_error' not in drift:
        for cid, info in drift.items():
            if (info.get('module_not_imported') or
                    info.get('symbol_missing') or
                    info.get('invalid_format')):
                drift_ids.append(cid)

    advisory = [cid for cid, c in CONVENTIONS.items()
                if c.enforced_by is None]

    return {
        'total_conventions': total,
        'with_enforcer': with_enforcer,
        'without_enforcer': without_enforcer,
        'with_consumers': with_consumers,
        'consumers_all_resolved': (len(drift_ids) == 0),
        'consumer_drift_conventions': drift_ids,
        'advisory_conventions': advisory,
        'drift_report': drift,
    }


def enforce_convention(conv_id, extract=None):
    """P1-06: decorator that enforces a convention on a function.

    Args:
        conv_id:  convention id to enforce (must exist in CONVENTIONS)
        extract:  optional callable that returns the observed value
                  from the function's return. If None, the return value
                  itself is used.

    Behavior:
        Calls `verify_contract(conv_id, observed_value)` after the
        wrapped function returns. Raises ConventionViolation on mismatch.

    Example:
        @enforce_convention("rank_delta_sign")
        def compute_rank_delta(prev_rank, curr_rank):
            return prev_rank - curr_rank
    """
    _conv = CONVENTIONS.get(conv_id)

    def _decorator(fn):
        import functools as _ft

        @_ft.wraps(fn)
        def _wrapper(*args, **kwargs):
            result = fn(*args, **kwargs)
            if _conv is None or _conv.enforced_by is None:
                return result
            observed = extract(result) if callable(extract) else result
            _conv.enforced_by(observed)
            return result
        return _wrapper
    return _decorator


def summary():
    return {
        "module_version": MODULE_VERSION,
        "count": len(CONVENTIONS),
        "ids": list_conventions(),
    }


__all__ = [
    "MODULE_VERSION",
    "ConventionViolation", "Convention",
    "CONVENTIONS", "get_convention", "list_conventions",
    "verify_contract",
    "enforce_all", "summary", "enforce_convention",
    "strict_enforce_all", "verification_summary",
    "scan_consumers_reality",
    "PERIOD_KEY_FORMAT_MARKET", "PERIOD_KEY_FORMAT_FINANCIAL",
    "RANK_DELTA_SIGN_RULE",
    "EVIDENCE_STATUS_VALUES", "EFFECT_TYPE_VALUES",
    "RELIABILITY_SEMANTICS", "RESULT_SCHEMA_VERSION",
    "BLOCKED_HANDLING_POLICY", "CONSUMER_PRODUCER_BOUNDARIES",
]


if __name__ == "__main__":
    print(summary())
    try:
        enforce_all()
        print("✅ enforce_all() PASSED")
    except ConventionViolation as e:
        print("❌ ConventionViolation: %s" % e)
