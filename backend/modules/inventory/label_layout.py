"""Physical dimensions and allowed content for printable spool labels."""
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from modules.inventory.filament_record import clean_optional_text

SPOOL_FIELDS = ("id", "qr_code", "color_name", "color_hex", "remaining_weight_g", "initial_weight_g",
                "storage_location", "lot_number", "vendor", "notes", "percent_remaining")
FILAMENT_FIELDS = ("brand", "name", "material", "color_hex", "diameter_mm", "article_number")
PIECE_FIELDS = ("piece.serial", "piece.index", "piece.count", "job.id", "job.name", "job.completed_at",
                "printer.name", "model.name", "product.name", "product.sku", "order.number")
TOKEN = re.compile(r"\{([a-z][a-z0-9_.]*)\}")
PAPER = {"letter": (215.9, 279.4), "a4": (210, 297)}
BUILTIN = {"small": (50.8, 25.4), "medium": (76.2, 50.8), "large": (101.6, 76.2)}

Length = Annotated[float, Field(gt=0, le=300)]
Offset = Annotated[float, Field(ge=0, le=300)]
LabelSize = Annotated[float, Field(ge=10, le=300)]


class LayoutModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class Sheet(LayoutModel):
    paper: Literal["letter", "a4"]
    rows: int = Field(ge=1, le=30)
    columns: int = Field(ge=1, le=30)
    margin_x: Offset = 0
    margin_y: Offset = 0
    gap_x: Offset = 0
    gap_y: Offset = 0


class Page(LayoutModel):
    width: LabelSize
    height: LabelSize
    sheet: Sheet | None = None

    @model_validator(mode="after")
    def fits_paper(self):
        s = self.sheet
        if s:
            width, height = PAPER[s.paper]
            if (2*s.margin_x + s.columns*self.width + (s.columns-1)*s.gap_x > width + 1e-8
                    or 2*s.margin_y + s.rows*self.height + (s.rows-1)*s.gap_y > height + 1e-8):
                raise ValueError("The labels, margins and gaps must fit on the sheet.")
        return self


class Box(LayoutModel):
    x: Offset
    y: Offset
    width: Length
    height: Length


class TextBox(Box):
    type: Literal["text"]
    template: str = Field(max_length=2000)
    font_size: float = Field(default=10, ge=4, le=144)
    bold: bool = False
    align: Literal["left", "center", "right"] = "left"

    @field_validator("template")
    @classmethod
    def check_braces(cls, value):
        literal = TOKEN.sub("", value)
        if "{" in literal or "}" in literal:
            raise ValueError("Use a field name between braces.")
        return value


class QRBox(Box):
    type: Literal["qr"]
    payload: Literal["code", "page"]


class Mark(Box):
    type: Literal["swatch", "line"]


Element = Annotated[TextBox | QRBox | Mark, Field(discriminator="type")]


class Layout(LayoutModel):
    page: Page
    elements: list[Element] = Field(max_length=20)

    @model_validator(mode="after")
    def boxes_inside_label(self):
        for box in self.elements:
            if box.x + box.width > self.page.width + 1e-8 or box.y + box.height > self.page.height + 1e-8:
                raise ValueError("Each element must fit inside the label.")
        return self

    def check_fields(self, allowed, subject="spool"):
        for box in self.elements:
            if subject == "piece" and box.type == "swatch":
                raise ValueError("Color swatches are only available on spool labels.")
            if isinstance(box, TextBox):
                for key in TOKEN.findall(box.template):
                    if key not in allowed:
                        raise ValueError(f"Unknown label field: {key}")


class DesignInput(LayoutModel):
    name: str
    spec: Layout

    @field_validator("name")
    @classmethod
    def clean_name(cls, name):
        name = clean_optional_text(name, 60, "Design name")
        if not name:
            raise ValueError("Enter a design name.")
        return name


class NewDesign(DesignInput):
    org_id: int | None


def field_names(spool_defs, filament_defs):
    return [*(f"spool.{key}" for key in SPOOL_FIELDS), *(f"filament.{key}" for key in FILAMENT_FIELDS),
            *(f"spool.custom.{key}" for key in spool_defs), *(f"filament.custom.{key}" for key in filament_defs)]


def builtin_layout(design_id, *, numbered_order=True):
    width, height = (76.2, 25.4) if design_id in ("serial", "order") else BUILTIN[design_id]
    qr = min(width * 0.46, height - 2)
    x = qr + 2
    text_width = width - x - 1

    def caption(y, template, font_size=8, bold=False, inset=0, box_height=5):
        return TextBox(type="text", x=x + inset, y=y, width=text_width - inset, height=box_height,
                       template=template, font_size=font_size, bold=bold)

    if design_id == "order":
        template = "Order {order.number}" if numbered_order else "ODIN-ORDER-{order.number}"
        return Layout(page=Page(width=width, height=height), elements=[
            QRBox(type="qr", x=1, y=1, width=qr, height=qr, payload="code"),
            caption(2, template, bold=True, box_height=height - 3),
        ])
    if design_id == "serial":
        return Layout(page=Page(width=width, height=height), elements=[
            QRBox(type="qr", x=1, y=1, width=qr, height=qr, payload="code"),
            caption(2, "{piece.serial}", bold=True, box_height=10),
            caption(13, "{product.name}"), caption(19, "{model.name}"),
        ])
    return Layout(page=Page(width=width, height=height), elements=[
        QRBox(type="qr", x=1, y=(height-qr)/2, width=qr, height=qr, payload="code"),
        Mark(type="swatch", x=x, y=1, width=4, height=4),
        caption(1, "{filament.brand} {filament.name}", bold=True, inset=5),
        caption(7, "{filament.material}"),
        caption(13, "Weight: {spool.initial_weight_g} g"),
        caption(19, "{spool.qr_code}", font_size=7),
    ])
