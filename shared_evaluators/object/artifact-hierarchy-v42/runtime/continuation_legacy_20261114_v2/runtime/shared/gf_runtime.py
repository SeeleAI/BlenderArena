"""Replay saved submissions and preserve the original author scoring protocol."""
import json
import os
from pathlib import Path
import shlex

from harbor.agents.nop import NopAgent
from harbor.models.verifier.result import VerifierResult
from provider_packages.verifier import PackageVerifier, binding


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


class ReplaySubmission(NopAgent):
    async def run(self, instruction, environment, context):
        source = Path(os.environ['GF_SUBMISSION_DIRECTORY'])
        await environment.exec(command='mkdir -p /app/output', timeout_sec=30)
        await environment.upload_dir(source_dir=source, target_dir='/app/output')
        write(self.logs_dir / 'REPLAY.json', {'solver_calls': 0, 'source': str(source),
                                             'saved_submission_replayed': True})


class ReevaluateVerifier(PackageVerifier):
    async def verify(self):
        _, entry = binding(self.task)
        root = Path(os.environ['OBJECT_PRIORITY_ROOT'])
        item = read(os.environ['GF_RECORD_INPUT'])
        logs = self.trial_paths.verifier_dir
        if item['mode'] == 'compare_then_evaluate':
            tests = self.task.paths.tests_dir
            pairs = [(root / 'runtime/shared/gf_compare.py', '/tmp/gf-compare.py'),
                     (root / 'baseline/blender_probe.py', '/tmp/gf-old-probe.py'),
                     (tests / 'scoring/text_runtime/blender_probe.py', '/tmp/gf-new-probe.py'),
                     (next((tests / 'fixture/package/gt/profiles').glob('*/profile.json')), '/tmp/gf-profile.json'),
                     (Path(item['source_trial']) / 'verifier/evaluation.json', '/tmp/gf-previous-evaluation.json')]
            for source, target in pairs:
                await self.environment.upload_file(source, target)
            checked = await self.environment.exec(command=(
                'blender --background --factory-startup --disable-autoexec --threads 2 '
                '--python-exit-code 1 --python /tmp/gf-compare.py '
                '> /logs/verifier/comparison-blender.log 2>&1'), timeout_sec=600)
            if not self.environment.is_path_mounted('/logs/verifier', logs):
                await self.environment.download_dir(source_dir='/logs/verifier', target_dir=logs)
            if checked.return_code or not (logs / 'COMPARISON.json').exists():
                raise RuntimeError('Saved-submission resolver comparison failed; see comparison-blender.log')
            comparison = read(logs / 'COMPARISON.json')
            if not comparison['reproduces_historical']:
                raise RuntimeError('Original evaluator did not reproduce the saved deterministic evidence')
            if comparison['unaffected']:
                # Validate all original PNG requests and three original SSE votes.
                # Failure falls back to a fresh canonical evaluation, never a guessed score.
                try:
                    from provider_packages.cached import original_aggregate
                    source_logs = Path(item['source_trial']) / 'verifier'
                    candidates = list((source_logs / 'png_judge/jobs').glob('*/verifier/VLM_RESPONSES.json'))
                    if len(candidates) != 1:
                        raise ValueError('A unique original three-vote judge is unavailable')
                    combined, audit = original_aggregate(entry, source_logs, candidates[0].parent.parent)
                    if combined['score'] != item['previous_score']:
                        raise ValueError('Revalidated score differs from the published original score')
                    evaluation = read(source_logs / 'evaluation.json')
                    evaluation.update(evaluator_revision='gf-recursive-collections-v1',
                        reevaluation_mode='unchanged_resolver_and_revalidated_original_votes',
                        source_trial=item['source_trial'], new_vlm_calls=0,
                        original_protocol_preserved=True)
                    write(logs / 'REUSED_VISUAL_EVIDENCE.json', audit)
                    write(logs / 'evaluation.json', evaluation)
                    write(logs / 'reward.json', {'reward': combined['score'] / 100})
                    return VerifierResult(rewards={'reward': combined['score'] / 100})
                except Exception as exc:
                    write(logs / 'VISUAL_REUSE_FALLBACK.json', {'reason': str(exc),
                          'action': 'fresh_canonical_evaluation'})
        result = await super().verify()
        evaluation = read(logs / 'evaluation.json')
        evaluation.update(evaluator_revision='gf-recursive-collections-v1',
                          reevaluation_mode='fresh_full_author_evaluation', source_trial=item['source_trial'])
        write(logs / 'evaluation.json', evaluation)
        return result
