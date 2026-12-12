"""Validate only the evidence constraints already disclosed to the VLM."""
from __future__ import annotations


def validate_vote(rules, answer):
    if not isinstance(answer, dict) or set(answer) != {'criteria'}:
        raise ValueError('invalid response root')
    rows = answer['criteria']
    specs = {s['criterion_id']: s for s in rules['criteria']}
    if not isinstance(rows, list) or len(rows) != len(specs):
        raise ValueError('criterion count differs')
    ids = [r.get('criterion_id') for r in rows if isinstance(r, dict)]
    if len(ids) != len(rows) or len(set(ids)) != len(ids) or set(ids) != set(specs):
        raise ValueError('criterion IDs differ or repeat')
    images = {im['id']: im for im in rules['images']}
    for row in rows:
        if set(row) != {'criterion_id', 'rating', 'evidence_views', 'observation'}:
            raise ValueError('criterion fields differ')
        if type(row['rating']) is not int or row['rating'] not in range(5):
            raise ValueError('rating must be an integer from zero through four')
        if not isinstance(row['observation'], str) or not row['observation'].strip():
            raise ValueError('visible observation is required')
        views = row['evidence_views']
        if (not isinstance(views, list) or not views or not all(isinstance(v, str) for v in views) or
                len(set(views)) != len(views) or not set(views) <= set(images)):
            raise ValueError('image evidence IDs differ')
        spec = specs[row['criterion_id']]
        if 'evidence_views' in spec:
            if not set(views) <= set(spec['evidence_views']):
                raise ValueError('criterion evidence scope differs')
        else:
            cited = [images[v] for v in views]
            candidate = [im for im in cited if im.get('owner') == 'candidate']
            if not candidate or not any(im.get('owner') == 'reference' and im.get('channel') == 'reference' for im in cited):
                raise ValueError('public reference and candidate evidence required')
            for channel in spec.get('required_channels', []):
                if not any(im.get('channel') == channel for im in candidate):
                    raise ValueError('candidate channel missing')
            for variant in spec.get('required_variants', []):
                if not any(im.get('variant') == variant for im in candidate):
                    raise ValueError('candidate variant missing')
            for channel in spec.get('required_channels', []):
                for variant in spec.get('required_variants', []):
                    if not any(im.get('channel') == channel and im.get('variant') == variant for im in candidate):
                        raise ValueError('channel and variant must occur together')
        if any(v.startswith('before_') for v in spec.get('evidence_views', [])):
            before = {v.removeprefix('before_') for v in views if v.startswith('before_')}
            after = {v.removeprefix('candidate_') for v in views if v.startswith('candidate_')}
            if not before.intersection(after):
                raise ValueError('matched before/candidate view required')
