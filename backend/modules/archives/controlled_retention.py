"""Bounded periodic retirement through the existing sealed lifetime engine."""
import logging
from sqlalchemy import select
from sqlalchemy.orm import Session
from core.controlled_retention import expired, preview_acknowledged
from core.timelapse_publication_recovery import leftovers
from .models import Timelapse
from .timelapse_recovery import attention_changed, leftover, record
from core.timelapse_removal_facts import REMOVAL_NOTICES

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
            if attention:
                saved = db.execute(pending.where(leftovers.c.version_nonce == nonce)).mappings().all()
                if any(row['reason'] in REMOVAL_NOTICES for row in saved) or not attention_changed(root, saved):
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
                reason = _pause_unverified(db, root, identifier, nonce, error)
                log_audit(db, 'controlled_part.purge_refused', 'timelapse', identifier, {'reason': reason})
                db.commit()
            log.warning('Controlled timelapse %s retirement unavailable', identifier)
        finally:
            evidence.scope.clear()
    return complete


def _pause_unverified(db, root, identifier, nonce, error):
    """A persistent attention row keeps a refused recording out of the next batch."""
    from core.timelapse_manifest import _root, ManifestUnavailable
    from core.timelapse_publication_schema import versions, lifetimes
    from .timelapse_removal import _active, _matches, _storage
    from core.timelapse_media_lock import acquire_media_guard, MediaGuardUnavailable
    reason = getattr(error, 'reason', 'retirement_unavailable')
    if reason not in ('object_changed', 'ownership_changed', 'phase_uncertain', 'writer_active'):
        return reason
    media = db.scalar(select(Timelapse).where(Timelapse.id == identifier,
                      Timelapse.ownership_operation_id == nonce).with_for_update())
    if not media or db.scalar(select(leftovers.c.id).where(leftovers.c.state == 'attention',
                                                          leftovers.c.version_nonce == nonce)):
        return reason
    life = db.execute(select(lifetimes).join(versions, versions.c.lifetime_nonce == lifetimes.c.lifetime_nonce)
                      .where(versions.c.version_nonce == nonce)).mappings().one_or_none()
    if not life:
        if not media.retirement_operation_id:
            return reason
        notice = 'removal_interrupted'
    else:
        try:
            with _root(root) as (_, identity), acquire_media_guard(root, identifier, create=False) as guard:
                active = _active(db, life)
                moved = life['root_inode'] != identity.inode
                permissions = all(life['root_' + k] == getattr(identity, k) for k in ('uid', 'gid', 'mode'))
                valid = _matches(active, _storage(life, guard, identity))
        except MediaGuardUnavailable:
            return reason  # A busy guard is transient.
        except (OSError, ManifestUnavailable):
            notice = 'removal_unverified'
        else:
            if not moved and not active and permissions:
                return reason
            if media.retirement_operation_id:
                notice = 'removal_interrupted'
            elif valid or not permissions or media.status != 'ready':
                notice = 'removal_unverified'
            else:
                notice = 'folder_changed'
    record(db, 'attention', [leftover(media.filename, None, notice)], identifier, nonce)
    return notice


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
