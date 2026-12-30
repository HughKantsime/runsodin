"""History may grow independently of the recording under retirement."""
from random import Random

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core.timelapse_manifest import MAX_OBJECTS, _root
from core.timelapse_media_lock import acquire_media_guard
from core.timelapse_publication_schema import bindings as frame_bindings, facts, namespaces, publications, retained
from core.timelapse_request_budget import VerificationBudget
from modules.archives import timelapse_lifetime_action as action, timelapse_lifetime_prepare as prep
from modules.archives.timelapse_action_authority import lock_media_sources
from modules.archives.timelapse_lifetime_action import _foreign_collisions, _refuse, RetirementUnavailable
from modules.archives.timelapse_snapshot_graph import fence_graph_scope
from tests.load.timelapse_delete_scale import bulk_frames, bulk_history, delete
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_timelapse_delete_batches import recording
from tests.test_contracts.test_timelapse_frame_cleanup import credential, frame_writer, review_db
from tests.test_contracts.test_timelapse_lifetime_membership import prepare


pytestmark = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True,
)


def _rows(db, table, condition):
    return [dict(row) for row in db.execute(
        select(table).where(condition).order_by(*table.primary_key.columns)).mappings()]


def reference(db,plan,*,partition=None,graph_scope=None,budget=None):
    """Unbounded reference from da6f5f7fd."""
    lifetime=plan['binding']['lifetime_nonce'];paths={r['relative_path'] for r in plan['objects']}
    opids={r['operation_id'] for r in plan['publications']}
    from modules.archives.timelapse_speed_dependencies import physical_partition
    owned,outgoing=partition if partition is not None else physical_partition(db,lifetime,plan['publications'])
    def overlaps(path):
        return path is not None and any(path==value or path.startswith(value+'/') or value.startswith(path+'/') for value in paths)
    # Related rows are not omitted from global sharing checks. Outgoing speed
    # has exactly one proven readonly source edge; all physical paths still
    # fence both lifetimes. Incoming source must be outside owned membership.
    for row in outgoing:
        if any(overlaps(row[key]) for key in ('private_directory','destination_path')):_refuse('shared_workspace')
    for row in owned:
        if row['kind']=='speed' and any(overlaps(row[key]) for key in ('source_filename',)):_refuse('shared_workspace')
    for table,condition in (
      (publications,~publications.c.operation_id.in_(opids)),
      (retained,retained.c.lifetime_nonce!=lifetime),
      (namespaces,namespaces.c.lifetime_nonce!=lifetime)):
        for row in _rows(db,table,condition):
            candidates=[row.get(k) for k in ('private_directory','destination_path','source_filename','filename','relative_path')]
            if any(path is not None and any(path==owned or path.startswith(owned+'/') or owned.startswith(path+'/') for owned in paths) for path in candidates):_refuse('shared_workspace')
    # Path checks cannot bless physical aliases under different names. Exclude
    # already retired/absent members so legitimate inode reuse after deletion
    # is not reinterpreted as ownership of a new lifetime's bytes.
    identities={(row.get('device'),row.get('inode')) for row in plan['objects']
                if row.get('state') not in ('retired','originally_absent') and row.get('inode') is not None}
    foreign=_rows(db,publications,(publications.c.result_lifetime!=lifetime)&(publications.c.state!='abandoned'))
    foreign_ids=[row['operation_id'] for row in foreign]
    if foreign_ids:
        foreign_facts=_rows(db,facts,facts.c.operation_id.in_(foreign_ids)&facts.c.role.in_(('output','private_creation','private_root')))
        collisions=_foreign_collisions(db, identities, lifetime, foreign, foreign_facts, graph_scope)
        if collisions:
            from modules.archives.timelapse_retired_fact_proof import retired_fact_exemptions
            proved=retired_fact_exemptions(db,collisions,foreign,scope=graph_scope,budget=budget)
            if any((row['operation_id'],row['role'],row['relative_path']) not in proved for row in collisions):_refuse('shared_workspace')
    selected_spaces={r['namespace_id'] for r in plan['namespaces']}
    if _rows(db,frame_bindings,(frame_bindings.c.lifetime_nonce!=lifetime)&frame_bindings.c.namespace_id.in_(selected_spaces)):_refuse('shared_workspace')
    duplicates=db.execute(text('SELECT filename FROM timelapses WHERE id<>:id'),{'id':plan['intent']['timelapse_id']}).scalars().all()
    if any(path in paths for path in duplicates):_refuse('shared_workspace')


def verdict(function, db, plan, **kwargs):
    try:
        function(db, plan, partition=([], []), **kwargs)
    except RetirementUnavailable as error:
        return error.reason


def test_generated_sharing(native_engine):
    # Unconstrained projections also exercise the legacy NULL case, which
    # cannot be inserted into a current farm's NOT NULL result_lifetime.
    rng = Random(298)
    with Session(native_engine) as db:
        for table in (publications, facts, retained, namespaces, frame_bindings):
            columns = ', '.join(f'{c.name} {c.type.compile(dialect=native_engine.dialect)}' for c in table.c)
            db.execute(text(f'CREATE TEMP TABLE {table.name} ({columns})'))
        db.execute(text('CREATE TEMP TABLE timelapses (id INTEGER, filename TEXT)'))
        paths = [(publications.name, k) for k in ('private_directory', 'destination_path', 'source_filename')]
        paths += [(retained.name, 'filename'), (namespaces.name, 'relative_path'), ('timelapses', 'filename')]
        plan = dict(binding=dict(lifetime_nonce='own'), namespaces=[], publications=[], intent=dict(timelapse_id=1))
        for i in range(600):
            table, key = paths[i % len(paths)]
            stem = rng.choice(['frames_ab', 'f%_x', r'f\_x', 'Ab', 'a_b'])
            path = stem + '/child'
            variant = (i // len(paths)) % 10
            candidate = [path, stem, path + '/file', stem + 'c', path.swapcase(), 'unrelated',
                         path.replace('%', 'many').replace('_', 'x'), path + 'more', stem + 'x/child', 'else'][variant]
            if table == 'timelapses' and variant in (1, 2):
                candidate = path  # B2 extends the old equality rule. Tested separately below.
            obj = dict(relative_path=path, state=rng.choice(['planned', 'retired', 'originally_absent']),
                       device=1, inode=8)
            plan['objects'] = [obj]
            params = dict(path=candidate, life=rng.choice(['other', None, 'own']),
                          state=rng.choice(['abandoned', 'complete']), device=rng.choice([1, 2]),
                          inode=rng.choice([8, 9]), role=rng.choice(['output', 'private_creation', 'private_root', 'source']))
            db.execute(text("INSERT INTO timelapse_publications(operation_id,result_lifetime,state) VALUES('p',:life,:state)"), params)
            db.execute(text("INSERT INTO timelapse_publication_facts(operation_id,inode,device,role,relative_path) "
                            "VALUES('p',:inode,:device,:role,'x')"), params)
            if table == publications.name:
                db.execute(text(f'UPDATE {table} SET {key}=:path'), params)
            elif table == 'timelapses':
                db.execute(text('INSERT INTO timelapses VALUES(2,:path)'), params)
            else:
                db.execute(text(f"INSERT INTO {table}(lifetime_nonce,{key}) VALUES('other',:path)"), params)
            assert verdict(action._sharing, db, plan) == verdict(reference, db, plan), (i, obj, params)
            for name in {table, publications.name, facts.name}:
                db.execute(text(f'DELETE FROM {name}'))
        for candidate in ('frames_ab', 'frames_ab/child/more'):
            db.execute(text('INSERT INTO timelapses VALUES(2,:path)'), {'path': candidate})
            plan['objects'] = [dict(relative_path='frames_ab/child')]
            assert verdict(action._sharing, db, plan) == 'shared_workspace'
            db.execute(text('DELETE FROM timelapses'))


def test_real_retired_members(recording):
    engine, root, tid, _, nonce = recording
    with Session(engine) as db:
        obj = dict(db.execute(select(facts).where(facts.c.role == 'output')).mappings().first())
    plan = dict(binding=dict(lifetime_nonce='another'), namespaces=[], publications=[],
                intent=dict(timelapse_id=tid+1), objects=[dict(obj, relative_path='elsewhere')])
    for expected in ('shared_workspace', None):
        if expected is None:
            delete(engine, root, tid, nonce, credential(engine))
        with acquire_media_guard(root, tid) as guard, _root(root) as (_, identity), Session(engine) as db:
            scope = fence_graph_scope(db, guard, identity, retirement_proofs=True)
            for check in (reference, action._sharing):
                assert verdict(check, db, plan, graph_scope=scope, budget=VerificationBudget()) == expected


@pytest.mark.parametrize('sealed', [False, True])
def test_long_history_and_previously_sealed(recording, review_db, frame_writer, sealed):
    engine, root, tid, _, nonce = recording
    if sealed:
        assert prepare(recording).created
        assert review_db.scalar(text('SELECT status FROM timelapses WHERE id=:id'), {'id': tid}) == 'deleting'
        review_db.rollback()
    other = bulk_history(review_db, frame_writer[0], MAX_OBJECTS + 1)
    delete(engine, root, tid, nonce, credential(engine))
    assert review_db.scalar(text('SELECT state FROM timelapse_retirements')) == 'complete'
    assert review_db.scalar(text('SELECT id FROM timelapses WHERE id=:id'), {'id': other.timelapse_id})


def test_large_own_fact_readers(frame_writer, review_db):
    writer, tid, root, nonce = frame_writer
    bulk_frames(review_db, writer, root, tid, nonce, 2731)
    with acquire_media_guard(root, tid) as guard, _root(root) as (fd, identity):
        scope = fence_graph_scope(review_db, guard, identity, preparation=True, retirement_proofs=True)
        from modules.archives.models import Timelapse
        inv = prep._inventory(review_db, review_db.get(Timelapse, tid), dict(timelapse_id=tid, printer_id=77),
                              root_fd=fd, graph_scope=scope)
        rows = inv['facts']
        assert len(rows) == 2731 * 6 > MAX_OBJECTS
        assert action._rows(review_db, facts, facts.c.operation_id.in_(
            [op['operation_id'] for op in inv['ops']]), lock=True) == rows
        lock_media_sources(review_db, [(facts, rows[::-1])])
        # Recheck the last row of a partial batch, including non-key fields.
        stale = rows[:128] + [dict(rows[128], inode=rows[128]['inode'] + 1)]
        with pytest.raises(RetirementUnavailable) as caught:
            lock_media_sources(review_db, [(facts, stale)])
        assert caught.value.reason == 'ownership_changed'
        with pytest.raises(RetirementUnavailable) as caught:
            lock_media_sources(review_db, [(facts, rows[:129] + [rows[0]])])
        assert caught.value.reason == 'phase_uncertain'
        review_db.rollback()


def test_zero_with_unrelated_entries(frame_writer, review_db):
    writer, tid, root, nonce = frame_writer
    for i in range(MAX_OBJECTS + 1):
        (root / f'publish_{i}').touch()
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
    review_db.commit()
    assert not writer.encode_timelapse(tid, printer_id=77, nonce=nonce, job_id=444)
    assert review_db.scalar(text('SELECT status FROM timelapses WHERE id=:id'), {'id': tid}) == 'failed'
    review_db.rollback()
    engine = review_db.get_bind()
    delete(engine, root, tid, nonce, credential(engine))
    assert len(list(root.glob('publish_*'))) == MAX_OBJECTS + 1


def test_new_collision_after_commit(recording, monkeypatch):
    engine, root, tid, _, nonce = recording
    take = action._take_handoff
    changed = []

    def collide(*args):
        plan = take(*args)
        if not changed:
            with engine.begin() as other:
                other.execute(text("INSERT INTO timelapses(printer_id,filename,status,frame_count) "
                                   "VALUES(77,:name,'failed',0)"), {'name': next(r['relative_path'] for r in plan['objects'] if r['relative_path'].endswith('.jpg'))})
            changed.append(True)
        return plan

    monkeypatch.setattr(action, '_take_handoff', collide)
    with pytest.raises(RetirementUnavailable) as error:
        delete(engine, root, tid, nonce, credential(engine))
    assert changed and error.value.reason == 'shared_workspace'
    assert len(list(root.glob('frames_*/*.jpg'))) == 5
