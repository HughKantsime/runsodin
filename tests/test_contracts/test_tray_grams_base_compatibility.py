"""Stored observations and customer API bytes from the captured rosters at 9b596153."""
import hashlib
import json
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.encoders import jsonable_encoder
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from tests.test_contracts.test_spool_rfid_identity import identity_engine, inventory, postgres_server, report
from tests.test_contracts.test_tray_identity import USER


FIXTURES = Path(__file__).parents[1] / 'fixtures'
CAPTURES = {'A1': 'happy-path', 'H2D': 'failure', 'X1C': 'ams-swap', 'P1S': 'contract'}


def capture_outputs(inventory, monkeypatch, model):
    from core import tray_identity
    from core.db_utils import _ConnectionAdapter
    from modules.inventory import rfid_identity
    from modules.printers.monitors.ams_inventory import sync_ams_inventory
    from modules.printers.telemetry.bambu.ams_identity import inventory_report

    sequence = count(1)
    ids = SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=f'{next(sequence):08x}' + '0' * 24))
    monkeypatch.setattr(tray_identity, 'uuid', ids)
    monkeypatch.setattr(rfid_identity, 'uuid', ids)
    capture = FIXTURES / 'telemetry' / f'bambu-{model.lower()}-{CAPTURES[model]}.jsonl'
    with inventory.begin() as db:
        db.execute(text('UPDATE printers SET model=:model, machine_type=:model WHERE id=1'), {'model': model})
    raw = inventory.raw_connection()
    snapshots = []
    previous = []
    try:
        conn = _ConnectionAdapter(raw, inventory.dialect.name == 'postgresql')
        if model == 'P1S':
            # Its sole captured tray omits material. Exercise the skip with a bound spool.
            sync_ams_inventory(conn, 1, [{'id': '0', 'tray': [report()]}])
        with capture.open() as frames:
            for line in frames:
                ams = json.loads(line).get('payload', {}).get('print', {}).get('ams', {})
                if 'ams' not in ams and 'tray_exist_bits' not in ams:
                    continue
                previous = inventory_report(ams.get('ams', previous), ams.get('tray_exist_bits'), previous,
                                            bit_only='ams' not in ams, received_at=datetime(2026, 11, 21, tzinfo=timezone.utc))
                sync_ams_inventory(conn, 1, previous)
                conn.commit()
                output = stored_and_served(inventory)
                snapshots.append(hashlib.sha256(JSONResponse(output).body).hexdigest())
    finally:
        raw.close()
    assert snapshots, f'No AMS reports in {capture.name}'
    return dict(report_hashes=snapshots, final=output)


def stored_and_served(inventory):
    from modules.inventory.routes.spools import get_spool, list_spools
    from modules.printers.models import FilamentSlot
    from modules.printers.schemas import FilamentSlotResponse

    with Session(inventory) as db:
        # Fix database-generated clocks for deterministic wire serialization.
        for table, column in [('filament_slots', 'loaded_at'), ('spools', 'created_at'), ('spools', 'updated_at')]:
            db.execute(text(f"UPDATE {table} SET {column}='2026-11-21 12:00:00' WHERE {column} IS NOT NULL"))
        slots = db.query(FilamentSlot).order_by(FilamentSlot.slot_number).all()
        listing = sorted(list_spools(current_user=USER, db=db), key=lambda s: s['id'])
        return jsonable_encoder(dict(observations=[s.tray_observation for s in slots],
                                     slots=[FilamentSlotResponse.model_validate(s).model_dump() for s in slots],
                                     spool_list=listing, spools=[get_spool(s['id'], USER, db) for s in listing]))


@pytest.mark.parametrize('model', CAPTURES)
def test_captured_roster_matches_base_bytes(inventory, monkeypatch, model):
    actual = capture_outputs(inventory, monkeypatch, model)
    golden = FIXTURES / 'tray_identity' / f'{model.lower()}-base-roster.json'
    assert JSONResponse(actual).body == JSONResponse(json.loads(golden.read_bytes())).body
