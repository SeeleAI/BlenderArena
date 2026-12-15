"""Recover completed votes without repeating inference or changing old records."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from provider_formal import VLM_MODEL
from provider_formal.validation import tree
from provider_lab.common import sha, write_json


def read(path):
    return json.loads(Path(path).read_text())


def original_aggregate(entry, logs, png_trial):
    """Revalidate original profile, exact PNG payload, SSE and all three votes."""
    logs, png_trial = Path(logs), Path(png_trial)
    private = Path(entry['path'])/'tests/fixture/package/gt/profiles'/entry['safe_id']/'profile.json'
    if sha(private) != sha(logs/'PROFILE_PRIVATE.json'):
        raise ValueError('cached private profile differs from frozen case')
    profile = read(private)
    if profile['question_id'] != entry['question_id']:
        raise ValueError('cached question identity differs')
    packet = read(logs/'visual-packet/request.json')
    if (packet.get('model') != VLM_MODEL or packet.get('reasoning',{}).get('effort') != 'high' or
        any(packet.get(k) is not None for k in ['max_tokens','max_output_tokens','max_tool_calls'])):
        raise ValueError('cached request model, effort or budget differs')
    common = Path(entry['path'])/'tests/scoring/common'
    spec = importlib.util.spec_from_file_location('original_response_parser',common/'responses_parser.py')
    parser = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parser)
    repeats = []
    ledger = read(png_trial/'verifier/ATTEMPTS.json')
    files = [logs/'PROFILE_PRIVATE.json',logs/'DETERMINISTIC.json',logs/'EVIDENCE_PRIVATE.json',
             logs/'visual-packet/request.json',png_trial/'verifier/ATTEMPTS.json']
    for row in ledger:
        if row.get('status') != 'completed':continue
        if row.get('vote_slot') != len(repeats):
            raise ValueError('cached independent vote slots differ')
        attempt = row['attempt']
        raw = png_trial/f'verifier/attempt-{attempt:04d}.sse'
        response, metadata = parser.parse_sse(raw.read_text())
        if metadata.get('model') not in [VLM_MODEL,'gpt-6.1-sol'] or row.get('http_status') != 200:
            raise ValueError('cached completed response model or HTTP status differs')
        # Map this runtime attempt to its real gateway request, preserving the
        # original request and usage even if a final log-copy step failed.
        request = png_trial/f'verifier/provider/call-{attempt:04d}-request.json'
        if read(request) != packet:
            raise ValueError('cached transmitted PNG request differs')
        repeats.append(response)
        files.extend([raw,request])
    recorded = read(png_trial/'verifier/VLM_RESPONSES.json')
    if len(repeats) != 3 or recorded.get('status') != 'completed' or recorded.get('repeats') != repeats:
        raise ValueError('three completed independent votes do not match the preserved SSE')
    spec = importlib.util.spec_from_file_location('original_cached_aggregate',common/'aggregate.py')
    aggregate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aggregate)
    result = aggregate.aggregate(profile,read(logs/'DETERMINISTIC.json'),
        {'repeats':repeats,'evidence_manifest':read(logs/'EVIDENCE_PRIVATE.json')})
    if result.get('score') is None or result['status']=='evaluation_error':
        raise ValueError('original aggregate did not produce a valid cached score')
    return result, {'passed':True,'new_model_calls':0,'independent_votes':3,
        'profile_matches_frozen_case':True,'transmitted_png_requests_match':True,
        'votes_reparsed_from_completed_sse':True,'original_aggregate_sha256':sha(common/'aggregate.py'),
        'source_png_trial':str(png_trial),'source_verifier_dir':str(logs),
        'preserved_evidence_sha256':{str(f):sha(f) for f in files}}


def recover_case(manifest,entry,trial_paths):
    previous = manifest.get('reuse_from')
    if not previous:return None
    previous = Path(previous)
    source = previous/'jobs'/('solmax-'+entry['safe_id'].lower())
    if not (source/'result.json').exists():return None
    cfg = read(source/'config.json')
    selection = read(previous/'SELECTION.json')
    old = next(e for e in selection['cases'] if e['path']==cfg['task']['path'])
    if (old['question_id']!=entry['question_id'] or old['source_extracted_sha256']!=entry['source_extracted_sha256']
            or tree(old['path'])!=old['staged_task_sha256']):
        raise ValueError('cached source task binding differs')
    logs = source/'verifier'
    candidates = list((logs/'png_judge/jobs').glob('*/verifier/VLM_RESPONSES.json'))
    if not candidates:return None
    if len(candidates)!=1:raise ValueError('ambiguous cached PNG trial')
    recorded = read(candidates[0])
    if recorded.get('status') != 'completed' or len(recorded.get('repeats',[])) != 3:
        return None
    attempts = read(candidates[0].parent/'ATTEMPTS.json')
    if sum(row.get('status')=='completed' for row in attempts) != 3:
        return None
    if tree(source/'artifacts') != tree(trial_paths.artifacts_dir):
        raise ValueError('replayed output bytes differ from cached evaluated submission')
    result,audit = original_aggregate(entry,logs,candidates[0].parent.parent)
    audit.update(source_trial_dir=str(source),candidate_artifacts_sha256=tree(source/'artifacts'),
                 original_exception=read(source/'result.json').get('exception_info'))
    write_json(trial_paths.verifier_dir/'CACHED_EVALUATION_VALIDATION.json',audit)
    evaluation=read(logs/'evaluation.json')
    evaluation.update(status=result['status'],score=result['score'],errors=[],aggregate=result,
        verifiers=result['criterion_results'],model=VLM_MODEL,reasoning_effort='high',
        original_protocol_preserved=True,recovered_from_completed_votes=True,
        recovery_audit='CACHED_EVALUATION_VALIDATION.json')
    write_json(trial_paths.verifier_dir/'evaluation.json',evaluation)
    write_json(trial_paths.verifier_dir/'reward.json',{'reward':result['score']/100})
    return result
