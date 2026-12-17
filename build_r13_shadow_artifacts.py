from __future__ import annotations
import argparse, json, os, glob, statistics
from collections import Counter, defaultdict
from pathlib import Path
from shadow_scoring_overlay import route_diagnostic_flags, score_dividend_batch


def load(p):
    try:
        with open(p, encoding='utf-8') as f: return json.load(f)
    except Exception: return None


def risk_dividend_critical(row):
    risk = row.get('risk_payload') or row.get('risk') or {}
    comps = risk.get('risk_components', []) if isinstance(risk, dict) else []
    if isinstance(comps, dict): comps = [dict(v, component_name=k) for k,v in comps.items() if isinstance(v,dict)]
    for c in comps if isinstance(comps,list) else []:
        if isinstance(c,dict) and c.get('component_name') == 'dividend':
            meta = c.get('metadata') or {}
            if str(meta.get('severity','')).lower() == 'critical' or float(c.get('component_score') or 0) >= 100:
                return True
    return False


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--out-a-root', required=True)
    ap.add_argument('--output-dir', default='.')
    ap.add_argument('--max-dividend-points', type=float, default=3.0)
    args=ap.parse_args()
    outroot=Path(args.out_a_root); outdir=Path(args.output_dir); outdir.mkdir(parents=True,exist_ok=True)
    rows=[]; routes=[]; flag_counts=Counter(); role_counts=Counter(); unknown=[]
    for p in sorted(outroot.rglob('*.json')):
        d=load(p)
        if not isinstance(d,dict) or not isinstance(d.get('final_decision'),dict): continue
        inp=d.get('input_data') or {}; dm=d.get('derived_metrics') or {}
        meta=d.get('metadata') or {}
        symbol=meta.get('symbol') or (d.get('score_snapshot') or {}).get('symbol') or p.stem
        flags=d.get('flags') or []
        route=route_diagnostic_flags(flags,d)
        routes.append({'symbol':symbol,'flag_count':len(flags),'routing':route})
        for f in route['routed_flags']:
            flag_counts[f['flag_id']]+=1; role_counts[f['routing_status']]+=1
        unknown.extend({'symbol':symbol,**x} for x in route['unmapped_flags'])
        period=inp.get('period_key') or (d.get('period_identity') or {}).get('period_key') or d.get('period')
        dividend_flags=[str(f.get('flag_id')) for f in flags if isinstance(f,dict)]
        rows.append({
            'symbol':symbol,'industry':inp.get('industry') or dm.get('industry'),
            'dps':inp.get('dps'),'price':inp.get('price'),'eps':inp.get('eps'),
            'payout_quality':dm.get('payout_quality'),'period_key':period,
            'critical_dividend_risk':risk_dividend_critical(d),
            'dividend_flags':dividend_flags,
            'final_score':(d.get('final_decision') or {}).get('final_score_canonical', (d.get('final_decision') or {}).get('final_score')),
        })
    dividend=score_dividend_batch(rows,max_points=args.max_dividend_points)
    by_symbol={r['symbol']:r for r in rows}
    for x in dividend:
        base=by_symbol.get(x.get('symbol'),{}).get('final_score')
        try: base=float(base)
        except (TypeError,ValueError): base=None
        x['base_final_score_reference']=base
        x['shadow_candidate_score']=round(min(100.0,base+x['shadow_bonus_points']),2) if base is not None else None
        x['score_delta_from_dividend']=x['shadow_bonus_points']
        x['critical_dividend_flag_present']=bool(by_symbol.get(x.get('symbol'),{}).get('critical_dividend_risk'))
    valid=[x for x in dividend if x.get('status')=='SHADOW_SCORE_CANDIDATE']
    bonuses=[x['shadow_bonus_points'] for x in valid]
    peer_scope=Counter(x.get('peer_scope') for x in valid)
    report={
      'schema':'FIS_R1_3_SHADOW_SCORING_OVERLAY_AUDIT/v1',
      'release_id':'FIS-FAIR-SCORING-SHADOW-R1.3-20261207',
      'authority':'SHADOW_ONLY_OWNER_APPROVAL_REQUIRED_FOR_PRODUCTION',
      'input_files':len(rows),'flagged_symbols':sum(1 for x in routes if x['flag_count']),
      'flag_instances':sum(flag_counts.values()),'unique_flag_ids':len(flag_counts),
      'flag_counts':dict(flag_counts),'routing_status_counts':dict(role_counts),
      'unmapped_flags':unknown,
      'flag_routing':routes,
      'dividend_reward':{
        'formula':'max_points * within_industry_yield_percentile * payout_quality * min(1, EPS/DPS)',
        'max_points':args.max_dividend_points,
        'candidate_count':len(valid),'blocked_count':len(dividend)-len(valid),
        'peer_scope_counts':dict(peer_scope),
        'bonus_statistics':{'min':min(bonuses) if bonuses else None,'max':max(bonuses) if bonuses else None,'mean':statistics.mean(bonuses) if bonuses else None,'median':statistics.median(bonuses) if bonuses else None},
        'critical_dividend_risk_suppression_count':sum(1 for x in valid if x.get('critical_dividend_risk')),
        'cash_coverage_available_count':0,
        'history_stability_scored_count':0,
        'real_yield_scored_count':0,
        'records':dividend,
      },
      'production_freeze':{'production_final_score_changed':False,'production_weights_changed':False,'production_thresholds_changed':False,'production_recommendations_changed':False,'trend_adjustment_changed':False},
      'limitations':['Cash dividend coverage is absent from the uploaded out_A records; no CFO-total/per-share ratio is fabricated.','M-axis history was not merged with current out_A records where same-period identity was not established.','Inflation-adjusted yield was excluded because source/period provenance is incomplete in the runtime artifacts.','The 3-point maximum is a provisional Shadow ceiling, not a production weight; industry/global peer fallbacks are explicitly labelled.','No historical walk-forward return validation has been performed.'],
    }
    (outdir/'FIS_R1_3_FLAG_SCORE_ROUTING_AUDIT.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    (outdir/'FIS_R1_3_DIVIDEND_SHADOW_SCORE_AUDIT.json').write_text(json.dumps(report['dividend_reward'],ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'symbols':len(rows),'flag_instances':sum(flag_counts.values()),'unique_flags':len(flag_counts),'unmapped':len(unknown),'dividend_candidates':len(valid),'dividend_bonus_stats':report['dividend_reward']['bonus_statistics'],'peer_scope':dict(peer_scope)},ensure_ascii=False,indent=2))

if __name__=='__main__': main()
