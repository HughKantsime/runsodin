"""CC2 license enforcement through the replay broker and the real command mailbox."""
from unittest.mock import Mock, call

import pytest
from sqlalchemy import text

from core import license_lock
from modules.printers import dispatch, elegoo_cc2_controls as controls, support_levels
from modules.printers.adapters.elegoo_cc2 import START_UNKNOWN
from modules.printers.dispatch_readiness import cc2_ready
from modules.printers.models import Printer
from tests.test_contracts.test_elegoo_cc2_adapter import broker, review_db, sending, status
from tests.test_contracts.test_license_lock_b2b_exempt_attempt import _attempt, _telemetry
from tests.test_contracts.test_license_policy_b1 import pick, policy_db


def test_locked_cc2_can_only_control_the_current_print(sending, broker, policy_db):
    monitor = sending.monitor
    support_levels.set_experimental_enabled(policy_db, policy_db.get(Printer, 59), True, 3)
    pick(policy_db, [3], [59])
    _attempt(policy_db, 59)
    _telemetry(policy_db, 59)
    pick(policy_db, [3], [9])

    creds = dispatch._get_printer_info(59)
    live = cc2_ready(creds)
    before = len(broker.sent)
    with pytest.raises(license_lock.LicenseLockError) as refused:
        controls.start(creds, live, 'test.gcode')
    assert refused.value.detail['code'] == 'license_printer_locked'
    assert len(broker.sent) == before and not broker.puts
    assert not controls.get(policy_db, 'cc2_command:59')

    session = monitor.session
    session.raw.update(status(2, 2075))
    controls.send(59, monitor.host, monitor.key, 'pause')
    session.raw.update(status(2, 2502))
    broker.on_command = lambda: session.raw.update(status(2, 2401))
    controls.send(59, monitor.host, monitor.key, 'resume')
    broker.on_command = None
    controls.send(59, monitor.host, monitor.key, 'stop')
    assert [method for method in broker.methods() if method >= 1020] == [1021, 1023, 1022]


@pytest.mark.parametrize('boundary', ['start', 'deliver', 'before_publish'])
def test_cc2_license_change_after_admission_is_a_clean_refusal(sending, broker, policy_db, monkeypatch, boundary):
    pick(policy_db, [3], [59])
    target, method = (sending.monitor.session, 'start') if boundary == 'before_publish' else (controls, boundary)
    original = getattr(target, method)
    check = Mock(wraps=controls.require_send)
    monkeypatch.setattr(controls, 'require_send', check)

    locked = []

    def lock_then_continue(*args, **kwargs):
        # The monitor calls deliver on every tick: change the licence once, when the start is waiting.
        with controls.engine.connect() as conn:
            waiting = controls.get(conn, 'cc2_command:59').get('phase') == 'pending'
        if not locked and (boundary != 'deliver' or waiting):
            locked.append(check.call_count)
            pick(policy_db, [3], [9])
        return original(*args, **kwargs)

    monkeypatch.setattr(target, method, lock_then_continue)
    ok, reason = sending.send()
    assert len(broker.puts) == 1 and 1020 not in broker.methods()
    # Admission passes first, except at 'start', where the licence changes before it.
    assert len(locked) == 1 and (locked[0] == 0) == (boundary == 'start') and check.call_count > locked[0]
    assert all(args == call(59, 'N') for args in check.call_args_list)
    assert not ok and isinstance(reason, dispatch.NoStartMessage) and 'locked' in reason
    assert sending.claim() is None
    assert policy_db.execute(text('SELECT status, actual_start FROM jobs WHERE id=53')).one() == ('scheduled', None)


def test_cc2_error_after_publish_keeps_the_uncertain_claim(sending, broker, policy_db):
    pick(policy_db, [3], [59])

    def fail_after_publish():
        raise license_lock.LicenseLockError('license_policy_unavailable', status=503)

    broker.on_command = fail_after_publish
    assert sending.send() == (False, START_UNKNOWN)
    assert broker.methods().count(1020) == 1
    assert sending.claim() == 'uncertain'


def test_cc2_start_with_enforcement_off(sending, broker, policy_db, monkeypatch):
    assert not license_lock.printer_allowed(license_lock.snapshot(policy_db), 59, 'N')
    monkeypatch.delenv('ODIN_LICENSE_FLEET_LOCK_ENABLED')
    assert sending.send() == (True, 'Print started')
    assert broker.methods().count(1020) == 1
    assert sending.claim() == 'accepted'
