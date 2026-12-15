#!/usr/bin/env python3
"""Audit BlenderArena's Harbor runs for non-time model budgets.

The benchmark policy is intentionally simple: Harbor may stop a trial because
of a lifecycle timeout, but the benchmark configuration must not add a token,
turn, iteration, tool-call, thinking-token, or spend budget.  Provider account
quotas and model context windows are outside Harbor and cannot be removed by
this checker.

This checker scans task TOML files, saved Harbor job JSON files, and (when
called from ``run.py``) the current process environment for explicit caps.  It
does not inspect evaluator code, where names such as ``max_relative_motion``
are legitimate scoring fields.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Iterable


ROOT = Path(__file__).resolve().parents[1]

# ``max_timeout_sec`` is deliberately absent: it is a lifecycle timeout and is
# allowed by the time-only policy.  These names are normalized before matching
# so both ``max_turns`` and ``max-turns`` are caught.
FORBIDDEN_OPTION_KEYS = frozenset(
    {
        "maxtokens",
        "maxoutputtokens",
        "maxturns",
        "maxiterations",
        "maxiteration",
        "maxepisodes",
        "maxsteps",
        "maxtoolcalls",
        "maxactions",
        "maxbudgetusd",
        "maxbudget",
        "maxbudgetpertask",
        "budgetpertask",
        "maxcostusd",
        "costlimit",
        "maxthinkingtokens",
        "tokenbudget",
        "toolbudget",
        "turnbudget",
        "iterationbudget",
        "budgetusd",
        "budget",
        "costbudget",
        "maxspend",
        "spendlimit",
        "outputtokenlimit",
        "turnlimit",
        "iterationlimit",
        "toolcalllimit",
    }
)

# These are known harness environment variables that turn into explicit
# limits.  A provider may have other private variables; those must be audited
# when that adapter is introduced.
KNOWN_CAP_ENV_KEYS = frozenset(
    {
        "CLAUDE_CODE_MAX_TURNS",
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
        "MAX_THINKING_TOKENS",
        "OPENHANDS_MAX_ITERATIONS",
        "OPENHANDS_MAX_TURNS",
        "MAX_ITERATIONS",
        "MAX_BUDGET_PER_TASK",
        "GOOSE_MAX_TOKENS",
        "TRAE_MAX_STEPS",
        "TRAE_MAX_TOKENS",
    }
)

TOOL_POLICY_KEYS = frozenset(
    {"disablewebsearch", "websearch", "allowedtools", "disallowedtools"}
)


def normalize_key(value: object) -> str:
    return re.sub(r"[-_]", "", str(value)).lower()


def walk_keys(value: Any, path: str = "") -> Iterable[tuple[str, str, Any]]:
    """Yield ``(path, key, value)`` for every mapping key below *value*."""
    if isinstance(value, dict):
        for key, child in value.items():
            current = f"{path}.{key}" if path else str(key)
            yield current, str(key), child
            yield from walk_keys(child, current)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from walk_keys(child, f"{path}[{index}]")


def explicit_caps(value: Any, prefix: str = "") -> list[dict[str, Any]]:
    hits = []
    for path, key, child in walk_keys(value, prefix):
        if normalize_key(key) in FORBIDDEN_OPTION_KEYS:
            hits.append({"path": path, "key": key, "value": child})
    return hits


def tool_policy_overrides(value: Any, prefix: str = "") -> list[dict[str, Any]]:
    hits = []
    for path, key, child in walk_keys(value, prefix):
        normalized = normalize_key(key)
        if normalized in TOOL_POLICY_KEYS and child not in (None, False, "", []):
            hits.append({"path": path, "key": key, "value": child})
    return hits


def is_cap_env_key(key: str) -> bool:
    if key in KNOWN_CAP_ENV_KEYS:
        return True
    normalized = normalize_key(key)
    # Catch common custom harness spellings without classifying context-window
    # metadata (for example KIMI_MODEL_MAX_CONTEXT_SIZE) as a benchmark cap.
    if normalized in {
        "maxturns",
        "maxiterations",
        "maxepisodes",
        "maxsteps",
        "maxtoolcalls",
        "maxactions",
        "maxtokens",
        "maxoutputtokens",
        "maxthinkingtokens",
        "maxbudgetusd",
        "maxbudgetpertask",
        "maxcostusd",
        "maxspend",
        "spendlimit",
        "tokenbudget",
        "toolbudget",
    }:
        return True
    return normalized.endswith(
        (
            "maxturns",
            "maxiterations",
            "maxepisodes",
            "maxsteps",
            "maxtoolcalls",
            "maxactions",
            "maxtokens",
            "maxoutputtokens",
            "maxthinkingtokens",
            "maxbudgetusd",
            "maxspend",
            "spendlimit",
            "tokenbudget",
            "toolbudget",
        )
    )


def _unique_values(values: Iterable[Any]) -> list[Any]:
    result = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def task_audit(root: Path) -> dict[str, Any]:
    task_files = sorted((root / "tasks").glob("*/task.toml"))
    agent_timeouts = []
    verifier_timeouts = []
    build_timeouts = []
    agent_network_modes = []
    verifier_network_modes = []
    cpus = []
    memory_mb = []
    storage_mb = []
    caps = []
    for path in task_files:
        data = tomllib.loads(path.read_text())
        agent = data.get("agent", {})
        verifier = data.get("verifier", {})
        environment = data.get("environment", {})
        agent_timeouts.append(agent.get("timeout_sec"))
        verifier_timeouts.append(verifier.get("timeout_sec"))
        build_timeouts.append(environment.get("build_timeout_sec"))
        agent_network_modes.append(agent.get("network_mode"))
        verifier_network_modes.append(verifier.get("network_mode"))
        cpus.append(environment.get("cpus"))
        memory_mb.append(environment.get("memory_mb"))
        storage_mb.append(environment.get("storage_mb"))
        # Only policy-bearing sections are scanned.  Evaluator source is not
        # part of a task TOML and is intentionally outside this audit.
        hits = explicit_caps(
            {"agent": agent, "verifier": verifier, "environment": environment}
        )
        for hit in hits:
            caps.append({"file": str(path), **hit})
        for section_name, section in (
            ("agent", agent),
            ("verifier", verifier),
            ("environment", environment),
        ):
            for hit in configured_env_caps(section.get("env"), section_name):
                caps.append({"file": str(path), **hit})

    return {
        "task_count": len(task_files),
        "agent_timeout_sec": _unique_values(agent_timeouts),
        "verifier_timeout_sec": _unique_values(verifier_timeouts),
        "environment_build_timeout_sec": _unique_values(build_timeouts),
        "agent_network_mode": _unique_values(agent_network_modes),
        "verifier_network_mode": _unique_values(verifier_network_modes),
        "cpus": _unique_values(cpus),
        "memory_mb": _unique_values(memory_mb),
        "storage_mb": _unique_values(storage_mb),
        "explicit_caps": caps,
    }


def config_audit(paths: Iterable[Path]) -> dict[str, Any]:
    jobs = []
    caps = []
    tool_policies = []
    for path in paths:
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            jobs.append({"file": str(path), "parse_error": str(exc)})
            continue
        agents = data.get("agents", [])
        for index, agent in enumerate(agents):
            prefix = f"agents[{index}]"
            for hit in explicit_caps(agent, prefix):
                caps.append({"file": str(path), **hit})
            for hit in configured_env_caps(agent.get("env"), prefix):
                caps.append({"file": str(path), **hit})
            for hit in tool_policy_overrides(agent, prefix):
                tool_policies.append({"file": str(path), **hit})
        # A manually authored config can also put a cap in a custom environment
        # or user-agent block.  Scan these config-level agent inputs as well.
        for section_name in ("user_agent",):
            if data.get(section_name) is not None:
                for hit in explicit_caps(data[section_name], section_name):
                    caps.append({"file": str(path), **hit})
                for hit in configured_env_caps(
                    data[section_name].get("env"), section_name
                ):
                    caps.append({"file": str(path), **hit})
        retry = data.get("retry") or {}
        jobs.append(
            {
                "file": str(path),
                "job_name": data.get("job_name"),
                "n_attempts": data.get("n_attempts", 1),
                "n_concurrent_trials": data.get("n_concurrent_trials", 4),
                "max_retries": retry.get("max_retries", 0),
                "agent_count": len(agents),
            }
        )
    return {"jobs": jobs, "explicit_caps": caps, "tool_policy_overrides": tool_policies}


def host_environment_audit() -> dict[str, Any]:
    return {
        "explicit_cap_keys": sorted(key for key in os.environ if is_cap_env_key(key)),
        "note": "Only names are reported; values are never written to the audit report.",
    }


def configured_env_caps(value: Any, prefix: str) -> list[dict[str, Any]]:
    if not isinstance(value, dict):
        return []
    return [
        {"path": f"{prefix}.env.{key}", "key": key, "value": "<configured>"}
        for key in value
        if is_cap_env_key(str(key))
    ]


def harbor_info() -> dict[str, Any]:
    try:
        harbor_version = version("harbor")
    except PackageNotFoundError:
        harbor_version = None
    # BaseAgent is imported lazily so the checker remains useful with the
    # system Python before the project virtualenv is installed.
    setup_timeout = 360.0
    try:
        from harbor.agents.base import BaseAgent

        setup_timeout = BaseAgent.DEFAULT_SETUP_TIMEOUT_SEC
    except (ImportError, AttributeError):
        pass
    return {
        "version": harbor_version,
        "default_base_agent_setup_timeout_sec": setup_timeout,
    }


def audit(
    root: Path = ROOT,
    config_paths: Iterable[Path] | None = None,
    *,
    include_host_environment: bool = True,
) -> dict[str, Any]:
    root = root.resolve()
    if config_paths is None:
        config_paths = sorted((root / "configs").glob("*.json"))
    config_paths = [Path(path).resolve() for path in config_paths]
    tasks = task_audit(root)
    configs = config_audit(config_paths)
    host = host_environment_audit() if include_host_environment else {"explicit_cap_keys": []}
    explicit = [*tasks["explicit_caps"], *configs["explicit_caps"]]
    host_caps = host["explicit_cap_keys"]
    return {
        "policy": "time_only_model_budget_v1",
        "policy_description": (
            "Benchmark configuration may impose lifecycle timeouts, but no "
            "token, turn, iteration, tool-call, thinking-token, or spend budget."
        ),
        "passed": not explicit and not host_caps,
        "harbor": harbor_info(),
        "tasks": tasks,
        "configs": configs,
        "host_environment": host,
        "violations": {
            "explicit_agent_caps": explicit,
            "host_environment_caps": host_caps,
        },
        "interpretation": {
            "scheduler_controls": (
                "n_attempts, retry.max_retries, and n_concurrent_trials affect "
                "repetition/recovery/scheduling; they are not per-trial model quotas."
            ),
            "container_resources": (
                "cpus, memory_mb, and storage_mb are sandbox resource ceilings, "
                "not token or tool-call budgets."
            ),
            "provider_limits": (
                "API account quota, rate limits, context windows, and a provider's "
                "single-response output limit remain outside Harbor."
            ),
            "tool_policy_overrides": (
                "tool_policy_overrides are reported separately because disabling a "
                "native tool is different from limiting its call count."
            ),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--config", action="append", type=Path, dest="configs")
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--no-host-environment",
        action="store_true",
        help="Do not inspect the current process environment for known cap variables",
    )
    args = parser.parse_args()
    report = audit(
        args.root,
        args.configs,
        include_host_environment=not args.no_host_environment,
    )
    output = args.output or args.root / "validation" / "limits_validation.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
