"""Offline Bambu fault descriptions and model-specific help links."""
import logging
import re
from threading import Lock

from core.hms_state import distinct_entries, hms_severity, raw_word, stored_severity
from modules.printers.bambu_hms_bundle import (
    GENERAL_TABLE, canonical, credential_prefix, load_bundle, prefix_from_serial, valid_prefix,
)

_missing_prefixes = set()
_warning_lock = Lock()


def display_code(code):
    value = canonical(code)
    return '-'.join(value[i:i + 4] for i in range(0, len(value), 4))


def wiki_url(code, model_prefix=''):
    value = canonical(code)
    if valid_prefix(model_prefix) and re.fullmatch(r'[0-9A-F]{16}', value):
        return f'https://e.bambulab.com/index.php?e={value}&d={model_prefix}&s=device_hms&lang=en'
    return None


def _hms_words(items):
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            attr, raw = item.get('attr'), item.get('code')
            if all(type(v) is int and 0 <= v <= 0xFFFFFFFF for v in (attr, raw)):
                yield attr, raw


def warn_missing_fault_table(serial, report):
    error = report.get('print_error')
    if isinstance(error, str) and re.fullmatch(r'[0-9]{1,10}', error):
        error = int(error)
    if type(error) is int and 0 < error <= 0xFFFFFFFF:
        code = canonical(error)
    else:
        words = _hms_words(report.get('hms'))
        first = next(words, None)
        if first is None:
            return
        attr, raw = first
        if hms_severity(raw) not in ('critical', 'error'):
            attr, raw = next((item for item in words if hms_severity(item[1]) in ('critical', 'error')), first)
        code = f'{attr:08X}{raw:08X}'
    prefix = prefix_from_serial(serial)
    if not prefix or load_bundle(prefix):
        return
    with _warning_lock:
        if prefix in _missing_prefixes:
            return
        _missing_prefixes.add(prefix)
    logging.getLogger(__name__).warning('Missing Bambu fault table for prefix %s (printer code %s)', prefix, display_code(code))


def is_spaghetti_code(attr, raw):
    return type(attr) is int and type(raw) is int and attr >> 24 == 0x0C and raw == 0x00030008


def _description(value, table, model_prefix):
    entries = load_bundle(model_prefix).get(table, {})
    if value in entries:
        return entries[value]  # Only the printer's model can explicitly hide a code.
    return load_bundle(GENERAL_TABLE).get(table, {}).get(value) or None


def _unknown(code):
    return f'O.D.I.N. has no description for printer code {display_code(code)}.'


def lookup_hms_code(code, model_prefix=''):
    value = canonical(code)
    table = 'device_hms' if len(value) == 16 else 'device_error'
    message = _description(value, table, model_prefix)
    return _unknown(value) if message is None else message


def lookup_print_error(code, model_prefix=''):
    value = canonical(code)
    message = _description(value, 'device_error', model_prefix)
    return _unknown(value) if message is None else message


def display_last_error(printer):
    code, message = printer.last_error_code, printer.last_error_message
    if printer.api_type != 'bambu' or not message or not code:
        return message
    value = canonical(code)
    if not re.fullmatch(r'(?:[0-9A-F]{8}){1,2}', value):
        return message
    unknown = _unknown(value)
    if message not in (f'Printer code {display_code(value)}', unknown, unknown + " Open Bambu's page for this code."):
        return message
    prefix = getattr(printer, 'hms_model_prefix', None)
    if prefix is None:
        prefix = credential_prefix(getattr(printer, 'api_key', None))
    return lookup_hms_code(value, prefix)


def get_code_count(model_prefix=''):
    tables = load_bundle(model_prefix) or load_bundle(GENERAL_TABLE)
    return sum(len(table) for table in tables.values())


def printer_reports_no_error(print_error, state):
    return ((type(print_error) is int and print_error == 0 or print_error == '0')
            and bool(state) and state not in ('PAUSE', 'FAILED'))


def parse_hms_errors(hms_data, model_prefix='', *, quiet_unknown=False):
    errors = {}
    for attr, code in _hms_words(hms_data):
        full_code = f'{attr:08X}_{code:08X}'
        message = _description(canonical(full_code), 'device_hms', model_prefix)
        if message == '':
            continue
        unknown = message is None
        if unknown:
            message = _unknown(full_code)
        level = code >> 16
        errors[full_code] = dict(code=full_code, attr=attr, raw_code=code,
            severity=hms_severity(code),
            message=message, wiki_url=wiki_url(full_code, model_prefix))
        if quiet_unknown and level != 1 and unknown:
            errors[full_code].update(severity='info', informational_only=True,
                                     message=message + ' (no description; the printer reports no error)')
    return list(errors.values())


def display_hms_errors(entries, model_prefix):
    """Refresh model-specific copy while preserving each stored entry's attention state."""
    shown = []
    for entry in distinct_entries(entries):
        if not isinstance(entry, dict):
            entry = {}
        code = entry.get('code')
        raw = raw_word(entry)
        attr = entry.get('attr')
        if (type(attr) is not int or not 0 <= attr <= 0xFFFFFFFF or raw is None) and isinstance(code, str):
            value = canonical(code)
            if re.fullmatch(r'[A-F0-9]{16}', value):
                attr, raw = int(value[:8], 16), int(value[8:], 16)
        decoded = parse_hms_errors([{'attr': attr, 'code': raw}], model_prefix,
                                   quiet_unknown=entry.get('informational_only') is True)
        if decoded:
            event, = decoded
        elif all(type(v) is int and 0 <= v <= 0xFFFFFFFF for v in (attr, raw)):
            continue  # The model catalog can explicitly hide a raw code.
        else:
            message = entry.get('message')
            event = {'message': message if isinstance(message, str) and message else 'Unrecognized printer code'}
            if isinstance(code, str):
                event['code'] = code
                event['wiki_url'] = wiki_url(code, model_prefix)
        event['severity'] = stored_severity(entry)
        if event['severity'] == 'info':
            event['informational_only'] = True
        shown.append(event)
    return shown
