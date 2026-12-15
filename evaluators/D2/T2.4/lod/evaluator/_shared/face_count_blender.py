"""Blender-only, quality-independent evaluated triangle count worker.

This script intentionally does not inspect materials, UVs, source probes or
VLM evidence.  It opens one submitted blend, obtains Blender's RENDER
depsgraph through a tiny render-engine callback, and writes the count receipt
used by the outer evaluator's first hard-gate stage.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import bpy
sys.path.insert(0, str(Path(__file__).resolve().parent))
from layer_signature import evaluated_geometry_signature, union_instance_signature_counts


GEOMETRY_TYPES = {"MESH", "CURVE", "SURFACE", "FONT", "META"}
COUNT_METHOD = "mesh_calc_loop_triangles"
COUNT_SOURCE = "blender_render_depsgraph"


def args_after_dash():
    return sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []


def select_worklight_tier(scene, tier: int):
    """Select one top-level benchmark_lod collection for Worklight."""
    # The production contract stores the tier in the collection custom
    # property; collection names are intentionally agent-controlled and may be
    # human-readable (for example, ``Runtime tier 0``).  Filtering by a name
    # substring made valid Worklight submissions fail before face counting.
    collections = [c for c in scene.collection.children if c.get("benchmark_lod") is not None]
    matches = [c for c in collections if type(c.get("benchmark_lod")) is int and c.get("benchmark_lod") == tier]
    if len(matches) != 1:
        raise ValueError("unique_runtime_tier_collection_required")
    for collection in collections:
        collection.hide_render = collection not in matches


def _finite_mesh(mesh, vertices):
    for vertex in vertices:
        if not all(math.isfinite(float(value)) for value in vertex.co):
            return False
    return True


def _instance_identity(instance):
    obj = instance.object
    parent = instance.parent.original.as_pointer() if instance.parent else 0
    persistent = tuple(int(value) for value in instance.persistent_id)
    transform = tuple(round(float(value), 10) for row in instance.matrix_world for value in row)
    return (obj.original.as_pointer(), parent, persistent, transform)


def _measure_depsgraph(depsgraph):
    layer_instances = {}
    finite = True
    count = 0
    for instance in depsgraph.object_instances:
        obj = instance.object
        if obj.type not in GEOMETRY_TYPES or obj.hide_render or not instance.show_self:
            continue
        mesh = obj.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)
        if mesh is None:
            continue
        try:
            mesh.calc_loop_triangles()
            triangles = len(mesh.loop_triangles)
            finite = finite and _finite_mesh(mesh, mesh.vertices)
            count += triangles
            identity = _instance_identity(instance)
            signature = evaluated_geometry_signature(
                (vertex.co for vertex in mesh.vertices),
                (triangle.vertices for triangle in mesh.loop_triangles),
                instance.matrix_world,
            )
            layer_instances.setdefault(identity, {})[signature] = triangles
        finally:
            obj.to_mesh_clear()
    return {
        "view_layer": depsgraph.view_layer.name,
        "depsgraph_mode": str(depsgraph.mode),
        "triangles": count,
        "finite_geometry": bool(finite),
        "instances": layer_instances,
    }


RESULTS = []
ACTIVE_TASK = None
ACTIVE_TIER = None


class FaceCountEngine(bpy.types.RenderEngine):
    bl_idname = "BLENDERARENA_FACE_COUNT"
    bl_label = "BlenderArena evaluated triangle count"
    bl_use_preview = False

    def render(self, depsgraph):
        global RESULTS
        try:
            RESULTS.append(_measure_depsgraph(depsgraph))
        except Exception as exc:  # keep a receipt even when mesh evaluation fails
            RESULTS.append(
                {
                    "view_layer": getattr(depsgraph.view_layer, "name", "unknown"),
                    "depsgraph_mode": str(getattr(depsgraph, "mode", "unknown")),
                    "triangles": None,
                    "finite_geometry": False,
                    "instances": {},
                    "measurement_error": type(exc).__name__,
                }
            )
        result = self.begin_result(0, 0, 1, 1)
        self.end_result(result)


bpy.utils.register_class(FaceCountEngine)


def run():
    global ACTIVE_TASK, ACTIVE_TIER, RESULTS
    task, candidate, level, output = args_after_dash()
    ACTIVE_TASK = task
    ACTIVE_TIER = int(level)
    candidate = Path(candidate).resolve()
    output = Path(output).resolve()
    RESULTS = []
    try:
        bpy.ops.wm.open_mainfile(filepath=str(candidate), load_ui=False, use_scripts=False)
    except Exception as exc:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {
                    "schema": "blenderarena-face-count-receipt-v2",
                    "status": "submission_invalid",
                    "code": "candidate_cold_open_failed",
                    "error_type": type(exc).__name__,
                },
                indent=2,
            )
            + "\n"
        )
        return

    scene = bpy.context.scene
    if task == "LOD-Worklight-01":
        try:
            select_worklight_tier(scene, ACTIVE_TIER)
        except ValueError:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps({"status":"submission_invalid",
                "code":"unique_integer_lod_collection_required"},indent=2)+"\n")
            return

    # A custom engine invokes render callbacks with a RENDER depsgraph while
    # avoiding shader/material evaluation.  The camera is only needed to make
    # Blender enter its render path; its own geometry is never counted.
    bpy.ops.object.camera_add()
    scene.camera = bpy.context.object
    scene.render.engine = FaceCountEngine.bl_idname
    scene.render.resolution_x = 1
    scene.render.resolution_y = 1
    scene.render.resolution_percentage = 100
    scene.render.use_sequencer = False
    scene.render.use_border = False
    scene.render.use_freestyle = False
    scene.use_nodes = False
    if scene.sequence_editor:
        scene.sequence_editor_clear()

    try:
        bpy.ops.render.render()
    except Exception as exc:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {
                    "schema": "blenderarena-face-count-receipt-v2",
                    "status": "evaluation_error",
                    "code": "face_count_render_failed",
                    "error_type": type(exc).__name__,
                },
                indent=2,
            )
            + "\n"
        )
        return

    layer_rows = [row for row in RESULTS if row.get("depsgraph_mode") == "RENDER"]
    if not layer_rows or len(layer_rows) != len(RESULTS):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {
                    "schema": "blenderarena-face-count-receipt-v2",
                    "status": "evaluation_error",
                    "code": "render_depsgraph_not_observed",
                    "rows": RESULTS,
                },
                indent=2,
            )
            + "\n"
        )
        return

    # Shared identity + identical evaluated geometry is counted once across
    # enabled render layers.  A layer override that changes geometry creates a
    # second signature and is deliberately counted separately.
    union = union_instance_signature_counts(row["instances"] for row in layer_rows)
    union_count = sum(triangles for signatures in union.values() for triangles in signatures.values())
    finite = all(bool(row.get("finite_geometry")) for row in layer_rows)
    per_layer = [
        {
            "view_layer": row["view_layer"],
            "triangles": row["triangles"],
            "finite_geometry": row["finite_geometry"],
            "instance_identity_count": len(row["instances"]),
            "instance_signature_count": sum(len(signatures) for signatures in row["instances"].values()),
        }
        for row in layer_rows
    ]
    receipt = {
        "schema": "blenderarena-face-count-receipt-v2",
        "status": "ok",
        "task_id": task,
        "lod": f"LOD{ACTIVE_TIER}",
        "triangles": union_count,
        "evaluated_triangles": union_count,
        "triangle_count_source": COUNT_SOURCE,
        "triangle_count_method": COUNT_METHOD,
        "depsgraph_mode": "RENDER",
        "finite_geometry": finite,
        "layer_count": len(layer_rows),
        "per_layer": per_layer,
        "evaluated_instance_identity_count": len(union),
        "evaluated_instance_signature_count": sum(len(signatures) for signatures in union.values()),
        "cross_layer_dedup": "same_instance_and_same_evaluated_geometry_only",
        "cross_layer_geometry_signature": "world_transform_evaluated_vertices_loop_triangles_sha256",
        "degenerate_triangles_counted": True,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(receipt, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        _, _, _, output = args_after_dash() if len(args_after_dash()) == 4 else (None, None, None, "face_count.json")
        output = Path(output).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {
                    "schema": "blenderarena-face-count-receipt-v2",
                    "status": "evaluation_error",
                    "code": "face_count_worker_exception",
                    "error_type": type(exc).__name__,
                },
                indent=2,
            )
            + "\n"
        )
