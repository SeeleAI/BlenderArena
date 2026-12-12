#!/usr/bin/env python3
"""Run the full frozen formal benchmark through genuine Codex and Harbor."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import shutil
import statistics
import subprocess
import sys
import time
import traceback
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

def _find_workspace_root():
    configured = os.environ.get("BLENDERArena_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    for parent in Path(__file__).resolve().parents:
        if (parent / "tasks").is_dir() and (parent / "shared_evaluators").is_dir():
            return parent
    return Path.cwd().resolve()


W = _find_workspace_root()
H = W / 'benchmark/harbor'
ROOT = H / 'experiments/provider-formal-qwen-all190-c12-20261113-v1'
PY = W / '.venv/bin/python'
sys.path[:0] = [str(ROOT / 'adapter'), str(ROOT / 'adapter/frozen_helpers'), str(H), str(H / 'scripts')]
from cli_comparison_20261112 import runner as cli
from cli_comparison_20261112.policy import ConcurrencyPolicy
from provider_lab.common import DEFAULT_SECRET, load_credentials, redact, scan_for_secret, sha, write_json
from provider_formal.validation import tree
import runtime_control as host_control

TIMEOUT = 7199
MOTION_VERSION = cli.MOTION_VERSION
read = cli.read
now = cli.now
execute = cli.execute
image_id = cli.image_id
_frozen_ok = False


def guard(root=ROOT, *, full=False, images=False):
    manifest = read(root / 'SELECTION.json')
    if sha(H / 'INDEX.json') != manifest['source_index_sha256'] or sha(H / 'registry.json') != manifest['source_registry_sha256']:
        raise ValueError('Formal baseline changed; no further cases may be dispatched')
    if tree(root / 'adapter') != manifest['adapter_sha256'] or tree(root / 'scoring-v22') != manifest['scoring_v22_sha256']:
        raise ValueError('Frozen adapter or evaluator revision changed')
    if full:
        if sha(Path(manifest['source_english_selection'])) != manifest['source_english_selection_sha256']:
            raise ValueError('Frozen English source manifest changed')
        if tree(root / 'runtime-image') != manifest['runtime_context_sha256']:
            raise ValueError('Runtime image build context changed')
        for e in manifest['cases']:
            entry_guard(e)
    if images:
        report = read(root / 'IMAGE_VALIDATION.json', {})
        if not report.get('passed') or report.get('manifest_sha256') != sha(root / 'SELECTION.json'):
            raise ValueError('Images not validated against this manifest')
    return manifest


def entry_guard(entry):
    for path, key in [('path','staged_tree_sha256'), ('formal_path','formal_tree_sha256'), ('source_path','source_tree_sha256')]:
        if tree(entry[path]) != entry[key]:
            raise ValueError('Frozen case changed: ' + entry['task'] + '/' + entry['case_id'] + '/' + path)


def build():
    manifest = guard(full=True)
    if (ROOT / 'IMAGE_VALIDATION.json').exists():
        raise FileExistsError('Preserve image validation')
    runtime_id = image_id(manifest['runtime_image'])
    # Runtime layers were already built and validated by the successful genuine
    # CLI studies. Every new case gets its own content-addressed public layer.
    execute(['docker','run','--rm','--network=none',runtime_id,'sh','-c',
        'codex --version && claude --version && blender --version'], ROOT / 'validation/runtime-versions.log',90)
    def build_one(entry):
        dest = ROOT / 'validation/images' / entry['name']
        execute(['docker','build','--network=none','-t',entry['image'],str(Path(entry['path'])/'environment')],dest/'build.log')
        actual = image_id(entry['image'])
        execute(['docker','run','--rm','--network=none',actual,'python3','/opt/cli-public-check.py',
            '/app/public/'+entry['case_id'],'/opt/cli-public-hashes.json'],dest/'public-check.log',90)
        return entry['name'], {'image_id':actual,'public_check_passed':True}
    completed = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for name, result in pool.map(build_one, manifest['cases']):
            completed[name] = result
            write_json(ROOT / 'BUILD_PROGRESS.json', {'at':now(),'completed':len(completed),'total':190})
            if len(completed) % 10 == 0:
                print(json.dumps({'phase':'building','completed':len(completed),'total':190}),flush=True)
    write_json(ROOT / 'IMAGE_VALIDATION.json',{'passed':True,'created_at':now(),'manifest_sha256':sha(ROOT/'SELECTION.json'),
        'runtime_image_id':runtime_id,'cases':completed,'build_network':'none','credentials_in_build':False})


def configuration(row, entry, revision='formal-v1'):
    host = urlsplit(read(ROOT/'SELECTION.json')['upstream_base_url']).hostname
    cfg = cli.trial_config(ROOT,row,entry,revision,host)
    cfg['trial_name'] = 'qwen190-' + revision + '-' + row['run_id']
    cfg['environment']['import_path'] = 'runtime_control:PooledDockerEnvironment'
    cfg['environment']['kwargs'] = {'host_policy': str(H / 'configs/host-runtime.json')}
    return cfg


async def preflight():
    from audit_limits import explicit_caps
    from harbor.models.trial.config import TrialConfig
    manifest = guard(full=True,images=True)
    entries = {e['name']:e for e in manifest['cases']}
    for row in manifest['attempts']:
        cfg = configuration(row,entries[row['case_name']])
        TrialConfig.model_validate(cfg)
        if explicit_caps(cfg):
            raise ValueError('Unexpected non-time cap')
    hits = []
    import re
    cjk = re.compile('[\u3400-\u9fff]')
    for base in [ROOT/'tasks', ROOT/'adapter', ROOT/'scoring-v22']:
        for path in base.rglob('*'):
            if not path.is_file() or '__pycache__' in path.parts:
                continue
            if cjk.search(path.name):
                hits.append(str(path))
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            if cjk.search(text):
                hits.append(str(path))
    secret = load_credentials(DEFAULT_SECRET)
    scan = scan_for_secret(ROOT,secret['api_key'])
    result = {'passed':not hits and scan['passed'],'at':now(),'manifest_sha256':sha(ROOT/'SELECTION.json'),
        'formal_configs_checked':190,'english_scan_hits':hits,'secret_scan':scan,'no_non_time_caps':True,'real_model_calls':0,
        'only_current_case_public_in_solver':True,'solver_model':'qwen3.8-max','vlm_model':'gpt-6.1-sol',
        'vlm_effort':'max','initial_concurrency':12}
    write_json(ROOT/'PREFLIGHT.json',result)
    if not result['passed']:
        raise ValueError('Preflight failed; see PREFLIGHT.json')
    print(json.dumps({'preflight_passed':True,'cases':190}),flush=True)


def offline_evaluate(root, entry, trial):
    logs = trial/'trusted-evaluation'
    logs.mkdir(exist_ok=False)
    canonical = Path(entry['path'])/'environment'/entry['public_directory']
    candidate = trial/'artifacts/output'
    candidate.mkdir(parents=True,exist_ok=True)
    mount = lambda source,dest:['--mount',f'type=bind,src={Path(source).resolve()},dst={dest},readonly']
    base = read(root/'IMAGE_VALIDATION.json')['runtime_image_id']
    command = ['docker','run','--rm','--pull=never','--network=none','--read-only','--cpus=4','--memory=16g',
        '--cap-drop=ALL','--security-opt=no-new-privileges','--user',f'{os.getuid()}:{os.getgid()}',
        '--tmpfs','/tmp:rw,size=2g','-e','PYTHONDONTWRITEBYTECODE=1','-e','OMP_NUM_THREADS=4']
    command += mount(canonical,'/public/'+entry['case_id'])+mount(candidate,'/candidate')
    command += mount(Path(entry['path'])/'tests','/tests')
    command += ['--mount',f'type=bind,src={logs.resolve()},dst=/logs/verifier']
    if entry['task']=='L0-3D-08':
        fixture=Path(entry['path'])/'tests/fixture/L0/L0-3D-08'
        command += mount(fixture/'evaluator','/evaluator')+mount(fixture/'private'/entry['case_id'],'/private')
        command += mount(root/'scoring-v22','/revision')
        command += [base,'blender','--background','--factory-startup','--disable-autoexec','--threads','4','--python-exit-code','1',
            '--python','/revision/evaluate.py','--','--case','/public/'+entry['case_id'],'--private','/private',
            '--candidate','/candidate','--output','/logs/verifier/evaluation.json']
    else:
        if entry['task']=='L3-3D-03':
            # A fresh empty tmpfs is writable only for the legacy public link.
            # Private, evaluator, and canonical public mounts remain read-only.
            command += ['--tmpfs',f'/tests/fixture/L3/L3-3D-03/public:rw,size=1m,uid={os.getuid()},gid={os.getgid()}']
        command += [base,'python3','/tests/verify.py','--tests','/tests','--public','/public/'+entry['case_id'],
            '--candidate','/candidate','--logs','/logs/verifier','--timeout',str(TIMEOUT)]
    write_json(logs/'COMMAND.json',command)
    execute(command,logs/'container.log',TIMEOUT+60)
    evaluated=read(logs/'evaluation.json',{})
    expected=MOTION_VERSION if entry['task']=='L0-3D-08' else entry.get('evaluator_version_effective') or entry['evaluator_version']
    if evaluated.get('case_id')!=entry['case_id'] or evaluated.get('evaluator_version')!=expected:
        raise ValueError('Evaluation identity/version mismatch')
    score=evaluated.get('official_score')
    if isinstance(score,bool) or not isinstance(score,(int,float)) or not 0<=score<=1:
        raise ValueError('Invalid evaluator score')
    (logs/'reward.txt').write_text(str(score)+'\n')
    return evaluated


async def controls():
    manifest=guard(images=True)
    selected={}
    for e in manifest['cases']:
        category=e['variant'] if e['task']=='L0-3D-08' else e.get('difficulty_variant') if e['task']=='L3-3D-03' else ''
        selected.setdefault((e['task'],category),e)
    semaphore=asyncio.Semaphore(3)
    rows=[]
    async def control(e,kind):
        async with semaphore:
            trial=ROOT/'validation/offline-controls'/(e['name']+'--'+kind)
            candidate=trial/'artifacts/output'
            candidate.mkdir(parents=True,exist_ok=False)
            public=Path(e['path'])/'environment'/e['public_directory']
            private=Path(e['path'])/'tests/fixture'/e['level']/e['task']/'private'/e['case_id']
            if e['task']=='L0-3D-09':
                if kind=='oracle':
                    shutil.copy2(private/'expected_report.json',candidate/'deformation_report.json')
                else:
                    ids=sorted(p.name for p in (public/'pose_images').iterdir() if p.is_dir())
                    write_json(candidate/'deformation_report.json',{'format':'gamegenbench-deformation-report-v1','task':e['task'],
                        'case_id':e['case_id'],'poses':[{'pose_id':p,'status':'normal','regions':[]} for p in ids]})
            elif kind=='oracle':
                names=({'source_repaired.blend':'source_clean.blend','target_retargeted.blend':'target_clean.blend'}
                    if e['task']=='L3-3D-17' else {e['outputs'][0]:'ground_truth.blend'})
                for target,source in names.items():
                    shutil.copy2(private/'reference'/source,candidate/target)
            else:
                from controls import NOOP_INPUTS
                for target,source in NOOP_INPUTS[e['task']].items():
                    shutil.copy2(public/source,candidate/target)
            try:
                result=await asyncio.to_thread(offline_evaluate,ROOT,e,trial)
                score=result['official_score']
                # An unchanged L3 source can retain legitimate unchanged-stage
                # credit. Check valid bounded output; never change the formula.
                passed=(score>=0.999 if kind=='oracle' else score<=0.00001 if e['task']!='L3-3D-17' else score<0.75)
                row={'task':e['task'],'case_id':e['case_id'],'kind':kind,'score':score,'passed':passed,
                    'evaluator_version':result['evaluator_version'],'result_path':str(trial/'trusted-evaluation/evaluation.json')}
            except Exception as exc:
                row={'task':e['task'],'case_id':e['case_id'],'kind':kind,'passed':False,'error':str(exc),'trial':str(trial)}
            rows.append(row)
            write_json(ROOT/'CONTROLS_PROGRESS.json',{'completed':len(rows),'total':2*len(selected),'results':rows})
            print(json.dumps(row),flush=True)
    await asyncio.gather(*(control(e,kind) for e in selected.values() for kind in ['noop','oracle']))
    report={'passed':all(r['passed'] for r in rows),'at':now(),'controls':rows,'model_api_used':False,
        'manifest_sha256':sha(ROOT/'SELECTION.json')}
    write_json(ROOT/'OFFLINE_EVALUATOR_REGRESSIONS.json',report)
    if not report['passed']:
        raise ValueError('Offline evaluator controls failed')


async def protocol():
    """Exercise the real pinned CLI, upstream model, and tool roundtrip."""
    from harbor.models.trial.config import TrialConfig
    from harbor.trial.trial import Trial
    manifest=guard(images=True)
    source=H/'experiments/cli-comparison-deepseek-qwen-5cases-2repeats-20261112-v3'
    old=read(source/'SELECTION.json')
    entry=next(e for e in old['cases'] if e['kind']=='smoke')
    if tree(entry['path'])!=entry['staged_tree_sha256']:
        raise ValueError('Protocol smoke input changed')
    credential=load_credentials(DEFAULT_SECRET)
    smoke=ROOT/'validation/protocol'
    smoke.mkdir(parents=True,exist_ok=False)
    smoke_manifest={**manifest,'cases':[entry],'models':['qwen3.8-max'],'clients':['codex']}
    write_json(smoke/'SELECTION.json',smoke_manifest)
    env=cli.clean_env()
    os.environ.clear();os.environ.update(env)
    os.environ.update(HARBOR_CLI_CREDENTIAL_FILE=str(DEFAULT_SECRET),HARBOR_CLI_LOCAL_TOKEN=secrets.token_urlsafe(32),
        HARBOR_CLI_MANIFEST=str(smoke/'SELECTION.json'),HARBOR_CLI_BRIDGE_ROOT=str(ROOT/'adapter/cli_comparison_20261112'),
        HARBOR_MODEL_BASE_URL=credential['base_url'],HARBOR_DNS_AUDIT_DIR=str(ROOT/'telemetry'))
    from network_dns import install
    install()
    from cli_comparison_20261112.scoped_network import install as install_subnets
    install_subnets()
    host_control.install_environment_default()
    row={'run_id':'protocol-qwen3.8-max-codex','client':'codex','model':'qwen3.8-max','status':'pending'}
    cfg=cli.trial_config(smoke,row,entry,'ds190-protocol-v1',urlsplit(credential['base_url']).hostname)
    trial=await Trial.create(TrialConfig.model_validate(cfg))
    write_json(smoke/'RUN.json',{'started_at':now(),'trial_dir':str(trial.paths.trial_dir),'no_non_time_caps':True})
    await trial.run()
    metrics=cli.summarize_trial(row,entry,trial.paths.trial_dir)
    import hashlib
    expected={'nonce':'cli-comparison-20261112','sum':139,'sha256':hashlib.sha256(b'cli-comparison-20261112').hexdigest()}
    correct=read(trial.paths.trial_dir/'artifacts/output/answer.json')==expected
    native=[read(Path(m['artifact']).with_name(Path(m['artifact']).name.replace('-metrics.json','-request.json')),{}) for m in metrics]
    tool=any(any(v.get('role')=='tool' for v in b.get('messages',[])) for b in native)
    passed=correct and tool and bool(metrics) and not row['harbor_exception'] and all(m['model']=='qwen3.8-max' for m in metrics)
    write_json(ROOT/'PROTOCOL_VALIDATION.json',{'passed':passed,'at':now(),'manifest_sha256':sha(ROOT/'SELECTION.json'),
        'actual_cli':'codex 0.166.0','model':'qwen3.8-max','tool_roundtrip':tool,'answer_correct':correct,'result':row,
        'trial_dir':str(trial.paths.trial_dir),'protocol':'responses-to-validated-chat-completions','formal_cases_started':0})
    if not passed:
        raise ValueError('Real CLI/model tool smoke did not pass')
    print(json.dumps({'protocol_passed':True,'wall_seconds':row.get('wall_sec'),'upstream_calls':len(metrics)}),flush=True)


async def one(args,manifest,row,entry):
    from harbor.models.trial.config import TrialConfig
    from harbor.trial.trial import Trial
    row.update(status='starting',dispatched_at=now())
    await asyncio.to_thread(entry_guard,entry)
    expected=read(ROOT/'IMAGE_VALIDATION.json')['cases'][entry['name']]['image_id']
    if image_id(entry['image'])!=expected:
        raise ValueError('Case image identity changed')
    cfg=configuration(row,entry,args.revision)
    write_json(ROOT/'configs'/args.revision/(row['run_id']+'.json'),cfg)
    trial=await Trial.create(TrialConfig.model_validate(cfg))
    row.update(trial_dir=str(trial.paths.trial_dir),status='solving')
    await trial.run()
    cli.summarize_trial(row,entry,trial.paths.trial_dir)
    row['solver_finished_at']=now()
    if not row['output_sha256']:
        row['status']='solver_error_missing_output' if row['harbor_exception'] else 'missing_output'
        return
    row['status']='evaluating'
    try:
        result=await asyncio.to_thread(offline_evaluate,ROOT,entry,trial.paths.trial_dir)
        row.update(score=result['official_score'],gate_passed=result['gate_passed'],gate_failures=result.get('gate_failures'),
            evaluator_version=result['evaluator_version'],evaluation_path=str(trial.paths.trial_dir/'trusted-evaluation/evaluation.json'),
            status='completed_with_solver_error' if row['harbor_exception'] else 'completed')
        if entry['task']=='L0-3D-08':
            row['original_v20_score_for_comparison']=result.get('original_v20_score_for_comparison')
    except Exception as exc:
        row.update(status='evaluation_error',evaluation_error=type(exc).__name__)
        raise
    if entry['task']=='L3-3D-03':
        row['status']='judging_vlm'
        try:
            from provider_batch_20261111r2.vlm import from_candidate
            item=read(Path(entry['path'])/'tests/case.json')
            item['_trusted_task_path']=entry['path']
            info=await from_candidate(item,trial.paths.trial_dir/'artifacts/output/character_repaired.blend',trial.paths.trial_dir/'auxiliary-vlm')
            row.update(vlm_status=info.get('status'),vlm_answer=info.get('answer'),vlm_score=info.get('binary_score'),
                vlm_model='gpt-6.1-sol',vlm_reasoning_effort='max',vlm_usage=info.get('usage'),
                vlm_result_path=str(trial.paths.trial_dir/'auxiliary-vlm/judge/RESULT.json'))
            row['status']='completed' if info.get('status')=='completed' else 'completed_vlm_error'
        except Exception as exc:
            row.update(status='completed_vlm_error',vlm_status='judge_error',vlm_answer=None,vlm_error_type=type(exc).__name__)
            write_json(trial.paths.trial_dir/'auxiliary-vlm/ERROR.json',{'status':'judge_error','answer':None,'error_type':type(exc).__name__,
                'detail':redact(traceback.format_exc(),[load_credentials(DEFAULT_SECRET)['api_key']]),'geometry_score_preserved':row['score']})
    row['lifecycle_finished_at']=now()


def status(args,manifest,rows,phase,policy,error=None):
    grouped=[]
    for task in sorted(manifest['task_counts']):
        group=[r for r in rows if r['task']==task]
        scored=[r['score'] for r in group if isinstance(r.get('score'),(float,int))]
        grouped.append({'task':task,'total':len(group),'counts':dict(Counter(r['status'] for r in group)),
            'scored':len(scored),'mean_available_score':statistics.mean(scored) if scored else None})
    data={'updated_at':now(),'phase':phase,'revision':args.revision,'solver_model':'qwen3.8-max','client':'codex',
        'vlm_model':'gpt-6.1-sol','vlm_reasoning_effort':'max','case_count':190,'counts':dict(Counter(r['status'] for r in rows)),
        'policy':policy,'groups':grouped,'cases':rows,'controller_error':error,'historical_results_included':False}
    write_json(ROOT/'STATUS.json',data)
    lines=['# Qwen Full Formal Benchmark','',f'Updated: {data["updated_at"]}. Phase: {phase}.','',
        'Genuine Codex with qwen3.8-max. 190 independent registered cases, one attempt each. Twelve concurrent case lifecycles; adaptive fallback is 8 then 5 on provider capacity or repeated transport errors. ',
        'Solver-only public data, offline canonical evaluation, and separate PNG-only Sol/max auxiliary judging. Queue time is excluded; the 7199-second solver clock includes retries.',
        '', '| Task | Total | Scored | Mean available score | States |','| --- | ---: | ---: | ---: | --- |']
    for g in grouped:
        lines.append(f'| {g["task"]} | {g["total"]} | {g["scored"]} | {g["mean_available_score"]} | {json.dumps(g["counts"])} |')
    lines+=['','| Task | Case | State | Score | Input tokens | Output tokens | Solver wall seconds | VLM |',
        '| --- | --- | --- | ---: | ---: | ---: | ---: | --- |']
    for row in rows:
        lines.append('| '+' | '.join(str(row.get(k,'pending')) for k in ['task','case_id','status','score','client_input_tokens','client_output_tokens','wall_sec','vlm_answer'])+' |')
    (ROOT/'REPORT_EN.md').write_text('\n'.join(lines)+'\n')
    mirror=Path('/tmp/BlenderArena')/ROOT.name
    mirror.mkdir(parents=True,exist_ok=True)
    write_json(mirror/'STATUS.json',data)
    shutil.copy2(ROOT/'REPORT_EN.md',mirror/'REPORT_EN.md')
    return data


async def worker(args):
    credential=load_credentials(DEFAULT_SECRET)
    env=cli.clean_env()
    os.environ.clear();os.environ.update(env)
    os.environ.update(HARBOR_CLI_CREDENTIAL_FILE=str(DEFAULT_SECRET),HARBOR_CLI_LOCAL_TOKEN=secrets.token_urlsafe(32),
        HARBOR_CLI_MANIFEST=str(ROOT/'SELECTION.json'),HARBOR_CLI_BRIDGE_ROOT=str(ROOT/'adapter/cli_comparison_20261112'),
        HARBOR_MODEL_BASE_URL=credential['base_url'],HARBOR_DNS_AUDIT_DIR=str(ROOT/'telemetry'),
        HARBOR_FORMAL_CREDENTIAL_FILE=str(DEFAULT_SECRET),HARBOR_FORMAL_LOCAL_TOKEN=secrets.token_urlsafe(32),
        HARBOR_FORMAL_MANIFEST=str(ROOT/'SELECTION.json'))
    from network_dns import install
    install()
    from cli_comparison_20261112.scoped_network import install as install_subnets
    install_subnets()
    host_control.install_environment_default()
    manifest=guard(full=True,images=True)
    for file in ['PREFLIGHT.json','OFFLINE_EVALUATOR_REGRESSIONS.json','PROTOCOL_VALIDATION.json']:
        check=read(ROOT/file,{})
        if not check.get('passed') or check.get('manifest_sha256')!=sha(ROOT/'SELECTION.json'):
            raise ValueError('Required check not passed: '+file)
    rows=[dict(r) for r in manifest['attempts']]
    pending=list(rows)
    entries={e['name']:e for e in manifest['cases']}
    active={}
    host = host_control.HostControl(H / 'configs/host-runtime.json')
    settings = host.config['qwen']
    adaptive = host_control.FailureLadder(settings['concurrency_levels'], settings['cooldown_seconds'], settings['transport_failure_window_seconds'], settings['transport_failures_before_downgrade'])
    policy={'configured_concurrency':12,'current_limit':12,'active':0,'pending':190,
        'global_active_container_ceiling':manifest['global_active_container_ceiling'],'events':[]}
    status(args,manifest,rows,'running',policy)
    try:
        while pending or active:
            guard()
            for task,row in list(active.items()):
                if row.get('trial_dir'):
                    for metric in cli.live_metrics(Path(row['trial_dir'])):
                        adaptive.observe(metric)
                if task.done():
                    active.pop(task)
                    try:
                        await task
                    except Exception as exc:
                        if row.get('status')!='evaluation_error':
                            row['status']='infrastructure_error'
                        row['error_type']=type(exc).__name__
                        dest=ROOT/'errors'/(row['run_id']+'.log')
                        dest.parent.mkdir(exist_ok=True)
                        dest.write_text(redact(traceback.format_exc(),[credential['api_key'],os.environ['HARBOR_CLI_LOCAL_TOKEN'],os.environ['HARBOR_FORMAL_LOCAL_TOKEN']]))
            load=await asyncio.to_thread(cli.external_load,ROOT)
            limit=max(0,min(adaptive.limit-load['external_same_model_main_containers'],manifest['global_active_container_ceiling']-load['external_harbor_main_containers']))
            if load['host_load_1m']>0.8*load['host_cpus'] or load['memory_available_bytes']<48*1024**3 or time.time()<adaptive.cooldown_until:
                limit=0
            policy.update(current_limit=adaptive.limit,effective_dispatch_limit=limit,last_resource_check=load,events=adaptive.events,
                cooldown_until_epoch=adaptive.cooldown_until or None)
            async def run_with_lease(row, lease):
                try:
                    await one(args,manifest,row,entries[row['case_name']])
                finally:
                    await asyncio.to_thread(host.release_case, lease)
            while pending and len(active)<limit:
                row=pending.pop(0)
                lease = await asyncio.to_thread(host.acquire_case, str(ROOT), 'qwen190-' + args.revision + '-' + row['run_id'])
                if lease is None:
                    pending.insert(0, row)
                    break
                task=asyncio.create_task(run_with_lease(row, lease))
                active[task]=row
            policy.update(active=len(active),pending=len(pending))
            status(args,manifest,rows,'running',policy)
            if pending or active:
                await asyncio.sleep(10)
        final=status(args,manifest,rows,'finished',policy)
        scan=await asyncio.to_thread(scan_for_secret,ROOT,credential['api_key'])
        write_json(ROOT/'SECRET_SCAN.json',scan)
        write_json(ROOT/'COMPLETE.json',{'finished_at':now(),'counts':final['counts'],'controller_completed':True,'secret_scan_passed':scan['passed']})
    except BaseException as exc:
        status(args,manifest,rows,'controller_error',policy,type(exc).__name__)
        raise


def launch(args):
    guard(images=True)
    if (ROOT/'RUN.json').exists():
        raise FileExistsError('Preserve previous run')
    command=[str(PY),str(ROOT/'adapter/cli_comparison_20261112/all_runner.py'),'worker','--revision',args.revision]
    env=cli.clean_env()
    env['PYTHONPATH']=os.pathsep.join([str(ROOT/'adapter'),str(ROOT/'adapter/frozen_helpers'),str(H),str(H/'scripts')])
    with (ROOT/'console-formal-v1.log').open('xb') as stream:
        p=subprocess.Popen(command,cwd=W,env=env,stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
    write_json(ROOT/'RUN.json',{'created_at':now(),'pid':p.pid,'command':command,'manifest_sha256':sha(ROOT/'SELECTION.json'),
        'solver_model':'qwen3.8-max','concurrency':12,'case_count':190})
    print(json.dumps({'started':True,'pid':p.pid,'root':str(ROOT),'cases':190,'concurrency':12}),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase',choices=['build','preflight','controls','protocol','launch','worker'])
    parser.add_argument('--revision',default='formal-v1')
    args=parser.parse_args()
    if args.phase=='build':build()
    elif args.phase=='preflight':asyncio.run(preflight())
    elif args.phase=='controls':asyncio.run(controls())
    elif args.phase=='protocol':asyncio.run(protocol())
    elif args.phase=='launch':launch(args)
    else:asyncio.run(worker(args))


if __name__=='__main__':
    main()
