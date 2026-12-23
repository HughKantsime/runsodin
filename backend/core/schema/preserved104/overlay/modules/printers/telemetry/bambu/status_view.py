"""Legacy-compatible view over V2 `PrinterStatus`.

The V2 pipeline produces canonical `PrinterStatus` with 9-state enum
and typed fields. Legacy routes read from `adapters.bambu.PrinterStatus`
— a different dataclass with 6-state enum, int progress, etc.

`BambuV2StatusView` wraps V2's canonical status and exposes attributes
that match legacy's shape so the 10 migration callsites don't need to
rewrite their field accessors.
"""
from __future__ import annotations

from datetime import datetime
from core.tray_grams import receipt_time, tray_grams
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

from modules.printers.telemetry.state import PrinterState

if TYPE_CHECKING:  # pragma: no cover
    from backend.modules.printers.telemetry.state import PrinterStatus


# Map V2 canonical state → legacy state string.
# Legacy enum: idle | printing | paused | error | offline | unknown.
# V2 canonical states FINISHED/FAILED/PREPARING/DEGRADED don't exist in
# legacy — we collapse them here for compatibility. Callers that care
# about V2's extra states can read `.v2_state_raw`.
_STATE_TO_LEGACY: dict[PrinterState, str] = {
    PrinterState.IDLE: "idle",
    PrinterState.PRINTING: "printing",
    PrinterState.PREPARING: "printing",       # legacy had no PREPARING
    PrinterState.PAUSED: "paused",
    PrinterState.ERROR: "error",
    PrinterState.OFFLINE: "offline",
    PrinterState.FINISHED: "idle",            # legacy collapses (documented)
    PrinterState.FAILED: "idle",              # legacy collapses (documented)
    PrinterState.DEGRADED: "unknown",         # legacy fallback
}


@dataclass
class AMSSlotCompat:
    """Legacy AMSSlot shape. Only fields routes actually read."""
    slot_number: int
    filament_type: str = ""
    color: str = ""
    color_hex: str = ""
    # RRGGBB, or None when the report carries no colour (see ams_identity.reported_color).
    reported_color_hex: Optional[str] = None
    remaining_percent: Optional[int] = None
    rfid_tag: str = ""
    tray_uuid: str = ""
    tray_id_name: str = ""
    sub_brand: str = ""
    empty: bool = True
    exists: Optional[bool] = None
    preset: str = ""
    remain_g: Optional[int] = None
    tray_weight: Optional[int] = None
    grams_observed_at: Optional[datetime] = None


class BambuV2StatusView:
    """Read-only legacy-shaped projection of a V2 PrinterStatus.

    Usage:
        view = BambuV2StatusView(v2_status)
        view.state              # "idle" | "printing" | ... (legacy enum str)
        view.print_progress     # int 0-100
        view.bed_temp           # float
        view.ams_slots          # list[AMSSlotCompat]

    Write-backs are intentionally absent — routes that mutate status
    should migrate to the V2 source of truth, not the compatibility
    view.
    """

    def __init__(self, v2_status: "PrinterStatus", *, section=None, product=None, serial=None):
        from modules.printers.printer_models import is_p3c, bambu_model_name, BAMBU_MODEL_IDS
        self._v2 = v2_status
        self._p3c = is_p3c(dict(model=product, machine_type=getattr(section, 'printer_type', None), serial=serial))
        model = bambu_model_name(getattr(section, 'printer_type', None))
        self._model = model if model in BAMBU_MODEL_IDS.values() else product or model
        self._temperatures = None
        if self._p3c and section is not None:
            from modules.printers.monitors.mqtt_telemetry import p3c_temperatures
            self._temperatures = p3c_temperatures(section.model_dump(exclude_unset=True))

    # ---- Legacy field surface ----

    @property
    def state(self) -> str:
        return _STATE_TO_LEGACY.get(self._v2.state, "unknown")

    @property
    def print_progress(self) -> int:
        # Legacy exposed int 0-100; V2 has float | None.
        if self._v2.progress_percent is None:
            return 0
        return int(self._v2.progress_percent)

    @property
    def layer_current(self) -> int:
        return self._v2.layer_current or 0

    @property
    def layer_total(self) -> int:
        return self._v2.layer_total or 0

    @property
    def time_remaining_minutes(self) -> int:
        if self._v2.time_remaining_sec is None:
            return 0
        return self._v2.time_remaining_sec // 60

    @property
    def current_file(self) -> str:
        return self._v2.current_file or ""

    @property
    def bed_temp(self) -> float:
        return self._v2.bed_temp if self._v2.bed_temp is not None else 0.0

    @property
    def bed_target(self) -> float:
        return self._v2.bed_target if self._v2.bed_target is not None else 0.0

    @property
    def nozzle_temp(self) -> float:
        if self._temperatures:
            return self._temperatures[0]
        return self._v2.nozzle_temp if self._v2.nozzle_temp is not None else 0.0

    @property
    def nozzle_target(self) -> float:
        if self._temperatures and self._temperatures[1] is not None:
            return self._temperatures[1]
        return self._v2.nozzle_target if self._v2.nozzle_target is not None else 0.0

    @property
    def fan_speed(self) -> int:
        # V2 doesn't model fan_speed as a top-level int; legacy read
        # cooling_fan_speed (str on wire) and coerced to int. Routes
        # that need fan speed should move to reading the BambuPrintSection
        # directly. For now, return 0 to keep legacy contract.
        return 0

    @property
    def ams_slots(self) -> list[AMSSlotCompat]:
        # V2 doesn't materialize AMS slots in PrinterStatus (it's in
        # the BambuReportEvent.section). Routes that need AMS should
        # either (a) be migrated to read from the event directly, or
        # (b) use the `ams_slots_from_section` helper. Empty for now.
        return []

    @property
    def error_message(self) -> str:
        # Legacy had a single error_message string; V2 has ActiveError[].
        # Concatenate for compatibility.
        if not self._v2.active_errors:
            return ""
        return "; ".join(e.message for e in self._v2.active_errors)

    @property
    def printer_type(self) -> str:
        return 'P3C' if self._p3c else self._model or ''

    @property
    def raw_data(self) -> dict:
        # Legacy had a raw_data dict. V2 doesn't retain raw payloads at
        # the status level. Routes that depend on raw_data must migrate
        # to reading BambuPrintSection directly.
        return {}

    # ---- V2-specific passthroughs — attributes with no legacy equivalent ----

    @property
    def v2_state_raw(self) -> str:
        """The V2 canonical state string (includes FINISHED/FAILED/etc.)."""
        return self._v2.state.value

    @property
    def active_errors(self) -> tuple:
        return self._v2.active_errors

    @property
    def stage_code(self):
        return self._v2.stage_code

    @property
    def firmware_versions(self) -> tuple:
        return self._v2.firmware_versions


def ams_slots_from_section(section, *, h3c=False, layout=None, received_at=None) -> list[AMSSlotCompat]:
    """Extract legacy-shaped AMS slot list from a BambuPrintSection.

    Routes that read `.ams_slots` on the legacy status can call this
    with the latest BambuReportEvent.section.
    """
    if section is None or section.ams is None:
        return []

    slots: list[AMSSlotCompat] = []
    from modules.printers.telemetry.bambu.ams_identity import ams_trays_by_slot, tray_exists, is_rfid_tag, reported_color
    from modules.printers.telemetry.bambu.ams_identity import inventory_report
    units = [unit.model_dump(exclude_unset=True) for unit in section.ams.ams]
    from modules.printers.printer_models import RACK_LAYOUTS
    layout = RACK_LAYOUTS['H3C'] if h3c else layout
    if layout:
        units = inventory_report(units, section.ams.tray_exist_bits, layout=layout)
    for slot_number, raw_tray in ams_trays_by_slot(units, layout=layout, strict=bool(layout)):
        exists = raw_tray.get('_exists') if layout else tray_exists(section.ams.tray_exist_bits, slot_number)
        if layout and exists is not False and raw_tray.get('tray_type') is None:
            continue
        color_hex = (raw_tray.get("tray_color") or "")[:6] if raw_tray.get("tray_color") else ""
        from modules.printers.monitors.ams_inventory import remaining_percent
        remaining = remaining_percent(raw_tray.get('remain')) if is_rfid_tag(raw_tray.get('tag_uid')) or is_rfid_tag(raw_tray.get('tray_uuid')) else None
        grams, nominal = tray_grams(raw_tray) if exists is not False else (None, None)
        slots.append(AMSSlotCompat(
            slot_number=slot_number,
            filament_type=raw_tray.get("tray_type") or "",
            color=raw_tray.get("tray_color") or "",
            color_hex=color_hex,
            reported_color_hex=reported_color(raw_tray),
            remain_g=grams, tray_weight=nominal, grams_observed_at=receipt_time(received_at) if grams is not None else None,
            remaining_percent=remaining,
            rfid_tag=raw_tray.get("tag_uid") or "",
            tray_uuid=raw_tray.get("tray_uuid") or "",
            tray_id_name=raw_tray.get("tray_id_name") or "",
            sub_brand=raw_tray.get("tray_sub_brands") or "",
            exists=exists,
            preset=raw_tray.get("tray_info_idx") or "",
            empty=(not raw_tray.get("tray_type") or exists is False),
        ))
    return slots
