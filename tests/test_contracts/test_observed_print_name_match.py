"""Printer-started job names are a library hint, never evidence of a payload."""
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text

from core.observed_jobs import link_ended_print
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_session, _principal
from tests.test_contracts.test_moonraker_unlinked_job_row import (
    auto_power, hand_print, terminal_environment,
)
from tests.test_contracts.test_plate_cache_routes import mark_controlled

both = pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)],
                               indirect=True)


@pytest.fixture
def review_db(native_engine, monkeypatch):
    from core import db as core_db, db_compat, db_utils
    postgres = native_engine.dialect.name == 'postgresql'
    for module in (core_db, db_compat):
        monkeypatch.setattr(module, 'IS_SQLITE', not postgres)
        monkeypatch.setattr(module, 'IS_POSTGRES', postgres)
    monkeypatch.setattr(core_db, 'engine', native_engine)
    monkeypatch.setattr(db_utils, 'engine', native_engine)
    with review_session(native_engine) as db:
        yield db


def add_file(db, file_id, filename, *, original=None, org=1, model=None, state='present'):
    db.execute(text('INSERT INTO print_files(id,filename,original_filename,stored_path,org_id,model_id,blob_state) '
                    'VALUES(:id,:name,:original,:path,:org,:model,:state)'),
               dict(id=file_id, name=filename, original=original, path='/library/' + str(file_id),
                    org=org, model=model, state=state))


def end(db, filename, name=None):
    pid = db.execute(text("INSERT INTO print_jobs(printer_id,filename,job_name,status,started_at,ended_at) "
                          "VALUES(9,:filename,:name,'completed','2026-12-01 10:00:00','2026-12-01 11:00:00') "
                          "RETURNING id"), dict(filename=filename, name=name)).scalar_one()
    job = link_ended_print(db, pid)
    assert job is not None and link_ended_print(db, pid) == job
    return job


def check_match(db, job, expected):
    assert db.execute(text('SELECT name_matched_file_id,print_file_id,model_id,payload_sha256 FROM jobs WHERE id=:id'),
                      {'id': job}).one() == (expected, None, None, None)
    rows = db.execute(text("SELECT details FROM audit_logs WHERE action='job.library_name_matched' "
                           "AND entity_type='job' AND entity_id=:id"), {'id': job}).scalars().all()
    assert [json.loads(row) if isinstance(row, str) else row for row in rows] == (
        [] if expected is None else [{'job_id': job, 'how': 'name', '_writer': 'system'}])


@pytest.fixture
def candidate_ids(review_db, monkeypatch):
    """Observe rows returned by SQL before Python checks exact stems."""
    execute = review_db.execute
    lookups = []

    def capture(statement, *args, **kwargs):
        result = execute(statement, *args, **kwargs)
        if 'SELECT f.id,f.filename,f.original_filename' in str(statement):
            frozen = result.freeze()
            lookups.append([row[0] for row in frozen.data])
            return frozen()
        return result

    monkeypatch.setattr(review_db, 'execute', capture)
    return lookups


@both
def test_only_stem_candidates_reach_python(review_db, candidate_ids):
    db = review_db
    for i in range(100, 700):
        add_file(db, i, f'[PETG] + Pièce {i}.3mf')
    add_file(db, 700, 'Bracket.3mf')
    job = end(db, 'BRACKET.gcode')
    assert candidate_ids == [[700]]
    check_match(db, job, 700)


@both
def test_nested_names_and_literal_like_characters(review_db, candidate_ids):
    db = review_db
    add_file(db, 21, 'parts/Bracket.gcode')
    add_file(db, 22, 'stored.3mf', original='parts/Écrou_50%!.3mf')
    add_file(db, 23, 'ÉcrouX50%!.3mf')
    add_file(db, 24, 'Écrou_500!.3mf')
    add_file(db, 25, 'Écrou_50%.3mf')
    add_file(db, 26, 'Acrou_50%!.3mf')
    bracket = end(db, 'bracket.3mf')
    nut = end(db, 'ÉCROU_50%!.gcode')
    assert candidate_ids == [[21], [22, 26]]
    check_match(db, bracket, 21)
    check_match(db, nut, 22)


@both
def test_too_many_candidates_skip_match_once(review_db, candidate_ids, caplog):
    db = review_db
    add_file(db, 21, 'Bracket.3mf')
    for i in range(100, 599):
        add_file(db, i, f'Bracket spare {i}.3mf')
    check_match(db, end(db, 'bracket.gcode'), 21)
    add_file(db, 599, 'Bracket spare 599.3mf')
    add_file(db, 600, 'Bracket spare 600.3mf')
    with caplog.at_level('WARNING', logger='core.observed_jobs'):
        job = end(db, 'BRACKET.gcode', 'Printer title')
    assert candidate_ids == [[21, *range(100, 599)], [21, *range(100, 600)]]
    check_match(db, job, None)
    assert [r.message for r in caplog.records if r.name == 'core.observed_jobs'] == [
        f'Skipped library name match for job {job}: 501 candidates']


@both
def test_audit_does_not_identify_later_controlled_file(review_db):
    from core.controlled_parts import allowed
    from modules.reporting.routes.exports import list_audit_logs

    db = review_db
    add_file(db, 21, 'Bracket.3mf', original='Private part.3mf')
    job = end(db, 'bracket.gcode')
    mark_controlled(SimpleNamespace(db=db), 21)
    actor = _principal(3, 'admin', org_id=None)
    assert not allowed(db, 'file', 21, actor)
    result = list_audit_logs(limit=50, offset=0, action='job.library_name_matched', q=None,
                             db=db, current_user=actor)
    row, = result['logs']
    assert (row['entity_type'], row['entity_id']) == ('job', job)
    assert row['details'] == {'job_id': job, 'how': 'name', '_writer': 'system'}
    assert 'Bracket' not in json.dumps(row) and 'Private part' not in json.dumps(row)


@both
def test_distinct_files_across_both_names(review_db):
    db = review_db
    add_file(db, 21, 'Bracket.gcode.3mf', original='bRACKET.3mf')
    check_match(db, end(db, 'folder/BRACKET.bgcode', 'Bracket'), 21)
    add_file(db, 22, 'renamed.3mf', original='folder\\Straße_50%.gcode')
    # A length-changing fold can miss in the SQL prefilter.
    check_match(db, end(db, 'STRASSE_50%.3mf'), None)
    check_match(db, end(db, 'STRAßE_50%.3mf'), 22)
    check_match(db, end(db, 'bracket.gcode', 'renamed'), None)
    add_file(db, 23, 'Bracket.3mf', org=None)
    check_match(db, end(db, 'BRACKET.gcode'), None)


@both
def test_printer_tenant_and_reserved_candidates(review_db):
    db = review_db
    add_file(db, 21, 'Part.3mf', org=2)
    check_match(db, end(db, 'part.gcode'), None)
    db.execute(text('DELETE FROM education_cost_center_printers WHERE printer_id=9'))
    db.execute(text('UPDATE printers SET org_id=NULL WHERE id=9'))
    add_file(db, 22, 'Part.3mf', org=1)
    check_match(db, end(db, 'part.gcode'), None)
    add_file(db, 23, 'Part.3mf', org=None)
    add_file(db, 24, 'odin-dispatch-123.gcode', org=None)
    add_file(db, 25, 'plate_1.gcode', org=None)
    check_match(db, end(db, 'odin-dispatch-123.gcode'), None)
    check_match(db, end(db, 'Metadata/plate_1.gcode'), None)
    check_match(db, end(db, 'Metadata/plate_1.gcode', 'Part'), 23)
    check_match(db, end(db, 'part.gcode', 'odin-dispatch-123'), 23)
    check_match(db, end(db, 'plate_1.gcode'), 25)


@both
def test_ineligible_files_never_affect_uniqueness(review_db):
    db = review_db
    # The real submission owns file 11 (gear.3mf) and model 12.
    add_file(db, 21, 'controlled.gcode')
    mark_controlled(SimpleNamespace(db=db), 21)
    add_file(db, 22, 'variant.gcode', model=12)
    add_file(db, 23, 'removed.gcode', state='purged')
    add_file(db, 24, 'alias.gcode')
    db.execute(text("UPDATE education_upload_operations SET final_path='/library/24' WHERE operation_id='upload-1'"))
    add_file(db, 25, 'shared.gcode')
    db.execute(text("UPDATE print_files SET stored_path='/library/21' WHERE id=25"))
    for i, stem in enumerate(('controlled', 'gear', 'variant', 'removed', 'alias', 'shared'), 31):
        check_match(db, end(db, stem), None)
        add_file(db, i, stem + '.3mf')
        check_match(db, end(db, stem), i)


@both
def test_detail_access_list_and_repeat(review_db, pro_license):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session
    from core.db import get_db
    from core.dependencies import get_current_user
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService
    from modules.jobs.routes import jobs_crud
    from modules.models_library.library_search import LibraryFilters, completed_file_jobs, file_clause

    db = review_db
    registry.register_provider('EducationPolicyProvider', EducationPolicyService())
    actor = _principal(3, 'admin')
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES(20,'Shelf bracket',1)"))
    add_file(db, 21, 'bracket.gcode', original='Bracket.3mf', model=20)
    job = end(db, 'BRACKET.3mf')
    check_match(db, job, 21)
    db.commit()

    def request_db():
        with Session(db.get_bind()) as session:
            yield session

    app = FastAPI()
    app.include_router(jobs_crud.router)
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user] = lambda: actor
    client = TestClient(app)
    url = '/jobs/' + str(job)

    def detail():
        response = client.get(url)
        assert response.status_code == 200, response.text
        assert 'name_matched_file_id' not in response.json()
        return response.json()['name_match']

    assert detail() == dict(file_id=21, file_name='Bracket.3mf', model_id=20, model_name='Shelf bracket')
    listing = client.get('/jobs').json()
    rows = listing['items'] if isinstance(listing, dict) else listing
    listed = next(row for row in rows if row['id'] == job)
    assert 'name_match' not in listed and 'name_matched_file_id' not in listed
    assert completed_file_jobs(db, actor, 21) == []
    filters = LibraryFilters(None, None, None, None, None, printed_on_printer=9)
    clause, params = file_clause(db, actor, filters)
    assert not db.execute(text('SELECT id FROM print_files WHERE id=21' + clause), params).first()
    db.commit()
    repeated = client.post(url + '/repeat')
    assert repeated.status_code == 200, repeated.text
    check_match(db, repeated.json()['new_job_id'], None)
    actor['_token_scopes'] = ['read:jobs']
    assert detail() is None
    actor['_token_scopes'].append('read:models')
    assert detail()['file_id'] == 21
    del actor['_token_scopes']
    db.execute(text('UPDATE print_files SET org_id=2 WHERE id=21'))
    db.commit()
    assert detail() is None
    db.execute(text('UPDATE print_files SET org_id=1,model_id=12 WHERE id=21'))
    db.commit()
    assert detail() is None
    db.execute(text('UPDATE print_files SET model_id=NULL WHERE id=21'))
    db.commit()
    assert detail()['model_id'] is None
    mark_controlled(SimpleNamespace(db=db), 21)
    assert detail() is None
    db.execute(text('INSERT INTO controlled_audience_members(audience_id,user_id) VALUES(1,3)'))
    db.commit()
    assert detail()['file_id'] == 21
    db.execute(text('DELETE FROM controlled_files WHERE file_id=21'))
    db.execute(text('DELETE FROM print_files WHERE id=21'))
    db.commit()
    assert detail() is None


@both
def test_failed_audit_rolls_back_the_job_and_link(review_db):
    db = review_db
    add_file(db, 21, 'Part.3mf')
    db.execute(text("INSERT INTO print_jobs(id,printer_id,filename,status,started_at,ended_at) "
                    "VALUES(999,9,'part.gcode','completed','2026-12-01 10:00:00','2026-12-01 11:00:00')"))
    db.commit()

    def refuse_audit(conn, cursor, statement, parameters, context, many):
        if 'job.library_name_matched' in statement:
            raise RuntimeError('audit unavailable')

    event.listen(db.get_bind(), 'before_cursor_execute', refuse_audit)
    try:
        with pytest.raises(RuntimeError, match='audit unavailable'), db.begin():
            link_ended_print(db, 999)
    finally:
        event.remove(db.get_bind(), 'before_cursor_execute', refuse_audit)
    assert db.scalar(text('SELECT scheduled_job_id FROM print_jobs WHERE id=999')) is None
    assert not db.scalar(text('SELECT count(*) FROM jobs WHERE printer_id=9'))


@both
@pytest.mark.parametrize('source', ['bambu', 'moonraker', 'generic'])
def test_real_end_handlers(hand_print, source, monkeypatch):
    from core import db_utils
    from modules.archives import archive
    from modules.notifications import job_events
    from modules.printers.monitors import mqtt_job_lifecycle

    # The shared hand_print fixture supplies SQLite-only raw connections.
    for module in (mqtt_job_lifecycle, job_events, archive):
        monkeypatch.setattr(module, 'get_db', db_utils.get_db)
    with hand_print.engine.begin() as db:
        db.execute(text('UPDATE printers SET api_type=:family WHERE id=551'),
                   {'family': 'prusalink' if source == 'generic' else source})
        if source == 'bambu':
            db.execute(text("UPDATE print_jobs SET filename='Metadata/plate_1.gcode',job_name='Owned' WHERE id=553"))
            add_file(db, 22, 'plate_1.3mf')
        add_file(db, 21, 'OWNED.3mf')
    hand_print.end(source, 'completed')
    hand_print.end(source, 'completed')
    with hand_print.engine.connect() as db:
        check_match(db, db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=553')).scalar_one(), 21)
