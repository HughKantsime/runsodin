"""Put back a SQLite backup taken before a recording's original was released."""
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_timelapse_archive_playback import (
    activated, archive, base_encoder, copied, edit, encoder, frame_writer, native_engine, owned_postgres,
    owned_runtime, pg_engine, prepared_source, restrict, review_db, saved, unconfigured,
)

# The backup call exists only in SQLite.
pytestmark = pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)


@pytest.mark.parametrize('stage', ['released', 'returned', 'cleaned', 'removed_then_cleaned'])
def test_restore_pre_release_database(archive, copied, edit, stage):
    import sqlite3
    from contextlib import closing
    from modules.archives.timelapse_original import bring_back
    worker, _, engine, root, tid, nonce, client, headers = archive
    video, copy = copied
    data = video.read_bytes()
    with closing(sqlite3.connect(':memory:')) as backup:
        if stage == 'removed_then_cleaned':
            worker.run_once(engine, root)
        with engine.connect() as db:
            db.connection.driver_connection.backup(backup)
        if stage != 'removed_then_cleaned':
            worker.run_once(engine, root)
        if stage == 'returned':
            bring_back(engine, root, tid, edit[-1], nonce)
            worker.run_once(engine, root)
        if stage.endswith('cleaned'):
            restrict(engine, tid)
            worker.run_once(engine, root)
            worker.run_once(engine, root)
            assert not copy.exists()
        with engine.begin() as db:
            backup.backup(db.connection.driver_connection)
            worker.journal.after_restore(db)
            assert db.scalar(text("SELECT published_ctime_ns FROM timelapse_publications WHERE kind='encode'")) != video.stat().st_ctime_ns
    with Session(engine) as db:
        status = worker.status(db, root)
        assert status['failed'] == 0 and status['checking'] == 1 and not status['reasons']
    worker.run_once(engine, root)
    row = saved(archive)
    assert row['original'] == ('removed' if stage == 'released' else 'present')
    assert not row['reason'] and bool(row['verified_at']) == (not stage.endswith('cleaned'))
    with engine.connect() as db:
        assert db.scalar(text("SELECT published_ctime_ns FROM timelapse_publications WHERE kind='encode'")) == video.stat().st_ctime_ns
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).content == data
