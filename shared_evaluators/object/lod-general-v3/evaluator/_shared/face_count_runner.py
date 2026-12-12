"""Outer-process launcher for the quality-independent face-count pass."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path


def run_face_count(blender, worker, task, candidate, level, evidence, timeout=300):
    evidence = Path(evidence)
    evidence.mkdir(parents=True, exist_ok=True)
    receipt = evidence / f"face_count_LOD{int(level)}.json"
    receipt.unlink(missing_ok=True)
    command = [
        str(blender),
        "-b",
        "--factory-startup",
        "--disable-autoexec",
        "--python-exit-code",
        "1",
        "-t",
        "2",
        "--python",
        str(worker),
        "--",
        str(task),
        str(Path(candidate).resolve()),
        str(int(level)),
        str(receipt),
    ]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return {"status": "evaluation_error", "code": "face_count_worker_timeout"}
    except OSError:
        return {"status": "evaluation_error", "code": "face_count_worker_unavailable"}
    (evidence / f"face_count_LOD{int(level)}.log").write_text(proc.stdout + proc.stderr)
    if proc.returncode != 0 and not receipt.is_file():
        return {"status": "evaluation_error", "code": "face_count_worker_process_failed"}
    if not receipt.is_file():
        return {"status": "evaluation_error", "code": "face_count_receipt_missing"}
    try:
        value = json.loads(receipt.read_text())
    except (OSError, ValueError):
        return {"status": "evaluation_error", "code": "face_count_receipt_invalid_json"}
    if not isinstance(value, dict) or value.get("status") not in {"ok", "submission_invalid", "evaluation_error"}:
        return {"status": "evaluation_error", "code": "face_count_receipt_invalid_schema"}
    return value
