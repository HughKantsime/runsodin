"""Use the archive router, settlement writer and real access checks together."""
import json
from datetime import datetime, timedelta
import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from tests.test_contracts.test_archive_filament_settlement import (
    archive_case, post, query, review_db, settlement_case, write,
)


def path(case, action):
    return f'/archives/{case[2]}/{action}'


def correct(case, grams=10, spool=7099, note='Stopped early', extra=None):
    return case[0].post(path(case, 'correct-filament'), json=dict(
        spools=[dict(spool_id=spool, grams_used=grams)] + (extra or []), note=note))


def preview(case):
    return case[0].get(path(case, 'filament-correction'))


def undo(case):
    return case[0].post(path(case, 'undo-filament-correction'))


def original(case):
    return query(case, 'SELECT consumption_json,filament_used_grams FROM print_archives')[0]


@pytest.fixture
def charged(settlement_case):
    case = settlement_case
    write(case, "UPDATE jobs SET status='failed' WHERE id=7099")
    assert post(case, entries=[dict(spool_id=7099, grams=40), dict(spool_id=7100, grams=20)]).status_code == 200
    return case


def test_settlement_correction_exact_undo_and_audit(charged):
    from modules.archives.settlement_data import settlement_actors
    case = charged
    before = original(case)
    assert before[1] == 80
    assert all(s['can_correct'] for s in preview(case).json()['spools'])
    response = correct(case, 0, extra=[dict(spool_id=7100, grams_used=12.5)])
    assert response.status_code == 200, response.text
    assert all(s['reason_text'] == 'balance_updated' and s['reason_params'] == {} for s in response.json()['spools'])
    assert [s['returned_g'] for s in response.json()['spools']] == [40, 7.5]
    assert original(case)[1] == 12.5
    lines = json.loads(original(case)[0])
    assert [(s['grams_recorded'], s['grams_used'], s['deducted_now_g']) for s in lines] == [(40, 0, 0), (20, 12.5, 12.5)]
    shown = preview(case).json()['spools'][0]
    assert not shown['can_correct'] and shown['correction']['by'] and shown['correction']['at']
    ids = [r[0] for r in query(case, 'SELECT id FROM spool_usage')]
    with Session(case[1]) as db:
        assert list(settlement_actors(db, case[3], ids).values()) == [shown['correction']['by']] * 2
    assert case[0].get(f'/archives/{case[2]}').json()['accounting_settled']['by'] == shown['correction']['by']
    assert correct(case, 5, spool=7100).status_code == 409
    case[3].update(role='admin', id=2)
    assert undo(case).status_code == 200
    assert original(case) == before
    assert query(case, 'SELECT weight_used_g FROM spool_usage ORDER BY spool_id') == [(40,), (20,)]
    assert query(case, 'SELECT remaining_weight_g FROM spools WHERE id IN (7099,7100) ORDER BY id') == [(960,), (980,)]
    assert undo(case).status_code == 409
    rows = query(case, "SELECT action,details FROM audit_logs WHERE action LIKE 'archive.filament_correct%' ORDER BY id")
    assert [r.action for r in rows] == ['archive.filament_corrected', 'archive.filament_correction_undone']
    for row, actor, amounts in zip(rows, [3, 2], [(40, 0), (0, 40)]):
        details = json.loads(row.details)
        assert (details['archive_id'], details['note'], details['actor_user_id']) == (case[2], 'Stopped early', actor)
        assert len(details['spools']) == 2
        change = details['spools'][0]
        assert change['balance_changed'] and (change['before'], change['after']) == amounts
    assert not query(case, "SELECT id FROM alerts WHERE alert_type='spool_low'")


def test_single_spool_keeps_original_ams_reading(settlement_case):
    case = settlement_case
    write(case, "UPDATE jobs SET status='completed' WHERE id=7099")
    write(case, "UPDATE print_jobs SET status='completed' WHERE id=7099")
    write(case, "UPDATE print_archives SET status='completed'")
    assert post(case, entries=[dict(spool_id=7099, grams=40)]).status_code == 200
    entry = dict(spool_id=7099, grams_used=40, quantity_provenance='sliced_confirmed', measured_grams=42)
    write(case, 'UPDATE print_archives SET consumption_json=:items,filament_used_grams=40',
          dict(items=json.dumps([entry])))
    assert correct(case).status_code == 200
    detail = case[0].get(f'/archives/{case[2]}').json()
    assert (detail['filament_used_grams'], detail['ams_grams']) == (10, 42)


def test_monitor_without_archive_entries_and_single_standing_correction(charged):
    case = charged
    write(case, "UPDATE print_archives SET consumption_json=NULL,status='completed'")
    write(case, "UPDATE print_jobs SET status='completed' WHERE id=7099")
    write(case, "UPDATE jobs SET status='completed' WHERE id=7099")
    write(case, "UPDATE spool_usage SET notes='auto:moonraker: measured'")
    case[3]['role'] = 'admin'
    assert correct(case).status_code == 200
    assert original(case)[1] == 30
    assert [r['grams_used'] for r in json.loads(original(case)[0])] == [10, 20]
    response = correct(case, 1, spool=7100)
    assert response.status_code == 409 and 'already stands' in response.text
    assert undo(case).status_code == 200 and original(case) == (None, 80)


def test_total_keeps_grams_without_a_spool_and_skips_null(charged):
    entries = json.loads(original(charged)[0])
    entries.extend([dict(spool_id=None, grams_used=2.5), dict(grams_used=None)])
    write(charged, 'UPDATE print_archives SET consumption_json=:items', dict(items=json.dumps(entries)))
    before = original(charged)
    assert correct(charged).status_code == 200
    assert original(charged)[1] == 32.5
    assert json.loads(original(charged)[0])[-2:] == entries[-2:]
    assert undo(charged).status_code == 200
    assert original(charged) == before


@pytest.mark.parametrize('grams', [-1, '2', True, float('inf'), float('nan')])
def test_invalid_grams_without_a_spool_roll_back_correction(charged, grams):
    entries = json.loads(original(charged)[0]) + [dict(grams_used=grams)]
    write(charged, 'UPDATE print_archives SET consumption_json=:items', dict(items=json.dumps(entries)))
    assert correct(charged).status_code == 409
    assert query(charged, 'SELECT weight_used_g FROM spool_usage WHERE spool_id=7099') == [(40,)]
    assert not query(charged, 'SELECT id FROM filament_corrections')


@pytest.mark.parametrize('identity,status', [
    (dict(role='viewer'), 403), (dict(_auth_kind='user_api_token', _token_scopes=['read:jobs', 'read:spools']), 403),
    (dict(group_id=2), 404),
])
def test_access(charged, identity, status):
    charged[3].update(identity)
    assert [request(charged).status_code for request in (preview, correct, undo)] == [status] * 3
    assert not query(charged, 'SELECT id FROM filament_corrections')


def test_validation_and_atomicity(charged):
    case = charged
    for value in [-1, 39.9999999, 40, 41, True, '10', None]:
        assert correct(case, value).status_code == 422
    for value in ['NaN', 'Infinity', '-Infinity']:
        raw = '{"spools":[{"spool_id":7099,"grams_used":' + value + '}],"note":"Test"}'
        assert case[0].post(path(case, 'correct-filament'), content=raw, headers={'Content-Type': 'application/json'}).status_code == 422
    for note in ['', '   ', 'x' * 1001]:
        assert correct(case, note=note).status_code == 422
    assert correct(case, spool=7101).status_code == 422
    assert correct(case, extra=[dict(spool_id=7099, grams_used=3)]).status_code == 422
    assert correct(case, extra=[dict(spool_id=7100, grams_used=20)]).status_code == 422
    assert query(case, 'SELECT weight_used_g FROM spool_usage WHERE spool_id=7099') == [(40,)]
    assert not query(case, 'SELECT id FROM filament_corrections')


def test_unresolved_and_shortfall(settlement_case):
    case = settlement_case
    response = correct(case)
    assert response.status_code == 409 and 'Settle its filament first' in response.text
    write(case, 'UPDATE spools SET remaining_weight_g=5 WHERE id=7099')
    assert post(case, entries=[dict(spool_id=7099, grams=40)]).status_code == 200
    response = correct(case)
    assert response.status_code == 409 and 'ran out' in response.text


def test_missing_and_zero_shortfalls_allow_correction(charged):
    entries = json.loads(original(charged)[0])
    del entries[0]['inventory_shortfall_g']
    assert entries[1]['inventory_shortfall_g'] == 0
    write(charged, 'UPDATE print_archives SET consumption_json=:items', dict(items=json.dumps(entries)))
    assert all(line['can_correct'] for line in preview(charged).json()['spools'])
    assert correct(charged, extra=[dict(spool_id=7100, grams_used=5)]).status_code == 200


def test_shortfall_on_another_spool_blocks_the_whole_print(charged):
    entries = json.loads(original(charged)[0])
    entries[1]['inventory_shortfall_g'] = 0.5
    write(charged, 'UPDATE print_archives SET consumption_json=:items', dict(items=json.dumps(entries)))
    sentence = 'This spool ran out during the print, so ODIN does not know how much it really gave.'
    shown = preview(charged)
    assert shown.status_code == 200, shown.text
    assert all(line['reason'] == sentence and not line['can_correct'] for line in shown.json()['spools'])
    assert correct(charged).status_code == 409


@pytest.mark.parametrize('sql,reason', [
    ("UPDATE spools SET status='archived' WHERE id=7099", 'archived, merged or deleted'),
    ("DELETE FROM spools WHERE id=7099", 'archived, merged or deleted'),
    ("UPDATE spools SET spoolman_spool_id=1 WHERE id=7099", 'Spoolman'),
    ("UPDATE print_jobs SET ended_at=NULL WHERE id=7099", 'Finish this print'),
    ("UPDATE jobs SET status='printing' WHERE id=7099", 'linked job'),
    ("UPDATE print_archives SET status='completed'", 'disagree'),
    ("UPDATE spool_usage SET notes='manual:' WHERE spool_id=7099", 'no automatic deduction'),
    ("INSERT INTO system_config(key,value) VALUES('restart_question:9',:question)", 'open print confirmation'),
    ("INSERT INTO printer_dispatch_claims(printer_id,job_id,owner_org_id,state,token,physical_key,configuration_key,payload_sha256) "
     "VALUES(9,7099,1,'uncertain',:token,:key,:key,:key)", 'pending print start'),
    ("INSERT INTO dispatch_sender_registrations(claim_token,printer_id,job_id,physical_key,configuration_key,"
     "payload_sha256,owner_org_id,origin_key,runtime_incarnation,registration_key,state) "
     "VALUES(:token,9,7099,:key,:key,:key,1,:token,:token,:token,'active')", 'pending print start for this job'),
    ("INSERT INTO traceability_records(job_id,attempt,snapshot,snapshot_sha256,captured_at,delivered_at) "
     "VALUES(7099,0,'{}','digest','now','now')", 'delivered record'),
])
def test_refusals(charged, sql, reason):
    write(charged, sql, dict(question=json.dumps(dict(state='pending')), token='a' * 32, key='b' * 64))
    line = preview(charged).json()['spools'][0]
    assert not line['can_correct'] and reason in line['reason']
    response = correct(charged)
    assert response.status_code == 409 and reason in response.text
    assert line['reason_params'] == {}
    assert response.json()['detail'] == dict(code='correction_refused', message=line['reason'],
                                             text=line['reason_text'], params={})
    assert not query(charged, 'SELECT id FROM filament_corrections')


def test_external_and_education(charged, monkeypatch):
    from core.config import settings
    with monkeypatch.context() as patch:
        patch.setattr(settings, 'filament_ledger_printers', {9: 'test'})
        response = correct(charged)
        assert response.status_code == 409 and 'Filament Ledger' in response.text
    charged[3].update(role='admin', group_id=None, is_superadmin=True)
    write(charged, 'UPDATE print_archives SET education_submission_id=-1')
    response = correct(charged)
    assert response.status_code == 409 and 'Education' in response.text


def test_atomic_undo_when_second_spool_is_short(charged):
    assert correct(charged, 0, extra=[dict(spool_id=7100, grams_used=0)]).status_code == 200
    write(charged, 'UPDATE spools SET remaining_weight_g=1 WHERE id=7100')
    response = undo(charged)
    assert response.status_code == 409 and 'not enough' in response.text
    assert response.json()['detail']['text'] == 'undo_stock'
    assert query(charged, 'SELECT weight_used_g FROM spool_usage') == [(0,), (0,)]
    assert query(charged, 'SELECT remaining_weight_g FROM spools WHERE id=7099') == [(1000,)]
    assert original(charged)[1] == 0


def test_controlled_job_access_rechecked_on_undo(charged):
    from tests.test_contracts.test_home_assistant_status import _mark_controlled
    assert correct(charged).status_code == 200
    with Session(charged[1]) as db:
        _mark_controlled(db, 7099)
        db.commit()
    assert preview(charged).status_code == correct(charged).status_code == undo(charged).status_code == 404
    assert original(charged)[1] == 30


def test_captured_traceability_uses_corrected_amount_without_rewriting_capture(charged):
    from core.traceability_materials import rendered_usage
    uid, at = query(charged, 'SELECT id,used_at FROM spool_usage WHERE spool_id=7099')[0]
    captured = datetime.fromisoformat(at).isoformat(timespec='seconds')
    snapshot = dict(attempt=0, filament=[dict(id=uid, print_job_id=7099, spool_id=7099, weight_used_g=40, used_at=captured)])
    job = dict(id=7099, charged_to_org_id=1)
    assert correct(charged).status_code == 200
    with Session(charged[1]) as db:
        assert rendered_usage(db, job, snapshot)[0]['weight_used_g'] == 10
        assert snapshot['filament'][0]['weight_used_g'] == 40
    from core.traceability import snapshot_bytes, snapshot_digest
    from core.filament_ledger import print_evidence
    from core.print_attempts import sqlalchemy_runner
    frozen = dict(snapshot=snapshot_bytes(snapshot), digest=snapshot_digest(snapshot))
    write(charged, """INSERT INTO traceability_records(job_id,attempt,snapshot,snapshot_sha256,captured_at,delivered_at)
        VALUES(7099,0,:snapshot,:digest,'now','now')""", frozen)
    assert undo(charged).status_code == 409
    write(charged, 'DELETE FROM spools WHERE id=7099')
    with Session(charged[1]) as db:
        assert rendered_usage(db, job, snapshot)[0]['weight_used_g'] == 10
        evidence = print_evidence(sqlalchemy_runner(db), [7099])[7099][1]
        assert [(r['grams'], r['live']) for r in evidence if r['usage_id'] == uid] == [(10, False)]
    assert query(charged, 'SELECT usage_id,recorded_usage_id FROM filament_corrections') == [(None, uid)]
    assert query(charged, 'SELECT snapshot,snapshot_sha256 FROM traceability_records') == [(frozen['snapshot'], frozen['digest'])]


def test_undo_restores_original_manual_share_and_archive_total(settlement_case):
    from tests.test_contracts.test_archive_filament_settlement import manual
    case = settlement_case
    write(case, "UPDATE jobs SET status='failed' WHERE id=7099")
    uid = manual(case)
    assert post(case, entries=[dict(spool_id=7099, grams=40)], counted_usage_ids=[uid]).status_code == 200
    before = original(case)
    assert json.loads(before[0])[0]['deducted_now_g'] == 30
    line = preview(case).json()['spools'][0]
    assert (line['grams_recorded'], line['minimum_g']) == (40, 10)
    response = correct(case, 9.99)
    assert response.status_code == 422
    assert response.json()['detail'] == dict(code='correction_refused', text='manual_floor', params={'grams': '10'},
        message="10 g of this print's use was entered by hand on the spool and cannot be lowered here.")
    assert original(case) == before
    assert correct(case, 25).json()['spools'][0]['returned_g'] == 15
    line = preview(case).json()['spools'][0]
    assert (line['grams_used'], line['minimum_g']) == (25, 10)
    assert (line['correction']['grams_recorded'], line['correction']['grams_corrected']) == (40, 25)
    entry = json.loads(original(case)[0])[0]
    assert (entry['grams_used'], entry['deducted_now_g'], original(case)[1]) == (25, 15, 25)
    assert query(case, 'SELECT weight_used_g FROM spool_usage WHERE print_job_id=7099') == [(15,)]
    assert query(case, 'SELECT weight_used_g FROM spool_usage WHERE id=:id', dict(id=uid)) == [(10,)]
    assert undo(case).status_code == 200
    assert original(case) == before
    assert query(case, 'SELECT weight_used_g FROM spool_usage WHERE print_job_id=7099') == [(30,)]
    assert correct(case, 10).status_code == 200
    assert query(case, 'SELECT weight_used_g FROM spool_usage WHERE print_job_id=7099') == [(0,)]


@pytest.mark.parametrize('precision', [None, 'seconds', 'microseconds', 'different'])
def test_render_after_undo_keeps_captured_amount_immutable(charged, precision):
    from core.traceability_materials import rendered_usage
    uid, at = query(charged, 'SELECT id,used_at FROM spool_usage WHERE spool_id=7099')[0]
    captured = datetime.fromisoformat(at).replace(microsecond=123456)
    if precision == 'different':
        captured += timedelta(seconds=1)
    item = dict(id=uid, print_job_id=7099, spool_id=7099, weight_used_g=40)
    if precision:
        item['used_at'] = captured.isoformat(timespec='seconds' if precision == 'seconds' else 'microseconds')
    snapshot = dict(attempt=0, filament=[item])
    job = dict(id=7099, charged_to_org_id=1)
    assert correct(charged).status_code == 200
    with Session(charged[1]) as db:
        assert rendered_usage(db, job, snapshot)[0]['weight_used_g'] == (40 if precision == 'different' else 10)
        assert item['weight_used_g'] == 40
    # A second capture taken while the correction stood must also survive undo.
    snapshot = dict(attempt=0, filament=[dict(item, weight_used_g=10)])
    assert undo(charged).status_code == 200
    with Session(charged[1]) as db:
        assert rendered_usage(db, job, snapshot)[0]['weight_used_g'] == (10 if precision == 'different' else 40)
        assert snapshot['filament'][0]['weight_used_g'] == 10


@pytest.mark.parametrize('deducted', [None, 29, 41, 40.000001])
def test_unexplained_difference_refused(charged, deducted):
    entries = json.loads(original(charged)[0])
    entries[0]['grams_used'] = 45
    if deducted is None:
        del entries[0]['deducted_now_g']
    else:
        entries[0]['deducted_now_g'] = deducted
    write(charged, 'UPDATE print_archives SET consumption_json=:entries', dict(entries=json.dumps(entries)))
    response = preview(charged)
    assert response.status_code == 200
    bad, good = response.json()['spools']
    assert not bad['can_correct'] and bad['minimum_g'] == 0
    assert bad['reason'] == 'The recorded filament use could not be read.'
    assert good['can_correct'] and good['reason'] is None
    response = correct(charged)
    assert response.status_code == 409
    assert response.json()['detail'] == dict(code='correction_refused', text='unreadable_usage',
                                             params={}, message=bad['reason'])
    write(charged, "UPDATE jobs SET status='printing' WHERE id=7099")
    blocked = preview(charged).json()
    assert blocked['reason_text'] == 'finish_job' and blocked['reason_params'] == {}
    assert 'linked job' in blocked['reason'] and blocked['spools'][0]['reason'] == bad['reason']
    assert blocked['spools'][1]['reason'] == blocked['reason']


def test_unreadable_amount_does_not_break_preview_or_allow_undo(charged):
    assert correct(charged).status_code == 200
    entries = json.loads(original(charged)[0])
    del entries[0]['grams_used']
    write(charged, 'UPDATE print_archives SET consumption_json=:items', dict(items=json.dumps(entries)))
    response = preview(charged)
    assert response.status_code == 200
    line = response.json()['spools'][0]
    assert line['correction']['undo_reason_text'] == 'unreadable_usage' and line['correction']['undo_reason_params'] == {}
    assert line['reason'] == line['correction']['undo_reason'] == 'The recorded filament use could not be read.'
    assert undo(charged).status_code == 409


def test_foreign_spool_rejected_before_locking_any_spool(charged):
    statements = []
    def capture(conn, cursor, statement, *args):
        if statement.lower().startswith('update spools') or 'FOR UPDATE' in statement and 'spools' in statement:
            statements.append(statement)
    event.listen(charged[1], 'before_cursor_execute', capture)
    try:
        assert correct(charged, extra=[dict(spool_id=7101, grams_used=1)]).status_code == 422
    finally:
        event.remove(charged[1], 'before_cursor_execute', capture)
    assert not statements


def test_new_physical_print_reusing_ids_has_no_old_correction(charged):
    case = charged
    archive = dict(query(case, 'SELECT * FROM print_archives')[0]._mapping)
    uid = query(case, 'SELECT id FROM spool_usage WHERE spool_id=7099')[0][0]
    assert correct(case).status_code == 200
    with case[1].begin() as db:
        db.exec_driver_sql('DELETE FROM print_archives')
        db.exec_driver_sql('DELETE FROM spool_usage')
        db.exec_driver_sql('DELETE FROM print_jobs WHERE id=7099')
        db.exec_driver_sql("""INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at,ended_at,economic_birth_nonce)
            VALUES(7099,9,7099,'failed','2026-11-01','2026-11-02','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')""")
        db.exec_driver_sql("""INSERT INTO cost_source_lifetimes(birth_nonce,resource_kind,resource_id,state)
            VALUES('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','attempt',7099,'unresolved')""")
        db.execute(text(f"INSERT INTO print_archives ({','.join(archive)}) VALUES ({','.join(':'+k for k in archive)})"), archive)
        db.execute(text("""INSERT INTO spool_usage(id,spool_id,job_id,print_job_id,weight_used_g,notes)
            VALUES(:uid,7099,7099,7099,40,'auto:archive')"""), dict(uid=uid))
    line = preview(case).json()['spools'][0]
    assert line['can_correct'] and not line['correction']
    assert undo(case).status_code == 409
    assert correct(case, 20).status_code == 200
    assert query(case, 'SELECT print_birth_nonce FROM filament_corrections WHERE usage_id=:uid', dict(uid=uid)) == [('a' * 32,)]
    assert undo(case).status_code == 200


def test_fractional_manual_use_is_an_exact_floor(settlement_case):
    from tests.test_contracts.test_archive_filament_settlement import manual
    case = settlement_case
    write(case, "UPDATE jobs SET status='failed' WHERE id=7099")
    assert post(case, entries=[dict(spool_id=7099, grams=0.3)], counted_usage_ids=[manual(case, 0.1)]).status_code == 200
    assert preview(case).json()['spools'][0]['minimum_g'] == 0.1
    assert correct(case, 0.1).json()['spools'][0]['returned_g'] == 0.2
    assert undo(case).status_code == 200
    assert query(case, 'SELECT remaining_weight_g FROM spools WHERE id=7099') == [(999.7,)]


def test_legacy_fractional_manual_use_restores_exact_deduction(settlement_case):
    from tests.test_contracts.test_archive_filament_settlement import manual
    case = settlement_case
    write(case, "UPDATE jobs SET status='failed' WHERE id=7099")
    assert post(case, entries=[dict(spool_id=7099, grams=0.3)], counted_usage_ids=[manual(case, 0.1)]).status_code == 200
    old = 0.19999999999999998
    entries = json.loads(original(case)[0])
    entries[0]['deducted_now_g'] = old
    write(case, 'UPDATE print_archives SET consumption_json=:items', dict(items=json.dumps(entries)))
    write(case, 'UPDATE spool_usage SET weight_used_g=:grams WHERE print_job_id=7099', dict(grams=old))
    before = original(case)
    assert preview(case).json()['spools'][0]['minimum_g'] == 0.1
    assert correct(case, 0.1).status_code == 200
    assert query(case, 'SELECT weight_used_g FROM spool_usage WHERE print_job_id=7099') == [(0,)]
    assert json.loads(original(case)[0])[0]['deducted_now_g'] == 0
    assert undo(case).status_code == 200
    assert original(case) == before
    assert query(case, 'SELECT weight_used_g FROM spool_usage WHERE print_job_id=7099') == [(old,)]


def test_manual_floor_and_deduction_round_half_even(charged):
    entries = json.loads(original(charged)[0])
    entries[0].update(grams_used=50.1240005, deducted_now_g=40.0000009)
    write(charged, 'UPDATE print_archives SET consumption_json=:items', dict(items=json.dumps(entries)))
    assert preview(charged).json()['spools'][0]['minimum_g'] == 10.124
    assert correct(charged, 10.1240015).status_code == 200
    assert query(charged, 'SELECT weight_used_g FROM spool_usage WHERE spool_id=7099') == [(0.000002,)]
    assert json.loads(original(charged)[0])[0]['deducted_now_g'] == 0.000002
    assert undo(charged).status_code == 200


def test_deleted_line_blocks_partial_undo(charged):
    assert correct(charged, extra=[dict(spool_id=7100, grams_used=5)]).status_code == 200
    write(charged, 'DELETE FROM spools WHERE id=7100')
    assert preview(charged).json()['spools'][1]['correction']['undo_reason']
    assert undo(charged).status_code == 409
    assert original(charged)[1] == 15
    assert query(charged, 'SELECT weight_used_g FROM spool_usage WHERE spool_id=7099') == [(10,)]
