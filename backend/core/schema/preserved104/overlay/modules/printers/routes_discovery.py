"""Printer network discovery routes (Klipper/Moonraker via mDNS)."""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from core import crypto
from core.license_lock import require_hardware
from core.db import get_db
from core.dependencies import log_audit
from core.rate_limit import limiter
from core.rbac import require_action, require_org_write, require_role
from core.webhook_utils import DeviceDestinationBlocked
from modules.printers import moonraker_discovery
from modules.printers.adapters.moonraker import MoonrakerPrinter
from modules.printers.camera_urls import encode_validated_camera_url, sanitize_camera_url
from modules.printers.models import Printer
from modules.printers.moonraker_webcam import WebcamResult, moonraker_endpoint
from modules.printers.route_utils import sync_go2rtc_config

log = logging.getLogger("odin.api")
router = APIRouter()


@router.post("/printers/discover/moonraker", tags=["Printers"])
@limiter.limit("10/minute")
def discover_moonraker_printers(
    request: Request,
    current_user: dict = Depends(require_action("printers.add", scope="write:printers")),
    # Admin only, whatever the permissions matrix grants for printers.add: a scan makes the
    # server talk to hosts on the local network.
    _admin: dict = Depends(require_role("admin", scope="write:printers")),
    db: Session = Depends(get_db),
):
    """Find Klipper printers announcing _moonraker._tcp on the local network.

    Returns candidates that pass the device destination policy and are on the local
    network, marking hosts that are already printers. Without multicast access it
    returns an empty list and a plain reason, not an error. Sends no credentials.
    """
    result = moonraker_discovery.discover(db, current_user)
    log_audit(db, "printer.discovery", "printer", None, {
        "type": "moonraker",
        "offered": len(result["printers"]),
        "filtered_out": result["filtered_out"],
        "empty_reason": bool(result["reason"]),
    })
    db.commit()
    return {"printers": result["printers"], "reason": result["reason"]}


@router.post("/printers/{printer_id}/camera/rediscover", tags=["Printers"])
@limiter.limit("10/minute")
def rediscover_camera(
    request: Request,
    printer_id: int,
    current_user: dict = Depends(require_action("printers.edit", scope="write:printers")),
    db: Session = Depends(get_db),
):
    printer = db.get(Printer, printer_id)
    if not printer:
        raise HTTPException(404, "Printer not found")
    require_org_write(current_user, printer.org_id, "printer")
    require_hardware(db, printer_id)
    if printer.api_type != "moonraker":
        raise HTTPException(400, "Find camera again is available for Klipper printers.")
    try:
        host, port = moonraker_endpoint(printer.api_host)
        result = MoonrakerPrinter(host, port, crypto.decrypt(printer.api_key)).discover_webcam()
    except DeviceDestinationBlocked:
        result = WebcamResult(reason="blocked_by_policy")
    if result.stream:
        # The lookup can outlast a concurrent printer edit. Bind the write to the
        # configuration and organization that authorized this request.
        updated = db.query(Printer).filter_by(
            id=printer_id, api_type="moonraker", api_host=printer.api_host, org_id=printer.org_id,
            camera_url=printer.camera_url, camera_enabled=printer.camera_enabled,
        ).update({
            Printer.camera_url: encode_validated_camera_url(result.stream, encrypt_all=True),
            Printer.camera_enabled: True,
        }, synchronize_session=False)
        if not updated:
            raise HTTPException(409, "The printer changed during the search. Try again.")
    enabled = bool(result.stream or printer.camera_enabled)
    log_audit(db, "printer.camera_rediscovered", "printer", printer_id, {"reason": result.reason or "found"})
    db.commit()
    if result.stream:
        sync_go2rtc_config(db)
    return {"found": bool(result.stream), "camera_url": sanitize_camera_url(result.stream) or None,
            "camera_enabled": enabled,
            "reason": result.reason,
            **({"pickup_reason": result.pickup_reason} if result.pickup_reason else {}),
            **({"host": result.refused_host} if result.refused_host else {})}
