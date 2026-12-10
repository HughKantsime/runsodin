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
                  'pending_manual_new_spool':'manual_usage_during_print'}.get(scenario, 'spool_change_pending')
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
