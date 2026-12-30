"""Compare each refusal to the source-pinned operation, then exercise the writer."""
from collections import Counter, OrderedDict
from traceback import extract_tb
from unittest.mock import patch

import pytest
from sqlalchemy import select, text

from core import timelapse_frame_retirement as current
from core.timelapse_publication_bulk import keyed_rows, operations
from core.timelapse_publication_schema import facts, publications
from core.timelapse_publication_validation import operation
from modules.archives import timelapse_frame_publication as journal, timelapse_refusals
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_timelapse_bootstrap_validation import (
    BOTH, DAMAGES, FACT, FRAME, ROOT_TABLE, SPACE, VERSION, change, damage, fact, frame,
    generate_frames, history, statements,
)
from tests.test_contracts.test_timelapse_frame_cleanup import frame_writer, review_db

pytestmark = pytest.mark.parametrize('native_engine', BOTH, indirect=True)


def verdict(check):
    try:
        check()
    except Exception as error:
        return type(error), str(error)
    return None


def ordered(db):
    return [dict(row) for row in db.execute(select(publications).order_by(
        publications.c.kind, publications.c.frame_number)).mappings()]


def test_keyed_rows_names_requested_keys(native_engine):
    history(native_engine, 'complete')
    key = publications.c.operation_id
    with native_engine.connect() as db, patch.object(db, 'execute', wraps=db.execute) as execute:
        assert list(keyed_rows(db, select(key), key, ['frame-op', 'missing'])) == [
            ('frame-op', {'operation_id': 'frame-op'})]
        query = execute.call_args.args[0]
        sql = ' '.join(str(query.compile(dialect=db.dialect)).split())
        assert 'requested(lookup_key) AS (VALUES ' in sql
        assert 'JOIN requested ON timelapse_publications.operation_id = requested.lookup_key' in sql
        assert 'column1' not in sql and 'JOIN (VALUES' not in sql


def test_keyed_rows_do_not_fill_compiled_cache(native_engine):
    history(native_engine, 'complete')
    key = publications.c.operation_id
    with native_engine.connect() as db:
        native_engine.clear_compiled_cache()
        ids = ['frame-op']
        for size in range(1, 41):
            assert list(keyed_rows(db, select(key), key, ids)) == [
                ('frame-op', {'operation_id': 'frame-op'})]
            # No compiled entries, regardless of the number of VALUES slots.
            assert len(native_engine._compiled_cache) == 0
            ids.append(f'missing-{size}')


def test_keyed_rows_across_three_chunks(native_engine):
    history(native_engine, 'complete')
    key = publications.c.operation_id
    with native_engine.begin() as db:
        generate_frames(db, 1001)
        ids = list(db.scalars(select(key)))
        assert len(set(ids)) == 1001
        with statements(native_engine) as count:
            found = Counter((requested, row['operation_id'])
                            for requested, row in keyed_rows(db, select(key), key, ids + ids[:1]))
        assert count[0] == 3
        assert found == Counter((identifier, identifier) for identifier in ids)


def agree(db, rows, line=None, case='valid', *, modes=(False, True)):
    def single(validate):
        for row in rows:
            validate(db, row)

    for retiring in modes:
        validate = current.operation if retiring else operation
        if line is None:
            single(validate)
            operations(db, rows, retiring=retiring)
            continue
        with pytest.raises(Exception) as reference:
            single(validate)
        error = reference.value
        # The current validator replaces only the pinned bind() check.
        trace = extract_tb(error.__traceback__)
        if retiring and line == 101:
            assert any(f.filename.endswith('timelapse_frame_retirement.py') and f.name == 'bind'
                       for f in trace), case
        elif line:
            assert line in [f.lineno for f in trace
                            if f.filename.endswith('timelapse_publication_validation.py')], case
        assert verdict(lambda: operations(db, rows, retiring=retiring)) == (type(error), str(error)), (case, retiring)


# Numbers identify actual refusal sites in the released, checksum-pinned 019.
# Reuse the bootstrap attacks, but target individual publications, not the
# entire history. 233 there wraps path errors. Here we expect the exact error.
FRAME_CASES = [(line if line != 233 else 113, sql) for line, sql in DAMAGES['complete']
               if line not in (32, 50)] + [
    (112, frame("recipe_version=2")), (112, frame("kind='invalid'")),
    (112, frame('encode_fps=30')), (112, frame('speed_numerator=1')), (112, frame("trim_start='0'")),
    (113, frame("operation_id='bad/name'")), (113, frame("source_filename='../name'")),
    (114, frame('revision=0')), (114, frame('source_timelapse_id=0')),
    (114, frame('source_printer_id=0')), (114, frame('result_tid=0')),
    (115, frame('actor_id=0')), (117, frame("result_lifetime='other'")),
    (118, frame('source_printer_id=88')), (122, frame("private_name='bad/name'")),
    (126, frame('frame_number=0')), (126, frame('payload_byte_count=0')),
    (127, frame('payload_byte_count=16777217')), (127, frame("frame_namespace_id='other'")),
    (145, fact('output', "relative_path='../file'")), (69, fact('root', 'inode=0')),
    (70, fact('private_root', 'mode=16877')), (77, fact('output', 'mtime_ns=-1')),
    (78, fact('output', 'mode=16832')), (80, fact('output', "digest_sha256='bad'")),
    (156, fact('root', "relative_path='other'")), (156, fact('root', 'inode=333')),
    (159, fact('source_parent', "relative_path='elsewhere'")),
    (182, fact('output_parent', "relative_path='elsewhere'")),
    (190, fact('private_root', "relative_path='elsewhere'")),
    (190, fact('private_creation', "relative_path='elsewhere'")),
    (191, fact('private_creation', 'mode=33188')), (191, fact('private_creation', 'byte_count=1')),
    (191, fact('private_creation', "digest_sha256='" + 'b' * 64 + "'")),
    (197, fact('output', 'byte_count=34359738369')), (198, fact('output', 'byte_count=7')),
    (199, frame('published_ctime_ns=-1')),
    (159, fact('source_parent', "role='source'")),
    (32, frame("source_nonce='missing'")), (32, frame("result_nonce='missing'")),
]


def targeted(sql, identifier):
    if sql.startswith('UPDATE ' + FRAME + ' '):
        return sql.replace("WHERE kind='frame'", f"WHERE operation_id='{identifier}'")
    if sql == 'DELETE FROM ' + FACT:
        return sql + f" WHERE operation_id='{identifier}'"
    return sql.replace("operation_id='frame-op'", f"operation_id='{identifier}'")


def test_frame_agreement(native_engine):
    history(native_engine, 'complete')
    with native_engine.begin() as db:
        for size in (1, 2, 60):
            with db.begin_nested() as recording:
                if size > 1:
                    generate_frames(db, size)
                rows = ordered(db)
                assert len(rows) == size
                agree(db, rows)
                if size == 60:
                    for index in (0, 29, 59):
                        key = rows[index]['operation_id']
                        for line, sql in FRAME_CASES:
                            # Authority rows are shared. Damaging one changes every frame.
                            if index and not sql.startswith(('UPDATE ' + FRAME + ' ', 'UPDATE ' + FACT + ' ', 'DELETE FROM ' + FACT)):
                                continue
                            sql = targeted(sql, key)
                            with db.begin_nested() as saved:
                                damage(db, sql)
                                agree(db, ordered(db), line, sql)
                                saved.rollback()
                    # Distinct exception types prove that order is the caller's,
                    # including across a chunk boundary.
                    damage(db, targeted(frame("recipe_version=2"), rows[-1]['operation_id']))
                    damage(db, targeted(fact('output', "relative_path='../file'"), rows[0]['operation_id']))
                    bad = ordered(db)
                    agree(db, bad, 145)
                    agree(db, bad[::-1], 112)
                    agree(db, [bad[1]] * 500 + [bad[-1], bad[0]], 112)
                recording.rollback()


def test_frame_agreement_on_frame_501(native_engine):
    history(native_engine, 'complete')
    with native_engine.begin() as db:
        generate_frames(db, 501)
        rows = ordered(db)
        assert len(rows) == 501 and rows[-1]['frame_number'] == 501
        damage(db, targeted(fact('output', 'byte_count=7'), rows[-1]['operation_id']))
        agree(db, rows, 198)


def test_shared_authority_agreement(native_engine):
    history(native_engine, 'complete')
    with native_engine.begin() as db:
        for line, changes in [
            (50, [change(VERSION, "lifetime_nonce='owned'", "version_nonce='other'"),
                  change(SPACE, "lifetime_nonce='other'", "namespace_id='namespace'")]),
            (60, [change(VERSION, "lifetime_nonce='other'", "version_nonce='owned'")]),
            (120, [change(ROOT_TABLE, 'root_inode=888', "lifetime_nonce='other'"),
                   frame("result_nonce='other',result_lifetime='other',result_tid=399")]),
            (32, ["DELETE FROM timelapse_frame_bindings WHERE lifetime_nonce='owned'"]),
            (52, [change(ROOT_TABLE, 'root_inode=0', "lifetime_nonce='owned'")]),
            (39, ["UPDATE timelapse_ownership_anchors SET filename='../file' WHERE operation_id='owned'"]),
            (40, ["UPDATE timelapse_ownership_anchors SET print_file_id=0 WHERE operation_id='owned'"]),
            (41, ["UPDATE timelapse_ownership_anchors SET owner_org_id=0 WHERE operation_id='owned'"]),
            (43, ["UPDATE timelapse_ownership_anchors SET capture_printer_org_id=0 WHERE operation_id='owned'"]),
        ]:
            with db.begin_nested() as saved:
                for sql in changes:
                    damage(db, sql)
                agree(db, ordered(db), line, changes)
                saved.rollback()


@pytest.mark.parametrize('kind', ['trim', 'speed', 'encode', 'retired'])
def test_other_operation_agreement(native_engine, kind):
    history(native_engine, kind)
    with native_engine.begin() as db:
        agree(db, ordered(db))
        if kind == 'trim':
            # Make a derived version lose its only non-frame publication.
            with db.begin_nested() as saved:
                damage(db, frame("result_nonce='trim-result'"))
                damage(db, "DELETE FROM timelapse_publication_facts WHERE operation_id='trim-op'")
                damage(db, "DELETE FROM timelapse_publications WHERE operation_id='trim-op'")
                agree(db, ordered(db), 63)
                saved.rollback()
        for line, sql in DAMAGES[kind]:
            if line in (63, 219, 230, 231):
                continue  # Whole-history checks, outside operation().
            with db.begin_nested() as saved:
                damage(db, sql)
                agree(db, ordered(db), 112 if line == 233 else line, sql)
                saved.rollback()


@pytest.mark.parametrize('line', [134, 163])
def test_duplicate_agreement(native_engine, line):
    # Simulate adoption without the unique key, like the bootstrap differential.
    # A speed result is its own initial version, so only operation checks its count.
    history(native_engine, 'speed')
    with native_engine.begin() as db:
        table = publications if line == 134 else facts
        db.exec_driver_sql(f'ALTER TABLE {table.name} RENAME TO original_rows')
        db.exec_driver_sql(f'CREATE TABLE {table.name} AS SELECT * FROM original_rows')
        if line == 134:
            predicate = "kind='speed'"
        else:
            predicate = "operation_id='speed-op' AND role='source'"
        db.exec_driver_sql(f'INSERT INTO {table.name} SELECT * FROM original_rows WHERE {predicate}')
        agree(db, ordered(db), line)


def capture(writer):
    service, tid, _, nonce = writer
    return service.capture_frame(77, tid, nonce=nonce, job_id=444)


def test_capture_compiled_cache_stabilizes(frame_writer, review_db):
    engine = review_db.get_bind()
    engine.clear_compiled_cache()
    for _ in range(3):
        assert capture(frame_writer)
    warmed = len(engine._compiled_cache)
    for _ in range(27):
        assert capture(frame_writer)
    assert len(engine._compiled_cache) == warmed


def test_capture_statement_count(frame_writer, review_db):
    counts = []
    for before in range(301):
        if before in (10, 300):
            with statements(review_db.get_bind()) as count:
                assert capture(frame_writer)
            counts.append(count[0])
        else:
            assert capture(frame_writer)
    print('Capture after 10 and 300 frames:', counts)
    # Both sizes fit in one 500-key chunk. No additional statement is due.
    assert counts[0] == counts[1]


@pytest.mark.parametrize('fault', ['unknown', 'changed', 'missing', 'deleted', 'fact'])
def test_inventory_refuses_damage(frame_writer, review_db, fault):
    assert capture(frame_writer)
    db = review_db
    row = ordered(db)[0]
    path = frame_writer[2] / row['destination_path']
    if fault == 'unknown':
        (path.parent / 'other.jpg').write_bytes(b'unknown')
    elif fault == 'changed':
        path.write_bytes(b'changed')
    elif fault == 'missing':
        path.unlink()
    elif fault == 'deleted':
        db.execute(facts.delete())
        db.execute(publications.delete())
    else:
        db.execute(facts.update().where(facts.c.role == 'private_creation').values(inode=facts.c.inode + 1))
    db.commit()
    assert capture(frame_writer) is False
    assert db.scalar(text('SELECT frame_count FROM timelapses')) == 1
    assert len(ordered(db)) == (0 if fault == 'deleted' else 1)


def test_frame_limit_warns_once_per_day(frame_writer, review_db, monkeypatch, caplog):
    assert capture(frame_writer) and capture(frame_writer)
    monkeypatch.setattr(journal, 'MAX_OBJECTS', 1)
    monkeypatch.setattr(timelapse_refusals, '_recent', OrderedDict())
    now = 0
    monkeypatch.setattr(timelapse_refusals, 'monotonic', lambda: now)
    warning = f'Timelapse {frame_writer[1]} capture refused: frame_limit'
    for now in (0, 10, 86399):
        assert capture(frame_writer) is False
    assert caplog.messages.count(warning) == 1
    now = 86400
    assert capture(frame_writer) is False
    assert caplog.messages.count(warning) == 2
    assert len(ordered(review_db)) == 2


def test_current_binding_accepts_retiring(frame_writer, review_db):
    assert capture(frame_writer)
    db = review_db
    db.execute(text("UPDATE timelapse_frame_namespaces SET phase='retiring'"))
    rows = ordered(db)
    agree(db, rows, 101, modes=(False,))
    current.operation(db, rows[0])
    operations(db, rows, retiring=True)
    db.execute(facts.update().where(facts.c.role == 'output').values(byte_count=facts.c.byte_count + 1))
    agree(db, rows, 198, modes=(True,))
