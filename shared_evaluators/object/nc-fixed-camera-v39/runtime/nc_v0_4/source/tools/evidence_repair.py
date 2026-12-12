"""Native geometry locators used only by the independent evidence renderer.

Manifest strings locate Blender data; dimensions, roots and sample positions
always come from evaluated Blender data rather than submitted numeric claims.
"""
import math
from contextlib import contextmanager

import bpy
from mathutils import Matrix, Vector

GEOMETRY = {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}


@contextmanager
def material_override(objects, material):
    saved = []
    try:
        for obj in objects:
            if getattr(obj.data, 'materials', None) is None:
                continue
            data = obj.data
            slots = [(slot.link, slot.material) for slot in obj.material_slots]
            copied = not bool(obj.material_slots)
            if copied:
                obj.data = obj.data.copy()
                obj.data.materials.append(material)
            saved.append((obj, data, slots, copied))
            for slot in obj.material_slots:
                slot.link = 'OBJECT'
                slot.material = material
        yield
    finally:
        for obj, data, slots, copied in saved:
            temporary = obj.data if copied else None
            if copied:
                obj.data = data
            for slot, (link, original) in zip(obj.material_slots, slots):
                slot.link = link
                slot.material = original
            if temporary is not None and temporary.users == 0:
                bpy.data.meshes.remove(temporary) if obj.type == 'MESH' else None


def measure_edit_operations(roles, material):
    geometry = [obj for obj in bpy.data.objects if getattr(obj.data, 'materials', None) is not None]
    def snapshot():
        return {obj.name: [(slot.material.name if slot.material else None) for slot in obj.material_slots]
                for obj in geometry}
    rows = []
    for role, objects in roles.items():
        targets = [obj for obj in objects if obj in geometry]
        before = snapshot()
        with material_override(targets, material):
            after = snapshot()
            changed = sorted(name for name in before if before[name] != after[name])
            wanted = sorted(obj.name for obj in targets)
            rows.append(dict(role=role, expected_objects=wanted, actual_changed_objects=changed,
                             exact_target_only=bool(wanted) and wanted == changed))
        if snapshot() != before:
            raise RuntimeError('Native edit transaction failed to restore materials')
    return rows


def binding_objects(binding):
    if isinstance(binding, str):
        binding = {'objects': [binding]}
    if not isinstance(binding, dict):
        return []
    names = set()
    object_names = list(binding.get('objects', []))
    if isinstance(binding.get('object'), str):
        object_names.append(binding['object'])
    collection_names = list(binding.get('collections', []))
    if isinstance(binding.get('collection'), str):
        collection_names.append(binding['collection'])
    for name in object_names:
        obj = bpy.data.objects.get(name)
        if obj:
            names.add(obj.name)
            names.update(child.name for child in obj.children_recursive)
    for name in collection_names:
        collection = bpy.data.collections.get(name)
        if collection:
            names.update(obj.name for obj in collection.all_objects)
    return [bpy.data.objects[name] for name in sorted(names)]


def common_root(objects):
    if not objects:
        return None
    paths = []
    for obj in objects:
        ancestors = [obj]
        while ancestors[-1].parent:
            ancestors.append(ancestors[-1].parent)
        paths.append(ancestors)
    shared = set(paths[0]).intersection(*map(set, paths[1:]))
    return next((obj for obj in paths[0] if obj in shared), None)


def measured_asset_root(manifest):
    name = manifest.get('asset_root', '')
    obj = bpy.data.objects.get(name)
    if obj:
        return obj, 'asset_root_object'
    collection = bpy.data.collections.get(name)
    if collection is None:
        return None, 'unresolved_asset_root'
    geometry = [obj for obj in collection.all_objects if obj.type in GEOMETRY]
    anchor = (manifest.get('anchors') or {}).get('root')
    anchor_obj = bpy.data.objects.get(anchor) if isinstance(anchor, str) else None
    if anchor_obj and geometry:
        descendants = {anchor_obj, *anchor_obj.children_recursive}
        if set(geometry) <= descendants:
            return anchor_obj, 'collection_with_native_root_anchor'
    root = common_root(geometry)
    if root:
        return root, 'collection_common_native_ancestor'
    def linked(col):
        return col == collection or any(linked(child) for child in col.children)
    instanced = any(obj.instance_type == 'COLLECTION' and obj.instance_collection == collection
                    for obj in bpy.context.scene.objects)
    if linked(bpy.context.scene.collection) and not instanced:
        # An uninstanced Blender scene collection has a native collection
        # origin (instance_offset), not an Object matrix_world. Read that
        # actual Blender property instead of fabricating an Object at zero.
        return collection, 'uninstanced_native_scene_collection_origin'
    return None, 'collection_has_no_unique_native_root'


def native_root_position(root):
    if root is None:
        return None
    if isinstance(root, bpy.types.Collection):
        return list(root.instance_offset)
    return list(root.matrix_world.translation)


def module_root(manifest, role, binding=None):
    binding = binding if binding is not None else manifest.get('roles', {}).get(role, {})
    objects = binding_objects(binding)
    anchors = manifest.get('anchors') or {}
    for key in (role + '.pivot', role + '_pivot'):
        anchor = bpy.data.objects.get(anchors.get(key, ''))
        if anchor and set(objects) <= {anchor, *anchor.children_recursive}:
            return anchor, objects
    root = common_root(objects)
    if root is None:
        raise ValueError('No unique native module root: ' + role)
    return root, objects


def variant_binding(manifest, role, variant):
    """Resolve only manifest-declared native geometry/material variants.

    NC-03 has appeared in three public formats: a top-level A/B collection map,
    a module-local variants map, and a modules[role] list referring to a global
    variants map. Resolve each explicitly and reject ambiguous declarations.
    """
    parameters = manifest.get('variant_parameters') or {}
    roles = manifest.get('roles') or {}

    def material_binding(value, variant_map):
        if isinstance(value, str):
            return {'objects': [value]}
        if isinstance(value, dict) and isinstance(value.get('module_object'), str):
            return {'objects': [value['module_object']]}
        if isinstance(value, dict) and any(k in value for k in ('object', 'objects', 'collection', 'collections')):
            return value
        if isinstance(value, dict) and isinstance(value.get('material'), str):
            material = value['material']
            if material not in bpy.data.materials:
                raise ValueError('Native variant material does not exist: ' + material)
            materials = [v.get('material') for v in variant_map.values()
                         if isinstance(v, dict) and isinstance(v.get('material'), str)]
            binding = dict(roles.get(role, {}))
            binding.update(material_override_name=material, replace_materials=materials)
            return binding
        raise ValueError('Unsupported native material variant locator: ' + role + '/' + variant)

    # NC-03 submissions can declare variant_parameters.variants[role][A/B]
    # with a module_object root locator and native material metadata.
    all_variants = parameters.get('variants')
    role_variants = all_variants.get(role) if isinstance(all_variants, dict) else None
    if isinstance(role_variants, dict) and variant in role_variants:
        return material_binding(role_variants[variant], role_variants)

    # Format 1: variant_parameters.{A,B}.collections contains all module roots.
    direct = parameters.get(variant)
    if isinstance(direct, dict) and 'collections' in direct:
        collections = direct.get('collections') or []
        matches = [name for name in collections
                   if isinstance(name, str) and role.casefold() in name.casefold()]
        if len(matches) == 1:
            return {'collections': matches}
        if len(matches) > 1:
            raise ValueError('Ambiguous native material variant locator: ' + role + '/' + variant)
        raise ValueError('No native material variant locator: ' + role + '/' + variant)

    # Format 2/3: modules[role] is either a map of variant declarations or a
    # list of names into the global variants map.
    modules = parameters.get('modules')
    module_spec = modules.get(role) if isinstance(modules, dict) else None
    variant_map = None
    value = None
    if isinstance(module_spec, dict):
        variant_map = module_spec.get('variants', module_spec)
        if isinstance(variant_map, dict):
            found = [item for key, item in variant_map.items()
                     if key == variant or key.endswith('_' + variant)]
            if len(found) > 1:
                raise ValueError('Ambiguous native material variant locator: ' + role + '/' + variant)
            if found:
                value = found[0]
    elif isinstance(module_spec, (list, tuple)):
        global_map = parameters.get('variants')
        if not isinstance(global_map, dict):
            raise ValueError('Variant name list has no global variants map: ' + role)
        names = [name for name in module_spec if isinstance(name, str)
                 and name.casefold() == ('variant_' + variant.casefold())]
        if len(names) > 1:
            raise ValueError('Ambiguous native material variant locator: ' + role + '/' + variant)
        if names:
            value = global_map.get(names[0])
            variant_map = global_map
    elif isinstance(modules, dict) and role in modules:
        raise ValueError('Unsupported native material variant locator: ' + role + '/' + variant)

    if value is not None:
        if not isinstance(variant_map, dict):
            variant_map = {variant: value}
        return material_binding(value, variant_map)

    # Format 4: role-local variants map without a modules wrapper.
    if isinstance(parameters.get(role), dict):
        local = parameters[role]
        variant_map = local.get('variants', local)
        if isinstance(variant_map, dict):
            found = [item for key, item in variant_map.items()
                     if key == variant or key.endswith('_' + variant)]
            if len(found) > 1:
                raise ValueError('Ambiguous native material variant locator: ' + role + '/' + variant)
            if found:
                return material_binding(found[0], variant_map)

    if variant == 'A':
        return roles.get(role, {})
    raise ValueError('No native material variant locator: ' + role + '/' + variant)

def evaluated_points(objects, max_vertices=None):
    """Return deterministic world-space samples, including collection/GN instances."""
    deps = bpy.context.evaluated_depsgraph_get()
    names = {obj.name for obj in objects}
    points = []
    counted = set()
    for instance in deps.object_instances:
        obj, parent = instance.object, instance.parent
        if obj.original.name not in names and not (instance.is_instance and parent and parent.original.name in names):
            continue
        if obj.type not in GEOMETRY:
            continue
        counted.add(obj.original.name)
        mesh = obj.to_mesh()
        try:
            if mesh:
                step = max(1, math.ceil(len(mesh.vertices) / max_vertices)) if max_vertices else 1
                points.extend(instance.matrix_world @ mesh.vertices[i].co
                              for i in range(0, len(mesh.vertices), step))
        finally:
            obj.to_mesh_clear()
    # A native asset library can be hidden while its presentation copies are
    # visible. Explicit role meshes still require independent measurement.
    for obj in objects:
        if obj.type not in GEOMETRY or obj.name in counted:
            continue
        evaluated = obj.evaluated_get(deps)
        mesh = evaluated.to_mesh()
        try:
            if mesh:
                step = max(1, math.ceil(len(mesh.vertices) / max_vertices)) if max_vertices else 1
                points.extend(evaluated.matrix_world @ mesh.vertices[i].co
                              for i in range(0, len(mesh.vertices), step))
        finally:
            evaluated.to_mesh_clear()
    return points


def point_box(points):
    if not points:
        return None
    low = Vector([min(point[i] for point in points) for i in range(3)])
    high = Vector([max(point[i] for point in points) for i in range(3)])
    return dict(min_m=list(low), max_m=list(high), dimensions_m=list(high - low),
                center_m=list((low + high) / 2))


def measured_modules(manifest):
    rows = {}
    for role in ('straight', 'corner', 'junction_t', 'doorway'):
        try:
            root, objects = module_root(manifest, role)
            # Remove the catalog's rigid placement. Preserve actual root scale
            # in the measured geometry so a scaling error cannot disappear.
            frame = Matrix.Translation(root.matrix_world.translation) @ root.matrix_world.to_quaternion().to_matrix().to_4x4()
            inverse = frame.inverted()
            box = point_box([inverse @ point for point in evaluated_points(objects)])
            rows[role] = dict(root=root.name, native_world_matrix=[list(r) for r in root.matrix_world],
                              local_bbox=box, coordinate_policy='native_root_rigid_frame_scale_preserved',
                              measured_objects=[obj.name for obj in objects])
        except (ValueError, RuntimeError) as exc:
            rows[role] = dict(status='measurement_unresolved', reason=str(exc))
    return rows


def surface_targets(objects, views):
    points = evaluated_points(objects, max_vertices=4096)
    box = point_box(points)
    if not box:
        return []
    low, high = Vector(box['min_m']), Vector(box['max_m'])
    middle = (low + high) / 2
    result = []
    for name, direction in views:
        direction = Vector(direction).normalized()
        desired = middle + Vector([direction[i] * (high[i] - low[i]) / 2 for i in range(3)])
        point = min(points, key=lambda value: (value - desired).length_squared)
        result.append(dict(view=name, direction=direction, target=point))
    return result


def native_export_context(source_objects, imported_objects, level='lod0'):
    """Locate intact or merged glTF nodes without requiring per-role mesh names.

    Only actual manifest-bound native names are used. Export nodes may combine
    the source role meshes; this is a legal representation, not missing work.
    """
    import os
    import re
    normalized = lambda name: re.sub(r'(\.\d{3})+$', '', name).casefold()
    native_names = {normalized(obj.name) for obj in source_objects if obj.type in GEOMETRY}
    exact = [obj for obj in imported_objects if obj.type in GEOMETRY and normalized(obj.name) in native_names]
    if native_names and {normalized(obj.name) for obj in exact} == native_names:
        return exact, 'exact_native_mesh_names'
    def export_key(name):
        value = ''.join(c for c in normalized(name) if c.isalnum()).removeprefix('variant')
        if len(value) > 2 and value[0] == 'v' and value[1] in 'abc' and value[2:].startswith('lod'):
            value = value[1:]
        return value
    prefix = os.path.commonprefix(sorted(export_key(name) for name in native_names))
    if len(prefix) < 3:
        return [], 'no_unique_native_export_prefix'
    candidates = [obj for obj in imported_objects if obj.type in GEOMETRY and any(
        export_key(name).startswith(prefix) for name in
        [obj.name, getattr(obj.data, 'name', '')])]
    level_matches = [obj for obj in candidates if any(export_key(level) in export_key(name)
                     for name in [obj.name, getattr(obj.data, 'name', '')])]
    if level_matches:
        return level_matches, 'merged_native_prefix_and_lod'
    if len(candidates) == 1:
        return candidates, 'single_merged_native_prefix'
    return [], 'ambiguous_merged_native_export_nodes'
