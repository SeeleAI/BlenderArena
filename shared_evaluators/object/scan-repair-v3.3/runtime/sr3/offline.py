"""Network-free extraction, deterministic measurements and evaluator renders."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from .core import HERE,load,sha,write,now,machine_score,VIEWS


def prepare(candidate,private,profile_path,output,blender='blender'):
    import numpy as np
    from .geometry import Reference
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    private=Path(private);candidate=Path(candidate)
    if not candidate.is_file():
        result={'status':'submission_invalid','score':0.0,'final_score':0.0,'reason':'missing_repaired_blend','vlm_used':False}
        write(output/'OFFLINE_RESULT.json',result);return result
    started=time.monotonic();source_hash=sha(candidate);payload=output/'evaluated_mesh.npz'
    command=[str(blender),'-b','--threads','2','--factory-startup','--disable-autoexec',str(candidate),
             '--python-exit-code','37','--python',str(HERE/'extract_blender.py'),'--',str(payload)]
    with (output/'extract.log').open('w') as log:
        process=subprocess.run(command,stdout=log,stderr=subprocess.STDOUT,timeout=240)
    if process.returncode or not payload.is_file():
        # A runtime crash/timeout is not evidence that the solver submitted bad geometry.
        raise RuntimeError('extraction_failed_see_extract_log')
    metadata=load(payload.with_suffix('.json'))
    if not metadata['blender_version'].startswith('5.1.2'):raise RuntimeError('wrong_evaluator_blender_version')
    if metadata['external_libraries'] or metadata.get('geometry_external_dependencies'):
        result={'status':'submission_invalid','score':0.0,'final_score':0.0,'reason':'forbidden_external_geometry_dependency','checks':metadata,'vlm_used':False}
        write(output/'OFFLINE_RESULT.json',result);return result
    reference=private/'gt/reference.npz';geom_cfg=load(HERE/'geometry_config.json')
    with np.load(reference) as ref,np.load(payload) as mesh:
        measured=Reference(ref['gt_vertices'],ref['gt_faces'],geom_cfg,ref['void_rays']).evaluate(mesh['vertices'],mesh['faces'])
    cfg=load(HERE/'config.json');record={'metrics':measured};d=machine_score(record,cfg)
    write(output/'machine_metrics.json',{'metrics':measured,'machine_score':d,'source_sha256':source_hash,
          'reference_sha256':sha(reference),'geometry_sha256':sha(HERE/'geometry.py'),
          'geometry_config_sha256':sha(HERE/'geometry_config.json'),'extractor_sha256':sha(HERE/'extract_blender.py')})
    write(output/'task_profile.json',load(profile_path))
    jobs={'reference_container':str(reference),'reference_sha256':sha(reference),
          'items':[{'artifact':'candidate','source_sha256':source_hash,'cache_container':str(payload),'cache_sha256':sha(payload)}]}
    write(output/'render_jobs.json',jobs)
    with (output/'render.log').open('w') as log:
        process=subprocess.run([sys.executable,str(HERE/'container_render.py'),'--batch',str(output)],stdout=log,stderr=subprocess.STDOUT,timeout=360)
    if process.returncode:raise RuntimeError('evidence_render_failed_see_render_log')
    if sha(candidate)!=source_hash:raise RuntimeError('source_changed_during_extraction')
    for v in VIEWS:
        if not (output/'evidence/candidate/candidate'/(v+'.png')).is_file():raise RuntimeError('missing_evidence_image')
    result={'status':'ready_for_visual_review','score':None,'machine_score':d,'source_sha256':source_hash,
            'reference_sha256':sha(reference),'source_metadata':metadata,'elapsed_seconds':time.monotonic()-started,
            'profile_sha256':sha(output/'task_profile.json'),'manifest_sha256':sha(output/'evidence/candidate/manifest.json'),
            'version':cfg['version'],'prepared_at':now(),'vlm_used':False}
    write(output/'OFFLINE_RESULT.json',result);return result


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for name in ('candidate','private','profile','output'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--blender',default='blender');a=p.parse_args()
    try:r=prepare(a.candidate,a.private,a.profile,a.output,a.blender)
    except Exception as exc:
        write(a.output/'OFFLINE_RESULT.json',{'status':'evaluation_error','score':None,'error_type':type(exc).__name__,'reason':str(exc)})
        raise
    print(json.dumps({k:r.get(k) for k in ('status','machine_score','reason')},ensure_ascii=False),flush=True)
