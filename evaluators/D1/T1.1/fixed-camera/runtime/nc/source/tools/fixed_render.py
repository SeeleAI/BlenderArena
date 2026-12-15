"""Private, immutable per-task cameras. Geometry never controls the render rig."""
from pathlib import Path
from contextlib import contextmanager
import json,hashlib,math,os
import bpy
from mathutils import Matrix,Vector
from evidence_repair import GEOMETRY, binding_objects, module_root, common_root, variant_binding, native_export_context,measure_edit_operations

VERSION='nc-fixed-camera-v39'

def write(path,value):
    Path(path).parent.mkdir(parents=True,exist_ok=True)
    Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n')

def production_objects(manifest,original,renderable,lod0):
    """Respect a native asset boundary; retain undeclared geometry inside it."""
    name=manifest.get('asset_root','');obj=bpy.data.objects.get(name);col=bpy.data.collections.get(name)
    if obj: members={obj,*obj.children_recursive};method='native_object_descendants'
    elif col:members=set(col.all_objects);method='native_collection_recursive'
    else:members=set(original);method='unresolved_root_all_visible_geometry'
    members={o for o in members if o.type in GEOMETRY or (o.type=='EMPTY' and o.instance_type=='COLLECTION')}
    # LOD selection is a declared production representation, never a camera fit.
    selected=[o for o in members if o.name in renderable]
    if lod0:selected=[o for o in lod0 if o in members]
    receipt={'method':method,'root':name,'objects':sorted(o.name for o in selected),
      'outside_root_visible_geometry':sorted(o.name for o in original if o.type in GEOMETRY and o.name in renderable and o not in members),
      'unbound_inside_root_retained':True,'geometry_rescaled_or_recentered':False}
    return sorted(selected,key=lambda o:o.name),receipt

class FrozenRenderer:
    def __init__(self,source_scene,source,contract,manifest,visible,roles,inspection,out,args):
        self.source_scene=source_scene;self.source=Path(source);self.contract=contract;self.manifest=manifest
        self.visible=list(visible);self.roles=roles;self.inspection=inspection;self.out=Path(out);self.args=args
        rig_path=Path(__file__).resolve().parents[1]/'private_rigs'/(contract['id']+'.json')
        self.rig=json.loads(rig_path.read_text());self.rig_hash=hashlib.sha256(rig_path.read_bytes()).hexdigest()
        if self.rig['task_id']!=contract['id'] or self.rig['version']!=VERSION:raise ValueError('Private rig identity mismatch')
        self.scale=inspection['unit_scale'];self.cache={};self.images=[];self.operations=[];self.errors=[]
        self.scene=bpy.data.scenes.new('PRIVATE_FIXED_RENDER_SCENE');s=self.scene
        s.render.engine='CYCLES';s.cycles.device='CPU';s.cycles.samples=self.rig['samples'];s.cycles.use_denoising=True
        s.cycles.seed=20261123;s.cycles.use_animated_seed=False;s.cycles.max_bounces=8;s.cycles.transparent_max_bounces=32
        s.render.threads_mode='FIXED';s.render.threads=4;s.render.film_transparent=True
        s.render.use_compositing=False;s.render.use_sequencer=False;s.render.image_settings.file_format='PNG';s.render.image_settings.color_mode='RGBA'
        s.render.resolution_percentage=100;s.render.image_settings.color_depth='8'
        s.view_settings.view_transform=self.rig['view_transform'];s.view_settings.exposure=self.rig['exposure']
        s.world=bpy.data.worlds.new('PRIVATE_FIXED_WORLD');s.world.use_nodes=True
        s.world.node_tree.nodes['Background'].inputs['Color'].default_value=self.rig['world_color']
        s.world.node_tree.nodes['Background'].inputs['Strength'].default_value=self.rig['world_strength']
        if args.device!='CPU':
            preferences=bpy.context.preferences.addons['cycles'].preferences;preferences.compute_device_type='CUDA';preferences.get_devices()
            devices=[d for d in preferences.devices if d.type=='CUDA']
            for device in preferences.devices:device.use=device in devices
            if not devices:raise RuntimeError('Requested CUDA but no CUDA device is available')
            s.cycles.device='GPU'
        camera=bpy.data.cameras.new('PRIVATE_FROZEN_CAMERA');self.camera=bpy.data.objects.new(camera.name,camera)
        s.collection.objects.link(self.camera);s.camera=self.camera
        self.lights=[]
        for i in range(3):
            data=bpy.data.lights.new(f'PRIVATE_FROZEN_LIGHT_{i}','AREA');obj=bpy.data.objects.new(data.name,data);s.collection.objects.link(obj);self.lights.append(obj)
        self.gray=self.material('PRIVATE_SHARED_NEUTRAL',(.32,.32,.32,1))
        self.mask=self.material('PRIVATE_ROLE_MASK',(1,1,1,1),emission=True)
        self.native_edit_operations=measure_edit_operations(roles,self.gray)
        inspection['material_swap']={'operations':self.native_edit_operations,
          'exact_role_only':bool(self.native_edit_operations) and all(r['exact_target_only'] for r in self.native_edit_operations)}
        write(self.out/'INSPECTION.json',inspection)
        self._imported=None
        self.limit=set(filter(None,(args.validation_views or '').split(',')))
        self.preview_scale=args.validation_scale
        self.pending_controls=[]

    def material(self,name,color,emission=False):
        m=bpy.data.materials.new(name);m.use_nodes=True;n=m.node_tree.nodes
        if emission:
            n.clear();out=n.new('ShaderNodeOutputMaterial');e=n.new('ShaderNodeEmission');e.inputs['Color'].default_value=color;m.node_tree.links.new(e.outputs[0],out.inputs['Surface'])
        else:n['Principled BSDF'].inputs['Base Color'].default_value=color;n['Principled BSDF'].inputs['Roughness'].default_value=.45
        return m

    def evaluated_copies(self,objects,transform=None):
        objects=set(objects);names={o.name for o in objects};out=[]
        with bpy.context.temp_override(scene=self.source_scene,view_layer=self.source_scene.view_layers[0]):
            bpy.context.view_layer.update();dg=bpy.context.evaluated_depsgraph_get()
            entries=[]
            # Native module libraries may be deliberately hidden from the
            # presentation catalog. Evaluate their actual data directly; the
            # viewport instance iterator omits hidden library objects.
            for original in sorted(objects,key=lambda o:o.name):
                if original.type in GEOMETRY:
                    entries.append((original,original.matrix_world.copy()))
            for instance in dg.object_instances:
                ob=instance.object;parent=instance.parent
                if not instance.is_instance or not parent or parent.original.name not in names:continue
                if ob.type not in GEOMETRY:continue
                entries.append((ob.original,instance.matrix_world.copy()))
            # Keep original datablock references, not evaluated pointers: adding
            # snapshot meshes can invalidate previously held evaluated objects.
            for original,matrix in entries:
                bpy.context.view_layer.update();ob=original.evaluated_get(dg)
                try:mesh=bpy.data.meshes.new_from_object(ob,preserve_all_data_layers=True,depsgraph=dg)
                except RuntimeError as exc:raise RuntimeError(f'Cannot snapshot geometry {ob.name!r}, type={ob.type}: {exc}') from exc
                if not mesh.polygons:bpy.data.meshes.remove(mesh);continue
                mesh.materials.clear()
                for slot in ob.material_slots:mesh.materials.append(slot.material)
                cp=bpy.data.objects.new('PRIVATE_SNAPSHOT_'+ob.original.name,mesh);self.scene.collection.objects.link(cp)
                cp.matrix_world=(transform or Matrix.Identity(4))@Matrix.Scale(self.scale,4)@matrix
                cp['source_object']=ob.original.name;cp.hide_render=True;out.append(cp)
        return out

    def frame(self,frame):
        with bpy.context.temp_override(scene=self.source_scene,view_layer=self.source_scene.view_layers[0]):
            self.source_scene.frame_set(frame);bpy.context.view_layer.update()

    def snapshot(self,frame,kind='asset',role=None):
        key=(frame,kind,role)
        if key not in self.cache:
            self.frame(frame)
            objects=self.visible if kind=='asset' else self.roles.get(role,[]) if kind=='role' else []
            if self.contract['id']=='NC-03' and kind=='role':
                rows=[]
                for i,module in enumerate(['straight','corner','junction_t','doorway']):
                    if role in {'straight','corner','junction_t','doorway'} and role!=module:continue
                    copies=self.module_copies(module,(0,i*3,0))
                    selected={o.name for o in self.roles.get(role,[])}
                    keep=[o for o in copies if o.get('source_object') in selected]
                    self.remove([o for o in copies if o not in keep]);rows+=keep
                self.cache[key]=rows
            else:self.cache[key]=self.evaluated_copies(objects)
        return self.cache[key]

    def module_copies(self,role,position=(0,0,0),angle=0,variant=None):
        from mathutils import Matrix
        native_binding=variant_binding(self.manifest,role,variant) if variant else None
        root,objects=module_root(self.manifest,role,native_binding)
        # Public R1 defines module-local coordinates. Remove only native catalog
        # rigid placement; retain authored scale, shape and local origin errors.
        rigid=Matrix.Translation(root.matrix_world.translation*self.scale)@root.matrix_world.to_quaternion().to_matrix().to_4x4()
        transform=Matrix.Translation(Vector(position))@Matrix.Rotation(angle,4,'Z')@rigid.inverted()
        copies=self.evaluated_copies(objects,transform)
        if native_binding and native_binding.get('material_override_name'):
            material=bpy.data.materials[native_binding['material_override_name']]
            for obj in copies:
                for i,m in enumerate(obj.data.materials):
                    if m and m.name in native_binding.get('replace_materials',[]):obj.data.materials[i]=material
        return copies

    def default_context(self,frame):
        if self.contract['id']=='NC-03':
            key=(1,'catalog')
            if key not in self.cache:
                self.frame(1);rows=[]
                for i,role in enumerate(['straight','corner','junction_t','doorway']):rows+=self.module_copies(role,(0,i*3,0))
                self.cache[key]=rows
            return self.cache[key]
        if self.contract['id']=='NC-07':
            key=(frame,'plant_catalog')
            if key not in self.cache:
                self.frame(frame);rows=[]
                for i,role in enumerate(['variant_a','variant_b','variant_c']):
                    rows+=self.plant_copies(role,'lod0',((i-1)*1.05,0,0))
                self.cache[key]=rows
            return self.cache[key]
        return self.snapshot(frame)

    def plant_copies(self,role,level='lod0',position=(0,0,0),imported=None):
        """Place native variant-local assets in a fixed inspection fixture.

        Remove only native library translation/rotation, never authored scale,
        local pivot offsets, dimensions or wind deformation. The camera stays
        identical across submissions. Do not derive a placement from bounds.
        """
        from pilot_blender import resolve,lod_binding
        letter=role[-1].upper();anchors=self.manifest.get('anchors') or {}
        objects=resolve(lod_binding(self.manifest,level,letter))
        keys=([role+'_lod1_root','lod1_root_'+letter] if level=='lod1' else [])+[role+'_root',role[-1]+'_root','root_'+letter,'rig_'+letter]
        root=next((bpy.data.objects[anchors[k]] for k in keys if isinstance(anchors.get(k),str) and anchors[k] in bpy.data.objects),None)
        if not objects and root:
            members={root,*root.children_recursive}
            objects=[o for o in resolve(lod_binding(self.manifest,level)) if o in members]
        if not objects and level=='lod0':
            objects=[o for o in self.roles.get(role,[]) if o in self.visible]
        if not objects:raise ValueError('Cannot resolve native '+role+' '+level)
        if root is None:root=common_root(objects)
        if root is None:raise ValueError('No unique native root for '+role+' '+level)
        # A shared library root is not a per-variant placement. Some deliveries
        # bake their catalog offsets into vertices. Do not add another catalog
        # offset or invent a local origin from a measured geometry centroid.
        descendants={root,*root.children_recursive}
        shared_root=any(any(o in descendants for o in self.roles.get(other,[]))
          for other in ['variant_a','variant_b','variant_c'] if other!=role)
        if shared_root:transform=Matrix.Identity(4)
        else:
            rigid=Matrix.Translation(root.matrix_world.translation*self.scale)@root.matrix_world.to_quaternion().to_matrix().to_4x4()
            transform=Matrix.Translation(Vector(position))@rigid.inverted()
        if imported is not None:
            targets,method=native_export_context(objects,imported,level)
            if not targets:raise ValueError('Cannot bind imported '+role+' '+level+': '+method)
            objects=targets
        copies=self.evaluated_copies(objects,transform)
        self.operations.append({'operation':'native_variant_fixture','role':role,'lod':level,'root':root.name,
          'fixed_position_m':list(position) if not shared_root else None,'shared_library_root_native_coordinates_retained':shared_root,
          'authored_scale_preserved':True,'placement_from_bounds':False})
        return copies

    def gltf(self):
        if self._imported is None:
            with bpy.context.temp_override(scene=self.source_scene,view_layer=self.source_scene.view_layers[0]):
                before=set(bpy.data.objects)
                bpy.ops.import_scene.gltf(filepath=str(self.source.parent/'model.glb'))
                self._imported=[o for o in bpy.data.objects if o not in before]
                for obj in self._imported:obj.hide_render=True
        return self._imported

    def context(self,shot):
        op,role=shot['operation'],shot.get('role');frame=shot['frame'];temp=[]
        context=self.default_context(frame)
        if op=='role' or op=='mask':context=self.snapshot(frame,'role',role)
        elif op=='lod':
            from pilot_blender import resolve,lod_binding
            if self.contract['id']=='NC-07':context=self.plant_copies(shot['fixture'],role)
            else:context=self.evaluated_copies(resolve(lod_binding(self.manifest,role)))
            temp=context
        elif op=='variant':
            if self.contract['id']=='NC-07':context=self.plant_copies(role);temp=context
            else:context=self.snapshot(frame,'role',role)
        elif op=='gltf':
            if self.contract['id']=='NC-07':
                imported=self.gltf();context=[]
                for i,variant in enumerate(['variant_a','variant_b','variant_c']):
                    context+=self.plant_copies(variant,'lod0',((i-1)*1.05,0,0),imported)
                temp=context
            elif self.contract['id']=='NC-03':
                # Imported module matching must preserve the same canonical fixture.
                imported=self.gltf();context=[]
                for i,module in enumerate(['straight','corner','junction_t','doorway']):
                    root,native=module_root(self.manifest,module);targets,method=native_export_context(native,imported)
                    if not targets:raise ValueError('Cannot bind imported module '+module+': '+method)
                    rigid=Matrix.Translation(root.matrix_world.translation*self.scale)@root.matrix_world.to_quaternion().to_matrix().to_4x4()
                    context+=self.evaluated_copies(targets,Matrix.Translation(Vector((0,i*3,0)))@rigid.inverted())
                temp=context
            else:
                imported=self.gltf();targets,method=native_export_context(self.visible,imported)
                if not targets:raise ValueError('Cannot bind imported production representation: '+method)
                context=self.evaluated_copies(targets);temp=context
        elif op in {'module','module_replace','module_variant'}:
            context=self.module_copies(role,variant=shot.get('fixture') if op=='module_variant' else None);temp=context
        elif op=='assembly':
            context=[]
            for module,position,angle in shot['fixture']:context+=self.module_copies(module,position,angle)
            temp=context
        elif op=='section':
            import bmesh
            context=self.evaluated_copies(self.visible);temp=context
            for obj in context:
                bm=bmesh.new();bm.from_mesh(obj.data)
                point=obj.matrix_world.inverted()@Vector((0,0,0));normal=obj.matrix_world.to_3x3().transposed()@Vector((1,0,0))
                bmesh.ops.bisect_plane(bm,geom=list(bm.verts)+list(bm.edges)+list(bm.faces),dist=1e-6,plane_co=point,plane_no=normal,clear_outer=True,clear_inner=False)
                bm.to_mesh(obj.data);bm.free()
        elif op in {'transmission','reflection'}:
            # Verifier-created checker board is fixed from the public nominal
            # dimensions, independent of delivered cameras, bounds or materials.
            w,d,h=self.rig['nominal_dimensions_m'];size=max(w,d,h)
            mesh=bpy.data.meshes.new('PRIVATE_CHECKER_BOARD')
            y=d*2 if op=='transmission' else -size*2
            if op=='transmission' and role:
                context=self.snapshot(frame,'role',role)
                y = -d*2 if shot['camera_to_world'][1][3] > shot['target'][1] else d*2
            cx=0 if op=='transmission' else -size
            mesh.from_pydata([(cx-size,y,-size),(cx+size,y,-size),(cx+size,y,size*2),(cx-size,y,size*2)],[],[(0,1,2,3)])
            board=bpy.data.objects.new(mesh.name,mesh);self.scene.collection.objects.link(board)
            mat=self.material('PRIVATE_CHECKER_MATERIAL',(.8,.8,.8,1));nodes=mat.node_tree.nodes
            checker=nodes.new('ShaderNodeTexChecker');checker.inputs['Scale'].default_value=10
            checker.inputs['Color1'].default_value=(.03,.03,.03,1);checker.inputs['Color2'].default_value=(.8,.8,.8,1)
            mat.node_tree.links.new(checker.outputs['Color'],nodes['Principled BSDF'].inputs['Base Color'])
            board.data.materials.append(mat);context=list(context)+[board];temp=[board]
        self.operations.append({'view_id':shot['id'],'operation':op,'role':role,'source_objects':sorted({o.get('source_object','') for o in context})})
        return context,temp

    def set_rig(self,shot):
        s=self.scene;c=self.camera
        s.camera=c;c.animation_data_clear();c.data.animation_data_clear()
        c.matrix_world=Matrix(shot['camera_to_world']);c.data.type=shot['projection'];c.data.ortho_scale=shot['ortho_scale']
        c.data.lens=shot['lens_mm'];c.data.sensor_width=shot['sensor_width_mm'];c.data.clip_start=shot['clip_start'];c.data.clip_end=shot['clip_end']
        c.data.shift_x=c.data.shift_y=0
        s.render.resolution_x=max(64,round(shot['resolution'][0]*self.preview_scale));s.render.resolution_y=max(64,round(shot['resolution'][1]*self.preview_scale))
        for obj,spec in zip(self.lights,self.rig['lighting'][shot['lighting']]):
            obj.animation_data_clear();obj.matrix_world=Matrix(spec['matrix_world']);obj.hide_render=False
            obj.data.energy=spec['energy'];obj.data.shape=spec['shape'];obj.data.size=spec['size']
            if spec['shape']=='RECTANGLE':obj.data.size_y=spec['size_y']
        s.view_layers[0].material_override=self.gray if shot.get('material_override') else None
        if max(abs(c.matrix_world[i][j]-shot['camera_to_world'][i][j]) for i in range(4) for j in range(4))>1e-5:raise AssertionError('Frozen camera transform changed')
        for obj,spec in zip(self.lights,self.rig['lighting'][shot['lighting']]):
            if max(abs(obj.matrix_world[i][j]-spec['matrix_world'][i][j]) for i in range(4) for j in range(4))>1e-5:raise AssertionError('Frozen light transform changed')

    def remove(self,objects):
        for obj in objects:
            mesh=obj.data;bpy.data.objects.remove(obj,do_unlink=True)
            if mesh.users==0:bpy.data.meshes.remove(mesh)

    def render(self,shot):
        context,temp=self.context(shot)
        for obj in self.scene.objects:
            if obj.type in GEOMETRY:obj.hide_render=obj not in context
        self.set_rig(shot)
        saved=[];edit_role=shot['fixture'] if shot['operation']=='module_replace' else shot.get('role')
        if shot['operation'] in {'replace','module_replace','mask'}:
            names={o.name for o in self.roles.get(edit_role,[])}
            for obj in context:
                if shot['operation']=='mask' or obj.get('source_object') in names:
                    saved.append((obj,list(obj.data.materials)));obj.data.materials.clear();obj.data.materials.append(self.mask if shot['operation']=='mask' else self.gray)
        path=self.out/'images'/(shot['id']+'.png');path.parent.mkdir(parents=True,exist_ok=True)
        try:
            self.scene.render.filepath=str(path)
            bpy.ops.render.render(scene=self.scene.name,write_still=True)
            result=bpy.data.images.load(str(path),check_existing=False);pixels=result.pixels
            # The source scene can contain cameras, lamps, animation markers,
            # huge planes and compositor nodes. None are linked into this scene.
            import numpy as np
            rgba=np.empty(len(pixels),dtype=np.float32);pixels.foreach_get(rgba);rgba=rgba.reshape((-1,4))
            alpha=rgba[:,3];covered=alpha>.05
            coverage=float(covered.mean())
            width=self.scene.render.resolution_x;height=self.scene.render.resolution_y
            where=np.flatnonzero(covered);box=None
            if len(where):
                xs=where%width;ys=where//width;box=[int(xs.min()),int(ys.min()),int(xs.max()+1),int(ys.max()+1)]
            bpy.data.images.remove(result)
            # Keep original RGBA bytes. The trusted PNG packet assembler
            # composites a common background when creating review sheets.
            row=dict(id=shot['id'],group=shot['id'].split('/')[0],file=path.relative_to(self.out).as_posix(),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),frame=shot['frame'],
              camera_to_world=[list(r) for r in self.camera.matrix_world],camera_location=list(self.camera.location),target=shot['target'],projection=self.camera.data.type,
              ortho_scale=shot['ortho_scale'],clip_start=shot['clip_start'],clip_end=shot['clip_end'],lens_mm=shot['lens_mm'],resolution=[width,height],
              lighting=shot['lighting'],material_override=shot['material_override'],render_rig_version=VERSION,render_rig_sha256=self.rig_hash,
              foreground_fraction=coverage,foreground_bbox=box,visibility_diagnostic_only=True,source_geometry_count=len(context),
              actual_lights=[{'matrix_world':[list(r) for r in ob.matrix_world],'energy':ob.data.energy,'size':ob.data.size,'shape':ob.data.shape} for ob in self.lights])
            self.images.append(row)
            write(self.out/'EVIDENCE_IMAGES.json',{'images':self.images})
            write(self.out/'RIG.json',{'version':VERSION,'private':True,'render_rig_sha256':self.rig_hash,'cameras':self.images,'lighting':self.rig['lighting'],
              'framing_depends_on_submission':False,'validation_preview':self.preview_scale!=1,'old_evidence_reused':False})
            print('FIXED_RENDER',self.contract['id'],shot['id'],round(coverage,5),flush=True)
        finally:
            for obj,mats in saved:obj.data.materials.clear();[obj.data.materials.append(m) for m in mats]
            self.remove(temp)

    def run(self):
        shots=[s for s in self.rig['shots'] if not self.limit or s['id'] in self.limit]
        if self.limit and {s['id'] for s in shots}!=self.limit:raise ValueError('Unknown frozen validation view ID')
        for shot in shots:
            try:self.render(shot)
            except Exception as exc:
                self.errors.append({'view_id':shot['id'],'error_type':type(exc).__name__,'error':str(exc)})
                write(self.out/'RENDER_FAILURES.json',{'errors':self.errors})
                raise
        # Evidence is labelled as preview and cannot be consumed by formal prep.
        write(self.out/'ROLE_EDIT_REPLAY.json',{'policy':'fixed-world-cameras-native-material-replacement-v39','operations':self.native_edit_operations,'render_operations':self.operations,'submission_saved':False})
        write(self.out/'DONE.json',{'status':'validation_preview' if self.limit or self.preview_scale!=1 else 'pilot_rendered','images':len(self.images),
          'version':VERSION,'render_rig_sha256':self.rig_hash,'old_images_or_reviews_reused':False,'scripts_executed':False})

def render_fixed(scene,source,contract,manifest,visible,roles,inspection,out,args):
    renderer=FrozenRenderer(scene,source,contract,manifest,visible,roles,inspection,out,args)
    renderer.run()
