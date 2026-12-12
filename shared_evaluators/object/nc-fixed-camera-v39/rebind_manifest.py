#!/usr/bin/env python3
"""Rebind the released NC v39 Harbor evaluator manifest after moving the bundle."""
import argparse, hashlib, json, pathlib
HERE = pathlib.Path(__file__).resolve().parent
BUNDLE = HERE.parents[2]
def task_tree(root):
    result = {}
    for path in sorted(root.rglob('*')):
        if '__pycache__' in path.parts or path.suffix == '.pyc':
            continue
        if path.is_symlink():
            raise ValueError(f'Symlink in NC task package: {path}')
        if path.is_file():
            h = hashlib.sha256(path.read_bytes()).hexdigest()
            result[path.relative_to(root).as_posix()] = h
    return result
parser = argparse.ArgumentParser()
parser.add_argument('--dataset-root', type=pathlib.Path, default=BUNDLE)
parser.add_argument('--output', type=pathlib.Path)
args = parser.parse_args()
root = args.dataset_root.resolve()
manifest = json.loads((HERE / 'MANIFEST.template.json').read_text())
for entry in manifest['cases']:
    task = root / entry['path']
    if task_tree(task) != entry['staged_task_sha256']:
        raise SystemExit(f"Frozen task hash mismatch: {entry['name']}")
    entry['path'] = str(task)
out = args.output or (HERE / 'MANIFEST.json')
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
nested = HERE / 'runtime/nc_v0_4/MANIFEST.json'
nested.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
print('Wrote {} for {} NC tasks'.format(out, len(manifest["cases"])))
