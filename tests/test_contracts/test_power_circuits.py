"""Circuit capacity is shared even when a printer is not a planner candidate."""
from datetime import timedelta

import pytest
from sqlalchemy import event, text

from core import dispatch_claims
from core.dispatch_identity import build_identity
from core.models import AuditLog
from core.printer_reservations import utc
from modules.jobs import auto_plan, not_before
from modules.jobs.models import Job
from modules.jobs.occupancy import booking_conflict
from modules.jobs.scheduler import Scheduler, SchedulerConfig
from modules.jobs.scheduler_job_order import set_job_order
from modules.jobs.waiting_reason import add_waiting_reasons
from modules.printers import dispatch
from modules.printers.dispatch_admission import _check_attempt
from modules.printers.dispatch_loading import _load_job
from tests.test_contracts.test_attended_finish import HOURS
from tests.test_contracts.test_observed_print_name_match import both, native_engine, pg_engine, review_db
from tests.test_contracts.test_printer_availability import ADMIN, HOUR, NOW, client, farm, queue

URL = "/power-circuits"
NOTICE = "Waiting for power: the circuit East is at its limit."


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
def test_same_run_and_budget(farm, limit, mode):
    db = farm
    pair(db)
    create(db, limit=limit)
    set_job_order(db, mode)
    db.commit()
    reads = []

    @event.listens_for(db.get_bind(), "before_cursor_execute")
    def count(conn, cursor, statement, *args):
        if "power_circuit_printers" in statement and statement.lstrip().startswith("SELECT"):
            reads.append(statement)

    jobs = db.query(Job).filter(Job.id.in_([202, 203])).all()
    add_waiting_reasons(db, jobs, ADMIN, NOW)
    assert len(reads) == 2
    reads.clear()
    result = Scheduler(SchedulerConfig(attended_hours=HOURS)).run(db, NOW)
    assert sorted(a.start_time for a in result.assignments) == [NOW, NOW + (HOUR if limit == 600 else 0*HOUR)]
    assert len(reads) == 2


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
    assert advice(db, queue, at=NOW)["availability_notice"] == NOTICE
    result = move_job(202, MoveJobRequest(printer_id=201, scheduled_start=NOW), ADMIN, db)
    assert result["success"] and result["availability_notice"] == NOTICE


@both
def test_latest_booking_and_fingerprint(farm):
    db = farm
    pair(db)
    cid = create(db, limit=1000)
    assert Scheduler().run(db, NOW).scheduled_count == 2
    db.execute(text("UPDATE jobs SET updated_at=:latest WHERE id=202"), {"latest": utc(NOW+HOUR)})
    db.commit()
    before = auto_plan.fingerprint(db, NOW)
    assert before
    db.execute(text("UPDATE power_circuit_printers SET print_watts=450 WHERE printer_id=201"))
    assert auto_plan.fingerprint(db, NOW) != before
    before = auto_plan.fingerprint(db, NOW)
    db.execute(text("UPDATE power_circuits SET limit_watts=600 WHERE id=:id"), {"id": cid})
    db.commit()
    assert auto_plan.fingerprint(db, NOW) != before
    assert [(a.job_id, a.start_time) for a in Scheduler().run(db, NOW).assignments] == [(202, NOW+HOUR)]
    assert utc(db.get(Job, 203).scheduled_start) == utc(NOW)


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
def test_admission(farm, automatic, limit, allowed):
    db = farm
    create(db, limit=limit)
    db.execute(text("UPDATE printers SET api_host='printer.example.test' WHERE id=201"))
    db.commit()
    assert Scheduler().run(db, NOW).scheduled_count == 1
    outside(db)
    engine = db.get_bind()
    with engine.connect() as conn:
        job = _load_job(202, connection=conn)
        creds = dispatch._get_printer_info(201, connection=conn)
    key = b"x"*32
    identity = build_identity(creds, key)
    claim = dispatch_claims.acquire(engine, 201, 202, identity.target_key, identity.configuration_key, "a"*64)
    marker = dispatch._automatic.set("idle" if automatic else None)
    try:
        result = _check_attempt(engine, token=claim.token, job=job, creds=creds, key=key,
            payload_sha256="a"*64, transport_filename=f"odin-dispatch-{claim.token}.gcode",
            power_accepted=True, already_admitted=False)
    finally:
        dispatch._automatic.reset(marker)
    assert result.admitted is allowed, result.reason
    if not allowed:
        assert result.reason == NOTICE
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
def test_booking_order_is_not_creation_order(farm):
    db = farm
    pair(db)
    create(db, limit=1000)
    db.execute(text("UPDATE jobs SET priority=1 WHERE id=203"))
    db.commit()
    first = Scheduler().run(db, NOW)
    assert [a.job_id for a in first.assignments] == [203, 202]
    db.execute(text("UPDATE power_circuits SET limit_watts=600"))
    db.commit()
    assert [a.job_id for a in Scheduler().run(db, NOW).assignments] == [202]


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
