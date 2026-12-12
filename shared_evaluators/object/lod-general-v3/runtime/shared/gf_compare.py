"""Compare the two GF resolvers against identical saved geometry, offline."""
import importlib.util
import json
from pathlib import Path


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    old = load('old_gf_probe', '/tmp/gf-old-probe.py')
    new = load('new_gf_probe', '/tmp/gf-new-probe.py')
    profile = json.loads(Path('/tmp/gf-profile.json').read_text())
    previous = json.loads(Path('/tmp/gf-previous-evaluation.json').read_text())['deterministic']
    manifest_path = Path('/app/output/handoff_manifest.json')
    manifest = json.loads(manifest_path.read_text())
    rows, audit = new.load_geometry(Path('/app/output/model.blend'))
    required = profile['numeric'].get('required_roles', [])
    before, _ = old.resolve_roles(manifest, rows, required)
    after, _ = new.resolve_roles(manifest, rows, required)
    changes = {}
    for role in required:
        a, b = sorted(r['name'] for r in before[role]), sorted(r['name'] for r in after[role])
        if a != b:
            changes[role] = {'before': a, 'after': b}
    original, _ = old.text_measure(profile, rows, manifest_path)
    fixed, _ = new.text_measure(profile, rows, manifest_path)
    original, fixed = json.loads(json.dumps(original)), json.loads(json.dumps(fixed))
    keys = ('metrics', 'weights', 'measurements', 'bounds_m', 'core_conditions', 'special_diagnostics')
    matches = {k: original.get(k) == previous.get(k) for k in keys}
    matches['geometry_audit'] = audit == previous.get('geometry_audit')
    matches['manifest_gates'] = all(v == previous.get('artifact_gates', {}).get(k)
                                    for k, v in original['manifest_gates'].items())
    matches['gated_score'] = (original['score'] if all(original['manifest_gates'].values()) else 0.) == previous['score']
    result = {'question_id': profile['question_id'], 'historical_matches': matches,
              'reproduces_historical': all(matches.values()), 'role_changes': changes,
              'measurement_unchanged': original == fixed, 'original_measurement': original,
              'fixed_measurement': fixed, 'new_model_calls': 0}
    result['unaffected'] = result['reproduces_historical'] and not changes and original == fixed
    Path('/logs/verifier/COMPARISON.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    main()
