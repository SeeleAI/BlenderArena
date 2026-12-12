"""No model calls: validate public bytes, then construct a labelled control."""
from __future__ import annotations
import json
import os
from pathlib import Path
import shlex

from harbor.agents.nop import NopAgent


class PendingControlAgent(NopAgent):
    async def run(self, instruction, environment, context):
        root = Path(os.environ['OBJECT_PRIORITY_ROOT'])
        entry = json.loads(Path(os.environ['PENDING_CONTROL_PLAN']).read_text())
        task = Path(entry['path'])
        expected = self.logs_dir / 'expected-public.json'
        expected.write_text(json.dumps(entry['public_sha256']))
        await environment.upload_file(expected, '/tmp/pending-public.json')
        await environment.upload_file(task / 'environment/check_public.py', '/tmp/pending-check.py')
        checked = await environment.exec(command=(
            'test ! -e /var/run/docker.sock && test ! -e /tests && '
            'python3 /tmp/pending-check.py ' + shlex.quote('/app/public/' + entry['case_id']) +
            ' /tmp/pending-public.json'), timeout_sec=90)
        (self.logs_dir / 'INPUT_VALIDATION.json').write_text(json.dumps({
            'passed': checked.return_code == 0, 'case_id': entry['case_id'],
            'public_sha256': entry['public_sha256'], 'solver_requests': 0,
            'private_tests_absent_during_control_agent': checked.return_code == 0,
        }, indent=2))
        if checked.return_code:
            raise RuntimeError('Public bytes or solver isolation check failed')
        if entry['kind'] == 'topology':
            if entry['variant'] == 'positive':
                parent = Path(json.loads((root / 'MANIFEST.json').read_text())['parent_preflight_directory'])
                original = parent / 'tasks' / entry['case_key'] / 'tests/upstream/bounded_geometry.py'
                await environment.upload_file(original, '/tmp/original_bounded.py')
                await environment.upload_file(task / 'tests/upstream/bounded_geometry.py', '/tmp/optimized_bounded.py')
                await environment.upload_file(root / 'runtime/shared/topology_neighborhood_regression.py',
                                              '/tmp/topology-neighborhood-regression.py')
                probe = await environment.exec(command=(
                    'blender -b --disable-autoexec -t 1 --python-exit-code 1 ' +
                    shlex.quote('/app/public/' + entry['case_id'] + '/input/input.blend') +
                    ' --python /tmp/topology-neighborhood-regression.py'), timeout_sec=180)
                (self.logs_dir / 'neighborhood-regression.log').write_text((probe.stdout or '') + (probe.stderr or ''))
                if probe.return_code:
                    raise RuntimeError('Topology neighborhood equivalence failed')
                await environment.download_file('/tmp/neighborhood-regression.json',
                                                self.logs_dir / 'NEIGHBORHOOD_REGRESSION.json')
            source = (task / 'tests/fixture/private/gt/canonical.blend'
                      if entry['variant'] == 'positive' else
                      task / 'environment/public/input/input.blend')
            await environment.upload_file(source, '/app/output/repaired.blend')
            return
        config = self.logs_dir / 'generation.json'
        config.write_text(json.dumps(entry))
        await environment.upload_file(config, '/tmp/pending-generation.json')
        await environment.upload_file(root / 'runtime/shared/generate_pending_control.py',
                                      '/tmp/generate-pending-control.py')
        result = await environment.exec(command=(
            'blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 1 '
            '--python /tmp/generate-pending-control.py -- /tmp/pending-generation.json'),
            timeout_sec=900)
        (self.logs_dir / 'generation.log').write_text((result.stdout or '') + (result.stderr or ''))
        if result.return_code:
            raise RuntimeError('Control generation failed; see generation.log')
        await environment.download_file('/tmp/control-generation-receipt.json',
                                        self.logs_dir / 'CONTROL_GENERATION.json')
