"""Cert F / cluster B — check embedded UI fixtures against current in-process routes."""
import json
import re
from pathlib import Path

import pytest
from sqlalchemy import text
from tests.test_contracts.test_api_token_delegation_behavior import token_client
from tests.test_contracts.test_spool_slot_prevention import graph, review_db, USER

COMPONENTS = Path(__file__).resolve().parents[2] / "frontend/src/components"
ORG_FIXTURE = COMPONENTS / "admin/OrgManager.access.cert.test.tsx"


@pytest.fixture
def web_client(token_client, enterprise_license):
    from core.dependencies import get_current_user
    from modules.organizations import routes, routes_auth, routes_permissions, routes_users
    from modules.system import routes_health

    client, _ = token_client
    for module in (routes, routes_auth, routes_permissions, routes_users, routes_health):
        client.app.include_router(module.router)
    client.app.dependency_overrides[get_current_user] = lambda: {
        **USER, 'group_id': None, 'username': 'admin', 'email': 'admin@example.test', '_auth_kind': 'session_jwt',
    }
    return client


def _embedded(path):
    source = path.read_text()
    match = re.search(r"const WIRE: any = (\{.*?\})\n// WIRE-END", source, re.S)
    assert match, path
    return json.loads(match[1])


def _check_fields(path, produced):
    embedded = _embedded(path)
    assert embedded.keys() == produced.keys()
    for key, value in embedded.items():
        live = produced[key]
        assert type(value) is type(live), key
        if isinstance(value, list):
            assert value and live, key
            for row in value:
                assert row.keys() == live[0].keys(), key
        else:
            assert value.keys() == live.keys(), key


def _get(client, path):
    response = client.get(path)
    response.raise_for_status()
    return response.json()


def test_token_wire_fields(web_client):
    response = web_client.post('/tokens', json={'name': 'Wire fixture', 'scopes': ['read:printers']})
    response.raise_for_status()
    _check_fields(COMPONENTS / "auth/APITokenManager.crud.cert.test.tsx", {
        'tokens_create': response.json(), 'tokens_list': _get(web_client, '/tokens'),
    })


def test_session_wire_fields(web_client, review_db):
    review_db.execute(text("INSERT INTO active_sessions(user_id,token_jti) VALUES(3,'wire-session')"))
    review_db.commit()
    _check_fields(COMPONENTS / "auth/SessionManager.devices.cert.test.tsx", {'sessions_list': _get(web_client, '/sessions')})


def test_group_wire_fields(web_client):
    _check_fields(COMPONENTS / "admin/GroupManager.groups.cert.test.tsx", {
        'groups_list': _get(web_client, '/groups'), 'users_list': _get(web_client, '/users'),
        'license': _get(web_client, '/license'),
    })


def test_org_wire_fields(web_client, graph):
    _check_fields(ORG_FIXTURE, {
        'orgs_list': _get(web_client, '/orgs'), 'users_list_with_orgs': _get(web_client, '/users'),
        'groups_list_with_orgs': _get(web_client, '/groups'), 'printers_list': [_current_printer(graph)],
        'license': _get(web_client, '/license'), 'permissions': _get(web_client, '/permissions'),
        'auth_me_admin': _get(web_client, '/auth/me'),
    })


def _current_printer(graph):
    from modules.printers.routes_crud import list_printers
    from modules.printers.schemas import PrinterResponse
    graph.execute(text("UPDATE printers SET shared=FALSE,tags='[]',timelapse_enabled=FALSE WHERE id=9"))
    graph.commit()
    rows = list_printers(current_user=USER, db=graph)
    return PrinterResponse.model_validate(next(row for row in rows if row.id == 9)).model_dump(mode='json')


def test_embedded_printer_wire_matches_current_route_without_capture_dependency(graph):
    """The printer fixture also has a self-contained live producer check."""
    from modules.printers.schemas import PrinterResponse
    live = _current_printer(graph)
    embedded = _embedded(ORG_FIXTURE)
    for printer in embedded['printers_list']:
        assert sorted(printer) == sorted(live)
        assert printer['display_state'] == PrinterResponse.model_validate(printer).display_state
        assert printer['state_needs_attention'] is live['state_needs_attention'] is False
        for slot in printer['filament_slots']:
            assert slot.keys() == live['filament_slots'][0].keys()
            assert slot['rack_filament'] == live['filament_slots'][0]['rack_filament']
        assert printer['installed_nozzles'] == live['installed_nozzles']
        assert printer['last_print_outcome'] is live['last_print_outcome'] is None
        assert printer['maintenance'] == live['maintenance']
        assert printer['plate_clear'] == live['plate_clear']
