from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from harbor.models.trial.config import TrialConfig
from harbor.models.verifier.result import VerifierResult
from harbor.trial.trial import Trial
from harbor.verifier.verifier import Verifier, RewardFileNotFoundError
from provider_lab.common import load_credentials, sha, write_json
from provider_formal import MODEL, VLM_MODEL, TIMEOUT
from provider_formal.gateway import image_evidence
from provider_formal.transport import gateway
from provider_formal.validation import tree, tree_digest


def binding(task):
    manifest = json.loads(Path(os.environ['HARBOR_FORMAL_MANIFEST']).read_text())
    entry = next(e for e in manifest['cases'] if e['path'] == str(task.paths.task_dir))
    if tree(entry['path']) != entry['staged_task_sha256']:
        raise ValueError('staged task files drifted; stop before evaluation')
    return manifest, entry


class OfflineVerifier(Verifier):
    """Trusted synthetic submissions exercise rendering; never count as scores."""
    async def verify(self):
        _, entry = binding(self.task)
        await self.environment.exec(command='mkdir -p /app/output', timeout_sec=30)
        if entry['track'] in ('single_image', 'multi_view'):
            candidates = sorted((self.task.paths.tests_dir / 'fixture/package/gt/references').glob('*/model.blend'))
            if len(candidates) != 1:
                raise RuntimeError('offline control requires one packaged reference model')
            await self.environment.upload_file(candidates[0], '/app/output/model.blend')
        elif entry['track'] == 'edit':
            public_input = (self.task.paths.task_dir / 'environment' /
                            entry['public_directory'] / 'input/model.blend')
            await self.environment.upload_file(public_input, '/app/output/model.blend')
        else:
            # Only public contract roles are used; geometric quality is irrelevant
            # to this offline interface control and its result is excluded.
            script = '''import bpy,json,pathlib
bpy.ops.object.select_all(action='SELECT');bpy.ops.object.delete(use_global=False)
root=next(pathlib.Path('/app/public').iterdir())
contract=json.loads((root/'input/output_contract.json').read_text())
for i,(role,value) in enumerate(contract['roles'].items()):
 bpy.ops.mesh.primitive_cube_add(size=.03,location=(i*.01,0,.03))
 obj=bpy.context.object;obj.name='control_'+role
 value['objects']=[obj.name]
bpy.context.scene.unit_settings.system='METRIC'
bpy.context.scene.unit_settings.scale_length=1
pathlib.Path('/app/output/handoff_manifest.json').write_text(json.dumps(contract))
bpy.ops.wm.save_as_mainfile(filepath='/app/output/model.blend')
'''
            script_path = self.trial_paths.verifier_dir / 'synthetic_control.py'
            script_path.write_text(script)
            await self.environment.upload_file(script_path, '/tmp/synthetic_control.py')
            generated = await self.environment.exec(command='blender --background --factory-startup --disable-autoexec --python /tmp/synthetic_control.py > /logs/verifier/control-build.log 2>&1', timeout_sec=120)
            if generated.return_code:
                raise RuntimeError('public-contract synthetic control could not be generated')
        try:
            await super().verify()
        except RewardFileNotFoundError:
            report = json.loads((self.trial_paths.verifier_dir / 'evaluation.json').read_text())
            if report.get('status') == 'awaiting_vlm':
                write_json(self.trial_paths.verifier_dir / 'CONTROL_VALIDATION.json', {
                    'passed': True, 'model_requests_sent': 0, 'included_in_solver_results': False})
                return VerifierResult(rewards={'offline_interface_control': 1.0})
            raise
        raise RuntimeError('offline control did not reach the author visual evidence stage')


class PNGVerifier(Verifier):
    async def verify(self):
        manifest = json.loads((self.task.paths.task_dir.parent / 'ISOLATION_MANIFEST.json').read_text())
        expected_path = self.trial_paths.verifier_dir / 'EXPECTED_PUBLIC.json'
        write_json(expected_path, manifest['public_sha256'])
        await self.environment.upload_file(expected_path, '/tmp/expected-public.json')
        code = ('import pathlib,json,hashlib; p=pathlib.Path("/app/judge"); '
            'actual={f.relative_to(p).as_posix():hashlib.sha256(f.read_bytes()).hexdigest() for f in p.rglob("*") if f.is_file()}; '
            'assert not any(f.is_symlink() for f in p.rglob("*")); '
            'assert actual==json.loads(pathlib.Path("/tmp/expected-public.json").read_text()); '
            'assert set(actual)=={"request.json","validation.json"}; '
            'assert not any(pathlib.Path(x).exists() for x in ["/tests/fixture","/var/run/docker.sock"])')
        checked = await self.environment.exec(command='python3 -c ' + shlex.quote(code), timeout_sec=60)
        write_json(self.trial_paths.verifier_dir / 'INPUT_VALIDATION.json', {'passed': checked.return_code == 0,
                    'before_inference': True, 'image_count': manifest['image_count']})
        if checked.return_code:
            raise RuntimeError('isolated PNG judge image contents differ')
        async with gateway(self.environment, 'vlm', self.trial_paths.verifier_dir,
                           expected_image_count=manifest['image_count']) as token:
            self.override_env.update(HARBOR_FORMAL_LOCAL_TOKEN=token, HARBOR_VLM_MODEL=VLM_MODEL,
                VLM_TIME_LIMIT_SEC=str(manifest['time_limit_sec']))
            return await super().verify()


def make_judge_task(packet: Path, output: Path, manifest: dict, timeout: float):
    task = output / 'png-task'
    public = task / 'environment/public'
    public.mkdir(parents=True)
    tests = task / 'tests'
    tests.mkdir()
    for name in ('request.json', 'validation.json'):
        shutil.copy2(packet / name, public / name)
    request = json.loads((public / 'request.json').read_text())
    images = image_evidence(request['input'])
    if not images or any(row['mime'] != 'image/png' for row in images):
        raise ValueError('author packet must contain actual inline PNGs')
    if request.get('model') != VLM_MODEL or request.get('reasoning', {}).get('effort') != 'high' or 'max_output_tokens' in request:
        raise ValueError('author packet model/effort/budget invalid')
    files = tree(public)
    directory = 'packet-' + tree_digest(files)
    public.rename(public.with_name(directory))
    (task / 'environment/Dockerfile').write_text('FROM ' + manifest['judge_image'] + '\n'
        'COPY ' + directory + '/ /app/judge/\nWORKDIR /app/judge\n')
    (task / 'environment/.dockerignore').write_text('__pycache__/\n*.pyc\n')
    (task / 'instruction.md').write_text('Isolated post-submission image evaluation; the solver is a no-op.\n')
    package = Path(__file__).parent
    for name in ('judge_runtime.py', 'visible_validation.py'):
        shutil.copy2(package / name, tests / name)
    parser = Path(manifest['cases'][0]['path']) / 'tests/scoring/common/responses_parser.py'
    shutil.copy2(parser, tests / 'responses_parser.py')
    (tests / 'test.sh').write_text('#!/bin/bash\nset -euo pipefail\nexec /opt/rewardkit/bin/python /tests/judge_runtime.py\n')
    (tests / 'test.sh').chmod(0o755)
    host = urlsplit(manifest['base_url']).hostname
    (task / 'task.toml').write_text(f'''schema_version = "1.4"
[metadata]
ranking_eligible = false
purpose = "isolated_author_png_protocol"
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
    write_json(output / 'ISOLATION_MANIFEST.json', {'passed': True, 'public_sha256': files,
        'image_count': len(images), 'image_sha256': images, 'time_limit_sec': timeout,
        'docker_network': 'per-trial Harbor network',
        'model': VLM_MODEL, 'reasoning_effort': 'high', 'raw_scene_accessible': False,
        'private_profile_accessible': False, 'numeric_scores_accessible': False,
        'original_evaluator_accessible': False, 'votes': 3, 'votes_sequential': True})
    return task


class PackageVerifier(Verifier):
    async def verify(self):
        started = time.monotonic()
        manifest, entry = binding(self.task)
        from .cached import recover_case
        recovered = recover_case(manifest,entry,self.trial_paths)
        if recovered is not None:
            return VerifierResult(rewards={'reward':recovered['score']/100})
        self.override_env['HARBOR_VLM_MODEL'] = VLM_MODEL  # /tests/provider_offline.py constructs the packet here
        try:
            return await super().verify()
        except RewardFileNotFoundError:
            pass
        logs = self.trial_paths.verifier_dir
        evaluation = json.loads((logs / 'evaluation.json').read_text())
        if evaluation.get('status') != 'awaiting_vlm':
            raise RuntimeError('author offline verifier failed; no visual score guessed')
        output = logs / 'png_judge'
        output.mkdir()
        remaining = TIMEOUT - (time.monotonic() - started) - 120
        if remaining <= 0:
            raise RuntimeError('verifier time limit exhausted before PNG judging')
        task = make_judge_task(logs / 'visual-packet', output, manifest, remaining)
        import network_dns
        from runner.environment import install
        os.environ.setdefault('HARBOR_MODEL_BASE_URL', manifest['base_url'])
        network_dns.install()
        install()
        trial = await Trial.create(TrialConfig.model_validate({'task': {'path': str(task)},
            'trial_name': 'packages-vlm-' + uuid.uuid4().hex[:10], 'trials_dir': str(output / 'jobs'),
            'agent': {'name': 'nop'}, 'verifier': {'import_path': 'provider_packages.verifier:PNGVerifier'},
            'environment': {'delete': True, 'import_path': 'runner.environment:UnifiedDockerEnvironment',
                            'kwargs': {'auto_mounting': True, 'host_policy': os.environ['HARBOR_HOST_POLICY']}}}))
        result = await trial.run()
        answer = trial.paths.verifier_dir / 'VLM_RESPONSES.json'
        if result.exception_info or not answer.exists():
            evaluation.update(status='evaluation_error', score=None,
                errors=[{'code': 'isolated_png_judge_failed', 'trial': str(trial.paths.trial_dir)}])
            write_json(logs / 'evaluation.json', evaluation)
            raise RuntimeError('isolated author PNG judge failed; detailed logs retained')
        votes = json.loads(answer.read_text())
        if votes.get('status') != 'completed' or len(votes.get('repeats', [])) != 3:
            raise RuntimeError('three original votes missing')
        spec = importlib.util.spec_from_file_location('frozen_original_aggregate',
            self.task.paths.tests_dir / 'scoring/common/aggregate.py')
        author = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(author)
        profile = json.loads((logs / 'PROFILE_PRIVATE.json').read_text())
        det = json.loads((logs / 'DETERMINISTIC.json').read_text())
        evidence = json.loads((logs / 'EVIDENCE_PRIVATE.json').read_text())
        combined = author.aggregate(profile, det, {'repeats': votes['repeats'], 'evidence_manifest': evidence})
        if combined.get('status') == 'evaluation_error' or combined.get('score') is None:
            raise RuntimeError('original author aggregate rejected the evidence')
        evaluation.update(status=combined['status'], score=combined['score'], aggregate=combined,
            verifiers=combined['criterion_results'], model=VLM_MODEL, reasoning_effort='high',
            vlm_trial_dir=str(trial.paths.trial_dir), original_protocol_preserved=True,
            original_aggregate_sha256=sha(self.task.paths.tests_dir / 'scoring/common/aggregate.py'))
        write_json(logs / 'evaluation.json', evaluation)
        write_json(logs / 'reward.json', {'reward': combined['score'] / 100})
        return VerifierResult(rewards={'reward': combined['score'] / 100})
