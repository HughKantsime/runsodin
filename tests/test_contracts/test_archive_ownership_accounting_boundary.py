"""Unresolved content authority must not authorize inventory mutation/delivery."""
import json
from contextlib import contextmanager
import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_archive_persistence_accounting_behavior import archive_case
from tests.test_contracts.test_education_review_workflow import review_db


def test_operation_owned_unresolved_archive_cannot_deduct_or_queue_provider_usage(archive_case):
 archive,engine=archive_case
 with engine.begin() as conn:
  conn.execute(text("UPDATE education_upload_operations SET final_path='/opaque/archive-synthetic.3mf' WHERE operation_id='upload-1'"))
  conn.execute(text("UPDATE print_jobs SET status='running',spool_snapshot=NULL WHERE id=7099"))
  from modules.archives.attempt_accounting import capture_attempt_spools
  assert capture_attempt_spools(conn,7099,9,source='synthetic-unresolved-owner')
  conn.execute(text("UPDATE print_jobs SET status='completed' WHERE id=7099"))
 assert archive.create_print_archive(7099,9,True) is not None
 with engine.connect() as conn:
  assert tuple(conn.execute(text('SELECT ownership_state,accounting_state,accounting_reason FROM print_archives WHERE print_job_id=7099')).one())==('unresolved','unresolved','archive_ownership_unresolved')
  assert conn.execute(text('SELECT remaining_weight_g FROM spools WHERE id IN(7099,7100) ORDER BY id')).scalars().all()==[1000,1000]
  assert conn.execute(text('SELECT COUNT(*) FROM spool_usage WHERE print_job_id=7099')).scalar_one()==0
  assert conn.execute(text('SELECT COUNT(*) FROM filament_delivery_outbox WHERE print_job_id=7099')).scalar_one()==0


@pytest.fixture
def printer_print(native_engine, monkeypatch):
    from core import db_compat
    from core.db_utils import _ConnectionAdapter
    from modules.archives import archive
    postgres = native_engine.dialect.name == 'postgresql'

    @contextmanager
    def database():
        raw = native_engine.raw_connection()
        try:
            if postgres:
                raw.execute("SET LOCAL TIME ZONE 'America/New_York'")
            yield _ConnectionAdapter(raw, postgres)
        finally:
            raw.close()

    monkeypatch.setattr(archive, 'get_db', database)
    monkeypatch.setattr('modules.notifications.services.check_low_spool', lambda *args: None)
    monkeypatch.setattr(db_compat, 'IS_SQLITE', not postgres)
    monkeypatch.setattr(db_compat, 'IS_POSTGRES', postgres)
    from core.schema import bootstrap_database
    bootstrap_database(native_engine)
    with native_engine.begin() as db:
        db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(1,'Group',FALSE)"))
        db.execute(text("INSERT INTO users(id,username,email,password_hash,role,is_active) VALUES(3,'admin','admin@example.test','fixture','admin',TRUE)"))
        db.execute(text("INSERT INTO printers(id,name,model,api_type) VALUES(9,'Printer','Test','moonraker')"))
        db.execute(text("INSERT INTO filament_library(id,brand,name) VALUES(7001,'Fixture','PLA')"))
        db.execute(text("INSERT INTO spools(id,filament_id,status,remaining_weight_g) VALUES(7001,7001,'active',100),(7002,7001,'active',100)"))
        db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,assigned_spool_id) VALUES(9,1,'PLA',7001)"))
    yield archive, native_engine


def start_and_end(engine, family, scenario):
    from core import filament_ledger as ledger
    from core.observed_jobs import link_ended_print
    from core.print_attempts import sqlalchemy_runner, bind_print_attempt
    from modules.archives.attempt_accounting import capture_attempt_spools, record_attempt_tray, mark_attempt_tray_evidence_incomplete
    with engine.begin() as db:
        db.execute(text('UPDATE printers SET api_type=:family,slot_count=:slots WHERE id=9'),
                   dict(family=family, slots=4 if family == 'bambu' or scenario == 'many_slots' else 1))
        if scenario == 'organization':
            db.execute(text('UPDATE groups SET is_org=TRUE WHERE id=1'))
        if scenario == 'printer_org':
            db.execute(text('UPDATE printers SET org_id=1 WHERE id=9'))
        if scenario == 'kobra':
            db.execute(text("UPDATE printers SET model='Kobra S1' WHERE id=9"))
        if scenario.startswith('pending'):
            db.execute(text('UPDATE filament_slots SET tray_observation=:state WHERE printer_id=9 AND slot_number=1'),
                       dict(state=json.dumps(dict(id='a'*32, pending=True, observed={'type':'PLA'}))))
        name = 'odin-' + 'a'*32 + '.gcode' if scenario == 'reserved' else 'part.gcode'
        db.execute(text("INSERT INTO print_jobs(id,printer_id,filename,job_name,status,started_at) "
                        "VALUES(7001,9,:name,'Part','running','2026-01-01 11:00:00')"), dict(name=name))
        assert capture_attempt_spools(db, 7001, 9, source='contract-hand-start')
        if family == 'bambu':
            assert record_attempt_tray(db, 7001, 9, 2 if scenario == 'tray_three' else 0)
            if scenario == 'two_trays':
                assert record_attempt_tray(db, 7001, 9, 1)
            if scenario == 'incomplete':
                mark_attempt_tray_evidence_incomplete(db, 7001, 9)
        run = sqlalchemy_runner(db)
        if scenario in ('matched', 'monitor'):
            db.execute(text("INSERT INTO jobs(id,item_name,status,printer_id) VALUES(7001,'Part','printing',9)"))
            db.execute(text('UPDATE print_jobs SET scheduled_job_id=7001 WHERE id=7001'))
            bind_print_attempt(run, 7001, 7001)
            if scenario == 'monitor':
                assert ledger.record_job_filament(run, 7001, source='moonraker', print_job_id=7001,
                                                  grams_by_spool={7001:12}).deducted
        if scenario in ('manual', 'pending_manual', 'pending_manual_new_spool', 'manual_other', 'manual_before'):
            assert ledger.record_manual_usage(run, 7002 if scenario in ('manual_other', 'pending_manual_new_spool') else 7001, 7)
            if scenario == 'manual_before':
                db.execute(text("UPDATE spool_usage SET used_at='2026-01-01 10:59:59' WHERE spool_id=7001"))
        db.execute(text("UPDATE print_jobs SET status='completed',ended_at='2026-01-01 12:00:00',filament_used_g=:grams WHERE id=7001"),
                   dict(grams=None if scenario == 'no_grams' else 0 if scenario == 'zero' else 12))
        job = link_ended_print(db, 7001)
        if scenario == 'changed_mapping':
            db.execute(text("UPDATE jobs SET ams_mapping='[0]' WHERE id=:job"), dict(job=job))
        if scenario == 'reverse_file':
            db.execute(text("INSERT INTO print_files(job_id,filename,stored_path) VALUES(:job,'part.gcode','/fixture/part.gcode')"), dict(job=job))
        if scenario == 'reserved_job':
            db.execute(text('UPDATE jobs SET item_name=:name WHERE id=:job'), dict(name='odin-' + 'b'*32 + '.gcode', job=job))
        return job


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_hand_started_archive_keeps_database_creation_time(printer_print, monkeypatch):
    archive, engine = printer_print
    start_and_end(engine, 'bambu', 'pending')
    archive_db = archive.get_db
    database_time = None

    @contextmanager
    def capture_database_time():
        nonlocal database_time
        with archive_db() as conn:
            cur = conn.cursor()
            cur.execute('SELECT CURRENT_TIMESTAMP')
            database_time = cur.fetchone()[0]
            yield conn

    monkeypatch.setattr(archive, 'get_db', capture_database_time)
    identifier = archive.create_print_archive(7001, 9, True)
    with engine.connect() as db:
        created, now = db.execute(text('SELECT created_at,CURRENT_TIMESTAMP FROM print_archives WHERE id=:id'), dict(id=identifier)).one()
        if engine.dialect.name == 'postgresql':
            assert created == database_time  # The database default is the transaction timestamp.
        else:
            assert database_time <= created <= now and len(created) == len(database_time)


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_single_observed_third_tray_charges_only_its_spool(printer_print):
    archive, engine = printer_print
    with engine.begin() as db:
        db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,assigned_spool_id) VALUES(9,3,'PLA',7002)"))
    start_and_end(engine, 'bambu', 'tray_three')
    identifier = archive.create_print_archive(7001, 9, True)
    assert identifier is not None
    assert archive.create_print_archive(7001, 9, True) == identifier
    with engine.connect() as db:
        assert db.execute(text('SELECT spool_id,weight_used_g FROM spool_usage WHERE print_job_id=7001')).all() == [(7002,12)]
        assert db.execute(text('SELECT remaining_weight_g FROM spools ORDER BY id')).scalars().all() == [100,88]


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize('used_at,blocked', [
    ('2026-01-01 10:59:59.999999', False),
    ('2026-01-01 11:00:00', True),
    ('2026-01-01 11:00:00.000001', True),
])
def test_manual_usage_at_print_start(printer_print, used_at, blocked):
    archive, engine = printer_print
    start_and_end(engine, 'moonraker', 'manual')
    with engine.begin() as db:
        db.execute(text("UPDATE print_jobs SET started_at='2026-01-01T06:00:00-05:00' WHERE id=7001"))
        db.execute(text('UPDATE spool_usage SET used_at=:used WHERE spool_id=7001'), dict(used=used_at))
    identifier = archive.create_print_archive(7001, 9, True)
    with engine.connect() as db:
        reason = db.execute(text('SELECT accounting_reason FROM print_archives WHERE id=:id'), dict(id=identifier)).scalar_one()
        assert reason == ('manual_usage_during_print' if blocked else None)
        assert db.execute(text('SELECT remaining_weight_g FROM spools WHERE id=7001')).scalar_one() == (93 if blocked else 81)


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize('family,scenario,reason,balance', [
    ('moonraker','plain',None,88), ('bambu','plain',None,88),
    ('moonraker','matched','attempt_linkage_changed',100),
    ('moonraker','changed_mapping','attempt_linkage_changed',100),
    ('moonraker','reverse_file','attempt_linkage_changed',100),
    ('moonraker','reserved_job','archive_ownership_unresolved',100),
    ('prusalink','plain','missing_material_mapping',100),
    ('moonraker','monitor','attempt_already_accounted',88),
    ('moonraker','manual','manual_usage_during_print',93), ('bambu','manual','manual_usage_during_print',93),
    ('bambu','manual_other',None,88), ('moonraker','manual_before',None,81),
    ('moonraker','organization','archive_ownership_unresolved',100),
    ('bambu','printer_org','archive_ownership_unresolved',100),
    ('moonraker','reserved','archive_ownership_unresolved',100),
    ('bambu','two_trays','multiple_trays_observed',100), ('bambu','incomplete','tray_evidence_incomplete',100),
    ('moonraker','many_slots','missing_material_mapping',100), ('moonraker','kobra','missing_material_mapping',100),
    ('bambu','no_grams','unknown_material_quantity',100), ('moonraker','zero','unknown_material_quantity',100),
])
def test_hand_started_archive_outcome(printer_print, family, scenario, reason, balance):
    from modules.archives.filament_settlement import settle, Settlement
    archive, engine = printer_print
    job = start_and_end(engine, family, scenario)
    identifier = archive.create_print_archive(7001, 9, True)
    assert identifier is not None
    assert archive.create_print_archive(7001, 9, True) == identifier
    accounted = reason in (None, 'attempt_already_accounted')
    with Session(engine) as db:
        row = db.execute(text('SELECT ownership_state,ownership_source,accounting_state,accounting_reason,consumption_json FROM print_archives WHERE id=:id'),
                         dict(id=identifier)).one()
        assert row[:4] == ('unresolved', 'source_graph_changed' if job else 'missing_job_file',
                           'accounted' if accounted else 'unresolved', reason)
        if reason is None:
            entry, = json.loads(row[4])
            assert (entry['spool_id'],entry['grams_used'],entry['quantity_provenance']) == (7001,12,'measured')
        if reason == 'manual_usage_during_print':
            from modules.archives.settlement_data import accounting_status
            status = accounting_status(db, dict(db.execute(text('SELECT * FROM print_archives WHERE id=:id'), dict(id=identifier)).mappings().one()))
            assert status['settleable'] and status['accounting_cause']['next_step'] == 'Settle this print'
            settle(db, identifier, Settlement(no_deduction='recorded_by_hand'), dict(id=3, role='admin'))
        if accounted:
            with pytest.raises(HTTPException) as exc:
                settle(db, identifier, Settlement(entries=[dict(spool_id=7001, grams=12)]), dict(id=3, role='admin'))
            assert exc.value.detail['code'] == 'not_unresolved'
        assert db.execute(text('SELECT COUNT(*) FROM spool_usage WHERE print_job_id=7001')).scalar_one() == int(accounted)
        assert db.execute(text('SELECT remaining_weight_g FROM spools WHERE id=7001')).scalar_one() == balance
        if scenario == 'plain' and accounted:
            from modules.archives.access import assert_archive_access
            viewer = dict(id=3, role='viewer', group_id=1)
            assert_archive_access(db, identifier, viewer)
            db.execute(text('UPDATE groups SET is_org=TRUE WHERE id=1'))
            with pytest.raises(HTTPException) as denied:
                assert_archive_access(db, identifier, viewer)
            assert denied.value.status_code == 404
            assert_archive_access(db, identifier, dict(id=3, role='admin'))
            assert db.execute(text('SELECT cost_estimate FROM print_archives WHERE id=:id'), dict(id=identifier)).scalar_one() is None


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize('scenario', ['pending', 'pending_manual', 'pending_new_org', 'pending_changed_job', 'pending_manual_after', 'pending_manual_new_spool'])
def test_hand_started_tray_confirmation(printer_print, scenario):
    from modules.inventory.routes.filament_slots import ConfirmTrayIdentity, confirm_tray_identity
    archive, engine = printer_print
    start_and_end(engine, 'bambu', scenario)
    identifier = archive.create_print_archive(7001, 9, True)
    with Session(engine) as db:
        assert db.execute(text('SELECT accounting_reason FROM print_archives WHERE id=:id'), dict(id=identifier)).scalar_one() == 'spool_change_pending'
        if scenario == 'pending_new_org':
            db.execute(text('UPDATE groups SET is_org=TRUE WHERE id=1'))
        if scenario == 'pending_changed_job':
            db.execute(text('UPDATE print_jobs SET scheduled_job_id=NULL WHERE id=7001'))
        if scenario == 'pending_manual_after':
            from core.filament_ledger import record_manual_usage
            from core.print_attempts import sqlalchemy_runner
            assert record_manual_usage(sqlalchemy_runner(db), 7001, 7)
            db.commit()
        body = ConfirmTrayIdentity(observed_state='a'*32, decision='same')
        if scenario == 'pending_manual_new_spool':
            body = ConfirmTrayIdentity(observed_state='a'*32, decision='new', spool_id=7002)
        user = dict(id=3, username='admin', role='admin', group_id=None)
        assert confirm_tray_identity(9, 1, body, current_user=user, db=db)['success']
        assert confirm_tray_identity(9, 1, body, current_user=user, db=db)['replayed']
        row = db.execute(text('SELECT ownership_state,accounting_state,accounting_reason FROM print_archives WHERE id=:id'), dict(id=identifier)).one()
        reason = {'pending': None, 'pending_manual_after':'manual_usage_during_print', 'pending_manual':'manual_usage_during_print',
                  'pending_manual_new_spool':'manual_usage_during_print', 'pending_changed_job':'attempt_linkage_changed'}.get(scenario, 'spool_change_pending')
        assert row == ('unresolved', 'unresolved' if reason else 'accounted', reason)
        assert db.execute(text('SELECT count(*) FROM spool_usage WHERE print_job_id=7001')).scalar_one() == int(reason is None)
        assert db.execute(text('SELECT remaining_weight_g FROM spools WHERE id=7001')).scalar_one() == {'pending':88,'pending_manual':93,'pending_manual_after':93}.get(scenario,100)


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
@pytest.mark.parametrize('attribute', ['sqlstate', 'pgcode'])
def test_busy_print_rolls_back_tray_confirmation(printer_print, monkeypatch, attribute):
    from sqlalchemy.exc import OperationalError
    from modules.archives import services
    from modules.inventory.routes.filament_slots import ConfirmTrayIdentity, confirm_tray_identity

    archive, engine = printer_print
    start_and_end(engine, 'bambu', 'pending')
    identifier = archive.create_print_archive(7001, 9, True)

    def locked(*args, **kwargs):
        error = Exception()
        setattr(error, attribute, '55P03')
        raise OperationalError(None, None, error)

    monkeypatch.setattr(services, 'printer_only_context', locked)
    with Session(engine) as db:
        body = ConfirmTrayIdentity(observed_state='a'*32, decision='same')
        user = dict(id=3, username='admin', role='admin', group_id=None)
        with pytest.raises(HTTPException) as busy:
            confirm_tray_identity(9, 1, body, current_user=user, db=db)
        assert busy.value.status_code == 409
        assert db.execute(text('SELECT COUNT(*) FROM tray_confirmations')).scalar_one() == 0
        assert db.execute(text('SELECT accounting_reason FROM print_archives WHERE id=:id'), dict(id=identifier)).scalar_one() == 'spool_change_pending'


def add_second_slot(db):
    db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,assigned_spool_id) "
                    "VALUES(9,2,'PLA',7002)"))


def seed_running_link(engine, site, case):
    from modules.archives import attempt_accounting
    family = 'moonraker' if site == 'moonraker_auto_match' else 'bambu'
    if case in ('kobra', 'klipper_multi', 'second_slot_before', 'second_slot_after', 'pending_second_slot'):
        family = 'moonraker'
    elif case == 'generic':
        family = 'prusalink'
    name = 'odin-' + 'c'*32 + '.gcode' if case == 'reserved' else 'part.gcode'
    if case == 'user_dispatch_name':
        name = 'bracket-odin-dispatch-test.gcode'
    if case == 'dispatch_name':
        name = 'odin-dispatch-' + 'a'*32  # Bambu may omit the extension from the observed name.
    if site == 'controlled_reprint':
        name = 'odin-dispatch-' + 'a'*32 + '.3mf'
    with engine.begin() as c:
        c.execute(text("UPDATE printers SET api_type=:family,slot_count=1,is_active=TRUE WHERE id=9"), {'family': family})
        if case == 'organization':
            c.execute(text("UPDATE groups SET is_org=TRUE WHERE id=1"))
        if case == 'h3c':
            c.execute(text("UPDATE printers SET machine_type='H3C' WHERE id=9"))
        if case == 'second_slot_before':
            add_second_slot(c)
        if case == 'klipper_multi':
            c.execute(text('UPDATE printers SET slot_count=4 WHERE id=9'))
        if case == 'kobra':
            c.execute(text("UPDATE printers SET model='Kobra S1' WHERE id=9"))
        if case.startswith('pending'):
            c.execute(text("UPDATE filament_slots SET tray_observation=:state WHERE printer_id=9"),
                      {'state': json.dumps(dict(id='b'*32, pending=True, observed={'type': 'PLA'}))})
        c.execute(text("INSERT INTO models(id,name,color_requirements) VALUES(83,'part',:colors)"),
                  {'colors': json.dumps({'1': {'grams': 41}})})
        c.execute(text("INSERT INTO print_files(id,filename,model_id,filament_weight_grams) VALUES(84,'part.gcode',83,41)"))
        c.execute(text("UPDATE models SET print_file_id=84 WHERE id=83"))
        c.execute(text("INSERT INTO jobs(id,item_name,model_id,print_file_id,status,printer_id,ams_mapping) "
                       "VALUES (82,'part',83,84,:status,9,'[0]')"),
                  {'status': 'printing' if site == 'manual_run' else 'pending'})
        if case == 'education_upload':
            c.execute(text("UPDATE users SET group_id=1 WHERE id=3"))
            c.execute(text("UPDATE print_files SET stored_path='/fixture/part' WHERE id=84"))
            c.execute(text("INSERT INTO education_upload_operations(operation_id,org_id,user_id,state,final_path) "
                           "VALUES('fixture-upload',1,3,'committed','/fixture/part')"))
        if case == 'no_file_owner':
            c.execute(text('UPDATE jobs SET print_file_id=NULL WHERE id=82'))
        if site != 'bambu_auto_match':
            c.execute(text("INSERT INTO print_jobs(id,printer_id,filename,job_name,status,started_at) "
                           "VALUES(7001,9,:name,'part','running','2026-01-01 11:00:00')"), {'name': name})
            assert attempt_accounting.capture_attempt_spools(c, 7001, 9, source='fixture-first-start')
            if case == 'link_without_birth':
                from modules.archives.ownership import capture_content_owner
                payload = dict(job_id=82, seq=0, source=site, content_owner=capture_content_owner(c, 82),
                               measured_accounting=True)
                c.execute(text("INSERT INTO print_attempt_evidence(print_job_id,print_birth_nonce,kind,payload) "
                               "VALUES(7001,'','link',:payload)"), {'payload': json.dumps(payload)})
    return family, name


def link_at_site(engine, monkeypatch, site, case, family, name, actor):
    from core import dispatch_observations
    from core.dispatch_observation_executor import TransactionView
    from core.registry import registry
    from modules.jobs.manual_run import bind_running_print
    from modules.organizations.services import EducationPolicyService
    from modules.printers.monitors import moonraker_monitor, mqtt_job_lifecycle
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())
    monkeypatch.setattr(dispatch_observations, 'publish_observed_start', lambda *args: None)
    pid = 7001
    if site == 'bambu_auto_match':
        @contextmanager
        def start_database():
            from core.db_utils import _ConnectionAdapter
            raw = engine.raw_connection()
            try:
                yield _ConnectionAdapter(raw, engine.dialect.name == 'postgresql')
            finally:
                raw.close()
        monkeypatch.setattr(mqtt_job_lifecycle, 'get_db', start_database)
        pid, job, _ = mqtt_job_lifecycle.record_job_started(9, 'Printer', {'subtask_name': 'part', 'gcode_file': name},
                                                            lambda **kw: None, lambda: None)
        assert pid and job == 82
    elif site == 'moonraker_auto_match':
        monkeypatch.setattr(moonraker_monitor, 'engine', engine)
        monitor = moonraker_monitor.MoonrakerMonitor.__new__(moonraker_monitor.MoonrakerMonitor)
        monitor.printer_id, monitor._current_job_db_id, monitor.name = 9, pid, 'Printer'
        monitor._try_auto_link(name, 0)
    elif site == 'controlled_reprint':
        from core.controlled_reprint import bind_reprint
        from core.dispatch_receipts import filename_fingerprint
        token, key = 'a'*32, b'x'*32
        with engine.begin() as c:
            c.execute(text("INSERT INTO controlled_audiences(id,name) VALUES(1,'Restricted')"))
            c.execute(text("INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
                           "VALUES(82,'CUI',1,'Secure',7,'fixture',CURRENT_TIMESTAMP)"))
            c.execute(text("UPDATE jobs SET status='completed' WHERE id=82"))
            c.execute(text("INSERT INTO dispatch_attempt_receipts(claim_token,printer_id,job_id,configuration_key,"
                           "prepared_power_key,observed_filename_key) VALUES(:token,9,82,:key,:key,:name)"),
                      {'token': token, 'key': 'b'*64, 'name': filename_fingerprint(key, token, name)})
            assert bind_reprint(TransactionView(c), pid, 9, family, [name], key) == 82
    elif site == 'manual_run':
        with Session(engine) as db:
            assert bind_running_print(db, 82, 9, actor, expected_id=pid) == pid
            db.commit()
    else:
        from modules.jobs.routes.jobs_lifecycle import link_job_to_print
        with Session(engine) as db:
            if case == 'after_end':
                db.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE id=:id"), {'id': pid})
            assert link_job_to_print(82, pid, actor, db)['job_id'] == 82
    return pid


def finish_linked_print(engine, site, case, family, pid):
    from core import filament_ledger
    from core.print_attempts import sqlalchemy_runner
    from modules.archives import attempt_accounting
    from modules.archives.ownership import freeze_running_link, manual_estimate_without_file_owner
    from modules.jobs.completion_materials import deduct_completion_materials, deduct_manual_print_end
    from modules.jobs.models import Job
    eligible = case not in ('reserved', 'organization', 'after_end', 'education_upload')
    with Session(engine) as db:
        c = db.connection()
        if family == 'bambu' and case != 'after_end':
            assert attempt_accounting.record_attempt_tray(c, pid, 9, 0)
        if case == 'two_trays':
            assert attempt_accounting.record_attempt_tray(c, pid, 9, 1)
        if eligible:
            freeze_running_link(c, pid, 82, 'jobs_lifecycle')  # A second site cannot replace the first.
        links = c.execute(text("SELECT payload,recorded_at FROM print_attempt_evidence WHERE kind='link'")).all()
        assert len(links) == int(eligible)
        if eligible:
            payload, recorded = links[0]
            link = json.loads(payload) if isinstance(payload, str) else payload
            assert recorded and (link['job_id'], link['seq'], link['source']) == (82, 0, site)
            assert link['content_owner']['print_file_id'] == (None if case == 'no_file_owner' else 84)
            if case == 'link_without_birth':
                assert 'job_created_at' not in link
            else:
                assert link['job_created_at'] == c.scalar(text('SELECT CAST(created_at AS TEXT) FROM jobs WHERE id=82'))
            if case in ('h3c', 'second_slot_before', 'receipt', 'dispatch_name'):
                assert link['measured_accounting'] is False
        if eligible and case not in ('kobra', 'klipper_multi', 'generic', 'receipt', 'dispatch_name'):
            assert not manual_estimate_without_file_owner(c, 82, pid)
            measured_end = deduct_manual_print_end(c, 82, 9, pid, 82, observed_grams=12, archive_measurement=family == 'bambu')
            assert measured_end == (None if family == 'bambu' else [])
            assert deduct_manual_print_end(c, 82, 9, pid, 82, observed_grams=None, archive_measurement=family == 'bambu') == []
            grams, deductions, _, _ = deduct_completion_materials(db, db.get(Job, 82))
            assert grams == {1: 41} and deductions == []
            assert c.scalar(text("SELECT COUNT(*) FROM spool_usage")) == 0
        run = sqlalchemy_runner(c)
        if case == 'prior_monitor':
            # Simulate the pre-upgrade monitor winning the physical ledger claim.
            from modules.printers.monitors.moonraker_job_tracking import MoonrakerJobTracking
            monitor = MoonrakerJobTracking()
            monitor.printer_id, monitor._current_job_db_id = 9, pid
            c.execute(text("UPDATE spools SET location_printer_id=9,location_slot=1 WHERE id=7001"))
            assert monitor._auto_deduct_filament(c, 82, observed_grams=12).deducted
        if case == 'manual_usage':
            assert filament_ledger.record_manual_usage(run, 7001, 7)
        if case == 'second_slot_after':
            add_second_slot(c)
        if case == 'h3c_after':
            c.execute(text("UPDATE printers SET model='H3C' WHERE id=9"))
        if case == 'recreated_job':
            from core.print_attempts import bound_print_attempt
            from modules.archives.ownership import capture_content_owner
            c.execute(text('UPDATE print_jobs SET scheduled_job_id=NULL WHERE id=:pid'), {'pid': pid})
            c.execute(text('DELETE FROM jobs WHERE id=82'))
            c.execute(text("INSERT INTO jobs(id,item_name,model_id,print_file_id,status,printer_id,ams_mapping,created_at) "
                           "VALUES(82,'part',83,84,'printing',9,'[0]','2027-01-01 11:00:00')"))
            c.execute(text('UPDATE print_jobs SET scheduled_job_id=82 WHERE id=:pid'), {'pid': pid})
            assert bound_print_attempt(run, pid, 82) == link['seq']
            assert capture_content_owner(c, 82) == link['content_owner']
        if case == 'changed_file':
            c.execute(text("INSERT INTO print_files(id,filename,model_id) VALUES(85,'other.gcode',83)"))
            c.execute(text("UPDATE jobs SET print_file_id=85 WHERE id=82"))
        if case == 'relinked':
            from core.print_attempts import detach_print_attempt, bind_print_attempt
            detach_print_attempt(run, pid, 82)
            c.execute(text("INSERT INTO jobs(id,item_name,status,printer_id) VALUES(83,'second','printing',9)"))
            c.execute(text("UPDATE print_jobs SET scheduled_job_id=83 WHERE id=:id"), {'id': pid})
            bind_print_attempt(run, pid, 83)
            freeze_running_link(c, pid, 83, 'jobs_lifecycle')
            original = c.scalar(text("SELECT payload FROM print_attempt_evidence WHERE kind='link'"))
            assert (json.loads(original) if isinstance(original, str) else original) == link
        if case == 'changed_binding':
            c.execute(text("UPDATE system_config SET value=:v WHERE key=:k"),
                      {'v': json.dumps(dict(job_id=82, seq=1)), 'k': f'quota_attempt:print_seq:{pid}'})
        c.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP,filament_used_g=:grams WHERE id=:id"),
                  {'id': pid, 'grams': None if case == 'no_measurement' else 12})
        db.commit()


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_running_link_evidence_rolls_back_with_binding(printer_print, monkeypatch):
    from core.print_attempts import bound_print_attempt, sqlalchemy_runner
    from core.registry import registry
    from modules.jobs.manual_run import bind_running_print
    from modules.organizations.services import EducationPolicyService
    _, engine = printer_print
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())
    seed_running_link(engine, 'manual_run', 'measured')
    actor = dict(id=3, username='admin', role='admin', group_id=None)
    with Session(engine) as db:
        assert bind_running_print(db, 82, 9, actor, expected_id=7001) == 7001
        count = text("SELECT COUNT(*) FROM print_attempt_evidence WHERE print_job_id=7001 AND kind='link'")
        assert db.scalar(count) == 1 and bound_print_attempt(sqlalchemy_runner(db), 7001, 82) == 0
        db.rollback()
        assert db.scalar(count) == 0 and bound_print_attempt(sqlalchemy_runner(db), 7001, 82) is None
        assert db.scalar(text("SELECT scheduled_job_id FROM print_jobs WHERE id=7001")) is None


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize('site,case', [
    ('bambu_auto_match', 'measured'), ('moonraker_auto_match', 'measured'), ('manual_run', 'measured'),
    ('moonraker_auto_match', 'prior_monitor'), ('manual_run', 'manual_usage'), ('manual_run', 'organization'),
    ('jobs_lifecycle', 'reserved'), ('manual_run', 'education_upload'), ('manual_run', 'changed_file'), ('manual_run', 'changed_binding'),
    ('manual_run', 'no_file_owner'), ('manual_run', 'no_measurement'), ('manual_run', 'two_trays'),
    ('manual_run', 'legacy_job_tray'),
    ('manual_run', 'pending'), ('manual_run', 'pending_manual_after'), ('manual_run', 'relinked'),
    ('manual_run', 'second_slot_before'), ('manual_run', 'second_slot_after'), ('manual_run', 'pending_second_slot'),
    ('manual_run', 'h3c'), ('manual_run', 'h3c_after'),
    ('jobs_lifecycle', 'user_dispatch_name'), ('jobs_lifecycle', 'dispatch_name'),
    ('manual_run', 'recreated_job'), ('manual_run', 'link_without_birth'), ('manual_run', 'kobra'), ('manual_run', 'klipper_multi'), ('manual_run', 'generic'),
    ('controlled_reprint', 'receipt'), ('jobs_lifecycle', 'measured'), ('jobs_lifecycle', 'after_end'),
])
def test_running_link_accounting(printer_print, monkeypatch, site, case):
    from core import filament_ledger
    from core.print_attempts import sqlalchemy_runner
    from modules.archives.filament_settlement import Settlement, settle
    archive, engine = printer_print
    actor = dict(id=3, username='admin', role='admin', group_id=None)
    family, name = seed_running_link(engine, site, case)
    if case == 'legacy_job_tray':
        from tests.test_contracts.test_post027_migration_089 import migration, restore_088_schema
        from core.schema.migrator import apply_python_migration
        with engine.begin() as c:
            restore_088_schema(c)
            c.execute(text("INSERT INTO system_config(key,value) VALUES('quota_attempt:filament:job:82:print:7001:observed_trays','[0]')"))
            assert apply_python_migration(c, migration.__name__)
    pid = link_at_site(engine, monkeypatch, site, case, family, name, actor)
    finish_linked_print(engine, site, case, family, pid)
    archive_id = archive.create_print_archive(pid, 9, True)
    assert archive_id and archive.create_print_archive(pid, 9, True) == archive_id
    with Session(engine) as db:
        def reason():
            return db.execute(text("SELECT accounting_reason FROM print_archives WHERE id=:id"), {'id': archive_id}).scalar_one()
        if case.startswith('pending'):
            from modules.inventory.routes.filament_slots import ConfirmTrayIdentity, confirm_tray_identity
            assert reason() == 'spool_change_pending'
            if case == 'pending_second_slot':
                add_second_slot(db)
            if case == 'pending_manual_after':
                assert filament_ledger.record_manual_usage(sqlalchemy_runner(db), 7001, 7)
                db.commit()
            body = ConfirmTrayIdentity(observed_state='b'*32, decision='same')
            assert confirm_tray_identity(9, 1, body, current_user=actor, db=db)['success']
            assert confirm_tray_identity(9, 1, body, current_user=actor, db=db)['replayed']
        expected = {'organization': 'archive_ownership_unresolved', 'reserved': 'archive_ownership_unresolved',
                    'education_upload': 'archive_ownership_unresolved',
                    'manual_usage': 'manual_usage_during_print', 'prior_monitor': 'attempt_already_accounted',
                    'after_end': 'attempt_linkage_changed', 'changed_file': 'attempt_linkage_changed',
                    'changed_binding': 'attempt_linkage_changed', 'relinked': 'attempt_linkage_changed',
                    'receipt': 'controlled_reprint_not_measured', 'h3c': 'rack_feed_unverified', 'h3c_after': 'rack_feed_unverified',
                    'second_slot_before': 'single_filament_slot_unverified', 'second_slot_after': 'single_filament_slot_unverified',
                    'pending_second_slot': 'single_filament_slot_unverified', 'recreated_job': 'attempt_linkage_changed',
                    'link_without_birth': 'attempt_linkage_changed',
                    'dispatch_name': 'attempt_linkage_changed', 'generic': 'attempt_linkage_changed',
                    'no_measurement': 'unknown_material_quantity', 'two_trays': 'multiple_trays_observed',
                    'legacy_job_tray': 'tray_evidence_incomplete',
                    'kobra': 'attempt_linkage_changed', 'klipper_multi': 'attempt_linkage_changed',
                    'pending_manual_after': 'manual_usage_during_print'}.get(case)
        assert reason() == expected
        accounted = expected in (None, 'attempt_already_accounted')
        if accounted:
            with pytest.raises(HTTPException) as exc:
                settle(db, archive_id, Settlement(entries=[dict(spool_id=7001, grams=12)]), actor)
            assert exc.value.detail['code'] == 'not_unresolved'
        assert db.scalar(text("SELECT COUNT(*) FROM spool_usage WHERE print_job_id=:id"), {'id': pid}) == int(accounted)
        assert db.scalar(text("SELECT remaining_weight_g FROM spools WHERE id=7001")) == (
            88 if accounted else 93 if expected == 'manual_usage_during_print' else 100)
        assert db.scalar(text("SELECT remaining_weight_g FROM spools WHERE id=7002")) == 100
        if case in ('second_slot_before', 'second_slot_after', 'pending_second_slot', 'h3c', 'h3c_after', 'recreated_job', 'receipt', 'legacy_job_tray'):
            from modules.archives.settlement_data import accounting_status
            archive_row = db.execute(text('SELECT * FROM print_archives WHERE id=:id'), {'id': archive_id}).mappings().one()
            status = accounting_status(db, archive_row)
            assert status['settleable'] and status['accounting_cause']['code'] == expected
            assert status['accounting_cause']['next_step'] == 'Settle this print'
