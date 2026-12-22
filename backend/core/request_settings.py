"""Settings shared by the readers of a single response."""
import json

from sqlalchemy import Text, cast, select

from core.models import SystemConfig


def read_settings(db, keys) -> dict[str, str]:
    """Return raw stored text by key, leaving decoding to each setting's owner."""
    query = select(SystemConfig.key, cast(SystemConfig.value, Text)).where(SystemConfig.key.in_(keys))
    return dict(db.execute(query).all())


def stored_json(raw):
    """Decode the column once, leaving legacy JSON strings for the reader."""
    return json.loads(raw) if isinstance(raw, str) else raw
