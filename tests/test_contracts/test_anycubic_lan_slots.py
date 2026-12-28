"""Anycubic LAN slot reports against both native database schemas."""
import pytest
from sqlalchemy import text

from core.schema import bootstrap_database
from modules.printers.monitors import anycubic_lan_monitor as monitor
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401


pytestmark = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)


@pytest.fixture
def printer(native_engine, monkeypatch):
    bootstrap_database(native_engine)
    monkeypatch.setattr(monitor, 'engine', native_engine)
    with native_engine.begin() as conn:
        conn.execute(text("INSERT INTO printers (id,name,api_type) VALUES (9,'Fixture S1','anycubic_lan')"))
    return native_engine


@pytest.fixture
def known_slot(printer):
    with printer.begin() as conn:
        conn.execute(text("INSERT INTO filament_slots (printer_id,slot_number,filament_type,color,color_hex,"
                          "reported_type,reported_color_hex) VALUES (9,1,'PLA','PLA','FF0000','PLA','FF0000')"))
    return printer


@pytest.fixture
def edited_slot(known_slot):
    with known_slot.begin() as conn:
        conn.execute(text("UPDATE filament_slots SET filament_type='ABS',color='Blue',color_hex='0000FF',"
                          "edited_at=CURRENT_TIMESTAMP WHERE printer_id=9 AND slot_number=1"))
    return known_slot


def report(engine, material, rgb):
    monitor.sync_slots(9, [{'id': 0, 'slots': [{'index': 0, 'type': material, 'color': rgb}]}])
    with engine.connect() as conn:
        return conn.execute(text("SELECT filament_type,color,color_hex,reported_type,reported_color_hex,edited_at "
                                 "FROM filament_slots WHERE printer_id=9 AND slot_number=1")).one()


def test_updates_known_slot(known_slot):
    assert report(known_slot, 'PETG', [0, 255, 0]) == ('PETG', 'PETG', '00FF00', 'PETG', '00FF00', None)


def test_empty_clears_colour(known_slot):
    assert report(known_slot, '', None) == ('empty', None, None, 'EMPTY', None, None)


def test_unchanged_report_keeps_edit(edited_slot):
    row = report(edited_slot, 'PLA', [255, 0, 0])
    assert row[:5] == ('ABS', 'Blue', '0000FF', 'PLA', 'FF0000')
    assert row.edited_at is not None


def test_changed_colour_replaces_edit(edited_slot):
    assert report(edited_slot, 'PLA', [0, 255, 0]) == ('PLA', 'PLA', '00FF00', 'PLA', '00FF00', None)


def test_empty_again_still_unloads_an_edited_slot(printer):
    # Pins the empty rule inside the write: the report is unchanged (EMPTY again) and the slot was
    # edited by hand, so only ":empty=1" in the WHERE clause lets the unload through.
    with printer.begin() as conn:
        conn.execute(text("INSERT INTO filament_slots (printer_id,slot_number,filament_type,color,color_hex,"
                          "reported_type,reported_color_hex,edited_at) "
                          "VALUES (9,1,'ABS','Blue','0000FF','EMPTY',NULL,CURRENT_TIMESTAMP)"))
    assert report(printer, '', None) == ('empty', None, None, 'EMPTY', None, None)


def test_inserts_unknown_slot(printer):
    assert report(printer, 'PLA', [255, 0, 0]) == ('PLA', 'PLA', 'FF0000', 'PLA', 'FF0000', None)
