"""Content ownership from authoritative job/file references, never device sharing."""
import json

from .attempt_accounting import execute


def capture_content_owner(connection, scheduled_job_id):
    unknown = {'state': 'unresolved', 'org_id': None, 'source': 'missing_job_file',
               'scheduled_job_id': scheduled_job_id, 'print_file_id': None,
               'education_submission_id': None}
    if scheduled_job_id is None:
        return unknown
    job = execute(connection, 'SELECT print_file_id,charged_to_org_id,model_id FROM jobs WHERE id=?',
                  (scheduled_job_id,)).fetchone()
    if job is None:
        return unknown
    if job[0] is not None:
        files = execute(connection, 'SELECT id,org_id,model_id,stored_path FROM print_files WHERE id=?', (job[0],)).fetchall()
    else:
        files = execute(connection, 'SELECT id,org_id,model_id,stored_path FROM print_files WHERE job_id=? ORDER BY id',
                        (scheduled_job_id,)).fetchall()
    if len(files) != 1:
        return unknown
    file = files[0]
    unknown['print_file_id'] = file[0]
    if job[2] is not None and file[2] != job[2]:
        return dict(unknown, source='conflicting_model')
    owners = {value for value in (job[1], file[1]) if value is not None}
    if job[2] is not None:
        model = execute(connection, 'SELECT org_id FROM models WHERE id=?', (job[2],)).fetchone()
        if model is None:
            return dict(unknown, source='missing_model')
        if model[0] is not None:
            owners.add(model[0])
    if len(owners) > 1:
        return dict(unknown, source='conflicting_tenant')
    org = next(iter(owners), None)
    education = execute(connection,
        'SELECT id,org_id,job_id,print_file_id,model_id,operation_id,submitted_by FROM education_submissions WHERE job_id=? OR print_file_id=?',
        (scheduled_job_id, file[0])).fetchall()
    operations = execute(connection,
        'SELECT operation_id,org_id,user_id,state FROM education_upload_operations WHERE final_path=? AND final_path IS NOT NULL',
        (file[3],)).fetchall()
    marker = None
    if operations and not education:
        return dict(unknown, source='education_operation_without_submission', education_submission_id=-1)
    if education:
        # Retain a marker even for a corrupt/ambiguous Education source graph.
        marker = education[0][0] if len(education) == 1 else -1
        if len(education) != 1 or tuple(education[0][1:5]) != (org, scheduled_job_id, file[0], job[2]):
            return dict(unknown, source='conflicting_education', education_submission_id=marker)
        complete_graph = execute(connection,
            'SELECT s.id FROM education_submissions s '
            'JOIN jobs j ON j.id=s.job_id AND j.charged_to_org_id=s.org_id AND j.model_id=s.model_id AND j.submitted_by=s.submitted_by '
            'JOIN print_files f ON f.id=s.print_file_id AND f.org_id=s.org_id AND f.model_id=s.model_id AND f.created_by=s.submitted_by '
            'JOIN models m ON m.id=s.model_id AND m.org_id=s.org_id AND m.print_file_id=f.id '
            'JOIN users u ON u.id=s.submitted_by AND u.group_id=s.org_id '
            'JOIN education_cost_centers c ON c.id=s.cost_center_id AND c.org_id=s.org_id '
            'JOIN education_upload_operations o ON o.operation_id=s.operation_id AND o.org_id=s.org_id AND o.user_id=s.submitted_by '
            "AND o.final_path=f.stored_path AND o.state='committed' WHERE s.id=?",
            (marker,)).fetchone()
        if complete_graph is None:
            return dict(unknown, source='incomplete_education_graph', education_submission_id=marker)
        expected_operation = (education[0][5], org, education[0][6], 'committed')
        if len(operations) != 1 or tuple(operations[0]) != expected_operation:
            return dict(unknown, source='conflicting_education_operation', education_submission_id=marker)
    return {'state': 'known' , 'org_id': org, 'source': 'job_file',
            'scheduled_job_id': scheduled_job_id, 'print_file_id': file[0],
            'education_submission_id': marker}


def manual_estimate_without_file_owner(connection, job_id, print_id, *, unmeasured=False):
    """Allow the hand-run estimate when the archive cannot own the measured quantity."""
    if linked_print_measurement(connection, print_id, job_id):
        return False
    current = capture_content_owner(connection, job_id)
    if current.get('education_submission_id') is not None or current['source'] not in ('missing_job_file', 'job_file'):
        return False
    row = execute(connection, 'SELECT spool_snapshot FROM print_jobs WHERE id=?', (print_id,)).fetchone()
    snapshot = row[0] if row else None
    if isinstance(snapshot, str):
        try:
            snapshot = json.loads(snapshot)
        except ValueError:
            snapshot = None
    captured = snapshot.get('content_owner') if isinstance(snapshot, dict) else None
    if isinstance(captured, dict):
        if unmeasured and captured == current and current['state'] == 'known':
            # Keep the ordinary manual fallback. For AMS prints with saved
            # readings the archive must use the frozen slots, even after a swap.
            return 'mqtt_start_weights' not in snapshot
        return (captured.get('state') == 'unresolved' and captured.get('source') == 'missing_job_file'
                and captured.get('print_file_id') is None
                and captured.get('scheduled_job_id') in (None, job_id)
                and captured.get('education_submission_id') is None)
    return current['source'] == 'missing_job_file'


_PRINTER_FEEDS = (
    'd.api_type,d.slot_count,d.model,d.machine_type,d.installed_nozzles,'
    '(SELECT COUNT(*) FROM filament_slots fs WHERE fs.printer_id=d.id) AS slot_rows'
)


def _single_slot_mismatch(row):
    from modules.printers.services import normalize_api_type
    return normalize_api_type(row['api_type']) == 'moonraker' and row['slot_count'] == 1 and row['slot_rows'] != 1


def _running_feed_refusal(row, protocol):
    from modules.printers.services import is_h3c_printer, is_kobra_s1
    if protocol == 'bambu':
        return 'rack_feed_unverified' if is_h3c_printer(row) else None
    if protocol != 'moonraker' or row['slot_count'] != 1 or is_kobra_s1(row):
        return 'attempt_linkage_changed'
    if row['slot_rows'] != 1:
        return 'single_filament_slot_unverified'


def printer_only_context(connection, archive_id, *, lock_print=False):
    """Return the live link only inside the single-install, non-Education boundary."""
    from core.dispatch_observation_executor import TransactionView
    from core.interfaces.education_policy import is_education_reserved_filename
    from core.tenancy_mode import NO_ORGANIZATIONS_SQL
    from sqlalchemy import text
    db = TransactionView(connection)
    # Confirmation already holds spool locks, while a terminal writer may hold
    # the print lock and need a spool. Never wait in the opposite lock order.
    lock = ' FOR UPDATE OF p NOWAIT' if lock_print and db.dialect.name == 'postgresql' else ''
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- joins module constants and a literal lock clause; the archive id is bound
    row = db.execute(text(
        'SELECT p.id,p.filename,p.job_name,p.scheduled_job_id,a.job_id AS archived_job,j.item_name,'
        'p.spool_snapshot,p.filament_used_g,a.started_at,' + _PRINTER_FEEDS + ' '
        'FROM print_archives a JOIN print_jobs p ON p.id=a.print_job_id AND p.printer_id=a.printer_id '
        'JOIN printers d ON d.id=p.printer_id LEFT JOIN jobs j ON j.id=p.scheduled_job_id '
        "WHERE a.id=:id AND a.ownership_state='unresolved' AND a.org_id IS NULL AND d.org_id IS NULL "
        'AND a.education_submission_id IS NULL AND NOT EXISTS '
        '(SELECT 1 FROM education_submissions s WHERE s.job_id=p.scheduled_job_id) AND ' + NO_ORGANIZATIONS_SQL + lock
    ), {'id': archive_id}).mappings().first()
    if row and not any(is_education_reserved_filename(row[key]) for key in ('filename', 'job_name', 'item_name')):
        return row
    return None


def _fileless_start(snapshot):
    if isinstance(snapshot, str):
        try:
            snapshot = json.loads(snapshot)
        except ValueError:
            return False
    if not isinstance(snapshot, dict) or 'printer_org_id' not in snapshot or snapshot['printer_org_id'] is not None:
        return False
    owner = snapshot.get('content_owner')
    plan = snapshot.get('material_plan')
    if (not isinstance(owner, dict) or owner.get('state') != 'unresolved' or owner.get('source') != 'missing_job_file'
            or any(key not in owner or owner[key] is not None for key in ('scheduled_job_id', 'print_file_id', 'org_id', 'education_submission_id'))
            or not isinstance(plan, dict) or any(key not in plan or plan[key] is not None for key in ('scheduled_job_id', 'print_file_id', 'org_id'))):
        return False
    return True


def _link_context(connection, print_id, job_id):
    from core.interfaces.education_policy import is_education_reserved_filename
    from core.tenancy_mode import NO_ORGANIZATIONS_SQL
    from core.dispatch_observation_executor import TransactionView
    from sqlalchemy import text
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- joins the module constant _PRINTER_FEEDS; print and job ids are bound
    row = TransactionView(connection).execute(text(
        'SELECT p.spool_snapshot,p.filename,p.job_name,j.item_name,p.status,p.ended_at,'
        "COALESCE(p.economic_birth_nonce,'') AS nonce,d.id AS physical_printer,j.printer_id AS job_printer,"
        'CAST(j.created_at AS TEXT) AS job_created_at,' + _PRINTER_FEEDS + ' '
        'FROM print_jobs p JOIN printers d ON d.id=p.printer_id JOIN jobs j ON j.id=p.scheduled_job_id '
        'LEFT JOIN models m ON m.id=j.model_id '
        'WHERE p.id=:pid AND j.id=:job AND d.org_id IS NULL AND j.charged_to_org_id IS NULL '
        'AND m.org_id IS NULL AND NOT EXISTS (SELECT 1 FROM education_submissions s WHERE s.job_id=j.id '
        'OR s.model_id=j.model_id OR s.print_file_id=j.print_file_id OR s.print_file_id=m.print_file_id) '
        'AND NOT EXISTS (SELECT 1 FROM print_files f JOIN education_upload_operations o ON o.final_path=f.stored_path '
        'WHERE f.id=j.print_file_id OR f.id=m.print_file_id OR f.job_id=j.id) '
        'AND ' + NO_ORGANIZATIONS_SQL), {'pid': print_id, 'job': job_id}).mappings().first()
    if (row and not any(is_education_reserved_filename(row[k]) for k in ('filename', 'job_name', 'item_name'))
            and _fileless_start(row['spool_snapshot'])):
        return row


def freeze_running_link(connection, print_id, job_id, source, *, seq=None):
    """The link writer holds the print lock. Store the first binding and its owner together."""
    from core.print_attempts import attempt_seq
    from .attempt_accounting import _ledger_runner
    from sqlalchemy.orm import Session
    if isinstance(connection, Session):
        connection = connection.connection()
    row = _link_context(connection, print_id, job_id)
    if not row or row['status'] not in ('running', 'printing', 'paused') or row['ended_at'] is not None:
        return
    owner = capture_content_owner(connection, job_id)
    if owner['education_submission_id'] is not None:
        return
    from core.dispatch_receipts import generic_observed_token
    from modules.printers.services import normalize_api_type
    protocol = normalize_api_type(row['api_type'])
    # A replayed dispatch receipt identifies controlled content for visibility only.
    dispatch_name = any(generic_observed_token(protocol, row[field]) for field in ('filename', 'job_name'))
    if seq is None:
        seq = attempt_seq(_ledger_runner(connection), job_id)
    refusal = _running_feed_refusal(row, protocol)
    if source == 'controlled_reprint':
        refusal = 'controlled_reprint_not_measured'
    elif dispatch_name or row['physical_printer'] != row['job_printer'] or not row['job_created_at']:
        refusal = 'attempt_linkage_changed'
    payload = dict(job_id=job_id, job_created_at=row['job_created_at'], seq=seq, source=source, content_owner=owner,
                   measured_accounting=refusal is None)
    if refusal and refusal != 'attempt_linkage_changed':
        payload['measurement_refusal'] = refusal
    execute(connection, "INSERT INTO print_attempt_evidence(print_job_id,print_birth_nonce,kind,payload) "
            "VALUES(?,?,'link',?) ON CONFLICT DO NOTHING", (print_id, row['nonce'], json.dumps(payload)))


def _running_link(connection, print_id):
    rows = execute(connection, "SELECT e.payload FROM print_attempt_evidence e JOIN print_jobs p ON p.id=e.print_job_id "
                   "AND COALESCE(p.economic_birth_nonce,'')=e.print_birth_nonce WHERE p.id=? AND e.kind='link'",
                   (print_id,)).fetchall()
    if not rows:
        return None
    from .attempt_accounting import _json_value
    return _json_value(rows[0][0]) if len(rows) == 1 else {}


def linked_print_measurement(connection, print_id, job_id):
    """Defer competing estimates even if the link changed and the archive must refuse."""
    link = _running_link(connection, print_id)
    if not isinstance(link, dict) or not (link.get('measured_accounting') is True or link.get('measurement_refusal')):
        return False
    return (_link_context(connection, print_id, job_id) is not None
            and capture_content_owner(connection, job_id)['education_submission_id'] is None)


def job_waits_for_print_measurement(connection, job_id):
    from core.filament_ledger import _current_prints
    from .attempt_accounting import _json_value, _ledger_runner
    # Operator completion attributes to the highest physical ID in its current attempt.
    prints = _current_prints(_ledger_runner(connection), job_id)
    if not prints:
        return False
    print_id = max(prints)
    if linked_print_measurement(connection, print_id, job_id):
        return True
    # /complete can precede the final AMS packet. Leave the single-material
    # claim for the archive, which has the frozen slice and the final delta.
    row = execute(connection, 'SELECT spool_snapshot FROM print_jobs WHERE id=?', (print_id,)).fetchone()
    try:
        snapshot = _json_value(row[0]) if row else None
    except ValueError:
        return False
    weights = snapshot.get('mqtt_start_weights') if isinstance(snapshot, dict) else None
    if not isinstance(weights, dict) or not weights:
        return False
    plan = snapshot.get('material_plan')
    if not isinstance(plan, dict) or plan.get('scheduled_job_id') != job_id or plan.get('print_file_id') is None:
        return False
    if plan.get('state') == 'complete':
        allocations = plan.get('allocations')
        return (isinstance(allocations, list) and len(allocations) == 1 and isinstance(allocations[0], dict)
                and str(allocations[0].get('spool_id')) in weights)
    return isinstance(plan.get('observed_tray_fallback'), dict)


def printer_only_attempt_reason(connection, context):
    """Return the reason measured accounting cannot use this physical print."""
    from core.print_attempts import bound_print_attempt
    from .attempt_accounting import _ledger_runner
    changed = 'attempt_linkage_changed'
    if context is None or context['started_at'] is None or not _fileless_start(context['spool_snapshot']):
        return changed
    job_id = context['scheduled_job_id']
    if job_id != context['archived_job']:
        return changed
    link = _running_link(connection, context['id'])
    if link is not None:
        if (not isinstance(link, dict) or link.get('job_id') != job_id or job_id is None
                or not link.get('job_created_at') or type(link.get('seq')) is not int):
            return changed
        row = _link_context(connection, context['id'], job_id)
        if (row is None or row['physical_printer'] != row['job_printer']
                or row['job_created_at'] != link['job_created_at']):
            return changed
        owner = capture_content_owner(connection, job_id)
        if (owner != link.get('content_owner') or owner['source'] not in ('job_file', 'missing_job_file')
                or owner['org_id'] is not None or owner['education_submission_id'] is not None
                or bound_print_attempt(_ledger_runner(connection), context['id'], job_id) != link['seq']):
            return changed
        if link.get('measurement_refusal'):
            return link['measurement_refusal']
        if link.get('measured_accounting') is not True:
            return changed
        from modules.printers.services import normalize_api_type
        return _running_feed_refusal(row, normalize_api_type(row['api_type']))
    if job_id is not None:
        if bound_print_attempt(_ledger_runner(connection), context['id'], job_id, history_only=True) is None:
            return changed
        if execute(connection,
            'SELECT 1 FROM jobs j WHERE j.id=? AND j.print_file_id IS NULL AND j.model_id IS NULL '
            'AND j.ams_mapping IS NULL AND j.charged_to_org_id IS NULL '
            'AND NOT EXISTS (SELECT 1 FROM print_files f WHERE f.job_id=j.id)', (job_id,)).fetchone() is None:
            return changed
    if _single_slot_mismatch(context):
        return 'single_filament_slot_unverified'
    return None


def printer_only_attempt(connection, context):
    return printer_only_attempt_reason(connection, context) is None


def capture_sharing(value):
    if value is None:
        return False
    if type(value) is bool or (type(value) is int and value in (0, 1)):
        return bool(value)
    raise ValueError('Capture visibility unavailable')
