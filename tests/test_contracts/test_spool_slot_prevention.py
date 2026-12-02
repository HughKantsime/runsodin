"""Regression coverage for physical spool moves and read-only graph diagnosis."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.requests import Request
from tests.test_contracts.test_education_review_workflow import review_db
from modules.inventory.slot_assignments import assign_slot, slot_integrity_report
from modules.inventory.models import Spool
from modules.printers.models import FilamentSlot

USER = {'id': 3, 'user_id': 3, 'role': 'admin', 'group_id': 1, 'is_superadmin': True}


@pytest.fixture
def graph(review_db):
    review_db.execute(text("DROP INDEX IF EXISTS uq_filament_slots_spool"))
    review_db.execute(text("INSERT INTO filament_library(id,brand,name,material,color_hex) VALUES(199,'Synthetic','PLA','PLA','123ABC')"))
    review_db.execute(text("INSERT INTO spools(id,filament_id,qr_code,org_id,initial_weight_g,rfid_tag,location_printer_id,location_slot) VALUES(199,199,'move-test',1,1000,'move-rfid',9,1)"))
    review_db.execute(text('UPDATE filament_slots SET assigned_spool_id=199 WHERE printer_id=9 AND slot_number=1'))
    review_db.execute(text('UPDATE printers SET slot_count=4 WHERE id IN (9,10)'))
    review_db.commit()
    return review_db


def assert_moved(db, printer_id=10, number=1):
    db.flush()
    db.expire_all()
    rows = db.query(FilamentSlot).filter(FilamentSlot.assigned_spool_id == 199).all()
    assert [(row.printer_id, row.slot_number) for row in rows] == [(printer_id, number)]
    spool = db.get(Spool, 199)
    assert (spool.location_printer_id, spool.location_slot) == (printer_id, number)
    assert slot_integrity_report(db) == {'duplicates': [], 'contradictions': []}


@pytest.mark.parametrize('writer', ['agent', 'legacy', 'load', 'scan', 'update', 'configure'])
def test_move_on_each_assignment_writer(graph, monkeypatch, writer):
    db = graph
    if writer == 'agent':
        from modules.printers.routes_filament_slots import assign_spool_to_slot, AssignSpoolRequest
        assign_spool_to_slot(AssignSpoolRequest(spool_id=199, printer_id=10), Request({'type':'http','state':{}}), USER, USER, db)
    elif writer == 'legacy':
        from modules.inventory.routes.filament_slots import assign_spool_to_slot
        assign_spool_to_slot(10, 1, 199, USER, db)
    elif writer == 'load':
        from modules.inventory.routes.spools import load_spool
        from modules.inventory.routes._helpers import SpoolLoadRequest
        load_spool(199, SpoolLoadRequest(printer_id=10, slot_number=1), USER, db)
    elif writer == 'scan':
        from modules.inventory.routes.spool_ops import scan_assign_spool
        from modules.inventory.routes._helpers import ScanAssignRequest
        scan_assign_spool(ScanAssignRequest(qr_code='move-test', printer_id=10, slot=1), USER, db)
    elif writer == 'update':
        from modules.printers.routes_crud import update_filament_slot
        from modules.printers.schemas import FilamentSlotUpdate
        update_filament_slot(10, 1, FilamentSlotUpdate(assigned_spool_id=199), USER, db)
    else:
        import asyncio
        from modules.printers.routes_ams_env import configure_ams_slot, AMSSlotConfigRequest
        from modules.printers.telemetry.bambu import ams_configuration, tray_setting
        monkeypatch.setattr(ams_configuration, 'load_ams_configuration', lambda *args: SimpleNamespace(transport=None))
        monkeypatch.setattr(tray_setting, 'set_tray', lambda *args: {'result': 'success', 'reason': None})
        asyncio.run(configure_ams_slot(10, 0, 0, AMSSlotConfigRequest(preset_id='GFA00', material='PLA', color='#123ABC', nozzle_temp_min=190, nozzle_temp_max=240, spool_id=199), USER, db))
    assert_moved(db)


@pytest.mark.parametrize('writer', ['unload', 'empty', 'unassign'])
def test_unassign_clears_location(graph, writer):
    db = graph
    if writer == 'unload':
        from modules.inventory.routes.spools import unload_spool
        unload_spool(199, None, USER, db)
    else:
        from modules.printers.routes_crud import update_filament_slot
        from modules.printers.schemas import FilamentSlotUpdate
        update_filament_slot(9, 1, FilamentSlotUpdate(**({'filament_type':'empty'} if writer == 'empty' else {'assigned_spool_id':None})), USER, db)
    db.expire_all()
    assert db.query(FilamentSlot).filter(FilamentSlot.assigned_spool_id == 199).count() == 0
    assert (db.get(Spool,199).location_printer_id, db.get(Spool,199).location_slot) == (None,None)


def test_displaced_spool_loses_location(graph):
    db = graph
    db.execute(text('INSERT INTO spools(id,filament_id,org_id,location_printer_id,location_slot) VALUES(200,199,1,10,1)'))
    db.execute(text('UPDATE filament_slots SET assigned_spool_id=200 WHERE printer_id=10'));db.commit()
    assign_slot(db, db.query(FilamentSlot).filter_by(printer_id=10).one(), 199, USER);db.commit()
    assert_moved(db)
    assert (db.get(Spool,200).location_printer_id, db.get(Spool,200).location_slot) == (None,None)


def test_integrity_reports_bad_graph_without_writes(graph):
    db = graph
    db.execute(text('UPDATE filament_slots SET assigned_spool_id=199 WHERE printer_id=10'));db.commit()
    before = list(db.execute(text('SELECT id,assigned_spool_id FROM filament_slots ORDER BY id')))
    report = slot_integrity_report(db)
    assert report['duplicates'][0]['spool_id'] == 199
    assert len(report['duplicates'][0]['filament_slot_ids']) == 2
    assert report['contradictions'][0]['direction'] == 'slot'
    db.execute(text('UPDATE spools SET location_slot=4 WHERE id=199'));db.commit()
    assert any(row['direction'] == 'location' for row in slot_integrity_report(db)['contradictions'])
    assert list(db.execute(text('SELECT id,assigned_spool_id FROM filament_slots ORDER BY id'))) == before
    assert not db.dirty


def test_concurrent_same_spool_assignments_have_one_owner(graph):
    engine = graph.get_bind()
    barrier = Barrier(2)
    def move(printer_id):
        with Session(engine) as db:
            # Both sessions read the old association before either obtains the lock.
            slot = db.query(FilamentSlot).filter_by(printer_id=printer_id).one()
            db.get(Spool,199)
            barrier.wait(timeout=10)
            assign_slot(db, slot, 199, USER)
            db.commit()
    graph.rollback()
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(move, [9,10]))
    graph.expire_all()
    rows = graph.query(FilamentSlot).filter_by(assigned_spool_id=199).all()
    assert len(rows) == 1
    assert_moved(graph, rows[0].printer_id)


def test_daemon_sync_accepts_repaired_graph(graph, monkeypatch):
    from modules.printers.monitors.ams_inventory import sync_ams_inventory
    db = graph
    assign_slot(db, db.query(FilamentSlot).filter_by(printer_id=10).one(), 199, USER);db.commit()
    from core import db_utils
    monkeypatch.setattr(db_utils, "engine", db.get_bind())
    with db_utils.get_db() as conn:
        assert sync_ams_inventory(conn, 10, [{'id':'0','tray':[{'id':'0','tray_type':'PLA','tag_uid':'move-rfid','remain':50}]}]) == 1
        conn.commit()
    assert_moved(db)


def test_troubleshooting_exposes_integrity_report(graph, monkeypatch):
    from modules.system import troubleshooting as module
    monkeypatch.setattr(module.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout='api RUNNING',returncode=0))
    graph.execute(text('UPDATE filament_slots SET assigned_spool_id=199 WHERE printer_id=10'));graph.commit()
    result = module.server_checks(graph)
    check = next(row for row in result['checks'] if row['stage'] == 'spool_slot_integrity')
    assert check['status'] == 'fail' and check['details']['duplicates'][0]['spool_id'] == 199


from tests.test_contracts.test_ams_sync_acceptance import sync_client, own_ams_operator, ams_client, token_client


def test_http_ams_sync_moves_existing_rfid(sync_client, review_db):
    client, headers, _ = sync_client
    review_db.execute(text('UPDATE filament_slots SET assigned_spool_id=199 WHERE printer_id=9'))
    review_db.execute(text('UPDATE spools SET location_printer_id=9,location_slot=1 WHERE id=199'));review_db.commit()
    response = client.post('/printers/199/sync-ams', headers=headers)
    assert response.status_code == 200
    assert_moved(review_db,199,1)


def test_http_ams_new_rfid_clears_displaced_location(sync_client, review_db, monkeypatch):
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    client, headers, _ = sync_client
    review_db.execute(text('UPDATE filament_slots SET slot_number=1,assigned_spool_id=199 WHERE id=199'))
    review_db.execute(text('UPDATE spools SET location_printer_id=199,location_slot=1 WHERE id=199'));review_db.commit()
    section=BambuPrintSection.model_validate({'ams':{'ams':[{'id':'0','tray':[{'id':'0','tray_type':'PLA','tag_uid':'synthetic-new-move-tag'}]}]}})
    monkeypatch.setattr(session,'read_status_once',lambda *a,**k:SimpleNamespace(success=True,section=section))
    assert client.post('/printers/199/sync-ams',headers=headers).status_code == 200
    review_db.expire_all()
    spool = review_db.get(Spool,199)
    assert (spool.location_printer_id, spool.location_slot) == (None,None)
    assert slot_integrity_report(review_db) == {'duplicates': [], 'contradictions': []}


@pytest.mark.parametrize('writer', ['load', 'scan'])
def test_load_and_scan_create_missing_slot_with_matching_location(graph, writer):
    db = graph
    db.execute(text('DELETE FROM filament_slots WHERE printer_id=10'));db.commit()
    if writer == 'load':
        from modules.inventory.routes.spools import load_spool
        from modules.inventory.routes._helpers import SpoolLoadRequest
        load_spool(199, SpoolLoadRequest(printer_id=10, slot_number=1), USER, db)
    else:
        from modules.inventory.routes.spool_ops import scan_assign_spool
        from modules.inventory.routes._helpers import ScanAssignRequest
        scan_assign_spool(ScanAssignRequest(qr_code='move-test', printer_id=10, slot=1), USER, db)
    assert_moved(db)


def test_move_clears_all_historical_duplicates_and_rolls_back_atomically(graph):
    db = graph
    db.execute(text('UPDATE filament_slots SET assigned_spool_id=199 WHERE printer_id=10'));db.commit()
    destination = db.query(FilamentSlot).filter_by(printer_id=10).one()
    assign_slot(db, destination, 199, USER)
    assert_moved(db)
    db.rollback()
    assert len(slot_integrity_report(db)['duplicates']) == 1
    assign_slot(db, destination, 199, USER);db.commit()
    assert_moved(db)


@pytest.mark.parametrize('for_consumption', [False, True], ids=['assignment', 'consumption'])
def test_postgres_uses_ams_order_and_exact_lock_set(monkeypatch, for_consumption):
    """Compile actual WHERE/ORDER/lock statements against a PostgreSQL dialect."""
    from sqlalchemy import select
    from sqlalchemy.dialects import postgresql
    from contextlib import nullcontext
    from modules.inventory import slot_assignments as module
    statements = []
    config_calls = []
    # printer 99 / slot 99 / spool 99 are intentionally unrelated.
    printers = (9, 10)
    slots = ((1, 199, 9, 1), (2, 200, 10, 1))
    spools = ((199, 9, 1), (200, 10, 1), (201, 10, 1))
    monkeypatch.setattr(module, '_involved_graph', lambda *args: (printers, slots, spools))
    class Query:
        def __init__(self, column): self.statement = select(column)
        def filter(self, predicate):
            self.statement = self.statement.where(predicate); return self
        def order_by(self, column):
            self.statement = self.statement.order_by(column); return self
        def with_for_update(self, **kwargs):
            self.statement = self.statement.with_for_update(**kwargs); return self
        def all(self):
            statements.append(str(self.statement.compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True}))); return []
    def execute(statement, params=None):
        sql = str(statement)
        if 'pg_settings' in sql:
            return SimpleNamespace(scalar_one=lambda: '0')
        if 'set_config' in sql:
            config_calls.append((len(statements), params['timeout']))
            return SimpleNamespace(scalar_one=lambda: params['timeout'])
        raise AssertionError(f'Unexpected SQL: {sql}')
    conn = SimpleNamespace(dialect=SimpleNamespace(name='postgresql'), execute=execute)
    db = SimpleNamespace(no_autoflush=nullcontext(),
                         connection=lambda: conn,
                         query=lambda column: Query(column))
    module.lock_slot_graph(db, 2, 199, for_consumption=for_consumption)
    assert len(statements) == 3
    for sql, table, ids in zip(statements, ['printers', 'filament_slots', 'spools'], ['9, 10', '1, 2', '199, 200, 201']):
        mode = 'KEY SHARE' if for_consumption and table == 'printers' else 'UPDATE'
        suffix = '' if for_consumption else ' NOWAIT'
        assert f'WHERE {table}.id IN ({ids}) ORDER BY {table}.id FOR {mode}{suffix}' in sql
        if for_consumption:
            assert 'NOWAIT' not in sql
        assert 'IN (99,' not in sql
    assert config_calls == ([(0, '2000ms'), (3, '0')] if for_consumption else [])


@pytest.mark.parametrize('existing_ms,expected_calls', [
    ('0', [(0, '2000ms'), (3, '0')]),
    ('5000', [(0, '2000ms'), (3, '5000ms')]),
    ('500', []),
], ids=['unlimited', 'longer_5s', 'stricter_500ms'])
def test_postgres_consumption_lock_timeout_bounds_and_restores(monkeypatch, existing_ms, expected_calls):
    from contextlib import nullcontext
    from modules.inventory import slot_assignments as module
    lock_count = 0
    config_calls = []
    monkeypatch.setattr(module, '_involved_graph', lambda *args: ((9,), ((1, 199, 9, 1),), ((199, 9, 1),)))
    class Query:
        def filter(self, *_): return self
        def order_by(self, *_): return self
        def with_for_update(self, **_): return self
        def all(self):
            nonlocal lock_count
            lock_count += 1
            return []
    def execute(statement, params=None):
        sql = str(statement)
        if 'pg_settings' in sql:
            return SimpleNamespace(scalar_one=lambda: existing_ms)
        if 'set_config' in sql:
            config_calls.append((lock_count, params['timeout']))
            return SimpleNamespace(scalar_one=lambda: params['timeout'])
        raise AssertionError(f'Unexpected SQL: {sql}')
    conn = SimpleNamespace(dialect=SimpleNamespace(name='postgresql'), execute=execute)
    db = SimpleNamespace(no_autoflush=nullcontext(), connection=lambda: conn, query=lambda *_: Query())
    module.lock_slot_graph(db, printer_id=9, for_consumption=True)
    assert config_calls == expected_calls


def test_locked_printer_slots_locks_whole_printer_in_one_sorted_pass(graph, monkeypatch):
    from modules.inventory import slot_assignments as module
    from modules.jobs.material_slots import locked_printer_slots
    # Put spool 200 in slot 1 and spool 199 in slot 2 so per-slot locking would visit spools out of order.
    graph.execute(text("INSERT INTO spools(id,filament_id,org_id,location_printer_id,location_slot) VALUES(200,199,1,9,1)"))
    graph.execute(text("UPDATE spools SET location_printer_id=9,location_slot=2 WHERE id=199"))
    graph.execute(text("UPDATE filament_slots SET assigned_spool_id=200 WHERE printer_id=9 AND slot_number=1"))
    graph.execute(text("INSERT INTO filament_slots(printer_id,slot_number,assigned_spool_id) VALUES(9,2,199)"))
    graph.commit()

    printers, slots, spools = module._involved_graph(graph, printer_id=9)
    assert printers == (9,)
    assert [s[0] for s in slots] == sorted(s[0] for s in slots) and len(slots) == 2
    assert [s[0] for s in spools] == [199, 200]

    calls = []
    original = module.lock_slot_graph
    def spy(db, slot_id=None, spool_id=None, *, printer_id=None, for_consumption=False):
        calls.append((slot_id, spool_id, printer_id, for_consumption))
        return original(db, slot_id, spool_id, printer_id=printer_id, for_consumption=for_consumption)
    monkeypatch.setattr(module.TelemetryInventoryMoves, 'lock_slot_graph', staticmethod(spy))

    result = locked_printer_slots(graph, 9)
    assert calls == [(None, None, 9, True)]
    assert {s.slot_number: s.assigned_spool_id for s in result} == {1: 200, 2: 199}


def test_involved_graph_includes_displaced_previous_and_all_links(graph):
    from modules.inventory.slot_assignments import _involved_graph
    graph.execute(text('INSERT INTO spools(id,filament_id,org_id,location_printer_id,location_slot) VALUES(200,199,1,10,1),(201,199,1,NULL,NULL)'))
    graph.execute(text('UPDATE filament_slots SET assigned_spool_id=201 WHERE printer_id=10'))
    graph.commit()
    target = graph.query(FilamentSlot).filter_by(printer_id=10).one()
    printers, slots, spools = _involved_graph(graph, target.id, 199)
    assert printers == (9, 10)
    assert {s[0] for s in spools} == {199, 200, 201}
    assert {s[2] for s in slots} == {9, 10}


@pytest.mark.parametrize('sqlstate,for_consumption', [
    ('55P03', False), ('40P01', False), ('55P03', True), ('40P01', True),
])
def test_postgres_contention_returns_retryable_conflict(monkeypatch, sqlstate, for_consumption):
    from contextlib import nullcontext
    from sqlalchemy.exc import OperationalError
    from fastapi import HTTPException
    from modules.inventory import slot_assignments as module
    class Busy(Exception): pass
    cause = Busy()
    cause.sqlstate = sqlstate
    monkeypatch.setattr(module, '_involved_graph', lambda *args: ((9,), ((1, 199, 9, 1),), ((199, 9, 1),)))
    def busy(*_): raise OperationalError('locked', {}, cause)
    rolled_back = []
    config_calls = []
    def execute(statement, params=None):
        sql = str(statement)
        if 'pg_settings' in sql:
            return SimpleNamespace(scalar_one=lambda: '0')
        if 'set_config' in sql:
            config_calls.append(params['timeout'])
            return SimpleNamespace(scalar_one=lambda: params['timeout'])
        raise AssertionError(f'Unexpected SQL: {sql}')
    conn = SimpleNamespace(dialect=SimpleNamespace(name='postgresql'), execute=execute)
    db = SimpleNamespace(no_autoflush=nullcontext(),
                         connection=lambda: conn,
                         query=busy, rollback=lambda: rolled_back.append(True))
    with pytest.raises(HTTPException) as error:
        module.lock_slot_graph(db, 1, 199, for_consumption=for_consumption)
    assert error.value.status_code == 409
    assert error.value.detail == 'Spool assignments are busy; retry'
    assert rolled_back == [True]
    # Never run set_config restore on an aborted transaction after OperationalError.
    assert config_calls == (['2000ms'] if for_consumption else [])


def test_postgres_graph_change_during_consumption_lock_refuses_and_rolls_back(monkeypatch):
    from contextlib import nullcontext
    from fastapi import HTTPException
    from modules.inventory import slot_assignments as module
    snapshots = iter([
        ((9,), ((1, 199, 9, 1),), ((199, 9, 1),)),
        ((9,), ((1, 200, 9, 1),), ((200, 9, 1),)),
    ])
    monkeypatch.setattr(module, '_involved_graph', lambda *args: next(snapshots))
    class Query:
        def filter(self, *_): return self
        def order_by(self, *_): return self
        def with_for_update(self, **_): return self
        def all(self): return []
    rolled_back = []
    config_calls = []
    def execute(statement, params=None):
        sql = str(statement)
        if 'pg_settings' in sql:
            return SimpleNamespace(scalar_one=lambda: '0')
        if 'set_config' in sql:
            config_calls.append(params['timeout'])
            return SimpleNamespace(scalar_one=lambda: params['timeout'])
        raise AssertionError(f'Unexpected SQL: {sql}')
    conn = SimpleNamespace(dialect=SimpleNamespace(name='postgresql'), execute=execute)
    db = SimpleNamespace(no_autoflush=nullcontext(), connection=lambda: conn,
                         query=lambda *_: Query(), rollback=lambda: rolled_back.append(True))
    with pytest.raises(HTTPException) as error:
        module.lock_slot_graph(db, printer_id=9, for_consumption=True)
    assert error.value.status_code == 409
    assert error.value.detail == 'Spool assignments changed; retry'
    assert config_calls == ['2000ms', '0']
    assert rolled_back == [True]


def test_sqlite_stale_explicit_snapshot_refuses_without_duplicate(graph):
    from fastapi import HTTPException
    engine = graph.get_bind()
    graph.rollback()
    with engine.connect() as connection:
        connection.exec_driver_sql('PRAGMA journal_mode=WAL')
    with Session(engine) as stale, Session(engine) as fresh:
        stale.execute(text('BEGIN'))
        destination = stale.query(FilamentSlot).filter_by(printer_id=9).one()
        assign_slot(fresh, fresh.query(FilamentSlot).filter_by(printer_id=10).one(), 199, USER)
        fresh.commit()
        with pytest.raises(HTTPException) as error:
            assign_slot(stale, destination, 199, USER)
        assert error.value.status_code == 409
    assert_moved(graph)
