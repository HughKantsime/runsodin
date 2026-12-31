"""Short final dispatch admission transaction, with no device/network calls.

A committed admission is required before adapter entry. Commit uncertainty
never authorizes transport. Unresolved claims have no automatic expiration.
"""
from dataclasses import dataclass
import hmac
import re
from sqlalchemy import text,update,select
from sqlalchemy.sql import func
from modules.printers.dispatch_start_gates import starts_later
from core.dispatch_claim_schema import PrinterDispatchClaim
from core.dispatch_identity import build_identity,ownership_refusal


@dataclass(frozen=True)
class Admission:
    admitted: bool
    reason: str


class _Refused(RuntimeError):
    pass


# Closed set of (table, no-op lock column) pairs locked by admission and by the
# shared callers in core.dispatch_observations, attempt_start_plan and
# attempt_start_observation.
_ADMISSION_LOCK_TARGETS=frozenset({('jobs','status'),('printers','is_active'),('models','name'),('print_files','stored_path'),
                                   ('print_jobs','status'),('printer_dispatch_claims','token')})


def _lock(conn,table,identifier,column):
    if (table,column) not in _ADMISSION_LOCK_TARGETS:
        raise ValueError('Unsupported admission lock target')
    statement=(f'SELECT 1 FROM {table} WHERE id=:id FOR UPDATE NOWAIT'
               if conn.dialect.name=='postgresql' else
               f'UPDATE {table} SET {column}={column} WHERE id=:id RETURNING 1')
    if conn.execute(text(statement),{'id':identifier}).first() is None:  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- table/column checked against the _ADMISSION_LOCK_TARGETS allowlist; values are bound
        raise _Refused('Dispatch resource is no longer available')


def admit(engine, **inputs):
    """Confirm current authority and durably enter the adapter exactly once."""
    frozen = deploy_window_refusal(inputs.get('job')) or not_before_refusal(inputs.get('job'))
    if frozen:
        return frozen
    return _check_attempt(engine, already_admitted=False, **inputs)


def deploy_window_refusal(job):
    """Shared pre-claim and final admission gate, using normal refusal reporting."""
    from core import deploy_freeze
    if deploy_freeze.active() is None:
        return None
    if isinstance(job, dict) and job.get('id') is not None:
        from modules.printers.dispatch import _notify_start_outcome
        from modules.printers.dispatch_ams_gate import GateRefusal
        _notify_start_outcome(job, 'gate_refused',
            gate_refusal=GateRefusal('deploy_window', deploy_freeze.MESSAGE), message=deploy_freeze.MESSAGE)
    return Admission(False, 'deploy_window')


def not_before_refusal(job):
    from modules.jobs.services import not_before
    if job and starts_later(job):
        return _record_not_before(job, not_before.message(job['not_before']))
    return None


def _record_not_before(job, message):
    from modules.printers.dispatch import _notify_start_outcome
    from modules.printers.dispatch_ams_gate import GateRefusal
    _notify_start_outcome(job, 'gate_refused', gate_refusal=GateRefusal('not_before', message), message=message)
    return Admission(False, 'not_before: ' + message)


def recheck_admitted(engine, **inputs):
    """Recheck the same admitted attempt without advancing or renewing its claim."""
    return _check_attempt(engine, already_admitted=True, **inputs)


def _printer_change_reason(previous, current):
    """Names from a fixed allowlist only: never credentials or arbitrary keys/values."""
    parts = []
    for category, fields in (
        ('configuration', ('api_type', 'ip', 'port', 'scheme', 'serial', 'access_code',
                           'api_key', 'username', 'password', 'is_active')),
        ('capability', ('model', 'machine_type', 'bed_x_mm', 'bed_y_mm', 'nozzle_diameter',
                        'active_materials', 'filament_slots', 'slot_count')),
        ('ownership', ('org_id', 'shared')),
    ):
        changed = [name for name in fields if previous.get(name) != current.get(name)]
        if category == 'configuration':
            old_plug, new_plug = previous.get('plug_configuration') or {}, current.get('plug_configuration') or {}
            if isinstance(old_plug, dict) and isinstance(new_plug, dict):
                changed.extend(name for name in ('plug_type', 'plug_host', 'plug_entity_id', 'plug_auth_token', 'plug_auto_on')
                               if old_plug.get(name) != new_plug.get(name))
            elif old_plug != new_plug:
                changed.append('plug_configuration')
        if changed:
            parts.append(category + ' changed (' + ', '.join(changed) + ')')
    return 'Printer ' + ('; '.join(parts) if parts else 'configuration could not be verified')


def _check_attempt(engine,*,token,job,creds,key,payload_sha256,transport_filename,power_accepted,broker_connection=None,education_provider=None,education_reservation=None,already_admitted,effective_mapping=None):
    """Revalidate captured facts and persist adapter entry on the same connection.

    Payload hash describes the owned adapter snapshot. The orchestrator must
    independently verify current source bytes, power and fresh idle acquisition.
    No database locks may be held during any of those operations.
    """
    from modules.printers import dispatch
    from modules.jobs.services import power_circuits
    from core.registry import registry
    from modules.printers.dispatch_support import dispatch_unsupported_reason
    unsupported = dispatch_unsupported_reason(creds, check_rack=not already_admitted)
    if unsupported:
        return Admission(False, unsupported)
    identity=build_identity(creds,key)
    if (identity is None or not isinstance(job,dict)
            or type(job.get('id')) is not int or type(job.get('printer_id')) is not int
            or not isinstance(token,str) or not re.fullmatch('[0-9a-f]{32}',token)
            or not isinstance(payload_sha256,str) or not re.fullmatch('[0-9a-f]{64}',payload_sha256)):
        return Admission(False,'Dispatch identity or payload could not be verified')
    try:
        with engine.begin() as conn:
            if job.get('education_submission_id') is not None:
                power_circuits.lock(conn, [job['printer_id']])
                _lock(conn,'printers',job['printer_id'],'is_active')
                if (education_provider is None or education_reservation is None
                        or not education_provider.lock_dispatch_reservation(conn,reservation=education_reservation)):
                    raise _Refused('Education reservation or authority changed')
            else:
                if education_reservation is not None:
                    raise _Refused('Dispatch ownership changed')
                power_circuits.prepare_booking(conn, job['id'], [job['printer_id']])
                _lock(conn,'printers',job['printer_id'],'is_active')
                _lock(conn,'jobs',job['id'],'status')
            from core.printer_maintenance import hold_reason
            maintenance = hold_reason(conn, job['printer_id'])
            if maintenance:
                raise _Refused(maintenance)
            _lock(conn,'models',job['model_id'],'name')
            _lock(conn,'print_files',job['resolved_print_file_id'],'stored_path')
            primary=job.get('model_print_file_id')
            if primary is not None and primary!=job['resolved_print_file_id']:
                _lock(conn,'print_files',primary,'stored_path')
            # Existing slot rows are protected from edits; the printer FOR UPDATE
            # lock also blocks new FK-referencing slots on PostgreSQL.
            if conn.dialect.name=='postgresql':
                conn.execute(text('SELECT id FROM filament_slots WHERE printer_id=:id ORDER BY id FOR UPDATE NOWAIT'),{'id':job['printer_id']}).all()
            from core.controlled_parts import dispatch_refusal
            controlled = dispatch_refusal(conn, job['id'], job['printer_id'])
            if controlled:
                raise _Refused(controlled)
            current_job=dispatch._load_job(job['id'],connection=conn)
            from modules.jobs.services import not_before
            automatic_source = dispatch._automatic.get()
            if current_job:
                from types import SimpleNamespace
                from core import printer_availability, printer_reservations as calendar
                from modules.jobs.services import row_duration, real_print_times
                candidate = SimpleNamespace(**current_job)
                now = not_before.now_utc()
                rows = calendar.windows(conn, [job['printer_id']], now).get(job['printer_id'])
                schedule = (printer_availability.load(conn, [job['printer_id']], now, now).get(job['printer_id'])
                            if automatic_source else None)
                if rows or schedule:
                    plan = real_print_times.load(conn, [job['printer_id']])
                    hours = plan.hours(job['printer_id'], row_duration(candidate))
                if rows:
                    conflict = calendar.job_conflict(rows, candidate, calendar.memberships(conn, [candidate]), now, hours)
                    if conflict:
                        raise _Refused(calendar.manual_message(conn, conflict, now))
                if schedule:
                    message = printer_availability.notice(
                        schedule, now, printer_availability.expected_end(now, hours), grace=printer_availability.START_GRACE)
                    if message:
                        raise _Refused(message)
                if automatic_source and (blocked := power_circuits.start_refusal(conn, job["printer_id"])):
                    raise _Refused(dispatch.PowerWait(blocked.message))
            if current_job and starts_later(current_job):
                from sqlalchemy.orm import Session
                with Session(bind=conn) as db:
                    raise _Refused('not_before: ' + not_before.message(current_job['not_before'], db))
            current_creds=dispatch._get_printer_info(job['printer_id'],connection=conn)
            wait_for_plate = current_creds and current_creds.get("wait_for_plate_clear")
            from modules.printers.idle_start import IdleAttempt, refusal
            sending = dispatch.sending_allowed(conn) if automatic_source else None
            if isinstance(automatic_source, IdleAttempt):
                if not current_job or current_job["status"] != "scheduled":
                    raise _Refused("The job is no longer planned.")
                reason = refusal(conn, job["printer_id"], attempt=automatic_source, sending=sending,
                                 admitting=not already_admitted)
                if reason:
                    raise _Refused(reason)
            elif automatic_source and not sending:
                raise _Refused("Automatic sending is off. No print was started.")
            if automatic_source == "plate_clear" and not wait_for_plate:
                raise _Refused("Automatic dispatch after plate clearance was disabled")
            if automatic_source and wait_for_plate:
                from modules.printers.plate_clear import automatic_plate_wait
                if automatic_plate_wait(conn, job["printer_id"]):
                    raise _Refused(f"Waiting for the plate to be cleared on {current_creds['name']}.")
            from modules.printers.printer_models import identified_h3c
            # An admitted H3C can reconcile after revocation. A rack discovered
            # during upload must still stop the attempt before another device read.
            admitted_h3c = already_admitted and identified_h3c(creds) and identified_h3c(current_creds)
            unsupported = dispatch_unsupported_reason(current_creds, check_rack=not admitted_h3c)
            if unsupported:
                raise _Refused(unsupported)
            from modules.printers.support_levels import dispatch_refusal
            experimental = dispatch_refusal(conn, job['printer_id'], current_creds.get('api_type'))
            if experimental:
                raise _Refused(experimental)
            from modules.printers.slot_feed_policy import flagged_mapping_reason
            feed_refusal = flagged_mapping_reason(conn, job['printer_id'], effective_mapping if effective_mapping is not None else current_job.get('ams_mapping'))
            if feed_refusal:
                raise _Refused(feed_refusal)
            if current_job!=job:
                raise _Refused('Job, file, options or ownership changed before dispatch')
            current_identity=build_identity(current_creds,key)
            if (current_identity is None or current_identity!=identity or current_creds.get('is_active') is not True
                    or current_creds.get('slot_count') != creds.get('slot_count')):
                raise _Refused(_printer_change_reason(creds, current_creds))
            ownership_error=ownership_refusal(current_job,current_creds)
            if ownership_error:
                raise _Refused(ownership_error)
            from modules.printers.dispatch_support import is_kobra_s1
            if is_kobra_s1(current_creds):
                from modules.printers.start_next import bed_clear_bound
                if not bed_clear_bound(conn, token=token, job=current_job, admitted=already_admitted):
                    from modules.printers.dispatch_support import S1_BED_CLEAR_REQUIRED
                    raise _Refused(S1_BED_CLEAR_REQUIRED)
            if job['status'] not in ('pending','scheduled') or job.get('hold') not in (None,False,0):
                raise _Refused('Job is held or no longer ready for dispatch')
            active=conn.execute(text("SELECT 1 FROM jobs WHERE printer_id=:id AND status IN ('printing','paused') LIMIT 1"),{'id':job['printer_id']}).first()
            physical=conn.execute(text("SELECT 1 FROM print_jobs WHERE printer_id=:id AND status IN ('running','printing','paused') LIMIT 1"),{'id':job['printer_id']}).first()
            state=conn.execute(text('SELECT gcode_state FROM printers WHERE id=:id'),{'id':job['printer_id']}).scalar_one()
            from core import pending_print_ends
            if (active or physical or (automatic_source and pending_print_ends.start_pending(job['printer_id']))
                    or str(state or '').upper() in ('RUNNING','PRINTING','PAUSE','PAUSED','BUSY')):
                raise _Refused('Printer has an active physical or queued print')
            policy=education_provider or registry.get_provider('EducationPolicyProvider')
            if policy is None:
                raise _Refused('Education dispatch policy is unavailable')
            if job.get('education_submission_id') is not None:
                context=policy.authorize_dispatch(conn,job_id=job['id'],printer_id=job['printer_id'],expected_revision=job['education_lifecycle_revision'])
                if not context or not context.get('authorized'):
                    raise _Refused('Education approval or entitlement changed')
                from modules.printers.education_compatibility import evaluate_education_compatibility
                import json
                facts=json.loads(job.get('compatibility_facts_json') or '{}')
                if not evaluate_education_compatibility(facts,current_creds)['compatible']:
                    raise _Refused('Education printer compatibility changed')
            else:
                policy.assert_generic_job_mutation_allowed(conn,job['id'])
                policy.assert_generic_model_reference_allowed(conn,job['model_id'])
                from core.model_preview_access import is_education_owned_file
                for identifier in set((job['resolved_print_file_id'],primary))-{None}:
                    path=conn.execute(text('SELECT stored_path FROM print_files WHERE id=:id'),{'id':identifier}).scalar_one()
                    if is_education_owned_file(conn,identifier,path):
                        raise _Refused('Education file requires its approval workflow')
            if current_creds.get('plug_configuration',{}).get('plug_type')=='mqtt' and current_creds['plug_configuration'].get('plug_auto_on'):
                # Settings writers update these same rows. Missing/new keys are
                # represented in the resulting snapshot and fail equality.
                if conn.dialect.name=='postgresql':
                    conn.execute(text("SELECT key FROM system_config WHERE key LIKE 'mqtt_republish_%' ORDER BY key FOR UPDATE NOWAIT")).all()
                from modules.notifications.mqtt_republish import get_power_connection_snapshot
                if broker_connection is None or get_power_connection_snapshot(connection=conn)!=broker_connection:
                    raise _Refused('Broker configuration changed before dispatch')
            table=PrinterDispatchClaim.__table__
            predicates = (table.c.token==token,
                table.c.state==('adapter_entered' if already_admitted else 'preparing'),
                table.c.printer_id==job['printer_id'],table.c.job_id==job['id'],table.c.physical_key==identity.target_key,
                table.c.configuration_key==identity.configuration_key,table.c.payload_sha256==payload_sha256,
                table.c.owner_org_id==creds.get('org_id'))
            if already_admitted:
                statement = select(table).where(*predicates)
                if conn.dialect.name == 'postgresql':
                    statement = statement.with_for_update(nowait=True)
                if conn.execute(statement).mappings().one_or_none() is None:
                    raise _Refused('Admitted dispatch claim changed; reconciliation is required')
                from core.dispatch_receipt_schema import DispatchAttemptReceipt
                from core.dispatch_receipts import filename_fingerprint, power_fingerprint
                receipt_table = DispatchAttemptReceipt.__table__
                receipt_statement = select(receipt_table).where(receipt_table.c.claim_token==token)
                if conn.dialect.name == 'postgresql':
                    receipt_statement = receipt_statement.with_for_update(nowait=True)
                receipt = conn.execute(receipt_statement).mappings().one_or_none()
                if (receipt is None or power_accepted is not True
                        or receipt['printer_id'] != job['printer_id'] or receipt['job_id'] != job['id']
                        or receipt['configuration_key'] != identity.configuration_key
                        or receipt['observed_print_job_id'] is not None
                        or not hmac.compare_digest(receipt['observed_filename_key'], filename_fingerprint(key,token,transport_filename))
                        or not hmac.compare_digest(receipt['prepared_power_key'], power_fingerprint(key,token,current_creds['plug_configuration'],broker_connection))):
                    raise _Refused('Original admitted receipt changed or printing was already observed')
            else:
                result=conn.execute(update(table).where(*predicates).values(state='adapter_entered',updated_at=func.now()))
                if result.rowcount!=1:
                    raise _Refused('Dispatch claim changed; reconciliation may be required')
            if education_reservation is not None and transport_filename!=education_reservation['remote_filename']:
                raise _Refused('Education reservation filename differs')
            from core.dispatch_receipts import store_admission_receipt
            if not already_admitted:
                from modules.printers.start_next import confirm_on_admission
                confirm_on_admission(conn, token=token, job=current_job)
                store_admission_receipt(conn,token=token,job=current_job,creds=current_creds,key=key,
                    configuration_key=current_identity.configuration_key,filename=transport_filename,
                    broker_connection=broker_connection,power_accepted=power_accepted)
        return Admission(True,'Admitted dispatch authority rechecked' if already_admitted else 'Dispatch admitted')
    except _Refused as exc:
        if isinstance(exc.args[0], dispatch.PowerWait):
            return Admission(False, exc.args[0])
        if str(exc).startswith('not_before: '):
            return _record_not_before(job, str(exc).removeprefix('not_before: '))
        if str(exc).startswith('controlled_part_'):
            from sqlalchemy.orm import Session
            from core.audit import audit_download
            with Session(engine) as db:
                audit_download(db, 'controlled_part.refused', 'job', job['id'], {'reason': str(exc)})
        return Admission(False,str(exc))
    except Exception:
        return Admission(False,'Admitted dispatch authority could not be confirmed' if already_admitted else 'Final dispatch admission could not be confirmed; no command was sent')
