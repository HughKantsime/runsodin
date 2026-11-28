"""D73 product item 1: notification emails use the configured branding app name."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from core.branding_name import DEFAULT_APP_NAME, email_brand_name
from modules.notifications import alert_dispatcher, channels, quiet_hours
from modules.reporting import report_digest, report_generators


def _seed_sqlite_db(app_name):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE system_config (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)")
    conn.execute("CREATE TABLE branding (id INTEGER PRIMARY KEY, app_name TEXT)")
    conn.execute(
        "INSERT INTO system_config(key, value) VALUES('smtp_config', ?)",
        (json.dumps({"enabled": True, "host": "127.0.0.1", "port": 25, "use_tls": False, "from_address": "noreply@example.test"}),),
    )
    conn.execute("INSERT INTO users(id, email) VALUES(1, 'ops@example.test')")
    if app_name is not None:
        conn.execute("INSERT INTO branding(id, app_name) VALUES(1, ?)", (app_name,))
    conn.commit()
    return conn


def test_channels_send_email_with_and_without_branding(monkeypatch, tier_license):
    tier_license("pro")
    sent = []

    class FakeSMTP:
        def starttls(self):
            pass

        def login(self, u, p):
            pass

        def send_message(self, msg):
            sent.append(msg)

        def quit(self):
            pass

    monkeypatch.setattr("core.itar_connect.smtp_connection", lambda *a, **k: FakeSMTP())

    # Without branding row -> unchanged O.D.I.N. text.
    conn_default = _seed_sqlite_db(None)

    @contextmanager
    def db_default():
        yield conn_default

    monkeypatch.setattr(channels, "get_db", db_default)
    channels.send_email(1, "printer_error", "P1 needs attention", "Check filament")
    assert len(sent) == 1
    msg = sent.pop()
    assert msg["Subject"] == "🖨️ O.D.I.N.: P1 needs attention"
    parts = [p.get_payload(decode=True).decode() for p in msg.get_payload()]
    assert "--\nO.D.I.N." in parts[0]
    assert ">O.D.I.N.<" in parts[1]

    # With branding app_name configured -> uses custom app name (and HTML-escapes it).
    conn_branded = _seed_sqlite_db("Northwind & Co")

    @contextmanager
    def db_branded():
        yield conn_branded

    monkeypatch.setattr(channels, "get_db", db_branded)
    channels.send_email(1, "printer_error", "P1 needs attention", "Check filament")
    assert len(sent) == 1
    msg = sent.pop()
    assert msg["Subject"] == "🖨️ Northwind & Co: P1 needs attention"
    assert "O.D.I.N." not in msg["Subject"]
    parts = [p.get_payload(decode=True).decode() for p in msg.get_payload()]
    assert "--\nNorthwind & Co" in parts[0]
    assert "O.D.I.N." not in parts[0]
    assert ">Northwind &amp; Co<" in parts[1]
    assert "O.D.I.N." not in parts[1]


def test_alert_dispatcher_email_and_digest_and_report_branding(monkeypatch, tier_license):
    from core.schema.bootstrap import configure_orm
    configure_orm()
    tier_license("pro")
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE system_config (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)"))
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)"))
        conn.execute(text("CREATE TABLE branding (id INTEGER PRIMARY KEY, app_name TEXT)"))
        conn.execute(
            text("INSERT INTO system_config(key, value) VALUES('smtp_config', :v)"),
            {"v": json.dumps({"enabled": True, "host": "127.0.0.1", "port": 25, "use_tls": False, "from_address": "noreply@example.test"})},
        )
        conn.execute(text("INSERT INTO users(id, email) VALUES(1, 'ops@example.test')"))

    captured = []

    class FakeSMTP:
        def starttls(self):
            pass

        def login(self, u, p):
            pass

        def send_message(self, msg):
            captured.append(msg)

        def quit(self):
            pass

    class ImmediateThread:
        def __init__(self, target, daemon=True):
            self._target = target

        def start(self):
            self._target()

    monkeypatch.setattr("core.itar_connect.smtp_connection", lambda *a, **k: FakeSMTP())
    monkeypatch.setattr(alert_dispatcher.threading, "Thread", ImmediateThread)

    alerts = [{"severity": "warning", "title": "P1 paused", "created_at": "2026-11-28T00:00"}]
    window_end = datetime(2026, 11, 28, 7, 0, tzinfo=timezone.utc)
    digest_sent = []
    monkeypatch.setattr(report_digest, "send_report_email", lambda cfg, recip, subj, html: digest_sent.append((subj, html)) or True)

    with Session(engine) as db:
        # 1. No branding -> default O.D.I.N. wording unchanged.
        alert_dispatcher._deliver_email(db, 1, "P1 fault", "Details", "warning")
        assert captured[-1]["Subject"].startswith("[O.D.I.N.] ")
        report_digest._deliver_digest_email(db, {}, 1, alerts, window_end)
        subj_default, html_default = digest_sent[-1]
        assert subj_default.startswith("O.D.I.N. Quiet Hours Digest")
        assert "O.D.I.N. Quiet Hours Digest" in html_default
        assert "O.D.I.N. (Orchestrated Dispatch & Inventory Network)" in html_default
        assert "O.D.I.N. (Orchestrated Dispatch &amp; Inventory Network)" in report_generators._wrap_report_html("R", "<p>x</p>")

        # 2. Configured branding -> uses configured app_name.
        db.execute(text("INSERT INTO branding(id, app_name) VALUES(1, 'Acme Print Lab')"))
        db.commit()
        alert_dispatcher._deliver_email(db, 1, "P1 fault", "Details", "warning")
        assert captured[-1]["Subject"].startswith("[Acme Print Lab] ")
        assert "O.D.I.N." not in captured[-1]["Subject"]

        report_digest._deliver_digest_email(db, {}, 1, alerts, window_end)
        subj_branded, html_branded = digest_sent[-1]
        assert subj_branded.startswith("Acme Print Lab Quiet Hours Digest")
        assert "Acme Print Lab Quiet Hours Digest" in html_branded
        assert "— Acme Print Lab" in html_branded
        assert "O.D.I.N." not in subj_branded and "O.D.I.N." not in html_branded

        assert "Acme Print Lab" in quiet_hours.format_digest_text(alerts, app_name="Acme Print Lab")
        wrapped = report_generators._wrap_report_html("R", "<p>x</p>", app_name="Acme Print Lab")
        assert "— Acme Print Lab" in wrapped and "O.D.I.N." not in wrapped

        # 3. Unlicensed (Community) reverts to stock O.D.I.N. even if a branding row exists.
        tier_license(None)
        assert email_brand_name(db) == DEFAULT_APP_NAME
