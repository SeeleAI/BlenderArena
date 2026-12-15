#!/usr/bin/env python3
"""Run the unmodified author verifier offline and capture its visual packet."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import types
from pathlib import Path

LOG = Path('/logs/verifier')
MODEL = os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol')


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def capture(profile_path, det_path, evidence_path, prompt_path, output, *args, **kwargs):
    common = Path('/tests/scoring/common')
    sys.path.insert(0, str(common))
    spec = importlib.util.spec_from_file_location('author_packet_builder', common / 'judge.py')
    author = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(author)
    author.MODEL = MODEL
    author.ENDPOINT = 'http://127.0.0.1:8765/v1/responses'
    author.ROOT = Path('/tmp/author-package')
    profile = json.loads(Path(profile_path).read_text())
    det = json.loads(Path(det_path).read_text())
    evidence = json.loads(Path(evidence_path).read_text())
    if (evidence.get('stage') != 'evaluate' or evidence.get('question_id') != profile['question_id'] or
            evidence.get('state', 'ok') != 'ok' or not evidence.get('images')):
        raise ValueError('author evidence stage/question binding invalid')
    # The author manifest uses package-relative public references, while its
    # candidate renders are absolute. Resolve those references against the
    # isolated package root rather than the temporary render directory.
    for row in evidence['images']:
        path = Path(row['file'])
        if not path.is_absolute():
            path = author.ROOT / path
        path = path.resolve()
        allowed = (author.ROOT / 'public').resolve() if row.get('owner') == 'reference' else Path(evidence_path).parent.resolve()
        if not path.is_relative_to(allowed) or path.suffix.lower() != '.png' or not path.is_file():
            raise ValueError('evidence image escaped its permitted public/render root')
        row['file'] = str(path)
    packet = LOG / 'visual-packet'
    packet.mkdir()
    normalized = author.prepare_images(evidence, Path(evidence_path), packet)
    request, _ = author.request_for(profile, normalized, Path(prompt_path).read_text(), Path(evidence_path))
    request.pop('max_output_tokens', None)
    request['reasoning'] = {'effort': 'high'}
    write(packet / 'request.json', request)
    # Only image IDs/roles and constraints already present in the visible
    # rubric go to the PNG judge. Weights, core flags and numeric scores stay.
    allowed = ('criterion_id', 'evidence_views', 'required_channels', 'required_variants')
    visible = {'criteria': [{k: c[k] for k in allowed if k in c} for c in profile['criteria']],
        'images': [{k: row[k] for k in ('id', 'owner', 'channel', 'variant') if k in row}
                   for row in normalized['images']]}
    write(packet / 'validation.json', visible)
    write(LOG / 'PROFILE_PRIVATE.json', profile)
    write(LOG / 'DETERMINISTIC.json', det)
    write(LOG / 'EVIDENCE_PRIVATE.json', normalized)
    pending = {'question_id': profile['question_id'], 'status': 'awaiting_vlm', 'score': None,
               'raw_score': None, 'criterion_results': [], 'errors': []}
    write(Path(output) / 'result.json', pending)
    return pending


def main():
    LOG.mkdir(parents=True, exist_ok=True)
    meta = json.loads(Path('/tests/case.json').read_text())
    root = Path('/tmp/author-package')
    root.mkdir()
    (root / 'public').symlink_to('/app/public/' + meta['case_id'], target_is_directory=True)
    (root / 'private').symlink_to('/tests/fixture/package', target_is_directory=True)
    # The unmodified runtime eagerly evaluates HERE.parents[3] even when the
    # package-root environment variable is set. Preserve its original nesting.
    nested_tests = root / 'tests'
    nested_tests.mkdir()
    shutil.copytree('/tests/scoring', nested_tests / 'scoring')
    for name in ('verify.py', 'migration.json'):
        shutil.copy2(Path('/tests') / name, nested_tests / name)
    offline_judge = types.ModuleType('judge')
    offline_judge.run = capture
    sys.modules['judge'] = offline_judge
    # The original verifier's presence check is satisfied with a dummy value;
    # its API function is replaced before execution, and Docker is offline.
    os.environ['BLENDERARENA_VLM_API_KEY'] = 'offline-preparation-only-not-a-provider-key'
    spec = importlib.util.spec_from_file_location('unmodified_author_verify', nested_tests / 'verify.py')
    author = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(author)
    author.PACKAGE = root
    original_blender = author.run_blender
    serial = 0

    def retained_blender(exe, script, extra, stage, env, timeout=1800):
        nonlocal serial
        serial += 1
        result = original_blender(exe, script, extra, stage, env, timeout)
        shutil.copy2(result[2], LOG / f'blender-{serial:02d}.log')
        return result

    author.run_blender = retained_blender
    sys.argv = ['verify.py', '--public', str(root / 'public'), '--private', '/tests/fixture/package',
        '--candidate', '/app', '--output', str(LOG / 'evaluation.json'), '--blender', shutil.which('blender')]
    author.main()
    report = json.loads((LOG / 'evaluation.json').read_text())
    if report['status'] == 'submission_invalid' and report['score'] == 0:
        write(LOG / 'reward.json', {'reward': 0.0})
    elif report['status'] != 'awaiting_vlm':
        raise RuntimeError('author offline verifier did not produce a valid visual packet: ' + report['status'])


if __name__ == '__main__':
    main()
