"""Jobs list and detail share library match visibility on both databases."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from core.controlled_parts import allowed, file_visibility
from core.db import get_db
from core.dependencies import get_current_user
from core.observed_jobs import _LIBRARY_FILE, visible_name_matches
from core.rbac import check_org_access, is_scoped_token, token_scope_granted
from core.registry import registry
from modules.jobs.routes import jobs_crud
from modules.organizations.services import EducationPolicyService
from tests.test_contracts.test_education_review_workflow import _principal
from tests.test_contracts.test_observed_print_name_match import (
    add_file, both, native_engine, pg_engine, review_db,
)
from tests.test_contracts.test_plate_cache_routes import mark_controlled


@pytest.fixture
def client(review_db, pro_license, monkeypatch):
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())

    def request_db():
        with Session(review_db.get_bind()) as session:
            yield session

    app = FastAPI()
    app.include_router(jobs_crud.router, prefix='/api')
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user] = lambda: _principal(2, 'operator')
    return TestClient(app)


def add_job(db, job_id, file_id=None):
    # Shared history lets both organizations see the job independently of the file.
    db.execute(text("INSERT INTO jobs(id,item_name,status,name_matched_file_id) "
                    "VALUES(:job,'Printer start','completed',:file)"), dict(job=job_id, file=file_id))


@pytest.fixture
def match_db(review_db):
    db = review_db
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES "
                    "(20,'Bracket',1),(21,'Restricted model',1),(22,'Foreign model',2),(23,'Variants',1)"))
    add_file(db, 31, 'slice.gcode', original='Bracket.3mf', model=20)
    add_file(db, 32, 'Loose.gcode')
    add_file(db, 33, 'Foreign.gcode', org=2)
    add_file(db, 34, 'Restricted.gcode', model=21)
    add_file(db, 35, 'Gone.gcode', state='purged')
    add_file(db, 36, 'Marked.gcode')
    db.execute(text('UPDATE models SET print_file_id=36 WHERE id=21'))
    add_file(db, 37, 'Foreign-model.gcode', model=22)
    # Only the sibling is marked. Neither variant is the model's primary file.
    add_file(db, 38, 'Unmarked.gcode', model=23)
    add_file(db, 39, 'Sibling.gcode', model=23)
    add_job(db, 100)
    for file_id in range(31, 39):
        add_job(db, 70 + file_id, file_id)
    # File 34 is unmarked, but its model's primary file (36) is restricted.
    mark_controlled(SimpleNamespace(db=db), 36, members=(1,))
    db.execute(text("INSERT INTO controlled_files(file_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
                    "SELECT 39,label,audience_id,printer_tag,retention_days,reason,marked_at "
                    "FROM controlled_files WHERE file_id=36"))
    db.commit()
    return db


def callers():
    local = {31, 32}
    member = local | {34, 36, 38}
    return [
        (_principal(3, 'admin'), local),
        (_principal(2, 'operator'), local),
        (_principal(5, 'viewer', 2), {33}),
        (_principal(1), member),
        (_principal(4), local),
        (dict(_principal(1), _token_scopes=['read:jobs']), set()),
        (dict(_principal(1), _token_scopes=['read:jobs', 'read:models']), member),
    ]


def old_match_visible(db, file_id, actor):
    """Use the original per-model policy independently of the two HTTP routes."""
    if is_scoped_token(actor) and not token_scope_granted(actor.get('_token_scopes') or [], 'read:models'):
        return False
    visible, params = file_visibility(actor, 'f.id')
    row = db.execute(text('SELECT f.filename,f.original_filename,f.org_id,m.id AS model_id,m.org_id AS model_org '
                          + _LIBRARY_FILE + ' AND f.id=:file AND (' + visible + ')'),
                     {**params, 'file': file_id}).first()
    if not row or not (row.original_filename or row.filename) or not check_org_access(actor, row.org_id):
        return False
    return row.model_id is None or (
        check_org_access(actor, row.model_org) and allowed(db, 'model', row.model_id, actor)
    )


@both
def test_batched_matches_follow_per_model_policy(match_db):
    db = match_db
    db.execute(text("INSERT INTO users(id,username,password_hash,role,is_active,group_id) "
                    "VALUES(6,'inactive','fixture','viewer',FALSE,1)"))
    db.execute(text('INSERT INTO controlled_audience_members(audience_id,user_id) VALUES(1,6)'))
    actors = [actor for actor, _ in callers()] + [
        dict(_principal(1), _auth_kind='legacy_global_api_key'),
        dict(_principal(1), _auth_kind='display'),
        dict(_principal(6), is_active=False),
    ]
    for file_id in db.execute(text('SELECT id FROM print_files ORDER BY id')).scalars().all():
        for actor in actors:
            expected = old_match_visible(db, file_id, actor)
            actual = visible_name_matches(db, [file_id], actor).get(file_id)
            assert (actual is not None) == expected, (file_id, actor)


@both
def test_list_matches_detail_for_each_caller(client, match_db):
    for actor, visible in callers():
        client.app.dependency_overrides[get_current_user] = lambda: actor
        response = client.get('/api/jobs')
        assert response.status_code == 200, response.text
        rows = response.json()
        assert set(range(100, 109)) <= {row['id'] for row in rows}
        for row in rows:
            detail = client.get(f"/api/jobs/{row['id']}")
            assert detail.status_code == 200, detail.text
            assert row['name_match'] == detail.json()['name_match']
            if row['id'] == 108:
                assert row['name_match'] == (
                    dict(file_id=38, file_name='Unmarked.gcode', model_id=23, model_name='Variants')
                    if 38 in visible else None
                )
            assert 'name_matched_file_id' not in row
        assert {row['name_match']['file_id'] for row in rows if row['name_match']} == visible
        if 31 not in visible:
            assert 'Bracket' not in response.text
            assert 'Loose.gcode' not in response.text
        if 33 not in visible:
            assert 'Foreign.gcode' not in response.text
        if 34 not in visible:
            assert 'Restricted model' not in response.text
            assert 'Restricted.gcode' not in response.text
            assert 'Marked.gcode' not in response.text
        if 38 not in visible:
            assert 'Variants' not in response.text
            assert 'Unmarked.gcode' not in response.text
        assert 'Foreign model' not in response.text
        assert 'Foreign-model.gcode' not in response.text


@both
def test_matched_page_adds_two_statements(client, review_db):
    db = review_db
    engine = db.get_bind()
    for model_id in range(20, 25):
        db.execute(text("INSERT INTO models(id,name,org_id) VALUES(:id,'Bracket',1)"), {'id': model_id})
    for i in range(20):
        add_file(db, 30 + i, f'Bracket-{i}.gcode', model=20 + i % 5)
        add_job(db, 100 + i)
    # Keep controlled checks active so a per-model lookup cannot hide behind an empty policy cache.
    mark_controlled(SimpleNamespace(db=db), 30, members=(2,))

    def measure(count):
        statements = []

        def capture(conn, cursor, statement, parameters, context, many):
            statements.append(statement)

        event.listen(engine, 'before_cursor_execute', capture)
        try:
            response = client.get('/api/jobs?limit=50')
        finally:
            event.remove(engine, 'before_cursor_execute', capture)
        assert response.status_code == 200, response.text
        assert {row['name_match']['file_id'] for row in response.json() if row['name_match']} == set(range(30, 30 + count))
        return len(statements)

    measure(0)  # warm up
    baseline = measure(0)
    for count in (1, 20):
        db.execute(text('UPDATE jobs SET name_matched_file_id=id-70 WHERE id BETWEEN 100 AND :last'),
                   {'last': 99 + count})
        db.commit()
        assert measure(count) == baseline + 2
