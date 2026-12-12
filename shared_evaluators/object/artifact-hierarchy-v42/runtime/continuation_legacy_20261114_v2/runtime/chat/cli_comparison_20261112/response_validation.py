"""Validate complete provider responses before a CLI receives terminal events."""
from __future__ import annotations

import json

# Exact provider-reported identities observed in the frozen original study.
# Other identities remain a hard error instead of silently changing models.
MODEL_IDENTITIES = {'deepseek-flash': {'deepseek-flash', 'deepseek-v4.1-flash-1017'},
                    'qwen3.8-max': {'qwen3.8-max'}}


class InvalidProviderResponse(ValueError):
    def __init__(self, category, details=None):
        self.category = category
        self.details = details or {}
        super().__init__(category)


def decoded_objects(raw, streaming):
    if not streaming:
        try:
            value = json.loads(raw)
        except ValueError as exc:
            raise InvalidProviderResponse('invalid_json') from exc
        return [value], False
    objects, data, done = [], [], False

    def flush():
        nonlocal done
        if not data:
            return
        payload = '\n'.join(data).strip()
        data.clear()
        if payload == '[DONE]':
            done = True
            return
        try:
            objects.append(json.loads(payload))
        except ValueError as exc:
            raise InvalidProviderResponse('invalid_sse_json') from exc

    for line in raw.splitlines():
        if not line:
            flush()
        elif line.startswith(':') or line.startswith(('event:', 'id:', 'retry:')):
            continue
        elif line.startswith('data:'):
            data.append(line[5:].lstrip())
        elif line.lstrip().startswith('{'):
            # Some providers put a bare JSON error after SSE keepalive comments.
            flush()
            try:
                objects.append(json.loads(line))
            except ValueError as exc:
                raise InvalidProviderResponse('invalid_sse_json') from exc
        else:
            raise InvalidProviderResponse('unexpected_sse_payload')
    flush()
    return objects, done


def validate_response(raw, streaming, expected_model=None):
    objects, done = decoded_objects(raw, streaming)
    choices, usage, meta = {}, None, {}
    for value in objects:
        if not isinstance(value, dict):
            raise InvalidProviderResponse('invalid_response_object')
        if value.get('error'):
            error = value['error']
            raise InvalidProviderResponse('upstream_error_payload', {
                key: error.get(key) for key in ('type', 'code')})
        for key in ('id', 'model', 'created'):
            if value.get(key) is not None:
                meta[key] = value[key]
        if isinstance(value.get('usage'), dict):
            usage = value['usage']
        for item in value.get('choices', []):
            index = item.get('index', 0)
            entry = choices.setdefault(index, {'content': '', 'reasoning': '', 'tools': {}, 'finish_reason': None})
            delta = item.get('delta', item.get('message')) or {}
            for key, target in [('content', 'content'), ('reasoning_content', 'reasoning')]:
                content = delta.get(key)
                if content is not None and not isinstance(content, str):
                    raise InvalidProviderResponse('invalid_text_delta')
                entry[target] += content or ''
            for position, call in enumerate(delta.get('tool_calls') or []):
                tool = entry['tools'].setdefault(call.get('index', position),
                    {'id': '', 'type': 'function', 'function': {'name': '', 'arguments': ''}})
                for key in ('id', 'type'):
                    if call.get(key):
                        tool[key] = call[key]
                for key in ('name', 'arguments'):
                    if call.get('function', {}).get(key) is not None:
                        tool['function'][key] += call['function'][key]
            if item.get('finish_reason') is not None:
                entry['finish_reason'] = item['finish_reason']
    if not choices:
        raise InvalidProviderResponse('missing_choices')
    if expected_model and meta.get('model') and meta['model'] not in MODEL_IDENTITIES.get(expected_model, {expected_model}):
        raise InvalidProviderResponse('model_identity_mismatch')
    messages = []
    for index, entry in sorted(choices.items()):
        reason = entry['finish_reason']
        if reason not in ('stop', 'tool_calls'):
            category = 'missing_finish_reason' if reason is None else 'incomplete_finish_reason'
            raise InvalidProviderResponse(category, {'finish_reason': reason,
                'content_characters': len(entry['content']), 'reasoning_characters': len(entry['reasoning']),
                'tool_count': len(entry['tools']), 'done_marker': done, 'usage': usage})
        tools = [entry['tools'][key] for key in sorted(entry['tools'])]
        if reason == 'tool_calls' and not tools:
            raise InvalidProviderResponse('missing_tool_calls')
        if tools and reason != 'tool_calls':
            raise InvalidProviderResponse('tool_finish_reason_mismatch')
        for tool in tools:
            if not tool['id'] or not tool['function']['name']:
                raise InvalidProviderResponse('incomplete_tool_identity')
            try:
                json.loads(tool['function']['arguments'])
            except (TypeError, ValueError) as exc:
                raise InvalidProviderResponse('incomplete_tool_arguments') from exc
        if not tools and not entry['content'].strip():
            raise InvalidProviderResponse('empty_visible_response', {'reasoning_characters': len(entry['reasoning'])})
        message = {'role': 'assistant', 'content': entry['content'] or None}
        if entry['reasoning']:
            message['reasoning_content'] = entry['reasoning']
        if tools:
            message['tool_calls'] = tools
        messages.append({'index': index, 'message': message, 'finish_reason': reason})
    result = {**meta, 'object': 'chat.completion', 'choices': messages}
    if usage is not None:
        result['usage'] = usage
    return result


def completion_as_sse(completion):
    """Encode a validated complete Chat response without inventing a tool call."""
    base = {key: completion[key] for key in ('id', 'created', 'model') if key in completion}
    base['object'] = 'chat.completion.chunk'
    chunks = []
    for choice in completion['choices']:
        message = dict(choice['message'])
        if message.get('tool_calls'):
            message['tool_calls'] = [dict(index=index, **tool)
                                     for index, tool in enumerate(message['tool_calls'])]
        chunks.append({**base, 'choices': [{'index': choice['index'], 'delta': message, 'finish_reason': None}]})
        chunks.append({**base, 'choices': [{'index': choice['index'], 'delta': {}, 'finish_reason': choice['finish_reason']}]})
    if 'usage' in completion:
        chunks.append({**base, 'choices': [], 'usage': completion['usage']})
    return ''.join('data: ' + json.dumps(chunk, ensure_ascii=False) + '\n\n' for chunk in chunks) + 'data: [DONE]\n\n'
