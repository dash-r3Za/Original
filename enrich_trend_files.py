#!/usr/bin/env python3
"""enrich_trend_files.py — Phase A+ cross-symbol enrichment of trend_ai files.

Reads all *_trend_ai.json in a folder, groups periods by period_key,
runs PeerEngine (global + sector) across symbols at each period, and
injects peer_context + peer_diagnostic into every period. Then recomputes
decision_features.f5 / f6 and decision_state_machine. Finally computes a
per-file sector_rank_trajectory across the file's periods.

Pure projection: does NOT touch the pipeline. Safe to run repeatedly.

Usage:
    python enrich_trend_files.py --dir ./trend_ai
    python enrich_trend_files.py --dir ./trend_ai --dry-run
    python enrich_trend_files.py --dir ./trend_ai --min-peers 3 --min-sector-peers 3
"""
import argparse
import json
import math
import os
import sys
from collections import defaultdict

MODULE_VERSION = "v1.4.0"  # app17: B-08 (atomic write)

_MODULES = ("profitability", "growth", "valuation",
            "financial_health", "momentum")
_FLAT_THRESHOLD = 0.05


def _extract_period_key(period):
    if not isinstance(period, dict):
        return None
    pk = period.get("period")
    return pk if isinstance(pk, str) and pk.strip() else None


def _extract_symbol(period):
    if not isinstance(period, dict):
        return None
    md = period.get("metadata") or {}
    s = md.get("symbol")
    if isinstance(s, str) and s.strip():
        return s.strip()
    return None


def _extract_score(period):
    hl = period.get("headline") or {}
    v = hl.get("final_score")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return None


def _extract_modules(period):
    ms = period.get("module_scores") or {}
    out = {}
    for mod in _MODULES:
        entry = ms.get(mod)
        if isinstance(entry, dict):
            s = entry.get("score")
            out[mod] = float(s) if isinstance(s, (int, float)) and not isinstance(s, bool) else None
        else:
            out[mod] = None
    return out


def _extract_risk(period):
    r = period.get("risk") or {}
    s = r.get("score")
    if isinstance(s, (int, float)) and not isinstance(s, bool):
        return float(s)
    return None


def _extract_industry(period):
    ir = period.get("industry_resolution") or {}
    if not isinstance(ir, dict):
        return None
    if ir.get("source") != "industry":
        return None
    k = ir.get("industry_key")
    if isinstance(k, str) and k.strip():
        return k.strip()
    return None


def _period_to_peer_input(period):
    """Build a PeerEngine-compatible dict from a Mode+ period."""
    sym = _extract_symbol(period)
    score = _extract_score(period)
    if not sym or score is None:
        return None
    return {
        "status": "ok",
        "metadata": {"symbol": sym},
        "final_decision": {"final_score_canonical": score},
        "module_scores": _extract_modules(period),
        "risk_payload": {"fundamental": {"score": _extract_risk(period)}},
        "industry_resolution": period.get("industry_resolution") or {},
    }


def _compute_period_peers(period_group, min_peers, min_sector_peers):
    from peer_engine import PeerEngine
    inputs = []
    for p in period_group:
        inp = _period_to_peer_input(p)
        if inp is not None:
            inputs.append(inp)
    if not inputs:
        return {}
    engine = PeerEngine(
        min_peers=min_peers,
        config={"min_sector_peers": min_sector_peers},
    )
    return engine.compute(inputs)


def _recompute_decision_for_period(period, peer_ctx, rules, sector_traj=None):
    from decision_engine import compute_decision_state

    df = period.get("decision_features")
    if not isinstance(df, dict):
        df = {}
    _overall = (peer_ctx.get("overall") or {}) if isinstance(peer_ctx, dict) else {}
    _pct = _overall.get("percentile")
    if isinstance(_pct, (int, float)) and not isinstance(_pct, bool):
        df["f5_global_percentile"] = float(_pct)
    else:
        df["f5_global_percentile"] = None

    _sec = (peer_ctx.get("sector") or {}) if isinstance(peer_ctx, dict) else {}
    if isinstance(_sec, dict) and _sec.get("available"):
        _sp = (_sec.get("overall") or {}).get("percentile")
        if isinstance(_sp, (int, float)) and not isinstance(_sp, bool):
            df["f6_sector_percentile"] = float(_sp)
        else:
            df["f6_sector_percentile"] = None
    else:
        df["f6_sector_percentile"] = None

    period["decision_features"] = df

    # app41: extract trajectory-derived decision features (parity with
    # decision_features.extract_features at runtime)
    if isinstance(sector_traj, dict):
        _mc41 = sector_traj.get("model_compatibility")
        if isinstance(_mc41, str) and _mc41:
            df["f17_model_compatibility"] = _mc41
        _rel41 = sector_traj.get("reliability_status")
        if isinstance(_rel41, str) and _rel41:
            df["f14_reliability_status"] = _rel41
        period["decision_features"] = df

    if not rules:
        return
    try:
        res = compute_decision_state(df, rules)
        if hasattr(res, "to_dict"):
            d = res.to_dict()
            d["status"] = "computed"
            d["_enriched_by"] = "enrich_trend_files"
            period["decision_state_machine"] = d
    except Exception:
        pass


def _build_sector_trajectory(periods, industry_key):
    """app22: canonical wrapper around build_trajectory_from_peer_series.

    Replaces the local implementation to guarantee the enrichment path
    produces the SAME trajectory semantics as the runtime path.
    """
    from relative_trend_engine import build_trajectory_from_peer_series
    return build_trajectory_from_peer_series(
        symbol=None,
        industry_key=industry_key,
        periods=periods,
        scope="sector",
        window_size=5,
        min_universe=5,
    )


def _load_files(folder):
    files = []
    for fn in sorted(os.listdir(folder)):
        if not fn.endswith("_trend_ai.json"):
            continue
        path = os.path.join(folder, fn)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            print(f"  skip {fn}: {e}")
            continue
        files.append((path, fn, data))
    # A-08: deterministic cross-OS sort by content symbol.
    def _sort_key(_item):
        _p, _f, _d = _item
        _s = ""
        if isinstance(_d, dict):
            _sx = _d.get("symbol")
            if isinstance(_sx, str) and _sx.strip():
                _s = _sx.strip()
        if not _s:
            _s = _f
        return _s.casefold()
    files.sort(key=_sort_key)
    return files


def main(argv=None):
    parser = argparse.ArgumentParser(prog="enrich_trend_files")
    parser.add_argument("--dir", required=True)
    parser.add_argument("--min-peers", type=int, default=3)
    parser.add_argument("--min-sector-peers", type=int, default=3)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    print(f"enrich_trend_files {MODULE_VERSION}")
    print(f"  dir: {args.dir}")

    if not os.path.isdir(args.dir):
        print(f"\u274c directory not found: {args.dir}")
        return 2

    files = _load_files(args.dir)
    print(f"  files loaded: {len(files)}")
    if not files:
        return 1

    rules = []
    try:
        from core_base import ConfigManager
        cfg = ConfigManager.get_instance()
        rules = cfg.get("decision_engine", "rules", default=[]) or []
    except Exception as e:
        print(f"  \u26a0\ufe0f rules load failed: {e}")

    period_groups = defaultdict(list)
    for _, _, data in files:
        for p in (data.get("periods") or []):
            if not isinstance(p, dict):
                continue
            pk = _extract_period_key(p)
            if pk:
                period_groups[pk].append(p)

    # Enforce the one-symbol/one-period rule before peer ranking. If a symbol
    # appears twice at the same M, exclude all its duplicates for that M;
    # never let the peer engine count it twice or choose an arbitrary winner.
    duplicate_symbol_periods = []
    for _pk, _group in list(period_groups.items()):
        _by_symbol = defaultdict(list)
        for _period in _group:
            _sym = _extract_symbol(_period)
            if _sym:
                _by_symbol[_sym].append(_period)
        _dups = {sym for sym, items in _by_symbol.items() if len(items) > 1}
        if _dups:
            duplicate_symbol_periods.extend(
                {"symbol": sym, "period": _pk, "reason": "duplicate_symbol_period"}
                for sym in sorted(_dups)
            )
            period_groups[_pk] = [p for p in _group if _extract_symbol(p) not in _dups]

    duplicate_pairs = {
        (str(item.get("symbol", "")).upper(), item.get("period"))
        for item in duplicate_symbol_periods
    }
    print(f"  period_groups: {dict((k, len(v)) for k, v in period_groups.items())}")
    if duplicate_symbol_periods:
        print(f"  duplicate_symbol_periods_rejected: {len(duplicate_symbol_periods)}")

    peer_maps = {}
    for pk, group in sorted(period_groups.items()):
        ctx_map = _compute_period_peers(group, args.min_peers, args.min_sector_peers)
        peer_maps[pk] = ctx_map
        _sec_ok = sum(
            1 for c in ctx_map.values()
            if isinstance(c, dict) and (c.get("sector") or {}).get("available")
        )
        print(f"  [{pk}] peers={len(ctx_map)}, sector_available={_sec_ok}")

    # Phase I step 2 (app119): compute f2 / f7 / f14 / f15 from history
    symbol_history = {}
    for _path, _fn, _data in files:
        _periods_sorted = sorted(
            _data.get("periods") or [],
            key=lambda p: int(_extract_period_key(p)[1:])
            if _extract_period_key(p) and _extract_period_key(p).startswith("M")
            and _extract_period_key(p)[1:].isdigit() else 10**9,
        )
        for _p in _periods_sorted:
            _pk = _extract_period_key(_p)
            _sym = _extract_symbol(_p)
            if not _pk or not _sym:
                continue
            if (_sym.upper(), _pk) in duplicate_pairs:
                _p["m_axis_integrity_status"] = "DUPLICATE_REJECTED"
                continue
            _ctx = peer_maps.get(_pk, {}).get(_sym)
            if not _ctx:
                continue
            _overall = _ctx.get("overall") or {}
            _sec = _ctx.get("sector") or {}
            _sec_overall = _sec.get("overall") or {}
            _pct_global = _overall.get("percentile")
            _pct_sector = None
            if _sec.get("available") and _sec_overall.get("percentile") is not None:
                _pct_sector = _sec_overall.get("percentile")
            symbol_history.setdefault(_sym, []).append({
                "period_key": _pk,
                "score": _extract_score(_p),
                "rank": (_overall.get("rank_in_session") if _overall.get("rank_in_session") is not None else _overall.get("rank")),
                "percentile": _pct_sector if _pct_sector is not None else _pct_global,
                "pct_global": _pct_global,
                "pct_sector": _pct_sector,
                "period_ref": _p,
            })

    _feat_injected = 0
    for _sym, _hist in symbol_history.items():
        _hist.sort(key=lambda h: int(h["period_key"][1:]))
        for _i, _h in enumerate(_hist):
            _feats = {}
            if (_i > 0
                    and _h["rank"] is not None
                    and _hist[_i - 1]["rank"] is not None):
                _feats["f7_rank_delta"] = int(_hist[_i - 1]["rank"] - _h["rank"])
            _wstart = max(0, _i - 4)
            _window_len9 = _i - _wstart + 1
            _pcts_sec9 = [_hist[_j].get("pct_sector")
                          for _j in range(_wstart, _i + 1)
                          if _hist[_j].get("pct_sector") is not None]
            _pcts_glob9 = [_hist[_j].get("pct_global")
                           for _j in range(_wstart, _i + 1)
                           if _hist[_j].get("pct_global") is not None]
            # app40: explicit scope tracking for f14
            if len(_pcts_sec9) == _window_len9 and len(_pcts_sec9) >= 2:
                _sub_pcts = _pcts_sec9
                _f14_scope = "sector"
            elif len(_pcts_glob9) >= 2:
                _sub_pcts = _pcts_glob9
                _f14_scope = "global_fallback"
            else:
                _sub_pcts = []
                _f14_scope = "unavailable"
            _rel12 = "UNUSABLE"
            if len(_sub_pcts) >= 2:
                from relative_trend_engine import RelativeTrendEngine as _RTE12
                # app23: real universe adequacy from period_ref sector data
                _us23 = []
                for _j23 in range(_wstart, _i + 1):
                    _pref23 = _hist[_j23].get("period_ref") or {}
                    _pc23 = (_pref23.get("peer_diagnostic")
                             or _pref23.get("peer_context") or {})
                    _sec23 = _pc23.get("sector") or {}
                    if isinstance(_sec23, dict) and _sec23.get("available"):
                        _u23 = _sec23.get("universe_size")
                        if isinstance(_u23, int) and not isinstance(_u23, bool):
                            _us23.append(_u23)
                _univ_ok23 = bool(_us23) and min(_us23) >= 5
                _rel12 = _RTE12._compute_reliability_status(
                    n_obs=len(_sub_pcts),
                    window_size=5,
                    universe_adequate=_univ_ok23,
                )
            # app40: always record scope for audit trail
            _feats["f14_trajectory_scope"] = _f14_scope
            if _f14_scope == "global_fallback":
                _feats["f14_fallback_note"] = (
                    "sector track insufficient for window; "
                    "global percentile used as fallback"
                )
            if len(_sub_pcts) >= 2 and _rel12 in ("FULL", "DEGRADED"):
                _deltas = [_sub_pcts[_k + 1] - _sub_pcts[_k]
                           for _k in range(len(_sub_pcts) - 1)]
                _mean_d = sum(_deltas) / len(_deltas)
                _score_t = 50.0 + 50.0 * math.tanh(_mean_d * 3.0)
                _feats["f14_trajectory_score"] = round(_score_t, 2)
                _feats["f15_trajectory_pattern"] = "".join(
                    "\u25b2" if _d > 0.05
                    else ("\u25bc" if _d < -0.05 else "\u2501")
                    for _d in _deltas
                )
            _sub_scores = [_hist[_j]["score"] for _j in range(_wstart, _i + 1)
                           if _hist[_j]["score"] is not None]
            if len(_sub_scores) >= 2:
                from trend_engine import _slope as _canonical_slope
                _sl10 = _canonical_slope(
                    list(range(len(_sub_scores))), _sub_scores
                )
                if _sl10 is not None:
                    _feats["f2_abs_trend_slope"] = round(_sl10, 4)
            _df = _h["period_ref"].get("decision_features")
            if not isinstance(_df, dict):
                _df = {}
            _df.update(_feats)
            _h["period_ref"]["decision_features"] = _df
            _feat_injected += 1
    print(f"  feature injection: {_feat_injected} periods")

    # app6: F13 sector rank delta injection (per-period, sign-aligned)
    _f13_injected = 0
    for _path6, _fn6, _data6 in files:
        _periods6 = _data6.get("periods") or []
        if not isinstance(_periods6, list):
            continue
        try:
            _periods6 = sorted(
                _periods6,
                key=lambda _p6: _p6.get("period", "") if isinstance(_p6, dict) else "",
            )
            _data6["periods"] = _periods6
        except Exception:
            pass
        # A-04: keyed by symbol -> (last_rank, is_adjacent)
        _prev_srank6 = {}
        for _p6 in _periods6:
            if not isinstance(_p6, dict):
                continue
            _pc6 = _p6.get("peer_context") or _p6.get("peer_diagnostic")
            _srank6 = None
            if isinstance(_pc6, dict):
                _sec6 = _pc6.get("sector") or {}
                if isinstance(_sec6, dict) and _sec6.get("available"):
                    _sov6 = _sec6.get("overall") or {}
                    _r6 = (_sov6.get("rank_in_session") if _sov6.get("rank_in_session") is not None else _sov6.get("rank"))
                    if isinstance(_r6, int):
                        _srank6 = _r6
            _df6 = _p6.get("decision_features")
            if not isinstance(_df6, dict):
                _df6 = {}
            _sym28 = ((_p6.get("metadata") or {}).get("symbol")
                      or _data6.get("symbol") or "__default__")
            # A-04: delta فقط وقتی که دوره‌ی بلافاصله قبلی srank داشته.
            _prev_tuple = _prev_srank6.get(_sym28)
            _prev_rank28 = _prev_tuple[0] if _prev_tuple else None
            _prev_adjacent28 = _prev_tuple[1] if _prev_tuple else False
            if (_prev_adjacent28 and _prev_rank28 is not None
                    and _srank6 is not None):
                # RANK_DELTA_SIGN contract (app9):
                #   f13 = prev_rank - current_rank (positive = improvement).
                _df6["f13_sector_rank_delta"] = int(_prev_rank28 - _srank6)
            else:
                _df6["f13_sector_rank_delta"] = None
            _p6["decision_features"] = _df6
            _prev_srank6[_sym28] = (_srank6, _srank6 is not None)
            _f13_injected += 1
    print(f"  f13 injection: {_f13_injected} periods")

    total_injected = 0
    total_recomputed = 0
    for path, fn, data in files:
        periods = data.get("periods") or []
        # app49: use LATEST industry; filter periods to matching only
        industry_key = None
        for p in reversed(periods):
            if isinstance(p, dict):
                _ind49 = _extract_industry(p)
                if _ind49:
                    industry_key = _ind49
                    break
        _periods_for_traj_49 = [
            p for p in periods
            if isinstance(p, dict)
            and _extract_industry(p) == industry_key
            and (_extract_symbol(p) or "").upper() != ""
            and ((_extract_symbol(p) or "").upper(), _extract_period_key(p)) not in duplicate_pairs
        ]
        if not _periods_for_traj_49:
            _periods_for_traj_49 = list(periods)

        # app42: pass 1 - inject peer_context for all periods
        for p in periods:
            if not isinstance(p, dict):
                continue
            pk = _extract_period_key(p)
            sym = _extract_symbol(p)
            if not pk or not sym:
                continue
            if (sym.upper(), pk) in duplicate_pairs:
                p["m_axis_integrity_status"] = "DUPLICATE_REJECTED"
                continue
            ctx = peer_maps.get(pk, {}).get(sym)
            if ctx is None:
                continue
            p["peer_context"] = ctx
            p["peer_diagnostic"] = ctx
            total_injected += 1

        # app42: trajectory BEFORE decision recompute (was after)
        data["m_axis_integrity"] = {
            "contract": "M1..M999_SHARED_ORDINAL",
            "duplicate_symbol_periods_rejected": [
                item for item in duplicate_symbol_periods
                if item.get("symbol", "").upper() == str(data.get("symbol", "")).upper()
            ],
            "duplicate_policy": "reject_all_duplicates_for_symbol_period",
        }
        data["sector_rank_trajectory"] = _build_sector_trajectory(
            _periods_for_traj_49, industry_key)
        _sec_traj_42 = data["sector_rank_trajectory"]

        # app42: pass 2 - recompute decisions WITH sector_traj
        if rules:
            for p in periods:
                if not isinstance(p, dict):
                    continue
                if p.get("m_axis_integrity_status") == "DUPLICATE_REJECTED":
                    continue
                ctx = p.get("peer_context") or p.get("peer_diagnostic")
                if ctx is None:
                    continue
                _recompute_decision_for_period(p, ctx, rules,
                                               sector_traj=_sec_traj_42)
                total_recomputed += 1

        if not args.dry_run:
            # B-08 (app17): atomic write via tempfile + os.replace
            try:
                import tempfile as _tf17
                _dir17 = os.path.dirname(path) or "."
                _fd17, _tmp17 = _tf17.mkstemp(
                    dir=_dir17, prefix=".trend_", suffix=".json.tmp"
                )
                try:
                    with os.fdopen(_fd17, "w", encoding="utf-8") as f:
                        json.dump(data, f, ensure_ascii=False, indent=2)
                    os.replace(_tmp17, path)
                except Exception:
                    try:
                        os.unlink(_tmp17)
                    except Exception:
                        pass
                    raise
            except Exception as e:
                print(f"  \u274c write failed {fn}: {e}")

    print()
    print(f"  injected: {total_injected}")
    print(f"  recomputed_decision: {total_recomputed}")
    if args.dry_run:
        print("  (dry-run \u2014 no files saved)")
    else:
        print("  \u2705 all files saved")
    return 0


if __name__ == "__main__":
    sys.exit(main())
