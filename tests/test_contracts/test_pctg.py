"""Pin protocol spellings separately from the narrower stored material enum."""
import pytest
from sqlalchemy import text

from core.base import slot_filament_value, stored_filament_value
from core.print_payload import material_match
from modules.printers.ams_drying import stored_limits
from modules.printers.bambu_integration import map_bambu_filament_type
from modules.printers.education_compatibility import canonical_material
from tests.test_contracts.test_education_review_workflow import review_db


@pytest.mark.parametrize('label,expected', [
    ('PLA', 'PLA'), ('ABS', 'ABS'), ('ASA', 'ASA'), ('ASA-CF', 'ASA_CF'),
    ('PETG', 'PETG'), ('PCTG', 'PCTG'), ('TPU', 'TPU'), ('TPU-AMS', 'TPU_AMS'),
    ('PC', 'PC'), ('PA', 'PA'), ('PA-CF', 'NYLON_CF'), ('PA-GF', 'NYLON_GF'),
    ('PA6-CF', 'NYLON_CF'), ('PLA-CF', 'PLA_CF'), ('PET-CF', 'PET_CF'),
    ('PETG-CF', 'PETG_CF'), ('PVA', 'PVA'), ('HIPS', 'HIPS'), ('PLA-AERO', 'PLA'),
    ('PPS', 'PPS'), ('PPS-CF', 'PPS_CF'), ('PPA-CF', 'PPA_CF'), ('PPA-GF', 'NYLON_GF'),
    ('ABS-GF', 'OTHER'), ('ASA-AERO', 'ASA_AERO'), ('PE', 'OTHER'), ('PP', 'OTHER'),
    ('EVA', 'OTHER'), ('PHA', 'OTHER'), ('BVOH', 'OTHER'), ('PE-CF', 'OTHER'),
    ('PP-CF', 'OTHER'), ('PP-GF', 'OTHER'),
])
def test_studio_filament_types(label, expected):
    assert slot_filament_value(label) == stored_filament_value(label) == expected


@pytest.mark.parametrize('label,expected', [
    ('PA6', 'PA'), ('PA12-CF', 'NYLON_CF'), ('PLA+', 'PLA'), ('TPU 95A', 'OTHER'),
    ('PETG-HF', 'PETG'), ('PETG HF', 'PETG'), ('PC-FR', 'PC'), ('PC FR', 'PC'),
    ('PAHT-CF', 'PA'), ('PLA-S', 'PLA_SUPPORT'), ('PA-S', 'PLA_SUPPORT'), ('TPU-AMS', 'TPU_AMS'),
    ('PLAwood', 'PLA'), ('PETGHF', 'PETG'), ('PAHT', 'PA'), ('ABSplus', 'ABS'),
])
def test_existing_family_and_specialty_labels(label, expected):
    assert slot_filament_value(label) == expected


@pytest.mark.parametrize('label', ['PCL', 'PPS-GF', 'PPA', 'PCTG-CF', 'PCé', 'PAwood', 'PPE'])
def test_two_letter_family_does_not_consume_another_word(label):
    assert map_bambu_filament_type(label) == slot_filament_value(label) == 'OTHER'


def test_pctg_is_a_distinct_material_for_matching_and_education():
    assert map_bambu_filament_type(' pctg ') == canonical_material('PCTG') == 'PCTG'
    assert material_match('PCTG', 'PCTG') is True
    for other in ('PC', 'PETG'):
        assert material_match(other, 'PCTG') is False
        assert material_match('PCTG', other) is False


def test_ht_dries_a_reported_pctg_slot_as_petg():
    limits = stored_limits(4, [slot_filament_value('PCTG')])
    assert limits == stored_limits(4, ['PETG'])
    assert limits.temp_c == 65


def test_catalogue_only_recognizes_an_exact_unassigned_type(review_db):
    from modules.inventory.catalogue import backfill_catalogue_materials
    from modules.inventory.models import FilamentLibrary

    entries = [
        FilamentLibrary(brand='Fixture', name='PCTG', catalogue_type=label,
                        catalogue_code=f'fixture-{n}', is_custom=False, material=material)
        for n, (label, material) in enumerate([('PCTG', 'OTHER'), ('PCTG', 'PC'), ('PCL', 'OTHER')])
    ]
    review_db.add_all(entries)
    review_db.flush()
    for _ in range(2):
        backfill_catalogue_materials(review_db.connection())
    review_db.expire_all()
    assert [row.material for row in entries] == ['PCTG', 'PC', 'OTHER']
    assert review_db.execute(text("SELECT entity_id FROM audit_logs WHERE action='filament.catalogue_material_recognized'")).scalars().all() == [entries[0].id]


def test_correcting_pc_changes_admission_but_keeps_a_bound_receipt():
    from core.dispatch_identity import build_identity, receipt_configuration_matches, stable_configuration_key
    from tests.test_contracts.test_dispatch_identity_behavior import creds, KEY

    old = creds(active_materials=['PC'], filament_slots=[[1, 'PC']])
    label = slot_filament_value('PCTG')
    current = creds(active_materials=[label], filament_slots=[[1, label]])
    initial_key = build_identity(old, KEY).configuration_key
    current_key = build_identity(current, KEY).configuration_key
    assert current_key != initial_key
    receipt = dict(configuration_key=initial_key, stable_configuration_key=stable_configuration_key(old, KEY),
                   stable_key_source='dispatch')
    assert receipt_configuration_matches(receipt, current, KEY, current_key)
    assert not receipt_configuration_matches({'configuration_key': initial_key}, current, KEY, current_key)
