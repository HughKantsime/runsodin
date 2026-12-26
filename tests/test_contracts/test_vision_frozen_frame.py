"""Vigil must see a new camera picture before counting another observation."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import httpx
import numpy as np
import pytest
from sqlalchemy import event, text

from core.base import AlertSeverity, AlertType
from tests.test_contracts.test_cert_C_vision import camera_printers, daemon, vision_http  # noqa: F401
from tests.test_contracts.test_vision_decision_behavior import review_db, vision  # noqa: F401


def jpeg(level):
    ok, data = cv2.imencode('.jpg', np.full((32, 32, 3), level, dtype=np.uint8))
    assert ok
    return data.tobytes()


@pytest.fixture
def camera(vision, monkeypatch):
    from modules.notifications import event_dispatcher
    thread, model, module = vision
    # Restore the real capture method in place of the decision fixture's decoded image.
    monkeypatch.delattr(thread, '_capture_frame')
    response = SimpleNamespace(status_code=200, content=jpeg(100))
    monkeypatch.setattr(httpx, 'get', lambda url, **kwargs: response)
    monkeypatch.setattr(thread, '_on_detection', Mock())
    alert = Mock()
    monkeypatch.setattr(event_dispatcher, 'dispatch_alert', alert)

    now = 0.0
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: now, time=module.time.time))

    def capture(count=1, interval=10):
        nonlocal now
        for _ in range(count):
            now += interval
            thread._capture_and_analyze()

    return SimpleNamespace(thread=thread, model=model, module=module, response=response,
                           capture=capture, alert=alert)


def test_repeat_skips_training_burst_inference_and_history(camera, monkeypatch):
    thread = camera.thread
    thread.settings['collect_training_data'] = 1
    save = Mock()
    monkeypatch.setattr(thread, '_save_training_frame', save)
    camera.capture()
    save.assert_called_once()
    previous = thread._previous_frame
    thread._burst_after_job, thread._burst_after = thread.print_job_id, 1
    thread._saved_this_tick = True
    camera.capture()
    assert camera.model.calls == ['spaghetti']
    assert thread._history == {'spaghetti': [True], 'first_layer': [], 'detachment': [], 'build_plate_empty': []}
    assert thread._analyzed_frames == 1
    save.assert_called_once()
    assert thread._previous_frame is previous and thread._burst_previous is None
    assert thread._saved_this_tick and thread._burst_after == 1


def test_confirmation_requires_distinct_jpegs_even_if_pixels_match(camera):
    camera.capture(3)
    camera.thread._on_detection.assert_not_called()
    # JPEG comments change the source bytes without changing the decoded pixels.
    original = camera.response.content
    for comment in (b'a', b'b'):
        camera.response.content = original[:2] + b'\xff\xfe\x00\x03' + comment + original[2:]
        camera.capture()
    camera.thread._on_detection.assert_called_once()
    assert camera.thread._analyzed_frames == 3


def test_repeats_cannot_meet_pause_minimum_after_grace(camera, monkeypatch):
    db = Mock()
    monkeypatch.setattr(camera.module, 'engine', db)
    camera.capture()
    camera.thread._first_analysis_at -= 61
    camera.capture(5)
    camera.thread._auto_pause()
    db.connect.assert_not_called()
    assert camera.thread._analyzed_frames == 1


def test_fast_repeats_wait_a_full_minute(camera):
    camera.capture(interval=1)
    camera.capture(6, interval=1)
    assert not camera.thread.camera_frozen
    camera.alert.assert_not_called()
    camera.capture(53, interval=1)
    assert not camera.thread.camera_frozen
    camera.alert.assert_not_called()
    camera.capture(interval=1)
    assert camera.thread.camera_frozen
    camera.alert.assert_called_once()


def test_picture_refreshing_every_30_seconds_never_freezes(camera):
    for second in range(301):
        if second % 30 == 0:
            camera.response.content = jpeg(100 + second // 30)
        camera.capture(interval=1)
        assert not camera.thread.camera_frozen
    camera.alert.assert_not_called()
    assert camera.thread._analyzed_frames == 11


def test_default_interval_freezes_at_six_repeats_and_new_picture_restarts_timer(camera):
    camera.capture(6)  # first picture and five repeats at 10-second intervals
    assert not camera.thread.camera_frozen
    camera.alert.assert_not_called()
    camera.capture()
    assert camera.thread.camera_frozen
    camera.alert.assert_called_once()

    camera.response.content = jpeg(130)
    camera.capture()
    camera.capture(5)
    camera.capture(interval=9)  # sixth repeat just short of a minute
    assert not camera.thread.camera_frozen
    camera.capture(interval=1)
    assert camera.thread.camera_frozen
    camera.alert.assert_called_once()


def test_freeze_during_pause_alerts_on_first_repeat_after_resume(camera):
    thread = camera.thread
    camera.capture(6)
    thread.update_layer(10, thread.print_job_id, 'PAUSED')
    camera.capture(3)
    assert thread.camera_frozen
    camera.alert.assert_not_called()
    thread.update_layer(10, thread.print_job_id, 'RUNNING')
    camera.capture()
    camera.alert.assert_called_once()
    camera.capture(3)
    camera.alert.assert_called_once()


def test_job_change_without_layer_update_counts_repeats_for_new_job(camera):
    camera.capture(8)
    camera.alert.assert_called_once()
    camera.thread.print_job_id = 24
    camera.capture(5, interval=1)
    assert not camera.thread.camera_frozen
    camera.alert.assert_called_once()
    camera.capture(interval=1)
    assert camera.thread.camera_frozen
    assert camera.alert.call_count == 2
    camera.capture(6)
    assert camera.alert.call_count == 2


def test_freeze_recovery_and_one_warning_per_print(camera):
    thread = camera.thread
    camera.capture(6)  # first picture plus five repeats
    camera.alert.assert_not_called()
    camera.capture()
    camera.alert.assert_called_once_with(
        alert_type=AlertType.PRINTER_ERROR, severity=AlertSeverity.WARNING, printer_id=9,
        metadata={'kind': 'camera_frozen'}, title='Synthetic: the camera is sending the same picture',
        message='Vigil is not watching this print. Check the camera.')
    assert thread.camera_frozen
    camera.capture(6)
    camera.alert.assert_called_once()
    camera.response.content = jpeg(130)
    camera.capture()
    assert not thread.camera_frozen
    camera.capture(6)
    assert thread.camera_frozen
    camera.alert.assert_called_once()
    thread.update_layer(1, 24, 'PRINTING')
    camera.capture(5)
    assert not thread.camera_frozen and thread._first_analysis_at is None
    camera.alert.assert_called_once()
    camera.capture()
    assert thread.camera_frozen and camera.alert.call_count == 2
    assert thread._analyzed_frames == 0


def test_idle_freeze_skips_plate_check_and_warning(camera, monkeypatch):
    thread = camera.thread
    thread.update_layer(0, None, 'IDLE')
    thread.settings['build_plate_empty_enabled'] = 1
    plate = Mock(wraps=thread._detect_build_plate_empty)
    monkeypatch.setattr(thread, '_detect_build_plate_empty', plate)
    camera.capture(7)
    plate.assert_called_once()
    assert thread.camera_frozen
    camera.alert.assert_not_called()
    thread.update_layer(1, 24, 'PRINTING')
    camera.capture(5, interval=1)
    camera.alert.assert_not_called()
    camera.capture(interval=1)
    camera.alert.assert_called_once()


def test_unlinked_print_has_freeze_status_without_warning(camera):
    camera.thread.update_layer(1, None, 'RUNNING')
    camera.capture(7)
    assert camera.thread.camera_frozen
    camera.alert.assert_not_called()


def test_failed_warning_does_not_stop_capture(camera):
    camera.alert.side_effect = RuntimeError('delivery failed')
    camera.capture(8)
    camera.alert.assert_called_once()
    camera.response.content = jpeg(110)
    camera.capture()
    assert not camera.thread.camera_frozen and camera.thread._analyzed_frames == 2


@pytest.mark.parametrize('failure', ['http', 'decode'])
def test_failed_capture_neither_advances_nor_resets_repeats(camera, failure):
    camera.capture(4)
    if failure == 'http':
        camera.response.status_code = 503
    else:
        camera.response.content = b'invalid jpeg'
    camera.capture()
    camera.response.status_code, camera.response.content = 200, jpeg(100)
    camera.capture(2)
    camera.alert.assert_not_called()
    camera.capture()
    camera.alert.assert_called_once()
    assert camera.thread._analyzed_frames == 1


def test_capture_without_jpeg_never_reuses_or_erases_digest(camera, monkeypatch):
    camera.capture(2)
    image = np.full((32, 32, 3), 100, dtype=np.uint8)
    with monkeypatch.context() as patch:
        patch.setattr(camera.thread, '_capture_frame', lambda: image)
        camera.capture(3)
    camera.capture(5)
    assert len(camera.model.calls) == 4
    assert camera.thread.camera_frozen


def test_camera_warning_copy_survives_humanize(review_db):
    from modules.notifications.alert_copy import humanize
    title = 'Synthetic: the camera is sending the same picture'
    message = 'Vigil is not watching this print. Check the camera.'
    metadata = {'kind': 'camera_frozen'}
    assert humanize(review_db, AlertType.PRINTER_ERROR, title, message, 9, None, metadata) == (
        title, message, metadata)


def test_monitor_publishes_frozen_printers_only_on_change(daemon, camera_printers):
    instance, _ = daemon
    writes = []
    engine = camera_printers.get_bind()

    def record(conn, cursor, statement, parameters, context, executemany):
        if 'vision_monitor_status' in statement and statement.startswith(('UPDATE', 'INSERT')):
            writes.append(statement)

    instance._scan_printers()
    event.listen(engine, 'before_cursor_execute', record)
    try:
        for pid in (10, 9):
            instance._threads[pid].camera_frozen = True
        instance._scan_printers()
        instance._scan_printers()
        assert len(writes) == 1
        status = text("SELECT value FROM system_config WHERE key='vision_monitor_status'")
        assert json.loads(camera_printers.scalar(status))['frozen_printer_ids'] == [9, 10]
        camera_printers.commit()
        instance._threads[9].camera_frozen = False
        instance._scan_printers()
        assert len(writes) == 2
        assert json.loads(camera_printers.scalar(status))['frozen_printer_ids'] == [10]
    finally:
        event.remove(engine, 'before_cursor_execute', record)


def test_frozen_ids_follow_cap_visibility_and_integer_rules(vision_http, review_db):
    client, principal = vision_http
    url = '/api/vision/monitor-status'
    assert client.get(url).json()['frozen_printer_ids'] == []
    review_db.execute(text("INSERT INTO printers(id,name,model,org_id) VALUES(11,'Other','X',2)"))
    ids = [11, 9, 9, '10', False, None, 10.0]
    review_db.execute(text("INSERT INTO system_config (key,value) VALUES ('vision_monitor_status', :status)"),
                      {'status': json.dumps({'capped_printer_ids': ids, 'frozen_printer_ids': ids})})
    review_db.commit()
    status = client.get(url).json()
    assert status['frozen_printer_ids'] == status['capped_printer_ids'] == [9, 11]
    principal['group_id'] = 1
    status = client.get(url).json()
    assert status['frozen_printer_ids'] == status['capped_printer_ids'] == [9]
    assert status['capped_count'] == 3
