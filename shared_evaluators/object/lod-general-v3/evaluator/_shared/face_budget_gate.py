"""Mandatory per-LOD evaluated triangle budget gate.

The gate is intentionally separate from the quality score.  A submission is
eligible for geometry/structure/VLM scoring only when every declared LOD has a
positive evaluated triangle count within its own public upper bound.
"""
from __future__ import annotations

from typing import Any, Mapping


def _exact_triangle_count(value: Any) -> int | None:
    """Accept only evaluator-produced integer triangle counts.

    A JSON string (``\"8500\"``), a boolean, a fractional float, or a NaN is
    not evidence. Coercing any of those values would allow a malformed or
    stale worker report to enter the quality stage.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    # JSON numbers with a fractional type are not accepted, even when their
    # numeric value happens to be integral (100.0).  The worker contract says
    # ``integer``; accepting a float would hide a schema/serialization bug.
    return None


def _exact_budget(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def evaluate_face_budget_gate(
    rows: Mapping[int, Mapping[str, Any]],
    budgets: Mapping[int, int],
) -> dict[str, Any]:
    """Return per-LOD evidence and an all-level eligibility decision.

    ``rows`` must contain evaluator-owned *evaluated* triangle counts.  The
    helper never reads mesh datablock counts or infers a budget from quality
    criteria.  Missing/non-numeric counts fail closed.
    """
    per_lod: list[dict[str, Any]] = []
    for level in sorted(budgets):
        budget = _exact_budget(budgets[level])
        row = rows.get(level, {})
        raw = row.get("evaluated_triangles", row.get("triangle_count", row.get("triangles")))
        triangles = _exact_triangle_count(raw)
        source = row.get("triangle_count_source", row.get("evaluated_triangle_source"))
        source_ok = source == "blender_render_depsgraph"
        method = row.get("triangle_count_method")
        method_ok = method == "mesh_calc_loop_triangles"
        depsgraph_mode = row.get("depsgraph_mode")
        depsgraph_ok = depsgraph_mode == "RENDER"
        finite_geometry = row.get("finite_geometry")
        finite_ok = type(finite_geometry) is bool and finite_geometry
        ok = (
            budget is not None
            and triangles is not None
            and 0 < triangles <= budget
            and source_ok
            and method_ok
            and depsgraph_ok
            and finite_ok
        )
        per_lod.append({
            "lod": f"LOD{level}",
            "level": level,
            "evaluated_triangles": triangles,
            "budget": budget,
            "triangle_count_source": source,
            "triangle_count_source_valid": source_ok,
            "triangle_count_method": method,
            "triangle_count_method_valid": method_ok,
            "depsgraph_mode": depsgraph_mode,
            "depsgraph_mode_valid": depsgraph_ok,
            "finite_geometry": finite_geometry,
            "finite_geometry_valid": finite_ok,
            "pass": bool(ok),
            "failure": None if ok else "evaluated_triangle_budget_or_provenance_invalid",
        })
    passed = bool(per_lod) and all(item["pass"] for item in per_lod)
    return {
        "pass": passed,
        "per_lod": per_lod,
        "aggregation": "all_declared_lods_independent_hard_gate",
        "quality_stage_eligible": passed,
    }


def face_gate_failure_result(question_id: str, gate: Mapping[str, Any]) -> dict[str, Any]:
    """Fail closed with a literal zero when any LOD budget gate fails."""
    failed = [item["lod"] for item in gate.get("per_lod", []) if not item.get("pass")]
    return {
        "schema": "blenderarena-lod-face-gate-result-v1",
        "question_id": question_id,
        "status": "failed",
        "score": 0.0,
        "max_score": 100.0,
        "earned_score": 0.0,
        "unresolved_weight": 0.0,
        "score_interval": [0.0, 0.0],
        "hard_gate_failures": [f"face_budget_{lod}" for lod in failed],
        "criterion_errors": [],
        "criterion_deferred": [],
        "criteria": [],
        "face_budget_gate": gate,
        "quality_stage": "skipped_face_budget_gate",
        "quality_stage_eligible": False,
        "vlm_invoked": False,
        "score_authority": "candidate_only",
        "formal_score_authority": "undecided",
    }
