from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

def _find_workspace_root():
    configured = os.environ.get("BLENDERArena_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    for parent in Path(__file__).resolve().parents:
        if (parent / "tasks").is_dir() and (parent / "shared_evaluators").is_dir():
            return parent
    return Path.cwd().resolve()


WORKSPACE = _find_workspace_root()
DEFAULT_SECRET = (Path.home() / ".config/harbor-secrets/new-provider.json")


def load_credentials(path: Path) -> dict:
    """Read only the selected file. Never consult environment/global auth."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError('credential path must be a regular, non-symlink file')
    if path.resolve().is_relative_to(WORKSPACE):
        raise ValueError('credentials must be stored outside the workspace')
    info = path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError('credential file must be owned by this user, mode 600 or stricter')
    try:
        value = json.loads(path.read_text())
    except (ValueError, UnicodeError):
        raise ValueError('credential file is not valid JSON') from None
    if not isinstance(value, dict):
        raise ValueError('credential file must be a JSON object')
    key = value.get('api_key')
    base = value.get('base_url')
    if not isinstance(key, str) or not key.strip() or key != key.strip() or '\n' in key:
        raise ValueError('missing or invalid api_key')
    if not isinstance(base, str):
        raise ValueError('missing base_url')
    parsed = urlsplit(base)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or
            parsed.password or parsed.query or parsed.fragment):
        raise ValueError('base_url must be an HTTPS URL without embedded credentials/query/fragment')
    return {'base_url': base.rstrip('/'), 'api_key': key}


def candidate_api_bases(base: str) -> list[str]:
    """Keep any gateway prefix; add/remove one final /v1, never /v1/v1."""
    parsed = urlsplit(base.rstrip('/'))
    path = parsed.path.rstrip('/')
    other = path[:-3].rstrip('/') if path.endswith('/v1') else path + '/v1'
    alternate = urlunsplit((parsed.scheme, parsed.netloc, other, '', ''))
    return list(dict.fromkeys([base.rstrip('/'), alternate.rstrip('/')]))


def endpoint_candidates(base: str, suffix: str) -> list[str]:
    return [candidate + '/' + suffix.lstrip('/') for candidate in candidate_api_bases(base)]


def sha(path: Path) -> str:
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path: Path, value: object) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temp.replace(path)


def redact(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, '[REDACTED]')
    return text


def scan_for_secret(root: Path, key: str) -> dict:
    """Fail closed on a secret value, symlink, or credential-like artifact."""
    root = Path(root)
    needle = key.encode()
    hits = []
    checked = 0
    for path in sorted(root.rglob('*')):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            hits.append({'path': rel, 'reason': 'symlink_not_exportable'})
            continue
        if not path.is_file():
            continue
        if path.name in {'auth.json', '.credentials.json', 'new-provider.json'}:
            hits.append({'path': rel, 'reason': 'credential_filename'})
        checked += 1
        tail = b''
        with path.open('rb') as stream:
            while block := stream.read(1024 * 1024):
                value = tail + block
                if needle in value:
                    hits.append({'path': rel, 'reason': 'credential_value'})
                    break
                tail = value[-max(0, len(needle) - 1):] if len(needle) > 1 else b''
    return {'passed': not hits, 'files_checked': checked, 'hits': hits,
            'credential_value_printed': False}
