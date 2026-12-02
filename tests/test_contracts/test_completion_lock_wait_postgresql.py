"""PostgreSQL regressions for B183: bounded lock wait on job completion, NOWAIT kept elsewhere."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event
from time import monotonic, sleep

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_education_classes_migration import pg_engine  # noqa: F401

pytestmark = pytest.mark.postgresql


@pytest.fixture
def pg_completion(pg_engine, monkeypatch):
    from core.db import get_db
    from core.dependencies import get_current_user
    from core.registry import registry
    from core.schema import bootstrap_database
    from modules.inventory import services
    from modules.jobs.routes.jobs_lifecycle import router as jobs_router
    from modules.organizations.services import EducationPolicyService

    with pg_engine.begin() as db:
        db.exec_driver_sql('DROP SCHEMA public CASCADE')
        db.exec_driver_sql('CREATE SCHEMA public')
    bootstrap_database(pg_engine)
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())
    monkeypatch.setattr(services, 'push_consumption_to_spoolman', lambda *_: [])

    with pg_engine.begin() as db:
        db.execute(text(
            "INSERT INTO users(id,username,role,is_active,password_hash) "
            "VALUES(991830,'b183-test','admin',TRUE,'fixture')"
        ))
        db.execute(text(
            "INSERT INTO printers(id,name,api_type,slot_count,is_active) "
            "VALUES(991830,'B183 test printer','bambu',4,TRUE)"
        ))
        db.execute(text(
            "INSERT INTO filament_library(id,brand,name) VALUES(991830,'Fixture','PLA')"
        ))
        db.execute(text(
            "INSERT INTO spools(id,filament_id,initial_weight_g,remaining_weight_g,spool_weight_g,"
            "status,location_printer_id,location_slot,created_at) VALUES "
            "(991831,991830,1000,1000,250,'active',991830,1,'2026-10-01'),"
            "(991832,991830,1000,1000,250,'active',991830,2,'2026-10-01')"
        ))
        db.execute(text(
            "INSERT INTO filament_slots(printer_id,slot_number,assigned_spool_id) VALUES "
            "(991830,1,991831),(991830,2,991832)"
        ))
        db.execute(text(
            "INSERT INTO jobs(id,item_name,printer_id,status,quantity,hold,ams_mapping,created_at) "
            "VALUES(991830,'B183 Fixture',991830,'printing',1,FALSE,'[0]','2026-10-01')"
        ))
        db.execute(text(
            "INSERT INTO print_files(id,filename,job_id,filaments_json) "
            "VALUES(991830,'b183.3mf',991830,:materials)"
        ), {'materials': json.dumps([{'slot': 0, 'used_grams': 40}])})
        db.execute(text('UPDATE jobs SET print_file_id=991830 WHERE id=991830'))

    user = dict(id=991830, username='b183-test', role='admin', group_id=None, is_superadmin=True)
    app = FastAPI()
    app.include_router(jobs_router)

    def session():
        with Session(pg_engine) as db:
            yield db

    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_current_user] = lambda: user
    with TestClient(app) as client:
        yield client, pg_engine, user


def test_postgresql_completion_waits_for_briefly_locked_unused_spool(pg_completion):
    """A brief FOR UPDATE on another loaded spool lets completion wait and succeed once."""
    client, engine, _ = pg_completion
    locked = Event()

    def holder_worker():
        with engine.connect() as holder, holder.begin():
            holder.execute(text('SELECT id FROM spools WHERE id=991832 FOR UPDATE'))
            holder_pid = holder.execute(text('SELECT pg_backend_pid()')).scalar_one()
            locked.set()
            deadline = monotonic() + 10
            with engine.connect() as observer:
                while monotonic() < deadline:
                    blocked = observer.execute(
                        text('SELECT COUNT(*) FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid))'),
                        {'pid': holder_pid},
                    ).scalar_one()
                    if blocked:
                        break
                    # End this poll's transaction so the next snapshot includes new backends.
                    observer.rollback()
                    sleep(0.02)
                else:
                    raise AssertionError('Completion did not wait on the held unused spool lock')
            sleep(0.3)

    with ThreadPoolExecutor(max_workers=1) as pool:
        holder_future = pool.submit(holder_worker)
        assert locked.wait(10), 'Holder did not acquire the spool lock'
        started = monotonic()
        response = client.post('/jobs/991830/complete')
        elapsed = monotonic() - started
        holder_future.result(timeout=10)

    assert response.status_code == 200, response.text
    assert elapsed >= 0.25, f'Expected completion to wait for holder release, finished in {elapsed:.3f}s'
    with engine.connect() as db:
        assert db.execute(text('SELECT status FROM jobs WHERE id=991830')).scalar_one() == 'completed'
        assert db.execute(
            text('SELECT id,remaining_weight_g FROM spools WHERE id IN (991831,991832) ORDER BY id')
        ).all() == [(991831, 960), (991832, 1000)]
        assert db.execute(
            text('SELECT COUNT(*),SUM(weight_used_g) FROM spool_usage WHERE job_id=991830')
        ).one() == (1, 40)


def test_postgresql_completion_times_out_rolls_back_and_leaves_session_usable(pg_completion):
    """Holding another loaded spool past 2s returns 409, rolls back, and leaves the session usable."""
    from core.db import get_db

    client, engine, _ = pg_completion
    with Session(engine) as shared_db:
        def reuse_session():
            yield shared_db

        client.app.dependency_overrides[get_db] = reuse_session

        with engine.connect() as holder, holder.begin():
            holder.execute(text('SELECT id FROM spools WHERE id=991832 FOR UPDATE'))
            started = monotonic()
            response = client.post('/jobs/991830/complete')
            elapsed = monotonic() - started

        assert response.status_code == 409, response.text
        assert response.json()['detail'] == 'Spool assignments are busy; retry'
        assert elapsed >= 1.5, f'Expected bounded ~2s wait before 409, finished in {elapsed:.3f}s'
        # The same session must be cleanly rolled back (no aborted transaction left behind).
        assert shared_db.execute(text('SELECT 1')).scalar_one() == 1
        assert shared_db.execute(text('SELECT status FROM jobs WHERE id=991830')).scalar_one() == 'printing'
        assert shared_db.execute(
            text('SELECT COUNT(*) FROM spool_usage WHERE job_id=991830')
        ).scalar_one() == 0
        assert shared_db.execute(
            text('SELECT COUNT(*) FROM print_filament_evidence')
        ).scalar_one() == 0
        assert shared_db.execute(
            text('SELECT id,remaining_weight_g FROM spools WHERE id IN (991831,991832) ORDER BY id')
        ).all() == [(991831, 1000), (991832, 1000)]


@pytest.mark.parametrize('initial_timeout', [None, '5s', '500ms'], ids=['default', 'longer_5s', 'stricter_500ms'])
def test_postgresql_completion_lock_step_restores_lock_timeout(pg_completion, monkeypatch, initial_timeout):
    """After locked_printer_slots succeeds, SHOW lock_timeout equals its value before the lock step."""
    from core.db import get_db
    from modules.jobs import material_slots

    client, engine, _ = pg_completion
    observed = {}
    original_locked = material_slots.locked_printer_slots

    def wrapped_locked(db, printer_id):
        observed['before'] = db.execute(text('SHOW lock_timeout')).scalar_one()
        slots = original_locked(db, printer_id)
        observed['after'] = db.execute(text('SHOW lock_timeout')).scalar_one()
        return slots

    monkeypatch.setattr(material_slots, 'locked_printer_slots', wrapped_locked)

    def session():
        with Session(engine) as db:
            if initial_timeout is not None:
                db.execute(text("SELECT set_config('lock_timeout', :timeout, true)"), {'timeout': initial_timeout})
            yield db

    client.app.dependency_overrides[get_db] = session
    response = client.post('/jobs/991830/complete')
    assert response.status_code == 200, response.text
    assert 'before' in observed and 'after' in observed
    assert observed['after'] == observed['before']
    assert observed['after'] == ('0' if initial_timeout is None else initial_timeout)


def test_postgresql_assign_slot_keeps_nowait_on_held_row(pg_completion):
    """Assignment moves still use NOWAIT and fail immediately with 409 on a held row."""
    from fastapi import HTTPException
    from modules.inventory.slot_assignments import assign_slot
    from modules.printers.models import FilamentSlot

    _, engine, user = pg_completion
    with engine.connect() as holder, holder.begin():
        holder.execute(text('SELECT id FROM spools WHERE id=991832 FOR UPDATE'))
        with Session(engine) as db:
            slot1 = db.query(FilamentSlot).filter_by(printer_id=991830, slot_number=1).one()
            started = monotonic()
            with pytest.raises(HTTPException) as err:
                assign_slot(db, slot1, 991832, user)
            elapsed = monotonic() - started
            assert err.value.status_code == 409
            assert err.value.detail == 'Spool assignments are busy; retry'
            assert elapsed < 1.0, f'Expected immediate NOWAIT 409, waited {elapsed:.3f}s'
            assert db.execute(text('SELECT 1')).scalar_one() == 1
