"""Harbor adapters running the genuine, pinned Codex/Claude Code CLIs."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from harbor.agents.installed.codex import Codex
from harbor.agents.installed.claude_code import ClaudeCode

from provider_lab.common import load_credentials
from provider_lab.common import write_json


class GatewayMixin:
    async def install(self, environment):
        # Both genuine CLI binaries and conversion dependencies are pinned in
        # the lab image. Network installation could change the experiment.
        command = 'codex --version && claude --version'
        result = await environment.exec(command=command, timeout_sec=30)
        if result.return_code:
            raise RuntimeError('pinned client binaries missing from lab image')

    async def run(self, instruction, environment, context):
        path = os.environ.get('HARBOR_LAB_CREDENTIAL_FILE')
        if not path:
            raise RuntimeError('explicit lab credential file is required')
        credential = load_credentials(Path(path))
        route_path = Path(os.environ['HARBOR_LAB_ROUTE_MANIFEST'])
        routes = json.loads(route_path.read_text())['models']
        model = self._resolved_model_name()
        route = next((r for r in routes if r['model'] == model), None)
        if route is None:
            raise RuntimeError('model missing from explicit route manifest')
        check = await environment.exec(command='sha256sum /app/public/challenge.json', timeout_sec=15)
        actual = check.stdout.split()[0] if check.return_code == 0 and check.stdout else None
        passed = actual == route.get('input_sha256') and actual is not None
        write_json(self.logs_dir / 'input-validation.json', {
            'model': model, 'expected_sha256': route.get('input_sha256'),
            'actual_sha256': actual, 'passed': passed, 'checked_before_inference': True})
        if not passed:
            raise RuntimeError('public input hash differs from route manifest; no model request sent')
        settings = {**credential, 'model': model, 'protocol': route['protocol'],
                    'local_token': os.environ['HARBOR_LAB_LOCAL_TOKEN']}
        runtime_file = None
        try:
            with tempfile.NamedTemporaryFile('w', dir=Path(path).parent,
                    prefix='.lab-runtime-', suffix='.json', delete=False) as stream:
                runtime_file = Path(stream.name)
                os.chmod(runtime_file, 0o600)
                json.dump(settings, stream)
            await environment.upload_file(runtime_file, '/tmp/harbor-provider-secret.json')
        finally:
            if runtime_file:
                runtime_file.unlink(missing_ok=True)
        # The gateway consumes and immediately unlinks its temporary secret.
        # Only a throwaway local token is exposed to the model client.
        command = (
            'mkdir -p /logs/agent/provider && chmod 600 /tmp/harbor-provider-secret.json && '
            'python3 /opt/harbor-provider-lab/gateway.py /tmp/harbor-provider-secret.json '
            '> /logs/agent/provider/gateway.log 2>&1 < /dev/null &'
        )
        try:
            await environment.exec(command=command, timeout_sec=10)
            health = await environment.exec(command=(
                "python3 -c 'import urllib.request,time; "
                "exec(\"for _ in range(60):\\n try:\\n  urllib.request.urlopen("
                "\\\"http://127.0.0.1:8765/health\\\",timeout=1);break\\n "
                "except Exception:time.sleep(.5)\\nelse:raise RuntimeError(\\\"gateway failed to start\\\")\")'"
            ), timeout_sec=35)
            if health.return_code:
                raise RuntimeError('loopback gateway failed to start; inspect retained gateway log')
            return await super().run(instruction, environment, context)
        finally:
            try:
                await environment.download_dir(
                    source_dir='/logs/agent/provider', target_dir=self.logs_dir / 'provider')
            except Exception as exc:
                self.logger.warning('Provider evidence download failed: %s', type(exc).__name__)
            await environment.exec(command=(
                "python3 -c 'from pathlib import Path; "
                "Path(\"/tmp/harbor-provider-secret.json\").unlink(missing_ok=True)'"
            ), timeout_sec=10)


class LabCodex(GatewayMixin, Codex):
    pass


class LabClaudeCode(GatewayMixin, ClaudeCode):
    pass
