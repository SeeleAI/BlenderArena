"""Run canonical geometry evaluation in a separate Docker container, then VLM."""
from __future__ import annotations
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import shutil
import tempfile
from contextlib import contextmanager
from harbor.verifier.verifier import Verifier
from harbor.models.verifier.result import VerifierResult
from provider_lab.common import sha, write_json
from batch_provider.validation import tree

ROOT = Path(__file__).resolve().parents[2]
TIMEOUT = 7199


def case_entry(task):
    path = Path(task).resolve()
    index_path = ROOT / 'INDEX.json'
    if index_path.is_file():
        entries = json.loads(index_path.read_text())['cases']
        entry = next((e for e in entries if Path(e['path']).resolve() == path), None)
        if entry is not None:
            if tree(path) != entry['task_sha256']:
                raise ValueError('Character task differs from its published hash manifest')
            return entry

    # Isolated verifier clones may carry only one trusted task and omit the
    # collection INDEX.json. In that layout tests/case.json is the task's
    # evaluator-owned manifest, and its public hashes still bind the exact
    # input files used for the score.
    case_path = path / 'tests' / 'case.json'
    if not case_path.is_file():
        raise FileNotFoundError('Character task has neither INDEX.json entry nor tests/case.json')
    case = json.loads(case_path.read_text())
    public_dirs = sorted((path / 'environment').glob('public*'))
    if len(public_dirs) != 1:
        raise ValueError('Character task must contain exactly one public input directory')
    actual_public_hashes = tree(public_dirs[0])
    if actual_public_hashes != case.get('public_sha256'):
        raise ValueError('Character public inputs differ from tests/case.json')
    return {
        'path': str(path),
        'task': case['task'],
        'case_id': case['case_id'],
        'evaluator_version': case['evaluator_version'],
        'public_directory': public_dirs[0].name,
        'public_sha256': case['public_sha256'],
        'task_sha256': None,
    }


@contextmanager
def mounted_tests(task, task_id):
    tests = task / 'tests'
    target = Path('fixture/L3/L3-3D-03/public')
    if task_id != 'L3-3D-03' or (tests / target).is_dir():
        yield tests
        return
    # Git omits empty directories. Docker needs the nested tmpfs mount point
    # before mounting the enclosing fixture read-only.
    with tempfile.TemporaryDirectory(prefix='blenderarena-tests-') as scratch:
        staged = Path(scratch) / 'tests'
        shutil.copytree(tests, staged, symlinks=True)
        (staged / target).mkdir()
        yield staged


def evaluate(entry, submission, output):
    """Evaluate without inference; all input/private/evaluator mounts are read-only."""
    case_entry(entry['path'])
    submission = Path(submission).resolve()
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('Preserve existing evaluator evidence: ' + str(output))
    if output.is_relative_to(ROOT):
        raise ValueError('Write fresh evaluations outside the immutable collection')
    files = tree(submission)
    output.mkdir(parents=True)
    image = json.loads((ROOT / 'runtime/MANIFEST.json').read_text())['verifier_image_id']
    mount = lambda src, dst: ['--mount', f'type=bind,src={Path(src).resolve()},dst={dst},readonly']
    cmd = ['docker','run','--rm','--pull=never','--network=none','--read-only',
        '--cpus=4','--memory=16g','--cap-drop=ALL','--security-opt=no-new-privileges',
        '--user',f'{os.getuid()}:{os.getgid()}','--tmpfs','/tmp:rw,size=2g',
        '-e','PYTHONDONTWRITEBYTECODE=1','-e','OMP_NUM_THREADS=4']
    task = Path(entry['path'])
    cmd += mount(task/'environment'/entry['public_directory'], '/public/'+entry['case_id'])
    cmd += mount(submission,'/candidate')
    tests_position = len(cmd)
    cmd += ['--mount',f'type=bind,src={output},dst=/logs/verifier']
    if entry['task'] == 'L3-3D-03':
        cmd += ['--tmpfs',f'/tests/fixture/L3/L3-3D-03/public:rw,size=1m,uid={os.getuid()},gid={os.getgid()}']
    cmd += [image,'python3','/tests/verify.py','--tests','/tests','--public','/public/'+entry['case_id'],
        '--candidate','/candidate','--logs','/logs/verifier','--timeout',str(TIMEOUT)]
    write_json(output/'SUBMISSION_HASHES.json',files)
    with mounted_tests(task, entry['task']) as tests, (output/'container.log').open('wb') as log:
        cmd[tests_position:tests_position] = mount(tests, '/tests')
        write_json(output/'COMMAND.json',cmd)
        completed = subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,timeout=TIMEOUT+60)
    if completed.returncode:
        raise RuntimeError('Isolated evaluator failed; inspect ' + str(output/'container.log'))
    result = json.loads((output/'evaluation.json').read_text())
    for key in ['task','case_id','evaluator_version']:
        if result.get(key) != entry[key]:
            raise ValueError('Evaluation identity/version mismatch: ' + key)
    score=result.get('official_score')
    if isinstance(score,bool) or not isinstance(score,(int,float)) or not math.isfinite(score) or not 0<=score<=1:
        raise ValueError('Invalid official score')
    if tree(submission)!=files:
        raise ValueError('Submission changed during read-only evaluation')
    write_json(output/'ISOLATION.json',{'passed':True,'network':'none','image_id':image,
        'canonical_public':True,'private_visible_to_solver':False,'submission_unchanged':True,
        'scoring_version':result['evaluator_version'],'model_requests':0})
    return result


class CharacterVerifier(Verifier):
    async def verify(self):
        entry=case_entry(self.task.paths.tests_dir.parent)
        # Harbor transfers declared artifacts to the separate verifier first.
        submission=self.trial_paths.verifier_dir/'submission'
        submission.mkdir(parents=True,exist_ok=False)
        await self.environment.download_dir(source_dir='/app/output',target_dir=submission)
        result=await asyncio.to_thread(evaluate,entry,submission,self.trial_paths.verifier_dir/'rule')
        rewards={'reward':result['official_score']}
        write_json(self.trial_paths.verifier_dir/'evaluation.json',result)
        if entry['task']=='L3-3D-03' and (submission/'character_repaired.blend').is_file():
            from batch_provider.vlm import from_candidate
            dest=self.trial_paths.verifier_dir/'auxiliary_vlm'
            try:
                info=await from_candidate({'_trusted_task_path':entry['path'],'case_id':entry['case_id']},submission/'character_repaired.blend',dest)
                if info.get('status')=='completed':
                    rewards['vlm_pass']=float(info['binary_score'])
            except Exception as exc:
                write_json(dest/'RESULT.json',{'status':'judge_error','answer':None,
                    'error_type':type(exc).__name__,'geometry_preserved':True})
        write_json(self.trial_paths.verifier_dir/'reward.json',rewards)
        return VerifierResult(rewards=rewards)
