#!/usr/bin/env python3
"""Rebind the Character Harbor runtime index after moving the bundle."""
import argparse, json, pathlib
HERE = pathlib.Path(__file__).resolve().parent
BUNDLE = HERE.parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--dataset-root', type=pathlib.Path, default=BUNDLE)
parser.add_argument('--output', type=pathlib.Path, default=HERE / 'INDEX.json')
args = parser.parse_args()
root = args.dataset_root.resolve()
index = json.loads((HERE / 'INDEX.template.json').read_text())
for entry in index['cases']:
    case_key = entry.get('case_key', entry.get('name'))
    entry['path'] = str(root / entry['path'])
args.output.parent.mkdir(parents=True, exist_ok=True)
args.output.write_text(json.dumps(index, ensure_ascii=False, indent=2) + '\n')
print('Wrote {} for {} Character tasks'.format(args.output, len(index["cases"])))
