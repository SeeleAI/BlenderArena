"""NC 0.4: independent cold evidence, PNG-only review, original aggregation."""
import asyncio
from contextlib import asynccontextmanager
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import time
import uuid
from urllib.parse import urlsplit

from harbor.models.trial.config import TrialConfig
from harbor.models.verifier.result import VerifierResult
from harbor.trial.trial import Trial
from harbor.verifier.verifier import Verifier, RewardFileNotFoundError

from nc_common import read, sha, tree, write
from nc_protocol import (MODEL, metric_evidence, judge_packet, measured_observations, score_report,
                         attach_documentary_evidence, verify_evidence_files)
from nc_transport import gateway
from nc_review_cache import cached_visual_reviews
from nc_review_slots import review_slot

REVISION = 'nc-0.4.0-harbor-v1+nc-fixed-camera-v39'


def binding(task):
    manifest = read(os.environ['HARBOR_FORMAL_MANIFEST'])
    entries = [e for e in manifest['cases'] if e['path'] == str(task.paths.task_dir)]
    if len(entries) != 1:
        raise ValueError('Ambiguous NC runtime binding')
    entry = entries[0]
    if tree(entry['path']) != entry['staged_task_sha256']:
        raise ValueError('Frozen NC task changed before evaluation')
    return manifest, entry


@asynccontextmanager
async def render_slot():
    """Two process-safe GPU leases; no shared host policy or old run changes."""
    policy = read(os.environ['HARBOR_HOST_POLICY'])
    locks = Path(policy['state_directory']) / 'nc-render'
    locks.mkdir(exist_ok=True)
    owned = None
    index = None
    try:
        while owned is None:
            for i, gpu in enumerate((3, 4)):
                stream = (locks / ('gpu-' + str(gpu) + '.lock')).open('a+')
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    owned, index = stream, i
                    break
                except BlockingIOError:
                    stream.close()
            if owned is None:
                await asyncio.sleep(2)
        yield index
    finally:
        if owned is not None:
            fcntl.flock(owned, fcntl.LOCK_UN)
            owned.close()


def make_judge_task(rows, directory, manifest, timeout):
    task = directory / 'png-task'
    public = task / 'environment/public'
    tests = task / 'tests'
    public.mkdir(parents=True)
    tests.mkdir()
    write(public / 'packets.json', rows)
    hashes = tree(public)
    approved = sorted({tuple(sorted(r['sha256'] for r in row['images'])) for row in rows})
    if not approved or any(not s for s in approved):
        raise ValueError('Visual review requires actual trusted PNG evidence')
    approved = [list(s) for s in approved]
    write(directory / 'ISOLATION_MANIFEST.json', {
        'passed': True, 'public_sha256': hashes, 'approved_png_sets': approved,
        'raw_blend_accessible': False, 'private_accessible': False,
        'solver_identity_accessible': False, 'previous_scores_accessible': False,
        'model': MODEL, 'effort': 'high', 'time_limit_sec': timeout,
        'visual_metric_count': len(rows), 'votes_per_metric': 3,
        'blind_adjudication': True, 'sequential_requests': True})
    (task / 'environment/Dockerfile').write_text(
        'FROM ' + manifest['judge_image'] + '\nUSER root\n'
        'RUN rm -rf /app/public /app/output /app/judge\n'
        'COPY public/ /app/judge/\nWORKDIR /app/judge\n')
    (task / 'environment/.dockerignore').write_text('__pycache__/\n*.pyc\n')
    runtime = Path(__file__).parent
    for name in ['nc_common.py', 'nc_protocol.py', 'nc_judge.py']:
        shutil.copy2(runtime / name, tests / name)
    (tests / 'source/evaluator').mkdir(parents=True)
    for name in ['__init__.py', 'score.py']:
        shutil.copy2(runtime / 'source/evaluator' / name, tests / 'source/evaluator' / name)
    (tests / 'test.sh').write_text('#!/bin/bash\nset -euo pipefail\nexec /opt/rewardkit/bin/python -B /tests/nc_judge.py\n')
    (tests / 'test.sh').chmod(0o755)
    (task / 'instruction.md').write_text('Independent PNG review of a completed NC submission. No solver is invoked.\n')
    host = urlsplit(manifest['base_url']).hostname
    (task / 'task.toml').write_text(f'''schema_version = "1.4"
[metadata]
purpose = "nc_0_4_png_only"
ranking_eligible = false
[agent]
timeout_sec = 30
network_mode = "no-network"
[environment]
cpus = 1
memory_mb = 4096
storage_mb = 8192
build_timeout_sec = 600
network_mode = "no-network"
workdir = "/app/judge"
[verifier]
environment_mode = "separate"
timeout_sec = {timeout + 60}
network_mode = "allowlist"
allowed_hosts = [{json.dumps(host)}]
[verifier.environment]
network_mode = "allowlist"
allowed_hosts = [{json.dumps(host)}]
''')
    return task


class PNGVerifier(Verifier):
    async def verify(self):
        manifest = read(self.task.paths.task_dir.parent / 'ISOLATION_MANIFEST.json')
        code = ("import pathlib,hashlib;p=pathlib.Path('/app/judge');"
            "assert not any(x.is_symlink() for x in p.rglob('*'));"
            "actual={x.relative_to(p).as_posix():hashlib.sha256(x.read_bytes()).hexdigest() for x in p.rglob('*') if x.is_file()};"
            'assert actual==' + repr(manifest['public_sha256']) + ';'
            "assert not list(pathlib.Path('/app').rglob('*.blend'));"
            "assert not pathlib.Path('/var/run/docker.sock').exists()")
        checked = await self.environment.exec(command='python3 -c ' + shlex.quote(code), timeout_sec=60)
        write(self.trial_paths.verifier_dir / 'PNG_INPUT_VALIDATION.json', {
            'passed': checked.return_code == 0, 'before_inference': True,
            'approved_png_sets': manifest['approved_png_sets'],
            'raw_blend_accessible': False, 'private_protocol_in_model_context': False})
        if checked.return_code:
            raise RuntimeError('PNG-only input integrity failed before inference')
        async with gateway(self.environment, self.trial_paths.verifier_dir, manifest['approved_png_sets']) as token:
            self.override_env.update(HARBOR_FORMAL_LOCAL_TOKEN=token, HARBOR_VLM_MODEL=MODEL,
                VLM_TIME_LIMIT_SEC=str(manifest['time_limit_sec']))
            return await super().verify()


class NCVerifier(Verifier):
    async def prepare_cached_evidence(self, entry, logs):
        # A new render protocol invalidates all previous image/review caches.
        return False

    async def verify(self):
        started = time.monotonic()
        manifest, entry = binding(self.task)
        logs = self.trial_paths.verifier_dir
        try:
            cached = await self.prepare_cached_evidence(entry, logs)
            if not cached or cached['supplement_required']:
                # Real rendering retains the same two shared GPU leases.
                async with render_slot() as index:
                    self.override_env.update(NC_RENDER_GPU_INDEX=str(index), OMP_NUM_THREADS='4')
                    try:
                        return await super().verify()
                    except RewardFileNotFoundError:
                        pass
            else:
                self.override_env['OMP_NUM_THREADS'] = '4'
                try:
                    return await super().verify()
                except RewardFileNotFoundError:
                    pass
            checked = await self.environment.exec(command='chmod -R a+rwX /logs/verifier', user='root', timeout_sec=30)
            if checked.return_code:
                raise RuntimeError('Cannot collect independent verifier evidence')
            offline_status = read(logs / 'OFFLINE_STATUS.json') if (logs / 'OFFLINE_STATUS.json').exists() else {}
            if offline_status.get('status') == 'submission_missing':
                raise RuntimeError('Required model.blend not delivered; solver outcome retained, no VLM request')
            if offline_status.get('status') != 'ready_for_visual_review':
                raise RuntimeError('Trusted NC evidence preparation did not complete')
            directory = logs / 'offline'
            public = Path(entry['path']) / 'environment' / entry['public_directory']
            contract, profile = read(public / 'contract.json'), read(public / 'rubric.json')
            inspection = read(directory / 'INSPECTION.json')
            done = read(directory / 'DONE.json')
            if done.get('version') != 'nc-fixed-camera-v39' or done.get('status') != 'pilot_rendered':
                raise RuntimeError('Only full fixed-camera-v39 evidence is eligible for scoring')
            rig_path = self.task.paths.tests_dir/'source/private_rigs'/f"{contract['id']}.json"
            if sha(rig_path) != done['render_rig_sha256']:
                raise ValueError('Rendered evidence uses a different fixed camera configuration')
            rig = read(rig_path)
            evidence, supplements = metric_evidence(directory, rig)
            observations = measured_observations(profile, contract, inspection, directory)
            reused, reuse_receipt = {}, None
            observations.update(reused)
            if reuse_receipt is not None:
                write(logs / 'HISTORICAL_HIGH_REVIEW_REUSE.json', reuse_receipt)
            rows = []
            for metric in profile['metrics']:
                if metric['kind'] != 'visual' or metric['id'] in reused:
                    continue
                packet_evidence = {**evidence, **supplements.get(metric['id'], {})}
                packet, images = judge_packet(metric, contract, packet_evidence, directory,
                    rating_policy=profile.get('visual_rating_policy'))
                # Blind review contains no previous ratings or reviewer text.
                adjudication, _ = judge_packet(metric, contract, packet_evidence, directory,
                    adjudication=True, rating_policy=profile.get('visual_rating_policy'))
                rows.append({'metric': metric, 'packet': packet,
                    'adjudication_packet': adjudication, 'images': images})
            trial = result = None
            if rows:
                remaining = 7199 - (time.monotonic() - started) - 120
                if remaining <= 0:
                    raise RuntimeError('Verifier wall time exhausted before NC visual review')
                output = logs / 'png_judge'
                task = make_judge_task(rows, output, manifest, remaining)
                import network_dns
                from runner.environment import install
                os.environ.setdefault('HARBOR_MODEL_BASE_URL', manifest['base_url'])
                network_dns.install()
                install()
                trial = await Trial.create(TrialConfig.model_validate({
                    'task': {'path': str(task)}, 'trial_name': 'nc-vlm-' + uuid.uuid4().hex[:12],
                    'trials_dir': str(output / 'jobs'), 'agent': {'name': 'nop'},
                    'verifier': {'import_path': 'nc_verifier:PNGVerifier'},
                    'environment': {'delete': True, 'import_path': 'runner.environment:UnifiedDockerEnvironment',
                        'kwargs': {'auto_mounting': True, 'host_policy': os.environ['HARBOR_HOST_POLICY']}}}))
                async with review_slot(logs):
                    result = await trial.run()
                answers = trial.paths.verifier_dir / 'VISUAL_OBSERVATIONS.json'
                if not answers.is_file():
                    raise RuntimeError('PNG-only NC review did not return observations; preserve unknown score')
                observations.update(read(answers))
            if supplements:
                evidence = read(directory/'SENT_EVIDENCE.json')
            attach_documentary_evidence(profile, observations, evidence, directory)
            observed, combined, report = score_report(profile, observations, evidence, inspection)
            verify_evidence_files(profile, observed, directory)
            write(directory / 'OBSERVATIONS.json', observed)
            write(directory / 'ORIGINAL_RUBRIC_RESULT.json', combined)
            combined.update(evaluation_revision=REVISION, contract_version=contract['version'],
                public_input_sha256=entry['public_sha256'],
                vlm_trial_directory=str(trial.paths.trial_dir) if trial else None,
                vlm_exception=result.exception_info.model_dump(mode='json') if result and result.exception_info else None,
                historical_high_review_reuse=reuse_receipt,
                render_rig_version=done['version'], render_rig_sha256=done['render_rig_sha256'],
                render_rig_supplement=rig.get('supplement_revision'),
                new_visual_metrics=[row['metric']['id'] for row in rows],
                deterministic_weight=15, visual_weight=85, human_calibrated=False,
                ranking_eligible=False, score_authority='local_provisional_nc_v0.4',
                check_coverage=read(directory / 'CHECK_COVERAGE.json'))
            write(logs / 'evaluation.json', combined)
            write(logs / 'NC_SCORE_REPORT.json', report)
            if (result and result.exception_info) or combined['status'] != 'scored' or combined['score'] is None:
                raise RuntimeError('NC evaluation unresolved; partial observations retained')
            reward = combined['score'] / 100
            write(logs / 'reward.json', {'reward': reward})
            return VerifierResult(rewards={'reward': reward})
        except BaseException as exc:
            if not (logs / 'evaluation.json').exists():
                write(logs / 'evaluation.json', {'status': 'evaluation_unresolved', 'score': None,
                    'evaluation_revision': REVISION, 'error_type': type(exc).__name__, 'error': str(exc)})
            raise
