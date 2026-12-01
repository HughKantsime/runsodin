"""A 066 database gains service intervals without inventing old service readings."""
import importlib

import pytest
from sqlalchemy import create_engine, inspect, text

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

M = importlib.import_module('core.schema.migrations.067_maintenance_intervals')


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_backfill_by_printer_and_service_baselines(native_engine):
    fresh = bootstrap_database(native_engine)
    with native_engine.begin() as c:
        dialect = c.dialect.name
        for name in M.triggers(dialect):
            c.exec_driver_sql('DROP TRIGGER ' + name + (' ON spool_usage' if dialect == 'postgresql' else ''))
        if dialect == 'postgresql':
            c.exec_driver_sql(f'DROP FUNCTION public.{M.FUNCTION}()')
        for table, columns in M.COLUMNS.items():
            for name in columns:
                c.exec_driver_sql(f'ALTER TABLE {table} DROP COLUMN {name}')
        c.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': M.MIGRATION_ID})
        c.exec_driver_sql("INSERT INTO printers(id,name) VALUES(1,'A'),(2,'B')")
        c.exec_driver_sql("INSERT INTO jobs(id,item_name,printer_id) VALUES(10,'Assigned',1),(11,'Queued',NULL)")
        c.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,job_name,started_at) VALUES(20,2,'Physical',CURRENT_TIMESTAMP)")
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
        assert c.exec_driver_sql('SELECT interval_days,interval_print_count,interval_filament_g FROM maintenance_tasks').one() == (10, None, None)
        assert c.exec_driver_sql('SELECT print_hours_at_service,print_count_at_service,filament_g_at_service FROM maintenance_logs').one() == (35, None, None)
        c.exec_driver_sql('UPDATE jobs SET printer_id=2 WHERE id=10')
        c.exec_driver_sql('DELETE FROM spool_usage WHERE job_id=10 AND print_job_id IS NULL')
        assert c.exec_driver_sql('SELECT total_filament_g FROM printers ORDER BY id').scalars().all() == [0, 9.5]
    assert bootstrap_database(native_engine)['applied'] == []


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
    assert result['applied'].index('python:061-print-filament-evidence') < result['applied'].index(M.MIGRATION_ID)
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
