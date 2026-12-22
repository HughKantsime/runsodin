"""Delay loading a supervised monitor until it has a printer to watch."""
import logging
import os
import signal
import sys
import time

from core.monitor_printers import ELEGOO, Monitor

log = logging.getLogger(__name__)


def wait_for_printer(monitor: Monitor, *, clock=time.monotonic, sleep=time.sleep):
    url = os.getenv("DATABASE_URL")
    if (not url or os.getenv("ODIN_MONITOR_WAIT") == "0"
            or os.getenv("ODIN_LICENSE_FLEET_LOCK_ENABLED", "").lower() in {"1", "true", "yes", "on"}
            or (monitor == ELEGOO and "--discover" in sys.argv)):
        return

    registering = False
    stop_requested = False

    def stop(signum, frame):
        nonlocal stop_requested
        if registering:
            # start() commits the row before registering its exit hook.
            stop_requested = True
            return
        # Normal interpreter exit runs the timeline writer's registered close.
        raise SystemExit(0)

    previous = {}
    try:
        from sqlalchemy import text
        from sqlalchemy.pool import NullPool
        from core import job_timeline
        from core.database_config import create_database_engine

        engine = create_database_engine(url, role=os.getenv("ODIN_DB_ROLE", "api"), poolclass=NullPool)
        query = text("SELECT 1 FROM printers WHERE " + monitor.where + " LIMIT 1")

        def has_printer():
            with engine.connect() as conn:
                return conn.scalar(query) is not None

        checked_at = clock()
        if has_printer():
            return

        for sig in (signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, stop)
        registering = True
        try:
            # Supply the resolved URL to avoid core.db. Full startup reuses this writer.
            writer = job_timeline.start(monitor.name, url=engine.url)
            if writer is None or not writer.last_heartbeat:
                raise RuntimeError("Timeline registration failed")
            # Keep stop installed through imports until the monitor takes over.
            previous.clear()
        finally:
            registering = False
            if stop_requested:
                raise SystemExit(0)

        log.info("Waiting for the first %s printer.", monitor.brand)
        while True:
            sleep(max(0, checked_at + 10 - clock()))
            checked_at = clock()
            if has_printer():
                log.info("Found a %s printer. Starting the monitor.", monitor.brand)
                return
    except Exception as exc:
        log.warning("Could not check for %s printers (%s). Starting the monitor as usual.",
                    monitor.brand, type(exc).__name__)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
