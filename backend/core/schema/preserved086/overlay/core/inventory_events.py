"""Organization-scoped notifications for committed inventory changes."""
from contextlib import contextmanager
from contextvars import ContextVar

from core.event_bus import get_event_bus
from core.interfaces.event_bus import Event


def merge_change(changes, key, action, fields):
    old_action, old_fields = changes.get(key, (None, set()))
    if old_action == "created" and action == "deleted":
        del changes[key]
    else:
        action = old_action if old_action == "created" and action == "updated" else action
        changes[key] = (action, old_fields.union(fields))


def publish_changes(changes):
    bus = get_event_bus()
    for (entity, identity, org), (action, fields) in changes.items():
        bus.publish(Event(f"inventory.{entity}_{action}", "inventory",
                          {"id": identity, "org_id": org, "changed": sorted(fields)}))


# The monitor owns a raw connection. Buffer changes across its caller-owned commit.

_raw_changes = ContextVar("raw_inventory_changes", default=None)


def raw_change(entity, identity, org, action, fields):
    changes = _raw_changes.get()
    if changes is not None:
        merge_change(changes, (entity, identity, org), action, fields)


@contextmanager
def monitor_inventory_commit():
    changes = {}
    token = _raw_changes.set(changes)
    try:
        yield
    finally:
        _raw_changes.reset(token)
    if changes:
        from core.ws_hub import subscribe_inventory
        subscribe_inventory(get_event_bus())
        publish_changes(changes)
