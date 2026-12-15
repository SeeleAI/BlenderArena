"""Replay archived NC submissions through the same native isolated verifier.

This is evaluator acceptance/regrading, not a solver queue. New model solving
continues to use harborctl without modifying its sealed sources or old plans.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import secrets
import sys
import uuid

from harbor.agents.nop import NopAgent
from harbor.models.trial.config import TrialConfig
from harbor.trial.trial import Trial

from nc_common import read, sha, tree, write


class ReplaySubmission(NopAgent):
    def __init__(self, *args, source_directory, expected_sha256, **kwargs):
        super().__init__(*args, **kwargs)
        self.source_directory = Path(source_directory)
        self.expected_sha256 = expected_sha256

    @staticmethod
    def name():
        return 'nc-submission-replay'

    async def run(self, instruction, environment, context):
        if tree(self.source_directory) != self.expected_sha256:
            raise ValueError('Archived submission changed before replay')
        await environment.upload_dir(self.source_directory, '/app/output')
        write(self.logs_dir / 'REPLAY_RECEIPT.json', {
            'solver_invoked': False, 'model_requests': 0,
            'source_directory': str(self.source_directory), 'source_sha256': self.expected_sha256})


def checked_sources(manifest, reuse, selected):
    cases = {r['candidate_id']: r for r in manifest['cases']}
    rows = []
    for source in reuse['cases']:
        cid = source['candidate_id']
        if selected and cid not in selected:
            continue
        task = cases[cid]
        original = read(Path(source['trial_directory']) / 'result.json')
        if original['id'] != source['original_trial_uuid'] or original.get('exception_info'):
            raise ValueError('Original Sol trial identity/exception mismatch: ' + cid)
        expected = {r['relative_path']: r['sha256'] for r in source['output_files']}
        if tree(source['output_directory']) != expected:
            raise ValueError('Sol submission hash mismatch: ' + cid)
        if tree(task['path']) != task['staged_task_sha256']:
            raise ValueError('Current replay task hash mismatch: ' + cid)
        rows.append({'task': task, 'source': source, 'output_sha256': expected})
    if selected and set(selected) != {r['source']['candidate_id'] for r in rows}:
        raise ValueError('Unknown replay case')
    rows.sort(key=lambda r: ({'NC-09': 0, 'NC-11': 1}.get(r['source']['candidate_id'], 2), r['source']['candidate_id']))
    return rows


def publish_link(path, record):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a+') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        previous = read(path) if path.exists() else {'records': []}
        rows = {r['source_trial_id']: r for r in previous['records']}
        rows[record['source_trial_id']] = record
        write(path, {'schema': 'nc-historical-submission-linked-regrade-v1',
            'solver_rerun': False, 'records': list(rows.values()), 'ranking_eligible': False})


async def replay(args):
    runtime = Path(__file__).resolve().parent
    harbor = next(p for p in runtime.parents if (p / 'runtime_control.py').is_file())
    sys.path.insert(0, str(harbor))
    import runtime_control
    import network_dns
    from runner.environment import install
    from runner.common import credentials, alive, now, process_identity
    install()
    manifest = read(args.runtime_manifest or runtime / 'MANIFEST.json')
    reuse = read(args.reuse_manifest)
    rows = checked_sources(manifest, reuse, args.case)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    policy = harbor / 'configs/host-runtime.json'
    provider = credentials(args.credential_file)
    if provider['base_url'] != manifest['base_url']:
        raise ValueError('Replay endpoint differs from frozen runtime')
    for name in list(os.environ):
        if name.startswith(('CODEX_', 'CLAUDE_', 'OPENAI_', 'ANTHROPIC_', 'HARBOR_')) or name == 'CLAUDECODE':
            os.environ.pop(name, None)
    manifest_path = output / 'MANIFEST.json'
    write(manifest_path, manifest)
    os.environ.update(HARBOR_FORMAL_MANIFEST=str(manifest_path),
        HARBOR_FORMAL_CREDENTIAL_FILE=str(args.credential_file), HARBOR_HOST_POLICY=str(policy),
        HARBOR_FORMAL_LOCAL_TOKEN=secrets.token_urlsafe(32), PYTHONDONTWRITEBYTECODE='1',
        HARBOR_DNS_AUDIT_DIR=str(output / 'network_audit'))
    network_dns.install()
    frozen_runtime = tree(runtime)
    write(output / 'PREFLIGHT.json', {'passed': True, 'model_requests': 0,
        'verified_submission_files': sum(len(r['output_sha256']) for r in rows),
        'runtime_sha256': frozen_runtime, 'cases': [r['source']['candidate_id'] for r in rows],
        'reuse_manifest_sha256': sha(args.reuse_manifest),
        'original_solver_records_modified': False, 'host_ceiling': read(policy)['max_active_cases']})
    write(output / 'CONTROLLER.json', {'pid': os.getpid(), 'process_start': process_identity(os.getpid()), 'started_at': now()})
    states = {r['source']['candidate_id']: {'state': 'queued'} for r in rows}
    sem = asyncio.Semaphore(args.concurrency)
    control = runtime_control.HostControl(policy)

    async def one(row):
        async with sem:
            task, source = row['task'], row['source']
            cid = source['candidate_id']
            name = 'ncr-' + cid.lower() + '-' + uuid.uuid4().hex[:10]
            lease = None
            try:
                if tree(runtime) != frozen_runtime:
                    raise ValueError('Replay runtime changed after preflight')
                states[cid] = {'state': 'waiting_for_shared_slot', 'source_trial_uuid': source['original_trial_uuid']}
                write(output / 'STATUS.json', states)
                while lease is None:
                    lease = await asyncio.to_thread(control.acquire_case, 'object-nc-sol-historical-replay', name)
                    if lease is None:
                        await asyncio.sleep(5)
                config = {'task': {'path': task['path']}, 'trial_name': name,
                    'trials_dir': str(output / 'jobs'),
                    'agent': {'import_path': 'nc_replay:ReplaySubmission',
                        'kwargs': {'source_directory': source['output_directory'], 'expected_sha256': row['output_sha256']}},
                    'verifier': {'import_path': 'nc_verifier:NCVerifier', 'override_timeout_sec': 7199},
                    'environment': {'type': 'docker', 'delete': True,
                        'import_path': 'runner.environment:UnifiedDockerEnvironment',
                        'kwargs': {'auto_mounting': True, 'host_policy': str(policy)}}}
                write(output / 'trials' / (name + '.json'), config)
                states[cid].update(state='evaluating', trial_name=name, started_at=now())
                write(output / 'STATUS.json', states)
                trial = await Trial.create(TrialConfig.model_validate(config))
                result = await trial.run()
                evaluation_path = trial.paths.verifier_dir / 'evaluation.json'
                evaluation = read(evaluation_path) if evaluation_path.exists() else {}
                score = evaluation.get('score') if not result.exception_info else None
                state = 'historical_submission_regraded' if score is not None else 'evaluation_unresolved'
                record = {'question_id': task['question_id'], 'case_key': task['name'],
                    'candidate_id': cid, 'model_key': 'sol-max', 'solver_model': source['solver_model'],
                    'score_version': task['score_version'], 'evaluation_revision': task['score_version'],
                    'render_rig_version': task['render_rig_version'],
                    'render_rig_sha256': task['render_rig_sha256'],
                    'state': state, 'score': score, 'record_kind': 'historical_submission_regrade',
                    'source_trial_id': source['original_trial_uuid'], 'source_trial_directory': source['trial_directory'],
                    'original_exception_info': source['solver_exception'],
                    'solver_contract_version': source['solver_contract_version'],
                    'solver_rubric_version': source['solver_rubric_version'],
                    'solver_reasoning_effort': source['reasoning_effort'],
                    'evaluation_rubric_version': '0.4.0-pilot-calibration',
                    'same_public_input_baseline': False, 'solver_rerun': False,
                    'source_submission_sha256': row['output_sha256'],
                    'evaluation_trial_directory': str(trial.paths.trial_dir),
                    'evaluation_trial_uuid': str(result.id),
                    'evaluation_exception_info': result.exception_info.model_dump(mode='json') if result.exception_info else None,
                    'evaluation_json': str(evaluation_path), 'finished_at': now(),
                    'ranking_eligible': False}
                publish_link(output / 'SOL_LINKED_IMPORTS.json', record)
                if args.linked_imports:
                    publish_link(args.linked_imports, record)
                states[cid].update(state=state, score=score, trial_directory=str(trial.paths.trial_dir), finished_at=now())
            except Exception as exc:
                states[cid].update(state='evaluation_error', error_type=type(exc).__name__, error=str(exc), finished_at=now())
            finally:
                if lease is not None:
                    await asyncio.to_thread(control.release_case, lease)
                write(output / 'STATUS.json', states)
                print(cid, states[cid]['state'], states[cid].get('score'), flush=True)

    await asyncio.gather(*(one(row) for row in rows))
    write(output / 'COMPLETE.json', {'finished_at': now(), 'cases': len(rows),
        'scored': sum(r['state'] == 'historical_submission_regraded' for r in states.values()),
        'solver_requests': 0})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-manifest', type=Path)
    parser.add_argument('--reuse-manifest', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--case', action='append')
    parser.add_argument('--concurrency', type=int, default=2)
    parser.add_argument('--credential-file', type=Path,
        default=(Path.home() / ".config/harbor-secrets/new-provider.json"))
    parser.add_argument('--linked-imports', type=Path)
    args = parser.parse_args()
    if not 1 <= args.concurrency <= 2:
        parser.error('NC acceptance replay supports one or two parallel cases')
    asyncio.run(replay(args))


if __name__ == '__main__':
    main()
