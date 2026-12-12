"""Codex Responses to native Anthropic Messages, inside a trusted sidecar.

The SDK only sees the per-case local token. Every real Messages attempt is
captured and validated here before returning it to the protocol translator.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from aiohttp import ClientSession, ClientTimeout, TCPConnector, web
from cli_comparison_20261112.gateway import Gateway as ExistingGateway, PinnedResolver, now
from cli_comparison_20261112.response_validation import InvalidProviderResponse, decoded_objects
from provider_lab.common import endpoint_candidates


def validate_messages(raw, streaming, expected_model):
    objects, _ = decoded_objects(raw, streaming)
    message = None
    stopped = not streaming
    reason = None
    blocks = {}
    ended = set()
    usage = {}
    for value in objects:
        if not isinstance(value, dict):
            raise InvalidProviderResponse('invalid_messages_object')
        if value.get('error') or value.get('type') == 'error':
            error = value.get('error') or {}
            raise InvalidProviderResponse('upstream_error_payload', {
                'type': error.get('type'), 'code': error.get('code', error.get('type'))})
        kind = value.get('type')
        if not streaming:
            message = value
            reason = value.get('stop_reason')
            usage.update(value.get('usage') or {})
            for index, block in enumerate(value.get('content', [])):
                blocks[index] = block
                ended.add(index)
            continue
        if kind == 'message_start':
            if message is not None:
                raise InvalidProviderResponse('duplicate_message_start')
            message = value.get('message') or {}
            usage.update(message.get('usage') or {})
        elif kind == 'content_block_start':
            index = value['index']
            if index in blocks:
                raise InvalidProviderResponse('duplicate_content_block')
            blocks[index] = {**value['content_block'], '_partial_json': ''}
        elif kind == 'content_block_delta':
            index = value['index']
            if index not in blocks or index in ended:
                raise InvalidProviderResponse('orphan_content_delta')
            block, delta = blocks[index], value['delta']
            if delta['type'] == 'text_delta':
                block['text'] = block.get('text', '') + delta['text']
            elif delta['type'] == 'input_json_delta':
                block['_partial_json'] += delta['partial_json']
            elif delta['type'] == 'thinking_delta':
                block['thinking'] = block.get('thinking', '') + delta['thinking']
            elif delta['type'] == 'signature_delta':
                block['signature'] = block.get('signature', '') + delta['signature']
        elif kind == 'content_block_stop':
            index = value['index']
            if index not in blocks:
                raise InvalidProviderResponse('orphan_content_stop')
            ended.add(index)
        elif kind == 'message_delta':
            reason = value.get('delta', {}).get('stop_reason', reason)
            usage.update(value.get('usage') or {})
        elif kind == 'message_stop':
            stopped = True
    if message is None or message.get('type') != 'message' or not stopped:
        raise InvalidProviderResponse('incomplete_messages_stream')
    allowed_identities = {expected_model, expected_model}
    if message.get('model') not in allowed_identities:
        raise InvalidProviderResponse('model_identity_mismatch', {'reported_model': message.get('model')})
    if reason == 'refusal':
        raise InvalidProviderResponse('provider_content_rejection', {'stop_reason': reason})
    if reason not in {'end_turn', 'tool_use', 'stop_sequence'}:
        raise InvalidProviderResponse('incomplete_messages_finish_reason', {'stop_reason': reason})
    if set(blocks) != ended:
        raise InvalidProviderResponse('unclosed_content_block')
    tools = []
    visible = []
    for block in blocks.values():
        if block.get('type') == 'tool_use':
            if not block.get('id') or not block.get('name'):
                raise InvalidProviderResponse('incomplete_tool_identity')
            partial = block.get('_partial_json')
            try:
                args = json.loads(partial) if partial else block.get('input')
            except (ValueError, TypeError):
                raise InvalidProviderResponse('incomplete_tool_arguments') from None
            if not isinstance(args, dict):
                raise InvalidProviderResponse('invalid_tool_arguments')
            tools.append({'id': block['id'], 'name': block['name']})
        elif block.get('type') == 'text' and block.get('text', '').strip():
            visible.append(block['text'])
    if reason == 'tool_use' and not tools or tools and reason != 'tool_use':
        raise InvalidProviderResponse('tool_finish_reason_mismatch')
    if not tools and not visible:
        raise InvalidProviderResponse('empty_visible_response')
    cached = usage.get('cache_read_input_tokens')
    uncached = usage.get('input_tokens')
    created = usage.get('cache_creation_input_tokens')
    normalized = {'output_tokens': usage.get('output_tokens')}
    if isinstance(uncached, int):
        normalized['input_tokens'] = uncached + (cached or 0) + (created or 0)
    if isinstance(cached, int):
        normalized['input_tokens_details'] = {'cached_tokens': cached}
    return {'reported_model': message['model'], 'stop_reason': reason,
            'tool_calls': tools, 'usage': normalized, 'raw_anthropic_usage': usage}


class UpstreamHTTPError(Exception):
    pass


def final_messages_segment(raw):
    """A provider may restart an unfinished buffered stream; keep real events.

    No event from discarded partial segments has reached Codex. Multiple
    completed messages remain an error rather than merging tool executions.
    """
    objects, _ = decoded_objects(raw, True)
    starts = [index for index, event in enumerate(objects) if event.get('type') == 'message_start']
    if len(starts) <= 1:
        return raw, {'provider_stream_restarts': 0}
    discarded = objects[:starts[-1]]
    if any(event.get('type') == 'message_stop' or event.get('type') == 'message_delta'
           and event.get('delta', {}).get('stop_reason') in {'end_turn', 'tool_use', 'stop_sequence'}
           for event in discarded):
        raise InvalidProviderResponse('multiple_completed_messages')
    final = objects[starts[-1]:]
    encoded = ''.join('event: ' + event.get('type', 'message') + '\ndata: ' + json.dumps(event, ensure_ascii=False) + '\n\n' for event in final)
    return encoded, {'provider_stream_restarts': len(starts) - 1,
        'discarded_incomplete_message_ids': [objects[index]['message'].get('id') for index in starts[:-1]],
        'usage_scope': 'final_complete_provider_segment_only', 'discarded_segment_usage_unknown': True,
        'client_received_discarded_segments': False}


class Gateway(ExistingGateway):
    def __init__(self, settings, log=None):
        super().__init__(settings, log)
        self.upstream_lock = asyncio.Lock()
        self.content_rejected = False

    async def handle(self, request):
        if request.path not in {'/health', '/responses', '/v1/responses', '/messages', '/v1/messages'}:
            return web.json_response({'error': {'message': 'Responses or Messages route required'}}, status=404)
        if self.content_rejected and request.path != '/health':
            return web.json_response({'error': {'type': 'provider_content_rejection',
                'message': 'Provider explicitly refused this case; further upstream requests are stopped.'}}, status=422)
        return await super().handle(request)

    async def bridge(self, request, body, call, started):
        if request.path.endswith('/messages'):
            async with self.upstream_lock:
                return await self.native(request, body, call, started)
        import litellm
        from litellm.responses.litellm_completion_transformation.handler import LiteLLMCompletionTransformationHandler
        litellm.suppress_debug_info = True
        logging.getLogger('LiteLLM').setLevel(logging.CRITICAL)
        optional = {k: v for k, v in body.items() if k not in {'model', 'input', 'stream', 'client_metadata'}}
        # Do not introduce experiment-level generation/sampling budgets.
        # Anthropic's protocol-required max_tokens is generated by the SDK;
        # its exact value and any native reasoning fields remain in evidence.
        result = await LiteLLMCompletionTransformationHandler().response_api_handler(
            model=body['model'], input=body['input'], responses_api_request=optional,
            custom_llm_provider='anthropic', _is_async=True, stream=bool(body.get('stream')),
            api_base='http://127.0.0.1:8765', api_key=self.settings['local_token'],
            num_retries=0, timeout=7199, _skip_mcp_handler=True)
        self.save(call + '-translation.json', {'bridge': 'responses-to-anthropic-messages',
            'real_upstream_request': False, 'model': body['model'], 'at': now()})
        if not body.get('stream'):
            obj = result.model_dump(mode='json', exclude_none=True)
            self.save(call + '-translated.json', obj)
            return web.json_response(obj)
        response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
        await response.prepare(request)
        parts = []
        try:
            async for event in result:
                obj = event.model_dump(mode='json', exclude_none=True) if hasattr(event, 'model_dump') else event
                data = ('event: ' + obj.get('type', 'message') + '\ndata: ' + json.dumps(obj, ensure_ascii=False) + '\n\n').encode()
                parts.append(data)
                await response.write(data)
        finally:
            self.save(call + '-translated.sse', b''.join(parts).decode(errors='replace'))
        await response.write_eof()
        return response

    async def native(self, request, body, call, started):
        body = {**body, 'max_tokens': self.settings['anthropic_protocol_max_tokens']}
        deadline = self.settings.get('solver_deadline_epoch', time.time() + 7199)
        streaming = bool(body.get('stream'))
        self.save(call + '-native-request.json', body)
        delay = 2.0
        resolver = PinnedResolver(self.settings['resolved_host'], self.settings['resolved_ips'])
        async with ClientSession(trust_env=False, connector=TCPConnector(resolver=resolver)) as session:
            attempt = 0
            while time.time() < deadline:
                attempt += 1
                name = call + f'-attempt-{attempt:04d}'
                begin, first, parts = time.monotonic(), None, []
                metric = {'protocol': 'anthropic_messages', 'role': 'solver',
                    'real_upstream_request': True, 'client': 'codex', 'model': body['model'],
                    'started_at': now(), 'finished_at': None, 'status': None,
                    'error_type': None, 'error_direction': None, 'usage': None,
                    'validation_passed': False, 'attempts': [], 'retry_index': attempt - 1}
                self.save(name + '-request.json', body)
                self.save(name + '-metrics.json', metric)
                fatal, retry_after, raw = None, None, ''
                artifact = name + ('-upstream.sse' if streaming else '-upstream.json')
                try:
                    remaining = deadline - time.time()
                    timeout = ClientTimeout(total=remaining, connect=min(30, remaining), sock_read=min(600, remaining))
                    for index, url in enumerate(endpoint_candidates(self.settings['base_url'], 'messages')):
                        async with session.post(url, json=body, headers={
                            'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.settings['api_key'],
                            'x-api-key': self.settings['api_key'], 'anthropic-version': '2023-06-01'},
                            timeout=timeout, allow_redirects=False) as upstream:
                            metric['status'] = upstream.status
                            metric['attempts'].append({'url': url, 'status': upstream.status})
                            retry_after = upstream.headers.get('Retry-After')
                            if upstream.status in (404, 405) and index == 0:
                                self.save(name + '-route-0.json', await upstream.text())
                                continue
                            checkpoint = 0.0
                            async for chunk in upstream.content.iter_any():
                                first = first or time.monotonic()
                                parts.append(chunk)
                                if time.monotonic() - checkpoint >= 2:
                                    checkpoint = time.monotonic()
                                    self.save(artifact, b''.join(parts).decode(errors='replace'))
                                    self.save(name + '-metrics.json', {**metric, 'first_byte_sec': first - begin,
                                        'wall_sec': time.monotonic() - begin})
                            raw = b''.join(parts).decode(errors='replace')
                            if upstream.status != 200:
                                if upstream.status < 500 and upstream.status not in (408, 409, 425, 429):
                                    fatal = upstream.status
                                try:
                                    error = json.loads(raw).get('error', {})
                                    metric['stream_error'] = {'code': error.get('code', error.get('type'))}
                                except (ValueError, AttributeError):
                                    pass
                                raise UpstreamHTTPError('upstream_http_' + str(upstream.status))
                            delivered, restarted = final_messages_segment(raw) if streaming else (raw, {'provider_stream_restarts': 0})
                            valid = validate_messages(delivered, streaming, body['model'])
                            metric.update({**valid, **restarted}, validation_passed=True, upstream_stream_completed=True)
                            self.save(name + '-validated.sse' if streaming else name + '-validated.json', delivered)
                            break
                except InvalidProviderResponse as exc:
                    metric.update(error_type='InvalidProviderResponse', error_direction='upstream',
                        validation_error=exc.category, validation_details=exc.details)
                    if exc.category == 'upstream_error_payload':
                        metric['stream_error'] = {'code': exc.details.get('code')}
                        if any(s in str(exc.details.get('code', '')).lower() for s in ('overloaded', 'rate_limit', 'capacity')):
                            metric['error_type'] = 'UpstreamCapacityError'
                    if exc.category == 'model_identity_mismatch':
                        fatal = 409
                    if exc.category == 'provider_content_rejection':
                        self.content_rejected = True
                        metric.update(error_type='ProviderContentRejection', error_direction='content_policy')
                        fatal = 422
                except Exception as exc:
                    metric.update(error_type=type(exc).__name__, error_direction='upstream')
                finally:
                    metric.update(finished_at=now(), wall_sec=time.monotonic() - begin,
                        first_byte_sec=first - begin if first else None)
                    self.save(artifact, b''.join(parts).decode(errors='replace'))
                    self.save(name + '-metrics.json', metric)
                if metric['validation_passed']:
                    return web.Response(text=delivered, content_type='text/event-stream' if streaming else 'application/json')
                if fatal:
                    return web.json_response({'error': {'type': 'upstream_response_invalid',
                        'message': 'The fixed provider request or response failed validation; inspect real-attempt evidence.'}}, status=fatal)
                wait = min(delay, max(0.0, deadline - time.time()))
                if retry_after:
                    try:
                        wait = min(max(wait, float(retry_after)), max(0.0, deadline - time.time()))
                    except ValueError:
                        pass
                self.save(name + '-retry.json', {'wait_seconds': wait, 'at': now(), 'same_request': True})
                await asyncio.sleep(wait)
                delay = min(30.0, delay * 2)
        return web.json_response({'error': {'type': 'provider_recovery_deadline_exceeded',
            'message': 'No complete Messages response before the solve deadline.'}}, status=504)
