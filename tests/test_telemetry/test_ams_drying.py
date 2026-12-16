"""Captured idle reports and synthetic drying states. No live printer required."""
import json
from pathlib import Path

import pytest

from modules.printers.monitors.mqtt_telemetry import parse_ams_drying, parse_ams_env
from modules.printers.telemetry.bambu.raw import BambuPrintSection


@pytest.mark.parametrize('code, expected', enumerate([
    'off', 'checking', 'drying', 'cooling', 'stopping', 'error', 'heat_out_of_control', *([None] * 9)
]))
def test_drying_status_is_gated_by_fun2(code, expected):
    unit = {'info': f'10001F{code:x}3', 'dry_time': '2'}
    assert parse_ams_drying(unit, '10F7')['status'] == expected
    for flags in (None, '10D7', 'GG', 32):
        assert parse_ams_drying(unit, flags)['status'] == 'drying'
        assert parse_ams_drying(dict(unit, dry_time='0'), flags)['status'] == 'off'
        assert parse_ams_drying({'info': unit['info']}, flags)['status'] is None


@pytest.mark.parametrize('value', [None, [], {}, True, -1, 1.5, '1.0', '', 'ZZ', '2_3', '1' * 5000])
def test_malformed_drying_cannot_discard_humidity(value):
    section = BambuPrintSection.model_validate({'fun2': '20', 'ams': {'ams': [{
        'id': '0', 'humidity': '3', 'info': 'bad hex', 'dry_time': value,
        'dry_setting': {'dry_temperature': value, 'dry_filament': []}, 'dry_sf_reason': value,
    }]}}).model_dump(exclude_unset=True)
    [reading] = parse_ams_env(section['ams'], fun2=section['fun2'])
    assert reading['humidity'] == 3
    assert reading['drying'] == dict(status=None, minutes_left=None, target_temp=None, filament=None)


@pytest.mark.parametrize('minutes,temp,expected_minutes,expected_temp', [
    ('0', '1', 0, 1), ('100000', '120', 100000, 120), (100001, 121, None, None), (-1, 0, None, None),
])
def test_drying_limits(minutes, temp, expected_minutes, expected_temp):
    unit = {'info': 'not hex', 'dry_time': minutes,
            'dry_setting': {'dry_temperature': temp, 'dry_filament': '   ' + 'P' * 80}}
    assert parse_ams_drying(unit, '20') == dict(status={0: 'off', 100000: 'drying'}.get(expected_minutes),
                                                minutes_left=expected_minutes, target_temp=expected_temp, filament='P' * 64)


def test_nozzle_extruder_and_parent_info_are_not_zone_status():
    frame = {'fun2': '20', 'device': {'nozzle': {'info': '641864'}, 'extruder': {'info': '641864'}},
             'ams': {'ams': [{'id': '32', 'info': '641864', 'zone_info': [
                 {'zone_id': 0, 'humidity': 2}, {'zone_id': 1, 'info': '23', 'dry_time': '0'}]}]}}
    zones = parse_ams_env(frame['ams'], h3c=True, fun2=frame['fun2'])
    assert [z.get('drying', {}).get('status') for z in zones] == [None, 'drying']
    assert parse_ams_env(frame, fun2=frame['fun2']) == []


def test_every_captured_ams_and_zone_is_idle_or_unknown():
    root = Path(__file__).parents[1] / 'fixtures' / 'telemetry'
    units = zones = 0
    for path in [*root.glob('bambu-*.jsonl'), *root.glob('h3c-*.json')]:
        flags = None
        with path.open() as stream:
            for frame in (map(json.loads, stream) if path.suffix == '.jsonl' else [json.load(stream)]):
                packet = frame.get('payload', frame.get('message', frame)).get('print', {})
                flags = packet.get('fun2', flags)
                for unit in packet.get('ams', {}).get('ams', []):
                    units += 1
                    assert parse_ams_drying(unit, flags)['status'] in ('off', None)
                    for zone in unit.get('zone_info', []):
                        zones += 1
                        assert parse_ams_drying(zone, flags)['status'] in ('off', None)
    assert units and zones
