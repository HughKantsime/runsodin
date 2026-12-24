"""Only selected slots enter evidence. Any unsupported selection fails the whole read."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_api_token_delegation_behavior import token_client, review_db
from tests.test_contracts.test_six_materials import SIX


@pytest.mark.parametrize('material', SIX + ('PCTG',))
@pytest.mark.parametrize('baseline', [True, False], ids=['trial230-vocabulary', 'current'])
@pytest.mark.parametrize('selected', [[1], [2], [1, 2]], ids=['PLA', 'six', 'both'])
def test_mixed_report_durable_outcome(token_client, review_db, monkeypatch, material, baseline, selected):
    check_mixed_report(token_client, review_db, monkeypatch, material, baseline, selected,
                       accepted=selected == [1] or not baseline)


@pytest.mark.parametrize('read_time,persist_wait,clock_latency,accepted', [
    # A wait before the receipt or before the query advances both clocks equally.
    (0.5, 0, 0, True), (2, 0, 0, True), (5, 0, 0, True),
    (2, 0.5, 0, True), (2, 2, 0, True), (2, 5, 0, True),
    # Delay after the DB samples its clock counts against the uncertainty budget.
    (2, 0, 0.5, True), (2, 0, 1, True), (2, 0, 1.000001, False),
    (2, 0, 2, False), (2, 0, 5, False),
    # Even a short query cannot move the estimated receipt before generation start.
    (0.25, 0, 0.25, True), (0.25, 0, 0.250001, False),
])
def test_pla_read_under_delay(token_client, review_db, monkeypatch, read_time,
                              persist_wait, clock_latency, accepted):
    check_mixed_report(token_client, review_db, monkeypatch, 'TPU-AMS', False, [1],
                       accepted=accepted, read_time=read_time, persist_wait=persist_wait,
                       clock_latency=clock_latency)


def check_mixed_report(token_client, review_db, monkeypatch, material, baseline, selected, *,
                       accepted, read_time=1, persist_wait=0, clock_latency=0):
    from core import material_identity, runtime_identity
    from core.ams_evidence_schema import SCHEMA_MATERIALS
    from modules.organizations import education_access, routes_education_reviews, education_ams_read_service
    from modules.printers.telemetry.bambu import ams_evidence_transactions, ams_database_clock, trusted_ams_acquisition
    from modules.printers.telemetry.bambu.ams_acquisition_collector import RawAMSAcquisitionCollector
    from modules.printers.telemetry.bambu.ams_evidence import parse_raw_ams_facts
    from modules.printers.telemetry.bambu.trusted_ams_acquisition import RuntimeBoundAMSResult

    # Simulate a parser that recognizes only the original materials.
    if baseline:
        monkeypatch.setattr(material_identity, '_MATERIALS', set(SCHEMA_MATERIALS))
    packet = {'ams': {'ams': [{'id': '0', 'tray': [
        {'id': '0', 'tray_type': 'PLA'}, {'id': '1', 'tray_type': material}]}]}}
    if 3 in selected:
        packet['ams']['ams'][0]['tray'].append({'id': '2', 'tray_type': ''})
    facts = parse_raw_ams_facts(packet)
    if not baseline and material in (*SIX, 'PCTG'):
        assert (facts[1].material, facts[1].material_state) == (material, 'reported')
    else:
        assert facts[1].material is None
    monkeypatch.setattr(education_access, 'require_education_license', lambda: None)
    key = Fernet.generate_key()
    monkeypatch.setenv('ENCRYPTION_KEY', key.decode())
    review_db.execute(text('UPDATE printers SET api_host=:host,api_key=:credential WHERE id=9'),
        {'host': 'printer.local', 'credential': Fernet(key).encrypt(b'SYNTHETIC|test-only-access').decode()})
    review_db.commit()
    runtime = SimpleNamespace(incarnation='a'*32, clock_domain='synthetic-domain')
    monkeypatch.setattr(runtime_identity, 'read_runtime_identity', lambda: runtime)
    monkeypatch.setattr(runtime_identity, 'revalidate_runtime_identity', lambda _: None)
    monkeypatch.setattr(ams_evidence_transactions, 'revalidate_runtime_identity', lambda _: None)
    monkeypatch.setattr(ams_database_clock, 'revalidate_runtime_identity', lambda _: None)
    monkeypatch.setattr(education_ams_read_service, 'SessionLocal', lambda: Session(review_db.get_bind()))

    # The collector and database observe one synthetic timeline. Keep the real
    # receipt estimator, chronology, persistence and approval checks in the path.
    epoch = datetime(2026, 1, 1, tzinfo=timezone.utc)
    elapsed = 0

    def sample_clock(db):
        return ams_database_clock.DatabaseClockAnchor(epoch + timedelta(seconds=elapsed), elapsed, elapsed)

    def sample_receipt_clock(db):
        nonlocal elapsed
        anchor = sample_clock(db)
        elapsed += clock_latency
        return ams_database_clock.DatabaseClockAnchor(anchor.database_now, anchor.query_started_monotonic, elapsed)

    monkeypatch.setattr(ams_evidence_transactions, 'sample_database_clock', sample_clock)
    monkeypatch.setattr(ams_database_clock, 'sample_database_clock', sample_clock)
    persist = education_ams_read_service.persist_ams_report

    def delayed_persist(*args, **kwargs):
        nonlocal elapsed
        elapsed += persist_wait
        with monkeypatch.context() as receipt:
            receipt.setattr(ams_database_clock, 'sample_database_clock', sample_receipt_clock)
            return persist(*args, **kwargs)

    monkeypatch.setattr(education_ams_read_service, 'persist_ams_report', delayed_persist)

    def network(config, **kwargs):
        nonlocal elapsed
        elapsed += read_time
        collector = RawAMSAcquisitionCollector(topic='device/fixture/report',
            configuration_key=kwargs['configuration_key'], owner_org_id=kwargs['owner_org_id'],
            selected_slots=kwargs['selected_slots'], subscribe_mid=1,
            incarnation=kwargs['operation_id'], allow_unreported=True, education=kwargs['education'], clock=lambda: elapsed)
        assert collector.acknowledge_subscription(collector.incarnation, 1, [0])
        assert collector.observe(incarnation=collector.incarnation, topic='device/fixture/report', retained=False, packet=packet)
        snapshot = collector.snapshot(configuration_key=kwargs['configuration_key'], owner_org_id=kwargs['owner_org_id'])
        assert [f.slot_number for f in snapshot.trays] == selected
        return RuntimeBoundAMSResult(True, snapshot, runtime.incarnation, runtime.clock_domain, True, None)

    monkeypatch.setattr(trusted_ams_acquisition, 'read_current_selected_ams', network)
    client, issue = token_client
    client.app.include_router(routes_education_reviews.router)
    response = client.post('/education/submissions/14/ams-read', headers=issue(['write:education']),
        json={'revision': 1, 'printer_id': 9, 'selected_slots': selected})
    assert response.status_code == (200 if accepted else 409), response.text
    if not accepted and 2 in selected:
        label = material if material and len(material) <= 32 and material.isprintable() else 'unreadable'
        detail = ('Slot 2 is empty. ' if material == '' else
                  f'Slot 2 reports a material ODIN cannot verify for Education (reported: {label}). ')
        if 3 in selected:
            detail += 'Slot 3 is empty. '
        assert response.json()['detail'] == detail + 'Load a supported material or pick another slot.'
    elif not accepted:
        assert 'ODIN could not verify AMS slot 1' in response.text
    with Session(review_db.get_bind()) as fresh:
        assert fresh.execute(text('SELECT state FROM ams_read_generations')).scalar_one() == ('ready' if accepted else 'failed')
        expected = [(n, 'PLA' if n == 1 else material, 'reported', None) for n in selected] if accepted else []
        assert fresh.execute(text('SELECT slot_number,material,material_state,mechanically_ready '
                                  'FROM ams_report_trays ORDER BY slot_number')).all() == expected
        assert fresh.execute(text('SELECT count(*) FROM ams_report_packets')).scalar_one() == int(accepted)
        assert fresh.execute(text('SELECT count(*) FROM ams_current_reads')).scalar_one() == int(accepted)
        if accepted:
            from modules.printers.services import validate_current_ams_selection
            for slot, label, _, _ in expected:
                assert validate_current_ams_selection(fresh, printer_id=9, expected_org_id=1,
                    generation_id=response.json()['generation_id'], mapping=[{'source_slot': 0, 'target_slot': slot}],
                    verified_payload=dict(payload_sha256='d'*64, storage_bytes=1, source_index=0,
                        plate_index=0, material=label)) == [slot - 1]


@pytest.mark.parametrize('material', ['Future polymer', 'bad\nlabel', 'X' * 33, '', None])
def test_unsupported_label_names_only_failed_slot(token_client, review_db, monkeypatch, caplog, material):
    check_mixed_report(token_client, review_db, monkeypatch, material, False, [1, 2], accepted=False)
    if material:
        assert material not in caplog.text


def test_empty_slot_alone(token_client, review_db, monkeypatch):
    check_mixed_report(token_client, review_db, monkeypatch, '', False, [2], accepted=False)


@pytest.mark.parametrize('material', ['Future polymer', None])
def test_empty_and_unverifiable_slots_have_separate_reasons(token_client, review_db, monkeypatch, material):
    check_mixed_report(token_client, review_db, monkeypatch, material, False, [1, 2, 3], accepted=False)
