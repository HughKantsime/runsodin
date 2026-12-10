"""The one INSERT path for a new spool: manual create, receive and the Spoolman import."""
import uuid

from sqlalchemy.exc import IntegrityError

from core.models import SystemConfig
from core.spool_seals import seal_key
from modules.inventory.models import Spool
from modules.inventory.stock import break_seal


def _insert_spool_record(db, current_user, values):
    # Preserve mapped bind semantics (notably SQLite datetime formatting) while
    # the reviewed factory owns the fresh INSERT and immutable birth evidence.
    dialect = db.get_bind().dialect
    for name, value in list(values.items()):
        processor = Spool.__table__.c[name].type.dialect_impl(dialect).bind_processor(dialect)
        if processor is not None:
            values[name] = processor(value)
    from core.economic_source_creation import _create_spool
    owner = values["org_id"]
    actor_org = current_user.get("group_id")
    global_authority = current_user.get("role") == "admin" and actor_org is None
    attestation = {}
    if type(owner) is int and owner > 0 and (
        (type(actor_org) is int and actor_org == owner) or global_authority
    ):
        attestation = {"owner_org_id": owner}
    elif owner is None and global_authority:
        attestation = {"owner_org_id": None, "global_authority": True}
    while True:
        values["qr_code"] = f"SPL-{uuid.uuid4().hex[:8].upper()}"
        try:
            created = _create_spool(db, values, **attestation)
            break
        except IntegrityError:
            # The factory rolled back its savepoint. Retry only an occupied QR code.
            if db.query(Spool.id).filter_by(qr_code=values["qr_code"]).first() is None:
                raise
    # A recycled SQLite id may still have a seal from an older deletion.
    if db.get(SystemConfig, seal_key(created.id)) is not None:
        break_seal(db, created.id)
    from modules.inventory.change_events import stage
    stage(db, "spool", created.id, owner, "created", values)
    return created
