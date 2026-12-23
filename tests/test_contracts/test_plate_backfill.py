import hashlib
import json
from threading import Event
from sqlalchemy import text
from tests.test_contracts.test_plate_cache_routes import env, library, token_client, review_db
from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers


def _inline_pass(env, monkeypatch):
    from modules.models_library import plate_backfill
    class InlineThread:
        def __init__(self, *, target, args, daemon):
            self.run = lambda: target(*args)
        def start(self):
            self.run()
    monkeypatch.setattr(plate_backfill, 'Thread', InlineThread)
    env.db.execute(text('UPDATE users SET group_id=NULL WHERE id=3'))
    env.db.commit()
    def run():
        path = '/print-files/plates/backfill'
        response = env.client.post(path, headers=interactive_headers())
        assert response.status_code == 200, response.text
        state = env.client.get(path, headers=interactive_headers()).json()
        assert state['state'] == 'complete' and state['total'] == state['done']
        return state
    return run


def _older_gcode(env, identifier, extension='gcode'):
    path = env.tmp / f'part{identifier}.{extension}'
    data = f';TIME:4620\n; layer_height = 0.16\n; filament used [g] = 7.7\nG1 X{identifier}\n'.encode()
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    env.db.execute(text("INSERT INTO models(id,name,print_file_id,org_id,default_filament_type) "
                        "VALUES(:id,'Part',:id,1,'ABS')"), {'id': identifier})
    env.db.execute(text("INSERT INTO print_files(id,filename,model_id,org_id,stored_path,file_hash,blob_state) "
                        "VALUES(:id,:name,:id,1,:path,:hash,'present')"),
                   {'id': identifier, 'path': str(path), 'name': path.name, 'hash': digest})
    return digest


def test_backfill_gcode_fills_only_missing_values_even_when_cached(env, monkeypatch):
    from modules.models_library import plate_cache
    run = _inline_pass(env, monkeypatch)
    old = _older_gcode(env, 501)
    plate_cache.store(old, {'slicer': None, 'plates': [{
        'index': 1, 'warnings': None, 'thumbnail': None, 'layer_height': None,
        'print_time_seconds': None, 'weight_grams': 7.7, 'filaments': [],
    }]})
    _older_gcode(env, 502, 'bgcode')
    _older_gcode(env, 503)
    env.db.execute(text("UPDATE print_files SET total_weight_grams=8,layer_height=0.25 WHERE id=502"))
    env.db.execute(text("UPDATE models SET build_time_hours=6 WHERE id=502"))
    env.db.execute(text("UPDATE print_files SET print_time_seconds=7200 WHERE id=503"))
    env.db.execute(text("INSERT INTO jobs(id,item_name,status,print_file_id) VALUES(700,'Done','completed',503)"))
    env.db.commit()
    # A current cache from a plate view must not hide missing database fields either.
    assert env.client.get('/print-files/502/plates', headers=interactive_headers()).json()['status'] == 'available'
    def rows():
        return env.db.execute(text("""
            SELECT f.print_time_seconds,f.total_weight_grams,f.layer_height,m.build_time_hours,m.default_filament_type
            FROM print_files f JOIN models m ON f.model_id=m.id WHERE f.id IN (501,502,503) ORDER BY f.id
        """)).all()
    assert run()['total'] == 3
    assert plate_cache.read_facts(old)['plates'][0]['print_time_seconds'] == 4620
    expected = [(4620, 7.7, 0.16, 1.28, 'ABS'), (4620, 8, 0.25, 6, 'ABS'), (7200, 7.7, 0.16, 2, 'ABS')]
    assert rows() == expected
    assert run()['total'] == 0 and rows() == expected


def test_backfill_skips_unfinished_jobs_until_finished(env, monkeypatch):
    from modules.models_library import plate_cache
    run = _inline_pass(env, monkeypatch)
    hashes = []
    for i, status in enumerate(('pending', 'submitted', 'scheduled', 'printing', 'paused'), 501):
        hashes.append(_older_gcode(env, i))
        env.db.execute(text("INSERT INTO jobs(id,item_name,status,print_file_id,model_id) "
                            "VALUES(:id,'Waiting',:status,:file,:model)"),
                       {'id': i, 'status': status, 'file': i if i <= 503 else None, 'model': i if i == 505 else None})
    env.db.execute(text("UPDATE print_files SET job_id=504 WHERE id=504"))
    env.db.commit()
    state = run()
    assert (state['total'], state['skipped'], state['not_available']) == (5, 5, 0)
    assert not any(plate_cache.has_cached_result(digest) for digest in hashes)
    assert env.db.execute(text("""
        SELECT COUNT(*) FROM print_files f JOIN models m ON f.model_id=m.id WHERE f.id BETWEEN 501 AND 505
        AND f.print_time_seconds IS NULL AND f.total_weight_grams IS NULL AND f.layer_height IS NULL
        AND m.build_time_hours IS NULL
    """)).scalar_one() == 5
    env.db.execute(text("UPDATE jobs SET status='completed' WHERE id BETWEEN 501 AND 505"))
    env.db.commit()
    assert run()['skipped'] == 0
    assert env.db.execute(text("SELECT print_time_seconds FROM print_files WHERE id=503")).scalar_one() == 4620


def test_backfill_rechecks_cached_bytes_and_jobs_before_writing(env, monkeypatch):
    from modules.models_library import plate_cache
    run = _inline_pass(env, monkeypatch)
    _older_gcode(env, 501)
    _older_gcode(env, 502)
    env.db.commit()
    assert env.client.get('/print-files/501/plates', headers=interactive_headers()).json()['status'] == 'available'
    (env.tmp / 'part501.gcode').write_bytes(b';TIME:2000\n')
    original = plate_cache.facts_result
    def schedule_during_read(row, **kwargs):
        result = original(row, **kwargs)
        if row.id == 502:
            env.db.execute(text("INSERT INTO jobs(id,item_name,status,print_file_id) VALUES(700,'New','scheduled',502)"))
            env.db.commit()
        return result
    monkeypatch.setattr(plate_cache, 'facts_result', schedule_during_read)
    state = run()
    assert (state['not_available'], state['skipped']) == (1, 1)
    assert env.db.execute(text("SELECT print_time_seconds FROM print_files WHERE id IN (501,502)")).all() == [(None,), (None,)]
    assert env.db.execute(text("SELECT build_time_hours FROM models WHERE id IN (501,502)")).all() == [(None,), (None,)]


def test_superadmin_pass_skips_education_and_rejects_double_start(env, monkeypatch):
    from modules.models_library import plate_backfill, plate_cache
    from modules.models_library.mesh_isolation import Busy
    import shutil
    path = '/print-files/plates/backfill'
    headers = interactive_headers()
    for method in (env.client.get, env.client.post):
        assert method(path, headers=headers).status_code == 403
    env.db.execute(text('UPDATE users SET group_id=NULL WHERE id=3'))
    env.db.execute(text("INSERT INTO print_files(id,filename,stored_path,org_id,blob_state) "
                        "VALUES(99,'sample.stl','/sample.stl',1,'present')"))
    env.db.execute(text("UPDATE print_files SET blob_state='present' WHERE id=11"))
    env.db.commit()
    shutil.rmtree(plate_cache.entry_dir(env.digest))
    ready, release = Event(), Event()
    seen = []
    def parse(row):
        seen.append(row.stored_path)
        if len(seen) == 1:
            raise Busy(1)
        ready.set()
        assert release.wait(5)
        return {}, None
    monkeypatch.setattr(plate_cache, 'facts_result', parse)
    threads = []
    original = plate_backfill.Thread
    def thread(**kwargs):
        t = original(**kwargs)
        threads.append(t)
        return t
    monkeypatch.setattr(plate_backfill, 'Thread', thread)
    try:
        result = env.client.post(path, headers=headers)
        assert result.status_code == 200, result.text
        assert result.json()['total'] == 1 and ready.wait(4)
        assert env.client.post(path, headers=headers).status_code == 409
        assert env.client.get(path, headers=headers).json()['state'] == 'running'
    finally:
        release.set()
        for t in threads:
            t.join(5)
    assert seen == [env.stored, env.stored]
    state = env.client.get(path, headers=headers).json()
    assert (state['done'], state['total'], state['not_available'], state['state']) == (1, 1, 0, 'complete')
    audit = env.db.execute(text("SELECT details FROM audit_logs WHERE action='print_file.plates_backfill_started'")).scalar_one()
    assert json.loads(audit)['count'] == 1


def test_empty_pass_skips_existing_cache_and_status_survives_worker_exit(env, monkeypatch):
    from modules.models_library import plate_backfill
    from tests.test_contracts.cert_D_capture import publish
    from pathlib import Path
    path = '/print-files/plates/backfill'
    env.db.execute(text('UPDATE users SET group_id=NULL WHERE id=3'))
    env.db.commit()
    headers = interactive_headers()
    idle = env.client.get(path, headers=headers)
    assert idle.status_code == 200 and idle.json()['state'] == 'idle'
    fixture = Path(__file__).parents[1] / 'accessibility' / 'fixtures' / 'admin.json'
    publish(fixture, idle.json(), key='GET /api/print-files/plates/backfill')
    # Run the pass synchronously so completion/restart behaviour is deterministic.
    state = _inline_pass(env, monkeypatch)()
    assert state['total'] == 0
    assert state['state'] == 'complete'
    plate_backfill._save({**state, 'state':'running'})
    assert env.client.get(path, headers=headers).json()['state'] == 'interrupted'


def test_status_recovers_from_missing_lock_and_invalid_state(tmp_path, monkeypatch):
    from modules.models_library import plate_backfill
    monkeypatch.setenv('PLATE_CACHE_ROOT', str(tmp_path))
    assert plate_backfill.status()['state'] == 'idle'
    plate_backfill._save(dict(plate_backfill._IDLE, state='running', total=3))
    assert plate_backfill.status() == dict(plate_backfill._IDLE, state='interrupted', total=3)
    path = tmp_path / 'backfill.json'
    for invalid in (b'', b'{', b'[]', b'{}', b'{"state":"running"}', b'\xff'):
        path.write_bytes(invalid)
        assert plate_backfill.status() == dict(plate_backfill._IDLE, state='interrupted')
    path.unlink()
    path.mkdir()
    assert plate_backfill.status()['state'] == 'interrupted'
