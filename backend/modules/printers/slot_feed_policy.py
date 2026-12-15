"""Slot feed exclusions shared by all dispatch protocols."""
import json
from sqlalchemy import text
from fastapi import HTTPException

POLICY_FIELDS = frozenset({'do_not_feed', 'do_not_feed_note'})


def flagged_mapping_reason(conn, printer_id, mapping):
    if isinstance(mapping, str):
        try:
            mapping = json.loads(mapping)
        except ValueError:
            return 'ams_mapping_invalid: Stored AMS mapping is invalid'
    if mapping is None:
        return None
    if type(mapping) is not list or any(type(n) is not int for n in mapping):
        return 'ams_mapping_invalid: Stored AMS mapping is invalid'
    targets = {n + 1 for n in mapping if n >= 0}
    from modules.printers.bambu_slots import stored_unreported_slots
    missing = targets.intersection(stored_unreported_slots(conn, printer_id))
    if missing:
        return f'AMS slot {min(missing)} is not reported by the printer'
    ht = {n for n in targets if 17 <= n <= 24}
    if ht:
        from core.printer_display_facts import reported_ht_slots
        missing = sorted(ht - reported_ht_slots(conn, printer_id).keys())
        if missing:
            return f'AMS slot {missing[0]} is not reported by the printer right now'
    rows = conn.execute(text('SELECT slot_number,do_not_feed_note FROM filament_slots '
                             'WHERE printer_id=:id AND do_not_feed IS TRUE ORDER BY slot_number'),
                        {'id': printer_id}).all()
    for number, note in rows:
        if number in targets:
            return f'slot_do_not_feed: Slot {number}: {note or "Do not feed"}'
    return None


def _lock_printer(db, printer_id):
    """The one lock final admission and every feed-policy writer serialize on."""
    from modules.printers.models import Printer
    if db.get_bind().dialect.name == 'postgresql':
        db.query(Printer).filter_by(id=printer_id).with_for_update().one()
    else:
        db.execute(text('UPDATE printers SET name=name WHERE id=:id'), {'id': printer_id})


def _blocked_slots(occupied, restricted):
    def describe(numbers, singular, plural):
        labels = [str(n) for n in sorted(numbers)]
        if len(labels) == 1:
            return f"Slot {labels[0]} {singular}."
        return f"Slots {', '.join(labels[:-1])} and {labels[-1]} {plural}."

    reasons = []
    actions = []
    if occupied:
        reasons.append(describe(occupied, "still holds a spool", "still hold spools"))
        actions.append("Move the spools" if len(occupied) > 1 else "Move the spool")
    if restricted:
        reasons.append(describe(restricted, "is marked do not feed", "are marked do not feed"))
        actions.append(("ask" if occupied else "Ask") + " an admin to clear the " + ("flags" if len(restricted) > 1 else "flag"))
    if reasons:
        raise HTTPException(409, " ".join(reasons + [" and ".join(actions) + " before reducing the slot count."]))


def slots_removable_by_count(db, printer_id, new_count, first_kept, *, new_api_type=None):
    """Recheck assignments and restrictions once the printer lock is held."""
    from modules.printers.models import FilamentSlot
    _lock_printer(db, printer_id)
    api_type = db.scalar(text('SELECT api_type FROM printers WHERE id=:id'), {'id': printer_id})
    locked = db.query(FilamentSlot).filter(FilamentSlot.printer_id == printer_id).populate_existing()
    if db.get_bind().dialect.name == 'postgresql':
        locked = locked.with_for_update()
    removed = [s for s in locked.all() if new_count < s.slot_number < first_kept]
    restricted = sorted(s.slot_number for s in removed if s.do_not_feed)
    if 'bambu' in (api_type, new_api_type):
        occupied = {s.slot_number for s in removed if s.assigned_spool_id is not None or s.spoolman_spool_id is not None}
        occupied.update(db.execute(text("SELECT location_slot FROM spools WHERE location_printer_id=:id "
                                        "AND location_slot>:count AND location_slot<:limit"),
                                   {'id': printer_id, 'count': new_count, 'limit': first_kept}).scalars())
        _blocked_slots(occupied, restricted)
    elif restricted:
        raise HTTPException(409, f"Slot {restricted[0]} is marked do not feed; an admin must clear it before the slot count is reduced")
    return removed


def refuse_delete_while_flagged(db, printer_id):
    """A restriction is removed only by an audited admin clear, never by deleting the printer."""
    _lock_printer(db, printer_id)
    restricted = db.execute(text('SELECT slot_number FROM filament_slots WHERE printer_id=:id AND do_not_feed IS TRUE '
                                 'ORDER BY slot_number'), {'id': printer_id}).scalars().first()
    if restricted is not None:
        raise HTTPException(409, f"Slot {restricted} is marked do not feed; an admin must clear it before the printer is deleted")


def policy_change(db, slot, values, actor):
    """Serialize against final admission, then return the audit details of a real change.

    The caller stages the audit and commits it with the slot update.
    """
    if not POLICY_FIELDS.intersection(values):
        return None
    if actor.get('role') != 'admin':
        raise HTTPException(403, 'Only admins may change the do not feed flag or note')
    _lock_printer(db, slot.printer_id)
    if db.get_bind().dialect.name == 'postgresql':
        db.refresh(slot, with_for_update=True)
    else:
        db.refresh(slot)
    before = dict(do_not_feed=bool(slot.do_not_feed), note=slot.do_not_feed_note)
    after = dict(do_not_feed=values.get('do_not_feed', before['do_not_feed']),
                 note=values.get('do_not_feed_note', before['note']))
    if before == after:
        return None
    return dict(printer_id=slot.printer_id, slot_number=slot.slot_number,
                before=before, after=after, note=after['note'])
