"""Summarize real upstream calls without counting translated copies twice."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from .common import write_json


def wire_usage(path: Path) -> dict:
    raw = path.read_text(errors='replace')
    candidates = [raw] if not raw.lstrip().startswith(('event:', 'data:')) else [
        line[5:].strip() for line in raw.splitlines() if line.startswith('data:')]
    result = {}
    for value in candidates:
        try:
            event = json.loads(value)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        # Messages: message_start contains input/cache usage and message_delta
        # contains cumulative output usage. Update fields; never add deltas.
        for owner in (event, event.get('response'), event.get('message')):
            if isinstance(owner, dict) and isinstance(owner.get('usage'), dict):
                result.update(owner['usage'])
    return result


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower), 3)


def build_report(root: Path, revision: str) -> dict:
    root = Path(root)
    status = json.loads((root / ('STATUS-' + revision + '.json')).read_text())
    rows = []
    all_calls = []
    for row in status['cases']:
        trial = Path(row['trial_dir']) if row.get('trial_dir') else None
        calls = []
        for metrics in row.get('provider_calls', []):
            if metrics.get('translated'):
                continue
            calls.append(dict(metrics))
        if trial:
            provider = trial / 'agent/provider'
            calls = []
            for request_path in sorted(provider.glob('*-request.json')):
                request_body = json.loads(request_path.read_text())
                # A converted Responses request has a matching native Chat
                # request. Count only the latter, including interrupted ones.
                if row['protocol'] == 'chat_completions' and 'messages' not in request_body:
                    continue
                name = request_path.name.removesuffix('-request.json')
                path = provider / (name + '-metrics.json')
                metrics = json.loads(path.read_text()) if path.exists() else {
                    'protocol': row['protocol'], 'model': row['model'], 'translated': False,
                    'status': None, 'http_status_not_recorded': True}
                wire = next(iter(provider.glob(name + '-upstream.*')), None)
                error_path = provider / (name + '-error.json')
                error = json.loads(error_path.read_text()) if error_path.exists() else None
                calls.append({**metrics, 'call_id': name,
                    'diagnostic_error': error,
                    'usage_as_reported_by_upstream': wire_usage(wire) if wire else {},
                    'upstream_response_artifact_present': wire is not None})
        duration = None
        if trial and (trial / 'result.json').exists():
            result = json.loads((trial / 'result.json').read_text())
            if result.get('started_at') and result.get('finished_at'):
                duration = round((datetime.fromisoformat(result['finished_at']) -
                                  datetime.fromisoformat(result['started_at'])).total_seconds(), 3)
        successful = sum(isinstance(call.get('status'), int) and 200 <= call['status'] < 300 for call in calls)
        rows.append({k: v for k, v in row.items() if k != 'provider_calls'} | {
            'wall_sec_including_harbor_environment': duration,
            'real_upstream_calls': calls, 'upstream_http_successes': successful,
            'upstream_http_calls': len(calls),
            'upstream_status_counts': dict(Counter(str(call.get('status')) for call in calls)),
            'first_byte_p50_sec': percentile([c['first_byte_sec'] for c in calls if c.get('first_byte_sec') is not None], .5),
            'first_byte_p95_sec': percentile([c['first_byte_sec'] for c in calls if c.get('first_byte_sec') is not None], .95)})
        all_calls.extend(calls)
    run_path = root / ('RUN-' + revision + '.json')
    run = json.loads(run_path.read_text()) if run_path.exists() else {}
    report = {'updated_at': status['updated_at'], 'phase': status['phase'], 'revision': revision,
        'concurrency': run.get('concurrency'), 'repeat_per_model': run.get('repeat_per_model', 1),
        'counts': status['counts'], 'cases': rows,
        'real_upstream_calls': len(all_calls),
        'upstream_status_counts': dict(Counter(str(c.get('status')) for c in all_calls)),
        'client_input_tokens_known_total': sum(r.get('input_tokens') or 0 for r in rows),
        'client_output_tokens_known_total': sum(r.get('output_tokens') or 0 for r in rows),
        'client_usage_missing_trials': sum(r.get('input_tokens') is None for r in rows),
        'synthetic_task_only': True, 'formal_benchmark_score': False,
        'sustained_capacity_or_max_concurrency_established': False,
        'converted_and_native_usage_not_added_together': True,
        'provider_billed_cost_known': False}
    write_json(root / ('REPORT-' + revision + '.json'), report)
    lines = [f'# Real client check for the new interface: {revision}', '',
        f'Phase: {status["phase"]}. Global concurrency: {run.get("concurrency", "unknown")}.', '',
        'This round checks reads, tool calls, writes, and offline validation in public synthetic tasks only; it is not part of the formal benchmark.', '',
        '| Requested model | Client | Result | Input tokens | Output tokens | Cached input tokens | Wall time (sec) | Known HTTP successes / requests |',
        '| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |']
    for row in rows:
        value = lambda key: str(row.get(key)) if row.get(key) is not None else 'unknown'
        lines.append(f'| {row["model"]} | {row["client"]} | {row["status"]} | '
            f'{value("input_tokens")} | {value("output_tokens")} | {value("cached_input_tokens")} | '
            f'{value("wall_sec_including_harbor_environment")} | '
            f'{row["upstream_http_successes"]} / {row["upstream_http_calls"]} |')
    lines += ['', 'Input and output usage comes from the real clients; raw upstream usage is stored per request in the corresponding JSON report.'
        'Cached input is a category of input usage and is not added to the input total; protocol conversion events and native Chat responses are not counted twice.', '',
        'A request that is recorded without an HTTP status remains unknown; stream-tail disconnects are not removed from the request count, '
        'and missing usage is never treated as zero. Client totals represent only usage received by the client.', '',
        'This sample is insufficient to establish sustained concurrency capacity. Images, long context, and sustained load require separate validation.'
        'The provider billed cost is unknown; a client estimate is not a provider invoice.', '']
    (root / ('REPORT-' + revision + '.md')).write_text('\n'.join(lines))
    return report
