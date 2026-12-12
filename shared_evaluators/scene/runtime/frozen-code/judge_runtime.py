#!/usr/bin/env python3
"""Scene41 Rewardkit/Codex judge; verify exact PNG/text evidence before use."""
from __future__ import annotations

import json
import hashlib
import os
import re
import time
import uuid
from pathlib import Path

from rewardkit import agents

LOG = Path("/logs/verifier")
BUILD = agents.CodexBackend._build_command
RUN = agents._run_judge_process


def write(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def build(self, schema_path, output_path):
    command = BUILD(self, schema_path, output_path)
    assert command[-1] == "-"
    provider = {
        "name": "benchmark", "base_url": os.environ["HARBOR_MODEL_BASE_URL"],
        "wire_api": "responses", "env_key": "CODEX_API_KEY",
    }
    inline = "{" + ",".join(k + "=" + json.dumps(v) for k, v in provider.items()) + "}"
    args = ["-c", 'model_provider="benchmark"', "-c", "model_providers.benchmark=" + inline,
            "-c", 'model_reasoning_summary="detailed"', "-c", "analytics.enabled=false",
            "-c", 'history.persistence="save-all"', "-c", 'log_dir="/logs/verifier/codex-runtime"']
    images = sorted(Path("/app").rglob("*.png"))
    if not images or any(path.is_symlink() for path in images):
        raise RuntimeError("missing/unsafe PNG evidence")
    expected = json.loads(Path('/tests/evidence_sha256.json').read_text())
    actual = {}
    for path in sorted(Path('/app').rglob('*')):
        if path.is_file():
            if path.is_symlink() or path.suffix not in {'.png', '.md'}:
                raise RuntimeError('unexpected file in PNG-only judge context')
            actual[path.relative_to('/app').as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != expected:
        raise RuntimeError('PNG/text evidence hash mismatch inside VLM image')
    write(LOG / 'evidence_hash_validation.json', {'passed': True, 'public_sha256': actual})
    for path in images:
        args.extend(["-i", str(path)])
    write(LOG / "attached_images.json", {"images": [str(p.relative_to('/app')) for p in images],
                                          "pixel_attachments": True})
    return command[:-1] + args + ["-"]


async def capture(command, *, stdin, cwd, env, timeout):
    start = time.monotonic()
    attempt = LOG / ("attempt-" + uuid.uuid4().hex)
    attempt.mkdir()
    result = await RUN(command, stdin=stdin, cwd=cwd, env=env, timeout=timeout)
    code, stdout, stderr, timed_out = result
    (attempt / "stdout.jsonl").write_bytes(stdout)
    (attempt / "stderr.log").write_bytes(stderr)
    reconnects = len(re.findall(r"reconnect|stream.disconnected|retrying", (stdout + stderr).decode(errors="replace"), re.I))
    write(attempt / "timing.json", {"wall_runtime_sec": time.monotonic() - start,
                                    "timeout_sec": timeout, "timed_out": timed_out,
                                    "return_code": code, "connection_events": reconnects})
    return result


def main():
    LOG.mkdir(parents=True, exist_ok=True)
    agents.CodexBackend._build_command = build
    agents._run_judge_process = capture
    from rewardkit.runner import run
    import tomllib

    try:
        run("/tests", workspace="/app", output=LOG / "reward.json", max_concurrent_agent=1)
        details = json.loads((LOG / "reward-details.json").read_text())
        expected = {r["name"] for r in tomllib.loads(Path("/tests/reward.toml").read_text())["criterion"]}
        payload = details.get("reward", {})
        if payload.get("error") or (payload.get("guard") or {}).get("flagged"):
            raise RuntimeError("Rewardkit judge/guard error")
        rows = payload.get("criteria", [])
        if len(rows) != len(expected) or {r.get("name") for r in rows} != expected:
            raise RuntimeError("missing/duplicate VLM criteria")
        normalized = []
        for row in rows:
            value = row.get("value")
            if row.get("error") or not isinstance(value, (int, float, bool)) or value not in (0, 1):
                raise RuntimeError("VLM criterion did not return a binary answer")
            normalized.append({"id": row["name"], "value": int(value),
                               "answer": "是" if value else "否", "weight": row["weight"],
                               "reasoning": row.get("reasoning", "")})
        result = {"status": "completed", "criteria": normalized, "usage": payload.get("usage"),
                  "model": os.environ.get("HARBOR_VLM_MODEL", "gpt-6.1-sol"), "reasoning_effort": "max",
                  "raw_scene_accessible": False, "private_fixture_accessible": False}
        write(LOG / "vlm_result.json", result)
        (LOG / "answers_CN.txt").write_text("\n".join(r["id"] + ": " + r["answer"] for r in normalized) + "\n")
    except BaseException as exc:
        # Preserve raw traces; an unavailable judge is never a model score zero.
        (LOG / "reward.json").unlink(missing_ok=True)
        write(LOG / "vlm_result.json", {"status": "judge_error", "error_type": type(exc).__name__,
                                       "error": str(exc)})
        raise


if __name__ == "__main__":
    main()
