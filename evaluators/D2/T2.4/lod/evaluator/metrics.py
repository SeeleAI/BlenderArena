"""Shared use-scale LOD image metrics. No object names or feature probes."""
from __future__ import annotations
import json, os
os.environ.setdefault('OMP_NUM_THREADS', '2')
os.environ.setdefault('OPENBLAS_NUM_THREADS', '2')
from pathlib import Path
import numpy as np
from PIL import Image
from scipy.ndimage import distance_transform_edt, binary_erosion

DIMENSIONS = ('silhouette_occupancy', 'macro_shape', 'material_appearance',
              'view_transition_stability', 'semantic_usability')


def ramp(error, good, bad):
    if not np.isfinite(error) or not 0 <= good < bad:
        raise ValueError('invalid_metric_or_threshold')
    return float(100 * np.clip((bad - error) / (bad - good), 0, 1))


def reduce_views(values):
    a = np.asarray(values, dtype=float)
    if not len(a) or not np.all(np.isfinite(a)):
        raise ValueError('empty_or_invalid_view_metrics')
    return float(.75 * a.mean() + .25 * np.quantile(a, .1))


def pixels(path, factor=1):
    im = Image.open(path).convert('RGBA')
    if factor != 1:
        im = im.resize((round(im.width * factor), round(im.height * factor)), Image.Resampling.LANCZOS)
    a = np.asarray(im, dtype=np.float32) / 255
    alpha = a[:, :, 3]
    color = a[:, :, :3] * alpha[:, :, None] + .42 * (1 - alpha[:, :, None])
    return color, alpha


def depth(path, shape):
    import OpenEXR, Imath
    f = OpenEXR.InputFile(str(path))
    try:
        header = f.header(); win = header['dataWindow']
        size = (win.max.y - win.min.y + 1, win.max.x - win.min.x + 1)
        channels = [k for k in header['channels'] if k.endswith('.Depth.Z') or k == 'Depth.Z']
        if len(channels) != 1:
            raise ValueError('depth_pass_missing_or_ambiguous')
        a = np.frombuffer(f.channel(channels[0], Imath.PixelType(Imath.PixelType.FLOAT)), dtype=np.float32).reshape(size)
    finally:
        f.close()
    # Nearest resize avoids blending the infinite background into surfaces.
    return np.asarray(Image.fromarray(a).resize((shape[1], shape[0]), Image.Resampling.NEAREST), dtype=np.float32)


def perceptual_error(reference, candidate, roi, ppd):
    import flip_evaluator as flip
    result = flip.evaluate(np.ascontiguousarray(reference, dtype=np.float32),
                           np.ascontiguousarray(candidate, dtype=np.float32),
                           'LDR', inputsRGB=True, applyMagma=False,
                           parameters={'ppd': ppd})
    error = np.asarray(result[0], dtype=np.float32)
    if error.ndim == 3:
        error = error[:, :, 0]
    if error.shape != roi.shape or not np.isfinite(error).all():
        raise ValueError('invalid_flip_map')
    return float(error[roi].mean()) if roi.any() else 1.


def compare(source, candidate, longest_px, profile, diagonal):
    factor = longest_px / source['longest_px']
    sr, sa = pixels(source['png'], factor); cr, ca = pixels(candidate['png'], factor)
    if sr.shape != cr.shape:
        raise ValueError('source_candidate_frame_mismatch')
    sm, cm = sa >= .25, ca >= .25
    union = sm | cm
    soft_area = float(np.abs(sa - ca).sum() / max(np.maximum(sa, ca).sum(), 1))
    if sm.any() and cm.any():
        sb = sm ^ binary_erosion(sm); cb = cm ^ binary_erosion(cm)
        distances = np.r_[distance_transform_edt(~cb)[sb], distance_transform_edt(~sb)[cb]]
        boundary = float(np.quantile(distances, .9))
    else:
        boundary = float(max(sm.shape))
    sil = .6 * ramp(soft_area, **profile['soft_area']) + .4 * ramp(boundary, **profile['boundary_px'])
    sz, cz = depth(source['exr'], sm.shape), depth(candidate['exr'], sm.shape)
    sv = np.isfinite(sz) & (sz < 1e8)
    cv = np.isfinite(cz) & (cz < 1e8)
    common = sm & cm & sv & cv
    errors = np.ones(sm.shape, dtype=float)
    # Z is not antialiased. Identical subpixel coverage can have no finite Z in
    # either pass; do not penalize the reference against itself at those edges.
    errors[sm & cm & ~sv & ~cv] = 0.
    errors[common] = np.minimum(np.abs(sz[common] - cz[common]) / diagonal, 1.)
    dz = float(.6 * np.quantile(errors[union], .9) + .4 * errors[union].mean()) if union.any() else 1.
    macro = ramp(dz, **profile['depth_over_D'])
    # ROI is anchored to source foreground; candidate overflow is not excluded.
    roi = distance_transform_edt(~union) <= 2
    flip_error = perceptual_error(sr, cr, roi, profile['flip_ppd'])
    appearance = ramp(flip_error, **profile['flip_error'])
    return {'silhouette_occupancy': sil, 'macro_shape': macro,
            'material_appearance': appearance,
            'raw': {'soft_area_error': soft_area, 'boundary_p90_px': boundary,
                    'visible_depth_error_over_D': dz, 'flip_error': flip_error,
                    'longest_edge_px': longest_px, 'foreground_pixels': int(sm.sum())}}


def orbit_score(source_a, source_b, candidate_a, candidate_b, threshold):
    sr, sa = pixels(source_a['png']); sj, sja = pixels(source_b['png'])
    cr, ca = pixels(candidate_a['png']); cj, cja = pixels(candidate_b['png'])
    roi = (sa > .1) | (sja > .1) | (ca > .1) | (cja > .1)
    residual = np.abs((cj - cr) - (sj - sr)).mean(axis=2)
    error = float(residual[roi].mean()) if roi.any() else 1.
    return {'score': ramp(error, **threshold), 'error': error}


def transition_score(first, second, threshold, ppd):
    a, aa = pixels(first['png']); b, ba = pixels(second['png'])
    roi = distance_transform_edt(~((aa > .1) | (ba > .1))) <= 2
    error = perceptual_error(a, b, roi, ppd)
    return {'score': ramp(error, **threshold), 'error': error}


def compose(tiers, weights, proportions):
    out = {}
    for name, row in tiers.items():
        if not row.get('valid'):
            out[name] = {**row, 'score': 0.}
            continue
        values = row['dimensions']
        if set(values) != set(DIMENSIONS) or any(not np.isfinite(v) or not 0 <= v <= 100 for v in values.values()):
            raise ValueError('invalid_dimension_scores')
        out[name] = {**row, 'score': sum(weights[name][k] * values[k] / 100 for k in DIMENSIONS)}
    return out, sum(proportions[k] * out[k]['score'] for k in proportions)
