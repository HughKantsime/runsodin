"""Only point administrators to unresolved starts they can inspect."""
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from core.db import get_db
from core.dependencies import get_current_user
from modules.jobs import display_facts
from modules.printers import routes_crud
from tests.test_contracts.test_education_classes_migration import native_engine  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_idempotency_postgres import pg_engine  # noqa: F401
from tests.test_contracts.test_job_waiting_reason import OPERATOR, VIEWER, add_observed_print, add_print_claim

pytestmark = pytest.mark.parametrize('native_engine', [
    'sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql),
], indirect=True)
ADMIN = {**OPERATOR, 'role': 'admin'}
FLAG = 'dispatch_needs_recovery'


@pytest.fixture
def db(native_engine):  # noqa: F811
    with review_session(native_engine) as session:
        session.execute(text("UPDATE printers SET slot_count=4, tags='[]', shared=FALSE"))
        session.commit()
        yield session


@pytest.fixture
def client(db):
    def request_db():
        with Session(db.get_bind()) as session:
            yield session

    app = FastAPI()
    app.include_router(routes_crud.router)
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user] = lambda: ADMIN
    return TestClient(app)


def listed(client):
    response = client.get('/printers')
    assert response.status_code == 200
    rows = {row['id']: row for row in response.json()}
    assert set(rows) == {9, 10}
    return rows


def check_notes(client, expected):
    rows = listed(client)
    for printer_id, row in rows.items():
        detail = client.get(f'/printers/{printer_id}')
        assert detail.status_code == 200
        for payload in (row, detail.json()):
            if printer_id in expected:
                assert payload[FLAG] is True
            else:
                assert FLAG not in payload
    return rows


def test_only_unresolved_start_on_list_and_detail(db, client):
    add_observed_print(db)
    add_print_claim(db, 10, 992)
    check_notes(client, {10})


def count_list(engine, client):
    statements = []

    def record(conn, cursor, statement, parameters, context, many):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', record)
    try:
        listed(client)
    finally:
        event.remove(engine, 'before_cursor_execute', record)
    # Count data statements separately from the authority check's transaction control.
    queries = [s for s in statements if not s.startswith(('SAVEPOINT ', 'RELEASE SAVEPOINT '))]
    return queries, len(statements)


@pytest.mark.parametrize('actor,extra', [
    pytest.param(OPERATOR, 0, id='operator'),
    pytest.param(VIEWER, 0, id='viewer'),
    pytest.param({**ADMIN, 'group_id': None}, 1, id='global-admin'),
    pytest.param(ADMIN, 2, id='group-admin'),
])
def test_list_cost(db, client, monkeypatch, actor, extra):
    client.app.dependency_overrides[get_current_user] = lambda: actor
    if actor['role'] != 'admin':
        add_observed_print(db)
        add_print_claim(db, 10, 992)
    check_notes(client, set())
    engine = db.get_bind()
    actual, total = count_list(engine, client)
    monkeypatch.setattr(display_facts, 'recovery_printers', lambda *args: set())
    baseline, baseline_total = count_list(engine, client)
    print(f'{engine.dialect.name} queries {len(baseline)} -> {len(actual)}, all statements {baseline_total} -> {total}')
    assert len(actual) == len(baseline) + extra
    if extra:
        assert sum('FROM printer_dispatch_claims' in statement for statement in actual) == 1
    else:
        assert total == baseline_total


@pytest.mark.parametrize('actor', [
    pytest.param({**ADMIN, '_token_scopes': ['read:printers']}, id='read-only'),
    pytest.param({**VIEWER, '_auth_kind': 'display'}, id='display'),
])
def test_restricted_token(db, client, actor):
    add_print_claim(db, 9, 991)
    client.app.dependency_overrides[get_current_user] = lambda: actor
    check_notes(client, set())


@pytest.mark.parametrize('failure', ['exception', 'policy-database', 'denied', 'claim-database'])
def test_failed_hint_preserves_printers(db, client, monkeypatch, failure):
    from core import dispatch_recovery, rbac_policy

    add_print_claim(db, 9, 991)
    add_print_claim(db, 10, 992)
    baseline = listed(client)

    def fail(*args):
        raise RuntimeError('Recovery unavailable')

    def policy(session, action):
        if action == 'printers.dispatch_recovery':
            if failure == 'policy-database':
                session.execute(text('SELECT * FROM missing_hint_relation'))
            return []
        return original_policy(session, action)

    def capture(session, printer_id, *args, **kwargs):
        if printer_id == 9:
            session.execute(text('SELECT * FROM missing_hint_relation'))
        return original_capture(session, printer_id, *args, **kwargs)

    original_policy = rbac_policy.action_roles
    original_capture = dispatch_recovery.capture
    if failure == 'exception':
        monkeypatch.setattr(display_facts, 'recovery_printers', fail)
    elif failure == 'claim-database':
        monkeypatch.setattr(dispatch_recovery, 'capture', capture)
    else:
        monkeypatch.setattr(rbac_policy, 'action_roles', policy)
    rows = check_notes(client, {10} if failure == 'claim-database' else set())
    check_other_facts(rows, baseline)


def check_other_facts(rows, baseline):
    for printer_id, row in rows.items():
        assert row['org_write_allowed'] == baseline[printer_id]['org_write_allowed']
        assert row['plate_clear'] is not None


def test_failed_batch_read_preserves_printers(db, client):
    add_print_claim(db, 9, 991)
    add_print_claim(db, 10, 992)
    baseline = listed(client)
    assert all(row[FLAG] for row in baseline.values())
    engine = db.get_bind()
    failed_reads = []

    def fail_batch(conn, cursor, statement, parameters, context, many):
        if 'FROM printer_dispatch_claims' in statement and 'printer_dispatch_claims.printer_id IN' in statement:
            failed_reads.append(statement)
            cursor.execute('SELECT * FROM missing_hint_relation')

    event.listen(engine, 'before_cursor_execute', fail_batch)
    try:
        rows = listed(client)
    finally:
        event.remove(engine, 'before_cursor_execute', fail_batch)
    assert len(failed_reads) == 1
    assert all(FLAG not in row for row in rows.values())
    check_other_facts(rows, baseline)


def test_unexpected_recovery_error_warns_once(client, monkeypatch, caplog):
    def fail(*args):
        raise RuntimeError('Recovery unavailable')

    monkeypatch.setattr(display_facts, 'recovery_printers', fail)
    with caplog.at_level(logging.WARNING, logger='odin.printers'):
        listed(client)
    message = 'Unresolved-start note could not be worked out; the printer list continues without it'
    records = [record for record in caplog.records if record.getMessage() == message]
    assert len(records) == 1
    assert records[0].name == 'odin.printers'
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info[0] is RuntimeError
