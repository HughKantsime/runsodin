"""Dispatch configuration and selected payload loading; no device I/O."""
import logging
from contextlib import nullcontext
from typing import Optional
log = logging.getLogger("odin.dispatch")

def _get_printer_info(printer_id: int, *, connection=None) -> Optional[dict]:
    """Load printer credentials and api_type from DB.

    Returns a dict with keys: api_type, ip, port, and type-specific creds.
    Returns None if the printer can't be loaded.
    """
    import core.crypto as crypto
    from modules.printers.support_levels import normalize
    from core.db import engine
    from sqlalchemy import text

    try:
        with (nullcontext(connection) if connection is not None else engine.connect()) as conn:
            row = conn.execute(
                text(
                    "SELECT api_type, api_host, api_key, bed_x_mm, bed_y_mm, "
                    "nozzle_diameter, machine_type, model, name, org_id, is_active, shared, slot_count, installed_nozzles, wait_for_plate_clear, "
                    "gcode_state,last_seen,plug_type,plug_host,plug_entity_id,plug_auth_token,plug_auto_on "
                    "FROM printers WHERE id = :id"
                ),
                {"id": printer_id},
            ).fetchone()
            slot_rows = conn.execute(
                text(
                    "SELECT filament_type,slot_number FROM filament_slots "
                    "WHERE printer_id=:id AND filament_type IS NOT NULL "
                    "AND filament_type NOT IN ('empty','Unknown','OTHER')"
                ),
                {"id": printer_id},
            ).fetchall()
    except Exception:
        log.error("[dispatch] Printer configuration could not be loaded")
        return None

    if not row:
        log.warning(f"[dispatch] Printer {printer_id} not found")
        return None

    r = row._mapping
    # Raw textual queries preserve legacy SQLite values. Never coerce arbitrary
    # nonempty text or nonzero integers into active/sharing permission.
    flags={}
    for name in ('is_active','shared'):
        value=r[name]
        if value is None:
            flags[name]=False
        elif type(value) is bool:
            flags[name]=value
        elif type(value) is int and value in (0,1):
            flags[name]=bool(value)
        else:
            log.warning('Printer permission flags could not be verified')
            return None
    api_type = normalize(r["api_type"])
    api_host = r["api_host"] or ""
    api_key_raw = r["api_key"] or ""

    # Parse host:port
    host, port = api_host, (3030 if api_type == "elegoo" else 80)
    if ":" in api_host:
        h, p = api_host.rsplit(":", 1)
        try:
            host, port = h, int(p)
        except ValueError:
            pass
    if api_type == "octoprint":
        from modules.printers.adapters.octoprint import octoprint_address
        # Keep the legacy split (including whitespace before a numeric port).
        # Never turn a truncated IPv6 host into a different DNS destination.
        address = octoprint_address(host, port)
        if not address or (host != api_host and host.count(":") == 1):
            return None
        host, port = address

    info = {
        "api_type": api_type,
        "gcode_state": r["gcode_state"],
        "last_seen": r["last_seen"],
        "ip": host,
        "port": port,
        "bed_x_mm": r["bed_x_mm"],
        "bed_y_mm": r["bed_y_mm"],
        "nozzle_diameter": r["nozzle_diameter"],
        "printer_id": printer_id,
        "installed_nozzles": r["installed_nozzles"],
        "machine_type": r["machine_type"],
        "model": r["model"],
        "name": r["name"],
        "org_id": r["org_id"],
        "is_active": flags["is_active"],
        "shared": flags["shared"],
        "slot_count": r["slot_count"],
        "wait_for_plate_clear": bool(r["wait_for_plate_clear"]),
        "active_materials": [slot[0] for slot in slot_rows],
        "filament_slots": [[slot[1],slot[0]] for slot in slot_rows],
    }

    info["plug_configuration"] = {name:r[name] for name in (
        "plug_type","plug_host","plug_entity_id","plug_auth_token","plug_auto_on")}

    if api_type == "bambu":
        if not api_key_raw:
            log.warning(f"[dispatch] Bambu printer {printer_id} has no api_key")
            return None
        try:
            decrypted = crypto.decrypt(api_key_raw)
            parts = decrypted.split("|")
            if len(parts) != 2:
                log.warning(f"[dispatch] Malformed Bambu credential for printer {printer_id}")
                return None
            info["serial"] = parts[0]
            info["access_code"] = parts[1]
        except Exception:
            log.error("[dispatch] Printer credentials could not be decoded")
            return None

    elif api_type == "elegoo_cc2":
        from core.license_monitor import connection_fingerprint
        from core.webhook_utils import split_device_host
        from modules.printers.adapters.elegoo_cc2 import credentials
        try:
            serial, code = crypto.decrypt(api_key_raw).split('|', 1)
            info['serial'], info['access_code'] = credentials(serial, code)
            info['ip'], _ = split_device_host(api_host)
            info['port'] = 80
            info['fingerprint'] = connection_fingerprint(api_host, api_key_raw)
        except Exception:
            return None

    elif api_type == "moonraker":
        # api_key is an optional plain or Fernet-encrypted API key
        info["api_key"] = ""
        if api_key_raw:
            try:
                info["api_key"] = crypto.decrypt(api_key_raw)
            except Exception:
                info["api_key"] = api_key_raw  # plain key

    elif api_type == "prusalink":
        # api_key is Fernet "username|password" or a plain API key
        info["username"] = "maker"
        info["password"] = ""
        info["api_key"] = ""
        if api_key_raw:
            try:
                decrypted = crypto.decrypt(api_key_raw)
                if "|" in decrypted:
                    info["username"], info["password"] = decrypted.split("|", 1)
                else:
                    info["api_key"] = decrypted
            except Exception:
                info["api_key"] = api_key_raw

    elif api_type == "elegoo":
        # api_key holds the SDCP MainboardID (Fernet-encrypted, or plain as the monitor also accepts).
        # It is carried as "api_key" so the shared status and identity inputs need no new field.
        info["api_key"] = ""
        if api_key_raw:
            try:
                info["api_key"] = crypto.decrypt(api_key_raw)
            except Exception:
                info["api_key"] = api_key_raw

    elif api_type == "octoprint":
        # api_key is the OctoPrint application key: Fernet-encrypted, or a plain legacy key
        info["api_key"] = ""
        if api_key_raw:
            try:
                info["api_key"] = crypto.decrypt(api_key_raw)
            except Exception:
                info["api_key"] = api_key_raw

    return info



def _is_quiet_hours_now(now=None, *, printer_id=None, after_plate_clear=False) -> bool:
    """True when ``now`` falls inside the saved scheduler quiet hours (B136)."""
    from core.db import engine
    from core.scheduler_settings import is_in_quiet_hours

    try:
        with engine.connect() as conn:
            quiet = is_in_quiet_hours(conn, now)
    except Exception as exc:
        log.warning("Auto-dispatch paused: quiet hours unavailable (%s)", type(exc).__name__)
        quiet = True
    if quiet and printer_id is not None:
        from modules.printers.quiet_dispatch import save_marker
        save_marker(printer_id, after_plate_clear=after_plate_clear)
    return quiet


def _get_next_scheduled_job(printer_id: int, *, generic_only: bool = False, deferred: bool = False, now=None, connection=None, preview=False) -> Optional[dict]:
    """Only a release preview omits missing files. Dispatch must record each refusal."""
    from core.print_payload_snapshot import PrintFileProblem, print_file_problem
    jobs = _scheduled_candidates(printer_id, deferred=deferred, now=now, connection=connection)
    return next((job for job in jobs if (not generic_only or job['education_submission_id'] is None)
                 and (not preview or print_file_problem(job['stored_path']) is not PrintFileProblem.MISSING)), None)


def _scheduled_candidates(printer_id: int, *, deferred=False, now=None, connection=None) -> list[dict]:
    """The sender retains every attempt, including missing files and reservation retries."""
    from core.db import engine
    try:
        with (nullcontext(connection) if connection is not None else engine.connect()) as conn:
            if deferred:
                from core.printer_maintenance import hold_reason
                if hold_reason(conn, printer_id):
                    return []
            candidates, _ = _candidates_by_printer(conn, {printer_id}, deferred=deferred, now=now)
            return [dict(row._mapping) for row in candidates.get(printer_id, [])]
    except Exception as e:
        log.error(f"[dispatch] Job lookup failed for printer {printer_id}: {e}")
        return []


def _ordered_groups(conn, groups, now, order):
    """Keep Education slots and printer clear times local to each printer."""
    from modules.jobs.services import ordered_jobs, row_duration
    clear_times = {}
    if order.standing and groups:
        # Waiting jobs may only name their printer via a parsed pin.
        from sqlalchemy import select
        from modules.printers.models import Printer
        clear_times = dict(conn.execute(select(Printer.id, Printer.bed_clear_minutes)
                                        .where(Printer.id.in_(list(groups)))).all())
    for pid, group in groups.items():
        education = {r.id for r in group if r.education_submission_id is not None}
        yield pid, ordered_jobs(conn, group, education, now=now, duration=row_duration, order=order,
                                printer_id=pid, bed_clear_minutes=clear_times.get(pid))


def _candidates_by_printer(conn, printer_ids, *, deferred=False, now=None, display=False, order=None, schedules=None):
    """Order eligible work separately per printer. Reservations affect starts, not the floor."""
    from collections import defaultdict
    from sqlalchemy import bindparam, text
    from core import printer_availability, printer_reservations as calendar
    from core.controlled_parts import refused_dispatch_jobs
    from core.dispatch_payload_selection import SELECTED_PRINT_FILE_JOIN_SQL
    from modules.jobs.services import QUEUE_ORDER_SQL, not_before, ordered_waiting_for_printers, row_duration
    from modules.printers.dispatch_start_gates import person_start_refusal

    now = now or not_before.now_utc()
    reservations = {} if display else calendar.windows(conn, printer_ids, now)
    from modules.jobs.services import power_circuits
    circuits = {} if display else power_circuits.live(conn)
    at_limit = {pid for pid in printer_ids if pid in circuits and circuits[pid].refusal(pid)}
    if schedules is None:
        schedules = {} if display else printer_availability.load(conn, printer_ids, now, now)
    rows = conn.execute(
        text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant order and selected file fragments; values are bound
            f"""
        SELECT j.hold, j.not_before, j.id, j.item_name, j.printer_id, j.priority, j.queue_position, j.created_at,
               j.duration_hours, m.build_time_hours, j.quantity, j.submitted_by, j.charged_to_user_id,
               s.id AS education_submission_id, pf.stored_path, pf.original_filename,
               pf.id AS resolved_file, p.tags AS printer_tags
        FROM jobs j
        LEFT JOIN education_submissions s ON s.job_id=j.id
        JOIN models m ON j.model_id=m.id
        JOIN print_files pf ON {SELECTED_PRINT_FILE_JOIN_SQL}
        LEFT JOIN printers p ON p.id=j.printer_id
        WHERE j.printer_id IN :pids
          AND j.status = 'scheduled'
          AND j.hold IS NOT TRUE
          AND ((NOT :deferred AND (j.not_before IS NULL OR j.not_before <= :now))
               OR (:deferred AND (j.not_before > :now OR j.printer_id IN :reserved)
                   AND p.is_active IS TRUE
                   AND NOT EXISTS (SELECT 1 FROM printer_dispatch_claims c WHERE c.printer_id=j.printer_id)
                   AND NOT EXISTS (SELECT 1 FROM jobs busy WHERE busy.printer_id=j.printer_id
                                   AND busy.status IN ('printing', 'paused'))))
        ORDER BY {QUEUE_ORDER_SQL}
        """).bindparams(bindparam('pids', expanding=True), bindparam('reserved', expanding=True)),
        {"pids": list(printer_ids), "deferred": deferred, "now": not_before.sql_cutoff(now, conn.dialect.name),
         "reserved": list(reservations.keys() | schedules.keys() | at_limit)},
    ).all()
    members = calendar.memberships(conn, rows) if reservations else {}
    refused = refused_dispatch_jobs(conn, rows)
    from modules.jobs.services import load_job_order
    order = order or load_job_order(conn, now, printer_ids=printer_ids)
    eligible = defaultdict(list)
    for row in rows:
        gate = person_start_refusal(row._mapping, now)
        if gate not in (None, "not_before") or row.id in refused:
            continue
        windows = reservations.get(row.printer_id)
        schedule = schedules.get(row.printer_id)
        hours = order.print_plan.hours(row.printer_id, row_duration(row)) if windows or schedule else None
        reserved = windows and calendar.job_conflict(windows, row, members, now, hours)
        outside = schedule and printer_availability.refusal(
            schedule, now, printer_availability.expected_end(now, hours), grace=printer_availability.START_GRACE)
        # Deferred picks only retain the idle retry marker. Replay makes a fresh normal pick.
        if bool(gate or reserved or outside or row.printer_id in at_limit) == deferred:
            eligible[row.printer_id].append(row)

    heads = {}
    for job in ordered_waiting_for_printers(conn, printer_ids):
        heads.setdefault(job['printer_id'], job)
    result = {}
    for pid, ordered in _ordered_groups(conn, eligible, now, order):
        # A blocked/pending head stalls Education only. Generic candidates remain.
        first = heads.get(pid)
        head = first['id'] if first and not first['hold'] else None
        result[pid] = [r for r in ordered if r.education_submission_id is None or r.id == head]
    return result, heads


def _preview_ids(groups):
    """Unlike a send, a preview can skip a missing file without recording a refusal."""
    from core.print_payload_snapshot import PrintFileProblem, print_file_problem
    picks = {}
    for pid, candidates in groups.items():
        for job in candidates:
            if print_file_problem(job.stored_path) is not PrintFileProblem.MISSING:
                picks[pid] = job.id
                break
    return picks


def preview_jobs(conn, printer_ids, *, order=None, now=None, schedules=None):
    candidates, _ = _candidates_by_printer(conn, printer_ids, order=order, now=now, schedules=schedules)
    return _preview_ids(candidates)


def next_on_printers(conn, printer_ids, *, print_plan=None):
    """Pick before visibility filtering. Only an already-visible job can receive a marker."""
    from collections import defaultdict
    from sqlalchemy import bindparam, text
    from modules.jobs.services import QUEUE_ORDER_SQL, job_pin, load_job_order, not_before

    if not printer_ids:
        return {}
    now = not_before.now_utc()
    order = load_job_order(conn, now, printer_ids=printer_ids, print_plan=print_plan)
    candidates, heads = _candidates_by_printer(conn, printer_ids, now=now, display=True, order=order)
    picks = {pid: (jid, 'next') for pid, jid in _preview_ids(candidates).items()}
    remaining = printer_ids - picks.keys()
    if not remaining:
        return picks

    # A pending pin is stored in target_filter until assignment. Scheduled work takes precedence.
    rows = conn.execute(text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant order and bound printer ids
        f"""SELECT j.id,j.status,j.printer_id,j.target_type,j.target_filter,j.priority,j.queue_position,
                   j.created_at,j.not_before,j.duration_hours,m.build_time_hours,j.quantity,s.id AS education_submission_id
            FROM jobs j LEFT JOIN models m ON j.model_id=m.id
            LEFT JOIN education_submissions s ON s.job_id=j.id
            WHERE j.status IN ('scheduled','pending','submitted')
              AND (j.printer_id IN :pids OR (j.printer_id IS NULL AND COALESCE(NULLIF(j.target_type, ''), 'specific') = 'specific' AND j.target_filter IS NOT NULL))
            ORDER BY {QUEUE_ORDER_SQL}""").bindparams(bindparam('pids', expanding=True)), {'pids': list(remaining)})
    waiting = defaultdict(list)
    for row in rows:
        pid = row.printer_id or job_pin(row)
        if pid not in remaining:
            continue
        if (row.education_submission_id is not None and row.printer_id is not None
                and row.status != 'submitted' and row.id != heads.get(pid, {}).get('id')):
            continue
        waiting[pid].append(row)
    for pid, group in waiting.items():
        waiting[pid] = [r for r in group if r.status == 'scheduled'] or group
    for pid, ordered in _ordered_groups(conn, waiting, now, order):
        picks[pid] = (ordered[0].id, 'waiting')
    return picks


def _load_job(job_id: int, *, connection=None) -> Optional[dict]:
    """Load a specific job's dispatch info from the DB."""
    from core.db import engine
    from sqlalchemy import text
    from core.dispatch_payload_selection import SELECTED_PRINT_FILE_JOIN_SQL

    try:
        with (nullcontext(connection) if connection is not None else engine.connect()) as conn:
            row = conn.execute(
                text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragment: the SELECTED_PRINT_FILE_JOIN_SQL module constant; values are bound
                    f"""
                SELECT j.id, j.model_id, j.item_name, j.not_before, j.status, j.printer_id, j.hold, j.order_item_id,
                       j.charged_to_user_id, j.charged_to_org_id, j.submitted_by,
                       j.duration_hours, m.build_time_hours, j.quantity,
                       j.print_file_id, j.payload_sha256, j.plate_index, j.ams_mapping,
                       pf.id AS resolved_print_file_id, pf.org_id AS print_file_org_id,
                       m.org_id AS model_org_id, m.print_file_id AS model_print_file_id, pf.filaments_json,
                       pf.stored_path, pf.original_filename, pf.file_hash,
                       pf.bed_x_mm, pf.bed_y_mm, pf.compatible_api_types,
                       pf.compatibility_facts_json,
                       s.id AS education_submission_id,
                       s.org_id AS education_org_id,
                       s.cost_center_id AS education_cost_center_id,
                       s.status AS education_status,
                       s.lifecycle_revision AS education_lifecycle_revision,
                       s.approved_printer_id AS education_approved_printer_id
                FROM jobs j
                LEFT JOIN education_submissions s ON s.job_id = j.id
                JOIN models m ON j.model_id = m.id
                JOIN print_files pf ON {SELECTED_PRINT_FILE_JOIN_SQL}
                WHERE j.id = :jid
                """),
                {"jid": job_id},
            ).fetchone()
            if row:
                from core.print_file_binding import target_printer
                job = dict(row._mapping)
                job["upload_target_printer_id"] = target_printer(conn, job["resolved_print_file_id"])
                return job
        return None
    except Exception:
        log.error("[dispatch] Job configuration could not be loaded")
        return None
