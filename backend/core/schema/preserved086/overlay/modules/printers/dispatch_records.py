"""Read-only dispatch job and printer snapshots."""
import json
import logging
from contextlib import nullcontext
from typing import Optional
from modules.printers.dispatch_loading import _get_next_scheduled_job, _load_job  # compatibility exports

log = logging.getLogger("odin.dispatch")


def _get_printer_info(printer_id: int, *, connection=None) -> Optional[dict]:
    """Load printer credentials and api_type from DB.

    Returns a dict with keys: api_type, ip, port, and type-specific creds.
    Returns None if the printer can't be loaded.
    """
    import core.crypto as crypto
    from core.db import engine
    from sqlalchemy import text

    try:
        with (nullcontext(connection) if connection is not None else engine.connect()) as conn:
            row = conn.execute(
                text(
                    "SELECT api_type, api_host, api_key, bed_x_mm, bed_y_mm, "
                    "nozzle_diameter, machine_type, model, name, org_id, is_active, shared, "
                    "plug_type,plug_host,plug_entity_id,plug_auth_token,plug_auto_on "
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
    except Exception as e:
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
        if value is None:flags[name]=False
        elif type(value) is bool:flags[name]=value
        elif type(value) is int and value in (0,1):flags[name]=bool(value)
        else:
            log.warning('Printer permission flags could not be verified')
            return None
    api_type = (r["api_type"] or "").lower()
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

    info = {
        "api_type": api_type,
        "ip": host,
        "port": port,
        "bed_x_mm": r["bed_x_mm"],
        "bed_y_mm": r["bed_y_mm"],
        "nozzle_diameter": r["nozzle_diameter"],
        "machine_type": r["machine_type"],
        "model": r["model"],
        "name": r["name"],
        "org_id": r["org_id"],
        "is_active": flags["is_active"],
        "shared": flags["shared"],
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
        except Exception as e:
            log.error("[dispatch] Printer credentials could not be decoded")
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
