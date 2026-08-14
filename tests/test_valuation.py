"""Tests for the valuation arithmetic.

Expected figures are computed by hand and hardcoded rather than re-derived from the
production formula — a test that recomputes the code under test proves nothing.
"""

from __future__ import annotations

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

import pytest

from portfolio_tracker.markets import resolve
from portfolio_tracker.models import GRAMS_PER_TROY_OUNCE, Quote, Unit
from portfolio_tracker.valuation import build_view, value_position


def money(value: Decimal | None) -> Decimal:
    assert value is not None
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def quote(symbol: str, price: str, currency: str = "USD", *, stale: bool = False) -> Quote:
    return Quote(
        symbol=symbol,
        price=Decimal(price),
        currency=currency,
        as_of=dt.datetime(2026, 8, 11, 13, 0, tzinfo=dt.UTC),
        source="test",
        stale=stale,
    )


def test_weighted_average_and_per_lot_fx(markets, make_position, stub_fx):
    """Two lots, different prices, different FX rates on their purchase dates."""
    position = make_position(
        ticker="AAPL",
        lots=[
            {
                "date": dt.date(2024, 5, 13),
                "quantity": 12,
                "price": "186.28",
                "currency": "USD",
                "fee": "4.95",
            },
            {
                "date": dt.date(2025, 1, 20),
                "quantity": 8,
                "price": "223.41",
                "currency": "USD",
                "fee": "4.95",
            },
        ],
    )
    fx = stub_fx(
        current={"USD": "4.2"},
        historical={("USD", dt.date(2024, 5, 13)): "4.0", ("USD", dt.date(2025, 1, 20)): "4.1"},
    )
    valued = value_position(resolve(position, markets), quote("AAPL", "250"), fx)

    assert valued.quantity == Decimal(20)
    # 12*186.28*4.0 + 8*223.41*4.1 = 8941.44 + 7327.848 = 16269.288 over 20 units
    assert money(valued.avg_buy_price_base) == Decimal("813.46")
    # fees included: (2235.36+4.95)*4.0 + (1787.28+4.95)*4.1
    assert money(valued.cost_base) == Decimal("16309.38")
    assert money(valued.market_value_base) == Decimal("21000.00")
    assert money(valued.pl_base) == Decimal("4690.62")
    assert money(valued.pl_pct) == Decimal("28.76")
    # Native average is meaningful here: every lot is USD. (12*186.28+8*223.41)/20
    assert money(valued.avg_buy_price_native) == Decimal("201.13")
    assert valued.native_currency == "USD"
    assert valued.error is None
    # Both lot dates had an explicit rate, so nothing fell back to today's rate.
    assert fx.warnings == []


def test_physical_gold_in_grams_uses_troy_ounce_conversion(markets, make_position, stub_fx):
    """100 g of gold against a 4400 USD/oz spot quote at 3.727 PLN/USD."""
    position = make_position(
        id="gold",
        market="metals_spot",
        ticker="XAU",
        unit="gram",
        lots=[
            {
                "date": dt.date(2024, 11, 4),
                "quantity": 100,
                "price": "290.00",
                "currency": "PLN",
            }
        ],
    )
    fx = stub_fx(current={"USD": "3.727"})
    valued = value_position(resolve(position, markets), quote("XAU", "4400"), fx)

    assert valued.unit is Unit.GRAM
    # 4400 / 31.1034768 = 141.4632849... USD per gram
    assert money(valued.price_native) == Decimal("141.46")
    # 100 g * 141.4632849 USD * 3.727 PLN/USD = 52723.366...
    assert money(valued.market_value_base) == Decimal("52723.37")
    # Bought in PLN, so cost needs no conversion: 100 * 290
    assert money(valued.cost_base) == Decimal("29000.00")
    assert money(valued.pl_base) == Decimal("23723.37")


def test_troy_ounce_position_needs_no_conversion(markets, make_position, stub_fx):
    position = make_position(
        id="pd",
        market="metals_spot",
        ticker="XPD",
        unit="troy_ounce",
        lots=[
            {"date": dt.date(2025, 7, 22), "quantity": 2, "price": "1180", "currency": "USD"}
        ],
    )
    fx = stub_fx(current={"USD": "4.0"}, historical={("USD", dt.date(2025, 7, 22)): "3.8"})
    valued = value_position(resolve(position, markets), quote("XPD", "1500"), fx)

    assert money(valued.price_native) == Decimal("1500.00")
    assert money(valued.market_value_base) == Decimal("12000.00")  # 2 * 1500 * 4.0
    assert money(valued.cost_base) == Decimal("8968.00")  # 2 * 1180 * 3.8


def test_gram_and_ounce_prices_are_consistent(markets, make_position, stub_fx):
    """One ounce and 31.1034768 g of the same metal must be worth the same."""
    common = {"market": "metals_spot", "ticker": "XAU"}
    fx = stub_fx(current={"USD": "4.0"})

    in_ounces = make_position(
        id="oz",
        unit="troy_ounce",
        lots=[{"date": dt.date(2025, 1, 2), "quantity": 1, "price": 1, "currency": "USD"}],
        **common,
    )
    in_grams = make_position(
        id="g",
        unit="gram",
        lots=[
            {
                "date": dt.date(2025, 1, 2),
                "quantity": GRAMS_PER_TROY_OUNCE,
                "price": 1,
                "currency": "USD",
            }
        ],
        **common,
    )

    ounce_value = value_position(resolve(in_ounces, markets), quote("XAU", "4400"), fx)
    gram_value = value_position(resolve(in_grams, markets), quote("XAU", "4400"), fx)
    assert money(ounce_value.market_value_base) == money(gram_value.market_value_base)


def test_lse_pence_divisor(markets, make_position, stub_fx):
    """Yahoo quotes London in pence; without price_divisor this reads 100x too high."""
    position = make_position(
        id="lloyds",
        market="lse",
        ticker="LLOY",
        lots=[{"date": dt.date(2025, 3, 3), "quantity": 100, "price": "0.55", "currency": "GBP"}],
    )
    fx = stub_fx(current={"GBP": "5.0"}, historical={("GBP", dt.date(2025, 3, 3)): "5.0"})
    valued = value_position(resolve(position, markets), quote("LLOY.L", "62.5", "GBP"), fx)

    assert money(valued.price_native) == Decimal("0.63")  # 62.5 pence -> 0.625 GBP
    assert money(valued.market_value_base) == Decimal("312.50")  # 100 * 0.625 * 5.0


def test_mixed_lot_currencies_have_no_native_average(markets, make_position, stub_fx):
    position = make_position(
        id="gold",
        market="metals_spot",
        ticker="XAU",
        unit="gram",
        lots=[
            {"date": dt.date(2024, 11, 4), "quantity": 50, "price": "290", "currency": "PLN"},
            {"date": dt.date(2025, 2, 10), "quantity": 50, "price": "78", "currency": "USD"},
        ],
    )
    fx = stub_fx(current={"USD": "4.0"}, historical={("USD", dt.date(2025, 2, 10)): "3.9"})
    valued = value_position(resolve(position, markets), quote("XAU", "4400"), fx)

    assert valued.native_currency is None
    assert valued.avg_buy_price_native is None
    # Base-currency average is still well defined: (50*290 + 50*78*3.9) / 100
    assert money(valued.avg_buy_price_base) == Decimal("297.10")


def test_missing_price_keeps_cost_basis_and_reports_error(markets, make_position, stub_fx):
    position = make_position()
    valued = value_position(resolve(position, markets), None, stub_fx(current={"USD": "4.0"}))

    assert valued.error == "no price available"
    assert valued.market_value_base is None
    assert valued.pl_base is None
    assert valued.cost_base > 0  # the position does not vanish from the report


def test_missing_fx_rate_reports_error(markets, make_position, stub_fx):
    valued = value_position(resolve(make_position(), markets), quote("TEST", "100"), stub_fx())
    assert valued.error == "no PLN rate for USD"
    assert valued.market_value_base is None


def test_currency_mismatch_warns(markets, make_position, stub_fx):
    """A wrong market id usually shows up as the provider quoting an unexpected currency."""
    fx = stub_fx(current={"USD": "4.0", "DKK": "0.58"})
    position = make_position(id="novo", market="xcse", ticker="NOVO-B")
    value_position(resolve(position, markets), quote("NOVO-B.CO", "300", "USD"), fx)

    assert any("but markets.yaml says DKK" in warning for warning in fx.warnings)


def test_fx_fallback_to_current_rate_warns(markets, make_position, stub_fx):
    fx = stub_fx(current={"USD": "4.0"})  # no historical rate registered
    value_position(resolve(make_position(), markets), quote("TEST", "100"), fx)
    assert any("fell back to current rate" in warning for warning in fx.warnings)


def test_zero_fee_default(markets, make_position, stub_fx):
    position = make_position(
        lots=[{"date": dt.date(2025, 1, 2), "quantity": 10, "price": 100, "currency": "USD"}]
    )
    fx = stub_fx(current={"USD": "4.0"}, historical={("USD", dt.date(2025, 1, 2)): "4.0"})
    valued = value_position(resolve(position, markets), quote("TEST", "100"), fx)
    assert money(valued.cost_base) == Decimal("4000.00")
    assert money(valued.pl_base) == Decimal("0.00")


class TestPortfolioView:
    @pytest.fixture
    def view(self, markets, make_position, stub_fx):
        equity = make_position(
            id="apple", ticker="AAPL", market="nasdaq",
            lots=[{"date": dt.date(2025, 1, 2), "quantity": 10, "price": 100, "currency": "USD"}],
        )
        metal = make_position(
            id="gold", ticker="XAU", market="metals_spot", unit="troy_ounce",
            lots=[{"date": dt.date(2025, 1, 2), "quantity": 1, "price": 2000, "currency": "USD"}],
        )
        fx = stub_fx(current={"USD": "4.0"}, historical={("USD", dt.date(2025, 1, 2)): "4.0"})
        resolved = [resolve(equity, markets), resolve(metal, markets)]
        quotes = {"AAPL": quote("AAPL", "150"), "XAU": quote("XAU", "3000")}
        return build_view(resolved, quotes, fx, now=dt.datetime(2026, 8, 11, tzinfo=dt.UTC))

    def test_totals(self, view):
        # cost: 10*100*4 + 1*2000*4 = 4000 + 8000 = 12000
        # value: 10*150*4 + 1*3000*4 = 6000 + 12000 = 18000
        assert money(view.cost_base) == Decimal("12000.00")
        assert money(view.market_value_base) == Decimal("18000.00")
        assert money(view.pl_base) == Decimal("6000.00")
        assert money(view.pl_pct) == Decimal("50.00")

    def test_weights_sum_to_100(self, view):
        weights = [p.weight_pct for p in view.positions]
        assert all(weight is not None for weight in weights)
        assert money(sum(weights, Decimal(0))) == Decimal("100.00")

    def test_grouping_by_kind(self, view):
        by_kind = {group.key: group for group in view.by_kind}
        assert set(by_kind) == {"equity", "metal"}
        assert money(by_kind["metal"].market_value_base) == Decimal("12000.00")
        assert money(by_kind["metal"].weight_pct) == Decimal("66.67")
        assert by_kind["metal"].label == "Precious metals"

    def test_groups_sorted_by_value_descending(self, view):
        values = [group.market_value_base for group in view.by_market]
        assert values == sorted(values, reverse=True)


def test_stale_quote_marks_view(markets, make_position, stub_fx):
    fx = stub_fx(current={"USD": "4.0"})
    resolved = [resolve(make_position(), markets)]
    view = build_view(resolved, {"TEST": quote("TEST", "100", stale=True)}, fx)
    assert view.stale is True
    assert view.positions[0].stale is True


def test_empty_portfolio_does_not_divide_by_zero(stub_fx):
    view = build_view([], {}, stub_fx())
    assert view.cost_base == Decimal(0)
    assert view.market_value_base == Decimal(0)
    assert view.pl_pct is None
    assert view.positions == []
