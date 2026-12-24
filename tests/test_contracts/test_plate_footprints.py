import io
import zipfile

import pytest

from modules.models_library import mesh_isolation
from tests.test_contracts.test_cert_B_mesh_isolation import cube, diamond


def part(unit='millimeter', copies=1):
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w") as z:
        build = ''.join(f'<item objectid="7" transform="0 1 0 -1 0 0 0 0 1 {30+i} 10 -9"/>' for i in range(copies))
        z.writestr("3D/3dmodel.model", f"""<model unit="{unit}"
            xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">
            <resources><object id="7" name="Gear &amp; axle"><components>
            <component objectid="1" p:path="/3D/Objects/part.model" transform="2 0 0 0 1 0 0 0 1 3 2 1"/>
            </components></object></resources><build>{build}</build></model>""")
        z.writestr("3D/Objects/part.model", f"""<model unit="{unit}"><resources><object id="1"><mesh><vertices>
            <vertex x="0" y="0" z="0"/><vertex x="2" y="0" z="0"/>
            <vertex x="0" y="12" z="0"/><vertex x="0" y="0" z="5"/></vertices><triangles>
            <triangle v1="0" v2="2" v3="1"/><triangle v1="0" v2="1" v3="3"/>
            <triangle v1="0" v2="3" v3="2"/><triangle v1="1" v2="2" v3="3"/>
            </triangles></mesh></object></resources></model>""")
    return target.getvalue()


@pytest.mark.parametrize("unit,mm", [("micron", .001), ("millimeter", 1), ("centimeter", 10),
                                     ("inch", 25.4), ("foot", 304.8), ("meter", 1000)])
def test_transformed_components_per_build_item(tmp_path, unit, mm):
    path = tmp_path / "project.3mf"
    path.write_bytes(part(unit, 2))
    boxes = mesh_isolation.analyze_blocking(path, mode="footprints").footprints
    assert [b["object"] for b in boxes] == ["1", "2"]
    for i, box in enumerate(boxes):
        assert box["name"] == "Gear & axle"
        assert [box[k] for k in "xywdh"] == pytest.approx([(16+i)*mm, 13*mm, 12*mm, 4*mm, 5*mm])


def test_default_unit_empty_and_budget(tmp_path):
    normal = cube(tmp_path / "cube.3mf")
    assert mesh_isolation.analyze_blocking(normal, mode="footprints").footprints[0]["w"] == 10
    empty = tmp_path / "empty.3mf"
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("Metadata/plate_1.gcode", "G28")
    assert mesh_isolation.analyze_blocking(empty, mode="footprints").footprints == []
    deep = diamond(tmp_path / "deep.3mf", levels=18, triangles=1)
    for mode in ("footprints", "planmesh"):
        result = mesh_isolation.analyze_blocking(deep, mode=mode)
        assert result.status == "failed" and result.footprints is None and result.plan_meshes is None


def test_build_item_in_relative_part_converts_before_translation(tmp_path):
    path = tmp_path / "relative.3mf"
    with zipfile.ZipFile(io.BytesIO(part())) as source, zipfile.ZipFile(path, "w") as package:
        package.writestr("3D/3dmodel.model", """<model unit="inch"
            xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06"><resources/><build>
            <item p:path="Objects/part.model" objectid="1" transform="1 0 0 0 1 0 0 0 1 2 0 0"/>
            </build></model>""")
        package.writestr("3D/Objects/part.model", source.read("3D/Objects/part.model"))
    box, = mesh_isolation.analyze_blocking(path, mode="footprints").footprints
    assert [box[k] for k in "xywdh"] == pytest.approx([50.8, 0, 2, 12, 5])


def test_printable_parts_and_object_names(tmp_path):
    path = tmp_path / "parts.3mf"
    kinds = ["normal_part", "negative_part", "modifier_part", "support_blocker", "support_enforcer"]
    parts = ''.join(f'<part id="{i}" subtype="{kind}"/>' for i, kind in enumerate(kinds, 1))
    components = ''.join(f'<component objectid="{i}" path="/3D/Objects/part.model" '
                         f'transform="1 0 0 0 1 0 0 0 1 {i*10} 0 0"/>' for i in range(1, 7))
    with zipfile.ZipFile(io.BytesIO(part())) as source:
        mesh = source.read("3D/Objects/part.model").decode().split("<mesh>")[1].split("</mesh>")[0]
    resources = ''.join(f'<object id="{i}"><mesh>{mesh}</mesh></object>' for i in range(1, 6))
    with zipfile.ZipFile(path, "w") as package:
        package.writestr("3D/Objects/part.model", f"""<model><resources>{resources}
            <object id="6" type="support"><mesh>{mesh}</mesh></object></resources></model>""")
        package.writestr("3D/3dmodel.model", f"""<model><resources>
            <object id="7" type="model" name="Core"><components>{components}</components></object>
            <object id="8"><components><component objectid="1" path="/3D/Objects/part.model"/></components></object>
            <object id="9" type="other"><mesh>{mesh}</mesh></object>
            <object id="10"><mesh>{mesh}</mesh></object></resources>
            <build><item objectid="7"/><item objectid="8"/><item objectid="9"/><item objectid="10"/></build></model>""")
        package.writestr("Metadata/model_settings.config", f"""<config>
            <object id="7"><metadata key="name" value="Gear&#10;{'x'*300}"/>{parts}</object>
            <object id="8"><part id="1" subtype="negative_part"/></object></config>""")
    first, last = mesh_isolation.analyze_blocking(path, mode="footprints").footprints
    assert first["object"] == "1" and first["x"] == 10 and first["w"] == 2
    assert first["name"].startswith("Gearx") and first["name"].isprintable() and len(first["name"]) <= 256
    assert (last["object"], last["name"]) == ("4", "Object 4")
    meshes = mesh_isolation.analyze_blocking(path, mode="planmesh").plan_meshes
    assert set(meshes) == {"1", "4"}
    vertices, triangles = meshes["1"]
    assert len(vertices) == len(triangles) == 12 and max(vertices[::3]) == 2


def test_excluded_part_id_is_local_to_build_object(tmp_path):
    path = tmp_path / "nested.3mf"
    with zipfile.ZipFile(io.BytesIO(part())) as source, zipfile.ZipFile(path, "w") as package:
        package.writestr("3D/3dmodel.model", """<model><resources><object id="7"><components>
            <component objectid="1" path="/3D/modifier.model" transform="1 0 0 0 1 0 0 0 1 100 0 0"/>
            <component objectid="2" path="/3D/assembly.model"/>
            </components></object></resources><build><item objectid="7"/></build></model>""")
        package.writestr("3D/assembly.model", """<model><resources><object id="2"><components>
            <component objectid="1" path="/3D/Objects/part.model"/>
            </components></object></resources></model>""")
        for name in ("3D/modifier.model", "3D/Objects/part.model"):
            package.writestr(name, source.read("3D/Objects/part.model"))
        package.writestr("Metadata/model_settings.config", """<config><object id="7">
            <part id="1" subtype="modifier_part"/><part id="2" subtype="normal_part"/></object></config>""")
    box, = mesh_isolation.analyze_blocking(path, mode="footprints").footprints
    assert [box[k] for k in "xywdh"] == [0, 0, 2, 12, 5]


@pytest.mark.parametrize("settings", [
    '<config><object id="7"><part id="1" subtype="negative_part"/>',
    '<unrelated><object id="7"><metadata key="name" value="Wrong"/>'
    '<part id="1" subtype="negative_part"/></object></unrelated>',
])
def test_invalid_settings_use_core_model(tmp_path, settings):
    path = tmp_path / "unreadable.3mf"
    path.write_bytes(part())
    with zipfile.ZipFile(path, "a") as package:
        package.writestr("Metadata/model_settings.config", settings)
    box, = mesh_isolation.analyze_blocking(path, mode="footprints").footprints
    assert box["name"] == "Gear & axle" and box["w"] == 12
