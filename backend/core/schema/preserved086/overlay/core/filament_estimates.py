"""Per-source filament estimates for a single print."""
import json
import math
from typing import Optional


def as_json(value):
    if isinstance(value, (bytes, bytearray)):
        value = value.decode()
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def grams(value) -> Optional[float]:
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def positive(value) -> Optional[float]:
    amount = grams(value)
    return amount if amount else None  # zero or missing is "no estimate", not "needs nothing"


def model_grams(value) -> dict:
    """Legacy fallback, same convention as completion: sorted keys, positional."""
    requirements = as_json(value)
    if not isinstance(requirements, dict):
        return {}
    grams = {}
    for index, key in enumerate(sorted(requirements)):
        item = requirements[key]
        amount = positive(item.get('grams')) if isinstance(item, dict) else None
        if amount:
            grams[index] = amount
    return grams


def source_grams(index, indexed, model_grams, mapped_count) -> Optional[float]:
    """Per-plate file facts first; the model fallback only when unambiguous."""
    if indexed and index in indexed:
        item = indexed[index]
        for key in ('used_grams', 'weight_grams'):
            grams = positive(item.get(key))
            if grams:
                return grams
    if mapped_count <= 1:
        if index in model_grams:
            return model_grams[index]
        if len(model_grams) == 1:
            return next(iter(model_grams.values()))
    return None
