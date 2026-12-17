"""Stage immediate external sends and undo only the failed handoff's own claim."""
import hashlib
import json
import logging
from dataclasses import dataclass
from functools import partial

from sqlalchemy import text

from core.db_compat import sql
from modules.notifications import alert_policy
from modules.notifications.deferred_deliveries import webhook_destinations

log = logging.getLogger(__name__)
_CLAIM_WINDOWS = {'-5 minutes': '-5 minutes', '-24 hours': '-24 hours'}
WEBHOOK_CLAIM_PREFIX = 'alert_webhook_claim:'


@dataclass(frozen=True)
class SendClaim:
    user_id: int
    channel: str
    alert_key: str
    claimed_at: object

    def release(self, engine):
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "DELETE FROM alert_send_claims WHERE user_id=:user_id AND channel=:channel "
                    "AND alert_key=:alert_key AND claimed_at=:claimed_at"), vars(self))
        except Exception:
            log.warning("Could not release failed %s alert claim for user %s", self.channel, self.user_id)


@dataclass(frozen=True)
class WebhookClaim:
    config_key: str
    claimed_at: object

    def release(self, engine):
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "DELETE FROM system_config WHERE key=:config_key AND updated_at=:claimed_at"), vars(self))
        except Exception:
            log.warning("Could not release failed webhook alert claim")


def claim_recipients(db, in_app_users, email_users, push_users, *,
                     alert_type, org_id, printer_id, job_id, spool_id, title, message, metadata=None):
    """Filter external-only recipients in the staging transaction, in a stable lock order."""
    identity, window = alert_policy.external_claim_spec(
        alert_type, org_id=org_id, printer_id=printer_id, job_id=job_id,
        spool_id=spool_id, title=title, message=message, metadata=metadata)
    offset = _CLAIM_WINDOWS[window]
    key = hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- only dialect clock expressions from an allowlisted window are interpolated; all alert data is bound.
    statement = text(f"""
        INSERT INTO alert_send_claims (user_id, channel, alert_key, claimed_at)
        VALUES (:uid, :channel, :key, {sql.now()})
        ON CONFLICT (user_id, channel, alert_key) DO UPDATE SET claimed_at = excluded.claimed_at
        WHERE alert_send_claims.claimed_at < {sql.now_offset(offset)}
        RETURNING claimed_at
    """)
    in_app = set(in_app_users)
    claims = {}
    for channel, users in (('email', email_users), ('push', push_users)):
        for uid in sorted(set(users) - in_app):
            stamp = db.execute(statement, {'uid': uid, 'channel': channel, 'key': key}).scalar_one_or_none()
            if stamp is not None:
                claims[uid, channel] = SendClaim(uid, channel, key, stamp)
        users[:] = [uid for uid in users if uid in in_app or (uid, channel) in claims]
    return claims


def claim_webhooks(db, *, alert_type, org_id, printer_id, job_id, spool_id, title, message, metadata=None,
                   digest=False):
    """Claim each immediate destination, or one shared digest entry for the alert."""
    identity, window = alert_policy.external_claim_spec(
        alert_type, org_id=org_id, printer_id=printer_id, job_id=job_id,
        spool_id=spool_id, title=title, message=message, metadata=metadata)
    offset = _CLAIM_WINDOWS[window]
    # alert_send_claims requires a users FK and accepts only email/push channels.
    # Shared webhooks use system_config so they need neither a synthetic user nor a migration.
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- only dialect clock expressions from an allowlisted window are interpolated; all alert data is bound.
    statement = text(f"""
        INSERT INTO system_config (key, value, updated_at)
        VALUES (:key, 'true', {sql.now()})
        ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        WHERE system_config.updated_at IS NULL OR system_config.updated_at < {sql.now_offset(offset)}
        RETURNING updated_at
    """)
    claims = {}
    destinations = webhook_destinations(db, org_id, alert_type)
    if digest and destinations:
        # The digest fans one deferred row out to all current destinations.
        destinations = ['digest-webhook']
    for destination in destinations:
        key = WEBHOOK_CLAIM_PREFIX + hashlib.sha256(
            json.dumps(['webhook', destination, *identity], separators=(',', ':')).encode()).hexdigest()
        stamp = db.execute(statement, {'key': key}).scalar_one_or_none()
        if stamp is not None:
            claims[destination] = WebhookClaim(key, stamp)
    return claims


def handoff_webhook(pending, destination, engine, start, *args):
    if pending is None:
        return start(*args) is not False
    claim = pending.get(destination)
    if claim is None:
        return False
    if start(*args, on_failure=partial(claim.release, engine)) is False:
        return False
    # The worker now owns failure cleanup. The dispatcher's finally releases
    # any destinations removed since staging or whose thread could not start.
    del pending[destination]
    return True


def release_unhanded(engine, claims, hooks, still_owed):
    """A persisted handoff owns its claim until that channel has had its turn."""
    for (uid, channel), claim in claims.items():
        if (channel, uid) not in still_owed:
            claim.release(engine)
    for dest, claim in (hooks or {}).items():
        if ("org_webhook", dest) not in still_owed and ("system_webhook", dest) not in still_owed:
            claim.release(engine)


def purge(db):
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- only a dialect clock expression from the literal '-24 hours' window is interpolated; no values
    removed = db.execute(text(
        f"DELETE FROM alert_send_claims WHERE claimed_at < {sql.now_offset('-24 hours')}")).rowcount
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- only dialect clock expressions from a fixed literal window are interpolated; prefix is bound.
    removed += db.execute(text(
        f"DELETE FROM system_config WHERE key LIKE :prefix "
        f"AND (updated_at IS NULL OR updated_at < {sql.now_offset('-24 hours')})"),
        {'prefix': WEBHOOK_CLAIM_PREFIX + '%'}).rowcount
    return removed
