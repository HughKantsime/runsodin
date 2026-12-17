"""Read the Education-mode switch the same way on SQLite and PostgreSQL.

``system_config.value`` is a JSON column. The switch is written as the text
``true`` or ``false``: SQLite hands that text back, PostgreSQL the boolean.
"""
from sqlalchemy import text


_SWITCH = "SELECT value FROM system_config WHERE key='education_mode'"


def stored_true(value) -> bool:
    return str(value).strip('"').lower() == 'true'


def education_mode_enabled(db) -> bool:
    return stored_true(db.execute(text(_SWITCH)).scalar())


def read_raw_switch(dbapi_connection):
    """Read the stored row on a plain DB-API connection (no SQLAlchemy session).

    Used to probe a separate SQLite handle before deciding inside a writer's
    transaction; a corrupt setting raises here instead of poisoning the writer.
    """
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(_SWITCH)
        return cursor.fetchone()
    finally:
        cursor.close()
