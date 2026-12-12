"""Offline Blender geometry probes used by the candidate deterministic evaluator."""
from __future__ import annotations

import argparse
from array import array
import hashlib
import json
import math
from pathlib import Path
import sys
import traceback

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree


PROBE_VERSION = "candidate-blender-geometry-v9"


def write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def load_json(path):
    return json.loads(Path(path).read_text())


def resolve(binding):
    if isinstance(binding, str):
        binding = {"objects": [binding]}
    if not isinstance(binding, dict):
        return []
    names = set()
    for name in binding.get("objects", []):
        obj = bpy.data.objects.get(name)
        if obj:
            names.add(obj.name)
            if obj.type == "EMPTY":
                names.update(child.name for child in obj.children_recursive)
    for name in binding.get("collections", []):
        collection = bpy.data.collections.get(name)
        if collection:
            names.update(obj.name for obj in collection.all_objects)
    return [bpy.data.objects[name] for name in sorted(names)
            if bpy.data.objects[name].type in {"MESH", "CURVE", "SURFACE", "FONT", "META"}]


def mesh_bundle(objects):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    unit_scale = (bpy.context.scene.unit_settings.scale_length
                  if bpy.context.scene.unit_settings.system != "NONE" else 1.0)
    vertices = []
    triangles = []
    max_edge = 0.0
    for obj in objects:
        evaluated = obj.evaluated_get(depsgraph)
        try:
            mesh = evaluated.to_mesh(preserve_all_data_layers=False, depsgraph=depsgraph)
            mesh.calc_loop_triangles()
            offset = len(vertices)
            matrix = evaluated.matrix_world
            local_vertices = [(matrix @ vertex.co) * unit_scale for vertex in mesh.vertices]
            vertices.extend(local_vertices)
            for tri in mesh.loop_triangles:
                indices = tuple(offset + index for index in tri.vertices)
                triangles.append(indices)
                a, b, c = (local_vertices[index] for index in tri.vertices)
                max_edge = max(max_edge, (a - b).length, (b - c).length, (c - a).length)
            evaluated.to_mesh_clear()
        except Exception:
            try:
                evaluated.to_mesh_clear()
            except Exception:
                pass
            raise
    if not vertices or not triangles:
        return None
    return {"vertices": vertices, "triangles": triangles, "max_edge_m": max_edge}


def tree_for(bundle):
    return BVHTree.FromPolygons(bundle["vertices"], bundle["triangles"], all_triangles=True)


def bounds_for(bundle):
    vertices = bundle["vertices"]
    mn = [min(v[axis] for v in vertices) for axis in range(3)]
    mx = [max(v[axis] for v in vertices) for axis in range(3)]
    return {"min_m": mn, "max_m": mx, "dimensions_m": [mx[i] - mn[i] for i in range(3)]}


def _metric(rubric, metric_id):
    return next(row for row in rubric["metrics"] if row["id"] == metric_id)


def _metric_row(rubric, metric_id, value, proof, **details):
    metric = _metric(rubric, metric_id)
    return {"status": "measured", "value": float(value), "unit": metric["unit"],
            "evidence": metric["evidence"], "proof": proof, **details}


def _clip(value):
    return min(1.0, max(0.0, float(value)))


def opening_components(tree, bounds, glass_bbox, cell=0.0005):
    mn, mx = bounds["min_m"], bounds["max_m"]
    width = int(math.ceil((mx[0] - mn[0]) / cell))
    height = int(math.ceil((mx[2] - mn[2]) / cell))
    if width * height > 5_000_000:
        raise ValueError("Through-opening raster exceeds the deterministic probe cell cap")
    origin_y = float(mn[1]) - max(cell, 0.001)
    max_distance = float(mx[1] - mn[1]) + 2 * max(cell, 0.001)
    qualifying = []
    grid_runs = []
    threshold_cells = int(math.ceil(0.0002 / (cell * cell)))

    for shift in (0.0, cell * 0.5):
        blocked = bytearray(width * height)
        for ix in range(width):
            x = float(mn[0]) + (ix + 0.5) * cell + shift
            for iz in range(height):
                z = float(mn[2]) + (iz + 0.5) * cell + shift
                hit = tree.ray_cast(Vector((x, origin_y, z)), Vector((0, 1, 0)), max_distance)
                if hit[0] is not None:
                    blocked[ix * height + iz] = 1

        visited = bytearray(width * height)
        queue = array("I")

        def seed(index):
            if not blocked[index] and not visited[index]:
                visited[index] = 1
                queue.append(index)

        for ix in range(width):
            seed(ix * height)
            seed(ix * height + height - 1)
        for iz in range(height):
            seed(iz)
            seed((width - 1) * height + iz)
        cursor = 0
        while cursor < len(queue):
            index = queue[cursor]
            cursor += 1
            ix, iz = divmod(index, height)
            if ix > 0:
                seed(index - height)
            if ix + 1 < width:
                seed(index + height)
            if iz > 0:
                seed(index - 1)
            if iz + 1 < height:
                seed(index + 1)

        components = []
        for start in range(width * height):
            if blocked[start] or visited[start]:
                continue
            visited[start] = 1
            queue = array("I", [start])
            cursor = 0
            count = 0
            sum_x = 0.0
            sum_z = 0.0
            while cursor < len(queue):
                index = queue[cursor]
                cursor += 1
                ix, iz = divmod(index, height)
                count += 1
                sum_x += float(mn[0]) + (ix + 0.5) * cell + shift
                sum_z += float(mn[2]) + (iz + 0.5) * cell + shift
                for neighbor in (index - height if ix > 0 else -1,
                                 index + height if ix + 1 < width else -1,
                                 index - 1 if iz > 0 else -1,
                                 index + 1 if iz + 1 < height else -1):
                    if neighbor >= 0 and not blocked[neighbor] and not visited[neighbor]:
                        visited[neighbor] = 1
                        queue.append(neighbor)
            if count < threshold_cells:
                continue
            cx, cz = sum_x / count, sum_z / count
            in_mirror_aperture = (glass_bbox["min_m"][0] - cell <= cx <= glass_bbox["max_m"][0] + cell and
                                  glass_bbox["min_m"][2] - cell <= cz <= glass_bbox["max_m"][2] + cell)
            if not in_mirror_aperture:
                components.append(dict(area_m2=count * cell * cell, centroid_m=[cx, cz], cells=count))
        qualifying.append(components)
        grid_runs.append(dict(offset_m=shift, qualifying_holes=len(components),
                              hole_areas_m2=[row["area_m2"] for row in components]))
    return min(len(rows) for rows in qualifying), grid_runs


def measure_nc08(contract, rubric, manifest_path):
    roles = {role: resolve(binding) for role, binding in load_json(manifest_path).get("roles", {}).items()}
    result = {}
    glass = mesh_bundle(roles.get("mirror_glass", []))
    frame = mesh_bundle(roles.get("frame_core", []))
    decorations = mesh_bundle(sum((roles.get(role, []) for role in
                                  ("frame_core", "crest", "scroll_left", "scroll_right", "leaf_clusters", "inner_bead")), []))
    backing = mesh_bundle(roles.get("backing", []))
    if not glass or not frame or not decorations or not backing:
        return result

    glass_bbox = bounds_for(glass)
    decor_bbox = bounds_for(decorations)
    hole_count, grids = opening_components(tree_for(decorations), decor_bbox, glass_bbox)
    width_score = _clip((glass_bbox["dimensions_m"][0] - 0.40) / 0.08)
    height_score = _clip((glass_bbox["dimensions_m"][2] - 0.65) / 0.10)
    holes_score = _clip(hole_count / 3.0)
    result["D2"] = _metric_row(
        rubric, "D2", min(width_score, height_score, holes_score),
        "Independent 0.5 mm front-to-back ray grids with two half-cell offsets; enclosed clear components below the mirror aperture are area-filtered",
        submeasurements={"aperture_width_m": glass_bbox["dimensions_m"][0],
                        "aperture_height_m": glass_bbox["dimensions_m"][2],
                        "aperture_width_score": width_score, "aperture_height_score": height_score,
                        "through_hole_count_both_grids": hole_count, "through_hole_score": holes_score,
                        "grid_cell_m": 0.0005, "minimum_hole_area_m2": 0.0002,
                        "grid_runs": grids})

    def thickness_samples(bundle, low, high, normal_axis=1, max_faces=12000):
        tree = tree_for(bundle)
        faces = []
        vertices = bundle["vertices"]
        for tri in bundle["triangles"]:
            a, b, c = (vertices[index] for index in tri)
            cross = (b - a).cross(c - a)
            area = cross.length * 0.5
            if area <= 1e-12 or abs(cross[normal_axis] / (2 * area)) < 0.90:
                continue
            faces.append((a, b, c, cross.normalized()))
        if len(faces) > max_faces:
            stride = int(math.ceil(len(faces) / max_faces))
            faces = faces[::stride]
        hits = []
        for a, b, c, normal in faces:
            center = (a + b + c) / 3.0
            inward = Vector((0.0, 1.0 if normal[normal_axis] < 0 else -1.0, 0.0))
            origin = center + inward * 0.00015
            hit = tree.ray_cast(origin, inward, max(high * 3.0, 0.05))
            if hit[0] is not None and hit[3] is not None:
                distance = float(hit[3]) + 0.00015
                if distance >= 0.0003:
                    hits.append(distance)
        passed = sum(low <= value <= high for value in hits)
        sorted_hits = sorted(hits)
        def quantile(q):
            if not sorted_hits:
                return None
            return sorted_hits[min(len(sorted_hits) - 1, int((len(sorted_hits) - 1) * q))]
        return {"attempted": len(faces), "valid_hits": len(hits),
                "coverage": len(hits) / len(faces) if faces else 0.0,
                "in_range_fraction": passed / len(hits) if hits else 0.0,
                "in_range_samples": passed, "out_of_range_samples": len(hits) - passed,
                "min_sample_m": sorted_hits[0] if sorted_hits else None,
                "p05_sample_m": quantile(0.05), "median_sample_m": quantile(0.50),
                "p95_sample_m": quantile(0.95),
                "max_sample_m": sorted_hits[-1] if sorted_hits else None}

    frame_t = thickness_samples(frame, 0.012, 0.025)
    glass_t = thickness_samples(glass, 0.003, 0.005)
    coverage = min(frame_t["coverage"], glass_t["coverage"])
    coverage_score = _clip((coverage - 0.80) / 0.18)
    pass_fraction = min(frame_t["in_range_fraction"], glass_t["in_range_fraction"])
    result["D4"] = _metric_row(
        rubric, "D4", min(coverage_score, pass_fraction),
        "Independent evaluated-mesh front/back normal ray sampling; frame core and glass are measured as separate roles",
        submeasurements={"frame_core": frame_t, "mirror_glass": glass_t,
                        "minimum_valid_coverage": coverage, "coverage_score": coverage_score,
                        "minimum_in_range_fraction": pass_fraction})

    def sampled_distance(first, second, max_points=30000):
        if not first or not second:
            return None
        tree = tree_for(second)
        vertices = first["vertices"]
        triangles = first["triangles"]
        stride = max(1, int(math.ceil(len(triangles) / max_points)))
        points = set()
        for tri in triangles[::stride]:
            a, b, c = (vertices[index] for index in tri)
            points.add(tuple(a)); points.add(tuple(b)); points.add(tuple(c))
            points.add(tuple((a + b + c) / 3.0))
        nearest = []
        for point in points:
            hit = tree.find_nearest(Vector(point))
            if hit[0] is not None and hit[3] is not None:
                nearest.append(float(hit[3]))
        return min(nearest) if nearest else None

    def contact(first, second):
        a = mesh_bundle(roles.get(first, []))
        b = mesh_bundle(roles.get(second, []))
        if not a or not b:
            return None
        distances = [value for value in (sampled_distance(a, b), sampled_distance(b, a)) if value is not None]
        if not distances:
            return None
        distance = min(distances)
        return {"minimum_sampled_distance_m": distance,
                "threshold_m": 0.0005, "within_threshold": distance is not None and distance <= 0.0005,
                "max_triangle_edge_m": max(a["max_edge_m"], b["max_edge_m"])}

    attachments = {
        "crest_to_frame_core": contact("crest", "frame_core"),
        "scroll_left_to_frame_core": contact("scroll_left", "frame_core"),
        "scroll_right_to_frame_core": contact("scroll_right", "frame_core"),
        "leaf_clusters_to_frame_core": contact("leaf_clusters", "frame_core"),
    }
    crown = attachments["crest_to_frame_core"]
    scrolls = [attachments["scroll_left_to_frame_core"], attachments["scroll_right_to_frame_core"]]
    leaves = attachments["leaf_clusters_to_frame_core"]
    if crown and all(scrolls) and leaves:
        categories = [float(crown["within_threshold"]),
                     float(all(row["within_threshold"] for row in scrolls)),
                     float(leaves["within_threshold"])]
        mounts = [obj for obj in roles.get("mounts", [])]
        mount_rows = []
        for obj in mounts:
            bundle = mesh_bundle([obj])
            distance = sampled_distance(bundle, backing)
            mount_rows.append({"object": obj.name, "minimum_sampled_distance_m": distance,
                               "within_threshold": distance is not None and distance <= 0.001})
        mount_fraction = sum(row["within_threshold"] for row in mount_rows) / len(mount_rows) if mount_rows else 0.0
        result["D5"] = _metric_row(
            rubric, "D5", min(sum(categories) / 3.0, mount_fraction),
            "Independent evaluated-mesh surface-distance samples for attachment role pairs and each rear mount object",
            submeasurements={"attachment_pairs": attachments, "attachment_category_fraction": sum(categories) / 3.0,
                             "mounts": mount_rows, "mounts_within_1mm_fraction": mount_fraction})
    return result


def main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--rubric", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    manifest = args.input.parent / "handoff_manifest.json"
    if not manifest.is_file():
        write(args.out, {"schema_version": "candidate-deterministic-measurements-v1",
                         "task_id": "unknown", "status": "measurement_unavailable",
                         "reason": "handoff_manifest.json missing", "metrics": {}})
        return
    contract = load_json(args.contract)
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from deterministic.probe import run
        run(args.input, args.contract, args.rubric, args.out)
    except Exception as exc:
        write(args.out, {"schema_version": "candidate-deterministic-measurements-v1",
                         "probe_version": "candidate-blender-geometry-v8",
                         "task_id": contract.get("id", "unknown"),
                         "source_blend_sha256": hashlib.sha256(args.input.read_bytes()).hexdigest(),
                         "status": "measurement_unavailable", "metrics": {},
                         "error": {"error_type": type(exc).__name__, "message": str(exc),
                                   "traceback": traceback.format_exc()[-6000:]}})


if __name__ == "__main__":
    main(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
