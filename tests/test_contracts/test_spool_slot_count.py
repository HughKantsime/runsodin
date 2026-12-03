import pytest
from sqlalchemy import text

from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_inventory_claim_acceptance import inventory_client


def prepare_spool(client, db, slot_count):
    db.execute(text("UPDATE printers SET slot_count = :count WHERE id = 9"), {"count": slot_count})
    db.commit()
    response = client.post("/api/spools", json={"filament_id": 990})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("count, slot, status", [
    (None, 1, 200), (None, 4, 200), (None, 5, 400),
    (2, 2, 200), (2, 3, 400),
])
def test_load_slot_limit(inventory_client, review_db, count, slot, status):
    spool = prepare_spool(inventory_client, review_db, count)
    response = inventory_client.post(
        f"/api/spools/{spool['id']}/load", json={"printer_id": 9, "slot_number": slot},
    )
    assert response.status_code == status, response.text
    if status == 200:
        assert response.json()["success"] is True
        assert response.json()["slot"] == slot
    else:
        assert response.json()["detail"] == f"Invalid slot number (1-{slot - 1})"


@pytest.mark.parametrize("count, limit", [(None, 4), (2, 2)])
def test_scan_assign_slot_limit(inventory_client, review_db, count, limit):
    spool = prepare_spool(inventory_client, review_db, count)
    payload = {"qr_code": spool["qr_code"], "printer_id": 9}
    accepted = inventory_client.post("/api/spools/scan-assign", json={**payload, "slot": limit})
    assert accepted.status_code == 200
    assert accepted.json()["success"] is True
    assert accepted.json()["slot"] == limit

    refused = inventory_client.post("/api/spools/scan-assign", json={**payload, "slot": limit + 1})
    assert refused.status_code == 200
    assert refused.json()["success"] is False
    assert refused.json()["message"] == f"Invalid slot {limit + 1} for P1S-09 (has {limit} slots)"
