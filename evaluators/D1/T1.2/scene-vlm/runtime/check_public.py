"""Audit the solver's public input before any model request."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path


def main():
    public = Path.cwd()
    assert str(public) == sys.argv[1], "Unexpected solver work directory"
    assert public.parent == Path('/app/public')
    assert list(public.parent.iterdir()) == [public], "Another case is visible"
    for name in ['/tests', '/solution', '/app/private', '/app/gt', '/app/evaluator',
                 '/app/metadata', '/var/run/docker.sock']:
        assert not Path(name).exists(), 'Private or host path is visible: ' + name
    forbidden = {'private', 'gt', 'ground_truth', 'evaluator', 'evaluators', 'metadata', 'authoring'}
    hashes = {}
    for path in sorted(public.rglob('*')):
        relative = path.relative_to(public)
        if relative.parts[0] == 'output':
            if path == public / 'output' and path.is_symlink():
                assert path.resolve() == Path('/app/output'), 'Unexpected output link'
            continue
        assert not path.is_symlink(), 'Symlink in public input'
        assert not (set(part.lower() for part in relative.parts) & forbidden)
        if path.is_file():
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(block)
            hashes[relative.as_posix()] = digest.hexdigest()
            if path.suffix in {'.md', '.json', '.txt', '.py'}:
                text = path.read_text()
                if path.suffix == '.json':
                    text = json.dumps(json.loads(text), ensure_ascii=False)
                if len(sys.argv) < 3 or sys.argv[2] == 'en':
                    assert not re.search(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]', text)
    version = subprocess.check_output(['blender', '--version'], text=True).splitlines()[0]
    assert version == 'Blender 5.1.2', 'Unexpected Blender runtime'
    print(json.dumps({'public_sha256': hashes, 'public_case_count': 1,
                      'private_visible': False, 'evaluator_visible': False,
                      'metadata_visible': False, 'blender_version': '5.1.2',
                      'language': sys.argv[2] if len(sys.argv) > 2 else 'en'}))


if __name__ == '__main__':
    main()
