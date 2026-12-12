"""Start a trusted per-case gateway; consume credentials only from stdin."""
from __future__ import annotations
import functools
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'cli_comparison_20261112'))


def main():
    settings = json.loads(sys.stdin.readline())
    from aiohttp import ClientSession, TCPConnector, web
    from cli_comparison_20261112.gateway import PinnedResolver
    if settings['protocol'] == 'responses':
        os.environ['HARBOR_SOLVER_MODEL'] = settings['model']
        os.environ['HARBOR_VLM_MODEL'] = settings.get('model') or os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol')
        from provider_batch_20261111r2 import gateway as native
        def session(*args, **kwargs):
            kwargs['connector'] = TCPConnector(resolver=PinnedResolver(settings['resolved_host'], settings['resolved_ips']))
            return ClientSession(*args, **kwargs)
        native.ClientSession = session
        gateway = native.Gateway(settings, '/evidence')
    elif settings['protocol'] == 'chat':
        from cli_comparison_20261112.gateway import Gateway
        gateway = Gateway(settings, '/evidence')
    else:
        raise ValueError('Unsupported provider protocol')
    app = web.Application(client_max_size=128 * 1024 * 1024)
    app.router.add_route('*', '/{tail:.*}', gateway.handle)
    web.run_app(app, host='127.0.0.1', port=8765, access_log=None, print=None)


if __name__ == '__main__':
    main()
