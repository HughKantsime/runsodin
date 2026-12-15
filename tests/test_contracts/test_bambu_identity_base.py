"""Ordinary and H3C monitor behaviour measured on 12c7e47e."""
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from tests.test_contracts.test_printer_offline_behavior import offline_store, review_db, token_client, v2_offline_monitor


@pytest.mark.parametrize('initial,events,expected', [
    (None, [('retained', 'C12'), ('report', 'C12')], [('P1S', 'P1S', 256, 256)] * 2),
    (None, [('stale', 'BL-P001')], [('X1C', 'X1C', 256, 256)]),
    (None, [('report', 'X9Z')], [('X9Z', 'X9Z', None, None)]),
    (None, [('product', 'X9Z')], [('X9Z', 'X9Z', None, None)]),
    ('Unknown', [('legacy', 'X9Z')], [('X9Z', 'X9Z', None, None)]),
    ('Unknown', [('product', 'X9Z')], [('X9Z', 'X9Z', None, None)]),
    (None, [('report', 'Unknown'), ('product', 'X9Z')], [('Unknown', 'Unknown', None, None)] * 2),
    (None, [('report', 'N10'), ('product', 'Bambu Lab A1')], [('H3C', 'H3C', 330, 320)] * 2),
    ('Bench 2', [('report', 'N1')], [('Bench 2', 'A1 Mini', 180, 180)]),
])
def test_base_heartbeat_identity(v2_offline_monitor, offline_store, initial, events, expected):
    monitor, _, _ = v2_offline_monitor
    offline_store.execute(text('UPDATE printers SET model=:model WHERE id=199'), {'model': initial})
    offline_store.commit()
    observations = []
    for source, value in events:
        packet = {}
        if source == 'product':
            monitor._on_product_name(value, monitor._connection_generation)
        elif source != 'legacy':
            packet['printer_type'] = value
        monitor._last_heartbeat = 0
        monitor._on_status(SimpleNamespace(raw_data={'print': packet}, mqtt_retained=source == 'retained',
                                           printer_type=value if source == 'legacy' else '',
                                           report_age_seconds=600 if source == 'stale' else 0))
        observations.append(tuple(offline_store.execute(text(
            'SELECT model,machine_type,bed_x_mm,bed_y_mm FROM printers WHERE id=199')).one()))
    assert observations == expected


def test_base_legacy_sync_refuses_new_h3c(monkeypatch, offline_store, token_client):
    from modules.printers import routes_ams
    from modules.printers.adapters import bambu
    from modules.printers.telemetry import feature_flag
    from tests.test_contracts.test_h3c_readonly import capture_packet

    offline_store.execute(text("UPDATE printers SET api_host='192.0.2.1',api_key='synthetic',model='P1S' WHERE id=199"))
    offline_store.commit()
    monkeypatch.setattr(routes_ams.crypto, 'decrypt', lambda _: 'SYNTHETIC|synthetic')
    device = bambu.BambuPrinter('192.0.2.1', 'SYNTHETIC', '')
    device._parse_status({'print': dict(capture_packet('ams3h-loaded'), printer_type='N10')}, mqtt_retained=False)
    monkeypatch.setattr(feature_flag, 'is_v2_enabled', lambda: False)
    monkeypatch.setattr(routes_ams.time, 'sleep', lambda _: None)
    monkeypatch.setattr(bambu, 'BambuPrinter', lambda **kw: SimpleNamespace(
        connect=lambda: True, get_status=device.get_status, disconnect=lambda: None))
    client, issue = token_client
    client.app.include_router(routes_ams.router)
    response = client.post('/printers/199/sync-ams', headers=issue(['admin', 'write:printers']))
    assert response.status_code == 409
    assert response.json()['detail'] == 'The printer model changed. Refresh its details and try syncing again.'


def test_h3c_product_reply_refreshes_the_rack_before_the_next_report(v2_offline_monitor, offline_store):
    from modules.printers.monitors.mqtt_status import refresh_ams_remain
    monitor, _, _ = v2_offline_monitor
    unit = {'id': '32', 'tray': [{'id': '0', 'remain': 65, 'tag_uid': '1234567890ABCDEF', 'tray_type': 'PLA'}]}
    monitor._on_status(SimpleNamespace(raw_data={'print': {'ams': {'ams': [unit]}}}, mqtt_retained=False, report_age_seconds=0))
    monitor._on_product_name('Bambu Lab H3C', monitor._connection_generation)
    refresh_ams_remain(monitor)
    assert 65 in monitor._state['_ams_remain'].values()


def test_operator_name_starting_like_a_p3c_serial_is_kept(v2_offline_monitor, offline_store):
    monitor, _, _ = v2_offline_monitor
    offline_store.execute(text("UPDATE printers SET model='331 Lab P1S' WHERE id=199"))
    offline_store.commit()
    monitor._on_product_name('Bambu Lab P1S', monitor._connection_generation)
    monitor._last_heartbeat = 0
    monitor._on_status(SimpleNamespace(raw_data={'print': {}}, mqtt_retained=False, report_age_seconds=0))
    assert tuple(offline_store.execute(text('SELECT model,machine_type FROM printers WHERE id=199')).one()) == ('331 Lab P1S', 'P1S')
