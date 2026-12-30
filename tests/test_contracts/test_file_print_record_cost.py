"""Exercise the real history query with inline thumbnails and preview meshes."""
import sqlite3
from time import perf_counter

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from core.schema import bootstrap_database
from modules.jobs.file_print_record import record_budget, records
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_file_print_record import DIGEST, VIEWER, attempt, read, seed

both = pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)],
                               indirect=True)


def wide_history(db, shared):
    db.execute(text("INSERT INTO printers(id,name) VALUES(9,'Printer')"))
    db.execute(text("INSERT INTO models(id,name) VALUES(:id,'Clip')"),
               [{"id": i} for i in range(1, 401) if not shared or i == 1 or i > 40])
    # Bind large values once per group, not once per row sent to the driver.
    db.execute(text("""WITH RECURSIVE numbers(n) AS (
        SELECT 1 UNION ALL SELECT n+1 FROM numbers WHERE n<400)
        INSERT INTO print_files(id,filename,file_hash,model_id,stored_path,mesh_data,thumbnail_b64)
        SELECT n,'clip.3mf',CASE WHEN n<=40 THEN :digest ELSE CAST(n AS TEXT) END,
            CASE WHEN :shared AND n<=40 THEN 1 ELSE n END, 'file-' || CAST(n AS TEXT),
            CASE WHEN n<=40 THEN :large ELSE :mesh END,:thumb FROM numbers"""),
               dict(digest=' ' + 'A' * 64 + ' ', shared=shared, large='x' * 600000,
                    mesh='x' * 300000, thumb='y' * 60000))
    # Four runs of each of the first 40 uploads, then other files and waiting jobs.
    db.execute(text("""WITH RECURSIVE numbers(n) AS (
        SELECT 1 UNION ALL SELECT n+1 FROM numbers WHERE n<500)
        INSERT INTO jobs(id,item_name,status,printer_id,print_file_id,model_id)
        SELECT n,'Clip','pending',9,f.id,f.model_id FROM numbers JOIN print_files f
        ON f.id=CASE WHEN n<=160 THEN (n-1)%40 + 1 ELSE n-120 END"""))
    db.execute(text("""INSERT INTO print_jobs(id,scheduled_job_id,printer_id,filename,status,started_at,ended_at)
        SELECT id,id,9,'clip.3mf',CASE WHEN id=160 THEN 'failed' WHEN id IN (151,152) THEN 'cancelled'
            ELSE 'completed' END,'2026-11-01 09:00:00','2026-11-01 10:00:00' FROM jobs WHERE id<=400"""))
    db.execute(text("""INSERT INTO print_archives(job_id,print_job_id,printer_id,print_file_id,status,ownership_state,thumbnail_b64)
        SELECT j.id,j.id,9,j.print_file_id,p.status,'known',:thumb FROM jobs j JOIN print_jobs p ON p.id=j.id"""),
               dict(thumb='y' * 60000))


@both
@pytest.mark.parametrize('shared', [False, True], ids=['separate', 'shared'])
def test_wide_history(native_engine, shared, monkeypatch):
    from core.registry import registry
    monkeypatch.delitem(registry._providers, 'EducationPolicyProvider', raising=False)
    bootstrap_database(native_engine)
    actor = dict(id=1, role='admin', group_id=None)
    with Session(native_engine) as db:
        wide_history(db, shared)
        db.commit()
        conn = db.connection()
        statements = []

        def capture(conn, cursor, sql, params, *args):
            if 'matching_files' in sql:
                statements.append((sql, params))

        event.listen(conn, 'before_cursor_execute', capture)
        try:
            start = perf_counter()
            result = records(db, actor, [1])
            print(f'cost {conn.dialect.name} shared={shared} {(perf_counter()-start)*1000:.2f} ms')
        finally:
            event.remove(conn, 'before_cursor_execute', capture)
        # Tied end times sort by descending print ID. The newest matches are 160 through 151.
        assert result == {1: dict(total=10, completed=7, failed=1, stopped=2,
                                  last_failed_reason=None, on_this_printer=None)}
        (sql, params), = statements
        sqlite = conn.dialect.name == 'sqlite'
        with db.begin_nested(), record_budget(db):
            assert records(db, actor, [1]) == result
        if sqlite:
            plan = [row[-1] for row in conn.exec_driver_sql('EXPLAIN QUERY PLAN ' + sql, params)]
            for table, index in [('print_files', 'ix_print_files_hash_links'),
                                 ('print_archives', 'ix_print_archives_file_job')]:
                searches = [line for line in plan if line.startswith(f'SEARCH {table} USING') and index in line]
                assert searches, plan
                print(*searches)
                assert not any(line.startswith(f'SCAN {table}') for line in plan)
        else:
            # Only matching_files looks up the digest. Visibility checks use other
            # aliases of print_files and can legitimately choose different plans.
            plan = conn.exec_driver_sql('EXPLAIN (FORMAT JSON) ' + sql, params).scalar_one()[0]['Plan']
            matching = next(node for node in plan['Plans'] if node.get('Subplan Name') == 'CTE matching_files')
            assert matching['Node Type'] != 'Seq Scan'
            indexes = [node.get('Index Name') for node in [matching, *matching.get('Plans', [])]]
            assert 'ix_print_files_hash_links' in indexes
            print(matching['Node Type'], indexes)


@both
def test_education_associations(native_engine, read):
    with review_session(native_engine) as db:
        seed(db)
        db.execute(text("UPDATE print_files SET file_hash=:digest WHERE id=11"), dict(digest=DIGEST))
        db.execute(text("UPDATE jobs SET print_file_id=11 WHERE id=13"))
        attempt(db, 31)
        attempt(db, 32, 'cancelled')
        attempt(db, 33, 'failed', job=13)
        # The submission requires its operation by foreign key. A NULL final_path
        # leaves only the submission itself as evidence of the private print.
        expected = {21: dict(total=3, completed=1, failed=1, stopped=1,
                             last_failed_reason=None, on_this_printer=None)}
        assert read(db, VIEWER, [21]) == {}
        owner = dict(VIEWER, id=1)
        assert read(db, owner, [21]) == {}
        db.execute(text("UPDATE education_upload_operations SET final_path='/opaque/upload-1.3mf'"))
        assert read(db, owner, [21]) == expected
        assert read(db, VIEWER, [21]) == {}
        db.execute(text("DELETE FROM education_submissions"))
        assert read(db, VIEWER, [21]) == {}
        db.execute(text("DELETE FROM education_upload_operations"))
        assert read(db, VIEWER, [21]) == expected


@both
def test_record_failure_warning(native_engine, monkeypatch, caplog):
    from modules.jobs import file_print_record
    from modules.jobs.routes.jobs_crud import get_job

    with review_session(native_engine) as db:
        seed(db)

        def check(reason, fail):
            monkeypatch.setattr(file_print_record, 'records', lambda *args, **kwargs: fail())
            caplog.clear()
            detail = get_job(21, current_user=VIEWER, db=db)
            assert detail['id'] == 21 and 'file_print_record' not in detail
            warnings = [r for r in caplog.records if r.levelname == 'WARNING' and r.name == 'odin.api']
            assert [r.getMessage() for r in warnings] == [f'File print record unavailable: {reason}']
            assert not warnings[0].exc_info and 'private' not in caplog.text

        check('error', lambda: db.execute(text("SELECT * FROM missing_private_relation")))
        if native_engine.dialect.name == 'sqlite':
            def interrupt():
                db.connection().connection.driver_connection.set_progress_handler(lambda: 1, 100)
                db.execute(text("""WITH RECURSIVE private(n) AS (
                    SELECT 1 UNION ALL SELECT n+1 FROM private WHERE n < 10000)
                    SELECT max(n) FROM private"""))

            check('interrupted', interrupt)

            def busy(code):
                error = sqlite3.OperationalError('private message')
                error.sqlite_errorcode = code
                raise OperationalError('private statement', ('private parameter',), error)

            for code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY_SNAPSHOT):
                check('busy', lambda: busy(code))
        else:
            check('timeout', lambda: db.execute(text("SELECT pg_sleep(2) AS private")))
            with native_engine.begin() as blocker:
                blocker.exec_driver_sql("LOCK TABLE print_archives IN ACCESS EXCLUSIVE MODE")
                check('timeout', lambda: db.execute(text("SELECT * FROM print_archives private")))
