"""Three independent ordinal votes per metric, with blind adjudication."""
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from nc_common import read, sha, write
from nc_protocol import parse_response, valid_citations
from evaluator.score import visual_score


def permanent_provider_error(raw):
    values = []
    try:
        values.append(json.loads(raw))
    except (ValueError, TypeError):
        for line in raw.splitlines():
            if line.startswith('data:'):
                try: values.append(json.loads(line[5:].strip()))
                except ValueError: pass
    def errors(value):
        if not isinstance(value, dict): return
        if value.get('type') in {'error', 'response.failed', 'response.incomplete'}:
            yield value
        if isinstance(value.get('error'), dict): yield value['error']
        if isinstance(value.get('response'), dict): yield from errors(value['response'])
    codes = {'content_policy_violation', 'insufficient_quota', 'credit_balance_exhausted',
             'invalid_image', 'image_parse_error', 'billing_hard_limit_reached'}
    for value in values:
        for error in errors(value):
            raw_error = json.dumps(error).lower()
            if any(code in raw_error for code in codes): return error
    return None

class PermanentProviderError(RuntimeError):
    pass


LOG = Path('/logs/verifier')


def request_vote(packet, metric, images, directory, deadline):
    attempt = 0
    while time.monotonic() < deadline:
        attempt += 1
        dest = directory / ('attempt-' + str(attempt).zfill(4))
        dest.mkdir(parents=True)
        started = time.monotonic()
        receipt = {'model': packet['model'], 'effort': 'high', 'status': 'started'}
        fatal = False
        try:
            req = Request('http://127.0.0.1:8765/v1/responses',
                data=json.dumps(packet).encode(), headers={
                    'Authorization': 'Bearer ' + os.environ['HARBOR_FORMAL_LOCAL_TOKEN'],
                    'Content-Type': 'application/json'}, method='POST')
            chunks = []
            with urlopen(req, timeout=max(1, deadline - time.monotonic())) as response:
                receipt['http_status'] = response.status
                with (dest / 'RESPONSE.sse').open('wb') as stream:
                    while chunk := response.read1(65536):
                        stream.write(chunk)
                        stream.flush()
                        chunks.append(chunk)
            raw = b''.join(chunks).decode(errors='replace')
            blocked = permanent_provider_error(raw)
            if blocked:
                raise PermanentProviderError(json.dumps(blocked))
            obj, meta = parse_response(raw)
            ret_m = str(meta.get('model') or ''); exp_m = str(packet.get('model') or '')
            if not ret_m or (exp_m and not (ret_m == exp_m or ret_m.startswith(exp_m) or exp_m.startswith(ret_m))):
                fatal = True
                raise ValueError('Judge returned another model')
            if obj.get('status') not in {'judged', 'insufficient_evidence'}:
                raise ValueError('Unknown visual rating status')
            if not isinstance(obj.get('observation'), str) or not obj['observation'].strip():
                raise ValueError('Missing concrete visual observation')
            if not isinstance(obj.get('defects'), list) or any(not isinstance(s, str) or not s.strip() for s in obj['defects']):
                raise ValueError('Invalid defect observations')
            if obj['status'] == 'judged' and (type(obj.get('rating')) is not int or obj['rating'] not in range(6)):
                raise ValueError('Invalid ordinal rating')
            result = {'state': 'ok', 'response': obj, 'metadata': meta}
            write(directory / 'PARSED.json', result)
            receipt.update(status='completed', response_id=meta.get('id'), usage=meta.get('usage'))
            return result
        except Exception as exc:
            receipt.update(status='evaluation_error', error_type=type(exc).__name__)
            if isinstance(exc, PermanentProviderError):
                fatal = True
                receipt.update(permanent_provider_error=True, retryable=False)
            if isinstance(exc, HTTPError):
                receipt.update(http_status=exc.code, error_body=exc.read().decode(errors='replace'))
                fatal = exc.code in {400, 401, 403, 404, 422}
            else:
                receipt['error'] = str(exc)
        finally:
            receipt['wall_sec'] = time.monotonic() - started
            write(dest / 'WIRE.json', receipt)
        if fatal:
            break
        time.sleep(min(5, max(0, deadline - time.monotonic())))
    return {'state': 'error', 'reason': receipt.get('error', 'No valid response within verifier wall time'),
            'permanent_provider_error': receipt.get('permanent_provider_error', False)}


def main():
    rows = read('/app/judge/packets.json')
    deadline = time.monotonic() + float(os.environ['VLM_TIME_LIMIT_SEC'])
    observations = {}
    for row in rows:
        metric, images = row['metric'], row['images']
        dest = LOG / 'judge' / metric['id']
        reviews = []
        for slot in range(3):
            result = request_vote(row['packet'], metric, images, dest / ('repeat_' + str(slot)), deadline)
            if result.get('permanent_provider_error'):
                write(LOG / 'VISUAL_OBSERVATIONS.json', observations)
                write(LOG / 'VLM_RESPONSES.json', {'status': 'provider_blocked', 'retryable': False, 'error': result['reason']})
                raise PermanentProviderError(result['reason'])
            if result['state'] != 'ok':
                continue
            obj = result['response']
            review = {'review_id': result['metadata'].get('id') or metric['id'] + '-repeat-' + str(slot),
                'status': obj['status'], 'evidence': metric['evidence'],
                'observation': obj['observation'], 'defects': obj.get('defects', []),
                'actual_view_ids': obj.get('view_ids', [])}
            if obj['status'] == 'judged':
                if valid_citations(obj, metric, images):
                    review['rating'] = obj['rating']
                else:
                    review.update(status='insufficient_evidence',
                        observation=obj['observation'] + ' [required image citations incomplete or invalid]')
            reviews.append(review)
        observation = {'status': 'reviewed', 'evidence': metric['evidence'], 'reviews': reviews}
        if len(reviews) == 3:
            normalized, reason = visual_score(metric, observation)
            if normalized is None and reason == 'independent_adjudication_required':
                result = request_vote(row['adjudication_packet'], metric, images, dest / 'adjudication', deadline)
                if result.get('permanent_provider_error'):
                    write(LOG / 'VISUAL_OBSERVATIONS.json', observations)
                    write(LOG / 'VLM_RESPONSES.json', {'status': 'provider_blocked', 'retryable': False, 'error': result['reason']})
                    raise PermanentProviderError(result['reason'])
                if result['state'] == 'ok' and result['response']['status'] == 'judged' and valid_citations(result['response'], metric, images):
                    observation['adjudication'] = {
                        'rating': result['response']['rating'], 'reviewer': 'independent-context-' + str(result['metadata'].get('model') or os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol')),
                        'reason': result['response']['observation'], 'evidence': metric['evidence'],
                        'record_sha256': sha(dest / 'adjudication/PARSED.json')}
        observations[metric['id']] = observation
        write(LOG / 'VISUAL_OBSERVATIONS.json', observations)
    write(LOG / 'VLM_RESPONSES.json', {'status': 'completed', 'metric_count': len(observations),
        'model': os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol'), 'effort': 'high', 'request_budget': None,
        'one_upstream_request_at_a_time': True})
    # This is a transport receipt only. The authoritative score is produced
    # outside this PNG-only trial by the frozen NC aggregation kernel.
    write(LOG / 'reward.json', {'transport_completed': 1.0})


if __name__ == '__main__':
    main()
