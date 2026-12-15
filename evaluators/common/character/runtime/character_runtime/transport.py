"""Credential gateway in a trusted container sharing only the network namespace."""
from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import time
from urllib.parse import urlsplit
from provider_lab.common import load_credentials, write_json


@asynccontextmanager
async def gateway(environment, role, logs_dir):
    if role != 'vlm':
        raise ValueError('This transport is reserved for the auxiliary PNG judge')
    manifest = json.loads(Path(os.environ['HARBOR_FORMAL_MANIFEST']).read_text())
    credential = load_credentials(Path(os.environ['HARBOR_FORMAL_CREDENTIAL_FILE']))
    if credential['base_url'] != manifest['upstream_base_url']:
        raise ValueError('Provider changed after the run plan was prepared')
    host = urlsplit(credential['base_url']).hostname
    ips = sorted({v[4][0] for v in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)})
    container = await environment._run_docker_compose_command(['ps', '-q', 'main'])
    container_id = container.stdout.strip()
    if not container_id or not all(c in '0123456789abcdef' for c in container_id):
        raise ValueError('Cannot identify the isolated judge container')
    import secrets
    name = 'character-vlm-gateway-' + secrets.token_hex(7)
    root = Path(__file__).resolve().parents[1]
    evidence = Path(logs_dir) / 'provider'
    evidence.mkdir(parents=True, exist_ok=True)
    command = ['docker', 'run', '--rm', '--pull=never', '--name', name,
        '--network=container:' + container_id, '--cpus=1', '--memory=2g',
        '--cap-drop=ALL', '--security-opt=no-new-privileges', '--read-only',
        '--tmpfs', '/tmp:rw,size=128m', '--user', f'{os.getuid()}:{os.getgid()}',
        '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'LITELLM_LOCAL_MODEL_COST_MAP=true',
        '--mount', f'type=bind,src={root},dst=/bridge,readonly',
        '-e', 'PYTHONPATH=/packages',
        '--mount', f'type=bind,src={Path(__file__).resolve().parents[3] / "provider_lab"},dst=/packages/provider_lab,readonly',
        '--mount', f'type=bind,src={evidence.resolve()},dst=/evidence', '-i',
        manifest['bridge_image_id'], 'python3', '/bridge/character_runtime/gateway_entry.py']
    settings = {**credential, 'role': 'vlm', 'model': os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol'),
        'protocol': 'responses', 'local_token': os.environ['HARBOR_FORMAL_LOCAL_TOKEN'],
        'resolved_host': host, 'resolved_ips': ips}
    write_json(Path(logs_dir) / 'GATEWAY_ISOLATION.json', {
        'gateway_name': name, 'upstream_key_in_judge': False, 'upstream_key_in_solver': False,
        'shares_network_only': True, 'model': settings['model'], 'reasoning_effort': 'high'})
    with (evidence / 'gateway.log').open('ab') as log:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        try:
            process.stdin.write((json.dumps(settings) + '\n').encode())
            process.stdin.close()
            code = "import urllib.request,time\nfor _ in range(90):\n try:\n  urllib.request.urlopen('http://127.0.0.1:8765/health',timeout=1);break\n except Exception:time.sleep(.5)\nelse:raise RuntimeError('judge gateway did not start')"
            ready = await environment.exec(command='/opt/rewardkit/bin/python -c ' + shlex.quote(code), timeout_sec=50)
            if ready.return_code:
                raise RuntimeError('Judge gateway failed to start; inspect retained gateway.log')
            yield settings['local_token']
        finally:
            await asyncio.to_thread(subprocess.run, ['docker', 'stop', '--time', '3', name],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False)
            try:
                await asyncio.to_thread(process.wait, timeout=10)
            except subprocess.TimeoutExpired:
                process.terminate()
