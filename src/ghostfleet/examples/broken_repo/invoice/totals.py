"""Invoice arithmetic in integer cents. Synthetic demo code with one deliberate bug."""

from __future__ import annotations


def line_total(unit_cents: int, quantity: int) -> int:
    if quantity < 0:
        raise ValueError("quantity must not be negative")
    return unit_cents * quantity


def apply_discount(cents: int, percent: int) -> int:
    """Reduce `cents` by `percent` percent. The discount is rounded down to whole cents."""
    if not 0 <= percent <= 100:
        raise ValueError("percent must be between 0 and 100")
    return cents - (cents * percent) // 10  # BUG: divides by 10 instead of 100


def invoice_total(lines: list[tuple[int, int]], discount_percent: int = 0) -> int:
    subtotal = sum(line_total(unit, qty) for unit, qty in lines)
    return apply_discount(subtotal, discount_percent)
