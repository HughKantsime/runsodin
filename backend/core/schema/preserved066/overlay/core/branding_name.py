"""Resolve the effective branding application name for outbound emails."""
from sqlalchemy import text

DEFAULT_APP_NAME = "O.D.I.N."


def _clean_app_name(value) -> str:
    if not isinstance(value, str):
        return DEFAULT_APP_NAME
    cleaned = " ".join(value.replace("\r", " ").replace("\n", " ").split()).strip()
    return cleaned or DEFAULT_APP_NAME


def _read_stored_app_name(db_or_conn) -> str:
    if db_or_conn is None:
        return DEFAULT_APP_NAME
    try:
        if hasattr(db_or_conn, "bind") or hasattr(db_or_conn, "dialect"):
            row = db_or_conn.execute(text("SELECT app_name FROM branding WHERE id = 1")).fetchone()
        else:
            cur = db_or_conn.cursor()
            cur.execute("SELECT app_name FROM branding WHERE id = 1")
            row = cur.fetchone()
    except Exception:
        return DEFAULT_APP_NAME
    return _clean_app_name(row[0] if row else None)


def email_brand_name(db_or_conn=None, app_name: str | None = None) -> str:
    """Return the configured branding app name for emails, or 'O.D.I.N.' when unset/unlicensed."""
    if app_name is not None:
        return _clean_app_name(app_name)
    try:
        from license_manager import get_license
        if not get_license().has_feature("branding"):
            return DEFAULT_APP_NAME
    except Exception:
        return DEFAULT_APP_NAME
    return _read_stored_app_name(db_or_conn)
