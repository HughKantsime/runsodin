"""Human alert copy shared by API, daemon and outbox delivery."""
import re
from pathlib import PurePosixPath
from sqlalchemy import bindparam, text


def human_name(*values):
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        value = PurePosixPath(value.strip().replace('\\', '/')).name
        if 'odin-dispatch-' in value.lower() or value.lower() in {'unknown', 'none'}:
            continue
        for suffix in ('.gcode.3mf', '.gcode', '.bgcode', '.gco', '.3mf', '.stl'):
            if value.lower().endswith(suffix):
                value = value[:-len(suffix)]
                break
        if value:
            return value
    return 'print'


def alert_job_names(db, job_ids):
    if not job_ids:
        return {}
    statement = text('SELECT j.id,j.item_name,f.project_name,f.original_filename,f.filename '
                     'FROM jobs j LEFT JOIN print_files f ON f.id=j.print_file_id WHERE j.id IN :ids'
                     ).bindparams(bindparam("ids", expanding=True))
    return {row[0]: human_name(*row[1:]) for row in db.execute(statement, {"ids": list(job_ids)})}


def job_names(db, job_id):
    if job_id is None:
        return ()
    return db.execute(text('SELECT j.item_name,f.project_name,f.original_filename,f.filename '
                           'FROM jobs j LEFT JOIN print_files f ON f.id=j.print_file_id WHERE j.id=:id'),
                      {'id': job_id}).first() or ()


def print_started_copy(attempt):
    # Use the original file for an ODIN dispatch, never its opaque transport name.
    candidates = (attempt.original_filename, attempt.job_name, attempt.item_name, attempt.filename)
    for value in candidates:
        if isinstance(value, str) and value.strip() and 'odin-dispatch-' not in value.lower():
            name = PurePosixPath(value.strip().replace('\\', '/')).name
            if name and name.lower() not in ('unknown', 'none'):
                return f"Print started: {name}"[:200], f"Started on {attempt.printer_name}."
    return "Print started", f"Started on {attempt.printer_name}."


def reason_for(code, model_prefix=''):
    from modules.printers.hms_codes import lookup_hms_code
    if code is None or code == 0:
        return ''
    if isinstance(code, int) or str(code).isdigit():
        value = f'{int(code):08X}'
        code = value[:4] + '_' + value[4:]
    return lookup_hms_code(str(code), model_prefix)


def humanize(db, alert_type, title, message, printer_id, job_id, metadata=None):
    kind = getattr(alert_type, 'value', alert_type)
    if kind == 'printer_offline' and metadata and metadata.get('last_seen'):
        name, issue = db.execute(text("SELECT COALESCE(NULLIF(nickname, ''), name), connection_issue "
                                      "FROM printers WHERE id=:id"), {'id': printer_id}).one()
        from core.db_compat import as_utc_datetime
        last_contact = as_utc_datetime(metadata["last_seen"]).strftime("%Y-%m-%d %H:%M UTC")
        message = f"Last seen at {last_contact}."
        if metadata.get('running'):
            message += " The print may still be running. ODIN cannot see its progress."
        if issue == "auth":
            message += " The printer refused ODIN's sign-in. Check its access code or API key in ODIN."
        elif issue == "no_free_slot":
            message += " The printer has no free connection for ODIN."
        return f"{name} stopped reporting", message, metadata
    if kind == 'printer_error' and (metadata or {}).get('kind') in ('control_timeout', 'camera_frozen'):
        return title, message, metadata
    if kind == 'print_paused' and (metadata or {}).get('kind') == 'pause_reminder':
        return title, message, metadata
    if kind not in {'print_complete', 'print_failed', 'print_cancelled', 'print_paused', 'printer_error'}:
        return title, message, metadata
    # Context-free integration notifications already supply their own copy.
    # Printer/job alerts (and opaque dispatch names) use the human lifecycle copy.
    if printer_id is None and job_id is None and 'odin-dispatch-' not in title.lower() and kind not in {'print_paused', 'print_cancelled'}:
        return title, message, metadata
    meta = dict(metadata or {})
    printer = db.execute(text('SELECT name,nickname,api_type,api_key FROM printers WHERE id=:id'), {'id': printer_id}).first()
    nickname = (printer[1] or printer[0]) if printer else 'Printer'
    candidates = list(job_names(db, job_id))
    candidates.extend([meta.get('job_name'), meta.get('filename')])
    # Only an active observation is relevant to resource-only errors/pauses.
    active = None
    if job_id is None and printer_id is not None:
        active = db.execute(text("SELECT j.item_name,f.project_name,f.original_filename,p.job_name,p.filename "
                                 "FROM print_jobs p LEFT JOIN jobs j ON j.id=p.scheduled_job_id "
                                 "LEFT JOIN print_files f ON f.id=j.print_file_id "
                                 "WHERE p.printer_id=:id AND p.status IN ('running','printing','paused') "
                                 "ORDER BY p.id DESC LIMIT 1"), {'id': printer_id}).first()
        if active:
            candidates.extend(active)
    has_active_print = (
        active is not None
        or any(isinstance(v, str) and v.strip() for v in (meta.get('job_name'), meta.get('filename')))
    )
    if kind == 'printer_error' and job_id is not None:
        has_active_print = db.execute(text(
            "SELECT 1 FROM print_jobs WHERE scheduled_job_id=:job_id "
            "AND printer_id=COALESCE(:printer_id, printer_id) "
            "AND status IN ('running','printing','paused') LIMIT 1"
        ), {'job_id': job_id, 'printer_id': printer_id}).first() is not None
    # Legacy terminal callbacks carry the observed name in their title.
    if ': ' in title and kind.startswith('print_'):
        candidates.append(title.split(': ', 1)[1].split(' (', 1)[0])
    name = human_name(*candidates)
    if 'job_name' in meta:
        meta['job_name'] = name
    if isinstance(meta.get('summary'), dict):
        summary = dict(meta['summary'])
        previous_name = summary.get('job_name')
        summary['job_name'] = name
        if previous_name and 'odin-dispatch-' in str(previous_name).lower():
            summary['text'] = str(summary.get('text', '')).replace(previous_name, name)
        meta['summary'] = summary
    happened = {'print_complete': 'finished', 'print_failed': 'failed', 'print_cancelled': 'was cancelled',
                'print_paused': 'paused before printing' if meta.get('before_printing') else 'paused',
                'printer_error': 'needs attention'}[kind]
    if kind == 'printer_error' and not has_active_print:
        title = f'{nickname} {happened}'[:200]
    else:
        title = f'{nickname}: {name} {happened}'[:200]
    action = {'print_complete': 'Check the print and clear the bed when it is safe.',
              'print_failed': 'Check the printer and filament before retrying.',
              'print_cancelled': 'Clear the bed when it is safe, then requeue the print if needed.',
              'print_paused': 'Check the printer and filament, then retry or resume.',
              'printer_error': 'Check the printer before continuing.'}[kind]
    code = meta.get('hms_code') or meta.get('code') or meta.get('error_code')
    match = re.search(r'\[([^\]:]+):([^\]]+)\]', message or '')
    if match:
        code = code or match[2]
        meta.setdefault('source', match[1])
        meta.setdefault('code', code)
    from modules.printers.hms_codes import credential_prefix
    prefix = credential_prefix(printer[3]) if printer and printer[2] == 'bambu' else ''
    bambu = bool(printer and printer[2] == 'bambu') or meta.get('source') == 'bambu_hms'
    reason = reason_for(code, prefix) if code and bambu else meta.get('pause_reason', '')
    # Non-code errors from other protocols retain their useful explanation.
    if not reason and kind in {'printer_error', 'print_failed'}:
        reason = re.sub(r'\[[^\]]+\]', '', message or '').strip()
        reason = re.sub(r'\bodin-dispatch-[\w-]+(?:\.[\w.]+)?', name, reason, flags=re.IGNORECASE)
    if reason and reason[-1] not in '.!?':
        reason += '.'
    message = ' '.join(part for part in (reason, action) if part)
    if code:
        source = meta.get('source', 'hms' if '_' in str(code) else 'print_error')
        message += f'\nDetails: [{source}:{code}]'
    return title, message, meta
