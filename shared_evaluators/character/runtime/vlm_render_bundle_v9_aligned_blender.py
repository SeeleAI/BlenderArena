"""Render v9 clean/candidate pairs with one camera frame and identical settings.

This script executes only in the offline trusted renderer. The clean scene and
construction JSON stay there; the later model container receives PNGs only.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import bpy

spec = importlib.util.spec_from_file_location('legacy_renderer', '/work/legacy_renderer.py')
legacy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(legacy)


def open_scene(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False)
    for obj in bpy.data.objects:
        if obj.type == 'MESH' and legacy.is_control_mesh(obj):
            obj.hide_render = True
    bpy.context.view_layer.update()


def main():
    args = legacy.parse_args()
    clean = args.private / 'reference/ground_truth.blend'
    if not clean.is_file():
        raise RuntimeError('Aligned v9 rendering requires the trusted clean scene')
    args.output.mkdir(parents=True, exist_ok=True)
    construction = legacy.load_construction(args.private)
    # Freeze framing from the canonical clean scene. Candidate edits cannot
    # change its scale, target or crop, or move the reference highlight.
    open_scene(clean)
    lower, upper = legacy.scene_bounds()
    center = (lower + upper) * 0.5
    span = max(float(upper.x - lower.x), float(upper.y - lower.y), float(upper.z - lower.z))
    defects = legacy.load_defect_patches(args.private, construction)
    patches = legacy.load_patches(args.private, construction)
    for scene_path, group in [(clean, 'reference_views'), (args.candidate, 'candidate_views')]:
        open_scene(scene_path)
        camera = legacy.make_camera(center, span)
        legacy.configure_scene(camera, center, span)
        directory = args.output / group
        directory.mkdir(exist_ok=True)
        for view, direction in legacy.VIEWS.items():
            legacy.aim_camera(camera, center, direction, span)
            target = directory / (view + '.png')
            bpy.context.scene.render.filepath = str(target)
            bpy.ops.render.render(write_still=True)
            if group == 'candidate_views':
                mask = args.output / 'mask_views' / (view + '.png')
                mask.parent.mkdir(exist_ok=True)
                legacy.overlay_mask(target, mask, camera, patches, span)
            for defect_id, point, radius in defects:
                marked = args.output / 'defect_views' / defect_id / group / (view + '.png')
                marked.parent.mkdir(parents=True, exist_ok=True)
                legacy.overlay_mask(target, marked, camera, [(point, radius)], span)
    print(json.dumps({'renderer_revision': 'l303-v9-canonical-frame-paired-20261111',
                      'views': list(legacy.VIEWS), 'defect_count': len(defects),
                      'canonical_camera_center': list(center), 'canonical_span': span,
                      'reference_and_candidate_same_settings': True,
                      'raw_gt_exported': False}))


if __name__ == '__main__':
    main()
