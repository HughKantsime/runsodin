"""Contract tests for modules.notifications.job_events.on_print_name_learned."""
import pytest
from sqlalchemy import text

from core import db as core_db, db_utils as core_db_utils
from modules.notifications import event_dispatcher, job_events
from modules.notifications.services import monitor_events
from tests.test_contracts.test_bambu_slot_count_and_bed import (
    both_databases, pg_review_db, pg_server, review_db, sqlite_review_db,
)


@pytest.fixture
def env(review_db, monkeypatch):
    engine = review_db.get_bind()
    monkeypatch.setattr(core_db, "engine", engine)
    monkeypatch.setattr(core_db_utils, "engine", engine)
    monkeypatch.setattr(job_events, "_active_print_jobs", {})
    review_db.execute(text(
        "INSERT INTO printers (id, name, api_type, is_active, org_id) "
        "VALUES (9, 'Shop Printer', 'elegoo_cc2', TRUE, 1) "
        "ON CONFLICT(id) DO NOTHING"
    ))
    review_db.execute(text("UPDATE printers SET name='Shop Printer', api_type='elegoo_cc2' WHERE id=9"))
    review_db.commit()
    return review_db


def test_helper_is_exported_through_monitor_events():
    assert hasattr(job_events, "on_print_name_learned")
    assert event_dispatcher.on_print_name_learned is job_events.on_print_name_learned
    assert monitor_events().on_print_name_learned is job_events.on_print_name_learned


def test_renames_unknown_running_row_once_and_preserves_printer_name_snapshot(env):
    job_events.on_print_start(9, "Unknown", 100, physical_job_id="cc2_job-1")
    before = env.execute(
        text("SELECT id, job_name, filename, printer_name FROM print_jobs WHERE printer_id=9")
    ).one()
    assert before[1:] == ("Unknown", "Unknown", "Shop Printer")

    assert job_events.on_print_name_learned(9, "cc2_job-1", "  bracket.gcode  ") is True
    after = env.execute(
        text("SELECT job_name, filename, printer_name FROM print_jobs WHERE id=:id"),
        {"id": before[0]},
    ).one()
    assert after == ("bracket.gcode", "bracket.gcode", "Shop Printer")

    # Calling again with another name is a no-op.
    assert job_events.on_print_name_learned(9, "cc2_job-1", "other.gcode") is False
    still = env.execute(
        text("SELECT job_name, filename, printer_name FROM print_jobs WHERE id=:id"),
        {"id": before[0]},
    ).one()
    assert still == ("bracket.gcode", "bracket.gcode", "Shop Printer")


def test_renames_null_job_name_when_single_running_row_without_physical_id(env):
    job_events.on_print_start(9, "Unknown", 50)
    env.execute(text("UPDATE print_jobs SET job_name=NULL, filename=NULL WHERE printer_id=9"))
    env.commit()

    assert job_events.on_print_name_learned(9, None, "cover.gcode") is True
    assert env.execute(
        text("SELECT job_name, filename FROM print_jobs WHERE printer_id=9")
    ).one() == ("cover.gcode", "cover.gcode")


@pytest.mark.parametrize("bad_name", ["", "   ", "\t\n", "Unknown", None, 123])
def test_ignores_empty_unknown_or_non_string_filenames(env, bad_name):
    job_events.on_print_start(9, "Unknown", 50, physical_job_id="cc2_job-2")
    assert job_events.on_print_name_learned(9, "cc2_job-2", bad_name) is False
    assert env.execute(
        text("SELECT job_name FROM print_jobs WHERE printer_id=9")
    ).scalar_one() == "Unknown"


def test_does_not_touch_finished_row_or_mismatched_physical_job_id(env):
    job_events.on_print_start(9, "Unknown", 50, physical_job_id="cc2_job-a")
    assert job_events.on_print_name_learned(9, "cc2_job-b", "wrong.gcode") is False
    assert env.execute(
        text("SELECT job_name FROM print_jobs WHERE printer_id=9")
    ).scalar_one() == "Unknown"

    env.execute(text("UPDATE print_jobs SET status='completed' WHERE printer_id=9"))
    env.commit()
    assert job_events.on_print_name_learned(9, "cc2_job-a", "late.gcode") is False
    assert job_events.on_print_name_learned(9, None, "late.gcode") is False
    assert env.execute(
        text("SELECT job_name FROM print_jobs WHERE printer_id=9")
    ).scalar_one() == "Unknown"


def test_does_nothing_when_multiple_running_rows_match(env):
    job_events.on_print_start(9, "Unknown", 50)
    job_events.on_print_start(9, "Unknown", 50)
    assert env.execute(
        text("SELECT count(*) FROM print_jobs WHERE printer_id=9 AND status='running'")
    ).scalar_one() == 2

    assert job_events.on_print_name_learned(9, None, "ambiguous.gcode") is False
    assert env.execute(
        text("SELECT job_name FROM print_jobs WHERE printer_id=9 ORDER BY id")
    ).scalars().all() == ["Unknown", "Unknown"]


def test_never_overwrites_dispatched_row_with_real_name(env):
    job_events.on_print_start(9, "Dispatched Part.gcode", 100, physical_job_id="cc2_disp-1")
    assert job_events.on_print_name_learned(9, "cc2_disp-1", "overwritten.gcode") is False
    assert job_events.on_print_name_learned(9, None, "overwritten.gcode") is False
    assert env.execute(
        text("SELECT job_name, filename FROM print_jobs WHERE printer_id=9")
    ).one() == ("Dispatched Part.gcode", "Dispatched Part.gcode")


@pytest.mark.parametrize(
    "reserved",
    [
        "odin-" + "a" * 32 + ".3mf",
        "odin-dispatch-" + "b" * 32 + ".gcode",
    ],
)
def test_refuses_education_and_dispatch_reserved_late_names(env, reserved):
    job_events.on_print_start(9, "Unknown", 50, physical_job_id="cc2_res-1")
    assert job_events.on_print_name_learned(9, "cc2_res-1", reserved) is False
    assert env.execute(
        text("SELECT job_name, filename FROM print_jobs WHERE printer_id=9")
    ).one() == ("Unknown", "Unknown")


def test_never_renames_row_under_active_dispatch_claim(env):
    job_events.on_print_start(9, "Unknown", 50, physical_job_id="cc2_claim-1")
    job_id = env.execute(
        text("INSERT INTO jobs (item_name, printer_id, status, priority, quantity, hold, is_locked, quantity_on_bed) "
             "VALUES ('Queued Job', 9, 'scheduled', 1, 1, FALSE, FALSE, 1) RETURNING id")
    ).scalar_one()
    env.execute(
        text("INSERT INTO printer_dispatch_claims "
             "(printer_id, job_id, physical_key, configuration_key, payload_sha256, token, state) "
             "VALUES (9, :jid, :pkey, :cfg, :sha, :tok, 'accepted')"),
        {"jid": job_id, "pkey": "a" * 64, "cfg": "d" * 64, "sha": "e" * 64, "tok": "c" * 32},
    )
    env.commit()
    assert job_events.on_print_name_learned(9, "cc2_claim-1", "late.gcode") is False
    assert env.execute(
        text("SELECT job_name FROM print_jobs WHERE printer_id=9")
    ).scalar_one() == "Unknown"
