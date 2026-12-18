"""A moved folder is authority for new, content-proven retirements only."""
from datetime import datetime, timezone
import hashlib
from importlib import import_module
import json
import logging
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


def original_root(life, identity):
    return all(life['root_' + k] == getattr(identity, k) for k in ('inode', 'uid', 'gid', 'mode'))


def matches_copy(row, life, guard, identity):
    return row is not None and _matches(row, _storage(life, guard, identity))


def confirmed_lifetimes(db, nonces):
    # A read-only probe. Do not acquire a graph fence just to discover there is no copy.
    return db.execute(select(lifetimes).join(confirmations,
        (confirmations.c.root_device == lifetimes.c.root_device) &
        (confirmations.c.root_inode == lifetimes.c.root_inode)).where(
        lifetimes.c.lifetime_nonce.in_(nonces), confirmations.c.superseded_at.is_(None))).mappings()


def confirmation(db, life, scope, *, operation=None, mismatch='object_changed', exact_root=None,
                 frame_plan=None):
    """Keep only this operation's evidence in snapshots, including syscall handoffs."""
    if not life:
        return None
    row = _active(db, life)
    if row is None:
        if exact_root is not None and not original_root(life, exact_root):
            _refuse(mismatch)
        return None
    if scope is None:
        # Without the guard we cannot distinguish roots that also share the copy's inode.
        if exact_root is not None and original_root(life, exact_root) and any(
                row['live_' + k] != getattr(exact_root, k) for k in ('inode', 'uid', 'gid', 'mode')):
            return None
        _refuse(mismatch)
    scope.check(db)
    identity = exact_root or scope.identity
    # Two disk roots can share an inode. The .locks inode distinguishes the confirmed copy.
    if not matches_copy(row, life, scope.guard, identity):
        if original_root(life, identity):
            return None
        _refuse('removal_interrupted' if operation is not None else mismatch)
    if row['actor_id'] <= 0 or any(life['root_' + k] != getattr(identity, k) for k in ('uid', 'gid', 'mode')):
        _refuse(mismatch)
    result = dict(row)
    raw = result.pop('pending')
    if operation is not None or frame_plan is not None:
        pending = json.loads(raw)
        result['plan'] = pending.get(operation or frame_plan)
        if operation is not None and 'retry:' + operation in pending:
            if result['plan'] is not None:
                _refuse('phase_uncertain')
            result['retry'] = pending['retry:' + operation]
            return result
        if operation is not None and result['plan'] is None:
            # Never adopt a sealed plan from another mount or confirmation.
            _refuse('removal_interrupted')
    return result


def clear_copy_plans(db, nonce, life=None):
    """Original storage settled this operation. Isolate stale-copy cleanup from its result."""
    try:
        with db.begin_nested():
            if life is None:
                life = confirmed_lifetimes(db, [nonce]).first()
            if not life:
                return
            keys = (nonce, 'frames:' + nonce, 'retry:' + nonce)
            for _ in range(3):
                row = _active(db, life)
                if not row:
                    return
                pending = json.loads(row['pending'])
                if not any(key in pending for key in keys):
                    return
                for key in keys:
                    pending.pop(key, None)
                changed = db.execute(confirmations.update().where(
                    confirmations.c.id == row['id'], confirmations.c.superseded_at.is_(None),
                    confirmations.c.pending == row['pending']).values(pending=json.dumps(pending)))
                if changed.rowcount == 1:
                    return
            _refuse('ownership_changed')
    except Exception as error:
        logging.getLogger('odin.timelapse').warning('Could not clear old recording plans (%s)', type(error).__name__)


def bind_plan(db, row, nonce, plan=None, *, refused=None):
    """Compare and swap just one plan, merging only concurrent changes to other plans."""
    if row['superseded_at'] is not None:
        _refuse('ownership_changed')
    match = [confirmations.c[key] == value for key, value in row.items() if key not in ('plan', 'retry')]
    for _ in range(3):
        raw = db.scalar(select(confirmations.c.pending).where(*match))
        if raw is None:
            _refuse('ownership_changed')
        pending = json.loads(raw)
        if pending.get(nonce) != row.get('plan') or pending.get('retry:' + nonce) != row.get('retry'):
            _refuse('phase_uncertain')
        pending.pop(nonce, None)
        pending.pop('retry:' + nonce, None)
        if refused is not None:
            pending['retry:' + nonce] = refused
        if plan is not None:
            pending[nonce] = plan
            if sum(len(p) for k, p in pending.items() if not k.startswith('retry:')) > MAX_OBJECTS:
                _refuse('manifest_limit')
        changed = db.execute(confirmations.update().where(*match, confirmations.c.pending == raw)
                             .values(pending=json.dumps(pending)))
        if changed.rowcount == 1:
            return
    _refuse('ownership_changed')


def pins(row):
    if not row:
        return None
    plan = row['plan']
    if not isinstance(plan, dict) or not plan or any(
            not isinstance(pin, list) or len(pin) != 3 or
            any(type(v) is not int or v < 0 for v in pin) or pin[0] == 0 for pin in plan.values()):
        _refuse('phase_uncertain')
    return plan


def _identity_digest(plan):
    # A refused deletion may retry only the same physical members on this confirmation.
    identities = sorted((path, pin[0]) for path, pin in plan.items())
    return hashlib.sha256(json.dumps(identities).encode()).hexdigest()


def release_refused(db, sealed):
    """Replace all pins with one retry proof, atomically with the journal refusal."""
    from core.timelapse_retirement_schema import intent
    row = sealed['intent']
    confirmed = sealed['confirmation']
    changed = db.execute(intent.update().where(
        intent.c.operation_id == row['operation_id'], intent.c.state == row['state'],
        intent.c.revision == row['revision']).values(reason_code='object_changed', revision=row['revision'] + 1))
    if changed.rowcount != 1:
        _refuse('phase_uncertain')
    bind_plan(db, confirmed, row['operation_id'], refused=_identity_digest(pins(confirmed)))


def restore_pins(db, confirmed, nonce, plan):
    if _identity_digest(plan) != confirmed['retry']:
        _refuse('removal_unverified')
    bind_plan(db, confirmed, nonce, plan)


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
