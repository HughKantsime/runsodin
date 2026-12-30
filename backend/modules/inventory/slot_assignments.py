"""Transactional spool moves shared by API writers (caller owns commit)."""
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import InvalidRequestError, OperationalError
from core.interfaces.filament_ownership import ensure_local_filament_management
from core.rbac import check_org_write, require_org_write
from modules.inventory.models import Spool
from modules.printers.models import FilamentSlot, Printer

_CONSUMPTION_LOCK_TIMEOUT_MS = 2000


def _read_lock_timeout_ms(connection):
    setting = connection.execute(
        text("SELECT setting FROM pg_settings WHERE name='lock_timeout'")
    ).scalar_one()
    milliseconds = int(setting)
    if milliseconds < 0:
        raise ValueError(f'Invalid PostgreSQL lock_timeout: {setting!r}')
    return milliseconds


def _set_local_lock_timeout(connection, milliseconds):
    value = '0' if milliseconds == 0 else f'{milliseconds}ms'
    connection.execute(
        text("SELECT set_config('lock_timeout', :timeout, true)"),
        {'timeout': value},
    )


def authorize_ams_spool(db, spool, current_user, involved_printers):
    """Check a manual sync association before including its source printer in the flush."""
    if not spool:
        return
    if not check_org_write(current_user, spool.org_id, operate=True):
        raise HTTPException(status_code=409, detail="Spool association unavailable for this organization")
    if spool.location_printer_id is not None:
        previous = db.query(Printer).filter(Printer.id == spool.location_printer_id).first()
        if previous is None or not check_org_write(current_user, previous.org_id, operate=True):
            raise HTTPException(status_code=409, detail="Spool association unavailable for this organization")
        involved_printers[previous.id] = previous.api_type


def ams_slot_spool(db, slot, spool_id, current_user):
    """Validate an optional spool assignment before sending the tray command."""
    if spool_id is None:
        return None
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool or not check_org_write(current_user, spool.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Spool not found")
    if not slot:
        raise HTTPException(status_code=404, detail="Filament slot not found")
    return spool


def refresh_slot_after_flush(db, slot, attributes=None):
    """Refresh even values the operator is setting back to their original state."""
    try:
        db.refresh(slot, attributes)
    except InvalidRequestError:
        raise HTTPException(404, 'Filament slot not found') from None


def _involved_graph(db, slot_id=None, spool_id=None, printer_id=None):
    """Snapshot only associations that can be changed by this move."""
    slots = db.query(FilamentSlot.id, FilamentSlot.printer_id, FilamentSlot.slot_number, FilamentSlot.assigned_spool_id).all()
    spools = db.query(Spool.id, Spool.location_printer_id, Spool.location_slot).all()
    target_slots = [s for s in slots if s.id == slot_id or
                    (printer_id is not None and s.printer_id == printer_id)]
    involved_slots = [s for s in slots if s.id == slot_id or
                      (printer_id is not None and s.printer_id == printer_id) or
                      (spool_id is not None and s.assigned_spool_id == spool_id)]
    spool_ids = {spool_id} - {None}
    if target_slots:
        locations = {(s.printer_id, s.slot_number) for s in target_slots}
        spool_ids.update(s.id for s in spools if
                         (s.location_printer_id, s.location_slot) in locations)
        spool_ids.update(s.assigned_spool_id for s in target_slots
                         if s.assigned_spool_id is not None)
    involved_spools = [s for s in spools if s.id in spool_ids]
    printers = {printer_id} - {None}
    printers.update(s.printer_id for s in involved_slots)
    printers.update(s.location_printer_id for s in involved_spools
                    if s.location_printer_id is not None)
    return (tuple(sorted(printers)),
            tuple(sorted((s.id, s.assigned_spool_id, s.printer_id, s.slot_number)
                         for s in involved_slots)),
            tuple(sorted((s.id, s.location_printer_id, s.location_slot)
                         for s in involved_spools)))


def lock_slot_graph(db, slot_id=None, spool_id=None, *, printer_id=None, for_consumption=False, extra_spool_ids=()):
    """Printers, then slots, then spools, sorted, like the AMS monitor.

    A no-target call establishes only SQLite's writer boundary. PostgreSQL
    callers acquire the exact move graph before changing any associations.
    Recheck after locking so a concurrent graph expansion fails closed.
    """
    try:
        with db.no_autoflush:
            connection = db.connection()
            if connection.dialect.name == 'sqlite':
                if not connection.connection.driver_connection.in_transaction:
                    connection.exec_driver_sql('BEGIN IMMEDIATE')
                else:
                    connection.exec_driver_sql('UPDATE printers SET name=name WHERE 1=0')
            elif connection.dialect.name == 'postgresql':
                if slot_id is None and spool_id is None and printer_id is None:
                    return
                before = _involved_graph(db, slot_id, spool_id, printer_id)
                # Include every earlier print's other spools in the same sorted
                # lock pass, even when their ids precede the assignment target.
                spool_ids = sorted({s[0] for s in before[2]}.union(extra_spool_ids))
                targets = (
                    (Printer, before[0]),
                    (FilamentSlot, [s[0] for s in before[1]]),
                    (Spool, spool_ids),
                )
                restore_timeout_ms = None
                if for_consumption and any(ids for _, ids in targets):
                    previous_ms = _read_lock_timeout_ms(connection)
                    if previous_ms == 0 or previous_ms > _CONSUMPTION_LOCK_TIMEOUT_MS:
                        _set_local_lock_timeout(connection, _CONSUMPTION_LOCK_TIMEOUT_MS)
                        restore_timeout_ms = previous_ms
                for model, ids in targets:
                    if ids:
                        # Consumption reads the binding. KEY SHARE still excludes
                        # assignment writers' FOR UPDATE but permits odometer updates.
                        share_printer_key = for_consumption and model is Printer
                        db.query(model.id).filter(model.id.in_(ids)).order_by(
                            model.id).with_for_update(
                                nowait=not for_consumption,
                                read=share_printer_key,
                                key_share=share_printer_key,
                            ).all()
                if restore_timeout_ms is not None:
                    _set_local_lock_timeout(connection, restore_timeout_ms)
                if _involved_graph(db, slot_id, spool_id, printer_id) != before:
                    db.rollback()
                    raise HTTPException(409, 'Spool assignments changed; retry')
            else:
                raise HTTPException(500, 'Unsupported database for slot assignments')
    except OperationalError as exc:
        db.rollback()
        sqlstate = getattr(exc.orig, 'sqlstate', None) or getattr(exc.orig, 'pgcode', None)
        if sqlstate in ('55P03', '40P01') or getattr(exc.orig, 'sqlite_errorcode', None) in (5, 6, 517):
            raise HTTPException(409, 'Spool assignments are busy; retry') from None
        raise


def assign_slot(db, slot, spool_id, current_user=None, *, telemetry_departure=False):
    """Move a spool, or unassign a slot, preserving both graph directions."""
    if telemetry_departure and spool_id is not None:
        raise ValueError('Telemetry departures can only clear an assignment')
    lock_slot_graph(db, slot.id, spool_id)
    db.flush()
    with db.no_autoflush:
        # Flush above preserves metadata pending from earlier moves in an AMS
        # batch. Re-read associations after acquiring the writer boundary so
        # pre-lock ORM snapshots cannot resurrect a concurrent assignment.
        spools = db.query(Spool).populate_existing().all()
        slots = db.query(FilamentSlot).populate_existing().all()
        target = next((row for row in spools if row.id == spool_id), None)
        if spool_id is not None and target is None:
            raise HTTPException(404, 'Spool not found')
        affected = [row for row in slots if spool_id is not None and row.assigned_spool_id == spool_id]
        displaced = [row for row in spools if (row.location_printer_id, row.location_slot) == (slot.printer_id, slot.slot_number)]
        if current_user is not None:
            previous = [row for row in spools if row.id == slot.assigned_spool_id]
            for row in displaced + previous + ([target] if target else []):
                if not check_org_write(current_user, row.org_id, operate=True):
                    raise HTTPException(404, 'Spool not found')
            printer_ids = {row.printer_id for row in affected} | {slot.printer_id}
            if target and target.location_printer_id is not None:
                printer_ids.add(target.location_printer_id)
            for printer_id in printer_ids:
                printer = db.query(Printer).filter_by(id=printer_id).populate_existing().first()
                if not printer or not (check_org_write(current_user, printer.org_id, operate=True) or printer.shared):
                    raise HTTPException(404, 'Printer not found')
            # A move can also clear the source printer's assignment.
            if not telemetry_departure:
                for printer_id in printer_ids:
                    ensure_local_filament_management(printer_id)
        for row in displaced:
            row.location_printer_id = None
            row.location_slot = None
        for row in affected:
            if row.id != slot.id:
                row.assigned_spool_id = None
                row.spool_confirmed = False
                link_external_feed(db, row)
        # Release old unique links before setting the destination (ORM update order is by id).
        db.flush()
        slot.assigned_spool_id = spool_id
        if target:
            from modules.inventory.stock import break_seal
            break_seal(db, target.id)
            target.location_printer_id = slot.printer_id
            target.location_slot = slot.slot_number
            target.storage_location = None
        else:
            slot.spool_confirmed = False
        link_external_feed(db, slot)


def unload_spool_graph(db, spool, current_user=None):
    lock_slot_graph(db, spool_id=spool.id)
    db.refresh(spool, ['location_printer_id', 'location_slot', 'org_id'])
    slots = db.query(FilamentSlot).filter(FilamentSlot.assigned_spool_id == spool.id).populate_existing().all()
    if current_user is not None:
        require_org_write(current_user, spool.org_id, "spool", operate=True)
        printer_ids = ({slot.printer_id for slot in slots} | {spool.location_printer_id}) - {None}
        for printer_id in printer_ids:
            printer = db.query(Printer).filter_by(id=printer_id).populate_existing().first()
            if not printer or not (check_org_write(current_user, printer.org_id, operate=True) or printer.shared):
                raise HTTPException(404, 'Printer not found')
        for printer_id in printer_ids:
            ensure_local_filament_management(printer_id)
    for slot in slots:
        slot.assigned_spool_id = None
        slot.spool_confirmed = False
        link_external_feed(db, slot)
    spool.location_printer_id = None
    spool.location_slot = None


def slot_integrity_report(db):
    """Read only; include duplicate links and contradictions in either direction."""
    with db.no_autoflush:
        slots = db.query(FilamentSlot.id, FilamentSlot.printer_id, FilamentSlot.slot_number, FilamentSlot.assigned_spool_id).all()
        spools = {row.id: row for row in db.query(Spool.id, Spool.location_printer_id, Spool.location_slot)}
    links = {}
    contradictions = []
    by_location = {(row.printer_id, row.slot_number): row for row in slots}
    for slot in slots:
        if slot.assigned_spool_id is None:
            continue
        links.setdefault(slot.assigned_spool_id, []).append(slot.id)
        spool = spools.get(slot.assigned_spool_id)
        if spool is None or (spool.location_printer_id, spool.location_slot) != (slot.printer_id, slot.slot_number):
            contradictions.append(dict(spool_id=slot.assigned_spool_id, filament_slot_id=slot.id, direction='slot'))
    for spool in spools.values():
        if spool.location_printer_id is None and spool.location_slot is None:
            continue
        slot = by_location.get((spool.location_printer_id, spool.location_slot))
        if slot is None or slot.assigned_spool_id != spool.id:
            contradictions.append(dict(spool_id=spool.id, filament_slot_id=slot.id if slot else None, direction='location'))
    return dict(duplicates=[dict(spool_id=key, filament_slot_ids=sorted(value)) for key, value in sorted(links.items()) if len(value) > 1], contradictions=contradictions)


def external_feed_departure(number, state, reason, spool_id, h3c):
    """An empty AMS tray at an externally fed identified-H3C position keeps a spool the
    operator linked there while it was externally fed (link_external_feed's anchor).

    The link stays while the printer's own reading names the anchor's material; a changed
    or missing reading ends it. Colour is not compared: for an external feed it is what
    the operator typed at the printer. Without an anchor for this spool the reason is
    returned unchanged. The anchor stays in state only while an empty tray keeps this link.
    """
    # advance() carries the anchor; it survives only a report that keeps the link on the
    # external feed. A loaded tray or any other outcome hands the slot to the tray rules.
    anchor = state.pop('external_feed', None)
    if (not h3c or reason != 'empty' or not isinstance(anchor, dict)
            or spool_id is None or anchor.get('spool_id') != spool_id):
        return reason
    from core.base import FilamentType
    from modules.printers.services import external_filament
    # The state this report produces; the AMS sync stamps ams_unit 32 on every H3C row.
    fed = external_filament(number, FilamentType.EMPTY, {**state, 'ams_unit': 32})
    if fed is None or fed['filament_type'] != anchor.get('filament_type'):
        return 'external_feed_changed'
    state['external_feed'] = anchor
    return None


def link_external_feed(db, slot):
    """Write or clear the external-feed anchor for the slot's current link, at link time.

    A spool linked to an identified H3C position the printer reads as fed from outside
    the AMS records that reading's material; any other link, or no link, records none.
    Call after every change to slot.assigned_spool_id outside the AMS report.
    """
    import json
    from core.display_json import display_tray_state
    from modules.printers.services import external_filament, identified_h3c
    anchor = None
    if slot.assigned_spool_id is not None:
        printer = db.get(Printer, slot.printer_id)
        fed = external_filament(slot.slot_number, slot.filament_type, slot.tray_observation) \
            if printer is not None and identified_h3c(printer) else None
        if fed:
            anchor = {'spool_id': slot.assigned_spool_id, 'filament_type': fed['filament_type']}
    state = display_tray_state(slot.tray_observation)
    if state.get('external_feed') == anchor:
        return
    state.pop('external_feed', None)
    if anchor is not None:
        state['external_feed'] = anchor
    slot.tray_observation = json.dumps(state)


class TelemetryInventoryMoves:
    lock_slot_graph = staticmethod(lock_slot_graph)

    """Raw DB counterpart of assign_slot for the locked AMS graph.

    Call only after the monitor validates and locks every affected printer,
    slot and spool. Explicit empty, changed RFID (including tag loss), and
    strong tag-less changes depart through this single effects authority.
    """
    def observe_empty_slots(self, connection, printer_id, numbers):
        from sqlalchemy.orm import Session
        from sqlalchemy import text
        if not numbers:
            return
        with Session(bind=connection, join_transaction_mode='rollback_only') as db:
            owner = connection.execute(text('SELECT org_id FROM printers WHERE id=:pid'), {'pid': printer_id}).first()
            if owner is None:
                return
            self.observe_slots(db, printer_id, [(number, True, None) for number in numbers], set(),
                               {'role': 'operator', 'group_id': owner[0]})
            db.flush()
            db.commit()

    def observe_slots(self, db, printer_id, observations, incoming_ids, current_user, *, trays=None, h3c=False):
        from core.dependencies import log_audit
        from core.base import SpoolStatus
        from modules.inventory.stock import break_seal
        from core.tray_identity import decode, departure
        states = {}
        for number, empty, tag in observations:
            slot = db.query(FilamentSlot).filter_by(printer_id=printer_id, slot_number=number).first()
            if not slot:
                continue
            lock_slot_graph(db, slot.id)
            db.refresh(slot)
            spool = db.query(Spool).filter_by(id=slot.assigned_spool_id).populate_existing().first() if slot.assigned_spool_id is not None else None
            tray = trays[number] if trays is not None else {'tray_type': '' if empty else 'loaded', 'tag_uid': tag}
            previous = decode(slot.tray_observation) if trays is not None else {}
            state, reason = departure(previous, tray, spool.rfid_tag if spool else None, spool.tray_uuid if spool else None)
            reason = external_feed_departure(number, state, reason, spool.id if spool else None, h3c)
            states[number] = state
            if not reason:
                continue
            slot.spoolman_spool_id = None
            slot.color = None
            if not spool:
                continue
            # Hardware departure evidence is internal reconciliation, even when
            # a synthetic org-scoped user supplies the access checks above.
            # Retain those checks, but do not apply the request ownership gate.
            assign_slot(db, slot, None, current_user, telemetry_departure=True)
            moving = spool.id in incoming_ids
            retired = spool.remaining_weight_g is not None and spool.remaining_weight_g <= 0 and not moving
            if not moving:
                spool.storage_location = None if retired else 'Unlocated (removed from slot)'
                if retired:
                    spool.status = SpoolStatus.EMPTY
            break_seal(db, spool.id)
            log_audit(db, 'telemetry.retire' if retired else 'telemetry.relocate', 'spool', spool.id,
                      {'printer_id': printer_id, 'slot': number, 'reason': reason, 'moving': moving})
        return states

    def break_seal(self, conn, spool_id):
        from core.print_attempts import qmark_runner
        from core.spool_seals import break_spool_seal
        break_spool_seal(qmark_runner(conn), spool_id)

    def observed_departures(self, conn, printer_id, observations, incoming_ids, *, trays=None, h3c=False):
        import json
        import uuid
        from core.tray_identity import decode, departure
        states = {}
        for number, material, tag in observations:
            slot = conn.execute('SELECT id,assigned_spool_id,tray_observation FROM filament_slots WHERE printer_id=? AND slot_number=?', (printer_id, number)).fetchone()
            if not slot:
                continue
            spool = conn.execute('SELECT rfid_tag,remaining_weight_g,status,tray_uuid FROM spools WHERE id=?', (slot[1],)).fetchone() if slot[1] is not None else None
            if slot[1] is not None and not spool:
                raise ValueError('Locked spool disappeared')
            tray = trays[number] if trays is not None else {'tray_type': material, 'tag_uid': tag}
            previous = decode(slot[2]) if trays is not None else {}
            state, reason = departure(previous, tray, spool[0] if spool else None, spool[3] if spool else None)
            reason = external_feed_departure(number, state, reason, slot[1], h3c)
            states[number] = state
            if not reason:
                continue
            conn.execute('UPDATE filament_slots SET spoolman_spool_id=NULL,color=NULL WHERE id=?', (slot[0],))
            if not spool:
                continue
            # Clear both directions before the monitor writes final destinations.
            conn.execute('UPDATE filament_slots SET assigned_spool_id=NULL,spool_confirmed=? WHERE id=?', (False, slot[0]))
            conn.execute('UPDATE spools SET location_printer_id=NULL,location_slot=NULL WHERE id=? AND location_printer_id=? AND location_slot=?', (slot[1], printer_id, number))
            relocating = slot[1] in incoming_ids
            empty = spool[1] is not None and spool[1] <= 0 and not relocating
            if not relocating:
                conn.execute('UPDATE spools SET storage_location=?,status=? WHERE id=?',
                             ('Unlocated (removed from slot)' if not empty else None, 'empty' if empty else spool[2], slot[1]))
            self.break_seal(conn, slot[1])
            conn.execute('INSERT INTO inventory_repairs(event_id,spool_id,action,before_json,after_json) VALUES(?,?,?,?,?)',
                         (str(uuid.uuid4()), slot[1], 'telemetry.retire' if empty else 'telemetry.relocate',
                          json.dumps({'printer_id': printer_id, 'slot': number, 'reason': reason}),
                          json.dumps({'location': None, 'status': 'empty' if empty else spool[2], 'moving': relocating})))
        return states
