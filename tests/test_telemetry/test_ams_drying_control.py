"""Only synthetic reports and the tray session's in-memory MQTT client."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from modules.printers.ams_drying import BUSY, MISMATCH, limits, live_materials, refusal, safety_changed
from modules.printers.telemetry.bambu.tray_setting import control_drying
from tests.test_telemetry.test_tray_setting_reply import client, config, report, PUSHALL

START = SimpleNamespace(temp_c=45, hours=12)


def status(hardware=0):
    return {'gcode_state': 'IDLE', 'fun2': '10F7',
            'ams': {'ams': [{'id': str(i), 'info': '10001F04' if i >= 128 else '03', 'dry_sf_reason': [],
                             'tray': [{'id': '0', 'tray_type': 'PA' if i >= 128 else 'PLA'}]}
                            for i in [0, 1, 128] if i <= hardware]}}


def reply_to_command(client, reply):
    original = client.publish.side_effect

    def publish(topic, encoded):
        sent = original(topic, encoded)
        cmd = json.loads(encoded).get('print')
        if cmd:
            reply(cmd)
        return sent

    client.publish.side_effect = publish


def commands(client):
    return [json.loads(raw) for _, raw in client.publishes]


@pytest.mark.parametrize('hardware,number', [(0, 1), (1, 2), (128, 3)])
@pytest.mark.parametrize('starting', [True, False])
def test_exact_command(config, client, monkeypatch, hardware, number, starting):
    monkeypatch.setattr('modules.printers.telemetry.bambu.tray_setting.secrets.randbelow', lambda _: 41)
    packet = status(hardware)
    if not starting:
        packet['gcode_state'] = 'RUNNING'
        last = packet['ams']['ams'][-1]
        last['info'] = '64' if hardware == 128 else '63'
        del last['dry_sf_reason']
    client.answer_status = lambda: report(client, packet)
    reply_to_command(client, lambda cmd: report(client, dict(cmd, result='success')))
    check = Mock(return_value=limits(3, ['PLA', 'TPU']) if starting else None)
    code, message = control_drying(config, number, START if starting else None, check,
                                   hardware_id=hardware, timeout=.5)
    assert code == 200 and f'AMS {number}' in message
    check.assert_called_once_with(packet['ams']['ams'][-1], packet)
    assert commands(client) == [PUSHALL, {'print': {
        'command': 'ams_filament_drying', 'sequence_id': '42', 'ams_id': hardware,
        'rotate_tray': False, 'close_power_conflict': False, 'humidity': 0,
        **(dict(zone_id=0, mode=1, filament='PLA', temp=45, duration=12, cooling_temp=40)
           if starting else dict(mode=0, filament='', temp=0, duration=0, cooling_temp=0)),
    }}]
    client.disconnect.assert_called_once()


@pytest.mark.parametrize('case', [
    'retained', 'busy', 'no_state', 'no_flags', 'clear', 'bad_flags', 'no_info', 'bad_info',
    'type1', 'type2', 'ht_mismatch', 'absent', 'no_id', 'duplicate', 'bits', 'no_reasons',
    'invalid_reasons', 'drying', 'unknown_state', 'disconnect', 'early', *range(11),
])
def test_live_refusals_send_nothing(config, client, case):
    packet = status()
    ams = packet['ams']
    unit = ams['ams'][0]
    if type(case) is int:
        unit['dry_sf_reason'] = [case]
    elif case == 'busy':
        packet['gcode_state'] = 'PAUSE'
    elif case == 'no_state':
        del packet['gcode_state']
    elif case == 'no_flags':
        del packet['fun2']
    elif case in ('clear', 'bad_flags'):
        packet['fun2'] = '10D7' if case == 'clear' else 32
    elif case == 'no_info':
        del unit['info']
    elif case == 'absent':
        ams['ams'] = []
    elif case == 'no_id':
        del unit['id']
    elif case == 'duplicate':
        ams['ams'].append(unit)
    elif case == 'bits':
        ams['ams_exist_bits'] = '11'
    elif case == 'no_reasons':
        del unit['dry_sf_reason']
    elif case == 'invalid_reasons':
        unit['dry_sf_reason'] = {}
    elif case == 'early':
        subscribe = client.subscribe.side_effect
        client.subscribe.side_effect = lambda *a: (subscribe(*a), report(client, packet))
    elif case in ('bad_info', 'type1', 'type2', 'ht_mismatch', 'drying', 'unknown_state'):
        unit['info'] = dict(bad_info='zz', type1='01', type2='02', ht_mismatch='04',
                            drying='23', unknown_state='f3')[case]

    def answer():
        if case == 'disconnect':
            client.on_disconnect(client, None, 1)
        if case != 'early':
            report(client, packet, retain=case == 'retained')

    client.answer_status = answer
    check = Mock()
    code, message = control_drying(config, 1, START, check, timeout=.06)
    assert code in (409, 503) and commands(client) == [PUSHALL]
    if type(case) is int:
        assert message == refusal(case)
    check.assert_not_called()


@pytest.mark.parametrize('case', ['disconnect', 'busy', 'new_report'])
def test_changes_during_recheck(config, client, case):
    client.answer_status = lambda: report(client, status())

    def check(*args):
        if case == 'disconnect':
            client.on_disconnect(client, None, 1)
        else:
            report(client, {'gcode_state': 'RUNNING'} if case == 'busy' else {'ams': {'ams': []}})
        return limits(3, ['PLA'])

    assert control_drying(config, 1, START, check, timeout=.5)[0] != 200
    assert commands(client) == [PUSHALL]


@pytest.mark.parametrize('starting', [True, False])
def test_repeated_full_reports_do_not_hold_back_a_command(config, client, starting):
    """An H2D sends a full report every two seconds whatever happens."""
    def answer():
        report(client, {'ams': {'ams': [{'id': '0', 'humidity': '3'}]}})  # A partial one may come first.
        report(client, status())
    client.answer_status = answer
    reply_to_command(client, lambda cmd: report(client, dict(cmd, result='success')))

    def check(*_):
        newer = status()
        newer['ams']['ams'][0].update(humidity='2', temp='31.0')
        report(client, newer)
        report(client, {'ams': {'ams': [{'id': '0', 'humidity': '4'}]}})
        return limits(3, ['PLA'])

    assert control_drying(config, 1, START if starting else None, check, hardware_id=0, timeout=.5)[0] == 200


@pytest.mark.parametrize('change', [
    {'fun2': '10D7'}, {'ams': {'ams_exist_bits': '0'}}, {'ams': {'ams': [{'id': '0', 'info': '13'}]}},
    {'ams': {'ams': [{'id': '0', 'dry_sf_reason': [2]}]}}, {'ams': {'ams': [{'id': '0', 'tray': [{'id': '0', 'tray_type': 'PA'}]}]}},
    {'ams': {'ams': 'x'}}, {'gcode_state': None}, {'gcode_state': 'IDLE', 'ams': {'ams': []}},
    {'printer_type': 'H3C'}, {'machine_type': 'P3C'}, {'model': 'H3C'}, {'reported_model': 'P3C'},
    {'ams': {'ams': [{'id': '32'}]}}, {'ams': {'ams': [{'id': '033'}]}}, {'ams': None}, {'ams': []},
])
def test_relevant_change_stops_a_start_but_not_a_stop(config, client, change):
    client.answer_status = lambda: report(client, status())
    reply_to_command(client, lambda cmd: report(client, dict(cmd, result='success')))

    def check(*_):
        report(client, change)
        return limits(3, ['PLA'])

    assert control_drying(config, 1, START, check, timeout=.5)[0] == 409
    assert commands(client) == [PUSHALL]
    assert control_drying(config, 1, None, check, hardware_id=0, timeout=.5)[0] == 200


@pytest.mark.parametrize('case,expected', [('success', 200), ('refusal', 409), ('raw', 409),
    ('wrong_sequence', 503), ('wrong_unit', 503), ('wrong_command', 503), ('retained', 503),
    ('silence', 503), ('stop_silence', 503), ('disconnect', 503)])
def test_only_matching_replies_count(config, client, case, expected):
    client.answer_status = lambda: report(client, status())

    def respond(cmd):
        if 'silence' in case:
            return
        if case == 'disconnect':
            return client.on_disconnect(client, None, 1)
        changes = {'refusal': dict(result='fail', reason=8), 'raw': dict(result='fail', reason='private'),
                   'wrong_sequence': dict(sequence_id='0'), 'wrong_unit': dict(ams_id=1),
                   'wrong_command': dict(command='ams_get_rfid')}
        report(client, {**cmd, 'result': 'success', **changes.get(case, {})}, retain=case == 'retained')

    reply_to_command(client, respond)
    code, message = control_drying(config, 1, None if case == 'stop_silence' else START,
                                   lambda *_: limits(3, ['PLA']), hardware_id=0, timeout=.08)
    assert code == expected and len(commands(client)) == 2 and 'private' not in message
    if expected == 503:
        assert ('still be heating' if case == 'stop_silence' else 'still have started') in message
    if case == 'refusal':
        assert 'power adapter' in message


@pytest.mark.parametrize('materials,cap,hours,maximum,cooling', [
    (['PA', 'PLA-CF'], 45, 12, 12, 45), (['PLA Silk', 'PVA'], 45, 12, 18, 40),
    (['Unknown'], 45, 12, 12, 45), (['HIPS', 'PA'], 45, 12, 12, 45),
    (['PET', 'PCTG'], 65, 12, 12, 55), (['NYLON_GF'], 85, 12, 12, 60),
    (['ABS', 'PC', 'ASA-CF'], 80, 8, 8, 60), (['TPU_AMS'], 75, 18, 18, 40),
    (['PVA'], 85, 18, 18, 40),
])
def test_limits(materials, cap, hours, maximum, cooling):
    profile = limits(4, materials)
    assert (profile.temp_c, profile.hours, profile.max_hours, profile.cooling_temp) == (cap, hours, maximum, cooling)
    assert limits(3, materials).temp_c == min(65, cap)
    assert limits(3, materials).max_hours == 12
    assert profile.check(cap, maximum) is None
    assert profile.check(44, 1) and profile.check(cap + 1, 1)
    assert profile.check(45, maximum + 1) and profile.check(45, 0)
    assert limits(3, ['empty', None, '']) is None


@pytest.mark.parametrize('starting', [True, False])
@pytest.mark.parametrize('case', ['reported_model', 'rack_unit'])
def test_live_rack_identity_refuses_both_actions(config, client, starting, case):
    packet = status()
    if case == 'reported_model':
        packet['printer_type'] = 'H3C'
    else:
        packet['ams']['ams'][0]['id'] = '33'
    client.answer_status = lambda: report(client, packet)
    code, message = control_drying(config, 1, START if starting else None, Mock(), timeout=.5)
    assert code == 409 and 'Use the printer' in message
    assert commands(client) == [PUSHALL]


def test_stop_partial_report_uses_only_the_id_confirmed_at_that_rank(config, client):
    packet = {'fun2': '20', 'ams': {'ams_exist_bits': '11', 'ams': [{'id': '128', 'info': '64'}]}}
    client.answer_status = lambda: report(client, packet)
    reply_to_command(client, lambda cmd: report(client, dict(cmd, result='success')))
    assert control_drying(config, 2, None, lambda *_: None, timeout=.5)[0] == 200
    assert commands(client)[1]['print']['ams_id'] == 128


def test_late_success_cannot_extend_the_command_deadline(config, client, monkeypatch):
    from modules.printers.telemetry.bambu import tray_setting
    clock = [0]
    monkeypatch.setattr(tray_setting, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    client.answer_status = lambda: report(client, status())

    def late(cmd):
        clock[0] = 16
        report(client, dict(cmd, result='success'))

    reply_to_command(client, late)
    assert control_drying(config, 1, START, lambda *_: limits(3, ['PLA']))[0] == 503
    assert len(commands(client)) == 2


@pytest.mark.parametrize('missing', [None, '', '  ', 'empty', 42])
def test_untyped_tray_needs_explicit_empty_bit_to_exclude_it(missing):
    unit = {'id': 0, 'tray': [{'id': 0, 'tray_type': 'PA'}, {'id': 1, 'tray_type': missing}]}
    assert limits(3, live_materials(unit, {})).temp_c == 45
    assert limits(3, live_materials(unit, {'tray_exist_bits': '1'})).temp_c == 65
    unit['tray'].pop(0)
    assert live_materials(unit, {}) is None
    assert live_materials(unit, {'tray_exist_bits': '2'}) == ['Unknown']
    assert live_materials({'id': 0}, {}) is None


@pytest.mark.parametrize('key', ['tag_uid', 'tray_uuid', 'tray_info_idx'])
def test_same_material_replacement_stops_start(config, client, key):
    before = status()
    before['ams']['ams'][0]['tray'][0][key] = 'old'
    client.answer_status = lambda: report(client, before)

    def check(*args):
        report(client, {'ams': {'ams': [{'id': 0, 'tray': [{'id': 0, key: 'new'}]}]}})
        return limits(3, ['PLA'])

    assert control_drying(config, 1, START, check, timeout=.5) == (409, MISMATCH)
    assert commands(client) == [PUSHALL]


def test_changed_full_tray_list_even_without_a_type():
    one, two = status(), status()
    two['ams']['ams'][0]['tray'].append({'id': '1'})
    assert safety_changed(one, two) and safety_changed(two, one)
    del one['gcode_state']
    assert not safety_changed(two, one)


@pytest.mark.parametrize('missing', ['fun2', 'info', 'dry_sf_reason', 'unit', 'gcode_state'])
def test_waits_for_a_complete_start_report(config, client, missing):
    first = status()
    if missing == 'unit':
        first['ams']['ams'] = []
    elif missing in first:
        del first[missing]
    else:
        del first['ams']['ams'][0][missing]
    client.answer_status = lambda: (report(client, first), report(client, status()))
    reply_to_command(client, lambda cmd: report(client, dict(cmd, result='success')))
    assert control_drying(config, 1, START, lambda *_: limits(3, ['PLA']), timeout=.5)[0] == 200


def test_stop_accepts_complete_partial_after_incomplete_full(config, client):
    first = status()
    del first['fun2']
    last = {'fun2': '20', 'ams': {'ams': [{'id': '0', 'info': '03'}]}}
    client.answer_status = lambda: (report(client, first), report(client, last))
    reply_to_command(client, lambda cmd: report(client, dict(cmd, result='success')))
    check = Mock()
    assert control_drying(config, 1, None, check, hardware_id=0, timeout=.5)[0] == 200
    check.assert_called_once_with(last['ams']['ams'][0], last)


def test_missing_physical_trays_lower_the_limit_without_a_mask():
    unit = {'id': 1, 'tray': [{'id': 2, 'tray_type': 'PA'}]}
    load = live_materials(unit, {})
    assert load == ['Unknown', 'Unknown', 'PA', 'Unknown']
    assert limits(3, load).temp_c == 45
    assert live_materials(unit, {'tray_exist_bits': '40'}) == ['PA']
    assert live_materials({'id': 128, 'tray': [{'id': 0, 'tray_type': 'PA'}]}, {}) == ['PA']


def test_stop_waits_for_the_known_id_even_when_its_rank_changes(config, client):
    last = {'fun2': '20', 'ams': {'ams': [{'id': '128', 'info': '64'}]}}
    client.answer_status = lambda: (report(client, status(1)), report(client, last))
    reply_to_command(client, lambda cmd: report(client, dict(cmd, result='success')))
    assert control_drying(config, 2, None, Mock(), hardware_id=128, timeout=.5)[0] == 200
    assert commands(client)[1]['print']['ams_id'] == 128


def test_unbound_stop_waits_for_the_mask_even_after_a_full_report(config, client):
    last = {'fun2': '20', 'ams': {'ams_exist_bits': '10', 'ams': [{'id': '128', 'info': '64'}]}}
    client.answer_status = lambda: (report(client, status()), report(client, last))
    reply_to_command(client, lambda cmd: report(client, dict(cmd, result='success')))
    assert control_drying(config, 1, None, Mock(), timeout=.5)[0] == 200
    assert commands(client)[1]['print']['ams_id'] == 128


@pytest.mark.parametrize('count', [1, 20])
def test_fallback_uses_latest_resolvable_of_last_twenty_without_merging(config, client, count):
    first, second = status(), status()
    del first['fun2']
    del second['ams']['ams'][0]['dry_sf_reason']

    def answer():
        report(client, first)
        report(client, second)
        for _ in range(count):
            report(client, {'ams': {'ams': []}})

    client.answer_status = answer
    from modules.printers.ams_drying import UNKNOWN
    assert control_drying(config, 1, START, Mock(), timeout=.12) == (409, UNKNOWN if count == 1 else MISMATCH)
    assert commands(client) == [PUSHALL]


def test_busy_even_before_the_last_twenty_reports_blocks_start(config, client):
    def answer():
        report(client, {'gcode_state': 'RUNNING'})
        for _ in range(21):
            report(client, {'ams': {'ams': []}})
        report(client, status())
    client.answer_status = answer
    assert control_drying(config, 1, START, Mock(), timeout=.5) == (409, BUSY)
    assert commands(client) == [PUSHALL]
