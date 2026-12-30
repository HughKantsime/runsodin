"""Public archive services for printer-monitor callers.

Implementations remain within this module. Callers retain transaction ownership.
"""
from .attempt_accounting import ams_measurement_slots, capture_attempt_spools, resolve_attempt_material_plan
from .ownership import (freeze_running_link, job_waits_for_print_measurement, linked_print_measurement,
                        manual_estimate_without_file_owner, printer_only_attempt, printer_only_attempt_reason, printer_only_context)
from .access import archive_visibility, assert_archive_access
from .settlement_data import settlement_actors
from .timelapse_archive_storage import SameDisk

__all__ = ["freeze_running_link", "job_waits_for_print_measurement", "linked_print_measurement",
           "printer_only_attempt", "printer_only_attempt_reason", "printer_only_context", "manual_estimate_without_file_owner",
           "ams_measurement_slots", "capture_attempt_spools", "resolve_attempt_material_plan", "assert_archive_access", "archive_visibility", "settlement_actors"]


def create_print_archive(*args, **kwargs):
    from .archive import create_print_archive as create
    return create(*args, **kwargs)


def retry_filament_deliveries():
    from .archive import _deliver_outbox_in_background
    _deliver_outbox_in_background(include_legacy=False)


def start_filament_sweeper(interval=60):
    import logging
    from threading import Thread
    from .archive import _delivery_stop, deliver_filament_outbox, recover_stale_outbox_claims

    def sweep():
        while not _delivery_stop.wait(interval):
            try:
                recover_stale_outbox_claims(include_legacy=False)
                deliver_filament_outbox(stop_event=_delivery_stop, include_legacy=False)
            except Exception:
                logging.getLogger(__name__).exception("Spoolman delivery sweep failed")

    worker = Thread(target=sweep, daemon=True, name="spoolman-sweeper")
    worker.start()

    def stop():
        _delivery_stop.set()
        worker.join(timeout=0.5)

    return stop


def timelapse_frame_storage(db, root):
    from .timelapse_frame_storage import frame_storage
    return frame_storage(db, root)


def archive_status(db, root):
    from .timelapse_archive import status
    return status(db, root)


def configure_archive(db, root, enabled, days, *, same_disk=False, remove_original=False):
    from .timelapse_archive import configure
    configure(db, root, enabled, days, same_disk=same_disk, remove_original=remove_original)


def unlisted_archive_files(db, root):
    from .timelapse_archive import unlisted
    return unlisted(db, root)


def restore_timelapse(engine, root, tid, evidence, nonce):
    from .timelapse_original import bring_back
    return bring_back(engine, root, tid, evidence, nonce)


def timelapse_poster_fields(items):
    from .timelapse_posters import poster_versions, poster_fields
    versions = poster_versions()
    return {item.id: poster_fields(item, versions) for item in items}


def read_timelapse_poster(db, tid, current_user, expected):
    from fastapi import HTTPException
    from core.timelapse_access import assert_timelapse_access
    from .models import Timelapse
    from .timelapse_posters import read_poster
    row = db.get(Timelapse, tid)
    if row is None:
        raise HTTPException(404, 'Timelapse not found')
    assert_timelapse_access(db, row, current_user)
    return read_poster(row, expected)


def timelapse_archive_badges(db, items):
    from .timelapse_archive import badges
    return badges(db, items)


def confirm_recording_folder(engine, root, evidence, tid, version):
    from .timelapse_removal import confirm_folder
    return confirm_folder(engine, root, evidence, tid, version)


def recording_removal_notices(db):
    from .timelapse_removal import removal_notices
    return removal_notices(db)


def retryable_videos(db, items):
    from .timelapse_retry import retryable_videos as eligible
    return eligible(db, items)


def retry_video(db, root, tid, evidence, public_fields):
    from .timelapse_retry import retry_video as retry
    return retry(db, root, tid, evidence, public_fields)
