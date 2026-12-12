#!/usr/bin/env python3
"""Prepare, validate and run a paired 2-model x 2-CLI x 5-case x 2-repeat study."""
from __future__ import annotations

import argparse
import asyncio
import csv
import io
import json
import os
import random
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import time
import traceback
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

def _find_workspace_root():
    configured = os.environ.get("BLENDERArena_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    for parent in Path(__file__).resolve().parents:
        if (parent / "tasks").is_dir() and (parent / "shared_evaluators").is_dir():
            return parent
    return Path.cwd().resolve()


W = _find_workspace_root()
H = W / "benchmark/harbor"
PY = W / ".venv/bin/python"
sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(H), str(H / "scripts")]
from provider_lab.common import DEFAULT_SECRET, load_credentials, redact, scan_for_secret, sha, write_json
from provider_formal.validation import IMAGE_CHECK, tree, tree_digest
from cli_comparison_20261112 import MODELS, CLIENTS, TIMEOUT
from cli_comparison_20261112.policy import ConcurrencyPolicy, external_cases, dispatch_limit

DEFAULT = H / "experiments/cli-comparison-deepseek-qwen-5cases-2repeats-20261112-v3"
SOURCE_SELECTION = H / "experiments/provider-formal-animation70-remaining-20261112-astra-en/SELECTION.json"
BASE_IMAGE = "blenderarena-harbor:blender-5.1.2-deps-20261109-v1"
BRIDGE_IMAGE = "blenderarena-provider-lab:codex0166-claude21316-20261111-v5"
PACKAGE = Path(__file__).resolve().parent
MOTION_SOURCE = H / "evaluation_revisions/l008_motion_v22_20261111"
MOTION_VERSION = "retarget-v22-required-components-product-30deg-2026-11-11"


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (ValueError, OSError):
        return default


def image_id(tag):
    return subprocess.check_output(["docker", "image", "inspect", tag, "--format", "{{.Id}}"], text=True).strip()


def execute(command, log, timeout=1200):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as stream:
        result = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout, cwd=W)
    if result.returncode:
        raise RuntimeError("command failed; inspect " + str(log))


def clean_env():
    from audit_limits import is_cap_env_key
    result = os.environ.copy()
    for key in list(result):
        if key.startswith(("CODEX_", "CLAUDE_", "ANTHROPIC_", "OPENAI_", "HARBOR_")) or key == "CLAUDECODE" or is_cap_env_key(key):
            result.pop(key, None)
    result.update(PYTHONPATH=os.pathsep.join([str(H), str(H / "scripts")]),
        PYTHONDONTWRITEBYTECODE="1", LITELLM_LOCAL_MODEL_COST_MAP="true", LITELLM_TELEMETRY="false")
    return result




def guard(root, images=False):
    manifest = read(root / "SELECTION.json")
    if sha(H / "INDEX.json") != manifest["source_index_sha256"] or sha(H / "registry.json") != manifest["source_registry_sha256"]:
        raise ValueError("formal baseline changed; preserve evidence and stop")
    if sha(SOURCE_SELECTION) != manifest["source_selection_sha256"]:
        raise ValueError("English source selection changed")
    if tree(root / "runtime-image") != manifest["runtime_context_sha256"]:
        raise ValueError("runtime image context changed")
    if tree(root / "adapter/cli_comparison_20261112") != manifest["adapter_sha256"]:
        raise ValueError("frozen comparison adapter changed")
    if tree(root / "scoring-v22") != manifest["scoring_v22_sha256"]:
        raise ValueError("pinned v22 scoring revision changed")
    for entry in manifest["cases"]:
        if tree(entry["path"]) != entry["staged_tree_sha256"]:
            raise ValueError("staged public/private/evaluator changed: " + entry["case_id"])
        if entry["kind"] == "formal" and (tree(entry["formal_path"]) != entry["formal_tree_sha256"] or tree(entry["source_path"]) != entry["source_tree_sha256"]):
            raise ValueError("canonical formal/English task changed: " + entry["case_id"])
    if image_id(manifest["parent_image"]) != manifest["parent_image_id"] or image_id(manifest["bridge_image"]) != manifest["bridge_image_id"]:
        raise ValueError("parent or protocol image changed")
    if images:
        expected = read(root / "IMAGE_VALIDATION.json")
        if not expected or not expected.get("passed"):
            raise ValueError("images have not passed validation")
        if image_id(manifest["runtime_image"]) != expected["runtime_image_id"]:
            raise ValueError("runtime image changed")
        for entry in manifest["cases"]:
            if image_id(entry["image"]) != expected["cases"][entry["name"]]["image_id"]:
                raise ValueError("case image changed")
    return manifest


def build(args):
    manifest = guard(args.experiment)
    if (args.experiment / "IMAGE_VALIDATION.json").exists():
        raise FileExistsError("preserve prior image validation")
    execute(["docker", "build", "--network=none", "-t", manifest["runtime_image"], str(args.experiment / "runtime-image")], args.experiment / "validation/runtime-build.log")
    cases = {}
    for entry in manifest["cases"]:
        dest = args.experiment / "validation/images" / entry["name"]
        execute(["docker", "build", "--network=none", "-t", entry["image"], str(Path(entry["path"]) / "environment")], dest / "build.log")
        actual = image_id(entry["image"])
        execute(["docker", "run", "--rm", "--network=none", actual, "python3", "/opt/cli-public-check.py",
            "/app/public/" + entry["case_id"], "/opt/cli-public-hashes.json"], dest / "public-check.log", 90)
        cases[entry["name"]] = {"image_id": actual, "public_check_passed": True}
    write_json(args.experiment / "IMAGE_VALIDATION.json", {"passed": True, "created_at": now(), "runtime_image_id": image_id(manifest["runtime_image"]),
        "cases": cases, "build_network": "none", "credentials_in_build": False})
    print(json.dumps({"built": True, "images": len(cases)}), flush=True)


def agent_config(row):
    native = row["client"] == "codex"
    options = {"version": "0.166.0" if native else "2.1.316", "config": {}}
    if native:
        options["config"] = {"model": row["model"], "model_provider": "cli_comparison",
            "features": {"unified_exec": True}, "history": {"persistence": "save-all"}, "analytics": {"enabled": False},
            "model_providers": {"cli_comparison": {"name": "isolated-chat-comparison", "base_url": "http://127.0.0.1:8765/v1",
                "env_key": "HARBOR_CLI_LOCAL_TOKEN", "wire_api": "responses"}}}
    return {"import_path": "cli_comparison_20261112.agents:" + ("ComparisonCodex" if native else "ComparisonClaudeCode"),
        "model_name": row["model"], "skip_model_parsing": True, "model_api_key_name": "HARBOR_CLI_LOCAL_TOKEN",
        "model_api_format": "openai_responses" if native else "anthropic_messages",
        "base_url": "http://127.0.0.1:8765/v1" if native else "http://127.0.0.1:8765",
        "override_timeout_sec": TIMEOUT, "kwargs": options}


def trial_config(root, row, entry, revision, host):
    agent = agent_config(row)
    agent["extra_allowed_hosts"] = [host]
    if entry["kind"] == "smoke":
        agent["override_timeout_sec"] = 600
    return {"task": {"path": entry["path"]}, "trial_name": "ccmp-" + revision + "-" + row["run_id"],
        "trials_dir": str(root / "jobs" / revision), "agent": agent,
        "verifier": {"disable": True}, "environment": {"type": "docker", "delete": True}}


async def preflight(args):
    from harbor.models.trial.config import TrialConfig
    from audit_limits import explicit_caps
    manifest = guard(args.experiment, images=True)
    entries = {e["name"]: e for e in manifest["cases"]}
    rows = []
    host = urlsplit(manifest["upstream_base_url"]).hostname
    for row in manifest["attempts"]:
        cfg = trial_config(args.experiment, row, entries[row["case_name"]], "formal-v1", host)
        TrialConfig.model_validate(cfg)
        if explicit_caps(cfg):
            raise ValueError("unexpected non-time budget")
        rows.append({"run_id": row["run_id"], "model": row["model"], "client": row["client"], "passed": True})
    hits = []
    for e in manifest["cases"]:
        for p in Path(e["path"]).rglob("*"):
            if not p.is_file():
                continue
            if re.search(r"[\u3400-\u9fff]", p.name):
                hits.append(str(p))
            try:
                content = p.read_text()
            except UnicodeDecodeError:
                continue
            if re.search(r"[\u3400-\u9fff]", content):
                hits.append(str(p))
    credential = load_credentials(args.credentials)
    scan = scan_for_secret(args.experiment, credential["api_key"])
    report = {"passed": not hits and scan["passed"], "created_at": now(), "formal_config_count": len(rows),
        "configs": rows, "english_scan_hits": hits, "secret_scan": scan, "real_model_calls": 0,
        "manifest_sha256": sha(args.experiment / "SELECTION.json"), "runtime_version_pins_verified": True,
        "no_non_time_caps": True, "shared_cases_and_prompts": True}
    write_json(args.experiment / "PREFLIGHT.json", report)
    if not report["passed"]:
        raise ValueError("comparison preflight failed")
    print(json.dumps({"passed": True, "formal_attempts": len(rows), "real_model_calls": 0}), flush=True)


async def offline_controls(args):
    manifest = guard(args.experiment, images=True)
    if args.controls_source:
        previous = guard(args.controls_source, images=True)
        control = read(args.controls_source / "OFFLINE_EVALUATOR_REGRESSIONS.json", {})
        before = {e["case_id"]: e["staged_tree_sha256"] for e in previous["cases"] if e["kind"] == "formal"}
        after = {e["case_id"]: e["staged_tree_sha256"] for e in manifest["cases"] if e["kind"] == "formal"}
        if (before != after or previous["scoring_v22_sha256"] != manifest["scoring_v22_sha256"]
                or not control.get("passed") or control.get("manifest_sha256") != sha(args.controls_source / "SELECTION.json")):
            raise ValueError("cannot reuse controls for different scoring/assets")
        for row in control["controls"]:
            evaluated = read(row["result_path"], {})
            if evaluated.get("official_score") != row["score"] or evaluated.get("case_id") != row["case_id"]:
                raise ValueError("source control result changed")
        write_json(args.experiment / "OFFLINE_EVALUATOR_REGRESSIONS.json", {**control,
            "manifest_sha256": sha(args.experiment / "SELECTION.json"), "shared_from": str(args.controls_source),
            "source_report_sha256": sha(args.controls_source / "OFFLINE_EVALUATOR_REGRESSIONS.json"),
            "all_staged_task_hashes_equal": True, "all_scoring_hashes_equal": True,
            "new_model_calls": 0, "new_evaluator_runs": 0})
        print(json.dumps({"passed": True, "reused_controls": len(control["controls"]), "all_assets_and_scoring_equal": True}), flush=True)
        return
    output = args.experiment / "validation/offline-controls"
    if output.exists():
        raise FileExistsError("preserve prior oracle/no-op controls")
    output.mkdir()
    semaphore = asyncio.Semaphore(2)
    rows = []

    async def control(entry, kind):
        async with semaphore:
            trial = output / (entry["name"] + "--" + kind)
            candidate = trial / "artifacts/output"
            candidate.mkdir(parents=True)
            root = Path(entry["path"])
            if kind == "oracle":
                private = root / "tests/fixture" / entry["task"].split("-")[0] / entry["task"] / "private" / entry["case_id"]
                source = private / "reference/ground_truth.blend"
            else:
                source = root / "environment" / entry["public_directory"] / ("input/target_character.blend" if entry["task"] == "L0-3D-08" else "input/target_scene.blend")
            shutil.copy2(source, candidate / entry["outputs"][0])
            result = await asyncio.to_thread(offline_evaluate, args.experiment, entry, trial)
            score = result["official_score"]
            passed = score >= 0.99999 if kind == "oracle" else score <= 0.00001
            rows.append({"case_id": entry["case_id"], "kind": kind, "score": score, "passed": passed,
                "evaluator_version": result["evaluator_version"], "result_path": str(trial / "trusted-evaluation/evaluation.json")})
    await asyncio.gather(*(control(e, kind) for e in manifest["cases"] if e["kind"] == "formal" for kind in ["noop", "oracle"]))
    result = {"passed": all(r["passed"] for r in rows), "created_at": now(), "real_model_calls": 0, "controls": rows,
        "manifest_sha256": sha(args.experiment / "SELECTION.json")}
    write_json(args.experiment / "OFFLINE_EVALUATOR_REGRESSIONS.json", result)
    if not result["passed"]:
        raise ValueError("offline oracle/no-op calibration failed; no model calls permitted")
    print(json.dumps(result), flush=True)


def external_load(root):
    listing = subprocess.run(["docker", "ps", "--format", "{{json .}}"], capture_output=True, text=True, check=True)
    records = [json.loads(line) for line in listing.stdout.splitlines()]
    manifest = read(root / 'SELECTION.json')
    counts = external_cases(records, manifest['active_container_prefix'], manifest['models'][0])
    memory = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, rest = line.split(":", 1)
        memory[key] = int(rest.split()[0]) * 1024
    return {"at": now(), **counts,
        "host_load_1m": os.getloadavg()[0], "host_cpus": os.cpu_count(), "memory_available_bytes": memory["MemAvailable"]}


def live_metrics(trial):
    values = []
    for p in (trial / "agent/provider").glob("*-metrics.json"):
        value = read(p, {})
        if value.get("real_upstream_request"):
            values.append({"artifact": str(p), **value})
    return values


def summarize_trial(row, entry, trial):
    result = read(trial / "result.json", {})
    agent = result.get("agent_result") or {}
    row.update(trial_dir=str(trial), client_input_tokens=agent.get("n_input_tokens"),
        client_output_tokens=agent.get("n_output_tokens"), client_cached_input_tokens=agent.get("n_cache_tokens"),
        harbor_exception=(result.get("exception_info") or {}).get("exception_type"),
        started_at=result.get("started_at"), finished_at=result.get("finished_at"),
        agent_execution=result.get("agent_execution"))
    row["output_sha256"] = {n: sha(trial / "artifacts/output" / n) for n in entry["outputs"] if (trial / "artifacts/output" / n).is_file()}
    row["all_outputs_present"] = len(row["output_sha256"]) == len(entry["outputs"])
    metrics = live_metrics(trial)
    row["api_calls"] = len(metrics)
    row["api_status_counts"] = dict(Counter(str(x.get("status")) for x in metrics))
    row["api_error_counts"] = dict(Counter(x["error_type"] for x in metrics if x.get("error_type")))
    row['invalid_provider_responses'] = dict(Counter(x['validation_error'] for x in metrics if x.get('validation_error')))
    summaries = [read(p, {}) for p in (trial / 'agent/provider').glob('*-metrics.json')]
    summaries = [value for value in summaries if value.get('protocol') == 'validated_chat_proxy']
    row['provider_retried_calls'] = sum(value.get('attempt_count', 0) > 1 for value in summaries)
    row['provider_retry_wait_seconds'] = sum(value.get('retry_wait_seconds', 0) for value in summaries)
    row["upstream_usage_missing_calls"] = sum(not x.get("usage") for x in metrics)
    usage = defaultdict(list)
    for call in metrics:
        u = call.get("usage") or {}
        fields = {"input_tokens": u.get("prompt_tokens", u.get("input_tokens")),
            "output_tokens": u.get("completion_tokens", u.get("output_tokens")),
            "cached_input_tokens": (u.get("prompt_tokens_details") or {}).get("cached_tokens", u.get("prompt_cache_hit_tokens")),
            "reasoning_output_tokens": (u.get("completion_tokens_details") or {}).get("reasoning_tokens")}
        for key, value in fields.items():
            if isinstance(value, (float, int)):
                usage[key].append(value)
    row["upstream_known_usage"] = {key: {"known_total": sum(values), "calls_reporting": len(values)} for key, values in usage.items()}
    if row["started_at"] and row["finished_at"]:
        row["wall_sec"] = (datetime.fromisoformat(row["finished_at"].replace("Z", "+00:00")) - datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))).total_seconds()
    return metrics


def offline_evaluate(root, entry, trial):
    logs = trial / "trusted-evaluation"
    logs.mkdir(exist_ok=False)
    canonical = Path(entry["path"]) / "environment" / entry["public_directory"]
    candidate = trial / "artifacts/output"
    candidate.mkdir(parents=True, exist_ok=True)
    mount = lambda source, dest: ["--mount", f"type=bind,src={Path(source).resolve()},dst={dest},readonly"]
    base = read(root / "IMAGE_VALIDATION.json")["runtime_image_id"]
    command = ["docker", "run", "--rm", "--pull=never", "--network=none", "--read-only", "--cpus=4", "--memory=16g",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
        "--tmpfs", "/tmp:rw,size=2g", "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "OMP_NUM_THREADS=4"]
    command += mount(canonical, "/public/" + entry["case_id"]) + mount(candidate, "/candidate")
    command += mount(Path(entry["path"]) / "tests", "/tests")
    command += ["--mount", f"type=bind,src={logs.resolve()},dst=/logs/verifier"]
    if entry["task"] == "L0-3D-08":
        fixture = Path(entry["path"]) / "tests/fixture/L0/L0-3D-08"
        command += mount(fixture / "evaluator", "/evaluator") + mount(fixture / "private" / entry["case_id"], "/private")
        command += mount(root / "scoring-v22", "/revision")
        command += [base, "blender", "--background", "--factory-startup", "--disable-autoexec", "--threads", "4",
            "--python-exit-code", "1", "--python", "/revision/evaluate.py", "--", "--case", "/public/" + entry["case_id"],
            "--private", "/private", "--candidate", "/candidate", "--output", "/logs/verifier/evaluation.json"]
    else:
        command += [base, "python3", "/tests/verify.py", "--tests", "/tests",
            "--public", "/public/" + entry["case_id"], "--candidate", "/candidate", "--logs", "/logs/verifier", "--timeout", str(TIMEOUT)]
    write_json(logs / "COMMAND.json", command)
    execute(command, logs / "container.log", TIMEOUT)
    evaluated = read(logs / "evaluation.json")
    expected = MOTION_VERSION if entry["task"] == "L0-3D-08" else (entry.get("evaluator_version_effective") or entry["evaluator_version"])
    if evaluated.get("case_id") != entry["case_id"] or evaluated.get("evaluator_version") != expected:
        raise ValueError("evaluation identity/version mismatch")
    score = evaluated.get("official_score")
    if isinstance(score, bool) or not isinstance(score, (float, int)) or not 0 <= score <= 1:
        raise ValueError("invalid evaluator score")
    (logs / "reward.txt").write_text(str(score) + "\n")
    return evaluated


async def one(args, manifest, row, entry):
    from harbor.models.trial.config import TrialConfig
    from harbor.trial.trial import Trial
    row["status"] = "starting"
    guard(args.experiment, images=True)
    host = urlsplit(manifest["upstream_base_url"]).hostname
    cfg = trial_config(args.experiment, row, entry, args.revision, host)
    write_json(args.experiment / "configs" / args.revision / (row["run_id"] + ".json"), cfg)
    trial = await Trial.create(TrialConfig.model_validate(cfg))
    row["trial_dir"] = str(trial.paths.trial_dir)
    row["status"] = "solving"
    await trial.run()
    summarize_trial(row, entry, trial.paths.trial_dir)
    if entry["kind"] == "smoke":
        import hashlib
        expected = {"nonce": "cli-comparison-20261112", "sum": 139,
            "sha256": hashlib.sha256(b"cli-comparison-20261112").hexdigest()}
        actual = read(trial.paths.trial_dir / "artifacts/output/answer.json")
        row["smoke_answer_correct"] = actual == expected
        metrics = live_metrics(trial.paths.trial_dir)
        row["exact_upstream_model_verified"] = bool(metrics) and all(m["model"] == row["model"] for m in metrics)
        native = [read(Path(m["artifact"]).with_name(Path(m["artifact"]).name.replace("-metrics.json", "-request.json")), {}) for m in metrics]
        row["tool_roundtrip_verified"] = any(any(v.get("role") == "tool" for v in b.get("messages", [])) for b in native)
        row["status"] = "completed" if row["smoke_answer_correct"] and row["tool_roundtrip_verified"] and not row["harbor_exception"] else "protocol_error"
    elif not row["all_outputs_present"]:
        row["status"] = "solver_error_missing_output" if row["harbor_exception"] else "missing_output"
    else:
        row["status"] = "evaluating"
        try:
            evaluated = await asyncio.to_thread(offline_evaluate, args.experiment, entry, trial.paths.trial_dir)
            row.update(score=evaluated["official_score"], gate_passed=evaluated["gate_passed"],
                gate_failures=evaluated.get("gate_failures"), evaluator_version=evaluated["evaluator_version"],
                evaluation_path=str(trial.paths.trial_dir / "trusted-evaluation/evaluation.json"),
                status="completed_with_solver_error" if row["harbor_exception"] else "completed")
            if entry["task"] == "L0-3D-08":
                row["original_v20_score_for_comparison"] = evaluated.get("original_v20_score_for_comparison")
        except Exception as exc:
            row.update(status="evaluation_error", evaluation_error=type(exc).__name__)
            raise


def write_status(args, manifest, rows, phase, policy, error=None):
    data = {"updated_at": now(), "phase": phase, "revision": args.revision,
        "study": "paired-model-cli-comparison", "formal_case_count": manifest.get('formal_case_count', 5), "attempt_count": len(rows),
        "counts": dict(Counter(r["status"] for r in rows)), "policy": policy, "cases": rows,
        "controller_error": error, "historical_results_included": False,
        "token_subsets_not_added_twice": True}
    groups = []
    for model in MODELS:
        for client in CLIENTS:
            group = [r for r in rows if r["model"] == model and r["client"] == client]
            scored = [r["score"] for r in group if r.get("score") is not None]
            groups.append({"model": model, "client": client, "attempts": len(group),
                "counts": dict(Counter(r["status"] for r in group)), "scored_attempts": len(scored),
                "mean_score_available": statistics.mean(scored) if scored else None,
                "mean_completed_wall_sec": statistics.mean([r["wall_sec"] for r in group if r.get("wall_sec") is not None]) if any(r.get("wall_sec") is not None for r in group) else None})
    data["groups"] = groups
    write_json(args.experiment / ("STATUS-" + args.revision + ".json"), data)
    write_json(args.experiment / "STATUS.json", data)
    lines = ["# Paired model and CLI experiment", "", f"Updated: {data['updated_at']}. Phase: {phase}.", "",
        "Isolated protocol-repair validation. The original English tasks, assets and numeric scoring are unchanged; original results remain separate.", "",
        "| Model | CLI | Case | Repeat | State | Score | Input tokens (client) | Output tokens (client) | Wall seconds |",
        "| --- | --- | --- | ---: | --- | ---: | ---: | ---: | ---: |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(key)) if row.get(key) is not None else "unknown" for key in
            ["model", "client", "case_id", "repeat", "status", "score", "client_input_tokens", "client_output_tokens", "wall_sec"]) + " |")
    (args.experiment / "REPORT_EN.md").write_text("\n".join(lines) + "\n")
    mirror = Path("/tmp/BlenderArena") / args.experiment.name
    mirror.mkdir(parents=True, exist_ok=True)
    write_json(mirror / "STATUS.json", data)
    shutil.copy2(args.experiment / "REPORT_EN.md", mirror / "REPORT_EN.md")
    return data


async def worker(args):
    credential = load_credentials(args.credentials)
    env = clean_env()
    os.environ.clear()
    os.environ.update(env)
    os.environ.update(HARBOR_CLI_CREDENTIAL_FILE=str(args.credentials), HARBOR_CLI_LOCAL_TOKEN=secrets.token_urlsafe(32),
        HARBOR_CLI_MANIFEST=str(args.experiment / "SELECTION.json"),
        HARBOR_CLI_BRIDGE_ROOT=str(args.experiment / "adapter/cli_comparison_20261112"),
        HARBOR_MODEL_BASE_URL=credential["base_url"], HARBOR_DNS_AUDIT_DIR=str(args.experiment / "telemetry"))
    from network_dns import install
    install()
    manifest = guard(args.experiment, images=True)
    preflight = read(args.experiment / "PREFLIGHT.json", {})
    if not preflight.get("passed") or preflight["manifest_sha256"] != sha(args.experiment / "SELECTION.json"):
        raise ValueError("missing or changed preflight")
    controls = read(args.experiment / "OFFLINE_EVALUATOR_REGRESSIONS.json", {})
    if not controls.get("passed") or controls.get("manifest_sha256") != sha(args.experiment / "SELECTION.json"):
        raise ValueError("offline evaluator controls must pass before any model requests")
    if args.smoke:
        entry = next(e for e in manifest["cases"] if e["kind"] == "smoke")
        entries = {entry["name"]: entry}
        rows = [{"run_id": f"smoke-{model}-{client}", "model": model, "client": client, "repeat": 1,
            "case_id": entry["case_id"], "case_name": entry["name"], "task": "protocol-smoke", "status": "pending"}
            for model in MODELS for client in CLIENTS]
    else:
        pilot = read(args.experiment / "SMOKE_COMPLETE.json", {})
        if not pilot.get("passed") or pilot.get("manifest_sha256") != sha(args.experiment / "SELECTION.json"):
            raise ValueError("the four genuine CLI tool roundtrips must pass before benchmark dispatch")
        rows = [dict(r) for r in manifest["attempts"]]
        if manifest.get("resume_from"):
            previous_root = Path(manifest["resume_from"])
            handoff = read(previous_root / "DRAINED_FOR_CONCURRENCY_UPDATE.json", {})
            prior = read(previous_root / "STATUS-formal-v1.json", {})
            if not handoff.get("passed") or handoff.get("status_sha256") != sha(previous_root / "STATUS-formal-v1.json"):
                raise ValueError("predecessor must be drained and preserved before continuation")
            seen = {r["run_id"]: r for r in prior.get("cases", [])}
            for index, row in enumerate(rows):
                previous = seen.get(row["run_id"])
                if previous is None:
                    raise ValueError("predecessor comparison plan differs")
                if previous.get("status") == "pending":
                    continue
                if previous.get("status") in {"starting", "solving", "evaluating"}:
                    raise ValueError("predecessor still has a live case")
                if any(previous.get(key) != row.get(key) for key in ["model", "client", "case_id", "repeat", "task"]):
                    raise ValueError("predecessor row identity differs")
                trial = Path(previous["trial_dir"])
                if not read(trial / "result.json", {}).get("finished_at"):
                    raise ValueError("predecessor result is not terminal")
                for name, digest in previous.get("output_sha256", {}).items():
                    if sha(trial / "artifacts/output" / name) != digest:
                        raise ValueError("predecessor saved output changed")
                rows[index] = {**previous, "retained_from_predecessor": True,
                    "predecessor_root": str(previous_root), "original_request_policy": "one upstream request per case",
                    "original_concurrency_policy": "2 initially, 1 after legacy client-close classification"}
        entries = {e["name"]: e for e in manifest["cases"]}
    pending = [row for row in rows if row["status"] == "pending"]
    active = {}
    adaptive = ConcurrencyPolicy(initial=manifest.get('initial_concurrency', 4),
                                 fallback=manifest.get('fallback_concurrency', 2))
    policy = {"initial_concurrency": adaptive.initial, "current_limit": adaptive.limit,
        "fallback_limit": adaptive.fallback, "sticky_fallback": False, "global_active_container_ceiling": 24,
        "per_case_request_serialization": False, "retained_attempts": sum(bool(r.get("retained_from_predecessor")) for r in rows),
        'model_limit_includes_other_comparison_studies': True,
        "cooldown_until_epoch": None, "events": [], "active": 0, "pending": len(pending)}
    write_status(args, manifest, rows, "running", policy)
    try:
        while pending or active:
            # A changed release is a controller stop, not forty independent
            # model failures. Never dispatch another case after drift.
            guard(args.experiment, images=True)
            load = await asyncio.to_thread(external_load, args.experiment)
            for task, row in list(active.items()):
                if row.get("trial_dir"):
                    for metric in live_metrics(Path(row["trial_dir"])):
                        adaptive.observe(metric)
                if task.done():
                    active.pop(task)
                    try:
                        await task
                    except Exception as exc:
                        row["status"] = "infrastructure_error" if row["status"] != "evaluation_error" else row["status"]
                        row["error_type"] = type(exc).__name__
                        detail = redact(traceback.format_exc(), [credential["api_key"], os.environ["HARBOR_CLI_LOCAL_TOKEN"]])
                        dest = args.experiment / "errors" / args.revision / (row["run_id"] + ".log")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_text(detail)
            desired = adaptive.limit
            limit = dispatch_limit(desired, load['external_harbor_main_containers'],
                                   load['external_same_model_main_containers'])
            if load["host_load_1m"] > 0.8 * load["host_cpus"] or load["memory_available_bytes"] < 32 * 1024**3 or time.time() < adaptive.cooldown_until:
                limit = 0
            policy.update(current_limit=desired, effective_dispatch_limit=limit, sticky_fallback=desired < adaptive.initial,
                cooldown_until_epoch=adaptive.cooldown_until or None, events=adaptive.events,
                active=len(active), pending=len(pending), last_resource_check=load)
            while pending and len(active) < limit:
                row = pending.pop(0)
                task = asyncio.create_task(one(args, manifest, row, entries[row["case_name"]]))
                active[task] = row
            policy.update(active=len(active), pending=len(pending))
            write_status(args, manifest, rows, "running", policy)
            if pending or active:
                await asyncio.sleep(10)
        data = write_status(args, manifest, rows, "finished", policy)
        scan = await asyncio.to_thread(scan_for_secret, args.experiment, credential["api_key"])
        write_json(args.experiment / ("SECRET_SCAN-" + args.revision + ".json"), scan)
        if args.smoke:
            passed = all(row["status"] == "completed" and row.get("exact_upstream_model_verified") for row in rows) and scan["passed"]
            write_json(args.experiment / "SMOKE_COMPLETE.json", {"passed": passed, "at": now(),
                "manifest_sha256": sha(args.experiment / "SELECTION.json"), "status_path": str(args.experiment / ("STATUS-" + args.revision + ".json")),
                "genuine_cli_combinations": len(MODELS) * len(CLIENTS), "formal_benchmark_attempts_started": 0})
        else:
            write_json(args.experiment / "COMPLETE.json", {"finished_at": now(), "controller_completed": True,
                "secret_scan_passed": scan["passed"], "attempt_count": len(rows), "counts": data["counts"]})
    except BaseException as exc:
        write_status(args, manifest, rows, "controller_error", policy, type(exc).__name__)
        raise


def launch(args):
    guard(args.experiment, images=True)
    run = args.experiment / ("RUN-" + args.revision + ".json")
    if run.exists():
        raise FileExistsError("preserve old revision")
    for p in args.experiment.glob("RUN-*.json"):
        previous = read(p, {})
        if previous.get("pid") and Path("/proc/" + str(previous["pid"])).exists():
            raise RuntimeError("another controller is active for this experiment")
    adapter_runner = args.experiment / "adapter/cli_comparison_20261112/runner.py"
    command = [str(PY), str(adapter_runner), "worker", "--experiment", str(args.experiment),
        "--credentials", str(args.credentials), "--revision", args.revision]
    if args.smoke:
        command.append("--smoke")
    metadata = {"created_at": now(), "pid": None, "command_without_secrets": command,
        "manifest_sha256": sha(args.experiment / "SELECTION.json"), "runner_sha256": sha(adapter_runner), "smoke": args.smoke}
    write_json(run, metadata)
    env = clean_env()
    env["PYTHONPATH"] = os.pathsep.join([str(args.experiment / "adapter"), str(H), str(H / "scripts")])
    with (args.experiment / ("console-" + args.revision + ".log")).open("xb") as stream:
        process = subprocess.Popen(command, cwd=W, env=env, stdin=subprocess.DEVNULL,
            stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
    write_json(run, {**metadata, "pid": process.pid})
    print(json.dumps({"started": True, "pid": process.pid, "experiment": str(args.experiment), "revision": args.revision}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["prepare", "build", "preflight", "controls", "run", "worker", "status"])
    parser.add_argument("--experiment", type=Path, default=DEFAULT)
    parser.add_argument("--credentials", type=Path, default=DEFAULT_SECRET)
    parser.add_argument("--revision", default="formal-v1")
    parser.add_argument("--seed", type=int, default=20261112)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--controls-source", type=Path)
    parser.add_argument("--resume-from", type=Path)
    args = parser.parse_args()
    args.experiment = args.experiment.resolve()
    args.credentials = args.credentials.resolve()
    if args.phase == "prepare":
        prepare(args)
    elif args.phase == "build":
        build(args)
    elif args.phase == "preflight":
        asyncio.run(preflight(args))
    elif args.phase == "controls":
        asyncio.run(offline_controls(args))
    elif args.phase == "run":
        launch(args)
    elif args.phase == "worker":
        asyncio.run(worker(args))
    else:
        data = read(args.experiment / "STATUS.json", {})
        print(json.dumps({k: v for k, v in data.items() if k != "cases"}, indent=2))


if __name__ == "__main__":
    main()
