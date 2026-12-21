"""WebSocket payload equivalence and per-broadcast work bounds."""
import asyncio
from copy import deepcopy
from unittest.mock import patch

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from core import db as core_db
from core.app_websocket import ConnectionManager
from modules.organizations.education_access import capability_snapshot_id
from modules.organizations.routes_controlled_parts import change_mark
from tests.test_contracts.test_controlled_parts import actor, database, mark


STATUS = {'type': 'printer_status', 'data': {
    'printer_id': 1, 'telemetry': {'job_name': 'Part', 'progress': 5}}}
REDACTED = {'type': 'printer_status', 'data': {
    'printer_id': 1, 'telemetry': {'job_name': '[controlled]', 'progress': 5}}}
JOB = {'type': 'job_failed', 'data': {'job_id': 1, 'job_name': 'Part'}}
EDUCATION = {'type': 'submission_changed', 'education_internal': True, 'data': {'id': 7}}


class Socket:
    def __init__(self):
        self.sent = []
        self.closed = None

    async def send_json(self, message):
        self.sent.append(deepcopy(message))

    async def close(self, code, reason):
        self.closed = (code, reason)


@pytest.fixture
def farm(database, enterprise_license, monkeypatch):
    engine = database.get_bind()
    monkeypatch.setattr(core_db, 'engine', engine)
    monkeypatch.setattr(core_db, 'SessionLocal', sessionmaker(bind=engine))
    monkeypatch.setattr('core.license_lock.enabled', lambda: True)
    database.execute(text('UPDATE printers SET org_id=1, shared=FALSE WHERE id=1'))
    database.execute(text("""
        INSERT INTO users(id,username,password_hash,role,group_id,is_active)
        VALUES(:id,:name,:unused,'operator',:org,:active)
    """), [dict(id=i, name=f'viewer{i}', unused='unused', org=2 if i == 4 else 1, active=i != 5)
           for i in range(3, 101)])
    database.execute(text('INSERT INTO controlled_audience_members(audience_id,user_id) VALUES(1,5)'))
    database.commit()
    return database


def control_job(db):
    change_mark(db, 'jobs', 1, mark(), actor())
    db.execute(text("UPDATE jobs SET printer_id=1,status='printing' WHERE id=1"))
    db.commit()


def viewer(db, identifier):
    principal = dict(db.execute(text(
        'SELECT id, role, group_id, is_active FROM users WHERE id=:id'
    ), {'id': identifier}).mappings().one())
    return {**principal, '_license_allowed': True, '_auth_kind': 'websocket_token',
            '_capability_snapshot_id': capability_snapshot_id(db, principal)}


def broadcast(principals, message):
    manager = ConnectionManager()
    sockets = [Socket() for _ in principals]
    manager.active = list(zip(sockets, principals))
    count = asyncio.run(manager.broadcast(deepcopy(message)))
    assert count == sum(len(ws.sent) for ws in sockets)
    return sockets


@pytest.mark.parametrize('controlled, message, expected', [
    # Member, outsider, their second sockets, legacy key with member id,
    # platform admin, other org, inactive member, stale socket of the member.
    (False, STATUS, [STATUS, STATUS, STATUS, STATUS, STATUS, STATUS, None, STATUS, STATUS]),
    (True, STATUS, [STATUS, REDACTED, STATUS, REDACTED, REDACTED, REDACTED, None, REDACTED, STATUS]),
    (True, JOB, [JOB, None, JOB, None, None, None, None, None, JOB]),
    (False, EDUCATION, [EDUCATION, EDUCATION, EDUCATION, EDUCATION, None, EDUCATION, None, None, None]),
])
def test_socket_payloads(farm, controlled, message, expected):
    if controlled:
        control_job(farm)
    member, admin, outsider, other_org, inactive = [viewer(farm, i) for i in range(1, 6)]
    legacy = {**member, '_auth_kind': 'legacy_global_api_key', '_capability_snapshot_id': None}
    stale = {**member, '_capability_snapshot_id': 'stale'}
    principals = [member, outsider, member.copy(), outsider.copy(), legacy, admin, other_org, inactive, stale]
    event = message if message == STATUS else {**message, '_audience': {'org_id': 1}}
    sockets = broadcast(principals, event)
    assert [ws.sent for ws in sockets] == [[payload] if payload else [] for payload in expected]
    assert all(ws.closed is None for ws in sockets)


def measure(db, principals, message):
    queries = []

    def record(conn, cursor, statement, parameters, *args):
        queries.append((statement, parameters))

    engine = db.get_bind()
    event.listen(engine, 'before_cursor_execute', record)
    try:
        with patch.object(asyncio, 'to_thread', wraps=asyncio.to_thread) as hops, \
                patch.object(core_db, 'SessionLocal', wraps=core_db.SessionLocal) as sessions:
            sockets = broadcast(principals, message)
    finally:
        event.remove(engine, 'before_cursor_execute', record)
    return sockets, queries, hops.call_count, sessions.call_count


def test_unrestricted_work_is_constant(farm):
    member = viewer(farm, 1)
    counts = []
    for size in (1, 10, 100):
        sockets, queries, hops, sessions = measure(farm, [member.copy() for _ in range(size)], STATUS)
        assert all(ws.sent == [STATUS] for ws in sockets)
        counts.append((len(queries), hops, sessions))
    # One printer scope lookup and one restriction check. Only scope uses an ORM session.
    assert counts == [(2, 2, 1)] * 3


@pytest.mark.parametrize('message', [STATUS, JOB])
def test_controlled_work_grows_only_with_membership_reads(farm, message):
    control_job(farm)
    users = [viewer(farm, i) for i in range(1, 101)]
    _, one, *_ = measure(farm, users[:1], message)
    _, repeated, *_ = measure(farm, [users[0].copy() for _ in users], message)
    _, distinct, *_ = measure(farm, users, message)
    assert len(repeated) == len(one)
    # This job has exactly one audience, so each additional identity needs
    # just one membership read. All reference and policy reads stay fixed.
    def non_membership(queries):
        return [sql for sql, _ in queries if 'controlled_audience_members' not in sql]
    assert non_membership(distinct) == non_membership(one)
    assert len(distinct) == len(one) + 99


def test_education_work_only_for_eligible_users(farm):
    member, admin, outsider, other_org, inactive = [viewer(farm, i) for i in range(1, 6)]
    message = {'type': 'submission_changed', 'data': {'education_internal': True}}
    principals = [member.copy() for _ in range(100)] + [
        {**member, '_capability_snapshot_id': 'stale'}, outsider, other_org,
        {**admin, '_license_allowed': False}, {**inactive, '_license_allowed': None}]
    sockets, queries, hops, sessions = measure(farm, principals, {**message, '_audience': {'org_id': 1}})
    assert all(ws.sent == [message] for ws in sockets[:100])
    assert [ws.sent for ws in sockets[100:]] == [[], [message], [], [], []]
    assert sockets[-2].closed == (4403, 'license_user_locked')
    assert sockets[-1].closed == (1013, 'license_policy_unavailable')
    assert (hops, sessions) == (1, 1)
    assert sorted(params[0] for sql, params in queries if 'FROM users' in sql) == [1, 3]


def test_education_lookup_failure_refuses_entire_event(farm, monkeypatch):
    principals = [viewer(farm, i) for i in (1, 3)]

    def fail_second(db, principal):
        if principal['id'] == 3:
            raise RuntimeError('lookup failed')
        return capability_snapshot_id(db, principal)

    looked_up = []

    def recording(db, principal):
        looked_up.append(principal['id'])
        return fail_second(db, principal)

    monkeypatch.setattr('modules.organizations.education_access.capability_snapshot_id', recording)
    assert all(ws.sent == [] for ws in broadcast(principals, EDUCATION))
    # The first user's lookup succeeded; the second one's failure still refuses both.
    assert looked_up == [1, 3]


def test_next_broadcast_reads_live_policy_and_membership(farm):
    principals = [viewer(farm, 3)]
    assert broadcast(principals, STATUS)[0].sent == [STATUS]
    control_job(farm)
    assert broadcast(principals, STATUS)[0].sent == [REDACTED]
    farm.execute(text('INSERT INTO controlled_audience_members(audience_id,user_id) VALUES(1,3)'))
    farm.commit()
    assert broadcast(principals, STATUS)[0].sent == [STATUS]
    # The job's policy itself changes between two events: nothing may be kept from the last one.
    farm.execute(text('UPDATE controlled_jobs SET audience_id=2 WHERE job_id=1'))
    farm.commit()
    assert broadcast(principals, STATUS)[0].sent == [REDACTED]
    farm.execute(text('INSERT INTO controlled_audience_members(audience_id,user_id) VALUES(2,3)'))
    farm.commit()
    assert broadcast(principals, STATUS)[0].sent == [STATUS]
