"""Convert the two genuine CLI protocols into audited Chat Completions.

Run in a separate trusted container sharing only the solver's network
namespace. Credentials arrive through stdin, never through a model-visible
file, environment variable, image layer, or process argument.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from contextlib import nullcontext

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "true"
os.environ["LITELLM_TELEMETRY"] = "false"

from aiohttp import ClientSession, ClientTimeout, TCPConnector, web
from aiohttp.abc import AbstractResolver
from .response_validation import InvalidProviderResponse, completion_as_sse, decoded_objects, validate_response


class PinnedResolver(AbstractResolver):
    def __init__(self, host, ips):
        self.host, self.ips = host, ips

    async def resolve(self, host, port=0, family=0):
        if host != self.host or not self.ips:
            raise OSError("gateway destination differs from the frozen allowlist")
        import socket
        return [{"hostname": host, "host": ip, "port": port, "family": socket.AF_INET,
                 "proto": 0, "flags": socket.AI_NUMERICHOST} for ip in self.ips]

    async def close(self):
        pass


def now():
    return datetime.now(timezone.utc).isoformat()


def strip_cache_control(value):
    if isinstance(value, dict):
        return {k: strip_cache_control(v) for k, v in value.items() if k != "cache_control"}
    if isinstance(value, list):
        return [strip_cache_control(v) for v in value]
    return value


def normalize_chat(body):
    """Keep model defaults equal; do not add generation or experiment budgets."""
    omitted = {}
    body = strip_cache_control(body)
    for key in ("max_tokens", "max_completion_tokens", "max_output_tokens",
                "reasoning_effort", "temperature", "top_p"):
        if key in body:
            omitted[key] = body.pop(key)
    if body.get("stream"):
        body["stream_options"] = {**body.get("stream_options", {}), "include_usage": True}
    return body, omitted


def image_evidence(value):
    found = []
    if isinstance(value, dict):
        if value.get("type") == "image_url":
            url = value.get("image_url", {}).get("url", "")
            if isinstance(url, str) and url.startswith("data:"):
                import base64
                head, data = url.split(",", 1)
                pixels = base64.b64decode(data)
                found.append({"mime": head[5:].split(";")[0], "bytes": len(pixels),
                              "sha256": hashlib.sha256(pixels).hexdigest()})
            else:
                found.append({"external_image_url": True})
        for child in value.values():
            found.extend(image_evidence(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(image_evidence(child))
    return found


def usage_and_error(raw):
    usage, error = {}, None
    try:
        values, _ = decoded_objects(raw, streaming='data:' in raw or raw.lstrip().startswith(':'))
    except InvalidProviderResponse:
        values = []
    for value in values:
        if isinstance(value, dict):
            if isinstance(value.get("usage"), dict):
                usage.update(value["usage"])
            if value.get("error"):
                error = value["error"]
    return usage, error


class Gateway:
    def __init__(self, settings, log=None):
        self.settings = settings
        self.log = Path(log or "/evidence")
        self.log.mkdir(parents=True, exist_ok=True)
        self.counter = 0
        self.chat_base = "http://127.0.0.1:8765/v1"

    def save(self, name, value):
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        for key in (self.settings.get("api_key"), self.settings.get("local_token")):
            if key:
                text = text.replace(key, "[REDACTED]")
        path = self.log / name
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(text + "\n")
        temporary.replace(path)

    async def handle(self, request):
        if request.path == "/health":
            return web.json_response({"ready": True})
        auth = request.headers.get("Authorization", "").removeprefix("Bearer ")
        auth = request.headers.get("x-api-key", auth)
        if auth != self.settings["local_token"]:
            return web.json_response({"error": {"message": "local authentication required"}}, status=401)
        routes = {"/v1/responses", "/responses", "/v1/messages", "/messages",
                  "/v1/messages/count_tokens", "/messages/count_tokens",
                  "/v1/chat/completions", "/chat/completions"}
        if request.method != "POST" or request.path not in routes:
            return web.json_response({"error": {"message": "unsupported comparison route"}}, status=404)
        body = await request.json()
        if body.get("model") != self.settings["model"]:
            return web.json_response({"error": {"message": "model differs from frozen experiment"}}, status=400)
        self.counter += 1
        call = f"call-{self.counter:05d}"
        self.save(call + "-client-request.json", body)
        started = time.monotonic()
        if request.path.endswith("/count_tokens"):
            # The Chat endpoint has no native count_tokens route. This is a
            # local context-management estimate, never recorded as API usage.
            count = (len(json.dumps(body, ensure_ascii=False).encode()) + 2) // 3
            self.save(call + "-local-token-estimate.json", {
                "input_tokens": count, "method": "conservative_utf8_byte_estimate_divided_by_three",
                "provider_usage": False, "real_upstream_request": False})
            return web.json_response({"input_tokens": count})
        try:
            if request.path.endswith("/chat/completions"):
                return await self.native(request, body, call, started)
            return await self.bridge(request, body, call, started)
        except Exception as exc:
            message = str(exc)
            for key in (self.settings.get("api_key"), self.settings.get("local_token")):
                if key:
                    message = message.replace(key, "[REDACTED]")
            status = getattr(exc, "status_code", 502)
            if not isinstance(status, int) or not 400 <= status <= 599:
                status = 502
            self.save(call + "-bridge-error.json", {"type": type(exc).__name__, "message": message,
                "status": status, "at": now(), "wall_sec": time.monotonic() - started})
            return web.json_response({"error": {"type": "cli_protocol_bridge_error", "message": message}}, status=status)

    async def bridge(self, request, body, call, started):
        import litellm
        litellm.suppress_debug_info = True
        logging.getLogger("LiteLLM").setLevel(logging.CRITICAL)
        streaming = bool(body.get("stream"))
        common = {"custom_llm_provider": "openai", "api_base": self.chat_base,
                  "api_key": self.settings["local_token"], "num_retries": 0, "timeout": 7199}
        if request.path.endswith("/messages"):
            from litellm.llms.anthropic.pass_through.adapters.handler import LiteLLMMessagesToCompletionTransformationHandler
            allowed = {"max_tokens", "messages", "model", "system", "stop_sequences", "stream",
                       "temperature", "thinking", "tool_choice", "tools", "top_k", "top_p",
                       "output_format", "output_config"}
            params = {k: v for k, v in body.items() if k in allowed}
            # max_tokens is required by Messages. Preserve the native CLI's
            # value for conversion; normalize_chat removes it before upstream.
            result = await LiteLLMMessagesToCompletionTransformationHandler.async_anthropic_messages_handler(
                **params, _skip_mcp_handler=True, **common)
            protocol = "messages-to-chat"
        else:
            from litellm.responses.litellm_completion_transformation.handler import LiteLLMCompletionTransformationHandler
            optional = {k: v for k, v in body.items() if k not in {"model", "input", "stream", "client_metadata"}}
            result = await LiteLLMCompletionTransformationHandler().response_api_handler(
                model=body["model"], input=body["input"], responses_api_request=optional,
                _is_async=True, stream=streaming, _skip_mcp_handler=True, **common)
            protocol = "responses-to-chat"
        self.save(call + "-translation.json", {"bridge": protocol, "real_upstream_request": False,
            "model": body["model"], "at": now()})
        if not streaming:
            obj = result.model_dump(mode="json", exclude_none=True) if hasattr(result, "model_dump") else dict(result)
            self.save(call + "-translated.json", obj)
            return web.json_response(obj)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        parts = []
        try:
            async for event in result:
                if isinstance(event, bytes):
                    data = event
                elif isinstance(event, str):
                    data = event.encode()
                else:
                    obj = event.model_dump(mode="json", exclude_none=True) if hasattr(event, "model_dump") else event
                    data = ("event: " + obj.get("type", "message") + "\ndata: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode()
                parts.append(data)
                await response.write(data)
        finally:
            self.save(call + "-translated.sse", b"".join(parts).decode(errors="replace"))
        await response.write_eof()
        return response

    async def native(self, request, body, call, started):
        body, omitted = normalize_chat(body)
        self.save(call + "-request.json", body)
        self.save(call + "-normalization.json", {"omitted_cli_generation_fields": omitted,
            "policy": "identical upstream model defaults; no added token/turn/tool/spend limits"})
        # A DONE marker or TCP EOF is not proof of a completed model turn.
        # Buffer one response until its finish reason and tool arguments pass
        # validation. No synthetic normal completion can then escape to a CLI.
        streaming = bool(body.get('stream'))
        provider_streaming = streaming
        deadline = self.settings.get('solver_deadline_epoch', time.time() + 7199)
        retry_delay = self.settings.get('retry_initial_seconds', 2.0)
        summary = {'protocol': 'validated_chat_proxy', 'real_upstream_request': False,
                   'model': body['model'], 'client': self.settings['client'],
                   'started_at': now(), 'attempt_count': 0, 'retry_wait_seconds': 0.0,
                   'validation_passed': False, 'per_case_request_serialization': False}
        self.save(call + '-metrics.json', summary)
        base = self.settings['base_url'].rstrip('/')
        alternate = base[:-3] if base.endswith('/v1') else base + '/v1'
        bases = list(dict.fromkeys([base, alternate]))
        resolver = PinnedResolver(self.settings['resolved_host'], self.settings['resolved_ips'])
        async with ClientSession(trust_env=False, connector=TCPConnector(resolver=resolver)) as session:
            while time.time() < deadline:
                attempt = summary['attempt_count'] + 1
                summary['attempt_count'] = attempt
                name = call + f'-attempt-{attempt:04d}'
                outgoing = json.loads(json.dumps(body))
                outgoing['stream'] = provider_streaming
                if not provider_streaming:
                    outgoing.pop('stream_options', None)
                self.save(name + '-request.json', outgoing)
                attempt_start, first, parts = time.monotonic(), None, []
                artifact = name + ('-upstream.sse' if provider_streaming else '-upstream.json')
                metrics = {'protocol': 'chat_completions', 'real_upstream_request': True,
                    'model': body['model'], 'client': self.settings['client'], 'started_at': now(),
                    'status': None, 'attempts': [], 'error_type': None, 'error_direction': None,
                    'error_stage': None, 'usage': None, 'stream_error': None,
                    'upstream_stream_completed': False, 'validation_passed': False,
                    'provider_streaming': provider_streaming, 'retry_index': attempt - 1,
                    'per_case_request_serialization': False, 'local_queue_sec': 0,
                    'image_evidence': image_evidence(outgoing)}
                self.save(name + '-metrics.json', metrics)
                completion, fatal_status, retry_after = None, None, None
                try:
                    remaining = deadline - time.time()
                    timeout = ClientTimeout(total=remaining, connect=min(30, remaining), sock_read=min(600, remaining))
                    for index, prefix in enumerate(bases):
                        url = prefix + '/chat/completions'
                        async with session.post(url, json=outgoing,
                                headers={'Authorization': 'Bearer ' + self.settings['api_key'],
                                         'Content-Type': 'application/json'},
                                timeout=timeout, allow_redirects=False) as upstream:
                            metrics['status'] = upstream.status
                            metrics['attempts'].append({'url': url, 'status': upstream.status})
                            if upstream.status in (404, 405) and index + 1 < len(bases):
                                self.save(name + f'-route-{index}.json', await upstream.text())
                                continue
                            retry_after = upstream.headers.get('Retry-After')
                            checkpoint = 0.0
                            async for chunk in upstream.content.iter_any():
                                first = first or time.monotonic()
                                parts.append(chunk)
                                if time.monotonic() - checkpoint >= 2:
                                    checkpoint = time.monotonic()
                                    self.save(artifact, b''.join(parts).decode(errors='replace'))
                                    self.save(name + '-metrics.json', {**metrics,
                                        'first_byte_sec': first - attempt_start,
                                        'wall_sec': time.monotonic() - attempt_start})
                            raw = b''.join(parts).decode(errors='replace')
                            if upstream.status != 200:
                                if upstream.status not in (408, 409, 425, 429) and upstream.status < 500:
                                    fatal_status = upstream.status
                                raise InvalidProviderResponse('upstream_http_error', {'status': upstream.status})
                            completion = validate_response(raw, provider_streaming, expected_model=body['model'])
                            metrics.update(validation_passed=True, upstream_stream_completed=True)
                            break
                except InvalidProviderResponse as exc:
                    metrics.update(error_type='InvalidProviderResponse', error_direction='upstream',
                                   error_stage='response_validation', validation_error=exc.category,
                                   validation_details=exc.details)
                    if exc.category == 'model_identity_mismatch':
                        fatal_status = 409
                except Exception as exc:
                    metrics.update(error_type=type(exc).__name__, error_direction='upstream', error_stage='upstream_read')
                finally:
                    raw = b''.join(parts).decode(errors='replace')
                    usage, error = usage_and_error(raw)
                    metrics.update(finished_at=now(), wall_sec=time.monotonic() - attempt_start,
                                   first_byte_sec=first - attempt_start if first else None,
                                   usage=usage or None, stream_error=error)
                    self.save(artifact, raw)
                    self.save(name + '-metrics.json', metrics)
                    summary.update(last_attempt_artifact=name + '-metrics.json', finished_at=now(),
                                   wall_sec=time.monotonic() - started)
                    self.save(call + '-metrics.json', summary)
                if completion:
                    summary.update(validation_passed=True, provider_streaming=provider_streaming,
                                   finished_at=now(), wall_sec=time.monotonic() - started)
                    self.save(call + '-metrics.json', summary)
                    if streaming:
                        return web.Response(text=completion_as_sse(completion), content_type='text/event-stream')
                    return web.json_response(completion)
                if fatal_status:
                    return web.json_response({'error': {'type': 'upstream_response_invalid',
                        'code': metrics.get('validation_error', 'upstream_request_failed'),
                        'message': 'Provider response failed validation; no completed model turn was delivered.'}},
                        status=fatal_status)
                # Retry the identical request. Real-context probes show that
                # nonstreaming requests can hit the provider's 60-second edge
                # timeout; changing transport is not a reliable recovery.
                delay = min(30.0, retry_delay, max(0.0, deadline - time.time()))
                if retry_after:
                    try:
                        delay = min(max(delay, float(retry_after)), max(0.0, deadline - time.time()))
                    except ValueError:
                        pass
                if delay:
                    import asyncio
                    await asyncio.sleep(delay)
                summary['retry_wait_seconds'] += delay
                retry_delay = min(30.0, max(2.0, retry_delay * 2))
        summary.update(finished_at=now(), wall_sec=time.monotonic() - started,
                       error_type='ProviderRecoveryDeadlineExceeded')
        self.save(call + '-metrics.json', summary)
        return web.json_response({'error': {'type': 'provider_recovery_deadline_exceeded',
            'message': 'No complete provider response was received before the solver deadline.'}}, status=504)


def main():
    settings = json.loads(sys.stdin.readline())
    gateway = Gateway(settings)
    app = web.Application(client_max_size=128 * 1024 * 1024)
    app.router.add_route("*", "/{tail:.*}", gateway.handle)
    web.run_app(app, host="127.0.0.1", port=8765, access_log=None, print=None)


if __name__ == "__main__":
    main()
