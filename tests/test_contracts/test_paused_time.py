"""Boundaries and ordering of the print record pause log."""
from datetime import datetime, timedelta, timezone

import pytest

from modules.jobs.paused_time import paused_time

START = datetime(2026, 11, 1, tzinfo=timezone.utc)


def at(seconds):
    return START + timedelta(seconds=seconds)


def replay(*events, running=False, marker=0):
    rows = [(kind, at(offset), gap) for offset, kind, gap in events]
    if marker is not None:
        rows.append(('started', at(marker), 0))
    rows.sort(key=lambda row: row[1])
    return paused_time(rows, START, None if running else at(600), at(600), running)


@pytest.mark.parametrize('events,seconds', [
    ([], 0),
    ([(20, 'paused', 0), (32, 'resumed', 0)], 12),
    ([(20, 'paused', 0), (32, 'resumed', 0), (40, 'paused', 0), (55, 'ended', 0)], 27),
    ([(588, 'paused', 0)], 12),
    ([(20, 'paused', 0), (21, 'paused', 0), (32, 'resumed', 0), (33, 'resumed', 0)], 12),
    ([(32, 'resumed', 0), (20, 'paused', 0)], 12),
    ([(-10, 'paused', 0), (32, 'resumed', 0)], 0),
    ([(0, 'paused', 0), (800, 'resumed', 0)], 600),
    ([(20.1, 'paused', 0), (20.8, 'resumed', 0), (45, 'paused', 0), (45.9, 'resumed', 0)], 1),
])
def test_finished(events, seconds):
    assert replay(*events, marker=-1) == (seconds, None)


def test_running_counts_only_closed_pauses():
    assert replay((5, 'paused', 0), (12, 'resumed', 0), (40, 'paused', 0),
                  running=True) == (7, at(40).isoformat())
    assert replay(running=True) == (0, None)


@pytest.mark.parametrize('marker,expected', [(None, None), (-121, None), (-120, 0), (120, 0), (121, None)])
def test_witness_required(marker, expected):
    assert replay(marker=marker) == (expected, None)


@pytest.mark.parametrize('offset,expected', [(119, 0), (120, 0), (121, None), (600, None), (720, None), (721, 0)])
def test_gap(offset, expected):
    assert replay((offset, 'resumed', 1)) == (expected, None)


def test_missing_or_invalid_window():
    rows = [('started', START, 0)]
    for start, end in [(None, at(1)), (START, None), (START, at(-1))]:
        assert paused_time(rows, start, end, at(600), False) == (None, None)


def test_mixed_utc_forms():
    rows = [('started', '2026-11-01 00:00:00', 0), ('paused', '2026-11-01T03:00:05+03:00', 0),
            ('resumed', '2026-11-01T00:00:17Z', 0)]
    assert paused_time(rows, '2026-11-01T00:00:00', '2026-11-01 00:10:00', at(600), False) == (12, None)
