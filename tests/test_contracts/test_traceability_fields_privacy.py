"""Field authors have a personal export even when they did not inspect the job."""
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.traceability_privacy import erase_personal, export_personal
from tests.test_contracts.test_traceability import world
from tests.test_contracts.test_traceability_fields import LOT, RECORD, define, enter
from tests.test_contracts.test_controlled_traceability_merge import mark_file


def test_personal_values_only_and_one_audit_per_changed_record(world):
    client, engine, user, *_ = world
    a,b,c = define(client, [LOT, dict(LOT, label='Note'), dict(LOT, label='Count', kind='number')])
    enter(client, {a['key']:'a@example.test checked it', c['key']:12})
    user['id'] = 2
    original = enter(client, {b['key']:'A@example.test approved'})
    with Session(engine) as db:
        personal = export_personal(db, 1)
        assert sorted(v['value'] for v in personal[0]['custom_fields']) == ['12', 'a@example.test checked it']
        erase_personal(db, 1, {'a@example.test'})
        db.commit()
        assert not export_personal(db, 1)
        assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='traceability.erased'")) == 1
    result = client.get(RECORD).json()
    assert result['snapshot_sha256'] == original['snapshot_sha256']
    assert [(v['value'],v['entered_by']) for v in result['custom_fields']] == [
        ('[deleted-user] checked it', None), ('[deleted-user] approved', 2), ('12', None)]


def test_personal_export_respects_controlled_visibility(world):
    client, engine, user, *_ = world
    enter(client, {define(client, [LOT])[0]['key']:'private'})
    mark_file(engine)
    with Session(engine) as db:
        assert export_personal(db, 1, user) == []
