"""Record the complete upstream stream even if the local client disconnects."""
from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, web

try:
    from formal_gateway import Gateway as BaseGateway, validate_request
    from common import endpoint_candidates
except ImportError:
    from provider_formal.gateway import Gateway as BaseGateway, validate_request
    from provider_lab.common import endpoint_candidates


def now():
    return datetime.now(timezone.utc).isoformat()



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


class Gateway(BaseGateway):
    def __init__(self, settings, log):
        super().__init__(settings, log)
        self.upstream_lock = asyncio.Lock()

    async def handle(self, request):
        if request.path == '/health':
            return web.json_response({'ready': True, 'model': self.settings['model'], 'effort': 'high'})
        # A disconnected client can reconnect while its old stream is being
        # recorded. Keep one upstream call per case, including that tail.
        async with self.upstream_lock:
            return await self.handle_serial(request)

    def validate_body(self, body):
        images = validate_request(body, self.settings['role'], False)
        if self.settings['role'] == 'vlm':
            expected = self.settings.get('expected_image_count')
            if type(expected) is not int or expected < 1 or len(images) != expected:
                raise ValueError('PNG count differs from the case evidence manifest')
            if any(row['mime'] != 'image/png' or row['bytes'] <= 0 for row in images):
                raise ValueError('VLM requires actual inline PNG pixels')
        return images

    async def handle_serial(self, request):
        if request.path == '/health':
            return web.json_response({'ready': True, 'model': self.settings['model'], 'effort': 'high'})
        if request.headers.get('Authorization') != 'Bearer ' + self.settings['local_token']:
            return web.json_response({'error': {'message': 'Local authentication required'}}, status=401)
        if request.method != 'POST' or request.path not in ['/responses', '/v1/responses']:
            return web.json_response({'error': {'message': 'Responses endpoint required'}}, status=404)
        try:
            body = await request.json()
            images = self.validate_body(body)
        except (ValueError, TypeError):
            return web.json_response({'error': {'message': 'Model, effort, budget, or image policy rejected'}}, status=400)
        self.counter += 1
        call = f'call-{self.counter:04d}'
        started = now()
        self.save(call + '-start.json', {'started_at': started, 'role': self.settings['role'], 'model': self.settings['model']})
        self.save(call + '-request.json', body)
        clock = time.monotonic()
        first = None
        response = None
        status = None
        chunks = []
        attempts = []
        error = None
        downstream_closed = False
        raw_name = call + '-upstream.sse'
        last_snapshot = clock
        try:
            async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=30, sock_read=None), connector=pinned_vlm_connector(self.settings), trust_env=False) as session:
                urls = endpoint_candidates(self.settings['base_url'], 'responses')
                for index, url in enumerate(urls):
                    async with session.post(url, json=body, headers={
                        'Authorization': 'Bearer ' + self.settings['api_key'], 'Content-Type': 'application/json'},
                        allow_redirects=False) as upstream:
                        status = upstream.status
                        attempts.append({'url': url, 'status': status})
                        if status in [404, 405] and index + 1 < len(urls):
                            self.save(call + f'-route-{index}.json', await upstream.text())
                            continue
                        content_type = upstream.headers.get('Content-Type', 'application/json')
                        if 'event-stream' not in content_type:
                            raw_name = call + '-upstream.json'
                        response = web.StreamResponse(status=status, headers={'Content-Type': content_type})
                        try:
                            await response.prepare(request)
                        except (ConnectionError, RuntimeError):
                            downstream_closed = True
                        async for chunk in upstream.content.iter_any():
                            if first is None:
                                first = time.monotonic()
                            chunks.append(chunk)
                            if time.monotonic() - last_snapshot >= 1:
                                self.save(raw_name, b''.join(chunks).decode(errors='replace'))
                                last_snapshot = time.monotonic()
                            if not downstream_closed:
                                try:
                                    await response.write(chunk)
                                except (ConnectionError, RuntimeError):
                                    downstream_closed = True
                        if not downstream_closed:
                            try:
                                await response.write_eof()
                            except (ConnectionError, RuntimeError):
                                downstream_closed = True
                        return response
                raise RuntimeError('No compatible upstream route')
        except (Exception, asyncio.CancelledError) as exc:
            error = type(exc).__name__
            self.save(call + '-error.json', {'error_type': error, 'wall_sec': time.monotonic() - clock})
            if isinstance(exc, asyncio.CancelledError):
                raise
            if response is not None:
                response.force_close()
                return response
            return web.json_response({'error': {'message': 'Upstream failed; inspect redacted evidence'}}, status=502)
        finally:
            self.save(raw_name, b''.join(chunks).decode(errors='replace'))
            self.save(call + '-metrics.json', {'protocol': 'responses', 'role': self.settings['role'],
                'model': self.settings['model'], 'reasoning_effort': 'high', 'started_at': started,
                'finished_at': now(), 'status': status, 'attempts': attempts,
                'first_byte_sec': first - clock if first is not None else None,
                'wall_sec': time.monotonic() - clock, 'bytes_received': sum(map(len, chunks)),
                'error_type': error, 'downstream_disconnected': downstream_closed,
                'continued_upstream_capture': downstream_closed and error is None,
                'image_count': len(images), 'images': images, 'gateway_retries': 0})


def main():
    path = Path(sys.argv[1])
    settings = json.loads(path.read_text())
    path.unlink()
    instance = Gateway(settings, sys.argv[2])
    app = web.Application(client_max_size=128 * 1024 * 1024)
    app.router.add_route('*', '/{tail:.*}', instance.handle)
    web.run_app(app, host='127.0.0.1', port=8765, access_log=None, print=None)


if __name__ == '__main__':
    main()
