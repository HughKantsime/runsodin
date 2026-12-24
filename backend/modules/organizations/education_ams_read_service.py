"""Request-bound teacher report acquisition. No print or approval command."""
import asyncio
import logging
from core.db import SessionLocal
from core.errors import ErrorCode,OdinError
from modules.organizations.education_ams_request_auth import reauthenticate_teacher_request
from modules.organizations.education_ams_teacher_authority import lock_teacher_ams_context
from modules.printers.services import AMSMaterialUnavailable,begin_ams_read,acquire_ams_report,persist_ams_report,retire_ams_read


logger = logging.getLogger(__name__)

# These ODIN exceptions have fixed diagnostics. An arbitrary exception detail
# (including an OdinError intended for a particular caller) may contain input.
_SAFE_AMS_MESSAGES = {
    'Education read authorization unavailable',
    'Education read context unavailable; rollback required',
    'Fresh printer evidence runtime unavailable',
    'Shared printers cannot be configured this way',
    'Fresh printer configuration unavailable',
    'AMS read transition unavailable; rollback required',
    'AMS report freeze unavailable',
    'AMS report persistence unavailable; rollback required',
}


async def acquire_teacher_ams_report(request,*,principal,submission_id,body):
    operation=None;network_task=None;commit_attempted=False
    step = 'reauthenticate'
    try:
        with SessionLocal() as db:
            current=await reauthenticate_teacher_request(request,expected_principal=principal,db=db)
            step = 'lock'
            context=lock_teacher_ams_context(db,principal=current,submission_id=submission_id,
                printer_id=body.printer_id,revision=body.revision)
            step = 'begin'
            operation=begin_ams_read(db,printer_id=body.printer_id,expected_org_id=context.org_id)
            step = 'commit'
            commit_attempted=True
            db.commit()
            commit_attempted=False
        # No caller session/transaction survives DNS, MQTT or worker cleanup.
        step = 'read'
        network_task=asyncio.create_task(asyncio.to_thread(acquire_ams_report,operation,
                                                        selected_slots=body.selected_slots))
        result=await asyncio.shield(network_task)
        step = 'reauthenticate'
        with SessionLocal() as db:
            current=await reauthenticate_teacher_request(request,expected_principal=principal,db=db)
            step = 'relock'
            after=lock_teacher_ams_context(db,principal=current,submission_id=submission_id,
                printer_id=body.printer_id,revision=body.revision)
            if after!=context:raise ValueError()
            step = 'persist'
            response=persist_ams_report(db,operation=operation,result=result,selected_slots=body.selected_slots)
            step = 'commit'
            commit_attempted=True
            db.commit()
        return response
    except BaseException as error:
        # A cancelled request waits for the bounded owned read to finish/reap.
        # Its late result never enters persistence. Repeated cancellation must
        # not abandon the owned thread while it is cleaning up its worker.
        if network_task is not None:
            while not network_task.done():
                try:await asyncio.shield(network_task)
                except asyncio.CancelledError:continue
                except Exception:break
            try:network_task.result()
            except BaseException:pass
        if operation is not None:
            try:
                with SessionLocal() as cleanup:
                    retire_ams_read(cleanup,operation=operation)
                    cleanup.commit()
            except Exception:pass
        if not isinstance(error,Exception):raise
        error_type = type(error)
        detail = ''
        if (error_type.__module__.startswith(('core.', 'modules.'))
                and len(error.args) == 1 and type(error.args[0]) is str
                and error.args[0] in _SAFE_AMS_MESSAGES):
            detail = f' ({error.args[0]})'
        logger.warning('Classroom AMS check refused at %s: %s%s', step, error_type.__name__, detail)
        if commit_attempted:
            raise OdinError(ErrorCode.resource_conflict,'AMS read result is unconfirmed. Refresh before using it.',
                status=503,extra={'reason':'ams_read_unconfirmed'}) from None
        if step == 'persist' and error_type is AMSMaterialUnavailable:
            message = ' '.join(
                f'Slot {slot} is empty.' if state == 'explicit_empty' else
                f"Slot {slot} reports a material ODIN cannot verify for Education (reported: {label or 'unreadable'})."
                for slot, state, label in error.slots
            ) + ' Load a supported material or pick another slot.'
        else:
            slots = ', '.join(map(str, body.selected_slots))
            noun = 'slot' if len(body.selected_slots) == 1 else 'slots'
            message = f'ODIN could not verify AMS {noun} {slots}. Refresh and try again.'
        raise OdinError(ErrorCode.resource_conflict,message,
                        status=409,extra={'reason':'ams_read_unavailable'}) from None
