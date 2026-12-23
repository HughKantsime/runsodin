"""OIDC group settings and sign-in policy. Memberships live only in this request."""
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import JSON, bindparam, text

from license_manager import get_license


class OIDCIdentityError(RuntimeError):
    def __init__(self, code: str, username=None):
        super().__init__(code)
        self.code = code
        self.username = username
        self.demoted = None  # the refused account, when its stored role was lowered too


class GroupRule(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    value: str = Field(min_length=1, max_length=512, pattern=r"\S")
    group_id: int | None = Field(default=None, gt=0, le=2147483647)
    role: Literal["viewer", "operator"]


class GroupMapping(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    claim: str = Field(default="groups", min_length=1, max_length=512, pattern=r"^\S+$")
    rules: list[GroupRule] = Field(default_factory=list, max_length=100)
    only_listed: bool = False
    update_roles: bool = False


def load_mapping(db) -> GroupMapping:
    row = db.execute(text("SELECT value FROM system_config WHERE key='oidc_group_mapping'")).first()
    if not row:
        return GroupMapping()
    # PostgreSQL returns JSON objects and SQLite returns their serialized form.
    if isinstance(row.value, str):
        return GroupMapping.model_validate_json(row.value)
    return GroupMapping.model_validate(row.value)


def _organizations(db, rules):
    ids = {rule.group_id for rule in rules if rule.group_id is not None}
    if not ids or not get_license().has_feature("user_groups"):
        return set()
    query = text("SELECT id FROM groups WHERE is_org IS TRUE AND id IN :ids").bindparams(
        bindparam("ids", expanding=True))
    return set(db.execute(query, {"ids": sorted(ids)}).scalars())


def save_mapping(db, raw):
    try:
        mapping = GroupMapping.model_validate(raw)
    except ValidationError:
        raise HTTPException(422, "Check the group claim and rules. Use up to 100 rules with a group value and a viewer or operator role.") from None
    if mapping.only_listed and not mapping.rules:
        raise HTTPException(422, "Add at least one group rule, or turn off “Only people in a listed group can sign in”.")
    if mapping == load_mapping(db):
        return False
    available = _organizations(db, mapping.rules)
    if any(rule.group_id is not None and rule.group_id not in available for rule in mapping.rules):
        raise HTTPException(422, "Choose an available organization or remove it from the rule.")
    statement = text("INSERT INTO system_config(key,value) VALUES ('oidc_group_mapping',:value) "
                     "ON CONFLICT(key) DO UPDATE SET value=:value").bindparams(bindparam("value", type_=JSON))
    db.execute(statement, {"value": mapping.model_dump()})
    return True


def _held_elsewhere(claim, names):
    """Microsoft lists a claim here when it was too large for the token. Other claims don't matter."""
    return names is not None and (not isinstance(names, dict) or claim in names)


def memberships(claim, token, info):
    if claim in token:
        raw = token[claim]
    elif "hasgroups" in token or _held_elsewhere(claim, token.get("_claim_names")):
        return None
    elif info.get("sub") == token["sub"]:
        raw = info.get(claim)
    else:
        return None
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or len(raw) > 2000:
        return None
    if any(not isinstance(value, str) or len(value) > 512 for value in raw):
        return None
    return set(raw)


class SignInGroups:
    def __init__(self, db, claims, user_info):
        self.mapping = load_mapping(db)
        self.known = False
        self.matches = []
        if not self.mapping.rules:
            return
        # Serialize simultaneous first sign-ins before either looks up the subject.
        # The identity row itself may not exist yet. No provider I/O under this lock.
        if db.get_bind().dialect.name == "sqlite":
            db.execute(text("UPDATE system_config SET value=value WHERE key='oidc_group_mapping'"))
        else:
            db.execute(text("SELECT key FROM system_config WHERE key='oidc_group_mapping' FOR UPDATE"))
        self.mapping = load_mapping(db)
        values = memberships(self.mapping.claim, claims, user_info)
        if values is None:
            return
        self.known = True
        matches = [r for r in self.mapping.rules if r.value in values]
        available = _organizations(db, matches)
        self.matches = [r for r in matches if r.group_id is None or r.group_id in available]

    @property
    def rule(self) -> GroupRule | None:
        return self.matches[0] if self.matches else None

    def require_allowed(self, db, user=None):
        if user and user.role == "admin":
            return
        if self.mapping.rules and self.mapping.only_listed and not self.rule:
            reason = "oidc_group_not_allowed" if self.known else "oidc_groups_unavailable"
            error = OIDCIdentityError(reason, user.username if user else None)
            if user:
                # The refusal alone would leave earlier sessions and tokens with the old role.
                account = dict(user._mapping)
                self.synchronize(db, account)
                error.demoted = account if "_old_role" in account else None
            raise error

    def synchronize(self, db, user):
        if (not self.mapping.rules or not self.mapping.update_roles or not self.known
                or user["role"] not in ("viewer", "operator") or user["mfa_enabled"]
                or (user["password_hash"] or "").strip() or education_managed(db, user["id"])):
            return
        local = next((r for r in self.matches if r.group_id in (None, user["group_id"])), None)
        if self.matches and not local:
            user["_other_organization"] = True
            return
        role = local.role if local else "viewer"
        if role != user["role"]:
            from modules.organizations.user_access import apply_user_updates
            apply_user_updates(db, user["id"], {"role": role}, {"id": None, "_auth_kind": "oidc"}, user)
            user["_old_role"] = user["role"]
            user["role"] = role


def education_managed(db, user_id):
    # Roster sign-in identities and grant-only links are separate. Retained D2
    # membership and class grants also survive changes to a roster connection.
    return db.execute(text(
        "SELECT 1 FROM education_roster_identities WHERE user_id=:id "
        "UNION ALL SELECT 1 FROM education_roster_grant_links WHERE user_id=:id "
        "UNION ALL SELECT 1 FROM education_memberships WHERE user_id=:id "
        "UNION ALL SELECT 1 FROM education_cost_center_grants WHERE user_id=:id LIMIT 1"
    ), {"id": user_id}).first() is not None
