"""Validate immutable, submission-bound historical high visual observations."""
from pathlib import Path

from nc_common import read, sha
from nc_protocol import visual_score


def cached_visual_reviews(directory, public, profile):
    directory, public = Path(directory), Path(public)
    path = directory / 'VISUAL_REVIEW_CACHE.json'
    if not path.exists():
        return {}, None
    cache = read(path)
    source = read(directory / 'CACHE_SOURCE.json')
    if (not cache.get('model') or cache.get('effort') != 'high'
            or cache['source_submission_sha256'] != read(directory / 'SUBMISSION_HASHES.json')
            or cache['source_trial_id'] != source['source_trial_id']
            or cache['rubric_sha256'] != sha(public / 'rubric.json')
            or cache['contract_sha256'] != sha(public / 'contract.json')
            or cache['original_evidence_manifest_sha256'] != source['original_evaluation_manifest_sha256']):
        raise ValueError('Historical high review cache binding mismatch')
    image_ids = {r['id'] for r in read(directory / 'EVIDENCE_IMAGES.json')['images']}
    metrics = {m['id']: m for m in profile['metrics'] if m['kind'] == 'visual'}
    if not set(cache['metrics']) <= set(metrics):
        raise ValueError('Unknown historical cached visual metric')
    for key, observation in cache['metrics'].items():
        metric = metrics[key]
        value, _ = visual_score(metric, observation)
        if value is None:
            raise ValueError('Historical cached visual metric is unresolved')
        records = cache['provenance'][key]
        by_id = {}
        for record in records:
            paths = {}
            for kind in ('wire', 'parsed'):
                relative = Path(record['cached_' + kind])
                if relative.is_absolute() or '..' in relative.parts:
                    raise ValueError('Unsafe cached review receipt path')
                saved = directory / relative
                if sha(saved) != record[kind + '_sha256']:
                    raise ValueError('Historical review receipt hash mismatch')
                paths[kind] = read(saved)
            wire, parsed = paths['wire'], paths['parsed']
            if not (wire.get('model') == cache.get('model')
                    and wire.get('effort') == 'high'
                    and wire.get('status') == 'completed'
                    and wire.get('http_status') == 200
                    and wire.get('response_id') == record['response_id']
                    and parsed.get('state') == 'ok'
                    and parsed.get('metadata', {}).get('id') == record['response_id']):
                raise ValueError('Historical review is not a completed high response')
            response = parsed['response']
            views = response.get('view_ids', [])
            if (not views or not set(views) <= image_ids
                    or not all(any(v.startswith(g + '/') for v in views)
                               for g in metric['evidence'])):
                raise ValueError('Historical review cites unavailable evidence')
            by_id[record['response_id']] = (record, response)
        for review in observation['reviews']:
            if review['review_id'] not in by_id:
                raise ValueError('Historical review response provenance missing')
            _, response = by_id[review['review_id']]
            if (any(response.get(k) != review.get(k) for k in
                    ('status', 'rating', 'observation', 'defects'))
                    or response['view_ids'] != review.get('actual_view_ids')):
                raise ValueError('Historical review differs from its original response')
        adjudication = observation.get('adjudication')
        if adjudication is not None:
            matches = [(r, response) for r, response in by_id.values()
                       if r['parsed_sha256'] == adjudication['record_sha256']]
            if (len(matches) != 1 or matches[0][1].get('status') != 'judged'
                    or matches[0][1].get('rating') != adjudication['rating']
                    or matches[0][1].get('observation') != adjudication['reason']):
                raise ValueError('Historical adjudication differs from its original response')
    receipt = {k: cache[k] for k in ('source_trial_id', 'model', 'effort',
               'rubric_sha256', 'contract_sha256', 'original_evidence_manifest_sha256',
               'provenance')}
    receipt.update(reused_metrics=sorted(cache['metrics']),
                   reused_metric_count=len(cache['metrics']),
                   historical_records_modified=False,
                   numerical_observations_reused=False)
    return cache['metrics'], receipt
