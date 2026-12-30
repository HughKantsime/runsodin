"""Opt in with pytest -s tests/load/recording_fence_load.py on a local Docker host.

One synthetic farm writer, one HTTP client and fresh recordings. Peak RSS is
the high-water mark of the test process, including the in-process application.
"""
import resource
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest

# Use the contract setup, including its override of the live server restart fixture.
from tests.test_contracts.conftest import _audit_evidence_directory, _clear_rate_limits
from tests.test_contracts.test_timelapse_device_renumber import (
    activated, encoder, frame_writer, native_engine, owned_postgres, owned_runtime,
    pg_engine, prepared_source, review_db,
)
from tests.test_contracts.test_timelapse_lock_hold import recording
from tests.test_contracts.test_timelapse_removal_by_content import remove

pytestmark = pytest.mark.parametrize(
    'native_engine', [pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True,
)
WRITES = (
    'UPDATE printers SET name=name WHERE id=(SELECT min(id) FROM printers)',
    'UPDATE jobs SET status=status WHERE id=(SELECT min(id) FROM jobs)',
)


def write_farm(engine, hold_ms, ready, stop, results):
    with engine.connect() as writer:
        assert writer.exec_driver_sql('SHOW lock_timeout').scalar_one() == '0'
        turn = 0
        while not stop.is_set():
            started = time.monotonic()
            try:
                changed = writer.exec_driver_sql(WRITES[turn % 2])
                if hold_ms:
                    time.sleep(hold_ms / 1000)
                writer.commit()
            except Exception:
                results['writer_errors'] += 1
                writer.rollback()
            else:
                assert changed.rowcount == 1
                results['writes'] += 1
            elapsed = time.monotonic() - started
            results['slowest'] = max(results['slowest'], elapsed * 1000)
            ready.set()
            turn += 1
            stop.wait(max(0, 0.1 - elapsed))


@contextmanager
def farm(engine, hold_ms, results):
    if hold_ms is None:
        yield
        return
    ready, stop = Event(), Event()
    with ThreadPoolExecutor(1) as pool:
        writer = pool.submit(write_farm, engine, hold_ms, ready, stop, results)
        try:
            assert ready.wait(10)
            yield
        finally:
            stop.set()
            writer.result()


def measure(results, name, call, accepted):
    start = time.monotonic()
    try:
        ok = accepted(call())
    except Exception:
        ok = False
    results[name].append((time.monotonic() - start) * 1000)
    if not ok:
        results[name + '_failed'] += 1
    return ok


@pytest.fixture(scope='module', params=[None, 0, 20], ids=['off', 'immediate', 'held'])
def cell(request):
    hold = request.param
    results = Counter(read=[], delete=[])
    yield hold, results
    if len(results['read']) != 100 or len(results['delete']) != 10:
        return  # A filtered or interrupted run is not a full cell.
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == 'darwin' else 1024)
    fields = ['recording_fence', 'writer=off' if hold is None else f'writer=10/s hold_ms={hold}']
    for name in ('read', 'delete'):
        times = results[name]
        fields.append(f"{name}_failed={results[name + '_failed']}/{len(times)} "
                      f"{name}_median_ms={statistics.median(times):.1f} {name}_worst_ms={max(times):.1f}")
    print('\n' + ' '.join(fields) + f" writes={results['writes']} writer_errors={results['writer_errors']} "
          f"slowest_write_ms={results['slowest']:.1f} peak_rss_MiB={peak:.1f}")
    if hold is None:
        assert not results['read_failed'] and not results['delete_failed']
    else:
        assert results['writes'] > 0 and not results['writer_errors']


def test_reads(cell, activated, recording):
    hold, results = cell
    read, root, _ = recording
    original = next(root.glob('encode_*.mp4')).read_bytes()
    assert read('video').content == original
    with farm(activated[1], hold, results):
        for _ in range(100):
            measure(results, 'read', lambda: read('video'),
                    lambda response: response.status_code == 200 and response.content == original)


@pytest.mark.parametrize('rep', range(10))
def test_delete(cell, activated, recording, rep):
    hold, results = cell
    _, engine, root, tid, _, _ = activated
    video = next(root.glob('encode_*.mp4'))
    with farm(engine, hold, results):
        deleted = measure(results, 'delete', lambda: remove(activated),
                          lambda response: response.status_code in (200, 204))
    if deleted:
        with engine.connect() as db:
            assert db.exec_driver_sql('SELECT count(*) FROM timelapses WHERE id=%s', (tid,)).scalar_one() == 0
        assert not video.exists()
