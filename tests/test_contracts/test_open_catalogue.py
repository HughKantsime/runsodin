"""Offline SpoolmanDB ingestion, catalogue administration, search and filament selection."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import httpx
import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from core.dependencies import get_current_user
from core.schema import bootstrap_database
from modules.inventory import open_catalogue as cat
from modules.inventory.models import FilamentLibrary
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_inventory_claim_acceptance import inventory_client

ROOT = '/api/filaments/open-catalogue'
ADMIN = {'id': 3, 'role': 'admin', 'group_id': None}
BLUE = dict(id='example_pla_blue_750_175', manufacturer='Example Works', name='Blue', material='PLA',
            density=1.24, diameter=1.75, weight=750, spool_weight=180, color_hex='aBcDeF80',
            extruder_temp=220, bed_temp=55, bed_temp_range=[50, 60], glow=False, translucent=True,
            finish='matte', pattern='new pattern', cost_per_gram=100, unexpected={'x': 1})
DUAL = dict(id='dual', manufacturer='Example Works', name='Blue', material='PLA', weight=500,
            color_hex=None, color_hexes=['00ff00', 'fF000080'], multi_color_direction='longitudinal')
OTHER = dict(id='other', manufacturer='Another', name='Blue', material='PETG')


def encoded(*rows):
    return json.dumps(rows).encode()


@pytest.fixture(autouse=True)
def data_directory(tmp_path, monkeypatch):
    monkeypatch.setenv('ODIN_DATA_DIR', str(tmp_path))
    monkeypatch.delenv('ODIN_ITAR_MODE', raising=False)


def as_admin(client):
    client.app.dependency_overrides[get_current_user] = lambda: ADMIN


def upload(client, raw):
    return client.post(ROOT + '/upload', content=raw, headers={'Content-Type': 'application/json'})


def test_reduced_entries_and_counts():
    entries, counts = cat.parse(encoded(BLUE, DUAL, dict(BLUE, name='Duplicate'),
        {'id': 'incomplete'}, dict(OTHER, density=True, diameter='1.75', bed_temp=700, glow=1, finish='bad\n')))
    assert counts == dict(entry_count=3, dropped_count=2, invalid_value_count=5)
    assert entries[0] == dict(id=BLUE['id'], manufacturer='Example Works', name='Blue', material='PLA',
        color_hex='ABCDEF', multi_color_hexes=None, multi_color_direction=None, density_g_cm3=1.24,
        diameter_mm=1.75, net_weight_g=750, empty_spool_weight_g=180, nozzle_temp_min_c=220,
        nozzle_temp_max_c=220, bed_temp_min_c=50, bed_temp_max_c=60, finish='matte', pattern='new pattern',
        translucent=True, glow=False)
    assert entries[1]['multi_color_hexes'] == ['00FF00', 'FF0000']
    assert entries[1]['color_hex'] == '00FF00' and entries[1]['multi_color_direction'] == 'longitudinal'
    assert all(entries[2][k] is None for k in ('density_g_cm3', 'diameter_mm', 'bed_temp_min_c', 'glow', 'finish'))


@pytest.mark.parametrize('raw', [b'{}', b'[]', b'[{}]', b'[{"id":"a","id":"b"}]', b'[NaN]', b'[Infinity]',
                                encoded(dict(BLUE, id='x'*201)), encoded(dict(BLUE, manufacturer='\ud800'))])
def test_refused_files(raw):
    with pytest.raises(ValueError):
        cat.parse(raw)


def test_parser_limits(monkeypatch):
    monkeypatch.setattr(cat, 'MAX_ENTRIES', 1)
    with pytest.raises(cat.TooLarge, match='16 MB'):
        cat.parse(encoded(BLUE, DUAL))
    with pytest.raises(ValueError, match='list'):
        cat.parse(b'[null,null]')
    monkeypatch.setattr(cat, 'MAX_BYTES', 10)
    with pytest.raises(cat.TooLarge):
        cat.parse(encoded(BLUE))


@pytest.mark.parametrize('raw', [b'[{},{}]', b'[[[[[[]]]]]]'])
def test_structural_caps_precede_json_decode(raw, monkeypatch):
    monkeypatch.setattr(cat, 'MAX_ENTRIES', 1)
    monkeypatch.setattr(json, 'loads', lambda *a, **kw: pytest.fail('decoded before checking cap'))
    with pytest.raises(cat.TooLarge, match='16 MB'):
        cat.parse(raw)


def test_catalogue_byte_limit():
    assert cat.MAX_BYTES == 16 * 1024 * 1024


def test_multicolor_without_direction_retains_first_color():
    entries, counts = cat.parse(encoded(dict(DUAL, multi_color_direction=None)))
    assert entries[0]['color_hex'] == '00FF00'
    assert entries[0]['multi_color_hexes'] is None
    assert entries[0]['multi_color_direction'] is None
    assert counts['invalid_value_count'] == 1


def test_invalid_optional_fields_leave_other_values_available():
    row = dict(BLUE, multi_color_direction=' ', extruder_temp_range=[250, 180],
               bed_temp_range=[1, True], color_hexes=['ABCDEF', 'broken'],
               color_hex='12345678aa', pattern='p'*33)
    entries, counts = cat.parse(encoded(row))
    assert counts['invalid_value_count'] == 6
    assert entries[0]['color_hex'] is None and entries[0]['pattern'] is None
    assert entries[0]['nozzle_temp_min_c'] == entries[0]['nozzle_temp_max_c'] == 220
    assert entries[0]['bed_temp_min_c'] == entries[0]['bed_temp_max_c'] == 55


def test_upload_checks_media_type_and_size(inventory_client, monkeypatch):
    as_admin(inventory_client)
    assert inventory_client.post(ROOT + '/upload', content='{}', headers={'Content-Type': 'text/plain'}).status_code == 415
    monkeypatch.setattr(cat, 'MAX_BYTES', 8)
    assert upload(inventory_client, b'123456789').status_code == 413
    assert not cat._path().exists()


@pytest.mark.parametrize('role,org', [('operator', None), ('admin', 1), ('viewer', None)])
def test_load_permissions(inventory_client, role, org, monkeypatch):
    monkeypatch.setattr(cat, 'fetch', lambda: pytest.fail('unauthorized download'))
    inventory_client.app.dependency_overrides[get_current_user] = lambda: dict(ADMIN, role=role, group_id=org)
    assert upload(inventory_client, encoded(BLUE)).status_code == 403
    assert inventory_client.post(ROOT + '/fetch').status_code == 403
    assert inventory_client.delete(ROOT).status_code == 403
    assert inventory_client.get(ROOT).json() == {'loaded': False, 'download_allowed': True}
    if role == 'viewer':
        assert inventory_client.get(ROOT + '/search').status_code == 403
        assert inventory_client.post(ROOT + '/add', json={'id': BLUE['id']}).status_code == 403


def test_status_search_reload_remove(inventory_client, monkeypatch):
    client = inventory_client
    as_admin(client)
    assert client.get(ROOT + '/search').json() == {'loaded': False, 'entries': []}
    raw = encoded(BLUE, OTHER, DUAL, dict(DUAL, diameter=2.85, id='wide'), dict(DUAL, diameter=1.75, id='thin'))
    header = upload(client, raw).json()
    assert client.get(ROOT).json() == {**header, 'download_allowed': True}
    assert header['sha256'] == hashlib.sha256(raw).hexdigest() and header['source'] == 'upload'
    path = cat._path()
    assert path.stat().st_mode & 0o777 == 0o600
    assert upload(client, b'[]').status_code == 400
    assert client.get(ROOT).json() == {**header, 'download_allowed': True}
    client.app.dependency_overrides[get_current_user] = lambda: dict(ADMIN, role='operator')
    # A second worker's first search opens the file once.
    monkeypatch.setattr(cat, '_cache_key', None)
    opens = []
    original = Path.open
    def counted(self, *args, **kwargs):
        if self == path:
            opens.append(self)
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', counted)
    for _ in range(20):
        result = client.get(ROOT + '/search', params={'q': 'bluE  woRks', 'material': 'pla'}).json()
        assert [r['id'] for r in result['entries']] == ['thin', 'wide', 'dual', BLUE['id']]
    assert opens == [path]
    assert client.get(ROOT + '/search', params={'limit': 1}).json()['entries'][0]['id'] == 'other'
    for limit in (0, 51):
        assert client.get(ROOT + '/search', params={'limit': limit}).status_code == 422
    as_admin(client)
    assert upload(client, encoded(OTHER)).status_code == 200
    assert [r['id'] for r in client.get(ROOT + '/search').json()['entries']] == ['other']
    assert len(opens) == 2
    assert client.delete(ROOT).status_code == 200 and not path.exists()
    assert client.get(ROOT + '/search').json() == {'loaded': False, 'entries': []}


def test_failed_publication_keeps_previous(review_db, monkeypatch):
    header = cat.load(review_db, encoded(BLUE), 'upload')
    def failed_commit():
        assert cat.status() == header
        raise RuntimeError('unavailable')
    monkeypatch.setattr(review_db, 'commit', failed_commit)
    with pytest.raises(RuntimeError):
        cat.load(review_db, encoded(OTHER), 'upload')
    review_db.rollback()
    assert cat.status() == header
    assert len(list(cat._path().parent.glob('open-filament-catalogue*'))) == 1


def audit_actions(db):
    return db.execute(text("SELECT action FROM audit_logs WHERE action LIKE 'filament.open_catalogue_%' ORDER BY id")).scalars().all()


def test_replace_failure_records_both_audits_and_keeps_file(review_db, monkeypatch):
    header = cat.load(review_db, encoded(BLUE), 'upload')
    committed = []
    event.listen(review_db, 'after_commit', lambda _: committed.append(True))

    def fail_replace(*_):
        assert committed == [True]
        raise OSError('replace failed')

    monkeypatch.setattr(cat.os, 'replace', fail_replace)
    with pytest.raises(OSError, match='replace failed'):
        cat.load(review_db, encoded(OTHER), 'fetch')
    assert committed == [True, True]
    assert audit_actions(review_db)[-2:] == ['filament.open_catalogue_loaded', 'filament.open_catalogue_load_failed']
    assert cat.status() == header


def test_remove_audits_before_unlink(inventory_client, review_db, monkeypatch):
    as_admin(inventory_client)
    upload(inventory_client, encoded(BLUE))
    path = cat._path()
    visible_at_commit = []
    event.listen(review_db, 'after_commit', lambda _: visible_at_commit.append(path.exists()))
    unlink = Path.unlink

    def fail_unlink(target, **kwargs):
        if target == path:
            raise OSError('unlink failed')
        return unlink(target, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'unlink', fail_unlink)
        with pytest.raises(OSError, match='unlink failed'):
            inventory_client.delete(ROOT)
    assert path.exists() and visible_at_commit == [True, True]
    assert audit_actions(review_db)[-2:] == ['filament.open_catalogue_removed', 'filament.open_catalogue_remove_failed']
    assert inventory_client.delete(ROOT).status_code == 200
    assert visible_at_commit == [True, True, True] and not path.exists()


@pytest.mark.parametrize('damage', ['json', 'entries', 'header', 'header_type', 'row_key', 'row_type', 'extra_field'])
def test_corrupt_file_is_unavailable_until_replaced(inventory_client, caplog, damage):
    client = inventory_client
    as_admin(client)
    upload(client, encoded(BLUE))
    path = cat._path()
    stored = json.loads(path.read_bytes())
    if damage == 'entries':
        del stored['entries']
    elif damage == 'header':
        del stored['header']['source']
    elif damage == 'header_type':
        stored['header']['loaded'] = 1
    elif damage == 'row_key':
        del stored['entries'][0]['color_hex']
    elif damage == 'row_type':
        stored['entries'][0]['density_g_cm3'] = {'bad': 'private-catalogue-content'}
    elif damage == 'extra_field':
        stored['entries'][0]['is_custom'] = False
    path.write_text('private-catalogue-content' if damage == 'json' else json.dumps(stored))
    with caplog.at_level('WARNING', logger=cat.__name__):
        assert client.get(ROOT).json() == {'loaded': False, 'corrupt': True, 'download_allowed': True}
        assert client.get(ROOT + '/search').json() == {'loaded': False, 'entries': []}
        assert client.post(ROOT + '/add', json={'id': BLUE['id']}).status_code == 404
    warnings = [r for r in caplog.records if r.name == cat.__name__]
    assert len(warnings) == 1 and 'private-catalogue-content' not in caplog.text
    assert upload(client, encoded(OTHER)).status_code == 200
    assert client.get(ROOT).json()['loaded'] is True
    assert client.get(ROOT + '/search').json()['entries'][0]['id'] == OTHER['id']


def test_static_routes_through_inventory_router(inventory_client):
    client = inventory_client
    as_admin(client)
    assert upload(client, encoded(BLUE)).status_code == 200
    assert client.get(ROOT).json()['entry_count'] == 1
    assert client.get(ROOT + '/search').json()['entries'][0]['id'] == BLUE['id']
    response = client.delete(ROOT)
    assert response.status_code == 200 and response.json() == {'loaded': False}
    assert client.get(ROOT).json()['loaded'] is False


def test_add_preserves_edits(inventory_client, review_db):
    client = inventory_client
    as_admin(client)
    assert upload(client, encoded(BLUE, DUAL)).status_code == 200
    client.app.dependency_overrides[get_current_user] = lambda: dict(ADMIN, role='operator')
    def add(key):
        return client.post(ROOT + '/add', json={'id': key})
    created = add(BLUE['id']).json()
    assert created['existing'] is False and created['external_id'] == BLUE['id']
    row = review_db.get(FilamentLibrary, created['id'])
    expected = cat.parse(encoded(BLUE))[0][0]
    for key, value in expected.items():
        column = {'id': 'external_id', 'manufacturer': 'brand'}.get(key, key)
        assert getattr(row, column) == value
    assert row.cost_per_gram is None and row.is_custom
    assert review_db.execute(text('SELECT multi_color_hexes IS NULL FROM filament_library WHERE id=:id'),
                             {'id': row.id}).scalar()
    row.cost_per_gram = .04
    row.name = 'Locally edited'
    review_db.commit()
    again = add(BLUE['id']).json()
    assert again['existing'] and again['id'] == created['id'] and again['name'] == row.name
    assert again['cost_per_gram'] == .04
    assert add('dual').json()['multi_color_hexes'] == ['00FF00', 'FF0000']
    assert add('missing').status_code == 404
    for invalid in (True, 1, 'x'*201):
        assert add(invalid).status_code == 422
    for invalid in (True, 'not a number'):
        assert client.patch('/api/filaments/' + str(row.id), json={'density_g_cm3': invalid}).status_code == 422


def test_download_url():
    assert cat.URL == 'https://donkie.github.io/SpoolmanDB/filaments.json'


@pytest.mark.parametrize('address', ['127.0.0.1', '192.168.1.10'])
def test_fetch_destination_policy(address, monkeypatch):
    monkeypatch.setattr(cat, 'URL', f'https://{address}/filaments.json')
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: pytest.fail('opened a client for a private address'))
    with pytest.raises(cat.DownloadError, match='public address'):
        cat.fetch()


def test_itar_before_resolution(inventory_client, monkeypatch):
    as_admin(inventory_client)
    monkeypatch.setenv('ODIN_ITAR_MODE', '1')
    monkeypatch.setattr(cat, '_resolve_and_pin', lambda *_: pytest.fail('ITAR download attempted DNS'))
    refusal = inventory_client.post(ROOT + '/fetch')
    assert refusal.status_code == 403
    assert refusal.json()['detail'] == 'Not available in ITAR mode. Upload the file instead.'
    status = inventory_client.get(ROOT)
    assert status.json() == {'loaded': False, 'download_allowed': False}
    assert 'X-Catalogue-Download-Allowed' not in status.headers
    assert upload(inventory_client, encoded(BLUE)).status_code == 200


@pytest.fixture
def local_server(monkeypatch):
    """Serve a local WSGI application through HTTPX, with no listening socket or external DNS."""
    calls = []
    replies = []
    def app(environ, respond):
        calls.append(environ)
        status, headers, chunks = replies.pop(0)
        respond(status, headers)
        return chunks
    client = httpx.Client
    def connect(**options):
        assert options['trust_env'] is False and options['follow_redirects'] is False
        assert 0 < options['timeout'].connect <= 10 and 0 < options['timeout'].read <= 30
        return client(transport=httpx.WSGITransport(app=app), **options)
    monkeypatch.setattr(cat, 'URL', 'https://8.8.8.8/filaments.json')
    monkeypatch.setattr(httpx, 'Client', connect)
    return calls, replies


def test_fetch_and_upload_audit_counts(inventory_client, review_db, local_server):
    calls, replies = local_server
    raw = encoded(BLUE, dict(DUAL, glow=1), {})
    replies.append(('200 OK', [], [raw[:23], raw[23:]]))
    as_admin(inventory_client)
    assert upload(inventory_client, raw).status_code == 200
    header = inventory_client.post(ROOT + '/fetch').json()
    assert header['source'] == 'fetch' and header['sha256'] == hashlib.sha256(raw).hexdigest()
    assert len(calls) == 1
    request = calls[0]
    assert (request['REQUEST_METHOD'], request['PATH_INFO'], request['QUERY_STRING'], request['HTTP_USER_AGENT']) == (
        'GET', '/filaments.json', '', 'ODIN')
    assert 'HTTP_COOKIE' not in request and 'HTTP_AUTHORIZATION' not in request
    details = review_db.execute(text("SELECT details FROM audit_logs WHERE action='filament.open_catalogue_loaded'")).scalars()
    assert [json.loads(d) if isinstance(d, str) else d for d in details] == [
        dict(entry_count=2, dropped_count=1, invalid_value_count=1, _writer='system')] * 2


def test_download_total_deadline(local_server, monkeypatch):
    _, replies = local_server
    clock = 0
    monkeypatch.setattr(cat, 'monotonic', lambda: clock, raising=False)

    def drip():
        nonlocal clock
        for _ in range(13):
            clock += 10
            yield b' '
        pytest.fail('kept reading beyond 120 seconds')

    replies.append(('200 OK', [], drip()))
    with pytest.raises(cat.DownloadError, match=r'^The download took too long\. Try again or upload the file\.$'):
        cat.fetch()


def test_download_deadline_includes_final_read(local_server, monkeypatch):
    _, replies = local_server
    clock = 0
    monkeypatch.setattr(cat, 'monotonic', lambda: clock)

    def delayed_end():
        nonlocal clock
        clock = 119
        yield b'[]'
        clock = 121

    replies.append(('200 OK', [], delayed_end()))
    with pytest.raises(cat.DownloadError, match='The download took too long'):
        cat.fetch()


def test_fetch_failures_do_not_publish(inventory_client, local_server, monkeypatch):
    calls, replies = local_server
    as_admin(inventory_client)
    replies.append(('302 Found', [('Location', '/elsewhere')], [b'']))
    assert inventory_client.post(ROOT + '/fetch').status_code == 502
    assert len(calls) == 1
    def oversized():
        yield b'12345'
        yield b'67890'
        pytest.fail('kept reading after cap')
    monkeypatch.setattr(cat, 'MAX_BYTES', 8)
    replies.append(('200 OK', [], oversized()))
    assert inventory_client.post(ROOT + '/fetch').status_code == 413
    def timeout():
        yield b'['
        raise httpx.ReadTimeout('synthetic')
    replies.append(('200 OK', [], timeout()))
    response = inventory_client.post(ROOT + '/fetch')
    assert response.status_code == 502 and 'timed out' in response.json()['detail']
    assert not cat._path().exists()


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_racing_adds(native_engine):
    bootstrap_database(native_engine)
    with Session(native_engine) as db:
        cat.load(db, encoded(BLUE), 'upload')
    barrier = Barrier(2)
    def contender():
        with Session(native_engine) as db:
            event.listen(db, 'before_flush', lambda *_: barrier.wait(timeout=10), once=True)
            return cat.add(db, BLUE['id'])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: contender(), range(2)))
    assert sorted(r['existing'] for r in results) == [False, True]
    assert results[0]['id'] == results[1]['id']
    with Session(native_engine) as db:
        assert db.query(FilamentLibrary).filter_by(external_id=BLUE['id']).count() == 1


def test_https_download_pins_one_lookup_and_sends_only_get(tmp_path, monkeypatch):
    """Real HTTPS exchange over a local socket pair, including hostname verification and SNI."""
    from http.server import BaseHTTPRequestHandler
    import socket
    import ssl
    import subprocess

    import httpcore
    from httpcore._backends.sync import SyncStream
    from core import webhook_utils

    host = 'catalogue.test'
    monkeypatch.setattr(cat, 'URL', f'https://{host}/filaments.json')
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.invalid:1')
    cert, key = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', f'/CN={host}', '-addext', f'subjectAltName=DNS:{host}',
                    '-out', str(cert), '-keyout', str(key)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(cert, key)
    sni = []
    server_tls.set_servername_callback(lambda sock, name, ctx: sni.append(name))
    trust = ssl.create_default_context(cafile=str(cert))
    client = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: client(verify=trust, **kwargs))

    resolutions = []
    def lookup(name, port, *args, **kwargs):
        resolutions.append((name, port))
        assert resolutions == [(host, 443)]
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('8.8.8.8', port))]
    monkeypatch.setattr(webhook_utils, '_real_getaddrinfo', lookup)
    raw = encoded(BLUE)
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers))
            self.send_response(200)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    left, right = socket.socketpair()
    with left, right:
        right.settimeout(5)
        def connect(self, host, port, **kwargs):
            assert socket.getaddrinfo(host, port)[0][4] == ('8.8.8.8', 443)
            return SyncStream(left)
        monkeypatch.setattr(httpcore.SyncBackend, 'connect_tcp', connect)
        def serve():
            with server_tls.wrap_socket(right, server_side=True) as conn:
                Handler(conn, ('127.0.0.1', 0), None)
        with ThreadPoolExecutor(max_workers=1) as pool:
            server = pool.submit(serve)
            assert cat.fetch() == raw
            server.result(timeout=5)
    assert sni == [host] and len(requests) == 1
    path, headers = requests[0]
    assert path == '/filaments.json' and headers['Host'] == host and headers['User-Agent'] == 'ODIN'
    assert 'Authorization' not in headers and 'Cookie' not in headers
