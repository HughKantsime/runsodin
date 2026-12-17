"""Exercise actual folder descriptors, upload transactions and authorization."""
import ast
import inspect
import os
from pathlib import Path
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from core.db import get_db
from core.dependencies import get_current_user
from core.schema import bootstrap_database

URL = '/library/folders'


@pytest.fixture
def library(tmp_path, monkeypatch, tier_license):
    from modules.models_library.routes import library_folders as routes
    routes.limiter._storage.reset()
    tier_license(None)
    root = tmp_path / 'share'
    root.mkdir()
    monkeypatch.setenv('ODIN_LIBRARY_ROOT', str(root))
    monkeypatch.setenv('PRINT_FILE_STORAGE_ROOT', str(tmp_path / 'uploads'))
    monkeypatch.setenv('ODIN_DATA_DIR', str(tmp_path / 'data'))
    engine = create_engine('sqlite:///' + str(tmp_path / 'db'))
    event.listen(engine, 'connect', lambda c, _: c.execute('PRAGMA foreign_keys=ON'))
    bootstrap_database(engine)
    with engine.begin() as c:
        c.execute(text("INSERT INTO groups(id,name,is_org) VALUES(11,'A',TRUE),(12,'B',TRUE)"))
        c.execute(text("INSERT INTO users(id,username,password_hash,role,group_id,is_active) VALUES "
                       "(101,'one','fixture','operator',11,TRUE),(102,'two','fixture','operator',12,TRUE),"
                       "(103,'owner','fixture','admin',NULL,TRUE)"))
    actor = dict(id=103, role='admin', group_id=None)
    app = FastAPI()
    app.include_router(routes.router)

    def session():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_current_user] = lambda: actor
    app.dependency_overrides[get_db] = session
    with TestClient(app) as client:
        result = client.post(URL, json=dict(name='Tools', excludes=['private', '*.old.*']))
        assert result.status_code == 200, result.text
        yield root, client, URL + '/' + str(result.json()['id']), actor, engine
    engine.dispose()


def test_read_only_module():
    from modules.models_library import library_folders
    tree = ast.parse(inspect.getsource(library_folders))
    forbidden = {'write', 'create', 'rename', 'unlink', 'mkdir', 'chmod', 'remove', 'replace',
                 'write_bytes', 'write_text', 'O_CREAT', 'O_WRONLY', 'O_RDWR', 'O_TRUNC'}
    assert not {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} & forbidden
    assert not {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} & forbidden
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        if getattr(call.func, 'attr', None) == 'open' or getattr(call.func, 'id', None) == 'open':
            assert ast.unparse(call.func) == 'os.open'
            assert ast.unparse(call.args[1]) in ('DIRECTORY', 'os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK')


def test_confinement_and_listing(library, monkeypatch):
    root, client, url, actor, engine = library
    (root / 'Private').mkdir()
    (root / 'Private/a.gcode').write_bytes(b'no')
    (root / 'alpha').mkdir()
    (root / 'parent').symlink_to(root / 'Private')
    (root / 'link.gcode').symlink_to(root / 'Private/a.gcode')
    os.mkfifo(root / 'pipe.gcode')
    # APFS rejects invalid bytes on creation. Exercise the same scandir boundary on all hosts.
    from types import SimpleNamespace
    from contextlib import nullcontext
    original_scan = os.scandir
    def scan(fd):
        with original_scan(fd) as items:
            return nullcontext([SimpleNamespace(name='bad\udcff.3mf'), *items])
    for name in ('A.OLD.3mf', '.dot.3mf', 'b.BGCODE', 'A.gcode', 'z.txt'):
        (root / name).write_bytes(b'x')
    with monkeypatch.context() as patch:
        patch.setattr(os, 'scandir', scan)
        listing = client.get(url + '/browse').json()
    assert [e['name'] for e in listing['entries']] == ['alpha', 'A.gcode', 'b.BGCODE']
    assert listing['entries'][1]['library'] is None
    for path in ('../x.gcode', '/x.gcode', 'a\\b.gcode', 'a\0.gcode', 'a//b.gcode', './x.gcode',
                 'link.gcode', 'pipe.gcode', 'parent/a.gcode', 'Private/a.gcode', '.dot.3mf',
                 'A.OLD.3mf', 'z.txt', 'a/'*32 + 'a.3mf', 'é'*512 + '.3mf'):
        response = client.post(url + '/files', json={'path': path})
        assert response.status_code in (400, 404, 422), (path, response.text)
        assert str(root) not in response.text
    for path in ('Private', 'parent', '..', '/'):
        assert client.get(url + '/browse', params={'path': path}).status_code in (400, 404)
    (root / 'alpha/file.gcode').write_bytes(b'x')
    original = os.open

    def swap(path, *args, **kwargs):
        if path == 'alpha':
            (root / 'alpha').rename(root / 'moved')
            (root / 'alpha').symlink_to(root / 'Private')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, 'open', swap)
    assert client.post(url + '/files', json={'path': 'alpha/a.gcode'}).status_code == 404


def test_offline_and_protected_mounts(library, monkeypatch):
    root, client, url, actor, engine = library
    for key in ('ODIN_DATA_DIR', 'PRINT_FILE_STORAGE_ROOT', 'ODIN_TIMELAPSE_ARCHIVE_DIR'):
        with monkeypatch.context() as patch:
            patch.setenv(key, str(root / 'inside'))
            assert client.get(url + '/browse').status_code == 503
    data = root.with_name('data')
    data.mkdir()
    original = os.stat
    with monkeypatch.context() as patch:
        patch.setattr(os, 'stat', lambda path, **kw: original(root if str(path) == str(data) else path, **kw))
        assert client.get(url + '/browse').status_code == 503
    for path in ('/data/private', 'relative', str(root / 'missing')):
        monkeypatch.setenv('ODIN_LIBRARY_ROOT', path)
        assert not client.get(URL).json()['folders'][0]['online']
        assert client.get(url + '/browse').status_code == 503
        assert client.post(url + '/files', json={'path': 'a.gcode'}).status_code == 503
    monkeypatch.delenv('ODIN_LIBRARY_ROOT')
    assert client.get(URL).json() == {'configured': False, 'folders': []}
    assert client.delete(url).status_code == 503
    monkeypatch.setenv('ODIN_LIBRARY_ROOT', str(root))
    assert client.get(URL).json()['folders'][0]['online']


def test_copy_visibility_change_delete_and_audit(library):
    root, client, url, actor, engine = library
    path = root / 'part.gcode'
    path.write_bytes(b'G1 X10')
    actor.update(id=101, role='operator', group_id=11)
    assert set(client.get(URL).json()['folders'][0]) == {'id', 'name', 'online'}

    def state():
        return client.get(url + '/browse').json()['entries'][0]['library']

    def add():
        return client.post(url + '/files', json={'path': path.name})

    first = add().json()
    assert state() == dict(print_file_id=first['id'], model_id=first['model_id'], state='same')
    duplicate = add()
    assert duplicate.status_code == 409 and duplicate.json()['detail']['print_file_id'] == first['id']
    actor.update(id=102, group_id=12)
    assert state() is None
    assert add().status_code == 200
    actor.update(id=101, group_id=11)
    path.write_bytes(b'G1 X100')
    assert state()['state'] == 'changed'
    second = add().json()
    assert second['id'] != first['id'] and second['model_id'] == first['model_id']
    with engine.begin() as c:
        c.execute(text('DELETE FROM print_files WHERE id=:id'), {'id': second['id']})
        assert c.scalar(text('SELECT count(*) FROM library_folder_files')) == 2
        stored, org = c.execute(text('SELECT stored_path,org_id FROM print_files WHERE id=:id'), {'id': first['id']}).one()
        assert org == 11 and Path(stored).read_bytes() == b'G1 X10'
    assert state()['state'] == 'changed'
    actor.update(id=103, role='admin', group_id=None)
    assert client.patch(url, json={'name': 'New'}).status_code == 200
    assert client.delete(url).status_code == 200
    assert path.exists() and Path(stored).exists()
    with engine.connect() as c:
        assert not c.scalar(text('SELECT count(*) FROM library_folder_files'))
        assert c.scalar(text('SELECT count(*) FROM print_files')) == 2
        rows = c.execute(text('SELECT action,details FROM audit_logs')).all()
        assert str(root) not in str(rows)
        assert {'library_folder_created', 'library_folder_changed', 'library_folder_removed',
                'print_file_added_from_folder'} <= {r.action for r in rows}


@pytest.mark.parametrize('fault,code', [('changed',409), ('short',409), ('large',413), ('audit',500)])
def test_copy_refusal_cleans_up(library, monkeypatch, fault, code):
    from modules.models_library.routes import print_files
    from modules.models_library import upload_stream
    root, client, url, actor, engine = library
    path = root / 'part.gcode'
    path.write_bytes(b'G1 X10')
    original = os.read
    inode = path.stat().st_ino

    def read(fd, n):
        data = original(fd, n)
        if data and os.fstat(fd).st_ino == inode:
            if fault == 'changed':
                path.write_bytes(b'G1 X100')
            if fault == 'short':
                return b''
        return data

    monkeypatch.setattr(os, 'read', read)
    if fault == 'large':
        monkeypatch.setattr(upload_stream, 'MAX_UPLOAD_BYTES', 2)
    if fault == 'audit':
        monkeypatch.setattr(print_files, 'log_audit', lambda *a: 1/0)
    assert client.post(url + '/files', json={'path': path.name}).status_code == code
    with engine.connect() as c:
        for name in ('print_files', 'library_folder_files', 'models'):
            assert not c.scalar(text('SELECT count(*) FROM ' + name))
    assert not list(root.with_name('uploads').glob('*'))


def test_authority(library, tier_license):
    root, client, url, actor, engine = library
    assert client.patch(url, json={'org_id': 11}).status_code == 200
    actor.update(id=102, role='operator', group_id=12)
    assert not client.get(URL).json()['folders']
    requests = [lambda: client.get(url + '/browse'), lambda: client.post(url + '/files', json={'path': 'a.gcode'}),
                lambda: client.patch(url, json={'name': 'x'}), lambda: client.delete(url)]
    assert [call().status_code for call in requests] == [404]*4
    actor.update(id=101, role='viewer', group_id=11)
    assert [call().status_code for call in requests] == [403]*4
    actor.update(role='operator', _auth_kind='user_api_token', _token_scopes=['read:models'])
    assert [call().status_code for call in requests[:2]] == [200,403]
    actor.update(_token_scopes=['read:printers'])
    assert client.get(URL).status_code == 403
    actor.update(id=103, role='admin', group_id=None, _token_scopes=['admin'])
    tier_license('education')
    assert [call().status_code for call in requests] == [404]*4
    assert client.get(URL).status_code == client.post(URL, json={'name':'x'}).status_code == 404


def test_bounded_pool(library, monkeypatch):
    from modules.models_library import library_folders as io
    root, client, url, actor, engine = library
    release = threading.Event()
    monkeypatch.setattr(io, 'LIST_TIMEOUT', 0.05)
    monkeypatch.setattr(io, 'list_directory', lambda *a: release.wait(5))
    try:
        for _ in range(2):
            assert client.get(url + '/browse').status_code == 504
        monkeypatch.setattr(io, 'LIST_TIMEOUT', 10)
        assert client.get(url + '/browse').status_code == 504
        assert client.get('/openapi.json').status_code == 200
    finally:
        release.set()


def test_a_blocked_folder_stays_removable_in_settings(library, monkeypatch):
    from modules.models_library import library_folders as io
    root, client, url, actor, engine = library
    assert client.post(URL, json={'name': 'zz stuck', 'relpath': ''}).status_code == 200
    release = threading.Event()
    original = io.directory

    def directory(source, segments):
        if source['name'] == 'zz stuck':
            release.wait(5)
        return original(source, segments)

    monkeypatch.setattr(io, 'LIST_TIMEOUT', 0.5)
    monkeypatch.setattr(io, 'directory', directory)
    try:
        for expected in (True, True, False):  # The third request finds both checking threads stuck.
            rows = client.get(URL).json()['folders']
            assert [row['online'] for row in rows] == [expected, False]
        assert client.delete(f"{URL}/{rows[1]['id']}").status_code == 200
        assert len(client.get(URL).json()['folders']) == 1
    finally:
        release.set()


def test_a_blocked_folder_does_not_hold_up_shutdown():
    import subprocess
    import sys
    code = ('import threading\n'
            'from modules.models_library import library_folders as io\n'
            'started = threading.Event()\n'
            'io._submit(lambda: (started.set(), threading.Event().wait()))\n'
            'assert started.wait(5)\n')
    backend = Path(__file__).parents[2] / 'backend'
    subprocess.run([sys.executable, '-c', code], cwd=backend, env={**os.environ, 'PYTHONPATH': str(backend)},
                   check=True, timeout=30)


def test_a_source_pointed_elsewhere_forgets_its_old_files(library):
    root, client, url, actor, engine = library
    for name, body in (('prototype', b'G1 X1'), ('production', b'G1 X2')):
        (root / name).mkdir()
        (root / name / 'part.gcode').write_bytes(body)
        os.utime(root / name / 'part.gcode', ns=(10**18, 10**18))
    assert client.patch(url, json={'relpath': 'prototype'}).status_code == 200
    first = client.post(url + '/files', json={'path': 'part.gcode'}).json()
    assert client.patch(url, json={'name': 'Renamed'}).status_code == 200
    assert client.get(url + '/browse').json()['entries'][0]['library']['print_file_id'] == first['id']
    assert client.patch(url, json={'relpath': 'production'}).status_code == 200
    assert client.get(url + '/browse').json()['entries'][0]['library'] is None
    second = client.post(url + '/files', json={'path': 'part.gcode'})
    assert second.status_code == 200 and second.json()['id'] != first['id']
    with engine.connect() as c:
        assert c.scalar(text('SELECT count(*) FROM print_files')) == 2


def test_validation_status_paging_and_truncation(library, monkeypatch):
    from modules.models_library import library_folders as io
    root, client, url, actor, engine = library
    assert client.post(URL, json={'name':'Tools'}).status_code == 409
    for update in ({'name':''}, {'name':'a'*81}, {'relpath':'/private'}, {'relpath':'foo/../bar'},
                   {'org_id':99}, {'excludes':['a']*51}, {'excludes':['a'*201]}):
        assert client.patch(url, json=update).status_code == 400
    monkeypatch.setattr(os, 'access', lambda *a, **kw: True)
    assert client.get(URL).json()['folders'][0]['warning'] == 'This folder is writable. Mount it read-only.'
    monkeypatch.setattr(io, 'MAX_ENTRIES', 201)
    for n in range(202):
        (root / f'{n}.gcode').touch()
    result = client.get(url + '/browse?page=2').json()
    assert result['truncated'] and result['total'] == 201 and len(result['entries']) == 1
    assert client.patch(url, json={'relpath':'missing'}).status_code == 200
    assert client.get(url + '/browse').status_code == 503
    assert client.post(url + '/files', json={'path':'0.gcode'}).status_code == 503


def test_blocked_read_times_out_without_storing(library, monkeypatch):
    from modules.models_library import library_folders as io
    root, client, url, actor, engine = library
    release = threading.Event()
    path = root / 'a.gcode'
    path.write_bytes(b'G1')
    inode = path.stat().st_ino
    original = os.read

    def blocked(fd, n):
        if os.fstat(fd).st_ino == inode:
            release.wait(5)
        return original(fd, n)

    monkeypatch.setattr(io, 'READ_TIMEOUT', 0.1)
    monkeypatch.setattr(os, 'read', blocked)
    try:
        response = client.post(url + '/files', json={'path':path.name})
        assert response.status_code == 504 and response.json()['detail'] == io.TIMEOUT
        assert client.get(url + '/browse').status_code == 200
    finally:
        release.set()
    with engine.connect() as c:
        assert not c.scalar(text('SELECT count(*) FROM print_files'))


def test_hidden_controlled_file_is_not_a_duplicate_or_a_refusal(library):
    root, client, url, actor, engine = library
    path = root / 'part.gcode'
    path.write_bytes(b'G1')
    first = client.post(url + '/files', json={'path': path.name}).json()
    with engine.begin() as c:
        c.execute(text("INSERT INTO controlled_audiences(id,name) VALUES(1,'Private')"))
        c.execute(text("INSERT INTO controlled_files(file_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
                       "VALUES(:id,'CUI',1,'Secure',7,'fixture','2026-11-01')"), {'id': first['id']})
    result = client.get(url + '/browse')
    assert result.status_code == 200 and result.json()['entries'][0]['library'] is None
    second = client.post(url + '/files', json={'path': path.name}).json()
    assert second['id'] != first['id'] and not second['duplicate']
    with engine.connect() as c:
        assert c.scalar(text('SELECT count(*) FROM controlled_files')) == 1
        assert not c.scalar(text("SELECT count(*) FROM audit_logs WHERE action='controlled_part.refused'"))


def test_nested_3mf_with_write_scope_is_an_ordinary_upload(library):
    root, client, url, actor, engine = library
    (root / 'Parts').mkdir()
    path = root / 'Parts/bracket.3mf'
    path.write_bytes(Path('tests/fixtures/release_gate/candidate-calibration-cube.3mf').read_bytes())
    with engine.begin() as c:
        c.execute(text("""INSERT INTO api_tokens(id,user_id,name,token_hash,token_prefix,scopes)
                          VALUES(44,101,'Test','fixture','fixture','["write:models"]')"""))
    actor.update(id=101, role='operator', group_id=11, _auth_kind='user_api_token',
                 _token_id=44, _token_scopes=['write:models'])
    assert client.get(url + '/browse').status_code == 403
    response = client.post(url + '/files', json={'path': 'Parts/bracket.3mf'})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['filename'] == 'bracket.3mf' and 'compatibility_facts' in data and 'objects' in data
    with engine.connect() as c:
        assert c.execute(text('SELECT relpath,print_file_id FROM library_folder_files')).one() == (
            'Parts/bracket.3mf', data['id'])


def test_parent_replaced_after_open_cannot_publish_a_copy(library, monkeypatch):
    root, client, url, actor, engine = library
    parent = root / 'Parts'
    parent.mkdir()
    (parent / 'a.gcode').write_bytes(b'G1')
    original = os.open

    def swap(name, *args, **kwargs):
        if name == 'a.gcode':
            parent.rename(root / 'moved')
            parent.mkdir()
            (parent / 'a.gcode').write_bytes(b'G2')
        return original(name, *args, **kwargs)

    monkeypatch.setattr(os, 'open', swap)
    response = client.post(url + '/files', json={'path': 'Parts/a.gcode'})
    assert response.status_code == 409
    assert response.json()['detail'] == 'This file changed while ODIN was reading it. Try again.'
    with engine.connect() as c:
        assert not c.scalar(text('SELECT count(*) FROM print_files'))


def test_second_data_mount_under_a_source_is_hidden(library, monkeypatch):
    root, client, url, actor, engine = library
    alias = root / 'private-data'
    alias.mkdir()
    (alias / 'a.gcode').write_bytes(b'G1')
    data = root.with_name('data')
    data.mkdir()
    original = os.stat
    monkeypatch.setattr(os, 'stat', lambda path, **kw: original(alias if str(path) == str(data) else path, **kw))
    assert client.get(url + '/browse').json()['entries'] == []
    assert client.get(url + '/browse?path=private-data').status_code == 404
    assert client.post(url + '/files', json={'path': 'private-data/a.gcode'}).status_code == 404


def test_read_only_token_refused_before_write_target_lookup(library):
    _, client, _, actor, _ = library
    actor.update(_auth_kind='user_api_token', _token_scopes=['read'])
    for method, suffix in [('POST',''), ('PATCH','/99999'), ('DELETE','/99999'), ('POST','/99999/files')]:
        assert client.request(method, URL + suffix, json={}).status_code == 403
