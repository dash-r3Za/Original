# comparison_integrity.py (v3.1.0-MINIMAL — Path C rebuild)
"""
Comparison Integrity Validator — Path C minimal rebuild.

Replaces v2.0.0-REMOVED stub (removed_by_user_2026_10_04).

Scope (per roadmap 7.2 minimal subset):
    1. period_alignment      — detects rank_scope mismatch
    2. peer_count_adequacy   — enforces minimum + eligibility
    3. universe_state        — detects staleness / session restrictions

Non-goals (deferred):
    - indicator_type_match    (peer_engine responsibility)
    - peer_data_validity      (detailed; future phase)
    - publication_time_diff   (detailed; future phase)
    - input_data_quality      (data_validator responsibility)

Sources:
    - result.peer_diagnostic     (required)
        Output of peer_engine.PeerEngine.compute()
    - result.comparison_session  (optional, enriches period check)
        Output of comparison_session.ComparisonSession.check_comparability()

Status contract:
    PASS        — all three checks passed
    RESTRICTED  — at least one check restricted (see warnings)
    BLOCKED     — at least one check hard-blocked (peer count below min)
    not_computed — required peer_diagnostic missing / unavailable

Backward compatibility:
    Old contract : {} (empty dict)          ← v2.0.0-REMOVED stub
    New contract : {status, score, reason, components, warnings, ...}

    All consumers in v2.0.0 docstring use:
        - "if not _ci_result"     (truthy check — will NOT trigger fallback)
        - .get()                  (safe)
    Verified consumers:
        orchestrator.py:1302, decision_features.py, gui_display.py,
        gui_helpers.py, output_contract.py

PRODUCTION ACTIVATION NOTICE:
    Activating this file in Production changes behavior of
    orchestrator.py:1304 fallback (bypasses canonical fallback because
    return is now truthy). Per PROJECT_PATCH_PROTOCOL_v3.7, this change
    requires:
        (a) owner approval
        (b) Phase 2.5 shadow execution to quantify impact on decisions
        (c) regression test on telise + 2 other symbols
    Until then, this file is STAGED: it can be tested in isolation and
    its output inspected, but Production continues to fall back.

Runtime evidence (2026-11-14, telise):
    peer_diagnostic.overall.rank_scope = "each_symbol_latest"
    → returns RESTRICTED (period_alignment check).
    This is the correct behavior: telise was ranked against 13 symbols
    where each was scored by its OWN latest period, not a common period.
"""
MODULE_VERSION = "v3.1.0-MINIMAL"

from datetime import datetime, timezone

# Threshold: below 2 * min_required, percentile resolution is coarse.
# With min=3, threshold=6. Below 6 peers, competition ranking yields
# too few distinct percentiles to be reliable for AI consumers.
_PERCENTILE_COARSE_MULTIPLIER = 2

# Universe snapshot age thresholds (days)
_SNAPSHOT_SOFT_AGE = 30       # warning only
_SNAPSHOT_HARD_AGE = 90       # RESTRICTED


def _utcnow_iso():
    return datetime.now(timezone.utc).isoformat()


def _empty_result(reason):
    return {
        "status": "not_computed",
        "score": None,
        "reason": reason,
        "components": {},
        "warnings": [],
        "module_version": MODULE_VERSION,
        "computed_at": _utcnow_iso(),
    }


def _find_period_axis(axes):
    """Return (axis_name, axis_dict) for the period compatibility axis."""
    if not isinstance(axes, dict):
        return None, None
    for exact_name in (
        "period_compatibility",   # comparison_session v1.3.0 canonical
        "period_alignment",
        "fiscal_period",
    ):
        if exact_name in axes and isinstance(axes[exact_name], dict):
            return exact_name, axes[exact_name]
    for k, v in axes.items():
        if isinstance(v, dict) and "period" in str(k).lower():
            return k, v
    return None, None


def _check_period_alignment(peer_diagnostic, comparison_session):
    """
    Detects two failure modes:
      (a) peer_diagnostic.rank_scope != "latest_common_period"
      (b) comparison_session.period_compatibility.RESTRICTED / UNKNOWN
    """
    rank_scope = None
    rank_scope_note = None
    if isinstance(peer_diagnostic, dict):
        overall = peer_diagnostic.get("overall")
        if isinstance(overall, dict):
            rank_scope = overall.get("rank_scope")
            rank_scope_note = overall.get("rank_scope_note")

    # --- comparison_session (preferred source when available) ---
    if isinstance(comparison_session, dict):
        axes = comparison_session.get("axes") or {}
        axis_name, axis = _find_period_axis(axes)
        if axis is not None:
            ax_status = axis.get("status")
            comparison_scope = axis.get("comparison_scope")
            ax_note = axis.get("note")

            if ax_status == "PASS" and comparison_scope == "multi_period":
                return {
                    "status": "PASS",
                    "score": 100.0,
                    "rank_scope": rank_scope,
                    "session_axis": axis_name,
                    "session_axis_status": ax_status,
                    "comparison_scope": comparison_scope,
                    "rank_scope_note": rank_scope_note,
                    "warnings": [],
                }

            if ax_status == "PASS" and comparison_scope == "single_period_only":
                return {
                    "status": "RESTRICTED",
                    "score": 65.0,
                    "rank_scope": rank_scope,
                    "session_axis": axis_name,
                    "session_axis_status": ax_status,
                    "comparison_scope": comparison_scope,
                    "rank_scope_note": rank_scope_note,
                    "warnings": [
                        f"comparison_session axis '{axis_name}' is PASS but "
                        f"comparison_scope='single_period_only' — only one "
                        f"common period; trajectory and reversal are invalid."
                    ],
                }

            if ax_status in ("RESTRICTED", "BLOCKED", "UNKNOWN"):
                return {
                    "status": "RESTRICTED",
                    "score": 50.0 if ax_status == "RESTRICTED" else 35.0,
                    "rank_scope": rank_scope,
                    "session_axis": axis_name,
                    "session_axis_status": ax_status,
                    "comparison_scope": comparison_scope,
                    "rank_scope_note": rank_scope_note,
                    "warnings": [
                        f"comparison_session axis '{axis_name}' = {ax_status}"
                        + (f" (note: {ax_note})" if ax_note else "")
                    ],
                }

    # --- fallback: rely on peer_diagnostic.rank_scope only ---
    if rank_scope == "latest_common_period":
        return {
            "status": "PASS",
            "score": 100.0,
            "rank_scope": rank_scope,
            "session_axis": None,
            "warnings": [],
        }

    if rank_scope == "each_symbol_latest":
        warn = (
            "peer_diagnostic.overall.rank_scope='each_symbol_latest' — "
            "each symbol ranked by its OWN latest period, not a common "
            "period. This can misrepresent cross-period comparison."
        )
        if rank_scope_note:
            warn += f" PeerEngine note: {rank_scope_note}"
        warn += (
            " Provide comparison_session for full period validation, "
            "or treat rank/percentile as within-snapshot only."
        )
        return {
            "status": "RESTRICTED",
            "score": 60.0,
            "rank_scope": rank_scope,
            "session_axis": None,
            "rank_scope_note": rank_scope_note,
            "warnings": [warn],
        }

    # Unknown scope value
    return {
        "status": "RESTRICTED",
        "score": 50.0,
        "rank_scope": rank_scope,
        "session_axis": None,
        "warnings": [f"Unknown rank_scope: {rank_scope!r}"],
    }


def _check_peer_count_adequacy(peer_diagnostic):
    """
    Verify universe_size >= minimum_required, and check percentile
    resolution adequacy.

    Rule:
        n < min_required              → BLOCKED  (should not occur if available=True)
        min_required <= n < 2*min     → RESTRICTED (coarse percentiles)
        n >= 2*min + eligibility ok   → PASS
        eligibility != "ok_status_with_score" → RESTRICTED
    """
    n = None
    min_req = 3
    eligibility = None

    if isinstance(peer_diagnostic, dict):
        n = peer_diagnostic.get("universe_size")
        min_req = peer_diagnostic.get("minimum_required") or 3
        eligibility = peer_diagnostic.get("eligibility")

    if not isinstance(n, int):
        return {
            "status": "BLOCKED",
            "score": 0.0,
            "universe_size": None,
            "minimum_required": min_req,
            "warnings": ["universe_size missing from peer_diagnostic"],
        }

    if n < min_req:
        return {
            "status": "BLOCKED",
            "score": 20.0,
            "universe_size": n,
            "minimum_required": min_req,
            "warnings": [
                f"Peer count {n} < minimum {min_req} — percentile "
                f"comparison unreliable."
            ],
        }

    coarse_threshold = min_req * _PERCENTILE_COARSE_MULTIPLIER
    if n < coarse_threshold:
        return {
            "status": "RESTRICTED",
            "score": 60.0,
            "universe_size": n,
            "minimum_required": min_req,
            "coarse_threshold": coarse_threshold,
            "warnings": [
                f"Peer count {n} is minimally adequate (min={min_req}) "
                f"but below coarse threshold {coarse_threshold}; "
                f"percentile resolution is coarse."
            ],
        }

    if eligibility and eligibility != "ok_status_with_score":
        return {
            "status": "RESTRICTED",
            "score": 70.0,
            "universe_size": n,
            "minimum_required": min_req,
            "eligibility": eligibility,
            "warnings": [f"Peer eligibility degraded: {eligibility}"],
        }

    return {
        "status": "PASS",
        "score": 100.0,
        "universe_size": n,
        "minimum_required": min_req,
        "warnings": [],
    }


def _check_universe_state(peer_diagnostic, comparison_session):
    """
    Verify freshness of the peer universe snapshot, and surface any
    comparison_session restrictions that affect comparability.
    """
    snap = None
    score = 100.0
    status = "PASS"
    warnings = []
    sector_available = None

    if isinstance(peer_diagnostic, dict):
        snap = peer_diagnostic.get("snapshot_date")
        sector = peer_diagnostic.get("sector")
        if isinstance(sector, dict):
            sector_available = bool(sector.get("available"))

    # Snapshot freshness
    if isinstance(snap, str):
        try:
            t = datetime.fromisoformat(snap.replace("Z", "+00:00"))
            age_days = (datetime.now(timezone.utc) - t).days
            if age_days > _SNAPSHOT_HARD_AGE:
                status = "RESTRICTED"
                score = 50.0
                warnings.append(
                    f"Peer snapshot is {age_days} days old "
                    f"(> {_SNAPSHOT_HARD_AGE}); universe may be stale."
                )
            elif age_days > _SNAPSHOT_SOFT_AGE:
                score = 80.0
                warnings.append(
                    f"Peer snapshot is {age_days} days old "
                    f"(> {_SNAPSHOT_SOFT_AGE}); consider refreshing."
                )
        except (ValueError, TypeError):
            warnings.append(f"Unparseable snapshot_date: {snap!r}")

    # comparison_session restrictions
    if isinstance(comparison_session, dict):
        axes = comparison_session.get("axes")
        if isinstance(axes, dict):
            restricted = sorted(
                k for k, v in axes.items()
                if isinstance(v, dict) and v.get("status") == "RESTRICTED"
            )
            if restricted:
                if status == "PASS":
                    status = "RESTRICTED"
                    score = min(score, 65.0)
                warnings.append(
                    f"comparison_session RESTRICTED axes: {restricted}"
                )

    # Soft information: sector availability (not a check, just informative)
    if sector_available is False:
        warnings.append(
            "Sector peer context is unavailable — global percentile "
            "still valid, but industry-relative ranking is missing."
        )

    return {
        "status": status,
        "score": score,
        "snapshot_date": snap,
        "sector_available": sector_available,
        "warnings": warnings,
    }


def _aggregate_status(components):
    statuses = [components[k]["status"] for k in
                ("period_alignment", "peer_count_adequacy", "universe_state")]
    if "BLOCKED" in statuses:
        return "BLOCKED"
    if "RESTRICTED" in statuses:
        return "RESTRICTED"
    return "PASS"


def _primary_reason(components):
    for key in ("period_alignment", "peer_count_adequacy", "universe_state"):
        if components[key]["status"] == "BLOCKED":
            return f"{key}_blocked"
    for key in ("period_alignment", "peer_count_adequacy", "universe_state"):
        if components[key]["status"] == "RESTRICTED":
            return f"{key}_restricted"
    return None


def compute_comparison_integrity(result):
    """
    Entry point — minimal comparison integrity validator.

    See module docstring for status contract, scope, and Production
    activation notice.
    """
    if not isinstance(result, dict):
        return _empty_result("invalid_result_type")

    peer_diagnostic = result.get("peer_diagnostic")
    comparison_session = result.get("comparison_session")

    if not isinstance(peer_diagnostic, dict):
        return _empty_result("peer_diagnostic_missing")

    if not peer_diagnostic.get("available"):
        return _empty_result(
            peer_diagnostic.get("reason") or "peer_diagnostic_unavailable"
        )

    components = {
        "period_alignment": _check_period_alignment(
            peer_diagnostic, comparison_session
        ),
        "peer_count_adequacy": _check_peer_count_adequacy(peer_diagnostic),
        "universe_state": _check_universe_state(
            peer_diagnostic, comparison_session
        ),
    }

    base_score = round(
        sum(components[k]["score"] for k in components) / len(components), 2
    )
    final_status = _aggregate_status(components)
    if final_status == "BLOCKED":
        final_score = min(base_score, 30.0)
    elif final_status == "RESTRICTED":
        final_score = min(base_score, 70.0)
    else:
        final_score = base_score

    all_warnings = []
    for key in ("period_alignment", "peer_count_adequacy", "universe_state"):
        for w in components[key].get("warnings", []):
            all_warnings.append(f"[{key}] {w}")

    return {
        "status": final_status,
        "score": final_score,
        "reason": _primary_reason(components),
        "components": components,
        "warnings": all_warnings,
        "module_version": MODULE_VERSION,
        "computed_at": _utcnow_iso(),
    }


__all__ = ["MODULE_VERSION", "compute_comparison_integrity"]