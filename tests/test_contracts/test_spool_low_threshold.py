"""Spool and personal low-stock crossings, through committed inventory writes."""
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from modules.notifications import alert_dispatch, channels
from tests.test_contracts.test_inventory_claim_acceptance import inventory_client, review_db


@pytest.fixture
def spool(inventory_client, review_db, monkeypatch):
    db = review_db
    monkeypatch.setattr(alert_dispatch, "engine", db.get_bind())
    monkeypatch.setattr(channels, "send_webhook", Mock())
    monkeypatch.setattr(alert_dispatch, "get_event_bus", Mock())
    db.execute(text("UPDATE printers SET api_type='moonraker' WHERE id=9"))
    db.execute(text("INSERT INTO spools(id,filament_id,status,org_id,location_printer_id,"
                    "initial_weight_g,remaining_weight_g,low_stock_threshold_g,spool_weight_g) "
                    "VALUES(991,990,'active',1,9,1000,180,175,100)"))
    db.commit()
    return "/api/spools/991"


def alerts(db):
    return db.execute(text("SELECT user_id,title,message FROM alerts "
                           "WHERE spool_id=991 AND alert_type='spool_low' ORDER BY id")).all()


@pytest.mark.parametrize("threshold", [175, None, 100])
def test_deduction_matches_badge_and_filters_then_rearms(spool, inventory_client, review_db, threshold):
    db = review_db
    limit = threshold if threshold is not None else 50
    db.execute(text("UPDATE spools SET low_stock_threshold_g=:limit WHERE id=991"), {"limit": threshold})
    db.commit()
    client = inventory_client
    for grams in (limit + 1, limit, limit - 1, limit - 2):
        balance = client.get(spool).json()["remaining_weight_g"]
        assert client.post(spool + "/use", json={"weight_used_g": balance - grams}).status_code == 200
        low = grams < limit
        assert client.get(spool).json()["is_low_stock"] is low
        assert client.get("/api/spools").json()[0]["is_low_stock"] is low
        for url in ("/api/spools?low_stock=true", "/api/spools/low-stock"):
            assert [row["id"] for row in client.get(url).json()] == ([991] if low else [])
        assert sorted(a.user_id for a in alerts(db)) == ([1, 2, 3, 4] if low else [])
    assert all("Synthetic Test PETG" in a.title and a.message.startswith(f"{limit - 1} g remaining")
               for a in alerts(db))
    # Another check of the same crossing must use the persisted claim.
    db.get_bind().dispose()
    alert_dispatch.check_low_spool(991, limit, limit - 1)
    assert len(alerts(db)) == 4
    assert client.post(spool + "/weigh", json={"gross_weight_g": limit + 100}).status_code == 200
    assert client.patch(spool, json={"remaining_weight_g": limit - 1}).status_code == 200
    assert sorted(a.user_id for a in alerts(db)) == [1, 1, 2, 2, 3, 3, 4, 4]


@pytest.mark.parametrize("status,threshold,before", [
    ("archived", 175, 180), ("empty", 175, 180), ("active", 0, 180), ("active", 175, None),
])
def test_no_crossing_for_retired_disabled_or_first_measurement(spool, review_db, status, threshold, before):
    review_db.execute(text("UPDATE spools SET status=:status, low_stock_threshold_g=:limit WHERE id=991"),
                      {"status": status, "limit": threshold})
    review_db.commit()
    alert_dispatch.check_low_spool(991, before, 40)
    assert alerts(review_db) == []
    alert_dispatch.get_event_bus().publish.assert_not_called()


def test_shared_threshold_even_when_every_person_chooses_another(spool, inventory_client, review_db):
    review_db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,threshold_value) "
                           "SELECT id,'spool_low',TRUE,120 FROM users"))
    review_db.commit()
    assert inventory_client.patch(spool, json={"remaining_weight_g": 174}).status_code == 200
    assert alerts(review_db) == []
    alert_dispatch.get_event_bus().publish.assert_called_once()
    assert "175 g" in alert_dispatch.get_event_bus().publish.call_args.args[0].data["message"]
    assert inventory_client.patch(spool, json={"remaining_weight_g": 119}).status_code == 200
    assert sorted(a.user_id for a in alerts(review_db)) == [1, 2, 3, 4]
    assert all("120 g" in a.message for a in alerts(review_db))
    assert alert_dispatch.get_event_bus().publish.call_args.args[0].data["_skip_mqtt"]


def test_unloaded_spool_uses_its_own_organization(spool, inventory_client, review_db):
    review_db.execute(text("UPDATE spools SET location_printer_id=NULL WHERE id=991"))
    review_db.commit()
    assert inventory_client.patch(spool, json={"remaining_weight_g": 160}).status_code == 200
    assert sorted(a.user_id for a in alerts(review_db)) == [1, 2, 3, 4]
    assert all("None" not in a.title for a in alerts(review_db))


def test_new_preferences_follow_the_spool_until_overridden(review_db):
    from modules.notifications.alert_dispatcher import seed_alert_preferences

    seed_alert_preferences(review_db, 1)
    assert review_db.execute(text("SELECT threshold_value FROM alert_preferences "
                                  "WHERE user_id=1 AND alert_type='spool_low'")).scalar_one() is None
