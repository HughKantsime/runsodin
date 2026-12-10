"""Collect field names on the owning transaction. Discarded savepoints die with their changes."""
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from core.inventory_events import merge_change, publish_changes
from modules.inventory.models import FilamentLibrary, Spool, SpoolTag


def changes_for(transaction):
    if not hasattr(transaction, "_inventory_changes"):
        transaction._inventory_changes = {}
    return transaction._inventory_changes


def stage(db, entity, identity, org, action, fields):
    transaction = db.get_nested_transaction() or db.get_transaction()
    merge_change(changes_for(transaction), (entity, identity, org), action, fields)


@event.listens_for(Session, "after_flush")
def collect(db, context):
    for records, action in ((db.new, "created"), (db.dirty, "updated"), (db.deleted, "deleted")):
        for record in records:
            if isinstance(record, SpoolTag):
                stage(db, "spool", record.spool_id, record.org_id, "updated", ["tags"])
            elif isinstance(record, (Spool, FilamentLibrary)):
                state = inspect(record)
                fields = [attr.key for attr in state.mapper.column_attrs if state.attrs[attr.key].history.has_changes()]
                if fields or action != "updated":
                    entity = "spool" if isinstance(record, Spool) else "filament"
                    stage(db, entity, record.id, getattr(record, "org_id", None), action, fields)


@event.listens_for(Session, "after_commit")
def committed(db):
    transaction = db.get_nested_transaction() or db.get_transaction()
    changes = getattr(transaction, "_inventory_changes", {})
    if changes and transaction.nested:
        parent = changes_for(transaction.parent)
        for key, (action, fields) in changes.items():
            merge_change(parent, key, action, fields)
    elif changes:
        transaction._committed_inventory_changes = changes


@event.listens_for(Session, "after_transaction_end")
def publish_after_release(db, transaction):
    # ws_hub opens a fresh connection. Release the writer connection first.
    changes = getattr(transaction, "_committed_inventory_changes", None)
    if changes:
        publish_changes(changes)
