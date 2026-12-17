"""Static/runtime inventory for FIS fair-scoring governance (read-only)."""
from __future__ import annotations
import ast, json, os, re, hashlib, argparse
from collections import Counter, defaultdict
from pathlib import Path


def load_json(path):
    try:
        with open(path, encoding='utf-8') as f: return json.load(f)
    except Exception: return None


def walk_json_files(root):
    if not root or not os.path.isdir(root): return []
    return sorted(str(p) for p in Path(root).rglob('*.json'))


def ast_inventory(project_root):
    pyfiles = sorted(Path(project_root).glob('*.py'))
    threshold_refs, effect_refs, flag_defs = defaultdict(list), defaultdict(list), defaultdict(list)
    flag_templates = []
    module_parse_errors = []
    for path in pyfiles:
        try:
            src = path.read_text(encoding='utf-8')
            tree = ast.parse(src, filename=path.name)
        except Exception as exc:
            module_parse_errors.append({'file': path.name, 'error': str(exc)})
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                val = node.value
                if val.startswith('THR_'):
                    threshold_refs[val].append({'file': path.name, 'line': node.lineno})
                elif val.startswith('EFF_'):
                    effect_refs[val].append({'file': path.name, 'line': node.lineno})
            if isinstance(node, ast.Call):
                fname = getattr(node.func, 'attr', None) or getattr(node.func, 'id', None)
                kws = {k.arg: k.value for k in node.keywords if k.arg}
                if 'flag_id' in kws:
                    fid = kws.get('flag_id')
                    if isinstance(fid, ast.JoinedStr):
                        literal = ''.join(v.value for v in fid.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
                        flag_templates.append({'file': path.name, 'line': node.lineno, 'template_prefix': literal})
                    if isinstance(fid, ast.Constant) and isinstance(fid.value, str):
                        def val(k):
                            v=kws.get(k)
                            return v.value if isinstance(v, ast.Constant) else None
                        flag_defs[fid.value].append({
                            'file':path.name,'line':node.lineno,'builder':fname,
                            'severity':val('severity'),'impact':val('impact'),
                            'diagnostic_only':val('diagnostic_only')})
            if isinstance(node, ast.Dict):
                for key_node, value_node in zip(node.keys, node.values):
                    if isinstance(key_node, ast.Constant) and key_node.value == 'flag_id' and isinstance(value_node, ast.JoinedStr):
                        literal = ''.join(v.value for v in value_node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
                        flag_templates.append({'file': path.name, 'line': node.lineno, 'template_prefix': literal})
    return threshold_refs, effect_refs, flag_defs, flag_templates, module_parse_errors


def runtime_outputs(out_a_root):
    counts=Counter(); details=defaultdict(lambda:{'triggered':0,'diagnostic':0,'non_diagnostic':0,'nonzero_impact':0,'examples':[]})
    symbols=0; stage_deltas=Counter(); dividend_metrics=[]; inflation_rows=[]; flag_totals=Counter()
    for path in walk_json_files(out_a_root):
        if not Path(path).name.startswith('out_A_'): continue
        obj=load_json(path)
        if not isinstance(obj,dict): continue
        symbols+=1
        sym=obj.get('input_data',{}).get('symbol') or obj.get('metadata',{}).get('symbol') or Path(path).stem
        meta=obj.get('metadata',{}) or {}
        inflation_rows.append({'symbol':sym,'annual_inflation':meta.get('annual_inflation'),'provenance_missing':meta.get('provenance_missing')})
        for flag in obj.get('flags',[]) or []:
            if not isinstance(flag,dict): continue
            flag_totals['total'] += 1
            flag_totals['diagnostic_only'] += int(bool(flag.get('diagnostic_only')))
            flag_totals['non_diagnostic'] += int(not bool(flag.get('diagnostic_only')))
            flag_totals['nonzero_impact'] += int(isinstance(flag.get('impact'),(int,float)) and flag.get('impact') != 0)
            fid=flag.get('flag_id') or 'UNSPECIFIED_FLAG'
            counts[fid]+=1
            d=details[fid]; d['triggered']+=1
            if flag.get('diagnostic_only'): d['diagnostic']+=1
            else: d['non_diagnostic']+=1
            impact=flag.get('impact',0)
            if isinstance(impact,(int,float)) and impact!=0: d['nonzero_impact']+=1
            if len(d['examples'])<3: d['examples'].append({'symbol':sym,'severity':flag.get('severity'),'diagnostic_only':flag.get('diagnostic_only'),'impact':impact,'decision_effect':flag.get('decision_effect')})
        flag_totals['active_flags'] += len(obj.get('active_flags',[]) or [])
        sp=obj.get('score_pipeline',{}) or {}
        if isinstance(sp.get('after_interaction'),(int,float)) and isinstance(sp.get('after_flags'),(int,float)) and sp.get('after_interaction') == sp.get('after_flags'):
            flag_totals['outputs_with_no_flag_stage_score_delta'] += 1
        for a,b in [('after_interaction','after_flags'),('after_flags','after_missing'),('after_missing','after_risk')]:
            if isinstance(sp.get(a),(int,float)) and isinstance(sp.get(b),(int,float)):
                stage_deltas[f'{a}->{b}'] += 1
        dm=obj.get('derived_metrics',{}) or {}
        normalized=(obj.get('data_pipeline',{}) or {}).get('normalized',{}) or {}
        if any(dm.get(k) is not None for k in ('payout_quality','dividend_yield_nominal','real_dividend_yield')):
            dividend_metrics.append({'symbol':sym,'payout_quality':dm.get('payout_quality'),'dividend_yield_nominal':dm.get('dividend_yield_nominal'),'real_dividend_yield':dm.get('real_dividend_yield'),'payout_ratio':normalized.get('payout_ratio',obj.get('input_data',{}).get('payout_ratio')),'dps':obj.get('input_data',{}).get('dps'),'eps':obj.get('input_data',{}).get('eps')})
    return {'symbols':symbols,'flag_counts':dict(counts),'flag_details':dict(details),'flag_totals':dict(flag_totals),'stage_pair_observations':dict(stage_deltas),'dividend_metric_rows':dividend_metrics,'inflation_provenance_rows':inflation_rows}


def build_audit(project_root, out_a_root=None, summary_root=None, trend_root=None):
    import effect_ledger, threshold_registry, metric_registry
    trefs, erefs, flag_defs, flag_templates, parse_errors = ast_inventory(project_root)
    effects=effect_ledger.EFFECT_LEDGER
    thresholds=threshold_registry.THRESHOLD_REGISTRY
    metrics=metric_registry.METRIC_REGISTRY
    runtime=runtime_outputs(out_a_root)

    threshold_rows=[]
    for tid, t in thresholds.items():
        eid=t.get('effect_id'); eff=effects.get(eid) if eid else None
        refs=trefs.get(tid,[])
        runtime_refs=[r for r in refs if r['file'] not in {'threshold_registry.py','effect_ledger.py','build_fair_scoring_artifacts.py','fis_fairness_audit.py'} and not r['file'].startswith('test_')]
        threshold_rows.append({
            'threshold_id':tid,'metric':t.get('metric'),'operator':t.get('operator'),'value':t.get('value'),'unit':t.get('unit'),
            'owner':t.get('owner'),'layer':t.get('layer'),'semantic_role':t.get('semantic_role'),
            'effect_id':eid,'effect_exists':bool(eff),'effect_owner':eff.get('owner') if eff else None,
            'effect_type':eff.get('effect_type') if eff else None,'effect_diagnostic_only':eff.get('diagnostic_only') if eff else None,
            'double_count_group':t.get('duplicate_group'),'is_diagnostic_only':t.get('is_diagnostic_only'),
            'calibration_status':t.get('calibration_status'),'industry_awareness':t.get('industry_awareness'),'regime_awareness':t.get('regime_awareness'),
            'registry_status':t.get('status',{}),'code_reference_count':len(refs),'code_references':refs[:20],'runtime_code_reference_count':len(runtime_refs),'runtime_code_references':runtime_refs[:20],
            'audit_status':'NO_CODE_REFERENCE' if not refs else ('MISSING_EFFECT' if eid and not eff else 'REFERENCED_REVIEW_REQUIRED')
        })

    effect_rows=[]
    for eid,e in effects.items():
        refs=erefs.get(eid,[])
        runtime_refs=[r for r in refs if r['file'] not in {'effect_ledger.py','threshold_registry.py','build_fair_scoring_artifacts.py','fis_fairness_audit.py'} and not r['file'].startswith('test_')]
        missing_thresholds=[x for x in e.get('source_thresholds',[]) if x not in thresholds]
        effect_rows.append({'effect_id':eid,'owner':e.get('owner'),'effect_type':e.get('effect_type'),'target_layer':e.get('target_layer'),'target_field':e.get('target_field'),'operation':e.get('operation'),'magnitude':e.get('magnitude'),'diagnostic_only':e.get('diagnostic_only'),'double_count_group':e.get('double_count_group'),'source_thresholds':e.get('source_thresholds',[]),'missing_thresholds':missing_thresholds,'code_reference_count':len(refs),'code_references':refs[:20],'runtime_code_reference_count':len(runtime_refs),'runtime_code_references':runtime_refs[:20],'audit_status':'NO_RUNTIME_EFFECT_ID_REFERENCE' if not runtime_refs else ('MISSING_SOURCE_THRESHOLD' if missing_thresholds else 'REFERENCED_REVIEW_REQUIRED')})

    runtime_flags=runtime['flag_details']; all_flag_ids=set(flag_defs)|set(runtime_flags)
    flag_rows=[]
    for fid in sorted(all_flag_ids):
        defs=flag_defs.get(fid,[]); rt=runtime_flags.get(fid,{})
        flag_rows.append({'flag_id':fid,'code_definitions':defs,'runtime_trigger_count':rt.get('triggered',0),'runtime_diagnostic_count':rt.get('diagnostic',0),'runtime_non_diagnostic_count':rt.get('non_diagnostic',0),'runtime_nonzero_impact_count':rt.get('nonzero_impact',0),'runtime_examples':rt.get('examples',[]),'audit_status':'RUNTIME_OBSERVED' if rt.get('triggered',0) else ('CODE_DEFINED_NOT_OBSERVED' if defs else 'RUNTIME_ONLY_OR_DYNAMIC_ID')})

    dedup_groups=sorted(set(e.get('double_count_group') for e in effects.values() if e.get('double_count_group')))
    summary_files=walk_json_files(summary_root); trend_files=walk_json_files(trend_root)
    return {
        'schema':'FIS_FAIR_SCORING_FORENSIC_AUDIT/v1','authority':'SHADOW_READ_ONLY','project_root':str(project_root),
        'counts':{'thresholds':len(thresholds),'effects':len(effects),'metrics':len(metrics),'dedup_groups':len(dedup_groups),'code_flag_ids':len(flag_defs),'runtime_flag_ids':len(runtime_flags),'combined_flag_ids':len(all_flag_ids),'out_A_symbols':runtime['symbols'],'summary_files':len(summary_files),'trend_files':len(trend_files)},
        'dedup_groups':dedup_groups,'flags':flag_rows,'thresholds':threshold_rows,'effects':effect_rows,
        'metrics':{k:{'category':v.get('category'),'unit':v.get('unit'),'direction':v.get('direction'),'owner':v.get('owner'),'notes':v.get('notes')} for k,v in metrics.items()},
        'runtime':{'flag_counts':runtime['flag_counts'],'flag_totals':runtime['flag_totals'],'stage_pair_observations':runtime['stage_pair_observations'],'dividend_metric_rows':runtime['dividend_metric_rows'],'inflation_provenance_rows':runtime['inflation_provenance_rows']},
        'flag_id_templates':flag_templates,
        'parse_errors':parse_errors,
        'governance_findings':{
            'thresholds_without_code_reference':[r['threshold_id'] for r in threshold_rows if r['code_reference_count']==0],
            'thresholds_with_missing_effect':[r['threshold_id'] for r in threshold_rows if r['effect_id'] and not r['effect_exists']],
            'effects_without_code_reference':[r['effect_id'] for r in effect_rows if r['code_reference_count']==0],
            'effects_without_runtime_id_reference':[r['effect_id'] for r in effect_rows if r['runtime_code_reference_count']==0],
            'thresholds_without_runtime_code_reference':[r['threshold_id'] for r in threshold_rows if r['runtime_code_reference_count']==0],
            'effects_with_missing_thresholds':[r['effect_id'] for r in effect_rows if r['missing_thresholds']],
            'thresholds_uncalibrated':[r['threshold_id'] for r in threshold_rows if r['calibration_status'] not in ('calibrated','validated','approved')],
            'thresholds_without_industry_awareness':[r['threshold_id'] for r in threshold_rows if not r['industry_awareness']],
            'thresholds_without_regime_awareness':[r['threshold_id'] for r in threshold_rows if not r['regime_awareness']],
            'note':'Static code references do not prove branch reachability or runtime execution; runtime evidence is separately reported.'
        }
    }


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--project-root',default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument('--out-a-root')
    ap.add_argument('--summary-root')
    ap.add_argument('--trend-root')
    ap.add_argument('--output',default='FIS_FAIR_SCORING_FORENSIC_AUDIT.json')
    args=ap.parse_args()
    report=build_audit(args.project_root,args.out_a_root,args.summary_root,args.trend_root)
    with open(args.output,'w',encoding='utf-8') as f: json.dump(report,f,ensure_ascii=False,indent=2)
    print(json.dumps(report['counts'],ensure_ascii=False,indent=2))
    print('report:',args.output)

if __name__=='__main__': main()
