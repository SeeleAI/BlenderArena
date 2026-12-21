"""Cold PBR technical inspection followed by a separate PNG-only Harbor trial."""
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

from authored_common import tree, write
from authored_protocol import build_packet, combine_votes, aggregate
from authored_transport import gateway


def binding(task):
    manifest = json.loads(Path(os.environ['HARBOR_FORMAL_MANIFEST']).read_text())
    entries = [e for e in manifest['cases'] if e['path'] == str(task.paths.task_dir)]
    if len(entries) != 1:
        raise ValueError('Ambiguous PBR runtime binding')
    entry = entries[0]
    if tree(entry['path']) != entry['staged_task_sha256']:
        raise ValueError('Frozen task drifted before evaluation')
    return manifest, entry


def make_judge_task(packet, evidence, directory, manifest, timeout):
    task = directory / 'png-task'
    public = task / 'environment/public'
    public.mkdir(parents=True)
    tests = task / 'tests'
    tests.mkdir()
    write(public / 'request.json', packet)
    write(public / 'validation.json', evidence)
    files = tree(public)
    write(tests / 'expected.json', files)
    write(directory / 'ISOLATION_MANIFEST.json', {
        'passed': True, 'public_sha256': files, 'image_count': len(evidence['images']),
        'image_sha256': [v['sha256'] for v in evidence['images']],
        'raw_blend_accessible': False, 'private_accessible': False,
        'technical_scores_accessible': False, 'original_evaluator_accessible': False,
        'time_limit_sec': timeout, 'model': packet['model'], 'effort': 'high',
        'votes': 3, 'votes_sequential': True})
    (task / 'environment/Dockerfile').write_text('FROM ' + manifest['judge_image'] + '\n'
        'USER root\nRUN rm -rf /app/public /app/output /app/judge\nCOPY public/ /app/judge/\nWORKDIR /app/judge\n')
    (task / 'environment/.dockerignore').write_text('__pycache__/\n*.pyc\n')
    package = Path(__file__).parent
    for name in ('judge_runtime.py', 'response_parser.py'):
        shutil.copy2(package / name, tests / name)
    (tests / 'test.sh').write_text('#!/bin/bash\nset -euo pipefail\nexec /opt/rewardkit/bin/python -B /tests/judge_runtime.py\n')
    (tests / 'test.sh').chmod(0o755)
    (task / 'instruction.md').write_text('Independent image review of a completed submission. Solver is a no-op.\n')
    host = urlsplit(manifest['base_url']).hostname
    (task / 'task.toml').write_text(f'''schema_version = "1.4"
[metadata]
ranking_eligible = false
purpose = "pbr_authoring_v2_png_only"
[agent]
timeout_sec = 30
network_mode = "no-network"
[environment]
cpus = 1
memory_mb = 4096
storage_mb = 4096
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
        manifest = json.loads((self.task.paths.task_dir.parent / 'ISOLATION_MANIFEST.json').read_text())
        code = ("import pathlib,json,hashlib;p=pathlib.Path('/app/judge');"
                "assert not any(x.is_symlink() for x in p.rglob('*'));"
                "actual={x.relative_to(p).as_posix():hashlib.sha256(x.read_bytes()).hexdigest() for x in p.rglob('*') if x.is_file()};"
                'assert actual==' + repr(manifest['public_sha256']) + ';'
                "assert not list(pathlib.Path('/app').rglob('*.blend'));"
                "assert not pathlib.Path('/tests/evaluator').exists();"
                "assert not pathlib.Path('/var/run/docker.sock').exists()")
        checked = await self.environment.exec(command='python3 -c ' + shlex.quote(code), timeout_sec=60)
        write(self.trial_paths.verifier_dir / 'PNG_INPUT_VALIDATION.json', {
            'passed': checked.return_code == 0, 'before_inference': True,
            'image_count': manifest['image_count'], 'expected_png_sha256': manifest['image_sha256']})
        if checked.return_code:
            raise RuntimeError('PNG-only image contents differ from evidence manifest')
        async with gateway(self.environment, self.trial_paths.verifier_dir, manifest['image_sha256']) as token:
            self.override_env.update(HARBOR_FORMAL_LOCAL_TOKEN=token, HARBOR_VLM_MODEL=manifest['model'],
                                     VLM_TIME_LIMIT_SEC=str(manifest['time_limit_sec']))
            return await super().verify()


class AuthoredPBRVerifier(Verifier):
    async def verify(self):
        started = time.monotonic()
        manifest, entry = binding(self.task)
        logs = self.trial_paths.verifier_dir
        try:
            return await super().verify()
        except RewardFileNotFoundError:
            pass
        checked = await self.environment.exec(command='chmod -R a+rwX /logs/verifier', user='root', timeout_sec=30)
        if checked.return_code:
            raise RuntimeError('Could not publish independent verifier logs')
        observations = json.loads((logs / 'observations.json').read_text())
        if observations.get('status') != 'technical_measured_visual_pending':
            raise RuntimeError('Cold PBR inspection did not complete; score remains unknown')
        try:
            source = Path(entry['path'])
            public = source / 'environment' / entry['public_directory']
            contract = json.loads((public / 'contract.json').read_text())
            # The original builder expects task/public; use a lightweight host
            # facade, never copy any submission or evaluator into the judge.
            facade = logs / 'packet_source'
            facade.mkdir()
            (facade / 'public').symlink_to(public, target_is_directory=True)
            shutil.copy2(source / 'instruction.md', facade / 'instruction.md')
            packet, evidence = build_packet(facade, logs, contract, observations)
            remaining = 7199 - (time.monotonic() - started) - 120
            if remaining <= 0:
                raise RuntimeError('Verifier wall clock exhausted before visual review')
            output = logs / 'png_judge'
            task = make_judge_task(packet, evidence, output, manifest, remaining)
            from runner.environment import install
            install()
            trial = await Trial.create(TrialConfig.model_validate({
                'task': {'path': str(task)}, 'trial_name': 'pbr-vlm-' + uuid.uuid4().hex[:12],
                'trials_dir': str(output / 'jobs'), 'agent': {'name': 'nop'},
                'verifier': {'import_path': 'authored_verifier:PNGVerifier'},
                'environment': {'delete': True, 'import_path': 'runner.environment:UnifiedDockerEnvironment',
                    'kwargs': {'auto_mounting': True, 'host_policy': os.environ['HARBOR_HOST_POLICY']}}}))
            result = await trial.run()
            answer = trial.paths.verifier_dir / 'VLM_RESPONSES.json'
            if result.exception_info or not answer.exists():
                raise RuntimeError('Independent PNG trial failed; complete logs retained at ' + str(trial.paths.trial_dir))
            votes = json.loads(answer.read_text())
            if votes.get('status') != 'completed' or len(votes.get('votes', [])) != 3:
                raise RuntimeError('Three complete visual votes required')
            visual = combine_votes(votes['votes'])
            combined = aggregate(contract, observations, visual)
            combined.update(evaluation_revision=contract['revision'],
                            original_gt_used=False, human_calibrated=False, vlm_trial_dir=str(trial.paths.trial_dir),
                            submission_provenance={'sha256': observations['submission_sha256'],
                                'scripts_disabled': observations['scripts_disabled'],
                                'candidate_render_settings_used': False})
            write(logs / 'evaluation.json', combined)
            if combined.get('status') != 'scored' or combined.get('score') is None:
                raise RuntimeError('PBR visual consensus requires review; score remains unknown')
            write(logs / 'reward.json', {'reward': combined['score'] / 100})
            return VerifierResult(rewards={'reward': combined['score'] / 100})
        except BaseException as exc:
            previous = json.loads((logs / 'evaluation.json').read_text()) if (logs / 'evaluation.json').exists() else {}
            if previous.get('status') != 'scored':
                write(logs / 'evaluation.json', dict(previous, status='evaluation_unresolved', score=None,
                    evaluation_revision=entry['score_version'],
                    error_type=type(exc).__name__, error=str(exc)))
            raise
