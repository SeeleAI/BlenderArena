"""Evaluated geometry in metres. No submitted code or claimed measurements used."""
from __future__ import annotations
from dataclasses import dataclass
from functools import cached_property
import hashlib
import math
import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree
import bpy
from mathutils import Vector, Matrix
from mathutils.bvhtree import BVHTree
from mathutils.geometry import closest_point_on_tri, intersect_ray_tri

SEEDS = (20261113, 20261114)
GEOMETRY = {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}

class Unresolved(RuntimeError):
    pass


def scale():
    s = bpy.context.scene.unit_settings
    return s.scale_length if s.system != 'NONE' else 1.0


def resolve(binding, geometry_only=True):
    if isinstance(binding, str): binding = {'objects': [binding]}
    if not isinstance(binding, dict): return []
    found = {}
    def add(o):
        found[o.name] = o
        if o.type == 'EMPTY' and o.instance_type != 'COLLECTION':
            for child in o.children_recursive: found[child.name] = child
    for name in binding.get('objects', []):
        o = bpy.data.objects.get(name)
        if o: add(o)
    for name in binding.get('collections', []):
        c = bpy.data.collections.get(name)
        if c:
            for o in c.all_objects: add(o)
    return [o for _, o in sorted(found.items()) if not geometry_only or
            o.type in GEOMETRY or (o.instance_type == 'COLLECTION' and o.instance_collection)]


def lod_binding(manifest, level, variant=None):
    key = lambda x: ''.join(c for c in x.lower() if c.isalnum()).removeprefix('variant')
    wanted = key((variant or '') + level)
    rows = [v for k, v in manifest.get('lods', {}).items() if key(k) == wanted]
    if len(rows) > 1: raise Unresolved('Ambiguous LOD bindings')
    if rows:
        return rows[0]
    if variant is not None:
        # A public manifest may declare the LOD and variant independently.
        # Intersect their actual native geometry, rather than requiring a
        # combined A_LOD0 locator or guessing an object name.
        levels = [v for k, v in manifest.get('lods', {}).items() if key(k) == key(level)]
        variants = [v for k, v in manifest.get('roles', {}).items() if key(k) == key(variant)]
        if len(levels) > 1 or len(variants) > 1:
            raise Unresolved('Ambiguous independent LOD/variant bindings')
        if levels and variants:
            variant_names = {o.name for o in resolve(variants[0])}
            selected = sorted(o.name for o in resolve(levels[0]) if o.name in variant_names)
            if selected:
                return {'objects': selected}
    return {}


def set_frame(frame):
    bpy.context.scene.frame_set(int(frame), subframe=float(frame) % 1)
    bpy.context.view_layer.update()


@dataclass
class Mesh:
    v: np.ndarray
    f: np.ndarray
    uv: np.ndarray
    mi: np.ndarray
    materials: list
    objects: list
    ranges: list

    @cached_property
    def tri(self): return self.v[self.f]
    @cached_property
    def bounds(self): return np.array([self.v.min(axis=0), self.v.max(axis=0)])
    @cached_property
    def center(self): return self.bounds.mean(axis=0)
    @cached_property
    def dimensions(self): return np.ptp(self.v, axis=0)
    @cached_property
    def normals(self):
        t = self.tri
        n = np.cross(t[:, 1]-t[:, 0], t[:, 2]-t[:, 0])
        return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-30)
    @cached_property
    def areas(self):
        t = self.tri
        return np.linalg.norm(np.cross(t[:, 1]-t[:, 0], t[:, 2]-t[:, 0]), axis=1)*.5
    def tree(self, epsilon=0):
        if not hasattr(self, '_trees'): self._trees = {}
        if epsilon not in self._trees:
            self._trees[epsilon] = BVHTree.FromPolygons(self.v.tolist(), self.f.tolist(), all_triangles=True, epsilon=epsilon)
        return self._trees[epsilon]
    def transformed(self, matrix):
        mat = np.array(matrix, dtype=float)
        v = (np.c_[self.v, np.ones(len(self.v))] @ mat.T)[:, :3]
        return Mesh(v, self.f, self.uv, self.mi, self.materials, self.objects, self.ranges)
    def subset(self, indices):
        indices = np.asarray(indices)
        if not len(indices): return None
        used,inverse=np.unique(self.f[indices],return_inverse=True)
        return Mesh(self.v[used], inverse.reshape(-1,3), self.uv[indices], self.mi[indices], self.materials, self.objects, [])


def evaluated_entries(objects):
    """Includes evaluated GN/collection instances, once per actual instance path."""
    objects = list({o.name: o for o in objects}.values())
    selected = {o.name for o in objects}
    deps = bpy.context.evaluated_depsgraph_get()
    entries = []
    for instance in deps.object_instances:
        obj = instance.object.original
        parent = instance.parent.original if instance.parent else None
        if instance.is_instance:
            if parent is None or parent.name not in selected: continue
        elif obj.name not in selected or obj.type not in GEOMETRY:
            continue
        if instance.object.type in GEOMETRY:
            entries.append((instance.object, instance.matrix_world.copy()))
    # An explicitly isolated source may be excluded from this view layer. Do not
    # silently return an empty measurement or count collection instances twice.
    counted = {e[0].original.name for e in entries}
    for o in objects:
        if o.type in GEOMETRY and o.name not in counted:
            entries.append((o.evaluated_get(deps), o.evaluated_get(deps).matrix_world.copy()))
    return deps, entries


def mesh(objects, local_matrix=None):
    deps, entries = evaluated_entries(objects)
    vs, fs, uvs, mis, mats, names, ranges = [], [], [], [], [], [], []
    nv = nf = 0
    for obj, matrix in entries:
        m = obj.to_mesh(preserve_all_data_layers=True, depsgraph=deps)
        try:
            if not m: continue
            m.calc_loop_triangles()
            v = np.empty((len(m.vertices), 3), dtype=np.float64)
            m.vertices.foreach_get('co', v.ravel())
            matrix = np.array(matrix, dtype=float)
            if local_matrix is not None: matrix = np.array(local_matrix, dtype=float) @ matrix
            v = ((np.c_[v, np.ones(len(v))] @ matrix.T)[:, :3])*scale()
            f = np.empty((len(m.loop_triangles), 3), dtype=np.int32)
            m.loop_triangles.foreach_get('vertices', f.ravel())
            uv = np.zeros((len(f), 3, 2))
            if m.uv_layers.active:
                loops = np.empty((len(f), 3), dtype=np.int32)
                m.loop_triangles.foreach_get('loops', loops.ravel())
                data = np.empty((len(m.loops), 2), dtype=float)
                m.uv_layers.active.data.foreach_get('uv', data.ravel())
                uv = data[loops]
            mi = np.empty(len(f), dtype=np.int32)
            m.loop_triangles.foreach_get('material_index', mi)
            local_mats = list(m.materials) or [None]
            mi = np.minimum(mi, len(local_mats)-1) + len(mats)
            ranges.append({'object': obj.original.name, 'vertices': [nv, nv+len(v)], 'faces': [nf, nf+len(f)]})
            mats.extend(local_mats); names.append(obj.original.name)
            vs.append(v); fs.append(f+nv); uvs.append(uv); mis.append(mi)
            nv += len(v); nf += len(f)
        finally: obj.to_mesh_clear()
    if not fs or not sum(len(x) for x in fs): return None
    return Mesh(np.concatenate(vs), np.concatenate(fs), np.concatenate(uvs), np.concatenate(mis), mats, names, ranges)

def merge(meshes):
    meshes=[m for m in meshes if m is not None]
    if not meshes:return None
    vs=[];fs=[];uv=[];mi=[];mats=[];names=[];ranges=[];vo=fo=mo=0
    for m in meshes:
        vs.append(m.v);fs.append(m.f+vo);uv.append(m.uv);mi.append(m.mi+mo);mats.extend(m.materials);names.extend(m.objects)
        ranges.extend(m.ranges);vo+=len(m.v);fo+=len(m.f);mo+=len(m.materials)
    return Mesh(np.concatenate(vs),np.concatenate(fs),np.concatenate(uv),np.concatenate(mi),mats,names,ranges)


def components(m):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    edges = np.concatenate([m.f[:, [0, 1]], m.f[:, [1, 2]], m.f[:, [2, 0]]])
    g = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(len(m.v), len(m.v)))
    _, labels = connected_components(g, directed=False)
    out = []
    flabels = labels[m.f[:, 0]]
    for label in np.unique(flabels):
        out.append(np.flatnonzero(flabels == label))
    return out


def boundary_edges(m):
    e = np.sort(np.concatenate([m.f[:, [0, 1]], m.f[:, [1, 2]], m.f[:, [2, 0]]]), axis=1)
    e, count = np.unique(e, axis=0, return_counts=True)
    return e[count == 1]


def sample(m, seed, n=4096):
    """Area proportional sampling, with mandatory coverage of each component."""
    rng = np.random.default_rng(seed)
    areas = m.areas
    valid = areas > 1e-16
    if not valid.any(): raise Unresolved('No nondegenerate surface')
    labels = components(m)
    if len(labels) > n: raise Unresolved('More surface components than sampling budget')
    ids = []
    for group in labels:
        weights = areas[group]
        if weights.sum() > 1e-16: ids.append(int(rng.choice(group, p=weights/weights.sum())))
    ids.extend(rng.choice(len(areas), n-len(ids), p=areas/areas.sum()).tolist())
    ids = np.asarray(ids, dtype=int)
    uv = rng.random((n, 2)); flip = uv.sum(axis=1)>1; uv[flip] = 1-uv[flip]
    bary = np.c_[1-uv.sum(axis=1), uv]
    pts = np.einsum('ni,nij->nj', bary, m.tri[ids])
    return pts, m.normals[ids], ids, bary


def nearest(tree, points):
    return np.array([tree.find_nearest(Vector(p))[3] for p in points], dtype=float)


def thickness(m, low, high, boundary_margin=0, normal_axis=None, n=4096):
    if m is None: return {'score': 0., 'reason': 'required shell/plate missing', 'runs': []}
    tree = m.tree(); edge = boundary_edges(m)
    edge_tree = None
    if len(edge):
        a, b = m.v[edge[:, 0]], m.v[edge[:, 1]]
        # Exact point-segment distances for the nearest candidate segments below.
        edge_tree = cKDTree((a+b)/2)
    runs = []
    for seed in SEEDS:
        pts, normals, face_ids, bary = sample(m, seed, n)
        retained = np.ones(n, dtype=bool)
        if normal_axis is not None: retained &= np.abs(normals[:, normal_axis])>.90
        if boundary_margin and edge_tree is not None:
            radius = float(np.linalg.norm(b-a, axis=1).max()/2+boundary_margin)
            for i, p in enumerate(pts):
                candidates = edge_tree.query_ball_point(p, radius)
                if candidates:
                    aa, bb = a[candidates], b[candidates]; ab = bb-aa
                    u = np.clip(np.einsum('ij,ij->i', p-aa, ab)/np.maximum(np.einsum('ij,ij->i',ab,ab),1e-30), 0, 1)
                    if np.linalg.norm(p-(aa+u[:, None]*ab), axis=1).min()<boundary_margin: retained[i]=False
        hits = []; records = []
        for i in np.flatnonzero(retained):
            p, normal = Vector(pts[i]), Vector(normals[i])
            candidates = []
            for sign in (-1, 1):
                direction = normal*sign; eps = min(low*.01, 1e-5)
                hit = tree.ray_cast(p+direction*eps, direction, max(high*4, .05))
                if hit[0] is not None and hit[2] != int(face_ids[i]) and abs(hit[1].dot(normal))>.5:
                    candidates.append(float(hit[3])+eps)
            value = min(candidates) if candidates else None
            if value is not None: hits.append(value)
            records.append([int(face_ids[i]), *[float(x) for x in bary[i]], value])
        attempted = int(retained.sum())
        # No samples left after the public boundary exclusion is not a valid pass.
        if attempted < 32: raise Unresolved('Insufficient shell area after boundary exclusion')
        coverage = len(hits)/attempted
        fraction = sum(low-1e-7<=x<=high+1e-7 for x in hits)/len(hits) if hits else 0.
        coverage_target = .95 if boundary_margin == .005 else .98
        runs.append({'seed': seed, 'attempted': attempted, 'excluded': n-attempted,
                     'coverage': coverage, 'in_range_fraction': fraction,
                     'quantiles_m': np.quantile(hits, [0,.05,.5,.95,1]).tolist() if hits else [],
                     'samples_face_barycentric_thickness': records,
                     'score': min(np.clip((coverage-.8)/(coverage_target-.8),0,1),fraction)})
    return {'score': float(min(r['score'] for r in runs)), 'interval_m': [low,high],
            'boundary_margin_m':boundary_margin, 'runs':runs}


def triangle_distance(a, b):
    """Exact triangle distance, including edge-face crossing and coplanar overlap."""
    a, b = [Vector(p) for p in a], [Vector(p) for p in b]
    best = min([(p-closest_point_on_tri(p,*b)).length for p in a]+
               [(p-closest_point_on_tri(p,*a)).length for p in b])
    for first, second in ((a,b),(b,a)):
        for i in range(3):
            p,q = first[i],first[(i+1)%3]; d=q-p
            if d.length>1e-14:
                hit=intersect_ray_tri(*second,d.normalized(),p,True)
                if hit is not None and (hit-p).length<=d.length+1e-10:return 0.
    for i in range(3):
        for j in range(3):
            p,q=a[i],b[j];u=a[(i+1)%3]-p;v=b[(j+1)%3]-q;w=p-q
            aa,bb,cc,dd,ee=u.dot(u),u.dot(v),v.dot(v),u.dot(w),v.dot(w)
            if aa<1e-30 or cc<1e-30:continue
            den=aa*cc-bb*bb
            s=np.clip((bb*ee-cc*dd)/den,0,1) if den>1e-30 else 0.
            t=np.clip((bb*s+ee)/cc,0,1);s=np.clip((bb*t-dd)/aa,0,1)
            best=min(best,(w+s*u-t*v).length)
    return float(best)


def contact(a, b, threshold, max_pairs=200000):
    """Threshold-exact face distance; no vertex-only false failure."""
    if a is None or b is None:return {'within':False,'missing':True,'threshold_m':threshold}
    pairs=a.tree(threshold/2).overlap(b.tree(threshold/2))
    if len(pairs)>max_pairs:
        # A sampled witness proves contact; it cannot prove separation.
        for seed in SEEDS:
            pts,_,_,_=sample(a,seed,min(4096,len(a.f)+32))
            d=nearest(b.tree(),pts)
            if d.min()<=threshold:return {'within':True,'witness_distance_m':float(d.min()),'threshold_m':threshold}
        raise Unresolved('Contact broad phase exceeds exact pair cap')
    d=math.inf; witness=None
    for i,j in pairs:
        value=triangle_distance(a.tri[i],b.tri[j])
        if value<d:d=value;witness=[int(i),int(j)]
        if value<=threshold:
            return {'within':True,'witness_distance_m':value,'face_pair':witness,'threshold_m':threshold}
    return {'within':False,'minimum_candidate_distance_m':None if not math.isfinite(d) else d,
            'candidate_face_pairs':len(pairs),'threshold_m':threshold}


def distance_score(a,b,good,bad):
    if contact(a,b,good)['within']:return 1., {'within_good_threshold':True}
    if not contact(a,b,bad)['within']:return 0., {'beyond_bad_threshold':True}
    # Refine the threshold with exact triangle tests, preserving distance bounds.
    lo,hi=good,bad
    for _ in range(12):
        mid=(lo+hi)/2
        if contact(a,b,mid)['within']:hi=mid
        else:lo=mid
    return float(np.clip((bad-hi)/(bad-good),0,1)), {'distance_bracket_m':[lo,hi]}

def triangle_mesh_box_intersects(m, lo, hi):
    """Exact triangle/AABB SAT test for a swept verifier box."""
    if m is None:return False
    tri=m.tri
    candidates=np.all(tri.max(axis=1)>=lo,axis=1)&np.all(tri.min(axis=1)<=hi,axis=1)
    tri=tri[candidates]
    if not len(tri):return False
    center=(lo+hi)*.5;half=(hi-lo)*.5;v=tri-center
    edges=np.stack([v[:,1]-v[:,0],v[:,2]-v[:,1],v[:,0]-v[:,2]],axis=1)
    axes=[np.eye(3)[i][None,:] for i in range(3)]
    axes.append(np.cross(edges[:,0],edges[:,1]))
    basis=np.eye(3)
    axes.extend(np.cross(edges[:,i],basis[j]) for i in range(3) for j in range(3))
    remaining=np.ones(len(v),dtype=bool)
    for axis in axes:
        axis=np.asarray(axis)
        if axis.ndim==1:axis=np.broadcast_to(axis,(len(v),3))
        norm=np.linalg.norm(axis,axis=1);valid=norm>1e-14
        if not valid.any():continue
        projection=np.einsum('fvc,fc->fv',v[valid],axis[valid]);radius=half@np.abs(axis[valid]).T
        separated=(projection.min(axis=1)>radius)|(projection.max(axis=1)<-radius)
        remaining[np.flatnonzero(valid)[separated]]=False
        if not remaining.any():return False
    return bool(remaining.any())

def rigid_fit(a,b):
    if a is None or b is None or len(a.v)!=len(b.v):return None
    ca,cb=a.v.mean(axis=0),b.v.mean(axis=0);x,y=a.v-ca,b.v-cb
    u,_,vt=np.linalg.svd(x.T@y);r=vt.T@u.T
    if np.linalg.det(r)<0:vt[-1]*=-1;r=vt.T@u.T
    return r,cb-ca

def matrix_rotation_score(a,b,axis,angle_degrees,tolerance_degrees):
    fit=rigid_fit(a,b)
    if fit is None:return None
    measured,_=fit;axis=np.asarray(axis,dtype=float);axis/=np.linalg.norm(axis);theta=math.radians(angle_degrees)
    x,y,z=axis;c=math.cos(theta);s=math.sin(theta);C=1-c
    expected=np.array([[x*x*C+c,x*y*C-z*s,x*z*C+y*s],
                       [y*x*C+z*s,y*y*C+c,y*z*C-x*s],
                       [z*x*C-y*s,z*y*C+x*s,z*z*C+c]])
    # Kabsch returns the column-vector rotation mapping source points to target
    # points; compare it directly with the public expected column rotation.
    delta=measured@expected.T
    cosine=np.clip((np.trace(delta)-1)/2,-1,1);err=math.degrees(math.acos(cosine))
    # Public endpoint tolerances award full credit up to `tolerance_degrees`
    # and zero at five degrees; tiny floating-point errors must not lose points.
    return err, float(np.clip((5.-err)/(5.-tolerance_degrees),0,1))


def ray_hits(tree, origin, direction, distance, cap=4096):
    origin=Vector(origin);direction=Vector(direction).normalized();travel=0.;out=[]
    for _ in range(cap):
        hit=tree.ray_cast(origin,direction,distance-travel)
        if hit[0] is None:return out
        travel+=float(hit[3]);out.append((travel, int(hit[2]),list(hit[0])))
        eps=1e-6;origin=hit[0]+direction*eps;travel+=eps
        if travel>=distance:return out
    raise Unresolved('Ray intersection cap reached')


def inside(tree, point, directions=((.873,.371,.291),(.217,.913,.345))):
    answers=[]
    for d in directions:
        answers.append(len(ray_hits(tree,point,d,1000))%2==1)
    if answers[0]!=answers[1]:return None
    return answers[0]


def closed(m):
    e=np.sort(np.concatenate([m.f[:,[0,1]],m.f[:,[1,2]],m.f[:,[2,0]]]),axis=1)
    _,counts=np.unique(e,axis=0,return_counts=True)
    return bool(len(counts) and np.all(counts==2))


def collision(a,b,tolerance,exempt=None,n=512):
    """Exact surface crossings plus containment/depth samples on closed components.

    For open surfaces reports crossing span, never invents a signed volume.
    """
    if a is None or b is None:return {'valid':True,'missing_pair':True}
    aa,bb=a.bounds,b.bounds
    if np.any(aa[0]>bb[1]+tolerance) or np.any(bb[0]>aa[1]+tolerance):return {'valid':True,'broad_phase_separate':True}
    ta,tb=a.tree(),b.tree();pairs=ta.overlap(tb)
    if len(pairs)>150000:raise Unresolved('Collision exact pair cap reached')
    closed_a,closed_b=closed(a),closed(b)
    bad=[]
    for i,j in pairs:
        atri,btri=a.tri[i],b.tri[j]
        points=[]
        for one,two in ((atri,btri),(btri,atri)):
            vv=[Vector(x) for x in two]
            for k in range(3):
                p=Vector(one[k]);d=Vector(one[(k+1)%3])-p
                if d.length<1e-12:continue
                h=intersect_ray_tri(*vv,d.normalized(),p,True)
                if h is not None and (h-p).length<=d.length+1e-8:points.append(np.array(h))
        if len(points)<2:continue
        span=max(np.linalg.norm(x-y) for x in points for y in points)
        if span<=tolerance:continue
        location=np.mean(points,axis=0)
        if exempt is not None and exempt(location):continue
        # Surface-crossing span alone is only a defect for an open thin sheet.
        if not closed_a or not closed_b:bad.append({'face_pair':[int(i),int(j)],'position_m':location.tolist(),'crossing_span_m':float(span)})
        if len(bad)>=16:break
    depth_max=0.;depth_at=None;ambiguous=0
    for one,other,tree,other_closed in ((a,b,tb,closed_b),(b,a,ta,closed_a)):
        if not other_closed:continue
        pts,_,_,_=sample(one,SEEDS[0],min(n,max(32,len(one.f))))
        # Include exact crossing centroids and all vertices near the other bounds,
        # catching a small nested solid even if the large shell samples miss it.
        pts=np.concatenate([pts,one.v[::max(1,len(one.v)//4096)]])
        ob=other.bounds
        pts=pts[np.all((pts>=ob[0])&(pts<=ob[1]),axis=1)]
        for p in pts:
            if exempt is not None and exempt(p):continue
            near=tree.find_nearest(Vector(p));d=near[3]
            if d is None or d<=tolerance:continue
            status=inside(tree,p)
            if status is None:ambiguous+=1;continue
            if status and d>depth_max:depth_max=float(d);depth_at=p.tolist()
    return {'valid':not bad and depth_max<=tolerance,'crossings':bad,'maximum_sampled_depth_m':depth_max,
            'depth_witness_m':depth_at,'ambiguous_inside_samples':ambiguous,'tolerance_m':tolerance,
            'surface_pair_candidates':len(pairs),'depth_sample_seed':SEEDS[0]}

def self_intersections(m,tolerance,max_pairs=200000):
    if m is None:return {'valid':False,'reason':'mesh missing'}
    pairs=m.tree().overlap(m.tree());bad=[];tested=0
    if len(pairs)>max_pairs:raise Unresolved('Self-intersection broad phase exceeds pair cap')
    for i,j in pairs:
        if i>=j:continue
        common=set(m.f[i].tolist())&set(m.f[j].tolist())
        if len(common)>=2:continue
        a,b=m.tri[i],m.tri[j]
        points=[]
        for one,two in ((a,b),(b,a)):
            vv=[Vector(x) for x in two]
            for k in range(3):
                p=Vector(one[k]);d=Vector(one[(k+1)%3])-p
                if d.length<1e-12:continue
                h=intersect_ray_tri(*vv,d.normalized(),p,True)
                if h is not None and (h-p).length<=d.length+1e-8:points.append(np.asarray(h))
        # A shared vertex is topological contact, not a self-crossing. Require a
        # nonzero intersection segment beyond that common vertex as well.
        if len(points)<2:continue
        span=max(np.linalg.norm(x-y) for x in points for y in points)
        if span<=tolerance:continue
        tested+=1
        bad.append({'face_pair':[int(i),int(j)],'shared_vertices':len(common),'intersection_span_m':float(span)})
        if len(bad)>=32:break
    return {'valid':not bad,'crossing_pairs':bad,'broad_phase_pairs':len(pairs),'tested_non_neighbours':tested,'tolerance_m':tolerance}


def adaptive_frames(evaluate, initial, max_samples=257, displacement=.001, degrees=2.):
    """Public time sampling; report nonconvergence without inventing a pass.

    evaluate(frame) returns geometry positions per moving role, not submitted
    transforms. Only positions are cached, keeping the memory bound predictable.
    """
    cache={}
    def get(frame):
        if frame not in cache: cache[frame]=evaluate(frame)
        return cache[frame]
    frames=sorted(set(map(float,initial)))
    for frame in frames:get(frame)
    while True:
        candidates=[]
        for left,right in zip(frames,frames[1:]):
            a,b=get(left),get(right);maximum=angle=0.
            if set(a)!=set(b):raise Unresolved('Moving role set changes during animation')
            for name in a:
                va,vb=a[name],b[name]
                if va.shape!=vb.shape:raise Unresolved('Changing evaluated topology has no safe vertex correspondence')
                maximum=max(maximum,float(np.linalg.norm(vb-va,axis=1).max(initial=0)))
                x,y=va-va.mean(axis=0),vb-vb.mean(axis=0)
                u,_,vt=np.linalg.svd(x.T@y);r=vt.T@u.T
                if np.linalg.det(r)<0:vt[-1]*=-1;r=vt.T@u.T
                angle=max(angle,math.degrees(math.acos(float(np.clip((np.trace(r)-1)/2,-1,1)))))
            if maximum>displacement+1e-9 or angle>degrees+1e-7:
                candidates.append((max(maximum/displacement,angle/degrees),left,right,maximum,angle))
        if not candidates:
            return frames,{'converged':True,'sample_count':len(frames),'maximum_step_m':displacement,'maximum_step_degrees':degrees,'cap':max_samples}
        required=1+sum(max(1,int(math.ceil(max(x[3]/displacement,x[4]/degrees)-1e-7))) for x in candidates)
        if required>max_samples:
            return frames,{'converged':False,'sample_count':len(frames),'cap':max_samples,
                'required_sample_count_lower_bound':required,'reason':'Observed travel already proves the public sample cap insufficient.'}
        available=max_samples-len(frames)
        if available<=0:
            return frames,{'converged':False,'sample_count':len(frames),'cap':max_samples,
                'maximum_unresolved_step_m':max(x[3] for x in candidates),'maximum_unresolved_angle_degrees':max(x[4] for x in candidates),
                'unconverged_intervals':[[x[1],x[2]] for x in candidates]}
        for _,left,right,_,_ in sorted(candidates,reverse=True)[:available]:
            frame=(left+right)/2;get(frame);frames.append(frame)
        frames.sort()


def section_aperture(m, z, cell=.001, center=(0.,0.), shift=0.):
    """Largest centred axis-aligned clear rectangle at an actual horizontal cut.

    Triangle/plane intersections are rasterized as occupied cells. A connected
    empty component must surround the public packing centre and be enclosed by
    the bag's actual walls; a role's outer bounds are never an opening measure.
    """
    bb=m.bounds;lo=bb[0,:2]-2*cell;hi=bb[1,:2]+2*cell
    shape=np.ceil((hi-lo)/cell).astype(int)+1
    if np.prod(shape)>2_000_000:raise Unresolved('Aperture section exceeds cell cap')
    occupied=np.zeros(tuple(shape),bool);tri=m.tri
    ids=np.flatnonzero((tri[:,:,2].min(axis=1)<=z)&(tri[:,:,2].max(axis=1)>=z))
    for f in ids:
        points=[];t=tri[f]
        for i in range(3):
            a,b=t[i],t[(i+1)%3];da,db=a[2]-z,b[2]-z
            if abs(da)<1e-10:points.append(a[:2])
            if da*db<0:points.append(a[:2]+(b[:2]-a[:2])*(-da)/(db-da))
        if len(points)<2:continue
        a,b=np.asarray(points[0]),np.asarray(points[-1]);length=np.linalg.norm(b-a)
        p=a+np.linspace(0,1,max(2,int(math.ceil(length/cell*3))))[:,None]*(b-a)
        ij=np.floor((p-lo)/cell-shift).astype(int);ij=np.clip(ij,0,shape-1)
        occupied[ij[:,0],ij[:,1]]=True
    index=np.floor((np.asarray(center)-lo)/cell-shift).astype(int)
    if np.any(index<0) or np.any(index>=shape) or occupied[tuple(index)]:
        return {'width_m':0.,'depth_m':0.,'blocked_center':True,'z_m':z}
    labels,_=ndimage.label(~occupied);label=labels[tuple(index)];component=labels==label
    if component[0].any() or component[-1].any() or component[:,0].any() or component[:,-1].any():
        raise Unresolved('Mouth cross section is not enclosed at this height')
    # Compute the maximum-area rectangle centred on the packing centre. Each
    # row is clipped to its first real barrier; widening cannot cross a wall.
    cx,cy=index;best=(0,0,0)
    for half_y in range(min(cy,shape[1]-1-cy)+1):
        band=component[:,cy-half_y:cy+half_y+1].all(axis=1)
        if not band[cx]:break
        left=cx
        while left>0 and band[left-1]:left-=1
        right=cx
        while right+1<shape[0] and band[right+1]:right+=1
        half_x=min(cx-left,right-cx);width=(2*half_x+1)*cell;depth=(2*half_y+1)*cell
        if width*depth>best[0]:best=(width*depth,width,depth)
    return {'width_m':best[1],'depth_m':best[2],'z_m':z,'cell_m':cell,'shift_cells':shift,'occupied_cells':int(occupied.sum())}


def channel_section_width(m, axis, offset, height, center=0., cell=.005, half_width=1.5):
    """Clear corridor width across a real evaluated vertical section plane."""
    transverse=1-axis;count=int(math.floor(2*half_width/cell))+1
    lo=center-half_width;blocked=np.zeros(count,dtype=bool);tri=m.tri
    relevant=np.flatnonzero((tri[:,:,axis].min(axis=1)<=offset+1e-9)&(tri[:,:,axis].max(axis=1)>=offset-1e-9)&
                            (tri[:,:,2].min(axis=1)<=height+1e-9)&(tri[:,:,2].max(axis=1)>=height-1e-9))
    for face in relevant:
        t=tri[face];points=[]
        for i in range(3):
            a,b=t[i],t[(i+1)%3];da,db=a[axis]-offset,b[axis]-offset
            if abs(da)<1e-9:points.append((float(a[transverse]),float(a[2])))
            if da*db<0:
                p=a+(b-a)*(-da)/(db-da);points.append((float(p[transverse]),float(p[2])))
        points=list(dict.fromkeys(points))
        if len(points)<2:continue
        pa,pb=min(points),max(points)
        z0,z1=pa[1],pb[1]
        if abs(z0-z1)<1e-10:
            if abs(z0-height)>=cell*.6:continue
            low,high=sorted((pa[0],pb[0]))
        else:
            if height<min(z0,z1)-1e-9 or height>max(z0,z1)+1e-9:continue
            u=float(np.clip((height-z0)/(z1-z0),0,1));low=high=pa[0]+u*(pb[0]-pa[0])
        a=max(0,int(math.floor((low-lo)/cell)));b=min(count-1,int(math.ceil((high-lo)/cell)))
        if b>=a:blocked[a:b+1]=True
    clear=~blocked;middle=int(round((center-lo)/cell))
    if not clear[middle]:return 0.,{'blocked_center':True,'height_m':height,'axis':axis,'offset_m':offset}
    left=right=middle
    while left>0 and clear[left-1]:left-=1
    while right+1<count and clear[right+1]:right+=1
    return (right-left+1)*cell,{'blocked_center':False,'height_m':height,'axis':axis,'offset_m':offset,
        'clear_cells':right-left+1,'raster_cells':count,'cell_m':cell}


def raster(m,direction,pixel_height=180,res=256, reference=None,alpha=True,overdraw=False):
    """Orthographic per-triangle pixel-centre coverage, with UV alpha sampling."""
    d=np.asarray(direction,dtype=float);d/=np.linalg.norm(d)
    up=np.array([0.,0.,1.])
    if abs(d@up)>.99:up=np.array([0.,1.,0.])
    x=np.cross(d,up);x/=np.linalg.norm(x);y=np.cross(x,d)
    ref=reference or m
    center=ref.center
    extent=max(float(np.ptp(ref.v@y))*res/pixel_height,float(np.ptp(ref.v@x))*1.05,1e-5)
    pts=np.c_[(m.v-center)@x,(m.v-center)@y]*res/extent+res/2
    mask=np.zeros((res,res),bool);counts=np.zeros((res,res),np.uint16)
    cache={}
    for fi,f in enumerate(m.f):
        t=pts[f];lo=np.maximum(0,np.ceil(t.min(axis=0)-.5).astype(int));hi=np.minimum(res-1,np.floor(t.max(axis=0)-.5).astype(int))
        if (lo>hi).any():continue
        den=np.cross(t[1]-t[0],t[2]-t[0])
        if abs(den)<1e-12:continue
        xx,yy=np.meshgrid(np.arange(lo[0],hi[0]+1)+.5,np.arange(lo[1],hi[1]+1)+.5)
        b1=((xx-t[0,0])*(t[2,1]-t[0,1])-(yy-t[0,1])*(t[2,0]-t[0,0]))/den
        b2=((t[1,0]-t[0,0])*(yy-t[0,1])-(t[1,1]-t[0,1])*(xx-t[0,0]))/den
        valid=(b1>=-1e-10)&(b2>=-1e-10)&(b1+b2<=1+1e-10)
        region=np.s_[lo[1]:hi[1]+1,lo[0]:hi[0]+1]
        material=m.materials[int(m.mi[fi])]
        if alpha and material:
            cutoff=.5
            if material.use_nodes:
                principled=next((node for node in material.node_tree.nodes if node.type=='BSDF_PRINCIPLED'),None)
                if principled:
                    inp=principled.inputs['Alpha']
                    if not inp.is_linked:valid &= float(inp.default_value)>=cutoff
                    else:
                        node=inp.links[0].from_node
                        if node.type!='TEX_IMAGE' or node.image is None:raise Unresolved('Alpha graph requires render fallback')
                        im=node.image
                        if im.name not in cache:
                            data=np.empty(len(im.pixels),dtype=np.float32);im.pixels.foreach_get(data)
                            cache[im.name]=data.reshape(im.size[1],im.size[0],im.channels)
                        pixels=cache[im.name];uv=(1-b1-b2)[...,None]*m.uv[fi,0]+b1[...,None]*m.uv[fi,1]+b2[...,None]*m.uv[fi,2]
                        ix=(np.mod(uv[...,0],1)*im.size[0]).astype(int);iy=(np.mod(uv[...,1],1)*im.size[1]).astype(int)
                        channel=3 if inp.links[0].from_socket.name=='Alpha' and im.channels==4 else 0
                        valid &= pixels[iy,ix,channel]>=cutoff
        counts[region]+=valid
        mask[region]|=valid
    return mask,counts


def iou(a,b):
    union=(a|b).sum()
    return float((a&b).sum()/union) if union else 0.


def lod_test(a,b,height,views=6,out=None):
    if a is None or b is None:return {'score':0.,'missing_lod':True,'iou':[]}
    directions=[(1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1)] if views==6 else [(math.sin(i*2*math.pi/views),math.cos(i*2*math.pi/views),0) for i in range(views)]
    rows=[]
    from PIL import Image
    for n,d in enumerate(directions):
        res=max(256,height+32)
        am,_=raster(a,d,height,res,reference=a);bm,_=raster(b,d,height,res,reference=a)
        rows.append(iou(am,bm))
        if out:
            out.mkdir(parents=True,exist_ok=True)
            for name,value in [('lod0',am),('lod1',bm)]:Image.fromarray((value*255).astype('uint8')).save(out/f'{n:02d}_{name}.png')
    return {'iou':rows,'minimum_iou':min(rows),'pixel_height':height,'views':views}

def projected_openings(vent_mesh, shell_mesh, axis=1, cell=.001, shifts=(0,.5)):
    """Probe shell transmission inside each authored vent component's footprint."""
    if vent_mesh is None or shell_mesh is None:raise Unresolved('Vent or surrounding shell geometry missing')
    axes=[i for i in range(3) if i!=axis];rows=[];tree=shell_mesh.tree()
    groups=components(vent_mesh)
    for shift in shifts:
      per_group=[]
      for faces in groups:
        vertices=np.unique(vent_mesh.f[faces]);v=vent_mesh.v[vertices]
        lo,hi=v.min(axis=0),v.max(axis=0)
        nx=max(1,int(math.ceil((hi[axes[0]]-lo[axes[0]])/cell)));nz=max(1,int(math.ceil((hi[axes[1]]-lo[axes[1]])/cell)))
        if nx*nz>2_000_000:raise Unresolved('Vent raster exceeds public cell cap')
        open_count=0;total=0
        for i in range(nx):
          for j in range(nz):
            p=np.zeros(3);p[axes[0]]=lo[axes[0]]+(i+.5+shift)*cell;p[axes[1]]=lo[axes[1]]+(j+.5+shift)*cell
            p[axis]=shell_mesh.bounds[0,axis]-.002
            hit=tree.ray_cast(Vector(p),Vector(np.eye(3)[axis]),float(shell_mesh.bounds[1,axis]-shell_mesh.bounds[0,axis]+.004))
            total+=1;open_count+=hit[0] is None
        per_group.append({'open_fraction':open_count/total if total else 0.,'cells':total,'footprint_m':[(hi[axes[0]]-lo[axes[0]]),(hi[axes[1]]-lo[axes[1]])]})
      rows.append({'offset_cells':shift,'components':per_group,'open_fraction':min((x['open_fraction'] for x in per_group),default=0.)})
    return rows

def negative_space(m, glass_bounds, cell=.0005, minimum_area=.0002):
    """Two-offset front-to-back clear-area components enclosed by submitted trim."""
    if m is None:raise Unresolved('Decorative frame geometry is missing')
    bb=m.bounds;nx=int(math.ceil((bb[1,0]-bb[0,0])/cell));nz=int(math.ceil((bb[1,2]-bb[0,2])/cell))
    if nx*nz>5_000_000:raise Unresolved('Negative-space raster exceeds the public cell cap')
    tree=m.tree();runs=[];minimum_count=int(math.ceil(minimum_area/(cell*cell)))
    for shift in (0.,.5):
      blocked=np.zeros((nx,nz),dtype=bool)
      for i in range(nx):
        x=bb[0,0]+(i+.5+shift)*cell
        for j in range(nz):
          z=bb[0,2]+(j+.5+shift)*cell
          hit=tree.ray_cast(Vector((x,bb[0,1]-.002,z)),Vector((0,1,0)),float(bb[1,1]-bb[0,1]+.004))
          blocked[i,j]=hit[0] is not None
      labels,n=ndimage.label(~blocked,structure=np.array([[0,1,0],[1,1,1],[0,1,0]]))
      qualifying=[]
      border=set(labels[0,:])|set(labels[-1,:])|set(labels[:,0])|set(labels[:,-1])
      for label in range(1,n+1):
        count=int(np.count_nonzero(labels==label))
        if count<minimum_count or label in border:continue
        xy=np.argwhere(labels==label).mean(axis=0)
        cx=bb[0,0]+(xy[0]+.5+shift)*cell;cz=bb[0,2]+(xy[1]+.5+shift)*cell
        within=(glass_bounds[0,0]-cell<=cx<=glass_bounds[1,0]+cell and glass_bounds[0,2]-cell<=cz<=glass_bounds[1,2]+cell)
        if not within:qualifying.append({'area_m2':count*cell*cell,'centroid_m':[float(cx),float(cz)],'cells':count})
      runs.append({'offset_m':shift*cell,'hole_count':len(qualifying),'components':qualifying,'cell_m':cell,'minimum_area_m2':minimum_area})
    count=min(x['hole_count'] for x in runs)
    return {'through_hole_count_both_grids':count,'runs':runs}


def grid_solid(m, cell=.0005, max_cells=40_000_000, shift=0):
    """Parity voxelization by ray columns; odd/nonclosed scan lines are recorded."""
    bb=m.bounds;origin=bb[0]-cell*2+shift*cell
    shape=np.ceil((bb[1]-origin)/cell).astype(int)+3
    if np.prod(shape)>max_cells:raise Unresolved('Local voxel ROI exceeds public memory cap')
    solid=np.zeros(tuple(shape),bool);tree=m.tree();odd=0
    for j in range(shape[1]):
        for k in range(shape[2]):
            p=origin+cell*np.array([0,j+.5,k+.5])
            hits=ray_hits(tree,p,[1,0,0],shape[0]*cell)
            # Shared coplanar triangle hits are deduplicated at the geometry epsilon.
            values=[]
            for h in hits:
                if not values or h[0]-values[-1]>1e-7:values.append(h[0])
            if len(values)%2:odd+=1;continue
            for lo,hi in zip(values[::2],values[1::2]):
                first=max(0,int(math.ceil(lo/cell-.5)));last=min(shape[0],int(math.ceil(hi/cell-.5)))
                solid[first:last,j,k]=True
    return solid,origin,{'cell_m':cell,'shape':shape.tolist(),'odd_ray_columns':odd,'ray_columns':int(shape[1]*shape[2]),'shift_cells':shift}


def cavity(m,cell=.0005):
    """Cap only the geometric upper mouth plane, flood exterior, measure void."""
    runs=[]
    for shift in (0,.5):
        solid,origin,receipt=grid_solid(m,cell,shift=shift)
        top=int(math.floor((m.bounds[1,2]-origin[2])/cell))
        cap=solid.copy();cap[:,:,top:]=True
        empty=~cap
        exterior=np.zeros_like(empty);exterior[0]=empty[0];exterior[-1]=empty[-1]
        exterior[:,0]=empty[:,0];exterior[:,-1]=empty[:,-1];exterior[:,:,0]=empty[:,:,0]
        exterior=ndimage.binary_propagation(exterior,mask=empty)
        void=empty&~exterior
        labels,n=ndimage.label(void)
        counts=np.bincount(labels.ravel());counts[0]=0
        largest=int(counts.argmax()) if n else 0
        region=np.argwhere(labels==largest) if n else np.empty((0,3),dtype=int)
        volume=float(counts[largest])*cell**3 if n else 0.
        cavity_dimensions=(region.max(axis=0)-region.min(axis=0)+1)*cell if len(region) else np.zeros(3)
        receipt.update(volume_m3=volume,component_count=int(n),top_cap_z_m=float(origin[2]+top*cell),
                       cavity_dimensions_m=cavity_dimensions.tolist(),
                       cavity_bounds_m=[(origin+region.min(axis=0)*cell).tolist(),(origin+region.max(axis=0)*cell).tolist()] if len(region) else None,
                       mouth_open_voxels=int((~solid[:,:,max(0,top-2)] & void[:,:,max(0,top-2)]).sum()))
        runs.append(receipt)
    return {'volume_litres':min(r['volume_m3'] for r in runs)*1000,'runs':runs}
