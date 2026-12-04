"""Source quantity attribution for operator job completion."""
from contextlib import contextmanager
import json
from sqlalchemy import text
from modules.models_library.models import Model


def _is_kobra_s1(db, job):
    if not job.printer_id:
        return False
    from modules.printers.models import Printer
    from modules.printers.services import is_kobra_s1
    return is_kobra_s1(db.get(Printer, job.printer_id))


def completion_slot_grams(db, job):
    """Keep legacy model fallback and mapped file source IDs unchanged."""
    slot_grams = {}  # {slot_number: grams_to_deduct}

    # Source 1: Model color_requirements (has per-slot gram amounts)
    if job.model_id:
        model = db.query(Model).filter(Model.id == job.model_id).first()
        if model and model.color_requirements:
            req = model.color_requirements if isinstance(model.color_requirements, dict) else json.loads(model.color_requirements)
            for i, slot_key in enumerate(sorted(req.keys())):
                slot_data = req[slot_key]
                if isinstance(slot_data, dict) and slot_data.get("grams"):
                    slot_grams[i + 1] = float(slot_data["grams"])

    try:
        mapping = json.loads(job.ams_mapping) if isinstance(job.ams_mapping, str) else job.ams_mapping
    except (ValueError, TypeError):
        mapping = None
    mapped_sources = {i + 1 for i, target in enumerate(mapping) if target != -1} if isinstance(mapping, list) else set()
    if len(mapped_sources) > 1:
        slot_grams = {}
    kobra_s1 = _is_kobra_s1(db, job)
    if job.ams_mapping is None and not kobra_s1:
        # Source 2: Linked print file filaments (fallback if model has no gram data)
        if not slot_grams:
            # Check if a print_file is linked to this job
            pf_row = db.execute(text(
                "SELECT filaments_json FROM print_files WHERE job_id = :jid LIMIT 1"
            ), {"jid": job.id}).first()
            if pf_row and pf_row[0]:
                try:
                    pf_filaments = json.loads(pf_row[0]) if isinstance(pf_row[0], str) else pf_row[0]
                    for i, fil in enumerate(pf_filaments):
                        grams = fil.get("used_grams") or fil.get("weight_grams")
                        if grams:
                            slot_grams[i + 1] = float(grams)
                except (json.JSONDecodeError, TypeError):
                    pass

    else:
        # Mapped completion uses the selected file's source IDs, never model
        # color positions or a total attributed to just one of several trays.
        from core.print_file_binding import job_file_id
        from core.filament_sources import indexed_materials
        file_id = job_file_id(db, job.model_id, job.print_file_id)
        pf_row = db.execute(text(
            "SELECT filaments_json,stored_path FROM print_files WHERE id = :id" if file_id else
            "SELECT filaments_json,stored_path FROM print_files WHERE job_id = :id LIMIT 1"
        ), {"id": file_id or job.id}).first()
        if pf_row and (pf_row[0] or kobra_s1):
            try:
                import math
                if kobra_s1:
                    from modules.printers.services import stored_or_file_materials
                    pf_filaments = stored_or_file_materials(pf_row[0], pf_row[1])
                else:
                    pf_filaments = json.loads(pf_row[0]) if isinstance(pf_row[0], str) else pf_row[0]
                indexed = indexed_materials(pf_filaments)
                file_grams = {}
                for source, filament in (indexed or {}).items():
                    grams = filament.get("used_grams", filament.get("weight_grams"))
                    if type(grams) in (int, float) and math.isfinite(grams) and grams >= 0:
                        file_grams[source + 1] = float(grams)
                if file_grams or (indexed and len(indexed) > 1):
                    complete = len(file_grams) == len(indexed) and (len(mapped_sources) <= 1 or set(file_grams) == mapped_sources)
                    slot_grams = file_grams if complete else {}
            except (ValueError, TypeError):
                pass

    return slot_grams


def deduct_completion_materials(db, job, *, measured_slots=None):
    """Attribute and claim this job attempt using its currently bound spools."""
    from modules.printers.models import Printer
    # ---- Auto-deduct filament from spools ----
    deductions = []
    unattributed = []
    slot_grams = ({slot: grams for slot, (_, grams) in measured_slots.items()}
                  if measured_slots else completion_slot_grams(db, job))

    # Apply deductions to spools loaded on this printer through the filament
    # ledger: at most once per print attempt (a failed->completed correction
    # stays on the same attempt; a reset reprint deducts again), and the attempt
    # is claimed only when something is actually deducted.
    from core.filament_ledger import job_accounting_decision, record_job_filament
    from core.print_attempts import sqlalchemy_runner as _attempt_runner
    accounting_run = _attempt_runner(db)
    accounting_policy = job_accounting_decision(accounting_run, job.id)
    accounting_skip = accounting_policy.skip_reason
    if slot_grams and job.printer_id and not accounting_skip:
        from core.tray_identity import decode
        printer = db.get(Printer, job.printer_id)
        from modules.jobs.material_slots import locked_printer_slots
        from modules.printers.services import is_kobra_s1
        slots = locked_printer_slots(db, job.printer_id)
        loaded_spools = [s.assigned_spool for s in slots if s.assigned_spool is not None]
        try:
            mapping = json.loads(job.ams_mapping) if isinstance(job.ams_mapping, str) else job.ams_mapping
        except (ValueError, TypeError):
            mapping = None
        from core.filament_sources import attribute_source_grams
        bound_slots = {}
        for slot in slots:
            spool = slot.assigned_spool
            if measured_slots and spool:
                # A replacement or foreign spool cannot receive a start spool's AMS delta.
                measured = measured_slots.get(slot.slot_number)
                owner = job.charged_to_org_id if job.charged_to_org_id is not None else printer.org_id
                if not measured or spool.id != measured[0] or spool.org_id not in (None, owner):
                    spool = None
            bound_slots[slot.slot_number] = (spool.id if spool else None, decode(slot.tray_observation).get('pending'))
        grams_by_spool, slot_of, unattributed = attribute_source_grams(
            slot_grams, mapping=mapping, mapped=not measured_slots and bool(printer and (printer.api_type == 'bambu' or is_kobra_s1(printer))),
            slots=bound_slots)
        if unattributed:
            # The physical archive owns deferred attribution and its one-use ledger claim.
            # Never partially claim this attempt before every used tray is known.
            grams_by_spool = {}
        outcome = record_job_filament(accounting_run, job.id, source="operator_complete",
                                      _job_accounting=accounting_policy,
                                      grams_by_spool=grams_by_spool,
                                      notes=f"job #{job.id} complete ({job.item_name})")
        for spool in loaded_spools:
            db.expire(spool)  # the ledger wrote the balances with SQL
        for entry in outcome.deductions:
            deductions.append({
                "spool_id": entry["spool_id"],
                "slot": slot_of.get(entry["spool_id"]),
                "deducted_g": round(entry["grams"], 1),
                "remaining_g": round(entry["remaining_g"], 1),
                # v1.8.5: carried through to Spoolman push-back below.
                # None for spools not linked to an external Spoolman row.
                "spoolman_spool_id": entry["spoolman_spool_id"],
                "grams": float(entry["grams"]),
                "job_id": job.id,
            })

    elif job.printer_id and not accounting_skip:
        from modules.printers.services import is_kobra_s1
        if is_kobra_s1(db.get(Printer, job.printer_id)):
            unattributed = [dict(reason='unknown_material_quantity')]

    audit_rows = [('filament.unattributed', 'job', job.id, {'consumption': unattributed})] if unattributed else []
    return slot_grams, deductions, accounting_skip, audit_rows


class _BorrowedDBAPI:
    """Let an ORM connection use the daemon cursor without owning its transaction."""
    def __init__(self, pooled):
        self.pooled = pooled

    def __getattr__(self, name):
        return getattr(self.pooled, name)

    def rollback(self):
        pass  # The daemon rolls back the entire completion on failure.

    def close(self):
        pass  # The daemon returns its own pool checkout.


@contextmanager
def completion_session(executor):
    """Borrow the monitor transaction for ORM work; the monitor owns its commit."""
    from sqlalchemy.engine import Connection
    from sqlalchemy.orm import Session

    if isinstance(executor, Connection):
        with Session(bind=executor, join_transaction_mode='rollback_only') as db:
            yield db
        return

    from core.db_utils import engine
    pooled = getattr(executor, '_connection', executor)
    with Connection(engine, connection=_BorrowedDBAPI(pooled)) as connection:
        connection.begin()
        try:
            with Session(bind=connection, join_transaction_mode='rollback_only') as db:
                yield db
        finally:
            connection.rollback()  # End the wrapper's transaction before closing it.


def pending_native_measurement(db, job, linked):
    """Only a hand-tied, still running native print can supply a later measurement."""
    from modules.jobs.manual_run import manual_start_audit
    if not job.printer_id:
        return None
    if linked is None:
        audit = manual_start_audit(db, job.id, job.printer_id, job.actual_start)
        linked = audit[0].get('linked_print_id') if audit else None
    if linked is not None:
        return db.execute(text(
            "SELECT p.id FROM print_jobs p JOIN printers r ON r.id=p.printer_id WHERE p.id=:id "
            "AND p.scheduled_job_id=:job AND p.printer_id=:printer AND p.status='running' "
            "AND r.api_type IN ('bambu','moonraker')"),
            {'id': linked, 'job': job.id, 'printer': job.printer_id}).scalar()


def deferred_manual_end(view, job_id, print_id):
    row = view.execute(text(
        "SELECT a.details FROM audit_logs a JOIN jobs j ON j.id=a.entity_id WHERE j.id=:job "
        "AND j.status='completed' AND a.action='job.completed' AND a.entity_type='job' ORDER BY a.id DESC LIMIT 1"),
        {'job': job_id}).first()
    if row:
        try:
            details = json.loads(row[0]) if isinstance(row[0], str) else row[0]
        except ValueError:
            return False
        if isinstance(details, dict) and details.get('deferred_print_id') == print_id:
            from core.filament_ledger import _current_prints
            from core.print_attempts import sqlalchemy_runner
            return print_id in _current_prints(sqlalchemy_runner(view), job_id)
    return False


def deduct_manual_print_end(executor, job_id, printer_id, print_id, adopted_job_id, *,
                            transitioned=True, observed_grams=None, measured_slots=None):
    """Return (run native deduction, audit rows) independently of whether an audit is due."""
    from core.dispatch_observation_executor import TransactionView
    from modules.jobs.manual_run import manual_start_audit
    from modules.jobs.models import Job

    view = TransactionView(executor)
    if not transitioned:
        if not deferred_manual_end(view, job_id, print_id):
            return False, []
    elif adopted_job_id != job_id:
        started = view.execute(text("SELECT actual_start FROM jobs WHERE id=:id AND printer_id=:printer"),
                               {'id': job_id, 'printer': printer_id}).scalar()
        audit = manual_start_audit(view, job_id, printer_id, started)
        if not audit or audit[0].get('linked_print_id') != print_id:
            return True, []

    if observed_grams is not None and not measured_slots:
        return True, []  # Moonraker owns its measured extrusion path.
    if measured_slots:
        from modules.archives.services import manual_measurement_without_file_owner
        snapshot = view.execute(text("SELECT spool_snapshot FROM print_jobs WHERE id=:id"), {'id': print_id}).scalar()
        if isinstance(snapshot, str):
            try:
                snapshot = json.loads(snapshot)
            except ValueError:
                return False, []
        if not manual_measurement_without_file_owner(executor, job_id, snapshot):
            return False, []  # Archive settlement owns this measurement.

    with completion_session(executor) as db:
        _, deductions, _, audit_rows = deduct_completion_materials(db, db.get(Job, job_id), measured_slots=measured_slots)
        db.flush()
    if deductions:
        return False, audit_rows
    from core.filament_ledger import prior_attempt_usage
    from core.print_attempts import sqlalchemy_runner
    unclaimed = prior_attempt_usage(sqlalchemy_runner(view), job_id, print_id) is None
    return unclaimed, audit_rows


def settle_deferred_estimate(executor, job_id, print_id):
    """Settle an already hand-completed attempt when no further measurement is expected."""
    from core.audit import log_audit
    from core.filament_ledger import flag_reconciliation, prior_attempt_usage
    from core.print_attempts import sqlalchemy_runner
    from core.dispatch_observation_executor import TransactionView
    from modules.jobs.models import Job

    if job_id is None or not deferred_manual_end(TransactionView(executor), job_id, print_id):
        return
    with completion_session(executor) as db:
        run = sqlalchemy_runner(db)
        if prior_attempt_usage(run, job_id, print_id):
            return
        _, deductions, skip, audit_rows = deduct_completion_materials(db, db.get(Job, job_id))
        if not deductions and not skip and not prior_attempt_usage(run, job_id):
            flag_reconciliation(run, job_id, print_id, source='operator_complete', reason='unattributed_estimate')
        for audit_row in audit_rows:
            log_audit(db, *audit_row)
        # The rollback_only session flushes into the caller's open transaction.
        db.commit()
