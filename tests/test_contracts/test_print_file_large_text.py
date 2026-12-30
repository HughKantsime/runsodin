"""Exercise large inline geometry through the real routes and database statements."""
import ast
import asyncio
import json
import os
import re
import sqlite3
from contextlib import closing
from importlib import import_module
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from core import app_maintenance, db as database
from core.dependencies import get_current_user
from core.observed_jobs import _match_library_name
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from modules.jobs.print_failure import _history
from modules.system import backup_service
from modules.models_library import plate_cache, upload_storage
from modules.models_library.routes import models_crud, print_file_names, print_file_plates, print_files
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import _principal
from tests.test_contracts.test_observed_print_name_match import add_file, both, review_db
from tests.test_contracts.test_plate_cache_routes import mark_controlled

VIEWER = _principal(4)
DIGEST = 'ab' * 32
MIB = 1024 ** 2
KEYS = set("""id org_id original_filename model_id filename printer_model print_time_seconds
    total_weight_grams project_name job_id file_hash created_by layer_count supports_used bed_type
    thumbnail_b64 filament_weight_grams storage_bytes blob_state compatibility_facts_json
    nozzle_diameter layer_height uploaded_at bed_x_mm bed_y_mm compatible_api_types plate_count
    filaments print_time_formatted display_name target_printer_id""".split())


@pytest.fixture
def app(review_db):
    api = FastAPI()
    api.include_router(print_files.router)
    api.include_router(print_file_plates.router)
    api.include_router(models_crud.router)
    api.dependency_overrides[database.get_db] = lambda: review_db
    api.dependency_overrides[get_current_user] = lambda: VIEWER
    return api


@pytest.fixture
def statements(native_engine):
    seen = []

    def record(conn, cursor, statement, params, context, many):
        seen.append((statement, params))

    event.listen(native_engine, 'before_cursor_execute', record)
    try:
        yield seen
    finally:
        event.remove(native_engine, 'before_cursor_execute', record)


@both
def test_metadata_and_mesh(app, review_db):
    geometry = {'vertices': [0, 0, 0, 1, 0, 0, 0, 1, 0], 'faces': [0, 1, 2]}
    mesh = json.dumps(geometry).ljust(MIB)
    review_db.execute(text("""INSERT INTO print_files(id,filename,org_id,mesh_data,thumbnail_b64,uploaded_at)
        VALUES(:id,'gear.3mf',:org,:mesh,'picture','2030-01-01')"""),
        [dict(id=i, org=2 if i == 41 else 1, mesh=mesh) for i in range(21, 42)])
    review_db.commit()
    with TestClient(app) as client:
        assert client.get('/print-files/21/mesh').json() == geometry
        assert client.get('/print-files/41/mesh').status_code == 404
        listing = client.get('/print-files')
        detail = client.get('/print-files/21').json()
    assert len(listing.content) < MIB
    rows = listing.json()
    assert [r['id'] for r in rows] == list(range(40, 20, -1))
    assert all(set(row) == KEYS | {'job_name', 'job_status'} for row in rows)
    assert set(detail) == KEYS and detail['thumbnail_b64'] == 'picture'
    assert rows[-1] == dict(detail, job_name=None, job_status=None)


@both
def test_metadata_statements(app, review_db, statements, old_entry):
    db = review_db
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES(31,'Gear',1)"))
    add_file(db, 21, 'gear.3mf', model=31)
    add_file(db, 22, 'wheel.3mf')
    db.execute(text("UPDATE print_files SET file_hash=:digest WHERE id=21"), dict(digest=DIGEST))
    db.commit()
    statements.clear()
    with TestClient(app) as client:
        assert client.get('/print-files').status_code == 200
        assert client.get('/print-files/21').status_code == 200
        assert client.get('/models/31/variants').json()['variants']
        assert client.get('/print-files/21/plates/1/thumbnail').status_code == 404
    print_file_names.rename_print_file(22, print_file_names.PrintFileRename(original_filename='new.3mf'),
                                       _principal(3, 'admin'), db)
    assert upload_storage._visible_upload_duplicate(db, DIGEST, VIEWER)['existing_file_id'] == 21
    assert not [sql for sql, _ in statements if 'mesh_data' in sql.lower()]


@pytest.fixture
def old_entry(tmp_path, monkeypatch):
    monkeypatch.setattr(plate_cache, 'cache_root', lambda: tmp_path)
    entry = plate_cache.entry_dir(DIGEST)
    entry.mkdir(parents=True)
    os.utime(entry, (1, 1))
    return entry


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
def test_lookup_plans(app, review_db, statements, old_entry):
    db = review_db
    with TestClient(app) as client:
        assert client.get('/print-files').status_code == 200
    plate_cache.sweep(db)
    upload_storage._visible_upload_duplicate(db, DIGEST, VIEWER)
    upload_storage._owned_queue_file(db, DIGEST, VIEWER, '.3mf')
    _history(db, [1], VIEWER)
    checks = [
        ('ORDER BY uploaded_at DESC,id DESC', 'ix_print_files_uploaded'),
        ('blob_state = \'present\' LIMIT 1', 'ix_print_files_hash_links'),
        ('SELECT id FROM print_files WHERE file_hash=', 'ix_print_files_hash_links'),
        ('AND f.created_by=', 'ix_print_files_hash_links'),
        ('a.print_job_id=p.id', 'ix_print_archives_print_job'),
    ]
    for marker, index in checks:
        sql, params = next((s, p) for s, p in statements if marker in s)
        plan = [r[3] for r in db.connection().exec_driver_sql('EXPLAIN QUERY PLAN ' + sql, params)]
        matches = [step for step in plan if index in step]
        if index == 'ix_print_files_uploaded':
            assert any('COVERING INDEX' in step for step in matches), plan
        else:
            expected = 2 if index == 'ix_print_archives_print_job' else 1
            assert sum(step.startswith('SEARCH ') for step in matches) == expected, plan


@both
def test_hash_matches_are_exact(review_db, old_entry, tmp_path):
    db = review_db
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES(31,'Gear',1)"))
    for i, digest in enumerate([DIGEST.upper(), ' ' + DIGEST + ' ', None, DIGEST], 21):
        path = tmp_path / f'{i}.3mf'
        path.touch()
        db.execute(text("""INSERT INTO print_files(id,filename,file_hash,model_id,created_by,org_id,stored_path)
                           VALUES(:id,'gear.3mf',:digest,31,4,1,:path)"""), dict(id=i, digest=digest, path=str(path)))
        if i < 24:
            assert upload_storage._visible_upload_duplicate(db, DIGEST, VIEWER) is None
            assert upload_storage._owned_queue_file(db, DIGEST, VIEWER, '.3mf') is None
        if i == 23:
            assert plate_cache.sweep(db) == 1
            old_entry.mkdir()
            os.utime(old_entry, (1, 1))
    assert upload_storage._visible_upload_duplicate(db, DIGEST, VIEWER)['existing_file_id'] == 24
    assert upload_storage._owned_queue_file(db, DIGEST, VIEWER, '.3mf')['id'] == 24
    assert plate_cache.sweep(db) == 0 and old_entry.is_dir()


@both
def test_sweep_sees_a_file_uploaded_during_the_pass(review_db, native_engine, old_entry):
    later = 'ff' * 32
    entry = plate_cache.entry_dir(later)
    entry.mkdir(parents=True)
    os.utime(entry, (1, 1))
    looked_up = []

    def upload(conn, cursor, sql, params, context, many):
        if 'SELECT 1 FROM print_files' in sql and not looked_up:
            looked_up.append(sql)
            with native_engine.begin() as other:
                other.execute(text("INSERT INTO print_files(id,filename,file_hash,blob_state) "
                                   "VALUES(41,'back.3mf',:hash,'present')"), dict(hash=later))

    review_db.commit()
    event.listen(native_engine, 'after_cursor_execute', upload)
    try:
        assert plate_cache.sweep(review_db) == 1
    finally:
        event.remove(native_engine, 'after_cursor_execute', upload)
    assert looked_up and entry.is_dir() and not old_entry.exists()


@both
def test_cleanup_releases_writer_and_loop(app, native_engine, old_entry, monkeypatch, caplog):
    with native_engine.begin() as db:
        db.exec_driver_sql("INSERT INTO login_attempts(ip,username,attempted_at) VALUES('local','old',0)")
        db.exec_driver_sql("INSERT INTO active_sessions(user_id,token_jti,created_at) VALUES(1,'old','2000-01-01')")
        db.exec_driver_sql("INSERT INTO token_blacklist(jti,expires_at) VALUES('old','2000-01-01')")
        db.exec_driver_sql("INSERT INTO quiet_hours_digest_sends(user_id,scope_key,window_ended_at) VALUES(1,'system','2000-01-01')")
    monkeypatch.setattr(database, 'SessionLocal', sessionmaker(native_engine))
    monkeypatch.setattr(app_maintenance.asyncio, 'sleep', AsyncMock(side_effect=[None, asyncio.CancelledError]))

    async def run():
        loop = asyncio.get_running_loop()
        entered, release = asyncio.Event(), Event()
        threads = []
        main = get_ident()

        def pause(conn, cursor, sql, params, context, many):
            if 'SELECT 1 FROM print_files' in sql and 'file_hash' in sql:
                threads.append(get_ident())
                loop.call_soon_threadsafe(entered.set)
                if get_ident() != main:
                    if not release.wait(10):
                        raise TimeoutError('cleanup blocked the event loop')
                raise RuntimeError('sweep lookup failed')

        event.listen(native_engine, 'before_cursor_execute', pause)
        task = asyncio.create_task(app_maintenance._periodic_cleanup())
        try:
            await asyncio.wait_for(entered.wait(), 5)
            assert threads[0] != main
            with native_engine.begin() as other:
                if other.dialect.name == 'sqlite':
                    other.exec_driver_sql('PRAGMA busy_timeout=0')
                else:
                    other.exec_driver_sql("SET LOCAL lock_timeout='100ms'")
                for table in ('login_attempts', 'active_sessions', 'token_blacklist'):
                    assert not other.exec_driver_sql('SELECT 1 FROM ' + table).first()
                other.exec_driver_sql("INSERT INTO print_files(id,filename) VALUES(21,'wheel.3mf')")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await asyncio.wait_for(client.get('/print-files/21'), 3)
                assert response.status_code == 200 and not task.done()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            event.remove(native_engine, 'before_cursor_execute', pause)

    asyncio.run(run())
    assert 'Plate cache sweep failed' in caplog.text and 'sweep lookup failed' in caplog.text
    with native_engine.connect() as db:
        assert not db.exec_driver_sql('SELECT 1 FROM quiet_hours_digest_sends').first()


@both
def test_cleanup_cancellation(native_engine, review_db, monkeypatch):
    monkeypatch.setattr(database, 'SessionLocal', sessionmaker(native_engine))
    monkeypatch.setattr(app_maintenance.asyncio, 'sleep', AsyncMock(side_effect=[None, asyncio.CancelledError]))

    async def run():
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        finished = Event()

        def wait_for_stop(db, *, stop):
            loop.call_soon_threadsafe(entered.set)
            if stop.wait(5):
                finished.set()

        monkeypatch.setattr(plate_cache, 'sweep', wait_for_stop)
        task = asyncio.create_task(app_maintenance._periodic_cleanup())
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        assert await asyncio.to_thread(finished.wait, 2)

    asyncio.run(run())


def file_locks():
    # Exercise the six actual lock literals, including both timelapse branches.
    root = Path(__file__).resolve().parents[2] / 'backend/modules'
    for source in ('models_library/routes/print_files.py', 'archives/timelapse_capture.py',
                   'models_library/plate_backfill.py', 'models_library/file_management.py',
                   'orders/outside_qualification.py'):
        for node in ast.walk(ast.parse((root / source).read_text())):
            if isinstance(node, ast.Constant) and re.match(r'UPDATE print_files SET (\w+)=\1 WHERE ', str(node.value)):
                yield node.value


@both
def test_file_locks(review_db, native_engine):
    db = review_db
    params = dict(id=11, fid=11, jid=13, model=12, hash=DIGEST, owner=1)
    db.execute(text("UPDATE print_files SET mesh_data=:mesh,job_id=13,file_hash=:hash WHERE id=11"),
               dict(mesh='x' * MIB, hash=DIGEST))
    db.commit()
    locks = list(file_locks())
    assert len(locks) == 6
    if native_engine.dialect.name == 'sqlite':
        wal = Path(native_engine.url.database + '-wal')
        with closing(sqlite3.connect(native_engine.url.database)) as writer:
            assert not writer.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='print_files'").fetchall()
            assert writer.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
            for lock in locks:
                assert writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] == 0
                assert writer.execute(lock, params).rowcount == 1
                writer.commit()
                assert wal.stat().st_size < 100_000
    else:
        with native_engine.connect() as writer:
            assert not writer.exec_driver_sql("SELECT tgname FROM pg_trigger WHERE tgrelid='print_files'::regclass AND NOT tgisinternal").all()
            for lock in locks:
                assert writer.execute(text(lock), params).rowcount == 1
                with native_engine.connect() as other:
                    other.exec_driver_sql("SET LOCAL lock_timeout='100ms'")
                    with pytest.raises(OperationalError) as error:
                        other.exec_driver_sql("UPDATE print_files SET filename='other' WHERE id=11")
                    assert error.value.orig.sqlstate == '55P03'
                writer.rollback()


@both
def test_name_candidates(review_db, caplog):
    db = review_db

    def match(expected):
        db.execute(text('UPDATE jobs SET name_matched_file_id=NULL WHERE id=13'))
        _match_library_name(db, 13, 1, 'Gear', None)
        assert db.execute(text('SELECT name_matched_file_id FROM jobs WHERE id=13')).scalar() == expected

    add_file(db, 21, 'Gear.3mf', org=2)
    match(None)
    add_file(db, 22, 'Gear.3mf', org=None)
    match(22)
    add_file(db, 23, 'gear.3mf')
    match(None)
    mark_controlled(SimpleNamespace(db=db), 22)
    match(23)
    for i in range(100, 600):
        add_file(db, i, f'Gear {i}.3mf')
    caplog.clear()
    match(None)
    assert 'Skipped library name match for job 13: 501 candidates' in caplog.text


@both
def test_library_list_indexes(native_engine):
    migration = import_module('core.schema.migrations.122_library_list_indexes')
    mid = 'python:122-library-list-indexes'
    assert bootstrap_database(native_engine)['applied'][-4:] == ['python:121-file-print-record', mid, 'python:123-archive-deleted', 'orm-baseline:1']
    with native_engine.begin() as db:
        for table, name, expected in (
            ('print_files', 'ix_print_files_uploaded', ['uploaded_at', 'job_id', 'org_id']),
            ('print_archives', 'ix_print_archives_print_job', ['print_job_id']),
        ):
            indexes = inspect(db).get_indexes(table)
            assert next(index['column_names'] for index in indexes if index['name'] == name) == expected
            db.exec_driver_sql('DROP INDEX ' + name)
        db.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), dict(id=mid))
    assert bootstrap_database(native_engine)['applied'] == [mid]
    with native_engine.begin() as db:
        migration.apply(db)
        migration.validate(db)
    assert bootstrap_database(native_engine)['applied'] == []
    with native_engine.begin() as db:
        db.exec_driver_sql('DROP INDEX ix_print_files_uploaded')
        db.exec_driver_sql('CREATE INDEX ix_print_files_uploaded ON print_files (org_id)')
    with pytest.raises(MigrationError, match='ix_print_files_uploaded'):
        bootstrap_database(native_engine)


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
def test_backup_needs_recorded_library_indexes(native_engine):
    bootstrap_database(native_engine)
    path = Path(native_engine.url.database)
    backup_service.validate_database(path)
    with native_engine.begin() as db:
        db.exec_driver_sql('DROP INDEX ix_print_archives_print_job')
    with pytest.raises(backup_service.BackupValidationError, match='library index'):
        backup_service.validate_database(path)
