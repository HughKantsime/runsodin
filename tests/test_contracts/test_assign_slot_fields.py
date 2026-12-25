"""A spool assignment completes the slot even where a separate edit is forbidden."""
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_spool_rfid_identity import (
    identity_engine, inventory, postgres_server, seed, sync,
)
from tests.test_contracts.test_tray_identity import FIXTURES, USER

SLOTS = '/printers/1/slots'
PAYLOAD = dict(assigned_spool_id=56, color='Bambu Lab PLA Matte', color_hex='1234AB', filament_type='PLA')
OLD = datetime(2001, 1, 1)


@pytest.fixture
def client(inventory):
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.inventory.routes.filament_slots import router
    from modules.printers.routes_crud import router as printers

    app = FastAPI()
    app.include_router(router)
    app.include_router(printers)

    def database():
        with Session(inventory) as db:
            yield db

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: dict(USER, role='operator')
    with TestClient(app) as api:
        yield api


def manual_slot(inventory, filament_type='ABS'):
    from modules.printers.models import FilamentSlot
    with Session(inventory) as db:
        db.add(FilamentSlot(printer_id=1, slot_number=1, filament_type=filament_type,
                            color='Old', color_hex='FFFFFF', loaded_at=OLD))
        db.commit()


def assign(client, number=1):
    result = client.post(f'{SLOTS}/{number}/assign', params=dict(spool_id=56, confirmed=True))
    assert result.status_code == 200, result.text


def slot_row(inventory, number):
    from modules.printers.models import FilamentSlot
    table = FilamentSlot.__table__
    with inventory.connect() as c:
        return dict(c.execute(table.select().where(table.c.printer_id == 1,
                                                   table.c.slot_number == number)).mappings().one())


@pytest.mark.parametrize('sync', ['monitor'], indirect=True)
@pytest.mark.parametrize('case', ['manual', 'ams', 'no-material'])
def test_assign_matches_patch_alone(client, inventory, sync, case):
    from modules.printers.models import FilamentSlot

    payload = PAYLOAD.copy()
    if case == 'ams':
        sync(FIXTURES['tagless'])
    else:
        manual_slot(inventory)
    if case == 'no-material':
        payload.pop('filament_type')
        payload['color_hex'] = None
    twin = slot_row(inventory, 1)
    twin.pop('id')
    seed(inventory, color_hex=payload['color_hex'], sealed=False)
    with inventory.begin() as c:
        if case == 'no-material':
            c.execute(text('UPDATE filament_library SET material=NULL WHERE id=1'))
        c.execute(text('UPDATE filament_slots SET loaded_at=:old'), dict(old=OLD))
        c.execute(FilamentSlot.__table__.insert().values({**twin, 'slot_number': 2, 'loaded_at': OLD}))

    patched = client.patch(SLOTS + '/1', json=payload)
    assert patched.status_code == 200, patched.text
    # Moving the same spool to slot 2 releases slot 1, so snapshot it first.
    expected = slot_row(inventory, 1)
    assign(client, 2)
    actual = slot_row(inventory, 2)
    assert actual.pop('spool_confirmed') is True
    expected.pop('spool_confirmed')
    for row in (expected, actual):
        assert row['color'] == 'Bambu Lab PLA Matte'
        assert row['color_hex'] == (None if case == 'no-material' else '1234AB')
        assert row['filament_type'] == ('ABS' if case == 'no-material' else 'PLA')
        assert row.pop('edited_at') is not None
        assert row.pop('loaded_at') > OLD
        row.pop('id')
        row.pop('slot_number')
    assert actual == expected


def seed_material(inventory, material):
    seed(inventory, color_hex=PAYLOAD['color_hex'])
    with inventory.begin() as c:
        c.execute(text('UPDATE filament_library SET material=:material WHERE id=1'), dict(material=material))


@pytest.mark.parametrize('material,expected', [
    ('House Blend 17', 'PLA'), ('empty', 'PLA'), ('Unknown', 'PLA'), ('  ', 'PLA'),
    ('OTHER', 'OTHER'), ('  Other  ', 'OTHER'),
])
def test_assign_preserves_type_unless_other_is_explicit(client, inventory, material, expected):
    manual_slot(inventory, filament_type='PLA')
    seed_material(inventory, material)
    assign(client)
    row = slot_row(inventory, 1)
    assert row['filament_type'] == expected
    assert row['color'] == 'Bambu Lab PLA Matte'
    assert row['color_hex'] == '1234AB'
    assert row['loaded_at'] > OLD
    assert row['edited_at'] is not None


@pytest.mark.parametrize('material,expected', [
    ('PLA-S', 'PLA_SUPPORT'), ('PLA-CF', 'PLA_CF'), ('PLA+', 'PLA'),
])
def test_assign_maps_material_labels_rejected_by_patch(client, inventory, material, expected):
    manual_slot(inventory)
    seed_material(inventory, material)
    assign(client)
    assert slot_row(inventory, 1)['filament_type'] == expected
    patched = client.patch(SLOTS + '/1', json=dict(PAYLOAD, filament_type=material))
    assert patched.status_code == 422, patched.text
    assert patched.json()['detail'][0]['loc'] == ['body', 'filament_type']


def test_shared_printer_assigns_without_edit_access(client, inventory):
    manual_slot(inventory)
    seed(inventory, color_hex=PAYLOAD['color_hex'])
    with inventory.begin() as c:
        c.execute(text('UPDATE printers SET shared=true, org_id=2 WHERE id=1'))
    assign(client)
    assert client.patch(SLOTS + '/1', json=PAYLOAD).status_code == 404
    row = slot_row(inventory, 1)
    assert row['spool_confirmed']
    assert {key: row[key] for key in PAYLOAD} == PAYLOAD


def test_own_printer_slot_response_is_complete_after_assign(client, inventory):
    manual_slot(inventory)
    seed(inventory, color=None)
    with inventory.begin() as c:
        c.execute(text("UPDATE filament_library SET material='PET-CF', color_hex='1234AB' WHERE id=1"))
    assign(client)
    before = client.get(SLOTS)
    assert before.status_code == 200
    patched = client.patch(SLOTS + '/1', json=dict(PAYLOAD, filament_type='PET-CF'))
    assert patched.status_code == 200, patched.text
    after = client.get(SLOTS)
    assert after.status_code == 200
    first, second = before.json()[0], after.json()[0]
    for row in (first, second):
        assert row.pop('loaded_at')
        assert row.pop('edited_at')
    assert first == second
    assert first['filament_type'] == 'PET_CF'
