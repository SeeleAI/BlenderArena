"""Responses-only loopback gateway with an exact model/effort contract.

The upstream credential is consumed from a temporary file, immediately
unlinked, and never passed to Codex or written into request/response logs.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, web

try:
    from provider_lab.common import endpoint_candidates, redact
except ImportError:
    from common import endpoint_candidates, redact

SOLVER_MODEL = os.environ.get('HARBOR_SOLVER_MODEL', 'gpt-6.1-sol')
VLM_MODEL = os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol')


def stream_event(line):
    if not line.startswith(b'data:'):
        return None
    try:
        value = json.loads(line[5:].strip())
        return value if isinstance(value, dict) else None
    except (ValueError, UnicodeError):
        return None


def terminal_input_error(event):
    """A deterministic content rejection must not trigger stream reconnects."""
    if not event or event.get('type') not in ('error', 'response.failed'):
        return None
    error = event.get('error') or (event.get('response') or {}).get('error') or event
    code = error.get('code')
    if code in ('content_policy_violation', 'invalid_image', 'image_parse_error', 'invalid_image_format'):
        return {'code': code, 'type': error.get('type'), 'message': str(error.get('message', ''))}
    return None


def image_evidence(value):
    images = []
    if isinstance(value, dict):
        if value.get('type') == 'input_image':
            url = value.get('image_url', '')
            if isinstance(url, str) and url.startswith('data:image/') and ';base64,' in url:
                header, data = url.split(';base64,', 1)
                pixels = base64.b64decode(data, validate=True)
                images.append({'mime': header[5:], 'bytes': len(pixels),
                               'sha256': hashlib.sha256(pixels).hexdigest()})
            else:
                images.append({'mime': 'non_inline_image', 'bytes': 0})
        for item in value.values():
            images.extend(image_evidence(item))
    elif isinstance(value, list):
        for item in value:
            images.extend(image_evidence(item))
    return images


def validate_request(body, role, first):
    expected = SOLVER_MODEL if role == 'solver' else VLM_MODEL
    if not isinstance(body, dict) or body.get('model') != expected:
        raise ValueError('only the role-specific pinned model alias is allowed')
    if not isinstance(body.get('reasoning'), dict) or body['reasoning'].get('effort') != 'high':
        raise ValueError('reasoning.effort must be high')
    if any(body.get(k) is not None for k in ('max_tokens', 'max_output_tokens', 'max_tool_calls')):
        raise ValueError('non-time inference budgets are forbidden')
    images = image_evidence(body.get('input'))
    if role == 'vlm' and first:
        if len(images) != 12 or any(i['mime'] != 'image/png' or i['bytes'] == 0 for i in images):
            raise ValueError('the first VLM request must attach exactly twelve inline PNG images')
    return images



class PinnedVLMResolver:
    """Resolve the allowlisted provider using the host's approved IPv4 set."""
    def __init__(self, settings):
        self.host = settings['resolved_host']
        self.ips = settings['resolved_ips']

    async def resolve(self, host, port=0, family=0):
        import socket
        if host != self.host or not self.ips:
            raise OSError('VLM destination differs from the pinned provider')
        return [{'hostname': host, 'host': ip, 'port': port,
                 'family': socket.AF_INET, 'proto': 0, 'flags': socket.AI_NUMERICHOST}
                for ip in self.ips]

    async def close(self):
        pass


def pinned_vlm_connector(settings):
    from aiohttp import TCPConnector
    if settings.get('resolved_host') and settings.get('resolved_ips'):
        return TCPConnector(resolver=PinnedVLMResolver(settings))
    return None


class Gateway:
    def __init__(self, settings, log):
        role = settings.get('role')
        expected = SOLVER_MODEL if role == 'solver' else VLM_MODEL
        if settings.get('model') != expected or role not in ('solver', 'vlm'):
            raise ValueError('invalid fixed-provider gateway settings')
        self.settings, self.log, self.counter = settings, Path(log), 0
        self.log.mkdir(parents=True, exist_ok=True)

    def save(self, filename, value):
        data = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        data = redact(data, [self.settings['api_key'], self.settings['local_token']])
        target = self.log / filename
        temp = target.with_suffix(target.suffix + '.tmp')
        temp.write_text(data + '\n')
        temp.replace(target)

    async def handle(self, request):
        if request.path == '/health':
            return web.json_response({'ready': True, 'model': self.settings['model'], 'effort': 'high',
                                      'role': self.settings['role']})
        if request.headers.get('Authorization') != 'Bearer ' + self.settings['local_token']:
            return web.json_response({'error': {'message': 'local authentication required'}}, status=401)
        if request.method != 'POST' or request.path not in ('/responses', '/v1/responses'):
            return web.json_response({'error': {'message': 'Responses-only endpoint'}}, status=404)
        try:
            body = await request.json()
            images = validate_request(body, self.settings['role'], self.counter == 0)
        except (ValueError, TypeError):
            return web.json_response({'error': {'message': 'model, effort, budget or image policy rejected'}}, status=400)
        self.counter += 1
        call = f'call-{self.counter:04d}'
        self.save(call + '-request.json', body)
        start, first, response, status = time.monotonic(), None, None, None
        attempts, chunks, error = [], [], None
        downstream_status, stream_error = None, None
        try:
            # The Harbor lifecycle timeout bounds the entire run. There is no
            # second token/tool/turn budget or short total API timeout.
            timeout = ClientTimeout(total=None, sock_connect=30, sock_read=None)
            async with ClientSession(timeout=timeout, connector=pinned_vlm_connector(self.settings), trust_env=False) as session:
                urls = endpoint_candidates(self.settings['base_url'], 'responses')
                for index, url in enumerate(urls):
                    headers = {'Authorization': 'Bearer ' + self.settings['api_key'], 'Content-Type': 'application/json'}
                    async with session.post(url, json=body, headers=headers, allow_redirects=False) as upstream:
                        status = upstream.status
                        attempts.append({'url': url, 'status': status})
                        if status in (404, 405) and index + 1 < len(urls):
                            self.save(call + f'-route-{index}.json', await upstream.text())
                            continue
                        content_type = upstream.headers.get('Content-Type', 'application/json')
                        raw_name = call + ('-upstream.sse' if 'event-stream' in content_type else '-upstream.json')
                        pending, parse_buffer, ready = [], b'', 'event-stream' not in content_type
                        # Delay downstream SSE headers until the first real
                        # output event. Some providers return HTTP 200 plus a
                        # response.created followed by a deterministic image
                        # rejection. Forwarding that as 200 makes Codex retry
                        # the same rejected input. Preserve upstream bytes and
                        # report a terminal 400 instead, without changing data.
                        async for chunk in upstream.content.iter_any():
                            if first is None:
                                first = time.monotonic()
                            chunks.append(chunk)
                            self.save(raw_name, b''.join(chunks).decode(errors='replace'))
                            if response is None:
                                pending.append(chunk)
                                parse_buffer += chunk
                                lines = parse_buffer.split(b'\n')
                                parse_buffer = lines.pop()
                                for line in lines:
                                    event = stream_event(line)
                                    rejected = terminal_input_error(event)
                                    if rejected:
                                        stream_error = rejected
                                        downstream_status = 400
                                        self.save(call + '-error.json', {'error_type': 'UpstreamInputRejected',
                                            'upstream_http_status': status, 'downstream_http_status': 400,
                                            'upstream_error': rejected, 'retryable': False})
                                        return web.json_response({'error': {'type': 'invalid_request_error',
                                            'code': rejected['code'],
                                            'message': 'Upstream rejected the image input; see retained provider evidence.'}}, status=400)
                                    if event and (event.get('type', '').startswith(('response.output_', 'response.reasoning_',
                                            'response.function_call_')) or event.get('type') in ('response.completed', 'response.failed', 'error')):
                                        ready = True
                                if ready:
                                    response = web.StreamResponse(status=status, headers={'Content-Type': content_type})
                                    await response.prepare(request)
                                    downstream_status = status
                                    for buffered in pending:
                                        await response.write(buffered)
                                    pending.clear()
                            else:
                                await response.write(chunk)
                        if response is None:
                            response = web.StreamResponse(status=status, headers={'Content-Type': content_type})
                            await response.prepare(request)
                            downstream_status = status
                            for buffered in pending:
                                await response.write(buffered)
                        await response.write_eof()
                        return response
                raise RuntimeError('no compatible Responses route')
        except (Exception, asyncio.CancelledError) as exc:
            error = type(exc).__name__
            self.save(call + '-error.json', {'error_type': error, 'error_message': str(exc), 'wall_sec': time.monotonic() - start})
            if isinstance(exc, asyncio.CancelledError):
                raise
            if response is not None:
                response.force_close()
                return response
            return web.json_response({'error': {'message': 'upstream request failed; inspect sanitized evidence'}}, status=502)
        finally:
            self.save(call + '-metrics.json', {'protocol': 'responses', 'model': self.settings['model'],
                'reasoning_effort': 'high', 'role': self.settings['role'], 'status': status,
                'attempts': attempts, 'image_count': len(images), 'images': images,
                'first_byte_sec': first - start if first is not None else None,
                'wall_sec': time.monotonic() - start, 'error_type': error,
                'bytes_received': sum(map(len, chunks)), 'gateway_retries': 0})
            if downstream_status is not None or stream_error:
                metrics = json.loads((self.log / (call + '-metrics.json')).read_text())
                metrics.update(downstream_status=downstream_status, upstream_stream_error=stream_error)
                self.save(call + '-metrics.json', metrics)


def main():
    secret = Path(sys.argv[1])
    settings = json.loads(secret.read_text())
    secret.unlink()
    gateway = Gateway(settings, sys.argv[2])
    app = web.Application(client_max_size=128 * 1024 * 1024)
    app.router.add_route('*', '/{tail:.*}', gateway.handle)
    web.run_app(app, host='127.0.0.1', port=8765, access_log=None, print=None)


if __name__ == '__main__':
    main()
