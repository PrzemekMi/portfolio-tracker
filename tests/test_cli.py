"""Tests for the command-line interface.

``report.build_report`` is stubbed, so these check the CLI's own behaviour — exit codes,
flags, and whether a run that used no network says so — not the arithmetic behind it.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from portfolio_tracker import cli
from portfolio_tracker.providers.base import ProviderError
from portfolio_tracker.store import PortfolioError

# Rich assumes 80 columns when stdout is not a terminal, which truncates market names and
# ids mid-word. Give it room so assertions test content rather than column widths.
runner = CliRunner(env={"COLUMNS": "200"})


@pytest.fixture
def stub_report(monkeypatch, view):
    """Make every reporting command return the shared valued view."""
    calls: list[dict] = []

    async def fake_report(*, offline=False, refresh=False, portfolio_file=None):
        calls.append({"offline": offline, "refresh": refresh, "file": portfolio_file})
        return view

    monkeypatch.setattr(cli.report, "build_report", fake_report)
    return calls


@pytest.fixture
def failing_report(monkeypatch):
    def _install(exc: Exception) -> None:
        async def fail(**_kwargs):
            raise exc

        monkeypatch.setattr(cli.report, "build_report", fail)

    return _install


class TestShow:
    def test_renders_holdings_and_totals(self, stub_report):
        result = runner.invoke(cli.app, ["show"])
        assert result.exit_code == 0
        assert "Apple Inc." in result.stdout
        assert "Gold bars" in result.stdout
        assert "100 g" in result.stdout  # the unit survives into the table
        assert "TOTAL" in result.stdout

    def test_json_output_is_machine_readable(self, stub_report, view):
        result = runner.invoke(cli.app, ["show", "--json"])
        assert result.exit_code == 0

        payload = json.loads(result.stdout)
        assert payload["base_currency"] == "PLN"
        assert payload["cost_base"] == str(view.cost_base)
        assert len(payload["positions"]) == 2

    def test_offline_is_stated_in_the_footer(self, stub_report):
        """A cached run must be distinguishable from a live one at a glance."""
        assert "offline" not in runner.invoke(cli.app, ["show"]).stdout
        result = runner.invoke(cli.app, ["show", "--offline"])
        assert "offline, no network calls" in result.stdout
        assert stub_report[-1]["offline"] is True

    def test_refresh_is_passed_through(self, stub_report):
        runner.invoke(cli.app, ["show", "--refresh"])
        assert stub_report[-1]["refresh"] is True

    def test_lots_flag_shows_individual_purchases(self, stub_report):
        result = runner.invoke(cli.app, ["show", "--lots"])
        assert "buy lots" in result.stdout
        assert "2025-01-02" in result.stdout

    def test_group_by_market(self, stub_report):
        assert "By asset class" in runner.invoke(cli.app, ["show"]).stdout
        assert "By market" in runner.invoke(cli.app, ["show", "--group-by", "market"]).stdout

    def test_bad_group_by_fails_with_advice(self, stub_report):
        result = runner.invoke(cli.app, ["show", "--group-by", "sector"])
        assert result.exit_code == 1
        assert "'kind' or 'market'" in result.output


class TestPrices:
    def test_shows_native_prices_and_units(self, stub_report):
        result = runner.invoke(cli.app, ["prices"])
        assert result.exit_code == 0
        assert "USD" in result.stdout
        assert "gram" in result.stdout
        assert "live" in result.stdout

    def test_offline_marks_the_source_as_cache(self, stub_report):
        result = runner.invoke(cli.app, ["prices", "--offline"])
        assert "cache" in result.stdout
        assert "offline, no network calls" in result.stdout


class TestErrors:
    def test_missing_portfolio_exits_nonzero_with_advice(self, failing_report):
        failing_report(PortfolioError("no portfolio file at data/portfolio.yaml"))
        result = runner.invoke(cli.app, ["show"])
        assert result.exit_code == 1
        assert "no portfolio file" in result.output

    def test_network_failure_is_reported_not_raised(self, failing_report):
        failing_report(ProviderError("yahoo INTC: timed out after 10s"))
        result = runner.invoke(cli.app, ["show"])
        assert result.exit_code == 1
        assert "timed out" in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)


class TestPublicCommands:
    """These read only committed data, so they run against the real files."""

    def test_markets_lists_the_registry_without_holdings(self):
        result = runner.invoke(cli.app, ["markets"])
        assert result.exit_code == 0
        for market_id in ("nasdaq", "nyse", "metals_spot"):
            assert market_id in result.stdout
        assert "quote /" in result.stdout  # the LSE pence divisor is surfaced

    def test_validate_accepts_the_example_portfolio(self):
        from portfolio_tracker.config import get_settings

        result = runner.invoke(
            cli.app, ["validate", "--file", str(get_settings().example_portfolio_file)]
        )
        assert result.exit_code == 0
        assert "valid" in result.stdout

    def test_validate_rejects_an_unknown_market(self, tmp_path):
        bad = tmp_path / "portfolio.yaml"
        bad.write_text(
            "positions:\n"
            "  - id: x\n"
            "    market: mars_exchange\n"
            "    ticker: X\n"
            "    lots: [{date: 2025-01-02, quantity: 1, price: 1, currency: USD}]\n",
            encoding="utf-8",
        )
        result = runner.invoke(cli.app, ["validate", "--file", str(bad)])
        assert result.exit_code == 1
        assert "mars_exchange" in result.output


class TestAdd:
    def test_metal_without_a_unit_is_refused(self, tmp_path):
        """Ambiguous quantities are the one thing that must never be guessed."""
        target = tmp_path / "portfolio.yaml"
        target.write_text("base_currency: PLN\npositions: []\n", encoding="utf-8")

        result = runner.invoke(
            cli.app,
            # fmt: off
            [
                "add", "--market", "metals_spot", "--ticker", "XAU",
                "--qty", "10", "--price", "290", "--file", str(target),
            ],
            # fmt: on
        )
        assert result.exit_code == 1
        assert "--unit gram" in result.output
        assert "XAU" not in target.read_text(encoding="utf-8")

    def test_lot_is_appended_and_defaults_to_the_market_currency(self, tmp_path):
        target = tmp_path / "portfolio.yaml"
        target.write_text("base_currency: PLN\npositions: []\n", encoding="utf-8")

        result = runner.invoke(
            cli.app,
            # fmt: off
            [
                "add", "--market", "gpw", "--ticker", "pko",
                "--qty", "100", "--price", "68.4", "--date", "2026-02-02",
                "--file", str(target),
            ],
            # fmt: on
        )
        assert result.exit_code == 0

        text = target.read_text(encoding="utf-8")
        assert "ticker: PKO" in text  # upper-cased
        assert "currency: PLN" in text  # taken from the market, not guessed

    def test_a_non_numeric_price_is_rejected(self, tmp_path):
        target = tmp_path / "portfolio.yaml"
        target.write_text("base_currency: PLN\npositions: []\n", encoding="utf-8")

        result = runner.invoke(
            cli.app,
            # fmt: off
            [
                "add", "--market", "nasdaq", "--ticker", "AAPL",
                "--qty", "10", "--price", "abc", "--file", str(target),
            ],
            # fmt: on
        )
        assert result.exit_code == 1
        assert "not a number" in result.output
