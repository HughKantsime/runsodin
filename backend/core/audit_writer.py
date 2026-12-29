"""Writer provenance for audit details, before insertion and integrity sealing."""
import json
from contextlib import contextmanager

from core.audit_actor import _BINDING

WRITER_KEY = '_writer'
SYSTEM = 'system'
SERVER_TOOL = 'server_tool'
ANONYMOUS = 'anonymous'
_server_tool = False


@contextmanager
def server_tool():
    """Declare a command-line process only for the lifetime of its main()."""
    global _server_tool
    previous = _server_tool
    _server_tool = True
    try:
        yield
    finally:
        _server_tool = previous


def system_details(details):
    """For raw inserts reachable only from monitors and startup repairs."""
    return {**details, WRITER_KEY: SYSTEM}


def matches_system_receipt(value, expected):
    """Accept the exact background receipt from before or after writer labelling."""
    details = json.loads(value) if isinstance(value, str) else value
    return details == expected or details == system_details(expected)


def writer_details(db, snapshot, details, writer):
    if writer not in (None, 'none', SERVER_TOOL):
        raise ValueError('Invalid audit writer')
    binding = db.info.get(_BINDING)
    request = (binding is not None and binding[0].live and db in binding[0].sessions
               and getattr(binding[0], 'web_request', False))
    if request and writer == SERVER_TOOL:
        raise ValueError('A web request cannot declare a server tool')

    # Redaction has already rebuilt the object. Reserve the key even for opt-outs.
    if isinstance(details, dict):
        details.pop(WRITER_KEY, None)
    elif details is not None:
        return details
    if snapshot is not None or writer == 'none':
        return details
    if details is None:
        details = {}
    if request:
        details[WRITER_KEY] = ANONYMOUS
    elif writer == SERVER_TOOL or _server_tool:
        details[WRITER_KEY] = SERVER_TOOL
    else:
        details[WRITER_KEY] = SYSTEM
    return details
