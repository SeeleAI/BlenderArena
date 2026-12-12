"""Preserve the original bag 70+30 protocol with six isolated model calls."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from harbor.models.trial.config import TrialConfig
from harbor.models.verifier.result import VerifierResult
from harbor.trial.trial import Trial
from harbor.verifier.verifier import RewardFileNotFoundError, Verifier

from delivery_verifier import clean_png, sha, write

ROOT = Path(__file__).resolve().parents[1]
IMAGE = 'blenderarena-delivery-vlm:bag-local-protocol-20261110-v2'
CALL_WALL_LIMIT_SEC = 600


class HybridReviewRequired(RuntimeError):
    """Real completed visual runs disagree or cannot resolve the evidence."""


def make_task(task, packet, base):
    expected = json.loads((ROOT / 'validation/bag_vlm_image.json').read_text())['image_id']
    actual = subprocess.check_output(['docker', 'image', 'inspect', IMAGE, '--format', '{{.Id}}'], text=True).strip()
    if expected != actual:
        raise RuntimeError('bag VLM image hash mismatch')
    request = json.loads((packet / 'request.json').read_text())
    public = task / 'environment/public'
    public.mkdir(parents=True)
    tests = task / 'tests'
    tests.mkdir()
    clean_images = []
    for row in request['images']:
        clean_png(packet / row['file'], public / row['file'])
        clean_images.append({k: row[k] for k in ('image_id', 'role', 'view_id', 'file', 'description', 'lighting')})
    write(public / 'criterion.json', request['criterion'])
    write(public / 'images.json', clean_images)
    # The VLM receives rubric text and image role IDs, never candidate hashes,
    # protocol IDs, technical scores, original evaluator or construction data.
    check_ids = request['criterion']['checks']
    candidate_ids = [r['image_id'] for r in request['images'] if r['role'] == 'candidate']
    schema = {'type': 'object', 'properties': {'checks': {'type': 'array', 'items': {
        'type': 'object', 'properties': {'id': {'type': 'string', 'enum': check_ids},
            'status': {'type': 'string', 'enum': ['pass', 'fail', 'unknown']},
            'reason': {'type': 'string'}, 'evidence': {'type': 'array', 'items': {
                'type': 'object', 'properties': {'image_id': {'type': 'string', 'enum': candidate_ids},
                    'bbox': {'type': 'array', 'items': {'type': 'number'}}, 'observation': {'type': 'string'}},
                'required': ['image_id', 'bbox', 'observation'], 'additionalProperties': False}}},
        'required': ['id', 'status', 'reason', 'evidence'], 'additionalProperties': False}}},
        'required': ['checks'], 'additionalProperties': False}
    write(tests / 'reply.schema.json', schema)
    (tests / 'test.sh').write_text('#!/bin/bash\nset -euo pipefail\npython3 /opt/delivery-vlm/bag_local_runtime.py\n')
    (task / 'instruction.md').write_text("Post-submission evaluation accepts only this task's public local visual rubric and PNGs; solving is a no-op.\n")
    (task / 'environment/Dockerfile').write_text(f'FROM {IMAGE}\nCOPY public/ /app/\nWORKDIR /app\n')
    host = urlparse(base).hostname
    (task / 'task.toml').write_text(f'''schema_version = "1.4"
[metadata]
ranking_eligible = false
[agent]
timeout_sec = 30
network_mode = "no-network"
[environment]
cpus = 1
memory_mb = 4096
storage_mb = 4096
build_timeout_sec = 300
network_mode = "no-network"
workdir = "/app"
[verifier]
environment_mode = "separate"
timeout_sec = 650
network_mode = "allowlist"
allowed_hosts = [{json.dumps(host)}]
[verifier.env]
OPENAI_API_KEY = "${{OPENAI_API_KEY}}"
HARBOR_MODEL_BASE_URL = {json.dumps(base)}
[verifier.environment]
network_mode = "allowlist"
allowed_hosts = [{json.dumps(host)}]
''')
    write(task.parent / 'ISOLATION_MANIFEST.json', {'passed': True, 'image': IMAGE, 'image_id': actual,
        'public_sha256': {p.relative_to(public).as_posix(): sha(p) for p in public.rglob('*') if p.is_file()},
        'private_accessible': False, 'raw_scene_accessible': False, 'technical_score_accessible': False,
        'candidate_name_or_origin_accessible': False, 'original_evaluator_accessible': False,
        'construction_metadata_accessible': False, 'model': 'gpt-6.1-sol', 'reasoning_effort': 'high',
        'wall_time_limit_sec': 600, 'no_token_tool_turn_cost_caps': True})


def provider_failure(logs, result):
    """Inspect the actual nested trial logs, preserving upstream cause/usage."""
    error = logs / 'call_error.json'
    call_error = {}
    if error.is_file():
        try:
            call_error = json.loads(error.read_text())
        except (OSError, ValueError):
            pass
    events = logs / 'provider-events.sse'
    provider_error = {}
    response_id = None
    usage = None
    completed = False
    if events.is_file():
        for line in events.read_text(errors='replace').splitlines():
            if not line.startswith('data: '):
                continue
            try:
                event = json.loads(line[6:])
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            response = event.get('response') or {}
            if isinstance(response, dict):
                response_id = response.get('id') or response_id
                usage = response.get('usage') or usage
            if event.get('type') == 'response.completed':
                completed = True
            if event.get('type') in {'error', 'response.failed', 'response.incomplete'}:
                detail = response.get('error') if isinstance(response, dict) else None
                detail = detail if isinstance(detail, dict) else event
                provider_error = {key: detail.get(key) for key in ('code', 'message')}
                provider_error['event_type'] = event['type']
    transient_exception_types = {
        'RemoteDisconnected', 'ConnectionResetError', 'ConnectionAbortedError',
        'ConnectionRefusedError', 'TimeoutError', 'socket.timeout',
    }
    if not provider_error and call_error.get('type') in transient_exception_types:
        provider_error = {'code': 'transport_' + call_error['type'],
                          'message': call_error.get('message', ''),
                          'event_type': 'transport_exception'}
    if not provider_error and call_error.get('type') == 'HTTPError':
        http_error = re.fullmatch(r'HTTP Error (502|503|504):[^\n]*', str(call_error.get('message', '')))
        if http_error:
            provider_error = {'code': 'http_' + http_error[1], 'message': call_error['message'],
                              'event_type': 'http_error'}
    retryable = bool(result.exception_info) and not completed and provider_error.get('code') in {
        'upstream_stream_read_error', 'upstream_connection_error',
        'upstream_connect_error', 'upstream_connection_reset', 'upstream_read_timeout',
        'http_502', 'http_503', 'http_504',
        'transport_RemoteDisconnected', 'transport_ConnectionResetError',
        'transport_ConnectionAbortedError', 'transport_ConnectionRefusedError',
        'transport_TimeoutError', 'transport_socket.timeout',
    }
    return {'exception_type': result.exception_info.exception_type if result.exception_info else None,
            'provider_error': provider_error, 'runtime_error': call_error,
            'provider_response_id': response_id, 'usage': usage,
            'usage_status': 'reported' if usage is not None else 'not_reported_by_provider',
            'completed_response_seen': completed, 'retryable_transport_error': retryable,
            'verifier_dir': str(logs)}


def _retryable_provider_failure(logs, result):
    return provider_failure(logs, result)['retryable_transport_error']


async def one_call(packet, output, attempt):
    base = os.environ['HARBOR_MODEL_BASE_URL']
    if (packet / f'reply_{attempt}.json').exists() or (packet / f'raw_response_{attempt}.json').exists():
        raise RuntimeError('refusing to overwrite recorded VLM reply or raw response')
    failures = []
    deadline = time.monotonic() + CALL_WALL_LIMIT_SEC
    transport_attempt = 0
    while time.monotonic() < deadline:
        transport_attempt += 1
        run_root = output if transport_attempt == 1 else output.with_name(
            output.name + f'-retry-{transport_attempt}')
        run_root.mkdir()
        await asyncio.to_thread(make_task, run_root / 'judge-task', packet, base)
        cfg = TrialConfig.model_validate({'task': {'path': str(run_root / 'judge-task')},
            'trial_name': 'bag-vlm-' + uuid.uuid4().hex[:10], 'trials_dir': str(run_root / 'jobs'),
            'agent': {'name': 'nop'}, 'environment': {'type': 'docker', 'delete': True}})
        trial = await Trial.create(cfg)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError('bag VLM call wall time exhausted during setup')
        try:
            result = await asyncio.wait_for(trial.run(), timeout=remaining)
        except TimeoutError:
            write(run_root / 'WALL_TIME_EXHAUSTED.json', {'wall_time_limit_sec': CALL_WALL_LIMIT_SEC,
                'transport_attempt': transport_attempt, 'previous_failures': failures,
                'verifier_dir': str(trial.paths.verifier_dir)})
            raise RuntimeError('bag VLM call exceeded its wall time; logs retained') from None
        logs = trial.paths.verifier_dir
        if result.exception_info:
            failure = {'attempt': transport_attempt, 'run_root': str(run_root),
                       **provider_failure(logs, result)}
            failures.append(failure)
            write(run_root / 'TRANSPORT_ATTEMPT.json', failure)
            write(output / 'RETRY_HISTORY.json', failures)
            if failure['retryable_transport_error'] and deadline - time.monotonic() > 5:
                await asyncio.sleep(min(2 ** min(transport_attempt, 5), max(0, deadline - time.monotonic())))
                continue
            cause = failure['provider_error'].get('code') or result.exception_info.exception_type
            raise RuntimeError(f'bag VLM call failed: {cause}; see {logs}')
        provenance = json.loads((logs / 'call_provenance.json').read_text())
        checks = json.loads((logs / 'model_checks.json').read_text())['checks']
        request = json.loads((packet / 'request.json').read_text())
        raw = packet / f'raw_response_{attempt}.json'
        shutil.copy2(logs / 'provider_response.json', raw)
        reply = {'origin': 'model_runner', 'request_id': request['request_id'],
            'criterion_id': request['criterion']['id'], 'provider': urlparse(base).hostname,
            'model': 'gpt-6.1-sol', 'model_version': provenance['model'],
            'parameters': provenance['parameters'], 'run_id': str(trial.config.trial_name),
            'provider_response_id': provenance['provider_response_id'], 'created_utc': provenance['created_utc'],
            'raw_response_file': raw.name, 'raw_response_sha256': sha(raw), 'checks': checks}
        path = packet / f'reply_{attempt}.json'
        if path.exists():
            raise RuntimeError('refusing to overwrite recorded VLM reply')
        write(path, reply)
        provenance['transport_attempt'] = transport_attempt
        provenance['transport_retries'] = failures
        write(run_root / 'RESULT.json', {**provenance, 'criteria': checks, 'status': 'completed'})
        if failures:
            write(output / 'RETRY_HISTORY.json', failures)
        return provenance
    raise RuntimeError('bag VLM call exhausted wall time after transport errors; logs retained')


async def verify(verifier):
    try:
        return await verifier.verify_offline()
    except RewardFileNotFoundError:
        pass
    log = verifier.trial_paths.verifier_dir
    evaluation = json.loads((log / 'evaluation.json').read_text())
    if evaluation.get('status') != 'awaiting_hybrid_vlm':
        raise RuntimeError('original hybrid evidence preparation failed')
    write(log / 'evaluation_preparation.json', evaluation)
    calls = []
    try:
        return await complete_hybrid(verifier, log, calls)
    except HybridReviewRequired:
        raise
    except Exception as exc:
        evaluation = json.loads((log / 'evaluation.json').read_text())
        evaluation.update(status='evaluation_error', score=None, vlm_call_usage=calls,
                          errors=[{'code': type(exc).__name__, 'message': str(exc)}])
        write(log / 'hybrid_calls.json', calls)
        write(log / 'evaluation.json', evaluation)
        raise


async def complete_hybrid(verifier, log, calls):
    for packet in sorted((log / 'hybrid_packets').iterdir()):
        if not (packet / 'request.json').is_file():
            continue
        for attempt in (1, 2):
            root = log / 'hybrid_judges'
            root.mkdir(exist_ok=True)
            calls.append(await one_call(packet, root / (packet.name + '-run-' + str(attempt)), attempt))
            write(log / 'hybrid_calls.json', calls)
    # Docker separate verifier logs are downloaded after prepare(), rather
    # than mounted from this host directory. Transfer the hash-bound real
    # replies explicitly before invoking the unchanged author validator.
    await verifier.environment.upload_dir(
        source_dir=log / 'hybrid_packets', target_dir='/logs/verifier/hybrid_packets')
    result = await verifier.environment.exec(command='python3 /tests/hybrid_bridge.py finalize', timeout_sec=120)
    await verifier.release_verifier_logs()
    if not verifier.environment.is_path_mounted('/logs/verifier/evaluation.json', log / 'evaluation.json'):
        await verifier.environment.download_file(
        source_path='/logs/verifier/evaluation.json', target_path=log / 'evaluation.json')
    if result.return_code:
        raise RuntimeError('original hybrid reply validator failed')
    evaluation = json.loads((log / 'evaluation.json').read_text())
    evaluation['vlm_call_usage'] = calls
    write(log / 'evaluation.json', evaluation)
    if evaluation.get('score') is None:
        # The author protocol explicitly keeps uncertainty and disagreements
        # unresolved, together with confirmed deterministic credit/interval.
        if any(row.get('status') == 'evaluation_error' for row in evaluation.get('verifiers', [])):
            raise RuntimeError('original hybrid reply validator rejected recorded evidence; see evaluation.json')
        raise HybridReviewRequired('original hybrid protocol left an unresolved interval; no final score fabricated')
    maximum = evaluation.get('max_score')
    score = evaluation.get('score')
    if (isinstance(score, bool) or isinstance(maximum, bool) or
            not isinstance(score, (int, float)) or not isinstance(maximum, (int, float)) or
            maximum <= 0):
        raise RuntimeError('hybrid evaluation returned an invalid numeric score')
    expected_reward = score / maximum
    for filename in ('reward.json', 'reward.txt'):
        if not verifier.environment.is_path_mounted('/logs/verifier/' + filename, log / filename):
            await verifier.environment.download_file(
            source_path='/logs/verifier/' + filename, target_path=log / filename)
    reward_data = json.loads((log / 'reward.json').read_text())
    actual_reward = reward_data.get('reward')
    try:
        reward_matches = abs(float(actual_reward) - expected_reward) <= 1e-12
    except (TypeError, ValueError):
        reward_matches = False
    if not reward_matches:
        evaluation.update(status='evaluation_error', score=None, errors=[{
            'code': 'reward_score_mismatch',
            'message': 'reward does not equal evaluation.score / evaluation.max_score',
            'expected_reward': expected_reward,
            'actual_reward': actual_reward,
        }])
        write(log / 'evaluation.json', evaluation)
        raise RuntimeError('hybrid reward/evaluation score mismatch; result withheld')
    return VerifierResult(rewards={'reward': expected_reward})
