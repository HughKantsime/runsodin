"""Jobs list and detail share library match visibility on both databases."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from core.db import get_db
from core.dependencies import get_current_user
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


@both
def test_list_matches_detail_for_each_caller(client, review_db):
    db = review_db
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES "
                    "(20,'Bracket',1),(21,'Restricted model',1),(22,'Foreign model',2)"))
    add_file(db, 31, 'slice.gcode', original='Bracket.3mf', model=20)
    add_file(db, 32, 'Loose.gcode')
    add_file(db, 33, 'Foreign.gcode', org=2)
    add_file(db, 34, 'Restricted.gcode', model=21)
    add_file(db, 35, 'Gone.gcode', state='purged')
    add_file(db, 36, 'Marked.gcode')
    db.execute(text('UPDATE models SET print_file_id=36 WHERE id=21'))
    add_file(db, 37, 'Foreign-model.gcode', model=22)
    add_job(db, 100)
    for file_id in range(31, 38):
        add_job(db, 70 + file_id, file_id)
    # File 34 is unmarked, but its model's primary file (36) is restricted.
    mark_controlled(SimpleNamespace(db=db), 36, members=(1,))

    local = {31, 32}
    for actor, visible in [
        (_principal(3, 'admin'), local),
        (_principal(2, 'operator'), local),
        (_principal(5, 'viewer', 2), {33}),
        (_principal(1), local | {34, 36}),
        (_principal(4), local),
        (dict(_principal(1), _token_scopes=['read:jobs']), set()),
        (dict(_principal(1), _token_scopes=['read:jobs', 'read:models']), local | {34, 36}),
    ]:
        client.app.dependency_overrides[get_current_user] = lambda: actor
        response = client.get('/api/jobs')
        assert response.status_code == 200, response.text
        rows = response.json()
        assert set(range(100, 108)) <= {row['id'] for row in rows}
        for row in rows:
            detail = client.get(f"/api/jobs/{row['id']}")
            assert detail.status_code == 200, detail.text
            assert row['name_match'] == detail.json()['name_match']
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
