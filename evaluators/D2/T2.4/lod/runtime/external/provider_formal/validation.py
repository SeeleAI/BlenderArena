from __future__ import annotations

import hashlib
import json
from pathlib import Path

from provider_lab.common import sha


def tree(root: Path) -> dict[str, str]:
    result = {}
    for path in sorted(Path(root).rglob('*')):
        if '__pycache__' in path.parts:
            continue
        if path.is_symlink():
            raise ValueError('unapproved input symlink: ' + str(path))
        if path.is_file():
            result[path.relative_to(root).as_posix()] = sha(path)
    return result


def tree_digest(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


# Uploaded before inference as well as run in each finished image. The only
# permitted public symlink is the adapter's output -> /app/output directory.
IMAGE_CHECK = '''import pathlib,hashlib,json,sys
root=pathlib.Path(sys.argv[1]); expected=json.loads(pathlib.Path(sys.argv[2]).read_text())
actual={}
assert root.is_dir()
assert sorted(p.name for p in root.parent.iterdir())==[root.name]
for p in root.rglob('*'):
 if p.is_symlink():
  assert p==root/'output' and p.resolve()==pathlib.Path('/app/output'),str(p)
 elif p.is_file(): actual[p.relative_to(root).as_posix()]=hashlib.sha256(p.read_bytes()).hexdigest()
assert actual==expected,'public file hashes differ'
for p in pathlib.Path('/app').rglob('*'):
 assert p.name.lower() not in {'private','evaluator','metadata','ground_truth.blend','construction_summary.json'},str(p)
for s in ['/tests/fixture','/tests/case.json','/var/run/docker.sock']:
 assert not pathlib.Path(s).exists(),s
print(json.dumps({'passed':True,'public_files':len(actual),'private_visible':False}))
'''
