"""Only names derived from restricted files on the first attempt are repaired."""
import json
from importlib import import_module
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from core.audit_integrity import verify
from core.schema import bootstrap_database
from tests.test_contracts.test_observed_print_name_match import add_file, both, native_engine, pg_engine, review_db
from tests.test_contracts.test_plate_cache_routes import mark_controlled

MIGRATION_ID = 'python:117-restricted-print-names'
repair = import_module('core.schema.migrations.117_restricted_print_names').apply


def record(db, job, name, *attempts):
    db.execute(text("INSERT INTO jobs(id,item_name,status) VALUES(:job,:name,'completed')"),
               dict(job=job, name=name))
    db.execute(text("INSERT INTO print_jobs(printer_id,scheduled_job_id,job_name,status,started_at) "
                    "VALUES(9,:job,:name,'completed','2000-01-01')"),
               [dict(job=job, name=attempt) for attempt in attempts])


def check_repairs(db, expected, repaired):
    repair(db.connection())
    repair(db.connection())
    assert dict(db.execute(text('SELECT id,item_name FROM jobs WHERE id>=31')).all()) == expected
    rows = db.execute(text("SELECT entity_type,entity_id,details FROM audit_logs "
                           "WHERE action='job.restricted_name_removed' ORDER BY entity_id")).all()
    assert [(kind, job, json.loads(details) if isinstance(details, str) else details)
            for kind, job, details in rows] == [('job', job, {'job_id': job}) for job in repaired]


@both
@pytest.mark.parametrize('stored', ['Bracket', 'Part'])
def test_later_attempt_cannot_replace_original_or_operator_name(review_db, stored):
    db = review_db
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES(20,'Bracket',1),(21,:name,1)"), {'name': stored})
    add_file(db, 21, 'first.3mf', model=20)
    add_file(db, 22, 'second.3mf', model=21)
    mark_controlled(SimpleNamespace(db=db), 22)
    record(db, 31, 'Bracket', 'first.3mf', 'second.3mf')
    if stored == 'Part':
        db.execute(text("UPDATE jobs SET item_name='Part' WHERE id=31"))
    check_repairs(db, {31: stored}, [])


@both
@pytest.mark.parametrize('entity', ['model', 'print_file'])
def test_audited_earlier_name(review_db, entity):
    db = review_db
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES(20,'Part',1)"))
    add_file(db, 21, 'first.3mf', original='parts/Part.gcode.3mf' if entity == 'print_file' else None,
             model=20 if entity == 'model' else None)
    mark_controlled(SimpleNamespace(db=db), 21)
    record(db, 31, 'Part', 'first.3mf')
    if entity == 'model':
        db.execute(text("UPDATE models SET name='Part v2' WHERE id=20"))
        identifier, before, after = 20, 'Part', 'Part v2'
    else:
        db.execute(text("UPDATE print_files SET original_filename='Part v2.3mf' WHERE id=21"))
        identifier, before, after = 21, 'parts/Part.gcode.3mf', 'Part v2.3mf'
    # A display alias is not necessarily a name human_name could have stored.
    older = 'Assembly/Bracket' if entity == 'model' else 'Bracket.3mf.gcode'
    db.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id,details) "
                    "VALUES(:action,:entity,:id,:details)"), [
        dict(action=entity + '.renamed', entity=entity, id=identifier,
             details=json.dumps({'before': old, 'after': new}))
        for old, new in ((older, before), (before, after))])
    record(db, 32, 'Bracket', 'first.3mf')
    check_repairs(db, {31: 'first', 32: 'Bracket'}, [31])


@both
def test_duplicate_added_after_print_and_unrestricted_single_match(review_db):
    db = review_db
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES(20,'Part',1),(21,'Bracket',1)"))
    add_file(db, 21, 'first.3mf', model=20)
    mark_controlled(SimpleNamespace(db=db), 21)
    record(db, 31, 'Part', 'first.3mf')
    add_file(db, 22, 'first.3mf', model=21)
    add_file(db, 23, 'public.3mf', model=21)
    record(db, 32, 'Bracket', 'public.3mf')
    check_repairs(db, {31: 'first', 32: 'Bracket'}, [31])


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
def test_truncated_model_name(review_db):
    # SQLite permits legacy model names longer than VARCHAR(200).
    db = review_db
    name = 'P' * 230
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES(20,:name,1)"), {'name': name})
    add_file(db, 21, 'first.3mf', model=20)
    mark_controlled(SimpleNamespace(db=db), 21)
    record(db, 31, name[:200], 'first.3mf')
    check_repairs(db, {31: 'first'}, [31])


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
        expected = ['secret', 'Operator title', 'Part', 'Part', 'gear', 'Part', 'Part', 'secret', 'second']
        assert connection.execute(names).scalars().all() == expected
        assert connection.execute(text('SELECT name_matched_file_id FROM jobs WHERE id=31')).scalar_one() == 22
        assert result['applied'] == [MIGRATION_ID]
        repair(connection)
        assert connection.execute(names).scalars().all() == expected
        assert verify(connection)['ok']
    assert bootstrap_database(native_engine)['applied'] == []
    rows = db.execute(text("SELECT entity_type,entity_id,details FROM audit_logs "
                           "WHERE action='job.restricted_name_removed' ORDER BY entity_id")).all()
    assert [(kind, job, json.loads(details) if isinstance(details, str) else details)
            for kind, job, details in rows] == [('job', job, {'job_id': job}) for job in (31, 35, 38, 39)]
