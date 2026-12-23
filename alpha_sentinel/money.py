"""Fixed-point decimal helpers. Accounting never touches binary floats."""
from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal, localcontext

ZERO = Decimal(0)
ONE = Decimal(1)
CASH_Q = Decimal("0.00000001")


def D(x) -> Decimal:
    """Convert exactly as printed. Floats (research candles) go through repr."""
    if isinstance(x, Decimal):
        return x
    if isinstance(x, float):
        x = repr(float(x))  # numpy floats repr differently
    d = Decimal(str(x))
    if not d.is_finite():
        raise ValueError(f"non-finite amount: {x}")
    return d


def cash(x: Decimal) -> Decimal:
    return x.quantize(CASH_Q, rounding=ROUND_HALF_EVEN)


def cash_against(x: Decimal) -> Decimal:
    """Round a credit or debit in the direction that is worse for the account."""
    return x.quantize(CASH_Q, rounding=ROUND_FLOOR)


def _step(x: Decimal, step: Decimal, rounding) -> Decimal:
    if step <= 0:
        raise ValueError("step must be positive")
    with localcontext() as ctx:
        ctx.prec = 40
        return (x / step).to_integral_value(rounding=rounding) * step


def floor_step(x: Decimal, step: Decimal) -> Decimal:
    return _step(x, step, ROUND_DOWN if x >= 0 else ROUND_FLOOR)


def ceil_step(x: Decimal, step: Decimal) -> Decimal:
    return _step(x, step, ROUND_CEILING)


def s(x: Decimal) -> str:
    """Canonical text form for storage."""
    return format(x, "f")
