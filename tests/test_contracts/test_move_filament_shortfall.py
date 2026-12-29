"""Move only the unfilled portion of an existing print deduction."""
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from core import filament_ledger as ledger
from core.print_attempts import bind_print_attempt, sqlalchemy_runner
from core.traceability_materials import rendered_usage
from modules.archives import filament_settlement, filament_shortfall
from modules.jobs.cost_actual import load_attempts
from tests.test_contracts.test_accept_filament_shortfall import accept, case, detail, records  # noqa: F401
from tests.test_contracts.test_archive_filament_settlement import post, query, write
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401
from tests.test_contracts.test_filament_correction_http import correct, preview, undo

pytestmark = pytest.mark.parametrize('native_engine', [
    'sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql),
], indirect=True)

A, B, C = 991240, 991241, 991242
# settlement_client seeds the physical print from noon to 13:00 UTC.
START = datetime(2026, 10, 11, 12)
END = START + timedelta(hours=1)
CHARGE = END + timedelta(hours=1)


@pytest.fixture(autouse=True)
def fixed_times(monkeypatch):
    monkeypatch.setattr(ledger, '_now', lambda: CHARGE)
    for module, at in [(filament_settlement, CHARGE), (filament_shortfall, CHARGE + timedelta(hours=1))]:
        clock = Mock()
        clock.now.return_value = at.replace(tzinfo=timezone.utc)
        monkeypatch.setattr(module, 'datetime', clock)


def prepare_rolls(case):
    write(case, "UPDATE print_archives SET filament_used_grams=516.19")
    write(case, "UPDATE spools SET remaining_weight_g=350 WHERE id=991240")
    write(case, "UPDATE filament_library SET material='PLA'")
    write(case, "INSERT INTO filament_library(id,brand,name,material) VALUES(991241,'Fixture','PETG','PETG')")
    write(case, "UPDATE spools SET filament_id=991241 WHERE id=991241")


@pytest.fixture
def charged(case):
    prepare_rolls(case)
    write(case, "UPDATE spools SET remaining_weight_g=500 WHERE id=991241")
    response = post(case, entries=[dict(spool_id=A, grams=516.19)])
    assert response.status_code == 200, response.text
    assert response.json()['accounting_state'] == 'reconciliation_required'
    return case


@pytest.fixture
def measured(charged):
    write(charged, """UPDATE spools SET remaining_weight_g=830,remaining_measured_g=830,
        remaining_measured_printer_id=991240,remaining_measured_at='2026-10-11 12:59:59' WHERE id=991241""")
    write(charged, """INSERT INTO spool_weight_readings(spool_id,kind,printer_id,grams,recorded_at) VALUES
        (991241,'ams',991240,990,'2026-10-11 12:30:00'),(991241,'ams',991240,830,'2026-10-11 12:59:59')""")
    return charged


def move(case, source=A, target=B, **kwargs):
    return case[0].post(f'/archives/{case[2]}/move-filament-shortfall',
                        json=dict(from_spool_id=source, to_spool_id=target, **kwargs))


def options(case):
    return case[0].get(f'/archives/{case[2]}/filament-shortfall-options')


def snapshot(case):
    return (records(case), query(case, 'SELECT * FROM print_archives'),
            query(case, 'SELECT * FROM audit_logs ORDER BY id'),
            query(case, 'SELECT * FROM filament_corrections ORDER BY id'))


def balances(case):
    return query(case, 'SELECT id,remaining_weight_g FROM spools ORDER BY id')


def move_audit(case):
    audit, = query(case, """SELECT details FROM audit_logs WHERE action='archive.filament_shortfall_moved'
        AND entity_type='print_archive' AND entity_id=:id""", dict(id=case[2]))
    return json.loads(audit.details) if isinstance(audit.details, str) else audit.details


def test_ams_move_keeps_total_claim_and_both_materials(measured):
    case = measured
    assert detail(case)['shortfall_movable']
    assert case[0].get('/archives?accounting=reconciliation_required').json()['items'][0]['shortfall_movable']
    case[3].update(_auth_kind='user_api_token', _token_id=42, _token_scopes=['write:spools', 'read:jobs'])
    response = move(case, note='  Replaced roll  ')
    assert response.status_code == 200, response.text
    assert response.json() == dict(archive_id=case[2], accounting_state='accounted',
                                   accounting_reason='operator_moved_shortfall', balance_changed=True)
    assert balances(case) == [(A, 0), (B, 823.81)]
    rows = query(case, 'SELECT * FROM spool_usage ORDER BY spool_id')
    assert [(r.spool_id, r.weight_used_g, r.print_job_id) for r in rows] == [(A, 350, A), (B, 166.19, A)]
    assert [str(row.used_at) for row in rows] == [str(CHARGE), str(END)]
    assert ledger.row_kind(rows[1].notes) == 'ledger' and str(A) in rows[1].notes
    assert query(case, 'SELECT COUNT(*) FROM print_filament_evidence WHERE claim=1') == [(1,)]
    assert query(case, """SELECT usage_id,grams FROM print_filament_evidence
        WHERE kind='usage' AND spool_id=991241 AND source='archive'""") == [(rows[1].id, 166.19)]
    assert query(case, 'SELECT filament_used_grams,cost_estimate FROM print_archives') == [(516.19, 3.5)]
    shown = detail(case)
    assert not shown['shortfall_movable'] and not shown['shortfall_closable']
    assert shown['accounting_settled']['by'] == 'settle-test'
    assert shown['materials'] == [dict(material='PLA', grams=350), dict(material='PETG', grams=166.19)]
    first, second = json.loads(query(case, 'SELECT consumption_json FROM print_archives')[0][0])
    actor = dict(settled_by_user_id=A, settled_by_token_id=42, settled_auth_kind='user_api_token',
                 settled_at=shown['accounting_settled']['at'])
    assert first == dict(spool_id=A, grams_used=350, deducted_now_g=350, inventory_shortfall_g=0,
                         shortfall_moved_g=166.19, shortfall_moved_to=B, quantity_provenance='operator_settled',
                         counted_usage_ids=[], remaining_unknown=False, **actor)
    assert second == dict(spool_id=B, grams_used=166.19, quantity_provenance='operator_moved_shortfall',
                          inventory_shortfall_g=0, remaining_unknown=False, shortfall_moved_from=A, **actor)
    assert move_audit(case) == {'_writer': 'system', 'from': A, 'to': B, 'grams': 166.19, 'note': 'Replaced roll',
                                'state': 'accounted', 'balance_changed': True}
    before = snapshot(case)
    assert move(case).json()['detail']['code'] == 'not_flagged'
    assert snapshot(case) == before


@pytest.mark.parametrize('reading,balance,at', [
    ('weighed', 600, END + timedelta(minutes=15)), ('edited', 550, END + timedelta(minutes=30)),
    ('ams', 120, END + timedelta(minutes=45)), ('ams', 120, END),
])
def test_move_correction_and_undo_keep_newer_balance(charged, monkeypatch, reading, balance, at):
    case = charged
    assert str(query(case, 'SELECT used_at FROM spool_usage')[0][0]) == str(CHARGE)
    with case[1].begin() as db, monkeypatch.context() as clock:
        clock.setattr(ledger, '_now', lambda: at)
        run = sqlalchemy_runner(db)
        if reading == 'ams':
            assert ledger.record_ams_measurement(run, B, balance, A)
        elif reading == 'edited':
            ledger.record_balance_edit(run, B, balance)
        else:
            ledger.record_weighed_spool(run, B, balance)
    changes = []
    monkeypatch.setattr(ledger, 'weight_changed', lambda *args: changes.append(args))
    response = move(case)
    assert response.status_code == 200, response.text
    assert not changes
    assert response.json()['balance_changed'] is False
    assert move_audit(case)['balance_changed'] is False
    assert balances(case) == [(A, 0), (B, balance)]
    usage = query(case, """SELECT u.weight_used_g,u.used_at,e.used_at FROM spool_usage u
        JOIN print_filament_evidence e ON e.usage_id=u.id WHERE u.print_job_id=991240 AND u.spool_id=991241""")
    assert [(grams, str(used), str(evidence)) for grams, used, evidence in usage] == [(166.19, str(END), str(END))]
    shown = detail(case)
    assert shown['accounting_state'] == 'accounted'
    first, second = shown['consumption']
    assert 'balance_kept' not in first
    assert second['spool_id'] == B and second['balance_kept'] is True and second['inventory_shortfall_g'] == 0
    response = correct(case, 100, B)
    assert response.status_code == 200, response.text
    change, = response.json()['spools']
    assert change['reason'] == 'A newer balance was kept.'
    assert not change['balance_changed'] and change['returned_g'] == 0
    assert balances(case) == [(A, 0), (B, balance)]
    assert detail(case)['consumption'][1]['grams_used'] == 100
    response = undo(case)
    assert response.status_code == 200, response.text
    assert response.json()['spools'][0]['balance_changed'] is False
    assert balances(case) == [(A, 0), (B, balance)]
    assert detail(case)['consumption'] == shown['consumption']


def test_missing_print_end_uses_charge_time(charged, monkeypatch):
    write(charged, 'UPDATE print_jobs SET ended_at=NULL')
    with charged[1].begin() as db, monkeypatch.context() as clock:
        clock.setattr(ledger, '_now', lambda: END + timedelta(minutes=30))
        ledger.record_weighed_spool(sqlalchemy_runner(db), B, 600)
    assert move(charged).json()['balance_changed'] is True
    assert balances(charged) == [(A, 0), (B, 433.81)]
    assert str(query(charged, 'SELECT used_at FROM spool_usage WHERE spool_id=991241')[0][0]) == str(CHARGE)


def test_weighed_roll_after_keep_and_cost_reader(case, monkeypatch):
    prepare_rolls(case)
    write(case, """INSERT INTO jobs(id,item_name,printer_id,status,quantity,hold,created_at,charged_to_org_id,submitted_by)
        VALUES(991240,'Fixture',991240,'failed',1,FALSE,'2026-10-01',1,991240)""")
    write(case, 'UPDATE print_jobs SET scheduled_job_id=991240')
    # Even a reset exactly at the print's end must leave both print-linked rows on attempt zero.
    write(case, """INSERT INTO audit_logs(timestamp,action,entity_type,entity_id)
        VALUES(:end,'job.reset','job',991240)""", dict(end=END))
    with case[1].begin() as db:
        run = sqlalchemy_runner(db)
        bind_print_attempt(run, A, A, seq=0)
        with monkeypatch.context() as clock:
            clock.setattr(ledger, '_now', lambda: START - timedelta(minutes=10))
            ledger.record_weighed_spool(run, B, 500)
        deduction, = ledger.record_print_usage(run, A, source='archive', grams_by_spool={A: 516.19}).deductions
    entries = [dict(spool_id=A, grams_used=516.19, inventory_shortfall_g=deduction['shortfall_g'],
                    quantity_provenance='sliced_confirmed', remaining_unknown=False)]
    write(case, """UPDATE print_archives SET accounting_state='reconciliation_required',
        accounting_reason='inventory_shortfall',consumption_json=:entries""", dict(entries=json.dumps(entries)))
    assert accept(case).status_code == 200
    assert detail(case)['shortfall_movable']
    result = move(case).json()
    assert result['accounting_reason'] == 'operator_moved_shortfall' and result['balance_changed'] is True
    assert balances(case) == [(A, 0), (B, 333.81)]
    rows = query(case, 'SELECT job_id,used_at FROM spool_usage WHERE print_job_id=991240 ORDER BY spool_id')
    assert rows[1].job_id == A and [str(row.used_at) for row in rows] == [str(CHARGE), str(END)]
    with case[1].connect() as db:
        run = sqlalchemy_runner(db)
        attempt = ledger.print_attempt(run, A, A)
        assert attempt.end == END.replace(tzinfo=timezone.utc)
        assert list(ledger._attempt_rows(run, A, attempt, ('ledger',))) == [A, A]
        assert ledger.prior_attempt_usage(run, A, A) == ledger.MARKER
        assert ledger.prior_attempt_usage(run, A) is None
        usage = load_attempts(db, [A])[A][0]['usage']
        traced = rendered_usage(db, dict(id=A, charged_to_org_id=1), dict(attempt=0))
        assert [(r['material'], r['weight_used_g']) for r in traced] == [('PLA', 350), ('PETG', 166.19)]
    assert [(row['spool_id'], row['grams']) for row in usage] == [(A, 350), (B, 166.19)]
    assert usage[1]['provenance'] == 'operator_moved_shortfall'
    response = correct(case, 100, B)
    assert response.status_code == 200, response.text
    assert response.json()['spools'][0]['returned_g'] == 66.19
    assert balances(case) == [(A, 0), (B, 400)]


def test_multiple_shortfalls_keep_other_entries_and_show_latest_actor(case):
    write(case, 'UPDATE spools SET remaining_weight_g=10')
    write(case, 'INSERT INTO spools(id,filament_id,org_id,remaining_weight_g) VALUES(991242,991240,1,500)')
    assert post(case, entries=[dict(spool_id=A, grams=40), dict(spool_id=B, grams=15)]).status_code == 200
    before = detail(case)
    assert len(options(case).json()['entries']) == 2
    assert move(case, B, C).json()['accounting_state'] == 'reconciliation_required'
    after = detail(case)
    assert after['consumption'][0] == before['consumption'][0]
    assert after['accounting_settled']['at'] > before['accounting_settled']['at']
    assert options(case).json()['entries'] == [dict(spool_id=A, grams_used=40, shortfall_g=30)]
    assert accept(case).status_code == 200
    assert correct(case, 1, C).status_code == 409


def test_another_shortfall_can_move_again(charged):
    case = charged
    write(case, 'UPDATE spools SET remaining_weight_g=100 WHERE id=991241')
    write(case, 'INSERT INTO spools(id,filament_id,org_id,remaining_weight_g) VALUES(991242,991240,1,500)')
    assert move(case).json()['accounting_state'] == 'reconciliation_required'
    assert balances(case) == [(A, 0), (B, 0), (C, 500)]
    shown = detail(case)
    assert shown['shortfall_movable'] and shown['shortfall_closable']
    assert [row['inventory_shortfall_g'] for row in shown['consumption']] == [0, 66.19]
    assert correct(case, 300, A).status_code == 409
    assert move(case, B, A).json()['detail']['code'] == 'spool_in_print'
    assert move(case, B, C).json()['accounting_reason'] == 'operator_moved_shortfall'
    assert balances(case) == [(A, 0), (B, 0), (C, 433.81)]
    assert [row['grams_used'] for row in detail(case)['consumption']] == [350, 100, 66.19]


def test_both_ordinary_corrections_and_undo(measured):
    case = measured
    assert move(case).status_code == 200
    assert all(line['can_correct'] for line in preview(case).json()['spools'])
    original = detail(case)['consumption']
    for spool, grams, expected, returned in [(B, 100, [(A, 0), (B, 890)], 66.19), (A, 300, [(A, 50), (B, 823.81)], 50)]:
        response = correct(case, grams, spool)
        assert response.status_code == 200, response.text
        assert response.json()['spools'][0]['returned_g'] == returned
        assert balances(case) == expected
        assert undo(case).status_code == 200
        assert detail(case)['consumption'] == original
        assert balances(case) == [(A, 0), (B, 823.81)]


def test_options_ignore_unrelated_readings(measured):
    case = measured
    write(case, 'INSERT INTO spools(id,filament_id,org_id,remaining_weight_g) VALUES(991242,991240,1,500)')
    write(case, """INSERT INTO spool_weight_readings(spool_id,kind,printer_id,grams,recorded_at) VALUES
        (991242,'ams',991240,600,'2026-10-11 11:59:59'),(991242,'ams',991240,500,'2026-10-11 12:00:00'),
        (991242,'ams',991240,505,'2026-10-11 12:35:00'),(991242,'ams',991243,25,'2026-10-11 12:36:00'),
        (991242,'ams',991240,50,'2026-10-11 13:00:01'),(991242,'runout',991240,NULL,'2026-10-11 12:41:00')""")
    if case[1].dialect.name == 'sqlite':
        write(case, """INSERT INTO spool_weight_readings(spool_id,kind,printer_id,grams,recorded_at)
            VALUES(991242,'ams',991240,1,'unreadable'),(991242,'ams',991240,2,'2026-10-11T12:59:00-01:00')""")
    assert options(case).json() == dict(archive_id=case[2], movable=True, reason=None,
        entries=[dict(spool_id=A, grams_used=516.19, shortfall_g=166.19)],
        suggested=[dict(spool_id=B, first_g=990, last_g=830, fell_g=160)])
    write(case, "UPDATE print_jobs SET ended_at=NULL")
    assert options(case).json()['suggested'] == []


def test_options_only_consider_newest_ams_readings_for_printer(measured, monkeypatch):
    monkeypatch.setattr(filament_shortfall, 'SUGGESTION_READING_LIMIT', 2)
    write(measured, 'INSERT INTO spools(id,filament_id,org_id) VALUES(991242,991240,1)')
    # Same timestamp: the larger id must still be the last reading.
    write(measured, """INSERT INTO spool_weight_readings(spool_id,kind,printer_id,grams,recorded_at) VALUES
        (991242,'ams',991240,700,'2026-10-11 12:40:00'),(991242,'ams',991240,600,'2026-10-11 12:40:00'),
        (991242,'ams',991243,400,'2026-10-11 12:41:00'),(991242,'runout',991240,NULL,'2026-10-11 12:42:00')""")
    assert options(measured).json()['suggested'] == [dict(spool_id=C, first_g=700, last_g=600, fell_g=100)]
    write(measured, """INSERT INTO spool_weight_readings(spool_id,kind,printer_id,grams,recorded_at) VALUES
        (991242,'ams',991240,500,'2026-10-11 14:00:00'),(991242,'ams',991240,400,'2026-10-11 15:00:00')""")
    assert options(measured).json()['suggested'] == []


def test_options_use_peak_sort_limit_and_scope(charged):
    case = charged
    for index in range(15):
        params = dict(id=C + index, grams=100 + index)
        write(case, 'INSERT INTO spools(id,filament_id,org_id) VALUES(:id,991240,1)', params)
        write(case, """INSERT INTO spool_weight_readings(spool_id,kind,printer_id,grams,recorded_at) VALUES
            (:id,'ams',991240,50,'2026-10-11 12:00:00'),(:id,'ams',991240,10,'2026-10-11 12:45:00'),
            (:id,'ams',991240,:grams,'2026-10-11 12:30:00')""", params)
    write(case, 'UPDATE spools SET org_id=2 WHERE id=991256')
    write(case, "UPDATE spools SET status='archived' WHERE id=991255")
    write(case, 'UPDATE spools SET spoolman_spool_id=1 WHERE id=991254')
    assert [item['fell_g'] for item in options(case).json()['suggested']] == list(range(101, 91, -1))


@pytest.mark.parametrize('change,code', [
    ('not_flagged', 'not_flagged'), ('external', 'shortfall_refused'), ('education', 'not_settleable'),
    ('unreadable', 'no_shortfall'), ('missing_entry', 'no_shortfall'), ('zero', 'no_shortfall'),
    ('same', 'spool_unavailable'), ('deleted', 'spool_unavailable'), ('hidden', 'spool_unavailable'),
    ('archived', 'spool_unavailable'), ('source_link', 'spoolman'), ('target_link', 'spoolman'),
    ('in_print', 'spool_in_print'), ('in_ledger', 'spool_in_print'),
    ('unknown', 'unknown_balance'), ('corrected', 'corrected'), ('missing_charge', 'no_deduction'),
    ('missing_charge_time', 'no_deduction'),
])
def test_refusal_is_atomic(charged, monkeypatch, change, code):
    from core.config import settings
    case = charged
    statements = {
        'not_flagged': "UPDATE print_archives SET accounting_state='accounted'",
        'education': 'UPDATE print_archives SET education_submission_id=-1',
        'unreadable': "UPDATE print_archives SET consumption_json='bad'",
        'deleted': 'DELETE FROM spools WHERE id=991241',
        'hidden': 'UPDATE spools SET org_id=2 WHERE id=991241',
        'archived': "UPDATE spools SET status='archived' WHERE id=991241",
        'source_link': 'UPDATE spools SET spoolman_spool_id=1 WHERE id=991240',
        'target_link': 'UPDATE spools SET spoolman_spool_id=2 WHERE id=991241',
        'in_ledger': """INSERT INTO spool_usage(spool_id,print_job_id,weight_used_g,notes,used_at)
            VALUES(991241,991240,7,'auto:archive: existing','2026-10-11 14:00:00')""",
        'unknown': 'UPDATE spools SET remaining_weight_g=NULL WHERE id=991241',
        'missing_charge': "UPDATE spool_usage SET notes='manual: other'",
        'missing_charge_time': 'UPDATE spool_usage SET used_at=NULL',
    }
    if change in statements:
        write(case, statements[change])
    if change == 'education':
        case[3].update(role='admin', group_id=None, is_superadmin=True)
    if change == 'external':
        monkeypatch.setattr(settings, 'filament_ledger_printers', {A: 'test'})
    if change in ('in_print', 'zero'):
        entries = json.loads(query(case, 'SELECT consumption_json FROM print_archives')[0][0])
        if change == 'zero':
            entries[0]['inventory_shortfall_g'] = 0
        else:
            entries.append(dict(spool_id=B, grams_used=3))
        write(case, 'UPDATE print_archives SET consumption_json=:entries', dict(entries=json.dumps(entries)))
    if change == 'corrected':
        uid = query(case, 'SELECT id FROM spool_usage')[0][0]
        with case[1].begin() as db:
            ledger.record_correction(sqlalchemy_runner(db), uid, 500, archive_id=case[2], note='Checked', user_id=A)
    before = snapshot(case)
    response = move(case, C if change == 'missing_entry' else A, A if change == 'same' else B)
    assert response.status_code == 409, response.text
    assert response.json()['detail']['code'] == code
    detail_body = response.json()['detail']
    assert detail_body['text'] and detail_body['params'] == {}
    if change == 'missing_charge':
        assert detail_body['text'] == 'no_deduction'
        assert response.json()['detail']['message'] == 'The deduction recorded for this spool could not be found.'
    if change in ('not_flagged', 'external', 'education'):
        assert detail(case)['shortfall_movable'] is False
        shown = options(case).json()
        assert shown['reason_text'] == detail_body['text'] and shown['reason_params'] == {}
        if change == 'not_flagged':
            assert shown['reason_text'] == 'not_flagged'
            assert shown['reason'] == 'This print is not waiting for a spool balance review. Nothing was changed.'
        assert not shown['movable'] and shown['reason'] == response.json()['detail']['message']
    assert snapshot(case) == before


def test_access_scopes_and_validation(charged):
    case = charged
    user = case[3]
    before = snapshot(case)
    for body in (dict(note='x' * 201), dict(grams=1)):
        assert move(case, **body).status_code == 422
    user.update(group_id=2)
    assert options(case).status_code == move(case).status_code == 404
    user.update(role='viewer', group_id=1)
    assert options(case).status_code == move(case).status_code == 403
    user.update(_auth_kind='user_api_token', role='operator')
    for scopes, expected in [(['read:jobs'], 403), (['read:spools'], 403), (['read:spools', 'read:jobs'], 200)]:
        user.update(_token_scopes=scopes)
        assert options(case).status_code == expected
        assert move(case).status_code == 403
    assert snapshot(case) == before


def test_busy_audit_rolls_back_both_deductions(measured, monkeypatch):
    def busy(db, *args):
        cause = RuntimeError('busy')
        cause.sqlstate = '55P03'
        raise OperationalError('lock', {}, cause)

    monkeypatch.setattr(filament_shortfall, 'log_audit', busy)
    before = snapshot(measured)
    response = move(measured)
    assert response.status_code == 409 and response.json()['detail']['code'] == 'busy'
    assert snapshot(measured) == before


@pytest.mark.parametrize('kind', ['missing', 'duplicate', 'above', 'unknown'])
def test_ledger_requires_one_sufficient_charge(charged, kind):
    if kind == 'missing':
        write(charged, "UPDATE spool_usage SET notes='manual: other'")
    if kind == 'duplicate':
        # Simulate damaged historical data only in this test's disposable database.
        write(charged, 'DROP INDEX uq_spool_usage_attempt_spool')
        write(charged, """INSERT INTO spool_usage(spool_id,print_job_id,weight_used_g,notes,used_at)
            VALUES(991240,991240,200,'auto:archive: duplicate','2026-10-11 14:00:00')""")
    if kind == 'unknown':
        write(charged, 'UPDATE spools SET remaining_weight_g=NULL WHERE id=991241')
    before = snapshot(charged)
    with charged[1].begin() as db:
        run = sqlalchemy_runner(db)
        if kind == 'unknown':
            assert ledger.move_print_shortfall(run, A, A, B, 166.19) is None
        else:
            with pytest.raises(ledger.CorrectionConflict, match=ledger.UNAVAILABLE):
                ledger.move_print_shortfall(run, A, A, B, 517 if kind == 'above' else 166.19)
    assert snapshot(charged) == before
