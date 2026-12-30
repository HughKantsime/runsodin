"""The DELETE response distinguishes a resumable time limit from a size limit."""
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from core import timelapse_request_budget, timelapse_staging_fs
from core.timelapse_drain_fs import DrainFilesystemUnavailable
from core.timelapse_manifest import ManifestUnavailable, MemberMismatch
from core.timelapse_media_lock import MediaGuardUnavailable, acquire_media_guard
from modules.archives import timelapse_lifetime_prepare as preparation
from modules.archives import timelapse_lifetime_action as action, timelapse_recovery_evidence
from tests.test_contracts.test_timelapse_device_renumber import (
    activated, encoder, frame_writer, native_engine, owned_postgres, owned_runtime,
    pg_engine, prepared_source, pytestmark, review_db,
)
from tests.test_contracts.test_timelapse_lifetime_membership import files
from tests.test_contracts.test_timelapse_lock_hold import briefly_held


@pytest.mark.parametrize('boundary,elapsed,phase', [
    ('_confirm', 59, 'staged'),
    ('verify_action', 61, 'rename_pending'),
], ids=['batch-reserve', 'deadline'])
def test_delete_continues_after_time_limit(activated, monkeypatch, boundary, elapsed, phase):
    client, engine, root, tid, nonce, token = activated
    headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
    path = f'/timelapses/{tid}'
    original = getattr(action, boundary)
    offset = 0
    clock = SimpleNamespace(monotonic=lambda: time.monotonic() + offset)

    def spend_time(*args, **kwargs):
        nonlocal offset
        result = original(*args, **kwargs)
        offset = elapsed
        return result

    with monkeypatch.context() as patch:
        patch.setattr(timelapse_request_budget, 'time', clock)
        patch.setattr(action, 'time', clock)
        patch.setattr(action, boundary, spend_time)
        response = client.delete(path, headers=headers)
    assert response.status_code == 503
    with engine.connect() as db:
        assert db.scalar(text('SELECT count(*) FROM timelapse_retirement_moves WHERE phase=:phase'), {'phase': phase}) > 0
    detail = 'ODIN needs more time to delete this recording. Try again to continue where it stopped.'
    assert response.json() == {
        'detail': detail,
        'error': {'code': 'timelapse_delete_continues', 'detail': detail, 'retriable': True},
    }
    assert response.headers['Retry-After'] == '1'
    assert client.delete(path, headers=headers).status_code == 204


def test_delete_size_limit_is_not_a_continuation(activated, monkeypatch):
    client, engine, root, tid, nonce, token = activated
    monkeypatch.setattr(timelapse_recovery_evidence, 'MAX_BYTES', 1)
    response = client.delete(f'/timelapses/{tid}', headers={
        'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'})
    assert response.status_code == 503
    assert response.json()['detail'] == 'Timelapse retirement refused: manifest_limit'
    assert response.json().get('error', {}).get('code') != 'timelapse_delete_continues'
    assert 'Retry-After' not in response.headers


def delete(activated):
    client, _, _, tid, nonce, token = activated
    return client.delete(f'/timelapses/{tid}', headers={
        'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'})


def assert_plain_limit(response):
    assert response.status_code == 503
    assert response.json()['detail'] == 'Timelapse retirement refused: manifest_limit'
    assert response.json().get('error', {}).get('code') != 'timelapse_delete_continues'
    assert 'Retry-After' not in response.headers


def test_deadline_during_initial_verification(activated, monkeypatch):
    _, engine, root, _, _, _ = activated
    before = files(root)
    capture = preparation._capture

    def spend_time(*args, **kwargs):
        manifest = capture(*args, **kwargs)
        monkeypatch.setattr(timelapse_request_budget, 'time', SimpleNamespace(monotonic=lambda: time.monotonic() + 61))
        return manifest

    monkeypatch.setattr(preparation, '_capture', spend_time)
    response = delete(activated)
    with engine.connect() as db:
        assert db.scalar(text('SELECT count(*) FROM timelapse_retirements')) == 0
    assert files(root) == before
    assert_plain_limit(response)


def test_only_a_new_seal_counts_as_progress(activated, monkeypatch):
    _, engine, _, _, _, _ = activated
    prepare = preparation.prepare_request_lifetime_retirement

    def expire_after_prepare(*args, **kwargs):
        result = prepare(*args, **kwargs)
        kwargs['budget'].deadline = 0
        return result

    with monkeypatch.context() as patch:
        patch.setattr(preparation, 'prepare_request_lifetime_retirement', expire_after_prepare)
        first = delete(activated)
        assert first.status_code == 503
        assert first.json()['error']['code'] == 'timelapse_delete_continues'
        with engine.connect() as db:
            assert db.scalar(text("SELECT count(*) FROM timelapse_retirement_moves WHERE phase='planned'")) > 0
        assert_plain_limit(delete(activated))
    assert delete(activated).status_code == 204


def test_batch_progress_is_request_local(activated, monkeypatch):
    def stop_after(boundary, seconds):
        original = getattr(action, boundary)
        offset = 0
        clock = SimpleNamespace(monotonic=lambda: time.monotonic() + offset)

        def spend_time(*args, **kwargs):
            nonlocal offset
            result = original(*args, **kwargs)
            offset = seconds
            return result

        with monkeypatch.context() as patch:
            patch.setattr(timelapse_request_budget, 'time', clock)
            patch.setattr(action, 'time', clock)
            patch.setattr(action, boundary, spend_time)
            return delete(activated)

    # First admit the moves, then time out verifying the same pending batch.
    assert stop_after('verify_action', 61).json()['error']['code'] == 'timelapse_delete_continues'
    assert_plain_limit(stop_after('verify_action', 61))
    # This request can only make progress by committing a batch.
    assert stop_after('_confirm', 59).json()['error']['code'] == 'timelapse_delete_continues'
    assert delete(activated).status_code == 204


def test_failed_seal_commit_does_not_count(activated, monkeypatch):
    prepare = preparation.prepare_request_lifetime_retirement
    budgets = []

    def fail_commit(db):
        budgets[0].deadline = 0
        preparation._refuse('manifest_limit')

    def fail_seal(*args, **kwargs):
        budgets.append(kwargs['budget'])
        with monkeypatch.context() as patch:
            patch.setattr(preparation.Session, 'commit', fail_commit)
            return prepare(*args, **kwargs)

    monkeypatch.setattr(preparation, 'prepare_request_lifetime_retirement', fail_seal)
    assert_plain_limit(delete(activated))
    assert not budgets[0].progress_committed


@pytest.mark.parametrize('error,reason', [
    (timelapse_staging_fs.StagingFilesystemUnavailable('manifest_limit'), 'manifest_limit'),
    (DrainFilesystemUnavailable('phase_uncertain'), 'phase_uncertain'),
    (MemberMismatch('/private/recording.mp4'), 'object_changed'),
    (ManifestUnavailable('/private/recording.mp4'), None),
])
def test_retirement_warning_contains_only_class_and_reason(activated, monkeypatch, caplog, error, reason):
    def refuse(*args, **kwargs):
        raise error

    monkeypatch.setattr(action, 'retire_sealed_lifetime', refuse)
    assert delete(activated).status_code == 503
    warnings = [r for r in caplog.records if r.name == 'modules.archives.timelapse_media_provider']
    if reason is None:
        assert not warnings
    else:
        assert [(r.levelname, r.getMessage(), r.exc_info) for r in warnings] == [
            ('WARNING', f'Timelapse retirement refused: {type(error).__name__} ({reason})', None)]


def test_deadline_during_absence_check_after_fsync(activated, monkeypatch):
    original = action.LifetimeDrainFilesystem.assert_absent
    seen = set()
    offset = 0
    clock = SimpleNamespace(monotonic=lambda: time.monotonic() + offset)

    def check(fs, row, *, target_only=False):
        nonlocal offset
        # The same target is checked on each side of the directory fsync.
        if target_only:
            if row['object_index'] in seen:
                offset = 61
            seen.add(row['object_index'])
        return original(fs, row, target_only=target_only)

    with monkeypatch.context() as patch:
        patch.setattr(timelapse_request_budget, 'time', clock)
        patch.setattr(timelapse_staging_fs, 'time', clock)
        patch.setattr(action.LifetimeDrainFilesystem, 'assert_absent', check)
        response = delete(activated)
    assert offset == 61
    assert response.status_code == 503
    assert response.json()['error']['code'] == 'timelapse_delete_continues'
    assert response.headers['Retry-After'] == '1'
    assert delete(activated).status_code == 204


@pytest.mark.parametrize('error,detail', [
    (DrainFilesystemUnavailable('phase_uncertain'), 'Timelapse retirement refused: phase_uncertain'),
    (ManifestUnavailable(), 'ODIN could not verify the recording files. Check their contents and permissions before retrying.'),
    (MemberMismatch(), 'Timelapse retirement refused: object_changed'),
])
def test_delete_filesystem_refusal(activated, monkeypatch, error, detail):
    def refuse(*args, **kwargs):
        raise error

    monkeypatch.setattr(action.LifetimeDrainFilesystem, 'assert_absent', refuse)
    response = delete(activated)
    assert response.status_code == 503
    assert response.json()['detail'] == detail
    assert 'Retry-After' not in response.headers


@pytest.mark.parametrize('phase', [preparation, action], ids=['prepare', 'retire'])
def test_delete_guard_unavailable(activated, monkeypatch, phase):
    def unavailable(*args, **kwargs):
        raise MediaGuardUnavailable()

    monkeypatch.setattr(phase, 'acquire_media_guard', unavailable)
    response = delete(activated)
    assert response.status_code == 503
    assert response.json()['detail'] == 'Timelapse retirement refused: phase_uncertain'
    assert 'Retry-After' not in response.headers


def test_delete_busy_before_prepare_leaves_recording_untouched(activated):
    _, engine, root, tid, _, _ = activated
    before = files(root)
    with acquire_media_guard(root, tid + 1):
        start = time.monotonic()
        response = delete(activated)
        assert time.monotonic() - start >= 1.9
    assert response.status_code == 503
    assert response.headers['Retry-After'] == '1'
    assert response.json()['error'] == {
        'code': 'http_error', 'detail': 'The recording is busy. Please try again.', 'retriable': True,
    }
    assert files(root) == before
    with engine.connect() as db:
        assert db.execute(text('SELECT retirement_operation_id FROM timelapses WHERE id=:id'), {'id': tid}).scalar_one() is None
        assert db.scalar(text('SELECT count(*) FROM timelapse_retirement_moves')) == 0


@pytest.mark.parametrize('phase', [preparation, action], ids=['prepare', 'retire'])
def test_delete_waits_for_short_hold(activated, monkeypatch, phase):
    _, _, root, tid, _, _ = activated

    def contend(*args, **kwargs):
        with briefly_held(root, tid + 1):
            return acquire_media_guard(*args, **kwargs)

    monkeypatch.setattr(phase, 'acquire_media_guard', contend)
    assert delete(activated).status_code == 204


def test_delete_retire_wait_uses_remaining_allowance(activated, monkeypatch):
    _, _, root, tid, _, _ = activated
    prepare = preparation.prepare_request_lifetime_retirement
    waits = []

    def nearly_spent(*args, **kwargs):
        result = prepare(*args, **kwargs)
        kwargs['budget'].deadline = time.monotonic() + .2
        return result

    def contend(*args, **kwargs):
        with acquire_media_guard(root, tid + 1):
            start = time.monotonic()
            try:
                return acquire_media_guard(*args, **kwargs)
            finally:
                waits.append(time.monotonic() - start)

    monkeypatch.setattr(preparation, 'prepare_request_lifetime_retirement', nearly_spent)
    monkeypatch.setattr(action, 'acquire_media_guard', contend)
    response = delete(activated)
    assert response.status_code == 503
    assert response.headers['Retry-After'] == '1'
    assert response.json()['error']['detail'] == 'The recording is busy. Please try again.'
    assert .1 <= waits[0] < .5
