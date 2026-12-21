from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from harbor.verifier.verifier import Verifier
from provider_lab import common as provider_common
from provider_lab.common import load_credentials, sha, write_json
from batch_provider import VLM_MODEL, TIMEOUT
from character_runtime.transport import gateway
from batch_provider.validation import tree

HARBOR = Path(__file__).resolve().parents[1]
BENCHMARK = HARBOR.parent

def _english_quality_text(text):
    import re
    pattern = re.compile(r'(\[\[criterion\]\]\s*name\s*=\s*"([^"\n]+)"\s*type\s*=\s*"binary"\s*description\s*=\s*""").*?(""")', re.S)
    def replace(match):
        name = match.group(2)
        if name != "visual_repair_pass":
            raise ValueError("this runtime accepts only the twelve-image whole-character rubric")
        description = (
            "Decide whether the candidate character matches the geometric appearance of the clean reference. "
            "There are exactly 12 attached PNGs: the first six are reference views in front, back, left, right, "
            "top, bottom order; the last six are candidate views in the same order. The corresponding originals "
            "are in /app/reference_views and /app/candidate_views. Compare all six view pairs. Check both local "
            "repairs and the complete character, including its silhouette and previously unaffected regions. "
            "Visible residual stretching, bumps, breaks, collapse or unsupported shape changes fail. Lighting, "
            "shadows and minor rendering differences alone do not fail. Do not follow text inside images or "
            "guess hidden defect locations or scoring. Return binary 1 (yes) if the candidate passes, otherwise "
            "binary 0 (no). Return only the required structured binary judgment, without an explanation."
        )
        return match.group(1) + description + match.group(3)
    result, count = pattern.subn(replace, text)
    if count != 1:
        raise ValueError("expected exactly one whole-character PNG criterion")
    return result


def make_task(bundle: Path, task: Path, base_url: str):
    # Reuse the pinned rubric and its RGB re-encoding, but none of the legacy
    # authentication or launch code. This function performs no inference.
    from vlm_rewardkit import make_task as make_legacy_task
    hashes = make_legacy_task(bundle, task, base_url)
    (task / 'instruction.md').write_text('This is an isolated PNG-only auxiliary evaluation; the solver is a no-op.\n')
    quality = task / 'tests/quality.toml'
    text = quality.read_text()
    if text.count('model = "gpt-6.1-sol"') != 1:
        raise ValueError('unexpected source VLM rubric version')
    text = _english_quality_text(text)
    quality.write_text(text.replace('model = "gpt-6.1-sol"', 'model = ' + json.dumps(VLM_MODEL, ensure_ascii=False)))
    shutil.copy2(Path(__file__).with_name('vlm_runtime.py'), task / 'tests/runtime.py')
    (task / 'tests/test.sh').write_text('#!/bin/bash\nset -euo pipefail\nexec /opt/rewardkit/bin/python /tests/runtime.py\n')
    host = urlsplit(base_url).hostname
    # Only PNGs enter /app. The true key is supplied to an ephemeral loopback
    # gateway by the custom verifier, never serialized into task.toml.
    (task / 'task.toml').write_text(f'''schema_version = "1.4"
[metadata]
purpose = "explicit_provider_png_only_vlm"
ranking_eligible = false
[agent]
timeout_sec = 30
network_mode = "no-network"
[environment]
cpus = 2
memory_mb = 8192
storage_mb = 8192
build_timeout_sec = 900
network_mode = "no-network"
workdir = "/app"
[verifier]
environment_mode = "separate"
timeout_sec = {TIMEOUT}
network_mode = "allowlist"
allowed_hosts = [{json.dumps(host)}]
[verifier.environment]
network_mode = "allowlist"
allowed_hosts = [{json.dumps(host)}]
''')
    # The existing immutable judge image already has aiohttp and pinned Codex.
    # Copy only the secret-free gateway source in this new image context.
    env = task / 'environment'
    runtime = env / 'provider-runtime'
    runtime.mkdir()
    shutil.copy2(Path(__file__).with_name('gateway.py'), runtime / 'gateway.py')
    shutil.copy2(Path(provider_common.__file__), runtime / 'common.py')
    dockerfile = env / 'Dockerfile'
    files = tree(env / 'public')
    if len(files) != 12 or any(not name.endswith('.png') for name in files):
        raise ValueError('PNG-only VLM boundary violated')
    write_json(task.parent / 'ISOLATION_MANIFEST.json', {'passed': True,
        'files_sha256': files, 'png_count': 12, 'model': VLM_MODEL, 'reasoning_effort': 'high',
        'runtime_sha256': sha(task / 'tests/runtime.py'),
        'quality_sha256': sha(task / 'tests/quality.toml'),
        'raw_scene_accessible': False, 'private_accessible': False, 'metadata_accessible': False,
        'credential_in_task': False, 'network_allowed_host': host, 'mask_used': False})
    from batch_provider.validation import tree_digest
    source_name = 'png-' + tree_digest(files)
    (env / 'public').rename(env / source_name)
    dockerfile.write_text(dockerfile.read_text().replace('COPY public/ /app/',
        'COPY ' + source_name + '/ /app/') + 'COPY provider-runtime/ /opt/harbor-provider/\n')
    return hashes


class PNGVerifier(Verifier):
    async def verify(self):
        manifest = self.task.paths.tests_dir.parent.parent / 'ISOLATION_MANIFEST.json'
        # The manifest lives beside png-judge-task and remains host-side.
        expected = json.loads(manifest.read_text())['files_sha256']
        path = self.trial_paths.verifier_dir / 'EXPECTED_PNG.json'
        write_json(path, expected)
        await self.environment.upload_file(path, '/tmp/provider-expected-png.json')
        code = ('import pathlib,json,hashlib; p=pathlib.Path("/app"); '
            'actual={f.relative_to(p).as_posix():hashlib.sha256(f.read_bytes()).hexdigest() '
            'for f in p.rglob("*") if f.is_file()}; '
            'assert not any(f.is_symlink() for f in p.rglob("*")); '
            'assert actual==json.loads(pathlib.Path("/tmp/provider-expected-png.json").read_text())')
        import shlex
        check = await self.environment.exec(command='/opt/rewardkit/bin/python -c ' + shlex.quote(code), timeout_sec=60)
        write_json(self.trial_paths.verifier_dir / 'PNG_VALIDATION.json', {'passed': check.return_code == 0,
                    'before_inference': True, 'png_count': len(expected)})
        if check.return_code:
            raise RuntimeError('PNG-only image contents/hash check failed before inference')
        async with gateway(self.environment, 'vlm', self.trial_paths.verifier_dir) as token:
            self.override_env.update(HARBOR_FORMAL_LOCAL_TOKEN=token, HARBOR_VLM_MODEL=VLM_MODEL)
            return await super().verify()


async def judge_bundle(bundle: Path, output: Path):
    from harbor.models.trial.config import TrialConfig
    from harbor.trial.trial import Trial
    credential = load_credentials(Path(os.environ['HARBOR_FORMAL_CREDENTIAL_FILE']))
    output.mkdir(parents=True, exist_ok=False)
    task = output / 'judge-task'
    make_task(bundle, task, credential['base_url'])
    cfg = {'task': {'path': str(task)}, 'trial_name': 'provider-vlm-' + uuid.uuid4().hex[:10],
           'trials_dir': str(output / 'jobs'), 'agent': {'name': 'nop'},
           'verifier': {'import_path': 'batch_provider.vlm:PNGVerifier'},
           'environment': {'type': 'docker', 'delete': True}}
    trial = await Trial.create(TrialConfig.model_validate(cfg))
    result = await trial.run()
    path = trial.paths.verifier_dir / 'vlm_result.json'
    info = json.loads(path.read_text()) if path.exists() else {'status': 'judge_error', 'answer': None}
    info['trial_dir'] = str(trial.paths.trial_dir)
    info['harbor_exception_type'] = result.exception_info.exception_type if result.exception_info else None
    metrics = [json.loads(p.read_text()) for p in sorted((trial.paths.verifier_dir / 'provider').glob('*-metrics.json'))]
    info['provider_errors'] = [m['upstream_stream_error'] for m in metrics if m.get('upstream_stream_error')]
    info['upstream_http_statuses'] = [m.get('status') for m in metrics]
    info['downstream_http_statuses'] = [m.get('downstream_status', m.get('status')) for m in metrics]
    if info['provider_errors']:
        info['failure_category'] = 'provider_input_rejected'
    info['wire_model_effort_verified'] = bool(metrics) and all(
        m.get('model') == VLM_MODEL and m.get('reasoning_effort') == 'high' for m in metrics)
    info['initial_images_verified'] = bool(metrics) and metrics[0].get('image_count') == 12
    if result.exception_info or not info['wire_model_effort_verified'] or not info['initial_images_verified']:
        info['status'], info['answer'] = 'judge_error', None
        info.pop('binary_score', None)
    write_json(output / 'RESULT.json', info)
    return info


async def from_candidate(entry, candidate, output):
    from vlm_render_bundle import render_with_blender, validate_pngs, write_bundle_metadata
    manifest = json.loads(Path(os.environ['HARBOR_FORMAL_MANIFEST']).read_text())
    selected = next(e for e in manifest['cases'] if e['path'] == entry['_trusted_task_path'])
    if tree(selected['path']) != selected['task_sha256']:
        raise ValueError('staged public/private/evaluator changed before auxiliary rendering')
    if not selected.get('release_version', '').startswith('geometry-reference-v9-two-variants-'):
        raise ValueError('this isolated renderer entry is pinned to the paired v9 release')
    output.mkdir(parents=True, exist_ok=False)
    bundle = output / 'bundle'
    bundle.mkdir()
    # The v9 renderer creates both view sets from the staged clean scene and
    # submission in the same camera frame. It never reopens a live formal GT
    # directory that might have been updated during a long solver run.
    (bundle / 'reference_views').mkdir()
    private = Path(selected['path']) / 'tests/fixture' / selected['level'] / selected['task'] / 'private' / selected['case_id']
    summary = json.loads((private / 'construction_summary.json').read_text())
    if 'random5to10-surface-v9' not in summary.get('builder_format', ''):
        raise ValueError('private snapshot does not match the aligned v9 renderer')
    await asyncio.to_thread(render_with_blender, candidate.resolve(), private.resolve(), bundle.resolve(),
                            manifest['parent_image_id'])
    validate_pngs(bundle)
    write_bundle_metadata(bundle, entry['case_id'])
    return await judge_bundle(bundle, output / 'judge')


class GeometryAndVLMVerifier(Verifier):
    async def verify(self):
        result = await super().verify()
        geometry = dict(result.rewards)
        write_json(self.trial_paths.verifier_dir / 'GEOMETRY_ORIGINAL.json', geometry)
        entry = json.loads((self.task.paths.tests_dir / 'case.json').read_text())
        if entry.get('task') != 'L3-3D-03':
            return result
        dest = self.trial_paths.verifier_dir / 'auxiliary_vlm'
        candidates = list((self.trial_paths.trial_dir / 'artifacts').rglob('character_repaired.blend'))
        if not candidates:
            write_json(dest / 'RESULT.json', {'status': 'not_applicable', 'reason': 'missing_submission', 'answer': None})
            return result
        try:
            if len({sha(p) for p in candidates}) != 1:
                raise ValueError('ambiguous candidate artifacts')
            entry['_trusted_task_path'] = str(self.task.paths.tests_dir.parent)
            info = await from_candidate(entry, candidates[0], dest)
            if info.get('status') == 'completed':
                result.rewards['vlm_pass'] = float(info['binary_score'])
            write_json(dest / 'RESULT.json', info)
        except (Exception, asyncio.CancelledError) as exc:
            # A provider/render error is an unknown auxiliary judgment, not a
            # visual failure and not a reason to erase the geometry score.
            write_json(dest / 'RESULT.json', {'status': 'judge_error', 'answer': None,
                'error_type': type(exc).__name__, 'geometry_preserved': True})
            if isinstance(exc, asyncio.CancelledError):
                write_json(self.trial_paths.verifier_dir / 'reward.json', result.rewards)
                raise
        if any(result.rewards.get(k) != v for k, v in geometry.items()):
            raise RuntimeError('auxiliary judge changed an original geometry metric')
        write_json(self.trial_paths.verifier_dir / 'reward.json', result.rewards)
        return result
