"""Per-picture Vigil timings and the monitor's write budget."""
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text

from tests.test_contracts.test_cert_C_vision import camera_printers, daemon, vision_http  # noqa: F401
from tests.test_contracts.test_vision_decision_behavior import review_db, vision  # noqa: F401


def test_one_sample_sums_only_model_calls_and_skips_repeats_and_missing_models(vision, monkeypatch):
    thread, model, module = vision
    model.has_model = lambda kind: kind in ('spaghetti', 'detachment')
    model.confidence = 0
    ticks = iter([0, 0.125, 2, 2.25])
    monkeypatch.setattr(module, 'perf_counter', lambda: next(ticks), raising=False)
    capture = thread._capture_frame
    digest = b'first'

    def picture():
        thread._capture_digest = digest
        return capture()

    monkeypatch.setattr(thread, '_capture_frame', picture)
    thread._capture_and_analyze()
    thread._capture_and_analyze()
    digest = b'next'
    model.has_model = lambda kind: False
    thread._capture_and_analyze()
    assert model.calls == ['spaghetti', 'detachment']
    assert list(thread.detection_times_ms) == [375]


def test_idle_plate_only_times_model_inference(vision, monkeypatch):
    thread, model, module = vision
    thread.update_layer(0, None, 'IDLE')
    thread.settings['build_plate_empty_enabled'] = 1
    ticks = iter([1, 1.125])
    monkeypatch.setattr(module, 'perf_counter', lambda: next(ticks), raising=False)
    thread._capture_and_analyze()  # heuristic
    model.has_model = lambda kind: kind == 'build_plate_empty'
    thread._capture_and_analyze()
    assert model.calls == ['build_plate_empty']
    assert list(thread.detection_times_ms) == [125]


def test_last_fifty_pictures_belong_to_one_job(vision, monkeypatch):
    thread, model, module = vision
    model.confidence = 0
    ticks = iter(t for i in range(1, 52) for t in (i, i + i / 1000))
    monkeypatch.setattr(module, 'perf_counter', lambda: next(ticks), raising=False)
    for _ in range(51):
        thread._capture_and_analyze()
    thread.update_layer(11, 23, 'RUNNING')
    assert list(thread.detection_times_ms) == pytest.approx(range(2, 52))
    thread.update_layer(1, 24, 'RUNNING')
    assert not thread.detection_times_ms


def test_job_change_installs_empty_window_before_new_job_id(vision, monkeypatch):
    thread, _, _ = vision
    thread.detection_times_ms.append(125)
    installed = []
    original_setattr = type(thread).__setattr__

    def record_window(self, name, value):
        original_setattr(self, name, value)
        if self is thread and name == 'detection_times_ms':
            installed.append((self.print_job_id, list(value)))

    monkeypatch.setattr(type(thread), '__setattr__', record_window)
    thread.update_layer(1, 24, 'RUNNING')
    assert installed == [(23, [])]
    assert thread.print_job_id == 24


def test_job_change_during_detection_does_not_seed_next_window(vision, monkeypatch):
    thread, _, _ = vision
    monkeypatch.setattr(thread, '_on_detection', lambda *args: thread.update_layer(1, 24, 'RUNNING'))
    for _ in range(3):
        thread._capture_and_analyze()
    assert thread.print_job_id == 24
    assert not thread.detection_times_ms


def status(db):
    value = db.scalar(text("SELECT value FROM system_config WHERE key='vision_monitor_status'"))
    db.commit()
    return json.loads(value)


def test_median_pools_live_pictures_only_after_five(daemon, camera_printers):
    instance, _ = daemon
    instance._scan_printers()
    a, b = instance._threads.values()
    a.detection_times_ms.extend([2, 3, 4])
    b.detection_times_ms.append(100)
    # Vary the waiting list to publish every result without the timing-only throttle.
    instance._publish_monitor_status(16, [11])
    assert status(camera_printers)['detection_ms'] is None
    b.detection_times_ms.append(200)
    instance._publish_monitor_status(16, [])
    assert status(camera_printers)['detection_ms'] == 4
    b.detection_times_ms.append(300)
    instance._publish_monitor_status(16, [11])
    assert status(camera_printers)['detection_ms'] == 52
    b.stop()
    b.join(timeout=3)
    instance._publish_monitor_status(16, [])
    assert status(camera_printers)['detection_ms'] is None


def test_slow_requires_ten_and_p95_strictly_above_each_half_interval(daemon, camera_printers):
    instance, _ = daemon
    instance._scan_printers()
    a, b = instance._threads.values()
    a.settings['capture_interval_sec'] = 2
    a.detection_times_ms.extend([1000] * 10)
    b.detection_times_ms.extend([501] * 9)
    instance._publish_monitor_status(16, [])
    assert status(camera_printers)['slow_printer_ids'] == []
    b.detection_times_ms.append(501)
    instance._publish_monitor_status(16, [])
    assert status(camera_printers)['slow_printer_ids'] == [10]
    a.detection_times_ms.append(1100)
    instance._publish_monitor_status(16, [])
    assert status(camera_printers)['slow_printer_ids'] == [9, 10]
    a.detection_times_ms.extend([1000] * 10)  # one outlier in 21 no longer raises p95
    instance._publish_monitor_status(16, [])
    assert status(camera_printers)['slow_printer_ids'] == [10]


def test_scans_throttle_only_median_changes_without_extra_queries(daemon, camera_printers, monkeypatch):
    from modules.vision import monitor
    instance, _ = daemon
    now = 1000
    monkeypatch.setattr(monitor, 'time', SimpleNamespace(monotonic=lambda: now, time=lambda: now))
    instance._scan_printers()
    window = instance._threads[9].detection_times_ms
    window.extend([20] * 5)
    statements = []
    engine = camera_printers.get_bind()

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.strip().split()[0])

    event.listen(engine, 'before_cursor_execute', record)
    try:
        now += 299
        instance._scan_printers()
        assert statements == ['SELECT'] * 5  # printers, three settings reads, training configs
        statements.clear()
        now += 1
        instance._scan_printers()
        assert statements == ['SELECT'] * 5 + ['UPDATE']
        assert status(camera_printers)['detection_ms'] == 20
        window.extend([600] * 5)
        instance._scan_printers()
        assert status(camera_printers)['slow_printer_ids'] == [9]
        window.clear()
        instance._scan_printers()
        assert status(camera_printers)['slow_printer_ids'] == []
        statements.clear()
        now += 301
        instance._scan_printers()
        assert statements == ['SELECT'] * 5
    finally:
        event.remove(engine, 'before_cursor_execute', record)


def test_route_defaults_and_filters_slow_printers(vision_http, review_db):
    client, principal = vision_http
    url = '/api/vision/monitor-status'
    initial = client.get(url).json()
    assert initial['detection_ms'] is None and initial['slow_printer_ids'] == []
    review_db.execute(text("INSERT INTO printers(id,name,model,org_id) VALUES(11,'Other','X',2)"))
    review_db.execute(text("INSERT INTO system_config (key,value) VALUES ('vision_monitor_status', :value)"),
                      {'value': json.dumps({'detection_ms': 125, 'slow_printer_ids': [11, 9, 9, '10', False]})})
    review_db.commit()
    reported = client.get(url).json()
    assert reported['detection_ms'] == 125 and reported['slow_printer_ids'] == [9, 11]
    principal['group_id'] = 1
    assert client.get(url).json()['slow_printer_ids'] == [9]
