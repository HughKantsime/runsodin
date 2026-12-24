"""Worker geometry for the planner and validation at the process boundary."""
import array
import math
import struct

from modules.models_library.threemf_parser import (
    _collect_mesh_geometry, _MAX_MESH_INSTANCES, _MAX_COMPONENT_VISITS,
    _MAX_EMITTED_VERTICES, _MAX_EMITTED_TRIANGLES,
)

# Build ordinal, coordinate count, index count. Both ends run on the same host.
_HEADER = struct.Struct('<III')


def analyze_geometry(path, *, meshes=False):
    """Child only. A build ordinal distinguishes differently transformed uses of one resource."""
    from core.zip_bounds import check_expansion, open_bounded
    from modules.models_library.mesh_isolation import OUTPUT_LIMIT_BYTES
    built = []
    with open_bounded(path) as package:
        check_expansion(package)
        vertices, faces = _collect_mesh_geometry(package, built=built)
    boxes, data = [], bytearray()
    for number, name, start, end, first, last in built:
        axes = [vertices[start+i:end:3] for i in range(3)]
        origin = [min(axis) for axis in axes]
        w, d, h = [max(axis) - low for axis, low in zip(axes, origin)]
        label = ''.join(c for c in name[:256] if c.isprintable()).strip()
        boxes.append(dict(object=str(number), name=label or f"Object {number}",
                          x=origin[0], y=origin[1], w=w, d=d, h=h))
        if meshes:
            if len(data) + _HEADER.size + (end-start)*8 + (last-first)*4 + 5 > OUTPUT_LIMIT_BYTES:
                raise ValueError("mesh output too large")
            data += _HEADER.pack(number, end-start, last-first)
            data += array.array('d', (vertices[i] - origin[i % 3] for i in range(start, end))).tobytes()
            data += array.array('I', (faces[i] - start//3 for i in range(first, last))).tobytes()
    return bytes(data) if meshes else boxes


def valid_boxes(boxes):
    if type(boxes) is not list or len(boxes) > _MAX_MESH_INSTANCES:
        return False
    previous = 0
    for box in boxes:
        if type(box) is not dict or set(box) != {'object', 'name', 'x', 'y', 'w', 'd', 'h'}:
            return False
        key, name = box['object'], box['name']
        if not (type(key) is str and key.isascii() and key.isdigit() and len(key) <= 6
                and previous < int(key) <= _MAX_COMPONENT_VISITS and str(int(key)) == key
                and type(name) is str and 0 < len(name) <= 256 and name.isprintable()):
            return False
        previous = int(key)
        if not all(type(v) in (float, int) and -1e100 <= v <= 1e100 for v in
                   (box['x'], box['y'], box['w'], box['d'], box['h'])) or min(box['w'], box['d'], box['h']) < 0:
            return False
    return True


def decode_geometry(data):
    """Validate compact full-resolution geometry without expanding it into Python lists."""
    result = {}
    offset = total_v = total_t = 0
    view = memoryview(data)
    while offset < len(data):
        number, nv, nt = _HEADER.unpack_from(view, offset)
        offset += _HEADER.size
        total_v += nv
        total_t += nt
        if (not 1 <= number <= _MAX_COMPONENT_VISITS or str(number) in result
                or len(result) >= _MAX_MESH_INSTANCES or not nv or not nt or nv % 3 or nt % 3
                or total_v > 3 * _MAX_EMITTED_VERTICES or total_t > 3 * _MAX_EMITTED_TRIANGLES
                or offset + nv*8 + nt*4 > len(data)):
            raise ValueError("invalid mesh frame")
        vertices = view[offset:offset+nv*8].cast('d')
        offset += nv*8
        triangles = view[offset:offset+nt*4].cast('I')
        offset += nt*4
        if any(not math.isfinite(v) or v < 0 for v in vertices) or max(triangles) >= nv//3:
            raise ValueError("invalid mesh")
        result[str(number)] = vertices, triangles
    return result
