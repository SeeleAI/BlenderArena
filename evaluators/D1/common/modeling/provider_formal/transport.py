from __future__ import annotations

import json
import os
import shlex
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from provider_lab import common as provider_common
from provider_lab.common import load_credentials
from provider_formal import MODEL, VLM_MODEL


@asynccontextmanager
async def gateway(environment, role, logs_dir, *, expected_image_count=None):
    path = os.environ.get('HARBOR_FORMAL_CREDENTIAL_FILE')
    if not path:
        raise ValueError('explicit external credential file required; no global auth fallback')
    credential = load_credentials(Path(path))
    local_token = os.environ['HARBOR_FORMAL_LOCAL_TOKEN']
    expected_model = MODEL if role == 'solver' else VLM_MODEL
    settings = {**credential, 'model': expected_model, 'role': role, 'local_token': local_token}
    if expected_image_count is not None:
        if type(expected_image_count) is not int or expected_image_count < 1:
            raise ValueError('expected image count must be a positive integer')
        settings['expected_image_count'] = expected_image_count
    from provider_lab.common import sha, write_json
    root = Path(__file__).resolve().parents[1]
    directory = '/opt/harbor-vlm-high'
    installed = await environment.exec(command='mkdir -p ' + directory, timeout_sec=15)
    if installed.return_code:
        raise RuntimeError('Cannot install the sealed high-effort gateway')
    external = root / 'provider_external66/gateway.py'
    sources = {'gateway.py': external if external.is_file() else root / 'provider_formal/gateway.py',
               'formal_gateway.py': root / 'provider_formal/gateway.py',
               'common.py': Path(provider_common.__file__)}
    hashes = {name: sha(source) for name, source in sources.items()}
    for name, source in sources.items():
        await environment.upload_file(source, directory + '/' + name)
    code = ('from pathlib import Path;import hashlib;p=Path(' + repr(directory) + ');'
            'assert {n:hashlib.sha256((p/n).read_bytes()).hexdigest() for n in ' + repr(list(hashes)) + '}==' + repr(hashes))
    checked = await environment.exec(command='/opt/rewardkit/bin/python -c ' + shlex.quote(code), timeout_sec=30)
    write_json(Path(logs_dir) / 'VLM_HIGH_RUNTIME_VALIDATION.json', {
        'passed': checked.return_code == 0, 'sha256': hashes,
        'model': expected_model, 'reasoning_effort': 'high',
        'trusted_verifier_only': True, 'before_inference': True})
    if checked.return_code:
        raise RuntimeError('High-effort VLM gateway source mismatch')

    import socket
    from urllib.parse import urlsplit
    host = urlsplit(credential['base_url']).hostname
    settings.update(resolved_host=host, resolved_ips=sorted({v[4][0] for v in socket.getaddrinfo(host,443,socket.AF_INET,socket.SOCK_STREAM)}))
    remote = '/tmp/harbor-formal-provider-secret.json'
    log = '/logs/agent/provider' if role == 'solver' else '/logs/verifier/provider'
    python = 'python3' if role == 'solver' else '/opt/rewardkit/bin/python'
    runtime_file = None
    try:
        with tempfile.NamedTemporaryFile('w', dir=Path(path).parent,
                prefix='.formal-runtime-', suffix='.json', delete=False) as stream:
            runtime_file = Path(stream.name)
            os.chmod(runtime_file, 0o600)
            json.dump(settings, stream)
        await environment.upload_file(runtime_file, remote)
    finally:
        if runtime_file:
            runtime_file.unlink(missing_ok=True)
    health_code = "import urllib.request,time\nfor _ in range(60):\n try:\n  urllib.request.urlopen('http://127.0.0.1:8765/health',timeout=1);break\n except Exception:time.sleep(.5)\nelse:raise RuntimeError('gateway not ready')"
    try:
        await environment.exec(command=(f'mkdir -p {log} && chmod 600 {remote} && '
            f'HARBOR_SOLVER_MODEL={shlex.quote(MODEL)} HARBOR_VLM_MODEL={shlex.quote(VLM_MODEL)} '
            f'PYTHONPATH={directory} {python} {directory}/gateway.py {remote} {log} '
            f'> {log}/gateway.log 2>&1 < /dev/null &'), timeout_sec=10)
        ready = await environment.exec(command=python + ' -c ' + shlex.quote(health_code), timeout_sec=35)
        if ready.return_code:
            raise RuntimeError('fixed-provider gateway failed to start')
        yield local_token
    finally:
        try:
            target = Path(logs_dir) / 'provider'
            # With Harbor auto mounting the files already exist at target.
            # A docker cp onto that same mount both duplicates work and tries
            # to unlink root-owned files from an unprivileged host process.
            if not environment.is_path_mounted(log, target):
                await environment.download_dir(source_dir=log, target_dir=target)
        finally:
            await environment.exec(command="python3 -c 'from pathlib import Path; Path(\"" + remote + "\").unlink(missing_ok=True)'", timeout_sec=10)
