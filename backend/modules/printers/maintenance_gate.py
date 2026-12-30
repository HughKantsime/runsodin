"""Maintenance and Experimental-opt-in checks at preparation and the final physical-command boundary."""
import re
from contextlib import contextmanager
from contextvars import ContextVar
from core.printer_maintenance import hold_reason
from modules.printers.dispatch_ams_gate import GateRefusal

_context = ContextVar('maintenance_dispatch', default=None)
_refusal = ContextVar('dispatch_refusal', default=None)


@contextmanager
def capture_refusal():
    outcome = {}
    token = _refusal.set(outcome)
    try:
        yield outcome
    finally:
        _refusal.reset(token)


def record_code(refusal):
    outcome = _refusal.get()
    if outcome is not None:
        outcome['code'] = refusal.code


class MaintenanceHold(RuntimeError):
    pass


class AutomaticSendingOff(MaintenanceHold):
    """Automatic sending was turned off before the start command."""


class ExperimentalNotEnabled(MaintenanceHold):
    """An Experimental printer's job sending was switched off before the print command. Handled as a hold."""


def refusal(engine, printer_id):
    with engine.connect() as conn:
        return hold_reason(conn, printer_id)


def experimental_refusal(engine, printer_id, *, expected_h3c=None):
    from modules.printers.support_levels import experimental_refusal_for_printer
    try:
        with engine.connect() as conn:
            return experimental_refusal_for_printer(conn, printer_id, expected_h3c=expected_h3c)
    except Exception:
        from modules.printers.support_levels import EXPERIMENTAL_REFUSAL
        return EXPERIMENTAL_REFUSAL


def report(job, reason):
    from modules.printers.dispatch import _notify_start_outcome
    _notify_start_outcome(job, 'gate_refused',
        gate_refusal=GateRefusal('printer_maintenance_hold', reason), message=reason)


def report_experimental(job, reason):
    from modules.printers.dispatch import _notify_start_outcome
    from modules.printers.support_levels import EXPERIMENTAL_MESSAGE, EXPERIMENTAL_NOT_ENABLED
    code, separator, message = reason.partition(': ')
    if not separator or not re.fullmatch(r'[a-z][a-z0-9_]{2,60}', code):
        code, message = EXPERIMENTAL_NOT_ENABLED, reason
    _notify_start_outcome(job, 'gate_refused',
        gate_refusal=GateRefusal(code or EXPERIMENTAL_NOT_ENABLED, message or EXPERIMENTAL_MESSAGE), message=message)


@contextmanager
def command_context(engine, job):
    token = _context.set((engine, job))
    try:
        yield
    finally:
        _context.reset(token)


def has_command_context():
    return _context.get() is not None


def check_command(*, expected_h3c=None):
    context = _context.get()
    if context is not None:
        engine, job = context
        reason = refusal(engine, job['printer_id'])
        if reason:
            report(job, reason)
            raise MaintenanceHold(reason)
        reason = experimental_refusal(engine, job['printer_id'], expected_h3c=expected_h3c)
        if reason:
            report_experimental(job, reason)
            raise ExperimentalNotEnabled(reason)
        # Only mapped starts repeat full claim admission after upload.
        from modules.printers import dispatch
        if dispatch._automatic.get():
            with engine.connect() as conn:
                if not dispatch.sending_allowed(conn):
                    raise AutomaticSendingOff("Automatic sending is off. No print was started.")


def start_gate(engine, printer_id):
    from modules.printers.dispatch_ams_gate import record_refusal
    def checked(*, deadline=None):
        reason = refusal(engine, printer_id)
        return record_refusal(checked, 'printer_maintenance_hold', reason) if reason else True
    checked.refusal = None
    checked.prepare = checked
    return checked
