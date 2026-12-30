"""Reversible corrections of finished physical prints. No terminal event delivery.

The existing provenance store holds the original and corrected outcomes.
Recorded material, costs and inventory are never changed.
"""
import json
from datetime import datetime, timezone
from fastapi import HTTPException
from sqlalchemy import bindparam, column, select, table, text

from core.audit import log_audit
from core.controlled_parts import allowed
from core.interfaces.education_policy import generic_archive_audience_sql, is_education_reserved_filename
from core.order_production import prepare_job_write, reconcile_job_write
from core.print_attempts import attempt_seq, moment, sqlalchemy_runner
from modules.jobs.write_access import is_job_submitter
from core.rbac import check_org_access, check_org_write, require_org_write
from modules.jobs.education_guard import assert_generic_job_mutation_allowed
from modules.jobs.state_machine import transition_job

PREFIX = 'quota_attempt:print_failure:'
GOOD_PREFIX = 'print_outcome:'
CHANGE_PRINT_ANSWER = "Change this print's answer under How did the print come out?"
PRINT_REFUSALS = {
    'print_not_found': 'Print not found',
    'education_workflow': 'This print must be managed through its Education workflow.',
    'finish_print': 'Finish this print before correcting its filament.',
    'missing_archive': 'This print has no archive yet. Try again after its archive is recorded.',
    'archive_disagrees': 'The print and its archive disagree. Resolve their history before making a correction.',
    'print_confirmation': 'Resolve the open print confirmation on this printer first.',
    'printer_start': 'Resolve the pending print start on this printer first.',
    'job_start': 'Resolve the pending print start for this job first.',
    'finish_job': 'Finish or resolve the linked job before correcting this print.',
    'print_linkage': 'The print linkage changed. Reload before correcting this print.',
}
REASONS = {
    'no_filament': 'No filament fed / printed air',
    'filament_supply': 'Filament ran out or tangled',
    'first_layer': 'First layer did not stick',
    'came_loose': 'Print came loose or spaghetti',
    'under_extrusion': 'Nozzle clog or under-extrusion',
    'printer_fault': 'Printer fault or error code',
    'power_connection': 'Power or connection loss',
    'other': 'Other',
}
ARCHIVE_FIELDS = ('status',)
PRINT_FIELDS = ('status',)
JOB_FIELDS = ('status', 'queue_position', 'updated_at', 'fail_reason', 'fail_notes')


def fail(message):
    raise HTTPException(409, message)


def decoded(value):
    return json.loads(value) if isinstance(value, str) else value


def record(db, identifier):
    value = db.execute(text('SELECT value FROM system_config WHERE key=:key'),
                       {'key': PREFIX + str(identifier)}).scalar()
    saved = decoded(value) if value else None
    return saved if saved and _same_print(db, identifier, saved) else None


def _same_print(db, identifier, saved):
    row = db.execute(text('SELECT economic_birth_nonce,started_at,ended_at,printer_id,scheduled_job_id FROM print_jobs WHERE id=:id'), {'id': identifier}).mappings().first()
    return matches_print(row, saved)


def matches_print(row, saved):
    return bool(row and row['economic_birth_nonce'] == saved['birth']
                and row['printer_id'] == saved['printer_id']
                and str(row['started_at']) == saved['started_at'])


def _can_correct(db, user):
    if not user or user.get('role') not in ('operator', 'admin'):
        return False
    # Use the endpoint's permission checker, including the platform-admin
    # exception and scoped-token policy; do not duplicate the permission map.
    from core.rbac import require_action
    try:
        require_action('jobs.edit', scope='write:jobs')(None, user, db)
    except HTTPException:
        return False
    return True


# Both the read projection and the locked writer use the same attempt/order facts.
_OUTCOME_FIELDS = """
    p.*, j.status AS job_status, seq.value AS current_attempt, binding.value AS print_attempt,
    started.value AS reset_at, direct_order.status AS direct_status, production_order.status AS production_status,
    direct_order.id AS direct_parent, production_order.id AS production_parent,
    EXISTS (SELECT 1 FROM print_jobs newer WHERE newer.scheduled_job_id=p.scheduled_job_id AND newer.id>p.id) AS newer,
    c.value AS correction, g.value AS good
"""
_OUTCOME_JOINS = """
    LEFT JOIN jobs j ON j.id=p.scheduled_job_id
    LEFT JOIN order_items item ON item.id=j.order_item_id
    LEFT JOIN orders direct_order ON direct_order.id=item.order_id
    LEFT JOIN order_production_jobs link ON link.job_id=j.id
    LEFT JOIN order_production_items production ON production.order_item_id=link.order_item_id
    LEFT JOIN orders production_order ON production_order.id=production.order_id
    LEFT JOIN system_config seq ON seq.key='quota_attempt:seq:' || CAST(j.id AS TEXT)
    LEFT JOIN system_config binding ON binding.key='quota_attempt:print_seq:' || CAST(p.id AS TEXT)
    LEFT JOIN system_config started ON started.key='quota_attempt:started:' || CAST(j.id AS TEXT) || ':' || CAST(seq.value AS TEXT)
    LEFT JOIN system_config c ON c.key=:prefix || CAST(p.id AS TEXT)
    LEFT JOIN system_config g ON g.key=:good_prefix || CAST(p.id AS TEXT)
"""
_KEYS = {'prefix': PREFIX, 'good_prefix': GOOD_PREFIX}


def _matching(row, key):
    saved = decoded(row[key]) if row[key] else None
    return saved if saved and matches_print(row, saved) else None


def rejected_from_completed(correction):
    return bool(correction and correction.get('active') and correction['before']['print']['status'] == 'completed')


def jobs_with_completed_reject(db, job_ids):
    """Identify failed jobs whose latest print must use the print outcome route."""
    if not job_ids:
        return set()
    query = text("""
        SELECT p.scheduled_job_id, p.printer_id, p.economic_birth_nonce, p.started_at, c.value AS correction
        FROM (SELECT MAX(id) AS id FROM print_jobs WHERE scheduled_job_id IN :ids GROUP BY scheduled_job_id) latest
        JOIN print_jobs p ON p.id=latest.id
        JOIN system_config c ON c.key=:prefix || CAST(p.id AS TEXT)
    """).bindparams(bindparam('ids', expanding=True))
    rows = db.execute(query, {'ids': job_ids, 'prefix': PREFIX}).mappings()
    return {row['scheduled_job_id'] for row in rows if rejected_from_completed(_matching(row, 'correction'))}


def _answer(correction, good):
    if rejected_from_completed(correction):
        return dict(answer='reject', by=correction['by'], at=correction['at'])
    if good:
        return {key: good[key] for key in ('answer', 'by', 'at')}
    return None


def _cutoff(row, saved):
    """Return the refusal shown by writes and used to lock controls on reads."""
    for status in (row['direct_status'], row['production_status']):
        if status == 'shipped':
            return "This print's order has shipped."
        if status == 'cancelled':
            return "This print's order was cancelled."
    if row['scheduled_job_id'] is None:
        return None
    try:
        current = int(decoded(row['current_attempt']) or 0) if row['current_attempt'] else 0
        bound = decoded(row['print_attempt']) if row['print_attempt'] else {}
        reset = moment(decoded(row['reset_at'])) if row['reset_at'] else None
        if not isinstance(bound, dict):
            return 'The print attempt could not be verified.'
        seq = bound.get('seq') if bound.get('job_id') == row['scheduled_job_id'] else None
        if seq is None and saved.get('job_id') == row['scheduled_job_id']:
            seq = saved.get('job_attempt')
        if seq is None and current:
            # Legacy unbound print: only accept it in the current reset's time window.
            begun = moment(row['started_at'])
            if begun is None:
                return 'The print attempt could not be verified.'
            seq = current if reset and begun >= reset else 0
    except (ValueError, TypeError, OverflowError):
        return 'The print attempt could not be verified.'
    if row['newer'] or row['job_status'] in ('printing', 'paused'):
        return 'This job has been printed again. Answer the newer print instead.'
    if (seq or 0) != current or row['job_status'] in ('pending', 'scheduled'):
        return 'This job has been queued again. Answer the newer print when it finishes.'


def _history(db, ids, user):
    """Batched provenance and audience for history and printer cards."""
    if not ids:
        return {}
    from core.controlled_history import media_visibility
    from modules.archives.services import archive_visibility
    controlled, parameters = media_visibility(user, 'p.scheduled_job_id')
    audience, bindings = archive_visibility(user)
    education = generic_archive_audience_sql()
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- source-owned visibility predicates and constant joins; values are bound
    query = text(f"""SELECT {_OUTCOME_FIELDS}, r.id AS live_printer_id,
        COALESCE(r.org_id,p.deleted_printer_org_id) AS printer_org, j.id AS live_job_id, j.charged_to_org_id AS job_org, j.submitted_by,
        EXISTS (SELECT 1 FROM education_submissions es WHERE es.job_id=p.scheduled_job_id)
        OR EXISTS (SELECT 1 FROM print_archives a WHERE a.print_job_id=p.id AND NOT ({education})) AS education
        FROM print_jobs p LEFT JOIN printers r ON r.id=p.printer_id {_OUTCOME_JOINS}
        WHERE p.id IN :ids AND ({controlled}) AND NOT EXISTS
        (SELECT 1 FROM print_archives a WHERE a.print_job_id=p.id AND NOT COALESCE(({audience}), FALSE))"""
        ).bindparams(bindparam('ids', expanding=True))
    can_correct = _can_correct(db, user)
    result = {}
    for start in range(0, len(ids), 500):
        for row in db.execute(query, {**parameters, **bindings, **_KEYS, 'ids': ids[start:start + 500]}).mappings():
            if not check_org_access(user, row['printer_org']) or not check_org_access(user, row['job_org']):
                continue
            retired = row['live_printer_id'] is None
            if retired and row['printer_org'] is None and not row['deleted_printer_public']:
                if user.get('group_id') is not None or user.get('role') != 'admin':
                    continue
            allowed = bool(not retired and can_correct and (row['scheduled_job_id'] is None or check_org_write(
                user, row['job_org'], operate=is_job_submitter(user, row['submitted_by']))))
            correction = _matching(row, 'correction')
            good = _matching(row, 'good')
            visible = (bool(row['ended_at']) and (row['status'] == 'completed' or row['status'] == 'failed' and rejected_from_completed(correction))
                       and (row['scheduled_job_id'] is None or row['live_job_id'] is not None)
                       and not row['education'] and not any(is_education_reserved_filename(row[k]) for k in ('filename', 'job_name')))
            result[row['id']] = dict(
                failure_correction={k: correction[k] for k in ('reason','reason_label','note','by','at')}
                    if correction and correction.get('active') else None,
                failure_correction_allowed=allowed,
                outcome_answer=_answer(correction, good) if visible else None,
                outcome_answer_allowed=bool(visible and allowed and not _cutoff(row, good or correction or {})),
                visible=visible)
    return result


def annotate(db, rows, *, archive=False, user=None):
    id_key = 'print_job_id' if archive else 'id'
    history = _history(db, sorted({row.get(id_key) for row in rows} - {None}), user)
    result = []
    for row in rows:
        facts = history.get(row.get(id_key), {})
        result.append(dict(row, failure_correction=facts.get('failure_correction'),
                           failure_correction_allowed=facts.get('failure_correction_allowed', False),
                           outcome_answer=facts.get('outcome_answer'),
                           outcome_answer_allowed=facts.get('outcome_answer_allowed', False)))
    return result


def last_print_outcomes(db, printers, user):
    from core.printer_display_facts import may_read
    from core.printer_utils import is_printing_state
    ids = [p.id for p in printers if not is_printing_state(p.gcode_state)
           and str(p.gcode_state or '').upper() not in ('PAUSE', 'PAUSED')]
    if not ids or not may_read(user, 'jobs'):
        return {}
    from core.controlled_history import timestamp_seconds
    pg = db.get_bind().dialect.name == 'postgresql'
    # The next start can be an operator-started job without a physical history row.
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- timestamp expressions use fixed column names, printer ids are bound
    latest = dict(db.execute(text(f"""
        SELECT p.printer_id,p.id FROM print_jobs p JOIN (
            SELECT MAX(id) AS id FROM print_jobs WHERE printer_id IN :ids GROUP BY printer_id
        ) last_print ON last_print.id=p.id
        WHERE p.ended_at IS NOT NULL AND p.status IN ('completed','failed')
        AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.printer_id=p.printer_id AND
            (j.status IN ('printing','paused') OR {timestamp_seconds('j.actual_start', pg)} > {timestamp_seconds('p.ended_at', pg)}))
        """).bindparams(bindparam('ids', expanding=True)), {'ids': ids}).all())
    facts = _history(db, list(latest.values()), user)
    result = {}
    for pid, print_id in latest.items():
        entry = facts.get(print_id)
        if entry and entry['visible']:
            answer = entry['outcome_answer'] or dict(answer=None, by=None, at=None)
            correction = entry['failure_correction'] or {}
            result[pid] = dict(print_id=print_id, **answer, allowed=entry['outcome_answer_allowed'],
                               reason_label=correction.get('reason_label'))
    return result


def _load(db, identifier, user):
    from modules.archives.services import assert_archive_access

    row = db.execute(text('SELECT p.*,r.org_id AS printer_org FROM print_jobs p JOIN printers r ON r.id=p.printer_id WHERE p.id=:id'),
                     {'id': identifier}).mappings().first()
    if not row or not check_org_access(user, row['printer_org']) or not allowed(db, 'print_job', identifier, user):
        raise HTTPException(404, PRINT_REFUSALS['print_not_found'])
    job = None
    if row['scheduled_job_id'] is not None:
        job = db.execute(text('SELECT * FROM jobs WHERE id=:id'), {'id': row['scheduled_job_id']}).mappings().first()
        if job and not check_org_access(user, job['charged_to_org_id']):
            raise HTTPException(404, PRINT_REFUSALS['print_not_found'])
        if job:
            assert_generic_job_mutation_allowed(db, job['id'])
    if any(is_education_reserved_filename(row[k]) for k in ('filename', 'job_name')):
        fail(PRINT_REFUSALS['education_workflow'])
    archives = db.execute(text('SELECT * FROM print_archives WHERE print_job_id=:id ORDER BY id'), {'id': identifier}).mappings().all()
    for archive in archives:
        assert_archive_access(db, archive['id'], user)
    # Includes archived Education content whose original job was deleted.
    education = generic_archive_audience_sql()
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- the joined fragment is generic_archive_audience_sql(), fixed code text; the id is bound
    if db.execute(text('SELECT 1 FROM print_archives a WHERE a.print_job_id=:id AND NOT COALESCE((' + education + '), FALSE)'), {'id': identifier}).first():
        fail(PRINT_REFUSALS['education_workflow'])
    if job:
        require_org_write(user, job['charged_to_org_id'], 'job',
                          operate=is_job_submitter(user, job['submitted_by']))
    return row, job, archives


def _settled(db, row, job, archives, *, outcome=False, check_archives=True, filament=False):
    if filament and (not row['ended_at'] or row['status'] not in ('completed', 'cancelled', 'failed')):
        fail(PRINT_REFUSALS['finish_print'])
    if not row['ended_at'] or (not outcome and not filament and row['status'] not in ('cancelled', 'failed')):
        fail('Only a finished, cancelled print can be marked as failed.')
    if check_archives and not archives:
        fail(PRINT_REFUSALS['missing_archive'])
    if check_archives and any(a['status'] != row['status'] for a in archives):
        fail(PRINT_REFUSALS['archive_disagrees'])
    if not outcome:
        question = db.execute(text('SELECT value FROM system_config WHERE key=:key'),
                              {'key': 'restart_question:' + str(row['printer_id'])}).scalar()
        if question:
            question = decoded(question)
            if question.get('state') in ('pending', 'investigation'):
                fail(PRINT_REFUSALS['print_confirmation'])
        if db.execute(text("SELECT 1 FROM printer_dispatch_claims WHERE printer_id=:printer AND state IN ('preparing','adapter_entered','accepted','uncertain')"),
                      {'printer': row['printer_id']}).first():
            fail(PRINT_REFUSALS['printer_start'])
    if db.execute(text("SELECT 1 FROM dispatch_sender_registrations WHERE job_id=:job AND state<>'quiesced'"), {'job': row['scheduled_job_id']}).first():
        fail(PRINT_REFUSALS['job_start'])
    if job and job['status'] not in ('cancelled', 'failed', 'completed'):
        fail(PRINT_REFUSALS['finish_job'])


def _image(row, fields):
    return {key: row[key].isoformat(sep=' ') if isinstance(row[key], datetime) else row[key] for key in fields}


def _write_print(db, identifier, values):
    db.execute(text('UPDATE print_jobs SET status=:status WHERE id=:id'), dict(values, id=identifier))


def _write_archive(db, identifier, values, *, expected=None, print_id=None):
    statement = 'UPDATE print_archives SET status=:status WHERE id=:id'
    if expected is not None:
        statement += ' AND status=:expected AND print_job_id=:print_id'
    return db.execute(text(statement), dict(values, id=identifier, expected=expected, print_id=print_id)).rowcount


def locked_print(db, identifier, user):
    connection = db.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    row, _, _ = _load(db, identifier, user)
    # Follow the existing parent -> job -> physical print write order. These
    # locks serialize competing corrections without locking telemetry tables.
    jid = row['scheduled_job_id']
    parents = prepare_job_write(db, [jid]) if jid is not None else []
    # PostgreSQL takes row locks. SQLite already holds the writer reservation.
    from modules.jobs.models import Job
    prints = table('print_jobs', column('id'), column('scheduled_job_id'))
    if jid is not None:
        db.execute(select(Job.id).where(Job.id == jid).with_for_update()).first()
    linked_job = db.execute(select(prints.c.scheduled_job_id).where(prints.c.id == identifier)
                            .with_for_update()).scalar()
    if linked_job != row['scheduled_job_id']:
        fail(PRINT_REFUSALS['print_linkage'])
    row, job, archives = _load(db, identifier, user)
    return row, job, archives, parents


def change(db, identifier, user, body=None, *, outcome=False):
    """Caller commits/rolls back the correction, provenance and audit together."""
    if user.get('role') not in ('operator', 'admin'):
        raise HTTPException(403, 'Only operators and administrators can correct a print.')
    row, job, archives, parents = locked_print(db, identifier, user)
    saved = record(db, identifier)
    if outcome:
        return _change_answer(db, row, job, archives, saved, user, body, parents)
    if rejected_from_completed(saved):
        fail(CHANGE_PRINT_ANSWER)
    if body is None:
        return _undo(db, row, job, archives, saved, user)
    _settled(db, row, job, archives)
    if saved and saved.get('active'):
        fail('This print is already marked as failed. Use Back to cancelled before making another correction.')
    if row['status'] != 'cancelled':
        fail('Only a finished, cancelled print can be marked as failed.')
    _reject(db, row, job, archives, user, body)
    return {'id': identifier, 'status': 'failed'}


def _audit(db, action, identifier, details):
    log_audit(db, action, 'print_job', identifier, details)


def _reject(db, row, job, archives, user, body):
    identifier = row['id']
    before = {'print': _image(row, PRINT_FIELDS), 'archives': {str(a['id']): _image(a, ARCHIVE_FIELDS) for a in archives}, 'job': None}
    after = {'print': dict(before['print'], status='failed'), 'archives': {k: dict(v, status='failed') for k, v in before['archives'].items()}, 'job': None}
    # A historical attempt must never rewrite the outcome of a later retry.
    latest = db.execute(text('SELECT MAX(id) FROM print_jobs WHERE scheduled_job_id=:job'), {'job': row['scheduled_job_id']}).scalar()
    if job and latest == identifier and job['status'] == row['status']:
        before['job'] = _image(job, JOB_FIELDS)
        after['job'] = dict(before['job'], status='failed', updated_at=datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=' '), fail_reason=REASONS[body.reason], fail_notes=body.note or None)
        _write_job(db, job['id'], after['job'])
    _write_print(db, identifier, after['print'])
    for aid, values in after['archives'].items():
        _write_archive(db, int(aid), values)
    saved = dict(_provenance(db, row, job, user), active=True, reason=body.reason,
                 reason_label=REASONS[body.reason], note=body.note, before=before, after=after)
    _save(db, identifier, saved)
    _audit(db, 'print.marked_failed', identifier, saved)
    return saved


def _provenance(db, row, job, user):
    return dict(by=user.get('username') or 'Operator', user_id=user.get('id'), at=datetime.now(timezone.utc).isoformat(),
                job_id=row['scheduled_job_id'], job_attempt=attempt_seq(sqlalchemy_runner(db), job['id']) if job else None,
                printer_id=row['printer_id'], birth=row['economic_birth_nonce'],
                started_at=str(row['started_at']), ended_at=str(row['ended_at']))


def _write_job(db, identifier, values):
    if not transition_job(db, identifier, values['status'], 'outcome_correction',
                          extra_fields={key: values[key] for key in JOB_FIELDS if key != 'status'}):
        fail('The linked job changed. Reload before correcting this print.')


def _save(db, identifier, saved, prefix=PREFIX):
    db.execute(text('INSERT INTO system_config(key,value) VALUES(:key,:value) ON CONFLICT(key) DO UPDATE SET value=excluded.value'),
               {'key': prefix + str(identifier), 'value': json.dumps(saved, allow_nan=False)})


def _undo(db, row, job, archives, saved, user):
    if not saved or not saved.get('active'):
        fail('This print has no failure correction to undo.')
    warnings = []
    if saved['before']['job'] is not None:
        latest = db.execute(text('SELECT MAX(id) FROM print_jobs WHERE scheduled_job_id=:job'), {'job': saved['job_id']}).scalar()
        if (job and job['id'] == saved['job_id'] and latest == row['id']
                and job['status'] == 'failed'
                and attempt_seq(sqlalchemy_runner(db), job['id']) == saved['job_attempt']):
            values = _image(job, JOB_FIELDS)
            kept = [key for key in JOB_FIELDS if values[key] != saved['after']['job'][key]]
            for key in JOB_FIELDS:
                if key not in kept:
                    values[key] = saved['before']['job'][key]
            _write_job(db, job['id'], values)
            if kept:
                warnings.append(f"Job {job['id']} was restored to {values['status']}; later edits were kept: " + ', '.join(kept) + '.')
        else:
            warnings.append(f"Job {saved['job_id']} was deleted, requeued or changed to a later outcome; it was left unchanged.")
    status = row['status']
    if status == saved['after']['print']['status']:
        status = saved['before']['print']['status']
        _write_print(db, row['id'], {'status': status})
    else:
        warnings.append(f"Print {row['id']} has a later outcome ({status}); it was left unchanged.")
    seen = set()
    for archive in archives:
        aid = str(archive['id'])
        seen.add(aid)
        if aid not in saved['after']['archives']:
            warnings.append(f"Archive {aid} was added after the correction; it was left unchanged.")
        elif archive['status'] != saved['after']['archives'][aid]['status']:
            warnings.append(f"Archive {aid} has a later outcome ({archive['status']}); it was left unchanged.")
        else:
            changed = _write_archive(db, archive['id'], saved['before']['archives'][aid],
                                     expected=saved['after']['archives'][aid]['status'], print_id=row['id'])
            if changed != 1:
                warnings.append(f"Archive {aid} changed during undo; it was left unchanged.")
    for aid in sorted(saved['after']['archives'].keys() - seen):
        warnings.append(f"Archive {aid} was deleted or moved after the correction; it was left unchanged.")
    saved.update(active=False, undone_by=user.get('username') or 'Operator', undone_by_id=user.get('id'), undone_at=datetime.now(timezone.utc).isoformat(), undo_warnings=warnings)
    _save(db, row['id'], saved)
    _audit(db, 'print.failure_undone', row['id'], saved)
    return {'id': row['id'], 'status': status, 'warnings': warnings}


def _change_answer(db, row, job, archives, correction, user, body, parents):
    identifier = row['id']
    rejected = rejected_from_completed(correction)
    if not row['ended_at'] or not (row['status'] == 'completed' or row['status'] == 'failed' and rejected):
        fail('Only a completed print can be reviewed.')
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragments: the _OUTCOME_FIELDS and _OUTCOME_JOINS module constants; key prefixes and id are bound
    facts = db.execute(text(f'SELECT {_OUTCOME_FIELDS} FROM print_jobs p {_OUTCOME_JOINS} WHERE p.id=:id'),
                       dict(_KEYS, id=identifier)).mappings().one()
    if {facts['direct_parent'], facts['production_parent']} - {None} != set(parents):
        fail('The linked order changed. Reload before reviewing this print.')
    good = _matching(facts, 'good')
    cutoff = _cutoff(facts, good or correction or {})
    if cutoff:
        fail(cutoff)
    target = body.answer
    _settled(db, row, job, archives, outcome=True, check_archives=target == 'reject')
    result = dict(id=identifier, status=row['status'], warnings=[], outcome_answer=_answer(correction, good))
    if rejected and target == 'reject' and correction['reason'] == body.reason and correction['note'] == body.note:
        return result
    if rejected:
        result.update(_undo(db, row, job, archives, correction, user))
        row, job, archives = _load(db, identifier, user)
    if good and target != 'good':
        db.execute(text('DELETE FROM system_config WHERE key=:key'), {'key': GOOD_PREFIX + str(identifier)})
        _audit(db, 'print.good_cleared', identifier, dict(good, cleared_by=user.get('username'),
               cleared_by_id=user.get('id'), cleared_at=datetime.now(timezone.utc).isoformat()))
    result['outcome_answer'] = None
    if target == 'reject':
        correction = _reject(db, row, job, archives, user, body)
        result.update(status='failed', outcome_answer=_answer(correction, None))
    elif target == 'good':
        if not good:
            good = dict(_provenance(db, row, job, user), answer='good')
            _save(db, identifier, good, GOOD_PREFIX)
            _audit(db, 'print.confirmed_good', identifier, good)
        result['outcome_answer'] = {k: good[k] for k in ('answer', 'by', 'at')}
    if rejected or target == 'reject':
        reconcile_job_write(db, parents)
    return result
