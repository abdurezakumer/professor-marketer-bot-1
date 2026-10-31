from __future__ import annotations

from decimal import Decimal


def percentage_rate(numerator: int | Decimal, denominator: int | Decimal, precision: int = 2) -> Decimal | None:
    if denominator == 0:
        return None
    quantum = Decimal(1).scaleb(-precision)
    return (Decimal(numerator) * Decimal(100) / Decimal(denominator)).quantize(quantum)
