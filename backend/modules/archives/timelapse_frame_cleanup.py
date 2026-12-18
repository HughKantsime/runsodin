"""Remove only the original JPEGs of a newly verified, completed encode."""
import logging
import os

from sqlalchemy import select, text

from core.timelapse_frame_retirement import bind, namespaces, operation
from core.timelapse_manifest import MAX_OBJECTS, _names, _root
from core.timelapse_media_lock import acquire_media_guard
from core.timelapse_ownership_schema import anchors
from core.timelapse_publication_schema import bindings, facts, lifetimes, publications, versions
from core.timelapse_publication_validation import FILE, STABLE
from core.timelapse_removal_facts import removal_facts
from core.timelapse_retirement_schema import intent
from .timelapse_frame_publication import _directory, _file, _same, published_outputs
from .timelapse_refusals import EncodeUnavailable
from .timelapse_removal import _active, bind_plan, clear_copy_plans, confirmation, matches_copy, pins

log = logging.getLogger('odin.timelapse')


def _check_directory(journal, fd, space):
    journal.guard.assert_root_identity(journal.root_identity)
    expected = journal.live(space, space['device'])
    _same(_directory(os.fstat(fd)), expected, STABLE)
    named = os.stat(space['relative_path'], dir_fd=journal.root_fd, follow_symlinks=False)
    _same(_directory(named), expected, STABLE)


def _sources(journal, saved):
    device = next(f['device'] for f in saved if f['role'] == 'root')
    return {f['relative_path'].split('/')[-1]: journal.live(f, device)
            for f in saved if f['role'] == 'source'}


def verify_remaining(journal, space, saved, fd=None, *, sources=None, fresh=False):
    """A missing entry is legal only once the removal intent has committed."""
    partial = not fresh and space['phase'] == 'retiring'
    journal.guard.assert_root_identity(journal.root_identity)
    if fd is None:
        try:
            fd = os.open(space['relative_path'], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                         dir_fd=journal.root_fd)
        except FileNotFoundError:
            if partial:
                return {}
            raise
        try:
            return verify_remaining(journal, space, saved, fd, sources=sources, fresh=fresh)
        finally:
            os.close(fd)
    _check_directory(journal, fd, space)
    if sources is None:
        sources = _sources(journal, saved)
    names = _names(fd, MAX_OBJECTS)
    if not sources or (not partial and len(names) != len(sources)) or not set(names) <= sources.keys():
        raise EncodeUnavailable('frame_mismatch')
    for name in names:
        journal._verify(fd, name, sources[name])
    if _names(fd, MAX_OBJECTS) != names:
        raise EncodeUnavailable('frame_mismatch')
    _check_directory(journal, fd, space)
    return {name: sources[name] for name in names}


def _retirement_exists(db, nonce):
    return db.execute(select(intent).join(versions, versions.c.version_nonce == intent.c.operation_id)
                      .where(versions.c.lifetime_nonce == nonce)).first() is not None


def _recovery_space(journal, db):
    from .timelapse_snapshot_graph import fence_graph_scope
    query = select(lifetimes).where(lifetimes.c.lifetime_nonce == journal.nonce)
    candidate = db.execute(query).mappings().first()
    if not candidate or not matches_copy(_active(db, candidate), candidate, journal.guard, journal.root_identity):
        return journal.bound_space(db)[1], None
    scope = fence_graph_scope(db, journal.guard, journal.root_identity, retirement_proofs=True)
    life = db.execute(query).mappings().one()
    confirmed = confirmation(db, life, scope, frame_plan='frames:' + journal.nonce)
    if not confirmed:
        return journal.bound_space(db)[1], None
    binding = db.execute(select(bindings).where(bindings.c.lifetime_nonce == journal.nonce)).mappings().one()
    return bind(db, binding), confirmed


def _authorize(journal, db, row, saved, space, *, recovery=False, confirmed=None):
    if row['phase'] != 'complete' or row['state'] != 'complete' or row['kind'] != 'encode':
        raise EncodeUnavailable('publication_mismatch')
    if confirmed is not None and _recovery_space(journal, db) != (space, confirmed):
        raise EncodeUnavailable('frame_mismatch')
    if not recovery:
        journal._authority(db, op=row, completed=True)
    if db.get_bind().dialect.name == 'postgresql':
        db.execute(text(
            'LOCK TABLE timelapse_publications, timelapse_publication_facts, timelapse_frame_bindings, '
            'timelapse_frame_namespaces, timelapse_retirements IN SHARE ROW EXCLUSIVE MODE NOWAIT'))
    if confirmed is None and journal.bound_space(db)[1] != space:
        raise EncodeUnavailable('frame_mismatch')
    if _retirement_exists(db, journal.nonce):
        raise EncodeUnavailable('retirement_pending')
    current = db.execute(select(publications).where(
        publications.c.operation_id == row['operation_id'])).mappings().one()
    actual = db.execute(select(facts).where(facts.c.operation_id == row['operation_id'])).mappings()
    key = lambda f: (f['role'], f['relative_path'])
    if current != row or sorted(actual, key=key) != sorted(saved, key=key):
        raise EncodeUnavailable('publication_mismatch')
    operation(db, current)
    frames = db.execute(select(publications).where(publications.c.kind == 'frame', publications.c.state != 'abandoned',
        (publications.c.source_lifetime == journal.nonce) |
        (publications.c.frame_namespace_id == space['namespace_id'])).limit(MAX_OBJECTS + 1)).mappings().all()
    if any(f['phase'] != 'complete' or f['state'] != 'complete' or
           f['source_nonce'] != journal.nonce or f['frame_namespace_id'] != space['namespace_id'] for f in frames):
        raise EncodeUnavailable('writer_active')
    if {f['destination_path'] for f in frames} != {f['relative_path'] for f in saved if f['role'] == 'source'}:
        raise EncodeUnavailable('frame_mismatch')


def _transition(journal, db, space, target):
    changed = db.execute(namespaces.update().where(
        namespaces.c.namespace_id == space['namespace_id'], namespaces.c.lifetime_nonce == journal.nonce,
        namespaces.c.phase == space['phase']).values(phase=target, retiring_reason=None))
    if changed.rowcount != 1:
        raise EncodeUnavailable('frame_mismatch')
    journal.guard.assert_owned()


def _record_reason(db, journal, reason):
    log.warning('Timelapse %s frame removal stopped (%s)', journal.tid, reason)
    db.execute(namespaces.update().where(namespaces.c.lifetime_nonce == journal.nonce,
        namespaces.c.namespace_id.in_(select(bindings.c.namespace_id).where(
            bindings.c.lifetime_nonce == journal.nonce)),
        namespaces.c.phase.in_(('bound', 'retiring'))).values(retiring_reason=reason))


def _check_snapshot(journal, row, video, space, fd, remaining):
    try:
        _same(_file(os.stat(row['destination_path'], dir_fd=journal.root_fd, follow_symlinks=False), None),
              video, FILE)
    except (OSError, ValueError):
        raise EncodeUnavailable('output_conflict') from None
    _check_directory(journal, fd, space)
    if _names(fd, MAX_OBJECTS) != sorted(remaining):
        raise EncodeUnavailable('frame_mismatch')
    for name, expected in remaining.items():
        _same(_file(os.stat(name, dir_fd=fd, follow_symlinks=False), None), expected, FILE)


def prepare_removal(journal, db, row, saved, fd):
    """Record intent or refusal in the transaction that publishes the video."""
    db.flush()  # The completion audit receipt is part of the authority check.
    try:
        with db.begin_nested():
            _, space, _ = journal.bound_space(db)
            if space['phase'] != 'bound':
                raise EncodeUnavailable('frame_mismatch')
            _authorize(journal, db, row, saved, space)
            # resume hashed all sources and the published video with these handles.
            # Recheck their identities and timestamps without hashing under a writer lock.
            device = next(f['device'] for f in saved if f['role'] == 'root')
            video = journal.live(next(f for f in saved if f['role'] == 'output'), device)
            video['ctime_ns'] = row['published_ctime_ns']
            _check_snapshot(journal, row, video, space, fd, _sources(journal, saved))
    except Exception as error:
        _record_reason(db, journal, error.reason if isinstance(error, EncodeUnavailable) else 'frame_mismatch')
        return
    # An intent write failure must roll back the ready commit too.
    _transition(journal, db, space, 'retiring')


def _recovery_sources(journal, db, space, saved):
    # Edits may supersede the recording. Only the bound frame publications own these JPEGs.
    rows = db.execute(published_outputs().where(
        publications.c.frame_namespace_id == space['namespace_id'],
        publications.c.source_lifetime == journal.nonce).limit(MAX_OBJECTS + 1)).mappings()
    sources = {}
    for row in rows:
        value = journal.live(row, row['publication_device'])
        value['ctime_ns'] = row['published_ctime_ns']
        sources[row['destination_path'].split('/')[-1]] = value
    encoded = _sources(journal, saved)
    if sources.keys() != encoded.keys():
        raise EncodeUnavailable('frame_mismatch')
    for name, value in sources.items():
        _same(value, encoded[name], FILE + ('digest_sha256',))
    return sources


def _remove_files(journal, space, fd, remaining):
    if fd is not None:
        for name, expected in remaining.items():
            _check_directory(journal, fd, space)
            journal._verify(fd, name, expected, unlink=True)
        os.fsync(fd)
        _check_directory(journal, fd, space)
        os.rmdir(space['relative_path'], dir_fd=journal.root_fd)
    journal.guard.assert_root_identity(journal.root_identity)
    os.fsync(journal.root_fd)
    if not journal._absent(journal.root_fd, space['relative_path']):
        raise EncodeUnavailable('frame_mismatch')


def _finish(journal, space, fd, remaining):
    _remove_files(journal, space, fd, remaining)
    with journal.sessions() as db:
        _transition(journal, db, space, 'retired')
        clear_copy_plans(db, journal.nonce)
        db.commit()


def _require_digests(db, journal, identifier):
    # The publication validator also checks these, but reports only a generic refusal.
    frames = select(publications.c.operation_id).where(
        publications.c.source_lifetime == journal.nonce, publications.c.kind == 'frame',
        publications.c.state == 'complete')
    if db.execute(select(facts.c.operation_id).where(
            (facts.c.operation_id == identifier) | facts.c.operation_id.in_(frames),
            facts.c.role.in_(('source', 'output')),
            facts.c.digest_sha256.is_(None) | (facts.c.digest_sha256 == ''))).first():
        raise EncodeUnavailable('removal_unverified')


def _finish_copy(journal, row, saved, space, fd, confirmed):
    """Admit a complete set once. Only that confirmation can resume a partial set."""
    key = 'frames:' + journal.nonce
    fresh = confirmed['plan'] is None
    plan = {} if fresh else pins(confirmed)
    folder = space['relative_path']
    video_name = row['destination_path']
    sources = {}
    for fact in saved:
        if fact['role'] in ('source', 'output') and not fact.get('digest_sha256'):
            raise EncodeUnavailable('removal_unverified')
        if fact['role'] == 'source':
            parent, name = fact['relative_path'].rsplit('/', 1)
            if parent != folder or name in sources:
                raise EncodeUnavailable('frame_mismatch')
            sources[name] = fact
    paths = {folder, video_name, *(f['relative_path'] for f in sources.values())}
    if not sources or '/' in video_name or (not fresh and set(plan) != paths):
        raise EncodeUnavailable('frame_mismatch')
    if fresh and fd is None:
        raise EncodeUnavailable('frame_mismatch')

    def project(fact, path, parent, name):
        if fresh:
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if ((info.st_uid, info.st_gid, info.st_mode) != (fact['uid'], fact['gid'], fact['mode'])
                    or (fact.get('kind') == 'file' and info.st_nlink != 1)):
                raise EncodeUnavailable('removal_unverified')
            plan[path] = [info.st_ino, info.st_mtime_ns, info.st_ctime_ns]
        return removal_facts(fact, confirmed['root_device'], journal.root_identity.device, plan[path])

    output = next(f for f in saved if f['role'] == 'output')
    video = journal._verify(journal.root_fd, video_name, project(output, video_name, journal.root_fd, video_name))
    directory = project(space, folder, journal.root_fd, folder)
    if fd is not None:
        _check_directory(journal, fd, directory)
    projected = {name: project(f, f['relative_path'], fd, name) for name, f in sources.items()}
    remaining = verify_remaining(journal, directory, saved, fd, sources=projected, fresh=fresh) if fd is not None else {}
    with journal.sessions() as db:
        _authorize(journal, db, row, saved, space, recovery=True, confirmed=confirmed)
        _recovery_sources(journal, db, space, saved)
        if fd is None and not journal._absent(journal.root_fd, folder):
            raise EncodeUnavailable('frame_mismatch')
        if fresh:
            _check_snapshot(journal, row, video, directory, fd, remaining)
            bind_plan(db, confirmed, key, plan)
            db.commit()
            confirmed['plan'] = plan
    if fd is not None:
        _check_snapshot(journal, row, video, directory, fd, remaining)
    _remove_files(journal, directory, fd, remaining)
    with journal.sessions() as db:
        _authorize(journal, db, row, saved, space, recovery=True, confirmed=confirmed)
        bind_plan(db, confirmed, key)
        _transition(journal, db, space, 'retired')
        db.commit()


def remove_frames(journal, identifier, fd=None):
    """Fresh completion supplies its open descriptor. Recovery never starts new work."""
    recovery = fd is None
    reason = 'publication_mismatch'
    confirmed = None
    space = None
    try:
        with journal.sessions() as db:
            space, confirmed = _recovery_space(journal, db) if recovery else (journal.bound_space(db)[1], None)
        if space['phase'] != 'retiring':
            return
        if confirmed:
            with journal.sessions() as db:
                _require_digests(db, journal, identifier)
        row, saved = journal.load(identifier)
        if recovery:
            try:
                fd = os.open(space['relative_path'], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                             dir_fd=journal.root_fd)
            except FileNotFoundError:
                if confirmed:
                    _finish_copy(journal, row, saved, space, None, confirmed)
                    return
                # No bytes remain to authorize. Never advance a namespace
                # that belongs to an in-progress sealed DELETE.
                with journal.sessions() as db:
                    if _retirement_exists(db, journal.nonce):
                        return
                _finish(journal, space, None, {})
                return
            if confirmed:
                _finish_copy(journal, row, saved, space, fd, confirmed)
                return
        reason = 'output_conflict'
        device = next(f['device'] for f in saved if f['role'] == 'root')
        output = next(f for f in saved if f['role'] == 'output')
        video = journal._verify(journal.root_fd, row['destination_path'], journal.live(output, device),
                                published_ctime=row['published_ctime_ns'])
        reason = 'frame_mismatch'
        with journal.sessions() as db:
            _authorize(journal, db, row, saved, space, recovery=recovery)
            sources = _recovery_sources(journal, db, space, saved) if recovery else None
        remaining = verify_remaining(journal, space, saved, fd, sources=sources, fresh=not recovery)
        _check_snapshot(journal, row, video, space, fd, remaining)
        _finish(journal, space, fd, remaining)
    except Exception as error:
        if isinstance(error, OSError) and reason == 'frame_mismatch' and not isinstance(error, FileNotFoundError):
            reason = 'file_io'
        if isinstance(error, EncodeUnavailable):
            reason = error.reason
        try:
            with journal.sessions() as db:
                _record_reason(db, journal, reason)
                if space is not None and not confirmed:
                    clear_copy_plans(db, journal.nonce)
                if confirmed and confirmed['plan'] and fd is not None:
                    try:
                        with db.begin_nested():
                            # Only a complete set can be verified again without a plan.
                            names = {f['relative_path'].split('/')[-1] for f in saved if f['role'] == 'source'}
                            if names <= set(_names(fd, MAX_OBJECTS)):
                                bind_plan(db, confirmed, 'frames:' + journal.nonce)
                    except Exception as release_error:
                        log.warning('Could not release frame pins for timelapse %s (%s)',
                                    journal.tid, type(release_error).__name__)
                db.commit()
        except Exception:
            log.warning('Could not save the frame removal result for timelapse %s', journal.tid)
    finally:
        if recovery and fd is not None:
            os.close(fd)


def recover_removals(sessions, root):
    """One pass at capture daemon startup, independent of the current setting."""
    from .timelapse_encode import EncodeJournal
    try:
        with sessions() as db:
            pending = db.execute(select(publications, anchors.c.scheduled_job_id)
                .join(namespaces, namespaces.c.lifetime_nonce == publications.c.source_lifetime)
                .join(anchors, anchors.c.operation_id == publications.c.source_nonce)
                .where(namespaces.c.phase == 'retiring', publications.c.kind == 'encode',
                       publications.c.phase == 'complete', publications.c.state == 'complete')
                .order_by(namespaces.c.namespace_id)).mappings().all()
    except Exception:
        log.warning('Could not check for interrupted timelapse frame removals')
        return
    for row in pending:
        tid = row['source_timelapse_id']
        try:
            with acquire_media_guard(root, tid) as guard, _root(root) as (root_fd, identity):
                journal = EncodeJournal(sessions=sessions, root_fd=root_fd, root_identity=identity,
                    guard=guard, nonce=row['source_nonce'], timelapse_id=tid,
                    printer_id=row['source_printer_id'], job_id=row['scheduled_job_id'])
                remove_frames(journal, row['operation_id'])
        except Exception:
            log.warning('Could not resume frame removal for timelapse %s', tid)
