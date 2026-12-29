"""Writer labels must describe the session that actually staged the audit."""
import json

import pytest
from fastapi import BackgroundTasks, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from core.audit import log_audit
from core.audit_actor import RequestAuditScope
from core.audit_integrity import content_hash, verify
from core.db import get_db
from tests.test_contracts.test_audit_actor_requests import client
from tests.test_contracts.test_audit_completeness_oidc import seed_code
from tests.test_contracts.test_audit_integrity_e1 import client as export_client
from tests.test_contracts.test_observed_print_name_match import (
    add_file, both, end, native_engine, pg_engine, review_db,
)

pytestmark = both


@pytest.fixture(autouse=True)
def audit_keys(tmp_path, monkeypatch):
    monkeypatch.setenv('ODIN_AUDIT_KEY_DIR', str(tmp_path / 'audit-keys'))


@pytest.fixture
def engine(review_db):
    return review_db.get_bind()


def records(db):
    db.rollback()
    return {action: json.loads(details) for action, details in db.execute(text(
        'SELECT action, CAST(details AS TEXT) FROM audit_logs ORDER BY id'))}


def test_system_synthetic_scope_and_explicit_writers(review_db):
    db = review_db
    log_audit(db, 'empty')
    log_audit(db, 'text', details='kept')
    log_audit(db, 'list', details=[1, 'two'])
    log_audit(db, 'tool', writer='server_tool')
    log_audit(db, 'opt-out', details={'_writer': 'anonymous', 'x': 1}, writer='none')
    log_audit(db, 'absent', writer='none')
    with pytest.raises(ValueError):
        log_audit(db, 'unsupported', writer='system')
    scope = RequestAuditScope(None)
    scope.register(db)
    supplied = {'_writer': 'server_tool', 'x': 2}
    log_audit(db, 'synthetic', details=supplied)
    scope.clear()
    db.commit()
    assert supplied['_writer'] == 'server_tool'
    assert records(db) == {
        'empty': {'_writer': 'system'}, 'text': 'kept', 'list': [1, 'two'],
        'tool': {'_writer': 'server_tool'}, 'opt-out': {'x': 1}, 'absent': None,
        'synthetic': {'x': 2, '_writer': 'system'},
    }
    assert verify(db.connection())['ok']


def test_failed_login_and_actor_precedence(client, review_db):
    http, bearer, _, _ = client
    from modules.organizations.routes_auth import limiter
    limiter._storage.reset()
    assert http.post('/auth/login', data={'username': 'unknown', 'password': 'invalid'}).status_code == 401
    details = {'name': 'example', 'value': [1, None]}
    assert http.post('/stage', headers=bearer('admin'), json=details).status_code == 200
    assert http.post('/stage', headers=bearer('admin'), json={**details, '_writer': 'system'}).status_code == 200
    assert http.post('/stage', json={'_writer': 'server_tool'}).status_code == 200
    result = review_db.execute(text('SELECT action, actor_user_id, actor_username, actor_auth_kind, '
                                    'CAST(details AS TEXT) FROM audit_logs ORDER BY id')).all()
    assert result[0][:4] == ('auth.login_failed', None, None, None)
    assert json.loads(result[0][4]) == {'username': 'unknown', '_writer': 'anonymous'}
    assert result[1:3] == [('request', 3, 'admin', 'bearer_jwt', json.dumps(details))] * 2
    assert result[3][:4] == ('request', None, None, None)
    assert json.loads(result[3][4]) == {'_writer': 'anonymous'}
    assert verify(review_db.connection())['ok']


def test_request_cannot_claim_tool_and_background_has_own_session(client, review_db):
    http, _, _, _ = client

    def later():
        with Session(review_db.get_bind()) as worker:
            log_audit(worker, 'after')
            worker.commit()

    @http.app.post('/schedule')
    def schedule(background: BackgroundTasks, db=Depends(get_db)):
        with pytest.raises(ValueError):
            log_audit(db, 'forged', writer='server_tool')
        log_audit(db, 'during')
        db.commit()
        background.add_task(later)

    assert http.post('/schedule').status_code == 200
    assert records(review_db) == {'during': {'_writer': 'anonymous'}, 'after': {'_writer': 'system'}}


def test_sso_success_stays_unlabelled(client, review_db, enterprise_license):
    from modules.organizations.routes_oidc import router
    http, _, _, _ = client
    http.app.include_router(router)
    assert http.post('/auth/oidc/exchange', json={'code': 'invalid'}).status_code == 400
    code = seed_code(review_db, http)
    assert http.post('/auth/oidc/exchange', json={'code': code}).status_code == 200
    rows = records(review_db)
    assert rows['auth.login_failed']['_writer'] == 'anonymous'
    assert rows['auth.login'] == {'method': 'oidc', 'username': 'admin'}


def test_erasure_preserves_other_writer(client, review_db):
    http, bearer, _, _ = client
    review_db.execute(text("UPDATE users SET username='system' WHERE id=1"))
    log_audit(review_db, 'other', details={'name': 'system'})
    log_audit(review_db, 'subject', 'user', 1)
    review_db.commit()
    assert http.delete('/users/1/erase', headers=bearer('admin')).status_code == 200
    rows = records(review_db)
    assert rows['other'] == {'_writer': 'system', 'name': '[deleted-user]'}
    assert rows['subject'] == {'anonymized_user_id': 1}
    assert verify(review_db.connection())['ok']


def test_signed_export_contains_sealed_writer(export_client, review_db):
    log_audit(review_db, 'signed')
    review_db.commit()
    response = export_client[0].get('/export/audit-logs/jsonl?date_from=2000-01-01&date_to=2099-01-01')
    assert response.status_code == 200 and response.headers['X-ODIN-Audit-Signature']
    record = response.json()
    assert json.loads(record['details']) == {'_writer': 'system'}
    stored = review_db.scalar(text("SELECT row_hash FROM audit_logs WHERE action='signed'"))
    assert content_hash(record) == record['row_hash'] == stored


def test_recovery_commands_restore_process_default(review_db, engine):
    from core.models import SystemConfig
    from modules.system import allowlist_recovery
    from scripts import itar_printer_addresses
    factory = sessionmaker(bind=engine)
    review_db.add(SystemConfig(key='ip_allowlist', value={'enabled': True, 'cidrs': ['192.0.2.4'], 'mode': 'api_only'}))
    review_db.commit()
    assert allowlist_recovery.main(['--disable'], session_factory=factory) == 0
    assert itar_printer_addresses.main(['set', '9', '192.168.1.60'], session_factory=factory, running=lambda: False) == 0
    log_audit(review_db, 'later')
    review_db.commit()
    rows = records(review_db)
    assert rows['itar.printer_address_changed']['_writer'] == 'server_tool'
    assert rows['ip_allowlist_recovered']['_writer'] == 'server_tool'
    assert rows['later'] == {'_writer': 'system'}
    assert verify(review_db.connection())['ok']


def test_only_monitor_and_startup_inserts_get_system(review_db):
    from core.db_utils import _ConnectionAdapter
    from core.filament_ledger import record_ams_measurement, record_weighed_spool
    from core.print_attempts import sqlalchemy_runner
    from core.printer_identity_audit import observe_printer_identity
    from modules.inventory.catalogue import backfill_catalogue_materials
    from modules.inventory.models import FilamentLibrary, Spool
    from modules.inventory.rfid_identity import raw_audit
    from modules.inventory.slot_material_repair import repair_slot_materials
    from modules.printers.bambu_slots import repair_phantom_slots
    from modules.printers.monitors.mqtt_status import observe_bambu_bed

    db = review_db
    connection = db.connection()
    raw = _ConnectionAdapter(connection.connection, connection.dialect.name == 'postgresql')
    run = sqlalchemy_runner(db)
    db.execute(text('UPDATE printers SET bed_x_mm=NULL,bed_y_mm=NULL,slot_count=5 WHERE id=9'))
    observe_bambu_bed(raw, 9, 'H2D', (350, 320))
    observe_printer_identity(connection, 9, 'machine_type', 'P3C')
    repair_phantom_slots(run, 9, {1, 2, 3, 4, 17})
    if connection.dialect.name == 'postgresql':
        # Current PostgreSQL enums reject the legacy free text that needs repair.
        db.execute(text('ALTER TABLE filament_slots ALTER COLUMN filament_type TYPE text'))
    db.execute(text("UPDATE filament_slots SET filament_type='ASA-CF' WHERE printer_id=9"))
    repair_slot_materials(connection)
    filament = FilamentLibrary(brand='Fixture', name='Test', is_custom=False, catalogue_type='ASA-CF',
                               catalogue_code='TEST', material='OTHER')
    db.add(filament)
    db.flush()
    backfill_catalogue_materials(connection)
    spool = Spool(filament_id=filament.id, org_id=1, initial_weight_g=1000, remaining_weight_g=900)
    db.add(spool)
    db.flush()
    raw_audit(raw, 'inventory.rfid_identified', {'spool_id': spool.id})
    record_weighed_spool(run, spool.id, 900)
    record_ams_measurement(run, spool.id, 100, 9)
    add_file(db, 21, 'Bracket.3mf')
    end(db, 'bracket.gcode')
    db.commit()
    rows = records(db)
    for action in ('inventory.rfid_identified', 'job.library_name_matched',
                   'slot-material.normalize', 'filament.catalogue_material_recognized'):
        assert rows[action]['_writer'] == 'system'
    assert '_writer' not in rows['spool.ams_override']
    changes = [json.loads(d) for d in db.scalars(text(
        "SELECT CAST(details AS TEXT) FROM audit_logs WHERE action='printer.observed_config_changed'"))]
    assert {d['field']: d.get('_writer') for d in changes} == {
        'bed_size': 'system', 'machine_type': None, 'slot_count': None,
    }
    assert verify(db.connection())['ok']
