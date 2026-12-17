"""Synthetic status changes through the real MQTT callback and scoped HTTP reads."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.test_contracts.test_ams_environment_behavior import ams_client
from tests.test_contracts.test_api_token_delegation_behavior import review_db, token_client
from tests.test_contracts.test_h3c_inventory import inventory
from tests.test_contracts.test_h3c_readonly import capture_packet
from tests.test_contracts.test_printer_offline_behavior import offline_store, v2_offline_monitor


def readings(db):
    return db.execute(text('SELECT ams_unit, humidity, dry_status, dry_minutes_left, dry_target_temp, dry_filament '
                           'FROM ams_telemetry WHERE printer_id=199 ORDER BY id')).all()


def test_partial_change_between_heartbeats_throttled_per_unit_and_retried(
        inventory, offline_store, v2_offline_monitor, monkeypatch):
    events = []
    monkeypatch.setattr(v2_offline_monitor[2], 'ws_push', lambda kind, data: events.append(data))
    send, view, _ = inventory
    send({'fun2': '20', 'ams': {'ams': [{'id': str(i), 'info': '03', 'humidity': str(i+2), 'dry_time': 0}
                                        for i in range(2)]}})
    assert readings(offline_store) == [(0, 2, 'off', 0, None, None), (1, 3, 'off', 0, None, None)]
    send({'ams': {'ams': [{'id': '1', 'info': '23', 'dry_time': '200',
                            'dry_setting': {'dry_temperature': '65', 'dry_filament': ' PETG '}}]}}, 2001)
    assert readings(offline_store)[-1] == (1, 3, 'drying', 200, 65, 'PETG')
    assert view()['ams_drying'] == [dict(unit=1, label=None, status='drying', minutes_left=200,
                                         target_temp_c=65, filament='PETG')]
    send({'ams': {'ams': [{'id': '1', 'dry_time': 199}]}}, 2002)
    send({'ams': {'ams': [{'id': '1', 'info': '33', 'dry_time': 0}]}}, 2003)
    send({'ams': {'ams': [{'id': '0', 'info': '13'}]}}, 2004)
    assert readings(offline_store)[2:] == [(1, 3, 'drying', 200, 65, 'PETG'), (0, 2, 'checking', 0, None, None)]
    send({'ams': {'tray_now': '255'}}, 2030)
    assert events[-1]['ams_drying_changed'] is True
    assert len(readings(offline_store)) == 4
    offline_store.execute(text("CREATE TRIGGER reject_change BEFORE INSERT ON ams_telemetry "
                               "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"))
    offline_store.commit()
    send({'mc_percent': 0}, 2031)
    assert len(readings(offline_store)) == 4
    offline_store.execute(text('DROP TRIGGER reject_change'))
    offline_store.commit()
    send({'mc_percent': 0}, 2032)  # A busy database is not retried at every message.
    assert len(readings(offline_store)) == 4
    send({'mc_percent': 0}, 2041)
    assert readings(offline_store)[4:] == [(1, 3, 'cooling', 0, 65, 'PETG')]
    send({'ams': {'ams': [{'id': '1', 'info': '03'}]}}, 2072)
    assert readings(offline_store)[5:] == [(1, 3, 'off', 0, 65, 'PETG')]
    send({'mc_percent': 0}, 2300)
    assert readings(offline_store)[6:] == [(0, 2, 'checking', 0, None, None), (1, 3, 'off', 0, 65, 'PETG')]


def test_zone_delta_preserves_its_own_sensor_and_label(inventory, offline_store):
    send, view, _ = inventory
    offline_store.execute(text("UPDATE printers SET model='H3C' WHERE id=199"))
    offline_store.commit()
    send(capture_packet('ams3h-loaded'))
    send({'ams': {'ams': [{'id': '32', 'zone_info': [{'zone_id': 0, 'info': '26', 'dry_time': 200}]}]}}, 2001)
    assert readings(offline_store)[2:] == [(0, 2, 'drying', 200, None, None)]
    assert view()['ams_drying'][0]['label'] == 'Slots 6, 8'


@pytest.mark.parametrize('age', [0, 901])
def test_drying_latest_row_scope_and_expiry(ams_client, review_db, age):
    from modules.printers import routes_crud
    from modules.printers.integration_floor import ams_environment
    client, issue, _ = ams_client
    client.app.include_router(routes_crud.router)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    at = now - timedelta(seconds=age)
    review_db.execute(text("UPDATE printers SET slot_count=4 WHERE slot_count IS NULL"))
    review_db.execute(text("UPDATE ams_telemetry SET recorded_at=:at WHERE printer_id=199"), {'at': at.replace(tzinfo=None)})
    for stamp, status in [(at, 'drying'), (at - timedelta(seconds=30), 'off')]:
        review_db.execute(text("INSERT INTO ams_telemetry(printer_id,ams_unit,humidity,dry_status,dry_minutes_left,"
                               "dry_target_temp,dry_filament,recorded_at) VALUES(199,0,4,:status,200,65,'PETG',:at)"),
                          {'status': status, 'at': stamp.replace(tzinfo=None)})
    review_db.commit()
    headers = issue(['read:printers'])
    path = '/printers/199/ams/current'
    assert client.get(path, headers=headers).status_code == 404
    assert 199 not in [p['id'] for p in client.get('/printers', headers=headers).json()]
    review_db.execute(text('UPDATE printers SET org_id=1,is_active=1 WHERE id=199'))
    review_db.commit()
    expected = None if age else dict(status='drying', minutes_left=200, target_temp_c=65, filament='PETG')
    [current] = client.get(path, headers=headers).json()['units']
    [floor] = ams_environment(review_db, [199], now)[199]
    assert current['humidity'] == floor['bambu_level'] == 4
    assert current['drying'] == floor['drying'] == expected
    assert ams_environment(review_db, [199], at + timedelta(minutes=15))[199][0]['drying']['minutes_left'] == 200
    [printer] = [p for p in client.get('/printers', headers=headers).json() if p['id'] == 199]
    assert printer.get('ams_drying') == ([dict(unit=0, label=None, **expected)] if expected else None)


@pytest.mark.parametrize('info,status,kept', [('33', 'cooling', 'cooling'), ('63', 'heat_out_of_control', 'heat_out_of_control'),
                                              ('23', 'drying', None)])
def test_silence_ends_a_countdown_but_not_a_fault(inventory, offline_store, info, status, kept):
    send, view, _ = inventory
    send({'ams': {'ams': [{'id': '0', 'info': info, 'humidity': '2'}]}})
    assert readings(offline_store)[0][2] is None
    send({'fun2': '20'}, 2001)
    assert readings(offline_store)[-1][2] == status
    for at in (2300, 2600, 2900):
        send({'ams': {'ams': [{'id': '0', 'humidity': '4'}]}}, at)
    assert readings(offline_store)[-1][1:3] == (4, kept)
    assert ('ams_drying' in view()) is bool(kept)


def test_printer_that_reports_its_ams_once_keeps_its_humidity_history(inventory, offline_store):
    """An A1 capture has 3 AMS reports in 4,793 messages."""
    send, _, _ = inventory
    send({'ams': {'ams': [{'id': '0', 'info': '1002', 'humidity': '3', 'dry_time': 0}]}})
    for at in range(2310, 6000, 310):
        send({'mc_percent': 1}, at)
    rows = readings(offline_store)
    assert len(rows) >= 12 and set(rows) == {(0, 3, 'off', 0, None, None)}


def test_unit_numbers_follow_the_units_that_exist(inventory, offline_store):
    send, _, _ = inventory
    numbers = lambda: {r[0]: int(r[1]) for r in readings(offline_store)[-2:]}
    units = [{'id': '0', 'humidity': '2'}, {'id': '128', 'humidity': '3', 'dry_time': 200}]
    send({'ams': {'ams_exist_bits': '11', 'ams': units[1:]}})
    assert readings(offline_store)[-1][:3] == (1, 3, 'drying')
    send({'ams': {'ams': units}}, 2301)
    assert numbers() == {0: 2, 1: 3}
    # The idle unit stays quiet for an hour while the other one counts down.
    for at in range(2610, 6300, 310):
        send({'ams': {'ams': [{'id': '128', 'dry_time': 190}]}}, at)
        assert numbers() == {0: 2, 1: 3}
    count = len(readings(offline_store))
    send({'ams': {'ams_exist_bits': '1', 'ams': units[:1]}}, 6600)
    # The unplugged unit gets one empty row, which ends its 'drying'.
    assert sorted(r[:3] for r in readings(offline_store)[count:]) == [(0, 2, None), (1, None, None)]
    count = len(readings(offline_store))
    send({'ams': {'ams_exist_bits': '1', 'ams': units[:1]}}, 6910)
    assert [r[:2] for r in readings(offline_store)[count:]] == [(0, 2)]


def test_detached_ams_clears_its_fault(inventory, offline_store):
    send, view, _ = inventory
    units = [{'id': '0', 'info': '03', 'humidity': '2'}, {'id': '128', 'info': '64', 'humidity': '3'}]
    send({'fun2': '20', 'ams': {'ams_exist_bits': '11', 'ams': units}})
    assert view()['ams_drying'][0]['unit'] == 1
    send({'ams': {'ams_exist_bits': '1', 'ams': units[:1]}}, 2005)
    assert 'ams_drying' not in view()
    # Attached again with the same fault: shown after the 30 second limit, not at the next five-minute row.
    send({'ams': {'ams_exist_bits': '11', 'ams': units}}, 2040)
    assert view()['ams_drying'][0]['status'] == 'heat_out_of_control'
    send({'ams': {'ams': []}}, 2080)
    assert 'ams_drying' not in view()
    count = len(readings(offline_store))
    send({'ams': {'ams': []}}, 2400)
    assert len(readings(offline_store)) == count
    # A single HT afterwards is the first unit.
    send({'ams': {'ams': units[1:]}}, 2440)
    assert view()['ams_drying'][0]['unit'] == 0


def test_the_unit_that_moves_up_shows_its_own_drying_at_once(inventory, offline_store):
    send, view, _ = inventory
    units = [{'id': str(i), 'info': '23', 'humidity': '2', 'dry_time': minutes, 'dry_setting': {'dry_temperature': temp}}
             for i, minutes, temp in ((0, 200, 65), (1, 90, 45))]
    send({'fun2': '20', 'ams': {'ams_exist_bits': '3', 'ams': units}})
    send({'ams': {'ams_exist_bits': '2', 'ams': units[1:]}}, 2005)
    row, = view()['ams_drying']
    assert (row['unit'], row['minutes_left'], row['target_temp_c']) == (0, 90, 45)
    count = len(readings(offline_store))
    send({'ams': {'ams': [{'id': '1', 'dry_time': 89}]}}, 2006)
    assert len(readings(offline_store)) == count


def test_a_presence_change_without_a_unit_list_clears_a_fault(inventory, offline_store):
    send, view, _ = inventory
    units = [{'id': '0', 'info': '03', 'humidity': '2'}, {'id': '128', 'info': '64', 'humidity': '3'}]
    send({'fun2': '20', 'ams': {'ams_exist_bits': '11', 'ams': units}})
    send({'ams': {'ams_exist_bits': '1'}}, 2005)
    assert 'ams_drying' not in view()


def test_a_unit_removed_while_the_printer_was_off_clears_its_fault(inventory, offline_store, v2_offline_monitor):
    from modules.printers.monitors.live_state import reset_mqtt
    send, view, _ = inventory
    monitor, _, runtime = v2_offline_monitor
    units = [{'id': '0', 'info': '03', 'humidity': '2'}, {'id': '1', 'info': '63', 'humidity': '3'}]
    send({'fun2': '20', 'ams': {'ams_exist_bits': '3', 'ams': units}})
    reset_mqtt(monitor, runtime)
    # A report that names one of two attached units proves nothing about the other.
    send({'fun2': '20', 'ams': {'ams_exist_bits': '3', 'ams': units[:1]}}, 2035)
    assert view()['ams_drying'][0]['unit'] == 1
    send({'ams': {'ams_exist_bits': '1', 'ams': units[:1]}}, 2040)
    assert 'ams_drying' not in view()
    count = len(readings(offline_store))
    send({'mc_percent': 1}, 2080)
    assert len(readings(offline_store)) == count


def test_fault_without_climate_readings_is_ended_by_off(inventory, offline_store):
    send, view, _ = inventory
    unit = {'id': '0', 'humidity_raw': '0', 'temp': '0.0'}
    send({'fun2': '20', 'ams': {'ams': [{**unit, 'info': '03'}]}})
    assert not readings(offline_store)
    send({'ams': {'ams': [{**unit, 'info': '63'}]}}, 2001)
    assert view()['ams_drying'][0]['status'] == 'heat_out_of_control'
    send({'ams': {'ams': [{**unit, 'info': '03'}]}}, 2040)
    assert 'ams_drying' not in view()
    count = len(readings(offline_store))
    send({'ams': {'ams': [{**unit, 'info': '03'}]}}, 2400)
    assert len(readings(offline_store)) == count


@pytest.mark.parametrize('after', ['63', '03'])
def test_reconnect_confirms_or_ends_a_stored_fault(inventory, offline_store, v2_offline_monitor, after):
    from modules.printers.monitors.live_state import reset_mqtt
    send, view, _ = inventory
    monitor, _, runtime = v2_offline_monitor
    unit = {'id': '0', 'humidity_raw': '0', 'temp': '0.0'}
    send({'fun2': '20', 'ams': {'ams': [{**unit, 'info': '63'}]}})
    count = len(readings(offline_store))
    for _ in range(2):  # A second drop before the first report changes nothing.
        reset_mqtt(monitor, runtime)
    assert 'fun2' not in monitor._state and not monitor._ams_inputs and monitor._ams_present is None
    send({'mc_percent': 0}, 2035)
    send({'fun2': '20', 'ams': {'ams': [{**unit, 'info': after}]}}, 2036)
    assert len(readings(offline_store)) == count + 1
    assert bool(view().get('ams_drying')) is (after == '63')
