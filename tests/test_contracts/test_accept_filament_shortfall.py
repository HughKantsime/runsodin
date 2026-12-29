"""Closing a review changes the archive and audit only."""
import json

import pytest
from sqlalchemy.exc import OperationalError

from core.schema import bootstrap_database
from modules.archives.accounting_causes import REASONS, describe
from tests.test_contracts.test_archive_filament_settlement import post, query, write
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401
from tests.test_contracts.test_settlement_review_postgresql import settlement_client

pytestmark = pytest.mark.parametrize('native_engine', [
    'sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql),
], indirect=True)


@pytest.fixture
def case(native_engine, monkeypatch):
    from modules.notifications import alert_dispatch
    monkeypatch.setattr(alert_dispatch, 'engine', native_engine)
    bootstrap_database(native_engine)
    with settlement_client(native_engine, monkeypatch) as current:
        current[3].update(role='operator', group_id=1, is_superadmin=False)
        write(current, "INSERT INTO groups(id,name,is_org) VALUES(1,'First',TRUE),(2,'Second',TRUE)")
        write(current, 'UPDATE users SET group_id=1 WHERE id=991240')
        write(current, 'UPDATE printers SET org_id=1 WHERE id=991240')
        write(current, "UPDATE print_archives SET org_id=1,status='failed',cost_estimate=3.5")
        write(current, 'UPDATE spools SET org_id=1,remaining_weight_g=10 WHERE id=991240')
        write(current, """INSERT INTO spools(id,filament_id,org_id,remaining_weight_g,created_at)
                          VALUES(991241,991240,1,100,'2026-10-01')""")
        yield current


@pytest.fixture
def flagged(case):
    response = post(case, entries=[dict(spool_id=991240, grams=40), dict(spool_id=991241, grams=20)])
    assert response.status_code == 200, response.text
    assert response.json()['accounting_state'] == 'reconciliation_required'
    return case


def accept(case, **body):
    return case[0].post(f'/archives/{case[2]}/accept-filament-shortfall', json=body)


def detail(case):
    response = case[0].get(f'/archives/{case[2]}')
    assert response.status_code == 200, response.text
    return response.json()


def records(case):
    return (query(case, 'SELECT * FROM spools ORDER BY id'),
            query(case, 'SELECT * FROM spool_usage ORDER BY id'),
            query(case, 'SELECT * FROM print_filament_evidence ORDER BY id'),
            query(case, 'SELECT * FROM filament_delivery_outbox ORDER BY id'),
            query(case, 'SELECT cost_estimate,filament_used_grams FROM print_archives'))


def test_accept_preserves_records_and_closes_review(case, monkeypatch):
    from core.config import settings
    monkeypatch.setattr(settings, 'spoolman_url', 'http://example.invalid')
    write(case, 'UPDATE spools SET spoolman_spool_id=123 WHERE id=991240')
    response = post(case, entries=[dict(spool_id=991240, grams=40), dict(spool_id=991241, grams=20)])
    assert response.status_code == 200, response.text
    before = records(case)
    assert len(before[1]) == 2 and before[2] and before[3]
    assert query(case, 'SELECT remaining_weight_g FROM spools WHERE id=991240') == [(0,)]
    original = json.loads(query(case, 'SELECT consumption_json FROM print_archives')[0][0])
    assert original[0]['inventory_shortfall_g'] == 30
    review = '/archives?accounting=reconciliation_required'
    assert case[0].get(review).json()['items'][0]['shortfall_closable'] is True
    shown = detail(case)
    assert shown['shortfall_closable'] is True
    assert shown['accounting_cause'] == describe('inventory_shortfall')
    assert shown['accounting_cause']['next_step'] == 'Check which roll finished the print, or keep it as recorded'
    assert 'operator_accepted_shortfall' in REASONS

    case[3].update(_auth_kind='user_api_token', _token_id=42, _token_scopes=['write:spools', 'read:jobs'])
    response = accept(case, note='Checked both spools')
    assert response.status_code == 200, response.text
    assert response.json() == dict(archive_id=case[2], accounting_state='accounted',
                                   accounting_reason='operator_accepted_shortfall')
    assert records(case) == before
    closed = detail(case)
    assert closed['accounting_state'] == 'accounted' and closed['shortfall_closable'] is False
    assert closed['accounting_reason'] == 'operator_accepted_shortfall'
    assert case[0].get(review).json()['total'] == 0
    stamp = closed['accounting_settled']
    assert stamp['by'] == 'settle-test' and stamp['at']
    entries = json.loads(query(case, 'SELECT consumption_json FROM print_archives')[0][0])
    assert entries == [dict(item, settled_by_user_id=991240, settled_by_token_id=42,
                            settled_auth_kind='user_api_token', settled_at=stamp['at']) for item in original]
    audit, = query(case, """SELECT details FROM audit_logs WHERE action='archive.filament_shortfall_accepted'
                            AND entity_type='print_archive' AND entity_id=:id""", dict(id=case[2]))
    details = json.loads(audit.details) if isinstance(audit.details, str) else audit.details
    assert details == dict(_writer='system', note='Checked both spools', previous_reason='inventory_shortfall',
                           actor_token_id=42, actor_auth_kind='user_api_token',
                           deductions=[dict(spool_id=991240, grams=40, shortfall_g=30),
                                       dict(spool_id=991241, grams=20, shortfall_g=0)])


def test_repeat_cannot_replace_actor_or_note(flagged):
    assert accept(flagged, note='x' * 200).status_code == 200
    before = records(flagged), detail(flagged)
    response = accept(flagged, note='Second')
    assert response.status_code == 409 and response.json()['detail']['code'] == 'not_flagged'
    assert (records(flagged), detail(flagged)) == before
    assert query(flagged, "SELECT COUNT(*) FROM audit_logs WHERE action='archive.filament_shortfall_accepted'") == [(1,)]


@pytest.mark.parametrize('state', ['unresolved', 'accounted', 'other_reason'])
def test_only_inventory_shortfalls_can_close(case, state):
    if state == 'accounted':
        assert post(case, no_deduction='nothing_extruded').status_code == 200
    if state == 'other_reason':
        write(case, "UPDATE print_archives SET accounting_state='reconciliation_required'")
    assert detail(case)['shortfall_closable'] is False
    response = accept(case)
    assert response.status_code == 409
    assert response.json()['detail'] == dict(code='not_flagged', text='not_flagged', params={}, message='This print is not waiting for a spool balance review. Nothing was changed.')


@pytest.mark.parametrize('change,status', [('viewer', 403), ('token', 403), ('other_org', 404)])
def test_access_matches_settlement(flagged, change, status):
    user = flagged[3]
    if change == 'viewer':
        user.update(role='viewer')
    elif change == 'token':
        user.update(_auth_kind='user_api_token', _token_scopes=['read:jobs'])
    else:
        user.update(group_id=2)
    response = accept(flagged)
    assert response.status_code == post(flagged).status_code == status
    if status == 404:
        assert response.json()['detail']['code'] == 'shortfall_refused'


def test_hidden_second_spool_refuses(flagged):
    write(flagged, 'UPDATE spools SET org_id=2 WHERE id=991241')
    response = accept(flagged)
    assert response.status_code == 409
    assert response.json()['detail'] == dict(code='unreadable_usage', text='hidden_usage', params={}, message=(
        "Part of this print's filament is on a spool you cannot see. Someone with access to it must settle this print."))


def test_external_management_refuses(flagged, monkeypatch):
    from core.config import settings
    from core.interfaces.filament_ownership import EXTERNALLY_MANAGED_DETAIL
    monkeypatch.setattr(settings, 'filament_ledger_printers', {991240: 'test'})
    response = accept(flagged)
    assert response.status_code == 409
    assert response.json()['detail'] == dict(code='shortfall_refused', text='external', params={}, message=EXTERNALLY_MANAGED_DETAIL)


def test_education_refused_even_for_admin(flagged):
    flagged[3].update(role='admin', group_id=None, is_superadmin=True)
    write(flagged, 'UPDATE print_archives SET education_submission_id=-1')
    assert detail(flagged)['shortfall_closable'] is False
    response = accept(flagged)
    assert response.status_code == 409 and response.json()['detail']['code'] == 'not_settleable'


@pytest.mark.parametrize('body', [dict(note='x' * 201), dict(extra=True)])
def test_invalid_body(flagged, body):
    assert accept(flagged, **body).status_code == 422
    assert detail(flagged)['shortfall_closable'] is True


def test_correction_stays_refused_after_acceptance(flagged):
    assert accept(flagged).status_code == 200
    before = records(flagged)
    consumption = query(flagged, 'SELECT consumption_json FROM print_archives')
    path = f'/archives/{flagged[2]}'
    client = flagged[0]
    sentence = 'This spool ran out during the print, so ODIN does not know how much it really gave.'
    # The preview keeps its pattern: 200, with the refusal on the print and on every spool line.
    shown = client.get(f'{path}/filament-correction')
    assert shown.status_code == 200, shown.text
    assert shown.json()['reason'] == sentence
    for reason in [shown.json(), *shown.json()['spools']]:
        assert (reason['reason_text'], reason['reason_params']) == ('shortfall', {})
    assert shown.json()['spools'] and all(
        line['reason'] == sentence and line['can_correct'] is False for line in shown.json()['spools'])
    for response in (
        client.post(f'{path}/correct-filament', json=dict(
            spools=[dict(spool_id=991240, grams_used=10)], note='Checked the amount used')),
        client.post(f'{path}/undo-filament-correction'),
    ):
        assert response.status_code == 409, response.text
        assert response.json()['detail'] == dict(code='correction_refused', text='shortfall', params={}, message=sentence)
    assert records(flagged) == before
    assert query(flagged, 'SELECT consumption_json FROM print_archives') == consumption
    assert not query(flagged, 'SELECT id FROM filament_corrections')


def test_settle_points_to_review(flagged):
    response = post(flagged, no_deduction='accept_existing')
    assert response.status_code == 409
    assert response.json()['detail'] == dict(code='reconciliation_required', text='reconciliation_required', params={}, message=(
        'The spool had less filament than this print used. Open the print and choose Another roll took over or Keep as recorded.'))


def test_busy_audit_rolls_back_acceptance(flagged, monkeypatch):
    from modules.archives import filament_shortfall
    before = detail(flagged)

    def busy(db, *args):
        cause = RuntimeError('busy')
        cause.sqlstate = '55P03'
        raise OperationalError('lock', {}, cause)

    monkeypatch.setattr(filament_shortfall, 'log_audit', busy)
    response = accept(flagged)
    assert response.status_code == 409 and response.json()['detail']['code'] == 'busy'
    assert detail(flagged) == before
