"""Owned recordings and independent processes for sealed retirement batches."""
import multiprocessing
import os

import pytest
from sqlalchemy import create_engine, event, text

from core import db_compat
from core.timelapse_request_budget import VerificationBudget
from modules.archives import timelapse_lifetime_action as action, timelapse_posters
from tests.load.timelapse_delete_scale import delete
from tests.test_contracts import test_timelapse_encoder_publication as codecs
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_timelapse_frame_cleanup import (
    credential, frame_writer, ready, review_db,
)
from tests.test_contracts.test_timelapse_lifetime_membership import prepare


pytestmark = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True,
)


@pytest.fixture
def recording(frame_writer, review_db, monkeypatch, request):
    seed = codecs.seed_frames
    count = getattr(request, 'param', 5)
    monkeypatch.setattr(codecs, 'seed_frames', lambda *args: seed(*args, numbers=range(1, count + 1)))
    encoder = codecs.encoder.__wrapped__(frame_writer, review_db, monkeypatch)
    assert codecs.encode(encoder)
    monkeypatch.setattr(timelapse_posters, 'DIRECTORY', encoder[2].parent / 'posters')
    return ready(encoder, review_db)


def _request(url, root, tid, nonce, boundary):
    from core.schema.bootstrap import import_all_models
    import_all_models()
    engine = create_engine(url, hide_parameters=True)
    db_compat.IS_SQLITE = engine.dialect.name == 'sqlite'
    db_compat.IS_POSTGRES = not db_compat.IS_SQLITE
    if db_compat.IS_SQLITE:
        @event.listens_for(engine, 'connect')
        def foreign_keys(connection, record):
            connection.execute('PRAGMA foreign_keys=ON')

    timelapse_posters.DIRECTORY = root.parent / 'posters'
    original = action._journal_delta
    seen = 0

    def interrupt(db, plan, key, values, **kwargs):
        nonlocal seen
        original(db, plan, key, values, **kwargs)
        if key in ('moves', 'unlinks') and values['phase'] == boundary:
            seen += 1
            if seen == 3:
                os._exit(73)

    action._journal_delta = interrupt
    delete(engine, root, tid, nonce, credential(engine))
    engine.dispose()


def _process(recording, boundary):
    engine, root, tid, _, nonce = recording
    child = multiprocessing.get_context('spawn').Process(
        target=_request, args=(engine.url, root, tid, nonce, boundary))
    child.start()
    child.join(60)
    if child.is_alive():
        child.kill()
        child.join()
        pytest.fail('Retirement child timed out')
    assert child.exitcode == (73 if boundary else 0)


@pytest.mark.parametrize('boundary,prior', [
    ('rename_pending', 'planned'), ('staged', 'rename_pending'),
    ('unlink_pending', 'staged'), ('unlink_confirmed', 'unlink_pending'),
    ('fsync_confirmed', 'unlink_confirmed'), ('retired', 'fsync_confirmed'),
])
def test_death_mid_batch_and_fresh_request(recording, boundary, prior):
    engine, root, tid, _, nonce = recording
    prepare(recording)
    with engine.connect() as db:
        planned = db.execute(text("SELECT relative_path,quarantine_name FROM timelapse_retirement_objects "
                                  "WHERE state<>'originally_absent'")).all()
    originals = {name: (root / name).read_bytes() for name, _ in planned if (root / name).is_file()}
    quarantine = root / '.retirement'
    quarantine.mkdir(mode=0o700, exist_ok=True)
    foreign = [root / 'unrelated.mp4', quarantine / (nonce + '_9999')]
    for path in foreign:
        path.write_bytes(b'outside the plan')
    _process(recording, boundary)
    with engine.connect() as db:
        moves = db.execute(text("SELECT phase FROM timelapse_retirement_moves WHERE kind='file'")).scalars().all()
        unlinks = db.execute(text('SELECT phase FROM timelapse_retirement_unlinks')).scalars().all()
        assert set(unlinks or moves) == {prior}
    missing = moved = 0
    for name, target in planned:
        if name not in originals:
            continue
        source, staged = root / name, quarantine / target
        moved += staged.exists()
        if source.exists() or staged.exists():
            assert source.exists() != staged.exists()
            assert (source if source.exists() else staged).read_bytes() == originals[name]
        else:
            missing += 1
    if boundary == 'staged':
        assert moved == 3
    if boundary == 'unlink_confirmed':
        assert missing == 3
    elif boundary in ('rename_pending', 'staged', 'unlink_pending'):
        assert missing == 0
    _process(recording, None)
    with engine.connect() as db:
        assert db.scalar(text('SELECT state FROM timelapse_retirements')) == 'complete'
        assert db.scalar(text("SELECT count(*) FROM timelapse_retirement_unlinks WHERE phase='retired'")) == len(planned)
        assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='retirement_complete'")) == 1
    assert all(not (root / name).exists() and not (quarantine / target).exists() for name, target in planned)
    assert all(path.read_bytes() == b'outside the plan' for path in foreign)


def test_raw_sql_between_staging_batches(recording, monkeypatch):
    engine, root, tid, _, nonce = recording
    prepare(recording)
    monkeypatch.setattr(action, 'BATCH_SIZE', 2)
    take = action._take_handoff
    changed = []

    def drift(*args):
        plan = take(*args)
        if not changed and sum(row['phase'] == 'staged' for row in plan['moves']) == 2:
            with engine.begin() as db:
                db.execute(text('UPDATE timelapse_retirements SET revision=revision+1'))
            changed.append(True)
        return plan

    monkeypatch.setattr(action, '_take_handoff', drift)
    with pytest.raises(action.RetirementUnavailable) as error:
        action.retire_sealed_lifetime(engine, root, tid, credential(engine), expected_nonce=nonce)
    assert changed and error.value.reason == 'phase_uncertain'
    assert len(list(root.glob('frames_*/*.jpg'))) == 3


def test_short_batch_commits_before_request_budget_ends(recording, monkeypatch):
    engine, root, tid, _, nonce = recording
    prepare(recording)
    budget = VerificationBudget()
    confirm = action._confirm
    seen = []

    def shorten(*args):
        confirm(*args)
        seen.append(True)
        if len(seen) == 2:
            budget.deadline = action.time.monotonic() + .9

    with monkeypatch.context() as patch:
        patch.setattr(action, '_confirm', shorten)
        with pytest.raises(action.RetirementUnavailable) as error:
            action.retire_sealed_lifetime(engine, root, tid, credential(engine), expected_nonce=nonce, budget=budget)
    assert error.value.reason == 'manifest_limit'
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM timelapse_retirement_moves WHERE phase='staged'")) == 2
    delete(engine, root, tid, nonce, credential(engine))


@pytest.mark.parametrize('recording', [60], indirect=True)
def test_delete_statement_budget(recording):
    engine, root, tid, _, nonce = recording
    evidence = credential(engine)
    statements = 0

    def count(*args):
        nonlocal statements
        statements += 1

    event.listen(engine, 'after_cursor_execute', count)
    try:
        delete(engine, root, tid, nonce, evidence)
    finally:
        event.remove(engine, 'after_cursor_execute', count)
    # Before batching the same 60-frame probe took 34,014 / 78,739
    # statements including retries. PostgreSQL also proves catalog identity.
    ceiling = 3500 if engine.dialect.name == 'sqlite' else 5000
    assert 0 < statements < ceiling


def test_different_batch_sizes_share_compiled_statements(recording, monkeypatch):
    engine, root, tid, _, nonce = recording
    prepare(recording)
    monkeypatch.setattr(action, 'BATCH_SIZE', 3)
    apply = action._apply_batch
    sizes = {}

    def observe(batch, plan, fs, indices, step, budget):
        result = apply(batch, plan, fs, indices, step, budget)
        if step == 'rename':
            row = action._indexed(plan, 'objects')[indices[0]]
            if row['relative_path'].endswith('.jpg'):
                sizes[result] = set(engine._compiled_cache)
        return result

    engine.clear_compiled_cache()
    monkeypatch.setattr(action, '_apply_batch', observe)
    action.retire_sealed_lifetime(engine, root, tid, credential(engine), expected_nonce=nonce)
    assert set(sizes) == {2, 3}
    assert sizes[2] == sizes[3]


@pytest.mark.parametrize('step', ['rename', 'unlink'])
def test_second_target_rechecked_after_first_syscall(recording, monkeypatch, step):
    from core.timelapse_staging_fs import StagingFilesystemUnavailable
    engine, root, tid, _, nonce = recording
    prepare(recording)
    with engine.connect() as db:
        frames = db.execute(text("SELECT relative_path, quarantine_name FROM timelapse_retirement_objects "
                                 "WHERE relative_path LIKE 'frames%/frame%.jpg' ORDER BY object_index")).all()
    source, target = frames[1]
    path = root / source if step == 'rename' else root / '.retirement' / target
    apply = action.apply_verified_action
    changed = []

    def change_next(token, **kwargs):
        result = apply(token, **kwargs)
        if token.action == step and not changed:
            assert token.row['relative_path'] == frames[0][0]
            path.write_bytes(b'changed after batch verification')
            changed.append(True)
        return result

    monkeypatch.setattr(action, 'apply_verified_action', change_next)
    with pytest.raises(StagingFilesystemUnavailable):
        action.retire_sealed_lifetime(engine, root, tid, credential(engine), expected_nonce=nonce)
    assert changed and path.read_bytes() == b'changed after batch verification'
