from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
from urllib.parse import urlsplit
import uuid

HARBOR = Path(__file__).resolve().parents[1]
WORKSPACE = HARBOR.parents[1]
PYTHON = WORKSPACE / ".venv/bin/python"
POLICY = HARBOR / "configs/host-runtime.json"
SECRET = (Path.home() / ".config/harbor-secrets/new-provider.json")
RELEASE = HARBOR / "runtime_releases/unified-v1"
GEMINI_RELEASE = HARBOR / "runtime_releases/unified-v2"
CLAUDE_RELEASE = HARBOR / "runtime_releases/unified-v3"
HIGH_RELEASE = HARBOR / "runtime_releases/unified-v4"
TERMINAL = {"completed", "error", "needs_review"}


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def tree(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Not a regular directory: " + str(root))
    result = {}
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.is_symlink():
            raise ValueError("Unexpected symlink: " + str(path))
        if path.is_file():
            result[path.relative_to(root).as_posix()] = sha(path)
    return result


def source_hashes():
    paths = [HARBOR / "harborctl", HARBOR / "runtime_control.py", HARBOR / "network_dns.py"]
    paths += sorted((HARBOR / "runner").glob("*.py"))
    return {str(p): sha(p) for p in paths}


def credentials(path):
    """Keep the upstream key on the trusted host; never return it to the CLI."""
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.resolve().is_relative_to(WORKSPACE):
        raise ValueError("Credentials must be a regular file outside the workspace")
    info = path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("Credential file must belong to this user with mode 600 or stricter")
    try:
        data = read(path)
        key, base = data["api_key"], data["base_url"]
    except (ValueError, KeyError, TypeError):
        raise ValueError("Invalid credential file") from None
    if not isinstance(key, str) or not key.strip() or key != key.strip() or "\n" in key:
        raise ValueError("Invalid provider key")
    parsed = urlsplit(base) if isinstance(base, str) else None
    if not parsed or parsed.scheme != "https" or not parsed.hostname or any(
        [parsed.username, parsed.password, parsed.query, parsed.fragment]
    ):
        raise ValueError("Provider URL must be HTTPS without embedded credentials, query or fragment")
    return {"api_key": key, "base_url": base.rstrip("/")}


def process_identity(pid):
    try:
        values = Path(f"/proc/{int(pid)}/stat").read_text().split(") ", 1)[1].split()
        return None if values[0] == "Z" else values[19]
    except (OSError, ValueError, IndexError, TypeError):
        return None


def alive(record):
    identity = record.get("process_start")
    return identity is not None and process_identity(record.get("pid")) == identity


def run_path(value):
    value = Path(value)
    if value.is_dir():
        return value.resolve()
    root = HARBOR / "runs" / value
    if not root.is_dir():
        raise ValueError("Unknown run: " + str(value))
    return root.resolve()
