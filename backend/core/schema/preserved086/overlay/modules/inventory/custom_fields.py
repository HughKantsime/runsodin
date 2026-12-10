"""Custom field definitions, strict value validation, filtering, and export helpers."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import math
import re
from typing import Any, Optional
import unicodedata

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import bindparam, null, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.csv_text import csv_text
from core.dependencies import log_audit
from core.rbac import (
    _get_org_filter,
    check_org_write,
    get_org_scope,
    require_org_write,
    should_filter_org,
)
from modules.inventory.filament_record import clean_optional_text
from modules.inventory.models import CustomFieldDefinition, FilamentLibrary, Spool

ENTITIES = frozenset(("spool", "filament"))
FIELD_TYPES = (
    "text",
    "integer",
    "integer_range",
    "float",
    "float_range",
    "datetime",
    "boolean",
    "choice",
)
FIELD_TYPE_SET = frozenset(FIELD_TYPES)

MAX_DEFINITIONS_PER_SCOPE = 30
MAX_KEY_LEN = 40
MAX_LABEL_LEN = 80
MAX_CHOICE_LEN = 80
MAX_CHOICES = 50
MAX_TEXT_VALUE_LEN = 500
MAX_SORT_ORDER = 1_000_000

_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
_DATETIME_SEP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


def is_valid_key(key: Any) -> bool:
    return isinstance(key, str) and bool(_KEY_RE.fullmatch(key))


def _has_forbidden_control_char(value: str, *, allow_whitespace: bool = False) -> bool:
    for ch in value:
        if unicodedata.category(ch) == "Cc":
            if allow_whitespace and ch in ("\n", "\t"):
                continue
            return True
    return False


def _clean_required_label(value: Any, max_len: int, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be text")
    cleaned = clean_optional_text(value, max_len, field_name)
    if cleaned is None:
        raise ValueError(f"{field_name} is required")
    return cleaned


def _clean_choices(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise ValueError("Choices must be a list of labels")
    if not (1 <= len(value) <= MAX_CHOICES):
        raise ValueError(f"Choices must contain between 1 and {MAX_CHOICES} items")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        label = _clean_required_label(item, MAX_CHOICE_LEN, "Each choice")
        if label in seen:
            raise ValueError(f"Duplicate choice: {label}")
        seen.add(label)
        cleaned.append(label)
    return cleaned


def _parse_iso_datetime_with_offset(value: Any, label: str = "Date and time") -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be an ISO 8601 date-time string with a timezone offset")
    if _has_forbidden_control_char(value):
        raise ValueError(f"{label} must not contain control characters")
    raw = value.strip()
    if not raw or not _DATETIME_SEP_RE.match(raw):
        raise ValueError(f"{label} must be an ISO 8601 date-time string with a timezone offset")
    normalized = raw[:-1] + "+00:00" if raw[-1] in ("Z", "z") else raw
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        raise ValueError(f"{label} must be a valid ISO 8601 date-time string with a timezone offset")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{label} must include a timezone offset")
    try:
        return parsed.astimezone(timezone.utc)
    except OverflowError:
        raise ValueError(f"{label} is outside the supported date range") from None


def _format_utc_datetime(dt: datetime) -> str:
    utc = dt.astimezone(timezone.utc)
    text = utc.isoformat()
    if text.endswith("+00:00"):
        text = text[:-6] + "Z"
    return text


# ====================================================================
# Strict Pydantic schemas for /api/custom-fields
# ====================================================================


class CustomFieldDefinitionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity: str = Field(strict=True)
    key: str = Field(strict=True)
    label: str = Field(strict=True)
    field_type: str = Field(strict=True)
    choices: Optional[list[str]] = None
    multi_choice: bool = Field(default=False, strict=True)
    sort_order: int = Field(default=0, strict=True, ge=-MAX_SORT_ORDER, le=MAX_SORT_ORDER)

    @field_validator("entity")
    @classmethod
    def _validate_entity(cls, v: str) -> str:
        if v not in ENTITIES:
            raise ValueError("Entity must be 'spool' or 'filament'")
        return v

    @field_validator("key")
    @classmethod
    def _validate_key(cls, v: str) -> str:
        if not is_valid_key(v):
            raise ValueError(
                "Key must be 1 to 40 lowercase letters, digits, or underscores, starting with a letter"
            )
        return v

    @field_validator("label")
    @classmethod
    def _validate_label(cls, v: str) -> str:
        return _clean_required_label(v, MAX_LABEL_LEN, "Label")

    @field_validator("field_type")
    @classmethod
    def _validate_field_type(cls, v: str) -> str:
        if v not in FIELD_TYPE_SET:
            raise ValueError(f"Field type must be one of: {', '.join(FIELD_TYPES)}")
        return v

    @field_validator("choices", mode="before")
    @classmethod
    def _validate_choices_type(cls, v: Any) -> Any:
        if v is None:
            return None
        return _clean_choices(v)

    @model_validator(mode="after")
    def _validate_type_rules(self):
        if self.field_type == "choice":
            if not self.choices:
                raise ValueError("Choice fields require between 1 and 50 choices")
        else:
            if self.choices is not None:
                raise ValueError("Choices can only be set on choice fields")
            if self.multi_choice:
                raise ValueError("Multi-choice can only be enabled on choice fields")
        return self


class CustomFieldDefinitionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: Optional[str] = Field(default=None, strict=True)
    choices: Optional[list[str]] = None
    sort_order: Optional[int] = Field(default=None, strict=True, ge=-MAX_SORT_ORDER, le=MAX_SORT_ORDER)
    force: bool = Field(default=False, strict=True)
    # Explicitly recognised only to give plain 422 errors when callers attempt immutable edits.
    key: Any = None
    field_type: Any = None
    entity: Any = None
    multi_choice: Any = None

    @field_validator("label")
    @classmethod
    def _validate_label(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return _clean_required_label(v, MAX_LABEL_LEN, "Label")

    @field_validator("choices", mode="before")
    @classmethod
    def _validate_choices_type(cls, v: Any) -> Any:
        if v is None:
            return None
        return _clean_choices(v)

    @model_validator(mode="after")
    def _reject_immutable_fields(self):
        if "key" in self.model_fields_set:
            raise ValueError("Field key cannot be changed")
        if "field_type" in self.model_fields_set:
            raise ValueError("Field type cannot be changed")
        if "entity" in self.model_fields_set:
            raise ValueError("Field entity cannot be changed")
        if "multi_choice" in self.model_fields_set:
            raise ValueError("Multi-choice setting cannot be changed")
        if "label" in self.model_fields_set and self.label is None:
            raise ValueError("Label is required")
        if "sort_order" in self.model_fields_set and self.sort_order is None:
            raise ValueError("Sort order must be a whole number")
        return self


# ====================================================================
# Authority, visibility, and definition CRUD
# ====================================================================


def can_write_definition(current_user: Optional[dict], entity: str, org_id: Optional[int]) -> bool:
    if not current_user or current_user.get("role") != "admin":
        return False
    if entity == "filament":
        return True
    return check_org_write(current_user, org_id)


def _require_definition_admin(current_user: Optional[dict]) -> None:
    if not current_user or current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required to manage custom fields")


def definition_to_dict(defn: CustomFieldDefinition, current_user: Optional[dict] = None) -> dict[str, Any]:
    return {
        "id": defn.id,
        "entity": defn.entity,
        "org_id": defn.org_id,
        "key": defn.key,
        "label": defn.label,
        "field_type": defn.field_type,
        "choices": list(defn.choices) if defn.choices is not None else None,
        "multi_choice": bool(defn.multi_choice),
        "sort_order": defn.sort_order,
        "created_at": defn.created_at.isoformat() if defn.created_at else None,
        "can_edit": can_write_definition(current_user, defn.entity, defn.org_id),
    }


def list_visible_definitions(
    db: Session,
    entity: str,
    current_user: dict,
    requested_org_id: Optional[int] = None,
) -> list[CustomFieldDefinition]:
    if entity not in ENTITIES:
        raise HTTPException(status_code=400, detail="Entity must be 'spool' or 'filament'")
    query = db.query(CustomFieldDefinition).filter(CustomFieldDefinition.entity == entity)
    if entity == "filament":
        query = query.filter(CustomFieldDefinition.org_id.is_(None))
    else:
        effective_org = (
            _get_org_filter(current_user, requested_org_id)
            if requested_org_id is not None
            else get_org_scope(current_user)
        )
        if should_filter_org(current_user, effective_org):
            if effective_org is not None:
                query = query.filter(
                    (CustomFieldDefinition.org_id == effective_org)
                    | CustomFieldDefinition.org_id.is_(None)
                )
            else:
                query = query.filter(CustomFieldDefinition.org_id.is_(None))
    return query.order_by(CustomFieldDefinition.sort_order.asc(), CustomFieldDefinition.id.asc()).all()


def definitions_for_org(db: Session, entity: str, org_id: Optional[int]) -> dict[str, CustomFieldDefinition]:
    """Effective definitions visible to a record owned by ``org_id`` (shared + org, org shadows shared)."""
    query = db.query(CustomFieldDefinition).filter(CustomFieldDefinition.entity == entity)
    if entity == "filament" or org_id is None:
        rows = query.filter(CustomFieldDefinition.org_id.is_(None)).order_by(
            CustomFieldDefinition.sort_order.asc(), CustomFieldDefinition.id.asc()
        ).all()
        return {d.key: d for d in rows}
    rows = query.filter(
        (CustomFieldDefinition.org_id == org_id) | CustomFieldDefinition.org_id.is_(None)
    ).order_by(CustomFieldDefinition.sort_order.asc(), CustomFieldDefinition.id.asc()).all()
    by_key: dict[str, CustomFieldDefinition] = {}
    for d in rows:
        if d.org_id is None:
            by_key[d.key] = d
    for d in rows:
        if d.org_id is not None:
            by_key[d.key] = d
    return by_key


def _count_rows_using_choices(db: Session, defn: CustomFieldDefinition, removed: set[str]) -> int:
    if not removed:
        return 0
    count = 0
    if defn.entity == "filament":
        rows = db.query(FilamentLibrary.custom_fields).filter(
            FilamentLibrary.custom_fields.isnot(None)
        ).all()
        for (raw,) in rows:
            if _row_holds_removed_choice(raw, defn, removed):
                count += 1
        return count

    # Spool entity
    shadowing_orgs: set[int] = set()
    if defn.org_id is None:
        shadowing_orgs = {
            oid
            for (oid,) in db.query(CustomFieldDefinition.org_id).filter(
                CustomFieldDefinition.entity == "spool",
                CustomFieldDefinition.key == defn.key,
                CustomFieldDefinition.org_id.isnot(None),
            ).all()
        }
        rows = db.query(Spool.org_id, Spool.custom_fields).filter(Spool.custom_fields.isnot(None)).all()
        for spool_org_id, raw in rows:
            if spool_org_id is not None and spool_org_id in shadowing_orgs:
                continue
            if _row_holds_removed_choice(raw, defn, removed):
                count += 1
        return count

    rows = db.query(Spool.custom_fields).filter(
        Spool.org_id == defn.org_id,
        Spool.custom_fields.isnot(None),
    ).all()
    for (raw,) in rows:
        if _row_holds_removed_choice(raw, defn, removed):
            count += 1
    return count


def _row_holds_removed_choice(raw: Any, defn: CustomFieldDefinition, removed: set[str]) -> bool:
    if not isinstance(raw, dict) or defn.key not in raw:
        return False
    val = raw[defn.key]
    if defn.multi_choice:
        return isinstance(val, list) and any(isinstance(item, str) and item in removed for item in val)
    return isinstance(val, str) and val in removed


def create_definition(db: Session, body: CustomFieldDefinitionCreate, current_user: dict) -> CustomFieldDefinition:
    _require_definition_admin(current_user)
    target_org_id = None if body.entity == "filament" else current_user.get("group_id")

    scope_query = db.query(CustomFieldDefinition).filter(CustomFieldDefinition.entity == body.entity)
    if target_org_id is None:
        scope_query = scope_query.filter(CustomFieldDefinition.org_id.is_(None))
    else:
        scope_query = scope_query.filter(CustomFieldDefinition.org_id == target_org_id)

    if scope_query.filter(CustomFieldDefinition.key == body.key).first() is not None:
        raise HTTPException(status_code=409, detail=f"A custom field with key '{body.key}' already exists.")

    if scope_query.count() >= MAX_DEFINITIONS_PER_SCOPE:
        raise HTTPException(
            status_code=409,
            detail=f"At most {MAX_DEFINITIONS_PER_SCOPE} custom fields are allowed for {body.entity}s.",
        )

    defn = CustomFieldDefinition(
        entity=body.entity,
        org_id=target_org_id,
        key=body.key,
        label=body.label,
        field_type=body.field_type,
        choices=body.choices if body.field_type == "choice" else null(),
        multi_choice=bool(body.multi_choice) if body.field_type == "choice" else False,
        sort_order=body.sort_order,
    )
    db.add(defn)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"A custom field with key '{body.key}' already exists.")
    log_audit(
        db,
        "custom_field.created",
        "custom_field_definition",
        defn.id,
        {"entity": defn.entity, "key": defn.key, "org_id": defn.org_id},
    )
    db.commit()
    db.refresh(defn)
    return defn


def update_definition(
    db: Session,
    field_id: int,
    body: CustomFieldDefinitionUpdate,
    current_user: dict,
    *,
    force_query: bool = False,
) -> CustomFieldDefinition:
    _require_definition_admin(current_user)
    defn = db.query(CustomFieldDefinition).filter(CustomFieldDefinition.id == field_id).first()
    if defn is None:
        raise HTTPException(status_code=404, detail="Custom field not found")
    if defn.entity == "spool":
        require_org_write(current_user, defn.org_id, "custom field")

    if "choices" in body.model_fields_set:
        if defn.field_type != "choice":
            raise HTTPException(status_code=422, detail="Choices can only be edited on choice fields")
        if not body.choices:
            raise HTTPException(status_code=422, detail="Choice fields require between 1 and 50 choices")
        old_choices = set(defn.choices or [])
        removed = old_choices - set(body.choices)
        if removed:
            affected = _count_rows_using_choices(db, defn, removed)
            if affected > 0 and not (body.force or force_query):
                noun = "spool" if defn.entity == "spool" else "filament"
                plural = "" if affected == 1 else "s"
                verb = "uses" if affected == 1 else "use"
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": (
                            f"{affected} {noun}{plural} still {verb} removed choice(s). "
                            "Force the change to remove them anyway; existing values stay as stored "
                            "but will not be accepted on the next edit."
                        ),
                        "count": affected,
                        "removed_choices": sorted(removed),
                    },
                )
        defn.choices = body.choices

    if "label" in body.model_fields_set and body.label is not None:
        defn.label = body.label

    if "sort_order" in body.model_fields_set and body.sort_order is not None:
        defn.sort_order = body.sort_order

    log_audit(
        db,
        "custom_field.updated",
        "custom_field_definition",
        defn.id,
        {"entity": defn.entity, "key": defn.key, "org_id": defn.org_id},
    )
    db.commit()
    db.refresh(defn)
    return defn


def delete_definition(db: Session, field_id: int, current_user: dict) -> None:
    _require_definition_admin(current_user)
    defn = db.query(CustomFieldDefinition).filter(CustomFieldDefinition.id == field_id).first()
    if defn is None:
        raise HTTPException(status_code=404, detail="Custom field not found")
    if defn.entity == "spool":
        require_org_write(current_user, defn.org_id, "custom field")

    audit_details = {"entity": defn.entity, "key": defn.key, "org_id": defn.org_id}
    defn_id = defn.id
    db.delete(defn)
    log_audit(db, "custom_field.deleted", "custom_field_definition", defn_id, audit_details)
    db.commit()


def remove_org_custom_fields(db: Session, org_id: int) -> list[tuple[int, dict[str, Any]]]:
    """Keep only unshadowed shared spool values before unlinking the organisation.

    Returns ``(definition id, audit details)`` per deleted definition: the caller stages one
    ``custom_field.deleted`` audit row each and commits (audit and change in one transaction).
    """
    definitions = db.query(CustomFieldDefinition).filter_by(org_id=org_id).all()
    owned_keys = {d.key for d in definitions if d.entity == "spool"}
    keep_keys = definitions_for_org(db, "spool", None).keys() - owned_keys
    spools = db.query(Spool).filter(Spool.org_id == org_id, Spool.custom_fields.isnot(None))
    for spool in spools:
        fields = spool.custom_fields if isinstance(spool.custom_fields, dict) else {}
        kept = {k: v for k, v in fields.items() if k in keep_keys}
        if not kept or len(kept) != len(fields):
            assign_custom_fields(spool, kept)
    removed = [(d.id, {"entity": d.entity, "key": d.key, "org_id": d.org_id}) for d in definitions]
    for definition in definitions:
        db.delete(definition)
    db.flush()
    return removed


# ====================================================================
# Value validation, merge, and read projection
# ====================================================================


def _finite_float(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def validate_custom_value(value: Any, defn: CustomFieldDefinition) -> Any:
    """Validate one value against its definition. Returns None when value clears the key."""
    if value is None:
        return None

    label = defn.label or defn.key
    ft = defn.field_type

    if ft == "text":
        if not isinstance(value, str):
            raise ValueError(f"{label} must be text")
        if _has_forbidden_control_char(value, allow_whitespace=True):
            raise ValueError(f"{label} must not contain control characters")
        stripped = value.strip()
        if not stripped:
            return None
        if len(stripped) > MAX_TEXT_VALUE_LEN:
            raise ValueError(f"{label} must be at most {MAX_TEXT_VALUE_LEN} characters")
        return stripped

    if ft == "integer":
        if type(value) is not int:
            raise ValueError(f"{label} must be a whole number")
        return value

    if ft == "float":
        if not _finite_float(value):
            raise ValueError(f"{label} must be a finite number")
        return float(value)

    if ft == "integer_range":
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError(f"{label} must be a range of two whole numbers")
        low, high = value
        if type(low) is not int or type(high) is not int:
            raise ValueError(f"{label} must be a range of two whole numbers")
        if low > high:
            raise ValueError(f"{label} minimum cannot exceed maximum")
        return [low, high]

    if ft == "float_range":
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError(f"{label} must be a range of two numbers")
        low, high = value
        if not (_finite_float(low) and _finite_float(high)):
            raise ValueError(f"{label} must be a range of two finite numbers")
        if low > high:
            raise ValueError(f"{label} minimum cannot exceed maximum")
        return [float(low), float(high)]

    if ft == "datetime":
        parsed = _parse_iso_datetime_with_offset(value, label)
        return _format_utc_datetime(parsed)

    if ft == "boolean":
        if type(value) is not bool:
            raise ValueError(f"{label} must be true or false")
        return value

    if ft == "choice":
        allowed = set(defn.choices or [])
        if defn.multi_choice:
            if not isinstance(value, list):
                raise ValueError(f"{label} must be a list of choices")
            if len(value) == 0:
                return None
            seen: set[str] = set()
            result: list[str] = []
            for item in value:
                if not isinstance(item, str) or item not in allowed:
                    raise ValueError(f"{label} contains an invalid choice")
                if item in seen:
                    raise ValueError(f"{label} must not contain duplicate choices")
                seen.add(item)
                result.append(item)
            return result
        if not isinstance(value, str) or value not in allowed:
            raise ValueError(f"{label} must be one of the listed choices")
        return value

    raise ValueError(f"Unsupported custom field type: {ft}")


def validate_and_merge_custom_fields(
    existing: Optional[dict[str, Any]],
    incoming: Any,
    defs_by_key: dict[str, CustomFieldDefinition],
) -> Optional[dict[str, Any]]:
    """Validate incoming keys/values and merge into existing stored dict. Returns None when empty."""
    if not isinstance(incoming, dict):
        raise HTTPException(status_code=422, detail="custom_fields must be a JSON object")

    merged: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    for key, raw_value in incoming.items():
        if not isinstance(key, str) or key not in defs_by_key:
            raise HTTPException(status_code=422, detail=f"Unknown custom field: {key}")
        defn = defs_by_key[key]
        if raw_value is None:
            merged.pop(key, None)
            continue
        try:
            cleaned = validate_custom_value(raw_value, defn)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        if cleaned is None:
            merged.pop(key, None)
        else:
            merged[key] = cleaned
    return merged if merged else None


def assign_custom_fields(row: Any, merged: Optional[dict[str, Any]]) -> None:
    """Assign merged custom fields to an ORM row, forcing SQL NULL when empty."""
    row.custom_fields = null() if not merged else dict(merged)


def is_value_compatible_with_definition(value: Any, defn: CustomFieldDefinition) -> bool:
    """True when a stored JSON value matches the current definition's type (allowing removed choice labels)."""
    if value is None:
        return False
    ft = defn.field_type
    if ft == "text":
        return isinstance(value, str)
    if ft == "integer":
        return type(value) is int
    if ft == "float":
        return _finite_float(value)
    if ft == "integer_range":
        return isinstance(value, list) and len(value) == 2 and all(type(x) is int for x in value)
    if ft == "float_range":
        return (
            isinstance(value, list)
            and len(value) == 2
            and all(_finite_float(x) for x in value)
        )
    if ft == "datetime":
        if not isinstance(value, str):
            return False
        try:
            _parse_iso_datetime_with_offset(value)
            return True
        except ValueError:
            return False
    if ft == "boolean":
        return type(value) is bool
    if ft == "choice":
        if defn.multi_choice:
            return isinstance(value, list) and len(value) > 0 and all(isinstance(x, str) for x in value)
        return isinstance(value, str)
    return False


def project_custom_fields(
    raw: Optional[dict[str, Any]],
    defs_by_key: dict[str, CustomFieldDefinition],
) -> dict[str, Any]:
    if not isinstance(raw, dict) or not raw or not defs_by_key:
        return {}
    projected: dict[str, Any] = {}
    for key, defn in defs_by_key.items():
        if key in raw and is_value_compatible_with_definition(raw[key], defn):
            projected[key] = raw[key]
    return projected


class SpoolDefinitionsIndex:
    """Batch-loaded visible spool definitions for list/export endpoints (no N+1 queries)."""

    def __init__(self, visible_defs: list[CustomFieldDefinition]):
        self.visible_defs = visible_defs
        self.shared: dict[str, CustomFieldDefinition] = {}
        self.by_org: dict[int, dict[str, CustomFieldDefinition]] = {}
        self.by_key_any: dict[str, list[CustomFieldDefinition]] = {}
        for d in visible_defs:
            self.by_key_any.setdefault(d.key, []).append(d)
            if d.org_id is None:
                self.shared[d.key] = d
            else:
                self.by_org.setdefault(d.org_id, {})[d.key] = d

    def for_spool_org(self, spool_org_id: Optional[int]) -> dict[str, CustomFieldDefinition]:
        if spool_org_id is None:
            return self.shared
        org_defs = self.by_org.get(spool_org_id)
        if not org_defs:
            return self.shared
        return {**self.shared, **org_defs}

    def project(self, spool: Spool) -> dict[str, Any]:
        return project_custom_fields(spool.custom_fields, self.for_spool_org(spool.org_id))


def load_spool_definitions_index(
    db: Session,
    current_user: dict,
    requested_org_id: Optional[int] = None,
) -> SpoolDefinitionsIndex:
    defs = list_visible_definitions(db, "spool", current_user, requested_org_id=requested_org_id)
    return SpoolDefinitionsIndex(defs)


def load_filament_definitions_map(db: Session) -> dict[str, CustomFieldDefinition]:
    return definitions_for_org(db, "filament", None)


# ====================================================================
# Query-parameter filtering (Python-side, never builds SQL from keys)
# ====================================================================


def parse_custom_query_filters(request: Optional[Request]) -> list[tuple[str, str]]:
    """Extract custom.<key>=<value> pairs and refuse malformed keys with 400 before any DB query."""
    if request is None:
        return []
    filters: list[tuple[str, str]] = []
    for name, value in request.query_params.multi_items():
        if not name.startswith("custom."):
            continue
        key = name[len("custom."):]
        if not is_valid_key(key):
            raise HTTPException(status_code=400, detail=f"Unknown custom field: {key}")
        filters.append((key, value))
    return filters


def _compile_filter_matcher(defn: CustomFieldDefinition, raw_value: str):
    """Return a predicate(stored_value) -> bool, or raise ValueError if query value is invalid."""
    ft = defn.field_type
    label = defn.label or defn.key

    if ft == "text":
        needle = raw_value.casefold()
        return lambda stored: isinstance(stored, str) and needle in stored.casefold()

    if ft == "integer":
        try:
            target = int(raw_value.strip())
        except ValueError:
            raise ValueError(f"Filter for {label} must be a whole number")
        return lambda stored: type(stored) is int and stored == target

    if ft in ("float", "integer_range", "float_range"):
        try:
            target = int(raw_value)
        except ValueError:
            try:
                target = float(raw_value)
            except ValueError:
                raise ValueError(f"Filter for {label} must be a number") from None
            if not math.isfinite(target):
                raise ValueError(f"Filter for {label} must be a finite number")
        if ft == "float":
            return lambda stored: _finite_float(stored) and stored == target
        return lambda stored: (
            is_value_compatible_with_definition(stored, defn) and stored[0] <= target <= stored[1]
        )

    if ft == "boolean":
        low = raw_value.strip().lower()
        if low == "true":
            target_bool = True
        elif low == "false":
            target_bool = False
        else:
            raise ValueError(f"Filter for {label} must be true or false")
        return lambda stored: type(stored) is bool and stored is target_bool

    if ft == "choice":
        if defn.multi_choice:
            return lambda stored: isinstance(stored, list) and raw_value in stored
        return lambda stored: isinstance(stored, str) and stored == raw_value

    if ft == "datetime":
        if "|" in raw_value:
            parts = raw_value.split("|")
            if len(parts) != 2:
                raise ValueError(f"Filter for {label} must use start|end format")
            start_s, end_s = parts[0].strip(), parts[1].strip()
            if not start_s and not end_s:
                raise ValueError(f"Filter for {label} requires a start or end date-time")
            start_dt = _parse_iso_datetime_with_offset(start_s, label) if start_s else None
            end_dt = _parse_iso_datetime_with_offset(end_s, label) if end_s else None
            if start_dt is not None and end_dt is not None and start_dt > end_dt:
                raise ValueError(f"Filter start for {label} cannot be after end")

            def _match_range(stored: Any) -> bool:
                if not isinstance(stored, str):
                    return False
                try:
                    dt = _parse_iso_datetime_with_offset(stored, label)
                except ValueError:
                    return False
                if start_dt is not None and dt < start_dt:
                    return False
                if end_dt is not None and dt > end_dt:
                    return False
                return True

            return _match_range
        exact_dt = _parse_iso_datetime_with_offset(raw_value, label)

        def _match_exact(stored: Any) -> bool:
            if not isinstance(stored, str):
                return False
            try:
                return _parse_iso_datetime_with_offset(stored, label) == exact_dt
            except ValueError:
                return False

        return _match_exact

    raise ValueError(f"Unsupported custom field type: {ft}")


def filter_spools_by_custom_fields(
    spool_rows: list,
    raw_filters: list[tuple[str, str]],
    index: SpoolDefinitionsIndex,
) -> list:
    """Filter loaded spool tuples ``(spool, ...)`` in Python using visible definitions."""
    if not raw_filters:
        return spool_rows

    # Validate every requested key exists in the caller's visible definitions and compiles for at least one.
    compiled_by_def_id: dict[tuple[int, int], Any] = {}
    for filter_idx, (key, raw_val) in enumerate(raw_filters):
        candidates = index.by_key_any.get(key)
        if not candidates:
            raise HTTPException(status_code=400, detail=f"Unknown custom field: {key}")
        last_error: Optional[ValueError] = None
        any_valid = False
        for defn in candidates:
            try:
                compiled_by_def_id[(filter_idx, defn.id)] = _compile_filter_matcher(defn, raw_val)
                any_valid = True
            except ValueError as exc:
                last_error = exc
        if not any_valid:
            raise HTTPException(status_code=400, detail=str(last_error))

    matched = []
    for row in spool_rows:
        spool = row if isinstance(row, Spool) else row[0]
        defs = index.for_spool_org(spool.org_id)
        projected = project_custom_fields(spool.custom_fields, defs)
        ok = True
        for filter_idx, (key, _raw_val) in enumerate(raw_filters):
            defn = defs.get(key)
            if defn is None or key not in projected:
                ok = False
                break
            matcher = compiled_by_def_id.get((filter_idx, defn.id))
            if matcher is None or not matcher(projected[key]):
                ok = False
                break
        if ok:
            matched.append(row)
    return matched


def filter_filaments_by_custom_fields(
    filaments: list[FilamentLibrary],
    raw_filters: list[tuple[str, str]],
    defs_by_key: dict[str, CustomFieldDefinition],
) -> list[FilamentLibrary]:
    """Filter loaded FilamentLibrary rows in Python."""
    if not raw_filters:
        return filaments

    matchers: list[tuple[str, Any]] = []
    for key, raw_val in raw_filters:
        defn = defs_by_key.get(key)
        if defn is None:
            raise HTTPException(status_code=400, detail=f"Unknown custom field: {key}")
        try:
            matchers.append((key, _compile_filter_matcher(defn, raw_val)))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    matched = []
    for f in filaments:
        projected = project_custom_fields(f.custom_fields, defs_by_key)
        if all(key in projected and fn(projected[key]) for key, fn in matchers):
            matched.append(f)
    return matched


# ====================================================================
# CSV export formatting
# ====================================================================


def format_csv_custom_value(value: Any, defn: CustomFieldDefinition) -> str:
    if not is_value_compatible_with_definition(value, defn):
        return ""
    ft = defn.field_type
    if ft == "boolean":
        return "true" if value is True else "false"
    if ft in ("integer_range", "float_range"):
        return csv_text(f"{value[0]} - {value[1]}")
    if ft == "choice" and defn.multi_choice:
        return csv_text(", ".join(value))
    if ft in ("text", "choice"):
        return csv_text(value)
    return str(value)


def spool_csv_custom_columns(db: Session, current_user: dict, builtin_headers: list[str], requested_org_id=None) -> tuple[list[str], Any]:
    """Return headers and a row formatter in visible definition order."""
    index = load_spool_definitions_index(db, current_user, requested_org_id=requested_org_id)
    cols = index.visible_defs
    labels = Counter(d.label for d in cols)
    orgs = {d.org_id for d in cols if d.org_id is not None and labels[d.label] > 1}
    names = {}
    if orgs:
        query = text("SELECT id, name FROM groups WHERE id IN :ids").bindparams(bindparam("ids", expanding=True))
        names = dict(db.execute(query, {"ids": sorted(orgs)}).all())
    headers = [csv_text(f"{d.label} ({names[d.org_id]})" if d.org_id in names and labels[d.label] > 1 else d.label)
               for d in cols]
    counts = Counter([*builtin_headers, *headers])
    reserved = set(counts)
    for i, header in enumerate(headers):
        if counts[header] > 1:
            while header in reserved:
                header += f" [{cols[i].key}]"
            headers[i] = header
            reserved.add(header)

    def row_values(spool: Spool) -> list[str]:
        effective = index.for_spool_org(spool.org_id)
        values = spool.custom_fields if isinstance(spool.custom_fields, dict) else {}
        return [format_csv_custom_value(values.get(d.key), d) if effective.get(d.key) is d else "" for d in cols]

    return headers, row_values
