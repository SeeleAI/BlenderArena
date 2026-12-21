from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

def _find_workspace_root():
    configured = os.environ.get("BLENDERArena_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    for parent in Path(__file__).resolve().parents:
        if (parent / "tasks").is_dir() and (parent / "evaluators").is_dir():
            return parent
    return Path.cwd().resolve()


WORKSPACE = _find_workspace_root()
HARBOR = WORKSPACE / 'benchmark/harbor'
PYTHON = WORKSPACE / '.venv/bin/python'
SOURCE = HARBOR / 'experiments/passed-and-delivery-20261110'
PREDECESSOR = HARBOR / 'experiments/passed-packages-provider-luna-20261112-v2-en'
DEFAULT_ROOT = HARBOR / 'experiments/passed-external66-provider-astra-luna-20261112-v6-en'
MANUAL_TRANSLATIONS = HARBOR / 'staging/external66-english-manual-20261112'
CREDENTIALS = (Path.home() / ".config/harbor-secrets/new-provider.json")
MODELS = {'astra': 'gpt-6-astra', 'luna': 'gpt-6-luna'}
VLM_MODEL = os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol')
CONCURRENCY = 12
TIMEOUT = 7199
TERMINAL_STATES = {'completed', 'error', 'review', 'held', 'cancelled'}


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=True, indent=2) + '\n')
    temporary.replace(path)


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def tree(root):
    root = Path(root)
    result = {}
    for path in sorted(root.rglob('*')):
        if '__pycache__' in path.parts or path.suffix == '.pyc':
            continue
        if path.is_symlink():
            raise ValueError('Unexpected source symlink: ' + str(path))
        if path.is_file():
            result[path.relative_to(root).as_posix()] = sha(path)
    return result


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def process_is_active(pid, expected_directory):
    if not isinstance(pid, int) or pid < 1:
        return False
    proc = Path('/proc') / str(pid)
    try:
        status = (proc / 'stat').read_text().split(') ', 1)[1].split()[0]
        command = (proc / 'cmdline').read_bytes().replace(b'\0', b' ').decode()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return status != 'Z' and str(expected_directory) in command


def predecessor_complete(directory=PREDECESSOR):
    directory = Path(directory)
    status = read(directory / 'STATUS.json', {})
    rows = status.get('cases', [])
    counts = status.get('counts', {})
    if (not status.get('finished_at') or len(rows) != 57 or
            counts.get('running', 0) or counts.get('pending', 0) or
            any(row.get('state') not in TERMINAL_STATES for row in rows)):
        return False
    if (directory / 'CONTROLLER_ERROR.json').exists():
        return False
    proc = read(directory / 'PROCESS.json', {})
    if not isinstance(proc.get('pid'), int):
        return False
    return not process_is_active(proc.get('pid'), directory)


def clean_environment():
    from audit_limits import is_cap_env_key
    env = dict(os.environ)
    for key in list(env):
        if key.startswith(('CODEX_', 'CLAUDE_', 'OPENAI_', 'ANTHROPIC_', 'HARBOR_')) or key == 'CLAUDECODE' or is_cap_env_key(key):
            env.pop(key, None)
    env.update(PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1',
               LITELLM_LOCAL_MODEL_COST_MAP='true')
    if not env.get('SSL_CERT_FILE'):
        certificates = Path('/etc/ssl/certs/ca-certificates.crt')
        if not certificates.is_file():
            raise ValueError('A verified CA certificate bundle is required')
        env['SSL_CERT_FILE'] = str(certificates)
    return env
