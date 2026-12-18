"""Proof-of-compute scalar calculation for ScalarWaze scripts."""

from __future__ import annotations

from typing import Iterable, Mapping


def compute_poc(samples: Iterable[Mapping[str, float] | float]) -> float:
    """Return the mean hashrate as a normalized scalar in [0, 1]."""
    values = []
    for sample in samples:
        if isinstance(sample, Mapping):
            value = sample.get("hashrate", 0.0)
        else:
            value = sample
        try:
            value = float(value)
        except (TypeError, ValueError):
            continue
        if value >= 0:
            values.append(value)

    if not values:
        return 0.0

    mean = sum(values) / len(values)
    maximum = max(values)
    if maximum <= 0:
        return 0.0
    return max(0.0, min(1.0, mean / maximum))
