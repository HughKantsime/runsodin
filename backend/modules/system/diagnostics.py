# modules/system/diagnostics.py — Admin-only diagnostics endpoint
#
# Returns a comprehensive JSON bundle for troubleshooting.
# Every section is wrapped in try/except so a failure in one section
# never crashes the endpoint.

import logging
import os
import platform
import re
import time
from pathlib import Path

from fastapi import Request, APIRouter, Depends, HTTPException
from core.db import get_db
from sqlalchemy.orm import Session
from sqlalchemy import inspect, text

from core.rbac import require_role

log = logging.getLogger("odin.api")

router = APIRouter(tags=["System"])

_PROCESS_START = time.time()

_VERSION_FILE = Path(__file__).parent.parent.parent.parent / "VERSION"


def _read_version() -> str:
    try:
        if _VERSION_FILE.exists():
            return _VERSION_FILE.read_text().strip()
    except Exception:
        pass
    return "unknown"


def _read_tail(filepath: str, max_lines: int) -> list[str] | str:
    """Read last N lines from a file. Return 'not found' if file doesn't exist."""
    p = Path(filepath)
    if not p.exists():
        return "not found"
    try:
        with p.open("rb") as stream:
            offset = max(0, p.stat().st_size - 65536)
            stream.seek(offset)
            lines = stream.read(65536).decode(errors="replace").splitlines()
            if offset:
                lines = lines[1:]  # discard a partial line whose secret label may be missing
        return lines[-max_lines:]
    except Exception as e:
        return f"error: {e}"


def _system_info() -> dict:
    """Memory and disk info without psutil."""
    info = {}

    # Memory via /proc/meminfo (Linux only)
    try:
        meminfo_path = Path("/proc/meminfo")
        if meminfo_path.exists():
            content = meminfo_path.read_text()
            mem = {}
            for line in content.splitlines():
                parts = line.split(":")
                if len(parts) == 2:
                    key = parts[0].strip()
                    val = parts[1].strip().split()[0]  # value in kB
                    if key in ("MemTotal", "MemAvailable", "MemFree"):
                        mem[key.lower()] = int(val) * 1024  # convert to bytes
            info["memory"] = mem
        else:
            info["memory"] = "not available"
    except Exception as e:
        info["memory"] = f"error: {e}"

    # Disk via os.statvfs
    try:
        from modules.system.disk_space_alerts import data_directory
        st = os.statvfs(data_directory())
        info["disk"] = {
            "total_bytes": st.f_frsize * st.f_blocks,
            "free_bytes": st.f_frsize * st.f_bavail,
            "used_bytes": st.f_frsize * (st.f_blocks - st.f_bavail),
        }
    except Exception:
        try:
            st = os.statvfs("/")
            info["disk"] = {
                "total_bytes": st.f_frsize * st.f_blocks,
                "free_bytes": st.f_frsize * st.f_bavail,
                "used_bytes": st.f_frsize * (st.f_blocks - st.f_bavail),
            }
        except Exception as e:
            info["disk"] = f"error: {e}"

    return info


def _printer_stats() -> dict:
    """Total printer count and count by api_type (protocol)."""
    from core.db import SessionLocal
    try:
        db = SessionLocal()
        try:
            total = db.execute(text("SELECT COUNT(*) FROM printers")).scalar()
            rows = db.execute(
                text("SELECT api_type, COUNT(*) as cnt FROM printers GROUP BY api_type")
            ).fetchall()
            by_protocol = {row[0]: row[1] for row in rows}
            return {"total": total, "by_protocol": by_protocol}
        finally:
            db.close()
    except Exception as e:
        return {"error": str(e)}


def _module_ids() -> list[str] | dict:
    """List registered module IDs from the registry."""
    try:
        from core.registry import registry
        return list(registry.providers.keys())
    except Exception as e:
        return {"error": str(e)}


def _supervisor_status() -> dict | str:
    """Parse supervisord.log for process states."""
    log_path = "/data/supervisord.log"
    raw = _read_tail(log_path, 50)
    if isinstance(raw, str):
        return raw  # "not found" or "error: ..."

    states = {}
    # Match lines like: INFO exited: process_name (exit status 0; expected)
    # or: INFO success: process_name entered RUNNING state
    # or: INFO spawned: 'process_name' with pid 123
    for line in raw:
        # RUNNING
        m = re.search(r"entered RUNNING state.*?(\S+)", line)
        if m:
            # Extract process name from earlier in line
            pm = re.search(r"success:\s+(\S+)", line)
            if pm:
                states[pm.group(1)] = "RUNNING"
            continue
        # STOPPED / FATAL
        for state in ("STOPPED", "FATAL"):
            if state in line:
                pm = re.search(r"(?:exited|stopped|fatal):\s+(\S+)", line)
                if pm:
                    states[pm.group(1)] = state

    return {"processes": states, "raw_lines": len(raw)}


def _license_tier() -> str | dict:
    """Return tier name only — no key or payload."""
    try:
        from license_manager import get_license
        info = get_license()
        return info.tier
    except Exception as e:
        return {"error": str(e)}


def _database_info() -> dict:
    """Table row counts, DB file size, WAL size."""
    from core.db import SessionLocal
    try:
        db = SessionLocal()
        try:
            # Get all table names
            tables_raw = sorted(inspect(db.bind).get_table_names())
            table_counts = {}
            for tbl in tables_raw:
                try:
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", tbl):
                        raise ValueError("unexpected database identifier")
                    count = db.execute(text(f'SELECT COUNT(*) FROM "{tbl}"')).scalar()  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- identifier originates from SQLAlchemy inspector and is allowlist-validated
                    table_counts[tbl] = count
                except Exception:
                    table_counts[tbl] = "error"

            result = {"tables": table_counts}

            # DB file size
            db_path = Path("/data/odin.db")
            if db_path.exists():
                result["db_size_bytes"] = db_path.stat().st_size
            else:
                result["db_size_bytes"] = "not found"

            # WAL size
            wal_path = Path("/data/odin.db-wal")
            if wal_path.exists():
                result["wal_size_bytes"] = wal_path.stat().st_size
            else:
                result["wal_size_bytes"] = "not found"

            return result
        finally:
            db.close()
    except Exception as e:
        return {"error": str(e)}


def _spoolman_link_conflicts(current_user: dict) -> list | dict:
    """Spoolman spools linked to more than one ODIN spool (1.9.x data); reported, never rewritten.
    Org admins see other orgs' spools masked, as in the 409 and the conflicts endpoint."""
    from core.db import SessionLocal
    from modules.inventory.services import visible_spoolman_link_conflicts
    try:
        db = SessionLocal()
        try:
            return visible_spoolman_link_conflicts(db, current_user)
        finally:
            db.close()
    except Exception as e:
        return {"error": str(e)}


LOGS_SUPERADMIN_ONLY = {"restricted": "Install-wide logs are available to the superadmin only"}
LOGS_INTERACTIVE_ONLY = {"restricted": "Install-wide logs need an interactive superadmin session (not an API token)"}


async def get_diagnostics(current_user: dict = Depends(require_role("admin")),
                          db: Session = Depends(get_db), acknowledge_controlled: bool = False,
                          *, request: Request | None = None):
    """Admin-only diagnostics bundle for troubleshooting."""
    from modules.system.sanitize import sanitize_log_lines, sanitize_structure
    from core.error_buffer import error_buffer

    result = {}
    if request is not None and "odin.private.in_flight" in request.scope:
        result["api_in_flight"] = request.scope["odin.private.in_flight"]()

    # Staged PostgreSQL restores refused at startup (database unchanged).
    try:
        from modules.system.postgres_backup_service import quarantined_restores
        result["restore_quarantine"] = quarantined_restores()
    except Exception as e:
        result["restore_quarantine"] = {"error": str(e)}

    # Version
    try:
        result["odin_version"] = _read_version()
    except Exception as e:
        result["odin_version"] = {"error": str(e)}

    # Python / platform
    try:
        import sys
        result["python_version"] = sys.version
        result["platform"] = platform.platform()
        result["architecture"] = platform.machine()
    except Exception as e:
        result["python_info"] = {"error": str(e)}

    # Docker detection
    try:
        result["docker"] = (
            Path("/.dockerenv").exists()
            or os.environ.get("DOCKER") == "1"
        )
    except Exception as e:
        result["docker"] = {"error": str(e)}

    # Uptime
    try:
        result["uptime_seconds"] = round(time.time() - _PROCESS_START, 1)
    except Exception as e:
        result["uptime_seconds"] = {"error": str(e)}

    # Install-wide log lines and the error buffer carry every tenant's activity:
    # superadmin only. Org admins get the rest of the bundle.
    from core.rbac import is_interactive_session
    superadmin = current_user.get("role") == "admin" and not current_user.get("group_id")
    omission = None
    if superadmin and is_interactive_session(current_user):
        from core.controlled_logs import check_log_access
        try:
            check_log_access(db, current_user, acknowledge_controlled)
        except HTTPException as exc:
            omission = exc.detail
    if omission:
        result['recent_logs'] = result['error_buffer'] = {'omitted': omission}
    elif not superadmin:
        result["recent_logs"] = result["error_buffer"] = LOGS_SUPERADMIN_ONLY
    elif not is_interactive_session(current_user):
        # Tokens (scoped or the legacy global key) never read log content.
        result["recent_logs"] = result["error_buffer"] = LOGS_INTERACTIVE_ONLY
    else:
        # Recent logs (sanitized)
        try:
            raw_logs = _read_tail("/data/backend.log", 100)
            if isinstance(raw_logs, list):
                result["recent_logs"] = sanitize_log_lines(raw_logs)
            else:
                result["recent_logs"] = raw_logs  # "not found"
        except Exception as e:
            result["recent_logs"] = {"error": str(e)}

        # Error buffer
        try:
            result["error_buffer"] = sanitize_structure(error_buffer.entries())
        except Exception as e:
            result["error_buffer"] = {"error": str(e)}

    # System resources
    try:
        result["system"] = _system_info()
    except Exception as e:
        result["system"] = {"error": str(e)}

    # Printers
    try:
        result["printers"] = _printer_stats()
    except Exception as e:
        result["printers"] = {"error": str(e)}

    # Modules
    try:
        result["modules"] = _module_ids()
    except Exception as e:
        result["modules"] = {"error": str(e)}

    # Supervisor
    try:
        result["supervisor"] = _supervisor_status()
    except Exception as e:
        result["supervisor"] = {"error": str(e)}

    # License tier (name only)
    try:
        result["license_tier"] = _license_tier()
    except Exception as e:
        result["license_tier"] = {"error": str(e)}

    # Database
    try:
        result["database"] = _database_info()
    except Exception as e:
        result["database"] = {"error": str(e)}

    result["spoolman_link_conflicts"] = _spoolman_link_conflicts(current_user)

    result = sanitize_structure(result)
    # The monitor projects numeric observations and validates firmware before storage.
    # The generic log scrubber would remove four-component firmware versions as IPs.
    from modules.printers.services import cc2_diagnostics
    try:
        result["elegoo_cc2"] = cc2_diagnostics(db, current_user)
    except Exception:
        result["elegoo_cc2"] = {"error": "Printer diagnostics unavailable"}
    return result


@router.get('/system/diagnostics')
async def legacy_diagnostics(request: Request, current_user: dict = Depends(require_role('admin')),
                             db: Session = Depends(get_db)):
    result = await get_diagnostics(current_user, db, request=request)
    from core.controlled_parts import any_marks
    if any_marks(db):
        result['recent_logs'] = result['error_buffer'] = {'omitted': {
            'code': 'controlled_part_acknowledgement_required',
            'message': 'Use POST /api/system/diagnostics with X-ODIN-Controlled-Ack: true'}}
    return result


@router.post('/system/diagnostics')
async def post_diagnostics(request: Request, current_user: dict = Depends(require_role('admin', scope='read')),
                           db: Session = Depends(get_db)):
    from core.controlled_logs import request_ack
    return await get_diagnostics(current_user, db, request_ack(request), request=request)
