"""Shared fixtures.

The FX stub matters: it lets the valuation tests pin exact rates, so a failure means the
arithmetic is wrong rather than that the zloty moved.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from portfolio_tracker.markets import resolve
from portfolio_tracker.models import FxRate, Market, Position, Quote
from portfolio_tracker.valuation import build_view

TODAY = dt.date(2026, 8, 11)
NOW = dt.datetime(2026, 8, 11, 12, 0, tzinfo=dt.UTC)


class StubFx:
    """Stands in for FxResolver with fixed rates. Same surface valuation.py uses."""

    def __init__(
        self,
        base: str = "PLN",
        current: dict[str, str] | None = None,
        historical: dict[tuple[str, dt.date], str] | None = None,
    ) -> None:
        self.base = base.upper()
        self.warnings: list[str] = []
        self.table_date = TODAY
        self._current = {k.upper(): Decimal(v) for k, v in (current or {}).items()}
        self._historical = {
            (k[0].upper(), k[1]): Decimal(v) for k, v in (historical or {}).items()
        }

    def current(self, currency: str) -> FxRate | None:
        code = currency.upper()
        if code == self.base:
            return FxRate(
                currency=code, base=self.base, rate=Decimal(1), as_of=TODAY, source="identity"
            )
        rate = self._current.get(code)
        if rate is None:
            return None
        return FxRate(currency=code, base=self.base, rate=rate, as_of=TODAY, source="stub")

    def on(self, currency: str, date: dt.date) -> FxRate | None:
        code = currency.upper()
        if code == self.base:
            return FxRate(
                currency=code, base=self.base, rate=Decimal(1), as_of=date, source="identity"
            )
        rate = self._historical.get((code, date))
        if rate is None:
            fallback = self.current(code)
            if fallback is not None:
                self.warnings.append(f"{code} on {date}: fell back to current rate")
            return fallback
        return FxRate(currency=code, base=self.base, rate=rate, as_of=date, source="stub")


@pytest.fixture
def stub_fx():
    return StubFx


@pytest.fixture
def markets() -> dict[str, Market]:
    """A minimal registry, independent of data/markets.yaml so tests stay hermetic."""
    entries = [
        Market(
            id="nasdaq",
            name="NASDAQ",
            provider="yahoo",
            symbol_template="{ticker}",
            currency="USD",
        ),
        Market(
            id="xcse",
            name="Nasdaq Copenhagen",
            provider="yahoo",
            symbol_template="{ticker}.CO",
            currency="DKK",
        ),
        Market(
            id="lse",
            name="London Stock Exchange",
            provider="yahoo",
            symbol_template="{ticker}.L",
            currency="GBP",
            price_divisor=Decimal(100),
        ),
        Market(
            id="metals_spot",
            name="Precious metals (spot)",
            provider="metals",
            symbol_template="{ticker}",
            currency="USD",
            kind="metal",
            quote_unit="troy_ounce",
        ),
    ]
    return {market.id: market for market in entries}


@pytest.fixture
def make_position():
    def _make(**kwargs) -> Position:
        payload = {
            "id": "test",
            "market": "nasdaq",
            "ticker": "TEST",
            "lots": [
                {"date": dt.date(2025, 1, 2), "quantity": 10, "price": 100, "currency": "USD"}
            ],
        }
        payload.update(kwargs)
        return Position.model_validate(payload)

    return _make


@pytest.fixture
def view(markets, make_position, stub_fx):
    """A valued two-position portfolio: a US equity and gold held in grams.

    Shared by the CLI and web tests, which both need a realistic view without a network.
    """
    positions = [
        make_position(
            id="apple",
            ticker="AAPL",
            name="Apple Inc.",
            lots=[{"date": dt.date(2025, 1, 2), "quantity": 10, "price": 200, "currency": "USD"}],
        ),
        make_position(
            id="gold-bars",
            market="metals_spot",
            ticker="XAU",
            name="Gold bars",
            unit="gram",
            lots=[{"date": dt.date(2025, 1, 2), "quantity": 100, "price": 290, "currency": "PLN"}],
        ),
    ]
    resolved = [resolve(position, markets) for position in positions]
    quotes = {
        "AAPL": Quote(
            symbol="AAPL", price=Decimal(250), currency="USD", as_of=NOW, source="yahoo"
        ),
        "XAU": Quote(
            symbol="XAU", price=Decimal(4400), currency="USD", as_of=NOW, source="metals"
        ),
    }
    return build_view(
        resolved, quotes, stub_fx(current={"USD": "4.0"}), base_currency="PLN", now=NOW
    )
