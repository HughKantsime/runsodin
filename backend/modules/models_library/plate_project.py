"""Write a geometry-only 3MF. Only validated numeric arrays cross from the reader."""
import io
import zipfile
from xml.sax.saxutils import quoteattr

from fastapi import HTTPException

from core.print_payload_snapshot import PayloadChanged, stage_payload
from modules.models_library.mesh_isolation import analyze_blocking
from modules.models_library.plate_plans import DELETED, REFUSED, inspect_file
from modules.models_library.threemf_parser import (
    _CORE_NS, _MAX_MODEL_PART_BYTES, _MAX_EMITTED_TRIANGLES, _MAX_EMITTED_VERTICES,
)

_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
</Types>"""
_RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>"""


def item_key(item):
    return f"{item['print_file_id']}:{item['object']}"


def _project(plan, plate, sources):
    output = io.BytesIO()
    ids = {}
    if any(row is None for row in sources.values()):
        raise HTTPException(409, DELETED)
    keys = {p["key"] for p in plate["placements"]}
    total_vertices = total_faces = 0
    size = 0

    def write(value):
        nonlocal size
        data = value.encode()
        size += len(data)
        if size > _MAX_MODEL_PART_BYTES:
            raise HTTPException(422, REFUSED)
        model.write(data)

    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', _TYPES)
        archive.writestr('_rels/.rels', _RELS)
        with archive.open('3D/3dmodel.model', 'w') as model:
            write(f'<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xmlns="{_CORE_NS}"><resources>')
            for file_id, row in sources.items():
                items = [i for i in plan["items"] if i["print_file_id"] == file_id]
                digest = items[0]["payload_sha256"]
                if row.file_hash != digest:
                    raise PayloadChanged()
                selected = [i for i in items if item_key(i) in keys]
                with stage_payload(row.stored_path, digest) as snapshot:
                    if not selected:
                        continue
                    meshes = analyze_blocking(snapshot.path, mode="planmesh").plan_meshes
                for item in selected:
                    if not meshes or item["object"] not in meshes:
                        raise HTTPException(422, REFUSED)
                    vertices, faces = meshes[item["object"]]
                    key = item_key(item)
                    total_vertices += len(vertices)//3
                    total_faces += len(faces)//3
                    if total_vertices > _MAX_EMITTED_VERTICES or total_faces > _MAX_EMITTED_TRIANGLES:
                        raise HTTPException(422, REFUSED)
                    ids[key] = len(ids) + 1
                    write(f'<object id="{ids[key]}" type="model" name={quoteattr(item["name"])}><mesh><vertices>')
                    for x, y, z in zip(*[iter(vertices)] * 3):
                        write(f'<vertex x="{x}" y="{y}" z="{z}"/>')
                    write('</vertices><triangles>')
                    for a, b, c in zip(*[iter(faces)] * 3):
                        write(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>')
                    write('</triangles></mesh></object>')
                del meshes, vertices, faces
            write('</resources><build>')
            for p in plate["placements"]:
                # Meshes are normalized to the origin. +90° maps (x,y) to (-y,x).
                rotation = '0 1 0 -1 0 0 0 0 1' if p["rotated"] else '1 0 0 0 1 0 0 0 1'
                x = p["x"] + (p["w"] if p["rotated"] else 0)
                write(f'<item objectid="{ids[p["key"]]}" transform="{rotation} {x} {p["y"]} 0"/>')
            write('</build></model>')
    return output.getvalue()


def project(plan, plate, sources):
    return inspect_file(_project, plan, plate, sources)
