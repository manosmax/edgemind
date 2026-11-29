"""Gap filling by linear interpolation (used by preprocessing and as LLM fallback)."""

from __future__ import annotations


def linear_fill(series: list[float | None]) -> list[float | None]:
    """Replace None values by linear interpolation between the nearest known values.

    Gaps at the start or end are filled with the nearest known value.
    A series with no known value at all is returned unchanged.
    """
    known = [i for i, v in enumerate(series) if v is not None]
    if not known:
        return list(series)
    out = list(series)
    for i in range(len(out)):
        if out[i] is not None:
            continue
        left = max((k for k in known if k < i), default=None)
        right = min((k for k in known if k > i), default=None)
        if left is None:
            out[i] = series[right]
        elif right is None:
            out[i] = series[left]
        else:
            frac = (i - left) / (right - left)
            out[i] = series[left] + frac * (series[right] - series[left])
    return [round(v, 3) for v in out]
