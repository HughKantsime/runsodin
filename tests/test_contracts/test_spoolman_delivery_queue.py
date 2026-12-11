"""Real migration, claim, retry and unlink transactions. Only the provider is substituted."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from importlib import import_module
from threading import Event

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.test_contracts.test_archive_persistence_accounting_behavior import archive_case, review_db
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.090_spoolman_delivery")


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_preserves_existing_delivery_and_signed_usage(native_engine):
    old = migration.LEGACY.outbox
    with native_engine.begin() as c:
        if c.dialect.name == "sqlite":
            c.exec_driver_sql("PRAGMA foreign_keys=ON")
        c.exec_driver_sql("CREATE TABLE spool_usage(id INTEGER PRIMARY KEY)")
        c.exec_driver_sql("INSERT INTO spool_usage VALUES(77)")
        c.exec_driver_sql("CREATE TABLE spools(id INTEGER PRIMARY KEY,spoolman_spool_id INTEGER)")
        old.create(c)
        c.execute(old.insert().values(id="existing", print_job_id=19, spool_id=3, spoolman_spool_id=41,
                                      grams_used=1.25, state="outcome_unknown", outcome_reason="interrupted_in_flight"))
        before = tuple(c.execute(old.select()).one())
        c.execute(old.insert(), [dict(id=name, print_job_id=i, spool_id=3, spoolman_spool_id=41,
            grams_used=2, state="pending", outcome_reason=reason) for i, (name, reason) in enumerate([
                ("old-reset", "connect_failed: ConnectionError"), ("old-link", None)], 20)])
        migration.apply(c)
        migration.validate(c)
        migration.apply(c)
        assert tuple(c.execute(old.select().where(old.c.id=="existing")).one()) == before
        assert c.exec_driver_sql("SELECT usage_id,attempts,next_attempt_at FROM filament_delivery_outbox WHERE id='existing'").one() == (None,0,None)
        assert c.exec_driver_sql("SELECT id,state FROM filament_delivery_outbox WHERE id LIKE 'old-%' ORDER BY id").all() == [
            ("old-link", "failed"), ("old-reset", "outcome_unknown")]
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


@pytest.fixture
def queue(archive_case, monkeypatch):
    archive, engine = archive_case
    monkeypatch.setattr(archive, "get_spoolman_url", lambda **kw: "configured")
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE spools SET spoolman_spool_id=42 WHERE id=7099")
        c.exec_driver_sql("INSERT INTO filament_delivery_outbox(id,spool_id,spoolman_spool_id,grams_used,state) "
                          "VALUES ('a',7099,42,4,'pending'),('b',7099,42,-1,'pending')")
    return archive, engine


def test_day_offline_capped_backoff_and_signed_order(queue, monkeypatch):
    archive, engine = queue
    calls = []
    offline = True

    def deliver(remote, grams):
        calls.append((remote, grams))
        return ("pending", "connection refused") if offline else ("sent", None)

    monkeypatch.setattr(archive, "_sync_spoolman_consumption", deliver)
    elapsed = 0
    attempt = 0
    while elapsed < 24 * 60:
        attempt += 1
        assert archive.deliver_filament_outbox()["pending"] == 1
        assert archive.deliver_filament_outbox()["pending"] == 0
        with engine.begin() as c:
            started, due, tries = c.exec_driver_sql("SELECT updated_at,next_attempt_at,attempts FROM filament_delivery_outbox WHERE id='a'").one()
            delay = (datetime.fromisoformat(due) - datetime.fromisoformat(started)).total_seconds() / 60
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

    def deliver(remote, grams):
        calls.append(grams)
        started.set()
        assert release.wait(5)
        return "sent", None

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


def test_unlink_cancels_pending_in_same_transaction(queue, review_db):
    from modules.inventory.routes.spools import SpoolUpdate, update_spool
    archive, engine = queue
    update_spool(7099, SpoolUpdate(spoolman_spool_id=None),
                 current_user={"id": 3, "role": "admin", "group_id": 1}, db=review_db)
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT state,outcome_reason FROM filament_delivery_outbox").all() == [("failed","unlinked")]*2
    assert archive.deliver_filament_outbox()["sent"] == 0


def test_unlink_during_safe_connection_failure_cannot_resurrect_a_retry(queue, review_db, monkeypatch):
    from modules.inventory.routes.spools import SpoolUpdate, update_spool
    archive, engine = queue

    def disconnect(*args):
        update_spool(7099, SpoolUpdate(spoolman_spool_id=None),
                     current_user={"id": 3, "role": "admin", "group_id": 1}, db=review_db)
        return "pending", "connection refused"

    monkeypatch.setattr(archive, "_sync_spoolman_consumption", disconnect)
    assert archive.deliver_filament_outbox()["failed"] == 1
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT state,outcome_reason FROM filament_delivery_outbox").all() == [("failed","unlinked")]*2


def test_ambiguous_transport_and_missing_spool_are_never_auto_retried(queue, monkeypatch):
    import requests
    from modules.inventory import services
    archive, engine = queue
    monkeypatch.setattr(services, "get_spoolman_url", lambda: "configured")

    def send_with_404(base, spool, grams):
        if grams == 4:
            raise requests.ConnectionError("peer reset after reading request")
        response = requests.Response()
        response.status_code = 404
        return response

    monkeypatch.setattr(services, "_post_spoolman_usage", send_with_404)
    monkeypatch.setattr(archive, "_sync_spoolman_consumption", services.deliver_spoolman_usage)
    counts = archive.deliver_filament_outbox()
    assert counts["outcome_unknown"] == counts["failed"] == 1
    assert sum(archive.deliver_filament_outbox().values()) == 0
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT outcome_reason FROM filament_delivery_outbox WHERE id='b'").scalar_one() == "spool missing in Spoolman"


def test_legacy_manual_changes_and_ams_never_enqueue(archive_case, review_db, monkeypatch):
    from core import filament_ledger
    from core.config import settings
    from core.print_attempts import sqlalchemy_runner
    archive, engine = archive_case
    monkeypatch.setattr(settings, "spoolman_url", "http://configured.invalid")
    run = sqlalchemy_runner(review_db)
    review_db.execute(text("UPDATE spools SET spoolman_spool_id=42 WHERE id=7099"))
    filament_ledger.record_manual_usage(run, 7099, 3)
    filament_ledger.record_weighed_spool(run, 7099, 990)
    filament_ledger.record_balance_edit(run, 7099, 995)
    filament_ledger.record_ams_measurement(run, 7099, 950, 9)
    review_db.commit()
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT id FROM filament_delivery_outbox").all() == []

def test_crashed_claim_is_recovered_on_sweep_without_a_job_event(queue, monkeypatch):
    import asyncio
    from modules.archives.services import run_filament_sweeper

    archive, engine = queue
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE filament_delivery_outbox SET state='in_flight',outcome_reason='claim:old',"
                          "attempt_started_at='2000-01-01' WHERE id='a'")
    sent = []
    stop = Event()

    def deliver(remote, grams):
        sent.append(grams)
        stop.set()
        return "sent", None

    monkeypatch.setattr(archive, "_sync_spoolman_consumption", deliver)
    asyncio.run(asyncio.wait_for(run_filament_sweeper(stop_event=stop, interval=0), timeout=5))
    assert sent == [-1]
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT state FROM filament_delivery_outbox ORDER BY id").scalars().all() == ["outcome_unknown","sent"]
    assert sum(archive.deliver_filament_outbox().values()) == 0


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


@pytest.mark.parametrize("error,expected_state", [("refused", "pending"), ("reset", "outcome_unknown")])
def test_wrapped_requests_connection_error_requires_preconnect_evidence(monkeypatch, error, expected_state):
    import requests
    from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError
    from modules.inventory import services

    reason = NewConnectionError(None, "connection refused") if error == "refused" else ProtocolError("connection reset")

    def send(*args):
        raise requests.ConnectionError(MaxRetryError(None, "/use", reason))

    monkeypatch.setattr(services, "_post_spoolman_usage", send)
    monkeypatch.setattr(services, "get_spoolman_url", lambda: "configured")
    assert services.deliver_spoolman_usage(42, 2)[0] == expected_state


def test_default_reporting_delivers_the_committed_archive_once(archive_case, monkeypatch):
    import requests
    from core import spoolman_client
    from core.config import settings
    from modules.inventory.services import deliver_spoolman_usage

    archive, engine = archive_case
    monkeypatch.setattr(settings, "spoolman_url", "http://spoolman.invalid")
    monkeypatch.setattr(spoolman_client, "spoolman_destination_ips", lambda host, port: ["192.0.2.1"])
    monkeypatch.setattr(archive, "_sync_spoolman_consumption", deliver_spoolman_usage)
    received = []

    def receive(session, method, url, **kwargs):
        received.append((method, url, kwargs["json"]))
        response = requests.Response()
        response.status_code = 200
        return response

    monkeypatch.setattr(requests.Session, "request", receive)
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE spools SET spoolman_spool_id=42 WHERE id=7099")
    assert archive.create_print_archive(7099, 9, True)
    assert received == []
    assert archive.deliver_filament_outbox()["sent"] == 1
    assert archive.deliver_filament_outbox()["sent"] == 0
    assert received == [("PUT", "http://spoolman.invalid/api/v1/spool/42/use", {"use_weight": 40})]


def test_unexpected_legacy_zero_stops_upgrade_with_history_intact(tmp_path):
    from sqlalchemy import create_engine, inspect
    from core.schema.migrator import MigrationError

    engine = create_engine(f"sqlite:///{tmp_path / 'zero.db'}")
    old = migration.LEGACY.outbox
    try:
        with engine.begin() as c:
            old.create(c)
            c.execute(old.insert().values(id="zero", print_job_id=1, spool_id=2, spoolman_spool_id=3,
                                          grams_used=0, state="sent"))
        with pytest.raises(MigrationError, match="zero-gram"), engine.begin() as c:
            migration.apply(c)
        with engine.connect() as c:
            assert c.execute(old.select()).one().grams_used == 0
            assert "usage_id" not in {col["name"] for col in inspect(c).get_columns(migration.TABLE)}
    finally:
        engine.dispose()
