"""Home Assistant print floor: next job, bench state, fleet day totals (spec: .claude/specs/ha-print-floor.md).

Fixture style and seed data come from test_home_assistant_status.py (printers 9, 10, 12, 71-73;
jobs 13, 301-304; org 1 caller).
"""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, text
from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers, token_client, review_db  # noqa: F401
from tests.test_telemetry.test_bundled_hms import fault_tables, lists
from tests.test_contracts.test_home_assistant_status import URL, _mark_controlled, _stamp, ha_client  # noqa: F401

FILAMENTS = [{'slot': 1, 'type': 'PLA', 'color': '#000000', 'used_grams': 12.5},
             {'slot': 2, 'type': 'PETG', 'color': '#FFFFFF', 'used_grams': 3}]


def _job(db, job_id, name, status='pending', printer=None, **fields):
    columns = {'id': job_id, 'item_name': name, 'status': status, 'charged_to_org_id': 1,
               'printer_id': printer, 'priority': 3, **fields}
    db.execute(text('INSERT INTO jobs(' + ','.join(columns) + ') VALUES(' + ','.join(':' + k for k in columns) + ')'), columns)


def _get(client, issue):
    response = client.get(URL, headers=issue(['read']))
    assert response.status_code == 200
    return response.json()


def _printers(body):
    return {p['id']: p for p in body['printers']}


def _utc_text(moment):
    return moment.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=' ')


@pytest.fixture
def ams(ha_client, review_db, monkeypatch, tmp_path):
    """Printer 9 (Bambu) with trays 1 PLA black and 2 PETG white; file 11 needs PLA then PETG."""
    import core.db as core_db
    monkeypatch.setattr(core_db, 'engine', review_db.get_bind())  # the AMS gate comparison opens its own connection
    path = tmp_path / 'gear.3mf'
    path.touch()
    review_db.execute(text('UPDATE print_files SET plate_count=3, filaments_json=:f, stored_path=:path WHERE id=11'),
                      {'f': json.dumps(FILAMENTS), 'path': str(path)})
    review_db.execute(text("UPDATE filament_slots SET color='black' WHERE printer_id=9 AND slot_number=1"))
    review_db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,color) VALUES(9,2,'PETG','white')"))
    review_db.commit()
    return ha_client


def test_missing_file_keeps_queue_position_but_is_not_ready(ams, review_db, tmp_path):
    client, issue = ams
    _job(review_db, 540, 'Bracket', 'scheduled', printer=9, model_id=12, ams_mapping='[0, 1]')
    review_db.commit()
    path = tmp_path / 'gear.3mf'
    path.unlink()
    printer = _printers(_get(client, issue))[9]
    assert printer['next_job']['id'] == 540 and printer['next_job']['ready'] is False
    assert str(path) not in str(printer)
    path.touch()
    assert _printers(_get(client, issue))[9]['next_job']['ready'] is True


def test_schema_version_bumped_and_keys_are_additive(ha_client):
    client, issue = ha_client
    body = _get(client, issue)
    assert body['schema_version'] == 2
    for printer in body['printers']:
        assert 'next_job' in printer and 'bench' in printer
        assert {'id', 'name', 'status', 'job_name', 'last_error', 'camera_available'} <= set(printer)
    assert {'queue_length', 'today', 'queued_hours', 'queued_unestimated', 'next_unassigned'} <= set(body['fleet'])
    assert {'plates_done', 'plates_failed', 'plates_stopped', 'plates_did_not_complete', 'since'} == set(body['fleet']['today'])


def test_openapi_documents_all_day_totals(ha_client):
    client, _ = ha_client
    schema = client.app.openapi()['paths'][URL]['get']['responses']['200']['content']['application/json']['schema']
    today = schema['properties']['fleet']['properties']['today']
    assert set(today['required']) == {'plates_done', 'plates_failed', 'plates_stopped', 'plates_did_not_complete', 'since'}
    for key in ('plates_done', 'plates_failed', 'plates_stopped', 'plates_did_not_complete'):
        assert today['properties'][key]['type'] == 'integer'
        assert today['properties'][key]['minimum'] == 0


def test_day_totals_are_zero_without_print_records(ha_client, review_db):
    from modules.printers.integration_floor import day_totals
    actor = {'id': 3, 'role': 'admin', 'group_id': None}
    for printers in ([12], []):
        assert day_totals(review_db, actor, None, False, printers,
                          datetime(2026, 11, 12, 12, tzinfo=timezone.utc), timezone.utc) == {
            'plates_done': 0, 'plates_failed': 0, 'plates_stopped': 0, 'plates_did_not_complete': 0, 'since': '2026-11-12T00:00:00Z',
        }


@pytest.mark.parametrize('hidden_by', ['organization', 'controlled', 'archived'])
def test_stopped_totals_exclude_hidden_jobs(ha_client, review_db, hidden_by):
    client, issue = ha_client
    _job(review_db, 590, 'Hidden print', 'cancelled', printer=10,
         charged_to_org_id=2 if hidden_by == 'organization' else 1)
    hidden_job = 590
    if hidden_by == 'controlled':
        _mark_controlled(review_db, hidden_job)
    elif hidden_by == 'archived':
        hidden_job = 13
        review_db.execute(text('UPDATE education_submissions SET archived_at=CURRENT_TIMESTAMP WHERE job_id=13'))
    review_db.execute(text('UPDATE printers SET shared=1 WHERE id=10'))
    review_db.commit()
    before = _get(client, issue)['fleet']['today']
    review_db.execute(text("INSERT INTO print_jobs(printer_id,job_name,status,started_at,ended_at,scheduled_job_id) "
                           "VALUES(10,'hidden','cancelled',:t,:t,:job),(10,'walk-up','cancelled',:t,:t,NULL)"),
                      {'t': _utc_text(datetime.now(timezone.utc)), 'job': hidden_job})
    review_db.commit()
    after = _get(client, issue)['fleet']['today']
    assert after == {**before, 'plates_stopped': before['plates_stopped'] + 1,
                     'plates_did_not_complete': before['plates_did_not_complete'] + 1}


def test_next_job_is_the_first_queued_job_assigned_to_the_printer(ha_client, review_db):
    client, issue = ha_client
    _job(review_db, 501, 'Later', printer=9, scheduled_start='2026-12-02 10:00:00')
    _job(review_db, 502, 'Sooner', printer=9, scheduled_start='2026-12-01 10:00:00', duration_hours=1.5)
    _job(review_db, 507, 'Sooner but urgent', printer=9, scheduled_start='2026-12-01 10:00:00', priority=1)
    _job(review_db, 503, 'Unscheduled', printer=9)
    _job(review_db, 504, 'Done', 'completed', printer=9, scheduled_start='2026-11-01 10:00:00')
    _job(review_db, 505, 'Other printer', printer=10, scheduled_start='2026-11-01 10:00:00')
    review_db.commit()
    printers = _printers(_get(client, issue))
    assert printers[9]['next_job']['id'] == 507
    assert printers[9]['next_job']['scheduled_start'] == '2026-12-01T10:00:00Z'
    assert printers[10]['next_job']['id'] == 505
    assert printers[12]['next_job'] is None and printers[72]['next_job'] is None
    review_db.execute(text('UPDATE jobs SET status=\'completed\' WHERE id=507'))
    review_db.commit()
    nine = _printers(_get(client, issue))[9]['next_job']
    assert nine['id'] == 502 and nine['est_minutes'] == 90 and nine['held'] is False


def test_next_job_carries_copies_plate_filaments_and_slots(ams, review_db):
    client, issue = ams
    _job(review_db, 550, 'Bracket', printer=9, model_id=12, ams_mapping='[0, 1]', quantity_on_bed=4, plate_index=1)
    review_db.commit()
    job = _printers(_get(client, issue))[9]['next_job']
    assert job['id'] == 550 and 'Bracket' in job['name']
    assert job['copies_on_plate'] == 4
    assert job['plate'] == {'index': 2, 'count': 3}  # index is one-based, plate_index is stored zero-based
    assert job['filaments'] == [{'slot': 1, 'color': '#000000', 'material': 'PLA', 'grams': 12.5},
                                {'slot': 2, 'color': '#FFFFFF', 'material': 'PETG', 'grams': 3.0}]


def test_filaments_fall_back_to_the_files_order_without_a_mapping(ams, review_db):
    client, issue = ams
    _job(review_db, 551, 'No mapping', printer=9, model_id=12)
    review_db.commit()
    job = _printers(_get(client, issue))[9]['next_job']
    assert [f['slot'] for f in job['filaments']] == [1, 2]
    assert job['ams_check']['status'] == 'unknown'
    assert [s['slot'] for s in job['ams_check']['slots']] == [1, 2]


def test_ams_check_match(ams, review_db):
    client, issue = ams
    _job(review_db, 552, 'Matches', printer=9, model_id=12, ams_mapping='[0, 1]')
    review_db.commit()
    printer = _printers(_get(client, issue))[9]
    check = printer['next_job']['ams_check']
    assert check['status'] == 'match'
    assert check['slots'] == [
        {'slot': 1, 'need': {'color': '#000000', 'material': 'PLA'}, 'loaded': {'color': 'black', 'material': 'PLA'}, 'ok': True},
        {'slot': 2, 'need': {'color': '#FFFFFF', 'material': 'PETG'}, 'loaded': {'color': 'white', 'material': 'PETG'}, 'ok': True}]
    assert printer['bench'] is None


def test_h3c_floor_flags_colour_without_blocking_the_job(ams, review_db):
    client, issue = ams
    _job(review_db, 552, 'Colour choice', printer=9, model_id=12, ams_mapping='[0, 1]')
    review_db.execute(text("UPDATE printers SET model='H3C', machine_type='H3C' WHERE id=9"))
    review_db.execute(text("UPDATE filament_slots SET color_hex='FF0000' WHERE printer_id=9 AND slot_number=1"))
    review_db.commit()
    check = _printers(_get(client, issue))[9]['next_job']['ams_check']
    row = check['slots'][0]
    assert check['status'] == 'match' and row['ok'] is True
    assert (row['color_warning'], row['need']['color'], row['loaded']['color_hex']) == ('Colour differs', '#000000', 'FF0000')


def test_ams_check_mismatch_names_the_slot_and_blocks_the_bench(ams, review_db):
    client, issue = ams
    _job(review_db, 553, 'Mismatch', printer=9, model_id=12, ams_mapping='[0, 1]')
    review_db.execute(text("UPDATE filament_slots SET filament_type='PLA' WHERE printer_id=9 AND slot_number=2"))
    review_db.commit()
    printer = _printers(_get(client, issue))[9]
    check = printer['next_job']['ams_check']
    assert check['status'] == 'mismatch'
    assert [(s['slot'], s['ok']) for s in check['slots']] == [(1, True), (2, False)]
    assert printer['bench']['state'] == 'blocked'
    assert printer['bench']['reason'] == 'AMS slot 2: needs PETG #FFFFFF, has PLA white'


@pytest.mark.parametrize(('tray', 'has_row'), [(3, False), (17, False), (3, True)])
def test_ams_check_unknown_when_a_tray_cannot_be_read(ams, review_db, tray, has_row):
    client, issue = ams
    if has_row:
        review_db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(9,:tray,NULL)"), {'tray': tray})
    _job(review_db, 554, 'Missing tray', printer=9, model_id=12, ams_mapping=json.dumps([0, tray - 1]))
    review_db.commit()
    printer = _printers(_get(client, issue))[9]
    check = printer['next_job']['ams_check']
    assert check['status'] == 'unknown'
    assert [s['slot'] for s in check['slots']] == [1, tray] and all(s['ok'] is None for s in check['slots'])
    assert printer['bench'] is None  # unknown never blocks


def test_held_next_job_shows_held_bench(ha_client, review_db):
    client, issue = ha_client
    _job(review_db, 540, 'Held part', printer=9, hold=1)
    review_db.commit()
    printer = _printers(_get(client, issue))[9]
    assert printer['next_job']['id'] == 540 and printer['next_job']['held'] is True
    assert printer['bench']['state'] == 'held' and printer['bench']['reason'] == 'Held, waiting for go'


def test_refused_dispatch_blocks_with_plain_words_until_a_later_attempt(ha_client, review_db):
    client, issue = ha_client
    _job(review_db, 541, 'Refused', printer=10)
    review_db.execute(text("INSERT INTO job_timeline_events(id,job_id,printer_id,kind,code,detail,occurred_at) "
                           "VALUES('t-refused',541,10,'gate_refused','PRINTER_MAINTENANCE_HOLD','{}','2026-11-12 08:00:00')"))
    review_db.commit()
    bench = _printers(_get(client, issue))[10]['bench']
    assert bench == {'state': 'blocked', 'reason': 'Printer is on a maintenance hold',
                     'since': '2026-11-12T08:00:00Z', 'pause_cause': None}
    review_db.execute(text("INSERT INTO job_timeline_events(id,job_id,printer_id,kind,detail,occurred_at) "
                           "VALUES('t-later',541,10,'dispatch_starting','{}','2026-11-12 09:00:00')"))
    review_db.commit()
    assert _printers(_get(client, issue))[10]['bench'] is None


def test_waiting_plate_clear_shows_clear_plate(ha_client, review_db):
    client, issue = ha_client
    _job(review_db, 530, 'Finished plate', 'waiting_plate_clear', printer=10)
    _job(review_db, 531, 'Next up', printer=10)
    review_db.commit()
    body = _get(client, issue)
    bench = _printers(body)[10]['bench']
    assert bench['state'] == 'clear_plate' and bench['pause_cause'] is None
    assert _printers(body)[10]['next_job']['id'] == 531  # the finished plate is not queued work


def test_next_unassigned_is_capped_at_five_in_queue_order(ha_client, review_db):
    client, issue = ha_client
    for i in range(7):
        _job(review_db, 520 + i, f'Free {i}', scheduled_start=f'2026-12-0{i + 1} 08:00:00')
    _job(review_db, 527, 'Assigned', printer=9, scheduled_start='2026-11-01 08:00:00')
    review_db.commit()
    unassigned = _get(client, issue)['fleet']['next_unassigned']
    assert [job['id'] for job in unassigned] == [520, 521, 522, 523, 524]
    assert all(job['candidate_printer_id'] is None for job in unassigned)
    assert 303 not in {job['id'] for job in unassigned}  # another organization's job


@pytest.mark.parametrize('state,hms,layer,cause,reason', [
    ('PAUSE', '[]', 12, 'planned', 'Planned pause at layer 12'),
    ('PAUSE', json.dumps([{'severity': 'info', 'message': 'Clean the rails'}]), 12, 'planned', 'Planned pause at layer 12'),
    ('PAUSE', json.dumps([{'attr': 0x0C000300, 'code': '0C000300_00030008', 'raw_code': 0x00030008,
                          'severity': 'info', 'message': 'Possible spaghetti'}]), 12, 'spaghetti', None),
    ('PAUSE', json.dumps([{'attr': 0x0C000300, 'raw_code': 0x00030008}]), 12, 'spaghetti', None),
    ('PAUSE', json.dumps([{'attr': 1, 'code': 2, 'raw_code': 2}]), 12, 'error', 'Printer error 00000001_00000002'),
])
def test_pause_cause_planned_spaghetti_error(ha_client, review_db, state, hms, layer, cause, reason):
    client, issue = ha_client
    review_db.execute(text('UPDATE printers SET gcode_state=:s, hms_errors=:h WHERE id=9'), {'s': state, 'h': hms})
    review_db.execute(text("INSERT INTO job_timeline_events(id,job_id,printer_id,kind,detail,occurred_at) "
                           "VALUES('t-paused',13,9,'paused','{}','2026-11-12 09:00:00')"))
    review_db.commit()
    printer = _printers(_get(client, issue))[9]
    assert printer['status'] == 'paused'
    assert printer['bench']['state'] == 'paused' and printer['bench']['pause_cause'] == cause
    assert printer['bench']['since'] == '2026-11-12T09:00:00Z'
    if reason:
        assert printer['bench']['reason'] == reason
    else:
        assert 'spaghetti' in printer['bench']['reason'].lower()


def test_vision_auto_pause_is_spaghetti(ha_client, review_db):
    """Scheduled prints retain vision classification through their timeline."""
    client, issue = ha_client
    review_db.execute(text("UPDATE printers SET gcode_state='PAUSED' WHERE id=9"))
    running = review_db.execute(text("SELECT id FROM print_jobs WHERE printer_id=9 AND status='running'")).scalar_one()
    review_db.execute(text("UPDATE print_jobs SET scheduled_job_id=13 WHERE id=:p"), {'p': running})
    review_db.execute(text("INSERT INTO vision_detections(printer_id,print_job_id,detection_type,confidence,status) "
                           "VALUES(9,:p,'spaghetti',0.9,'auto_paused')"), {'p': running})
    review_db.commit()
    assert _printers(_get(client, issue))[9]['bench']['pause_cause'] == 'spaghetti'


@pytest.mark.parametrize('progress,layer', [(42.5, 12), (60, 16), (None, None)])
@pytest.mark.parametrize('later_training', [False, True])
def test_unlinked_vision_pause_cannot_explain_a_later_pause(ha_client, review_db, monkeypatch, progress, layer, later_training):
    """The real writer drops unlinked resumes; latest progress cannot date a pause."""
    from core.job_timeline import TimelineWriter, event as timeline_event

    client, issue = ha_client
    running, scheduled = review_db.execute(text(
        "SELECT id, scheduled_job_id FROM print_jobs WHERE printer_id=9 AND status='running'"
    )).one()
    assert scheduled is None
    review_db.execute(text(
        "INSERT INTO vision_detections(printer_id,print_job_id,detection_type,confidence,status,created_at) "
        "VALUES(9,:p,'spaghetti',0.9,'auto_paused',:at)"
    ), {'p': running, 'at': _stamp(1800)})
    review_db.commit()

    # Exercise production identity resolution without a background worker or alert delivery.
    with monkeypatch.context() as patch:
        patch.setattr('core.job_timeline.threading.Thread.start', lambda self: None)
        writer = TimelineWriter(review_db.get_bind().url)
    try:
        item = timeline_event(1, 'resumed', printer_id=9, occurred_at=_stamp(900))
        item['resolve_printer'] = 9
        writer.enqueue(item)
        assert writer._drain()
    finally:
        writer.engine.dispose()
    assert review_db.execute(text(
        "SELECT count(*) FROM job_timeline_events WHERE printer_id=9 AND kind='resumed'"
    )).scalar_one() == 0

    if later_training:
        review_db.execute(text(
            "INSERT INTO vision_detections(printer_id,print_job_id,detection_type,confidence,status,created_at) "
            "VALUES(9,:p,'training_sample',0,'training',:at)"
        ), {'p': running, 'at': _stamp(600)})
    review_db.execute(text("UPDATE printers SET gcode_state='PAUSED' WHERE id=9"))
    review_db.execute(text("UPDATE print_jobs SET progress_percent=:progress,current_layer=:layer WHERE id=:p"),
                      {'progress': progress, 'layer': layer, 'p': running})
    review_db.commit()
    bench = _printers(_get(client, issue))[9]['bench']
    assert bench['state'] == 'paused'
    assert bench['pause_cause'] is None
    assert bench['reason'] == 'Paused (Vigil flagged this print earlier; cause of this pause unknown)'


@pytest.mark.parametrize('scheduled', [False, True])
@pytest.mark.parametrize('later_printer,later_status', [
    (9, 'training'), (9, 'pending'), (10, 'auto_paused'),
])
def test_ineligible_vision_rows_do_not_hide_auto_pause(ha_client, review_db, scheduled, later_printer, later_status):
    """Only auto-pauses for this print AND printer participate in latest selection."""
    client, issue = ha_client
    review_db.execute(text("UPDATE printers SET gcode_state='PAUSED' WHERE id=9"))
    running = review_db.execute(text("SELECT id FROM print_jobs WHERE printer_id=9 AND status='running'")).scalar_one()
    if scheduled:
        review_db.execute(text("UPDATE print_jobs SET scheduled_job_id=13 WHERE id=:p"), {'p': running})
    review_db.execute(text(
        "INSERT INTO vision_detections(printer_id,print_job_id,detection_type,confidence,status,created_at) "
        "VALUES(9,:p,'spaghetti',0.9,'auto_paused',:at)"
    ), {'p': running, 'at': _stamp(1800)})
    review_db.execute(text(
        "INSERT INTO vision_detections(printer_id,print_job_id,detection_type,confidence,status,created_at) "
        "VALUES(:printer,:p,:kind,0,:status,:at)"
    ), {'printer': later_printer, 'p': running, 'status': later_status, 'at': _stamp(600),
        'kind': 'training_sample' if later_status == 'training' else 'spaghetti'})
    review_db.commit()
    bench = _printers(_get(client, issue))[9]['bench']
    assert bench['pause_cause'] == ('spaghetti' if scheduled else None)
    assert bench['reason'] == ('Paused: possible spaghetti' if scheduled else
                               'Paused (Vigil flagged this print earlier; cause of this pause unknown)')


@pytest.mark.parametrize('hms,cause,reason', [
    ('[]', None, 'Paused (Vigil flagged this print earlier; cause of this pause unknown)'),
    (json.dumps([{'attr': 0x0C000300, 'code': 0x00030008}]), 'spaghetti', 'Paused: possible spaghetti'),
    (json.dumps([{'attr': 1, 'code': 2}]), 'error', 'Printer error 00000001_00000002'),
])
def test_recent_unlinked_detection_needs_current_fault_evidence(ha_client, review_db, hms, cause, reason):
    """Freshness alone proves nothing; active HMS still supplies a current cause."""
    client, issue = ha_client
    review_db.execute(text("UPDATE printers SET gcode_state='PAUSED',hms_errors=:hms WHERE id=9"), {'hms': hms})
    running = review_db.execute(text("SELECT id FROM print_jobs WHERE printer_id=9 AND status='running'")).scalar_one()
    review_db.execute(text(
        "INSERT INTO vision_detections(printer_id,print_job_id,detection_type,confidence,status,created_at) "
        "VALUES(9,:p,'spaghetti',0.9,'auto_paused',:at)"
    ), {'p': running, 'at': _stamp(1)})
    review_db.commit()
    bench = _printers(_get(client, issue))[9]['bench']
    assert bench['pause_cause'] == cause
    assert bench['reason'] == reason


def test_recorded_bambu_error_refreshes_in_status_and_pause_reason(ha_client, review_db, fault_tables):
    old = 'Printer code 0306-0900-0002-0007'
    review_db.execute(text("UPDATE printers SET api_type='bambu', api_key=NULL, last_error_code='03060900_00020007', "
                           "last_error_message=:message WHERE id=12"), {'message':old})
    review_db.commit()
    printer = _printers(_get(*ha_client))[12]
    assert printer['last_error']['message'] == printer['bench']['reason'] == 'Check the filament path.'
    assert review_db.execute(text('SELECT last_error_message FROM printers WHERE id=12')).scalar_one() == old


@pytest.mark.parametrize('visible, reason', [(False, 'Printer error'), (True, 'Check filament in slot 7.')])
def test_hidden_bambu_fault_text_stays_hidden_in_pause_reason(ha_client, review_db, fault_tables, monkeypatch, visible, reason):
    from core import crypto
    monkeypatch.setattr(crypto, 'decrypt', lambda _: '32XSYNTHETIC|synthetic')
    old = 'Printer code 0306-0900-0002-0008'
    entries = [{'code': '03060900_00020008', 'message': old}]
    if visible:
        entries.append({'code': '03060900_00020007', 'message': 'Printer code 0306-0900-0002-0007'})
    review_db.execute(text("UPDATE printers SET api_type='bambu', last_error_code='03060900_00020008', "
                           "last_error_message=:message, hms_errors=:entries WHERE id=12"),
                      {'message': old, 'entries': json.dumps(entries)})
    review_db.commit()
    printer = _printers(_get(*ha_client))[12]
    assert printer['bench']['reason'] == reason
    assert printer['last_error']['message'] == ''


def test_recorded_error_on_a_paused_non_bambu_printer_is_an_error_pause(ha_client):
    client, issue = ha_client
    bench = _printers(_get(client, issue))[12]['bench']  # fixture: PAUSED, unresolved 'Nozzle clog'
    assert bench['state'] == 'paused' and bench['pause_cause'] == 'error' and bench['reason'] == 'Nozzle clog'


def test_paused_reason_is_redacted_while_controlled_work_is_hidden(ha_client, review_db):
    client, issue = ha_client
    _job(review_db, 401, 'secret-bracket', 'printing', printer=9)
    _mark_controlled(review_db, 401)  # the caller is not in the audience
    review_db.commit()
    bench = _printers(_get(client, issue))[12]['bench']
    assert bench['pause_cause'] == 'error' and bench['reason'] == 'Details hidden (controlled work)'


def test_controlled_printer_work_is_named_controlled_and_details_withheld(ams, review_db):
    client, issue = ams
    _job(review_db, 401, 'secret-bracket', 'printing', printer=9)
    _mark_controlled(review_db, 401)  # printer 9 carries work this caller cannot name
    _job(review_db, 570, 'secret-visible', printer=9, model_id=12, ams_mapping='[0, 1]', duration_hours=1, quantity_on_bed=2)
    review_db.commit()
    response = client.get(URL, headers=issue(['read']))
    job = _printers(response.json())[9]['next_job']
    assert job['id'] == 570 and job['name'] == 'Controlled work'
    assert job['filaments'] is None and job['plate'] is None and job['ams_check'] is None
    assert job['est_minutes'] == 60
    import json
    assert 'secret-visible' not in response.text
    # Another, uncontrolled job in the fixture uses the same file, so look at this printer only.
    for leaked in ('#000000', 'PETG'):
        assert leaked not in json.dumps(_printers(response.json())[9])


def test_hidden_controlled_job_never_appears(ha_client, review_db):
    client, issue = ha_client
    before = _get(client, issue)['fleet']
    _job(review_db, 571, 'secret-queued', printer=10, duration_hours=4)
    _job(review_db, 572, 'secret-free', duration_hours=2)
    _mark_controlled(review_db, 571)
    review_db.execute(text("INSERT INTO controlled_jobs(job_id,audience_id,label,printer_tag,retention_days,marked_at,reason) "
                           "VALUES(572,1,'CUI','Secure',7,'2026-01-01T00:00:00+00:00','test')"))
    review_db.commit()
    response = client.get(URL, headers=issue(['read']))
    body = response.json()
    assert 'secret' not in response.text
    assert _printers(body)[10]['next_job'] is None and _printers(body)[10]['bench'] is None
    assert 572 not in {job['id'] for job in body['fleet']['next_unassigned']}
    for key in ('queue_length', 'queued_hours', 'queued_unestimated'):
        assert body['fleet'][key] == before[key]  # hidden work is not counted either


def test_audience_member_sees_the_controlled_job(ha_client, review_db):
    client, issue = ha_client
    _job(review_db, 573, 'member-part', printer=10)
    _mark_controlled(review_db, 573, member=True)
    review_db.commit()
    job = _printers(_get(client, issue))[10]['next_job']
    assert job['id'] == 573 and job['name'] != 'Controlled work'


def test_tenant_and_archived_education_jobs_are_not_surfaced(ha_client, review_db):
    client, issue = ha_client
    _job(review_db, 574, 'Foreign org', printer=10, charged_to_org_id=2)
    review_db.commit()
    body = _get(client, issue)
    assert _printers(body)[10]['next_job'] is None
    assert 13 in {job['id'] for job in body['fleet']['next_unassigned']}
    review_db.execute(text('UPDATE education_submissions SET archived_at=CURRENT_TIMESTAMP WHERE job_id=13'))
    review_db.commit()
    assert 13 not in {job['id'] for job in _get(client, issue)['fleet']['next_unassigned']}


def test_queued_hours_and_unestimated_jobs(ha_client, review_db):
    client, issue = ha_client
    before = _get(client, issue)['fleet']
    _job(review_db, 560, 'Two and a half', duration_hours=2.5)
    _job(review_db, 561, 'Half', 'submitted', printer=9, duration_hours=0.5)
    _job(review_db, 562, 'Zero estimate', 'scheduled', duration_hours=0)
    _job(review_db, 563, 'Finished', 'completed', duration_hours=9)
    review_db.commit()
    after = _get(client, issue)['fleet']
    assert after['queued_hours'] == pytest.approx(before['queued_hours'] + 3.0)
    assert after['queued_unestimated'] == before['queued_unestimated'] + 1
    assert after['queue_length'] == before['queue_length'] + 3


def test_day_start_is_local_midnight_in_the_server_zone():
    from modules.printers.integration_floor import day_start
    now = datetime(2026, 11, 12, 3, 30, tzinfo=timezone.utc)
    assert day_start(now, timezone(timedelta(hours=-5))) == datetime(2026, 11, 11, 5, 0, tzinfo=timezone.utc)
    assert day_start(now, timezone(timedelta(hours=13))) == datetime(2026, 11, 11, 11, 0, tzinfo=timezone.utc)
    assert day_start(now, timezone.utc) == datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc)


def test_day_totals_start_at_local_midnight(ha_client, review_db, monkeypatch):
    from modules.printers import integration_floor
    client, issue = ha_client
    zone = timezone(timedelta(hours=-5))
    from core import farm_time
    monkeypatch.setattr(farm_time, 'farm_zone_source', lambda db: ('Etc/GMT+5', 'setting'))  # fixed UTC-5
    start = integration_floor.day_start(datetime.now(timezone.utc), zone)
    minute = timedelta(minutes=1)
    rows = [(9, 'completed', start - minute), (9, 'completed', start + minute), (10, 'failed', start + 2 * minute),
            (10, 'failed', start - 2 * minute), (12, 'completed', start + 3 * minute),
            (71, 'completed', start + minute), (9, 'cancelled', start + minute),
            (9, 'cancelled', start - minute), (71, 'cancelled', start + minute)]  # 71 is another organization's printer
    for printer, status, ended in rows:
        review_db.execute(text("INSERT INTO print_jobs(printer_id,job_name,status,started_at,ended_at) "
                               "VALUES(:p,'part.gcode',:s,:a,:e)"),
                          {'p': printer, 's': status, 'a': _utc_text(ended - timedelta(hours=1)), 'e': _utc_text(ended)})
    review_db.commit()
    today = _get(client, issue)['fleet']['today']
    assert today == {'plates_done': 2, 'plates_failed': 1, 'plates_stopped': 1, 'plates_did_not_complete': 2, 'since': start.isoformat().replace('+00:00', 'Z')}


@pytest.mark.parametrize('status', ['completed', 'failed', 'cancelled'])
@pytest.mark.parametrize(('ended_at', 'count'), [
    ('2026-11-12 04:59:59.999999', 0),
    ('2026-11-12 05:00:00', 1),
    ('2026-11-12T03:00:00+00:00', 0),  # Moonraker: yesterday in New York
    ('2026-11-12T05:00:00+00:00', 1),
    ('2026-11-12T04:59:59.999999Z', 0),
    ('2026-11-12T05:00:00Z', 1),
    ('2026-11-12T06:59:59.999999+02:00', 0),
    ('2026-11-12T07:00:00+02:00', 1),
    ('2026-11-11T20:59:59.999999-08:00', 0),
    ('2026-11-11T21:00:00-08:00', 1),  # previous date, but midnight in New York
    (None, 0),
    ('invalid', 0),
])
def test_day_totals_compare_stored_instants(ha_client, review_db, monkeypatch, status, ended_at, count):
    from modules.printers import routes_integrations

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 12, 12, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setenv('TZ', 'America/New_York')
    monkeypatch.setattr(routes_integrations, 'datetime', FixedDateTime)
    review_db.execute(text("INSERT INTO print_jobs(printer_id,job_name,status,started_at,ended_at) "
                           "VALUES(9,'part.gcode',:status,'2026-11-11 00:00:00',:ended_at)"),
                      {'status': status, 'ended_at': ended_at})
    review_db.commit()
    client, issue = ha_client
    assert _get(client, issue)['fleet']['today'] == {
        'plates_done': count if status == 'completed' else 0,
        'plates_failed': count if status == 'failed' else 0,
        'plates_stopped': count if status == 'cancelled' else 0,
        'plates_did_not_complete': count if status in ('failed', 'cancelled') else 0,
        'since': '2026-11-12T05:00:00Z',
    }


def test_response_is_database_only_and_read_only(ams, review_db):
    client, issue = ams
    _job(review_db, 580, 'Bracket', printer=9, model_id=12, ams_mapping='[0, 1]', hold=1)
    _job(review_db, 581, 'Free', duration_hours=1)
    review_db.commit()
    headers = issue(['read'])
    assert client.get(URL, headers=headers).status_code == 200  # warm-up: first use of the token records its use
    writes = []
    engine = review_db.get_bind()

    def watch(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE')):
            writes.append(statement)
    event.listen(engine, 'before_cursor_execute', watch)
    try:
        # The fixture makes any printer or MQTT call raise; a 200 means none was made.
        assert client.get(URL, headers=headers).status_code == 200
    finally:
        event.remove(engine, 'before_cursor_execute', watch)
    touched = ('jobs', 'printers', 'print_jobs', 'job_timeline_events', 'filament_slots', 'vision_detections')
    assert not [s for s in writes if any(f' {t} ' in s or f' {t}(' in s for t in touched)]


def test_maintenance_hold_reports_out_of_service_and_keeps_the_printer_listed(ha_client, review_db):
    import json
    client, issue = ha_client
    before = {p['id']: p for p in _get(client, issue)['printers']}
    assert all(p['out_of_service'] is False for p in before.values())
    review_db.execute(text("INSERT INTO system_config(key,value) VALUES('printer.maintenance.10',:v)"),
                      {'v': json.dumps({'state': 'hold', 'note': 'Heatbed fault, waiting on a part', 'set_by': 3,
                                        'set_by_name': 'admin', 'set_at': '2026-11-12T05:00:00+00:00'})})
    review_db.execute(text("INSERT INTO system_config(key,value) VALUES('printer.maintenance.12',:v)"),
                      {'v': json.dumps({'state': 'warn', 'note': 'Nozzle wearing', 'set_by': 3, 'set_by_name': 'admin', 'set_at': None})})
    review_db.commit()
    after = {p['id']: p for p in _get(client, issue)['printers']}
    assert set(after) == set(before)                                  # still listed, camera flag untouched
    assert after[10]['camera_available'] == before[10]['camera_available']
    assert after[10]['out_of_service'] is True and after[12]['out_of_service'] is False
    if before[10]['status'] != 'paused':
        assert after[10]['bench'] == {'state': 'out_of_service', 'reason': 'Heatbed fault, waiting on a part',
                                      'since': '2026-11-12T05:00:00+00:00', 'pause_cause': None}


def test_day_totals_leave_out_another_organizations_job_on_a_shared_printer(ha_client, review_db):
    client, issue = ha_client
    before = _get(client, issue)['fleet']['today']
    now = __import__('datetime').datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
    review_db.execute(text("UPDATE printers SET shared=1 WHERE id=10"))
    review_db.execute(text("INSERT INTO jobs(id,item_name,status,charged_to_org_id,printer_id) VALUES(590,'foreign plate','completed',2,10),"
                           "(591,'own plate','completed',1,10)"))
    review_db.execute(text("INSERT INTO print_jobs(printer_id,job_name,status,started_at,ended_at,scheduled_job_id) VALUES"
                           "(10,'foreign','completed',:t,:t,590),(10,'own','completed',:t,:t,591),(10,'walk-up','failed',:t,:t,NULL)"), {'t': now})
    review_db.commit()
    after = _get(client, issue)['fleet']['today']
    assert after['plates_done'] == before['plates_done'] + 1      # own job only
    assert after['plates_failed'] == before['plates_failed'] + 1  # a print with no job counts with its printer


def test_ams_humidity_is_the_latest_reading_per_unit_and_never_zero_for_no_sensor(ha_client, review_db):
    client, issue = ha_client
    now = __import__('datetime').datetime.utcnow()
    fmt = lambda minutes: (now - __import__('datetime').timedelta(minutes=minutes)).strftime('%Y-%m-%d %H:%M:%S')
    rows = [(9, 0, 4, 22.0, 26, fmt(30)), (9, 0, 2, 23.4, 37.75, fmt(3)),      # latest wins: Bambu level 2
            (9, 1, 5, 21.0, None, fmt(3)),                                # driest
            (10, 0, 5, 0.0, None, fmt(3)),                                # AMS lite placeholder: no sensor
            (10, 1, None, 30.0, None, fmt(3)),                            # temperature only
            (12, 0, 1, 25.0, 49, fmt(60 * 30))]                         # older than a day: not reported
    for printer, unit, humidity, temperature, percent, at in rows:
        review_db.execute(text("INSERT INTO ams_telemetry(printer_id,ams_unit,humidity,temperature,humidity_percent,recorded_at) VALUES(:p,:u,:h,:t,:pct,:a)"),
                          {'p': printer, 'u': unit, 'h': humidity, 't': temperature, 'pct': percent, 'a': at})
    review_db.commit()
    printers = {p['id']: p for p in _get(client, issue)['printers']}
    nine = {u['unit']: u for u in printers[9]['ams']}
    assert (nine[0]['bambu_level'], nine[0]['humidity_index'], nine[0]['grade'], nine[0]['temperature_c']) == (2, 4, 'D', 23.4)
    assert (nine[1]['bambu_level'], nine[1]['humidity_index'], nine[1]['grade']) == (5, 1, 'A')
    assert 150 <= nine[0]['age_seconds'] <= 260 and nine[0]['recorded_at'].endswith('Z')
    assert [nine[0]['humidity_percent'], nine[1]['humidity_percent']] == [38, None]
    assert nine[0]['drying'] is None
    ten = {u['unit']: u for u in printers[10]['ams']}
    assert ten[0]['humidity_index'] is None and ten[0]['grade'] is None and ten[0]['temperature_c'] is None
    assert ten[1]['humidity_index'] is None and ten[1]['temperature_c'] == 30.0
    assert printers[12]['ams'] == []


def test_print_floor_drying_is_per_unit_fresh_and_scoped(ha_client, review_db):
    now = datetime.now(timezone.utc)
    for printer, unit, age in [(9, 0, 2), (9, 1, 16), (71, 0, 1)]:
        review_db.execute(text("INSERT INTO ams_telemetry(printer_id,ams_unit,recorded_at,dry_status,"
                               "dry_minutes_left,dry_target_temp,dry_filament) VALUES(:p,:u,:at,'drying',200,65,'PETG')"),
                          {'p': printer, 'u': unit, 'at': _utc_text(now - timedelta(minutes=age))})
    review_db.commit()
    printers = _printers(_get(*ha_client))
    assert 71 not in printers
    first, second = printers[9]['ams']
    assert first['drying'] == dict(status='drying', minutes_left=200, target_temp_c=65, filament='PETG')
    assert second['drying'] is None


def test_a_unit_without_a_humidity_sensor_is_not_recorded_as_dry():
    from modules.printers.monitors.mqtt_telemetry import parse_ams_env
    lite = {'ams': [{'id': '0', 'humidity': '5', 'humidity_raw': '0', 'temp': '0.0'}]}
    assert parse_ams_env(lite) == []
    real = {'ams': [{'id': '0', 'humidity': '2', 'humidity_raw': '44', 'temp': '23.4'}, {'id': '1', 'humidity': '5', 'temp': '21.0'}]}
    assert parse_ams_env(real) == [{'unit_idx': 0, 'humidity': 2, 'temperature': 23.4, 'humidity_percent': 44},
                                   {'unit_idx': 1, 'humidity': 5, 'temperature': 21.0, 'humidity_percent': None}]


# ---------------------------------------------------------------- Codex sign-off 11-12
def test_a_maintenance_note_is_withheld_while_controlled_work_is_hidden(ha_client, review_db):
    """The free-text hold note went out even when every other reason was redacted."""
    import json
    client, issue = ha_client
    review_db.execute(text("INSERT INTO system_config(key,value) VALUES('printer.maintenance.10',:v)"),
                      {'v': json.dumps({'state': 'hold', 'note': 'Waiting on secret-bracket rework', 'set_by': 3,
                                        'set_by_name': 'admin', 'set_at': '2026-11-12T05:00:00+00:00'})})
    review_db.commit()
    assert _printers(_get(client, issue))[10]['bench']['reason'] == 'Waiting on secret-bracket rework'
    _job(review_db, 401, 'secret-bracket', 'printing', printer=9)
    _mark_controlled(review_db, 401)  # the caller is not in the audience
    review_db.commit()
    bench = _printers(_get(client, issue))[10]['bench']
    assert bench['state'] == 'out_of_service' and bench['reason'] == 'Maintenance hold'


def test_a_vision_pause_from_before_the_last_resume_does_not_explain_this_pause(ha_client, review_db):
    """An old auto_paused detection made a later planned pause read as spaghetti."""
    client, issue = ha_client
    review_db.execute(text("UPDATE printers SET gcode_state='PAUSED' WHERE id=9"))
    running = review_db.execute(text("SELECT id FROM print_jobs WHERE printer_id=9 AND status='running'")).scalar_one()
    _job(review_db, 402, 'plain-part', 'printing', printer=9)
    review_db.execute(text("UPDATE print_jobs SET scheduled_job_id=402 WHERE id=:p"), {'p': running})
    job = 402
    review_db.execute(text("INSERT INTO vision_detections(printer_id,print_job_id,detection_type,confidence,status,created_at) "
                           "VALUES(9,:p,'spaghetti',0.9,'auto_paused','2026-11-12 08:00:00')"), {'p': running})
    review_db.execute(text("INSERT INTO job_timeline_events(id,job_id,printer_id,org_id,kind,detail,occurred_at) "
                           "VALUES('resume-after',:j,9,NULL,'resumed','{}','2026-11-12T08:30:00+00:00')"), {'j': job})
    review_db.commit()
    assert _printers(_get(client, issue))[9]['bench']['pause_cause'] != 'spaghetti'
    review_db.execute(text("INSERT INTO vision_detections(printer_id,print_job_id,detection_type,confidence,status,created_at) "
                           "VALUES(9,:p,'spaghetti',0.9,'auto_paused','2026-11-12 09:00:00')"), {'p': running})
    review_db.commit()
    assert _printers(_get(client, issue))[9]['bench']['pause_cause'] == 'spaghetti'


def test_the_model_fallback_reads_filament_type():
    from modules.printers.integration_floor import _needs
    needs, from_file = _needs({'filaments_json': None,
                               'color_requirements': '{"1": {"color": "black", "filament_type": "PETG", "grams": 40}}'})
    assert from_file is False and needs[0]['material'] == 'PETG'


def test_unlinked_print_plate_clear_is_visible_in_feed_and_printer_read(ha_client, review_db):
    from modules.printers import routes_controls, routes_crud
    client, issue = ha_client
    client.app.include_router(routes_controls.router)
    client.app.include_router(routes_crud.router)
    review_db.execute(text("UPDATE printers SET api_type='moonraker',slot_count=4,tags='[]',"
                           "timelapse_enabled=0,shared=0 WHERE id=10"))
    review_db.execute(text("INSERT INTO print_jobs(printer_id,filename,status,started_at,ended_at) "
                           "VALUES(10,'part.gcode','completed',:start,:end)"),
                      {'start': _stamp(600), 'end': _stamp(300)})
    review_db.commit()
    first = client.post('/printers/10/plate-cleared', headers=issue(['write:printers'])).json()
    expected = datetime.fromisoformat(first['plate_clear_confirmed_at'])
    shown = _printers(_get(client, issue))[10]['plate_clear_confirmed_at']
    assert datetime.fromisoformat(shown.replace('Z', '+00:00')) == expected
    printer = client.get('/printers/10', headers=issue(['read:printers', 'read:jobs'])).json()
    assert datetime.fromisoformat(printer['plate_clear_confirmed_at']) == expected
    assert client.post('/printers/10/plate-cleared', headers=issue(['write:printers'])).json() == first
    assert review_db.execute(text("SELECT COUNT(*) FROM audit_logs WHERE action='printer.plate_clear_confirmed'")).scalar_one() == 1


def _pause_episode(db, printer=9, hours=5, **changes):
    from core.system_config_values import write_config_text
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    attempt = db.execute(text("SELECT economic_uid FROM print_jobs WHERE printer_id=:p AND status='running' ORDER BY id DESC LIMIT 1"), {'p': printer}).scalar()
    episode = {'paused': True, 'since': since.isoformat(), 'at': since.isoformat(), 'attempt': attempt, **changes}
    write_config_text(db, 'pause_episode:' + str(printer), json.dumps(episode))
    db.execute(text("UPDATE printers SET gcode_state='PAUSE',last_seen=:now WHERE id=:id"), {'now': _utc_text(now), 'id': printer})
    db.commit()
    return since


def test_pause_duration_filament_and_fleet_for_hand_started_print(ha_client, review_db):
    client, issue = ha_client
    review_db.execute(text('UPDATE print_jobs SET scheduled_job_id=NULL WHERE printer_id=9'))
    since = _pause_episode(review_db, runout_at=(datetime.now(timezone.utc) - timedelta(hours=6)).isoformat())
    body = _get(client, issue)
    bench = _printers(body)[9]['bench']
    assert bench['since'] == since.isoformat().replace('+00:00', 'Z')
    assert 18000 <= bench['paused_seconds'] < 18010
    assert bench['paused_long'] is True and bench['pause_cause'] == 'filament'
    assert body['fleet']['paused_long'] == 1


@pytest.mark.parametrize('condition', ['off', 'unknown_time', 'offline', 'controlled'])
def test_pause_timing_unknown_and_visibility(ha_client, review_db, condition):
    from core.system_config_values import write_config_text
    client, issue = ha_client
    _pause_episode(review_db)
    if condition == 'off':
        write_config_text(review_db, 'pause_reminder_settings', json.dumps({'enabled': False}))
    elif condition == 'unknown_time':
        write_config_text(review_db, 'pause_episode:9', json.dumps({'paused': True}))
    elif condition == 'offline':
        review_db.execute(text("UPDATE printers SET last_seen='2020-01-01' WHERE id=9"))
    else:
        _mark_controlled(review_db, 13)
    review_db.commit()
    body = _get(client, issue)
    bench = _printers(body)[9]['bench']
    assert bench['paused_long'] is None
    assert body['fleet']['paused_long'] == 0


def test_pause_timing_under_threshold(ha_client, review_db):
    client, issue = ha_client
    _pause_episode(review_db, hours=1)
    bench = _printers(_get(client, issue))[9]['bench']
    assert 3600 <= bench['paused_seconds'] < 3610
    assert bench['paused_long'] is False


@pytest.mark.parametrize('hidden_by', ['organization', 'archived'])
def test_pause_times_and_count_exclude_invisible_jobs(ha_client, review_db, hidden_by):
    client, issue = ha_client
    review_db.execute(text('UPDATE print_jobs SET scheduled_job_id=13 WHERE printer_id=9'))
    if hidden_by == 'organization':
        _job(review_db, 903, 'Foreign print', printer=9, charged_to_org_id=2)
        review_db.execute(text('UPDATE print_jobs SET scheduled_job_id=903 WHERE printer_id=9'))
    else:
        review_db.execute(text('UPDATE education_submissions SET archived_at=CURRENT_TIMESTAMP WHERE job_id=13'))
    _pause_episode(review_db)
    body = _get(client, issue)
    bench = _printers(body)[9]['bench']
    assert bench['since'] is None and bench['paused_seconds'] is None and bench['paused_long'] is None
    assert body['fleet']['paused_long'] == 0


def test_h3c_colour_note_preserves_material_mismatch(ams, review_db):
    client, issue = ams
    _job(review_db, 642, 'Bracket', printer=9, model_id=12, ams_mapping='[0,1]')
    review_db.execute(text("UPDATE printers SET model='H3C', machine_type=NULL WHERE id=9"))
    review_db.execute(text("UPDATE filament_slots SET color_hex='FF0000',filament_type='PETG' WHERE printer_id=9 AND slot_number=1"))
    review_db.commit()
    check = _printers(_get(client, issue))[9]['next_job']['ams_check']
    assert check['status'] == 'mismatch'
    assert check['slots'][0]['ok'] is False and check['slots'][0]['color_warning'] == 'Colour differs'


@pytest.mark.parametrize('reading', ['PETG', 'PLA', None])
def test_external_feed_is_judged_by_the_printers_reading(ams, review_db, reading):
    """An externally fed position (empty AMS tray, printer reading present) counts as loaded with
    what the printer reads: a matching reading passes the next-job check, another material is a
    mismatch, and an empty tray with no reading stays empty."""
    client, issue = ams
    _job(review_db, 552, 'External feed', printer=9, model_id=12, ams_mapping='[0, 1]')
    sources = {'ams': {'type': ''}}
    if reading:
        sources['vir_slot'] = {'type': reading, 'color': '000000FF', 'observed_at': datetime.now(timezone.utc).isoformat()}
    review_db.execute(text("UPDATE printers SET model='H3C' WHERE id=9"))
    review_db.execute(text("UPDATE filament_slots SET filament_type='empty', color=NULL, tray_observation=:state "
                           "WHERE printer_id=9 AND slot_number=2"), {'state': json.dumps({'rack_filament_sources': sources})})
    review_db.commit()
    printer = _printers(_get(client, issue))[9]
    check = printer['next_job']['ams_check']
    slot = check['slots'][1]
    if reading == 'PETG':
        assert slot['loaded'] == {'material': 'PETG', 'color': None, 'color_hex': '#000000', 'externally_fed': True}
        assert check['status'] == 'match' and slot['ok'] is True and printer['next_job']['ready'] is True
        assert printer['bench'] is None
    elif reading == 'PLA':
        assert slot['loaded']['material'] == 'PLA' and slot['loaded']['externally_fed'] is True
        assert check['status'] == 'mismatch' and slot['ok'] is False and printer['next_job']['ready'] is False
        assert printer['bench']['reason'] == 'AMS slot 2: needs PETG #FFFFFF, has PLA'
    else:
        assert slot['loaded']['material'] is None and 'externally_fed' not in slot['loaded']
        assert check['status'] == 'mismatch' and slot['ok'] is False and printer['next_job']['ready'] is False
        assert printer['bench']['reason'] == 'AMS slot 2: needs PETG #FFFFFF, has empty'
