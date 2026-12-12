"""Detached, resumable, sequential Astra/Luna queues for the original 66 cases."""
from __future__ import annotations

import argparse
import asyncio
import collections
import fcntl
import json
import os
import secrets
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .common import (CONCURRENCY, CREDENTIALS, DEFAULT_ROOT, HARBOR, MODELS,
    PREDECESSOR, PYTHON, TERMINAL_STATES, TIMEOUT, VLM_MODEL, WORKSPACE,
    clean_environment, now, predecessor_complete, process_is_active, read, sha, tree, write)

BIN_ROOT = Path(os.environ.get("CODEX_APP_SERVER_ROOT", str(Path.home() / ".codex/packages/app-server-daemon/releases/0.166.0-x86_64-unknown-linux-musl")))


def configure_paths(root):
    sys.path.insert(0, str(HARBOR / 'scripts'))
    sys.path.insert(0, str(root / 'frozen-code'))


def trial_config(root, entry, key, name):
    from audit_limits import explicit_caps
    prepared = read(root / 'SELECTION.json')
    host = urlsplit(prepared['base_url']).hostname
    model = MODELS[key]
    native = {'model': model, 'model_provider': 'formal_provider',
        'features': {'unified_exec': True}, 'history': {'persistence': 'save-all'},
        'analytics': {'enabled': False}, 'model_providers': {'formal_provider': {
            'name': 'explicit-external66-provider', 'base_url': 'http://127.0.0.1:8765/v1',
            'env_key': 'HARBOR_FORMAL_LOCAL_TOKEN', 'wire_api': 'responses'}}}
    mounts = [{'type': 'bind', 'source': str(BIN_ROOT / source), 'target': target, 'read_only': True}
        for source, target in [('bin/codex', '/usr/local/bin/codex'),
            ('bin/codex-code-mode-host', '/usr/local/bin/codex-code-mode-host'),
            ('codex-path/rg', '/usr/local/bin/rg')]]
    config = {'task': {'path': entry['path']}, 'trial_name': name, 'trials_dir': str(root / 'jobs'),
        'agent': {'import_path': 'provider_formal.agents:FormalCodex', 'model_name': model,
            'skip_model_parsing': True, 'model_api_key_name': 'HARBOR_FORMAL_LOCAL_TOKEN',
            'model_api_format': 'openai_responses', 'base_url': 'http://127.0.0.1:8765/v1',
            'extra_allowed_hosts': [host], 'override_timeout_sec': TIMEOUT,
            'kwargs': {'version': '0.166.0', 'reasoning_effort': 'max', 'config': native}},
        'verifier': {'import_path': 'provider_external66.judges:ExternalVerifier',
                     'override_timeout_sec': TIMEOUT},
        'environment': {'type': 'docker', 'delete': True, 'mounts': mounts,
            'extra_docker_compose': [str(Path(entry['path']) / 'environment/docker-compose.yaml')],
            'kwargs': {'auto_mounting': True}}}
    if explicit_caps(config):
        raise ValueError('Non-time budget detected in generated trial configuration')
    return config


def call_records(trial):
    from provider_lab.reporting import wire_usage
    if trial is None or not trial.exists():
        return []
    records = []
    for request in sorted(trial.rglob('provider/call-*-request.json')):
        stem = request.name.removesuffix('-request.json')
        metrics = read(request.with_name(stem + '-metrics.json'), {})
        wire = next(iter(sorted(request.parent.glob(stem + '-upstream.*'))), None)
        usage = wire_usage(wire) if wire else {}
        response_id, completed = None, False
        if wire:
            for line in wire.read_text(errors='replace').splitlines():
                if not line.startswith('data:'):
                    continue
                try:
                    event = json.loads(line[5:])
                except ValueError:
                    continue
                if isinstance(event, dict):
                    response_id = (event.get('response') or {}).get('id') or response_id
                    completed |= event.get('type') == 'response.completed'
        records.append({**metrics, 'call_id': str(request.relative_to(trial)),
            'role': metrics.get('role', 'solver' if '/agent/' in str(request) else 'vlm'),
            'model': metrics.get('model', read(request, {}).get('model')),
            'usage': usage or None, 'usage_status': 'reported' if usage else 'not_reported_by_provider',
            'provider_response_id': response_id, 'completed_response_seen': completed,
            'upstream_artifact': str(wire) if wire else None,
            'diagnostic_error': read(request.with_name(stem + '-error.json'))})
    return records


def usage_totals(calls):
    rows = [c['usage'] for c in calls if c.get('usage')]
    def total(field):
        values = [r.get(field) for r in rows if isinstance(r.get(field), int)]
        return sum(values) if values else None
    cached = [r['input_tokens_details']['cached_tokens'] for r in rows
              if isinstance(r.get('input_tokens_details'), dict)
              and isinstance(r['input_tokens_details'].get('cached_tokens'), int)]
    reasoning = [r['output_tokens_details']['reasoning_tokens'] for r in rows
                 if isinstance(r.get('output_tokens_details'), dict)
                 and isinstance(r['output_tokens_details'].get('reasoning_tokens'), int)]
    return {'input_tokens_known': total('input_tokens'), 'output_tokens_known': total('output_tokens'),
        'cached_input_tokens_known': sum(cached) if cached else None,
        'reasoning_output_tokens_known': sum(reasoning) if reasoning else None,
        'calls': len(calls), 'usage_reported_calls': len(rows),
        'usage_missing_calls': len(calls) - len(rows), 'cache_included_in_input': True}


def update_summary(root, state):
    state['updated_at'] = now()
    state['counts'] = dict(collections.Counter(r['state'] for r in state['cases']))
    all_calls = []
    for row in state['cases']:
        if not row.get('trial_dir'):
            continue
        trial = Path(row['trial_dir'])
        if row.get('state') == 'running' or 'usage' not in row:
            calls = call_records(trial)
            row['usage'] = {role: usage_totals([c for c in calls if c['role'] == role])
                            for role in ['solver', 'vlm']}
            row['api_calls'] = calls
        all_calls.extend(row.get('api_calls', []))
    eligible = [r for r in state['cases'] if r.get('include_in_repair_capability_aggregate')
                and r.get('state') == 'completed' and isinstance(r.get('normalized_score'), (int, float))]
    state['repair_capability_aggregate'] = {'completed_eligible_cases': len(eligible),
        'mean_score_out_of_100': sum(r['normalized_score'] * 100 for r in eligible) / len(eligible) if eligible else None,
        'excluded_case': 'delivery-surface-hero-03-materials', 'unresolved_scores_fabricated': False}
    write(root / 'API_CALLS.json', all_calls)
    write(root / 'STATUS.json', state)


def finish_result(row, trial, result):
    from harbor_bridge import reward_from_evaluation
    evaluation = read(trial.paths.verifier_dir / 'evaluation.json', {})
    error = result.exception_info.model_dump(mode='json') if result.exception_info else None
    status = str(evaluation.get('status', '')).lower()
    interval = evaluation.get('score_interval')
    unresolved = (status in ['needs_review', 'review', 'unknown', 'evaluation_error', 'error'] or
                  isinstance(interval, list) and len(interval) == 2 and interval[0] != interval[1])
    raw, maximum = evaluation.get('score'), evaluation.get('max_score', 100)
    score = None
    if not unresolved and isinstance(raw, (int, float)) and not isinstance(raw, bool):
        # Validate original numeric contract independently of legacy reward.txt.
        score = reward_from_evaluation({'status': 'partial', 'score': raw, 'max_score': maximum})
        actual = (result.verifier_result.rewards or {}).get('reward') if result.verifier_result else None
        if not isinstance(actual, (int, float)) or abs(actual - score) > 1e-10:
            raise RuntimeError('Final Harbor reward and declared author score do not match')
    row.update(finished_at=now(), state='completed' if score is not None else 'review' if unresolved else 'error',
        score=raw if score is not None else None, max_score=maximum, normalized_score=score,
        evaluation_status=evaluation.get('status'), score_interval=interval,
        confirmed_credit=evaluation.get('earned_score'), exception=error,
        solver_timeout=bool(error and error.get('exception_type') == 'AgentTimeoutError'))
    row.pop('usage', None)
    result_data = read(trial.paths.trial_dir / 'result.json', {})
    for field in ['agent_execution', 'verifier', 'environment_setup', 'agent_setup']:
        timing = result_data.get(field)
        if isinstance(timing, dict) and timing.get('started_at') and timing.get('finished_at'):
            row[field + '_wall_sec'] = (datetime.fromisoformat(timing['finished_at']) -
                                        datetime.fromisoformat(timing['started_at'])).total_seconds()
    if result_data.get('started_at') and result_data.get('finished_at'):
        row['total_wall_sec'] = (datetime.fromisoformat(result_data['finished_at']) -
                                 datetime.fromisoformat(result_data['started_at'])).total_seconds()


async def run_model(root, key):
    from harbor.models.trial.config import TrialConfig
    from harbor.trial.trial import Trial
    selection = read(root / 'SELECTION.json')
    state = read(root / 'STATUS.json')
    if state is None:
        state = {'phase': 'running', 'started_at': now(), 'target_concurrency': CONCURRENCY,
            'solver_model': MODELS[key], 'vlm_model': VLM_MODEL, 'reasoning_effort': 'max',
            'token_tool_turn_cost_budgets': None, 'cases': [{'name': e['name'], 'state': 'pending',
                'include_in_repair_capability_aggregate': e['include_in_repair_capability_aggregate']}
                for e in selection['cases']]}
    if state.get('finished_at'):
        return
    # Recover completed on-disk trials; never silently rerun interrupted inference.
    for row in state['cases']:
        if row['state'] == 'running':
            directory = Path(row['trial_dir'])
            if (directory / 'result.json').exists():
                cfg = TrialConfig.model_validate(read(directory / 'config.json'))
                from harbor.models.trial.result import TrialResult
                from types import SimpleNamespace
                trial = SimpleNamespace(paths=SimpleNamespace(trial_dir=directory, verifier_dir=directory / 'verifier'))
                finish_result(row, trial, TrialResult.model_validate(read(directory / 'result.json')))
            else:
                row.update(state='review', finished_at=now(), score=None,
                    review_reason='Controller restarted after inference began; logs retained, no duplicate solver dispatched')
    by_name = {e['name']: e for e in selection['cases']}
    pending = [r for r in state['cases'] if r['state'] == 'pending']
    running = {}
    async def one(row):
        entry = by_name[row['name']]
        name = 'external66-' + key + '-' + row['name']
        cfg = trial_config(root, entry, key, name)
        write(root / 'configs' / (name + '.json'), cfg)
        trial = await Trial.create(TrialConfig.model_validate(cfg))
        row.update(trial_dir=str(trial.paths.trial_dir), started_at=now())
        update_summary(root, state)
        result = await trial.run()
        finish_result(row, trial, result)
    while pending or running:
        while pending and len(running) < CONCURRENCY:
            row = pending.pop(0)
            row['state'] = 'running'
            running[asyncio.create_task(one(row))] = row
        update_summary(root, state)
        if not running:
            break
        done, _ = await asyncio.wait(running, timeout=20, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            row = running.pop(task)
            try:
                task.result()
            except Exception as exc:
                row.update(state='error', score=None, normalized_score=None, finished_at=now(),
                    exception={'exception_type': type(exc).__name__, 'exception_message': str(exc)})
                row.pop('usage', None)
        update_summary(root, state)
    state.update(phase='complete', finished_at=now())
    update_summary(root, state)
    credential = __import__('provider_lab.common', fromlist=['load_credentials']).load_credentials(
        Path(selection['credential_file']))
    from provider_lab.common import scan_for_secret
    scan = scan_for_secret(root, credential['api_key'])
    write(root / 'SECRET_SCAN.json', scan)
    if not scan['passed']:
        raise ValueError('Unexpected credential copy detected; see secret scan, no publication allowed')


def model_worker(root, key, credentials):
    snapshot = root.parents[1]
    configure_paths(snapshot)
    env = clean_environment()
    os.environ.clear()
    os.environ.update(env)
    selection = read(root / 'SELECTION.json')
    os.environ.update(HARBOR_SOLVER_MODEL=MODELS[key], HARBOR_VLM_MODEL=VLM_MODEL,
        HARBOR_FORMAL_CREDENTIAL_FILE=str(credentials), HARBOR_FORMAL_LOCAL_TOKEN=secrets.token_urlsafe(32),
        HARBOR_FORMAL_MANIFEST=str(root / 'SELECTION.json'), HARBOR_MODEL_BASE_URL=selection['base_url'],
        HARBOR_DNS_AUDIT_DIR=str(root / 'telemetry'))
    from .prepare import validate_prepared
    validate_prepared(snapshot)
    if not read(snapshot / 'PREFLIGHT.json', {}).get('passed') or not predecessor_complete():
        raise ValueError('Predecessor and preflight must pass before any solver dispatch')
    if key == 'luna':
        previous = snapshot / 'runs/astra'
        if (not read(previous / 'STATUS.json', {}).get('finished_at') or
                process_is_active(read(previous / 'PROCESS.json', {}).get('pid'), snapshot)):
            raise ValueError('All Astra lifecycles must finish and exit before Luna')
    active = subprocess.check_output(['docker', 'ps', '--format', '{{.Names}}'], text=True).splitlines()
    if any(name.startswith('external66-') for name in active):
        raise ValueError('An earlier external66 container is still active; preserved without overlapping dispatch')
    from network_dns import install
    install()
    with (root / '.worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run(run_model(root, key))


def watch(root, credentials):
    from .prepare import prepare, validate_prepared
    from .preflight import preflight
    configure_paths(root)
    state = read(root / 'STATUS.json')
    with (root / '.controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while not predecessor_complete():
            prior = read(PREDECESSOR / 'STATUS.json', {})
            proc = read(PREDECESSOR / 'PROCESS.json', {})
            state.update(phase='waiting_for_current_luna', updated_at=now(),
                predecessor_counts=prior.get('counts'), predecessor_finished_at=prior.get('finished_at'),
                predecessor_process_active=process_is_active(proc.get('pid'), PREDECESSOR))
            write(root / 'STATUS.json', state)
            time.sleep(20)
        state.update(phase='preparing_english_tasks_and_preflight', preparation_started_at=now(), updated_at=now())
        write(root / 'STATUS.json', state)
        from provider_lab.common import load_credentials
        credential = load_credentials(credentials)
        prepared = prepare(root, credential)
        preflight(root, credential)
        for key in MODELS:
            validate_prepared(root)
            run = root / 'runs' / key
            run.mkdir(parents=True, exist_ok=True)
            selection = {**prepared, 'solver_model': MODELS[key], 'model': MODELS[key],
                'enabled': True, 'preflight_sha256': sha(root / 'PREFLIGHT.json')}
            if (run / 'SELECTION.json').exists():
                if read(run / 'SELECTION.json') != selection:
                    raise ValueError('Immutable model selection differs')
            else:
                write(run / 'SELECTION.json', selection)
            previous = read(run / 'STATUS.json', {})
            if previous.get('finished_at') and len(previous.get('cases', [])) == 66:
                state['models'][key] = {'state': 'complete', 'cases': 66, 'counts': previous.get('counts')}
                continue
            state.update(phase='running_' + key, updated_at=now())
            state['models'][key] = {'state': 'running', 'cases': 66, 'run_directory': str(run)}
            write(root / 'STATUS.json', state)
            env = clean_environment()
            env.update(PYTHONPATH=os.pathsep.join([str(root / 'controller-code'), str(root / 'frozen-code'), str(HARBOR), str(HARBOR / 'scripts')]),
                       HARBOR_SOLVER_MODEL=MODELS[key], HARBOR_VLM_MODEL=VLM_MODEL)
            with (run / 'controller.log').open('ab') as output:
                process = subprocess.Popen([str(PYTHON), '-m', 'provider_external66', 'model-worker',
                    '--root', str(root), '--model', key, '--credentials', str(credentials)],
                    cwd=WORKSPACE, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)
                write(run / 'PROCESS.json', {'pid': process.pid, 'started_at': now(), 'target_concurrency': CONCURRENCY,
                    'model': MODELS[key], 'state': 'running'})
                while process.poll() is None:
                    progress = read(run / 'STATUS.json', {})
                    state['models'][key]['counts'] = progress.get('counts')
                    state.pop('new_solver_requests_sent', None)
                    state['updated_at'] = now()
                    write(root / 'STATUS.json', state)
                    time.sleep(20)
            progress = read(run / 'STATUS.json', {})
            if process.returncode or not progress.get('finished_at') or len(progress.get('cases', [])) != 66:
                raise RuntimeError('Model controller did not finish all 66 cases; logs retained: ' + key)
            state['models'][key].update(state='complete', counts=progress['counts'], finished_at=now())
            write(run / 'PROCESS.json', {'pid': process.pid, 'state': 'exited', 'exit_code': process.returncode,
                'finished_at': now(), 'target_concurrency': CONCURRENCY, 'model': MODELS[key]})
        state.update(phase='complete', finished_at=now(), updated_at=now())
        write(root / 'STATUS.json', state)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['start', 'watch', 'model-worker', 'resume'])
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--credentials', type=Path, default=CREDENTIALS)
    parser.add_argument('--model', choices=list(MODELS))
    args = parser.parse_args()
    root, credentials = args.root.absolute(), args.credentials.absolute()
    sys.path.insert(0, str(HARBOR / 'scripts'))
    if args.action in ['start', 'resume']:
        if args.action == 'start':
            from .prepare import initialize
            initialize(root, credentials)
        with (root / '.launch.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            proc = read(root / 'PROCESS.json', {})
            if process_is_active(proc.get('pid'), root):
                raise ValueError('Queue controller already active; duplicate launch rejected')
            if args.action == 'resume':
                for key in MODELS:
                    proc = read(root / 'runs' / key / 'PROCESS.json', {})
                    if process_is_active(proc.get('pid'), root):
                        raise ValueError('Model worker still active; duplicate resume rejected')
            env = clean_environment()
            env['PYTHONPATH'] = os.pathsep.join([str(root / 'controller-code'), str(root / 'frozen-code'), str(HARBOR), str(HARBOR / 'scripts')])
            with (root / 'controller.log').open('ab') as output:
                child = subprocess.Popen([str(PYTHON), '-m', 'provider_external66', 'watch', '--root', str(root),
                    '--credentials', str(credentials)], cwd=WORKSPACE, env=env,
                    stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
            write(root / 'PROCESS.json', {'pid': child.pid, 'started_at': now(), 'detached': True,
                'target_concurrency': CONCURRENCY, 'model_order': list(MODELS),
                'controller_code_sha256': tree(root / 'controller-code'), 'state': 'running'})
            print(json.dumps({'queued': True, 'pid': child.pid, 'root': str(root), 'trials': 132}))
        return
    try:
        if args.action == 'watch':
            watch(root, credentials)
        else:
            if not args.model:
                raise ValueError('Explicit model is required')
            model_worker(root / 'runs' / args.model, args.model, credentials)
    except BaseException as exc:
        directory = root if args.action == 'watch' else root / 'runs' / args.model
        write(directory / 'CONTROLLER_ERROR.json', {'time': now(), 'error_type': type(exc).__name__, 'error': str(exc)})
        state = read(directory / 'STATUS.json', {})
        state.update(phase='stopped_with_error', updated_at=now(), error_type=type(exc).__name__, error=str(exc))
        write(directory / 'STATUS.json', state)
        raise


if __name__ == '__main__':
    main()
