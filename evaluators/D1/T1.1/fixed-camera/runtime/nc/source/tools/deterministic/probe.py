"""Task adapters. All inputs are reopened Blender data and public contracts."""
from __future__ import annotations
import hashlib, json, math
from pathlib import Path
import traceback
import numpy as np
import bpy
from mathutils import Vector
from . import geometry as g


def bounds(m):
    if m is None: return None
    return {'min_m':m.bounds[0].tolist(),'max_m':m.bounds[1].tolist(),
            'dimensions_m':m.dimensions.tolist(),'center_m':m.center.tolist()}

def role(manifest, name): return g.mesh(g.resolve(manifest.get('roles',{}).get(name,{})))

def score(x, good, bad):
    if good == bad:return float(x >= good)
    return float(np.clip((bad-x)/(bad-good),0,1))

def frac(rows): return float(sum(bool(x) for x in rows)/len(rows)) if rows else None


def glb_document(path):
    data=Path(path).read_bytes()
    if len(data)<20:raise g.Unresolved('GLB is shorter than its header')
    magic,version,size=__import__('struct').unpack_from('<III',data,0)
    if magic!=0x46546C67 or version!=2 or size!=len(data):raise g.Unresolved('Invalid GLB v2 header')
    offset=12;doc=None;binary=None
    while offset+8<=len(data):
        length,kind=__import__('struct').unpack_from('<II',data,offset);offset+=8
        if length>len(data)-offset:raise g.Unresolved('GLB chunk extends past end of file')
        chunk=data[offset:offset+length];offset+=length
        if kind==0x4E4F534A and doc is None:doc=json.loads(chunk)
        elif kind==0x004E4942 and binary is None:binary=chunk
    if doc is None:raise g.Unresolved('GLB has no JSON chunk')
    return doc,binary


def glb_primitive_groups(doc, task_id):
    nodes=doc.get('nodes',[]);meshes=doc.get('meshes',[]);children=[set(x.get('children',[])) for x in nodes]
    def descendants(root):
        todo=[root];seen=set()
        while todo:
            index=todo.pop()
            if index in seen:continue
            seen.add(index);todo.extend(children[index])
        return seen
    def count(indices):
        return sum(len(meshes[nodes[i]['mesh']].get('primitives',[])) for i in indices if isinstance(nodes[i].get('mesh'),int) and 0<=nodes[i]['mesh']<len(meshes))
    groups={}
    if task_id=='NC-03':
        names=['Straight_A','Straight_B','Corner_A','Corner_B','Junction_T_A','Junction_T_B','Doorway_A','Doorway_B']
        for name in names:
            candidates=[i for i in range(len(nodes)) if nodes[i].get('name')==name]
            if len(candidates)!=1:raise g.Unresolved('GLB module root is missing or ambiguous: '+name)
            groups[name]=count(descendants(candidates[0]))
    elif task_id=='NC-07':
        for variant in 'ABC':
            for level in ('LOD0','LOD1'):
                name=f'{variant}.{level}';candidates=[i for i in range(len(nodes)) if nodes[i].get('name')==name]
                if len(candidates)!=1:raise g.Unresolved('GLB variant/LOD root is missing or ambiguous: '+name)
                groups[name]=count(descendants(candidates[0]))
    else:
        groups['whole_export']=sum(len(mesh.get('primitives',[])) for mesh in meshes)
    return groups

def row(rubric, mid, value, proof, **subs):
    m=next(x for x in rubric['metrics'] if x['id']==mid)
    return {'status':'measured','value':float(np.clip(value,0,1) if m['unit']=='constraint_min' else value),
            'unit':m['unit'],'evidence':m['evidence'],'proof':proof,'submeasurements':subs or {'method':proof}}

def _at(manifest, names):
    for name in names:
        obj=bpy.data.objects.get(name)
        if obj:return np.array(obj.matrix_world.translation)*g.scale()
    return None

def _movement(role_mesh, frame0, frame1):
    g.set_frame(frame0);a=role_mesh
    g.set_frame(frame1)

def _state_meshes(contract, manifest, names, frames):
    result={}
    for frame,name in zip(frames,names):
        g.set_frame(frame); result[name]={r:role(manifest,r) for r in contract['required_roles']}
    return result


def bellows_gaps(manifest):
    sheet=role(manifest,'bellows')
    if sheet is None:raise g.Unresolved('Bellows role is missing')
    edge=g.boundary_edges(sheet);boundary=np.unique(edge.ravel()) if len(edge) else np.array([],dtype=int)
    if len(boundary)<16:raise g.Unresolved('Bellows has no measurable open mouth boundaries')
    y=sheet.v[boundary,1];split=np.quantile(y,[.1,.9]);ends=[boundary[y<=split[0]],boundary[y>=split[1]]]
    seats=[]
    for name in ('body','lens_board'):
        seat=role(manifest,name)
        if seat is None:raise g.Unresolved('Bellows seat is missing: '+name)
        seats.append(seat)
    return [{'max_m':float(g.nearest(seat.tree(),sheet.v[vertices]).max()),
             'p95_m':float(np.quantile(g.nearest(seat.tree(),sheet.v[vertices]),.95)),
             'samples':int(len(vertices))} for vertices,seat in zip(ends,seats)]

def d2_motion(cid, contract, manifest, rubric):
    states=contract['states']; frames=[s['frame'] for s in states]
    names=[s['name'] for s in states]
    samples=sorted(set([float(frames[0]+(frames[-1]-frames[0])*i/16) for i in range(17)]+list(map(float,frames))))
    tracked={'NC-01':['battery','battery_door'],'NC-02':['door','tray'],
       'NC-04':['outer_shell','water_tank','drip_tray','portafilter'],
       'NC-05':['bed','lens_board','bellows','struts_left','struts_right']}.get(cid,[])
    def evaluate(frame):
        g.set_frame(frame);positions={}
        for name in tracked:
            m=role(manifest,name)
            if m is None:raise g.Unresolved('Required moving role is missing: '+name)
            positions[name]=m.v
        return positions
    samples,sampling=g.adaptive_frames(evaluate,samples)
    if not sampling['converged']:
        raise g.Unresolved('Motion sampling did not converge: '+json.dumps(sampling,ensure_ascii=False))
    pairs={'NC-01':[('battery','front_shell'),('battery','rear_shell'),('battery_door','front_shell'),('battery_door','rear_shell')],
           'NC-02':[('door','cabinet_shell'),('door','service_units'),('tray','cabinet_shell'),('tray','cables')],
           'NC-04':[('outer_shell','inner_chassis'),('water_tank','inner_chassis'),('drip_tray','inner_chassis'),('portafilter','brew_group')],
           'NC-05':[('bed','body'),('lens_board','body'),('bellows','body'),('bellows','lens_board'),('struts_left','body'),('struts_right','body')],
           'NC-06':[('body_panels','lining'),('end_panels','lining'),('zipper_tape','body_panels')]}.get(cid,[])
    # All other required roles are obstacles. Contact is exempted locally below,
    # never by removing a whole obstacle role from collision detection.
    ignored={'fasteners','hinges','latch'}
    pairs=sorted(set(pairs+[(a,b) for a in tracked for b in contract['required_roles']
        if b not in tracked and b not in ignored]+[(a,b) for i,a in enumerate(tracked) for b in tracked[i+1:]]))
    g.set_frame(frames[0])
    static_roles={name:role(manifest,name) for name in {b for _,b in pairs if b not in tracked}}
    observations=[]; end={}; refs={};snapshots={}
    for frame in samples:
        g.set_frame(frame); current={r:role(manifest,r) for r in tracked}
        if frame in frames:snapshots[int(frame)]=current
        if frame==frames[0]: refs=current
        if frame==frames[-1]: end=current
        checks=[]
        for a,b in pairs:
            ma=current.get(a) or static_roles.get(a) or role(manifest,a)
            mb=current.get(b) or static_roles.get(b) or role(manifest,b)
            if ma is None or mb is None:checks.append(None);continue
            # Clearly separated AABBs certify no surface intersection or inclusion.
            ba,bb=ma.bounds,mb.bounds
            if np.any(ba[1]<bb[0]-.001) or np.any(bb[1]<ba[0]-.001):checks.append(True);continue
            tolerance=.00025 if cid in {'NC-04','NC-05'} else .001
            exempt=None
            if cid=='NC-05' and 'bellows' in (a,b):
                sheet=current.get('bellows');edges=g.boundary_edges(sheet) if sheet else []
                if len(edges):
                    from scipy.spatial import cKDTree
                    boundary=cKDTree(sheet.v[np.unique(edges)])
                    exempt=lambda p:boundary.query(p)[0]<=.001
            checks.append(g.collision(ma,mb,tolerance,exempt=exempt)['valid'])
        self_check=g.self_intersections(current.get('bellows'),.00025) if cid=='NC-05' else None
        observations.append({'frame':frame,'pair_checks':checks,'self_intersection':self_check})
    if any(v is None for x in observations for v in x['pair_checks']):return None
    valid=[all(x['pair_checks']) and (x['self_intersection'] is None or x['self_intersection']['valid']) for x in observations]
    trajectory=sum(valid)/len(valid)
    details={'sample_frames':samples,'sampling':sampling,'sample_validity':valid,'pair_order':pairs}
    endpoint=[]
    if cid=='NC-01':
        a,b=snapshots.get(1,{}).get('battery'),snapshots.get(49,{}).get('battery')
        door0,door25=snapshots.get(1,{}).get('battery_door'),snapshots.get(25,{}).get('battery_door')
        if any(x is None for x in (a,b,door0,door25)):return None
        battery_delta=b.center-a.center;position_error=float(np.linalg.norm(battery_delta-np.array([0,.08,0])))
        angle=g.matrix_rotation_score(door0,door25,(1,0,0),-105,.5)
        if angle is None:return None
        endpoint=[score(position_error,.0005,.005),angle[1]]
        details.update(battery_endpoint_delta_m=battery_delta.tolist(),battery_endpoint_error_m=position_error,
                       battery_door_rotation_error_degrees=angle[0],door_open_anchor_frame=25)
    elif cid=='NC-02':
        door0,door33=snapshots.get(1,{}).get('door'),snapshots.get(33,{}).get('door')
        tray33,tray65=snapshots.get(33,{}).get('tray'),snapshots.get(65,{}).get('tray')
        if any(x is None for x in (door0,door33,tray33,tray65)):return None
        angle=g.matrix_rotation_score(door0,door33,(0,0,1),-110,1.0)
        if angle is None:return None
        tray_delta=tray65.center-tray33.center;tray_error=float(np.linalg.norm(tray_delta-np.array([0,-.28,0])))
        endpoint=[angle[1],score(tray_error,.001,.01)]
        closed_stability=float(np.linalg.norm(snapshots[1]['tray'].center-snapshots[33]['tray'].center))
        endpoint.append(score(closed_stability,.001,.01))
        details.update(door_rotation_error_degrees=angle[0],tray_endpoint_delta_m=tray_delta.tolist(),tray_endpoint_error_m=tray_error,closed_tray_drift_m=closed_stability)
    elif cid=='NC-04':
        delta={'outer_shell':[0,0,.12],'water_tank':[0,.12,0],'drip_tray':[0,-.10,0],'portafilter':[0,0,-.06]}
        for r,d in delta.items():
            a,b=refs.get(r),end.get(r)
            if a is None or b is None:return None
            err=float(np.linalg.norm((b.center-a.center)-np.array(d)))
            endpoint.append(score(err,.0005,.005));details.setdefault('endpoint_errors_m',{})[r]=err
        fixed=[]
        g.set_frame(frames[0]);fixed_start={r:role(manifest,r) for r in ['inner_chassis','brew_group','steam_wand','control_knob','tank_lid']}
        g.set_frame(frames[-1]);fixed_end={r:role(manifest,r) for r in fixed_start}
        for r in fixed_start:
            a,b=fixed_start[r],fixed_end[r]
            if a is None or b is None:return None
            if a.v.shape!=b.v.shape:return None
            error=float(np.linalg.norm(b.v-a.v,axis=1).max())
            fixed.append(score(error,.0001,.002))
            details.setdefault('fixed_role_maximum_vertex_errors_m',{})[r]=error
        details['fixed_roles_present']=fixed
        endpoint.append(min(fixed))
    elif cid=='NC-05':
        a,b=refs.get('lens_board'),end.get('lens_board')
        bed0,bed49=refs.get('bed'),end.get('bed')
        if a is None or b is None or bed0 is None or bed49 is None:return None
        err=float(np.linalg.norm((b.center-a.center)-np.array([0,-.1,0])))
        endpoint.append(score(err,.0005,.005));details['lens_board_delta_error_m']=err
        fit=g.matrix_rotation_score(bed0,bed49,(1,0,0),90,.5)
        if fit is None:return None
        endpoint.append(fit[1]);details['bed_angle_error_degrees']=fit[0]
    # D2 for the camera additionally requires the bellows to remain attached and
    # retain nondegenerate visible surface throughout the evaluated trajectory.
    if cid=='NC-05':
        gap_rows=[]
        for frame in samples:
            g.set_frame(frame);sheet=role(manifest,'bellows')
            gaps=bellows_gaps(manifest)
            gap_rows.append({'frame':frame,'maximum_gap_m':max(x['max_m'] for x in gaps),
                'nondegenerate_area_m2':float(sheet.areas.sum()) if sheet else 0.})
        details['bellows_connection_samples']=gap_rows
        valid=[v and x['maximum_gap_m']<=.0005+1e-8 and x['nondegenerate_area_m2']>1e-8 for v,x in zip(valid,gap_rows)]
        trajectory=sum(valid)/len(valid);details['sample_validity']=valid
    value=trajectory if cid=='NC-05' else min([trajectory]+endpoint) if endpoint else trajectory
    return row(rubric,'D2',value,
               'Public adaptive time samples; evaluated mesh collisions, closed-solid containment and local contact exclusions',
               trajectory=details,valid_sample_fraction=trajectory,endpoint_scores=endpoint)

def d2_nc03(contract, manifest, rubric):
    # Actual role geometry must reach each public module boundary and contain a clear
    # aperture profile; module placement anchors are read from the submitted scene.
    rows={}; names={'straight':['straight_port_NegY','straight_port_PosY'],
        'corner':['corner_port_NegY','corner_port_PosX'],
        'junction_t':['junction_t_port_NegY','junction_t_port_PosX','junction_t_port_PosY'],
        'doorway':['doorway_port_NegY','doorway_port_PosY']}
    ports={
      'straight':[([0,-1.5,0],[0,-1,0]),([0,1.5,0],[0,1,0])],
      'corner':[([0,-1.5,0],[0,-1,0]),([1.5,0,0],[1,0,0])],
      'junction_t':[([0,-1.5,0],[0,-1,0]),([1.5,0,0],[1,0,0]),([0,1.5,0],[0,1,0])],
      'doorway':[([0,-1.5,0],[0,-1,0]),([0,1.5,0],[0,1,0])]}
    for mod,anchors in names.items():
        m=role(manifest,mod)
        if m is None:return None
        pivot_key={'straight':'straight_pivot','corner':'corner_pivot','junction_t':'junction_t_pivot','doorway':'doorway_pivot'}[mod]
        pivot_name=manifest.get('anchors',{}).get(pivot_key)
        if not pivot_name or pivot_name not in bpy.data.objects:return None
        pivot=bpy.data.objects[pivot_name]
        local=g.mesh(g.resolve(manifest.get('roles',{}).get(mod,{})),np.array(pivot.matrix_world.inverted(),dtype=float))
        if local is None:return None
        local_tree=local.tree()
        module=[]
        expected=ports.get(mod,[])
        for i,anchor in enumerate(anchors):
            anchor_name=manifest.get('anchors',{}).get(anchor)
            if not anchor_name or anchor_name not in bpy.data.objects:return None
            obj=bpy.data.objects[anchor_name]
            inv=pivot.matrix_world.inverted()
            p=np.array(inv@obj.matrix_world.translation)*g.scale()
            local_normal=np.array(inv.to_3x3()@obj.matrix_world.to_3x3()@Vector((0,0,1))).astype(float)
            pos,normal_expected=np.array(expected[i][0]),np.array(expected[i][1])
            delta=float(np.linalg.norm(p-pos))
            angle=math.degrees(math.acos(float(np.clip(local_normal@normal_expected/(np.linalg.norm(local_normal)+1e-12),-1,1))))
            us=np.linspace(-1.,1.,256);points=[]
            for u in us:
                center=.625 if u<=0 else -.625
                z=1.7+math.sqrt(max(0.,1.625**2-(u-center)**2))
                q=np.array([u,pos[1],z]) if abs(normal_expected[1])>.5 else np.array([pos[0],u,z])
                points.append(q)
            distances=np.asarray([local_tree.find_nearest(Vector(q))[3] for q in points],dtype=float)
            equivalent_error=max(delta,angle*.002,float(distances.max()))
            module.append({'position_error_m':delta,'normal_error_deg':angle,'profile_max_error_m':float(distances.max()),
                           'profile_p95_error_m':float(np.quantile(distances,.95)),'profile_sample_count':len(points),
                           'equivalent_worst_error_m':equivalent_error})
        rows[mod]=module
    value=max(x['equivalent_worst_error_m'] for arr in rows.values() for x in arr)
    return row(rubric,'D2',value,'Submitted anchor transforms checked against public port positions and outward normals; 1 degree is equivalent to 2 mm',ports=rows)


def d5_nc03(contract,manifest,rubric):
    ports={'straight':[(1,0.)], 'corner':[(1,-.75),(0,.75)],
           'junction_t':[(1,-.75),(1,.75),(0,.75)], 'doorway':[(1,0.)]}
    channel_rows={};width_scores=[]
    uv_ports=[]
    port_planes={'straight':[(1,-1.5),(1,1.5)],'corner':[(1,-1.5),(0,1.5)],
                 'junction_t':[(1,-1.5),(0,1.5),(1,1.5)],'doorway':[(1,-1.5),(1,1.5)]}
    for name,sections in ports.items():
        module=role(manifest,name)
        if module is None:raise g.Unresolved('Required main module missing: '+name)
        pivot_name=manifest.get('anchors',{}).get({'straight':'straight_pivot','corner':'corner_pivot','junction_t':'junction_t_pivot','doorway':'doorway_pivot'}[name])
        pivot=bpy.data.objects.get(pivot_name) if pivot_name else None
        if pivot is None:raise g.Unresolved('Module pivot missing for UV interface analysis')
        local=g.mesh(g.resolve(manifest.get('roles',{}).get(name,{})),np.asarray(pivot.matrix_world.inverted(),dtype=float))
        if local is None:raise g.Unresolved('Module geometry unavailable in local coordinates')
        for axis,coordinate in port_planes[name]:
            centroid=local.tri.mean(axis=1);select=np.abs(centroid[:,axis]-coordinate)<=.12
            select &= (centroid[:,2]>=.3)&(centroid[:,2]<=3.2)
            densities=[];areas=[]
            for fi in np.flatnonzero(select):
                material=local.materials[int(local.mi[fi])]
                if not material or not material.use_nodes:continue
                tex=next((node for node in material.node_tree.nodes if node.type=='TEX_IMAGE' and node.image),None)
                if tex is None:continue
                links=material.node_tree.links;source=next((link.from_node for link in links if link.to_node==tex and link.to_socket.name=='Vector'),None)
                if source is None or source.type!='MAPPING':continue
                uv_source=next((link for link in links if link.to_node==source and link.to_socket.name=='Vector'),None)
                if uv_source is None or uv_source.from_node.type!='TEX_COORD' or uv_source.from_socket.name!='UV':continue
                triangle=local.tri[fi];uv=local.uv[fi]
                world_area=float(local.areas[fi]);uv_area=abs(float(np.cross(uv[1]-uv[0],uv[2]-uv[0])))*.5
                image=tex.image;mapping_scale=source.inputs['Scale'].default_value
                scaled_uv_area=uv_area*abs(float(mapping_scale[0])*float(mapping_scale[1]))
                if world_area>1e-14 and scaled_uv_area>1e-14:
                    densities.append(math.sqrt(scaled_uv_area*image.size[0]*image.size[1]/world_area));areas.append(world_area)
            if len(densities)<20:raise g.Unresolved(f'Insufficient UV-mapped surface area near {name} port {axis}:{coordinate}')
            uv_ports.append({'module':name,'axis':axis,'coordinate_m':coordinate,'triangle_count':len(densities),
                'area_weighted_texels_per_m':float(np.average(densities,weights=areas)),'surface_area_m2':float(sum(areas))})
        checks=[]
        for axis,offset in sections:
            for z in (.3,.7,1.1,1.5,1.7):
                width,receipt=g.channel_section_width(module,axis,offset,z,cell=.005)
                checks.append({'width_m':width,**receipt});width_scores.append(score(width,1.95,1.85))
        channel_rows[name]=checks

    # The public variants use a native UV Mapping node. Validate the actual
    # mapping state and assignments for both A/B variants without trusting the
    # manifest's declared parameter values.
    variant_rows={};variant_checks=[]
    for name in ('straight','corner','junction_t','doorway'):
        module_spec=manifest.get('variant_parameters',{}).get('modules',{}).get(name,{})
        variants=module_spec.get('variants',{});rows={}
        for letter,root_name in variants.items():
            root=bpy.data.objects.get(root_name)
            if root is None:raise g.Unresolved(f'{name} variant {letter} root is missing')
            members=[root,*root.children_recursive];material_names={slot.material.name for o in members if o.type=='MESH' for slot in o.material_slots if slot.material}
            expected_suffix='_A_Sheltered' if letter=='A' else '_B_Rainwashed'
            expected={'NC03_Stone'+expected_suffix,'NC03_Trim'+expected_suffix}
            used=material_names & expected
            rows[letter]={'root':root_name,'expected_materials':sorted(expected),'assigned_materials':sorted(used),
                          'all_expected_materials_assigned':used==expected,'geometry_object_count':sum(o.type=='MESH' for o in members)}
            if used!=expected or not rows[letter]['geometry_object_count']:
                raise g.Unresolved(f'{name} variant {letter} does not resolve to its own stone and trim materials')
            variant_checks.append(float(used==expected))
        variant_rows[name]=rows
    locations={}
    for letter,expected in (('A',0.),('B',.5)):
        mats=[m for m in bpy.data.materials if m.name.startswith('NC03_') and m.name.endswith('_'+('Sheltered' if letter=='A' else 'Rainwashed'))]
        if len(mats)!=2:raise g.Unresolved('Native stain variant materials are incomplete')
        for mat in mats:
            node=mat.node_tree.nodes.get('Stain_Band') if mat.use_nodes else None
            if node is None or node.type!='MAPPING':raise g.Unresolved('Stain_Band is not a Mapping node')
            linked=any(link.to_node==node and link.to_socket.name=='Vector' and link.from_node.type=='TEX_COORD' and link.from_socket.name=='UV' for link in mat.node_tree.links)
            actual=float(node.inputs['Location'].default_value[0]);scale_x=float(node.inputs['Scale'].default_value[0])
            locations[mat.name]={'mapping_x':actual,'mapping_scale_x':scale_x,'uv_connected':linked}
            if not linked or abs(actual-expected)>.001:raise g.Unresolved('Native A/B stain mapping cannot be replayed deterministically')
    variant_score=float(all(variant_checks) and all(x['uv_connected'] for x in locations.values()))
    density_values=[x['area_weighted_texels_per_m'] for x in uv_ports]
    density_center=float(np.median(density_values));density_deviation=max(abs(x-density_center)/density_center for x in density_values)
    density_score=score(density_deviation,.10,.20)
    return row(rubric,'D5',min(width_scores+[variant_score,density_score]),
       'Evaluated module corridor widths at five public head-clearance heights and cold-read A/B UV mapping/material assignment for all four module variants',
       channel_sections=channel_rows,variant_material_replay=variant_rows,native_mapping_states=locations,
       minimum_channel_width_m=min(x['width_m'] for rows in channel_rows.values() for x in rows),
       channel_width_score=min(width_scores),variant_replay_score=variant_score,
       interface_uv_texel_density=uv_ports,maximum_relative_density_deviation=density_deviation,
       texel_density_score=density_score)

def d2_nc06(contract, manifest, rubric):
    # Obstruction test for the public 0.30 x 0.12 x 0.12 m packing box along +Z.
    box=contract['packing_box']; dims=np.array(box['dimensions_m']); center=np.array(box['center_m'])
    frames=[25,49]; rows=[]
    blockers=['body_panels','end_panels','base','handles','zipper_tape','zipper_teeth','slider','lining','piping','stitches']
    for frame in frames:
        g.set_frame(frame);hits=[];block_meshes={name:role(manifest,name) for name in blockers}
        for step in range(17):
            z=.40-step*.30/16
            lo=center-dims/2+np.array([0,0,z-.10]);hi=center+dims/2+np.array([0,0,z-.10])
            for name,m in block_meshes.items():
                if m is not None and g.triangle_mesh_box_intersects(m,lo,hi):
                    hits.append({'step':step,'role':name});break
        rows.append({'frame':frame,'blocked_samples':hits,'valid_fraction':1-len({x['step'] for x in hits})/17})
    # Measure an actual horizontal mouth section just below the bag rim. Two grid
    # offsets expose cell-alignment sensitivity; no role's exterior bbox is used.
    aperture_runs=[]
    for frame in frames:
        g.set_frame(frame);wall=g.merge([role(manifest,'body_panels'),role(manifest,'end_panels'),role(manifest,'lining'),role(manifest,'zipper_tape')])
        if wall is None:return None
        body=role(manifest,'body_panels')
        if body is None:return None
        z=float(body.bounds[1,2]-.01)
        aperture_runs.append({'frame':frame,'runs':[g.section_aperture(wall,z,.002,[0.,0.],shift) for shift in (0.,.5)]})
    dims=[(min(r['width_m'] for r in row['runs']),min(r['depth_m'] for r in row['runs'])) for row in aperture_runs]
    aperture=min(min(score(w,.32,.25),score(d,.14,.10)) for w,d in dims)
    slider=role(manifest,'slider');teeth=role(manifest,'zipper_teeth')
    slider_score=0.
    if slider and teeth:
        points,_,_,_=g.sample(slider,g.SEEDS[0],512);delta=float(g.nearest(teeth.tree(),points).min());slider_score=score(delta,.003,.020)
    return row(rubric,'D2',min(aperture,*[x['valid_fraction'] for x in rows],slider_score),
       'Independent role geometry AABB path sweep at 0.5 mm contact tolerance; opening and slider positions checked from evaluated geometry',
       packing_sweep=rows,zipper_opening_sections=aperture_runs,measured_mouth_dimensions_m=dims,
       slider_to_chain_center_m=None if slider is None or teeth is None else float(np.linalg.norm(slider.center-teeth.center)))

def d2_nc07(contract, manifest, rubric):
    from scipy.signal import correlate
    heights=contract['variant_heights_m'];roles=['variant_a','variant_b','variant_c'];frames=list(range(1,66));details={};scores=[]
    for role_name,target in zip(roles,heights):
        letter=role_name[-1].upper()
        stem_objs=[o for o in g.resolve(manifest.get('roles',{}).get('stems',{})) if f'{letter}.LOD0.' in o.name]
        leaf_objs=[o for o in g.resolve(manifest.get('roles',{}).get('leaves',{})) if f'{letter}.LOD0.' in o.name]
        if not stem_objs or not leaf_objs:return None
        by_frame=[];stem_signal=[];leaf_signal=[]
        for frame in frames:
            g.set_frame(frame);m=role(manifest,role_name)
            stems=g.mesh(stem_objs);leaves=g.mesh(leaf_objs)
            if m is None or stems is None or leaves is None:return None
            by_frame.append(m)
            h=max(float(m.dimensions[2]),1e-6)
            sr=stems.v[(stems.v[:,2]>=stems.bounds[0,2]+.1*h)&(stems.v[:,2]<=stems.bounds[0,2]+.9*h)]
            lr=leaves.v[leaves.v[:,2]>=leaves.bounds[0,2]+.2*h]
            stem_signal.append(sr[:,:2].mean(axis=0) if len(sr) else stems.center[:2])
            leaf_signal.append(lr[:,:2].mean(axis=0) if len(lr) else leaves.center[:2])
        rest,loop=by_frame[0],by_frame[-1]
        if len(rest.v)!=len(loop.v):return None
        loop_error=float(np.linalg.norm(rest.v-loop.v,axis=1).max())
        root_band=rest.v[:,2]<=rest.bounds[0,2]+.1*max(float(rest.dimensions[2]),1e-6)
        root_error=max(float(np.linalg.norm(m.v[root_band,:2]-rest.v[root_band,:2],axis=1).max()) for m in by_frame)
        root_displacements=[];horizontal=[]
        for current in by_frame:
            root_delta=(current.v[root_band,:2]-rest.v[root_band,:2]).mean(axis=0)
            root_displacements.append(root_delta)
            relative=current.v[:,:2]-rest.v[:,:2]-root_delta
            horizontal.append(float(np.linalg.norm(relative,axis=1).max()))
        max_sway=max(horizontal)
        stem_sig=np.asarray(stem_signal)-stem_signal[0];leaf_sig=np.asarray(leaf_signal)-leaf_signal[0]
        stem_sig-=stem_sig.mean(axis=0);leaf_sig-=leaf_sig.mean(axis=0)
        correlations=[]
        for lag in range(2,9):correlations.append((lag,float(np.sum(stem_sig[:-lag]*leaf_sig[lag:])),float(np.linalg.norm(stem_sig)*np.linalg.norm(leaf_sig))))
        lag,peak,norm=max(correlations,key=lambda x:x[1]);lag_strength=peak/norm if norm else 0.
        intensity_delta=abs(horizontal[16]-horizontal[48])
        intensity_score=float(intensity_delta>=.01*target)
        lag_score=score(lag_strength,.30,0.) if 2<=lag<=8 else 0.
        sway_score=min(score(max_sway,.05*target,.12*target),score(loop_error,.0002,.002),score(root_error,.001,.005),lag_score,intensity_score)
        details[role_name]={'loop_max_vertex_error_m':loop_error,'root_band_max_xy_displacement_m':root_error,'max_horizontal_displacement_m':max_sway,'rest_to_left_sway_m':horizontal[16],'rest_to_right_sway_m':horizontal[48],'distinct_intensity_score':intensity_score,'static_height_m':float(rest.dimensions[2]),'best_leaf_lag_frames':lag,'lag_correlation':lag_strength,'frames':frames}
        scores.append(sway_score)
    return row(rubric,'D2',min(scores),'Evaluated shape at five contractual wind frames, vertex-correspondence loop closure and pinned root band',variants=details)

def d2_nc08(manifest, rubric):
    objects=[]
    for name in ('frame_core','crest','scroll_left','scroll_right','leaf_clusters','inner_bead'):
        objects.extend(g.resolve(manifest.get('roles',{}).get(name,{})))
    decor=g.mesh(objects);glass=role(manifest,'mirror_glass')
    if decor is None or glass is None:return None
    holes=g.negative_space(decor,glass.bounds,.0005,.0002)
    width=score(glass.dimensions[0],.48,.40);height=score(glass.dimensions[2],.75,.65)
    count=holes['through_hole_count_both_grids']
    return row(rubric,'D2',min(width,height,min(count/3,1.)),
       'Two half-cell-offset 0.5 mm front-to-back ray grids, exterior-connected component filtering and 200 mm2 minimum area',
       aperture_dimensions_m=glass.dimensions.tolist(),aperture_width_score=width,aperture_height_score=height,
       through_holes=holes,through_hole_score=min(count/3,1.))

def d4_budget(cid, contract, manifest, rubric, base_dir):
    budgets=contract.get('budgets',{});measures={};ratios=[]
    if not budgets:return None
    if cid=='NC-07': variants=['A','B','C'];levels=['LOD0','LOD1']
    else: variants=[None];levels=['LOD0','LOD1']
    if cid=='NC-03':
        per_module={};unique_data=set();unique_triangles=0
        for name,binding in manifest.get('roles',{}).items():
            if name not in {'straight','corner','junction_t','doorway','pier','cornice'}:continue
            objects=g.resolve(binding);m=g.mesh(objects)
            count=len(m.f) if m else 0
            if name in {'straight','corner','junction_t','doorway'}:
                per_module[name]=count;ratios.append(count/budgets['per_module_triangles'])
            for obj in objects:
                if obj.type=='MESH' and obj.data.as_pointer() not in unique_data:
                    unique_data.add(obj.data.as_pointer());evaluated=obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
                    data=evaluated.to_mesh(preserve_all_data_layers=False)
                    try:data.calc_loop_triangles();unique_triangles+=len(data.loop_triangles)
                    finally:evaluated.to_mesh_clear()
        per_module['unique_source_triangles']={'count':unique_triangles,'budget':budgets['total_unique_triangles'],'ratio':unique_triangles/budgets['total_unique_triangles']}
        ratios.append(unique_triangles/budgets['total_unique_triangles']);measures['per_module_triangles']=per_module
    else:
      for v in variants:
        for level in levels:
          binding=g.lod_binding(manifest,level,v)
          m=g.mesh(g.resolve(binding)) if binding else None
          key=(v+'_' if v else '')+level
          budget=budgets.get('lod'+level[-1]+'_triangles_per_variant' if cid=='NC-07' else 'lod'+level[-1]+'_triangles')
          if budget:
              if m is None:
                  ratio=1.3
                  measures[key+'_triangles']={'count':None,'budget':budget,'ratio':ratio,'missing_required_lod':True}
              else:
                  triangles=len(m.f);ratio=triangles/budget
                  measures[key+'_triangles']={'count':triangles,'budget':budget,'ratio':ratio}
              ratios.append(ratio)
    # Export primitive count and texture allocation are independently parsed from GLB
    # and image dimensions, not manifest declarations.
    glb=Path(base_dir)/'model.glb'
    if not glb.is_file():return row(rubric,'D4',max(ratios or [0]),'GLB absent; measured source triangle budget only',budgets=measures,missing_export=True)
    doc,glb_binary=glb_document(glb)
    primitive_groups=glb_primitive_groups(doc,cid)
    per_output=max(primitive_groups.values(),default=0) if cid in {'NC-03','NC-07'} else primitive_groups.get('whole_export',0)
    draw_budget=budgets.get('draw_primitives_per_variant',budgets.get('draw_primitives_per_module',budgets.get('draw_primitives')))
    if draw_budget:
      ratio=per_output/draw_budget;measures['export_draw_primitives']={'count_per_output':per_output,'primitive_counts_by_output':primitive_groups,'budget':draw_budget,'ratio':ratio};ratios.append(ratio)
    tex_bytes=0
    for image_index,image in enumerate(doc.get('images',[])):
        try:
            from io import BytesIO
            from PIL import Image
            if isinstance(image.get('uri'),str) and image['uri'].startswith('data:'):
                import base64
                image_data=base64.b64decode(image['uri'].split(',',1)[1])
            elif isinstance(image.get('bufferView'),int):
                view=doc['bufferViews'][image['bufferView']];start=int(view.get('byteOffset',0));end=start+int(view['byteLength'])
                image_data=glb_binary[start:end]
            else:raise g.Unresolved('Texture is not embedded in the submitted GLB')
            with Image.open(BytesIO(image_data)) as im:tex_bytes+=im.width*im.height*4*4/3
        except (OSError,ValueError,KeyError,IndexError,TypeError):
            raise g.Unresolved('Cannot independently decode an exported GLB texture')
    tb=budgets.get('texture_gpu_mib')
    if tb:
        ratio=tex_bytes/(tb*1024*1024);measures['texture_gpu_mib']={'bytes':int(tex_bytes),'budget_mib':tb,'ratio':ratio};ratios.append(ratio)
    return row(rubric,'D4',max(ratios or [0]),'Independently evaluated LOD triangle counts, parsed export primitives and image-backed texture mip allocation',budgets=measures)

def d3_gltf(cid, contract, manifest, rubric, base_dir, out_dir=None):
    metric=next(x for x in rubric['metrics'] if x['id']=='D3');glb=Path(base_dir)/'model.glb'
    if not glb.is_file():
        return row(rubric,'D3',0.,'Required model.glb is absent',missing_export=True)
    if out_dir is None:raise g.Unresolved('Roundtrip requires a verifier-owned evidence directory')
    from .render_fidelity import RenderFidelity
    source_scene=bpy.context.scene
    def production_objects():
        if cid=='NC-03':
            # The public deliverable is the independently editable native
            # module library. Catalog/test-placement copies, labels and a
            # presentation floor are not part of that exported asset library.
            for collection in bpy.data.collections:
                collection.hide_viewport=False;collection.hide_render=False
            def expose(layer):
                layer.exclude=False;layer.hide_viewport=False
                for child in layer.children:expose(child)
            expose(bpy.context.view_layer.layer_collection)
            selected={obj.name:obj for role_name,binding in manifest.get('roles',{}).items()
                      if role_name!='trim_material' for obj in g.resolve(binding)}
            for obj in selected.values():
                obj.hide_viewport=False
                obj.hide_set(False)
            bpy.context.view_layer.update()
            return list(selected.values())
        if contract.get('lod_required') is False:
            return [o for o in source_scene.objects if (o.type in g.GEOMETRY or o.instance_type=='COLLECTION') and o.visible_get() and not o.hide_render]
        if cid=='NC-07':return list({o.name:o for v in ('A','B','C') for o in g.resolve(g.lod_binding(manifest,'LOD0',v))}.values())
        return g.resolve(g.lod_binding(manifest,'LOD0'))
    frames=[int(x['frame']) for x in contract['states']]
    renderer=RenderFidelity(out_dir,contract=contract,manifest=manifest);sources={};snapshots={}
    try:
        for frame in frames:
            g.set_frame(frame);objects=production_objects();sources[frame]=g.mesh(objects)
            if sources[frame] is None:raise g.Unresolved('No source production geometry')
            snapshots[frame]=renderer.snapshot(objects,'source_f'+str(frame))
        # The submitted scene, cameras and lights do not enter the import scene.
        pre_import_objects=set(bpy.data.objects)
        cold_scene=bpy.data.scenes.new('VERIFIER_GLTF_COLD_IMPORT')
        cold_scene.unit_settings.system='METRIC';cold_scene.unit_settings.scale_length=1
        bpy.context.window.scene=cold_scene
        bpy.ops.import_scene.gltf(filepath=str(glb))
        imported=[o for o in bpy.data.objects if o not in pre_import_objects]
        def imported_production_objects():
            return [o for o in imported if (o.type in g.GEOMETRY or o.instance_type=='COLLECTION') and o.visible_get() and not o.hide_render]
        state_rows=[];bbox_errors=[]
        for frame in frames:
            g.set_frame(frame);objects=imported_production_objects();target=g.mesh(objects)
            if target is None:
                return row(rubric,'D3',0.,'Cold import contains no visible production geometry',empty_import=True,frame=frame)
            target_snapshot=renderer.snapshot(objects,'gltf_f'+str(frame))
            comparison=renderer.compare(snapshots[frame],target_snapshot,sources[frame],frame,backlight=frame==frames[0])
            bbox_error=float(np.max(np.abs(sources[frame].dimensions-target.dimensions)/np.maximum(sources[frame].dimensions,1e-6)))
            bbox_errors.append(bbox_error)
            state_rows.append(dict(frame=frame,**comparison,imported_production_objects=target.objects))
        minimum_iou=min(x['minimum_iou'] for x in state_rows)
        appearance_mae=max(x['maximum_appearance_mae'] for x in state_rows)
        silhouette_score=score(minimum_iou,.99,.90)
        bbox_score=score(max(bbox_errors),.005,.05)
        # Permit small exporter / shading differences. Gross visible losses
        # remain failures; fine material craft is primarily judged by VLM.
        appearance_score=score(appearance_mae,.04,.20)
        receipt=dict(method='actual-appearance-v1',renderer='Blender Cycles CPU',samples=16,seed=20261114,
            artifacts=renderer.artifacts,state_comparisons=state_rows,
            representation_constraints=[],material_matching=False,raw_texture_matching=False,
            tolerances=dict(silhouette_iou_full=.99,silhouette_iou_zero=.90,
                            bounds_error_full=.005,bounds_error_zero=.05,
                            appearance_mae_full=.04,appearance_mae_zero=.20))
        evidence_path=Path(out_dir)/'RENDER_EVIDENCE.json'
        evidence_path.write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n')
        evidence=dict(file=evidence_path.name,sha256=hashlib.sha256(evidence_path.read_bytes()).hexdigest(),
                      artifact_count=len(renderer.artifacts),method='actual-appearance-v1')
        return row(rubric,'D3',min(silhouette_score,bbox_score,appearance_score),
            'Cold glTF import; evaluated geometry, contractual states and actual appearance under shared cameras and lighting',
            state_comparisons=state_rows,minimum_silhouette_iou=minimum_iou,bbox_relative_errors=bbox_errors,
            appearance_mae=appearance_mae,silhouette_score=silhouette_score,bbox_score=bbox_score,
            appearance_score=appearance_score,render_evidence=evidence,
            scope='Sampled observable fidelity, not proof of identical internal representations or all animation times')
    finally:
        bpy.context.window.scene=source_scene
        renderer.close()

def d4_product(cid, manifest, rubric):
    specs={'NC-04':[('outer_shell',.001,.0025),('water_tank',.0015,.003)],
           'NC-05':[('bed',.001,.002),('lens_board',.001,.002)],
           'NC-06':[('body_panels',.001,.0025)]}
    if cid=='NC-08':specs[cid]=[('frame_core',.012,.025),('mirror_glass',.003,.005)]
    if cid not in specs:return None
    results={};values=[]
    for name,lo,hi in specs[cid]:
        measured=g.thickness(role(manifest,name),lo,hi,.001 if cid=='NC-05' else 0)
        results[name]=measured;values.append(measured['score'])
    metric_id='D5' if cid=='NC-05' else 'D4'
    return row(rubric,metric_id,min(values),
        'Two public deterministic area-weighted surface sample seeds, both normal ray directions, recorded coverage and boundary exclusions',thickness=results)

def d4_nc05(manifest,rubric):
    g.set_frame(1);bed0=role(manifest,'bed');g.set_frame(49);bed1=role(manifest,'bed');board0=role(manifest,'lens_board');body0=role(manifest,'body')
    if any(x is None for x in (bed0,bed1,board0,body0)):return None
    angle=g.matrix_rotation_score(bed0,bed1,(1,0,0),90,.5)
    lens_delta=np.asarray([0,-.1,0])
    # Re-evaluate the moving board at the contracted endpoint without trusting object transforms.
    g.set_frame(1);board_start=role(manifest,'lens_board');g.set_frame(49);board_end=role(manifest,'lens_board')
    if board_start is None or board_end is None:return None
    position=float(np.linalg.norm((board_end.center-board_start.center)-lens_delta))
    covariance=np.cov(board_end.v.T);_,vectors=np.linalg.eigh(covariance);normal=vectors[:,0]
    err_normal=math.degrees(math.acos(float(np.clip(abs(normal@np.array([0,1,0])),-1,1))))
    bellows=role(manifest,'bellows');g.set_frame(49)
    if bellows is None:return None
    edge=g.boundary_edges(bellows)
    boundary=np.unique(edge.ravel()) if len(edge) else np.array([],dtype=int)
    if len(boundary)<16:return None
    y=bellows.v[boundary,1];split=np.quantile(y,[.1,.9]);ends=[boundary[y<=split[0]],boundary[y>=split[1]]]
    seats=[role(manifest,'lens_board'),role(manifest,'body')];gaps=[]
    for vertices,seat in zip(ends,seats):
        if seat is None:return None
        distances=g.nearest(seat.tree(),bellows.v[vertices]);gaps.append({'max_m':float(distances.max()),'p95_m':float(np.quantile(distances,.95)),'samples':len(distances)})
    scores=[angle[1] if angle else 0.,score(position,.0005,.005),score(err_normal,1,5),score(max(x['max_m'] for x in gaps),.0005,.002)]
    return row(rubric,'D4',min(scores),'Pose endpoint angle, lens-board translation and fitted-plane normal plus complete geometric bellows boundary gap samples',
       bed_angle_error_degrees=None if angle is None else angle[0],lens_board_position_error_m=position,
       lens_board_normal_error_degrees=err_normal,bellows_end_boundary_gaps=gaps,subconstraint_scores=scores)

def d4_nc06(manifest,rubric):
    lining=role(manifest,'lining');body=role(manifest,'body_panels')
    if lining is None or body is None:return None
    edge=g.boundary_edges(lining)
    if not len(edge):return None
    verts=np.unique(edge.ravel());z=lining.v[verts,2];mouth=verts[z>=np.quantile(z,.95)-.02]
    if len(mouth)<16:return None
    distances=g.nearest(body.tree(),lining.v[mouth]);gap=float(np.quantile(distances,.95))
    value=score(gap,.001,.005);thickness=g.thickness(body,.001,.0025,0)
    value=min(value,thickness['score'])
    return row(rubric,'D4',value,'Main-panel thickness samples and open-boundary lining samples in the evaluated upper 20 mm mouth band',
       thickness=thickness,mouth_boundary_vertex_count=len(mouth),lining_body_gap_p95_m=gap,lining_body_gap_max_m=float(distances.max()),lining_seam_score=score(gap,.001,.005))

def d5_nc07(manifest,rubric):
    details={};lod_scores=[];overdraw=[];connections=[]
    for letter in 'ABC':
        a=g.mesh(g.resolve(g.lod_binding(manifest,'LOD0',letter)));b=g.mesh(g.resolve(g.lod_binding(manifest,'LOD1',letter)))
        stems=g.mesh([o for o in g.resolve(manifest.get('roles',{}).get('stems',{})) if f'{letter}.LOD0.' in o.name])
        leaves=g.mesh([o for o in g.resolve(manifest.get('roles',{}).get('leaves',{})) if f'{letter}.LOD0.' in o.name])
        if any(x is None for x in (a,b,stems,leaves)):return None
        view_iou=[];view_overdraw=[]
        for i in range(12):
            direction=(math.sin(i*math.tau/12),math.cos(i*math.tau/12),0)
            res=256;am,_=g.raster(a,direction,150,res,reference=a);bm,_=g.raster(b,direction,150,res,reference=a);view_iou.append(g.iou(am,bm))
            res=1024;mask,count=g.raster(a,direction,900,res,reference=a,alpha=True,overdraw=True)
            covered=count>0;ratio=float(count.sum()/max(mask.sum(),1));view_overdraw.append(ratio)
        comp_scores=[];sample_rows=[]
        for group in g.components(leaves):
            vertices=np.unique(leaves.f[group]);v=leaves.v[vertices];root=v[np.argsort(v[:,2])[:max(3,int(len(v)*.02))]]
            d=g.nearest(stems.tree(),root);dist=float(d.min());sample_rows.append(dist);comp_scores.append(float(dist<=.003))
        lod_iou=min(view_iou);mean_overdraw=float(np.mean(view_overdraw));connection=frac(comp_scores)
        lod_scores.append(score(lod_iou,.92,.80));overdraw.append(score(mean_overdraw,4,7));connections.append(connection or 0)
        details[letter]={'lod1_12_view_iou':view_iou,'minimum_lod_iou':lod_iou,'overdraw_12_view':view_overdraw,
          'mean_overdraw_ratio':mean_overdraw,'leaf_component_base_distances_m':sample_rows,'leaf_base_fraction_within_3mm':connection}
    return row(rubric,'D5',min(lod_scores+overdraw+connections),
      'Twelve-view 150 px silhouette comparison, 900 px per-triangle screen coverage accumulation and per-component leaf-base proximity',variants=details)

def task_specific_d5(cid, contract, manifest, rubric):
    if cid=='NC-01':
        shells=[role(manifest,'front_shell'),role(manifest,'rear_shell')]
        ts=[g.thickness(x,.0015,.003,0) for x in shells]
        battery,door=role(manifest,'battery'),role(manifest,'battery_door')
        lod0=g.mesh(g.resolve(g.lod_binding(manifest,'LOD0')));lod1=g.mesh(g.resolve(g.lod_binding(manifest,'LOD1')))
        lod=g.lod_test(lod0,lod1,160,views=6) if lod0 and lod1 else {'minimum_iou':0}
        g.set_frame(1);door0=role(manifest,'battery_door');bat0=role(manifest,'battery')
        g.set_frame(25);door25=role(manifest,'battery_door')
        g.set_frame(49);bat49=role(manifest,'battery')
        if any(x is None for x in (door0,door25,bat0,bat49)):return None
        angle=g.matrix_rotation_score(door0,door25,(1,0,0),-105,.5)
        battery_error=float(np.linalg.norm((bat49.center-bat0.center)-np.array([0,.08,0])))
        shell_front,shell_rear=role(manifest,'front_shell'),role(manifest,'rear_shell')
        anchor_name=manifest.get('anchors',{}).get('battery_socket');anchor=bpy.data.objects.get(anchor_name) if anchor_name else None
        depth=[]
        if shell_front is not None and shell_rear is not None and anchor is not None:
            center=np.asarray(anchor.matrix_world.translation)*g.scale();y0=min(shell_front.bounds[0,1],shell_rear.bounds[0,1])-.002
            width,height=bat0.dimensions[[0,2]];front_tree,rear_tree=shell_front.tree(),shell_rear.tree()
            for ix in range(9):
              for iz in range(9):
                x=center[0]+(ix/8-.5)*width;z=center[2]+(iz/8-.5)*height
                f=g.ray_hits(front_tree,[x,y0,z],[0,1,0],1.0);r=g.ray_hits(rear_tree,[x,y0,z],[0,1,0],1.0)
                fy=[y0+h[0] for h in f if y0+h[0]<center[1]];ry=[y0+h[0] for h in r if y0+h[0]>center[1]]
                if fy and ry:depth.append(min(ry)-max(fy))
        if len(depth)<32:return None
        bay_fraction=sum(x>=.04 for x in depth)/len(depth)
        values=[min(x['score'] for x in ts),score(lod['minimum_iou'],.97,.90),angle[1] if angle else 0.,score(battery_error,.0005,.005),bay_fraction]
        return row(rubric,'D5',min(values),'Shell thickness, battery-bay clear-depth section raster, state endpoint transforms and six-view LOD silhouette IoU',
          shell_thickness=ts,lod=lod,door_angle_error_degrees=None if angle is None else angle[0],battery_endpoint_error_m=battery_error,
          battery_bay_depth_samples_m=depth,battery_bay_fraction_at_least_40mm=bay_fraction)
    if cid=='NC-02':
        cabinet=role(manifest,'cabinet_shell');th=g.thickness(cabinet,.0015,.003,0)
        lod0=g.mesh(g.resolve(g.lod_binding(manifest,'LOD0')));lod1=g.mesh(g.resolve(g.lod_binding(manifest,'LOD1')))
        lod=g.lod_test(lod0,lod1,180,views=6) if lod0 and lod1 else {'minimum_iou':0}
        vents=role(manifest,'vents'); shell=role(manifest,'cabinet_shell'); openings=[]
        if vents:
            # Two half-voxel-offset front-to-back grid passes over the visible panel.
            openings=g.projected_openings(vents,shell,axis=1,cell=.001,shifts=(0,.5))
        collision_roles=[o for o in g.resolve(manifest.get('collision',{})) if o.type=='MESH']
        from scipy.spatial import ConvexHull
        hulls=[]
        for obj in collision_roles:
            m=g.mesh([obj])
            try:count=len(ConvexHull(m.v).vertices) if m and len(m.v)>=4 else 0
            except Exception as exc:hulls.append({'object':obj.name,'measurement_error':type(exc).__name__});continue
            hulls.append({'object':obj.name,'convex_hull_vertices':count,'within_64_vertex_limit':count<=64})
        if any('measurement_error' in x for x in hulls):return None
        hull_score=float(len(hulls)<=12 and all(x['within_64_vertex_limit'] for x in hulls))
        moving_proxy={'door':False,'tray':False};motion=[]
        for frame in (1,33,65):
            g.set_frame(frame)
            motion.append({o.name:g.mesh([o]).center for o in collision_roles})
        if len(motion)==3:
            for key,target,first,last in [('door','door',0,1),('tray','tray',1,2)]:
                g.set_frame((1,33,65)[first]);a=role(manifest,target);g.set_frame((1,33,65)[last]);b=role(manifest,target)
                if a is None or b is None:continue
                delta=b.center-a.center
                for name in motion[0]:
                    moved=motion[last][name]-motion[first][name]
                    if np.linalg.norm(moved-delta)<=.001:moving_proxy[key]=True
        move_score=float(all(moving_proxy.values()))
        measures={'shell_thickness_score':th['score'],'lod_iou_score':score(lod['minimum_iou'],.96,.88),
            'vent_opening_score':float(np.mean([x['open_fraction'] for x in openings])) if openings else 0.,
            'collision_hull_budget_score':hull_score,'moving_proxy_score':move_score}
        return row(rubric,'D5',min(measures.values()),
          'Cabinet thickness, six-view LOD contour, 1 mm vent ray grids, convex-hull vertex budgets and measured moving proxy transforms',
          thickness=th,lod=lod,vent_opening_runs=openings,collision_proxy_hulls=hulls,moving_proxy_translation_matches=moving_proxy,subconstraint_scores=measures)
    if cid=='NC-04':
        tank=role(manifest,'water_tank');cup=role(manifest,'portafilter')
        if tank is None or cup is None:return None
        # A sealed tank and a top-open vessel are measured separately; unresolved
        # voxel columns cannot be converted into a volume.
        tank_v=g.cavity(tank,.001)['volume_litres']
        cup_receipt=g.cavity(cup,.0005);cup_v=cup_receipt['volume_litres'];runs=cup_receipt['runs']
        dims=np.min(np.asarray([x['cavity_dimensions_m'] for x in runs]),axis=0)
        cup_depth=float(dims[2]);cup_radius=float(min(dims[0],dims[1])*.5)
        cup_score=min(score(cup_depth,.03,.02),score(cup_radius,.02,.015),float(cup_v>0.))
        value=min(score(tank_v,.8,.4),cup_score)
        return row(rubric,'D5',value,'Two-offset half-millimetre cavity voxelization with independently bounded cup interior and water-tank volume',water_tank_litres=tank_v,portafilter_cavity_litres=cup_v,portafilter_depth_m=cup_depth,portafilter_inner_radius_m=cup_radius,portafilter_cavity_dimensions_m=dims.tolist(),portafilter_cavity_runs=runs)
    if cid=='NC-05':
        hinges=role(manifest,'hinges');link_rows=[]
        if hinges is None:return None
        for side in ('struts_left','struts_right'):
            for obj in g.resolve(manifest.get('roles',{}).get(side,{})):
                if obj.type not in g.GEOMETRY:continue
                m=g.mesh([obj])
                if m is None:continue
                cov=np.cov(m.v.T);eigen,vectors=np.linalg.eigh(cov);axis=vectors[:,int(np.argmax(eigen))]
                projection=m.v@axis;ends=[m.v[int(np.argmin(projection))],m.v[int(np.argmax(projection))]]
                distances=[float(hinges.tree().find_nearest(Vector(p))[3]) for p in ends]
                link_rows.append({'rod':obj.name,'endpoint_distances_m':distances,'score':min(score(max(distances),.0005,.002),1.)})
        if not link_rows:return None
        return row(rubric,'D5',min(x['score'] for x in link_rows),
                   'Measured linkage rod endpoints to hinge geometry; each endpoint uses closest evaluated triangle distance',
                   strut_endpoint_checks=link_rows)
    if cid=='NC-06':
        body=g.merge([role(manifest,'body_panels'),role(manifest,'end_panels'),role(manifest,'base')])
        anchors=g.resolve(manifest.get('roles',{}).get('handle_anchors',{}));anchor_rows=[]
        for obj in anchors:
            if obj.type not in g.GEOMETRY:continue
            c=g.contact(g.mesh([obj]),body,.003);anchor_rows.append({'object':obj.name,**c})
        anchor_score=frac([x.get('within') for x in anchor_rows]) if anchor_rows else None
        tape,teeth=role(manifest,'zipper_tape'),role(manifest,'zipper_teeth')
        if anchor_score is None or tape is None or teeth is None:return None
        pts,_,_,_=g.sample(teeth,g.SEEDS[0],4096);dist=g.nearest(tape.tree(),pts)
        coverage=float(np.mean(dist<=.003))
        tooth_objs=g.resolve(manifest.get('roles',{}).get('zipper_teeth',{}));front=[o for o in tooth_objs if o.type in g.GEOMETRY and 'front' in o.name.lower()];back=[o for o in tooth_objs if o.type in g.GEOMETRY and 'back' in o.name.lower()]
        g.set_frame(1);front_mesh=g.mesh(front);back_mesh=g.mesh(back)
        if front_mesh is None or back_mesh is None:return None
        gap_a=g.nearest(back_mesh.tree(),g.sample(front_mesh,g.SEEDS[0],4096)[0]);gap_b=g.nearest(front_mesh.tree(),g.sample(back_mesh,g.SEEDS[1],4096)[0])
        gap=float(max(np.quantile(gap_a,.99),np.quantile(gap_b,.99)));gap_score=score(gap,.001,.005)
        return row(rubric,'D5',min(anchor_score,coverage,gap_score),'Contact distances for handle anchors, area-weighted zipper tooth-to-tape coverage, and closed-state tooth-row separation',
          handle_anchor_checks=anchor_rows,handle_anchor_pass_fraction=anchor_score,zipper_tape_coverage=coverage,
          zipper_tooth_tape_distance_p95_m=float(np.quantile(dist,.95)),closed_tooth_row_distance_p99_m=gap,zipper_gap_score=gap_score)
    if cid=='NC-08':
        pairs=[('crest','frame_core'),('scroll_left','frame_core'),('leaf_clusters','frame_core')];contacts={};vals=[]
        for a,b in pairs:
            m1,m2=role(manifest,a),role(manifest,b);c=g.contact(m1,m2,.0005);contacts[a+'_to_'+b]=c;vals.append(float(c.get('within',False)))
        backing=role(manifest,'backing');mount_objs=g.resolve(manifest.get('roles',{}).get('mounts',{}))
        fixings=[o for o in mount_objs if o.type in g.GEOMETRY and ('screw' in o.name.lower() or 'tab' in o.name.lower())]
        mount_rows=[]
        for obj in fixings:
            m=g.mesh([obj]);mount_rows.append({'object':obj.name,**g.contact(m,backing,.001)})
        mount_score=frac([x.get('within') for x in mount_rows]) if mount_rows else None
        if mount_score is None:return None
        return row(rubric,'D5',min(sum(vals)/len(vals),mount_score),'Exact triangle attachment distances for crown, scroll, leaves and physical board fixing pieces',attachment_pairs=contacts,mount_fixings=mount_rows,mount_pass_fraction=mount_score)
    if cid=='NC-07':return d5_nc07(manifest,rubric)
    if cid=='NC-03':
        return d5_nc03(contract,manifest,rubric)
    return None

def d4_nc04(manifest,rubric):
    base=d4_product('NC-04',manifest,rubric)
    if base is None:return None
    tray_objects=g.resolve(manifest.get('roles',{}).get('drip_tray',{}))
    decl=manifest.get('variant_parameters',{}).get('drip_grille',{});wanted=decl.get('object')
    grille=bpy.data.objects.get(wanted) if isinstance(wanted,str) else None
    if grille is None or grille not in tray_objects:return None
    grill_mesh=g.mesh([grille]);open_grid=g.projected_openings(grill_mesh,grill_mesh,axis=2,cell=.0005,shifts=(0,.5))
    opening=min(x['open_fraction'] for x in open_grid)
    opening_score=score(opening,.90,.50)
    base['value']=min(base['value'],opening_score)
    base['submeasurements']['drip_grille_open_area_fraction']=opening
    base['submeasurements']['drip_grille_raster_runs']=open_grid
    base['submeasurements']['drip_grille_open_area_score']=opening_score
    return base

def measure(contract, rubric, manifest, base_dir):
    cid=contract['id'];metrics={};tasks={
       'NC-01':lambda:d2_motion(cid,contract,manifest,rubric),
       'NC-02':lambda:d2_motion(cid,contract,manifest,rubric),
       'NC-03':lambda:d2_nc03(contract,manifest,rubric),
       'NC-04':lambda:d2_motion(cid,contract,manifest,rubric),
       'NC-05':lambda:d2_motion(cid,contract,manifest,rubric),
       'NC-06':lambda:d2_nc06(contract,manifest,rubric),
       'NC-07':lambda:d2_nc07(contract,manifest,rubric),
       'NC-08':lambda:d2_nc08(manifest,rubric)}
    try:
        value=tasks[cid]()
        if value is not None:metrics['D2']=value
        else:metrics.setdefault('_unresolved',{})['D2']={'reason':'The adapter did not produce every submeasurement required by the rubric.'}
    except Exception as exc:metrics.setdefault('_unresolved',{})['D2']={'type':type(exc).__name__,'message':str(exc),'traceback':traceback.format_exc()[-3000:]}
    d4_fn={'NC-04':lambda:d4_nc04(manifest,rubric),'NC-05':lambda:d4_nc05(manifest,rubric),
           'NC-06':lambda:d4_nc06(manifest,rubric),'NC-08':lambda:d4_product(cid,manifest,rubric)}.get(cid)
    if d4_fn is None:d4_fn=lambda:d4_budget(cid,contract,manifest,rubric,base_dir)
    try:
        value=d4_fn()
        if value is not None:metrics['D4']=value
        else:metrics.setdefault('_unresolved',{})['D4']={'reason':'The adapter did not produce every submeasurement required by the rubric.'}
    except Exception as exc:metrics.setdefault('_unresolved',{})['D4']={'type':type(exc).__name__,'message':str(exc),'traceback':traceback.format_exc()[-3000:]}
    if cid=='NC-05':
        try:
            links=task_specific_d5(cid,contract,manifest,rubric);thickness=d4_product(cid,manifest,rubric)
            if links is not None and thickness is not None:
                thickness['value']=min(links['value'],thickness['value'])
                thickness['submeasurements']['linkage']=links['submeasurements'];metrics['D5']=thickness
            else:metrics.setdefault('_unresolved',{})['D5']={'reason':'Both linkage endpoints and plate thickness must be measured.'}
        except Exception as exc:metrics.setdefault('_unresolved',{})['D5']={'type':type(exc).__name__,'message':str(exc),'traceback':traceback.format_exc()[-3000:]}
    else:
        try:
            value=task_specific_d5(cid,contract,manifest,rubric)
            if value is not None:metrics['D5']=value
            else:metrics.setdefault('_unresolved',{})['D5']={'reason':'The adapter did not produce every submeasurement required by the rubric.'}
        except Exception as exc:metrics.setdefault('_unresolved',{})['D5']={'type':type(exc).__name__,'message':str(exc),'traceback':traceback.format_exc()[-3000:]}
    if contract['domain']=='game':
        try:
            value=d3_gltf(cid,contract,manifest,rubric,base_dir)
            if value is not None:metrics['D3']=value
            else:metrics.setdefault('_unresolved',{})['D3']={'reason':'All PBR factors, texture pixels, contractual states, bounds and silhouette measures were not available.'}
        except Exception as exc:metrics.setdefault('_unresolved',{})['D3']={'type':type(exc).__name__,'message':str(exc),'traceback':traceback.format_exc()[-3000:]}
    return metrics

def run(input_path, contract_path, rubric_path, out_path):
    src=Path(input_path);contract=json.loads(Path(contract_path).read_text());rubric=json.loads(Path(rubric_path).read_text())
    bpy.ops.wm.open_mainfile(filepath=str(src),load_ui=False,use_scripts=False)
    manifest_path=src.parent/'handoff_manifest.json';manifest=json.loads(manifest_path.read_text())
    active={row['id'] for row in rubric['metrics'] if row.get('kind')=='deterministic'}
    if active <= {'D1','D3'}:
        metrics={}
        if contract['domain']=='game' and 'D3' in active:
            try:
                value=d3_gltf(contract['id'],contract,manifest,rubric,src.parent,Path(out_path).parent/'shader_fidelity')
                if value is not None:metrics['D3']=value
                else:metrics.setdefault('_unresolved',{})['D3']={'reason':'The game export roundtrip did not produce every required check.'}
            except Exception as exc:
                metrics.setdefault('_unresolved',{})['D3']={'type':type(exc).__name__,'message':str(exc),'traceback':traceback.format_exc()[-3000:]}
    else:
        metrics=measure(contract,rubric,manifest,src.parent)
    fingerprint=lambda doc:hashlib.sha256(json.dumps(doc,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    packet={'schema_version':'candidate-deterministic-measurements-v1','probe_version':'candidate-blender-geometry-v9',
       'task_id':contract['id'],'source_blend_sha256':hashlib.sha256(src.read_bytes()).hexdigest(),
       'rubric_fingerprint':fingerprint(rubric),'contract_fingerprint':fingerprint(contract),
       'source_glb_sha256':hashlib.sha256((src.parent/'model.glb').read_bytes()).hexdigest() if (src.parent/'model.glb').is_file() else None,
       'blender_version':bpy.app.version_string,'status':'measured' if metrics else 'measurement_unavailable','metrics':metrics}
    Path(out_path).write_text(json.dumps(packet,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
