#!/usr/bin/env python3
"""Three original independent 0..4 votes, sequential and time-bounded."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import responses_parser
from visible_validation import validate_vote

LOG = Path('/logs/verifier')
VLM_MODEL = os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol')


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def main():
    LOG.mkdir(parents=True, exist_ok=True)
    packet = json.loads(Path('/app/judge/request.json').read_text())
    rules = json.loads(Path('/app/judge/validation.json').read_text())
    if packet.get('model') != VLM_MODEL or packet.get('reasoning', {}).get('effort') != 'high':
        raise ValueError('model/effort mismatch')
    if 'max_output_tokens' in packet:
        raise ValueError('extra output-token budget forbidden')
    deadline = time.monotonic() + float(os.environ['VLM_TIME_LIMIT_SEC'])
    responses, ledger = [], []
    attempt = 0
    while len(responses) < 3 and time.monotonic() < deadline:
        attempt += 1
        started = time.monotonic()
        row = {'attempt': attempt, 'vote_slot': len(responses), 'status': 'started'}
        ledger.append(row)
        write(LOG / 'ATTEMPTS.json', ledger)
        fatal = False
        try:
            req = Request('http://127.0.0.1:8765/v1/responses', data=json.dumps(packet).encode(),
                headers={'Authorization': 'Bearer ' + os.environ['HARBOR_FORMAL_LOCAL_TOKEN'],
                         'Content-Type': 'application/json'}, method='POST')
            with urlopen(req, timeout=max(1, deadline - time.monotonic())) as upstream:
                row['http_status'] = upstream.status
                chunks = []
                with (LOG / f'attempt-{attempt:04d}.sse').open('wb') as output:
                    while chunk := upstream.read1(65536):
                        output.write(chunk)
                        output.flush()
                        chunks.append(chunk)
            answer, metadata = responses_parser.parse_sse(b''.join(chunks).decode())
            row['response_metadata'] = metadata
            # This gateway accepts the  routing alias and reports the
            # canonical model name in Responses. Both identify the same Sol
            # request; preserve the actual returned value in the evidence.
            ret_m = str(metadata.get('model') or ''); exp_m = str(packet['model'])
            if not ret_m or not (ret_m == exp_m or ret_m.startswith(exp_m) or exp_m.startswith(ret_m)):
                fatal = True
                raise ValueError('provider_response_model_mismatch')
            validate_vote(rules, answer)
            responses.append(answer)
            row['status'] = 'completed'
            write(LOG / f'vote-{len(responses):02d}.json', {'response': answer, 'metadata': metadata})
        except Exception as exc:
            row.update(status='evaluation_error', error_type=type(exc).__name__)
            if isinstance(exc, HTTPError):
                row['http_status'] = exc.code
                row['error_body'] = exc.read().decode(errors='replace')
                fatal = exc.code in (400, 401, 403, 404, 422)
            elif isinstance(exc, (ValueError, responses_parser.JudgeError)):
                row['error'] = str(exc)
        row['wall_sec'] = time.monotonic() - started
        write(LOG / 'ATTEMPTS.json', ledger)
        if fatal:
            break
        if row['status'] != 'completed':
            time.sleep(min(5, max(0, deadline - time.monotonic())))
    result = {'status': 'completed' if len(responses) == 3 else 'evaluation_error',
        'repeats': responses, 'valid_votes': len(responses), 'attempts': len(ledger),
        'model': packet['model'], 'reasoning_effort': 'high', 'votes_sequential': True}
    write(LOG / 'VLM_RESPONSES.json', result)
    if len(responses) != 3:
        raise RuntimeError('three valid author votes unavailable; preserved as unknown, not zero')
    # This is a transport success marker, never a task score. The original
    # aggregator runs later in the trusted host with the private frozen profile.
    write(LOG / 'reward.json', {'transport_completed': 1.0})


if __name__ == '__main__':
    main()
