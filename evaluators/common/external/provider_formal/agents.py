from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

from harbor.agents.installed.codex import Codex
from provider_lab.common import write_json
from provider_formal import MODEL
from provider_formal.transport import gateway


class FormalCodex(Codex):
    async def install(self, environment):
        result = await environment.exec(command='codex --version', timeout_sec=30)
        if result.return_code or result.stdout.strip() != 'codex-cli 0.166.0':
            raise RuntimeError('expected pinned Codex 0.166.0 binary')

    async def run(self, instruction, environment, context):
        if self._resolved_model_name() != MODEL or self._resolve_auth_json_path() is not None:
            raise ValueError('model or global authentication differs from isolated policy')
        manifest = json.loads(Path(os.environ['HARBOR_FORMAL_MANIFEST']).read_text())
        entry = next((e for e in manifest['cases'] if e['name'] == environment.environment_name), None)
        # Harbor uses its staged task directory name as environment_name.
        if entry is None:
            raise ValueError('case missing from explicit public-input manifest')
        expected_path = self.logs_dir / 'EXPECTED_PUBLIC.json'
        write_json(expected_path, entry['public_sha256'])
        await environment.upload_file(expected_path, '/tmp/provider-expected-public.json')
        check = await environment.exec(command=(
            'python3 /opt/harbor-provider/check_public.py ' +
            shlex.quote('/app/public/' + entry['case_id']) + ' /tmp/provider-expected-public.json'), timeout_sec=90)
        passed = check.return_code == 0
        write_json(self.logs_dir / 'INPUT_VALIDATION.json', {'passed': passed,
            'case': entry['name'], 'public_sha256': entry['public_sha256'], 'before_inference': True})
        if not passed:
            raise RuntimeError('case image public hashes/privacy check failed; no request sent')
        async with gateway(environment, 'solver', self.logs_dir):
            return await super().run(instruction, environment, context)
