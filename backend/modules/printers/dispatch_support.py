"""Dispatch eligibility independent of telemetry and manual print linking."""
import re
from collections.abc import Mapping


DISPATCH_API_TYPES = frozenset({'bambu', 'moonraker', 'prusalink', 'octoprint', 'elegoo', 'elegoo_cc2'})

S1_BED_CLEAR_REQUIRED = 's1_bed_clear_required: Start Kobra S1 prints with Start next and confirm the bed is clear'
KOBRA_DISPATCH_DETAIL = "This Kobra printer cannot dispatch through ODIN yet; start it attended and link the print to this job."


def dispatch_type_refusal(api_type):
    """Why a configured printer type cannot receive jobs. Manual printers have no type."""
    from modules.printers.support_levels import MONITOR_ONLY_DETAIL, SUPPORT_TABLE, UNSUPPORTED_REFUSAL
    kind = str(api_type or '').strip().casefold()
    if not kind or kind in DISPATCH_API_TYPES:
        return None
    if kind in SUPPORT_TABLE:
        return 'printer_dispatch_unsupported: ' + MONITOR_ONLY_DETAIL
    return UNSUPPORTED_REFUSAL


def dispatch_unsupported_reason(printer, *, check_rack=True):
    """Match either stored identity, never a host address or display name."""
    def field(name):
        return printer.get(name) if isinstance(printer, Mapping) else getattr(printer, name, None)

    api_type = str(field('api_type') or '').strip().casefold()
    type_refusal = dispatch_type_refusal(api_type)
    if type_refusal:
        return type_refusal
    from modules.printers.printer_models import is_p3c, P3C_MONITORING, rack_printer_refusal
    if is_p3c(printer):
        return P3C_MONITORING
    if api_type == 'bambu' and field('api_key'):
        from modules.printers.bambu_hms_bundle import credential_prefix
        from modules.printers.printer_models import p3c_serial
        if p3c_serial(credential_prefix(field('api_key'))):
            return P3C_MONITORING
    if check_rack:
        rack_reason = rack_printer_refusal(printer)
        if rack_reason:
            return rack_reason
    if is_kobra_s1(printer):
        if s1_sending_enabled():
            return None
        return 'printer_dispatch_unsupported: ' + S1_SENDING_OFF_DETAIL
    if api_type != 'moonraker':
        return None
    for name in ('model', 'machine_type'):
        identity = str(field(name) or '').casefold()
        if re.search(r'\bkobra[\s_-]*(?:s1|3)(?![a-z0-9])', identity):
            return 'printer_dispatch_unsupported: ' + KOBRA_DISPATCH_DETAIL
    return None


S1_SENDING_OFF_DETAIL = ("Kobra S1 sending is experimental and is turned off on this server; start it attended and "
                         "link the print to this job. An administrator can turn it on with ODIN_KOBRA_S1_SENDING=1.")


def s1_sending_enabled():
    """Experimental, off unless the server operator opts in. Read at call time, never cached."""
    import os
    return os.environ.get('ODIN_KOBRA_S1_SENDING', '').strip().lower() in ('1', 'true', 'yes')


def is_kobra_s1(printer):
    def field(name):
        return printer.get(name) if isinstance(printer, Mapping) else getattr(printer, name, None)
    return str(field('api_type') or '').strip().casefold() == 'moonraker' and any(
        re.search(r'\bkobra[\s_-]*s1(?![a-z0-9])(?![\s_-]*max(?![a-z0-9]))', str(field(name) or '').casefold())
        for name in ('model', 'machine_type'))


def automatic_dispatch_unsupported_reason(printer):
    kind = printer.get('api_type') if isinstance(printer, Mapping) else getattr(printer, 'api_type', None)
    if str(kind).strip().casefold() == 'elegoo_cc2':
        return 'cc2_explicit_dispatch_required: This Experimental printer only accepts jobs you send yourself.'
    if is_kobra_s1(printer) and s1_sending_enabled():
        return 's1_explicit_dispatch_required: Kobra S1 requires attended explicit dispatch'
    return dispatch_unsupported_reason(printer)
