"""A moved folder is authority for new, content-proven retirements only."""
from datetime import datetime, timezone
import hashlib
from importlib import import_module
import json
import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from core.audit import log_audit
from core.timelapse_manifest import _root, MAX_OBJECTS
from core.timelapse_media_lock import acquire_media_guard
from core.timelapse_publication_recovery import leftovers
from core.timelapse_removal_facts import REMOVAL_NOTICES
from core.timelapse_publication_schema import lifetimes, versions
from .models import Timelapse
from .timelapse_retirement import _refuse

confirmations = import_module('core.schema.migrations.104_timelapse_removal').confirmations
STABLE = ('device', 'inode', 'uid', 'gid', 'mode')


def saved_root(life):
    return {key: life['root_' + key] for key in STABLE}


def _storage(life, guard, identity):
    guard.assert_root_identity(identity)
    return dict(root_device=life['root_device'], root_inode=life['root_inode'],
                live_inode=identity.inode, live_uid=identity.uid, live_gid=identity.gid,
                live_mode=identity.mode, locks_inode=guard.locks_inode())


def _active(db, life):
    rows = db.execute(select(confirmations).where(
        confirmations.c.root_device == life['root_device'],
        confirmations.c.root_inode == life['root_inode'],
        confirmations.c.superseded_at.is_(None)).limit(2)).mappings().all()
    if len(rows) > 1:
        _refuse('already_confirmed')
    return rows[0] if rows else None


def _matches(row, storage):
    return row is not None and all(row[k] == v for k, v in storage.items())


def confirmation(db, life, scope, *, operation=None, mismatch='object_changed', exact_root=None):
    """Re-evaluate under the current transaction and guard, including on resume."""
    if not life:
        return None
    row = _active(db, life)
    if row is None:
        if exact_root is not None and any(life['root_' + k] != getattr(exact_root, k)
                                          for k in ('inode', 'uid', 'gid', 'mode')):
            _refuse(mismatch)
        return None
    if scope is None:
        _refuse(mismatch)
    scope.check(db)
    identity = scope.identity
    if any(life['root_' + k] != getattr(identity, k) for k in ('uid', 'gid', 'mode')):
        _refuse(mismatch)
    if row['actor_id'] <= 0 or not _matches(row, _storage(life, scope.guard, identity)):
        _refuse('removal_interrupted' if operation is not None else mismatch)
    if operation is not None and operation not in json.loads(row['pending']):
        # No retroactive adoption of a sealed plan, including after a second move.
        _refuse('removal_interrupted')
    return dict(row)


def bind_plan(db, row, nonce, manifest=None):
    """Pin copied inodes and file clocks until completion. Never edit the sealed evidence."""
    pending = json.loads(row['pending'])
    if manifest is None:
        del pending[nonce]
    else:
        if nonce in pending:
            _refuse('phase_uncertain')
        if sum(len(plan) for plan in pending.values()) + len(manifest.objects) > MAX_OBJECTS:
            _refuse('manifest_limit')
        pending[nonce] = {v.relative_path: [v.inode, v.mtime_ns, v.ctime_ns]
                          for v in manifest.objects if v.kind != 'absent'}
    changed = db.execute(confirmations.update().where(
        confirmations.c.id == row['id'], confirmations.c.superseded_at.is_(None),
        confirmations.c.pending == row['pending']).values(pending=json.dumps(pending)))
    if changed.rowcount != 1:
        _refuse('ownership_changed')


def pins(row, nonce):
    if not row:
        return None
    plan = json.loads(row['pending'])[nonce]
    if not isinstance(plan, dict) or not plan or any(
            not isinstance(pin, list) or len(pin) != 3 or
            any(type(v) is not int or v < 0 for v in pin) or pin[0] == 0 for pin in plan.values()):
        _refuse('phase_uncertain')
    return plan


def _candidates(db, ids):
    return db.execute(select(Timelapse.id, lifetimes).join(
        versions, versions.c.version_nonce == Timelapse.ownership_operation_id).join(
        lifetimes, lifetimes.c.lifetime_nonce == versions.c.lifetime_nonce).where(
        Timelapse.id.in_(ids), Timelapse.status == 'ready',
        Timelapse.retirement_operation_id.is_(None)).order_by(Timelapse.id)).mappings()


def _offer(db, root, guard, identity, life):
    storage = _storage(life, guard, identity)
    active = _active(db, life)
    if _matches(active, storage) or any(life['root_' + k] != getattr(identity, k) for k in ('uid', 'gid', 'mode')):
        return None
    # A stale screen must not confirm a different mount or supersede a newer decision.
    version = json.dumps([str(root), storage, active and active['id']], sort_keys=True)
    return dict(timelapse_id=life['id'], folder=str(root),
                version=hashlib.sha256(version.encode()).hexdigest())


def folder_offers(engine, root, evidence, results):
    from .timelapse_action_authority import fence_authorization
    from .timelapse_facts_recheck import require_admin
    refused = {r['timelapse_id']: r['reason'] for r in results if r['status'] == 'refused'}
    if not refused:
        return []
    offers = {}
    with acquire_media_guard(root, next(iter(refused))) as guard, _root(root) as (_, identity), Session(engine) as db:
        fence_authorization(db, retirement_proofs=True)
        require_admin(db, evidence)
        for life in _candidates(db, refused):
            if life['root_inode'] == identity.inode and not refused[life['id']].startswith('facts_differ:inode'):
                continue
            offer = _offer(db, root, guard, identity, life)
            if offer:
                offers.setdefault(offer['version'], offer)
    return list(offers.values())


def confirm_folder(engine, root, evidence, tid, version):
    try:
        _confirm_folder(engine, root, evidence, tid, version)
    except OperationalError as error:
        # The lock upgrade can lose the race before the unique insert runs.
        if (getattr(error.orig, 'sqlstate', getattr(error.orig, 'pgcode', None)) in ('55P03', '40P01')
                or getattr(error.orig, 'sqlite_errorname', '') in ('SQLITE_BUSY', 'SQLITE_LOCKED')):
            _refuse('confirmation_busy')
        raise


def _confirm_folder(engine, root, evidence, tid, version):
    from .timelapse_action_authority import fence_authorization
    from .timelapse_facts_recheck import require_admin
    with acquire_media_guard(root, tid) as guard, _root(root) as (_, identity), Session(engine) as db:
        fence_authorization(db, preparation=True, retirement_proofs=True)
        actor = require_admin(db, evidence)
        if evidence.kind not in ('session_jwt', 'bearer_jwt'):
            _refuse('unknown_authority')
        life = _candidates(db, [tid]).one_or_none()
        offer = life and _offer(db, root, guard, identity, life)
        previous = life and _active(db, life)
        if previous and _matches(previous, _storage(life, guard, identity)):
            _refuse('already_confirmed')
        if not offer or version != offer['version']:
            _refuse('ownership_changed')
        storage = _storage(life, guard, identity)
        stamp = datetime.now(timezone.utc)
        if previous:
            changed = db.execute(confirmations.update().where(
                confirmations.c.id == previous['id'], confirmations.c.superseded_at.is_(None)
            ).values(superseded_at=stamp, pending='{}'))
            if changed.rowcount != 1:
                _refuse('already_confirmed')
        identifier = uuid.uuid4().hex
        try:
            db.execute(confirmations.insert().values(id=identifier, **storage, actor_id=actor['id'],
                                                     confirmed_at=stamp, pending='{}'))
        except IntegrityError:
            _refuse('already_confirmed')
        matched = select(versions.c.version_nonce).join(lifetimes, lifetimes.c.lifetime_nonce == versions.c.lifetime_nonce).where(
            lifetimes.c.root_device == life['root_device'], lifetimes.c.root_inode == life['root_inode'])
        db.execute(leftovers.delete().where(leftovers.c.state == 'attention', leftovers.c.reason == 'folder_changed',
                                            leftovers.c.version_nonce.in_(matched)))
        log_audit(db, 'timelapse.folder_confirmed', 'timelapse', tid,
                  {'confirmation': identifier, 'actor_id': actor['id']})
        db.flush()
        guard.assert_root_identity(identity)
        db.commit()


def removal_notices(db):
    counts = db.execute(select(leftovers.c.reason, func.count()).join(
        Timelapse, Timelapse.ownership_operation_id == leftovers.c.version_nonce).where(
        leftovers.c.state == 'attention', leftovers.c.reason.in_(REMOVAL_NOTICES)).group_by(leftovers.c.reason))
    messages = {
        'folder_changed': 'Check the moved recordings folder in Timelapses.',
        'removal_interrupted': 'The recordings folder changed during deletion. Cleanup cannot resume on the new copy.',
        'removal_unverified': 'Check the recording files and their permissions before retrying.',
    }
    return [dict(kind=reason, severity='warning', dismissible=False, count=count, link='/timelapses',
                 title='Recording cleanup paused', message=messages[reason]) for reason, count in counts]
