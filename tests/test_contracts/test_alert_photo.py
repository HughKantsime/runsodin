"""External stills use only confirmed providers. No request leaves these tests."""
import asyncio
import io
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from PIL import Image
from sqlalchemy import text

from core.system_config_values import write_config_text
from modules.notifications import alert_photos as photos, channels
from modules.vision import printer_native, training_service
from tests.test_contracts.test_api_token_delegation_behavior import token_client
from tests.test_contracts.test_cert_E_notif_wire import wire_app, notif_env, review_db, signed_license

SETTING = "/webhooks/photo-setting"


def test_setting_default_authority_and_idempotent_audit(wire_app, notif_env):
    client, user = wire_app
    assert client.get(SETTING).json() == {"enabled": False}
    assert client.put(SETTING, json={"enabled": "on"}).status_code == 422
    for enabled in (True, True, False):
        response = client.put(SETTING, json={"enabled": enabled})
        assert response.status_code == 200 and response.json() == {"enabled": enabled}
        assert client.get(SETTING).json() == response.json()
    audits = notif_env.scalars(text("SELECT details FROM audit_logs WHERE action='webhooks.photo_setting_changed' ORDER BY id"))
    assert [json.loads(row) for row in audits] == [{"enabled": True}, {"enabled": False}]
    user["group_id"] = 1
    assert client.get(SETTING).status_code == client.put(SETTING, json={"enabled": True}).status_code == 403


def test_read_only_token_cannot_enable_photos(token_client, notif_env):
    from modules.notifications import register
    client, issue = token_client
    register(client.app, Mock())
    notif_env.execute(text("UPDATE users SET group_id=NULL WHERE id=3"))
    notif_env.commit()
    headers = issue(["read"])
    for prefix in ("/api", "/api/v1"):
        assert client.get(prefix + SETTING, headers=headers).json() == {"enabled": False}
        assert client.put(prefix + SETTING, headers=headers, json={"enabled": True}).status_code == 403


@pytest.fixture
def delivery(notif_env, monkeypatch):
    db = notif_env
    db.execute(text("INSERT INTO printers(id,name,is_active,camera_enabled,camera_url) VALUES(19,'Camera',true,true,'rtsp://camera.test')"))
    write_config_text(db, photos.SETTING, "true")
    db.commit()
    posts = []
    def record(url, **kwargs):
        posts.append((url, kwargs))
        return httpx.Response(200)
    # Run the ordinary channel worker inline; the shared capture still runs on its own thread.
    monkeypatch.setattr(channels, "threading", SimpleNamespace(Thread=lambda target, daemon: Mock(start=target)))
    from modules.notifications import webhook_payloads
    monkeypatch.setattr(webhook_payloads, "safe_post", record)
    monkeypatch.setattr(channels, "safe_post", record)
    monkeypatch.setattr(channels, "trusted_post", record)
    capture = Mock(return_value=b"\xff\xd8\xffJPEG")
    monkeypatch.setattr(photos, "alert_jpeg", capture)

    def hook(kind, suffix=0):
        address = {"telegram": "bot|123", "pushover": "user|app", "whatsapp": "phone|to|key",
                   "gotify": "https://hook.test|app"}.get(kind, f"https://hook.test/{suffix}")
        row = db.execute(text("INSERT INTO webhooks(name,url,webhook_type,is_enabled) "
                              "VALUES('test',:url,:kind,true) RETURNING id"), {"url": address, "kind": kind}).scalar_one()
        db.commit()
        return row
    return SimpleNamespace(db=db, hook=hook, posts=posts, capture=capture)


def audits(db):
    return [json.loads(row) for row in db.scalars(text(
        "SELECT details FROM audit_logs WHERE action='camera.sent_external' ORDER BY id"))]


def test_all_eight_current_providers_keep_text_requests_and_never_capture(delivery):
    for kind in ("discord", "telegram", "pushover", "ntfy", "slack", "gotify", "whatsapp", "generic"):
        delivery.hook(kind)
    def send():
        channels.send_webhook("print_failed", "Title", "Details", printer_id=19)
        assert len(delivery.posts) == 8
        for _, request in delivery.posts:
            assert "files" not in request
        result = list(delivery.posts)
        delivery.posts.clear()
        return result
    on = send()
    write_config_text(delivery.db, photos.SETTING, "false")
    delivery.db.commit()
    assert send() == on
    delivery.capture.assert_not_called()
    assert not audits(delivery.db)


@pytest.mark.parametrize("status", [200, 400, 413])
def test_shared_capture_fallback_and_accepted_audit(delivery, monkeypatch, status):
    ids = [delivery.hook("discord", n) for n in range(3)]
    sender = Mock(side_effect=[httpx.Response(status), httpx.Response(200), httpx.Response(200)])
    monkeypatch.setitem(photos.PROVIDER_SENDERS, "discord", sender)
    channels.send_webhook("print_failed", "Title", "Details", printer_id=19)
    delivery.capture.assert_called_once_with(19, None)
    assert sender.call_count == 3
    assert all(call.args[-1] is delivery.capture.return_value for call in sender.call_args_list)
    assert len(delivery.posts) == (0 if status == 200 else 1)
    assert audits(delivery.db) == [{"alert_type": "print_failed", "webhook_ids": ids if status == 200 else ids[1:]}]


@pytest.mark.parametrize("refusal", ["off", "no_printer", "unknown_printer", "inactive", "camera_off", "no_source",
                                      "other_alert", "itar", "controlled_printer", "controlled_job", "history",
                                      "unknown_job", "failed_check", "changed_org", "education"])
def test_each_refusal_preserves_text(delivery, monkeypatch, refusal):
    db = delivery.db
    delivery.hook("discord")
    sender = Mock()
    monkeypatch.setitem(photos.PROVIDER_SENDERS, "discord", sender)
    pid, jid, event = 19, None, "print_failed"
    if refusal == "off":
        write_config_text(db, photos.SETTING, "false")
    elif refusal in ("no_printer", "unknown_printer"):
        pid = None if refusal == "no_printer" else 999
    elif refusal == "inactive":
        db.execute(text("UPDATE printers SET is_active=false WHERE id=19"))
    elif refusal == "camera_off":
        db.execute(text("UPDATE printers SET camera_enabled=false WHERE id=19"))
    elif refusal == "no_source":
        db.execute(text("UPDATE printers SET camera_url=NULL,api_key=NULL,api_host=NULL WHERE id=19"))
    elif refusal == "other_alert":
        event = "printer_offline"
    elif refusal == "itar":
        monkeypatch.setenv("ODIN_ITAR_MODE", "1")
    elif refusal == "changed_org":
        db.execute(text("UPDATE printers SET org_id=2 WHERE id=19"))
    elif refusal == "education":
        write_config_text(db, "education_mode", "true")
    elif refusal == "failed_check":
        monkeypatch.setattr(photos, "any_controlled_data", Mock(side_effect=RuntimeError))
    else:
        db.execute(text("INSERT INTO controlled_audiences(id,name) VALUES(1,'Group')"))
        status = "printing" if refusal == "controlled_printer" else "completed"
        db.execute(text("INSERT INTO jobs(id,item_name,status,printer_id) VALUES(81,'Item',:status,:pid)"),
                   {"status": status, "pid": 10 if refusal == "unknown_job" else 19})
        db.execute(text("INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
                        "VALUES(81,'CUI',1,'Group',7,'test',CURRENT_TIMESTAMP)"))
        jid = {"unknown_job": 999, "controlled_job": 81}.get(refusal)
    db.commit()
    channels.send_webhook(event, "Title", "Details", printer_id=pid, job_id=jid)
    assert len(delivery.posts) == 1 and not audits(db)
    delivery.capture.assert_not_called()
    sender.assert_not_called()


@pytest.mark.parametrize("source", ["stored", "missing_file", "no_path", "other_printer", "training", "bad_jpeg", "oversize"])
def test_detection_source(delivery, monkeypatch, tmp_path, source):
    from modules.vision.services import alert_jpeg
    monkeypatch.setattr(photos, "alert_jpeg", alert_jpeg)
    monkeypatch.setattr(training_service, "VISION_FRAMES_DIR", str(tmp_path))
    buf = io.BytesIO()
    Image.new("RGB", (2, 2)).save(buf, format="JPEG")
    stored, live = buf.getvalue(), b"\xff\xd8\xffLIVE"
    async def snapshot(pid):
        assert pid == 19 and source in ("missing_file", "no_path")
        return live
    monkeypatch.setattr(printer_native, "live_jpeg", snapshot)
    (tmp_path / "19").mkdir()
    if source in ("stored", "bad_jpeg", "oversize"):
        content = b"x" * (printer_native.MAX_SNAPSHOT_BYTES + 1) if source == "oversize" else stored
        (tmp_path / "19" / "frame.jpg").write_bytes(b"html" if source == "bad_jpeg" else content)
    delivery.db.execute(text("INSERT INTO vision_detections(id, printer_id, detection_type, confidence, status, frame_path) "
                             "VALUES(4,:pid,'spaghetti',1.0,:status,:path)"),
                        {"pid": 10 if source == "other_printer" else 19,
                         "status": "training" if source == "training" else "pending",
                         "path": None if source == "no_path" else "19/frame.jpg"})
    delivery.db.commit()
    delivery.hook("discord")
    sender = Mock(return_value=httpx.Response(200))
    monkeypatch.setitem(photos.PROVIDER_SENDERS, "discord", sender)
    channels.send_webhook("spaghetti_detected", "Title", "Body", printer_id=19, detection_id=4)
    if source in ("stored", "missing_file", "no_path"):
        assert sender.call_args.args[-1] == (stored if source == "stored" else live)
        assert not delivery.posts
    else:
        sender.assert_not_called()
        assert len(delivery.posts) == 1


@pytest.mark.parametrize("body", [b"html", b"\xff\xd8\xff" + bytes(100), b"\xff\xd8\xffjpeg"])
def test_live_still_checks_magic_and_size(monkeypatch, body):
    monkeypatch.setattr(printer_native, "MAX_SNAPSHOT_BYTES", 64)
    cls = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: cls(transport=transport, **kw))
    assert asyncio.run(printer_native._snapshot_bytes(19)) == (body if body.endswith(b"jpeg") else None)


def test_slow_capture_never_holds_text_or_sends_late(delivery, monkeypatch):
    release, done = threading.Event(), threading.Event()
    def capture(*args):
        try:
            release.wait(2)
            return b"\xff\xd8\xfflate"
        finally:
            done.set()
    monkeypatch.setattr(photos, "alert_jpeg", capture)
    monkeypatch.setattr(photos, "PHOTO_SECONDS", 0.1)
    sender = Mock()
    monkeypatch.setitem(photos.PROVIDER_SENDERS, "discord", sender)
    delivery.hook("discord")
    try:
        channels.send_webhook("print_failed", "Title", "Details", printer_id=19)
        assert len(delivery.posts) == 1 and not done.is_set()
    finally:
        release.set()
    assert done.wait(2)
    sender.assert_not_called()
    assert not audits(delivery.db)


@pytest.mark.parametrize("path", ["daemon", "staged"])
def test_detection_id_survives_both_immediate_dispatch_paths(delivery, monkeypatch, path):
    from core.base import AlertSeverity, AlertType
    from modules.notifications import alert_dispatch, alert_dispatcher
    delivery.hook("discord")
    delivery.db.execute(text("INSERT INTO vision_detections(id,printer_id,detection_type,confidence,status,frame_path) "
                             "VALUES(42,19,'spaghetti',1.0,'pending','19/detection.jpg')"))
    delivery.db.commit()
    sender = Mock(return_value=httpx.Response(200))
    monkeypatch.setitem(photos.PROVIDER_SENDERS, "discord", sender)
    args = (AlertType.SPAGHETTI_DETECTED, AlertSeverity.CRITICAL, "Title", "Details")
    kwargs = {"printer_id": 19, "metadata": {"detection_id": 42}}
    if path == "daemon":
        alert_dispatch.dispatch_alert(*args, **kwargs)
    else:
        alert_dispatcher.dispatch_alert(delivery.db, *args, **kwargs)
    delivery.capture.assert_called_once_with(19, "19/detection.jpg")
    assert sender.call_count == 1


def test_digest_test_button_legacy_dispatch_and_org_sender_use_text(delivery, wire_app, monkeypatch):
    from datetime import datetime, timezone
    from modules.notifications import alert_dispatcher
    from modules.notifications.routes import webhooks
    from modules.reporting import report_runner
    hook_id = delivery.hook("discord")
    sender = Mock()
    monkeypatch.setitem(photos.PROVIDER_SENDERS, "discord", sender)
    monkeypatch.setattr(webhooks, "safe_post", channels.safe_post)
    monkeypatch.setattr(webhooks, "resolve_and_check_webhook_url", lambda url: url)
    monkeypatch.setattr(webhooks, "threading", channels.threading)
    monkeypatch.setattr(alert_dispatcher, "safe_post", channels.safe_post)
    monkeypatch.setattr(alert_dispatcher, "threading", channels.threading)
    client, _ = wire_app
    assert client.post(f"/webhooks/{hook_id}/test").json()["success"]
    webhooks._dispatch_to_webhooks(delivery.db, "print_failed", "Title", "Details", "critical")
    alert_dispatcher._send_org_webhook("https://org.test", "discord", "print_failed", "Title", "Details", "critical")
    alert = {"alert_type": "print_failed", "printer_id": 19, "title": "Title", "severity": "critical"}
    assert report_runner._deliver_global_webhook_digests(delivery.db, [alert], datetime.now(timezone.utc))[id(alert)]
    assert len(delivery.posts) == 4 and all("files" not in request for _, request in delivery.posts)
    delivery.capture.assert_not_called()
    sender.assert_not_called()
    assert not audits(delivery.db)


def test_concurrent_workers_share_one_photo_and_audit(delivery, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    workers = []
    def worker(**kwargs):
        thread = threading.Thread(**kwargs)
        workers.append(thread)
        return thread
    monkeypatch.setattr(channels, "threading", SimpleNamespace(Thread=worker))
    def capture(*args):
        entered.set()
        if release.wait(2):
            return b"\xff\xd8\xffjpeg"
    delivery.capture.side_effect = capture
    ids = []
    sender = Mock(return_value=httpx.Response(200))
    for kind in ("discord", "ntfy", "pushover"):
        ids.append(delivery.hook(kind))
        monkeypatch.setitem(photos.PROVIDER_SENDERS, kind, sender)
    try:
        assert channels.send_webhook("print_failed", "Title", "Details", printer_id=19)
        assert entered.wait(1) and len(workers) == 3
    finally:
        release.set()
        for thread in workers:
            thread.join(5)
    assert not any(thread.is_alive() for thread in workers)
    delivery.capture.assert_called_once_with(19, None)
    assert sender.call_count == 3 and not delivery.posts
    assert audits(delivery.db) == [{"alert_type": "print_failed", "webhook_ids": ids}]


def test_refused_attachment_keeps_text_and_does_not_audit(delivery, monkeypatch):
    sender = Mock(return_value=httpx.Response(400))
    monkeypatch.setitem(photos.PROVIDER_SENDERS, "discord", sender)
    delivery.hook("discord")
    channels.send_webhook("print_failed", "Title", "Details", printer_id=19)
    assert sender.call_count == 1 and len(delivery.posts) == 1
    assert delivery.posts[0][1]["json"]["embeds"][0]["description"] == "Details"
    assert not audits(delivery.db)


def test_disabling_photos_during_capture_keeps_only_text(delivery, monkeypatch):
    from sqlalchemy.orm import Session
    engine = delivery.db.get_bind()
    def capture(*args):
        with Session(engine) as db:
            write_config_text(db, photos.SETTING, "false")
            db.commit()
        return b"\xff\xd8\xffjpeg"
    delivery.capture.side_effect = capture
    delivery.hook("telegram")
    sender = Mock()
    monkeypatch.setitem(photos.PROVIDER_SENDERS, "telegram", sender)
    channels.send_webhook("print_failed", "Title", "Details", printer_id=19)
    delivery.capture.assert_called_once()
    sender.assert_not_called()
    assert len(delivery.posts) == 1 and not audits(delivery.db)
