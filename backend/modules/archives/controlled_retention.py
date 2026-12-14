"""Bounded periodic retirement through the existing sealed lifetime engine."""
import logging
from sqlalchemy import select
from sqlalchemy.orm import Session
from core.controlled_retention import expired, preview_acknowledged
from core.timelapse_publication_recovery import leftovers
from .models import Timelapse
from .timelapse_recovery import attention_changed

log = logging.getLogger('odin.controlled_retention')


def purge_due(engine, root, *, limit=25):
    from modules.archives.timelapse_action_authority import controlled_retention_evidence
    from modules.archives.timelapse_lifetime_prepare import prepare_request_lifetime_retirement
    from modules.archives.timelapse_lifetime_action import retire_sealed_lifetime
    from core.timelapse_request_budget import VerificationBudget
    with Session(engine) as db:
        pending = select(leftovers).where(leftovers.c.state == 'attention')
        flagged = pending.where(leftovers.c.version_nonce == Timelapse.ownership_operation_id).exists()
        rows = db.execute(select(Timelapse.id, Timelapse.ownership_operation_id, flagged)
                          .where(Timelapse.status.in_(('ready', 'failed', 'deleting')))
                          .order_by(Timelapse.created_at, Timelapse.id)).all()
        due = []
        for identifier, nonce, attention in rows:
            if len(due) >= limit:
                break
            if not expired(db, identifier) or not preview_acknowledged(db, identifier):
                continue
            if attention and not attention_changed(root, db.execute(
                    pending.where(leftovers.c.version_nonce == nonce)).mappings()):
                continue
            due.append((identifier, nonce))
    complete = 0
    for identifier, nonce in due:
        if nonce is None:
            from modules.archives.controlled_legacy_retention import purge_legacy
            try:
                complete += int(purge_legacy(engine, root, identifier))
            except Exception:
                log.warning('Controlled legacy timelapse %s retirement unavailable', identifier)
            continue
        evidence = controlled_retention_evidence(engine, identifier, nonce)
        try:
            budget = VerificationBudget()
            prepare_request_lifetime_retirement(engine, root, identifier, evidence,
                                                expected_nonce=nonce, budget=budget)
            retire_sealed_lifetime(engine, root, identifier, evidence, expected_nonce=nonce, budget=budget)
            complete += 1
        except Exception as error:
            # The existing journal retains interrupted plans for the next pass.
            from core.audit import log_audit
            with Session(engine) as db:
                log_audit(db, 'controlled_part.purge_refused', 'timelapse', identifier,
                          {'reason': getattr(error, 'reason', 'retirement_unavailable')})
                db.commit()
            log.warning('Controlled timelapse %s retirement unavailable', identifier)
        finally:
            evidence.scope.clear()
    return complete


def retention_loop(engine, root, stop):
    """Independent worker; failed passes still wait for the next bounded tick."""
    while not stop.is_set():
        try:
            purge_due(engine, root)
        except Exception:
            log.exception('Controlled retention pass failed')
        stop.wait(300)


def start_worker(engine, root):
    import threading
    stop = threading.Event()
    worker = threading.Thread(target=retention_loop, args=(engine, root, stop), daemon=True, name='controlled-retention')
    worker.start()
    return stop
