"""Bambu tag readings create purchase-ready rolls in the sync transaction."""
import logging
import re

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from core import economic_source_creation as factory
from core.spool_purchase_evidence import read_purchase
from tests.test_contracts.test_spool_rfid_identity import (
    ambiguous_roll, checklist, identity_engine, inventory, merge, postgres_server,
    report, rows, seed, sync,
)


def added_roll(engine, org):
    # Printer 2 cannot measure remaining weight, so the initial NULL is observable.
    [roll] = rows(engine, """SELECT id,qr_code,economic_birth_nonce,economic_uid,
        filament_id,tray_uuid,rfid_tag,color_hex,color_name,initial_weight_g,remaining_weight_g,
        spool_weight_g,low_stock_threshold_g,status,org_id FROM spools""")
    assert re.fullmatch('SPL-[0-9A-F]{8}', roll.qr_code)
    assert roll[4:] == (1, report()['tray_uuid'], report()['tag_uid'], '9F9F9F', 'Nardo Gray',
                        1000, None, 250, 50, 'active', org)
    assert rows(engine, 'SELECT assigned_spool_id FROM filament_slots WHERE printer_id=2') == [(roll.id,)]
    assert rows(engine, "SELECT entity_id FROM audit_logs WHERE action='inventory.rfid_created'") == [(roll.id,)]
    return roll


@pytest.mark.parametrize('org,owner', [(1, ('org', 1)), (None, ('global', 0))])
def test_tag_roll_belongs_to_printer_owner(inventory, sync, org, owner):
    with inventory.begin() as db:
        db.execute(text('UPDATE printers SET org_id=:org WHERE id=2'), {'org': org})
    sync(printer=2)
    roll = added_roll(inventory, org)
    assert roll.economic_birth_nonce and roll.economic_uid
    identity = (roll.economic_uid, 'spool', roll.id, *owner)
    assert rows(inventory, """SELECT birth_nonce,state,identity_uid,resource_kind,resource_id,
        owner_scope,owner_key FROM cost_source_lifetimes""") == [(roll.economic_birth_nonce, 'known', *identity)]
    assert rows(inventory, """SELECT identity_uid,resource_kind,resource_id,owner_scope,owner_key
        FROM cost_identities""") == [identity]


@pytest.mark.parametrize('org', [1, None])
def test_owner_can_record_purchase(inventory, sync, org):
    from modules.inventory.routes._helpers import SpoolUpdate
    from modules.inventory.routes.spools import update_spool

    with inventory.begin() as db:
        db.execute(text('UPDATE printers SET org_id=:org WHERE id=1'), {'org': org})
    sync()
    [(sid,)] = rows(inventory, 'SELECT id FROM spools')
    owner = dict(id=1, role='admin', group_id=org)
    foreign = dict(id=2, role='admin', group_id=2)
    with Session(inventory) as db:
        assert read_purchase(db, sid, owner) == dict(state='unknown', revision=0, can_write=True)
        update_spool(sid, SpoolUpdate(expected_purchase_revision=0, purchase_evidence={
            'currency': 'USD', 'price': '19.95', 'net_weight_g': '1000'}), owner, db)
    with Session(inventory) as db:
        receipt = read_purchase(db, sid, owner)
        assert (receipt['state'], receipt['revision'], receipt['price_decimal']) == ('recorded', 1, '19.95')
        assert read_purchase(db, sid, foreign) == dict(state='unavailable', can_write=False)


def test_factory_failure_keeps_roll_and_warns_once(inventory, sync, monkeypatch, caplog):
    insert = factory._insert_inside

    def fail_after_insert(*args, **kwargs):
        insert(*args, **kwargs)
        raise factory.SourceCreationError('fixture refusal')

    monkeypatch.setattr(factory, '_insert_inside', fail_after_insert)
    with caplog.at_level(logging.WARNING):
        sync(printer=2)
    roll = added_roll(inventory, 1)
    assert roll.economic_birth_nonce is None and roll.economic_uid is None
    assert rows(inventory, 'SELECT * FROM cost_source_lifetimes') == []
    assert rows(inventory, 'SELECT * FROM cost_identities') == []
    warnings = [r.getMessage() for r in caplog.records if r.name == 'modules.inventory.rfid_identity'
                and r.levelno == logging.WARNING]
    assert warnings == [f'Spool {roll.id} was added without a cost identity; its purchase cannot be recorded: fixture refusal']


def test_unpriced_tag_roll_can_merge(inventory, sync):
    source = ambiguous_roll(inventory, sync)
    [(uid,)] = rows(inventory, f'SELECT economic_uid FROM spools WHERE id={source}')
    assert uid
    assert merge(inventory, source) == dict(spool_id=56, archived_spool_id=source)
    assert rows(inventory, f'SELECT status,economic_uid,tray_uuid FROM spools WHERE id={source}') == [
        ('archived', uid, None)]
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(56,)]


def test_undo_binding_creates_unpriced_tag_roll(inventory, sync):
    from modules.inventory.routes.rfid_onboarding import UndoBinding, undo_binding

    seed(inventory)
    sync()
    [bound] = checklist(inventory)
    user = dict(id=1, role='operator', group_id=1)
    with Session(inventory) as db:
        new = undo_binding(56, UndoBinding(bound_event_id=bound['bound_event_id']), user, db)['spool_id']
        assert read_purchase(db, new, user) == dict(state='unknown', revision=0, can_write=True)
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots') == [(new,)]
    assert rows(inventory, 'SELECT tray_uuid,economic_uid FROM spools WHERE id=56') == [(None, None)]


def test_repeat_poll_runs_no_factory_sql(inventory, sync, monkeypatch):
    execute = factory._execute
    statements = []

    def observe(executor, statement, parameters=()):
        statements.append(statement)
        return execute(executor, statement, parameters)

    monkeypatch.setattr(factory, '_execute', observe)
    sync()
    assert any('INSERT INTO cost_identities' in sql for sql in statements)
    before = rows(inventory, 'SELECT id,economic_uid FROM spools')
    statements.clear()
    sync()
    assert statements == []
    assert rows(inventory, 'SELECT id,economic_uid FROM spools') == before


def test_taken_qr_retries_with_a_fresh_code(inventory, sync, monkeypatch):
    seed(inventory, sealed=False)
    create = factory._create_spool
    codes = []

    def collide_once(executor, values, **kwargs):
        codes.append(values['qr_code'])
        if len(codes) == 1:
            factory._execute(executor, 'UPDATE spools SET qr_code=? WHERE id=56', (codes[0],))
        return create(executor, values, **kwargs)

    monkeypatch.setattr(factory, '_create_spool', collide_once)
    sync()
    assert len(codes) == 2 and codes[0] != codes[1]
    # Spool 56 took the first code; the new roll has the second. Do not rely on id order.
    assert rows(inventory, 'SELECT qr_code FROM spools WHERE id=56') == [(codes[0],)]
    assert rows(inventory, 'SELECT qr_code FROM spools WHERE id<>56') == [(codes[1],)]
    assert rows(inventory, 'SELECT state FROM cost_source_lifetimes') == [('known',)]
