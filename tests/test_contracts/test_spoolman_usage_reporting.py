"""The reporting choice applies to new deductions, in the transaction that records them."""
import pytest
import requests
from sqlalchemy import text

from core import filament_ledger as ledger
from core.config import settings
from core.dependencies import get_current_user
from core.models import SystemConfig
from core.print_attempts import sqlalchemy_runner
from core.spoolman_settings import (
    REPORTING_KEY, get_usage_reporting, set_spoolman_url, set_usage_reporting, spoolman_server_id,
)
from tests.test_contracts.test_archive_filament_settlement import post, settlement_case
from tests.test_contracts.test_archive_persistence_accounting_behavior import archive_case, review_db
from tests.test_contracts.test_cert_E_integ_spoolman import odin, _background_threads, _completion_case
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_spoolman_delivery_queue import archive_module, queue_db, _linked_spool
from tests.test_contracts.test_spoolman_import import _make_spool, import_api

BASE = "http://example.invalid"
MODES = ("legacy", "all", "manual_only", "none")


def choose(db, mode):
    set_usage_reporting(db, mode)
    db.commit()


@pytest.mark.parametrize("value", [None, "", "sometimes", True, ["all"]])
def test_invalid_stored_reporting_defaults_to_legacy(review_db, value):
    assert get_usage_reporting(review_db) == "legacy"
    review_db.add(SystemConfig(key=REPORTING_KEY, value=value))
    review_db.commit()
    assert get_usage_reporting(review_db) == "legacy"


@pytest.mark.parametrize("value", [None, "", "sometimes", True, ["all"]])
def test_invalid_reporting_is_refused_before_save(review_db, value):
    choose(review_db, "manual_only")
    with pytest.raises(ValueError):
        set_usage_reporting(review_db, value)
    review_db.commit()
    assert get_usage_reporting(review_db) == "manual_only"


def test_reporting_is_install_admin_only_and_independent_of_environment_url(odin, monkeypatch):
    from modules.system import routes_config
    client, _ = odin
    client.app.include_router(routes_config.router)
    user = dict(id=3, username="admin", role="admin", group_id=None, is_active=True)
    client.app.dependency_overrides[get_current_user] = lambda: user
    monkeypatch.setattr(settings, "spoolman_url", BASE)
    key = "spoolman_usage_reporting"
    assert client.get("/config").json()[key] == "legacy"
    for mode in MODES:
        assert client.put("/config", json={key: mode}).status_code == 200
        assert client.get("/config").json()[key] == mode
    for invalid in ("sometimes", None, True):
        assert client.put("/config", json={key: invalid}).status_code == 422
    assert client.put("/config", json={"blackout_start": "21:00"}).status_code == 200
    assert client.get("/config").json()[key] == "none"
    for role, group in [("admin", 1), ("operator", None), ("viewer", 1)]:
        user.update(role=role, group_id=group)
        assert key not in client.get("/config").json()
        assert client.put("/config", json={key: "all"}).status_code == 403


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("base", [BASE, ""])
def test_print_deductions_follow_the_choice_without_changing_stock(archive_case, review_db, monkeypatch, mode, base):
    archive, engine = archive_case
    monkeypatch.setattr(settings, "spoolman_url", base)
    review_db.execute(text("UPDATE spools SET spoolman_spool_id=42 WHERE id=7099"))
    choose(review_db, mode)
    assert archive.create_print_archive(7099, 9, True)
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT remaining_weight_g FROM spools WHERE id=7099").scalar_one() == 960
        deliveries = c.exec_driver_sql("SELECT grams_used FROM filament_delivery_outbox").scalars().all()
        assert deliveries == ([40] if base and mode in ("legacy", "all") else [])


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("base", [BASE, ""])
def test_monitor_deduction_before_archive_is_reported_once_only_in_all(archive_case, review_db, monkeypatch, mode, base):
    archive, engine = archive_case
    monkeypatch.setattr(settings, "spoolman_url", base)
    review_db.execute(text("UPDATE spools SET spoolman_spool_id=42 WHERE id=7099"))
    choose(review_db, mode)
    with engine.begin() as c:
        assert ledger.record_job_filament(sqlalchemy_runner(c), 7099, source="moonraker", print_job_id=7099,
                                          grams_by_spool={7099: 40, 7100: 40}).deducted
    assert archive.create_print_archive(7099, 9, True)
    rows = review_db.execute(text("SELECT print_job_id,grams_used FROM filament_delivery_outbox")).all()
    assert rows == ([(7099, 40)] if base and mode == "all" else [])


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("base", [BASE, ""])
def test_settlement_reports_only_print_deductions(settlement_case, review_db, monkeypatch, mode, base):
    monkeypatch.setattr(settings, "spoolman_url", base)
    review_db.execute(text("UPDATE spools SET spoolman_spool_id=42 WHERE id=7099"))
    choose(review_db, mode)
    assert post(settlement_case, entries=[dict(spool_id=7099, grams=40)]).status_code == 200
    rows = review_db.execute(text("SELECT grams_used FROM filament_delivery_outbox")).scalars().all()
    assert rows == ([40] if base and mode in ("legacy", "all") else [])


@pytest.mark.parametrize("mode", MODES)
def test_completing_a_job_by_hand_still_counts_as_print_usage(odin, review_db, monkeypatch, mode):
    from modules.inventory import services
    client, _ = odin
    choose(review_db, mode)
    _completion_case(review_db)
    sent = []
    monkeypatch.setattr(services, "push_consumption_to_spoolman", sent.extend)
    threads = _background_threads(monkeypatch)
    assert client.post("/jobs/101/complete").status_code == 200
    for thread in threads:
        thread.join(timeout=5)
    assert [row["grams"] for row in sent] == ([12.75] if mode in ("legacy", "all") else [])
    assert review_db.execute(text("SELECT remaining_weight_g FROM spools WHERE id=101")).scalar_one() == 87.25


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("base", [BASE, ""])
def test_manual_routes_freeze_signed_changes_and_never_backfill(odin, review_db, monkeypatch, mode, base):
    client, _ = odin
    monkeypatch.setattr(settings, "spoolman_url", base)
    choose(review_db, mode)
    response = client.post("/spools", json={"filament_id": 101, "spoolman_spool_id": 42,
                                            "initial_weight_g": 1000, "spool_weight_g": 200})
    sid = response.json()["id"]
    path = f"/spools/{sid}"
    assert client.post(path + "/use", json={"weight_used_g": 17.5}).status_code == 200
    assert client.patch(path, json={"remaining_weight_g": 990}).status_code == 200
    assert client.post(path + "/weigh", json={"gross_weight_g": 1170}).status_code == 200
    assert client.post(path + "/weigh", json={"gross_weight_g": 1205}).status_code == 200
    assert client.post(path + "/weigh", json={"gross_weight_g": 1205}).status_code == 200
    assert client.patch(path, json={"remaining_weight_g": 950}).status_code == 200
    choose(review_db, "all")
    usage = review_db.execute(text("SELECT id,weight_used_g FROM spool_usage ORDER BY id")).all()
    assert [r.weight_used_g for r in usage] == [17.5, 20, 55]
    rows = review_db.execute(text("""SELECT d.*, s.economic_birth_nonce AS nonce FROM filament_delivery_outbox d
        JOIN spools s ON s.id=d.spool_id ORDER BY d.created_at,d.id""")).all()
    if not base or mode in ("legacy", "none"):
        assert not rows
        return
    assert [(r.grams_used, r.usage_id) for r in rows] == [
        (17.5, usage[0].id), (-7.5, None), (20, usage[1].id), (-35, None), (55, usage[2].id)]
    for row in rows:
        assert row.print_job_id is None and not row.legacy and row.state == "pending"
        assert row.spool_birth_nonce == row.nonce and row.nonce
        assert row.spoolman_spool_id == 42 and row.server_id == spoolman_server_id(BASE)
    assert client.patch(path, json={"spoolman_spool_id": None}).status_code == 200
    assert client.post(path + "/use", json={"grams": 1}).status_code == 200
    assert review_db.execute(text("SELECT state,outcome_reason FROM filament_delivery_outbox")).all() == [
        ("failed", "unlinked")] * 5


@pytest.mark.parametrize("status", [200, 422, 503])
def test_use_then_increase_send_only_signed_deltas_in_order(queue_db, monkeypatch, status):
    from core import spoolman_client
    monkeypatch.setattr(settings, "spoolman_url", BASE)
    db = queue_db
    db.execute(text("INSERT INTO filament_library(id,brand,name) VALUES(7099,'Fixture','PLA')"))
    _linked_spool(db, 7099, 1, 42, "a" * 32)
    db.execute(text("UPDATE spools SET remaining_weight_g=100 WHERE id=7099"))
    choose(db, "manual_only")
    run = sqlalchemy_runner(db)
    ledger.record_manual_usage(run, 7099, 5)
    ledger.record_balance_edit(run, 7099, 105)
    db.commit()
    calls = []

    def receive(session, method, url, **kwargs):
        calls.append((method, url.removeprefix(BASE), kwargs.get("json")))
        response = requests.Response()
        response.status_code = status if len(calls) == 4 else 200
        response._content = b'{"used_weight":3}'
        return response

    monkeypatch.setattr(spoolman_client, "spoolman_destination_ips", lambda *a: ["192.0.2.1"])
    monkeypatch.setattr(requests.Session, "request", receive)
    archive_module.deliver_filament_outbox(include_legacy=False)
    assert sum(archive_module.deliver_filament_outbox().values()) == 0
    path = "/api/v1/spool/42"
    assert calls == [("GET", path, None), ("PUT", path + "/use", {"use_weight": 5}),
                     ("GET", path, None), ("PUT", path + "/use", {"use_weight": -10})]
    assert db.execute(text("SELECT remaining_weight_g FROM spools WHERE id=7099")).scalar_one() == 105
    expected = {200: ("sent", None), 422: ("failed", "refused: HTTP 422"), 503: ("outcome_unknown", "HTTP 503")}
    assert db.execute(text("""SELECT state,outcome_reason,upstream_used_before FROM filament_delivery_outbox
        WHERE grams_used<0""")).one() == (*expected[status], 3)


def test_clearing_url_preserves_only_the_original_delivery(archive_case, review_db, monkeypatch):
    from modules.inventory.spoolman_delivery import Outcome

    archive, engine = archive_case
    monkeypatch.setattr(settings, "spoolman_url", "")
    review_db.execute(text("UPDATE spools SET spoolman_spool_id=42 WHERE id=7099"))
    set_spoolman_url(review_db, BASE)
    choose(review_db, "all")
    run = sqlalchemy_runner(review_db)
    ledger.record_manual_usage(run, 7099, 3)
    review_db.commit()
    rows = text("SELECT * FROM filament_delivery_outbox")
    original = review_db.execute(rows).one()
    set_spoolman_url(review_db, "")
    review_db.commit()
    ledger.record_manual_usage(run, 7099, 5)
    review_db.commit()
    assert archive.create_print_archive(7099, 9, True)
    assert archive.deliver_filament_outbox()["skipped"] == 1
    with engine.connect() as c:
        assert c.execute(rows).all() == [original]
        assert c.exec_driver_sql("SELECT remaining_weight_g FROM spools WHERE id=7099").scalar_one() == 952
    set_spoolman_url(review_db, BASE)
    review_db.commit()
    sent = []
    monkeypatch.setattr(archive, "_sync_spoolman_consumption", lambda *args: sent.append(args[:3]) or Outcome("sent"))
    assert archive.deliver_filament_outbox()["sent"] == 1
    assert sent == [(BASE, 42, 3)]


def test_manual_queue_rolls_back_with_ledger(archive_case, review_db, monkeypatch):
    monkeypatch.setattr(settings, "spoolman_url", BASE)
    db = review_db
    db.execute(text("UPDATE spools SET spoolman_spool_id=42 WHERE id=7099"))
    choose(db, "all")
    run = sqlalchemy_runner(db)
    ledger.record_manual_usage(run, 7099, 3)
    ledger.record_weighed_spool(run, 7099, 999)
    assert db.execute(text("SELECT COUNT(*) FROM filament_delivery_outbox")).scalar_one() == 2
    db.rollback()
    assert db.execute(text("SELECT COUNT(*) FROM filament_delivery_outbox")).scalar_one() == 0
    assert db.execute(text("SELECT COUNT(*) FROM spool_usage")).scalar_one() == 0
    assert db.execute(text("SELECT remaining_weight_g FROM spools WHERE id=7099")).scalar_one() == 1000


def test_import_unknown_balance_ams_and_rfid_merge_undo_never_report(import_api):
    client, db, rows = import_api
    choose(db, "all")
    rows.extend([_make_spool(1), _make_spool(2)])
    preview = client.post("/api/spoolman/import/preview").json()
    result = client.post("/api/spoolman/import", json={"snapshot": preview["snapshot"]})
    source, target = result.json()["spool_ids"]
    run = sqlalchemy_runner(db)
    db.execute(text("UPDATE spools SET remaining_weight_g=NULL WHERE id=:id"), {"id": source})
    ledger.record_weighed_spool(run, source, 900)
    ledger.record_ams_measurement(run, source, 750, 9)
    ledger.transfer_rfid_balance(run, source, target)
    ledger.restore_sealed_rfid_balance(run, target, dict(measured_at=None, measured_g=None, measured_printer_id=None))
    db.commit()
    assert db.execute(text("SELECT COUNT(*) FROM filament_delivery_outbox")).scalar_one() == 0
