"""Real admitted SQLite attempt with staged source facts and simulated owned read."""
import hashlib
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from sqlalchemy import text
from modules.printers.nozzle_capability import installed_nozzles
from tests.test_contracts.test_dispatch_capability import REPORT
from tests.test_contracts.test_dispatch_final_admission_behavior import setup, review_db, education_inputs
from tests.test_contracts.test_ams_evidence_transactions import RUNTIME
from modules.printers.dispatch_admission import admit
from modules.printers import dispatch
from modules.printers.telemetry.bambu.ams_acquisition_collector import RawAMSSnapshot
from modules.printers.telemetry.bambu.ams_evidence import RawTrayFact
from modules.printers.telemetry.bambu.trusted_ams_acquisition import RuntimeBoundAMSResult


@pytest.mark.parametrize('change', ['none', 'material', 'unreported', 'read_failed', 'busy', 'expired', 'cleanup', 'target',
                                    'configuration', 'job', 'grant', 'claim', 'runtime', 'runtime_replaced', 'mapping_mismatch', 'mapping_mutated'])
@pytest.mark.parametrize('phase', ['direct', 'prepared', 'concurrent', 'combined'])
def test_post_upload_gate_rechecks_same_attempt_after_read(setup, monkeypatch, change, phase):
    from core import dispatch_claims
    from core.dispatch_identity import build_identity
    from modules.printers import dispatch_ams_gate as gate
    engine, provider, old = setup
    inputs = education_inputs(setup, monkeypatch)
    source = Path(__file__).parents[1] / 'fixtures/telemetry/a1-petg-source-sanitized.3mf'
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    assert dispatch_claims.release_preparing(engine, inputs['token'])
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET plate_index=0,ams_mapping='[0]',payload_sha256=:sha,print_file_id=11 WHERE id=13"), {'sha': digest})
    job = dispatch._load_job(13); creds = dispatch._get_printer_info(9)
    identity = build_identity(creds, inputs['key'])
    claim = dispatch_claims.acquire(engine, 9, 13, identity.target_key, identity.configuration_key, digest, 1)
    inputs.update(token=claim.token, job=job, creds=creds, payload_sha256=digest)
    assert admit(engine, **inputs).admitted
    monkeypatch.setattr(gate, 'read_runtime_identity', lambda: RUNTIME)
    replaced = [False]
    def runtime_valid(runtime):
        if replaced[0]: raise ValueError('Synthetic runtime replacement')
    monkeypatch.setattr(gate, 'revalidate_runtime_identity', runtime_valid)
    original_recheck = gate.recheck_admitted
    checks = [0]
    def rechecked(*args, **kwargs):
        result = original_recheck(*args, **kwargs)
        checks[0] += 1
        if change == 'runtime_replaced' and checks[0] == 2: replaced[0] = True
        return result
    monkeypatch.setattr(gate, 'recheck_admitted', rechecked)
    held = [True]; events = []
    target = SimpleNamespace(held=lambda: held[0])
    def acquired(config, **options):
        events.append('owned_read')
        assert options['operation_id'] == inputs['token']
        assert options['selected_slots'] == (1,)
        assert engine.pool.checkedout() == 0
        statements = {
            'configuration': "UPDATE printers SET api_host='changed.example.test' WHERE id=9",
            'job': "UPDATE jobs SET hold=1 WHERE id=13",
            'grant': "UPDATE education_cost_center_printers SET state='revoked' WHERE printer_id=9",
            'claim': "UPDATE printer_dispatch_claims SET state='uncertain'",
        }
        if change in statements:
            with engine.begin() as conn: conn.execute(text(statements[change]))
        if change == 'target': held[0] = False
        snapshot = RawAMSSnapshot(inputs['token'], 'c'*32, 1,
            time.monotonic() - (20 if change == 'expired' else 0),
            options['configuration_key'], 1,
            (RawTrayFact(1, 0, 0, None if change == 'unreported' else ('PLA' if change == 'material' else 'PETG'), 'explicit_empty' if change == 'unreported' else 'reported'),),
            idle_without_error=change != 'busy', nozzles=tuple(installed_nozzles(REPORT)))
        return RuntimeBoundAMSResult(change != 'read_failed', snapshot,
            'd'*32 if change == 'runtime' else RUNTIME.incarnation, RUNTIME.clock_domain,
            change != 'cleanup', None)
    monkeypatch.setattr(gate, 'read_current_selected_ams', acquired)
    if change == 'mapping_mismatch':
        with pytest.raises(ValueError, match='differs from the admitted job'):
            gate.create_ams_start_gate(engine, admission_inputs=inputs, staged_path=str(source),
                                      mapping=[1], target_handle=target)
        assert events == []
        return
    mapping = [0]
    checked = gate.create_ams_start_gate(engine, admission_inputs=inputs, staged_path=str(source),
                                         mapping=mapping, target_handle=target)
    if change == 'mapping_mutated':
        mapping[0] = 1
    if phase == 'combined':
        from modules.printers import dispatch_capability_gate as capability, dispatch_acquisition
        monkeypatch.setattr(capability, 'inspect_payload', lambda *a: {'requirements': []})
        monkeypatch.setattr(capability, 'geometry_refusal', lambda *a: None)
        monkeypatch.setattr(dispatch_acquisition, 'bounded_bambu_report',
                            lambda *a: pytest.fail('Combined gate must use only the trusted AMS session'))
        checked = capability.create_capability_gate(job=job, creds=creds, staged_path=str(source),
            plate_number=1, target_handle=target, previous=checked)
    if phase == 'prepared':
        assert checked.prepare() is (change == 'none')
        assert checked.prepare() is False
    elif phase == 'concurrent':
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _:checked.prepare(), range(2)))
        assert sum(results) == (1 if change == 'none' else 0)
    assert checked() is (change == 'none')
    if change in ('unreported', 'read_failed'):
        assert checked.refusal.code == ('tray_material_unreported' if change == 'unreported' else 'ams_read_failed')
        if change == 'unreported':
            assert 'slot 1' in checked.refusal.detail
            assert 'set the filament type on the printer' in checked.refusal.detail
    assert checked.prepare() is False
    expected_events = [] if change == 'mapping_mutated' else ['owned_read']
    assert events == expected_events
    assert checked() is False
    assert events == expected_events
    with engine.connect() as conn:
        assert conn.execute(text('SELECT state FROM printer_dispatch_claims')).scalar_one() in ('adapter_entered', 'uncertain')


def observe_power_wait(monkeypatch):
    """Keep the real AMS, capability and outer gates so their stored refusals can be checked."""
    from modules.printers import dispatch_capability_gate as capability
    gates, attempts = [], []
    create_capability = capability.create_capability_gate
    run = dispatch._run_admitted_dispatch

    def capture_gates(**kwargs):
        checked = create_capability(**kwargs)
        if kwargs.get('previous') is not None:  # Skip preflight.
            gates.extend((kwargs['previous'], checked))
        return checked

    def capture_attempt(*args, **kwargs):
        result = run(*args, **kwargs)
        attempts.append((result, kwargs['before_start']))
        return result

    monkeypatch.setattr(capability, 'create_capability_gate', capture_gates)
    monkeypatch.setattr(dispatch, '_run_admitted_dispatch', capture_attempt)
    return gates, attempts


@pytest.mark.parametrize('protocol', ['legacy', 'v2'])
@pytest.mark.parametrize('material_matches,power_wait', [(True, None), (False, None), (True, 'read'), (True, 'command')])
def test_actual_dispatch_upload_read_and_single_start_sequence(review_db, tmp_path, monkeypatch,
                                                               protocol, material_matches, power_wait, caplog, tier_license):
    from tests.test_contracts.dispatch_test_support import configure_dispatch
    from modules.printers import dispatch_ams_gate as gate
    from modules.printers.telemetry import feature_flag
    from core import job_timeline
    notify = Mock(wraps=dispatch._notify_start_outcome)
    ws = dispatch._ws
    engine, path = configure_dispatch(review_db, tmp_path, monkeypatch, protocol='bambu')
    monkeypatch.setattr(dispatch, '_notify_start_outcome', notify)
    if power_wait:
        from modules.printers import quiet_dispatch
        from tests.test_contracts.test_power_circuits import NOTICE, create, outside
        tier_license("pro")
        create(review_db, ids=(59, 9))
        monkeypatch.setenv("AUTO_DISPATCH", "true")
        gates, attempts = observe_power_wait(monkeypatch)
    ws_events = []
    timeline = []
    monkeypatch.setattr(job_timeline, 'enqueue', timeline.append)
    monkeypatch.setattr(dispatch, '_ws', ws)
    monkeypatch.setattr(dispatch, '_ws_push', lambda name, data: ws_events.append(data))
    from core.base import AlertType
    from modules.notifications.models import AlertPreference
    from modules.notifications import alert_dispatcher
    monkeypatch.setattr(alert_dispatcher, 'should_suppress_notification', lambda **kwargs: True)
    review_db.add(AlertPreference(user_id=3, alert_type=AlertType.QUEUE_FAILED_START, in_app=True, email=False, browser_push=False))
    review_db.execute(text('UPDATE jobs SET charged_to_user_id=3,submitted_by=3 WHERE id=53'))
    review_db.commit()
    source = Path(__file__).parents[1] / 'fixtures/telemetry/a1-petg-source-sanitized.3mf'
    payload = source.read_bytes(); path.write_bytes(payload)
    with engine.begin() as conn:
        if power_wait:
            conn.execute(text("UPDATE jobs SET status='completed' WHERE id=54"))
        conn.execute(text("UPDATE jobs SET payload_sha256=:sha,ams_mapping='[0]' WHERE id=53"),
                     {'sha': hashlib.sha256(payload).hexdigest()})
        conn.execute(text("UPDATE print_files SET filaments_json='[{\"slot\": 1,\"type\":\"PETG\"}]' WHERE id=52"))
        conn.execute(text("UPDATE filament_slots SET filament_type='PETG' WHERE printer_id=59"))
    monkeypatch.setattr(gate, 'read_runtime_identity', lambda: RUNTIME)
    monkeypatch.setattr(gate, 'revalidate_runtime_identity', lambda runtime: None)
    monkeypatch.setattr(feature_flag, 'is_v2_enabled', lambda: protocol == 'v2')
    monkeypatch.setattr(dispatch.time, 'sleep', lambda *args: None)
    events = []
    def acquired(config, **options):
        events.append('fresh_read')
        if power_wait == 'read' and events.count('upload') == 1:
            outside(review_db, printer=9)
        assert events[0] == 'upload'
        assert engine.pool.checkedout() == 0
        snapshot = RawAMSSnapshot(options['operation_id'], 'c'*32, 1, time.monotonic(),
            options['configuration_key'], 1,
            (RawTrayFact(1, 0, 0, 'PETG' if material_matches else 'PLA', 'reported'),), True, nozzles=tuple(installed_nozzles(
                {'nozzle_type': 'hardened_steel', 'nozzle_diameter': .4})))
        return RuntimeBoundAMSResult(True, snapshot, RUNTIME.incarnation, RUNTIME.clock_domain, True, None)
    monkeypatch.setattr(gate, 'read_current_selected_ams', acquired)
    def uploaded(staged, remote):
        events.append('upload')
        assert Path(staged) != path and Path(staged).read_bytes() == payload
        return True
    def connect():
        if power_wait == 'command' and events.count('upload') == 1:
            outside(review_db, printer=9)
        return True
    def started(*args, **options):
        events.append('start')
        assert options['ams_mapping'] == [0]
        assert 'before_start' not in options
        return True
    if protocol == 'legacy':
        from modules.printers.adapters import bambu
        monkeypatch.setattr(bambu, 'BambuPrinter', lambda **kwargs: SimpleNamespace(
            upload_file=uploaded, connect=connect, start_print=started,
            disconnect=lambda: events.append('cleanup')))
    else:
        from modules.printers.telemetry.bambu import ftp_upload, session
        monkeypatch.setattr(ftp_upload, 'upload_file', lambda host, code, staged, remote: uploaded(staged, remote))
        monkeypatch.setattr(session, 'BambuCommandAdapter', lambda config:SimpleNamespace(
            start=connect, is_connected=lambda:True, start_print=started, stop=lambda:None))
    if power_wait:
        quiet_dispatch.dispatch_after_idle(59)
        (result, outer), = attempts
    else:
        result = dispatch.dispatch_job(59, 53)
    started_print = material_matches and not power_wait
    assert result[0] is started_print, result
    if power_wait:
        assert result == (False, NOTICE) and isinstance(result[1], dispatch.PowerWait)
        ams_gate, capability_gate = gates
        assert outer.clean_no_start is True
        for checked in (ams_gate, capability_gate, outer):
            assert checked.refusal.code == 'circuit_limit'
            assert checked.refusal.detail is result[1]
        notify.assert_not_called()
        assert not any(e['kind'] in ('dispatch_failed', 'gate_refused') for e in timeline)
        assert not any(e['status'] == 'failed' for e in ws_events)
        assert ws_events[-1] == {'job_id': 53, 'status': 'busy', 'message': NOTICE}
        assert type(ws_events[-1]['message']) is str
        assert 'Post-upload gate refused' not in caplog.text and 'Auto-dispatch failed' not in caplog.text
        marker = text("SELECT COUNT(*) FROM system_config WHERE key='quiet-dispatch:59'")
        with engine.connect() as conn:
            assert conn.scalar(marker) == 1
            assert not conn.scalar(text("SELECT COUNT(*) FROM alerts WHERE job_id=53"))
            assert conn.execute(text("SELECT actual_start,fail_reason,fail_notes FROM jobs WHERE id=53")).one() == (
                None, None, None)
    if not material_matches:
        import json
        assert 'material_mismatch' in result[1]
        assert result[1].startswith('Post-upload printer and AMS checks refused print start')
        assert any(e['status'] == 'failed' and 'material_mismatch' in e['message'] for e in ws_events)
        alert = review_db.execute(text("SELECT message,metadata_json FROM alerts WHERE job_id=53 AND alert_type='queue_failed_start'")).one()
        assert 'material_mismatch' in alert[0]
        assert json.loads(alert[1])['gate_refusal_code'] == 'material_mismatch'
        assert sum('Post-upload gate refused job_id=53 printer_id=59 code=material_mismatch' in r.message for r in caplog.records) == 1
    assert events[:2] == ['upload', 'fresh_read']
    assert events.count('start') == int(started_print)
    with engine.connect() as conn:
        assert conn.execute(text('SELECT state FROM printer_dispatch_claims')).scalar_one_or_none() == (
            'accepted' if started_print else None)
        assert conn.execute(text('SELECT status FROM jobs WHERE id=53')).scalar_one() == (
            'printing' if started_print else 'scheduled')
    if power_wait:
        with engine.begin() as conn:
            conn.execute(text("UPDATE print_jobs SET status='completed' WHERE printer_id=9 AND status='running'"))
        quiet_dispatch.retry_quiet_dispatches()
        assert len(attempts) == 2
        assert events.count('upload') == 2 and events.count('start') == 1
        with engine.connect() as conn:
            assert not conn.scalar(marker)
            assert conn.scalar(text("SELECT status FROM jobs WHERE id=53")) == 'printing'
            assert conn.scalar(text("SELECT state FROM printer_dispatch_claims WHERE job_id=53")) == 'accepted'



def test_readonly_preflight_accepts_actual_qualified_single_source_without_db_or_device():
    import hashlib
    from modules.printers.dispatch_ams_gate import preflight_ams_source
    source=Path(__file__).parents[1]/'fixtures/telemetry/a1-petg-source-sanitized.3mf'
    result=preflight_ams_source({'plate_index':0,'ams_mapping':[0]},mapping=[0],staged_path=str(source),payload_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    assert result['material']=='PETG'
