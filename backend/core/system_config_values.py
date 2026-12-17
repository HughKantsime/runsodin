"""Text settings stored in system_config.value (a JSON column) on both dialects.

Settings written by the quiet-hours and MQTT-republish config routes are plain
text ("true", "22:00", "broker.example.test"). SQLite stores them raw, as it
always has. PostgreSQL's json column rejects raw text such as 22:00, so there
the value is bound as a JSON string. Reads accept every stored generation.
"""
import json

from sqlalchemy import JSON, bindparam, text


def config_text(value) -> str:
    """Text of a stored setting: raw SQLite text, a quoted JSON string read
    back as text, or a PostgreSQL-decoded JSON value (str or bool)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (bytes, bytearray)):
        value = value.decode()
    if isinstance(value, str) and len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        try:
            decoded = json.loads(value)
            if isinstance(decoded, str):
                return decoded
        except ValueError:
            pass
    return "" if value is None else str(value)


def config_bool(value) -> bool:
    return config_text(value).lower() in ("true", "1", "yes")


def write_config_text(db, key: str, value: str) -> None:
    """Insert or update one text setting in the caller's transaction."""
    statement_value = bindparam("v", type_=JSON) if db.get_bind().dialect.name == "postgresql" else bindparam("v")
    existing = db.execute(text("SELECT 1 FROM system_config WHERE key = :k"), {"k": key}).fetchone()
    if existing:
        db.execute(text("UPDATE system_config SET value = :v WHERE key = :k").bindparams(statement_value),
                   {"v": value, "k": key})
    else:
        db.execute(text("INSERT INTO system_config (key, value) VALUES (:k, :v)").bindparams(statement_value),
                   {"k": key, "v": value})


def read_config_mapping(db, key):
    row = db.execute(text("SELECT value FROM system_config WHERE key = :k"), {"k": key}).first()
    if row is None:
        return {}
    value = row[0]
    if isinstance(value, dict):
        data = value
    else:
        try:
            data = json.loads(config_text(value))
        except ValueError:
            return {}
    return data if isinstance(data, dict) else {}


def ams_drying_enabled(db):
    from core.models import SystemConfig
    row = db.get(SystemConfig, 'allow_ams_drying_start')
    return row is not None and row.value is True


def set_ams_drying(db, enabled, actor):
    from core.models import SystemConfig
    previous = ams_drying_enabled(db)
    db.merge(SystemConfig(key='allow_ams_drying_start', value=enabled))
    return {'from': previous, 'to': enabled, 'actor_token_id': actor.get('_token_id')}
