"""Draft extractor; based on pinned legacy extractor, never edits a source blend.

Includes evaluated curves/surfaces/text/metaballs when convertible to triangles.
Materials, embedded cameras and agent lighting cannot alter geometric evidence.
"""
import json,sys
from pathlib import Path
import bpy
import numpy as np

dest=Path(sys.argv[sys.argv.index('--')+1])
for obj in bpy.data.objects:
    obj.hide_viewport=False
    try: obj.hide_set(False)
    except RuntimeError: pass
    for modifier in obj.modifiers:
        modifier.show_viewport=modifier.show_render
        if modifier.show_render and modifier.type in {'SUBSURF','MULTIRES'}:
            level=modifier.render_levels
            if bpy.context.scene.render.use_simplify:
                level=min(level,bpy.context.scene.render.simplify_subdivision_render)
            modifier.levels=level
for collection in bpy.data.collections: collection.hide_viewport=False
allowed=set()
def visit_layer(layer,blocked=False):
    layer.hide_viewport=False
    blocked=blocked or layer.exclude or layer.collection.hide_render
    if not blocked: allowed.update(o.as_pointer() for o in layer.collection.objects)
    for child in layer.children: visit_layer(child,blocked)
visit_layer(bpy.context.view_layer.layer_collection)

def collection_members(collection,blocked=False):
    blocked=blocked or collection.hide_render
    found=set()
    if not blocked: found.update(o.as_pointer() for o in collection.objects if not o.hide_render)
    for child in collection.children: found.update(collection_members(child,blocked))
    return found
instance_members={}
for obj in bpy.data.objects:
    if obj.instance_type=='COLLECTION' and obj.instance_collection:
        instance_members[obj.as_pointer()]=collection_members(obj.instance_collection)
bpy.context.view_layer.update()
deps=bpy.context.evaluated_depsgraph_get()
vertices=[];faces=[];offset=0;triangles=0;extracted=[]
for inst in deps.object_instances:
    obj=inst.object; original=obj.original
    if obj.type not in {'MESH','CURVE','SURFACE','FONT','META'} or obj.hide_render: continue
    if inst.is_instance:
        parent=inst.parent.original if inst.parent else None
        if parent is None or parent.hide_render or parent.as_pointer() not in allowed: continue
        members=instance_members.get(parent.as_pointer())
        if members is not None and original.as_pointer() not in members: continue
    elif original.as_pointer() not in allowed: continue
    mesh=obj.to_mesh()
    try:
        mesh.calc_loop_triangles()
        if not mesh.loop_triangles: continue
        co=np.empty(len(mesh.vertices)*3,dtype=np.float32); mesh.vertices.foreach_get('co',co)
        matrix=np.asarray(inst.matrix_world,dtype=np.float32)
        world=co.reshape(-1,3)@matrix[:3,:3].T+matrix[:3,3]
        tri=np.empty(len(mesh.loop_triangles)*3,dtype=np.int32); mesh.loop_triangles.foreach_get('vertices',tri)
        if not np.isfinite(world).all(): raise ValueError('non_finite_geometry')
        vertices.append(world); faces.append(tri.reshape(-1,3)+offset); offset+=len(world); triangles+=len(mesh.loop_triangles)
        extracted.append({'source_type':original.type,'vertices':len(world),'triangles':len(mesh.loop_triangles),'instance':bool(inst.is_instance)})
        if triangles>12000000: raise ValueError('triangle_resource_limit')
    finally: obj.to_mesh_clear()
if not faces: raise ValueError('no_render_enabled_mesh')
v=np.concatenate(vertices); f=np.concatenate(faces)
area=np.linalg.norm(np.cross(v[f[:,1]]-v[f[:,0]],v[f[:,2]]-v[f[:,0]]),axis=1).sum()
if not np.isfinite(area) or area<=0: raise ValueError('invalid_surface_area')
np.savez_compressed(dest,vertices=v,faces=f)
geometry_external=[]
for obj in bpy.data.objects:
    for modifier in obj.modifiers:
        if modifier.type=='DISPLACE' and modifier.texture and modifier.texture.type=='IMAGE':
            img=modifier.texture.image
            if img and img.source=='FILE' and not img.packed_file:
                geometry_external.append({'type':'unpacked_displacement_image','path':img.filepath})
        if modifier.type=='MESH_CACHE' and modifier.filepath:
            geometry_external.append({'type':'external_mesh_cache','path':modifier.filepath})
dest.with_suffix('.json').write_text(json.dumps({'blender_version':bpy.app.version_string,'vertices':len(v),'triangles':len(f),'external_libraries':len(bpy.data.libraries),'geometry_external_dependencies':geometry_external,'extracted_objects':extracted,'geometry_state':'render_enabled_evaluated_convertible_surfaces','resource_audit_coverage':'linked_libraries_displacement_images_mesh_cache; arbitrary_geometry_node_external_dependencies_not_certified'}))
print('SUBMISSION_EXTRACTED',len(v),len(f),flush=True)
