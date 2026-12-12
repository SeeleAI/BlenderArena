"""Freeze and validate English copies of the original 66 external tasks."""
from __future__ import annotations

import asyncio
import collections
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from .common import (CONCURRENCY, HARBOR, MODELS, PREDECESSOR, SOURCE, TIMEOUT,
                     VLM_MODEL, WORKSPACE, digest, now, read, sha, tree, write)
from .language import HAN, text_file, translate_tree


def copy_tree(source, target):
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))


def command(args, log, timeout=TIMEOUT):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w') as stream:
        result = subprocess.run(args, cwd=WORKSPACE, stdout=stream, stderr=subprocess.STDOUT,
                                timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError('Command failed; retained log: ' + str(log))


def image_id(tag):
    return subprocess.check_output(['docker', 'image', 'inspect', tag, '--format', '{{.Id}}'], text=True).strip()


def pin_image(tag):
    identity = image_id(tag)
    pinned = 'blenderarena-external66-parent:' + identity.split(':')[1][:24]
    existing = subprocess.run(['docker', 'image', 'inspect', pinned, '--format', '{{.Id}}'], text=True, capture_output=True)
    if existing.returncode == 0 and existing.stdout.strip() != identity:
        raise RuntimeError('Pinned parent tag conflicts with its content identity')
    subprocess.run(['docker', 'tag', identity, pinned], check=True)
    return {'source_tag': tag, 'image': pinned, 'image_id': identity}


def select_network(root):
    import ipaddress
    identifiers = subprocess.check_output(['docker', 'network', 'ls', '-q'], text=True).split()
    existing = json.loads(subprocess.check_output(['docker', 'network', 'inspect', *identifiers], text=True))
    occupied = [ipaddress.ip_network(c['Subnet']) for n in existing
                for c in (n.get('IPAM', {}).get('Config') or []) if c.get('Subnet')]
    routes = json.loads(subprocess.check_output(['ip', '-j', 'route'], text=True))
    occupied += [ipaddress.ip_network(r['dst'], strict=False) for r in routes
                 if r.get('dst') not in [None, 'default']]
    name = 'blenderarena-external66-' + digest(str(root))[:16] + '-net'
    if any(n['Name'] == name for n in existing):
        raise ValueError('New experiment network already exists; inspect before initialization')
    for second in range(247, 229, -1):
        candidate = ipaddress.ip_network(f'10.{second}.0.0/16')
        if not any(candidate.version == n.version and candidate.overlaps(n) for n in occupied):
            return {'name': name, 'subnet': str(candidate), 'existing_networks_deleted': False}
    raise ValueError('No reviewed nonoverlapping external subnet is available')


def initialize(root, credential_file):
    if root.exists():
        raise ValueError('Queue directory already exists; preserve it and inspect its PROCESS.json')
    index = read(SOURCE / 'INDEX.json')
    cases = index['tasks']
    if len(cases) != 66 or len({c['name'] for c in cases}) != 66:
        raise ValueError('Original external collection is not the reviewed 66-case collection')
    root.mkdir(parents=True, exist_ok=False)
    entries = []
    for item in cases:
        path = Path(item['path'])
        meta = read(path / 'tests/case.json')
        public = tree(path / 'environment/public')
        if public != meta['public_sha256']:
            raise ValueError('Original canonical public hashes do not match: ' + item['name'])
        entries.append({'name': item['name'], 'family': item.get('family'), 'source_path': str(path),
                        'source_task_sha256': tree(path), 'case_id': meta['case_id'],
                        'blender_version': meta['blender_version'],
                        'source_archive': meta.get('source_archive'),
                        'source_archive_sha256': sha(meta['source_archive']) if meta.get('source_archive') else None,
                        'include_in_repair_capability_aggregate': item['name'] != 'delivery-surface-hero-03-materials'})
    own = Path(__file__).parent
    copy_tree(own, root / 'controller-code/provider_external66')
    frozen = root / 'frozen-code'
    for name in ['provider_lab', 'provider_formal']:
        copy_tree(PREDECESSOR / 'frozen-code' / name, frozen / name)
    copy_tree(own, frozen / 'provider_external66')
    for name in ['harbor_bridge.py', 'hybrid_verifier.py']:
        target = frozen / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SOURCE / 'adapters' / name, target)
    hybrid = frozen / 'hybrid_verifier.py'
    text = hybrid.read_text()
    old = "    await verifier.environment.download_file(\n        source_path='/logs/verifier/evaluation.json', target_path=log / 'evaluation.json')"
    new = "    if not verifier.environment.is_path_mounted('/logs/verifier/evaluation.json', log / 'evaluation.json'):\n    " + old
    if text.count(old) != 1:
        raise ValueError('Pinned hybrid evaluation download differs')
    text = text.replace(old, new)
    old = "        await verifier.environment.download_file(\n            source_path='/logs/verifier/' + filename, target_path=log / filename)"
    new = "        if not verifier.environment.is_path_mounted('/logs/verifier/' + filename, log / filename):\n    " + old
    if text.count(old) != 1:
        raise ValueError('Pinned hybrid reward download differs')
    text = text.replace(old, new)
    before = 'return await Verifier.verify(verifier)'
    after = 'return await verifier.verify_offline()'
    if text.count(before) != 1:
        raise ValueError('Pinned hybrid offline verifier call differs')
    text = text.replace(before, after)
    before = "    result = await verifier.environment.exec(command='python3 /tests/hybrid_bridge.py finalize', timeout_sec=120)"
    after = before + '\n    await verifier.release_verifier_logs()'
    if text.count(before) != 1:
        raise ValueError('Pinned hybrid finalize call differs')
    hybrid.write_text(text.replace(before, after))
    # The original hybrid verifier imports these harmless utilities. Its model
    # transport is overridden; its original combine/validation logic is retained.
    (frozen / 'delivery_verifier.py').write_text('''from pathlib import Path
import hashlib,json
def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def write(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(data,ensure_ascii=True,indent=2)+"\\n")
def clean_png(source,target):
    from PIL import Image
    source=Path(source);target=Path(target)
    if source.is_symlink():raise ValueError("Unsafe PNG source")
    with Image.open(source) as original:
        image=original.convert("RGB");image.thumbnail((1024,1024))
        clean=Image.new("RGB",image.size);clean.paste(image)
        target.parent.mkdir(parents=True,exist_ok=True);clean.save(target,format="PNG")
''')
    # Both models share the same public images. The gateway child receives its
    # exact role model explicitly, instead of inheriting an image's old default.
    transport = frozen / 'provider_formal/transport.py'
    text = transport.read_text()
    before = "f'{python} /opt/harbor-provider/gateway.py {remote} {log} '"
    after = "f'env HARBOR_SOLVER_MODEL={MODEL} HARBOR_VLM_MODEL={VLM_MODEL} {python} /opt/harbor-provider/gateway.py {remote} {log} '"
    if text.count(before) != 1:
        raise ValueError('Pinned transport source differs from the reviewed gateway launcher')
    transport.write_text(text.replace(before, after))
    selection = read(PREDECESSOR / 'SELECTION.json')
    parents = {version: pin_image('blenderarena-harbor:blender-5.1.2' if version == '5.1.2'
                 else 'blenderarena-harbor:blender-5.1.1-deps-20261110') for version in ['5.1.1', '5.1.2']}
    parents['judge'] = pin_image(selection['judge_image'])
    network = select_network(root)
    from .common import MANUAL_TRANSLATIONS
    memory_source = MANUAL_TRANSLATIONS / 'TRANSLATION_MEMORY.json'
    review_source = MANUAL_TRANSLATIONS / 'TRANSLATION_VALIDATION.json'
    if not read(review_source, {}).get('passed') or not memory_source.is_file():
        raise ValueError('Complete reviewed local translation memory is required before initialization')
    preparation = root / 'preparation'
    preparation.mkdir(parents=True, exist_ok=True)
    shutil.copy2(memory_source, preparation / memory_source.name)
    shutil.copy2(review_source, preparation / review_source.name)
    plan = {'schema': 'blenderarena-external66-sequential-queue-v1', 'created_at': now(),
            'predecessor': str(PREDECESSOR), 'source_index': str(SOURCE / 'INDEX.json'),
            'source_index_sha256': sha(SOURCE / 'INDEX.json'), 'credential_file': str(credential_file),
            'model_order': list(MODELS), 'solver_models': MODELS, 'vlm_model': VLM_MODEL,
            'reasoning_effort': 'max', 'target_concurrency': CONCURRENCY,
            'solver_timeout_sec': TIMEOUT, 'verifier_timeout_sec': TIMEOUT,
            'token_tool_turn_cost_budgets': None, 'language': 'en', 'case_count_per_model': 66,
            'expected_solver_trials': 132, 'reuse_historical_solver_results': False,
            'docker_external_network': network, 'parents': parents, 'cases': entries,
            'translation_mode': 'interactive_reviewed_local_memory', 'translation_api_calls_allowed': False,
            'translation_memory_sha256': sha(preparation / memory_source.name),
            'translation_validation_sha256': sha(preparation / review_source.name),
            'controller_code_sha256': tree(root / 'controller-code'),
            'initial_frozen_code_sha256': tree(frozen), 'predecessor_manifest_sha256': sha(PREDECESSOR / 'SELECTION.json'),
            'enabled': False, 'ranking_eligible': False, 'publish_to_harbor_hub': False}
    write(root / 'PLAN.json', plan)
    write(root / 'STATUS.json', {'phase': 'waiting_for_current_luna', 'updated_at': now(),
          'target_concurrency': CONCURRENCY, 'case_count_per_model': 66, 'expected_solver_trials': 132,
          'predecessor': str(PREDECESSOR), 'models': {key: {'state': 'queued', 'cases': 66} for key in MODELS},
          'new_solver_requests_sent': 0})
    (root / 'README_EN.md').write_text('''# Original 66 external cases: Astra then Luna

The controller waits for the current 57-case English Luna queue to finish and its process to exit.
It then creates an English snapshot, validates source hashes, executable structure, images,
public-only solver boundaries, and offline regressions, before starting either solver queue.
Translations are authored and reviewed in the interactive session. Preparation applies a
complete local memory only; translation API calls are disabled. Benchmark execution is
sequential: all 66 Astra cases, then all 66 Luna
cases, with a fixed maximum of 12 simultaneous case lifecycles in each queue.

Both solver and VLM use only the external credential file named in PLAN.json. The VLM is
always GPT-6.1 Sol/max. Solver and post-submission evaluation have separate 7199-second
wall limits. No token, tool-call, turn, or cost cap is added. Original task Blender versions,
binary assets, evaluator control flow, numeric rules and scoring weights are preserved.
The HERO-03-Materials result is retained but excluded from repair-capability aggregates.

PLAN.json fixes all 66 source tasks and hashes. STATUS.json is the live automation state;
runs/astra/STATUS.json and runs/luna/STATUS.json contain per-case progress and scores.
Each runs/<model>/jobs directory retains submissions, result.json, Codex trajectories,
gateway request/response streams, timing, input/output/cache usage, and VLM provenance.
preparation contains separate translation and offline-control records, never solver scores.
Any source hash, language, or isolation mismatch prevents solver dispatch and is reported.
No historical runs, formal benchmark entries, Hub publication, or ranking settings are changed.
''')
    return plan


def validate_sources(root):
    plan = read(root / 'PLAN.json')
    if (sha(root / 'preparation/TRANSLATION_MEMORY.json') != plan['translation_memory_sha256'] or
            sha(root / 'preparation/TRANSLATION_VALIDATION.json') != plan['translation_validation_sha256']):
        raise ValueError('Reviewed local translation artifacts changed')
    if tree(root / 'controller-code') != plan['controller_code_sha256']:
        raise ValueError('Frozen queue controller changed; no solver dispatched')
    if sha(Path(plan['source_index'])) != plan['source_index_sha256']:
        raise ValueError('Original 66-case index changed; no solver dispatched')
    if sha(PREDECESSOR / 'SELECTION.json') != plan['predecessor_manifest_sha256']:
        raise ValueError('Current Luna manifest changed; dependency must be reviewed')
    for row in plan['cases']:
        if tree(row['source_path']) != row['source_task_sha256']:
            raise ValueError('Original task hash mismatch: ' + row['name'])
        if row.get('source_archive') and sha(row['source_archive']) != row['source_archive_sha256']:
            raise ValueError('Original archive hash mismatch: ' + row['name'])
    for parent in plan['parents'].values():
        if image_id(parent['image']) != parent['image_id']:
            raise ValueError('Pinned Blender/judge parent changed')
    return plan


def ensure_network(root):
    spec = read(root / 'PLAN.json')['docker_external_network']
    old = subprocess.run(['docker', 'network', 'inspect', spec['name']], text=True, capture_output=True)
    if old.returncode:
        command(['docker', 'network', 'create', '--driver', 'bridge', '--subnet', spec['subnet'], spec['name']],
                root / 'preparation/network-create.log', 60)
    data = json.loads(subprocess.check_output(['docker', 'network', 'inspect', spec['name']], text=True))[0]
    subnets = {entry.get('Subnet') for entry in data.get('IPAM', {}).get('Config', [])}
    if data['Driver'] != 'bridge' or spec['subnet'] not in subnets:
        raise ValueError('Dedicated external network driver or subnet mismatch')
    write(root / 'NETWORK_VALIDATION.json', {'passed': True, 'name': spec['name'], 'subnet': spec['subnet'],
          'network_id': data['Id'], 'address_capacity': 65534, 'subnet_pool_allocation_per_case': False,
          'existing_networks_deleted': False, 'checked_at': now()})


def audit_language(root, entries):
    errors, counters = [], collections.Counter()
    for directory in [root / 'prepared/tasks', root / 'frozen-code']:
        for path in directory.rglob('*'):
            if not path.is_file() or '__pycache__' in path.parts:
                continue
            rel = str(path.relative_to(root))
            if HAN.search(rel):
                errors.append({'path': rel, 'kind': 'filename'})
            text = text_file(path)
            if text is None:
                continue
            counters['text_files'] += 1
            if HAN.search(text):
                errors.append({'path': rel, 'kind': 'chinese_text'})
            if path.suffix == '.py':
                compile(text, str(path), 'exec')
                counters['python_files'] += 1
            if path.suffix == '.json':
                from .language import json_values
                if list(json_values(json.loads(text))):
                    errors.append({'path': rel, 'kind': 'escaped_chinese_json'})
                counters['json_files'] += 1
    from .language import localized_literal
    memory = read(root / 'preparation/TRANSLATION_MEMORY.json')
    for row in entries:
        source = Path(row['source_path'])
        target = root / 'prepared/tasks' / row['name']
        for old in source.rglob('*'):
            if not old.is_file() or '__pycache__' in old.parts or old.suffix == '.pyc':
                continue
            new = target / old.relative_to(source)
            text = text_file(old)
            if text is None:
                if sha(old) != sha(new):
                    errors.append({'path': str(new), 'kind': 'binary_asset_changed'})
                counters['unchanged_binary_assets'] += 1
            elif old.suffix == '.py':
                import ast
                before = ast.parse(text)
                for node in ast.walk(before):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and HAN.search(node.value):
                        node.value = localized_literal(node.value, memory)
                if ast.dump(before, include_attributes=False) != ast.dump(ast.parse(new.read_text()), include_attributes=False):
                    errors.append({'path': str(new), 'kind': 'evaluator_execution_structure_changed'})
                counters['evaluator_ast_checks'] += 1
    report = {'passed': not errors, 'language': 'en', 'checked_at': now(), 'counters': dict(counters),
              'chinese_text_hits': len(errors), 'errors': errors, 'source_cases': 66,
              'binary_assets_modified': False, 'evaluator_numbers_and_control_flow_preserved': not errors}
    write(root / 'LANGUAGE_VALIDATION.json', report)
    if errors:
        raise ValueError('English snapshot validation failed; see LANGUAGE_VALIDATION.json')


def build_runtime(root, plan, role, parent):
    context = root / 'preparation/runtime-contexts' / role
    context.mkdir(parents=True, exist_ok=True)
    frozen = root / 'frozen-code'
    for source, target in [(frozen / 'provider_external66/gateway.py', 'gateway.py'),
                           (frozen / 'provider_formal/gateway.py', 'formal_gateway.py'),
                           (frozen / 'provider_lab/common.py', 'common.py')]:
        shutil.copy2(source, context / target)
    sys.path.insert(0, str(frozen))
    from provider_formal.validation import IMAGE_CHECK
    (context / 'check_public.py').write_text(IMAGE_CHECK)
    wheel_lines = ''
    if role != 'judge':
        wheels = HARBOR / 'staging/provider-formal-runtime-20261111/wheels'
        copy_tree(wheels, context / 'wheels')
        wheel_lines = ('COPY wheels/ /opt/harbor-provider/wheels/\n'
                       'RUN python3 -m pip install --no-cache-dir --no-index '
                       '--find-links=/opt/harbor-provider/wheels aiohttp==3.13.2\n')
    (context / 'Dockerfile').write_text('FROM ' + parent['image'] + '\nUSER root\n' + wheel_lines +
        'COPY gateway.py formal_gateway.py common.py check_public.py /opt/harbor-provider/\n'
        'ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1\n')
    tag = 'blenderarena-external66-runtime:' + role + '-' + digest(tree(context))[:20]
    command(['docker', 'build', '--network', 'none', '-t', tag, str(context)], root / 'preparation' / (role + '-build.log'))
    return {'image': tag, 'image_id': image_id(tag), 'context_sha256': tree(context)}


def finalize_tasks(root, plan, credential):
    from urllib.parse import urlsplit
    from .judges import compose_file
    runtime = {}
    for version in ['5.1.1', '5.1.2']:
        runtime[version] = build_runtime(root, plan, 'solver-' + version, plan['parents'][version])
    runtime['judge'] = build_runtime(root, plan, 'judge', plan['parents']['judge'])
    host = urlsplit(credential['base_url']).hostname
    entries, image_rows = [], []
    for original in plan['cases']:
        task = root / 'prepared/tasks' / original['name']
        environment = task / 'environment'
        public = environment / 'public'
        tests = task / 'tests'
        meta = read(tests / 'case.json')
        meta['public_sha256'] = tree(public)
        if 'private_fixture_sha256' in meta:
            meta['private_fixture_sha256'] = tree(tests / 'fixture/package')
        support = tests / 'hybrid_support'
        if support.is_dir():
            write(tests / 'hybrid_support_sha256.json', tree(support))
        if isinstance(meta.get('vlm'), dict):
            meta['vlm'].update(model=VLM_MODEL, reasoning_effort='max', external_credential=True)
        write(tests / 'case.json', meta)
        hashes = meta['public_sha256']
        data_name = 'public-' + digest(hashes)[:24]
        public.rename(environment / data_name)
        write(environment / 'PUBLIC_HASHES.json', hashes)
        image = 'blenderarena-external66-case:' + original['name'][:75] + '-' + digest(hashes)[:16]
        parent = runtime[original['blender_version']]['image']
        (environment / 'Dockerfile').write_text('FROM ' + parent + '\nUSER root\nCOPY ' + data_name +
            '/ /app/public/' + meta['case_id'] + '/\nCOPY PUBLIC_HASHES.json /opt/harbor-provider/expected-public.json\n'
            'RUN mkdir -p /app/output && ln -s /app/output /app/public/' + meta['case_id'] + '/output && '
            'python3 /opt/harbor-provider/check_public.py /app/public/' + meta['case_id'] +
            ' /opt/harbor-provider/expected-public.json\nWORKDIR /app/public/' + meta['case_id'] + '\n')
        (environment / '.dockerignore').write_text('*\n!Dockerfile\n!' + data_name + '/\n!' + data_name + '/**\n!PUBLIC_HASHES.json\n')
        compose_file(environment, plan['docker_external_network']['name'])
        (task / 'task.toml').write_text(f'''schema_version = "1.4"
artifacts = [{{ source = "/app/output", destination = "output" }}]
[metadata]
case_id = {json.dumps(meta['case_id'])}
blender_version = {json.dumps(meta['blender_version'])}
ranking_eligible = false
language = "en"
[agent]
timeout_sec = {TIMEOUT}
network_mode = "allowlist"
allowed_hosts = [{json.dumps(host)}]
[verifier]
environment_mode = "separate"
timeout_sec = {TIMEOUT}
network_mode = "no-network"
[verifier.environment]
network_mode = "no-network"
[environment]
docker_image = {json.dumps(image)}
cpus = 4
memory_mb = 16384
storage_mb = 20480
build_timeout_sec = 1200
network_mode = "allowlist"
allowed_hosts = [{json.dumps(host)}]
workdir = "/app/public/{meta['case_id']}"
''')
        # Harbor clones the environment for the trusted verifier. Recreate the
        # canonical public path in its context without adding private files.
        command(['docker', 'build', '--network', 'none', '-t', image, str(environment)],
                root / 'preparation/image-builds' / (original['name'] + '.log'))
        check_log = root / 'preparation/image-checks' / (original['name'] + '.log')
        command(['docker', 'run', '--rm', '--network', 'none', '--read-only', '--entrypoint', 'python3', image,
                 '/opt/harbor-provider/check_public.py', '/app/public/' + meta['case_id'],
                 '/opt/harbor-provider/expected-public.json'], check_log, 90)
        identity = image_id(image)
        entries.append({**original, 'path': str(task), 'question_id': meta.get('question_id', meta.get('source_case', original['name'])),
                        'outputs': meta['outputs'], 'public_sha256': hashes, 'public_directory': data_name,
                        'image': image, 'image_id': identity, 'staged_task_sha256': tree(task)})
        image_rows.append({'name': original['name'], 'image': image, 'image_id': identity,
                           'public_hash_check_passed': True, 'private_gt_evaluator_metadata_in_solver': False})
        write(root / 'PREPARATION_STATUS.json', {'phase': 'building_and_checking_case_images',
              'updated_at': now(), 'validated_images': len(image_rows), 'total': 66, 'solver_requests_sent': 0})
    shared = {**plan, 'base_url': credential['base_url'], 'cases': entries, 'runtime_images': runtime,
              'judge_image': runtime['judge']['image'], 'frozen_code_sha256': tree(root / 'frozen-code')}
    write(root / 'PREPARED.json', shared)
    write(root / 'IMAGE_VALIDATION.json', {'passed': len(image_rows) == 66, 'cases': image_rows,
          'runtime_images': runtime, 'checked_at': now(), 'model_requests_sent': 0})
    return shared


def prepare(root, credential):
    from .common import predecessor_complete
    if not predecessor_complete():
        raise RuntimeError('Current Luna has not fully exited; preparation model requests are gated')
    plan = validate_sources(root)
    targets = root / 'prepared/tasks'
    if not targets.exists():
        targets.mkdir(parents=True)
        for row in plan['cases']:
            copy_tree(Path(row['source_path']), targets / row['name'])
        write(root / 'preparation/SOURCE_COPY.json', {'passed': True, 'tree_sha256': tree(targets)})
    elif not (root / 'preparation/SOURCE_COPY.json').exists():
        raise ValueError('Incomplete source copy; retained for inspection, no model dispatched')
    if (root / 'PREPARED.json').exists():
        prepared = read(root / 'PREPARED.json')
        validate_prepared(root)
        return prepared
    for row in plan['cases']:
        if not (targets / row['name'] / 'environment/public').is_dir():
            raise ValueError('Partial image finalization retained; inspect before resuming')
    write(root / 'PREPARATION_STATUS.json', {'phase': 'english_localization', 'started_at': now(), 'solver_requests_sent': 0})
    translations = translate_tree(root, [targets, root / 'frozen-code'], credential)
    audit_language(root, plan['cases'])
    ensure_network(root)
    prepared = finalize_tasks(root, plan, credential)
    validate_sources(root)
    write(root / 'PREPARATION_STATUS.json', {'phase': 'images_and_english_ready', 'updated_at': now(),
          'translations': translations, 'solver_requests_sent': 0})
    return prepared


def validate_prepared(root):
    validate_sources(root)
    prepared = read(root / 'PREPARED.json')
    if not prepared or len(prepared['cases']) != 66:
        raise ValueError('Prepared collection must contain all original 66 cases')
    if tree(root / 'frozen-code') != prepared['frozen_code_sha256']:
        raise ValueError('Frozen runtime code drift')
    for row in prepared['cases']:
        if tree(row['path']) != row['staged_task_sha256']:
            raise ValueError('Prepared task hash mismatch: ' + row['name'])
        if image_id(row['image']) != row['image_id']:
            raise ValueError('Prepared case image hash mismatch: ' + row['name'])
    for image in prepared['runtime_images'].values():
        if image_id(image['image']) != image['image_id']:
            raise ValueError('Prepared runtime image hash mismatch')
    return prepared
