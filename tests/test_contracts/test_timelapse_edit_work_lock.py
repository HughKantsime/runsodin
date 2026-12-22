"""B256: real edit journal, locks, pipes and parent checks. Only workers are synthetic."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import logging
import os
import re
import time

import pytest
from sqlalchemy import select, text

from core import sender_process_group as groups
from core.media_derivative_capability import complete_derivative_transport
from core.media_probe_capability import probe_owned_media
from core.media_process_dispatch import prepare
from core.timelapse_derivative_timing import frame_plan
from core.timelapse_manifest import ManifestUnavailable
from core.timelapse_media_errors import EditUnavailable, RetirementUnavailable
from core.timelapse_media_lock import MediaGuardBusy, MediaGuardUnavailable, acquire_media_guard, acquire_work_guard
from core.timelapse_media_worker import file_facts, read_message
from core.timelapse_publication_schema import publications
from core.timelapse_recipes import make_recipe, recipe_from_row
from core.timelapse_request_budget import VerificationBudget
from modules.archives import timelapse_edit, timelapse_recovery
from modules.archives.timelapse_lifetime_prepare import prepare_request_lifetime_retirement
from tests.test_contracts.test_timelapse_edit_publication import edit, run
from tests.test_contracts.test_timelapse_lifetime_action import credential
from tests.test_contracts.test_timelapse_route_activation import (
    activated, encoder, frame_writer, owned_runtime, prepared_source, review_db,
)
from tests.test_contracts.test_timelapse_work_lock import fresh_diagnostics, ticket


@pytest.fixture
def other_thread():
    with ThreadPoolExecutor(max_workers=1) as pool:
        yield pool


def workers(edit, monkeypatch, other_thread, during):
    service, engine, root, tid, *_ = edit
    calls = []

    def free_folder():
        with acquire_media_guard(root, tid), pytest.raises(MediaGuardBusy):
            acquire_work_guard(root, tid)

    class Group:
        def __init__(self, argv, *, media, channels, defer_start, startup_seconds):
            assert defer_start and media.guard.name == 'work.lock'
            with pytest.raises(MediaGuardBusy):
                acquire_media_guard(root, tid)
            self._media_capability = media
            _, self.copies, _ = prepare(media, argv)
            self.reader = os.dup(channels['input'])
            self.result = os.dup(channels['result'])

        def child(self):
            try:
                message = read_message(self.reader, time.monotonic() + 5, 8192)
                source = self.copies[1]
                assert file_facts(source) == message['source']
                data = os.pread(source, 100, 0)
                count = int(data.split(b':')[1]) if data.startswith(b'synthetic:') else 3
                reply = dict(operation_id=message['operation_id'])
                if len(self.copies) == 3:
                    recipe = recipe_from_row(dict(message['recipe'], kind=message['kind']))
                    frames = len(frame_plan(recipe, count))
                    output = self.copies[2]
                    os.write(output, f'synthetic:{frames}'.encode())
                    os.fsync(output)
                    reply.update(recipe=message['recipe'], kind=recipe.kind, source_frame_count=count,
                                 frame_count=frames, output=file_facts(output))
                else:
                    reply.update(source=message['source'], metadata=dict(count=count, width=40, height=40))
                os.write(self.result, (json.dumps(reply) + '\n').encode())
            finally:
                os.close(self.result)

        def arm(self):
            assert engine.pool.checkedout() == 0
            other_thread.submit(free_folder).result()
            calls.append('transcode' if len(self.copies) == 3 else 'probe')
            self.future = other_thread.submit(self.child)
            return groups.GroupLaunch(True, True, 'synthetic')

        def wait_worker(self, deadline):
            self.future.result()
            other_thread.submit(free_folder).result()
            completion = during(len(calls), deadline)
            return completion if completion is not None else groups.GroupCompletion(True, 'synthetic')

        def retire(self):
            if self.copies:
                for fd in (*self.copies, self.reader):
                    os.close(fd)
                self.copies = ()
            return groups.GroupRetirement(True, 'synthetic', channels_closed=True)

    # Replace the older fixture's whole-transport seams with the production transports.
    monkeypatch.setattr(service, 'probe_owned_media', probe_owned_media)
    monkeypatch.setattr(service, 'complete_derivative_transport', complete_derivative_transport)
    monkeypatch.setattr(service, 'OwnedSenderGroup', Group)
    monkeypatch.setattr(groups, 'OwnedSenderGroup', Group)
    return calls


def operation(engine):
    with engine.connect() as db:
        return dict(db.execute(select(publications).where(
            publications.c.operation_id == 'a' * 32)).mappings().one())


@pytest.mark.parametrize('kind', ['trim', 'speed'])
def test_all_runs_and_journal_steps(edit, activated, frame_writer, review_db, monkeypatch, other_thread, caplog, kind):
    client, engine, root, tid, nonce, token = activated
    writer = frame_writer[0]
    ready = run(edit, 'c' * 32, recipe=make_recipe('speed', multiplier=2))['result_tid']
    capturing = ticket(writer, review_db, 78, 445)
    review_db.commit()
    headers = {'Authorization': 'Bearer ' + token}
    steps = []

    def held():
        with pytest.raises(MediaGuardBusy):
            acquire_media_guard(root, tid)
        with pytest.raises(MediaGuardBusy):
            acquire_work_guard(root, tid)

    def observe(name):
        original = getattr(timelapse_edit.EditJournal, name)

        def checked(journal, *args, **kwargs):
            other_thread.submit(held).result()
            journal.guard.assert_root_identity(journal.root_identity)
            steps.append(args[2] if name == 'advance' else name)
            return original(journal, *args, **kwargs)

        monkeypatch.setattr(timelapse_edit.EditJournal, name, checked)

    for name in ('admit', 'load', 'advance', '_authorize', 'receipt', '_private', 'open_file', '_verify'):
        observe(name)

    def during(number, deadline):
        if number != 2:
            return
        assert writer.capture_frame(78, capturing.timelapse_id, nonce=capturing.nonce, job_id=445)
        assert client.get(f'/timelapses/{ready}/stream', headers=headers).status_code == 200
        assert client.get(f'/timelapses/{tid}/stream', headers=headers).status_code == 200
        before = operation(engine)
        assert (before['phase'], before['state']) == ('worker_admitted', 'active')
        if kind == 'speed':
            result = before['result_tid']
            with engine.connect() as db:
                assert db.scalar(text('SELECT status FROM timelapses WHERE id=:id'), dict(id=result)) == 'encoding'
            response = client.get(f'/timelapses/{result}/stream', headers=headers)
            assert response.status_code == 503 and 'writer_active' in response.text
        response = client.delete(f'/timelapses/{tid}', headers={**headers, 'If-Match': f'"{nonce}"'})
        assert response.status_code == 503 and 'writer_active' in response.text
        assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
        assert timelapse_recovery._skipped_work_sweeps == 1
        assert operation(engine) == before

    calls = workers(edit, monkeypatch, other_thread, during)
    caplog.set_level(logging.INFO, logger='odin.timelapse')
    recipe = make_recipe('speed', multiplier=2) if kind == 'speed' else None
    receipt = run(edit, recipe=recipe)
    assert calls == ['probe', 'transcode'] + ['probe'] * 5
    assert [step for step in steps if step not in ('load', '_authorize', 'open_file')] == [
        'admit', 'private_created', 'worker_admitted', 'output_ready', 'publish_pending', '_private',
        '_verify', 'published', 'complete', 'receipt']
    assert timelapse_edit.execute_edit(engine, root, tid, edit[-1], 'a' * 32, lookup=True) == receipt
    assert len(calls) == 8 and calls[-1] == 'probe'
    lines = [s for s in caplog.messages if s.startswith('Timelapse edit seconds')]
    assert len(lines) == 2
    for line, runs in zip(lines, (7, 1)):
        assert re.fullmatch(r'Timelapse edit seconds folder=\d+\.\d{3} child=\d+\.\d{3} wait=\d+\.\d{3} runs=' + str(runs), line)


@pytest.mark.parametrize('number,phase', [(2, 'worker_admitted'), (4, 'output_ready')])
@pytest.mark.parametrize('raises', [True, False])
def test_interrupted_run(edit, frame_writer, monkeypatch, other_thread, caplog, number, phase, raises):
    service, engine, root, tid, *_ = edit
    writer = frame_writer[0]
    held = []
    journals = []
    work = service.EditJournal.work

    def observe(journal, *args):
        journals.append(journal)
        return work(journal, *args)

    monkeypatch.setattr(service.EditJournal, 'work', observe)

    def interrupt(index, deadline):
        if index != number:
            return
        before = operation(engine)
        assert before['phase'] == phase
        assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
        assert operation(engine) == before
        held.append(other_thread.submit(acquire_media_guard, root, tid).result())
        # Give a successful worker only a short real flock wait. A failed worker has no time left.
        journals[0].deadline = time.monotonic() + (0 if raises else .1)
        if raises:
            raise ValueError('Worker deadline')

    workers(edit, monkeypatch, other_thread, interrupt)
    try:
        if raises:
            with pytest.raises(ValueError, match='Worker deadline'):
                run(edit)
        else:
            with pytest.raises(EditUnavailable):
                run(edit)
        warnings = [s for s in caplog.messages if 'media_guard_lost_after_run' in s]
        assert len(warnings) == int(not raises)
        with pytest.raises(MediaGuardUnavailable):
            journals[0].guard.assert_owned()
        assert operation(engine)['phase'] == phase and operation(engine)['state'] == 'active'
        with acquire_work_guard(root, tid):
            pass
    finally:
        for guard in held:
            guard.close()
    assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
    assert operation(engine)['state'] == 'abandoned'


def test_private_parent_rechecked_before_publish(edit, monkeypatch, other_thread):
    _, engine, root, *_ = edit

    def replace(index, deadline):
        if index == 5:
            private = root / operation(engine)['private_directory']
            private.rename(root / 'moved')
            private.mkdir(mode=0o700)

    workers(edit, monkeypatch, other_thread, replace)
    with pytest.raises(ManifestUnavailable):
        run(edit)
    assert operation(engine)['phase'] == 'publish_pending'
    assert (root / 'moved/output.mp4').is_file()
    assert not list(root.glob('trim_*.mp4'))


def test_exclusive_writer_refuses_preflight(edit):
    _, engine, root, *_ = edit
    with next(root.glob('encode_*.mp4')).open('rb') as source:
        fcntl.flock(source, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RetirementUnavailable) as caught:
            run(edit)
        assert caught.value.reason == 'writer_active'
    with engine.connect() as db:
        assert db.scalar(select(publications.c.phase).where(publications.c.kind == 'trim')) is None


def assert_no_edit(engine, root):
    with engine.connect() as db:
        assert db.scalar(select(publications.c.phase).where(publications.c.operation_id == 'a' * 32)) is None
    assert not (root / ('publish_' + 'a' * 32)).exists()
    assert not list(root.glob('trim_*.mp4'))


def test_delete_source_during_preflight(edit, activated, monkeypatch, other_thread):
    client, engine, root, tid, nonce, token = activated

    def delete(number, deadline):
        assert number == 1
        response = client.delete(f'/timelapses/{tid}', headers={
            'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'})
        assert response.status_code == 204

    calls = workers(edit, monkeypatch, other_thread, delete)
    with pytest.raises(ValueError, match='Readonly probe source changed'):
        run(edit)
    assert calls == ['probe']
    assert_no_edit(engine, root)


def test_preflight_holds_shared_source_lock(edit, monkeypatch, other_thread):
    with next(edit[2].glob('encode_*.mp4')).open('rb') as source:
        def contend(number, deadline):
            if number == 1:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(source, fcntl.LOCK_EX | fcntl.LOCK_NB)

        calls = workers(edit, monkeypatch, other_thread, contend)
        assert run(edit)['playback_available']
        assert calls[0] == 'probe'
        fcntl.flock(source, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_renamed_source_refused_before_admit(edit, monkeypatch):
    service, engine, root, tid, *_ = edit
    source = next(root.glob('encode_*.mp4'))

    # Return a successful probe so only the journal's own name/ctime proof can catch the rename.
    def probe(guard, fd, facts, deadline, identifier, *, unlocked):
        with unlocked(), acquire_media_guard(root, tid):
            assert file_facts(fd) == facts
            source.rename(root / 'moved.mp4')
            return dict(count=3, width=40, height=40)

    monkeypatch.setattr(service, 'probe_owned_media', probe)
    with pytest.raises((ValueError, FileNotFoundError)):
        run(edit)
    assert (root / 'moved.mp4').is_file()
    assert_no_edit(engine, root)


@pytest.mark.parametrize('finish_delete', [False, True])
def test_receipt_rechecks_deleted_speed_result(edit, activated, monkeypatch, other_thread, finish_delete):
    client, engine, root, tid, _, token = activated
    receipt = run(edit, recipe=make_recipe('speed', multiplier=2))
    result, nonce = receipt['result_tid'], receipt['result_nonce']

    def delete(number, deadline):
        assert number == 1
        if finish_delete:
            response = client.delete(f'/timelapses/{result}', headers={
                'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'})
            assert response.status_code == 204
        else:
            # The file still verifies between the deletion commit and physical removal.
            prepare_request_lifetime_retirement(engine, root, result, credential(engine),
                                                expected_nonce=nonce, budget=VerificationBudget())
            assert next(root.glob('speed_*.mp4')).is_file()

    calls = workers(edit, monkeypatch, other_thread, delete)
    with pytest.raises(ValueError, match='Readonly probe source changed' if finish_delete else 'Timelapse edit could not be confirmed'):
        timelapse_edit.execute_edit(engine, root, tid, edit[-1], receipt['operation_id'], lookup=True)
    assert calls == ['probe']


@pytest.mark.parametrize('number,error', [(1, 'Readonly probe exit unconfirmed'), (2, 'Derivative completion unconfirmed')])
def test_abnormal_exit_at_deadline(edit, monkeypatch, other_thread, caplog, number, error):
    probe = timelapse_edit.EditJournal.probe

    def short_probe(journal, *args):
        # Run 2 also has to pass the source recheck, the admission and the set-up inside this deadline.
        journal.deadline = time.monotonic() + (.5 if number == 1 else 5)
        return probe(journal, *args)

    def finish(index, deadline):
        if index == number:
            time.sleep(max(0, deadline - time.monotonic()))
            return groups.GroupCompletion(False, 'abnormal exit')

    monkeypatch.setattr(timelapse_edit.EditJournal, 'probe', short_probe)
    calls = workers(edit, monkeypatch, other_thread, finish)
    with pytest.raises(ValueError, match=error):
        run(edit)
    assert len(calls) == number
    assert not any('media_guard_lost_after_run' in message for message in caplog.messages)


def test_folder_timeout_preserves_busy_work_count(edit, frame_writer, monkeypatch, other_thread, caplog):
    _, engine, root, tid, *_ = edit
    monkeypatch.setattr(timelapse_recovery, 'LOCK_WAIT_SECONDS', .05)

    def sweep():
        return timelapse_recovery.recover_publications(frame_writer[0].SessionLocal, root)

    def warnings():
        return [message for message in caplog.messages if 'operations alone' in message]

    def contend(number, deadline):
        if number != 2:
            return
        assert sweep() and sweep()
        with acquire_media_guard(root, tid):
            assert not sweep()
        assert timelapse_recovery._skipped_work_sweeps == 2 and not warnings()
        assert sweep()
        assert len(warnings()) == 1 and '3 checks' in warnings()[0]
        with acquire_media_guard(root, tid):
            assert not sweep()
        assert len(warnings()) == 1
        assert operation(engine)['phase'] == 'worker_admitted'

    workers(edit, monkeypatch, other_thread, contend)
    assert run(edit)['playback_available']
    assert sweep() and timelapse_recovery._skipped_work_sweeps == 0
    assert len(warnings()) == 1


def test_exclusive_writer_returns_503(edit, activated):
    client, engine, root, tid, nonce, token = activated
    with next(root.glob('encode_*.mp4')).open('rb') as source:
        fcntl.flock(source, fcntl.LOCK_EX | fcntl.LOCK_NB)
        response = client.post(f'/timelapses/{tid}/trim',
                               headers={'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'},
                               json={'operation_id': 'a' * 32, 'end_seconds': .09})
    assert response.status_code == 503
    assert_no_edit(engine, root)
