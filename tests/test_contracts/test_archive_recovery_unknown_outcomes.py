from sqlalchemy import text

from tests.test_contracts.test_bambu_slot_count_and_bed import (
    both_databases, pg_review_db, pg_server, review_db, sqlite_review_db,
)


@both_databases
def test_archive_recovery_skips_unknown_outcomes_without_an_end_time(review_db, monkeypatch):
    from core import db_utils
    from core.physical_print import CLOSED_UNKNOWN
    from core.restart_questions import ENDED_UNKNOWN
    from modules.archives import archive

    monkeypatch.setattr(db_utils, 'engine', review_db.get_bind())
    review_db.execute(text("INSERT INTO printers(id,name) VALUES(9000,'Archive fixture')"))
    review_db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at,ended_at,error_code) VALUES "
                           "(1,9000,'cancelled',CURRENT_TIMESTAMP,NULL,:closed),"
                           "(2,9000,'cancelled',CURRENT_TIMESTAMP,NULL,:ended),"
                           "(3,9000,'completed',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,NULL),"
                           "(4,9000,'cancelled',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,:ended)"),
                      {'closed': CLOSED_UNKNOWN, 'ended': ENDED_UNKNOWN})
    review_db.commit()
    assert archive.create_print_archive(2, 9000, False) is None
    assert archive.recover_missing_archives() == {
        'attempted': 2, 'recovered': 2, 'pending_count': 0, 'next_after_id': 4,
    }
    assert review_db.execute(text('SELECT print_job_id FROM print_archives ORDER BY print_job_id')).scalars().all() == [3, 4]
