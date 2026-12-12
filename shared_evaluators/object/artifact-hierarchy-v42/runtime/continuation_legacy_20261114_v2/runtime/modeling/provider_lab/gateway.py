"""Per-container loopback gateway; the upstream key never reaches the CLI.

Native Responses/Messages are forwarded unchanged. Chat-only models use
LiteLLM's explicit Responses-to-Chat bridge and retain their exact alias.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

os.environ['LITELLM_LOCAL_MODEL_COST_MAP'] = 'true'
os.environ['LITELLM_TELEMETRY'] = 'false'

from aiohttp import ClientSession, ClientTimeout, web

try:
    from .common import endpoint_candidates, redact
except ImportError:
    from common import endpoint_candidates, redact


class Gateway:
    def __init__(self, settings: dict, log: Path | None = None):
        self.settings = settings
        self.log = log or Path('/logs/agent/provider')
        self.log.mkdir(parents=True, exist_ok=True)
        self.counter = 0
        self.chat_api_base = 'http://127.0.0.1:8765/v1'

    def save(self, filename: str, value: object) -> None:
        data = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        data = redact(data, [self.settings['api_key'], self.settings['local_token']])
        (self.log / filename).write_text(data + '\n')

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path == '/health':
            return web.json_response({'ready': True})
        supplied = request.headers.get('Authorization', '').removeprefix('Bearer ')
        supplied = request.headers.get('x-api-key', supplied)
        if supplied != self.settings['local_token']:
            return web.json_response({'error': {'message': 'local authentication required'}}, status=401)
        allowed_paths = {'/responses', '/v1/responses', '/messages', '/v1/messages',
                         '/messages/count_tokens', '/v1/messages/count_tokens',
                         '/chat/completions', '/v1/chat/completions'}
        if request.method != 'POST' or request.path not in allowed_paths:
            return web.json_response({'error': {'message': 'unsupported lab route'}}, status=404)
        body = await request.json()
        if body.get('model') != self.settings['model']:
            return web.json_response({'error': {'message': 'model alias differs from experiment manifest'}}, status=400)
        self.counter += 1
        call = f'call-{self.counter:04d}'
        start = time.monotonic()
        self.save(call + '-request.json', body)
        try:
            if self.settings['protocol'] == 'chat_completions' and not request.path.endswith('/chat/completions'):
                return await self.chat_bridge(request, body, call, start)
            return await self.native(request, body, call, start)
        except Exception as exc:
            self.save(call + '-error.json', {'type': type(exc).__name__, 'message': str(exc),
                                            'wall_sec': time.monotonic() - start})
            return web.json_response({'error': {'type': 'provider_lab_error',
                'message': redact(str(exc), [self.settings['api_key'], self.settings['local_token']])}}, status=502)

    async def native(self, request, body, call, start):
        protocol = self.settings['protocol']
        suffix = ('chat/completions' if request.path.endswith('/chat/completions') else
                  'responses' if protocol == 'responses' else
                  'messages/count_tokens' if request.path.endswith('/count_tokens') else 'messages')
        headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.settings['api_key']}
        if protocol == 'messages':
            headers['x-api-key'] = self.settings['api_key']
            headers['anthropic-version'] = request.headers.get('anthropic-version', '2023-06-01')
            if request.headers.get('anthropic-beta'):
                headers['anthropic-beta'] = request.headers['anthropic-beta']
        attempts = []
        async with ClientSession(timeout=ClientTimeout(total=300), trust_env=True) as session:
            urls = endpoint_candidates(self.settings['base_url'], suffix)
            for index, url in enumerate(urls):
                async with session.post(url, json=body, headers=headers, allow_redirects=False) as upstream:
                    attempts.append({'url': url, 'status': upstream.status})
                    # Only a route failure permits a prefix adjustment. Never
                    # retry a stream, auth error, throttle, or completed call.
                    if upstream.status in (404, 405) and index + 1 < len(urls):
                        self.save(call + f'-route-{index}.json', await upstream.text())
                        continue
                    content_type = upstream.headers.get('Content-Type', 'application/json')
                    response = web.StreamResponse(status=upstream.status, headers={'Content-Type': content_type})
                    await response.prepare(request)
                    raw_parts = []
                    first = None
                    async for chunk in upstream.content.iter_any():
                        first = first or time.monotonic()
                        raw_parts.append(chunk)
                        self.save(call + '-upstream.sse' if 'event-stream' in content_type else call + '-upstream.json',
                                  b''.join(raw_parts).decode(errors='replace'))
                        await response.write(chunk)
                    raw = b''.join(raw_parts).decode(errors='replace')
                    self.save(call + '-upstream.sse' if 'event-stream' in content_type else call + '-upstream.json', raw)
                    self.save(call + '-metrics.json', {'protocol': protocol, 'model': body['model'],
                        'attempts': attempts, 'status': upstream.status,
                        'first_byte_sec': first - start if first else None,
                        'wall_sec': time.monotonic() - start, 'translated': False})
                    await response.write_eof()
                    return response
        raise RuntimeError('no compatible upstream route')

    async def chat_bridge(self, request, body, call, start):
        import litellm
        from litellm.responses.litellm_completion_transformation.handler import LiteLLMCompletionTransformationHandler
        litellm.suppress_debug_info = True
        logging.getLogger('LiteLLM').setLevel(logging.CRITICAL)
        # Use the pinned SDK's conversion handler directly. Its top-level
        # aresponses entry point imports optional MCP proxy dependencies even
        # for ordinary local function tools; this lab never hosts MCP tools.
        optional = {k: v for k, v in body.items() if k not in {'model', 'input', 'stream', 'client_metadata'}}
        result = await LiteLLMCompletionTransformationHandler().response_api_handler(
            model=self.settings['model'], input=body['input'], responses_api_request=optional,
            custom_llm_provider='openai', _is_async=True, stream=body.get('stream', False),
            # Audit the real Chat request/SSE through this same gateway.
            # The conversion SDK only receives the throwaway local token.
            api_base=self.chat_api_base, api_key=self.settings['local_token'],
            num_retries=0, timeout=300, _skip_mcp_handler=True)
        if not body.get('stream'):
            obj = result.model_dump(mode='json', exclude_none=True)
            self.save(call + '-translated.json', obj)
            return web.json_response(obj)
        response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
        await response.prepare(request)
        events = []
        first = None
        try:
            async for event in result:
                first = first or time.monotonic()
                obj = event.model_dump(mode='json', exclude_none=True) if hasattr(event, 'model_dump') else event
                data = json.dumps(obj, ensure_ascii=False)
                events.append('data: ' + data + '\n\n')
                self.save(call + '-translated.sse', ''.join(events))
                await response.write(('event: ' + obj.get('type', 'message') + '\ndata: ' + data + '\n\n').encode())
        finally:
            self.save(call + '-translated.sse', ''.join(events))
            self.save(call + '-metrics.json', {'protocol': 'chat_completions', 'model': body['model'],
                'url': self.settings['base_url'] + '/chat/completions', 'translated': True,
                'bridge': 'litellm-responses-to-chat',
                'first_byte_sec': first - start if first else None, 'wall_sec': time.monotonic() - start})
        await response.write_eof()
        return response


def main():
    secret = Path(sys.argv[1])
    settings = json.loads(secret.read_text())
    secret.unlink()
    app = web.Application(client_max_size=64 * 1024 * 1024)
    gateway = Gateway(settings)
    app.router.add_route('*', '/{tail:.*}', gateway.handle)
    web.run_app(app, host='127.0.0.1', port=8765, access_log=None, print=None)


if __name__ == '__main__':
    main()
