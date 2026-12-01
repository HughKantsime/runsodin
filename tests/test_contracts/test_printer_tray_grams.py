"""The same display-only count reaches manual sync, the monitor and both inventory views."""
import json
from pathlib import Path

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_h3c_readonly import capture_packet
from tests.test_contracts.test_spool_rfid_identity import (
    identity_engine, inventory, postgres_server, report, rows, seed, sync,
)
from tests.test_contracts.test_tray_identity import USER, assign, slot


WIRE = Path(__file__).parents[2] / 'frontend/src/test-fixtures/printer-tray-grams-wire.json'


def test_every_captured_physical_and_virtual_tray():
    from core.tray_grams import tray_grams
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    from modules.printers.telemetry.bambu.status_view import ams_slots_from_section

    packet = capture_packet('ams3h-loaded')
    slots = ams_slots_from_section(BambuPrintSection.model_validate(packet), h3c=True)
    assert {s.slot_number: (s.remain_g, s.tray_weight) for s in slots} == {
        n: (1000, 1000) if n in (1, 7, 9) else (None, None) for n in range(1, 10)}
    assert {int(t['id']) for t in packet['vir_slot']} == set(range(247, 256))
    assert all(tray_grams(t) == (None, None) for t in packet['vir_slot'])


def test_x1c_without_a_gram_count_keeps_its_stored_bytes(monkeypatch):
    from core import tray_identity

    path = Path(__file__).parents[1] / 'fixtures/telemetry/bambu-x1c-ams-swap.jsonl'
    with path.open() as frames:
        tray = json.loads(next(frames))['payload']['print']['ams']['ams'][0]['tray'][3]
    assert 'remain_g' not in tray
    monkeypatch.setattr(tray_identity.uuid, 'uuid4', lambda: SimpleNamespace(hex='0' * 32))
    expected = dict(id='0' * 32, observed=dict(tag=tray['tag_uid'].upper(), uuid=tray['tray_uuid'].upper(),
                    type='PETG', sub_brand='PETG HF', preset='GFG02', color='000000', exists=None),
                    pending=False, remaining=12, reported_preset=dict(tray_info_idx='GFG02', tray_type='PETG',
                    nozzle_temp_min='230', nozzle_temp_max='260'))
    state, _ = tray_identity.advance({}, tray)
    saved = []
    tray_identity.observe(lambda sql, params: saved.append(params['state']), 1, state, spool_id=56)
    assert saved == [json.dumps(expected)]


def spool_views(db, spool_id):
    from modules.inventory.routes.spools import list_spools, get_spool
    detail = get_spool(spool_id, current_user=USER, db=db)
    listing = next(row for row in list_spools(current_user=USER, db=db) if row['id'] == spool_id)
    assert listing.get('printer_reading') == detail.get('printer_reading')
    return detail


def test_valid_invalid_swap_and_accounting(inventory, sync, monkeypatch):
    from core.spool_weight_changes import notify_after_spool_commit
    from modules.inventory.routes.spools import low_stock_spools
    from modules.inventory.routes.stock import reorder_rollup
    from modules.notifications import services

    seed(inventory, tag=report()['tag_uid'], sealed=False)
    seed(inventory, 57, sealed=False)
    check_low = Mock()
    monkeypatch.setattr(services, 'check_low_spool', check_low)

    def report_tray(tray):
        # The API route owns its commit hook. The monitor caller wraps its raw commit.
        with notify_after_spool_commit() if sync.path == 'monitor' else nullcontext():
            sync(tray)

    # A real percentage-based ledger change exercises the post-commit check on both paths.
    report_tray(report(remain=4))
    check_low.assert_called_once_with(56, 1000, 40)
    check_low.reset_mock()

    # A model outside the measurement whitelist still accepts display-only grams.
    with inventory.begin() as conn:
        conn.execute(text("UPDATE printers SET model='A1', machine_type='A1' WHERE id=1"))

    def balances():
        with Session(inventory) as db:
            return (rows(inventory, 'SELECT remaining_weight_g, remaining_measured_g, remaining_measured_at, remaining_measured_printer_id FROM spools ORDER BY id'),
                    rows(inventory, 'SELECT * FROM spool_usage'),
                    low_stock_spools(current_user=USER, db=db), reorder_rollup(current_user=USER, db=db))
    tray = report(remain=96, tray_weight='1000')
    report_tray(tray)  # Compare the same loaded roll before and after its first gram count.
    before = balances()
    report_tray(tray | {'remain_g': 963})
    first = slot(inventory)
    reading = first['printer_reading']
    assert reading['grams'] == 963 and reading['nominal_g'] == 1000
    assert reading['observed_at'] and reading['disagrees']
    with Session(inventory) as db:
        spool = spool_views(db, 56)
        assert spool['printer_reading'] == reading
        normalized = {**reading, 'observed_at': '2026-11-21T12:00:00+00:00'}
        wire = json.loads(WIRE.read_text())
        for name, source in [('slot', first), ('spool', spool)]:
            projected = {**source, 'printer_reading': normalized}
            assert {key: projected[key] for key in wire[name]} == wire[name]
    for invalid in [-1, '963', -4, 1001, True, 10.5, 100_001, None]:
        report_tray(tray | {'remain_g': invalid})
        assert slot(inventory)['printer_reading'] == reading
    report_tray(report(remain=96, remain_g=1001))  # Last known nominal still applies.
    assert slot(inventory)['printer_reading'] == reading
    report_tray(tray | {'remain_g': 7})
    assert slot(inventory)['printer_reading']['grams'] == 7
    assert balances() == before
    check_low.assert_not_called()
    assign(inventory, 57)
    assert 'printer_reading' not in slot(inventory)
    with Session(inventory) as db:
        assert all('printer_reading' not in spool_views(db, sid) for sid in (56, 57))
    report_tray(tray | {'tag_uid': 'different', 'tray_uuid': 'b' * 32})
    assert 'printer_reading' not in slot(inventory)


def test_disagreement_requires_both_strict_thresholds(inventory, sync):
    seed(inventory, tag=report()['tag_uid'], sealed=False)
    # The existing percentage path gives 960 g on the first pair and 30 g on the second.
    for grams, nominal, expected in [(910, 1000, False), (909, 1000, True),
                                     (5, 200, False), (4, 200, True)]:
        percent = 96 if nominal == 1000 else 3
        sync(report(remain=percent, remain_g=grams, tray_weight=str(nominal)))
        assert slot(inventory)['printer_reading']['disagrees'] is expected


def test_untagged_count_has_no_spool_binding():
    from core.tray_identity import advance, observe, bound_reading

    tray = report(tag_uid='0000', tray_uuid='', remain_g=12)
    state, _ = advance({}, tray)
    observe(lambda *args: None, 1, state, spool_id=1)
    assert state['printer_reading']['grams'] == 12 and state['printer_reading']['spool_id'] is None
    assert not bound_reading(state, SimpleNamespace(id=1), 1, 1)


def test_legacy_acquisition_and_adapter_read_a_partly_used_last_percent():
    from modules.printers.adapters.bambu import BambuPrinter, PrinterStatus
    from modules.printers.bambu_integration import BambuMQTTClient

    packet = {'ams': [{'id': '0', 'tray': [report(remain=0, remain_g=7, tray_weight='1000')]}]}
    monitor = SimpleNamespace(_status=PrinterStatus(mqtt_received_at=1700000000.125))
    BambuPrinter._parse_ams(monitor, packet)
    slot, = monitor._status.ams_slots
    assert (slot.remain_g, slot.tray_weight, slot.empty) == (7, 1000, False)
    assert slot.grams_observed_at.timestamp() == 1700000000.125
    info, = BambuMQTTClient.get_ams_slots(SimpleNamespace(request_status=lambda: {'ams': packet}))
    assert (info.remain_g, info.tray_weight, info.is_empty) == (7, 1000, True)


def test_invalid_nominal_delta_preserves_queued_sample_and_time():
    from datetime import datetime, timezone
    from modules.printers.telemetry.bambu.ams_identity import inventory_report

    for rack in (False, True):
        held = []
        def receive(fields, second):
            units = [{'id': '32' if rack else '0', 'tray': [report(**fields)]}]
            at = datetime.fromtimestamp(second, timezone.utc)
            return inventory_report(units, previous=held, h3c=rack, received_at=at)

        held = receive({'remain_g': 1000, 'tray_weight': '1000'}, 1)
        held = receive({'remain_g': 963}, 2)
        held = receive({'remain_g': 1001, 'tray_weight': '-1'}, 3)
        tray, = held[0]['tray']
        assert (tray['remain_g'], tray['_grams_at'].timestamp()) == (963, 2)
        assert int(tray['tray_weight']) == 1000


def test_partial_material_follows_each_inventory_paths_base_binding(inventory, sync):
    seed(inventory, tag=report()['tag_uid'], sealed=False)
    sync(report(remain_g=963, tray_weight='1000'))
    reading = slot(inventory)['printer_reading']
    for partial in ({'id': '0'}, {'id': '0', 'remain_g': -1, 'tag_uid': report()['tag_uid']}):
        sync(partial)
        current = slot(inventory)
        if sync.path == 'api':
            assert current['assigned_spool_id'] is None and 'printer_reading' not in current
            assert rows(inventory, 'SELECT location_printer_id,location_slot FROM spools') == [(None, None)]
            sync(report(remain_g=963, tray_weight='1000'))
        else:
            assert current['assigned_spool_id'] == 56 and current['printer_reading'] == reading
    sync(report(tray_type=''))
    assert 'printer_reading' not in slot(inventory)


def test_one_matching_identifier_preserves_reading_but_conflicting_pair_drops_it(inventory, sync):
    seed(inventory, tag=report()['tag_uid'], sealed=False)
    sync(report(remain_g=963, tray_weight='1000'))
    reading = slot(inventory)['printer_reading']
    same = report()
    del same['tag_uid']
    sync(same)
    assert slot(inventory)['printer_reading'] == reading
    sync(report())
    sync(report(tag_uid='different', remain_g=820))
    assert 'printer_reading' not in slot(inventory)
    sync(same)  # Dropping the contradictory tag cannot recertify the cached sample.
    assert 'printer_reading' not in slot(inventory)


@pytest.mark.parametrize('field', ['tag_uid', 'tray_uuid'])
@pytest.mark.parametrize('sample', [{}, {'remain_g': 100}])
def test_rack_status_omits_partial_identity(field, sample):
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    from modules.printers.telemetry.bambu.status_view import ams_slots_from_section

    section = BambuPrintSection.model_validate({'ams': {'ams': [
        {'id': '32', 'tray': [{'id': '1', field: 'ABC', **sample}]}]}})
    assert ams_slots_from_section(section, h3c=True) == []


@pytest.mark.parametrize('rack', [False, True])
@pytest.mark.parametrize('tagged', [False, True])
def test_material_only_delta_uses_queued_nominal(rack, tagged):
    from core.tray_grams import receipt_time
    from modules.printers.telemetry.bambu.ams_identity import inventory_report

    unit = '32' if rack else '0'
    tray = dict(id='0', tray_type='PLA', remain_g=963, tray_weight='1000')
    if tagged:
        tray.update(tag_uid='abc', tray_uuid='def')
    queued = inventory_report([{'id': unit, 'tray': [tray]}], h3c=rack, received_at=receipt_time(10))
    delta = dict(id='0', tray_type='PLA', remain_g=1001, tray_weight='-1')
    batch = inventory_report([{'id': unit, 'tray': [delta]}], previous=queued, h3c=rack, received_at=receipt_time(20))
    actual, = batch[0]['tray']
    assert (actual['remain_g'], actual['_grams_at'], int(actual['tray_weight'])) == (963, receipt_time(10), 1000)
    if not rack:
        assert 'tag_uid' not in actual and 'tray_uuid' not in actual


def test_first_partial_reading_follows_existing_slot_binding(inventory, sync):
    seed(inventory, tag=report()['tag_uid'], sealed=False)
    sync(report())
    sync({'id': '0', 'tray_uuid': '  ' + report()['tray_uuid'].upper() + '  ', 'remain_g': 963})
    current = slot(inventory)
    if sync.path == 'monitor':
        assert current['printer_reading']['grams'] == 963 and current['assigned_spool_id'] == 56
    else:
        assert 'printer_reading' not in current and current['assigned_spool_id'] is None


def test_partial_reading_lost_race_is_dropped(caplog):
    import logging
    from core.tray_identity import advance, reconcile_partial_reading
    state, _ = advance({}, report(remain_g=963))
    def lose_race(sql, params):
        if sql.startswith('SELECT'):
            return SimpleNamespace(fetchone=lambda: (1, json.dumps(state), 56, report()['tag_uid'], report()['tray_uuid']))
        return SimpleNamespace(rowcount=0)
    with caplog.at_level(logging.DEBUG):
        reconcile_partial_reading(lose_race, 1, 1, {'tag_uid': report()['tag_uid'], 'remain_g': 950})
    assert any(record.levelno == logging.DEBUG and 'reading' in record.message for record in caplog.records)


def test_generic_conflicting_positions_omit_slot_and_do_not_scan_rack(monkeypatch):
    from modules.printers.telemetry.bambu import ams_identity
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    from modules.printers.telemetry.bambu.status_view import ams_slots_from_section

    original = ams_identity.ams_trays_by_slot
    def generic_only(units, **kwargs):
        assert not kwargs.get('h3c')
        return original(units, **kwargs)
    monkeypatch.setattr(ams_identity, 'ams_trays_by_slot', generic_only)
    units = [{'id': '0', 'tray': [report(), report()]}]
    assert ams_identity.inventory_report(units, received_at=1) == units
    assert ams_slots_from_section(BambuPrintSection.model_validate({'ams': {'ams': units}})) == []


def test_reader_receives_assigned_spool_even_when_tagless(inventory, sync, monkeypatch):
    from core import tray_identity
    seed(inventory, sealed=False)
    untagged = report(tag_uid='0000', tray_uuid='')
    sync(untagged)
    assign(inventory)
    captured = []
    write = tray_identity.observe

    def observe(run, slot_id, state, spool_id=None):
        captured.append(spool_id)
        return write(run, slot_id, state, spool_id)

    monkeypatch.setattr(tray_identity, 'observe', observe)
    sync(dict(untagged, remain_g=50))
    assert captured == [56]
    assert 'printer_reading' not in slot(inventory)


@pytest.mark.parametrize('bound_tag,bound_uuid,observed,delta', [
    ('NEW', None, report(), {'tray_uuid': report()['tray_uuid']}),
    ('SAME', 'NEW', report(tag_uid='SAME', tray_uuid=''), {'tag_uid': 'same', 'tray_uuid': 'OLD'}),
])
def test_partial_reading_requires_consistent_assigned_rfid(inventory, bound_tag, bound_uuid, observed, delta):
    from core.print_attempts import sqlalchemy_runner
    from core.tray_identity import advance, observe, reconcile_partial_reading

    seed(inventory, 57, tag=bound_tag, tray_uuid=bound_uuid, sealed=False, location=1)
    with Session(inventory) as db:
        db.execute(text("INSERT INTO filament_slots(id,printer_id,slot_number,assigned_spool_id) VALUES(1,1,1,57)"))
        state, _ = advance({}, observed)
        run = sqlalchemy_runner(db)
        observe(run, 1, state)
        reconcile_partial_reading(run, 1, 1, dict(delta, remain_g=963))
        saved = db.execute(text('SELECT tray_observation FROM filament_slots WHERE id=1')).scalar_one()
        assert 'printer_reading' not in json.loads(saved)


def test_first_after_reconnect_validates_saved_nominal_before_queueing():
    from core.tray_grams import receipt_time
    from modules.printers.telemetry.bambu.ams_identity import inventory_report

    batch = inventory_report([{'id': '0', 'tray': [report(remain_g=1001, tray_weight='-1')]}],
                             received_at=receipt_time(10), fits_stored_roll=lambda number, tray: False)
    tray, = batch[0]['tray']
    assert tray.get('remain_g') is None and '_grams_at' not in tray


def test_duplicate_generic_position_leaves_stored_slot_untouched(inventory, sync):
    seed(inventory, tag=report()['tag_uid'], sealed=False)
    sync(report())
    before = rows(inventory, 'SELECT assigned_spool_id,tray_observation FROM filament_slots')
    if sync.path == 'api':
        response = sync(trays=[report(), report()])
        assert response['slots_synced'] == 0
    else:
        # The base raw inventory writer explicitly requests strict validation.
        with pytest.raises(ValueError, match='AMS physical identity unavailable'):
            sync(trays=[report(), report()])
    assert rows(inventory, 'SELECT assigned_spool_id,tray_observation FROM filament_slots') == before
