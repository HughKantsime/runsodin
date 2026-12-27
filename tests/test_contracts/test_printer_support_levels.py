"""Printer support levels: the table, the superadmin opt-in, and fail-closed enforcement.

Ultimaker and Raise3D are monitoring-only Experimental types. Tests mark another by monkeypatching
support_levels.SUPPORT_TABLE (TEST-ONLY; there is no production flag).
"""
import re
from pathlib import Path

import pytest
from fastapi import Depends, HTTPException
from sqlalchemy import text

from modules.printers import support_levels
from modules.printers.models import Printer
from tests.test_contracts.test_spool_slot_prevention import graph, review_db, USER
from tests.test_contracts.test_api_token_delegation_behavior import token_client
from tests.test_contracts.test_dispatch_final_admission_behavior import setup
from tests.test_contracts.dispatch_test_support import configure_dispatch

ROOT = Path(__file__).resolve().parents[2]
# Refused without the opt-in. pause and stop are safety actions and are never refused (SAFETY_ACTIONS).
CONTROL_ACTIONS = ['resume', 'speed', 'fan', 'clear-errors', 'skip-objects', 'lights']
SAFETY_ACTIONS = ['pause', 'stop']
CONTROL_BODIES = {'speed': {'speed': 2}, 'fan': {'fan': 'part_cooling', 'speed': 10}, 'skip-objects': {'print_job_id': 912, 'object_ids': [15]}}


def experimental(monkeypatch, api_type):
    monkeypatch.setitem(support_levels.SUPPORT_TABLE, api_type, (support_levels.EXPERIMENTAL, 'test-only entry'))


def opt_in(db, printer_id=9, enabled=True):
    support_levels.set_experimental_enabled(db, db.get(Printer, printer_id), enabled, 3)
    db.commit()


# ---- the table ----

def test_table_levels_sources_and_current_types():
    assert all(level in support_levels.LEVELS and source for level, source in support_levels.SUPPORT_TABLE.values())
    assert {t: v[0] for t, v in support_levels.SUPPORT_TABLE.items()} == {
        'bambu': 'supported', 'moonraker': 'supported', 'prusalink': 'supported',
        'elegoo': 'supported', 'anycubic_lan': 'supported', 'octoprint': 'experimental', 'ultimaker': 'experimental', 'raise3d': 'experimental', 'elegoo_cc2': 'experimental'}


def test_h3c_public_claim_matches_support_and_controls():
    from types import SimpleNamespace
    printer = SimpleNamespace(model='H3C', api_type='bambu')
    assert support_levels.support_level(printer.api_type) == 'supported'
    assert not support_levels.opt_in_applies(printer.api_type)
    assert support_levels.support_source('bambu', h3c=True) in (ROOT / 'FEATURES.md').read_text()
    for action in ('pause', 'resume', 'stop'):
        assert support_levels.control_proof(printer, action) == 'proven'
    printer.unidentified_rack = True
    for action in ('pause', 'stop'):
        assert support_levels.control_proof(printer, action) == 'unproven'
    assert support_levels.control_proof(printer, 'resume') == 'not_working'


@pytest.mark.parametrize("api_type,model,rack,unproven,unavailable", [
    ("bambu", "P1S", False, [], []),
    ("moonraker", "Kobra S1", False, ["pause", "stop"], []),
    ("bambu", "H3C", True, ["pause", "stop"], ["resume"]),
    ("anycubic_lan", "Kobra S1", False, [], ["pause", "resume", "stop"]),
    ("ultimaker", "S5", False, [], ["pause", "resume", "stop"]),
    ("raise3d", "Pro3", False, [], ["pause", "resume", "stop"]),
])
def test_print_control_capabilities_in_response(api_type, model, rack, unproven, unavailable):
    from modules.printers.schemas import PrinterResponse
    payload = PrinterResponse(id=9, name="Printer", created_at=None, updated_at="2026-01-01T00:00:00",
                              api_type=api_type, model=model, unidentified_rack=rack).model_dump()
    assert payload["unproven_controls"] == unproven
    assert payload["unavailable_controls"] == unavailable
    if rack:
        assert payload["support_source"] == (
            "ODIN could not identify this rack printer. Only monitoring, Pause and Stop are available. "
            "Pause and Stop have not been verified on this model.")


def test_unknown_manual_and_case_handling():
    assert support_levels.support_level(None) is None and support_levels.support_level('  ') is None
    assert support_levels.support_level('Bambu') == 'supported'
    assert support_levels.support_level('made_up') == 'unsupported'


def test_non_string_unknown_printer_type_returns_422():
    with pytest.raises(HTTPException) as refusal:
        support_levels.printer_type_for_write(42)
    assert (refusal.value.status_code, refusal.value.detail) == (422, "Unknown printer type '42'.")


def test_frontend_table_matches_backend():
    source = (ROOT / 'frontend/src/utils/supportLevels.ts').read_text()
    block = re.search(r'export const SUPPORT_LEVELS[^=]*= \{(.*?)\n\}', source, re.S).group(1)
    frontend = dict(re.findall(r"^\s*(\w+): '(\w+)',?\s*$", block, re.M))
    assert frontend == {t: v[0] for t, v in support_levels.SUPPORT_TABLE.items()}


def test_frontend_gated_capabilities_match_backend():
    source = (ROOT / 'frontend/src/utils/supportLevels.ts').read_text()
    block = re.search(r'export const GATED_CAPABILITIES[^=]*= \{(.*?)\}', source, re.S).group(1)
    frontend = {kind: frozenset(re.findall(r"'([^']+)'", values))
                for kind, values in re.findall(r'(\w+): \[([^\]]*)\]', block)}
    assert frontend == support_levels.GATED_CAPABILITIES


# ---- the store ----

def test_supported_types_are_never_refused():
    assert support_levels.experimental_refusal(None, 9, 'moonraker') is None
    assert support_levels.experimental_refusal(None, 9, None) is None


def test_opt_in_store_fails_closed(graph, monkeypatch):
    experimental(monkeypatch, 'bambu')
    assert support_levels.experimental_refusal(graph, 9, 'bambu') == support_levels.EXPERIMENTAL_REFUSAL
    opt_in(graph)
    assert support_levels.experimental_refusal(graph, 9, 'bambu') is None
    assert support_levels.experimental_refusal(graph, 9, 'moonraker') is None  # not experimental
    # an opt-in recorded for one type never covers another type
    experimental(monkeypatch, 'moonraker')
    assert support_levels.experimental_refusal(graph, 9, 'moonraker') == support_levels.EXPERIMENTAL_REFUSAL
    # a malformed store enables nothing
    graph.execute(text("UPDATE system_config SET value='[1]' WHERE key=:k"), {'k': support_levels.CONFIG_KEY}); graph.commit()
    assert support_levels.experimental_refusal(graph, 9, 'bambu') == support_levels.EXPERIMENTAL_REFUSAL
    opt_in(graph, enabled=True)
    assert support_levels.experimental_refusal(graph, 9, 'bambu') is None
    opt_in(graph, enabled=False)
    assert support_levels.experimental_refusal(graph, 9, 'bambu') == support_levels.EXPERIMENTAL_REFUSAL


def test_deleting_a_printer_drops_its_opt_in(graph, monkeypatch):
    from modules.printers import routes_experimental  # noqa: F401  (registers the delete listener)
    experimental(monkeypatch, 'bambu')
    printer = Printer(name='Disposable experimental printer', org_id=1, api_type='bambu')
    graph.add(printer); graph.commit()
    pid = printer.id
    opt_in(graph, pid)
    graph.delete(printer); graph.commit()
    raw = graph.execute(text('SELECT value FROM system_config WHERE key=:k'), {'k': support_levels.CONFIG_KEY}).scalar_one()
    assert str(pid) not in (raw if isinstance(raw, dict) else __import__('json').loads(raw))


def test_forget_printer_locks_shared_store_before_reading(graph):
    """Compile the real read for PostgreSQL; exercise its mutation on local SQLite."""
    from sqlalchemy.dialects import postgresql

    graph.execute(text("UPDATE printers SET api_type='octoprint' WHERE id IN (9,10)"))
    opt_in(graph, 9)
    opt_in(graph, 10)
    reads = []
    connection = graph.connection()

    class CheckedConnection:
        def execute(self, statement, *args, **kwargs):
            compiled = str(statement.compile(dialect=postgresql.dialect()))
            if compiled.lstrip().upper().startswith('SELECT'):
                reads.append(compiled)
                assert 'FOR UPDATE' in compiled, 'Deletion must lock before reading the shared opt-in store'
            return connection.execute(statement, *args, **kwargs)

    support_levels.forget_printer(CheckedConnection(), 9)
    assert len(reads) == 1
    assert not support_levels.experimental_enabled(graph, 9, 'octoprint')
    assert support_levels.experimental_enabled(graph, 10, 'octoprint')


# ---- printer list and detail ----

def test_printer_list_and_detail_report_level_and_opt_in(graph, monkeypatch):
    from modules.printers.routes_crud import list_printers, get_printer
    from modules.printers.schemas import PrinterResponse
    graph.execute(text("UPDATE printers SET shared=FALSE,tags='[]',timelapse_enabled=FALSE,slot_count=COALESCE(slot_count,4) WHERE id=9")); graph.commit()

    def views():
        row = next(p for p in list_printers(current_user=USER, db=graph) if p.id == 9)
        return PrinterResponse.model_validate(row), PrinterResponse.model_validate(get_printer(9, USER, USER, graph))

    for item in views():
        assert (item.support_level, item.experimental_actions_enabled) == ('supported', False)
        assert item.model_dump()['support_level'] == 'supported'
    opt_in(graph)  # A stored entry from before Bambu skip left Experimental.
    for item in views():
        assert (item.support_level, item.experimental_actions_enabled) == ('supported', False)
    experimental(monkeypatch, 'bambu')
    for item in views():
        assert (item.support_level, item.experimental_actions_enabled) == ('experimental', True)
    opt_in(graph, enabled=False)
    for item in views():
        assert (item.support_level, item.experimental_actions_enabled) == ('experimental', False)


# ---- dispatch ----

@pytest.mark.parametrize('stored_type', ['Moonraker', ' Moonraker '])
def test_legacy_printer_type_reaches_dispatch_preparation(review_db, tmp_path, monkeypatch, stored_type):
    from modules.printers import dispatch, dispatch_orchestration
    configure_dispatch(review_db, tmp_path, monkeypatch, protocol=stored_type)
    monkeypatch.setattr(dispatch_orchestration, 'dispatch_prepared',
                        lambda job, creds, *args: (True, creds['api_type']))
    assert dispatch.dispatch_job(59, 53) == (True, 'moonraker')

def test_dispatch_job_refuses_before_any_device_step_then_proceeds_after_opt_in(review_db, tmp_path, monkeypatch):
    from modules.printers import dispatch, dispatch_acquisition, smart_plug, dispatch_orchestration
    configure_dispatch(review_db, tmp_path, monkeypatch)
    review_db.execute(text("UPDATE jobs SET status='pending' WHERE id=53")); review_db.commit()
    experimental(monkeypatch, 'moonraker')

    def forbidden(*a, **kw):
        pytest.fail('An unopted Experimental printer must not reach device I/O')
    monkeypatch.setattr(dispatch, '_dispatch_moonraker', forbidden)
    monkeypatch.setattr(dispatch_acquisition, 'bounded_status_is_idle', forbidden)
    monkeypatch.setattr(smart_plug, 'prepare_bounded_dispatch_power', forbidden)
    assert dispatch.dispatch_job(59, 53) == (False, support_levels.EXPERIMENTAL_REFUSAL)
    assert 'experimental_not_enabled' in support_levels.EXPERIMENTAL_REFUSAL
    opt_in(review_db, 59)
    monkeypatch.setattr(dispatch_orchestration, 'dispatch_prepared', lambda *a, **k: (True, 'reached'))
    assert dispatch.dispatch_job(59, 53) != (False, support_levels.EXPERIMENTAL_REFUSAL)


def test_admission_refuses_then_admits_and_recheck_refuses_after_revocation(setup, review_db, monkeypatch):
    from modules.printers.dispatch_admission import admit, recheck_admitted
    engine, provider, inputs = setup
    experimental(monkeypatch, 'moonraker')
    refused = admit(engine, **inputs)
    assert not refused.admitted and refused.reason == support_levels.EXPERIMENTAL_REFUSAL
    opt_in(review_db, 59)
    assert admit(engine, **inputs).admitted
    opt_in(review_db, 59, enabled=False)
    rechecked = recheck_admitted(engine, **inputs)
    assert not rechecked.admitted and rechecked.reason.startswith('experimental_not_enabled')


def test_final_command_boundary_rechecks_the_opt_in(setup, review_db, monkeypatch):
    from modules.printers import dispatch
    from modules.printers.maintenance_gate import command_context, ExperimentalNotEnabled
    engine, provider, inputs = setup
    experimental(monkeypatch, 'moonraker')
    sent, reports = [], []
    monkeypatch.setattr(dispatch, '_notify_start_outcome', lambda *a, **k: reports.append(k))
    with command_context(engine, inputs['job']):
        with pytest.raises(ExperimentalNotEnabled):
            dispatch._submit_print_command(lambda: sent.append(1) or True)
        assert sent == [] and reports[0]['gate_refusal'].code == 'experimental_not_enabled'
        opt_in(review_db, 59)
        assert dispatch._submit_print_command(lambda: sent.append(1) or True) and sent == [1]


def test_internal_command_helper_refuses_without_opt_in_but_never_a_safety_command(graph, monkeypatch):
    from modules.printers import route_utils
    experimental(monkeypatch, 'bambu')
    monkeypatch.setattr(route_utils, '_bambu_command', lambda printer, action: True)
    printer = graph.get(Printer, 9)
    assert route_utils._send_printer_command(printer, 'resume_print') is False
    for safety in ('pause_print', 'stop_print', 'cancel_print'):  # Vigil auto-pause, operator stop
        assert route_utils._send_printer_command(printer, safety) is True, safety
    opt_in(graph)
    assert route_utils._send_printer_command(printer, 'resume_print') is True


# ---- HTTP: controls, opt-in route, monitoring ----

@pytest.fixture
def experimental_app(token_client, review_db, monkeypatch, request):
    from modules.printers import routes_controls, routes_experimental, routes_crud
    experimental(monkeypatch, 'bambu')
    review_db.execute(text("UPDATE printers SET shared=FALSE,tags='[]',timelapse_enabled=FALSE,slot_count=COALESCE(slot_count,4) WHERE id=9")); review_db.commit()
    client, issue = token_client
    # Same wiring as modules/printers/routes.py (asserted separately below).
    client.app.include_router(routes_controls.router, dependencies=[Depends(routes_experimental.experimental_controls_guard)])
    client.app.include_router(routes_experimental.router)
    client.app.include_router(routes_crud.router)
    sent = []
    monkeypatch.setattr(routes_controls, '_send_printer_command', lambda printer, action: sent.append(action) or True)
    monkeypatch.setattr(routes_controls, '_bambu_command_direct', lambda printer, name, *a, **k: sent.append(name) or True)
    scopes = getattr(request, 'param', ['admin', 'write:printers', 'read:printers'])
    return client, issue(scopes), sent


def make_superadmin(db):
    db.execute(text('UPDATE users SET group_id=NULL WHERE id=3')); db.commit()


@pytest.mark.parametrize('action', CONTROL_ACTIONS)
def test_each_control_is_refused_without_opt_in(experimental_app, action):
    client, headers, sent = experimental_app
    response = client.post(f'/printers/9/{action}', headers=headers, json=CONTROL_BODIES.get(action))
    assert response.status_code == 409, response.text
    assert response.json()['detail']['code'] == 'experimental_not_enabled'
    assert 'Monitoring still works' in response.json()['detail']['message']
    assert sent == []


@pytest.mark.parametrize('action', SAFETY_ACTIONS)
@pytest.mark.parametrize('case', ['generic', 'rack', 'rack_store_unavailable'])
@pytest.mark.parametrize('experimental_app', [
    ['admin', 'write:printers', 'read:printers'], ['write:printers'],
], indirect=True, ids=['original_scopes', 'printer_write_only'])
def test_pause_and_stop_always_work_on_an_experimental_printer(experimental_app, action, case, review_db, monkeypatch):
    if case != 'generic':
        review_db.execute(text("UPDATE printers SET model='H3C' WHERE id=9"))
        review_db.commit()
    if case == 'rack_store_unavailable':
        def unavailable(*args):
            raise RuntimeError('store unavailable')
        monkeypatch.setattr(support_levels, '_read_store', unavailable)
    client, headers, sent = experimental_app
    response = client.post(f'/printers/9/{action}', headers=headers, json=CONTROL_BODIES.get(action))
    assert response.status_code == 200, response.text
    assert sent == [{'pause': 'pause_print', 'stop': 'stop_print'}[action]]


def test_opt_in_route_is_superadmin_only_audited_and_idempotent(experimental_app, review_db):
    client, headers, sent = experimental_app
    path = '/printers/9/experimental-actions'
    assert client.put(path, headers=headers, json={'enabled': True}).status_code == 403  # org admin
    make_superadmin(review_db)
    assert client.put(path, headers=headers, json={'enabled': 'yes'}).status_code == 422
    assert client.put('/printers/9999/experimental-actions', headers=headers, json={'enabled': True}).status_code == 404
    review_db.execute(text("UPDATE printers SET api_type='moonraker' WHERE id=10")); review_db.commit()
    assert client.put('/printers/10/experimental-actions', headers=headers, json={'enabled': True}).status_code == 409
    for _ in range(2):
        response = client.put(path, headers=headers, json={'enabled': True})
        assert response.status_code == 200, response.text
        assert response.json() == {'printer_id': 9, 'support_level': 'experimental', 'experimental_actions_enabled': True}
    assert client.put(path, headers=headers, json={'enabled': False}).json()['experimental_actions_enabled'] is False
    assert client.put(path, headers=headers, json={'enabled': False}).status_code == 200
    actions = review_db.execute(text("SELECT action FROM audit_logs WHERE action LIKE 'printer.experimental_actions_%' ORDER BY id")).scalars().all()
    assert actions == ['printer.experimental_actions_enabled', 'printer.experimental_actions_disabled']


def test_controls_work_after_opt_in_and_monitoring_never_needed_it(experimental_app, review_db):
    client, headers, sent = experimental_app
    make_superadmin(review_db)
    detail = client.get('/printers/9', headers=headers).json()  # monitoring read path, before any opt-in
    assert (detail['support_level'], detail['experimental_actions_enabled']) == ('experimental', False)
    assert client.post('/printers/9/plate-cleared', headers=headers).status_code == 200  # queue bookkeeping, exempt
    assert client.put('/printers/9/experimental-actions', headers=headers, json={'enabled': True}).status_code == 200
    assert client.get('/printers/9', headers=headers).json()['experimental_actions_enabled'] is True
    for action in ('pause', 'stop', 'speed'):
        assert client.post(f'/printers/9/{action}', headers=headers, json=CONTROL_BODIES.get(action)).status_code == 200, action
    assert sent == ['pause_print', 'stop_print', 'set_print_speed']
    client.put('/printers/9/experimental-actions', headers=headers, json={'enabled': False})
    assert client.post('/printers/9/resume', headers=headers).status_code == 409
    refused = review_db.execute(text("SELECT COUNT(*) FROM audit_logs WHERE action='printer.experimental_control_refused'")).scalar()
    assert refused >= 1


def test_production_router_guards_every_control_route():
    from fastapi.routing import APIRoute
    from modules.printers import routes as aggregate, routes_controls
    from modules.printers.routes_experimental import experimental_controls_guard
    keys = {(r.path, tuple(sorted(r.methods))) for r in routes_controls.router.routes if isinstance(r, APIRoute)}
    assert {path.rsplit('/', 1)[-1] for path, _ in keys} >= set(CONTROL_ACTIONS) | set(SAFETY_ACTIONS)
    seen = set()
    for route in aggregate.router.routes:
        key = (getattr(route, 'path', None), tuple(sorted(getattr(route, 'methods', ()))))
        if isinstance(route, APIRoute) and key in keys:
            seen.add(key)
            assert any(dep.call is experimental_controls_guard for dep in route.dependant.dependencies), route.path
    assert seen == keys


# ---- RBAC registration ----

def test_opt_in_route_is_registered_as_superadmin_only():
    from core.rbac_routes import write_exemption, _SUPERADMIN
    assert write_exemption('PUT', '/api/printers/{printer_id}/experimental-actions') == _SUPERADMIN


# ---- review round 1: fail closed on unknown types; opt-in bound to the printer; every control route keyed by printer ----

def test_a_type_missing_from_the_table_is_refused_but_pause_and_stop_work(graph, monkeypatch):
    from modules.printers import route_utils, support_levels
    monkeypatch.setattr(route_utils, '_bambu_command', lambda printer, action: True)
    printer = graph.get(Printer, 9)
    monkeypatch.setattr(printer, 'api_type', 'mystery_lan', raising=False)
    assert support_levels.support_level('mystery_lan') == 'unsupported'
    assert support_levels.command_refusal(printer).startswith('printer_type_unsupported')
    assert route_utils._send_printer_command(printer, 'resume_print') is False
    assert support_levels.experimental_refusal(graph, 9, None) is None  # a manual printer is not a device


def test_an_opt_in_does_not_follow_a_recycled_id_to_another_printer(graph, monkeypatch):
    from modules.printers import support_levels
    experimental(monkeypatch, 'bambu')
    opt_in(graph)
    assert support_levels.experimental_refusal(graph, 9, 'bambu') is None
    graph.execute(text("UPDATE printers SET name='A different printer' WHERE id=9")); graph.commit()
    assert support_levels.experimental_refusal(graph, 9, 'bambu') is not None


def test_every_controls_route_is_keyed_by_printer_id():
    """The guard finds the printer from {printer_id}; a control route without it would skip the guard."""
    from fastapi.routing import APIRoute
    from modules.printers import routes_controls
    for route in routes_controls.router.routes:
        if isinstance(route, APIRoute) and route.methods - {'GET', 'HEAD', 'OPTIONS'}:
            assert '{printer_id}' in route.path, route.path


def test_bambu_has_no_experimental_capabilities(graph):
    assert not support_levels.opt_in_applies('bambu')
    for family in ('bambu', 'moonraker'):
        for action in ('pause', 'resume', 'stop', 'speed', 'lights'):
            assert support_levels.control_refusal(graph, 9, family, action) is None
        assert support_levels.dispatch_refusal(graph, 9, family) is None
    assert support_levels.control_refusal(graph, 9, 'bambu', 'skip-objects') is None


def test_bambu_opt_in_put_refuses_both_values_and_preserves_stored_entry(token_client, review_db):
    from modules.printers import routes_experimental
    client, issue = token_client
    client.app.include_router(routes_experimental.router)
    make_superadmin(review_db)
    headers = issue(['admin', 'write:printers'])
    opt_in(review_db)
    store = text('SELECT value FROM system_config WHERE key=:key')
    params = {'key': support_levels.CONFIG_KEY}
    before = review_db.execute(store, params).scalar_one()
    for enabled in (True, False):
        response = client.put('/printers/9/experimental-actions', headers=headers, json={'enabled': enabled})
        assert response.status_code == 409 and response.json()['detail']['code'] == 'not_experimental'
    assert review_db.execute(store, params).scalar_one() == before
    assert not support_levels.experimental_enabled(review_db, 9, 'bambu')


def test_retired_ht_switch_is_unknown_and_does_not_toggle_existing_opt_in(experimental_app, review_db):
    client, headers, _ = experimental_app
    path = '/printers/9/experimental-actions'
    ht = {'capability': 'ams_ht', 'enabled': True}
    assert client.put(path, headers=headers, json=ht).status_code == 403
    make_superadmin(review_db)
    assert client.put(path, headers=headers, json={'enabled': True}).status_code == 200
    for enabled in (True, False):
        for capability in ('unknown', 'ams_ht'):
            response = client.put(path, headers=headers, json={'enabled': enabled, 'capability': capability})
            assert response.status_code == 422
    view = client.get('/printers/9', headers=headers).json()
    assert 'ams_ht_enabled' not in view and view['experimental_actions_enabled'] is True
    assert client.put(path, headers=headers, json={'enabled': False}).json()['experimental_actions_enabled'] is False


def test_printer_list_ignores_retired_bambu_opt_ins_and_reads_store_only_for_gated_types(graph, monkeypatch):
    from modules.printers.routes_crud import list_printers
    from modules.printers.schemas import PrinterResponse
    from unittest.mock import Mock
    graph.execute(text("UPDATE printers SET api_type='bambu',org_id=1,shared=FALSE,tags='[]',timelapse_enabled=FALSE WHERE id IN (9,10)"))
    opt_in(graph, 9)
    from core.models import SystemConfig
    config = graph.get(SystemConfig, support_levels.CONFIG_KEY)
    legacy = {**config.value['9'], 'name': graph.get(Printer, 10).name}
    config.value = {**config.value, 'ams_ht:10': legacy}
    graph.commit()
    read = Mock(wraps=support_levels._read_store)
    monkeypatch.setattr(support_levels, '_read_store', read)

    def views():
        return {row.id: PrinterResponse.model_validate(row) for row in list_printers(current_user=USER, db=graph)}
    rows = views()
    assert not rows[9].experimental_actions_enabled
    assert 'ams_ht_enabled' not in rows[9].model_dump()
    assert not rows[10].experimental_actions_enabled
    assert 'ams_ht_enabled' not in rows[10].model_dump()
    read.assert_not_called()
    graph.get(Printer, 10).api_type = 'elegoo'
    opt_in(graph, 10)
    rows = views()
    assert not rows[9].experimental_actions_enabled and rows[10].experimental_actions_enabled
    read.assert_called_once()
    read.side_effect = RuntimeError('store unavailable')
    rows = views()
    assert not rows[9].experimental_actions_enabled and not rows[10].experimental_actions_enabled
    support_levels.forget_printer(graph.connection(), 10)
    opt_in(graph, enabled=False)
    graph.refresh(config)
    assert config.value == {'ams_ht:10': legacy}


def test_printer_list_statement_count_constant_for_2_vs_20_bambu_printers(graph):
    """B89: GET /api/printers reads opt-in settings at most once per request, never per printer."""
    from sqlalchemy import event
    from modules.printers.routes_crud import list_printers
    from modules.printers.schemas import PrinterResponse

    graph.execute(text(
        "UPDATE printers SET api_type='bambu',org_id=1,shared=FALSE,tags='[]',"
        "timelapse_enabled=FALSE,slot_count=4 WHERE id IN (9,10)"
    ))
    graph.commit()

    def count_statements():
        statements = []

        def listener(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        engine = graph.get_bind()
        event.listen(engine, 'before_cursor_execute', listener)
        try:
            views = [PrinterResponse.model_validate(row) for row in list_printers(current_user=USER, db=graph)]
        finally:
            event.remove(engine, 'before_cursor_execute', listener)
        return views, statements

    views_2, stmts_2 = count_statements()
    assert len(views_2) == 2

    for idx in range(100, 118):
        graph.execute(text(
            "INSERT INTO printers(id,name,api_type,org_id,shared,is_active,tags,"
            "timelapse_enabled,slot_count,created_at,updated_at) "
            "VALUES(:id,:name,'bambu',1,FALSE,TRUE,'[]',FALSE,4,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
        ), {'id': idx, 'name': f'Bambu-{idx}'})
    graph.commit()

    views_20, stmts_20 = count_statements()
    assert len(views_20) == 20
    # The mapped attention lookup stays in the printer query, followed by one settings read.
    # B57: for an administrator the unresolved-start note adds one savepoint (two control statements) and
    # one batched read of the start records; a group administrator (USER) also reads the action-role
    # policy. Four statements for the whole list, never one per printer.
    assert len(stmts_20) == len(stmts_2) == 19
    lowered = [sql.lower() for sql in stmts_20]
    assert sum('from printer_dispatch_claims' in sql for sql in lowered) == 1
    assert sum(sql.startswith(('savepoint', 'release savepoint')) for sql in lowered) == 2
    printer_sql, settings_sql, policy_sql = [sql for sql in lowered if 'system_config' in sql]
    assert 'from printers' in printer_sql and 'join system_config' not in printer_sql
    assert 'from printers' not in settings_sql and 'from printers' not in policy_sql
    assert all(not v.experimental_actions_enabled for v in views_20)

    # Request-scoped read for gated types: a setting change shows on the next request without process cache.
    graph.execute(text("UPDATE printers SET api_type='elegoo' WHERE id IN (9, 10)"))
    graph.commit()
    views_gated_off, stmts_gated_off = count_statements()
    assert len(stmts_gated_off) == len(stmts_2)
    assert not next(v for v in views_gated_off if v.id == 9).experimental_actions_enabled
    opt_in(graph, 9)
    views_gated_on, stmts_gated_on = count_statements()
    assert len(stmts_gated_on) == len(stmts_2)
    assert next(v for v in views_gated_on if v.id == 9).experimental_actions_enabled
    assert not next(v for v in views_gated_on if v.id == 10).experimental_actions_enabled


def test_filtered_list_shares_settings_with_waiting_job_selection(graph):
    from sqlalchemy import event
    from core.models import SystemConfig
    from core.printer_maintenance import maintenance_key
    from modules.jobs.scheduler_job_order import set_job_order
    from modules.printers.routes_crud import list_printers

    graph.execute(text("UPDATE printers SET org_id=1, shared=FALSE, tags='[]', is_active=TRUE WHERE id IN (9,10)"))
    graph.execute(text("""UPDATE printers SET api_type='elegoo', tags='["lab"]' WHERE id=10"""))
    graph.add(SystemConfig(key=maintenance_key(10), value={'state': 'hold', 'note': 'Inspection'}))
    graph.execute(text("INSERT INTO jobs(id,item_name,printer_id,charged_to_org_id,status,priority,quantity,duration_hours) "
                       "VALUES(:id,'Box',10,1,'waiting_plate_clear',1,1,:hours)"),
                  [{'id': 801, 'hours': 3}, {'id': 802, 'hours': 1}])
    set_job_order(graph, 'shortest_first')
    opt_in(graph, 10)
    statements = []

    def record(conn, cursor, statement, *args):
        if 'system_config' in statement.lower():
            statements.append(statement)

    event.listen(graph.get_bind(), 'before_cursor_execute', record)
    try:
        printer, = list_printers(tag='lab', current_user=USER, db=graph)
    finally:
        event.remove(graph.get_bind(), 'before_cursor_execute', record)
    # Mapped attention evidence, the shared settings read and, for a group administrator, the
    # action-role policy read behind the unresolved-start note (B57).
    assert len(statements) == 3
    assert printer.id == 10 and printer.experimental_actions_enabled
    assert printer.maintenance['note'] == 'Inspection'
    assert printer.plate_clear['releases_job']['id'] == 802


@pytest.mark.parametrize('kind', sorted(support_levels.MONITOR_ONLY))
def test_monitor_only_printer_can_clear_its_stored_error(experimental_app, review_db, kind):
    client, headers, sent = experimental_app
    review_db.execute(text("UPDATE printers SET api_type=:kind,last_error_code='FAULT' WHERE id=9"), {'kind': kind})
    review_db.commit()
    assert review_db.get(Printer, 9).api_type in support_levels.MONITOR_ONLY
    response = client.post('/printers/9/clear-errors', headers=headers)
    assert response.status_code == 200
    assert response.json()['stored_error_cleared'] and not response.json()['command_sent']
    assert review_db.execute(text("SELECT last_error_code FROM printers WHERE id=9")).scalar_one() is None
    assert sent == []


def test_cc2_sending_and_controls_are_independent(experimental_app, review_db):
    client, headers, _ = experimental_app
    path = '/printers/9/experimental-actions'
    review_db.execute(text("UPDATE printers SET api_type='elegoo_cc2' WHERE id=9"))
    review_db.commit()
    assert client.put(path, headers=headers, json={'send_jobs': True}).status_code == 403
    make_superadmin(review_db)
    assert client.put(path, headers=headers, json={'send_jobs': 1}).status_code == 422
    for change, controls, sending in [
        ({'enabled': True}, True, False), ({'send_jobs': True}, True, True),
        ({'enabled': False}, False, True), ({'send_jobs': False}, False, False),
    ]:
        result = client.put(path, headers=headers, json=change)
        assert result.status_code == 200
        for item in (result.json(), client.get('/printers/9', headers=headers).json()):
            assert item['experimental_actions_enabled'] is controls
            assert item['experimental_send_jobs'] is sending
        assert (support_levels.dispatch_refusal(review_db, 9, 'elegoo_cc2') is None) is sending
        assert (support_levels.control_refusal(review_db, 9, 'elegoo_cc2', 'stop') is None) is controls


@pytest.mark.parametrize('active', [True, False])
def test_cc2_audits_only_the_setting_that_changed(experimental_app, review_db, active):
    client, headers, _ = experimental_app
    path = '/printers/9/experimental-actions'
    make_superadmin(review_db)
    review_db.execute(text("UPDATE printers SET api_type='elegoo_cc2' WHERE id=9"))
    review_db.commit()
    assert client.put(path, headers=headers, json={'enabled': True, 'send_jobs': True}).status_code == 200
    review_db.execute(text("UPDATE printers SET is_active=:active WHERE id=9"), {'active': active})
    review_db.commit()
    result = client.put(path, headers=headers, json={'enabled': True, 'send_jobs': False})
    assert result.status_code == 200
    assert result.json()['experimental_actions_enabled'] and not result.json()['experimental_send_jobs']
    actions = review_db.execute(text("SELECT action FROM audit_logs WHERE action LIKE 'printer.experimental_actions_%' ORDER BY id")).scalars().all()
    assert actions == ['printer.experimental_actions_enabled', 'printer.experimental_actions_disabled']


def test_legacy_cc2_controls_entry_and_non_boolean_flags_never_enable_sending(graph):
    from core.models import SystemConfig
    printer = graph.get(Printer, 9)
    printer.api_type = 'elegoo_cc2'
    legacy = {'enabled': True, 'api_type': printer.api_type, 'name': printer.name}
    for extra in ({}, {'send_jobs': 1}, {'send_jobs': 'true'}):
        graph.merge(SystemConfig(key=support_levels.CONFIG_KEY, value={'9': {**legacy, **extra}}))
        graph.commit()
        assert support_levels.control_refusal(graph, 9, printer.api_type, 'pause') is None
        assert support_levels.dispatch_refusal(graph, 9, printer.api_type) == support_levels.CC2_DISPATCH_REFUSAL
