"""Offline package, scene-language, regression, and Harbor-boundary checks."""
from __future__ import annotations

import asyncio
import collections
import json
import os
import shutil
import subprocess
from pathlib import Path

from .common import HARBOR, PREDECESSOR, TIMEOUT, digest, now, read, sha, tree, write
from .language import HAN, json_values, text_file
from .prepare import command, validate_prepared


def language_and_scenes(root, prepared):
    hits, files = [], 0
    for directory in [root / 'prepared/tasks', root / 'frozen-code']:
        for path in directory.rglob('*'):
            if not path.is_file() or '__pycache__' in path.parts:
                continue
            text = text_file(path)
            if HAN.search(path.name) or text is not None and HAN.search(text):
                hits.append(str(path.relative_to(root)))
            if text is not None:
                files += 1
                if path.suffix == '.json' and list(json_values(json.loads(text))):
                    hits.append(str(path.relative_to(root)) + ': escaped text')
    if hits:
        write(root / 'FINAL_LANGUAGE_VALIDATION.json', {'passed': False, 'errors': hits})
        raise ValueError('Execution material still contains Chinese; retained in isolated staging')
    rows = []
    for version in ['5.1.1', '5.1.2']:
        folder = root / 'preparation/scene-language' / version
        folder.mkdir(parents=True, exist_ok=True)
        paths = sorted(str(p.relative_to(root)) for e in prepared['cases'] if e['blender_version'] == version
                       for p in Path(e['path']).rglob('*.blend'))
        write(folder / 'inputs.json', paths)
        original = (PREDECESSOR / 'validation/inspect_blend_text.py').read_text()
        original = original.replace("ROOT / 'validation/BLEND_TEXT_INPUTS.json'", "Path('/control/inputs.json')")
        script = folder / 'inspect.py'
        script.write_text(original)
        log = folder / 'scan.log'
        command(['docker', 'run', '--rm', '--network', 'none', '--cpus', '2', '--memory', '8g',
                 '-v', str(root) + ':/audit:ro', '-v', str(folder) + ':/control:ro',
                 prepared['runtime_images'][version]['image'], 'blender', '--background',
                 '--factory-startup', '--disable-autoexec', '--threads', '2', '--python-exit-code', '17',
                 '--python', '/control/inspect.py'], log)
        marker = 'BLEND_TEXT_AUDIT_JSON='
        found = [line[len(marker):] for line in log.read_text(errors='replace').splitlines() if line.startswith(marker)]
        if len(found) != 1:
            raise ValueError('Scene language scanner did not finish for Blender ' + version)
        result = json.loads(found[0])
        write(folder / 'RESULT.json', result)
        rows.append({'blender_version': version, **result})
    report = {'passed': all(r['passed'] for r in rows), 'checked_at': now(), 'text_files': files,
        'scene_scans': rows, 'binary_assets_modified': False, 'model_requests_sent': 0}
    write(root / 'FINAL_LANGUAGE_VALIDATION.json', report)
    if not report['passed']:
        raise ValueError('Chinese internal scene text found; no solver dispatched, original assets preserved')


def offline_run(root, entry, control, *, original=False, candidate=None):
    task = Path(entry['source_path'] if original else entry['path'])
    folder = root / 'preparation/offline-controls' / entry['name'] / control
    result = folder / 'CONTROL_RESULT.json'
    if result.exists():
        return read(result)
    folder.mkdir(parents=True, exist_ok=False)
    logs, output = folder / 'logs', folder / 'output'
    logs.mkdir()
    output.mkdir()
    public = task / 'environment' / ('public' if original else entry['public_directory'])
    meta = read(task / 'tests/case.json')
    if candidate is not None:
        # Keep relative resources alongside the unchanged baseline scene.
        shutil.copytree(public, output, dirs_exist_ok=True)
        destinations = [name for name in meta['outputs'] if name.endswith('.blend')]
        if len(destinations) != 1:
            raise ValueError('A control scene requires exactly one declared Blender output')
        target = output / destinations[0]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(candidate, target)
    image = (read(root / 'PLAN.json')['parents'][entry['blender_version']]['image'] if original else entry['image'])
    args = ['docker', 'run', '--rm', '--network', 'none', '--cpus', '4', '--memory', '16g',
        '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'OMP_NUM_THREADS=4', '-e', 'OPENBLAS_NUM_THREADS=4',
        '-v', str(task / 'tests') + ':/tests:ro', '-v', str(logs) + ':/logs/verifier',
        '-v', str(output) + ':/app/output']
    if original:
        args += ['-v', str(public) + ':/app/public/' + meta['case_id'] + ':ro']
    args += [image, 'bash', '/tests/test.sh']
    command(args, folder / 'container.log')
    evaluation = read(logs / 'evaluation.json', {})
    adapter = read(logs / 'adapter_result.json', {})
    # The original passed adapter records missing delivery in adapter_result,
    # without writing evaluation.json. Read its existing result without changing
    # the author adapter or inventing an evaluator result.
    result_source = 'evaluation.json'
    if not evaluation and adapter.get('status') == 'missing_submission':
        evaluation = {'status': adapter['status'], 'score': adapter['raw_score'],
                      'earned_score': adapter.get('earned_score'),
                      'gate_passed': adapter.get('gate_passed')}
        result_source = 'adapter_result.json'
    row = {'passed': bool(evaluation) and evaluation.get('status') not in ['evaluation_error', 'error'],
        'name': entry['name'], 'control': control, 'original': original,
        'evaluation': evaluation, 'candidate_sha256': sha(candidate) if candidate else None,
        'model_requests_sent': 0, 'log_directory': str(logs), 'result_source': result_source,
        'harbor_reward': float((logs / 'reward.txt').read_text().strip()) if (logs / 'reward.txt').exists() else None}
    write(result, row)
    return row


def numeric_contract(value):
    """Compare author score-bearing values, excluding timings and translated prose."""
    selected = {'score', 'max_score', 'earned_score', 'score_interval', 'weight', 'status',
                'gate_passed', 'deterministic', 'value', 'passed'}
    def visit(v):
        if isinstance(v, dict):
            return {k: (v[k] if k in selected else visit(v[k])) for k in sorted(v)
                    if k in selected or isinstance(v[k], (dict, list)) and visit(v[k]) not in [{}, []]}
        if isinstance(v, list):
            return [visit(i) for i in v if isinstance(i, (dict, list))]
        return {}
    return visit(value)


async def offline_controls(root, prepared):
    sem = asyncio.Semaphore(4)
    rows = []
    async def missing(entry):
        async with sem:
            row = await asyncio.to_thread(offline_run, root, entry, 'missing-output')
            # Some original adapters correctly retain a null author score for
            # invalid delivery and separately emit Harbor reward 0. Preserve
            # both fields and verify rejection rather than rewriting the score.
            row['passed'] &= row['harbor_reward'] == 0 and (
                row['evaluation'].get('score') == 0 or
                row['evaluation'].get('status') in ['submission_invalid', 'missing_submission'])
            rows.append(row)
            write(root / 'OFFLINE_CONTROL_PROGRESS.json', {'completed': len(rows), 'total': 66,
                  'passed': all(r['passed'] for r in rows), 'model_requests_sent': 0})
    await asyncio.gather(*(missing(e) for e in prepared['cases']))
    if not all(r['passed'] for r in rows):
        write(root / 'OFFLINE_VALIDATION.json', {'passed': False, 'missing_outputs': rows})
        raise ValueError('A missing-output control failed; no solver dispatched')
    representatives = {}
    for entry in prepared['cases']:
        meta = read(Path(entry['path']) / 'tests/case.json')
        kind = 'hybrid' if meta.get('hybrid_vlm_protocol') else meta.get('adapter', 'passed')
        representatives.setdefault(kind, entry)
    parity = []
    # Compare real unchanged input and available author oracle scenes against
    # original and localized evaluators. VLM transport is excluded here.
    for kind, entry in representatives.items():
        source = Path(entry['source_path'])
        public = source / 'environment/public'
        candidates = [p for p in public.rglob('*.blend') if 'library' not in p.name]
        if not candidates:
            raise ValueError('Representative has no baseline scene: ' + entry['name'])
        controls = [('unchanged-input', sorted(candidates)[0])]
        oracle = source / 'tests/fixture/package/author/reference/submission.blend'
        if not oracle.exists():
            oracle = source / 'tests/fixture/package/gt/reference/submission.blend'
        if not oracle.exists():
            oracle = source / 'tests/fixture/package/gt/reference/asset.blend'
        if oracle.exists() and kind not in ['hybrid', 'vlm_semantic']:
            controls.append(('author-reference', oracle))
        for label, candidate in controls:
            old = await asyncio.to_thread(offline_run, root, entry, label + '-original', original=True, candidate=candidate)
            new = await asyncio.to_thread(offline_run, root, entry, label + '-english', candidate=candidate)
            pending_visual = kind == 'vlm_semantic' and all(
                r['evaluation'].get('status') == 'awaiting_vlm' for r in [old, new])
            same = (old['passed'] and new['passed'] or pending_visual) and numeric_contract(old['evaluation']) == numeric_contract(new['evaluation'])
            parity.append({'kind': kind, 'case': entry['name'], 'control': label, 'passed': same,
                'original': old, 'english': new})
            write(root / 'OFFLINE_PARITY_PROGRESS.json', parity)
            if not same:
                raise ValueError('Localized author scoring regression: ' + entry['name'])
    write(root / 'OFFLINE_VALIDATION.json', {'passed': True, 'missing_output_cases': len(rows),
        'missing_outputs': rows, 'numeric_scoring_parity': parity, 'model_requests_sent': 0,
        'control_scores_excluded_from_benchmark_results': True, 'checked_at': now()})


async def harbor_controls(root, prepared):
    from harbor.models.trial.config import TrialConfig
    from harbor.trial.trial import Trial
    unique, rows = {}, []
    for entry in prepared['cases']:
        meta = read(Path(entry['path']) / 'tests/case.json')
        kind = 'hybrid' if meta.get('hybrid_vlm_protocol') else meta.get('adapter', 'passed')
        unique.setdefault((entry['blender_version'], kind), entry)
    os.environ['HARBOR_FORMAL_MANIFEST'] = str(root / 'PREPARED.json')
    for entry in unique.values():
        name = 'harbor-missing-' + entry['name']
        old = read(root / 'preparation/harbor-controls' / (name + '.json'))
        if old:
            rows.append(old)
            continue
        cfg = TrialConfig.model_validate({'task': {'path': entry['path']}, 'trial_name': name,
            'trials_dir': str(root / 'preparation/harbor-controls/jobs'), 'agent': {'name': 'nop'},
            'verifier': {'import_path': 'provider_external66.judges:ExternalVerifier', 'override_timeout_sec': TIMEOUT},
            'environment': {'type': 'docker', 'delete': True,
                'extra_docker_compose': [str(Path(entry['path']) / 'environment/docker-compose.yaml')],
                'kwargs': {'auto_mounting': True}}})
        trial = await Trial.create(cfg)
        result = await trial.run()
        reward = result.verifier_result.rewards if result.verifier_result else {}
        row = {'passed': not result.exception_info and reward.get('reward') == 0,
               'case': entry['name'], 'trial_dir': str(trial.paths.trial_dir),
               'reward': reward, 'exception': result.exception_info.model_dump(mode='json') if result.exception_info else None}
        write(root / 'preparation/harbor-controls' / (name + '.json'), row)
        rows.append(row)
    write(root / 'HARBOR_OFFLINE_VALIDATION.json', {'passed': all(r['passed'] for r in rows),
         'cases': rows, 'model_requests_sent': 0})
    if not all(r['passed'] for r in rows):
        raise ValueError('Harbor separate-verifier integration control failed')


def preflight(root, credential):
    if read(root / 'PREFLIGHT.json', {}).get('passed'):
        validate_prepared(root)
        return
    prepared = validate_prepared(root)
    language_and_scenes(root, prepared)
    asyncio.run(offline_controls(root, prepared))
    asyncio.run(harbor_controls(root, prepared))
    from provider_lab.common import scan_for_secret
    scan = scan_for_secret(root, credential['api_key'])
    write(root / 'PREPARE_SECRET_SCAN.json', scan)
    if not scan['passed']:
        raise ValueError('Credential was copied into staging')
    validate_prepared(root)
    write(root / 'PREFLIGHT.json', {'passed': True, 'checked_at': now(), 'cases': 66,
        'english_language': True, 'source_and_image_hashes': True, 'public_only_solver_images': True,
        'offline_author_regressions': True, 'separate_harbor_verifier_controls': True,
        'target_concurrency': 12, 'solver_model_requests_sent': 0,
        'token_tool_turn_cost_budgets': None, 'ranking_eligible': False})
