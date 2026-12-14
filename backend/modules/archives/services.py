"""Public archive services for printer-monitor callers.

Implementations remain within this module. Callers retain transaction ownership.
"""
from .attempt_accounting import capture_attempt_spools
from .ownership import (freeze_running_link, job_waits_for_print_measurement, linked_print_measurement,
                        manual_estimate_without_file_owner, printer_only_attempt, printer_only_attempt_reason, printer_only_context)
from .access import archive_visibility, assert_archive_access

__all__ = ["freeze_running_link", "job_waits_for_print_measurement", "linked_print_measurement",
           "printer_only_attempt", "printer_only_attempt_reason", "printer_only_context", "manual_estimate_without_file_owner",
           "capture_attempt_spools", "assert_archive_access", "archive_visibility"]


def create_print_archive(*args, **kwargs):
    from .archive import create_print_archive as create
    return create(*args, **kwargs)


def timelapse_frame_storage(db, root):
    from .timelapse_frame_storage import frame_storage
    return frame_storage(db, root)
