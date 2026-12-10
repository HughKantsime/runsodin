"""Build a fresh queued copy after repeat permissions and mapping validation."""
from typing import NamedTuple, Optional

from modules.jobs.models import Job


class RepeatTarget(NamedTuple):
    printer_id: Optional[int]
    target_type: Optional[str]
    target_filter: Optional[str]
    unpin_reason: Optional[str]
    printer_cleared: bool = False


def resolve_repeat_target(db, actor, original) -> RepeatTarget:
    """Resolve the repeated job's printer target through the shared move/create rule.

    A bound print file cannot be unpinned, so an inactive or out-of-limit bound
    printer refuses with 409. Otherwise an inactive, deleted, unavailable, or
    out-of-limit printer is cleared so the scheduler places the copy instead.
    """
    from fastapi import HTTPException
    from core.print_file_binding import job_file_id, target_printer
    from modules.jobs.pinning import (
        ISSUE_DELETED, ISSUE_INVALID, can_operate_move_printer,
        move_destination_refusal, parse_target, pin_columns,
    )
    from modules.printers.models import Printer

    target_type = original.target_type or "specific"
    target_filter = original.target_filter
    pin, pin_problem = parse_target(target_type, target_filter)
    source_printer_id = pin if pin is not None else original.printer_id
    bound = target_printer(db, job_file_id(db, original.model_id, original.print_file_id))

    def _cleared(reason):
        if target_type == "specific":
            cols = pin_columns(None)
            if pin is None and pin_problem is None:
                reason = None  # Dropping a printer preference does not remove a pin.
            return RepeatTarget(None, cols["target_type"], cols["target_filter"], reason, printer_cleared=True)
        return RepeatTarget(None, target_type, target_filter, reason, printer_cleared=True)

    if pin_problem == ISSUE_DELETED:
        reason = "The original job's pinned printer was deleted"
        if bound is not None:
            raise HTTPException(409, reason)
        return _cleared(reason)

    if source_printer_id is None:
        if pin_problem == ISSUE_INVALID:
            cols = pin_columns(None)
            return RepeatTarget(None, cols["target_type"], cols["target_filter"], None)
        return RepeatTarget(None, original.target_type, original.target_filter, None)

    printer = db.get(Printer, source_printer_id)
    if not can_operate_move_printer(actor, printer):
        if bound is not None:
            raise HTTPException(404, "Printer not found")
        return _cleared("The original job's printer is no longer available")

    refusal = move_destination_refusal(original, printer)
    if refusal is not None:
        if bound is not None:
            raise HTTPException(409, refusal)
        return _cleared(refusal)

    kept_printer_id = pin if (pin is not None and original.printer_id is not None) else original.printer_id
    return RepeatTarget(kept_printer_id, original.target_type, original.target_filter, None)


def repeat_response(original_job_id, new_job, unpin_reason=None):
    result = {
        "success": True,
        "message": (
            "Job repeated without a printer pin; the scheduler will place it."
            if unpin_reason else "Job cloned successfully"
        ),
        "original_job_id": original_job_id,
        "new_job_id": new_job.id,
        "held_for_planned_load": bool(new_job.hold),
    }
    if unpin_reason:
        result["unpinned"] = True
        result["unpinned_reason"] = unpin_reason
    return result


def verify_repeat_file(expected_hash, payload):
    from fastapi import HTTPException
    from core.print_payload_snapshot import PayloadUnavailable, check_payload_readable, hash_regular_payload
    if payload.blob_state != "present" or not payload.stored_path:
        raise HTTPException(409, "The original print file is no longer available.")
    try:
        if expected_hash is None:
            check_payload_readable(payload.stored_path)
            return
        actual = hash_regular_payload(payload.stored_path)
    except PayloadUnavailable:
        raise HTTPException(409, "The original print file could not be read.") from None
    if actual != expected_hash:
        raise HTTPException(409, "The original print file has changed. Queue the file from the library instead.")


def build_repeated_job(original, actor, mapping, held_for_planned_load, target=None):
    printer_id = original.printer_id if target is None else target.printer_id
    target_type = original.target_type if target is None else target.target_type
    target_filter = original.target_filter if target is None else target.target_filter
    return Job(
        model_id=original.model_id,
        print_file_id=original.print_file_id,
        payload_sha256=original.payload_sha256,
        plate_index=original.plate_index,
        ams_mapping=mapping,
        hold=held_for_planned_load,
        charged_to_org_id=original.charged_to_org_id,
        charged_to_user_id=actor.get("id"),
        submitted_by=actor.get("id"),
        item_name=original.item_name,
        quantity=original.quantity,
        status="pending",
        priority=original.effective_priority,
        printer_id=printer_id,
        target_type=target_type,
        target_filter=target_filter,
        duration_hours=original.duration_hours,
        colors_required=original.colors_required,
        filament_type=original.filament_type,
        notes=f"Repeat of job #{original.id}" + (f" - {original.notes}" if original.notes else ""),
        estimated_cost=original.estimated_cost,
        suggested_price=original.suggested_price,
        quantity_on_bed=original.quantity_on_bed,
    )
