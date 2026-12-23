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
    from modules.archives.timelapse_posters import remove_poster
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
                notices = [r for r in saved if r['reason'] in REMOVAL_NOTICES]
                other = [r for r in saved if r['reason'] not in REMOVAL_NOTICES]
                if _waiting_for_folder(db, root, identifier, nonce, notices, other):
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
            remove_poster(nonce)
            complete += 1
        except Exception as error:
            # The existing journal retains interrupted plans for the next pass.
            from core.audit import log_audit
            with Session(engine) as db:
                reason = _pause_unverified(db, root, identifier, nonce, error)
                if reason is None:
                    continue
                log_audit(db, 'controlled_part.purge_refused', 'timelapse', identifier, {'reason': reason})
                db.commit()
            log.warning('Controlled timelapse %s retirement unavailable', identifier)
        finally:
            evidence.scope.clear()
    return complete


def _life(db, nonce):
    from core.timelapse_publication_schema import versions, lifetimes
    return db.execute(select(lifetimes).join(versions, versions.c.lifetime_nonce == lifetimes.c.lifetime_nonce)
                      .where(versions.c.version_nonce == nonce)).mappings().one_or_none()


def _waiting_for_folder(db, root, identifier, nonce, notices, other):
    """A previous mount can return while an administrator's notice is displayed."""
    from core.timelapse_manifest import _root, ManifestUnavailable
    from core.timelapse_media_lock import acquire_media_guard, MediaGuardUnavailable
    from .timelapse_removal import _active, matches_copy, original_root
    waiting = any(row['reason'] == 'folder_changed' for row in notices)
    unchanged = bool(other) and not attention_changed(root, other)
    if not waiting and not unchanged:
        return False
    life = _life(db, nonce)
    if not life:
        return waiting or unchanged
    active = _active(db, life)
    if not waiting and not active:
        return unchanged
    try:
        with _root(root) as (_, identity):
            copied = False
            if active:
                with acquire_media_guard(root, identifier, create=False) as guard:
                    copied = matches_copy(active, life, guard, identity)
            if not copied and not original_root(life, identity):
                return waiting or unchanged
    except (ManifestUnavailable, MediaGuardUnavailable, OSError):
        return waiting or unchanged
    if waiting:
        db.execute(leftovers.delete().where(leftovers.c.version_nonce == nonce, leftovers.c.state == 'attention',
                                            leftovers.c.reason == 'folder_changed'))
        db.commit()
    # A matching confirmation makes even an unchanged inode conflict retryable.
    return unchanged and not copied


def _pause_unverified(db, root, identifier, nonce, error):
    """Report a mismatch once. Only a moved folder needs administrator action."""
    from core.timelapse_manifest import _root, ManifestUnavailable
    from .timelapse_removal import _active, matches_copy, original_root
    from core.timelapse_media_lock import acquire_media_guard, MediaGuardUnavailable
    reason = getattr(error, 'reason', 'retirement_unavailable')
    if reason not in ('object_changed', 'ownership_changed', 'removal_unverified', 'removal_interrupted'):
        return reason
    media = db.scalar(select(Timelapse).where(Timelapse.id == identifier,
                      Timelapse.ownership_operation_id == nonce).with_for_update())
    pending = (leftovers.c.state == 'attention') & (leftovers.c.version_nonce == nonce)
    saved = set(db.scalars(select(leftovers.c.reason).where(pending)))
    if not media or saved.difference(REMOVAL_NOTICES):
        return reason
    life = _life(db, nonce)
    if not life:
        return reason
    try:
        with _root(root) as (_, identity), acquire_media_guard(root, identifier, create=False) as guard:
            active = _active(db, life)
            copied = matches_copy(active, life, guard, identity)
            if not copied and original_root(life, identity):
                if saved:
                    db.execute(leftovers.delete().where(pending))
                return reason
            moved = not copied if active else life['root_inode'] != identity.inode
            permissions = all(life['root_' + k] == getattr(identity, k) for k in ('uid', 'gid', 'mode'))
    except (MediaGuardUnavailable, OSError, ManifestUnavailable):
        return reason
    # A generic refusal on a valid copy is not evidence of changed content.
    if media.retirement_operation_id and (moved or reason == 'removal_interrupted'):
        notice = 'removal_interrupted'
    elif not permissions or reason == 'removal_unverified':
        notice = 'removal_unverified'
    elif moved:
        notice = 'folder_changed' if media.status == 'ready' else 'removal_unverified'
    else:
        return reason
    if saved == {notice}:
        return None
    if saved:
        db.execute(leftovers.delete().where(pending))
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
