"""One completed Responses call; invoked only inside a PNG-only verifier."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

LOG = Path('/logs/verifier')


def write(name, value):
    (LOG / name).write_text(json.dumps(value, ensure_ascii=True, indent=2) + '\n')


def main():
    LOG.mkdir(parents=True, exist_ok=True)
    packet = json.loads(Path('/app/request.json').read_text())
    body = packet['body']
    expected_vlm = os.environ.get('HARBOR_VLM_MODEL', body.get('model'))
    if (not body.get('model') or body.get('model') != expected_vlm or body.get('reasoning', {}).get('effort') != 'high' or
            any(body.get(key) is not None for key in ['max_tokens', 'max_output_tokens', 'max_tool_calls'])):
        raise RuntimeError('VLM model, effort, or budget contract mismatch')
    deadline = time.monotonic() + float(os.environ['VLM_TIME_LIMIT_SEC'])
    attempt = 0
    while time.monotonic() < deadline:
        attempt += 1
        row = {'attempt': attempt, 'started_at_unix': time.time()}
        response = None
        try:
            request = urllib.request.Request('http://127.0.0.1:8765/v1/responses',
                data=json.dumps(body).encode(), method='POST', headers={
                    'Authorization': 'Bearer ' + os.environ['HARBOR_FORMAL_LOCAL_TOKEN'],
                    'Content-Type': 'application/json'})
            with urllib.request.urlopen(request, timeout=max(1, deadline - time.monotonic())) as stream:
                row['http_status'] = stream.status
                with (LOG / f'attempt-{attempt:04d}.sse').open('wb', buffering=0) as raw:
                    for line in stream:
                        raw.write(line)
                        if not line.startswith(b'data: '):
                            continue
                        value = line[6:].strip()
                        if value == b'[DONE]':
                            break
                        event = json.loads(value)
                        if event.get('type') == 'response.completed':
                            response = event['response']
                        if event.get('type') in ['response.failed', 'response.incomplete', 'error']:
                            raise RuntimeError('Upstream did not complete: ' + event['type'])
            if (not response or response.get('status') != 'completed' or not response.get('id') or
                    not (str(response.get('model') or '').startswith(str(body.get('model'))) or str(body.get('model')).startswith(str(response.get('model') or '')))):
                raise RuntimeError('Missing completion or unexpected judge response model')
            text = ''.join(part.get('text', '') for item in response.get('output', [])
                           if item.get('type') == 'message' for part in item.get('content', [])
                           if part.get('type') == 'output_text')
            reply = json.loads(text)
            if packet['mode'] == 'semantic':
                rows = reply.get('criteria', [])
                expected = set(packet['expected_ids'])
                if len(rows) != len(expected) or {r.get('id') for r in rows} != expected:
                    raise ValueError('Incomplete or duplicate binary criteria')
                if any(type(r.get('value')) is not int or r['value'] not in [0, 1] for r in rows):
                    raise ValueError('A visual criterion was not binary')
            else:
                rows = reply.get('checks', [])
                expected = set(packet['expected_ids'])
                if len(rows) != len(expected) or {r.get('id') for r in rows} != expected:
                    raise ValueError('Incomplete or duplicate local visual check IDs')
                if any(r.get('status') not in ['pass', 'fail', 'unknown'] for r in rows):
                    raise ValueError('Invalid original local visual status')
            write('provider_response.json', response)
            write('reply.json', reply)
            write('PROVENANCE.json', {'requested_model': body['model'], 'response_model': response['model'],
                  'provider_response_id': response['id'], 'usage': response.get('usage'),
                  'reasoning_effort': 'high', 'attempt': attempt, 'image_count': packet['image_count'],
                  'wall_sec': time.monotonic() - (deadline - float(os.environ['VLM_TIME_LIMIT_SEC']))})
            write('reward.json', {'transport_completed': 1.0})
            return
        except Exception as exc:
            row.update(error_type=type(exc).__name__, error=str(exc))
            if isinstance(exc, urllib.error.HTTPError):
                row['http_status'] = exc.code
                if exc.code in [400, 401, 403, 404, 422]:
                    write(f'attempt-{attempt:04d}.json', row)
                    raise
            write(f'attempt-{attempt:04d}.json', row)
            if time.monotonic() >= deadline:
                raise
            time.sleep(min(2, max(0, deadline - time.monotonic())))
    raise RuntimeError('VLM wall time exhausted; score remains unknown')


if __name__ == '__main__':
    main()
