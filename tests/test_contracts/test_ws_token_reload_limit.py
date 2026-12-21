"""Reload budget on the real WS-token route, with in-process requests only."""
import logging

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded


def test_reload_budget_is_shared_by_accounts_on_the_same_ip(monkeypatch):
    from core import license_lock
    from core.db import get_db
    from core.dependencies import get_current_user
    from core.rate_limit import limiter
    from modules.organizations import routes_auth

    # Isolate issuance from authentication/storage: this test exercises the route's
    # actual limiter, not license policy, token contents, or a real user account.
    monkeypatch.setattr(license_lock, 'authorize_user', lambda *args, **kwargs: None)
    monkeypatch.setattr(routes_auth, 'capability_snapshot_id', lambda *args: 'test-snapshot')
    monkeypatch.setattr(routes_auth, 'create_access_token', lambda **kwargs: 'test-token')
    app = FastAPI()
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.include_router(routes_auth.router, prefix='/api')
    app.dependency_overrides[get_db] = lambda: None

    def principal(request: Request):
        return {'id': int(request.headers.get('x-test-user', '1')),
                'username': 'synthetic-viewer', 'role': 'viewer', 'group_id': 1}

    app.dependency_overrides[get_current_user] = principal

    @app.middleware('http')
    async def peer(request, call_next):
        request.scope['client'] = (request.headers.get('x-test-peer', '192.0.2.1'), 12345)
        return await call_next(request)

    limiter._storage.reset()
    try:
        with TestClient(app) as client:
            # Three ordinary reloads succeed on a fresh IP bucket.
            assert [client.post('/api/auth/ws-token').status_code for _ in range(3)] == [200] * 3
            # Another account/tab behind that IP spends the same remaining budget.
            assert [client.post('/api/auth/ws-token', headers={'x-test-user': '2'}).status_code
                    for _ in range(7)] == [200] * 7
            assert client.post('/api/auth/ws-token').status_code == 429
            assert client.post('/api/auth/ws-token', headers={'x-test-peer': '192.0.2.2'}).status_code == 200
    finally:
        limiter._storage.reset()


@pytest.mark.parametrize('stage', ['anonymous', 'authentication', 'issuance', 'unavailable', 'printer_lock'])
def test_ws_refusal_logged_once_without_changing_response(stage, monkeypatch, caplog):
    from core import license_lock
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.organizations import routes_auth

    if stage == 'unavailable':
        refusal = license_lock.LicenseLockError('license_policy_unavailable', status=503)
    elif stage == 'printer_lock':
        # A lock on something other than a user must not be logged as a user id.
        refusal = license_lock.LicenseLockError('license_printer_locked', resource_id=9, resource_type='printer')
    else:
        refusal = license_lock.LicenseLockError('license_user_locked', resource_id=17, revision=3)

    def principal():
        if stage in ('authentication', 'printer_lock'):
            raise refusal
        return None if stage == 'anonymous' else {'id': 17}

    def refuse_issuance(db, user_id, *, issuance):
        assert issuance and user_id == 17
        raise refusal

    monkeypatch.setattr(license_lock, 'authorize_user', refuse_issuance)
    app = FastAPI()
    app.include_router(routes_auth.router, prefix='/api')
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[get_current_user] = principal
    routes_auth.limiter._storage.reset()
    try:
        with TestClient(app) as client, caplog.at_level(logging.INFO, logger=routes_auth.log.name):
            response = client.post('/api/auth/ws-token')
    finally:
        routes_auth.limiter._storage.reset()

    if stage == 'anonymous':
        assert response.status_code == 401
        assert response.json() == {'detail': 'Not authenticated'}
        expected = 'Live updates connection refused user_id=unknown status=401 code=Not authenticated'
    else:
        assert response.status_code == refusal.status_code
        assert response.json() == {'detail': refusal.detail}
        who = 'unknown' if stage == 'printer_lock' else 17
        expected = f'Live updates connection refused user_id={who} status={refusal.status_code} code={refusal.detail["code"]}'
    assert [r.getMessage() for r in caplog.records
            if r.name == routes_auth.log.name and r.levelno == logging.INFO] == [expected]
