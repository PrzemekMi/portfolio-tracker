"""Domain types for holdings, quotes and the valued portfolio view.

Money is ``Decimal`` everywhere — never ``float``. YAML gives us floats, so every
monetary field runs through :func:`_to_decimal`, which goes via ``str`` so that
``21.50`` becomes ``Decimal("21.5")`` rather than ``Decimal("21.49999999999999928946...")``.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

#: Exactly 31.1034768 g by definition. The single source of truth for metal conversions.
GRAMS_PER_TROY_OUNCE = Decimal("31.1034768")


def _to_decimal(value: Any) -> Any:
    """Coerce YAML/JSON scalars to Decimal without inheriting binary-float noise."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    if isinstance(value, str) and value.strip():
        return Decimal(value.strip())
    return value


Money = Annotated[Decimal, BeforeValidator(_to_decimal)]


class AssetKind(StrEnum):
    EQUITY = "equity"
    METAL = "metal"


class Unit(StrEnum):
    """What one unit of quantity means."""

    SHARE = "share"
    GRAM = "gram"
    TROY_OUNCE = "troy_ounce"


#: Weight of one unit in grams. ``SHARE`` is not a weight, so it has no entry and any
#: attempt to convert between shares and weights raises instead of silently guessing.
_GRAMS: dict[Unit, Decimal] = {
    Unit.GRAM: Decimal(1),
    Unit.TROY_OUNCE: GRAMS_PER_TROY_OUNCE,
}


def convert_unit_price(price: Decimal, *, quote_unit: Unit, position_unit: Unit) -> Decimal:
    """Restate a price quoted per ``quote_unit`` as a price per ``position_unit``.

    Spot metal APIs quote per troy ounce while bullion is usually held in grams, so this
    is the conversion that stands between "100 g of gold" and a sane valuation.
    """
    if quote_unit == position_unit:
        return price
    if quote_unit not in _GRAMS or position_unit not in _GRAMS:
        raise ValueError(
            f"cannot convert a price quoted per {quote_unit} to a price per {position_unit}: "
            "shares and weights are not interchangeable"
        )
    return price * (_GRAMS[position_unit] / _GRAMS[quote_unit])


class Market(BaseModel):
    """One entry from ``data/markets.yaml`` — public, holding-agnostic venue metadata."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    provider: str
    symbol_template: str
    currency: str
    kind: AssetKind = AssetKind.EQUITY
    price_divisor: Money = Decimal(1)
    quote_unit: Unit = Unit.SHARE

    @field_validator("price_divisor")
    @classmethod
    def _positive_divisor(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("price_divisor must be positive")
        return value

    def symbol_for(self, ticker: str) -> str:
        """Build the provider-specific symbol, e.g. ``NOVO-B`` -> ``NOVO-B.CO``."""
        return self.symbol_template.format(ticker=ticker)


class Lot(BaseModel):
    """A single purchase. Positions are made of one or more of these."""

    model_config = ConfigDict(frozen=True)

    date: dt.date
    quantity: Money
    price: Money
    currency: str
    fee: Money = Decimal(0)
    note: str | None = None

    @field_validator("quantity")
    @classmethod
    def _positive_quantity(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("lot quantity must be positive")
        return value

    @field_validator("price", "fee")
    @classmethod
    def _non_negative(cls, value: Decimal) -> Decimal:
        if value < 0:
            raise ValueError("price and fee must not be negative")
        return value

    @field_validator("currency")
    @classmethod
    def _currency_code(cls, value: str) -> str:
        code = value.strip().upper()
        if len(code) != 3:
            raise ValueError(f"currency must be a 3-letter code, got {value!r}")
        return code

    @property
    def gross_cost(self) -> Decimal:
        """quantity x price, excluding fees — the "buy price" side of the ledger."""
        return self.quantity * self.price

    @property
    def total_cost(self) -> Decimal:
        """What actually left your account: quantity x price + fee."""
        return self.gross_cost + self.fee


class Position(BaseModel):
    """One instrument you hold, with the lots that built it up."""

    id: str
    market: str
    ticker: str
    name: str | None = None
    unit: Unit | None = None
    lots: list[Lot] = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def _slug(cls, value: str) -> str:
        slug = value.strip()
        if not slug:
            raise ValueError("position id must not be empty")
        return slug

    @property
    def display_name(self) -> str:
        return self.name or self.ticker

    @property
    def quantity(self) -> Decimal:
        return sum((lot.quantity for lot in self.lots), Decimal(0))

    def unit_for(self, market: Market) -> Unit:
        """The position's own unit, defaulting to whatever the venue quotes in."""
        return self.unit or market.quote_unit


class Portfolio(BaseModel):
    """The private file: ``data/portfolio.yaml``."""

    base_currency: str = "PLN"
    positions: list[Position] = Field(default_factory=list)

    @field_validator("base_currency")
    @classmethod
    def _currency_code(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("positions")
    @classmethod
    def _unique_ids(cls, value: list[Position]) -> list[Position]:
        seen: set[str] = set()
        for position in value:
            if position.id in seen:
                raise ValueError(f"duplicate position id {position.id!r}")
            seen.add(position.id)
        return value


class Quote(BaseModel):
    """A current price for one provider symbol."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    price: Money
    currency: str
    as_of: dt.datetime
    source: str
    #: True when the price came from cache rather than a live fetch.
    stale: bool = False

    def with_stale(self, stale: bool) -> Quote:
        return self.model_copy(update={"stale": stale})


class FxRate(BaseModel):
    """One currency -> base-currency rate, with the date the rate applies to."""

    model_config = ConfigDict(frozen=True)

    currency: str
    base: str
    rate: Money
    as_of: dt.date
    source: str


# --------------------------------------------------------------------------------------
# Valued view — everything below is produced by valuation.py and consumed by the CLI
# and the web dashboard. Neither of those does arithmetic of its own.
# --------------------------------------------------------------------------------------


class ValuedLot(BaseModel):
    lot: Lot
    #: FX rate used for this lot's cost, taken from the lot's own purchase date.
    fx_rate: Money
    fx_date: dt.date | None
    cost_native: Money
    cost_base: Money


class ValuedPosition(BaseModel):
    position_id: str
    ticker: str
    display_name: str
    market_id: str
    market_name: str
    kind: AssetKind
    unit: Unit

    quantity: Money
    #: Current price per position unit, in the quote currency.
    price_native: Money | None
    quote_currency: str
    #: Same price converted to the base currency.
    price_base: Money | None
    #: Weighted-average buy price per unit in the base currency, fees excluded.
    avg_buy_price_base: Money
    #: Native-currency average, only meaningful when every lot shares one currency.
    avg_buy_price_native: Money | None
    native_currency: str | None

    cost_base: Money
    market_value_base: Money | None
    pl_base: Money | None
    pl_pct: Money | None
    weight_pct: Money | None

    as_of: dt.datetime | None
    stale: bool
    lots: list[ValuedLot]
    #: Set when no price could be obtained; the position still shows its cost basis.
    error: str | None = None


class Group(BaseModel):
    """A subtotal — by market or by asset kind."""

    key: str
    label: str
    cost_base: Money
    market_value_base: Money
    pl_base: Money
    pl_pct: Money | None
    weight_pct: Money | None


class PortfolioView(BaseModel):
    base_currency: str
    generated_at: dt.datetime
    positions: list[ValuedPosition]

    cost_base: Money
    market_value_base: Money
    pl_base: Money
    pl_pct: Money | None

    by_market: list[Group]
    by_kind: list[Group]

    fx_as_of: dt.date | None
    #: True when any position was priced from cache.
    stale: bool
    warnings: list[str] = Field(default_factory=list)
