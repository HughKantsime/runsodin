"""A name reported by a printer is not authority to read a library file."""
import pytest
from sqlalchemy import event, text

from core.display_names import display_names, observed_item_name
from modules.organizations.routes_controlled_parts import change_mark
from tests.test_contracts.test_controlled_guards import marked
from tests.test_contracts.test_controlled_parts import actor, database, mark
from tests.test_contracts.test_observed_print_name_match import add_file, both, native_engine, pg_engine, review_db


def report(db, name='secret.3mf', printer=2):
    db.execute(text("INSERT INTO print_jobs(id,printer_id,job_name,status,started_at) "
                    "VALUES(77,:printer,:name,'completed','2000-01-01')"), dict(printer=printer, name=name))


@pytest.fixture
def hand_started(marked):
    marked.execute(text('UPDATE printers SET org_id=1 WHERE id=2'))
    report(marked)
    marked.commit()
    return marked


@pytest.mark.parametrize('user_id', [2, 1])
def test_controlled_name_is_never_inferred(hand_started, user_id):
    assert display_names(hand_started, 'print_job', [77], actor(user_id)) == {77: 'secret'}


def test_observed_name_is_safe_to_store(hand_started):
    assert observed_item_name(hand_started, 77) == 'secret'


def test_restrictions_apply_before_counting_matches(hand_started):
    hand_started.execute(text("INSERT INTO models(id,name,org_id) VALUES(2,'Bracket',1)"))
    add_file(hand_started, 2, 'secret.3mf', model=2)
    assert display_names(hand_started, 'print_job', [77], actor(2)) == {77: 'Bracket'}
    assert observed_item_name(hand_started, 77) == 'Bracket'


@pytest.mark.parametrize('shared_path', [False, True])
def test_controlled_job_selected_file(database, tier_license, shared_path):
    tier_license('enterprise')
    change_mark(database, 'jobs', 1, mark(), actor())
    database.execute(text('UPDATE printers SET org_id=1 WHERE id=2'))
    if shared_path:
        database.execute(text("UPDATE print_files SET filename='other.3mf',stored_path='/library/2' WHERE id=1"))
        add_file(database, 2, 'secret.3mf', original='Private.3mf')
    report(database)
    assert display_names(database, 'print_job', [77], actor(2)) == {77: 'secret'}


@both
@pytest.mark.parametrize('name', ['gear.3mf', 'upload.3mf', 'variant.3mf'])
def test_education_files(review_db, name):
    # Submission 14 owns gear.3mf and model 12. The upload path is independent.
    add_file(review_db, 21, 'upload.3mf', original='Private.3mf')
    review_db.execute(text("UPDATE education_upload_operations SET final_path='/library/21' WHERE operation_id='upload-1'"))
    add_file(review_db, 22, 'variant.3mf', model=12)
    report(review_db, name, 9)
    assert display_names(review_db, 'print_job', [77], actor(2)) == {77: name[:-4]}
    assert observed_item_name(review_db, 77) == name[:-4]


@both
def test_unrestricted_history_keeps_model_name(review_db):
    review_db.execute(text("INSERT INTO models(id,name,org_id) VALUES(20,'Bracket',1)"))
    add_file(review_db, 21, 'old.3mf', model=20, state='purged')
    report(review_db, 'old.3mf', 9)
    assert display_names(review_db, 'print_job', [77], actor(2)) == {77: 'Bracket'}
    assert observed_item_name(review_db, 77) == 'Bracket'


def test_direct_link_keeps_its_audience(hand_started):
    hand_started.execute(text('UPDATE print_jobs SET scheduled_job_id=1 WHERE id=77'))
    assert display_names(hand_started, 'print_job', [77], actor(1)) == {77: 'Part'}
    assert display_names(hand_started, 'print_job', [77], actor(2)) == {77: 'Controlled work'}


def test_restricted_batch_uses_one_query_per_400_ids(hand_started):
    db = hand_started
    db.execute(text("INSERT INTO print_jobs(id,printer_id,job_name,status,started_at) "
                    "VALUES(:id,2,'secret.3mf','completed','2000-01-01')"), [{'id': i} for i in range(100, 500)])
    ids = [77, *range(100, 500)]
    statements = []

    def count(*args):
        statements.append(1)

    connection = db.connection()
    event.listen(connection, 'before_cursor_execute', count)
    try:
        names = display_names(db, 'print_job', ids, actor(2), visibility_checked=True)
    finally:
        event.remove(connection, 'before_cursor_execute', count)
    assert len(statements) == 2
    assert names == dict.fromkeys(ids, 'secret')
