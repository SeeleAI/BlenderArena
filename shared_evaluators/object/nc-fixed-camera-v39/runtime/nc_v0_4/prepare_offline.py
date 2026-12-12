"""Trusted cold-open/render and active deterministic probes; no network."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from nc_common import read, tree, write


def main():
    case = read('/tests/case.json')
    logs = Path('/logs/verifier')
    directory = logs / 'offline'
    directory.mkdir()
    source = Path('/app/output')
    outputs = tree(source)
    write(logs / 'SUBMISSION_TRANSFER.json', {
        'source': str(source), 'files': outputs, 'full_output_directory': True,
        'separate_verifier': True, 'scripts_executed': False})
    if 'model.blend' not in outputs:
        write(logs / 'evaluation.json', {
            'status': 'submission_missing', 'score': None,
            'evaluation_revision': case['evaluation_revision'],
            'attribution': 'solver_missing_required_delivery',
            'reason': 'No model.blend collected; original solver outcome preserved; no invented score'})
        write(logs / 'OFFLINE_STATUS.json', {'status': 'submission_missing', 'required': 'model.blend'})
        return
    submission = directory / 'submission'
    shutil.copytree(source, submission, symlinks=False)
    if tree(submission) != outputs:
        raise ValueError('Complete submission transfer failed')
    write(directory / 'SUBMISSION_HASHES.json', outputs)
    public = Path(case['workdir'])
    command = ['blender', '--background', '--factory-startup', '--disable-autoexec',
        '--threads', '4', '--python-exit-code', '1', '--python', '/tests/source/tools/pilot_blender.py', '--',
        '--input', str(submission / 'model.blend'), '--contract', str(public / 'contract.json'),
        '--out', str(directory), '--device', 'CUDA']
    write(logs / 'OFFLINE_COMMANDS.json', {'render': command, 'network': 'none',
        'submission_sha256': outputs, 'scripts_disabled': True,
        'gpu_slot': os.environ.get('NC_RENDER_GPU_INDEX'), 'rubric_version': case['rubric_version']})
    started = time.monotonic()
    cached = os.environ.get('NC_TRUSTED_EVIDENCE_CACHE')
    if cached:
        raise RuntimeError('Legacy evidence caches are incompatible with fixed-camera-v39')
    render_returncode = 0
    if cached:
        cache = Path(cached)
        expected = read(cache / 'CACHE_MANIFEST.json')['files']
        actual = tree(cache)
        actual.pop('CACHE_MANIFEST.json', None)
        if actual != expected:
            raise ValueError('Transferred trusted evidence cache integrity failed')
        for path in cache.iterdir():
            if path.is_symlink() or path.name in {'submission', 'deterministic_probe_v1'}:
                raise ValueError('Unexpected trusted evidence cache entry')
            target = directory / path.name
            if path.is_dir():
                shutil.copytree(path, target)
            else:
                shutil.copy2(path, target)
        if read(directory / 'SUBMISSION_HASHES.json') != outputs:
            raise ValueError('Cached evidence belongs to another saved submission')
        source_receipt = read(cache / 'CACHE_SOURCE.json')
        supplementary = bool(source_receipt.get('supplement_required'))
        write(logs / 'CACHE_VALIDATION.json', {
            'passed': True, 'same_complete_submission': True,
            'original_image_hashes_verified': True, 'base_renderer_rerun': False,
            'supplementary_renderer_run': supplementary,
            'deterministic_probe_rerun': True, 'source': source_receipt})
        if supplementary:
            # A cached DONE receipt is never completion of a new subprocess.
            (directory / 'DONE.json').unlink(missing_ok=True)
            (directory / 'NATIVE_EVIDENCE_REPAIR.json').unlink(missing_ok=True)
            supplements = ['--evidence-repair-supplement']
            if source_receipt.get('base_supplement_required'):
                supplements += ['--material-swatch-supplement', '--downstream-state-supplement',
                                '--assembly-interface-supplement', '--surface-supplement']
            extra = command + supplements
            write(logs / 'SUPPLEMENT_COMMAND.json', {'command': extra,
                'network': 'none', 'original_submission_unchanged': True})
            with (directory / 'supplement-render.log').open('wb') as stream:
                process = subprocess.run(extra, stdout=stream, stderr=subprocess.STDOUT, timeout=6900)
            render_returncode = process.returncode
            receipt = read(directory / 'NATIVE_EVIDENCE_REPAIR.json') if (directory / 'NATIVE_EVIDENCE_REPAIR.json').is_file() else {}
            if process.returncode or receipt.get('status') != 'completed':
                raise RuntimeError('Native supplementary evidence renderer failed; old cached DONE cannot complete this stage')
    else:
        with (directory / 'render.log').open('wb') as stream:
            process = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=6900)
        render_returncode = process.returncode
    inspection = read(directory / 'INSPECTION.json')
    if inspection.get('status') == 'submission_invalid':
        write(logs / 'evaluation.json', {'status': 'submission_invalid', 'score': 0.0,
            'reason': inspection.get('reason'), 'evaluation_revision': case['evaluation_revision']})
        write(logs / 'reward.json', {'reward': 0.0})
        return
    if (render_returncode or not (directory / 'DONE.json').is_file() or
        read(directory / 'DONE.json').get('status') != 'pilot_rendered' or
        read(directory / 'DONE.json').get('version') != 'nc-fixed-camera-v39'):
        raise RuntimeError('Independent NC render did not complete; score remains unknown')
    sys.path.insert(0, '/tests/source')
    from tools.deterministic_evaluator import requires_blender_probe
    contract, profile = read(public / 'contract.json'), read(public / 'rubric.json')
    if requires_blender_probe(profile, contract):
        output = directory / 'deterministic_probe_v1/DETERMINISTIC_MEASUREMENTS.json'
        output.parent.mkdir()
        probe = ['blender', '--background', '--factory-startup', '--disable-autoexec',
            '--threads', '4', '--python-exit-code', '1', '--python', '/tests/source/tools/deterministic_blender.py', '--',
            '--input', str(submission / 'model.blend'), '--contract', str(public / 'contract.json'),
            '--rubric', str(public / 'rubric.json'), '--out', str(output)]
        with (output.parent / 'probe.log').open('wb') as stream:
            result = subprocess.run(probe, stdout=stream, stderr=subprocess.STDOUT,
                timeout=max(1, 7100 - (time.monotonic() - started)))
        write(output.parent / 'PROBE_STATUS.json', {'returncode': result.returncode,
            'status': 'completed' if result.returncode == 0 and output.exists() else 'evaluation_unresolved'})
    # Budget observations are diagnostics, not a new metric. The current
    # published rubric only scores deterministic D1 and D3.
    write(directory / 'CHECK_COVERAGE.json', {
        'scored_deterministic_metrics': [m['id'] for m in profile['metrics'] if m['kind'] == 'deterministic'],
        'deterministic_weight': 15, 'visual_weight': 85,
        'game_budget_targets': contract.get('budgets', {}),
        'budget_fully_verified': False, 'full_motion_clearance_verified': False,
        'note': 'Source mesh statistics and export diagnostics are retained. Images do not certify exact GPU-memory, primitive, or clearance budgets.'})
    write(logs / 'OFFLINE_STATUS.json', {'status': 'ready_for_visual_review',
        'wall_sec': time.monotonic() - started, 'submission_sha256': outputs})


if __name__ == '__main__':
    main()
