"""Immediate external handoffs share the alert staging transaction and outbox sweep.

Delivery across a restart is at least once. A stop after a channel accepts a copy
and before its row is removed can deliver it twice. Each replay reserves one of
three attempts before calling the channel. Copies expire after 24 hours.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
import logging
from uuid import uuid4

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from core.alert_preferences import preferences_for
from core.base import AlertSeverity, AlertType
from core.controlled_events import external_copy
from core.db_compat import as_utc_datetime
from core.dispatch_connection import dispatch_transaction
from core.interfaces.terminal_delivery import mobile_alert_copies
from core.recipient_policy import resolve_plan_scope
from core.registry import registry
from modules.notifications.deferred_deliveries import org_webhook_key
from modules.notifications.event_selection import selects_event
from modules.notifications.send_claims import SendClaim, WebhookClaim

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
# SMTP, APNs and webhook requests use 10s timeouts. Allow ten minutes for
# individual handoffs, plus 30s per copy for sequential staging fan-out.
# Leave at least 23 hours of the lifetime available for crash recovery.
HANDOFF_LEASE = timedelta(minutes=10)


def delete_for_owner(db, inspector, *, user_id=None, org_id=None):
    if inspector.has_table("alert_external_handoffs"):
        if user_id is not None:
            db.execute(text("DELETE FROM alert_external_handoffs WHERE user_id=:id"), {"id": user_id})
        else:
            db.execute(text("DELETE FROM alert_external_handoffs WHERE org_id=:id"), {"id": org_id})


def fingerprint(url):
    # Keyed, including for destinations whose address contains guessable credentials.
    return org_webhook_key(url).removeprefix("org:")[:32]


def _org_settings(db, org_id):
    provider = registry.get_provider("OrgSettingsProvider")
    try:
        return provider.get_org_settings(db, org_id) if provider else {}
    except (ValueError, TypeError, AttributeError):
        # Malformed stored settings have no usable destination.
        return {}


def _webhooks(db, plan, destination=None):
    from modules.notifications.channels import _decrypt_webhook_url
    kind = plan.alert_type.value
    if plan.org_id is not None:
        if selects_event(None, kind):
            url = _org_settings(db, plan.org_id).get("webhook_url")
            if isinstance(url, str) and url:
                yield "org_webhook", org_webhook_key(url), fingerprint(url)
        return
    for wid, url, selection in db.execute(text(
            "SELECT id,url,alert_types FROM webhooks WHERE is_enabled IS TRUE")):
        key = f"webhook:{wid}"
        if (destination is None or key == destination) and url and selects_event(selection, kind):
            yield "system_webhook", key, fingerprint(_decrypt_webhook_url(url))


@dataclass
class Pending:
    # (channel, user id or opaque webhook destination) -> row id.
    rows: dict[tuple[str, int | str], str]

    def finish(self, engine, keys):
        ids = [self.rows[key] for key in keys if key in self.rows]
        if ids:
            with dispatch_transaction(engine) as conn:
                conn.execute(text("DELETE FROM alert_external_handoffs WHERE id IN :ids")
                             .bindparams(bindparam("ids", expanding=True)), {"ids": ids})
            for key in keys:
                self.rows.pop(key, None)

    @contextmanager
    def webhook_options(self, engine):
        completed = []
        options = {}
        if self.channel_keys("system_webhook"):
            options["on_handoff"] = lambda dest: completed.append(("system_webhook", dest))
        try:
            yield options
        except BaseException:
            # A partially traversed destination list still owes the remaining copies.
            self.finish(engine, completed)
            raise
        else:
            self.finish_channel(engine, "system_webhook")

    def channel_keys(self, channel):
        return [key for key in self.rows if key[0] == channel]

    def finish_channel(self, engine, channel):
        self.finish(engine, self.channel_keys(channel))


def stage(db, plan, source):
    """Record precisely the chosen recipients and destinations, before commit."""
    pending = Pending({})
    if plan.suppress_external:
        return pending
    rows = []
    claims = {(c.channel, c.user_id): c for c in plan.claims}

    def add(channel, user=None, destination=None, stamp=None, claim=None, copy=None):
        rid = uuid4().hex
        pending.rows[channel, user if user is not None else destination] = rid
        title, message = copy or (plan.title, plan.message)
        claim_key = claim.config_key if isinstance(claim, WebhookClaim) else getattr(claim, "alert_key", None)
        rows.append(dict(id=rid, user_id=user, org_id=plan.org_id, printer_id=plan.printer_id,
                         job_id=plan.job_id, spool_id=plan.spool_id, channel=channel, destination=destination,
                         fingerprint=stamp, alert_type=plan.alert_type.value, severity=plan.severity.value,
                         title=title, message=message, source=source, detection_id=plan.detection_id,
                         admin_database_alert=plan.admin_database_alert, operator_scoped=plan.operator_scoped,
                         claim_key=claim_key, claimed_at=claim.claimed_at if claim else None))

    for channel, users in (("email", plan.email_users), ("push", plan.push_users)):
        for uid in users:
            add(channel, uid, claim=claims.get((channel, uid)))
    for uid, ready, copy in mobile_alert_copies(db, plan):
        if ready:
            add("native", uid, copy=copy)
    if not plan.suppress_webhook:
        copy = None
        for channel, dest, stamp in _webhooks(db, plan):
            if plan.webhook_claims is not None and dest not in plan.webhook_claims:
                continue
            if copy is None:
                copy = external_copy(plan.title, plan.message, printer_id=plan.printer_id, job_id=plan.job_id, db=db)
            add(channel, destination=dest, stamp=stamp, claim=(plan.webhook_claims or {}).get(dest), copy=copy)
    if rows:
        lease = min(timedelta(hours=1), HANDOFF_LEASE + timedelta(seconds=30 * len(rows)))
        lease_until = datetime.now(timezone.utc) + lease
        for row in rows:
            row["lease_until"] = lease_until
        db.execute(text(
            "INSERT INTO alert_external_handoffs (id,user_id,org_id,printer_id,job_id,spool_id,channel,destination,"
            "fingerprint,alert_type,severity,title,message,source,detection_id,claim_key,claimed_at,lease_until,"
            "admin_database_alert,operator_scoped) VALUES "
            "(:id,:user_id,:org_id,:printer_id,:job_id,:spool_id,:channel,:destination,:fingerprint,:alert_type,"
            ":severity,:title,:message,:source,:detection_id,:claim_key,:claimed_at,:lease_until,"
            ":admin_database_alert,:operator_scoped)"), rows)
    return pending


def _plan(row):
    from modules.notifications.alert_dispatcher import StagedAlert
    return StagedAlert(0, False, AlertType(row.alert_type), AlertSeverity(row.severity), row.title, row.message,
                       row.printer_id, row.job_id, row.spool_id, row.org_id, False, (), (),
                       (row.user_id,) if row.channel == "native" else (), admin_database_alert=bool(row.admin_database_alert),
                       operator_scoped=bool(row.operator_scoped), detection_id=row.detection_id)


def _current(db, row, plan):
    """True if eligible, False if withdrawn, None if all subscribed devices are quiet."""
    try:
        eligible, org_id = resolve_plan_scope(db, plan)
    except ValueError:
        return False
    if org_id != row.org_id or (row.user_id is not None and row.user_id not in eligible):
        return False
    if row.channel == "native":
        for _, ready, _ in mobile_alert_copies(db, plan):
            return True if ready else None
        return False
    if row.user_id is not None:
        flag = {"push": "browser_push", "email": "email"}[row.channel]
        return any(p.user_id == row.user_id and getattr(p, flag) for p in preferences_for(db, row.alert_type))
    return (row.channel, row.destination, row.fingerprint) in _webhooks(db, plan, row.destination)


def _handoff(engine, row, plan, claim):
    from modules.notifications import alert_dispatcher, alert_outbox, channels
    scope = dict(printer_id=row.printer_id, job_id=row.job_id)
    if row.channel == "native":
        with Session(engine) as db:
            alert_outbox.deliver_mobile(db, plan)
        return True
    if row.channel == "system_webhook":
        return channels.send_webhook(
            row.alert_type, row.title, row.message, row.severity, **scope, detection_id=row.detection_id,
            claim_engine=engine, destinations={row.destination: row.fingerprint},
            pending_claims={row.destination: claim} if claim else None)
    on_failure = {"on_failure": partial(claim.release, engine)} if claim else {}
    if row.channel == "org_webhook":
        with engine.connect() as conn:
            settings = _org_settings(conn, row.org_id)
            copy = external_copy(row.title, row.message, **scope, db=conn)
        url = settings.get("webhook_url")
        if not url or org_webhook_key(url) != row.destination or fingerprint(url) != row.fingerprint:
            return False
        return alert_dispatcher._send_org_webhook(
            url, settings.get("webhook_type", "generic"), row.alert_type, *copy, row.severity, **on_failure
        ) is not False
    if row.source == "daemon":
        args = (row.user_id, row.alert_type, row.title, row.message)
        if row.channel == "push":
            return channels.send_push_notification(*args, **scope, immediate_claim=bool(claim))
        return channels.send_email(*args, **scope)
    with engine.begin() as connection, Session(bind=connection) as db:
        args = (db, row.user_id, row.title, row.message, row.severity)
        if row.channel == "email":
            return alert_dispatcher._deliver_email(*args, **on_failure) is not False
        delivered = alert_dispatcher._deliver_browser_push(*args)
        if db.deleted:
            db.commit()
        return delivered


def _send(engine, row, plan):
    claim = None
    if row.claim_key and row.user_id is not None:
        claim = SendClaim(row.user_id, row.channel, row.claim_key, row.claimed_at)
    elif row.claim_key:
        claim = WebhookClaim(row.claim_key, row.claimed_at)
    try:
        accepted = _handoff(engine, row, plan, claim)
    except Exception as exc:
        logger.warning("Recovered %s alert handoff failed (%s)", row.channel, type(exc).__name__)
        accepted = False
    if claim and not accepted:
        claim.release(engine)


def replay(engine, rid, now):
    """Return None for a quiet copy, False for discarded work, True for a handoff."""
    remove = text("DELETE FROM alert_external_handoffs WHERE id=:id AND attempts=:attempts AND lease_until<=:now")
    with engine.begin() as conn:
        row = conn.execute(text("SELECT * FROM alert_external_handoffs WHERE id=:id AND lease_until<=:now"),
                           {"id": rid, "now": now}).first()
        if row is None:
            return False
        params = {"id": rid, "attempts": row.attempts, "now": now, "lease_until": now + HANDOFF_LEASE}
        if row.attempts >= MAX_ATTEMPTS:
            if conn.execute(remove, params).rowcount:
                logger.warning("External alert handoff %s exhausted %d replay attempts", rid, MAX_ATTEMPTS)
            return False
        plan = _plan(row)
        fresh = as_utc_datetime(row.created_at) >= now - timedelta(days=1)
        current = fresh and _current(conn, row, plan)
        if current is False:
            conn.execute(remove, params)
            return False
        if current is None:
            return None
        if not conn.execute(text("UPDATE alert_external_handoffs SET attempts=attempts+1, lease_until=:lease_until "
                                 "WHERE id=:id AND attempts=:attempts AND lease_until<=:now"), params).rowcount:
            return False
    _send(engine, row, plan)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM alert_external_handoffs WHERE id=:id AND attempts=:attempts"),
                     {"id": rid, "attempts": row.attempts + 1})
    return True
