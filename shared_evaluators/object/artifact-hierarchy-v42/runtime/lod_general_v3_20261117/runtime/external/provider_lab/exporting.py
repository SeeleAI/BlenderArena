"""Export only an idle, checked snapshot; never follow links or pack archives."""
from __future__ import annotations

import fcntl
import io
import json
import os
import stat
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .common import scan_for_secret, write_json


@contextmanager
def experiment_lock(root: Path, *, exclusive: bool, blocking: bool = False):
    root = Path(root)
    fd = os.open(root / '.provider-lab.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) |
                        (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            raise ValueError('experiment is busy; export and runs cannot overlap') from None
        yield
    finally:
        os.close(fd)


def assert_idle(root: Path):
    # This also covers workers started before file locking was introduced,
    # and stopped/crashed workers whose final status has not been reviewed.
    for run in Path(root).glob('RUN-*.json'):
        status = run.with_name('STATUS-' + run.name.removeprefix('RUN-'))
        try:
            value = json.loads(status.read_text())
        except (OSError, ValueError):
            raise ValueError('export blocked: a run has no complete final status') from None
        if value.get('phase') not in {'queue complete', 'queue complete; some errors pending review'}:
            raise ValueError('export blocked: a run is still active or incomplete')


def is_archive(path: Path, data: bytes) -> bool:
    suffixes = {'.zip', '.gz', '.bz2', '.xz', '.zst', '.tar', '.tgz', '.tbz', '.tbz2', '.txz', '.7z', '.rar', '.npz'}
    magic = (b'PK\x03\x04', b'PK\x05\x06', b'\x1f\x8b', b'BZh', b'\xfd7zXZ\x00',
             b'\x28\xb5\x2f\xfd', b'7z\xbc\xaf\x27\x1c', b'Rar!')
    return bool(suffixes.intersection(s.lower() for s in path.suffixes) or
                data.startswith(magic) or data[257:262] == b'ustar')


def export_snapshot(root: Path, key: str) -> Path:
    root = Path(root)
    allowed = ['MODELS.json', 'POLICY.json', 'registry.json', 'IMAGE_SOURCE.json',
               'IMAGE_VALIDATION.json', 'README_EN.md', 'RESULTS_EN.md', 'RESULTS.json',
               'FINAL_SECRET_SCAN.json', 'tasks', 'configs', 'jobs']
    with experiment_lock(root, exclusive=True):
        assert_idle(root)
        out = root / 'export.tar.gz'
        if out.exists():
            raise ValueError('export already exists; preserve it and use a new experiment')
        scan = scan_for_secret(root, key)
        write_json(root / 'EXPORT_SCAN.json', scan)
        if not scan['passed']:
            raise ValueError('export blocked: credential value, auth file or symlink detected; see EXPORT_SCAN.json')
        sources = [root / name for name in allowed if (root / name).exists()]
        sources.extend(sorted(root.glob('STATUS-*.json')))
        sources.extend(sorted(root.glob('REPORT-*.json')))
        sources.extend(sorted(root.glob('REPORT-*.md')))
        paths = []
        for source in sources:
            paths.extend(sorted(source.rglob('*')) if source.is_dir() else [source])
        temporary = None
        try:
            fd, name = tempfile.mkstemp(prefix='.export-', suffix='.tmp', dir=root)
            temporary = Path(name)
            with os.fdopen(fd, 'wb') as stream, tarfile.open(fileobj=stream, mode='w:gz') as archive:
                for path in paths:
                    info = path.lstat()
                    if stat.S_ISDIR(info.st_mode):
                        continue
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError('export blocked: non-regular file in whitelist')
                    read_fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                    with os.fdopen(read_fd, 'rb') as source:
                        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                            raise ValueError('export blocked: file changed type during snapshot')
                        data = source.read()
                    # Check the exact bytes written into the archive again.
                    if key.encode() in data:
                        raise ValueError('export blocked: credential value in snapshot')
                    if is_archive(path, data):
                        raise ValueError('export blocked: unchecked nested archive in whitelist')
                    member = tarfile.TarInfo(path.relative_to(root).as_posix())
                    member.size = len(data)
                    member.mode = 0o755 if info.st_mode & 0o111 else 0o644
                    archive.addfile(member, io.BytesIO(data))
            temporary.rename(out)
            temporary = None
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
        return out
