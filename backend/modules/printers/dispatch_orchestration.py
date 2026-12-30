"""Durable dispatch ownership, bounded preparation and exact staged transport."""
import hmac
import os
import time
import zipfile
from core import auto_start_gap, deploy_freeze, dispatch_claims, pending_print_ends
from core.printer_presence import is_online
from modules.printers.plug_wake import WAKING, Waking, record_failure
from core.dispatch_identity import build_identity,ownership_refusal
from core.dispatch_target_lock import acquire_target_lock
from core.dispatch_target_guard import target_blocker
from modules.printers.dispatch_payload_snapshot import stage_payload,hash_regular_payload,PayloadUnavailable
from modules.printers.dispatch_admission import admit, deploy_window_refusal, not_before_refusal

ADMISSION_SECONDS=30.0


class CapabilityRefused(RuntimeError):
    pass


class TargetOwnershipLost(RuntimeError):
    pass



def _readiness_confirmed(creds, deadline, reasons):
    """bounded_status_is_idle, with its refusal code copied into ``reasons``."""
    from modules.printers import dispatch_acquisition
    with dispatch_acquisition.capture_refusal_reason() as captured:
        ok = dispatch_acquisition.bounded_status_is_idle(creds, deadline)
    reasons.extend(captured[:1])
    return ok

def _require_target(handle):
    if not handle.held():
        raise TargetOwnershipLost('Configured target ownership could not be confirmed')


def dispatch_prepared(job,creds,source_path,remote_filename,payload_sha256,education_decision):
    from core.auth import SECRET_KEY
    from core.db import engine
    from modules.printers import dispatch
    from modules.printers.maintenance_gate import refusal, report
    reason = refusal(engine, job['printer_id'])
    if reason:
        report(job, reason)
        return False, reason
    from core import license_lock
    licensed = license_lock.printer_refusal(engine, job['printer_id'])
    if licensed is not None:
        # Same record as a maintenance refusal: timeline event and the job owner's alert.
        from modules.printers.dispatch_ams_gate import GateRefusal
        message = license_lock.refusal_message(licensed)
        dispatch._notify_start_outcome(job, 'gate_refused', gate_refusal=GateRefusal(
            licensed.detail.get('code', 'license_policy_unavailable'), message), message=message)
        return False, message
    key=SECRET_KEY.encode() if isinstance(SECRET_KEY,str) else None
    identity=build_identity(creds,key)
    if identity is None:
        return False,'Dispatch configuration identity could not be verified; no command was sent'
    acquired=acquire_target_lock(engine,identity.target_key)
    if acquired.message:
        return False, acquired.message
    if acquired.status=='unsupported':
        return False,'Dispatch locking is unsupported by this database or storage configuration; this attempt sent no command'
    if acquired.status!='acquired':
        return False,'A dispatch claim or target ownership conflict/uncertainty blocks dispatch; reconcile before retrying'
    handle=acquired.handle
    result=(False,'Dispatch target ownership requires reconciliation before retrying')
    try:
        _require_target(handle)
        current_job=dispatch._load_job(job['id'])
        current_creds=dispatch._get_printer_info(job['printer_id'])
        current_identity=build_identity(current_creds,key)
        if (current_job is None or current_creds is None or current_identity!=identity
                or current_job['printer_id']!=job['printer_id'] or current_job.get('hold')
                or current_job.get('status') not in ('pending','scheduled')
                or current_creds.get('is_active') is not True
                or ownership_refusal(current_job,current_creds)
                or current_job.get('stored_path')!=source_path):
            result=(False,'Dispatch authority or configuration changed; no command was sent')
        elif dispatch_claims.retire_terminal_locked(engine,printer_id=job['printer_id'],physical_key=identity.target_key,
                configuration_key=identity.configuration_key,owner_org_id=current_creds.get('org_id'),
                target_handle=handle,key=key) not in ('clear','retired'):
            result=(False,'An unresolved dispatch claim or database uncertainty blocks dispatch; check diagnostics and reconcile before retrying')
        elif blocker := target_blocker(engine,job['printer_id'],identity.target_key):
            result=(False,blocker)
        else:
            _require_target(handle)
            current_education_decision=dispatch._authorize_education_hardware_action(current_job,current_creds)
            from modules.jobs.services import head_refusal
            with engine.connect() as queue_connection:
                queue_refusal = head_refusal(queue_connection, current_job)
            if queue_refusal:
                result = (False, queue_refusal)
            elif current_education_decision is not None and not current_education_decision[0]:
                result=current_education_decision
            else:
                _require_target(handle)
                result=_dispatch_claimed(current_job,current_creds,source_path,remote_filename,
                    payload_sha256,current_education_decision,handle)
    except Exception:
        result=(False,'Dispatch target ownership requires reconciliation before retrying')
    finally:
        if not handle.close().released:
            result=(False,'Dispatch target cleanup could not be confirmed; reconcile before retrying')
    if result[0] is True:
        # A tiny print may end before adapter return. Only reconcile after our
        # target handle closes; the monitor could not acquire it earlier.
        dispatch_claims.retire_observed_terminal(engine,printer_id=job['printer_id'])
    return result


def _dispatch_claimed(job,creds,source_path,remote_filename,payload_sha256,education_decision,target_handle):
    if deploy_window_refusal(job):
        return False, 'deploy_window: ' + deploy_freeze.MESSAGE
    from modules.printers import dispatch, smart_plug
    source = dispatch._automatic.get()
    if source and pending_print_ends.start_pending(job['printer_id']):
        return False, 'The printer is already printing.'
    plug = creds.get("plug_configuration") or {}
    auto_on = bool(plug.get("plug_type") and plug.get("plug_auto_on"))
    asleep = auto_on and not is_online(creds.get("gcode_state"), creds.get("last_seen"), auto_start_gap.now_utc())
    delayed = not_before_refusal(job)
    if delayed:
        return False, delayed.reason
    from modules.printers.dispatch_support import S1_BED_CLEAR_REQUIRED, is_kobra_s1
    if is_kobra_s1(creds):
        from modules.printers.dispatch_support import dispatch_unsupported_reason
        if dispatch_unsupported_reason(creds):
            return False, dispatch_unsupported_reason(creds)
        # Before any claim, smart plug or device contact. Admission still rechecks the binding.
        from modules.printers.start_next import start_requested
        if not start_requested(job):
            return False, S1_BED_CLEAR_REQUIRED
    from core.auth import SECRET_KEY
    from core.db import engine
    key=SECRET_KEY.encode() if isinstance(SECRET_KEY,str) else None
    identity=build_identity(creds,key)
    if identity is None:
        return False,'Dispatch configuration identity could not be verified; no command was sent'
    capability_cache = {}
    if creds['api_type'] == 'bambu':
        from core.print_payload_snapshot import _copy_hash, open_regular_payload, _signature
        from modules.printers.dispatch_capability_gate import inspect_payload as _inspect_capability, static_refusal
        initial_plate = (job.get('plate_index') or 0) + 1
        target_model = creds.get('machine_type') or creds.get('model')
        try:
            with open_regular_payload(source_path) as (stream, info):
                digest = _copy_hash(stream, info)
                stream.seek(0)
                initial_facts = _inspect_capability(stream, initial_plate, target_model)
                if _signature(os.fstat(stream.fileno())) != _signature(info):
                    raise ValueError('Print payload changed during capability inspection')
            capability_cache[(digest, initial_plate, target_model)] = initial_facts
            refusal = static_refusal(source_path, initial_plate, creds, facts=initial_facts)
        except (PayloadUnavailable, ValueError, OSError, zipfile.BadZipFile) as exc:
            from modules.printers.dispatch_options import _requires_ams_mapping, _missing_mapping
            if _requires_ams_mapping(creds) and job.get('ams_mapping') is None:
                return False, _missing_mapping(job)
            return False, f'Payload capability inspection failed: {exc}; no command was sent'
        if refusal:
            dispatch._notify_start_outcome(job, 'gate_refused', gate_refusal=refusal, message=refusal.detail)
            return False, f'{refusal.code}: {refusal.detail}'
    from modules.jobs.services import power_circuits
    from modules.printers.dispatch_background import attempt_token
    from modules.printers.idle_start import IdleAttempt
    idle_start = isinstance(source, IdleAttempt)
    if source:
        with engine.connect() as conn:
            if blocked := power_circuits.start_refusal(conn, job['printer_id']):
                return False, dispatch.PowerWait(blocked.message)
        # If another printer fills the circuit before the locked check, the
        # committed start still costs one stagger gap.
        from core.auto_start_gap import record_start
        if not record_start(engine, automatic=True, printer_id=job["printer_id"], job_id=job["id"],
                            after_plate_clear=idle_start or source == "plate_clear",
                            idle_start=idle_start):
            return False, dispatch.StaggeredStart("Waiting for a staggered start")

    def before_claim(conn):
        # Preparing is itself live load. Check and publish it in one transaction,
        # before staging or network I/O, then check again at adapter entry.
        power_circuits.lock(conn, [job['printer_id']])
        if source and (blocked := power_circuits.start_refusal(conn, job['printer_id'])):
            return dispatch.PowerWait(blocked.message)

    claim=dispatch_claims.acquire(engine,job['printer_id'],job['id'],identity.target_key,
        identity.configuration_key,payload_sha256,creds.get('org_id'), token=attempt_token(), recovery_creds=creds,
        before_claim=before_claim)
    if claim.status!='acquired':
        return False,claim.reason or 'An unresolved dispatch claim or database uncertainty blocks dispatch; check diagnostics and reconcile before retrying'
    power_failed = False
    provider=reservation=None
    adapter_called=False
    ownership_lost=False
    result=(False,'Dispatch preparation could not be confirmed; no print command was sent')
    cleanup=[]
    try:
        from modules.printers.dispatch_background import claimed
        claimed(engine, claim.token, job)
        from modules.printers.controlled_camera import prepare_camera
        camera_refusal = prepare_camera(engine, job['id'], job['printer_id'])
        if camera_refusal:
            raise CapabilityRefused(camera_refusal)
        with stage_payload(source_path,payload_sha256) as staged:
            from core.print_payload_snapshot import _signature as _payload_sig
            staged_sig = _payload_sig(os.stat(staged.path, follow_symlinks=False))
            def _staged_capability_facts(plate_number):
                from modules.printers.dispatch_capability_gate import inspect_payload as _inspect_capability
                model = creds.get('machine_type') or creds.get('model')
                key = (staged.sha256, plate_number, model)
                if _payload_sig(os.stat(staged.path, follow_symlinks=False)) != staged_sig:
                    capability_cache.pop(key, None)
                    raise PayloadUnavailable('Staged print payload changed during preparation; no command was sent')
                cached = capability_cache.get(key)
                if cached is None:
                    cached = _inspect_capability(staged.path, plate_number, model)
                    capability_cache[key] = cached
                return cached
            options,error=dispatch._validated_print_options(job,creds,staged.path,staged.sha256,plan_live_mapping=True)
            if error:
                from core.h3c_plate import RackMessage
                if isinstance(error, RackMessage):
                    from modules.printers.dispatch_ams_gate import GateRefusal
                    dispatch._notify_start_outcome(job, 'gate_refused', gate_refusal=GateRefusal(error.code, error), message=error)
                result = (False, error)
            else:
                derived = options.get('ams_mapping') is not None and job.get('ams_mapping') is None
                if derived:
                    from modules.printers.dispatch_background import progress
                    progress('preparing', message='AMS mapping derived from verified file source', ams_mapping_derived=True)
                # Check the spool that will actually feed the print. Derived selections
                # on a verified nozzle get their final tray from the pre-upload report.
                from modules.printers.filament_check import dispatch_gate
                initial_mapping = options.get('ams_mapping')
                pending_tray = derived and options.binding_source is not None
                # Education keeps the selection checked before reserving hardware.
                filament = (None if pending_tray and education_decision is None
                            else dispatch_gate(engine, job, initial_mapping))
                if filament and filament.refusal:
                    result=(False,filament.refusal)
                    error=filament.refusal
                if education_decision is not None and not error:
                    reserved,error=dispatch._reserve_education_hardware_action(job,os.path.splitext(remote_filename)[1].lower())
                    if error:result=(False,error)
                    else:provider,reservation=reserved
                if not error:
                    # Options validation inspected this exact staged snapshot once.
                    source_facts = options.source_facts
                    from modules.printers.printer_models import identified_h3c
                    rack_options = ({'rack_selection': (source_facts['sources'], options['ams_mapping'])}
                                    if identified_h3c(creds) else {})
                    deadline=time.monotonic()+ADMISSION_SECONDS
                    _require_target(target_handle)
                    power=smart_plug.prepare_bounded_dispatch_power(job['printer_id'],deadline)
                    if power.accepted is not True:
                        power_failed = auto_on and power.required
                        result=(False,power.error or 'Power preparation was not confirmed; no print command was sent')
                    elif not target_handle.held():
                        raise TargetOwnershipLost()
                    elif not _readiness_confirmed(creds,deadline,readiness_reasons:=[]):
                        reason = readiness_reasons[0] if readiness_reasons else 'unknown'
                        if creds['api_type'] == 'elegoo_cc2':
                            from modules.printers.adapters.elegoo_cc2 import BUSY, NO_LIVE, NO_TRAY
                            raise CapabilityRefused({'cc2_busy': BUSY, 'cc2_no_tray': NO_TRAY}.get(reason, NO_LIVE))
                        if (asleep and power.required and
                                reason in ('unreachable', 'no_reply_before_deadline', 'read_error:TimeoutError',
                                           'read_error:ConnectionError', 'read_error:ConnectionRefusedError')):
                            result = (False, Waking(power.identity) if source else WAKING)
                        else:
                            if reason == 'unreachable':
                                reason = 'not_ready_or_unreachable'
                            result=(False,f'Fresh printer readiness was not confirmed ({reason}); no print command was sent')
                    elif time.monotonic()>=deadline:
                        result=(False,'Dispatch preparation deadline elapsed; no print command was sent')
                    elif not hmac.compare_digest(hash_regular_payload(source_path),staged.sha256):
                        result=(False,'Print payload changed during preparation; no print command was sent')
                    else:
                        if creds['api_type'] == 'bambu':
                            from modules.printers.dispatch_capability_gate import create_capability_gate
                            plate_num = options.get('plate_num', 1)
                            preflight = create_capability_gate(job=job, creds=creds,
                                staged_path=staged.path, plate_number=plate_num, target_handle=target_handle,
                                capability_facts=_staged_capability_facts(plate_num),
                                read_tray_bindings=options.binding_source is not None, **rack_options)
                            if not preflight.prepare():
                                result = (False, dispatch._gate_refusal_message(preflight))
                                from modules.printers.dispatch_ams_gate import GateRefusal
                                refusal = getattr(preflight, 'refusal', None) or GateRefusal('gate_rejected', result[1])
                                dispatch._notify_start_outcome(job, 'gate_refused', gate_refusal=refusal, message=refusal.detail)
                                raise CapabilityRefused(result[1])
                            if options.binding_source is not None:
                                from modules.printers.dispatch_options import resolve_live_binding
                                error = resolve_live_binding(job, options, preflight.ams_trays,
                                                             education_decision=education_decision)
                                if error:
                                    raise CapabilityRefused(error)
                            if filament is None or options.get('ams_mapping') != initial_mapping:
                                filament = dispatch_gate(engine, job, options['ams_mapping'])
                                if filament.refusal:
                                    raise CapabilityRefused(filament.refusal)
                        # Generic observations need an exact attempt identity,
                        # independent of display names and reused source names.
                        # Education keeps its authoritative reservation token.
                        transport_filename=(reservation['remote_filename'] if reservation else
                            f"odin-dispatch-{claim.token}{os.path.splitext(staged.path)[1].lower()}")
                        _require_target(target_handle)
                        admission=admit(engine,token=claim.token,job=job,creds=creds,key=key,effective_mapping=options.get('ams_mapping'),
                            payload_sha256=staged.sha256,transport_filename=transport_filename,power_accepted=power.accepted,broker_connection=power.connection,
                            education_provider=provider,education_reservation=reservation)
                        if not admission.admitted:
                            if admission.reason.startswith('printer_maintenance_hold:'):
                                from modules.printers.maintenance_gate import report
                                report(job, admission.reason)
                            result=(False, 'deploy_window: ' + deploy_freeze.MESSAGE
                                if admission.reason == 'deploy_window' else admission.reason)
                        elif time.monotonic()>=deadline:
                            result=(False,'Dispatch admission completed after the preparation deadline; reconciliation is required before retrying')
                        else:
                            _require_target(target_handle)
                            filament.announce(engine, job)  # best-effort audit + alert; never raises
                            from modules.printers.maintenance_gate import start_gate
                            before_start = start_gate(engine, job['printer_id']) if creds['api_type'] == 'bambu' else None
                            if options.get('ams_mapping') is not None:
                                from modules.printers.dispatch_ams_gate import create_ams_start_gate
                                from modules.printers.dispatch_support import is_kobra_s1
                                if is_kobra_s1(creds):
                                    from modules.printers.s1_dispatch import create_start_gate as create_ams_start_gate
                                before_start = create_ams_start_gate(engine,
                                    admission_inputs=dict(token=claim.token,job=job,creds=creds,key=key,effective_mapping=options.get('ams_mapping'),
                                        payload_sha256=staged.sha256,transport_filename=transport_filename,
                                        power_accepted=power.accepted,broker_connection=power.connection,
                                        education_provider=provider,education_reservation=reservation),
                                    staged_path=staged.path,mapping=options['ams_mapping'],target_handle=target_handle,
                                    source_facts=source_facts)
                                feed_ids = getattr(before_start, 'external_feed_ids', None) if rack_options else None
                                if feed_ids is not None:
                                    # The gate fills this from the snapshot it accepts; the sender reads it at the command.
                                    options['external_feed_ids'] = feed_ids
                            ams_gate = before_start
                            if creds['api_type'] == 'bambu':
                                from modules.printers.dispatch_capability_gate import create_capability_gate
                                plate_num = options.get('plate_num', 1)
                                before_start = create_capability_gate(job=job, creds=creds,
                                    staged_path=staged.path, plate_number=plate_num,
                                    target_handle=target_handle, previous=before_start,
                                    capability_facts=_staged_capability_facts(plate_num), **rack_options)
                            if is_kobra_s1(creds):
                                options.s1_gate = before_start
                            if idle_start:
                                from modules.printers.idle_start import start_gate as idle_gate
                                before_start = idle_gate(engine, job["printer_id"], before_start, creds, source)
                            # The outer license gate delegates preparation first,
                            # then admits before the final command checks.
                            from modules.printers.license_start_gate import create_license_gate
                            before_start = create_license_gate(engine, job=job, claim_token=claim.token,
                                                               previous=before_start)
                            adapter_called=True
                            from modules.printers.maintenance_gate import command_context
                            with command_context(engine, job):
                                result=dispatch._run_admitted_dispatch(job,creds,staged.path,
                                    transport_filename,options,provider,reservation,
                                    **({"before_start":before_start} if before_start is not None else {}))
                            # The upload itself failed, so no print command was sent. Checked
                            # before any message suffix turns the marker into a plain str.
                            no_command = (type(result[0]) is bool and not result[0]
                                          and isinstance(result[1], dispatch.NoStartMessage))
                            preflight_no_start = no_command and isinstance(result[1], dispatch.PreflightNoStartMessage)
                            # A maintenance hold set while the dispatch ran keeps the fence for EVERY
                            # refusal that is not a start check: the upload-failed marker above and a
                            # gate's own clean_no_start alike (an S1 upload failure sets the latter, and
                            # used to release the claim under a hold). If the hold cannot be read, keep
                            # the fence.
                            held = False
                            if type(result[0]) is bool and not result[0] and not preflight_no_start:
                                from modules.printers.maintenance_gate import refusal as maintenance_refusal
                                try:
                                    held = bool(maintenance_refusal(engine, job['printer_id']))
                                except Exception:
                                    held = True
                            if held:
                                no_command = False
                            if derived and (result[0] or not rack_options) and not isinstance(result[1], dispatch.PowerWait):
                                result = (result[0], result[1] + '; AMS mapping derived from verified file source')
                            if filament.warning and result[0] is True:
                                result = (result[0], result[1] + '; ' + filament.warning)
                            # A decoy cannot start a print. Loss of target ownership
                            # must stop it, but does not turn it into a real-start fence.
                            if not preflight_no_start:
                                _require_target(target_handle)
                            accepted=type(result[0]) is bool and result[0]
                            # A hold arriving after admission retains inventory-maint's
                            # conservative fence; initial holds refuse before any claim.
                            gate_code = getattr(getattr(before_start, 'refusal', None), 'code', None)
                            clean_refusal = (not accepted and not held
                                and (getattr(before_start, 'clean_no_start', False) or no_command)
                                and (gate_code != 'printer_maintenance_hold' or preflight_no_start))
                            from modules.printers.dispatch_background import audit_actor
                            actor = audit_actor()
                            warnings = getattr(ams_gate, 'color_warnings', None) if rack_options else None
                            extra_detail = {'audit_detail': {'color_warnings': warnings}} if warnings else {}
                            recorded = (dispatch_claims.release_unstarted(engine, claim.token) if clean_refusal else
                                dispatch_claims.record_outcome(engine,claim.token,'accepted' if accepted else 'uncertain',
                                    **extra_detail, **({'audit_actor': actor} if actor is not None else {})))
                            if recorded and clean_refusal:
                                from modules.printers.start_next import confirm_no_start
                                confirm_no_start()
                            if not recorded:
                                result=(False,'Printer command outcome needs database reconciliation before retrying')
                            elif not accepted and not clean_refusal:
                                from modules.printers.adapters.elegoo_cc2 import START_UNKNOWN
                                if result[1] not in (START_UNKNOWN, dispatch.H3C_REPLY_DISCONNECTED):
                                    result=(False,result[1]+'; Dispatch claim requires explicit reconciliation before retrying')
    except CapabilityRefused as exc:
        result = (False, str(exc))
    except TargetOwnershipLost:
        ownership_lost=True
        if adapter_called:dispatch_claims.record_outcome(engine,claim.token,'uncertain')
        result=(False,'Configured target ownership changed; explicit reconciliation is required before retrying')
    except PayloadUnavailable as exc:
        result=(False,str(exc))
    except Exception:
        if adapter_called:
            dispatch_claims.record_outcome(engine,claim.token,'uncertain')
            result=(False,'Printer command outcome is unknown; explicit reconciliation is required before retrying')
        else:
            result=(False,'Dispatch preparation could not be confirmed; no print command was sent')
    finally:
        if not target_handle.held():ownership_lost=True
        if not adapter_called:
            if reservation and not dispatch._cancel_education_reservation(provider,reservation):
                cleanup.append('Education reservation requires explicit reconciliation')
            if ownership_lost or not dispatch_claims.release_preparing(engine,claim.token):
                cleanup.append('Dispatch claim requires explicit reconciliation')
            elif power_failed:
                from core.audit_dispatch import caller_actor
                from modules.printers.dispatch_background import audit_actor
                record_failure(job['printer_id'], job['id'], 'plug_unconfirmed',
                               actor=None if source else audit_actor() or caller_actor(), plug=plug)
    if cleanup:
        return False,result[1]+'; '+'; '.join(cleanup)
    return result
