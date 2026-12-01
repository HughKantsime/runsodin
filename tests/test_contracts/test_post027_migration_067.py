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
