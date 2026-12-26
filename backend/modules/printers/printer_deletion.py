"""Printer deletion and owner notifications, shared by the CRUD route."""
import json
from fastapi import HTTPException
from fastapi.responses import Response
from sqlalchemy import JSON, text, bindparam
from core.rbac import require_org_write
from core.dependencies import log_audit
from modules.printers.models import Printer
from modules.printers.services import RETIRED_PRINTER_ID_KEY


def _clear_printer_config(db, printer_id):
    from core import dispatch_recovery_identity, monitor_observations, printer_camera_health, printer_display_facts, printer_live_values, restart_questions
    from modules.printers.quiet_dispatch import deferred_key

    dispatch_recovery_identity.clear(db, printer_id)
    restart_questions.clear(db, printer_id)
    keys = [printer_camera_health.cache_key(printer_id), printer_live_values.cache_key(printer_id), monitor_observations.cache_key(printer_id),
            printer_display_facts.cache_key(printer_id), deferred_key(printer_id),
            f'printer.first_layer_fired.{printer_id}',
            f'pause_episode:{printer_id}', f'pause_reminder:{printer_id}',
            f'printer.native_detection_codes.{printer_id}', f'vision_training_printer_{printer_id}',
            f'printer.rack_feed_check.{printer_id}']
    # Each AMS unit has its own key under this printer's dotted prefix.
    zone_prefix = f'ams.zone.{printer_id}.'
    keys.extend(db.scalars(text("SELECT key FROM system_config WHERE substr(key,1,length(:prefix))=:prefix"),
                           {"prefix": zone_prefix}))
    db.execute(text("DELETE FROM system_config WHERE key=:key"), [{"key": key} for key in keys])


def delete_printer(db, printer_id, current_user):
    # Take the write lock before reading the name or audience. SQLite SELECT
    # does not acquire a writer lock, even with SQLAlchemy's with_for_update.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("UPDATE printers SET id=id WHERE id=:id"), {"id": printer_id})
    printer = db.query(Printer).filter(Printer.id == printer_id).with_for_update().populate_existing().first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    require_org_write(current_user, printer.org_id, "printer")

    from core.registry import registry
    education_policy = registry.get_provider("EducationPolicyProvider")
    if education_policy is None:
        raise HTTPException(status_code=503, detail="Education policy unavailable")
    education_policy.assert_printer_tenant_change_or_delete_allowed(db, printer_id)
    from modules.organizations.services import scope_loss_warnings
    training_warnings = scope_loss_warnings(db, org_id=printer.org_id, removed_printer_ids={printer_id})
    from modules.printers.slot_feed_policy import refuse_delete_while_flagged
    refuse_delete_while_flagged(db, printer_id)
    printer_name = printer.name
    # Jobs pinned to this printer must not silently follow a reused id: mark
    # their pin deleted (they wait for a new choice) and tell their owners.
    from modules.jobs.services import clear_pins_for_deleted_printer
    from core.base import AlertType, AlertSeverity
    from modules.notifications.alert_dispatcher import stage_alert, deliver_staged_alert
    pins = clear_pins_for_deleted_printer(db, printer_id)
    live_jobs = pins.live
    # One alert per owner of a still-schedulable job (not per job), in bounded chunks.
    owners = {}
    for start in range(0, len(live_jobs), 500):
        for row in db.execute(text("SELECT id,charged_to_user_id,submitted_by FROM jobs WHERE id IN :ids")
                              .bindparams(bindparam("ids", expanding=True)), {"ids": live_jobs[start:start + 500]}).all():
            owner = row[1] or row[2]
            if owner is not None:
                owners.setdefault(owner, []).append(row[0])
    plans = []
    for owner, job_ids in sorted(owners.items()):
        count = len(job_ids)
        plan = stage_alert(db, AlertType.QUEUE_SKIPPED,
            AlertSeverity.WARNING, f"Pinned printer deleted: {printer_name}",
            f"{printer_name} was deleted. {count} queued job{'s' if count != 1 else ''} pinned to it "
            f"wait for a new printer choice.",
            job_id=job_ids[0],  # scopes the alert to this owner's job audience
            metadata={"reason": "pinned_printer_deleted", "job_ids": job_ids[:50], "job_count": count},
            target_user_ids=[owner])
        if plan is not None:
            plans.append(plan)
    _clear_printer_config(db, printer_id)
    from modules.system.services import remove_deleted_printer_target
    # The parent lock also prevents a concurrent print assignment from
    # slipping between the audience snapshot and the delete.
    kept = db.execute(text(
        "UPDATE print_jobs SET printer_name=COALESCE(printer_name,:name), "
        "deleted_printer_org_id=:org, deleted_printer_public=:public WHERE printer_id=:id"
    ), {"name": printer_name, "org": printer.org_id, "public": printer.org_id is None or bool(printer.shared),
        "id": printer_id}).rowcount
    # Archives also include imported prints with no physical print record.
    db.execute(text("UPDATE print_archives SET printer_id=NULL, deleted_printer_name=COALESCE("
                    "(SELECT pj.printer_name FROM print_jobs pj WHERE pj.id=print_archives.print_job_id "
                    "AND pj.printer_id=:id), :name) WHERE printer_id=:id"), {"id": printer_id, "name": printer_name})
    from modules.notifications.services import detach_group_outages
    detach_group_outages(db, printer_id)
    db.delete(printer)
    db.flush()
    db.execute(text(
        "INSERT INTO system_config (key, value) VALUES (:key, :value) "
        "ON CONFLICT (key) DO UPDATE SET value=excluded.value "
        "WHERE CAST(CAST(system_config.value AS TEXT) AS BIGINT) < :id"
    ).bindparams(bindparam("value", type_=JSON)), {"key": RETIRED_PRINTER_ID_KEY, "value": printer_id, "id": printer_id})
    remove_deleted_printer_target(db, printer_id)
    log_audit(db, "printer.deleted", "printer", printer_id,
              {"name": printer_name, "history_rows_kept": kept, "pinned_job_count": len(pins.marked), "queued_pinned_jobs": live_jobs[:200]})
    db.commit()
    from modules.printers.mqtt_energy import settings_changed
    settings_changed()
    for plan in plans:
        deliver_staged_alert(db, plan)
    headers = {'X-ODIN-Training-Warnings': json.dumps(training_warnings)} if training_warnings else {}
    return Response(status_code=204, headers=headers)
