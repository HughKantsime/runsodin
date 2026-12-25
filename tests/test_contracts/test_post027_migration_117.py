"""Only history names derived from a single restricted file are repaired."""
import json
from importlib import import_module
from types import SimpleNamespace

from sqlalchemy import text

from core.audit_integrity import verify
from core.schema import bootstrap_database
from tests.test_contracts.test_observed_print_name_match import add_file, both, native_engine, pg_engine, review_db
from tests.test_contracts.test_plate_cache_routes import mark_controlled

MIGRATION_ID = 'python:117-restricted-print-names'


@both
def test_repair_and_repeat(review_db, native_engine):
    db = review_db
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES(20,'Part',1)"))
    add_file(db, 21, 'secret.3mf', model=20)
    mark_controlled(SimpleNamespace(db=db), 21)
    add_file(db, 22, 'public.3mf', model=20)
    add_file(db, 23, 'other.3mf', original='secret.3mf', org=2)
    # A later attempt on job 31 has a derived name equal to the first repair.
    # Replaying the repair must not pick it up. Job 39 exercises that file alone.
    add_file(db, 24, 'second.3mf', original='secret.gcode')
    db.execute(text("UPDATE print_files SET stored_path='/library/21' WHERE id=24"))
    db.execute(text("INSERT INTO jobs(id,item_name,status,name_matched_file_id) VALUES "
                    "(31,'Part','completed',22),(32,'Operator title','completed',NULL),"
                    "(33,'Part','completed',NULL),(34,'Part','completed',NULL),"
                    "(35,'Class Gear','completed',NULL),(36,'Part','completed',NULL),"
                    "(37,'Part','completed',NULL),(38,'Part','completed',NULL),"
                    "(39,'secret','completed',NULL)"))
    db.execute(text('UPDATE jobs SET print_file_id=21 WHERE id=33'))
    db.execute(text('UPDATE jobs SET model_id=20 WHERE id=34'))
    db.execute(text('UPDATE print_files SET job_id=36 WHERE id=22'))
    db.execute(text("INSERT INTO print_jobs(printer_id,scheduled_job_id,job_name,filename,status,started_at) "
                    "VALUES(9,:job,:name,:filename,'completed','2000-01-01')"), [
        dict(job=job, name=name, filename=filename) for job, name, filename in (
            (31, 'secret.3mf', None), (32, 'secret.3mf', None), (33, 'secret.3mf', None),
            (34, 'secret.3mf', None), (35, None, 'gear.3mf'), (36, 'secret.3mf', None),
            (37, 'public.3mf', None), (38, 'secret.3mf', 'public.3mf'),
            (31, 'second.3mf', None), (39, 'second.3mf', None))])
    db.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': MIGRATION_ID})
    db.commit()

    result = bootstrap_database(native_engine)
    with native_engine.begin() as connection:
        names = text('SELECT item_name FROM jobs WHERE id BETWEEN 31 AND 39 ORDER BY id')
        expected = ['secret', 'Operator title', 'Part', 'Part', 'gear', 'Part', 'Part', 'Part', 'second']
        assert connection.execute(names).scalars().all() == expected
        assert connection.execute(text('SELECT name_matched_file_id FROM jobs WHERE id=31')).scalar_one() == 22
        assert result['applied'] == [MIGRATION_ID]
        import_module('core.schema.migrations.117_restricted_print_names').apply(connection)
        assert connection.execute(names).scalars().all() == expected
        assert verify(connection)['ok']
    assert bootstrap_database(native_engine)['applied'] == []
    rows = db.execute(text("SELECT entity_type,entity_id,details FROM audit_logs "
                           "WHERE action='job.restricted_name_removed' ORDER BY entity_id")).all()
    assert [(kind, job, json.loads(details) if isinstance(details, str) else details)
            for kind, job, details in rows] == [('job', job, {'job_id': job}) for job in (31, 35, 39)]
