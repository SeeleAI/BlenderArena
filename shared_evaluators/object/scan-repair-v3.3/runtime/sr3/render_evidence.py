"""Evaluator-owned three-pair evidence renderer. Run in pinned Blender image."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import sys
import bpy
import numpy as np
from mathutils import Vector


def sha(p):
    with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def render(vertices,faces,frames,dest,resolution):
    dest.mkdir(parents=True,exist_ok=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene=bpy.context.scene
    mesh=bpy.data.meshes.new('EvaluatedGeometry')
    mesh.vertices.add(len(vertices));mesh.vertices.foreach_set('co',np.ascontiguousarray(vertices,dtype=np.float32).ravel())
    mesh.loops.add(len(faces)*3);mesh.loops.foreach_set('vertex_index',np.ascontiguousarray(faces,dtype=np.int32).ravel())
    mesh.polygons.add(len(faces));mesh.polygons.foreach_set('loop_start',np.arange(len(faces),dtype=np.int32)*3)
    mesh.polygons.foreach_set('loop_total',np.full(len(faces),3,dtype=np.int32));mesh.update()
    obj=bpy.data.objects.new('Asset',mesh);scene.collection.objects.link(obj)
    scene.render.engine='BLENDER_WORKBENCH';scene.render.resolution_x=scene.render.resolution_y=resolution
    scene.render.resolution_percentage=100;scene.render.image_settings.file_format='PNG';scene.render.film_transparent=False
    scene.display.render_aa='FXAA';sh=scene.display.shading
    sh.light='STUDIO';sh.studiolight_rotate_z=.4;sh.color_type='SINGLE';sh.single_color=(.66,.70,.75)
    sh.background_type='WORLD';sh.show_shadows=True;sh.show_cavity=False
    scene.world=bpy.data.worlds.new('NeutralWorld');scene.world.color=(.12,.12,.12);scene.view_settings.view_transform='Standard'
    data=bpy.data.cameras.new('EvidenceCamera');data.type='ORTHO';data.clip_start=.001;data.clip_end=100
    camera=bpy.data.objects.new('EvidenceCamera',data);scene.collection.objects.link(camera);scene.camera=camera
    for frame in frames:
        camera.location=frame['location'];target=Vector(frame['target'])
        camera.rotation_euler=(target-camera.location).to_track_quat('-Z','Y').to_euler();data.ortho_scale=frame['ortho_scale']
        scene.render.filepath=str(dest/(frame['view_id']+'.png'));bpy.ops.render.render(write_still=True)
        print('RENDERED',str(dest/(frame['view_id']+'.png')),flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--batch',type=Path,required=True);p.add_argument('--reference-only',action='store_true');args=p.parse_args(sys.argv[sys.argv.index('--')+1:])
    batch=args.batch;jobs=json.loads((batch/'render_jobs.json').read_text());profile=json.loads((batch/'task_profile.json').read_text())
    with np.load(jobs['reference_container']) as ref:gv=ref['gt_vertices'];gf=ref['gt_faces']
    center=(gv.max(0)+gv.min(0))/2;scale=float(max(gv.max(0)-gv.min(0)))
    frames=profile['frames'];reference=batch/'evidence/reference'
    if args.reference_only or not all((reference/(f['view_id']+'.png')).is_file() for f in frames):
        render((gv-center)/scale,gf,frames,reference,profile['resolution'])
    if args.reference_only:return
    for job in jobs['items']:
        with np.load(job['cache_container']) as payload:v=payload['vertices'];f=payload['faces']
        dest=batch/'evidence'/job['artifact']/'candidate';render((v-center)/scale,f,frames,dest,profile['resolution'])
        images={}
        for frame in frames:
            key=frame['view_id']
            images['reference/'+key+'.png']=sha(reference/(key+'.png'))
            images['candidate/'+key+'.png']=sha(dest/(key+'.png'))
        manifest={'version':'scan-repair-v3-evidence-1','generator':'scan_repair_v3.render_evidence','source_sha256':job['source_sha256'],
                  'candidate_cache_sha256':job['cache_sha256'],'reference_sha256':jobs['reference_sha256'],'profile_sha256':sha(batch/'task_profile.json'),
                  'renderer_sha256':sha(Path(__file__)),'blender_version':bpy.app.version_string,'reference_center':center.tolist(),'reference_scale':scale,
                  'frames':frames,'resolution':[profile['resolution']]*2,'geometry':'evaluated_world_triangles_flat_neutral_shading','images':images}
        (dest.parent/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')


if __name__=='__main__':main()
