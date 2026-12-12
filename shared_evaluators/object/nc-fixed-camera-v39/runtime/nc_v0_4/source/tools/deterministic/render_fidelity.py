"""Compare actual appearance under verifier-owned cameras and lights.

No material-name pairing, texture matching, channel extraction or per-asset ROI.
"""
from __future__ import annotations

import hashlib
import json,re
from pathlib import Path
import tempfile

import bpy
from mathutils import Matrix, Vector
import numpy as np
from PIL import Image

from .geometry import Unresolved, evaluated_entries, iou


DIRECTIONS = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0),
              (0, 0, 1), (0, 0, -1))


def display_rgb(rgba):
    """Bound HDR highlights without a display-config dependency."""
    rgb = np.maximum(rgba[..., :3], 0)
    return rgb / (1 + rgb)


def appearance_error(a, b):
    common = (a[..., 3] >= .5) & (b[..., 3] >= .5)
    if not common.any():
        return 1.0
    return float(np.abs(display_rgb(a)[common] - display_rgb(b)[common]).mean())


class RenderFidelity:
    def __init__(self, out, samples=16,contract=None,manifest=None):
        if contract is None: raise ValueError('A frozen task rig is required')
        self.contract=contract
        rig_path=Path(__file__).resolve().parents[2]/'private_rigs'/(contract['id']+'.json')
        self.rig=json.loads(rig_path.read_text())
        self.rig_hash=hashlib.sha256(rig_path.read_bytes()).hexdigest()
        self.module_transforms={}
        if contract['id']=='NC-03':
            from ..evidence_repair import module_root
            for i,role in enumerate(['straight','corner','junction_t','doorway']):
                root,objects=module_root(manifest,role)
                rigid=Matrix.Translation(root.matrix_world.translation)@root.matrix_world.to_quaternion().to_matrix().to_4x4()
                transform=Matrix.Translation(Vector((0,i*3,0)))@rigid.inverted()
                for obj in objects:self.module_transforms[re.sub(r'(\.\d{3})+$','',obj.name)]=transform
        self.out = Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.scene = bpy.data.scenes.new('VERIFIER_FIDELITY')
        self.scene.render.engine = 'CYCLES'
        self.scene.cycles.device = 'CPU'
        self.scene.cycles.samples = samples
        self.scene.cycles.seed = 20261114
        self.scene.cycles.use_animated_seed = False
        self.scene.cycles.use_adaptive_sampling = False
        self.scene.cycles.use_denoising = False
        self.scene.cycles.transparent_max_bounces = 64
        self.scene.render.threads_mode = 'FIXED'
        self.scene.render.threads = 8
        self.scene.render.film_transparent = True
        self.scene.render.use_compositing = False
        self.scene.render.use_sequencer = False
        self.scene.render.image_settings.file_format = 'OPEN_EXR'
        self.scene.render.image_settings.color_mode = 'RGBA'
        self.scene.render.image_settings.color_depth = '32'
        self.scene.view_settings.view_transform = 'Raw'
        self.scene.world = bpy.data.worlds.new('VERIFIER_WORLD')
        self.scene.world.use_nodes = True
        self.scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = .05
        camera = bpy.data.cameras.new('VERIFIER_CAMERA')
        self.camera = bpy.data.objects.new(camera.name, camera)
        self.scene.collection.objects.link(self.camera)
        self.scene.camera = self.camera
        camera.type = 'ORTHO'
        camera.clip_start = .00001
        camera.clip_end = 10000
        self.lights = []
        for name in ('key', 'fill', 'rim'):
            data = bpy.data.lights.new('VERIFIER_' + name, 'AREA')
            obj = bpy.data.objects.new(data.name, data)
            self.scene.collection.objects.link(obj)
            self.lights.append(obj)
        self.snapshots = []
        self.artifacts = []
        self.temporary = tempfile.TemporaryDirectory(prefix='nc-fidelity-')

    def snapshot(self, objects, name):
        deps, entries = evaluated_entries(objects)
        # Snapshot references from the original datablocks. Creating meshes and
        # material copies can invalidate evaluated depsgraph object pointers.
        entries = [(obj.original, matrix.copy()) for obj, matrix in entries]
        unit = bpy.context.scene.unit_settings
        scale = unit.scale_length if unit.system != 'NONE' else 1.0
        frozen, materials = [], {}
        for index, (original_object, matrix) in enumerate(entries):
            bpy.context.view_layer.update()
            evaluated = original_object.evaluated_get(deps)
            original_name = original_object.name
            mesh = bpy.data.meshes.new_from_object(evaluated, preserve_all_data_layers=True, depsgraph=deps)
            if not mesh.polygons:
                bpy.data.meshes.remove(mesh)
                continue
            overrides = [slot.material for slot in evaluated.material_slots]
            mesh.materials.clear()
            for original in overrides:
                key = original.as_pointer() if original else None
                if key not in materials:
                    mat = original.copy() if original else None
                    if mat:
                        mat.animation_data_clear()
                        if mat.use_nodes:
                            mat.node_tree.animation_data_clear()
                        # Cycles does not apply the viewport culling flag. Wrap
                        # the complete active surface, including shader groups.
                        if mat.use_nodes and original.use_backface_culling:
                            tree = mat.node_tree
                            output = next((n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output), None)
                            if output and output.inputs['Surface'].is_linked:
                                surface = output.inputs['Surface'].links[0].from_socket
                                geometry = tree.nodes.new('ShaderNodeNewGeometry')
                                transparent = tree.nodes.new('ShaderNodeBsdfTransparent')
                                mix = tree.nodes.new('ShaderNodeMixShader')
                                tree.links.new(geometry.outputs['Backfacing'], mix.inputs[0])
                                tree.links.new(surface, mix.inputs[1])
                                tree.links.new(transparent.outputs[0], mix.inputs[2])
                                tree.links.new(mix.outputs[0], output.inputs['Surface'])
                    materials[key] = mat
                mesh.materials.append(materials[key])
            obj = bpy.data.objects.new(f'VERIFIER_{name}_{index}', mesh)
            self.scene.collection.objects.link(obj)
            obj.matrix_world = self.module_transforms.get(re.sub(r'(\.\d{3})+$','',original_name),Matrix.Identity(4)) @ Matrix.Scale(scale, 4) @ matrix
            obj.hide_render = True
            frozen.append(obj)
        if not frozen:
            raise Unresolved('No evaluated production geometry to render')
        self.snapshots.append(frozen)
        return frozen

    def render(self, snapshot, direction, reference, name, lighting='neutral', height=288, res=320):
        selected = set(snapshot)
        for group in self.snapshots:
            for obj in group:
                obj.hide_render = obj not in selected
        direction = np.asarray(direction, dtype=float)
        labels=['right','left','rear','front','top','bottom']
        index=int(np.argmax([np.dot(direction,d) for d in DIRECTIONS]))
        frame=int(name.split('_',1)[0][1:])
        shot=self.rig['fidelity_cameras'][str(frame)][labels[index]]
        self.camera.matrix_world=Matrix(shot['camera_to_world'])
        self.camera.data.ortho_scale=shot['ortho_scale']
        self.camera.data.clip_start=shot['clip_start'];self.camera.data.clip_end=shot['clip_end']
        center=Vector(shot['target']);extent=shot['ortho_scale']
        preset='backlight' if lighting=='backlight' else 'soft'
        for light,spec in zip(self.lights,self.rig['lighting'][preset]):
            light.matrix_world=Matrix(spec['matrix_world']);light.data.energy=spec['energy']
            light.data.shape=spec['shape'];light.data.size=spec['size']
        self.scene.render.resolution_x = self.scene.render.resolution_y = res
        temp = Path(self.temporary.name) / 'result.exr'
        self.scene.render.filepath = str(temp)
        bpy.ops.render.render(scene=self.scene.name, write_still=True)
        loaded = bpy.data.images.load(str(temp), check_existing=False)
        try:
            pixels = np.empty(res * res * 4, dtype=np.float32)
            loaded.pixels.foreach_get(pixels)
            pixels = pixels.reshape(res, res, 4).copy()
        finally:
            bpy.data.images.remove(loaded)
        if not np.isfinite(pixels).all():
            raise Unresolved('Shader render produced non-finite pixels')
        path = self.out / (name + '.npz')
        np.savez_compressed(path, linear_rgba=pixels)
        rgba = np.dstack((display_rgb(pixels), np.clip(pixels[..., 3], 0, 1)))
        Image.fromarray((np.flipud(rgba) * 255).astype('uint8')).save(path.with_suffix('.png'))
        for artifact in (path, path.with_suffix('.png')):
            self.artifacts.append(dict(file=artifact.name, sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),
                direction=direction.tolist(), lighting=lighting, resolution=res, ortho_scale=extent,
                reference_center=list(center),camera_to_world=shot['camera_to_world'],render_rig_sha256=self.rig_hash,framing_depends_on_submission=False))
        return pixels

    def compare(self, source, target, reference, frame, backlight=False):
        rows = []
        for lighting in (('neutral', 'backlight') if backlight else ('neutral',)):
            for index, direction in enumerate(DIRECTIONS):
                if lighting == 'backlight' and index not in (2, 3):
                    continue
                a = self.render(source, direction, reference, f'f{frame}_{lighting}_v{index}_source', lighting)
                b = self.render(target, direction, reference, f'f{frame}_{lighting}_v{index}_gltf', lighting)
                mask_a, mask_b = a[..., 3] >= .5, b[..., 3] >= .5
                if not mask_a.any():
                    raise Unresolved('Empty source foreground cannot prove fidelity')
                rows.append(dict(view=index, lighting=lighting, iou=iou(mask_a, mask_b),
                                 appearance_mae=appearance_error(a, b)))
        return dict(minimum_iou=min(r['iou'] for r in rows),
                    maximum_appearance_mae=max(r['appearance_mae'] for r in rows), views=rows,
                    method='actual evaluated RGBA; shared frozen task cameras and lighting')

    def close(self):
        self.temporary.cleanup()
