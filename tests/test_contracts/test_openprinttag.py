"""OpenPrintTag vectors built locally from the format description (no tag capture)."""
import base64
import json
import struct
from uuid import UUID

import pytest
from sqlalchemy import text

from modules.inventory.openprinttag import TagError, decode, decode_payload

from tests.test_contracts.test_spool_tags import tag_env  # noqa: F401

UID = 'E0040108662F6FBC'
INSTANCE = UUID('7301b8e2-2bec-43e8-9124-fc7d090989ba')
MIME = b'application/vnd.openprinttag'
SAMPLE = {0: INSTANCE.bytes, 8: 0, 9: 0, 10: 'PLA Galaxy Black', 11: 'Prusament',
          14: 1739371290, 16: 1000, 17: 1012, 18: 100, 19: bytes.fromhex('3d3e3d'),
          28: [23], 34: 205, 35: 220, 37: 40, 38: 60, 41: 20}


def head(kind, n):
    if n < 24:
        return bytes([kind * 32 + n])
    for info, width in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 256 ** width:
            return bytes([kind * 32 + info]) + n.to_bytes(width, 'big')


def cbor(v):
    if type(v) is int:
        return head(0, v) if v >= 0 else head(1, -1 - v)
    if isinstance(v, bytes):
        return head(2, len(v)) + v
    if isinstance(v, str):
        raw = v.encode()
        return head(3, len(raw)) + raw
    if isinstance(v, dict):
        return head(5, len(v)) + b''.join(cbor(k) + cbor(value) for k, value in v.items())
    if isinstance(v, list):
        return head(4, len(v)) + b''.join(map(cbor, v))
    if type(v) is float:
        return b'\xfb' + struct.pack('>d', v)
    return {True: b'\xf5', False: b'\xf4', None: b'\xf6'}[v]


def record(data, flags=0xd2, mime=MIME):
    return bytes([flags, len(mime)]) + len(data).to_bytes(1 if flags & 16 else 4, 'big') + mime + data


def memory(data, *, prefix=b'', long=False):
    size = b'\xff' + len(data).to_bytes(2, 'big') if long or len(data) >= 255 else bytes([len(data)])
    return b'\xe1\x40\x28\x01' + prefix + b'\x03' + size + data


def payload(main=SAMPLE, aux=None):
    data = cbor(main)
    if aux is None:
        return cbor({}) + data
    start = 20
    meta = cbor({3: len(aux), 2: start + len(data), 1: len(data), 0: start})
    return meta.ljust(start, b'\0') + data + aux


def test_sample_memory_and_phone_payload():
    p = payload(aux=cbor({0: 212}))
    result = decode(memory(record(p)), UID)
    assert result == decode_payload(p, UID) == {
        'material_class': 0, 'instance_uuid': str(INSTANCE), 'brand': 'Prusament',
        'name': 'PLA Galaxy Black', 'material_type': 0, 'material': 'PLA', 'pattern': 'sparkle',
        'tags': [23], 'glow': False, 'translucent': False, 'color_hex': '3D3E3D',
        'nominal_weight_g': 1000, 'actual_weight_g': 1012, 'net_weight_g': 1012,
        'empty_spool_weight_g': 100, 'consumed_weight_g': 212, 'remaining_weight_g': 800,
        'nozzle_temp_min_c': 205, 'nozzle_temp_max_c': 220, 'bed_temp_min_c': 40,
        'bed_temp_max_c': 60, 'chamber_temp_c': 20, 'diameter_assumed': True,
        'diameter_mm': 1.75, 'manufactured_date': 1739371290, 'ignored_values': 0,
    }


def test_record_and_region_layout():
    aux = b'\xbf\x00\x18\x64\xff\x00'
    p = payload({16: 500, 10: 'Roll', 9: 987, 8: 0, 99: [True, False, None]}, aux)
    first = record(b'hi', flags=0x91, mime=b'T')
    result = decode(memory(first + record(p, flags=0x42), prefix=b'\x00\xfd\x02hi', long=True), UID)
    assert result['remaining_weight_g'] == 400
    assert result['material_type'] == 987 and result['material'] is None
    assert result['ignored_values'] == 0
    assert decode_payload(cbor({}) + cbor({8: 0}) + bytes(8), UID)['material_class'] == 0


@pytest.mark.parametrize('main', [
    b'\xff', cbor('text'), cbor({8: 1}), cbor({8: True}), cbor({}),
    b'\xa2\x08\x00\x09\xc0\x00', b'\xa2\x08\x00\x0b\x61\xff',
    cbor({8: 0, 99: [[[[0]]]]}), cbor({8: 0, 99: [0] * 33}),
    cbor({i: 0 for i in range(129)}),
    b'\xbf' + b''.join(cbor(i) + cbor(0) for i in range(129)) + b'\xff',
    cbor({8: 0}) + b'\x01', cbor({8: 0, 99: bytes(512)}),
    b'\xa2\x08\x00\x08\x00', b'\xa1\x81\x00\x00',
])
def test_malformed_main(main):
    with pytest.raises(TagError):
        decode_payload(cbor({}) + main, UID)


@pytest.mark.parametrize('meta', [{0: 200}, {0: 0}, {2: 200},
                                  {0: 10, 1: 5, 2: 11}, {0: False}, {3: 1}, {1: 0}])
def test_invalid_regions(meta):
    with pytest.raises(TagError):
        decode_payload(cbor(meta).ljust(10, b'\0') + cbor({8: 0}) + cbor({}), UID)


def test_declared_main_size_limit_includes_padding():
    main = cbor({8: 0})
    assert decode_payload(cbor({1: 512}) + main.ljust(512, b'\0'), UID)['material_class'] == 0
    with pytest.raises(TagError, match='exceeds 512 bytes'):
        decode_payload(cbor({1: 513}) + main.ljust(513, b'\0'), UID)


@pytest.mark.parametrize('data', [
    b'bad!', memory(record(payload(), mime=b'text/plain')), memory(record(payload(), flags=0xf2)),
    memory(record(payload(), flags=0x92)), memory(record(payload(), flags=0x52)),
    memory(b'\xd2\x05\xffhi'), bytes(8193),
])
def test_bad_memory(data):
    with pytest.raises(TagError):
        decode(data, UID)


def test_all_limits_at_boundary():
    assert decode(memory(record(payload())).ljust(8192, b'\0'), UID)['name'] == SAMPLE[10]
    assert decode_payload((cbor({0: 8189}).ljust(8189, b'\0') + cbor({8: 0})), UID)['material_class'] == 0
    with pytest.raises(TagError):
        decode_payload(bytes(8193), UID)
    for main in (cbor({i: 0 for i in range(128)}), cbor({8: 0, 99: [0] * 32}),
                 cbor({8: 0, 99: [[[0]]]}), cbor({8: 0}).ljust(512, b'\0')):
        assert decode_payload(cbor({}) + main, UID)['material_class'] == 0
    with pytest.raises(TagError, match=r"^The tag's section table is too large\.$"):
        decode_payload(cbor({99: bytes(512)}) + cbor({8: 0}), UID)


def test_undeclared_section_with_long_padding():
    main = cbor({8: 0, 10: 'A' * 13, 9: 0})
    assert decode_payload(cbor({}) + main + bytes(600), UID)['name'] == 'A' * 13
    with pytest.raises(TagError, match='unexpected data'):
        decode_payload(cbor({}) + main + bytes(599) + b'x', UID)


def test_every_truncation_obeys_region_bounds():
    main = cbor(SAMPLE)
    aux = b'\xbf\x00\x18\x64\xff'
    declared = payload(aux=aux)
    main_end = len(declared) - len(aux)
    main_only = dict(decode_payload(payload(), UID), ignored_values=1)
    implicit_aux = cbor({0: 20, 2: 20 + len(main)}).ljust(20, b'\0') + main + aux
    for p in (payload(), declared, implicit_aux):
        m = memory(record(p))
        for decoder, vector in ((decode_payload, p), (decode, m)):
            for end in range(len(vector)):
                if decoder is decode_payload and p == declared and end >= main_end:
                    assert decoder(vector[:end], UID) == main_only
                else:
                    with pytest.raises(TagError):
                        decoder(vector[:end], UID)


@pytest.mark.parametrize('flag,direction', [(29, 'coaxial'), (28, 'longitudinal'), (99, None)])
def test_numbers_colours_and_finishes(flag, direction):
    main = {8: 0, 9: 42, 14: -23, 19: b'\xaa\xbb\xcc\x80', 20: b'\x01\x02\x03',
            28: [16, 19, 24, 57, flag], 29: 1.24, 58: 90, 4: 123, 52: 'PA612', 36: 180}
    result = decode_payload(payload(main), UID)
    assert result['material'] is None and result['material_type'] == 42
    assert result['tags'][-1] == flag
    assert result['color_hex'] == 'AABBCC'
    if direction:
        assert result['multi_color_hexes'] == ['AABBCC', '010203']
        assert result['multi_color_direction'] == direction
    else:
        assert 'multi_color_hexes' not in result
    assert result['ignored_values'] == int(not direction)
    assert (result['finish'], result['pattern'], result['glow'], result['translucent']) == ('matte', 'marble', True, True)
    assert result['manufactured_date'] == -23 and result['drying_hours'] == 1.5
    assert result['gtin'] == 123 and result['preheat_temp_c'] == 180
    assert result['density_g_cm3'] == 1.24


@pytest.mark.parametrize('marker,fmt', [(0xf9, '>e'), (0xfa, '>f'), (0xfb, '>d')])
def test_float_widths(marker, fmt):
    p = b'\xa0\xa2\x08\x00\x18\x1e' + bytes([marker]) + struct.pack(fmt, 2.75)
    result = decode_payload(p, UID)
    assert result['diameter_mm'] == 2.75 and not result['diameter_assumed']


@pytest.mark.parametrize('field,value', [(10, 'a'*64), (11, 'b'*32), (52, 'z'*8), (10, 'a\nb'),
    (16, -1), (17, True), (18, 100001), (30, 6), (29, float('nan')), (36, float('inf')),
    (34, 150.2), (35, 601), (58, 14401), (28, list(range(17))), (19, bytes(5)),
    *((key, value) for key in (10, 11, 52) for value in (42, [1], b'PLA'))])
def test_bad_field_is_dropped_and_counted(field, value):
    result = decode_payload(payload({8: 0, field: value}), UID)
    assert result['ignored_values'] == 1
    if field in (10, 11, 52):
        assert {10: 'name', 11: 'brand', 52: 'material_abbreviation'}[field] not in result
    if field == 30:
        assert 'diameter_mm' not in result and not result['diameter_assumed']


@pytest.mark.parametrize('low,high,prefix', [(34, 35, 'nozzle'), (37, 38, 'bed')])
def test_reversed_temperature_pair_is_dropped_and_counted(low, high, prefix):
    result = decode_payload(payload({8: 0, low: 150, high: 100}), UID)
    assert result['ignored_values'] == 2
    assert f'{prefix}_temp_min_c' not in result and f'{prefix}_temp_max_c' not in result


@pytest.mark.parametrize('aux', [b'garbage', b'\xff', b'\xa1\x00\x19\x01', cbor([1]), cbor({0: 1001}), cbor({0: -1}), cbor({0: True}),
                                  cbor({0: 10}) + b'x'])
def test_unusable_aux_preserves_main(aux):
    result = decode_payload(payload({8: 0, 16: 1000}, aux), UID)
    assert result['net_weight_g'] == 1000 and result['remaining_weight_g'] is None
    assert result['ignored_values'] == 1


@pytest.mark.parametrize('data', [
    bytes.fromhex('a202080304 a10800 a10018'),  # four bytes declared, three present
    cbor({2: 100, 3: 4}) + cbor({8: 0}),  # aux starts beyond the payload
    cbor({1: 3, 2: 9, 3: 1}) + cbor({8: 0}),  # aux points inside the declared main region
], ids=['short-region', 'offset-outside-payload', 'overlapping-main'])
def test_invalid_declared_aux_preserves_main(data):
    assert decode_payload(data, UID) == dict(decode_payload(payload({8: 0}), UID), ignored_values=1)


@pytest.mark.parametrize('available', [508, 512])
def test_undeclared_aux_map_must_finish_within_read_limit(available):
    data = cbor({2: 6}) + cbor({8: 0}) + bytes.fromhex('a100590200') + bytes(available)
    with pytest.raises(TagError, match='exceeds 512 bytes'):
        decode_payload(data, UID)


def test_binary_uuid_and_resin_reason():
    # RFC 4122 version 5 over the namespace bytes and the 8 UID bytes; checked independently by Dev.
    expected = 'bf63e92d-9ca5-53d7-9fab-ffdd0240c585'
    for uid in (UID, 'BC:6F:2F:66:08:01:04:E0'):
        assert decode_payload(payload({8: 0}), uid)['instance_uuid'] == expected
    with pytest.raises(TagError, match='This tag describes resin, not filament.'):
        decode_payload(payload({8: 1}), UID)


def test_seven_byte_uid_only_loses_derived_uuid():
    result = decode_payload(payload({8: 0, 10: 'Roll'}), '04112233445566')
    assert result['name'] == 'Roll' and result['ignored_values'] == 1
    assert 'instance_uuid' not in result


def scan_body(uid=UID, main=SAMPLE, aux=cbor({0: 312}), phone=False):
    p = payload(main, aux)
    return {'uid': uid, 'payload_b64': base64.b64encode(p if phone else memory(record(p))).decode(),
            'format': 'openprinttag-ndef' if phone else 'openprinttag'}


def test_pctg_tag_keeps_its_material():
    assert decode_payload(payload({8: 0, 9: 6}), UID)['material'] == 'PCTG'


@pytest.mark.parametrize('material', ['PCL', 42])
def test_unknown_typed_material_refused(tag_env, material):
    response = tag_env['client'].post('/api/tags/create-from-scan', headers=tag_env['session']('op1', 'operator'),
                                      json={**scan_body(main={8: 0}), 'create_filament': True, 'material': material})
    assert response.status_code == 422
    error, = response.json()['detail']
    assert error['loc'] == ['body', 'material']
    assert error['type'] == 'value_error'
    assert error['msg'] == 'Value error, Choose a listed material.'


def test_reader_filament_uses_add_filament_validation(tag_env):
    from modules.inventory.routes.drying_logs import router as filament_router
    from modules.inventory.spool_tags import last_scan_store

    client = tag_env['client']
    client.app.include_router(filament_router, prefix='/api')
    op = tag_env['session']('op1', 'operator')
    # Exercise validation at the create boundary, independently of the decoder's bounds.
    invalid = {'diameter_mm': 6}
    added = client.post('/api/filaments', headers=op, json={'brand': 'Test', 'name': 'Roll', **invalid})
    assert added.status_code == 422 and 'diameter_mm' in added.text
    tag = {**decode_payload(payload(), UID), **invalid}
    scan = last_scan_store.record(1, 'bench', UID, tag=tag)
    created = client.post('/api/tags/create-from-scan', headers=op, json={
        'reader_id': 'bench', 'expected_scanned_at': scan['scanned_at'], 'create_filament': True,
    })
    assert created.status_code == 422 and 'diameter_mm' in created.text
    with tag_env['engine'].connect() as db:
        assert db.scalar(text('SELECT count(*) FROM filament_library')) == 1


def test_create_from_tag_stores_same_filament_as_add(tag_env):
    from modules.inventory.routes.drying_logs import router as filament_router

    client = tag_env['client']
    client.app.include_router(filament_router, prefix='/api')
    op = tag_env['session']('op1', 'operator')
    main = {8: 0, 9: 0, 10: 'Roll', 11: 'Maker', 16: 500, 19: bytes.fromhex('12ab34'), 28: [16]}
    created = client.post('/api/tags/create-from-scan', headers=op, json={**scan_body(main=main), 'create_filament': True})
    added = client.post('/api/filaments', headers=op, json={
        'brand': 'Maker', 'name': 'Roll', 'material': 'PLA', 'color_hex': '12AB34', 'net_weight_g': 500,
        'diameter_mm': 1.75, 'finish': 'matte', 'glow': False, 'translucent': False,
    })
    assert created.status_code == 201 and added.status_code == 200
    with tag_env['engine'].connect() as db:
        def row(fid):
            fields = db.execute(text('SELECT * FROM filament_library WHERE id=:id'), {'id': fid}).mappings().one()
            return {k: v for k, v in fields.items() if k not in ('id', 'created_at')}
        from_tag = row(created.json()['filament_id'])
        assert from_tag == row(added.json()['id'])
        assert from_tag['cost_per_gram'] is None


@pytest.mark.parametrize('choices,weights', [
    ({}, (1012, 700, 100)),
    ({'initial_weight_g': None, 'remaining_weight_g': None, 'spool_weight_g': None}, (None, None, None)),
    ({'initial_weight_g': None, 'remaining_weight_g': 1500}, (None, 1500, 100)),
])
def test_only_absent_weight_keys_use_defaults(tag_env, choices, weights):
    created = tag_env['client'].post('/api/tags/create-from-scan', headers=tag_env['session']('op1', 'operator'),
                                     json={**scan_body(), 'filament_id': 1, **choices})
    assert created.status_code == 201
    with tag_env['engine'].connect() as db:
        assert db.execute(text('SELECT initial_weight_g, remaining_weight_g, spool_weight_g FROM spools WHERE id=:id'),
                          {'id': created.json()['spool_id']}).one() == weights


def test_reader_requires_reviewed_timestamp(tag_env):
    client = tag_env['client']
    op = tag_env['session']('op1', 'operator')
    assert client.post('/api/tags/scan', headers=op, json={**scan_body(), 'reader_id': 'bench'}).status_code == 200
    created = client.post('/api/tags/create-from-scan', headers=op, json={'reader_id': 'bench', 'filament_id': 1})
    assert created.status_code == 422 and 'expected_scanned_at' in created.text


@pytest.mark.parametrize('use_token,reader,stored', [
    (False, None, None), (True, None, 'default'), (False, 'bench', 'bench'),
])
def test_only_reader_scans_enter_last_scan_store(tag_env, use_token, reader, stored):
    client = tag_env['client']
    session = tag_env['session']('op1', 'operator')
    actor = tag_env['mint'](2, ['write:tag_scan']) if use_token else session
    body = scan_body()
    if reader is not None:
        body['reader_id'] = reader
    result = client.post('/api/tags/scan', headers=actor, json=body)
    assert result.status_code == 200 and result.json()['tag']['remaining_weight_g'] == 700
    latest = client.get('/api/tags/last-scan', headers=session).json()
    if stored is None:
        assert latest is None
    else:
        assert latest['reader_id'] == stored and latest['tag'] == result.json()['tag']


def test_create_from_reader_and_session_boundaries(tag_env):
    client = tag_env['client']
    op = tag_env['session']('op1', 'operator')
    other = tag_env['session']('op2', 'operator')
    viewer = tag_env['session']('view1', 'viewer')
    reader = tag_env['mint'](2, ['write:tag_scan'])
    url = '/api/tags/create-from-scan'
    scan = client.post('/api/tags/scan', json={**scan_body(), 'reader_id': 'bench'}, headers=reader)
    assert scan.status_code == 200 and scan.json()['tag']['remaining_weight_g'] == 700
    from core.middleware.idempotency import _response_is_cacheable
    from starlette.responses import Response
    assert scan.headers['cache-control'] == 'private, no-store'
    # Exercise the live replay-cache policy on precisely the response headers and bytes.
    assert not _response_is_cacheable(Response(scan.content, headers=scan.headers), scan.content)[0]
    latest_response = client.get('/api/tags/last-scan?reader_id=bench', headers=op)
    assert latest_response.headers['cache-control'] == 'private, no-store'
    latest = latest_response.json()
    assert latest['tag'] == scan.json()['tag']
    body = {'reader_id': 'bench', 'filament_id': 1, 'expected_scanned_at': latest['scanned_at']}
    assert client.post(url, json=body, headers=other).status_code == 404
    assert client.post(url, json={**body, 'org_id': 1}, headers=other).status_code == 404
    for actor in (reader, tag_env['mint'](2, ['write:spools']), viewer):
        assert client.post(url, json=body, headers=actor).status_code == 403
    assert client.post(url, json={**body, 'expected_scanned_at': 'older scan'}, headers=op).status_code == 409
    with tag_env['engine'].connect() as db:
        before = db.execute(text('SELECT * FROM filament_library WHERE id=1')).one()
    created = client.post(url, json=body, headers=op)
    assert created.status_code == 201, created.text
    ids = created.json()
    with tag_env['engine'].connect() as db:
        assert db.execute(text('SELECT * FROM filament_library WHERE id=1')).one() == before
        assert db.execute(text('SELECT org_id, initial_weight_g, remaining_weight_g, spool_weight_g '
                               'FROM spools WHERE id=:id'), {'id': ids['spool_id']}).one() == (1, 1012, 700, 100)
        assert db.execute(text('SELECT spool_id, org_id, uid FROM spool_tags')).one() == (ids['spool_id'], 1, UID)
        details = db.scalar(text("SELECT details FROM audit_logs WHERE action='spool.created_from_tag'"))
        assert json.loads(details) == {'_writer': 'system', 'spool_id': ids['spool_id'], 'filament_id': 1, 'uid': UID}
    assert client.post(url, json=body, headers=op).status_code == 409
    hidden = client.post(url, json={**scan_body(), 'create_filament': True}, headers=other)
    assert hidden.status_code == 409 and f"#{ids['spool_id']}" not in hidden.text


def test_direct_phone_create_choices_and_new_filament(tag_env):
    op = tag_env['session']('op1', 'operator')
    def post(body):
        return tag_env['client'].post('/api/tags/create-from-scan', json=body, headers=op)

    main = {**SAMPLE, 9: 999, 30: 2.85, 58: 120}
    scan = scan_body(main=main, aux=None, phone=True)
    reply = tag_env['client'].post('/api/tags/scan', json=scan, headers=op).json()
    assert reply['tag']['material'] is None and reply['tag']['remaining_weight_g'] is None
    body = {**scan, 'create_filament': True}
    assert post(body).status_code == 422
    body.update(material='petg_cf')
    body.update(remaining_weight_g=750, initial_weight_g=999, spool_weight_g=98)
    for extra in ({'filament_id': 1}, {'reader_id': 'bench'}, {'remaining_weight_g': True},
                  {'initial_weight_g': -1}, {'remaining_weight_g': 1000}):
        assert post({**body, **extra}).status_code == 422
    result = post(body)
    assert result.status_code == 201, result.text
    with tag_env['engine'].connect() as db:
        f = db.execute(text('SELECT * FROM filament_library WHERE id=:id'),
                       {'id': result.json()['filament_id']}).mappings().one()
        assert (f['brand'], f['is_custom'], f['material'], f['diameter_mm'], f['drying_hours'],
                f['net_weight_g'], f['pattern']) == ('Prusament', 1, 'PETG-CF', 2.85, 2, 1012, 'sparkle')
        assert db.execute(text('SELECT initial_weight_g, remaining_weight_g, spool_weight_g FROM spools WHERE id=:id'),
                          {'id': result.json()['spool_id']}).one() == (999, 750, 98)


@pytest.mark.parametrize('choices', [{'create_filament': True}, {'filament_id': 1}])
def test_rejected_printer_uid_rolls_back_spool_and_filament(tag_env, choices):
    with tag_env['engine'].connect() as db:
        counts = tuple(db.scalar(text('SELECT count(*) FROM ' + table)) for table in ('filament_library', 'spools', 'cost_source_lifetimes'))
    response = tag_env['client'].post('/api/tags/create-from-scan', headers=tag_env['session']('op1', 'operator'),
                                      json={**scan_body(uid='B1B2B3B4B5B6B7B8'), **choices})
    assert response.status_code == 409 and 'printer-read' in response.text
    with tag_env['engine'].connect() as db:
        assert tuple(db.scalar(text('SELECT count(*) FROM ' + table)) for table in ('filament_library', 'spools', 'cost_source_lifetimes')) == counts
        assert db.scalar(text("SELECT count(*) FROM spool_tags")) == 0
        assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='spool.created_from_tag'")) == 0


def test_optional_weights_stay_unknown_on_spool(tag_env):
    op = tag_env['session']('op1', 'operator')
    client = tag_env['client']
    scan = scan_body(main={8: 0, 9: 0}, aux=None)
    result = client.post('/api/tags/create-from-scan', headers=op, json={**scan, 'filament_id': 1})
    assert result.status_code == 201
    spool = client.get(f"/api/spools/{result.json()['spool_id']}", headers=op).json()
    assert all(spool[key] is None for key in ('remaining_weight_g', 'initial_weight_g', 'spool_weight_g'))


def test_declared_region_bounds_and_padding():
    main = cbor({8: 0, 16: 500}).ljust(50, b'\0')
    aux = cbor({0: 5})
    meta = cbor({0: 20, 1: 50, 2: 80, 3: len(aux)}).ljust(20, b'\0')
    data = meta + main + bytes(10) + aux
    assert decode_payload(data, UID)['remaining_weight_g'] == 495
    with pytest.raises(TagError, match='unexpected data'):
        decode_payload(data[:69] + b'X' + data[70:], UID)
    result = decode_payload(payload({8: 0, 16: 500}, aux.ljust(513, b'\0')), UID)
    assert result == dict(decode_payload(payload({8: 0, 16: 500}), UID), ignored_values=1)


def test_last_scan_replacement_discards_decoded_fields(tag_env):
    op = tag_env['session']('op1', 'operator')
    client = tag_env['client']
    assert 'tag' in client.post('/api/tags/scan', headers=op, json={**scan_body(), 'reader_id': 'bench'}).json()
    client.post('/api/tags/scan', headers=op, json={'uid': 'DEADBEEF', 'reader_id': 'bench'})
    latest = client.get('/api/tags/last-scan?reader_id=bench', headers=op).json()
    assert latest['uid'] == 'DEADBEEF' and 'tag' not in latest
    assert client.post('/api/tags/create-from-scan', headers=op,
                       json={'reader_id': 'bench', 'expected_scanned_at': latest['scanned_at'], 'filament_id': 1}).status_code == 404


def test_reader_scan_expires_with_its_fields():
    from modules.inventory.spool_tags import LastScanStore
    store = LastScanStore()
    tag = decode_payload(payload(), UID)
    store.record(1, 'bench', UID, tag=tag, now=0)
    assert store.get(1, 'bench', now=59)['tag'] == tag
    assert store.get(2, 'bench', now=59) is None
    assert store.get(1, 'bench', now=61) is None


def test_superadmin_creates_in_selected_reader_organization(tag_env):
    admin = tag_env['session']('super', 'admin')
    op = tag_env['session']('op1', 'operator')
    client = tag_env['client']
    client.post('/api/tags/scan', json={**scan_body(), 'reader_id': 'bench'}, headers=op)
    latest = client.get('/api/tags/last-scan?reader_id=bench', headers=op).json()
    body = {'reader_id': 'bench', 'filament_id': 1, 'expected_scanned_at': latest['scanned_at']}
    assert client.post('/api/tags/create-from-scan', json=body, headers=admin).status_code == 404
    result = client.post('/api/tags/create-from-scan', json={**body, 'org_id': 1}, headers=admin)
    assert result.status_code == 201
    listing = client.get("/api/spools", params={"tag": UID}, headers=op).json()
    assert [(spool["id"], spool["org_id"]) for spool in listing] == [(result.json()["spool_id"], 1)]


def test_audit_failure_rolls_back_the_new_link_and_inventory(tag_env):
    from sqlalchemy import event
    engine = tag_env['engine']

    def fail_audit(conn, cursor, statement, parameters, context, executemany):
        if statement.lower().startswith('insert into audit_logs'):
            raise RuntimeError('Audit insert failed')

    event.listen(engine, 'before_cursor_execute', fail_audit)
    try:
        with pytest.raises(RuntimeError, match='Audit insert failed'):
            tag_env['client'].post('/api/tags/create-from-scan', headers=tag_env['session']('op1', 'operator'),
                                   json={**scan_body(), 'create_filament': True})
    finally:
        event.remove(engine, 'before_cursor_execute', fail_audit)
    with engine.connect() as db:
        assert db.scalar(text('SELECT count(*) FROM spool_tags')) == 0
        assert db.scalar(text('SELECT count(*) FROM spools')) == 4
        assert db.scalar(text('SELECT count(*) FROM filament_library')) == 1
