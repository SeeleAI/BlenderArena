"""Blender-side renderer for the isolated VLM image bundle.

The script is run inside ``blenderarena-harbor:blender-5.1.2``.  Private
construction metadata is read only while the temporary bundle is built; the
output directory receives PNGs and a host-side metadata file, never the source
JSON or a blend file.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector


VIEWS = {
    # The released reference PNGs label the +Y camera position as ``front``
    # (the character faces -Y), so keep the public names aligned with those
    # files rather than with the viewer-facing side of the mesh.
    "front": Vector((0.0, 1.0, 0.0)),
    "back": Vector((0.0, -1.0, 0.0)),
    "left": Vector((-1.0, 0.0, 0.0)),
    "right": Vector((1.0, 0.0, 0.0)),
    "top": Vector((0.0, 0.0, 1.0)),
    "bottom": Vector((0.0, 0.0, -1.0)),
}
RESOLUTION = 640


def parse_args() -> argparse.Namespace:
    argv = sys.argv
    if "--" not in argv:
        raise SystemExit("expected Blender arguments after --")
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--private", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    return parser.parse_args(argv[argv.index("--") + 1:])


def finite_vec(value: Vector) -> bool:
    return all(math.isfinite(float(component)) for component in value)


def is_control_mesh(obj: bpy.types.Object) -> bool:
    name = obj.name.lower()
    return name.startswith(("wgt-", "wgt_")) or "rigify_root" in name or name.endswith("_control")


def scene_bounds() -> tuple[Vector, Vector]:
    depsgraph = bpy.context.evaluated_depsgraph_get()
    points: list[Vector] = []
    for obj in bpy.data.objects:
        if obj.type != "MESH" or obj.hide_render or is_control_mesh(obj):
            continue
        evaluated = obj.evaluated_get(depsgraph)
        for corner in evaluated.bound_box:
            point = evaluated.matrix_world @ Vector(corner)
            if finite_vec(point):
                points.append(point)
    if not points:
        raise RuntimeError("candidate contains no renderable mesh")
    lower = Vector((min(point.x for point in points), min(point.y for point in points), min(point.z for point in points)))
    upper = Vector((max(point.x for point in points), max(point.y for point in points), max(point.z for point in points)))
    return lower, upper


def make_camera(center: Vector, span: float) -> bpy.types.Object:
    camera_data = bpy.data.cameras.new("__vlm_camera")
    camera = bpy.data.objects.new("__vlm_camera", camera_data)
    bpy.context.scene.collection.objects.link(camera)
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = max(float(span) * 1.25, 0.1)
    camera.data.lens = 50.0
    return camera


def configure_scene(camera: bpy.types.Object, center: Vector, span: float) -> None:
    scene = bpy.context.scene
    scene.camera = camera
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_x = RESOLUTION
    scene.render.resolution_y = RESOLUTION
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.film_transparent = False
    scene.render.filepath = ""
    scene.display.shading.light = "STUDIO"
    scene.display.shading.studio_light = "paint.sl"
    # The public reference renders use a neutral gray clay material and a
    # nearly white background.  A fixed single color avoids candidate-specific
    # material colors becoming an additional VLM cue.
    scene.display.shading.color_type = "SINGLE"
    if hasattr(scene.display.shading, "single_color"):
        scene.display.shading.single_color = (0.48, 0.48, 0.48)
    scene.display.shading.background_type = "VIEWPORT"
    if hasattr(scene.display.shading, "background_color"):
        scene.display.shading.background_color = (0.94, 0.94, 0.94)
    scene.display.shading.show_shadows = True
    scene.display.shading.show_cavity = True
    scene.display.shading.cavity_type = "WORLD"
    scene.display.shading.curvature_ridge_factor = 1.5
    scene.display.shading.curvature_valley_factor = 1.0
    if scene.world is None:
        scene.world = bpy.data.worlds.new("__vlm_world")
    scene.world.color = (0.82, 0.82, 0.82)
    camera.location = center
    camera.data.ortho_scale = max(float(span) * 1.25, 0.1)


def aim_camera(camera: bpy.types.Object, center: Vector, direction: Vector, span: float) -> None:
    # The camera is placed far enough away that the orthographic projection is
    # stable, while the target remains the evaluated bounding-box center.
    distance = max(float(span) * 3.0, 3.0)
    camera.location = center + direction.normalized() * distance
    camera.rotation_euler = (center - camera.location).to_track_quat("-Z", "Y").to_euler()


def load_construction(private: Path) -> dict:
    legacy = private / "construction.json"
    if legacy.is_file():
        return json.loads(legacy.read_text(encoding="utf-8"))

    # The random5to10-v9 package keeps the public construction summary free of
    # hidden patch coordinates.  The trusted renderer can reconstruct only the
    # temporary mask geometry from private geometry_damage.json; neither file
    # is copied into the VLM bundle or exposed to the judge.
    summary_path = private / "construction_summary.json"
    damage_path = private / "geometry_damage.json"
    if not summary_path.is_file() or not damage_path.is_file():
        raise RuntimeError("private construction metadata is missing")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    damage = json.loads(damage_path.read_text(encoding="utf-8"))
    if summary.get("patches"):
        return summary
    height = float(damage.get("character_height_m") or summary.get("character_height_m") or 1.0)
    patches = []
    for spec in damage.get("patch_specs") or []:
        center = spec.get("surface_anchor_world")
        if center is None:
            raise RuntimeError(f"private v9 defect has no surface anchor: {spec.get('id')}")
        displacement = float(spec.get("max_displacement_world_m") or 0.0)
        ratio = float(spec.get("max_displacement_height_ratio") or 0.0)
        # This is intentionally a coarse attention hint, not a reconstruction
        # of the hidden vertex mask. Keep the full unmarked views in every judge.
        radius = max(displacement * 1.5, height * max(ratio * 0.8, 0.025))
        patches.append({
            "id": str(spec.get("id", "")),
            "mesh": spec.get("mesh"),
            "center_world": center,
            "radius_world": radius,
            "mode": spec.get("mode"),
            "kind": spec.get("kind"),
            "visible_from": spec.get("visible_from"),
        })
    if not patches:
        raise RuntimeError("private v9 case has no patch specifications")
    summary = dict(summary)
    summary["patches"] = patches
    summary["format"] = "gamegenbench-l303-v9-render-summary"
    return summary


def load_patches(private: Path, construction: dict | None = None) -> list[tuple[Vector, float]]:
    construction = construction or load_construction(private)
    patches = construction.get("patches") or []
    result: list[tuple[Vector, float]] = []
    for patch in patches:
        mesh_name = patch.get("mesh")
        obj = bpy.data.objects.get(mesh_name) if mesh_name else None
        center_value = patch.get("center_world")
        if center_value is None and patch.get("center_local") is not None and obj is not None:
            center_value = list(obj.matrix_world @ Vector(patch["center_local"]))
        if center_value is None:
            continue
        center = Vector(tuple(float(value) for value in center_value))
        radius = patch.get("radius_world")
        if radius is None:
            radius = patch.get("radius_local")
            if radius is not None and obj is not None:
                scale = obj.matrix_world.to_3x3().col[0].length
                radius = float(radius) * max(float(scale), 1e-6)
        if radius is None:
            ratio = patch.get("support_radius_height_ratio")
            radius = float(ratio) * 1.7 if ratio is not None else 0.08
        if finite_vec(center) and math.isfinite(float(radius)) and float(radius) > 0:
            result.append((center, float(radius)))
    return result


def load_defect_patches(private: Path, construction: dict | None = None) -> list[tuple[str, Vector, float]]:
    """Return one private defect center and radius per construction patch.

    The centers are consumed only while producing marked PNGs.  No coordinates
    or private JSON are copied into the later VLM task image.
    """
    construction = construction or load_construction(private)
    patches: list[tuple[str, Vector, float]] = []
    for patch in construction.get("patches") or []:
        defect_id = str(patch.get("id", ""))
        if not defect_id or "/" in defect_id or "\\" in defect_id:
            raise RuntimeError("invalid private defect id")
        mesh_name = patch.get("mesh")
        obj = bpy.data.objects.get(mesh_name) if mesh_name else None
        center_value = patch.get("center_world")
        if center_value is None and patch.get("center_local") is not None and obj is not None:
            center_value = list(obj.matrix_world @ Vector(patch["center_local"]))
        if center_value is None:
            raise RuntimeError(f"private defect {defect_id} has no center")
        center = Vector(tuple(float(value) for value in center_value))
        radius = (
            patch.get("radius_world")
            or patch.get("radius_world_m")
            or patch.get("selection_radius_world_m")
        )
        if radius is None:
            radius = patch.get("radius_local")
            if radius is not None and obj is not None:
                scale = obj.matrix_world.to_3x3().col[0].length
                radius = float(radius) * max(float(scale), 1e-6)
        if radius is None:
            ratio = patch.get("support_radius_height_ratio")
            radius = float(ratio) * 1.7 if ratio is not None else 0.08
        if not finite_vec(center) or not math.isfinite(float(radius)) or float(radius) <= 0:
            raise RuntimeError(f"private defect {defect_id} has invalid geometry")
        patches.append((defect_id, center, float(radius)))
    if not patches:
        raise RuntimeError("private case has no defect patches")
    if len({item[0] for item in patches}) != len(patches):
        raise RuntimeError("private case has duplicate defect ids")
    return patches


def overlay_mask(source: Path, destination: Path, camera: bpy.types.Object,
                 patches: list[tuple[Vector, float]], span: float) -> None:
    image = bpy.data.images.load(str(source), check_existing=False)
    width, height = image.size[:]
    pixels = list(image.pixels[:])
    scale = float(width) / max(float(span) * 1.25, 1e-6)
    scene = bpy.context.scene
    projected: list[tuple[float, float, float]] = []
    for center, radius in patches:
        coordinate = world_to_camera_view(scene, camera, center)
        if coordinate.z <= 0.0:
            continue
        px = float(coordinate.x) * width
        py = float(coordinate.y) * height
        projected.append((px, py, max(8.0, radius * scale)))
    for y in range(height):
        for x in range(width):
            # Blender image pixels are stored bottom-to-top, matching the
            # normalized camera coordinate used above.
            inside = False
            border = False
            for px, py, radius in projected:
                distance = math.hypot(float(x) - px, float(y) - py)
                if distance <= radius:
                    inside = True
                    if distance >= radius * 0.78:
                        border = True
                    break
            if not inside:
                continue
            index = (y * width + x) * 4
            alpha = 0.78 if border else 0.34
            red, green, blue = 0.96, 0.06, 0.03
            pixels[index] = red * alpha + pixels[index] * (1.0 - alpha)
            pixels[index + 1] = green * alpha + pixels[index + 1] * (1.0 - alpha)
            pixels[index + 2] = blue * alpha + pixels[index + 2] * (1.0 - alpha)
            pixels[index + 3] = 1.0
    image.pixels.foreach_set(pixels)
    image.filepath_raw = str(destination)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def main() -> None:
    args = parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "candidate_views").mkdir(exist_ok=True)
    (args.output / "mask_views").mkdir(exist_ok=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.wm.open_mainfile(filepath=str(args.candidate))
    # Rigify widget meshes are implementation controls, not character surface;
    # the released reference renders omit them as well.
    for obj in bpy.data.objects:
        if obj.type == "MESH" and is_control_mesh(obj):
            obj.hide_render = True
    lower, upper = scene_bounds()
    center = (lower + upper) * 0.5
    span = max(float(upper.x - lower.x), float(upper.y - lower.y), float(upper.z - lower.z))
    camera = make_camera(center, span)
    configure_scene(camera, center, span)
    construction = load_construction(args.private)
    patches = load_patches(args.private, construction)
    defect_patches = load_defect_patches(args.private, construction)
    (args.output / "defect_views").mkdir(exist_ok=True)
    for defect_id, _center, _radius in defect_patches:
        (args.output / "defect_views" / defect_id / "reference_views").mkdir(parents=True, exist_ok=True)
        (args.output / "defect_views" / defect_id / "candidate_views").mkdir(parents=True, exist_ok=True)
    directions = dict(VIEWS)
    # The Stacey replacement was rendered from the opposite character-facing
    # convention during case construction.  Its reference files therefore
    # require the front/back pair to be flipped; left/right/top/bottom stay
    # unchanged.  Detect the convention from private construction metadata
    # while it is still inside the temporary build container.
    construction_format = str(construction.get("format", "")).lower()
    construction_case = str(construction.get("case_id", "")).lower()
    if "stacey" in construction_format or "stacey" in construction_case:
        directions["front"], directions["back"] = directions["back"], directions["front"]
    for name, direction in directions.items():
        aim_camera(camera, center, direction, span)
        candidate_path = args.output / "candidate_views" / f"{name}.png"
        bpy.context.scene.render.filepath = str(candidate_path)
        bpy.ops.render.render(write_still=True)
        mask_path = args.output / "mask_views" / f"{name}.png"
        overlay_mask(candidate_path, mask_path, camera, patches, span)
        # Produce one marked reference/candidate pair for every hidden defect.
        # The unmarked six-view pair remains available in every detail task so
        # the highlight cannot hide unrelated edits.
        reference_path = args.reference / f"{name}.png"
        if not reference_path.is_file():
            raise RuntimeError(f"missing public reference view: {reference_path}")
        for defect_id, center_point, radius in defect_patches:
            target = [(center_point, radius)]
            defect_root = args.output / "defect_views" / defect_id
            overlay_mask(
                candidate_path,
                defect_root / "candidate_views" / f"{name}.png",
                camera,
                target,
                span,
            )
            overlay_mask(
                reference_path,
                defect_root / "reference_views" / f"{name}.png",
                camera,
                target,
                span,
            )
    print(json.dumps({"candidate": str(args.candidate), "views": list(VIEWS),
                      "patch_count": len(patches), "defect_count": len(defect_patches),
                      "resolution": [RESOLUTION, RESOLUTION]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
