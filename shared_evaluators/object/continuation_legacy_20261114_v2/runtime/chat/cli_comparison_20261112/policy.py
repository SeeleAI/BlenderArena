"""Case concurrency reacts to provider failures, not normal client closes."""
from __future__ import annotations

import time


CONTENT_CODES = {"content_policy_violation", "invalid_image", "image_parse_error"}
TRANSIENT_STATUSES = {408, 500, 502, 503, 504, 520, 522, 524}


def classify(metric):
    error = metric.get("stream_error") or {}
    code = str(error.get("code", "")) if isinstance(error, dict) else str(error)
    status = metric.get("status")
    if code in CONTENT_CODES:
        return "content_policy"
    if status == 429 or any(word in code.lower() for word in ("rate_limit", "capacity", "overloaded")):
        return "capacity"
    if status in TRANSIENT_STATUSES:
        return "transport"
    if metric.get("error_direction") == "downstream":
        return "client_close"
    if metric.get('error_type') == 'InvalidProviderResponse' and status == 200:
        return 'protocol'
    if status == 200 and metric.get("upstream_stream_completed") and metric.get("usage"):
        return "completed"
    if metric.get("error_type"):
        return "transport"
    if error:
        return "provider_error"
    return "completed" if metric.get("finished_at") else "in_flight"


def external_cases(records, own_prefix, model):
    """Count other running Harbor cases, including other comparison studies."""
    external, same_model, own = [], [], []
    spellings = {model.lower(), model.lower().replace('.', '-')}
    for record in records:
        name, status = record['Names'], record['Status']
        if '(Paused)' in status or 'harbor-docker-egress' in name:
            continue
        if '__' not in name or not name.endswith('-main-1'):
            continue
        if name.startswith(own_prefix):
            own.append(name)
            continue
        external.append(name)
        if any(spelling in name.lower() for spelling in spellings):
            same_model.append(name)
    return {'external_harbor_main_containers': len(external), 'external_names': external,
            'external_same_model_main_containers': len(same_model),
            'external_same_model_names': same_model, 'own_main_names': own}


def dispatch_limit(model_limit, external_count, external_model_count, global_ceiling=24):
    """The model limit includes earlier studies, rather than granting each a fresh quota."""
    return max(0, min(model_limit - external_model_count, global_ceiling - external_count))


class ConcurrencyPolicy:
    def __init__(self, initial=4, fallback=2):
        self.initial = initial
        self.fallback = fallback
        self.limit = initial
        self.recent_transport = []
        self.cooldown_until = 0.0
        self.events = []
        self.seen = set()

    def observe(self, metric, *, at=None):
        if not metric.get("finished_at"):
            return None
        identity = metric.get("artifact") or (metric.get("started_at"), metric.get("model"), metric.get("client"))
        if identity in self.seen:
            return None
        self.seen.add(identity)
        timestamp = time.time() if at is None else at
        category = classify(metric)
        if category == "transport":
            self.recent_transport.append(timestamp)
        self.recent_transport = [t for t in self.recent_transport if t >= timestamp - 300]
        # A successful request never refreshes a cooldown after an earlier
        # error. Only the current failing request can trigger a decision.
        trigger = category == "capacity" or category == "transport" and len(self.recent_transport) >= 2
        if trigger:
            self.limit = self.fallback
            self.cooldown_until = timestamp + 60
            self.events.append({"at_epoch": timestamp, "category": category, "model": metric.get("model"),
                "status": metric.get("status"), "error_type": metric.get("error_type"),
                "error_direction": metric.get("error_direction"), "case_limit": self.limit,
                "decision": "cooldown_60s_then_fallback_case_concurrency"})
        return category
