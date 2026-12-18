"""Short-lived session helpers for Bambu printers.

Most of ODIN's Bambu callsites use a connect → do-a-thing → disconnect
pattern (see `MIGRATION.md` — routes_status live-status, routes_ams
poll, routes_crud test connection, routes_setup test connection,
detection_thread pause, etc.). This module provides thin helpers that
wrap V2 adapters in that pattern so migration stays mechanical.

Two helpers:

- `read_status_once(config, timeout)` — starts a V2 telemetry adapter,
  waits for the first BambuReportEvent, returns the derived
  `BambuV2StatusView` + the raw `BambuPrintSection`.
- `run_command(config, method_name, *args, **kwargs)` — starts a
  `BambuCommandAdapter`, invokes `method_name` on it, stops.

Both return False / None on connect failure (matching legacy
semantics); callers treat that as "printer unreachable".
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

from modules.printers.telemetry.bambu.adapter import (
    BambuAdapterConfig,
    BambuTelemetryAdapter,
)
from modules.printers.telemetry.bambu.project_reply import ProjectNotSent, ProjectOutcomeUnknown, ProjectRejected
from modules.printers.telemetry.bambu.commands import BambuCommandAdapter
from modules.printers.telemetry.bambu.raw import BambuPrintSection
from modules.printers.telemetry.bambu.status_view import BambuV2StatusView
from modules.printers.telemetry.events import (
    BambuInfoEvent,
    BambuReportEvent,
    ConnectionEvent,
)

logger = logging.getLogger(__name__)


@dataclass
class StatusReadResult:
    """Returned by `read_status_once`."""

    success: bool
    view: Optional[BambuV2StatusView] = None
    section: Optional[BambuPrintSection] = None
    error: Optional[str] = None
    reason: Optional[str] = None  # on failure: modules.printers.connection_reasons value
    mqtt_retained: Optional[bool] = None
    received_at: Optional[float] = None


def read_status_once(
    config: BambuAdapterConfig,
    timeout: float = 10.0,
) -> StatusReadResult:
    """Open a V2 telemetry adapter, wait for first status, close.

    `timeout` seconds to receive both CONNACK + first BambuReportEvent.
    If CONNACK arrives but no status pushes in, returns partial
    (success=True, section=None).
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        return StatusReadResult(success=False, error="Invalid status timeout")
    try:
        timeout = float(timeout)
    except (ValueError, OverflowError):
        return StatusReadResult(success=False, error="Invalid status timeout")
    if not math.isfinite(timeout) or timeout <= 0 or timeout > threading.TIMEOUT_MAX:
        return StatusReadResult(success=False, error="Invalid status timeout")
    deadline = time.monotonic() + timeout
    report: Optional[BambuReportEvent] = None
    product = None
    connected = threading.Event()
    had_report = threading.Event()
    probe = getattr(config, 'probe_model', False)
    model_ready = threading.Event() if probe else None
    named_report = False

    def emitter(item) -> None:
        nonlocal report, product, named_report
        if isinstance(item, ConnectionEvent) and item.kind == "connected":
            connected.set()
        elif probe and isinstance(item, BambuInfoEvent) and item.mqtt_retained is False:
            from modules.printers.monitors.mqtt_telemetry import ota_product_name
            product = ota_product_name(item.section.model_dump()) or product
            if product:
                model_ready.set()
        elif isinstance(item, BambuReportEvent):
            if not probe or report is None:
                report = item
            if probe and not named_report and item.mqtt_retained is False:
                from modules.printers.printer_models import BAMBU_MODEL_IDS, normalize_model_name
                model = normalize_model_name('bambu', item.section.printer_type, serial=config.serial)
                named_report = model in BAMBU_MODEL_IDS.values()
                if named_report or report.mqtt_retained is not False or (model and not report.section.printer_type):
                    report = item
                if named_report:
                    model_ready.set()
            had_report.set()

    adapter = BambuTelemetryAdapter(config, emitter=emitter)
    try:
        try:
            adapter.start()
        except Exception as exc:
            from modules.printers.connection_reasons import reason_for_exception
            return StatusReadResult(success=False, error="Unable to start printer status session",
                                    reason=reason_for_exception(exc))
        if not connected.wait(timeout=max(0.0, deadline - time.monotonic())):
            # TCP (and TLS) came up. A refused login is known; silence is not.
            from modules.printers.connection_reasons import UNKNOWN, reason_for_mqtt_refusal
            refusal = getattr(adapter, "connect_refusal", None)
            return StatusReadResult(success=False, error="timeout waiting for CONNACK",
                                    reason=reason_for_mqtt_refusal(refusal) if refusal is not None else UNKNOWN)
        # Both waits consume the same monotonic budget, including startup.
        remaining = max(0.0, deadline - time.monotonic())
        had_report.wait(timeout=remaining)
        if probe and report is not None and not model_ready.is_set() and time.monotonic() < deadline:
            adapter.request_version()
            model_ready.wait(timeout=max(0.0, deadline - time.monotonic()))
        status = adapter.status()
        received = report
        # Keep the packet at timeout, but never let a replay outrank a live product.
        section = received.section if received and received.mqtt_retained is False else None
        return StatusReadResult(
            success=True,
            view=BambuV2StatusView(status, section=section, product=product, serial=config.serial)
                 if probe else BambuV2StatusView(status),
            section=received.section if received else None,
            received_at=received.ts if received else None,
            mqtt_retained=received.mqtt_retained if received else None,
        )
    finally:
        adapter.stop()


def run_command(
    config: BambuAdapterConfig,
    method_name: str,
    *args: Any,
    connect_timeout: float = 5.0,
    before_command=None,
    **kwargs: Any,
) -> bool:
    """Open a command adapter, call `method_name(*args, **kwargs)`, close.

    Returns False on connect failure, method-not-found, or publish
    failure. Matches legacy's boolean return contract.
    """
    rack_start = method_name == 'start_print' and kwargs.get('h3c') is True
    adapter = BambuCommandAdapter(config)
    try:
        try:
            adapter.start()
        except Exception as exc:
            if rack_start:
                from modules.printers.connection_reasons import transport_error_detail
                raise ProjectNotSent(f"Could not connect to the H3C after uploading the file ({transport_error_detail(exc)}).") from None
            logger.warning("Command adapter could not start")
            return False
        # Wait briefly for CONNACK
        deadline = time.time() + connect_timeout
        while time.time() < deadline:
            if adapter.is_connected():
                break
            time.sleep(0.05)
        if not adapter.is_connected():
            if rack_start:
                code = adapter.connect_refusal
                detail = f" (MQTT CONNACK {code})" if code is not None else ""
                raise ProjectNotSent(f"Could not connect to the H3C after uploading the file{detail}.")
            logger.warning("command adapter not connected within timeout: printer=%s", config.printer_id)
            return False

        method = getattr(adapter, method_name, None)
        if method is None or not callable(method):
            logger.warning("unknown command method: %s", method_name)
            return False
        try:
            # Private dispatch proof: checked after connection, never forwarded
            # into printer parameters or acquired on the command connection.
            if before_command is not None:
                if method_name != "start_print" or not callable(before_command) or before_command() is not True:
                    return False
            return bool(method(*args, **kwargs))
        except (ProjectRejected, ProjectOutcomeUnknown):
            raise
        except Exception:
            logger.warning("Printer command outcome could not be confirmed")
            return False
    finally:
        adapter.stop()
