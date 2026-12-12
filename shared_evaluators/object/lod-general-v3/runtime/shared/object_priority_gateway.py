"""Trusted sidecar entry: audited Responses or the existing Chat bridge."""
from __future__ import annotations

import json
import sys
from pathlib import Path


def usage_from_response(raw):
    values = []
    try:
        values.append(json.loads(raw))
    except ValueError:
        for line in raw.splitlines():
            if not line.startswith('data:'):
                continue
            try:
                values.append(json.loads(line[5:].strip()))
            except ValueError:
                continue
    for value in reversed(values):
        if not isinstance(value, dict):
            continue
        response = value.get('response', value)
        if isinstance(response, dict) and isinstance(response.get('usage'), dict):
            return response['usage']
    return None


def main():
    settings = json.loads(sys.stdin.readline())
    if sys.argv[1] == 'messages':
        from anthropic_gateway import Gateway
        instance = Gateway(settings, '/evidence')
    elif sys.argv[1] == 'chat':
        from cli_comparison_20261112.gateway import Gateway
        instance = Gateway(settings, '/evidence')
    else:
        import provider_external66.gateway as module
        from cli_comparison_20261112.gateway import PinnedResolver
        from aiohttp import ClientSession, TCPConnector

        def pinned_session(*args, **kwargs):
            kwargs['connector'] = TCPConnector(resolver=PinnedResolver(
                settings['resolved_host'], settings['resolved_ips']))
            return ClientSession(*args, **kwargs)
        module.ClientSession = pinned_session

        class AuditedGateway(module.Gateway):
            def validate_body(self, body):
                from provider_formal.gateway import validate_request
                if self.settings['role'] == 'vlm' and isinstance(body, dict):
                    requested = (body.get('reasoning') or {}).get('effort')
                    if requested == 'max':
                        body['reasoning'] = {**body['reasoning'], 'effort': 'high'}
                        self.save('EFFORT_OVERRIDE.json', {
                            'requested_effort': 'max', 'effective_effort': 'high',
                            'reason': 'Published Character/Object VLM configuration',
                            'rubric_and_aggregation_unchanged': True})
                images = validate_request(body, self.settings['role'], False)
                if self.settings['role'] == 'vlm':
                    expected = self.settings.get('expected_image_count')
                    if not images or any(i['mime'] != 'image/png' or not i['bytes'] for i in images):
                        raise ValueError('VLM requires actual inline PNG pixels')
                    if expected is not None and len(images) != expected:
                        raise ValueError('VLM image count differs from the sealed packet')
                return images

            def save(self, filename, value):
                if filename.endswith('-metrics.json') and isinstance(value, dict):
                    prefix = filename.removesuffix('-metrics.json')
                    candidates = [self.log / (prefix + '-upstream.sse'), self.log / (prefix + '-upstream.json')]
                    raw = next((p.read_text() for p in candidates if p.exists()), '')
                    value = {**value, 'usage': usage_from_response(raw)}
                return super().save(filename, value)
        instance = AuditedGateway(settings, '/evidence')
    from aiohttp import web
    app = web.Application(client_max_size=128 * 1024 * 1024)
    app.router.add_route('*', '/{tail:.*}', instance.handle)
    web.run_app(app, host='127.0.0.1', port=8765, access_log=None, print=None)


if __name__ == '__main__':
    main()
