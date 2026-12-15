"""Task-specific adapters for independently measured deterministic metrics.

The Blender probe owns geometric measurement. This module converts verifier
facts into rubric observations and deliberately leaves missing facts unresolved.
"""
from __future__ import annotations

import json
import hashlib
import math
import struct
from pathlib import Path

from evaluator.score import interpolate


FRONT_PAIRS = {
    "NC-01": ("screen_glass", "rear_shell"),
    "NC-02": ("door", "cabinet_shell"),
    "NC-04": ("brew_group", "outer_shell"),
    "NC-05": ("lens_board", "body"),
    "NC-08": ("mirror_glass", "backing"),
}


def fingerprint(document):
    return hashlib.sha256(json.dumps(document, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':')).encode()).hexdigest()


def _metric(profile, metric_id):
    return next((row for row in profile["metrics"] if row["id"] == metric_id), None)


def requires_blender_probe(profile, contract):
    """Only game export roundtrips or explicitly deterministic geometry checks need Blender."""
    active = {row["id"] for row in profile["metrics"] if row.get("kind") == "deterministic"}
    return bool(active.intersection({"D2", "D4", "D5"}) or
                (contract.get("domain") == "game" and "D3" in active))


def _box(inspection, contract):
    state_name = contract.get("envelope_state")
    if state_name:
        for state in inspection.get("states", []):
            if state.get("name") == state_name and state.get("bbox"):
                excluded = set(contract.get("envelope_exclude_roles", []))
                if excluded:
                    boxes = [row for role, row in state.get("roles", {}).items()
                             if role not in excluded and isinstance(row, dict) and row.get("min_m") and row.get("max_m")]
                    if not boxes:
                        return None
                    mn = [min(float(row["min_m"][axis]) for row in boxes) for axis in range(3)]
                    mx = [max(float(row["max_m"][axis]) for row in boxes) for axis in range(3)]
                    return {"min_m": mn, "max_m": mx, "dimensions_m": [mx[i] - mn[i] for i in range(3)]}
                return state["bbox"]
        return None
    return inspection.get("envelope_bbox") or inspection.get("overall_bbox")


def _row(metric, value, proof, **details):
    return dict(status="measured", value=float(value), unit=metric["unit"],
                evidence=metric["evidence"], proof=proof, **details)


def _d1(profile, contract, inspection):
    metric = _metric(profile, "D1")
    if metric is None:
        return None
    scale = inspection.get("unit_scale", 1.0)
    if not isinstance(scale, (int, float)) or not math.isfinite(scale) or scale <= 0:
        return None
    target = contract.get("nominal_dimensions_m")
    if not isinstance(target, list) or len(target) != 3 or any(v <= 0 for v in target):
        return None
    if contract["id"] == "NC-03":
        names = ("straight", "corner", "junction_t", "doorway")
        measured = inspection.get('module_local_measurements', {})
        if any(not measured.get(name, {}).get('local_bbox') for name in names):
            return None
        errors = {}
        for name in names:
            local = measured[name]['local_bbox']
            errors[name] = [abs(float(v) * scale - float(t)) / float(t)
                           for v, t in zip(local['dimensions_m'], target)]
            errors[name].append(abs(float(local['min_m'][2]) * scale) / target[2])
            # The grid is centered on the native module origin in X/Y.
            errors[name].extend(abs(float(local['center_m'][axis]) * scale) / target[axis]
                                for axis in (0, 1))
        return _row(metric, max(max(values) for values in errors.values()),
            'Evaluated native geometry in each module root rigid local frame; actual scale retained; catalog placement excluded per public R1',
            module_relative_errors=errors, module_measurements=measured)
    box = _box(inspection, contract)
    root = inspection.get("asset_root_position")
    if not box or not isinstance(root, list) or len(root) != 3:
        return None
    dimensions = box.get("dimensions_m")
    bottom = box.get("min_m")
    if not isinstance(dimensions, list) or len(dimensions) != 3 or not isinstance(bottom, list) or len(bottom) != 3:
        return None

    if contract["id"] == "NC-07":
        heights = contract.get("variant_heights_m")
        roles = inspection.get("roles", {})
        variants = {"variant_a": "A", "variant_b": "B", "variant_c": "C"}
        if not isinstance(heights, list) or len(heights) != 3 or any(not roles.get(role, {}).get("bbox") for role in variants):
            return None
        errors = {}
        for index, (role, variant) in enumerate(variants.items()):
            record = roles[role]
            # A variant role may contain both LODs. Hidden meshes can retain an
            # unevaluated armature transform and inflate the combined bounds.
            # Only the verifier's active production representation may supply
            # this measurement; do not infer dimensions from authored metadata.
            variant_box = record.get("production_bbox")
            if variant_box is None:
                hidden = any(row.get("hide_render") for row in record.get("mesh_statistics", {}).get("objects", []))
                hidden = hidden or any(inspection.get("original_object_visibility", {}).get(name, False)
                                       for name in record.get("objects", []))
                if hidden:
                    return None
                variant_box = record["bbox"]
            dims = variant_box["dimensions_m"]
            h_target = float(heights[index])
            footprint_limit = contract.get("plant_footprint_limit_m", [0.8, 0.8])
            errors[role] = {
                "height_relative_error": abs(float(dims[2]) * scale - h_target) / h_target,
                "footprint_excess_normalized": max(0.0, float(dims[0]) * scale - footprint_limit[0],
                                                    float(dims[1]) * scale - footprint_limit[1]) /
                    max(footprint_limit),
                "root_z_normalized": abs(float(variant_box["min_m"][2]) * scale) / h_target,
            }
        worst = max(v for row in errors.values() for v in row.values())
        return _row(metric, worst,
                    "Per-variant evaluated active-production mesh bounds, excluding hidden alternative LODs; mesh-root Z rather than object origin",
                    variant_errors=errors)

    actual = [float(v) * scale for v in dimensions]
    errors = [abs(a - float(b)) / float(b) for a, b in zip(actual, target)]
    worst = max(errors + [abs(float(v) * scale) / float(target[2]) for v in root] +
                [abs(float(bottom[2]) * scale) / float(target[2])])
    oriented = None
    if contract["id"] in FRONT_PAIRS:
        front, rear = FRONT_PAIRS[contract["id"]]
        front_box = inspection.get("roles", {}).get(front, {}).get("bbox")
        rear_box = inspection.get("roles", {}).get(rear, {}).get("bbox")
        if not front_box or not rear_box:
            return None
        oriented = float(front_box["center_m"][1]) < float(rear_box["center_m"][1])
        if not oriented:
            worst = max(worst, float(metric["knots"][-1][0]))
    return _row(metric, worst,
                "Envelope-state evaluated world bounds, asset-root position, bottom Z" +
                (" and independently measured front/rear role centers" if oriented is not None else ""),
                actual_dimensions_m=actual, dimension_relative_errors=errors,
                asset_root_position_m=[float(v) * scale for v in root],
                bottom_z_m=float(bottom[2]) * scale,
                **({"front_to_back_order_correct": oriented} if oriented is not None else {}))


def _file_measurements(profile, contract, directory, inspection):
    """Read measurements emitted by the verifier Blender probe, never the submission."""
    known = {row["id"]: row for row in profile["metrics"] if row["kind"] == "deterministic"}
    accepted = {}
    directory = Path(directory)
    paths = [directory / "DETERMINISTIC_MEASUREMENTS.json"]
    paths.extend(sorted(directory.glob("deterministic_probe*/DETERMINISTIC_MEASUREMENTS.json")))
    def revision_order(path):
        try:
            packet = json.loads(path.read_text())
            return (int(packet.get('probe_version', '').rsplit('v', 1)[-1]), path.stat().st_mtime_ns)
        except (OSError, ValueError, TypeError):
            return (0, 0)
    paths.sort(key=revision_order)
    for path in paths:
        if not path.is_file():
            continue
        try:
            packet = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if (packet.get("schema_version") != "candidate-deterministic-measurements-v1" or
                packet.get("probe_version") not in {"candidate-blender-geometry-v7", "candidate-blender-geometry-v8", "candidate-blender-geometry-v9"} or
                packet.get("task_id") != profile["id"]):
            continue
        if contract.get('version') == '0.3.0-design-practical' and packet.get('probe_version') != 'candidate-blender-geometry-v9':
            continue
        if packet.get('probe_version') == 'candidate-blender-geometry-v9':
            if (packet.get('rubric_fingerprint') != fingerprint(profile) or
                packet.get('contract_fingerprint') != fingerprint(contract)):
                continue
        source_sha = inspection.get("file_sha256")
        if not source_sha or packet.get("source_blend_sha256") != source_sha:
            continue
        if packet['probe_version'] in {'candidate-blender-geometry-v8', 'candidate-blender-geometry-v9'}:
            glb = directory / 'submission' / 'model.glb'
            if not glb.is_file() and directory.name.startswith('deterministic_'):
                glb = directory.parent / 'submission' / 'model.glb'
            current_glb_sha = _sha(glb) if glb.is_file() else None
            if packet.get('source_glb_sha256') != current_glb_sha:
                continue
        metrics = packet.get("metrics")
        if not isinstance(metrics, dict):
            continue
        for metric_id, row in metrics.items():
            metric = known.get(metric_id)
            if metric is None or not isinstance(row, dict) or row.get("status") != "measured":
                continue
            value = row.get("value")
            evidence = row.get("evidence")
            proof = row.get("proof")
            submeasurements = row.get("submeasurements")
            if (row.get("unit") != metric["unit"] or isinstance(value, bool) or
                    not isinstance(value, (int, float)) or not math.isfinite(value) or
                    evidence != metric["evidence"] or not isinstance(proof, str) or not proof.strip() or
                    not isinstance(submeasurements, dict) or not submeasurements):
                continue
            rendered = submeasurements.get('render_evidence')
            if rendered:
                try:
                    render_root = path.parent / 'shader_fidelity'
                    receipt = render_root / rendered['file']
                    if receipt.parent.resolve() != render_root.resolve() or _sha(receipt) != rendered['sha256']:
                        continue
                    artifacts = json.loads(receipt.read_text())['artifacts']
                    if len(artifacts) != rendered['artifact_count']:
                        continue
                    valid = all((render_root / a['file']).resolve().parent == render_root.resolve() and
                                _sha(render_root / a['file']) == a['sha256'] for a in artifacts)
                    if not valid:
                        continue
                except (OSError, ValueError, KeyError, TypeError):
                    continue
            accepted[metric_id] = dict(row, probe_version=packet['probe_version'],
                                       measurement_file=path.relative_to(directory).as_posix())
    return accepted


def _editability(profile, contract, inspection, directory):
    cid = contract["id"]
    if contract.get('domain') != 'film':
        return None
    metric = _metric(profile, "D3")
    if metric is None:
        return None
    required_roles = contract.get("required_roles", [])
    roles = inspection.get("roles", {})
    nonempty_roles = sum(
        bool(roles.get(role, {}).get("objects")) and
        int(roles.get(role, {}).get("mesh_statistics", {}).get("triangles", 0)) > 0
        for role in required_roles
    )
    role_fraction = nonempty_roles / len(required_roles) if required_roles else 0.0
    resources = inspection.get("resources", []) + inspection.get("libraries", [])
    resource_fraction = sum(bool(row.get("available")) for row in resources) / len(resources) if resources else 1.0
    authored = [state for state in contract.get("states", []) if state.get("owner") != "verifier"]
    actual_states = {state.get("frame"): state for state in inspection.get("states", [])}
    states_valid = bool(authored) and all(
        row["frame"] in actual_states and actual_states[row["frame"]].get("name") == row.get("name") and
        actual_states[row["frame"]].get("bbox") for row in authored
    )
    operations = []
    replay_rows = []
    swap = inspection.get("material_swap")
    if cid in {"NC-04", "NC-05"}:
        operations.append(bool(swap and swap.get("exact_role_only")))
    else:
        replay_path = Path(directory) / "ROLE_EDIT_REPLAY.json"
        if replay_path.is_file():
            try:
                replay = json.loads(replay_path.read_text())
                replay_rows = replay.get("operations", [])
            except (OSError, ValueError):
                replay_rows = []
        if not replay_rows:
            if swap:
                operations.append(bool(swap.get("exact_role_only")))
            operations.extend(bool(row.get("exact_role_only")) for row in inspection.get("hide_operations", []))
        else:
            operations.extend(bool(row.get("exact_target_only", row.get("exact_role_only"))) for row in replay_rows)
    operation_fraction = sum(operations) / len(operations) if operations else 0.0
    if contract.get('static_only'):
        # The new static briefs promise independent edits for every role.
        # A partial replay or one successful global swap cannot prove that.
        successful_roles = {row.get('role') for row in replay_rows
                            if row.get('exact_target_only', row.get('exact_role_only')) is True}
        operation_fraction = len(successful_roles.intersection(required_roles)) / len(required_roles) if required_roles else 0.0
    cold_open = inspection.get("status") == "opened" and inspection.get("source_scripts_executed") is False
    value = min(role_fraction, resource_fraction, float(states_valid), float(cold_open), operation_fraction)
    return _row(metric, value,
                "Independent Blender cold-open receipt, resolved role geometry, resource checks, authored-state evaluation and object-level edit replay",
                submeasurements={"nonempty_role_fraction": role_fraction,
                                 "available_resource_fraction": resource_fraction,
                                 "authored_states_valid": states_valid,
                                 "cold_open_scripts_disabled": cold_open,
                                 "successful_edit_operation_fraction": operation_fraction,
                                 "successful_edit_operations": sum(operations),
                                 "total_edit_operations": len(operations)})


def _budget_lower_bound(profile, contract, inspection, directory):
    metric = _metric(profile, "D4")
    if metric is None or metric.get("kind") != "deterministic" or contract["id"] not in {"NC-01", "NC-02"}:
        return None
    budgets = contract.get("budgets", {})
    triangle_budget = budgets.get("lod0_triangles")
    if not isinstance(triangle_budget, (int, float)) or triangle_budget <= 0:
        return None
    source_meshes = inspection.get("meshes", {}).get("objects", [])
    bounds = {"lod0_triangles": sum(int(row.get("triangles", 0)) for row in source_meshes) / triangle_budget}
    matched = []
    glb = Path(directory) / "submission" / "model.glb"
    draw_budget = budgets.get("draw_primitives")
    if glb.is_file() and isinstance(draw_budget, (int, float)) and draw_budget > 0:
        try:
            with glb.open("rb") as file:
                magic, version, declared_size = struct.unpack("<III", file.read(12))
                chunk_length, chunk_type = struct.unpack("<II", file.read(8))
                if magic != 0x46546C67 or version != 2 or chunk_type != 0x4E4F534A or declared_size != glb.stat().st_size:
                    raise ValueError("Invalid GLB header")
                if chunk_length > declared_size - 20:
                    raise ValueError("Invalid GLB JSON chunk length")
                doc = json.loads(file.read(chunk_length))
            names = {row.get("object") for row in source_meshes}
            seen = set()
            nodes = doc.get("nodes", [])
            meshes = doc.get("meshes", [])

            def walk(index):
                if index in seen or not isinstance(index, int) or not 0 <= index < len(nodes):
                    return
                seen.add(index)
                node = nodes[index]
                if node.get("name") in names and isinstance(node.get("mesh"), int):
                    mesh_index = node["mesh"]
                    if 0 <= mesh_index < len(meshes):
                        count = len(meshes[mesh_index].get("primitives", []))
                        matched.append(dict(node=index, name=node["name"], primitive_count=count))
                for child in node.get("children", []):
                    walk(child)

            scene_index = doc.get("scene", 0)
            scenes = doc.get("scenes", [])
            if not 0 <= scene_index < len(scenes):
                raise ValueError("Invalid GLB scene index")
            for index in scenes[scene_index].get("nodes", []):
                walk(index)
            if matched:
                bounds["draw_primitives"] = sum(row["primitive_count"] for row in matched) / draw_budget
        except (OSError, ValueError, KeyError, IndexError, TypeError, struct.error, json.JSONDecodeError):
            matched = []

    # The current rubric has a flat minimum once any bound reaches its final
    # over-budget knot. Never infer an intermediate score from a lower bound.
    lower = max(bounds.values(), default=0.0)
    if float(interpolate(lower, metric["knots"])) != 0.0:
        return None
    try:
        path = Path(directory) / "BUDGET_LOWER_BOUND.json"
        path.write_text(json.dumps({"bounds": bounds, "matched_lod0_nodes": matched,
                                    "glb_sha256": _sha(glb) if glb.is_file() else None,
                                    "source": "Independent evaluated source geometry and exact-name GLB lower bound"},
                                   ensure_ascii=False, indent=2) + "\n")
    except OSError:
        pass
    return _row(metric, lower,
                "Independently measured lower budget bound already maps to zero under the public monotonic budget rule",
                measurement_is_lower_bound=True, verified_ratio_lower_bounds=bounds)


def _sha(path):
    import hashlib
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def measured_observations(profile, contract, inspection, directory):
    """Return only observations supported by verifier-generated, task-matched facts."""
    observed = _file_measurements(profile, contract, directory, inspection)
    d1 = _d1(profile, contract, inspection)
    if d1 is not None:
        observed["D1"] = d1
    d3 = _editability(profile, contract, inspection, directory)
    if d3 is not None:
        observed["D3"] = d3
    d4 = _budget_lower_bound(profile, contract, inspection, directory)
    if d4 is not None:
        observed["D4"] = d4
    return observed

