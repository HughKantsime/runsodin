"""D75(b): printer_error on an idle printer must not title the alert with 'print'."""
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from modules.notifications.alert_copy import humanize


def _setup_db():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE printers (id INTEGER PRIMARY KEY, name TEXT, nickname TEXT, api_type TEXT, api_key TEXT)"))
        conn.execute(text("CREATE TABLE print_files (id INTEGER PRIMARY KEY, project_name TEXT, original_filename TEXT, filename TEXT)"))
        conn.execute(text("CREATE TABLE jobs (id INTEGER PRIMARY KEY, item_name TEXT, print_file_id INTEGER)"))
        conn.execute(text("CREATE TABLE print_jobs (id INTEGER PRIMARY KEY, printer_id INTEGER, scheduled_job_id INTEGER, job_name TEXT, filename TEXT, status TEXT)"))
        conn.execute(text("INSERT INTO printers(id, name, nickname, api_type, api_key) VALUES(9, 'Bambu-X1C', 'Herbie', 'bambu', '')"))
    return engine


def test_idle_printer_error_names_printer_without_print():
    engine = _setup_db()
    with Session(engine) as db:
        title, message, meta = humanize(
            db,
            "printer_error",
            "Error on Herbie",
            "[bambu_hms:07007000_00020002] Filament sensor fault",
            printer_id=9,
            job_id=None,
            metadata={"source": "bambu_hms", "code": "07007000_00020002"},
        )
        assert title == "Herbie needs attention"
        assert "print" not in title.lower()
        assert "Details: [bambu_hms:07007000_00020002]" in message
        assert meta["code"] == "07007000_00020002"

        # A completed/failed historical print_job must NOT count as an active print.
        db.execute(text("INSERT INTO print_jobs(id, printer_id, job_name, filename, status) VALUES(1, 9, 'Old Benchy', 'old.3mf', 'completed')"))
        db.commit()
        title_after_old, _, _ = humanize(
            db, "printer_error", "Error on Herbie", "[bambu_hms:07007000_00020002]", printer_id=9, job_id=None,
            metadata={"source": "bambu_hms", "code": "07007000_00020002"},
        )
        assert title_after_old == "Herbie needs attention"
        assert "print" not in title_after_old.lower()


@pytest.mark.parametrize("status", ["running", "paused"])
def test_printing_printer_error_includes_active_print_name(status):
    engine = _setup_db()
    with Session(engine) as db:
        db.execute(text("INSERT INTO print_files(id, project_name, original_filename, filename) VALUES(11, 'Gear Plate', 'gear.3mf', 'odin-dispatch-abc.3mf')"))
        db.execute(text("INSERT INTO jobs(id, item_name, print_file_id) VALUES(50, 'Planetary Gear', 11)"))
        db.execute(text("INSERT INTO print_jobs(id, printer_id, scheduled_job_id, job_name, filename, status) VALUES(2, 9, 50, 'odin-dispatch-abc.3mf', 'odin-dispatch-abc.3mf', :status)"), {'status': status})
        db.commit()

        # Active print found via print_jobs while printing: keeps the print name.
        title, _, _ = humanize(
            db, "printer_error", "Error on Herbie", "[bambu_hms:07007000_00020002]", printer_id=9, job_id=None,
            metadata={"source": "bambu_hms", "code": "07007000_00020002"},
        )
        assert title == "Herbie: Planetary Gear needs attention"

        # Explicit job_id also keeps the print name.
        title_with_job, _, _ = humanize(
            db, "printer_error", "Error on Herbie", "[bambu_hms:07007000_00020002]", printer_id=9, job_id=50,
            metadata={"source": "bambu_hms", "code": "07007000_00020002"},
        )
        assert title_with_job == "Herbie: Planetary Gear needs attention"


def test_fault_with_finished_job_id_names_only_the_printer():
    with Session(_setup_db()) as db:
        db.execute(text("INSERT INTO jobs(id, item_name) VALUES(50, 'Old Benchy')"))
        db.execute(text("INSERT INTO print_jobs(printer_id, scheduled_job_id, status) "
                        "VALUES(9, 50, 'completed'), (9, 51, 'running')"))
        title, _, _ = humanize(db, 'printer_error', 'Error on Herbie', 'Fault', 9, 50,
                              {'job_name': 'Old Benchy'})
        assert title == 'Herbie needs attention'
