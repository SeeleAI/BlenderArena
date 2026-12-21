"""Host-side PNG-only judge review and V3 aggregation."""
import asyncio
from pathlib import Path
from .core import HERE,load,sha,write,aggregate,implementation_hashes,now
from .provider import Runtime


async def visual(batch):
    batch=Path(batch);offline=load(batch/'OFFLINE_RESULT.json');cfg=load(HERE/'config.json')
    if offline['status']=='submission_invalid':return offline
    if offline['status']!='ready_for_visual_review':raise RuntimeError('offline_preparation_not_complete')
    manifest=load(batch/'evidence/candidate/manifest.json');machine=load(batch/'machine_metrics.json')
    if (manifest['source_sha256']!=offline['source_sha256'] or manifest['reference_sha256']!=offline['reference_sha256']
        or manifest['candidate_cache_sha256']!=sha(batch/'evaluated_mesh.npz')
        or manifest['profile_sha256']!=sha(batch/'task_profile.json')
        or machine['source_sha256']!=offline['source_sha256'] or machine['machine_score']!=offline['machine_score']):
        raise RuntimeError('offline_source_geometry_or_profile_binding_mismatch')
    runtime=Runtime(batch)
    judge={'request_model':runtime.request_model,'base_url':runtime.secret['base_url']}
    run={'version':cfg['version'],'started_at':now(),'implementation_hashes':implementation_hashes(),'judge':judge,
         'profile_sha256':sha(batch/'task_profile.json'),'offline_result_sha256':sha(batch/'OFFLINE_RESULT.json'),
         'evidence_manifests':{'candidate':sha(batch/'evidence/candidate/manifest.json')}}
    path=batch/'RUN.json'
    if path.exists():
        old=load(path)
        if old.get('judge')!=judge:
            raise RuntimeError('frozen_evaluation_changed:judge; start a new run for this judge model and endpoint')
        for k in ('implementation_hashes','profile_sha256','offline_result_sha256','evidence_manifests'):
            if old[k]!=run[k]:raise RuntimeError('frozen_evaluation_changed:'+k)
    else:write(path,run)
    slots=await asyncio.gather(*(runtime.judge('candidate',i) for i in (1,2,3)))
    successful=[s for s in slots if s.get('metadata',{}).get('status')=='completed']
    ids=[s['metadata'].get('response_id') for s in successful]
    if None in ids or len(ids)!=len(set(ids)):raise RuntimeError('missing_or_reused_response_id')
    for slot in slots:
        meta=slot.get('metadata',{})
        if slot['status']=='valid' and meta.get('status')!='completed':
            raise RuntimeError('missing_completed_judge_metadata')
        if meta.get('status')=='completed' and (meta.get('model')!=runtime.request_model or
                meta.get('returned_model')!=runtime.request_model or meta.get('base_url')!=judge['base_url']):
            raise RuntimeError('unexpected_judge_identity')
    result=aggregate(offline['machine_score'],slots,cfg)
    authority='scan_repair_v3_deterministic_sol3' if runtime.request_model=='gpt-6.1-sol' else 'scan_repair_v3_deterministic_judge3'
    result.update(score=result['final_score'],formal_score=result['final_score'],evaluation_revision=cfg['version'],
                  score_authority=authority,judge=judge,human_calibrated=False,vlm_used=True,
                  profile_sha256=run['profile_sha256'],source_sha256=offline['source_sha256'],
                  reference_sha256=offline['reference_sha256'],slot_results=slots,
                  machine_metrics_sha256=sha(batch/'machine_metrics.json'),source_metadata=offline['source_metadata'])
    write(batch/'evaluation.json',result)
    return result
