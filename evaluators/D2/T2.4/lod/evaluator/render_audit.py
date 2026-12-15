"""Blender worker: evaluated world geometry, source probes and active resources."""
from __future__ import annotations
import json, math, sys, traceback
from pathlib import Path
import bpy
from mathutils import Vector
sys.path.insert(0,str(Path(__file__).resolve().parent))
import geometry_core as core
ALLOW_RELATIVE=False
CAPTURE_CALLBACK=None
SELECT_TIER=None


def triangles(dg):
    out=[]; count=0; invalid=0;instance_counts={}
    for inst in dg.object_instances:
        obj=inst.object
        if obj.type not in {'MESH','CURVE','SURFACE','FONT','META'} or obj.hide_render or not inst.show_self:
            continue
        mesh=obj.to_mesh()
        try:
            if mesh is None: continue
            mesh.calc_loop_triangles()
            identity=(obj.original.as_pointer(),inst.parent.original.as_pointer() if inst.parent else 0,tuple(inst.persistent_id),tuple(round(float(x),10) for row in inst.matrix_world for x in row))
            instance_counts[identity]=len(mesh.loop_triangles)
            vs=[inst.matrix_world @ v.co for v in mesh.vertices]
            for tri in mesh.loop_triangles:
                count+=1
                a,b,c=(vs[i] for i in tri.vertices)
                if not all(math.isfinite(float(x)) for p in (a,b,c) for x in p):
                    invalid+=1;continue
                cross=(b-a).cross(c-a); area=cross.length*0.5
                if area>1e-12:out.append((a,b,c,area,cross.normalized()))
        finally:obj.to_mesh_clear()
    out.sort(key=lambda t:tuple(float(x) for p in sorted(t[:3],key=lambda v:tuple(v)) for x in p))
    return out,count,invalid,instance_counts


def resources(path, depsgraph):
    errors=[];images=set();used=set();seen=set();material_count=0;relative_files=set();gn_root=None;active_node_paths={};active_socket_paths={}
    def add(block):
        if block is not None:used.add(getattr(block,'original',block))
    def match(sockets,socket):
        for s in sockets:
            if s.identifier==socket.identifier:return s
        return sockets.get(socket.name)
    def add_reference(value):
        if not isinstance(value,bpy.types.ID) or getattr(value,'original',value) in used:return
        add(value)
        if isinstance(value,bpy.types.Image):images.add(value)
        if isinstance(value,bpy.types.Object):
            add(value.data)
            if getattr(value.data,'shape_keys',None):add(value.data.shape_keys)
            add_reference(value.parent)
            for modifier in value.modifiers:
                if modifier.show_render:rna_dependencies(modifier)
            for constraint in value.constraints:
                if not constraint.mute:rna_dependencies(constraint)
        elif isinstance(value,bpy.types.Collection):
            for obj in value.all_objects:add_reference(obj)
    def rna_dependencies(owner):
        for prop in owner.bl_rna.properties:
            if prop.type=='POINTER' and prop.identifier not in {'rna_type','id_data'}:
                add_reference(getattr(owner,prop.identifier,None))
    def input_links(socket,tree,stack):
        if socket is None:return
        if not socket.is_linked and hasattr(socket,'default_value'):active_socket_paths.setdefault(tree.original,set()).add(socket.path_from_id('default_value'))
        if not socket.is_linked:add_reference(getattr(socket,'default_value',None))
        for link in socket.links:output(link.from_socket,tree,stack)
    def output(socket,tree,stack):
        node=socket.node;key=(tree.as_pointer(),socket.as_pointer(),tuple(x[0].as_pointer() for x in stack),gn_root.as_pointer() if gn_root else 0)
        if key in seen:return
        seen.add(key);add(tree)
        active_node_paths.setdefault(tree.original,set()).add(node.path_from_id())
        if hasattr(socket,'default_value'):active_socket_paths.setdefault(tree.original,set()).add(socket.path_from_id('default_value'))
        if node.mute:
            for link in node.internal_links:
                if link.to_socket==socket:input_links(link.from_socket,tree,stack)
            return
        def constant(inp):
            if not inp.is_linked:return getattr(inp,'default_value',None)
            parent=inp.links[0].from_node
            if parent.type=='VALUE':return parent.outputs[0].default_value
            if parent.type=='REROUTE':return constant(parent.inputs[0])
            return None
        if node.type=='MIX_SHADER':
            input_links(node.inputs[0],tree,stack)
            fac=constant(node.inputs[0])
            if fac is not None and (fac<=0 or fac>=1):
                input_links(node.inputs[1 if fac<=0 else 2],tree,stack);return
        if node.bl_idname=='GeometryNodeSwitch':
            input_links(node.inputs.get('Switch'),tree,stack)
            fac=constant(node.inputs.get('Switch'))
            if fac is not None:
                input_links(node.inputs.get('True' if fac else 'False'),tree,stack);return
        for prop in ['image','object','collection','texture']:
            add_reference(getattr(node,prop,None))
        if node.bl_idname=='GeometryNodeInputSceneTime':errors.append('time_dependent_geometry_nodes')
        if node.type=='TEX_IMAGE':
            if node.image:images.add(node.image)
            else:errors.append('active_image_node_missing_image')
        if node.type=='GROUP' and node.node_tree:
            add(node.node_tree)
            for out in node.node_tree.nodes:
                if out.type=='GROUP_OUTPUT' and out.is_active_output:
                    input_links(match(out.inputs,socket),node.node_tree,stack+[(node,tree)])
            return
        if node.type=='GROUP_INPUT':
            if stack:
                parent,parent_tree=stack[-1];input_links(match(parent.inputs,socket),parent_tree,stack[:-1])
            elif gn_root is not None:add_reference(gn_root.get(socket.identifier))
            return
        for inp in node.inputs:input_links(inp,tree,stack)
    for inst in depsgraph.object_instances:
        obj=inst.object
        if obj.type not in {'MESH','CURVE','SURFACE','FONT','META'} or obj.hide_render or not inst.show_self:continue
        if not getattr(obj,'visible_camera',True):errors.append('delivery_surface_invisible_to_camera')
        add(obj);add(obj.data)
        if inst.parent:add_reference(inst.parent.original)
        parent=obj.parent
        while parent:add_reference(parent.original);parent=parent.parent
        if getattr(obj.data,'shape_keys',None):add(obj.data.shape_keys)
        for constraint in obj.constraints:
            if not constraint.mute:rna_dependencies(constraint)
        for modifier in obj.modifiers:
            if modifier.show_render:rna_dependencies(modifier)
            if modifier.show_render and modifier.type=='NODES' and modifier.node_group:
                gn_root=modifier;tree=modifier.node_group;add(tree)
                for node in tree.nodes:
                    if node.type=='GROUP_OUTPUT' and node.is_active_output:
                        for socket in node.inputs:
                            if socket.type=='GEOMETRY':input_links(socket,tree,[])
                gn_root=None
        mesh=obj.to_mesh()
        try:
            slots={p.material_index for p in mesh.polygons} if mesh else set()
            effective_materials=list(mesh.materials) if mesh else []
            for uv in mesh.uv_layers if mesh else ():
                if any(not math.isfinite(float(x)) for entry in uv.data for x in entry.uv):errors.append('nonfinite_uv')
        finally:obj.to_mesh_clear()
        for index in slots:
            mat=depsgraph.view_layer.material_override or (effective_materials[index] if index<len(effective_materials) else None)
            if mat is None:errors.append('missing_material');continue
            add(mat);material_count+=1
            if not mat.use_nodes or not mat.node_tree:errors.append('material_node_output_missing');continue
            add(mat.node_tree)
            outputs=[n for n in mat.node_tree.nodes if n.type=='OUTPUT_MATERIAL' and n.is_active_output]
            if not any(n.inputs.get('Surface') and n.inputs['Surface'].is_linked for n in outputs):errors.append('material_surface_disconnected')
            for node in outputs:
                for name in ['Surface','Volume','Displacement']:input_links(node.inputs.get(name),mat.node_tree,[])
    if material_count==0:errors.append('no_surface_material')
    for image in images:
        add(image);packed=bool(image.packed_file or image.packed_files)
        base=Path(path).resolve().parent
        resolved=Path(bpy.path.abspath(image.filepath,library=image.library)).resolve() if image.filepath else None
        relative=bool(image.filepath.startswith('//') and resolved and resolved.is_relative_to(base) and resolved.is_file())
        if not packed and ALLOW_RELATIVE and relative:relative_files.add(str(resolved))
        if not (packed or image.source=='GENERATED' or (ALLOW_RELATIVE and relative)):errors.append('active_image_not_self_contained')
        if image.source in {'SEQUENCE','MOVIE'}:errors.append('animated_image')
        try:
            if not image.has_data:_pixel=image.pixels[0]
            if not image.has_data or min(image.size)<=0:errors.append('active_image_pixels_unavailable')
        except Exception:errors.append('active_image_pixels_unavailable')
    if any(getattr(b,'library',None) for b in used):errors.append('active_linked_library')
    def fcurves(action):
        if action is None:return []
        curves=list(getattr(action,'fcurves',[]))
        for layer in getattr(action,'layers',[]):
            for strip in layer.strips:
                for bag in getattr(strip,'channelbags',[]):curves.extend(bag.fcurves)
        return curves
    def path_active(block,path):
        if not isinstance(block,bpy.types.NodeTree):return True
        if path in active_socket_paths.get(block,set()):return True
        for node_path in active_node_paths.get(block,set()):
            if path.startswith(node_path+'.') and not path.startswith((node_path+'.inputs[',node_path+'.outputs[')):return True
        return False
    def animated_active(block):
        ad=getattr(block,'animation_data',None)
        if not ad:return False
        curves=list(ad.drivers)+fcurves(ad.action)
        for track in ad.nla_tracks:
            if not track.mute:
                for strip in track.strips:
                    if not strip.mute:curves.extend(fcurves(strip.action))
        return any(not curve.mute and path_active(block,curve.data_path) for curve in curves)
    animated=any(animated_active(block) for block in used)
    return {'ok':not errors,'errors':sorted(set(errors)),'active_image_count':len(images),'material_count':material_count,'animated':bool(animated),'relative_resource_files':sorted(relative_files)}


AUDIT_RESULT={}
AUDIT_RESULTS=[]
AUDIT_PATH=None
class GeometryAuditEngine(bpy.types.RenderEngine):
    bl_idname='GEO_LOD06_AUDIT';bl_label='Geometry Audit';bl_use_preview=False
    def render(self,depsgraph):
        global AUDIT_RESULT
        try:
            tris,count,invalid,instances=triangles(depsgraph)
            res=resources(AUDIT_PATH,depsgraph)
            AUDIT_RESULT={'status':'ok','triangles':count,'finite':invalid==0,'nondegenerate_triangles':len(tris),'bounds':core.bounds(tris) if tris else None,'animated':res['animated'],'resources':res,'depsgraph_mode':depsgraph.mode,'_tris':tris,'_instance_counts':instances}
        except Exception as exc:
            traceback.print_exc();AUDIT_RESULT={'status':'measurement_error','error_type':type(exc).__name__}
        if CAPTURE_CALLBACK is not None:AUDIT_RESULT['_snapshot']=CAPTURE_CALLBACK(depsgraph)
        AUDIT_RESULT['view_layer']=depsgraph.view_layer.name
        AUDIT_RESULTS.append(AUDIT_RESULT)
        result=self.begin_result(0,0,1,1);self.end_result(result)
bpy.utils.register_class(GeometryAuditEngine)


def audit(path):
    global AUDIT_RESULT,AUDIT_RESULTS,AUDIT_PATH
    try:bpy.ops.wm.open_mainfile(filepath=str(path),load_ui=False,use_scripts=False)
    except Exception:return {'status':'load_invalid'},[]
    try:
        scene=bpy.context.scene;AUDIT_RESULT={};AUDIT_RESULTS=[];AUDIT_PATH=path
        if SELECT_TIER is not None:
            try:SELECT_TIER(scene)
            except ValueError:return {'status':'submission_invalid','code':'unique_integer_lod_collection_required'},[]
        bpy.ops.object.camera_add();scene.camera=bpy.context.object
        scene.render.engine='GEO_LOD06_AUDIT';scene.render.resolution_x=1;scene.render.resolution_y=1;scene.render.resolution_percentage=100
        scene.use_nodes=False;scene.render.use_sequencer=False;scene.render.use_border=False;scene.render.use_freestyle=False
        if scene.sequence_editor:scene.sequence_editor_clear()
        bpy.ops.render.render()
        if not AUDIT_RESULTS or any(row.get('depsgraph_mode')!='RENDER' for row in AUDIT_RESULTS):return {'status':'measurement_error'},[]
        layers=[];instances={}
        for row in AUDIT_RESULTS:
            for identity,count in row.pop('_instance_counts',{}).items():instances[identity]=max(instances.get(identity,0),count)
            tris=row.pop('_tris',[])
            if tris:layers.append((row,tris))
        if not layers:return AUDIT_RESULTS[0],[]
        result,tris=layers[0];result['_extra_layers']=layers[1:];result['_union_triangle_count']=sum(instances.values())
        return result,tris
    except Exception as exc:return {'status':'measurement_error','error_type':type(exc).__name__},[]


