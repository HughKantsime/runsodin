"""Owned SQLite/PostgreSQL contracts; printer acquisition is substituted, no credentials."""
import json
import shutil
import subprocess
import time
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from core.schema import bootstrap_database


@pytest.fixture(scope='module')
def postgres_server(tmp_path_factory):
    """An owned trust-auth container. Never discover a configured database/password."""
    if not shutil.which('docker'):
        pytest.skip('Docker unavailable for disposable PostgreSQL')
    config = tmp_path_factory.mktemp('docker-empty-config')
    def docker(*args):
        return subprocess.run(['docker', '--config', str(config), *args], capture_output=True, text=True, timeout=60)
    if docker('info').returncode:
        pytest.skip('Docker unavailable for disposable PostgreSQL')
    name = 'odin-spoolid-test-' + uuid.uuid4().hex[:10]
    started = docker('run', '--pull=never', '-d', '--name', name, '-e', 'POSTGRES_HOST_AUTH_METHOD=trust',
                     '-p', '127.0.0.1::5432', '--tmpfs', '/var/lib/postgresql/data', 'postgres@sha256:1d5b02d3a9941fbd52437db4107f8c52d6297dac553ca1e5c299ebb3756b4857')  # PostgreSQL 16.16 (Alpine); read from the image by Dev on 2026-11-20.
    if started.returncode:
        pytest.skip('Pinned local PostgreSQL image unavailable; no registry credentials used')
    try:
        for _ in range(100):
            if docker('exec', name, 'pg_isready', '-U', 'postgres', '-h', '127.0.0.1').returncode == 0:
                break
            time.sleep(.1)
        port = docker('port', name, '5432/tcp').stdout.strip().rsplit(':', 1)[-1]
        # Bootstrap once; each test clones the template (a full bootstrap per
        # test made this module outlast the contract batch timeout).
        assert docker('exec', name, 'createdb', '-U', 'postgres', 'spool_template').returncode == 0
        template = create_engine('postgresql+psycopg://postgres@127.0.0.1:' + port + '/spool_template', connect_args={'passfile': '/dev/null'})
        bootstrap_database(template)
        template.dispose()
        yield docker, name, port
    finally:
        docker('rm', '-f', name)


@pytest.fixture(params=['sqlite', 'postgresql'])
def identity_engine(request, tmp_path, monkeypatch):
    if request.param == 'sqlite':
        engine = create_engine('sqlite:///' + str(tmp_path/'identity.db'))
        bootstrap_database(engine)
    else:
        docker, container, port = request.getfixturevalue('postgres_server')
        database = 'spool_' + uuid.uuid4().hex
        assert docker('exec', container, 'createdb', '-U', 'postgres', '-T', 'spool_template', database).returncode == 0
        for key in ('PGPASSWORD', 'PGSERVICE', 'PGSERVICEFILE', 'DATABASE_PASSWORD_FILE'):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv('PGPASSFILE', '/dev/null')
        engine = create_engine('postgresql+psycopg://postgres@127.0.0.1:' + port + '/' + database)
    yield engine
    engine.dispose()
    if request.param == 'postgresql':
        # Forced so a lingering connection cannot keep ~200 schemas on the tmpfs.
        dropped = docker('exec', container, 'dropdb', '--force', '-U', 'postgres', database)
        assert dropped.returncode == 0, dropped.stderr


@pytest.fixture
def inventory(identity_engine):
    with identity_engine.begin() as c:
        c.execute(text("INSERT INTO printers(id,name,api_type,api_host,api_key,org_id) VALUES(1,'X1C','bambu','127.0.0.1','fixture',1),(2,'A1','bambu','127.0.0.1','fixture',1),(3,'Foreign','bambu','127.0.0.1','fixture',2)"))
        c.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(1,'Bambu Lab','PLA Matte','PLA'),(2,'Other','PLA Matte','PLA'),(3,'Bambu Lab','PLA Basic','PLA'),(4,'Bambu Lab','PLA Matte','PETG')"))
        c.execute(text("UPDATE printers SET model='X1C',machine_type='X1C' WHERE id=1"))
        c.execute(text("UPDATE printers SET model='A1',machine_type='A1' WHERE id=2"))
        advance_sequences(c, 'printers', 'filament_library')
    return identity_engine


def advance_sequences(c, *tables):
    """Explicit-id fixture rows do not move PostgreSQL sequences; real inserts do.

    Without this a PostgreSQL row created after a seed gets id 1, so it looks older
    than the seeded record (unlike SQLite and production) and can collide with it.
    """
    if c.dialect.name != 'postgresql':
        return
    for table in tables:
        c.execute(text(f"SELECT setval(pg_get_serial_sequence('{table}','id'), "
                       f"(SELECT COALESCE(MAX(id),0)+1 FROM {table}), false)"))


def seed(engine, spool_id=56, color='Nardo Gray', org=1, filament=1, sealed=True, tag=None, tray_uuid=None, location=None, color_hex=None):
    from modules.inventory.receiving import seal_key
    with engine.begin() as c:
        c.execute(text('''INSERT INTO spools(id,filament_id,color_name,color_hex,org_id,initial_weight_g,remaining_weight_g,
            rfid_tag,tray_uuid,location_printer_id,location_slot,status) VALUES(:id,:filament,:color,:color_hex,:org,1000,1000,:tag,:uuid,:location,:slot,'active')'''),
            dict(id=spool_id, filament=filament, color=color, color_hex=color_hex, org=org, tag=tag, uuid=tray_uuid, location=location, slot=1 if location else None))
        if sealed:
            c.execute(text('INSERT INTO system_config(key,value) VALUES(:key,:value)'), dict(key=seal_key(spool_id), value=json.dumps(True)))
        advance_sequences(c, 'spools')


def report(**changes):
    return {'id':'0', 'tray_type':'PLA', 'tray_sub_brands':'PLA Matte', 'tray_color':'9F9F9FFF',
            'tag_uid':'1111111111111111', 'tray_uuid':'a'*32, 'tray_id_name':'A01-D0', 'remain':95, **changes}


@pytest.fixture(params=['api', 'monitor'])
def sync(request, inventory, monkeypatch):
    from modules.printers import routes_ams
    from modules.printers.telemetry.bambu import session, broker_policy
    from modules.printers.telemetry import feature_flag
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    from modules.printers.monitors.ams_inventory import sync_ams_inventory
    from core.db_utils import _ConnectionAdapter
    monkeypatch.setattr(routes_ams, 'ensure_local_filaments', lambda _: None)
    monkeypatch.setattr(routes_ams, 'get_spoolman_url', lambda _: None)
    monkeypatch.setattr(routes_ams.crypto, 'decrypt', lambda _: 'fixture|fixture')
    monkeypatch.setattr(feature_flag, 'is_v2_enabled', lambda: True)
    monkeypatch.setattr(broker_policy, 'resolve_bambu_broker_config', lambda *a, **kw: SimpleNamespace(host='127.0.0.1', port=1883, use_tls=False))
    user = dict(id=1, role='admin', group_id=1, org_id=1, is_superadmin=False)
    def send(tray=None, printer=1, trays=None, *, h3c=False):
        units = [{'id':'32' if h3c else '0', 'tray':trays if trays is not None else [tray or report()]}]
        if request.param == 'monitor':
            raw = inventory.raw_connection()
            conn = _ConnectionAdapter(raw, inventory.dialect.name == 'postgresql')
            try:
                result = sync_ams_inventory(conn, printer, units, h3c=h3c)
                conn.commit()
                return result
            except Exception:
                conn.rollback()
                raise
            finally:
                raw.close()
        section = BambuPrintSection.model_validate({'ams':{'ams':units}})
        monkeypatch.setattr(session, 'read_status_once', lambda *a, **kw: SimpleNamespace(success=True, section=section))
        with Session(inventory) as db:
            return routes_ams.sync_ams_state(printer, current_user=user, db=db)
    send.path = request.param
    return send


def rows(engine, sql):
    with engine.connect() as c:
        return c.execute(text(sql)).all()


def test_bind_lowest_id_clear_seal_audit_and_keep_other(inventory, sync):
    seed(inventory, 57)
    seed(inventory, 56, color='nArDo gRaY')
    sync()
    assert rows(inventory, 'SELECT id,tray_uuid,color_hex,remaining_weight_g,location_printer_id,location_slot FROM spools ORDER BY id') == [(56,'a'*32,'9F9F9F',950,1,1),(57,None,None,1000,None,None)]
    assert rows(inventory, 'SELECT key FROM system_config ORDER BY key') == [('inventory.rfid_binding.56',), ('inventory.sealed.57',)]
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(56,)]
    event = rows(inventory, "SELECT action,details FROM audit_logs WHERE action='inventory.rfid_bound'")[0]
    detail = json.loads(event[1]) if isinstance(event[1], str) else event[1]
    assert detail.pop('sealed_before')['storage_location'] is None
    assert detail.pop('bound_tag') == report()['tag_uid']
    assert detail.pop('reported_color_name') == 'Nardo Gray'
    assert detail.pop('reported_color_hex') == '9F9F9F'
    assert detail == dict(_writer='system', matched_by='color_name', spool_id=56, tray_uuid='a'*32, printer_id=1, slot=1, candidates=2)


def mark_existing_spool(inventory):
    from modules.inventory.routes._helpers import SpoolCreate
    from modules.inventory.routes.spools import create_spool
    from modules.inventory.routes.stock import seal_spool
    user = dict(id=1, role='operator', group_id=1)
    with Session(inventory) as db:
        spool_id = create_spool(SpoolCreate(filament_id=1, color_name='Nardo Gray'), user, db)['id']
        assert seal_spool(spool_id, user, db) == {'sealed': True}
    return spool_id


def test_mark_existing_spool_then_bind_unknown_rfid(inventory, sync):
    spool_id = mark_existing_spool(inventory)
    sync()
    assert rows(inventory, 'SELECT id,rfid_tag FROM spools') == [(spool_id, '1111111111111111')]
    assert rows(inventory, "SELECT entity_id FROM audit_logs WHERE action='inventory.rfid_bound'") == [(spool_id,)]
    assert rows(inventory, "SELECT key FROM system_config WHERE key LIKE 'inventory.sealed.%'") == []


@pytest.mark.parametrize('color,remaining', [('Nardo Gray', 990), ('Nardo Gray', None), ('  ', 1000)])
def test_stale_seal_ineligible_for_unknown_rfid(inventory, sync, color, remaining):
    seed(inventory, color=color)
    with inventory.begin() as c:
        c.execute(text('UPDATE spools SET remaining_weight_g=:weight WHERE id=56'), {'weight': remaining})
    sync(report(tray_id_name='unknown'))
    assert rows(inventory, 'SELECT tray_uuid FROM spools WHERE id=56') == [(None,)]
    events = rows(inventory, "SELECT details FROM audit_logs WHERE action='inventory.rfid_created'")
    assert len(events) == 1
    details = json.loads(events[0][0]) if isinstance(events[0][0], str) else events[0][0]
    assert 'possible_duplicate_spool_ids' not in details


def test_unknown_creates_and_repeats_once(inventory, sync):
    sync()
    sync()
    assert rows(inventory, 'SELECT tray_uuid,rfid_tag,remaining_weight_g FROM spools') == [('a'*32,'1111111111111111',950)]
    assert rows(inventory, "SELECT action FROM audit_logs WHERE action LIKE 'inventory.rfid_%'") == [('inventory.rfid_created',)]


def test_uuid_moves_to_other_printer_with_second_tag(inventory, sync):
    seed(inventory)
    sync()
    sync(report(tag_uid='2222222222222222', remain=25), printer=2)
    assert rows(inventory, 'SELECT id,location_printer_id,location_slot,remaining_weight_g FROM spools') == [(56,2,1,950)]
    assert rows(inventory, 'SELECT printer_id,assigned_spool_id FROM filament_slots ORDER BY printer_id') == [(1,None),(2,56)]


def test_tag_fallback_backfills_and_second_tag_resolves(inventory, sync):
    seed(inventory, sealed=False, tag='1111111111111111')
    sync()
    sync(report(tag_uid='2222222222222222', remain=50))
    assert rows(inventory, 'SELECT id,tray_uuid,remaining_weight_g FROM spools') == [(56,'a'*32,500)]


@pytest.mark.parametrize('tag,uuid_value', [('', ''), ('0'*16, '0'*32), ('   ', None), (None,'000')])
def test_blank_zero_never_bind_or_create(inventory, sync, tag, uuid_value):
    seed(inventory)
    sync(report(tag_uid=tag, tray_uuid=uuid_value))
    assert rows(inventory, 'SELECT id,tray_uuid,rfid_tag,remaining_weight_g FROM spools') == [(56,None,None,1000)]
    assert rows(inventory, "SELECT action FROM audit_logs WHERE action LIKE 'inventory.rfid_%'") == []
    assert rows(inventory, 'SELECT key FROM system_config') == [('inventory.sealed.56',)]


@pytest.mark.parametrize('changes', [dict(org=2), dict(tag='other'), dict(tray_uuid='b'*32), dict(location=2), dict(sealed=False), dict(filament=2), dict(filament=3), dict(filament=4)])
def test_ineligible_sealed_records_never_bound(inventory, sync, changes):
    seed(inventory, **changes)
    sync()
    assert rows(inventory, 'SELECT count(*) FROM spools') == [(2,)]
    assert rows(inventory, "SELECT entity_id FROM audit_logs WHERE action='inventory.rfid_created'")[0][0] != 56


def test_slot_association_excludes_stale_seal(inventory, sync):
    seed(inventory)
    with inventory.begin() as c:
        c.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,assigned_spool_id) VALUES(2,1,'PLA',56)"))
    sync()
    assert rows(inventory, 'SELECT count(*) FROM spools') == [(2,)]
    assert rows(inventory, 'SELECT key FROM system_config') == [('inventory.sealed.56',)]


@pytest.mark.parametrize('tie', [False, True])
def test_unknown_name_matches_exact_hex_before_color_names(inventory, sync, tie):
    # The unnamed roll can inherit its library colour.
    with inventory.begin() as c:
        c.execute(text("UPDATE filament_library SET color_hex='9f9f9f' WHERE id=1"))
    seed(inventory, 56, color='Dark', color_hex='000001')
    seed(inventory, 58, color=None)
    seed(inventory, 57, color=None, color_hex='9F9F9F' if tie else '000002')
    sync(report(tray_id_name='uncatalogued'))
    winner = 57 if tie else 58
    assert rows(inventory, 'SELECT id FROM spools ORDER BY id') == [(56,), (57,), (58,)]
    assert rows(inventory, 'SELECT id FROM spools WHERE rfid_tag IS NOT NULL') == [(winner,)]
    assert rows(inventory, f"SELECT key FROM system_config WHERE key='inventory.sealed.{winner}'") == []
    [(audit,)] = rows(inventory, "SELECT details FROM audit_logs WHERE action='inventory.rfid_bound'")
    details = json.loads(audit) if isinstance(audit, str) else audit
    assert (details['matched_by'], details['candidates']) == ('color_hex', 2 if tie else 1)


def test_named_roll_without_hex_does_not_match_its_library_color(inventory, sync):
    with inventory.begin() as c:
        c.execute(text("UPDATE filament_library SET color_hex='9F9F9F' WHERE id=1"))
    seed(inventory, 56, color='Ivory White')
    seed(inventory, 57, color='Black', color_hex='000000')
    sync(report(tray_id_name='unknown'))
    assert rows(inventory, 'SELECT id FROM spools WHERE rfid_tag IS NOT NULL') == [(58,)]
    assert rows(inventory, "SELECT key FROM system_config WHERE key LIKE 'inventory.sealed.%' ORDER BY key") == [
        ('inventory.sealed.56',), ('inventory.sealed.57',)]


@pytest.mark.parametrize('sku', ['unknown', 'A01-D0'])
def test_no_color_evidence_leaves_sealed_record_unbound(inventory, sync, sku):
    seed(inventory, color=None)
    sync(report(tray_id_name=sku))
    [(audit,)] = rows(inventory, "SELECT details FROM audit_logs WHERE action='inventory.rfid_created'")
    details = json.loads(audit) if isinstance(audit, str) else audit
    if sku == 'unknown':
        assert details['possible_duplicate_spool_ids'] == details['possible_sealed_spool_ids'] == [56]
    else:
        assert not {'possible_duplicate', 'possible_duplicate_spool_ids', 'possible_sealed_spool_ids'} & details.keys()
    assert rows(inventory, "SELECT rfid_tag FROM spools WHERE id=56") == [(None,)]
    assert rows(inventory, 'SELECT count(*) FROM spools') == [(2,)]


def test_partial_roll_duplicate_list_prefers_exact_hex_matches(inventory, sync):
    seed(inventory, 56, color=None)
    seed(inventory, 57, color='Grey', color_hex='9F9F9F')
    sync(report(tray_id_name='unknown', remain=60))
    [(audit,)] = rows(inventory, "SELECT details FROM audit_logs WHERE action='inventory.rfid_created'")
    details = json.loads(audit) if isinstance(audit, str) else audit
    assert details['possible_duplicate_spool_ids'] == details['possible_sealed_spool_ids'] == [57]


def test_color_fallback_one_color_and_ambiguity_audit(inventory, sync):
    seed(inventory, 56)
    seed(inventory, 57)
    sync(report(tray_id_name='unknown'))
    assert rows(inventory, 'SELECT id FROM spools WHERE tray_uuid IS NOT NULL') == [(56,)]
    [(audit,)] = rows(inventory, "SELECT details FROM audit_logs WHERE action='inventory.rfid_bound'")
    assert (json.loads(audit) if isinstance(audit, str) else audit)['matched_by'] == 'color_name'
    seed(inventory, 58, color='Ivory White', color_hex='ffffff')
    sync(report(tray_id_name='unknown', tray_uuid='b'*32, tag_uid='2222222222222222'))
    created = rows(inventory, "SELECT details FROM audit_logs WHERE action='inventory.rfid_created'")[0][0]
    detail = json.loads(created) if isinstance(created, str) else created
    assert detail['possible_duplicate'] is True
    assert detail['possible_duplicate_spool_ids'] == [57,58]


@pytest.mark.parametrize('printer_type,balance', [('bambu', (None, None)), ('moonraker', (1000, 100))])
def test_manual_sealed_matches_http(inventory, printer_type, balance):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.inventory.routes.filament_slots import router
    from modules.printers.routes_crud import router as printer_router

    seed(inventory, 56, filament=2, color='Ocean', color_hex='abcdef')
    seed(inventory, 57, filament=2, org=2, color_hex='abcdef')
    seed(inventory, 58, filament=2, color_hex='abcdee')
    seed(inventory, 59, filament=4, color_hex='abcdef')
    seed(inventory, 60, filament=2, tag='other', color_hex='abcdef')
    seed(inventory, 61, filament=2, color_hex='abcdef')
    seed(inventory, 62, filament=2, color_hex='abcdef')
    seed(inventory, 63, filament=2, color_hex='abcdef')
    seed(inventory, 64, filament=2, org=None, color_hex='abcdef')
    seed(inventory, 65, filament=2, sealed=False, color_hex='abcdef')
    seed(inventory, 66, filament=2, color='Ivory White')
    with inventory.begin() as c:
        c.execute(text('UPDATE printers SET api_type=:kind WHERE id=1'), {'kind': printer_type})
        c.execute(text("UPDATE filament_library SET color_hex='ABCDEF'"))
        c.execute(text("UPDATE spools SET storage_location='Shelf A' WHERE id=56"))
        c.execute(text("UPDATE spools SET status='archived' WHERE id=61"))
        c.execute(text("UPDATE spools SET remaining_weight_g=700 WHERE id=62"))
        c.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,color_hex,assigned_spool_id) "
                       "VALUES(1,1,'PLA','#abcdef',NULL),(1,2,'empty',NULL,NULL),(1,3,'PLA',NULL,63)"))
    app = FastAPI()
    app.include_router(router, prefix='/api')
    app.include_router(printer_router, prefix='/api')
    actor = dict(id=1, role='operator', group_id=1)
    app.dependency_overrides[get_current_user] = lambda: actor
    def database():
        with Session(inventory) as db:
            yield db
    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        slots = '/api/printers/1/slots'
        result = client.get(slots + '/1/sealed-matches')
        assert result.status_code == 200, result.text
        assert [s['id'] for s in result.json()] == [56, 64]
        assert result.json()[0] == dict(id=56, filament_brand='Other', filament_name='PLA Matte',
            filament_material='PLA', filament_color_hex='abcdef', color_name='Ocean', storage_location='Shelf A')
        assert client.get(slots + '/2/sealed-matches').json() == []
        assert [s['id'] for s in client.get(slots + '/3/sealed-matches').json()] == [56, 58, 64, 66]
        assert client.get('/api/printers/3/slots/1/sealed-matches').status_code == 404
        actor['role'] = 'viewer'
        assert client.get(slots + '/1/sealed-matches').status_code == 403
        actor['role'] = 'operator'
        assert client.post(slots + '/1/assign?spool_id=56').status_code == 200
        saved = client.patch(slots + '/1', json=dict(assigned_spool_id=56, color='Other PLA Matte',
                                                     filament_type='PLA', color_hex='abcdef'))
        assert saved.status_code == 200, saved.text
        assert (saved.json()['remaining_weight'], saved.json()['remaining']) == balance
        assert [s['id'] for s in client.get(slots + '/1/sealed-matches').json()] == [64]
    assert rows(inventory, 'SELECT rfid_tag,tray_uuid,location_slot FROM spools WHERE id=56') == [(None,None,1)]
    assert rows(inventory, "SELECT key FROM system_config WHERE key='inventory.sealed.56'") == []


@pytest.mark.parametrize('cols,expected', [([], [56, 57]), (['abcdefFF'], [57])])
def test_manual_matches_use_reported_color_even_with_placeholder(inventory, sync, cols, expected):
    from modules.inventory.routes.filament_slots import get_sealed_matches
    seed(inventory, 56, filament=2, color_hex='000000')
    seed(inventory, 57, filament=2, color_hex='ABCDEF')
    sync(report(tag_uid='', tray_uuid='', tray_color='00000000', cols=cols))
    with Session(inventory) as db:
        matches = get_sealed_matches(1, 1, dict(role='operator', group_id=1), db)
    assert [s['id'] for s in matches] == expected


def test_sealed_matches_use_each_slots_reported_color(inventory, sync):
    from modules.inventory.routes.filament_slots import get_sealed_matches
    seed(inventory, 56, filament=2, color_hex='123456')
    seed(inventory, 57, filament=2, color_hex='ABCDEF')
    sync(trays=[report(id='0', tag_uid='', tray_uuid='', tray_color='123456FF'),
                report(id='1', tag_uid='', tray_uuid='', tray_color='ABCDEFFF')])

    observations = rows(inventory, 'SELECT slot_number,tray_observation FROM filament_slots WHERE printer_id=1')
    assert {slot: json.loads(state)['reported_color_hex'] for slot, state in observations} == {
        1: '123456', 2: 'ABCDEF'}
    with Session(inventory) as db:
        matches = get_sealed_matches(1, 1, dict(role='operator', group_id=1), db)
    assert [spool['id'] for spool in matches] == [56]


def test_known_catalog_color_mismatch_does_not_fallback(inventory, sync):
    seed(inventory, color='Ivory White', color_hex='9f9f9f')
    sync()
    assert rows(inventory, 'SELECT count(*) FROM spools') == [(2,)]
    assert rows(inventory, 'SELECT rfid_tag FROM spools WHERE id=56') == [(None,)]


@pytest.mark.parametrize('remain', [None,-1,101,True,12.5,'bad'])
def test_invalid_remaining_preserves_deductions(inventory, sync, remain):
    seed(inventory, sealed=False, tag='1111111111111111')
    with inventory.begin() as c:
        c.execute(text('UPDATE spools SET remaining_weight_g=412 WHERE id=56'))
    if sync.path == 'api' and (isinstance(remain, (bool, float, str))):
        # The V2 parser rejects malformed measurements before route acquisition.
        # The raw daemon accepts the report but omits the invalid measurement.
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            sync(report(remain=remain))
    else:
        sync(report(remain=remain))
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools') == [(412,)]


def test_valid_zero_overrides_retained_weight(inventory, sync):
    seed(inventory, sealed=False, tag=report()['tag_uid'])
    sync(report(remain=0))
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools') == [(0,)]


def test_foreign_known_uuid_refuses_entire_batch(inventory, sync):
    seed(inventory, org=2, tray_uuid='a'*32, sealed=False)
    with pytest.raises(Exception):
        sync()
    assert rows(inventory, 'SELECT location_printer_id,remaining_weight_g FROM spools') == [(None,1000)]
    assert rows(inventory, 'SELECT count(*) FROM filament_slots') == [(0,)]


def test_checklist_keeps_bound_created_after_unload_and_scopes_org(inventory, sync):
    from modules.inventory.routes.rfid_onboarding import rfid_onboarding
    seed(inventory)
    sync()
    sync(report(tag_uid='2222222222222222', tray_uuid='b'*32, tray_id_name='A01-W3'))
    sync(report(tray_type=''))
    with Session(inventory) as db:
        result = rfid_onboarding(current_user=dict(id=1, role='operator', group_id=1, org_id=1), db=db)
        assert [r['outcome'] for r in result] == ['bound', 'created']
        assert all(r['checked'] for r in result)
        assert rfid_onboarding(current_user=dict(id=2, role='operator', group_id=2, org_id=2), db=db) == []


@pytest.mark.parametrize('tag,uuid_value', [('0'*16,'a'*32), ('1111111111111111','0'*32)])
def test_either_nonzero_identity_is_sufficient(inventory, sync, tag, uuid_value):
    seed(inventory)
    sync(report(tag_uid=tag, tray_uuid=uuid_value))
    assert rows(inventory, 'SELECT id FROM spools') == [(56,)]
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(56,)]


def test_uuid_has_priority_over_tag(inventory, sync):
    seed(inventory, 56, tray_uuid='a'*32, sealed=False)
    seed(inventory, 57, tag='1111111111111111', sealed=False)
    sync()
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(56,)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools WHERE id=57') == [(1000,)]


def test_duplicate_uuid_in_batch_is_atomic_refusal(inventory, sync):
    seed(inventory)
    with pytest.raises(Exception):
        sync(trays=[report(), report(id='1', tag_uid='2222222222222222')])
    assert rows(inventory, 'SELECT count(*) FROM filament_slots') == [(0,)]
    assert rows(inventory, 'SELECT tray_uuid FROM spools') == [(None,)]


def test_failed_audit_rolls_back_binding_and_seal(inventory, sync, monkeypatch):
    from modules.inventory import rfid_identity
    from modules.printers import routes_ams
    seed(inventory)
    original = routes_ams.log_audit
    def fail(db, action, *args, **kwargs):
        result = original(db, action, *args, **kwargs)
        if action.startswith('inventory.rfid_'):
            raise RuntimeError('fixture audit failure')
        return result
    original_raw = rfid_identity.raw_audit
    def fail_raw(conn, action, details):
        original_raw(conn, action, details)
        raise RuntimeError('fixture audit failure')
    monkeypatch.setattr(rfid_identity, 'raw_audit', fail_raw)
    monkeypatch.setattr(routes_ams, 'log_audit', fail)
    with pytest.raises(RuntimeError, match='fixture audit failure'):
        sync()
    assert rows(inventory, 'SELECT tray_uuid,remaining_weight_g FROM spools') == [(None,1000)]
    assert rows(inventory, 'SELECT key FROM system_config') == [('inventory.sealed.56',)]
    assert rows(inventory, 'SELECT count(*) FROM audit_logs') == [(0,)]


def test_case_insensitive_sku_and_canonical_material(inventory, sync):
    seed(inventory)
    sync(report(tray_id_name='a01-d0', tray_type='pla'))
    assert rows(inventory, 'SELECT id,tray_uuid FROM spools') == [(56,'a'*32)]


def test_checklist_http_route_and_requested_org_cannot_cross(inventory, sync):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from core.db import get_db
    from modules.inventory.routes.rfid_onboarding import router
    seed(inventory)
    sync()
    app = FastAPI()
    app.include_router(router)
    route = next(r for r in app.routes if r.path == '/spools/rfid-onboarding')
    principal = next(dep.call for dep in route.dependant.dependencies if dep.name == 'current_user')
    app.dependency_overrides[principal] = lambda: dict(id=1, role='operator', group_id=2)
    def database():
        with Session(inventory) as db:
            yield db
    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        assert client.get('/spools/rfid-onboarding?org_id=1').json() == []
        app.dependency_overrides[principal] = lambda: dict(id=1, role='operator', group_id=1)
        result = client.get('/spools/rfid-onboarding')
        assert result.status_code == 200
        assert result.json()[0]['spool_id'] == 56
        assert result.json()[0]['outcome'] == 'bound'


def test_same_batch_unknown_rolls_consume_distinct_lowest_candidates(inventory, sync):
    seed(inventory,56)
    seed(inventory,57)
    sync(trays=[report(), report(id='1', tag_uid='2222222222222222', tray_uuid='b'*32)])
    assert rows(inventory, 'SELECT id,tray_uuid FROM spools ORDER BY id') == [(56,'a'*32),(57,'b'*32)]
    assert rows(inventory, 'SELECT slot_number,assigned_spool_id FROM filament_slots ORDER BY slot_number') == [(1,56),(2,57)]
    assert rows(inventory, 'SELECT key FROM system_config ORDER BY key') == [('inventory.rfid_binding.56',), ('inventory.rfid_binding.57',)]


@pytest.mark.parametrize('model,machine_type', [('X1C', None), ('Bambu Lab X1 Carbon', None),
    ('X1', None), ('X1E', None), ('H2D', None), ('display name', 'H2D'),
    ('P2S', None), ('display name', 'N7'), ('Bambu Lab P2S', None),
    ('display name', 'BL-P001'), ('display name', 'BL-P002'),
    ('display name', 'C13'), ('display name', 'O1D'),
    ('P1S', 'bl-p001'), ('A1', 'bl-p002'), ('P1P', 'c13'), ('A1 mini', 'o1d'),
    ('display name', ' Bambu Lab BL-P001 '), ('display name', ' Bambu O1D ')])
def test_measurements_record_basis(inventory, sync, model, machine_type):
    seed(inventory, sealed=False, tag=report()['tag_uid'])
    with inventory.begin() as c:
        c.execute(text('UPDATE printers SET model=:model,machine_type=:machine WHERE id=1'), dict(model=model, machine=machine_type))
    sync(report(remain=80))
    result = rows(inventory, 'SELECT remaining_weight_g,remaining_measured_g,remaining_measured_at,remaining_measured_printer_id FROM spools')[0]
    assert result[0:2] == (800,800)
    assert result[2] is not None and result[3] == 1


# An A1 reported 100% for a tagged roll measured at 22%.
@pytest.mark.parametrize('model,machine_type', [('P1S', None), ('P1P', None), ('A1', None),
    ('A1 mini', None), ('unknown', None), (None, None), ('X1C', 'P1S'),
    ('X1C', 'C11'), ('X1C', 'C12'), ('X1C', 'N2S'), ('X1C', 'N1'),
    ('X1C', 'c11'), ('X1C', 'c12'), ('X1C', 'n2s'), ('X1C', 'n1'),
    ('X1C', 'unknown'), ('H2D', 'O1D-unknown'), ('P2S', 'Bambu Bambu Lab P2S')])
def test_nonmeasuring_printers_preserve_basis_and_job_grams(inventory, sync, model, machine_type):
    from core.filament_ledger import record_job_filament
    from core.print_attempts import sqlalchemy_runner
    seed(inventory, sealed=False, tag=report()['tag_uid'])
    sync(report(remain=80))
    basis = rows(inventory, 'SELECT remaining_measured_at,remaining_measured_g,remaining_measured_printer_id FROM spools')[0]
    with inventory.begin() as c:
        c.execute(text('UPDATE printers SET model=:model,machine_type=:machine WHERE id=2'), dict(model=model, machine=machine_type))
        c.execute(text("INSERT INTO jobs(id,item_name,status,printer_id) VALUES(700,'50g slicer job','completed',2)"))
    for remain in (-1, 0, 25, 100):
        sync(report(remain=remain), printer=2)
        assert rows(inventory, 'SELECT remaining_weight_g FROM spools') == [(800,)]
    with inventory.begin() as c:
        result = record_job_filament(sqlalchemy_runner(c), 700, source='operator_complete', grams_by_spool={56:50})
        assert result.deductions[0]['grams'] == 50
        assert record_job_filament(sqlalchemy_runner(c), 700, source='operator_complete', grams_by_spool={56:50}).state == 'already_deducted'
    sync(report(remain=100), printer=2)
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools') == [(750,)]
    assert rows(inventory, 'SELECT remaining_measured_at,remaining_measured_g,remaining_measured_printer_id FROM spools')[0] == basis
    assert rows(inventory, 'SELECT job_id,weight_used_g FROM spool_usage') == [(700,50)]
    sync(report(remain=65))
    assert rows(inventory, 'SELECT remaining_weight_g,remaining_measured_g,remaining_measured_printer_id FROM spools') == [(650,650,1)]
    assert rows(inventory, 'SELECT remaining_measured_at FROM spools')[0][0] != basis[0]
    assert rows(inventory, 'SELECT job_id,weight_used_g FROM spool_usage') == [(700,50)]


def test_nonmeasuring_creation_has_no_measurement(inventory, sync):
    sync(report(remain=80), printer=2)
    assert rows(inventory, 'SELECT remaining_weight_g,remaining_measured_g,remaining_measured_at,remaining_measured_printer_id FROM spools') == [(None,None,None,None)]
    assert rows(inventory, 'SELECT low_stock_threshold_g FROM spools') == [(50,)]


def test_p2s_untagged_tray_does_not_measure_spool(inventory, sync):
    seed(inventory)
    with inventory.begin() as c:
        c.execute(text("UPDATE printers SET machine_type='N7' WHERE id=1"))
    sync(report(tag_uid='', tray_uuid='', remain=22))
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(None,)]
    assert rows(inventory, 'SELECT remaining_weight_g,remaining_measured_g FROM spools') == [(1000,None)]


# H3C readings disagreed with H2D measurements of the same rolls and are still under review.
@pytest.mark.parametrize('model,machine_type', [('H3C', None), ('display name', 'N10')])
def test_h3c_matches_tag_without_writing_weight(inventory, sync, model, machine_type):
    seed(inventory, sealed=False, tag='1111111111111111')
    with inventory.begin() as c:
        c.execute(text('UPDATE printers SET model=:model,machine_type=:machine WHERE id=1'),
                  dict(model=model, machine=machine_type))
    sync(report(remain=22), h3c=True)
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(56,)]
    assert rows(inventory, 'SELECT remaining_weight_g,remaining_measured_g,remaining_measured_at,remaining_measured_printer_id FROM spools') == [(1000,None,None,None)]


def test_known_first_sight_is_identified_not_bound(inventory, sync):
    seed(inventory, sealed=False, tag='1111111111111111')
    sync()
    sync()
    assert rows(inventory, "SELECT action FROM audit_logs WHERE action LIKE 'inventory.rfid_%'") == [('inventory.rfid_identified',)]


def test_catalog_only_unambiguous_documented_codes():
    from modules.inventory.rfid_identity import BAMBU_COLORS
    expected = {'A00-Y04':'Gold','A00-Y4':'Gold','A00-D02':'Light Gray','A00-D2':'Light Gray',
        'A00-P01':'Pink','A00-P1':'Pink','A00-A00':'Orange','A00-B08':'Cyan','A00-B8':'Cyan',
        'G02-R0':'Red','G02-D0':'Gray','G02-D1':'Dark Gray','G02-G2':'Forest Green',
        'A19-P00':'Milky Pink','G01-C0':'Clear','A05-M1':'South Beach'}
    assert all(BAMBU_COLORS[sku] == name for sku,name in expected.items())
    assert 'Baby Blue' not in BAMBU_COLORS.values()
    assert all(code not in BAMBU_COLORS for code in ('A00-A0', 'A00-A1', 'A01-A2', 'G01-C00', 'A19-P0'))


def ambiguous_roll(inventory, sync):
    seed(inventory, 56)
    seed(inventory, 57, color='Ivory White')
    sync(report(tray_id_name='unknown', remain=80))
    return rows(inventory, 'SELECT id FROM spools WHERE tray_uuid IS NOT NULL')[0][0]


def merge(inventory, source, target=56):
    from modules.inventory.routes.rfid_onboarding import merge_rfid_roll, MergeRoll
    with Session(inventory) as db:
        return merge_rfid_roll(source, MergeRoll(sealed_spool_id=target),
            current_user=dict(id=1,role='operator',group_id=1), db=db)


def test_sealed_roll_with_cleared_color_can_be_reviewed_and_merged(inventory, sync):
    from modules.inventory.receiving import ReceiveRolls
    from modules.inventory.routes._helpers import SpoolUpdate
    from modules.inventory.routes.rfid_onboarding import rfid_onboarding
    from modules.inventory.routes.spools import update_spool
    from modules.inventory.routes.stock import receive_rolls

    user = dict(id=1, role='operator', group_id=1)
    with Session(inventory) as db:
        received = receive_rolls(ReceiveRolls(filament_id=1, color_name='Nardo Gray',
            quantity=1, storage_location='Shelf'), user, db)
        target = received['spools'][0]['id']
        update_spool(target, SpoolUpdate(color_name=None), user, db)

    source = opened_roll(inventory, sync, tray_id_name='unknown')
    assert source != target
    with Session(inventory) as db:
        [roll] = rfid_onboarding(current_user=user, db=db)
        assert roll['possible_duplicate_spool_ids'] == [target]
    assert merge(inventory, source, target) == dict(spool_id=target, archived_spool_id=source)


def test_merge_moves_identity_basis_and_checklist(inventory, sync):
    from modules.inventory.routes.rfid_onboarding import rfid_onboarding
    source = ambiguous_roll(inventory, sync)
    before = rows(inventory, 'SELECT remaining_measured_at FROM spools WHERE tray_uuid IS NOT NULL')[0][0]
    assert before is not None
    with inventory.begin() as c:
        c.execute(text("""UPDATE spools SET remaining_measured_at='2000-01-01 00:00:00',
            remaining_measured_g=1000,remaining_measured_printer_id=2 WHERE id=56"""))
    with Session(inventory) as db:
        assert rfid_onboarding(current_user=dict(role='operator',group_id=1),db=db)[0]['possible_duplicate_spool_ids'] == [56,57]
    assert merge(inventory, source) == dict(spool_id=56,archived_spool_id=source)
    assert rows(inventory, 'SELECT tray_uuid,rfid_tag,color_hex,location_printer_id,location_slot,remaining_weight_g,remaining_measured_g,remaining_measured_printer_id FROM spools WHERE id=56') == [('a'*32,'1111111111111111','9F9F9F',1,1,800,800,1)]
    assert rows(inventory, 'SELECT remaining_measured_at FROM spools WHERE id=56') == [(before,)]
    assert rows(inventory, "SELECT status,tray_uuid,rfid_tag,location_printer_id,remaining_measured_at FROM spools WHERE status='archived'") == [('archived',None,None,None,None)]
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(56,)]
    assert sorted(rows(inventory, 'SELECT key FROM system_config')) == [('filament_balance_rfid:56',), ('inventory.sealed.57',)]
    assert rows(inventory, "SELECT entity_id FROM audit_logs WHERE action='inventory.rfid_merged'") == [(56,)]
    with Session(inventory) as db:
        checklist = rfid_onboarding(current_user=dict(role='operator',group_id=1), db=db)
        assert [(r['spool_id'],r['outcome']) for r in checklist] == [(56,'merged')]
    sync(report(tag_uid='2222222222222222'),printer=2)
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots WHERE printer_id=2') == [(56,)]


@pytest.mark.parametrize('model', ['P1S', 'A1'])
@pytest.mark.parametrize('source_weight', [None, 600])
@pytest.mark.parametrize('target_measured', [False, True])
def test_merge_without_source_measurement_preserves_target_weight_and_basis(
        inventory, sync, model, source_weight, target_measured):
    seed(inventory, 56)
    seed(inventory, 57, color='Ivory White')
    with inventory.begin() as c:
        c.execute(text('UPDATE printers SET model=:model,machine_type=:model WHERE id=2'), {'model':model})
        if target_measured:
            c.execute(text("""UPDATE spools SET remaining_measured_at='2000-01-01 00:00:00',
                remaining_measured_g=1000,remaining_measured_printer_id=1 WHERE id=56"""))
    sync(report(tray_id_name='unknown', remain=80), printer=2)
    source = rows(inventory, 'SELECT id FROM spools WHERE tray_uuid IS NOT NULL')[0][0]
    assert rows(inventory, 'SELECT remaining_weight_g,remaining_measured_at,remaining_measured_g,remaining_measured_printer_id FROM spools WHERE tray_uuid IS NOT NULL') == [(None,None,None,None)]
    with inventory.begin() as c:
        c.execute(text('UPDATE spools SET remaining_weight_g=:weight WHERE id=:id'),
                  {'weight':source_weight, 'id':source})
    before = rows(inventory, 'SELECT remaining_weight_g,remaining_measured_at,remaining_measured_g,remaining_measured_printer_id FROM spools WHERE id=56')
    assert before[0][0] == 1000
    assert merge(inventory, source) == dict(spool_id=56,archived_spool_id=source)
    assert rows(inventory, 'SELECT remaining_weight_g,remaining_measured_at,remaining_measured_g,remaining_measured_printer_id FROM spools WHERE id=56') == before
    assert rows(inventory, 'SELECT tray_uuid,location_printer_id,location_slot FROM spools WHERE id=56') == [('a'*32,2,1)]
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(56,)]


@pytest.mark.parametrize('change,reason', [
    ("INSERT INTO spool_usage(spool_id,weight_used_g) VALUES(:id,50)", 'usage or deductions'),
    ("INSERT INTO drying_logs(spool_id,duration_hours) VALUES(:id,2)", 'drying history'),
    ("UPDATE spools SET spoolman_spool_id=999 WHERE id=:id", 'Spoolman'),
    ("UPDATE spools SET org_id=2 WHERE id=56", 'Spool not found'),
    ("UPDATE spools SET filament_id=3 WHERE id=56", 'eligible'),
    ("UPDATE spools SET filament_id=4 WHERE id=56", 'eligible'),
    ("UPDATE spools SET status='archived' WHERE id=56", 'eligible'),
    ("DELETE FROM system_config WHERE key='inventory.sealed.56'", 'eligible'),
    ("UPDATE spools SET rfid_tag='another-tag' WHERE id=56", 'eligible'),
    ("UPDATE spools SET location_printer_id=2,location_slot=1 WHERE id=56", 'eligible'),
])
def test_merge_refuses_usage_references_or_ineligible_candidate(inventory, sync, change, reason):
    from fastapi import HTTPException
    source = ambiguous_roll(inventory, sync)
    with inventory.begin() as c:
        c.execute(text(change), {'id':source})
    with pytest.raises(HTTPException) as exc:
        merge(inventory, source)
    assert exc.value.status_code == (404 if reason == 'Spool not found' else 409)
    assert reason in exc.value.detail
    assert rows(inventory, 'SELECT id FROM spools WHERE tray_uuid IS NOT NULL') == [(source,)]
    assert rows(inventory, "SELECT count(*) FROM audit_logs WHERE action='inventory.rfid_merged'") == [(0,)]


def test_merge_requires_possible_duplicate_creation_and_is_atomic(inventory, sync, monkeypatch):
    from fastapi import HTTPException
    from modules.inventory.routes import rfid_onboarding as route_module
    source = ambiguous_roll(inventory, sync)
    # A later record not named in the creation audit needs a confirmed colour;
    # this roll has no catalogue colour name and the record no reported hex.
    seed(inventory, 60)
    with pytest.raises(HTTPException) as exc:
        merge(inventory, source, 60)
    assert exc.value.status_code == 409
    def fail(*args, **kwargs):
        raise RuntimeError('audit failed')
    monkeypatch.setattr(route_module, 'log_audit', fail)
    with pytest.raises(RuntimeError, match='audit failed'):
        merge(inventory, source)
    assert rows(inventory, 'SELECT id FROM spools WHERE tray_uuid IS NOT NULL') == [(source,)]
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(source,)]
    assert ('inventory.sealed.56',) in rows(inventory, 'SELECT key FROM system_config')


def test_merge_refuses_captured_print_before_deduction(inventory, sync):
    from fastapi import HTTPException
    source = ambiguous_roll(inventory, sync)
    with inventory.begin() as c:
        c.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at,spool_snapshot) VALUES(800,1,'running',CURRENT_TIMESTAMP,:snapshot)"),
                  {'snapshot':json.dumps({'slots':[{'spool_id':source}]})})
    with pytest.raises(HTTPException) as exc:
        merge(inventory, source)
    assert exc.value.status_code == 409
    assert 'captured print' in exc.value.detail


def receive_sealed(engine, color='Nardo Gray', filament=1, color_hex=None):
    """A sealed record received through the real spool factory, with its purchase link."""
    from datetime import datetime
    from core.models import SystemConfig
    from modules.inventory.receiving import seal_key
    from modules.inventory.routes._helpers import SpoolCreate
    from modules.inventory.routes.spools import _create_spool_record
    with Session(engine) as db:
        created = _create_spool_record(SpoolCreate(
            filament_id=filament, color_name=color, color_hex=color_hex, initial_weight_g=1000,
            price=24.99, vendor='Bambu Lab Store', lot_number='ORDER-1028', purchase_date=datetime(2026, 10, 28),
            storage_location='Shelf A', purchase_evidence={'currency': 'USD', 'price': '24.99', 'net_weight_g': '1000'}),
            dict(id=1, role='admin', group_id=1), db, commit=False)
        db.add(SystemConfig(key=seal_key(created['id']), value=True))
        db.commit()
    return created['id']


PURCHASE_LINK = ('SELECT price,vendor,lot_number,purchase_date,economic_uid,economic_birth_nonce,'
                 'purchase_evidence_nonce,purchase_revision FROM spools WHERE id={id}')


def opened_roll(inventory, sync, **changes):
    """An opened RFID roll created while no sealed record for it existed."""
    sync(report(**changes))
    return rows(inventory, 'SELECT id FROM spools WHERE tray_uuid IS NOT NULL')[0][0]


def test_merge_into_later_sealed_record_keeps_balance_and_purchase_link(inventory, sync):
    source = opened_roll(inventory, sync)
    assert rows(inventory, f"SELECT details FROM audit_logs WHERE action='inventory.rfid_created' AND entity_id={source}")
    measured = rows(inventory, f'SELECT remaining_weight_g,remaining_measured_g,remaining_measured_at,remaining_measured_printer_id FROM spools WHERE id={source}')
    assert measured[0][2] is not None and measured[0][0] == 950
    target = receive_sealed(inventory)
    assert target > source
    link = rows(inventory, PURCHASE_LINK.format(id=target))
    assert link[0][6] is not None and link[0][7] == 1
    assert merge(inventory, source, target) == dict(spool_id=target, archived_spool_id=source)
    assert rows(inventory, f'SELECT remaining_weight_g,remaining_measured_g,remaining_measured_at,remaining_measured_printer_id FROM spools WHERE id={target}') == measured
    assert rows(inventory, PURCHASE_LINK.format(id=target)) == link
    assert rows(inventory, 'SELECT count(*) FROM spool_purchase_evidence') == [(1,)]
    assert rows(inventory, f'SELECT tray_uuid,rfid_tag,color_hex,location_printer_id,location_slot,storage_location,status FROM spools WHERE id={target}') == [
        ('a'*32, '1111111111111111', '9F9F9F', 1, 1, None, 'active')]
    assert rows(inventory, f'SELECT status,tray_uuid,rfid_tag,location_printer_id FROM spools WHERE id={source}') == [('archived', None, None, None)]
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(target,)]
    assert rows(inventory, f"SELECT key FROM system_config WHERE key='inventory.sealed.{target}'") == []
    audit = rows(inventory, "SELECT entity_type,entity_id,details FROM audit_logs WHERE action='inventory.rfid_merged'")
    assert [(a[0], a[1]) for a in audit] == [('spool', target)]
    details = audit[0][2] if isinstance(audit[0][2], dict) else json.loads(audit[0][2])
    assert (details['source_spool_id'], details['basis']) == (source, 'later_sealed_record')
    # The RFID identity now resolves to the surviving record.
    sync(report(tag_uid='2222222222222222'), printer=2)
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots WHERE printer_id=2') == [(target,)]


def test_merge_accepts_a_later_record_marked_as_sealed(inventory, sync):
    source = opened_roll(inventory, sync)
    target = mark_existing_spool(inventory)
    assert merge(inventory, source, target) == dict(spool_id=target, archived_spool_id=source)


def test_merge_into_later_record_matches_reported_hex_when_roll_has_no_colour_name(inventory, sync):
    source = opened_roll(inventory, sync, tray_id_name='unknown')
    assert rows(inventory, f'SELECT color_name,color_hex FROM spools WHERE id={source}') == [(None, '9F9F9F')]
    other = receive_sealed(inventory, color_hex='FFFFFF')
    target = receive_sealed(inventory, color_hex='#9f9f9f')
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        merge(inventory, source, other)
    assert (exc.value.status_code, exc.value.detail) == (409, 'Sealed record is a different colour')
    assert merge(inventory, source, target) == dict(spool_id=target, archived_spool_id=source)


@pytest.mark.parametrize('change,reason', [
    ("INSERT INTO spool_usage(spool_id,weight_used_g) VALUES(:target,50)", 'Cannot merge: sealed record has job usage or deductions'),
    ("INSERT INTO drying_logs(spool_id,duration_hours) VALUES(:target,2)", 'Cannot merge: sealed record has drying history'),
    ("UPDATE spools SET remaining_weight_g=900 WHERE id=:target", 'Cannot merge: sealed record has a balance history'),
    ("UPDATE spools SET remaining_measured_at='2026-10-29 00:00:00',remaining_measured_g=1000 WHERE id=:target",
     'Cannot merge: sealed record has a balance history'),
    ("INSERT INTO audit_logs(action,entity_type,entity_id,details) VALUES('use','spool',:target,'{}')",
     'Cannot merge: sealed record has other inventory history'),
    ("INSERT INTO print_jobs(id,printer_id,status,started_at,spool_snapshot) VALUES(801,1,'completed',CURRENT_TIMESTAMP,'{\"slots\":[{\"spool_id\":' || :target || '}]}')",
     'Cannot merge: sealed record has a captured print reference'),
    ("UPDATE spools SET spoolman_spool_id=998 WHERE id=:target", 'Cannot merge: sealed record has Spoolman link'),
    ("UPDATE spools SET filament_id=4 WHERE id=:target", 'Sealed record is a different material'),
    ("UPDATE spools SET filament_id=3 WHERE id=:target", 'Sealed record is a different product line'),
    ("UPDATE spools SET filament_id=2 WHERE id=:target", 'Sealed record is a different product line'),
    ("UPDATE spools SET color_name='Ivory White' WHERE id=:target", 'Sealed record is a different colour'),
    ("UPDATE spools SET color_name=NULL WHERE id=:target", 'Cannot merge: the roll colour cannot be confirmed against the sealed record'),
    ("DELETE FROM system_config WHERE key='inventory.sealed.' || CAST(:target AS VARCHAR)", 'Sealed record is not unassigned sealed shelf stock'),
    ("UPDATE spools SET status='archived' WHERE id=:target", 'Sealed record is not unassigned sealed shelf stock'),
    ("UPDATE spools SET location_printer_id=2,location_slot=1 WHERE id=:target", 'Sealed record is not unassigned sealed shelf stock'),
    ("INSERT INTO spool_usage(spool_id,weight_used_g) VALUES(:source,50)", 'Cannot merge: source has job usage or deductions'),
])
def test_merge_into_later_sealed_record_refusals(inventory, sync, change, reason):
    from fastapi import HTTPException
    source = opened_roll(inventory, sync)
    target = receive_sealed(inventory)
    with inventory.begin() as c:
        c.execute(text(change), {'source': source, 'target': target})
    with pytest.raises(HTTPException) as exc:
        merge(inventory, source, target)
    assert (exc.value.status_code, exc.value.detail) == (409, reason)
    assert rows(inventory, 'SELECT id FROM spools WHERE tray_uuid IS NOT NULL') == [(source,)]
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(source,)]
    assert rows(inventory, "SELECT count(*) FROM audit_logs WHERE action='inventory.rfid_merged'") == [(0,)]


def test_merge_refuses_earlier_record_outside_creation_candidates(inventory, sync):
    from fastapi import HTTPException
    seed(inventory, 56, color='Ivory White')  # on the shelf before the roll, a different colour then
    source = opened_roll(inventory, sync)
    assert source > 56
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET color_name='Nardo Gray' WHERE id=56"))
    with pytest.raises(HTTPException) as exc:
        merge(inventory, source, 56)
    assert (exc.value.status_code, exc.value.detail) == (409, 'Sealed candidate is no longer eligible for this line and material')


def test_placeholder_colour_creates_rfid_spool_and_library_without_colour(inventory, sync):
    sync(report(tray_sub_brands='PLA Galaxy', tray_id_name='unknown', tray_color='00000000', cols=['00000000']))
    assert rows(inventory, "SELECT s.color_hex,f.color_hex FROM spools s JOIN filament_library f ON f.id=s.filament_id "
                           "WHERE s.tray_uuid IS NOT NULL AND f.name='PLA Galaxy'") == [(None, None)]


def test_placeholder_colour_binding_keeps_received_colour(inventory, sync):
    seed(inventory, 56)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET color_hex='9F9F9F' WHERE id=56"))
    sync(report(tray_color='00000000'))
    assert rows(inventory, 'SELECT tray_uuid,color_hex FROM spools WHERE id=56') == [('a'*32, '9F9F9F')]


@pytest.mark.parametrize('stored', [None, '000000'])
def test_merge_refuses_unnamed_placeholder_roll_into_black_record(inventory, sync, stored):
    """A 00000000 report is no colour; a roll stored as 000000 before normalisation is not black either."""
    from fastapi import HTTPException
    source = opened_roll(inventory, sync, tray_id_name='unknown', tray_color='00000000', cols=['00000000'])
    assert rows(inventory, f'SELECT color_name,color_hex FROM spools WHERE id={source}') == [(None, None)]
    with inventory.begin() as c:
        c.execute(text('UPDATE spools SET color_hex=:hex WHERE id=:id'), {'hex': stored, 'id': source})
    target = receive_sealed(inventory, color='Black', color_hex='000000')
    with pytest.raises(HTTPException) as exc:
        merge(inventory, source, target)
    assert (exc.value.status_code, exc.value.detail) == (
        409, 'Cannot merge: the roll colour cannot be confirmed against the sealed record')


@pytest.mark.parametrize('side', ['roll', 'sealed'])
def test_merge_blank_brand_refuses_as_different_line(inventory, sync, side):
    from fastapi import HTTPException
    source = opened_roll(inventory, sync)
    target = receive_sealed(inventory)
    with inventory.begin() as c:
        c.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(9,'','PLA Matte','PLA')"))
        c.execute(text('UPDATE spools SET filament_id=9 WHERE id=:id'), {'id': source if side == 'roll' else target})
    with pytest.raises(HTTPException) as exc:
        merge(inventory, source, target)
    assert (exc.value.status_code, exc.value.detail) == (409, 'Sealed record is a different product line')


@pytest.mark.parametrize('side', ['roll', 'sealed'])
def test_null_brand_never_raises(monkeypatch, side):
    """The schema forbids a NULL brand, but legacy rows must refuse cleanly, never 500."""
    from modules.inventory.routes import rfid_onboarding as route
    def library(brand):
        return SimpleNamespace(brand=brand, name='PLA Matte', material='PLA')
    source = SimpleNamespace(id=1, org_id=1, filament=library(None if side == 'roll' else 'Bambu Lab'),
                             color_name='Nardo Gray', color_hex=None)
    target = SimpleNamespace(id=2, org_id=1, filament=library(None if side == 'sealed' else 'Bambu Lab'),
                             color_name='Nardo Gray', color_hex=None)
    monkeypatch.setattr(route.rfid, 'candidate_rows', lambda db, org: [(2, 'Nardo Gray', 'PLA Matte', 'PLA', None, None)])
    assert route.later_sealed_refusal(None, source, target) == 'Sealed record is a different product line'
    assert route.eligible_candidates(None, source, {'possible_duplicate': True, 'possible_duplicate_spool_ids': [2]}) == []
    from modules.inventory.rfid_identity import choose_candidates
    assert choose_candidates([(2, 'Nardo Gray', 'PLA Matte', 'PLA', None, None)], report()) == ([], [], None)


@pytest.mark.parametrize('role,auth_kind,scopes,allowed,expected', [
    ('admin',None,None,True,200), ('operator',None,None,True,200),
    ('viewer',None,None,True,403), ('operator',None,None,False,403),
    ('operator','user_api_token',['write:spools'],True,200),
    ('operator','user_api_token',['read:spools'],True,403),
])
@pytest.mark.parametrize('action', ['merge', 'undo-binding'])
def test_merge_http_roles_permissions_and_scope(inventory, sync, monkeypatch, role, auth_kind, scopes, allowed, expected, action):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from core.db import get_db
    from core.dependencies import get_current_user
    from core import rbac_policy
    from modules.inventory.routes.rfid_onboarding import router
    if action == 'merge':
        source = ambiguous_roll(inventory, sync)
        body = {'sealed_spool_id': 56}
    else:
        seed(inventory)
        sync()
        source = 56
        body = {'bound_event_id': checklist(inventory)[0]['bound_event_id']}
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: dict(id=1, role=role, group_id=1,
        _auth_kind=auth_kind, _token_scopes=scopes)
    if not allowed:
        with inventory.begin() as c:
            c.execute(text("INSERT INTO system_config(key,value) VALUES('rbac_permissions',:value)"),
                      {'value':json.dumps({'action_access':{'spools.edit':[]}})})
    def database():
        with Session(inventory) as db:
            yield db
    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        result = client.post(f'/spools/rfid-onboarding/{source}/{action}', json=body)
    assert result.status_code == expected, result.text
    if expected == 403:
        assert rows(inventory, 'SELECT id FROM spools WHERE tray_uuid IS NOT NULL') == [(source,)]


def test_identity_policy_uses_registered_provider(monkeypatch):
    from core.interfaces.rfid_identity import INTERFACE_NAME, rfid_identity
    from core.registry import registry
    from modules.inventory import rfid_identity as implementation
    monkeypatch.setattr(registry, '_providers', {})
    assert rfid_identity() is implementation  # Standalone monitor composition.
    provider = object()
    registry.register_provider(INTERFACE_NAME, provider)
    assert rfid_identity() is provider


def checklist(inventory):
    from modules.inventory.routes.rfid_onboarding import rfid_onboarding
    with Session(inventory) as db:
        return rfid_onboarding(current_user=dict(role='operator', group_id=1), db=db)


@pytest.mark.parametrize('printer,percent,grams', [(1, 60, 600), (2, 100, None), (1, None, None), (1, 89, 890)])
def test_opened_or_unmeasured_roll_preserves_sealed_stock(inventory, sync, printer, percent, grams):
    seed(inventory)
    sync(report(remain=percent), printer=printer)
    [roll] = checklist(inventory)
    source = roll['spool_id']
    assert source != 56 and roll['possible_duplicate_spool_ids'] == [56]
    assert rows(inventory, f'SELECT notes FROM spools WHERE id={source}') == [(None,)]
    assert rows(inventory, 'SELECT remaining_weight_g,rfid_tag,tray_uuid FROM spools WHERE id=56') == [(1000,None,None)]
    assert rows(inventory, 'SELECT key FROM system_config') == [('inventory.sealed.56',)]
    audit, = rows(inventory, "SELECT entity_id,details FROM audit_logs WHERE action='inventory.rfid_created'")
    details = json.loads(audit[1]) if isinstance(audit[1], str) else audit[1]
    assert details['spool_id'] == audit[0] == source and details['possible_sealed_spool_ids'] == [56]
    assert rows(inventory, f'SELECT remaining_weight_g FROM spools WHERE id={source}') == [(grams,)]
    assert merge(inventory, source)['spool_id'] == 56
    assert rows(inventory, 'SELECT remaining_weight_g,rfid_tag FROM spools WHERE id=56') == [(grams if grams is not None else 1000, report()['tag_uid'])]
    assert sorted(rows(inventory, 'SELECT key FROM system_config')) == ([('filament_balance_rfid:56',)] if grams is not None else [])


@pytest.mark.parametrize('percent', [90, 100])
def test_undo_binding_restores_shelf_and_moves_measured_identity(inventory, sync, percent):
    from fastapi import HTTPException
    from modules.inventory.routes.rfid_onboarding import undo_binding, UndoBinding
    seed(inventory)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET storage_location='Shelf A',color_hex='999999' WHERE id=56"))
    sync(report(remain=percent))
    [bound] = checklist(inventory)
    assert bound['spool_id'] == 56 and bound['outcome'] == 'bound'
    body = UndoBinding(bound_event_id=bound['bound_event_id'])
    sync(report(remain=60))
    user = dict(id=1,role='operator',group_id=1)
    with Session(inventory) as db:
        with pytest.raises(HTTPException) as foreign:
            undo_binding(56, body, dict(user, group_id=2), db)
        assert foreign.value.status_code == 404
        new = undo_binding(56, body, user, db)['spool_id']
        with pytest.raises(HTTPException) as stale:
            undo_binding(56, body, user, db)
        assert stale.value.status_code == 409
    assert rows(inventory, 'SELECT storage_location,color_hex,remaining_weight_g,remaining_measured_g,rfid_tag,tray_uuid,location_slot FROM spools WHERE id=56') == [('Shelf A','999999',1000,None,None,None,None)]
    assert sorted(rows(inventory, 'SELECT key FROM system_config')) == sorted([('filament_balance_rfid:56',), (f'filament_balance_rfid:{new}',), ('inventory.sealed.56',)])
    assert rows(inventory, f'SELECT rfid_tag,tray_uuid,remaining_weight_g,remaining_measured_g,location_slot FROM spools WHERE id={new}') == [(report()['tag_uid'],'a'*32,600,600,1)]
    sync(report(remain=55))
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(new,)]
    assert rows(inventory, "SELECT entity_id FROM audit_logs WHERE action='inventory.rfid_binding_undone'") == [(56,)]
    assert [r['spool_id'] for r in checklist(inventory)] == [new]


def test_undo_refuses_used_spool(inventory, sync):
    from fastapi import HTTPException
    from modules.inventory.routes.rfid_onboarding import undo_binding, UndoBinding
    seed(inventory)
    sync()
    [bound] = checklist(inventory)
    with inventory.begin() as c:
        c.execute(text('INSERT INTO spool_usage(spool_id,weight_used_g) VALUES(56,10)'))
    assert checklist(inventory)[0]['bound_event_id'] is None
    with Session(inventory) as db, pytest.raises(HTTPException) as exc:
        undo_binding(56, UndoBinding(bound_event_id=bound['bound_event_id']), dict(role='operator',group_id=1), db)
    assert exc.value.status_code == 409 and 'usage' in exc.value.detail
    assert rows(inventory, 'SELECT id,rfid_tag FROM spools') == [(56,report()['tag_uid'])]


def test_independent_opened_rolls_only_merge_on_request(inventory, sync):
    seed(inventory, sealed=False)
    seed(inventory, 57, sealed=False, color='Blue')
    seed(inventory, 58, sealed=False, org=2)
    with inventory.begin() as c:
        c.execute(text('INSERT INTO spool_usage(spool_id,weight_used_g) VALUES(56,150)'))
    sync(report(remain=60))
    sync(report(remain=60))
    [roll] = checklist(inventory)
    assert roll['possible_opened_spool_ids'] == [56]
    assert rows(inventory, 'SELECT notes FROM spools WHERE tray_uuid IS NOT NULL') == [(None,)]
    source = roll['spool_id']
    assert rows(inventory, 'SELECT rfid_tag FROM spools WHERE id=56') == [(None,)]
    assert rows(inventory, 'SELECT count(*) FROM spools') == [(4,)]
    assert merge(inventory, source)['archived_spool_id'] == source
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56,150)]
    assert rows(inventory, 'SELECT rfid_tag,remaining_weight_g FROM spools WHERE id=56') == [(report()['tag_uid'],600)]
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(56,)]


def test_empty_tray_ignores_stale_tag_zero_loaded_roll_retires_on_departure(inventory, sync):
    sync(report(tray_type='', remain=0))
    assert rows(inventory, 'SELECT count(*) FROM spools') == [(0,)]
    sync(report(remain=0))
    assert rows(inventory, 'SELECT status,remaining_weight_g FROM spools') == [('active',0)]
    sync(report(tray_type='', tag_uid='', tray_uuid='', remain=0))
    assert rows(inventory, 'SELECT status,remaining_weight_g FROM spools') == [('empty',0)]


def test_unloaded_opened_roll_can_still_be_confirmed(inventory, sync):
    seed(inventory)
    source = opened_roll(inventory, sync, remain=60)
    sync(report(tray_type='', tag_uid='', tray_uuid=''))
    assert merge(inventory, source) == dict(spool_id=56, archived_spool_id=source)
    assert rows(inventory, 'SELECT rfid_tag,remaining_weight_g,location_slot FROM spools WHERE id=56') == [
        (report()['tag_uid'], 600, None)]


def test_suggested_opened_spool_is_rechecked_before_merge(inventory, sync):
    from fastapi import HTTPException
    seed(inventory, sealed=False)
    source = opened_roll(inventory, sync, remain=60)
    [roll] = checklist(inventory)
    assert roll['possible_opened_spool_ids'] == [56]
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET rfid_tag='a-different-roll' WHERE id=56"))
    with pytest.raises(HTTPException) as exc:
        merge(inventory, source)
    assert exc.value.status_code == 409
    assert checklist(inventory)[0]['possible_opened_spool_ids'] == []
    assert rows(inventory, 'SELECT rfid_tag FROM spools ORDER BY id') == [('a-different-roll',), (report()['tag_uid'],)]


def test_undo_binding_audit_failure_keeps_original_assignment(inventory, sync, monkeypatch):
    from modules.inventory.routes import rfid_onboarding as route
    seed(inventory)
    sync(report(remain=100))
    [bound] = checklist(inventory)
    def fail(*args, **kwargs):
        raise RuntimeError('fixture audit failure')
    monkeypatch.setattr(route, 'log_audit', fail)
    with Session(inventory) as db, pytest.raises(RuntimeError, match='fixture audit failure'):
        route.undo_binding(56, route.UndoBinding(bound_event_id=bound['bound_event_id']),
                           dict(role='operator', group_id=1), db)
    assert rows(inventory, 'SELECT id,rfid_tag,location_slot FROM spools') == [(56,report()['tag_uid'],1)]
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(56,)]
    assert rows(inventory, 'SELECT key FROM system_config') == [('inventory.rfid_binding.56',)]


def correction_state(engine):
    return [rows(engine, sql) for sql in (
        'SELECT * FROM spools ORDER BY id', 'SELECT * FROM filament_slots ORDER BY id',
        'SELECT key,value FROM system_config ORDER BY key', 'SELECT id,action,entity_id FROM audit_logs ORDER BY id')]


def fail_after_audit_staged(monkeypatch, route, action):
    """Write the route's audit rows, then fail once `action` is in the transaction."""
    original = route.log_audit
    def staged_then_fail(db, *args, **kwargs):
        entry = original(db, *args, **kwargs)
        db.flush()  # The row is really inserted in the open transaction.
        if args[0] == action:
            raise RuntimeError('fixture failure after audit')
        return entry
    monkeypatch.setattr(route, 'log_audit', staged_then_fail)
    return original


def test_merge_failure_after_audit_staged_leaves_no_audit_or_change(inventory, sync, monkeypatch):
    from modules.inventory.routes import rfid_onboarding as route
    seed(inventory)
    source = opened_roll(inventory, sync, remain=60)
    before = correction_state(inventory)
    original = fail_after_audit_staged(monkeypatch, route, 'inventory.rfid_merged')
    with pytest.raises(RuntimeError, match='fixture failure after audit'):
        merge(inventory, source)
    assert correction_state(inventory) == before
    assert rows(inventory, "SELECT count(*) FROM audit_logs WHERE action='inventory.rfid_merged'") == [(0,)]
    assert ('inventory.sealed.56',) in rows(inventory, 'SELECT key FROM system_config')
    monkeypatch.setattr(route, 'log_audit', original)
    assert merge(inventory, source) == dict(spool_id=56, archived_spool_id=source)


def test_undo_binding_failure_after_audits_staged_leaves_no_audit_or_change(inventory, sync, monkeypatch):
    from modules.inventory.routes import rfid_onboarding as route
    seed(inventory)
    sync(report(remain=100))
    [bound] = checklist(inventory)
    before = correction_state(inventory)
    # Fails after the new record's audit, the seal audit and the undo audit are all written.
    original = fail_after_audit_staged(monkeypatch, route, 'inventory.rfid_binding_undone')
    body, user = route.UndoBinding(bound_event_id=bound['bound_event_id']), dict(id=1, role='operator', group_id=1)
    with Session(inventory) as db, pytest.raises(RuntimeError, match='fixture failure after audit'):
        route.undo_binding(56, body, user, db)
    assert correction_state(inventory) == before
    assert rows(inventory, "SELECT count(*) FROM audit_logs WHERE action IN "
                "('inventory.rfid_created','inventory.spool_sealed','inventory.rfid_binding_undone')") == [(0,)]
    assert rows(inventory, 'SELECT id,rfid_tag,location_slot FROM spools') == [(56, report()['tag_uid'], 1)]
    monkeypatch.setattr(route, 'log_audit', original)
    with Session(inventory) as db:
        undone = route.undo_binding(56, body, user, db)
        assert undone['restored_spool_id'] == 56
    assert sorted(rows(inventory, 'SELECT key FROM system_config')) == sorted([('filament_balance_rfid:56',), (f"filament_balance_rfid:{undone['spool_id']}",), ('inventory.sealed.56',)])


@pytest.mark.parametrize('capacity,source_weight,expected', [(500, 600, 300), (1000, 1100, 1000)])
def test_merge_respects_confirmed_capacity(inventory, sync, capacity, source_weight, expected):
    seed(inventory)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET initial_weight_g=:g,remaining_weight_g=:g WHERE id=56"), {'g': capacity})
    source = opened_roll(inventory, sync, remain=60)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET remaining_weight_g=:g,remaining_measured_g=:g WHERE id=:id"),
                  {'g': source_weight, 'id': source})
    merge(inventory, source)
    assert rows(inventory, 'SELECT remaining_weight_g,remaining_measured_g FROM spools WHERE id=56') == [(expected, expected)]


def test_reported_cols_color_matches_opened_stock(inventory, sync):
    seed(inventory, sealed=False, color=None)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET color_hex='112233' WHERE id=56"))
    source = opened_roll(inventory, sync, tray_id_name='unknown', tray_color='00000000', cols=['112233FF'])
    assert checklist(inventory)[0]['possible_opened_spool_ids'] == [56]
    assert merge(inventory, source)['spool_id'] == 56


def test_opened_stock_uses_inventory_card_color(inventory, sync):
    seed(inventory, sealed=False, color=None)
    seed(inventory, 57, sealed=False, color='Unrelated named colour')
    with inventory.begin() as c:
        c.execute(text("UPDATE filament_library SET color_hex='9F9F9F' WHERE id=1"))
    source = opened_roll(inventory, sync, tray_id_name='unknown')
    assert checklist(inventory)[0]['possible_opened_spool_ids'] == [56]
    assert merge(inventory, source)['spool_id'] == 56


def test_empty_opened_candidate_returns_to_active_when_loaded(inventory, sync):
    seed(inventory, sealed=False)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET status='empty',remaining_weight_g=0 WHERE id=56"))
        c.execute(text('INSERT INTO spool_usage(spool_id,weight_used_g) VALUES(56,1000)'))
    source = opened_roll(inventory, sync, remain=60)
    assert checklist(inventory)[0]['possible_opened_spool_ids'] == [56]
    merge(inventory, source)
    assert rows(inventory, 'SELECT status,remaining_weight_g FROM spools WHERE id=56') == [('active', 600)]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 1000)]


def test_merge_without_reported_hex_keeps_received_hex(inventory, sync):
    seed(inventory)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET color_hex='AABBCC' WHERE id=56"))
    source = opened_roll(inventory, sync, tray_color='00000000', remain=60)
    merge(inventory, source)
    assert rows(inventory, 'SELECT color_hex FROM spools WHERE id=56') == [('AABBCC',)]


def test_retired_zero_percent_roll_can_be_confirmed(inventory, sync):
    seed(inventory)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET storage_location='Drawer A' WHERE id=56"))
    source = opened_roll(inventory, sync, remain=0)
    sync(report(tray_type='', tag_uid='', tray_uuid=''))
    assert rows(inventory, f'SELECT status FROM spools WHERE id={source}') == [('empty',)]
    merge(inventory, source)
    assert rows(inventory, 'SELECT status,remaining_weight_g,location_slot FROM spools WHERE id=56') == [('empty', 0, None)]
    assert rows(inventory, 'SELECT storage_location FROM spools WHERE id=56') == [('Drawer A',)]


def test_merge_reloaded_roll_with_positive_balance_is_active(inventory, sync):
    seed(inventory)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET storage_location='Shelf A' WHERE id=56"))
    source = opened_roll(inventory, sync, remain=0)
    sync(report(tray_type='', tag_uid='', tray_uuid=''))
    sync(report(remain=5))
    merge(inventory, source)
    assert rows(inventory, 'SELECT status,remaining_weight_g,location_printer_id,location_slot,storage_location '
                           'FROM spools WHERE id=56') == [('active', 50, 1, 1, None)]
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(56,)]


@pytest.mark.parametrize('binding_state', ['durable', 'audit_only', 'archived_audit_only'])
def test_undo_survives_binding_audit_retention(inventory, sync, binding_state, monkeypatch):
    import asyncio
    from datetime import datetime, timezone
    from modules.system import routes_config
    from modules.inventory.routes.rfid_onboarding import UndoBinding, undo_binding
    seed(inventory)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET storage_location='Receipt shelf',color_hex='112233',"
                       "initial_weight_g=500,remaining_weight_g=500 WHERE id=56"))
    sync()
    [before] = checklist(inventory)
    with inventory.begin() as c:
        if binding_state != 'durable':
            c.execute(text("DELETE FROM system_config WHERE key='inventory.rfid_binding.56'"))
        if binding_state == 'archived_audit_only':
            c.execute(text("UPDATE spools SET status='archived' WHERE id=56"))
    class FutureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2100, 1, 1, tzinfo=timezone.utc)

    monkeypatch.setattr(routes_config, 'datetime', FutureClock)
    with Session(inventory) as db:
        asyncio.run(routes_config.run_retention_cleanup({}, db))
    assert not rows(inventory, "SELECT id FROM audit_logs WHERE action='inventory.rfid_bound'")
    if binding_state == 'archived_audit_only':
        assert checklist(inventory) == []
        with inventory.begin() as c:
            c.execute(text("UPDATE spools SET status='active' WHERE id=56"))
    assert checklist(inventory)[0]['bound_event_id'] == before['bound_event_id']
    sync(report(remain=60))
    [after] = checklist(inventory)
    assert after['bound_event_id'] == before['bound_event_id']
    assert after['outcome'] == 'bound'
    with Session(inventory) as db:
        opened = undo_binding(56, UndoBinding(bound_event_id=before['bound_event_id']),
                              dict(role='operator', group_id=1), db)['spool_id']
    assert rows(inventory, 'SELECT color_hex,storage_location,remaining_weight_g FROM spools WHERE id=56') == [
        ('112233', 'Receipt shelf', 500)]
    assert rows(inventory, f'SELECT initial_weight_g,remaining_weight_g FROM spools WHERE id={opened}') == [(500, 300)]


def test_support_bundle_omits_automatic_binding_and_sealed_stock(inventory, sync, monkeypatch):
    import asyncio
    import io
    import zipfile
    from modules.system import diagnostics, routes_admin

    seed(inventory)
    seed(inventory, 57)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET storage_location='Private receipt shelf' WHERE id=56"))
    sync()
    assert rows(inventory, 'SELECT key FROM system_config ORDER BY key') == [
        ('inventory.rfid_binding.56',), ('inventory.sealed.57',)]
    monkeypatch.setattr(diagnostics, '_read_tail', lambda *_: [])
    with Session(inventory) as db:
        response = routes_admin.download_support_bundle({}, db)

    async def collect():
        return b''.join([chunk async for chunk in response.body_iterator])

    with zipfile.ZipFile(io.BytesIO(asyncio.run(collect()))) as archive:
        content = '\n'.join(archive.read(name).decode() for name in archive.namelist())
    for private in (report()['tag_uid'], report()['tray_uuid'], 'Private receipt shelf',
                    'inventory.rfid_binding.', 'inventory.sealed.'):
        assert private not in content


def test_recorded_sealed_candidate_survives_color_name_change(inventory, sync):
    seed(inventory)
    source = opened_roll(inventory, sync, remain=60)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET color_name='Corrected name' WHERE id=56"))
    assert checklist(inventory)[0]['possible_duplicate_spool_ids'] == [56]
    assert merge(inventory, source)['spool_id'] == 56


def test_undo_with_opened_match_keeps_operator_notes(inventory, sync):
    from modules.inventory.routes.rfid_onboarding import UndoBinding, undo_binding
    seed(inventory)
    seed(inventory, 57, sealed=False)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET notes='Operator note' WHERE id=57"))
    sync()
    [bound] = checklist(inventory)
    with Session(inventory) as db:
        result = undo_binding(56, UndoBinding(bound_event_id=bound['bound_event_id']),
                              dict(role='operator', group_id=1), db)
    assert result['possible_opened_spool_ids'] == [57]
    assert rows(inventory, 'SELECT notes FROM spools WHERE tray_uuid IS NOT NULL') == [(None,)]
    assert rows(inventory, 'SELECT notes FROM spools WHERE id=57') == [('Operator note',)]


def test_ams_change_publishes_new_spool_once_at_commit(inventory, sync, monkeypatch):
    from core import inventory_events, ws_hub
    from core.event_bus import InMemoryEventBus
    bus = InMemoryEventBus()
    emitted = []
    bus.subscribe('*', emitted.append)
    monkeypatch.setattr(inventory_events, 'get_event_bus', lambda: bus)
    monkeypatch.setattr(ws_hub, 'push_event', lambda *args, **kwargs: None)
    with inventory_events.monitor_inventory_commit():
        sync()
    events = [e for e in emitted if e.event_type.startswith('inventory.spool_')]
    assert len(events) == 1
    created, = events
    assert created.event_type == 'inventory.spool_created'
    assert created.data['org_id'] == 1 and 'location_slot' in created.data['changed']
    assert rows(inventory, 'SELECT id FROM spools') == [(created.data['id'],)]
