"""Guided settlement reads on the same isolated SQLite and native settlement fixtures."""
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, event, text
from core.schema import bootstrap_database
from tests.test_contracts.test_settlement_review_postgresql import (
    pg_engine, pg_settlement, settlement_client,  # noqa: F401
)

QUEUE = '/archives/settlement-queue'
SPOOL = 991240


@pytest.fixture
def sqlite_case(tmp_path, monkeypatch):
    engine = create_engine('sqlite:///' + str(tmp_path / 'queue.db'))
    try:
        bootstrap_database(engine)
        with settlement_client(engine, monkeypatch) as case:
            yield case
    finally:
        engine.dispose()


@pytest.fixture(params=['sqlite_case', pytest.param('pg_settlement', marks=pytest.mark.postgresql)])
def case(request):
    client, engine, archive, user = request.getfixturevalue(request.param)
    now = datetime.utcnow()
    with engine.begin() as db:
        db.execute(text('UPDATE print_archives SET completed_at=:ended'), {'ended': now - timedelta(days=1)})
        db.execute(text('UPDATE print_jobs SET started_at=:started'), {'started': now - timedelta(days=2)})
        db.execute(text("UPDATE spools SET created_at=:created,color_name='Private blue'"),
                   {'created': now - timedelta(days=5)})
    return client, engine, archive, user


def get(case, **params):
    response = case[0].get(QUEUE, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def snapshot(case, slots, measured=None, **extra):
    with case[1].begin() as db:
        db.execute(text("UPDATE print_jobs SET spool_snapshot=:snapshot,filament_used_g=:grams"),
                   dict(snapshot=json.dumps(dict(material_plan=dict(allocations=slots), **extra)), grams=measured))


def add(db, days, name):
    ended = datetime.utcnow().replace(microsecond=0, second=0, minute=0) - timedelta(days=days)
    pid = db.execute(text("INSERT INTO print_jobs(printer_id,status,started_at,ended_at,spool_snapshot,filament_used_g) "
                          "VALUES(991240,'failed',:started,:ended,:snapshot,40) RETURNING id"),
                     dict(started=ended - timedelta(hours=1), ended=ended,
                          snapshot=json.dumps(dict(slots=[dict(slot_number=1, spool_id=SPOOL)])))).scalar_one()
    return db.execute(text("INSERT INTO print_archives(print_job_id,printer_id,print_name,ownership_state,"
                           "accounting_state,completed_at) VALUES(:pid,991240,:name,'known','unresolved',:ended) RETURNING id"),
                      dict(pid=pid, name=name, ended=ended)).scalar_one()


def test_order_paging_window_counts_and_read_only(case):
    client, engine, archive, _ = case
    snapshot(case, [dict(slot_number=1, spool_id=SPOOL)], measured=40)
    with engine.begin() as db:
        first = add(db, 3, 'First')
        second = add(db, 3, 'Second')
        add(db, 31, 'Old')
        add(db, -1, 'Future')
        db.execute(text("UPDATE print_archives SET ownership_source='project_import' WHERE id=:id"),
                   {'id': add(db, 2, 'Import')})
        db.execute(text("UPDATE print_archives SET education_submission_id=123 WHERE id=:id"),
                   {'id': add(db, 2, 'School')})
        db.execute(text("UPDATE print_archives SET print_job_id=NULL WHERE id=:id"), {'id': add(db, 2, 'Missing')})
    def counts():
        with engine.connect() as db:
            return [db.execute(text('SELECT count(*) FROM ' + table)).scalar_one() for table in
                    ('spool_usage', 'print_archives', 'print_jobs', 'print_filament_evidence', 'audit_logs', 'spools')]
    before = counts()
    calls = []
    def capture(conn, cursor, sql, *args):
        calls.append(sql)
    event.listen(engine, 'before_cursor_execute', capture)
    try:
        page = get(case, after_id='', limit=1)
        one = len(calls)
        calls.clear()
        all_rows = get(case)['rows']
        assert len(calls) == one and all(q.lstrip().upper().startswith('SELECT') for q in calls)
    finally:
        event.remove(engine, 'before_cursor_execute', capture)
    assert page['next_after'] == first and page['rows'] == all_rows[:1]
    assert page['total'] == client.get('/archives/accounting-summary').json()['unresolved'] == 3
    assert [r['archive_id'] for r in all_rows] == [first, second, archive]
    assert all((r['lines'][0]['balance_before'], r['lines'][0]['balance_after']) == (1000, 960) for r in all_rows)
    assert all_rows[0]['printer_name'] == 'Settlement test'
    assert get(case, days=32)['total'] == 4
    assert counts() == before
    with engine.begin() as db:
        db.execute(text("UPDATE print_archives SET accounting_state='accounted' WHERE id=:id"), {'id': first})
    next_page = get(case, after_id=first, limit=2)
    assert next_page['next_after'] is None and next_page['rows'] == all_rows[1:]
    for params in [dict(days=0), dict(days=366), dict(limit=0), dict(limit=51)]:
        assert client.get(QUEUE, params=params).status_code == 422


def test_sources_links_confirmations_and_unknown_slots(case):
    client, engine, archive, _ = case
    def compare(expected):
        row = get(case)['rows'][0]
        preview = client.get(f'/archives/{archive}/filament-settlement').json()
        def values(lines):
            return [(r['grams'], r['amount_source'], r['spool_link']) for r in lines]
        assert values(row['lines']) == expected
        assert values(preview['suggested']) == [item for item in expected if item[-1] != 'not_known']
        return row

    snapshot(case, [dict(slot_number=1, spool_id=SPOOL)], measured=1040)
    row = compare([(1040, 'measured', 'start_snapshot')])
    assert row['lines'][0]['balance_after'] == -40 and not row['later_balance']
    with engine.begin() as db:
        db.execute(text('UPDATE spools SET created_at=CURRENT_TIMESTAMP'))
        db.execute(text("INSERT INTO tray_confirmations(state_id,slot_id,decision,spool_id) "
                        "SELECT :state,id,'new',991240 FROM filament_slots WHERE printer_id=991240"), {'state': 'a'*32})
    snapshot(case, [dict(slot_number=1, spool_id=None, identity_state='a'*32, estimated_grams=40),
                    dict(slot_number=2, spool_id=SPOOL, estimated_grams=20),
                    dict(slot_number=3, spool_id=SPOOL), dict(slot_number=4, spool_id=None)],
             mqtt_slot_readings={'2': dict(grams=27, initial_weight_g=1000)})
    row = compare([(40, 'sliced_estimate', 'confirmed_later'), (27, 'ams_reading', 'start_snapshot'),
                   (None, 'unknown', 'start_snapshot'), (None, 'unknown', 'not_known')])
    assert row['later_balance'] and row['balance_set_after_print'][0]['how'] == 'added'
    for line in row['lines'][2:]:
        assert line['balance_before'] is line['balance_after'] is None
    snapshot(case, [dict(slot_number=1, spool_id=None, estimated_grams=50)])
    line = compare([(50, 'sliced_estimate', 'not_known')])['lines'][0]
    assert line['spool_id'] is line['spool_label'] is line['balance_before'] is line['balance_after'] is None


def test_visibility_and_scope(case):
    client, engine, _, user = case
    user.update(role='viewer', is_superadmin=False, group_id=1, _auth_kind='user_api_token',
                _token_scopes=['read:jobs'])
    assert client.get(QUEUE).status_code == 403
    user.update(_token_scopes=['read:spools'])
    assert client.get(QUEUE).status_code == 403
    user.update(_token_scopes=['read:jobs', 'read:spools'])
    snapshot(case, [dict(slot_number=1, spool_id=SPOOL)], measured=123)
    with engine.begin() as db:
        db.execute(text("UPDATE spools SET org_id=2"))
        db.execute(text('UPDATE print_archives SET org_id=2 WHERE id=:id'), {'id': add(db, 2, 'Foreign')})
    row, = get(case)['rows']
    assert row['hidden_usage'] and row['lines'] == row['manual_usage'] == row['balance_set_after_print'] == []
    assert 'Private blue' not in json.dumps(row) and 'spool_id' not in json.dumps(row)
    snapshot(case, [], content_owner=dict(education_submission_id=13))
    assert get(case)['total'] == 0


def test_manual_review_is_visible_only_with_spool_access(case):
    client, engine, archive, user = case
    snapshot(case, [dict(slot_number=1, spool_id=SPOOL)], measured=42)
    with engine.begin() as db:
        db.execute(text("INSERT INTO spools(id,filament_id,remaining_weight_g) VALUES(991241,991240,300)"))
        db.execute(text("INSERT INTO spool_usage(spool_id,weight_used_g,used_at,notes) "
                        "VALUES(991241,12,CURRENT_TIMESTAMP,'Manual note')"))
        db.execute(text("INSERT INTO print_filament_evidence(print_job_id,kind,source,usage_id,spool_id,grams,used_at) "
                        "SELECT 991240,'manual','manual',id,spool_id,weight_used_g,used_at FROM spool_usage"))
    row, = get(case)['rows']
    review, = row['manual_usage']
    assert review['notes'] == 'Manual note' and review['grams'] == 12
    preview = client.get(f'/archives/{archive}/filament-settlement').json()
    assert preview['manual_usage'][0]['usage_id'] == review['usage_id']
    with engine.begin() as db:
        db.execute(text('UPDATE spools SET org_id=2 WHERE id=991241'))
    user.update(role='viewer', group_id=1, is_superadmin=False)
    row, = get(case)['rows']
    assert row['hidden_usage'] and not row['lines'] and not row['manual_usage']
    assert '991241' not in json.dumps(row) and 'Manual note' not in json.dumps(row)
