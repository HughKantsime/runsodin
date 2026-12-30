"""Per-plate derived data of a sliced 3MF, cached on disk by the file's SHA-256.

This is derived data, re-creatable from the stored file, so it is a file cache, not a table:

    <cache_root>/<hash[:2]>/<hash>/facts.json
    <cache_root>/<hash[:2]>/<hash>/footprints.json  (independently versioned build-item boxes)
    <cache_root>/<hash[:2]>/<hash>/objects.json     (independently versioned Bambu object lists)
    <cache_root>/<hash[:2]>/<hash>/plate_<N>.png | plate_<N>.jpg
    <cache_root>/<hash[:2]>/<hash>/unavailable.json   (deterministic parse refusal; stops re-parsing)

``cache_root`` is PLATE_CACHE_ROOT, else ``plate_cache`` beside the print-file storage root
(PRINT_FILE_STORAGE_ROOT, default /data/print_files, so /data/plate_cache). Paths are built only from
a validated 64-hex hash and an int plate number; writes are temp file + os.replace; directories are
0700 and files 0600. Nothing here authorizes anyone: callers reach it only after
core.model_preview_access.accessible_preview_file (or an equivalent proof) for a row that still has
its blob, so a cached image is never reachable by hash alone.
"""
import base64
import json
import logging
import math
import os
import re
import stat
import tempfile
from collections import namedtuple
from pathlib import Path

from core.thumbnail_check import MAX_THUMBNAIL_BYTES, thumbnail_kind
from modules.models_library.threemf_parser import MAX_FACT_PLATES, MAX_TOTAL_THUMBNAIL_BYTES

log = logging.getLogger("odin.api")

FACTS_VERSION = 1
GCODE_FACTS_VERSION = 2  # Earlier G-code entries lack time and layer height. Keep 3MF caches valid.
FACTS_EXTENSIONS = frozenset({".3mf", ".gcode", ".bgcode"})
MAX_PLATE_NUMBER = 9999
MAX_FACTS_BYTES = 2**20
_HASH = re.compile(r"[0-9a-f]{64}")
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?")
_EXTENSIONS = {"png": "png", "jpeg": "jpg"}
_MEDIA_TYPES = {"png": "image/png", "jpeg": "image/jpeg"}
_REFUSALS = frozenset({"bad_zip", "too_large", "too_many_members"})   # deterministic: never worth retrying
_PLATE_KEYS = {"index", "filaments", "print_time_seconds", "weight_grams", "layer_height", "warnings", "thumbnail_b64"}

CachedImage = namedtuple("CachedImage", "content media_type")
MAX_BACKGROUND_BUILDS = 2
_BUILDING: set = set()
_BUILD_LOCK = __import__("threading").Lock()


# --------------------------------------------------------------------------- paths

def cache_root() -> Path:
    configured = os.environ.get("PLATE_CACHE_ROOT")
    if configured:
        root = Path(configured)
    else:
        storage = Path(os.environ.get("PRINT_FILE_STORAGE_ROOT") or "/data/print_files")
        # Beside the upload storage; inside it when that storage is itself a volume root
        # (its parent would be outside the persistent volume).
        root = (storage / ".plate_cache") if storage.parent == storage.parent.parent else storage.parent / "plate_cache"
    if not root.is_absolute():
        raise ValueError("plate cache root must be an absolute path")
    return root


def _valid_hash(file_hash) -> bool:
    return type(file_hash) is str and _HASH.fullmatch(file_hash) is not None


def entry_dir(file_hash) -> Path:
    if not _valid_hash(file_hash):
        raise ValueError("invalid file hash")
    return cache_root() / file_hash[:2] / file_hash


def _plate_number(number) -> int:
    if type(number) is not int or not 1 <= number <= MAX_PLATE_NUMBER:
        raise ValueError("invalid plate number")
    return number


def _prepare_directory(directory: Path) -> None:
    """root/prefix/entry as real directories, mode 0700 (a symlink or file in the way is refused)."""
    root = cache_root()
    os.makedirs(root.parent, exist_ok=True)
    for path in (root, directory.parent, directory):
        try:
            os.mkdir(path, 0o700)
            # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- a directory: 0700 is owner-only, and the owner needs the search bit to reach the 0600 files inside
            os.chmod(path, 0o700)
        except FileExistsError:
            pass
        if not stat.S_ISDIR(os.lstat(path).st_mode):
            raise OSError("plate cache path is not a directory")


def _atomic_write(directory: Path, name: str, content: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".tmp-")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, directory / name)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _read_regular(path: Path, limit: int):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = None
            data = handle.read(limit + 1)
        return data if len(data) <= limit else None
    except OSError:
        return None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _sniff(content: bytes):
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if content.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    return None


# --------------------------------------------------------------------------- wire validation

def _text_ok(value, limit=128):
    return value is None or (type(value) is str and len(value) <= limit)


def _number_ok(value, high):
    return value is None or (type(value) in (int, float) and math.isfinite(value) and 0 <= value <= high)


def _filament_ok(item):
    return (type(item) is dict and set(item) == {"slot", "type", "color", "grams"}
            and type(item["slot"]) is int and 0 <= item["slot"] <= 1024
            and type(item["type"]) is str and len(item["type"]) <= 128
            and (item["color"] is None or (type(item["color"]) is str and bool(_COLOR.fullmatch(item["color"]))))
            and _number_ok(item["grams"], 1e7))


def _warning_ok(item):
    return type(item) is dict and set(item) == {"message", "level", "code"} and all(_text_ok(v) for v in item.values())


def validate_wire(parsed):
    """Schema-check the child's frame. Returns (status, facts).

    ('ok', facts) with every thumbnail decoded and re-validated as (kind, bytes); a deterministic
    refusal status with None; anything else ('failed', None). The child is resource-bounded, not
    trusted, so nothing it sends reaches disk unchecked."""
    if type(parsed) is not dict:
        return "failed", None
    status = parsed.get("status")
    if status != "ok":
        return (status, None) if status in _REFUSALS and set(parsed) == {"status"} else ("failed", None)
    if set(parsed) != {"status", "slicer", "plates"}:
        return "failed", None
    slicer, plates = parsed["slicer"], parsed["plates"]
    if slicer is not None and not (type(slicer) is dict and set(slicer) == {"name", "version"}
                                   and all(_text_ok(v) for v in slicer.values())):
        return "failed", None
    if type(plates) is not list or len(plates) > MAX_FACT_PLATES:
        return "failed", None
    checked, total, previous = [], 0, 0
    for plate in plates:
        if type(plate) is not dict or set(plate) != _PLATE_KEYS:
            return "failed", None
        index = plate["index"]
        if type(index) is not int or not previous < index <= MAX_PLATE_NUMBER:
            return "failed", None
        previous = index
        seconds = plate["print_time_seconds"]
        if not (seconds is None or (type(seconds) is int and 0 <= seconds <= 10**8)):
            return "failed", None
        filaments, warnings = plate["filaments"], plate["warnings"]
        if (type(filaments) is not list or len(filaments) > 64 or not all(_filament_ok(f) for f in filaments)
                or not _number_ok(plate["weight_grams"], 1e7) or not _number_ok(plate["layer_height"], 100)
                or not (warnings is None or (type(warnings) is list and len(warnings) <= 32
                                             and all(_warning_ok(w) for w in warnings)))):
            return "failed", None
        encoded, thumbnail = plate["thumbnail_b64"], None
        if encoded is not None:
            if type(encoded) is not str or len(encoded) > 4 * ((MAX_THUMBNAIL_BYTES + 2) // 3):
                return "failed", None
            try:
                content = base64.b64decode(encoded, validate=True)
            except ValueError:
                return "failed", None
            kind = thumbnail_kind(content)
            total += len(content)
            if kind is None or total > MAX_TOTAL_THUMBNAIL_BYTES:
                return "failed", None
            thumbnail = (kind, content)
        checked.append({**{k: v for k, v in plate.items() if k != "thumbnail_b64"}, "thumbnail": thumbnail})
    return "ok", {"slicer": slicer, "plates": checked}


# --------------------------------------------------------------------------- store / read

def _valid_facts(document, file_hash) -> bool:
    if (type(document) is not dict or type(document.get("version")) is not int
            or document["version"] not in (FACTS_VERSION, GCODE_FACTS_VERSION)):
        return False
    if document.get("file_hash") != file_hash:
        return False
    plates = document.get("plates")
    return (type(plates) is list and len(plates) <= MAX_FACT_PLATES and document.get("plate_count") == len(plates)
            and all(type(p) is dict and type(p.get("index")) is int and type(p.get("has_thumbnail")) is bool
                    for p in plates))


def store(file_hash, facts: dict, *, version=FACTS_VERSION) -> dict:
    """Write validated facts (the second item of validate_wire). Thumbnails first, facts.json last,
    so a readable facts.json always has its images. Raises ValueError (bad hash/plate) or OSError."""
    directory = entry_dir(file_hash)
    for plate in facts["plates"]:
        _plate_number(plate["index"])
    _prepare_directory(directory)
    plates = []
    for plate in facts["plates"]:
        number, thumbnail = plate["index"], plate["thumbnail"]
        if thumbnail is not None:
            kind, content = thumbnail
            _atomic_write(directory, f"plate_{number}.{_EXTENSIONS[kind]}", content)
        plates.append({"index": number, "has_thumbnail": thumbnail is not None, "filaments": plate["filaments"],
                       "print_time_seconds": plate["print_time_seconds"], "weight_grams": plate["weight_grams"],
                       "layer_height": plate["layer_height"], "warnings": plate["warnings"]})
    document = {"status": "available" if plates else "not_available", "reason": None if plates else "not_sliced",
                "version": version, "file_hash": file_hash, "slicer": facts["slicer"],
                "plate_count": len(plates), "plates": plates}
    encoded = json.dumps(document, sort_keys=True, allow_nan=False).encode()
    if len(encoded) > MAX_FACTS_BYTES:
        # Could never be read back: record it as unavailable rather than re-parse on every request.
        mark_unavailable(file_hash, "facts_too_large")
        return None
    _atomic_write(directory, "facts.json", encoded)
    try:
        os.unlink(directory / "unavailable.json")
    except OSError:
        pass
    return document


def mark_unavailable(file_hash, reason: str) -> None:
    directory = entry_dir(file_hash)
    _prepare_directory(directory)
    version = GCODE_FACTS_VERSION if reason == "no_slicer_facts" else FACTS_VERSION
    _atomic_write(directory, "unavailable.json", json.dumps({"version": version, "status": "not_available", "reason": reason}).encode())


UNAVAILABLE_RETRY_SECONDS = 7 * 86400  # a refused file is looked at again after a week (limits change)
FAILED_RETRY_SECONDS = 3600            # a failed parse (which can be a crash or timeout) after an hour


def unavailable_reason(file_hash):
    import time
    try:
        marker = entry_dir(file_hash) / "unavailable.json"
        raw = _read_regular(marker, 4096)
        if raw is None:
            return None
        try:
            marker_data = json.loads(raw)
            reason = marker_data.get("reason")
            if reason == "no_slicer_facts" and marker_data.get("version") != GCODE_FACTS_VERSION:
                return None
        except (ValueError, AttributeError):
            reason = None
        wait = FAILED_RETRY_SECONDS if reason in ("failed", "invalid") else UNAVAILABLE_RETRY_SECONDS
        return (reason or "invalid") if time.time() - marker.stat().st_mtime < wait else None
    except (ValueError, OSError):
        return None


def has_cached_result(file_hash) -> bool:
    """Backfill only missing entries; inspect metadata without loading every document."""
    if not _valid_hash(file_hash):
        return False
    return (entry_dir(file_hash) / "facts.json").is_file() or is_unavailable(file_hash)


def is_unavailable(file_hash) -> bool:
    return unavailable_reason(file_hash) is not None


def read_facts(file_hash):
    """The cached facts document, or None (absent, corrupt, wrong hash or version: treated as absent)."""
    try:
        directory = entry_dir(file_hash)
    except ValueError:
        return None
    data = _read_regular(directory / "facts.json", MAX_FACTS_BYTES)
    if data is None:
        return None
    try:
        document = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return document if _valid_facts(document, file_hash) else None


def read_thumbnail(file_hash, plate):
    """CachedImage for one plate, or None. Only plates the facts say have a thumbnail."""
    try:
        directory = entry_dir(file_hash)
        number = _plate_number(plate)
    except ValueError:
        return None
    facts = read_facts(file_hash)
    if facts is None or not any(p["index"] == number and p["has_thumbnail"] for p in facts["plates"]):
        return None
    for kind, extension in _EXTENSIONS.items():
        content = _read_regular(directory / f"plate_{number}.{extension}", MAX_THUMBNAIL_BYTES)
        if content is not None and _sniff(content) == kind:
            return CachedImage(content, _MEDIA_TYPES[kind])
    return None


def store_analysis(file_hash, analysis):
    """Persist a platefacts analysis. Never raises: a cache failure is logged and means 'no cache'."""
    try:
        status = getattr(analysis, "status", None)
        if status == "ok" and getattr(analysis, "facts", None) is not None:
            return store(file_hash, analysis.facts)
        if status in _REFUSALS or status in ("failed", "invalid"):
            # A file the parser or the validator rejects will be rejected again: remember it, so a
            # caller cannot make ODIN re-parse it on every request. Busy and timeouts are not recorded.
            mark_unavailable(file_hash, status)
    except (OSError, ValueError) as exc:
        log.warning("Plate cache write failed (%s)", type(exc).__name__)
    return None


# --------------------------------------------------------------------------- rows

def eligible(row) -> bool:
    """Only a row with a file hash and a still-present stored 3MF blob has a cache."""
    stored = getattr(row, "stored_path", None)
    return (_valid_hash(getattr(row, "file_hash", None)) and type(stored) is str
            and stored.lower().endswith(".3mf") and getattr(row, "blob_state", None) == "present")


def facts_for_row(row, *, timeout: float = 30):
    """Cached facts, or built now from the stored blob (backfill). None means 'not available'.

    The blob is staged and re-hashed first, so a cache entry always derives from bytes that hash to
    its key. Raises mesh_isolation.Busy when the 3MF pool is full (caller answers 429)."""
    document, _ = facts_result(row, timeout=timeout)
    return document


def facts_result(row, *, timeout=30, refresh_gcode=False):
    """Return (document, reason). Keep project plates that have only pictures."""
    from core.print_payload_snapshot import PayloadChanged, PayloadUnavailable, stage_payload
    from modules.models_library.mesh_isolation import plate_facts_blocking
    from modules.models_library.gcode_facts import read_facts as read_gcode

    if not _valid_hash(row.file_hash):
        return None, "missing_hash"
    if row.blob_state != "present" or not row.stored_path:
        return None, "file_missing"
    path = Path(row.stored_path)
    extension = path.suffix.lower()
    if extension not in FACTS_EXTENSIONS:
        return None, "unsupported_type"
    if not path.is_file():
        return None, "file_missing"
    cached = read_facts(row.file_hash)
    if extension != ".3mf" and (refresh_gcode or cached and cached["version"] != GCODE_FACTS_VERSION):
        cached = None
    if cached is None:
        reason = unavailable_reason(row.file_hash)
        if reason is None:
            try:
                with stage_payload(row.stored_path, row.file_hash) as snapshot:
                    if extension == ".3mf":
                        analysis = plate_facts_blocking(snapshot.path, timeout=timeout)
                        cached = store_analysis(row.file_hash, analysis)
                    else:
                        reason, facts = read_gcode(snapshot.path)
                        if facts is None:
                            mark_unavailable(row.file_hash, reason)
                        else:
                            cached = store(row.file_hash, facts, version=GCODE_FACTS_VERSION)
            except PayloadChanged:
                return None, "hash_mismatch"
            except PayloadUnavailable:
                if not path.is_file():
                    return None, "file_missing"
                return None, "parse_refused"
            except OSError:
                return None, "parse_failed"
            reason = unavailable_reason(row.file_hash)
        if cached is None:
            if reason in {"binary_gcode", "no_slicer_facts"}:
                return None, reason
            return None, "parse_refused" if reason in {"too_large", "too_many_members", "facts_too_large"} else "parse_failed"
    if extension != ".3mf" and cached["plates"] and not cached.get("slicer") and not any(
        p.get("filaments") or any(p.get(k) is not None for k in ("weight_grams", "print_time_seconds", "layer_height"))
        for p in cached["plates"]
    ):
        return None, "no_slicer_facts"
    return (cached, None) if cached["plates"] else (None, "not_sliced")


def thumbnail_for_row(row, plate):
    """Cache-only: a missing cache is 'not available', never a parse."""
    if not eligible(row):
        return None
    return read_thumbnail(row.file_hash, plate)


# --------------------------------------------------------------------------- cleanup

SWEEP_GRACE_SECONDS = 3600  # an entry written in the last hour may belong to a row not committed yet


def sweep(db, *, stop=None) -> int:
    """Delete cache entries no present print file refers to any more. Returns how many went.

    The cache is derived data keyed by file hash and shared by every row with that hash, so it is
    removed here, in one place, whichever way the last row went (delete, Education term cleanup,
    organization deletion, controlled-part retention). Every entry is visited on every pass.
    Nothing is served from an orphaned entry in the meantime: every read goes through a present
    row first. An entry touched within the last hour is left for the next pass.
    """
    import shutil
    import time
    from sqlalchemy import text
    try:
        root = cache_root()
        shards = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink())
    except (OSError, ValueError):
        return 0
    removed = 0
    for shard in shards:
        try:
            entries = sorted(p for p in shard.iterdir() if p.is_dir() and not p.is_symlink())
        except OSError:
            continue
        for entry in entries:
            if stop is not None and stop.is_set():
                return removed
            if not _valid_hash(entry.name) or entry.name[:2] != shard.name:
                continue  # not ours: never delete what this module did not name
            try:
                if time.time() - entry.stat().st_mtime < SWEEP_GRACE_SECONDS:
                    continue
            except OSError:
                continue
            alive = db.execute(text(
                "SELECT 1 FROM print_files WHERE file_hash = :hash "
                "AND LOWER(TRIM(file_hash)) = LOWER(TRIM(:hash)) AND blob_state = 'present' LIMIT 1"),
                {"hash": entry.name}).first()
            if alive is None:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
    return removed


# --------------------------------------------------------------------------- background build

def build_in_background(row) -> bool:
    """Start building a missing cache for an already-authorized row; returns at once.

    Used by the printer-card route, which never waits for a parse. True when a build was started.
    One build per hash at a time; failures are logged, never raised."""
    import threading
    if not eligible(row) or read_facts(row.file_hash) is not None or is_unavailable(row.file_hash):
        return False
    with _BUILD_LOCK:
        if row.file_hash in _BUILDING or len(_BUILDING) >= MAX_BACKGROUND_BUILDS:
            return False
        _BUILDING.add(row.file_hash)
    snapshot = type("Row", (), {"file_hash": row.file_hash, "stored_path": row.stored_path, "blob_state": row.blob_state})()

    def run():
        try:
            facts_for_row(snapshot)
        except Exception as exc:
            log.warning("Plate cache background build failed (%s)", type(exc).__name__)
        finally:
            with _BUILD_LOCK:
                _BUILDING.discard(snapshot.file_hash)
    threading.Thread(target=run, name="plate-cache-build", daemon=True).start()
    return True


# Object lists have their own schema/version; facts and thumbnails are unchanged.
OBJECTS_VERSION = 1
MAX_OBJECTS_BYTES = 8 * 2**20


def validate_objects_wire(parsed):
    if type(parsed) is not dict:
        return "failed", None
    if parsed.get("status") in _REFUSALS and set(parsed) == {"status"}:
        return parsed["status"], None
    if set(parsed) != {"status", "plates"} or parsed["status"] != "ok":
        return "failed", None
    plates = parsed["plates"]
    if type(plates) is not list or len(plates) > MAX_FACT_PLATES:
        return "failed", None
    previous = 0
    for plate in plates:
        if type(plate) is not dict or set(plate) != {"index", "label_object_enabled", "objects", "aspect"}:
            return "failed", None
        index, aspect = plate["index"], plate["aspect"]
        if (type(index) is not int or not previous < index <= MAX_PLATE_NUMBER
                or type(plate["label_object_enabled"]) is not bool
                or not (aspect is None or (type(aspect) in (int, float) and math.isfinite(aspect) and 1/1024 <= aspect <= 1024))):
            return "failed", None
        previous = index
        objects, seen = plate["objects"], set()
        if type(objects) is not list or len(objects) > 256:
            return "failed", None
        for obj in objects:
            if type(obj) is not dict or set(obj) != {"identify_id", "name", "skipped_at_slice", "bounds"}:
                return "failed", None
            identifier, name, bounds = obj["identify_id"], obj["name"], obj["bounds"]
            if (type(identifier) is not int or not 1 <= identifier <= 16777215 or identifier in seen
                    or not _text_ok(name) or (name is not None and not all(c.isprintable() for c in name))
                    or obj["skipped_at_slice"] is not False):
                return "failed", None
            seen.add(identifier)
            if bounds is not None:
                if (aspect is None or type(bounds) is not dict or set(bounds) != {"x", "y", "w", "h"}
                        or not all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in bounds.values())
                        or bounds["w"] <= 0 or bounds["h"] <= 0
                        or bounds["x"] + bounds["w"] > 1 + 1e-12 or bounds["y"] + bounds["h"] > 1 + 1e-12):
                    return "failed", None
            elif aspect is not None:
                return "failed", None
    return "ok", {"plates": plates}


def read_objects(file_hash):
    try:
        if is_unavailable(file_hash):
            return None
        data = _read_regular(entry_dir(file_hash) / "objects.json", MAX_OBJECTS_BYTES)
        document = json.loads(data) if data else None
        if (type(document) is not dict or set(document) != {"version", "file_hash", "plates"}
                or type(document["version"]) is not int or document["version"] != OBJECTS_VERSION
                or document["file_hash"] != file_hash):
            return None
        status, _ = validate_objects_wire({"status": "ok", "plates": document["plates"]})
        return document if status == "ok" else None
    except (ValueError, RecursionError, OSError):
        return None


def objects_for_row(row, *, timeout=30):
    """Authorized stored row only. Backfill through the same staged, bounded child as facts."""
    if not eligible(row) or is_unavailable(row.file_hash):
        return None
    cached = read_objects(row.file_hash)
    if cached is not None:
        return cached
    from core.print_payload_snapshot import PayloadUnavailable, stage_payload
    from modules.models_library.mesh_isolation import plate_objects_blocking
    try:
        with stage_payload(row.stored_path, row.file_hash) as snapshot:
            analysis = plate_objects_blocking(snapshot.path, timeout=timeout)
        if analysis.status != "ok" or analysis.objects is None:
            if analysis.status in _REFUSALS or analysis.status in ("failed", "invalid"):
                mark_unavailable(row.file_hash, analysis.status)
            return None
        status, checked = validate_objects_wire({"status": "ok", **analysis.objects})
        if status != "ok":
            return None
        document = {"version": OBJECTS_VERSION, "file_hash": row.file_hash, **checked}
        content = json.dumps(document, allow_nan=False).encode()
        if len(content) > MAX_OBJECTS_BYTES:
            return None
        directory = entry_dir(row.file_hash)
        _prepare_directory(directory)
        _atomic_write(directory, "objects.json", content)
        return document
    except (PayloadUnavailable, OSError, ValueError):
        return None


FOOTPRINTS_VERSION = 3


def footprints_for_row(row):
    """Only for an authorized row. A missing mesh is a valid, cacheable empty result."""
    from core.print_payload_snapshot import stage_payload
    from modules.models_library.mesh_isolation import analyze_blocking, ANALYSIS_LIMIT_BYTES
    from modules.models_library.plate_geometry import valid_boxes
    if not eligible(row):
        return None
    header = {"version": FOOTPRINTS_VERSION, "file_hash": row.file_hash}
    try:
        directory = entry_dir(row.file_hash)
        raw = _read_regular(directory / "footprints.json", ANALYSIS_LIMIT_BYTES)
        if raw:
            cached = json.loads(raw)
            if (type(cached) is dict and type(cached.get("version")) is int
                    and cached.get("version") == FOOTPRINTS_VERSION and cached.get("file_hash") == row.file_hash
                    and valid_boxes(cached.get("footprints"))):
                return cached["footprints"]
    except (ValueError, OSError, RecursionError):
        pass
    with stage_payload(row.stored_path, row.file_hash) as snapshot:
        boxes = analyze_blocking(snapshot.path, mode="footprints").footprints
    if boxes is not None:
        try:
            directory = entry_dir(row.file_hash)
            _prepare_directory(directory)
            _atomic_write(directory, "footprints.json", json.dumps({**header, "footprints": boxes}).encode())
        except (ValueError, OSError):
            log.warning("Could not cache the model dimensions")
    return boxes
