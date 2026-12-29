"""A local assignment can settle only prints from the same tray observation."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from tests.test_contracts.test_spool_rfid_identity import (
    identity_engine, inventory, postgres_server, rows, seed, sync,
)
from tests.test_contracts.test_tray_identity import FIXTURES, USER, print_case, slot

pytestmark = pytest.mark.parametrize('sync', ['monitor'], indirect=True)
SLOT = '/printers/1/slots/1'
OTHER = '/printers/1/slots/2'
CHANGED = 'The tray changed. Nothing was assigned or charged.'


@pytest.fixture
def client(inventory, sync):
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.inventory.routes.filament_slots import router

    seed(inventory, sealed=False)
    sync(FIXTURES['tagless'])
    app = FastAPI()
    app.include_router(router)

    def database():
        with Session(inventory) as db:
            yield db

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: dict(USER, role='operator')
    with TestClient(app) as api:
        yield api


def assign(client, spool=56, path=SLOT, state=None, status=200):
    params = dict(spool_id=spool, confirmed=True)
    if state is not None:
        params['charge_earlier_state'] = state
    result = client.post(path + '/assign', params=params)
    assert result.status_code == status, result.text
    return result.json()


def uncharged(client, path=SLOT):
    result = client.get(path + '/uncharged-prints')
    assert result.status_code == 200, result.text
    return result.json()


def audit(inventory, action):
    with inventory.connect() as c:
        details = c.execute(text('SELECT details FROM audit_logs WHERE action=:action'),
                            dict(action=action)).scalar_one()
    return json.loads(details) if isinstance(details, str) else details


def assert_unchanged(inventory):
    assert rows(inventory, 'SELECT accounting_state,accounting_reason FROM print_archives') == [
        ('unresolved', 'no_bound_spool')]
    assert not rows(inventory, 'SELECT * FROM spool_usage')
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools WHERE id=56') == [(1000,)]


def test_charge_and_audit(client, inventory):
    assert print_case(inventory)[:2] == ('unresolved', 'no_bound_spool')
    state = slot(inventory)['observed_state']
    assert uncharged(client) == dict(observed_state=state, count=1, grams=165.89)
    result = assign(client, state=state)
    assert result['offered_archive_ids'] == result['charged_archive_ids'] == [129]
    assert slot(inventory)['spool_confirmed']
    assert slot(inventory)['assigned_spool_id'] == 56
    assert rows(inventory, 'SELECT accounting_state FROM print_archives') == [('accounted',)]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools')[0][0] == pytest.approx(834.11)
    assert audit(inventory, 'filament.earlier_prints_charged') == dict(_writer='system',
        printer_id=1, slot_number=1, observed_state=state, spool_id=56,
        offered_archive_ids=[129], charged_archive_ids=[129])
    assert not rows(inventory, 'SELECT * FROM tray_confirmations')


def test_leave_in_queue(client, inventory):
    assert print_case(inventory)[1] == 'no_bound_spool'
    assign(client)
    assert slot(inventory)['spool_confirmed']
    assert not rows(inventory, 'SELECT * FROM tray_confirmations')
    assert not rows(inventory, "SELECT id FROM audit_logs WHERE action='filament.earlier_prints_charged'")
    assert_unchanged(inventory)


def test_different_observation(client, inventory, sync):
    assert print_case(inventory)[1] == 'no_bound_spool'
    before = slot(inventory)['observed_state']
    sync({**FIXTURES['grey'], 'tray_type': 'PLA'})
    state = slot(inventory)['observed_state']
    assert state != before
    assert not slot(inventory)['spool_change_pending']
    assert uncharged(client)['count'] == 0
    result = assign(client, state=state)
    assert result['offered_archive_ids'] == result['charged_archive_ids'] == []
    assert_unchanged(inventory)


def test_already_assigned_cannot_offer_or_charge(client, inventory):
    seed(inventory, 57, sealed=False)
    print_case(inventory)
    state = uncharged(client)['observed_state']
    assign(client)
    assert uncharged(client) == dict(observed_state=state, count=0, grams=0)
    assert assign(client, 57, state=state, status=409)['detail'] == CHANGED
    assert slot(inventory)['assigned_spool_id'] == 56
    assert_unchanged(inventory)


def test_stale_or_invalid_state(client, inventory):
    print_case(inventory)
    assert assign(client, state='a' * 32, status=409)['detail'] == CHANGED
    assign(client, state='Z' * 32, status=422)
    assert slot(inventory)['assigned_spool_id'] is None
    assert_unchanged(inventory)


def test_pending_change_blocks_both_choices(client, inventory, sync):
    print_case(inventory)
    sync(FIXTURES['grey'])
    assert slot(inventory)['spool_change_pending']
    state = uncharged(client)
    assert state['count'] == 0
    assert assign(client, state=state['observed_state'], status=409)['detail'] == CHANGED
    assert assign(client, status=409)['detail'] == client.post(SLOT + '/confirm').json()['detail']
    assert slot(inventory)['assigned_spool_id'] is None
    assert_unchanged(inventory)


def test_inactive_spool(client, inventory):
    print_case(inventory)
    with inventory.begin() as c:
        c.execute(text("UPDATE spools SET status='archived' WHERE id=56"))
    assert assign(client, state=slot(inventory)['observed_state'], status=409)['detail'] == 'Select an active spool'
    assert slot(inventory)['assigned_spool_id'] is None
    assert_unchanged(inventory)


def another_print(inventory, mapping=(0, 1), first_grams=15):
    from modules.archives.attempt_accounting import capture_attempt_spools, account_archive

    materials = [dict(used_grams=g) for g in (first_grams, 35)[:len(mapping)]]
    with inventory.begin() as c:
        c.execute(text("""INSERT INTO print_files(id,filename,org_id,filament_weight_grams,filaments_json)
            VALUES(9,'two.3mf',1,:total,:materials)"""),
            dict(total=50 if len(mapping) == 2 else first_grams, materials=json.dumps(materials)))
        c.execute(text("""INSERT INTO jobs(id,item_name,status,printer_id,charged_to_org_id,print_file_id,ams_mapping)
            VALUES(88,'two','completed',1,1,9,:mapping)"""), dict(mapping=json.dumps(mapping)))
        c.execute(text("""INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at)
            VALUES(130,1,88,'running',CURRENT_TIMESTAMP)"""))
        assert capture_attempt_spools(c, 130, 1, source='fixture')
        snapshot = c.execute(text('SELECT spool_snapshot FROM print_jobs WHERE id=130')).scalar_one()
        c.execute(text("""INSERT INTO print_archives(id,print_job_id,printer_id,job_id,print_name,status,ownership_state,org_id)
            VALUES(130,130,1,88,'two','completed','known',1)"""))
        outcome, reason, _ = account_archive(c, archive_id=130, print_job_id=130, printer_id=1,
            snapshot_json=snapshot, scheduled_job_id=88, measured_grams=None, success=True)
        c.execute(text('UPDATE print_archives SET accounting_state=:state,accounting_reason=:reason WHERE id=130'),
                  dict(state=outcome, reason=reason))
    return outcome, reason


def two_trays(inventory, sync):
    seed(inventory, 57, sealed=False)
    sync(trays=[FIXTURES['tagless'], {**FIXTURES['tagless'], 'id': '1'}])


def test_two_slots_lock_spools_in_order_before_archive(client, inventory, sync):
    two_trays(inventory, sync)
    assign(client, 56, OTHER)
    assert another_print(inventory) == ('unresolved', 'no_bound_spool')
    locks = []

    @event.listens_for(inventory, 'before_cursor_execute')
    def record(connection, cursor, statement, parameters, context, many):
        if statement.startswith(('UPDATE spools SET id=id', 'UPDATE print_archives SET id=id')):
            value = next(iter(parameters.values())) if isinstance(parameters, dict) else parameters[0]
            locks.append((statement.split()[1], value))

    state = uncharged(client)
    assert state['grams'] == 15
    assert assign(client, 57, state=state['observed_state'])['charged_archive_ids'] == [130]
    assert locks[:3] == [('spools', 56), ('spools', 57), ('print_archives', 130)]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage ORDER BY spool_id') == [(56, 35), (57, 15)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools ORDER BY id') == [(965,), (985,)]


@pytest.mark.parametrize('leave', [False, True])
def test_two_unbound_trays_are_never_offered_even_after_assignment(client, inventory, sync, leave):
    two_trays(inventory, sync)
    assert another_print(inventory) == ('unresolved', 'no_bound_spool')
    state = uncharged(client)
    assert state['count'] == 0
    if leave:
        assign(client)
    else:
        result = assign(client, state=state['observed_state'])
        assert result['offered_archive_ids'] == result['charged_archive_ids'] == []
    other = uncharged(client, OTHER)
    assert other['count'] == 0
    assert assign(client, 57, OTHER, other['observed_state'])['charged_archive_ids'] == []
    assert not rows(inventory, 'SELECT * FROM tray_confirmations')
    assert_unchanged(inventory)


def test_no_repeat_and_later_bound_print_charges_normally(client, inventory):
    from modules.archives.attempt_accounting import account_archive

    print_case(inventory)
    state = slot(inventory)['observed_state']
    assert assign(client, state=state)['charged_archive_ids'] == [129]
    assign(client, state=state, status=409)
    with inventory.begin() as c:
        snapshot = c.execute(text('SELECT spool_snapshot FROM print_jobs WHERE id=129')).scalar_one()
        assert account_archive(c, archive_id=129, print_job_id=129, printer_id=1,
            snapshot_json=snapshot, scheduled_job_id=87, measured_grams=None, success=True,
            late_spools={1: 56})[:2] == ('accounted', 'attempt_already_accounted')
    assert another_print(inventory, mapping=(0,)) == ('accounted', None)
    assert rows(inventory, 'SELECT print_job_id,spool_id,weight_used_g FROM spool_usage ORDER BY print_job_id') == [
        (129, 56, 165.89), (130, 56, 15)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools')[0][0] == pytest.approx(819.11)


def test_mid_print_correction_never_binds_the_unassigned_start(client, inventory):
    seed(inventory, 57, sealed=False)

    def correct():
        state = uncharged(client)['observed_state']
        assert assign(client, state=state)['charged_archive_ids'] == []
        assign(client, 57)

    assert print_case(inventory, after_capture=correct)[1] == 'no_bound_spool'
    assert slot(inventory)['assigned_spool_id'] == 57
    assert not rows(inventory, 'SELECT * FROM tray_confirmations')
    assert_unchanged(inventory)


def test_prior_confirmation_is_neither_read_nor_replaced(client, inventory):
    seed(inventory, 57, sealed=False)
    state = slot(inventory)['observed_state']
    with inventory.begin() as c:
        c.execute(text("""INSERT INTO tray_confirmations(state_id,slot_id,decision,spool_id)
            VALUES(:state,:slot,'new',57)"""), dict(state=state, slot=slot(inventory)['id']))

    @event.listens_for(inventory, 'before_cursor_execute')
    def no_confirmations(connection, cursor, statement, parameters, context, many):
        assert 'tray_confirmations' not in statement.lower()

    assert print_case(inventory)[1] == 'no_bound_spool'
    assert uncharged(client)['count'] == 1
    assert assign(client, state=state)['charged_archive_ids'] == [129]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]


def test_shared_printer_allows_assignment_but_hides_earlier_prints(client, inventory):
    print_case(inventory)
    state = slot(inventory)['observed_state']
    with inventory.begin() as c:
        c.execute(text('UPDATE printers SET shared=false,org_id=2 WHERE id=1'))
        c.execute(text('UPDATE print_archives SET org_id=2 WHERE id=129'))
    assert client.get(SLOT + '/uncharged-prints').status_code == 404
    with inventory.begin() as c:
        c.execute(text('UPDATE printers SET shared=true WHERE id=1'))
    assert uncharged(client) == dict(observed_state=state, count=0, grams=None)
    assign(client, state=state, status=404)
    assert slot(inventory)['assigned_spool_id'] is None
    assert not rows(inventory, "SELECT id FROM audit_logs WHERE action='filament.earlier_prints_charged'")
    assert_unchanged(inventory)
    assign(client)
    assert slot(inventory)['assigned_spool_id'] == 56
    assert slot(inventory)['spool_confirmed']
    assert_unchanged(inventory)


def test_foreign_archive_not_offered(client, inventory):
    print_case(inventory)
    with inventory.begin() as c:
        c.execute(text('UPDATE print_archives SET org_id=2 WHERE id=129'))
    state = uncharged(client)
    assert state['count'] == 0
    assert assign(client, state=state['observed_state'])['offered_archive_ids'] == []
    assert_unchanged(inventory)


def test_null_owners_match(client, inventory):
    print_case(inventory)
    with inventory.begin() as c:
        c.execute(text('UPDATE printers SET org_id=NULL WHERE id=1'))
        c.execute(text('UPDATE print_archives SET org_id=NULL WHERE id=129'))
        c.execute(text('UPDATE spools SET org_id=NULL WHERE id=56'))
    state = uncharged(client)
    assert state['count'] == 1
    assert assign(client, state=state['observed_state'])['charged_archive_ids'] == [129]


def test_failed_audit_rolls_back_assignment_and_charge(client, inventory, monkeypatch):
    from core import dependencies

    def fail(*args, **kwargs):
        raise RuntimeError('fixture audit failure')

    print_case(inventory)
    monkeypatch.setattr(dependencies, 'log_audit', fail)
    with pytest.raises(RuntimeError, match='fixture audit failure'):
        assign(client, state=slot(inventory)['observed_state'])
    assert slot(inventory)['assigned_spool_id'] is None
    assert rows(inventory, 'SELECT location_printer_id FROM spools') == [(None,)]
    assert_unchanged(inventory)


def test_pending_catch_up_keeps_train_response_and_audit(client, inventory, sync):
    assign(client)
    sync(FIXTURES['grey'])
    assert print_case(inventory)[1] == 'spool_change_pending'
    state = slot(inventory)['observed_state']
    body = dict(observed_state=state, decision='same')
    result = client.post(SLOT + '/confirm-identity', json=body)
    assert result.json() == dict(success=True, **body, spool_id=56, spool_change_pending=False, replayed=False)
    assert client.post(SLOT + '/confirm-identity', json=body).json() == {**result.json(), 'replayed': True}
    details = audit(inventory, 'tray_identity.confirmed')
    assert details.pop('observed')
    assert details == dict(_writer='system', printer_id=1, slot_number=1, **body, previous_spool_id=56,
                           spool_id=56, reconciled_archive_ids=[129])
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]


def test_plain_assign_remains_unconfirmed(client, inventory):
    result = client.post(SLOT + '/assign?spool_id=56')
    assert result.json() == dict(success=True, message='Spool assigned, awaiting confirmation')
    assert slot(inventory)['assigned_spool_id'] == 56
    assert not slot(inventory)['spool_confirmed']


def test_missing_estimate_charges_only_the_known_print(client, inventory, sync):
    two_trays(inventory, sync)
    assign(client, 57, OTHER)
    assert print_case(inventory)[1] == 'no_bound_spool'
    assert another_print(inventory, first_grams=None)[1] == 'no_bound_spool'
    state = slot(inventory)['observed_state']
    assert uncharged(client) == dict(observed_state=state, count=2, grams=None)
    result = assign(client, state=state)
    assert result['offered_archive_ids'] == [129, 130]
    assert result['charged_archive_ids'] == [129]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]
    assert rows(inventory, 'SELECT accounting_state,accounting_reason FROM print_archives WHERE id=130') == [
        ('unresolved', 'unknown_material_quantity')]


def test_missing_observation_then_matching_hold(client, inventory):
    print_case(inventory)
    observed = slot(inventory)['observed_state']
    with inventory.begin() as c:
        c.execute(text('UPDATE filament_slots SET tray_observation=NULL WHERE printer_id=1'))
    assert uncharged(client) == dict(observed_state=None, count=0, grams=0)
    with inventory.begin() as c:
        c.execute(text('UPDATE filament_slots SET tray_observation=:state WHERE printer_id=1'),
                  dict(state=json.dumps(dict(id='b' * 32, hold_id=observed, pending=False))))
    assert uncharged(client) == dict(observed_state='b' * 32, count=1, grams=165.89)
    assert assign(client, state='b' * 32)['charged_archive_ids'] == [129]


def test_settlement_after_selection_is_not_overwritten(client, inventory, monkeypatch):
    from modules.inventory.routes import filament_slots

    print_case(inventory)
    move = filament_slots.assign_slot

    def settled_before_archive_lock(db, *args):
        move(db, *args)
        db.execute(text("""UPDATE print_archives SET accounting_state='accounted',
            accounting_reason='attempt_already_accounted' WHERE id=129"""))

    monkeypatch.setattr(filament_slots, 'assign_slot', settled_before_archive_lock)
    result = assign(client, state=slot(inventory)['observed_state'])
    assert result['offered_archive_ids'] == [129]
    assert result['charged_archive_ids'] == []
    assert rows(inventory, 'SELECT accounting_state,accounting_reason FROM print_archives') == [
        ('accounted', 'attempt_already_accounted')]
    assert not rows(inventory, 'SELECT * FROM spool_usage')


@pytest.mark.parametrize('decision', ['same', 'new'])
def test_changed_other_tray_excludes_the_print_even_after_confirmation(client, inventory, sync, decision):
    two_trays(inventory, sync)
    assign(client, 57, OTHER)
    assert another_print(inventory)[1] == 'no_bound_spool'
    assert uncharged(client)['count'] == 1
    sync(trays=[FIXTURES['tagless'], {**FIXTURES['grey'], 'id': '1'}])
    observation = rows(inventory, 'SELECT tray_observation FROM filament_slots WHERE slot_number=2')[0][0]
    assert json.loads(observation)['pending']
    assert uncharged(client)['count'] == 0
    other = uncharged(client, OTHER)
    body = dict(observed_state=other['observed_state'], decision=decision)
    if decision == 'new':
        seed(inventory, 58, sealed=False)
        body['spool_id'] = 58
    response = client.post(OTHER + '/confirm-identity', json=body)
    assert response.status_code == 200, response.text
    state = uncharged(client)
    assert state['count'] == 0
    result = assign(client, state=state['observed_state'])
    assert result['offered_archive_ids'] == result['charged_archive_ids'] == []
    assert_unchanged(inventory)


def test_other_tray_change_after_selection_still_blocks_charge(client, inventory, sync, monkeypatch):
    from modules.inventory.routes import filament_slots

    two_trays(inventory, sync)
    assign(client, 57, OTHER)
    assert another_print(inventory)[1] == 'no_bound_spool'
    move = filament_slots.assign_slot

    def changed_before_archive_lock(db, *args):
        move(db, *args)
        db.execute(text('UPDATE filament_slots SET tray_observation=:state WHERE printer_id=1 AND slot_number=2'),
                   dict(state=json.dumps(dict(id='b' * 32, pending=True))))

    monkeypatch.setattr(filament_slots, 'assign_slot', changed_before_archive_lock)
    result = assign(client, state=slot(inventory)['observed_state'])
    assert result['offered_archive_ids'] == [130]
    assert result['charged_archive_ids'] == []
    assert_unchanged(inventory)
