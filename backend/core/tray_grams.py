"""Display-only filament counts from a printer. Inventory accounting uses its own balance."""
from datetime import datetime, timezone


MAX_GRAMS = 100_000  # Same upper bound as receiving a roll.


def receipt_time(epoch_seconds):
    if epoch_seconds is None:
        return datetime.now(timezone.utc)
    return datetime.fromtimestamp(epoch_seconds, timezone.utc)


def tray_grams(tray, known_nominal=None):
    """Only the nominal weight is sent as decimal text. Zero is a valid count."""
    if tray.get('_exists') is False or tray.get('tray_type') == '':
        return None, None
    nominal = tray.get('tray_weight')
    if isinstance(nominal, str) and nominal.isascii() and nominal.isdecimal() and len(nominal) <= 6:
        nominal = int(nominal)
    if type(nominal) is not int or not 0 <= nominal <= MAX_GRAMS:
        nominal = known_nominal
    grams = tray.get('remain_g')
    if type(grams) is not int or not 0 <= grams <= (MAX_GRAMS if nominal is None else nominal):
        grams = None
    return grams, nominal


def update_tray_reading(state, previous, tray, same_roll, *, reported_identity=None):
    observed = state['observed']
    if state['pending'] or observed['exists'] is False or not tray.get('tray_type'):
        return
    prior = previous.get('printer_reading') if same_roll else None
    held_identity = {}
    if isinstance(prior, dict):
        # Older saved readings kept the RFID only on the surrounding observation.
        last = prior.get('identity') or previous.get('observed', {})
        held_identity = {key: last.get(key) for key in ('tag', 'uuid')}
        if 'identity' not in prior:
            prior = dict(prior, identity=held_identity)
    else:
        prior = None
    grams, nominal = tray_grams(tray, prior.get('nominal_g') if prior else None)
    if grams is None:
        if prior:
            state['printer_reading'] = prior
        return
    received = tray.get('_grams_at')
    at = (received if isinstance(received, datetime) else datetime.now(timezone.utc)).isoformat()
    if prior and at <= prior['observed_at']:
        state['printer_reading'] = prior
        return
    identity = {key: observed.get(key) or held_identity.get(key) for key in ('tag', 'uuid')}
    if reported_identity:
        identity.update({key: value for key, value in reported_identity.items() if value})
    state['printer_reading'] = dict(grams=grams, nominal_g=nominal, observed_at=at, identity=identity)
