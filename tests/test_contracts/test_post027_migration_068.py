"""A database with the printer offline alert migration gains service intervals without inventing old service readings."""
import importlib

import pytest
from sqlalchemy import create_engine, inspect, text

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

M = importlib.import_module('core.schema.migrations.068_maintenance_intervals')


@pytest.fixture
def before_068(native_engine):
    fresh = bootstrap_database(native_engine)
    with native_engine.begin() as c:
        dialect = c.dialect.name
        for name in M.triggers(dialect):
            c.exec_driver_sql('DROP TRIGGER ' + name + (' ON spool_usage' if dialect == 'postgresql' else ''))
        for name in M.print_triggers(dialect):
            c.exec_driver_sql('DROP TRIGGER ' + name + (' ON print_jobs' if dialect == 'postgresql' else ''))
        if dialect == 'postgresql':
            c.exec_driver_sql(f'DROP FUNCTION public.{M.FUNCTION}()')
            c.exec_driver_sql(f'DROP FUNCTION public.{M.PRINT_FUNCTION}()')
        for table, columns in M.COLUMNS.items():
            for name in columns:
                c.exec_driver_sql(f'ALTER TABLE {table} DROP COLUMN {name}')
        c.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': M.MIGRATION_ID})
    return fresh


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_backfill_by_printer_and_service_baselines(native_engine, before_068):
    fresh = before_068
    with native_engine.begin() as c:
        c.exec_driver_sql("INSERT INTO printers(id,name) VALUES(1,'A'),(2,'B')")
        c.exec_driver_sql("INSERT INTO jobs(id,item_name,printer_id) VALUES(10,'Assigned',1),(11,'Queued',NULL)")
        c.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,job_name,started_at) VALUES(20,2,'Physical',CURRENT_TIMESTAMP)")
        c.exec_driver_sql("INSERT INTO print_jobs(printer_id,status,started_at,ended_at) VALUES "
                          "(1,'completed',CURRENT_TIMESTAMP,NULL),(1,'completed',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP),"
                          "(1,'failed',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP),(2,'cancelled',CURRENT_TIMESTAMP,NULL)")
        c.exec_driver_sql("UPDATE printers SET total_print_count=1, total_print_hours=4 WHERE id=1")
        c.exec_driver_sql("INSERT INTO filament_library(id,name,brand,material) VALUES(1,'Test','Test','PLA')")
        c.exec_driver_sql("INSERT INTO spools(id,filament_id) VALUES(1,1),(2,1)")
        c.exec_driver_sql("INSERT INTO spool_usage(spool_id,job_id,print_job_id,weight_used_g) VALUES "
                          "(1,10,20,6.5),(2,NULL,20,3),(1,10,NULL,12),(1,11,NULL,50),(1,NULL,NULL,90)")
        c.exec_driver_sql("INSERT INTO maintenance_tasks(id,name,interval_days) VALUES(1,'Old',10)")
        c.exec_driver_sql("INSERT INTO maintenance_logs(printer_id,task_id,task_name,print_hours_at_service) "
                          "VALUES(1,1,'Old',35)")
    upgrade = bootstrap_database(native_engine)
    assert upgrade['applied'] == [M.MIGRATION_ID]
    assert upgrade['schema_fingerprint'] == fresh['schema_fingerprint']
    with native_engine.begin() as c:
        M.apply(c)
        for table, fields in M.COLUMNS.items():
            assert fields.keys() <= {col['name'] for col in inspect(c).get_columns(table)}
        assert c.exec_driver_sql('SELECT id,total_filament_g FROM printers ORDER BY id').all() == [(1, 12), (2, 9.5)]
        assert c.exec_driver_sql('SELECT total_print_count FROM printers ORDER BY id').scalars().all() == [2, 0]
        assert c.exec_driver_sql('SELECT total_print_hours FROM printers WHERE id=1').scalar_one() == 4
        assert c.exec_driver_sql("SELECT COUNT(*) FROM print_jobs WHERE status='completed' AND ended_at IS NULL "
                                 "AND completed_counted_at IS NOT NULL AND print_duration_seconds IS NULL").scalar_one() == 1
        assert c.exec_driver_sql('SELECT interval_days,interval_print_count,interval_filament_g FROM maintenance_tasks').one() == (10, None, None)
        assert c.exec_driver_sql('SELECT print_hours_at_service,print_count_at_service,filament_g_at_service FROM maintenance_logs').one() == (35, None, None)
        c.exec_driver_sql('UPDATE jobs SET printer_id=2 WHERE id=10')
        c.exec_driver_sql('DELETE FROM spool_usage WHERE job_id=10 AND print_job_id IS NULL')
        assert c.exec_driver_sql('SELECT total_filament_g FROM printers ORDER BY id').scalars().all() == [0, 9.5]
    assert bootstrap_database(native_engine)['applied'] == []


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_preserves_lifetime_through_next_service(native_engine, before_068):
    from sqlalchemy.orm import Session
    from starlette.requests import Request
    from modules.system.maintenance_status import compute_status
    from modules.system.routes_maintenance import MaintenanceLogCreate, create_maintenance_log

    with native_engine.begin() as c:
        c.exec_driver_sql("INSERT INTO printers(id,name,is_active,total_print_count) VALUES(1,'A',TRUE,500)")
        c.exec_driver_sql("INSERT INTO maintenance_tasks(id,name,is_active) VALUES(1,'Plate',TRUE)")
        c.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) "
                       "VALUES(:id,1,'completed',CURRENT_TIMESTAMP)"), [{'id': i} for i in range(1, 121)])
    bootstrap_database(native_engine)
    with Session(native_engine) as db:
        assert db.scalar(text("SELECT total_print_count FROM printers WHERE id=1")) == 500
        db.execute(text("UPDATE maintenance_tasks SET interval_print_count=10 WHERE id=1"))
        create_maintenance_log(MaintenanceLogCreate(printer_id=1, task_id=1, task_name='Plate'),
                               Request({'type': 'http', 'headers': []}), current_user={'role': 'admin'}, db=db)
        assert db.scalar(text("SELECT print_count_at_service FROM maintenance_logs WHERE printer_id=1")) == 500
        db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) "
                        "VALUES(:id,1,'completed',CURRENT_TIMESTAMP)"), [{'id': 121}, {'id': 122}])
        status, = compute_status(db)
        assert status['total_print_count'] == 502
        assert status['tasks'][0]['prints_since_service'] == 2


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_undated_completion_rolls_back_and_retries_once(native_engine):
    from datetime import timedelta
    from core.db_compat import as_utc_datetime
    from modules.system.routes_maintenance import _printed_since
    from sqlalchemy.orm import Session

    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        c.exec_driver_sql("INSERT INTO printers(id,name) VALUES(1,'A')")
        c.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,started_at,status) VALUES(20,1,'2026-01-01','running')")
    finish = "UPDATE print_jobs SET status='completed' WHERE id=20"
    with native_engine.connect() as c:
        c.exec_driver_sql(finish)
        assert c.exec_driver_sql('SELECT total_print_count FROM printers WHERE id=1').scalar_one() == 1
        c.rollback()
    with native_engine.begin() as c:
        assert c.exec_driver_sql("SELECT status,completed_counted_at FROM print_jobs WHERE id=20").one() == ('running', None)
        c.exec_driver_sql(finish)
        counted_at, ended_at = c.exec_driver_sql('SELECT completed_counted_at,ended_at FROM print_jobs WHERE id=20').one()
        assert ended_at is None
    with native_engine.begin() as c:
        c.exec_driver_sql(finish)
        assert c.exec_driver_sql('SELECT completed_counted_at FROM print_jobs WHERE id=20').scalar_one() == counted_at
        assert c.exec_driver_sql('SELECT total_print_count FROM printers WHERE id=1').scalar_one() == 1
    when = as_utc_datetime(counted_at)
    with Session(native_engine) as db:
        assert _printed_since(db, 1, when - timedelta(microseconds=1)) == (0, 1)
        assert _printed_since(db, 1, when) == (0, 0)


def test_missing_odometer_trigger_stops_bootstrap():
    engine = create_engine('sqlite://')
    try:
        bootstrap_database(engine)
        with engine.begin() as c:
            c.exec_driver_sql('DROP TRIGGER maintenance_filament_update')
        with pytest.raises(MigrationError, match='charge triggers differ'):
            bootstrap_database(engine)
    finally:
        engine.dispose()


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize('start', ['027', '060'])
def test_released_history_upgrades_before_evidence_adoption(native_engine, start, tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    from core.schema.bootstrap import POST027_MIGRATIONS

    # The released 029 source bundle is the 027 producer used by the restore harness.
    frozen = importlib.import_module('core.schema.preserved' + ('029' if start == '027' else '060'))
    runner = Path(frozen.__file__).with_name('runner.py')
    code = """
import runpy, sys
runpy.run_path(sys.argv[1])['prepare_sources']()
from core.schema import bootstrap_database
from sqlalchemy import create_engine
bootstrap_database(create_engine(sys.stdin.read()))
"""
    subprocess.run([sys.executable, '-I', '-c', code, str(runner)], check=True, text=True, cwd=tmp_path, timeout=90,
                   input=native_engine.url.render_as_string(hide_password=False))
    with native_engine.begin() as c:
        old_ids = set(c.exec_driver_sql("SELECT migration_id FROM odin_schema_migrations").scalars())
        assert max(mid.split(":")[1][:3] for mid in old_ids if mid.startswith("python:")) == start
        c.exec_driver_sql("INSERT INTO printers(id,name) VALUES(1,'A'),(2,'B')")
        c.exec_driver_sql("INSERT INTO jobs(id,item_name,printer_id) VALUES(10,'Assigned',1)")
        c.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,started_at) VALUES(20,2,CURRENT_TIMESTAMP)")
        c.exec_driver_sql("INSERT INTO filament_library(id,name,brand) VALUES(1,'Test','Test')")
        c.exec_driver_sql("INSERT INTO spools(id,filament_id) VALUES(1,1)")
        c.exec_driver_sql("INSERT INTO spool_usage(spool_id,job_id,print_job_id,weight_used_g) "
                          "VALUES(1,10,20,40),(1,10,NULL,12)")
    result = bootstrap_database(native_engine)
    expected = {mid for mid, _ in POST027_MIGRATIONS if mid not in old_ids}
    assert set(result['applied']) == expected
    offline = result['applied'].index('python:067-printer-offline-alert')
    assert result['applied'].index('python:061-print-filament-evidence') < offline
    assert result['applied'][offline + 1] == 'python:068-maintenance-intervals'
    with native_engine.connect() as c:
        assert c.exec_driver_sql('SELECT total_filament_g FROM printers ORDER BY id').scalars().all() == [12, 40]
        assert c.exec_driver_sql("SELECT print_job_id,grams FROM print_filament_evidence WHERE kind='usage'").one() == (20, 40)


@pytest.mark.postgresql
def test_charge_trigger_search_path_and_function_identity(pg_engine):
    bootstrap_database(pg_engine)
    with pg_engine.connect() as c:
        c.exec_driver_sql('CREATE SCHEMA charge_shadow')
        c.exec_driver_sql(f'CREATE FUNCTION charge_shadow.{M.FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $$'
                          + M.PG_BODY + '$$')
        c.exec_driver_sql('SET LOCAL search_path = charge_shadow')
        M.validate(c)
        name = 'maintenance_filament_insert'
        c.exec_driver_sql(f'DROP TRIGGER {name} ON public.spool_usage')
        c.exec_driver_sql(M.triggers('postgresql')[name])
        with pytest.raises(MigrationError, match='charge triggers differ'):
            M.validate(c)


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_old_start_only_prints_precede_backdated_service(native_engine, before_068):
    from sqlalchemy.orm import Session
    from starlette.requests import Request
    from modules.system.maintenance_status import compute_status
    from modules.system.routes_maintenance import MaintenanceLogCreate, create_maintenance_log

    with native_engine.begin() as c:
        c.exec_driver_sql("INSERT INTO printers(id,name,is_active) VALUES(1,'A',TRUE)")
        c.exec_driver_sql("INSERT INTO maintenance_tasks(id,name,is_active) VALUES(1,'Plate',TRUE)")
        c.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) "
                       "VALUES(:id,1,'completed','2025-01-01 09:00:00')"), [{'id': n} for n in range(1, 41)])
    bootstrap_database(native_engine)
    with Session(native_engine) as db:
        db.execute(text("UPDATE maintenance_tasks SET interval_print_count=30 WHERE id=1"))
        create_maintenance_log(MaintenanceLogCreate(printer_id=1, task_id=1, task_name='Plate',
                                                    performed_at='2025-01-02'),
                               Request({'type': 'http', 'headers': []}), current_user={'role': 'admin'}, db=db)
        task, = compute_status(db)[0]['tasks']
        assert (task['status'], task['prints_since_service']) == ('ok', 0)
        from core.db_compat import as_utc_datetime
        stamp = db.scalar(text('SELECT completed_counted_at FROM print_jobs WHERE id=1'))
        assert as_utc_datetime(stamp).isoformat() == '2025-01-01T09:00:00+00:00'


@pytest.mark.postgresql
@pytest.mark.parametrize('native_engine', ['postgresql'], indirect=True)
def test_service_readings_in_los_angeles_session(native_engine):
    from sqlalchemy.orm import Session
    from starlette.requests import Request
    from modules.system.routes_maintenance import MaintenanceLogCreate, create_maintenance_log

    bootstrap_database(native_engine)
    with Session(native_engine) as db:
        db.execute(text("SET LOCAL TIME ZONE 'America/Los_Angeles'"))
        for table, column, aware in [('spool_usage', 'used_at', False), ('maintenance_logs', 'performed_at', False),
                                     ('print_jobs', 'completed_counted_at', True)]:
            fields = inspect(db.connection()).get_columns(table)
            assert next(f['type'].timezone for f in fields if f['name'] == column) is aware
        db.execute(text("INSERT INTO printers(id,name) VALUES(1,'A')"))
        db.execute(text("INSERT INTO filament_library(id,brand,name) VALUES(1,'Test','PLA')"))
        db.execute(text("INSERT INTO spools(id,filament_id) VALUES(1,1)"))
        db.execute(text("INSERT INTO print_jobs(printer_id,status,started_at,ended_at) VALUES "
                        "(1,'completed','2025-01-01 08:00-08','2025-01-01 09:00-08'),"
                        "(1,'completed','2025-01-01 09:00-08','2025-01-01 10:00-08')"))
        db.execute(text("INSERT INTO spool_usage(spool_id,weight_used_g,used_at,charged_printer_id) VALUES "
                        "(1,4,'2025-01-01 17:00',1),(1,6,'2025-01-01 18:00',1)"))
        def log_service():
            create_maintenance_log(MaintenanceLogCreate(printer_id=1, task_name='Plate',
                                                        performed_at='2025-01-01T09:00:00-08:00'),
                                   Request({'type': 'http', 'headers': []}), current_user={'role': 'admin'}, db=db)
            return db.execute(text('SELECT print_count_at_service,filament_g_at_service FROM maintenance_logs '
                                   'ORDER BY id DESC LIMIT 1')).one()

        assert log_service() == (1, 4)
        db.execute(text("SET LOCAL TIME ZONE 'America/Los_Angeles'"))
        db.execute(text("UPDATE spool_usage SET weight_used_g=5 WHERE weight_used_g=4"))
        assert db.scalar(text("SELECT filament_g_at_service FROM maintenance_logs")) == 5
        db.execute(text("DELETE FROM spools WHERE id=1"))
        assert log_service() == (1, None)


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
def test_backdated_service_without_a_usable_legacy_print_date(native_engine, before_068):
    from sqlalchemy.orm import Session
    from starlette.requests import Request
    from modules.system.routes_maintenance import MaintenanceLogCreate, create_maintenance_log

    with native_engine.begin() as c:
        c.exec_driver_sql("INSERT INTO printers(id,name) VALUES(1,'A')")
        # A blank legacy value satisfies SQLite's NOT NULL start column.
        c.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,status,started_at,created_at) VALUES "
                          "(1,1,'completed','','2025-01-01T00:00:00'),(2,1,'completed','',NULL)")
    bootstrap_database(native_engine)
    with Session(native_engine) as db:
        assert db.execute(text('SELECT completed_counted_at FROM print_jobs ORDER BY id')).scalars().all() == [
            '2025-01-01 00:00:00.000000', None]
        db.execute(text("UPDATE print_jobs SET status='completed' WHERE id=2"))
        assert db.scalar(text("SELECT total_print_count FROM printers WHERE id=1")) == 2
        create_maintenance_log(MaintenanceLogCreate(printer_id=1, task_name='Plate', performed_at='2025-01-02'),
                               Request({'type': 'http', 'headers': []}), current_user={'role': 'admin'}, db=db)
        assert db.scalar(text('SELECT print_count_at_service FROM maintenance_logs')) is None
