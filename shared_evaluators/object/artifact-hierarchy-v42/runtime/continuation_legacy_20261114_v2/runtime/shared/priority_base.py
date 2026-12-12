#!/usr/bin/env python3
"""Prepare and supervise five model runs for the user's selected object cases."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import csv
import fcntl
import hashlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time
import traceback

def _find_workspace_root():
    configured = os.environ.get("BLENDERArena_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    for parent in Path(__file__).resolve().parents:
        if (parent / "tasks").is_dir() and (parent / "shared_evaluators").is_dir():
            return parent
    return Path.cwd().resolve()


WORKSPACE = _find_workspace_root()
HARBOR = WORKSPACE / 'benchmark/harbor'
OBJECT = HARBOR / 'object'
DEFAULT_ROOT = HARBOR / 'experiments/object-priority-five-models-20261113-v2'
SOURCE_CSV = WORKSPACE / 'doc/blenderarena_object_character_20261113/BlenderArena_Object_Character_Test_List.csv'
PYTHON = WORKSPACE / '.venv/bin/python'
CREDENTIAL = (Path.home() / ".config/harbor-secrets/new-provider.json")
BIN_ROOT = Path('${CODEX_APP_SERVER_ROOT}')
CHAT_SOURCE = HARBOR / 'experiments/provider-formal-qwen-all190-c12-20261113-v1/adapter/cli_comparison_20261112'
CHECKER = HARBOR / 'experiments/provider-formal-deepseek-all190-c5-20261112-v1/runtime-image/check_public.py'
POLICY = HARBOR / 'configs/host-runtime.json'
MODELS = {'sol-max': 'gpt-6.1-sol', 'astra-max': 'gpt-6-astra',
          'luna-max': 'gpt-6-luna', 'deepseek': 'deepseek-flash', 'qwen': 'qwen3.8-max'}
GROUPS = {'gpt': {'models': ['sol-max', 'astra-max', 'luna-max'], 'concurrency': 10},
          'deepseek': {'models': ['deepseek'], 'concurrency': 8},
          'qwen': {'models': ['qwen'], 'concurrency': 5}}
TIMEOUT = 7199


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.' + secrets.token_hex(5) + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    tmp.replace(path)


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def tree(root):
    result = {}
    for p in sorted(Path(root).rglob('*')):
        if '__pycache__' in p.parts or p.suffix == '.pyc':
            continue
        if p.is_symlink():
            raise ValueError('Unexpected source symlink: ' + str(p))
        if p.is_file():
            result[p.relative_to(root).as_posix()] = sha(p)
    return result


def normalized(value):
    return re.sub('[^a-z0-9]', '', value.lower())


def select(rows, cases):
    selected = []
    for row in rows:
        if row['范围'].lower() != 'object':
            continue
        question = row['题目定位键']
        matches = [c for c in cases if normalized(c['question_id']) == normalized(question)]
        if not matches and re.fullmatch(r'(GF|T2T)-\d+', question):
            matches = [c for c in cases if c['question_id'].split('/')[-1] == question]
        if len(matches) > 1:
            raise ValueError('Ambiguous selected question: ' + question)
        selected.append({'selection_row': int(row['序号']), 'selection_question': question,
            'track': row['Track'], 'case': matches[0] if matches else None})
    keys = [r['case']['case_key'] for r in selected if r['case']]
    if len(keys) != len(set(keys)):
        raise ValueError('The selection maps more than one row to the same object case')
    return selected


def clean_env():
    env = dict(os.environ)
    for key in list(env):
        if key.startswith(('CODEX_', 'CLAUDE_', 'OPENAI_', 'ANTHROPIC_', 'HARBOR_', 'OBJECT_PRIORITY_')) or key == 'CLAUDECODE':
            env.pop(key)
    env.update(PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1', LITELLM_TELEMETRY='false')
    return env


def modify_addition(task, category):
    """Change transport only; preserve geometry, weights, GT and public inputs."""
    edits = []
    if category not in {'component_assembly', 'geometry_optimization_lod'}:
        return edits
    upstream = task / 'tests/upstream'
    for path in sorted(upstream.glob('*.py')):
        original = text = path.read_text()
        if path.name in {'vlm.py', 'vlm_runtime.py'}:
            text = text.replace("'max_output_tokens':2200", "'reasoning':{'effort':'max'}")
            text = text.replace("'max_output_tokens':1800", "'reasoning':{'effort':'max'}")
            text = text.replace("MODEL='gpt-6.1-sol'", "MODEL='gpt-6.1-sol'")
            text = text.replace("if model!=MODEL:", "if model not in (MODEL,'gpt-6.1-sol'):")
            text = text.replace('timeout=(30,180)', 'timeout=(30,7199)')
            text = text.replace('urlopen(req,timeout=180)', 'urlopen(req,timeout=7199)')
        if text != original:
            path.write_text(text)
            edits.append({'path': str(path.relative_to(task)), 'before_sha256': hashlib.sha256(original.encode()).hexdigest(),
                          'after_sha256': sha(path), 'scope': 'fixed judge model, max effort and time-only transport'})
    bridge = task / 'tests/harbor_bridge.py'
    original = bridge.read_text()
    text = original.replace('import hashlib\n', 'import hashlib\nimport os\n')
    text = text.replace('if meta["requires_isolated_vlm_adapter"]:',
        'if meta["requires_isolated_vlm_adapter"] and os.environ.get("HARBOR_PRIORITY_VLM_ISOLATED") != "1":')
    if text == original:
        raise ValueError('Expected isolated-VLM guard is absent')
    bridge.write_text(text)
    edits.append({'path': 'tests/harbor_bridge.py', 'before_sha256': hashlib.sha256(original.encode()).hexdigest(),
                  'after_sha256': sha(bridge), 'scope': 'require explicitly installed isolated VLM gateway'})
    meta = read(task / 'tests/harbor_case.json')
    meta['upstream_sha256'] = tree(upstream)
    meta['priority_adapter'] = 'isolated-gpt61-sol-max-time-only-v1'
    write(task / 'tests/harbor_case.json', meta)
    return edits


def prepare(root):
    if root.exists():
        raise FileExistsError('Preserve the existing priority batch: ' + str(root))
    check = subprocess.run([str(PYTHON), '-B', str(OBJECT / 'tools/manage.py'), 'verify'],
        capture_output=True, text=True, check=True, timeout=180)
    validation = json.loads(check.stdout)
    if validation.get('passed') is not True:
        raise ValueError('Object collection checksum verification failed')
    root.mkdir(parents=True)
    write(root / 'SOURCE_OBJECT_VALIDATION.json', validation)
    shutil.copy2(SOURCE_CSV, root / 'SOURCE_SELECTION.csv')
    source_rows = list(csv.DictReader(SOURCE_CSV.open(encoding='utf-8-sig', newline='')))
    selection = select(source_rows, read(OBJECT / 'INDEX.json')['cases'])
    runtime = root / 'runtime'
    for kind in ['external', 'modeling']:
        shutil.copytree(OBJECT / 'runtime' / kind, runtime / kind,
            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        (runtime / kind / 'provider_formal/transport.py').write_text(
            '"""Per-trial upstream credentials stay in a trusted sidecar."""\n'
            'from object_priority_runtime import gateway\n')
    shutil.copytree(CHAT_SOURCE, runtime / 'chat/cli_comparison_20261112',
        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    shared = runtime / 'shared'
    shared.mkdir()
    scripts = HARBOR / 'scripts'
    for source, dest in [('object_priority_runtime_20261113.py', 'object_priority_runtime.py'),
                         ('object_priority_gateway_20261113.py', 'object_priority_gateway.py'),
                         ('audit_limits.py', 'audit_limits.py')]:
        shutil.copy2(scripts / source, shared / dest)
    for source in [HARBOR / 'runtime_control.py', HARBOR / 'network_dns.py']:
        shutil.copy2(source, shared / source.name)
    shutil.copy2(CHECKER, shared / 'check_public.py')
    checker = (shared / 'check_public.py').read_text()
    checker = checker.replace("assert p==root/'output' and p.resolve()==pathlib.Path('/app/output'),str(p)",
        "assert (p==root/'output' and p.resolve()==pathlib.Path('/app/output')) or (p==root/'result' and p.resolve()==pathlib.Path('/app/output/result')),str(p)")
    (shared / 'check_public.py').write_text(checker)
    shutil.copy2(Path(__file__), root / 'controller.py')
    old = read(HARBOR / 'experiments/passed-followup-topology21-gpt-all144-deepseek-20261113-v1/MANIFEST.json')
    entries, held = [], []
    for row in selection:
        case = row['case']
        if case is None:
            held.append({k:v for k,v in row.items() if k != 'case'} | {'state': 'missing_package', 'reason': 'Not present in the object collection'})
            continue
        if case['question_id'] == 'HERO-03-Materials':
            held.append({k:v for k,v in row.items() if k != 'case'} | {'case_key':case['case_key'],
                'state':'excluded_data_review', 'reason':'Public input equals private reference; preserve the existing user review decision'})
            continue
        source_task = OBJECT / case['task_directory']
        task = source_task
        edits = []
        addition = case['status'] != 'prepared'
        if addition:
            task = root / 'tasks' / case['case_key']
            shutil.copytree(source_task, task, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            edits = modify_addition(task, case['category'])
        import tomllib
        cfg = tomllib.loads((task / 'task.toml').read_text())
        public_original = OBJECT / case['public_directory']
        public_rel = public_original.relative_to(source_task / 'environment')
        public = task / 'environment' / public_rel
        public_sha = tree(public)
        if public_sha != case['public_sha256']:
            raise ValueError('Selected public inputs differ from the formal object version')
        identifier = cfg['environment']['workdir'].rstrip('/').split('/')[-1]
        base = read(OBJECT / 'runtime' / case['runtime'] / 'MANIFEST.json')
        binding = next((e for e in base['cases'] if e.get('question_id') == case['question_id']
            or e.get('name') == case.get('source_index_task_name')), {})
        binding = {**binding, 'name':task.name, 'path':str(task), 'question_id':case['question_id'],
            'case_id':identifier, 'public_directory':public_rel.as_posix(), 'public_sha256':public_sha,
            'staged_task_sha256':tree(task), 'reuse_trial':None, 'possible_reuse_trial':None}
        entry = {k:case.get(k) for k in ['case_key','question_id','category','runtime','score_version','requires_vlm']}
        entry.update(selection_row=row['selection_row'], selection_question=row['selection_question'],
            name=task.name, path=str(task), source_path=str(source_task), source_task_sha256=tree(source_task),
            task_sha256=tree(task), case_id=identifier, public_directory=public_rel.as_posix(),
            public_sha256=public_sha, image=cfg['environment'].get('docker_image') or case['image'],
            local_image_id=case.get('local_image_id'), verifier_import_path=case.get('verifier_import_path'),
            verifier_timeout_sec=TIMEOUT if case.get('requires_vlm') else min(TIMEOUT,case['verifier_timeout_sec']),
            addition=addition, transport_edits=edits, binding=binding)
        if addition and entry['requires_vlm']:
            entry['verifier_import_path'] = 'object_priority_runtime:AdditionVerifier'
        entries.append(entry)
    manifest = {'schema':'object-priority-five-models-v1', 'created_at':now(), 'source_selection':str(SOURCE_CSV),
        'source_selection_sha256':sha(SOURCE_CSV), 'source_object_index_sha256':sha(OBJECT / 'INDEX.json'),
        'source_object_release':read(OBJECT / 'RELEASE.json'), 'source_rows':len(source_rows),
        'selected_object_rows':len(selection), 'eligible_cases':len(entries), 'held':held, 'models':MODELS,
        'groups':GROUPS, 'base_url':old['base_url'], 'credential_file':str(CREDENTIAL),
        'bridge_image_id':old['bridge_image_id'], 'solver_timeout_sec':TIMEOUT, 'vlm_model':'gpt-6.1-sol',
        'vlm_reasoning_effort':'max', 'time_limits_only':True, 'reuse_historical_solver_results':False,
        'old_runs_modified':False, 'ranking_eligible':False, 'publish_to_harbor_hub':False, 'cases':entries}
    for model_key, model in MODELS.items():
        for kind in ['external','modeling']:
            binding = read(OBJECT / 'runtime' / kind / 'MANIFEST.json')
            binding.update(model=model, solver_model=model, vlm_model='gpt-6.1-sol',
                base_url=manifest['base_url'], reuse_from=None,
                cases=[e['binding'] for e in entries if e['runtime']==kind])
            write(root / 'bindings' / model_key / kind / 'MANIFEST.json', binding)
    write(root / 'MANIFEST.json', manifest)
    admission = {e['case_key']:{'state':'needs_image_validation' if not e['addition'] else 'needs_build_and_controls',
        'ready':False} for e in entries}
    write(root / 'ADMISSION.json', admission)
    write(root / 'FROZEN.json', {'manifest_sha256':sha(root/'MANIFEST.json'), 'runtime_sha256':tree(runtime),
        'bindings_sha256':tree(root/'bindings'), 'controller_sha256':sha(root/'controller.py')})
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['selection_row','selection_question','object_question','case_key','initial_state','task_path'])
    for e in entries:
        writer.writerow([e['selection_row'],e['selection_question'],e['question_id'],e['case_key'],
            admission[e['case_key']]['state'],e['path']])
    for e in held:
        writer.writerow([e['selection_row'],e['selection_question'],'',e.get('case_key',''),e['state'],''])
    (root/'SELECTION_MAP.csv').write_text(output.getvalue(),encoding='utf-8-sig')
    return {'prepared':True,'root':str(root),'selected_object_rows':len(selection),'eligible_cases':len(entries),
        'existing_ready_configurations':sum(not e['addition'] for e in entries),
        'new_adaptations':sum(e['addition'] for e in entries),'held':held,'new_model_requests':0}


def guard(root, entry=None, full=False):
    sealed = read(root / 'FROZEN.json')
    manifest = read(root / 'MANIFEST.json')
    if sha(root/'MANIFEST.json') != sealed['manifest_sha256'] or sha(SOURCE_CSV)!=manifest['source_selection_sha256']:
        raise ValueError('Priority selection or sealed manifest changed')
    if sha(OBJECT/'INDEX.json')!=manifest['source_object_index_sha256']:
        raise ValueError('Object baseline changed; stop further dispatch')
    if full and (tree(root/'runtime')!=sealed['runtime_sha256'] or tree(root/'bindings')!=sealed['bindings_sha256']
                 or sha(root/'controller.py')!=sealed['controller_sha256']):
        raise ValueError('Frozen runtime or model binding changed')
    if entry and (tree(entry['path'])!=entry['task_sha256'] or tree(entry['source_path'])!=entry['source_task_sha256']):
        raise ValueError('Selected task or evaluator changed: '+entry['case_key'])
    return manifest


def build_and_validate(root, additions=False):
    manifest = guard(root,full=True)
    entries = [e for e in manifest['cases'] if e['addition']==additions]
    def one(entry):
        guard(root,entry)
        log = root/'validation/images'/entry['case_key']
        log.mkdir(parents=True,exist_ok=True)
        if additions:
            with (log/'build.log').open('w') as stream:
                subprocess.run(['docker','build','--network=none','-t',entry['image'],str(Path(entry['path'])/'environment')],
                    stdout=stream,stderr=subprocess.STDOUT,check=True,timeout=1200)
        image = subprocess.run(['docker','image','inspect','--format','{{.Id}}',entry['image']],
            capture_output=True,text=True,check=True,timeout=30).stdout.strip()
        if entry['local_image_id'] and image!=entry['local_image_id']:
            raise ValueError('Solver image ID changed: '+entry['case_key'])
        write(log/'EXPECTED_PUBLIC.json',entry['public_sha256'])
        command = ['docker','run','--rm','--network=none','--read-only','--tmpfs','/tmp:rw,size=16m',
            '--mount',f'type=bind,src={root / "runtime/shared/check_public.py"},dst=/check.py,readonly',
            '--mount',f'type=bind,src={log / "EXPECTED_PUBLIC.json"},dst=/expected.json,readonly',
            '--entrypoint','python3',image,'/check.py','/app/public/'+entry['case_id'],'/expected.json']
        result = subprocess.run(command,capture_output=True,text=True,timeout=120)
        (log/'public-check.log').write_text(result.stdout+result.stderr)
        if result.returncode:
            raise ValueError('Solver image public/isolation check failed: '+entry['case_key'])
        return entry['case_key'],{'ready':not additions,'state':'ready' if not additions else 'needs_controls',
            'image_id':image,'public_hashes_and_privacy_passed':True,'checked_at':now()}
    output = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [(e,pool.submit(one,e)) for e in entries]
        for entry, future in futures:
            try:
                key,state = future.result()
            except Exception as exc:
                key,state = entry['case_key'],{'ready':False,'state':'image_error','error':str(exc),'checked_at':now()}
            update_admission(root,key,state)
            output.append({'case_key':key,**state})
            print(json.dumps({'image_validation':key,'state':state['state']},ensure_ascii=False),flush=True)
    write(root/('ADDITION_IMAGE_VALIDATION.json' if additions else 'IMAGE_VALIDATION.json'),
        {'passed':all(r.get('public_hashes_and_privacy_passed') for r in output),'at':now(),'cases':output,'model_requests':0})


def update_admission(root,key,value):
    with (root/'admission.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        data = read(root/'ADMISSION.json')
        data[key] = {**data[key],**value}
        write(root/'ADMISSION.json',data)


def worker_environment(root,model_key,runtime):
    env = clean_env()
    env.update(OBJECT_PRIORITY_ROOT=str(root), OBJECT_PRIORITY_RUNTIME=runtime,
        HARBOR_FORMAL_CREDENTIAL_FILE=str(CREDENTIAL), HARBOR_FORMAL_LOCAL_TOKEN=secrets.token_urlsafe(32),
        HARBOR_FORMAL_MANIFEST=str(root/'bindings'/model_key/runtime/'MANIFEST.json'),
        HARBOR_SOLVER_MODEL=MODELS[model_key], HARBOR_VLM_MODEL='gpt-6.1-sol',
        HARBOR_MODEL_BASE_URL=read(root/'MANIFEST.json')['base_url'], HARBOR_HOST_POLICY=str(POLICY),
        HARBOR_DNS_AUDIT_DIR=str(root/'telemetry'/model_key))
    env['PYTHONPATH'] = os.pathsep.join(map(str,[root/'runtime/shared',root/'runtime'/runtime,root/'runtime/external',root/'runtime/chat']))
    return env


def config(root,entry,model_key,attempt='r1',agent='solver'):
    from urllib.parse import urlsplit
    model = MODELS[model_key]
    host = urlsplit(read(root/'MANIFEST.json')['base_url']).hostname
    provider = {'name':'object-priority','base_url':'http://127.0.0.1:8765/v1',
        'env_key':'HARBOR_FORMAL_LOCAL_TOKEN','wire_api':'responses'}
    native = {'model':model,'model_provider':'formal_provider','features':{'unified_exec':True},
        'history':{'persistence':'save-all'},'analytics':{'enabled':False},'model_providers':{'formal_provider':provider}}
    if model_key in {'sol-max','astra-max','luna-max'}:
        native['model_reasoning_effort'] = 'max'
    cfg = {'task':{'path':entry['path']}, 'trial_name':f'objprio2-{model_key}-{entry["selection_row"]:03d}-{attempt}',
        'trials_dir':str(root/'runs'/model_key/'jobs'),
        'agent':{'import_path':'object_priority_runtime:PriorityCodex','model_name':model,'skip_model_parsing':True,
            'model_api_key_name':'HARBOR_FORMAL_LOCAL_TOKEN','model_api_format':'openai_responses',
            'base_url':'http://127.0.0.1:8765/v1','extra_allowed_hosts':[host], 'override_timeout_sec':TIMEOUT,
            'kwargs':{'version':'0.166.0','config':native}},
        'verifier':{'override_timeout_sec':entry['verifier_timeout_sec'],'extra_allowed_hosts':[host]},
        'environment':{'type':'docker','delete':True,'import_path':'object_priority_runtime:PriorityDocker',
            'mounts':[{'type':'bind','source':str(BIN_ROOT/source),'target':target,'read_only':True}
                for source,target in [('bin/codex','/usr/local/bin/codex'),('bin/codex-code-mode-host','/usr/local/bin/codex-code-mode-host'),
                    ('codex-path/rg','/usr/local/bin/rg')]]+
                [{'type':'bind','source':str(root/'runtime/shared/check_public.py'),'target':'/opt/cli-public-check.py','read_only':True}],
            'kwargs':{'host_policy':str(POLICY),'auto_mounting':True}}}
    if model_key in {'sol-max','astra-max','luna-max'}:
        cfg['agent']['kwargs']['reasoning_effort']='max'
    if entry.get('verifier_import_path'):
        cfg['verifier']['import_path'] = entry['verifier_import_path']
    if agent=='nop':
        cfg['agent'] = {'name':'nop'}
    return cfg


def score_record(evaluation,rewards):
    score = evaluation.get('score')
    if score is None:
        score = evaluation.get('official_score')
        if type(score) in {int,float}:
            score *= 100
    status = str(evaluation.get('status','')).lower()
    interval = evaluation.get('score_interval')
    unresolved = status in {'error','evaluation_error','awaiting_vlm','needs_review','review','unknown','deferred'}
    unresolved = unresolved or (isinstance(interval,list) and len(interval)==2 and interval[0]!=interval[1])
    reward = rewards.get('reward') if isinstance(rewards,dict) else None
    # An explicit unresolved author result takes precedence over any reward.
    if unresolved:
        return {'score':None,'state':'evaluation_unresolved','score_interval':interval,'evaluation_status':status}
    if score is None and type(reward) in {int,float} and 0<=reward<=1:
        score = 100*reward
    if type(score) not in {int,float} or not math.isfinite(score) or not 0<=score<=100:
        return {'score':None,'state':'no_final_score','score_interval':interval,'evaluation_status':status}
    return {'score':float(score),'state':'scored','score_interval':interval or [score,score],'evaluation_status':status}


def collect_metrics(trial):
    calls=[]
    for p in sorted(Path(trial).rglob('*-metrics.json')):
        try:
            value=read(p)
        except (ValueError,OSError):
            continue
        if isinstance(value,dict):calls.append({**value,'artifact':str(p)})
    return calls


def summarize_usage(calls):
    roles = {}
    for role in ['solver','vlm']:
        subset=[c for c in calls if c.get('role','solver')==role]
        totals=Counter(); known=Counter()
        for c in subset:
            u=c.get('usage')
            if not isinstance(u,dict):continue
            fields={'input_tokens':u.get('input_tokens',u.get('prompt_tokens')),
                'output_tokens':u.get('output_tokens',u.get('completion_tokens')),
                'cached_input_tokens':(u.get('input_tokens_details') or u.get('prompt_tokens_details') or {}).get('cached_tokens',u.get('prompt_cache_hit_tokens')),
                'reasoning_output_tokens':(u.get('output_tokens_details') or u.get('completion_tokens_details') or {}).get('reasoning_tokens')}
            for key,value in fields.items():
                if type(value) in {int,float}:totals[key]+=value;known[key]+=1
        roles[role]={'known_totals':dict(totals),'calls_reporting_usage':dict(known),'calls':len(subset),
            'missing_usage_calls':sum(not isinstance(c.get('usage'),dict) for c in subset)}
    return {'roles':roles,'cached_and_reasoning_tokens_are_subsets':True,'missing_usage_fabricated':False}


def worker(root,model_key,case_key,attempt='r1',control=None):
    manifest=read(root/'MANIFEST.json')
    entry=next(e for e in manifest['cases'] if e['case_key']==case_key)
    guard(root,entry,full=True)
    env=worker_environment(root,model_key,entry['runtime'])
    os.environ.clear();os.environ.update(env)
    sys.path[:0]=env['PYTHONPATH'].split(os.pathsep)
    import audit_limits
    for key in list(os.environ):
        if audit_limits.is_cap_env_key(key):os.environ.pop(key,None)
    from object_priority_runtime import install
    install()
    from harbor.models.trial.config import TrialConfig
    from harbor.trial.trial import Trial
    cfg=config(root,entry,model_key,attempt,agent='nop' if control else 'solver')
    if audit_limits.explicit_caps(cfg):raise ValueError('Non-time budget in trial configuration')
    if control:
        cfg['trial_name']='objprio2-control-'+case_key.removeprefix('object-')+'-'+control
        cfg['trials_dir']=str(root/'validation/controls/jobs')
        cfg['agent']={'import_path':'object_priority_runtime:ControlAgent'}
    record_path=root/'runs'/model_key/'records'/(case_key+'.json') if not control else root/'validation/controls'/case_key/(control+'.json')
    async def run():
        trial=await Trial.create(TrialConfig.model_validate(cfg))
        if control:
            # Controls use only public inputs or the author's clean private GT.
            candidate=root/'validation/control-submissions'/case_key/control
            candidate.mkdir(parents=True,exist_ok=True)
            meta=read(Path(entry['path'])/'tests/harbor_case.json')
            private=Path(entry['path'])/'tests/fixture/private'
            if control=='oracle':
                profiles=[private/'gt/profile.json',private/'gt/release_contract.json']
                profile=next((read(p) for p in profiles if p.exists()),{})
                if entry['category']=='topology_mesh_integrity':
                    clean=private/'gt/canonical.blend'
                    profile=read(private/'gt/profile.json',{})
                    if not clean.is_file():raise ValueError('The author clean topology GT is unavailable')
                    shutil.copy2(clean,candidate/profile.get('candidate_output','repaired.blend'))
                elif entry['category']=='component_assembly':
                    clean=list(private.rglob('*.blend'))
                    if len(clean)!=1:raise ValueError('A unique clean assembly GT is unavailable')
                    shutil.copy2(clean[0],candidate/profile.get('candidate_output','assembled.blend'))
                else:
                    raise ValueError('Use an explicit per-author oracle map; never synthesize clean GT')
            else:
                public=Path(entry['path'])/'environment'/entry['public_directory']
                profile=read(private/'gt/profile.json',{})
                contract=read(private/'gt/release_contract.json',{})
                blends=sorted((public/'input').rglob('*.blend')) if (public/'input').exists() else []
                if not blends:raise ValueError('A public Blender input is unavailable for the noop control')
                outputs=list(contract.get('outputs',{}).values()) or [profile.get('candidate_output','repaired.blend')]
                for output in outputs:
                    target=candidate/output;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(blends[0],target)
            os.environ['OBJECT_PRIORITY_CONTROL_DIRECTORY']=str(candidate)
        write(record_path,{'case_key':case_key,'question_id':entry['question_id'],'model_key':model_key,'model':MODELS[model_key],
            'state':'running','started_at':now(),'trial_directory':str(trial.paths.trial_dir),'control':control})
        result=await trial.run()
        evaluation=read(trial.paths.verifier_dir/'evaluation.json',{})
        rewards=result.verifier_result.rewards if result.verifier_result else None
        info=score_record(evaluation,rewards)
        calls=collect_metrics(trial.paths.trial_dir)
        exception=result.exception_info.model_dump(mode='json') if result.exception_info else None
        if exception and info['state']=='scored':
            if result.verifier_result is not None:info['state']='scored_with_solver_error'
            else:info.update(state='evaluation_unresolved',score=None)
        if exception and not calls and not list((trial.paths.artifacts_dir/'output').rglob('*.blend')):
            info.update(state='infrastructure_error',score=None)
        receipt={**read(record_path),**info,'finished_at':now(),'result_path':str(trial.paths.trial_dir/'result.json'),
            'evaluation_path':str(trial.paths.verifier_dir/'evaluation.json'), 'exception':exception,
            'usage':summarize_usage(calls),'api_call_count':len(calls),
            'original_harbor_agent_usage':result.agent_result.model_dump(mode='json') if result.agent_result else None,
            'score_version':evaluation.get('evaluator_version') or (evaluation.get('evaluator') or {}).get('version') or entry.get('score_version'),
            'task_sha256':entry['task_sha256'],'solver_image_id':read(root/'ADMISSION.json')[case_key].get('image_id'),
            'ranking_eligible':False,'old_runs_modified':False}
        write(record_path,receipt)
        write(trial.paths.trial_dir/'OBJECT_PRIORITY_RECEIPT.json',receipt)
        if not control:archive_record(root,entry,model_key,trial.paths.trial_dir,receipt)
        return receipt
    return asyncio.run(run())


def archive_record(root,entry,model,trial,receipt):
    current=OBJECT/'results/priority-20261113-v2/current'
    destination=current/'cases'/model/entry['case_key']
    if destination.exists():
        raise FileExistsError('Preserve existing official priority output: '+str(destination))
    destination.mkdir(parents=True)
    for source,target in [(Path(trial)/'result.json','result.json'),(Path(trial)/'OBJECT_PRIORITY_RECEIPT.json','receipt.json'),
        (Path(trial)/'verifier/evaluation.json','evaluation.json')]:
        if source.exists():shutil.copy2(source,destination/target)
    candidate=Path(trial)/'artifacts/output'
    if candidate.exists():shutil.copytree(candidate,destination/'output',symlinks=True)
    write(destination/'PROVENANCE.json',{'batch':str(root),'trial':str(trial), 'model_key':model,
        'case_key':entry['case_key'],'copied_at':now(),'score':receipt['score'],'state':receipt['state'],
        'evidence_is_independent_copy':True,'historical_trial_modified':False})


def preflight(root):
    manifest=guard(root,full=True)
    from harbor.models.trial.config import TrialConfig
    sys.path.insert(0,str(root/'runtime/shared'))
    import audit_limits
    checked=0
    for model in MODELS:
        for e in manifest['cases']:
            cfg=config(root,e,model)
            TrialConfig.model_validate(cfg)
            if audit_limits.explicit_caps(cfg):raise ValueError('Unexpected non-time budget')
            import tomllib
            task_cfg=tomllib.loads((Path(e['path'])/'task.toml').read_text())
            if task_cfg['verifier'].get('environment_mode')!='separate':raise ValueError('Private evaluator shares solver container')
            checked+=1
    bridge=subprocess.run(['docker','image','inspect','--format','{{.Id}}',manifest['bridge_image_id']],capture_output=True,text=True,check=True)
    for path in [BIN_ROOT/'bin/codex', BIN_ROOT/'bin/codex-code-mode-host',BIN_ROOT/'codex-path/rg']:
        if not path.is_file():raise ValueError('Pinned CLI binary is missing')
    # Each subprocess imports after setting that model's environment. This
    # catches stale module constants and global authentication before dispatch.
    checks=[]
    for model in MODELS:
        e=next(x for x in manifest['cases'] if not x['addition'])
        cfg=config(root,e,model)
        file=root/'validation/model-configs'/(model+'.json');write(file,cfg)
        script=("import json,os,pathlib;from harbor.models.trial.config import TrialConfig;"
            "from harbor.agents.factory import AgentFactory;from provider_formal import MODEL;"
            "cfg=TrialConfig.model_validate(json.loads(pathlib.Path(os.environ['OBJECT_PRIORITY_PREFLIGHT_CONFIG']).read_text()));"
            "agent=AgentFactory.create_agent_from_config(cfg.agent,logs_dir=pathlib.Path(os.environ['OBJECT_PRIORITY_PREFLIGHT_LOGS']));"
            "assert MODEL==os.environ['HARBOR_SOLVER_MODEL']==agent._resolved_model_name();"
            "assert agent._resolve_auth_json_path() is None;"
            "print(json.dumps({'model':MODEL,'model_constant_matches':True,'global_authentication_disabled':True}))")
        env=worker_environment(root,model,e['runtime'])
        env.update(OBJECT_PRIORITY_PREFLIGHT_CONFIG=str(file),OBJECT_PRIORITY_PREFLIGHT_LOGS=str(root/'validation/model-agents'/model))
        result=subprocess.run([str(PYTHON),'-B','-c',script],env=env,
            capture_output=True,text=True,timeout=45)
        if result.returncode:
            (root/'validation'/('model-'+model+'-error.log')).write_text(result.stdout+result.stderr)
            raise ValueError('Model-specific worker preflight failed: '+model)
        checks.append(json.loads(result.stdout))
    value={'passed':True,'checked_at':now(),'trial_configs_checked':checked,'models':checks,
        'solver_timeout_sec':TIMEOUT,'token_tool_turn_cost_limits':None,'vlm_model':'gpt-6.1-sol',
        'vlm_reasoning_effort':'max','separate_verifier_all_cases':True,
        'source_collection_unchanged':True,'new_model_requests':0,'manifest_sha256':sha(root/'MANIFEST.json')}
    write(root/'PREFLIGHT.json',value)
    return value


def report(root,phase='running'):
    manifest=read(root/'MANIFEST.json');admission=read(root/'ADMISSION.json')
    records=[]
    for model in MODELS:
        for e in manifest['cases']:
            path=root/'runs'/model/'records'/(e['case_key']+'.json')
            record=read(path,{'case_key':e['case_key'],'question_id':e['question_id'],'model_key':model,'model':MODELS[model],
                'score':None,'state':'queued' if admission[e['case_key']]['ready'] else admission[e['case_key']]['state']})
            records.append(record)
    counts=Counter(r['state'] for r in records)
    value={'updated_at':now(),'phase':phase,'case_count':len(manifest['cases']),'selected_object_rows':manifest['selected_object_rows'],
        'model_case_records':len(records),'counts':dict(counts),'models':{m:dict(Counter(r['state'] for r in records if r['model_key']==m)) for m in MODELS},
        'groups':GROUPS,'held':manifest['held'],'rows':records,'ranking_eligible':False}
    write(root/'STATUS.json',value)
    current=OBJECT/'results/priority-20261113-v2/current';current.mkdir(parents=True,exist_ok=True)
    write(current/'RESULTS.json',value)
    output=io.StringIO();writer=csv.writer(output)
    writer.writerow(['case_key','question_id','model','state','score','score_version','trial_directory'])
    for r in records:writer.writerow([r['case_key'],r['question_id'],r['model_key'],r['state'],r.get('score'),r.get('score_version'),r.get('trial_directory')])
    tmp=current/'CASE_SCORES.csv.tmp';tmp.write_text(output.getvalue(),encoding='utf-8-sig');tmp.replace(current/'CASE_SCORES.csv')
    lines=['# 2026-11-13 物品优先题目：五模型运行结果','',f'更新时间：{value["updated_at"]}。本轮 {len(manifest["cases"])} 个可匹配且未排除的案例 × 5 种模型。',
        '', 'GPT 三种模型共用并发 10，按 Sol、Astra、Luna 顺序执行；DeepSeek 并发 8，千问并发 5。',
        '每题求解最多 7199 秒；不设置 token、工具次数、轮数或费用限制。评分模型固定 GPT 6.1 Sol max。',
        '', '| 模型 | 已评分 | 已评分但求解异常 | 运行中 | 排队或预检 | 其他异常 |','| --- | ---: | ---: | ---: | ---: | ---: |']
    for m in MODELS:
        c=value['models'][m];waiting=sum(v for k,v in c.items() if k in {'queued','needs_controls','needs_build_and_controls','needs_image_validation'})
        other=sum(c.values())-waiting-c.get('scored',0)-c.get('scored_with_solver_error',0)-c.get('running',0)
        lines.append(f'| {m} | {c.get("scored",0)} | {c.get("scored_with_solver_error",0)} | {c.get("running",0)} | {waiting} | {other} |')
    lines+=['','未决和缺少提交不按零分处理。历史运行不修改，本轮完成记录和提交在 cases/ 独立保存。',
        '逐题分数见 CASE_SCORES.csv，原始日志和完整轨迹路径见 RESULTS.json。','',
        '单列：HERO-03-Materials 按既有决定待审查；NEW-HIGH-01-Q17 尚未在 object 定位。']
    tmp=current/'RESULTS_CN.md.tmp';tmp.write_text('\n'.join(lines)+'\n');tmp.replace(current/'RESULTS_CN.md')
    return value


async def run_group(root,group):
    manifest=guard(root,full=True)
    sys.path.insert(0,str(root/'runtime/shared'))
    import runtime_control
    host=runtime_control.HostControl(POLICY)
    settings=GROUPS[group];active={};stop=False
    for model in settings['models']:
        # One live worker per trial prevents model constants, credentials and
        # verifier context from being reused between the three GPT models.
        entries=sorted(manifest['cases'],key=lambda e:(e['question_id']!='MAT-02-CampingLamp-low',e['selection_row']))
        bootstrap=False
        while True:
            for proc,(entry,lease,stream) in list(active.items()):
                if proc.poll() is None:continue
                stream.close();host.release_case(lease);active.pop(proc)
                record=root/'runs'/model/'records'/(entry['case_key']+'.json')
                row=read(record,{})
                if row.get('state') in {'running',None}:
                    write(record,{**row,'case_key':entry['case_key'],'question_id':entry['question_id'],
                        'model_key':model,'model':MODELS[model],'state':'worker_error','score':None,'finished_at':now(),
                        'worker_exit_code':proc.returncode})
                if row.get('state') in {'infrastructure_error','worker_error'} and row.get('api_call_count',0)==0:
                    stop=True
                    write(root/'runs'/model/'DISPATCH_STOPPED.json',{'at':now(),'case_key':entry['case_key'],
                        'reason':'Infrastructure/authentication failure before inference; preserve queued cases',
                        'receipt':str(record)})
            admission=read(root/'ADMISSION.json')
            ready=[];waiting=[]
            for entry in entries:
                record=root/'runs'/model/'records'/(entry['case_key']+'.json')
                if record.exists() or any(e['case_key']==entry['case_key'] for e,_,_ in active.values()):continue
                if admission[entry['case_key']]['ready']:ready.append(entry)
                elif admission[entry['case_key']]['state'] in {'needs_image_validation','needs_build_and_controls','needs_controls'}:waiting.append(entry)
            if not bootstrap:
                for entry,_,_ in active.values():
                    path=read(root/'runs'/model/'records'/(entry['case_key']+'.json'),{}).get('trial_directory')
                    if path and any(c.get('status')==200 for c in collect_metrics(path)):bootstrap=True;break
                if any(read(root/'runs'/model/'records'/(e['case_key']+'.json'),{}).get('state') in {'scored','scored_with_solver_error'} for e in entries):bootstrap=True
            limit=settings['concurrency'] if bootstrap else 1
            if not stop and os.getloadavg()[0] < .8*(os.cpu_count() or 1):
                for entry in ready[:max(0,limit-len(active))]:
                    prefix=f'objprio2-{model}-{entry["selection_row"]:03d}-r1'
                    lease=host.acquire_case(str(root/group),prefix)
                    if lease is None:break
                    log=root/'runs'/model/'worker-logs'/(entry['case_key']+'.log');log.parent.mkdir(parents=True,exist_ok=True)
                    stream=log.open('ab')
                    cmd=[str(PYTHON),'-B',str(root/'controller.py'),'worker','--root',str(root),'--model',model,'--case',entry['case_key']]
                    proc=subprocess.Popen(cmd,cwd=WORKSPACE,env=worker_environment(root,model,entry['runtime']),
                        stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
                    active[proc]=(entry,lease,stream)
            write(root/'groups'/(group+'.json'),{'at':now(),'phase':'dispatch_stopped' if stop else 'running',
                'stage':model,'configured_concurrency':settings['concurrency'],'current_limit':limit,
                'active':len(active),'ready':len(ready),'awaiting_preflight':len(waiting),'pid':os.getpid()})
            if not active and (stop or not ready and not waiting):break
            await asyncio.sleep(3)
        if stop:break
    write(root/'groups'/(group+'.json'),{'at':now(),'phase':'dispatch_stopped' if stop else 'complete','pid':os.getpid()})


def supervisor(root):
    if not read(root/'PREFLIGHT.json',{}).get('passed'):raise ValueError('Preflight did not pass')
    lock=(root/'supervisor.lock').open('a+')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    guard(root,full=True)
    write(root/'PROCESS.json',{'pid':os.getpid(),'started_at':now(),'state':'running'})
    children=[]
    for group in GROUPS:
        log=root/'groups'/(group+'.log');log.parent.mkdir(exist_ok=True)
        stream=log.open('ab')
        child=subprocess.Popen([str(PYTHON),'-B',str(root/'controller.py'),'group','--root',str(root),'--group',group],
            cwd=WORKSPACE,env=clean_env(),stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
        children.append((group,child,stream))
    while any(p.poll() is None for _,p,_ in children):
        report(root)
        time.sleep(5)
    for _,_,stream in children:stream.close()
    phase='complete' if all(p.returncode==0 and read(root/'groups'/(g+'.json'),{}).get('phase')=='complete' for g,p,_ in children) else 'complete_with_queue_errors'
    report(root,phase)
    write(root/'PROCESS.json',{'pid':os.getpid(),'finished_at':now(),'state':phase})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['prepare','validate-images','build-additions','preflight','start','supervise','group','worker','report'])
    parser.add_argument('--root',type=Path,default=DEFAULT_ROOT)
    parser.add_argument('--model',choices=list(MODELS))
    parser.add_argument('--case')
    parser.add_argument('--group',choices=list(GROUPS))
    parser.add_argument('--control',choices=['noop','oracle'])
    args=parser.parse_args();root=args.root.resolve()
    if args.command=='prepare':result=prepare(root)
    elif args.command=='validate-images':result=build_and_validate(root)
    elif args.command=='build-additions':result=build_and_validate(root,True)
    elif args.command=='preflight':result=preflight(root)
    elif args.command=='worker':result=worker(root,args.model,args.case,control=args.control)
    elif args.command=='group':result=asyncio.run(run_group(root,args.group))
    elif args.command=='supervise':result=supervisor(root)
    elif args.command=='report':result=report(root)
    else:
        if not read(root/'PREFLIGHT.json',{}).get('passed'):raise ValueError('Preflight has not passed')
        log=(root/'supervisor.log').open('ab')
        process=subprocess.Popen([str(PYTHON),'-B',str(root/'controller.py'),'supervise','--root',str(root)],cwd=WORKSPACE,
            env=clean_env(),stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        log.close();result={'started':True,'supervisor_pid':process.pid,'root':str(root)}
    if result is not None:
        # Large state and receipts live on disk; never dump trajectories or keys.
        if args.command in {'report','worker'}:result={k:v for k,v in result.items() if k in {'state','score','counts','models','phase','case_key','model_key','trial_directory'}}
        print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
