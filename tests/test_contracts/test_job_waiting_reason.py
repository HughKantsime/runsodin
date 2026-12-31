"""GET /jobs: a queued job says what it is waiting for (spec first-run-followups item 4).

waiting_reason is computed on read from what the database already holds. Each test builds the
condition, reads the reason, fixes the condition and reads again: the reason must be gone.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import Response
from sqlalchemy import event, text

from tests.test_contracts.test_education_classes_migration import native_engine  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_db, review_session  # noqa: F401
from tests.test_contracts.test_idempotency_postgres import pg_engine  # noqa: F401
from tests.test_contracts.test_product_bom_integrity import bom_client  # noqa: F401

OPERATOR = {'id': 3, 'role': 'operator', 'group_id': 1, 'is_active': True}
VIEWER = {'id': 4, 'role': 'viewer', 'group_id': 1, 'is_active': True}
OTHER_ORG = {'id': 5, 'role': 'viewer', 'group_id': 2, 'is_active': True}
# A scoped token that may read jobs but not printers.
JOBS_ONLY = {**VIEWER, '_token_scopes': ['read:jobs']}


def stamp(moment):
    return moment.strftime('%Y-%m-%d %H:%M:%S')


def utcnow():
    return datetime.now(timezone.utc).replace(microsecond=0)


def add_job(db, identifier, status, **columns):
    values = {**dict(id=identifier, item_name=f'Waiting {identifier}', status=status, charged_to_org_id=1, quantity=1,
                     hold=0, is_locked=0, priority=3, created_at=stamp(utcnow()), updated_at=stamp(utcnow())), **columns}
    db.execute(text(f"INSERT INTO jobs({','.join(values)}) VALUES({','.join(':' + key for key in values)})"), values)
    db.commit()


def run(db, sql, **params):
    db.execute(text(sql), params)
    db.commit()


def online(db, printer_id, state='IDLE'):
    run(db, 'UPDATE printers SET gcode_state=:state,last_seen=:seen WHERE id=:id', state=state, seen=stamp(utcnow()), id=printer_id)


def refuse(db, job_id, code, *, kind='gate_refused', minutes_ago=5, printer_id=9):
    run(db, "INSERT INTO job_timeline_events(id,job_id,printer_id,org_id,kind,code,detail,occurred_at) "
            "VALUES(:id,:job,:printer,1,:kind,:code,'{}',:at)", id=f'{job_id}-{kind}-{minutes_ago}', job=job_id, printer=printer_id,
        kind=kind, code=code, at=(utcnow() - timedelta(minutes=minutes_ago)).isoformat())


def reasons(db, user=OPERATOR):
    """{job id: waiting_reason} exactly as GET /jobs computes it for this caller."""
    from modules.jobs.routes.jobs_crud import list_jobs
    db.expire_all()
    rows = list_jobs(status=None, printer_id=None, finished_since=None, order='queue', org_id=None, limit=500, offset=0,
                     q=None, held=None, unassigned=False, response=Response(), current_user=user, _agent_scope={}, db=db)
    return {row.id: row.waiting_reason for row in rows if row.id >= 900}  # the fixture database has jobs of its own


@pytest.fixture
def db(review_db, monkeypatch):  # noqa: F811
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())
    run(review_db, "UPDATE printers SET shared=0,tags='[]',slot_count=4")
    run(review_db, "DELETE FROM system_config WHERE key='scheduler_blackout'")
    run(review_db, "INSERT INTO system_config(key,value) VALUES('scheduler_blackout',:value)",
        value=json.dumps({'start': '00:00', 'end': '00:00'}))  # quiet hours off unless a test turns them on
    online(review_db, 9)
    online(review_db, 10)
    return review_db


# ---- each reason, and that it clears ----

def test_approval_and_hold_come_from_the_job_itself(db):
    add_job(db, 901, 'submitted')
    add_job(db, 902, 'pending', hold=1)
    add_job(db, 903, 'scheduled', hold=1, printer_id=9)
    found = reasons(db)
    assert found[901] == {'code': 'awaiting_approval'}
    assert found[902] == {'code': 'on_hold'} and found[903] == {'code': 'on_hold'}
    run(db, "UPDATE jobs SET status='pending' WHERE id=901")
    run(db, 'UPDATE jobs SET hold=0 WHERE id IN (902,903)')
    assert reasons(db) == {901: None, 902: None, 903: None}


@pytest.mark.parametrize('status', ['printing', 'paused', 'completed', 'failed', 'cancelled', 'rejected'])
def test_printing_and_finished_jobs_have_no_reason(db, status):
    # Even with everything that would make a queued job wait: held, refused, on an offline printer.
    run(db, 'UPDATE printers SET last_seen=NULL WHERE id=9')
    add_job(db, 905, status, hold=1, printer_id=9)
    refuse(db, 905, 'MATERIAL_MISMATCH')
    assert reasons(db)[905] is None


def test_a_job_that_is_simply_next_has_no_reason(db):
    add_job(db, 906, 'pending')
    add_job(db, 907, 'scheduled', printer_id=9)
    assert reasons(db) == {906: None, 907: None}


def test_protocol_target_waits_until_a_matching_printer_is_available(db):
    run(db, "UPDATE printers SET api_type=NULL")
    add_job(db, 901, 'pending', target_type='protocol', target_filter='  mOoNrAkEr ')
    add_job(db, 902, 'pending', target_type='protocol', target_filter='  ')
    unavailable = {'code': 'no_printer_can_run_it'}
    assert reasons(db) == {901: unavailable, 902: unavailable}
    run(db, "UPDATE printers SET api_type=' Moonraker ' WHERE id=9")
    assert reasons(db) == {901: None, 902: unavailable}


def test_needs_filament_mapping_until_a_mapping_is_saved(db):
    add_job(db, 910, 'scheduled', printer_id=9)
    refuse(db, 910, 'AMS_MAPPING_REQUIRED')
    assert reasons(db)[910] == {'code': 'needs_filament_mapping'}
    run(db, "UPDATE jobs SET ams_mapping='[0]' WHERE id=910")
    assert reasons(db)[910] is None


def test_printer_offline_then_back(db):
    add_job(db, 920, 'scheduled', printer_id=9)
    run(db, 'UPDATE printers SET last_seen=:seen WHERE id=9', seen=stamp(utcnow() - timedelta(minutes=10)))
    assert reasons(db)[920] == {'code': 'printer_offline', 'printer_id': 9}
    online(db, 9)
    assert reasons(db)[920] is None


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
class TestLongOffline:
    offline = {'code': 'printer_offline_long', 'hours': 72}

    @pytest.fixture
    def fleet(self, native_engine):
        from core.scheduler_settings import set_skip_offline_hours
        with review_session(native_engine) as db:
            set_skip_offline_hours(db, 72)
            run(db, "UPDATE printers SET last_seen=:seen, tags='[]'", seen=stamp(utcnow() - timedelta(hours=100)))
            yield db

    def test_only_eligible_printer_and_private_reason(self, fleet):
        from core.scheduler_settings import set_skip_offline_hours
        from modules.jobs.schemas import WaitingReason
        online(fleet, 10)
        run(fleet, """UPDATE printers SET tags='["enclosed"]' WHERE id=9""")
        add_job(fleet, 901, 'pending', required_tags='["enclosed"]', hold=False, is_locked=False)
        for actor in (OPERATOR, JOBS_ONLY):
            reason = reasons(fleet, actor)[901]
            assert reason == self.offline
            assert WaitingReason(**reason).model_dump() == self.offline
        set_skip_offline_hours(fleet, 0)
        assert reasons(fleet)[901] is None

    def test_pin_and_job_status(self, fleet):
        online(fleet, 10)
        for identifier, target in [(901, '9'), (902, '10'), (903, None)]:
            add_job(fleet, identifier, 'pending', target_type='specific', target_filter=target, hold=False, is_locked=False)
        add_job(fleet, 904, 'pending', target_type='specific', target_filter='9', hold=True, is_locked=False)
        add_job(fleet, 905, 'scheduled', printer_id=9, hold=False, is_locked=False)
        add_job(fleet, 906, 'printing', printer_id=9, hold=False, is_locked=False)
        assert reasons(fleet) == {901: self.offline, 902: None, 903: None, 904: {'code': 'on_hold'},
                                  905: {'code': 'printer_offline', 'printer_id': 9}, 906: None}

    @pytest.mark.parametrize('change', ["plug_type='tasmota', plug_auto_on=TRUE", 'last_seen=NULL'])
    def test_planner_exemptions(self, fleet, change):
        add_job(fleet, 901, 'pending', hold=False, is_locked=False)
        assert reasons(fleet)[901] == self.offline
        run(fleet, f'UPDATE printers SET {change} WHERE id=9')
        assert reasons(fleet)[901] is None

    def test_calendar_only_considers_printers_the_planner_can_use(self, fleet, monkeypatch):
        from core import printer_reservations
        monkeypatch.setattr(printer_reservations, 'mode', lambda: 'all')
        now = utcnow().replace(tzinfo=None)
        run(fleet, "INSERT INTO printer_reservations(printer_id,starts_at,ends_at,note,created_at) "
                   "VALUES(10,:start,:end,'',:start)", start=now - timedelta(hours=1), end=now + timedelta(hours=1))
        add_job(fleet, 901, 'pending', hold=False, is_locked=False)
        add_job(fleet, 902, 'pending', target_type='specific', target_filter='10', hold=False, is_locked=False)
        got = reasons(fleet)
        # The pinned job keeps its calendar reason (spec Amendment 1); the free job sees no usable printer.
        assert got[901] == self.offline and got[902]['code'] == 'printer_reserved'
        online(fleet, 10)
        assert reasons(fleet, JOBS_ONLY) == {901: {'code': 'printer_reserved'}, 902: {'code': 'printer_reserved'}}

    def test_pin_missing_tag_precedes_long_offline(self, fleet):
        add_job(fleet, 901, 'pending', target_type='specific', target_filter='9',
                required_tags='["enclosed"]', hold=False, is_locked=False)
        assert reasons(fleet)[901] == {'code': 'no_printer_can_run_it',
                                       'detail': 'the pinned printer does not have the tag "enclosed"'}

    def test_inactive_pin_is_left_to_pinned_printer_issue(self, fleet):
        run(fleet, 'UPDATE printers SET is_active=FALSE WHERE id=9')
        add_job(fleet, 901, 'pending', target_type='specific', target_filter='9', hold=False, is_locked=False)
        assert reasons(fleet)[901] is None

    def test_pin_circuit_limit_precedes_long_offline(self, fleet, monkeypatch):
        from modules.jobs import power_circuits
        monkeypatch.setattr(power_circuits, 'enabled', lambda: True)
        run(fleet, "INSERT INTO power_circuits(id,name,limit_watts,created_at,updated_at) "
                   "VALUES(1,'East',400,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)")
        run(fleet, "INSERT INTO power_circuit_printers(printer_id,circuit_id,print_watts) VALUES(9,1,400),(10,1,400)")
        add_job(fleet, 901, 'pending', target_type='specific', target_filter='9', hold=False, is_locked=False)
        add_job(fleet, 902, 'printing', printer_id=10, hold=False, is_locked=False)
        limited = {'code': 'circuit_limit', 'circuit_name': 'East'}
        assert reasons(fleet)[901] == limited
        assert reasons(fleet, JOBS_ONLY)[901] == {'code': 'circuit_limit'}
        run(fleet, "UPDATE printers SET plug_type='tasmota', plug_auto_on=TRUE WHERE id=9")
        assert reasons(fleet)[901] == limited
        run(fleet, "UPDATE printers SET plug_auto_on=FALSE WHERE id=9")
        online(fleet, 9)
        assert reasons(fleet)[901] == limited

    @staticmethod
    def reads_before_offline_check(fleet, jobs, actor, now=None):
        from core.scheduler_settings import SKIP_OFFLINE_KEY
        from modules.jobs.waiting_reason import add_waiting_reasons
        statements = []

        def capture(_conn, _cursor, statement, parameters, *_):
            if 'system_config' in statement:
                values = parameters.values() if isinstance(parameters, dict) else parameters
                assert SKIP_OFFLINE_KEY not in values
            statements.append(statement)

        event.listen(fleet.get_bind(), 'before_cursor_execute', capture)
        try:
            add_waiting_reasons(fleet, jobs, actor, now=now)
        finally:
            event.remove(fleet.get_bind(), 'before_cursor_execute', capture)
        return len(statements)

    def test_old_refusals_precede_long_offline_without_destination_reads(self, fleet):
        from modules.jobs.models import Job
        add_job(fleet, 901, 'pending', target_type='specific', target_filter='9', hold=False, is_locked=False)
        add_job(fleet, 902, 'pending', printer_id=10, hold=False, is_locked=False)
        refuse(fleet, 901, 'MATERIAL_MISMATCH')
        refuse(fleet, 902, 'MATERIAL_MISMATCH', printer_id=10)
        jobs = fleet.query(Job).filter(Job.id.in_([901, 902])).all()
        # Only the latest refusal query, with no destination or settings lookup.
        assert self.reads_before_offline_check(fleet, jobs, JOBS_ONLY) == 1
        assert [job.waiting_reason for job in jobs] == [{'code': 'dispatch_refused'}] * 2

    @pytest.mark.parametrize('limit, quiet_zone, clock', [(0, None, '11:00'), (72, 'Asia/Tokyo', '20:00')])
    def test_reserved_pin_skips_material_setup(self, fleet, monkeypatch, limit, quiet_zone, clock):
        from core import printer_availability, printer_reservations
        from core.scheduler_settings import set_skip_offline_hours
        from modules.jobs import power_circuits
        from modules.jobs.models import Job
        monkeypatch.setattr(printer_reservations, 'mode', lambda: 'all')
        monkeypatch.setattr(printer_availability, 'enabled', lambda: False)
        monkeypatch.setattr(power_circuits, 'enabled', lambda: False)
        set_skip_offline_hours(fleet, limit)
        now = utcnow().replace(tzinfo=None, hour=10, minute=0)
        run(fleet, "DELETE FROM system_config WHERE key IN ('farm_timezone','scheduler_blackout')")
        monkeypatch.setenv('TZ', 'UTC')
        if quiet_zone:
            run(fleet, "INSERT INTO system_config(key,value) VALUES('scheduler_blackout',:value)",
                value=json.dumps({'timezone': quiet_zone}))
        run(fleet, "INSERT INTO printer_reservations(printer_id,starts_at,ends_at,note,created_at) "
                   "VALUES(9,:start,:end,'',:start)", start=now - timedelta(hours=1), end=now + timedelta(hours=1))
        add_job(fleet, 901, 'pending', target_type='specific', target_filter='9', hold=False, is_locked=False)
        job = fleet.get(Job, 901)
        # Refusals, reservations, print timing, farm zone.
        assert self.reads_before_offline_check(fleet, [job], OPERATOR, now=now) == 4
        assert job.waiting_reason['code'] == 'printer_reserved'
        assert job.waiting_reason['detail'] == f'Printer reserved until {clock}'

    def test_limit_off_no_extra_reads_for_ineligible_pin_or_scheduled_job(self, fleet):
        from core.scheduler_settings import set_skip_offline_hours
        from modules.jobs.models import Job
        set_skip_offline_hours(fleet, 0)
        add_job(fleet, 901, 'pending', target_type='specific', target_filter='9',
                required_tags='["missing"]', hold=False, is_locked=False)
        add_job(fleet, 902, 'scheduled', printer_id=9, hold=False, is_locked=False)
        pending, scheduled = fleet.get(Job, 901), fleet.get(Job, 902)
        # Refusals, assigned printer and the automatic sending switch for scheduled. For
        # pending, refusals, active printers, three material reads and the pin status.
        assert self.reads_before_offline_check(fleet, [scheduled], OPERATOR) == 3
        assert self.reads_before_offline_check(fleet, [pending], OPERATOR) == 6
        assert scheduled.waiting_reason['code'] == 'printer_offline'
        assert pending.waiting_reason['code'] == 'no_printer_can_run_it'

    def test_setting_read_once_only_when_eligible(self, fleet):
        from core.scheduler_settings import SKIP_OFFLINE_KEY
        from modules.jobs.models import Job
        from modules.jobs.waiting_reason import add_waiting_reasons
        for identifier in range(901, 904):
            add_job(fleet, identifier, 'pending', hold=False, is_locked=False)
        add_job(fleet, 904, 'pending', required_tags='["missing"]', hold=False, is_locked=False)
        add_job(fleet, 905, 'scheduled', printer_id=9, hold=False, is_locked=False)
        jobs = fleet.query(Job).filter(Job.id.between(901, 903)).all()
        ineligible, scheduled = fleet.get(Job, 904), fleet.get(Job, 905)
        reads = []

        def capture(_conn, _cursor, statement, parameters, _context, _many):
            values = parameters.values() if isinstance(parameters, dict) else parameters
            if 'system_config' in statement and SKIP_OFFLINE_KEY in values:
                reads.append(statement)

        event.listen(fleet.get_bind(), 'before_cursor_execute', capture)
        try:
            # At the supplied time all three jobs still had printers within the limit.
            add_waiting_reasons(fleet, jobs, OPERATOR, now=utcnow() - timedelta(hours=48))
            assert len(reads) == 1
            assert [job.waiting_reason for job in jobs] == [None, None, None]
            add_waiting_reasons(fleet, [ineligible], OPERATOR)
            assert len(reads) == 1
            add_waiting_reasons(fleet, [scheduled], OPERATOR)
            assert len(reads) == 1
        finally:
            event.remove(fleet.get_bind(), 'before_cursor_execute', capture)


def test_printer_busy_carries_the_running_prints_estimated_end(db):
    add_job(db, 930, 'scheduled', printer_id=9)
    online(db, 9, 'RUNNING')
    assert reasons(db)[930] == {'code': 'printer_busy', 'printer_id': 9}  # no estimate known: no end time
    run(db, "INSERT INTO print_jobs(printer_id,job_name,status,started_at,remaining_minutes) "
            "VALUES(9,'other.gcode','running',:start,45)", start=stamp(utcnow() - timedelta(minutes=20)))
    reason = reasons(db)[930]
    assert reason['code'] == 'printer_busy' and reason['printer_id'] == 9
    assert abs((reason['until'] - (utcnow() + timedelta(minutes=45))).total_seconds()) < 60
    online(db, 9, 'PAUSE')  # a paused print has no trustworthy end
    assert reasons(db)[930] == {'code': 'printer_busy', 'printer_id': 9}
    online(db, 9, 'FINISH')
    assert reasons(db)[930] is None


def test_busy_queue_counts_scheduled_jobs_by_start_and_keeps_the_running_eta(db):
    online(db, 9, 'RUNNING')
    run(db, "INSERT INTO print_jobs(printer_id,job_name,status,started_at,remaining_minutes) "
            "VALUES(9,'other.gcode','running',:start,45)", start=stamp(utcnow()))
    add_job(db, 931, 'printing', printer_id=9, scheduled_start='2030-01-01 08:00:00')
    add_job(db, 932, 'pending', printer_id=9, scheduled_start='2030-01-01 09:00:00')
    add_job(db, 933, 'scheduled', printer_id=9, scheduled_start='2030-01-01 12:00:00', priority=1)
    add_job(db, 934, 'scheduled', printer_id=9, scheduled_start='2030-01-01T10:00:00Z')
    add_job(db, 935, 'scheduled', printer_id=9, scheduled_start='2030-01-01 11:00:00')
    found = reasons(db)
    first = found[934]
    assert set(first) == {'code', 'printer_id', 'until'} and first['code'] == 'printer_busy'
    assert found[935] == {**first, 'ahead': 1}
    assert found[933] == {**first, 'ahead': 2}
    assert reasons(db, JOBS_ONLY)[933] == {'code': 'printer_busy'}


def test_paused_and_printing_queues_rank_ties_and_missing_starts_separately(db):
    online(db, 9, 'PAUSE')
    online(db, 10, 'RUNNING')
    for pid, base in [(9, 940), (10, 950)]:
        start = '2030-01-01 10:00:00'
        add_job(db, base, 'scheduled', printer_id=pid, priority=1)
        add_job(db, base + 1, 'scheduled', printer_id=pid, scheduled_start=start)
        add_job(db, base + 2, 'scheduled', printer_id=pid, scheduled_start=start, queue_position=1)
        add_job(db, base + 3, 'scheduled', printer_id=pid, scheduled_start=start, priority=2)
        add_job(db, base + 4, 'scheduled', printer_id=pid, priority=1, queue_position=2)
    found = reasons(db)
    for pid, base in [(9, 940), (10, 950)]:
        busy = {'code': 'printer_busy', 'printer_id': pid}
        assert found[base + 3] == busy
        for ahead, offset in enumerate([2, 1, 4, 0], start=1):
            assert found[base + offset] == {**busy, 'ahead': ahead}


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_scheduled_jobs_ahead_breaks_ties_by_queue_order_and_ranks_missing_starts_last(native_engine):  # noqa: F811
    from modules.jobs.list_query import scheduled_jobs_ahead
    with review_session(native_engine) as db:
        db.execute(text("INSERT INTO jobs(id,item_name,status,printer_id,priority,queue_position,scheduled_start) "
                        "VALUES(931,'No start','scheduled',9,3,1,NULL),"
                        "(932,'Second','scheduled',9,3,3,:start),(933,'First','scheduled',9,3,2,:start)"),
                   {'start': datetime(2030, 1, 1, 10)})
        assert scheduled_jobs_ahead(db, [9], [931, 932, 933]) == {933: 0, 932: 1, 931: 2}


def test_busy_queue_counts_other_pages_on_list_and_detail(bom_client, db):  # noqa: F811
    from modules.jobs.routes import jobs_crud
    bom_client.app.include_router(jobs_crud.router)
    online(db, 9, 'RUNNING')
    for identifier in (960, 961):
        add_job(db, identifier, 'scheduled', printer_id=9, queue_position=identifier)
    url = '/jobs?printer_id=9&status=scheduled&limit=1'
    first, = bom_client.get(url).json()
    second, = bom_client.get(url + '&offset=1').json()
    assert first['id'] == 960 and 'ahead' not in first['waiting_reason']
    assert second['id'] == 961 and second['waiting_reason']['ahead'] == 1
    assert bom_client.get('/jobs/961').json()['waiting_reason'] == second['waiting_reason']


def test_last_dispatch_refusal_stays_until_the_next_attempt(db):
    add_job(db, 940, 'scheduled', printer_id=9)
    refuse(db, 940, 'MATERIAL_MISMATCH')
    from modules.printers.integration_floor import refusal_words
    assert reasons(db)[940] == {'code': 'dispatch_refused', 'detail': refusal_words('MATERIAL_MISMATCH')}
    refuse(db, 940, None, kind='dispatch_uploading', minutes_ago=1)
    assert reasons(db)[940] is None


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('kind', ['dispatch_uploading', 'dispatch_starting', 'dispatch_dispatched', 'dispatch_failed'])
def test_dispatch_attempt_clears_a_refusal_at_the_same_timestamp(db, monkeypatch, reverse, kind):
    monkeypatch.setattr(__name__ + '.utcnow', lambda: datetime(2026, 11, 14, 12, tzinfo=timezone.utc))
    add_job(db, 984, 'pending')
    refuse(db, 984, 'PRINTER_MAINTENANCE_HOLD', minutes_ago=1)
    refuse(db, 984, None, kind=kind, minutes_ago=1)
    run(db, f'PRAGMA reverse_unordered_selects={int(reverse)}')
    assert reasons(db, VIEWER)[984] is None


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('other_printer,shared,actor,detail', [
    (11, False, VIEWER, False),  # hidden organization
    (None, False, VIEWER, False),  # missing printer
    (10, False, VIEWER, True),  # both visible
    (11, True, VIEWER, True),  # other organization, shared
    (10, False, JOBS_ONLY, False),  # visible organization, no printer scope
])
def test_tied_refusals_require_access_to_every_printer(db, reverse, other_printer, shared, actor, detail):
    run(db, "INSERT INTO printers(id,name,api_type,is_active,org_id,shared) "
            "VALUES(11,'Other printer','bambu',1,2,:shared)", shared=shared)
    add_job(db, 985, 'pending')
    # Different codes also check that the selected wording is independent of row order.
    for identifier, printer_id, code in [('a', other_printer, 'MATERIAL_MISMATCH'),
                                         ('z', 9, 'PRINTER_MAINTENANCE_HOLD')]:
        run(db, "INSERT INTO job_timeline_events(id,job_id,printer_id,kind,code,detail,occurred_at) "
                "VALUES(:id,985,:printer,'gate_refused',:code,'{}',:at)",
            id=identifier, printer=printer_id, code=code, at='2026-11-14 12:00:00')
    run(db, f'PRAGMA reverse_unordered_selects={int(reverse)}')
    expected = {'code': 'dispatch_refused'}
    if detail:
        expected['detail'] = 'Printer is on a maintenance hold'
    assert reasons(db, actor)[985] == expected


def test_null_org_refusal_printer_follows_unscoped_resource_visibility(db):
    run(db, "INSERT INTO printers(id,name,api_type,is_active,org_id,shared) "
            "VALUES(11,'Unscoped printer','bambu',1,NULL,0)")
    add_job(db, 986, 'pending')
    refuse(db, 986, 'PRINTER_MAINTENANCE_HOLD', printer_id=11)
    assert reasons(db, VIEWER)[986] == {
        'code': 'dispatch_refused', 'detail': 'Printer is on a maintenance hold'}
    assert reasons(db, JOBS_ONLY)[986] == {'code': 'dispatch_refused'}


def test_a_live_printer_state_outranks_an_old_refusal(db):
    add_job(db, 941, 'scheduled', printer_id=9)
    refuse(db, 941, 'PRINTER_NOT_IDLE_OR_ERROR')
    online(db, 9, 'RUNNING')
    assert reasons(db)[941]['code'] == 'printer_busy'


def test_quiet_hours_until_they_end(db):
    now = utcnow()
    window = {'start': (now - timedelta(hours=1)).strftime('%H:%M'), 'end': (now + timedelta(hours=2)).strftime('%H:%M')}
    run(db, "UPDATE system_config SET value=:value WHERE key='scheduler_blackout'", value=json.dumps(window))
    add_job(db, 950, 'scheduled', printer_id=9, scheduled_start=stamp(now + timedelta(hours=3)))
    add_job(db, 951, 'scheduled', printer_id=10, scheduled_start=stamp(now + timedelta(minutes=5)))  # planned inside: not waiting on them
    found = reasons(db)
    assert found[950]['code'] == 'quiet_hours' and set(found[950]) == {'code', 'until'}
    assert found[950]['until'].strftime('%H:%M') == window['end'] and now < found[950]['until'] <= now + timedelta(hours=2)
    assert found[951] is None
    run(db, "UPDATE system_config SET value=:value WHERE key='scheduler_blackout'", value=json.dumps({'start': '00:00', 'end': '00:00'}))
    assert reasons(db)[950] is None


def test_no_printer_has_the_material_until_one_is_loaded(db):
    add_job(db, 960, 'pending', filament_type='PETG')
    assert reasons(db)[960] == {'code': 'no_printer_can_run_it', 'detail': 'no printer has PETG loaded'}
    run(db, "UPDATE filament_slots SET filament_type='PETG' WHERE printer_id=10")
    assert reasons(db)[960] is None


def test_nozzle_wait_is_visible_only_for_matching_printers_and_clears_on_change(db):
    from modules.jobs.schemas import WaitingReason
    run(db, "INSERT INTO models(id,name,org_id) VALUES(960,'Bracket',1)")
    run(db, "INSERT INTO print_files(filename,model_id,org_id,printer_model,nozzle_diameter) "
            "VALUES('plate.3mf',960,1,'P1S',0.4)")
    run(db, "UPDATE printers SET installed_nozzles=:rows WHERE id=9", rows=json.dumps([{"diameter": 0.6}]))
    run(db, "UPDATE printers SET machine_type='X1C' WHERE id=10")
    run(db, "INSERT INTO system_config(key,value) VALUES('scheduler_material_mode',:value)", value=json.dumps({'mode': 'off'}))
    add_job(db, 960, 'pending', model_id=960)
    add_job(db, 961, 'pending', model_id=960, target_type='specific', target_filter='9')
    wait = reasons(db)
    assert wait[961] is None
    assert wait[960]['code'] == 'no_printer_can_run_it'
    assert wait[960]['detail'] == 'This file was sliced for a 0.4 mm nozzle. Matching printers have 0.6 mm installed.'
    assert WaitingReason(**wait[960]).model_dump()['nozzle'] == {'required': '0.4', 'installed': '0.6'}
    assert reasons(db, JOBS_ONLY)[960] == {'code': 'no_printer_can_run_it'}
    run(db, "UPDATE printers SET machine_type='P1S',installed_nozzles=:rows WHERE id=10",
        rows=json.dumps([{"diameter": 0.8}, {"diameter": 0.6}]))
    assert reasons(db)[960]['nozzle']['installed'] == '0.6, 0.8'
    run(db, "UPDATE printers SET installed_nozzles=:rows WHERE id=9", rows=json.dumps([{"diameter": 0.4}]))
    assert reasons(db)[960] is None


def test_unmatched_file_model_does_not_change_existing_waits(db):
    run(db, "UPDATE printers SET installed_nozzles=:rows", rows=json.dumps([{"diameter": 0.6}]))
    for identifier, size in [(960, 0.4), (961, None)]:
        run(db, "INSERT INTO models(id,name,org_id) VALUES(:id,:name,1)", id=identifier, name=f'Part {identifier}')
        run(db, "INSERT INTO print_files(filename,model_id,org_id,printer_model,nozzle_diameter) "
                "VALUES(:name,:id,1,'X1C',:size)", id=identifier, name=f'{identifier}.3mf', size=size)
        add_job(db, identifier, 'pending', model_id=identifier)
    add_job(db, 962, 'pending', model_id=960, required_tags='["enclosed"]')
    add_job(db, 963, 'pending', model_id=960, filament_type='PETG')
    wait = reasons(db)
    assert wait[960] is wait[961] is None
    assert wait[962] == {'code': 'no_printer_can_run_it', 'detail': 'no printer has the tag "enclosed"'}
    assert wait[963] == {'code': 'no_printer_can_run_it', 'detail': 'no printer has PETG loaded'}


def test_calendar_keeps_other_models_and_drops_only_known_nozzle_misfits(db, monkeypatch):
    from core import printer_reservations
    monkeypatch.setattr(printer_reservations, 'mode', lambda: 'maintenance')
    now = utcnow()
    run(db, "INSERT INTO printer_reservations(printer_id,starts_at,ends_at,note,created_at) "
            "VALUES(9,:start,:end,'',:start)", start=stamp(now - timedelta(hours=1)), end=stamp(now + timedelta(hours=1)))
    run(db, "INSERT INTO models(id,name,org_id) VALUES(960,'Bracket',1)")
    run(db, "INSERT INTO print_files(filename,model_id,org_id,printer_model,nozzle_diameter) "
            "VALUES('plate.3mf',960,1,'P1S',0.4)")
    run(db, "UPDATE printers SET machine_type='X1C',installed_nozzles=:rows WHERE id=10",
        rows=json.dumps([{"diameter": 0.6}]))
    add_job(db, 960, 'pending', model_id=960)
    assert reasons(db)[960] is None
    run(db, "UPDATE printers SET machine_type='P1S' WHERE id=10")
    assert reasons(db)[960]['code'] == 'printer_reserved'


def test_nozzle_wait_describes_only_printers_with_the_filament_loaded(db):
    from modules.jobs.schemas import WaitingReason
    run(db, "INSERT INTO models(id,name,org_id) VALUES(960,'Bracket',1)")
    run(db, "INSERT INTO print_files(filename,model_id,org_id,printer_model,nozzle_diameter) "
            "VALUES('plate.3mf',960,1,'P1S',0.4)")
    run(db, "UPDATE printers SET installed_nozzles=:rows WHERE id=9", rows=json.dumps([{"diameter": 0.4}]))
    run(db, "UPDATE printers SET installed_nozzles=:rows WHERE id=10", rows=json.dumps([{"diameter": 0.6}]))
    run(db, "UPDATE filament_slots SET filament_type='PETG' WHERE printer_id=10")
    add_job(db, 960, 'pending', model_id=960, filament_type='PETG')
    wait = reasons(db)[960]
    assert wait['detail'] == ('This file was sliced for a 0.4 mm nozzle. '
                              'The matching printers that have the filament loaded have 0.6 mm installed.')
    assert WaitingReason(**wait).model_dump()['nozzle'] == {'required': '0.4', 'installed': '0.6', 'scope': 'loaded'}
    assert reasons(db, JOBS_ONLY)[960] == {'code': 'no_printer_can_run_it'}
    run(db, "UPDATE filament_slots SET filament_type='PETG' WHERE printer_id=9")
    assert reasons(db)[960] is None


def test_material_reason_follows_the_schedulers_material_mode(db):
    add_job(db, 961, 'pending', filament_type='PETG')
    run(db, "INSERT INTO system_config(key,value) VALUES('scheduler_material_mode',:value)", value=json.dumps({'mode': 'off'}))
    assert reasons(db)[961] is None


def test_pinned_job_names_the_material_but_never_the_printer(db):
    add_job(db, 962, 'pending', filament_type='PETG', target_type='specific', target_filter='9')
    run(db, "UPDATE filament_slots SET filament_type='PETG' WHERE printer_id=10")  # another printer has it: the pin still blocks
    reason = reasons(db)[962]
    assert reason == {'code': 'no_printer_can_run_it', 'detail': 'printer pinned to this job does not have PETG loaded'}
    assert 'P1S-09' not in json.dumps(reason)
    run(db, "UPDATE filament_slots SET filament_type='PETG' WHERE printer_id=9")
    assert reasons(db)[962] is None


def test_no_printer_has_the_tag_until_one_does(db):
    add_job(db, 963, 'pending', required_tags='["enclosed"]')
    assert reasons(db)[963] == {'code': 'no_printer_can_run_it', 'detail': 'no printer has the tag "enclosed"'}
    run(db, "UPDATE printers SET tags='[\"enclosed\"]' WHERE id=10")
    assert reasons(db)[963] is None


def test_no_active_printer_at_all(db):
    add_job(db, 964, 'pending')
    run(db, 'UPDATE printers SET is_active=0')
    assert reasons(db)[964] == {'code': 'no_printer_can_run_it'}
    run(db, 'UPDATE printers SET is_active=1 WHERE id=10')
    assert reasons(db)[964] is None


def test_an_unusable_pin_is_left_to_pinned_printer_issue(db):
    add_job(db, 965, 'pending', target_type='specific', target_filter='9')
    run(db, 'UPDATE printers SET is_active=0 WHERE id=9')
    assert reasons(db)[965] is None  # the row already says the pinned printer is inactive


# ---- visibility ----

def waiting_responses(client, job_id):
    listed = client.get('/jobs?status=scheduled')
    detail = client.get(f'/jobs/{job_id}')
    assert listed.status_code == detail.status_code == 200
    assert listed.headers['X-Total-Count'] == '1'
    job, = listed.json()
    body = detail.json()
    assert job['id'] == body['id'] == job_id
    return job, body


def expected_with_one_ahead(client, job_id):
    # The count must be the only change anywhere in either response.
    expected = waiting_responses(client, job_id)
    for job in expected:
        reason = job['waiting_reason']
        assert reason['code'] == 'printer_busy' and reason['printer_id'] == 9 and 'ahead' not in reason
        reason['ahead'] = 1
    return expected


def test_shared_printer_counts_another_organizations_job_without_disclosing_it(bom_client, db):  # noqa: F811
    from core.dependencies import get_current_user
    from modules.jobs.routes import jobs_crud
    bom_client.app.include_router(jobs_crud.router)
    bom_client.app.dependency_overrides[get_current_user] = lambda: OTHER_ORG
    online(db, 9, 'RUNNING')
    run(db, 'UPDATE printers SET shared=1 WHERE id=9')
    add_job(db, 971, 'scheduled', printer_id=9, charged_to_org_id=2, submitted_by=5,
            scheduled_start='2030-01-01 12:00:00')
    expected = expected_with_one_ahead(bom_client, 971)
    add_job(db, 970, 'scheduled', printer_id=9, item_name='Private gear', submitted_by=3, charged_to_user_id=3,
            scheduled_start='2030-01-01 09:15:00', scheduled_end='2030-01-01 10:45:00')
    assert waiting_responses(bom_client, 971) == expected

    run(db, 'UPDATE printers SET shared=0 WHERE id=9')
    for job in waiting_responses(bom_client, 971):
        assert job['waiting_reason']['code'] == 'printer_busy'
        assert 'ahead' not in job['waiting_reason']


def test_student_sees_only_the_count_for_a_classmate_ahead(bom_client, db):  # noqa: F811
    from core.dependencies import get_current_user
    from modules.jobs.routes import jobs_crud
    from tests.test_contracts.test_education_classes_edges import another_submission
    bom_client.app.include_router(jobs_crud.router)
    bom_client.app.dependency_overrides[get_current_user] = lambda: {**VIEWER, 'id': 1}
    online(db, 9, 'RUNNING')
    run(db, "UPDATE jobs SET status='scheduled',printer_id=9,scheduled_start='2030-01-01 12:00:00' WHERE id=13")
    run(db, "UPDATE education_submissions SET status='scheduled',approved_printer_id=9 WHERE job_id=13")
    expected = expected_with_one_ahead(bom_client, 13)

    run(db, "INSERT INTO education_cost_center_grants(org_id,cost_center_id,user_id,role,state,granted_by) "
            "VALUES(1,7,4,'student','active',3)")
    another_submission(db, 20)
    run(db, "UPDATE education_upload_operations SET user_id=4 WHERE operation_id='20'")
    run(db, "UPDATE print_files SET created_by=4 WHERE id=20")
    run(db, "UPDATE education_submissions SET submitted_by=4,status='scheduled',approved_printer_id=9 WHERE job_id=20")
    run(db, "UPDATE jobs SET submitted_by=4,charged_to_user_id=4,status='scheduled',printer_id=9,"
            "scheduled_start='2030-01-01 08:30:00',scheduled_end='2030-01-01 09:30:00' WHERE id=20")
    assert bom_client.get('/jobs/13').json() == expected[1]

    # Same-organization jobs can appear in GET /jobs. Restrict the classmate's job to a separate audience.
    run(db, "INSERT INTO controlled_audiences(id,name) VALUES(88,'Restricted')")
    run(db, "INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
            "VALUES(20,'CUI',88,'Secure',7,'test',CURRENT_TIMESTAMP)")
    assert waiting_responses(bom_client, 13) == expected


def test_a_caller_gets_reasons_only_for_jobs_they_may_see(db):
    add_job(db, 970, 'submitted')                       # organization 1
    add_job(db, 971, 'submitted', charged_to_org_id=2)  # organization 2
    assert reasons(db, VIEWER) == {970: {'code': 'awaiting_approval'}}
    assert reasons(db, OTHER_ORG) == {971: {'code': 'awaiting_approval'}}


def test_a_printer_the_caller_may_not_read_is_not_identified(db):
    add_job(db, 972, 'scheduled', printer_id=9)
    online(db, 9, 'RUNNING')
    run(db, "INSERT INTO print_jobs(printer_id,job_name,status,started_at,remaining_minutes) "
            "VALUES(9,'other.gcode','running',:start,45)", start=stamp(utcnow()))
    assert set(reasons(db, VIEWER)[972]) == {'code', 'printer_id', 'until'}
    assert reasons(db, JOBS_ONLY)[972] == {'code': 'printer_busy'}  # no printer id, no end time
    # Another organization's private printer: the job still says it is waiting, the printer stays anonymous.
    run(db, "INSERT INTO printers(id,name,api_type,is_active,org_id,shared,gcode_state,last_seen,slot_count,tags) "
            "VALUES(11,'Their printer','bambu',1,2,0,'RUNNING',:seen,4,'[]')", seen=stamp(utcnow()))
    add_job(db, 975, 'scheduled', printer_id=11)
    assert reasons(db, VIEWER)[975] == {'code': 'printer_busy'}
    run(db, 'UPDATE printers SET shared=1 WHERE id=11')
    assert reasons(db, VIEWER)[975] == {'code': 'printer_busy', 'printer_id': 11}


def test_material_and_tag_detail_is_withheld_without_printer_read(db):
    add_job(db, 973, 'pending', filament_type='PETG')
    add_job(db, 974, 'pending', required_tags='["enclosed"]')
    assert reasons(db, JOBS_ONLY) == {973: {'code': 'no_printer_can_run_it'}, 974: {'code': 'no_printer_can_run_it'}}


@pytest.mark.parametrize('status', ['pending', 'scheduled'])
def test_dispatch_refusal_detail_requires_printer_access(db, status):
    run(db, "INSERT INTO printers(id,name,api_type,is_active,org_id,shared,gcode_state,last_seen) "
            "VALUES(11,'Refused printer','bambu',1,1,0,'IDLE',:seen)", seen=stamp(utcnow()))
    add_job(db, 976, status, printer_id=11)
    refuse(db, 976, 'PRINTER_MAINTENANCE_HOLD', printer_id=11)
    assert reasons(db, VIEWER)[976] == {
        'code': 'dispatch_refused', 'detail': 'Printer is on a maintenance hold'}
    assert reasons(db, JOBS_ONLY)[976] == {'code': 'dispatch_refused'}
    run(db, 'UPDATE printers SET org_id=2 WHERE id=11')
    assert reasons(db, VIEWER)[976] == {'code': 'dispatch_refused'}
    run(db, 'UPDATE printers SET shared=1 WHERE id=11')
    assert reasons(db, VIEWER)[976]['detail'] == 'Printer is on a maintenance hold'


@pytest.mark.parametrize('assigned_printer', [None, 10])
@pytest.mark.parametrize('refusal_printer', [9, 11, None])
def test_refusal_detail_uses_the_attempted_printer_after_reassignment(db, assigned_printer, refusal_printer):
    run(db, "INSERT INTO printers(id,name,api_type,is_active,org_id,shared) "
            "VALUES(11,'Hidden printer','bambu',1,2,0)")
    add_job(db, 982, 'pending', printer_id=assigned_printer)
    refuse(db, 982, 'PRINTER_MAINTENANCE_HOLD', printer_id=refusal_printer)
    expected = {'code': 'dispatch_refused'}
    if refusal_printer == 9:
        expected['detail'] = 'Printer is on a maintenance hold'
    assert reasons(db, VIEWER)[982] == expected
    assert reasons(db, JOBS_ONLY)[982] == {'code': 'dispatch_refused'}
    # A later attempt clears the old refusal even when it uses another printer.
    refuse(db, 982, None, kind='dispatch_uploading', minutes_ago=1, printer_id=10)
    assert reasons(db, VIEWER)[982] is None


@pytest.mark.parametrize('role', ['admin', 'viewer'])
def test_busy_estimate_with_an_unscoped_actor(db, role):
    from modules.printers.models import Printer
    from modules.printers.services import printer_wait_states
    add_job(db, 983, 'printing', printer_id=9, charged_to_org_id=None)
    online(db, 9, 'RUNNING')
    run(db, "INSERT INTO print_jobs(printer_id,scheduled_job_id,job_name,status,started_at,remaining_minutes) "
            "VALUES(9,983,'current.gcode','running',:start,45)", start=stamp(utcnow()))
    now = utcnow()
    actor = {**VIEWER, 'role': role, 'group_id': None}
    printer = db.get(Printer, 9)
    assert printer_wait_states(db, [printer], now, actor)[9] == ('busy', now + timedelta(minutes=45))


def test_busy_estimate_requires_access_to_the_latest_running_job(db):
    add_job(db, 977, 'scheduled', printer_id=9)
    add_job(db, 978, 'printing', printer_id=9, charged_to_org_id=2)
    online(db, 9, 'RUNNING')
    # An older visible print must not provide a fallback estimate for the hidden current print.
    run(db, "INSERT INTO print_jobs(printer_id,job_name,status,started_at,remaining_minutes) "
            "VALUES(9,'older.gcode','running',:start,10)", start=stamp(utcnow() - timedelta(hours=1)))
    run(db, "INSERT INTO print_jobs(printer_id,scheduled_job_id,job_name,status,started_at,remaining_minutes) "
            "VALUES(9,978,'current.gcode','running',:start,45)", start=stamp(utcnow()))
    assert 978 not in reasons(db, VIEWER)
    assert reasons(db, VIEWER)[977] == {'code': 'printer_busy', 'printer_id': 9}
    run(db, 'UPDATE jobs SET charged_to_org_id=1 WHERE id=978')
    assert abs((reasons(db, VIEWER)[977]['until'] - (utcnow() + timedelta(minutes=45))).total_seconds()) < 60


# ---- cost and wire shape ----

@pytest.mark.parametrize('backlog_size', [1, 1000])
def test_detail_material_query_only_loads_the_requested_pending_job(db, monkeypatch, backlog_size):
    from modules.jobs.routes.jobs_crud import get_job
    from modules.jobs import scheduler_materials
    add_job(db, 979, 'pending', filament_type='PETG')
    db.execute(text("INSERT INTO jobs(id,item_name,status,charged_to_org_id,hold,filament_type) "
                    "VALUES(:id,'Backlog','pending',:org,0,'PLA')"),
               [{'id': 2000 + i, 'org': 1 if i % 2 else 2} for i in range(backlog_size)])
    db.commit()
    parsed, queried = [], []
    original = scheduler_materials.needed_materials

    def counted(*args):
        parsed.append(args)
        return original(*args)

    def capture(_conn, _cursor, statement, parameters, _context, _many):
        if '/* scheduler material plan */' in statement:
            queried.append((statement, parameters))

    monkeypatch.setattr(scheduler_materials, 'needed_materials', counted)
    event.listen(db.get_bind(), 'before_cursor_execute', capture)
    try:
        job = get_job(979, current_user=VIEWER, _agent_scope={}, db=db)
    finally:
        event.remove(db.get_bind(), 'before_cursor_execute', capture)
    assert job['waiting_reason']['code'] == 'no_printer_can_run_it'
    assert job['waiting_reason']['detail'] == 'no printer has PETG loaded'
    assert len(parsed) == 1
    assert len(queried) == 1
    statement, parameters = queried[0]
    # Constrain rows in SQL, not after fetching and parsing the whole backlog.
    assert 'j.id IN' in statement and tuple(parameters) == (979,)


def test_reasons_cost_a_fixed_number_of_queries_however_many_jobs(db, monkeypatch):
    """Counted around the waiting-reason step alone (the name lookup before it is not under test)."""
    from modules.jobs import waiting_reason
    engine, original, counts = db.get_bind(), waiting_reason.add_waiting_reasons, []

    def counted(*args, **kwargs):
        statements = []
        listener = lambda *a, **k: statements.append(1)  # noqa: E731
        event.listen(engine, 'before_cursor_execute', listener)
        try:
            return original(*args, **kwargs)
        finally:
            event.remove(engine, 'before_cursor_execute', listener)
            counts.append(len(statements))

    monkeypatch.setattr(waiting_reason, 'add_waiting_reasons', counted)

    def seed(start, busy_printer):  # one job per kind of read: material, busy printer, refusal, quiet hours, tag
        add_job(db, start, 'pending', filament_type='PETG')
        add_job(db, start + 1, 'scheduled', printer_id=busy_printer, scheduled_start=stamp(utcnow() + timedelta(hours=1)))
        add_job(db, start + 2, 'scheduled', printer_id=10, scheduled_start=stamp(utcnow() + timedelta(hours=1)))
        add_job(db, start + 3, 'scheduled', printer_id=10, scheduled_start=stamp(utcnow() + timedelta(hours=1)))
        add_job(db, start + 4, 'pending', required_tags='["enclosed"]')
        refuse(db, start + 2, 'MATERIAL_MISMATCH', printer_id=10)

    def measure():
        found = reasons(db)
        assert {found[i]['code'] for i in found if i % 10 != 3} == {'no_printer_can_run_it', 'printer_busy', 'dispatch_refused'}
        return counts[-1]

    online(db, 9, 'RUNNING')
    seed(1000, 9)
    small = measure()
    run(db, "INSERT INTO printers(id,name,api_type,is_active,org_id,shared,gcode_state,last_seen,slot_count,tags) "
            "VALUES(11,'Another printer','bambu',1,1,0,'PAUSE',:seen,4,'[]')", seen=stamp(utcnow()))
    run(db, "INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(11,1,'PLA')")
    for index in range(1, 12):
        seed(1000 + index * 10, 11)
    assert len(reasons(db)) == 60
    assert measure() == small
    # Refusals, running prints, queue ranking, quiet hours, material mode, loaded slots, needed materials.
    assert small == 7


def test_wire_shape_on_list_and_detail(bom_client, db):  # noqa: F811
    from modules.jobs.routes import jobs_crud
    bom_client.app.include_router(jobs_crud.router)
    add_job(db, 980, 'scheduled', printer_id=9)
    add_job(db, 981, 'printing', printer_id=10)
    online(db, 9, 'RUNNING')
    run(db, "INSERT INTO print_jobs(printer_id,job_name,status,started_at,remaining_minutes) "
            "VALUES(9,'other.gcode','running',:start,45)", start=stamp(utcnow()))
    listed = {job['id']: job['waiting_reason'] for job in bom_client.get('/jobs').json()}
    assert listed[981] is None
    assert listed[980]['code'] == 'printer_busy' and listed[980]['printer_id'] == 9 and listed[980]['detail'] is None
    assert datetime.fromisoformat(listed[980]['until'].replace('Z', '+00:00')).tzinfo is not None  # an instant, not a bare local time
    assert bom_client.get('/jobs/980').json()['waiting_reason']['code'] == 'printer_busy'


def test_quiet_hours_end_follows_the_saved_time_zone(review_db):  # noqa: F811
    """Merged with the quiet-hours time zone work: the end is on the window's own clock."""
    from datetime import datetime
    from core.scheduler_settings import set_blackout
    from modules.jobs.waiting_reason import quiet_hours_end
    set_blackout(review_db, "22:30", "05:30", "America/New_York")
    review_db.commit()
    # 03:00 UTC on Jan 16 is 22:00 the evening before in New York: not yet quiet hours.
    assert quiet_hours_end(review_db, datetime(2026, 1, 16, 3, 0)) is None
    # 04:00 UTC is 23:00 in New York: quiet until 05:30 local = 10:30 UTC.
    assert quiet_hours_end(review_db, datetime(2026, 1, 16, 4, 0)) == datetime(2026, 1, 16, 10, 30)
    # July: 05:30 local is 09:30 UTC (daylight time).
    assert quiet_hours_end(review_db, datetime(2026, 7, 16, 4, 0)) == datetime(2026, 7, 16, 9, 30)


def test_job_on_claimed_printer_points_only_authorized_admin_to_recovery(db):
    from core.dispatch_claims import acquire
    from modules.jobs.routes.jobs_crud import get_job
    add_job(db, 991, 'scheduled', printer_id=9)
    add_job(db, 992, 'pending', printer_id=9, hold=True)
    assert acquire(db.get_bind(), 9, 991, 'a'*64, 'b'*64, 'c'*64, 1).status == 'acquired'
    admin = {**OPERATOR, 'role':'admin'}
    def hint(actor):
        return get_job(992, current_user=actor, _agent_scope={}, db=db).get('printer_has_dispatch_claim')
    assert hint(admin)
    assert not hint(OPERATOR)
    assert not hint({**admin, '_token_scopes':['agent:write','write:printers']})
    run(db, 'UPDATE printer_dispatch_claims SET owner_org_id=2 WHERE printer_id=9')
    assert not hint(admin)
    run(db, 'DELETE FROM printer_dispatch_claims WHERE printer_id=9')
    assert not hint(admin)


@pytest.mark.parametrize('failure', ['education', 'permission', 'orphan', 'database', 'policy_database'])
def test_failed_recovery_hint_preserves_job_list_and_detail(db, bom_client, monkeypatch, failure):
    from fastapi import HTTPException
    from core.dependencies import get_current_user
    from core.dispatch_claims import acquire
    from modules.jobs.routes import jobs_crud
    bom_client.app.include_router(jobs_crud.router)
    bom_client.app.dependency_overrides[get_current_user] = lambda: {**OPERATOR, 'role': 'admin'}
    for printer in (9, 10):
        job = 990 + printer
        add_job(db, job, 'scheduled', printer_id=printer)
        assert acquire(db.get_bind(), printer, job, str(printer-9)*64, 'b'*64, 'c'*64, 1).status == 'acquired'
    if failure == 'orphan':
        run(db, 'UPDATE printer_dispatch_claims SET job_id=77777 WHERE printer_id=9')
    elif failure == 'policy_database':
        from core import rbac_policy
        original = rbac_policy.action_roles
        def policy(session, action):
            if action == 'printers.dispatch_recovery':
                session.execute(text('SELECT * FROM missing_hint_relation'))
            return original(session, action)
        monkeypatch.setattr(rbac_policy, 'action_roles', policy)
    else:
        from core import dispatch_recovery
        original = dispatch_recovery.education_authority
        def authority(session, evidence, actor, lock=False):
            if evidence['printer']['id'] == 9:
                if failure == 'database':
                    session.execute(text('SELECT * FROM missing_hint_relation'))
                raise HTTPException(409 if failure == 'education' else 403)
            return original(session, evidence, actor, lock)
        monkeypatch.setattr(dispatch_recovery, 'education_authority', authority)
    response = bom_client.get('/jobs')
    assert response.status_code == 200
    jobs = {job['id']: job for job in response.json()}
    assert not jobs[999].get('printer_has_dispatch_claim')
    assert bool(jobs[1000].get('printer_has_dispatch_claim')) == (failure != 'policy_database')
    response = bom_client.get('/jobs/999')
    assert response.status_code == 200 and not response.json().get('printer_has_dispatch_claim')


def add_print_claim(db, printer, job, state='accepted', held=False):
    from core.dispatch_claims import acquire
    add_job(db, job, 'scheduled', printer_id=printer, hold=held, is_locked=False)
    claim = acquire(db.get_bind(), printer, job, str(printer - 9)*64, 'b'*64, 'c'*64, 1)
    assert claim.status == 'acquired'
    run(db, 'UPDATE printer_dispatch_claims SET state=:state WHERE token=:token', state=state, token=claim.token)
    run(db, "UPDATE jobs SET status='printing' WHERE id=:job", job=job)
    return claim.token


def add_observed_print(db, *, state='accepted', held=False, receipt=True, observed=901,
                       status='running', ended=False, print_job=991, print_printer=9, receipt_token=None):
    from core.dispatch_receipt_schema import DispatchAttemptReceipt
    token = add_print_claim(db, 9, 991, state, held)
    if held is None:
        run(db, 'UPDATE jobs SET hold=NULL WHERE id=991')
    if receipt:
        db.add(DispatchAttemptReceipt(claim_token=receipt_token or token, printer_id=9, job_id=991,
                                     configuration_key='b'*64, prepared_power_key='d'*64,
                                     observed_filename_key='e'*64, observed_print_job_id=observed))
    run(db, "INSERT INTO print_jobs(id,printer_id,scheduled_job_id,job_name,status,started_at,ended_at) "
            "VALUES(901,:printer,:job,'gear.gcode',:status,:start,:end)",
        printer=print_printer, job=print_job, status=status, start=stamp(utcnow() - timedelta(minutes=5)),
        end=stamp(utcnow()) if ended else None)


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize('changes,expected', [
    pytest.param({}, False, id='running'),
    pytest.param({'status': 'completed'}, True, id='completed'),
    pytest.param({'status': 'FAILED'}, True, id='failed'),
    pytest.param({'status': 'cancelled'}, True, id='cancelled'),
    pytest.param({'ended': True}, True, id='ended'),
    pytest.param({'receipt': False}, True, id='no-receipt'),
    pytest.param({'observed': None}, True, id='unbound'),
    pytest.param({'observed': 902}, True, id='missing-print'),
    pytest.param({'print_job': 13}, True, id='other-job'),
    pytest.param({'print_printer': 10}, True, id='other-printer'),
    pytest.param({'held': True}, True, id='held'),
    # jobs.hold is nullable: an unset hold is not a hold.
    pytest.param({'held': None}, False, id='hold-unset'),
    # A receipt from another attempt (another token) says nothing about this claim.
    pytest.param({'receipt_token': 'f'*32}, True, id='other-attempt-receipt'),
    pytest.param({'state': 'uncertain'}, True, id='uncertain'),
    pytest.param({'state': 'adapter_entered'}, True, id='adapter-entered'),
])
def test_recovery_hint_for_observed_print(native_engine, changes, expected):  # noqa: F811
    from modules.jobs.routes.jobs_crud import get_job
    with review_session(native_engine) as db:
        add_observed_print(db, **changes)
        detail = get_job(991, current_user={**OPERATOR, 'role': 'admin'}, _agent_scope={}, db=db)
        assert detail.get('printer_has_dispatch_claim', False) is expected


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_recovery_hint_list_only_captures_unresolved_printer(native_engine, monkeypatch):  # noqa: F811
    from core import dispatch_recovery
    from modules.jobs.routes.jobs_crud import list_jobs
    captured = []
    original = dispatch_recovery.capture

    def capture(db, printer_id, *args, **kwargs):
        captured.append(printer_id)
        return original(db, printer_id, *args, **kwargs)

    monkeypatch.setattr(dispatch_recovery, 'capture', capture)
    with review_session(native_engine) as db:
        add_observed_print(db)
        add_print_claim(db, 10, 992)

        def hints(actor):
            rows = list_jobs(status=None, limit=500, response=Response(), current_user=actor, _agent_scope={}, db=db)
            return {row.id: row.printer_has_dispatch_claim for row in rows if row.id >= 900}

        assert hints({**OPERATOR, 'role': 'admin'}) == {991: False, 992: True}
        assert hints(OPERATOR) == {991: False, 992: False}
        assert captured == [10]


@pytest.mark.parametrize('empty_ams', [False, True])
def test_waiting_reason_counts_externally_fed_material_as_loaded(db, empty_ams):
    """An externally fed rack position (empty AMS tray, printer reading present) is loaded with
    what the printer reads there: the job is not left waiting for that material, and the advisory
    is silent. Another material, or no reading, still leaves the job waiting with the plain reason."""
    if empty_ams:
        run(db, "UPDATE filament_slots SET filament_type='empty' WHERE printer_id=9")
    add_job(db, 962, 'pending', filament_type='PETG', target_type='specific', target_filter='9')
    run(db, "UPDATE printers SET model='H3C' WHERE id=9")
    from modules.jobs.routes.jobs_crud import check_filament_compatibility

    def feed(material):
        sources = {'ams': {'type': ''}}
        if material:
            sources['vir_slot'] = {'type': material, 'observed_at': utcnow().isoformat()}
        run(db, "DELETE FROM filament_slots WHERE printer_id=9 AND slot_number=3")
        run(db, "INSERT INTO filament_slots(printer_id,slot_number,filament_type,tray_observation) "
                "VALUES(9,3,'empty',:state)", state=json.dumps({'rack_filament_sources': sources}))

    waiting = {'code': 'no_printer_can_run_it', 'detail': 'printer pinned to this job does not have PETG loaded'}
    feed('PETG')
    assert reasons(db)[962] is None
    assert check_filament_compatibility(9, 'PETG', current_user=OPERATOR, db=db)['filament_warnings'] == []
    feed('ABS')
    advisory, = check_filament_compatibility(9, 'PETG', current_user=OPERATOR, db=db)['filament_warnings']
    assert advisory.startswith('Job requires PETG but printer has ') and 'ABS' in advisory
    assert reasons(db)[962] == waiting
    feed(None)
    advisory, = check_filament_compatibility(9, 'PETG', current_user=OPERATOR, db=db)['filament_warnings']
    assert 'ABS' not in advisory and advisory.startswith('Job requires PETG but printer has ')
    if not empty_ams:
        assert reasons(db)[962] == waiting
    # A reading whose label is not recognised names no material: the position counts as empty,
    # so a printer with a known AMS load keeps the job's waiting reason.
    feed('PETG-unlisted')
    advisory, = check_filament_compatibility(9, 'PETG', current_user=OPERATOR, db=db)['filament_warnings']
    assert advisory.startswith('Job requires PETG but printer has ') and 'UNKNOWN' not in advisory.upper()
    if not empty_ams:
        assert reasons(db)[962] == waiting
    # An unidentified rack never counts a reading as loaded.
    feed('PETG')
    run(db, "UPDATE printers SET model=NULL WHERE id=9")
    assert check_filament_compatibility(9, 'PETG', current_user=OPERATOR, db=db)['filament_warnings'] != []

