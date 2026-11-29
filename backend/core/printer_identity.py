"""Canonical printer identities shared by import and compatibility checks."""
from __future__ import annotations
import re
from typing import Any


def _normalize(value: Any) -> str:
    return re.sub(r"[^a-z0-9+]", "", str(value or "").strip().lower())


def _machine_aliases() -> dict[str, str]:
    from modules.printers.printer_models import BAMBU_MODEL_COVERAGE

    aliases = {"k1": "k1", "crealityk1": "k1"}
    for code, products, canonical, _ in BAMBU_MODEL_COVERAGE['identity'].values():
        aliases[_normalize(code)] = canonical
        for name in products:
            aliases[_normalize(name)] = canonical
            aliases[_normalize('Bambu Lab ' + name)] = canonical
    return aliases


_MACHINE_ALIASES = _machine_aliases()


def canonical_machine(value: Any) -> str | None:
    return _MACHINE_ALIASES.get(_normalize(value))
