"""Scan Repair V3 scoring and provenance. No inference in this module."""
from __future__ import annotations
from datetime import datetime, timezone
import hashlib
import itertools
import json
import math
from pathlib import Path
import statistics

HERE = Path(__file__).resolve().parent
ROOT = next((p for p in HERE.parents if (p/'harbor/provider_lab/common.py').is_file()), Path('/benchmark'))
NAMES = []
CRITERIA = ['shape_parts','openings_connections','surface_cleanliness','design_details']
VIEWS = ['view_1','view_2','view_3']


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):value.update(block)
    return value.hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def write(path,value):
    p=Path(path);p.parent.mkdir(parents=True,exist_ok=True)
    temp=p.with_name(p.name+'.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    temp.replace(p)


def load(path):
    return json.loads(Path(path).read_text())


def machine_score(record, config):
    values=record['metrics']['components']
    if any(isinstance(values[k],bool) or not isinstance(values[k],(int,float)) or not math.isfinite(values[k]) or not 0<=values[k]<=1 for k in config['deterministic_component_weights']):
        raise ValueError('invalid_machine_component')
    return sum(100*values[k]*w for k,w in config['deterministic_component_weights'].items())


def validate_assessment(answer,config,profile):
    import jsonschema
    jsonschema.Draft202012Validator(load(HERE/'judge.schema.json')).validate(answer)
    regions={r['region_id'] for r in profile['regions']}
    if not set(answer['unobservable_regions'])<=regions:
        raise ValueError('unknown_unobservable_region')
    if any(issue['region_id'] not in regions for issue in answer['major_issues']):
        raise ValueError('unknown_major_issue_region')
    if answer['status']=='insufficient_evidence':
        return {'status':'needs_evidence','score':None,'regions':answer['unobservable_regions']}
    contradictions=[];seen=set()
    for issue in answer['major_issues']:
        if issue['region_id'] not in regions:
            raise ValueError('unknown_major_issue_region')
        signature=(issue['type'],issue['region_id'])
        if signature in seen:
            raise ValueError('duplicate_major_issue')
        seen.add(signature)
        rule=config['major_failure_rule']['criterion_point_maximum_when_reported'][issue['type']]
        if answer['scores'][rule['criterion']]['points']>rule['maximum']:
            contradictions.append({'issue':list(signature),'criterion':rule['criterion'],'maximum':rule['maximum']})
    total=sum(answer['scores'][k]['points'] for k in CRITERIA)
    return {'status':'needs_review' if contradictions else 'valid','score':total,'contradictions':contradictions}


def aggregate(machine,slots,config):
    result={'status':'evaluation_error','machine_score':machine,'visual_runs':[s.get('score') for s in slots],
            'visual_score':None,'raw_final_score':None,'final_score':None,'major_failure_votes':[],
            'stability_warning':False,'ranking_eligible':False,'production_pass':None}
    if len(slots)!=3:
        result['reason']='three_slots_required';return result
    if any(s['status']!='valid' for s in slots):
        states=[s['status'] for s in slots]
        result.update(status='needs_evidence' if 'needs_evidence' in states else 'needs_review' if 'needs_review' in states else 'evaluation_error',reason='incomplete_or_invalid_three_judgments',slot_states=states)
        return result
    totals=[s['score'] for s in slots]
    v=statistics.median(totals)
    representative=next(i for i,t in enumerate(totals) if t==v)
    per={k:[s['assessment']['scores'][k]['points'] for s in slots] for k in CRITERIA}
    pairs=[]
    for a,b in itertools.combinations(range(3),2):
        if abs(totals[a]-totals[b])<=config['stability']['close_pair_total_difference_max'] and all(abs(per[k][a]-per[k][b])<=config['stability']['close_pair_per_criterion_difference_max'] for k in CRITERIA):
            pairs.append([a+1,b+1])
    result.update(visual_score=v,representative_slot=representative+1,close_pairs=pairs,
                  criterion_scores=per,representative_assessment=slots[representative]['assessment'],
                  stability_warning=max(totals)-min(totals)>config['stability']['warning_total_range_above'] or any(max(x)-min(x)>config['stability']['warning_criterion_range_above'] for x in per.values()))
    if not pairs:
        # All three judgments are valid; disagreement is recorded, not discarded.
        v=statistics.mean(totals)
        representative=min(range(3),key=lambda i:(abs(totals[i]-v),i))
        result.update(visual_score=v,visual_aggregation='arithmetic_mean_no_close_pair',
                      disagreement_fallback_applied=True,stability_warning=True,
                      representative_slot=representative+1,
                      representative_assessment=slots[representative]['assessment'],
                      representative_assessment_is_aggregate=False)
    else:
        result.update(visual_aggregation='median_with_close_pair',disagreement_fallback_applied=False,
                      representative_assessment_is_aggregate=False)
    votes={}
    for number,slot in enumerate(slots,1):
        for issue in slot['assessment']['major_issues']:
            key=(issue['type'],issue['region_id'])
            votes.setdefault(key,[]).append(number)
    vote_rows=[{'type':key[0],'region_id':key[1],'slots':value,'votes':len(value)} for key,value in sorted(votes.items())]
    majority=[r for r in vote_rows if r['votes']>=config['major_failure_rule']['votes_required']]
    raw=config['aggregation']['machine_weight']*machine+config['aggregation']['visual_weight']*v
    result.update(status='scored',reason=None,raw_final_score=raw,final_score=min(raw,config['major_failure_rule']['final_score_cap']) if majority else raw,
                  major_failure_votes=vote_rows,major_failure_cap_applied=bool(majority),applied_cap=config['major_failure_rule']['final_score_cap'] if majority else None)
    return result


def prompt(config,profile):
    body=(HERE/'JUDGE_PROMPT_CN.md').read_text().split('\n---\n',2)[1].strip()
    return body.replace('{trusted_brief}',profile['trusted_brief']).replace('{required_regions_with_view_ids}',json.dumps(profile['regions'],ensure_ascii=False)).replace('{judge_schema_json}',json.dumps(load(HERE/'judge.schema.json'),ensure_ascii=False,separators=(',',':')))


def implementation_hashes():
    return {p.name:sha(p) for p in sorted(HERE.iterdir()) if p.is_file() and p.suffix in ('.py','.json','.md')}
