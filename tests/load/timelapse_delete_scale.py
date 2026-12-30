"""Opt in with python -m pytest tests/load/timelapse_delete_scale.py -s.

Each row measures one operation, excluding preparation of the test data.
RSS is the process high-water mark through that row. Run a single node for
an independent peak. Set ODIN_SCALE_BUILD_ONLY=1 for capture alone in case A.
SQL counts cursor executions and actual fetched rows.
"""
import json
import os
from pathlib import Path
import resource
import signal
import sys
from time import perf_counter
from traceback import walk_tb

import pytest
from fastapi import HTTPException
from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError

# Use the contract import setup and override tests/conftest's live restart.
from tests.test_contracts.conftest import _clear_rate_limits
from tests.test_contracts.test_education_classes_migration import native_engine
from tests.test_contracts.test_post027_migration_033_postgres import owned_postgres_engine
from tests.test_contracts.test_timelapse_archive_playback import video_codec
from tests.test_contracts.test_timelapse_frame_cleanup import (
    credential, frame_writer, review_db, setting, state,
)
from core.sender_process_group import GroupRetirement
from core.timelapse_manifest import ManifestUnavailable
from core.timelapse_media_errors import NoCompletedReceiptYet, RetirementUnavailable
from core.timelapse_media_lock import MediaGuardUnavailable
from core.timelapse_publication_schema import facts, publications
from core.timelapse_request_budget import VerificationBudget
from core.timelapse_staging_fs import StagingFilesystemUnavailable
from modules.archives import (
    timelapse_encode as encode, timelapse_frame_cleanup as cleanup,
    timelapse_lifetime_action as action, timelapse_posters,
)
from modules.archives.timelapse_media_provider import TimelapseMediaService


@pytest.fixture
def pg_engine():
    yield from owned_postgres_engine(size='2g')


@pytest.fixture(scope='module')
def report():
    rows = []
    yield rows
    if rows:
        print('\n' + ' | '.join(rows[0]))
        for row in rows:
            print(' | '.join(map(str, row.values())))
        if path := os.getenv('ODIN_SCALE_REPORT'):
            Path(path).write_text(json.dumps(rows, indent=2) + '\n')


class SyntheticGroup:
    # The single-recording encoder fixture queries .one() across all encodes.
    # Use the archive fixture's codec for the same transport with many jobs.
    def __init__(self, *args, **kwargs):
        self._media_capability = kwargs['media']

    def retire(self):
        return GroupRetirement(True, 'synthetic codec', channels_closed=True, media_copies_closed=True)


class CountingCursor:
    """Observe fetches without consuming, buffering or replaying a result."""
    def __init__(self, cursor, counts):
        self.cursor = cursor
        self.counts = counts

    def __getattr__(self, name):
        return getattr(self.cursor, name)

    def fetchone(self):
        row = self.cursor.fetchone()
        self.counts['rows'] += int(row is not None)
        return row

    def fetchmany(self, *args):
        rows = self.cursor.fetchmany(*args)
        self.counts['rows'] += len(rows)
        return rows

    def fetchall(self):
        rows = self.cursor.fetchall()
        self.counts['rows'] += len(rows)
        return rows


class TimeLimit(BaseException):
    """Escape the capture and cleanup paths that catch Exception."""


def stop(signum, frame):
    raise TimeLimit()


def location(error):
    sites = []
    for frame, line in walk_tb(error.__traceback__):
        code = frame.f_code
        if '/backend/' in code.co_filename:
            sites.append(f'{Path(code.co_filename).name}:{line}')
    if error.__context__ and getattr(error.__context__, 'reason', None) == getattr(error, 'reason', None):
        return location(error.__context__) + ' > ' + ' > '.join(sites[-2:])
    return ' > '.join(sites[-4:])


def delete(engine, root, tid, nonce, evidence):
    provider = TimelapseMediaService()
    budget = VerificationBudget()
    try:
        provider.sealed_lifetime_receipt(engine, evidence, operation_id=nonce, original_id=tid)
        return
    except NoCompletedReceiptYet:
        pass
    with Session(engine) as admission:
        provider.authorize_retirement(admission, evidence, tid, nonce)
    provider.prepare_request_lifetime_retirement(engine, root, tid, evidence, expected_nonce=nonce, budget=budget)
    provider.retire_sealed_lifetime(engine, root, tid, evidence, expected_nonce=nonce, budget=budget)
    provider.sealed_lifetime_receipt(engine, evidence, operation_id=nonce, original_id=tid)


def recording(writer, db, job, frames, row):
    if job != 444:
        db.execute(text("INSERT INTO jobs(id,item_name,printer_id,print_file_id,charged_to_org_id,status) "
                        "VALUES(:job,'Scale probe',77,111,1,'printing')"), {'job': job})
        db.commit()
    ticket = writer.get_or_create_timelapse(db, 77, job, return_ticket=True)
    for _ in range(frames):
        if not writer.capture_frame(77, ticket.timelapse_id, nonce=ticket.nonce, job_id=job):
            pytest.skip(f"Capture refused after {row['built']} frames")
        row['built'] += 1
    db.execute(text("UPDATE jobs SET status='completed' WHERE id=:job"), {'job': job})
    db.commit()
    return ticket


def publish(writer, ticket):
    return writer.encode_timelapse(ticket.timelapse_id, printer_id=77, nonce=ticket.nonce, job_id=ticket.job_id)


def media(db, ticket):
    result = db.execute(text('SELECT status,frame_count,ownership_operation_id,filename '
                             'FROM timelapses WHERE id=:id'), {'id': ticket.timelapse_id}).one()
    db.rollback()
    return result


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)],
                         indirect=True)
@pytest.mark.parametrize('case,frames,history', [
    *(('A', n, 0) for n in (100, 1000, 2300, 2400, 3500)),
    ('B', 100, 16000), ('B', 100, 17000), ('B', 100, 50000),
    ('C', 0, 17000), ('D', 3500, 0),
])
def test_scale(case, frames, history, frame_writer, review_db, monkeypatch, report):
    writer, _, root, _ = frame_writer
    db = review_db
    if case == 'A':  # ODIN_SCALE_FRAMES measures a size between the listed ones.
        frames = int(os.environ.get('ODIN_SCALE_FRAMES', frames))
    engine = db.get_bind()
    monkeypatch.setattr(timelapse_posters, 'DIRECTORY', root.parent / 'posters')
    monkeypatch.setattr(encode, 'OwnedSenderGroup', SyntheticGroup)
    monkeypatch.setattr(encode, 'complete_media_transport', video_codec(b'synthetic MP4'))
    row = dict(db=engine.dialect.name, case=case, F=frames, H=history, built=0,
               history_s=0, build_s=0, facts=None, step='build', seconds=0, sql=0, rows=0,
               sharing=0, peak_MiB=0, staged=0, retired=0, result='success', site='')
    started = tick = perf_counter()

    def count_sql(conn, cursor, statement, params, context, many):
        if tick is None:
            return
        row['sql'] += 1
        if cursor.description is not None:
            context.cursor = CountingCursor(cursor, row)

    def begin(step):
        nonlocal tick
        tick = perf_counter()
        if row['step'] == 'build':
            row['build_s'] = round(tick - started, 3)
        row.update(step=step, sql=0, rows=0, sharing=0)
        if step != 'cleanup':
            row.update(result='success', site='')

    def finish():
        nonlocal tick
        if tick is None:
            return
        row['seconds'] = round(perf_counter() - tick, 4)
        tick = None
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        row['peak_MiB'] = round(rss / (1024 ** 2 if sys.platform == 'darwin' else 1024), 1)

    sharing = action._sharing

    def observe_sharing(*args, **kwargs):
        row['sharing'] += 1
        return sharing(*args, **kwargs)

    refuse = encode._refuse

    def observe_refusal(reason):
        try:
            refuse(reason)
        except encode.EncodeUnavailable as error:
            row.update(result=reason, site=f'timelapse_encode.py:{sys._getframe(1).f_lineno} > {location(error)}')
            raise

    record_reason = cleanup._record_reason

    def observe_reason(db, journal, reason):
        row.update(result=reason, site=location(sys.exception()))
        return record_reason(db, journal, reason)

    remove = encode.remove_frames

    def measure_removal(*args, **kwargs):
        # The ready transaction commits immediately before this call.
        begin('cleanup')
        remove(*args, **kwargs)
        finish()

    monkeypatch.setattr(action, '_sharing', observe_sharing)
    monkeypatch.setattr(encode, '_refuse', observe_refusal)
    monkeypatch.setattr(cleanup, '_record_reason', observe_reason)
    if case == 'D':
        setting(db)
        monkeypatch.setattr(encode, 'remove_frames', measure_removal)

    previous = signal.signal(signal.SIGALRM, stop)
    event.listen(engine, 'after_cursor_execute', count_sql)
    signal.setitimer(signal.ITIMER_REAL, 1200 if history == 50000 else 900)
    try:
        job = 444
        for _ in range(history // 1000):
            other = recording(writer, db, job, 1000, row)
            if not publish(writer, other) or tuple(media(db, other)[:2]) != ('ready', 1000):
                pytest.skip(f"History encode refused after {row['built']} frames")
            job += 1
        if history:
            row['history_s'] = round(perf_counter() - started, 3)
            if history == 50000:
                signal.setitimer(signal.ITIMER_REAL, 900)
        ticket = recording(writer, db, job, frames, row)
        if case == 'A' and os.environ.get('ODIN_SCALE_BUILD_ONLY') == '1':
            finish()
            assert tuple(media(db, ticket)[:2]) == ('capturing', frames)
            return
        tid = ticket.timelapse_id
        if case == 'C':
            if len(os.listdir(root)) <= 16384:
                pytest.fail('History did not fill the recording directory')
            begin('finalize')
            publish(writer, ticket)  # The terminal ticket call in finalize_stale_timelapses.
            finish()
            status, _, nonce, _ = media(db, ticket)
            if row['result'] == 'success' and status != 'failed':
                row['result'] = 'not finalized'
            row['result'] += f' ({status})'
            report.append(row.copy())
        else:
            if not publish(writer, ticket):
                pytest.skip('Target encode refused')
            status, count, nonce, filename = media(db, ticket)
            if (status, count) != ('ready', frames) or not (root / filename).is_file():
                pytest.skip('Target recording was not published')
            row['facts'] = db.scalar(select(func.count()).select_from(facts.join(publications)).where(
                publications.c.source_lifetime == ticket.nonce))
            db.rollback()
            if case == 'D':
                phase, reason = state(db)
                row['result'] = reason or phase
                row['retired'] = frames - sum(1 for _ in root.glob('frames_*/*.jpg'))
                return
        evidence = credential(engine)
        # ODIN_SCALE_TRIES repeats a refused delete, as a person pressing Delete again would.
        tries = int(os.environ.get('ODIN_SCALE_TRIES', '1'))
        for attempt in range(tries):
            begin('delete')
            try:
                delete(engine, root, tid, nonce, evidence)
            except (RetirementUnavailable, StagingFilesystemUnavailable, ManifestUnavailable,
                    MediaGuardUnavailable, HTTPException) as error:
                reason = getattr(error, 'reason', getattr(error, 'status_code', type(error).__name__))
                row.update(result=reason, site=location(error))
            finish()
            if row['result'] == 'success' or attempt + 1 == tries:
                break
            counts = dict(db.execute(text("SELECT state,count(*) FROM timelapse_retirement_objects "
                                          "GROUP BY state")).all())
            db.rollback()
            report.append(dict(row, step=f'delete try {attempt + 1}', staged=counts.get('staged', 0),
                               retired=counts.get('retired', 0)))
    except TimeLimit:
        finish()
        row['result'] = 'over 20 minutes' if history == 50000 and not row['history_s'] else 'over 15 minutes'
    except pytest.skip.Exception as error:
        finish()
        row['result'] = str(error) if row['result'] == 'success' else f'{error} ({row["result"]})'
        raise
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        event.remove(engine, 'after_cursor_execute', count_sql)
        if row['step'] == 'build':
            row['build_s'] = row['seconds']
            if history and not row['history_s']:
                row['history_s'] = row['build_s']
        if row['step'] == 'delete':
            counts = dict(db.execute(text("SELECT state,count(*) FROM timelapse_retirement_objects "
                                          "GROUP BY state")).all())
            row.update(staged=counts.get('staged', 0), retired=counts.get('retired', 0))
        report.append(row)


def bulk_history(db, writer, count, *, include_facts=False):
    """Populate unrelated history from a separate real publication, without O(n²) capture."""
    from sqlalchemy import BigInteger, String, cast, literal, true

    ticket = recording(writer, db, 445, 1, {'built': 0})
    seed = db.scalar(select(publications.c.operation_id).where(publications.c.source_lifetime == ticket.nonce))
    numbers = select(literal(2).label('n')).cte('numbers', recursive=True)
    numbers = numbers.union_all(select(numbers.c.n + 1).where(numbers.c.n < count))
    n = numbers.c.n
    identifier = 'history_' + cast(n, String)
    changes = dict(operation_id=identifier, private_directory='publish_' + identifier,
                   destination_path='frames_history/' + identifier + '.jpg', frame_number=n)
    rows = select(*(changes.get(c.name, c) for c in publications.c)).select_from(
        publications.join(numbers, true())).where(publications.c.operation_id == seed)
    db.execute(publications.insert().from_select(publications.c.keys(), rows))
    if include_facts:
        # Six receipts per frame, plus half a frame's worth of encode sources on average.
        # Use distinct synthetic inode numbers outside the test directory's range.
        changes = dict(operation_id=identifier, inode=literal(2**60, BigInteger) + n)
        rows = select(*(changes.get(c.name, c) for c in facts.c)).select_from(
            facts.join(numbers, true())).where(facts.c.operation_id == seed)
        db.execute(facts.insert().from_select(facts.c.keys(), rows))
        sources = select(*(literal('source') if c.name == 'role' else c for c in facts.c)).where(
            facts.c.role == 'output', facts.c.operation_id.in_(
                select(publications.c.operation_id).where(publications.c.source_lifetime == ticket.nonce,
                                                          publications.c.frame_number <= count // 2)))
        db.execute(facts.insert().from_select(facts.c.keys(), sources))
        assert db.scalar(select(func.count()).select_from(facts.join(publications)).where(
            publications.c.source_lifetime == ticket.nonce)) == 650000
    assert db.scalar(select(func.count()).select_from(publications).where(
        publications.c.source_lifetime == ticket.nonce)) == count
    db.commit()
    return ticket


def bulk_frames(db, writer, root, tid, nonce, count, *, extend_encode=False):
    """Real JPEGs, private directories and stat evidence matching a real first frame."""
    from uuid import uuid4
    from core.timelapse_publication_schema import bindings
    from modules.archives.timelapse_frame_publication import _directory, _file, EMPTY

    if not extend_encode:
        assert writer.capture_frame(77, tid, nonce=nonce, job_id=444)
    seed = dict(db.execute(select(publications).where(
        publications.c.source_nonce == nonce, publications.c.frame_number == 1)).mappings().one())
    base = [dict(row) for row in db.execute(select(facts).where(
        facts.c.operation_id == seed['operation_id'], facts.c.role.in_(('root', 'source_parent', 'output_parent'))
    )).mappings()]
    payload = (root / seed['destination_path']).read_bytes()
    ops, evidence, sources = [], [], []
    if extend_encode:
        encode_id = db.execute(select(publications.c.operation_id).where(
            publications.c.source_nonce == nonce, publications.c.kind == 'encode')).scalar_one()
    for number in range(3 if extend_encode else 2, count + 1):
        identifier = uuid4().hex
        folder = root / ('publish_' + identifier)
        folder.mkdir(mode=0o700)
        path = folder / 'output.jpg'
        path.touch(mode=0o600)
        creation = _file(path.stat(), EMPTY)
        path.write_bytes(payload)
        output = _file(path.stat(), seed['payload_digest_sha256'])
        final = (root / seed['destination_path']).with_name(f'frame_{number:06d}.jpg')
        path.rename(final)
        ops.append(dict(seed, operation_id=identifier, frame_number=number, private_directory=folder.name,
                        destination_path=str(final.relative_to(root)), published_ctime_ns=final.stat().st_ctime_ns))
        if extend_encode:
            sources.append(dict(output, role='source', relative_path=str(final.relative_to(root)),
                                operation_id=encode_id, ctime_ns=final.stat().st_ctime_ns))
        evidence.extend(dict(row, operation_id=identifier) for row in base)
        for role, name, value in (('private_root', folder.name, _directory(folder.stat())),
                                  ('private_creation', path.name, creation), ('output', path.name, output)):
            evidence.append(dict(value, operation_id=identifier, role=role, relative_path=name))
    db.execute(bindings.update().where(bindings.c.lifetime_nonce == nonce).values(next_number=count + 1))
    db.execute(publications.insert(), ops)
    db.execute(facts.insert(), evidence)
    if extend_encode:
        db.execute(facts.insert(), sources)
        db.execute(text('UPDATE timelapses SET duration_seconds=:duration WHERE id=:id'),
                   {'duration': count / 30, 'id': tid})
    db.execute(text('UPDATE timelapses SET frame_count=:count WHERE id=:id'), {'count': count, 'id': tid})
    db.commit()


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)],
                         indirect=True)
@pytest.mark.parametrize('frames', [100, 3500, 0])
def test_long_history(frames, frame_writer, review_db, monkeypatch):
    from statistics import median

    writer, tid, root, nonce = frame_writer
    db = review_db
    engine = db.get_bind()
    monkeypatch.setattr(timelapse_posters, 'DIRECTORY', root.parent / 'posters')
    monkeypatch.setattr(encode, 'OwnedSenderGroup', SyntheticGroup)
    monkeypatch.setattr(encode, 'complete_media_transport', video_codec(b'synthetic MP4'))
    if frames:
        # Build the real encode once, then bulk-fill its remaining source
        # receipts. The encoder's own per-frame SQL and deadline are outside
        # this delete probe. The delete validates every source and file.
        bulk_frames(db, writer, root, tid, nonce, 2)
    else:
        for i in range(20000):
            (root / f'publish_{i}').touch()
    db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
    db.commit()
    if not frames:
        bulk_history(db, writer, 100000, include_facts=True)
    assert bool(writer.encode_timelapse(tid, printer_id=77, nonce=nonce, job_id=444)) == bool(frames)
    if frames:
        bulk_frames(db, writer, root, tid, nonce, frames, extend_encode=True)
    status, count, nonce = db.execute(text('SELECT status,frame_count,ownership_operation_id '
                                          'FROM timelapses WHERE id=:id'), {'id': tid}).one()
    assert (status, count) == ('ready' if frames else 'failed', frames)
    db.rollback()
    if frames:
        bulk_history(db, writer, 100000, include_facts=True)

    if engine.dialect.name == 'postgresql':
        # Finish maintenance on the bulk-loaded relations before timing.
        # Autoanalyze can otherwise conflict with a NOWAIT retirement fence.
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as connection:
            connection.exec_driver_sql('VACUUM ANALYZE timelapse_publications, timelapse_publication_facts')
            connection.exec_driver_sql('CHECKPOINT')
    sharing, times = action._sharing, []

    def observe(*args, **kwargs):
        start = perf_counter()
        try:
            return sharing(*args, **kwargs)
        finally:
            times.append(perf_counter() - start)

    monkeypatch.setattr(action, '_sharing', observe)
    previous = None
    stalled = 0
    for attempt in range(1, 51):
        calls = len(times)
        start = perf_counter()
        try:
            delete(engine, root, tid, nonce, credential(engine))
            done = True
        except (RetirementUnavailable, StagingFilesystemUnavailable, OperationalError) as error:
            # Count a concurrent maintenance lock refusal as a whole request.
            cause = error.__context__ if isinstance(error, RetirementUnavailable) else error
            busy = getattr(getattr(cause, 'orig', None), 'sqlstate', None) == '55P03'
            reason = getattr(error, 'reason', type(error).__name__)
            if frames != 3500 or (not busy and reason != 'manifest_limit'):
                print('Refusal after', perf_counter() - start, 'seconds:', reason, location(error), flush=True)
                cause = error.__context__
                while cause is not None:
                    print(type(cause).__name__, location(cause), flush=True)
                    cause = cause.__context__
                raise
            if busy:
                print('NOWAIT refused request', attempt, flush=True)
            done = False
        elapsed = perf_counter() - start
        progress = db.execute(text('SELECT revision,state FROM timelapse_retirements '
                                   'WHERE operation_id=:op'), {'op': nonce}).one_or_none()
        revision, state_now = progress or (0, 'not sealed')
        db.rollback()
        print(engine.dialect.name, frames, attempt, round(elapsed, 3), 'seconds, revision', revision,
              'sharing calls', len(times) - calls, 'total', len(times), 'median seconds', round(median(times), 4),
              flush=True)
        if done:
            assert state_now == 'complete'
            assert not db.scalar(text('SELECT id FROM timelapses WHERE id=:id'), {'id': tid})
            if not frames:
                assert len(list(root.glob('publish_*'))) >= 20000
            return
        assert previous is None or revision >= previous
        if revision == previous:
            stalled += 1
            assert stalled < 3, 'Three successive requests without progress'
        else:
            stalled = 0
        previous = revision
        # The disposable PostgreSQL volume also holds WAL for every row lock.
        if engine.dialect.name == 'postgresql' and attempt % 5 == 0:
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as connection:
                connection.exec_driver_sql('CHECKPOINT')
    pytest.fail('Delete did not complete in 50 requests')
