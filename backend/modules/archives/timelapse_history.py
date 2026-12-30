"""Bound evidence for one recording and its possible aliases, independent of farm size."""
import os

from sqlalchemy import select

from core.timelapse_manifest import MAX_OBJECTS
from core.timelapse_publication_schema import facts, publications
from .timelapse_retirement import _refuse


def evidence_limit(table):
    # Each frame has six facts and the encode has one source per frame,
    # plus the encode's own publication, parents and output evidence.
    if table is facts:
        return 8 * MAX_OBJECTS
    if table is publications:
        return 2 * MAX_OBJECTS
    return MAX_OBJECTS


def frame_names(fd, limit, refuse):
    names = set()
    with os.scandir(fd) as entries:
        for entry in entries:
            if entry.name.startswith('frames_'):
                if len(names) >= limit:
                    refuse()
                names.add(entry.name)
    return sorted(names)


def overlaps_any(paths):
    """Literal slash boundaries in either direction, including absent children."""
    paths = set(paths)
    parents = set()
    for path in paths:
        while '/' in path:
            path = path.rpartition('/')[0]
            parents.add(path)

    def overlaps(path):
        if path is None:
            return False
        if path in paths or path in parents:
            return True
        while '/' in path:
            path = path.rpartition('/')[0]
            if path in paths:
                return True
        return False

    return overlaps


def matching_filenames(db, query, overlaps):
    matches = []
    with db.execute(query.execution_options(yield_per=1024)) as rows:
        for row in rows:
            if overlaps(row.filename):
                if len(matches) >= MAX_OBJECTS:
                    _refuse('manifest_limit')
                matches.append(dict(row._mapping))
    return matches


def check_paths(db, query, overlaps):
    # Stream only the path columns. A single hit is conclusive, but a safe
    # verdict requires exhausting the cursor even on very large histories.
    with db.execute(query.execution_options(yield_per=1024)) as rows:
        for row in rows:
            if any(map(overlaps, row)):
                _refuse('shared_workspace')


def foreign_evidence(db, lifetime, identities):
    if not identities:
        return [], []
    # Compare device numbers only in _foreign_collisions, after resolving roots.
    query = (select(facts, publications).join(publications, facts.c.operation_id == publications.c.operation_id)
             .where(publications.c.result_lifetime != lifetime, publications.c.state != 'abandoned',
                    facts.c.role.in_(('output', 'private_creation', 'private_root')),
                    facts.c.inode.in_({inode for _, inode in identities}))
             .limit(MAX_OBJECTS + 1))
    ops, matches = {}, []
    for row in db.execute(query).mappings():
        if len(matches) >= MAX_OBJECTS:
            _refuse('manifest_limit')
        identifier = row[facts.c.operation_id]
        if identifier not in ops:
            ops[identifier] = {c.name: row[c] for c in publications.c}
        matches.append({c.name: row[c] for c in facts.c})
    matches.sort(key=lambda r: (r['operation_id'], r['role'], r['relative_path']))
    return list(ops.values()), matches
