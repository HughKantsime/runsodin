"""Deliver stored bytes outside the alert transaction. Driven by the alert outbox sweep."""
import hashlib
import hmac
import time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

from httpx import TimeoutException
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

import license_manager
from core.audit import log_audit
from core.crypto import get_fernet
from core.webhook_utils import safe_post
from modules.notifications.automation_hooks import private_enabled
from modules.notifications.models import deliveries, hooks

RETRY_MINUTES = (1, 5, 30, 120)
DISABLED_REASON = "ODIN disabled this hook after 20 consecutive delivery failures."


def send_one(engine, delivery_id):
    if not license_manager.get_license().has_feature("webhooks"):
        return
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            # One active sender per hook, including a slow response or a concurrent 410.
            # This advisory lock does not lock the parent row used by alert insertions.
            locked = conn.scalar(select(func.pg_try_advisory_xact_lock(47082, deliveries.c.hook_id))
                                 .where(deliveries.c.id == delivery_id))
            if locked:
                _attempt(lambda: nullcontext(conn), delivery_id)
    else:
        _attempt(engine.begin, delivery_id)


def _attempt(transaction, delivery_id):
    now = datetime.now(timezone.utc)
    with transaction() as db:
        # A short committed lease avoids holding SQLite's writer lock across HTTP.
        # The attempt number fences results from a worker that lost its lease.
        row = db.execute(update(deliveries).where(deliveries.c.id == delivery_id,
            deliveries.c.status == "pending", deliveries.c.next_attempt_at <= now,
            deliveries.c.hook_id.in_(select(hooks.c.id).where(hooks.c.is_enabled))
        ).values(attempts=deliveries.c.attempts + 1, next_attempt_at=now + timedelta(minutes=10))
            .returning(deliveries.c.hook_id, deliveries.c.attempts, deliveries.c.payload, deliveries.c.event)).first()
        if row is None:
            return
        hook = db.execute(select(hooks.c.target_url, hooks.c.secret).where(hooks.c.id == row.hook_id)).one()
        allow_private = private_enabled(db)

    code = None
    error = "ODIN could not send to this address."
    try:
        cipher = get_fernet()
        url = cipher.decrypt(hook.target_url.encode()).decode()
        secret = cipher.decrypt(hook.secret.encode())
        timestamp = str(int(time.time()))
        body = row.payload.encode()
        signature = hmac.new(secret, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
        response = safe_post(url, content=body, timeout=10, follow_redirects=False,
            allow_hook_private=allow_private, headers={"Content-Type": "application/json", "User-Agent": "ODIN-Hooks",
            "X-ODIN-Event": row.event, "X-ODIN-Delivery": str(delivery_id),
            "X-ODIN-Signature": f"t={timestamp},v1={signature}"})
        code = response.status_code
        error = f"The destination returned HTTP {code}."
    except TimeoutException:
        error = "The destination took too long to respond."
    except Exception:
        # Transport exceptions can contain a credential-bearing URL.
        pass
    finished = datetime.now(timezone.utc)
    success = code is not None and 200 <= code < 300
    status = "delivered" if success else "failed"
    values = dict(status=status, last_status_code=code, delivered_at=finished if success else None,
                  last_error=None if success else error)
    if not success and row.attempts <= len(RETRY_MINUTES):
        values.update(status="pending", next_attempt_at=finished + timedelta(minutes=RETRY_MINUTES[row.attempts - 1]))
    with transaction() as db:
        if not db.execute(update(deliveries).where(deliveries.c.id == delivery_id,
                deliveries.c.attempts == row.attempts, deliveries.c.status == "pending").values(**values)).rowcount:
            return
        if code == 410:
            delete_hook(db, row.hook_id)
            audit_automatic_change(db, row.hook_id, "automation_hook.deleted", "The destination returned HTTP 410.")
            return
        failures = db.execute(update(hooks).where(hooks.c.id == row.hook_id).values(
            last_delivery_at=finished, consecutive_failures=0 if success else hooks.c.consecutive_failures + 1
        ).returning(hooks.c.consecutive_failures)).scalar_one()
        if failures >= 20:
            disabled = db.execute(update(hooks).where(hooks.c.id == row.hook_id, hooks.c.is_enabled).values(
                is_enabled=False, disabled_reason=DISABLED_REASON, updated_at=finished))
            if disabled.rowcount:
                audit_automatic_change(db, row.hook_id, "automation_hook.disabled", DISABLED_REASON)


def audit_automatic_change(connection, hook_id, action, reason):
    # Join the same transaction that records the delivery outcome.
    with Session(bind=connection) as db:
        log_audit(db, action, "automation_hook", hook_id, {"reason": reason})
        db.commit()


def delete_hook(db, hook_id):
    # SQLite connections may have FK enforcement off. Remove history atomically on both engines.
    db.execute(delete(deliveries).where(deliveries.c.hook_id == hook_id))
    db.execute(delete(hooks).where(hooks.c.id == hook_id))


def sweep(engine, limit=20):
    now = datetime.now(timezone.utc)
    with engine.begin() as db:
        expired = deliveries.c.created_at < now - timedelta(days=7)
        if db.execute(select(deliveries.c.id).where(expired).limit(1)).first():
            db.execute(delete(deliveries).where(expired))
        due = db.execute(select(deliveries.c.id).join(hooks).where(hooks.c.is_enabled,
            deliveries.c.status == "pending", deliveries.c.next_attempt_at <= now
        ).order_by(deliveries.c.next_attempt_at, deliveries.c.id).limit(limit)).scalars().all()
    for delivery_id in due:
        send_one(engine, delivery_id)
