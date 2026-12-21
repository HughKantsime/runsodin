"""Spool and personal low-stock crossings, through committed inventory writes."""
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from modules.notifications import alert_dispatch, alert_dispatcher, channels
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


@pytest.mark.parametrize("personal,stock,expected", [
    (100, 50, 100), (None, 50, 100), (100, 175, 175), (20, 50, 50), (20, 0, 20),
    (20, None, 50),
])
def test_first_crossing(spool, inventory_client, review_db, personal, stock, expected):
    db = review_db
    db.execute(text("UPDATE spools SET low_stock_threshold_g=:stock WHERE id=991"), {"stock": stock})
    if personal is not None:
        db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,threshold_value) "
                        "SELECT id,'spool_low',TRUE,:personal FROM users"), {"personal": personal})
    db.commit()
    for grams in (expected + 1, expected, expected - 1):
        assert inventory_client.patch(spool, json={"remaining_weight_g": grams}).status_code == 200
        assert sorted(a.user_id for a in alerts(db)) == ([1, 2, 3, 4] if grams < expected else [])
    assert {a.message for a in alerts(db)} == {f"{expected - 1} g remaining (threshold: {expected} g)"}


@pytest.fixture
def webhook(spool, review_db, monkeypatch):
    from core.registry import registry
    from modules.organizations.services import OrgSettingsService

    webhook = Mock()
    monkeypatch.setitem(registry._providers, "OrgSettingsProvider", OrgSettingsService())
    monkeypatch.setattr(alert_dispatcher, "_send_org_webhook", webhook)
    review_db.execute(text("""UPDATE groups SET settings_json='{"webhook_url":"https://example.invalid"}' WHERE id=1"""))
    review_db.commit()
    return webhook


@pytest.mark.parametrize("personal", [100, None])
def test_webhook_still_fires_below_100_when_spool_level_is_50(webhook, review_db, personal):
    review_db.execute(text("UPDATE spools SET low_stock_threshold_g=50 WHERE id=991"))
    if personal is not None:
        review_db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,threshold_value) "
                               "SELECT id,'spool_low',TRUE,100 FROM users"))
    review_db.commit()
    alert_dispatch.check_low_spool(991, 180, 100)
    webhook.assert_not_called()
    alert_dispatch.check_low_spool(991, 100, 99)
    webhook.assert_called_once()
    assert [a.message for a in alerts(review_db)] == ["99 g remaining (threshold: 100 g)"] * 4
    review_db.execute(text("UPDATE alerts SET is_read=TRUE"))
    review_db.commit()
    alert_dispatch.check_low_spool(991, 99, 49)
    webhook.assert_called_once()
    assert len(alerts(review_db)) == 4


@pytest.mark.parametrize("start", [160, 200])
def test_personal_crossing_with_higher_spool_level(webhook, review_db, start):
    alert_dispatch.check_low_spool(991, start, 90)
    assert [a.message for a in alerts(review_db)] == ["90 g remaining (threshold: 100 g)"] * 4
    webhook.assert_called_once()


@pytest.mark.parametrize("personal,stock,start,first,last,read", [
    (100, 175, 200, 170, 90, True),
    (100, 175, 200, 170, 90, False),
    (20, 50, 60, 49, 19, True),
])
def test_spool_then_personal_crossing(webhook, review_db, personal, stock, start, first, last, read):
    db = review_db
    db.execute(text("UPDATE spools SET low_stock_threshold_g=:stock WHERE id=991"), {"stock": stock})
    db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,threshold_value) "
                    "SELECT id,'spool_low',TRUE,:personal FROM users"), {"personal": personal})
    db.commit()
    alert_dispatch.check_low_spool(991, start, first)
    webhook.assert_not_called()
    expected = [f"{first} g remaining (threshold: {stock} g)"] * 4
    assert [a.message for a in alerts(db)] == expected
    assert db.execute(text("SELECT key FROM system_config WHERE key LIKE 'spool-low:991:%'")).scalar_one().endswith(
        f":level:{float(stock)}")
    if read:
        db.execute(text("UPDATE alerts SET is_read=TRUE"))
        db.commit()
        expected += [f"{last} g remaining (threshold: {personal} g)"] * 4
    alert_dispatch.check_low_spool(991, first, last)
    webhook.assert_called_once()
    assert [a.message for a in alerts(db)] == expected


def test_latched_personal_crossing_blocks_only_its_group(spool, review_db):
    db = review_db
    db.execute(text("UPDATE spools SET low_stock_threshold_g=102 WHERE id=991"))
    db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,threshold_value) "
                    "VALUES(1,'spool_low',TRUE,20)"))
    db.commit()
    alert_dispatch.check_low_spool(991, 101, 99)
    assert sorted(a.user_id for a in alerts(db)) == [2, 3, 4]
    db.execute(text("UPDATE alerts SET is_read=TRUE"))
    db.commit()
    alert_dispatch.check_low_spool(991, 99, 103)
    alert_dispatch.check_low_spool(991, 103, 101)
    assert [(a.user_id, a.message) for a in alerts(db)[3:]] == [(1, "101 g remaining (threshold: 102 g)")]


def test_spool_level_recovery_margin_and_unread_suppression(webhook, review_db):
    alert_dispatch.check_low_spool(991, 200, 170)
    assert len(alerts(review_db)) == 4
    review_db.execute(text("UPDATE alerts SET is_read=TRUE"))
    review_db.commit()
    # The 175 g claim rearms at 183.75 g. Leave the second warning unread.
    for refill, count in [(183, 4), (183.75, 8), (200, 8)]:
        alert_dispatch.check_low_spool(991, 170, refill)
        alert_dispatch.check_low_spool(991, refill, 170)
        assert len(alerts(review_db)) == count
    webhook.assert_not_called()


def test_use_to_empty_still_alerts(spool, inventory_client, review_db, webhook):
    review_db.execute(text("UPDATE spools SET remaining_weight_g=120,low_stock_threshold_g=50 WHERE id=991"))
    review_db.commit()
    response = inventory_client.post(spool + "/use", json={"weight_used_g": 120})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "empty"
    assert [a.message for a in alerts(review_db)] == ["0 g remaining (threshold: 100 g)"] * 4
    webhook.assert_called_once()


@pytest.mark.parametrize("limit", [175, 100])
def test_deduction_matches_badge_and_filters_then_rearms(spool, inventory_client, review_db, limit):
    db = review_db
    db.execute(text("UPDATE spools SET low_stock_threshold_g=:limit WHERE id=991"), {"limit": limit})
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
    db.execute(text("UPDATE alerts SET is_read=TRUE"))
    db.commit()
    db.get_bind().dispose()
    alert_dispatch.check_low_spool(991, limit, limit - 1)
    assert len(alerts(db)) == 4
    assert client.post(spool + "/weigh", json={"gross_weight_g": limit + 110}).status_code == 200
    assert client.patch(spool, json={"remaining_weight_g": limit - 1}).status_code == 200
    assert sorted(a.user_id for a in alerts(db)) == [1, 1, 2, 2, 3, 3, 4, 4]


def test_no_crossing_for_archived_spool(spool, review_db):
    review_db.execute(text("UPDATE spools SET status='archived' WHERE id=991"))
    review_db.commit()
    alert_dispatch.check_low_spool(991, 180, 40)
    assert alerts(review_db) == []
    alert_dispatch.get_event_bus().publish.assert_not_called()


def test_unknown_balance_and_first_measurement(spool, inventory_client, review_db):
    review_db.execute(text("UPDATE spools SET remaining_weight_g=NULL WHERE id=991"))
    review_db.commit()
    assert inventory_client.get(spool).json()["is_low_stock"] is True
    assert [s["id"] for s in inventory_client.get("/api/spools?low_stock=true").json()] == [991]
    alert_dispatch.check_low_spool(991, 180, None)
    assert alerts(review_db) == []
    alert_dispatch.check_low_spool(991, None, 40)
    assert sorted(a.user_id for a in alerts(review_db)) == [1, 2, 3, 4]


def test_new_preferences_keep_100_gram_default(review_db):
    from modules.notifications.alert_dispatcher import seed_alert_preferences

    seed_alert_preferences(review_db, 1)
    assert review_db.execute(text("SELECT threshold_value FROM alert_preferences "
                                  "WHERE user_id=1 AND alert_type='spool_low'")).scalar_one() == 100.0
