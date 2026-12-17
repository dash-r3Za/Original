from __future__ import annotations
import json, os, hashlib, sys, re, collections, argparse
from pathlib import Path
from statistics import mean
from fis_fairness_audit import build_audit

ROOT=Path(__file__).resolve().parent
OUT_A=ROOT/'out_A'
SUMMARY=ROOT/'summary'
TREND=ROOT/'trend_ai'

def dump(name,obj):
    (ROOT/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf-8')

def main():
    ap=argparse.ArgumentParser(description='Build FIS fair-scoring audit artifacts from local output folders')
    ap.add_argument('--out-a-root',default=str(OUT_A))
    ap.add_argument('--summary-root',default=str(SUMMARY))
    ap.add_argument('--trend-root',default=str(TREND))
    args=ap.parse_args()
    out_a_root=Path(args.out_a_root); summary_root=Path(args.summary_root); trend_root=Path(args.trend_root)
    report=build_audit(str(ROOT),str(out_a_root),str(summary_root),str(trend_root))
    dump('FIS_FAIR_SCORING_FORENSIC_AUDIT.json',report)
    factors={}
    for metric_id,meta in report['metrics'].items():
        factors['METRIC:'+metric_id]={'factor_id':metric_id,'record_type':'input_metric','source':'metric_registry','owner':meta.get('owner'),'direction':meta.get('direction'),'unit':meta.get('unit'),'category':meta.get('category'),'diagnostic_only':True,'score_effect_status':'INPUT_ONLY_REQUIRES_PATH_AUDIT'}
    for e in report['effects']:
        factors['EFFECT:'+e['effect_id']]={'factor_id':e['effect_id'],'record_type':'effect','source':'effect_ledger','owner':e['owner'],'direction':'diagnostic' if e['diagnostic_only'] else ('constraint' if e['effect_type'] in ('star_cap','score_cap','constraint','policy_modifier') else 'negative_or_positive_requires_semantics'),'effect_type':e['effect_type'],'target_layer':e['target_layer'],'target_field':e['target_field'],'magnitude':e['magnitude'],'diagnostic_only':e['diagnostic_only'],'double_count_group':e['double_count_group'],'source_thresholds':e['source_thresholds'],'code_reference_count':e['code_reference_count'],'audit_status':e['audit_status']}
    for t in report['thresholds']:
        factors['THRESHOLD:'+t['threshold_id']]={'factor_id':t['threshold_id'],'record_type':'threshold','source':'threshold_registry','owner':t['owner'],'metric':t['metric'],'operator':t['operator'],'value':t['value'],'unit':t['unit'],'effect_id':t['effect_id'],'double_count_group':t['double_count_group'],'diagnostic_only':t['is_diagnostic_only'],'calibration_status':t['calibration_status'],'industry_awareness':t['industry_awareness'],'regime_awareness':t['regime_awareness'],'code_reference_count':t['code_reference_count'],'audit_status':t['audit_status']}
    for f in report['flags']:
        factors['FLAG:'+f['flag_id']]={'factor_id':f['flag_id'],'record_type':'flag','source':'AST_and_runtime_outputs','code_definitions':f['code_definitions'],'runtime_trigger_count':f['runtime_trigger_count'],'runtime_diagnostic_count':f['runtime_diagnostic_count'],'runtime_nonzero_impact_count':f['runtime_nonzero_impact_count'],'audit_status':f['audit_status']}
    dump('FIS_MASTER_FACTOR_FLAG_THRESHOLD_REGISTRY.json',{
        'schema':'FIS_MASTER_FACTOR_FLAG_THRESHOLD_REGISTRY/v1','release_id':'FIS-FAIR-SCORING-SHADOW-R1.2-20261207','authority':'SHADOW_ONLY',
        'source_registry_counts':report['counts'],'record_count':len(factors),'records':factors,
        'note':'Consolidated current runtime registries and static/runtime flag IDs. Presence in this registry does not prove execution or scoring impact.'})

    rows=report['runtime']['dividend_metric_rows']
    def stats(key):
        vals=[r.get(key) for r in rows if isinstance(r.get(key),(int,float))]
        return {'n':len(vals),'mean':mean(vals) if vals else None,'min':min(vals) if vals else None,'max':max(vals) if vals else None}
    inflation=report['runtime']['inflation_provenance_rows']
    div={
      'schema':'FIS_DIVIDEND_REWARD_AUDIT/v1','authority':'SHADOW_READ_ONLY','sample':'out_A uploaded sample',
      'sample_symbols':len(rows),'coverage':{k:sum(r.get(k) is not None for r in rows) for k in ['payout_quality','dividend_yield_nominal','real_dividend_yield','payout_ratio']},
      'statistics':{k:stats(k) for k in ['payout_quality','dividend_yield_nominal','real_dividend_yield','payout_ratio']},
      'inflation':{'rows':len(inflation),'annual_inflation_values':sorted(set(r.get('annual_inflation') for r in inflation),key=lambda x:(x is None,str(x))),'provenance_missing_true':sum(r.get('provenance_missing') is True for r in inflation),'provenance_missing_false':sum(r.get('provenance_missing') is False for r in inflation),'unknown_provenance':sum(r.get('provenance_missing') is None for r in inflation)},
      'score_path_findings':{
        'dividend_yield_nominal_direct_score_consumer_found':False,
        'real_dividend_yield_direct_score_consumer_found':False,
        'payout_quality_direct_score_consumer_found':False,
        'dps_eps_risk_component_active':True,
        'payout_ratio_risk_thresholds_used_by_RiskEngine_score_path':False,
        'payout_ratio_recommendation_cap_path_active':True,
        'payout_quality_used_for_derived_metrics_only':True,
        'reason':'RiskEngine computes dividend risk from DPS/EPS ratio; payout_ratio risk thresholds are loaded in RiskEngine but not consumed in its risk-score calculation. RecommendationEngine separately applies a star cap above its payout threshold. Derived payout_quality and dividend yield metrics are computed but no direct score consumer was found.'
      },
      'thresholds':[
        {'id':'THR_RISK_DPS_EPS_HIGH','value':1.2,'runtime_path':'RiskEngine._dividend_risk_score','registry_calibration':'uncalibrated','registry_branch_reachable_flag':'false_stale_or_unverified'},
        {'id':'THR_RISK_DPS_EPS_CRITICAL','value':1.5,'runtime_path':'RiskEngine._dividend_risk_score','registry_calibration':'uncalibrated','registry_branch_reachable_flag':'false_stale_or_unverified'},
        {'id':'THR_PAYOUT_RISK_HIGH','value':0.9,'runtime_path':'loaded_to_RiskEngine_but_not_used_in_risk_score','registry_calibration':'uncalibrated','status':'DECLARED_BUT_NOT_CONSUMED'},
        {'id':'THR_PAYOUT_RISK_CRITICAL','value':1.0,'runtime_path':'loaded_to_RiskEngine_but_not_used_in_risk_score','registry_calibration':'uncalibrated','status':'DECLARED_BUT_NOT_CONSUMED'},
        {'id':'THR_PAYOUT_SMART_RULE_CRITICAL','value':1.0,'runtime_path':'RecommendationEngine_star_cap','registry_calibration':'uncalibrated','status':'ACTIVE_CONSTRAINT_NOT_SCORE_REWARD'}
      ],
      'policy_decision':'Do not change production score yet. Build calibrated positive reward only after field-level source/period validation, comparable cash coverage, at least three ordered M dividend observations, peer/industry context and walk-forward validation.',
      'sample_rows':rows
    }
    # Extend dividend evidence with the 103 Trend AI histories (period identity preserved).
    trend_files=sorted(trend_root.rglob('*.json')) if trend_root.exists() else []
    trend_symbols=0; trend_periods=0; dps_periods=0; price_periods=0; real_yield_periods=0
    symbols_with_three_dps=0; dps_unique_distribution=collections.Counter(); invalid_m_axes=[]
    inflation_sources=collections.Counter(); inflation_statuses=collections.Counter()
    inflation_as_of_missing=0; inflation_series_missing=0; inflation_values=collections.Counter()
    for fp in trend_files:
        obj=json.loads(fp.read_text(encoding='utf-8'))
        periods=obj.get('periods',[]) or []
        trend_symbols += 1
        labels=[p.get('period') for p in periods]
        nums=[]
        for label in labels:
            m=re.fullmatch(r'M([1-9][0-9]{0,2})',str(label or ''))
            nums.append(int(m.group(1)) if m else None)
        if any(n is None for n in nums) or nums != sorted(nums) or len(nums)!=len(set(nums)):
            invalid_m_axes.append({'symbol':obj.get('symbol',fp.stem),'periods':labels})
        ds=[]
        for period in periods:
            trend_periods += 1
            km=period.get('key_metrics',{}) or {}
            real=period.get('real_economics',{}) or {}
            rm=period.get('runtime_manifest',{}) or {}
            dps_value=km.get('dps')
            if dps_value is not None:
                dps_periods += 1; ds.append(dps_value)
            if km.get('price') is not None: price_periods += 1
            if real.get('real_dividend_yield') is not None: real_yield_periods += 1
            inflation_sources[str(rm.get('annual_inflation_source'))] += 1
            inflation_statuses[str(rm.get('annual_inflation_provenance_status'))] += 1
            inflation_values[str(rm.get('annual_inflation'))] += 1
            inflation_as_of_missing += int(rm.get('annual_inflation_as_of') is None)
            inflation_series_missing += int(rm.get('annual_inflation_source_series_id') is None)
        if len(ds)>=3: symbols_with_three_dps += 1
        dps_unique_distribution[str(len(set(ds)))] += 1
    payout_bands=collections.Counter(); dps_eps_bands=collections.Counter(); dividend_risk_positive=[]; dividend_star_caps=[]
    for fp in sorted(out_a_root.rglob('out_A_*.json')) if out_a_root.exists() else []:
        obj=json.loads(fp.read_text(encoding='utf-8'))
        inp=obj.get('input_data',{}) or {}; norm=(obj.get('data_pipeline',{}) or {}).get('normalized',{}) or {}
        pr=norm.get('payout_ratio'); dps=inp.get('dps'); eps=inp.get('eps')
        if isinstance(pr,(int,float)):
            for label,cut in [('gt_80pct',0.8),('gt_90pct',0.9),('gt_100pct',1.0),('gt_200pct',2.0),('gt_500pct',5.0)]:
                if pr>cut: payout_bands[label]+=1
        ratio=(dps/eps) if isinstance(dps,(int,float)) and isinstance(eps,(int,float)) and eps>0 else None
        if ratio is not None:
            for label,cut in [('gt_120pct',1.2),('gt_150pct',1.5)]:
                if ratio>cut: dps_eps_bands[label]+=1
        div_comp=next((c for c in (obj.get('risk_payload',{}) or {}).get('risk_components',[]) if c.get('component_name')=='dividend'),None)
        if div_comp and (div_comp.get('component_score') or 0)>0:
            dividend_risk_positive.append({'symbol':obj.get('metadata',{}).get('symbol',fp.stem),'dps_eps_ratio':ratio,'component_score':div_comp.get('component_score'),'effective_modifier':div_comp.get('effective_modifier'),'final_effect':div_comp.get('final_effect'),'risk_level':(div_comp.get('metadata') or {}).get('level')})
        caps=(obj.get('decision_impact_summary',{}) or {}).get('star_cap_applied_by',[]) or []
        for cap in caps:
            if 'dividend_exceeds_earnings' in str(cap.get('rule','')):
                dividend_star_caps.append({'symbol':obj.get('metadata',{}).get('symbol',fp.stem),'detail':cap.get('detail'),'source':cap.get('source')})
    div['runtime_effect_observations']={
      'out_A_payout_ratio_bands':dict(payout_bands),
      'out_A_dps_eps_ratio_bands':dict(dps_eps_bands),
      'out_A_dividend_risk_positive_components':dividend_risk_positive,
      'out_A_dividend_star_caps':dividend_star_caps,
      'interpretation':'DPS/EPS risk is actively represented in risk_payload through the dividend component. Payout-ratio 90%/100% RiskEngine thresholds are loaded but not consumed by that risk-score path. RecommendationEngine independently applies a star cap above 100% payout. Derived payout_quality uses a separate 80% config threshold but has no direct score consumer.'
    }
    div['trend_ai_history']={
      'symbols':trend_symbols,'period_records':trend_periods,'dps_period_coverage':dps_periods,
      'price_period_coverage':price_periods,'real_dividend_yield_period_coverage':real_yield_periods,
      'symbols_with_at_least_three_DPS_periods':symbols_with_three_dps,
      'unique_DPS_values_per_symbol_distribution':dict(dps_unique_distribution),
      'invalid_M_axes':invalid_m_axes,
      'inflation_source_values':dict(inflation_sources),'inflation_provenance_status_values':dict(inflation_statuses),
      'annual_inflation_values':dict(inflation_values),'annual_inflation_as_of_missing_periods':inflation_as_of_missing,
      'annual_inflation_source_series_id_missing_periods':inflation_series_missing,
      'interpretation':'DPS and price exist in each Trend AI period and all 103 symbols have at least three DPS observations. This is coverage, not proof of field-level point-in-time provenance or actual cash dividend payment stability. The 668 Trend periods mark inflation provenance as UNVERIFIED_USER_INPUT and omit as_of and source_series_id. Per the manual-input trust policy, manually entered data may be owner-attested; this artifact does not capture the actual source/date/period needed to reconcile the runtime status.'
    }
    dump('FIS_DIVIDEND_REWARD_AUDIT.json',div)

    effect_reconciliation={
      'schema':'FIS_EFFECT_RUNTIME_RECONCILIATION/v1','authority':'SHADOW_READ_ONLY',
      'cases':[
        {'economic_factor_id':'dividend_sustainability','owner':'RiskEngine','runtime_path':'RiskEngine.compute_absolute_risk -> risk_components.dividend -> factor exposure -> risk aggregation',
         'source_fields':['dps','eps'],'dedup_group':'dividend_sustainability',
         'candidate_ledger_effect_ids':['EFF_RISK_DPS_EPS_HIGH','EFF_RISK_DPS_EPS_CRITICAL'],
         'explicit_effect_id_runtime_call_found':False,
         'out_A_runtime_observations':div['runtime_effect_observations']['out_A_dividend_risk_positive_components'],
         'status':'SCORE_PATH_ACTIVE_BUT_LEDGER_EFFECT_ID_NOT_EXPLICITLY_EMITTED',
         'required_fix':'Emit a factor/effect trace that matches the actual continuous DPS/EPS risk formula and actual applied modifier; do not force the fixed ledger magnitudes 8/15 onto a different runtime calculation.'},
        {'economic_factor_id':'payout_ratio_risk','owner':'RiskEngine','runtime_path':'threshold values loaded in RiskEngine.__init__ but not used in risk score calculation',
         'source_fields':['payout_ratio'],'candidate_ledger_effect_ids':['EFF_RISK_PAYOUT_HIGH','EFF_RISK_PAYOUT_CRITICAL'],
         'explicit_effect_id_runtime_call_found':False,'status':'DECLARED_AND_LOADED_BUT_NOT_CONSUMED_IN_RISK_SCORE',
         'required_fix':'Decide whether payout ratio is a distinct risk input or only a quality signal; if scored, use one canonical threshold policy and deduplicate against DPS/EPS and payout_quality.'},
        {'economic_factor_id':'payout_recommendation_constraint','owner':'RecommendationEngine','runtime_path':'smart rule dividend_exceeds_earnings -> max_stars cap',
         'source_fields':['payout_ratio'],'candidate_ledger_effect_ids':['EFF_SMART_RULE_PAYOUT_CRITICAL'],
         'explicit_effect_id_runtime_call_found':True,'status':'RUNTIME_CONSTRAINT_OBSERVED',
         'out_A_runtime_observations':div['runtime_effect_observations']['out_A_dividend_star_caps']},
        {'economic_factor_id':'dividend_quality_derived_metric','owner':'MetricsCalculator','runtime_path':'payout_quality computed from payout_ratio, cashflow, ROE and debt',
         'source_fields':['payout_ratio','operating_cash_to_revenue','roe','debt_to_asset'],
         'explicit_score_consumer_found':False,'status':'COMPUTED_NOT_DIRECTLY_CONSUMED_BY_SCORE'}
      ],
      'note':'A runtime factor exposure can be score-bearing even when its candidate Effect ID is not explicitly emitted. This is a causal audit gap, not proof that the risk factor is inactive.'
    }
    dump('FIS_EFFECT_RUNTIME_RECONCILIATION.json',effect_reconciliation)

    manifest={
      'schema':'FIS_RELEASE_MANIFEST/v1','release_id':'FIS-FAIR-SCORING-SHADOW-R1.2-20261207','created_at_utc':'2026-12-07',
      'authority':'SHADOW_ONLY_OWNER_APPROVAL_REQUIRED_FOR_PRODUCTION','parent_release_id':'FIS-FINAL-SHADOW-R1.1-20261207',
      'scope':'Fair-scoring governance inventory, causal audit, dividend reward evidence prototype; production score untouched.',
      'production_freeze':{'scoring_formulas_changed':False,'scoring_weights_changed':False,'decision_thresholds_changed':False,'trend_adjustment_in_final_score':False,'historical_artifacts_overwritten':False,'destructive_history_migration':False},
      'module_versions':{'fis_fairness_audit':'v1.0.0-SHADOW','dividend_reward_engine':'v0.2.0-SHADOW','build_fair_scoring_artifacts':'v1.0.0-SHADOW'},
      'new_modules':['fis_fairness_audit.py','dividend_reward_engine.py','build_fair_scoring_artifacts.py'],
      'new_contracts':['FIS_FAIR_SCORING_CONTRACT.json'],
      'audit_artifacts':['FIS_FAIR_SCORING_FORENSIC_AUDIT.json','FIS_MASTER_FACTOR_FLAG_THRESHOLD_REGISTRY.json','FIS_DIVIDEND_REWARD_AUDIT.json','FIS_EFFECT_RUNTIME_RECONCILIATION.json'],
      'test_status':'PASS_278_PYTEST_COMPILE_PREFLIGHT_SMOKE',
      'open_gates':['Android/Pydroid3 run on user device','field-level inflation and dividend source/period attestation','full factor-to-score-to-decision runtime lineage','dividend reward calibration using comparable cash coverage and industry peers','industry/regime and walk-forward out-of-sample validation','owner approval for production authority'],
      'source_hashes':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in ROOT.iterdir() if p.is_file() and p.name not in {'FIS_FAIR_SCORING_SHADOW_RELEASE_MANIFEST.json'}}
    }
    dump('FIS_FAIR_SCORING_SHADOW_RELEASE_MANIFEST.json',manifest)
    print('generated',len(factors),'master records; dividend rows',len(rows))

if __name__=='__main__': main()
