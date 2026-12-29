"""Checked models stay out of memory until a camera needs detection."""
import asyncio
import hashlib
import weakref
from types import SimpleNamespace
from unittest.mock import Mock, call

import numpy as np
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.schema import bootstrap_database
from core.schema.bootstrap import configure_orm
from modules.vision import detection_thread, inference_engine, monitor, runtime_status
from modules.vision.inference_engine import ModelSnapshot, VisionInferenceEngine
from modules.vision.models import VisionModel
from modules.vision.routes import vision_models
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401

# ONNX IR 8, opset 13. Float image [1,3,32,32] and two zero-valued graph
# initializers as outputs (boxes [1,1,1,4], confs [1,1,1]). No ONNX builder needed.
MODEL = bytes.fromhex(
    '08084202100d3aa101120474657374'
    '2a23080108010801080410014205626f7865734a1000000000000000000000000000000000'
    '2a1508010801080110014205636f6e66734a0400000000'
    '5a1f0a05696d61676512160a14080112100a0208010a0208030a0208200a020820'
    '621f0a05626f78657312160a14080112100a0208010a0208010a0208010a020804'
    '621b0a05636f6e667312120a100801120c0a0208010a0208010a020801'
)
KIND = 'build_plate_empty'


@pytest.fixture
def detector(native_engine, tmp_path, monkeypatch):
    configure_orm()
    VisionModel.__table__.create(native_engine)
    (tmp_path / 'plate.onnx').write_bytes(MODEL)
    with Session(native_engine) as db, db.begin():
        db.add(VisionModel(id=7, name='Plate', detection_type=KIND, filename='plate.onnx',
                           input_size=32, is_active=1))
    monkeypatch.setattr(inference_engine, 'engine', native_engine)
    monkeypatch.setattr(inference_engine, 'VISION_MODELS_DIR', str(tmp_path))
    monkeypatch.setattr(vision_models, 'VISION_MODELS_DIR', str(tmp_path))
    return VisionInferenceEngine()


@pytest.fixture
def sessions(monkeypatch):
    created = []
    constructor = inference_engine.ort.InferenceSession

    def create(*args, **kwargs):
        session = constructor(*args, **kwargs)
        created.append(weakref.ref(session))
        return session

    monkeypatch.setattr(inference_engine.ort, 'InferenceSession', create)
    return created


def test_standby_matches_api_and_releases_session(detector, native_engine, sessions):
    detector.reload_models(needed=False)
    snapshot = detector._snapshots[KIND]
    assert snapshot.state == 'standby' and snapshot.session is None
    assert len(sessions) == 1 and sessions[0]() is None
    assert not detector.has_model(KIND)
    assert (snapshot.model_id, snapshot.input_size, snapshot.contract.format) == (7, 32, 'obico_boxes_confs')
    assert len(snapshot.fingerprint) == 64
    assert snapshot.fingerprint == runtime_status.registry_fingerprint(
        7, 'plate.onnx', 32, None, hashlib.sha256(MODEL).hexdigest())
    detector.publish_runtime_status()
    with Session(native_engine) as db:
        listing = asyncio.run(vision_models.list_vision_models(current_user={}, db=db))
    assert listing[0]['runtime_status']['state'] == 'standby'


def test_idle_poll_only_streams_digest(detector, sessions, monkeypatch):
    detector.reload_models(needed=False)
    before = detector._snapshots[KIND]
    reads = []

    def tracked_open(*args):
        source = open(*args)
        read = source.read

        def tracked_read(size=-1):
            reads.append(size)
            return read(size)

        source.read = tracked_read
        return source

    monkeypatch.setattr(inference_engine, 'open', tracked_open, raising=False)
    detector.reload_models(needed=False)
    after = detector._snapshots[KIND]
    assert after.state == 'standby' and after.session is None
    assert after.generation == before.generation + 1 and after.fingerprint == before.fingerprint
    assert len(sessions) == 1 and reads == [1024 * 1024, 1024 * 1024]


def test_wake_reuse_and_release(detector, sessions):
    detector.reload_models(needed=False)
    standby = detector._snapshots[KIND]
    detector.reload_models(needed=True)
    assert detector.has_model(KIND) and len(sessions) == 2
    assert detector._snapshots[KIND].fingerprint == standby.fingerprint
    detector.reload_models()
    assert detector._snapshots[KIND].session is sessions[1]() and len(sessions) == 2
    detector.reload_models(needed=False)
    released = detector._snapshots[KIND]
    assert released.state == 'standby' and released.session is None
    assert released.fingerprint == standby.fingerprint and released.contract == standby.contract
    assert len(sessions) == 2 and sessions[1]() is None


def _reported_state(detector, tmp_path):
    detector.publish_runtime_status()
    report = runtime_status.read_status(tmp_path / '.runtime')
    assert report['generation'] == detector._snapshots[KIND].generation
    return report['models'][KIND]['state']


@pytest.fixture
def verified_observation(detector):
    detector.reload_models(needed=True)
    observation = detector.infer_observation(KIND, np.zeros((32, 32, 3), dtype=np.uint8))
    assert detector.observation_current(KIND, observation)
    assert detector._snapshots[KIND].observed_ok
    return observation


@pytest.mark.parametrize('reloads', [1, 2])
def test_recheck_keeps_verified_session_ready(detector, verified_observation, tmp_path, reloads):
    before = detector._snapshots[KIND]
    for _ in range(reloads):
        detector.reload_models(needed=True)
    after = detector._snapshots[KIND]
    assert after.generation == before.generation + reloads
    assert after.state == 'ready' and after.session is before.session
    assert _reported_state(detector, tmp_path) == 'ready'
    assert after.observed_ok


def test_recheck_rejects_previous_observation(detector, verified_observation):
    detector.reload_models(needed=True)
    assert not detector.observation_current(KIND, verified_observation)
    with detector.decision_guard(KIND, verified_observation) as valid:
        assert not valid


def test_recheck_of_replaced_model_requires_new_inference(detector, verified_observation, tmp_path):
    before = detector._snapshots[KIND]
    (tmp_path / 'plate.onnx').write_bytes(MODEL.replace(b'test', b'next'))  # Rename the ONNX graph.
    detector.reload_models(needed=True)
    after = detector._snapshots[KIND]
    assert after.session is not None and after.session is not before.session
    assert not after.observed_ok
    assert _reported_state(detector, tmp_path) == 'loaded'


def test_recheck_after_standby_requires_new_inference(detector, verified_observation, tmp_path):
    before = detector._snapshots[KIND]
    detector.reload_models(needed=False)
    standby = detector._snapshots[KIND]
    assert standby.state == 'standby' and standby.session is None
    assert not standby.observed_ok
    detector.reload_models(needed=True)
    awake = detector._snapshots[KIND]
    assert awake.session is not None and awake.session is not before.session
    assert not awake.observed_ok
    assert _reported_state(detector, tmp_path) == 'loaded'
    assert detector.infer_observation(KIND, np.zeros((32, 32, 3), dtype=np.uint8)).available
    assert _reported_state(detector, tmp_path) == 'ready'


def test_recheck_before_first_inference_stays_loaded(detector, tmp_path):
    detector.reload_models(needed=True)
    before = detector._snapshots[KIND]
    assert _reported_state(detector, tmp_path) == 'loaded'
    detector.reload_models(needed=True)
    after = detector._snapshots[KIND]
    assert after.session is before.session and not after.observed_ok
    assert _reported_state(detector, tmp_path) == 'loaded'


def _infer_during_recheck(detector, monkeypatch):
    digest = inference_engine._stream_digest
    published = []

    def infer_then_digest(path):
        detector.infer_observation(KIND, np.zeros((32, 32, 3), dtype=np.uint8))
        published.append(detector._snapshots[KIND])
        return digest(path)

    monkeypatch.setattr(inference_engine, '_stream_digest', infer_then_digest)
    detector.reload_models(needed=True)
    assert len(published) == 1
    return published[0]


def test_failed_inference_during_recheck_clears_verification(
        detector, verified_observation, tmp_path, monkeypatch):
    session = detector._snapshots[KIND].session
    run = Mock(side_effect=RuntimeError('inference failed'))
    monkeypatch.setattr(session, 'run', run)
    during = _infer_during_recheck(detector, monkeypatch)
    run.assert_called_once()
    assert during.state == 'unavailable'
    after = detector._snapshots[KIND]
    assert after.session is session
    assert _reported_state(detector, tmp_path) == 'loaded'
    assert not after.observed_ok


def test_first_valid_inference_during_recheck_verifies_session(detector, tmp_path, monkeypatch):
    detector.reload_models(needed=True)
    before = detector._snapshots[KIND]
    assert not before.observed_ok
    during = _infer_during_recheck(detector, monkeypatch)
    assert during.observed_ok
    after = detector._snapshots[KIND]
    assert after.session is before.session
    assert _reported_state(detector, tmp_path) == 'ready'
    assert after.observed_ok


def test_recheck_after_failed_inference_requires_new_session(
        detector, verified_observation, tmp_path, monkeypatch):
    session = detector._snapshots[KIND].session
    monkeypatch.setattr(session, 'run', Mock(side_effect=RuntimeError('inference failed')))
    assert not detector.infer_observation(KIND, np.zeros((32, 32, 3), dtype=np.uint8)).available
    assert detector.model_state(KIND) == 'unavailable'
    detector.reload_models(needed=True)
    after = detector._snapshots[KIND]
    assert after.session is not None and after.session is not session
    assert not after.observed_ok
    assert _reported_state(detector, tmp_path) == 'loaded'


def test_idle_rechecks_changed_shape_and_missing_file(detector, tmp_path, sessions):
    detector.reload_models(needed=False)
    path = tmp_path / 'plate.onnx'
    path.write_bytes(MODEL.replace(b'\x08\x20', b'\x08\x10'))  # 16x16 input, registered as 32x32
    detector.reload_models(needed=False)
    assert detector.model_state(KIND) == 'unavailable' and len(sessions) == 2
    path.unlink()
    detector.reload_models(needed=False)
    assert detector.model_state(KIND) == 'unavailable' and len(sessions) == 2


def test_standby_status_round_trip_and_unknown_state_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(inference_engine, 'VISION_MODELS_DIR', str(tmp_path))
    engine = VisionInferenceEngine()
    directory = tmp_path / '.runtime'
    for state in ('standby', 'unexpected'):
        engine._snapshots = {KIND: ModelSnapshot(0, state, model_id=7, fingerprint='a' * 64)}
        engine.publish_runtime_status()
        report = runtime_status.read_status(directory)
        if state == 'standby':
            assert runtime_status.reported_readiness(report, KIND, 7, 'a' * 64)['state'] == 'standby'
        else:
            assert report is None


def test_standby_blocks_inference_and_plate_heuristic(monkeypatch):
    engine = VisionInferenceEngine()
    engine._registry_available = True
    engine._snapshots = {KIND: ModelSnapshot(0, 'standby')}
    frame = np.zeros((32, 32, 3), dtype=np.uint8)
    assert not engine.infer_observation(KIND, frame).available
    assert not engine.heuristic_current(KIND, 0)
    thread = monitor.PrinterVisionThread(9, 'Camera', engine, {}, None, None, 'IDLE')
    monkeypatch.setattr(detection_thread.cv2, 'cvtColor', lambda *_: pytest.fail('ran heuristic'))
    assert thread._detect_build_plate_empty(frame, lambda _: pytest.fail('ran inference')) is None


def test_standby_clears_confirmation_even_in_same_generation(monkeypatch):
    engine = VisionInferenceEngine()
    engine._registry_available = True
    engine._snapshots = {KIND: ModelSnapshot(0, 'standby')}
    thread = monitor.PrinterVisionThread(9, 'Camera', engine, {}, None, None, 'IDLE')
    thread._history_generations = {KIND: 0}
    thread._history[KIND] = [True]
    monkeypatch.setattr(thread, '_capture_frame', lambda: np.zeros((32, 32, 3), dtype=np.uint8))
    thread._capture_and_analyze()
    assert thread._history[KIND] == []


@pytest.fixture
def camera_daemon(native_engine, tmp_path, monkeypatch):
    bootstrap_database(native_engine)
    with native_engine.begin() as conn:
        conn.execute(text("INSERT INTO printers(id,name,is_active,camera_enabled,camera_url,gcode_state) "
                          "VALUES(9,'Camera',TRUE,TRUE,'rtsp://192.0.2.1/cam','IDLE')"))
        conn.execute(text("INSERT INTO vision_models(name,detection_type,filename,input_size,is_active) "
                          "VALUES('Plate','build_plate_empty','plate.onnx',32,1)"))
    (tmp_path / 'plate.onnx').write_bytes(MODEL)
    monkeypatch.setattr(monitor, 'engine', native_engine)
    monkeypatch.setattr(inference_engine, 'engine', native_engine)
    monkeypatch.setattr(inference_engine, 'VISION_MODELS_DIR', str(tmp_path))
    return monitor.VisionMonitorDaemon()


@pytest.fixture
def running_daemon(camera_daemon, native_engine, monkeypatch):
    with native_engine.begin() as conn:
        conn.execute(text("UPDATE printers SET gcode_state='RUNNING' WHERE id=9"))
    monkeypatch.setattr(monitor, 'PrinterVisionThread', Mock(return_value=Mock(detection_times_ms=())))
    return camera_daemon


def test_periodic_reload_keeps_needed_model_ready(running_daemon, monkeypatch):
    daemon = running_daemon
    reload_models = Mock(wraps=daemon._engine.reload_models)
    monkeypatch.setattr(daemon._engine, 'reload_models', reload_models)
    monkeypatch.setattr(monitor.signal, 'signal', lambda *_: None)
    clock = SimpleNamespace(now=1, monotonic=lambda: 1)

    def sleep(_):
        if clock.now == 1:
            clock.now += monitor.MODEL_RELOAD_INTERVAL + 1
        else:
            daemon._running = False

    clock.time = lambda: clock.now
    clock.sleep = sleep
    monkeypatch.setattr(monitor, 'time', clock)
    daemon.run()
    # Startup, demand transition, then a periodic poll with demand unchanged.
    assert reload_models.call_args_list == [call(needed=False), call(needed=True), call(needed=True)]
    assert daemon._engine.model_state(KIND) == 'ready'


def test_missing_model_logs_request_without_claiming_success(running_daemon, tmp_path, caplog):
    (tmp_path / 'plate.onnx').unlink()
    with caplog.at_level('INFO', logger=monitor.log.name):
        running_daemon._scan_printers()
    assert running_daemon._engine.model_state(KIND) == 'unavailable'
    assert 'Vision models requested for detection' in caplog.messages
    assert 'Vision models loaded for detection' not in caplog.messages


@pytest.mark.parametrize('slow_stop', [False, True])
def test_scan_loads_before_start_and_releases_after_exit(camera_daemon, native_engine, monkeypatch, slow_stop):
    daemon = camera_daemon
    events = []
    reload_models = daemon._engine.reload_models

    def reload(*, needed=True):
        events.append(needed)
        reload_models(needed=needed)

    def start(thread):
        events.append('start')
        assert thread.engine.has_model(KIND)

    monkeypatch.setattr(daemon._engine, 'reload_models', reload)
    monkeypatch.setattr(monitor.PrinterVisionThread, 'start', start)
    monkeypatch.setattr(monitor.PrinterVisionThread, 'join', lambda self, timeout: None)
    monkeypatch.setattr(monitor.PrinterVisionThread, 'is_alive', lambda self: self._running or slow_stop)
    monkeypatch.setattr(monitor.signal, 'signal', lambda *_: None)
    monkeypatch.setattr(monitor.frame_storage, 'cleanup_old_frames', lambda: None)
    monkeypatch.setattr(monitor, 'time', SimpleNamespace(time=lambda: 10000, monotonic=lambda: 1,
                        sleep=lambda _: setattr(daemon, '_running', False)))
    daemon.run()  # Startup, first idle scan and periodic poll.
    assert events == [False, False] and daemon._engine.model_state(KIND) == 'standby'
    events.clear()
    with native_engine.begin() as conn:
        conn.execute(text("UPDATE printers SET gcode_state='RUNNING' WHERE id=9"))
    daemon._scan_printers()
    assert events == [True, 'start']
    with native_engine.begin() as conn:
        conn.execute(text("UPDATE printers SET gcode_state='IDLE' WHERE id=9"))
    daemon._scan_printers()
    if slow_stop:
        daemon._scan_printers()
        assert 9 in daemon._stopping and events == [True, 'start']
        slow_stop = False
        daemon._scan_printers()
    assert events == [True, 'start', False]
    assert daemon._engine.model_state(KIND) == 'standby'


def test_failed_scan_keeps_existing_demand(monkeypatch):
    daemon = monitor.VisionMonitorDaemon()
    assert daemon._models_needed is False
    daemon._models_needed = True
    monkeypatch.setattr(daemon._engine, 'reload_models', Mock())
    database = Mock()
    database.connect.side_effect = RuntimeError('scan failed')
    monkeypatch.setattr(monitor, 'engine', database)
    daemon._scan_printers()
    database.connect.assert_called_once()
    assert daemon._models_needed is True
    daemon._engine.reload_models.assert_not_called()
