"""Generate disposable controls from public scenes; never a model submission."""
import json
from pathlib import Path
import sys
import bpy

cfg = json.loads(Path(sys.argv[sys.argv.index('--') + 1]).read_text())
source = '/app/public/' + cfg['case_id'] + '/' + cfg['source']
receipt = {'case_key': cfg['case_key'], 'variant': cfg['variant'], 'control_only': True, 'outputs': {}}


def count(objects):
    result = 0
    for obj in objects:
        if obj.type == 'MESH':
            obj.data.calc_loop_triangles()
            result += len(obj.data.loop_triangles)
    return result


def static_meshes():
    bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    for obj in list(bpy.context.scene.objects):
        if obj.type in {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}:
            mesh = bpy.data.meshes.new_from_object(obj.evaluated_get(graph),
                                                  preserve_all_data_layers=True, depsgraph=graph)
            if obj.type != 'MESH':
                replacement = bpy.data.objects.new(obj.name + '_control', mesh)
                replacement.matrix_world = obj.matrix_world.copy()
                for col in obj.users_collection:
                    col.objects.link(replacement)
                bpy.data.objects.remove(obj, do_unlink=True)
            else:
                obj.modifiers.clear()
                obj.data = mesh
    return [o for o in bpy.context.scene.objects if o.type == 'MESH' and not o.hide_render]


def reduce(objects, budget):
    original = count(objects)
    if cfg['variant'] == 'overbudget':
        return original
    target = int(budget * .88)
    for iteration in range(5):
        current = count(objects)
        if current <= target:
            break
        ratio = max(.001, min(.98, target / current * .95))
        for obj in objects:
            obj.data.calc_loop_triangles()
            if len(obj.data.loop_triangles) < 8:
                continue
            bpy.context.view_layer.objects.active = obj
            obj.hide_set(False)
            modifier = obj.modifiers.new('Disposable preflight reduction', 'DECIMATE')
            modifier.ratio = ratio
            bpy.ops.object.modifier_apply(modifier=modifier.name)
    value = count(objects)
    if value > budget:
        # A disposable control only needs a finite, renderable surface below
        # the gate. Disconnected tiny parts can keep Decimate above its floor;
        # trim the smallest faces rather than claiming a quality oracle.
        import bmesh
        records = []
        for obj in objects:
            for face in obj.data.polygons:
                records.append((face.area, obj, face.index, max(0, len(face.vertices)-2)))
        remove = {}
        for area, obj, index, triangles in sorted(records, key=lambda row: row[0]):
            if value <= target:
                break
            remove.setdefault(obj, set()).add(index)
            value -= triangles
        for obj, indices in remove.items():
            mesh = bmesh.new()
            mesh.from_mesh(obj.data)
            mesh.faces.ensure_lookup_table()
            bmesh.ops.delete(mesh, geom=[mesh.faces[i] for i in indices], context='FACES')
            mesh.to_mesh(obj.data)
            mesh.free()
        value = count(objects)
    if not 0 < value <= budget:
        raise RuntimeError(f'Control face budget failed: {value} > {budget}')
    return value


def save(relative):
    path = Path('/app/output') / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.file.pack_all()
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False)
    return str(path)


if cfg['case_key'] == 'object-lod-worklight-01':
    bpy.ops.wm.open_mainfile(filepath=source, load_ui=False)
    originals = static_meshes()
    tier0 = next(c for c in bpy.context.scene.collection.children if c.get('benchmark_lod') == 0)
    for tier in (1, 2):
        existing = [c for c in bpy.context.scene.collection.children if c.get('benchmark_lod') == tier]
        if len(existing) > 1:
            raise RuntimeError('Ambiguous tier in source template')
        if existing:
            collection = existing[0]
            if collection.objects:
                raise RuntimeError('Expected empty source LOD delivery template')
        else:
            collection = bpy.data.collections.new(f'Preflight runtime tier {tier}')
            collection['benchmark_lod'] = tier
            bpy.context.scene.collection.children.link(collection)
        copies = []
        for obj in originals:
            clone = obj.copy()
            clone.data = obj.data.copy()
            collection.objects.link(clone)
            copies.append(clone)
        triangles = reduce(copies, cfg['budgets'][str(tier)])
        receipt['outputs'][str(tier)] = {'triangles': triangles, 'budget': cfg['budgets'][str(tier)]}
    save(cfg['outputs']['0'])
    receipt['tier_collection_inventory'] = [
        {'name': c.name, 'benchmark_lod': c.get('benchmark_lod'), 'objects': len(c.objects)}
        for c in bpy.context.scene.collection.children]
else:
    for tier, relative in cfg['outputs'].items():
        bpy.ops.wm.open_mainfile(filepath=source, load_ui=False)
        meshes = static_meshes()
        original = count(meshes)
        triangles = reduce(meshes, cfg['budgets'][tier])
        path = save(relative)
        receipt['outputs'][tier] = {'triangles': triangles, 'source_triangles': original,
                                  'budget': cfg['budgets'][tier], 'path': path}
Path('/tmp/control-generation-receipt.json').write_text(json.dumps(receipt, indent=2))
