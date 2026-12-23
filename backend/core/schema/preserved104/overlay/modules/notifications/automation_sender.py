"""Deliver stored bytes at least once. The payload id identifies repeat deliveries.

If a worker dies after posting, its lease can be retried up to the attempt limit.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import time
from time import monotonic
from datetime import datetime, timedelta, timezone

from httpx import TimeoutException
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

import license_manager
from core.audit import log_audit
from core.crypto import decrypt
from core.webhook_utils import safe_post
from modules.notifications.alert_outbox import SWEEP_INTERVAL_SECONDS
from modules.notifications.automation_hooks import private_enabled
from modules.notifications.models import deliveries, hooks

SEND_DEADLINE_SECONDS = 15
SWEEP_BUDGET_SECONDS = 60
RETRY_MINUTES = (1, 5, 30, 120)
MAX_ATTEMPTS = len(RETRY_MINUTES) + 1
DISABLED_REASON = "ODIN disabled this hook after 20 consecutive delivery failures."
DISABLED_DELIVERY_ERROR = "The hook was disabled."


def send_one(engine, delivery_id):
    if not license_manager.get_license().has_feature("webhooks"):
        return
    now = datetime.now(timezone.utc)
    with engine.begin() as db:
        # Commit the two-minute lease before HTTP on both databases.
        # The attempt number fences results from a worker that lost its lease.
        row = db.execute(update(deliveries).where(deliveries.c.id == delivery_id,
            deliveries.c.status == "pending", deliveries.c.next_attempt_at <= now, deliveries.c.attempts < MAX_ATTEMPTS,
            deliveries.c.hook_id.in_(select(hooks.c.id).where(hooks.c.is_enabled))
        ).values(attempts=deliveries.c.attempts + 1, next_attempt_at=now + timedelta(minutes=2))
            .returning(deliveries.c.hook_id, deliveries.c.attempts, deliveries.c.payload, deliveries.c.event)).first()
        if row is None:
            return
        if row.event == "printer_offline":
            from core.recipient_policy import outage_available
            payload = json.loads(row.payload)
            ids = payload.get("printer_ids")
            if ids and not outage_available(db, ids, payload["org_id"], now=now):
                db.execute(update(deliveries).where(deliveries.c.id == delivery_id).values(
                    status="failed", last_error="The printers are back online or their access changed."))
                return
        hook = db.execute(select(hooks.c.target_url, hooks.c.secret).where(hooks.c.id == row.hook_id)).one()
        allow_private = private_enabled(db)

    code = None
    error = "ODIN could not send to this address."
    try:
        url = decrypt(hook.target_url)
        secret = decrypt(hook.secret).encode()
        timestamp = str(int(time.time()))
        body = row.payload.encode()
        signature = hmac.new(secret, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
        response = safe_post(url, content=body, timeout=10, status_deadline=SEND_DEADLINE_SECONDS, follow_redirects=False,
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
    record_result(engine, delivery_id, row.hook_id, row.attempts, code, error)


def record_result(engine, delivery_id, hook_id, attempt, code, error, *, expired_at=None):
    finished = datetime.now(timezone.utc)
    success = code is not None and 200 <= code < 300
    status = "delivered" if success else "failed"
    values = dict(status=status, last_status_code=code, delivered_at=finished if success else None,
                  last_error=None if success else error)
    if not success and attempt < MAX_ATTEMPTS:
        values.update(status="pending", next_attempt_at=finished + timedelta(minutes=RETRY_MINUTES[attempt - 1]))
    with engine.begin() as db:
        # Acquire the hook's existing write lock before touching its deliveries.
        hook = db.execute(update(hooks).where(hooks.c.id == hook_id).values(last_delivery_at=finished)
                          .returning(hooks.c.disabled_reason)).first()
        if hook is None:
            return
        eligible = deliveries.c.status == "pending"
        if success and hook.disabled_reason == DISABLED_REASON:
            # A sibling failure may have retired this claim while its POST was in flight.
            eligible |= (deliveries.c.status == "failed") & (deliveries.c.last_error == DISABLED_DELIVERY_ERROR)
        result = update(deliveries).where(deliveries.c.id == delivery_id, deliveries.c.hook_id == hook_id,
                                          deliveries.c.attempts == attempt, eligible)
        if expired_at is not None:
            result = result.where(deliveries.c.next_attempt_at <= expired_at)
        if not db.execute(result.values(**values)).rowcount:
            db.rollback()  # A stale result must not change last_delivery_at either.
            return
        if code == 410:
            delete_hook(db, hook_id)
            audit_automatic_change(db, hook_id, "automation_hook.deleted", "The destination returned HTTP 410.")
            return
        failures = db.execute(update(hooks).where(hooks.c.id == hook_id).values(
            consecutive_failures=0 if success else hooks.c.consecutive_failures + 1
        ).returning(hooks.c.consecutive_failures)).scalar_one()
        if failures >= 20:
            disabled = db.execute(update(hooks).where(hooks.c.id == hook_id, hooks.c.is_enabled).values(
                is_enabled=False, disabled_reason=DISABLED_REASON, updated_at=finished))
            if disabled.rowcount:
                fail_pending(db, hook_id)
                audit_automatic_change(db, hook_id, "automation_hook.disabled", DISABLED_REASON)


def audit_automatic_change(connection, hook_id, action, reason):
    # Join the same transaction that records the delivery outcome.
    with Session(bind=connection) as db:
        log_audit(db, action, "automation_hook", hook_id, {"reason": reason})
        db.commit()


def fail_pending(db, hook_id):
    db.execute(update(deliveries).where(deliveries.c.hook_id == hook_id, deliveries.c.status == "pending")
               .values(status="failed", last_error=DISABLED_DELIVERY_ERROR))


def delete_hook(db, hook_id):
    # SQLite connections may have FK enforcement off. Remove history atomically on both engines.
    db.execute(delete(hooks).where(hooks.c.id == hook_id))
    db.execute(delete(deliveries).where(deliveries.c.hook_id == hook_id))


def sweep(engine, limit=20, *, stop_event=None):
    deadline = monotonic() + SWEEP_BUDGET_SECONDS
    now = datetime.now(timezone.utc)
    with engine.begin() as db:
        expired = deliveries.c.created_at < now - timedelta(days=7)
        if db.execute(select(deliveries.c.id).where(expired).limit(1)).first():
            db.execute(delete(deliveries).where(expired))
        due = db.execute(select(deliveries.c.id, deliveries.c.hook_id, deliveries.c.attempts).join(hooks).where(
            hooks.c.is_enabled, deliveries.c.status == "pending", deliveries.c.next_attempt_at <= now
        ).order_by(deliveries.c.next_attempt_at, deliveries.c.id).limit(limit)).all()
    for row in due:
        if (stop_event is not None and stop_event.is_set()) or monotonic() >= deadline:
            break
        if row.attempts >= MAX_ATTEMPTS:
            if not license_manager.get_license().has_feature("webhooks"):
                continue
            record_result(engine, row.id, row.hook_id, row.attempts, None,
                          "ODIN could not confirm the last attempt.", expired_at=now)
        else:
            send_one(engine, row.id)


async def run_sweeper(interval: float = SWEEP_INTERVAL_SECONDS, *, stop_event=None):
    from core.db import current_engine
    while True:
        try:
            await asyncio.to_thread(sweep, current_engine(), stop_event=stop_event)
        except Exception:
            logging.getLogger(__name__).warning("Automation hook sweep failed; it runs again at the next interval")
        await asyncio.sleep(interval)
