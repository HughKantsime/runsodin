"""Electricity prices by local wall time. All interval arithmetic uses UTC instants."""
from datetime import timedelta

from core.attended_hours import local_wall_to_utc
from core.db_compat import as_utc_datetime

MAX_EXACT_DAYS = 62


def _minutes(clock):
    hour, minute = map(int, clock.split(":"))
    return hour * 60 + minute


def weekly_average(version, flat):
    """Mean price over a normal 168-hour week, independent of DST."""
    covered = 0
    price = 0.0
    for kind, days in (("weekday", 5), ("weekend", 2)):
        for band in version.get(kind, []):
            minutes = _minutes(band["end"]) - _minutes(band["start"])
            covered += days * minutes
            price += days * minutes * band["price"] / (7 * 1440)
    return price + flat * ((7 * 1440 - covered) / (7 * 1440))


def _day_pieces(version, zone, start, end, flat):
    # Parse and order the two tables once for the whole version interval.
    schedules = {kind: sorted((_minutes(b["start"]), _minutes(b["end"]), b["price"])
                              for b in version[kind]) for kind in ("weekday", "weekend")}
    cursor = start
    day = start.astimezone(zone).date()
    while cursor < end:
        bands = schedules["weekday" if day.weekday() < 5 else "weekend"]
        for start_minute, end_minute, price in bands:
            left = max(cursor, local_wall_to_utc(day, *divmod(start_minute, 60), zone))
            right = min(end, local_wall_to_utc(day, *divmod(end_minute, 60), zone))
            if left < right:
                if cursor < left:
                    yield (left - cursor).total_seconds(), flat, False
                yield (right - left).total_seconds(), price, True
                cursor = right
        day += timedelta(days=1)
        midnight = min(end, local_wall_to_utc(day, 0, 0, zone))
        if cursor < midnight:
            yield (midnight - cursor).total_seconds(), flat, False
            cursor = midnight


def price_pieces(versions, zone, start, end, flat):
    """Yield (seconds, price, uses tariff). Over 62 days use the start version's weekly average."""
    try:
        start, end = as_utc_datetime(start), as_utc_datetime(end)
    except (ValueError, TypeError, OverflowError):
        return
    duration = end - start
    if duration > timedelta(days=MAX_EXACT_DAYS):
        for version in reversed(versions):
            if as_utc_datetime(version["effective_from"]) <= start:
                if version["weekday"] or version["weekend"]:
                    yield duration.total_seconds(), weekly_average(version, flat), True
                    return
                break
        yield duration.total_seconds(), flat, False
        return
    cursor = start
    version = None
    for following in versions:
        edge = as_utc_datetime(following["effective_from"])
        if edge >= end:
            break
        if cursor < edge:
            yield from _version_pieces(version, zone, cursor, edge, flat)
            cursor = edge
        version = following
    if cursor < end:
        yield from _version_pieces(version, zone, cursor, end, flat)


def _version_pieces(version, zone, start, end, flat):
    if version and (version["weekday"] or version["weekend"]):
        yield from _day_pieces(version, zone, start, end, flat)
    else:
        yield (end - start).total_seconds(), flat, False


def interval_price(versions, zone, start, end, flat):
    """Mean price and whether any seconds used a band, even one priced at the flat rate."""
    if not versions:
        return flat, False
    elapsed = covered_seconds = band_cost = 0.0
    for seconds, price, covered in price_pieces(versions, zone, start, end, flat):
        elapsed += seconds
        if covered:
            covered_seconds += seconds
            band_cost += seconds * price
    if not covered_seconds:
        return flat, False
    return band_cost / elapsed + flat * ((elapsed - covered_seconds) / elapsed), True


def average_price(versions, zone, start, end, flat):
    return interval_price(versions, zone, start, end, flat)[0]


def carbon_grams(versions, end, kwh):
    if not versions or kwh is None:
        return None
    try:
        end = as_utc_datetime(end)
    except (ValueError, TypeError, OverflowError):
        return None
    for version in reversed(versions):
        if as_utc_datetime(version["effective_from"]) <= end:
            intensity = version["g_co2e_per_kwh"]
            return None if intensity is None else kwh * intensity
    return None
