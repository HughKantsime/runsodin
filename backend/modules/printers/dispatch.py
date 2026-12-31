"""printer_dispatch.py — Automated job dispatch to 3D printers.

Supports:
  - Bambu Lab (FTPS implicit TLS + MQTT project_file command)
  - Moonraker/Klipper (HTTP multipart upload + REST print start)
  - PrusaLink (combined upload and start, separate v1 requests for idle starts)
  - OctoPrint (HTTP multipart upload + REST print start)

File format constraint:
  Bambu printers accept .3mf (they slice internally).
  Moonraker/PrusaLink printers require pre-sliced .gcode or .bgcode.
  Dispatching a .3mf to a non-Bambu printer returns a clear error.

The saved automatic sending setting overrides AUTO_DISPATCH on idle transitions
(default: false). Manual dispatch via POST /api/jobs/{id}/dispatch always works.

WebSocket events pushed for UI progress feedback:
  job_dispatch_event {job_id, status: uploading|starting|dispatched|failed, message}
"""

import os
import hmac
from contextvars import ContextVar
import logging
import time

from core.print_payload_snapshot import PrintFileProblem, print_file_problem
from core.dispatch_target_guard import DATABASE_BUSY
from modules.printers.telemetry.bambu.project_reply import ProjectOutcomeUnknown, ProjectRejected

log = logging.getLogger("odin.dispatch")


_automatic = ContextVar("automatic_dispatch", default=None)

H3C_REPLY_DISCONNECTED = (
    "Print start outcome is unknown: the printer connection dropped while waiting for its reply. "
    "Explicit reconciliation is required before retrying."
)


# A read failure inside a nested adapter gate must survive its normal refusal
# handling so the caller retains the transition instead of trying another job.
_sending_error = ContextVar("automatic_sending_error", default=None)


def sending_allowed(conn=None, *, engine=None):
    """Read on the caller's connection, or on a new one from `engine`."""
    from core.scheduler_settings import auto_dispatch_enabled
    try:
        if engine is None:
            return auto_dispatch_enabled(conn)
        with engine.connect() as own:
            return auto_dispatch_enabled(own)
    except Exception as exc:
        _sending_error.set(type(exc).__name__)
        return False


class StaggeredStart(str):
    """The idle transition has been saved for replay."""


class PowerWait(str):
    """Keep the automatic start queued until the circuit has room."""


def _stamp_manual_start():
    try:
        from modules.printers.maintenance_gate import has_command_context
        if not _automatic.get() and has_command_context():
            from core.auto_start_gap import record_start
            from core.db import engine
            record_start(engine, automatic=False)
    except Exception as exc:
        log.warning("Could not stamp manual start (%s)", type(exc).__name__)


class DispatchOutcomeUncertain(RuntimeError):
    """A print-capable operation was entered without reliable confirmation."""

def _submit_print_command(operation, *args, _expected_h3c=None, **kwargs):
    """Do not turn a lost acknowledgment into permission to send again."""
    from modules.printers.maintenance_gate import check_command
    if _expected_h3c is None:
        check_command()
    else:
        check_command(expected_h3c=_expected_h3c)
    _stamp_manual_start()
    return _confirmed_print_command(operation, *args, **kwargs)


def _confirmed_print_command(operation, *args, _explicit_refusal=False, **kwargs):
    try:
        accepted = operation(*args, **kwargs)
    except (ProjectRejected, ProjectOutcomeUnknown):
        raise
    except Exception as exc:
        raise DispatchOutcomeUncertain("Printer command outcome is unknown") from exc
    # Only split HTTP starts distinguish a negative reply from a lost reply.
    if _explicit_refusal and accepted is False:
        return False
    if not accepted:
        raise DispatchOutcomeUncertain("Printer command outcome is unknown")
    return True

# Graceful import — ws_hub may not be running in all contexts
try:
    from core.ws_hub import push_event as _ws_push
except ImportError:
    def _ws_push(*a, **kw): pass

def _ws(job_id: int, status: str, message: str):
    """Push a dispatch progress event to connected WebSocket clients."""
    try:
        from modules.printers.dispatch_background import progress
        phases = {'uploading': 'uploading', 'starting': 'starting'}
        if status in phases:progress(phases[status])
    except Exception:
        log.debug('Dispatch progress update failed')
    try:
        if status in ('uploading','starting','dispatched','failed'):
            from core.job_timeline import enqueue, event
            enqueue(event(job_id, 'dispatch_'+status))
    except Exception:
        log.debug('Timeline enqueue failed')
    try:
        _ws_push("job_dispatch_event", {"job_id": job_id, "status": status, "message": message})
    except Exception as e:
        log.debug(f"WebSocket push failed: {e}")



class NoStartMessage(str):
    """A dispatch failure message that proves no print was started.

    Used for upload failures, failed preconditions and explicit start refusals.
    Orchestration can release the claim instead of fencing the printer as
    uncertain. Any string operation on it yields a plain ``str``.
    """


class TransferOrStartFailure(NoStartMessage):
    """Upload failed or the printer explicitly rejected the requested start."""


class PreflightNoStartMessage(NoStartMessage):
    """Only a verified missing-file decoy was possible; even a new hold is clean."""


def _upload_failure_message(result, *, h3c=False) -> NoStartMessage:
    phase = getattr(result, "phase", None) or "transfer"
    nothing_sent = "no file and no print command were sent; you can retry"
    if phase == "timeout":
        minutes = max(1, int(round(getattr(result, "waited_seconds", 0) / 60)))
        return NoStartMessage(f"Another printer's upload was still running after {minutes} min; {nothing_sent}")
    if phase == "busy":
        return NoStartMessage(f"Other printers' uploads are already waiting; {nothing_sent}")
    if phase == "lock_unavailable":
        return NoStartMessage(f"The upload slot could not be opened (check the data directory); {nothing_sent}")
    detail = f"FTPS upload failed during {phase}; no print command was sent"
    if h3c:
        return TransferOrStartFailure(detail)
    return NoStartMessage(f"{detail}; check the printer's network and retry")


def _upload_wait_notice(job_id):
    return lambda: _ws(job_id, "waiting_for_upload_slot", "Waiting for another printer's upload to finish...")


def _dispatch_bambu(job_id: int, stored_path: str, remote_filename: str, creds: dict, *, before_start=None, **print_options) -> tuple[bool, str]:
    """Dispatch to a Bambu printer: implicit FTPS upload + MQTT project_file."""
    from modules.printers.telemetry.feature_flag import is_v2_enabled

    if is_v2_enabled():
        return _dispatch_bambu_v2(job_id, stored_path, remote_filename, creds, before_start=before_start, **print_options)
    return _dispatch_bambu_legacy(job_id, stored_path, remote_filename, creds, before_start=before_start, **print_options)

def _mapping_gate_available(print_options, before_start):
    return (before_start is None and print_options.get('ams_mapping') is None) or callable(before_start)


def _post_upload_gate(before_start):
    if before_start is None:
        return True
    try:
        return before_start() is True
    except Exception as exc:
        from modules.printers.dispatch_ams_gate import record_refusal
        return record_refusal(before_start, "exception:" + type(exc).__name__, "Post-upload gate raised an exception")


def _prepare_post_upload_gate(before_start):
    if before_start is None:
        return True
    prepare = getattr(before_start, 'prepare', None)
    if prepare is None:
        return True
    try:
        return callable(prepare) and prepare() is True
    except Exception as exc:
        from modules.printers.dispatch_ams_gate import record_refusal
        return record_refusal(before_start, "exception:" + type(exc).__name__, "Post-upload preparation raised an exception")


def _gate_refusal_message(gate):
    from modules.printers.dispatch_ams_gate import GateRefusal, record_refusal
    record_refusal(gate, "gate_rejected", "Post-upload callback refused print start")
    try:
        refusal = getattr(gate, "refusal", None)
    except Exception:
        refusal = None
    if refusal is None:
        refusal = GateRefusal("gate_rejected", "Post-upload callback refused print start")
    from core.h3c_plate import RackMessage
    if isinstance(refusal.detail, RackMessage):
        return refusal.detail
    if refusal.code == "idle_start":
        return refusal.detail
    detail = refusal.detail.removeprefix(refusal.code + ": ")
    if refusal.code == 's1_start_unknown':
        return refusal.code + ': ' + detail
    return ("Post-upload printer and AMS checks refused print start "
            f"({refusal.code}: {detail}); no print command was sent")


def _arm_rack_feed_check(job_id, creds, remote_filename, print_options):
    """Tell the status monitor what this rack send may feed from. Never blocks a start."""
    if not print_options.get('h3c'):
        return
    try:
        from modules.printers.rack_feed_check import record_send
        record_send(creds.get('printer_id'), job_id, remote_filename, print_options.get('ams_mapping'),
                    print_options.get('external_feed_ids'))
    except Exception as exc:
        log.warning("[dispatch] Feed check not armed for job %s (%s)", job_id, type(exc).__name__)


def _rack_no_start(gate, reason):
    from modules.printers.dispatch_ams_gate import record_refusal
    record_refusal(gate, reason.partition(":")[0], reason)
    return False, NoStartMessage(reason)


def _bambu_upload_refusal(creds):
    from modules.printers.dispatch_support import dispatch_unsupported_reason
    reason = dispatch_unsupported_reason(creds)
    if reason or creds.get('api_type') != 'bambu' or creds.get('printer_id') is None:
        return reason
    # The monitor may have learned the model since dispatch loaded this snapshot.
    from core.db import engine
    from modules.printers.maintenance_gate import experimental_refusal
    return experimental_refusal(engine, creds['printer_id'])


def _dispatch_bambu_v2(job_id: int, stored_path: str, remote_filename: str, creds: dict, *, before_start=None, **print_options) -> tuple[bool, str]:
    """V2 dispatch: ftp_upload helper + BambuCommandAdapter.start_print via session."""
    from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig
    from modules.printers.telemetry.bambu.broker_policy import resolve_bambu_broker_config
    from modules.printers.telemetry.bambu.ftp_upload import upload_file, wait_notice
    from modules.printers.telemetry.bambu.session import run_command

    from modules.printers.printer_models import identified_h3c
    reason = _bambu_upload_refusal(creds)
    if reason:
        return _rack_no_start(before_start, reason)
    if identified_h3c(creds):
        if not print_options.get('ams_mapping') or not callable(before_start):
            return _rack_no_start(before_start, 'ams_mapping_required: Choose a position for each H3C filament.')
        print_options['h3c'] = True
    if not _mapping_gate_available(print_options, before_start):
        return False, "Explicit AMS selection requires a post-upload check; no command was sent"
    _ws(job_id, "uploading", f"Uploading {remote_filename} to printer via FTP...")
    log.info(f"[dispatch] Bambu V2 FTPS upload: {remote_filename}")
    with wait_notice(_upload_wait_notice(job_id)):
        uploaded = upload_file(creds["ip"], creds["access_code"], stored_path, remote_filename,
                               **({"detailed_errors": True} if print_options.get("h3c") else {}))
    if not uploaded:
        return False, _upload_failure_message(uploaded, h3c=identified_h3c(creds))

    _ws(job_id, "starting", "File uploaded, connecting MQTT to start print...")
    endpoint = resolve_bambu_broker_config(
        creds["ip"], printer_id=f"dispatch-{creds['serial']}",
    )
    config = BambuAdapterConfig(
        printer_id=f"dispatch-{creds['serial']}", printer_row_id=creds.get("printer_id"),
        serial=creds["serial"],
        host=endpoint.host,
        port=endpoint.port,
        allow_print_start=True, h3c=identified_h3c(creds),
        use_tls=endpoint.use_tls,
        access_code=creds["access_code"],
    )
    if not _prepare_post_upload_gate(before_start):
        return False, _gate_refusal_message(before_start)
    log.info(f"[dispatch] Sending Bambu V2 start_print for '{remote_filename}'")
    gate = {}

    from modules.printers import maintenance_gate
    connected_policy = maintenance_gate.has_command_context()

    def before_command():
        if connected_policy:
            try:
                maintenance_gate.check_command(expected_h3c=identified_h3c(creds))
            except maintenance_gate.ExperimentalNotEnabled as exc:
                gate["policy_refusal"] = str(exc)
                return False
            except maintenance_gate.MaintenanceHold as exc:
                gate["hold"] = exc
                return False
        # run_command sends nothing unless this returns True, so a recorded False
        # (not an exception) is a confirmed no-start rather than an unknown outcome.
        gate["result"] = before_start is None or before_start() is True
        if gate["result"]:
            _arm_rack_feed_check(job_id, creds, remote_filename, print_options)
        if connected_policy and gate["result"]:
            _stamp_manual_start()
        return gate["result"]

    final_check = {"before_command": before_command} if before_start is not None or connected_policy else {}
    submit = _confirmed_print_command if connected_policy else _submit_print_command
    try:
        ok = submit(run_command, config, "start_print", remote_filename, **final_check, **print_options)
    except DispatchOutcomeUncertain:
        if "policy_refusal" in gate:
            return _rack_no_start(before_start, gate["policy_refusal"])
        if "hold" in gate:
            raise gate["hold"]
        if gate.get("result") is False:
            return False, _gate_refusal_message(before_start)
        if getattr(before_start, "refusal", None) is not None:
            raise DispatchOutcomeUncertain(_gate_refusal_message(before_start)) from None
        raise
    if not ok:
        if getattr(before_start, "refusal", None) is not None:
            return False, _gate_refusal_message(before_start)
        return False, "MQTT print command failed (file uploaded OK)"
    return True, "Print started"


def _dispatch_bambu_legacy(job_id: int, stored_path: str, remote_filename: str, creds: dict, *, before_start=None, **print_options) -> tuple[bool, str]:
    """Legacy transport with an explicit post-upload gate for mapped starts."""
    from modules.printers.adapters.bambu import BambuPrinter

    from modules.printers.printer_models import identified_h3c
    reason = _bambu_upload_refusal(creds)
    if reason:
        return _rack_no_start(before_start, reason)
    if identified_h3c(creds):
        if not print_options.get('ams_mapping') or not callable(before_start):
            return _rack_no_start(before_start, 'ams_mapping_required: Choose a position for each H3C filament.')
        print_options['h3c'] = True
    if not _mapping_gate_available(print_options, before_start):
        return False, "Explicit AMS selection requires a post-upload check; no command was sent"
    printer = BambuPrinter(
        ip=creds["ip"],
        serial=creds["serial"],
        access_code=creds["access_code"],
        printer_id=creds.get("printer_id"),
        allow_print_start=True, h3c=identified_h3c(creds),
        client_id=f"odin_dispatch_{creds['serial']}_{int(time.time())}",
    )

    try:
        _ws(job_id, "uploading", f"Uploading {remote_filename} to printer via FTP...")
        log.info("[dispatch] Bambu FTPS upload for job %s", job_id)
        from modules.printers.telemetry.bambu.ftp_upload import wait_notice
        with wait_notice(_upload_wait_notice(job_id)):
            uploaded = printer.upload_file(stored_path, remote_filename)
        if not uploaded:
            return False, _upload_failure_message(uploaded, h3c=identified_h3c(creds))

        _ws(job_id, "starting", "File uploaded, connecting MQTT to start print...")
        if not _prepare_post_upload_gate(before_start):
            return False, _gate_refusal_message(before_start)
        if not printer.connect():
            message = "MQTT connection failed after successful file upload"
            if print_options.get('h3c'):
                detail = getattr(printer, 'connect_detail', None) or getattr(printer, 'connect_failure', None)
                return False, TransferOrStartFailure(f'{message}: {detail}' if detail else message)
            return False, message

        time.sleep(1)
        if not _post_upload_gate(before_start):
            return False, _gate_refusal_message(before_start)
        _arm_rack_feed_check(job_id, creds, remote_filename, print_options)
        log.info("[dispatch] Sending Bambu print command for job %s", job_id)
        from modules.printers.maintenance_gate import ExperimentalNotEnabled
        try:
            ok = _submit_print_command(printer.start_print, remote_filename, _expected_h3c=identified_h3c(creds), **print_options)
        except ExperimentalNotEnabled as exc:
            return _rack_no_start(before_start, str(exc))
        if not ok:
            return False, "MQTT print command failed (file uploaded OK)"
        return True, "Print started"
    finally:
        # Includes failed/partial connection and upload paths, not just commands.
        # A cleanup exception reaches dispatch orchestration as uncertainty.
        printer.disconnect()


def _dispatch_moonraker(job_id: int, stored_path: str, remote_filename: str, creds: dict, *, before_start=None) -> tuple[bool, str]:
    """Dispatch to a Moonraker printer: HTTP multipart upload + REST start."""
    from modules.printers.adapters.moonraker import MoonrakerPrinter

    from modules.printers.dispatch_support import is_kobra_s1
    if is_kobra_s1(creds):
        return False, 's1_gate_required: Plain Moonraker start is forbidden for Kobra S1'
    printer = MoonrakerPrinter(
        host=creds["ip"],
        port=creds["port"],
        api_key=creds.get("api_key", ""),
        model=creds.get("model"), machine_type=creds.get("machine_type"),
    )

    _ws(job_id, "uploading", f"Uploading {remote_filename} to Moonraker...")
    log.info(f"[dispatch] Moonraker upload: {remote_filename} → {creds['ip']}")
    if not printer.upload_file(stored_path, remote_filename):
        return False, "Moonraker file upload failed — check host and API key"

    if not _prepare_post_upload_gate(before_start) or not _post_upload_gate(before_start):
        return False, _gate_refusal_message(before_start)
    _ws(job_id, "starting", "File uploaded, sending print command...")
    log.info(f"[dispatch] Moonraker start_print: {remote_filename}")
    if not _submit_print_command(printer.start_print, remote_filename):
        return False, "Moonraker print start failed (file uploaded OK)"
    return True, "Print started"


def _pre_upload_gate(before_start):
    # Idle and license gates reserve their single-use actions for the command.
    check = getattr(before_start, "before_upload", None)
    if check is None:
        return True
    try:
        return check() is True
    except Exception as exc:
        from modules.printers.dispatch_ams_gate import record_refusal
        return record_refusal(before_start, "exception:" + type(exc).__name__, "The printer check failed.")


def _upload_then_start(job_id, printer, make, stored_path, remote_filename, before_start, printer_id):
    from modules.printers.idle_start import IdleAttempt
    attempt = _automatic.get()
    if isinstance(attempt, IdleAttempt) and (
            not callable(before_start) or not callable(getattr(before_start, "prepare", None))):
        return False, NoStartMessage(attempt.refuse(printer_id, "missing_idle_check"))
    if not _pre_upload_gate(before_start):
        refusal = getattr(before_start, "refusal", None)
        if isinstance(attempt, IdleAttempt) and not attempt.reason:
            attempt.refuse(printer_id, getattr(refusal, "code", "start_check_failed"))
        return False, NoStartMessage(getattr(refusal, "detail", "The printer is not ready. No file was sent."))
    target = {}
    if make == "PrusaLink":
        storage = printer.writable_storage(printer_id=printer_id)
        if not storage:
            return False, NoStartMessage(attempt.refuse(printer_id, "starts_with_the_upload"))
        target["storage"] = storage
    _ws(job_id, "uploading", f"Uploading {remote_filename} to {make}...")
    if make == "OctoPrint":
        from modules.printers.adapters.octoprint import OctoPrintFileUnidentified
        try:
            remote_filename = printer.upload_for_start(stored_path, remote_filename)
        except OctoPrintFileUnidentified as exc:
            return False, NoStartMessage(str(exc))
    elif not printer.upload_file(stored_path, remote_filename, printer_id=printer_id, **target):
        remote_filename = None
    if not remote_filename:
        return False, NoStartMessage("The file upload was not confirmed. No print command was sent.")
    if not _prepare_post_upload_gate(before_start) or not _post_upload_gate(before_start):
        log.info("Job %s did not start. The uploaded file remains on the %s printer.", job_id, make)
        return False, _gate_refusal_message(before_start)
    _ws(job_id, "starting", "File uploaded, sending print command...")
    if not _submit_print_command(printer.start_print, remote_filename, _explicit_refusal=True, **target):
        return False, NoStartMessage("The printer refused to start the print. Check the printer.")
    return True, "Print started"


def _dispatch_prusalink(job_id: int, stored_path: str, remote_filename: str, creds: dict, *, before_start=None) -> tuple[bool, str]:
    from modules.printers.adapters.prusalink import dispatch_printer
    from modules.printers.idle_start import IdleAttempt

    printer = dispatch_printer(creds)
    attempt = _automatic.get()
    if isinstance(attempt, IdleAttempt):
        printer_id = creds.get("printer_id")
        if printer.split_unavailable(printer_id):
            return False, NoStartMessage(attempt.refuse(printer_id, "starts_with_the_upload"))
        return _upload_then_start(job_id, printer, "PrusaLink", stored_path, remote_filename,
                                  before_start, printer_id)

    # Ordinary sends retain the hardware-tested combined request.
    if not _prepare_post_upload_gate(before_start) or not _post_upload_gate(before_start):
        return False, _gate_refusal_message(before_start)
    _ws(job_id, "uploading", f"Uploading {remote_filename} to PrusaLink...")
    log.info(f"[dispatch] PrusaLink upload+start: {remote_filename} → {creds['ip']}")
    if not _submit_print_command(printer.upload_and_print, stored_path, remote_filename):
        return False, "PrusaLink upload or print start failed — check host and credentials"
    return True, "Print started"


def _dispatch_elegoo(job_id: int, stored_path: str, remote_filename: str, creds: dict, *, before_start=None) -> tuple[bool, str]:
    """Experimental. Elegoo SDCP: HTTP upload, the post-upload gate, then Cmd 128 over the WebSocket.

    The caller has already required the per-printer opt-in. "api_key" in creds is the MainboardID."""
    from modules.printers.adapters.elegoo import ElegooOutcomeUnknown, ElegooPrinter

    if not str(remote_filename).lower().endswith(".gcode"):
        return False, "Elegoo printers accept .gcode files only; no print command was sent"
    if not str(creds.get("api_key") or "").strip():
        # Without the MainboardID the start command cannot be addressed: refuse before uploading.
        return False, "This Elegoo printer has no MainboardID saved; no file or print command was sent"
    printer = ElegooPrinter(host=creds["ip"], port=creds["port"], mainboard_id=creds.get("api_key", ""))

    _ws(job_id, "uploading", f"Uploading {remote_filename} to Elegoo...")
    log.info(f"[dispatch] Elegoo upload: {remote_filename} → {creds['ip']}")
    try:
        uploaded = printer.upload_file(stored_path, remote_filename)
    except ElegooOutcomeUnknown as exc:
        raise DispatchOutcomeUncertain("Elegoo upload outcome is unknown") from exc
    if not uploaded:
        return False, "Elegoo file upload was not confirmed; no print command was sent — check the address"

    if not _prepare_post_upload_gate(before_start) or not _post_upload_gate(before_start):
        return False, _gate_refusal_message(before_start)
    _ws(job_id, "starting", "File uploaded, sending print command...")
    try:
        if not printer.connect():
            return False, "Elegoo WebSocket connection failed after a successful upload; no print command was sent"
        log.info(f"[dispatch] Elegoo start_print: {remote_filename}")
        # Same doctrine as every adapter: a start that is not confirmed True, including a refusal or a
        # timeout, is an uncertain outcome that is never re-sent without reconciliation.
        _submit_print_command(printer.start_print, remote_filename)
    finally:
        printer.disconnect()
    return True, "Print started"


def _dispatch_elegoo_cc2(job_id, stored_path, remote_filename, creds, *, before_start=None):
    from core.db import engine
    from core.license_lock import LicenseLockError, refusal_message
    from modules.printers.adapters.elegoo_cc2 import Refusal
    from modules.printers.adapters.elegoo_cc2_upload import inspect_gcode, upload, UploadUncertain
    from modules.printers.dispatch_readiness import cc2_ready
    from modules.printers.elegoo_cc2_controls import StartRefused, start
    from modules.printers.support_levels import dispatch_refusal

    def authorize_chunk():
        with engine.connect() as conn:
            reason = dispatch_refusal(conn, creds['printer_id'], 'elegoo_cc2')
        if reason:
            raise Refusal(reason.partition(': ')[2])

    if not remote_filename.lower().endswith('.gcode'):
        return False, NoStartMessage('Send a .gcode file for this printer.')
    try:
        with open(stored_path, 'rb') as stream:
            size, digest = inspect_gcode(stream)
            live = cc2_ready(creds)
            _ws(job_id, 'uploading', 'Uploading the file to the printer...')
            upload(stream, size, digest, remote_filename, creds, live, authorize=authorize_chunk)
    except Refusal as exc:
        return False, NoStartMessage(str(exc))
    except UploadUncertain:
        raise DispatchOutcomeUncertain('The file upload could not be confirmed.') from None

    if not _prepare_post_upload_gate(before_start) or not _post_upload_gate(before_start):
        return False, _gate_refusal_message(before_start)
    _ws(job_id, 'starting', 'File uploaded, sending print command...')
    try:
        _submit_print_command(start, creds, live, remote_filename)
    except DispatchOutcomeUncertain as exc:
        if isinstance(exc.__cause__, LicenseLockError):
            return False, NoStartMessage(refusal_message(exc.__cause__))
        if isinstance(exc.__cause__, StartRefused):
            return False, NoStartMessage(str(exc.__cause__))
        raise
    return True, 'Print started'


def _dispatch_octoprint(job_id: int, stored_path: str, remote_filename: str, creds: dict, *, before_start=None) -> tuple[bool, str]:
    """Upload without selecting the file, then check again before starting."""
    from modules.printers.adapters.octoprint import OctoPrintPrinter

    if not str(remote_filename).lower().endswith(".gcode"):
        return False, "OctoPrint printers accept .gcode files only; no print command was sent"
    printer = OctoPrintPrinter(
        host=creds["ip"],
        port=creds["port"],
        api_key=creds.get("api_key", ""),
    )

    return _upload_then_start(job_id, printer, "OctoPrint", stored_path, remote_filename,
                              before_start, creds.get("printer_id"))


# ──────────────────────────────────────────────
# Public API
# ──────────────────────────────────────────────


def _notify_start_outcome(job: dict, reason: str, *, gate_refusal=None, message=None):
    """Record a safe outcome without changing or repeating physical dispatch."""
    if gate_refusal is not None:
        from modules.printers.maintenance_gate import record_code
        record_code(gate_refusal)
        from core.job_timeline import enqueue, event
        code = str(gate_refusal.code).upper()
        try:enqueue(event(job['id'], 'gate_refused', printer_id=job.get('printer_id'), code=code, detail={'gate': code[:64]}))
        except Exception:pass
        if gate_refusal.code in ('deploy_window', 'not_before'):
            return
    creator = job.get("charged_to_user_id") or job.get("submitted_by")
    if creator is None:
        return
    if reason == "print_file_missing":
        from core.storage_space import print_file_storage_root
        if not os.path.isdir(print_file_storage_root()):
            return  # The whole store may be offline. Keep the timeline reason only.
    messages = {
        "adapter_rejected": "The printer did not confirm the requested print start. Check diagnostics before retrying.",
        "adapter_unknown": (H3C_REPLY_DISCONNECTED if message == H3C_REPLY_DISCONNECTED else
                            "Print start outcome is unknown. Explicit reconciliation is required before retrying."),
        "confirmation_failed": "The printer accepted the print, but its recorded state requires reconciliation before retrying.",
    }
    try:
        from core.db import engine
        from core.base import AlertType, AlertSeverity
        from sqlalchemy.orm import Session
        from sqlalchemy import text
        from modules.notifications.alert_dispatcher import lock_queue_alert, stage_alert, deliver_staged_alert
        with Session(engine) as db:
            if not lock_queue_alert(db, job["id"], AlertType.QUEUE_FAILED_START):
                return
            row = db.execute(text("SELECT charged_to_user_id,submitted_by,charged_to_org_id,printer_id "
                "FROM jobs WHERE id=:id"), {"id": job["id"]}).mappings().first()
            if (not row or (row["charged_to_user_id"] or row["submitted_by"]) != creator
                    or row["charged_to_org_id"] != job.get("charged_to_org_id")
                    or row["printer_id"] != job.get("printer_id")):
                return
            if reason == "print_file_missing":
                # Claim once in the same transaction, even for read or external-only alerts.
                from core.durable_config import insert
                if not insert(db.connection(), f"missing_print_file_alert:{job['id']}", {"sent": True}):
                    return
            plan = stage_alert(db, AlertType.QUEUE_FAILED_START, AlertSeverity.WARNING,
                "Print start needs attention", message if gate_refusal else messages[reason], job_id=job["id"],
                printer_id=job["printer_id"], metadata={"reason": reason, **({"gate_refusal_code": gate_refusal.code} if gate_refusal else {})}, target_user_ids=[creator])
            db.commit()
            deliver_staged_alert(db, plan)
    except Exception:
        log.warning("Dispatch outcome notification failed; physical result preserved")

from modules.printers.dispatch_options import _validated_print_options


def dispatch_job(printer_id: int, job_id: int) -> tuple[bool, str]:
    """Dispatch a specific job to its assigned printer.

    Validates the job, loads printer credentials, selects the appropriate
    protocol handler, runs the upload+start sequence, and updates job status.

    Returns:
        (success, message) tuple.
    """
    # Load job
    job = _load_job(job_id)
    if not job:
        return False, "Job not found or has no linked print file with a stored path"

    if job["printer_id"] != printer_id:
        return False, f"Job {job_id} is assigned to printer {job['printer_id']}, not {printer_id}"

    if job["status"] not in ("scheduled", "pending"):
        return False, f"Job {job_id} is in '{job['status']}' status — cannot dispatch"

    stored_path = job.get("stored_path", "")
    problem = print_file_problem(stored_path)
    if problem:
        if problem is PrintFileProblem.MISSING:
            from modules.printers.dispatch_ams_gate import GateRefusal
            _notify_start_outcome(job, "print_file_missing",
                                  gate_refusal=GateRefusal("print_file_missing", problem), message=problem)
        return False, problem

    from modules.printers.dispatch_payload_snapshot import hash_regular_payload,PayloadUnavailable
    try:payload_sha256=hash_regular_payload(stored_path)
    except PayloadUnavailable as exc:return False,str(exc)

    # Determine remote filename
    remote_filename = job.get("original_filename") or os.path.basename(stored_path)
    if not remote_filename.endswith((".3mf", ".gcode", ".bgcode")):
        remote_filename += ".3mf"  # assume 3mf if no extension

    # Load printer credentials
    creds = _get_printer_info(printer_id)
    if not creds:
        return False, f"Cannot retrieve credentials for printer {printer_id}"

    from modules.printers.dispatch_support import DISPATCH_API_TYPES, dispatch_unsupported_reason
    if creds['api_type'] == 'elegoo_cc2' and _automatic.get():
        from modules.printers.dispatch_support import automatic_dispatch_unsupported_reason
        return False, automatic_dispatch_unsupported_reason(creds)
    unsupported = dispatch_unsupported_reason(creds)
    if unsupported:
        return False, unsupported

    # Experimental types send nothing until a superadmin opts the printer in. Checked before
    # any power, claim or device step. (Named import: a later local `engine` import in this function.)
    from core.db import engine as _experimental_engine
    from modules.printers.support_levels import dispatch_refusal
    with _experimental_engine.connect() as experimental_conn:
        experimental = dispatch_refusal(experimental_conn, printer_id, creds.get("api_type"))
    if experimental:
        return False, experimental

    from core.dispatch_identity import ownership_refusal
    ownership_error=ownership_refusal(job,creds)
    if ownership_error:return False,ownership_error
    from modules.printers.dispatch_start_gates import held
    if creds.get('is_active') is not True or held(job):
        return False,'Printer is inactive or the job is held; no command was sent'

    api_type = creds["api_type"]

    if api_type not in DISPATCH_API_TYPES:
        return False, f"Dispatch not supported for printer type '{api_type}'"

    # Validate options once, against the owned staged snapshot in dispatch_prepared.

    # File format validation: non-Bambu printers need .gcode
    if api_type == 'elegoo_cc2' and not stored_path.lower().endswith('.gcode'):
        return False, 'Send a .gcode file for this printer.'
    if api_type != "bambu" and stored_path.lower().endswith(".3mf"):
        return False, (
            f"{api_type.title()} printers cannot print .3mf files — they need pre-sliced .gcode. "
            "Upload a .gcode file for this model to enable dispatch."
        )

    # Guard 1 — API type compatibility
    printer_name = creds.get("ip", f"printer {printer_id}")
    compat_types = job.get("compatible_api_types") or ""
    if compat_types:
        allowed = [t.strip() for t in compat_types.split(",")]
        if api_type not in allowed:
            return False, (
                f"This file requires a {' or '.join(allowed)} printer, "
                f"but this printer uses {api_type}. "
                "Upload the correct file format for this printer."
            )

    # Guard 2 — Bed size
    file_x = job.get("bed_x_mm")
    file_y = job.get("bed_y_mm")
    printer_x = creds.get("bed_x_mm")
    printer_y = creds.get("bed_y_mm")
    TOLERANCE_MM = 2.0
    # Bambu checks selected-plate geometry at its post-upload capability gate;
    # a slicer's entire printable-area profile is not the object's extent.
    if api_type != 'bambu' and all(v is not None for v in (file_x, file_y, printer_x, printer_y)):
        if file_x > printer_x + TOLERANCE_MM or file_y > printer_y + TOLERANCE_MM:
            return False, (
                f"bed_geometry_mismatch: File was sliced for a {file_x:.0f}x{file_y:.0f}mm bed, "
                f"but this printer has a {printer_x:.0f}x{printer_y:.0f}mm bed. "
                "Upload a re-sliced version."
            )

    # Education jobs fail closed and recompute against live printer/slot facts
    # immediately before any adapter is allowed to touch hardware.
    from core.controlled_parts import dispatch_refusal
    from sqlalchemy.orm import Session
    from core.db import engine
    with Session(engine) as controlled_db:
        reason = dispatch_refusal(controlled_db, job_id, printer_id)
        if reason:
            from core.audit import audit_download
            audit_download(controlled_db, 'controlled_part.refused', 'job', job_id, {'reason': reason})
            return False, reason
    education_decision = _authorize_education_hardware_action(job, creds)
    if education_decision is not None and not education_decision[0]:
        return education_decision

    if education_decision is not None:
        expected_hash=str(job.get('file_hash') or '').lower()
        if len(expected_hash)!=64 or any(c not in '0123456789abcdef' for c in expected_hash):
            return False,'Education file integrity check failed: stored hash is missing or invalid; no hardware command was sent'
        if not hmac.compare_digest(payload_sha256,expected_hash):
            return False,'Education file integrity check failed: stored contents changed; no hardware command was sent'
    from modules.printers.dispatch_orchestration import dispatch_prepared
    return dispatch_prepared(job,creds,stored_path,remote_filename,payload_sha256,education_decision)


def _run_admitted_dispatch(job,creds,stored_path,remote_filename,print_options,education_provider,education_reservation,*,before_start=None):
    """Existing adapter and post-acceptance recording, after committed admission."""
    job_id=job['id'];printer_id=job['printer_id'];api_type=creds['api_type']
    log.info(
        f"[dispatch] Dispatching job {job_id} ('{job['item_name']}') "
        f"to {api_type} printer {printer_id} @ {creds['ip']}"
    )
    _ws(job_id, "uploading", f"Dispatching '{job['item_name']}'...")

    # Route to the adapter only after the Education reservation is durable.
    uncertain = False
    from modules.printers.maintenance_gate import AutomaticSendingOff, MaintenanceHold
    try:
        if api_type == "bambu":
            success, message = _dispatch_bambu(job_id, stored_path, remote_filename, creds, before_start=before_start, **print_options)
        elif api_type == "moonraker":
            from modules.printers.dispatch_support import is_kobra_s1
            if is_kobra_s1(creds):
                from modules.printers.s1_dispatch import dispatch as dispatch_s1
                success, message = dispatch_s1(job_id, stored_path, remote_filename, creds, print_options, before_start)
            else:
                success, message = _dispatch_moonraker(job_id, stored_path, remote_filename, creds,
                                                   **({"before_start": before_start} if before_start is not None else {}))
        elif api_type == "octoprint":
            success, message = _dispatch_octoprint(job_id, stored_path, remote_filename, creds,
                                                   **({"before_start": before_start} if before_start is not None else {}))
        elif api_type == "elegoo_cc2":
            success, message = _dispatch_elegoo_cc2(job_id, stored_path, remote_filename, creds, before_start=before_start)
        elif api_type == "elegoo":
            success, message = _dispatch_elegoo(job_id, stored_path, remote_filename, creds,
                                                **({"before_start": before_start} if before_start is not None else {}))
        elif api_type == "prusalink":
            success, message = _dispatch_prusalink(job_id, stored_path, remote_filename, creds,
                                                   **({"before_start": before_start} if before_start is not None else {}))
        else:
            # Never a default adapter: a type with no explicit branch touches no device.
            success, message = False, f"Dispatch not supported for printer type '{api_type}'; no command was sent"
    except ProjectRejected as exc:
        success, message = False, TransferOrStartFailure(str(exc))
    except AutomaticSendingOff as exc:
        success, message = False, NoStartMessage(str(exc))
    except MaintenanceHold as exc:
        success, message = False, str(exc)
    except Exception as exc:
        # An unexpected exception may occur after submission. Fail closed rather
        # than removing the only durable fence against a second physical print.
        log.warning("[dispatch] Adapter outcome requires reconciliation for job %s", job_id)
        uncertain = True
        success, message = False, "Printer command outcome is unknown; explicit reconciliation is required before retrying"
        if isinstance(exc, ProjectOutcomeUnknown):
            message = H3C_REPLY_DISCONNECTED
        elif api_type == 'elegoo_cc2':
            from modules.printers.adapters.elegoo_cc2 import START_UNKNOWN
            message = START_UNKNOWN
        elif getattr(before_start, "refusal", None) is not None:
            message = _gate_refusal_message(before_start) + "; explicit reconciliation is required before retrying"

    if not success:
        from modules.printers.printer_models import identified_h3c
        terminal_failure = identified_h3c(creds) and isinstance(message, TransferOrStartFailure)
        if terminal_failure and not education_reservation:
            from core.db import engine
            from core.order_production import prepare_job_write, reconcile_job_write
            from modules.jobs.services import Expr, transition_job
            try:
                with engine.begin() as conn:
                    parents = prepare_job_write(conn, [job_id])
                    failed = transition_job(conn, job_id, 'failed', 'dispatch', where='printer_id=:pid',
                        params={'pid': printer_id}, extra_fields={
                            'fail_reason': 'dispatch', 'fail_notes': str(message), 'actual_end': Expr('CURRENT_TIMESTAMP')})
                    if not failed:
                        message = str(message) + "; the job changed during dispatch and needs reconciliation"
                    reconcile_job_write(conn, parents)
            except Exception:
                log.error("Could not record failed job %s after confirmed no-start: %s", job_id, message)
                # A plain message retains the admitted claim for reconciliation.
                message = f"{message}; confirmed no-start requires database reconciliation"
        if before_start is not None:
            try:
                before_start.clean_no_start = not uncertain and getattr(before_start, 'refusal', None) is not None
            except (AttributeError, TypeError):
                pass
        if education_reservation and not uncertain and not _cancel_education_reservation(
            education_provider, education_reservation,
            **({'failure_notes': str(message)} if terminal_failure else {})
        ):
            try:
                before_start.clean_no_start = False
            except (AttributeError, TypeError):
                pass
            message += "; Education reservation requires explicit reconciliation"
        refusal = getattr(before_start, "refusal", None)
        if isinstance(getattr(refusal, "detail", None), PowerWait) and before_start.clean_no_start:
            _ws(job_id, "busy", str(refusal.detail))
            return False, refusal.detail
        _ws(job_id, "busy" if getattr(refusal, 'code', None) == 'printer_busy' else "failed", message)
        if refusal is not None:
            log.warning("Post-upload gate refused job_id=%s printer_id=%s code=%s detail=%s",
                        job_id, printer_id, refusal.code, refusal.detail)
            _notify_start_outcome(job, "adapter_unknown" if uncertain else "adapter_rejected", gate_refusal=refusal, message=message)
        elif uncertain and message == H3C_REPLY_DISCONNECTED:
            _notify_start_outcome(job, "adapter_unknown", message=message)
        else:
            _notify_start_outcome(job, "adapter_unknown" if uncertain else "adapter_rejected")
        return False, message

    if education_reservation:
        confirmation = _confirm_education_dispatch(
            education_provider, education_reservation
        )
        if not confirmation.get("transitioned"):
            message = (
                "Printer accepted the print, but Education authority confirmation failed; "
                "physical action requires reconciliation"
            )
            _ws(job_id, "failed", message)
            _notify_start_outcome(job, "confirmation_failed")
            return False, message
    else:
        # No database lock is held during transport. Revalidate after acceptance
        # so a delayed acknowledgment cannot reopen a completed/cancelled job.
        try:
            from datetime import datetime, timezone
            from core.db import engine
            from core.order_production import reconcile_job_write
            from sqlalchemy import text as _text
            from sqlalchemy.orm import Session
            from modules.jobs.services import Expr, lock_booking_printer, power_circuits, transition_job
            reconciliation_message = None
            with engine.begin() as conn, Session(bind=conn) as booking_db:
                parents = power_circuits.prepare_booking(conn, job_id, [printer_id])
                lock_booking_printer(booking_db, printer_id)
                transitioned = transition_job(conn, job_id, "printing", "dispatch",
                    extra_fields={"actual_start": Expr("COALESCE(actual_start, :now)",
                        now=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))},
                    where="printer_id = :pid", params={"pid": printer_id}) or None
                reconcile_job_write(conn, parents)
                if transitioned is None:
                    current = conn.execute(_text("SELECT status,printer_id FROM jobs WHERE id=:id"),
                                           {"id":job_id}).first()
                    if current and current[0] == 'completed' and current[1] == printer_id:
                        return True, "Printer accepted the print; newer completed state preserved"
                    message = "Printer accepted the print, but the job changed; physical action requires reconciliation"
                    _ws(job_id, "failed", message)
                    reconciliation_message = message
            if reconciliation_message is not None:
                _notify_start_outcome(job, "confirmation_failed")
                return False, reconciliation_message
        except Exception:
            # Do not expose SQL parameters or credentials in an adapter error.
            log.warning("[dispatch] Accepted print requires database reconciliation for job %s", job_id)
            message = "Printer accepted the print, but recording its state failed; physical action requires reconciliation"
            _ws(job_id, "failed", message)
            _notify_start_outcome(job, "confirmation_failed")
            return False, message

    _ws(job_id, "dispatched", f"'{job['item_name']}' sent to printer successfully")
    log.info(f"[dispatch] Job {job_id} dispatched successfully ({api_type})")
    from modules.printers.dispatch_support import is_kobra_s1
    # An S1 start is published, not confirmed, and its auto_refill warning must be seen.
    return True, message if is_kobra_s1(creds) else "Print started"


def attempt_dispatch(printer_id: int, *, after_plate_clear=False, replay=False, idle_start=False):
    """Try to dispatch the next scheduled job to this printer.

    Called automatically when the printer transitions to idle after a print.
    Returns False while the idle transition is deferred for replay.
    """
    from core import pending_print_ends
    if pending_print_ends.start_pending(printer_id):
        return False
    from core.scheduler_settings import auto_dispatch_enabled

    def defer_unreadable(error):
        log.warning("Could not read automatic sending setting (%s)", error)
        if not replay and not idle_start:
            from modules.printers.quiet_dispatch import save_marker
            save_marker(printer_id, after_plate_clear=after_plate_clear, only_if_absent=True)
        return False

    try:
        enabled = auto_dispatch_enabled()
    except Exception as exc:
        return defer_unreadable(type(exc).__name__)
    if not enabled:
        log.debug(f"[dispatch] AUTO_DISPATCH disabled — skipping printer {printer_id}")
        return

    from modules.printers.dispatch_support import automatic_dispatch_unsupported_reason
    from modules.printers.plug_wake import Waking
    printer_info = _get_printer_info(printer_id)
    wait_for_plate = (printer_info or {}).get("wait_for_plate_clear")
    if after_plate_clear:
        if not (printer_info or {}).get("is_active"):
            return
        if idle_start and not wait_for_plate:
            return
        if not wait_for_plate and not replay:
            # A late confirmation task must leave the saved transition for idle replay.
            return False
        # Replay as an ordinary idle transition if the operator disabled the gate.
        after_plate_clear = bool(wait_for_plate)
    if automatic_dispatch_unsupported_reason(printer_info):
        return

    from modules.jobs.services import not_before
    cutoff = not_before.now_utc()

    candidates = _scheduled_candidates(printer_id)
    for index, job in enumerate(candidates):
        if _is_quiet_hours_now(printer_id=None if idle_start else printer_id, after_plate_clear=after_plate_clear):
            log.info(f"[dispatch] Auto-dispatch paused during quiet hours for printer {printer_id}")
            return False

        if wait_for_plate:
            from core.db import engine
            from modules.printers.plate_clear import automatic_plate_wait
            with engine.connect() as conn:
                waiting = automatic_plate_wait(conn, printer_id)
            if waiting and idle_start:
                return
            if waiting:
                from modules.printers.quiet_dispatch import save_marker
                save_marker(printer_id, after_plate_clear=after_plate_clear)
                return False

        log.info(f"[dispatch] Auto-dispatch: printer {printer_id} → job {job['id']} ('{job['item_name']}')")
        from modules.printers.idle_start import IdleAttempt
        attempt = IdleAttempt() if idle_start else None
        token = _automatic.set(attempt or ("plate_clear" if after_plate_clear else "idle"))
        error_token = _sending_error.set(None)
        try:
            success, msg = dispatch_job(printer_id, job["id"])
            if error := _sending_error.get():
                return defer_unreadable(error)
        finally:
            _sending_error.reset(error_token)
            _automatic.reset(token)
        if isinstance(msg, Waking):
            from modules.printers.quiet_dispatch import save_marker
            save_marker(printer_id, after_plate_clear=after_plate_clear, idle_start=idle_start,
                        waking_job=job["id"], waking_plug=msg.plug)
            return False
        if isinstance(msg, PowerWait) or msg == DATABASE_BUSY:
            if not idle_start:  # Booking retries already have a marker with stricter checks.
                from modules.printers.quiet_dispatch import save_marker
                save_marker(printer_id, after_plate_clear=after_plate_clear, only_if_absent=msg == DATABASE_BUSY)
            return False
        if attempt and attempt.reason:
            # A failed printer check applies to every candidate, including
            # generic work behind the Education head.
            return False if attempt.reason == "quiet_hours" else None
        if isinstance(msg, StaggeredStart):
            return False
        if success:
            log.info(f"[dispatch] Auto-dispatch succeeded: {msg}")
            return
        log.warning(f"[dispatch] Auto-dispatch failed: {msg}")
        if msg is PrintFileProblem.MISSING:
            continue
        # Only the Education head is eligible. Its normal fallback is generic work.
        if (msg is PrintFileProblem.UNREADABLE or job.get('education_submission_id') is None
                or index + 1 == len(candidates)):
            return

    # With no due work left, keep the normal retry for a future start or reservation.
    if _scheduled_candidates(printer_id, deferred=True, now=cutoff):
        if not idle_start:  # Keep the original booking marker and its stricter checks.
            from modules.printers.quiet_dispatch import save_marker
            save_marker(printer_id, after_plate_clear=after_plate_clear)
        return False


from modules.printers.dispatch_loading import (_get_printer_info, _get_next_scheduled_job, _scheduled_candidates,
                                               _is_quiet_hours_now, _load_job)

from modules.printers.dispatch_education import (_reconcile_education_denial, _authorize_education_hardware_action, _reserve_education_hardware_action, _cancel_education_reservation, _confirm_education_dispatch)


def stage_dispatch(printer_id, job_id, *, audit_actor=None):
    """Sanctioned route entry; same dispatch authority, acknowledged at durable claim."""
    from modules.printers.dispatch_background import stage
    return stage(printer_id, job_id, audit_actor=audit_actor)


def read_dispatch_progress(db, token, job_id):
    """Read-only attempt details; caller must enforce job and printer visibility."""
    from modules.printers.dispatch_background import progress_key, result_key, active
    from modules.printers.start_next import load
    from sqlalchemy import text
    running = active(token)
    # Read progress last so an accepted claim includes the warnings already saved by its gate.
    claim_state = db.execute(text('SELECT state FROM printer_dispatch_claims WHERE token=:token AND job_id=:job'),
                             {'token': token, 'job': job_id}).scalar_one_or_none()
    record = load(db, progress_key(token)) or load(db, result_key(job_id))
    if not record or record['attempt_id'] != token:
        return None
    if claim_state and (claim_state != 'adapter_entered' or not running):
        record['phase'] = {'preparing': 'preparing' if running else 'needs_reconciliation',
            'adapter_entered': 'needs_reconciliation', 'accepted': 'start_accepted',
            'uncertain': 'needs_reconciliation'}[claim_state]
    elif not claim_state and not running and record['phase'] not in ('start_accepted', 'refused', 'needs_reconciliation'):
        record['phase'] = 'unconfirmed'
    from modules.printers.services import s1_start_facts
    facts = s1_start_facts(db, token, job_id=job_id)
    if facts is not None:
        record['s1_start'] = facts
    return record
