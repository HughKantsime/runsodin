"""Shared data retention cleanup for manual and scheduled runs."""
import json
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from modules.jobs.services import deleting_job_links, JobLinkConflict


RETENTION_DEFAULTS = {
    "completed_jobs_days": 0,
    "audit_logs_days": 365,
    "timelapses_days": 30,
    "alert_history_days": 90,
    "auto_cleanup": False,
}


def run_retention_cleanup(db: Session, *, datetime=datetime):
    try:
        row = db.execute(text("SELECT value FROM system_config WHERE key = 'data_retention'")).fetchone()
        config = {**RETENTION_DEFAULTS}
        if row:
            val = row[0] if isinstance(row[0], dict) else json.loads(row[0]) if row[0] else {}
            config.update(val)

        from core.audit_retention_policy import effective_retention
        config = effective_retention(config)
        deleted = {}
        now = datetime.now(timezone.utc)
        sqlite = db.get_bind().dialect.name == "sqlite"

        def expired(column):
            # SQLite stores timestamps as text with multiple valid UTC/offset
            # representations. Compare instants, not their lexical spelling.
            return f"julianday({column}) < julianday(:cutoff)" if sqlite else f"{column} < :cutoff"

        if config["completed_jobs_days"] > 0:
            cutoff = now - timedelta(days=config["completed_jobs_days"])
            if sqlite:
                # Own SQLite's writer transaction before enumerating candidates.
                if db.execute(text("UPDATE system_config SET value=value WHERE key='data_retention'")).rowcount != 1:
                    raise RuntimeError("Retention configuration unavailable")
            else:
                if db.connection().get_isolation_level() != "READ COMMITTED":
                    raise RuntimeError("Unsupported cleanup isolation")
                db.execute(text("SET LOCAL lock_timeout = '5s'"))
            upper = db.execute(text("SELECT MAX(id) FROM jobs")).scalar_one()
            last = 0
            count = 0
            while upper is not None and last < upper:
                candidates = list(db.execute(text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragment: expired() selects one of two literal dialect comparisons; values are bound
                    "SELECT id FROM jobs WHERE id>:last AND id<=:upper "
                    "AND status IN ('completed','failed','cancelled') AND order_item_id IS NULL "
                    "AND NOT EXISTS (SELECT 1 FROM production_acceptances a WHERE a.job_uid=jobs.economic_uid) "
                    "AND NOT EXISTS (SELECT 1 FROM order_production_jobs p WHERE p.job_id=jobs.id) "
                    "AND NOT EXISTS (SELECT 1 FROM education_submissions e WHERE e.job_id=jobs.id) AND " + expired("updated_at") +
                    " ORDER BY id LIMIT 256" + ("" if sqlite else " FOR UPDATE")
                ), {"last": last, "upper": upper, "cutoff": cutoff}).scalars())
                if not candidates:
                    break
                last = candidates[-1]
                # A separate statement observes authority committed while the
                # candidate lock waited. Never add unlocked/new candidates.
                predicate = ("""WHERE id IN :candidate_ids
                    AND status IN ('completed','failed','cancelled')
                    AND NOT EXISTS (SELECT 1 FROM controlled_jobs c WHERE c.job_id=jobs.id)
                    AND order_item_id IS NULL
                    AND NOT EXISTS (SELECT 1 FROM production_acceptances a WHERE a.job_uid=jobs.economic_uid)
                    AND NOT EXISTS (SELECT 1 FROM order_production_jobs p WHERE p.job_id=jobs.id)
                    AND NOT EXISTS (SELECT 1 FROM education_submissions e WHERE e.job_id=jobs.id)
                    AND """ + expired("updated_at"))
                # Recheck protected ancestry after lock waits before discarding
                # undelivered receipts, not just before deleting the job itself.
                eligible = text("SELECT id FROM jobs " + predicate).bindparams(bindparam("candidate_ids", expanding=True))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed predicate and dialect fragment, bound values
                candidates = list(db.execute(eligible, {"candidate_ids": candidates, "cutoff": cutoff}).scalars())
                from core.traceability_delivery import retention_candidates
                candidates = retention_candidates(db, candidates)
                if not candidates:
                    continue
                statement = text("DELETE FROM jobs " + predicate + " RETURNING id").bindparams(bindparam("candidate_ids", expanding=True))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed predicate and dialect fragment, bound values
                from core.controlled_deletion import controlled_job_ids, redact_job_history_ids
                restricted = controlled_job_ids(db, candidates)
                with deleting_job_links(db, candidates):
                    removed_ids = list(db.execute(statement, {"candidate_ids": candidates, "cutoff": cutoff}).scalars())
                if len(removed_ids) != len(candidates):
                    db.rollback()
                    return JSONResponse(status_code=409, content={
                        "code": "retention_jobs_changed", "message": "Jobs changed during cleanup. Run it again.",
                    })
                redact_job_history_ids(db, {jid: restricted[jid] for jid in removed_ids if jid in restricted})
                # Purged jobs leave no print-attempt markers behind (SQLite id reuse is safe).
                from core.print_attempts import clear_job_attempts, sqlalchemy_runner
                from core.quota import clear_print_consumption_markers
                for removed_id in removed_ids:
                    clear_job_attempts(sqlalchemy_runner(db), removed_id)
                    clear_print_consumption_markers(sqlalchemy_runner(db), removed_id)
                count += len(removed_ids)
            deleted["completed_jobs"] = count

        if config["audit_logs_days"] > 0:
            from core.audit_retention import retain
            from core.interfaces.rfid_identity import rfid_identity
            cutoff = now - timedelta(days=config["audit_logs_days"])
            rfid_identity().preserve_legacy_bindings(db)
            deleted["audit_logs"] = retain(db, expired("timestamp"), cutoff)

        if config["alert_history_days"] > 0:
            cutoff = now - timedelta(days=config["alert_history_days"])
            r = db.execute(text("DELETE FROM alerts WHERE " + expired("created_at")), {"cutoff": cutoff})  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragment: expired() selects one of two literal dialect comparisons; cutoff is bound
            deleted["alerts"] = r.rowcount

        refused = {}
        if config["timelapses_days"] > 0:
            refused["timelapses"] = {
                "status": "refused",
                "reason": "lifetime_retirement_pending",
            }

        db.execute(text("DELETE FROM token_blacklist WHERE expires_at < :now"), {"now": now})
        stale = now - timedelta(hours=48)
        db.execute(text("DELETE FROM active_sessions WHERE last_seen_at < :cutoff"), {"cutoff": stale})
        expired_oauth = db.execute(
            text("DELETE FROM classroom_oauth_states WHERE expires_at < :now"),
            {"now": now.isoformat()},
        )
        deleted["classroom_oauth_states"] = expired_oauth.rowcount

        db.commit()
        return {"status": "partial" if refused else "ok", "deleted": deleted, "refused": refused}
    except JobLinkConflict as exc:
        return exc.response(db, "retention")
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        raise HTTPException(status_code=503, detail="Retention cleanup could not be confirmed") from None
