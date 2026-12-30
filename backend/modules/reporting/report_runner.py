"""
Report Runner Daemon

Polls report_schedules for due reports and generates + emails them.
Also sends quiet hours digest when the quiet period ends.
"""

if __name__ == "__main__":
    from core.log_redaction import install_log_redaction
    install_log_redaction()
    from core.supervised_log import setup_logging
    setup_logging()

import os
import time
import json
from html import escape
from modules.reporting.recipient_policy import normalize_recipients
from modules.reporting.chargeback_sql import ARCHIVE_GRAMS_BY_JOB_SQL
import logging
from threading import Thread
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker
from core.database_config import create_database_engine
from core.db_compat import sql

log = logging.getLogger("odin.report_runner")

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:////data/odin.db")
POLL_INTERVAL = 60  # seconds
DISK_CHECK_INTERVAL = 300
GUARDIAN_WATCH_DELAY_SECONDS = 300
_STARTED_AT = time.monotonic()

engine = create_database_engine(
    DATABASE_URL,
    role=os.getenv("ODIN_DB_ROLE", "reports"),
    password_file=os.getenv("DATABASE_PASSWORD_FILE"),
)
SessionLocal = sessionmaker(bind=engine)


# =============================================================================
# SMTP helpers (same pattern as alert_dispatcher)
# =============================================================================

def get_smtp_config(session):
    """Read SMTP config from system_config."""
    row = session.execute(text(
        "SELECT value FROM system_config WHERE key = 'smtp_config'"
    )).fetchone()
    if not row:
        return None
    try:
        config = json.loads(row[0]) if isinstance(row[0], str) else row[0]
    except (json.JSONDecodeError, TypeError):
        return None
    if not config.get("enabled") or not config.get("host"):
        return None
    return config


def send_report_email(smtp_config, recipient, subject, html_body):
    """Send an HTML email to a single recipient."""
    try:
        recipient = normalize_recipients([recipient])[0]
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = smtp_config.get("from_address", "odin@localhost")
        msg["To"] = recipient
        msg.attach(MIMEText(html_body, "html"))

        from core.mail_transport import open_mail
        with open_mail(smtp_config, timeout=None) as server:
            refused = server.send_message(msg, to_addrs=[recipient])
            if refused:
                return False
        return True
    except Exception as e:
        log.error("Report email delivery failed (%s)", type(e).__name__)
        return False


# =============================================================================
# Report generation functions
# =============================================================================

from modules.reporting.report_generators import (
    _wrap_report_html, generate_fleet_utilization, generate_job_summary,
    generate_filament_consumption, generate_failure_analysis, generate_chargeback_summary,
)

# Report types derived from the Pro "analytics" entitlement (same data as
# /api/analytics and /api/reports/chargebacks). job_summary and
# filament_consumption mirror the free CSV exports and stay free.
ANALYTICS_REPORT_TYPES = frozenset({"fleet_utilization", "failure_analysis", "chargeback_summary"})


def email_is_licensed() -> bool:
    """Report and digest emails are Pro (email_notifications), like alert email."""
    from license_manager import get_license
    return get_license().has_feature("email_notifications")


def report_type_is_licensed(report_type) -> bool:
    if report_type == 'program_report':
        from license_manager import get_license
        return get_license().has_feature('program_reports') and get_license().has_feature('education_workflows')
    if report_type not in ANALYTICS_REPORT_TYPES:
        return True
    from license_manager import get_license
    return get_license().has_feature("analytics")


def generate_program_report_email(session, filters):
    from modules.organizations.services import generate_program_report_email as generate
    return generate(session, filters)


GENERATORS = {
    "program_report": generate_program_report_email,
    "fleet_utilization": generate_fleet_utilization,
    "job_summary": generate_job_summary,
    "filament_consumption": generate_filament_consumption,
    "failure_analysis": generate_failure_analysis,
    "chargeback_summary": generate_chargeback_summary,
}


# =============================================================================
# Scheduled report processing
# =============================================================================

def process_due_reports(session):
    """Find and execute all due report schedules."""
    from modules.organizations.services import deactivate_program_schedules
    deactivate_program_schedules(session)
    session.commit()
    now = datetime.now(timezone.utc)
    rows = session.execute(text("""
        SELECT id, name, report_type, frequency, recipients, filters, next_run_at
        FROM report_schedules
        WHERE is_active IS TRUE AND next_run_at <= :now
    """), {"now": now.isoformat()}).mappings().all()

    if not rows:
        return

    smtp_config = get_smtp_config(session)
    if not smtp_config:
        log.warning("Reports due but SMTP not configured, skipping")
        return
    if not email_is_licensed():
        log.warning("Reports due but the license has no email notifications (Pro), skipping")
        return

    for row in rows:
        sched_id = row["id"]
        name = row["name"]
        report_type = row["report_type"]
        frequency = row["frequency"]

        generator = GENERATORS.get(report_type)
        if not generator:
            log.warning(f"Unknown report type '{report_type}' for schedule {sched_id}")
            continue

        licensed = report_type_is_licensed(report_type)
        if frequency == "daily":
            next_run = now + timedelta(days=1)
        elif frequency == "weekly":
            next_run = now + timedelta(weeks=1)
        else:
            next_run = now + timedelta(days=30)
        next_run = next_run.replace(hour=8, minute=0, second=0, microsecond=0)

        # Claim before generating. A crash after commit can lose this run, but
        # cannot repeat it. Edits can change delivery details without moving the due time.
        try:
            claimed = session.execute(text("""
                UPDATE report_schedules
                SET last_run_at = :now, next_run_at = :next
                WHERE id = :id AND is_active IS TRUE AND next_run_at = :next_run_at
                  AND name = :name AND report_type = :report_type AND frequency = :frequency
                  AND recipients = :recipients AND filters IS NOT DISTINCT FROM :filters
            """), {**row, "now": now.isoformat(), "next": next_run.isoformat()})
            session.commit()
        except Exception as e:
            session.rollback()
            log.error("Could not claim report schedule %s (%s)", sched_id, type(e).__name__)
            continue
        if claimed.rowcount != 1:
            continue

        if not licensed:
            # The claim advances the schedule so the skip is logged once per period.
            log.warning("Report '%s' (schedule %s, type=%s) skipped: report type entitlement is unavailable",
                        name, sched_id, report_type)
            continue

        try:
            recipients = json.loads(row["recipients"]) if row["recipients"] else []
        except (json.JSONDecodeError, TypeError):
            recipients = []
        try:
            filters = json.loads(row["filters"]) if row["filters"] else {}
        except (json.JSONDecodeError, TypeError):
            filters = {}

        try:
            if report_type == 'program_report':
                from modules.organizations.services import validate_program_recipients
                validate_program_recipients(session, filters, recipients)
            html = generator(session, filters)
            from core.branding_name import email_brand_name
            subject = f"{email_brand_name(session)} Report: {name}"
            sent = 0
            for recip in recipients:
                if report_type == 'program_report':
                    validate_program_recipients(session, filters, [recip])
                if send_report_email(smtp_config, recip.strip(), subject, html):
                    sent += 1
            if sent != len(recipients):
                log.error("Report delivery failed for schedule %s (%s/%s sent)", sched_id, sent, len(recipients))
            else:
                log.info(f"Report '{name}' (type={report_type}) sent to {sent}/{len(recipients)} recipients")
        except Exception as e:
            session.rollback()
            log.error("Report generation or delivery failed for schedule %s (%s)", sched_id, type(e).__name__)


# =============================================================================
# Quiet hours digest
# =============================================================================

from modules.reporting.report_digest import (
    _update_digest_status,
    _update_org_digest_status,
    _deliver_digest_email,
    _deliver_digest_push,
    _deliver_digest_webhook,
    _org_webhook_settings,
)

def _deliver_webhook_digests(session, org_id, org_name, config, entries):
    """Claim each per-alert webhook row once, then fan out to its selected destinations."""
    from modules.notifications.services import allows_webhook_scope, digest_queue
    by_owner = {}
    for row in entries:
        by_owner.setdefault(row["org_id"], []).append(row)
    for owner, rows in by_owner.items():
        claimed = digest_queue.claim(session, rows)
        if not claimed:
            continue
        eligible, private = [], []
        for row in claimed:
            if allows_webhook_scope(row["alert_type"], owner):
                eligible.append(row)
            else:
                private.append(row)
        digest_queue.fail_claimed(session, private, "webhook:private_event")
        if not eligible:
            continue
        # One held alert can go to several hooks. A paused row carries just the
        # destination keys and outcomes already attempted, never URLs.
        stopped = set()
        try:
            attempts = {r["id"]: json.loads(r.get("outcome_reason") or "{}") for r in eligible}
            for scope, destination, selected, options in _webhook_batches(session, owner, org_id, org_name, config, eligible):
                candidates = [r for r in selected if r["id"] not in stopped and scope not in attempts[r["id"]]]
                if not candidates:
                    continue
                payload = _external_digest_rows(session, candidates)
                sent_at, rows, skipped = digest_queue.delivery_window(session, candidates, attempts)
                stopped.update(skipped)
                if not rows:
                    continue
                payload = [alert for row, alert in zip(candidates, payload) if row["id"] not in skipped]
                window_end = max(r["window_ended_at"] for r in rows)
                _update_org_digest_status(session, owner, window_end, "pending", scope_key=scope, sent_at=sent_at)
                url, kind, name = destination
                try:
                    ok = _deliver_digest_webhook(url, kind, payload, name, window_end, sent_at=sent_at, **options) is True
                except Exception as exc:
                    session.rollback()
                    log.error("Webhook digest delivery failed (%s)", type(exc).__name__)
                    ok = False
                for row in rows:
                    attempts[row["id"]][scope] = ok
                _update_org_digest_status(session, owner, window_end, "sent" if ok else "failed:webhook",
                                          scope_key=scope, sent_at=sent_at)
        except Exception as exc:
            session.rollback()
            remaining = [r for r in eligible if r["id"] not in stopped]
            digest_queue.fail_claimed(session, remaining, f"webhook:{type(exc).__name__}")
            log.error("Webhook digest failed (%s)", type(exc).__name__)
            continue
        for row in eligible:
            if row["id"] in stopped:
                continue
            results = attempts[row["id"]]
            if not results or not all(results.values()):
                reason = "webhook:not_delivered" if results else "webhook:no_destination"
                digest_queue.fail_claimed(session, [row], reason)


def _webhook_batches(session, owner, org_id, org_name, config, alerts):
    from modules.notifications.services import allow_private_alert_channel, selects_event
    from core.license_manager import get_license
    import core.crypto as crypto
    if owner is None and get_license().has_feature("webhooks"):
        hooks = session.execute(text(
            "SELECT id, url, webhook_type, alert_types FROM webhooks WHERE is_enabled IS TRUE ORDER BY id"
        )).all()
        for hook_id, raw_url, kind, selection in hooks:
            selected = [a for a in alerts if selects_event(selection, a["alert_type"])]
            if selected:
                try:
                    url = crypto.decrypt(raw_url)
                except Exception:
                    url = raw_url
                yield f"webhook:{hook_id}", (url, kind, "system"), selected, {
                    "installation": True, "allow_hook_private": allow_private_alert_channel(session, kind)}
    if owner == org_id and config.get("webhook_url"):
        destination = (config["webhook_url"], config.get("webhook_type", "generic"), org_name)
    else:
        destination = _org_webhook_settings(session, owner) if owner is not None else None
    if destination:
        selected = alerts if owner is not None else [r for r in alerts if selects_event(None, r["alert_type"])]
        yield f"org:{owner}" if owner is not None else "system", destination, selected, {}


def _deliver_user_digest(session, org_id, user_id, rows, smtp):
    from core.recipient_policy import resolve_deferred_scope
    from modules.notifications.services import digest_queue
    claimed = digest_queue.claim(session, rows)
    if not claimed:
        return
    window_end = max(row["window_ended_at"] for row in claimed)
    channels, failures = {}, []
    for row in claimed:
        try:
            eligible, owner = resolve_deferred_scope(session, row)
            allowed = user_id in eligible and owner == row["org_id"]
        except ValueError:
            allowed = False
        if allowed:
            channels.setdefault(row["channel"], []).append(row)
        else:
            digest_queue.fail_claimed(session, [row], "recipient_not_authorized")
            if "recipient_not_authorized" not in failures:
                failures.append("recipient_not_authorized")

    last_attempt = None
    for channel in ("email", "push"):
        alerts = channels.get(channel)
        if not alerts:
            continue
        reason = None
        try:
            licensed = channel != "email" or email_is_licensed()
            sent_at, alerts, _ = digest_queue.delivery_window(session, alerts)
            if not alerts:
                continue
            last_attempt = sent_at
            if not licensed:
                reason = "email:unlicensed"
            elif channel == "email" and not smtp:
                reason = "email:unconfigured"
            else:
                _update_digest_status(session, user_id, window_end, "pending", org_id, sent_at=sent_at)
                if channel == "push":
                    ok = _deliver_digest_push(session, user_id, alerts, sent_at)
                else:
                    ok = _deliver_digest_email(session, smtp, user_id, alerts, sent_at)
                if ok is not True:
                    reason = f"{channel}:rejected"
        except Exception as exc:
            session.rollback()
            reason = f"{channel}:{type(exc).__name__}"
            log.error("Digest %s failed for user %s (%s)", channel, user_id, type(exc).__name__)
        if reason:
            digest_queue.fail_claimed(session, alerts, reason)
            failures.append(reason)
    if last_attempt is None and not failures:
        return
    status = "failed:" + ",".join(failures) if failures else "sent"
    _update_digest_status(session, user_id, window_end, status, org_id, sent_at=last_attempt)


def process_quiet_hours_digest(session):
    """Deliver pending recipient/channel rows on the first poll outside quiet hours."""
    from modules.notifications.services import digest_queue
    scopes = digest_queue.prepare(session)
    if not scopes:
        return
    smtp = get_smtp_config(session)
    for scope in scopes:
        rows = digest_queue.ready(session, scope, digest_queue.utc_now())
        org_id = None if scope == "system" else int(scope.removeprefix("org:"))
        by_user = {}
        for row in rows:
            by_user.setdefault(row["user_id"], []).append(row)
        for user_id, batch in by_user.items():
            if user_id is None:
                _deliver_webhook_digests(session, org_id, scope, {}, batch)
            else:
                _deliver_user_digest(session, org_id, user_id, batch, smtp)


# =============================================================================
# On-demand report execution (called by API)
# =============================================================================

class ReportDeliveryError(RuntimeError):
    """Safe delivery counts, without recipients or transport exception details."""
    def __init__(self,sent,total):
        super().__init__('Report delivery incomplete')
        self.sent=sent
        self.failed=total-sent


def run_report(schedule: dict) -> None:
    """Generate and send a single scheduled report immediately.

    Args:
        schedule: dict with keys name, report_type, recipients (JSON string),
                  filters (JSON string). Matches the report_schedules row shape.
    Raises:
        RuntimeError: if SMTP is not configured or report_type is unknown.
    """
    session = SessionLocal()
    try:
        smtp_config = get_smtp_config(session)
        if not smtp_config:
            raise RuntimeError("SMTP not configured")
        if not email_is_licensed():
            raise RuntimeError("Report emails need a license with email notifications (Pro)")

        report_type = schedule.get("report_type")
        generator = GENERATORS.get(report_type)
        if not generator:
            raise RuntimeError(f"Unknown report type '{report_type}'")

        try:
            recipients = json.loads(schedule["recipients"]) if schedule.get("recipients") else []
        except (json.JSONDecodeError, TypeError):
            recipients = []

        try:
            filters = json.loads(schedule["filters"]) if schedule.get("filters") else {}
        except (json.JSONDecodeError, TypeError):
            filters = {}

        try:
            recipients = normalize_recipients(recipients)
        except ValueError:
            raise RuntimeError("Report recipients are invalid") from None
        if not report_type_is_licensed(report_type):
            raise RuntimeError("Report type is not licensed")
        if report_type == 'program_report':
            from modules.organizations.services import deactivate_program_schedules, validate_program_recipients
            deactivate_program_schedules(session)
            session.commit()
            live = session.execute(text('SELECT is_active FROM report_schedules WHERE id=:i'),
                                   {'i': schedule.get('id')}).scalar()
            if not live:
                raise RuntimeError('Program report schedule is inactive')
            validate_program_recipients(session, filters, recipients)
        html = generator(session, filters)
        from core.branding_name import email_brand_name
        subject = f"{email_brand_name(session)} Report: {schedule.get('name', 'Report')}"
        sent = 0
        for recip in recipients:
            if report_type == 'program_report':
                validate_program_recipients(session, filters, [recip])
            if send_report_email(smtp_config, recip.strip(), subject, html):
                sent += 1
        log.info(f"Run-now report '{schedule.get('name')}' (type={report_type}) sent to {sent}/{len(recipients)} recipients")
        if sent != len(recipients):
            raise ReportDeliveryError(sent,len(recipients))
    finally:
        session.close()


# =============================================================================
# Main loop
# =============================================================================

def _check_database_guardian():
    """This loop is the watcher for the database guardian, which can't report its own death."""
    # After a long outage its last result looks old until its first check of this boot finishes.
    if time.monotonic() - _STARTED_AT < GUARDIAN_WATCH_DELAY_SECONDS:
        return
    try:
        from modules.system.db_guardian_status import alert_if_stopped
        alert_if_stopped(DATABASE_URL, session_factory=SessionLocal)
    except Exception as e:
        log.error(f"Database guardian check failed ({type(e).__name__})")


def _start_disk_check(session_factory):
    def run():
        try:
            from modules.system.services import check_disk_space
            check_disk_space(session_factory)
        except Exception as exc:
            log.error("Disk space alert check failed (%s)", type(exc).__name__)

    worker = Thread(target=run, name="disk-space-check", daemon=True)
    worker.start()
    return worker


def main_loop():
    """Main polling loop."""
    from modules.system.services import check_for_scheduled_update
    next_disk_check = 0
    disk_worker = None
    last_stall_warning = None
    started = datetime.now(timezone.utc)
    log.info("Report runner daemon started")

    while True:
        try:
            session = SessionLocal()
            try:
                process_due_reports(session)
                process_quiet_hours_digest(session)
            finally:
                session.close()
        except Exception as e:
            log.error(f"Main loop error: {e}")

        now = time.monotonic()
        if now >= next_disk_check:
            next_disk_check = now + DISK_CHECK_INTERVAL
            if disk_worker is not None and disk_worker.is_alive():
                if last_stall_warning is None or now - last_stall_warning >= 24 * 60 * 60:
                    log.warning("disk check has not returned")
                    last_stall_warning = now
            else:
                try:
                    disk_worker = _start_disk_check(SessionLocal)
                except RuntimeError as exc:
                    log.error("Could not start the disk space check (%s)", type(exc).__name__)
        _check_database_guardian()
        time.sleep(POLL_INTERVAL)
        # The first update poll is after the sleep, never at process startup.
        try:
            with SessionLocal() as session:
                check_for_scheduled_update(session, started)
        except Exception as exc:
            log.error("Scheduled update check failed (%s)", type(exc).__name__)




def _external_digest_rows(session, rows):
    from core.controlled_events import external_payload
    return [external_payload(session, row) for row in rows]

if __name__ == "__main__":
    from core.audit_writer import declare_background_process
    declare_background_process()
    from core.schema.bootstrap import configure_orm
    configure_orm()
    main_loop()
