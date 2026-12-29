"""Writer provenance for audit details, before insertion and integrity sealing."""
import json
from contextlib import contextmanager
from contextvars import ContextVar

from core.audit_actor import _BINDING

WRITER_KEY = '_writer'
SYSTEM = 'system'
SERVER_TOOL = 'server_tool'
ANONYMOUS = 'anonymous'
_server_tool = False
_background_process = False
_background_section = ContextVar('audit_background_section', default=False)


def declare_background_process():
    """Only for supervised worker entry points. Applies to all their threads."""
    global _background_process
    _background_process = True


@contextmanager
def background_section():
    """Limit a web worker's declaration to this task and its copied contexts."""
    token = _background_section.set(True)
    try:
        yield
    finally:
        _background_section.reset(token)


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
    """Shared inserts can also run during manual sync or restore validation."""
    if isinstance(details, dict) and WRITER_KEY in details:
        # A caller can never set the label by passing it in.
        details = {key: value for key, value in details.items() if key != WRITER_KEY}
    if not (_background_process or _background_section.get()):
        return details
    return {**(details or {}), WRITER_KEY: SYSTEM}


def matches_system_receipt(value, expected):
    """Accept the exact background receipt from before or after writer labelling."""
    details = json.loads(value) if isinstance(value, str) else value
    return details == expected or details == {**expected, WRITER_KEY: SYSTEM}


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
    if request:
        return {**(details or {}), WRITER_KEY: ANONYMOUS}
    if writer == SERVER_TOOL or _server_tool:
        return {**(details or {}), WRITER_KEY: SERVER_TOOL}
    return system_details(details)
