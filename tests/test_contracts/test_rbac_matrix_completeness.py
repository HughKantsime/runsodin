"""Completeness of server-side permission-matrix enforcement (spec permissions-enforcement.md).

Reads the live route table of the real app (create_app() in a cert-G harness
subprocess) and checks, by walking each route's dependant tree (not source
text), that:
* every action key in core.rbac_policy maps to at least one route
  (core.rbac_routes.ACTION_ROUTES), and every mapped route exists;
* every mapped route carries core.rbac.require_action for its key, and every
  page route carries core.rbac.require_page for its page;
* every write route under /api is mapped to a key or has a documented
  exemption (core.rbac_routes.write_exemption);
* every page key either guards page-only endpoints or documents why its data
  comes from shared endpoints;
* the Settings > Permissions editor lists every key the server enforces.
"""
import re
from pathlib import Path

import pytest

from tests.test_contracts.test_cert_G_harness import run_probe

ROOT = Path(__file__).resolve().parents[2]

PROBE = r'''
from fastapi.routing import APIRoute
def marks(dependant, out):
    for sub in dependant.dependencies:
        for attr in ("__odin_rbac_action__", "__odin_rbac_page__", "__odin_token_scope__"):
            value = getattr(sub.call, attr, None)
            if value is not None:
                out.append([attr, value])
        marks(sub, out)
rows = []
for route in app.routes:
    if isinstance(route, APIRoute):
        found = []
        marks(route.dependant, found)
        for method in sorted(route.methods):
            rows.append({"method": method, "path": route.path, "marks": found})
OUT["routes"] = rows
'''


@pytest.fixture(scope="module")
def routes(tmp_path_factory):
    return run_probe("rbac-completeness", PROBE, tmp_path_factory.mktemp("rbac-completeness"))["routes"]


@pytest.fixture(scope="module")
def table(routes):
    return {(r["method"], r["path"]): r["marks"] for r in routes}


from core.rbac_policy import RBAC_DEFAULT_ACTION_ACCESS, RBAC_DEFAULT_PAGE_ACCESS  # noqa: E402
from core.rbac_routes import ACTION_FALLBACKS, ACTION_ROUTES, PAGE_ROUTES, PAGE_SHARED, write_exemption  # noqa: E402

WRITE = {"POST", "PUT", "PATCH", "DELETE"}


@pytest.mark.parametrize('method,path,scope', [
    ('GET', '/jobs/traceability/fields', 'read:jobs'),
    ('PUT', '/jobs/traceability/fields', 'write:jobs'),
    ('PUT', '/jobs/{job_id}/traceability/fields', 'write:jobs'),
])
def test_traceability_field_routes_require_job_scopes(table, method, path, scope):
    for prefix in ('/api', '/api/v1'):
        assert ['__odin_token_scope__', scope] in table[method, prefix + path]


def test_plate_plan_scopes(table):
    routes = ACTION_ROUTES["plate_plans.manage"]
    assert len(routes) == 10
    for method, path in routes:
        scope = "read:jobs" if method == "GET" else "write:jobs"
        for prefix in ("/api", "/api/v1"):
            assert ["__odin_token_scope__", scope] in table[method, prefix + path[4:]]


def test_every_action_key_is_mapped_to_routes():
    assert sorted(ACTION_ROUTES) == sorted(RBAC_DEFAULT_ACTION_ACCESS)
    assert all(ACTION_ROUTES[key] for key in ACTION_ROUTES)


@pytest.mark.parametrize('path,body', [
    ('/api/filaments/import-bambu', {}),
    ('/api/printers/1/slots/1/catalogue', {'filament_id': 1, 'spool_id': 1}),
    ('/api/print-jobs/1/mark-failed', {'reason': 'no_filament'}),
    ('/api/print-jobs/1/undo-failure', {}),
])
def test_release_write_routes_refuse_a_role_without_the_key(tmp_path, path, body):
    probe = '''
seed_user('denied', 'viewer')
reader = login('denied')
response = reader.post(PATH, json=BODY)
assert response.status_code == 403, response.text
OUT['status'] = response.status_code
'''.replace('PATH', repr(path)).replace('BODY', repr(body))
    result = run_probe('release-write-permissions', probe, tmp_path)
    assert result['status'] == 403
    assert result['_net_attempts'] == []


def test_every_page_key_guards_page_routes_or_documents_shared_data():
    assert set(PAGE_ROUTES) | set(PAGE_SHARED) == set(RBAC_DEFAULT_PAGE_ACCESS)
    assert not set(PAGE_ROUTES) & set(PAGE_SHARED)


@pytest.mark.parametrize("key", sorted(ACTION_ROUTES))
def test_mapped_routes_exist_and_declare_require_action(table, key):
    for method, path in ACTION_ROUTES[key]:
        assert (method, path) in table, (key, method, path)
        actions = [value for attr, value in table[(method, path)] if attr == "__odin_rbac_action__"]
        assert [key, ACTION_FALLBACKS.get((method, path))] in actions, (key, method, path, table[(method, path)])
        # the /api/v1 alias is the same handler and is enforced the same way
        alias = (method, "/api/v1" + path[len("/api"):])
        if alias in table:
            assert table[alias] == table[(method, path)], alias


@pytest.mark.parametrize("page", sorted(PAGE_ROUTES))
def test_page_routes_declare_require_page(table, page):
    for method, path in PAGE_ROUTES[page]:
        assert ["__odin_rbac_page__", page] in table[(method, path)], (page, method, path)


def test_no_route_declares_a_key_it_is_not_mapped_to(table):
    mapped = {(m, p, key) for key, routes in ACTION_ROUTES.items() for m, p in routes}
    for (method, path), marks in table.items():
        if not path.startswith("/api/") or path.startswith("/api/v1/"):
            continue
        for attr, value in marks:
            if attr == "__odin_rbac_action__":
                assert (method, path, value[0]) in mapped, (method, path, value)


def test_every_write_route_has_a_key_or_a_documented_exemption(table):
    mapped = {(m, p) for rs in ACTION_ROUTES.values() for m, p in rs}
    missing = sorted((m, p) for (m, p) in table if m in WRITE and p.startswith("/api/") and not p.startswith("/api/v1/")
                     and (m, p) not in mapped and not write_exemption(m, p))
    assert missing == []


def test_exemptions_do_not_shadow_mapped_routes():
    for key, rs in ACTION_ROUTES.items():
        for method, path in rs:
            assert write_exemption(method, path) is None, (key, method, path)


def test_permissions_editor_lists_every_enforced_key():
    source = (ROOT / "frontend/src/pages/admin/Permissions.tsx").read_text()
    groups = re.search(r"const PAGE_GROUPS = \[(.*?)\n\]", source, re.S).group(1)
    actions = re.search(r"const ACTION_GROUPS = \[(.*?)\n\]", source, re.S).group(1)
    assert set(re.findall(r"'([a-z_]+)'", re.sub(r"label: '[^']*'", "", groups))) == set(RBAC_DEFAULT_PAGE_ACCESS)
    assert set(re.findall(r"'([a-z_]+\.[a-z_]+)'", actions)) == set(RBAC_DEFAULT_ACTION_ACCESS)


def test_recipe_qualification_declares_production_scope_on_both_aliases(table):
    for prefix in ('/api', '/api/v1'):
        marks = table[('POST', prefix + '/products/production/recipes')]
        scopes = [value for attr, value in marks if attr == '__odin_token_scope__']
        assert scopes and set(scopes) == {'write:production'}
        outside = table[('POST', prefix + '/products/production/outside-prints/{print_job_id}/qualify-and-bind')]
        assert ['__odin_token_scope__', 'write:production'] in outside


def test_square_setup_scope_is_declared_only_on_the_two_delegated_routes(table):
    from modules.orders.square_setup_auth import SQUARE_SETUP_ROUTES
    for prefix in ('/api', '/api/v1'):
        delegated = {(method, path[len(prefix):]) for (method, path), marks in table.items()
                     if path.startswith(prefix + '/') and
                     ['__odin_token_scope__', 'write:square_setup'] in marks}
        if prefix == '/api':
            delegated = {(method, path) for method, path in delegated if not path.startswith('/v1/')}
        assert delegated == SQUARE_SETUP_ROUTES
        grant = table[('PUT', prefix + '/tokens/{token_id}/square-setup')]
        assert ['__odin_token_scope__', 'interactive'] in grant


def test_rfid_onboarding_is_in_live_matrix_and_declares_scopes_on_both_aliases(table):
    from rbac_endpoints_a import ENDPOINTS

    endpoints = {(method, path): (roles, body) for method, path, roles, body, _ in ENDPOINTS}
    read_path = '/api/spools/rfid-onboarding'
    merge_path = read_path + '/{spool_id}/merge'
    undo_path = read_path + '/{spool_id}/undo-binding'
    assert ('POST', undo_path) in ACTION_ROUTES['spools.edit']
    assert endpoints[('GET', read_path)][0]['viewer'] == 200
    assert endpoints[('POST', merge_path)][0]['viewer'] == 403
    assert endpoints[('POST', merge_path)][0]['operator'] == 200
    for prefix in ('/api', '/api/v1'):
        read = table[('GET', prefix + '/spools/rfid-onboarding')]
        merge = table[('POST', prefix + '/spools/rfid-onboarding/{spool_id}/merge')]
        assert ['__odin_token_scope__', 'read:spools'] in read
        assert ['__odin_token_scope__', 'write:spools'] in merge
        assert ['__odin_rbac_action__', ['spools.edit', None]] in merge


def test_pause_reminder_settings_are_in_the_matrix(table):
    assert ['__odin_rbac_action__', ['settings.edit', None]] in table[('PUT', '/api/config/pause-reminders')]
    assert ('GET', '/api/config/pause-reminders') in table


@pytest.mark.parametrize('route', ['components', 'finishing'])
def test_assembly_writes_declare_only_explicit_production_scope(table, route):
    for prefix in ('/api', '/api/v1'):
        marks = table[('POST', f'{prefix}/products/production/{route}')]
        assert {v for k, v in marks if k == '__odin_token_scope__'} == {'write:production'}


def test_custom_field_order_is_in_live_matrix_and_uses_definition_write_authority(table):
    from rbac_endpoints_a import ENDPOINTS

    roles = next(roles for method, path, roles, _, _ in ENDPOINTS if (method, path) == ('PUT', '/api/custom-fields/order'))
    assert (roles['viewer'], roles['operator'], roles['admin']) == (403, 403, 204)
    for prefix in ('/api', '/api/v1'):
        assert table['PUT', prefix + '/custom-fields/order'] == table['PATCH', prefix + '/custom-fields/{field_id}']


def test_camera_rediscovery_action_and_scope(table):
    for prefix in ('/api', '/api/v1'):
        marks = table[('POST', prefix + '/printers/{printer_id}/camera/rediscover')]
        assert ['__odin_rbac_action__', ['printers.edit', None]] in marks
        assert ['__odin_token_scope__', 'write:printers'] in marks
