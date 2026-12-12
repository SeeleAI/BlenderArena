"""Case-specific image contract and UTC concurrency evidence."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web

try:
    from provider_formal.gateway import Gateway as BaseGateway, validate_request
except ImportError:
    from formal_gateway import Gateway as BaseGateway, validate_request


def now():
    return datetime.now(timezone.utc).isoformat()


class Gateway(BaseGateway):
    def __init__(self, settings, log):
        super().__init__(settings, log)
        self.starts = {}

    def validate_body(self, body):
        # Package tasks carry a per-case image count; the generic formal
        # gateway's default twelve-image control is enforced below instead.
        images = validate_request(body, self.settings['role'], False)
        if self.settings['role'] == 'vlm':
            expected = self.settings.get('expected_image_count')
            if type(expected) is not int or expected < 1 or len(images) != expected:
                raise ValueError('image count differs from the frozen author evidence packet')
            if any(i['mime'] != 'image/png' or i['bytes'] == 0 for i in images):
                raise ValueError('all judge images must be inline PNG pixels')
        return images

    def save(self, filename, value):
        if filename.endswith('-request.json'):
            call = filename.removesuffix('-request.json')
            self.starts[call] = now()
            super().save(call + '-start.json', {'started_at': self.starts[call],
                'role': self.settings['role'], 'model': self.settings['model']})
        elif filename.endswith('-metrics.json'):
            call = filename.removesuffix('-metrics.json')
            value = {**value, 'started_at': self.starts.get(call), 'finished_at': now()}
        super().save(filename, value)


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
