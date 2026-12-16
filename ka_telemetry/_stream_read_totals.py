"""Exact incremental totals with the rounding and failure semantics of math.fsum."""

from __future__ import annotations

import math


class _Total:
    """`stream_usage._total` taken one value at a time. Whole counts add as integers while every
    value is one; the moment any value is a float, the answer is what `math.fsum` gives over all of
    them, correctly rounded, whatever order they arrived in.

    `math.fsum` keeps a short list of nonoverlapping floating partials and never the addends, and
    so does this: the partials are advanced with the same steps, in the same order, as the
    interpreter's own `fsum`, so the rounding, the final type, and the point where an overflow or a
    `-inf + inf` is raised are the interpreter's. Each integer is converted to a float on its own,
    as `fsum` converts the items it is handed, and never as an already-combined subtotal.

    Whether the answer will use `fsum` is not known until the last value, so the partials are always
    advanced and anything that goes wrong in them is held, not raised. A total that never met a
    float answers with the integer sum and never sees the held failure; one that did raises it from
    `result`, where `fsum` would have raised it."""

    __slots__ = ("_integers", "_float_seen", "_partials", "_special", "_infinite", "_failure")

    def __init__(self) -> None:
        self._integers = 0
        self._float_seen = False
        self._partials: list[float] = []
        self._special = 0.0
        self._infinite = 0.0
        self._failure: Exception | None = None

    def add(self, value: int | float) -> None:
        if isinstance(value, float):
            self._float_seen = True
        else:
            self._integers += value
        if self._failure is None:
            try:
                self._advance_partials(float(value))
            except (OverflowError, ValueError) as failure:
                self._failure = failure

    def _advance_partials(self, addend: float) -> None:
        """One step of `math.fsum` over the partials, with a nonfinite addend or an intermediate
        overflow ending the exact part, as the interpreter's loop does."""
        carried = addend
        kept = 0
        partials = self._partials
        for partial in partials:
            if abs(carried) < abs(partial):
                larger, smaller = partial, carried
            else:
                larger, smaller = carried, partial
            high = larger + smaller
            low = smaller - (high - larger)
            if low != 0.0:
                partials[kept] = low
                kept += 1
            carried = high
        del partials[kept:]
        if carried == 0.0:
            return
        if math.isfinite(carried):
            partials.append(carried)
            return
        if math.isfinite(addend):
            raise OverflowError("intermediate overflow in fsum")
        if math.isinf(addend):
            self._infinite += addend
        self._special += addend
        partials.clear()

    def result(self) -> int | float:
        if not self._float_seen:
            return self._integers
        if self._failure is not None:
            raise self._failure
        if self._special != 0.0:
            if math.isnan(self._infinite):
                raise ValueError("-inf + inf in fsum")
            return self._special
        return _rounded(self._partials)


def _rounded(partials: list[float]) -> float:
    """The sum of nonoverlapping `partials`, rounded half to even across all of them: the closing
    step of `math.fsum`."""
    remaining = len(partials)
    if remaining == 0:
        return 0.0
    remaining -= 1
    high = partials[remaining]
    low = 0.0
    while remaining > 0:
        previous = high
        remaining -= 1
        step = partials[remaining]
        high = previous + step
        low = step - (high - previous)
        if low != 0.0:
            break
    below = partials[remaining - 1] if remaining > 0 else 0.0
    if (low < 0.0 and below < 0.0) or (low > 0.0 and below > 0.0):
        doubled = low * 2.0
        candidate = high + doubled
        if doubled == candidate - high:
            high = candidate
    return high


