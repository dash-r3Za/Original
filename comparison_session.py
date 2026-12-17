# comparison_session.py (v1.0.0 – Phase 1 Patch 03: Cross-Symbol Gate)
"""
Cross-Symbol Comparison Session (app61).

Determines whether two or more Mode+ artifacts can be validly compared
across 10 canonical axes. Pure projection: does not modify artifacts,
does not persist state.

Status contract:
    PASS        — all required axes have explicit matching evidence
    UNKNOWN     — evidence is absent/incomplete for an axis
    INSUFFICIENT— values were evaluated and do not meet the sufficiency gate
    MISMATCH    — explicit values contradict one another
    RESTRICTED  — non-critical mismatch or unresolved UNKNOWN/INSUFFICIENT
    BLOCKED     — a critical axis has an explicit MISMATCH

Critical axes (blocking):
    config_hash, system_build_id, semantic_schema
"""
import logging
from typing import Any, Dict, List, Optional

# app105: patch history (bug fixes + schema compatibility)
#   v1.0.0  baseline
#   v1.1.0  + app101..app104 (industry/weight fallbacks, schema source,
#           canonical repr int/float normalization)
MODULE_VERSION = "v1.12.0-B2.14-HETEROGENEOUS-INDUSTRY-COHORT"  # B2.14: exact M cohorts + heterogeneous industry profiles
SCHEMA_VERSION = "comparison_session/v1"

logger = logging.getLogger(__name__)

# app61b: config_hash is no longer blocking.
# Files generated at different times (e.g., after config evolution)
# may still be semantically compatible. config_hash differences now
# surface as RESTRICTED so the user is informed, not stopped.
#
# app19: system_build_id is likewise demoted from critical to warning.
# Rationale: during a gradual rollout, some files carry
# runtime_manifest.system_build_id and others do not (older files
# lack runtime_manifest entirely). This produces a mix of
# ["FIS-54.0.0-...", None, None, ...] which _all_same classifies as
# RESTRICTED. When such an axis is critical, the whole comparison is
# BLOCKED — the user cannot even see the table to know what is wrong.
# semantic_schema blocks incompatible field meaning; data_evidence is also
# critical because missing or mismatched fiscal-period/source evidence must
# never authorize official cross-symbol ranking. Non-critical build/version
# drift remains visible as a restriction rather than silently normalized.
CRITICAL_AXES = frozenset({
    "semantic_schema",
    "period_axis_integrity",
    "value_integrity",
})


def _canonical_repr(v: Any) -> str:
    """Deterministic string representation for comparison.

    app104: normalize int/float (1 vs 1.0 → same). bool is separated
    first because bool is a subclass of int in Python.
    B-02: round to 6 decimals so float imprecision (0.1+0.2 != 0.3)
    does not spuriously trigger RESTRICTED.
    """
    if isinstance(v, bool):
        return f"bool:{v}"
    if isinstance(v, (int, float)):
        return f"num:{round(float(v), 6)!r}"
    if isinstance(v, (dict, list)):
        try:
            import json
            return json.dumps(v, sort_keys=True, ensure_ascii=False)
        except Exception:
            return f"repr:{repr(v)}"
    return f"str:{v}"


def _all_same(values: List[Any]) -> str:
    """
    Compare a list of values across artifacts.

    A-03: distinguish "all missing" (UNKNOWN) from "some missing"
    (RESTRICTED). A partial field set is not confirmed.

    Returns:
        PASS       — ALL values present AND identical
        UNKNOWN    — one or more values are absent; absence is not a mismatch
        MISMATCH   — ALL values present but at least two values differ
    """
    if not values:
        return "UNKNOWN"
    total = len(values)
    non_null = [v for v in values if v is not None and v != ""]
    missing_count = total - len(non_null)

    if not non_null:
        return "UNKNOWN"
    if missing_count > 0:
        return "UNKNOWN"
    unique = set(_canonical_repr(v) for v in non_null)
    if len(unique) == 1:
        return "PASS"
    return "MISMATCH"


def _status_from_axes(checks: Dict[str, Dict[str, Any]]) -> str:
    crit_mismatch = [
        a for a in CRITICAL_AXES
        if checks.get(a, {}).get("status") == "MISMATCH"
    ]
    if crit_mismatch:
        return "BLOCKED"
    if any(v.get("status") in {"RESTRICTED", "MISMATCH", "UNKNOWN", "INSUFFICIENT"}
           for v in checks.values()):
        return "RESTRICTED"
    # app230 / CMP-01: UNKNOWN is not confirmation. If any axis could
    # not be evaluated, downgrade to RESTRICTED so absence-of-evidence
    # is visible to downstream consumers.
    if any(v.get("status") == "UNKNOWN" for v in checks.values()):
        return "RESTRICTED"
    return "PASS"


def _iso_date(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        from datetime import date
        return date.fromisoformat(value).isoformat() == value
    except Exception:
        return False


def _period_evidence(period: Dict[str, Any]) -> Dict[str, Any]:
    """Validate the FIS ordinal period identity only.

    M1..M999 is valid by contract on its own. period_end, source_ref and
    external provider attestation are not prerequisites for M-axis identity.
    Financial value validity is evaluated separately by value-integrity gates.
    """
    import re
    expected_key = period.get("period")
    if not isinstance(expected_key, str) or re.fullmatch(r"M(?:[1-9][0-9]{0,2})?", expected_key) is None:
        return {"status": "MISMATCH", "reason": "invalid_or_missing_m_axis_label"}

    candidates = []
    for key in ("data_evidence", "period_identity", "source_period_identity"):
        value = period.get(key)
        if isinstance(value, dict):
            candidates.append(value)
    metadata = period.get("metadata")
    if isinstance(metadata, dict):
        for key in ("data_evidence", "period_identity", "source_period_identity"):
            value = metadata.get(key)
            if isinstance(value, dict):
                candidates.append(value)

    for ev in candidates:
        pkey = ev.get("period_key") or ev.get("financial_period_key")
        if pkey not in (None, "") and pkey != expected_key:
            return {"status": "MISMATCH", "reason": "period_key_mismatch",
                    "expected": expected_key, "observed": pkey}

    # The period label itself is the canonical identity. A nested duplicate,
    # if supplied, must agree; no calendar date is fabricated or required.
    return {"status": "PASS", "period_key": expected_key,
            "identity_basis": "FIS_SHARED_M_ORDINAL_AXIS"}


def _period_value_integrity(period: Dict[str, Any]) -> Dict[str, Any]:
    """Check value eligibility independently from M-axis identity."""
    ds = period.get("data_sufficiency")
    if not isinstance(ds, dict):
        ds = (period.get("metadata") or {}).get("data_sufficiency")
    if not isinstance(ds, dict):
        # Explicit owner attestation is an allowed manual trust state, not
        # equivalent to external verification.
        trust = period.get("manual_input_status") or period.get("data_status")
        for container_name in ("data_evidence", "period_identity", "source_period_identity"):
            container = period.get(container_name)
            if isinstance(container, dict):
                trust = trust or container.get("status")
        if str(trust or "").upper() == "MANUAL_VERIFIED":
            return {"status": "PASS", "basis": "MANUAL_VERIFIED"}
        return {"status": "UNKNOWN", "reason": "value_validation_absent"}
    status = str(ds.get("status", "")).upper()
    decision_grade = ds.get("decision_grade")
    if status == "SUFFICIENT" and decision_grade is True:
        return {"status": "PASS", "basis": "DATA_SUFFICIENCY_SUFFICIENT"}
    if status == "INSUFFICIENT":
        return {"status": "INSUFFICIENT", "reason": "financial_values_insufficient"}
    if status == "PROVISIONAL":
        return {"status": "UNKNOWN", "reason": "financial_values_provisional"}
    return {"status": "UNKNOWN", "reason": "value_validation_unconfirmed"}


def project_comparison_provenance(source: Dict[str, Any], target: Dict[str, Any]) -> Dict[str, Any]:
    """Copy explicit L1 provenance into a Mode+/Trend period projection.

    This is a lossless projection only: it never creates hashes, industry
    assignments, period identities, or source attestations.
    """
    if not isinstance(source, dict) or not isinstance(target, dict):
        return target
    source_meta = source.get("metadata") if isinstance(source.get("metadata"), dict) else {}
    source_manifest = source.get("runtime_manifest") if isinstance(source.get("runtime_manifest"), dict) else {}
    target_meta = target.get("metadata") if isinstance(target.get("metadata"), dict) else {}
    target_meta = dict(target_meta)

    for key in ("runtime_manifest", "semantic_schema_version", "config_hash",
                "system_build_id", "weight_regime_hash", "universe_run_id",
                "analysis_run_id", "calculation_id", "calculation_hash",
                "input_hash", "parent_analysis_run_id"):

        value = source.get(key)
        if value in (None, ""):
            value = source_meta.get(key)
        if value not in (None, ""):
            target_meta[key] = value

    # Parent analysis identity is copied only when explicit and consistent.
    # It remains distinct from universe_run_id and per-symbol trace_id.
    _analysis_run_ids = {
        value for value in (
            source.get("analysis_run_id"),
            source_meta.get("analysis_run_id"),
            source_manifest.get("analysis_run_id"),
        ) if isinstance(value, str) and value.strip()
    }
    if len(_analysis_run_ids) == 1:
        _analysis_run_id = next(iter(_analysis_run_ids))
        _parent_analysis_run_id = (
            source.get("parent_analysis_run_id")
            or source_meta.get("parent_analysis_run_id")
            or source_manifest.get("parent_analysis_run_id")
        )
        target["analysis_run_id"] = _analysis_run_id
        target_meta["analysis_run_id"] = _analysis_run_id
        if isinstance(_parent_analysis_run_id, str) and _parent_analysis_run_id.strip():
            target["parent_analysis_run_id"] = _parent_analysis_run_id
            target_meta["parent_analysis_run_id"] = _parent_analysis_run_id
        _target_manifest = target.get("runtime_manifest")
        if not isinstance(_target_manifest, dict):
            _target_manifest = target_meta.get("runtime_manifest")
        if not isinstance(_target_manifest, dict):
            _target_manifest = source_manifest.copy() if source_manifest else {}
        else:
            _target_manifest = dict(_target_manifest)
        _child_trace = (source_manifest.get("child_analysis_run_id")
                        or _target_manifest.get("trace_id") or source_manifest.get("trace_id"))
        _target_manifest["analysis_run_id"] = _analysis_run_id
        if isinstance(_parent_analysis_run_id, str) and _parent_analysis_run_id.strip():
            _target_manifest["parent_analysis_run_id"] = _parent_analysis_run_id
        if _child_trace:
            _target_manifest["child_analysis_run_id"] = _child_trace
        target["runtime_manifest"] = _target_manifest
        target_meta["runtime_manifest"] = _target_manifest
        target_meta["analysis_run_identity_status"] = "VERIFIED_SOURCE_ID"
    elif len(_analysis_run_ids) > 1:
        target.pop("analysis_run_id", None)
        target_meta.pop("analysis_run_id", None)
        target_meta["analysis_run_identity_status"] = "CONFLICT"
        target_meta["analysis_run_identity_conflicts"] = sorted(_analysis_run_ids)
    elif target_meta or source_meta or source_manifest:
        target_meta["analysis_run_identity_status"] = "MISSING"

    # Shared universe identity is copied only when explicitly present and
    # internally consistent. Never mint a new ID in a projection layer.
    _run_ids = {
        value for value in (
            source.get("universe_run_id"),
            source_meta.get("universe_run_id"),
            source_manifest.get("universe_run_id"),
        ) if isinstance(value, str) and value.strip()
    }
    if len(_run_ids) == 1:
        _run_id = next(iter(_run_ids))
        target["universe_run_id"] = _run_id
        target_meta["universe_run_id"] = _run_id
        _target_manifest = target_meta.get("runtime_manifest")
        if isinstance(_target_manifest, dict):
            _target_manifest = dict(_target_manifest)
            _target_manifest["universe_run_id"] = _run_id
            target_meta["runtime_manifest"] = _target_manifest
        target_meta["universe_run_identity_status"] = "VERIFIED_SOURCE_ID"
    elif len(_run_ids) > 1:
        target.pop("universe_run_id", None)
        target_meta.pop("universe_run_id", None)
        target_meta["universe_run_identity_status"] = "CONFLICT"
        target_meta["universe_run_identity_conflicts"] = sorted(_run_ids)
    elif target_meta or source_meta or source_manifest:
        target_meta["universe_run_identity_status"] = "MISSING"

    if target_meta:
        target["metadata"] = target_meta

    for key in ("industry_resolution", "comparable_score_context",
                "score_snapshot", "data_evidence", "period_identity",
                "source_period_identity"):
        value = source.get(key)
        if isinstance(value, dict) and value:
            target[key] = value
        elif isinstance(source_meta.get(key), dict) and source_meta[key]:
            target[key] = source_meta[key]

    # Lift the actual producer hash from its canonical context only.
    context = target.get("comparable_score_context")
    if isinstance(context, dict):
        value = context.get("weight_regime_hash")
        if isinstance(value, str) and value:
            target_meta = dict(target.get("metadata") or {})
            target_meta["weight_regime_hash"] = value
            target["metadata"] = target_meta
    return target


class ComparisonSession:
    """Container for a set of Mode+ artifacts to be compared."""

    def __init__(self, artifacts: List[Dict[str, Any]], mode_a_by_symbol=None):
        if not isinstance(artifacts, list):
            artifacts = []
        self.artifacts = [a for a in artifacts if isinstance(a, dict)]
        self.axes_status: Dict[str, Dict[str, Any]] = {}
        self.status: str = "UNKNOWN"
        self.mode_a_by_symbol = mode_a_by_symbol if isinstance(mode_a_by_symbol, dict) else {}
        self.mode_a_axis_audit = None

    # -----------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------
    @staticmethod
    def _get_metadata(a: Dict[str, Any]) -> Dict[str, Any]:
        m = a.get("metadata")
        return m if isinstance(m, dict) else {}

    @staticmethod
    def _get_manifest(a: Dict[str, Any]) -> Dict[str, Any]:
        """Read the canonical runtime manifest from supported output locations.

        Trend aggregate artifacts store it under metadata.runtime_manifest;
        Mode+ period artifacts store it at the root. Missing manifests remain
        missing (UNKNOWN) rather than being synthesized from code defaults.
        """
        m = a.get("runtime_manifest")
        if isinstance(m, dict):
            return m
        metadata = a.get("metadata")
        if isinstance(metadata, dict):
            nested = metadata.get("runtime_manifest")
            if isinstance(nested, dict):
                return nested
        return {}

    @staticmethod
    def _get_industry_hash(a: Dict[str, Any]) -> Optional[str]:
        # app15: three fixes to the original app101 fallback:
        #   (a) prefer the LATEST period, not periods[0], because a
        #       reclassification between periods means the current
        #       industry lives in the most recent period.
        #   (b) only trust industry_resolution blocks whose source is
        #       "industry"; "default" / "missing" / "fallback" are
        #       placeholders, not real industry assignments. Trusting
        #       them would let two files with a shared DEFAULT profile
        #       pass this axis while actually comparing apples to oranges.
        #   (c) if top-level source is not "industry", keep scanning
        #       periods instead of returning None immediately.
        _candidates = []
        # The latest period-specific resolution is authoritative for the
        # current comparison. Aggregate/top-level metadata is a fallback;
        # it may be stale after a reclassification.
        _periods = a.get("periods")
        if isinstance(_periods, list):
            for _p in reversed(_periods):
                if isinstance(_p, dict):
                    _cand = _p.get("industry_resolution")
                    if isinstance(_cand, dict):
                        _candidates.append(_cand)
        _top = a.get("industry_resolution")
        if isinstance(_top, dict):
            _candidates.append(_top)
        for _cand in _candidates:
            # `industry_shrinkage` is a real resolved industry profile, not a
            # fallback/default. Require both an explicit industry key and a
            # profile hash before treating it as authoritative.
            _source = _cand.get("source")
            _industry_key = _cand.get("industry_key")
            if _source not in {"industry", "industry_shrinkage"} or not _industry_key:
                continue
            _v = _cand.get("profile_hash")
            if isinstance(_v, str) and _v:
                return _v
        return None

    @staticmethod
    def _get_weight_regime_hash(a: Dict[str, Any]) -> Optional[str]:
        """Fingerprint the economic regime proposal, never the industry vector.

        Older producers incorrectly populated weight_regime_hash from the
        industry-adjusted effective weights. B2.13 reconstructs the identity
        from explicit regime fields and returns UNKNOWN when they are absent.
        """
        import hashlib
        import json
        candidates = []
        periods = a.get("periods")
        if isinstance(periods, list):
            for period in reversed(periods):
                if not isinstance(period, dict):
                    continue
                for key in ("score_snapshot", "metadata", "runtime_manifest"):
                    block = period.get(key)
                    if isinstance(block, dict):
                        candidates.append(block)
                report = period.get("full_report")
                if isinstance(report, dict):
                    for key in ("score_snapshot", "weight_profile_resolution", "metadata"):
                        block = report.get(key)
                        if isinstance(block, dict):
                            candidates.append(block)
        for key in ("score_snapshot", "weight_profile_resolution", "metadata", "runtime_manifest"):
            block = a.get(key)
            if isinstance(block, dict):
                candidates.append(block)
        for block in candidates:
            profile = (block.get("regime") or block.get("regime_recommended_profile")
                       or block.get("regime_profile"))
            inflation_regime = block.get("inflation_regime")
            source = block.get("regime_weight_source") or block.get("weight_source")
            if profile or inflation_regime:
                identity = {
                    "regime_profile": profile,
                    "inflation_regime": inflation_regime,
                    "regime_weight_source": source,
                }
                canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                return "regime:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        # Do not fall back to industry_resolution.weights: that is the
        # effective industry vector, not an economic-regime fingerprint.
        return None

    def _comparison_universe_identity(self):
        """Return deterministic identity for the exact artifact set gated.

        The fingerprint is provenance only. It never makes artifacts
        comparable and never changes any axis status.
        """
        import hashlib
        import json

        rows = []
        for artifact in self.artifacts:
            if not isinstance(artifact, dict):
                continue
            metadata = artifact.get("metadata") if isinstance(artifact.get("metadata"), dict) else {}
            symbol = artifact.get("symbol") or metadata.get("symbol") or ""
            period_rows = []
            periods = artifact.get("periods")
            if isinstance(periods, list):
                for period in periods:
                    if not isinstance(period, dict):
                        continue
                    runtime = period.get("runtime_manifest") if isinstance(period.get("runtime_manifest"), dict) else {}
                    context = period.get("comparable_score_context") if isinstance(period.get("comparable_score_context"), dict) else {}
                    snapshot = period.get("score_snapshot") if isinstance(period.get("score_snapshot"), dict) else {}
                    industry = period.get("industry_resolution") if isinstance(period.get("industry_resolution"), dict) else {}
                    scoring = period.get("scoring_method_info") if isinstance(period.get("scoring_method_info"), dict) else {}
                    period_rows.append({
                        "period": period.get("period"),
                        "calculation_id": runtime.get("calculation_id"),
                        "input_hash": runtime.get("input_hash"),
                        "run_id": scoring.get("run_id"),
                        "score": period.get("final_score_canonical"),
                        "weight_regime_hash": self._get_weight_regime_hash({"periods": [period]}),
                        "industry_profile_hash": industry.get("profile_hash"),
                    })
            rows.append({
                "symbol": str(symbol),
                "config_hash": metadata.get("config_hash"),
                "session_ids_seen": metadata.get("session_ids_seen"),
                "periods": period_rows,
            })
        rows.sort(key=lambda row: row["symbol"].casefold())
        canonical = json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
        return fingerprint, [row["symbol"] for row in rows]

    # -----------------------------------------------------------------
    # Main API
    # -----------------------------------------------------------------
    def set_mode_a_payloads(self, mode_a_by_symbol):
        self.mode_a_by_symbol = mode_a_by_symbol if isinstance(mode_a_by_symbol, dict) else {}

    def check_comparability(self) -> Dict[str, Any]:
        if not self.artifacts:
            self.status = "UNKNOWN"
            return {
                "status": "UNKNOWN",
                "reason": "no_artifacts",
                "axes": {},
                "symbols_checked": 0,
                "comparison_universe_fingerprint": None,
                "comparison_symbols": [],
                "module_version": MODULE_VERSION,
            }

        metas = [self._get_metadata(a) for a in self.artifacts]
        manifests = [self._get_manifest(a) for a in self.artifacts]
        checks: Dict[str, Dict[str, Any]] = {}

        # 1. schema_version (app15): this axis compares the SCHEMA FAMILY
        # of the file itself (metadata.contract_id, e.g. "trend_json/v1.1"),
        # NOT the semantic schema (that's axis #7) and NOT metadata.version
        # (which is the FIS system/config version like "FIS v54" and must
        # never be used as a schema discriminator). Manifest's output_
        # serialization_schema_version is the next best signal for files
        # without contract_id; semantic_schema_version is a legacy fallback.
        vals = [
            m.get("contract_id")
            or mf.get("output_serialization_schema_version")
            or m.get("semantic_schema_version")
            or m.get("version")
            for m, mf in zip(metas, manifests)
        ]
        checks["schema_version"] = {"status": _all_same(vals), "values": vals}

        # 2. config_hash  (critical)
        vals = [m.get("config_hash") for m in metas]
        checks["config_hash"] = {"status": _all_same(vals), "values": vals}

        # 3. system_build_id  (critical)
        # B-01: manifest is the single canonical source.
        # metadata.system_build_id is a fallback only when the
        # manifest does not carry the field (older artifacts).
        vals = [
            mf.get("system_build_id") or m.get("system_build_id")
            for m, mf in zip(metas, manifests)
        ]
        checks["system_build_id"] = {"status": _all_same(vals), "values": vals}

        # 4. module_versions
        vals = [mf.get("modules") for mf in manifests]
        checks["module_versions"] = {"status": _all_same(vals), "values": vals}

        # 5. threshold_registry_version
        vals = [mf.get("threshold_registry_version") for mf in manifests]
        checks["threshold_registry"] = {"status": _all_same(vals), "values": vals}

        # 6. effect_ledger_version
        vals = [mf.get("effect_ledger_version") for mf in manifests]
        checks["effect_ledger"] = {"status": _all_same(vals), "values": vals}

        # 7. semantic_schema_version  (critical)  (app15, app18, app24)
        # app24: contract_id is now the PRIMARY source. Rationale:
        # the original priority (semver first, contract_id fallback)
        # produced RESTRICTED whenever one file was regenerated with
        # app18 (its runtime_manifest.semantic_schema_version = "1.0")
        # while others were not (they fell back to contract_id =
        # "trend_json/v1.1"). The two values are NOT equivalent: "1.0"
        # is the semantic-schema version (meaning of fields), while
        # "trend_json/v1.1" is the JSON contract family identifier.
        # They live at different abstraction layers. Using contract_id
        # as the primary source is faithful to the axis's true
        # invariant: "are all files the same trend_json schema family?"
        # semantic_schema_version remains as a fallback (for hypothetical
        # files without contract_id) but is not the discriminator.
        vals = [
            m.get("contract_id")
            or mf.get("semantic_schema_version")
            or m.get("semantic_schema_version")
            for m, mf in zip(metas, manifests)
        ]
        checks["semantic_schema"] = {"status": _all_same(vals), "values": vals}

        # 8. weight_regime_hash
        vals = [self._get_weight_regime_hash(a) for a in self.artifacts]
        checks["weight_regime_compatibility"] = {
            "status": _all_same(vals), "values": vals,
            "scope": "economic_regime_identity_only_not_industry_effective_weights",
        }
        checks["weight_regime"] = {
            "status": "UNKNOWN",
            "reason": "independent_mode_a_regime_evidence_audit_required",
        }

        # 9. industry_profile_hash compatibility is separate from statistical
        # validity of the applied prior weights.
        vals = [self._get_industry_hash(a) for a in self.artifacts]
        _known_industry_hashes = {v for v in vals if isinstance(v, str) and v.strip()}
        if not vals or not _known_industry_hashes:
            _industry_compat_status = "UNKNOWN"
        elif any(not isinstance(v, str) or not v.strip() for v in vals):
            _industry_compat_status = "UNKNOWN"
        elif len(_known_industry_hashes) == 1:
            _industry_compat_status = "PASS"
        else:
            # Different canonical industry profiles are expected in a
            # cross-industry universe. This is heterogeneity, not corruption.
            # Keep the gate restricted so consumers use CWS for cross-industry
            # comparison and industry percentiles only within eligible cohorts.
            _industry_compat_status = "RESTRICTED"
        checks["industry_profile_compatibility"] = {
            "status": _industry_compat_status, "values": vals,
            "unique_profile_count": len(_known_industry_hashes),
            "scope": "heterogeneous_industry_profiles_expected_in_cross_industry_universe; not_a_hash_mismatch",
            "reason": ("mixed_valid_industry_profiles_use_common_weight_score_for_cross_industry_ranking"
                       if _industry_compat_status == "RESTRICTED" else None),
        }
        checks["industry_profile"] = {
            "status": "UNKNOWN",
            "reason": "independent_mode_a_industry_prior_audit_required",
        }

        # 10. Period-label overlap and independent Data Evidence Gate.
        period_maps = []
        period_sets = []
        duplicate_periods = []
        invalid_periods = []
        out_of_order_periods = []
        for artifact_index, artifact in enumerate(self.artifacts):
            mapping = {}
            seen_keys = set()
            ordinal_sequence = []
            periods = artifact.get("periods")
            if isinstance(periods, list):
                for period in periods:
                    if not isinstance(period, dict):
                        continue
                    key = period.get("period")
                    if not isinstance(key, str) or not key:
                        invalid_periods.append({"symbol": artifact.get("symbol"),
                                                "period": key,
                                                "reason": "missing_m_axis_label"})
                        continue
                    import re
                    if re.fullmatch(r"M(?:[1-9][0-9]{0,2})?", key) is None:
                        invalid_periods.append({"symbol": artifact.get("symbol"),
                                                "period": key,
                                                "reason": "invalid_m_axis_label"})
                        continue
                    if key in seen_keys:
                        duplicate_periods.append({"symbol": artifact.get("symbol"),
                                                  "period": key,
                                                  "reason": "duplicate_symbol_period"})
                        continue
                    seen_keys.add(key)
                    mapping[key] = period
                    ordinal_match = re.fullmatch(r"M([1-9][0-9]{0,2})", key)
                    if ordinal_match:
                        ordinal_sequence.append(int(ordinal_match.group(1)))
            if any(ordinal_sequence[i] > ordinal_sequence[i + 1]
                   for i in range(len(ordinal_sequence) - 1)):
                out_of_order_periods.append({
                    "symbol": artifact.get("symbol"),
                    "periods": [f"M{x}" for x in ordinal_sequence],
                    "reason": "out_of_order_m_axis",
                })
            period_maps.append(mapping)
            period_sets.append(set(mapping) if mapping else None)

        axis_integrity_status = "MISMATCH" if duplicate_periods or invalid_periods or out_of_order_periods else "PASS"
        checks["period_axis_integrity"] = {
            "status": axis_integrity_status,
            "duplicate_periods": duplicate_periods[:100],
            "invalid_periods": invalid_periods[:100],
            "out_of_order_periods": out_of_order_periods[:100],
            "axis_contract": "M_or_M1..M999_shared_ordinal_no_compression",
        }
        non_empty = [s for s in period_sets if s]
        # Every artifact in the requested comparison must carry the common
        # M-axis; do not silently drop a symbol with no periods.
        common = (set.intersection(*period_sets)
                  if period_sets and all(period_sets) else set())
        common_size = len(common)
        # B2.13: latest-period cohort identity is distinct from general period overlap.
        latest_period_by_symbol = {}
        for idx, mapping in enumerate(period_maps):
            _valid_latest = [k for k in mapping if isinstance(k, str) and
                             __import__("re").fullmatch(r"M(?:[1-9][0-9]{0,2})", k)]
            _last = max(_valid_latest, key=lambda x: int(x[1:])) if _valid_latest else None
            _symbol = self.artifacts[idx].get("symbol") or self._get_metadata(self.artifacts[idx]).get("symbol")
            latest_period_by_symbol[str(_symbol or idx)] = _last
        _latest_groups = {}
        for _symbol, _period in latest_period_by_symbol.items():
            _latest_groups.setdefault(_period or "UNKNOWN", []).append(_symbol)
        _latest_distinct = sorted(_latest_groups)
        if not latest_period_by_symbol or _latest_distinct == ["UNKNOWN"]:
            _latest_alignment_status = "UNKNOWN"
        elif len(_latest_distinct) == 1 and _latest_distinct[0] != "UNKNOWN":
            _latest_alignment_status = "PASS"
        else:
            _latest_alignment_status = "RESTRICTED"
        checks["last_period_alignment"] = {
            "status": _latest_alignment_status,
            "latest_period_groups": {k: sorted(v) for k, v in _latest_groups.items()},
            "latest_period_by_symbol": latest_period_by_symbol,
            "rule": "latest cross-sectional ranks are comparable only within the same canonical M cohort",
        }
        if len(non_empty) < len(self.artifacts):
            period_status = "UNKNOWN"
            period_note = "fewer_than_two_artifacts_with_periods"
        elif common_size >= 2:
            period_status = "PASS"
            period_note = f"common_periods={common_size}"
        elif common_size == 1:
            period_status = "PASS"
            period_note = "only_one_common_period"
        else:
            period_status = "RESTRICTED"
            period_note = "no_common_periods"

        evidence_failures = []
        evidence_unknowns = []
        evidence_mismatches = []
        value_failures = []
        value_unknowns = []
        evidence_periods_checked = 0
        value_periods_checked = 0
        for key in sorted(common, key=lambda x: (-1 if x == "M" else int(x[1:]))):
            for idx, mapping in enumerate(period_maps):
                period = mapping[key]
                evidence = _period_evidence(period)
                evidence_periods_checked += 1
                if evidence.get("status") == "MISMATCH":
                    evidence_mismatches.append({"symbol": self.artifacts[idx].get("symbol"),
                                                "period": key, "reason": evidence.get("reason")})
                elif evidence.get("status") != "PASS":
                    evidence_unknowns.append({"symbol": self.artifacts[idx].get("symbol"),
                                              "period": key, "reason": evidence.get("reason")})

                value_check = _period_value_integrity(period)
                value_periods_checked += 1
                if value_check.get("status") == "MISMATCH":
                    value_failures.append({"symbol": self.artifacts[idx].get("symbol"),
                                            "period": key, "reason": value_check.get("reason")})
                elif value_check.get("status") != "PASS":
                    value_unknowns.append({"symbol": self.artifacts[idx].get("symbol"),
                                           "period": key, "reason": value_check.get("reason")})
        if not common:
            evidence_status = "UNKNOWN"
            value_status = "UNKNOWN"
        elif evidence_mismatches:
            evidence_status = "MISMATCH"
            value_status = "MISMATCH" if value_failures else ("UNKNOWN" if value_unknowns else "PASS")
        elif evidence_unknowns:
            evidence_status = "UNKNOWN"
            value_status = "MISMATCH" if value_failures else ("UNKNOWN" if value_unknowns else "PASS")
        else:
            evidence_status = "PASS"
            value_status = "MISMATCH" if value_failures else ("UNKNOWN" if value_unknowns else "PASS")
        evidence_failures = evidence_mismatches + evidence_unknowns
        checks["data_evidence"] = {
            "status": evidence_status,
            "periods_checked": evidence_periods_checked,
            "common_periods": sorted(common, key=lambda x: int(x[1:])),
            "failures": evidence_failures[:100],
            "mismatches": evidence_mismatches[:100],
            "unknowns": evidence_unknowns[:100],
            "rule": "M1..M999 label is sufficient for ordinal identity; no period_end/source_ref prerequisite",
        }
        checks["value_integrity"] = {
            "status": value_status,
            "periods_checked": value_periods_checked,
            "failures": value_failures[:100],
            "unknowns": value_unknowns[:100],
            "rule": "financial value validation is independent from M-axis identity; MANUAL_VERIFIED is accepted",
        }

        # app5 (PATCH-05): comparison_scope distinguishes
        # cross-sectional from time-series validity. Option C:
        # status unchanged, scope annotation added.
        _scope_val = "unknown"
        if period_note == "only_one_common_period":
            _scope_val = "single_period_only"
        elif isinstance(period_note, str) and period_note.startswith("common_periods="):
            _scope_val = "multi_period"
        elif period_note == "no_common_periods":
            _scope_val = "unknown"
        elif period_note == "fewer_than_two_artifacts_with_periods":
            _scope_val = "unknown"
        _period_identity_verified = evidence_status == "PASS"
        if not _period_identity_verified and _scope_val in (
                "single_period_only", "multi_period"):
            _scope_note = (
                "period_label_overlap_only;value_integrity_unresolved;"
                "trajectory_and_reversal_not_authorized"
            )
            _scope_authority = "LABEL_OVERLAP_ONLY_DIAGNOSTIC"
        elif _scope_val == "single_period_only":
            _scope_note = "cross_sectional_only;trajectory_and_reversal_not_valid"
            _scope_authority = "CROSS_SECTIONAL_ONLY"
        elif _scope_val == "multi_period":
            _scope_note = "verified_M_ordinal_axis;trajectory_and_reversal_valid_subject_to_value_integrity"
            _scope_authority = "VERIFIED_MULTI_PERIOD"
        else:
            _scope_note = "no_comparison_basis"
            _scope_authority = "UNAVAILABLE"

        checks["period_compatibility"] = {
            "status": period_status,
            "period_sets": [sorted(s, key=lambda x: (-1 if x == "M" else int(x[1:]))) if s else None for s in period_sets],
            "common_periods": sorted(common, key=lambda x: (-1 if x == "M" else int(x[1:]))),
            "common_period_count": common_size,
            "note": period_note,
            "comparison_scope": _scope_val,
            "period_identity_verified": _period_identity_verified,
            "comparison_scope_authority": _scope_authority,
            "comparison_scope_note": _scope_note,
        }

        # B2.13: evaluate the three deferred axes from independent out_A
        # evidence. Do not infer Mode-A facts from Trend AI periods.
        if self.mode_a_by_symbol:
            try:
                from fis_three_axis_audit import audit_universe
                self.mode_a_axis_audit = audit_universe(self.mode_a_by_symbol)
                _axis_evidence = self.mode_a_axis_audit.get("axes", {})
                for _axis_name in ("weight_regime", "industry_profile", "value_integrity"):
                    _entry = _axis_evidence.get(_axis_name)
                    if isinstance(_entry, dict):
                        checks[_axis_name] = dict(_entry)
                        checks[_axis_name]["status"] = _entry.get("status", "UNKNOWN")
            except Exception as _axis_exc:
                logger.warning("B2.13 three-axis audit failed: %s", _axis_exc, exc_info=True)
                self.mode_a_axis_audit = {
                    "status": "UNKNOWN", "symbols_checked": 0,
                    "error": "%s: %s" % (type(_axis_exc).__name__, _axis_exc),
                    "axes": {k: {"status": "UNKNOWN"} for k in
                             ("weight_regime", "industry_profile", "value_integrity")},
                    "symbols": {},
                }
                for _axis_name in ("weight_regime", "industry_profile", "value_integrity"):
                    checks[_axis_name] = {"status": "UNKNOWN", "reason": "mode_a_axis_audit_failed"}

        self.axes_status = checks
        self.status = _status_from_axes(checks)

        passed_count = sum(1 for v in checks.values() if v.get("status") == "PASS")
        restricted_count = sum(1 for v in checks.values() if v.get("status") in {"RESTRICTED", "MISMATCH", "INSUFFICIENT"})
        unknown_count = sum(1 for v in checks.values() if v.get("status") == "UNKNOWN")
        mismatch_count = sum(1 for v in checks.values() if v.get("status") == "MISMATCH")

        # app4 (PATCH-04): decision-rule transparency.
        # Reports WHY overall status was chosen. No logic change.
        _restricted_axes = [k for k, v in checks.items() if v.get("status") in {"RESTRICTED", "MISMATCH", "INSUFFICIENT"}]
        _unknown_axes = [k for k, v in checks.items() if v.get("status") == "UNKNOWN"]
        _crit_mismatch = [k for k in CRITICAL_AXES
                          if checks.get(k, {}).get("status") == "MISMATCH"]
        if _crit_mismatch:
            _derivation = "blocked_by_critical_mismatch:" + ",".join(sorted(_crit_mismatch))
        elif _restricted_axes or _unknown_axes:
            _derivation = "restricted_by_mismatch_or_unknown_axes:" + ",".join(sorted(set(_restricted_axes + _unknown_axes)))
        elif passed_count == len(checks):
            _derivation = "all_axes_pass"
        else:
            _derivation = "unknown"

        _universe_fingerprint, _comparison_symbols = self._comparison_universe_identity()
        return {
            "status": self.status,
            "axes": checks,
            "symbols_checked": len(self.artifacts),
            "comparison_universe_fingerprint": _universe_fingerprint,
            "comparison_symbols": _comparison_symbols,
            "summary": {
                "passed": passed_count,
                "restricted": restricted_count,
                "unknown": unknown_count,
                "mismatch": mismatch_count,
                "total": len(checks),
                "overall_status_derivation": _derivation,
                "decision_rule": {
                    "blocked_if": "any critical axis is MISMATCH",
                    "restricted_if": "any axis is UNKNOWN or any non-critical axis is MISMATCH",
                    "pass_if": "all axes PASS",
                    "unknown_if": "no artifacts",
                },
            },
            "module_version": MODULE_VERSION,
            "mode_a_axis_audit": self.mode_a_axis_audit,
        }


__all__ = [
    "MODULE_VERSION",
    "SCHEMA_VERSION",
    "ComparisonSession",
    "CRITICAL_AXES",
]
