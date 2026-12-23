import pytest

from modules.printers.parsing.raise3d import combine_state, parse_status, parse_system


@pytest.mark.parametrize('running,job,expected', [
    ('idle', None, 'IDLE'), ('idle', 'stopped', 'IDLE'), ('idle', 'completed', 'IDLE'),
    ('completed', 'completed', 'IDLE'), ('completed', None, 'IDLE'),
    ('running', 'running', 'PRINTING'), ('paused', 'paused', 'PAUSED'),
    ('error', 'stopped', 'ERROR'), ('error', None, 'ERROR'),
    ('busy', 'running', 'PRINTING'), ('busy', 'paused', 'PAUSED'),
    ('busy', None, 'UNKNOWN'), ('busy', 'stopped', 'UNKNOWN'), ('busy', 'completed', 'UNKNOWN'),
    ('running', None, 'UNKNOWN'), ('paused', None, 'UNKNOWN'), ('running', 'paused', 'UNKNOWN'),
    ('paused', 'running', 'UNKNOWN'), ('running', 'completed', 'UNKNOWN'), ('running', 'stopped', 'UNKNOWN'),
    ('idle', 'running', 'UNKNOWN'), ('idle', 'paused', 'UNKNOWN'), ('error', 'running', 'UNKNOWN'),
    ('completed', 'running', 'UNKNOWN'), ('completed', 'stopped', 'UNKNOWN'),
    ('future', 'running', 'UNKNOWN'), ('idle', 'future', 'UNKNOWN'), (None, 'running', 'UNKNOWN'),
    ([], 'running', 'UNKNOWN'), ('busy', {}, 'UNKNOWN'),
])
def test_state_requires_consistent_evidence(running, job, expected):
    assert combine_state(running, {'job_status': job} if job is not None else None) == expected


@pytest.mark.parametrize('value,expected', [
    (0, None), (0.5, None), (1, None), (1.2, 1.2), (100, 100), (-1, None), (101, None),
    (True, None), ('57', None), (None, None), (float('nan'), None), (float('inf'), None), (10**500, None),
])
def test_ambiguous_or_invalid_progress_is_absent(value, expected):
    status = parse_status({'running_status': 'running'}, {'job_status': 'running', 'print_progress': value}, {}, {})
    assert status.progress_percent == expected


def test_missing_fields_and_bad_numbers():
    assert parse_system({'version': '1'}) is None
    assert parse_status({}, None, {}, {}).internal_state == 'UNKNOWN'
    assert parse_status({'running_status': 'idle'}, {}, {}, {}).internal_state == 'UNKNOWN'
    reading = parse_status({'running_status': 'idle'}, None, {'heatbed_cur_temp': True}, None)
    assert reading.nozzle_temp is reading.bed_temp is reading.progress_percent is None


def test_two_nozzles_and_completed_job():
    status = parse_status({'running_status': 'completed'}, {'job_status': 'completed'}, {},
                          {'nozzle_cur_temp': 180}, {'nozzle_cur_temp': 195})
    assert status.finished and status.nozzle_temp == 180
    assert [n['temp'] for n in status.extruders] == [180, 195]
