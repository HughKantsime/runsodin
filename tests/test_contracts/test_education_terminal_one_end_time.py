"""Education recovery needs the same end time on the job and its print record."""
import time
from datetime import datetime

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from core.dispatch_recovery import capture, mutate
from modules.printers.routes_dispatch_recovery import HoldRequest, ReleaseRequest, configured_identity
from tests.test_contracts.test_dispatch_recovery_actions import ATTEST
from tests.test_contracts.test_dispatch_recovery_education_terminal import ACTOR
from tests.test_contracts.test_education_dispatch_receipt_binding import admitted_education, actual_education_dispatch, review_db


def identity(conn, pid=9):
    return configured_identity(pid, conn)


def test_release_across_second_boundary(admitted_education, monkeypatch):
    from modules.organizations import education_observation_policy
    from modules.organizations.education_policy import terminal_monitor_observation

    engine, _, name, start = admitted_education
    observed_id = start()
    assert observed_id is not None
    transition = education_observation_policy.transition_result

    def delayed_transition(*args, **kwargs):
        result = transition(*args, **kwargs)
        time.sleep(1.1)
        return result

    with Session(engine) as db:
        snapshot = capture(db, 9, ACTOR, identity)
        hold = HoldRequest(attempt_handle=snapshot['attempt'], snapshot_handle=snapshot['snapshot'],
                           reason_category='investigation')
        assert mutate(db, 9, ACTOR, hold, 'hold', identity)['held']
        monkeypatch.setattr(education_observation_policy, 'transition_result', delayed_transition)
        terminal = terminal_monitor_observation(db, print_job_id=observed_id, printer_id=9,
                                                terminal_status='completed', observed_filename=name)
        assert terminal['transitioned']
        db.execute(text("UPDATE printers SET last_seen=CURRENT_TIMESTAMP,gcode_state='IDLE' WHERE id=9"))
        db.commit()

        snapshot = capture(db, 9, ACTOR, identity)
        request = ReleaseRequest(attempt_handle=snapshot['attempt'], snapshot_handle=snapshot['snapshot'],
                                 reason_category='verified_terminal_reconciled', attestation=ATTEST)
        released = mutate(db, 9, ACTOR, request, 'release', identity)
        assert released['outcome'] == 'released'
        observed, = snapshot['observations']
        assert str(observed['ended_at']) == str(snapshot['job']['actual_end'])


@pytest.mark.parametrize('ended_at, expected_reads', [(datetime(2026, 12, 26, 14, 30, 15, 123456), 0), (None, 1)])
def test_terminal_reads_database_clock_only_when_needed(admitted_education, ended_at, expected_reads):
    from modules.organizations.education_policy import terminal_monitor_observation

    engine, _, name, start = admitted_education
    observed_id = start()
    assert observed_id is not None
    reads = 0

    def count_reads(conn, cursor, statement, parameters, context, executemany):
        nonlocal reads
        if statement.strip().upper().startswith('SELECT CURRENT_TIMESTAMP'):
            reads += 1

    with Session(engine) as db:
        event.listen(engine, 'before_cursor_execute', count_reads)
        try:
            terminal = terminal_monitor_observation(db, print_job_id=observed_id, printer_id=9,
                                                    terminal_status='completed', observed_filename=name,
                                                    ended_at=ended_at)
        finally:
            event.remove(engine, 'before_cursor_execute', count_reads)
        assert terminal['transitioned']
        assert reads == expected_reads
        snapshot = capture(db, 9, ACTOR, identity)
        observed, = snapshot['observations']
        actual_end = snapshot['job']['actual_end']
        assert actual_end is not None and str(observed['ended_at']) == str(actual_end)
        if ended_at is not None:
            assert str(actual_end) == str(ended_at)
        elif engine.dialect.name == 'sqlite':
            form = '%Y-%m-%d %H:%M:%S'  # exactly what CURRENT_TIMESTAMP stores, zero padded
            assert datetime.strptime(actual_end, form).strftime(form) == actual_end
