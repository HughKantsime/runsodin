"""Bambu end readings through the real terminal transaction, archive and ledger."""
import asyncio
import csv
import io
import json

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_attempt_observed_trays import monitor_database
from tests.test_contracts.test_spool_rfid_identity import identity_engine, inventory, postgres_server, rows, seed
from tests.test_contracts.test_tray_identity import USER

pytestmark = pytest.mark.parametrize('identity_engine', [
    'sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql),
], indirect=True)


@pytest.fixture
def attempt(inventory, monitor_database, monkeypatch):
    from core.config import settings
    from modules.notifications import alert_dispatch, event_dispatcher
    from modules.printers.monitors import mqtt_job_lifecycle as lifecycle
    from modules.archives import archive

    monkeypatch.setattr(settings, 'spoolman_url', 'http://spoolman.invalid')
    monkeypatch.setattr(lifecycle, '_education_policy', lambda: None)
    monkeypatch.setattr(archive, '_deliver_outbox_in_background', lambda **kw: None)
    for module, names in [(alert_dispatch, ('dispatch_alert', '_start_bed_cooled_monitor')),
                          (event_dispatcher, ('record_error', 'increment_care_counters'))]:
        for name in names:
            monkeypatch.setattr(module, name, lambda *a, **kw: None)
    for spool in (11, 12, 16, 17):
        seed(inventory, spool, sealed=False)
    with inventory.begin() as c:
        c.execute(text('UPDATE spools SET spoolman_spool_id=id+100'))
        c.execute(text('INSERT INTO filament_slots(printer_id,slot_number,assigned_spool_id) VALUES(1,1,11),(1,2,12),(1,6,16)'))
    return inventory


def start(engine, *, weights=(9.97, 395.23), mapping=(5, 0), percentages=None, identities=None, printer_only=False):
    from core.db_utils import get_db
    from modules.archives.services import capture_attempt_spools
    from modules.printers.monitors.mqtt_job_lifecycle import capture_mqtt_start_weights
    materials = [dict(slot=i + 1, used_grams=g, type='PLA') for i, g in enumerate(weights)]
    with engine.begin() as c:
        c.execute(text("INSERT INTO print_files(id,filename,org_id,filament_weight_grams,filaments_json) "
                       "VALUES(8,'part.3mf',1,:total,:materials)"), dict(total=sum(weights), materials=json.dumps(materials)))
        c.execute(text("INSERT INTO jobs(id,item_name,status,printer_id,charged_to_org_id,print_file_id,ams_mapping) "
                       "VALUES(87,'Part','printing',1,1,8,:mapping)"), dict(mapping=json.dumps(mapping) if mapping else None))
        c.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at,job_name) "
                       "VALUES(129,1,87,'running',CURRENT_TIMESTAMP,'Part')"))
        if printer_only:
            c.execute(text("UPDATE print_jobs SET scheduled_job_id=NULL WHERE id=129"))
    with get_db() as conn:
        assert capture_attempt_spools(conn, 129, 1, source='bambu')
        saved = capture_mqtt_start_weights(conn, 129, 1, {
            '_ams_remain': percentages or {1: 80, 2: 80, 6: 80}, '_ams_identity': identities or {}})
        conn.commit()
    return saved


def finish(engine, saved, end, status='completed', identities=None, job_id=87, *, repeats=2):
    from modules.printers.monitors.mqtt_job_lifecycle import record_job_ended
    for _ in range(repeats):
        record_job_ended(1, 'Fixture', 129, job_id, status, {'_ams_remain': end, '_ams_identity': identities or {}},
                         saved, lambda **kw: None)
    return rows(engine, 'SELECT p.filament_used_g,a.filament_used_grams,a.accounting_state,a.accounting_reason,'
                        'a.consumption_json FROM print_jobs p JOIN print_archives a ON a.print_job_id=p.id')[0]


def exported_part(routes, args):
    async def body():
        return ''.join([part async for part in routes.export_archive_log(**args, user_id=None).body_iterator])
    return next(r for r in csv.DictReader(io.StringIO(asyncio.run(body()))) if r['Print Name'] == 'Part')


def test_unlinked_tray_never_supplies_a_partial_total(attempt):
    with attempt.begin() as c:
        c.execute(text('UPDATE filament_slots SET assigned_spool_id=NULL WHERE slot_number=1'))
    saved = start(attempt)
    result = finish(attempt, saved, {6: 79, 1: 40})
    assert result[:4] == (None, pytest.approx(405.2), 'unresolved', 'no_bound_spool')
    assert [(e['slot_number'], e['grams_used']) for e in json.loads(result[4])] == [(6, 9.97), (1, 395.23)]
    assert not rows(attempt, 'SELECT id FROM spool_usage')


@pytest.mark.parametrize('change', ['missing_start', 'missing_end', 'rose', 'swap', 'rfid_swap'])
def test_incomplete_or_changed_tray_invalidates_whole_measurement(attempt, change):
    saved = start(attempt, percentages={6: 80} if change == 'missing_start' else None,
                  identities={1: {'tag': 'A'}} if change == 'rfid_swap' else None)
    if change == 'swap':
        with attempt.begin() as c:
            c.execute(text('UPDATE filament_slots SET assigned_spool_id=17 WHERE slot_number=1'))
    end = {6: 79}
    if change != 'missing_end':
        end[1] = 81 if change == 'rose' else 40
    result = finish(attempt, saved, end, identities={1: {'tag': 'B'}})
    assert result[:2] == (None, pytest.approx(405.2))
    assert not rows(attempt, 'SELECT id FROM spool_usage WHERE spool_id=17')


@pytest.mark.parametrize('initial,end,measured', [(1000, 78, 420), (250, 70, 425), (2000, 78, 440)])
def test_small_differences_charge_sliced_weights_once(attempt, initial, end, measured, monkeypatch):
    with attempt.begin() as c:
        c.execute(text('UPDATE spools SET initial_weight_g=:initial WHERE id=16'), dict(initial=initial))
    saved = start(attempt)
    result = finish(attempt, saved, {1: 40, 2: 79, 6: end})
    assert result[:4] == (measured, 405.2, 'accounted', None)
    from modules.archives.routes import archives_crud as routes
    with Session(attempt) as db:
        detail = routes.get_archive(db.scalar(text('SELECT id FROM print_archives')), USER, db)
        assert detail['filament_used_grams'] == pytest.approx(405.2)
        assert detail['ams_grams'] == measured and 'ams_incomplete' not in detail
        monkeypatch.setattr(routes, 'require_feature', lambda *a: None)
        args = dict(user=USER, db=db, printer_id=None, status=None, search=None, start_date=None, end_date=None, tag=None)
        assert routes.archive_log(**args, page=1, per_page=10, user_id=None)['items'][0]['ams_grams'] == measured
        assert exported_part(routes, args)['Filament (g)'] == '405.2'
    entries = json.loads(result[4])
    expected = [(11, 395.23), (16, 9.97)]
    assert [(e['spool_id'], e['grams_used']) for e in entries] == expected
    assert {e['quantity_provenance'] for e in entries} == {'sliced_estimate'}
    assert rows(attempt, 'SELECT spool_id,weight_used_g FROM spool_usage ORDER BY spool_id') == expected
    assert rows(attempt, 'SELECT id,remaining_weight_g FROM spools ORDER BY id') == [
        (11, pytest.approx(604.77)), (12, 1000), (16, pytest.approx(990.03)), (17, 1000)]
    assert rows(attempt, 'SELECT spool_id,spoolman_spool_id,grams_used,state FROM filament_delivery_outbox ORDER BY spool_id') == [
        (11, 111, 395.23, 'pending'), (16, 116, 9.97, 'pending')]


@pytest.mark.parametrize('end', [{6: 72, 1: 78}, {6: 72, 1: 40}])
def test_bad_distribution_even_when_total_matches_keeps_slots(attempt, end):
    result = finish(attempt, start(attempt, weights=(40, 60)), end)
    assert result[2:4] == ('unresolved', 'measured_material_distribution_unknown')
    assert [(e['slot_number'], e['grams_used'], e['measured_grams']) for e in json.loads(result[4])] == [
        (6, 40, 80), (1, 60, (80 - end[1]) * 10)]
    assert not rows(attempt, 'SELECT id FROM spool_usage')
    assert not rows(attempt, 'SELECT id FROM filament_delivery_outbox')


@pytest.mark.parametrize('status', ['failed', 'cancelled'])
@pytest.mark.parametrize('complete', [True, False])
def test_unsuccessful_multi_slot_never_charges_slices(attempt, status, complete):
    result = finish(attempt, start(attempt), {6: 79, 1: 70} if complete else {6: 79}, status)
    expected = 110 if complete else None
    assert result[:3] == (expected, expected, 'unresolved')
    assert not rows(attempt, 'SELECT id FROM spool_usage')


@pytest.mark.parametrize('plan', ['mapped', 'observed', 'unknown'])
def test_single_tray_only_uses_its_own_reading(attempt, plan):
    from modules.archives.attempt_accounting import record_attempt_tray
    saved = start(attempt, weights=(9.97,), mapping=(5,) if plan == 'mapped' else None)
    if plan == 'observed':
        with attempt.begin() as c:
            assert record_attempt_tray(c, 129, 1, 5)
    result = finish(attempt, saved, {6: 78, 1: 79})
    if plan == 'unknown':
        assert result[:3] == (None, 9.97, 'unresolved')
    else:
        assert result[:3] == (20, 9.97, 'accounted')
        assert rows(attempt, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(16, 9.97)]
        assert json.loads(result[4])[0]['quantity_provenance'] == 'sliced_confirmed'


@pytest.mark.parametrize('initial,sliced,end,reading,charged', [
    (1000, 3, 80, 0, 3), (1000, 3, 79, 10, 3), (1000, 3, 78, 20, 3), (1000, 3, 77, 30, 30),
    (2000, 9.97, 79, 20, 9.97), (2000, 120, 75, 100, 120), (2000, 60, 79, 20, 60),
    (1000, 10, 79, 10, 10), (1000, 30.01, 79, 10, 10), (1000, 0, 79, 10, 10),
])
def test_single_charge_keeps_the_ams_reading(attempt, initial, sliced, end, reading, charged):
    from modules.archives.routes import archives_crud as routes
    from modules.jobs.cost_actual import load_attempts
    with attempt.begin() as c:
        c.execute(text('UPDATE spools SET initial_weight_g=:weight,price=20 WHERE id=16'), dict(weight=initial))
    result = finish(attempt, start(attempt, weights=(sliced,), mapping=(5,)), {6: end})
    assert result[:4] == (reading or None, charged, 'accounted', None)
    entry, = json.loads(result[4])
    basis = 'sliced_confirmed' if charged == sliced else 'measured'
    if reading == 0:
        basis = 'sliced_estimate'
        assert 'measured_grams' not in entry
    assert (entry['spool_id'], entry['grams_used'], entry['quantity_provenance']) == (16, charged, basis)
    assert rows(attempt, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(16, charged)]
    assert rows(attempt, 'SELECT spool_id,grams_used FROM filament_delivery_outbox') == [(16, charged)]
    with Session(attempt) as db:
        detail = routes.get_archive(db.scalar(text('SELECT id FROM print_archives')), USER, db)
        assert detail['filament_used_grams'] == charged
        if basis == 'sliced_confirmed':
            assert detail['ams_grams'] == entry['measured_grams'] == reading
        else:
            assert 'ams_grams' not in detail
        usage, = load_attempts(db, [87])[87][0]['usage']
        assert (usage['grams'], usage['provenance'], usage['price']) == (charged, basis, 20)


@pytest.mark.parametrize('status', ['failed', 'cancelled'])
def test_unsuccessful_single_keeps_the_reading(attempt, status):
    result = finish(attempt, start(attempt, weights=(20,), mapping=(5,)), {6: 79}, status)
    assert result[:3] == (10, 10, 'accounted')
    assert json.loads(result[4])[0]['quantity_provenance'] == 'measured'
    assert rows(attempt, 'SELECT weight_used_g FROM spool_usage') == [(10,)]


@pytest.mark.parametrize('end', [{}, {6: 81}])
def test_missing_or_invalid_end_is_not_zero(attempt, end):
    result = finish(attempt, start(attempt, weights=(3,), mapping=(5,)), end)
    assert result[:3] == (None, 3, 'accounted')
    assert json.loads(result[4])[0]['quantity_provenance'] == 'sliced_estimate'


def test_only_valid_frozen_amounts_can_confirm_a_slice(attempt):
    from modules.archives.attempt_accounting import _single_quantity
    snapshot = {'mqtt_start_weights': {'11': {'initial_weight_g': 1000}}}
    assert _single_quantity(0, 3, snapshot, 11, True) == (3, 'sliced_estimate')
    assert _single_quantity(10, 3, snapshot, 16, True) == (10, 'measured')
    for invalid in (None, 0, -1, float('nan'), float('inf'), True):
        snapshot['mqtt_start_weights']['16'] = {'initial_weight_g': invalid}
        assert _single_quantity(10, 3, snapshot, 16, True) == (10, 'measured')
        assert _single_quantity(10, invalid, snapshot, 11, True) == (10, 'measured')


@pytest.mark.parametrize('reading,charged', [(10, 3), (30, 30)])
def test_manual_end_leaves_the_frozen_file_charge_to_the_archive(attempt, reading, charged):
    from modules.archives import archive
    from modules.jobs.completion_materials import deduct_manual_print_end
    start(attempt, weights=(3,), mapping=(5,))
    with attempt.begin() as c:
        c.execute(text("UPDATE print_jobs SET status='completed',filament_used_g=:reading WHERE id=129"),
                  dict(reading=reading))
        c.execute(text("UPDATE jobs SET status='completed' WHERE id=87"))
        assert deduct_manual_print_end(c, 87, 1, 129, 87, observed_grams=reading, archive_measurement=True) is None
    assert not rows(attempt, 'SELECT id FROM spool_usage')
    assert archive.recover_missing_archives()['recovered'] == 1
    assert archive.recover_missing_archives()['attempted'] == 0
    total, entries = rows(attempt, 'SELECT filament_used_grams,consumption_json FROM print_archives')[0]
    assert total == json.loads(entries)[0]['grams_used'] == charged
    assert rows(attempt, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(16, charged)]


@pytest.mark.parametrize('caller', ['mqtt', 'notifications'])
def test_confirmed_manual_print_end_charges_once(attempt, monkeypatch, caller):
    from core import event_bus, events
    from core.audit import log_audit
    from modules.archives import archive
    from modules.jobs.manual_run import start_stamp
    from modules.notifications import job_events
    from modules.printers.monitors.mqtt_job_lifecycle import record_job_ended

    saved = start(attempt, weights=(3,), mapping=(5,))
    with Session(attempt) as db:
        db.execute(text('UPDATE jobs SET actual_start=(SELECT started_at FROM print_jobs WHERE id=129) WHERE id=87'))
        started = db.scalar(text('SELECT actual_start FROM jobs WHERE id=87'))
        log_audit(db, 'job.started', 'job', 87, dict(manual=True, printer_id=1, linked_print_id=129,
                                                    actual_start=start_stamp(started)))
        if caller == 'notifications':
            # This caller reads the physical report already saved by the monitor.
            db.execute(text('UPDATE print_jobs SET filament_used_g=10 WHERE id=129'))
        db.commit()
    bus = event_bus.InMemoryEventBus()
    bus.subscribe(events.JOB_COMPLETED, archive._on_job_completed_event)
    monkeypatch.setattr(event_bus, '_bus', bus)
    monkeypatch.setattr(job_events, '_education_policy', lambda: None)
    monkeypatch.setattr(job_events, 'dispatch_alert', lambda **kw: None)
    monkeypatch.setattr(job_events, '_start_bed_cooled_monitor', lambda *args: None)
    for _ in range(2):
        if caller == 'mqtt':
            record_job_ended(1, 'Fixture', 129, 87, 'completed', {'_ams_remain': {6: 79}}, saved, lambda **kw: None)
        else:
            job_events.job_completed(1, 129)
        assert rows(attempt, 'SELECT status FROM jobs WHERE id=87') == [('completed',)]
        assert rows(attempt, 'SELECT filament_used_g FROM print_jobs') == [(10,)]
        assert rows(attempt, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(16, 3)]
        assert rows(attempt, 'SELECT spool_id,grams_used FROM filament_delivery_outbox') == [(16, 3)]
        (total, entries), = rows(attempt, 'SELECT filament_used_grams,consumption_json FROM print_archives')
        entry, = json.loads(entries)
        assert (total, entry['grams_used'], entry['measured_grams'], entry['quantity_provenance']) == (
            3, 3, 10, 'sliced_confirmed')


def ledger_state(engine):
    return (rows(engine, 'SELECT * FROM spool_usage ORDER BY id'),
            rows(engine, 'SELECT * FROM print_filament_evidence ORDER BY id'),
            rows(engine, 'SELECT id,remaining_weight_g FROM spools ORDER BY id'))


@pytest.mark.parametrize('source,charges,status', [
    ('operator_complete', {17: 3}, 'completed'),
    ('operator_complete', {16: 3, 17: 1}, 'completed'),
    ('archive', {16: 3}, 'completed'),
    ('operator_complete', {16: 3}, 'failed'),
])
def test_late_ams_end_cannot_confirm_an_ineligible_charge(attempt, source, charges, status):
    from core.filament_ledger import record_print_usage
    from core.print_attempts import sqlalchemy_runner
    saved = start(attempt, weights=(3,), mapping=(5,))
    with attempt.begin() as c:
        assert record_print_usage(sqlalchemy_runner(c), 129, source=source, grams_by_spool=charges).deducted
    before = ledger_state(attempt)
    assert [(row.spool_id, row.weight_used_g) for row in before[0]] == sorted(charges.items())
    result = finish(attempt, saved, {6: 79}, status)
    assert result[:4] == (10, 10, 'accounted', 'attempt_already_accounted')
    assert not result[4]
    assert ledger_state(attempt) == before


@pytest.mark.parametrize('end,sliced,operator_grams,confirmed', [
    (None, 3, 3, False), (79, 3, 3, True), (77, 3, 3, False), (79, 3, 5, False),
    (79, 2.35, 2.35, True), (79, 0.3, 0.1 + 0.2, True),
])
def test_operator_completion_charges_once_even_without_an_ams_end(attempt, monkeypatch, end, sliced, operator_grams, confirmed):
    from core.registry import registry
    from modules.jobs.routes import jobs_lifecycle
    from modules.organizations.services import EducationPolicyService
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())
    monkeypatch.setattr(jobs_lifecycle, 'get_usage_reporting', lambda db: 'none')
    saved = start(attempt, weights=(sliced,), mapping=(5,))
    with Session(attempt) as db:
        if operator_grams != sliced:
            # The current file can differ from the slice frozen at start.
            db.execute(text('UPDATE print_files SET filaments_json=:materials WHERE id=8'),
                       dict(materials=json.dumps([dict(slot=1, used_grams=operator_grams, type='PLA')])))
        for _ in range(2):
            jobs_lifecycle.complete_job(87, USER, db)
    before = ledger_state(attempt)
    assert [(row.spool_id, row.weight_used_g) for row in before[0]] == [(16, operator_grams)]
    if end is None:
        assert rows(attempt, 'SELECT status FROM print_jobs') == [('running',)]
        assert not rows(attempt, 'SELECT id FROM print_archives')
        return
    for _ in range(2):
        result = finish(attempt, saved, {6: end}, repeats=1)
        assert result[2:4] == ('accounted', 'attempt_already_accounted')
        if confirmed:
            assert result[:2] == (10, sliced)
            entry, = json.loads(result[4])
            assert (entry['spool_id'], entry['grams_used'], entry['measured_grams'], entry['quantity_provenance']) == (
                16, sliced, 10, 'sliced_confirmed')
        else:
            assert result[:2] == ((80 - end) * 10,) * 2
            assert not result[4]
        assert ledger_state(attempt) == before
        assert not rows(attempt, 'SELECT id FROM filament_delivery_outbox')


@pytest.mark.parametrize('end,reading,target', [(80, 0, 11), (79, 10, 11), (79, 10, 17)])
def test_single_charge_survives_recovery_and_tray_confirmation(attempt, monkeypatch, end, reading, target):
    from core.tray_identity import advance
    from modules.archives import archive
    from modules.printers import committed_terminal_events
    from modules.printers.monitors.mqtt_job_lifecycle import record_job_ended
    from tests.test_contracts.test_tray_identity import confirm

    saved = start(attempt, weights=(3,), mapping=(0,))

    def interrupted(**kwargs):
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(archive, 'create_print_archive', interrupted)
        patch.setattr(committed_terminal_events, 'publish_committed_completion', lambda *args: None)
        with pytest.raises(SystemExit):
            record_job_ended(1, 'Fixture', 129, 87, 'completed', {'_ams_remain': {1: end}}, saved, lambda **kw: None)
    # The tray can change between the terminal commit and the archive transaction.
    state, _ = advance({}, dict(tray_type='PLA', tray_color='FFFFFF'))
    state, _ = advance(state, dict(tray_type='PLA', tray_color='898989'))
    with attempt.begin() as c:
        c.execute(text('UPDATE filament_slots SET tray_observation=:state WHERE slot_number=1'), dict(state=json.dumps(state)))
    assert archive.recover_missing_archives()['recovered'] == 1
    assert rows(attempt, 'SELECT accounting_reason FROM print_archives') == [('spool_change_pending',)]
    assert not rows(attempt, 'SELECT id FROM spool_usage')
    # Spool 17 was not present at first start and has no confirming weight.
    replacement = target if target != 11 else None
    charged = reading if replacement else 3
    for replay in (False, True):
        response = confirm(attempt, 'new' if replacement else 'same', replacement, observed=state['id'])
        assert response['replayed'] is replay
        assert archive.recover_missing_archives()['attempted'] == 0
        assert archive.create_print_archive(129, 1, True)
        total, entries = rows(attempt, 'SELECT filament_used_grams,consumption_json FROM print_archives')[0]
        entry, = json.loads(entries)
        assert total == entry['grams_used'] == charged
        basis = 'measured' if replacement else 'sliced_confirmed' if reading else 'sliced_estimate'
        assert entry['quantity_provenance'] == basis
        if basis == 'sliced_confirmed':
            assert entry['measured_grams'] == reading
        elif not reading:
            assert 'measured_grams' not in entry
        assert rows(attempt, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(target, charged)]
        assert rows(attempt, 'SELECT spool_id,grams_used FROM filament_delivery_outbox') == [(target, charged)]


def test_old_archive_display_and_settlement_do_not_rewrite_history(attempt, monkeypatch):
    from modules.archives.routes import archives_crud as routes
    from modules.archives import archive
    from modules.archives.settlement_data import preview
    monkeypatch.setattr(routes, 'require_feature', lambda *a: None)
    start(attempt)
    entries = [dict(slot_number=6, grams_used=9.97), dict(slot_number=1, grams_used=395.23)]
    with attempt.begin() as c:
        c.execute(text("UPDATE print_jobs SET status='completed',filament_used_g=10 WHERE id=129"))
        c.execute(text("INSERT INTO print_archives(id,print_job_id,job_id,printer_id,org_id,print_name,status,"
                       "ownership_state,accounting_state,filament_used_grams,consumption_json) "
                       "VALUES(99,129,87,1,1,'Part','completed','known','unresolved',10,:entries)"),
                  dict(entries=json.dumps(entries)))
        c.execute(text("INSERT INTO print_archives(id,printer_id,org_id,print_name,status,ownership_state,filament_used_grams) "
                       "VALUES(100,1,1,'Other','completed','known',405.2)"))
    assert archive.create_print_archive(129, 1, True) == 99
    with Session(attempt) as db:
        original = db.execute(text('SELECT * FROM print_archives WHERE id=99')).mappings().one()
        data = preview(db, original, USER)
        assert data['settleable'] and data['grams']['measured'] == 10
        assert [(v['slot_number'], v['grams']) for v in data['suggested']] == [(6, 9.97), (1, 395.23)]
        detail = routes.get_archive(99, USER, db)
        compare = routes.compare_archives(99, 100, USER, db)
        assert 'filament_used_grams' not in compare['diff']
        args = dict(user=USER, db=db, printer_id=None, status=None, search=None, start_date=None, end_date=None, tag=None)
        listing = routes.list_archives(**args, page=1, per_page=10, accounting=None)
        log = routes.archive_log(**args, page=1, per_page=10, user_id=None)
        for row in [detail, compare['a'], *(next(r for r in page['items'] if r['id'] == 99) for page in (listing, log))]:
            assert (row['filament_used_grams'], row['ams_grams']) == (405.2, 10)
            assert 'ams_incomplete' not in row

        exported = exported_part(routes, args)
        assert exported['Filament (g)'] == '405.2' and len(exported) == 12
    assert rows(attempt, 'SELECT filament_used_grams,accounting_state FROM print_archives WHERE id=99') == [(10, 'unresolved')]
    assert not rows(attempt, 'SELECT id FROM spool_usage')


@pytest.mark.parametrize('end,measured', [(78, 420), (60, 600)])
def test_operator_completion_before_ams_end_keeps_one_charge(attempt, end, measured):
    from modules.jobs.completion_materials import deduct_completion_materials
    from modules.jobs.models import Job
    saved = start(attempt)
    with Session(attempt) as db:
        job = db.get(Job, 87)
        db.execute(text("UPDATE jobs SET status='completed' WHERE id=87"))
        assert len(deduct_completion_materials(db, job)[1]) == 2
        db.commit()
    result = finish(attempt, saved, {6: end, 1: 40})
    assert result[:4] == (measured, 405.2, 'accounted', 'attempt_already_accounted')
    assert rows(attempt, 'SELECT spool_id,weight_used_g FROM spool_usage ORDER BY spool_id') == [(11, 395.23), (16, 9.97)]
    assert not rows(attempt, 'SELECT id FROM filament_delivery_outbox')


@pytest.mark.parametrize('end,expected', [(55, 'accounted'), (54, 'unresolved')])
def test_shared_tray_is_measured_once_and_compared_to_combined_slices(attempt, end, expected):
    from modules.archives.settlement_data import preview
    saved = start(attempt, weights=(100, 100, 20), mapping=(5, 5, 0))
    result = finish(attempt, saved, {6: end, 1: 78})
    assert result[0] == (80 - end) * 10 + 20
    assert result[2] == expected
    if expected == 'accounted':
        assert rows(attempt, 'SELECT spool_id,weight_used_g FROM spool_usage ORDER BY spool_id') == [(11, 20), (16, 200)]
    else:
        with Session(attempt) as db:
            record = db.execute(text('SELECT * FROM print_archives WHERE print_job_id=129')).mappings().one()
            assert sum(item['grams'] for item in preview(db, record, USER)['suggested']) == 220


@pytest.mark.parametrize('status,stored,second', [
    ('completed', 10.1, 6), ('completed', 10, None), ('cancelled', 12, 6), ('failed', 12, 6),
])
def test_display_keeps_tolerance_incomplete_slots_and_unsuccessful_prints(attempt, status, stored, second):
    from modules.archives.materials import add_materials
    row = dict(id=99, status=status, filament_used_grams=stored,
               consumption=[dict(slot_number=1, grams_used=4), dict(slot_number=2, grams_used=second)])
    with Session(attempt) as db:
        add_materials(db, [row], USER)
    assert row['filament_used_grams'] == stored and 'ams_grams' not in row


@pytest.mark.parametrize('case', ['one', 'several', 'incomplete', 'unlinked', 'missing_end'])
def test_printer_start_uses_observed_trays_for_total_only(attempt, case):
    from modules.archives.attempt_accounting import record_attempt_tray, mark_attempt_tray_evidence_incomplete
    if case == 'unlinked':
        with attempt.begin() as c:
            c.execute(text('UPDATE filament_slots SET assigned_spool_id=NULL WHERE slot_number=1'))
    saved = start(attempt, printer_only=True)
    with attempt.begin() as c:
        assert record_attempt_tray(c, 129, 1, 5)
        if case != 'one':
            assert record_attempt_tray(c, 129, 1, 0)
        if case == 'incomplete':
            mark_attempt_tray_evidence_incomplete(c, 129, 1)
    end = {6: 78, 2: 70}
    if case != 'missing_end':
        end[1] = 76
    result = finish(attempt, saved, end, job_id=None)
    expected = {'one': 20, 'several': 60}.get(case)
    assert result[:4] == (expected, expected, 'unresolved', 'archive_ownership_unresolved')
    assert not rows(attempt, 'SELECT id FROM spool_usage')


def test_trays_can_measure_but_cannot_resolve_a_missing_mapping(attempt):
    from modules.archives.attempt_accounting import record_attempt_tray
    saved = start(attempt, weights=(40, 60), mapping=None)
    with attempt.begin() as c:
        assert record_attempt_tray(c, 129, 1, 5)
        assert record_attempt_tray(c, 129, 1, 0)
    result = finish(attempt, saved, {6: 76, 1: 74, 2: 70})
    assert result[:4] == (100, 100, 'unresolved', 'missing_material_mapping')
    assert not rows(attempt, 'SELECT id FROM spool_usage')
    assert not rows(attempt, 'SELECT id FROM filament_delivery_outbox')


@pytest.mark.parametrize('second,shown', [(60.1, False), (60.11, True)])
def test_accounted_ams_difference_must_exceed_a_tenth(attempt, second, shown):
    from modules.archives.routes import archives_crud as routes
    finish(attempt, start(attempt, weights=(40, second)), {6: 76, 1: 74})
    with Session(attempt) as db:
        detail = routes.get_archive(db.scalar(text('SELECT id FROM print_archives')), USER, db)
        assert detail['filament_used_grams'] == pytest.approx(40 + second)
        assert detail.get('ams_grams') == (100 if shown else None)
        assert 'ams_incomplete' not in detail


@pytest.mark.parametrize('end', [{6: 72}, {1: 70}, {6: 72, 1: 85}])
def test_partial_ams_can_hold_but_never_measure_a_print(attempt, end):
    result = finish(attempt, start(attempt, weights=(40, 60)), end)
    assert result[:4] == (None, 100, 'unresolved', 'measured_material_distribution_unknown')
    from modules.archives.routes import archives_crud as routes
    with Session(attempt) as db:
        detail = routes.get_archive(db.scalar(text('SELECT id FROM print_archives')), USER, db)
        assert detail['ams_incomplete'] is True and 'ams_grams' not in detail
    assert [(e['grams_used'], e['measured_grams']) for e in json.loads(result[4])] == [
        (40, 80 if 6 in end else None), (60, 100 if end.get(1) == 70 else None)]
    assert not rows(attempt, 'SELECT id FROM spool_usage')
    assert not rows(attempt, 'SELECT id FROM filament_delivery_outbox')


@pytest.mark.parametrize('end', [{6: 80, 1: 80, 2: 60}, {6: 80}, {1: 74, 6: 76}])
def test_stationary_or_matching_ams_needs_no_warning(attempt, end):
    from modules.archives.routes import archives_crud as routes
    result = finish(attempt, start(attempt, weights=(40, 60)), end)
    assert result[:4] == (100 if end[6] == 76 else None, 100, 'accounted', None)
    assert rows(attempt, 'SELECT spool_id,weight_used_g FROM spool_usage ORDER BY spool_id') == [(11, 60), (16, 40)]
    with Session(attempt) as db:
        assert 'ams_grams' not in routes.get_archive(db.scalar(text('SELECT id FROM print_archives')), USER, db)


@pytest.mark.parametrize('end', [{1: 40, 6: 78}, {6: 72}])
def test_recover_committed_end_uses_saved_slot_readings_once(attempt, monkeypatch, end):
    from modules.archives import archive
    from modules.printers import committed_terminal_events
    from modules.printers.monitors.mqtt_job_lifecycle import record_job_ended

    def interrupted(**kwargs):
        raise SystemExit

    saved = start(attempt)
    with monkeypatch.context() as patch:
        patch.setattr(archive, 'create_print_archive', interrupted)
        patch.setattr(committed_terminal_events, 'publish_committed_completion', lambda *args: None)
        with pytest.raises(SystemExit):
            record_job_ended(1, 'Fixture', 129, 87, 'completed', {'_ams_remain': end}, saved, lambda **kw: None)
    status, grams, snapshot = rows(attempt, 'SELECT status,filament_used_g,spool_snapshot FROM print_jobs')[0]
    assert status == 'completed' and grams == (420 if 1 in end else None)
    assert json.loads(snapshot)['mqtt_slot_readings']['6']['grams'] == (80 - end[6]) * 10
    assert not rows(attempt, 'SELECT id FROM print_archives')
    assert not rows(attempt, 'SELECT id FROM spool_usage')
    assert archive.recover_missing_archives()['recovered'] == 1
    assert archive.recover_missing_archives()['attempted'] == 0
    assert archive.create_print_archive(129, 1, True)
    state, reason, total = rows(attempt, 'SELECT accounting_state,accounting_reason,filament_used_grams FROM print_archives')[0]
    assert total == pytest.approx(405.2)
    if 1 in end:
        assert (state, reason) == ('accounted', None)
        expected = [(11, 395.23), (16, 9.97)]
    else:
        assert (state, reason) == ('unresolved', 'measured_material_distribution_unknown')
        expected = []
    assert rows(attempt, 'SELECT spool_id,weight_used_g FROM spool_usage ORDER BY spool_id') == expected
    assert rows(attempt, 'SELECT spool_id,grams_used FROM filament_delivery_outbox ORDER BY spool_id') == expected
