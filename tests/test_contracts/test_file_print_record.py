"""File identity, physical attempts and caller-scoped history on disposable databases."""
import json

import pytest
from sqlalchemy import event, text

from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_post027_migration_033_postgres import pg_engine  # noqa: F401
from tests.test_contracts.test_print_outcome_prompt import (
    BODY, client, completed, correction_client, post, review_db, token_client,
)

VIEWER = dict(id=4, role='viewer', group_id=1)
DIGEST = 'a' * 64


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
        assert len(counts) == single == 2
    finally:
        event.remove(connection, 'before_cursor_execute', count)
    assert read(db, VIEWER, [22], printer_id=9)[22] == expected
    assert read(db, dict(VIEWER, _token_scopes=['read:printers']), [21]) == {}
    db.execute(text("UPDATE jobs SET payload_sha256=:b WHERE id=21"), dict(b='b' * 64))
    assert read(db, VIEWER, [21]) == {}


def test_file_identity_counts_and_query_budget(review_db, read):
    check_record(review_db, read)


@pytest.mark.postgresql
def test_postgresql_file_record(pg_engine, read):
    with review_session(pg_engine) as db:
        check_record(db, read)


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
    assert read(db, VIEWER, [21])[21]['last_failed_reason'] is None
    db.execute(text("UPDATE print_archives SET org_id=2 WHERE id=(SELECT MAX(id) FROM print_archives)"))
    assert read(db, VIEWER, [21]) == {}


def test_same_proportions_on_different_printers_are_silent(review_db, read):
    seed(review_db)
    for i in range(6):
        attempt(review_db, 31 + i, 'failed' if i % 3 == 0 else 'completed', printer=9 if i < 3 else 10)
    assert read(review_db, VIEWER, [21])[21]['on_this_printer'] is None
