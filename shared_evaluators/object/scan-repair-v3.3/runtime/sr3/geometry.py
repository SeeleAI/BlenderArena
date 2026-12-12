"""Deterministic, reference-relative scan repair metrics. No model/case branches."""
from __future__ import annotations

import math
import numpy as np
import open3d as o3d
from scipy.spatial import cKDTree


def scene(v, f):
    out = o3d.t.geometry.RaycastingScene(nthreads=2)
    out.add_triangles(o3d.core.Tensor(np.ascontiguousarray(v, dtype=np.float32)),
                      o3d.core.Tensor(np.ascontiguousarray(f, dtype=np.uint32)))
    return out


def sample(v, f, n, seed):
    rng = np.random.default_rng(seed)
    tri = v[f]
    cross = np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0])
    double_area = np.linalg.norm(cross, axis=1)
    area = double_area * .5
    if not np.isfinite(area).all() or area.sum() <= 0:
        raise ValueError('invalid_surface_area')
    ids = np.searchsorted(np.cumsum(area), (np.arange(n)+rng.random(n))/n*area.sum())
    ids = np.minimum(ids, len(f)-1)
    uv = rng.random((n, 2)); r = np.sqrt(uv[:, 0])
    bary = np.column_stack([1-r, r*(1-uv[:, 1]), r*uv[:, 1]])
    p = (tri[ids]*bary[:, :, None]).sum(1)
    normals = cross[ids]/np.maximum(double_area[ids, None], 1e-20)
    return p.astype(np.float32), normals.astype(np.float32), float(area.sum())


def query(s, p, n):
    result = s.compute_closest_points(o3d.core.Tensor(np.ascontiguousarray(p, dtype=np.float32)), nthreads=2)
    near = result['points'].numpy()
    # Degenerate triangles can yield undefined primitive normals. They receive
    # zero angular agreement, never NaN propagation or an accidental full score.
    normals = np.nan_to_num(result['primitive_normals'].numpy(), nan=0., posinf=0., neginf=0.)
    d = np.linalg.norm(near-p, axis=1)
    signed = np.clip(np.sum(normals*n, axis=1), -1, 1)
    return d, signed, near, normals


def regional(values, points, cfg):
    """Area mean + equal spatial-cell mean + worst-quartile cell mean."""
    keys = np.floor(points/cfg['region_size']).astype(np.int32)
    cells, inverse = np.unique(keys, axis=0, return_inverse=True)
    counts = np.bincount(inverse)
    means = np.bincount(inverse, weights=values)/np.maximum(counts, 1)
    valid = counts >= cfg['minimum_region_samples']
    if not valid.any():
        raise ValueError('insufficient_reference_region_coverage')
    m = means[valid]
    tail = np.sort(m)[:max(1, math.ceil(len(m)*.25))].mean()
    return float(.4*np.mean(values)+.4*m.mean()+.2*tail), {
        'area_mean': float(np.mean(values)), 'region_mean': float(m.mean()),
        'worst_quartile_mean': float(tail), 'regions': int(valid.sum()),
        'excluded_samples': int(counts[~valid].sum()),
        'worst_regions': [{'cell': cells[j].tolist(), 'mean': float(means[j]), 'samples': int(counts[j])}
                          for j in np.flatnonzero(valid)[np.argsort(m)[:8]]]
    }


def multiscale_distance(d, scales):
    # Smooth kernels avoid discontinuous decisions at one tolerance boundary.
    return np.mean([np.exp(-np.square(d/t)) for t in scales], axis=0)


def normal_quality(dot, angles):
    a = np.arccos(np.clip(np.abs(dot), 0, 1))
    return np.mean([np.exp(-np.square(a/np.deg2rad(t))) for t in angles], axis=0)


def harmonic(a, b):
    return float(2*a*b/(a+b)) if a+b else 0.


def bounded_excess(value, baseline, allowance):
    return float(np.exp(-max(0., value-baseline)/allowance))


def topology(v, f, cfg):
    # Weld only for diagnostics; no candidate surface is repaired by evaluation.
    quantized = np.round(v/cfg['weld_tolerance']).astype(np.int64)
    _, first, inverse = np.unique(quantized, axis=0, return_index=True, return_inverse=True)
    wv = v[first]; wf = inverse[f]
    tri = wv[wf]
    areas = np.linalg.norm(np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0]), axis=1)/2
    canonical = np.sort(wf, axis=1)
    _, multiplicities = np.unique(canonical, axis=0, return_counts=True)
    edges = np.concatenate([wf[:, [0, 1]], wf[:, [1, 2]], wf[:, [2, 0]]])
    edges.sort(axis=1)
    edges, incidence = np.unique(edges, axis=0, return_counts=True)
    length = np.linalg.norm(wv[edges[:, 0]]-wv[edges[:, 1]], axis=1)
    return {'boundary_length': float(length[incidence == 1].sum()),
            'nonmanifold_length': float(length[incidence > 2].sum()),
            'duplicate_triangle_fraction': float(np.maximum(multiplicities-1, 0).sum()/len(f)),
            'degenerate_triangle_fraction': float(np.mean(areas < 1e-14)),
            'welded_vertices': len(wv), 'triangles': len(f),
            'self_intersection': 'not_certified_by_this_draft',
            'interpretation': 'Reference-relative excess; legitimate design openings are not required to close.'}


def rays_for(v, resolution):
    lo = v.min(0); hi = v.max(0)
    center = (lo+hi)/2; extent = max(hi-lo)*1.12
    a = (np.arange(resolution)+.5)/resolution*extent-extent/2
    u, w = np.meshgrid(a, a)
    rays = []
    for axis in range(3):
        transverse = [x for x in range(3) if x != axis]
        for sign in (-1, 1):
            origins = np.tile(center, (resolution**2, 1))
            origins[:, axis] += sign*extent
            origins[:, transverse[0]] += u.ravel()
            origins[:, transverse[1]] += w.ravel()
            direction = np.zeros_like(origins); direction[:, axis] = -sign
            rays.append(np.column_stack([origins, direction]))
    return np.asarray(rays, dtype=np.float32)


def cast(s, rays):
    tensor = o3d.core.Tensor(np.ascontiguousarray(rays, dtype=np.float32))
    q = s.cast_rays(tensor, nthreads=2)
    # Merge coincident intersections: triangulation seams must not count as layers.
    x = s.list_intersections(tensor, nthreads=2)
    ids = x['ray_ids'].numpy().astype(np.int64); t = x['t_hit'].numpy()
    if len(ids):
        order = np.lexsort((t, ids)); ids = ids[order]; t = t[order]
        unique = np.ones(len(ids), dtype=bool)
        unique[1:] = (ids[1:] != ids[:-1]) | (np.abs(t[1:]-t[:-1]) > 1e-5)
        counts = np.bincount(ids[unique], minlength=len(rays))
    else:
        counts = np.zeros(len(rays), dtype=np.int64)
    return q['t_hit'].numpy(), np.nan_to_num(q['primitive_normals'].numpy(), nan=0., posinf=0., neginf=0.), counts


def view_metrics(g, s, gv, cfg, protected=None):
    rays = rays_for(gv, cfg['ray_resolution'])
    flat = rays.reshape(-1, 6)
    gd, gn, gc = cast(g, flat); cd, cn, cc = cast(s, flat)
    gh = np.isfinite(gd); ch = np.isfinite(cd); union = gh | ch; both = gh & ch
    err = np.full(len(flat), 1., dtype=np.float32)
    err[both] = np.abs(gd[both]-cd[both])
    shape_views = []; layers = []; normal_views = []
    for index in range(6):
        sl = slice(index*cfg['ray_resolution']**2, (index+1)*cfg['ray_resolution']**2)
        h = union[sl]; b = both[sl]
        if not h.any():
            raise ValueError('reference_view_without_surface')
        silhouette = float(np.sum(b)/np.sum(h))
        depth = float(np.mean(multiscale_distance(err[sl][h], cfg['distance_scales'][1:])))
        shape_views.append({'silhouette_iou': silhouette, 'depth_quality': depth})
        # Both missing and extra layers contribute; no extra-layer grace count.
        delta = np.abs(cc[sl][h]-gc[sl][h])
        layers.append(float(np.mean(np.exp(-delta.astype(float)))))
        nq = np.zeros(len(b)); nq[b] = normal_quality(np.sum(gn[sl][b]*cn[sl][b], axis=1), cfg['normal_angle_scales_deg'])
        normal_views.append(float(nq[h].mean()))
    protected_result = {'status': 'not_applicable', 'rays': 0, 'clear_fraction': None}
    if protected is not None and len(protected):
        pd, _, _ = cast(s, protected)
        protected_result = {'status': 'measured', 'rays': len(pd), 'clear_fraction': float(np.mean(~np.isfinite(pd)))}
    return {'views': shape_views, 'layer_quality': float(np.mean(layers)),
            'normal_view_quality': float(np.mean(normal_views)), 'protected_voids': protected_result,
            'depth_error_p95': float(np.quantile(err[gh], .95)),
            'ray_count': len(flat), 'ray_resolution': cfg['ray_resolution']}


class Reference:
    def __init__(self, v, f, cfg, protected=None):
        self.cfg = cfg
        self.center = (v.max(0)+v.min(0))/2
        self.scale = float(np.max(v.max(0)-v.min(0)))
        if not self.scale > 0:
            raise ValueError('invalid_reference_scale')
        self.v = ((v-self.center)/self.scale).astype(np.float32); self.f = f
        self.scene = scene(self.v, f)
        self.p, self.n, self.area = sample(self.v, f, cfg['sample_count'], cfg['seed'])
        self.topology = topology(self.v, f, cfg)
        # GT-only region discovery: local normal variation highlights seams,
        # corners, buttons and thin members without model-specific labels.
        tree = cKDTree(self.p)
        dist, idx = tree.query(self.p, k=20, workers=2)
        valid = dist <= cfg['feature_radius']
        dot = np.abs(np.sum(self.n[:, None, :]*self.n[idx], axis=2))
        variation = np.sum((1-dot)*valid, axis=1)/np.maximum(valid.sum(1), 1)
        self.feature = variation >= cfg['feature_variation_threshold']
        self.protected = None
        if protected is not None:
            self.protected = protected.copy()
            self.protected[:, :3] = (self.protected[:, :3]-self.center)/self.scale

    def evaluate(self, v, f):
        cfg = self.cfg
        if v.ndim != 2 or v.shape[1] != 3 or f.ndim != 2 or f.shape[1] != 3:
            raise ValueError('invalid_mesh_shape')
        if not np.isfinite(v).all() or len(f) < 1 or f.min() < 0 or f.max() >= len(v):
            raise ValueError('invalid_mesh_data')
        v = ((v-self.center)/self.scale).astype(np.float32)
        s = scene(v, f)
        p, n, area = sample(v, f, cfg['sample_count'], cfg['seed']+1)
        gd, gdot, _, _ = query(s, self.p, self.n)
        cd, cdot, _, _ = query(self.scene, p, n)
        gdist = multiscale_distance(gd, cfg['distance_scales'])
        cdist = multiscale_distance(cd, cfg['distance_scales'])
        gn = normal_quality(gdot, cfg['normal_angle_scales_deg'])
        cn = normal_quality(cdot, cfg['normal_angle_scales_deg'])
        recall, rg = regional(gdist, self.p, cfg)
        precision, rc = regional(cdist, p, cfg)
        normal_g, ng = regional(gn, self.p, cfg)
        normal_c, nc = regional(cn, p, cfg)
        surface = harmonic(normal_g, normal_c)
        local, local_details = regional(gdist*gn, self.p, cfg)
        feature = None; feature_details = None
        if self.feature.sum() >= 64:
            feature, feature_details = regional((gdist*gn)[self.feature], self.p[self.feature], cfg)
        views = view_metrics(self.scene, s, self.v, cfg, self.protected)
        shape = .5*harmonic(recall, precision)+.5*np.mean([
            .5*x['silhouette_iou']+.5*x['depth_quality'] for x in views['views']])
        structure_parts = {'local_geometry': local, 'layers': views['layer_quality']}
        if feature is not None:
            structure_parts['feature_geometry'] = feature
        if views['protected_voids']['clear_fraction'] is not None:
            structure_parts['protected_voids'] = views['protected_voids']['clear_fraction']
        structure = float(np.exp(np.mean(np.log(np.maximum(list(structure_parts.values()), 1e-8)))))
        candidate_topology = topology(v, f, cfg)
        orientation = float(np.mean(np.concatenate([gdot > 0, cdot > 0])))
        integrity_parts = {
            'boundary_excess': bounded_excess(candidate_topology['boundary_length'], self.topology['boundary_length'], 1.),
            'nonmanifold_excess': bounded_excess(candidate_topology['nonmanifold_length'], self.topology['nonmanifold_length'], .5),
            'duplicates': bounded_excess(candidate_topology['duplicate_triangle_fraction'], self.topology['duplicate_triangle_fraction'], .01),
            'degenerates': bounded_excess(candidate_topology['degenerate_triangle_fraction'], self.topology['degenerate_triangle_fraction'], .01),
            'orientation': orientation}
        integrity = float(np.exp(np.mean(np.log(np.maximum(list(integrity_parts.values()), 1e-8)))))
        return {'components': {'shape': float(shape), 'structure': structure, 'surface': surface, 'integrity': integrity},
                'structure_parts': structure_parts, 'integrity_parts': integrity_parts,
                'surface': {'reference_to_candidate_p95': float(np.quantile(gd, .95)),
                            'candidate_to_reference_p95': float(np.quantile(cd, .95)),
                            'mean_abs_normal_dot': float(np.mean(np.abs(gdot))),
                            'reference_normal_quality': normal_g, 'candidate_normal_quality': normal_c,
                            'area_ratio': float(area/self.area),
                            'coverage_by_tolerance': {str(t): float(np.mean(gd <= t)) for t in cfg['distance_scales']},
                            'precision_by_tolerance': {str(t): float(np.mean(cd <= t)) for t in cfg['distance_scales']}},
                'regions': {'reference_distance': rg, 'candidate_distance': rc, 'reference_normal': ng,
                            'candidate_normal': nc, 'local_geometry': local_details, 'feature_geometry': feature_details},
                'feature_sample_fraction': float(self.feature.mean()), 'views': views,
                'topology': {'reference': self.topology, 'candidate': candidate_topology},
                'reference_scale_world': self.scale,
                'coverage': {'self_intersection_certification': False, 'semantic_part_annotations': False,
                             'feature_regions_available': feature is not None, 'protected_voids_available': self.protected is not None and len(self.protected) > 0}}
