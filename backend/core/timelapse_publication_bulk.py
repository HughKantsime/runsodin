"""One read set per validation. Migration 019 pins the single-row validator's bytes."""
from collections import defaultdict
from functools import cache

from sqlalchemy import String, select, text

from core import timelapse_publication_validation as proof
from core.timelapse_frame_retirement import _extend
from core.timelapse_manifest import MAX_OBJECTS, _parts
from core.timelapse_ownership_schema import anchors
from core.timelapse_publication_schema import (
    bindings, facts, lifetimes, namespaces, publications, retained, versions,
)
from core.timelapse_publication_validation import (
    EMPTY, PROVENANCE, STABLE, digest, directory, file_fact, number, parent_paths, refuse,
)
from core.timelapse_recipes import recipe_from_row
from core.timelapse_rename import _component


def keyed_rows(db, statement, key, identifiers):
    """Keep the requested spelling even if an adopted lookup column folds case."""
    identifiers = list(dict.fromkeys(identifiers))
    for start in range(0, len(identifiers), 500):
        # SQLAlchemy 2.0.36 lacks Values.cte(). recursive=True emits the
        # explicit column list on both engines, even for a nonrecursive CTE.
        params = {f'k{n}': value for n, value in enumerate(identifiers[start:start + 500])}
        slots = ', '.join(f'(:{name})' for name in params)
        requested = (text('VALUES ' + slots).bindparams(**params)  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- slots holds only generated bind names (k0..k499); every value is a bound parameter
                     .columns(lookup_key=String).cte('requested', recursive=True))
        query = statement.add_columns(requested.c.lookup_key.label('requested')).join_from(
            key.table, requested, key == requested.c.lookup_key)
        # Each batch length produces distinct VALUES text. Avoid retaining each
        # compiled variant in the long-lived capture worker's engine cache.
        with db.execute(query, execution_options={'compiled_cache': None}) as result:
            names = tuple(result.keys())
            for row in result:
                record = dict(zip(names, row))
                yield record.pop('requested'), record


def _parents(db, rows, retiring):
    """Load only referenced keys. Validate on first use, in operation order."""
    records = defaultdict(dict)

    def load(key, ids):
        found = records[key.table]
        found.update(keyed_rows(db, select(key.table), key, set(ids) - found.keys()))
        return found

    def one(db, table, key, value):
        record = records[table].get(value)
        if record is None:
            refuse()
        return record

    nonces = {op[k] for op in rows for k in ('source_nonce', 'result_nonce')}
    mappings = load(versions.c.version_nonce, nonces)
    bound = load(bindings.c.lifetime_nonce, (op['source_lifetime'] for op in rows if op['kind'] in ('frame', 'encode')))
    spaces = load(namespaces.c.namespace_id, (b['namespace_id'] for b in bound.values()))
    lives = {r['lifetime_nonce'] for r in (*mappings.values(), *spaces.values())}
    load(versions.c.version_nonce, lives - nonces)
    load(lifetimes.c.lifetime_nonce, lives)
    load(anchors.c.operation_id, lives | nonces)
    load(retained.c.version_nonce, (op['source_nonce'] for op in rows if op['kind'] == 'trim' and op['phase'] == 'complete'))

    derived = {n for n in nonces if n in mappings and mappings[n]['lifetime_nonce'] != n}
    derived.update(op['result_nonce'] for op in rows if op['kind'] != 'frame')
    counts = defaultdict(int)
    query = select(publications.c.result_nonce).where(publications.c.kind != 'frame')
    for nonce, _ in keyed_rows(db, query, publications.c.result_nonce, derived):
        counts[nonce] += 1

    # As in 091, use private copies of the pinned helpers, never global patches.
    owner = cache(_extend(proof.owner, {'one': one}))
    lifetime = cache(_extend(proof.lifetime, {'one': one, 'owner': owner}))
    namespace = _extend(proof.namespace, {'lifetime': lifetime})

    @cache
    def version(nonce):
        mapping = one(db, versions, 'version_nonce', nonce)
        current = owner(db, nonce)
        root, base = lifetime(db, mapping['lifetime_nonce'])
        if any(current[k] != base[k] for k in PROVENANCE) or current['timelapse_id'] != base['timelapse_id']:
            refuse()
        if nonce != mapping['lifetime_nonce'] and counts[nonce] != 1:
            refuse()
        return mapping, current, root

    @cache
    def binding(nonce):
        record = one(db, bindings, 'lifetime_nonce', nonce)
        number(record['next_number'], 1)
        target = one(db, namespaces, 'namespace_id', record['namespace_id'])
        namespace(db, target)
        phases = ('bound', 'retiring', 'retired') if retiring else ('bound', 'retired')
        if target['lifetime_nonce'] != record['lifetime_nonce'] or target['phase'] not in phases:
            refuse()
        return record, target

    @cache
    def originals(space):
        query = select(publications).where(publications.c.kind == 'frame', publications.c.frame_namespace_id == space)
        frames = {r['frame_number']: r for r in db.execute(query).mappings()}
        outputs = {}
        query = select(facts).where(facts.c.role == 'output')
        for key, output in keyed_rows(db, query, facts.c.operation_id, (r['operation_id'] for r in frames.values())):
            outputs.setdefault(key, output)
        return frames, outputs

    return version, binding, counts, originals, records[retained]


def _sources(op, sources, parents, binding, originals):
    if not sources or len({r['relative_path'] for r in sources}) != len(sources):
        refuse()
    if op['kind'] in ('trim', 'speed'):
        if len(sources) != 1 or sources[0]['kind'] != 'file' or sources[0]['relative_path'] != op['source_filename']:
            refuse()
    else:
        record, space = binding(op['source_lifetime'])
        prefix = space['relative_path'] + '/frame_'
        if any(r['kind'] != 'file' or not r['relative_path'].startswith(prefix)
               or not r['relative_path'].endswith('.jpg') for r in sources):
            refuse()
        frames, outputs = originals(space['namespace_id'])
        for row in sources:
            stem = row['relative_path'][len(prefix):-4]
            if (not stem.isascii() or not stem.isdigit() or not 1 <= int(stem) < record['next_number']
                    or stem != str(int(stem)).zfill(6)):
                refuse()
            prior = frames.get(int(stem))
            if (prior is None or prior['phase'] != 'complete' or prior['payload_byte_count'] != row['byte_count']
                    or prior['payload_digest_sha256'] != row['digest_sha256']):
                refuse()
            original = outputs.get(prior['operation_id'])
            keys = STABLE + ('link_count', 'byte_count', 'mtime_ns', 'digest_sha256')
            if (original is None or any(row[k] != original[k] for k in keys)
                    or row['ctime_ns'] != prior['published_ctime_ns']):
                refuse()
    required = set().union(*(parent_paths(r['relative_path']) for r in sources))
    if {r['relative_path'] for r in parents} != required or len(parents) != len(required):
        refuse()
    if sum(r['byte_count'] for r in sources if r['kind'] == 'file') > 32 * 1024**3:
        refuse()


def _operation(op, rows, authority):
    version, binding, counts, originals, references = authority
    recipe_from_row(op)
    _component(op['operation_id'])
    _parts(op['source_filename'])
    _parts(op['destination_path'])
    for key in ('source_timelapse_id', 'source_printer_id', 'result_tid', 'revision'):
        number(op[key], 1)
    if op['actor_id'] is not None:
        number(op['actor_id'], 1)
    source_map, source, root = version(op['source_nonce'])
    result_map, result, result_root = version(op['result_nonce'])
    if source_map['lifetime_nonce'] != op['source_lifetime'] or result_map['lifetime_nonce'] != op['result_lifetime']:
        refuse()
    if (source['timelapse_id'], source['printer_id'], source['filename']) != (
            op['source_timelapse_id'], op['source_printer_id'], op['source_filename']):
        refuse()
    if result['timelapse_id'] != op['result_tid'] or any(source[k] != result[k] for k in PROVENANCE):
        refuse()
    if any(result_root['root_' + k] != root['root_' + k] for k in STABLE):
        refuse()
    if op['private_directory'] != 'publish_' + op['operation_id']:
        refuse()
    _component(op['private_directory'])
    _component(op['private_name'])
    frame = op['kind'] == 'frame'
    if frame:
        if (op['result_nonce'], op['result_lifetime'], op['result_tid']) != (
                op['source_nonce'], op['source_lifetime'], op['source_timelapse_id']):
            refuse()
        record, space = binding(op['source_lifetime'])
        number(op['frame_number'], 1)
        number(op['payload_byte_count'], 1)
        digest(op['payload_digest_sha256'])
        if (op['payload_byte_count'] > 16777216 or op['frame_number'] >= record['next_number']
                or space['namespace_id'] != op['frame_namespace_id']):
            refuse()
        if op['destination_path'] != space['relative_path'] + '/frame_' + str(op['frame_number']).zfill(6) + '.jpg':
            refuse()
    else:
        if result['filename'] != op['destination_path'] or op['result_nonce'] == op['source_nonce']:
            refuse()
        if counts[op['result_nonce']] != 1:
            refuse()
        if op['kind'] in ('encode', 'trim'):
            if op['result_lifetime'] != op['source_lifetime'] or op['result_tid'] != op['source_timelapse_id']:
                refuse()
        elif (op['result_lifetime'] != op['result_nonce'] or op['result_lifetime'] == op['source_lifetime']
              or op['result_tid'] == op['source_timelapse_id']):
            refuse()

    if not 1 <= len(rows) <= MAX_OBJECTS:
        refuse()
    groups = {role: [] for role in ('root', 'source', 'source_parent', 'private_root', 'private_creation', 'output', 'output_parent')}
    for row in rows:
        if row['role'] not in groups:
            refuse()
        if row['relative_path']:
            _parts(row['relative_path'])
        if row['kind'] == 'directory':
            directory(row, root, private=row['role'] == 'private_root')
        else:
            file_fact(row, root)
        groups[row['role']].append(row)
    directories = {}
    for row in rows:
        if row['kind'] == 'directory':
            identity = tuple(row[k] for k in STABLE)
            if directories.setdefault(row['relative_path'], identity) != identity:
                refuse()
    roots = groups['root']
    if len(roots) != 1 or roots[0]['relative_path'] != '' or any(roots[0][k] != root['root_' + k] for k in STABLE):
        refuse()
    sources, parents = groups['source'], groups['source_parent']
    if frame:
        if (sources or len(parents) != 1 or parents[0]['relative_path'] != space['relative_path']
                or any(parents[0][k] != space[k] for k in STABLE)):
            refuse()
    else:
        _sources(op, sources, parents, binding, originals)
    required = parent_paths(op['destination_path']) or {''}
    parents = groups['output_parent']
    if {r['relative_path'] for r in parents} != required or len(parents) != len(required):
        refuse()
    for parent in parents:
        if not parent['relative_path'] and any(parent[k] != roots[0][k] for k in STABLE):
            refuse()
        if frame and any(parent[k] != space[k] for k in STABLE):
            refuse()
    private, creation, output = groups['private_root'], groups['private_creation'], groups['output']
    if op['phase'] == 'admitted':
        if private or creation or output:
            refuse()
    else:
        if (len(private) != 1 or len(creation) != 1 or private[0]['relative_path'] != op['private_directory']
                or creation[0]['relative_path'] != op['private_name']):
            refuse()
        if (private[0]['inode'] == root['root_inode'] or creation[0]['mode'] != 33152
                or creation[0]['byte_count'] != 0 or creation[0]['digest_sha256'] != EMPTY):
            refuse()
        if any(creation[0]['inode'] == r['inode'] and creation[0]['device'] == r['device'] for r in sources):
            refuse()
        if op['phase'] in ('private_created', 'worker_admitted'):
            if output:
                refuse()
        else:
            if (len(output) != 1 or output[0]['relative_path'] != op['private_name']
                    or any(output[0][k] != creation[0][k] for k in STABLE)):
                refuse()
            if not 1 <= output[0]['byte_count'] <= 32 * 1024**3:
                refuse()
            if frame and (output[0]['byte_count'], output[0]['digest_sha256']) != (
                    op['payload_byte_count'], op['payload_digest_sha256']):
                refuse()
    if op['published_ctime_ns'] is not None:
        number(op['published_ctime_ns'])
    if op['kind'] == 'trim' and op['phase'] == 'complete':
        ref = references.get(op['source_nonce'])
        if ref is None or (ref['lifetime_nonce'], ref['retained_by_operation'], ref['filename']) != (
                op['source_lifetime'], op['operation_id'], op['source_filename']):
            refuse()


def operations(db, rows, *, retiring=False, after=None):
    """Validate in caller order. Inventory checks each output before the next row."""
    authority = _parents(db, rows, retiring)
    for start in range(0, len(rows), 500):
        chunk = rows[start:start + 500]
        manifests = defaultdict(list)
        for key, fact in keyed_rows(db, select(facts), facts.c.operation_id, (op['operation_id'] for op in chunk)):
            if len(manifests[key]) <= MAX_OBJECTS:
                manifests[key].append(fact)
        for op in chunk:
            _operation(op, manifests[op['operation_id']], authority)
            if after is not None:
                after(op)
