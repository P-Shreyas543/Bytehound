"""Configured group calculations for decoded signals."""

from __future__ import annotations

import math
from typing import Iterable, List

from .types import CalcGroupSpec


def calculate_group_value(calc: CalcGroupSpec, values: Iterable[float]) -> float:
    data: List[float] = list(values)
    if not data:
        raise ValueError("Cannot calculate an empty group")
    if not all(map(math.isfinite, data)):
        # min()/max() with a NaN depend on the order of the readings, and a
        # sum or average that skips one looks valid but is wrong.
        return math.nan
    if calc.stat == "min":
        return min(data)
    if calc.stat == "max":
        return max(data)
    if calc.stat == "diff":
        return max(data) - min(data)
    if calc.stat == "sum":
        return sum(data)
    if calc.stat == "avg":
        return sum(data) / len(data)
    raise ValueError(f"Unsupported calc stat: {calc.stat!r}")
