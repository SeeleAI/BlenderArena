"""Recording gateway installed only in the trusted, PNG-only verifier."""
import json
import os
import shlex
import socket
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from mesh_common import sha, write


@asynccontextmanager
async def gateway(environment, logs, image_hashes):
    credential_path = Path(os.environ['HARBOR_FORMAL_CREDENTIAL_FILE'])
    # Reuse the pinned credential validator without importing legacy runtimes.
    from provider_lab import common
    credential = common.load_credentials(credential_path)
    token = os.environ['HARBOR_FORMAL_LOCAL_TOKEN']
    host = urlsplit(credential['base_url']).hostname
    vlm_model = os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol')
    settings = {**credential, 'model': vlm_model, 'role': 'vlm',
                'local_token': token, 'resolved_host': host,
                'resolved_ips': sorted({v[4][0] for v in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)}),
                'expected_image_count': len(image_hashes), 'expected_png_sha256': image_hashes}
    remote = '/tmp/mesh-vlm-runtime-secret.json'
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('w', dir=credential_path.parent,
                                        prefix='.mesh-vlm-', suffix='.json', delete=False) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            json.dump(settings, stream)
        await environment.upload_file(temporary, remote)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
    directory = '/opt/mesh-vlm-gateway'
    installed = await environment.exec(command='mkdir -p ' + directory, timeout_sec=15)
    if installed.return_code:
        raise RuntimeError('Could not install trusted VLM gateway')
    hashes = {}
    share_gateway_file = True
    local_gateway = Path(__file__).parent / 'gateway'
    common_gateway = Path(common.__file__).resolve().parent.parent / 'gateway_runtime'
    for name in ('gateway.py', 'formal_gateway.py', 'common.py'):
        if name == 'common.py':
            source = Path(common.__file__)
        elif name == 'formal_gateway.py' or (share_gateway_file and name == 'gateway.py'):
            source = common_gateway / name
        else:
            source = local_gateway / name
        hashes[name] = sha(source)
        await environment.upload_file(source, directory + '/' + name)
    code = ('import hashlib;from pathlib import Path;p=Path(' + repr(directory) + ');'
            'assert {n:hashlib.sha256((p/n).read_bytes()).hexdigest() for n in ' + repr(list(hashes)) + '}==' + repr(hashes))
    checked = await environment.exec(command='/opt/rewardkit/bin/python -c ' + shlex.quote(code), timeout_sec=20)
    write(Path(logs) / 'GATEWAY_RUNTIME_VALIDATION.json', {
        'passed': checked.return_code == 0, 'sha256': hashes,
        'source_release': 'scene-vlm-v2-derived independent high-effort gateway',
        'runtime_release': 'object-mesh-edit-v1.2', 'before_inference': True})
    if checked.return_code:
        raise RuntimeError('Trusted VLM gateway source mismatch')
    log = '/logs/verifier/provider'
    command = ('mkdir -p ' + log + ' && chmod 600 ' + remote + ' && '
               f'HARBOR_VLM_MODEL={shlex.quote(vlm_model)} PYTHONDONTWRITEBYTECODE=1 '
               'PYTHONPATH=' + directory + ' /opt/rewardkit/bin/python ' + directory + '/gateway.py '
               + remote + ' ' + log + ' > ' + log + '/gateway.log 2>&1 < /dev/null &')
    health = ("import urllib.request,json,time\nfor _ in range(60):\n try:\n"
              "  d=json.load(urllib.request.urlopen('http://127.0.0.1:8765/health',timeout=1));"
              f"assert d['model']=={vlm_model!r} and d['effort']=='high';break\n"
              " except Exception:time.sleep(.5)\nelse:raise RuntimeError('VLM gateway unavailable')")
    try:
        launched = await environment.exec(command=command, timeout_sec=10)
        if launched.return_code:
            raise RuntimeError('Trusted VLM gateway did not launch')
        ready = await environment.exec(command='/opt/rewardkit/bin/python -c ' + shlex.quote(health), timeout_sec=35)
        if ready.return_code:
            raise RuntimeError('Trusted VLM gateway did not become ready')
        yield token
    finally:
        try:
            target = Path(logs) / 'provider'
            if not environment.is_path_mounted(log, target):
                await environment.download_dir(source_dir=log, target_dir=target)
        finally:
            await environment.exec(command='python3 -c ' + shlex.quote(
                'from pathlib import Path;Path(' + repr(remote) + ').unlink(missing_ok=True)'), timeout_sec=10)
