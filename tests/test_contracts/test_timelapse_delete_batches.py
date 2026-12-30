"""Owned recordings and independent processes for sealed retirement batches."""
import errno
import multiprocessing
import os
import resource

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


def _child_engine(url, root):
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
    return engine


def _request(url, root, tid, nonce, boundary):
    engine = _child_engine(url, root)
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


def _process(recording, boundary, target=_request, timeout=60):
    engine, root, tid, _, nonce = recording
    child = multiprocessing.get_context('spawn').Process(
        target=target, args=(engine.url, root, tid, nonce, boundary))
    child.start()
    child.join(timeout)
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


@pytest.mark.parametrize('recording', [200], indirect=True)
def test_slow_verification_commits_and_resumes(recording, monkeypatch):
    engine, root, tid, _, nonce = recording
    prepare(recording)
    evidence = credential(engine)
    foreign = root / 'unrelated.mp4'
    foreign.write_bytes(b'keep')
    with engine.connect() as db:
        paths = db.execute(text("SELECT relative_path, quarantine_name FROM timelapse_retirement_objects "
                                "WHERE state<>'originally_absent'")).all()
    verify, take = action.verify_action, action._take_handoff
    ample_descriptors = _free_descriptors() > 1600
    ticks = 0
    batches = []

    def slow(*args, **kwargs):
        nonlocal ticks
        ticks += 1
        return verify(*args, **kwargs)

    def committed(*args):
        plan = take(*args)
        staged = sum(row['phase'] == 'staged' for row in plan['moves'])
        if staged:
            batches.append(staged)
        return plan

    monkeypatch.setattr(action.time, 'monotonic', lambda: ticks * 3 / 10)
    monkeypatch.setattr(action, 'verify_action', slow)
    monkeypatch.setattr(action, '_take_handoff', committed)
    previous = 0
    for attempt in range(10):
        try:
            action.retire_sealed_lifetime(engine, root, tid, evidence, expected_nonce=nonce)
        except action.RetirementUnavailable as error:
            assert error.reason == 'manifest_limit'
            with engine.connect() as db:
                progress = db.scalar(text("SELECT revision FROM timelapse_retirements"))
            assert batches and 0 < batches[0] <= 100
            if ample_descriptors:
                assert batches[0] == 100
            assert progress > previous
            previous = progress
        else:
            assert attempt > 0
            break
    else:
        pytest.fail('Slow verification did not finish')
    assert foreign.read_bytes() == b'keep'
    assert all(not (root / name).exists() and not (root / '.retirement' / target).exists()
               for name, target in paths)
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM timelapse_retirement_unlinks WHERE phase='retired'")) == len(paths)


@pytest.mark.parametrize('allowance,cost,expected', [
    (10.01, 7.01, 1), (10.01, 10, 1), (60, 59.99, 1), (60, 60, 0),
])
def test_first_verification_at_deadline(recording, monkeypatch, allowance, cost, expected):
    from core.timelapse_staging_fs import StagingFilesystemUnavailable
    engine, root, tid, _, nonce = recording
    prepare(recording)
    evidence = credential(engine)
    verify = action.verify_action
    now = 0

    def slow(*args, **kwargs):
        nonlocal now
        now += cost
        return verify(*args, **kwargs)

    monkeypatch.setattr(action.time, 'monotonic', lambda: now)
    monkeypatch.setattr(action, 'verify_action', slow)
    budget = VerificationBudget()
    budget.deadline = allowance
    with pytest.raises((action.RetirementUnavailable, StagingFilesystemUnavailable)) as error:
        action.retire_sealed_lifetime(engine, root, tid, evidence, expected_nonce=nonce, budget=budget)
    assert error.value.reason == 'manifest_limit'
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM timelapse_retirement_moves WHERE phase='staged'")) == expected


def test_slow_object_does_not_discard_verified_batch(recording, monkeypatch):
    """The third object takes 35 s to read and starts just before the batch's halfway mark."""
    from core.timelapse_staging_fs import StagingFilesystemUnavailable
    engine, root, tid, _, nonce = recording
    prepare(recording)
    evidence = credential(engine)
    verify = action.verify_action
    now, seen, slow_object, progress = 0, 0, None, []

    def slow(fs, row, **kwargs):
        nonlocal now, seen, slow_object
        if kwargs['action'] != 'rename':
            return verify(fs, row, **kwargs)
        seen += 1
        if seen == 3:
            slow_object = row['object_index']
        if row['object_index'] != slow_object:
            now += 14
            return verify(fs, row, **kwargs)
        admit = fs.admit

        def reading():
            nonlocal now
            # The read notices the time limit while it goes on, as a chunked read does.
            fs.admit = admit
            now = min(now + 35, max(now, fs.deadline))
            admit()

        fs.admit = reading
        try:
            return verify(fs, row, **kwargs)
        finally:
            fs.admit = admit

    monkeypatch.setattr(action.time, 'monotonic', lambda: now)
    monkeypatch.setattr(action, 'verify_action', slow)
    for _ in range(12):
        try:
            action.retire_sealed_lifetime(engine, root, tid, evidence, expected_nonce=nonce)
        except (action.RetirementUnavailable, StagingFilesystemUnavailable) as error:
            assert error.reason == 'manifest_limit'
        with engine.connect() as db:
            progress.append(db.scalar(text("SELECT count(*) FROM timelapse_retirement_moves WHERE phase='staged'")))
            if db.scalar(text("SELECT count(*) FROM timelapse_retirement_unlinks WHERE phase='retired'")):
                break
    else:
        pytest.fail(f'The slow object kept the delete from finishing: {progress}')
    assert progress[0] >= 2


@pytest.mark.parametrize('phase', ['rename_pending', 'unlink_pending'])
def test_short_admission_commits_and_resumes(recording, monkeypatch, phase):
    engine, root, tid, _, nonce = recording
    prepare(recording)
    evidence = credential(engine)
    delta = action._journal_delta
    admitted = []
    budget = VerificationBudget()

    def shorten(db, plan, key, values, **kwargs):
        delta(db, plan, key, values, **kwargs)
        if values.get('phase') == phase:
            admitted.append(kwargs['index'])
            if len(admitted) == 2:
                budget.deadline = action.time.monotonic() + 2

    with monkeypatch.context() as patch:
        patch.setattr(action, '_journal_delta', shorten)
        with pytest.raises(action.RetirementUnavailable) as error:
            action.retire_sealed_lifetime(engine, root, tid, evidence, expected_nonce=nonce, budget=budget)
    assert error.value.reason == 'manifest_limit'
    table = 'timelapse_retirement_moves' if phase == 'rename_pending' else 'timelapse_retirement_unlinks'
    with engine.connect() as db:
        pending = db.execute(text('SELECT object_index FROM ' + table + ' WHERE phase=:phase'),
                             {'phase': phase}).scalars().all()
    assert len(admitted) == 2 and sorted(pending) == sorted(admitted)
    delete(engine, root, tid, nonce, evidence)


def _free_descriptors():
    directory = '/proc/self/fd' if os.path.isdir('/proc/self/fd') else '/dev/fd'
    return resource.getrlimit(resource.RLIMIT_NOFILE)[0] - len(os.listdir(directory))


def _limited_request(url, root, tid, nonce, boundary):
    engine = _child_engine(url, root)
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
    apply = action._apply_batch
    checked = []

    def observe(batch, plan, fs, indices, step, budget):
        free = _free_descriptors()

        def opening(*args, **kwargs):
            remaining = _free_descriptors()
            assert remaining >= max(128, free - free // 2)
            checked.append(step)
            return batch(*args, **kwargs)

        count = apply(opening, plan, fs, indices, step, budget)
        if len(checked) == 1:
            budget.deadline = action.time.monotonic() + 2
        return count

    action._apply_batch = observe
    evidence = credential(engine)
    previous = 0
    for attempt in range(10):
        try:
            delete(engine, root, tid, nonce, evidence)
        except action.RetirementUnavailable as error:
            assert error.reason == 'manifest_limit'
            with engine.connect() as db:
                revision = db.scalar(text('SELECT revision FROM timelapse_retirements'))
            assert revision > previous
            previous = revision
        else:
            assert attempt and set(checked) == {'rename', 'unlink'}
            break
    else:
        pytest.fail('Low descriptor limit prevented deletion')
    engine.dispose()


@pytest.mark.parametrize('recording', [300], indirect=True)
def test_low_descriptor_limit(recording):
    engine, root, *_ = recording
    prepare(recording)
    _process(recording, None, _limited_request, timeout=360)
    with engine.connect() as db:
        assert db.scalar(text("SELECT state FROM timelapse_retirements")) == 'complete'
        assert db.scalar(text("SELECT count(*) FROM timelapse_retirement_objects "
                              "WHERE state='retired' AND relative_path LIKE '%.jpg'")) == 300
    assert not list(root.glob('frames_*')) and not list(root.glob('encode_*.mp4'))


@pytest.mark.parametrize('failure', [errno.EMFILE, errno.ENFILE])
@pytest.mark.parametrize('recording', [10], indirect=True)
def test_descriptor_exhaustion_releases_quarter(recording, monkeypatch, failure):
    engine, root, tid, _, nonce = recording
    prepare(recording)
    verify, take = action.verify_action, action._take_handoff
    tokens, committed = [], []

    def exhaust(*args, **kwargs):
        if len(tokens) == 8 and not committed:
            raise OSError(failure, 'descriptor exhaustion')
        before = _free_descriptors()
        token = verify(*args, **kwargs)
        if token.row['kind'] == 'file':
            expected = 5 if token.action == 'unlink' else 7 if token.row['relative_path'].endswith('.jpg') else 4
            assert before - _free_descriptors() == token.descriptor_count == expected
        tokens.append(token)
        return token

    def observe(*args):
        plan = take(*args)
        if tokens and not committed:
            assert [t.closed for t in tokens] == [False] * 6 + [True] * 2
            committed.extend(row['object_index'] for row in plan['moves'] if row['phase'] == 'staged')
            assert committed == [t.row['object_index'] for t in tokens[:6]]
        return plan

    monkeypatch.setattr(action, 'verify_action', exhaust)
    monkeypatch.setattr(action, '_take_handoff', observe)
    delete(engine, root, tid, nonce, credential(engine))
    assert committed and [t.row for t in tokens[6:8]] == [t.row for t in tokens[8:10]]
    assert all(t.closed for t in tokens)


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
    # One step takes 3,347 on SQLite; a machine that needs a second ten-second step adds about 170.
    ceiling = 4000 if engine.dialect.name == 'sqlite' else 5000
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
