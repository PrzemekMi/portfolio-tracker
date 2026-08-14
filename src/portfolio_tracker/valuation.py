"""The valuation math.

Deliberately pure: it takes resolved positions, a quote map and an FX resolver, and
returns a :class:`~portfolio_tracker.models.PortfolioView`. No network, no filesystem, no
clock beyond a single injectable ``now``. That is what makes the CLI and the web
dashboard two thin renderers of the *same* numbers rather than two implementations that
drift apart.
"""

from __future__ import annotations

import datetime as dt
from collections import OrderedDict
from decimal import Decimal

from .fx import FxResolver
from .markets import ResolvedPosition
from .models import (
    AssetKind,
    Group,
    PortfolioView,
    Quote,
    ValuedLot,
    ValuedPosition,
    convert_unit_price,
)

#: Money is rounded only for display; all arithmetic runs at full Decimal precision.
_PERCENT = Decimal(100)


def value_position(
    item: ResolvedPosition,
    quote: Quote | None,
    fx: FxResolver,
) -> ValuedPosition:
    """Value one position: cost basis from its lots, market value from its quote."""
    position, market = item.position, item.market
    valued_lots: list[ValuedLot] = []
    gross_cost_base = Decimal(0)  # excludes fees -> used for average buy price
    total_cost_base = Decimal(0)  # includes fees -> used for P/L

    for lot in position.lots:
        rate = fx.on(lot.currency, lot.date)
        fx_rate = rate.rate if rate else Decimal(1)
        if rate is None:
            fx.warnings.append(
                f"{position.id}: no {fx.base} rate for {lot.currency} on {lot.date}; "
                "cost shown unconverted"
            )
        gross_cost_base += lot.gross_cost * fx_rate
        total_cost_base += lot.total_cost * fx_rate
        valued_lots.append(
            ValuedLot(
                lot=lot,
                fx_rate=fx_rate,
                fx_date=rate.as_of if rate else None,
                cost_native=lot.total_cost,
                cost_base=lot.total_cost * fx_rate,
            )
        )

    quantity = position.quantity
    avg_buy_price_base = gross_cost_base / quantity if quantity else Decimal(0)

    # A native-currency average only means something when every lot shares a currency;
    # gold bought partly in PLN and partly in USD has no single native average.
    lot_currencies = {lot.currency for lot in position.lots}
    native_currency = next(iter(lot_currencies)) if len(lot_currencies) == 1 else None
    if native_currency is not None and quantity:
        gross_native = sum((lot.gross_cost for lot in position.lots), Decimal(0))
        avg_buy_price_native = gross_native / quantity
    else:
        avg_buy_price_native = None

    price_native: Decimal | None = None
    price_base: Decimal | None = None
    market_value_base: Decimal | None = None
    pl_base: Decimal | None = None
    pl_pct: Decimal | None = None
    error: str | None = None

    if quote is None:
        error = "no price available"
    else:
        # The registry, not the provider, defines the venue's quoting convention:
        # divisor for pence-quoted venues, and quote_unit for per-ounce metal prices.
        raw_price = quote.price / market.price_divisor
        price_native = convert_unit_price(
            raw_price, quote_unit=market.quote_unit, position_unit=item.unit
        )
        rate = fx.current(market.currency)
        if rate is None:
            error = f"no {fx.base} rate for {market.currency}"
        else:
            price_base = price_native * rate.rate
            market_value_base = quantity * price_base
            pl_base = market_value_base - total_cost_base
            if total_cost_base:
                pl_pct = pl_base / total_cost_base * _PERCENT

        if quote.currency and quote.currency.upper() != market.currency.upper():
            fx.warnings.append(
                f"{position.id}: {quote.source} quoted {quote.symbol} in {quote.currency} "
                f"but markets.yaml says {market.currency} — check the market id"
            )

    return ValuedPosition(
        position_id=position.id,
        ticker=position.ticker,
        display_name=position.display_name,
        market_id=market.id,
        market_name=market.name,
        kind=market.kind,
        unit=item.unit,
        quantity=quantity,
        price_native=price_native,
        quote_currency=market.currency,
        price_base=price_base,
        avg_buy_price_base=avg_buy_price_base,
        avg_buy_price_native=avg_buy_price_native,
        native_currency=native_currency,
        cost_base=total_cost_base,
        market_value_base=market_value_base,
        pl_base=pl_base,
        pl_pct=pl_pct,
        weight_pct=None,  # filled in once the portfolio total is known
        as_of=quote.as_of if quote else None,
        stale=bool(quote and quote.stale),
        lots=valued_lots,
        error=error,
    )


def build_view(
    resolved: list[ResolvedPosition],
    quotes: dict[str, Quote],
    fx: FxResolver,
    *,
    base_currency: str | None = None,
    now: dt.datetime | None = None,
    extra_warnings: list[str] | None = None,
) -> PortfolioView:
    """Value every position and assemble the totals and subtotals."""
    positions = [value_position(item, quotes.get(item.symbol), fx) for item in resolved]

    total_cost = sum((p.cost_base for p in positions), Decimal(0))
    total_value = sum(
        (p.market_value_base for p in positions if p.market_value_base is not None), Decimal(0)
    )
    total_pl = total_value - total_cost
    total_pl_pct = total_pl / total_cost * _PERCENT if total_cost else None

    for position in positions:
        if position.market_value_base is not None and total_value:
            position.weight_pct = position.market_value_base / total_value * _PERCENT

    warnings = list(dict.fromkeys([*fx.warnings, *(extra_warnings or [])]))

    return PortfolioView(
        base_currency=(base_currency or fx.base).upper(),
        generated_at=now or dt.datetime.now(tz=dt.UTC),
        positions=positions,
        cost_base=total_cost,
        market_value_base=total_value,
        pl_base=total_pl,
        pl_pct=total_pl_pct,
        by_market=_group(positions, total_value, key=lambda p: (p.market_id, p.market_name)),
        by_kind=_group(positions, total_value, key=lambda p: (p.kind.value, _kind_label(p.kind))),
        fx_as_of=fx.table_date,
        stale=any(p.stale for p in positions),
        warnings=warnings,
    )


def _kind_label(kind: AssetKind) -> str:
    return {AssetKind.EQUITY: "Equities", AssetKind.METAL: "Precious metals"}.get(kind, str(kind))


def _group(
    positions: list[ValuedPosition],
    total_value: Decimal,
    *,
    key,
) -> list[Group]:
    """Subtotal positions by an arbitrary (key, label) extractor, preserving first-seen order."""
    buckets: OrderedDict[str, dict] = OrderedDict()
    for position in positions:
        bucket_key, label = key(position)
        bucket = buckets.setdefault(
            bucket_key, {"label": label, "cost": Decimal(0), "value": Decimal(0)}
        )
        bucket["cost"] += position.cost_base
        if position.market_value_base is not None:
            bucket["value"] += position.market_value_base

    groups: list[Group] = []
    for bucket_key, bucket in buckets.items():
        cost, value = bucket["cost"], bucket["value"]
        pl = value - cost
        groups.append(
            Group(
                key=bucket_key,
                label=bucket["label"],
                cost_base=cost,
                market_value_base=value,
                pl_base=pl,
                pl_pct=pl / cost * _PERCENT if cost else None,
                weight_pct=value / total_value * _PERCENT if total_value else None,
            )
        )
    groups.sort(key=lambda group: group.market_value_base, reverse=True)
    return groups
