"""A local assignment can settle only prints from the same tray observation."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_spool_rfid_identity import (
    identity_engine, inventory, postgres_server, rows, seed, sync,
)
from tests.test_contracts.test_tray_identity import FIXTURES, USER, print_case, slot

pytestmark = pytest.mark.parametrize('sync', ['monitor'], indirect=True)
SLOT = '/printers/1/slots/1'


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


def bind(client, spool=56, path=SLOT):
    assert client.post(f'{path}/assign?spool_id={spool}').status_code == 200


def confirm(client, inventory, charge):
    result = client.post(SLOT + '/confirm-identity', json=dict(
        observed_state=slot(inventory)['observed_state'], decision='same', charge_earlier=charge))
    assert result.status_code == 200, result.text
    return result.json()


def uncharged(client):
    result = client.get(SLOT + '/uncharged-prints')
    assert result.status_code == 200, result.text
    return result.json()


def assert_unchanged(inventory):
    assert rows(inventory, 'SELECT accounting_state,accounting_reason FROM print_archives') == [
        ('unresolved', 'no_bound_spool')]
    assert not rows(inventory, 'SELECT * FROM spool_usage')
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools WHERE id=56') == [(1000,)]


def test_charge_and_audit(client, inventory):
    assert print_case(inventory)[:2] == ('unresolved', 'no_bound_spool')
    bind(client)
    assert confirm(client, inventory, True)['reconciled_archive_ids'] == [129]
    assert slot(inventory)['spool_confirmed']
    assert rows(inventory, 'SELECT accounting_state FROM print_archives') == [('accounted',)]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools')[0][0] == pytest.approx(834.11)
    details = rows(inventory, "SELECT details FROM audit_logs WHERE action='tray_identity.confirmed'")[0][0]
    audit = json.loads(details) if isinstance(details, str) else details
    assert audit['charge_earlier'] is True and audit['reconciled_archive_ids'] == [129]


def test_leave_in_queue(client, inventory):
    assert print_case(inventory)[1] == 'no_bound_spool'
    bind(client)
    assert confirm(client, inventory, False)['reconciled_archive_ids'] == []
    assert slot(inventory)['spool_confirmed']
    bind(client)
    assert confirm(client, inventory, False)['replayed']
    assert slot(inventory)['spool_confirmed']
    assert_unchanged(inventory)


def test_different_observation(client, inventory, sync):
    assert print_case(inventory)[1] == 'no_bound_spool'
    before = slot(inventory)['observed_state']
    sync({**FIXTURES['grey'], 'tray_type': 'PLA'})
    assert slot(inventory)['observed_state'] != before
    assert not slot(inventory)['spool_change_pending']
    bind(client)
    assert uncharged(client)['count'] == 0
    assert confirm(client, inventory, True)['reconciled_archive_ids'] == []
    assert_unchanged(inventory)


def two_slot_print(inventory, first_grams=15):
    from modules.archives.attempt_accounting import capture_attempt_spools, account_archive

    with inventory.begin() as c:
        c.execute(text("""INSERT INTO print_files(id,filename,org_id,filament_weight_grams,filaments_json)
            VALUES(9,'two.3mf',1,50,:materials)"""), dict(materials=json.dumps([dict(used_grams=first_grams), dict(used_grams=35)])))
        c.execute(text("""INSERT INTO jobs(id,item_name,status,printer_id,charged_to_org_id,print_file_id,ams_mapping)
            VALUES(88,'two','completed',1,1,9,'[0,1]')"""))
        c.execute(text("""INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at)
            VALUES(130,1,88,'running',CURRENT_TIMESTAMP)"""))
        assert capture_attempt_spools(c, 130, 1, source='fixture')
        snapshot = c.execute(text('SELECT spool_snapshot FROM print_jobs WHERE id=130')).scalar_one()
        c.execute(text("""INSERT INTO print_archives(id,print_job_id,printer_id,job_id,print_name,status,ownership_state,org_id)
            VALUES(130,130,1,88,'two','completed','known',1)"""))
        outcome, reason, _ = account_archive(c, archive_id=130, print_job_id=130, printer_id=1,
            snapshot_json=snapshot, scheduled_job_id=88, measured_grams=None, success=True)
        assert (outcome, reason) == ('unresolved', 'no_bound_spool')
        c.execute(text('UPDATE print_archives SET accounting_state=:state,accounting_reason=:reason WHERE id=130'),
                  dict(state=outcome, reason=reason))


def test_two_slots(client, inventory, sync):
    seed(inventory, 57, sealed=False)
    sync(trays=[FIXTURES['tagless'], {**FIXTURES['tagless'], 'id': '1'}])
    bind(client, 57, '/printers/1/slots/2')
    two_slot_print(inventory)
    bind(client)
    assert uncharged(client)['grams'] == 15
    assert confirm(client, inventory, True)['reconciled_archive_ids'] == [130]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage ORDER BY spool_id') == [(56, 15), (57, 35)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools ORDER BY id') == [(985,), (965,)]


def test_partial_confirmation_waits_for_the_other_tray(client, inventory, sync):
    seed(inventory, 57, sealed=False)
    sync(trays=[FIXTURES['tagless'], {**FIXTURES['tagless'], 'id': '1'}])
    two_slot_print(inventory)
    bind(client)
    assert confirm(client, inventory, True)['reconciled_archive_ids'] == []
    assert_unchanged(inventory)
    other = '/printers/1/slots/2'
    bind(client, 57, other)
    state = client.get(other + '/uncharged-prints').json()
    assert state['count'] == 1 and state['grams'] == 35
    result = client.post(other + '/confirm-identity', json=dict(
        observed_state=state['observed_state'], decision='same', charge_earlier=True))
    assert result.json()['reconciled_archive_ids'] == [130]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage ORDER BY spool_id') == [(56, 15), (57, 35)]


def test_missing_estimate_or_observation(client, inventory, sync):
    sync(trays=[FIXTURES['tagless'], {**FIXTURES['tagless'], 'id': '1'}])
    print_case(inventory)
    two_slot_print(inventory, first_grams=None)
    assert uncharged(client) == dict(observed_state=slot(inventory)['observed_state'], count=2, grams=None)
    with inventory.begin() as c:
        c.execute(text('UPDATE filament_slots SET tray_observation=NULL WHERE slot_number=1'))
    assert uncharged(client) == dict(observed_state=None, count=0, grams=0)


def test_replay_cannot_charge_a_different_assignment(client, inventory):
    seed(inventory, 57, sealed=False)
    print_case(inventory)
    bind(client)
    confirm(client, inventory, False)
    bind(client, 57)
    result = client.post(SLOT + '/confirm-identity', json=dict(
        observed_state=slot(inventory)['observed_state'], decision='same', charge_earlier=True))
    assert result.status_code == 409
    assert_unchanged(inventory)


def test_opt_in_on_replay_only_once(client, inventory):
    print_case(inventory)
    bind(client)
    assert not confirm(client, inventory, False)['replayed']
    assert_unchanged(inventory)
    bind(client)
    result = confirm(client, inventory, True)
    assert result['replayed'] and result['reconciled_archive_ids'] == [129]
    assert slot(inventory)['spool_confirmed']
    assert confirm(client, inventory, True)['reconciled_archive_ids'] == []
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools')[0][0] == pytest.approx(834.11)


def test_count_scope_and_pending(client, inventory, sync):
    seed(inventory, 57, sealed=False)
    sync(trays=[FIXTURES['tagless'], {**FIXTURES['tagless'], 'id': '1'}])
    bind(client, 57, '/printers/1/slots/2')
    print_case(inventory)
    two_slot_print(inventory)
    bind(client)
    assert uncharged(client) == dict(observed_state=slot(inventory)['observed_state'], count=2, grams=180.89)
    sync(FIXTURES['tagless'], printer=3)
    assert rows(inventory, 'SELECT slot_number FROM filament_slots WHERE printer_id=3') == [(1,)]
    assert client.get('/printers/3/slots/1/uncharged-prints').status_code == 404
    assert confirm(client, inventory, True)['reconciled_archive_ids'] == [129, 130]
    assert uncharged(client)['count'] == 0
    sync(FIXTURES['grey'])
    assert slot(inventory)['spool_change_pending']
    assert uncharged(client)['count'] == 0


def test_pending_catch_up_without_opt_in(client, inventory, sync):
    bind(client)
    sync(FIXTURES['grey'])
    assert print_case(inventory)[1] == 'spool_change_pending'
    assert uncharged(client)['count'] == 0
    assert confirm(client, inventory, False)['reconciled_archive_ids'] == [129]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]
