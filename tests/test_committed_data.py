"""Guards on the two files this repo publishes.

If these fail, a public commit is either broken or leaking.
"""

from __future__ import annotations

import pytest

from portfolio_tracker.config import get_settings
from portfolio_tracker.markets import load_markets, resolve_all
from portfolio_tracker.models import AssetKind, Unit
from portfolio_tracker.providers.registry import provider_names
from portfolio_tracker.store import load


@pytest.fixture(scope="module")
def registry():
    return load_markets()


def test_markets_registry_parses(registry):
    assert "nasdaq" in registry
    assert "nyse" in registry
    assert "metals_spot" in registry


def test_every_market_names_a_real_provider(registry):
    known = set(provider_names())
    for market in registry.values():
        assert market.provider in known, f"{market.id} names unknown provider {market.provider}"


def test_every_symbol_template_uses_the_ticker_placeholder(registry):
    for market in registry.values():
        assert "{ticker}" in market.symbol_template, market.id


def test_metal_markets_quote_per_ounce(registry):
    for market in registry.values():
        if market.kind is AssetKind.METAL:
            assert market.quote_unit is Unit.TROY_OUNCE, market.id


def test_lse_keeps_its_pence_divisor(registry):
    assert registry["lse"].price_divisor == 100


def test_example_portfolio_is_valid_and_resolves(registry):
    portfolio = load(get_settings().example_portfolio_file)
    assert portfolio.positions
    resolve_all(portfolio.positions, registry)  # raises if any market id is unknown


def test_example_portfolio_exercises_both_asset_kinds(registry):
    portfolio = load(get_settings().example_portfolio_file)
    kinds = {registry[position.market].kind for position in portfolio.positions}
    assert kinds == {AssetKind.EQUITY, AssetKind.METAL}


def test_example_portfolio_has_a_multi_lot_position(registry):
    """The example has to demonstrate lots, or nobody will discover the feature."""
    portfolio = load(get_settings().example_portfolio_file)
    assert any(len(position.lots) > 1 for position in portfolio.positions)


def test_example_portfolio_has_a_gram_denominated_metal(registry):
    portfolio = load(get_settings().example_portfolio_file)
    assert any(position.unit is Unit.GRAM for position in portfolio.positions)
