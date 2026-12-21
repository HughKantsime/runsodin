"""Offline H3C dispatch against a reduced CLI slice and captured Studio command."""
import hashlib
import io
import json
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.ams_source_inspection import inspect_ams_sources
from modules.printers import dispatch, dispatch_acquisition, dispatch_ams_gate
from modules.printers.dispatch import _notify_start_outcome
from modules.printers.nozzle_capability import installed_nozzles
from modules.printers.telemetry.bambu.ams_acquisition_collector import RawAMSAcquisitionCollector
from modules.printers.telemetry.bambu.ams_acquisition_session import _valid_snapshot
from modules.printers.telemetry.bambu.trusted_ams_acquisition import RuntimeBoundAMSResult
from tests.test_contracts.dispatch_test_support import configure_dispatch
from tests.test_contracts.test_ams_evidence_transactions import RUNTIME
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_api_token_delegation_behavior import token_client
from tests.test_contracts.test_cert_E_notif_postgres import pg_engine
from tests.test_contracts.test_education_dispatch_policy import actual_education_dispatch
from tests.test_contracts.test_printer_support_levels import make_superadmin


FIXTURES = Path(__file__).parents[1] / 'fixtures/telemetry'
SLICE = FIXTURES / 'h3c-nine-tool-slice.3mf'
STUDIO = FIXTURES / 'h3c-studio-sent.3mf'
ECHO = json.loads((FIXTURES / 'h3c-project-file-echo-2026-11-21.json').read_bytes())['message']['print']
MAPPING = [8, 6, 1, 3, 4]
COLORS = ['FF6A13', 'AE835B', 'FFFFFF', '000000', 'C12E1F']


def install_reply_callbacks(wire):
    from threading import Lock
    from modules.printers.telemetry.bambu.project_reply import ProjectReplies
    wire.on_disconnect = None
    wire.project_replies = ProjectReplies(wire, Lock())


def failing_ftps_peer(monkeypatch, events, fault):
    import errno
    import ssl
    from unittest.mock import Mock
    from modules.printers.telemetry.bambu import ftp_upload

    errors = {
        'refused_connection': ConnectionRefusedError(errno.ECONNREFUSED, 'fixture detail'),
        'tls': ssl.SSLError('fixture detail'),
        'transfer': ConnectionResetError(errno.ECONNRESET, 'fixture detail'),
    }
    def connect():
        events.append('upload')
        peer = Mock()
        operation = peer.storbinary if fault == 'transfer' else peer.connect
        operation.side_effect = errors[fault]
        return peer
    monkeypatch.setattr(ftp_upload, '_ImplicitFTPS', connect)


def changed_member(name, before, after, source=SLICE):
    out = io.BytesIO()
    with ZipFile(source) as src, ZipFile(out, 'w') as dst:
        for member in src.namelist():
            data = src.read(member)
            if member == 'Metadata/' + name:
                assert before in data
                data = data.replace(before, after, 1)
            dst.writestr(member, data)
    return out.getvalue()


@pytest.mark.parametrize('before,after,reason', [
    (b'group_id="4"', b'group_id="8"', 'no matching nozzle'),
    (b'volume_type="Standard"', b'volume_type="Other"', 'tool type'),
    (b'nozzle_diameter="0.40"', b'nozzle_diameter="0.60"', 'diameter'),
])
def test_inconsistent_rack_slice(before, after, reason):
    with pytest.raises(ValueError, match=reason):
        inspect_ams_sources(changed_member('slice_info.config', before, after))


def test_one_nozzle_slice():
    with ZipFile(SLICE) as src:
        settings = src.read('Metadata/project_settings.config')
    project = json.loads(settings)
    project['extruder_nozzle_count'] = ['1']
    with pytest.raises(ValueError, match='nine tools'):
        inspect_ams_sources(changed_member('project_settings.config', settings, json.dumps(project).encode()))


def test_unlisted_gcode_tool():
    with pytest.raises(ValueError, match='tool change'):
        inspect_ams_sources(changed_member('plate_1.gcode', b'\nT4\n', b'\nT5\n'))


@pytest.mark.parametrize('fixture', [SLICE, STUDIO, *(FIXTURES / f'h3c-cli-{kind}.3mf' for kind in ('two', 'five', 'single'))])
def test_reduced_fixture_checksum(fixture):
    assert fixture.stat().st_size < 300_000
    with ZipFile(fixture) as z:
        code = z.read('Metadata/plate_1.gcode')
        assert hashlib.md5(code).hexdigest().upper().encode() == z.read('Metadata/plate_1.gcode.md5')


def test_studio_mapping_matches_captured_echo():
    from modules.printers.telemetry.bambu.ams_identity import print_mapping_fields
    groups = [s.group_id for s in inspect_ams_sources(STUDIO.read_bytes()).sources]
    fields = print_mapping_fields(groups + [-1] * 3, h3c=True)
    assert fields == {k: ECHO[k] for k in fields}


@pytest.fixture
def target(review_db, monkeypatch, tmp_path):
    engine, path = configure_dispatch(review_db, tmp_path, monkeypatch, 'bambu', slot_count=9)
    path.write_bytes(STUDIO.read_bytes())
    report = json.loads((FIXTURES / 'h3c-ams3h-loaded-2026-11-21.json').read_bytes())['message']['print']
    slots = {n: ('888888', 'TPU' if n == 7 else 'PLA') for n in range(9)}
    slots.update({n: (color, 'PLA') for n, color in zip(MAPPING, COLORS)})
    report['ams']['ams'][0]['tray'] = [dict(id=str(n), tray_type=material, tray_color=color + 'FF')
                                       for n, (color, material) in slots.items()]
    report['ams']['tray_exist_bits'] = hex(511 << 28)
    from modules.models_library.threemf_parser import parse_3mf
    filaments = [dict(slot=f.slot, type=f.type, color=f.color) for f in parse_3mf(str(path)).filaments]
    with engine.begin() as conn:
        conn.execute(text("UPDATE printers SET model='H3C', tags='[]', shared=FALSE, timelapse_enabled=FALSE, bed_x_mm=NULL,bed_y_mm=NULL,installed_nozzles=:tools WHERE id=59"),
                     {'tools': json.dumps(installed_nozzles(report, include_rack=True))})
        conn.execute(text('DELETE FROM filament_slots WHERE printer_id=59'))
        for n, (color, material) in slots.items():
            conn.execute(text('INSERT INTO filament_slots(printer_id,slot_number,color_hex,filament_type) '
                              'VALUES(59,:n,:color,:material)'), dict(n=n+1,color=color,material=material))
        conn.execute(text('UPDATE jobs SET ams_mapping=:mapping,payload_sha256=:sha WHERE id=53'),
                     dict(mapping=json.dumps(MAPPING),sha=hashlib.sha256(path.read_bytes()).hexdigest()))
        conn.execute(text('UPDATE print_files SET filaments_json=:f WHERE id=52'), dict(f=json.dumps(filaments)))
    monkeypatch.setattr(dispatch_acquisition, 'bounded_bambu_report', lambda *a: report)
    monkeypatch.setattr(dispatch_ams_gate, 'read_runtime_identity', lambda: RUNTIME)
    monkeypatch.setattr(dispatch_ams_gate, 'revalidate_runtime_identity', lambda runtime: None)

    def acquire(config, *, configuration_key, owner_org_id, selected_slots, operation_id, nozzle_dual, timeout):
        started = time.monotonic()
        collector = RawAMSAcquisitionCollector(topic=config.topic_report, configuration_key=configuration_key,
            owner_org_id=owner_org_id, selected_slots=selected_slots, subscribe_mid=1, incarnation=operation_id,
            allow_unreported=True, nozzle_dual=nozzle_dual, h3c=config.h3c)
        assert collector.acknowledge_subscription(operation_id, 1, [0])
        assert collector.observe(incarnation=operation_id, topic=config.topic_report, retained=False, packet=report)
        snapshot = collector.snapshot(configuration_key=configuration_key, owner_org_id=owner_org_id)
        assert _valid_snapshot(snapshot, key=configuration_key, owner=owner_org_id, slots=selected_slots,
                               incarnation=operation_id, started=started, deadline=started+timeout,
                               now=time.monotonic(), allow_unreported=True, h3c=config.h3c)
        return RuntimeBoundAMSResult(True, snapshot, RUNTIME.incarnation, RUNTIME.clock_domain, True, None)
    monkeypatch.setattr(dispatch_ams_gate, 'read_current_selected_ams', acquire)
    return path, report


@pytest.mark.parametrize('problem,reason', [
    (None, None), ('missing', 'Choose a position for filament 5.'), ('range', 'Filament 1 needs an onboard tray in positions 1 to 9.'),
    ('external_ht', 'Filament 1 needs an onboard tray in positions 1 to 9.'),
    ('duplicate', 'Choose separate positions for the two filaments assigned to position 7.'),
    ('empty', 'Position 9 is empty.'), ('wrong_material', 'Filament 1 needs PLA. Position 9 holds ABS.'),
    ('absent', 'Position 9 needs a reported, installed tool.'),
    ('diameter', 'Filament 1 was sliced for a 0.4 mm standard tool. Position 9 holds a 0.6 mm standard tool.'),
    ('standard_on_tpu', 'Filament 1 was sliced for a 0.4 mm standard tool. Position 9 holds a TPU tool.'),
    ('tpu_on_standard', 'Filament 1 was sliced for a 0.4 mm TPU tool. Position 9 holds a standard tool.'),
    ('calibration', None),
    ('wrong_model', 'printer_model_mismatch'), ('bed', '330 x 320'),
])
def test_offline_plate_checks_without_opt_in(target, review_db, problem, reason):
    from modules.printers.dispatch_capability_gate import static_refusal
    path, report = target
    creds, job = dispatch._get_printer_info(59), dispatch._load_job(53)
    if problem in ('wrong_model', 'bed'):
        member = 'project_settings.config'
        with ZipFile(path) as z:
            old = z.read('Metadata/' + member)
        new = json.dumps({**json.loads(old), 'printer_model': 'Bambu Lab P1S'}).encode()
        if problem == 'bed':
            with ZipFile(path) as z:
                old = z.read('Metadata/plate_1.json')
            plate = json.loads(old)
            plate['bbox_all'][2] = 331
            member, new = 'plate_1.json', json.dumps(plate).encode()
        path.write_bytes(changed_member(member, old, new, path))
        refusal = static_refusal(path, 1, creds)
        assert reason in (refusal.code + refusal.detail)
        return
    mapping = MAPPING.copy()
    if problem == 'duplicate': mapping[0] = mapping[1]
    if problem == 'missing': mapping.pop()
    if problem == 'range': mapping[0] = 9
    if problem == 'external_ht': mapping[0] = 128
    if problem in ('empty', 'wrong_material'):
        review_db.execute(text('UPDATE filament_slots SET filament_type=:m WHERE printer_id=59 AND slot_number=9'),
                          {'m': 'empty' if problem == 'empty' else 'ABS'})
        review_db.commit()
    tools = json.loads(creds['installed_nozzles'])
    tool = next(row for row in tools if row.get('position') == 9)
    if problem == 'calibration':
        assert all('calibration_clear' not in row for row in tools)
        report['3D']['uncalibrated_nozzles'] = [16]
        tools = installed_nozzles(report, include_rack=True)
    if problem == 'absent': tool['present'] = False
    if problem == 'diameter': tool['diameter'] = 0.6
    if problem == 'standard_on_tpu': tool['type'] = 'HT01'
    if problem == 'tpu_on_standard':
        with ZipFile(path) as z: xml = z.read('Metadata/slice_info.config')
        from xml.etree import ElementTree
        tree = ElementTree.fromstring(xml)
        for node in (tree.find('.//filament[@id="1"]'), tree.find('.//nozzle[@id="8"]')):
            node.set('volume_type', 'TPU285')
        path.write_bytes(changed_member('slice_info.config', xml, ElementTree.tostring(tree), path))
    creds['installed_nozzles'] = tools
    job['ams_mapping'] = mapping
    job['payload_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    options, error = dispatch._validated_print_options(job, creds, path, job['payload_sha256'])
    if reason:
        assert (options, error) == (None, reason)
        codes = {'missing': 'ams_mapping_required', 'range': 'onboard_tray_required', 'external_ht': 'onboard_tray_required',
                 'duplicate': 'duplicate_position',
                 'empty': 'tray_material_unreported', 'wrong_material': 'material_mismatch', 'absent': 'nozzle_mismatch',
                 'diameter': 'nozzle_mismatch',
                 'standard_on_tpu': 'nozzle_mismatch', 'tpu_on_standard': 'nozzle_mismatch'}
        assert error.code == codes[problem]
    elif problem == 'calibration':
        assert error is None and options['ams_mapping'] == MAPPING, 'an undecodable calibration list does not refuse'
    else:
        assert options['ams_mapping'] == MAPPING


@pytest.mark.parametrize('protocol', ['legacy', 'v2'])
@pytest.mark.parametrize('outcome', ['manual', 'auto', 'farm_mapping', 'colour_changed', 'inventory_colour_changed', 'crossed', 'crossed_empty_tray', 'uncalibrated', 'timeout', 'busy', 'lock_unavailable', 'transfer', 'refused_connection', 'tls', 'no_suback', 'mqtt_down', 'mqtt_lost', 'sub_refused', 'write_failed', 'upload_rejected', 'start_rejected', 'no_reply', 'reply_disconnect', 'empty_tray', 'external_after_upload', 'live_external_only', 'external_matching', 'external_matching_integer_id', 'cached_external_only', 'changed_tool'])
def test_one_checked_dispatch(target, review_db, monkeypatch, caplog, protocol, outcome):
    from modules.printers.telemetry.bambu import ftp_upload, project_reply
    from tests.test_contracts.test_multi_source_ams_dispatch import transport
    path, report = target
    events = []
    if outcome in ('no_reply', 'reply_disconnect'):
        from unittest.mock import Mock
        from modules.notifications import alert_dispatcher
        review_db.execute(text('UPDATE jobs SET submitted_by=3 WHERE id=53'))
        review_db.commit()
        # Restore the real notification path disabled by configure_dispatch, up to delivery.
        monkeypatch.setattr(dispatch, '_notify_start_outcome', _notify_start_outcome)
        staged = Mock()
        monkeypatch.setattr(alert_dispatcher, 'stage_alert', staged)
        monkeypatch.setattr(alert_dispatcher, 'deliver_staged_alert', Mock())
    if outcome == 'auto':
        review_db.execute(text('UPDATE jobs SET ams_mapping=NULL WHERE id=53'))
        review_db.commit()
    selection = MAPPING.copy()
    if outcome == 'inventory_colour_changed':
        review_db.execute(text("UPDATE filament_slots SET color_hex='0000FF' WHERE printer_id=59 AND slot_number=9"))
        review_db.commit()
    if outcome == 'farm_mapping':
        from tests.test_contracts.test_h3c_position_mapping import plate, IDENTITY
        files = plate(path)
        review_db.execute(text('UPDATE print_files SET filaments_json=:f WHERE id=52'), {'f': json.dumps(files)})
        review_db.execute(text('UPDATE jobs SET payload_sha256=:sha,ams_mapping=:m WHERE id=53'),
                          {'sha': hashlib.sha256(path.read_bytes()).hexdigest(), 'm': json.dumps(IDENTITY)})
        review_db.commit()
    if outcome in ('crossed', 'crossed_empty_tray'):
        selection[0], selection[1] = selection[1], selection[0]
        review_db.execute(text('UPDATE jobs SET ams_mapping=:m WHERE id=53'), {'m': json.dumps(selection)})
        review_db.commit()
    # Reuse the offline upload and MQTT boundary. Exercise the real reply parser.
    def after_upload():
        if outcome == 'crossed_empty_tray':
            report['ams']['tray_exist_bits'] = hex((511 ^ (1 << selection[0])) << 28)
        if outcome == 'uncalibrated':
            report['3D']['uncalibrated_nozzles'] = [16]
        if outcome in ('colour_changed', 'write_failed', 'no_reply'):
            report['ams']['ams'][0]['tray'][MAPPING[0]]['tray_color'] = 'FFFFFF00'
        if outcome in ('external_after_upload', 'cached_external_only'):
            from datetime import datetime, timezone
            state = {'rack_filament_sources': {'vir_slot': {'type': 'TPU', 'observed_at': datetime.now(timezone.utc).isoformat()}}}
            review_db.execute(text("UPDATE filament_slots SET tray_observation=:state WHERE printer_id=59 AND slot_number=9"),
                              {'state': json.dumps(state)})
            review_db.commit()
        if outcome in ('external_after_upload', 'live_external_only'):
            next(s for s in report['vir_slot'] if s['id'] == '247')['tray_type'] = 'TPU'
        if outcome.startswith('external_matching'):
            # Position 9: empty AMS tray, and the printer itself reads the filament the job needs.
            reading = next(s for s in report['vir_slot'] if s['id'] == '247')
            reading.update(tray_type='PLA', tray_color=COLORS[0] + 'FF')
            if outcome == 'external_matching_integer_id':
                reading['id'] = 247
        if outcome in ('empty_tray', 'external_after_upload', 'live_external_only', 'cached_external_only',
                       'external_matching', 'external_matching_integer_id'):
            report['ams']['tray_exist_bits'] = hex(255 << 28)
        if outcome == 'changed_tool':
            report['device']['nozzle']['exist'] &= ~(1 << 24)
    from modules.printers.adapters.bambu import BambuPrinter as LegacyPrinter
    real_upload = ftp_upload.upload_file
    sent = transport(monkeypatch, path, protocol, events, after_upload=after_upload)
    original = project_reply.publish_project
    class Wire:
        on_message = None
        on_subscribe = None

        def subscribe(self, topic):
            if outcome != 'no_suback':
                self.on_subscribe(self, None, 1, [128 if outcome == 'sub_refused' else 0])
            return (0, 1)
    wire = Wire()
    install_reply_callbacks(wire)
    def local_reply(client, topic, publish, payload):
        def send(message):
            assert publish(message)
            if outcome == 'reply_disconnect':
                wire.on_disconnect(wire, None, 1)
                return True
            if outcome == 'no_reply':
                return True
            reply = {**message['print'], 'result': 'FAIL' if outcome in ('start_rejected', 'write_failed') else 'SUCCESS',
                     'err_code': 42 if outcome in ('start_rejected', 'write_failed') else 0}
            reply['sequence_id'] = int(reply['sequence_id'])
            wire.on_message(None, None, SimpleNamespace(topic=topic, retain=False, payload=json.dumps({'print': reply}).encode()))
            return True
        return original(wire, topic, send, payload, timeout=0)
    monkeypatch.setattr(project_reply, 'publish_project', local_reply)
    from modules.printers.adapters.bambu import BambuPrinter
    from modules.printers.telemetry.bambu import session
    sender = BambuPrinter() if protocol == 'legacy' else session.BambuCommandAdapter(None)
    sender._client = wire
    if protocol == 'legacy':
        sender._topic_report = 'device/local/report'
    else:
        sender._config = SimpleNamespace(topic_report='device/local/report')
    if outcome == 'mqtt_down':
        sender.connect = lambda: False
        def offline():
            raise ConnectionRefusedError()
        sender.start = offline
    if outcome == 'mqtt_lost':
        # The connection drops between CONNACK and entry to start_print.
        sender._connected = False
    contention = outcome in ('timeout', 'busy', 'lock_unavailable')
    transport_errors = {'transfer': 'Connection reset', 'refused_connection': 'Connection refused', 'tls': 'SSLError'}
    if outcome in transport_errors:
        failing_ftps_peer(monkeypatch, events, outcome)
        monkeypatch.setattr(ftp_upload, 'upload_file', real_upload)
        sender.ip, sender.access_code, sender._configured_h3c = 'local', '', True
        sender.upload_file = LegacyPrinter.upload_file.__get__(sender)
    if outcome == 'upload_rejected' or contention:
        phase = outcome if contention else 'transfer (FTP 550)'
        failure = lambda *a, **kw: events.append('upload') or ftp_upload.UploadResult(False, phase)
        monkeypatch.setattr(ftp_upload, 'upload_file', failure)
        sender.upload_file = failure
    if outcome == 'write_failed':
        from modules.jobs import services
        original_transition = services.transition_job
        def fail_write(conn, job_id, status, *args, **kwargs):
            if status == 'failed':
                raise RuntimeError('failed-state write unavailable')
            return original_transition(conn, job_id, status, *args, **kwargs)
        monkeypatch.setattr(services, 'transition_job', fail_write)
    if outcome in ('write_failed', 'farm_mapping'):
        from modules.printers import dispatch_background
        if outcome == 'farm_mapping':
            # Poll after the accepted claim, before the worker publishes its terminal record.
            progress = dispatch_background.progress
            before_result = []
            def poll_before_result(phase, **kwargs):
                if phase == 'start_accepted':
                    with Session(review_db.get_bind()) as reader:
                        status = dispatch.read_dispatch_progress(reader, dispatch_background.attempt_token(), 53)
                        before_result.append(status)
                progress(phase, **kwargs)
            monkeypatch.setattr(dispatch_background, 'progress', poll_before_result)
        handle = dispatch_background.stage(59, 53)
        deadline = time.monotonic() + 10
        while dispatch_background.active(handle['attempt_id']) and time.monotonic() < deadline:
            time.sleep(0.01)
        saved = dispatch_background.load(review_db, dispatch_background.result_key(53))
        ok = outcome == 'farm_mapping'
        assert saved['attempt_id'] == handle['attempt_id']
        assert saved['phase'] == ('start_accepted' if ok else 'needs_reconciliation')
        message = saved['message']
    elif outcome in ('colour_changed', 'no_reply', 'reply_disconnect'):
        from modules.jobs.routes.jobs_lifecycle import dispatch_job_to_printer
        if outcome in ('no_reply', 'reply_disconnect'):
            # An unconfirmed start answers with the plain error; colour notes ride only on an accepted start.
            from fastapi import HTTPException
            with pytest.raises(HTTPException) as refused:
                dispatch_job_to_printer(53, {'id': 3, 'role': 'admin'}, review_db, wait=True)
            ok, message = False, refused.value.detail
            assert refused.value.status_code == 400
        else:
            response = dispatch_job_to_printer(53, {'id': 3, 'role': 'admin'}, review_db, wait=True)
            body = json.loads(response.body)
            ok = response.status_code == 200
            assert ok and body['color_warnings'][0]['loaded_color'] == '#FFFFFF'
            message = body['message']
    elif outcome == 'inventory_colour_changed':
        from modules.printers import start_next
        from modules.printers.models import Printer
        from tests.test_contracts.test_completion_summary import request
        review_db.execute(text("UPDATE jobs SET status='pending' WHERE id=53"))
        review_db.commit()
        suggestion = {'job_id': 53, 'fingerprint': 'f' * 64}
        monkeypatch.setattr(start_next, 'next_suggestion', lambda *a, **kw: suggestion)
        data = request(suggestion)
        user = {'id': 3, 'role': 'admin'}
        printer = review_db.get(Printer, 59)
        result = start_next.start(review_db, printer, user, data)
        assert start_next.start(review_db, printer, user, data) == result
        assert result['color_warnings'][0]['previous_color'] == '#0000FF'
        ok, message = result['success'], result['message']
    else:
        ok, message = dispatch.dispatch_job(59, 53)
    if contention:
        assert not ok and events == ['upload']
        assert review_db.execute(text('SELECT status FROM jobs WHERE id=53')).scalar_one() in ('pending', 'scheduled')
        assert not review_db.execute(text('SELECT 1 FROM printer_dispatch_claims WHERE job_id=53')).first()
    elif outcome == 'write_failed':
        assert saved['color_warnings'][0]['loaded_color'] == '#FFFFFF'
        assert 'colour differs' not in message
        assert not ok and 'FAIL (code 42)' in message and 'reconciliation' in message
        assert 'confirmed no-start: H3C start reply: FAIL (code 42)' in caplog.text
        assert review_db.execute(text('SELECT state FROM printer_dispatch_claims WHERE job_id=53')).scalar_one() == 'uncertain'
        assert not dispatch.dispatch_job(59, 53)[0] and events == ['upload', 'start']
    elif outcome in (*transport_errors, 'no_suback', 'mqtt_down', 'mqtt_lost'):
        assert not ok and events == ['upload']
        expected = (transport_errors[outcome] if outcome in transport_errors else
                    'subscription' if outcome == 'no_suback' else 'connect')
        status, notes = review_db.execute(text('SELECT status,fail_notes FROM jobs WHERE id=53')).one()
        assert status == 'failed' and expected in notes
        assert not dispatch.dispatch_job(59, 53)[0] and events == ['upload']
    elif outcome == 'sub_refused':
        assert not ok and 'subscri' in message and events == ['upload']
        row = review_db.execute(text('SELECT status,fail_notes FROM jobs WHERE id=53')).one()
        assert row.status == 'failed' and 'subscription was refused (code 128)' in row.fail_notes
    elif outcome == 'crossed_empty_tray':
        assert not ok and f'Position {selection[0] + 1} is empty.' in message and events == ['upload']
    elif outcome == 'changed_tool':
        assert not ok and 'Position 9' in message and events == ['upload']
    elif outcome in ('external_after_upload', 'live_external_only'):
        # The printer reads TPU at the externally fed position; the job needs PLA there.
        assert not ok and message == 'Filament 1 needs PLA. Position 9 holds TPU.'
        assert 'code=material_mismatch' in caplog.text and events == ['upload']
    elif outcome.startswith('external_matching'):
        # A mixed mapping: position 9 goes out as the id the printer reported for its own
        # reading (247) with slot 0; the four positions the AMS feeds keep the rack encoding.
        assert ok, message
        assert events == ['upload', 'start'] and len(sent) == 1 and sent[0]['use_ams'] is True
        assert json.dumps(sent[0]['ams_mapping']) == json.dumps([247] + ECHO['ams_mapping'][1:5])
        assert json.dumps(sent[0]['ams_mapping2']) == json.dumps(
            [{'ams_id': 247, 'slot_id': 0}] + ECHO['ams_mapping2'][1:5])
        # The same send arms the feed check with exactly those sources, before the command.
        from modules.printers import rack_feed_check
        record = json.loads(review_db.execute(text('SELECT CAST(value AS TEXT) FROM system_config WHERE key=:key'),
                                              {'key': rack_feed_check.state_key(59)}).scalar_one())
        assert record['subtask'] == sent[0]['subtask_name'] and record['job'] == 53
        assert record['expected'] == [dict(source=(247 << 8), position=9, external=True)] + [
            dict(source=(32 << 8) | n, position=n + 1, external=False) for n in MAPPING[1:]]
        assert (record['baseline'], record['changed']) == ({}, [])
    elif outcome in ('empty_tray', 'cached_external_only'):
        assert not ok and message == 'Position 9 is empty.'
        assert 'code=tray_material_unreported' in caplog.text and events == ['upload']
    elif outcome in ('no_reply', 'reply_disconnect'):
        assert not ok and len(sent) == 1
        if outcome == 'reply_disconnect':
            expected_alert = ('Print start outcome is unknown: the printer connection dropped while waiting for its reply. '
                              'Explicit reconciliation is required before retrying.')
            assert message == expected_alert
        else:
            assert message == ('Printer command outcome is unknown; explicit reconciliation is required before retrying'
                               '; Dispatch claim requires explicit reconciliation before retrying')
            expected_alert = 'Print start outcome is unknown. Explicit reconciliation is required before retrying.'
        staged.assert_called_once()
        assert staged.call_args.kwargs['metadata'] == {'reason': 'adapter_unknown'}
        assert staged.call_args.args[4] == expected_alert
        assert review_db.execute(text('SELECT status,fail_notes FROM jobs WHERE id=53')).one() == ('scheduled', None)
        assert review_db.execute(text('SELECT state FROM printer_dispatch_claims WHERE job_id=53')).scalar_one() == 'uncertain'
        assert not dispatch.dispatch_job(59, 53)[0]
        assert events == ['upload', 'start']
    elif outcome.endswith('rejected'):
        reply = 'FTP 550' if outcome == 'upload_rejected' else 'FAIL (code 42)'
        assert not ok and reply in message, message
        row = review_db.execute(text('SELECT status,fail_notes FROM jobs WHERE id=53')).one()
        assert row.status == 'failed' and reply in row.fail_notes
        assert len(sent) == int(outcome == 'start_rejected')
        assert not dispatch.dispatch_job(59, 53)[0] and events.count('upload') == 1
    else:
        if outcome == 'uncalibrated':
            assert ok and len(sent) == 1, 'an undecodable calibration list does not refuse'
        assert ok, message
        assert events == ['upload', 'start']
        assert len(sent) == 1 and sent[0]['use_ams'] is True and sent[0]['command'] == 'project_file'
        if outcome == 'inventory_colour_changed':
            detail = review_db.execute(text("SELECT details FROM audit_logs WHERE entity_id=53 AND action='job.dispatched'")).scalar_one()
            warning, = json.loads(detail)['color_warnings']
            assert warning['message'] not in message
            assert (warning['previous_color'], warning['loaded_color']) == ('#0000FF', '#FF6A13')
        if outcome == 'farm_mapping':
            detail = review_db.execute(text("SELECT details FROM audit_logs WHERE entity_id=53 AND action='job.dispatched'")).scalar_one()
            warnings = json.loads(detail)['color_warnings']
            status, = before_result
            assert status['phase'] == 'start_accepted'
            assert status['color_warnings'] == saved['color_warnings'] == warnings
            assert len(warnings) == 8 and all(w['message'] not in message for w in warnings)
            assert sent[0]['ams_mapping'] == [28, 29, 30, 31, 32, 33, 34, -1, 36]
            assert sent[0]['ams_mapping2'] == [dict(ams_id=32, slot_id=i) for i in range(7)] + [
                dict(ams_id=255, slot_id=255), dict(ams_id=32, slot_id=8)]
            return
        if outcome == 'colour_changed':
            detail = review_db.execute(text("SELECT details FROM audit_logs WHERE entity_id=53 AND action='job.dispatched'")).scalar_one()
            sentence = 'Filament 1 colour differs at position 9 (file #FF6A13, loaded #FFFFFF).'
            assert sentence not in message
            assert json.loads(detail)['color_warnings'] == [
                dict(filament=1, position=9, file_color='#FF6A13', loaded_color='#FFFFFF', message=sentence)]
        if outcome == 'crossed':
            assert sent[0]['ams_mapping'] == [28 + n for n in selection]
            assert sent[0]['ams_mapping2'] == [dict(ams_id=32, slot_id=n) for n in selection]
            assert set(sent[0]) == {'sequence_id', 'command', 'param', 'subtask_name', 'url', 'bed_type', 'timelapse',
                                    'bed_leveling', 'flow_cali', 'vibration_cali', 'layer_inspect', 'use_ams',
                                    'profile_id', 'project_id', 'subtask_id', 'task_id', 'ams_mapping', 'ams_mapping2'}
            return
        for key in ('ams_mapping', 'ams_mapping2'):
            assert json.dumps(sent[0][key]) == json.dumps(ECHO[key][:5])


def test_h3c_refuses_non_rack_slice(target):
    path, _ = target
    path.write_bytes((FIXTURES / 'x1c-pla-source-sanitized.3mf').read_bytes())
    job = dispatch._load_job(53)
    job['payload_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    options, reason = dispatch._validated_print_options(job, dispatch._get_printer_info(59), path, job['payload_sha256'])
    assert options is None and 'needs a supported H3C rack slice' in reason


@pytest.mark.parametrize('explicit_file', [True, False])
def test_job_detail_previews_file_rack_positions_and_current_colours(target, review_db, explicit_file):
    from modules.jobs.ams_mapping import detail_view
    from modules.jobs.models import Job
    path, _ = target
    from modules.models_library.threemf_parser import parse_3mf
    path.write_bytes((FIXTURES / 'h3c-cli-five.3mf').read_bytes())
    sources = [dict(slot=f.slot, type=f.type, color=f.color) for f in parse_3mf(str(path)).filaments]
    review_db.execute(text('UPDATE print_files SET filaments_json=:sources WHERE id=52'),
                      {'sources': json.dumps(sources)})
    review_db.execute(text('UPDATE jobs SET ams_mapping=NULL,payload_sha256=:sha WHERE id=53'),
                      {'sha': hashlib.sha256(path.read_bytes()).hexdigest()})
    if not explicit_file:
        review_db.execute(text('UPDATE jobs SET print_file_id=NULL WHERE id=53'))
    review_db.execute(text("UPDATE filament_slots SET color_hex='123456' WHERE printer_id=59 AND slot_number=5"))
    review_db.commit()
    job = review_db.get(Job, 53)
    actor = {'id': 1, 'role': 'admin', 'group_id': None}
    def preview():
        return detail_view(review_db, job, actor)['ams_preview']
    facts = preview()
    # Two indistinguishable grey trays are equally good for the remaining file colours.
    assert facts['rack_mapping'] == [] and 'Choose a mapping' in facts['file_note']
    assert facts['required'][0]['tool'] == 'standard' and facts['required'][0]['diameter'] == 0.4
    assert 5 in facts['required'][0]['different_colors'] and 8 not in facts['required'][0]['eligible']
    assert facts['suggested_mapping'] == []
    tray = next(row for row in facts['available'] if row['slot'] == 5)
    assert (tray['material'], tray['color_hex']) == ('PLA', '123456')
    assert facts['required'][0]['color'].lstrip('#') != tray['color_hex']
    review_db.execute(text("UPDATE filament_slots SET color_hex='AABBCC' WHERE printer_id=59 AND slot_number=5"))
    review_db.commit()
    assert next(row['color_hex'] for row in preview()['available'] if row['slot'] == 5) == 'AABBCC'


def test_legacy_job_binds_only_the_reviewed_rack_file(target, review_db, token_client):
    from modules.jobs.routes import jobs_crud
    path, _ = target
    review_db.execute(text("UPDATE jobs SET print_file_id=NULL,ams_mapping=NULL WHERE id=53"))
    review_db.commit()
    client, issue = token_client
    client.app.include_router(jobs_crud.router)
    headers = issue(['read', 'write'])
    def plan():
        response = client.get('/jobs/53', headers=headers)
        assert response.status_code == 200
        detail = response.json()
        assert detail['ams_mapping_editable']
        return dict(ams_mapping=detail['ams_preview']['rack_mapping'],
                    ams_file_revision=detail['ams_preview']['ams_file_revision'])
    choice = plan()
    path.write_bytes(path.read_bytes())
    stale = client.patch('/jobs/53', headers=headers, json=choice)
    assert (stale.status_code, stale.json()['detail']) == (409, 'The file has changed. Review the mapping again.')
    saved = client.patch('/jobs/53', headers=headers, json=plan())
    assert saved.status_code == 200, saved.text
    assert saved.json()['ams_mapping'] == MAPPING
    assert review_db.execute(text('SELECT print_file_id,plate_index,payload_sha256 FROM jobs WHERE id=53')).one() == (
        52, 0, hashlib.sha256(path.read_bytes()).hexdigest())


def test_job_mapping_checks_selected_plate(target, review_db, token_client):
    from modules.jobs.routes import jobs_crud
    client, issue = token_client
    client.app.include_router(jobs_crud.router)
    headers = issue(['read', 'write'])
    response = client.get('/jobs/53', headers=headers)
    assert response.status_code == 200
    mapping = response.json()['ams_preview']['rack_mapping']
    assert [row['target_slot'] for row in mapping] == [n + 1 for n in MAPPING]
    review_db.execute(text('UPDATE jobs SET plate_index=1 WHERE id=53'))
    review_db.commit()
    response = client.patch('/jobs/53', headers=headers, json=dict(ams_mapping=mapping))
    assert (response.status_code, response.json().get('detail')) == (400, 'This mapping needs a verified H3C rack slice.')


def test_unidentified_rack_stays_refused_with_saved_opt_in(target, review_db):
    seed_retired_opt_in(review_db)
    review_db.execute(text('UPDATE printers SET model=NULL,machine_type=NULL WHERE id=59'))
    review_db.commit()
    ok, reason = dispatch.dispatch_job(59, 53)
    assert not ok and reason.startswith('unsupported_rack_printer')


@pytest.mark.parametrize('reader_failure', [False, True])
def test_corrupt_rack_file_keeps_job_and_next_suggestion_readable(target, review_db, token_client, monkeypatch, reader_failure):
    from unittest.mock import Mock
    from core import ams_source_inspection
    from modules.jobs.routes import jobs_crud
    from modules.printers import routes_start_next
    path, _ = target
    path.write_bytes(b'truncated archive')
    if reader_failure:
        monkeypatch.setattr(ams_source_inspection, 'inspect_ams_sources', Mock(side_effect=zlib.error()))
    review_db.execute(text("UPDATE jobs SET status='pending',quantity=1,payload_sha256=:sha WHERE id=53"),
                      {'sha': hashlib.sha256(path.read_bytes()).hexdigest()})
    review_db.commit()
    client, issue = token_client
    client.app.include_router(jobs_crud.router)
    client.app.include_router(routes_start_next.router)
    headers = issue(['read'])
    detail = client.get('/jobs/53', headers=headers)
    suggestion = client.get('/printers/59/next-suggestion', headers=headers)
    assert detail.status_code == suggestion.status_code == 200
    assert detail.json()['ams_preview']['rack_mapping'] == []
    assert suggestion.json()['job_id'] == 53
    assert suggestion.json()['inputs']['rack_preview']['rack_mapping'] == []


@pytest.mark.parametrize('error', [BadZipFile, KeyError, OSError, ValueError, zlib.error, EOFError, ParseError, RuntimeError])
def test_rack_preview_retries_failed_inspection_and_isolates_cached_slots(target, review_db, monkeypatch, error, caplog):
    from unittest.mock import Mock
    from core import ams_source_inspection
    from modules.jobs.ams_mapping import job_preview
    from modules.jobs.models import Job
    path, _ = target
    facts = inspect_ams_sources(path.read_bytes())
    inspect = Mock(side_effect=[error(str(path)), facts])
    monkeypatch.setattr(ams_source_inspection, 'inspect_ams_sources', inspect)
    job = review_db.get(Job, 53)
    def slots():
        return job_preview(review_db, job, {'id': 1, 'role': 'admin', 'group_id': None}, 59)['rack_mapping']

    assert slots() == []
    mapping = slots()
    assert mapping[0]['target_slot'] == MAPPING[0] + 1
    mapping[0]['target_slot'] = 99
    mapping.clear()
    assert slots()[0]['target_slot'] == MAPPING[0] + 1
    assert inspect.call_count == 2
    warnings = [r for r in caplog.records if r.name == 'core.ams_mapping' and r.levelname == 'WARNING']
    assert len(warnings) == 1
    assert str(path) not in caplog.text


def test_readable_non_rack_file_is_inspected_only_once(target, review_db, monkeypatch):
    from unittest.mock import Mock
    from core import ams_source_inspection
    from modules.jobs.ams_mapping import job_preview
    from modules.jobs.models import Job
    path, _ = target
    path.write_bytes((FIXTURES / 'x1c-pla-source-sanitized.3mf').read_bytes())
    inspect = Mock(wraps=inspect_ams_sources)
    monkeypatch.setattr(ams_source_inspection, 'inspect_ams_sources', inspect)
    job = review_db.get(Job, 53)
    for _ in range(2):
        assert job_preview(review_db, job, {'id': 1, 'role': 'admin', 'group_id': None}, 59)['rack_mapping'] == []
    inspect.assert_called_once()


@pytest.mark.parametrize('protocol', ['legacy', 'v2'])
def test_control_commands_at_publish_boundary(target, review_db, protocol):
    from unittest.mock import Mock
    from modules.printers.adapters.bambu import BambuPrinter
    from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig
    from modules.printers.telemetry.bambu.commands import BambuCommandAdapter
    sender = (BambuPrinter('127.0.0.1', 'fixture', '', printer_id=59) if protocol == 'legacy'
              else BambuCommandAdapter(BambuAdapterConfig('59', 'fixture', '127.0.0.1', '')))
    sender._connected = True
    sender._client = Mock()
    sender._client.publish.return_value.rc = 0
    sender._client.publish.return_value.is_published.return_value = True
    actions = (sender.resume_print, sender.turn_light_on, lambda: sender.set_print_speed(2),
               lambda: sender.skip_objects([1]), sender.clear_print_errors)
    for command in (sender.pause_print, sender.stop_print, *actions):
        assert command()
    light = json.loads(sender._client.publish.call_args_list[3].args[1])['print']
    assert light['param'].strip() == 'M355 S1'
    published = [next(iter(json.loads(call.args[1]).values()))['command']
                 for call in sender._client.publish.call_args_list]
    assert published == ['pause', 'stop', 'resume', 'gcode_line', 'print_speed', 'skip_objects', 'clean_print_error']
    review_db.execute(text('UPDATE printers SET model=NULL,machine_type=NULL WHERE id=59'))
    review_db.commit()
    sender._client.reset_mock()
    assert not any(cmd() for cmd in actions)
    assert not sender._publish({'print': {'command': 'stop'}, 'system': {'command': 'ledctrl'}})
    assert not sender._publish({'print': {'command': 'pause', 'param': 'M355 S1'}})
    assert not sender._publish({'print': {'command': 'cancel_print'}})
    sender._client.publish.assert_not_called()
    assert sender.pause_print() and sender.stop_print()
    assert [json.loads(c.args[1]) for c in sender._client.publish.call_args_list] == [
        {'print': {'sequence_id': '0', 'command': cmd}} for cmd in ('pause', 'stop')]


@pytest.mark.parametrize('change', ['retained', 'sequence', 'file', 'topic', 'command', 'unknown_result', 'telemetry'])
def test_unrelated_reply_does_not_resolve_start(change):
    from unittest.mock import Mock
    from modules.printers.telemetry.bambu.project_reply import publish_project
    wire = Mock()
    def subscribe(topic):
        wire.on_subscribe(wire, None, 1, [0], None)
        return 0, 1
    wire.subscribe.side_effect = subscribe
    handler = wire.on_message
    install_reply_callbacks(wire)
    callback = wire.on_message
    payload = {'print': {'command': 'project_file', 'url': 'ftp:///attempt.3mf', 'sequence_id': '80'}}
    topic = 'device/test/report'
    calls = []
    def publish(message):
        calls.append(message)
        reply = {**message['print'], 'result': 'SUCCESS'}
        if change == 'sequence': reply['sequence_id'] = '81'
        if change == 'file': reply['url'] = 'ftp:///other.3mf'
        if change == 'command': reply['command'] = 'pause'
        if change == 'unknown_result': reply['result'] = 'pending'
        if change == 'telemetry': reply = {'gcode_state': 'IDLE'}
        wire.on_message(None, None, SimpleNamespace(
            retain=change == 'retained', topic='other' if change == 'topic' else topic,
            payload=json.dumps({'print': reply}).encode()))
        return True
    assert not publish_project(wire, topic, publish, payload, timeout=0)
    assert calls == [payload]
    handler.assert_called_once()
    assert wire.on_message is callback


def seed_retired_opt_in(db):
    from core.models import SystemConfig
    from modules.printers.models import Printer
    from modules.printers.support_levels import CONFIG_KEY
    db.add(SystemConfig(key=CONFIG_KEY, value={'59': {'enabled': True, 'api_type': 'h3c', 'name': db.get(Printer, 59).name}}))
    db.commit()


def test_switch_from_printer_api(target, review_db, token_client):
    from modules.printers import routes_crud, routes_experimental
    client, issue = token_client
    client.app.include_router(routes_experimental.router)
    client.app.include_router(routes_crud.router)
    make_superadmin(review_db)
    headers = issue(['admin', 'write:printers', 'read:printers'])
    seed_retired_opt_in(review_db)
    store = text("SELECT value FROM system_config WHERE key='experimental_printer_actions'")
    before = review_db.execute(store).scalar_one()
    path = '/printers/59'
    for enabled in (True, False):
        response = client.put(path + '/experimental-actions', headers=headers, json={'enabled': enabled})
        assert response.status_code == 409
        assert response.json()['detail']['code'] == 'not_experimental'
        detail = client.get(path, headers=headers)
        assert detail.status_code == 200, detail.text
        assert detail.json()['experimental_actions_enabled'] is False
    assert review_db.execute(store).scalar_one() == before


@pytest.mark.postgresql
def test_postgresql_h3c_support_and_failed_state(pg_engine):
    from modules.jobs.models import Job
    from modules.jobs.services import transition_job
    from modules.printers.models import Printer
    from modules.printers.support_levels import experimental_refusal_for_printer
    with Session(pg_engine) as db:
        db.add(Printer(id=59, name='Rack test', model='H3C', api_type='bambu'))
        db.commit()
        assert experimental_refusal_for_printer(db, 59) is None
        seed_retired_opt_in(db)
        assert experimental_refusal_for_printer(db, 59) is None
        db.add(Job(id=53, item_name='Test plate', printer_id=59))
        db.commit()
        reply = 'H3C start reply: FAIL (code 42)'
        assert transition_job(db, 53, 'failed', 'dispatch', where='printer_id=:pid', params={'pid': 59},
                              extra_fields={'fail_notes': reply, 'fail_reason': 'dispatch'})
        db.commit()
        assert db.execute(text('SELECT status,fail_notes FROM jobs WHERE id=53')).one() == ('failed', reply)


def test_failed_education_reservation_records_reply(actual_education_dispatch):
    from modules.organizations.services import EducationPolicyService
    db, uploaded = actual_education_dispatch
    provider = EducationPolicyService()
    reservation = provider.reserve_dispatch(db, job_id=uploaded['job_id'], printer_id=9,
        expected_revision=db.execute(text('SELECT lifecycle_revision FROM education_submissions WHERE id=:id'),
                                     {'id': uploaded['id']}).scalar_one(), extension='.3mf')
    assert reservation
    db.commit()
    reply = 'H3C start reply: FAIL (code 42)'
    assert dispatch._cancel_education_reservation(provider, reservation, failure_notes=reply)
    row = db.execute(text('SELECT s.status,j.status,j.fail_notes FROM education_submissions s JOIN jobs j '
                          'ON s.job_id=j.id WHERE s.id=:id'), {'id': uploaded['id']}).one()
    assert row == ('failed', 'failed', reply)
    assert not dispatch.dispatch_job(9, uploaded['job_id'])[0]


def test_upload_records_only_the_ftp_reply_code(monkeypatch):
    import ftplib
    from unittest.mock import Mock
    from modules.printers.telemetry.bambu import ftp_upload
    peer = Mock()
    peer.storbinary.side_effect = ftplib.error_perm('550 private server detail')
    monkeypatch.setattr(ftp_upload, '_ImplicitFTPS', lambda: peer)
    assert ftp_upload._upload_once('fixture', '', SLICE, 'attempt.3mf', 1) == (False, 'transfer (FTP 550)')


def test_tpu_tool_matches_its_captured_rack_position():
    from modules.printers.nozzle_capability import rack_tool_refusal
    report = json.loads((FIXTURES / 'h3c-ams3h-loaded-2026-11-21.json').read_bytes())['message']['print']
    tools = installed_nozzles(report, include_rack=True)
    source = {'source_index': 0, 'material': 'TPU', 'volume_type': 'TPU285', 'nozzle_diameter': 0.4}
    assert rack_tool_refusal([source], [7], tools) is None
    assert 'Position 9' in rack_tool_refusal([source], [8], tools)


def test_swapped_gcode_tools():
    with ZipFile(SLICE) as z:
        code = z.read('Metadata/plate_1.gcode')
    swapped = code.replace(b'\nT0\n', b'\nTEMP\n', 1).replace(b'\nT1\n', b'\nT0\n', 1).replace(b'\nTEMP\n', b'\nT1\n')
    with pytest.raises(ValueError, match='tool change'):
        inspect_ams_sources(changed_member('plate_1.gcode', code, swapped))


@pytest.mark.parametrize('fixture,expected', [
    (SLICE, [4, 3, 2, 0, 1]), (FIXTURES / 'h3c-cli-two.3mf', [1, 0]),
    (FIXTURES / 'h3c-cli-five.3mf', [4, 3, 2, 1, 0]), (FIXTURES / 'h3c-cli-single.3mf', [0]),
])
def test_cli_mapping_accepts_compatible_crossed_positions(target, review_db, fixture, expected):
    from modules.models_library.threemf_parser import parse_3mf
    path, _ = target
    data = fixture.read_bytes()
    path.write_bytes(data)
    filaments = parse_3mf(str(path)).filaments
    sha = hashlib.sha256(data).hexdigest()
    creds, job = dispatch._get_printer_info(59), dispatch._load_job(53)
    job.update(ams_mapping=None, payload_sha256=sha, filaments_json=json.dumps(
        [dict(slot=f.slot, type=f.type, color=f.color) for f in filaments]))
    # Load each colour into its planned tray for the derived mapping.
    for f, target_slot in zip(filaments, expected):
        review_db.execute(text('UPDATE filament_slots SET color_hex=:color WHERE printer_id=59 AND slot_number=:n'),
                          {'color': f.color, 'n': target_slot + 1})
    # Keep unused trays empty on the CLI fixtures.
    for n in set(range(9)) - set(expected):
        review_db.execute(text("UPDATE filament_slots SET filament_type='empty' WHERE printer_id=59 AND slot_number=:n"),
                          {'n': n + 1})
    review_db.commit()
    options, reason = dispatch._validated_print_options(job, creds, path, sha)
    assert reason is None and options['ams_mapping'] == expected
    from modules.printers.telemetry.bambu.ams_identity import print_mapping_fields
    crossed = expected.copy()
    if len(crossed) > 1:
        crossed[0], crossed[1] = crossed[1], crossed[0]
    else:
        crossed[0] = 1
        review_db.execute(text("UPDATE filament_slots SET filament_type='PLA' WHERE printer_id=59 AND slot_number=2"))
        review_db.commit()
    job['ams_mapping'] = crossed
    options, reason = dispatch._validated_print_options(job, creds, path, sha)
    assert reason is None and print_mapping_fields(options['ams_mapping'], h3c=True) == {
        'ams_mapping': [28 + n for n in crossed], 'ams_mapping2': [dict(ams_id=32, slot_id=n) for n in crossed]}
    job['ams_mapping'] = expected
    review_db.execute(text('UPDATE filament_slots SET filament_type=:m WHERE printer_id=59 AND slot_number=:s'),
                      {'m': 'ABS', 's': expected[0]+1})
    review_db.commit()
    options, reason = dispatch._validated_print_options(job, creds, path, sha)
    assert options is None and reason == f'Filament 1 needs PLA. Position {expected[0] + 1} holds ABS.'


@pytest.mark.parametrize('model', ['H3C', 'P1S'])
@pytest.mark.parametrize('protocol', ['legacy', 'v2'])
def test_lookup_failure_at_sender(model, protocol, monkeypatch, caplog):
    from unittest.mock import Mock
    from modules.printers import printer_models
    from modules.printers.adapters.bambu import BambuPrinter
    from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig
    from modules.printers.telemetry.bambu.commands import BambuCommandAdapter
    monkeypatch.setattr(printer_models, '_lookup_rack_refusal', Mock(side_effect=RuntimeError()))
    if protocol == 'legacy':
        sender = BambuPrinter('local', 'fixture', '', printer_id=59)
        sender._parse_status({'info': {'module': [{'name': 'ota', 'product_name': model}]}})
    else:
        sender = BambuCommandAdapter(BambuAdapterConfig('59', 'fixture', 'local', '', h3c=model == 'H3C'))
    sender._connected = True
    sender._client = Mock()
    sender._client.publish.return_value.rc = 0
    sender._client.publish.return_value.is_published.return_value = True
    assert sender.pause_print() and sender.stop_print()
    for command in (sender.resume_print, sender.turn_light_on, lambda: sender.set_print_speed(2),
                    lambda: sender.skip_objects([1])):
        assert command()
    assert sender._client.publish.call_count == 6
    assert not sender.start_print('unchecked.3mf')
    assert sender._client.publish.call_count == 6


def test_failed_lookup_returns_checked_dispatch_reason_for_direct_start(monkeypatch):
    from unittest.mock import Mock
    from modules.printers import printer_models
    monkeypatch.setattr(printer_models, '_lookup_rack_refusal', Mock(side_effect=RuntimeError()))
    def reason(command):
        return printer_models.stored_rack_refusal(None, host='local', serial='fixture', payload={'print': {'command': command}})
    assert reason('pause') is None
    assert reason('project_file') == 'Send this job through the checked dispatch path.'


@pytest.mark.parametrize('host,serial', [(None, None), ('local', None), (None, 'fixture')])
def test_direct_start_without_lookup_identity(host, serial):
    from modules.printers.printer_models import stored_rack_refusal
    assert stored_rack_refusal(None, host=host, serial=serial, payload={'print': {'command': 'project_file'}}) == (
        'Send this job through the checked dispatch path.')
    assert stored_rack_refusal(None, host=host, serial=serial, payload={'print': {'command': 'pause'}}) is None


def test_education_multicolour_refusal(target):
    path, _ = target
    creds, job = dispatch._get_printer_info(59), dispatch._load_job(53)
    job['education_submission_id'] = 42
    options, reason = dispatch._validated_print_options(job, creds, path, job['payload_sha256'])
    assert options is None and 'Education jobs on an H3C are limited to one filament' in reason


@pytest.mark.parametrize('reason,code,detail', [
    ('Unconfirmed: try again', None, None),
    ('Could not identify the rack printer.', None, None),
    ('Could not confirm the setting: try again.', None, None),
    ('printer_model_changed: Check the model.', 'printer_model_changed', 'Check the model.'),
])
def test_experimental_refusal_code_and_text(monkeypatch, reason, code, detail):
    from modules.printers import maintenance_gate, support_levels
    seen = {}
    monkeypatch.setattr(dispatch, '_notify_start_outcome', lambda *args, **kw: seen.update(kw))
    maintenance_gate.report_experimental({'id': 53}, reason)
    assert seen['gate_refusal'].code == (code or support_levels.EXPERIMENTAL_NOT_ENABLED)
    assert seen['gate_refusal'].detail == seen['message'] == (detail or reason)


def test_bambu_support_copy():
    from modules.printers import support_levels
    assert support_levels.support_source('bambu') == (
        'Bambu Lab LAN-mode MQTT and FTPS. Skipping objects was verified on a P2S. '
        'Other supported controls were verified on real hardware.')


def test_missing_education_context_preserves_reservation(actual_education_dispatch, monkeypatch):
    from modules.organizations import education_policy
    from modules.organizations.services import EducationPolicyService
    db, uploaded = actual_education_dispatch
    provider = EducationPolicyService()
    reservation = provider.reserve_dispatch(db, job_id=uploaded['job_id'], printer_id=9,
        expected_revision=db.execute(text('SELECT lifecycle_revision FROM education_submissions WHERE id=:id'),
                                     {'id': uploaded['id']}).scalar_one(), extension='.3mf')
    db.commit()
    # Exercise the missing-row return from the final context read.
    monkeypatch.setattr(education_policy._ExecutionAdapter, 'fetchone', lambda *args: None)
    assert provider.cancel_dispatch_reservation(db, claim_id=reservation['claim_id'],
        submission_id=uploaded['id'], job_id=uploaded['job_id'], printer_id=9,
        expected_revision=reservation['authority_revision'], failure_notes='H3C rejected the start') is False
    assert db.execute(text('SELECT state FROM education_monitor_claims WHERE claim_id=:id'),
                      {'id': reservation['claim_id']}).scalar_one() == 'reserved'


@pytest.mark.parametrize('identity', ['_configured_h3c', '_identified_h3c', None])
def test_monitor_lookup_failure(identity, monkeypatch):
    from threading import Lock
    from unittest.mock import Mock
    from modules.printers import monitor_commands, printer_models
    client = Mock()
    client.publish.return_value.rc = 0
    monitor = SimpleNamespace(_lock=Lock(), serial='fixture', _bambu=SimpleNamespace(_connected=True, _client=client))
    if identity:
        setattr(monitor, identity, True)
    monkeypatch.setattr(printer_models, '_lookup_rack_refusal', Mock(side_effect=RuntimeError()))
    result = monitor_commands.execute({59: monitor}, dict(printer_id=59, action='light', on=True,
                                      deadline=time.monotonic()+2))
    assert result == 'accepted'
    client.publish.assert_called_once()


@pytest.mark.parametrize('ack_mid,codes,rejected', [(1, [128], True), (2, [0], False), (1, [], False)])
def test_subscription_must_be_granted_before_publish(ack_mid, codes, rejected):
    from unittest.mock import Mock
    from modules.printers.telemetry.bambu.project_reply import ProjectNotSent, ProjectRejected, publish_project
    handler, subscription_handler = Mock(), Mock()
    wire = SimpleNamespace(on_message=handler, on_subscribe=subscription_handler)
    install_reply_callbacks(wire)
    callbacks = (wire.on_message, wire.on_subscribe)
    telemetry = SimpleNamespace(topic='report', retain=False, payload=b'{"print":{"gcode_state":"IDLE"}}')
    def subscribe(topic):
        wire.on_message(wire, None, telemetry)
        wire.on_subscribe(wire, None, ack_mid, codes)
        return (0, 1)
    wire.subscribe = subscribe
    publish = Mock()
    error = ProjectRejected if rejected else ProjectNotSent
    with pytest.raises(error, match='subscription'):
        publish_project(wire, 'report', publish, {'print': {'url': 'ftp:///one.3mf', 'sequence_id': '1'}}, timeout=0)
    handler.assert_called_once_with(wire, None, telemetry)
    subscription_handler.assert_called_once_with(wire, None, ack_mid, codes)
    assert (wire.on_message, wire.on_subscribe) == callbacks
    publish.assert_not_called()

@pytest.mark.parametrize('group', [b'', b' group_id="x"', b' group_id="-1"', b' group_id="9"'])
def test_invalid_group_is_a_plate_error(group):
    from core.h3c_plate import RackPlateError
    with pytest.raises(RackPlateError, match='Filament .* has no matching nozzle'):
        inspect_ams_sources(changed_member('slice_info.config', b' group_id="4"', group))


def test_shared_group_names_both_filaments():
    from core.h3c_plate import RackPlateError
    with pytest.raises(RackPlateError, match=r'Filaments 1 and 2 '):
        inspect_ams_sources(changed_member('slice_info.config', b'group_id="3"', b'group_id="4"'))


@pytest.mark.parametrize('model', ['H3C', 'P1S'])
def test_saved_mapping_on_single_slot_printer(target, model):
    from modules.printers.dispatch_options import _requires_ams_mapping
    path, _ = target
    creds, job = dispatch._get_printer_info(59), dispatch._load_job(53)
    creds.update(model=model, machine_type=None, slot_count=1, filament_slots=[])
    assert _requires_ams_mapping(creds) is (model == 'H3C')
    options, error = dispatch._validated_print_options(job, creds, path, job['payload_sha256'])
    assert error is None and options['ams_mapping'] == MAPPING
    job['ams_mapping'] = []
    options, error = dispatch._validated_print_options(job, creds, path, job['payload_sha256'])
    assert options is None and 'Stored AMS mapping is invalid' in error


@pytest.mark.parametrize('protocol', ['legacy', 'v2'])
@pytest.mark.parametrize('by_endpoint', [True, False])
@pytest.mark.parametrize('stored_model', ['P1S', None])
def test_live_h3c_controls_with_lagging_row(target, review_db, protocol, by_endpoint, stored_model):
    from unittest.mock import Mock
    from modules.printers.adapters.bambu import BambuPrinter
    from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig
    from modules.printers.telemetry.bambu.commands import BambuCommandAdapter
    row_id = None if by_endpoint else 59
    sender = (BambuPrinter('127.0.0.1', 'SYNTHETICPRINTER', '', printer_id=row_id) if protocol == 'legacy'
              else BambuCommandAdapter(BambuAdapterConfig('test', 'SYNTHETICPRINTER', '127.0.0.1', '',
                                                          printer_row_id=row_id, h3c=True)))
    if protocol == 'legacy':
        sender._parse_status({'info': {'module': [{'name': 'ota', 'product_name': 'H3C'}]}})
    sender._connected = True
    sender._client = Mock()
    sender._client.publish.return_value.rc = 0
    sender._client.publish.return_value.is_published.return_value = True
    review_db.execute(text("UPDATE printers SET model=:model,machine_type=NULL WHERE id=59"), {'model': stored_model})
    review_db.commit()
    assert sender.resume_print()
    assert sender.pause_print()
    assert sender.stop_print()
    assert [json.loads(c.args[1])['print']['command'] for c in sender._client.publish.call_args_list] == ['resume', 'pause', 'stop']


@pytest.mark.parametrize('api_type', [None, 'Bambu', ' bambu '])
def test_lagging_rack_row_needs_live_identity_for_resume(target, review_db, api_type):
    from modules.printers.printer_models import stored_rack_refusal
    review_db.execute(text('UPDATE printers SET api_type=:api_type,model=NULL,machine_type=NULL WHERE id=59'),
                      {'api_type': api_type})
    review_db.commit()
    for command in ('resume', 'print_speed'):
        payload = {'print': {'command': command}}
        assert stored_rack_refusal(59, payload=payload, known_h3c=False).startswith('unsupported_rack_printer:')
        assert stored_rack_refusal(59, payload=payload, known_h3c=True) is None


def test_live_h3c_controls_with_conflicting_stored_machine_type(target, review_db):
    from modules.printers.printer_models import stored_rack_refusal
    review_db.execute(text("UPDATE printers SET model=NULL,machine_type='Bambu Lab P1S' WHERE id=59"))
    review_db.commit()
    for command in ('pause', 'stop'):
        assert stored_rack_refusal(59, payload={'print': {'command': command}}, known_h3c=True) is None


@pytest.mark.parametrize('model', ['H3C', 'P1S'])
def test_support_text_from_printer_route(target, review_db, token_client, model):
    from modules.printers import routes_crud
    review_db.execute(text('UPDATE printers SET model=:model,machine_type=NULL WHERE id=59'), {'model': model})
    review_db.commit()
    client, issue = token_client
    client.app.include_router(routes_crud.router)
    response = client.get('/printers/59', headers=issue(['read:printers']))
    assert response.status_code == 200
    expected = ('Job sending, resume and stop were verified on a real Bambu Lab H3C. '
                'Multi-tool jobs were verified with up to five tools.' if model == 'H3C' else
                'Bambu Lab LAN-mode MQTT and FTPS. Skipping objects was verified on a P2S. '
                'Other supported controls were verified on real hardware.')
    assert response.json()['support_source'] == expected


def test_public_fixture_names():
    from xml.etree import ElementTree
    for path in FIXTURES.glob('h3c-*.3mf'):
        with ZipFile(path) as archive:
            plate = ElementTree.fromstring(archive.read('Metadata/slice_info.config'))
            bounds = json.loads(archive.read('Metadata/plate_1.json'))
            for obj in [*plate.findall('.//object'), *bounds['bbox_objects']]:
                name = obj.get('name')
                assert name == 'wipe_tower' or name.startswith(('plate-object-', 'slot '))
            model = ElementTree.fromstring(archive.read('Metadata/model_settings.config'))
            for field in model.findall('.//metadata[@key="source_file"]'):
                assert field.get('value') in ('h3c-test-plate.3mf', 'h3c.3mf')
    assert ECHO['file'] == 'h3c-test-plate.gcode.3mf'
    assert ECHO['subtask_name'] == 'h3c-test-plate'
    assert ECHO['url'] == 'brtc://emmc/' + ECHO['file']
    assert ECHO['md5'] == '0' * 32


@pytest.fixture
def reply_wire():
    wire = SimpleNamespace(on_message=None, on_subscribe=None)
    install_reply_callbacks(wire)
    def subscribe(topic):
        wire.on_subscribe(wire, None, 1, [0])
        return 0, 1
    wire.subscribe = subscribe
    return wire


def test_disconnect_wakes_pending_reply(reply_wire, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from modules.printers.telemetry.bambu import project_reply

    waiting = Event()
    class ReplyEvent(Event):
        def wait(self, timeout=None):
            waiting.set()
            return super().wait(timeout)

    monkeypatch.setattr(project_reply, 'Event', ReplyEvent)
    payload = {'print': {'url': 'plate.3mf', 'sequence_id': '1'}}
    with ThreadPoolExecutor(max_workers=1) as pool:
        started = time.monotonic()
        result = pool.submit(project_reply.publish_project, reply_wire, 'report', lambda _: True, payload, timeout=10)
        assert waiting.wait(2)
        reply_wire.on_disconnect(reply_wire, None, 1)
        with pytest.raises(project_reply.ProjectOutcomeUnknown) as exc:
            result.result(timeout=2)
        assert str(exc.value) == 'MQTT disconnected while waiting for the H3C start reply.'
        assert time.monotonic() - started < 3


@pytest.mark.parametrize('result', ['SUCCESS', 'FAIL'])
def test_reply_before_disconnect_wins(reply_wire, result):
    from modules.printers.telemetry.bambu.project_reply import ProjectRejected, publish_project
    payload = {'print': {'command': 'project_file', 'url': 'plate.3mf', 'sequence_id': '1'}}
    def send(message):
        reply = {'print': {**message['print'], 'result': result}}
        reply_wire.on_message(None, None, SimpleNamespace(topic='report', retain=False, payload=json.dumps(reply).encode()))
        reply_wire.on_disconnect(reply_wire, None, 1)
        return True

    if result == 'SUCCESS':
        assert publish_project(reply_wire, 'report', send, payload, timeout=0) is True
    else:
        with pytest.raises(ProjectRejected, match='H3C start reply: FAIL'):
            publish_project(reply_wire, 'report', send, payload, timeout=0)


def test_connected_reply_timeout_returns_false(reply_wire):
    from modules.printers.telemetry.bambu.project_reply import publish_project
    payload = {'print': {'url': 'plate.3mf', 'sequence_id': '1'}}
    assert publish_project(reply_wire, 'report', lambda _: True, payload, timeout=0.01) is False


def test_publish_failure_still_returns_false_on_disconnect(reply_wire):
    from modules.printers.telemetry.bambu.project_reply import publish_project
    def send(message):
        reply_wire.on_disconnect(reply_wire, None, 1)
        return False
    assert publish_project(reply_wire, 'report', send, {'print': {'url': 'plate.3mf'}}, timeout=0) is False


def test_reconnect_during_reply_wait_keeps_current_handlers():
    from unittest.mock import Mock
    from modules.printers.telemetry.bambu.project_reply import ProjectOutcomeUnknown, publish_project
    normal, reconnected = Mock(), Mock()
    wire = SimpleNamespace(on_message=normal, on_subscribe=None)
    install_reply_callbacks(wire)
    def subscribe(topic):
        wire.on_subscribe(wire, None, 1, [0])
        return 0, 1
    wire.subscribe = subscribe
    def send(_):
        wire.on_disconnect(wire, None, 1)
        wire.on_message = reconnected
        wire.on_subscribe = reconnected
        return True
    started = time.monotonic()
    with pytest.raises(ProjectOutcomeUnknown) as exc:
        publish_project(wire, 'report', send, {'print': {'url': 'plate.3mf', 'sequence_id': '1'}}, timeout=10)
    assert str(exc.value) == 'MQTT disconnected while waiting for the H3C start reply.'
    assert time.monotonic() - started < 3
    assert wire.on_message is wire.on_subscribe is reconnected
    wire.on_message(wire, None, SimpleNamespace(payload=b'{"print":{"gcode_state":"IDLE"}}'))
    reconnected.assert_called_once()

@pytest.mark.parametrize('protocol', ['legacy', 'v2'])
@pytest.mark.parametrize('fault', ['refused_connection', 'tls', 'transfer', 'no_suback', 'mqtt_down'])
def test_p1s_transport_outcomes_match_757c1214(review_db, tmp_path, monkeypatch, protocol, fault):
    from modules.printers.adapters import bambu
    from modules.printers.telemetry.bambu import ftp_upload, session
    from tests.test_contracts.test_multi_source_ams_dispatch import setup_multi, transport, owned_read
    engine, path, report = setup_multi(review_db, tmp_path, monkeypatch, model='P1S')
    events = []
    legacy_upload = bambu.BambuPrinter.upload_file
    real_upload = ftp_upload.upload_file
    transport(monkeypatch, path, protocol, events)
    owned_read(monkeypatch, engine, report, events)
    sender = bambu.BambuPrinter() if protocol == 'legacy' else session.BambuCommandAdapter(None)
    if fault in ('refused_connection', 'tls', 'transfer'):
        failing_ftps_peer(monkeypatch, events, fault)
        monkeypatch.setattr(ftp_upload, 'upload_file', real_upload)
        sender.ip, sender.access_code, sender._configured_h3c = 'local', '', False
        sender.upload_file = legacy_upload.__get__(sender)
    elif fault == 'no_suback':
        from unittest.mock import Mock
        sender._client = Mock()
        sender._client.subscribe.return_value = (0, 1)  # No on_subscribe callback.
    elif fault == 'mqtt_down':
        sender.connect = lambda: False
        def offline():
            raise ConnectionRefusedError()
        sender.start = offline
    # At 757c1214, P1S never waited for SUBACK before project_file.
    # Upload failures released the claim. MQTT failure kept an uncertain claim.
    ok, _ = dispatch.dispatch_job(59, 53)
    assert events.count('upload') == 1
    assert ok is (fault == 'no_suback')
    assert events.count('start') == int(ok)
    status = review_db.execute(text('SELECT status FROM jobs WHERE id=53')).scalar_one()
    claim = review_db.execute(text('SELECT state FROM printer_dispatch_claims WHERE job_id=53')).scalar_one_or_none()
    assert status == ('printing' if ok else 'scheduled')
    assert claim == ('accepted' if ok else 'uncertain' if fault == 'mqtt_down' else None)


@pytest.mark.parametrize('protocol', ['legacy', 'v2'])
def test_reconnected_client_cannot_acknowledge_previous_start(monkeypatch, protocol):
    from unittest.mock import Mock
    from modules.printers.adapters import bambu
    from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig
    from modules.printers.telemetry.bambu.commands import BambuCommandAdapter
    from modules.printers.telemetry.bambu.project_reply import ProjectOutcomeUnknown, publish_project
    monkeypatch.setattr('core.webhook_utils.device_connect_ip', lambda host, port: host)
    wire = Mock(on_message=None, on_subscribe=None)
    topic = 'device/test/report'
    if protocol == 'legacy':
        sender = bambu.BambuPrinter('127.0.0.1', 'test', '', h3c=True)
        monkeypatch.setattr(bambu.mqtt, 'Client', lambda **kw: wire)
        wire.loop_start.side_effect = lambda: wire.on_connect(wire, None, {}, 0)
        sender.request_full_status = Mock()
        assert sender.connect()
    else:
        sender = BambuCommandAdapter(BambuAdapterConfig('test', 'test', '127.0.0.1', '', h3c=True))
        monkeypatch.setattr(sender, '_client_factory', lambda: wire)
        wire.loop_start.side_effect = lambda: wire.on_connect(wire, None, {}, 0)
        sender.start()
    handlers = (wire.on_message, wire.on_subscribe)
    def subscribe(topic):
        wire.on_subscribe(wire, None, 1, [0])
        return 0, 1
    wire.subscribe.side_effect = subscribe
    def report(body):
        wire.on_message(wire, None, SimpleNamespace(topic=topic, retain=False, payload=json.dumps(body).encode()))
    def publish(payload):
        wire.on_disconnect(wire, None, 1)
        wire.on_connect(wire, None, {}, 0)
        report({'print': {**payload['print'], 'result': 'SUCCESS'}})
        return True
    payload = {'print': {'command': 'project_file', 'url': 'plate.3mf', 'sequence_id': '1'}}
    with pytest.raises(ProjectOutcomeUnknown):
        publish_project(wire, topic, publish, payload, timeout=0)
    assert (wire.on_message, wire.on_subscribe) == handlers
    report({'print': {'gcode_state': 'RUNNING'}})
    if protocol == 'legacy':
        assert sender._status.raw_data['print']['gcode_state'] == 'RUNNING'


def test_pre_upload_rack_refusal_identifies_the_gate(target, review_db, monkeypatch):
    seen = []
    monkeypatch.setattr(dispatch, '_notify_start_outcome', lambda job, reason, **kw: seen.append((reason, kw)))
    selection = MAPPING.copy()
    selection[0] = selection[1]
    review_db.execute(text('UPDATE jobs SET ams_mapping=:m WHERE id=53'), {'m': json.dumps(selection)})
    review_db.commit()
    message = 'Choose separate positions for the two filaments assigned to position 7.'
    assert dispatch.dispatch_job(59, 53) == (False, message)
    (reason, info), = seen
    assert (reason, info['gate_refusal'].code, info['message']) == (
        'gate_refused', 'duplicate_position', message)


def test_pre_upload_gate_without_refusal_keeps_its_fallback(target, monkeypatch):
    from modules.printers import dispatch_capability_gate

    class SilentGate:
        __slots__ = ()

        def prepare(self):
            return False

    gate = SilentGate()
    monkeypatch.setattr(dispatch_capability_gate, 'create_capability_gate', lambda **kw: gate)
    assert dispatch.dispatch_job(59, 53) == (False, dispatch._gate_refusal_message(gate))


def test_external_feed_position_is_a_candidate_through_the_send(target, review_db, monkeypatch):
    """An externally fed position (empty AMS tray, printer reading present) is a normal candidate
    for the chooser, automatic mapping, the saved-mapping check and the pre-upload check, judged
    by the printer's reading. The send names it by the id the printer reported for that reading."""
    from datetime import datetime, timezone
    from core.ams_mapping import mapping_materials, preview, validate_for_printer
    from core.print_payload import MappingMaterialMismatch
    from modules.printers import rack_filament
    from tests.test_contracts.test_multi_source_ams_dispatch import transport

    path, report = target
    position = MAPPING[0] + 1
    stamp = datetime.now(timezone.utc).isoformat()

    def feed(material):
        """Empty the AMS tray; ``material`` is the printer's own reading (None: no reading)."""
        sources = {'ams': {'type': ''}}
        if material:
            sources['vir_slot'] = {'type': material, 'color': COLORS[0] + 'FF', 'observed_at': stamp}
        review_db.execute(text("UPDATE filament_slots SET filament_type='empty',color_hex=NULL,tray_observation=:state "
                               "WHERE printer_id=59 AND slot_number=:position"),
                          {'position': position, 'state': json.dumps({'rack_filament_sources': sources})})
        review_db.commit()

    feed('PLA')
    job = dispatch._load_job(53)
    creds = dispatch._get_printer_info(59)
    actor = dict(id=1, role='admin', group_id=None)
    entries = [dict(source_slot=i+1, target_slot=t+1) for i, t in enumerate(MAPPING)]

    # Chooser: eligible, carrying the reading's material and colour, and marked externally fed.
    plan = preview(review_db, job['filaments_json'], 59, actor, stored_path=path)
    assert position in plan['required'][0]['eligible']
    shown = {tray['slot']: tray for tray in plan['available']}
    assert (shown[position]['material'], shown[position]['color_hex'], shown[position]['externally_fed']) == (
        'PLA', COLORS[0], True)
    assert [slot for slot, tray in shown.items() if tray['externally_fed']] == [position]
    assert plan['rack_mapping'][0] == {'source_slot': 1, 'target_slot': position}
    # Automatic mapping, saved mapping and the pre-upload check accept it.
    assert mapping_materials(review_db, 59, 'bambu')[position] == 'PLA'
    auto, error = dispatch._validated_print_options({**job, 'ams_mapping': None}, creds, path, job['payload_sha256'])
    assert error is None and auto['ams_mapping'] == MAPPING
    assert validate_for_printer(review_db, entries, job['filaments_json'], 59, actor, stored_path=path) == MAPPING
    options, error = dispatch._validated_print_options(job, creds, path, job['payload_sha256'])
    assert error is None and options['ams_mapping'] == MAPPING
    review_db.rollback()

    # A reading that names another material is refused at each of the same checks.
    feed('TPU')
    mismatch = f'Filament 1 needs PLA. Position {position} holds TPU.'
    plan = preview(review_db, job['filaments_json'], 59, actor, stored_path=path)
    assert all(position not in source['eligible'] for source in plan['required'])
    with pytest.raises(MappingMaterialMismatch) as refused:
        validate_for_printer(review_db, entries, job['filaments_json'], 59, actor, stored_path=path)
    assert refused.value.detail == mismatch
    options, error = dispatch._validated_print_options(job, creds, path, job['payload_sha256'])
    assert options is None and (error.code, str(error)) == ('material_mismatch', mismatch)
    review_db.rollback()

    # An empty tray with no printer reading stays empty.
    feed(None)
    assert rack_filament.external_readings(review_db, 59) == {}
    plan = preview(review_db, job['filaments_json'], 59, actor, stored_path=path)
    assert all(position not in source['eligible'] for source in plan['required'])
    assert not any(tray['externally_fed'] for tray in plan['available'])
    with pytest.raises(MappingMaterialMismatch) as refused:
        validate_for_printer(review_db, entries, job['filaments_json'], 59, actor, stored_path=path)
    assert refused.value.detail == f'Position {position} is empty.'
    options, error = dispatch._validated_print_options(job, creds, path, job['payload_sha256'])
    assert options is None and (error.code, str(error)) == ('tray_material_unreported', f'Position {position} is empty.')
    review_db.rollback()

    # Do-not-feed is unchanged: a flagged externally fed position is no candidate and no target.
    feed('PLA')
    review_db.execute(text("UPDATE filament_slots SET do_not_feed=:flag WHERE printer_id=59 AND slot_number=:position"),
                      {'flag': True, 'position': position})
    review_db.commit()
    plan = preview(review_db, job['filaments_json'], 59, actor, stored_path=path)
    assert all(position not in source['eligible'] for source in plan['required'])
    options, error = dispatch._validated_print_options(job, creds, path, job['payload_sha256'])
    assert options is None and error
    review_db.execute(text("UPDATE filament_slots SET do_not_feed=:flag WHERE printer_id=59 AND slot_number=:position"),
                      {'flag': False, 'position': position})
    review_db.commit()

    # The send: the printer's fresh report agrees, every check passes, the command goes out.
    reading = next(s for s in report['vir_slot'] if s['id'] == str(256 - position))
    reading.update(tray_type='PLA', tray_color=COLORS[0] + 'FF')
    report['ams']['tray_exist_bits'] = hex((511 ^ (1 << (position - 1))) << 28)
    events, refusals = [], []
    sent = transport(monkeypatch, path, 'v2', events)
    from modules.printers.telemetry.bambu import project_reply, session
    # The reply parser is exercised by test_one_checked_dispatch; here the printer accepts.
    sender = session.BambuCommandAdapter(None)
    sender._client, sender._config = object(), SimpleNamespace(topic_report='device/local/report')
    monkeypatch.setattr(project_reply, 'publish_project', lambda client, topic, publish, payload: publish(payload))
    monkeypatch.setattr(dispatch, '_notify_start_outcome', lambda job, reason, **kw: refusals.append(kw.get('gate_refusal')))
    assert not hasattr(rack_filament, 'EXTERNAL_FEED_SEND_AVAILABLE') and not hasattr(rack_filament, 'external_feed_send_refusal')
    ok, message = dispatch.dispatch_job(59, 53)
    assert ok, message
    assert events == ['upload', 'start'] and refusals == []
    assert sent[0]['ams_mapping'][0] == int(reading['id']) == 256 - position
    assert sent[0]['ams_mapping2'][0] == {'ams_id': 256 - position, 'slot_id': 0}


def test_external_reading_replaces_the_rows_colour_name(target, review_db):
    """The row's colour name belongs to the spool that left the AMS tray: it must not stay
    beside the colour the printer reads for the externally fed position."""
    from datetime import datetime, timezone
    from modules.printers import h3c_mapping, rack_filament

    state = {'rack_filament_sources': {'ams': {'type': ''}, 'vir_slot': {
        'type': 'TPU', 'color': '000000FF', 'observed_at': datetime.now(timezone.utc).isoformat()}}}
    review_db.execute(text("UPDATE filament_slots SET filament_type='empty',color='Jade White',color_hex='ffffff',"
                           "tray_observation=:state WHERE printer_id=59 AND slot_number=8"), {'state': json.dumps(state)})
    review_db.execute(text("UPDATE filament_slots SET color='Jade White' WHERE printer_id=59 AND slot_number=2"))
    review_db.commit()
    shown = {tray['slot']: tray for tray in h3c_mapping.onboard_inventory(review_db, 59)}
    assert (shown[8]['material'], shown[8]['color_hex'], shown[8]['color'], shown[8]['externally_fed']) == (
        'TPU', '000000', None, True)
    # A tray the AMS feeds keeps its own colour name; a row without the key gains none.
    assert (shown[2]['color'], shown[2]['externally_fed']) == ('Jade White', False)
    bare, = rack_filament.with_external_readings(review_db, 59, [{'slot': 8, 'material': 'empty', 'color_hex': 'ffffff'}])
    assert bare == {'slot': 8, 'material': 'TPU', 'color_hex': '000000', 'externally_fed': True}


@pytest.mark.parametrize('case', ['no_id', 'null_id', 'blank_id', 'none_text_id', 'no_rack_id'])
def test_reading_without_a_real_id_never_marks_a_position_externally_fed(target, monkeypatch, case):
    from modules.printers.telemetry.bambu import ams_evidence
    _, report = target
    report['ams']['tray_exist_bits'] = hex(255 << 28)  # position 9 reports empty
    reading = next(s for s in report['vir_slot'] if s['id'] == '247')
    reading.update(tray_type='PLA', tray_color='FF6A13FF')
    if case == 'no_id':
        del reading['id']
    elif case == 'null_id':
        reading['id'] = None
    elif case == 'blank_id':
        reading['id'] = ' '
    elif case == 'none_text_id':
        reading['id'] = 'None'
    if case in ('none_text_id', 'no_rack_id'):
        # A position with no raw slot id must not meet a reading through str(None).
        monkeypatch.setattr(ams_evidence, 'rack_slot_id', lambda position: None)
    facts = ams_evidence.parse_raw_ams_facts(report, h3c=True)
    assert len(facts) == 9 and facts[8].material_state == 'explicit_empty'
    assert all((f.externally_fed, f.external_material, f.external_color_hex) == (False, None, None) for f in facts)


CAPTURE = json.loads((FIXTURES / 'h3c-external-feed-capture-2026-12-08.json').read_bytes())


def test_external_feed_command_matches_the_captured_studio_send():
    """Bambu Studio's own send to position 8 (externally fed TPU), captured on the farm H3C."""
    from modules.printers.telemetry.bambu.ams_identity import print_mapping_fields
    echo = CAPTURE['project_file_echo']['print']
    assert (echo['ams_mapping'], echo['ams_mapping2'], echo['use_ams']) == ([248], [{'ams_id': 248, 'slot_id': 0}], True)
    fields = print_mapping_fields([7], h3c=True, external_feed_ids={8: 248})
    assert json.dumps(fields) == json.dumps({key: echo[key] for key in ('ams_mapping', 'ams_mapping2')})


def test_external_feed_in_a_mixed_mapping_and_the_rack_encoding_unchanged():
    from modules.printers.telemetry.bambu.ams_identity import print_mapping_fields
    mapping = [7, 2, -1, 0, 8]
    rack = {'ams_mapping': [35, 30, -1, 28, 36], 'ams_mapping2': [
        {'ams_id': 32, 'slot_id': 7}, {'ams_id': 32, 'slot_id': 2}, {'ams_id': 255, 'slot_id': 255},
        {'ams_id': 32, 'slot_id': 0}, {'ams_id': 32, 'slot_id': 8}]}
    # Positions the AMS feeds: byte for byte what was sent before, with no ids or an empty set of them.
    for ids in (None, {}):
        assert json.dumps(print_mapping_fields(mapping, h3c=True, external_feed_ids=ids)) == json.dumps(rack)
    assert json.dumps(print_mapping_fields(mapping, h3c=True)) == json.dumps(rack)
    mixed = print_mapping_fields(mapping, h3c=True, external_feed_ids={8: 248, 9: 247})
    assert json.dumps(mixed) == json.dumps({'ams_mapping': [248, 30, -1, 28, 247], 'ams_mapping2': [
        {'ams_id': 248, 'slot_id': 0}, {'ams_id': 32, 'slot_id': 2}, {'ams_id': 255, 'slot_id': 255},
        {'ams_id': 32, 'slot_id': 0}, {'ams_id': 247, 'slot_id': 0}]})
    # A printer without a rack keeps its own encoding and takes no external feed id.
    assert print_mapping_fields([0, 1]) == {'ams_mapping': [0, 1]}
    with pytest.raises(ValueError, match='rack printer only'):
        print_mapping_fields([0, 1], external_feed_ids={1: 254})


def test_second_filament_on_an_external_position_never_falls_back_to_the_ams_encoding():
    from modules.printers.telemetry.bambu.ams_identity import external_feed_id, print_mapping_fields
    for mapping in ([7, 7], [7, 2, 7], [7, -1, 7]):
        with pytest.raises(ValueError, match='Two filaments are assigned to the external feed at position 8'):
            print_mapping_fields(mapping, h3c=True, external_feed_ids={8: 248})
    # The caller's ids are not consumed, and an AMS-fed position is encoded as before.
    ids = {8: 248}
    assert print_mapping_fields([7, 2], h3c=True, external_feed_ids=ids)['ams_mapping'] == [248, 30] and ids == {8: 248}
    assert print_mapping_fields([2, 2], h3c=True) == {
        'ams_mapping': [30, 30], 'ams_mapping2': [{'ams_id': 32, 'slot_id': 2}] * 2}
    # Only ASCII digits are an id.
    assert external_feed_id('248') == 248 and external_feed_id(' 248 ') == 248
    for odd in ('\u0662\u0664\u0668', '\uff12\uff14\uff18', '\u00b2\u2074\u2078', '2 48', '+248', '248.0', ''):
        assert external_feed_id(odd) is None


@pytest.mark.parametrize('ids', [{8: None}, {8: 239}, {8: 256}, {8: '248'}, {8: True}, {8: 248.0}, {5: 251}])
def test_command_is_never_built_from_an_unusable_external_feed_id(ids):
    from modules.printers.telemetry.bambu.ams_identity import print_mapping_fields
    with pytest.raises(ValueError, match='external feed'):
        print_mapping_fields([7, 2], h3c=True, external_feed_ids=ids)


@pytest.mark.parametrize('reported,carried', [('247', 247), (247, 247), (' 247 ', 247)])
def test_fresh_tray_fact_carries_the_reading_id(target, reported, carried):
    from modules.printers.telemetry.bambu.ams_evidence import parse_raw_ams_facts
    _, report = target
    report['ams']['tray_exist_bits'] = hex(255 << 28)
    next(s for s in report['vir_slot'] if s['id'] == '247').update(tray_type='PLA', id=reported)
    facts = parse_raw_ams_facts(report, h3c=True)
    assert (facts[8].externally_fed, facts[8].external_id) == (True, carried)
    assert all(f.external_id is None for f in facts[:8])


@pytest.mark.parametrize('protocol', ['legacy', 'v2'])
@pytest.mark.parametrize('reading_id', [None, 239, '247'])
def test_send_is_refused_when_the_accepted_snapshot_has_no_id_for_the_external_feed(
        target, review_db, monkeypatch, caplog, protocol, reading_id):
    """The id comes from the printer's reading in the snapshot the gate accepted, never from a
    formula: an externally fed position whose reading carries no integer id in 240 to 255 is not sent.
    The packet parser cannot produce such a fact (see the test below): this is the guard for a
    snapshot fact built any other way, reached here by replacing the parser's result."""
    from dataclasses import replace
    from modules.printers.telemetry.bambu import ams_acquisition_collector as collector
    from tests.test_contracts.test_multi_source_ams_dispatch import transport
    path, report = target
    next(s for s in report['vir_slot'] if s['id'] == '247').update(tray_type='PLA', tray_color=COLORS[0] + 'FF')
    report['ams']['tray_exist_bits'] = hex(255 << 28)
    parse = collector.parse_raw_ams_facts

    def without_id(packet, **kwargs):
        return tuple(replace(fact, external_id=reading_id) if fact.externally_fed else fact
                     for fact in parse(packet, **kwargs))
    monkeypatch.setattr(collector, 'parse_raw_ams_facts', without_id)
    events = []
    sent = transport(monkeypatch, path, protocol, events)
    ok, message = dispatch.dispatch_job(59, 53)
    assert not ok and message == 'The printer did not report an id for the external feed at position 9'
    assert 'code=external_feed' in caplog.text and events == ['upload'] and sent == []
    from modules.printers import rack_feed_check
    assert review_db.execute(text('SELECT 1 FROM system_config WHERE key=:key'),
                             {'key': rack_feed_check.state_key(59)}).first() is None


@pytest.mark.parametrize('reading_id', [None, '', 'x', True, 24.7, '0247', '\u0662\u0664\u0667', '246', 9])
def test_reading_without_its_position_id_belongs_to_no_position(target, review_db, monkeypatch, reading_id):
    """A reading is tied to a position only by its id (256 - position). Without that id it cannot
    be placed, so no position is externally fed: the send is refused as an empty position, and the
    missing-id refusal cannot arise from a printer packet."""
    from modules.printers.telemetry.bambu.ams_evidence import parse_raw_ams_facts
    from tests.test_contracts.test_multi_source_ams_dispatch import transport
    path, report = target
    reading = next(s for s in report['vir_slot'] if s['id'] == '247')
    reading.update(tray_type='PLA', tray_color=COLORS[0] + 'FF')
    if reading_id is None:
        del reading['id']
    else:
        reading['id'] = reading_id
    report['ams']['tray_exist_bits'] = hex(255 << 28)
    facts = parse_raw_ams_facts(report, h3c=True)
    assert all((f.externally_fed, f.external_id, f.external_material) == (False, None, None) for f in facts)
    events = []
    sent = transport(monkeypatch, path, 'v2', events)
    ok, message = dispatch.dispatch_job(59, 53)
    assert not ok and 'did not report an id' not in message and sent == []


def test_every_reading_the_parser_places_carries_its_position_id(target):
    from modules.printers.telemetry.bambu.ams_evidence import parse_raw_ams_facts
    _, report = target
    report['ams']['tray_exist_bits'] = hex(0)
    report['vir_slot'] = [dict(id=form(256 - position), tray_type='PLA')
                          for position, form in zip(range(1, 10), [str, int, lambda n: f' {n} '] * 3)]
    facts = parse_raw_ams_facts(report, h3c=True)
    assert [(f.slot_number, f.externally_fed, f.external_id) for f in facts] == [
        (position, True, 256 - position) for position in range(1, 10)]


def test_fresh_tray_fact_carries_the_printers_reading_for_an_externally_fed_position(target):
    from modules.printers.telemetry.bambu.ams_evidence import parse_raw_ams_facts
    _, report = target
    next(s for s in report['vir_slot'] if s['id'] == '247').update(tray_type='PLA', tray_color='FF6A13FF')
    report['ams']['tray_exist_bits'] = hex(255 << 28)
    facts = {fact.slot_number: fact for fact in parse_raw_ams_facts(report, h3c=True)}
    ninth = facts[9]
    assert (ninth.material_state, ninth.material, ninth.externally_fed) == ('explicit_empty', None, True)
    assert (ninth.external_material, ninth.external_color_hex) == ('PLA', 'ff6a13')
    # A tray the AMS reports loaded never takes the printer's reading.
    assert all((f.externally_fed, f.external_material, f.external_color_hex) == (False, None, None)
               for n, f in facts.items() if n != 9)


def test_filament_from_an_externally_fed_position_is_recorded_without_a_spool():
    """An AMS report of an empty tray clears the spool link, so the mapped position has no spool:
    its use is reported unattributed, and nothing is charged to another spool."""
    from core.filament_sources import attribute_source_grams
    slots = {8: (None, False), 3: (41, False)}
    assert attribute_source_grams({1: 12.5}, mapping=[7], mapped=True, slots=slots) == (
        {}, {}, [dict(slot_number=8, grams=12.5, reason='no_bound_spool')])
    by_spool, _, unattributed = attribute_source_grams({1: 12.5, 2: 4.0}, mapping=[7, 2], mapped=True, slots=slots)
    assert by_spool == {41: 4.0} and unattributed == [dict(slot_number=8, grams=12.5, reason='no_bound_spool')]


def test_two_filaments_on_one_externally_fed_position_are_refused_before_the_command(target, review_db, monkeypatch):
    """A rack mapping never sends two filaments to one position, externally fed or not, so the
    command translation never sees the same external position twice."""
    from datetime import datetime, timezone
    from core.ams_mapping import validate_for_printer
    from modules.printers.dispatch_ams_gate import preflight_ams_source
    from tests.test_contracts.test_multi_source_ams_dispatch import transport
    path, report = target
    position = MAPPING[0] + 1
    state = {'rack_filament_sources': {'ams': {'type': ''}, 'vir_slot': {
        'type': 'PLA', 'color': COLORS[0] + 'FF', 'observed_at': datetime.now(timezone.utc).isoformat()}}}
    review_db.execute(text("UPDATE filament_slots SET filament_type='empty',color_hex=NULL,tray_observation=:state "
                           "WHERE printer_id=59 AND slot_number=:position"), {'position': position, 'state': json.dumps(state)})
    selection = MAPPING.copy()
    selection[1] = selection[0]
    review_db.execute(text('UPDATE jobs SET ams_mapping=:m WHERE id=53'), {'m': json.dumps(selection)})
    review_db.commit()
    next(s for s in report['vir_slot'] if s['id'] == str(256 - position)).update(tray_type='PLA', tray_color=COLORS[0] + 'FF')
    report['ams']['tray_exist_bits'] = hex((511 ^ (1 << (position - 1))) << 28)
    message = f'Choose separate positions for the two filaments assigned to position {position}.'
    job = dispatch._load_job(53)
    creds = dispatch._get_printer_info(59)
    # Saved mapping, options validation and the source check each refuse it.
    entries = [dict(source_slot=i + 1, target_slot=t + 1) for i, t in enumerate(selection)]
    with pytest.raises(Exception) as refused:
        validate_for_printer(review_db, entries, job['filaments_json'], 59, dict(id=1, role='admin', group_id=None),
                             stored_path=path)
    assert message in str(getattr(refused.value, 'detail', refused.value))
    review_db.rollback()
    options, error = dispatch._validated_print_options(job, creds, path, job['payload_sha256'])
    assert options is None and (error.code, str(error)) == ('duplicate_position', message)
    with pytest.raises(ValueError, match='Choose separate positions'):
        preflight_ams_source({**job, 'ams_mapping': selection}, mapping=selection, staged_path=path,
                             payload_sha256=job['payload_sha256'], h3c=True)
    # The whole dispatch: nothing is uploaded and no command is built.
    events = []
    sent = transport(monkeypatch, path, 'v2', events)
    assert dispatch.dispatch_job(59, 53) == (False, message)
    assert events == [] and sent == []
