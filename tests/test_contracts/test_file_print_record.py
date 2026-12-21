"""File identity, physical attempts and caller-scoped history on disposable databases."""
import json
from statistics import median
from time import perf_counter

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_post027_migration_033_postgres import owned_postgres_engine
from tests.test_contracts.test_print_outcome_prompt import (
    BODY, client, completed, correction_client, post, review_db, token_client,
)

VIEWER = dict(id=4, role='viewer', group_id=1)
DIGEST = 'a' * 64


@pytest.fixture(scope='module')
def pg_engine():
    # 50,000 prints with their jobs and archives do not fit the usual 128 MB.
    yield from owned_postgres_engine(size='1g')


@pytest.fixture
def read(monkeypatch):
    from core.registry import registry
    from modules.jobs.file_print_record import records
    from modules.organizations.services import EducationPolicyService
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())
    return records


def seed(db):
    db.execute(text("""INSERT INTO print_files(id,filename,file_hash,org_id) VALUES
        (21,'clip.3mf',:a,1),(22,'renamed.3mf',:a,1),(23,'clip.3mf',:b,1),(24,'clip.3mf',NULL,1)"""),
               dict(a=DIGEST, b='b' * 64))
    db.execute(text("""INSERT INTO jobs(id,item_name,status,charged_to_org_id,printer_id,print_file_id) VALUES
        (21,'Clip','pending',1,9,21),(22,'Copy','completed',1,10,22),
        (23,'Different','failed',1,9,23),(24,'Unknown','pending',1,9,24)"""))


def attempt(db, identifier, status='completed', job=22, printer=9, end='2026-11-01 10:00:00'):
    db.execute(text("""INSERT INTO print_jobs(id,scheduled_job_id,printer_id,filename,status,started_at,ended_at)
        VALUES(:id,:job,:printer,'clip.3mf',:status,'2026-11-01 09:00:00',:end)"""),
               dict(id=identifier, job=job, printer=printer, status=status, end=end))


def check_record(db, read):
    seed(db)
    attempt(db, 31, job=21)
    attempt(db, 32, 'failed')
    attempt(db, 33, 'failed', job=23)
    attempt(db, 34, 'failed', end=None)
    attempt(db, 35, 'running')
    assert read(db, VIEWER, [21, 22, 23, 24]) == {}
    attempt(db, 36, 'cancelled')
    attempt(db, 37, printer=10)
    db.execute(text("INSERT INTO jobs(id,item_name,status,payload_sha256) VALUES(25,'Sent','pending',:digest)"),
               dict(digest=DIGEST.upper()))
    expected = dict(total=4, completed=2, failed=1, stopped=1, last_failed_reason=None,
                    on_this_printer=dict(completed=1, failed=1, stopped=1))
    counts = []
    def count(*args):
        counts.append(1)
    connection = db.connection()
    event.listen(connection, 'before_cursor_execute', count)
    try:
        assert read(db, VIEWER, [21]) == {21: expected}
        single = len(counts)
        counts.clear()
        other = dict(expected, on_this_printer=None)
        assert read(db, VIEWER, [21, 22, 23, 24, 25]) == {21: expected, 22: other, 25: other}
        assert single == 2 and len(counts) == 3  # one read for the jobs, one per file
    finally:
        event.remove(connection, 'before_cursor_execute', count)
    assert read(db, VIEWER, [22], printer_id=9)[22] == expected
    assert read(db, dict(VIEWER, _token_scopes=['read:printers']), [21]) == {}
    db.execute(text("UPDATE jobs SET payload_sha256=:b WHERE id=21"), dict(b='b' * 64))
    assert read(db, VIEWER, [21]) == {}


def test_file_identity_counts_and_query_budget(review_db, read):
    check_record(review_db, read)


def test_newest_visible_attempts_by_utc_time_and_retries(review_db, read):
    db = review_db
    seed(db)
    attempt(db, 60, 'failed', end='2026-11-01T11:00:00+02:00')
    for i in range(31, 41):
        attempt(db, i)
    assert read(db, VIEWER, [21]) == {}  # ten good prints
    attempt(db, 30, 'cancelled', end='2026-11-01T10:00:00.000001Z')
    assert read(db, VIEWER, [21])[21] == dict(total=10, completed=9, failed=0, stopped=1,
                                              last_failed_reason=None, on_this_printer=None)
    for i in range(31, 41):
        db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,:binding)"),
                   dict(key=f'quota_attempt:print_seq:{i}', binding=json.dumps(dict(job_id=22, seq=i % 2))))
    assert read(db, VIEWER, [21])[21]['total'] == 4


def test_private_prints_do_not_affect_threshold_limit_or_split(review_db, read):
    db = review_db
    seed(db)
    attempt(db, 31)
    attempt(db, 32, 'cancelled')
    db.execute(text("UPDATE print_files SET file_hash=:a WHERE id IN (11,23)"), dict(a=DIGEST))
    db.execute(text("UPDATE education_upload_operations SET final_path='/opaque/upload-1.3mf'"))
    db.execute(text("INSERT INTO controlled_audiences(id,name) VALUES(901,'Private audience')"))
    db.execute(text("""INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at)
        VALUES(23,'Restricted',901,'Secure',7,'Test',CURRENT_TIMESTAMP)"""))
    db.execute(text("""INSERT INTO jobs(id,item_name,status,charged_to_org_id,payload_sha256)
        VALUES(25,'Foreign job','failed',2,:a)"""), dict(a=DIGEST))
    db.execute(text("INSERT INTO printers(id,name,org_id,shared) VALUES(11,'Shared',2,TRUE),(12,'Private',2,FALSE)"))
    attempt(db, 50, 'failed', job=13)
    attempt(db, 51, 'failed', job=23)
    attempt(db, 52, 'failed', job=25, printer=11)
    attempt(db, 53, 'failed', printer=12)
    for i in range(54, 65):
        attempt(db, i, 'failed')
        db.execute(text("""INSERT INTO print_archives(job_id,print_job_id,printer_id,status,ownership_state,org_id)
            VALUES(22,:id,9,'failed','known',2)"""), dict(id=i))
    assert read(db, VIEWER, [21, 13, 23, 25]) == {}
    attempt(db, 33, printer=11)
    expected = dict(total=3, completed=2, failed=0, stopped=1, last_failed_reason=None, on_this_printer=None)
    assert read(db, VIEWER, [21, 13, 23, 25]) == {21: expected}
    owner = read(db, dict(VIEWER, id=1), [21, 13])
    assert owner[21]['total'] == 4 and owner[13]['failed'] == 1


def test_detail_only_with_real_print_corrections(completed, client, review_db):
    from modules.jobs.routes.jobs_crud import router
    http, _ = completed
    http.app.include_router(router)
    db = review_db
    seed(db)
    db.execute(text("UPDATE jobs SET print_file_id=22 WHERE id=901"))
    attempt(db, 31)
    attempt(db, 32)
    db.commit()
    headers = client[1](['read:jobs'])
    def detail():
        response = http.get('/jobs/21', headers=headers)
        assert response.status_code == 200, response.text
        return response.json()
    assert 'file_print_record' not in detail()
    assert post(completed, 'reject', **BODY).status_code == 200
    assert detail()['file_print_record'] == dict(total=3, completed=2, failed=1, stopped=0,
                                                  last_failed_reason=BODY['reason'], on_this_printer=None)
    listing = http.get('/jobs', headers=headers)
    assert listing.status_code == 200 and all('file_print_record' not in row for row in listing.json())
    for identifier in (40, 41, 42):
        attempt(db, identifier, printer=10)
    db.commit()
    preview = http.get('/jobs/21?manual_printer_id=10', headers=headers)
    assert preview.status_code == 200
    assert preview.json()['file_print_record']['on_this_printer'] == dict(completed=3, failed=0, stopped=0)
    assert detail()['file_print_record']['on_this_printer'] == dict(completed=2, failed=1, stopped=0)
    attempt(db, 904, 'failed', end='2026-11-16 12:00:00')
    db.commit()
    assert detail()['file_print_record']['last_failed_reason'] is None
    assert post(completed, 'good').status_code == 200
    assert detail()['file_print_record']['completed'] == 6


def test_archive_only_duplicate_and_operator_reason_on_matching_attempt(review_db, read):
    db = review_db
    seed(db)
    attempt(db, 31)
    attempt(db, 32, 'failed')
    attempt(db, 33, job=None)
    for _ in range(2):
        db.execute(text("""INSERT INTO print_archives(print_job_id,printer_id,print_file_id,status,ownership_state,org_id)
            VALUES(33,9,21,'completed','known',1)"""))
    db.execute(text("""UPDATE jobs SET status='failed', actual_end='2026-11-01 10:00:00',
        fail_reason='adhesion', fail_notes='Private note' WHERE id=22"""))
    record = read(db, VIEWER, [21])[21]
    assert record == dict(total=3, completed=2, failed=1, stopped=0, last_failed_reason='adhesion',
                          on_this_printer=None)
    db.execute(text("INSERT INTO system_config(key,value) VALUES('quota_attempt:seq:22','1')"))
    assert read(db, VIEWER, [21]) == {}  # neither unbound row proves the new attempt
    bind(db, 32, 22, 1)
    attempt(db, 34, job=21)
    assert read(db, VIEWER, [21])[21]['last_failed_reason'] is None
    db.execute(text("UPDATE print_archives SET org_id=2 WHERE id=(SELECT MAX(id) FROM print_archives)"))
    assert read(db, VIEWER, [21]) == {}


def test_same_proportions_on_different_printers_are_silent(review_db, read):
    seed(review_db)
    for i in range(6):
        attempt(review_db, 31 + i, 'failed' if i % 3 == 0 else 'completed', printer=9 if i < 3 else 10)
    assert read(review_db, VIEWER, [21])[21]['on_this_printer'] is None


def bind(db, identifier, job, seq):
    db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,:binding)"),
               dict(key=f'quota_attempt:print_seq:{identifier}', binding=json.dumps(dict(job_id=job, seq=seq))))


def check_reset(db, read):
    seed(db)
    for identifier in (31, 32):
        attempt(db, identifier, job=21)
        attempt(db, identifier + 10, job=23)
    db.execute(text("UPDATE jobs SET print_file_id=23,payload_sha256=:b WHERE id=22"), dict(b='b' * 64))
    db.execute(text("INSERT INTO system_config(key,value) VALUES('quota_attempt:seq:22','2')"))
    attempt(db, 51, 'failed')
    bind(db, 51, 22, 0)
    attempt(db, 52, 'failed')
    bind(db, 52, 22, 1)
    attempt(db, 53, 'failed')  # unknown, no binding
    attempt(db, 54, 'cancelled')
    bind(db, 54, 22, 2)
    db.execute(text("""INSERT INTO print_archives(job_id,print_job_id,printer_id,print_file_id,status,ownership_state,org_id)
        VALUES(22,51,9,22,'failed','known',1)"""))
    result = read(db, VIEWER, [21, 23])
    assert result[21]['failed'] == 1 and result[21]['total'] == 3
    assert result[23]['stopped'] == 1 and result[23]['total'] == 3
    assert read(db, VIEWER, [21]) == {21: result[21]}
    assert read(db, VIEWER, [23]) == {23: result[23]}


def test_archive_before_current_payload_and_no_unproven_retries(review_db, read):
    check_reset(review_db, read)


def test_correction_beats_a_newer_duplicate_in_both_directions(completed, review_db, read):
    db = review_db
    seed(db)
    db.execute(text("UPDATE jobs SET print_file_id=22 WHERE id=901"))
    attempt(db, 31, 'cancelled')
    attempt(db, 32)
    bind(db, 902, 901, 0)
    db.commit()
    assert post(completed, 'reject', **BODY).status_code == 200
    attempt(db, 904, job=901, end='2026-11-16 12:00:00')
    bind(db, 904, 901, 0)
    result = read(db, VIEWER, [21])[21]
    assert result['total'] == 3 and result['failed'] == 1 and result['last_failed_reason'] == BODY['reason']
    db.rollback()
    assert post(completed, 'good').status_code == 200
    attempt(db, 904, 'failed', job=901, end='2026-11-16 12:00:00')
    bind(db, 904, 901, 0)
    assert read(db, VIEWER, [21])[21]['completed'] == 2
    db.execute(text("DELETE FROM system_config WHERE key='print_outcome:902'"))
    assert read(db, VIEWER, [21])[21]['failed'] == 1


def test_reverse_link_requires_exactly_one_file(review_db, read):
    db = review_db
    seed(db)
    db.execute(text("UPDATE jobs SET print_file_id=NULL WHERE id=22"))
    db.execute(text("UPDATE print_files SET job_id=22 WHERE id=22"))
    for i in range(3):
        attempt(db, 31 + i, 'failed')
    sql = []
    def capture(conn, cursor, statement, *args):
        sql.append(statement)
    connection = db.connection()
    event.listen(connection, 'before_cursor_execute', capture)
    try:
        assert read(db, VIEWER, [21, 22])[21]['total'] == 3
        assert not any('HAVING COUNT' in statement.upper() for statement in sql)
    finally:
        event.remove(connection, 'before_cursor_execute', capture)
    db.execute(text("UPDATE print_files SET job_id=22 WHERE id=23"))
    assert read(db, VIEWER, [21, 22]) == {}


def check_sql_error(db, monkeypatch, caplog):
    from modules.jobs import file_print_record
    from modules.jobs.routes.jobs_crud import get_job
    seed(db)
    sqlite = db.get_bind().dialect.name == 'sqlite'
    setting = text('PRAGMA busy_timeout' if sqlite else 'SHOW lock_timeout')
    previous = db.execute(setting).scalar_one()

    def broken(session, *args, **kwargs):
        observed.append((session.in_nested_transaction(), session.execute(setting).scalar_one()))
        session.execute(text("SELECT * FROM missing_private_print_data"))
    monkeypatch.setattr(file_print_record, 'records', broken)
    for printer in (None, 10):
        observed = []
        caplog.clear()
        detail = get_job(21, current_user=dict(VIEWER, role='admin', id=3), db=db, manual_printer_id=printer)
        assert observed == [(True, 0 if sqlite else '1ms')]
        assert detail['id'] == 21 and 'file_print_record' not in detail
        assert db.execute(text("SELECT item_name FROM jobs WHERE id=21")).scalar_one() == 'Clip'
        assert db.execute(setting).scalar_one() == previous
        warnings = [r for r in caplog.records if r.levelname == 'WARNING' and r.name == 'odin.api']
        assert len(warnings) == 1 and not warnings[0].exc_info
        assert 'private' not in caplog.text and 'Clip' not in caplog.text


def test_record_sql_error_leaves_detail_preview_and_transaction_usable(review_db, monkeypatch, caplog):
    check_sql_error(review_db, monkeypatch, caplog)


def test_job_detail_audience_for_every_role_and_scope(token_client, review_db, read):
    from core.api_token_policy import VALID_SCOPES
    from core.auth import ROLE_HIERARCHY
    from core.dependencies import get_current_user
    from modules.jobs.routes.jobs_crud import router
    db = review_db
    seed(db)
    attempt(db, 31, job=21)
    attempt(db, 32, job=21)
    attempt(db, 33, 'failed')
    db.commit()
    http, _ = token_client
    http.app.include_router(router)
    actor = dict(VIEWER)
    http.app.dependency_overrides[get_current_user] = lambda: actor
    for role in [*ROLE_HIERARCHY, 'unknown']:
        for scope in [None, '', *sorted(VALID_SCOPES)]:
            actor.update(role=role, _auth_kind='session_jwt' if scope is None else 'user_api_token',
                         _token_scopes=[scope] if scope else [])
            response = http.get('/jobs/22')
            assert response.status_code in (200, 403)
            assert bool(read(db, actor, [21])) == (response.status_code == 200), (role, scope)
    actor.update(role='viewer', _token_scopes=['read:jobs'])
    db.execute(text("UPDATE jobs SET charged_to_org_id=2 WHERE id=22"))
    db.commit()
    for org in (1, None):
        actor.update(group_id=org)
        assert http.get('/jobs/22').status_code == 404
        assert read(db, actor, [21]) == {}
    actor.update(group_id=1)
    db.execute(text("UPDATE jobs SET charged_to_org_id=1 WHERE id=22"))
    db.execute(text("INSERT INTO controlled_audiences(id,name) VALUES(901,'Group')"))
    db.execute(text("""INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at)
        VALUES(22,'Restricted',901,'Secure',7,'Test',CURRENT_TIMESTAMP)"""))
    db.commit()
    assert http.get('/jobs/22').status_code == 403
    assert read(db, actor, [21]) == {}


def test_platform_admin_education_matches_recent_jobs(review_db, read):
    from modules.jobs.recent_terminal import project_recent
    db = review_db
    seed(db)
    db.execute(text("UPDATE jobs SET status='completed',print_file_id=11 WHERE id=13"))
    db.execute(text("UPDATE education_upload_operations SET final_path='/opaque/upload-1.3mf'"))
    db.execute(text("UPDATE print_files SET file_hash=:digest WHERE id=11"), dict(digest=DIGEST))
    attempt(db, 31)
    attempt(db, 32, 'cancelled')
    attempt(db, 33, 'failed', job=13)
    for org in (1, None):
        actor = dict(id=3, role='admin', group_id=org)
        visible = {row['id'] for row in project_recent(db, actor)}
        assert (13 in visible) == (org == 1)
        assert bool(read(db, actor, [21])) == (13 in visible)


def measure_history(db, read):
    from modules.jobs.file_print_record import record_budget
    db.execute(text("INSERT INTO print_files(id,filename,file_hash,org_id) VALUES(:id,'clip.3mf',:digest,1)"),
               [dict(id=1000 + i, digest=f'{i:064x}') for i in range(2000)])
    db.execute(text("""WITH RECURSIVE numbers(n) AS (
        SELECT 0 UNION ALL SELECT n+1 FROM numbers WHERE n<49999)
        INSERT INTO jobs(id,item_name,status,charged_to_org_id,printer_id,print_file_id)
        SELECT n+1000,'Clip','failed',1,9,1000+n%2000 FROM numbers"""))
    db.execute(text("""INSERT INTO print_jobs(id,scheduled_job_id,printer_id,filename,status,started_at,ended_at)
        SELECT id,id,9,'clip.3mf','failed','2026-11-01 09:00:00','2026-11-01 10:00:00' FROM jobs WHERE id>=1000"""))
    db.execute(text("""INSERT INTO print_archives(job_id,print_job_id,printer_id,print_file_id,status,ownership_state,org_id)
        SELECT id,id,9,print_file_id,'failed','known',1 FROM jobs WHERE id>=1000"""))
    statements = []
    def capture(conn, cursor, statement, params, *args):
        statements.append((statement, params))
    counts = []
    conn = db.connection()
    for size in (25, 20000):
        if size == 20000:
            db.execute(text("""UPDATE jobs SET print_file_id=CASE WHEN id<21000 THEN 1000 ELSE 1001+id%1999 END
                WHERE id>=1000"""))
            db.execute(text("UPDATE print_archives SET print_file_id=(SELECT print_file_id FROM jobs WHERE id=job_id)"))
            # Normal scheduled prints carry an attempt binding, even before any reset.
            for identifier in range(20990, 21000):
                bind(db, identifier, identifier, 0)
        conn.exec_driver_sql('ANALYZE')  # A live database has statistics.
        statements.clear()
        event.listen(conn, 'before_cursor_execute', capture)
        try:
            times = []
            over_budget = 0
            while len(times) < 4:
                attempt = db.begin_nested()
                start = perf_counter()
                try:
                    with record_budget(db):
                        assert read(db, VIEWER, [1000])[1000]['failed'] == 10
                except OperationalError:
                    # The budget is wall time. On a test host running eight batches at once a single
                    # read can pass it (full contract run 2026-12-21); a real slowdown passes it every time.
                    attempt.rollback()
                    over_budget += 1
                    assert over_budget <= 3, 'the read passed its time budget in most attempts'
                    continue
                attempt.commit()
                times.append(perf_counter() - start)
        finally:
            event.remove(conn, 'before_cursor_execute', capture)
        sql, params = next(item for item in reversed(statements) if 'picked' in item[0])
        explain = 'EXPLAIN QUERY PLAN ' if conn.dialect.name == 'sqlite' else 'EXPLAIN '
        plan = conn.exec_driver_sql(explain + sql, params).all()
        counts.append(sum(1 for _ in conn.exec_driver_sql(sql, params)))
        print(f'{size} prints, median {median(times):.4f}s, {counts[-1]} rows')
        print('\n'.join(row[-1] for row in plan))
    assert counts == [25, 200]


def test_history_cost_and_query_plan(review_db, read):
    measure_history(review_db, read)


def test_unproven_reset_rows_cannot_displace_known_history(review_db, read):
    db = review_db
    seed(db)
    for identifier in range(31, 41):
        attempt(db, identifier, 'failed', job=21)
    db.execute(text("INSERT INTO system_config(key,value) VALUES('quota_attempt:seq:22','1')"))
    for identifier in range(50, 160):
        attempt(db, identifier, job=22)
    assert read(db, VIEWER, [21])[21]['failed'] == 10


def crowd(db, first, count, **job):
    """Newer prints of other work, which must not push out this file's own."""
    fields = dict(charged_to_org_id=1, model_id=None, print_file_id=None)
    fields.update(job)
    db.execute(text("""INSERT INTO jobs(id,item_name,status,charged_to_org_id,printer_id,model_id,print_file_id)
        VALUES(:id,'Other','completed',:charged_to_org_id,9,:model_id,:print_file_id)"""),
               [dict(fields, id=first + i) for i in range(count)])
    db.execute(text("""INSERT INTO print_jobs(id,scheduled_job_id,printer_id,filename,status,started_at,ended_at)
        VALUES(:id,:id,9,'clip.3mf','completed','2026-12-01 09:00:00','2026-12-01 10:00:00')"""),
               [dict(id=first + i) for i in range(count)])


def check_crowding(db, read):
    seed(db)
    db.execute(text("INSERT INTO models(id,name,org_id,print_file_id) VALUES(70,'Clip',1,23)"))
    db.execute(text("UPDATE print_files SET model_id=70 WHERE id IN (21,23)"))
    for identifier in (31, 32, 33):
        attempt(db, identifier, 'failed')
    expected = read(db, VIEWER, [21])
    assert expected[21]['failed'] == 3
    crowd(db, 2000, 200, model_id=70, print_file_id=23)
    assert read(db, VIEWER, [21]) == expected
    crowd(db, 3000, 200, charged_to_org_id=2, print_file_id=21)
    assert read(db, VIEWER, [21]) == expected


def test_other_versions_and_organizations_do_not_crowd_out_a_file(review_db, read):
    check_crowding(review_db, read)


def test_time_with_an_offset_sorts_by_its_utc_value(review_db, read):
    db = review_db
    seed(db)
    for i in range(200):
        attempt(db, 100 + i, end='2026-11-01 10:30:00')
    assert read(db, VIEWER, [21]) == {}
    attempt(db, 400, 'failed', end='2026-11-01 10:00:00.1-0100')
    assert read(db, VIEWER, [21])[21]['failed'] == 1


@pytest.mark.postgresql
def test_postgresql_file_print_record(pg_engine, read, monkeypatch, caplog):
    # The module shares one database, so each check is rolled back.
    with review_session(pg_engine) as db:
        for check in (check_record, check_reset, check_crowding, measure_history):
            saved = db.begin_nested()
            check(db, read)
            saved.rollback()
        check_sql_error(db, monkeypatch, caplog)
