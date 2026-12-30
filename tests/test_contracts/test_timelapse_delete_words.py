"""The DELETE response distinguishes a resumable time limit from a size limit."""
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from core import timelapse_request_budget
from modules.archives import timelapse_lifetime_action as action, timelapse_recovery_evidence
from tests.test_contracts.test_timelapse_device_renumber import (
    activated, encoder, frame_writer, native_engine, owned_postgres, owned_runtime,
    pg_engine, prepared_source, pytestmark, review_db,
)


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
