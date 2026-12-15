"""Native Codex with public-input audit and a per-case recording gateway."""
from __future__ import annotations

import json
import hashlib
import os
import shlex
import socket
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from harbor.agents.installed.codex import Codex
from provider_lab import common as provider_common
from provider_lab.common import load_credentials, write_json

RUNTIME = '/opt/scene41-provider'
SHARED_RUNTIME = '/opt/harbor-provider'
# The solver image does not provide the gateway's pinned async HTTP stack.
# Keep the dependency bundle in the read-only successor runtime and expose it
# alongside the uploaded gateway modules without changing the solver image.
RUNTIME_SITE = f'{RUNTIME}/site'
REMOTE_SECRET = '/tmp/scene41-provider-runtime-secret.json'
SHARED_GATEWAY_FILES = {
    name: (Path(__file__).resolve().parent / 'gateway' / name
           if name != 'common.py' else Path(provider_common.__file__))
    for name in ('gateway.py', 'formal_gateway.py', 'common.py')
}


def file_sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


@asynccontextmanager
async def gateway(environment, logs_dir, model, *, role='solver', expected_image_count=None,
                  expected_png_sha256=None):
    if role != 'vlm':
        raise ValueError('This release is exclusively for isolated post-submission VLM evaluation')
    credential_path = Path(os.environ['HARBOR_FORMAL_CREDENTIAL_FILE'])
    credential = load_credentials(credential_path)
    local_token = os.environ['HARBOR_FORMAL_LOCAL_TOKEN']
    expected_model = model if role == 'solver' else os.environ['HARBOR_VLM_MODEL']
    settings = {**credential, 'model': expected_model, 'role': role,
                'local_token': local_token}
    host = urlsplit(credential['base_url']).hostname
    settings['resolved_host'] = host
    settings['resolved_ips'] = sorted({row[4][0] for row in socket.getaddrinfo(
        host, 443, socket.AF_INET, socket.SOCK_STREAM)})
    if expected_image_count is not None:
        settings['expected_image_count'] = expected_image_count
    if expected_png_sha256 is not None:
        settings['expected_png_sha256'] = expected_png_sha256
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('w', dir=credential_path.parent,
                                        prefix='.scene41-runtime-', suffix='.json', delete=False) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            json.dump(settings, stream)
        await environment.upload_file(temporary, REMOTE_SECRET)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
    installed = await environment.exec(
        command=f'mkdir -p {SHARED_RUNTIME}', timeout_sec=15)
    if installed.return_code:
        raise RuntimeError('Could not create the shared gateway directory')
    runtime_hashes = {}
    for name, source in SHARED_GATEWAY_FILES.items():
        if not source.is_file():
            raise RuntimeError(f'Missing shared gateway source: {source}')
        await environment.upload_file(source, f'{SHARED_RUNTIME}/{name}')
        runtime_hashes[name] = file_sha256(source)
    verify_runtime = (
        "import hashlib;from pathlib import Path;p=Path(" + repr(SHARED_RUNTIME) + ");"
        "actual={n:hashlib.sha256((p/n).read_bytes()).hexdigest() for n in "
        + repr(list(runtime_hashes)) + '};assert actual==' + repr(runtime_hashes)
    )
    audited = await environment.exec(
        command='python3 -c ' + shlex.quote(verify_runtime), timeout_sec=15)
    write_json(Path(logs_dir) / 'GATEWAY_RUNTIME_VALIDATION.json', {
        'passed': audited.return_code == 0,
        'sha256': runtime_hashes,
        'sources': {name: str(path) for name, path in SHARED_GATEWAY_FILES.items()},
        'before_inference': True,
        'gateway': 'scene-vlm-v2',
    })
    if audited.return_code:
        raise RuntimeError('Shared gateway source hash mismatch')
    log = '/logs/agent/provider' if role == 'solver' else '/logs/verifier/provider'
    health = (
        "import json,urllib.request,time\n"
        "for _ in range(60):\n"
        " try:\n"
        "  d=json.load(urllib.request.urlopen('http://127.0.0.1:8765/health',timeout=1))\n"
        "  assert d['model']==" + repr(expected_model) + " and d['effort']=='max';break\n"
        " except Exception:time.sleep(.5)\n"
        "else:raise RuntimeError('gateway not ready')"
    )
    try:
        command = (
            f'mkdir -p {log} && chmod 600 {REMOTE_SECRET} && '
            f'HARBOR_SOLVER_MODEL={shlex.quote(os.environ.get("HARBOR_SOLVER_MODEL", model))} '
            f'HARBOR_VLM_MODEL={shlex.quote(os.environ.get("HARBOR_VLM_MODEL", "gpt-6.1-sol"))} '
            f'PYTHONPATH={SHARED_RUNTIME}:{RUNTIME_SITE} '
            f'python3 {SHARED_RUNTIME}/gateway.py '
            f'{REMOTE_SECRET} {log} > {log}/gateway.log 2>&1 < /dev/null &')
        launched = await environment.exec(
            command=command,
            env={'SSL_CERT_FILE': '/etc/ssl/certs/ca-certificates.crt',
                 'PYTHONDONTWRITEBYTECODE': '1'}, timeout_sec=10)
        if launched.return_code:
            raise RuntimeError('Shared provider gateway failed to launch')
        ready = await environment.exec(command='python3 -c ' + shlex.quote(health), timeout_sec=35)
        if ready.return_code:
            raise RuntimeError('Shared provider gateway did not become ready')
        yield
    finally:
        try:
            target = Path(logs_dir) / 'provider'
            if not environment.is_path_mounted(log, target):
                await environment.download_dir(source_dir=log, target_dir=target)
        finally:
            await environment.exec(command=(
                'python3 -c ' + shlex.quote(
                    'from pathlib import Path; Path(' + repr(REMOTE_SECRET) + ').unlink(missing_ok=True)')),
                timeout_sec=10)


class SceneCodex(Codex):
    async def install(self, environment):
        result = await environment.exec(command='codex --version', timeout_sec=30)
        if result.return_code or result.stdout.strip() != 'codex-cli 0.166.0':
            raise RuntimeError('Expected pinned native Codex 0.166.0')

    async def run(self, instruction, environment, context):
        model = os.environ['SCENE41_MODEL']
        if self._resolved_model_name() != model or self._resolve_auth_json_path() is not None:
            raise ValueError('Model or authentication violates the explicit run policy')
        manifest = json.loads(Path(os.environ['SCENE41_MANIFEST']).read_text())
        entry = next((item for item in manifest['cases']
                      if item['name'] == environment.environment_name), None)
        if entry is None:
            raise ValueError('Case is absent from the frozen input manifest')
        check = await environment.exec(command=(
            f'python3 {RUNTIME}/check_public.py ' + shlex.quote(entry['workdir']) +
            ' ' + shlex.quote(entry.get('language', 'as_released'))), timeout_sec=90)
        audit = json.loads(check.stdout) if check.return_code == 0 else {}
        passed = check.return_code == 0 and audit.get('public_sha256') == entry['public_sha256']
        write_json(self.logs_dir / 'INPUT_VALIDATION.json', {
            'passed': passed, 'before_inference': True, 'case_id': entry['case_id'],
            'audit': audit, 'expected_public_sha256': entry['public_sha256']})
        if not passed:
            raise RuntimeError('Public hash, language, Blender version, or isolation audit failed')
        async with gateway(environment, self.logs_dir, model):
            await super().run(instruction, environment, context)
