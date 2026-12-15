"""Blender 5.1 worker. Source-anchored perspective cameras, actual PBR/alpha/Z."""
from __future__ import annotations
import json, math, sys, traceback
from pathlib import Path
import bpy
from mathutils import Vector
sys.path.insert(0, str(Path(__file__).parent))
import render_audit as audit


def select(scene, tier):
    tagged = [c for c in scene.collection.children if c.get('benchmark_lod') is not None]
    found = [c for c in tagged if type(c.get('benchmark_lod')) is int and c['benchmark_lod'] == tier]
    if len(found) != 1:
        raise ValueError('unique_integer_lod_collection_required')
    for c in tagged:
        c.hide_render = c != found[0]


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')


def main(job):
    out = Path(job['output']); out.mkdir(parents=True, exist_ok=True)
    audit.ALLOW_RELATIVE = True
    if job.get('worklight'):
        audit.SELECT_TIER = lambda scene: select(scene, job['tier'])
    summary, tris = audit.audit(Path(job['asset']))
    layers = [(summary, tris)] + summary.pop('_extra_layers', [])
    clean = [{k: v for k, v in row.items() if not k.startswith('_')} for row, ts in layers if ts]
    if summary.get('status') != 'ok':
        write(out/'manifest.json', {'status': summary.get('status', 'measurement_error'), 'audit': summary}); return
    invalid = any(not row['resources']['ok'] or row['animated'] or not row['finite'] for row in clean)
    if not clean or invalid:
        write(out/'manifest.json', {'status': 'submission_invalid', 'code': 'static_asset_or_active_resources_invalid', 'layers': clean}); return
    bounds = job.get('source_bounds') or summary['bounds']
    if job.get('audit_only'):
        write(out/'manifest.json', {'status': 'ok', 'bounds': bounds, 'layers': clean}); return
    bpy.ops.wm.open_mainfile(filepath=job['asset'], load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    if job.get('worklight'): select(scene, job['tier'])
    for ob in list(scene.objects):
        if ob.type in {'CAMERA', 'LIGHT'}: bpy.data.objects.remove(ob, do_unlink=True)
    scene.use_nodes = False; scene.render.use_sequencer = False; scene.render.use_border = False
    scene.render.use_crop_to_border = False; scene.render.use_freestyle = False
    if scene.sequence_editor: scene.sequence_editor_clear()
    scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = job['profile']['samples']
    scene.cycles.seed = 8173; scene.cycles.use_animated_seed = False; scene.cycles.use_denoising = False
    scene.render.resolution_percentage = 100; scene.render.film_transparent = True
    scene.render.pixel_aspect_x = 1; scene.render.pixel_aspect_y = 1
    scene.render.use_motion_blur = False
    scene.view_settings.view_transform = 'AgX'; scene.view_settings.look = 'None'
    scene.view_settings.exposure = 0; scene.view_settings.gamma = 1; scene.view_settings.use_curve_mapping = False
    scene.world = bpy.data.worlds.new('GeneralLODEvaluatorWorld'); scene.world.use_nodes = True
    scene.world.node_tree.nodes['Background'].inputs[0].default_value = (.18, .18, .18, 1)
    scene.world.node_tree.nodes['Background'].inputs[1].default_value = .5
    lo, hi = Vector(bounds['min']), Vector(bounds['max']); center = (lo + hi) / 2; D = (hi - lo).length
    if not D > 0: raise ValueError('empty_reference_bounds')
    corners = [Vector((x,y,z)) for x in [lo.x,hi.x] for y in [lo.y,hi.y] for z in [lo.z,hi.z]]
    bpy.ops.object.camera_add(); camera = bpy.context.object; scene.camera = camera
    camera.data.type = 'PERSP'; camera.data.sensor_width = 36; camera.data.sensor_fit = 'HORIZONTAL'
    fov = math.radians(job['profile']['fov_degrees']); camera.data.lens = 36/(2*math.tan(fov/2))
    camera.data.clip_start = max(D*1e-5, 1e-6); camera.data.clip_end = D*200
    lights = []
    for offset, energy in [((1,-2,3),350),((-2,-1,1.5),180),((0,2,2),200)]:
        bpy.ops.object.light_add(type='AREA', location=center+Vector(offset)*D)
        light = bpy.context.object; light.data.energy = energy*D*D; light.data.shape='DISK'; light.data.size = 2*D
        light.rotation_euler=(center-light.location).to_track_quat('-Z','Y').to_euler();lights.append(light)
    rows=[]
    for layer_row in clean:
        layer_name = layer_row['view_layer']; layer = scene.view_layers.get(layer_name)
        if layer is None: raise ValueError('delivery_layer_disappeared')
        layer.use_pass_z = True
        for scale in job['scales']:
            size = job['profile']['canvas_px'][scale]; target = job['profile']['max_longest_px'][scale]
            scene.render.resolution_x = size; scene.render.resolution_y = size
            focal = .5*size/math.tan(fov/2)
            for view_index, (az, el) in enumerate(job['profile']['views_degrees']):
                if job.get('view_indices') is not None and view_index not in job['view_indices']: continue
                if view_index == 8 and job.get('omit_jitter'): continue
                a,e = math.radians(az),math.radians(el)
                direction=Vector((math.cos(e)*math.cos(a),math.cos(e)*math.sin(a),math.sin(e)))
                quat=(-direction).to_track_quat('-Z','Y'); right=quat@Vector((1,0,0)); up=quat@Vector((0,1,0))
                coords=[((p-center).dot(right),(p-center).dot(up),(p-center).dot(direction)) for p in corners]
                near=max(z for x,y,z in coords)+D*.001; far=near+D*100
                for _ in range(45):
                    mid=(near+far)/2
                    xs=[focal*x/(mid-z) for x,y,z in coords]; ys=[focal*y/(mid-z) for x,y,z in coords]
                    if max(max(xs)-min(xs),max(ys)-min(ys))>target: near=mid
                    else: far=mid
                camera.location=center+direction*far; camera.rotation_euler=quat.to_euler()
                for lighting in range(2 if view_index<8 else 1):
                    if job.get('lighting_indices') is not None and lighting not in job['lighting_indices']: continue
                    for i, light in enumerate(lights):
                        light.data.energy=[350,180,200][i]*D*D*(1 if lighting==0 else [0.3,1.7,0.7][i])
                    stem=f'{len(rows):04d}_{scale}_v{view_index:02d}_l{lighting}_layer{len(clean)}'
                    exr=out/(stem+'.exr'); png=out/(stem+'.png')
                    scene.render.image_settings.media_type='MULTI_LAYER_IMAGE';scene.render.image_settings.file_format='OPEN_EXR_MULTILAYER'
                    scene.render.image_settings.use_exr_interleave=True;scene.render.image_settings.color_depth='32'
                    scene.render.filepath=str(exr)
                    bpy.ops.render.render(write_still=True, layer=layer_name)
                    scene.render.image_settings.media_type='IMAGE';scene.render.image_settings.file_format='PNG'
                    scene.render.image_settings.color_mode='RGBA';scene.render.image_settings.color_depth='8'
                    bpy.data.images['Render Result'].save_render(str(png), scene=scene)
                    rows.append({'scale':scale,'view':view_index,'lighting':lighting,'layer':layer_name,
                                 'longest_px':target,'png':str(png),'exr':str(exr),'camera_distance':far})
                    write(out/'progress.json',{'rendered':len(rows)})
    write(out/'manifest.json',{'status':'ok','bounds':bounds,'diagonal':D,'layers':clean,'frames':rows})


if __name__ == '__main__':
    path=Path(sys.argv[sys.argv.index('--')+1]);job=json.loads(path.read_text())
    try: main(job)
    except Exception as exc:
        traceback.print_exc(); Path(job['output']).mkdir(parents=True,exist_ok=True)
        write(Path(job['output'])/'manifest.json',{'status':'evaluation_error','code':'render_worker_failed','error_type':type(exc).__name__})
        raise
