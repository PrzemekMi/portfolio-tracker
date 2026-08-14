"""Tests for reading and writing the private portfolio file."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from portfolio_tracker import store
from portfolio_tracker.models import Unit
from portfolio_tracker.store import PortfolioError

SAMPLE = """\
# My holdings — keep this comment.
base_currency: PLN

positions:
  # Bought after the split.
  - id: apple
    market: nasdaq
    ticker: AAPL
    lots:
      - {date: 2024-05-13, quantity: 12, price: 186.28, currency: USD, fee: 4.95}
"""


@pytest.fixture
def portfolio_file(tmp_path):
    path = tmp_path / "portfolio.yaml"
    path.write_text(SAMPLE, encoding="utf-8")
    return path


def test_load_parses_decimals_without_float_noise(portfolio_file):
    portfolio = store.load(portfolio_file)
    lot = portfolio.positions[0].lots[0]

    assert lot.price == Decimal("186.28")
    assert lot.quantity == Decimal(12)
    assert lot.fee == Decimal("4.95")
    assert lot.gross_cost == Decimal("2235.36")
    assert lot.total_cost == Decimal("2240.31")


def test_missing_file_suggests_init(tmp_path):
    with pytest.raises(PortfolioError, match="finance init"):
        store.load(tmp_path / "nope.yaml")


def test_invalid_file_names_the_offending_field(tmp_path):
    path = tmp_path / "portfolio.yaml"
    path.write_text(
        "positions:\n"
        "  - id: bad\n"
        "    market: nasdaq\n"
        "    ticker: X\n"
        "    lots:\n"
        "      - {date: 2025-01-02, quantity: -5, price: 10, currency: USD}\n",
        encoding="utf-8",
    )
    with pytest.raises(PortfolioError, match="quantity must be positive"):
        store.load(path)


def test_duplicate_position_ids_rejected(tmp_path):
    path = tmp_path / "portfolio.yaml"
    lot = "lots: [{date: 2025-01-02, quantity: 1, price: 1, currency: USD}]"
    path.write_text(
        f"positions:\n"
        f"  - {{id: dup, market: nasdaq, ticker: A, {lot}}}\n"
        f"  - {{id: dup, market: nasdaq, ticker: B, {lot}}}\n",
        encoding="utf-8",
    )
    with pytest.raises(PortfolioError, match="duplicate position id"):
        store.load(path)


def test_add_lot_to_existing_position_preserves_comments(portfolio_file):
    _, created = store.add_lot(
        position_id="apple",
        market="nasdaq",
        ticker="AAPL",
        quantity=Decimal(8),
        price=Decimal("223.41"),
        currency="usd",
        date=dt.date(2025, 1, 20),
        fee=Decimal("4.95"),
        path=portfolio_file,
    )
    text = portfolio_file.read_text(encoding="utf-8")

    assert created is False
    assert "# My holdings — keep this comment." in text
    assert "# Bought after the split." in text

    portfolio = store.load(portfolio_file)
    assert len(portfolio.positions[0].lots) == 2
    new_lot = portfolio.positions[0].lots[1]
    assert new_lot.price == Decimal("223.41")
    assert new_lot.currency == "USD"  # normalised on the way in
    assert portfolio.positions[0].quantity == Decimal(20)


def test_add_lot_creates_new_position(portfolio_file):
    _, created = store.add_lot(
        position_id="gold",
        market="metals_spot",
        ticker="xau",
        quantity=Decimal(100),
        price=Decimal("290.00"),
        currency="PLN",
        date=dt.date(2024, 11, 4),
        name="Gold bars",
        unit=Unit.GRAM,
        path=portfolio_file,
    )
    assert created is True

    portfolio = store.load(portfolio_file)
    gold = next(p for p in portfolio.positions if p.id == "gold")
    assert gold.ticker == "XAU"  # upper-cased
    assert gold.unit is Unit.GRAM
    assert gold.name == "Gold bars"
    assert gold.lots[0].fee == Decimal(0)


def test_appended_position_is_separated_by_a_blank_line(portfolio_file):
    store.add_lot(
        position_id="gold",
        market="metals_spot",
        ticker="XAU",
        quantity=Decimal(100),
        price=Decimal("290.00"),
        currency="PLN",
        date=dt.date(2024, 11, 4),
        unit=Unit.GRAM,
        path=portfolio_file,
    )
    text = portfolio_file.read_text(encoding="utf-8")
    assert "\n\n  - id: gold\n" in text


def test_add_lot_rejects_id_reuse_for_a_different_instrument(portfolio_file):
    with pytest.raises(PortfolioError, match="already exists as AAPL"):
        store.add_lot(
            position_id="apple",
            market="nasdaq",
            ticker="MSFT",
            quantity=Decimal(1),
            price=Decimal(1),
            currency="USD",
            date=dt.date(2025, 1, 2),
            path=portfolio_file,
        )


def test_add_lot_keeps_a_backup(portfolio_file):
    store.add_lot(
        position_id="apple",
        market="nasdaq",
        ticker="AAPL",
        quantity=Decimal(1),
        price=Decimal(1),
        currency="USD",
        date=dt.date(2025, 1, 2),
        path=portfolio_file,
    )
    backup = portfolio_file.with_suffix(".yaml.bak")
    assert backup.is_file()
    assert "quantity: 12" in backup.read_text(encoding="utf-8")


def test_failed_write_leaves_no_temp_files(portfolio_file, monkeypatch):
    """An invalid edit must be rejected before touching the real file."""
    original = portfolio_file.read_text(encoding="utf-8")
    with pytest.raises(PortfolioError):
        store.add_lot(
            position_id="apple",
            market="nasdaq",
            ticker="AAPL",
            quantity=Decimal(0),  # invalid: quantity must be positive
            price=Decimal(1),
            currency="USD",
            date=dt.date(2025, 1, 2),
            path=portfolio_file,
        )
    assert portfolio_file.read_text(encoding="utf-8") == original
    assert not list(portfolio_file.parent.glob("*.tmp"))


def test_init_from_example_refuses_to_clobber(tmp_path):
    target = tmp_path / "portfolio.yaml"
    target.write_text("base_currency: PLN\npositions: []\n", encoding="utf-8")
    with pytest.raises(PortfolioError, match="--force"):
        store.init_from_example(target)
