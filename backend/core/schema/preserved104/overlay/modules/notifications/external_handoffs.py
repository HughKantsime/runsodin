"""Immediate external handoffs share the alert staging transaction and outbox sweep.

Delivery across a restart is at least once. A stop after a channel accepts a copy
and before its row is removed can deliver it twice. Each replay reserves one of
three attempts before calling the channel. Copies expire after 24 hours.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import partial
from hashlib import sha256
import logging
import os
import socket
import threading
from uuid import uuid4

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from core.alert_preferences import preferences_for
from core.base import AlertSeverity, AlertType
from core.controlled_events import external_copy
from core.db_compat import as_utc_datetime
from core.dispatch_connection import dispatch_transaction
from core.interfaces.terminal_delivery import mobile_alert_copies
from core.recipient_policy import outage_members, resolve_plan_scope
from modules.notifications.alert_policy import queued_message, unpack_message
from core.registry import registry
from modules.notifications.deferred_deliveries import org_webhook_key
from modules.notifications.event_selection import selects_event
from modules.notifications.send_claims import SendClaim, WebhookClaim

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
# Compose gives each container its own hostname and the entrypoint gives each
# start a fresh generation. Workers in that generation share a PID namespace.
_instance = sha256(socket.gethostname().encode()).hexdigest()[:16]
_generation = sha256(os.environ.get("ODIN_BOOT_ID", "").encode()).hexdigest()[:12]
BOOT_ID = f"{_instance}:{_generation}:{os.getpid()}:{uuid4().hex[:20]}"
# SMTP, APNs and webhook requests use 10s timeouts. Allow ten minutes for
# individual handoffs, plus 30s per copy for sequential staging fan-out.
# Leave at least 23 hours of the lifetime available for crash recovery.
HANDOFF_LEASE = timedelta(minutes=10)


def release_stopped_leases(conn, now):
    """Release leases only when this startup can establish that their owner stopped."""
    instance, generation, pid, _ = BOOT_ID.split(":")
    owners = conn.execute(text("SELECT DISTINCT boot_id FROM alert_external_handoffs "
                               "WHERE boot_id LIKE :instance AND boot_id<>:boot AND lease_until>:now"),
                          {"instance": instance + ":%", "boot": BOOT_ID, "now": now}).scalars().all()
    for owner in owners:
        parts = owner.split(":")
        if len(parts) != 4 or not parts[2].isascii() or not parts[2].isdigit():
            continue
        if parts[1] == generation and parts[2] != pid:
            try:
                os.kill(int(parts[2]), 0)  # Existence probe, no signal delivered.
            except ProcessLookupError:
                pass
            except (OSError, OverflowError):
                continue
            else:
                continue  # A live sibling may be inside its transport call.
        conn.execute(text("UPDATE alert_external_handoffs SET lease_until=:now "
                          "WHERE boot_id=:owner AND lease_until>:now"), {"owner": owner, "now": now})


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


# Replay increments attempts even when it runs in the same process as the live sender.
# A copy is its sender's own while nothing has taken it since the sender last wrote it.
# The live sender wrote attempts 0, a replay the attempt it reserved.
_OWN_ROWS = " WHERE id IN :ids AND boot_id=:boot AND attempts=:attempts AND lease_until=:lease"
# A lease that has passed is never renewed. The sender still finishes its own copy.
# nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- joins literals and the module constant _OWN_ROWS at import; every value is bound
_RENEW = text("UPDATE alert_external_handoffs SET lease_until=:until" + _OWN_ROWS
              + " AND lease_until>:now RETURNING id").bindparams(bindparam("ids", expanding=True))
# nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- joins literals and the module constant _OWN_ROWS at import; every value is bound
_FINISH = text("DELETE FROM alert_external_handoffs" + _OWN_ROWS + " RETURNING id").bindparams(
    bindparam("ids", expanding=True))


class _OwnedClaim:
    """A claim released only by the sender that still owns, or itself finished, its copy."""

    def __init__(self, pending, key, claim):
        self.pending, self.key, self.claim = pending, key, claim

    def release(self, engine):
        try:
            with self.pending.lock:
                # The finishing delete decides ownership. Nothing can take a deleted copy.
                self.pending.finish(engine, [self.key])
                owned = self.key not in self.pending.rows
        except Exception as exc:  # Like the claim's own release: a worker must not raise here.
            logger.warning("Could not settle failed %s alert handoff (%s)", self.key[0], type(exc).__name__)
            return
        if owned:
            self.claim.release(engine)


@dataclass
class Pending:
    # (channel, user id or opaque webhook destination) -> row id.
    rows: dict[tuple[str, int | str], str]
    boot_id: str
    lease_until: datetime | None = None
    # A missing row can have been erased, or taken by a replay. Keep its claim
    # out of release_unhanded even when this live sender can no longer finish it.
    lost: set[tuple[str, int | str]] = field(default_factory=set)
    attempts: int = 0
    # A failed transport worker finishes and releases from its own thread.
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)

    def _write_owned(self, engine, statement, ids, **params):
        changed = set()
        with dispatch_transaction(engine) as conn:
            # Large fan-outs can have more pending copies than one IN list permits.
            for start in range(0, len(ids), 500):
                changed.update(conn.execute(statement, {
                    "ids": ids[start:start + 500], "boot": self.boot_id,
                    "lease": self.lease_until, "attempts": self.attempts, **params,
                }).scalars())
        return changed

    def can_send(self, engine, channel, destination):
        """Extend outstanding copies together, before the current lease runs low."""
        if not self.rows:
            return True
        key = (channel, destination)
        # Read the clock under the lock: a wait for a failing worker must not renew a lease that passed meanwhile.
        with self.lock:
            now = datetime.now(timezone.utc)
            if now >= self.lease_until:
                return key not in self.rows
            if self.lease_until - now <= HANDOFF_LEASE / 2:
                until = now + HANDOFF_LEASE
                renewed = self._write_owned(engine, _RENEW, list(self.rows.values()), now=now, until=until)
                self.lease_until = until
                self.lost.update(k for k, rid in list(self.rows.items()) if rid not in renewed)
            return key not in self.lost

    def finish(self, engine, keys):
        with self.lock:
            ids = [self.rows[key] for key in keys if key in self.rows]
            if ids:
                finished = self._write_owned(engine, _FINISH, ids)
                for key in keys:
                    if self.rows.get(key) in finished:
                        del self.rows[key]

    def owned(self, claims, hooks=None):
        """The same claims, each released only while this sender owns or has finished its copy."""
        claims = {(uid, channel): _OwnedClaim(self, (channel, uid), claim)
                  for (uid, channel), claim in claims.items()}
        if hooks is not None:
            hooks = {dest: _OwnedClaim(self, ("org_webhook" if ("org_webhook", dest) in self.rows
                                              else "system_webhook", dest), claim)
                     for dest, claim in hooks.items()}
        return claims, hooks

    @contextmanager
    def webhook_options(self, engine):
        completed = []
        options = {}
        if self.channel_keys("system_webhook"):
            options["before_handoff"] = partial(self.can_send, engine, "system_webhook")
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
        return [key for key in list(self.rows) if key[0] == channel]

    def finish_channel(self, engine, channel):
        self.finish(engine, self.channel_keys(channel))


def stage(db, plan, source):
    """Record precisely the chosen recipients and destinations, before commit."""
    pending = Pending({}, BOOT_ID)
    if plan.suppress_external:
        return pending
    rows = []
    claims = {(c.channel, c.user_id): c for c in plan.claims}

    def add(channel, user=None, destination=None, stamp=None, claim=None, copy=None):
        rid = uuid4().hex
        pending.rows[channel, user if user is not None else destination] = rid
        title, message = copy or (plan.title, plan.message)
        claim_key = claim.config_key if isinstance(claim, WebhookClaim) else getattr(claim, "alert_key", None)
        rows.append(dict(id=rid, boot_id=pending.boot_id, user_id=user, org_id=plan.org_id, printer_id=plan.printer_id,
                         job_id=plan.job_id, spool_id=plan.spool_id, channel=channel, destination=destination,
                         fingerprint=stamp, alert_type=plan.alert_type.value, severity=plan.severity.value,
                         title=title, message=queued_message(message, plan.printer_ids), source=source,
                         detection_id=plan.detection_id,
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
        pending.lease_until = datetime.now(timezone.utc) + lease
        for row in rows:
            row["lease_until"] = pending.lease_until
        db.execute(text(
            "INSERT INTO alert_external_handoffs (id,user_id,org_id,printer_id,job_id,spool_id,channel,destination,"
            "fingerprint,alert_type,severity,title,message,source,detection_id,claim_key,claimed_at,lease_until,"
            "boot_id,admin_database_alert,operator_scoped) VALUES "
            "(:id,:user_id,:org_id,:printer_id,:job_id,:spool_id,:channel,:destination,:fingerprint,:alert_type,"
            ":severity,:title,:message,:source,:detection_id,:claim_key,:claimed_at,:lease_until,"
            ":boot_id,:admin_database_alert,:operator_scoped)"), rows)
    return pending


def _plan(db, row):
    from modules.notifications.alert_dispatcher import StagedAlert
    ids, message = unpack_message(row.alert_type, row.message)
    printer_id = row.printer_id
    if ids:
        ids = tuple(member.id for member in outage_members(db, ids))
        if not ids:
            return None
        printer_id = ids[0]
    return StagedAlert(0, False, AlertType(row.alert_type), AlertSeverity(row.severity), row.title, message,
                       printer_id, row.job_id, row.spool_id, row.org_id, False, (), (),
                       (row.user_id,) if row.channel == "native" else (), admin_database_alert=bool(row.admin_database_alert),
                       operator_scoped=bool(row.operator_scoped), detection_id=row.detection_id, printer_ids=ids)


def _current(db, row, plan, now):
    """True if eligible, False if withdrawn, None if all subscribed devices are quiet."""
    try:
        eligible, org_id = resolve_plan_scope(db, plan, now=now)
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
    scope = dict(printer_id=plan.printer_id, job_id=row.job_id)
    if row.channel == "native":
        with Session(engine) as db:
            alert_outbox.deliver_mobile(db, plan)
        return True
    if row.channel == "system_webhook":
        return channels.send_webhook(
            row.alert_type, row.title, plan.message, row.severity, **scope, detection_id=row.detection_id,
            printer_ids=plan.printer_ids,
            claim_engine=engine, destinations={row.destination: row.fingerprint},
            pending_claims={row.destination: claim} if claim else None)
    on_failure = {"on_failure": partial(claim.release, engine)} if claim else {}
    if row.channel == "org_webhook":
        with engine.connect() as conn:
            settings = _org_settings(conn, row.org_id)
            copy = external_copy(row.title, plan.message, **scope, db=conn)
        url = settings.get("webhook_url")
        if not url or org_webhook_key(url) != row.destination or fingerprint(url) != row.fingerprint:
            return False
        return alert_dispatcher._send_org_webhook(
            url, settings.get("webhook_type", "generic"), row.alert_type, *copy, row.severity, **on_failure,
            **({"printer_ids": plan.printer_ids} if plan.printer_ids else {})
        ) is not False
    if row.source == "daemon":
        args = (row.user_id, row.alert_type, row.title, plan.message)
        if row.channel == "push":
            return channels.send_push_notification(*args, **scope, immediate_claim=bool(claim))
        return channels.send_email(*args, **scope)
    with Session(engine) as db:
        args = (db, row.user_id, row.title, plan.message, row.severity)
        if row.channel == "email":
            return alert_dispatcher._deliver_email(*args, **on_failure) is not False
        return alert_dispatcher._deliver_browser_push(*args)


def _send(engine, row, plan, own):
    claim = None
    if row.claim_key and row.user_id is not None:
        claim = SendClaim(row.user_id, row.channel, row.claim_key, row.claimed_at)
    elif row.claim_key:
        claim = WebhookClaim(row.claim_key, row.claimed_at)
    if claim:
        claim = _OwnedClaim(own, next(iter(own.rows)), claim)
    try:
        accepted = _handoff(engine, row, plan, claim)
    except Exception as exc:
        logger.warning("Recovered %s alert handoff failed (%s)", row.channel, type(exc).__name__)
        accepted = False
    if claim and not accepted:
        claim.release(engine)


def replay(engine, rid, now):
    """Return True for a send, None for a device-only quiet window, otherwise False."""
    from modules.notifications import deferred_deliveries, quiet_hours

    remove = text("DELETE FROM alert_external_handoffs WHERE id=:id AND attempts=:attempts AND lease_until<=:now")
    with engine.begin() as conn:
        row = conn.execute(text("SELECT * FROM alert_external_handoffs WHERE id=:id AND lease_until<=:now"),
                           {"id": rid, "now": now}).first()
        if row is None:
            return False
        params = {"id": rid, "attempts": row.attempts, "now": now, "lease_until": now + HANDOFF_LEASE, "boot": BOOT_ID}
        if row.attempts >= MAX_ATTEMPTS:
            if conn.execute(remove, params).rowcount:
                logger.warning("External alert handoff %s exhausted %d replay attempts", rid, MAX_ATTEMPTS)
            return False
        plan = _plan(conn, row)
        fresh = as_utc_datetime(row.created_at) >= now - timedelta(days=1)
        current = fresh and plan is not None and _current(conn, row, plan, now)
        if current is False:
            conn.execute(remove, params)
            return False
        if (not row.admin_database_alert
                and quiet_hours.should_suppress_notification(org_id=row.org_id, db=conn, raise_on_error=True)
                and not quiet_hours.critical_bypasses_quiet_hours(row.severity, row.org_id, conn)):
            if row.channel in ("email", "push") and conn.execute(remove, params).rowcount:
                # Consume and enqueue in the same transaction, under the original claim.
                recorded = deferred_deliveries.record_suppressed(
                    conn, org_id=row.org_id, scope=quiet_hours.governing_scope(row.org_id, conn),
                    recipients={row.user_id: {row.channel}}, alert_type=row.alert_type, severity=row.severity,
                    title=row.title, message=row.message, printer_id=row.printer_id, job_id=row.job_id,
                    spool_id=row.spool_id, webhook=False)
                if recorded != 1:
                    raise RuntimeError("Could not defer external alert handoff")
            return False
        if current is None:
            return None
        if not conn.execute(text("UPDATE alert_external_handoffs SET attempts=attempts+1, lease_until=:lease_until, boot_id=:boot "
                                 "WHERE id=:id AND attempts=:attempts AND lease_until<=:now"), params).rowcount:
            return False
    own = Pending({(row.channel, row.user_id if row.user_id is not None else row.destination): rid},
                  params["boot"], params["lease_until"], attempts=row.attempts + 1)
    _send(engine, row, plan, own)
    own.finish(engine, list(own.rows))
    return True
