"""Guided settlement reads on the same isolated SQLite and native settlement fixtures."""
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, event, text
from core.schema import bootstrap_database
from tests.test_contracts.test_archive_filament_settlement import (
    settlement_case, archive_case, review_db, preview,  # noqa: F401
)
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
        page = get(case, limit=1)
        all_rows = get(case)['rows']
        assert all(q.lstrip().upper().startswith('SELECT') for q in calls)
    finally:
        event.remove(engine, 'before_cursor_execute', capture)
    stamp, identifier = page['next_after'].split(',')
    assert datetime.fromisoformat(stamp) == datetime.fromisoformat(all_rows[0]['completed_at'])
    assert int(identifier) == first and page['rows'] == all_rows[:1]
    assert page['total'] == client.get('/archives/accounting-summary').json()['unresolved'] == 3
    assert [r['archive_id'] for r in all_rows] == [first, second, archive]
    assert all_rows[-1]['cause']['text'] == 'no_bound_spool'
    assert all((r['balances'][0]['balance_before'], r['balances'][0]['balance_after']) == (1000, 960) for r in all_rows)
    assert all_rows[0]['printer_name'] == 'Settlement test'
    assert get(case, days=32)['total'] == 4
    assert counts() == before
    with engine.begin() as db:
        db.execute(text("UPDATE print_archives SET accounting_state='accounted' WHERE id=:id"), {'id': first})
    next_page = get(case, after=page['next_after'], limit=2)
    assert 'total' not in next_page
    with engine.begin() as db:
        db.execute(text('DELETE FROM print_archives WHERE id=:id'), {'id': first})
    assert get(case, after=page['next_after'], limit=2) == next_page
    for value in ['', '123', 'bad,1', stamp + ',0', stamp + ',abc', stamp + ',1,2', stamp + ',9' + '0'*20]:
        assert client.get(QUEUE, params=dict(after=value)).status_code == 422
    assert next_page['next_after'] is None and next_page['rows'] == all_rows[1:]
    for params in [dict(days=0), dict(days=366), dict(limit=0), dict(limit=51)]:
        assert client.get(QUEUE, params=params).status_code == 422


def test_sources_links_confirmations_and_unknown_slots(case):
    client, engine, archive, _ = case
    def compare(expected, suggested=None):
        row = get(case)['rows'][0]
        preview = client.get(f'/archives/{archive}/filament-settlement').json()
        def values(lines):
            return [(r['grams'], r['amount_source'], r['spool_link']) for r in lines]
        assert values(row['lines']) == expected
        assert values(preview['suggested']) == (suggested if suggested is not None else expected)
        return row

    snapshot(case, [dict(slot_number=1, spool_id=SPOOL)], measured=1040)
    row = compare([(1040, 'measured', 'start_snapshot')])
    assert row['balances'][0]['balance_after'] == -40 and not row['later_balance']
    with engine.begin() as db:
        db.execute(text('UPDATE spools SET created_at=CURRENT_TIMESTAMP'))
        db.execute(text("INSERT INTO tray_confirmations(state_id,slot_id,decision,spool_id) "
                        "SELECT :state,id,'new',991240 FROM filament_slots WHERE printer_id=991240"), {'state': 'a'*32})
    snapshot(case, [dict(slot_number=1, spool_id=None, identity_state='a'*32, estimated_grams=40),
                    dict(slot_number=2, spool_id=SPOOL, estimated_grams=20),
                    dict(slot_number=3, spool_id=SPOOL), dict(slot_number=4, spool_id=None)],
             mqtt_slot_readings={'2': dict(grams=27, initial_weight_g=1000)})
    expected = [(40, 'sliced_estimate', 'confirmed_later'), (20, 'sliced_estimate', 'start_snapshot'),
                (None, 'unknown', 'start_snapshot'), (None, 'unknown', 'not_known')]
    row = compare(expected, expected[1:3])
    assert row['later_balance'] and row['lines'][1]['ams_reading_g'] == 27
    assert row['balances'] == []
    assert not {'manual_usage', 'prior_usage', 'balance_set_after_print', 'not_settleable'} & row.keys()
    snapshot(case, [dict(slot_number=1, spool_id=None, estimated_grams=50)])
    line = compare([(50, 'sliced_estimate', 'not_known')], [])['lines'][0]
    assert line['spool_id'] is line['spool_label'] is None
    snapshot(case, [dict(slot_number=1, spool_id=SPOOL, captured_spool_id=None, estimated_grams=15)])
    compare([(15, 'sliced_estimate', 'confirmed_later')])
    # A change was pending at the start and nobody confirmed it: same spool as the form, with a warning.
    snapshot(case, [dict(slot_number=1, spool_id=SPOOL, identity_state='b'*32, estimated_grams=15)])
    line = compare([(15, 'sliced_estimate', 'change_pending')], [(15, 'sliced_estimate', 'start_snapshot')])['lines'][0]
    assert line['spool_id'] == SPOOL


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
    assert row['hidden_usage'] and row['lines'] == row['balances'] == []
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
    assert 'manual_usage' not in row and not row['hidden_usage']
    review, = preview(case).json()['manual_usage']
    assert review['notes'] == 'Manual note' and review['grams'] == 12
    with engine.begin() as db:
        db.execute(text('UPDATE spools SET org_id=2 WHERE id=991241'))
    user.update(role='viewer', group_id=1, is_superadmin=False)
    row, = get(case)['rows']
    assert row['hidden_usage'] and not row['lines'] and 'manual_usage' not in row
    assert '991241' not in json.dumps(row) and 'Manual note' not in json.dumps(row)


def test_page_cost_is_bounded_and_skips_ineligible_chunks(case):
    _, engine, _, _ = case
    with engine.begin() as db:
        for n in range(8):
            db.execute(text("UPDATE print_archives SET ownership_source='project_import' WHERE id=:id"),
                       {'id': add(db, 4, f'Import {n}')})
        for n in range(12):
            add(db, 3, f'Print {n}')

    def cost(**params):
        calls = []
        def capture(conn, cursor, sql, parameters, *args):
            calls.append(sql)
        event.listen(engine, 'before_cursor_execute', capture)
        try:
            page = get(case, limit=2, **params)
        finally:
            event.remove(engine, 'before_cursor_execute', capture)
        batches = [sql for sql in calls if 'ORDER BY a.completed_at,a.id' in sql]
        assert batches and all('LIMIT' in sql for sql in batches)
        return page, len(calls), len(batches)

    first, queries, chunks = cost()
    assert chunks == 2 and first['total'] == 13
    next_page, next_queries, chunks = cost(after=first['next_after'])
    assert chunks == 1 and 'total' not in next_page
    with engine.begin() as db:
        for n in range(50):
            add(db, 2, f'More {n}')
    larger, more_queries, _ = cost()
    assert larger['total'] == case[0].get('/archives/accounting-summary').json()['unresolved'] == 63
    assert queries == more_queries and larger['rows'] == first['rows']
    assert cost(after=first['next_after']) == (next_page, next_queries, 1)


def test_missing_evidence_and_removed_spool_are_not_private(case, monkeypatch):
    from core import filament_ledger
    monkeypatch.setattr(filament_ledger, 'print_evidence', lambda run, ids: {})
    snapshot(case, [dict(slot_number=1, spool_id=999999, estimated_grams=20)])
    row, = get(case)['rows']
    assert not row['hidden_usage'] and not row['balances']
    line, = row['lines']
    assert line['spool_link'] == 'not_known' and line['spool_id'] is line['spool_label'] is None
    # Even a usage reference to a deleted spool is distinct from a private spool.
    orphan = dict(kind='manual', live=True, spool_id=999999)
    monkeypatch.setattr(filament_ledger, 'print_evidence', lambda run, ids: {pid: ('ask', [orphan]) for pid in ids})
    assert get(case)['rows'] == [row]


def test_sliced_shares_and_one_balance_for_two_slots(case):
    snapshot(case, [dict(slot_number=1, spool_id=SPOOL, estimated_grams=10),
                    dict(slot_number=1, spool_id=SPOOL, estimated_grams=20),
                    dict(slot_number=2, spool_id=SPOOL, estimated_grams=40)],
             measured=99, mqtt_slot_readings={'1': dict(grams=75)})
    with case[1].begin() as db:
        db.execute(text('UPDATE spools SET remaining_weight_g=100'))
        db.execute(text('UPDATE print_archives SET consumption_json=:held'), dict(held=json.dumps([
            dict(slot_number=1, grams_used=30, measured_grams=75),
            dict(slot_number=2, grams_used=40, measured_grams=5)])))
    row, = get(case)['rows']
    assert [(r['grams'], r['ams_reading_g']) for r in row['lines']] == [(30, 75), (40, 5)]
    assert all('balance_after' not in r and r['amount_source'] == 'sliced_estimate' for r in row['lines'])
    assert row['balances'] == [dict(spool_id=SPOOL, balance_before=100, deduction_g=70, balance_after=30)]
    suggestions = preview(case).json()['suggested']
    assert [(r['grams'], r['ams_reading_g']) for r in suggestions] == [(10, 75), (20, 75), (40, 5)]
    assert all(r['amount_source'] == 'sliced_estimate' and 'sliced_grams' not in r for r in suggestions)


def original_fields(case):
    result = preview(case).json()
    for suggestion in result['suggested']:
        suggestion.pop('amount_source')
        suggestion.pop('spool_link')
        suggestion.pop('ams_reading_g', None)
    return result


def test_original_archive_preview(settlement_case):
    reason = 'non_successful_attempt_quantity_unconfirmed'
    assert original_fields(settlement_case) == dict(
        archive_id=settlement_case[2], job_id=7099, accounting_state='unresolved', accounting_reason=reason,
        cause=dict(code=reason, text='not_finished_no_amount', title='The print did not finish and the printer reported no amount',
                   next_step='Settle with the grams used'), settleable=True, not_settleable=None,
        grams=dict(measured=None, sliced_estimate=80), prior_usage=None, manual_usage=[], balance_set_after_print=[],
        suggested=[dict(slot_number=i, spool_id=spool, spool_label=f'Spool {spool}', grams=40, remaining_g=1000)
                   for i, spool in enumerate([7099, 7100], 1)])


def test_original_preview_snapshot_and_balance_cases(case, monkeypatch):
    from modules.archives import settlement_data
    expected = dict(archive_id=case[2], job_id=None, accounting_state='unresolved', accounting_reason='no_bound_spool',
                    cause=dict(code='no_bound_spool', text='no_bound_spool', title='No spool was bound to the slot this print used',
                               next_step='Bind spools on the Printers page; settle this print'),
                    settleable=True, not_settleable=None, grams=dict(measured=None, sliced_estimate=None),
                    prior_usage=None, manual_usage=[], balance_set_after_print=[], suggested=[])
    assert original_fields(case) == expected
    snapshot(case, [dict(slot_number=1, spool_id=SPOOL, identity_state='b'*32, estimated_grams=14)])
    first = dict(slot_number=1, spool_id=SPOOL, spool_label=f'Spool {SPOOL} · Private blue', grams=14, remaining_g=1000)
    assert original_fields(case) == dict(expected, suggested=[first])
    with case[1].begin() as db:
        db.execute(text('UPDATE print_jobs SET spool_snapshot=:data'), dict(data=json.dumps(
            dict(material_plan=dict(allocations=[None], estimated_total=75)))))
    refusal = "This print's start records cannot be read. An administrator must review them before its filament can be settled."
    assert original_fields(case) == dict(expected, settleable=False, not_settleable=refusal,
                                         not_settleable_text='unreadable_start', not_settleable_params={},
                                         cause=dict(code='not_settleable', text='unreadable_start', title=refusal, next_step=''))
    with case[1].begin() as db:
        db.execute(text("INSERT INTO spools(id,filament_id,remaining_weight_g,created_at) "
                        "VALUES(991241,991240,500,'2020-01-01')"))
        db.execute(text("UPDATE print_jobs SET spool_snapshot=:data"), dict(data=json.dumps(dict(slots=[
            dict(spool_id=SPOOL, estimated_grams=14), dict(spool_id=991241, estimated_grams=27)]))))
    legacy = [dict(first, slot_number=None), dict(slot_number=None, spool_id=991241, spool_label='Spool 991241',
                                                 grams=27, remaining_g=500)]
    assert original_fields(case) == dict(expected, suggested=legacy)
    readable = settlement_data.readable_spool
    def numeric_string(*args):
        row = readable(*args)
        return dict(row, remaining_weight_g=str(float(row['remaining_weight_g'])))
    monkeypatch.setattr(settlement_data, 'readable_spool', numeric_string)
    assert original_fields(case) == dict(expected, suggested=[dict(r, remaining_g=str(float(r['remaining_g']))) for r in legacy])


def test_malformed_readings_and_unnumbered_legacy_slots(case):
    client, engine, archive, _ = case
    # A malformed AMS reading is ignored by the queue and by the existing dialog preview.
    for readings in ([1, 2], {'1': 42}, {'1': [27]}, 'x'):
        snapshot(case, [dict(slot_number=1, spool_id=SPOOL, estimated_grams=20)], mqtt_slot_readings=readings)
        line = get(case)['rows'][0]['lines'][0]
        preview = client.get(f'/archives/{archive}/filament-settlement')
        assert preview.status_code == 200, preview.text
        assert 'ams_reading_g' not in line and 'ams_reading_g' not in preview.json()['suggested'][0]
    # Unnumbered legacy slots keep their own sliced amounts; consumption rows cannot be matched to them.
    snapshot(case, [dict(spool_id=SPOOL, estimated_grams=11), dict(spool_id=SPOOL, estimated_grams=22)])
    with engine.begin() as db:
        db.execute(text("UPDATE print_archives SET consumption_json=:rows"),
                   dict(rows=json.dumps([dict(grams_used=14, measured_grams=5), dict(grams_used=27)])))
    lines = get(case)['rows'][0]['lines']
    assert [line['grams'] for line in lines] == [11, 22]
    assert all('ams_reading_g' not in line for line in lines)
