#!/usr/bin/env python3
"""Trusted, offline Harbor bridge. Never runs a model in a fixture container."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def hashes(root, *, public=False):
    values = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        # Harbor's only generated public entry is the output symlink. The
        # original public tree is recreated in the separate verifier image.
        if public and rel.parts[0] == "output":
            continue
        if path.is_symlink():
            raise RuntimeError(f"unexpected symlink in trusted input: {rel}")
        if path.is_file():
            values[rel.as_posix()] = digest(path)
    return values


def check_inputs(meta, public, private, log):
    actual = hashes(public, public=True)
    fixture = hashes(private)
    report = {
        "passed": actual == meta["public_sha256"] and fixture == meta["private_fixture_sha256"],
        "public_sha256": actual,
        "private_fixture_sha256": fixture,
        "policy": "separate verifier; canonical public bytes; offline fixture",
        "docker_socket_absent": not Path("/var/run/docker.sock").exists(),
    }
    write(log / "input_hash_validation.json", report)
    if not report["passed"] or not report["docker_socket_absent"]:
        raise RuntimeError("trusted verifier input hash or isolation mismatch")


def reward_from_evaluation(data):
    state = str(data.get("status", "")).lower()
    # Missing or malformed submissions are an explicitly attributable failure.
    # Evaluator/provider errors must never be converted into model score zero.
    if state == "submission_invalid":
        return 0.0
    if state not in {"pass", "fail", "partial"}:
        raise RuntimeError(f"evaluation has no valid score: {state}")
    score, maximum = data.get("score"), data.get("max_score")
    if isinstance(score, bool) or isinstance(maximum, bool):
        raise RuntimeError("boolean numeric score")
    if not isinstance(score, (int, float)) or not isinstance(maximum, (int, float)):
        raise RuntimeError("score/max_score must be numeric")
    if not math.isfinite(score) or not math.isfinite(maximum) or maximum <= 0 or not 0 <= score <= maximum:
        raise RuntimeError("score/max_score outside declared contract")
    return score / maximum


def write_reward(log, evaluation):
    reward = reward_from_evaluation(evaluation)
    write(log / "reward.json", {"reward": reward})
    (log / "reward.txt").write_text(f"{reward:.17g}\n")


def render(args, meta):
    candidates = [args.candidate / name for name in meta["outputs"] if name.endswith(".blend")]
    candidate = next((p for p in candidates if p.is_file() and not p.is_symlink()), None)
    if candidate is None:
        return {"question_id": meta["question_id"], "status": "submission_invalid", "score": 0,
                "max_score": 100, "errors": [{"code": "required_blend_missing"}]}
    evidence = args.output.parent / "evaluation_evidence"
    proc = subprocess.run([
        str(args.blender), "--background", "--factory-startup", "--disable-autoexec", "--threads", "4",
        "--python-exit-code", "17", "--python", str(HERE / "render_delivery_evidence.py"), "--",
        "--candidate", str(candidate), "--public", str(args.public), "--output", str(evidence),
    ], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=700, check=False)
    (args.output.parent / "render.log").write_text(proc.stdout or "")
    manifest_path = evidence / "manifest.json"
    if proc.returncode or not manifest_path.is_file():
        raise RuntimeError(f"evidence render failed (exit {proc.returncode}); see render.log")
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("blender_version") != "5.1.2":
        raise RuntimeError("Blender runtime mismatch")
    # Technical binary criteria are checked against the actual scene, while
    # visual criteria go to the isolated PNG-only judge with original weights.
    return {"question_id": meta["question_id"], "adapter": "vlm_semantic", "status": "awaiting_vlm",
            "score": None, "max_score": 100, "deterministic": manifest["deterministic"],
            "evidence": str(evidence), "errors": []}


def main():
    ap = argparse.ArgumentParser()
    for name in ("public", "private", "candidate", "output", "blender"):
        ap.add_argument("--" + name, type=Path, required=True)
    args = ap.parse_args()
    meta = json.loads((HERE / "case.json").read_text())
    try:
        check_inputs(meta, args.public, args.private, args.output.parent)
        if meta["adapter"] == "vlm_semantic":
            data = render(args, meta)
            write(args.output, data)
            if data["status"] == "awaiting_vlm":
                # The host DeliveryVerifier completes this via a second Harbor
                # trial. Standalone runs fail closed with no scalar reward.
                return 0
        else:
            command = [sys.executable, str(HERE / "verify.py"), *sys.argv[1:]]
            subprocess.run(command, check=True)
            data = json.loads(args.output.read_text())
        write_reward(args.output.parent, data)
    except Exception as exc:
        write(args.output, {"question_id": meta["question_id"], "status": "evaluation_error",
                            "score": None, "max_score": 100, "errors": [
                                {"code": type(exc).__name__, "message": str(exc)}]})
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
