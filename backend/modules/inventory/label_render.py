"""Render only typed layout primitives. The bitmap is shared by preview, PNG and PDF."""
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re
from struct import pack
from urllib.parse import quote

from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFont, PngImagePlugin
import qrcode

from core.config import settings
from modules.inventory.custom_fields import project_custom_fields
from modules.inventory.label_layout import FILAMENT_FIELDS, PAPER, SPOOL_FIELDS, TOKEN

DPI = 300
# Bound raster work across a request, including paper, labels and every element tile.
MAX_RENDER_PIXELS = 2_000_000_000
FONT_DIR = Path(__file__).resolve().parents[1] / "orders" / "fonts"


def px(mm):
    return round(mm * DPI / 25.4)


def _box_size(box):
    return (max(1, px(box.x + box.width) - px(box.x)),
            max(1, px(box.y + box.height) - px(box.y)))


def max_labels_per_request(layout):
    pixels = px(layout.page.width) * px(layout.page.height)
    for box in layout.elements:
        width, height = _box_size(box)
        pixels += width * height
    sheet = layout.page.sheet
    if sheet:
        paper_width, paper_height = PAPER[sheet.paper]
        paper_pixels = px(paper_width) * px(paper_height)
        capacity = sheet.rows * sheet.columns
        full_sheets, remaining = divmod(MAX_RENDER_PIXELS, paper_pixels + capacity * pixels)
        # Even a partly filled final sheet needs a whole sheet of paper.
        extra_labels = max(0, remaining - paper_pixels) // pixels
        return max(1, full_sheets * capacity + extra_labels)
    return max(1, MAX_RENDER_PIXELS // pixels)


@lru_cache(maxsize=32)
def _font(size, bold):
    filename = "NotoSans-Bold.ttf" if bold else "NotoSans-Regular.ttf"
    return ImageFont.truetype(str(FONT_DIR / filename), size)


def _label_text(value):
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float):
        return f"{value:.1f}".removesuffix(".0")
    if isinstance(value, list):
        return ", ".join(_label_text(item) for item in value)
    return "" if value is None else str(value)


def _values(spool, spool_defs, filament_defs):
    filament = spool.filament
    values = {f"spool.{k}": getattr(spool, k) for k in SPOOL_FIELDS}
    values.update({f"filament.{k}": getattr(filament, k, None) for k in FILAMENT_FIELDS})
    for entity, record, defs in (("spool", spool, spool_defs), ("filament", filament, filament_defs)):
        for k, v in project_custom_fields(getattr(record, "custom_fields", None), defs).items():
            values[f"{entity}.custom.{k}"] = v
    return {k: _label_text(v) for k, v in values.items()}


def _fit_line(text, font, width):
    # Limit font shaping to a prefix, even for long unbroken notes.
    lo, hi = 0, 1
    while hi < len(text) and font.getlength(text[:hi]) <= width:
        lo, hi = hi, hi * 2
    hi = min(len(text), hi)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.getlength(text[:mid]) <= width:
            lo = mid
        else:
            hi = mid - 1
    if lo < len(text):
        space = text.rfind(" ", 0, lo + 1)
        if space > 0:
            return space
    return max(1, lo)


def _draw_text(tile, box, values):
    font = _font(round(box.font_size * DPI / 72), box.bold)
    line_height = sum(font.getmetrics())
    draw = ImageDraw.Draw(tile)
    y = 0
    # One substitution pass: braces in a spool value are literal characters.
    content = TOKEN.sub(lambda match: values.get(match[1], ""), box.template)
    for paragraph in content.expandtabs(2).split("\n"):
        if not paragraph:
            y += line_height
        while paragraph:
            if y and y + line_height > tile.height:
                return
            count = _fit_line(paragraph, font, tile.width)
            line = paragraph[:count].rstrip()
            remaining = tile.width - font.getlength(line)
            x = {"left": 0, "center": remaining / 2, "right": remaining}[box.align]
            draw.text((x, y), line, font=font, fill="black", anchor="lt")
            y += line_height
            paragraph = paragraph[count:].lstrip()
        if y >= tile.height:
            break


def qr_payload(spool, mode):
    if mode == "page":
        if not settings.odin_public_url:
            raise ValueError("Set the public address before printing a spool page QR code.")
        return f"{settings.odin_public_url.rstrip('/')}/spools?highlight={spool.id}"
    if not spool.qr_code:
        raise ValueError("This spool has no ODIN code.")
    return spool.qr_code


def piece_values(record):
    fields = {"piece.serial": "serial", "piece.index": "piece_index", "piece.count": "piece_count",
              "job.id": "job_id", "job.name": "job_name", "job.completed_at": "completed_at",
              "printer.name": "printer_name", "model.name": "model_name", "product.name": "product_name",
              "product.sku": "product_sku", "order.number": "order_number"}
    return {key: _label_text(record.get(attr)) for key, attr in fields.items()}


def piece_qr_payload(serial, mode):
    if mode == "code":
        return serial
    if not settings.odin_public_url:
        raise ValueError("Set the public address before printing a piece page QR code.")
    return f"{settings.odin_public_url.rstrip('/')}/serials/{quote(serial, safe='')}"


def piece_image(layout, record):
    return draw_label(layout, piece_values(record), lambda mode: piece_qr_payload(record["serial"], mode))


def label_image(layout, spool, spool_defs, filament_defs):
    color = spool.color_hex or getattr(spool.filament, "color_hex", "") or ""
    return draw_label(layout, _values(spool, spool_defs, filament_defs), lambda mode: qr_payload(spool, mode), color)


def draw_label(layout, values, payload, color=""):
    page = layout.page
    label = Image.new("RGB", (px(page.width), px(page.height)), "white")
    for box in layout.elements:
        x, y = px(box.x), px(box.y)
        w, h = _box_size(box)
        tile = Image.new("RGBA", (w, h))
        if box.type == "text":
            _draw_text(tile, box, values)
        elif box.type == "qr":
            code = qrcode.QRCode(box_size=1, border=4)
            code.add_data(payload(box.payload))
            bitmap = code.make_image().convert("RGB")
            side = min(w, h) // bitmap.width * bitmap.width
            if side == 0:
                raise ValueError("Enlarge the QR code so it can be scanned.")
            tile.paste(bitmap.resize((side, side), Image.Resampling.NEAREST), ((w-side)//2, (h-side)//2))
        elif box.type == "swatch":
            color = color.lstrip("#")
            if re.fullmatch("[a-fA-F0-9]{6}", color):
                tile.paste("#" + color, (0, 0, w, h))
        else:
            # A line is a rule: its box filled, so it is straight and as thick as the box's short side.
            tile.paste("black", (0, 0, w, h))
        label.paste(tile, (x, y), tile)
    return label


def png(image):
    stream = BytesIO()
    image.save(stream, format="PNG", dpi=(DPI, DPI))
    return stream.getvalue()


def _multipage_png(images, count):
    # Pillow's save_all retains every uncompressed frame. A 200-label job can
    # span 200 full-size sheets; encode one page at a time and keep its pixels
    # at the original resolution. Each APNG frame is a complete printable page.
    out = BytesIO()
    out.write(b"\x89PNG\r\n\x1a\n")
    sequence = 0
    for index, image in enumerate(images):
        chunks = PngImagePlugin.getchunks(image, dpi=(DPI, DPI))
        if index == 0:
            for kind, data, _ in chunks:
                if kind == b"IDAT":
                    break
                PngImagePlugin.putchunk(out, kind, data)
            PngImagePlugin.putchunk(out, b"acTL", pack(">II", count, 1))
        control = pack(">IIIIIHHBB", sequence, *image.size, 0, 0, 1, 1, 0, 0)
        PngImagePlugin.putchunk(out, b"fcTL", control)
        sequence += 1
        for kind, data, _ in chunks:
            if kind != b"IDAT":
                continue
            if index == 0:
                PngImagePlugin.putchunk(out, kind, data)
            else:
                PngImagePlugin.putchunk(out, b"fdAT", pack(">I", sequence), data)
                sequence += 1
    PngImagePlugin.putchunk(out, b"IEND")
    return out.getvalue()


def render_pages(layout, spools, make_label, fmt, page_number):
    page = layout.page
    sheet = page.sheet
    capacity = sheet.rows * sheet.columns if sheet else 1
    count = (len(spools) + capacity - 1) // capacity
    if page_number is not None and page_number > count:
        raise ValueError("That page is outside the print selection.")
    selected = len(spools) if page_number is None else min(capacity, len(spools) - (page_number - 1) * capacity)
    limit = max_labels_per_request(layout)
    if selected > limit:
        raise ValueError(f"Print fewer labels at a time: this design allows {limit} per request.")
    indices = [page_number - 1] if page_number else range(count)
    size = PAPER[sheet.paper] if sheet else (page.width, page.height)

    def labels(index):
        for slot, spool in enumerate(spools[index*capacity:(index+1)*capacity]):
            x = sheet.margin_x + slot % sheet.columns * (page.width + sheet.gap_x) if sheet else 0
            y = sheet.margin_y + slot // sheet.columns * (page.height + sheet.gap_y) if sheet else 0
            yield x, y, make_label(spool)

    if fmt == "pdf":
        pdf = FPDF(unit="mm", format=size)
        for index in indices:
            pdf.add_page()
            for x, y, label in labels(index):
                pdf.image(label, x=x, y=y, w=page.width, h=page.height)
        return bytes(pdf.output()), count

    def page_image(index):
        if not sheet:
            return make_label(spools[index])
        canvas = Image.new("RGB", tuple(map(px, size)), "white")
        for x, y, label in labels(index):
            canvas.paste(label, (px(x), px(y)))
        return canvas

    if len(indices) == 1:
        return png(page_image(indices[0])), count
    return _multipage_png((page_image(i) for i in indices), count), count
