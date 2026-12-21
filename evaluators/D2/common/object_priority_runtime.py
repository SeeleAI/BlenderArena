"""Process-local Harbor adapters for the selected object benchmark run."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import secrets
import shlex
import socket
import subprocess
import time


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + secrets.token_hex(5) + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + '\n')
    temporary.replace(path)


@asynccontextmanager
async def gateway(environment, role, logs_dir, *, expected_image_count=None):
    """Give the model a local token; keep the upstream key in a sidecar."""
    from provider_lab.common import load_credentials

    root = Path(os.environ['OBJECT_PRIORITY_ROOT'])
    credential = load_credentials(Path(os.environ['HARBOR_FORMAL_CREDENTIAL_FILE']))
    manifest = read(root / 'MANIFEST.json')
    expected_base = manifest['base_url']
    if role == 'vlm':
        expected_base = os.environ.get('HARBOR_EVALUATOR_BASE_URL', expected_base)
    if credential['base_url'] != expected_base:
        raise ValueError('Provider URL differs from the frozen run')
    judge_model = os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol')
    model = os.environ['HARBOR_SOLVER_MODEL'] if role == 'solver' else judge_model
    token = secrets.token_urlsafe(32)
    result = await environment._run_docker_compose_command(['ps', '-q', 'main'])
    container = result.stdout.strip()
    if not container or any(c not in '0123456789abcdef' for c in container):
        raise RuntimeError('Cannot identify the isolated Harbor container')
    host = __import__('urllib.parse', fromlist=['urlsplit']).urlsplit(credential['base_url']).hostname
    ips = sorted({r[4][0] for r in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)})
    logs = Path(logs_dir)
    provider = logs / 'provider'
    provider.mkdir(parents=True, exist_ok=True)
    kind = 'messages' if role == 'solver' and model.startswith('claude-') else ('chat' if role == 'solver' and model in {'deepseek-flash', 'qwen3.8-max'} else 'responses')
    runtime = os.environ['OBJECT_PRIORITY_RUNTIME']
    domain = Path(__file__).resolve().parent
    shared = domain.parents[1] / 'common'
    name = 'object-priority-gateway-' + secrets.token_hex(7)
    command = ['docker', 'run', '--rm', '--pull=never', '--name', name,
        '--network=container:' + container, '--read-only', '--cap-drop=ALL',
        '--security-opt=no-new-privileges', '--cpus=1', '--memory=2g',
        '--tmpfs', '/tmp:rw,size=128m', '--user', f'{os.getuid()}:{os.getgid()}',
        '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'LITELLM_TELEMETRY=false',
        '-e', 'LITELLM_LOCAL_MODEL_COST_MAP=true', '-e', 'TIKTOKEN_CACHE_DIR=/tmp/tiktoken',
        '-e', 'HARBOR_SOLVER_MODEL=' + os.environ.get('HARBOR_SOLVER_MODEL', 'gpt-6.1-sol'),
        '-e', 'HARBOR_VLM_MODEL=' + judge_model,
        '-e', f'PYTHONPATH=/runtime/{runtime}:/runtime/shared:/runtime/external:/packages',
        '--mount', f'type=bind,src={domain / "cli_adapter"},dst=/packages/cli_adapter,readonly',
        '--mount', f'type=bind,src={shared / "provider_lab"},dst=/packages/provider_lab,readonly',
        '--mount', f'type=bind,src={shared / "external/provider_external66"},dst=/packages/provider_external66,readonly',
        '--mount', f'type=bind,src={root / "runtime"},dst=/runtime,readonly',
        '--mount', f'type=bind,src={provider.resolve()},dst=/evidence', '-i',
        manifest['bridge_image_id'], 'python3', '/runtime/shared/object_priority_gateway.py', kind]
    settings = {**credential, 'role': role, 'model': model, 'client': 'codex',
        'local_token': token, 'resolved_host': host, 'resolved_ips': ips,
        'solver_deadline_epoch': time.time() + 7199, 'anthropic_protocol_max_tokens': 128000}
    if expected_image_count is not None:
        settings['expected_image_count'] = expected_image_count
    write(logs / 'GATEWAY_ISOLATION.json', {'passed': True, 'gateway': name, 'role': role,
        'protocol': kind, 'model': model, 'reasoning_effort': ('high' if role == 'vlm' else 'max') if kind == 'responses' else 'provider_default',
        'shares_network_only': True, 'shares_processes': False, 'shares_solver_files': False,
        'upstream_key_in_solver': False, 'upstream_key_in_image': False,
        'upstream_key_in_command': False, 'upstream_key_transport': 'stdin',
        'bridge_image_id': manifest['bridge_image_id']})
    stream = (provider / 'gateway.log').open('ab')
    process = None
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=stream,
            stderr=subprocess.STDOUT, start_new_session=True)
        process.stdin.write((json.dumps(settings) + '\n').encode())
        process.stdin.close()
        health = "import urllib.request,time\nend=time.monotonic()+45\nwhile time.monotonic()<end:\n try:\n  urllib.request.urlopen('http://127.0.0.1:8765/health',timeout=1);break\n except Exception:time.sleep(.3)\nelse:raise RuntimeError('gateway health failed')"
        ready = await environment.exec(command='python3 -c ' + shlex.quote(health), timeout_sec=50)
        if ready.return_code:
            raise RuntimeError('Trusted gateway did not become ready; inspect gateway.log')
        yield token
    finally:
        await asyncio.to_thread(subprocess.run, ['docker', 'stop', '--time', '3', name],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=20)
        if process:
            try:
                await asyncio.to_thread(process.wait, timeout=10)
            except subprocess.TimeoutExpired:
                process.terminate()
        stream.close()


def install():
    """Install adapters only in this new worker, never in an older queue."""
    import runtime_control
    import harbor.environments.factory as factory
    from harbor.models.environment_type import EnvironmentType
    from network_dns import install as install_dns
    install_dns()
    factory._ENVIRONMENT_REGISTRY[EnvironmentType.DOCKER] = factory._EnvEntry(
        'object_priority_runtime', 'PriorityDocker', None)


from runtime_control import PooledDockerEnvironment


class PriorityDocker(PooledDockerEnvironment):
    """Allocate a private subnet, including for nested PNG-only judges."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        import yaml
        paths = []
        for path in self.extra_docker_compose_paths:
            data = yaml.safe_load(Path(path).read_text()) or {}
            default = (data.get('networks') or {}).get('default') or {}
            # Historical overlays only request a shared external network. The
            # pooled overlay provides a private network for this new trial.
            if set(data) == {'networks'} and default.get('external') is True:
                continue
            paths.append(path)
        self.extra_docker_compose_paths = paths


from harbor.agents.installed.codex import Codex


class PriorityCodex(Codex):
    async def install(self, environment):
        checked = await environment.exec(command='codex --version', timeout_sec=30)
        if checked.return_code or checked.stdout.strip() != 'codex-cli 0.166.0':
            raise RuntimeError('Pinned Codex version differs')

    async def run(self, instruction, environment, context):
        from provider_lab.common import write_json
        model = os.environ['HARBOR_SOLVER_MODEL']
        if self._resolved_model_name() != model or self._resolve_auth_json_path() is not None:
            raise ValueError('Solver model or authentication differs from this worker')
        manifest = read(os.environ['HARBOR_FORMAL_MANIFEST'])
        entry = next((e for e in manifest['cases'] if e['name'] == environment.environment_name), None)
        if entry is None:
            raise ValueError('Task is absent from the explicit public-input selection')
        expected = self.logs_dir / 'EXPECTED_PUBLIC.json'
        write_json(expected, entry['public_sha256'])
        await environment.upload_file(expected, '/tmp/object-expected-public.json')
        checked = await environment.exec(command='python3 /opt/cli-public-check.py ' +
            shlex.quote('/app/public/' + entry['case_id']) + ' /tmp/object-expected-public.json', timeout_sec=90)
        write_json(self.logs_dir / 'INPUT_VALIDATION.json', {'passed': checked.return_code == 0,
            'case_id': entry['case_id'], 'before_inference': True, 'public_sha256': entry['public_sha256']})
        if checked.return_code:
            raise RuntimeError('Public hashes or solver isolation differ; no model request sent')
        async with gateway(environment, 'solver', self.logs_dir) as token:
            # Codex receives this local per-case token, never the upstream key.
            os.environ['HARBOR_FORMAL_LOCAL_TOKEN'] = token
            return await super().run(instruction, environment, context)


from harbor.verifier.verifier import Verifier


class AdditionVerifier(Verifier):
    async def verify(self):
        async with gateway(self.environment, 'vlm', self.trial_paths.verifier_dir) as token:
            self.override_env.update(
                HARBOR_PRIORITY_VLM_ISOLATED='1', ASSEMBLY_VLM_ENDPOINT='http://127.0.0.1:8765/v1/responses',
                ASSEMBLY_VLM_API_KEY=token, BLENDERARENA_VLM_API_KEY=token,
                BLENDERARENA_VLM_MODEL=os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol'),
                OPENAI_RESPONSES_ENDPOINT='http://127.0.0.1:8765/v1/responses',
            )
            return await super().verify()


from harbor.agents.nop import NopAgent


class ControlAgent(NopAgent):
    """Replay explicitly prepared controls without a solver model."""
    async def run(self, instruction, environment, context):
        source = Path(os.environ['OBJECT_PRIORITY_CONTROL_DIRECTORY'])
        if not source.is_dir():
            raise ValueError('The explicit control submission directory is missing')
        for path in sorted(source.rglob('*')):
            if path.is_symlink():
                raise ValueError('Control submissions must contain independent files')
            if path.is_file():
                target = '/app/output/' + path.relative_to(source).as_posix()
                await environment.exec(command='mkdir -p ' + shlex.quote(str(Path(target).parent)), timeout_sec=30)
                await environment.upload_file(path, target)


class PooledPriorityDocker(PriorityDocker):
    @staticmethod
    def _without_legacy_network_paths(paths):
        import yaml
        result = []
        for path in paths:
            data = yaml.safe_load(Path(path).read_text()) or {}
            default = (data.get('networks') or {}).get('default') or {}
            if set(data) == {'networks'} and default.get('external') is True:
                continue
            result.append(path)
        return result

    @property
    def _docker_compose_paths(self):
        return self._without_legacy_network_paths(super()._docker_compose_paths)

    def _user_compose_paths(self):
        return self._without_legacy_network_paths(super()._user_compose_paths())


PriorityDocker = PooledPriorityDocker


from object_resume_runtime import admit_nested_environments
PriorityDocker = admit_nested_environments(PriorityDocker)
