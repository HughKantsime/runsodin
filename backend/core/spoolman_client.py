"""The one Spoolman base-URL validator and HTTP client (review O1).

Applied when the URL is saved (PUT /config) and on every Spoolman call (GET and PUT).
The base URL must be http(s)://host[:port][/path] with no userinfo, query or fragment.
Its host is resolved and every address must pass the device destination policy
(core.webhook_utils: no link-local, metadata, multicast, unspecified or reserved address)
with one difference (review O1-b): loopback is allowed, because Spoolman beside a
bare-metal or host-network ODIN install (http://localhost:7912) is a supported setup.
No address may be one of ODIN's own service endpoints (is_own_service_endpoint, and
loopback on any of ODIN's own service ports); in ITAR mode it must be private.
Requests are pinned to the validated addresses, never follow redirects and ignore
environment proxies.
"""
from __future__ import annotations

import ipaddress
import math
import re
from urllib.parse import urlsplit

SPOOLMAN_PAGE_SIZE = 500
SPOOLMAN_MAX_ROWS = 20_000
MAX_SPOOLMAN_ID = 2_147_483_647
_HEX6_OR_8_RE = re.compile(r"^[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$")


class SpoolmanURLRefused(ValueError):
    """The configured Spoolman URL is not an allowed destination."""


class SpoolmanRowLimitError(ValueError):
    """Spoolman returned more records than ODIN's import limit."""


def check_spoolman_url_shape(url: str) -> str:
    """Structural checks only (no DNS): the normalized base URL, or SpoolmanURLRefused."""
    value = (url or "").strip()
    try:
        parsed = urlsplit(value)
        parsed.port  # noqa: B018 - raises on an invalid port
    except ValueError:
        raise SpoolmanURLRefused("Invalid Spoolman URL") from None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise SpoolmanURLRefused("Spoolman URL must be http(s)://host[:port]")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise SpoolmanURLRefused("Spoolman URL must not contain credentials")
    if parsed.query or parsed.fragment or "?" in value or "#" in value:
        raise SpoolmanURLRefused("Spoolman URL must not contain a query string or fragment")
    return value.rstrip("/")


def _check_itar(addresses) -> None:
    from core.itar import is_itar_mode, is_private_destination
    if is_itar_mode():
        for address in addresses:
            # The same local-network rule as every other ITAR guard (ipaddress.is_private
            # also accepts NAT64 and other special ranges that can carry public traffic).
            if not is_private_destination(str(address).split("%", 1)[0]):
                raise SpoolmanURLRefused("Spoolman destination is public in ITAR mode")


def validate_spoolman_base(url: str) -> str:
    """Full validation including resolution (used when the URL is saved): the normalized
    base URL, or SpoolmanURLRefused."""
    base = check_spoolman_url_shape(url)
    _destination(base)
    return base


def _is_loopback(address) -> bool:
    from core.webhook_utils import _embedded_ipv4
    addr = ipaddress.ip_address(str(address).split("%", 1)[0])
    embedded = _embedded_ipv4(addr)
    return addr.is_loopback or (embedded is not None and embedded.is_loopback)


def spoolman_destination_ips(hostname: str, port: int) -> list:
    """The validated addresses of a Spoolman host: the device policy with loopback
    allowed, minus ODIN's own service endpoints. Raises SpoolmanURLRefused."""
    import socket
    from core import webhook_utils
    try:
        name = webhook_utils.normalize_hostname(hostname)
        infos = webhook_utils._real_getaddrinfo(name, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        raise SpoolmanURLRefused(f"Spoolman destination refused: host {hostname!r} could not be resolved") from None
    addresses = []
    for *_ignored, sockaddr in infos:
        ip = sockaddr[0]
        try:
            loopback = _is_loopback(ip)
        except ValueError:
            raise SpoolmanURLRefused("Spoolman destination refused: invalid address") from None
        if loopback:
            # Loopback is always one of ODIN's own addresses.
            if port in webhook_utils.own_service_ports():
                raise SpoolmanURLRefused(f"Spoolman destination refused: port {port} is one of ODIN's own services")
        elif webhook_utils.is_blocked_device_address(ip):
            raise SpoolmanURLRefused(f"Spoolman destination refused: host {hostname!r} resolves to a blocked address")
        if webhook_utils.is_own_service_endpoint(ip, port):
            raise SpoolmanURLRefused(f"Spoolman destination refused: port {port} is one of ODIN's own services")
        if ip not in addresses:
            addresses.append(ip)
    if not addresses:
        raise SpoolmanURLRefused(f"Spoolman destination refused: host {hostname!r} returned no addresses")
    _check_itar(addresses)
    return addresses


def _destination(base: str):
    parsed = urlsplit(base)
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    return parsed.hostname, port, spoolman_destination_ips(parsed.hostname, port)


def spoolman_request(method: str, path: str, *, url: str | None = None, timeout: float = 10, **kwargs):
    """One validated, pinned, redirect-free request to the configured Spoolman.

    The host is resolved once (core.webhook_utils.pinned_device_destination: device policy
    and ODIN's own endpoints) and the connection is pinned to those addresses; a 3xx is
    returned as the response, never followed; environment proxies are ignored."""
    import requests
    from core.spoolman_settings import get_spoolman_url
    from core.webhook_utils import _pin_dns
    base = check_spoolman_url_shape(url if url is not None else get_spoolman_url())
    if not path.startswith("/"):
        raise ValueError("Spoolman path must be absolute")
    kwargs.pop("allow_redirects", None)
    kwargs.pop("proxies", None)
    hostname, port, addresses = _destination(base)
    with requests.Session() as session:
        session.trust_env = False
        session.proxies = {}
        with _pin_dns(hostname, port, addresses):
            return session.request(method, base + path, timeout=timeout, allow_redirects=False, **kwargs)


def spool_summary(spool: dict) -> dict:
    """Only the spool fields ODIN uses (never the raw upstream body)."""
    filament = spool.get("filament") if isinstance(spool.get("filament"), dict) else {}
    vendor = filament.get("vendor") if isinstance(filament.get("vendor"), dict) else {}
    return {
        "id": spool.get("id"),
        "remaining_weight": spool.get("remaining_weight"),
        "filament": {
            "name": filament.get("name"),
            "material": filament.get("material"),
            "color_name": filament.get("color_name"),
            "color_hex": filament.get("color_hex"),
            "vendor": {"name": vendor.get("name")},
        },
    }


def filament_summary(filament: dict) -> dict:
    """Only the filament fields ODIN exposes."""
    vendor = filament.get("vendor") if isinstance(filament.get("vendor"), dict) else {}
    return {
        "id": filament.get("id"),
        "name": filament.get("name"),
        "vendor": {"name": vendor.get("name")},
        "material": filament.get("material"),
        "color_hex": filament.get("color_hex"),
        "diameter": filament.get("diameter"),
        "density": filament.get("density"),
        "weight": filament.get("weight"),
    }


class _RefusedRowText(ValueError):
    """A text field in a Spoolman row contained a control character."""


def _clean_positive_id(value, ignored: list[int]) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= MAX_SPOOLMAN_ID):
        ignored[0] += 1
        return None
    return value


def _clean_float(value, low: float, high: float, ignored: list[int]) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        ignored[0] += 1
        return None
    num = float(value)
    if not math.isfinite(num) or not (low <= num <= high):
        ignored[0] += 1
        return None
    return num


def _clean_int(value, low: int, high: int, ignored: list[int]) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not (low <= value <= high):
        ignored[0] += 1
        return None
    return value


def _clean_bool(value, ignored: list[int]) -> bool:
    if value is None:
        return False
    if not isinstance(value, bool):
        ignored[0] += 1
        return False
    return value


def _clean_text(value, max_length: int, ignored: list[int]) -> str | None:
    from modules.inventory.filament_record import _has_control_character, clean_optional_text
    if value is None:
        return None
    if not isinstance(value, str):
        ignored[0] += 1
        return None
    if _has_control_character(value):
        raise _RefusedRowText("Control character in Spoolman text")
    try:
        return clean_optional_text(value, max_length, "Spoolman text")
    except ValueError:
        ignored[0] += 1
        return None


def _clean_color_hex(value, ignored: list[int]) -> str | None:
    from modules.inventory.filament_record import _has_control_character
    if value is None:
        return None
    if not isinstance(value, str):
        ignored[0] += 1
        return None
    if _has_control_character(value):
        raise _RefusedRowText("Control character in Spoolman colour")
    raw = value.strip()
    if raw.startswith("#"):
        raw = raw[1:]
    if not raw:
        return None
    if not _HEX6_OR_8_RE.match(raw):
        ignored[0] += 1
        return None
    return raw[:6].upper()


def _clean_multi_color(raw_hexes, raw_direction, ignored: list[int]) -> tuple[list[str] | None, str | None]:
    from modules.inventory.filament_record import (
        _has_control_character,
        clean_multi_color_direction,
        clean_multi_color_hexes,
        validate_multi_color_pair,
    )
    hexes: list[str] | None = None
    if raw_hexes is not None:
        if not isinstance(raw_hexes, str):
            ignored[0] += 1
        elif _has_control_character(raw_hexes):
            raise _RefusedRowText("Control character in Spoolman multi-colour hexes")
        else:
            stripped = raw_hexes.strip()
            if stripped:
                parts = [part.strip() for part in stripped.split(",")]
                normalized: list[str] = []
                valid_parts = True
                for part in parts:
                    candidate = part[1:] if part.startswith("#") else part
                    if not _HEX6_OR_8_RE.match(candidate):
                        valid_parts = False
                        break
                    normalized.append(candidate[:6])
                if not valid_parts:
                    ignored[0] += 1
                else:
                    try:
                        hexes = clean_multi_color_hexes(normalized)
                    except ValueError:
                        ignored[0] += 1

    direction: str | None = None
    if raw_direction is not None:
        if not isinstance(raw_direction, str):
            ignored[0] += 1
        elif _has_control_character(raw_direction):
            raise _RefusedRowText("Control character in Spoolman multi-colour direction")
        else:
            try:
                direction = clean_multi_color_direction(raw_direction)
            except ValueError:
                ignored[0] += 1

    if hexes is not None or direction is not None:
        try:
            validate_multi_color_pair(hexes, direction)
        except ValueError:
            ignored[0] += 1
            hexes = None
            direction = None
    return hexes, direction


def _project_filament_dict(filament: dict, ignored: list[int]) -> dict:
    raw_vendor = filament.get("vendor")
    if raw_vendor is None:
        vendor_dict = {}
    elif isinstance(raw_vendor, dict):
        vendor_dict = raw_vendor
    else:
        ignored[0] += 1
        vendor_dict = {}

    multi_hexes, multi_direction = _clean_multi_color(
        filament.get("multi_color_hexes"),
        filament.get("multi_color_direction"),
        ignored,
    )
    return {
        "id": _clean_positive_id(filament.get("id"), ignored),
        "name": _clean_text(filament.get("name"), 200, ignored),
        "vendor": {
            "name": _clean_text(vendor_dict.get("name"), 100, ignored),
            "empty_spool_weight": _clean_float(vendor_dict.get("empty_spool_weight"), 0.0, 100_000.0, ignored),
        },
        "material": _clean_text(filament.get("material"), 100, ignored),
        "price": _clean_float(filament.get("price"), 0.0, 1_000_000.0, ignored),
        "density": _clean_float(filament.get("density"), 0.1, 25.0, ignored),
        "diameter": _clean_float(filament.get("diameter"), 0.5, 5.0, ignored),
        "weight": _clean_float(filament.get("weight"), 0.0, 100_000.0, ignored),
        "spool_weight": _clean_float(filament.get("spool_weight"), 0.0, 100_000.0, ignored),
        "article_number": _clean_text(filament.get("article_number"), 64, ignored),
        "settings_extruder_temp": _clean_int(filament.get("settings_extruder_temp"), 0, 600, ignored),
        "settings_bed_temp": _clean_int(filament.get("settings_bed_temp"), 0, 600, ignored),
        "color_hex": _clean_color_hex(filament.get("color_hex"), ignored),
        "multi_color_hexes": multi_hexes,
        "multi_color_direction": multi_direction,
        "external_id": _clean_text(filament.get("external_id"), 128, ignored),
    }


def project_filament(filament: dict) -> dict:
    """Validate and project one Spoolman filament row for import (never raw upstream)."""
    ignored = [0]
    raw_id = filament.get("id")
    filament_id = raw_id if not isinstance(raw_id, bool) and isinstance(raw_id, int) and 1 <= raw_id <= MAX_SPOOLMAN_ID else None
    try:
        projected = _project_filament_dict(filament, ignored)
    except _RefusedRowText:
        return {"id": filament_id, "data": None, "ignored_values": ignored[0], "refused_text": True}
    return {"id": projected["id"], "data": projected, "ignored_values": ignored[0], "refused_text": False}


def project_spool(spool: dict) -> dict:
    """Validate and project one Spoolman spool row for import (never raw upstream)."""
    ignored = [0]
    raw_id = spool.get("id")
    spool_id = raw_id if not isinstance(raw_id, bool) and isinstance(raw_id, int) and 1 <= raw_id <= MAX_SPOOLMAN_ID else None
    try:
        raw_filament = spool.get("filament")
        if raw_filament is None:
            projected_filament = None
        elif isinstance(raw_filament, dict):
            projected_filament = _project_filament_dict(raw_filament, ignored)
        else:
            ignored[0] += 1
            projected_filament = None

        projected = {
            "id": _clean_positive_id(raw_id, ignored),
            "filament": projected_filament,
            "initial_weight": _clean_float(spool.get("initial_weight"), 0.0, 100_000.0, ignored),
            "spool_weight": _clean_float(spool.get("spool_weight"), 0.0, 100_000.0, ignored),
            "used_weight": _clean_float(spool.get("used_weight"), 0.0, 100_000.0, ignored),
            "remaining_weight": _clean_float(spool.get("remaining_weight"), 0.0, 100_000.0, ignored),
            "price": _clean_float(spool.get("price"), 0.0, 1_000_000.0, ignored),
            "location": _clean_text(spool.get("location"), 100, ignored),
            "lot_nr": _clean_text(spool.get("lot_nr"), 50, ignored),
            "comment": _clean_text(spool.get("comment"), 2000, ignored),
            "archived": _clean_bool(spool.get("archived"), ignored),
            "first_used": _clean_text(spool.get("first_used"), 64, ignored),
            "last_used": _clean_text(spool.get("last_used"), 64, ignored),
            "registered": _clean_text(spool.get("registered"), 64, ignored),
        }
    except _RefusedRowText:
        return {"id": spool_id, "data": None, "ignored_values": ignored[0], "refused_text": True}
    return {"id": projected["id"], "data": projected, "ignored_values": ignored[0], "refused_text": False}


def _fetch_paged(
    path: str,
    *,
    url: str | None = None,
    timeout: float = 10,
    page_size: int = SPOOLMAN_PAGE_SIZE,
    max_rows: int = SPOOLMAN_MAX_ROWS,
) -> list[dict]:
    """Read all pages from a Spoolman list endpoint up to max_rows (never silently truncates)."""
    rows: list[dict] = []
    offset = 0
    while True:
        response = spoolman_request(
            "GET",
            path,
            url=url,
            timeout=timeout,
            params={"limit": page_size, "offset": offset},
        )
        if offset == 0 and response.status_code == 404:
            # Legacy fake peers only route the bare path without query parameters.
            response = spoolman_request("GET", path, url=url, timeout=timeout)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, list):
                return []
            if len(data) > max_rows:
                raise SpoolmanRowLimitError(
                    f"Spoolman returned more than {max_rows:,} records. Narrow the inventory in Spoolman before importing."
                )
            return [item for item in data if isinstance(item, dict)]
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, list):
            return rows
        if not data:
            break
        if len(rows) + len(data) > max_rows:
            raise SpoolmanRowLimitError(
                f"Spoolman returned more than {max_rows:,} records. Narrow the inventory in Spoolman before importing."
            )
        rows.extend(item for item in data if isinstance(item, dict))
        if len(data) != page_size:
            break
        offset += page_size
    return rows


def fetch_spools(
    timeout: float = 10,
    *,
    url: str | None = None,
    detailed: bool = False,
    page_size: int = SPOOLMAN_PAGE_SIZE,
    max_rows: int = SPOOLMAN_MAX_ROWS,
) -> list[dict]:
    """GET all pages of /api/v1/spool from the configured Spoolman, projected."""
    rows = _fetch_paged("/api/v1/spool", url=url, timeout=timeout, page_size=page_size, max_rows=max_rows)
    if detailed:
        return [project_spool(s) for s in rows]
    return [spool_summary(s) for s in rows]


def fetch_filaments(
    timeout: float = 10,
    *,
    url: str | None = None,
    detailed: bool = False,
    page_size: int = SPOOLMAN_PAGE_SIZE,
    max_rows: int = SPOOLMAN_MAX_ROWS,
) -> list[dict]:
    """GET all pages of /api/v1/filament from the configured Spoolman, projected."""
    rows = _fetch_paged("/api/v1/filament", url=url, timeout=timeout, page_size=page_size, max_rows=max_rows)
    if detailed:
        return [project_filament(f) for f in rows]
    return [filament_summary(f) for f in rows]


def spoolman_healthy(timeout: float = 5) -> bool:
    try:
        return spoolman_request("GET", "/api/v1/health", timeout=timeout).status_code == 200
    except Exception:
        return False
