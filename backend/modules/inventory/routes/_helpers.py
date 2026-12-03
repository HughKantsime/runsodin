"""Shared Pydantic models and helpers for inventory routes."""

from datetime import datetime
from io import BytesIO
from modules.inventory.constants import MAX_LOW_STOCK_THRESHOLD_G
from typing import Any, Optional
import math

from fastapi import HTTPException
import qrcode
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel as PydanticBaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import null

from core.spool_purchase_validation import PurchaseInput, MAX_REVISION
from core.filament_ledger import MANUAL_NOTES_MAX
from modules.inventory.filament_record import (
    FILAMENT_RECORD_FIELDS,
    clean_multi_color_direction,
    clean_multi_color_hexes,
    clean_optional_text,
    reject_bool_number,
    validate_multi_color_pair,
    validate_temp_pair,
)
from modules.inventory.models import FilamentLibrary

import logging
log = logging.getLogger("odin.api")


# ====================================================================
# Inline Pydantic models
# ====================================================================

MAX_SPOOLMAN_ID = 2_147_483_647  # spools.spoolman_spool_id is a 32-bit INTEGER


def spool_slot_limit(printer) -> int:
    return printer.slot_count or 4


def spool_slot_error(db, printer, slot, limit, invalid_message):
    if printer.api_type == 'bambu' and 17 <= slot <= 24:
        from core.printer_display_facts import reported_ht_slots
        if slot in reported_ht_slots(db, printer.id):
            return None
        if slot <= (limit or 0) or any(row.slot_number == slot for row in printer.filament_slots):
            return f'AMS HT {slot - 16} is not reported by the printer right now.'
    if slot < 1 or slot > limit:
        return invalid_message
    return None


class SpoolCreate(PydanticBaseModel):
    purchase_evidence: Optional[PurchaseInput] = None
    pa_profile: Optional[str] = Field(default=None, max_length=50)
    low_stock_threshold_g: int = Field(default=50, ge=0, le=MAX_LOW_STOCK_THRESHOLD_G, strict=True)
    filament_id: int
    color_hex: Optional[str] = None
    color_name: Optional[str] = Field(default=None, max_length=100)

    @field_validator('color_hex')
    @classmethod
    def hex_color(cls, value):
        from modules.inventory.receiving import ReceiveRolls
        return ReceiveRolls.hex_color(value.strip() if value is not None else None)

    @field_validator('color_name')
    @classmethod
    def named_color(cls, value):
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError('Color name must not be blank')
        return value

    initial_weight_g: float = 1000.0
    spool_weight_g: float = 250.0
    price: Optional[float] = None
    purchase_date: Optional[datetime] = None
    vendor: Optional[str] = None
    lot_number: Optional[str] = None
    storage_location: Optional[str] = None
    notes: Optional[str] = None
    spoolman_spool_id: Optional[int] = Field(default=None, strict=True, ge=1, le=MAX_SPOOLMAN_ID)  # Spoolman link (usage push)
    custom_fields: Optional[dict[str, Any]] = None


class SpoolUpdate(PydanticBaseModel):
    filament_id: Optional[int] = Field(default=None, gt=0)

    color_name: Optional[str] = Field(default=None, max_length=100)
    _named_color = field_validator('color_name')(SpoolCreate.named_color.__func__)

    purchase_evidence: Optional[PurchaseInput] = None
    expected_purchase_revision: Optional[int] = Field(default=None, strict=True, ge=0, le=MAX_REVISION)

    @model_validator(mode="after")
    def purchase_operation(self):
        operation = "purchase_evidence" in self.model_fields_set
        expected = "expected_purchase_revision" in self.model_fields_set
        if operation != expected or (expected and self.expected_purchase_revision is None):
            raise ValueError("Purchase operation requires expected_purchase_revision and a full evidence object or null")
        return self

    pa_profile: Optional[str] = Field(default=None, max_length=50)
    low_stock_threshold_g: Optional[int] = Field(default=None, ge=0, le=MAX_LOW_STOCK_THRESHOLD_G, strict=True)
    remaining_weight_g: Optional[float] = None

    @field_validator('remaining_weight_g', mode='before')
    @classmethod
    def remaining_weight(cls, value):
        if value is None:
            return None
        try:
            value = float(value)
        except (ValueError, TypeError, OverflowError):
            raise HTTPException(422, 'Remaining weight must be zero or more grams.')
        if not math.isfinite(value) or value < 0:
            raise HTTPException(422, 'Remaining weight must be zero or more grams.')
        return value

    def validate_balance_edit(self, spool):
        if self.remaining_weight_g is None:
            if spool.remaining_weight_g is not None:
                raise HTTPException(422, 'A known remaining weight cannot be cleared. Enter the grams, or weigh the spool.')
        elif spool.initial_weight_g is not None and self.remaining_weight_g > spool.initial_weight_g * 1.1:
            raise HTTPException(422, 'Remaining weight cannot be more than the spool held '
                                f'when new ({spool.initial_weight_g:g} g).')

    # Empty-spool (core) weight: correctable after receiving, e.g. for refill cores.
    # Same bounds as receiving. It is never cleared: weigh needs a number.
    spool_weight_g: Optional[float] = Field(default=None, ge=0, le=10000, allow_inf_nan=False)

    @field_validator('spool_weight_g')
    @classmethod
    def core_weight_set(cls, value):
        if value is None:
            raise ValueError('Empty-spool weight cannot be cleared')
        return value
    status: Optional[str] = None
    storage_location: Optional[str] = None
    notes: Optional[str] = None
    price: Optional[float] = None
    vendor: Optional[str] = None
    lot_number: Optional[str] = None
    spoolman_spool_id: Optional[int] = Field(default=None, strict=True, ge=1, le=MAX_SPOOLMAN_ID)  # null unlinks
    custom_fields: Optional[dict[str, Any]] = None


class SpoolResponse(PydanticBaseModel):
    id: int
    filament_id: int
    qr_code: Optional[str]
    initial_weight_g: float
    remaining_weight_g: float
    spool_weight_g: float
    percent_remaining: float
    price: Optional[float]
    purchase_date: Optional[datetime]
    vendor: Optional[str]
    lot_number: Optional[str]
    status: str
    location_printer_id: Optional[int]
    location_slot: Optional[int]
    storage_location: Optional[str]
    notes: Optional[str]
    created_at: datetime
    # Include filament info
    filament_brand: Optional[str] = None
    filament_name: Optional[str] = None
    filament_material: Optional[str] = None
    filament_color_hex: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class SpoolLoadRequest(PydanticBaseModel):
    printer_id: int
    slot_number: int


class SpoolUseRequest(PydanticBaseModel):
    # Backward-compatible body shape. Either `weight_used_g` (legacy
    # frontend/portal field) or `grams` (MCP consume_spool field name)
    # may be sent; if both are present, `weight_used_g` wins. Alternatively,
    # `length_mm` converts to grams via the filament's density and diameter.
    weight_used_g: Optional[float] = None
    grams: Optional[float] = None
    length_mm: Optional[float] = None
    job_id: Optional[int] = None
    # Stored after the ledger's "manual: " prefix in spool_usage.notes (VARCHAR(255)).
    notes: Optional[str] = Field(default=None, max_length=MANUAL_NOTES_MAX)

    @field_validator("length_mm", "weight_used_g", "grams", mode="before")
    @classmethod
    def _require_json_number(cls, value, info):
        if isinstance(value, str):
            raise ValueError(f"{info.field_name} must be a number")
        return reject_bool_number(value, info.field_name)

    @property
    def resolved_grams(self) -> float:
        """Return whichever of weight_used_g / grams is set. Raises ValueError if neither."""
        if self.weight_used_g is not None:
            return float(self.weight_used_g)
        if self.grams is not None:
            return float(self.grams)
        raise ValueError("Must provide either weight_used_g, grams, or length_mm")


class SpoolWeighRequest(PydanticBaseModel):
    gross_weight_g: float  # Total weight including spool


MAX_COST_PER_GRAM = 100.0  # $/g; far above any real filament, rejects typos and overflow


class _FilamentRecordFields(PydanticBaseModel):
    # Per-material rate ($/g); null = global default. Global across orgs: superadmin-only write.
    cost_per_gram: Optional[float] = Field(default=None, ge=0, le=MAX_COST_PER_GRAM, allow_inf_nan=False)
    density_g_cm3: Optional[float] = Field(default=None, ge=0.1, le=25, allow_inf_nan=False)
    diameter_mm: Optional[float] = Field(default=None, ge=0.5, le=5, allow_inf_nan=False)
    net_weight_g: Optional[float] = Field(default=None, ge=0, le=100000, allow_inf_nan=False)
    empty_spool_weight_g: Optional[float] = Field(default=None, ge=0, le=100000, allow_inf_nan=False)
    nozzle_temp_min_c: Optional[int] = Field(default=None, ge=0, le=600)
    nozzle_temp_max_c: Optional[int] = Field(default=None, ge=0, le=600)
    bed_temp_min_c: Optional[int] = Field(default=None, ge=0, le=600)
    bed_temp_max_c: Optional[int] = Field(default=None, ge=0, le=600)
    chamber_temp_c: Optional[int] = Field(default=None, ge=0, le=600)
    drying_temp_c: Optional[int] = Field(default=None, ge=0, le=600)
    drying_hours: Optional[float] = Field(default=None, ge=0, le=240, allow_inf_nan=False)
    article_number: Optional[str] = None
    finish: Optional[str] = None
    pattern: Optional[str] = None
    translucent: Optional[bool] = None
    glow: Optional[bool] = None
    multi_color_hexes: Optional[list[str]] = None
    multi_color_direction: Optional[str] = None
    custom_fields: Optional[dict[str, Any]] = None

    @field_validator(
        "density_g_cm3", "diameter_mm", "net_weight_g", "empty_spool_weight_g",
        "nozzle_temp_min_c", "nozzle_temp_max_c", "bed_temp_min_c", "bed_temp_max_c",
        "chamber_temp_c", "drying_temp_c", "drying_hours", "cost_per_gram",
        mode="before",
    )
    @classmethod
    def _reject_bool_numbers(cls, value, info):
        return reject_bool_number(value, info.field_name)

    @field_validator("article_number", mode="before")
    @classmethod
    def _clean_article_number(cls, value):
        return clean_optional_text(value, 64, "Article number")

    @field_validator("finish", mode="before")
    @classmethod
    def _clean_finish(cls, value):
        return clean_optional_text(value, 32, "Finish")

    @field_validator("pattern", mode="before")
    @classmethod
    def _clean_pattern(cls, value):
        return clean_optional_text(value, 32, "Pattern")

    @field_validator("multi_color_hexes", mode="before")
    @classmethod
    def _clean_multi_color_hexes(cls, value):
        return clean_multi_color_hexes(value)

    @field_validator("multi_color_direction", mode="before")
    @classmethod
    def _clean_multi_color_direction(cls, value):
        return clean_multi_color_direction(value)


class FilamentCreateRequest(_FilamentRecordFields):
    brand: str
    name: str
    material: str = "PLA"
    color_hex: Optional[str] = None

    @model_validator(mode="after")
    def _validate_pairs(self):
        validate_temp_pair(self.nozzle_temp_min_c, self.nozzle_temp_max_c, "nozzle")
        validate_temp_pair(self.bed_temp_min_c, self.bed_temp_max_c, "bed")
        validate_multi_color_pair(self.multi_color_hexes, self.multi_color_direction)
        return self


def custom_filament_row(data: FilamentCreateRequest, merged_custom_fields=None):
    return FilamentLibrary(
        brand=data.brand,
        name=data.name,
        material=data.material,
        color_hex=data.color_hex,
        cost_per_gram=data.cost_per_gram,
        is_custom=True,
        **{field: getattr(data, field) for field in FILAMENT_RECORD_FIELDS},
        custom_fields=merged_custom_fields or null(),
    )


class FilamentUpdateRequest(_FilamentRecordFields):
    brand: Optional[str] = None
    name: Optional[str] = None
    material: Optional[str] = None
    color_hex: Optional[str] = None

    @model_validator(mode="after")
    def _validate_temp_pairs(self):
        validate_temp_pair(self.nozzle_temp_min_c, self.nozzle_temp_max_c, "nozzle")
        validate_temp_pair(self.bed_temp_min_c, self.bed_temp_max_c, "bed")
        return self


class ScanAssignRequest(PydanticBaseModel):
    qr_code: str
    printer_id: int
    slot: int  # 0-indexed slot/gate number


class ScanAssignResponse(PydanticBaseModel):
    success: bool
    message: str
    spool_id: Optional[int] = None
    spool_name: Optional[str] = None
    printer_name: Optional[str] = None
    slot: Optional[int] = None


# ====================================================================
# Helper
# ====================================================================

def generate_single_label(spool, width, height):
    """Generate a single label image for a spool."""
    img = Image.new('RGB', (width, height), 'white')
    draw = ImageDraw.Draw(img)

    # QR code
    qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=2)
    qr.add_data(spool.qr_code)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="black", back_color="white")

    qr_size = min(height - 20, width // 2 - 20)
    qr_img = qr_img.resize((qr_size, qr_size), Image.Resampling.LANCZOS)
    img.paste(qr_img, (10, (height - qr_size) // 2))

    # Text
    try:
        font_large = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 36)
        font_medium = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 28)
        font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 20)
    except Exception:
        font_large = font_medium = font_small = ImageFont.load_default()

    text_x = qr_size + 30
    y = 15

    brand = spool.filament.brand if spool.filament else "Unknown"
    name = spool.filament.name if spool.filament else "Unknown"
    material = spool.filament.material if spool.filament else "?"
    color_hex = spool.filament.color_hex if spool.filament else None

    # Color swatch
    if color_hex:
        hex_clean = color_hex.replace("#", "")
        try:
            rgb = tuple(int(hex_clean[i:i+2], 16) for i in (0, 2, 4))
            draw.rectangle([text_x, y, text_x + 40, y + 40], fill=rgb, outline="black")
        except Exception as e:
            log.debug(f"Failed to parse color hex '{hex_clean}': {e}")
        title_x = text_x + 50
    else:
        title_x = text_x

    draw.text((title_x, y), f"{brand} - {name}", fill="black", font=font_large)
    y += 45
    draw.text((text_x, y), f"Material: {material}", fill="black", font=font_medium)
    y += 35
    draw.text((text_x, y), f"Weight: {spool.initial_weight_g:.0f}g", fill="black", font=font_medium)
    y += 35
    draw.text((text_x, y), f"ID: {spool.qr_code}", fill="gray", font=font_small)

    draw.rectangle([0, 0, width-1, height-1], outline="black", width=2)

    return img
