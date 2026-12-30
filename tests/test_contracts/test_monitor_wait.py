"""Supervised monitors stay small until their first matching printer appears."""
import importlib
import logging
import os
from pathlib import Path
import select
import signal
import subprocess
import sys

import pytest
from sqlalchemy import event, text
from sqlalchemy.pool import NullPool

from core import database_config, job_timeline, monitor_printers
from core.monitor_wait import wait_for_printer
from tests.test_contracts.test_post027_migration_040 import engine

ROOT = Path(__file__).resolve().parents[2]
TYPES = ("prusalink", "octoprint", "ultimaker", "raise3d", "elegoo_cc2", "elegoo", "anycubic_lan")
SIGNALS = (signal.SIGTERM, signal.SIGINT)


def current_handlers():
    return {sig: signal.getsignal(sig) for sig in SIGNALS}


def assert_clean_exit_handlers():
    for sig, handler in current_handlers().items():
        with pytest.raises(SystemExit) as stopped:
            handler(sig, None)
        assert stopped.value.code == 0


@pytest.fixture
def waiting(engine, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", str(engine.url))
    monkeypatch.delenv("ODIN_MONITOR_WAIT", raising=False)
    monkeypatch.delenv("ODIN_LICENSE_FLEET_LOCK_ENABLED", raising=False)
    monkeypatch.setattr(sys, "argv", ["monitor"])
    handlers = current_handlers()
    yield engine
    for sig, handler in handlers.items():
        signal.signal(sig, handler)
    job_timeline.shutdown()


def add_printer(engine, kind):
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO printers(id,name,api_type,api_host,is_active) "
                          "VALUES(5,'ready',:kind,'host',TRUE)"), {"kind": kind})


@pytest.mark.parametrize("kind", TYPES)
def test_wait_and_monitor_select_the_same_printers(waiting, kind, monkeypatch, caplog):
    monitor = getattr(monitor_printers, kind.upper())
    module = importlib.import_module(f"modules.printers.monitors.{kind}_monitor")
    monkeypatch.setattr(module, "engine", waiting)
    role = "monitor-" + kind.replace("_", "-")
    monkeypatch.setenv("ODIN_DB_ROLE", role)
    with waiting.begin() as conn:
        conn.execute(text("""INSERT INTO printers(id,name,api_type,api_host,is_active) VALUES
            (1,'wrong','moonraker','host',TRUE), (2,'off',:kind,'host',FALSE),
            (3,'unknown',:kind,'host',NULL), (4,'missing',:kind,NULL,TRUE)"""), {"kind": kind})

    def inventory():
        if kind == "elegoo_cc2":
            return set(module.inventory())
        return {row["id"] for row in module._rows()}

    # Only track the poll engine. The writer has its own short-lived connections.
    create = database_config.create_database_engine
    connections = []

    def track(url, **kwargs):
        db = create(url, **kwargs)
        if not connections:
            assert kwargs["role"] == role and isinstance(db.pool, NullPool)
            event.listen(db, "connect", lambda *_: connections.append("open"))
            event.listen(db, "close", lambda *_: connections.append("close"))
        return db

    monkeypatch.setattr(database_config, "create_database_engine", track)
    elapsed = 0

    def sleep(seconds):
        nonlocal elapsed
        assert seconds == 10 and elapsed < 20
        elapsed += seconds
        assert connections == ["open", "close"] * (elapsed // 10)
        assert inventory() == set()
        if elapsed == 20:
            add_printer(waiting, kind)

    caplog.set_level(logging.INFO, logger="core.monitor_wait")
    wait_for_printer(monitor, clock=lambda: elapsed, sleep=sleep)
    assert_clean_exit_handlers()
    assert elapsed == 20
    assert connections == ["open", "close"] * 3
    with waiting.connect() as conn:
        expected = set(conn.scalars(text("SELECT id FROM (" + monitor.rows + ") AS owned")))
    assert inventory() == expected == {5}
    assert [r.message for r in caplog.records if r.name == "core.monitor_wait"] == [
        f"Waiting for the first {monitor.brand} printer.",
        f"Found a {monitor.brand} printer. Starting the monitor.",
    ]


@pytest.mark.parametrize("case", ["disabled", "no_url", "locked", "discover"])
def test_bypass_never_opens_database(waiting, monkeypatch, case):
    if case == "disabled":
        monkeypatch.setenv("ODIN_MONITOR_WAIT", "0")
    elif case == "no_url":
        monkeypatch.delenv("DATABASE_URL")
    elif case == "locked":
        monkeypatch.setenv("ODIN_LICENSE_FLEET_LOCK_ENABLED", "YeS")
    else:
        monkeypatch.setattr(sys, "argv", ["monitor", "--discover"])
    monkeypatch.setattr(database_config, "create_database_engine", lambda *a, **kw: pytest.fail("opened DB"))
    before = current_handlers()
    wait_for_printer(monitor_printers.ELEGOO)
    assert current_handlers() == before


def test_existing_printer_starts_immediately(waiting, caplog):
    add_printer(waiting, "prusalink")
    caplog.set_level(logging.INFO, logger="core.monitor_wait")
    before = current_handlers()
    wait_for_printer(monitor_printers.PRUSALINK, sleep=lambda _: pytest.fail("slept"))
    assert current_handlers() == before
    assert not [r for r in caplog.records if r.name == "core.monitor_wait"]
    with waiting.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM timeline_writer_state")) == 0


@pytest.mark.parametrize("during_wait", [False, True])
def test_database_error_starts_normally_with_one_warning(waiting, caplog, during_wait):
    def remove_table():
        with waiting.begin() as conn:
            conn.execute(text("ALTER TABLE printers RENAME TO unavailable"))

    if not during_wait:
        remove_table()
    before = current_handlers()
    wait_for_printer(monitor_printers.PRUSALINK, sleep=lambda _: remove_table())
    # The waiting line is INFO: it is captured only when an earlier test left the root logger at INFO.
    assert [r.levelname for r in caplog.records if r.name == "core.monitor_wait" and r.levelno > logging.INFO] == ["WARNING"]
    if during_wait:
        assert_clean_exit_handlers()
    else:
        assert current_handlers() == before


def test_failed_timeline_registration_does_not_leave_monitor_waiting(waiting, monkeypatch, caplog):
    monkeypatch.setattr(job_timeline, "start", lambda *a, **kw: None)
    before = current_handlers()
    wait_for_printer(monitor_printers.PRUSALINK, sleep=lambda _: pytest.fail("slept"))
    assert current_handlers() == before
    assert [r.levelname for r in caplog.records if r.name == "core.monitor_wait"] == ["WARNING"]


def test_stop_during_registration_allows_start_to_finish(waiting, monkeypatch):
    start = job_timeline.start
    before = current_handlers()
    at_start = {}
    registered = []

    def register(*args, **kwargs):
        at_start.update(current_handlers())
        at_start[signal.SIGTERM](signal.SIGTERM, None)
        writer = start(*args, **kwargs)
        registered.append(writer)
        return writer

    monkeypatch.setattr(job_timeline, "start", register)
    with pytest.raises(SystemExit) as stopped:
        wait_for_printer(monitor_printers.PRUSALINK, sleep=lambda _: pytest.fail("slept"))
    assert stopped.value.code == 0
    assert registered[0].last_heartbeat
    assert all(at_start[sig] != before[sig] for sig in SIGNALS)
    assert at_start == current_handlers()
    assert_clean_exit_handlers()


def test_wait_supersedes_crash_and_full_start_keeps_the_writer(waiting, monkeypatch):
    with waiting.begin() as conn:
        conn.execute(text("""INSERT INTO timeline_writer_state
            (process_id,started_at,clean_shutdown,last_drained_at,printer_ids) VALUES
            ('prusalink_monitor:old','2026-01-01',0,'2026-01-02','[]'),
            ('mqtt_monitor:other','2026-01-01',1,'2026-01-06','[9]')"""))

    def complete():
        with waiting.connect() as conn:
            return job_timeline.history_complete(conn, 9, "2026-01-04", "2026-01-05")

    assert not complete()
    # The unrelated printer's print falls between registration and the first drain.
    times = iter(["2026-01-03", "2026-01-06"])
    monkeypatch.setattr(job_timeline, "now", lambda: job_timeline.utc(next(times, "2026-01-07")))
    successor = None

    def sleep(seconds):
        nonlocal successor
        assert complete()
        with waiting.connect() as conn:
            successor = conn.scalar(text("SELECT process_id FROM timeline_writer_state "
                                         "WHERE process_id LIKE 'prusalink_monitor:%' AND process_id != 'prusalink_monitor:old'"))
        add_printer(waiting, "prusalink")

    wait_for_printer(monitor_printers.PRUSALINK, sleep=sleep)
    assert successor and job_timeline.start("prusalink_monitor").process_id == successor
    assert complete()
    with waiting.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM timeline_writer_state WHERE clean_shutdown=0")) == 2


@pytest.mark.parametrize("kind,stop,after_match", [
    *((kind, signal.SIGTERM, False) for kind in TYPES),
    ("elegoo", signal.SIGINT, False),
    ("prusalink", signal.SIGTERM, True),
])
def test_supervised_wait_imports_and_clean_exit(waiting, kind, stop, after_match):
    name = kind + "_monitor"
    probe = ROOT / "tests/fixtures/monitor_wait"
    # Preserve the interpreter's installed packages when the probe replaces
    # a distribution's sitecustomize (notably Homebrew's).
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(probe), *sys.path]),
               ODIN_DB_ROLE="monitor-" + kind.replace("_", "-"))
    with subprocess.Popen([sys.executable, "-m", f"modules.printers.monitors.{name}"],
                          cwd=ROOT / "backend", env=env, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        try:
            assert select.select([child.stderr], [], [], 15)[0]
            assert "Waiting for the first" in child.stderr.readline()
            child.send_signal(signal.SIGUSR1)
            assert select.select([child.stdout], [], [], 30)[0]
            loaded = set(child.stdout.readline().split())
            product = sorted(m for m in loaded if m.startswith(("core.", "modules.")))
            print(f"{name} waiting with {len(loaded)} modules including {product}")
            assert {"core.job_timeline", "core.database_config", "core.monitor_wait"} <= loaded
            assert loaded.isdisjoint({"core.db", "core.base", "fastapi", "core.license_lock",
                                      "core.schema.bootstrap", "core.printer_presence",
                                      "modules.printers.monitors.live_state", "modules.printers.firmware",
                                      "modules.printers.adapters", "modules.printers.monitors.elegoo_monitor"})
            if after_match:
                add_printer(waiting, kind)
                assert select.select([child.stderr], [], [], 15)[0]
                assert "Found a PrusaLink printer" in child.stderr.readline()
            child.send_signal(stop)
            assert child.wait(timeout=30) == 0
        finally:
            if child.poll() is None:
                child.kill()
    with waiting.connect() as conn:
        pid, clean = conn.execute(text("SELECT process_id,clean_shutdown FROM timeline_writer_state")).one()
    assert pid.startswith(name + ":") and clean == 1
