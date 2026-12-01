"""Canonical printer identities shared by import and compatibility checks."""
from __future__ import annotations
import re
from typing import Any

from modules.printers.printer_models import BAMBU_MODEL_COVERAGE


def _normalize(value: Any) -> str:
    return re.sub(r"[^a-z0-9+]", "", str(value or "").strip().lower())


def _machine_aliases() -> dict[str, str]:
    aliases = {"k1": "k1", "crealityk1": "k1"}
    for code, products, canonical, _ in BAMBU_MODEL_COVERAGE['identity'].values():
        aliases[_normalize(code)] = canonical
        for name in products:
            aliases[_normalize(name)] = canonical
            aliases[_normalize('Bambu Lab ' + name)] = canonical
    return aliases


_MACHINE_ALIASES = _machine_aliases()
BAMBU_FILE_MACHINE_KEYS = frozenset(
    BAMBU_MODEL_COVERAGE['identity'][model][2]
    for model, supported in BAMBU_MODEL_COVERAGE['file_api_exact'].items() if supported is True
)
BAMBU_VARIANT_SUFFIXES = tuple(
    model for model, supported in BAMBU_MODEL_COVERAGE['variant_suffix'].items() if supported is True
)


def canonical_machine(value: Any) -> str | None:
    return _MACHINE_ALIASES.get(_normalize(value))
