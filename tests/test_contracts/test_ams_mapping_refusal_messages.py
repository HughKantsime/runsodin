"""B142: AMS mapping refusal messages name the exact fault and numbering."""
import json
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text

from core.print_payload import MappingSlotUnavailable, validate_mapping
from modules.jobs.ams_mapping import vector_entries
from modules.printers.slot_feed_policy import flagged_mapping_reason


SPARSE_FILAMENTS = json.dumps([
    {'slot': 1, 'type': 'PLA', 'color': '#111111'},
    {'slot': 2, 'type': 'PLA', 'color': '#222222'},
    {'slot': 3, 'type': 'PLA', 'color': '#333333'},
    {'slot': 5, 'type': 'PLA', 'color': '#555555'},
])
GAP_FREE_FILAMENTS = json.dumps([
    {'slot': 1, 'type': 'PLA'},
    {'slot': 2, 'type': 'PLA'},
    {'slot': 3, 'type': 'PLA'},
    {'slot': 4, 'type': 'PLA'},
])
FOUR_SLOTS = {1: 'PLA', 2: 'PLA', 3: 'PLA', 4: 'PLA'}


def test_sparse_file_positions_refused_with_expected_and_sent_ids():
    mapping = [
        {'source_slot': 0, 'target_slot': 1},
        {'source_slot': 1, 'target_slot': 2},
        {'source_slot': 2, 'target_slot': 3},
        {'source_slot': 3, 'target_slot': 4},
    ]
    with pytest.raises(HTTPException) as exc:
        validate_mapping(mapping, SPARSE_FILAMENTS, FOUR_SLOTS, 'bambu')
    assert exc.value.status_code == 400
    assert '1, 2, 3, 5' in exc.value.detail
    assert '0, 1, 2, 3' in exc.value.detail
    assert exc.value.detail == (
        "AMS mapping source_slot must be the file's filament ID. "
        "This file uses filament IDs 1, 2, 3, 5; the mapping sent 0, 1, 2, 3."
    )


def test_sparse_file_unsorted_inputs_are_sorted_in_refusal():
    unsorted_filaments = json.dumps([
        {'slot': 5, 'type': 'PLA'},
        {'slot': 2, 'type': 'PLA'},
        {'slot': 1, 'type': 'PLA'},
        {'slot': 3, 'type': 'PLA'},
    ])
    mapping = [
        {'source_slot': 3, 'target_slot': 1},
        {'source_slot': 0, 'target_slot': 2},
        {'source_slot': 2, 'target_slot': 3},
        {'source_slot': 1, 'target_slot': 4},
    ]
    with pytest.raises(HTTPException) as exc:
        validate_mapping(mapping, unsorted_filaments, FOUR_SLOTS, 'bambu')
    assert exc.value.status_code == 400
    assert '1, 2, 3, 5' in exc.value.detail
    assert '0, 1, 2, 3' in exc.value.detail


def test_sparse_file_with_file_ids_accepted_with_unchanged_vector():
    mapping = [
        {'source_slot': 1, 'target_slot': 1},
        {'source_slot': 2, 'target_slot': 2},
        {'source_slot': 3, 'target_slot': 3},
        {'source_slot': 5, 'target_slot': 4},
    ]
    assert validate_mapping(mapping, SPARSE_FILAMENTS, FOUR_SLOTS, 'bambu') == [0, 1, 2, -1, 3]


def test_gap_free_file_with_legacy_positions_still_accepted():
    mapping = [
        {'source_slot': 0, 'target_slot': 1},
        {'source_slot': 1, 'target_slot': 2},
        {'source_slot': 2, 'target_slot': 3},
        {'source_slot': 3, 'target_slot': 4},
    ]
    assert validate_mapping(mapping, GAP_FREE_FILAMENTS, FOUR_SLOTS, 'bambu') == [0, 1, 2, 3]


def test_repeated_source_slot_names_repeated_value():
    filaments = json.dumps([{'slot': 1, 'type': 'PLA'}, {'slot': 2, 'type': 'PLA'}])
    mapping = [
        {'source_slot': 2, 'target_slot': 1},
        {'source_slot': 2, 'target_slot': 2},
    ]
    with pytest.raises(HTTPException) as exc:
        validate_mapping(mapping, filaments, FOUR_SLOTS, 'bambu')
    assert exc.value.status_code == 400
    assert exc.value.detail == 'AMS mapping source_slot 2 appears more than once.'


def test_repeated_position_on_sparse_file_names_source_slot():
    mapping = [{'source_slot': source, 'target_slot': 1} for source in (0, 0, 2, 3)]
    with pytest.raises(HTTPException) as exc:
        validate_mapping(mapping, SPARSE_FILAMENTS, FOUR_SLOTS, 'bambu')
    assert exc.value.status_code == 400
    assert exc.value.detail == 'AMS mapping source_slot 0 appears more than once.'


@pytest.mark.parametrize('bad_entry', [
    {'source_slot': True, 'target_slot': 1},
    {'source_slot': 1, 'target_slot': False},
    {'source_slot': '1', 'target_slot': 1},
    {'source_slot': 1.0, 'target_slot': 1},
    {'source_slot': 1, 'target_slot': None},
])
def test_non_integer_source_or_target_refused_with_whole_numbers_message(bad_entry):
    filaments = json.dumps([{'slot': 1, 'type': 'PLA'}])
    with pytest.raises(HTTPException) as exc:
        validate_mapping([bad_entry], filaments, FOUR_SLOTS, 'bambu')
    assert exc.value.status_code == 400
    assert exc.value.detail == 'AMS mapping source_slot and target_slot must be whole numbers'


@pytest.mark.parametrize('bad_target', [0, 25, -1, 10**6, -(10**6)])
def test_target_outside_1_to_24_refused_with_bounds_and_value(bad_target):
    filaments = json.dumps([{'slot': 1, 'type': 'PLA'}])
    with pytest.raises(HTTPException) as exc:
        validate_mapping([{'source_slot': 1, 'target_slot': bad_target}], filaments, FOUR_SLOTS, 'bambu')
    assert exc.value.status_code == 400
    assert exc.value.detail == f'AMS mapping target_slot must be 1 to 24; got {bad_target}'


@pytest.mark.parametrize(('field', 'detail'), [
    ('source_slot', "AMS mapping source_slot must be the file's filament ID."),
    ('target_slot', 'AMS mapping target_slot must be 1 to 24'),
])
@pytest.mark.parametrize('value', [
    pytest.param(10**4300, id='over-decimal-limit'),
    10**6 + 1, -(10**6 + 1),
])
def test_oversized_slot_returns_400_without_echoing_value(field, detail, value):
    entry = {'source_slot': 1, 'target_slot': 1}
    entry[field] = value
    with pytest.raises(HTTPException) as exc:
        validate_mapping([entry], json.dumps([{'slot': 1}]), FOUR_SLOTS, 'bambu')
    assert exc.value.status_code == 400
    assert exc.value.detail == detail


def test_repeated_oversized_source_returns_400_without_formatting():
    mapping = [{'source_slot': 10**4300, 'target_slot': 1} for _ in range(4)]
    with pytest.raises(HTTPException) as exc:
        validate_mapping(mapping, SPARSE_FILAMENTS, FOUR_SLOTS, 'bambu')
    assert exc.value.status_code == 400
    assert exc.value.detail == 'The same source_slot appears more than once in the AMS mapping.'


def test_unavailable_target_slot_names_slot_number():
    filaments = json.dumps([{'slot': 1, 'type': 'PLA'}])
    with pytest.raises(MappingSlotUnavailable) as exc:
        validate_mapping([{'source_slot': 1, 'target_slot': 16}], filaments, FOUR_SLOTS, 'bambu')
    assert exc.value.status_code == 400
    assert exc.value.target_slot == 16
    assert exc.value.detail == 'AMS slot 16 is not available on this printer'


def test_vector_entries_refusals_name_filament_id():
    filaments = json.dumps([{'slot': 1, 'type': 'PETG'}, {'slot': 3, 'type': 'PETG'}])
    with pytest.raises(HTTPException) as unmapped:
        vector_entries([3, -1, -1], filaments)
    assert unmapped.value.status_code == 400
    assert unmapped.value.detail == 'AMS mapping must assign a tray to filament ID 3'

    with pytest.raises(HTTPException) as unused:
        vector_entries([3, 2, 2], filaments)
    assert unused.value.status_code == 400
    assert unused.value.detail == 'AMS mapping must use -1 for unused filament ID 2'


def test_slot_feed_policy_names_unreported_ht_slot():
    engine = create_engine('sqlite:///:memory:')
    with engine.connect() as conn:
        conn.execute(text('CREATE TABLE printers (id INTEGER PRIMARY KEY, api_type TEXT, created_at TEXT, '
                          'model TEXT, machine_type TEXT, installed_nozzles TEXT, slot_count INTEGER, ams_reported_units TEXT)'))
        conn.execute(text('CREATE TABLE system_config (key TEXT PRIMARY KEY, value TEXT)'))
        conn.execute(text('CREATE TABLE filament_slots (printer_id INTEGER, slot_number INTEGER, do_not_feed BOOLEAN, do_not_feed_note TEXT)'))
        conn.execute(text("INSERT INTO printers (id, api_type, created_at) VALUES (9, 'bambu', '2026-01-01')"))
        reason = flagged_mapping_reason(conn, 9, [16])
    engine.dispose()
    assert reason == 'AMS slot 17 is not reported by the printer right now'
