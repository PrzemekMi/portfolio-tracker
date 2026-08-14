"""Number formatting shared by the CLI and the web dashboard.

One implementation so a figure reads identically in the terminal and the browser.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from .models import Unit

#: Thousands are separated by a space: 52 723.37. Unambiguous whether you read the
#: decimal point as a dot (US) or a comma (PL).
_THOUSANDS = " "

#: Placeholder for "no value". ASCII on purpose: an em dash turns into a replacement
#: character in Windows consoles running a legacy code page.
DASH = "-"

_UNIT_SUFFIX = {Unit.GRAM: "g", Unit.TROY_OUNCE: "oz t", Unit.SHARE: ""}


def quantize(value: Decimal, places: int = 2) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def money(value: Decimal | None, *, places: int = 2, dash: str = DASH) -> str:
    """Format an amount, e.g. ``Decimal("52723.366")`` -> ``"52 723.37"``."""
    if value is None:
        return dash
    return f"{quantize(value, places):,.{places}f}".replace(",", _THOUSANDS)


def signed_money(value: Decimal | None, *, places: int = 2, dash: str = DASH) -> str:
    if value is None:
        return dash
    sign = "+" if value > 0 else ""
    return f"{sign}{money(value, places=places)}"


def percent(
    value: Decimal | None, *, places: int = 2, signed: bool = True, dash: str = DASH
) -> str:
    """Signed for gains and losses; unsigned for shares of a whole, where "+84%" reads wrong."""
    if value is None:
        return dash
    sign = "+" if signed and value > 0 else ""
    return f"{sign}{quantize(value, places):.{places}f}%"


def quantity(value: Decimal, unit: Unit = Unit.SHARE) -> str:
    """Trim pointless zeros — "12" not "12.0000", but keep "0.5"."""
    trimmed = value.normalize()
    if trimmed == trimmed.to_integral_value():
        trimmed = trimmed.to_integral_value()
    text = f"{trimmed:,f}".replace(",", _THOUSANDS)
    suffix = _UNIT_SUFFIX.get(unit, "")
    return f"{text} {suffix}".strip() if suffix else text


def price(value: Decimal | None, *, dash: str = DASH) -> str:
    """Prices need more precision than totals — a gram of silver costs about 3.35 PLN."""
    if value is None:
        return dash
    places = 2 if abs(value) >= 1 else 4
    return money(value, places=places)


def pl_style(value: Decimal | None) -> str:
    """Rich style / CSS class stem for a gain or loss."""
    if value is None or value == 0:
        return "dim"
    return "green" if value > 0 else "red"
