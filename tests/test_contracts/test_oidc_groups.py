"""Group rules through the OIDC settings, identity and callback boundaries."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
from threading import Barrier

from cryptography.fernet import Fernet
import httpx
import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from tests.test_contracts.test_education_oidc_identity import (
    _CallbackHandler, _claims, _config, _oidc_client, _seed_oidc_config, oidc_db,
)
from tests.test_contracts.test_oidc_first_setup import setup_client
from tests.test_contracts.test_education_classes_migration import pg_engine
from tests.test_contracts.test_roster_sync import setup, review_db, imported

pytestmark = pytest.mark.usefixtures("education_license")
RULE = {"value": "Staff", "group_id": None, "role": "operator"}


def policy(**changes):
    return {"claim": "groups", "only_listed": False, "update_roles": False,
            "rules": [RULE], **changes}


def save(db, **changes):
    from modules.organizations.oidc_groups import save_mapping
    save_mapping(db, policy(**changes))
    db.commit()


def resolve(db, groups="Staff", info=None, verified=False, **extra):
    from modules.organizations.routes_oidc import _resolve_oidc_user
    claims = {**_claims(), **extra}
    if groups is not None:
        claims["groups"] = groups
    return _resolve_oidc_user(db, _config(), claims, info or {}, verified_email=verified)


def test_group_settings(setup_client, tier_license):
    client, engine, actor = setup_client
    url = "/admin/oidc"
    org = client.post("/orgs", json={"name": "School"}).json()["id"]
    mapping = policy(rules=[dict(RULE, group_id=org)])
    body = {"group_mapping": mapping}
    for changes in ({"role": "viewer"}, {"role": "admin", "group_id": org},
                    {"group_id": None, "_auth_kind": "user_api_token"}):
        actor.update(changes)
        assert client.put(url, json=body).status_code == 403
    actor.pop("_auth_kind")
    tier_license(None)
    assert client.put(url, json=body).status_code == 403
    tier_license("pro")
    assert client.put(url, json=body).status_code == 422
    assert client.put(url, json={"group_mapping": policy()}).status_code == 200
    tier_license("education")
    assert client.put(url, json=body).status_code == 200
    assert client.get(url).json()["group_mapping"] == mapping
    stored = client.get(url).json()
    assert client.put(url, json=body).status_code == 200
    assert client.get(url).json() == stored
    assert client.put(url, json=stored).status_code == 200
    assert client.put(url, json={"display_name": "School"}).status_code == 200
    assert client.get(url).json()["group_mapping"] == mapping
    assert "group_mapping" not in client.get("/auth/oidc/config").json()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM users")).scalar() == 1
        audit = str(conn.execute(text("SELECT details FROM audit_logs WHERE action='oidc_config_updated'")).all())
        assert "group_mapping" in audit and "Staff" not in audit


def test_invalid_settings_leave_whole_config_intact(setup_client):
    client, engine, _ = setup_client
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO groups(id,name,is_org) VALUES(7,'ordinary',FALSE)"))
    assert client.put("/admin/oidc", json={"unknown": True}).status_code == 422
    for invalid in [None, [], policy(unknown=1), policy(only_listed=1), policy(rules=[], only_listed=True), policy(update_roles="false"),
                    policy(claim="  "), policy(rules=[RULE] * 101),
                    *[policy(rules=[dict(RULE, **bad)]) for bad in (
                        {"role": "admin"}, {"unknown": 1}, {"value": ""}, {"value": "x"*513},
                        {"group_id": 7}, {"group_id": 999}, {"group_id": True})]]:
        assert client.put("/admin/oidc", json={"display_name": "Invalid", "group_mapping": invalid}).status_code == 422
        assert client.get("/admin/oidc").json() == {"configured": False}


@pytest.mark.parametrize("kind", ["new", "bound", "legacy", "adopted", "adopted_admin"])
def test_empty_rules_identical_results(oidc_db, kind):
    db = oidc_db
    if kind != "new":
        db.execute(text("INSERT INTO users(username,email,password_hash,role,group_id,oidc_issuer,oidc_subject,oidc_provider) "
                        "VALUES ('teacher','student@example.test','',:role,1,:iss,:sub,'entra')"),
                   {"role": "admin" if kind == "adopted_admin" else "operator",
                    "iss": _claims()["iss"] if kind == "bound" else None,
                    "sub": None if kind.startswith("adopted") else _claims()["sub"]})
        db.commit()
    before = resolve(db, verified=True)
    db.rollback()
    save(db, rules=[], update_roles=True)
    assert resolve(db, verified=True) == before


def test_order_case_and_missing_organization(oidc_db, tier_license):
    db = oidc_db
    db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(2,'Second',TRUE)"))
    save(db, rules=[dict(RULE, group_id=2), dict(RULE, value="Other", role="viewer")])
    first = resolve(db, ["Other", "Staff"])
    assert (first["group_id"], first["role"]) == (2, "operator")
    db.rollback()
    assert resolve(db, "staff")["role"] == "viewer"
    db.rollback()
    tier_license("pro")
    assert resolve(db)["role"] == "viewer"
    db.rollback()
    tier_license("education")
    save(db, rules=[dict(RULE, group_id=2), RULE])
    db.execute(text("DELETE FROM groups WHERE id=2"))
    db.commit()
    assert resolve(db)["role"] == "operator"
    db.rollback()
    db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(2,'Second',TRUE)"))
    save(db, rules=[dict(RULE, group_id=2)])
    db.execute(text("DELETE FROM groups WHERE id=2"))
    db.commit()
    assert resolve(db)["role"] == "viewer"


def test_unknown_claims_never_demote_or_satisfy_only_listed(oidc_db):
    from modules.organizations.routes_oidc import OIDCIdentityError
    db = oidc_db
    save(db, update_roles=True)
    assert resolve(db)["role"] == "operator"
    db.commit()
    for restricted in (False, True):
        save(db, update_roles=True, only_listed=restricted)
        for groups, extra in [(None, {}), (None, {"hasgroups": True}),
                              (None, {"_claim_names": {"groups": "src1"}}),
                              (["Staff", 1], {}), ({}, {}), (False, {}),
                              (["Staff"]*2001, {}), (["x"*513], {})]:
            if restricted:
                with pytest.raises(OIDCIdentityError, match="oidc_groups_unavailable"):
                    resolve(db, groups, **extra)
            else:
                assert resolve(db, groups, **extra)["role"] == "operator"
        db.rollback()
    with pytest.raises(OIDCIdentityError, match="oidc_group_not_allowed"):
        resolve(db, [])


def test_userinfo_requires_exact_subject_and_token_takes_priority(oidc_db):
    from modules.organizations.routes_oidc import OIDCIdentityError
    save(oidc_db, only_listed=True, claim="team")
    for sub in (None, "wrong"):
        with pytest.raises(OIDCIdentityError, match="oidc_groups_unavailable"):
            resolve(oidc_db, info={"sub": sub, "team": "Staff"})
    info = {"sub": _claims()["sub"], "team": "Staff"}
    with pytest.raises(OIDCIdentityError, match="oidc_group_not_allowed"):
        resolve(oidc_db, info=info, team=[])
    assert resolve(oidc_db, info=info)["role"] == "operator"


def test_an_unrelated_distributed_claim_is_not_missing_group_information(oidc_db):
    db = oidc_db
    save(db, update_roles=True)
    assert resolve(db)["role"] == "operator"
    info = {"sub": _claims()["sub"], "groups": []}
    assert resolve(db, None, info=info, _claim_names={"department": "src1"})["role"] == "viewer"
    assert resolve(db)["role"] == "operator"
    for names in ({"groups": "src1"}, "malformed"):
        assert resolve(db, None, info=info, _claim_names=names)["role"] == "operator"


@pytest.mark.parametrize("case", ["other_organization", "rostered"])
def test_rules_do_not_block_linking_an_existing_account(oidc_db, case):
    db = oidc_db
    db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(2,'Second',TRUE)"))
    save(db, rules=[dict(RULE, group_id=2)], update_roles=True)
    db.execute(text("INSERT INTO users(username,email,password_hash,role,group_id) "
                    "VALUES('student','student@example.test','','viewer',1)"))
    uid = db.execute(text("SELECT id FROM users WHERE username='student'")).scalar_one()
    if case == "rostered":
        from modules.organizations import oidc_groups
        db.execute(text("INSERT INTO education_memberships(org_id,user_id) VALUES(1,:id)"), {"id": uid})
        assert oidc_groups.education_managed(db, uid)
    linked = resolve(db, "Staff", verified=True)
    assert (linked["id"], linked["group_id"], linked["role"]) == (uid, 1, "viewer")
    again = resolve(db, "Staff", verified=True)
    assert (again["id"], again["group_id"], again["role"]) == (uid, 1, "viewer")


def test_request_local_userinfo_allowlist(monkeypatch):
    from core import itar, outbound_http
    from modules.organizations.oidc_handler import OIDCHandler
    real_client = httpx.Client
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={
        "sub": "s", "team": ["A"], "groups": "B", "other": "C"}))
    monkeypatch.setattr(outbound_http.httpx, "Client", lambda **kw: real_client(transport=transport, **kw))
    monkeypatch.setattr(itar, "pin_for_request", lambda url: nullcontext())
    handler = OIDCHandler("client", "test", "tenant", "https://callback")

    async def discovery():
        return {"userinfo_endpoint": "https://issuer.example/userinfo"}

    monkeypatch.setattr(handler, "_get_oidc_config", discovery)
    assert asyncio.run(handler.get_user_info("fixture", group_claim="team")) == {"sub": "s", "team": ["A"]}
    assert asyncio.run(handler.get_user_info("fixture")) == {"sub": "s"}


def test_binding_and_adoption_do_not_apply_role_rules(oidc_db):
    from modules.organizations.routes_oidc import OIDCIdentityError
    db = oidc_db
    save(db, only_listed=True, update_roles=True)
    db.execute(text("INSERT INTO users(username,email,password_hash,role,group_id) "
                    "VALUES('local','student@example.test','','admin',1)"))
    with pytest.raises(OIDCIdentityError, match="oidc_email_conflict"):
        resolve(db, verified=True)
    db.execute(text("UPDATE users SET role='viewer'"))
    assert resolve(db, verified=True)["role"] == "viewer"
    db.execute(text("UPDATE users SET oidc_issuer=NULL"))
    with pytest.raises(OIDCIdentityError, match="oidc_group_not_allowed"):
        resolve(db, [])
    assert resolve(db)["role"] == "viewer"
    assert resolve(db)["role"] == "operator"


@pytest.mark.parametrize("role,org,password,mfa", [
    ("admin", None, "", False), ("admin", 1, "", False),
    ("viewer", 1, "local", False), ("viewer", 1, "", True),
])
def test_protected_accounts(oidc_db, role, org, password, mfa):
    from modules.organizations.routes_oidc import OIDCIdentityError
    db = oidc_db
    resolve(db)
    db.execute(text("UPDATE users SET role=:role,group_id=:org,password_hash=:password,mfa_enabled=:mfa"),
               dict(role=role, org=org, password=password, mfa=mfa))
    save(db, only_listed=True, update_roles=True)
    assert resolve(db)["role"] == role
    if role == "admin":
        for groups in (None, []):
            assert resolve(db, groups)["role"] == role
    else:
        with pytest.raises(OIDCIdentityError, match="oidc_group_not_allowed"):
            resolve(db, [])


def test_roster_identity_grant_and_membership_are_unchanged(setup):
    db, _, _ = setup
    imported(setup)
    uid = db.execute(text("SELECT user_id FROM education_roster_identities WHERE subject='google-student'")).scalar_one()
    db.execute(text("UPDATE users SET oidc_issuer=:iss,oidc_subject=:sub WHERE id=:id"), {**_claims(), "id": uid})
    save(db, update_roles=True)
    grants = text("SELECT * FROM education_cost_center_grants ORDER BY id")
    before = db.execute(grants).all()
    assert resolve(db, email="student.new@example.test")["role"] == "viewer"
    assert db.execute(grants).all() == before


def test_callback_denial_sync_session_and_privacy(oidc_db, monkeypatch, caplog):
    from core.dependencies import validate_access_token
    from modules.organizations import oidc_handler
    from modules.organizations.routes_oidc import oidc_state_binding
    db = oidc_db
    _seed_oidc_config(db)
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    sentinel = "membership-never-retained"
    info = {"sub": _claims()["sub"]}

    class Handler(_CallbackHandler):
        async def get_user_info(self, token, *, group_claim=None):
            assert group_claim == "team"
            return info

    monkeypatch.setattr(oidc_handler, "create_handler_from_config", lambda *_: Handler())
    client = _oidc_client(db)

    def callback():
        client.cookies.set("odin_oidc_bind", oidc_state_binding("fixture-state"))
        return client.get("/auth/oidc/callback?code=fixture-code&state=fixture-state",
                          follow_redirects=False).headers["location"]

    save(db, claim="team", only_listed=True)
    assert callback() == "/?error=oidc_groups_unavailable"
    info["team"] = [sentinel]
    assert callback() == "/?error=oidc_group_not_allowed"
    assert db.execute(text("SELECT count(*) FROM users")).scalar_one() == 0
    info["team"].append("Staff")
    location = callback()
    assert location.startswith("/#oidc_code=")
    token = client.post("/auth/oidc/exchange", json={"code": location.split("=")[1]}).json()["access_token"]
    assert validate_access_token(token, db)["role"] == "operator"
    info["team"] = [sentinel]
    assert callback() == "/?error=oidc_group_not_allowed"
    save(db, claim="team")
    assert callback().startswith("/#oidc_code=")
    assert validate_access_token(token, db)["role"] == "operator"
    save(db, claim="team", update_roles=True)
    from tests.test_contracts.test_audit_completeness import refuse_audit
    listener = refuse_audit(db, "user.role_changed")
    try:
        assert callback() == "/?error=auth_failed"
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)
    assert validate_access_token(token, db)["role"] == "operator"
    assert callback().startswith("/#oidc_code=")
    assert validate_access_token(token, db)["role"] == "viewer"
    # Refusing the sign-in must not leave the earlier session with the old role.
    info["team"] = ["Staff"]
    save(db, claim="team", only_listed=True, update_roles=True)
    assert callback().startswith("/#oidc_code=")
    assert validate_access_token(token, db)["role"] == "operator"
    del info["team"]
    assert callback() == "/?error=oidc_groups_unavailable"
    assert validate_access_token(token, db)["role"] == "operator"
    info["team"] = [sentinel]
    listener = refuse_audit(db, "user.role_changed")
    try:
        assert callback() == "/?error=auth_failed"
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)
    assert validate_access_token(token, db)["role"] == "operator"
    assert callback() == "/?error=oidc_group_not_allowed"
    assert validate_access_token(token, db)["role"] == "viewer"
    db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(2,'Other',TRUE)"))
    save(db, claim="team", rules=[dict(RULE, group_id=2)], update_roles=True, only_listed=True)
    info["team"].append("Staff")
    assert callback().startswith("/#oidc_code=")
    assert tuple(db.execute(text("SELECT group_id,role FROM users")).one()) == (1, "viewer")
    events = db.execute(text("SELECT action,details FROM audit_logs")).all()
    assert "oidc_group_other_organization" in str(events)
    assert "oidc_groups_unavailable" in str(events) and "oidc_group_not_allowed" in str(events)
    change = next(json.loads(d) for action, d in events if action == "user.role_changed")
    assert (change["old_role"], change["new_role"]) == ("operator", "viewer")
    assert sentinel not in caplog.text and sentinel not in str(events)
    assert all(sentinel not in line for line in db.connection().connection.driver_connection.iterdump())


def test_first_eligible_rule_and_scoped_token_after_demotion(oidc_db):
    from core.auth import hash_password
    from core.dependencies import resolve_user_api_token
    import secrets

    db = oidc_db
    user = resolve(db)
    db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(2,'Second',TRUE)"))
    save(db, rules=[dict(RULE, group_id=2, role="viewer"), dict(RULE, group_id=1),
                    dict(RULE, role="viewer")], update_roles=True)
    promoted = resolve(db)
    assert (promoted["group_id"], promoted["role"]) == (1, "operator")
    token = "odin_" + secrets.token_urlsafe(32)
    db.execute(text("INSERT INTO api_tokens(user_id,name,token_hash,token_prefix,scopes) "
                    "VALUES(:id,'test',:hashed,:prefix,:scopes)"),
               {"id": user["id"], "hashed": hash_password(token), "prefix": token[:10],
                "scopes": json.dumps(["agent:write"])})
    db.commit()
    assert resolve_user_api_token(token, db)["role"] == "operator"
    assert resolve(db, [])["role"] == "viewer"
    db.commit()
    assert resolve_user_api_token(token, db) is None


def test_new_verified_identity_keeps_adoption_boundary(oidc_db):
    from modules.organizations.routes_oidc import OIDCIdentityError
    db = oidc_db
    db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(2,'Second',TRUE)"))
    save(db, rules=[dict(RULE, group_id=2)])
    db.execute(text("INSERT INTO users(username,email,password_hash,role,group_id) "
                    "VALUES('local','student@example.test','','viewer',2)"))
    with pytest.raises(OIDCIdentityError, match="oidc_email_conflict"):
        resolve(db, verified=True)
    db.rollback()
    assert resolve(db, verified=True)["group_id"] == 2


def concurrent_sign_ins(engine):
    with Session(engine) as db:
        save(db, update_roles=True)
    for groups, expected in (("Staff", "operator"), ([], "viewer")):
        start = Barrier(2)

        def sign_in(_):
            with Session(engine) as db:
                start.wait(timeout=10)
                user = resolve(db, groups)
                db.commit()
                return user["id"], user["role"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(sign_in, range(2)))
        assert results[0] == results[1] and results[0][1] == expected
        with Session(engine) as db:
            assert db.execute(text("SELECT role FROM users WHERE oidc_subject='subject-1'")).scalar_one() == expected


def test_concurrent_sign_ins_sqlite(oidc_db):
    concurrent_sign_ins(oidc_db.get_bind())


@pytest.mark.postgresql
@pytest.mark.integration
def test_concurrent_sign_ins_postgresql(pg_engine):
    from core.schema import bootstrap_database
    bootstrap_database(pg_engine)
    with pg_engine.begin() as conn:
        conn.execute(text("INSERT INTO groups(id,name,is_org) VALUES(1,'School',TRUE)"))
    concurrent_sign_ins(pg_engine)
