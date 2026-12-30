"""GDPR projection and caller-owned erasure for E4 records (no license gate)."""
from sqlalchemy import inspect, text
from core.identity_scrub import scrub_json_text, scrub_text


def export_personal(db, user_id, exporter=None):
    if not inspect(db.connection()).has_table('traceability_records'):
        return []
    from core.controlled_parts import job_visibility
    visibility, params = job_visibility(exporter, 'j')
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- job_visibility uses source-owned SQL with the fixed j alias; user and audience IDs are bound
    records = [dict(r._mapping) for r in db.execute(text('''SELECT r.job_id,r.attempt,r.snapshot,r.captured_at,r.inspection_result,
        CASE WHEN r.inspected_by=:uid THEN r.inspection_notes ELSE NULL END AS inspection_notes,r.inspected_at,r.delivered_at FROM traceability_records r
        JOIN jobs j ON j.id=r.job_id WHERE (r.inspected_by=:uid OR r.delivered_by=:uid
        OR j.submitted_by=:uid OR j.charged_to_user_id=:uid
        OR EXISTS (SELECT 1 FROM traceability_field_values v
                   WHERE v.job_id=r.job_id AND v.attempt=r.attempt AND v.entered_by=:uid)) AND (''' + visibility +
        ') ORDER BY r.job_id,r.attempt'), {**params, 'uid':user_id})]

    # Attach only the author's values to records that passed the same visibility check.
    visible = {(r['job_id'], r['attempt']): r for r in records}
    for record in records:
        record['custom_fields'] = []
    for row in db.execute(text('''SELECT v.job_id,v.attempt,v.field_key AS key,v.label,v.kind AS type,
            v.value,v.entered_by,v.entered_at FROM traceability_field_values v
            LEFT JOIN traceability_field_definitions d ON d.owner_id=v.owner_id AND d.field_key=v.field_key
            WHERE v.entered_by=:uid ORDER BY v.job_id,v.attempt,d.position'''), {'uid':user_id}):
        record = visible.get((row.job_id, row.attempt))
        if record is not None:
            record['custom_fields'].append({k:v for k,v in row._mapping.items() if k not in ('job_id','attempt')})
    return records


def erase_personal(db, user_id, identifiers):
    if not inspect(db.connection()).has_table('traceability_records'):
        return
    db.execute(text('''UPDATE traceability_records SET inspected_by=NULL
        WHERE inspected_by=:uid'''), {'uid':user_id})
    db.execute(text('UPDATE traceability_records SET delivered_by=NULL WHERE delivered_by=:uid'), {'uid':user_id})
    from core.traceability import decoded, snapshot_bytes, snapshot_digest
    from core.dependencies import log_audit
    changed = set()
    for field in db.execute(text('''SELECT job_id,attempt,field_key,kind,value,entered_by
            FROM traceability_field_values WHERE entered_by=:uid OR kind='text' '''), {'uid':user_id}):
        value = scrub_text(field.value, identifiers) if field.kind == 'text' else field.value
        if field.entered_by == user_id or value != field.value:
            db.execute(text('''UPDATE traceability_field_values SET value=:value,
                entered_by=CASE WHEN entered_by=:uid THEN NULL ELSE entered_by END
                WHERE job_id=:job AND attempt=:attempt AND field_key=:key'''),
                {'job':field.job_id, 'attempt':field.attempt, 'key':field.field_key, 'value':value, 'uid':user_id})
            changed.add((field.job_id, field.attempt))
    for row in db.execute(text('SELECT job_id,attempt,snapshot,inspection_notes FROM traceability_records')):
        snapshot = scrub_json_text(row.snapshot, identifiers) or row.snapshot
        saved = decoded(snapshot, {})
        saved['operator_ids'] = [uid for uid in saved.get('operator_ids', []) if uid != user_id]
        snapshot = snapshot_bytes(saved)
        notes = scrub_text(row.inspection_notes, identifiers)
        if snapshot != row.snapshot or notes != row.inspection_notes:
            db.execute(text('''UPDATE traceability_records SET snapshot=:snapshot,snapshot_sha256=:digest,inspection_notes=:notes
                WHERE job_id=:id AND attempt=:seq'''), {'id':row.job_id,'seq':row.attempt,'snapshot':snapshot,'digest':snapshot_digest(saved),'notes':notes})

            changed.add((row.job_id, row.attempt))
        if (row.job_id, row.attempt) in changed:
            log_audit(db, 'traceability.erased', 'job', row.job_id, {'attempt':row.attempt, 'snapshot_sha256':snapshot_digest(saved)})
