"""Retiring a printer keeps the print record, its audience and its measurements."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from importlib import import_module

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from core.dependencies import get_current_user
from core.registry import registry
from modules.jobs.routes import presets
from modules.organizations.services import EducationPolicyService
from modules.printers import routes_crud
from modules.reporting.routes import analytics
from tests.test_contracts.test_cert_D_jobsB_scheduler import specific_client, signed_license
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_released_database_upgrade import _bootstrap, _load

both = pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
MIGRATION = 'python:070-printer-delete-history'


def test_released_history_upgrades_twice(tmp_path):
    path = tmp_path / 'released.db'
    _load('odin-v1.9.24-sqlite.sql', path)
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO printers(id,name) VALUES(777,'Old printer')")
        c.execute("INSERT INTO print_jobs(id,printer_id,started_at) VALUES(987,777,CURRENT_TIMESTAMP)")
        c.execute("CREATE INDEX custom_history_filename ON print_jobs(filename)")
        c.execute("CREATE TRIGGER custom_history_guard BEFORE DELETE ON print_jobs BEGIN SELECT RAISE(ABORT,'history'); END")
        c.execute("UPDATE sqlite_sequence SET seq=2048 WHERE name='print_jobs'")
    first, second = _bootstrap(path), _bootstrap(path)
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    upgraded, repeated = [json.loads(run.stdout.splitlines()[-1]) for run in (first, second)]
    assert MIGRATION in upgraded['applied'] and repeated['applied'] == []
    assert repeated['schema_fingerprint'] == upgraded['schema_fingerprint']
    with sqlite3.connect(path) as c:
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('DELETE FROM printers WHERE id=777')
        assert c.execute('SELECT printer_id, printer_name FROM print_jobs WHERE id=987').fetchone() == (777, 'Old printer')
        assert c.execute("SELECT seq FROM sqlite_sequence WHERE name='print_jobs'").fetchone() == (2048,)
        assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'custom_history_%'").fetchone() == (2,)
        assert not c.execute('PRAGMA foreign_key_check').fetchall()


def test_database_first_created_before_the_printer_reference_upgrades_twice(tmp_path):
    """Found by the 2.10.0 dry run on a long-lived farm database: print_jobs.printer_id declared
    without NOT NULL and without a reference. The upgrade keeps that declaration and its rows."""
    from tests.test_contracts.test_released_database_upgrade import FIXTURES
    script = (FIXTURES / 'odin-v1.9.24-sqlite.sql').read_text()
    head, table = script.split('CREATE TABLE print_jobs (', 1)
    modern = 'printer_id INTEGER NOT NULL REFERENCES printers(id),'
    assert table.index(modern) < table.index(');')
    path = tmp_path / 'early.db'
    with sqlite3.connect(path) as c:
        c.executescript(head + 'CREATE TABLE print_jobs (' + table.replace(modern, 'printer_id INTEGER,', 1))
        assert not [key for key in c.execute('PRAGMA foreign_key_list(print_jobs)') if key[3] == 'printer_id']
        c.execute("INSERT INTO printers(id,name) VALUES(777,'Old printer')")
        c.execute("INSERT INTO print_jobs(id,printer_id,started_at) VALUES(987,777,CURRENT_TIMESTAMP)")
        c.execute("INSERT INTO print_jobs(id,printer_id,started_at) VALUES(988,NULL,CURRENT_TIMESTAMP)")
    first, second = _bootstrap(path), _bootstrap(path)
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    upgraded, repeated = [json.loads(run.stdout.splitlines()[-1]) for run in (first, second)]
    assert MIGRATION in upgraded['applied'] and repeated['applied'] == []
    with sqlite3.connect(path) as c:
        column = next(row for row in c.execute('PRAGMA table_info(print_jobs)') if row[1] == 'printer_id')
        assert (column[2].upper(), column[3]) == ('INTEGER', 0)
        assert c.execute('SELECT id, printer_id, printer_name FROM print_jobs ORDER BY id').fetchall() == [
            (987, 777, 'Old printer'), (988, None, None)]
        with pytest.raises(sqlite3.IntegrityError, match='live printer'):
            c.execute("INSERT INTO print_jobs(printer_id,started_at) VALUES(4242,CURRENT_TIMESTAMP)")
        c.execute('DELETE FROM printers WHERE id=777')
        assert c.execute('SELECT printer_id, printer_name FROM print_jobs WHERE id=987').fetchone() == (777, 'Old printer')


@both
def test_unledgered_boot_adopts_retained_history(native_engine):
    from core.schema import bootstrap_database

    first = bootstrap_database(native_engine)
    with native_engine.begin() as c:
        c.exec_driver_sql("INSERT INTO printers(id,name) VALUES(201,'Retired printer')")
        c.exec_driver_sql("INSERT INTO print_jobs(printer_id,printer_name,started_at) "
                          "VALUES(201,'Retired printer',CURRENT_TIMESTAMP)")
        c.exec_driver_sql('DELETE FROM printers WHERE id=201')
        c.exec_driver_sql('DROP TABLE odin_schema_migrations')

    adopted = bootstrap_database(native_engine)
    assert MIGRATION in adopted['applied']
    assert adopted['schema_fingerprint'] == first['schema_fingerprint']
    with native_engine.connect() as c:
        assert c.exec_driver_sql('SELECT printer_id,printer_name FROM print_jobs').one() == (201, 'Retired printer')


@pytest.fixture
def farm(native_engine, signed_license, monkeypatch):
    from core import db_compat
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    monkeypatch.setattr(db_compat, 'IS_POSTGRES', native_engine.dialect.name == 'postgresql')
    with review_session(native_engine) as db:
        monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())
        client = specific_client(db, signed_license, monkeypatch)
        for router in (routes_crud.router, presets.router, analytics.router):
            client.app.include_router(router, prefix='/api/v1')
        db.execute(text("INSERT INTO printers(id,name,org_id,is_active) VALUES(12,'Workshop',1,TRUE)"))
        now = datetime.now(timezone.utc)
        db.execute(text("INSERT INTO print_jobs(id,printer_id,started_at,ended_at,status,filament_used_g) "
                        "VALUES(101,12,:start,:end,'completed',20),(102,12,:start,:end,'failed',4)"),
                   {'start': now - timedelta(hours=2), 'end': now})
        db.execute(text("INSERT INTO printer_profiles(name,slicer,category,raw_content,last_applied_printer_id) "
                        "VALUES('Retained profile','generic','test','{}',12)"))
        db.commit()
        yield db, client


def retire(client):
    result = client.delete('/api/v1/printers/12')
    assert result.status_code == 204, result.text


@both
def test_delete_retains_history_profile_and_audit(farm):
    db, client = farm
    retire(client)
    assert db.execute(text('SELECT printer_id,printer_name FROM print_jobs ORDER BY id')).all() == [(12, 'Workshop')] * 2
    assert db.execute(text('SELECT last_applied_printer_id FROM printer_profiles')).one() == (None,)
    details = db.scalar(text("SELECT details FROM audit_logs WHERE action='printer.deleted'"))
    assert (json.loads(details) if isinstance(details, str) else details)['history_rows_kept'] == 2
    assert db.scalar(text('SELECT COUNT(*) FROM printers WHERE id=12')) == 0
    assert client.get('/api/v1/print-jobs?printer_id=12').json() == []
    assert db.scalar(text('SELECT COUNT(*) FROM print_jobs WHERE printer_id=12')) == 2


@both
def test_priced_attempt_keeps_its_printer_identity(farm):
    from core.economic_identity import _add_created
    from core.economic_source_creation import _create_attempt
    from modules.jobs.models import Job
    from modules.orders.models import Order, OrderItem, Product

    db, client = farm
    product = Product(name="Workshop part", org_id=1)
    db.add(product)
    db.flush()
    order = _add_created(db, Order(org_id=1), 'order', owner_org_id=1)
    item = _add_created(db, OrderItem(order_id=order.id, product_id=product.id), 'item', owner_org_id=1)
    job = _add_created(db, Job(item_name="Workshop part", order_item_id=item.id, charged_to_org_id=1),
                       'job', owner_org_id=1)
    attempt = _create_attempt(db.connection(), {'scheduled_job_id': job.id, 'printer_id': 12,
                                                'status': 'running', 'started_at': datetime.now(timezone.utc)})
    assert attempt.identity_uid
    db.commit()
    retire(client)
    assert db.execute(text('SELECT printer_id,economic_uid FROM print_jobs WHERE id=:id'),
                      {'id': attempt.id}).one() == (12, attempt.identity_uid)


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
def test_create_after_highest_printer_deleted(farm):
    db, client = farm
    db.execute(text("INSERT INTO printers(id,name) VALUES(11,'Adjacent printer')"))
    db.commit()
    assert db.scalar(text('SELECT MAX(id) FROM printers')) == 12
    retire(client)
    result = client.post('/api/v1/printers', json={'name': 'Replacement'})
    assert result.status_code == 201, result.text
    new_id = result.json()['id']
    assert new_id == 13
    assert db.scalar(text('SELECT COUNT(*) FROM print_jobs WHERE printer_id=12')) == 2
    assert client.get(f'/api/v1/print-jobs?printer_id={new_id}').json() == []


@both
def test_history_requires_live_printer_only_on_assignment(farm):
    db, client = farm
    assert not any('printer_id' in fk['constrained_columns']
                   for fk in inspect(db.connection()).get_foreign_keys('print_jobs'))
    retire(client)
    for statement in ("INSERT INTO print_jobs(printer_id,started_at) VALUES(12,CURRENT_TIMESTAMP)",
                      "UPDATE print_jobs SET printer_id=99 WHERE id=101"):
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(text(statement))
    db.execute(text("UPDATE print_jobs SET printer_id=printer_id WHERE id=101"))
    db.execute(text("UPDATE print_jobs SET printer_id=9 WHERE id=102"))
    assert db.execute(text("SELECT printer_id FROM print_jobs ORDER BY id")).scalars().all() == [12, 9]


@both
def test_reused_printer_id_has_no_pending_question_or_printer_config(farm):
    from core.restart_questions import load, save
    db, client = farm
    question = {'state': 'pending', 'print_job_id': 101}
    save(db, 'restart_question:12', question)
    keys = ['printer.live_state.12', 'printer.display_facts.12', 'pause_episode:12',
            'pause_reminder:12', 'quiet-dispatch:12', 'printer.native_detection_codes.12',
            'vision_training_printer_12', 'ams.zone.12.2026-01-01.0', 'ams.zone.12.2026-01-01.1']
    controls = ['restart_print:12', 'restart_question:120', 'ams.zone.120.2026-01-01.0']
    for key in keys + controls:
        save(db, key, {'fixture': True})
    db.commit()
    assert client.get('/api/v1/print-jobs/101').json()['awaiting_confirmation'] is True
    retire(client)
    db.execute(text("INSERT INTO printers(id,name,org_id) VALUES(12,'Replacement',1)"))
    db.commit()
    assert load(db, 'restart_question:12') is None
    assert all(load(db, key) is None for key in keys)
    assert all(load(db, key) == {'fixture': True} for key in controls)


@both
def test_per_printer_stats_exclude_retired_names_but_fleet_keeps_their_prints(farm):
    db, client = farm
    retire(client)
    db.execute(text("INSERT INTO printers(id,name,org_id,is_active) "
                    "VALUES(13,'Workshop',1,TRUE),(14,'Live',1,TRUE)"))
    # Give each of the next two printers one print with the same two-hour duration.
    db.execute(text("INSERT INTO print_jobs(printer_id,started_at,ended_at,status) "
                    "SELECT p.id,pj.started_at,pj.ended_at,'completed' FROM printers p "
                    "CROSS JOIN print_jobs pj WHERE p.id IN (13,14) AND pj.id=101"))
    db.commit()
    response = client.delete('/api/v1/printers/13')
    assert response.status_code == 204, response.text
    response = client.get('/api/v1/print-jobs/stats')
    assert response.status_code == 200, response.text
    assert [(r['printer_id'], r['printer_name'], r['total_jobs'], r['total_hours']) for r in response.json()] == [
        (14, 'Live', 1, 2)]
    assert client.get('/api/v1/stats').json()['fleet_print_totals'] == {
        'completed_jobs': 3, 'did_not_complete_jobs': 1, 'total_hours': 8}


@both
@pytest.mark.parametrize('path', ['print-jobs', 'print-jobs/101', 'print-jobs/unlinked', 'print-jobs/stats'])
def test_history_readers_retain_names_and_audience(farm, path):
    db, client = farm
    url = '/api/v1/' + path
    if path.endswith('/stats'):
        [row] = client.get(url).json()
        assert (row['printer_id'], row['printer_name']) == (12, 'Workshop')
        assert (row['total_jobs'], row['completed_jobs'], row['total_hours']) == (2, 1, 4)
    retire(client)
    response = client.get(url)
    assert response.status_code == 200, response.text
    rows = response.json()
    if path.endswith('/stats'):
        assert rows == []
        assert client.get('/api/v1/stats').json()['fleet_print_totals'] == {
            'completed_jobs': 1, 'did_not_complete_jobs': 1, 'total_hours': 4}
    else:
        rows = rows if isinstance(rows, list) else [rows]
        assert rows and all(row['printer_id'] is None and row['printer_name'] == 'Workshop (deleted)' for row in rows)
    client.app.dependency_overrides[get_current_user] = lambda: {'id': 5, 'role': 'admin', 'group_id': 2}
    response = client.get(url)
    if path.endswith('/101'):
        assert response.status_code == 404
    else:
        assert response.status_code == 200 and response.json() == []


@both
@pytest.mark.parametrize('active', [True, False])
def test_fleet_metrics_survive_deletion(farm, active):
    db, client = farm
    db.execute(text('UPDATE printers SET is_active=:active WHERE id=12'), {'active': active})

    def totals():
        stats = client.get('/api/v1/stats').json()
        prints = client.get('/api/v1/print-jobs').json()
        return (stats['jobs']['completed_today'], stats['fleet_print_totals'],
                sum(p['filament_used_g'] for p in prints), sum(p['energy_cost'] or 0 for p in prints))
    db.execute(text("INSERT INTO print_archives(print_job_id,printer_id,energy_kwh,energy_cost) VALUES(101,12,1.5,0.75)"))
    db.commit()
    before = totals()
    assert before[1:] == ({'completed_jobs': 1, 'did_not_complete_jobs': 1, 'total_hours': 4}, 24, 0.75)
    retire(client)
    assert totals() == before
    assert all(p['id'] != 12 for p in client.get('/api/v1/stats').json()['printer_stats'])


@both
def test_education_entitlement_still_blocks_deletion(farm):
    db, client = farm
    db.execute(text('INSERT INTO education_cost_center_printers(org_id,cost_center_id,printer_id,state,granted_by) '
                    "VALUES(1,7,12,'active',3)"))
    db.commit()
    assert client.delete('/api/v1/printers/12').status_code == 409
    assert db.scalar(text('SELECT COUNT(*) FROM print_jobs WHERE printer_id=12')) == 2


@both
def test_archive_views_and_export_keep_printer_name(farm):
    from modules.archives.routes import archives_crud, projects
    db, client = farm
    for router in (archives_crud.router, projects.router):
        client.app.include_router(router, prefix='/api/v1')
    db.execute(text("INSERT INTO projects(id,name,org_id) VALUES(41,'Workshop project',1)"))
    db.execute(text("INSERT INTO print_archives(id,project_id,print_job_id,printer_id,org_id,ownership_state) "
                    "VALUES(41,41,101,12,1,'known'),(42,41,102,12,1,'known'),(43,41,NULL,12,1,'known')"))
    db.commit()
    retire(client)
    db.execute(text("INSERT INTO printers(id,name) VALUES(12,'Replacement')"))
    db.commit()
    for path in ('archives', 'archives/41', 'archives/43', 'archives/compare?a=41&b=42', 'archives/log',
                 'archives/log/export', 'projects/41'):
        response = client.get('/api/v1/' + path)
        assert response.status_code == 200, (path, response.text)
        assert 'Workshop (deleted)' in response.text and 'Replacement' not in response.text, path
    assert client.get('/api/v1/archives?printer_id=12').json()['total'] == 0


@both
def test_new_attempt_snapshots_original_name(farm):
    from core.economic_source_creation import _create_attempt
    db, client = farm
    attempt = _create_attempt(db.connection(), {'printer_id': 12, 'status': 'running',
                                                'started_at': datetime.now(timezone.utc)})
    assert db.scalar(text('SELECT printer_name FROM print_jobs WHERE id=:id'), {'id': attempt.id}) == 'Workshop'
    db.execute(text("UPDATE printers SET name='Renamed' WHERE id=12"))
    db.commit()
    retire(client)
    assert client.get(f'/api/v1/print-jobs/{attempt.id}').json()['printer_name'] == 'Workshop (deleted)'
    assert client.get('/api/v1/stats').json()['jobs']['printing'] == 0


@both
def test_retired_history_keeps_file_name_and_failure_note(farm):
    from modules.jobs.routes.print_failure import router

    db, client = farm
    client.app.include_router(router, prefix='/api/v1')
    db.execute(text("INSERT INTO print_files(id,filename,original_filename,stored_path,org_id) "
                    "VALUES(41,'opaque.gcode','Gear.gcode','/opaque/gear',1)"))
    db.execute(text("UPDATE print_jobs SET status='cancelled',filename='opaque.gcode' WHERE id=101"))
    db.execute(text("INSERT INTO print_archives(id,print_job_id,printer_id,status,org_id,ownership_state) "
                    "VALUES(41,101,12,'cancelled',1,'known')"))
    db.commit()
    path = '/api/v1/print-jobs/101'
    marked = client.post(path + '/mark-failed', json={'reason': 'first_layer', 'note': 'Plate was loose.'})
    assert marked.status_code == 200, marked.text
    original = client.get(path).json()
    assert original['display_name'] == 'Gear' and original['failure_correction']['note'] == 'Plate was loose.'
    retire(client)
    history = client.get(path).json()
    assert history['display_name'] == original['display_name']
    assert history['failure_correction'] == original['failure_correction']
    assert history['failure_correction_allowed'] is False


@both
def test_recovery_can_archive_prints_after_deletion(farm, monkeypatch):
    from core import db_utils
    from modules.archives import archive
    db, client = farm
    monkeypatch.setattr(db_utils, 'engine', db.get_bind())
    retire(client)
    result = archive.recover_missing_archives()
    assert result['recovered'] == 2 and result['pending_count'] == 0
    assert db.execute(text('SELECT printer_id,deleted_printer_name FROM print_archives ORDER BY id')).all() == [
        (None, 'Workshop'), (None, 'Workshop')]


@both
def test_wrong_history_shape_does_not_enter_ledger(native_engine):
    from core.schema import bootstrap_database
    from core.schema.migrator import MigrationError
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        c.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': MIGRATION})
        c.exec_driver_sql('ALTER TABLE print_jobs DROP COLUMN printer_name')
        c.exec_driver_sql('ALTER TABLE print_jobs ADD COLUMN printer_name INTEGER')
    with pytest.raises(MigrationError, match='printer_name'):
        bootstrap_database(native_engine)
    with native_engine.connect() as c:
        assert not c.execute(text('SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id'), {'id': MIGRATION}).first()


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
@pytest.mark.parametrize(('table', 'column'), [
    ('print_jobs', 'printer_name'),
    ('print_jobs', 'deleted_printer_org_id'),
    ('print_jobs', 'deleted_printer_public'),
    ('print_archives', 'deleted_printer_name'),
])
def test_wrong_history_shape_is_rejected_before_any_write(native_engine, table, column):
    from core.schema import bootstrap_database
    from core.schema.migrator import MigrationError

    bootstrap_database(native_engine)
    migration = import_module('core.schema.migrations.070_printer_delete_history')
    with native_engine.begin() as c:
        c.exec_driver_sql(f'ALTER TABLE {table} DROP COLUMN {column}')
        c.exec_driver_sql(f'ALTER TABLE {table} ADD COLUMN {column} BLOB')
        c.exec_driver_sql('PRAGMA query_only=ON')
        with pytest.raises(MigrationError, match=rf'{table}\.{column}\b'):
            migration.apply(c)


@both
def test_upgrade_from_069_preserves_existing_references(native_engine, monkeypatch):
    from core.schema import bootstrap, bootstrap_database
    original = bootstrap.apply_dedicated_python_migration

    class Reached070(Exception):
        pass

    def stop_before_history(engine, module_name):
        if module_name.endswith('070_printer_delete_history'):
            raise Reached070
        return original(engine, module_name)

    with monkeypatch.context() as patch:
        patch.setattr(bootstrap, 'apply_dedicated_python_migration', stop_before_history)
        with pytest.raises(Reached070):
            bootstrap_database(native_engine)
    guard_sql = ("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='print_jobs_economic_birth_update'"
                 if native_engine.dialect.name == 'sqlite' else
                 "SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure('public.print_jobs_economic_birth_guard()')")
    with native_engine.begin() as c:
        assert c.exec_driver_sql("SELECT COUNT(*) FROM odin_schema_migrations "
                                 "WHERE migration_id='python:069-alert-send-claims'").scalar_one() == 1
        frozen_guard = c.exec_driver_sql(guard_sql).scalar_one()
        c.exec_driver_sql("INSERT INTO printers(id,name) VALUES(201,'First workshop')")
        c.exec_driver_sql("INSERT INTO print_jobs(printer_id,started_at,status) VALUES(201,CURRENT_TIMESTAMP,'completed')")
        c.exec_driver_sql("INSERT INTO printer_profiles(name,slicer,category,raw_content,last_applied_printer_id) "
                          "VALUES('First profile','test','test','{}',201)")
    first = bootstrap_database(native_engine)
    second = bootstrap_database(native_engine)
    assert MIGRATION in first['applied'] and second['applied'] == []
    assert first['schema_fingerprint'] == second['schema_fingerprint']
    with native_engine.begin() as c:
        assert c.exec_driver_sql(guard_sql).scalar_one() == frozen_guard
        c.exec_driver_sql('DELETE FROM printers WHERE id=201')
        assert c.exec_driver_sql('SELECT printer_id,printer_name FROM print_jobs').one() == (201, 'First workshop')
        assert c.exec_driver_sql('SELECT last_applied_printer_id FROM printer_profiles').one() == (None,)
    # A restart with retained history whose printer row is gone must validate and change nothing.
    third = bootstrap_database(native_engine)
    assert third['applied'] == [] and third['schema_fingerprint'] == first['schema_fingerprint']
