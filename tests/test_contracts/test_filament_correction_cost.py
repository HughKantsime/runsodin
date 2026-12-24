"""Price the corrected archive through the normal actual-cost reader."""
import json
import pytest
from sqlalchemy.orm import Session

from modules.jobs.cost_actual import cost_actual, load_attempts
from tests.test_contracts.test_cost_actual import PRICING
from tests.test_contracts.test_filament_correction_http import (
    archive_case, charged, correct, query, review_db, settlement_case, undo, write,
)


@pytest.mark.parametrize('estimate', [False, True])
def test_only_material_cost_changes(charged, estimate):
    snapshot = json.loads(query(charged, 'SELECT spool_snapshot FROM print_jobs WHERE id=7099')[0][0])
    for line in snapshot['material_plan']['allocations']:
        line['purchase_inputs'] = dict(state='recorded', price=20, net_weight_g=1000)
    write(charged, 'UPDATE print_jobs SET spool_snapshot=:snapshot WHERE id=7099', dict(snapshot=json.dumps(snapshot)))
    if estimate:
        items = json.loads(query(charged, 'SELECT consumption_json FROM print_archives')[0][0])
        items[0]['quantity_provenance'] = 'sliced_estimate'
        write(charged, 'UPDATE print_archives SET consumption_json=:items', dict(items=json.dumps(items)))

    def read():
        with Session(charged[1]) as db:
            return cost_actual(load_attempts(db, [7099], charged[3])[7099], PRICING)

    before = read()
    assert before['material']['amount'] == (0.4 if estimate else 1.2)
    assert before['material']['complete'] is (not estimate)
    assert before['machine']['amount'] == 0.25
    assert correct(charged, 10 if estimate else 0).status_code == 200
    after = read()
    assert after['material']['amount'] == (0.6 if estimate else 0.4)
    assert after['material']['complete']
    assert before['machine'] == after['machine']
    assert undo(charged).status_code == 200
    assert read() == before


def test_corrected_total_includes_manual_use_and_other_spools(settlement_case):
    from tests.test_contracts.test_archive_filament_settlement import manual, post
    case = settlement_case
    write(case, "UPDATE jobs SET status='failed' WHERE id=7099")
    snapshot = json.loads(query(case, 'SELECT spool_snapshot FROM print_jobs WHERE id=7099')[0][0])
    for line in snapshot['material_plan']['allocations']:
        line['purchase_inputs'] = dict(state='recorded', price=20, net_weight_g=1000)
    write(case, 'UPDATE print_jobs SET spool_snapshot=:snapshot WHERE id=7099', dict(snapshot=json.dumps(snapshot)))
    assert post(case, entries=[dict(spool_id=7099, grams=40), dict(spool_id=7100, grams=20)],
                counted_usage_ids=[manual(case)]).status_code == 200
    assert correct(case, 25).status_code == 200
    assert query(case, 'SELECT filament_used_grams FROM print_archives') == [(45,)]
    with Session(case[1]) as db:
        actual = cost_actual(load_attempts(db, [7099], case[3])[7099], PRICING)
        assert actual['material']['amount'] == 0.9
