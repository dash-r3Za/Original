# peer_engine.py
# PHASE 66-P: Peer Comparison Engine
#
# Given a list of L1 reports (from orchestrator.analyze_single),
# compute cross-stock relative statistics and produce per-symbol
# peer_context dicts. This module has no GUI/pipeline dependency.
#
# Contract:
#   - Reads canonical L1 fields plus explicit period/source evidence.
#   - Never recomputes score or risk.
#   - Returns diagnostic-only contexts; never grants official rank authority.
#   - Exposes evidence comparability separately from computed peer statistics.

from typing import List, Dict, Any, Optional
from datetime import datetime, timezone
import statistics
import math
import unicodedata

MODULE_VERSION = 'v1.9.0-B2.10-PERIOD-GROUP-COMMON-WEIGHT'  # Patch16: explicit period/source evidence diagnostics

MODULES = [
    'profitability', 'growth', 'valuation',
    'financial_health', 'momentum',
]


def _finite_number(value):
    """Return a finite float, rejecting bools and conversion overflow."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None



def _extract_peer_period_evidence(result):
    """Read explicit period/source evidence without inferring identity."""
    if not isinstance(result, dict):
        return {"status": "RESTRICTED", "reason": "input_not_dict"}
    candidates = []
    for key in ("data_evidence", "period_identity", "source_period_identity"):
        value = result.get(key)
        if isinstance(value, dict):
            candidates.append(value)
    metadata = result.get("metadata")
    if isinstance(metadata, dict):
        for key in ("data_evidence", "period_identity", "source_period_identity"):
            value = metadata.get(key)
            if isinstance(value, dict):
                candidates.append(value)
    input_data = result.get("input_data")
    if isinstance(input_data, dict):
        value = input_data.get("period_identity")
        if isinstance(value, dict):
            candidates.append(value)
    for evidence in candidates:
        period_key = evidence.get("period_key") or evidence.get("financial_period_key")
        period_end = evidence.get("period_end") or evidence.get("period_end_date")
        source_ref = evidence.get("source_ref") or evidence.get("source_id")
        status = str(evidence.get("status", "")).upper()
        authenticity = str(evidence.get("source_authenticity_status", "")).upper()
        if (isinstance(period_key, str)
                and __import__("re").fullmatch(r"M[1-9][0-9]{0,2}", period_key)
                and isinstance(period_end, str)
                and _valid_iso_date(period_end)
                and isinstance(source_ref, str) and source_ref.strip()
                and status in {"VERIFIED", "PASS", "VERIFIED_WITH_EVIDENCE"}
                and authenticity in {"VERIFIED", "PASS", "ATTESTED"}):
            return {"status": "PASS", "period_key": period_key,
                    "period_end": period_end, "source_ref": source_ref.strip()}
    # B2.10: an explicit ordinal input label is sufficient for partitioning
    # peer groups, but not for granting verified ranking authority.
    if isinstance(input_data, dict):
        observed_key = input_data.get("period_key") or input_data.get("period_label")
        if isinstance(observed_key, str) and __import__("re").fullmatch(r"M[1-9][0-9]{0,2}", observed_key):
            return {"status": "OBSERVED_UNVERIFIED", "period_key": observed_key,
                    "reason": "ordinal_period_label_present_without_source_attestation"}
    return {"status": "RESTRICTED", "reason": "missing_or_unverified_period_source_evidence"}


def _valid_iso_date(value):
    if not isinstance(value, str) or not value:
        return False
    try:
        from datetime import date
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def _peer_data_evidence_gate(entries):
    """Assess batch comparability; never changes calculated peer statistics."""
    failures = []
    verified = []
    for entry in entries:
        evidence = entry.get("period_evidence") or {}
        if evidence.get("status") != "PASS":
            failures.append({"symbol": entry.get("symbol"),
                             "reason": evidence.get("reason", "evidence_not_verified")})
        else:
            verified.append((entry.get("symbol"), evidence.get("period_key"),
                             evidence.get("period_end")))
    period_keys = {item[1] for item in verified}
    period_ends = {item[2] for item in verified}
    if len(verified) != len(entries):
        status = "RESTRICTED"
    elif len(period_keys) != 1 or len(period_ends) != 1:
        status = "RESTRICTED"
        failures.append({"reason": "peer_period_identity_mismatch"})
    else:
        status = "PASS"
    return {"status": status, "symbols_checked": len(entries),
            "verified_symbols": len(verified),
            "common_period_key": next(iter(period_keys)) if len(period_keys) == 1 else None,
            "common_period_end": next(iter(period_ends)) if len(period_ends) == 1 else None,
            "failures": failures[:100],
            "authority": "DIAGNOSTIC_ONLY",
            "note": "Evidence status annotates peer statistics; it does not grant official ranking authority."}

def _competition_ranks(scores_map):
    """A-01: competition ranking for {symbol: score}.

    Ties get the SAME rank; the next distinct score gets the rank
    after ALL tied entries.
        {A: 90, B: 90, C: 80} -> {A: 1, B: 1, C: 3}
    Sort: (-score DESC, symbol ASC). Deterministic.
    """
    if not scores_map:
        return {}
    # F-173 (app9): round in sort key so ties are ordered by
    # canonical 4-decimal value (matches gui_helpers.compute_competition_ranks).
    sorted_items = sorted(
        scores_map.items(),
        key=lambda kv: (-round(float(kv[1]), 4), str(kv[0])),
    )
    ranks = {}
    current_rank = 0
    prev_score = None
    for i, (sym, score) in enumerate(sorted_items):
        # F-173 (app9): compare rounded value; float-equal within 1e-4 = tie.
        s = round(float(score), 4)
        if prev_score is None or s != prev_score:
            current_rank = i + 1
        ranks[sym] = current_rank
        prev_score = s
    return ranks


class PeerEngine:
    """
    Cross-stock relative statistics.

    ARCHITECTURAL CONTRACT (ADR-001):
        - compute() is a PURE function; it never mutates its input.
        - PeerEngine MUST NOT touch canonical fields of the results.
        - Output is read-only diagnostic context.
        - Any change to this contract requires a new ADR.

    Purity invariant:
        Calling compute(results) twice with the same input MUST
        produce semantically identical output (modulo timestamp).
        The input list and its elements MUST be unchanged.
    """

    MIN_PEERS = 3

    def __init__(self, min_peers: int = 3, config: Optional[dict] = None):
        # ADR-001: config support for future extension.
        # No behavioral change in P1 beyond min_peers override.
        if isinstance(config, dict) and "min_peers" in config:
            min_peers = config["min_peers"]
        try:
            self.min_peers = max(2, int(min_peers))
        except (TypeError, ValueError):
            self.min_peers = 3

        _cfg = config if isinstance(config, dict) else {}
        try:
            self.min_sector_peers = max(2, int(_cfg.get("min_sector_peers", self.min_peers)))
        except (TypeError, ValueError):
            self.min_sector_peers = self.min_peers

    @staticmethod
    def _extract_industry(result: dict) -> Optional[str]:
        if not isinstance(result, dict):
            return None
        ir = result.get("industry_resolution")
        if not isinstance(ir, dict):
            return None
        _valid_sources = ("industry", "industry_shrinkage",
                          "industry_shrinkage_fallback")
        if ir.get("source") not in _valid_sources:
            return None
        key = ir.get("industry_key")
        if not isinstance(key, str):
            return None
        key = key.strip()
        return key if key else None

    def _compute_sector_block(self, sym, industry_key, sector_groups, snapshot):
        if industry_key is None:
            return {
                'available': False,
                'status': 'missing_industry',
                'scope': 'sector',  # A-11
                'reason': 'no_canonical_industry',
                'industry_key': None,
                'universe_size': 0,
                'minimum_required': self.min_sector_peers,
                'snapshot_date': snapshot,
                'by_module': {},
            }
        peers = sector_groups.get(industry_key, [])
        n_sector = len(peers)
        if n_sector < self.min_sector_peers:
            return {
                'available': False,
                # A-11: کد canonical جدا. 'insufficient_peers' برای
                # حالت global است.
                'status': 'sector_below_minimum',
                'scope': 'sector',
                'reason': 'sector_count_below_minimum',
                'industry_key': industry_key,
                'universe_size': n_sector,
                'minimum_required': self.min_sector_peers,
                'snapshot_date': snapshot,
                'by_module': {},
            }
        # A-01: competition ranking for sector
        _sec_ranks = _competition_ranks(
            {pe['symbol']: pe['score'] for pe in peers}
        )
        rank = _sec_ranks.get(sym)
        if rank is None:
            return {
                'available': False,
                'status': 'missing_industry',
                'reason': 'symbol_not_in_sector_group',
                'industry_key': industry_key,
                'universe_size': n_sector,
                'minimum_required': self.min_sector_peers,
                'snapshot_date': snapshot,
            }
        pct = self._percentile(rank, n_sector)
        my_entry = next(pe for pe in peers if pe['symbol'] == sym)
        sector_values = [pe['score'] for pe in peers]
        stats = self._stats(sector_values)

        # Phase I step 3 (app120): per-module sector percentiles
        by_module = {}
        for _mod in MODULES:
            _sub = [pe for pe in peers if pe['modules'].get(_mod) is not None]
            if len(_sub) < self.min_sector_peers:
                by_module[_mod] = {'available': False}
                continue
            _sub_ranks = _competition_ranks(
                {pe['symbol']: pe['modules'][_mod] for pe in _sub}
            )
            _rank = _sub_ranks.get(sym)
            if _rank is None:
                by_module[_mod] = {'available': False}
                continue
            _tn = len(_sub)  # appA05_11b: fixed stale ref after A-01
            _pct = self._percentile(_rank, _tn)
            _my_val = None
            for pe in peers:
                if pe['symbol'] == sym:
                    _my_val = pe['modules'][_mod]
                    break
            _stats = self._stats([pe['modules'][_mod] for pe in _sub])
            # app17b: compression check — if all sector peers' scores
            # for this module fall within 5 points, the module does not
            # discriminate within this industry. AI needs this flag.
            _mod_vals = [pe['modules'][_mod] for pe in _sub]
            _mod_range = (max(_mod_vals) - min(_mod_vals)) if _mod_vals else 0.0
            _compressed = _mod_range < 5.0
            by_module[_mod] = {
                'available': True,
                'rank_in_session': _rank,
                'percentile': round(_pct, 4),
                'total': _tn,
                'value': round(float(_my_val), 2) if _my_val is not None else None,
                'median': _stats.get('median'),
                'range': round(_mod_range, 2),
                'compressed': _compressed,
            }

        return {
            'available': True,
            'status': 'computed',
            'reason': 'sector_resolved',
            'industry_key': industry_key,
            'universe_size': n_sector,
            'minimum_required': self.min_sector_peers,
            'snapshot_date': snapshot,
            'by_module_scope': 'sector',  # app18b
            'overall': {
                'rank_in_session': rank,
                'percentile': round(pct, 4),
                'total': n_sector,
                'value': round(my_entry['score'], 2),
                'median': stats.get('median'),
                'mean': stats.get('mean'),
                'std': stats.get('std'),
            },
            'by_module': by_module,
        }

    # ---------------------------------------------------------------
    # Public API
    # ---------------------------------------------------------------
    def compute(self, results: List[dict]) -> Dict[str, dict]:
        """Return {symbol: peer_context}. Thin wrapper.

        app15: delegates to compute_with_evidence() for
        backward compatibility. Existing callers see no
        behavior change.
        """
        return self.compute_with_evidence(results)["contexts"]

    def compute_with_evidence(self, results: List[dict]) -> Dict[str, object]:
        """app15: compute peer_contexts + calculation evidence.

        Returns:
            {"contexts": {symbol: peer_context},
             "evidence": {method, inputs, stats}}

        Evidence is the SINGLE SOURCE OF TRUTH for peer
        calculation. Callers MUST NOT re-implement formulas.
        """
        input_rows = list(results or [])
        entries = []
        rejected_reasons = {}
        input_symbol_identities = []

        def _reject(reason):
            rejected_reasons[reason] = rejected_reasons.get(reason, 0) + 1

        for r in input_rows:
            if not isinstance(r, dict):
                _reject('not_a_dict')
                continue
            meta = r.get('metadata') or {}
            sym = (meta.get('symbol') or r.get('symbol')) if isinstance(meta, dict) else r.get('symbol')
            if not sym or not isinstance(sym, str) or not sym.strip():
                _reject('missing_or_invalid_symbol')
                continue
            sym = unicodedata.normalize('NFKC', sym).strip()
            input_symbol_identities.append((sym.casefold(), sym))
            if r.get('status') != 'ok':
                _reject('status_not_ok')
                continue
            fd = r.get('final_decision') or {}
            _common_score = _finite_number(r.get('global_comparable_score'))
            _canonical_score = _finite_number(fd.get('final_score_canonical') if isinstance(fd, dict) else None)
            score = _common_score if _common_score is not None else _canonical_score
            if score is None:
                _reject('invalid_final_score')
                continue
            _period_evidence = _extract_peer_period_evidence(r)
            entries.append({
                'symbol': sym,
                'score': score,
                'score_basis': 'global_comparable_score' if _common_score is not None else 'final_score_canonical_fallback',
                'modules': self._extract_modules(r),
                'risk': self._extract_risk(r),
                'industry_key': self._extract_industry(r),
                'period_evidence': _period_evidence,
                '_source_result': r,
            })

        # A symbol-keyed output cannot safely represent duplicate identities.
        # Compare NFKC + casefold identities across ALL input rows, including
        # rows later rejected for status/score, to avoid hidden duplicates.
        identity_counts = {}
        identity_display = {}
        for identity, display_symbol in input_symbol_identities:
            identity_counts[identity] = identity_counts.get(identity, 0) + 1
            identity_display.setdefault(identity, display_symbol)
        duplicate_symbols = sorted(
            identity_display[identity]
            for identity, count in identity_counts.items() if count > 1
        )
        if duplicate_symbols:
            rejected_reasons['duplicate_symbol_universe'] = len(input_symbol_identities)
            snapshot = datetime.now(timezone.utc).isoformat()
            return {
                'contexts': {},
                'evidence': {
                    'calculation_version': MODULE_VERSION,
                    'method': {'ranking_algorithm': 'not_run', 'reason': 'duplicate_symbols'},
                    'inputs': {
                        'input_count': len(input_rows),
                        'accepted_count': 0,
                        'rejected_count': len(input_rows),
                        'rejected_reasons': rejected_reasons,
                        'duplicate_symbols': duplicate_symbols,
                        'snapshot_at': snapshot,
                    },
                    'overall_stats': {'available': False, 'reason': 'duplicate_symbols'},
                    'data_evidence_gate': {
                        'status': 'RESTRICTED', 'reason': 'duplicate_symbols',
                        'authority': 'DIAGNOSTIC_ONLY'},
                    'ranking_authority': 'DIAGNOSTIC_ONLY',
                    'module_stats': {},
                    'risk_stats': {'available': False},
                    'sufficient_peers': False,
                    'blocked': True,
                },
            }

        # B2.10: never rank M6 and M7 as one cross-sectional peer universe.
        # Partition by the observed ordinal period label; unverified labels
        # permit partitioning only, not official ranking authority.
        _period_groups = {}
        for _entry in entries:
            _pk = (_entry.get("period_evidence") or {}).get("period_key")
            _period_groups.setdefault(_pk, []).append(_entry)
        if len(_period_groups) > 1 or None in _period_groups:
            _combined_contexts = {}
            _group_summary = {}
            for _pk, _group in _period_groups.items():
                _group_symbols = [_e["symbol"] for _e in _group]
                _group_summary[str(_pk or "UNKNOWN")] = len(_group)
                if _pk is None or len(_group) < self.min_peers:
                    for _e in _group:
                        _combined_contexts[_e["symbol"]] = {
                            "available": False,
                            "status": "period_unresolved" if _pk is None else "insufficient_peers_for_period",
                            "reason": "period_group_not_rankable",
                            "period_key": _pk,
                            "universe_size": len(_group),
                            "minimum_required": self.min_peers,
                            "ranking_authority": "DIAGNOSTIC_ONLY",
                            "data_evidence_status": "RESTRICTED",
                        }
                    continue
                _sub = self.compute_with_evidence([_e["_source_result"] for _e in _group])
                for _sym, _ctx in (_sub.get("contexts") or {}).items():
                    _ctx["period_key"] = _pk
                    _ctx["rank_scope"] = "common_period_group"
                    _ctx["common_period_group_size"] = len(_group)
                    _ctx["ranking_authority"] = "DIAGNOSTIC_ONLY"
                    _ctx["data_evidence_status"] = "RESTRICTED"
                    _ctx["period_partitioned"] = True
                    _overall = _ctx.get("overall") if isinstance(_ctx.get("overall"), dict) else {}
                    _ctx["rank_context"] = {
                        "period_key": _pk, "rank_scope": "common_period_group",
                        "peer_count": len(_group),
                        "score_basis": _overall.get("score_basis"),
                        "rank_in_session": _overall.get("rank_in_session"),
                        "percentile": _overall.get("percentile"),
                        "ranking_authority": "DIAGNOSTIC_ONLY",
                        "data_evidence_status": "RESTRICTED",
                    }
                    _combined_contexts[_sym] = _ctx
            _snapshot = datetime.now(timezone.utc).isoformat()
            return {
                "contexts": _combined_contexts,
                "evidence": {
                    "calculation_version": MODULE_VERSION,
                    "method": {"ranking_algorithm": "competition_rank_by_period_group",
                               "score_source": "global_comparable_score_when_available",
                               "ranking_authority": "DIAGNOSTIC_ONLY"},
                    "inputs": {"input_count": len(input_rows), "accepted_count": len(entries),
                               "rejected_count": len(input_rows) - len(entries),
                               "period_groups": _group_summary,
                               "data_evidence_gate": {"status": "RESTRICTED",
                                   "reason": "period_groups_partitioned; source period attestation incomplete",
                                   "authority": "DIAGNOSTIC_ONLY"},
                               "snapshot_at": _snapshot},
                    "overall_stats": {"available": False, "reason": "mixed_periods_partitioned"},
                    "data_evidence_gate": {"status": "RESTRICTED",
                        "reason": "period_groups_partitioned; source period attestation incomplete",
                        "authority": "DIAGNOSTIC_ONLY"},
                    "ranking_authority": "DIAGNOSTIC_ONLY",
                    "module_stats": {}, "risk_stats": {"available": False},
                    "sufficient_peers": any(len(g) >= self.min_peers for g in _period_groups.values()),
                    "blocked": False,
                },
            }
        if _period_groups and next(iter(_period_groups)) is None:
            # No ordinal period identity: do not compute a cross-sectional rank.
            _ctx = {e["symbol"]: {"available": False, "status": "period_unresolved",
                                  "reason": "period_identity_missing", "ranking_authority": "DIAGNOSTIC_ONLY",
                                  "data_evidence_status": "RESTRICTED"} for e in entries}
            return {"contexts": _ctx, "evidence": {"calculation_version": MODULE_VERSION,
                    "overall_stats": {"available": False, "reason": "period_identity_missing"},
                    "data_evidence_gate": {"status": "RESTRICTED", "reason": "period_identity_missing",
                                           "authority": "DIAGNOSTIC_ONLY"},
                    "inputs": {"accepted_count": len(entries), "period_groups": {"UNKNOWN": len(entries)}},
                    "sufficient_peers": False}}

        n = len(entries)
        snapshot = datetime.now(timezone.utc).isoformat()
        _data_evidence_gate = _peer_data_evidence_gate(entries)

        # app15: shared evidence block (used by both return paths)
        _ev_method = {
            'ranking_algorithm': 'competition_rank',
            'tie_handling': 'same_rank_next_skips',
            'sort_direction': 'descending',
            'percentile_formula': '(total - rank) / (total - 1)',
            'module_rank_source': 'module_scores[module].score',
            'risk_rank_source': (
                'risk_payload.fundamental.score '
                '(fallback: risk.absolute_risk)'
            ),
            'risk_sort_direction': 'ascending_lower_is_better',
            'sector_grouping_key': (
                'industry_resolution.industry_key '
                'when source == "industry"'
            ),
        }
        _ev_inputs = {
            'input_count': len(input_rows),
            'accepted_count': n,
            'rejected_count': len(input_rows) - n,
            'rejected_reasons': rejected_reasons,
            'min_peers_required': self.min_peers,
            'min_sector_peers_required': self.min_sector_peers,
            'accepted': [
                {
                    'symbol': e['symbol'],
                    'score': round(e['score'], 4),
                    'industry_key': e['industry_key'],
                    'modules': {
                        m: (round(v, 4) if v is not None else None)
                        for m, v in e['modules'].items()
                    },
                    'risk': (round(e['risk'], 4)
                             if e['risk'] is not None else None),
                }
                for e in entries
            ],
            'snapshot_at': snapshot,
            'rejected_note': 'Counts cover every row passed to PeerEngine.compute_with_evidence.',
            'data_evidence_gate': _data_evidence_gate,
            'ranking_authority': 'DIAGNOSTIC_ONLY',
        }

        if n < self.min_peers:
            insufficient = {
                e['symbol']: self._insufficient_ctx(n, snapshot)
                for e in entries
            }
            return {
                "contexts": insufficient,
                "evidence": {
                    'calculation_version': MODULE_VERSION,
                    'method': _ev_method,
                    'inputs': _ev_inputs,
                    'overall_stats': {
                        'available': False,
                        'reason': 'insufficient_peers',
                    },
                    'module_stats': {},
                    'risk_stats': {'available': False},
                    'sufficient_peers': False,
                },
            }

        # A-01: competition ranking
        score_ranks = _competition_ranks(
            {e['symbol']: e['score'] for e in entries}
        )
        score_vals = [e['score'] for e in entries]
        score_stats = self._stats(score_vals)

        # Per-module ranks
        module_ranks = {}
        module_stats = {}
        for mod in MODULES:
            sub = [e for e in entries if e['modules'].get(mod) is not None]
            if len(sub) < self.min_peers:
                module_ranks[mod] = {}
                module_stats[mod] = {'available': False}
                continue
            # A-01: competition ranking
            module_ranks[mod] = _competition_ranks(
                {e['symbol']: e['modules'][mod] for e in sub}
            )
            module_stats[mod] = self._stats([e['modules'][mod] for e in sub])

        # Risk ranks (lower is better)
        risk_sub = [e for e in entries if e['risk'] is not None]
        if len(risk_sub) >= self.min_peers:
            # A-01: competition ranking (lower risk is better; negate)
            risk_ranks = _competition_ranks(
                {e['symbol']: -float(e['risk']) for e in risk_sub}
            )
            risk_stats = self._stats([e['risk'] for e in risk_sub])
            risk_available = True
        else:
            risk_ranks = {}
            risk_stats = {'available': False}
            risk_available = False

        # Phase A1: build sector groups (single pass)
        sector_groups = {}
        for _e in entries:
            _ik = _e.get('industry_key')
            if _ik is not None:
                sector_groups.setdefault(_ik, []).append(_e)

        # Per-symbol contexts
        output = {}
        for e in entries:
            sym = _sym = e['symbol']
            rank = score_ranks[sym]
            pct = self._percentile(rank, n)

            by_module = {}
            for mod in MODULES:
                rmap = module_ranks.get(mod) or {}
                if sym in rmap:
                    r = rmap[sym]
                    tn = len(rmap)
                    by_module[mod] = {
                        'available': True,
                        'rank_in_session': r,
                        'percentile': round(self._percentile(r, tn), 4),
                        'total': tn,
                        'value': round(e['modules'][mod], 2),
                        'median': module_stats[mod].get('median'),
                    }
                else:
                    by_module[mod] = {'available': False}

            if risk_available and sym in risk_ranks:
                rr = risk_ranks[sym]
                rn = len(risk_ranks)
                by_risk = {
                    'available': True,
                    'rank_in_session': rr,
                    'percentile': round(self._percentile(rr, rn), 4),
                    'percentile_scale': '0_1',         # app11
                    'total': rn,
                    'value': round(e['risk'], 2),
                    'value_unit': 'risk_score_0_100',  # app11
                    'median': risk_stats.get('median'),
                    'note': 'lower_risk_is_better',
                }
            else:
                by_risk = {'available': False}

            output[sym] = {
                'available': True,
                'ranking_authority': 'DIAGNOSTIC_ONLY',
                'data_evidence_status': _data_evidence_gate['status'],
                'status': 'computed',
                'reason': 'peer_group_resolved',
                'peer_group_id': 'PEER_ALL',
                'peer_group_name': 'All analyzed stocks',
                'universe_size': n,
                'minimum_required': self.min_peers,
                'snapshot_date': snapshot,
                'eligibility': 'ok_status_with_score',
                'by_module_scope': 'global',  # app18b
                'overall': {
                    'rank_in_session': rank,
                    'percentile': round(pct, 4),
                    'total': n,
                    'value': round(e['score'], 2),
                    'median': score_stats.get('median'),
                    'mean': score_stats.get('mean'),
                    'std': score_stats.get('std'),
                    # app20b: explicit rank semantics
                    'rank_scope': 'common_period',
                    'period_key': next(iter(_period_groups)) if _period_groups else None,
                    'score_basis': e.get('score_basis', 'final_score_canonical_fallback'),
                    'rank_scope_note': 'All ranked symbols in this peer group share the same ordinal financial period. Cross-industry overall score uses the common module-weight vector when available.',
                },
                'by_module': by_module,
                'by_risk': by_risk,
            }

            output[_sym]['rank_context'] = {
                'period_key': next(iter(_period_groups)) if _period_groups else None,
                'rank_scope': 'common_period',
                'peer_count': n,
                'score_basis': e.get('score_basis', 'final_score_canonical_fallback'),
                'rank_in_session': rank,
                'percentile': round(pct, 4),
                'ranking_authority': 'DIAGNOSTIC_ONLY',
                'data_evidence_status': _data_evidence_gate.get('status', 'RESTRICTED'),
            }
            output[_sym]['sector'] = self._compute_sector_block(
                _sym, e.get('industry_key'), sector_groups, snapshot
            )

        return {
            "contexts": output,
            "evidence": {
                'calculation_version': MODULE_VERSION,
                'method': _ev_method,
                'inputs': _ev_inputs,
                'overall_stats': score_stats,
                'module_stats': module_stats,
                'risk_stats': risk_stats,
                'sufficient_peers': True,
                'data_evidence_gate': _data_evidence_gate,
                'ranking_authority': 'DIAGNOSTIC_ONLY',
            },
        }

    # ---------------------------------------------------------------
    # Helpers
    # ---------------------------------------------------------------
    def _insufficient_ctx(self, n: int, snap: str) -> dict:
        return {
            'available': False,
            'status': 'insufficient_peers',
            'scope': 'global',  # A-11
            'reason': 'peer_count_below_minimum',
            'universe_size': n,
            'minimum_required': self.min_peers,
            'snapshot_date': snap,
            'peer_group_id': None,
            'peer_group_name': None,
            'ranking_authority': 'DIAGNOSTIC_ONLY',
            'data_evidence_status': 'RESTRICTED',
        }

    @staticmethod
    def _stats(vals):
        if not vals:
            return {'available': False, 'n': 0}
        n = len(vals)
        if n < 3:
            # A-05: n=1 یا n=2 برای std معنادار نیست
            return {
                'available': False,
                'reason': 'insufficient_n_for_stats',
                'n': n,
                'median': round(statistics.median(vals), 2),
                'mean': round(statistics.mean(vals), 2),
                'std': None,
            }
        return {
            'available': True,
            'n': n,
            'median': round(statistics.median(vals), 2),
            'mean': round(statistics.mean(vals), 2),
            'std': round(statistics.stdev(vals), 2),
        }

    @staticmethod
    def _percentile(rank: int, total: int) -> float:
        if total <= 1:
            return 1.0
        return (total - rank) / (total - 1)

    def _extract_modules(self, result: dict) -> Dict[str, Optional[float]]:
        ms = result.get('module_scores') or {}
        out = {}
        for mod in MODULES:
            entry = ms.get(mod)
            if isinstance(entry, dict):
                s = entry.get('score')
                out[mod] = _finite_number(s)
            else:
                out[mod] = None
        return out

    def _extract_risk(self, result: dict) -> Optional[float]:
        # Preferred: risk_payload.fundamental.score
        rp = result.get('risk_payload') or {}
        if isinstance(rp, dict):
            fund = rp.get('fundamental') or {}
            if isinstance(fund, dict):
                s = fund.get('score')
                value = _finite_number(s)
                if value is not None:
                    return value
        # Fallback: risk.absolute_risk
        r = result.get('risk') or {}
        if isinstance(r, dict):
            s = r.get('absolute_risk')
            value = _finite_number(s)
            if value is not None:
                return value
        return None
