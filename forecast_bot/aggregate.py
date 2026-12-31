"""Combining forecasts: a plain mean, then the limits."""

from __future__ import annotations

import numpy as np


def binary(values: list[float], clamp: tuple[float, float], shrink: float = 1.0) -> float:
    """The mean, pulled toward 50% by `shrink` (1 keeps it, 0 gives 50%), then clamped."""
    return float(np.clip(shrink * np.mean(values) + (1.0 - shrink) * 0.5, *clamp))


def multiple_choice(members: list[dict[str, float]], floor: float) -> dict[str, float]:
    """The mean, with every option at `floor` or more. The options above the floor give up what that costs."""
    options = list(members[0])
    mean = np.array([np.mean([member[option] for member in members]) for option in options])
    floor = min(floor, 1.0 / len(options))
    raised = np.zeros(len(options), dtype=bool)
    shares = mean / mean.sum()
    while (low := (shares < floor) & ~raised).any():
        raised |= low
        rest = mean[~raised].sum()
        shares = np.where(raised, floor, mean * (1.0 - floor * raised.sum()) / rest if rest > 0 else floor)
    return dict(zip(options, (float(share) for share in shares / shares.sum()), strict=True))


def continuous(cdfs: list[list[float]]) -> list[float]:
    return [float(value) for value in np.mean(np.asarray(cdfs, dtype=float), axis=0)]
