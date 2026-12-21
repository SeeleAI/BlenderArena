#!/usr/bin/env python3
"""Submit the five validated PNGs and return all binary rubric decisions.

Transport retries share the Harbor wall-clock deadline. No token, tool,
turn, request-count or cost budget is added.
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path


LOG = Path("/logs/verifier")
MODEL = os.environ.get("HARBOR_VLM_MODEL", "gpt-6.1-sol")


class JudgeModelMismatch(RuntimeError):
    pass


def write(name: str, value: object) -> None:
    LOG.mkdir(parents=True, exist_ok=True)
    (LOG / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def read_response(raw: bytes) -> tuple[dict, str]:
    """Extract the completed Responses object and its output text."""
    response = None
    events: list[dict] = []
    text = raw.decode(errors="replace")
    if text.lstrip().startswith("{"):
        response = json.loads(text)
    else:
        for block in text.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(
                line[5:].strip() for line in block.splitlines() if line.startswith("data:")
            )
            if not data or data == "[DONE]":
                continue
            event = json.loads(data)
            events.append(event)
            if event.get("type") in {"error", "response.failed", "response.incomplete"}:
                raise RuntimeError("upstream response did not complete: " + str(event.get("type")))
            if event.get("type") == "response.completed":
                response = event.get("response")
    if not isinstance(response, dict) or response.get("status") != "completed":
        raise RuntimeError("missing completed Responses result")
    if response.get("model") != MODEL:
        raise JudgeModelMismatch(f"unexpected VLM response model: requested {MODEL!r}, returned {response.get('model')!r}")
    chunks: list[str] = []
    for item in response.get("output", []):
        if item.get("type") != "message":
            continue
        for part in item.get("content", []):
            if part.get("type") == "refusal":
                raise RuntimeError("VLM returned a refusal")
            if part.get("type") == "output_text":
                chunks.append(part.get("text", ""))
    output_text = "".join(chunks).strip()
    if not output_text:
        # Some compatible Responses implementations expose the aggregate
        # field even when output item details are omitted.
        output_text = str(response.get("output_text", "")).strip()
    if not output_text:
        raise RuntimeError("VLM response contained no output text")
    return response, output_text


def image_part(path: Path) -> dict:
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return {"type": "input_image", "image_url": "data:image/png;base64," + encoded}


def make_schema(criteria: list[dict]) -> dict:
    names = [row["name"] for row in criteria]
    item = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "id": {"type": "string", "enum": names},
            "value": {"type": "integer", "enum": [0, 1]},
            "reasoning": {"type": "string"},
        },
        "required": ["id", "value", "reasoning"],
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "criteria": {
                "type": "array",
                "items": item,
                "minItems": len(names),
                "maxItems": len(names),
            }
        },
        "required": ["criteria"],
    }


def validate_reply(reply: object, criteria: list[dict]) -> list[dict]:
    if not isinstance(reply, dict) or set(reply) != {"criteria"}:
        raise ValueError("VLM reply must contain only criteria")
    rows = reply["criteria"]
    expected = {row["name"] for row in criteria}
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ValueError("VLM returned an incomplete criteria list")
    normalized = []
    seen = set()
    weights = {row["name"]: row["weight"] for row in criteria}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "value", "reasoning"}:
            raise ValueError("VLM criterion schema mismatch")
        name = row["id"]
        value = row["value"]
        if name not in expected or name in seen or type(value) is not int or value not in (0, 1):
            raise ValueError("VLM criterion is not a unique binary result")
        if not isinstance(row["reasoning"], str):
            raise ValueError("VLM criterion reasoning is not text")
        seen.add(name)
        normalized.append({
            "id": name,
            "value": value,
            "answer": "Yes" if value else "No",
            "weight": weights[name],
            "reasoning": row["reasoning"],
        })
    if seen != expected:
        raise ValueError("VLM criterion IDs do not match the rubric")
    return normalized


def main() -> None:
    LOG.mkdir(parents=True, exist_ok=True)
    task_context = Path("/app/task_context.md").read_text(encoding="utf-8")
    rubric = json.loads(Path("/tests/rubric.json").read_text(encoding="utf-8"))
    criteria = rubric["criteria"]
    images = sorted(Path("/app").glob("*.png"))
    expected_hashes = json.loads(Path("/tests/evidence_sha256.json").read_text())
    paths = list(Path('/app').rglob('*'))
    if any(p.is_symlink() for p in paths) or any(p.is_dir() for p in paths):
        raise RuntimeError('Unexpected nested or symbolic path in PNG-only evidence')
    allowed_files = sorted(p for p in paths if p.is_file())
    actual_hashes = {p.name: __import__("hashlib").sha256(p.read_bytes()).hexdigest() for p in allowed_files}
    if len(images) != 5 or any(p.suffix not in {".png", ".md"} for p in allowed_files) or actual_hashes != expected_hashes:
        raise RuntimeError("PNG evidence hash/count mismatch before VLM inference")
    write("evidence_hash_validation.json", {"passed": True, "image_count": len(images), "sha256": actual_hashes})

    image_names = ", ".join(p.name for p in images)
    instruction = (
        "You are an isolated image evaluator. Use only the five attached PNGs and the brief below. Do not access the filesystem, "
        "tools, private data, ground truth, evaluator, metadata or other cases. The images in filename order are " + image_names + ".\n\n"
        + task_context
        + '\nRubric criteria (evaluate every description using only the attached pixels):\n'
        + json.dumps([{'id': r['name'], 'description': r['description']} for r in criteria], ensure_ascii=False)
        + "\nReturn a criteria array covering every item. Use only rubric IDs and integer values 0 or 1. "
        "Use 1 for a pass and 0 for a clear critical defect. Choose 0 when uncertain. In reasoning describe image evidence only. "
        "Do not output extra fields."

    )
    body = {
        "model": MODEL,
        "stream": True,
        "reasoning": {"effort": "max"},
        "input": [{
            "role": "user",
            "content": [{"type": "input_text", "text": instruction}] + [image_part(p) for p in images],
        }],
        "text": {"format": {"type": "json_schema", "name": "scene_binary", "strict": True,
                             "schema": make_schema(criteria)}},
        "store": False,
    }
    if any(body.get(key) is not None for key in ("max_tokens", "max_output_tokens", "max_tool_calls")):
        raise RuntimeError("non-time inference budget was added")
    deadline = time.monotonic() + float(os.environ.get("VLM_TIME_LIMIT_SEC", "1799"))
    request = urllib.request.Request(
        "http://127.0.0.1:8765/v1/responses",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + os.environ["HARBOR_FORMAL_LOCAL_TOKEN"],
            "Content-Type": "application/json",
        },
        method="POST",
    )
    raw = None
    response = None
    output_text = None
    attempt = 0
    while time.monotonic() < deadline:
        attempt += 1
        request = urllib.request.Request(
            "http://127.0.0.1:8765/v1/responses",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + os.environ["HARBOR_FORMAL_LOCAL_TOKEN"],
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=max(1, deadline - time.monotonic())) as stream:
                raw = stream.read()
                status = stream.status
            (LOG / f"attempt-{attempt:04d}.sse").write_bytes(raw)
            response, output_text = read_response(raw)
            break
        except JudgeModelMismatch as exc:
            write(f"attempt-{attempt:04d}.json", {"error": str(exc)})
            raise
        except urllib.error.HTTPError as exc:
            error = exc.read().decode(errors="replace")
            write(f"attempt-{attempt:04d}.json", {"http_status": exc.code, "error": error})
            # A policy/auth/schema response is deterministic and must stop;
            # a gateway 5xx can be a transient DNS or upstream transport fault.
            if exc.code in {400, 401, 403, 404, 422}:
                raise
        except (urllib.error.URLError, TimeoutError, RuntimeError, ValueError) as exc:
            write(f"attempt-{attempt:04d}.json", {"error_type": type(exc).__name__, "error": str(exc)})
        if time.monotonic() >= deadline:
            raise RuntimeError("VLM wall time exhausted after transport retries")
        time.sleep(min(2, max(0, deadline - time.monotonic())))
    if response is None or output_text is None or raw is None:
        raise RuntimeError("VLM did not produce a completed response")
    reply = json.loads(output_text)
    normalized = validate_reply(reply, criteria)
    weight_sum = sum(row["weight"] for row in normalized)
    score = 100.0 * sum(row["value"] * row["weight"] for row in normalized) / weight_sum
    usage = response.get("usage") or {}
    write('provider_response.json', response)
    if not all(any(type(usage.get(k)) is int and usage[k] >= 0 for k in keys) for keys in (
        ('input_tokens', 'prompt_tokens'), ('output_tokens', 'completion_tokens')
    )):
        raise RuntimeError('VLM provider omitted detailed input/output token usage')
    result = {
        "status": "completed",
        "criteria": normalized,
        "usage": usage,
        "model": MODEL,
        "response_model": response.get("model"),
        "response_id": response.get("id"),
        "reasoning_effort": "max",
        "raw_scene_accessible": False,
        "private_fixture_accessible": False,
        "original_evaluator_accessible": False,
        "image_count": len(images),
        "http_status": status,
        "wall_sec": float(os.environ.get("VLM_TIME_LIMIT_SEC", "1799")) - max(0, deadline - time.monotonic()),
        "gateway_version": "scene-vlm-v2",
        "score_authority": "local_provisional_vlm_v1",
        "ranking_eligible": False,
    }
    write("provider_response.json", response)
    write("reply.json", reply)
    write("PROVENANCE.json", {
        "requested_model": MODEL,
        "response_model": response.get("model"),
        "response_id": response.get("id"),
        "usage": usage,
        "reasoning_effort": "max",
        "image_count": len(images),
        "no_tools": True,
        "no_token_or_tool_budgets": True,
    })
    write("vlm_result.json", result)
    write("reward.json", {"reward": score / 100.0, "transport_completed": 1.0})
    (LOG / "answers.txt").write_text("\n".join(f'{r["id"]}: {r["answer"]}' for r in normalized) + "\n")


if __name__ == "__main__":
    main()
