"""Original three 0..5 votes, with retries limited only by wall clock."""
import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from response_parser import parse_response

LOG = Path('/logs/verifier')


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


def validate(answer, validids):
    if type(answer.get('insufficient_evidence')) is not bool:
        raise ValueError('Missing evidence status')
    rows = answer.get('criteria', [])
    if len(rows) != 3 or {r.get('id') for r in rows} != {'V1', 'V2', 'V3'}:
        raise ValueError('Invalid criterion set')
    for row in rows:
        if type(row.get('rating')) is not int or not 0 <= row['rating'] <= 5:
            raise ValueError('Invalid rating')
        if not row.get('evidence_ids') or not set(row['evidence_ids']) <= validids:
            raise ValueError('Invalid evidence ids')
        if not row.get('observation', '').strip():
            raise ValueError('Missing concrete observation')
        if type(row.get('critical_missing')) is not bool or not isinstance(row.get('defects'), list):
            raise ValueError('Invalid critical/defect fields')


def main():
    packet = json.loads(Path('/app/judge/request.json').read_text())
    rules = json.loads(Path('/app/judge/validation.json').read_text())
    assert packet['model'] == os.environ.get('HARBOR_VLM_MODEL', packet['model']) and packet['reasoning']['effort'] == 'high'
    assert not any(k in packet for k in ['max_tokens', 'max_completion_tokens', 'max_output_tokens', 'max_tool_calls'])
    deadline = time.monotonic() + float(os.environ['VLM_TIME_LIMIT_SEC'])
    votes, ledger = [], []
    attempt = 0
    while len(votes) < 3 and time.monotonic() < deadline:
        attempt += 1
        started = time.monotonic()
        row = {'attempt': attempt, 'vote_slot': len(votes) + 1, 'status': 'started'}
        ledger.append(row)
        write(LOG / 'ATTEMPTS.json', ledger)
        fatal = False
        try:
            request = Request('http://127.0.0.1:8765/v1/responses', data=json.dumps(packet).encode(),
                              headers={'Authorization': 'Bearer ' + os.environ['HARBOR_FORMAL_LOCAL_TOKEN'],
                                       'Content-Type': 'application/json'}, method='POST')
            chunks = []
            with urlopen(request, timeout=max(1, deadline - time.monotonic())) as upstream:
                row['http_status'] = upstream.status
                with (LOG / f'attempt-{attempt:04d}.sse').open('wb') as output:
                    while chunk := upstream.read1(65536):
                        output.write(chunk)
                        output.flush()
                        chunks.append(chunk)
            response, answer = parse_response(b''.join(chunks))
            ret_m = str(response.get('model') or ''); exp_m = str(packet['model'])
            if not ret_m or not (ret_m == exp_m or ret_m.startswith(exp_m) or exp_m.startswith(ret_m)):
                fatal = True
                raise ValueError('Unexpected judge model')
            validate(answer, {v['id'] for v in rules['images']})
            value = {'status': 'judged', 'vote': len(votes) + 1, 'answer': answer,
                     'response_id': response.get('id'), 'response_model': response.get('model'),
                     'usage': response.get('usage'), 'seconds': time.monotonic() - started}
            votes.append(value)
            write(LOG / f'vote-{len(votes)}.json', value)
            row.update(status='completed', response_id=response.get('id'), usage=response.get('usage'))
        except Exception as exc:
            row.update(status='evaluation_error', error_type=type(exc).__name__)
            if isinstance(exc, HTTPError):
                row.update(http_status=exc.code, error_body=exc.read().decode(errors='replace'))
                fatal = exc.code in {400, 401, 403, 404, 422}
            else:
                row['error'] = str(exc)
        row['seconds'] = time.monotonic() - started
        write(LOG / 'ATTEMPTS.json', ledger)
        if fatal:
            break
        if row['status'] != 'completed':
            time.sleep(min(5, max(0, deadline - time.monotonic())))
    write(LOG / 'VLM_RESPONSES.json', {'status': 'completed' if len(votes) == 3 else 'evaluation_unresolved',
          'votes': votes, 'attempts': len(ledger), 'model': packet['model'], 'effort': 'high',
          'votes_sequential': True, 'request_budget': None})
    if len(votes) != 3:
        raise RuntimeError('Three complete original visual votes unavailable')
    write(LOG / 'reward.json', {'transport_completed': 1.0})


if __name__ == '__main__':
    main()
