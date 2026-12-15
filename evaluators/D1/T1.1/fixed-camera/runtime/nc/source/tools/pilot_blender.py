"""Offline Blender 5.1.1 pilot inspection/rendering. Never runs submission code."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evidence_repair import (measured_asset_root, native_root_position, measured_modules, module_root,
    variant_binding, evaluated_points, point_box, surface_targets,
    material_override, measure_edit_operations, native_export_context, GEOMETRY)

import bpy
from mathutils import Vector


def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n')


def bbox(objects):
    pts=[]
    deps=bpy.context.evaluated_depsgraph_get()
    for o in objects:
        if o.type not in {'MESH','CURVE','SURFACE','FONT','META'}:continue
        try:
            e=o.evaluated_get(deps)
            pts.extend(e.matrix_world@Vector(c) for c in e.bound_box)
        except Exception:pass
    if not pts:return None
    mn=Vector([min(p[i] for p in pts) for i in range(3)])
    mx=Vector([max(p[i] for p in pts) for i in range(3)])
    return mn,mx


def box_json(objects):
    bb=bbox(objects)
    if bb is None:return None
    mn,mx=bb
    return dict(min_m=list(mn),max_m=list(mx),dimensions_m=list(mx-mn),center_m=list((mn+mx)/2))


def resolve(binding):
    if isinstance(binding,str):binding={'objects':[binding]}
    if not isinstance(binding,dict):return []
    names=set()
    for name in binding.get('objects',[]):
        if name in bpy.data.objects:
            names.add(name)
            obj=bpy.data.objects[name]
            if obj.type=='EMPTY' and obj.instance_type!='COLLECTION':
                names.update(child.name for child in obj.children_recursive)
    for name in binding.get('collections',[]):
        col=bpy.data.collections.get(name)
        if col:names.update(o.name for o in col.all_objects)
    objects=[]
    for name in sorted(names):
        o=bpy.data.objects[name]
        if o.type in {'MESH','CURVE','SURFACE','FONT','META'}:objects.append(o)
        if o.type=='EMPTY' and o.instance_type=='COLLECTION' and o.instance_collection:
            # Record collection instances explicitly. Rendering retains native instance transform.
            objects.append(o)
    return objects


def lod_binding(manifest,name,variant=None):
    rows=manifest.get('lods',{})
    normalize=lambda text:''.join(c for c in text.casefold() if c.isalnum()).removeprefix('variant')
    wanted=normalize((variant or '')+name)
    matches=[v for k,v in rows.items() if normalize(k)==wanted]
    if len(matches)>1:raise ValueError('Ambiguous duplicate LOD level declarations')
    if matches:return matches[0]
    if variant is not None:
        levels=[v for k,v in rows.items() if normalize(k)==normalize(name)]
        variants=[v for k,v in manifest.get('roles',{}).items() if normalize(k)==normalize(variant)]
        if len(levels)>1 or len(variants)>1:raise ValueError('Ambiguous independent LOD/variant bindings')
        if levels and variants:
            variant_names={o.name for o in resolve(variants[0])}
            selected=sorted(o.name for o in resolve(levels[0]) if o.name in variant_names)
            if selected:return {'objects':selected}
    return {}


def mesh_statistics(objects):
    deps=bpy.context.evaluated_depsgraph_get()
    rows=[]
    for o in objects:
        if o.type not in {'MESH','CURVE','SURFACE','FONT','META'}:continue
        try:
            e=o.evaluated_get(deps);m=e.to_mesh()
            m.calc_loop_triangles()
            rows.append(dict(object=o.name,vertices=len(m.vertices),triangles=len(m.loop_triangles),
                             material_slots=len(m.materials),hide_render=o.hide_render))
            e.to_mesh_clear()
        except Exception as exc:rows.append(dict(object=o.name,error=type(exc).__name__))
    return dict(triangles=sum(r.get('triangles',0) for r in rows),objects=rows,
                limitation='Object meshes only; collection/GN instances must be measured separately before budget can score')


def main():
    p=argparse.ArgumentParser();p.add_argument('--input',required=True);p.add_argument('--contract',required=True)
    p.add_argument('--out',required=True);p.add_argument('--device',default='CPU')
    p.add_argument('--detail-supplement',action='store_true')
    p.add_argument('--lod-supplement',action='store_true')
    p.add_argument('--transmission-supplement',action='store_true')
    p.add_argument('--state-supplement',action='store_true')
    p.add_argument('--interface-supplement',action='store_true')
    p.add_argument('--material-swatch-supplement',action='store_true')
    p.add_argument('--role-edit-supplement',action='store_true')
    p.add_argument('--role-edit-rear-supplement',action='store_true')
    p.add_argument('--surface-supplement',action='store_true')
    p.add_argument('--downstream-state-supplement',action='store_true')
    p.add_argument('--assembly-interface-supplement',action='store_true')
    p.add_argument('--evidence-repair-supplement',action='store_true')
    p.add_argument('--validation-views',default='')
    p.add_argument('--validation-scale',type=float,default=1.0)
    args=p.parse_args(sys.argv[sys.argv.index('--')+1:])
    out=Path(args.out);out.mkdir(parents=True,exist_ok=True)
    source=Path(args.input);contract=json.loads(Path(args.contract).read_text())
    manifest_path=source.parent/'handoff_manifest.json'
    try:manifest=json.loads(manifest_path.read_text())
    except Exception as exc:manifest={};write(out/'manifest_error.json',dict(error_type=type(exc).__name__))
    bpy.ops.wm.open_mainfile(filepath=str(source),load_ui=False,use_scripts=False)
    scene=bpy.context.scene
    scene.frame_set(1)
    scale=scene.unit_settings.scale_length if scene.unit_settings.system!='NONE' else 1.0
    original_objects=list(scene.objects)
    original_visibility={o.name:o.hide_render for o in original_objects}
    original_collection_visibility={c.name:c.hide_render for c in bpy.data.collections}
    candidates=[o for o in original_objects if o.type in {'MESH','CURVE','SURFACE','FONT','META','EMPTY'}]
    roles={k:resolve(v) for k,v in manifest.get('roles',{}).items()}
    renderable_names=set()
    def renderable_collection(collection,parent_hidden=False):
        hidden=parent_hidden or collection.hide_render
        if not hidden:renderable_names.update(o.name for o in collection.objects if not o.hide_render)
        for child in collection.children:renderable_collection(child,hidden)
    renderable_collection(scene.collection)
    visible=[o for o in candidates if o.name in renderable_names and o.type!='EMPTY']
    lod0=resolve(lod_binding(manifest,'lod0'))
    if lod0:visible=[o for o in lod0 if o.type!='EMPTY']
    from fixed_render import production_objects,render_fixed
    visible,production_boundary=production_objects(manifest,original_objects,renderable_names,lod0)
    if not visible:
        write(out/'INSPECTION.json',dict(status='submission_invalid',reason='No valid visible geometry'))
        return
    asset_names={o.name for o in visible}
    # Role/LOD evidence must not disappear because an ancestor collection was hidden.
    # We explicitly select object visibility in each evaluator view below.
    for collection in bpy.data.collections:
        collection.hide_render=False;collection.hide_viewport=False
    for obj in candidates:obj.hide_viewport=False
    def include_layers(layer):
        layer.exclude=False;layer.hide_viewport=False
        for child in layer.children:include_layers(child)
    include_layers(bpy.context.view_layer.layer_collection)
    def set_visible(objs):
        names={o.name for o in objs}
        for o in candidates:
            o.hide_render=o.name not in names
            try:o.hide_set(False)
            except Exception:pass
        bpy.context.view_layer.update()
    set_visible(visible)
    inspection=dict(status='opened',blender_version=bpy.app.version_string,unit_scale=scale,
        file_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),manifest=manifest,
        overall_bbox=box_json(visible),roles={},states=[],meshes=mesh_statistics(visible),
        existing_animations=[dict(name=a.name,frame_range=list(a.frame_range)) for a in bpy.data.actions],
        images=[dict(name=i.name,size=list(i.size),channels=i.channels,packed=bool(i.packed_file),filepath=i.filepath) for i in bpy.data.images if i.type not in {'RENDER_RESULT','COMPOSITING'}],
        source_scripts_executed=False,
        original_object_visibility=original_visibility,original_collection_visibility=original_collection_visibility,
        resources=[dict(name=i.name,kind='image',packed=bool(i.packed_file),source=i.source,
            available=bool(i.packed_file) or i.source=='GENERATED' or (bool(i.filepath) and Path(bpy.path.abspath(i.filepath)).is_file()))
            for i in bpy.data.images if i.type not in {'RENDER_RESULT','COMPOSITING'}],
        libraries=[dict(filepath=l.filepath,available=Path(bpy.path.abspath(l.filepath)).is_file()) for l in bpy.data.libraries])
    root_obj, root_method=measured_asset_root(manifest)
    inspection['production_boundary']=production_boundary
    inspection['asset_root_position']=native_root_position(root_obj)
    inspection['asset_root_measurement']=dict(method=root_method,object=root_obj.name if root_obj else None)
    if contract['id']=='NC-03':inspection['module_local_measurements']=measured_modules(manifest)
    envelope_objects=[o for o in visible if o.name not in {p.name for role in contract.get('envelope_exclude_roles',[]) for p in roles.get(role,[])}]
    inspection['envelope_bbox']=box_json(envelope_objects)
    for role in contract['required_roles']:
        objects=roles.get(role,[])
        binding=manifest.get('roles',{}).get(role,{})
        material_names=binding.get('materials',[]) if isinstance(binding,dict) else []
        production_objects=[o for o in objects if o.name in asset_names]
        inspection['roles'][role]=dict(objects=[o.name for o in objects],bbox=box_json(objects),
            production_objects=[o.name for o in production_objects],production_bbox=box_json(production_objects),mesh_statistics=mesh_statistics(objects),
            material_resources=[dict(name=name,exists=name in bpy.data.materials) for name in material_names])
    for row in contract['states']:
        if row.get('owner')=='verifier':continue
        scene.frame_set(row['frame'])
        inspection['states'].append(dict(frame=row['frame'],name=row['name'],bbox=box_json(visible),roles={k:box_json(v) for k,v in roles.items()}))
    scene.frame_set(1)
    write(out/'INSPECTION.json',inspection)
    render_fixed(scene,source,contract,manifest,visible,roles,inspection,out,args)

if __name__=='__main__':
    try:main()
    except Exception:
        traceback.print_exc();raise
