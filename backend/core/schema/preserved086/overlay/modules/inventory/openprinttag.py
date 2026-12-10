"""Read OpenPrintTag memory or an extracted MIME payload. All offsets are byte offsets."""
import hashlib
import math
import struct
from uuid import UUID

from core.material_identity import canonical_reported_material
from modules.inventory.filament_record import clean_optional_text

MIME = b'application/vnd.openprinttag'
NAMESPACE = UUID('31062f81-b5bd-4f86-a5f8-46367e841508')
MATERIALS = (
    'PLA PETG TPU ABS ASA PC PCTG PP PA6 PA11 PA12 PA66 CPE TPE HIPS PHA PET PEI PBT PVB '
    'PVA PEKK PEEK BVOH TPC PPS PPSU PVC PEBA PVDF PPA PCL PES PMMA POM PPE PS PSU TPI SBS '
    'OBC EVA PA612'
).split()


class TagError(ValueError):
    """A plain reason suitable for the scan response."""

    def __init__(self, reason, *, truncated=False):
        super().__init__(reason)
        self.truncated = truncated


class _Reader:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def take(self, size):
        end = self.pos + size
        if end > len(self.data):
            raise TagError('The tag data is incomplete.', truncated=True)
        result = self.data[self.pos:end]
        self.pos = end
        return result

    def uint(self, size):
        return int.from_bytes(self.take(size), 'big')

    def item(self, depth=0):
        header = self.uint(1)
        kind, info = divmod(header, 32)
        if kind == 7:
            if info in (20, 21, 22):
                return (False, True, None)[info - 20]
            if info in (25, 26, 27):
                return struct.unpack(('>e', '>f', '>d')[info - 25], self.take(1 << (info - 24)))[0]
        if kind in (6, 7) or (info > 27 and not (kind == 5 and info == 31)):
            raise TagError('The tag uses an unsupported data type.')
        size = info if info < 24 or info == 31 else self.uint(1 << (info - 24))
        if kind == 0:
            return size
        if kind == 1:
            return -1 - size
        if kind == 2:
            return self.take(size)
        if kind == 3:
            try:
                return self.take(size).decode('utf-8')
            except UnicodeDecodeError:
                raise TagError('The tag contains invalid text.') from None
        if depth >= 4:
            raise TagError('The tag has too many nested values.')
        if kind == 4:
            if size > 32:
                raise TagError('A list on the tag is too long.')
            return [self.item(depth + 1) for _ in range(size)]
        indefinite = info == 31
        if not indefinite and size > 128:
            raise TagError('A map on the tag is too large.')
        values = {}
        while indefinite or len(values) < size:
            if indefinite and self.data[self.pos:self.pos + 1] == b'\xff':
                self.pos += 1
                break
            if len(values) == 128:
                raise TagError('A map on the tag is too large.')
            key = self.item(depth + 1)
            if type(key) is not int or key in values:
                raise TagError('The tag contains an invalid or repeated field number.')
            values[key] = self.item(depth + 1)
        return values


def _ndef_payload(message):
    reader = _Reader(message)
    found = None
    while reader.pos < len(message):
        first = reader.pos == 0
        flags = reader.uint(1)
        if bool(flags & 0x80) != first or flags & 0x20:
            raise TagError('The tag contains an unsupported NFC record.')
        type_len = reader.uint(1)
        length = reader.uint(1 if flags & 0x10 else 4)
        id_len = reader.uint(1) if flags & 0x08 else 0
        record_type = reader.take(type_len)
        reader.take(id_len)
        payload = reader.take(length)
        if flags & 7 == 2 and record_type == MIME:
            if found is not None:
                raise TagError('The tag contains more than one filament record.')
            found = payload
        if bool(flags & 0x40) != (reader.pos == len(message)):
            raise TagError('The NFC message is incomplete.')
    return found


def decode(memory: bytes, uid: str) -> dict:
    if len(memory) > 8192:
        raise TagError('The tag data exceeds 8 KB.')
    reader = _Reader(memory)
    if reader.take(4)[0] != 0xE1:
        raise TagError('The tag has no supported NFC header.')
    while reader.pos < len(memory):
        kind = reader.uint(1)
        if kind == 0:
            continue
        if kind == 0xFE:
            break
        length = reader.uint(1)
        data = reader.take(reader.uint(2) if length == 255 else length)
        if kind == 3:
            payload = _ndef_payload(data)
            if payload is not None:
                return decode_payload(payload, uid)
    raise TagError('No OpenPrintTag filament record was found.')


def _read_map(data, size_error):
    reader = _Reader(data[:512])
    try:
        value = reader.item()
    except TagError as exc:
        if exc.truncated and len(data) > 512:
            raise TagError(size_error, truncated=True) from None
        raise
    if not isinstance(value, dict):
        raise TagError('A section on the tag is not a map.')
    return value, reader.pos


def _section(data):
    fields, end = _read_map(data, 'A tag section exceeds 512 bytes.')
    if any(data[end:]):
        raise TagError('A tag section contains unexpected data after its fields.')
    return fields


def decode_payload(payload: bytes, uid: str) -> dict:
    if len(payload) > 8192:
        raise TagError('The tag data exceeds 8 KB.')
    meta, meta_end = _read_map(payload, "The tag's section table is too large.")
    if any(type(meta[k]) is not int or meta[k] < 0 for k in (0, 1) if k in meta):
        raise TagError('The tag has an invalid section location.')
    main_at = meta.get(0, meta_end)
    aux_at = meta.get(2)
    if not meta_end <= main_at < len(payload) or (3 in meta and 2 not in meta):
        raise TagError('A section location is outside the available tag data.')

    def region(start, size_key, limit):
        size = meta.get(size_key, limit - start)
        if type(size) is not int or size < 0:
            raise TagError('The tag has an invalid section location.')
        if size_key in meta and size > 512:
            raise TagError('A tag section exceeds 512 bytes.')
        if not size or start + size > limit:
            raise TagError('A tag section is incomplete or overlaps another section.')
        return payload[start:start + size]

    aux = {}
    ignored = 0
    # A misplaced declared aux region cannot establish a boundary for the main map.
    if 2 in meta and (type(aux_at) is not int or not meta_end <= aux_at < len(payload)
                      or main_at <= aux_at < main_at + meta.get(1, 1)):
        if 3 not in meta:
            raise TagError('A section location is outside the available tag data.')
        aux_at = None
        ignored = 1

    main_limit = aux_at if aux_at is not None and aux_at > main_at else len(payload)
    main = _section(region(main_at, 1, main_limit))
    if aux_at is not None:
        try:
            limit = main_at if aux_at < main_at else len(payload)
            aux = _section(region(aux_at, 3, limit))
        except TagError as exc:
            # E2-2 tolerates unreadable user-writable aux contents. E2-1 still refuses
            # a cut-off transfer when an undeclared region ends in the middle of an item.
            if exc.truncated and 3 not in meta:
                raise
            ignored = 1
    return _fields(main, aux, uid, ignored)


def _derived_uuid(uid):
    try:
        raw = bytes.fromhex(uid.replace(':', '').replace('-', ''))
    except ValueError:
        raw = b''
    if len(raw) != 8 or 0xE0 not in (raw[0], raw[-1]):
        return None
    if raw[0] != 0xE0:
        raw = raw[::-1]
    # Python 3.11 uuid5 accepts text only. Hash the binary name per RFC 4122.
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 -- RFC 4122 UUIDv5 mandates SHA-1; derives a tag identifier from the NFC UID, not a signature or secret (usedforsecurity=False)
    digest = hashlib.sha1(NAMESPACE.bytes + raw, usedforsecurity=False).digest()
    return str(UUID(bytes=digest[:16], version=5))


def _fields(main, aux, uid, ignored):
    if type(main.get(8)) is not int or main[8] != 0:
        if type(main.get(8)) is int and main[8] == 1:
            raise TagError('This tag describes resin, not filament.')
        raise TagError('The tag does not identify the material as filament.')
    out = {'material_class': 0, 'material': None, 'remaining_weight_g': None}
    for key, field, limit in ((10, 'name', 63), (11, 'brand', 31), (52, 'material_abbreviation', 7)):
        if key in main:
            try:
                value = clean_optional_text(main[key], limit, field)
            except ValueError:
                value = None
            if value:
                out[field] = value
            else:
                ignored += 1
    if 0 in main and isinstance(main[0], bytes) and len(main[0]) == 16:
        out['instance_uuid'] = str(UUID(bytes=main[0]))
    else:
        ignored += int(0 in main)
        derived = _derived_uuid(uid)
        if derived is None:
            ignored += 1
        else:
            out['instance_uuid'] = derived
    if 9 in main:
        enum = main[9]
        if type(enum) is int:
            out['material_type'] = enum
            if 0 <= enum < len(MATERIALS):
                out['material'] = canonical_reported_material(MATERIALS[enum])
        else:
            ignored += 1
    for key, field in ((4, 'gtin'), (14, 'manufactured_date'), (15, 'expiration_date')):
        if key in main:
            value = main[key]
            valid = (type(value) is int and value >= 0 if key == 4
                     else type(value) in (int, float) and math.isfinite(value))
            if valid:
                out[field] = value
            else:
                ignored += 1
    for key, field, low, high in (
        (16, 'nominal_weight_g', 0, 100000), (17, 'actual_weight_g', 0, 100000),
        (18, 'empty_spool_weight_g', 0, 100000), (29, 'density_g_cm3', .1, 25),
        (30, 'diameter_mm', .5, 5), (34, 'nozzle_temp_min_c', 0, 600),
        (35, 'nozzle_temp_max_c', 0, 600), (36, 'preheat_temp_c', 0, 600),
        (37, 'bed_temp_min_c', 0, 600), (38, 'bed_temp_max_c', 0, 600),
        (41, 'chamber_temp_c', 0, 600), (57, 'drying_temp_c', 0, 600),
        (58, 'drying_hours', 0, 240 * 60),
    ):
        if key not in main:
            continue
        v = main[key]
        if type(v) not in (float, int) or not math.isfinite(v) or not low <= v <= high:
            ignored += 1
        elif field.endswith('_c'):
            if int(v) == v:
                out[field] = int(v)
            else:
                ignored += 1
        else:
            out[field] = v / 60 if key == 58 else v
    for prefix in ('bed_temp', 'nozzle_temp'):
        low, high = prefix + '_min_c', prefix + '_max_c'
        if low in out and high in out and out[low] > out[high]:
            del out[low], out[high]
            ignored += 2
    out['diameter_assumed'] = 30 not in main
    if out['diameter_assumed']:
        out['diameter_mm'] = 1.75
    full = out.get('actual_weight_g', out.get('nominal_weight_g'))
    if full is not None:
        out['net_weight_g'] = full
    if 0 in aux:
        consumed = aux[0]
        if type(consumed) in (int, float) and math.isfinite(consumed) and 0 <= consumed <= 100000 and (
            full is None or consumed <= full
        ):
            out['consumed_weight_g'] = consumed
            if full is not None:
                out['remaining_weight_g'] = full - consumed
        else:
            ignored += 1

    tags = []
    if 28 in main:
        if isinstance(main[28], list) and len(main[28]) <= 16:
            tags = [v for v in main[28] if type(v) is int]
            ignored += len(main[28]) - len(tags)
            out['tags'] = tags
            out['translucent'] = 19 in tags or 20 in tags
            out['glow'] = 24 in tags
        else:
            ignored += 1
    for flag, field, value in ((16, 'finish', 'matte'), (17, 'finish', 'silk'),
                               (23, 'pattern', 'sparkle'), (57, 'pattern', 'marble')):
        if flag in tags:
            out.setdefault(field, value)
    secondary = []
    for key in range(19, 25):
        if key not in main:
            continue
        color = main[key]
        if not isinstance(color, bytes) or len(color) not in (3, 4):
            ignored += 1
        elif key == 19:
            out['color_hex'] = color[:3].hex().upper()
        else:
            secondary.append(color[:3].hex().upper())
    if secondary and 'color_hex' in out and ((28 in tags) != (29 in tags)):
        out['multi_color_hexes'] = [out['color_hex'], *secondary]
        out['multi_color_direction'] = 'coaxial' if 29 in tags else 'longitudinal'
    else:
        ignored += len(secondary)
    out['ignored_values'] = ignored
    return out
