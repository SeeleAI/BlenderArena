"""Pure helpers for render-layer instance provenance.

The LOD contract allows a repeated render-layer view of the *same evaluated
instance* to be counted once, but only when the evaluated geometry is also
identical.  A layer override can keep object identity stable while changing a
modifier, Geometry Nodes input, material-driven geometry, or transform.  In
that case the two evaluated deliveries are distinct budget entries.

This module deliberately has no Blender dependency so it can be unit-tested
outside Blender and imported by both the independent face-count worker and the
quality workers.
"""
from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from typing import Any


def evaluated_geometry_signature(
    vertices: Iterable[Iterable[float]],
    triangles: Iterable[Iterable[int]],
    matrix_world: Iterable[Iterable[float]] | None = None,
) -> str:
    """Return a stable signature for one evaluated instance.

    Vertex coordinates and loop-triangle indices are serialized in their
    evaluated order.  The world transform is included because the quality
    contract measures public world-space geometry; a transform override is a
    different delivery even when local mesh data is shared.
    """
    digest = hashlib.sha256()
    digest.update(b"blenderarena-evaluated-geometry-v1;")
    if matrix_world is not None:
        digest.update(b"matrix;")
        for row in matrix_world:
            for value in row:
                digest.update(float(value).hex().encode("ascii"))
                digest.update(b";")
    digest.update(b"vertices;")
    for vertex in vertices:
        for value in vertex:
            digest.update(float(value).hex().encode("ascii"))
            digest.update(b";")
    digest.update(b"triangles;")
    for triangle in triangles:
        for index in triangle:
            digest.update(int(index).to_bytes(8, "little", signed=False))
    return digest.hexdigest()


def union_instance_signature_counts(
    layer_maps: Iterable[Mapping[Any, Mapping[str, int]]],
) -> dict[Any, dict[str, int]]:
    """Merge per-layer ``identity -> signature -> triangle_count`` maps.

    Equal identities with equal signatures are deduplicated.  Equal identities
    with different signatures remain separate.  A signature changing its
    triangle count is an impossible provenance inconsistency and fails closed
    rather than silently selecting the smaller value.
    """
    union: dict[Any, dict[str, int]] = {}
    for layer_map in layer_maps:
        for identity, signatures in layer_map.items():
            target = union.setdefault(identity, {})
            for signature, triangles in signatures.items():
                if type(triangles) is not int or triangles < 0:
                    raise ValueError("invalid_signature_triangle_count")
                previous = target.get(signature)
                if previous is not None and previous != triangles:
                    raise ValueError("signature_triangle_count_mismatch")
                target[signature] = triangles
    return union


def union_triangle_count(layer_maps: Iterable[Mapping[Any, Mapping[str, int]]]) -> int:
    """Return the count of the union under the layer provenance contract."""
    union = union_instance_signature_counts(layer_maps)
    return sum(count for signatures in union.values() for count in signatures.values())
