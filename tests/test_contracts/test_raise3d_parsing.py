import pytest

from modules.printers.parsing.raise3d import combine_state, parse_status, parse_system, read_shape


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


@pytest.mark.parametrize('running', ['idle', 'completed', 'error', 'busy', 'running', 'paused', 'future'])
def test_only_idle_accepts_a_job_without_status(running):
    assert combine_state(running, {'job_id': 42}) == ('IDLE' if running == 'idle' else 'UNKNOWN')
    for invalid in (None, '', 'future', False, []):
        assert combine_state(running, {'job_status': invalid}) == 'UNKNOWN'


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
    assert parse_status({'running_status': 'idle'}, {}, {}, {}).internal_state == 'IDLE'
    reading = parse_status({'running_status': 'idle'}, None, {'heatbed_cur_temp': True}, None)
    assert reading.nozzle_temp is reading.bed_temp is reading.progress_percent is None


def test_two_nozzles_and_completed_job():
    status = parse_status({'running_status': 'completed'}, {'job_status': 'completed'}, {},
                          {'nozzle_cur_temp': 180}, {'nozzle_cur_temp': 195})
    assert status.finished and status.nozzle_temp == 180
    assert [n['temp'] for n in status.extruders] == [180, 195]


@pytest.mark.parametrize('value,bucket', [
    (0, '0'), (0.25, 'between 0 and 1'), (1, '1'), (1.5, 'above 1 to 100'), (100, 'above 1 to 100'),
    (101, 'other'), (-1, 'other'), (True, 'other'), ('1', 'other'), (None, 'other'),
])
def test_report_buckets_progress_without_disclosing_it(value, bucket):
    shape = read_shape('/job/currentjob', 200, {'data': {'print_progress': value}}, 'session', password='abc')
    assert shape['print_progress'] == bucket


def test_report_limits_field_names_and_rejects_private_values():
    data = {f'field{i:02}': i for i in reversed(range(45))}
    data.update({'!': 1, 'A' * 41: 1, 'A\n': 1, 'A_session': 1, 'A_abc': 1, 'job_status': 'private.gcode'})
    shape = read_shape('/job/currentjob', 200, {'status': True, 'error': {'code': '1234567890'}, 'data': data},
                       'session', password='abc')
    assert list(shape['keys']) == [f'field{i:02}' for i in range(40)]
    assert set(shape) == {'keys', 'http', 'data'}
    for word in ('session', 'a_session', 'abc', 'abc_extra', 'a' * 21, 'bad\n', 'BAD', [], False):
        shape = read_shape('/printer/runningstatus', 200, {'data': {'running_status': word}}, 'session', password='abc')
        assert 'running_status' not in shape


@pytest.mark.parametrize('code,data,kind', [(404, None, 'null'), ('404', [], 'other')])
def test_report_error_shape(code, data, kind):
    shape = read_shape('/job/currentjob', 404, {'status': 0, 'error': {'code': code}, 'data': data},
                       'session', password='abc')
    assert shape == {'http': 404, 'envelope_status': 0, 'error_code': code, 'data': kind, 'keys': {}}


@pytest.mark.parametrize('status,code,allowed', [
    (-1, 0, True), (99, '0001', True), (1, 9999, True),
    (-2, -1, False), (100, 10000, False), ('0', '12345', False), (True, 1.0, False),
    (37, '1370', False), (68, 1680, False),
])
def test_report_limits_numbers_and_omits_credentials(status, code, allowed):
    shape = read_shape('/printer/system', 200, {'status': status, 'error': {'code': code}}, '37', password='68')
    if allowed:
        assert shape['envelope_status'] == status and shape['error_code'] == code
    else:
        assert 'envelope_status' not in shape and 'error_code' not in shape
