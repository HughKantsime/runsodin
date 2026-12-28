"""Real migration, claim, retry and unlink transactions. Only the provider is substituted."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib import import_module
from threading import Event

import pytest
import requests

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from core.config import settings
from core.models import SystemConfig
from modules.archives import archive as archive_module
from modules.inventory.spoolman_delivery import Outcome, spoolman_server_id
from tests.test_contracts.test_archive_persistence_accounting_behavior import archive_case, review_db
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

REAL_SYNC = archive_module._sync_spoolman_consumption
migration = import_module("core.schema.migrations.090_spoolman_delivery")


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize("base", ["http://old.invalid", ""])
def test_upgrade_preserves_existing_delivery_and_signed_usage(native_engine, monkeypatch, base):
    monkeypatch.setattr(settings, "spoolman_url", "")
    old = migration.LEGACY.outbox
    with native_engine.begin() as c:
        if c.dialect.name == "sqlite":
            c.exec_driver_sql("PRAGMA foreign_keys=ON")
        SystemConfig.__table__.create(c)
        if base:
            c.execute(SystemConfig.__table__.insert().values(key="spoolman_url", value=base))
        c.exec_driver_sql("CREATE TABLE spool_usage(id INTEGER PRIMARY KEY)")
        c.exec_driver_sql("INSERT INTO spool_usage VALUES(77)")
        c.exec_driver_sql("CREATE TABLE spools(id INTEGER PRIMARY KEY,spoolman_spool_id INTEGER,economic_birth_nonce TEXT)")
        old.create(c)
        c.execute(old.insert().values(id="existing", print_job_id=19, spool_id=3, spoolman_spool_id=41,
                                      grams_used=1.25, state="outcome_unknown", outcome_reason="interrupted_in_flight"))
        before = tuple(c.execute(old.select()).one())
        c.execute(old.insert(), [dict(id=name, print_job_id=i, spool_id=3, spoolman_spool_id=41,
            grams_used=2, state="pending", outcome_reason=reason) for i, (name, reason) in enumerate([
                ("old-reset", "connect_failed: ConnectionError"), ("old-link", None)], 20)])
        c.execute(old.insert().values(id="zero", print_job_id=22, spool_id=3, spoolman_spool_id=41,
                                      grams_used=0, state="pending"))
        migration.apply(c)
        migration.validate(c)
        monkeypatch.setattr(settings, "spoolman_url", "http://new.invalid")
        migration.apply(c)
        assert c.exec_driver_sql("SELECT server_id FROM filament_delivery_outbox").scalars().all() == [
            spoolman_server_id(base)] * 4
        assert tuple(c.execute(old.select().where(old.c.id=="existing")).one()) == before
        assert c.exec_driver_sql("SELECT usage_id,attempts,next_attempt_at FROM filament_delivery_outbox WHERE id='existing'").one() == (None,0,None)
        assert c.exec_driver_sql("SELECT id,state,outcome_reason FROM filament_delivery_outbox WHERE legacy ORDER BY id").all() == [
            ("existing", "outcome_unknown", "interrupted_in_flight"), ("old-link", "pending", None),
            ("old-reset", "pending", "connect_failed: ConnectionError"), ("zero", "pending", None)]
        insert = text("INSERT INTO filament_delivery_outbox(id,spool_id,spoolman_spool_id,usage_id,grams_used,state) "
                      "VALUES(:id,3,41,77,-2.75,'pending')")
        c.execute(insert, {"id": "correction"})
    with pytest.raises(IntegrityError), native_engine.begin() as c:
        c.execute(insert, {"id": "duplicate"})
    with native_engine.begin() as c:
        c.exec_driver_sql("DELETE FROM spool_usage WHERE id=77")
        c.exec_driver_sql("INSERT INTO spool_usage VALUES(77)")
        c.execute(insert, {"id": "reused-number"})
        assert c.exec_driver_sql("SELECT usage_id FROM filament_delivery_outbox WHERE id='correction'").one() == (None,)


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
@pytest.mark.parametrize("legacy_alter", [0, 1])
def test_upgrade_matches_with_unadopted_purchase_evidence(native_engine, monkeypatch, legacy_alter):
    from core.spool_purchase_schema import ddl as purchase_ddl

    lifetimes = import_module("core.schema.migrations.022_economic_source_lifetimes")
    measured = import_module("core.schema.migrations.039_measured_filament")
    monkeypatch.setattr(settings, "spoolman_url", "")
    with native_engine.begin() as c:
        c.exec_driver_sql("PRAGMA foreign_keys=ON")
        c.exec_driver_sql(f"PRAGMA legacy_alter_table={legacy_alter}")
        SystemConfig.__table__.create(c)
        c.exec_driver_sql("CREATE TABLE spool_usage(id INTEGER PRIMARY KEY)")
        c.exec_driver_sql("CREATE TABLE spools(id INTEGER PRIMARY KEY)")
        import_module("core.schema.migrations.009_cost_foundation").apply(c)
        c.exec_driver_sql(lifetimes._history_ddl(postgres=False))
        measured.apply(c)
        old = migration.LEGACY.outbox
        old.create(c)
        c.execute(old.insert().values(id="existing", print_job_id=19, spool_id=3, spoolman_spool_id=41,
                                      grams_used=1.25, state="outcome_unknown", outcome_reason="interrupted_in_flight"))
        before = c.execute(old.select()).one()

        def upgrade():
            migration.apply(c)
            migration.validate(c)
            assert c.exec_driver_sql("PRAGMA legacy_alter_table").scalar_one() == legacy_alter
            guard = c.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE name='filament_cost_events_insert_guard'"
            ).scalar_one()
            assert guard == measured.sqlite_triggers()["filament_cost_events_insert_guard"]
            assert c.execute(old.select()).one() == before
            schema = c.exec_driver_sql(
                "SELECT type,name,sql FROM sqlite_master WHERE tbl_name='filament_delivery_outbox' ORDER BY name"
            ).all()
            keys = c.exec_driver_sql("PRAGMA foreign_key_list(filament_delivery_outbox)").all()
            rows = c.exec_driver_sql("SELECT * FROM filament_delivery_outbox WHERE legacy").all()
            assert len(rows) == 1
            return schema, keys, rows

        # Replay the same legacy row and timestamps with only the purchase table missing.
        savepoint = c.begin_nested()
        c.exec_driver_sql(purchase_ddl(pg=False))
        adopted = upgrade()
        savepoint.rollback()
        assert upgrade() == adopted


@pytest.fixture
def queue_db(native_engine, monkeypatch):
    from core import db_compat
    from core.db_utils import _ConnectionAdapter
    from tests.test_contracts.test_education_review_workflow import review_session

    postgres = native_engine.dialect.name == "postgresql"
    monkeypatch.setattr(db_compat, "IS_SQLITE", not postgres)
    monkeypatch.setattr(db_compat, "IS_POSTGRES", postgres)

    @contextmanager
    def database():
        raw = native_engine.raw_connection()
        try:
            yield _ConnectionAdapter(raw, postgres)
        finally:
            raw.close()

    monkeypatch.setattr(archive_module, "get_db", database)
    monkeypatch.setattr(archive_module, "get_spoolman_url", lambda **kw: "http://example.invalid")
    with review_session(native_engine) as db:
        yield db


def _linked_spool(c, spool, org, remote, nonce):
    values = dict(spool=spool, org=org, remote=remote, nonce=nonce)
    c.execute(text("""INSERT INTO spools(id,filament_id,org_id,spoolman_spool_id,economic_birth_nonce,status)
        VALUES (:spool,7099,:org,:remote,:nonce,'active')"""), values)
    c.execute(text("""INSERT INTO cost_source_lifetimes(birth_nonce,resource_kind,resource_id,state)
        VALUES (:nonce,'spool',:spool,'unresolved')"""), values)


@pytest.fixture
def queue(queue_db):
    engine = queue_db.get_bind()
    with engine.begin() as c:
        c.exec_driver_sql("INSERT INTO filament_library(id,brand,name) VALUES(7099,'Fixture','PLA')")
        _linked_spool(c, 7099, 1, 42, "a" * 32)
        _linked_spool(c, 7101, 2, 43, "b" * 32)
        c.execute(text("""INSERT INTO filament_delivery_outbox
            (id,spool_id,spoolman_spool_id,grams_used,state,spool_birth_nonce,server_id)
            VALUES ('a',7099,42,4,'pending','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',:server),
                   ('b',7099,42,-1,'pending','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',:server)"""),
            {"server": spoolman_server_id("http://example.invalid")})
    return archive_module, engine


def test_day_offline_capped_backoff_and_signed_order(queue, monkeypatch):
    archive, engine = queue
    calls = []
    offline = True

    def deliver(base, remote, grams, *args):
        calls.append((remote, grams))
        return Outcome("pending", "connection refused") if offline else Outcome("sent")

    monkeypatch.setattr(archive, "_sync_spoolman_consumption", deliver)
    elapsed = 0
    attempt = 0
    while elapsed < 24 * 60:
        attempt += 1
        assert archive.deliver_filament_outbox()["pending"] == 1
        assert archive.deliver_filament_outbox()["pending"] == 0
        with engine.begin() as c:
            started, due, tries = c.exec_driver_sql("SELECT updated_at,next_attempt_at,attempts FROM filament_delivery_outbox WHERE id='a'").one()
            delay = (datetime.fromisoformat(str(due)) - datetime.fromisoformat(str(started))).total_seconds() / 60
            assert delay == min(60, 2**(attempt-1))
            assert tries == attempt
            assert c.exec_driver_sql("SELECT attempts FROM filament_delivery_outbox WHERE id='b'").scalar_one() == 0
            c.exec_driver_sql("UPDATE filament_delivery_outbox SET next_attempt_at=CURRENT_TIMESTAMP WHERE id='a'")
        elapsed += delay
    offline = False
    assert archive.deliver_filament_outbox()["sent"] == 2
    assert calls == [(42,4)] * (attempt+1) + [(42,-1)]
    assert archive.deliver_filament_outbox()["sent"] == 0


def test_two_workers_cannot_take_a_live_claim_or_its_successor(queue, monkeypatch):
    archive, _ = queue
    started, release = Event(), Event()
    calls = []

    def deliver(base, remote, grams, *args):
        calls.append(grams)
        started.set()
        assert release.wait(5)
        return Outcome("sent")

    monkeypatch.setattr(archive, "_sync_spoolman_consumption", deliver)
    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(archive.deliver_filament_outbox)
        try:
            assert started.wait(5)
            assert archive.deliver_filament_outbox()["sent"] == 0
        finally:
            release.set()
        assert worker.result()["sent"] == 2
    assert calls == [4,-1]


def test_unlink_cancels_pending_in_same_transaction(queue, queue_db):
    from modules.inventory.routes.spools import SpoolUpdate, update_spool
    archive, engine = queue
    update_spool(7099, SpoolUpdate(spoolman_spool_id=None),
                 current_user={"id": 3, "role": "admin", "group_id": 1}, db=queue_db)
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT state,outcome_reason FROM filament_delivery_outbox").all() == [("failed","unlinked")]*2
    assert archive.deliver_filament_outbox()["sent"] == 0


def test_unlink_during_safe_connection_failure_cannot_resurrect_a_retry(queue, queue_db, monkeypatch):
    from modules.inventory.routes.spools import SpoolUpdate, update_spool
    archive, engine = queue

    def disconnect(*args):
        update_spool(7099, SpoolUpdate(spoolman_spool_id=None),
                     current_user={"id": 3, "role": "admin", "group_id": 1}, db=queue_db)
        return Outcome("pending", "connection refused")

    monkeypatch.setattr(archive, "_sync_spoolman_consumption", disconnect)
    assert archive.deliver_filament_outbox()["failed"] == 1
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT state,outcome_reason FROM filament_delivery_outbox").all() == [("failed","unlinked")]*2


@pytest.mark.parametrize("status,expected", [(404, "failed"), (503, "outcome_unknown"), (None, "outcome_unknown")])
def test_ambiguous_transport_and_missing_spool_are_never_auto_retried(queue, monkeypatch, status, expected):
    from core import spoolman_client
    archive, engine = queue
    monkeypatch.setattr(archive, "_sync_spoolman_consumption", REAL_SYNC)
    monkeypatch.setattr(spoolman_client, "spoolman_destination_ips", lambda *a: ["192.0.2.1"])
    calls = []
    committed_at_put = []

    def receive(session, method, url, **kwargs):
        calls.append(method)
        response = requests.Response()
        if method == "GET":
            response.status_code = 200
            response._content = b'{"used_weight": 123.25}'
        else:
            with engine.connect() as c:
                committed_at_put.append(c.exec_driver_sql("""SELECT upstream_used_before,server_id
                    FROM filament_delivery_outbox WHERE id='a'""").one())
            if not status:
                raise requests.ConnectionError("reset")
            response.status_code = status
        return response

    monkeypatch.setattr(requests.Session, "request", receive)
    assert archive.deliver_filament_outbox()[expected] == 1
    assert sum(archive.deliver_filament_outbox().values()) == 0
    assert calls == ["GET", "PUT"]
    assert committed_at_put == [(123.25, spoolman_server_id("http://example.invalid"))]
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT attempts FROM filament_delivery_outbox WHERE id='b'").scalar_one() == 0


def test_legacy_manual_changes_and_ams_never_enqueue(archive_case, review_db, monkeypatch):
    from core import filament_ledger
    from core.config import settings
    from core.print_attempts import sqlalchemy_runner
    archive, engine = archive_case
    run = sqlalchemy_runner(review_db)
    review_db.execute(text("UPDATE spools SET spoolman_spool_id=42 WHERE id=7099"))
    monkeypatch.setattr(settings, "spoolman_url", "")
    filament_ledger.record_manual_usage(run, 7099, 3)
    monkeypatch.setattr(settings, "spoolman_url", "http://configured.invalid")
    filament_ledger.record_weighed_spool(run, 7099, 990)
    filament_ledger.record_balance_edit(run, 7099, 995)
    filament_ledger.record_ams_measurement(run, 7099, 950, 9)
    review_db.commit()
    assert sum(archive.deliver_filament_outbox().values()) == 0
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT id FROM filament_delivery_outbox").all() == []

def test_crashed_claim_is_recovered_on_sweep_without_a_job_event(queue, monkeypatch):
    archive, engine = queue
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET state='in_flight',outcome_reason='claim:old',"
                          "attempt_started_at='2000-01-01',upstream_used_before=0 WHERE id='a'")
    assert archive.recover_stale_outbox_claims(include_legacy=False) == 1
    assert sum(archive.deliver_filament_outbox().values()) == 0
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT state FROM filament_delivery_outbox ORDER BY id").scalars().all() == ["outcome_unknown","pending"]


def test_restore_validates_delivery_indexes_and_missing_ledger_is_readopted(tmp_path):
    from sqlalchemy import create_engine
    from core.schema import bootstrap_database
    from modules.system.backup_service import validate_database, BackupValidationError

    path = tmp_path / "restore.db"
    engine = create_engine(f"sqlite:///{path}")
    try:
        assert migration.MIGRATION_ID in bootstrap_database(engine)["applied"]
        validate_database(path)
        with engine.begin() as c:
            c.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
        assert bootstrap_database(engine)["applied"] == [migration.MIGRATION_ID]
        with engine.begin() as c:
            c.exec_driver_sql("DROP INDEX uq_filament_delivery_usage")
        with pytest.raises(BackupValidationError, match="Spoolman delivery queue"):
            validate_database(path)
    finally:
        engine.dispose()


def test_default_reporting_delivers_the_committed_archive_once(archive_case, monkeypatch):
    from core import spoolman_client
    from core.config import settings

    archive, engine = archive_case
    monkeypatch.setattr(settings, "spoolman_url", "http://spoolman.invalid")
    monkeypatch.setattr(spoolman_client, "spoolman_destination_ips", lambda host, port: ["192.0.2.1"])
    monkeypatch.setattr(archive, "_sync_spoolman_consumption", REAL_SYNC)
    received = []

    def receive(session, method, url, **kwargs):
        received.append((method, url, kwargs.get("json")))
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"used_weight": 200}'
        return response

    monkeypatch.setattr(requests.Session, "request", receive)
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE spools SET spoolman_spool_id=42 WHERE id=7099")
    assert archive.create_print_archive(7099, 9, True)
    assert received == []
    assert archive.deliver_filament_outbox()["sent"] == 1
    assert archive.deliver_filament_outbox()["sent"] == 0
    assert received == [("GET", "http://spoolman.invalid/api/v1/spool/42", None),
                        ("PUT", "http://spoolman.invalid/api/v1/spool/42/use", {"use_weight": 40})]


def test_legacy_drain_preserves_released_behavior_and_skips_zero(queue, monkeypatch):
    from modules.inventory import services
    archive, engine = queue
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET legacy=TRUE,grams_used=0 WHERE id='a'")
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET legacy=TRUE,grams_used=3 WHERE id='b'")
    calls = []
    monkeypatch.setattr(services, "get_spoolman_url", lambda: "http://example.invalid")

    def refused(base, remote, grams, **kwargs):
        calls.append((remote, grams))
        raise requests.ConnectionError()

    monkeypatch.setattr(services, "_post_spoolman_usage", refused)
    assert sum(archive.deliver_filament_outbox(include_legacy=False).values()) == 0
    assert archive.deliver_filament_outbox()["pending"] == 1
    assert calls == [(42, 3)]
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT attempts,outcome_reason,next_attempt_at FROM filament_delivery_outbox ORDER BY id").all() == [
            (0, None, None), (1, "connect_failed: ConnectionError", None)]


@pytest.mark.parametrize("status,delay", [(503, 60), (429, 3600), (200, 60)])
def test_read_failure_never_puts(queue, monkeypatch, status, delay):
    from core import spoolman_client
    archive, engine = queue
    monkeypatch.setattr(archive, "_sync_spoolman_consumption", REAL_SYNC)
    monkeypatch.setattr(spoolman_client, "spoolman_destination_ips", lambda *a: ["192.0.2.1"])
    calls = []

    def receive(session, method, url, **kw):
        calls.append(method)
        response = requests.Response()
        response.status_code = status
        response.headers["Retry-After"] = "7200"
        response._content = b'{}'
        return response

    monkeypatch.setattr(requests.Session, "request", receive)
    assert archive.deliver_filament_outbox()["pending"] == 1
    assert calls == ["GET"]
    with engine.connect() as c:
        start, due = c.exec_driver_sql("SELECT updated_at,next_attempt_at FROM filament_delivery_outbox WHERE id='a'").one()
        assert (datetime.fromisoformat(str(due)) - datetime.fromisoformat(str(start))).total_seconds() == delay


def test_shutdown_during_put_resolution_is_bounded_and_stops_send(queue, monkeypatch):
    from core import spoolman_client
    from modules.archives.services import start_filament_sweeper
    from time import monotonic
    archive, engine = queue
    monkeypatch.setattr(archive, "_delivery_stop", Event())
    monkeypatch.setattr(archive, "_sync_spoolman_consumption", REAL_SYNC)
    started, release, finished = Event(), Event(), Event()
    calls = []
    original = archive.deliver_filament_outbox

    def drain(**kwargs):
        try:
            return original(**kwargs)
        finally:
            finished.set()

    def resolve(*args):
        if calls:
            started.set()
            assert release.wait(5)
        return ["192.0.2.1"]

    def receive(session, method, url, **kw):
        calls.append(method)
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"used_weight":1}'
        return response

    monkeypatch.setattr(archive, "deliver_filament_outbox", drain)
    monkeypatch.setattr(spoolman_client, "spoolman_destination_ips", resolve)
    monkeypatch.setattr(requests.Session, "request", receive)
    stop = start_filament_sweeper(interval=0.01)
    try:
        assert started.wait(3)
        before = monotonic()
        stop()
        assert monotonic() - before < 2
    finally:
        release.set()
        stop()
    assert finished.wait(2)
    assert calls == ["GET"]


def test_restore_holds_old_and_new_pending_through_restart(tmp_path, monkeypatch):
    from contextlib import contextmanager
    import sqlite3
    from sqlalchemy import create_engine
    from core.schema import bootstrap_database
    from modules.system import backup_service as backup

    path = tmp_path / "live.db"
    url = "sqlite:///" + str(path)
    engine = create_engine(url)
    bootstrap_database(engine)
    with engine.begin() as c:
        c.exec_driver_sql("""INSERT INTO filament_delivery_outbox
            (id,spool_id,spoolman_spool_id,grams_used,state,legacy,outcome_reason) VALUES
            ('old',1,41,4,'pending',TRUE,'old reason'),('new',2,42,5,'pending',FALSE,NULL)""")
    engine.dispose()
    candidate, _ = backup.create_online_backup(url)
    backup.stage_restore(candidate, url)
    backup.apply_pending_restore(url, pid_file=None)
    bootstrap_database(engine)
    engine.dispose()
    assert backup.finalize_pending_restore(url, pid_file=None)["status"] == "restored"
    bootstrap_database(engine)
    engine.dispose()

    @contextmanager
    def database():
        with sqlite3.connect(path) as db:
            yield db

    monkeypatch.setattr(archive_module, "get_db", database)
    monkeypatch.setattr(archive_module, "get_spoolman_url", lambda **kw: "configured")
    assert sum(archive_module.deliver_filament_outbox().values()) == 0
    with database() as db:
        assert db.execute("SELECT state,legacy_hold,outcome_reason,attempts FROM filament_delivery_outbox ORDER BY id").fetchall() == [
            ("outcome_unknown", 0, "restored from backup", 0), ("pending", 1, "old reason", 0)]


@pytest.fixture
def operator(queue, monkeypatch):
    from core.db import get_db
    from core.dependencies import get_current_user
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session
    from modules.inventory.routes import spoolman
    from modules.archives import services

    archive, engine = queue
    actor = {"role": "admin", "group_id": 1, "id": 3}
    wakes = []
    monkeypatch.setattr(services, "retry_filament_deliveries", lambda: wakes.append(True))
    monkeypatch.setattr(spoolman, "get_spoolman_url", lambda db: "http://example.invalid")
    monkeypatch.setattr(spoolman, "usage_request", lambda base, remote: (Outcome("sent"), 82.5))
    with engine.begin() as c:
        c.exec_driver_sql("""UPDATE filament_delivery_outbox SET state='outcome_unknown',
            upstream_used_before=78.5,attempts=1,outcome_reason='HTTP 503' WHERE id='a'""")
        c.exec_driver_sql("""INSERT INTO filament_delivery_outbox(id,spool_id,spoolman_spool_id,grams_used,state,spool_birth_nonce)
            VALUES ('other',7101,43,5,'failed','bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb')""")

    def database():
        with Session(engine) as db:
            yield db

    app = FastAPI()
    app.include_router(spoolman.router)
    app.dependency_overrides[get_current_user] = lambda: actor
    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        yield client, actor, engine, wakes


def test_counts_evidence_permissions_and_order(operator):
    client, actor, engine, wakes = operator
    url = "/spoolman/deliveries"
    assert client.get(url).json() == {"count": 1, "spools": {"7099": 1}, "can_review_unassigned": False}
    assert client.get(url + "/7101").status_code == 404
    data = client.get(url + "/7099").json()
    assert data["current_used"] == 82.5 and data["can_act"]
    first, second = data["rows"]
    assert first["upstream_used_before"] == 78.5 and first["grams_used"] == 4
    assert first["reason"] == "HTTP 503" and not first["waiting"] and second["waiting"]
    assert "print_job_id" not in first
    assert client.post(url + "/7099/b", json=dict(action="retry", attempts=0, state="pending")).status_code == 409
    body = dict(action="send_again", attempts=1, state="outcome_unknown")
    assert client.post(url + "/7101/other", json=body).status_code == 404
    actor.update(_auth_kind="user_api_token", _token_scopes=["read:spools"])
    assert client.get(url + "/7099").status_code == 200
    assert client.post(url + "/7099/a", json=body).status_code == 403
    actor.update(role="operator", _auth_kind="session_jwt", _token_scopes=[])
    assert client.get(url).json() == {"count": None, "spools": {"7099": 1}, "can_review_unassigned": False}
    assert not client.get(url + "/7099").json()["can_act"]
    assert client.post(url + "/7099/a", json=body).status_code == 403
    assert not wakes


@pytest.mark.parametrize("action,state,legacy", [
    ("send_again", "outcome_unknown", False), ("mark_sent", "outcome_unknown", False),
    ("send_again", "pending", True), ("mark_sent", "pending", True),
    ("set_aside", "failed", False), ("set_aside", "pending", True), ("set_aside", "outcome_unknown", False),
    ("retry", "failed", False), ("retry", "pending", False),
])
def test_operator_resolves_only_reviewed_attempt_and_audits(operator, action, state, legacy):
    import json
    client, actor, engine, wakes = operator
    with engine.begin() as c:
        c.execute(text("""UPDATE filament_delivery_outbox SET state=:state,legacy=:old,legacy_hold=:old,
            next_attempt_at='2099-01-01' WHERE id='a'"""), dict(state=state, old=legacy))
    url = "/spoolman/deliveries/7099/a"
    body = dict(action=action, state=state, attempts=1)
    assert client.post(url, json={**body, "attempts": 0}).status_code == 409
    if legacy:
        assert client.post(url, json={**body, "action": "retry"}).status_code == 409
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    assert wakes == [True]
    with engine.begin() as c:
        result = c.exec_driver_sql("SELECT state,legacy_hold,next_attempt_at FROM filament_delivery_outbox WHERE id='a'").one()
        assert result == ({"mark_sent": "sent", "set_aside": "set_aside"}.get(action, "pending"), False, None)
        details = c.execute(text("SELECT details FROM audit_logs WHERE action=:action"),
                            {"action": "spoolman." + action}).scalar_one()
        if isinstance(details, str):
            details = json.loads(details)
        assert details["actor_id"] == 3 and details["delivery_id"] == "a"
        assert details["previous_state"] == state and details["previous_reason"] == "HTTP 503"
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET attempts=2,state='outcome_unknown' WHERE id='a'")
    assert client.post(url, json=body).status_code == 409


@pytest.fixture
def failed_tag_delivery(operator, queue_db, monkeypatch):
    from core.filament_ledger import create_rfid_spool, record_manual_usage
    from core.print_attempts import sqlalchemy_runner
    from core.spoolman_settings import set_usage_reporting

    monkeypatch.setattr(settings, "spoolman_url", "http://example.invalid")
    set_usage_reporting(queue_db, "all")
    queue_db.flush()
    run = sqlalchemy_runner(queue_db)
    spool_id = create_rfid_spool(run, filament_id=7099, qr_code="tag-roll", tag="tag-1",
                                 tray_uuid=None, color_hex="FFFFFF", color_name="White", org_id=1)
    run("UPDATE spools SET spoolman_spool_id=44,remaining_weight_g=100 WHERE id=:id", {"id": spool_id})
    record_manual_usage(run, spool_id, 5)
    delivery_id, nonce = run("""UPDATE filament_delivery_outbox SET state='failed',attempts=1
        WHERE spool_id=:id RETURNING id,spool_birth_nonce""", {"id": spool_id}).one()
    assert nonce is None
    queue_db.commit()
    return spool_id, delivery_id


def test_tag_delivery_badge_and_assignment(operator, failed_tag_delivery):
    client, actor, engine, wakes = operator
    spool_id, delivery_id = failed_tag_delivery
    url = "/spoolman/deliveries"
    summary = client.get(url).json()
    assert summary["spools"] == {"7099": 1, str(spool_id): 1}
    assert summary["count"] == 2
    actor["group_id"] = None
    assert client.get(url).json()["count"] == 3
    assert client.get(url + "/unassigned").json()["rows"] == []


def test_tag_delivery_list(operator, failed_tag_delivery):
    client, actor, engine, wakes = operator
    spool_id, delivery_id = failed_tag_delivery
    rows = client.get(f"/spoolman/deliveries/{spool_id}").json()["rows"]
    assert [r["id"] for r in rows] == [delivery_id]


def test_tag_delivery_retry(operator, failed_tag_delivery):
    client, actor, engine, wakes = operator
    spool_id, delivery_id = failed_tag_delivery
    response = client.post(f"/spoolman/deliveries/{spool_id}/{delivery_id}",
                           json=dict(action="retry", state="failed", attempts=1))
    assert response.status_code == 200, response.text
    assert wakes == [True]
    with engine.connect() as c:
        assert c.execute(text("SELECT state FROM filament_delivery_outbox WHERE id=:id"),
                         {"id": delivery_id}).scalar_one() == "pending"


@pytest.mark.parametrize("replacement", ["deleted", "different_nonce", "no_nonce"])
def test_failed_delivery_stays_unassigned_after_delete(operator, replacement):
    client, actor, engine, wakes = operator
    with engine.begin() as c:
        c.exec_driver_sql("DELETE FROM spools WHERE id=7101")
        if replacement == "different_nonce":
            _linked_spool(c, 7101, 1, 43, "c" * 32)
        elif replacement == "no_nonce":
            c.exec_driver_sql("""INSERT INTO spools(id,filament_id,org_id,spoolman_spool_id,status)
                VALUES (7101,7099,1,43,'active')""")
    url = "/spoolman/deliveries"
    assert client.get(url).json()["spools"] == {"7099": 1}
    actor["group_id"] = None
    assert [r["id"] for r in client.get(url + "/unassigned").json()["rows"]] == ["other"]


@pytest.mark.parametrize("new_link", [44, None])
def test_delivery_without_nonce_stays_unassigned_after_id_reuse(operator, new_link):
    client, actor, engine, _ = operator
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET spool_birth_nonce=NULL WHERE id='other'")
        c.exec_driver_sql("DELETE FROM spools WHERE id=7101")
        c.execute(text("""INSERT INTO spools(id,filament_id,org_id,spoolman_spool_id,status)
            VALUES (7101,7099,1,:link,'active')"""), {"link": new_link})
    url = "/spoolman/deliveries"
    assert client.get(url).json()["spools"] == {"7099": 1}
    assert client.get(url + "/7101").json()["rows"] == []
    body = dict(action="mark_sent", state="failed", attempts=0)
    assert client.post(url + "/7101/other", json=body).status_code == 404
    actor["group_id"] = None
    assert [r["id"] for r in client.get(url + "/unassigned").json()["rows"]] == ["other"]


def test_orphaned_delivery_does_not_follow_reused_spool_id(operator):
    client, actor, engine, wakes = operator
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET spool_birth_nonce='previous' WHERE id='a'")
    url = "/spoolman/deliveries"
    assert client.get(url).json()["spools"] == {}
    assert [r["id"] for r in client.get(url + "/7099").json()["rows"]] == ["b"]
    assert client.post(url + "/7099/a", json=dict(action="mark_sent", state="outcome_unknown", attempts=1)).status_code == 404


@pytest.mark.parametrize("action,expected", [("send_again", [4, -1]), ("mark_sent", [-1]), ("set_aside", [-1])])
def test_operator_choice_releases_only_the_intended_sends(operator, queue, monkeypatch, action, expected):
    from core import spoolman_client
    from modules.archives import services
    client, actor, engine, wakes = operator
    archive, _ = queue
    monkeypatch.setattr(archive, "_sync_spoolman_consumption", REAL_SYNC)
    monkeypatch.setattr(spoolman_client, "spoolman_destination_ips", lambda *a: ["192.0.2.1"])
    monkeypatch.setattr(services, "retry_filament_deliveries", lambda: archive.deliver_filament_outbox(include_legacy=False))
    puts = []

    def receive(session, method, url, **kwargs):
        if method == "PUT":
            puts.append(kwargs["json"]["use_weight"])
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"used_weight":20}'
        return response

    monkeypatch.setattr(requests.Session, "request", receive)
    assert client.post("/spoolman/deliveries/7099/a", json=dict(action=action, attempts=1, state="outcome_unknown")).status_code == 200
    assert puts == expected
    assert sum(archive.deliver_filament_outbox().values()) == 0
    assert client.get("/spoolman/deliveries").json()["spools"] == {}


@pytest.mark.parametrize("native_engine,zone", [
    ("sqlite", None),
    pytest.param("postgresql", "Asia/Tokyo", marks=pytest.mark.postgresql),
    pytest.param("postgresql", "America/Los_Angeles", marks=pytest.mark.postgresql),
], indirect=["native_engine"])
def test_upgrade_never_assigns_another_organizations_reused_id(native_engine, monkeypatch, zone):
    from fastapi import HTTPException
    from sqlalchemy.orm import Session
    from modules.inventory.routes import spoolman

    monkeypatch.setattr(spoolman, "get_spoolman_url", lambda db: "")
    with native_engine.begin() as c:
        SystemConfig.__table__.create(c)
        if zone:
            c.execute(text("SELECT set_config('TimeZone', :zone, true)"), {"zone": zone})
        c.exec_driver_sql("CREATE TABLE spool_usage(id INTEGER PRIMARY KEY)")
        c.exec_driver_sql("""CREATE TABLE spools(id INTEGER PRIMARY KEY, org_id INTEGER,
            spoolman_spool_id INTEGER, economic_birth_nonce TEXT, created_at TIMESTAMP)""")
        c.exec_driver_sql("INSERT INTO spools VALUES(3,1,41,'original','2025-01-01'),(4,1,42,'retained','2025-12-31 23:59:59')")
        old = migration.LEGACY.outbox
        old.create(c)
        for i, (name, spool, day) in enumerate([("lost", 3, 1), ("tie", 3, 2), ("kept", 4, 1)], 1):
            c.execute(old.insert().values(id=name, print_job_id=i, spool_id=spool, spoolman_spool_id=spool+38,
                                          created_at=datetime(2026, 1, day, tzinfo=timezone.utc), grams_used=5, state="failed"))
        c.exec_driver_sql("DELETE FROM spools WHERE id=3")
        c.exec_driver_sql("INSERT INTO spools VALUES(3,2,41,'replacement','2026-01-02')")
        migration.apply(c)
        migration.validate(c)
        assert c.exec_driver_sql("SELECT id,spool_birth_nonce FROM filament_delivery_outbox ORDER BY id").all() == [
            ("kept", "retained"), ("lost", None), ("tie", None)]
    with Session(native_engine) as db:
        org = dict(id=2, role="admin", group_id=2)
        assert spoolman.delivery_summary(org, db)["count"] == 0
        assert spoolman.spool_deliveries(3, org, db)["rows"] == []
        body = spoolman.DeliveryDecision(action="set_aside", state="failed", attempts=0)
        with pytest.raises(HTTPException) as exc:
            spoolman.decide_delivery(3, "lost", body, org, db)
        assert exc.value.status_code == 404
        rows = spoolman.unassigned_deliveries(dict(role="admin"), db)["rows"]
        assert [r["id"] for r in rows] == ["lost", "tie"]


def test_interruption_during_put_resolution_clears_old_weight_and_prevents_send(queue, monkeypatch):
    from core import spoolman_client
    archive, engine = queue
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET upstream_used_before=44,attempts=1 WHERE id='a'")
    calls = []

    def resolve(*args):
        if calls:
            with engine.begin() as c:
                c.exec_driver_sql("UPDATE filament_delivery_outbox SET attempt_started_at='2000-01-01' WHERE id='a'")
            archive.recover_stale_outbox_claims()
        return ["192.0.2.1"]

    def receive(session, method, url, **kwargs):
        calls.append(method)
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"used_weight":45}'
        return response

    monkeypatch.setattr(spoolman_client, "spoolman_destination_ips", resolve)
    monkeypatch.setattr(requests.Session, "request", receive)
    archive.deliver_filament_outbox(limit=1)
    assert calls == ["GET"]
    with engine.connect() as c:
        assert c.exec_driver_sql("""SELECT state,outcome_reason,attempts,upstream_used_before,server_id
            FROM filament_delivery_outbox WHERE id='a'""").one() == (
            "pending", "not_sent: interrupted before send", 2, None, spoolman_server_id("http://example.invalid"))


def test_legacy_in_flight_had_no_preflight_but_may_have_sent(queue):
    archive, engine = queue
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET legacy=TRUE,state='in_flight' WHERE id='a'")
    assert archive.recover_stale_outbox_claims(include_legacy=False) == 0
    assert archive.recover_stale_outbox_claims() == 1
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT state FROM filament_delivery_outbox WHERE id='a'").scalar_one() == "outcome_unknown"


def test_replaced_spool_with_same_remote_cannot_inherit_a_retry(queue, monkeypatch):
    archive, engine = queue

    def replace(*args):
        with engine.begin() as c:
            c.exec_driver_sql("DELETE FROM spools WHERE id=7099")
            _linked_spool(c, 7099, 2, 42, "c" * 32)
        return Outcome("pending", "not_sent: no connection")

    monkeypatch.setattr(archive, "_sync_spoolman_consumption", replace)
    assert archive.deliver_filament_outbox()["failed"] == 1
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT state,outcome_reason FROM filament_delivery_outbox WHERE id='a'").one() == ("failed", "unlinked")


def test_held_legacy_counts_and_failed_closure_releases_the_next_row(operator):
    client, actor, engine, wakes = operator
    url = "/spoolman/deliveries"
    actor["group_id"] = None
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET state='failed' WHERE id='a'")
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET legacy=TRUE,legacy_hold=TRUE WHERE id='b'")
    assert client.get(url).json()["count"] == 3
    assert client.get(url + "/7099").json()["rows"][1]["waiting"]
    assert client.post(url + "/7099/a", json=dict(action="set_aside", state="failed", attempts=1)).status_code == 200
    first, second = client.get(url + "/7099").json()["rows"]
    assert first["state"] == "set_aside" and first["reason"] == "HTTP 503"
    assert not second["waiting"]
    assert client.get(url).json()["count"] == 2


def test_permanent_delete_lists_unlinked_and_allows_only_platform_resolution(operator, queue_db):
    import asyncio
    from modules.inventory.routes.spool_ops import bulk_update_spools

    client, actor, engine, wakes = operator
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE spools SET status='archived' WHERE id=7099")
    asyncio.run(bulk_update_spools({"spool_ids": [7099], "action": "delete"}, actor, queue_db))
    url = "/spoolman/deliveries"
    orphan = url + "/unassigned"
    body = dict(state="failed", attempts=0, action="set_aside")
    assert client.get(orphan).status_code == 403
    assert client.post(orphan + "/b", json=body).status_code == 403
    assert client.get(url).json()["count"] == 0
    actor["group_id"] = None
    assert client.get(url).json() == {"count": 3, "spools": {"7101": 1}, "can_review_unassigned": True}
    actor.update(_auth_kind="user_api_token", _token_scopes=["read:spools"])
    assert client.post(orphan + "/b", json=body).status_code == 403
    a, b = client.get(orphan).json()["rows"]
    actor.update(_auth_kind="session_jwt", _token_scopes=[])
    assert (a["state"], b["state"], b["reason"], b["spoolman_spool_id"], b["grams_used"]) == (
        "outcome_unknown", "failed", "unlinked", 42, -1)
    assert b["created_at"] and b["waiting"]
    assert client.post(orphan + "/other", json=body).status_code == 404
    for action in ("retry", "send_again"):
        assert client.post(orphan + "/b", json={**body, "action": action}).status_code == 409
    assert client.post(orphan + "/b", json=body).status_code == 200
    assert client.post(orphan + "/a", json=dict(action="mark_sent", state="outcome_unknown", attempts=1)).status_code == 200
    assert [r["state"] for r in client.get(orphan).json()["rows"]] == ["sent", "set_aside"]
    assert client.get(url).json()["count"] == 1


def test_unassigned_resend_needs_original_server_and_sends_without_a_live_link(operator, monkeypatch):
    from core import spoolman_client
    from modules.inventory.routes import spoolman
    client, actor, engine, wakes = operator
    actor["group_id"] = None
    with engine.begin() as c:
        c.exec_driver_sql("DELETE FROM spools WHERE id=7099")
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET state='failed' WHERE id='b'")
    url = "/spoolman/deliveries/unassigned"
    body = dict(state="outcome_unknown", attempts=1, action="send_again")
    monkeypatch.setattr(spoolman, "get_spoolman_url", lambda db: "http://other.invalid")
    assert client.get(url).json()["rows"][0]["different_server"]
    assert client.post(url + "/a", json=body).status_code == 409
    monkeypatch.setattr(spoolman, "get_spoolman_url", lambda db: "HTTP://EXAMPLE.invalid:80/")
    assert client.post(url + "/a", json=body).status_code == 200
    calls = []

    def receive(session, method, url, **kwargs):
        calls.append((method, url, kwargs.get("json")))
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"used_weight":20}'
        return response

    monkeypatch.setattr(spoolman_client, "spoolman_destination_ips", lambda *a: ["192.0.2.1"])
    monkeypatch.setattr(requests.Session, "request", receive)
    assert archive_module.deliver_filament_outbox()["sent"] == 1
    assert calls == [("GET", "http://example.invalid/api/v1/spool/42", None),
                     ("PUT", "http://example.invalid/api/v1/spool/42/use", {"use_weight": 4})]


@pytest.mark.parametrize("state,action,close", [("failed", "retry", "mark_sent"), ("outcome_unknown", "send_again", "set_aside")])
def test_changed_server_forbids_comparison_and_resending(operator, monkeypatch, state, action, close):
    from modules.inventory.routes import spoolman
    client, actor, engine, wakes = operator
    with engine.begin() as c:
        c.execute(text("UPDATE filament_delivery_outbox SET state=:state WHERE id='a'"), {"state": state})
    monkeypatch.setattr(spoolman, "get_spoolman_url", lambda db: "http://example.invalid/another")
    monkeypatch.setattr(spoolman, "usage_request", lambda *a: pytest.fail("must not compare a different server"))
    url = "/spoolman/deliveries/7099"
    data = client.get(url).json()
    assert data["current_used"] is None and data["rows"][0]["different_server"]
    assert "server_id" not in data["rows"][0]
    body = dict(state=state, action=action, attempts=1)
    response = client.post(url + "/a", json=body)
    assert response.status_code == 409 and "different Spoolman server" in response.json()["detail"]
    assert not wakes
    assert client.post(url + "/a", json={**body, "action": close}).status_code == 200


def test_queued_retry_never_changes_servers(queue, monkeypatch):
    archive, engine = queue
    servers = []

    def offline(base, *args):
        servers.append(base)
        return Outcome("pending", "not_sent: no connection")

    monkeypatch.setattr(archive, "_sync_spoolman_consumption", offline)
    assert archive.deliver_filament_outbox()["pending"] == 1
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET next_attempt_at=NULL WHERE id='a'")
    monkeypatch.setattr(archive, "get_spoolman_url", lambda **kw: "http://different.invalid")
    assert sum(archive.deliver_filament_outbox().values()) == 0
    assert servers == ["http://example.invalid"]
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT server_id,state,attempts,outcome_reason FROM filament_delivery_outbox WHERE id='a'").one() == (
            spoolman_server_id(servers[0]), "pending", 1, "not_sent: no connection")


def test_unlinked_spool_keeps_set_aside_history_without_a_badge(operator):
    client, actor, engine, wakes = operator
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE spools SET spoolman_spool_id=NULL WHERE id=7099")
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET state='failed',outcome_reason='unlinked' WHERE id='a'")
    url = "/spoolman/deliveries"
    assert client.post(url + "/7099/a", json=dict(action="set_aside", attempts=1, state="failed")).status_code == 200
    assert client.get(url).json()["spools"] == {"7099": 0}
    assert client.get(url + "/7099").json()["rows"][0]["state"] == "set_aside"


def test_missing_server_evidence_never_authorizes_unassigned_resend(operator):
    client, actor, engine, wakes = operator
    actor["group_id"] = None
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET spool_birth_nonce=NULL,server_id=NULL,legacy=TRUE WHERE id='a'")
    url = "/spoolman/deliveries/unassigned"
    assert not client.get(url).json()["rows"][0]["same_server"]
    body = dict(action="send_again", attempts=1, state="outcome_unknown")
    assert client.post(url + "/a", json=body).status_code == 409
    assert not wakes
    assert client.post(url + "/a", json={**body, "action": "set_aside"}).status_code == 200


@pytest.mark.parametrize("base", ["http://example.invalid", ""])
def test_enqueue_binds_the_transaction_destination_before_first_claim(queue, monkeypatch, base):
    from core.print_attempts import sqlalchemy_runner
    from modules.archives.attempt_accounting import queue_spoolman_deduction

    archive, engine = queue
    monkeypatch.setattr(settings, "spoolman_url", "")
    with engine.begin() as c:
        c.exec_driver_sql("DELETE FROM filament_delivery_outbox")
        if base:
            c.execute(SystemConfig.__table__.insert().values(key="spoolman_url", value=base))
        c.exec_driver_sql("INSERT INTO spool_usage(print_job_id,spool_id,weight_used_g) VALUES(91,7099,3)")
        queue_spoolman_deduction(sqlalchemy_runner(c), 91, dict(spool_id=7099, spoolman_spool_id=42, grams=3))
        if not base:
            assert c.exec_driver_sql("SELECT COUNT(*) FROM filament_delivery_outbox").scalar_one() == 0
            return
        assert c.exec_driver_sql("SELECT server_id FROM filament_delivery_outbox").scalar_one() == spoolman_server_id(base)

    calls = []
    monkeypatch.setattr(archive, "_sync_spoolman_consumption", lambda *args: calls.append(args) or Outcome("sent"))
    monkeypatch.setattr(archive, "get_spoolman_url", lambda **kw: "http://different.invalid")
    assert sum(archive.deliver_filament_outbox().values()) == 0
    assert not calls
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT state,attempts,server_id FROM filament_delivery_outbox").one() == (
            "pending", 0, spoolman_server_id(base))
    monkeypatch.setattr(archive, "get_spoolman_url", lambda **kw: "http://example.invalid")
    assert archive.deliver_filament_outbox()["sent"] == 1
    assert [call[0] for call in calls] == [base]


@pytest.mark.parametrize("legacy", [False, True])
def test_upstream_order_is_per_server_but_local_order_survives_a_change(operator, monkeypatch, legacy):
    from modules.inventory import services

    client, actor, engine, _ = operator
    url = "/spoolman/deliveries/7099"
    calls = []
    monkeypatch.setattr(services, "deliver_spoolman_usage", lambda *a, **kw: pytest.fail("wrong server"))
    monkeypatch.setattr(archive_module, "_sync_spoolman_consumption", lambda *args: calls.append(args) or Outcome("sent"))
    with engine.begin() as c:
        c.execute(text("UPDATE filament_delivery_outbox SET state='pending',legacy=:legacy,server_id=:server WHERE id='a'"),
                  {"legacy": legacy, "server": spoolman_server_id("http://old.invalid")})
    first, second = client.get(url).json()["rows"]
    assert first["different_server"] and second["waiting"]
    assert client.get("/spoolman/deliveries").json()["spools"] == {"7099": 1}
    assert client.post(url + "/a", json=dict(action="send_again" if legacy else "retry",
                                            state="pending", attempts=1)).status_code == 409
    assert sum(archive_module.deliver_filament_outbox().values()) == 0
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET spool_birth_nonce='previous' WHERE id='a'")
    assert not client.get(url).json()["rows"][0]["waiting"]
    assert archive_module.deliver_filament_outbox(limit=1)["sent"] == 1
    assert [call[2] for call in calls] == [-1]
    with engine.begin() as c:
        c.execute(text("UPDATE filament_delivery_outbox SET state='pending',server_id=:server WHERE id IN ('a','b')"),
                  {"server": spoolman_server_id("http://example.invalid")})
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET state='failed' WHERE id='a'")
    assert client.get(url).json()["rows"][0]["waiting"]
    assert sum(archive_module.deliver_filament_outbox().values()) == 0


@pytest.mark.parametrize("action,close", [("send_again", "mark_sent"), ("retry", "set_aside")])
def test_legacy_without_destination_never_acquires_one(operator, monkeypatch, action, close):
    from modules.inventory import services
    from modules.inventory.routes import spoolman

    client, _, engine, wakes = operator
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET state='pending',legacy=TRUE,server_id=NULL WHERE id='a'")
    monkeypatch.setattr(services, "deliver_spoolman_usage", lambda *a, **kw: pytest.fail("unexpected legacy PUT"))
    monkeypatch.setattr(spoolman, "usage_request", lambda *a: pytest.fail("unexpected GET"))
    assert sum(archive_module.deliver_filament_outbox().values()) == 0
    url = "/spoolman/deliveries/7099"
    data = client.get(url).json()
    assert data["server_configured"] and not data["rows"][0]["same_server"]
    body = dict(action=action, attempts=1, state="pending")
    response = client.post(url + "/a", json=body)
    assert response.status_code == 409 and "original Spoolman server" in response.json()["detail"]
    assert not wakes
    assert client.post(url + "/a", json={**body, "action": close}).status_code == 200
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT server_id FROM filament_delivery_outbox WHERE id='a'").scalar_one() is None


@pytest.mark.parametrize("status,expected", [(200, "sent"), (404, "failed"), (403, "failed"), (503, "outcome_unknown")])
def test_orphan_resend_survives_backoff_until_a_definitive_result(operator, monkeypatch, status, expected):
    from core import spoolman_client

    client, actor, engine, _ = operator
    actor["group_id"] = None
    with engine.begin() as c:
        c.exec_driver_sql("DELETE FROM spools WHERE id=7099")
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET state='failed' WHERE id='b'")
    body = dict(action="send_again", attempts=1, state="outcome_unknown")
    assert client.post("/spoolman/deliveries/unassigned/a", json=body).status_code == 200
    calls = []

    def receive(session, method, url, **kwargs):
        calls.append(method)
        response = requests.Response()
        response.status_code = 200 if method == "GET" else (429 if len(calls) == 2 else status)
        response._content = b'{"used_weight":20}'
        return response

    monkeypatch.setattr(spoolman_client, "spoolman_destination_ips", lambda *args: ["192.0.2.1"])
    monkeypatch.setattr(requests.Session, "request", receive)
    assert archive_module.deliver_filament_outbox()["pending"] == 1
    assert sum(archive_module.deliver_filament_outbox().values()) == 0
    with engine.begin() as c:
        assert c.exec_driver_sql("""SELECT state,orphan_resend,outcome_reason,next_attempt_at>CURRENT_TIMESTAMP
            FROM filament_delivery_outbox WHERE id='a'""").one() == ("pending", True, "not_sent: busy", True)
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET next_attempt_at=CURRENT_TIMESTAMP WHERE id='a'")
    assert archive_module.deliver_filament_outbox()[expected] == 1
    assert sum(archive_module.deliver_filament_outbox().values()) == 0
    assert calls == ["GET", "PUT", "GET", "PUT"]


def test_no_server_distinguishes_pending_from_reviewable_deliveries(operator, monkeypatch):
    from modules.inventory.routes import spoolman

    client, actor, engine, _ = operator
    monkeypatch.setattr(spoolman, "get_spoolman_url", lambda db: "")
    monkeypatch.setattr(spoolman, "usage_request", lambda *a: pytest.fail("unexpected GET"))
    url = "/spoolman/deliveries/7099"
    data = client.get(url).json()
    assert not data["server_configured"] and data["current_used"] is None
    assert all(not row["different_server"] and not row["same_server"] for row in data["rows"])
    pending = dict(attempts=0, state="pending")
    for action in ("mark_sent", "set_aside", "retry"):
        result = client.post(url + "/b", json={**pending, "action": action})
        assert result.status_code == 409
        if action == "retry":
            assert result.json()["detail"] == "Set the Spoolman URL in Settings first."
    assert client.post(url + "/a", json=dict(action="mark_sent", attempts=1, state="outcome_unknown")).status_code == 200
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET legacy=TRUE,legacy_hold=TRUE WHERE id='b'")
    assert client.post(url + "/b", json={**pending, "action": "set_aside"}).status_code == 200
    actor["group_id"] = None
    assert not client.get("/spoolman/deliveries/unassigned").json()["server_configured"]
    assert client.post("/spoolman/deliveries/7101/other", json=dict(action="mark_sent", attempts=0, state="failed")).status_code == 200
