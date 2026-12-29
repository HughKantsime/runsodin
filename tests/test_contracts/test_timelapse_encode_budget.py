"""Frame-based encode limits, including the first hash and interrupted publication."""
import ast
import inspect
import json
import logging
import os
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import select, text

from core import media_derivative_capability, media_poster_capability, media_probe_capability
from core import timelapse_media_worker as worker
from core.media_process_capability import MediaEncodeCapability, complete_media_transport, identity
from core.sender_process_group import GroupCompletion, GroupLaunch, GroupRetirement, OwnedSenderGroup
from core.timelapse_publication_schema import bindings, facts, publications
from modules.archives import timelapse_encode, timelapse_recovery
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_timelapse_device_renumber import review_db
from tests.test_contracts.test_timelapse_encoder_publication import encode, encoder, frame_writer, owned_runtime
from tests.test_contracts.test_timelapse_media_transport import media
from tests.test_contracts.test_timelapse_work_lock import synthetic_worker


def test_frame_budgets():
    for frames, codec, parent in [(0, 290, 300), (10, 295, 306), (3488, 2034, 2392.8),
                                  (24000, 12290, 14400), (10**400, 13800, 14400)]:
        assert worker.worker_budget_seconds(frames) == codec
        assert worker.parent_budget_seconds(frames) == parent
    for budget in (worker.worker_budget_seconds, worker.parent_budget_seconds):
        for invalid in (-1, True, 1.0, '3', None):
            with pytest.raises(ValueError):
                budget(invalid)


def manifest(frames):
    return dict(operation_id='a' * 32, recipe_version=1, encode_fps=30, frames=frames)


@pytest.mark.parametrize('parse, codec', [(20, 280), (20, 2015), (290, 0)])
def test_worker_clock(media, monkeypatch, parse, codec):
    cap, ns, out, root = media
    frame = root / 'frame'
    frame.write_bytes(b'jpeg')
    frame.chmod(0o600)
    with frame.open('rb') as source:
        receipt = worker.file_facts(source.fileno())
    value = manifest([dict(number=n, name=f'frame_{n:06d}.jpg', facts=receipt) for n in range(1, 3489)])
    now = 100
    process = Mock(stdin=open(os.devnull, 'wb'))
    process.poll.return_value = None

    def read(fd, deadline, limit):
        nonlocal now
        assert deadline == 390
        now += parse
        return value

    def wait(timeout):
        nonlocal now
        if process.kill.called:
            return -1
        assert timeout == 2034 - parse
        if codec > timeout:
            raise subprocess.TimeoutExpired('codec', timeout)
        now += codec
        process.poll.return_value = 0
        os.write(out, b'mp4')
        return 0

    process.wait.side_effect = wait
    launch = Mock(return_value=process)
    monkeypatch.setattr(worker, 'sys', SimpleNamespace(platform='linux'))
    monkeypatch.setattr(worker, 'time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(worker, 'read_message', read)
    monkeypatch.setattr(worker, 'read_frame', Mock(return_value=b'jpeg'))
    monkeypatch.setattr(worker, 'subprocess', SimpleNamespace(
        Popen=launch, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL, run=Mock(return_value=SimpleNamespace(returncode=0))))
    stream = dict(codec_type='video', codec_name='h264', width=40, height=40, nb_read_frames=3488)
    monkeypatch.setattr(worker, 'bounded_probe', Mock(return_value=json.dumps({'streams': [stream]})))
    reader, writer = os.pipe()
    try:
        args = (0, writer, *cap.descriptors)
        if parse == 290:
            with pytest.raises(ValueError, match='Media deadline'):
                worker.run(*args)
            launch.assert_not_called()
        elif codec > 2000:
            with pytest.raises(subprocess.TimeoutExpired):
                worker.run(*args)
            process.kill.assert_called_once()
            assert process.wait.call_count == 2
        else:
            worker.run(*args)
            assert worker.read_frame.call_count == 6976
            assert worker.bounded_probe.call_args.kwargs['deadline'] == 2134
            assert worker.subprocess.run.call_args.kwargs['timeout'] == 1734
            assert json.loads(os.read(reader, 8192))['frame_count'] == 3488
            process.kill.assert_not_called()
    finally:
        process.stdin.close()
        os.close(reader)
        os.close(writer)


def test_transport_deadlines_and_rehash(media):
    cap, ns, out, root = media
    frames = []
    for n in (1, 2):
        path = root / 'frames' / f'frame_{n:06d}.jpg'
        path.write_bytes(b'jpeg')
        path.chmod(0o600)
        with path.open('rb') as source:
            frames.append(dict(number=n, name=path.name, facts=worker.file_facts(source.fileno())))
    group = Mock()
    group._media_capability = MediaEncodeCapability.from_receipts(cap.guard, ns, out, identity(ns), identity(out))
    a, b = os.pipe()
    c, d = os.pipe()
    parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY)

    def arm():
        os.write(out, b'mp4')
        result = dict(operation_id='a' * 32, recipe_version=1, encode_fps=30, frame_count=2, output=worker.file_facts(out))
        os.write(d, (json.dumps(result) + '\n').encode())
        return GroupLaunch(True, True, 'started')

    group.arm.side_effect = arm
    group.wait_worker.return_value = GroupCompletion(True, 'done')
    group.retire.return_value = GroupRetirement(True, 'done', channels_closed=True)
    kwargs = dict(input_writer=b, result_reader=c, namespace_fd=ns, output_fd=out,
                  private_parent_fd=parent, private_parent_facts=identity(parent))
    try:
        for delta in (-1, 0, 14401):
            with pytest.raises(ValueError, match='Media transport limit'):
                complete_media_transport(group, manifest(frames), deadline=time.monotonic() + delta, **kwargs)
        group.arm.assert_not_called()
        deadline = time.monotonic() + 2000
        assert complete_media_transport(group, manifest(frames), deadline=deadline, **kwargs) == worker.file_facts(out)
        group.wait_worker.assert_called_once_with(deadline, max_wait_seconds=14400)
        group.retire.assert_called_once()
    finally:
        for fd in (a, b, c, d, parent):
            os.close(fd)


def test_sender_wait_cap():
    def accepted(seconds, **kwargs):
        with OwnedSenderGroup([sys.executable, '-c', 'pass'], defer_start=True) as group:
            assert group.arm().worker_started
            return group.wait_worker(time.monotonic() + seconds, **kwargs).worker_exited_normally

    assert accepted(2000, max_wait_seconds=14400)
    for invalid in (0, -1, True, '300', float('nan'), float('inf'), 14401):
        assert not accepted(2, max_wait_seconds=invalid)
    assert not accepted(301, max_wait_seconds=300)
    for caller in (media_probe_capability, media_derivative_capability, media_poster_capability):
        tree = ast.parse(inspect.getsource(caller))
        call, = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, 'attr', '') == 'wait_worker']
        assert not call.keywords and len(call.args) == 1
        assert not accepted(301)
    assert accepted(300)


def extend_capture(db, root, count):
    """Batch copies of one published JPEG receipt, each with its own file identity."""
    original = db.execute(select(publications).where(publications.c.frame_number == 1)).mappings().one()
    saved = db.execute(select(facts).where(facts.c.operation_id == original['operation_id'])).mappings().all()
    first = root / original['destination_path']
    payload = first.read_bytes()
    rows, receipts = [], []
    for number in range(11, count + 8):  # The fixture already published 1, 3 and 10.
        path = first.with_name(f'frame_{number:06d}.jpg')
        path.write_bytes(payload)
        path.chmod(0o600)
        with path.open('rb') as source:
            actual = worker.file_facts(source.fileno())
        identifier = f'{number:032x}'
        private = 'publish_' + identifier
        rows.append(dict(original, operation_id=identifier, frame_number=number, private_directory=private,
                         destination_path=str(path.relative_to(root)), published_ctime_ns=actual['ctime_ns']))
        for fact in saved:
            record = dict(fact, operation_id=identifier)
            if fact['role'] == 'private_root':
                record['relative_path'] = private
            if fact['role'] == 'output':
                record.update(actual)
            if fact['role'] == 'private_creation':
                record['inode'] = actual['inode']
            receipts.append(record)
    db.execute(bindings.update().values(next_number=count + 8))
    db.execute(publications.insert(), rows)
    db.execute(facts.insert(), receipts)
    db.execute(text('UPDATE timelapses SET frame_count=1'))
    db.commit()


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize('count, budget', [(10, 306), (3488, 2392.8)])
def test_inventory_transport_and_output_ready_recovery(encoder, review_db, monkeypatch, caplog, count, budget):
    writer, tid, root, _, module, orders = encoder
    extend_capture(review_db, root, count)
    caplog.set_level(logging.INFO, logger='odin.timelapse')
    now = 100
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: now))
    verify = module.EncodeJournal._verify
    transport = module.complete_media_transport
    seen = []

    def check_first_hash(journal, *args, **kwargs):
        nonlocal now
        if not seen:
            seen.append(journal)
            now += 301
            assert journal.deadline == 100 + budget
        return verify(journal, *args, **kwargs)

    def check_transport(group, value, **kwargs):
        assert len(value['frames']) == count
        assert kwargs['deadline'] == 401 + budget
        return transport(group, value, **kwargs)

    monkeypatch.setattr(worker, 'time', module.time)
    monkeypatch.setattr(module.EncodeJournal, '_verify', check_first_hash)
    monkeypatch.setattr(module, 'complete_media_transport', check_transport)
    with monkeypatch.context() as patch:
        patch.setattr(module.EncodeJournal, 'resume', lambda *args: False)
        assert not encode(encoder)
    assert len(orders) == 1
    seen[0]._budget_sources(2)
    assert seen[0].deadline == 401 + budget
    with writer.SessionLocal() as db:
        assert db.scalar(select(publications.c.phase).where(publications.c.kind == 'encode')) == 'output_ready'

    now = 5000
    recover = module.EncodeJournal._recover_sources

    def check_recovery(journal, *args):
        nonlocal now
        assert journal.deadline == 5000 + budget
        now += 301
        return recover(journal, *args)

    monkeypatch.setattr(module.EncodeJournal, '_recover_sources', check_recovery)
    assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
    with writer.SessionLocal() as db:
        assert db.execute(text('SELECT status, frame_count FROM timelapses WHERE id=:id'), {'id': tid}).one() == ('ready', count)
    assert len(orders) == 1
    assert any('resumed=1' in m and m.endswith(f'frames={count} limit={budget:.1f}') for m in caplog.messages)


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize('count', [0, 3488, 30000])
def test_full_wait_after_slow_preparation(encoder, monkeypatch, count):
    _, _, root, _, module, _ = encoder
    now = time.monotonic()
    budget = worker.parent_budget_seconds(count)
    codec = worker.worker_budget_seconds(count)
    budget_sources = module.EncodeJournal._budget_sources
    journals, waits = [], []

    def inventory_budget(journal, actual):
        nonlocal now
        # Keep the real three-frame transport valid even at the budget extremes.
        budget_sources(journal, count)
        if not journals:
            journals.append(journal)
            now += budget - codec + 1

    def wait(fd, deadline):
        nonlocal now
        waits.append((deadline, deadline - now))
        now += 1

    monkeypatch.setattr(module.EncodeJournal, '_budget_sources', inventory_budget)
    synthetic_worker(monkeypatch, root, wait)
    with monkeypatch.context() as patch:
        patch.setattr(time, 'monotonic', lambda: now)
        assert encode(encoder)
    (deadline, remaining), = waits
    assert codec + worker.PARENT_OVERHEAD_SECONDS <= remaining <= worker.MAX_PARENT_BUDGET_SECONDS
    assert remaining == pytest.approx(budget)
    assert journals[0].deadline == deadline  # Normal publication gets no third budget.


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_expired_preparation_does_not_launch(encoder, monkeypatch):
    _, _, _, _, module, orders = encoder
    now = 100
    advance = module.EncodeJournal._advance

    def delay(journal, identifier, expected, target, **kwargs):
        nonlocal now
        result = advance(journal, identifier, expected, target, **kwargs)
        if target == 'worker_admitted':
            now = journal.deadline + 1
        return result

    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(worker, 'time', module.time)
    monkeypatch.setattr(module.EncodeJournal, '_advance', delay)
    assert not encode(encoder)
    assert not orders


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_recovery_gets_full_budget_after_loading_receipts(encoder, monkeypatch):
    writer, _, root, _, module, orders = encoder
    with monkeypatch.context() as patch:
        patch.setattr(module.EncodeJournal, 'resume', lambda *args: False)
        assert not encode(encoder)

    now = 100
    load = module.EncodeJournal.load
    recover = module.EncodeJournal._recover_sources
    waits = []

    def slow_load(journal, identifier):
        nonlocal now
        result = load(journal, identifier)
        now += 20
        return result

    def check(journal, *args):
        waits.append(journal.deadline - now)
        return recover(journal, *args)

    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(worker, 'time', module.time)
    monkeypatch.setattr(module.EncodeJournal, 'load', slow_load)
    monkeypatch.setattr(module.EncodeJournal, '_recover_sources', check)
    assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
    assert waits == pytest.approx([worker.parent_budget_seconds(3)])
    assert len(orders) == 1
