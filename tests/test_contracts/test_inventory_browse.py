"""Inventory browsing and change delivery across actual tenant and transaction boundaries."""
import csv
import io
import math
import sqlite3

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from core.app_websocket import ConnectionManager
from core.event_bus import InMemoryEventBus
from core.inventory_events import monitor_inventory_commit
from core.ws_hub import subscribe_to_bus
from modules.inventory.listing import lab
from modules.inventory.models import Spool
from tests.test_contracts.test_inventory_claim_acceptance import inventory_client, review_db
from tests.test_contracts.test_spool_slot_prevention import graph


@pytest.fixture
def stock(inventory_client, review_db):
    review_db.execute(text("UPDATE filament_library SET color_hex='FF0000' WHERE id=990"))
    review_db.execute(text("INSERT INTO filament_library(id,brand,name,material,color_hex) VALUES(991,'Other','Matte','PLA','000000')"))
    for sid, org, lib, color, shelf, lot in [
        (501, 1, 990, None, 'Drawer', 'AAA'), (502, 1, 991, 'F80000', 'Shelf', None),
        (503, None, 990, 'AABBCC', 'Drawer', None), (504, 2, 990, None, 'Drawer', 'foreign')]:
        review_db.execute(text("""
            INSERT INTO spools(id,org_id,filament_id,color_hex,color_name,qr_code,storage_location,lot_number,
                vendor,notes,status,initial_weight_g,remaining_weight_g,created_at,updated_at)
            VALUES(:sid,:org,:lib,:color,'Cherry',:code,:shelf,:lot,'Market','seasonal',
                'active',100,:weight,:created,:updated)
        """), dict(sid=sid, org=org, lib=lib, color=color, code=f'SPL-{sid}', shelf=shelf, lot=lot,
                   weight=100 if sid != 502 else 20, created=f'2026-02-0{sid-500} 00:00:00',
                   updated=f'2026-03-0{sid-500} 00:00:00'))
    review_db.execute(text("INSERT INTO system_config(key,value) VALUES('inventory.sealed.501','true')"))
    review_db.execute(text("INSERT INTO spool_tags(uid,spool_id,org_id) VALUES('1122AABB',501,1)"))
    review_db.commit()
    return inventory_client


def ids(response):
    assert response.status_code == 200, response.text
    return [r['id'] for r in response.json()]


@pytest.mark.parametrize('params,expected', [
    ({'q': 'sYnThetic seasonal 22aabb'}, [501]), ({'q': 'TEST cherry market SPL-501'}, [501]),
    ({'material': 'pla'}, [502]), ({'brand': 'synthetic,OTHER'}, [501, 502, 503]),
    ({'lot_number': ''}, [502, 503]), ({'lot_number': 'aaa'}, [501]),
    ({'storage_location': 'sHeLf'}, [502]), ({'sealed': 'true'}, [501]), ({'sealed': 'false'}, [502, 503]),
    ({'low_stock': 'true'}, [502]), ({'low_stock': 'false'}, [501, 503]),
    ({'color': 'ff0000'}, [501]), ({'color': 'FF0000', 'color_distance': 10}, [501, 502]),
    ({'created_from': '2026-02-02T05:00:00+05:00'}, [502, 503]),
    ({'created_to': '2026-02-02T00:00:00Z'}, [501, 502]),
    ({'updated_from': '2026-03-03T00:00:00Z'}, [503]), ({'updated_to': '2026-03-01T00:00:00Z'}, [501]),
    ({'q': 'petg cherry', 'brand': 'synthetic', 'lot_number': '', 'sealed': 'false'}, [503]),
    ({'org_id': 2, 'tag': '1122AABB', 'q': 'Drawer'}, [501]),
])
def test_list_filters(stock, params, expected):
    assert ids(stock.get('/api/spools', params=params)) == expected


@pytest.mark.parametrize('key,status,value', [
    ('created_to', 422, '2026-02-01T00:00:00'), ('updated_from', 422, '2026-02-01'),
    ('limit', 422, 0), ('limit', 422, 501), ('offset', 422, -1), ('color', 422, 'fff'),
    ('color_distance', 422, 101), ('sort', 400, 'notes:asc'), ('sort', 400, 'id:wrong'),
])
def test_reject_invalid_filters(stock, key, status, value):
    assert stock.get('/api/spools', params={key: value}).status_code == status


@pytest.mark.parametrize('field,asc,desc', [
    ('id', [501,502,503], [503,502,501]), ('created_at', [501,502,503], [503,502,501]),
    ('updated_at', [501,502,503], [503,502,501]), ('brand', [502,501,503], [501,503,502]),
    ('name', [502,501,503], [501,503,502]), ('material', [501,503,502], [502,501,503]),
    ('remaining_weight_g', [502,501,503], [501,503,502]), ('percent_remaining', [502,501,503], [501,503,502]),
    ('storage_location', [501,503,502], [502,501,503]),
])
def test_sort_both_ways_with_stable_id(stock, field, asc, desc):
    for direction, expected in [('asc', asc), ('desc', desc)]:
        assert ids(stock.get('/api/spools', params={'sort': f'{field}:{direction}'})) == expected


def test_page_groups_and_search(stock):
    assert math.dist(lab('ff0000'), lab('00ff00')) == pytest.approx(170.565, abs=0.01)
    params = {'brand': 'synthetic', 'org_id': 2}
    response = stock.get('/api/spools', params={**params, 'sort':'brand:asc,id:desc','limit':1,'offset':1})
    assert response.headers['X-Total-Count'] == '2' and ids(response) == [501]
    assert ids(stock.get('/api/spools?offset=10&limit=5')) == []
    assert 'X-Total-Count' not in stock.get('/api/spools').headers
    for by in ('material','brand','status','filament_id','storage_location'):
        groups = stock.get('/api/spools/groups', params={'by':by,**params}).json()
        assert sum(r['count'] for r in groups) == 2
        assert sum(r['remaining_weight_g'] for r in groups) == 200
        assert sum(r['low_stock'] for r in groups) == 0
    for term in ('red', '#FF0000', 'ff0000', 'synthetic PETG'):
        rows = stock.get('/api/inventory/search', params={'q':term}).json()
        assert [r['id'] for r in rows['spools']] == ([501,503] if term.startswith('synthetic') else [501,502])
        assert 'lib_990' in {r['id'] for r in rows['filaments']}
    for path in ('filaments','filament-library'):
        found = stock.get('/api/'+path, params={'q':'synthetic petg','material':'pla,PETG',
            'brand':'synthetic','color':'f80000','color_distance':10,'sort':'id:desc','limit':1})
        assert found.headers['X-Total-Count'] == '1' and ids(found) == ['lib_990']


def test_locations_and_rename(stock, review_db):
    path = '/api/spools/locations'
    assert stock.put(path+'/order', json={'order':['Shelf','Drawer']}).status_code == 200
    assert stock.get(path).json() == [{'name':'Shelf','count':1},{'name':'Drawer','count':2}]
    assert stock.post(path+'/rename', json={'from':'Drawer','to':'x'*101}).status_code == 422
    result = stock.post(path+'/rename', json={'from':'Drawer','to':'Shelf'}).json()
    assert result == {'written':1,'skipped':1,'merged':True}
    assert review_db.get(Spool, 504).storage_location == 'Drawer'
    assert review_db.execute(text("SELECT COUNT(*) FROM audit_logs WHERE action='inventory.location_renamed'")).scalar() == 1
    from core.dependencies import get_current_user
    stock.app.dependency_overrides[get_current_user] = lambda: {'id':3, 'role':'viewer','group_id':2}
    assert stock.get(path).json() == [{'name':'Drawer','count':2}]
    assert stock.put(path+'/order', json={'order':[]}).status_code == 403


@pytest.mark.parametrize('entity,params', [('spools', {'q':'market seasonal','material':'PETG','org_id':2}),
                                          ('filaments', {'brand':'sYnThEtIc','sort':'id:asc'})])
def test_export_formats_and_audit(stock, review_db, pro_license, monkeypatch, entity, params):
    url = '/api/'+entity
    rows = stock.get(url, params=params).json()
    result = stock.get(url+'/export', params={**params,'format':'json'})
    assert result.json() == rows and rows
    csv_rows = list(csv.DictReader(io.StringIO(stock.get(url+'/export',params=params).text)))
    assert [r.get('ID', r.get('id')) for r in csv_rows] == [str(r['id']) for r in rows]
    assert 'density_g_cm3' in csv_rows[0]
    assert review_db.execute(text("SELECT COUNT(*) FROM audit_logs WHERE action='export.downloaded'")).scalar() == 2
    def denied(feature):
        assert feature == 'csv_export'
        raise HTTPException(403, 'Upgrade required')
    module = 'spool_ops' if entity == 'spools' else 'browse'
    monkeypatch.setattr(f'modules.inventory.routes.{module}.require_feature', denied)
    assert stock.get(url+'/export?format=json').status_code == 403


def test_changes_commit_savepoints_coalescing_and_audience(stock, review_db, monkeypatch):
    from core import inventory_events, ws_hub
    from modules.inventory.models import FilamentLibrary
    sent = []
    bus = InMemoryEventBus()
    monkeypatch.setattr(inventory_events, 'get_event_bus', lambda: bus)
    monkeypatch.setattr(ws_hub, 'push_event', lambda name,data,**kw: sent.append((name,data,kw.get('audience'))))
    subscribe_to_bus(bus)
    spool = review_db.get(Spool, 501)
    spool.notes = 'first'
    review_db.flush()
    with review_db.begin_nested():
        spool.vendor = 'second'
        review_db.flush()
    savepoint = review_db.begin_nested()
    spool.lot_number = 'undone'
    review_db.flush()
    savepoint.rollback()
    assert not sent
    review_db.commit()
    assert sent == [('inventory.spool_updated', {'id':501,'org_id':1,'changed':['notes','vendor']}, {'org_id':1})]
    assert not ConnectionManager._can_receive({'group_id':2},None,sent[0][2]['org_id'],False)
    assert ConnectionManager._can_receive({'group_id':1},None,sent[0][2]['org_id'],False)
    spool.notes = 'abandoned'
    review_db.flush()
    review_db.rollback()
    review_db.commit()
    assert len(sent) == 1
    review_db.get(FilamentLibrary, 990).name = 'New name'
    review_db.commit()
    assert sent[-1] == ('inventory.filament_updated', {'id':990,'org_id':None,'changed':['name']}, None)


def test_raw_ams_delivers_committed_departure(graph, monkeypatch):
    from core import inventory_events, ws_hub
    from core.audit_integrity import install_sqlite
    from modules.printers.monitors.ams_inventory import sync_ams_inventory
    sent = []
    bus = InMemoryEventBus()
    monkeypatch.setattr(inventory_events, 'get_event_bus', lambda:bus)
    monkeypatch.setattr(ws_hub, 'push_event', lambda name,data,**kw: sent.append((name,data,kw)))
    conn = sqlite3.connect(graph.get_bind().url.database)
    install_sqlite(conn)
    try:
        with monitor_inventory_commit():
            sync_ams_inventory(conn, 9, [{'id':'0','tray':[{'id':'0','tray_type':''}]}])
            assert not sent
            conn.commit()
        name, data, _ = next(item for item in sent if item[1]['id'] == 199)
        assert name == 'inventory.spool_updated' and data['org_id'] == 1 and 'location_slot' in data['changed']
    finally:
        conn.close()


def test_gauges_include_only_visible_inventory_and_cap_both_series(stock, review_db):
    from modules.inventory.services import spool_metric_lines
    user = {'id':3,'role':'operator','group_id':1}
    def lines():
        return '\n'.join(spool_metric_lines(review_db, user, str))
    review_db.execute(text("UPDATE spools SET status='archived' WHERE id=503"))
    result = lines()
    assert 'odin_spool_remaining_grams{spool_id="501",material="PETG",brand="Synthetic"} 100' in result
    assert 'odin_spool_initial_grams{spool_id="502",material="PLA",brand="Other"} 100' in result
    assert 'spool_id="503"' not in result and 'spool_id="504"' not in result
    assert 'odin_spools_low_stock 1' in result and 'odin_spools_total{status="archived"} 1' in result
    review_db.execute(text("INSERT INTO spools(id,org_id,filament_id,status) VALUES(:id,1,990,'active')"),
                      [{'id': i} for i in range(2000,2998)])
    assert lines().count('spool_id=') == 2000
    review_db.execute(text("INSERT INTO spools(id,org_id,filament_id,status) VALUES(5000,1,990,'active')"))
    result = lines()
    assert '2,000 series' in result and 'spool_id=' not in result and 'odin_spools_low_stock' in result


def test_each_inventory_writer_emits_one_notification_per_record(inventory_client, review_db, monkeypatch):
    from core import inventory_events
    events = []
    bus = InMemoryEventBus()
    bus.subscribe('*', events.append)
    monkeypatch.setattr(inventory_events, 'get_event_bus', lambda: bus)
    client = inventory_client
    review_db.execute(text("UPDATE printers SET slot_count=4 WHERE id=9"))
    review_db.commit()

    def write(method, path, event, field=None, **kwargs):
        events.clear()
        response = client.request(method, '/api/' + path, **kwargs)
        assert response.is_success, response.text
        assert [e.event_type for e in events] == ['inventory.' + event]
        data = events[0].data
        assert set(data) == {'id', 'org_id', 'changed'}
        if field:
            assert field in data['changed']
        return data['id']

    fid = write('POST', 'filaments', 'filament_created', 'name', json={'brand':'Maker','name':'Matte','material':'PLA'})
    write('PATCH', f'filaments/lib_{fid}', 'filament_updated', 'material', json={'material':'PETG'})
    write('DELETE', f'filaments/lib_{fid}', 'filament_deleted')
    sid = write('POST', 'spools', 'spool_created', 'filament_id', json={'filament_id':990, 'color_name':'Red'})
    update = 'spool_updated'
    write('POST', f'spools/{sid}/seal', update, 'sealed')
    write('DELETE', f'spools/{sid}/seal', update, 'sealed')
    write('PATCH', f'spools/{sid}', update, 'notes', json={'notes':'A note'})
    write('POST', f'spools/{sid}/load', update, 'location_slot', json={'printer_id':9,'slot_number':2})
    assert client.patch(f'/api/spools/{sid}?if_unloaded=true', json={'storage_location':'Shelf'}).status_code == 409
    write('POST', f'spools/{sid}/unload', update, 'location_slot')
    write('POST', f'spools/{sid}/use', update, 'remaining_weight_g', json={'weight_used_g':20})
    write('POST', f'spools/{sid}/weigh', update, 'remaining_weight_g', json={'gross_weight_g':600})
    write('DELETE', f'spools/{sid}', update, 'status')
    write('POST', 'spools/bulk-update', update, 'status', json={'action':'activate','spool_ids':[sid]})
    write('POST', 'spools/bulk-update', update, 'status', json={'action':'archive','spool_ids':[sid]})
    write('POST', 'spools/bulk-update', 'spool_deleted', json={'action':'delete','spool_ids':[sid]})
    events.clear()
    received = client.post('/api/spools/receive', json={'filament_id':990,'color_name':'Red','quantity':2,'storage_location':'Shelf'})
    assert received.is_success, received.text
    assert [(e.event_type, e.data['id']) for e in events] == [
        ('inventory.spool_created', r['id']) for r in received.json()['spools']]


def test_search_caps_each_side_after_visibility(stock, review_db):
    review_db.execute(text("INSERT INTO filament_library(id,name,brand,material) VALUES(:id,'Common','Common','PLA')"),
                      [{'id': i} for i in range(2000,2025)])
    review_db.execute(text("INSERT INTO spools(id,filament_id,org_id) VALUES(:id,:id,:org)"),
                      [{'id':i, 'org':2 if i < 2003 else 1} for i in range(2000,2025)])
    review_db.commit()
    response = stock.get('/api/inventory/search?q=Common').json()
    assert len(response['spools']) == len(response['filaments']) == 20
    assert all(s['org_id'] == 1 for s in response['spools'])


def test_import_publishes_both_new_entries_only_on_confirmation(inventory_client, monkeypatch):
    from core import inventory_events
    from modules.inventory.routes import spoolman
    from modules.inventory.spoolman_projection import project_spool
    from tests.test_contracts.test_spoolman_import import _make_spool

    bus = InMemoryEventBus()
    emitted = []
    bus.subscribe('*', emitted.append)
    monkeypatch.setattr(inventory_events, 'get_event_bus', lambda: bus)
    monkeypatch.setattr(spoolman, 'get_spoolman_url', lambda db: 'synthetic')
    monkeypatch.setattr(spoolman, '_fetch_spools', lambda **kwargs: [project_spool(_make_spool(77))])
    preview = inventory_client.post('/api/spoolman/import/preview')
    assert preview.is_success and not emitted
    reply = inventory_client.post('/api/spoolman/import', json={'snapshot': preview.json()['snapshot']})
    assert reply.is_success, reply.text
    assert {(e.event_type, e.data['org_id'], e.data['id']) for e in emitted} == {
        ('inventory.spool_created', 1, reply.json()['spool_ids'][0]),
        ('inventory.filament_created', None, reply.json()['filament_ids'][0]),
    }


def test_committed_events_reach_only_authorized_websockets(stock, review_db, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from core import db, inventory_events, ws_hub

    bus = InMemoryEventBus()
    monkeypatch.setattr(inventory_events, 'get_event_bus', lambda: bus)
    monkeypatch.setattr(ws_hub, 'engine', review_db.get_bind())
    monkeypatch.setattr(db, 'engine', review_db.get_bind())
    subscribe_to_bus(bus)
    cursor = ws_hub.current_event_id()
    assert stock.patch('/api/spools/501', json={'notes':'Updated'}).is_success
    assert stock.patch('/api/filaments/lib_990', json={'name':'Global'}).is_success
    frames, _ = ws_hub.read_events_since(cursor)
    assert len(frames) == 2

    manager = ConnectionManager()
    local, foreign = AsyncMock(), AsyncMock()
    manager.active = [(ws, {'role':'viewer', 'group_id':org, '_license_allowed':True})
                      for ws, org in [(local,1), (foreign,2)]]
    for frame in frames:
        asyncio.run(manager.broadcast(frame))
    def delivered(socket):
        return [call.args[0] for call in socket.send_json.await_args_list]
    spool, filament = delivered(local)
    assert spool == {'type':'inventory.spool_updated','data':{'id':501,'org_id':1,'changed':['notes']}}
    assert filament == {'type':'inventory.filament_updated','data':{'id':990,'org_id':None,'changed':['name']}}
    assert delivered(foreign) == [filament]
