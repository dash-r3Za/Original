"""
Analysis Summary Renderer - AI-readable projection.

Reads:   analysis_summary/v1 (dict)
Writes:  compact, priority-ordered text (str)

F-42 (app25): Unicode policy clarification.
  This renderer is intentionally Unicode-friendly (Persian output,
  emoji indicators like ⚠ ★). The original "ASCII-only" claim was
  aspirational and does not match the actual content. This docstring
  note aligns the contract with observed behavior. Consumers that
  require strict ASCII must sanitize the output themselves.

Contract boundaries:
    - READ-ONLY on input dict (never mutates)
    - No recomputation of analysis values
    - No silent field removal (fields not rendered remain in JSON)
    - Deterministic output for identical input

Priority model (6 decision questions -> 16 blocks):
    Q1 where_is_it_now      -> current_state
    Q2 where_is_it_going    -> score_trajectory, module_snapshot, trend_diagnosis
    Q3 how_strong_is_it     -> improvement_quality, rank_trajectory
    Q4 why_did_score_change -> top_positive_drivers, top_negative_drivers,
                               fundamental_reality
    Q5 how_does_it_compare  -> rank_trajectory, peer_context
    Q6 what_are_limits      -> risk_evolution, comparability_warnings,
                               gate, recommendation, decision,
                               final_diagnosis
"""

MODULE_VERSION = "v1.3.0-B2.14-FLAGS-VALUATION-TREND-ALERTS"  # Patch22-R2: dynamic benchmark evidence tags and period-aware display
SCHEMA_VERSION = "renderer/v1"

# Block render order. Each entry: (block_name, evidence_default)
BLOCK_ORDER = (
    ("current_state",         "PROVEN"),
    ("mode_a_evidence",       "PROVEN"),  # B2.11: independent out_A decision evidence
    ("valuation_risk_alerts", "CONDITIONAL"),
    ("source_reconciliation", "PARTIALLY_PROVEN"),  # B2.12: out_A vs Trend-AI comparison
    ("three_axis_universe_summary", "CONDITIONAL"),  # B2.12: universe-level axis status
    ("session_peer_context",  "PARTIALLY_PROVEN"),  # app17
    ("vs_index",              "UNVERIFIED"),
    ("vs_gold",               "UNVERIFIED"),  # dynamic trust-derived evidence
    ("temporal_integrity",    "PROVEN"),  # app44: O-81 propagation
    ("analysis_windows",      "PROVEN"),  # Stage D (app42): 5+8 windows
    ("score_trajectory",      "PROVEN"),
    ("module_snapshot",       "PROVEN"),
    # PATCH-06: removed — builder (analysis_summary.py) does not emit
    # module_growth_path. Method _render_module_growth_path remains
    # defined for future wiring when the builder adds this section.
    # ("module_growth_path",  "PARTIALLY_PROVEN"),  # app22
    ("top_positive_drivers",  "PARTIALLY_PROVEN"),
    ("top_negative_drivers",  "PARTIALLY_PROVEN"),
    ("trend_diagnosis",       "HEURISTIC"),
    ("fundamental_change_alerts", "CONDITIONAL"),
    ("risk_evolution",        "PARTIALLY_PROVEN"),
    # P2-23: peer_context removed (analysis_summary has no peer_context section)
    # P2-24: rank_trajectory removed (score_trajectory has no rank_trajectory key)
    ("improvement_quality",   "HEURISTIC"),
    ("fundamental_reality",   "PROVEN"),
    ("comparability_warnings","PROVEN"),
    ("gate",                  "PROVEN"),
    ("recommendation",        "PROVEN"),
    ("decision",              "PROVEN"),
    ("final_diagnosis",       "HEURISTIC"),
)

DEFAULT_OPTIONS = {
    "max_items_per_list": 5,
    "include_header": True,
    "include_evidence_tag": True,
    "include_scope": True,
    "compact_mode": True,
}


def _safe_str(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return v
    return str(v)


def _fmt_num(v, digits=2):
    if v is None:
        return "null"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return _safe_str(v)
    if f != f or f in (float("inf"), float("-inf")):
        return "null"
    if digits <= 0:
        return str(int(round(f)))
    return ("{:." + str(digits) + "f}").format(f)


def _fmt_pct(v, digits=1):
    if v is None:
        return "null"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return _safe_str(v)
    return ("{:+" + str(digits) + "f}%").format(f * 100.0)


def _get(d, path, default=None):
    cur = d
    for p in path.split("."):
        if not isinstance(cur, dict):
            return default
        if p not in cur:
            return default
        cur = cur[p]
    return cur


class AnalysisSummaryRenderer:
    """AI-readable renderer for analysis_summary/v1 artifacts."""

    def __init__(self, options=None):
        opts = dict(DEFAULT_OPTIONS)
        if isinstance(options, dict):
            for k in DEFAULT_OPTIONS:
                if k in options:
                    opts[k] = options[k]
        self.options = opts
        self.lines = []
        self._trend_ai = None

    # -------- header --------
    def _render_header(self, summary):
        if not self.options["include_header"]:
            return
        self.lines.append("[analysis_summary_renderer " + MODULE_VERSION + "]")
        sym = summary.get("symbol") or "?"
        self.lines.append("symbol: " + str(sym))
        scope = summary.get("analysis_scope") or {}
        if self.options["include_scope"]:
            self.lines.append("time_scope: " +
                              str(scope.get("time_scope", "?")))
            self.lines.append("current_period: " +
                              str(scope.get("current_period", "?")))
            self.lines.append("history_depth: " +
                              str(scope.get("history_depth", "?")))
            self.lines.append("history_role: " +
                              str(scope.get("history_role", "?")))
        self.lines.append("")

    # -------- block renderers --------
    def _render_current_state(self, summary):
        cs = summary.get("current_state") or {}
        r = cs.get("rank_in_session") or cs.get("rank")
        u = cs.get("rank_universe")
        rank_str = ("null" if r is None else str(r))
        if u is not None:
            rank_str += " / " + str(u)
        self._kv("score", _fmt_num(cs.get("score")))
        self._kv("stars", _safe_str(cs.get("stars")))
        self._kv("recommendation", _safe_str(cs.get("recommendation")))
        self._kv("gate", _safe_str(cs.get("gate")))
        self._kv("risk_level", _safe_str(cs.get("risk_level")))
        self._kv("risk_score", _fmt_num(cs.get("risk_score")))
        self._kv("classification", _safe_str(cs.get("classification")))
        self._kv("rank", rank_str)
        self._kv("rank_scope", "latest_common_period")
        pct = cs.get("percentile")
        self._kv("percentile", "null" if pct is None else _fmt_num(pct, 3))

    def _render_three_axis_universe_summary(self, summary):
        data = summary.get("three_axis_universe_summary") or {}
        if not isinstance(data, dict) or not data:
            self._kv("status", "NOT_AVAILABLE")
            return
        self._kv("overall_status", _safe_str(data.get("status")))
        self._kv("symbols_checked", _safe_str(data.get("symbols_checked")))
        for axis_name in ("weight_regime", "industry_profile", "value_integrity"):
            axis = data.get(axis_name) if isinstance(data.get(axis_name), dict) else {}
            self._kv(axis_name + "_status", _safe_str(axis.get("status")))
            if axis_name == "value_integrity":
                self._kv("value_symbol_status_counts", _safe_str(axis.get("symbol_status_counts") or {}))
            elif axis_name == "industry_profile":
                self._kv("industry_counts", _safe_str(axis.get("industry_counts") or {}))
                self._kv("small_industry_groups", _safe_str(axis.get("small_industry_groups") or {}))
            else:
                self._kv("missing_regime_inputs", _safe_str(axis.get("missing_inputs") or {}))

    def _render_source_reconciliation(self, summary):
        sr = summary.get("source_reconciliation") or {}
        if not isinstance(sr, dict) or not sr:
            self._kv("status", "NOT_AVAILABLE")
            return
        for key in ("mode_a_source", "trend_source", "mode_a_score", "trend_ai_score",
                    "mode_a_minus_trend_ai_score", "score_status", "mode_a_recommendation",
                    "trend_ai_recommendation", "recommendation_relation"):
            value = sr.get(key)
            if isinstance(value, float):
                value = _fmt_num(value)
            self._kv(key, _safe_str(value))
        for key in ("mode_a_period_key", "mode_a_period_projection_status",
                    "mode_a_period_comparison_eligible", "trend_ai_period_key", "period_status"):
            self._kv(key, _safe_str(sr.get(key)))
        self._kv("authority_note", _safe_str(sr.get("decision_authority_note")))

    def _render_mode_a_evidence(self, summary):
        """Render independent Mode-A evidence without inferring missing values."""
        ma = summary.get("mode_a_evidence") or {}
        if not isinstance(ma, dict) or not ma.get("available"):
            self._kv("status", "NOT_AVAILABLE")
            return
        for key in ("final_score", "recommendation", "stars", "risk_level",
                    "risk_score", "confidence_score", "conviction", "gate",
                    "decision_usable", "critical_flag_count"):
            value = ma.get(key)
            if isinstance(value, float):
                value = _fmt_num(value)
            self._kv(key, _safe_str(value))
        modules = ma.get("module_scores") or {}
        if isinstance(modules, dict):
            for name in ("profitability", "growth", "valuation", "financial_health", "momentum"):
                self._kv("module_" + name, _fmt_num(modules.get(name)))
        self._kv("critical_flags_detail_count", str(len(ma.get("critical_flags") or [])))
        self._kv("period_key", _safe_str(ma.get("period_key")))
        self._kv("data_sufficiency_m_period_key", _safe_str(ma.get("data_sufficiency_m_period_key")))
        self._kv("period_alignment_status", _safe_str(ma.get("period_alignment_status")))
        self._kv("pit_eligibility", _safe_str(ma.get("pit_eligibility")))
        self._kv("pit_missing_fields", _safe_str(ma.get("pit_missing_fields") or []))
        self._kv("period_projection_status", _safe_str(ma.get("period_projection_status")))
        _flags = ma.get("flags") if isinstance(ma.get("flags"), list) else []
        _inventory = ma.get("flag_inventory") if isinstance(ma.get("flag_inventory"), list) else []
        _badges = ma.get("badges") if isinstance(ma.get("badges"), list) else []
        _inv_status = {}
        for _f in _inventory:
            if isinstance(_f, dict):
                _st = _f.get("condition_status") or _f.get("status") or "UNKNOWN"
                _inv_status[str(_st)] = _inv_status.get(str(_st), 0) + 1
        self._kv("diagnostic_flags_total", str(len(_flags)))
        self._kv("active_flags_total", str(len(ma.get("active_flags") or [])))
        self._kv("flag_inventory_statuses", _safe_str(_inv_status))
        self._kv("badges_status", _safe_str(ma.get("badge_status", "UNKNOWN")))
        self._kv("badges_count", str(len(_badges)))
        for _f in _flags[:5]:
            if isinstance(_f, dict):
                self._kv("flag", _safe_str({k: _f.get(k) for k in ("flag_id", "severity", "condition_status", "decision_effect", "reason")}))
        self._kv("limiting_reasons", _safe_str(ma.get("limiting_reasons") or []))
        self._kv("blocked_reasons", _safe_str(ma.get("blocked_reasons") or []))
        self._kv("unit_contract_fields", str(len(ma.get("unit_contract") or {})))
        self._kv("unit_contract_details_available", _safe_str(ma.get("unit_contract_details") is not None))
        da = ma.get("decision_attribution") or {}
        if isinstance(da, dict):
            self._kv("score_delta_total", _fmt_num(da.get("score_delta_total")))
            rec = (da.get("stage_reconciliation") or {})
            self._kv("stage_reconciliation", _safe_str(rec.get("ok")))
        _axis = ma.get("three_axis_audit") if isinstance(ma.get("three_axis_audit"), dict) else {}
        for _axis_name in ("weight_regime", "industry_profile", "value_integrity"):
            _axis_row = _axis.get(_axis_name) if isinstance(_axis.get(_axis_name), dict) else {}
            self._kv(_axis_name + "_status", _safe_str(_axis_row.get("status")))
            if _axis_name == "weight_regime":
                self._kv("regime_profile", _safe_str(_axis_row.get("regime_profile")))
                self._kv("regime_missing_inputs", _safe_str(_axis_row.get("missing_inputs") or []))
                self._kv("regime_industry_shadow_weights", _safe_str(_axis_row.get("shadow_candidate_weights") or {}))
                self._kv("shadow_candidate_status", _safe_str(_axis_row.get("shadow_candidate_status")))
                self._kv("baseline_fh_weight", _safe_str(_axis_row.get("baseline_financial_health_weight")))
                self._kv("effective_fh_weight", _safe_str(_axis_row.get("effective_financial_health_weight")))
                self._kv("fh_post_shrinkage_lock_status", _safe_str(_axis_row.get("post_shrinkage_fh_lock_status")))
            elif _axis_name == "industry_profile":
                self._kv("industry_key", _safe_str(_axis_row.get("industry_key")))
                self._kv("industry_peer_count", _safe_str(_axis_row.get("watchlist_peer_count")))
                self._kv("industry_weight_validation", _safe_str(_axis_row.get("weight_validation_status")))
            else:
                self._kv("value_anomaly_count", _safe_str(_axis_row.get("anomaly_count")))
                self._kv("value_outlier_count", _safe_str(_axis_row.get("outlier_count")))
                self._kv("value_consistency", _safe_str(_axis_row.get("consistency")))
                self._kv("value_quality", _safe_str(_axis_row.get("overall_quality")))
                self._kv("value_warning_count", _safe_str(_axis_row.get("consistency_warnings_count")))
                self._kv("value_major_warning_ids", _safe_str(_axis_row.get("major_warning_ids") or []))
        _vr = ma.get("valuation_risk_alerts") if isinstance(ma.get("valuation_risk_alerts"), dict) else {}
        _bubble = _vr.get("bubble_risk") if isinstance(_vr.get("bubble_risk"), dict) else {}
        _pre = _vr.get("pre_priced_growth") if isinstance(_vr.get("pre_priced_growth"), dict) else {}
        self._kv("bubble_risk_level", _safe_str(_bubble.get("level")))
        self._kv("bubble_risk_score", _fmt_num(_bubble.get("score")))
        self._kv("pre_priced_growth_level", _safe_str(_pre.get("level")))
        self._kv("pre_priced_growth_score", _fmt_num(_pre.get("score")))
        self._kv("valuation_premium_ratio", _fmt_num(_pre.get("valuation_premium_ratio")))
        self._kv("source", _safe_str(ma.get("source", "out_A")))

    def _render_valuation_risk_alerts(self, summary):
        v = summary.get("valuation_risk_alerts") or {}
        if not isinstance(v, dict) or not v.get("available"):
            self._kv("status", "NOT_AVAILABLE")
            return
        self._kv("authority", _safe_str(v.get("authority")))
        bubble = v.get("bubble_risk") or {}
        pre = v.get("pre_priced_growth") or {}
        self._kv("bubble_level", _safe_str(bubble.get("level")))
        self._kv("bubble_score", _fmt_num(bubble.get("score")))
        self._kv("bubble_coverage", _fmt_num(bubble.get("coverage")))
        self._kv("pre_priced_level", _safe_str(pre.get("level")))
        self._kv("pre_priced_score", _fmt_num(pre.get("score")))
        self._kv("valuation_premium_ratio", _fmt_num(pre.get("valuation_premium_ratio")))
        self._kv("growth_expectation_score", _fmt_num(pre.get("growth_expectation_score")))
        self._kv("bubble_flags", _safe_str(bubble.get("flags") or []))
        self._kv("pre_priced_flags", _safe_str(pre.get("flags") or []))
        self._kv("overvaluation_classifier", _safe_str((v.get("overvaluation_classifier") or {}).get("status")))

    def _render_fundamental_change_alerts(self, summary):
        v = summary.get("fundamental_change_alerts") or {}
        if not isinstance(v, dict) or not v.get("available"):
            self._kv("status", "NOT_AVAILABLE")
            return
        self._kv("authority", _safe_str(v.get("authority")))
        self._kv("temporal_status", _safe_str(v.get("temporal_status")))
        alerts = v.get("recent_change_alerts") or []
        jumps = v.get("jump_candidates") or []
        quality_screened_jumps = v.get("quality_screened_jump_candidates") or []
        review_jumps = v.get("review_required_jump_candidates") or []
        self._kv("recent_change_alert_count", str(len(alerts)))
        self._kv("jump_candidate_count", str(len(jumps)))
        self._kv("quality_screened_jump_candidate_count", str(len(quality_screened_jumps)))
        self._kv("review_required_jump_candidate_count", str(len(review_jumps)))
        for item in alerts[:8]:
            if isinstance(item, dict):
                self._kv("recent_change", _safe_str({k: item.get(k) for k in ("metric_id", "from_period", "to_period", "recent_delta_per_m", "direction", "material_change", "jump_candidate")}))
        for item in jumps[:8]:
            if isinstance(item, dict):
                self._kv("jump_candidate", _safe_str({k: item.get(k) for k in ("metric_id", "from_period", "to_period", "recent_delta_per_m", "jump_ratio_vs_prior_median", "jump_candidate_status", "quality_review_required", "latest_data_anomaly_count")}))
        self._kv("operational_growth_group", _safe_str(v.get("operational_growth_group") or {}))

    # P-42 mitigation (app21): there is another _render_vs_index in
    # gui_display.py (DisplayMixin). That one produces (text, bg_color)
    # for comparison-table cells; this one writes structured lines to
    # self.lines for AI text output.
    #
    # Sources differ:
    #   - THIS method: summary["vs_index"] (structured, from
    #                  gui_display._get_vs_index_dict)
    #   - The other:   DisplayMixin._index_comp (raw dict from file)
    #
    # If you add a field read here, check whether the other renderer
    # needs the same field. Otherwise the two views may disagree.
    # P-42 mitigation (app21c): there is another _render_vs_index
    # in gui_display.py (DisplayMixin). That one returns
    # (text, bg_color) for comparison-table cells; this one writes
    # structured lines to self.lines for AI text output.
    # Sources differ: THIS reads summary['vs_index'] (structured);
    # the other reads DisplayMixin._index_comp (raw dict).
    def _render_vs_index(self, summary):
        # PATCH-APP9: full-fidelity structured vs_index block
        v = summary.get("vs_index")
        if v is None:
            self._kv("vs_index", "(not available)")
            return
        if isinstance(v, dict):
            if not v.get("available"):
                self._kv("vs_index", "(not available)")
                if v.get("reason"):
                    self._kv("reason", _safe_str(v.get("reason")))
                # F-178 (app7): surface metadata_warning and warning
                # even when available=False; previously only in
                # the available=True branch.
                if v.get("metadata_warning"):
                    self._kv("metadata_warning",
                             _safe_str(v.get("metadata_warning")))
                if v.get("warning"):
                    self._kv("warning", _safe_str(v.get("warning")))
                return
            if v.get("symbol"):
                self._kv("symbol", _safe_str(v.get("symbol")))
            self._kv("alpha_1m", _safe_str(v.get("alpha_1m")))
            self._kv("alpha_3m", _safe_str(v.get("alpha_3m")))
            self._kv("alpha_5m", _safe_str(v.get("alpha_5m")))
            if v.get("source"):
                self._kv("source", _safe_str(v.get("source")))
            _sm = v.get("source_meta") or {}
            if isinstance(_sm, dict):
                if _sm.get("generated_at"):
                    self._kv("source_generated_at", _safe_str(_sm.get("generated_at")))
                if _sm.get("benchmark"):
                    self._kv("benchmark", _safe_str(_sm.get("benchmark")))
                if _sm.get("method"):
                    self._kv("method", _safe_str(_sm.get("method")))
                if _sm.get("basis"):
                    self._kv("basis", _safe_str(_sm.get("basis")))
            _actual_wd = (v.get("window_metadata")
                          or v.get("window_definitions_per_symbol"))
            _nominal_wd = False
            if not isinstance(_actual_wd, dict) or not _actual_wd:
                _actual_wd = _sm.get("window_definitions")
                _nominal_wd = bool(_sm.get("windows_nominal_for_5_period_only"))
            if isinstance(_actual_wd, dict) and _actual_wd:
                self._kv("window_definitions" + ("_nominal" if _nominal_wd else "_per_symbol"), "")
                for _wk in ("1m", "3m", "5m"):
                    _we = _actual_wd.get(_wk)
                    if isinstance(_we, dict):
                        _frm = _we.get("from_period", _we.get("from"))
                        _to = _we.get("to_period", _we.get("to"))
                        _br = _we.get("benchmark_return_window", _we.get("benchmark_return"))
                        self._kv("  " + _wk,
                                 "from=" + _safe_str(_frm)
                                 + ", to=" + _safe_str(_to)
                                 + ", benchmark_return=" + _safe_str(_br))
            if _sm.get("metadata_incomplete") is True:
                _mf = _sm.get("missing_metadata_fields") or []
                self._kv("metadata_incomplete", "true")
                if _mf:
                    self._kv("missing_metadata_fields", ",".join(str(x) for x in _mf))
            if v.get("current_benchmark_recomputed") is True:
                self._kv("benchmark_recomputed_from_current_series", "true")
                self._kv("latest_common_period", _safe_str(v.get("latest_common_period")))
                self._kv("price_alignment_status", _safe_str(v.get("price_alignment_status")))
                for _wk_r2 in ("1m", "3m", "5m"):
                    _we_r2 = (v.get("window_metadata") or {}).get(_wk_r2, {})
                    if isinstance(_we_r2, dict):
                        _diag_r2 = v.get("computed_value_" + _wk_r2)
                        self._kv("window_" + _wk_r2,
                                 "from=" + _safe_str(_we_r2.get("from_period"))
                                 + ", to=" + _safe_str(_we_r2.get("to_period"))
                                 + ", diagnostic_alpha=" + _fmt_num(_diag_r2, 4)
                                 + ", status=" + _safe_str(_we_r2.get("status")))
            if v.get("metadata_warning"):
                self._kv("metadata_warning", _safe_str(v.get("metadata_warning")))
            if v.get("warning"):
                self._kv("warning", _safe_str(v.get("warning")))
            if v.get("note"):
                self._kv("note", _safe_str(v.get("note")))
            if v.get("reason"):
                self._kv("reason", _safe_str(v.get("reason")))
            _val = v.get("validation")
            if isinstance(_val, dict):
                if _val.get("passed") is not None:
                    self._kv("validation_passed", _safe_str(_val.get("passed")))
                # app7: show app4 recompute checks
                _vc7 = _val.get("checks") or {}
                if isinstance(_vc7, dict):
                    for _ck7 in ("recompute_1m", "recompute_3m", "recompute_5m"):
                        _ce7 = _vc7.get(_ck7)
                        if isinstance(_ce7, dict):
                            self._kv(
                                "validation." + _ck7,
                                "status=" + _safe_str(_ce7.get("status"))
                                + ", diff=" + _fmt_num(_ce7.get("diff"), 6)
                            )
                _vw = _val.get("warnings") or []
                if _vw:
                    self._kv("validation_warnings", str(len(_vw)))
                    for _w in _vw:
                        self._kv("  - ", _safe_str(_w))
                _ve = _val.get("errors") or []
                if _ve:
                    self._kv("validation_errors", str(len(_ve)))
        # app16 (Phase 2c + 2e): explicit 3-field trust model
        if isinstance(v, dict) and v.get("available"):
            for _tk16 in ("calculation_valid", "source_trusted",
                          "eligible_for_ranking"):
                if _tk16 in v:
                    self._kv(_tk16, _safe_str(v.get(_tk16)))
        else:
            self._kv("vs_index", _safe_str(v))

    def _render_vs_gold(self, summary):
        """app54: render vs_gold block (parallel to vs_index).

        P-42 GOLD BOUNDARY (app3, 2026-10-24):
        This method is one of TWO independent gold-data consumers.
        Do NOT unify field names with the other path.

        Path A:           gui_display._render_gold
            - reads:      _get_gold_alpha -> alpha_1m/3m/5m
            - consumer:   comparison-table cell (fast, raw)
            - schema:     optimized for single-cell display

        Path B (THIS):    analysis_summary_renderer._render_vs_gold
            - reads:      summary['vs_gold'] (from _build_vs_gold_block)
            - consumer:   AI-readable double-click report
            - schema:     gold_relative_return_*m + per-window status

        Shared formula:   (1 + stock_return) / (1 + gold_return) - 1
        Calculation source: FIS_GOLD_DATA.json + trend_ai/panel stock prices
        Trust evidence: FIS_INDEX_COMPARISON_MONTHLY.json + split audit
        Divergent names:  INTENTIONAL (see _app1_gold_audit.json for proof)
        """
        v = summary.get("vs_gold")
        if v is None:
            self._kv("vs_gold", "(not available)")
            return
        if not isinstance(v, dict):
            self._kv("vs_gold", _safe_str(v))
            return
        if not v.get("available"):
            self._kv("vs_gold", "(not available)")
            if v.get("reason"):
                self._kv("reason", _safe_str(v.get("reason")))
            # F-44 (app24): parallel fix to app7 (_render_vs_index);
            # surface warnings even when available=False.
            if v.get("metadata_warning"):
                self._kv("metadata_warning",
                         _safe_str(v.get("metadata_warning")))
            if v.get("warning"):
                self._kv("warning", _safe_str(v.get("warning")))
            return
        # app23 (TR-01 + TR-02, Phase 4): per-window detail.
        # Before: three flat `gold_relative_return_*m` lines.
        # Null in one window gave no clue whether it was:
        #   (a) gold data missing, (b) index source unverified,
        #   (c) extreme threshold, or (d) symbol not in index.
        # The diagnostic value (computed_value_*m) was discarded.
        # After: per-window line with value OR diagnostic + status
        # + reason + eligibility. The reader sees exactly which window
        # failed and why, without touching the JSON.
        for _wk23 in ("1m", "3m", "5m"):
            _val23 = v.get("gold_relative_return_" + _wk23)
            _cv23 = v.get("computed_value_" + _wk23)
            _disp23 = v.get("displayable_gold_relative_return_" + _wk23)
            _st23 = v.get("status_" + _wk23)
            _rs23 = v.get("reason_" + _wk23)
            _el23 = v.get("eligible_for_ranking_" + _wk23)
            if _disp23 is not None and _st23 == "computed_with_caveat":
                self._kv(
                    "window_" + _wk23,
                    "displayable=" + _safe_str(_disp23) +
                    " status=" + _safe_str(_st23) +
                    " reason=" + _safe_str(_rs23) +
                    " note=display_only_not_ranked")
            elif _val23 is not None:
                self._kv(
                    "window_" + _wk23,
                    "value=" + _safe_str(_val23) +
                    " status=" + _safe_str(_st23) +
                    " eligible=" + _safe_str(_el23))
            elif _cv23 is not None:
                self._kv(
                    "window_" + _wk23,
                    "value=null diagnostic=" + _safe_str(_cv23) +
                    " status=" + _safe_str(_st23) +
                    " reason=" + _safe_str(_rs23))
            else:
                self._kv(
                    "window_" + _wk23,
                    "value=null status=" + _safe_str(_st23) +
                    " reason=" + _safe_str(_rs23))
        _gold_labels = v.get("window_labels_used")
        if isinstance(_gold_labels, list) and _gold_labels:
            self._kv("window_labels_used", ",".join(str(x) for x in _gold_labels))
        _gold_meta = v.get("window_metadata")
        if isinstance(_gold_meta, dict):
            for _wk_gm in ("1m", "3m", "5m"):
                _we_gm = _gold_meta.get(_wk_gm)
                if isinstance(_we_gm, dict):
                    self._kv("window_periods_" + _wk_gm,
                             str(_we_gm.get("from_period")) + "->" + str(_we_gm.get("to_period")))
        self._kv("status", _safe_str(v.get("status")))
        self._kv("eligible_for_ranking",
                 _safe_str(v.get("eligible_for_ranking")))
        # app16 (Phase 2d + 2e): explicit 3-field trust model
        for _tk16 in ("trust_level", "calculation_valid", "source_trusted"):
            if _tk16 in v:
                self._kv(_tk16, _safe_str(v.get(_tk16)))
        # B2b3 (D1=C): displayable_count + evidence flags
        if "displayable_count" in v:
            self._kv("displayable_count",
                     _safe_str(v.get("displayable_count")))
        if "evidence_at_threshold_0.5" in v:
            self._kv("evidence_at_threshold_0.5",
                     _safe_str(v.get("evidence_at_threshold_0.5")))
        if "evidence_at_threshold_0.9" in v:
            self._kv("evidence_at_threshold_0.9",
                     _safe_str(v.get("evidence_at_threshold_0.9")))
        if v.get("reason"):
            self._kv("reason", _safe_str(v.get("reason")))
        if v.get("source"):
            self._kv("source", _safe_str(v.get("source")))
        self._kv("formula",
                 "(1 + stock_return) / (1 + gold_return) - 1")
        # app23 (TR-03 + TR-04, Phase 4): provenance + temporal
        self._kv(
            "provenance_note",
            "gold source: FIS_GOLD_DATA.json; stock prices: trend_ai or "
            "FIS_PANEL_MONTHLY.json fallback; index/split audit provide "
            "optional trust evidence only")
        _ti23 = summary.get("temporal_integrity") or {}
        if (isinstance(_ti23, dict)
                and _ti23.get("temporal_comparison_valid") is False):
            self._kv(
                "temporal_caveat",
                "temporal comparisons invalid: " +
                _safe_str(_ti23.get("reason", ""))[:100])

    def _render_temporal_integrity(self, summary):
        """app44: render temporal_integrity block.

        Reads summary['temporal_integrity'] (propagated by app43).
        Renders status + trust_level + reason so consumers see
        temporal validity explicitly.
        """
        ti = summary.get("temporal_integrity")
        if ti is None:
            self._kv("status", "(not propagated)")
            return
        if not isinstance(ti, dict):
            self._kv("status", "(invalid: not a dict)")
            return
        if not ti.get("available", True):
            self._kv("status", "(unavailable)")
            self._kv("reason", _safe_str(ti.get("reason")))
            return

        _valid = ti.get("temporal_comparison_valid")
        if _valid is True:
            _status = "VALID"
        elif _valid is False:
            _status = "INVALID"
        else:
            _status = "UNKNOWN"

        self._kv("status", _status)
        self._kv("trust_level", _safe_str(ti.get("trust_level")))
        _alpha = ti.get("alpha_status")
        if _alpha is not None:
            self._kv("alpha_status", _safe_str(_alpha))
        _warn = ti.get("warning")
        if _warn is not None:
            self._kv("warning", _safe_str(_warn))
        _scope = ti.get("temporal_comparison_scope")
        if _scope:
            self._kv("scope", _safe_str(_scope))
        _reason = ti.get("reason")
        if _reason:
            self._kv("reason", _safe_str(_reason))
        _src = ti.get("source")
        if _src:
            self._kv("source", _safe_str(_src))

    def _render_analysis_windows(self, summary):
        """Stage D (app42): render analysis_windows."""
        aw = summary.get("analysis_windows")
        if aw is None:
            self._kv("status", "(not present)"); return
        if not isinstance(aw, dict):
            self._kv("status", "(invalid: not dict)"); return
        if aw.get("status") == "absent":
            self._kv("status", "(absent: trend_ai has no analysis_windows)")
            return
        for wname in ("primary", "extended"):
            w = aw.get(wname)
            if not isinstance(w, dict): continue
            st = w.get("status", "?")
            n = w.get("n_obs", "?")
            ws = w.get("window_size", "?")
            nc = w.get("n_changes", "?")
            gc = w.get("gap_count", "?")
            cov = w.get("period_coverage")
            cov_s = ("%.3f" % cov) if isinstance(cov, (int, float)) else "?"
            self._kv(wname,
                     "window=%s, status=%s, n_obs=%s, n_changes=%s, "
                     "gaps=%s, coverage=%s" % (ws, st, n, nc, gc, cov_s))
            miss = w.get("missing_periods") or []
            if miss:
                self._kv("  " + wname + ".missing_periods",
                         ",".join(str(x) for x in miss[:5]))
        _ps = aw.get("primary_semantics")
        if _ps: self._kv("primary_semantics", _safe_str(_ps))
        _es = aw.get("extended_semantics")
        if _es: self._kv("extended_semantics", _safe_str(_es))
        _sp = aw.get("stored_period_count")
        if _sp is not None: self._kv("stored_period_count", _safe_str(_sp))

    def _render_score_trajectory(self, summary):
        st = summary.get("score_trajectory") or {}
        ov = st.get("overall") or {}
        rc = st.get("recent") or {}
        pk = st.get("peak") or {}
        tr = st.get("trough") or {}
        acc = st.get("acceleration") or {}
        rev = st.get("reversal") or {}
        self._kv("overall",
                 "direction=" + _safe_str(ov.get("direction")) +
                 ", delta=" + _fmt_num(ov.get("delta")) +
                 ", first=" + _fmt_num(ov.get("first_score")) +
                 "@" + _safe_str(ov.get("first_period")) +
                 ", last=" + _fmt_num(ov.get("last_score")) +
                 "@" + _safe_str(ov.get("last_period")))
        self._kv("recent",
                 "window=" + _safe_str(rc.get("window")) +
                 ", direction=" + _safe_str(rc.get("direction")) +
                 ", delta=" + _fmt_num(rc.get("delta")))
        self._kv("peak",
                 _fmt_num(pk.get("value")) +
                 "@" + _safe_str(pk.get("period")) +
                 ", distance_from_peak=" +
                 _fmt_num(pk.get("distance_from_peak")))
        self._kv("trough",
                 _fmt_num(tr.get("value")) +
                 "@" + _safe_str(tr.get("period")) +
                 ", distance_from_trough=" +
                 _fmt_num(tr.get("distance_from_trough")))
        self._kv("acceleration",
                 "value=" + _fmt_num(acc.get("value")) +
                 ", sign=" + _safe_str(acc.get("sign")))
        self._kv("reversal",
                 "detected=" + _safe_str(rev.get("detected")) +
                 ", type=" + _safe_str(rev.get("type")) +
                 ", at_period=" + _safe_str(rev.get("at_period")))
        # app7 (Stage 1.2 propagation): temporal validity caveat
        _ti7 = summary.get("temporal_integrity") or {}
        if isinstance(_ti7, dict) and _ti7.get("temporal_comparison_valid") is False:
            self._kv("_temporal_caveat",
                     "reversal/acceleration indicators not asserted: "
                     "temporal_integrity=INVALID")
        self._kv("volatility", _fmt_num(st.get("volatility")))
        self._kv("range", _fmt_num(st.get("range")))

    def _render_module_snapshot(self, summary):
        mt = summary.get("module_trajectory") or {}
        mods = mt.get("modules") or {}
        if not mods:
            self._kv("modules", "(empty)")
            return
        for name in ("profitability", "growth", "valuation",
                     "financial_health", "momentum"):
            m = mods.get(name)
            if not isinstance(m, dict):
                continue
            self._kv(name,
                     "current=" + _fmt_num(m.get("current")) +
                     ", delta_total=" + _fmt_num(m.get("delta_total")) +
                     ", recent_delta=" + _fmt_num(m.get("recent_delta")) +
                     ", shape=" + _safe_str(m.get("shape")) +
                     ", state=" + _safe_str(m.get("state")))

    def _render_module_growth_path(self, summary):
        """app22: render module growth path with parameter evidence."""
        mgp = summary.get("module_growth_path") or {}
        if not mgp:
            self._kv("status", "(not computed)")
            return
        verdict = _safe_str(mgp.get("overall_verdict"))
        self._kv("overall_verdict", verdict)
        expl = mgp.get("verdict_explanation")
        if expl:
            self._kv("verdict_explanation", _safe_str(expl))
        growth = mgp.get("growth_modules") or []
        stable = mgp.get("stable_modules") or []
        declining = mgp.get("declining_modules") or []
        self._kv("growth_modules",
                 ", ".join(growth) if growth else "(none)")
        self._kv("stable_modules",
                 ", ".join(stable) if stable else "(none)")
        self._kv("declining_modules",
                 ", ".join(declining) if declining else "(none)")
        mods = mgp.get("modules") or {}
        for name in ("profitability", "growth", "valuation",
                     "financial_health", "momentum"):
            m = mods.get(name)
            if not isinstance(m, dict):
                continue
            in_growth = "yes" if m.get("is_in_growth_path") else "no"
            self._kv(name,
                     "in_growth_path=" + in_growth
                     + ", trajectory=" + _safe_str(m.get("trajectory"))
                     + ", strength=" + _safe_str(m.get("strength"))
                     + ", delta=" + _fmt_num(m.get("delta_total"))
                     + ", recent=" + _fmt_num(m.get("recent_delta")))
            supporting = m.get("supporting_parameters") or []
            if supporting:
                parts = []
                for p in supporting[:5]:
                    if not isinstance(p, dict):
                        continue
                    parts.append(_safe_str(p.get("field"))
                                 + "(" + _fmt_num(p.get("impact_delta")) + ")")
                if parts:
                    self._kv("  " + name + ".supporting",
                             ", ".join(parts))
            resisting = m.get("resisting_parameters") or []
            if resisting:
                parts = []
                for p in resisting[:5]:
                    if not isinstance(p, dict):
                        continue
                    parts.append(_safe_str(p.get("field"))
                                 + "(" + _fmt_num(p.get("impact_delta")) + ")")
                if parts:
                    self._kv("  " + name + ".resisting",
                             ", ".join(parts))

    def _render_top_positive_drivers(self, summary):
        w = summary.get("why_score_changed") or {}
        pc = w.get("positive_contributors") or {}
        items = list(pc.items())
        limit = self.options["max_items_per_list"]
        if not items:
            self._kv("contributors", "(none)")
            # app21c: driver-level detail from trend_ai is independent
            # of module-level contributions and must still be emitted.
            self._emit_latest_period_drivers("top_positive_drivers")
            return
        items.sort(key=lambda x: -(x[1].get("score_contribution") or 0))
        for name, data in items[:limit]:
            self._kv(name,
                     "delta=" + _fmt_num(data.get("module_delta")) +
                     ", contribution=" +
                     _fmt_num(data.get("score_contribution")) +
                     ", weight=" + _fmt_num(data.get("weight"), 3))
        if len(items) > limit:
            self._kv("_truncated",
                     str(len(items) - limit) + " more in JSON")
        self._emit_latest_period_drivers("top_positive_drivers")

    def _render_top_negative_drivers(self, summary):
        w = summary.get("why_score_changed") or {}
        nc = w.get("negative_contributors") or {}
        items = list(nc.items())
        limit = self.options["max_items_per_list"]
        if not items:
            self._kv("contributors", "(none)")
            # app21c: driver-level detail from trend_ai is independent
            # of module-level contributions and must still be emitted.
            self._emit_latest_period_drivers("top_negative_drivers")
            return
        items.sort(key=lambda x: (x[1].get("score_contribution") or 0))
        for name, data in items[:limit]:
            self._kv(name,
                     "delta=" + _fmt_num(data.get("module_delta")) +
                     ", contribution=" +
                     _fmt_num(data.get("score_contribution")) +
                     ", weight=" + _fmt_num(data.get("weight"), 3))
        if len(items) > limit:
            self._kv("_truncated",
                     str(len(items) - limit) + " more in JSON")
        self._emit_latest_period_drivers("top_negative_drivers")
        # unattributed
        un = w.get("unattributed") or {}
        if un:
            self._kv("unattributed",
                     "value=" + _fmt_num(un.get("value")) +
                     ", reason=" + _safe_str(un.get("reason")) +
                     ", sources=" +
                     _safe_str(un.get("expected_sources_status")))

    def _render_trend_diagnosis(self, summary):
        td = summary.get("trend_diagnostics") or {}
        if isinstance(td, dict):
            ts = td.get("temporal_significance") or {}
            if isinstance(ts, dict):
                self._kv("temporal_significance", _safe_str(ts.get("level", ts.get("status"))))
                self._kv("period_count", _safe_str(ts.get("period_count")))
                self._kv("label_based_span_days", _safe_str(ts.get("label_based_span_days")))
            canonical = td.get("canonical_score_trend") or {}
            if isinstance(canonical, dict):
                self._kv("canonical_score_direction", _safe_str(canonical.get("direction")))
                self._kv("canonical_score_delta_last_five", _fmt_num(canonical.get("delta_last_five")))
            concordance = td.get("direction_concordance") or {}
            if isinstance(concordance, dict):
                self._kv("trend_direction_concordance", _safe_str(concordance.get("status")))
        fd = summary.get("final_diagnosis") or {}
        self._kv("state_classification",
                 _safe_str(fd.get("state_classification")))
        # app7: caveat when temporal is invalid
        _ti7b = summary.get("temporal_integrity") or {}
        if isinstance(_ti7b, dict) and _ti7b.get("temporal_comparison_valid") is False:
            self._kv("_temporal_caveat",
                     "state_classification not asserted: "
                     "temporal_integrity=INVALID")
        self._kv("broad_or_narrow",
                 _safe_str(fd.get("improvement_broad_or_narrow")))
        self._kv("persistent",
                 _safe_str(fd.get("improvement_persistent")))
        self._kv("fundamentally_supported",
                 _safe_str(fd.get("improvement_fundamentally_supported")))
        unres = fd.get("unresolved") or []
        if unres:
            self._kv("unresolved", ", ".join(str(x) for x in unres[:5]))

    def _render_risk_evolution(self, summary):
        re_ = summary.get("risk_evolution") or {}
        self._kv("condition_at_first",
                 _safe_str(re_.get("condition_at_first")))
        self._kv("condition_at_last",
                 _safe_str(re_.get("condition_at_last")))
        self._kv("trajectory", _safe_str(re_.get("trajectory")))
        self._kv("trajectory_scope",
                 _safe_str(re_.get("trajectory_scope")))
        res = re_.get("resolved") or []
        if res:
            self._kv("resolved_count", str(len(res)))
        per = re_.get("persistent") or []
        if per:
            self._kv("persistent_count", str(len(per)))

    # UNUSED (app16, B-07): BLOCK_ORDER no longer includes rank_trajectory.
    def _render_rank_trajectory(self, summary):
        st = summary.get("score_trajectory") or {}
        rt = st.get("rank_trajectory") or summary.get("rank_trajectory")
        if not isinstance(rt, dict) or not rt:
            self._kv("rank_trajectory", "(not available)")
            return
        self._kv("pattern", _safe_str(rt.get("pattern")))
        self._kv("n_obs", _safe_str(rt.get("n_obs")))
        self._kv("direction_score", _fmt_num(rt.get("direction_score")))
        churn = rt.get("churn_warning")
        if churn is not None:
            self._kv("churn_warning", _safe_str(churn))
        uc = rt.get("universe_churn")
        if uc is not None:
            self._kv("universe_churn", _fmt_num(uc, 3))
        rel = rt.get("reliability_status")
        if rel:
            self._kv("reliability_status", _safe_str(rel))

    def _render_session_peer_context(self, summary):
        """app17: render session_peer_context with evidence."""
        spc = summary.get("session_peer_context")
        if not isinstance(spc, dict):
            self._kv("status", "(not present)")
            return
        if not spc.get("available"):
            self._kv("status", "(not available)")
            _reason = spc.get("reason")
            if _reason:
                self._kv("reason", _safe_str(_reason))
            return
        _note = spc.get("note")
        if _note:
            self._kv("note", _safe_str(_note))

        ctx = spc.get("context") or {}
        ov = ctx.get("overall") or {}
        if ov:
            self._kv("overall_rank",
                     _safe_str(ov.get("rank_in_session"))
                     + " / " + _safe_str(ov.get("total")))
            self._kv("overall_rank_scope", "each_symbol_latest")
            self._kv("overall_percentile",
                     _fmt_num(ov.get("percentile"), 4))
            self._kv("overall_value", _fmt_num(ov.get("value"), 2))
            self._kv("overall_median", _fmt_num(ov.get("median"), 2))
            self._kv("overall_mean", _fmt_num(ov.get("mean"), 2))
            self._kv("overall_std", _fmt_num(ov.get("std"), 2))

        by_mod = ctx.get("by_module") or {}
        for _m in ("profitability", "growth", "valuation",
                   "financial_health", "momentum"):
            e = by_mod.get(_m) or {}
            if not e.get("available"):
                continue
            self._kv("module." + _m,
                     "rank=" + _safe_str(e.get("rank_in_session"))
                     + "/" + _safe_str(e.get("total"))
                     + ", pct=" + _fmt_num(e.get("percentile"), 4)
                     + ", value=" + _fmt_num(e.get("value"), 2)
                     + ", median=" + _fmt_num(e.get("median"), 2))

        br = ctx.get("by_risk") or {}
        if br.get("available"):
            self._kv("risk_rank",
                     _safe_str(br.get("rank_in_session"))
                     + " / " + _safe_str(br.get("total")))
            self._kv("risk_percentile",
                     _fmt_num(br.get("percentile"), 4))
            self._kv("risk_direction", _safe_str(br.get("note")))

        sec = ctx.get("sector") or {}
        if sec.get("available"):
            sov = sec.get("overall") or {}
            self._kv("sector",
                     "industry=" + _safe_str(sec.get("industry_key"))
                     + ", rank=" + _safe_str(sov.get("rank_in_session"))
                     + "/" + _safe_str(sov.get("total"))
                     + ", pct=" + _fmt_num(sov.get("percentile"), 4))

        ev = spc.get("evidence") or {}
        if not isinstance(ev, dict) or not ev:
            return
        _meth = ev.get("method") or {}
        if _meth:
            self._kv("evidence.method.ranking_algorithm",
                     _safe_str(_meth.get("ranking_algorithm")))
            self._kv("evidence.method.tie_handling",
                     _safe_str(_meth.get("tie_handling")))
            self._kv("evidence.method.sort_direction",
                     _safe_str(_meth.get("sort_direction")))
            self._kv("evidence.method.percentile_formula",
                     _safe_str(_meth.get("percentile_formula")))
            self._kv("evidence.method.module_rank_source",
                     _safe_str(_meth.get("module_rank_source")))
            self._kv("evidence.method.risk_rank_source",
                     _safe_str(_meth.get("risk_rank_source")))
        _inp = ev.get("inputs") or {}
        if _inp:
            self._kv("evidence.inputs.accepted_count",
                     _safe_str(_inp.get("accepted_count")))
            self._kv("evidence.inputs.rejected_count",
                     _safe_str(_inp.get("rejected_count")))
            self._kv("evidence.inputs.total_candidates",
                     _safe_str(_inp.get("total_candidates_from_session")))
            self._kv("evidence.inputs.min_peers_required",
                     _safe_str(_inp.get("min_peers_required")))
            _rej = _inp.get("rejected") or []
            if _rej:
                _reasons = {}
                for _r in _rej:
                    _rr = _r.get("reason") if isinstance(_r, dict) else "unknown"
                    _reasons[_rr] = _reasons.get(_rr, 0) + 1
                self._kv("evidence.inputs.rejected_reasons",
                         ", ".join(k + "=" + str(v)
                                   for k, v in sorted(_reasons.items())))
        _os = ev.get("overall_stats") or {}
        if _os:
            self._kv("evidence.overall_stats.n",
                     _safe_str(_os.get("n")))
        _ms = ev.get("module_stats") or {}
        if _ms:
            for _m in ("profitability", "growth", "valuation",
                       "financial_health", "momentum"):
                _es = _ms.get(_m) or {}
                if _es.get("available"):
                    self._kv("evidence.module_stats." + _m,
                             "n=" + _safe_str(_es.get("n"))
                             + ", median=" + _fmt_num(_es.get("median"), 2)
                             + ", std=" + _fmt_num(_es.get("std"), 2))
        self._kv("evidence.reconstructable", "true")
        self._kv("evidence.source", "session_peer_engine")

    def _render_improvement_quality(self, summary):
        iq = summary.get("improvement_quality") or {}
        if not iq:
            self._kv("improvement_quality", "(not computed)")
            return
        self._kv("magnitude", _safe_str(iq.get("magnitude")))
        br = iq.get("breadth") or {}
        self._kv("breadth",
                 "improving=" + _safe_str(br.get("improving_count")) +
                 ", weakening=" + _safe_str(br.get("weakening_count")) +
                 ", total=" + _safe_str(br.get("total_count")) +
                 ", weighted=" +
                 _fmt_num(br.get("weighted_improving"), 3))
        self._kv("persistence", _safe_str(iq.get("persistence")))
        self._kv("fundamental_support",
                 _safe_str(iq.get("fundamental_support")))
        self._kv("risk_support", _safe_str(iq.get("risk_support")))
        self._kv("overall", _safe_str(iq.get("overall")))
        self._kv("confidence", _safe_str(iq.get("confidence")))

    def _render_fundamental_reality(self, summary):
        frc = summary.get("fundamental_reality_check") or {}
        if not frc:
            self._kv("fundamental_reality", "(not computed)")
            return
        svf = frc.get("score_vs_fundamentals") or {}
        self._kv("score_trend", _safe_str(svf.get("score_trend")))
        self._kv("fundamental_trend",
                 _safe_str(svf.get("fundamental_trend")))
        self._kv("gap", _safe_str(svf.get("gap")))
        self._kv("flag", _safe_str(svf.get("flag")))
        ch = frc.get("chronic_negatives") or []
        if ch:
            self._kv("chronic_negatives",
                     ", ".join(str(x) for x in ch[:5]))
        nvr = frc.get("nominal_vs_real") or {}
        limit = self.options["max_items_per_list"]
        for name, data in list(nvr.items())[:limit]:
            if not isinstance(data, dict):
                continue
            self._kv("nvr." + name,
                     "nominal=" + _fmt_num(data.get("nominal"), 1) +
                     ", real=" + _fmt_num(data.get("real"), 1) +
                     ", unit=" + _safe_str(data.get("unit")))

    def _render_comparability_warnings(self, summary):
        cw = summary.get("comparability_warnings") or {}
        warns = list(cw.get("warnings") or [])
        # app7: inject temporal warning if temporal invalid
        _ti7c = summary.get("temporal_integrity") or {}
        _temporal_invalid = (
            isinstance(_ti7c, dict)
            and _ti7c.get("temporal_comparison_valid") is False
        )
        if _temporal_invalid:
            _has_temp7 = False
            for _w7 in warns:
                if isinstance(_w7, dict) and "temporal" in str(_w7.get("type", "")).lower():
                    _has_temp7 = True
                    break
            if not _has_temp7:
                warns.append({
                    "type": "temporal_integrity",
                    "impact": "temporal_comparisons_invalid",
                    "detail": "temporal_integrity.temporal_comparison_valid=false",
                })
        if not warns:
            self._kv("warnings", "(none)")
            return
        self._kv("warnings_count", str(len(warns)))
        limit = self.options["max_items_per_list"]
        for w in warns[:limit]:
            if not isinstance(w, dict):
                continue
            self._kv("  " + _safe_str(w.get("type")) +
                     " [" + _safe_str(w.get("impact")) + "]",
                     _safe_str(w.get("detail")))
        if len(warns) > limit:
            self._kv("_truncated",
                     str(len(warns) - limit) + " more warnings in JSON")

    def _render_gate(self, summary):
        cs = summary.get("current_state") or {}
        self._kv("gate", _safe_str(cs.get("gate")))

    def _render_recommendation(self, summary):
        cs = summary.get("current_state") or {}
        self._kv("recommendation", _safe_str(cs.get("recommendation")))

    def _render_decision(self, summary):
        cs = summary.get("current_state") or {}
        self._kv("recommendation", _safe_str(cs.get("recommendation")))
        self._kv("decision_grade", _safe_str(cs.get("decision_grade")))
        _tl = cs.get("decision_trust_level")
        if _tl:
            self._kv("decision_trust_level", _safe_str(_tl))
        # DBT-053 resolution: show ASCII companion fields
        _dg_ascii = cs.get("decision_grade_ascii")
        if _dg_ascii:
            self._kv("decision_grade_ascii", _safe_str(_dg_ascii))
        _dg_stars = cs.get("decision_grade_stars")
        if isinstance(_dg_stars, int):
            self._kv("decision_grade_stars", _safe_str(_dg_stars))
        self._kv("stars", _safe_str(cs.get("stars")))
        self._kv("risk_level", _safe_str(cs.get("risk_level")))
        de = summary.get("decision_evolution") or {}
        path = de.get("path")
        if path:
            self._kv("decision_path", " -> ".join(str(x) for x in path))
        changes = de.get("changes") or []
        if changes:
            self._kv("decision_changes_count", str(len(changes)))
            limit = self.options["max_items_per_list"]
            for c in changes[:limit]:
                if not isinstance(c, dict):
                    continue
                self._kv("  " + _safe_str(c.get("from_period")) +
                         "->" + _safe_str(c.get("to_period")),
                         _safe_str(c.get("from_recommendation")) +
                         " -> " +
                         _safe_str(c.get("to_recommendation")))

    def _render_final_diagnosis(self, summary):
        fd = summary.get("final_diagnosis") or {}
        if not fd:
            self._kv("final_diagnosis", "(not computed)")
            return
        expl = fd.get("state_explanation")
        if expl:
            self._kv("state_explanation", _safe_str(expl))
        imp = fd.get("what_is_improving") or []
        wk = fd.get("what_is_weakening") or []
        if imp:
            names = [str(x.get("field")) for x in imp
                     if isinstance(x, dict)]
            self._kv("improving_fields", ", ".join(names[:5]))
        if wk:
            names = [str(x.get("field")) for x in wk
                     if isinstance(x, dict)]
            self._kv("weakening_fields", ", ".join(names[:5]))
        why = fd.get("why_score_moving")
        if why:
            self._kv("why_score_moving", _safe_str(why))

    def _emit_latest_period_drivers(self, key):
        """app21: emit latest-period drivers from trend_ai when available."""
        if self._trend_ai is None:
            return
        try:
            periods = self._trend_ai.get("periods") or []
            if not periods:
                return
            last = periods[-1]
            if not isinstance(last, dict):
                return
            drivers = last.get(key)
            if not isinstance(drivers, list) or not drivers:
                return
            period_label = last.get("period") or "?"
            limit = self.options["max_items_per_list"]
            self._kv("latest_period", str(period_label))
            for d in drivers[:limit]:
                if not isinstance(d, dict):
                    continue
                mod = d.get("module") or "?"
                did = d.get("id") or "?"
                imp = d.get("impact")
                self._kv("  " + str(mod) + "." + str(did),
                         "impact=" + _fmt_num(imp))
        except Exception as e:
            self._kv("_driver_detail_error",
                     type(e).__name__ + ": " + str(e))

    def _kv(self, key, value):
        self.lines.append(str(key) + ": " + str(value))

    # -------- dispatch --------
    def _render_block(self, block_name, evidence_default, summary):
        ev = summary.get("evidence_confidence") or {}
        evidence = ev.get(block_name, evidence_default)

        tag = ""
        if self.options["include_evidence_tag"]:
            tag = " [" + str(evidence) + "]"
        self.lines.append("-- " + block_name + tag + " --")

        method_name = "_render_" + block_name
        method = getattr(self, method_name, None)
        if method is None:
            self._kv("(no renderer)", block_name)
        else:
            try:
                method(summary)
            except Exception as e:
                self._kv("_render_error",
                         type(e).__name__ + ": " + str(e))
        self.lines.append("")

    def render(self, summary, trend_ai=None):
        """Render analysis_summary dict.

        Args:
            summary:  analysis_summary/v1 dict (from build_analysis_summary)
            trend_ai: optional trend_ai.json dict; when provided, per-period
                      driver detail is added to the top_*_drivers blocks.
        """
        if not isinstance(summary, dict):
            return "[analysis_summary_renderer] error: input not a dict"
        self._trend_ai = trend_ai if isinstance(trend_ai, dict) else None
        self.lines = []
        self._render_header(summary)
        for name, ev_default in BLOCK_ORDER:
            self._render_block(name, ev_default, summary)
        return "\n".join(self.lines)


def render_analysis_summary(summary, options=None, trend_ai=None):
    """Convenience: render analysis_summary dict to AI-readable text.

    Args:
        summary:   analysis_summary/v1 dict
        options:   optional renderer options
        trend_ai:  optional trend_ai dict; enriches driver blocks with
                   per-period detail when provided.
    """
    return AnalysisSummaryRenderer(options).render(summary, trend_ai=trend_ai)


__all__ = [
    "MODULE_VERSION",
    "SCHEMA_VERSION",
    "BLOCK_ORDER",
    "DEFAULT_OPTIONS",
    "AnalysisSummaryRenderer",
    "render_analysis_summary",
]
