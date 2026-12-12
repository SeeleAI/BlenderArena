"""Compare original and optimized neighborhoods on this case's public mesh."""
from pathlib import Path
import hashlib
import importlib.util
import json
import math
import sys
import time
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


old = module('original_bounded', '/tmp/original_bounded.py')
new = module('optimized_bounded', '/tmp/optimized_bounded.py')
vertices, triangles = [], []
graph = bpy.context.evaluated_depsgraph_get()
for obj in graph.objects:
    if obj.type != 'MESH' or obj.hide_render:
        continue
    mesh = obj.to_mesh()
    mesh.calc_loop_triangles()
    offset = len(vertices)
    vertices.extend(tuple(obj.matrix_world @ vertex.co) for vertex in mesh.vertices)
    triangles.extend(tuple(offset + index for index in tri.vertices) for tri in mesh.loop_triangles)
    obj.to_mesh_clear()
raw = BVHTree.FromPolygons(vertices, triangles, all_triangles=True)
original = old.bounded_tree(raw, vertices, triangles)
optimized = new.bounded_tree(raw, vertices, triangles)
scale = math.sqrt(sum((max(v[k] for v in vertices) - min(v[k] for v in vertices)) ** 2 for k in range(3)))
queries = []
stride = max(1, len(triangles) // 96)
for i in range(0, len(triangles), stride):
    a, b, c = [Vector(vertices[k]) for k in triangles[i]]
    queries.extend([((a+b+c)/3, scale*1e-7), (a, scale*1e-6), ((a+b+c)/3, scale*.003)])
    if len(queries) >= 288:
        break
signatures = []
timings = []
for tree in [original, optimized]:
    before = time.monotonic()
    rows = []
    for point, radius in queries:
        rows.append(sorted((hit[2], tuple(hit[0]), tuple(hit[1]), hit[3])
                           for hit in tree.find_nearest_range(point, radius, [0, 0])))
    timings.append(time.monotonic()-before)
    signatures.append(rows)
assert signatures[0] == signatures[1], 'Optimized neighborhood changed a measured hit'
Path('/tmp/neighborhood-regression.json').write_text(json.dumps({
    'passed': True, 'triangles': len(triangles), 'queries': len(queries),
    'equal_hit_indices_positions_normals_distances': True,
    'original_seconds': timings[0], 'optimized_seconds': timings[1],
    'speedup': timings[0]/max(timings[1], 1e-9),
}, indent=2))
