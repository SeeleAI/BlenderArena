"""Standalone five-path evaluator for seven general LOD V3 tasks."""
from __future__ import annotations
import argparse, hashlib, json, math, os, subprocess, sys, traceback
from pathlib import Path
from collections import defaultdict
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE/'_shared'))
from face_count_runner import run_face_count
import metrics


def read(path):return json.loads(Path(path).read_text())
def write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,indent=2,allow_nan=False)+'\n')


def worker(a, folder, role, asset, tier, cfg, profile, bounds=None, audit_only=False):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    job={'asset':str(asset),'output':str(folder),'worklight':cfg['worklight'],'tier':tier,
         'profile':profile,'scales':['near','far'] if role in {'source','LOD1'} else ['far'],
         'source_bounds':bounds,'audit_only':audit_only}
    if role=='preserved_LOD0':
        job.update(scales=['far'],view_indices=[0,2,4,6],lighting_indices=[0])
    (folder/'manifest.json').unlink(missing_ok=True)
    write(folder/'job.json',job)
    with (folder/'worker.log').open('w') as log:
        proc=subprocess.run([str(a.blender),'-b','--factory-startup','--disable-autoexec','--python-exit-code','1','-t','2','--python',str(HERE/'render_worker.py'),'--',str(folder/'job.json')],stdout=log,stderr=subprocess.STDOUT,timeout=1200)
    manifest=folder/'manifest.json'
    if not manifest.is_file():raise ValueError('render_worker_receipt_missing')
    row=read(manifest)
    if row['status'] in {'measurement_error','evaluation_error'}:raise ValueError('render_worker_measurement_failed')
    if proc.returncode and row['status'] not in {'submission_invalid','load_invalid'}:raise ValueError('render_worker_process_failed')
    return row


def evaluate(a):
    cfg=read(a.private/'gt/case.json');profile=read(a.private/'gt/profile.json')
    evidence=a.output.with_suffix('.evidence');evidence.mkdir(parents=True,exist_ok=True)
    base={'question_id':cfg['question_id'],'evaluator_version':profile['evaluator_version'],
          'input_revision':'lod-general-v3','rubric_mode':'general_only','max_score':100,
          'ranking_eligible':False,'formal_score_authority':'undecided','score_authority':'candidate_only',
          'profile_sha256':hashlib.sha256((a.private/'gt/profile.json').read_bytes()).hexdigest(),
          'evaluator_code_sha256':{str(p.relative_to(HERE)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(HERE.rglob('*.py'))}}
    version=subprocess.run([str(a.blender),'--version'],capture_output=True,text=True,timeout=30)
    if not version.stdout.startswith('Blender 5.1.2'):raise ValueError('blender_version_mismatch')
    tiers={}; candidates={};faces={}
    for tier in ['LOD1','LOD2']:
        path=a.candidate/cfg['outputs'][tier]
        if not path.is_file():tiers[tier]={'valid':False,'reason':'required_output_missing'};continue
        receipt=run_face_count(a.blender,HERE/'_shared/face_count_blender.py',cfg['engine_question_id'],path,int(tier[-1]),evidence)
        faces[tier]=receipt
        if receipt['status']=='evaluation_error':raise ValueError('face_count_evaluation_error')
        if receipt['status']!='ok' or not receipt.get('finite_geometry') or receipt.get('triangles',0)<=0:
            tiers[tier]={'valid':False,'reason':'invalid_geometry'};continue
        if receipt['triangles']>cfg['budgets'][tier]:tiers[tier]={'valid':False,'reason':'triangle_budget_exceeded'};continue
        candidates[tier]=path
    base['face_counts']=faces
    if not candidates:
        tiers,total=metrics.compose(tiers,profile['weights'],profile['tier_weights'])
        return {**base,'status':'submission_invalid','score':total,'delivery_valid':False,'tiers':tiers}
    source_path=a.public/'input/asset.blend'
    source=worker(a,evidence/'source','source',source_path,0,cfg,profile)
    if source['status']!='ok':raise ValueError('invalid_evaluator_source_asset')
    if len(source['layers'])!=1:raise ValueError('reference_requires_one_canonical_render_layer')
    package_valid=True
    if cfg['worklight']:
        package=worker(a,evidence/'preserved_LOD0','source',next(iter(candidates.values())),0,cfg,profile,source['bounds'],audit_only=True)
        package_valid=package['status']=='ok'
        if package_valid:
            # LOD0 must be visually preserved; use the same shared quality path.
            preserved=worker(a,evidence/'preserved_LOD0_quality','preserved_LOD0',next(iter(candidates.values())),0,cfg,profile,source['bounds'])
            if preserved['status']!='ok':package_valid=False
            else:
                reference=[r for r in source['frames'] if r['scale']=='far' and r['lighting']==0 and r['view'] in [0,2,4,6]]
                actual={(r['layer'],r['view'],r['lighting']):r for r in preserved['frames'] if r['scale']=='far'}
                checks=[metrics.compare(s,actual[(layer['view_layer'],s['view'],s['lighting'])],128,profile['quality']['LOD1'],source['diagonal']) for s in reference for layer in preserved['layers']]
                package_valid=all(min(row[k] for k in ['silhouette_occupancy','macro_shape','material_appearance'])>=95 for row in checks)
                write(evidence/'LOD0_preservation.json',{'passed':package_valid,'checks':checks})
    manifests={};dimension_rows={}
    for tier,path in candidates.items():
        candidate=worker(a,evidence/tier,tier,path,int(tier[-1]),cfg,profile,source['bounds'])
        if candidate['status']!='ok':tiers[tier]={'valid':False,'reason':candidate.get('code','candidate_cold_open_failed')};continue
        manifests[tier]=candidate;scale='near' if tier=='LOD1' else 'far';rows=[]
        refs={(r['view'],r['lighting']):r for r in source['frames'] if r['scale']==scale}
        for c in candidate['frames']:
            if c['scale']!=scale or c['view']>=8:continue
            for size in profile['sizes_px'][tier]:
                measured=metrics.compare(refs[(c['view'],c['lighting'])],c,size,profile['quality'][tier],source['diagonal'])
                rows.append({'view':c['view'],'lighting':c['lighting'],'layer':c['layer'],**measured})
        dimensions={k:metrics.reduce_views([row[k] for row in rows]) for k in ['silhouette_occupancy','macro_shape','material_appearance']}
        src0=next(r for r in source['frames'] if r['scale']==scale and r['view']==0 and r['lighting']==0)
        srcj=next(r for r in source['frames'] if r['scale']==scale and r['view']==8)
        orbits=[]
        for layer in candidate['layers']:
            group=[r for r in candidate['frames'] if r['scale']==scale and r['layer']==layer['view_layer'] and r['lighting']==0]
            ca=next(r for r in group if r['view']==0);cj=next(r for r in group if r['view']==8)
            orbits.append(metrics.orbit_score(src0,srcj,ca,cj,profile['orbit_error']))
        tiers[tier]={'valid':True,'dimensions':dimensions,'orbit':orbits,'triangles':faces[tier]['triangles'],'budget':cfg['budgets'][tier]}
        dimension_rows[tier]=rows
    transition=[]
    if all(tiers[t].get('valid') for t in ['LOD1','LOD2']):
        first=[r for r in manifests['LOD1']['frames'] if r['scale']=='far' and r['view']<8]
        second=[r for r in manifests['LOD2']['frames'] if r['scale']=='far' and r['view']<8]
        # Cross every enabled nonempty layer: no privileged good layer is selected.
        for arow in first:
            for brow in second:
                if (arow['view'],arow['lighting'])==(brow['view'],brow['lighting']):
                    transition.append(metrics.transition_score(arow,brow,profile['transition_error'],profile['flip_ppd']))
    transition_value=metrics.reduce_views([x['score'] for x in transition]) if transition else None
    for tier,row in tiers.items():
        if row.get('valid'):
            orbit_value=metrics.reduce_views([x['score'] for x in row['orbit']])
            row['dimensions']['view_transition_stability']=orbit_value if transition_value is None else .5*orbit_value+.5*transition_value
    write(evidence/'NUMERIC_METRICS.json',{'tiers':tiers,'per_frame':dimension_rows,'transition':transition,'profile':profile})
    if a.diagnostic_only:
        return {**base,'status':'diagnostic_only','score':None,'package_valid':package_valid,'delivery_valid':package_valid and all(r.get('valid') for r in tiers.values()),'tiers':tiers,'semantic_scores':'not_requested','evidence':str(evidence)}
    if not package_valid:
        return {**base,'status':'submission_invalid','score':0.,'quality_score':None,'package_valid':False,
                'package_failure':'required_LOD0_missing_or_visibly_modified','delivery_valid':False,
                'tiers':tiers,'semantic_scores':'not_requested_invalid_package','evidence':str(evidence)}
    valid={t:manifests[t] for t,row in tiers.items() if row.get('valid')}
    if valid:
        import visual
        semantic=visual.evaluate(source,valid,evidence/'vlm')
        for tier,row in semantic.items():tiers[tier]['dimensions']['semantic_usability']=row['score'];tiers[tier]['semantic_evidence']=row
    tiers,total=metrics.compose(tiers,profile['weights'],profile['tier_weights'])
    complete=package_valid and all(r.get('valid') for r in tiers.values())
    return {**base,'status':'passed' if complete and total>=80 else ('partial' if complete else 'submission_invalid'),
            'score':total if package_valid else 0.,'quality_score':total,'delivery_valid':complete,'package_valid':package_valid,'tiers':tiers,
            'tier_weights':profile['tier_weights'],'evidence':str(evidence)}


def main():
    parser=argparse.ArgumentParser()
    for n in ['public','private','candidate','output','blender']:parser.add_argument('--'+n,type=Path,required=True)
    parser.add_argument('--diagnostic-only',action='store_true')
    a=parser.parse_args()
    for n in ['public','private','candidate','output','blender']:setattr(a,n,getattr(a,n).resolve())
    try:result=evaluate(a)
    except Exception as exc:
        traceback.print_exc();cfg=read(a.private/'gt/case.json')
        result={'question_id':cfg['question_id'],'evaluator_version':'lod-use-scale-v3.0','status':'evaluation_error','score':None,'error_type':type(exc).__name__,'error_code':str(exc)[:120]}
    write(a.output,result)
    print(json.dumps({k:result.get(k) for k in ['question_id','status','score']}))
    return 2 if result['status']=='evaluation_error' else 0


if __name__=='__main__':raise SystemExit(main())
