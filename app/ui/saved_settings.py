"""Reading saved settings that may be damaged or from another version.

A bad value must fall back to its default: these are read while a window is
being built, so an exception here keeps the app from starting at all, and the
user cannot reach a menu to repair it.
"""

from __future__ import annotations

from typing import Any, List


def saved_int(settings: Any, key: str, default: int) -> int:
    try:
        return int(settings.value(key, default))
    except (TypeError, ValueError, OverflowError):
        return default


def saved_str_list(settings: Any, key: str) -> List[str]:
    """QSettings returns a one-item list as a plain string."""
    raw = settings.value(key, [])
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    return [item for item in raw if isinstance(item, str) and item]
