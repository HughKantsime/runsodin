"""Spool history through the real inventory router on SQLite and PostgreSQL."""
import json
from pathlib import Path

import pytest
from sqlalchemy import text

from core.dependencies import get_current_user
from core.models import AuditLog
from tests.test_contracts.cert_D_capture import publish
from tests.test_contracts.test_archive_filament_settlement import archive_case, post, settlement_case  # noqa: F401
from tests.test_contracts.test_education_review_workflow import _principal, review_db  # noqa: F401
from tests.test_contracts.test_inventory_claim_acceptance import inventory_client  # noqa: F401
from tests.test_contracts.test_settlement_review_postgresql import settlement_client
from tests.test_contracts.test_spool_rfid_identity import identity_engine, postgres_server  # noqa: F401

OVERRIDE_REASON = 'The AMS reading differed by more than 10 g and replaced the weight set by the operator.'


@pytest.fixture(autouse=True)
def no_external_notifications(monkeypatch):
    monkeypatch.setattr('modules.notifications.services.check_low_spool', lambda *args: None)


def create(client):
    sid = client.post('/api/spools', json={'filament_id': 990, 'spool_weight_g': 200}).json()['id']
    return sid, f'/api/spools/{sid}'


def history(client, path, **params):
    response = client.get(path + '/history', params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_balance_writers(inventory_client, review_db):
    client = inventory_client
    sid, path = create(client)
    assert history(client, path) == {'rows': [], 'next_cursor': None}
    assert client.post(path + '/use', json={'weight_used_g': 5}).is_success
    assert client.post(path + '/weigh', json={'gross_weight_g': 1100}).is_success
    assert client.patch(path, json={'remaining_weight_g': 800}).is_success
    assert client.patch(path, json={'remaining_weight_g': 850}).is_success
    rows = history(client, path)['rows']
    assert len(rows) == 4
    assert sorted((r['kind'], r['grams']) for r in rows) == [
        ('edit', 100), ('edit', 850), ('manual', 5), ('weigh', 95)]
    assert next(r for r in rows if r['grams'] == 850)['balance_g'] == 850
    assert all(r['actor'] is None for r in rows)
    assert len(client.get(path).json()['usage_history']) == 3


def test_ams_override_replaces_zero_gram_usage(identity_engine, monkeypatch):
    from core.filament_ledger import record_ams_measurement
    from core.print_attempts import sqlalchemy_runner

    with settlement_client(identity_engine, monkeypatch) as (client, engine, _, _):
        path = '/spools/991240'
        assert client.patch(path, json={'remaining_weight_g': 812}).is_success
        with engine.begin() as db:
            assert record_ams_measurement(sqlalchemy_runner(db), 991240, 640, 991240, step_g=10)
        rows = history(client, path)['rows']
        override, = [r for r in rows if r['kind'] == 'ams_override']
        assert (override['before_g'], override['after_g'], override['balance_g']) == (812, 640, 640)
        assert override['grams'] is None
        assert override['reason'] == OVERRIDE_REASON
        assert (override['printer_id'], override['printer_name']) == (991240, 'Settlement test')
        assert sorted(r['kind'] for r in rows) == ['ams', 'ams_override', 'edit']


def test_legacy_ams_override_on_its_own_page(inventory_client, review_db, monkeypatch):
    sid, path = create(inventory_client)
    details = dict(before_g=812, after_g=640, printer_id=9, reason=OVERRIDE_REASON)
    review_db.execute(text("""INSERT INTO spool_usage(spool_id,weight_used_g,notes,used_at)
        VALUES(:sid,0,:reason,CURRENT_TIMESTAMP),(:sid,0,NULL,'2026-01-01 12:00:00'),
              (:sid,0,:other,'2026-01-01 12:00:00'),(:sid,4,:reason,'2026-01-01 12:00:00')"""),
        dict(sid=sid, reason=OVERRIDE_REASON, other=OVERRIDE_REASON + ' Extra notes.'))
    review_db.execute(text("""INSERT INTO audit_logs(entity_type,entity_id,action,details)
        VALUES('spool',:sid,'spool.ams_override',:details)"""), dict(sid=sid, details=json.dumps(details)))
    review_db.commit()
    monkeypatch.setattr('modules.inventory.spool_history.PAGE_SIZE', 1)
    page = history(inventory_client, path)
    override, = page['rows']
    assert (override['kind'], override['reason']) == ('ams_override', OVERRIDE_REASON)
    monkeypatch.setattr('modules.inventory.spool_history.PAGE_SIZE', 50)
    older = history(inventory_client, path, cursor=page['next_cursor'])
    assert [(r['kind'], r['grams']) for r in older['rows']] == [('usage', 4), ('usage', 0), ('usage', 0)]


def test_history_wire_and_audience(inventory_client, review_db):
    client, db = inventory_client, review_db
    sid, path = create(client)
    db.execute(text("UPDATE spools SET created_at='2025-12-31 00:00:00' WHERE id=:sid"), {'sid': sid})
    db.execute(text("""INSERT INTO audit_logs(entity_type,entity_id,action,timestamp,details)
        VALUES('spool',:sid,'inventory.rfid_merged','2026-01-01 08:00:00',:merged),
              ('spool',:sid,'inventory.rfid_binding_undone','2026-01-01 09:00:00',:undone),
              ('spool',:sid,'spool.ams_override','2026-01-01 09:30:00',:override)"""),
        {'sid': sid, 'merged': '{"printer_id":9,"source_spool_id":18}', 'undone': '{"opened_spool_id":19}',
         'override': json.dumps(dict(before_g=812, after_g=640, printer_id=9, reason=OVERRIDE_REASON))})
    db.execute(text("INSERT INTO jobs(id,item_name,status,charged_to_org_id) VALUES(51,'Bracket','completed',1)"))
    db.execute(text("""INSERT INTO spool_usage(spool_id,job_id,charged_printer_id,weight_used_g,used_at,notes)
        VALUES(:sid,51,9,12.6,'2026-01-01T14:00:00Z','auto:archive: private notes'),
              (:sid,NULL,NULL,4,'2026-01-01 13:00:00','Legacy notes'),
              (:sid,NULL,NULL,7,'2026-01-01 12:00:00','Manual weigh adjustment'),
              (:sid,NULL,NULL,8,'2026-01-01 11:00:00','manual: balance edit'),
              (:sid,NULL,NULL,5,'2026-01-01 10:00:00','manual: private notes')"""), {'sid': sid})
    db.execute(text("""INSERT INTO spool_weight_readings(spool_id,kind,printer_id,grams,recorded_at)
        VALUES(:sid,'ams',9,401,'2026-01-01 15:00:00'),(:sid,'runout',9,NULL,'2026-01-01 16:00:00')"""), {'sid': sid})
    db.commit()
    viewer = {'id': 1, 'role': 'viewer', 'group_id': 1}
    client.app.dependency_overrides[get_current_user] = lambda: viewer
    page = history(client, path)
    assert [r['kind'] for r in page['rows']] == [
        'runout', 'ams', 'print', 'usage', 'weigh', 'edit', 'manual', 'ams_override', 'rfid_undo', 'rfid_merge']
    assert page['rows'][-1]['printer_name'] == 'P1S-09'
    assert all(r['balance_g'] is None and r['grams'] is None for r in page['rows'][-2:])
    row = page['rows'][2]
    assert (row['job_id'], row['job_name'], row['printer_id'], row['printer_name']) == (51, 'Bracket', 9, 'P1S-09')
    assert 'notes' not in str(page)
    assert page['rows'][1]['balance_g'] == 401
    publish(Path(__file__).resolve().parents[2] / 'frontend/src/test-fixtures/spool-history-wire.json', page)

    from core.models import SystemConfig
    restrictions = SystemConfig(key='rbac_permissions', value={'page_access': {'jobs': [], 'printers': []}})
    db.add(restrictions)
    db.commit()
    restricted = history(client, path)
    assert 'Bracket' not in str(restricted) and 'P1S-09' not in str(restricted)
    assert restricted['rows'][7]['printer_id'] is None
    db.delete(restrictions)
    db.commit()
    viewer.update(_auth_kind='user_api_token', _token_scopes=['read:spools'])
    assert 'Bracket' not in str(history(client, path)) and 'P1S-09' not in str(history(client, path))
    viewer.update(_token_scopes=['read:jobs'])
    assert client.get(path + '/history').status_code == 403
    viewer.update(_token_scopes=['read:spools', 'read:jobs', 'read:printers'], group_id=2)
    assert client.get(path + '/history').status_code == 404
    db.execute(text("INSERT INTO spools(id,filament_id,org_id) VALUES(123,990,NULL)"))
    db.execute(text("INSERT INTO spool_usage(spool_id,job_id,charged_printer_id,weight_used_g) VALUES(123,51,9,5)"))
    db.commit()
    hidden = history(client, '/api/spools/123')['rows'][0]
    assert all(hidden[key] is None for key in ('job_id', 'job_name', 'printer_id', 'printer_name'))


def test_history_pages_with_ties_and_new_usage(inventory_client, review_db):
    sid, path = create(inventory_client)
    insert = text("INSERT INTO spool_usage(spool_id,weight_used_g,used_at) VALUES(:sid,:g,:at)")
    review_db.execute(insert, [dict(sid=sid, g=i, at='2026-01-01 12:00:00') for i in range(1, 202)])
    review_db.commit()
    page = history(inventory_client, path)
    review_db.execute(insert, dict(sid=sid, g=202, at='2026-01-01 12:01:00'))
    review_db.commit()
    rows = []
    while page['next_cursor']:
        assert len(page['rows']) == 50 and len(rows) < 201
        rows.extend(page['rows'])
        page = history(inventory_client, path, cursor=page['next_cursor'])
    assert [r['grams'] for r in rows + page['rows']] == list(range(201, 0, -1))
    assert inventory_client.get(path + '/history?cursor=bad').status_code == 422


@pytest.fixture
def audited_spool(inventory_client, review_db):
    from core.audit_actor import RequestAuditScope, bind_verified_actor

    _, path = create(inventory_client)
    user = _principal(3, 'admin', None)
    inventory_client.app.dependency_overrides[get_current_user] = lambda: user
    scope = RequestAuditScope(None)
    scope.register(review_db)
    bind_verified_actor(review_db, {'id': 3, 'username': 'Casey', '_auth_kind': 'session_jwt'})
    try:
        yield inventory_client, path, user
    finally:
        scope.clear()


def test_history_audited_balances_and_actor_visibility(audited_spool):
    client, path, user = audited_spool
    assert client.post(path + '/use', json={'weight_used_g': 11}).is_success
    assert client.patch(path, json={'remaining_weight_g': 800}).is_success
    assert client.patch(path, json={'remaining_weight_g': 820}).is_success
    user.update(id=1, role='viewer', group_id=1)
    assert 'Casey' not in str(history(client, path))
    user.update(role='admin', group_id=None, _token_scopes=['read:spools'])
    assert 'Casey' not in str(history(client, path))
    user.update(_token_scopes=['read'])
    rows = history(client, path)['rows']
    assert sorted((r['grams'], r['actor'], r['balance_g']) for r in rows) == [
        (11, 'Casey', 989), (189, 'Casey', 800), (820, 'Casey', 820)]


@pytest.mark.parametrize('extra,stored', [
    ({}, 'manual:'),
    ({'notes': 'purge line'}, 'manual: purge line'),
    ({'notes': 'weigh adjustment'}, 'manual: weigh adjustment'),
    ({'notes': 'balance edit'}, 'manual: balance edit'),
])
def test_manual_use_links_the_stored_usage(audited_spool, review_db, extra, stored):
    client, path, _ = audited_spool
    assert client.post(path + '/use', json={'weight_used_g': 11, **extra}).is_success
    usage, = client.get(path).json()['usage_history']
    assert usage['notes'] == stored
    row, = history(client, path)['rows']
    assert (row['kind'], row['actor'], row['balance_g']) == ('manual', 'Casey', 989)
    audit = review_db.query(AuditLog).filter_by(action='use').one()
    assert audit.details == {'weight_used_g': 11, 'remaining': 989, 'usage_id': usage['id']}


def test_manual_use_without_usage_id(audited_spool, review_db, monkeypatch):
    from core import filament_ledger

    record = filament_ledger.record_manual_usage

    def record_without_id(*args, **kwargs):
        result = record(*args, **kwargs)
        del result['usage_id']
        return result

    monkeypatch.setattr(filament_ledger, 'record_manual_usage', record_without_id)
    client, path, _ = audited_spool
    assert client.post(path + '/use', json={'weight_used_g': 11}).is_success
    audit = review_db.query(AuditLog).filter_by(action='use').one()
    assert audit.details == {'weight_used_g': 11, 'remaining': 989}


def test_same_second_uses_keep_their_actors_across_pages(audited_spool, review_db, monkeypatch):
    from core.audit_actor import bind_verified_actor

    client, path, user = audited_spool
    monkeypatch.setattr('modules.inventory.spool_history.PAGE_SIZE', 1)
    # Repeat if the two real requests straddled a second boundary.
    for _ in range(3):
        for uid, name in [(3, 'Casey'), (2, 'Morgan')]:
            user.update(id=uid, username=name)
            bind_verified_actor(review_db, user)
            assert client.post(path + '/use', json={'weight_used_g': 11}).is_success
        first = history(client, path)
        second = history(client, path, cursor=first['next_cursor'])
        newest, previous = first['rows'] + second['rows']
        if newest['at'][:19] == previous['at'][:19]:
            break
    else:
        pytest.fail('Could not record two uses in the same second')
    remaining = client.get(path).json()['remaining_weight_g']
    assert (newest['actor'], newest['balance_g']) == ('Morgan', remaining)
    assert (previous['actor'], previous['balance_g']) == ('Casey', remaining + 11)


def test_weigh_does_not_inherit_a_manual_audit(audited_spool):
    client, path, _ = audited_spool
    assert client.post(path + '/use', json={'weight_used_g': 11, 'notes': 'weigh adjustment'}).is_success
    assert client.post(path + '/weigh', json={'gross_weight_g': 1178}).is_success
    rows = history(client, path)['rows']
    assert sorted((r['kind'], r['grams'], r['actor'], r['balance_g']) for r in rows) == [
        ('manual', 11, 'Casey', 989), ('weigh', 11, None, None)]


@pytest.mark.parametrize('case', ['legacy', 'other_spool', 'other_action'])
def test_usage_requires_its_own_scoped_audit(audited_spool, review_db, case):
    client, path, _ = audited_spool
    assert client.post(path + '/use', json={'weight_used_g': 11, 'notes': 'use'}).is_success
    audit = review_db.query(AuditLog).filter_by(action='use').one()
    if case == 'legacy':
        audit.details = {'weight_used_g': 11, 'remaining': 989}
    elif case == 'other_spool':
        audit.entity_id, _ = create(client)
    else:
        audit.action = 'update'
    review_db.commit()
    row, = history(client, path)['rows']
    assert (row['actor'], row['balance_g']) == (None, None)


def test_missing_creation_time_keeps_usage_without_audits(audited_spool, review_db):
    from sqlalchemy import false
    from modules.inventory.models import Spool
    from modules.inventory.spool_history import _audit_scope

    client, path, _ = audited_spool
    assert client.post(path + '/use', json={'weight_used_g': 11, 'notes': 'use'}).is_success
    assert client.patch(path, json={'remaining_weight_g': 1050}).is_success
    spool = review_db.query(Spool).one()
    spool.created_at = None
    review_db.commit()
    row, = history(client, path)['rows']
    assert (row['kind'], row['grams'], row['actor'], row['balance_g']) == ('manual', 11, None, None)
    assert _audit_scope(spool)[0] is false()


def test_reused_spool_id_does_not_inherit_audit(inventory_client, review_db):
    sid, path = create(inventory_client)
    assert inventory_client.patch(path, json={'remaining_weight_g': 1050}).is_success
    assert history(inventory_client, path)['rows'][0]['balance_g'] == 1050
    review_db.execute(text('DELETE FROM spools WHERE id=:id'), {'id': sid})
    review_db.commit()
    assert create(inventory_client)[0] == sid
    assert history(inventory_client, path)['rows'] == []


def test_first_balance_and_increased_weighing(inventory_client, review_db):
    sid, path = create(inventory_client)
    review_db.execute(text('UPDATE spools SET remaining_weight_g=NULL WHERE id=:id'), {'id': sid})
    review_db.commit()
    assert inventory_client.patch(path, json={'remaining_weight_g': 200}).is_success
    assert inventory_client.post(path + '/weigh', json={'gross_weight_g': 500}).is_success
    assert inventory_client.get(path).json()['remaining_weight_g'] == 300
    # The weighing raised the balance but left no historical amount.
    assert [(r['kind'], r['balance_g']) for r in history(inventory_client, path)['rows']] == [('edit', 200)]


def test_settlement_actor_only_from_visible_archive(inventory_client, settlement_case):
    case = settlement_case
    assert post(case, entries=[{'spool_id': 7099, 'grams': 40}]).is_success
    archive = case[0].get(f'/archives/{case[2]}').json()
    row, = history(inventory_client, '/api/spools/7099')['rows']
    assert row['kind'] == 'print' and row['grams'] == 40
    assert row['actor'] == archive['accounting_settled']['by'] == 'admin'
    user = dict(case[3], _token_scopes=['read:spools'])
    inventory_client.app.dependency_overrides[get_current_user] = lambda: user
    assert history(inventory_client, '/api/spools/7099')['rows'][0]['actor'] is None


def test_settlement_visibility_cannot_expand_requested_ids(settlement_case, review_db, monkeypatch):
    from modules.archives.services import settlement_actors

    assert post(settlement_case, entries=[{'spool_id': 7099, 'grams': 40}]).is_success
    monkeypatch.setattr('modules.archives.access.archive_visibility', lambda user: ('0=1 OR 1=1', {}))
    assert settlement_actors(review_db, settlement_case[3], [-1]) == {}


def test_education_shared_spool_hides_classmate_job_and_actor(
        inventory_client, settlement_case, review_db, education_license):
    client, _, archive_id, user = settlement_case
    # New Education settlements are refused. Give a recorded settlement the
    # existing fixture's Education job, file and submission for the read test.
    assert post(settlement_case, entries=[{'spool_id': 7099, 'grams': 40}]).is_success
    review_db.execute(text("""INSERT INTO education_cost_center_grants
        (org_id,cost_center_id,user_id,role,state,granted_by) VALUES (1,7,4,'student','active',3)"""))
    review_db.execute(text("UPDATE education_upload_operations SET final_path='/opaque/upload-1.3mf' WHERE operation_id='upload-1'"))
    review_db.execute(text("UPDATE print_archives SET job_id=13,print_file_id=11,education_submission_id=14 WHERE id=:id"),
                      {'id': archive_id})
    review_db.execute(text("UPDATE print_jobs SET scheduled_job_id=13 WHERE id=7099"))
    review_db.execute(text("UPDATE spool_usage SET job_id=13 WHERE print_job_id=7099"))
    review_db.commit()
    inventory_client.app.dependency_overrides[get_current_user] = lambda: user
    user.update(_principal(4))
    assert client.get(f'/archives/{archive_id}').status_code == 404
    row, = history(inventory_client, '/api/spools/7099')['rows']
    assert (row['kind'], row['grams']) == ('print', 40)
    assert (row['job_id'], row['job_name'], row['actor']) == (None, None, None)

    user.update(_principal(2))
    assert client.get(f'/archives/{archive_id}').status_code == 200
    row, = history(inventory_client, '/api/spools/7099')['rows']
    assert (row['job_id'], row['job_name'], row['actor']) == (13, 'Class Gear', 'admin')
