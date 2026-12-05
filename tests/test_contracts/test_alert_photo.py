"""External stills use only confirmed providers. No request leaves these tests."""
import asyncio
import io
import json
import threading
from email import policy
from email.parser import BytesParser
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


@pytest.fixture
def detection_print(delivery):
    db = delivery.db
    db.execute(text("INSERT INTO jobs(id,item_name,printer_id) VALUES(82,'Part',19)"))
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,started_at) "
                    "VALUES(74,19,82,CURRENT_TIMESTAMP)"))
    db.commit()
    return 74


def test_all_eight_providers_keep_text_requests_when_photos_are_off_or_ineligible(delivery, wire):
    for kind in ("discord", "telegram", "pushover", "ntfy", "slack", "gotify", "whatsapp", "generic"):
        delivery.hook(kind)
    def send(printer_id):
        channels.send_webhook("print_failed", "Title", "Details", printer_id=printer_id)
        assert len(wire.requests) == 8
        for request in wire.requests:
            assert request.method == "POST" and "multipart/" not in request.headers.get("Content-Type", "")
        result = [(r.method, r.url, r.headers, r.content) for r in wire.requests]
        wire.requests.clear()
        return result
    on = send(None)
    write_config_text(delivery.db, photos.SETTING, "false")
    delivery.db.commit()
    assert send(19) == on
    delivery.capture.assert_not_called()
    assert not audits(delivery.db)


@pytest.fixture
def wire(delivery, monkeypatch):
    """Encode the real provider requests in httpx, with no DNS or socket I/O."""
    from core import webhook_utils
    from modules.notifications import webhook_payloads
    client = httpx.Client
    async_client = httpx.AsyncClient
    requests = []
    statuses = []

    def receive(request):
        requests.append(request)
        status = statuses.pop(0) if statuses else 200
        if isinstance(status, Exception):
            raise status
        if status is None:
            raise httpx.ConnectError("offline")
        return httpx.Response(status)

    transport = httpx.MockTransport(receive)
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=transport, **kw))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: async_client(transport=transport, **kw))
    def post(url, **kw):
        with client(transport=transport) as session:
            return session.post(url, **kw)
    monkeypatch.setattr(httpx, "post", post)
    resolve = Mock(return_value=(["192.0.2.1", "192.0.2.2"], 443, "hook.test", "https"))
    monkeypatch.setattr(webhook_utils, "_resolve_and_pin", resolve)
    monkeypatch.setattr(channels, "safe_post", webhook_utils.safe_post)
    monkeypatch.setattr(webhook_payloads, "safe_post", webhook_utils.safe_post)
    monkeypatch.setattr(channels, "trusted_post", webhook_utils.trusted_post)
    return SimpleNamespace(requests=requests, statuses=statuses, resolve=resolve, async_client=async_client)


def multipart(request):
    content_type = request.headers["content-type"]
    assert content_type.startswith("multipart/form-data;")
    body = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\n\r\n".encode() + request.content)
    return {p.get_param("name", header="Content-Disposition"): p for p in body.iter_parts()}


@pytest.mark.parametrize("kind", ["discord", "telegram", "ntfy", "pushover"])
def test_photo_wire_shape(delivery, wire, kind, monkeypatch):
    hook = delivery.hook(kind)
    wire.statuses.append(204 if kind == "discord" else 200)
    monkeypatch.setattr(channels, "live_allow_private", lambda kind: kind == "ntfy")
    channels.send_webhook("print_failed", "Title", "Details", "critical", printer_id=19)
    req, = wire.requests
    jpg = delivery.capture.return_value
    if kind in ("ntfy", "discord"):
        assert req.url.host == "192.0.2.1" and req.url.path == "/0"
        assert req.headers["host"] == req.extensions["sni_hostname"] == "hook.test"
    if kind == "ntfy":
        assert req.method == "PUT"
        assert req.content == jpg
        assert {k: req.headers[k] for k in ("filename", "message", "title", "priority", "tags")} == {
            "filename": "alert.jpg", "message": "Details", "title": "Title", "priority": "urgent", "tags": "printer"}
        assert wire.resolve.call_args.kwargs["allow_hook_private"] is True
    else:
        assert req.method == "POST"
        parts = multipart(req)
        file = parts.pop({"discord": "files[0]", "telegram": "photo", "pushover": "attachment"}[kind])
        assert (file.get_filename(), file.get_content_type(), file.get_payload(decode=True)) == (
            "alert.jpg", "image/jpeg", jpg)
        fields = {name: part.get_payload(decode=True).decode() for name, part in parts.items()}
        if kind == "discord":
            assert set(fields) == {"payload_json"}
            assert json.loads(fields["payload_json"]) == {
                "embeds": [{"title": "🔴 Title", "description": "Details", "color": 0xef4444,
                            "footer": {"text": "O.D.I.N."}, "image": {"url": "attachment://alert.jpg"}}],
                "attachments": [{"id": 0, "filename": "alert.jpg"}]}
        elif kind == "telegram":
            assert str(req.url) == "https://api.telegram.org/botbot/sendPhoto"
            assert fields == {"chat_id": "123", "parse_mode": "Markdown", "caption": "🔴 *Title*\nDetails"}
        else:
            assert str(req.url) == "https://api.pushover.net/1/messages.json"
            assert fields == {"user": "user", "token": "app", "title": "Title", "message": "Details", "priority": "1"}
    assert audits(delivery.db) == [{"alert_type": "print_failed", "webhook_id": hook}]


@pytest.mark.parametrize("length", [1024, 1025])
def test_telegram_caption_boundary(delivery, wire, length):
    delivery.hook("telegram")
    prefix = "🔵 *Title*\n"
    message = "a" * (length - len(prefix))
    channels.send_webhook("print_failed", "Title", message, printer_id=19)
    caption = multipart(wire.requests[0])["caption"].get_payload(decode=True).decode()
    assert caption == (prefix + message if length == 1024 else "Title")
    assert len(wire.requests) == (1 if length == 1024 else 2)
    if length == 1025:
        full = wire.requests[1]
        assert full.method == "POST" and full.url.path.endswith("/sendMessage")
        assert json.loads(full.content) == {"chat_id": "123", "text": prefix + message, "parse_mode": "Markdown"}


def test_telegram_long_title_audits_accepted_photo_even_if_full_text_fails(delivery, wire):
    hook = delivery.hook("telegram")
    wire.statuses.extend([200, None])
    channels.send_webhook("print_failed", "T" * 1050, "Details", printer_id=19)
    photo, full = wire.requests
    assert multipart(photo)["caption"].get_payload(decode=True) == b"T" * 1024
    assert json.loads(full.content)["text"] == "🔵 *" + "T" * 1050 + "*\nDetails"
    assert audits(delivery.db) == [{"alert_type": "print_failed", "webhook_id": hook}]


def test_other_four_providers_do_not_capture_with_setting_on(delivery, wire):
    for kind in ("slack", "gotify", "whatsapp", "generic"):
        delivery.hook(kind)
    channels.send_webhook("print_failed", "Title", "Details", printer_id=19)
    assert len(wire.requests) == 4
    assert all(r.method == "POST" and r.headers["content-type"] == "application/json" for r in wire.requests)
    delivery.capture.assert_not_called()
    assert not audits(delivery.db)


@pytest.mark.parametrize("title,message", [("T", "café"), ("T", "a\nb"), ("T", "a\rb"), ("T", "a" * 2001),
                                          ("café", "msg"), ("T\n", "msg")])
def test_ntfy_unsafe_headers_keep_one_text_request(delivery, title, message):
    delivery.hook("ntfy")
    channels.send_webhook("print_failed", title, message, printer_id=19)
    assert delivery.posts == [("https://hook.test/0", {"content": message, "timeout": 10, "allow_hook_private": False,
                              "headers": {"Title": title, "Priority": "default", "Tags": "printer"}})]
    assert not audits(delivery.db)


@pytest.mark.parametrize("kind", ["discord", "telegram", "ntfy", "pushover"])
@pytest.mark.parametrize("status", [307, 400, 413, 503, None, httpx.ReadTimeout("slow")])
@pytest.mark.parametrize("text_result", [200, 503, None])
def test_photo_refusal_and_transport_failure(delivery, wire, kind, status, text_result):
    hook = delivery.hook(kind)
    # Record the ordinary text request, including the complete long Telegram message.
    message = "a" * 1100
    channels.send_webhook("print_failed", "Title", message)
    original, = wire.requests
    wire.requests.clear()
    wire.statuses.extend([status, text_result])
    claim = Mock()
    engine = delivery.db.get_bind()
    channels.send_webhook("print_failed", "Title", message, printer_id=19,
                          pending_claims={f"webhook:{hook}": claim}, claim_engine=engine)
    first, *rest = wire.requests
    assert first.content != original.content
    retry, = rest
    assert (retry.method, retry.url, retry.headers, retry.content) == (
        original.method, original.url, original.headers, original.content)
    if text_result == 200:
        claim.release.assert_not_called()
    else:
        claim.release.assert_called_once_with(engine)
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
    assert audits(delivery.db) == [{"alert_type": "print_failed", "webhook_id": wid}
                                   for wid in (ids if status == 200 else ids[1:])]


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
def test_detection_source(delivery, detection_print, monkeypatch, tmp_path, source):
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
    delivery.db.execute(text("INSERT INTO vision_detections(id, printer_id, print_job_id, detection_type, confidence, status, frame_path) "
                             "VALUES(4,:pid,:print,'spaghetti',1.0,:status,:path)"),
                        {"pid": 10 if source == "other_printer" else 19, "print": detection_print,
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
def test_detection_id_survives_both_immediate_dispatch_paths(delivery, detection_print, monkeypatch, path):
    from core.base import AlertSeverity, AlertType
    from modules.notifications import alert_dispatch, alert_dispatcher
    delivery.hook("discord")
    delivery.db.execute(text("INSERT INTO vision_detections(id,printer_id,print_job_id,detection_type,confidence,status,frame_path) "
                             "VALUES(42,19,:print,'spaghetti',1.0,'pending','19/detection.jpg')"), {"print": detection_print})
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


def test_concurrent_workers_share_one_photo_and_audit_each_acceptance(delivery, monkeypatch):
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
    assert sorted(audits(delivery.db), key=lambda row: row["webhook_id"]) == [
        {"alert_type": "print_failed", "webhook_id": wid} for wid in sorted(ids)]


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


@pytest.mark.parametrize("event", ["printer_error", "print_paused", "spaghetti_detected"])
@pytest.mark.parametrize("source", ["scheduler", "physical"])
@pytest.mark.parametrize("work", ["organization", "education", "controlled", "generic"])
def test_current_work_without_alert_job_id(delivery, wire, event, source, work):
    db = delivery.db
    delivery.hook("discord")
    # Keep another, eligible job on this printer to exercise multiple candidates.
    db.execute(text("INSERT INTO jobs(id,item_name,status,printer_id) VALUES(80,'Other','printing',19)"))
    jid = 13 if work == "education" else 81
    if work != "education":
        db.execute(text("INSERT INTO jobs(id,item_name,charged_to_org_id) VALUES(81,'Item',:org)"),
                   {"org": 2 if work == "organization" else None})
    if source == "scheduler":
        db.execute(text("UPDATE jobs SET printer_id=19,status='printing',actual_start=CURRENT_TIMESTAMP WHERE id=:id"), {"id": jid})
    else:
        db.execute(text("INSERT INTO print_jobs(printer_id,scheduled_job_id,status,started_at) "
                        "VALUES(19,:id,'running',CURRENT_TIMESTAMP)"), {"id": jid})
    if work == "controlled":
        db.execute(text("INSERT INTO controlled_audiences(id,name) VALUES(1,'Group')"))
        db.execute(text("INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
                        "VALUES(81,'CUI',1,'Group',7,'test',CURRENT_TIMESTAMP)"))
    db.execute(text("INSERT INTO vision_detections(id,printer_id,detection_type,confidence,status,frame_path) "
                    "VALUES(4,19,'spaghetti',1,'pending','19/frame.jpg')"))
    db.commit()
    channels.send_webhook(event, "Title", "Details", printer_id=19, detection_id=4)
    req, = wire.requests
    if work == "generic":
        assert multipart(req)["files[0]"].get_filename() == "alert.jpg"
        delivery.capture.assert_called_once_with(19, "19/frame.jpg" if event == "spaghetti_detected" else None)
    else:
        assert req.headers["content-type"] == "application/json"
        delivery.capture.assert_not_called()
        assert not audits(db)


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
@pytest.mark.parametrize("work", ["organization", "education", "controlled"])
def test_ended_private_work_and_newer_generic_start(delivery, wire, status, work):
    db = delivery.db
    delivery.hook("discord")
    jid = 13 if work == "education" else 81
    if work != "education":
        db.execute(text("INSERT INTO jobs(id,item_name,charged_to_org_id) VALUES(81,'Part',:org)"),
                   {"org": 2 if work == "organization" else None})
    if work == "controlled":
        db.execute(text("INSERT INTO controlled_audiences(id,name) VALUES(1,'Group')"))
        db.execute(text("INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
                        "VALUES(81,'CUI',1,'Group',7,'test',CURRENT_TIMESTAMP)"))
    db.execute(text("INSERT INTO jobs(id,item_name,printer_id) VALUES(82,'Next',19)"))
    # Exercise both orderings of the two histories, including a scheduler-only start.
    if status == "completed":
        db.execute(text("INSERT INTO print_jobs(printer_id,scheduled_job_id,started_at,status) "
                        "VALUES(19,:job,'2026-01-01 12:00:00',:status)"), {"job": jid, "status": status})
        newer = "UPDATE jobs SET actual_start='2026-01-01 13:00:00',status='printing' WHERE id=82"
    else:
        db.execute(text("UPDATE jobs SET printer_id=19,actual_start='2026-01-01 12:00:00',status=:status WHERE id=:job"),
                   {"job": jid, "status": status})
        newer = ("INSERT INTO print_jobs(printer_id,scheduled_job_id,started_at,status) "
                 "VALUES(19,82,'2026-01-01 13:00:00','running')")
    db.commit()
    channels.send_webhook("printer_error", "Title", "Details", printer_id=19)
    request, = wire.requests
    assert request.headers["content-type"] == "application/json"
    delivery.capture.assert_not_called()
    db.execute(text(newer))
    db.commit()
    channels.send_webhook("printer_error", "Title", "Details", printer_id=19)
    assert multipart(wire.requests[1])["files[0]"].get_filename() == "alert.jpg"
    delivery.capture.assert_called_once_with(19, None)


def test_only_a_later_print_start_supersedes_private_work(delivery):
    db = delivery.db
    db.execute(text("INSERT INTO jobs(id,item_name,printer_id,status) VALUES(82,'Next',19,'scheduled')"))
    db.execute(text("INSERT INTO print_jobs(printer_id,started_at,status) "
                    "VALUES(19,'2026-01-01T12:00:00Z','cancelled')"))
    db.execute(text("INSERT INTO printer_dispatch_claims(printer_id,job_id,physical_key,configuration_key,"
                    "payload_sha256,token,state,updated_at) VALUES(19,82,:key,:key,:key,:token,'preparing',"
                    "'2026-01-01 12:00:01')"), {"key": "a" * 64, "token": "b" * 32})
    assert not photos.allowed(db, 19, None)
    db.execute(text("UPDATE jobs SET status='printing' WHERE id=82"))
    db.execute(text("UPDATE printer_dispatch_claims SET state='accepted',updated_at='2026-01-01 12:00:00.000000' "
                    "WHERE printer_id=19"))
    assert not photos.allowed(db, 19, None)
    db.execute(text("UPDATE printer_dispatch_claims SET updated_at='2026-01-01 12:00:00.000001' WHERE printer_id=19"))
    assert photos.allowed(db, 19, None)


@pytest.mark.parametrize("link", [None, 999])
def test_latest_physical_print_needs_a_known_owner(delivery, wire, link):
    delivery.hook("discord")
    channels.send_webhook("printer_error", "Title", "Details", printer_id=19)
    assert multipart(wire.requests[0])["files[0]"].get_filename() == "alert.jpg"
    delivery.db.execute(text("INSERT INTO print_jobs(printer_id,scheduled_job_id,started_at,status) "
                             "VALUES(19,:job,CURRENT_TIMESTAMP,'completed')"), {"job": link})
    delivery.db.commit()
    channels.send_webhook("printer_error", "Title", "Details", printer_id=19)
    assert wire.requests[1].headers["content-type"] == "application/json"
    delivery.capture.assert_called_once()


@pytest.mark.parametrize("path", [None, "19/frame.jpg"])
@pytest.mark.parametrize("binding", ["private", "at_private", "between", "stale_scheduler", "missing", "at_generic"])
def test_detection_checks_its_own_print_after_printer_moves_on(delivery, wire, binding, path):
    db = delivery.db
    delivery.hook("discord")
    db.execute(text("INSERT INTO jobs(id,item_name,charged_to_org_id) VALUES(81,'Old',2),(82,'Next',NULL)"))
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,started_at,ended_at,status) VALUES "
                    "(74,19,81,'2026-01-01 10:00:00','2026-01-01 10:30:00','cancelled'),"
                    "(75,19,82,'2026-01-01 11:00:00',NULL,'running')"))
    if binding == "stale_scheduler":
        db.execute(text("INSERT INTO jobs(id,item_name,printer_id,status,actual_start) "
                        "VALUES(83,'Stale',19,'printing','2026-01-01 09:00:00')"))
    captured = {"between": "10:45", "stale_scheduler": "10:45", "at_generic": "11:15"}.get(binding, "10:15")
    db.execute(text("INSERT INTO vision_detections(id,printer_id,print_job_id,detection_type,confidence,status,created_at,frame_path) "
                    "VALUES(4,19,:print,'spaghetti',1,'pending',:stamp,:path)"),
               {"print": {"private": 74, "missing": 999}.get(binding), "stamp": f"2026-01-01 {captured}:00", "path": path})
    db.commit()
    channels.send_webhook("spaghetti_detected", "Title", "Details", printer_id=19, detection_id=4)
    request, = wire.requests
    if binding == "at_generic":
        assert multipart(request)["files[0]"].get_filename() == "alert.jpg"
        delivery.capture.assert_called_once_with(19, path)
    else:
        assert request.headers["content-type"] == "application/json"
        delivery.capture.assert_not_called()
        assert not audits(db)


@pytest.mark.parametrize("broken", [False, True])
def test_unresolved_physical_work_keeps_text(delivery, wire, broken):
    from sqlalchemy import event
    def fail_lookup(conn, cursor, statement, parameters, context, many):
        if "print_jobs" in statement and "scheduled_job_id" in statement:
            raise RuntimeError("lookup")
    bind = delivery.db.get_bind()
    delivery.hook("discord")
    if not broken:
        delivery.db.execute(text("INSERT INTO print_jobs(printer_id,status,started_at) "
                                 "VALUES(19,'running',CURRENT_TIMESTAMP)"))
        delivery.db.commit()
    if broken:
        event.listen(bind, "before_cursor_execute", fail_lookup)
    try:
        channels.send_webhook("printer_error", "Title", "Details", printer_id=19)
    finally:
        if broken:
            event.remove(bind, "before_cursor_execute", fail_lookup)
    req, = wire.requests
    assert req.headers["content-type"] == "application/json"
    delivery.capture.assert_not_called()


def test_audit_committed_before_next_delivery(delivery, monkeypatch):
    first = delivery.hook("discord")
    delivery.hook("telegram")
    observed = []
    def next_upload(*args):
        observed.extend(audits(delivery.db))
        return httpx.Response(503)
    monkeypatch.setitem(photos.PROVIDER_SENDERS, "telegram", next_upload)
    channels.send_webhook("print_failed", "Title", "Details", printer_id=19)
    assert observed == [{"alert_type": "print_failed", "webhook_id": first}]
    assert delivery.db.execute(text("SELECT entity_type,entity_id FROM audit_logs "
                                    "WHERE action='camera.sent_external'")).one() == ("printer", 19)


def test_audit_error_preserves_telegram_text_and_failure_cleanup(delivery, wire, monkeypatch):
    from core import audit
    hook = delivery.hook("telegram")
    monkeypatch.setattr(audit, "log_audit", Mock(side_effect=RuntimeError))
    wire.statuses.extend([200, 503])
    claim = Mock()
    bind = delivery.db.get_bind()
    channels.send_webhook("print_failed", "Title", "x" * 1100, printer_id=19,
                          pending_claims={f"webhook:{hook}": claim}, claim_engine=bind)
    assert [r.url.path.split("/")[-1] for r in wire.requests] == ["sendPhoto", "sendMessage"]
    audit.log_audit.assert_called_once()
    claim.release.assert_called_once_with(bind)


def test_repeated_acceptance_is_idempotent(delivery):
    share = photos.AlertPhoto(delivery.db.get_bind(), "printer_error", 19, None, None)
    share.record_acceptance(7)
    share.record_acceptance(7)
    assert audits(delivery.db) == [{"alert_type": "printer_error", "webhook_id": 7}]


def test_capture_start_failure_resolves_all_waiters(delivery, monkeypatch):
    share = photos.AlertPhoto(delivery.db.get_bind(), "printer_error", 19, None, None)
    attempts = Mock(side_effect=RuntimeError("thread"))
    monkeypatch.setattr(photos, "threading", SimpleNamespace(Thread=lambda **kw: SimpleNamespace(start=attempts)))
    assert share.image() is None and share.result.done()
    assert share.image() is None
    attempts.assert_called_once()
    delivery.capture.assert_not_called()


@pytest.mark.parametrize("kind", ["discord", "telegram", "ntfy", "pushover"])
def test_upload_total_deadline_cancels_before_text(delivery, wire, monkeypatch, kind):
    import anyio
    requested = []
    cancelled = []
    fail_after = anyio.fail_after
    def scaled_deadline(seconds):
        requested.append(seconds)
        return fail_after(0.05)
    monkeypatch.setattr(anyio, "fail_after", scaled_deadline)

    async def stalled(request):
        wire.requests.append(request)
        try:
            await anyio.sleep(1)
            return httpx.Response(200)
        finally:
            cancelled.append(True)
    # Both client paths are in-memory, including the unchanged text fallback.
    transport = httpx.MockTransport(stalled)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: wire.async_client(transport=transport, **kw))
    delivery.hook(kind)
    channels.send_webhook("printer_error", "Title", "Details", printer_id=19)
    assert requested == [10] and cancelled == [True]
    assert len(wire.requests) == 2 and wire.requests[-1].method == "POST"
    assert not audits(delivery.db)


def test_trusted_upload_deadline_does_not_wait_for_dns_thread(delivery, wire, monkeypatch):
    import anyio
    release = threading.Event()
    resolver_timed_out = threading.Event()
    def resolve():
        if not release.wait(1):
            resolver_timed_out.set()

    async def transport(request):
        # asyncio delegates hostname resolution to its default executor. The
        # OS resolver may keep running after the HTTP task has been cancelled.
        await asyncio.get_running_loop().run_in_executor(None, resolve)
        return httpx.Response(200)
    fail_after = anyio.fail_after
    monkeypatch.setattr(anyio, "fail_after", lambda seconds: fail_after(0.05))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: wire.async_client(transport=httpx.MockTransport(transport), **kw))
    delivery.hook("telegram")
    try:
        channels.send_webhook("printer_error", "Title", "Details", printer_id=19)
        req, = wire.requests
        assert req.url.path.endswith("/sendMessage") and not resolver_timed_out.is_set()
    finally:
        release.set()
