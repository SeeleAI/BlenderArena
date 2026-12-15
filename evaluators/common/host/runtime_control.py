"""Shared Harbor admission, small subnet allocation, and failure backoff.

This module runs on the host. It never changes Docker's daemon configuration
or an existing network, and contains no model credentials or benchmark data.
"""
from __future__ import annotations

import contextlib
import fcntl
import ipaddress
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

DEFAULT_POLICY = Path(__file__).parent / "configs/host-runtime.json"


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def command(args):
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=25).stdout


def process_identity(pid=None):
    try:
        pid = os.getpid() if pid is None else int(pid)
        parts = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].split()
        return None if parts[0] == "Z" else parts[19]
    except (OSError, ValueError, IndexError, TypeError):
        return None


def case_snapshot():
    rows = []
    for line in command(["docker", "ps", "--format", "{{.ID}}\t{{.Names}}\t{{.Status}}"]).splitlines():
        identifier, name, status = line.split("\t", 2)
        if "__" in name and name.endswith("-main-1") and "Paused" not in status:
            rows.append({"id": identifier, "name": name})
    return rows


def network_snapshot():
    for _ in range(4):
        ids = command(["docker", "network", "ls", "-q"]).split()
        if not ids:
            return []
        result = subprocess.run(["docker", "network", "inspect", *ids], capture_output=True, text=True, timeout=25)
        if result.returncode == 0:
            return json.loads(result.stdout)
        if "not found" not in result.stderr:
            raise RuntimeError("Cannot inspect Docker network allocation")
    raise RuntimeError("Docker network snapshot changed repeatedly; retry allocation later")


def route_subnets():
    values = json.loads(command(["ip", "-j", "-4", "route", "show", "table", "all"]))
    return [ipaddress.ip_network(x["dst"], strict=False) for x in values if x.get("dst") not in (None, "default")]


class HostControl:
    def __init__(self, policy=DEFAULT_POLICY):
        self.policy_path = Path(policy)
        self.config = json.loads(self.policy_path.read_text())
        self.root = Path(self.config["state_directory"]).expanduser()
        self.root.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def locked(self):
        with (self.root / "allocation.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = self.root / "allocations.json"
            state = json.loads(path.read_text()) if path.exists() else {"cases": {}, "networks": {}}
            yield state
            write_json(path, state)

    @staticmethod
    def live(row):
        return process_identity(row["pid"]) == row["process_start"]

    def acquire_case(self, owner, prefix):
        with self.locked() as state:
            state["cases"] = {k: v for k, v in state["cases"].items() if self.live(v)}
            running = case_snapshot()
            unleased = [x for x in running if not any(x["name"].startswith(r["prefix"]) for r in state["cases"].values())]
            occupied = len(unleased) + len(state["cases"])
            if occupied >= self.config["max_active_cases"]:
                return None
            key = uuid.uuid4().hex
            state["cases"][key] = {"owner": owner, "prefix": prefix, "pid": os.getpid(),
                "process_start": process_identity(), "created_at_epoch": time.time()}
            return key

    def release_case(self, key):
        with self.locked() as state:
            state["cases"].pop(key, None)

    def allocate_network(self, session, directory, role="solver"):
        with self.locked() as state:
            networks = network_snapshot()
            actual = [ipaddress.ip_network(c["Subnet"]) for n in networks
                      for c in (n.get("IPAM", {}).get("Config") or []) if c.get("Subnet") and ":" not in c["Subnet"]]
            state["networks"] = {k: v for k, v in state["networks"].items()
                if self.live(v) or any(ipaddress.ip_network(v["subnet"]).overlaps(n) for n in actual)}
            key = f"{session}:{Path(directory).resolve()}"
            row = state["networks"].get(key)
            if row is None:
                count = sum(v["role"] == role for v in state["networks"].values())
                if count >= self.config["network_slots"][role]:
                    raise RuntimeError("Shared Harbor network slots exhausted for " + role)
                pool = ipaddress.ip_network(self.config["subnet_pool"])
                used = actual + route_subnets() + [ipaddress.ip_network(v["subnet"]) for v in state["networks"].values()]
                subnet = next((s for s in pool.subnets(new_prefix=self.config["subnet_prefix"])
                               if not any(s.overlaps(n) for n in used if n.version == 4)), None)
                if subnet is None:
                    raise RuntimeError("No non-overlapping Harbor subnet available")
                row = {"session": session, "subnet": str(subnet), "role": role,
                    "pid": os.getpid(), "process_start": process_identity(), "created_at_epoch": time.time()}
                state["networks"][key] = row
            overlay = self.root / "compose" / (uuid.uuid5(uuid.NAMESPACE_URL, key).hex + ".json")
            write_json(overlay, {"networks": {"default": {"ipam": {"config": [{"subnet": row["subnet"]}]}}}})
            return key, overlay, row["subnet"]

    def release_network(self, key):
        with self.locked() as state:
            row = state["networks"].get(key)
            if row is None:
                return
            subnet = ipaddress.ip_network(row["subnet"])
            remains = any(subnet.overlaps(ipaddress.ip_network(c["Subnet"])) for n in network_snapshot()
                for c in (n.get("IPAM", {}).get("Config") or []) if c.get("Subnet") and ":" not in c["Subnet"])
            if not remains:
                state["networks"].pop(key)


class FailureLadder:
    def __init__(self, levels=(15, 12, 8, 5), cooldown=60, window=120, failures=2):
        self.levels, self.index = tuple(levels), 0
        self.cooldown, self.window, self.failures = cooldown, window, failures
        self.cooldown_until, self.transport, self.seen, self.events = 0, [], set(), []

    @property
    def limit(self):
        return self.levels[self.index]

    def observe(self, metric, at=None):
        if not metric.get("finished_at"):
            return
        identity = metric.get("artifact") or (metric.get("started_at"), metric.get("model"), metric.get("client"))
        if identity in self.seen:
            return
        self.seen.add(identity)
        status, error = metric.get("status"), metric.get("error_type")
        stream = metric.get("stream_error") or {}
        code = str(stream.get("code", "")) if isinstance(stream, dict) else str(stream)
        if metric.get("error_direction") == "downstream" or error == "InvalidProviderResponse" or code in {"invalid_image", "image_parse_error", "content_policy_violation"}:
            return
        capacity = status == 429 or any(s in code.lower() for s in ("rate_limit", "capacity", "overloaded"))
        transport = status in {408, 500, 502, 503, 504, 520, 522, 524} or bool(error)
        if not capacity and not transport:
            return
        at = time.time() if at is None else at
        if at < self.cooldown_until:
            return
        self.transport = [t for t in self.transport if t >= at - self.window]
        if transport:
            self.transport.append(at)
        if not capacity and len(self.transport) < self.failures:
            return
        previous = self.limit
        self.index = min(self.index + 1, len(self.levels) - 1)
        self.cooldown_until, self.transport = at + self.cooldown, []
        self.events.append({"at_epoch": at, "reason": "provider_capacity" if capacity else "repeated_transport_failure",
            "previous_limit": previous, "new_limit": self.limit, "http_status": status,
            "error_type": error, "cooldown_seconds": self.cooldown, "active_cases_interrupted": False})


# Only the continuation process sets these callbacks. Existing interpreters
# and environments retain their original implementation and configuration.
STOP_BARRIER = None
ENVIRONMENTS = {}


def install_environment_default():
    """Also cover nested image judges which use Harbor's default Docker type."""
    import harbor.environments.factory as factory
    from harbor.models.environment_type import EnvironmentType
    factory._ENVIRONMENT_REGISTRY[EnvironmentType.DOCKER] = factory._EnvEntry("runtime_control", "PooledDockerEnvironment", None)


from harbor.environments.docker.docker import DockerEnvironment


class PooledDockerEnvironment(DockerEnvironment):
    """Use directly through Harbor environment.import_path in future jobs."""
    def __init__(self, *args, host_policy=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._host_control = HostControl(host_policy or os.environ.get("HARBOR_HOST_POLICY", DEFAULT_POLICY))
        role = "verifier" if "verifier" in self.session_id or self.environment_name == "judge-task" else "solver"
        self._network_key, overlay, self._allocated_subnet = self._host_control.allocate_network(self.session_id, self.environment_dir, role)
        self.extra_docker_compose_paths.append(overlay)
        ENVIRONMENTS[self.session_id] = self

    async def stop(self, delete):
        if STOP_BARRIER is not None:
            await STOP_BARRIER(self)
        await super().stop(delete=delete)
        await __import__("asyncio").to_thread(self._host_control.release_network, self._network_key)
        ENVIRONMENTS.pop(self.session_id, None)
