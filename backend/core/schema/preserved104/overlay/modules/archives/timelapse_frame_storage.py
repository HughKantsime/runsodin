"""Installation-wide frame totals from bound directories, on demand only."""
import os
from contextlib import ExitStack

from sqlalchemy import func, or_, select

from core.timelapse_frame_retirement import namespaces
from core.timelapse_manifest import (MAX_OBJECTS, ManifestUnavailable, _facts, _owned, _parent,
                                     _parts, _root, bounded_names, root_relative_facts)
from core.timelapse_media_lock import acquire_media_guard
from core.timelapse_publication_schema import bindings, lifetimes, publications, versions
from core.timelapse_publication_validation import STABLE
from .models import Timelapse
from .timelapse_frame_publication import published_outputs

REASONS = {
    'writer_active': 'Some frames were never saved completely.',
    'job_not_terminal': 'The print was still running.',
    'retirement_pending': 'The recording was already being deleted.',
    'output_conflict': 'The video could not be verified.',
    'frame_mismatch': 'The saved frames could not be verified.',
    'publication_mismatch': 'Video completion could not be confirmed.',
    'timelapse_changed': 'The recording changed.',
    'interrupted': 'Frame removal was interrupted.',
    'file_io': 'The frame folder could not be read or removed.',
}


def _spaces(*columns):
    return (select(*columns).select_from(namespaces)
        .join(bindings, (bindings.c.namespace_id == namespaces.c.namespace_id) &
              (bindings.c.lifetime_nonce == namespaces.c.lifetime_nonce))
        .join(lifetimes, lifetimes.c.lifetime_nonce == bindings.c.lifetime_nonce)
        .outerjoin(Timelapse, (Timelapse.id == lifetimes.c.original_timelapse_id) &
                   select(versions.c.version_nonce).where(
                       versions.c.version_nonce == Timelapse.ownership_operation_id,
                       versions.c.lifetime_nonce == lifetimes.c.lifetime_nonce).exists())
        .where(namespaces.c.phase.in_(('bound', 'retiring')),
               or_(Timelapse.status != 'deleting', Timelapse.id.is_(None))))


def _space(db, namespace_id):
    # A trim changes the video's frame count without changing the original JPEGs.
    expected = select(func.count()).select_from(publications).where(
        publications.c.frame_namespace_id == namespaces.c.namespace_id,
        publications.c.kind == 'frame', publications.c.phase == 'complete',
        publications.c.state == 'complete').scalar_subquery()
    return db.execute(_spaces(namespaces, Timelapse.status, expected.label('frame_count'),
        *(lifetimes.c['root_' + k] for k in STABLE))
        .where(namespaces.c.namespace_id == namespace_id)).mappings().one_or_none()


def _matches(value, expected, device, root):
    _owned(value, root)
    saved = root_relative_facts(expected, device, root.device)
    return all(getattr(value, k) == saved[k] for k in STABLE)


def frame_storage(db, root):
    totals = {key: {'count': 0, 'bytes': 0} for key in ('ready', 'capturing', 'failed', 'attention')}
    report = dict(totals, partial=False, issues=[])
    spaces = db.execute(_spaces(namespaces.c.namespace_id, lifetimes.c.original_timelapse_id)
        .order_by(namespaces.c.namespace_id).limit(MAX_OBJECTS + 1)).all()
    if not spaces:
        return report
    remaining = MAX_OBJECTS
    seen = set()
    with _root(root) as (fd, identity):
        for namespace_id, timelapse_id in spaces:
            if not remaining:
                report['partial'] = True
                break
            remaining -= 1
            reason = group = None
            count = size = 0
            try:
                # Keep the folder open for file inspection after releasing the root-wide guard.
                with ExitStack() as folders:
                    with acquire_media_guard(root, timelapse_id, create=False) as guard:
                        guard.assert_root_identity(identity)
                        space = _space(db, namespace_id)
                        if space is None:
                            continue
                        group = 'capturing' if space['status'] == 'encoding' else space['status']
                        reason = space['retiring_reason'] or ('interrupted' if space['phase'] == 'retiring' else None)
                        name = space['relative_path']
                        device = space['root_device']
                        stored = {k: space['root_' + k] for k in STABLE}
                        if (name != 'frames_' + namespace_id or len(_parts(name)) != 1 or
                                not _matches(identity, stored, device, identity)):
                            raise ManifestUnavailable()
                        folder, _ = folders.enter_context(_parent(fd, [name, 'frame'], identity, {}))
                        if not _matches(_facts(name, os.fstat(folder)), space, device, identity):
                            raise ManifestUnavailable()
                        names, cut = bounded_names(folder, remaining)
                        rows = db.execute(published_outputs().where(
                            publications.c.frame_namespace_id == space['namespace_id'],
                            publications.c.source_lifetime == space['lifetime_nonce'],
                            publications.c.destination_path.in_([name + '/' + n for n in names])
                        ).limit(len(names) + 1)).mappings()
                        expected = {row['destination_path']: row for row in rows}
                        guard.assert_root_identity(identity)
                    report['partial'] |= cut
                    remaining -= len(names)
                    for entry in names:
                        path = name + '/' + entry
                        saved = expected.get(path)
                        try:
                            value = _facts(path, os.stat(entry, dir_fd=folder, follow_symlinks=False))
                            if value.kind != 'file' or (value.device, value.inode) in seen:
                                raise ManifestUnavailable()
                            if not saved:
                                _owned(value, identity)
                                if not entry.lower().endswith(('.jpg', '.jpeg')):
                                    raise ManifestUnavailable()
                                reason = reason or 'writer_active'
                            elif (not _matches(value, saved, saved['publication_device'], identity)
                                  or value.byte_count != saved['byte_count'] or value.mtime_ns != saved['mtime_ns']
                                  or value.ctime_ns != saved['published_ctime_ns']):
                                raise ManifestUnavailable()
                        except (ManifestUnavailable, OSError):
                            reason = reason or 'frame_mismatch'
                            continue
                        seen.add((value.device, value.inode))
                        size += value.byte_count
                        count += 1
                    if not cut and count != space['frame_count']:
                        reason = reason or 'frame_mismatch'
            except (ManifestUnavailable, OSError):
                reason = reason or 'frame_mismatch'
            if reason or group not in totals:
                group = 'attention'
                report['issues'].append({'id': timelapse_id,
                    'reason': REASONS.get(reason, 'The recording or its owner could not be verified.')})
            totals[group]['count'] += count
            totals[group]['bytes'] += size
    return report
