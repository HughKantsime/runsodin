"""Stage immediate external sends and undo only the failed handoff's own claim."""
import hashlib
import json
import logging
from dataclasses import dataclass

from sqlalchemy import text

from core.db_compat import sql
from modules.notifications import alert_policy

log = logging.getLogger(__name__)
_CLAIM_WINDOWS = {'-5 minutes': '-5 minutes', '-24 hours': '-24 hours'}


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


def purge(db):
    return db.execute(text(
        f"DELETE FROM alert_send_claims WHERE claimed_at < {sql.now_offset('-24 hours')}")).rowcount
