"""Display-only filament counts from a printer. Inventory accounting uses its own balance."""
from datetime import datetime, timezone


MAX_GRAMS = 100_000  # Same upper bound as receiving a roll.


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


def update_tray_reading(state, previous, tray, same_roll):
    observed = state['observed']
    if state['pending'] or observed['exists'] is False or not tray.get('tray_type'):
        return
    prior = previous.get('printer_reading') if same_roll else None
    if not isinstance(prior, dict):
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
    state['printer_reading'] = dict(grams=grams, nominal_g=nominal, observed_at=at)
