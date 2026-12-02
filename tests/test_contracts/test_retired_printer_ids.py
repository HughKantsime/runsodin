import pytest
from sqlalchemy.orm import Session

from core.models import SystemConfig
from core.registry import registry
from core.schema import bootstrap_database
from modules.organizations.services import EducationPolicyService
from modules.printers.printer_deletion import delete_printer
from modules.printers.services import create_printer_record
from modules.system.maintenance_status import _applies
from modules.system.models import MaintenanceTask
from tests.test_contracts.test_classroom_poc import classroom_db
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine


MARK = 'printers.retired_id_high_water'
ADMIN = {'id': 1, 'role': 'admin', 'group_id': None}


@pytest.fixture
def farm(classroom_db, tier_license, monkeypatch):
    tier_license('pro', max_printers=10)
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())
    return classroom_db


def test_delete_highest_printer_without_prints(farm):
    assert create_printer_record(farm, name='First').id == 1
    assert create_printer_record(farm, name='Second').id == 2
    farm.commit()
    assert delete_printer(farm, 2, ADMIN).status_code == 204
    assert create_printer_record(farm, name='Third').id == 3


def test_saved_maintenance_target_does_not_follow_replacement(farm):
    old = create_printer_record(farm, name='Old')
    task = MaintenanceTask(name='Inspect rails', applies_to='printers', applies_to_values=[old.id])
    farm.add(task)
    farm.commit()
    assert _applies(task, old)
    # Keep a snapshot to exercise ID allocation independently of delete-time target cleanup.
    farm.expunge(task)
    assert delete_printer(farm, old.id, ADMIN).status_code == 204
    assert not _applies(task, create_printer_record(farm, name='Replacement'))


@pytest.mark.parametrize('order', [(1, 2), (2, 1)])
def test_deletes_preserve_greatest_retired_id(farm, order):
    for name in ('First', 'Second'):
        create_printer_record(farm, name=name)
    farm.commit()
    for printer_id in order:
        assert delete_printer(farm, printer_id, ADMIN).status_code == 204
    mark = farm.get(SystemConfig, MARK)
    assert mark is not None and mark.value == 2
    assert create_printer_record(farm, name='Third').id == 3


@pytest.mark.postgresql
@pytest.mark.parametrize('native_engine', ['postgresql'], indirect=True)
def test_postgresql_creation_uses_sequence(native_engine, tier_license):
    bootstrap_database(native_engine)
    tier_license('pro', max_printers=10)
    with Session(native_engine) as db:
        first = create_printer_record(db, name='First').id
        db.add(SystemConfig(key=MARK, value=first + 100))
        db.commit()
        assert create_printer_record(db, name='Second').id == first + 1
