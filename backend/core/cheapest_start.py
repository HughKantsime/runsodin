"""Compare whole-print electricity prices on the farm's half-hour grid."""
from dataclasses import dataclass
from datetime import datetime, timedelta

from core.energy_tariff import MAX_EXACT_DAYS, interval_price

TOLERANCE = 1e-9


@dataclass(frozen=True)
class StartPrice:
    start: datetime | None
    price_now: float
    price_at_start: float | None


def cheapest_start(versions, zone, now, hours, flat, latest=None):
    """Inputs and result are UTC instants. No start means waiting would not help."""
    if not 0 < hours <= 24 * MAX_EXACT_DAYS:
        raise ValueError("Print time is outside the supported range.")
    duration = timedelta(hours=hours)
    limit = now + timedelta(days=7)
    if latest is not None:
        limit = min(limit, latest)

    # Align to local minutes, but advance in UTC to visit both folds and skip gaps.
    minutes = 30 - now.astimezone(zone).minute % 30
    candidate = now.replace(second=0, microsecond=0) + timedelta(minutes=minutes)
    price_now = interval_price(versions, zone, now, now + duration, flat)[0]
    prices = []
    while candidate <= limit:
        price = interval_price(versions, zone, candidate, candidate + duration, flat)[0]
        prices.append((candidate, price))
        candidate += timedelta(minutes=30)

    lowest = min((price for _, price in prices), default=price_now)
    if price_now <= lowest + TOLERANCE:
        return StartPrice(None, price_now, None)
    # Compare with the global minimum so a chain of near-ties cannot shift the winner.
    start, price = next(pair for pair in prices if pair[1] <= lowest + TOLERANCE)
    return StartPrice(start, price_now, price)
