"""Manual admission only. The normal capture sweep owns the next encode."""
from datetime import timezone

from fastapi import HTTPException
from sqlalchemy import DateTime, bindparam, select, text, update

from core.audit import log_audit
from core.timelapse_access import assert_timelapse_access
from core.timelapse_media_lock import acquire_work_guard
from .models import Timelapse
from .timelapse_edit import fence
from .timelapse_encode import TERMINAL_JOB_STATES

MAX_ABANDONED_ENCODINGS = 3

# Recovery persists 'interrupted' for a missing worker result, or
# 'phase_uncertain' if resume blocked it first. Neither alone identifies
# a worker failure. Exclude interruptions before launch and after output.
_RETRYABLE = text("""
    SELECT t.id, t.ownership_operation_id, MAX(p.abandoned_at) AS last_attempt,
           MAX(CASE WHEN p.phase='worker_admitted'
                     AND p.abandoned_reason IN ('interrupted','phase_uncertain')
                    THEN p.abandoned_at END) AS worker_failure
    FROM timelapses t
    JOIN jobs j ON j.id=t.print_job_id AND j.printer_id=t.printer_id
    JOIN timelapse_frame_bindings b ON b.lifetime_nonce=t.ownership_operation_id
    JOIN timelapse_frame_namespaces n ON n.namespace_id=b.namespace_id AND n.lifetime_nonce=b.lifetime_nonce
    JOIN timelapse_publications p ON p.source_nonce=t.ownership_operation_id AND p.kind='encode'
    WHERE t.id IN :ids AND t.status='failed' AND t.retirement_operation_id IS NULL
      AND j.status IN :terminal AND n.phase='bound'
    GROUP BY t.id, t.ownership_operation_id
    HAVING COUNT(*) < :cap AND COUNT(*) = COUNT(CASE WHEN p.state='abandoned' THEN 1 END)
""").bindparams(bindparam('ids', expanding=True), bindparam('terminal', expanding=True)).columns(
    last_attempt=DateTime(timezone=True), worker_failure=DateTime(timezone=True))


_TERMINAL_JOB = text('''
    EXISTS (SELECT 1 FROM jobs j
            WHERE j.id=timelapses.print_job_id AND j.printer_id=timelapses.printer_id
              AND j.status IN :terminal)
''').bindparams(bindparam('terminal', expanding=True))


def _utc(stamp):
    # SQLite drops the UTC offset on typed publication inserts.
    return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp


def retryable_videos(db, items):
    candidates = {t.id: t for t in items if t.status == 'failed' and t.retirement_operation_id is None
                  and isinstance(t.ownership_operation_id, str) and t.completed_at is not None}
    if not candidates:
        return set()
    rows = db.execute(_RETRYABLE, dict(ids=list(candidates), terminal=tuple(TERMINAL_JOB_STATES),
                                       cap=MAX_ABANDONED_ENCODINGS))
    # Recovery stamps both rows with the very same instant. A subsequent
    # frame mismatch or insufficient capture fails without a new publication.
    return {tid for tid, nonce, last, worker in rows
            if nonce == candidates[tid].ownership_operation_id and worker is not None
            and worker == last and _utc(last) == _utc(candidates[tid].completed_at)}


def _visible_recording(db, principal, statement):
    media = db.scalar(statement)
    if media is None:
        raise HTTPException(404, 'Timelapse not found')
    # A legacy row without an owner can be visible to an administrator,
    # but can never pass retry eligibility. Hide it from other callers.
    assert_timelapse_access(db, media, principal, mutation=media.ownership_operation_id is not None)
    return media


def retry_video(db, root, tid, evidence, public_fields):
    principal = fence(db, evidence)
    query = select(Timelapse).where(Timelapse.id == tid)
    # Do not disclose a hidden recording through a NOWAIT conflict.
    _visible_recording(db, principal, query)
    locked = query.with_for_update(nowait=True).execution_options(populate_existing=True)
    media = _visible_recording(db, principal, locked)
    with acquire_work_guard(root, tid) as work:
        if tid not in retryable_videos(db, [media]):
            raise HTTPException(409, 'not_retryable')
        changed = db.execute(update(Timelapse).where(
            Timelapse.id == tid, Timelapse.ownership_operation_id == media.ownership_operation_id,
            Timelapse.status == 'failed', Timelapse.retirement_operation_id.is_(None),
            _TERMINAL_JOB,
        ).values(status='capturing', completed_at=None), dict(terminal=tuple(TERMINAL_JOB_STATES)))
        if changed.rowcount != 1:
            raise HTTPException(409, 'not_retryable')
        log_audit(db, 'timelapse.video_retry', 'timelapse', tid)
        result = public_fields(db, media, principal)
        work.assert_owned()
        db.commit()
        return result
