"""Load and search the installation's administrator-supplied SpoolmanDB catalogue."""
import fcntl
import hashlib
import json
import logging
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

import httpx
from pydantic import ConfigDict, Field, TypeAdapter
from sqlalchemy.exc import IntegrityError
from typing_extensions import TypedDict

from core.audit import log_audit
from core.itar import is_itar_mode
from core.print_upload_limits import MAX_OPEN_CATALOGUE_BYTES as MAX_BYTES
from core.webhook_utils import WebhookSSRFError, _pin_dns, _resolve_and_pin
from modules.inventory.catalogue import _unique_keys
from modules.inventory.custom_fields import load_filament_definitions_map, project_custom_fields
from modules.inventory.filament_record import (
    clean_multi_color_direction, clean_multi_color_hexes, clean_optional_text, filament_record_fields,
)
from modules.inventory.models import FilamentLibrary

URL = 'https://donkie.github.io/SpoolmanDB/filaments.json'
MAX_ENTRIES = 200_000
SIZE_MESSAGE = 'Choose a catalogue file of 16 MB or less.'


class TooLarge(ValueError):
    pass


class DownloadError(ValueError):
    pass


def _text(value, limit):
    cleaned = clean_optional_text(value, limit, 'Catalogue text')
    if not cleaned:
        raise ValueError()
    cleaned.encode('utf-8')  # JSON permits escaped lone surrogates. The database does not.
    return cleaned


def _number(value, low, high):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError()
    return value


def _temperature(value):
    number = _number(value, 0, 600)
    if int(number) != number:
        raise ValueError()
    return int(number)


def _range(value):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError()
    low, high = map(_temperature, value)
    if low > high:
        raise ValueError()
    return low, high


def _boolean(value):
    if type(value) is not bool:
        raise ValueError()
    return value


def _color(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?', value):
        raise ValueError()
    return value[:6].upper()


def _colors(value):
    if not isinstance(value, list) or not 2 <= len(value) <= 8:
        raise ValueError()
    return clean_multi_color_hexes([_color(item) for item in value])


def _reduce(row):
    if not isinstance(row, dict):
        raise ValueError()
    entry = {key: _text(row.get(key), limit) for key, limit in
             [('id', 200), ('manufacturer', 100), ('name', 200), ('material', 100)]}
    ignored = 0

    def optional(key, cleaner, *args):
        nonlocal ignored
        if row.get(key) is not None:
            try:
                cleaned = cleaner(row[key], *args)
                if cleaned is None:
                    raise ValueError()
                return cleaned
            except ValueError:
                ignored += 1
        return None

    for key, target, low, high in (
        ('density', 'density_g_cm3', 0.1, 25), ('diameter', 'diameter_mm', 0.5, 5),
        ('weight', 'net_weight_g', 0, 100000), ('spool_weight', 'empty_spool_weight_g', 0, 100000),
    ):
        entry[target] = optional(key, _number, low, high)
    for source, target in [('extruder', 'nozzle'), ('bed', 'bed')]:
        single = optional(source + '_temp', _temperature)
        low, high = optional(source + '_temp_range', _range) or (single, single)
        entry[target + '_temp_min_c'] = low
        entry[target + '_temp_max_c'] = high
    for key in ('finish', 'pattern'):
        entry[key] = optional(key, _text, 32)
    for key in ('glow', 'translucent'):
        entry[key] = optional(key, _boolean)
    colors = optional('color_hexes', _colors)
    direction = optional('multi_color_direction', clean_multi_color_direction)
    color = optional('color_hex', _color)
    if colors and (direction is None or color is None):
        color = colors[0]
    if bool(colors) != bool(direction):
        ignored += 1
        colors = direction = None
    entry.update(color_hex=color,
                 multi_color_hexes=colors, multi_color_direction=direction)
    return entry, ignored


def _invalid_constant(_):
    raise ValueError()


def parse(raw):
    if len(raw) > MAX_BYTES or raw.count(b'{') > MAX_ENTRIES or raw.count(b'[') > 1 + 4 * MAX_ENTRIES:
        raise TooLarge(SIZE_MESSAGE)
    try:
        rows = json.loads(raw, object_pairs_hook=_unique_keys, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise ValueError('Choose a valid filaments.json file.') from None
    if not isinstance(rows, list) or len(rows) > MAX_ENTRIES:
        raise ValueError('Choose a catalogue containing a list of up to 200,000 filaments.')
    entries = {}
    ignored = 0
    for row in rows:
        try:
            entry, count = _reduce(row)
        except ValueError:
            continue
        if entry['id'] not in entries:
            entries[entry['id']] = entry
            ignored += count
    if not entries:
        raise ValueError('The file contains no valid filaments.')
    counts = dict(entry_count=len(entries), dropped_count=len(rows) - len(entries), invalid_value_count=ignored)
    return list(entries.values()), counts


def fetch():
    if is_itar_mode():
        raise PermissionError('Not available in ITAR mode. Upload the file instead.')
    deadline = monotonic() + 120

    def check_deadline():
        if monotonic() >= deadline:
            raise DownloadError('The download took too long. Try again or upload the file.')

    try:
        ips, port, host, scheme = _resolve_and_pin(URL)
        if scheme != 'https':
            raise DownloadError('The download requires HTTPS.')
        with _pin_dns(host, port, ips), httpx.Client(
            trust_env=False, follow_redirects=False, timeout=httpx.Timeout(15, connect=5),
            headers={'User-Agent': 'ODIN', 'Accept-Encoding': 'identity'},
        ) as client, client.stream('GET', URL) as response:
            response.raise_for_status()
            if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                raise DownloadError('The download must be an uncompressed JSON file.')
            raw = bytearray()
            for chunk in response.iter_raw():
                check_deadline()
                if len(raw) + len(chunk) > MAX_BYTES:
                    raise TooLarge(SIZE_MESSAGE)
                raw.extend(chunk)
            check_deadline()
            return raw
    except httpx.TimeoutException:
        check_deadline()
        raise DownloadError('The download timed out. Try again or upload the file.') from None
    except (httpx.HTTPError, WebhookSSRFError):
        raise DownloadError('Could not download the catalogue from its public address. Upload the file instead.') from None


def _path():
    return Path(os.getenv('ODIN_DATA_DIR', '/data')) / 'open-filament-catalogue.json'


@contextmanager
def _writer(directory):
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def load(db, raw, source):
    entries, counts = parse(raw)
    header = dict(loaded=True, loaded_at=datetime.now(timezone.utc).isoformat(), source=source,
                  sha256=hashlib.sha256(raw).hexdigest(), **counts)
    path = _path()
    with _writer(path.parent), TemporaryDirectory(dir=path.parent) as staging:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=staging, delete=False) as f:
            json.dump({'header': header, 'entries': entries}, f, separators=(',', ':'), ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        log_audit(db, 'filament.open_catalogue_loaded', 'filament_library', None, counts)
        db.commit()
        try:
            os.replace(f.name, path)
        except OSError:
            log_audit(db, 'filament.open_catalogue_load_failed', 'filament_library', None, counts)
            db.commit()
            raise
    return header


class _StoredHeader(TypedDict):
    loaded: bool
    loaded_at: str
    source: Literal['upload', 'fetch']
    sha256: Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')]
    entry_count: Annotated[int, Field(ge=1, le=MAX_ENTRIES)]
    dropped_count: Annotated[int, Field(ge=0)]
    invalid_value_count: Annotated[int, Field(ge=0)]


class _StoredEntry(TypedDict):
    id: str
    manufacturer: str
    name: str
    material: str
    density_g_cm3: float | None
    diameter_mm: float | None
    net_weight_g: float | None
    empty_spool_weight_g: float | None
    nozzle_temp_min_c: int | None
    nozzle_temp_max_c: int | None
    bed_temp_min_c: int | None
    bed_temp_max_c: int | None
    finish: str | None
    pattern: str | None
    glow: bool | None
    translucent: bool | None
    color_hex: str | None
    multi_color_hexes: list[str] | None
    multi_color_direction: Literal['coaxial', 'longitudinal'] | None


class _StoredCatalogue(TypedDict):
    __pydantic_config__ = ConfigDict(extra='forbid', allow_inf_nan=False)
    header: _StoredHeader
    entries: list[_StoredEntry]


_stored_catalogue = TypeAdapter(_StoredCatalogue)
_logger = logging.getLogger(__name__)


@dataclass
class Index:
    header: dict
    by_id: dict
    searchable: list


_cache_key = None
_cache = Index({'loaded': False}, {}, [])
_cache_lock = Lock()


def _index():
    global _cache_key, _cache
    path = _path()

    def key(stat):
        return path, stat.st_ino, stat.st_mtime_ns, stat.st_size

    with _cache_lock:
        try:
            if key(path.stat()) != _cache_key:
                with path.open('rb') as f:
                    stamp = key(os.fstat(f.fileno()))
                    try:
                        data = _stored_catalogue.validate_json(f.read(), strict=True)
                        rows = data['entries']
                        by_id = {e['id']: e for e in rows}
                        header = data['header']
                        if not header['loaded'] or len(rows) != header['entry_count'] or len(by_id) != len(rows):
                            raise ValueError('Invalid catalogue header')
                    except ValueError:
                        _logger.warning('The stored catalogue could not be read.')
                        _cache_key, _cache = stamp, Index({'loaded': False, 'corrupt': True}, {}, [])
                        return _cache
                rows.sort(key=lambda e: (
                    e['manufacturer'].casefold(), e['name'].casefold(),
                    e['net_weight_g'] if e['net_weight_g'] is not None else float('inf'),
                    e['diameter_mm'] if e['diameter_mm'] is not None else float('inf'), e['id']))
                _cache = Index(header, by_id, [
                    (' '.join(e[k] for k in ('manufacturer', 'name', 'material')).casefold(), e)
                    for e in rows])
                _cache_key = stamp
        except FileNotFoundError:
            _cache_key, _cache = None, Index({'loaded': False}, {}, [])
        return _cache


def status():
    return _index().header


def remove(db):
    path = _path()
    with _writer(path.parent):
        log_audit(db, 'filament.open_catalogue_removed', 'filament_library')
        db.commit()
        try:
            path.unlink(missing_ok=True)
        except OSError:
            log_audit(db, 'filament.open_catalogue_remove_failed', 'filament_library')
            db.commit()
            raise


def search(q, material, limit):
    index = _index()
    terms = q.casefold().split()
    material = material.strip().casefold()
    matches = (entry for text, entry in index.searchable
               if (not material or entry['material'].casefold() == material) and all(term in text for term in terms))
    return {'loaded': index.header['loaded'], 'entries': list(islice(matches, limit))}


def add(db, external_id):
    try:
        external_id = _text(external_id, 200)
    except ValueError:
        raise LookupError('Choose a valid catalogue filament.') from None
    query = db.query(FilamentLibrary).filter_by(external_id=external_id)
    row = query.one_or_none()
    existing = row is not None
    if not existing:
        entry = _index().by_id.get(external_id)
        if entry is None:
            raise LookupError('This filament is no longer in the catalogue. Search again.')
        fields = {k: v for k, v in entry.items() if k not in ('manufacturer', 'id')}
        row = FilamentLibrary(external_id=external_id, brand=entry['manufacturer'], is_custom=True, **fields)
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            row = query.one_or_none()
            if row is None:
                raise
            existing = True
    defs_by_key = load_filament_definitions_map(db)
    return dict(id=row.id, existing=existing, external_id=row.external_id, brand=row.brand, name=row.name,
                material=row.material, color_hex=row.color_hex, cost_per_gram=row.cost_per_gram,
                **filament_record_fields(row),
                custom_fields=project_custom_fields(row.custom_fields, defs_by_key))
