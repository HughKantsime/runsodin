"""Circuit capacity is shared even when a printer is not a planner candidate."""
from datetime import timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from core import auto_start_gap as gap, dispatch_claims
from core.dispatch_identity import build_identity
from core.models import AuditLog
from core.printer_reservations import utc
from modules.jobs import auto_plan, not_before, power_circuits
from modules.jobs.models import Job
from modules.jobs.occupancy import booking_conflict
from modules.jobs.scheduler import PrinterState, Scheduler, SchedulerConfig
from modules.jobs.scheduler_job_order import set_job_order
from modules.jobs.waiting_reason import add_waiting_reasons
from modules.printers import dispatch
from modules.printers.dispatch_admission import _check_attempt
from modules.printers.dispatch_loading import _load_job
from tests.test_contracts.test_attended_finish import HOURS
from tests.test_contracts.test_auto_start_gap import START, clock, configure, dispatch_case, farm as stagger_farm, window
from tests.test_contracts.test_license_lock_b2a_admission import _count_queries
from tests.test_contracts.test_observed_print_name_match import both, native_engine, pg_engine, review_db
from tests.test_contracts.test_printer_availability import ADMIN, HOUR, NOW, client, farm, queue

URL = "/power-circuits"
NOTICE = "Waiting for power: the circuit East is at its limit."


@pytest.fixture(autouse=True)
def restore_gate_open(monkeypatch):
    # The dispatch fixtures open their own engines; on PostgreSQL that asks for restore state under /data.
    from core import database_config
    monkeypatch.setattr(database_config, "assert_postgres_restore_ready", lambda *a, **k: None)


def body(limit=600, ids=(201, 204), name="East"):
    return dict(name=name, limit_watts=limit, printers=[dict(printer_id=p, print_watts=400) for p in ids])


def create(db, **kw):
    response = client(db, ADMIN).post(URL, json=body(**kw))
    assert response.status_code == 200, response.text
    return response.json()["id"]


def outside(db, minutes=None, printer=204):
    db.execute(text("INSERT INTO print_jobs(printer_id,status,started_at,remaining_minutes) "
                    "VALUES(:pid,'running',:start,:minutes)"),
               dict(pid=printer, start=utc(NOW-HOUR), minutes=minutes))
    db.commit()


@both
@pytest.mark.parametrize("status,offset", [("printing", 1), ("paused", 1), ("scheduled", 1),
                                             ("overdue", None), ("unknown", None), ("remaining", 0.5)])
def test_inactive_draw(farm, status, offset):
    db = farm
    create(db)
    if status in ("unknown", "remaining"):
        outside(db, 30 if offset else None)
    else:
        start = utc(NOW - 3*HOUR if status == "overdue" else NOW)
        db.execute(text("UPDATE jobs SET status=:status, printer_id=204, duration_hours=1, actual_start=:start,"
                        "scheduled_start=:start,scheduled_end=:end WHERE id=203"),
                   dict(status="printing" if status == "overdue" else status, start=start, end=start+HOUR))
        db.commit()
    result = Scheduler().run(db, NOW)
    if offset:
        assert [a.start_time for a in result.assignments] == [NOW+offset*HOUR]
    else:
        assert not result.assignments
        assert result.waiting_reasons[202] == NOTICE
        assert result.skip_details[202] == {"reason": "circuit_limit", "name": "East"}


def pair(db):
    db.execute(text("UPDATE printers SET is_active=TRUE,api_type='moonraker',shared=FALSE WHERE id=204"))
    db.execute(text("UPDATE jobs SET printer_id=204, target_type='specific', target_filter='204', "
                    "colors_required=NULL, duration_hours=1, hold=FALSE WHERE id=203"))
    db.commit()


@both
@pytest.mark.parametrize("limit,mode", [(600, "queue"), (600, "attended_finish"), (1000, "queue")])
def test_same_run(farm, limit, mode):
    db = farm
    pair(db)
    create(db, limit=limit)
    set_job_order(db, mode)
    db.commit()
    result = Scheduler(SchedulerConfig(attended_hours=HOURS)).run(db, NOW)
    assert sorted(a.start_time for a in result.assignments) == [NOW, NOW + (HOUR if limit == 600 else 0*HOUR)]


@both
def test_three_printers_can_share_the_exact_limit(farm):
    db = farm
    create(db, limit=800, ids=(201, 204, 9))
    outside(db, 30)
    outside(db, 60, printer=9)
    job = db.get(Job, 202)
    assert booking_conflict(db, job, 201, NOW, NOW+HOUR).until == utc(NOW+HOUR/2)
    assert Scheduler().run(db, NOW).assignments[0].start_time == NOW+HOUR/2


@both
def test_middle_slot_off_circuit(farm):
    db = farm
    pair(db)
    create(db)
    db.execute(text("INSERT INTO printers(id,name,api_type,is_active) VALUES(205,'Free','moonraker',TRUE)"))
    db.execute(text("UPDATE jobs SET status='printing',actual_start=:start,scheduled_start=:start,"
                    "scheduled_end=:end,duration_hours=3 WHERE id=203"), dict(start=utc(NOW), end=utc(NOW+3*HOUR)))
    db.execute(text("UPDATE jobs SET target_filter=NULL,printer_id=NULL,not_before=:middle WHERE id=202"),
               dict(middle=utc(NOW+HOUR)))
    db.commit()
    fit, = Scheduler().run(db, NOW).assignments
    assert (fit.printer_id, fit.start_time) == (205, NOW+HOUR)


@both
def test_interval_and_manual_warning(farm, queue):
    from modules.jobs.routes.jobs_lifecycle import move_job, MoveJobRequest
    from tests.test_contracts.test_completion_summary import advice
    db = farm
    create(db)
    db.execute(text("UPDATE jobs SET status='scheduled',printer_id=204,scheduled_start=:a,scheduled_end=:b "
                    "WHERE id=203"), dict(a=utc(NOW+HOUR/2), b=utc(NOW+HOUR)))
    db.commit()
    job = db.get(Job, 202)
    assert booking_conflict(db, job, 201, NOW, NOW+HOUR/2) is None
    assert booking_conflict(db, job, 201, NOW, NOW+HOUR).until == utc(NOW+HOUR)
    outside(db)
    suggestion = advice(db, queue, at=NOW)
    assert suggestion["availability_notice"] is None and suggestion["power_notice"] == {"circuit": "East"}
    result = move_job(202, MoveJobRequest(printer_id=201, scheduled_start=NOW), ADMIN, db)
    assert result["success"] and result["availability_notice"] is None
    assert result["power_notice"] == {"circuit": "East"}


@both
def test_later_start_released_despite_earlier_job_edit_and_fingerprint(farm):
    db = farm
    pair(db)
    cid = create(db, limit=1000)
    assert Scheduler().run(db, NOW).scheduled_count == 2
    db.execute(text("UPDATE jobs SET scheduled_start=:a,scheduled_end=:b WHERE id=203"),
               dict(a=utc(NOW+HOUR/2), b=utc(NOW+1.5*HOUR)))
    db.execute(text("UPDATE jobs SET notes='Edited',updated_at=:latest WHERE id=202"), {"latest": utc(NOW+HOUR)})
    db.commit()
    before = auto_plan.fingerprint(db, NOW)
    assert before
    db.execute(text("UPDATE power_circuit_printers SET print_watts=450 WHERE printer_id=201"))
    assert auto_plan.fingerprint(db, NOW) != before
    before = auto_plan.fingerprint(db, NOW)
    db.execute(text("UPDATE power_circuits SET limit_watts=600 WHERE id=:id"), {"id": cid})
    db.commit()
    assert auto_plan.fingerprint(db, NOW) != before
    assert [(a.job_id, a.start_time) for a in Scheduler().run(db, NOW).assignments] == [(203, NOW+HOUR)]
    assert utc(db.get(Job, 202).scheduled_start) == utc(NOW)


@both
def test_tied_waiting_only_and_license(farm, tier_license):
    db = farm
    create(db)
    outside(db)
    job = db.get(Job, 202)
    assert add_waiting_reasons(db, [job], ADMIN, NOW)[0].waiting_reason["circuit_name"] == "East"
    job.printer_id = job.target_filter = None
    db.commit()
    assert add_waiting_reasons(db, [job], ADMIN, NOW)[0].waiting_reason is None
    tier_license(None)
    assert client(db, ADMIN).post(URL, json=body()).status_code == 403
    assert Scheduler().run(db, NOW).assignments[0].start_time == NOW


@both
@pytest.mark.parametrize("automatic,limit,allowed", [(True, 600, False), (True, 1000, True), (False, 600, True)])
def test_admission(farm, automatic, limit, allowed, monkeypatch):
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    db = farm
    create(db, limit=limit)
    db.execute(text("UPDATE printers SET api_host='printer.example.test' WHERE id=201"))
    db.commit()
    assert Scheduler().run(db, NOW).scheduled_count == 1
    outside(db)
    assert admit(db, 201, 202, automatic=automatic) is allowed
    assert db.get(Job, 202).status.value == "scheduled"


@both
def test_api(farm, tier_license):
    db = farm
    for tier in ("pro", "education", "enterprise"):
        assert "power_circuits" in tier_license(tier).effective_features()
    db.execute(text("UPDATE printers SET org_id=2,shared=FALSE WHERE id=204"))
    db.commit()
    actor = dict(ADMIN, group_id=1)
    api = client(db, actor)
    assert api.post(URL, json=body()).status_code == 403
    actor.update(group_id=None, _token_scopes=["read:jobs"])
    assert api.get(URL).status_code == 403
    actor.update(_token_scopes=["read:printers"])
    assert api.get(URL).status_code == 200
    assert api.post(URL, json=body()).status_code == 403
    del actor["_token_scopes"]
    cid = create(db, ids=(9, 204))
    item = URL + "/" + str(cid)
    for data, fragment in [(body(name="eAST"), "name"), (body(name="West"), "already on circuit East"),
                           (body(limit=300, name="West", ids=[201]), "alone draws"),
                           (body(ids=[9999], name="West"), "printer"), (body(limit=99), "100"),
                           (body(name=" "), "name"), (body(name="West") | {"printers": [dict(printer_id=9, print_watts=9)]}, "10")]:
        response = api.post(URL, json=data)
        assert response.status_code == 422 and fragment in response.json()["detail"]["message"]
    outside(db)
    actor.update(role="viewer", group_id=1)
    view, = api.get(URL).json()
    assert view["load_now_watts"] == 400 and [p["printer_id"] for p in view["printers"]] == [9]
    assert api.delete(item).status_code == 403
    actor.update(ADMIN)
    assert api.put(item, json=body(ids=(201,))).status_code == 200
    assert [p["printer_id"] for p in api.get(URL).json()[0]["printers"]] == [201]
    assert api.delete(item).status_code == 200 and api.get(URL).json() == []
    assert not db.scalar(text("SELECT count(*) FROM power_circuit_printers"))
    rows = db.query(AuditLog).filter(AuditLog.action.like("power_circuit.%")).order_by(AuditLog.id).all()
    assert [r.action for r in rows] == ["power_circuit." + action for action in ("created", "updated", "deleted")]
    assert rows[-1].details == dict(id=cid, **body(ids=(201,)))
    db.execute(text("INSERT INTO printers(id,name) VALUES(999,'Temp')"))
    db.commit()
    create(db, ids=(999,))
    db.execute(text("DELETE FROM printers WHERE id=999"))
    assert not db.scalar(text("SELECT count(*) FROM power_circuit_printers"))


@both
def test_same_start_releases_higher_id_without_changing_updated_at(farm):
    db = farm
    pair(db)
    create(db, limit=1000)
    db.execute(text("UPDATE jobs SET priority=1 WHERE id=203"))
    db.commit()
    stamp = db.get(Job, 202).updated_at
    first = Scheduler().run(db, NOW)
    assert [a.job_id for a in first.assignments] == [203, 202]
    db.execute(text("UPDATE power_circuits SET limit_watts=600"))
    db.commit()
    assert db.get(Job, 202).updated_at == stamp
    assert [a.job_id for a in Scheduler().run(db, NOW).assignments] == [203]


@both
def test_late_start_real_times_and_release_leave_running_job_alone(farm):
    from modules.jobs import real_print_times
    from tests.test_contracts.test_real_print_times import history
    db = farm
    create(db)
    history(db, [1.5]*8, pid=204)
    real_print_times.set_enabled(db, True)
    db.execute(text("UPDATE jobs SET printer_id=204, status='printing', actual_start=:at, "
                    "scheduled_start=:early, scheduled_end=:at, duration_hours=1 WHERE id=203"),
               dict(at=utc(NOW), early=utc(NOW-HOUR)))
    db.execute(text("UPDATE jobs SET status='scheduled', scheduled_start=:at, scheduled_end=:end WHERE id=202"),
               dict(at=utc(NOW), end=utc(NOW+HOUR)))
    db.commit()
    assert [(a.job_id, a.start_time) for a in Scheduler().run(db, NOW).assignments] == [(202, NOW+1.5*HOUR)]
    assert db.get(Job, 203).status.value == "printing"


@both
def test_setup_is_not_load_and_overlaps_count_once(farm):
    db = farm
    create(db)
    outside(db, 15)
    db.execute(text("UPDATE jobs SET colors_required='black' WHERE id=202"))
    db.execute(text("UPDATE jobs SET printer_id=204, status='scheduled', scheduled_start=:at, "
                    "scheduled_end=:end WHERE id=203"), dict(at=utc(NOW), end=utc(NOW+HOUR/4)))
    db.commit()
    assert client(db, ADMIN).get(URL).json()[0]["load_now_watts"] == 400
    assert Scheduler().run(db, NOW).assignments[0].start_time == NOW+HOUR/4


@both
def test_write_rechecks_after_another_writer_commits(farm, monkeypatch):
    db = farm
    create(db, limit=1000)
    outside(db)
    planner = Scheduler()
    search = planner._find_best_fit

    def lower_limit(**kwargs):
        fit = search(**kwargs)
        assert fit["start_time"] == NOW
        with db.get_bind().begin() as other:
            other.execute(text("UPDATE power_circuits SET limit_watts=600"))
        return fit

    monkeypatch.setattr(planner, "_find_best_fit", lower_limit)
    assert not planner.run(db, NOW).assignments
    assert db.get(Job, 202).status.value == "pending"


@both
def test_alert_names_circuit_and_retry_is_deferred(farm, monkeypatch):
    from modules.notifications import alert_dispatcher
    from modules.notifications.models import Alert
    from modules.printers.dispatch_loading import _get_next_scheduled_job
    db = farm
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: True)
    create(db)
    outside(db)
    db.execute(text("UPDATE jobs SET charged_to_user_id=3 WHERE id=202"))
    db.commit()
    Scheduler().run(db, NOW)
    alert = db.query(Alert).filter_by(job_id=202).one()
    assert alert.message == NOTICE and alert.metadata_json["name"] == "East"
    db.execute(text("UPDATE jobs SET status='scheduled', scheduled_start=:start, scheduled_end=:end WHERE id=202"),
               dict(start=utc(NOW), end=utc(NOW+HOUR)))
    db.commit()
    with db.get_bind().connect() as conn:
        assert _get_next_scheduled_job(201, now=NOW, connection=conn) is None
        assert _get_next_scheduled_job(201, now=NOW, connection=conn, deferred=True)["id"] == 202


def admit(db, pid, jid, *, automatic=True):
    engine = db.get_bind()
    with engine.connect() as conn:
        job = _load_job(jid, connection=conn)
        creds = dispatch._get_printer_info(pid, connection=conn)
    key = b"x"*32
    identity = build_identity(creds, key)
    claim = dispatch_claims.acquire(engine, pid, jid, identity.target_key, identity.configuration_key, "a"*64)
    assert claim.status == "acquired"
    marker = dispatch._automatic.set("idle" if automatic else None)
    try:
        result = _check_attempt(engine, token=claim.token, job=job, creds=creds, key=key,
            payload_sha256="a"*64, transport_filename=f"odin-dispatch-{claim.token}.gcode",
            power_accepted=True, already_admitted=False)
    finally:
        dispatch._automatic.reset(marker)
    if not result.admitted:
        assert result.reason == NOTICE
        assert dispatch_claims.release_preparing(engine, claim.token)
    return result.admitted


@both
@pytest.mark.parametrize("overdue", [False, True])
def test_automatic_starts_count_claims_but_not_other_bookings(farm, overdue, monkeypatch):
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    from modules.printers.dispatch_loading import _get_next_scheduled_job
    db = farm
    pair(db)
    create(db)
    for pid in (201, 204):
        db.execute(text("UPDATE printers SET api_host=:host WHERE id=:pid"),
                   dict(host=str(pid)+".example.test", pid=pid))
    start = utc(NOW - 2*HOUR if overdue else NOW)
    db.execute(text("UPDATE jobs SET status='scheduled',scheduled_start=:a,scheduled_end=:b WHERE id IN (202,203)"),
               dict(a=start, b=start+HOUR))
    db.commit()
    with db.get_bind().connect() as conn:
        assert _get_next_scheduled_job(201, now=NOW, connection=conn)["id"] == 202
    assert admit(db, 201, 202)
    # The actual sender must reject the second claim before device preparation.
    from modules.printers import dispatch_background
    monkeypatch.setattr(dispatch_background, "claimed", lambda *args: pytest.fail("unexpected second claim"))
    marker = dispatch._automatic.set("idle")
    try:
        assert dispatch.dispatch_job(204, 203) == (False, NOTICE)
    finally:
        dispatch._automatic.reset(marker)
    # The final gate independently protects an already-prepared attempt.
    assert not admit(db, 204, 203)
    with db.get_bind().connect() as conn:
        assert _get_next_scheduled_job(204, now=NOW, connection=conn) is None
    assert client(db, ADMIN).get(URL).json()[0]["load_now_watts"] == 400
    db.execute(text("UPDATE jobs SET status='printing' WHERE id=202"))
    db.execute(text("DELETE FROM printer_dispatch_claims"))
    db.commit()
    assert not admit(db, 204, 203)
    db.execute(text("UPDATE jobs SET status='completed' WHERE id=202"))
    db.commit()
    assert admit(db, 204, 203)


@both
@pytest.mark.parametrize("stage", ["first_look", "claim", "admission"])
def test_power_wait_and_staggered_retry(stagger_farm, clock, monkeypatch, tier_license, caplog, stage):
    from modules.printers import dispatch_background, quiet_dispatch

    engine, _, power, starts = stagger_farm
    tier_license("pro")
    configure(engine, 120)
    with Session(engine) as db:
        create(db, ids=(59, 60))

    # Fill the circuit after selection, after the clock commits, or after the claim.
    target, name = {
        "first_look": (dispatch, "_scheduled_candidates"),
        "claim": (gap, "record_start"),
        "admission": (dispatch_background, "claimed"),
    }[stage]
    record = Mock(wraps=gap.record_start)
    with monkeypatch.context() as scoped:
        scoped.setattr(gap, "record_start", record)
        original = getattr(target, name)

        def fill(*args, **kwargs):
            result = original(*args, **kwargs)
            with engine.begin() as conn:
                conn.execute(text("UPDATE jobs SET status='printing' WHERE id=53"))
            return result

        scoped.setattr(target, name, fill)
        quiet_dispatch.dispatch_after_idle(60)

    assert not starts
    assert power == ([60] if stage == "admission" else [])
    assert record.call_count == (0 if stage == "first_look" else 1)
    deadline = START + timedelta(seconds=120)
    with engine.connect() as conn:
        assert gap.retry_at(conn) == (None if stage == "first_look" else deadline)
        assert conn.execute(text("SELECT status,actual_start,fail_reason FROM jobs WHERE id=60")).one() == (
            "scheduled", None, None)
        assert not conn.scalar(text("SELECT COUNT(*) FROM printer_dispatch_claims WHERE job_id=60"))
        assert not conn.scalar(text("SELECT COUNT(*) FROM alerts WHERE job_id=60"))
        assert not conn.scalar(text("SELECT COUNT(*) FROM job_timeline_events WHERE job_id=60"))
    assert "Auto-dispatch failed" not in caplog.text

    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='completed' WHERE id=53"))
    if stage != "first_look":
        quiet_dispatch.retry_quiet_dispatches()
        assert not starts
        clock[0] = deadline
    quiet_dispatch.retry_quiet_dispatches()
    assert starts == [clock[0]] and power[-1] == 60


@both
def test_live_list_and_waiting_ignore_booking_and_count_preparation(farm):
    db = farm
    create(db)
    db.execute(text("UPDATE jobs SET status='scheduled',printer_id=204,scheduled_start=:a,scheduled_end=:b "
                    "WHERE id=203"), dict(a=utc(NOW), b=utc(NOW+HOUR)))
    db.commit()
    api = client(db, ADMIN)
    job = db.get(Job, 202)
    assert add_waiting_reasons(db, [job], ADMIN, NOW)[0].waiting_reason is None
    assert api.get(URL).json()[0]["load_now_watts"] == 0
    assert dispatch_claims.acquire(db.get_bind(), 204, 203, "a"*64, "b"*64, "c"*64).status == "acquired"
    for state in ("preparing", "adapter_entered", "accepted", "uncertain"):
        db.execute(text("UPDATE printer_dispatch_claims SET state=:state"), dict(state=state))
        db.commit()
        assert add_waiting_reasons(db, [job], ADMIN, NOW)[0].waiting_reason["code"] == "circuit_limit"
        view, = api.get(URL).json()
        assert view["load_now_watts"] == 400
        assert [p["printer_id"] for p in view["printers"] if p["printing_now"]] == [204]


@both
def test_start_next_returns_separate_warnings(farm, queue, monkeypatch):
    from core import printer_availability
    from modules.printers import start_next
    from tests.test_contracts.test_completion_summary import advice, request
    from tests.test_contracts.test_printer_availability import HOURS, NOTICE as hours_notice
    create(farm)
    printer_availability.save(farm, 201, HOURS, 3)
    outside(farm)
    data = request(advice(farm, queue, at=NOW))
    monkeypatch.setattr(dispatch, "dispatch_job", lambda *args: (True, "Accepted"))
    result = start_next.start(farm, queue, ADMIN, data)
    assert result["availability_notice"] == hours_notice
    assert result["power_notice"] == {"circuit": "East"}
    assert start_next.start(farm, queue, ADMIN, data) == result


@both
def test_reload_limit_invalidates_cached_fit(farm):
    from modules.printers.models import Printer
    create(farm, limit=1000)
    outside(farm, 60)
    planner = Scheduler()
    power = power_circuits.PlanningLoad(farm, NOW, planner.print_plan)
    inputs = dict(job=farm.get(Job, 202), printer_states={201: PrinterState(farm.get(Printer, 201))},
                  usage_map={}, start_date=NOW, total_slots=96, fit_cache={}, blocked_windows={}, circuits=power.circuits)
    assert planner._find_best_fit(**inputs)["start_time"] == NOW
    with farm.get_bind().begin() as other:
        other.execute(text("UPDATE power_circuits SET limit_watts=600"))
    power.recheck(farm)
    assert planner._find_best_fit(**inputs)["start_time"] == NOW+HOUR


@both
@pytest.mark.parametrize("change", ["create", "move"])
def test_planner_checks_again_in_next_write_transaction(farm, monkeypatch, change):
    from modules.jobs.routes.jobs_lifecycle import MoveJobRequest, move_job
    if change == "create":
        outside(farm)
    else:
        pair(farm)
        create(farm)
        farm.execute(text("UPDATE jobs SET status='scheduled',scheduled_start=:a,scheduled_end=:b WHERE id=203"),
                     dict(a=utc(NOW+2*HOUR), b=utc(NOW+3*HOUR)))
        farm.commit()
    planner = Scheduler()
    search = planner._find_best_fit
    original = power_circuits.PlanningLoad.__init__

    def snapshot(self, db, *args):
        # End an earlier write transaction while keeping the same planning calendar.
        original(self, db, *args)
        self.recheck(db)
        db.commit()

    def concurrent(**kwargs):
        fit = search(**kwargs)
        assert fit["start_time"] == NOW
        with Session(farm.get_bind()) as other:
            if change == "create":
                create(other)
            else:
                assert move_job(203, MoveJobRequest(printer_id=204, scheduled_start=NOW), ADMIN, other)["success"]
        return fit

    monkeypatch.setattr(power_circuits.PlanningLoad, "__init__", snapshot)
    monkeypatch.setattr(planner, "_find_best_fit", concurrent)
    assert not planner.run(farm, NOW).assignments
    assert farm.get(Job, 202).status.value == "pending"


@both
def test_release_uses_start_moved_before_lock(farm, monkeypatch):
    pair(farm)
    create(farm)
    farm.execute(text("UPDATE jobs SET status='scheduled',scheduled_start=:a,scheduled_end=:b WHERE id IN (202,203)"),
                 dict(a=utc(NOW), b=utc(NOW+HOUR)))
    farm.commit()
    lock = power_circuits.lock

    def move_then_lock(db, ids):
        with db.get_bind().begin() as other:
            other.execute(text("UPDATE jobs SET scheduled_start=:a,scheduled_end=:b WHERE id=202"),
                          dict(a=utc(NOW+HOUR/2), b=utc(NOW+1.5*HOUR)))
        return lock(db, ids)

    monkeypatch.setattr(power_circuits, "lock", move_then_lock)
    assert [a.job_id for a in Scheduler().run(farm, NOW).assignments] == [202]
    assert utc(farm.get(Job, 203).scheduled_start) == utc(NOW)


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
@pytest.mark.parametrize("tier", [None, "pro"])
def test_unchanged_booking_skips_printer_lock(farm, tier_license, monkeypatch, tier):
    from modules.jobs import occupancy
    from modules.jobs.routes import jobs_crud

    create(farm, ids=(201, 204) if tier is None else (204, 9))
    tier_license(tier)
    farm.execute(text("UPDATE jobs SET status='scheduled',scheduled_start=:a,scheduled_end=:b WHERE id=202"),
                 dict(a=utc(NOW+HOUR), b=utc(NOW+2*HOUR)))
    farm.commit()
    api = client(farm, ADMIN)
    api.app.include_router(jobs_crud.router)
    lock = Mock(wraps=occupancy.lock_replacement_printer)
    monkeypatch.setattr(occupancy, "lock_replacement_printer", lock)
    seen, stop = _count_queries(farm.get_bind())
    try:
        response = api.patch("/jobs/202", json={"not_before": NOW.isoformat()})
    finally:
        stop()
    assert response.status_code == 200, response.text
    assert response.json()["scheduled_start"] == utc(NOW+HOUR).isoformat()
    lock.assert_not_called()
    membership = [sql for sql in seen if "power_circuit_printers" in sql]
    assert len(membership) <= int(tier is not None)
    assert len(seen) - len(membership) == 16  # Same PATCH on feat/next-train (5ab758199).


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_replacement_ignores_lock_for_another_printer(farm, monkeypatch):
    from modules.jobs import occupancy
    from modules.printers.models import Printer

    lock = Mock(wraps=occupancy.lock_replacement_printer)
    monkeypatch.setattr(occupancy, "lock_replacement_printer", lock)
    job = farm.get(Job, 202)
    fit = Scheduler().find_replacement_slot(farm, job, NOW, locked_printer=farm.get(Printer, 204))
    lock.assert_called_once_with(farm, 201)
    assert fit["printer_id"] == 201


@both
def test_update_retries_for_printer_moved_before_lock(farm, monkeypatch):
    import asyncio
    from modules.jobs.routes.jobs_crud import update_job
    from modules.jobs.schemas import JobUpdate

    pair(farm)
    create(farm, ids=(204, 9))
    farm.execute(text("UPDATE jobs SET status='scheduled',scheduled_start=:a,scheduled_end=:b WHERE id=202"),
                 dict(a=utc(NOW), b=utc(NOW+HOUR)))
    farm.commit()
    attempts = []
    lock = power_circuits.lock

    def move_then_lock(db, ids):
        if not attempts:
            with db.get_bind().begin() as other:
                other.execute(text("UPDATE jobs SET printer_id=204,target_filter='204' WHERE id=202"))
        attempts.append((db.get_transaction(), ids))
        return lock(db, ids)

    monkeypatch.setattr(power_circuits, "lock", move_then_lock)
    asyncio.run(update_job(202, JobUpdate(not_before=NOW+HOUR), None, ADMIN, farm))
    assert len(attempts) == 2 and attempts[0][0] is not attempts[1][0]
    assert 201 in attempts[0][1] and 204 in attempts[1][1]
    job = farm.get(Job, 202)
    assert job.printer_id == 204 and utc(job.scheduled_start) == utc(NOW+HOUR)


@both
def test_lock_order(farm, queue, monkeypatch, request):
    import asyncio
    from sqlalchemy import event
    from core import order_production, printer_availability
    from modules.jobs import scheduler, scheduler_planning
    from modules.jobs.routes import jobs_crud, jobs_lifecycle
    from modules.jobs.schemas import JobUpdate
    from modules.printers import dispatch_background, start_next
    from tests.test_contracts.test_completion_summary import advice, request as start_request
    from tests.test_contracts.test_printer_availability import HOURS

    events = []
    lock = power_circuits.lock
    prepare = order_production.prepare_job_write

    def parents(*args, **kwargs):
        events.append("parents")
        return prepare(*args, **kwargs)

    def circuit(*args, **kwargs):
        events.append("circuit")
        return lock(*args, **kwargs)

    def rows(conn, cursor, sql, params, context, many):
        # SQLite omits FOR UPDATE from compiled ORM queries. Raw SQL locks
        # use no-op updates there and FOR UPDATE NOWAIT on PostgreSQL.
        stmt = getattr(context.compiled, "statement", None)
        sql = " ".join(sql.lower().split())
        if sql.startswith("update "):
            table = sql.split()[1]
        elif getattr(stmt, "_for_update_arg", None) is not None:
            table = stmt.get_final_froms()[0].name
        elif "for update" in sql:
            table = sql.partition(" from ")[2].partition(" ")[0]
        else:
            return
        if table in ("printers", "jobs"):
            events.append(table)

    def check(*expected):
        assert list(dict.fromkeys(events)) == list(expected), events
        assert events.count("circuit") == 1 and events.count("parents") == expected.count("parents"), events
        events.clear()

    for module in (order_production, scheduler, scheduler_planning, jobs_crud, jobs_lifecycle):
        monkeypatch.setattr(module, "prepare_job_write", parents)
    monkeypatch.setattr(power_circuits, "lock", circuit)
    engine = farm.get_bind()
    event.listen(engine, "before_cursor_execute", rows)
    request.addfinalizer(lambda: event.remove(engine, "before_cursor_execute", rows))
    cid = create(farm)
    check("circuit", "printers")
    assert client(farm, ADMIN).put(URL+"/"+str(cid), json=body()).status_code == 200
    check("circuit", "printers")
    order = ("parents", "circuit", "printers", "jobs")
    with monkeypatch.context() as scoped:
        scoped.setattr(dispatch, "dispatch_job", lambda *args: (True, "Accepted"))
        assert start_next.start(farm, queue, ADMIN, start_request(advice(farm, queue, at=NOW)))["success"]
    check(*order)
    assert Scheduler().run(farm, NOW).scheduled_count == 1
    if engine.dialect.name == "postgresql":
        check(*order)
    else:  # SQLite has one writer and uses the guarded job UPDATE directly.
        check("parents", "circuit", "jobs")
    move = jobs_lifecycle.MoveJobRequest(printer_id=201, scheduled_start=NOW)
    assert jobs_lifecycle.move_job(202, move, ADMIN, farm)["success"]
    check(*order)
    planner = Scheduler()
    power = power_circuits.PlanningLoad(farm, NOW, planner.print_plan)
    assert planner._cleanup_stale_schedules(farm, displaced={202}, power=power) == 1
    farm.commit()
    check("parents", "circuit", "jobs")

    assert jobs_lifecycle.move_job(202, move, ADMIN, farm)["success"]
    check(*order)
    # Members take the printer first even when no replacement search is needed.
    asyncio.run(jobs_crud.update_job(202, JobUpdate(not_before=NOW-HOUR), None, ADMIN, farm))
    check(*order)
    asyncio.run(jobs_crud.update_job(202, JobUpdate(not_before=NOW+HOUR), None, ADMIN, farm))
    check(*order)
    printer_availability.save(farm, 201, HOURS, 3)
    farm.execute(text("UPDATE printers SET api_host='printer.example.test' WHERE id=201"))
    farm.execute(text("UPDATE jobs SET status='scheduled',printer_id=201,not_before=NULL,"
                      "scheduled_start=:a,scheduled_end=:b WHERE id=202"), dict(a=utc(NOW), b=utc(NOW+HOUR)))
    farm.commit()
    events.clear()
    assert Scheduler().run(farm, NOW).scheduled_count == 1
    check(*order)

    # Stop after the real claim transaction, before any device preparation.
    def stop(*args):
        raise RuntimeError("stop after claim")

    monkeypatch.setattr(dispatch_background, "claimed", stop)
    assert not dispatch.dispatch_job(201, 202)[0]
    check("circuit", "jobs")
    # The admit helper acquires its own fixture claim before _check_attempt.
    assert admit(farm, 201, 202, automatic=False)
    assert events.pop(0) == "jobs"
    check(*order)
    farm.execute(text("DELETE FROM printer_dispatch_claims"))
    farm.commit()
    jobs_lifecycle.start_job(202, ADMIN, farm)
    check(*order)
    assert client(farm, ADMIN).delete(URL+"/"+str(cid)).status_code == 200
    check("circuit")


@both
def test_name_index_and_validation_codes(farm):
    create(farm, name="Straße")
    api = client(farm, ADMIN)
    assert api.post(URL, json=body(name="STRASSE", ids=[])).status_code == 200
    for data, code in [([], "printers_invalid"), (body(name=" "), "name_range"), (body(limit=99), "limit_range"),
                       (body(name="Straße"), "duplicate"), (body() | {"printers": None}, "printers_invalid"),
                       (body(ids=[201, 201]), "printer_twice"), (body(ids=[99999]), "printer_missing"),
                       (body(ids=[201]), "occupied"), (body(limit=300, ids=[9]), "exceeds"),
                       (body() | {"printers": [dict(printer_id=9, print_watts=1)]}, "draw_range")]:
        response = api.post(URL, json=data)
        assert response.status_code == 422 and response.json()["detail"]["code"] == code


@both
def test_automatic_first_look_statement_budget(farm, tier_license, monkeypatch):
    from modules.printers.dispatch_orchestration import _dispatch_claimed

    create(farm, ids=(204, 9))
    farm.execute(text("UPDATE printers SET api_host='printer.example.test' WHERE id=201"))
    farm.commit()
    engine = farm.get_bind()
    with engine.connect() as conn:
        job = _load_job(202, connection=conn)
        creds = dispatch._get_printer_info(201, connection=conn)
    # Stop at the clock so the count includes only the unlocked check.
    monkeypatch.setattr(gap, "record_start", lambda *args, **kwargs: False)
    marker = dispatch._automatic.set("idle")
    try:
        for tier, budget in [(None, 0), ("pro", 1)]:
            tier_license(tier)
            seen, stop = _count_queries(engine)
            try:
                success, reason = _dispatch_claimed(job, creds, None, None, None, None, None)
                assert not success and isinstance(reason, dispatch.StaggeredStart)
                assert len(seen) <= budget, seen
            finally:
                stop()
    finally:
        dispatch._automatic.reset(marker)


@both
def test_total_statement_budget(farm, monkeypatch):
    from modules.jobs.routes.jobs_crud import list_jobs
    pair(farm)

    def measure(active, bookings):
        monkeypatch.setattr(power_circuits, "enabled", lambda: active)
        farm.expire_all()
        seen, stop = _count_queries(farm.get_bind())
        try:
            assert list_jobs(db=farm, current_user=ADMIN, status=None, limit=50)
            listing = len(seen)
            seen.clear()
            assert Scheduler().run(farm, NOW).scheduled_count == bookings
            return listing, len(seen)
        finally:
            stop()

    def compare(bookings):
        listing, planning = measure(False, bookings)
        farm.execute(text("UPDATE jobs SET status='pending',scheduled_start=NULL,scheduled_end=NULL,match_score=NULL "
                          "WHERE id BETWEEN 202 AND 206"))
        farm.commit()
        with_listing, with_planning = measure(True, bookings)
        assert with_listing - listing <= 2
        assert with_planning - planning <= 3 + bookings

    cid = create(farm, limit=1000)
    compare(2)
    assert client(farm, ADMIN).put(URL+"/"+str(cid), json=body(ids=(9,))).status_code == 200
    farm.execute(text("UPDATE jobs SET status='pending',scheduled_start=NULL,scheduled_end=NULL,match_score=NULL "
                      "WHERE id IN (202,203)"))
    for jid in (204, 205, 206):
        farm.execute(text("INSERT INTO jobs(id,item_name,printer_id,status,quantity,duration_hours,hold,"
                          "target_type,target_filter) VALUES(:id,'Extra print',201,'pending',1,1,FALSE,'specific','201')"),
                     {"id": jid})
    farm.commit()
    compare(5)
