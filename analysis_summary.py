"""
Analysis Summary Builder - Phase 6 Step 1 (skeleton).

Produces {symbol}_analysis_summary.json - an AI-optimized projection
of a symbol's analysis trajectory.

Contract: ANALYSIS_SUMMARY_CONTRACT.json v1.8.1-R1
Schema:   analysis_summary/v1
Audience: ai_consumer (ASCII-only, snake_case, English notes)

NO_INFERENCE_WITHOUT_EVIDENCE invariant applies.
Required sections include separate score-change and decision-cause projections.
"""

# P2-2 fix: module-level imports required by _trust_override_check.
# Before this patch, _trust_override_check (added by app19b) used
# os.path.isfile without module-level import → NameError for every call.
import os
import json
import math


MODULE_VERSION = "v1.6.0-R1.4B2.14-TREND-FLAGS-VALUATION"  # B2.14 current schema, flags, valuation and trend alerts
SCHEMA_VERSION = "analysis_summary/v1"


# DBT-053 resolution (2026-11-15): ASCII companion for Unicode decision_grade
# Per F-42 (app25): 'ascii_only' was aspirational. Primary field stays Unicode.
# New fields (decision_grade_ascii, decision_grade_stars) provide strict-ASCII
# companion for consumers that require it.
_DECISION_GRADE_ASCII_MAP = {
    "نگهداری": "HOLD",
    "خرید": "BUY",
    "فروش": "SELL",
    "کاهش": "REDUCE",
    "افزایش": "INCREASE",
    "احتیاط": "CAUTION",
    "قوی": "STRONG",
    "شرطی": "CONDITIONAL",
}
_STAR_ASCII_MAP = {
    "\u2605": "*",  # ★
    "\u2606": "-",  # ☆
    "\u26a0": "!",  # ⚠
}


def _to_ascii(text):
    """DBT-053: best-effort ASCII transliteration. Never raises."""
    if not isinstance(text, str):
        return None
    result = text
    for persian, ascii_v in _DECISION_GRADE_ASCII_MAP.items():
        result = result.replace(persian, ascii_v)
    for sym, ascii_v in _STAR_ASCII_MAP.items():
        result = result.replace(sym, ascii_v)
    result = "".join(c if ord(c) < 128 else "?" for c in result)
    return result.strip()


def _extract_stars_from_grade(decision_grade, fallback_stars):
    """DBT-053: extract star count from decision_grade string."""
    if isinstance(decision_grade, str):
        n = decision_grade.count("\u2605")
        if n > 0:
            return n
    if isinstance(fallback_stars, int):
        return fallback_stars
    return None



# P2-2: trust override helper
def _compute_decision_trust_level(gate, decision_grade):
    """DBT-069 resolution: derive explicit trust level from gate + decision_grade.

    Returns: full / provisional / blocked / unknown
    """
    _gate = str(gate or "").lower().strip()
    _dg = str(decision_grade or "").upper().strip()

    if _dg in ("NO_VERDICT", "بدون تصمیم"):
        return "blocked"
    if _gate == "no_verdict":
        return "blocked"
    if _gate == "weak":
        return "provisional"
    if _gate in ("full", "conditional"):
        return "full"
    return "unknown"


def _trust_override_check(symbol):
    """Return True if symbol is in trust_override.json verified list."""
    _p = "trust_override.json"
    if not os.path.isfile(_p):
        return False
    try:
        with open(_p, "r", encoding="utf-8") as _f:
            _d = json.load(_f)
        return str(symbol) in (_d.get("verified_symbols") or [])
    except Exception:
        return False


def _app33_compute_window_alignment(header_windows,
                                     per_symbol_windows,
                                     n_periods,
                                     nominal_flag):
    """app33 (Stage 2c): determine window alignment status for a symbol.

    Compares the header `windows` (nominal for 5-period per app31)
    with per-symbol `window_metadata` (dynamic, from app31). Returns
    an explicit status that consumers can trust.

    Args:
        header_windows:      {wk: {"from", "to", "benchmark_return"}} or None
        per_symbol_windows:  {wk: {"from_period", "to_period", ...}} or None
        n_periods:           int or None (symbol's period count if known)
        nominal_flag:        bool (app31 flag: True = header is nominal)

    Returns:
        {
          "status": str,        # see below
          "header_authoritative": bool,
          "per_symbol_authoritative": bool,
          "per_window_comparison": {wk: {...}},
          "reason": str or None,
        }

    Statuses:
        NOMINAL_ALIGNED_5P    : nominal header + n_periods <= 5;
                                header IS reality.
        NOMINAL_MATCH         : nominal header + per_symbol matches;
                                header valid for this symbol.
        NOMINAL_MISMATCH      : nominal header + per_symbol differs;
                                consumers MUST read per_symbol.
        NOMINAL_NO_PER_SYMBOL : nominal header + per_symbol missing;
                                cannot verify.
        DYNAMIC_MISMATCH      : nominal_flag=False + header != per_symbol.
        PER_SYMBOL_METADATA_MISSING : no nominal flag + no per_symbol.
    """
    out = {
        "status": "UNKNOWN",
        "header_authoritative": False,
        "per_symbol_authoritative": False,
        "per_window_comparison": {},
        "reason": None,
    }

    _has_ps = (isinstance(per_symbol_windows, dict)
               and bool(per_symbol_windows))

    # --- Case A: no per-symbol metadata ---
    if not _has_ps:
        if nominal_flag is True:
            if isinstance(n_periods, int) and n_periods <= 5:
                out["status"] = "NOMINAL_ALIGNED_5P"
                out["header_authoritative"] = True
                out["reason"] = (
                    "header nominal windows M1..M5 are valid for this "
                    "symbol (n_periods <= 5)."
                )
            else:
                out["status"] = "NOMINAL_NO_PER_SYMBOL"
                out["reason"] = (
                    "header windows are NOMINAL and per-symbol metadata "
                    "is missing; alignment cannot be verified. Regenerate "
                    "the index file (app31) to enable per-symbol windows."
                )
        else:
            out["status"] = "PER_SYMBOL_METADATA_MISSING"
            out["reason"] = (
                "no per-symbol window metadata present and no nominal "
                "flag; header windows assumed (pre-app31 file)."
            )
            if isinstance(n_periods, int) and n_periods <= 5:
                out["header_authoritative"] = True
        return out

    # --- Case B: per-symbol available; compare with header ---
    out["per_symbol_authoritative"] = True

    _header = header_windows if isinstance(header_windows, dict) else {}
    _any_mismatch = False
    for _wk in ("1m", "3m", "5m"):
        _h_wk = _header.get(_wk) if isinstance(_header, dict) else None
        _p_wk = (per_symbol_windows.get(_wk)
                 if isinstance(per_symbol_windows, dict) else None)
        _h_from = _h_wk.get("from") if isinstance(_h_wk, dict) else None
        _h_to = _h_wk.get("to") if isinstance(_h_wk, dict) else None
        _p_from = _p_wk.get("from_period") if isinstance(_p_wk, dict) else None
        _p_to = _p_wk.get("to_period") if isinstance(_p_wk, dict) else None
        _aligned = (_h_from == _p_from and _h_to == _p_to)
        out["per_window_comparison"][_wk] = {
            "header_from": _h_from,
            "header_to": _h_to,
            "per_sym_from": _p_from,
            "per_sym_to": _p_to,
            "aligned": _aligned,
        }
        if not _aligned:
            _any_mismatch = True

    if _any_mismatch and nominal_flag is True:
        out["status"] = "NOMINAL_MISMATCH"
        out["reason"] = (
            "header windows (nominal for 5-period) DIFFER from actual "
            "per-symbol windows; consumers MUST read per-symbol "
            "window_metadata, not header."
        )
    elif _any_mismatch:
        out["status"] = "DYNAMIC_MISMATCH"
        out["reason"] = (
            "header windows differ from per-symbol windows; nominal "
            "flag not set — investigate file integrity."
        )
    else:
        out["status"] = "NOMINAL_MATCH"
        out["header_authoritative"] = True
        out["reason"] = None
    return out


CONTRACT_ID = "ANALYSIS_SUMMARY"
# app18: explicit contract version for session_peer_context
SESSION_PEER_CONTEXT_SCHEMA = "session_peer_context/v1"


REQUIRED_SECTIONS = (
    "comparability_warnings",
    "current_state",
    "mode_a_evidence",  # B2.11: independent out_A decision evidence
    "source_reconciliation",  # B2.13: period-qualified out_A vs Trend-AI reconciliation
    "three_axis_universe_summary",
    "decision_evolution",
    "evidence_confidence",
    "final_diagnosis",
    "fundamental_reality_check",
    "improvement_quality",
    "improvement_signals",
    "fundamental_change_alerts",
    "valuation_risk_alerts",
    "module_trajectory",
    "risk_evolution",
    "score_trajectory",
    "weakness_signals",
    "why_score_changed",
    "why_decision",
    # app16 (2026-11-03): 3 additional sections are declared in
    # ANALYSIS_SUMMARY_CONTRACT.json and always emitted by
    # build(), but were missing from this tuple:
    #   - vs_index         (contract: sections.vs_index)
    #   - vs_gold          (contract: sections.vs_gold)
    #   - temporal_integrity (contract: sections.temporal_integrity)
    # Aligning the tuple with the contract and actual output.
    "vs_index",
    "vs_gold",
    "temporal_integrity",
    "trend_diagnostics",  # B2.11: separate score/operating trends and temporal significance
    "analysis_windows",  # app35: also emitted by build() (app42), also in contract
)


class AnalysisSummaryBuilder:
    """Builds an analysis_summary/v1 artifact from canonical sources.

    Canonical inputs (per Contract v1.1.0 compatibility.reads_from):
        trend_ai.json
        comparison_summary/v1.1
        derived_metrics
        score_attribution
        decision_attribution
        comparison_session
    """

    def __init__(self, config=None):
        self.config = config if isinstance(config, dict) else {}

    def build(self, symbol, trend_ai, comparison_summary=None,
              derived_metrics=None, score_attribution=None,
              decision_attribution=None, comparison_session=None,
              mode_a_evidence=None):
        """Entry point - returns a dict matching analysis_summary/v1.

        All 13 sections are always present. Sections not yet
        implemented return {} (empty dict) - this signals "stub" and
        is distinguishable from "computed but empty".
        """
        from datetime import datetime, timezone
        if not isinstance(trend_ai, dict):
            trend_ai = {}

        analysis_scope = {
            "audience": "ai_consumer",
            "time_scope": self._compute_time_scope(trend_ai),
            "current_period": self._compute_current_period(trend_ai),
            "history_depth": self._compute_history_depth(trend_ai),
            "history_role": "evidence_only_not_archive",
        }

        out = {
            "schema_version": SCHEMA_VERSION,
            "contract_id": CONTRACT_ID,
            "symbol": symbol,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "audience": "ai_consumer",
            "analysis_scope": analysis_scope,
        }

        # PATCH-APP8: root-level structured vs_index (single per symbol)
        out["vs_index"] = self._build_vs_index_block(symbol, trend_ai)

        # Canonical gold comparison is calculated once when Trend AI is built.
        # Summary projects that same trust decision instead of independently
        # re-evaluating the symbol from potentially refreshed local audit files.
        # This prevents Trend AI / Summary disagreement on ranking eligibility.
        _canonical_gold = trend_ai.get("vs_gold") if isinstance(trend_ai, dict) else None
        if isinstance(_canonical_gold, dict) and _canonical_gold:
            out["vs_gold"] = dict(_canonical_gold)
            out["vs_gold"].setdefault("_projection_source", "trend_ai.vs_gold")
        else:
            out["vs_gold"] = self._build_vs_gold_block(symbol, trend_ai)
            if isinstance(out.get("vs_gold"), dict):
                out["vs_gold"].setdefault("_projection_source", "summary_recompute_fallback")

        # app43: propagate temporal_integrity from trend_ai (app40)
        out["temporal_integrity"] = self._build_temporal_integrity(trend_ai)

        # Stage D (app42): project analysis_windows from trend_ai
        out["analysis_windows"] = self._build_analysis_windows_projection(trend_ai)

        out["comparability_warnings"] = (
            self._build_comparability_warnings(trend_ai, comparison_session)
        )
        out["current_state"] = (
            self._build_current_state(trend_ai, comparison_summary)
        )
        # B2.11: project independently computed Mode-A decision evidence into Summary.
        # Missing fields remain null/UNKNOWN; no inference from Trend AI is allowed.
        _ma = mode_a_evidence if isinstance(mode_a_evidence, dict) else {}
        _fd = _ma.get("final_decision") if isinstance(_ma.get("final_decision"), dict) else {}
        _ss = _ma.get("score_snapshot") if isinstance(_ma.get("score_snapshot"), dict) else {}
        _rk = _ma.get("risk") if isinstance(_ma.get("risk"), dict) else {}
        _cf = _ma.get("confidence") if isinstance(_ma.get("confidence"), dict) else {}
        _dc = _ma.get("decision_confidence") if isinstance(_ma.get("decision_confidence"), dict) else {}
        _ds = _ma.get("decision_state") if isinstance(_ma.get("decision_state"), dict) else {}
        _fc = _ma.get("flag_counts") if isinstance(_ma.get("flag_counts"), dict) else {}
        _sev = _fc.get("diagnostic_severity_counts") if isinstance(_fc.get("diagnostic_severity_counts"), dict) else {}
        _mods = _ma.get("module_scores") if isinstance(_ma.get("module_scores"), dict) else {}
        _unit_contract = _ma.get("unit_contract") if isinstance(_ma.get("unit_contract"), dict) else {}
        _unit_details = _ma.get("unit_contract_details") if isinstance(_ma.get("unit_contract_details"), (dict, list)) else None
        _ma_suff = _ma.get("data_sufficiency") if isinstance(_ma.get("data_sufficiency"), dict) else (_ma.get("data_sufficiency_gate") if isinstance(_ma.get("data_sufficiency_gate"), dict) else {})
        _ma_input = _ma.get("input_data") if isinstance(_ma.get("input_data"), dict) else {}
        _ma_period_identity = _ma_input.get("period_identity") if isinstance(_ma_input.get("period_identity"), dict) else {}
        _ma_source_period_key = _ma_period_identity.get("period_key")
        _ma_suff_period_key = _ma_suff.get("m_period_key")
        _ma_period_key = (_ma_source_period_key if isinstance(_ma_source_period_key, str) and _ma_source_period_key.strip()
                          else _ma_suff_period_key)
        _ordinal_m_key = bool(isinstance(_ma_period_key, str) and
                               __import__("re").fullmatch(r"M[1-9][0-9]{0,2}", _ma_period_key))
        if not isinstance(_ma_period_key, str) or not _ma_period_key.strip():
            _ma_period_key = None
        if _ma_source_period_key and _ma_suff_period_key and _ma_source_period_key != _ma_suff_period_key:
            _ma_period_projection_status = "SOURCE_SUFFICIENCY_CONFLICT"
        elif _ma_source_period_key and _ma_source_period_key != _ma_suff_period_key:
            _ma_period_projection_status = "SOURCE_NOT_PROPAGATED_TO_SUFFICIENCY"
        elif _ma_period_key:
            _ma_period_projection_status = "CONSISTENT"
        else:
            _ma_period_projection_status = "UNKNOWN"
        _flags = _ma.get("flags") if isinstance(_ma.get("flags"), list) else []
        _flag_inventory = _ma.get("flag_inventory") if isinstance(_ma.get("flag_inventory"), list) else []
        _badges = _ma.get("badges") if isinstance(_ma.get("badges"), list) else []
        _critical_flags = [f for f in _flags if isinstance(f, dict) and str(f.get("severity", "")).lower() == "critical"]
        _calibration = _ma.get("calibration") if isinstance(_ma.get("calibration"), dict) else {}
        _bubble = _calibration.get("bubble_risk") if isinstance(_calibration.get("bubble_risk"), dict) else {}
        _prepriced = _calibration.get("pre_priced_growth") if isinstance(_calibration.get("pre_priced_growth"), dict) else {}
        _valuation_risk_alerts = {
            "available": bool(_bubble or _prepriced),
            "authority": "DIAGNOSTIC_ONLY_NO_SCORE_EFFECT",
            "bubble_risk": {
                "level": _bubble.get("bubble_level"),
                "score": _bubble.get("bubble_score"),
                "coverage": _bubble.get("coverage"),
                "flags": _bubble.get("flags") or [],
                "trace": _bubble.get("trace") or {},
            },
            "pre_priced_growth": {
                "level": _prepriced.get("pre_priced_level"),
                "score": _prepriced.get("pre_priced_score"),
                "valuation_premium_ratio": _prepriced.get("valuation_premium_ratio"),
                "growth_expectation_score": _prepriced.get("growth_expectation_score"),
                "flags": _prepriced.get("flags") or [],
                "trace": _prepriced.get("trace") or {},
            },
            "overvaluation_classifier": {
                "status": "NO_SEPARATE_BINARY_CLASSIFIER",
                "valuation_module_score": (_mods.get("valuation") or {}).get("score") if isinstance(_mods.get("valuation"), dict) else None,
                "note": "Valuation score, bubble-risk and priced-in-growth diagnostics are distinct; no definitive bubble/overvaluation verdict is inferred.",
            },
        }
        _constraints = _ma.get("constraints") if isinstance(_ma.get("constraints"), dict) else {}
        _constraint_trace = _constraints.get("constraint_trace") if isinstance(_constraints.get("constraint_trace"), list) else []
        _module_scores = {}
        for _module_name in ("profitability", "growth", "valuation", "financial_health", "momentum"):
            _module_entry = _mods.get(_module_name)
            _module_score = _module_entry.get("score") if isinstance(_module_entry, dict) else None
            _module_scores[_module_name] = _module_score if isinstance(_module_score, (int, float)) else None
        out["mode_a_evidence"] = {
            "available": bool(_ma),
            "period_key": _ma_period_key,
            "period_identity_status": _ma_suff.get("period_identity_status"),
            "data_sufficiency_m_period_key": _ma_suff_period_key,
            "period_alignment_status": _ma_suff.get("period_alignment_status"),
            "pit_eligibility": _ma_suff.get("pit_eligibility"),
            "pit_missing_fields": _ma_suff.get("pit_missing_fields") or [],
            "period_key_source": "input_data.period_identity" if _ma_source_period_key else "data_sufficiency",
            "period_projection_status": _ma_period_projection_status,
            "period_comparison_eligible": _ordinal_m_key,
            "final_score": _fd.get("final_score_canonical", _fd.get("final_score", _ss.get("final_score"))),
            "recommendation": _fd.get("canonical_recommendation", _fd.get("recommendation", _ss.get("recommendation"))),
            "stars": _fd.get("stars_count", _ds.get("stars", {}).get("final") if isinstance(_ds.get("stars"), dict) else None),
            "risk_level": _rk.get("risk_level", _rk.get("level")),
            "risk_score": _rk.get("risk_score", _rk.get("absolute_risk")),
            "confidence_score": _cf.get("confidence_score", _dc.get("score")),
            "conviction": _cf.get("conviction", _dc.get("conviction")),
            "module_scores": _module_scores,
            "gate": _dc.get("gate", (_ds.get("confidence") or {}).get("gate") if isinstance(_ds.get("confidence"), dict) else None),
            "decision_usable": _dc.get("decision_usable", _ds.get("decision_usable")),
            "active_flags": _ma.get("active_flags") if isinstance(_ma.get("active_flags"), list) else [],
            "flags": _flags,
            "flag_inventory": _flag_inventory,
            "badges": _badges,
            "badge_status": "EMITTED" if _badges else "NOT_EMITTED_BY_MODE_A",
            "valuation_risk_alerts": _valuation_risk_alerts,
            "flag_counts": dict(_fc),
            "critical_flag_count": _sev.get("critical", _fc.get("critical")),
            "critical_flags": _critical_flags,
            "limiting_reasons": _fd.get("limiting_reasons") if isinstance(_fd.get("limiting_reasons"), list) else [],
            "blocked_reasons": _fd.get("blocked_reasons") if isinstance(_fd.get("blocked_reasons"), list) else [],
            "constraint_trace": _constraint_trace,
            "unit_contract": dict(_unit_contract),
            "unit_contract_details": _unit_details,
            "score_attribution": score_attribution if isinstance(score_attribution, dict) else _ma.get("score_attribution"),
            "decision_attribution": decision_attribution if isinstance(decision_attribution, dict) else _ma.get("decision_attribution"),
            "source": "out_A",
            "missing_policy": "MISSING_REMAINS_NULL_NOT_INFERRED_FROM_TREND_AI",
        }
        out["valuation_risk_alerts"] = _valuation_risk_alerts
        # B2.13: expose per-symbol evidence for the three previously deferred
        # comparison axes. This is diagnostic only and never mutates score.
        _session_payload = comparison_session if isinstance(comparison_session, dict) else {}
        _axis_audit = _session_payload.get("mode_a_axis_audit")
        if isinstance(_axis_audit, dict):
            _axis_symbols = _axis_audit.get("symbols") if isinstance(_axis_audit.get("symbols"), dict) else {}
            _symbol_axis = _axis_symbols.get(str(symbol)) if isinstance(_axis_symbols, dict) else None
            out["mode_a_evidence"]["three_axis_audit"] = _symbol_axis if isinstance(_symbol_axis, dict) else None
            _axis_bundle = _axis_audit.get("axes") if isinstance(_axis_audit.get("axes"), dict) else {}
            out["three_axis_universe_summary"] = {
                "status": _axis_audit.get("status"),
                "symbols_checked": _axis_audit.get("symbols_checked"),
                "weight_regime": _axis_bundle.get("weight_regime"),
                "industry_profile": _axis_bundle.get("industry_profile"),
                "value_integrity": _axis_bundle.get("value_integrity"),
            }
        else:
            out["mode_a_evidence"]["three_axis_audit"] = None
            out["three_axis_universe_summary"] = {"status": "UNKNOWN", "symbols_checked": 0}
        # B2.13: qualify the two score/decision sources by period. current_state
        # remains Trend-AI latest-period evidence; mode_a_evidence remains out_A.
        _trend_state = out.get("current_state") if isinstance(out.get("current_state"), dict) else {}
        _ma_score = out["mode_a_evidence"].get("final_score")
        _trend_score = _trend_state.get("score")
        _ma_rec = out["mode_a_evidence"].get("recommendation")
        _trend_rec = _trend_state.get("recommendation")
        _normalize_rec = lambda v: str(v or "").strip().lower()
        _ma_rec_norm = _normalize_rec(_ma_rec)
        _trend_rec_norm = _normalize_rec(_trend_rec)
        _ma_rec_base = _ma_rec_norm.replace(" (conditional)", "")
        _trend_rec_base = _trend_rec_norm.replace(" (conditional)", "")
        if _ma_rec is None or _trend_rec is None:
            _rec_relation = "UNKNOWN"
        elif _ma_rec_norm == _trend_rec_norm:
            _rec_relation = "SAME_ACTION"
        elif _ma_rec_base == _trend_rec_base:
            _rec_relation = "CONDITIONALITY_OR_INTENSITY_DIFFERENCE"
        elif {_ma_rec_base, _trend_rec_base} in ({"buy", "sell"}, {"buy", "reduce"}, {"sell", "increase"}):
            _rec_relation = "OPPOSITE_DIRECTION"
        else:
            _rec_relation = "ACTION_DIFFERENCE"
        _score_delta = (round(float(_ma_score) - float(_trend_score), 4)
                        if isinstance(_ma_score, (int, float)) and isinstance(_trend_score, (int, float)) else None)
        _trend_period_key = self._compute_current_period(trend_ai)
        _trend_period_key = (_trend_period_key if isinstance(_trend_period_key, str)
                             and __import__("re").fullmatch(r"M(?:[1-9][0-9]{0,2})", _trend_period_key) else None)
        _period_comparable = bool(_ordinal_m_key and _trend_period_key and _ma_period_key == _trend_period_key)
        _period_status = ("ALIGNED" if _period_comparable else
                          "MISMATCH" if _ordinal_m_key and _trend_period_key else "UNKNOWN")
        out["source_reconciliation"] = {
            "mode_a_source": "out_A",
            "trend_source": "trend_ai.periods.latest",
            "mode_a_score": _ma_score,
            "trend_ai_score": _trend_score,
            "mode_a_minus_trend_ai_score": _score_delta,
            "mode_a_period_key": _ma_period_key,
            "mode_a_period_projection_status": _ma_period_projection_status,
            "mode_a_period_comparison_eligible": _ordinal_m_key,
            "trend_ai_period_key": _trend_period_key,
            "period_status": _period_status,
            "score_status": ("NOT_COMPARABLE" if not _period_comparable else
                             "ALIGNED" if _score_delta is not None and abs(_score_delta) <= 0.01
                             else "DIVERGENT" if _score_delta is not None else "UNKNOWN"),
            "mode_a_recommendation": _ma_rec,
            "trend_ai_recommendation": _trend_rec,
            "recommendation_relation": (_rec_relation if _period_comparable else "NOT_COMPARABLE"),
            "decision_authority_note": "The two sources are intentionally separate; neither is overwritten by the other. Resolve lineage/current-period differences before treating disagreement as a decision signal.",
        }
        # B2.10: expose the three trend constructs without conflating them.
        # Score trajectory is the canonical headline direction; operating
        # trend and v3.2 remain independent diagnostics.
        out["trend_diagnostics"] = self._build_trend_diagnostics(trend_ai)
        out["provenance"] = self._build_provenance_projection(trend_ai)
        for _pk in ("analysis_run_id", "calculation_id", "calculation_hash"):
            _pv = out["provenance"].get(_pk)
            if _pv not in (None, ""):
                out[_pk] = _pv
        out["decision_evolution"] = (
            self._build_decision_evolution(trend_ai)
        )
        out["evidence_confidence"] = (
            self._build_evidence_confidence(
                trend_ai, out.get("vs_index"), out.get("vs_gold")
            )
        )
        out["final_diagnosis"] = (
            self._build_final_diagnosis(trend_ai, derived_metrics)
        )
        out["fundamental_reality_check"] = (
            self._build_fundamental_reality_check(trend_ai)
        )
        out["improvement_quality"] = (
            self._build_improvement_quality(trend_ai)
        )
        if isinstance(out.get("improvement_quality"), dict):
            out["improvement_quality"]["recovery"] = (
                (out.get("final_diagnosis") or {}).get("state_classification") == "recovery"
                if isinstance(out.get("final_diagnosis"), dict) else False
            )
            try:
                from patch24_integrity import improvement_confirmation
                out["improvement_quality"]["confirmation"] = improvement_confirmation(
                    out["improvement_quality"]
                )
            except Exception:
                pass
        out["improvement_signals"] = (
            self._build_improvement_signals(trend_ai)
        )
        out["fundamental_change_alerts"] = self._build_fundamental_change_alerts(trend_ai)
        out["module_trajectory"] = (
            self._build_module_trajectory(trend_ai)
        )
        out["risk_evolution"] = (
            self._build_risk_evolution(trend_ai)
        )
        out["score_trajectory"] = (
            self._build_score_trajectory(trend_ai)
        )
        out["weakness_signals"] = (
            self._build_weakness_signals(trend_ai, derived_metrics)
        )
        out["why_score_changed"] = (
            self._build_why_score_changed(trend_ai, score_attribution,
                                          decision_attribution)
        )
        out["why_decision"] = self._build_why_decision(trend_ai, decision_attribution)
        out["key_metrics_trust"] = self._build_key_metrics_trust_check(trend_ai)
        out["decision_overrides_projection"] = (
            self._build_decision_overrides_projection(trend_ai)
        )
        out["momentum_decomposition"] = (
            self._build_momentum_decomposition(trend_ai)
        )
        # F-X7 (2026-11-14): project rank_trajectory from trend_ai
        out["rank_trajectory"] = self._build_rank_trajectory_projection(
            trend_ai, comparison_summary=comparison_summary, symbol=symbol
        )
        # F-X26 (2026-11-14): project comparison_gate from comparison_session
        out["comparison_gate"] = self._build_comparison_gate_projection(
            comparison_session
        )
        _cg = out.get("comparison_gate") or {}
        _cg_status = _cg.get("status", "UNKNOWN")
        _cg_axes = (_cg.get("axes_summary")
                    if isinstance(_cg.get("axes_summary"), dict) else {})

        def _comparison_axis_status(axis_name):
            """Read both legacy string and structured axis projections.

            ComparisonSession emits structured axis objects, while the
            AnalysisSummary projection intentionally serializes axes_summary
            as status strings.  Consumers must accept both representations.
            Unknown/malformed values remain UNKNOWN (fail-closed).
            """
            _value = _cg_axes.get(axis_name)
            if isinstance(_value, dict):
                _value = _value.get("status", "UNKNOWN")
            if not isinstance(_value, str):
                return "UNKNOWN"
            _status = _value.strip().upper()
            return (_status if _status in
                    ("PASS", "RESTRICTED", "BLOCKED", "MISMATCH", "UNKNOWN", "INSUFFICIENT")
                    else "UNKNOWN")

        _model_gate_pass = all(
            _comparison_axis_status(axis) == "PASS"
            for axis in ("schema_version", "semantic_schema", "config_hash",
                         "system_build_id", "module_versions", "threshold_registry",
                         "effect_ledger", "weight_regime", "industry_profile")
        )
        _data_gate_status = _comparison_axis_status("data_evidence")
        _data_gate_pass = _data_gate_status == "PASS"
        _period_axis_status = _comparison_axis_status("period_axis_integrity")
        _period_axis_pass = _period_axis_status == "PASS"
        _value_integrity_status = _comparison_axis_status("value_integrity")
        _value_integrity_pass = _value_integrity_status == "PASS"
        _cs = out.get("current_state")
        if isinstance(_cs, dict):
            _score_period_key = _cs.get("score_period_key")
            _rank_period_key = _cs.get("rank_period_key")
            _rank_period_aligned = bool(
                _score_period_key and _rank_period_key
                and _score_period_key == _rank_period_key
            )
            _cs["rank_period_alignment"] = {
                "score_period_key": _score_period_key,
                "rank_period_key": _rank_period_key,
                "status": "ALIGNED" if _rank_period_aligned else "MISMATCH_OR_UNKNOWN",
                "reason": None if _rank_period_aligned else "score_period_key_does_not_match_rank_period_key",
            }
            if not _rank_period_aligned:
                _cs["rank_comparable"] = False
            _rank_official = (_rank_period_aligned
                              and _cs.get("rank") is not None
                              and _cs.get("decision_trust_level") == "full"
                              and _cs.get("rank_comparable") is True
                              and _cg_status == "PASS" and _model_gate_pass
                              and _data_gate_pass and _period_axis_pass
                              and _value_integrity_pass)
            _cs["rank_authority"] = (
                "OFFICIAL_COMPARABLE_SNAPSHOT" if _rank_official
                else ("DIAGNOSTIC_ONLY" if _cs.get("diagnostic_rank") is not None
                      else "NOT_RANKED")
            )
            _cs["rank_comparable_across_symbols"] = bool(_rank_official)
            # PATCH24: expose three rank meanings explicitly. Never require a
            # consumer to infer authority from a non-null generic rank field.
            _cs["raw_rank"] = _cs.get("raw_rank", _cs.get("rank"))
            _cs["diagnostic_rank"] = (
                _cs.get("diagnostic_rank")
                if _cs.get("diagnostic_rank") is not None
                else (_cs.get("rank") if not _rank_official else None)
            )
            _cs["official_rank"] = _cs.get("rank") if _rank_official else None
            if _rank_official:
                _rank_reason = "model_and_data_evidence_gates_pass"
            elif _cs.get("rank") is None and _cs.get("rank_reason"):
                _rank_reason = str(_cs.get("rank_reason"))
            elif _cs.get("decision_trust_level") != "full":
                _rank_reason = "decision_trust_" + str(_cs.get("decision_trust_level") or "unknown")
            elif not _rank_period_aligned:
                _rank_reason = "score_rank_period_mismatch"
            elif not _period_axis_pass:
                _rank_reason = "period_axis_integrity_" + _period_axis_status.lower()
            elif not _value_integrity_pass:
                _rank_reason = "value_integrity_" + _value_integrity_status.lower()
            elif not _data_gate_pass:
                _rank_reason = "data_evidence_gate_" + _data_gate_status.lower()
            else:
                _rank_reason = "model_comparability_gate_" + str(_cg_status).lower()
            _cs["rank_authority_reason"] = _rank_reason
        _tm_a = (trend_ai.get("metadata")
                 if isinstance(trend_ai, dict) else None)
        if isinstance(_tm_a, dict):
            out["trend_metadata"] = {
                "config_hash": _tm_a.get("config_hash"),
                "session_ids_seen": _tm_a.get("session_ids_seen"),
                "trend_ai_generated_at": _tm_a.get("generated_at"),
                "trend_ai_version": _tm_a.get("version"),
            }

        # PATCH24: explicit output-level trust/coverage contract. Diagnostic only;
        # it never changes scores, weights, thresholds, or recommendations.
        try:
            from patch23_output_integrity import build_output_integrity
            out["output_integrity"] = build_output_integrity(
                trend_ai, out.get("current_state"), out.get("comparison_gate"),
                out.get("improvement_quality")
            )
        except Exception as _p23_exc:
            out["output_integrity"] = {
                "schema_version": "1.1",
                "release_patch": "PATCH24",
                "scoring_effect": False,
                "status": "UNAVAILABLE",
                "error_type": type(_p23_exc).__name__,
                "decision_use": "SHADOW_ONLY",
            }
        return out

    # -----------------------------------------------------------------
    # Top-level scope helpers (projection from trend_ai.periods)
    # -----------------------------------------------------------------
    @staticmethod
    def _get_periods(trend_ai):
        if not isinstance(trend_ai, dict):
            return []
        ps = trend_ai.get("periods")
        return ps if isinstance(ps, list) else []

    @classmethod
    def _compute_time_scope(cls, trend_ai):
        periods = cls._get_periods(trend_ai)
        labels = [p.get("period") for p in periods
                  if isinstance(p, dict) and p.get("period")]
        if not labels:
            return "unknown"
        if len(labels) == 1:
            return labels[0]
        return labels[0] + "_to_" + labels[-1]

    @classmethod
    def _compute_current_period(cls, trend_ai):
        periods = cls._get_periods(trend_ai)
        for p in reversed(periods):
            if isinstance(p, dict) and p.get("period"):
                return p["period"]
        return "unknown"

    @classmethod
    def _compute_history_depth(cls, trend_ai):
        # P2-21: count only periods with a non-empty label.
        # Otherwise, an empty/label-less dict inflates depth
        # while time_scope remains consistent with labels.
        periods = cls._get_periods(trend_ai)
        return len([
            p for p in periods
            if isinstance(p, dict) and p.get("period")
        ])

    @staticmethod
    def _comparison_evidence_level(block, kind="index"):
        """Return a conservative evidence tag from the actual comparison state."""
        if not isinstance(block, dict) or not block.get("available"):
            return "UNAVAILABLE"
        trust = str(block.get("trust_level") or "").strip().lower()
        reason = str(block.get("reason") or "").upper()
        if trust in ("suspected", "invalid") or "SUSPECTED" in reason:
            return "SUSPECTED"
        if (block.get("calculation_valid") is True
                and block.get("source_trusted") is True
                and block.get("eligible_for_ranking") is True
                and trust == "verified"):
            return "PROVEN"
        if block.get("calculation_valid") is True:
            return "PARTIALLY_PROVEN"
        return "UNVERIFIED"

    @staticmethod
    def _current_benchmark_windows(trend_ai):
        """Recompute benchmark excess returns against the active M-series.

        Uses only explicit M labels present in both the stock trend and the
        current FIS_BENCHMARK_DATA. Common available observations are ordered
        numerically and treated as a consecutive observed sequence. Unexpected
        label jumps do not block otherwise available windows; original labels
        remain attached to the result for audit.
        """
        import json as _json
        from pathlib import Path as _Path
        _module_dir = _Path(__file__).resolve().parent
        path = _module_dir / "FIS_BENCHMARK_DATA.json"
        if not path.is_file():
            path = _Path.cwd() / "FIS_BENCHMARK_DATA.json"
        if not path.is_file():
            return {"available": False, "reason": "benchmark_data_not_found"}
        try:
            payload = _json.loads(path.read_text(encoding="utf-8"))
            benchmark = payload.get("per_period") or {}
        except Exception:
            return {"available": False, "reason": "benchmark_data_invalid"}
        if not isinstance(benchmark, dict):
            return {"available": False, "reason": "benchmark_series_invalid"}

        prices = {}
        duplicates = set()
        for item in (trend_ai.get("periods") or []) if isinstance(trend_ai, dict) else []:
            if not isinstance(item, dict):
                continue
            label = str(item.get("period") or "").strip().upper()
            if not (label.startswith("M") and label[1:].isdigit()
                    and 1 <= int(label[1:]) <= 999):
                continue
            metrics = item.get("key_metrics") or {}
            value = metrics.get("price") if isinstance(metrics, dict) else None
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)) or float(value) <= 0:
                continue
            if label in prices:
                duplicates.add(label)
            prices[label] = float(value)
        if duplicates:
            return {"available": False, "reason": "duplicate_stock_periods", "duplicate_periods": sorted(duplicates, key=lambda x: int(x[1:]))}

        common = []
        for label, price in prices.items():
            b = benchmark.get(label)
            if (isinstance(b, (int, float)) and not isinstance(b, bool)
                    and math.isfinite(float(b)) and float(b) > 0):
                common.append((int(label[1:]), label, price, float(b)))
        common.sort(key=lambda x: x[0])
        if not common:
            return {"available": False, "reason": "no_common_stock_benchmark_periods"}

        # Use the latest N available common observations; M label jumps are
        # not treated as missing slots under contract v1.1.0.
        definitions = {"1m": 2, "3m": 4, "5m": 5}
        windows = {}
        for key, count in definitions.items():
            if len(common) < count:
                windows[key] = {"status": "unavailable", "reason": "insufficient_available_common_observations", "required_periods": count, "available_periods": len(common)}
                continue
            seq = common[-count:]
            start, end = seq[0], seq[-1]
            stock_return = end[2] / start[2] - 1.0
            benchmark_return = end[3] / start[3] - 1.0
            windows[key] = {
                "status": "computed", "from_period": start[1], "to_period": end[1],
                "stock_return_window": stock_return,
                "benchmark_return_window": benchmark_return,
                "alpha": stock_return - benchmark_return,
                "periods": [x[1] for x in seq],
            }
        return {
            "available": any(x.get("status") == "computed" for x in windows.values()),
            "reason": None if any(x.get("status") == "computed" for x in windows.values()) else "insufficient_available_common_observations",
            "windows": windows,
            "latest_common_period": common[-1][1],
            "benchmark_generated_at": payload.get("generated_at_utc"),
            "benchmark_revision": payload.get("data_entry_audit", {}).get("revision") if isinstance(payload.get("data_entry_audit"), dict) else None,
        }

    def _build_vs_index_block(self, symbol, trend_ai):
        """PATCH-APP8 + P2-4: read root-level vs_index from trend_ai + mask unverified.

        P2-4: mirror vs_gold masking policy for AI consumers. When trust_level
        != verified AND symbol is NOT in trust_override.json, mask alpha_*m to
        null. Preserve raw value in computed_value_*m for audit trail.

        Structure (produced by gui_display._get_vs_index_dict):
            available, symbol, alpha_1m, alpha_3m, alpha_5m,
            source, source_meta, reason, note, warning?
        Added by P2-4:
            computed_value_1m/3m/5m : raw alpha before masking (audit)
            masked                  : true when alphas are masked
            masked_reason           : unverified_source | suspected_source
            trust_override_applied  : true when owner-verified override
        """
        if not isinstance(trend_ai, dict):
            return {"available": False, "reason": "no_trend_ai"}
        _raw = trend_ai.get("vs_index")
        if isinstance(_raw, str):
            return {"available": True, "legacy_string": _raw}
        if not isinstance(_raw, dict):
            # Current benchmark series is the canonical calculation source.
            # A missing/stale cached vs_index block must not prevent a fresh
            # diagnostic calculation; trust remains fail-closed below.
            _raw = {
                "available": True, "symbol": str(symbol),
                "trust_level": "review_required",
                "calculation_valid": False, "source_trusted": False,
                "eligible_for_ranking": False,
                "source": "FIS_BENCHMARK_DATA.json + trend_ai.periods",
                "source_meta": {},
            }
        v = dict(_raw)  # P2-4: copy to avoid mutating trend_ai

        # PATCH22-R2: do not trust cached index windows after the benchmark
        # series changes. Recompute from the current benchmark and explicit
        # stock M labels; without a current price-alignment PASS the result is
        # diagnostic only, never rankable.
        _current_bm = self._current_benchmark_windows(trend_ai)
        if _current_bm.get("available"):
            _old_trust = str(v.get("trust_level") or "").lower()
            _alignment = {}
            try:
                _ap = os.path.join(os.path.dirname(os.path.abspath(__file__)), "FIS_COMPARISON_PRICE_ALIGNMENT_AUDIT.json")
                if not os.path.isfile(_ap):
                    _ap = os.path.join(os.getcwd(), "FIS_COMPARISON_PRICE_ALIGNMENT_AUDIT.json")
                if os.path.isfile(_ap):
                    with open(_ap, "r", encoding="utf-8") as _af:
                        _ad = json.load(_af)
                    _alignment = {str(x.get("symbol", "")).upper(): x
                                  for x in (_ad.get("per_symbol") or [])
                                  if isinstance(x, dict)}.get(str(symbol).upper(), {})
            except Exception:
                _alignment = {}
            _expected = {p for w in (_current_bm.get("windows") or {}).values()
                         if w.get("status") == "computed" for p in (w.get("periods") or [])}
            _matched = set(_alignment.get("matched_periods") or [])
            _aligned = (_alignment.get("status") == "ALIGNED" and bool(_expected)
                        and _expected.issubset(_matched))
            _window_meta = {}
            for _wk, _we in (_current_bm.get("windows") or {}).items():
                if _we.get("status") == "computed":
                    v["computed_value_" + _wk] = _we.get("alpha")
                    v["alpha_" + _wk] = ("{:+.1f}%".format(_we["alpha"] * 100.0)
                                         if _aligned and _old_trust == "verified" else None)
                    _window_meta[_wk] = {
                        "from_period": _we["from_period"], "to_period": _we["to_period"],
                        "stock_return_window": _we["stock_return_window"],
                        "benchmark_return_window": _we["benchmark_return_window"],
                        "status": "verified" if _aligned and _old_trust == "verified" else "diagnostic_only",
                        "periods": _we.get("periods", []),
                    }
                    v["status_" + _wk] = "verified" if _aligned and _old_trust == "verified" else "diagnostic_only"
                    v["reason_" + _wk] = None if _aligned and _old_trust == "verified" else "current_benchmark_recomputed_price_alignment_not_verified"
                else:
                    v["computed_value_" + _wk] = None
                    v["alpha_" + _wk] = None
                    v["status_" + _wk] = "unavailable"
                    v["reason_" + _wk] = _we.get("reason")
            v["window_metadata"] = _window_meta
            v["window_definitions_per_symbol"] = _window_meta
            v["current_benchmark_recomputed"] = True
            v["latest_common_period"] = _current_bm.get("latest_common_period")
            v["price_alignment_status"] = _alignment.get("status") or "NOT_ASSESSED"
            v["source_trust_status"] = _old_trust or "unknown"
            v["calculation_valid"] = True
            v["source_trusted"] = bool(_aligned and _old_trust == "verified")
            v["eligible_for_ranking"] = bool(v["source_trusted"])
            v["trust_level"] = "verified" if v["source_trusted"] else "review_required"
            if v["source_trusted"]:
                v["reason"] = None
            elif not _aligned:
                v["reason"] = "price_alignment_not_verified"
            else:
                v["reason"] = "source_trust_not_verified"
            v["source_meta"] = dict(v.get("source_meta") or {})
            v["source_meta"].update({
                "benchmark": "TEDPIX", "method": "simple_excess_return",
                "basis": "price_return", "generated_at": _current_bm.get("benchmark_generated_at"),
                "benchmark_revision": _current_bm.get("benchmark_revision"),
                "window_definitions_per_symbol": _window_meta,
                "window_definitions": {
                    _wk: {
                        "from": _we.get("from_period"),
                        "to": _we.get("to_period"),
                        "benchmark_return": _we.get("benchmark_return_window"),
                    }
                    for _wk, _we in _window_meta.items()
                },
                "windows_nominal_for_5_period_only": False,
            })
            v["diagnostic_calculation_available"] = True
            v["display_usable"] = any(
                v.get("alpha_" + _wk) is not None for _wk in ("1m", "3m", "5m")
            )
            v["decision_usable"] = bool(v.get("eligible_for_ranking"))
            v["diagnostic_only"] = bool(not v["decision_usable"])
            v["usability_semantics"] = {
                "legacy_usable": "calculation payload availability only",
                "display_usable": "at least one trust-approved alpha is exposed",
                "decision_usable": "eligible_for_ranking is true",
            }
        else:
            v["current_benchmark_recomputed"] = False
            v["current_benchmark_reason"] = _current_bm.get("reason")

        # app33 (Stage 2c): attach per-symbol window metadata + nominal
        # flag + alignment status. Source: trend_ai.vs_index which
        # carries these fields after app32. For pre-app31 files, both
        # per_symbol and window_metadata will be None; alignment
        # reports PER_SYMBOL_METADATA_MISSING.
        _src_meta33 = v.get("source_meta") if v.get("current_benchmark_recomputed") else _raw.get("source_meta")
        if isinstance(_src_meta33, dict):
            if not v.get("current_benchmark_recomputed"):
                v["window_definitions_per_symbol"] = _src_meta33.get(
                    "window_definitions_per_symbol")
            v["windows_nominal_for_5_period_only"] = bool(
                _src_meta33.get("windows_nominal_for_5_period_only", False))
            v["windows_nominal_note"] = _src_meta33.get(
                "windows_nominal_note")
            _h_win33 = _src_meta33.get("window_definitions")
            _p_win33 = v.get("window_definitions_per_symbol") if v.get("current_benchmark_recomputed") else _src_meta33.get("window_definitions_per_symbol")
            _nominal33 = bool(
                _src_meta33.get("windows_nominal_for_5_period_only", False))
        else:
            if not v.get("current_benchmark_recomputed"):
                v["window_definitions_per_symbol"] = None
            v["windows_nominal_for_5_period_only"] = False
            v["windows_nominal_note"] = None
            _h_win33 = None
            _p_win33 = v.get("window_definitions_per_symbol") if v.get("current_benchmark_recomputed") else None
            _nominal33 = False
        if not v.get("current_benchmark_recomputed"):
            v["window_metadata"] = _raw.get("window_metadata")

        # Determine symbol period count for alignment classification.
        _n_periods33 = None
        _md33 = trend_ai.get("metadata") if isinstance(trend_ai, dict) else None
        if isinstance(_md33, dict):
            _pc33 = _md33.get("period_count")
            if isinstance(_pc33, int) and not isinstance(_pc33, bool):
                _n_periods33 = _pc33
            else:
                _po33 = _md33.get("period_order")
                if isinstance(_po33, list):
                    _n_periods33 = len(_po33)
        if _n_periods33 is None:
            _ps33 = trend_ai.get("periods") if isinstance(trend_ai, dict) else None
            if isinstance(_ps33, list):
                _n_periods33 = len(_ps33)

        v["window_alignment"] = _app33_compute_window_alignment(
            _h_win33, _p_win33, _n_periods33, _nominal33,
        )

        # P2-4: preserve raw values before masking
        for _wk in ("1m", "3m", "5m"):
            if "computed_value_" + _wk not in v:
                v["computed_value_" + _wk] = v.get("alpha_" + _wk)
        _trust = v.get("trust_level")
        _override = _trust_override_check(str(symbol))
        if _trust == "verified":
            v["masked"] = False
        elif _override:
            v["masked"] = False
            v["trust_override_applied"] = True
            v["trust_override_note"] = (
                "Owner has verified this symbol as split-clean; "
                "raw alpha exposed despite trust_level != verified."
            )
        else:
            v["masked"] = True
            _masked_reason = (
                "suspected_source" if _trust == "suspected"
                else "unverified_source"
            )
            v["masked_reason"] = _masked_reason
            v["alpha_1m"] = None
            v["alpha_3m"] = None
            v["alpha_5m"] = None
            if v.get("reason") == "computed":
                v["reason"] = _masked_reason
        v["diagnostic_calculation_available"] = bool(v.get("calculation_valid"))
        v["display_usable"] = any(
            v.get(k) is not None for k in ("alpha_1m", "alpha_3m", "alpha_5m")
        )
        v["decision_usable"] = bool(v.get("eligible_for_ranking"))
        v["diagnostic_only"] = bool(
            v.get("diagnostic_calculation_available") and not v.get("decision_usable")
        )
        v["usability_semantics"] = {
            "legacy_usable": "calculation payload availability only",
            "display_usable": "at least one trust-approved alpha is exposed",
            "decision_usable": "eligible_for_ranking is true",
        }
        return v

    def _build_vs_gold_block(self, symbol, trend_ai):
        """app79: per-window gold validation (no group null).

        User decision (2026-10-23):
          - Validate 1m/3m/5m INDEPENDENTLY
          - Keep computed_value per window (not null)
          - Record threshold_violated + reason per window
          - eligible_for_ranking per window
          - Gate on verified trust_level (unverified -> not eligible)
          - 90% fixed threshold unchanged (annualized deferred)

        Calculation sources:
          - FIS_GOLD_DATA.json (per_period)
          - trend_ai.periods[*].key_metrics.price
        Optional trust source:
          - FIS_INDEX_COMPARISON_MONTHLY.json (trust evidence only)
        Formula:
          gold_relative_return = (1 + stock_return) / (1 + gold_return) - 1
          where stock_return = alpha + benchmark_return
        """
        import os as _os, json as _json
        THRESHOLD = 0.9  # unchanged
        out = {
            "available": False,
            "symbol": str(symbol),
            # per-window values (numbers where computable, not null)
            "gold_relative_return_1m": None,
            "gold_relative_return_3m": None,
            "gold_relative_return_5m": None,
            # per-window eligibility
            "eligible_for_ranking_1m": False,
            "eligible_for_ranking_3m": False,
            "eligible_for_ranking_5m": False,
            # per-window status + reason
            "status_1m": None,
            "status_3m": None,
            "status_5m": None,
            "reason_1m": None,
            "reason_3m": None,
            "reason_5m": None,
            # per-window diagnostic candidate (always populated)
            "computed_value_1m": None,
            "computed_value_3m": None,
            "computed_value_5m": None,
            "threshold_1m": THRESHOLD,
            "threshold_3m": THRESHOLD,
            "threshold_5m": THRESHOLD,
            # summary (backward compat)
            "status": "unavailable",
            "eligible_for_ranking": False,
            "reason": None,
            "source": "FIS_GOLD_DATA.json + trend_ai prices (panel fallback when trend history is sparse)",
            "trust_evidence_source": "FIS_INDEX_COMPARISON_MONTHLY.json + FIS_SPLIT_ADJUSTMENT_AUDIT.json (trust only)",
            "index_dependency": "trust_evidence_only_not_calculation_input",
            "formula": "(1 + stock_return) / (1 + gold_return) - 1",
            "threshold_policy": "fixed_0.9_per_window (annualized deferred)",
            # app15 (TB-04 + TB-05/06, Phase 2d + 2e)
            "trust_level": None,
            "calculation_valid": False,
            "source_trusted": False,
            # B2b2b (D1=C): display/evidence fields
            "evidence_at_threshold_0.5": None,
            "evidence_at_threshold_0.9": None,
            "displayable_count": 0,
        }
        try:
            # --- Load gold ---
            _gold_per = {}
            for _cand in ("FIS_GOLD_DATA.json",):
                if _os.path.isfile(_cand):
                    with open(_cand, "r", encoding="utf-8") as _f:
                        _gd = _json.load(_f)
                    if isinstance(_gd, dict):
                        _gold_per = _gd.get("per_period", {}) or {}
                    break
            if not _gold_per:
                out["reason"] = "gold_data_not_found"
                return out
            # --- Load index as OPTIONAL trust evidence only ---
            # Gold relative returns are computed independently from the
            # stock's own trend_ai prices and the symbol-independent gold
            # series. Index coverage must never gate this calculation.
            _idx = None
            _idx_path = "FIS_INDEX_COMPARISON_MONTHLY.json"
            if _os.path.isfile(_idx_path):
                try:
                    with open(_idx_path, "r", encoding="utf-8") as _f:
                        _idx = _json.load(_f)
                except Exception:
                    _idx = None
            _idx_map = {
                str(_rr.get("symbol", "")).strip().upper(): _rr
                for _rr in ((_idx or {}).get("results") or [])
                if isinstance(_rr, dict)
            }
            _r = _idx_map.get(str(symbol).strip().upper())
            out["index_record_present"] = isinstance(_r, dict)
            out["index_file_present"] = isinstance(_idx, dict)
            # B2b2b: load split audit for per-window D1=C check
            _split_audit_b2b2 = {}
            for _cand_b2b2 in ("FIS_SPLIT_ADJUSTMENT_AUDIT.json",):
                if _os.path.isfile(_cand_b2b2):
                    try:
                        with open(_cand_b2b2, "r", encoding="utf-8") as _f_b2b2:
                            _sa_b2b2 = _json.load(_f_b2b2)
                        for _se_b2b2 in _sa_b2b2.get("per_symbol", []):
                            if isinstance(_se_b2b2, dict):
                                _ssym_b2b2 = str(_se_b2b2.get("symbol", "")).upper()
                                if _ssym_b2b2:
                                    _split_audit_b2b2[_ssym_b2b2] = _se_b2b2
                    except Exception:
                        _split_audit_b2b2 = {}
                    break
            _price_alignment_b2b2 = {}
            try:
                from comparison_price_alignment import load_price_alignment_map
                _price_alignment_b2b2 = load_price_alignment_map()
            except Exception:
                _price_alignment_b2b2 = {}
            _price_alignment_entry_b2b2 = _price_alignment_b2b2.get(str(symbol).strip().upper()) or {}
            _price_alignment_status_b2b2 = _price_alignment_entry_b2b2.get("status")
            _price_mismatch_periods_b2b2 = set(_price_alignment_entry_b2b2.get("mismatch_periods") or [])
            _price_trend_only_periods_b2b2 = set(_price_alignment_entry_b2b2.get("trend_only_periods") or [])

            def _lv(lbl):
                v = _gold_per.get(lbl)
                if (isinstance(v, (int, float)) and not isinstance(v, bool)
                        and math.isfinite(float(v)) and float(v) > 0):
                    return float(v)
                if isinstance(lbl, str) and lbl.startswith("M"):
                    v2 = _gold_per.get("O" + lbl[1:])
                    return (float(v2) if isinstance(v2, (int, float))
                            and not isinstance(v2, bool)
                            and math.isfinite(float(v2)) and float(v2) > 0
                            else None)
                if isinstance(lbl, str) and lbl.startswith("O"):
                    v2 = _gold_per.get("M" + lbl[1:])
                    return (float(v2) if isinstance(v2, (int, float))
                            and not isinstance(v2, bool)
                            and math.isfinite(float(v2)) and float(v2) > 0
                            else None)
                return None

            # Resolve stock-price history from trend_ai first. If the trend
            # artifact contains fewer than two periods, use canonical panel
            # history, matching the GUI comparison path. Never mix prices
            # from two sources inside one return calculation.
            _dyn_labels30 = []
            try:
                _md30 = (trend_ai or {}).get("metadata") if isinstance(trend_ai, dict) else None
                _tw30 = _md30.get("trend_window_periods") if isinstance(_md30, dict) else None
                if isinstance(_tw30, list):
                    _dyn_labels30 = [str(x).strip().upper() for x in _tw30
                                     if isinstance(x, str) and x.strip()
                                     and len(str(x).strip()) > 1
                                     and str(x).strip().upper().startswith("M")
                                     and str(x).strip()[1:].isdigit()
                                     and 1 <= int(str(x).strip()[1:]) <= 999]
            except Exception:
                _dyn_labels30 = []

            _prices_trend30 = {}
            try:
                for _p30 in ((trend_ai or {}).get("periods") or []):
                    if not isinstance(_p30, dict):
                        continue
                    _lbl30 = str(_p30.get("period", "")).strip().upper()
                    _km30 = _p30.get("key_metrics")
                    if not _lbl30 or not isinstance(_km30, dict):
                        continue
                    _pv30 = _km30.get("price")
                    if (isinstance(_pv30, (int, float)) and not isinstance(_pv30, bool)
                            and math.isfinite(float(_pv30)) and float(_pv30) > 0):
                        _prices_trend30[_lbl30] = float(_pv30)
            except Exception:
                _prices_trend30 = {}

            _panel_prices30 = {}
            _panel_labels30 = []
            try:
                if _os.path.isfile("FIS_PANEL_MONTHLY.json"):
                    with open("FIS_PANEL_MONTHLY.json", "r", encoding="utf-8") as _pf30:
                        _panel30 = _json.load(_pf30)
                    _ord30 = {}
                    for _pr30 in (_panel30.get("panel") or []):
                        if not isinstance(_pr30, dict):
                            continue
                        if str(_pr30.get("symbol", "")).strip().upper() != str(symbol).strip().upper():
                            continue
                        _pl30 = str(_pr30.get("label", "")).strip().upper()
                        _pv30 = _pr30.get("price")
                        if (len(_pl30) > 1 and _pl30.startswith("M") and _pl30[1:].isdigit()
                                and isinstance(_pv30, (int, float)) and not isinstance(_pv30, bool)
                                and math.isfinite(float(_pv30)) and float(_pv30) > 0):
                            _ord30[int(_pl30[1:])] = (_pl30, float(_pv30))
                    _panel_labels30 = [v[0] for _, v in sorted(_ord30.items())]
                    _panel_prices30 = {v[0]: v[1] for v in _ord30.values()}
            except Exception:
                _panel_prices30 = {}
                _panel_labels30 = []

            if len(_dyn_labels30) < 2:
                _dyn_labels30 = _panel_labels30[-5:]
                out["window_source"] = "panel_fallback_due_insufficient_trend_periods"
            else:
                out["window_source"] = "trend_ai_metadata"
            if len(_dyn_labels30) < 2:
                out["window_labels_used"] = list(_dyn_labels30)
                out["reason"] = "insufficient_dynamic_window"
                return out

            if all(lbl in _prices_trend30 for lbl in _dyn_labels30):
                _prices30 = {lbl: _prices_trend30[lbl] for lbl in _dyn_labels30}
                out["stock_price_source"] = "trend_ai.periods.key_metrics.price"
            elif all(lbl in _panel_prices30 for lbl in _dyn_labels30):
                _prices30 = {lbl: _panel_prices30[lbl] for lbl in _dyn_labels30}
                out["stock_price_source"] = "FIS_PANEL_MONTHLY.json"
                out["stock_price_source_fallback"] = "trend_price_coverage_incomplete"
            else:
                _prices30 = dict(_prices_trend30)
                out["stock_price_source"] = "trend_ai_partial"
                out["stock_price_source_warning"] = "selected_window_price_coverage_incomplete"

            _ord_labels30 = [int(_x[1:]) for _x in _dyn_labels30]
            _w_dyn30 = {}
            if len(_dyn_labels30) >= 2 and _ord_labels30[-1] - _ord_labels30[-2] == 1:
                _w_dyn30["1m"] = (_dyn_labels30[-2], _dyn_labels30[-1])
            if (len(_dyn_labels30) >= 4
                    and _ord_labels30[-1] - _ord_labels30[-4] == 3
                    and all(b - a == 1 for a, b in zip(_ord_labels30[-4:-1], _ord_labels30[-3:]))):
                _w_dyn30["3m"] = (_dyn_labels30[-4], _dyn_labels30[-1])
            if (len(_dyn_labels30) >= 5
                    and _ord_labels30[-1] - _ord_labels30[0] == 4
                    and all(b - a == 1 for a, b in zip(_ord_labels30[:-1], _ord_labels30[1:]))):
                _w_dyn30["5m"] = (_dyn_labels30[0], _dyn_labels30[-1])
            out["window_labels_used"] = list(_dyn_labels30)
            out["price_alignment_status"] = _price_alignment_status_b2b2
            out["price_alignment_mismatch_periods"] = sorted(_price_mismatch_periods_b2b2)
            out["price_alignment_trend_only_periods"] = sorted(_price_trend_only_periods_b2b2)

            def _one(wk, ak):
                # app30: returns (stock_return, gold_return, relative_return, status)
                _wl30 = _w_dyn30.get(wk)
                if not _wl30:
                    return (None, None, None, "window_unavailable")
                _frm30, _to30 = _wl30
                _pf30 = _prices30.get(_frm30)
                _pt30 = _prices30.get(_to30)
                _gf30 = _lv(_frm30)
                _gt30 = _lv(_to30)
                if _pf30 is None or _pt30 is None:
                    return (None, None, None, "stock_price_missing")
                if _gf30 is None or _gt30 is None:
                    return (None, None, None, "gold_price_missing")
                try:
                    _rs30 = float(_pt30) / float(_pf30) - 1.0
                    _rg30 = float(_gt30) / float(_gf30) - 1.0
                except Exception:
                    return (None, None, None, "compute_error")
                if abs(1.0 + _rg30) < 1e-12:
                    return (_rs30, _rg30, None, "gold_denominator_zero")
                try:
                    _rr30 = (1.0 + _rs30) / (1.0 + _rg30) - 1.0
                except Exception:
                    return (_rs30, _rg30, None, "relative_compute_error")
                return (round(_rs30, 6), round(_rg30, 6),
                        round(_rr30, 6), "computed")

            _r1 = _one("1m", "alpha_1m")
            _r3 = _one("3m", "alpha_3m")
            _r5 = _one("5m", "alpha_5m")
            g1 = _r1[2]
            g3 = _r3[2]
            g5 = _r5[2]
            for _wk30, _r30 in (("1m", _r1), ("3m", _r3), ("5m", _r5)):
                out["stock_return_" + _wk30] = _r30[0]
                out["gold_return_" + _wk30] = _r30[1]
                out["compute_status_" + _wk30] = _r30[3]
                _wl30b = _w_dyn30.get(_wk30)
                if _wl30b:
                    out["window_start_" + _wk30] = _wl30b[0]
                    out["window_end_" + _wk30] = _wl30b[1]
                    out["gold_level_start_" + _wk30] = _lv(_wl30b[0])
                    out["gold_level_end_" + _wk30] = _lv(_wl30b[1])
                    out["stock_level_start_" + _wk30] = _prices30.get(_wl30b[0])
                    out["stock_level_end_" + _wk30] = _prices30.get(_wl30b[1])
            out["available"] = True
            out["window_semantics"] = "dynamic_last5_of_symbol"

            # Trust combines optional index status with independent split
            # audit evidence. A verified audit can validate symbols omitted
            # from the index file solely because they have fewer than 5 periods.
            _sp_e_b2b2 = _split_audit_b2b2.get(str(symbol).strip().upper()) or {}
            _sp_status_b2b2 = _sp_e_b2b2.get("status")
            _as = None
            if isinstance(_r, dict):
                _trust_v2 = _r.get("trust_status")
                _trust_map = {"VERIFIED": "verified", "REVIEW_REQUIRED": "unverified",
                              "SUSPECTED": "suspected", "INVALID": "suspected"}
                _as = _trust_map.get(_trust_v2)
                if _as is None:
                    _as = _r.get("alpha_status_overall") or _r.get("alpha_status")
            if _sp_status_b2b2 == "SUSPECTED":
                _as = "suspected"
            elif _sp_status_b2b2 == "VERIFIED" and not isinstance(_r, dict):
                _as = "verified"
            _selected_labels_b2b2 = set(_dyn_labels30)
            _selected_has_unmatched_b2b2 = bool(
                _selected_labels_b2b2.intersection(_price_trend_only_periods_b2b2))
            _alignment_unverifiable_b2b2 = (
                _price_alignment_status_b2b2 in ("MISMATCH", "PARTIAL", "AMBIGUOUS")
                or _selected_has_unmatched_b2b2
                or (_price_alignment_status_b2b2 == "NO_OVERLAP"
                    and out.get("stock_price_source") != "FIS_PANEL_MONTHLY.json"))
            if _alignment_unverifiable_b2b2 and _as != "suspected":
                _as = "unverified"
            if _as not in ("verified", "suspected", "unverified"):
                _as = "unverified"
            out["trust_level"] = _as
            out["split_audit_status"] = _sp_status_b2b2
            out["trust_reason"] = (
                "trend_panel_price_mismatch" if _price_alignment_status_b2b2 in ("MISMATCH", "PARTIAL") else
                "trend_panel_price_alignment_ambiguous" if _price_alignment_status_b2b2 == "AMBIGUOUS" else
                ((_r.get("trust_reason") or _r.get("warning_overall") or _r.get("warning"))
                 if isinstance(_r, dict) else
                 ("split_audit_verified_index_record_absent" if _sp_status_b2b2 == "VERIFIED"
                  else "index_symbol_record_missing")))
            out["index_trust_status"] = _r.get("trust_status") if isinstance(_r, dict) else None
            out["calculation_valid"] = any(
                isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(float(v)) for v in (g1, g3, g5))
            out["source_trusted"] = (_as == "verified")

            def _window_split_clean_b2b2(wk):
                _wd = _w_dyn30.get(wk)
                if not _wd:
                    return False
                try:
                    _lo = int(_wd[0][1:]); _hi = int(_wd[1][1:])
                    _bad_labels = _price_mismatch_periods_b2b2 | _price_trend_only_periods_b2b2
                    if any(label.startswith("M") and label[1:].isdigit()
                           and _lo <= int(label[1:]) <= _hi for label in _bad_labels):
                        return False
                except Exception:
                    return False
                if _sp_status_b2b2 == "VERIFIED":
                    return True
                if _sp_status_b2b2 != "SUSPECTED":
                    return False
                try:
                    from gold_validation import _transitions_in_window
                    _rel = _transitions_in_window(
                        _sp_e_b2b2.get("transitions") or [],
                        {"from": _wd[0], "to": _wd[1]},
                    )
                    if not _rel:
                        return False
                    return not any(
                        isinstance(t, dict) and t.get("flag") in ("SUSPECT", "EXTREME")
                        for t in _rel
                    )
                except Exception:
                    return False

            def _classify_window(wk, val):
                """Return (status, reason, eligible, displayable) per window."""
                if val is None:
                    return ("unavailable", "no_gold_return_computable", False, False)
                _window_clean = _window_split_clean_b2b2(wk)
                if _as == "suspected" and not _window_clean:
                    return ("suspected", "SUSPECTED_PRICE_JUMP", False, False)
                if abs(float(val)) > THRESHOLD:
                    return ("pending_validation", "extreme_relative_return", False, False)
                if _as == "verified":
                    return ("computed", "computed", True, True)
                if _window_clean:
                    return ("computed_with_caveat", "clean_window_unverified_symbol", False, True)
                if _as == "suspected":
                    return ("suspected", "SUSPECTED_PRICE_JUMP", False, False)
                if _price_alignment_status_b2b2 in ("MISMATCH", "PARTIAL", "AMBIGUOUS"):
                    return ("pending_validation", "trend_panel_price_mismatch", False, False)
                return ("pending_validation", "split_audit_missing_or_inconclusive", False, False)

            for wk, val in (("1m", g1), ("3m", g3), ("5m", g5)):
                st, rs, el, disp = _classify_window(wk, val)
                out["status_" + wk] = st
                out["reason_" + wk] = rs
                out["eligible_for_ranking_" + wk] = el
                out["computed_value_" + wk] = val
                out["displayable_" + wk] = disp
                out["window_split_clean_" + wk] = (
                    st in ("computed", "computed_with_caveat"))
                if el:
                    out["gold_relative_return_" + wk] = val
                else:
                    out["gold_relative_return_" + wk] = None
                if disp and val is not None:
                    out["displayable_gold_relative_return_" + wk] = val
                else:
                    out["displayable_gold_relative_return_" + wk] = None

            # Summary block (backward compat) + B2b2b (D1=C) updates
            eligible_count = sum(1 for wk in ("1m", "3m", "5m")
                                  if out["eligible_for_ranking_" + wk])
            _disp_count_b2b2 = sum(1 for wk in ("1m", "3m", "5m")
                                   if out.get("displayable_" + wk, False))
            out["displayable_count"] = _disp_count_b2b2
            # B2b2b: evidence flags for unverified (D-05 context)
            if _as == "unverified":
                out["evidence_at_threshold_0.5"] = True
                out["evidence_at_threshold_0.9"] = False

            if eligible_count == 3:
                out["status"] = "computed"
                out["eligible_for_ranking"] = True
                out["reason"] = "computed_all"
            elif eligible_count > 0:
                out["status"] = "partial"
                out["eligible_for_ranking"] = False
                out["reason"] = "partial_windows_eligible"
            elif _disp_count_b2b2 > 0:
                out["status"] = "unverified_with_split_evidence"
                out["reason"] = "some_windows_split_clean_but_symbol_not_fully_verified"
                out["eligible_for_ranking"] = False
            elif _as == "suspected":
                out["status"] = "suspected"
                out["reason"] = "SUSPECTED_PRICE_JUMP"
                out["eligible_for_ranking"] = False
            elif any(isinstance(v, (int, float)) and abs(v) > THRESHOLD
                     for v in (g1, g3, g5)):
                out["status"] = "pending_validation"
                out["reason"] = "extreme_relative_return"
                out["eligible_for_ranking"] = False
            else:
                out["status"] = "pending_validation"
                out["reason"] = "split_audit_missing_or_inconclusive"
                out["eligible_for_ranking"] = False
            # P2-2: trust override (owner-approved)
            if _trust_override_check(str(symbol)):
                _any_override = False
                for _wk_ov in ("1m", "3m", "5m"):
                    _cv_ov = out.get("computed_value_" + _wk_ov)
                    if isinstance(_cv_ov, (int, float)) and not isinstance(_cv_ov, bool):
                        out["gold_relative_return_" + _wk_ov] = _cv_ov
                        out["displayable_" + _wk_ov] = True
                        out["trust_override_" + _wk_ov] = True
                        _any_override = True
                if _any_override:
                    out["trust_override_applied"] = True
                    out["trust_override_note"] = (
                        "Owner has verified this symbol as split-clean; "
                        "computed values exposed despite trust_level != verified."
                    )
            return out
        except Exception as e:
            out["reason"] = "exception:" + type(e).__name__
            return out

    def _build_temporal_integrity(self, trend_ai):
        """app43: propagate temporal_integrity from trend_ai (app40).

        After app40, trend_ai carries a top-level `temporal_integrity`
        block with:
            trust_level, alpha_status, warning,
            temporal_comparison_valid, temporal_comparison_scope,
            reason, source

        This method passes that block through unchanged, adding
        `available: True` for consistency. If the block is missing
        (trend_ai generated before app40), returns:
            {available: False, reason: 'not_in_trend_ai'}
        """
        if not isinstance(trend_ai, dict):
            return {"available": False, "reason": "no_trend_ai"}
        _ti = trend_ai.get("temporal_integrity")
        if isinstance(_ti, dict):
            _out = dict(_ti)
            _out.setdefault("available", True)
            return _out
        return {
            "available": False,
            "reason": "not_in_trend_ai (generated before app40)",
        }

    def _build_analysis_windows_projection(self, trend_ai):
        """Stage D (app42): project trend_ai.analysis_windows."""
        if not isinstance(trend_ai, dict):
            return {"status": "absent", "reason": "no_trend_ai"}
        aw = trend_ai.get("analysis_windows")
        if not isinstance(aw, dict) or not aw:
            return {"status": "absent",
                    "reason": "trend_ai_missing_analysis_windows (pre-app42)"}
        out = {
            "primary": aw.get("primary"),
            "extended": aw.get("extended"),
            "primary_semantics": aw.get("primary_semantics"),
            "extended_semantics": aw.get("extended_semantics"),
        }
        _hist = trend_ai.get("history")
        if isinstance(_hist, dict):
            out["stored_period_count"] = _hist.get("stored_period_count")
            out["primary_window"] = _hist.get("primary_window")
            out["extended_window"] = _hist.get("extended_window")
        return out

    def _build_comparability_warnings(self, trend_ai, comparison_session):
        """Warnings limiting comparability across periods.

        Detects:
          - universe change (rank_universe differs across periods)
          - missing data (fields null in some periods)
        Evidence: PROVEN (detection), classification by impact.
        """
        warnings = []
        periods = self._get_periods(trend_ai)

        # --- universe change ---
        universes = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            md = p.get("metadata") or {}
            u = md.get("rank_universe") if isinstance(md, dict) else None
            if u is None:
                pc = p.get("peer_context") or p.get("peer_diagnostic")
                if isinstance(pc, dict):
                    u = pc.get("universe_size")
            if isinstance(u, int) and not isinstance(u, bool):
                universes.append((p.get("period"), u))
        if len(universes) >= 2:
            first_u = universes[0][1]
            last_u = universes[-1][1]
            if first_u != last_u:
                warnings.append({
                    "type": "universe_change",
                    "detail": ("rank universe changed from "
                               + str(first_u) + " to " + str(last_u)),
                    "impact": "major",
                    "at_period": universes[-1][0],
                    "from_period": universes[0][0],
                    "to_period": universes[-1][0],
                })

        # --- missing data: operating_cash_to_revenue ---
        missing_periods = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            dm = p.get("derived_metrics") or {}
            v = dm.get("operating_cash_to_revenue") if isinstance(dm, dict) else None
            if v is None:
                idata = p.get("input_data") or {}
                ocr = idata.get("operating_cash_to_revenue") if isinstance(idata, dict) else None
                if ocr is None:
                    missing_periods.append(p.get("period"))
        if missing_periods and len(missing_periods) < len(periods):
            warnings.append({
                "type": "missing_data",
                "detail": ("operating_cash_to_revenue null in "
                           + ", ".join(str(x) for x in missing_periods)),
                "impact": "minor",
                "at_period": missing_periods[0],
                "from_period": missing_periods[0],
                "to_period": missing_periods[-1],
            })

        # --- comparison_session: consume all 10 axes (A-09) ---
        # Each restricted axis maps to a warning whose 'type' is the
        # axis name itself (not the generic 'structural_break'). This
        # preserves the specific reason for the AI consumer.
        #
        # app38 (DEFECT-3): propagate vs_index warnings into
        # comparability_warnings so downstream AI consumers see them.
        _vs = None
        if isinstance(trend_ai, dict):
            _vs = trend_ai.get("vs_index")
        if isinstance(_vs, dict):
            _vs_reason = _vs.get("reason")
            _vs_available = _vs.get("available", False)
            # app8-fix: only emit 'unavailable' when truly unavailable.
            # When available=true but reason='all_alphas_suspected',
            # the vs_index_warning (SUSPECTED_PRICE_JUMP) already
            # captures the caveat; no additional warning needed.
            if _vs_reason and _vs_reason not in ("computed", None) \
                    and not _vs_available:
                warnings.append({
                    "type": "vs_index_unavailable",
                    "detail": "vs_index reason: " + str(_vs_reason),
                    "impact": "minor",
                    "at_period": None,
                    "from_period": None,
                    "to_period": None,
                })
            _vs_warning = _vs.get("warning")
            if isinstance(_vs_warning, str) and _vs_warning.strip():
                warnings.append({
                    "type": "vs_index_warning",
                    "detail": _vs_warning.strip(),
                    "impact": "minor",
                    "at_period": None,
                    "from_period": None,
                    "to_period": None,
                })
            _vs_meta_warning = _vs.get("metadata_warning")
            if isinstance(_vs_meta_warning, str) and _vs_meta_warning.strip():
                warnings.append({
                    "type": "vs_index_metadata_warning",
                    "detail": _vs_meta_warning.strip(),
                    "impact": "minor",
                    "at_period": None,
                    "from_period": None,
                    "to_period": None,
                })
            _vs_val = _vs.get("validation")
            if isinstance(_vs_val, dict):
                for _vw in (_vs_val.get("warnings") or []):
                    if isinstance(_vw, str) and _vw.strip():
                        warnings.append({
                            "type": "vs_index_validation_warning",
                            "detail": _vw.strip(),
                            "impact": "minor",
                            "at_period": None,
                            "from_period": None,
                            "to_period": None,
                        })
        if isinstance(comparison_session, dict):
            axes = comparison_session.get("axes") or {}
            if isinstance(axes, dict):
                _critical = set()
                try:
                    from comparison_session import CRITICAL_AXES
                    _critical = set(CRITICAL_AXES)
                except Exception:
                    _critical = set()
                for axis_name, entry in axes.items():
                    if not isinstance(entry, dict):
                        continue
                    _status = entry.get("status")
                    if _status == "RESTRICTED":
                        warnings.append({
                            "type": str(axis_name),
                            "detail": ("comparison_session axis "
                                       + str(axis_name) + " is RESTRICTED"),
                            "impact": ("critical"
                                       if axis_name in _critical
                                       else "major"),
                            "at_period": None,
                            "from_period": None,
                            "to_period": None,
                        })

        return {"warnings": warnings}

    @staticmethod
    def _trend_direction_from_delta(delta, threshold=1.0):
        if not isinstance(delta, (int, float)) or isinstance(delta, bool):
            return "unknown"
        if delta > threshold:
            return "up"
        if delta < -threshold:
            return "down"
        return "flat"

    def _build_trend_diagnostics(self, trend_ai):
        """Separate score trajectory from operating/business trend signals.

        These engines observe overlapping but non-identical constructs. A
        disagreement is surfaced, not forcibly normalized or fed into score.
        M3 is never auto-removed; its influence is shown as a sensitivity.
        """
        periods = self._get_periods(trend_ai)
        series = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            value = p.get("final_score_canonical")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                series.append((p.get("period"), float(value)))
        # Use the approved last-five-observation window.
        series = series[-5:]
        score_delta = (series[-1][1] - series[0][1]) if len(series) >= 2 else None
        score_direction = self._trend_direction_from_delta(score_delta)

        inline = trend_ai.get("business_performance_trend") if isinstance(trend_ai, dict) else {}
        v32 = trend_ai.get("business_performance_trend_v32") if isinstance(trend_ai, dict) else {}
        inline = inline if isinstance(inline, dict) else {}
        v32 = v32 if isinstance(v32, dict) else {}
        inline_raw = str(inline.get("direction") or "").strip().lower()
        inline_direction = {
            "improving": "up", "weakening": "down", "neutral": "flat",
            "up": "up", "down": "down", "stable": "flat",
        }.get(inline_raw, "unknown")
        v32_signal = v32.get("trend_signal")
        v32_direction = self._trend_direction_from_delta(v32_signal, threshold=0.05)

        directions = [d for d in (score_direction, inline_direction, v32_direction)
                      if d != "unknown"]
        agreement_count = max((directions.count(d) for d in set(directions)), default=0)
        agreement_status = (
            "ALL_AGREE" if len(directions) == 3 and agreement_count == 3 else
            "PARTIAL_AGREEMENT" if agreement_count >= 2 else
            "DIRECTION_CONFLICT" if len(directions) >= 2 else
            "INSUFFICIENT_SIGNALS"
        )

        by_period = {k: v for k, v in series if isinstance(k, str)}
        m3_sensitivity = {"status": "NOT_ASSESSABLE", "m3_included": True,
                          "m3_exclusion_applied": False}
        if "M3" in by_period and "M4" in by_period and "M7" in by_period:
            d_with = by_period["M7"] - by_period["M3"]
            d_without = by_period["M7"] - by_period["M4"]
            dir_with = self._trend_direction_from_delta(d_with)
            dir_without = self._trend_direction_from_delta(d_without)
            m3_sensitivity = {
                "status": "DIRECTION_SENSITIVE_TO_M3" if dir_with != dir_without else "DIRECTION_STABLE_TO_M3",
                "m3_to_m4_score_delta": round(by_period["M4"] - by_period["M3"], 4),
                "m3_to_m7_score_delta": round(d_with, 4),
                "m4_to_m7_score_delta": round(d_without, 4),
                "direction_with_m3": dir_with,
                "direction_without_m3": dir_without,
                "direction_changed_by_m3": dir_with != dir_without,
                "m3_included": True,
                "m3_exclusion_applied": False,
                "validation_status": "REQUIRES_SOURCE_PERIOD_REVIEW",
                "note": "M3 is retained; this is a sensitivity diagnostic, not an instruction to delete the period.",
            }

        significance = trend_ai.get("trend_significance") if isinstance(trend_ai, dict) else {}
        significance = significance if isinstance(significance, dict) else {}
        temporal_significance = {
            "level": significance.get("level"),
            "period_count": significance.get("period_count"),
            "span_days": significance.get("span_days"),
            "span_days_source": significance.get("span_days_source"),
            "label_based_span_days": significance.get("label_based_span_days"),
            "temporal_source": significance.get("temporal_source"),
            "note": significance.get("note"),
        } if significance else {"status": "NOT_AVAILABLE"}
        return {
            "schema_version": "trend_diagnostics/v1",
            "temporal_significance": temporal_significance,
            "canonical_score_trend": {
                "direction": score_direction,
                "delta_last_five": round(score_delta, 4) if score_delta is not None else None,
                "basis": "final_score_canonical_last_five_observations",
            },
            "operating_trend": {
                "direction": inline_direction,
                "source_direction": inline_raw or None,
                "score": inline.get("score"),
                "authority": inline.get("score_authority", "diagnostic_only"),
            },
            "business_trend_v32": {
                "direction": v32_direction,
                "trend_signal": v32_signal,
                "score": v32.get("score"),
                "authority": v32.get("score_authority", "diagnostic_only"),
            },
            "direction_concordance": {
                "status": agreement_status,
                "signals_compared": len(directions),
                "agreement_count": agreement_count,
                "note": "Different trend engines measure different constructs; disagreement is exposed, not forced away.",
            },
            "m3_base_sensitivity": m3_sensitivity,
            "final_score_bridge": {
                "integration_status": "DIAGNOSTIC_ONLY",
                "final_score_influence": False,
                "candidate_adjustment": None,
                "reason": "Trend inputs overlap growth, profitability, cashflow and momentum already represented in modules; direct addition risks double counting and has no OOS validation.",
            },
        }

    def _build_provenance_projection(self, trend_ai):
        periods = self._get_periods(trend_ai)
        latest = periods[-1] if periods and isinstance(periods[-1], dict) else {}
        meta = trend_ai.get("metadata") if isinstance(trend_ai, dict) else {}
        meta = meta if isinstance(meta, dict) else {}
        runtime = latest.get("runtime_manifest") if isinstance(latest, dict) else {}
        if not isinstance(runtime, dict) or not runtime:
            runtime = latest.get("metadata", {}).get("runtime_manifest", {}) if isinstance(latest.get("metadata"), dict) else {}
        if not isinstance(runtime, dict):
            runtime = {}
        run_id = (latest.get("analysis_run_id") or runtime.get("analysis_run_id")
                  or meta.get("analysis_run_id"))
        return {
            "source_period": latest.get("period") if isinstance(latest, dict) else None,
            "analysis_run_id": run_id,
            "parent_analysis_run_id": runtime.get("parent_analysis_run_id"),
            "calculation_id": runtime.get("calculation_id"),
            "calculation_hash": runtime.get("calculation_hash"),
            "input_hash": runtime.get("input_hash"),
            "trace_id": runtime.get("trace_id"),
            "system_build_id": runtime.get("system_build_id") or meta.get("system_build_id"),
            "config_hash": runtime.get("config_hash") or meta.get("config_hash"),
            "identity_status": (
                "TRACEABLE_PARENT_RUN" if run_id and runtime.get("calculation_hash")
                and runtime.get("calculation_id") and runtime.get("parent_analysis_run_id") else
                "TRACEABLE_LOCAL_ONLY" if run_id and runtime.get("calculation_hash")
                and runtime.get("calculation_id") else "PARTIAL_OR_MISSING"
            ),
            "note": "Identifiers are projected from the latest Trend AI period; they are not fabricated or assumed equal to a separate Mode A run.",
        }

    def _build_current_state(self, trend_ai, comparison_summary):
        """Hybrid projection (per Contract v1.1.0).

        Source map:
          score / stars / recommendation / gate / risk_level /
          risk_score / classification  <- trend_ai.periods[last]
          rank / rank_universe         <- comparison_summary.stocks[sym]
          percentile                   <- derived from rank, universe
        """
        periods = self._get_periods(trend_ai)
        if not periods:
            return {}
        last = periods[-1]
        if not isinstance(last, dict):
            return {}

        hl = last.get("headline") if isinstance(last.get("headline"), dict) else {}
        risk = last.get("risk") if isinstance(last.get("risk"), dict) else {}

        score = last.get("final_score_canonical")
        stars = hl.get("stars")
        recommendation = hl.get("recommendation")
        gate = hl.get("confidence_gate")
        risk_level = risk.get("level")
        risk_score = risk.get("score")
        classification = hl.get("classification")

        # app3: decision_grade is the canonical display projection
        # of (recommendation + stars). Source: headline.decision_grade.
        # null when absent.
        decision_grade = hl.get("decision_grade")
        if not isinstance(decision_grade, str) or not decision_grade.strip():
            decision_grade = None

        symbol = trend_ai.get("symbol")
        if not symbol:
            md = last.get("metadata") if isinstance(last.get("metadata"), dict) else {}
            symbol = md.get("symbol")

        rank = None
        rank_universe = None
        diagnostic_rank = None
        diagnostic_rank_universe = None
        rank_period_key = None
        score_period_key = None
        rank_reason = "comparison_summary_unavailable"
        rank_comparable = False
        common_weight_score = None
        common_weight_rank = None
        common_weight_rank_universe = None
        common_weight_percentile = None
        global_selection_score = None
        global_selection_rank = None
        global_selection_rank_universe = None
        rank_context = None
        if isinstance(comparison_summary, dict) and symbol:
            stocks = comparison_summary.get("stocks")
            if isinstance(stocks, list):
                for s in stocks:
                    if isinstance(s, dict) and s.get("symbol") == symbol:
                        latest = s.get("latest")
                        if isinstance(latest, dict):
                            rank = (latest.get("rank_in_session")
                                    if latest.get("rank_in_session") is not None
                                    else latest.get("rank"))
                            rank_universe = latest.get("rank_universe")
                            diagnostic_rank = latest.get("diagnostic_rank_in_session")
                            diagnostic_rank_universe = latest.get("diagnostic_rank_universe")
                            rank_period_key = latest.get("rank_period_key")
                            score_period_key = latest.get("score_period_key")
                            rank_reason = latest.get("rank_reason")
                            rank_comparable = latest.get("rank_comparable")
                            common_weight_score = latest.get("common_weight_score")
                            common_weight_rank = latest.get("common_weight_rank")
                            common_weight_rank_universe = latest.get("common_weight_rank_universe")
                            common_weight_percentile = latest.get("common_weight_percentile")
                            global_selection_score = latest.get("global_selection_score")
                            global_selection_rank = latest.get("global_selection_rank")
                            global_selection_rank_universe = latest.get("global_selection_rank_universe")
                            rank_context = latest.get("rank_context")
                        break

        percentile = None
        if isinstance(rank, int) and isinstance(rank_universe, int):
            if rank_universe > 1:
                percentile = round(
                    (rank_universe - rank) / (rank_universe - 1), 4
                )
            elif rank_universe == 1:
                percentile = 1.0

        # app7 (Blocking-B): expose score decomposition if available.
        # Priority: headline -> top-level -> score_decomposition.
        _analytical = hl.get("analytical_score") if isinstance(hl, dict) else None
        if _analytical is None:
            _analytical = last.get("analytical_score")
        if _analytical is None:
            _sd = last.get("score_decomposition") or {}
            if isinstance(_sd, dict):
                _analytical = _sd.get("analytical_score")
        _evidence_q = hl.get("evidence_quality") if isinstance(hl, dict) else None
        if _evidence_q is None:
            _evidence_q = last.get("evidence_quality")
        if _evidence_q is None:
            _sd = last.get("score_decomposition") or {}
            if isinstance(_sd, dict):
                _evidence_q = _sd.get("evidence_quality")

        # DBT-053 resolution: compute ASCII companion
        _decision_grade_ascii = (
            _to_ascii(decision_grade) if decision_grade else None
        )
        _decision_grade_stars = _extract_stars_from_grade(
            decision_grade, stars
        )
        # DBT-069: explicit trust level
        _decision_trust_level = _compute_decision_trust_level(
            gate, decision_grade
        )
        # Legacy comparison summaries may carry a rank without the newer
        # gate-filtered/diagnostic split. Never preserve that as official
        # for weak/provisional or blocked decisions; downgrade it explicitly.
        if _decision_trust_level != "full" and rank is not None:
            if diagnostic_rank is None:
                diagnostic_rank = rank
            if diagnostic_rank_universe is None:
                diagnostic_rank_universe = rank_universe
            rank = None
            rank_universe = None
            percentile = None
            rank_comparable = False
            if not rank_reason or rank_reason == "comparison_summary_unavailable":
                rank_reason = "legacy_rank_not_gate_filtered"

        return {
            "score": score,
            "stars": stars,
            "recommendation": recommendation,
            "gate": gate,
            "risk_level": risk_level,
            "risk_score": risk_score,
            "classification": classification,
            "decision_grade": decision_grade,
            "decision_grade_ascii": _decision_grade_ascii,
            "decision_grade_stars": _decision_grade_stars,
            "decision_trust_level": _decision_trust_level,
            # Contract-canonical key is `rank`; retain the historical
            # renderer alias `rank_in_session` for backward compatibility.
            "rank": rank,
            "rank_in_session": rank,
            "rank_universe": rank_universe,
            "diagnostic_rank": diagnostic_rank,
            "diagnostic_rank_universe": diagnostic_rank_universe,
            "rank_period_key": rank_period_key,
            "score_period_key": score_period_key,
            "rank_comparable": bool(rank_comparable),
            "rank_reason": rank_reason,
            "percentile": percentile,
            "common_weight_score": common_weight_score,
            "common_weight_rank": common_weight_rank,
            "common_weight_rank_universe": common_weight_rank_universe,
            "common_weight_percentile": common_weight_percentile,
            "global_selection_score": global_selection_score,
            "global_selection_rank": global_selection_rank,
            "global_selection_rank_universe": global_selection_rank_universe,
            "global_selection_authority": "DIAGNOSTIC_ONLY",
            "rank_context": rank_context,
            "analytical_score": _analytical,
            "evidence_quality": _evidence_q,
        }

    def _build_decision_evolution(self, trend_ai):
        """Projection of recommendation path and driving factors.

        Source: periods[].headline.recommendation +
                periods[].headline.confidence_gate +
                periods[].score_attribution.residual.
        Evidence: PROVEN for path; HEURISTIC for driving factors.
        """
        periods = self._get_periods(trend_ai)
        if not periods:
            return {}

        path = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            hl = p.get("headline") or {}
            rec = hl.get("recommendation") if isinstance(hl, dict) else None
            path.append(rec if rec else "unknown")

        changes = []
        for i in range(1, len(periods)):
            prev = periods[i - 1] if isinstance(periods[i - 1], dict) else {}
            curr = periods[i] if isinstance(periods[i], dict) else {}
            ph = prev.get("headline") or {}
            ch = curr.get("headline") or {}
            pr = ph.get("recommendation") if isinstance(ph, dict) else None
            cr = ch.get("recommendation") if isinstance(ch, dict) else None
            if pr == cr:
                continue
            reasons = []
            ps = prev.get("final_score_canonical")
            cs = curr.get("final_score_canonical")
            if isinstance(ps, (int, float)) and isinstance(cs, (int, float)):
                if cs > ps:
                    reasons.append("score rose")
                elif cs < ps:
                    reasons.append("score dropped")
            pc = ph.get("classification") if isinstance(ph, dict) else None
            cc = ch.get("classification") if isinstance(ch, dict) else None
            if pc != cc and (pc or cc):
                reasons.append("classification shifted from " +
                               str(pc) + " to " + str(cc))
            changes.append({
                "from_period": prev.get("period"),
                "to_period": curr.get("period"),
                "from_recommendation": pr,
                "to_recommendation": cr,
                "reason": "; ".join(reasons) if reasons else "unspecified",
            })

        # Heuristic driving factors
        was_fundamental = False
        for i in range(1, len(periods)):
            a = periods[i - 1] if isinstance(periods[i - 1], dict) else {}
            b = periods[i] if isinstance(periods[i], dict) else {}
            av = a.get("final_score_canonical")
            bv = b.get("final_score_canonical")
            if isinstance(av, (int, float)) and isinstance(bv, (int, float)):
                if abs(bv - av) > 5.0:
                    was_fundamental = True
                    break

        was_policy = False
        for p in periods:
            if not isinstance(p, dict):
                continue
            sa = p.get("score_attribution")
            if isinstance(sa, dict) and sa.get("status") == "computed":
                r = sa.get("residual")
                if isinstance(r, (int, float)) and abs(r) > 1.0:
                    was_policy = True
                    break

        was_gate = False
        for p in periods:
            if not isinstance(p, dict):
                continue
            hl = p.get("headline") or {}
            g = hl.get("confidence_gate") if isinstance(hl, dict) else None
            if isinstance(g, str) and g.lower() != "full":
                was_gate = True
                break

        return {
            "path": path,
            "changes": changes,
            "was_fundamental_change": was_fundamental,
            "was_policy_driven": was_policy,
            "was_gate_driven": was_gate,
            "was_universe_driven": False,
        }

    def _build_evidence_confidence(self, trend_ai, vs_index=None, vs_gold=None):
        """Per-section evidence level; benchmark tags follow live trust state."""
        return {
            "current_state": "PROVEN",
            "score_trajectory": "PROVEN",
            "module_trajectory": "PROVEN",
            "why_score_changed": "PARTIALLY_PROVEN",
            "improvement_signals": "PARTIALLY_PROVEN",
            "weakness_signals": "PARTIALLY_PROVEN",
            "improvement_quality": "HEURISTIC",
            "fundamental_reality_check": "PROVEN",
            "risk_evolution": "PARTIALLY_PROVEN",
            "decision_evolution": "PROVEN",
            "comparability_warnings": "PROVEN",
            "vs_index": self._comparison_evidence_level(vs_index, "index"),
            "vs_gold": self._comparison_evidence_level(vs_gold, "gold"),
            "final_diagnosis": "HEURISTIC",
            "evidence_confidence": "CONTRACT",
        }

    def _build_final_diagnosis(self, trend_ai, derived_metrics):
        """Synthesized state classification + explanation (HEURISTIC).

        state_classification is derived from:
          - score trajectory (direction, reversal)
          - recent trajectory
          - fundamental_reality_check outputs
        Thresholds in _diagnosis_cfg (config-driven, with defaults).
        Evidence: HEURISTIC.
        """
        cfg = self._diagnosis_cfg()
        periods = self._get_periods(trend_ai)
        if len(periods) < 2:
            return {}

        scores = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            s = p.get("final_score_canonical")
            if isinstance(s, (int, float)):
                scores.append(float(s))

        if len(scores) < 2:
            return {}

        first_s, last_s = scores[0], scores[-1]
        delta_total = last_s - first_s

        peak_val = max(scores)
        peak_idx = scores.index(peak_val)
        trough_val = min(scores)
        trough_idx = scores.index(trough_val)

        # recent trend
        recent_n = cfg["recent_window"]
        recent = scores[-recent_n:] if len(scores) >= recent_n else scores
        recent_delta = recent[-1] - recent[0]

        # compute fundamental support (reuse helper)
        real_keys = ("real_roa", "real_revenue_growth_9m",
                     "real_revenue_growth_3m", "roe_real")
        chronic = 0
        for rk in real_keys:
            series = []
            for p in periods:
                if not isinstance(p, dict):
                    continue
                dm = p.get("derived_metrics") or {}
                v = dm.get(rk) if isinstance(dm, dict) else None
                if isinstance(v, (int, float)):
                    series.append(float(v))
            if series and all(x < 0 for x in series):
                chronic += 1
        fundamental_weak = chronic >= 2

        up_thresh = cfg["score_up_threshold"]
        down_thresh = cfg["score_down_threshold"]
        peak_drop = peak_val - last_s
        trough_rise = last_s - trough_val

        # --- state classification ---
        state = "unknown"
        if (peak_idx < len(scores) - 1
                and peak_drop >= cfg["reversal_min_drop"]
                and delta_total > up_thresh):
            state = "peak_then_deteriorating"
        elif delta_total > up_thresh and fundamental_weak:
            state = "momentum_led_improvement"
        elif delta_total > up_thresh and not fundamental_weak:
            state = "healthy_improvement"
        elif delta_total < down_thresh and last_s >= 50.0:
            state = "strong_but_deteriorating"
        elif delta_total < down_thresh and last_s < 50.0:
            state = "chronic_weak"
        elif (trough_idx < len(scores) - 1
              and trough_rise >= cfg["reversal_min_rise"]):
            state = "recovery"
        elif delta_total < down_thresh and fundamental_weak:
            state = "chronic_weak"
        elif abs(delta_total) <= up_thresh:
            state = "stable_neutral"
        else:
            state = "unknown"

        # --- explanation ---
        parts = []
        parts.append("score moved " + str(round(delta_total, 2))
                     + " from " + str(round(first_s, 2))
                     + " to " + str(round(last_s, 2)))
        if state == "peak_then_deteriorating":
            parts.append("peaked at " + str(round(peak_val, 2))
                         + " in period " + str(periods[peak_idx].get("period")))
        if fundamental_weak:
            parts.append("chronic fundamental weakness observed in real metrics")
        explanation = "; ".join(parts)

        # --- what_is_improving / weakening ---
        MODULES = ("profitability", "growth", "valuation",
                   "financial_health", "momentum")
        p0 = periods[0] if isinstance(periods[0], dict) else {}
        pN = periods[-1] if isinstance(periods[-1], dict) else {}
        ms0 = p0.get("module_scores") or {}
        msN = pN.get("module_scores") or {}

        improving = []
        weakening = []
        for m in MODULES:
            e0 = ms0.get(m) if isinstance(ms0, dict) else None
            eN = msN.get(m) if isinstance(msN, dict) else None
            v0 = e0.get("score") if isinstance(e0, dict) else None
            vN = eN.get("score") if isinstance(eN, dict) else None
            if not (isinstance(v0, (int, float)) and isinstance(vN, (int, float))):
                continue
            d = round(float(vN) - float(v0), 4)
            entry = {
                "field": m,
                "delta": d,
                "from_period": p0.get("period"),
                "to_period": pN.get("period"),
                "note": None,
            }
            if d > 1.0:
                improving.append(entry)
            elif d < -1.0:
                weakening.append(entry)
        improving.sort(key=lambda x: -x["delta"])
        weakening.sort(key=lambda x: x["delta"])

        # --- unresolved ---
        unresolved = []
        if chronic >= 1:
            unresolved.append("chronic_negative_real_metrics")
        for rk in real_keys:
            series = []
            for p in periods:
                if not isinstance(p, dict):
                    continue
                dm = p.get("derived_metrics") or {}
                v = dm.get(rk) if isinstance(dm, dict) else None
                if isinstance(v, (int, float)):
                    series.append(float(v))
            if series and all(x < 0 for x in series):
                unresolved.append(rk + "_chronic_negative")

        # --- flags ---
        broad = "mixed"
        if improving and not weakening:
            broad = "broad"
        elif weakening and not improving:
            broad = "narrow"
        elif len(improving) >= 3 and len(weakening) <= 1:
            broad = "broad"
        elif len(weakening) >= 3 and len(improving) <= 1:
            broad = "narrow"

        persistence = "false"
        if state in ("healthy_improvement", "momentum_led_improvement")                 and recent_delta > 0:
            persistence = "true"

        why = ("overall delta " + str(round(delta_total, 2))
               + "; recent delta " + str(round(recent_delta, 2)))

        return {
            "state_classification": state,
            "state_explanation": explanation,
            "what_is_improving": improving,
            "what_is_weakening": weakening,
            "why_score_moving": why,
            "improvement_broad_or_narrow": broad,
            "improvement_persistent": (persistence == "true"),
            "improvement_fundamentally_supported": not fundamental_weak,
            "unresolved": unresolved,
        }

    def _diagnosis_cfg(self):
        # P1-3 FIX: read thresholds from their canonical config keys.
        # Previously, `reversal_min_drop` and `reversal_min_rise` were
        # looked up under `state_classification`, but DEFAULT_CONFIG
        # defines them under `reversal_detection` as
        # `post_peak_drop_min` / `post_trough_rise_min`. As a result,
        # those config keys were ignored and hard-coded defaults (3.0)
        # were always used.
        defaults = {
            "score_up_threshold": 2.0,
            "score_down_threshold": -2.0,
            "recent_window": 3,
            "reversal_min_drop": 3.0,
            "reversal_min_rise": 3.0,
            "peak_detection_min_distance": 3.0,
        }
        cfg_root = self.config.get("analysis_summary", {}) if isinstance(
            self.config, dict) else {}
        if not isinstance(cfg_root, dict):
            cfg_root = {}
        state_cfg = cfg_root.get("state_classification", {}) or {}
        reversal_cfg = cfg_root.get("reversal_detection", {}) or {}
        if not isinstance(state_cfg, dict):
            state_cfg = {}
        if not isinstance(reversal_cfg, dict):
            reversal_cfg = {}

        merged = dict(defaults)
        for _k in ("score_up_threshold", "score_down_threshold",
                   "recent_window", "peak_detection_min_distance"):
            _v = state_cfg.get(_k)
            if isinstance(_v, (int, float)):
                merged[_k] = _v
        _v = reversal_cfg.get("post_peak_drop_min")
        if isinstance(_v, (int, float)):
            merged["reversal_min_drop"] = _v
        _v = reversal_cfg.get("post_trough_rise_min")
        if isinstance(_v, (int, float)):
            merged["reversal_min_rise"] = _v
        return merged

    def _build_fundamental_reality_check(self, trend_ai):
        """Compare nominal vs real metrics, score vs fundamentals.

        Source: periods[].derived_metrics (real) and
                periods[].key_metrics / periods[].input_data (nominal).
        Evidence: PROVEN for extraction, HEURISTIC for classification.
        """
        periods = self._get_periods(trend_ai)
        if not periods:
            return {}

        metrics_map = {
            "revenue_growth_3m": ("revenue_growth_3m",
                                  "real_revenue_growth_3m"),
            "revenue_growth_9m": ("revenue_growth_9m",
                                  "real_revenue_growth_9m"),
            "roe": ("roe", "roe_real"),
            "roa": ("roa", "real_roa"),
        }

        # P1-4 FIX: use explicit unit knowledge where available.
        # Previously |v| <= 2 -> ratio misclassified small percent
        # values as ratios, and large ratio values as percent. All
        # real_* derived metrics are ALWAYS ratios. Nominal fields
        # follow their field_rules.unit_type.
        _REAL_RATIO_KEYS = frozenset({
            "real_revenue_growth_3m", "real_revenue_growth_9m",
            "roe_real", "real_roa",
        })

        def _resolve_unit_type(key):
            if not key:
                return None
            try:
                from field_rules import get_field_rules
                from core_base import ConfigManager
                _rules = get_field_rules(ConfigManager.get_instance())
                _rule = _rules.get(key)
                if _rule is not None:
                    return getattr(_rule, "unit_type", None)
            except Exception:
                return None
            return None

        def _to_pct(v, key=None):
            if not isinstance(v, (int, float)):
                return None
            try:
                fv = float(v)
            except (TypeError, ValueError):
                return None
            if key in _REAL_RATIO_KEYS:
                return round(fv * 100.0, 2)
            _unit = _resolve_unit_type(key)
            if _unit == "percent":
                return round(fv, 2)
            if _unit in ("ratio", "decimal_ratio"):
                return round(fv * 100.0, 2)
            # Legacy fallback heuristic (kept for safety)
            if abs(fv) <= 2.0:
                return round(fv * 100.0, 2)
            return round(fv, 2)

        def _collect(periods, key):
            out = []
            for p in periods:
                if not isinstance(p, dict):
                    continue
                dm = p.get("derived_metrics") or {}
                km = p.get("key_metrics") or {}
                idata = p.get("input_data") or {}
                v = None
                if isinstance(dm, dict) and key in dm:
                    v = dm.get(key)
                elif isinstance(km, dict) and key in km:
                    v = km.get(key)
                elif isinstance(idata, dict) and key in idata:
                    v = idata.get(key)
                if isinstance(v, (int, float)):
                    out.append((p.get("period"), float(v)))
            return out

        nvr = {}
        for label, (nom_key, real_key) in metrics_map.items():
            nominal_series = _collect(periods, nom_key)
            real_series = _collect(periods, real_key)
            if not nominal_series and not real_series:
                continue
            n_first = nominal_series[0][1] if nominal_series else None
            n_last = nominal_series[-1][1] if nominal_series else None
            r_first = real_series[0][1] if real_series else None
            r_last = real_series[-1][1] if real_series else None

            n_last_pct = _to_pct(n_last, nom_key)
            r_last_pct = _to_pct(r_last, real_key)
            n_first_pct = _to_pct(n_first, nom_key)
            r_first_pct = _to_pct(r_first, real_key)

            dnom = None
            dreal = None
            if n_first_pct is not None and n_last_pct is not None:
                dnom = round(n_last_pct - n_first_pct, 2)
            if r_first_pct is not None and r_last_pct is not None:
                dreal = round(r_last_pct - r_first_pct, 2)

            nvr[label] = {
                "nominal": n_last_pct,
                "real": r_last_pct,
                "delta_nominal": dnom,
                "delta_real": dreal,
                "unit": "percent",
            }

        # chronic_negatives: real metric negative in ALL periods where present
        chronic = []
        for label, (nom_key, real_key) in metrics_map.items():
            series = _collect(periods, real_key)
            if not series:
                continue
            if all(v < 0 for _, v in series):
                chronic.append(real_key)

        # score_trend
        scores = [p.get("final_score_canonical") for p in periods
                  if isinstance(p, dict)
                  and isinstance(p.get("final_score_canonical"), (int, float))]
        if len(scores) >= 2:
            d = scores[-1] - scores[0]
            if d > 1.0:
                score_trend = "up"
            elif d < -1.0:
                score_trend = "down"
            else:
                score_trend = "flat"
        else:
            score_trend = "flat"

        # fundamental_trend
        # P1-1 FIX: aggregate over ALL real metrics, not just the last
        # loop variable. Previously `real_series` leaked from the first
        # loop's last iteration (always `roa`), so fundamental_trend
        # could be forced to "improving" based only on ROA while ROE
        # and revenue growth were declining.
        if chronic:
            fundamental_trend = "chronic_weak"
        else:
            _real_deltas = []
            for _lbl, _data in nvr.items():
                _dr = _data.get("delta_real")
                if isinstance(_dr, (int, float)):
                    _real_deltas.append(_dr)
            if _real_deltas:
                _pos = sum(1 for _d in _real_deltas if _d > 0)
                _neg = sum(1 for _d in _real_deltas if _d < 0)
                if _pos == len(_real_deltas):
                    fundamental_trend = "improving"
                elif _neg == len(_real_deltas):
                    fundamental_trend = "deteriorating"
                elif _pos > 0 and _neg > 0:
                    fundamental_trend = "mixed"
                else:
                    fundamental_trend = "stable"
            elif nvr:
                fundamental_trend = "mixed"
            else:
                fundamental_trend = "unknown"

        # gap
        if score_trend == "up" and fundamental_trend == "chronic_weak":
            gap = "large"
            flag = True
        elif score_trend == "flat" and fundamental_trend == "stable":
            gap = "none"
            flag = False
        elif score_trend == fundamental_trend:
            gap = "small"
            flag = False
        else:
            gap = "moderate"
            flag = False

        return {
            "nominal_vs_real": nvr,
            "score_vs_fundamentals": {
                "score_trend": score_trend,
                "fundamental_trend": fundamental_trend,
                "gap": gap,
                "flag": flag,
            },
            "chronic_negatives": chronic,
        }

    def _build_decision_overrides_projection(self, trend_ai):
        """FIX-3 (F-209/F-60): project decision_overrides from
        limiting_reasons. Purely additive."""
        periods = self._get_periods(trend_ai)
        if not periods:
            return {"available": False, "overrides": []}
        latest = periods[-1]
        if not isinstance(latest, dict):
            return {"available": False, "overrides": []}
        # PATCH23: the canonical structured ledger is stored under
        # periods[].headline.decision_overrides (not at period root).
        hl = latest.get("headline")
        hl = hl if isinstance(hl, dict) else {}
        structured = latest.get("decision_overrides")
        structured_source = "periods[].decision_overrides"
        if not isinstance(structured, list) or not structured:
            structured = hl.get("decision_overrides")
            structured_source = "periods[].headline.decision_overrides"
        if isinstance(structured, list) and structured:
            return {
                "available": True,
                "overrides_count": len(structured),
                "overrides": structured,
                "source": structured_source,
                "authority": "STRUCTURED_SOURCE",
                "note": "Canonical structured override ledger; projection fallback was not used.",
            }
        dc = latest.get("decision_context")
        if not isinstance(dc, dict):
            return {"available": True, "overrides": [],
                    "reason": "no_decision_context",
                    "authority": "NO_STRUCTURED_SOURCE"}
        lr = dc.get("limiting_reasons") or []
        if not isinstance(lr, list):
            return {"available": True, "overrides": []}
        OVERRIDE_KEYWORDS = ("forced_sell", "APP70", "override", "forced_")
        overrides = []
        for item in lr:
            s = str(item)
            if any(kw in s for kw in OVERRIDE_KEYWORDS):
                overrides.append({
                    "source": "limiting_reasons",
                    "raw_text": s,
                    "detected_at_period": latest.get("period"),
                })
        return {
            "available": True,
            "overrides_count": len(overrides),
            "overrides": overrides,
            "source": "decision_context.limiting_reasons",
            "authority": "PROJECTION_ONLY",
            "note": (
                "Fallback projection from limiting_reasons. This is not "
                "equivalent to a canonical structured override ledger."
            ),
        }

    def _build_rank_trajectory_projection(self, trend_ai, comparison_summary=None, symbol=None):
        """Project Trend-AI rank history, falling back to this session's
        period-specific diagnostic ranks when single-symbol Trend AI was
        exported before the comparison universe existed.
        """
        if isinstance(trend_ai, dict):
            _rt = trend_ai.get("rank_trajectory")
            if isinstance(_rt, dict) and _rt and _rt.get("status") not in ("insufficient_data", "UNKNOWN") and _rt.get("n_obs", 0) >= 2:
                _out = dict(_rt)
                _out.setdefault("available", True)
                return _out

        stocks = comparison_summary.get("stocks") if isinstance(comparison_summary, dict) else None
        stock = next((x for x in stocks or [] if isinstance(x, dict) and str(x.get("symbol")) == str(symbol)), None)
        period_map = stock.get("periods") if isinstance(stock, dict) else None
        if not isinstance(period_map, dict):
            return {"available": False, "status": "insufficient_data", "reason": "no_comparison_rank_history"}

        import re as _re_rank_projection
        records = []
        for key, item in period_map.items():
            m = _re_rank_projection.fullmatch(r"M([1-9][0-9]{0,2})", str(key))
            if not m or not isinstance(item, dict):
                continue
            rank = item.get("diagnostic_rank_in_session")
            universe = item.get("diagnostic_rank_universe")
            authority = "DIAGNOSTIC_ONLY"
            if not isinstance(rank, (int, float)) or not isinstance(universe, (int, float)):
                rank = item.get("rank_in_session")
                universe = item.get("rank_universe")
                authority = "OFFICIAL_IF_ELIGIBLE"
            if isinstance(rank, (int, float)) and isinstance(universe, (int, float)) and universe > 0:
                rank = max(1, min(int(universe), int(rank)))
                pct = 1.0 if universe <= 1 else (int(universe) - rank) / (int(universe) - 1)
                records.append((int(m.group(1)), key, round(float(pct), 6), int(universe), authority))
        records.sort(key=lambda x: x[0])
        records = records[-5:]
        if len(records) < 2:
            return {"available": False, "status": "insufficient_data", "n_obs": len(records),
                    "reason": "fewer_than_two_comparable_period_ranks"}
        deltas = [records[i][2] - records[i - 1][2] for i in range(1, len(records))]
        mean_delta = sum(deltas) / len(deltas)
        import math as _math_rank_projection
        score = max(0.0, min(100.0, 50.0 + 50.0 * _math_rank_projection.tanh(mean_delta * 3.0)))
        pattern = "".join("▲" if d > 0.05 else ("▼" if d < -0.05 else "━") for d in deltas)
        return {
            "available": True,
            "status": "computed",
            "source": "comparison_summary.periods.diagnostic_rank_in_session",
            "authority": "DIAGNOSTIC_ONLY",
            "pattern": pattern,
            "score": round(score, 0),
            "n_obs": len(records),
            "periods": [x[1] for x in records],
            "percentiles": [x[2] for x in records],
            "rank_universe_sizes": [x[3] for x in records],
            "deltas": [round(x, 6) for x in deltas],
            "interpretation": "direction_and_consistency" if len(records) >= 4 else "direction_with_hint",
            "universe_churn": None,
            "universe_churn_status": "NOT_COMPUTED_MEMBERSHIP_SETS_UNAVAILABLE",
            "note": "Diagnostic rank trajectory derived from period-specific comparison ranks; it does not affect final_score.",
        }

    def _build_fundamental_change_alerts(self, trend_ai):
        """Project latest-period operational changes without averaging them away."""
        if not isinstance(trend_ai, dict):
            return {"available": False, "recent_change_alerts": [], "jump_candidates": []}
        v32 = trend_ai.get("business_performance_trend_v32")
        v32 = v32 if isinstance(v32, dict) else {}
        alerts = v32.get("recent_change_alerts") if isinstance(v32.get("recent_change_alerts"), list) else []
        jumps = v32.get("jump_candidates") if isinstance(v32.get("jump_candidates"), list) else []
        quality_screened_jumps = v32.get("quality_screened_jump_candidates") if isinstance(v32.get("quality_screened_jump_candidates"), list) else []
        review_jumps = v32.get("review_required_jump_candidates") if isinstance(v32.get("review_required_jump_candidates"), list) else []
        inline = trend_ai.get("business_performance_trend")
        inline = inline if isinstance(inline, dict) else {}
        op = ((inline.get("groups") or {}).get("operational_growth")
              if isinstance(inline.get("groups"), dict) else {})
        return {
            "available": bool(v32),
            "authority": "DIAGNOSTIC_ONLY_NO_SCORE_EFFECT",
            "engine_version": v32.get("engine_version"),
            "temporal_status": v32.get("temporal_status"),
            "temporal_missing_m_ordinals": v32.get("temporal_missing_m_ordinals") or [],
            "recent_change_alerts": alerts,
            "jump_candidates": jumps,
            "quality_screened_jump_candidates": quality_screened_jumps,
            "review_required_jump_candidates": review_jumps,
            "operational_growth_group": op if isinstance(op, dict) else {},
            "note": "Latest-period changes are shown separately from multi-period trend slopes; jump candidates are heuristic diagnostics, not scoring inputs.",
        }

    def _build_comparison_gate_projection(self, comparison_session):
        """F-X26 (2026-11-14): project comparison_gate.

        Pure projection. Does NOT recompute. Reads dict from
        ComparisonSession.check_comparability().

        status: PASS / RESTRICTED / BLOCKED / UNKNOWN
        """
        if not isinstance(comparison_session, dict):
            return {
                "available": False,
                "status": "UNKNOWN",
                "reason": "no_comparison_session",
            }
        _status = comparison_session.get("status", "UNKNOWN")
        _axes = comparison_session.get("axes") or {}
        if not isinstance(_axes, dict):
            _axes = {}
        _restricted = sorted([
            k for k, v in _axes.items()
            if ((isinstance(v, dict) and v.get("status") == "RESTRICTED")
                or (isinstance(v, str) and v.strip().upper() == "RESTRICTED"))
        ])
        _mismatch = sorted([
            k for k, v in _axes.items()
            if ((isinstance(v, dict) and v.get("status") in ("MISMATCH", "BLOCKED"))
                or (isinstance(v, str) and v.strip().upper() in ("MISMATCH", "BLOCKED")))
        ])
        _unknown = sorted([
            k for k, v in _axes.items()
            if (not isinstance(v, (dict, str))
                or (isinstance(v, dict) and v.get("status") == "UNKNOWN")
                or (isinstance(v, str) and v.strip().upper() == "UNKNOWN"))
        ])
        _nonpass = sorted(set(_restricted + _mismatch + _unknown))
        _axes_summary = {}
        for _k, _v in _axes.items():
            if isinstance(_v, dict):
                _axis_status = _v.get("status", "UNKNOWN")
            elif isinstance(_v, str):
                _axis_status = _v
            else:
                _axis_status = "UNKNOWN"
            _axis_status = (str(_axis_status).strip().upper()
                            if _axis_status is not None else "UNKNOWN")
            if _axis_status not in ("PASS", "RESTRICTED", "BLOCKED",
                                    "MISMATCH", "UNKNOWN"):
                _axis_status = "UNKNOWN"
            _axes_summary[_k] = _axis_status
        return {
            "available": True,
            "status": _status,
            "restricted_axes": _restricted,
            "mismatch_axes": _mismatch,
            "unknown_axes": _unknown,
            "nonpass_axes": _nonpass,
            "axes_summary": _axes_summary,
            "axes": _axes_summary,
            "comparison_universe_fingerprint": comparison_session.get("comparison_universe_fingerprint"),
            "symbols_checked": comparison_session.get("symbols_checked"),
            "comparison_symbols": comparison_session.get("comparison_symbols", []),
            "source": "comparison_session.check_comparability",
            "note": (
                "Patch22: PASS requires model axes, M-axis integrity, value integrity and Data Evidence to pass; "
                "RESTRICTED=non-critical axes differ (diagnostic only), BLOCKED="
                "critical schema/data-evidence axis differs or is unverified, "
                "UNKNOWN=no session data."
            ),
        }

    def _build_stage_contributions(self, periods):
        """F-208 ROOT FIX: attribute score delta to pipeline stages.

        Reads score_pipeline from first and last periods. Each stage's
        contribution to final_score at each period:
            base_module  = raw_evidence_score
            policy       = after_policy - base
            missing_data = after_missing - after_policy
            risk         = after_risk - after_missing
            growth_rec   = after_growth_recovery - after_risk
            opp_booster  = after_opportunity_booster - after_growth_rec
            constraint   = after_constraint - after_opportunity_booster (0)
            finalize     = final_score_canonical - after_constraint

        Delta (last - first) per stage. Sum of deltas should equal
        delta_final. This explains the residual from module-only
        attribution in why_score_changed.
        """
        if not isinstance(periods, list) or len(periods) < 2:
            return {"status": "insufficient_periods", "stages": {}}

        def _get_sp(p):
            sp = p.get("score_pipeline") if isinstance(p, dict) else None
            return sp if isinstance(sp, dict) else {}

        sp_first = _get_sp(periods[0])
        sp_last = _get_sp(periods[-1])
        if not sp_first or not sp_last:
            return {
                "status": "unavailable",
                "reason": "score_pipeline_missing",
                "note": "trend_ai periods do not carry score_pipeline",
            }

        def _val(sp, key):
            v = sp.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return float(v)
            return None

        stages = {}

        # base module score
        base_f = _val(sp_first, "raw_evidence_score")
        base_l = _val(sp_last, "raw_evidence_score")
        if base_f is not None and base_l is not None:
            stages["base_module_score"] = {
                "first_contribution": round(base_f, 4),
                "last_contribution": round(base_l, 4),
                "delta": round(base_l - base_f, 4),
                "meaning": "weighted mean of module scores (before policy/risk)",
            }

        # policy
        pol_f = _val(sp_first, "after_policy")
        pol_l = _val(sp_last, "after_policy")
        if pol_f is not None and pol_l is not None and base_f is not None:
            stages["policy"] = {
                "first_contribution": round(pol_f - base_f, 4),
                "last_contribution": round(pol_l - base_l, 4),
                "delta": round((pol_l - base_l) - (pol_f - base_f), 4),
                "meaning": "PolicyEngine modifiers effect",
            }

        # missing_data
        miss_f = _val(sp_first, "after_missing")
        miss_l = _val(sp_last, "after_missing")
        if miss_f is not None and miss_l is not None and pol_f is not None:
            stages["missing_data"] = {
                "first_contribution": round(miss_f - pol_f, 4),
                "last_contribution": round(miss_l - pol_l, 4),
                "delta": round((miss_l - pol_l) - (miss_f - pol_f), 4),
                "meaning": "missing data penalty",
            }

        # risk
        risk_f = _val(sp_first, "after_risk")
        risk_l = _val(sp_last, "after_risk")
        if risk_f is not None and risk_l is not None and miss_f is not None:
            stages["risk"] = {
                "first_contribution": round(risk_f - miss_f, 4),
                "last_contribution": round(risk_l - miss_l, 4),
                "delta": round((risk_l - miss_l) - (risk_f - miss_f), 4),
                "meaning": "RiskEngine penalty",
            }

        # growth_recovery
        gr_f = _val(sp_first, "after_growth_recovery")
        gr_l = _val(sp_last, "after_growth_recovery")
        if gr_f is not None and gr_l is not None and risk_f is not None:
            stages["growth_recovery"] = {
                "first_contribution": round(gr_f - risk_f, 4),
                "last_contribution": round(gr_l - risk_l, 4),
                "delta": round((gr_l - risk_l) - (gr_f - risk_f), 4),
                "meaning": "growth recovery bonus",
            }

        # opportunity_booster
        opp_f = _val(sp_first, "after_opportunity_booster")
        opp_l = _val(sp_last, "after_opportunity_booster")
        if opp_f is not None and opp_l is not None and gr_f is not None:
            stages["opportunity_booster"] = {
                "first_contribution": round(opp_f - gr_f, 4),
                "last_contribution": round(opp_l - gr_l, 4),
                "delta": round((opp_l - gr_l) - (opp_f - gr_f), 4),
                "meaning": "opportunity booster bonus",
            }

        # constraint (stars-only; should be 0)
        cons_f = _val(sp_first, "after_constraint")
        cons_l = _val(sp_last, "after_constraint")
        if cons_f is not None and cons_l is not None and opp_f is not None:
            stages["constraint"] = {
                "first_contribution": round(cons_f - opp_f, 4),
                "last_contribution": round(cons_l - opp_l, 4),
                "delta": round((cons_l - opp_l) - (cons_f - opp_f), 4),
                "meaning": "constraint (stars only, delta should be 0)",
            }

        # finalize (rounding + canonical gate)
        fin_f = _val(sp_first, "final_score_canonical")
        fin_l = _val(sp_last, "final_score_canonical")
        if fin_f is not None and fin_l is not None and cons_f is not None:
            stages["finalize"] = {
                "first_contribution": round(fin_f - cons_f, 4),
                "last_contribution": round(fin_l - cons_l, 4),
                "delta": round((fin_l - cons_l) - (fin_f - cons_f), 4),
                "meaning": "rounding + canonical gate",
            }

        # sum check
        total_delta = None
        if fin_f is not None and fin_l is not None:
            total_delta = round(fin_l - fin_f, 4)
        sum_deltas = round(
            sum(s.get("delta", 0) or 0 for s in stages.values()), 4
        )
        gap = None
        passed = None
        if total_delta is not None:
            gap = round(total_delta - sum_deltas, 4)
            passed = abs(gap) < 0.01

        return {
            "status": "computed",
            "stages": stages,
            "sum_of_stage_deltas": sum_deltas,
            "delta_final": total_delta,
            "reconstruction_gap": gap,
            "reconstruction_passed": passed,
            "note": (
                "F-208: explains score delta via pipeline stages. "
                "Sum of stage deltas equals delta_final when "
                "reconstruction_passed=True. Non-zero stages: "
                "policy, risk, growth_recovery, opportunity_booster, "
                "missing_data, finalize."
            ),
        }

    @staticmethod
    def _inverse_logit(p):
        """Inverse sigmoid: given p in (0,1), find x such that sigmoid(x)=p."""
        import math as _m
        if p is None or p <= 0 or p >= 1:
            return None
        try:
            return _m.log(p / (1.0 - p))
        except (ValueError, ZeroDivisionError):
            return None

    @staticmethod
    def _inverse_signed_log1p(y):
        """Inverse of signed_log1p: given y = sign(x)*log1p(|x|), find x."""
        import math as _m
        if y is None:
            return None
        try:
            sign = 1.0 if y > 0 else (-1.0 if y < 0 else 0.0)
            return sign * (_m.exp(abs(y)) - 1.0)
        except (OverflowError, ValueError):
            return None

    def _build_momentum_decomposition(self, trend_ai):
        """roadmap-v1.3.0: D5 decomposition of momentum score.

        Splits momentum into short/medium/long tiers and flags
        divergence WITHOUT changing the underlying score.
        """
        periods = self._get_periods(trend_ai)
        if not periods:
            return {"available": False, "reason": "no_periods"}
        last = periods[-1]
        if not isinstance(last, dict):
            return {"available": False, "reason": "no_last_period"}
        ms = last.get("module_scores") or {}
        mom = ms.get("momentum") if isinstance(ms, dict) else None
        drivers = (mom.get("drivers") if isinstance(mom, dict) else None) or []
        drv_map = {}
        for d in drivers:
            if isinstance(d, dict) and d.get("id"):
                v = d.get("impact")
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    drv_map[d["id"]] = float(v)
        if not drv_map:
            return {"available": False, "reason": "no_drivers"}

        WEIGHTS = {"momentum_1m": 0.10, "momentum_3m": 0.20,
                   "momentum_6m": 0.30, "momentum_12m": 0.40}

        def _tier(horizons):
            num = den = 0.0
            for h in horizons:
                if h in drv_map:
                    num += drv_map[h]
                    den += WEIGHTS[h]
            if den <= 0:
                return None
            return round(50.0 + num / den, 2)

        short = _tier(["momentum_1m"])
        medium = _tier(["momentum_3m"])
        long_ = _tier(["momentum_6m", "momentum_12m"])
        total_impact = sum(drv_map.values())
        raw_pre = round(50.0 + total_impact, 2) if drv_map else None

        div_flag = None
        if short is not None and long_ is not None:
            if short < 40 and long_ > 60:
                div_flag = "SHORT_TERM_WEAK_LONG_TERM_STRONG"
            elif short > 60 and long_ < 40:
                div_flag = "SHORT_TERM_STRONG_LONG_TERM_WEAK"
            elif short < 40 and long_ < 40:
                div_flag = "ALL_WEAK"
            elif short > 60 and long_ > 60:
                div_flag = "ALL_STRONG"
            else:
                div_flag = "MIXED"

        return {
            "available": True,
            "period": last.get("period"),
            "short_term_score": short,
            "medium_term_score": medium,
            "long_term_score": long_,
            "divergence_flag": div_flag,
            "raw_score_pre_coverage": raw_pre,
            "blended_score": (mom.get("score")
                              if isinstance(mom, dict) else None),
            "coverage": (mom.get("coverage")
                         if isinstance(mom, dict) else None),
            "horizon_impacts": dict(drv_map),
            "note": ("D5: short=1m, medium=3m, long=6m+12m. "
                     "raw_score_pre_coverage = 50 + sum(impacts). "
                     "blended_score = post-coverage momentum.score. "
                     "divergence_flag from short vs long comparison."),
        }


    def _build_key_metrics_trust_check(self, trend_ai):
        """F-X2 (upgraded 3a): backward-engineer nominal value from drivers."""
        import math as _m
        periods = self._get_periods(trend_ai)
        if not periods:
            return {"available": False, "reason": "no_periods"}
        MOMENTUM_WEIGHTS = {
            "momentum_1m": 0.10,
            "momentum_3m": 0.20,
            "momentum_6m": 0.30,
            "momentum_12m": 0.40,
        }
        # app40 (Stage 6, F-X8): steep values corrected from clean-data fit.
        # Fitted from FIS_MOMENTUM_STEEP_REFIT.json (app39b):
        #   1m: 81/112 clean, RMSE=0.051
        #   3m: 31/112 clean, RMSE=0.003
        #   6m: 21/109 clean, RMSE=0.003
        #   12m: 40/109 clean, RMSE=0.003
        # Linear pattern: 5.0 - horizon_idx (5,4,3,2)
        # Weights (0.10/0.20/0.30/0.40) CONFIRMED correct - NOT changed.
        MOMENTUM_STEEP = {
            "momentum_1m": 5.0,
            "momentum_3m": 4.0,
            "momentum_6m": 3.0,
            "momentum_12m": 2.0,
        }
        # app40 (Stage 5 follow-up): ANNUAL_INFL from runtime_manifest.
        # Fallback 0.88 keeps backward-compat for pre-manifest files.
        _manifest = (
            (trend_ai.get("metadata") or {}).get("runtime_manifest") or {}
        ) if isinstance(trend_ai, dict) else {}
        _m_infl = _manifest.get("annual_inflation") if isinstance(_manifest, dict) else None
        if isinstance(_m_infl, (int, float)) and not isinstance(_m_infl, bool):
            ANNUAL_INFL = float(_m_infl)
            _INFL_SOURCE = "runtime_manifest"
        else:
            ANNUAL_INFL = 0.88
            _INFL_SOURCE = "fallback_0.88"
        M_INFL = (1.0 + ANNUAL_INFL) ** (1.0 / 12.0) - 1.0
        INFL_MAP = {
            "momentum_1m": M_INFL,
            "momentum_3m": (1.0 + M_INFL) ** 3 - 1.0,
            "momentum_6m": (1.0 + M_INFL) ** 6 - 1.0,
            "momentum_12m": (1.0 + M_INFL) ** 12 - 1.0,
        }
        issues = []
        per_period = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            pname = p.get("period")
            km = p.get("key_metrics") or {}
            ms = p.get("module_scores") or {}
            mom_entry = ms.get("momentum") if isinstance(ms, dict) else None
            drivers = (mom_entry.get("drivers")
                       if isinstance(mom_entry, dict) else None)
            if not isinstance(drivers, list):
                continue
            drv_map = {}
            for d in drivers:
                if isinstance(d, dict):
                    did = d.get("id")
                    if did:
                        drv_map[did] = d.get("impact")
            for horizon in ("momentum_1m", "momentum_3m",
                            "momentum_6m", "momentum_12m"):
                km_val = km.get(horizon)
                impact = drv_map.get(horizon)
                if not (isinstance(km_val, (int, float))
                        and isinstance(impact, (int, float))):
                    continue
                w = MOMENTUM_WEIGHTS.get(horizon)
                steep = MOMENTUM_STEEP.get(horizon)
                infl = INFL_MAP.get(horizon)
                if not all([w, steep, infl is not None]):
                    continue
                implied_score = 50.0 + impact / w
                if implied_score <= 0.0 or implied_score >= 100.0:
                    per_period.append({
                        "period": pname, "horizon": horizon,
                        "key_metrics_reported_pct": km_val,
                        "drivers_impact": impact,
                        "status": "implied_score_saturated",
                        "implied_component_score": round(implied_score, 2),
                    })
                    continue
                p_sig = implied_score / 100.0
                implied_sig_in = _m.log(p_sig / (1.0 - p_sig))
                implied_trans = implied_sig_in / steep
                sign = 1.0 if implied_trans > 0 else (-1.0 if implied_trans < 0 else 0.0)
                implied_real = sign * (_m.exp(abs(implied_trans)) - 1.0)
                implied_nominal_ratio = (1.0 + implied_real) * (1.0 + infl) - 1.0
                implied_nominal_pct = implied_nominal_ratio * 100.0
                km_pct = float(km_val)
                div = None
                if abs(km_pct) > 1e-6:
                    div = (implied_nominal_pct - km_pct) / abs(km_pct)
                flag = "DIVERGENCE_GT_10PCT" if (div is not None and abs(div) > 0.10) else None
                entry = {
                    "period": pname,
                    "horizon": horizon,
                    "key_metrics_reported_pct": km_pct,
                    "drivers_impact": round(impact, 4),
                    "implied_component_score": round(implied_score, 2),
                    "implied_sigmoid_input": round(implied_sig_in, 4),
                    "implied_transformed_input": round(implied_trans, 4),
                    "implied_real_return_pct": round(implied_real * 100.0, 2),
                    "implied_nominal_return_pct": round(implied_nominal_pct, 2),
                    "inflation_used_pct": round(infl * 100.0, 4),
                    "divergence_pct": (round(div * 100.0, 2) if div is not None else None),
                    "flag": flag,
                    "status": "computed",
                }
                per_period.append(entry)
                if flag:
                    issues.append(entry)
        _blocked_horizons = sorted({
            str(item.get("horizon")) for item in issues
            if isinstance(item, dict) and item.get("horizon")
        })
        _blocked_periods = sorted({
            str(item.get("period")) for item in issues
            if isinstance(item, dict) and item.get("period")
        })
        return {
            "available": True,
            "method": "backward_engineering_from_drivers",
            "note": (
                "F-X2 (upgraded 3a): each 'implied_nominal_return_pct' is "
                "the nominal input that reproduces drivers impact, using "
                "the analyzers.py formula. Non-zero divergence means "
                "key_metrics is not what the engine used."
            ),
            "momentum_weights_used": MOMENTUM_WEIGHTS,
            "momentum_steepness_used": MOMENTUM_STEEP,
            "annual_inflation_assumed": ANNUAL_INFL,
            "per_period": per_period,
            "issues_found": len(issues),
            "issues": issues,
            "consumer_guidance": (
                "If divergence_pct != 0, DO NOT use key_metrics.momentum_*. "
                "Use implied_nominal_return_pct as the true input."
            ),
            "consumer_policy": {
                "status": "RESTRICTED" if issues else "PASS",
                "key_metrics_momentum_usable": not bool(issues),
                "blocked_horizons": _blocked_horizons,
                "blocked_periods": _blocked_periods,
                "fallback_value_field": "implied_nominal_return_pct",
                "scoring_effect": False,
            },
        }

    def _build_improvement_quality(self, trend_ai):
        """Composite quality of the improvement (HEURISTIC).

        Inputs are pure derivations (deltas, breadth counts).
        Classifications are config-driven via CONFIG dict
        (see _improvement_cfg). Evidence: HEURISTIC.
        """
        cfg = self._improvement_cfg()
        periods = self._get_periods(trend_ai)
        if len(periods) < 2:
            return {}

        # --- module deltas ---
        MODULES = ("profitability", "growth", "valuation",
                   "financial_health", "momentum")
        p0 = periods[0] if isinstance(periods[0], dict) else {}
        pN = periods[-1] if isinstance(periods[-1], dict) else {}
        ms0 = p0.get("module_scores") or {}
        msN = pN.get("module_scores") or {}

        deltas = {}
        for m in MODULES:
            e0 = ms0.get(m) if isinstance(ms0, dict) else None
            eN = msN.get(m) if isinstance(msN, dict) else None
            v0 = e0.get("score") if isinstance(e0, dict) else None
            vN = eN.get("score") if isinstance(eN, dict) else None
            if isinstance(v0, (int, float)) and isinstance(vN, (int, float)):
                deltas[m] = float(vN) - float(v0)

        if not deltas:
            return {}

        improving = [v for v in deltas.values() if v > 0]
        weakening = [v for v in deltas.values() if v < 0]
        total = len(deltas)
        pos_sum = sum(improving)
        neg_abs_sum = sum(abs(v) for v in weakening)
        denom = pos_sum + neg_abs_sum
        weighted_improving = round(pos_sum / denom, 4) if denom > 0 else None

        # --- overall score delta ---
        s0 = p0.get("final_score_canonical")
        sN = pN.get("final_score_canonical")
        if not (isinstance(s0, (int, float)) and isinstance(sN, (int, float))):
            return {}
        delta_total = float(sN) - float(s0)

        # --- fundamental support: from chronic negatives ---
        # counted directly to avoid re-entering _build_fundamental
        chronic_count = 0
        real_keys = ("real_roa", "real_revenue_growth_9m",
                     "real_revenue_growth_3m", "roe_real")
        for rk in real_keys:
            series = []
            for p in periods:
                if not isinstance(p, dict):
                    continue
                dm = p.get("derived_metrics") or {}
                v = dm.get(rk) if isinstance(dm, dict) else None
                if isinstance(v, (int, float)):
                    series.append(float(v))
            if series and all(x < 0 for x in series):
                chronic_count += 1
        if chronic_count == 0:
            fundamental_support = "moderate"
        elif chronic_count == 1:
            fundamental_support = "weak"
        else:
            fundamental_support = "none"

        # --- separate fundamental level from direction of change ---
        # Legacy fundamental_support is retained as a level/chronic-negative
        # assessment for schema compatibility.  This second signal measures
        # direction, so a metric improving from -30% to -20% is recognized as
        # improving even though its absolute level remains negative.
        fundamental_directions = {}
        for rk in real_keys:
            series = []
            for p in periods:
                if not isinstance(p, dict):
                    continue
                dm = p.get("derived_metrics") or {}
                value = dm.get(rk) if isinstance(dm, dict) else None
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    series.append(float(value))
            if len(series) >= 2:
                delta = series[-1] - series[0]
                fundamental_directions[rk] = {
                    "direction": "improving" if delta > 1e-9 else ("weakening" if delta < -1e-9 else "flat"),
                    "delta": round(delta, 6),
                    "start": round(series[0], 6),
                    "end": round(series[-1], 6),
                }
        improving_fundamentals = sum(1 for x in fundamental_directions.values() if x["direction"] == "improving")
        weakening_fundamentals = sum(1 for x in fundamental_directions.values() if x["direction"] == "weakening")
        if improving_fundamentals >= 3 and weakening_fundamentals <= 1:
            fundamental_improvement_support = "strong"
        elif improving_fundamentals >= 2:
            fundamental_improvement_support = "moderate"
        elif improving_fundamentals == 1:
            fundamental_improvement_support = "weak"
        else:
            fundamental_improvement_support = "none"

        # --- risk support: risk_score trend ---
        rs_series = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            r = p.get("risk") or {}
            v = r.get("score") if isinstance(r, dict) else None
            if isinstance(v, (int, float)):
                rs_series.append(float(v))
        if len(rs_series) >= 2:
            drop = rs_series[0] - rs_series[-1]
            if drop >= 5.0:
                risk_support = "strong"
            elif drop >= 2.0:
                risk_support = "moderate"
            elif drop >= 0.5:
                risk_support = "weak"
            else:
                risk_support = "none"
        else:
            risk_support = "none"

        # --- magnitude: raw from delta_total, dampened by support ---
        abs_d = abs(delta_total)
        if abs_d < cfg["magnitude_low"]:
            base = "none"
        elif abs_d < cfg["magnitude_moderate"]:
            base = "low"
        elif abs_d < cfg["magnitude_high"]:
            base = "moderate"
        else:
            base = "high"
        if fundamental_support in ("none", "weak"):
            dampen = {"high": "moderate", "moderate": "low",
                      "low": "none", "none": "none"}
            magnitude = dampen.get(base, base)
        else:
            magnitude = base

        # --- persistence: recent window of 3 periods ---
        recent_n = cfg["persistence_window"]
        recent = periods[-recent_n:] if len(periods) >= recent_n else periods
        r_scores = []
        for p in recent:
            if not isinstance(p, dict):
                continue
            v = p.get("final_score_canonical")
            if isinstance(v, (int, float)):
                r_scores.append(float(v))
        persistence = self._classify_persistence(r_scores, cfg)

        # --- overall: composite ---
        overall = self._compose_overall(
            magnitude, persistence, fundamental_support, risk_support, cfg
        )

        # --- confidence ---
        if fundamental_support == "none" and persistence == "none":
            conf = "low"
        elif (magnitude in ("high", "moderate")
              and persistence in ("strong", "moderate")):
            conf = "high"
        else:
            conf = "medium"

        # --- note ---
        if fundamental_support in ("none", "weak") and fundamental_improvement_support in ("strong", "moderate"):
            note = ("absolute fundamental level remains weak, but the direction "
                    "of fundamental change is improving; do not confuse level "
                    "quality with improvement support")
        elif fundamental_support in ("none", "weak"):
            note = ("improvement is led by momentum or valuation; absolute "
                    "fundamental level and its directional support remain weak")
        elif fundamental_improvement_support in ("strong", "moderate"):
            note = "improvement is supported by positive fundamental direction"
        else:
            note = "fundamental level is acceptable, but directional improvement is not established"

        directional_overall = self._compose_overall(
            base, persistence, fundamental_improvement_support, risk_support, cfg
        )

        return {
            "magnitude": magnitude,
            "breadth": {
                "improving_count": len(improving),
                "weakening_count": len(weakening),
                "total_count": total,
                "weighted_improving": weighted_improving,
            },
            "persistence": persistence,
            "momentum_delta": round(deltas.get("momentum"), 4) if isinstance(deltas.get("momentum"), (int, float)) else None,
            "momentum_led": bool(
                delta_total > cfg["magnitude_low"]
                and isinstance(deltas.get("momentum"), (int, float))
                and deltas.get("momentum") > 0
                and fundamental_improvement_support == "none"
            ),
            "fundamental_support": fundamental_support,
            "fundamental_level_quality": fundamental_support,
            "fundamental_improvement_support": fundamental_improvement_support,
            "fundamental_improvement_evidence": fundamental_directions,
            "directional_magnitude": base,
            "directional_overall": directional_overall,
            "risk_support": risk_support,
            "overall": overall,
            "confidence": conf,
            "note": note,
        }

    @staticmethod
    def _classify_persistence(scores, cfg):
        if len(scores) < 2:
            return "none"
        diffs = [scores[i + 1] - scores[i] for i in range(len(scores) - 1)]
        pos = sum(1 for d in diffs if d > 0)
        neg = sum(1 for d in diffs if d < 0)
        if pos == len(diffs) and pos >= cfg["persistence_strong_min"]:
            return "strong"
        if pos >= cfg["persistence_moderate_min"] and pos > neg:
            return "moderate"
        if pos >= 1:
            return "weak"
        return "none"

    @staticmethod
    def _compose_overall(magnitude, persistence, fundamental_support,
                         risk_support, cfg):
        if magnitude == "none" and persistence == "none":
            return "low"
        if magnitude == "high" and persistence in ("strong", "moderate")                 and fundamental_support in ("strong", "moderate"):
            return "high"
        if magnitude in ("high", "moderate") and persistence == "strong":
            return "medium_high"
        if fundamental_support in ("weak", "none"):
            if magnitude == "moderate":
                return "medium_low"
            return "low"
        return "medium"

    def _improvement_cfg(self):
        defaults = {
            "magnitude_high": 5.0,
            "magnitude_moderate": 2.0,
            "magnitude_low": 0.5,
            "breadth_high": 0.8,
            "breadth_moderate": 0.5,
            "persistence_window": 3,
            "persistence_strong_min": 2,
            "persistence_moderate_min": 2,
        }
        cfg = self.config.get("analysis_summary", {}) if isinstance(
            self.config, dict) else {}
        cfg = cfg.get("improvement_quality", {}) if isinstance(cfg, dict) else {}
        merged = dict(defaults)
        for k in defaults:
            v = cfg.get(k)
            if isinstance(v, (int, float)):
                merged[k] = v
        return merged

    def _build_improvement_signals(self, trend_ai):
        """Detected improvement patterns by temporal class.

        Confirmed: a field changed materially across periods.
        Emerging: change appearing only in the last period(s).
        Persistent: a signal sustained across N periods.
        Evidence: PARTIALLY_PROVEN.
        """
        periods = self._get_periods(trend_ai)
        if len(periods) < 2:
            return {"confirmed": [], "emerging": [], "persistent": []}

        confirmed = []
        emerging = []
        persistent = []

        # --- rule: dps/eps anomaly resolved ---
        # dps_eps_ratio = dps / eps; anomaly = ratio > 2.0
        ratios = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            dm = p.get("derived_metrics") or {}
            v = dm.get("dps_eps_ratio")
            if v is None:
                idata = p.get("input_data") or {}
                dps = idata.get("dps") if isinstance(idata, dict) else None
                eps = idata.get("eps") if isinstance(idata, dict) else None
                if isinstance(dps, (int, float)) and isinstance(eps, (int, float))                         and eps > 0:
                    v = dps / eps
            if isinstance(v, (int, float)):
                ratios.append((p.get("period"), float(v)))

        if len(ratios) >= 2:
            first_p, first_v = ratios[0]
            last_p, last_v = ratios[-1]
            if first_v > 2.0 and last_v <= 1.0:
                confirmed.append({
                    "signal": "dividend_payout_anomaly_resolved",
                    "from_period": first_p,
                    "to_period": last_p,
                    "evidence": ("dps_eps_ratio dropped from "
                                 + str(round(first_v, 2)) + " to "
                                 + str(round(last_v, 2))),
                })
            elif last_v <= 1.0 and first_v <= 1.0:
                persistent.append({
                    "signal": "dividend_payout_healthy",
                    "periods_count": len(ratios),
                    "period_range": [first_p, last_p],
                })

        # --- rule: interest coverage improvement ---
        icr = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            idata = p.get("input_data") or {}
            v = idata.get("interest_coverage_ratio") if isinstance(
                idata, dict) else None
            if v is None:
                km = p.get("key_metrics") or {}
                v = km.get("interest_coverage_ratio") if isinstance(
                    km, dict) else None
            if isinstance(v, (int, float)):
                icr.append((p.get("period"), float(v)))

        if len(icr) >= 2:
            first_p, first_v = icr[0]
            last_p, last_v = icr[-1]
            if last_v > first_v and (last_v - first_v) >= 1.0:
                confirmed.append({
                    "signal": "interest_coverage_improvement",
                    "from_period": first_p,
                    "to_period": last_p,
                    "evidence": ("interest_coverage_ratio rose from "
                                 + str(round(first_v, 2)) + " to "
                                 + str(round(last_v, 2))),
                })

        # --- rule: momentum sustained rise ---
        mom = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            ms = p.get("module_scores") or {}
            e = ms.get("momentum") if isinstance(ms, dict) else None
            v = e.get("score") if isinstance(e, dict) else None
            if isinstance(v, (int, float)):
                mom.append((p.get("period"), float(v)))
        if len(mom) >= 2:
            first_v = mom[0][1]
            last_v = mom[-1][1]
            if last_v - first_v >= 5.0 and last_v >= 60.0:
                emerging.append({
                    "signal": "momentum_sustained_rise",
                    "from_period": mom[0][0],
                    "value": round(last_v, 2),
                })

        # --- rule: financial_health steady improvement ---
        fh = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            ms = p.get("module_scores") or {}
            e = ms.get("financial_health") if isinstance(ms, dict) else None
            v = e.get("score") if isinstance(e, dict) else None
            if isinstance(v, (int, float)):
                fh.append((p.get("period"), float(v)))
        if len(fh) >= 3:
            diffs = [fh[i + 1][1] - fh[i][1] for i in range(len(fh) - 1)]
            pos_all = all(d >= -0.5 for d in diffs) and any(d > 0.5 for d in diffs)
            if pos_all:
                persistent.append({
                    "signal": "financial_health_steady_improvement",
                    "periods_count": len(fh),
                    "period_range": [fh[0][0], fh[-1][0]],
                })

        return {
            "confirmed": confirmed,
            "emerging": emerging,
            "persistent": persistent,
        }

    def _build_module_trajectory(self, trend_ai):
        """Pure derivation from trend_ai.periods[].module_scores[mod].score.

        Shape and state are pattern classifications (derivation).
        Internal thresholds are documented and kept conservative;
        they may be promoted to config in a later phase.
        """
        MODULES = ("profitability", "growth", "valuation",
                   "financial_health", "momentum")
        periods = self._get_periods(trend_ai)
        if not periods:
            return {"recent_window": [], "modules": {}}

        recent_window_size = 3
        if len(periods) >= recent_window_size:
            recent_slice = periods[-recent_window_size:]
        else:
            recent_slice = periods
        recent_labels = [p.get("period") for p in recent_slice
                         if isinstance(p, dict) and p.get("period")]

        modules_out = {}
        for mod in MODULES:
            values = []
            for p in periods:
                if not isinstance(p, dict):
                    continue
                ms = p.get("module_scores")
                if not isinstance(ms, dict):
                    continue
                entry = ms.get(mod)
                if isinstance(entry, dict):
                    v = entry.get("score")
                    if isinstance(v, (int, float)):
                        values.append(float(v))
            if not values:
                modules_out[mod] = {
                    "current": None,
                    "delta_total": None,
                    "recent_delta": None,
                    "shape": "unknown",
                    "state": "unknown",
                }
                continue

            current = round(values[-1], 2)
            delta_total = round(values[-1] - values[0], 4)
            recent_vals = values[-recent_window_size:] if len(values) >= recent_window_size else values
            recent_delta = round(recent_vals[-1] - recent_vals[0], 4)

            shape = self._classify_shape(values)
            state = self._classify_module_state(
                current, delta_total, recent_delta
            )

            modules_out[mod] = {
                "current": current,
                "delta_total": delta_total,
                "recent_delta": recent_delta,
                "shape": shape,
                "state": state,
            }

        return {
            "recent_window": recent_labels,
            "modules": modules_out,
        }

    @staticmethod
    def _classify_shape(values):
        """Classify a numeric sequence into a canonical shape.

        Output values are constrained to the enum declared in the
        contract: steady_rise, steady_fall, surge_then_plateau,
        spike_then_collapse, rise_then_fall, fall_then_rise,
        plateau, volatile, unknown.
        """
        if not values or len(values) < 2:
            return "unknown"

        if len(values) == 2:
            diff = values[-1] - values[0]
            if diff > 1.0:
                return "steady_rise"
            if diff < -1.0:
                return "steady_fall"
            return "plateau"

        diffs = [values[i + 1] - values[i] for i in range(len(values) - 1)]
        value_range = max(values) - min(values)

        if value_range < 2.0:
            return "plateau"

        sign_changes = sum(
            1 for i in range(len(diffs) - 1)
            if diffs[i] * diffs[i + 1] < 0
        )
        if len(diffs) >= 3 and sign_changes >= len(diffs) - 1:
            return "volatile"

        all_up = all(d >= -0.1 for d in diffs)
        all_down = all(d <= 0.1 for d in diffs)
        if all_up:
            return "steady_rise"
        if all_down:
            return "steady_fall"

        peak_idx = values.index(max(values))
        trough_idx = values.index(min(values))

        if 0 < peak_idx < len(values) - 1:
            if values[-1] < values[peak_idx]:
                if peak_idx <= len(values) // 2 and (values[peak_idx] - values[0]) > value_range * 0.6:
                    return "spike_then_collapse"
                return "rise_then_fall"

        if 0 < trough_idx < len(values) - 1:
            if values[-1] > values[trough_idx]:
                return "fall_then_rise"

        return "unknown"

    @staticmethod
    def _classify_module_state(current, delta_total, recent_delta):
        """Classify module state from current value + trajectory.

        Output values are constrained to the enum declared in the
        contract: good, strong, weak, worsening, stable_good,
        stable_weak, unknown.
        """
        if current is None:
            return "unknown"
        try:
            c = float(current)
        except (TypeError, ValueError):
            return "unknown"

        r = recent_delta if isinstance(recent_delta, (int, float)) else 0.0

        if c >= 70.0:
            if r < -2.0:
                return "worsening"
            if r > 0.5:
                return "strong"
            return "stable_good"

        if c >= 55.0:
            if r < -2.0:
                return "worsening"
            return "good"

        if c < 40.0:
            if r > 1.0:
                return "weak"
            return "stable_weak"

        if r < -2.0:
            return "worsening"
        return "good"

    def _build_risk_evolution(self, trend_ai):
        """Risk timeline: condition + trajectory (split per contract H5).

        condition_at_first / condition_at_last  <- risk.level
        trajectory                               <- risk.score direction
        trajectory_scope                         <- what moved
        new / resolved / persistent              <- diagnostic-only risks
        Evidence: PARTIALLY_PROVEN.
        """
        periods = self._get_periods(trend_ai)
        if len(periods) < 2:
            return {}

        levels = []
        scores = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            r = p.get("risk") or {}
            lv = r.get("level") if isinstance(r, dict) else None
            sc = r.get("score") if isinstance(r, dict) else None
            if isinstance(lv, str):
                levels.append(lv.strip().lower())
            if isinstance(sc, (int, float)):
                scores.append((p.get("period"), float(sc)))

        condition_at_first = levels[0] if levels else "unknown"
        condition_at_last = levels[-1] if levels else "unknown"

        trajectory = "unknown"
        trajectory_scope = "risk_score"
        if len(scores) >= 2:
            first_v = scores[0][1]
            last_v = scores[-1][1]
            delta = last_v - first_v
            # lower risk_score is better
            if delta <= -2.0:
                trajectory = "improving"
            elif delta >= 2.0:
                trajectory = "worsening"
            else:
                trajectory = "stable"
            trajectory_scope = ("risk_score (" + str(round(first_v, 2))
                                + " to " + str(round(last_v, 2)) + ")")
            # volatility check
            vals = [v for _, v in scores]
            rng = max(vals) - min(vals)
            if rng > 5.0 and abs(delta) < 2.0:
                trajectory = "volatile"

        # resolved: dps_eps_ratio anomaly resolved (risk-wise)
        resolved = []
        new = []
        persistent = []

        # Profitability risk persistence: roe_real < 0 throughout
        roe_neg_all = True
        any_roe = False
        for p in periods:
            if not isinstance(p, dict):
                continue
            dm = p.get("derived_metrics") or {}
            v = dm.get("roe_real") if isinstance(dm, dict) else None
            if isinstance(v, (int, float)):
                any_roe = True
                if v >= 0:
                    roe_neg_all = False
                    break
        if any_roe and roe_neg_all:
            persistent.append({
                "risk": "profitability_low_real_roe",
                "since_period": periods[0].get("period"),
            })

        # Payout risk resolved
        ratios = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            idata = p.get("input_data") or {}
            if isinstance(idata, dict):
                dps = idata.get("dps")
                eps = idata.get("eps")
                if isinstance(dps, (int, float)) and isinstance(eps, (int, float))                         and eps > 0:
                    ratios.append((p.get("period"), dps / eps))
        if len(ratios) >= 2:
            if ratios[0][1] > 1.0 and ratios[-1][1] <= 1.0:
                resolved.append({
                    "risk": "dividend_payout_critical",
                    "resolved_at_period": ratios[-1][0],
                })

        return {
            "condition_at_first": condition_at_first,
            "condition_at_last": condition_at_last,
            "trajectory": trajectory,
            "trajectory_scope": trajectory_scope,
            "new": new,
            "resolved": resolved,
            "persistent": persistent,
            "note": ("trajectory=improving refers to risk_score decline; "
                     "condition remains as reported; persistent fundamental "
                     "risk still present"),
        }

    def _build_score_trajectory(self, trend_ai):
        """Pure derivation from trend_ai.periods[].final_score_canonical.

        All values are deterministic functions of the score series.
        No config threshold is applied here; direction uses the
        canonical +/-1 band.
        """
        periods = self._get_periods(trend_ai)
        series = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            s = p.get("final_score_canonical")
            if isinstance(s, (int, float)):
                series.append((p.get("period"), float(s)))

        if not series:
            return {}

        scores_only = [s for _, s in series]
        first_period, first_score = series[0]
        last_period, last_score = series[-1]

        delta_total = round(last_score - first_score, 4)
        direction = self._direction(delta_total)

        peak_period, peak_value = max(series, key=lambda x: x[1])
        trough_period, trough_value = min(series, key=lambda x: x[1])
        distance_peak = round(last_score - peak_value, 4)
        distance_trough = round(last_score - trough_value, 4)

        recent_window_size = 3
        if len(series) >= recent_window_size:
            recent_slice = series[-recent_window_size:]
        else:
            recent_slice = series
        r_first_p, r_first_s = recent_slice[0]
        r_last_p, r_last_s = recent_slice[-1]
        recent_delta = round(r_last_s - r_first_s, 4)
        recent_dir = self._direction(recent_delta)

        acceleration = None
        if len(scores_only) >= 3:
            accel = self._slope_of_deltas(scores_only)
            if accel is not None:
                acceleration = round(accel, 4)

        volatility = None
        if len(scores_only) >= 2:
            mean = sum(scores_only) / len(scores_only)
            var = sum((x - mean) ** 2 for x in scores_only) / len(scores_only)
            volatility = round(var ** 0.5, 4)

        score_range = round(max(scores_only) - min(scores_only), 4)

        accel_sign = "stable"
        if isinstance(acceleration, (int, float)):
            if acceleration > 0.1:
                accel_sign = "accelerating"
            elif acceleration < -0.1:
                accel_sign = "decelerating"

        reversal = self._detect_reversal(series)

        return {
            "overall": {
                "direction": direction,
                "delta": delta_total,
                "first_score": round(first_score, 4),
                "first_period": first_period,
                "last_score": round(last_score, 4),
                "last_period": last_period,
            },
            "recent": {
                "window": r_first_p + "_to_" + r_last_p,
                "direction": recent_dir,
                "delta": recent_delta,
                "from_period": r_first_p,
                "from_score": round(r_first_s, 4),
                "to_period": r_last_p,
                "to_score": round(r_last_s, 4),
            },
            "peak": {
                "value": round(peak_value, 4),
                "period": peak_period,
                "distance_from_peak": distance_peak,
            },
            "trough": {
                "value": round(trough_value, 4),
                "period": trough_period,
                "distance_from_trough": distance_trough,
            },
            "acceleration": {
                "value": acceleration,
                "sign": accel_sign,
            },
            "reversal": reversal,
            "volatility": volatility,
            "range": score_range,
        }

    @staticmethod
    def _direction(delta):
        if not isinstance(delta, (int, float)):
            return "flat"
        if delta > 1.0:
            return "up"
        if delta < -1.0:
            return "down"
        return "flat"

    @staticmethod
    def _slope_of_deltas(values):
        if len(values) < 3:
            return None
        diffs = [values[i + 1] - values[i] for i in range(len(values) - 1)]
        n = len(diffs)
        if n < 2:
            return None
        xs = list(range(n))
        sx = sum(xs); sy = sum(diffs)
        sxy = sum(x * y for x, y in zip(xs, diffs))
        sxx = sum(x * x for x in xs)
        denom = n * sxx - sx * sx
        if abs(denom) < 1e-12:
            return None
        return (n * sxy - sx * sy) / denom

    def _detect_reversal(self, series):
        """Detect peak_to_decline or trough_to_recovery.

        P1-3 FIX: threshold is now read from
        `analysis_summary.state_classification.peak_detection_min_distance`
        instead of a hard-coded 3.0. Falls back to 3.0 if the config
        value is missing or invalid.
        """
        if len(series) < 3:
            return {"detected": False, "at_period": None, "type": "none"}
        values = [s for _, s in series]
        periods = [p for p, _ in series]
        peak_idx = values.index(max(values))
        trough_idx = values.index(min(values))
        threshold = self._diagnosis_cfg().get(
            "peak_detection_min_distance", 3.0
        )

        if 0 < peak_idx < len(values) - 1:
            if (values[peak_idx] - values[-1]) > threshold:
                transition = periods[peak_idx] + "_to_" + periods[peak_idx + 1]
                return {
                    "detected": True,
                    "at_period": transition,
                    "type": "peak_to_decline",
                }
        if 0 < trough_idx < len(values) - 1:
            if (values[-1] - values[trough_idx]) > threshold:
                transition = periods[trough_idx] + "_to_" + periods[trough_idx + 1]
                return {
                    "detected": True,
                    "at_period": transition,
                    "type": "trough_to_recovery",
                }
        return {"detected": False, "at_period": None, "type": "none"}

    def _build_weakness_signals(self, trend_ai, derived_metrics):
        """Detected weakness patterns by temporal class.

        Current: fields weak in the last period.
        Emerging: fields that just started weakening.
        Persistent: fields weak across N periods.
        Chronic: fields weak across ALL periods.
        Resolved: fields weak in early periods that recovered.
        Accelerating: fields worsening at an increasing rate.
        Evidence: PARTIALLY_PROVEN.
        """
        periods = self._get_periods(trend_ai)
        if len(periods) < 2:
            return {"current": [], "emerging": [], "persistent": [],
                    "accelerating": [], "chronic": [], "resolved": []}

        current = []
        emerging = []
        persistent = []
        accelerating = []
        chronic = []
        resolved = []

        # --- module-level weakness ---
        MODULES = ("profitability", "growth", "valuation",
                   "financial_health", "momentum")
        for m in MODULES:
            series = []
            for p in periods:
                if not isinstance(p, dict):
                    continue
                ms = p.get("module_scores") or {}
                e = ms.get(m) if isinstance(ms, dict) else None
                v = e.get("score") if isinstance(e, dict) else None
                if isinstance(v, (int, float)):
                    series.append((p.get("period"), float(v)))
            if len(series) < 2:
                continue
            vals = [v for _, v in series]
            # recent weakness: last < 50 and declining
            last = vals[-1]
            recent_delta = vals[-1] - vals[-2]
            total_delta = vals[-1] - vals[0]

            if last < 50 and recent_delta < -3.0:
                current.append({"field": m + "_module",
                                "value": round(last, 2),
                                "delta_recent": round(recent_delta, 2)})
            if recent_delta < -3.0 and vals[-2] >= 55.0 and last < 55.0:
                emerging.append({"field": m + "_module",
                                 "value": round(last, 2),
                                 "started": series[-1][0]})
            # accelerating: deltas increasingly negative
            if len(vals) >= 3:
                d = [vals[i + 1] - vals[i] for i in range(len(vals) - 1)]
                if len(d) >= 2 and d[-1] < d[-2] and d[-1] < -1.0:
                    accelerating.append({"field": m + "_module",
                                         "value": round(last, 2)})

        # --- chronic real metrics ---
        real_fields = [
            ("real_roa", "percent"),
            ("real_revenue_growth_9m", "percent"),
            ("real_revenue_growth_3m", "percent"),
            ("roe_real", "percent"),
        ]
        for key, unit in real_fields:
            series = []
            for p in periods:
                if not isinstance(p, dict):
                    continue
                dm = p.get("derived_metrics") or {}
                v = dm.get(key) if isinstance(dm, dict) else None
                if isinstance(v, (int, float)):
                    series.append(float(v))
            if len(series) == len(periods) and all(v < 0 for v in series):
                lo = round(min(series) * 100, 2)
                hi = round(max(series) * 100, 2)
                chronic.append({
                    "field": key,
                    "value_range": [min(lo, hi), max(lo, hi)],
                    "periods_count": len(series),
                    "unit": unit,
                })

        # --- resolved: dps_eps_ratio anomaly resolved ---
        ratios = []
        for p in periods:
            if not isinstance(p, dict):
                continue
            dm = p.get("derived_metrics") or {}
            v = dm.get("dps_eps_ratio") if isinstance(dm, dict) else None
            if v is None:
                idata = p.get("input_data") or {}
                if isinstance(idata, dict):
                    dps = idata.get("dps")
                    eps = idata.get("eps")
                    if isinstance(dps, (int, float)) and isinstance(eps, (int, float))                             and eps > 0:
                        v = dps / eps
            if isinstance(v, (int, float)):
                ratios.append((p.get("period"), float(v)))
        if len(ratios) >= 2:
            if ratios[0][1] > 2.0 and ratios[-1][1] <= 1.0:
                resolved.append({
                    "field": "dividend_payout_anomaly",
                    "resolved_at": ratios[-1][0],
                })

        return {
            "current": current,
            "emerging": emerging,
            "persistent": persistent,
            "accelerating": accelerating,
            "chronic": chronic,
            "resolved": resolved,
        }

    def _build_why_score_changed(self, trend_ai, score_attribution,
                                 decision_attribution):
        """Decomposition of score movement into per-module contributions.

        Source: periods[].module_scores + periods[].score_attribution
        for weights (last available). Residual is computed as
        delta_total - sum(module_contributions).
        Evidence: PARTIALLY_PROVEN.
        """
        MODULES = ("profitability", "growth", "valuation",
                   "financial_health", "momentum")
        periods = self._get_periods(trend_ai)
        if len(periods) < 2:
            return {}

        def _first_mod():
            p = periods[0]
            ms = p.get("module_scores") if isinstance(p, dict) else None
            return ms if isinstance(ms, dict) else {}

        def _last_mod():
            p = periods[-1]
            ms = p.get("module_scores") if isinstance(p, dict) else None
            return ms if isinstance(ms, dict) else {}

        first_ms = _first_mod()
        last_ms = _last_mod()

        # extract weights from the latest computed score_attribution
        weights = {}
        for p in reversed(periods):
            if not isinstance(p, dict):
                continue
            sa = p.get("score_attribution")
            if not isinstance(sa, dict) or sa.get("status") != "computed":
                continue
            per_mod = sa.get("per_module") or {}
            for m, data in per_mod.items():
                if isinstance(data, dict) and isinstance(
                        data.get("weight"), (int, float)):
                    weights[m] = float(data["weight"])
            if weights:
                break
        # F-14 (app11): score_attribution is disabled post-app8;
        # fallback to module_weights (canonical weight source).
        if not weights:
            for p in reversed(periods):
                if not isinstance(p, dict):
                    continue
                _mw11 = p.get("module_weights")
                if isinstance(_mw11, dict) and _mw11:
                    for _m11, _w11 in _mw11.items():
                        if (isinstance(_w11, (int, float))
                                and not isinstance(_w11, bool)):
                            weights[_m11] = float(_w11)
                    if weights:
                        break

        pos = {}
        neg = {}
        sum_contrib = 0.0
        weighted_available = bool(weights)

        for m in MODULES:
            f_entry = first_ms.get(m)
            l_entry = last_ms.get(m)
            fv = f_entry.get("score") if isinstance(f_entry, dict) else None
            lv = l_entry.get("score") if isinstance(l_entry, dict) else None
            if not isinstance(fv, (int, float)) or not isinstance(lv, (int, float)):
                continue
            delta = round(float(lv) - float(fv), 4)
            w = weights.get(m)
            if w is not None:
                contrib = round(delta * w, 4)
                sum_contrib += contrib
            else:
                contrib = None
            entry = {"module_delta": delta, "score_contribution": contrib,
                     "weight": w}
            if contrib is not None:
                if contrib > 0:
                    pos[m] = entry
                elif contrib < 0:
                    neg[m] = entry

        pos = dict(sorted(pos.items(), key=lambda x: -x[1]["score_contribution"]))
        neg = dict(sorted(neg.items(), key=lambda x: x[1]["score_contribution"]))

        scores = [p.get("final_score_canonical") for p in periods
                  if isinstance(p, dict)
                  and isinstance(p.get("final_score_canonical"), (int, float))]
        if len(scores) < 2:
            return {}
        delta_total = round(float(scores[-1]) - float(scores[0]), 4)

        if weighted_available and (pos or neg):
            unattributed_value = round(delta_total - sum_contrib, 4)
            sources_status = "HYPOTHESIS_NOT_MEASURED"
            note = ("numeric residual is real; source decomposition "
                    "not available from current evidence")
        else:
            unattributed_value = None
            sources_status = "UNKNOWN"
            note = ("score_attribution weights missing; residual "
                    "cannot be isolated")

        # FIX-1 (Stage 4 closure, F-208/F-214): attribution_diagnostic.
        _attribution_diagnostic = None
        if unattributed_value is not None and delta_total != 0:
            _ratio = abs(unattributed_value) / abs(delta_total)
            if _ratio > 1.0:
                _rel = "unreliable"
                _reason = "residual_exceeds_delta"
                _warning = (
                    "The residual is larger than the total delta. "
                    "Module contributions cannot explain the score change. "
                    "Do NOT trust per-module attribution for this period."
                )
            elif _ratio > 0.5:
                _rel = "low"
                _reason = "residual_exceeds_half_delta"
                _warning = (
                    "More than half of the delta is unexplained by module "
                    "contributions. Use attribution with caution."
                )
            elif abs(unattributed_value) > 1.0:
                _rel = "usable_with_caveat"
                _reason = "residual_exceeds_1_point"
                _warning = (
                    "Residual is small relative to delta but non-trivial."
                )
            else:
                _rel = "usable"
                _reason = None
                _warning = None
            _attribution_diagnostic = {
                "reliability": _rel,
                "reason": _reason,
                "residual_abs": round(abs(unattributed_value), 4),
                "delta_abs": round(abs(delta_total), 4),
                "residual_to_delta_ratio": round(_ratio, 4),
                "warning": _warning,
                "scope": "cross_period_why_score_changed",
            }

        # R1: prefer period-by-period causal attribution only when both
        # adjacent weight regimes were explicitly validated. Never infer a
        # firm driver from a single latest weight vector applied to a long span.
        pairwise_totals = {}
        eligible_intervals = []
        rejected_intervals = []
        for idx in range(1, len(periods)):
            current_period = periods[idx]
            sa = current_period.get("score_attribution") if isinstance(current_period, dict) else None
            period_label = current_period.get("period") if isinstance(current_period, dict) else None
            eligible = (
                isinstance(sa, dict)
                and sa.get("status") == "computed"
                and sa.get("attribution_quality") in ("high", "medium")
                and sa.get("weight_regime_complete") is True
                and sa.get("weights_source") == "explicit_both_periods"
                and isinstance(sa.get("per_module"), dict)
            )
            if not eligible:
                rejected_intervals.append(period_label or f"interval_{idx}")
                continue
            eligible_intervals.append(period_label or f"interval_{idx}")
            for module, detail in sa["per_module"].items():
                if not isinstance(detail, dict):
                    continue
                contribution = detail.get("contribution")
                if not isinstance(contribution, (int, float)) or isinstance(contribution, bool) or not math.isfinite(float(contribution)):
                    continue
                pairwise_totals[module] = pairwise_totals.get(module, 0.0) + float(contribution)

        pairwise_complete = len(eligible_intervals) == max(0, len(periods) - 1)
        pairwise_positive, pairwise_negative = {}, {}
        if pairwise_complete:
            for module, contribution in pairwise_totals.items():
                entry = {"score_contribution": round(contribution, 4),
                         "evidence_status": "PAIRWISE_WEIGHT_REGIME_VALIDATED"}
                if contribution > 0:
                    pairwise_positive[module] = entry
                elif contribution < 0:
                    pairwise_negative[module] = entry
            pos = dict(sorted(pairwise_positive.items(), key=lambda x: -x[1]["score_contribution"]))
            neg = dict(sorted(pairwise_negative.items(), key=lambda x: x[1]["score_contribution"]))
        else:
            # Keep the older endpoint-only calculation as a labelled hypothesis,
            # never as a canonical positive/negative cause.
            legacy_hypothesis = {"positive_contributors": pos, "negative_contributors": neg}
            pos, neg = {}, {}

        pairwise_sum = sum(pairwise_totals.values()) if pairwise_complete else None
        pairwise_residual = (round(delta_total - pairwise_sum, 4)
                             if pairwise_complete and pairwise_sum is not None else None)
        pairwise_residual_ratio = (
            round(abs(pairwise_residual) / abs(delta_total), 4)
            if pairwise_residual is not None and abs(delta_total) > 1e-9 else None
        )
        pairwise_status = "COMPUTED_PAIRWISE" if pairwise_complete else "INSUFFICIENT_PAIRWISE_ATTRIBUTION"

        return {
            "positive_contributors": pos,
            "negative_contributors": neg,
            "pairwise_attribution": {
                "status": pairwise_status,
                "eligible_interval_count": len(eligible_intervals),
                "total_interval_count": max(0, len(periods) - 1),
                "eligible_periods": eligible_intervals,
                "rejected_periods": rejected_intervals,
                "module_contributions": pairwise_totals if pairwise_complete else {},
                "reconstructed_contribution": round(pairwise_sum, 4) if pairwise_sum is not None else None,
                "unattributed_residual": pairwise_residual,
                "residual_to_total_delta_ratio": pairwise_residual_ratio,
                "legacy_endpoint_hypothesis": legacy_hypothesis if not pairwise_complete else None,
                "note": "Only adjacent-period attributions with validated previous/current weight regimes are used as canonical causes.",
            },
            "unattributed": {
                "value": unattributed_value,
                "reason": "UNATTRIBUTED_RESIDUAL",
                "evidence_status": "PARTIALLY_PROVEN",
                "decomposable_from_available_evidence": False,
                "formula": "final_score_delta - sum(module_contributions)",
                "expected_sources": ["policy_modifiers",
                                     "interaction_diagnostic_only",
                                     "coverage_blending"],
                "expected_sources_status": sources_status,
                "cross_reference": "score_attribution.residual",
                "note": note,
            },
            "attribution_diagnostic": _attribution_diagnostic,
            "stage_contributions": self._build_stage_contributions(periods),
            "time_scope": self._compute_time_scope(trend_ai),
            "weights_effective": (
                {k: round(v, 4) for k, v in weights.items()}
                if weights else {}
            ),
            "weights_basis_note": (
                "from score_attribution.per_module; may reflect "
                "industry shrinkage, not base_weights"
            ),
        }



    def _build_why_decision(self, trend_ai, decision_attribution):
        """Explain current decision inputs separately from score movement.

        This projection does not claim a historical decision change unless
        both adjacent period decisions are explicitly available.
        """
        da = decision_attribution if isinstance(decision_attribution, dict) else {}
        ledger = da.get("decision_ledger") if isinstance(da.get("decision_ledger"), dict) else {}
        inputs = da.get("decision_inputs") if isinstance(da.get("decision_inputs"), dict) else ledger.get("inputs", {})
        output = da.get("decision_output") if isinstance(da.get("decision_output"), dict) else ledger.get("output", {})
        constraints = da.get("decision_changed_by")
        if not isinstance(constraints, list):
            constraints = ledger.get("changed_by", []) if isinstance(ledger.get("changed_by"), list) else []
        periods = self._get_periods(trend_ai)
        transition = {"status": "INSUFFICIENT_HISTORY", "from": None, "to": None, "changed": None}
        if len(periods) >= 2:
            def _decision_value(p):
                if not isinstance(p, dict):
                    return None
                for container in (p.get("decision_output"), p.get("decision"), p.get("headline")):
                    if isinstance(container, dict):
                        value = container.get("canonical_recommendation") or container.get("recommendation") or container.get("decision_grade")
                        if value is not None:
                            return value
                return p.get("decision_grade")
            old, new = _decision_value(periods[-2]), _decision_value(periods[-1])
            if old is not None and new is not None:
                transition = {"status": "COMPUTED", "from": old, "to": new, "changed": old != new}
        has_inputs = bool(inputs) or bool(output) or bool(constraints)
        return {
            "status": "CURRENT_DECISION_EXPLAINED" if has_inputs else "INSUFFICIENT_EVIDENCE",
            "decision_inputs": dict(inputs) if isinstance(inputs, dict) else {},
            "decision_output": dict(output) if isinstance(output, dict) else {},
            "applied_constraints": list(constraints),
            "historical_transition": transition,
            "separation_note": "این بخش علت تصمیم را توضیح می‌دهد؛ why_score_changed فقط علت تغییر امتیاز را توضیح می‌دهد. تغییر تصمیم بدون دو مشاهده معتبر ادعا نمی‌شود.",
            "score_delta_is_not_decision_delta": True,
        }


def validate_session_peer_context(spc):
    """app18: canonical contract validator for session_peer_context.

    Contract (v1):
        available: bool
        scope: 'session' (literal)
        reason: str|None  (when available is False)
        note: str|None    (when available is True)
        context: dict     (peer_context from PeerEngine)
        evidence: dict    (method + inputs + stats)

    Returns {passed, warnings, errors}. Never raises.
    """
    out = {"passed": True, "warnings": [], "errors": []}
    if not isinstance(spc, dict):
        out["passed"] = False
        out["errors"].append("not_a_dict")
        return out
    if "available" not in spc:
        out["passed"] = False
        out["errors"].append("missing_available")
    if spc.get("scope") != "session":
        out["warnings"].append("scope_not_session")
    if spc.get("available") is False:
        if not spc.get("reason"):
            out["warnings"].append("missing_reason_when_unavailable")
        return out
    if spc.get("available") is True:
        if not isinstance(spc.get("context"), dict):
            out["warnings"].append("context_not_dict")
        ev = spc.get("evidence")
        if not isinstance(ev, dict):
            out["warnings"].append("evidence_not_dict")
        else:
            if not isinstance(ev.get("method"), dict):
                out["warnings"].append("evidence_method_not_dict")
            if not isinstance(ev.get("inputs"), dict):
                out["warnings"].append("evidence_inputs_not_dict")
    return out


def build_analysis_summary(symbol, trend_ai, comparison_summary=None,
                           derived_metrics=None, score_attribution=None,
                           decision_attribution=None,
                           comparison_session=None, config=None,
                           mode_a_evidence=None):
    """Module-level convenience function.

    Thin wrapper around AnalysisSummaryBuilder.build for callers that
    do not want to instantiate the class directly.
    """
    b = AnalysisSummaryBuilder(config=config)
    return b.build(symbol, trend_ai, comparison_summary,
                   derived_metrics, score_attribution,
                   decision_attribution, comparison_session, mode_a_evidence)


__all__ = [
    "MODULE_VERSION",
    "SCHEMA_VERSION",
    "CONTRACT_ID",
    "REQUIRED_SECTIONS",
    "AnalysisSummaryBuilder",
    "build_analysis_summary",
]
