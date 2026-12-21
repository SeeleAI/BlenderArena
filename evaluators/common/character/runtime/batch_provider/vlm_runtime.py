#!/usr/bin/env python3
"""PNG-only Rewardkit judge: pinned alias, high effort and retained CLI events."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import tempfile
import time
import tomllib
import uuid
from pathlib import Path

from rewardkit import agents

MODEL = os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol')
LOG = Path('/logs/verifier')
VIEWS = ('front', 'back', 'left', 'right', 'top', 'bottom')
original_build = agents.CodexBackend._build_command
original_run = agents._run_judge_process


def build(self, schema_path, output_path):
    command = original_build(self, schema_path, output_path)
    if command[-1] != '-':
        raise RuntimeError('unexpected pinned Codex command format')
    provider = {'name': 'formal-explicit-provider', 'base_url': 'http://127.0.0.1:8765/v1',
                'wire_api': 'responses', 'env_key': 'CODEX_API_KEY'}
    config = {'model_provider': 'formal_provider', 'model_providers.formal_provider': provider,
              'model_reasoning_effort': 'high', 'analytics.enabled': False,
              'history.persistence': 'save-all'}
    args = []
    for key, value in config.items():
        serialized = ('{' + ','.join(k + '=' + json.dumps(v) for k, v in value.items()) + '}'
                      if isinstance(value, dict) else json.dumps(value))
        args += ['-c', key + '=' + serialized]
    attached = []
    for group in ('reference_views', 'candidate_views'):
        for view in VIEWS:
            path = Path('/app') / group / (view + '.png')
            if not path.is_file() or path.is_symlink():
                raise ValueError('missing or unsafe PNG')
            args += ['-i', str(path)]
            attached.append(str(path))
    (LOG / 'attached_images.json').write_text(json.dumps({'images': attached, 'count': 12}, indent=2))
    return command[:-1] + args + ['-']


async def run(command, *, stdin, cwd, env, timeout):
    if Path(str(command[0])).name != 'codex':
        return await original_run(command, stdin=stdin, cwd=cwd, env=env, timeout=timeout)
    target = LOG / ('attempt-' + uuid.uuid4().hex)
    target.mkdir(parents=True)
    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(*command,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        cwd=cwd, env=env, start_new_session=True, limit=16 * 1024 * 1024)
    chunks = [bytearray(), bytearray()]

    async def consume(stream, index):
        with (target / ('stdout.jsonl' if index == 0 else 'stderr.log')).open('wb', buffering=0) as output:
            while data := await stream.read(65536):
                output.write(data)
                chunks[index].extend(data)

    readers = [asyncio.create_task(consume(proc.stdout, 0)), asyncio.create_task(consume(proc.stderr, 1))]
    timed_out = False
    try:
        if stdin is not None:
            proc.stdin.write(stdin)
            await proc.stdin.drain()
            proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            timed_out = True
            os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
        await asyncio.gather(*readers)
        return proc.returncode, bytes(chunks[0]), bytes(chunks[1]), timed_out
    finally:
        if proc.returncode is None:
            os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
        await asyncio.gather(*readers, return_exceptions=True)
        # Rewardkit owns its own temporary CODEX_HOME and removes it on exit;
        # capture the actual session before that context manager closes.
        sessions = Path(env.get('CODEX_HOME', '/nonexistent')) / 'sessions'
        if sessions.is_dir():
            import shutil
            shutil.copytree(sessions, target / 'sessions', dirs_exist_ok=True)
        (target / 'timing.json').write_text(json.dumps({'wall_sec': time.monotonic() - started,
            'timeout_sec': timeout, 'timed_out': timed_out, 'return_code': proc.returncode}))


def has_error(value):
    if isinstance(value, dict):
        return bool(value.get('error')) or any(has_error(v) for v in value.values())
    return isinstance(value, list) and any(has_error(v) for v in value)


def main():
    LOG.mkdir(parents=True, exist_ok=True)
    config = tomllib.loads(Path('/tests/quality.toml').read_text())['judge']
    if config.get('model') != MODEL or config.get('reasoning_effort') != 'high':
        raise ValueError('VLM model/effort differs from explicit policy')
    token = os.environ['HARBOR_FORMAL_LOCAL_TOKEN']
    # Rewardkit requires OPENAI_API_KEY to be present before spawning Codex;
    # both names intentionally contain only the throwaway loopback token.
    os.environ.update(CODEX_API_KEY=token, OPENAI_API_KEY=token, OPENAI_BASE_URL='http://127.0.0.1:8765/v1')
    agents.CodexBackend._build_command = build
    agents._run_judge_process = run
    try:
        with tempfile.TemporaryDirectory(prefix='formal-vlm-codex-') as codex_dir:
            os.environ['CODEX_HOME'] = codex_dir
            from rewardkit.runner import run as judge
            scores = judge('/tests', workspace='/app', output=LOG / 'reward.json')
            sessions = Path(codex_dir) / 'sessions'
            if sessions.exists():
                import shutil
                shutil.copytree(sessions, LOG / 'sessions')
        details = json.loads((LOG / 'reward-details.json').read_text())
        reward = details.get('reward', {})
        if has_error(details) or reward.get('guard', {}).get('flagged'):
            raise RuntimeError('Rewardkit judge/guard error')
        score = scores.get('reward')
        if isinstance(score, bool) or score not in (0, 1):
            raise RuntimeError('missing or non-binary VLM answer')
        info = {'status': 'completed', 'answer': 'yes' if score == 1 else 'no',
                'binary_score': int(score), 'model': MODEL, 'reasoning_effort': 'high',
                'image_count': 12, 'mask_used': False, 'usage': reward.get('usage'),
                'raw_gt_accessible': False, 'rewardkit_version': '0.2.4'}
        (LOG / 'vlm_result.json').write_text(json.dumps(info, ensure_ascii=False, indent=2) + '\n')
        (LOG / 'answer.txt').write_text(info['answer'] + '\n')
        print(info['answer'])
    except BaseException as exc:
        (LOG / 'reward.json').unlink(missing_ok=True)
        (LOG / 'vlm_result.json').write_text(json.dumps({'status': 'judge_error',
            'error_type': type(exc).__name__, 'answer': None, 'model': MODEL, 'reasoning_effort': 'high'}))
        raise


if __name__ == '__main__':
    main()
