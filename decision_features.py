# decision_features.py (v1.1.0 – Phase 10 Step 1)
"""
Decision Features — F-1..F-12 extraction from canonical L1.

P0-1: No decision may be derived directly from raw rank/score.
Features form the ONLY interface between computation and decision.

Pure extraction. No persistence. Non-fatal. Never raises.
"""

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, Optional

MODULE_VERSION = "v1.1.0"  # GAP-04: D-2 confidences consumed
SCHEMA_VERSION = "decision_features/v1"

# P37 (F-3): minimum universe size for f5/f6 to be trustworthy.
MIN_PEER_UNIVERSE = 3


@dataclass
class DecisionFeatures:
    # F-1..F-12
    f1_current_score: Optional[float] = None
    f2_abs_trend_slope: Optional[float] = None
    f3_abs_trend_acceleration: Optional[float] = None
    f4_trend_consistency: Optional[float] = None
    f5_global_percentile: Optional[float] = None
    f6_sector_percentile: Optional[float] = None
    f7_rank_delta: Optional[int] = None
    f8_rank_slope: Optional[float] = None
    f9_industry_context: Optional[str] = None
    f10_risk_level: Optional[str] = None
    f11_data_quality_score: Optional[float] = None
    # GAP-04 / DECISION_SEMANTICS §C.4: D-2 confidences.
    # These are decision-relevant (see register GAP-04).
    f11a_data_confidence: Optional[float] = None
    f11b_model_confidence: Optional[float] = None
    f11c_decision_confidence: Optional[float] = None
    # Source indicator for the composite f11:
    #   "d2_weighted_mean"       — combined from f11a/f11b/f11c
    #   "d2_missing_kept_legacy" — some D-2 fields absent
    #   "legacy"                 — only legacy data_trust available
    f11_composite_source: Optional[str] = None
    f12_audit_status: Optional[str] = None

    # F-13 (Phase B, app110): sector rank delta from sector_rank_trajectory
    f13_sector_rank_delta: Optional[int] = None

    # F-14/F-15 (Phase H, app117): multi-period rank trajectory
    #   f14_trajectory_score : 0..100 (0 = strong downtrend, 50 = flat,
    #                          100 = strong uptrend) — hybrid decision signal
    #   f15_trajectory_pattern : ▲▼▲▼ string (n-1 arrows)
    f14_trajectory_score: Optional[float] = None
    f15_trajectory_pattern: Optional[str] = None

    # app15: trajectory reliability status (FULL/DEGRADED/WEAK/UNUSABLE).
    # Set regardless of whether F14 is gated out, enabling audit trace.
    f14_reliability_status: Optional[str] = None

    # app58: trajectory scope (global / sector / global_fallback)
    f14_trajectory_scope: Optional[str] = None

    # app25: comparison integrity + model compatibility traces.
    f16_comparison_integrity: Optional[str] = None
    f17_model_compatibility: Optional[str] = None

    # metadata
    symbol: Optional[str] = None
    schema_version: str = SCHEMA_VERSION
    module_version: str = MODULE_VERSION
    errors: list = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _f(v) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        out = float(v)
    except (TypeError, ValueError):
        return None
    if out != out or abs(out) == float("inf"):
        return None
    return out


def extract_features(result: Dict[str, Any]) -> DecisionFeatures:
    """Extract F-1..F-12 from canonical L1. Non-fatal."""
    out = DecisionFeatures()

    if not isinstance(result, dict):
        out.errors.append("result is not a dict")
        return out

    try:
        meta = result.get("metadata") or {}
        out.symbol = meta.get("symbol")
    except Exception as e:
        out.errors.append(f"symbol: {type(e).__name__}")

    # F-1: current_score
    try:
        fd = result.get("final_decision") or {}
        out.f1_current_score = _f(fd.get("final_score_canonical"))
    except Exception as e:
        out.errors.append(f"f1: {type(e).__name__}")

    # F-2, F-3, F-4: from trend
    try:
        tr = result.get("trend") or {}
        out.f2_abs_trend_slope = _f(tr.get("score_slope"))
        out.f3_abs_trend_acceleration = _f(tr.get("acceleration"))
        out.f4_trend_consistency = _f(tr.get("consistency_score"))
    except Exception as e:
        out.errors.append(f"f2-f4: {type(e).__name__}")

    # F-5, F-6, F-7, F-8: from rank_trajectory + peer_context
    try:
        rt = result.get("rank_trajectory") or {}
        pd = result.get("peer_diagnostic") or {}

        if isinstance(pd, dict) and pd.get("available"):
            # GAP-05 FIX: enforce MIN_PEER_UNIVERSE for f5/f6.
            # Degenerate universes (size 1-2) produce percentile=1.0
            # structurally. Downstream rules (buy_sector_leader,
            # buy_sector_trending) misread this as "top of sector".
            _us = pd.get("universe_size")
            _univ_ok = (
                isinstance(_us, int)
                and not isinstance(_us, bool)
                and _us >= MIN_PEER_UNIVERSE
            )
            if not _univ_ok:
                out.f5_global_percentile = None
                out.f6_sector_percentile = None
            else:
                overall = pd.get("overall") or {}
                out.f5_global_percentile = _f(overall.get("percentile"))
                by_mod = pd.get("by_module") or {}
                _ind = None
                ir = result.get("industry_resolution") or {}
                if isinstance(ir, dict):
                    _ind = ir.get("industry_key")
                # Phase A3: f6 from sector.percentile (NOT a copy of f5).
                _sector = pd.get("sector") or {}
                if isinstance(_sector, dict) and _sector.get("available"):
                    _sec_us = _sector.get("universe_size")
                    if (not isinstance(_sec_us, int)
                            or isinstance(_sec_us, bool)
                            or _sec_us < MIN_PEER_UNIVERSE):
                        out.f6_sector_percentile = None
                    else:
                        _sec_overall = _sector.get("overall") or {}
                        out.f6_sector_percentile = _f(_sec_overall.get("percentile"))
                else:
                    out.f6_sector_percentile = None

        out.f7_rank_delta = rt.get("rank_delta")
        if isinstance(out.f7_rank_delta, bool) or not isinstance(out.f7_rank_delta, int):
            _rd = _f(rt.get("rank_delta"))
            out.f7_rank_delta = int(_rd) if _rd is not None else None
        out.f8_rank_slope = _f(rt.get("rank_slope"))
    except Exception as e:
        out.errors.append(f"f5-f8: {type(e).__name__}")

    # F-9: industry_context
    try:
        ir = result.get("industry_resolution") or {}
        if isinstance(ir, dict):
            out.f9_industry_context = ir.get("industry_key")
    except Exception as e:
        out.errors.append(f"f9: {type(e).__name__}")

    # F-10: risk_level
    try:
        rp = result.get("risk_payload") or {}
        fund = rp.get("fundamental") or {}
        lvl = fund.get("level")
        if lvl is None:
            r = result.get("risk") or {}
            lvl = r.get("risk_level")
        if isinstance(lvl, str):
            out.f10_risk_level = lvl.strip().lower()
    except Exception as e:
        out.errors.append(f"f10: {type(e).__name__}")

    # F-11: data_quality_score (legacy: from confidence_breakdown.data_trust)
    try:
        conf = result.get("confidence") or {}
        bd = conf.get("confidence_breakdown") or {}
        out.f11_data_quality_score = _f(bd.get("data_trust"))
        if out.f11_data_quality_score is None:
            out.f11_data_quality_score = _f(conf.get("data_trust"))
        if out.f11_data_quality_score is not None:
            out.f11_composite_source = "legacy"
    except Exception as e:
        out.errors.append(f"f11: {type(e).__name__}")

    # F-11 D-2 composite (GAP-04, DECISION_SEMANTICS §C.4).
    # Reads the three decision-relevant D-2 confidences that pipeline
    # now emits on result["decision_confidence"].
    try:
        dc = result.get("decision_confidence") or {}
        _d2_data = _f(dc.get("data_confidence"))
        _d2_model = _f(dc.get("model_confidence"))
        _d2_dec = _f(dc.get("decision_confidence"))
        if _d2_data is not None:
            out.f11a_data_confidence = _d2_data
        if _d2_model is not None:
            out.f11b_model_confidence = _d2_model
        if _d2_dec is not None:
            out.f11c_decision_confidence = _d2_dec
        if (_d2_data is not None and _d2_model is not None
                and _d2_dec is not None):
            _vals = [_d2_data, _d2_model, _d2_dec]
            # Scale heuristic: if all values <= 1.0, assume 0..1 scale
            # (D-2 confidence convention matching conviction); scale by 100
            # to match legacy f11 which is 0..100.
            if max(_vals) <= 1.0:
                _scale = 100.0
            else:
                _scale = 1.0
            _composite = (_scale * _d2_data * 0.5
                          + _scale * _d2_model * 0.3
                          + _scale * _d2_dec * 0.2)
            out.f11_data_quality_score = round(_composite, 4)
            out.f11_composite_source = "d2_weighted_mean"
        elif out.f11_composite_source is None:
            out.f11_composite_source = "d2_missing_kept_legacy"
    except Exception as e:
        out.errors.append(f"f11_d2: {type(e).__name__}")

    # F-12: audit_status
    # Phase 10 app68 + Phase 14 app87:
    #   Source 1: runtime_evidence.summary.decision_finalized.decision_usable
    #   Source 2 (fallback): final_decision.decision_usable
    #   Empty result → None
    try:
        _usable = None
        rp = result.get("runtime_evidence")
        if isinstance(rp, dict):
            summary = rp.get("summary")
            if isinstance(summary, dict):
                df = summary.get("decision_finalized")
                if isinstance(df, dict):
                    _u = df.get("decision_usable")
                    if isinstance(_u, bool):
                        _usable = _u
        if _usable is None:
            fd = result.get("final_decision")
            if isinstance(fd, dict):
                _u = fd.get("decision_usable")
                if isinstance(_u, bool):
                    _usable = _u
        if _usable is True:
            out.f12_audit_status = "PASS"
        elif _usable is False:
            out.f12_audit_status = "UNVERIFIED"
        # else: remains None (data truly unavailable)
    except Exception as e:
        out.errors.append(f"f12: {type(e).__name__}")

    # F-13 (Phase B, app110): sector_rank_delta
    #   Source: result["sector_rank_trajectory"]["rank_delta"]
    #   Only when status == "computed". Otherwise None.
    try:
        _srt = result.get("sector_rank_trajectory")
        if isinstance(_srt, dict) and _srt.get("status") == "computed":
            _rd = _srt.get("rank_delta")
            if isinstance(_rd, bool):
                pass  # reject bool
            elif isinstance(_rd, int):
                out.f13_sector_rank_delta = _rd
            elif isinstance(_rd, (float,)) and float(_rd).is_integer():
                out.f13_sector_rank_delta = int(_rd)
    except Exception as e:
        out.errors.append(f"f13: {type(e).__name__}")

    # F-14/F-15 (Phase H, app117): multi-period rank trajectory
    #   Prefer sector trajectory if available, else global trajectory.
    #   Both come from *_rank_trajectory dicts in L1 result.
    try:
        _sector_traj = result.get("sector_rank_trajectory")
        _global_traj = result.get("rank_trajectory")
        _chosen = None
        for _cand in (_sector_traj, _global_traj):
            if (isinstance(_cand, dict)
                    and _cand.get("status") == "computed"
                    and _cand.get("n_obs", 0) >= 2):
                _chosen = _cand
                break
        if _chosen is not None:
            _rel = _chosen.get("reliability_status", "UNUSABLE")
            out.f14_reliability_status = _rel
            # app58: record scope for audit
            _scope58 = _chosen.get("scope")
            if isinstance(_scope58, str) and _scope58:
                out.f14_trajectory_scope = _scope58
            if _rel in ("FULL", "DEGRADED"):
                _ts = _chosen.get("direction_score")
                if isinstance(_ts, (int, float)) and not isinstance(_ts, bool):
                    out.f14_trajectory_score = float(_ts)
                _pat = _chosen.get("pattern")
                if isinstance(_pat, str) and _pat:
                    out.f15_trajectory_pattern = _pat
            else:
                out.errors.append(
                    f"f14_f15: gated_out reliability_status={_rel}"
                )
    except Exception as e:
        out.errors.append(f"f14_f15: {type(e).__name__}")

    # app25: extract comparison_integrity status (f16)
    try:
        _ci = result.get("comparison_integrity")
        if isinstance(_ci, dict):
            _s = _ci.get("status")
            if isinstance(_s, str) and _s:
                out.f16_comparison_integrity = _s
    except Exception as e:
        out.errors.append(f"f16: {type(e).__name__}")

    # app25: extract model_compatibility (f17)
    try:
        _mc_val = None
        for _k in ("sector_rank_trajectory", "rank_trajectory"):
            _c = result.get(_k)
            if isinstance(_c, dict) and _c.get("status") == "computed":
                _m = _c.get("model_compatibility")
                if isinstance(_m, str) and _m:
                    _mc_val = _m
                    break
        if _mc_val is not None:
            out.f17_model_compatibility = _mc_val
    except Exception as e:
        out.errors.append(f"f17: {type(e).__name__}")

    return out


def update_features_with_peer(features_dict, result_dict):
    """Phase 14 app89: after peer enrichment, populate f5/f6.

    Called by orchestrator.analyze_portfolio_with_peer after
    peer_diagnostic is attached. Mutates features_dict in place
    and returns it (for chaining). Never raises.
    """
    if not isinstance(features_dict, dict):
        return features_dict
    if not isinstance(result_dict, dict):
        return features_dict
    try:
        pd = result_dict.get("peer_diagnostic")
        if not isinstance(pd, dict):
            return features_dict
        if not pd.get("available"):
            return features_dict

        # P37 (F-3): require minimum universe before trusting
        # percentile. universe_size < MIN_PEER_UNIVERSE makes
        # percentile structurally 1.0 (rank=1, total=1) and can
        # trigger buy_sector_leader incorrectly.
        _us = pd.get("universe_size")
        if not isinstance(_us, int) or _us < MIN_PEER_UNIVERSE:
            features_dict["f5_global_percentile"] = None
            features_dict["f6_sector_percentile"] = None
            return features_dict

        overall = pd.get("overall")
        if not isinstance(overall, dict):
            return features_dict
        pct = _f(overall.get("percentile"))
        if pct is not None:
            features_dict["f5_global_percentile"] = pct
        # Phase A3: f6 from sector.percentile (NOT a copy of f5).
        _sector = pd.get("sector") or {}
        if isinstance(_sector, dict) and _sector.get("available"):
            _sec_us = _sector.get("universe_size")
            if not isinstance(_sec_us, int) or _sec_us < MIN_PEER_UNIVERSE:
                features_dict["f6_sector_percentile"] = None
            else:
                _sec_overall = _sector.get("overall") or {}
                features_dict["f6_sector_percentile"] = _f(
                    _sec_overall.get("percentile")
                )
        else:
            features_dict["f6_sector_percentile"] = None
    except Exception:
        pass
    return features_dict


__all__ = [
    "MODULE_VERSION",
    "SCHEMA_VERSION",
    "DecisionFeatures",
    "extract_features",
    "update_features_with_peer",
]
