"""Offline checks for dispatch gates, numeric scoring, and stream-tail retention."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from aiohttp import ClientSession, web

from .common import predecessor_complete, read, write
from .gateway import Gateway
from .language import apply, request_batch, translate_tree, unit_id, validate_translation
from .runner import run_model, usage_totals
from .judges import publish_reward


class Contracts(unittest.TestCase):
    def test_container_reward_handoff_preserves_original_and_validates_scale(self):
        for raw, expected, text in [(0, 0.0, '0\n'), (0.5, 0.005, '0.5\n'), (100, 1.0, '1\n')]:
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as folder:
                log = Path(folder)
                source = log / 'reward.txt'
                source.write_text(text)
                source.chmod(0o444)
                result = publish_reward(log, {'status': 'partial', 'score': raw, 'max_score': 100})
                self.assertEqual(result, expected)
                self.assertEqual(float(source.read_text()), expected)
                self.assertEqual(read(log / 'reward.json'), {'reward': expected})
                receipt = read(log / 'REWARD_HANDOFF.json')
                self.assertEqual(receipt['original_reward_files']['reward.txt']['content'], text)
                before = {p.name: p.read_bytes() for p in log.iterdir()}
                publish_reward(log, {'status': 'partial', 'score': raw, 'max_score': 100})
                self.assertEqual({p.name: p.read_bytes() for p in log.iterdir()}, before)

    def test_invalid_reward_or_symlink_is_rejected_before_publication(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder)
            target = log / 'original.txt'
            target.write_text('0\n')
            (log / 'reward.txt').symlink_to(target)
            with self.assertRaises(ValueError):
                publish_reward(log, {'status': 'partial', 'score': 0, 'max_score': 100})
            self.assertFalse((log / 'reward.json').exists())
            (log / 'reward.txt').unlink()
            (log / 'reward.txt').write_text('0\n')
            with self.assertRaises(RuntimeError):
                publish_reward(log, {'status': 'evaluation_error', 'score': None, 'max_score': 100})
            self.assertEqual((log / 'reward.txt').read_text(), '0\n')
            self.assertFalse((log / 'REWARD_HANDOFF.json').exists())

    def test_incomplete_local_memory_prevents_all_file_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / 'tasks'
            target.mkdir()
            source = '\\u4fee\\u590d'.encode().decode('unicode_escape')
            task = target / 'instruction.md'
            task.write_text(source)
            with self.assertRaises(ValueError):
                translate_tree(root, [target], {})
            self.assertEqual(task.read_text(), source)
            with self.assertRaises(RuntimeError):
                request_batch()
            write(root / 'preparation/TRANSLATION_MEMORY.json', {unit_id(source): 'Repair'})
            report = translate_tree(root, [target], {})
            self.assertEqual(task.read_text(), 'Repair')
            self.assertEqual(report['translation_calls'], 0)

    def test_predecessor_must_finish_and_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            status = {'cases': [{'state': 'completed'}] * 57, 'counts': {'completed': 57}}
            write(root / 'STATUS.json', status)
            write(root / 'PROCESS.json', {'pid': 123})
            self.assertFalse(predecessor_complete(root))
            status['finished_at'] = '2026-11-12T00:00:00Z'
            write(root / 'STATUS.json', status)
            with patch('provider_external66.common.process_is_active', return_value=True):
                self.assertFalse(predecessor_complete(root))
            with patch('provider_external66.common.process_is_active', return_value=False):
                self.assertTrue(predecessor_complete(root))
            status['cases'] = status['cases'][:-1]
            write(root / 'STATUS.json', status)
            self.assertFalse(predecessor_complete(root))

    def test_translation_changes_literals_only(self):
        source = 'label = "\\u4fee\\u590d"\nassert 0.5 < 2\n'.encode().decode('unicode_escape')
        old = 'repair'
        localized = source.split('"')[1]
        translated = apply(Path('check.py'), source, {unit_id(localized): old})
        self.assertIn("label = 'repair'", translated)
        self.assertIn('assert 0.5 < 2', translated)
        with self.assertRaises(ValueError):
            validate_translation('Set `width` to 0.5', 'Set `width` to 5')
        with self.assertRaises(ValueError):
            validate_translation('Set `width` to 0.5', 'Set `height` to 0.5')

    def test_formatted_string_expressions_are_preserved(self):
        source = 'line = f"<p>\\u7ed3\\u679c {value:.3f} \\u5b8c\\u6210</p>"'.encode().decode('unicode_escape')
        from .language import units
        translations = {unit_id(s): 'English' for s in units(Path('page.py'), source)}
        translated = apply(Path('page.py'), source, translations)
        self.assertIn('{value:.3f}', translated)
        self.assertIn('English', translated)

    def test_cache_is_not_added_to_input(self):
        calls = [{'usage': {'input_tokens': 100, 'output_tokens': 20,
            'input_tokens_details': {'cached_tokens': 70}}}, {'usage': None}]
        result = usage_totals(calls)
        self.assertEqual(result['input_tokens_known'], 100)
        self.assertEqual(result['cached_input_tokens_known'], 70)
        self.assertEqual(result['usage_missing_calls'], 1)
        self.assertIsNone(usage_totals([])['input_tokens_known'])


class GatewayStream(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_does_not_discard_completed_usage(self):
        completed = asyncio.Event()
        upstream_calls = []
        async def upstream(request):
            upstream_calls.append(await request.json())
            response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
            await response.prepare(request)
            await response.write(b'data: {"type":"response.created"}\n\n')
            await asyncio.sleep(.05)
            await response.write(b'data: {"type":"response.completed","response":{"id":"mock-response","usage":{"input_tokens":10,"output_tokens":2}}}\n\n')
            await response.write_eof()
            completed.set()
            return response
        app = web.Application()
        app.router.add_post('/v1/responses', upstream)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, '127.0.0.1', 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        with tempfile.TemporaryDirectory() as folder:
            gateway = Gateway({'base_url': f'http://127.0.0.1:{port}/v1', 'api_key': 'mock-private-key',
                'local_token': 'mock-local-token', 'role': 'solver',
                'model': os.environ.get('HARBOR_SOLVER_MODEL', 'gpt-6.1-sol')}, folder)
            body = {'model': gateway.settings['model'], 'reasoning': {'effort': 'max'},
                    'input': 'Mock local transport check', 'stream': True}
            with self.assertRaises(ValueError):
                gateway.validate_body({**body, 'max_output_tokens': 10})
            local_app = web.Application()
            local_app.router.add_route('*', '/{tail:.*}', gateway.handle)
            local = web.AppRunner(local_app)
            await local.setup()
            local_site = web.TCPSite(local, '127.0.0.1', 0)
            await local_site.start()
            local_port = local_site._server.sockets[0].getsockname()[1]
            try:
                async with ClientSession() as client:
                    response = await client.post(f'http://127.0.0.1:{local_port}/v1/responses', json=body,
                        headers={'Authorization': 'Bearer mock-local-token'})
                    await response.content.read(5)
                    response.close()
                await asyncio.wait_for(completed.wait(), 3)
                for _ in range(50):
                    metrics = read(Path(folder) / 'call-0001-metrics.json')
                    if metrics:
                        break
                    await asyncio.sleep(.01)
                self.assertEqual(len(upstream_calls), 1)
                self.assertIsNone(metrics['error_type'])
                raw = (Path(folder) / 'call-0001-upstream.sse').read_text()
                self.assertIn('response.completed', raw)
                self.assertIn('input_tokens', raw)
                self.assertNotIn('mock-private-key', raw)
            finally:
                await local.cleanup()
        await server.cleanup()


class Scheduler(unittest.IsolatedAsyncioTestCase):
    async def test_all_66_cases_and_at_most_12_lifecycles(self):
        active = 0
        peak = 0
        dispatched = []
        class FakeTrial:
            @classmethod
            async def create(cls, config):
                instance = cls()
                instance.name = config.trial_name
                directory = Path(config.trials_dir) / config.trial_name
                instance.paths = SimpleNamespace(trial_dir=directory)
                return instance
            async def run(self):
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                dispatched.append(self.name)
                await asyncio.sleep(.002)
                active -= 1
                return None
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            entries = [{'name': f'case-{i:03d}', 'path': str(root / 'task' / str(i)),
                'include_in_repair_capability_aggregate': i != 0} for i in range(66)]
            write(root / 'SELECTION.json', {'base_url': 'https://example.invalid/v1',
                'credential_file': '/mock/external-credential.json', 'cases': entries})
            def finished(row, trial, result):
                row.update(state='completed')
            def summary(directory, state):
                write(directory / 'STATUS.json', state)
            with patch('harbor.trial.trial.Trial', FakeTrial), \
                    patch('provider_external66.runner.finish_result', finished), \
                    patch('provider_external66.runner.update_summary', summary), \
                    patch('provider_lab.common.load_credentials', return_value={'api_key': 'mock'}), \
                    patch('provider_lab.common.scan_for_secret', return_value={'passed': True}):
                await run_model(root, 'astra')
            self.assertEqual(len(dispatched), 66)
            self.assertEqual(len(set(dispatched)), 66)
            self.assertEqual(peak, 12)
            self.assertTrue(read(root / 'STATUS.json')['finished_at'])


if __name__ == '__main__':
    unittest.main()
