"""Tests for the read-only dashboard.

``report.build_report`` is stubbed out, so these exercise the web layer alone: routing,
rendering, error mapping and the loopback guard. The numbers themselves are covered in
test_valuation.py.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from portfolio_tracker import api
from portfolio_tracker.providers.base import ProviderError
from portfolio_tracker.store import PortfolioError


@pytest.fixture
def client(view, monkeypatch):
    async def fake_report(*, offline=False, refresh=False, portfolio_file=None):
        return view

    monkeypatch.setattr(api.report, "build_report", fake_report)
    return TestClient(api.app)


@pytest.fixture
def broken_client(monkeypatch):
    def _make(exc: Exception) -> TestClient:
        async def fail(**_kwargs):
            raise exc

        monkeypatch.setattr(api.report, "build_report", fail)
        return TestClient(api.app, raise_server_exceptions=False)

    return _make


class TestDashboard:
    def test_renders_holdings_and_totals(self, client, view):
        response = client.get("/")
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]

        body = response.text
        assert "Apple Inc." in body
        assert "Gold bars" in body
        assert "AAPL @ NASDAQ" in body
        # Grams, not ounces: the unit has to survive into the page.
        assert "100 g" in body
        assert "Precious metals" in body  # the by-kind subtotal

    def test_group_by_market_switches_the_subtotal_table(self, client):
        assert "Asset class" in client.get("/").text
        market_view = client.get("/?group_by=market").text
        assert "NASDAQ" in market_view
        assert "By market" in market_view

    def test_rejects_an_unknown_group_by(self, client):
        assert client.get("/?group_by=sector").status_code == 422

    def test_no_form_or_write_path_is_exposed(self, client):
        """A read-only dashboard should offer the browser no way to change anything."""
        body = client.get("/").text.lower()
        assert "<form" not in body
        assert "<input" not in body

        for method in ("post", "put", "patch", "delete"):
            assert getattr(client, method)("/").status_code == 405

    def test_stylesheet_is_served(self, client):
        response = client.get("/static/style.css")
        assert response.status_code == 200
        assert "--bg" in response.text


class TestJson:
    def test_portfolio_matches_the_view(self, client, view):
        payload = client.get("/api/portfolio").json()
        assert payload["base_currency"] == "PLN"
        assert payload["cost_base"] == str(view.cost_base)
        assert {p["position_id"] for p in payload["positions"]} == {"apple", "gold-bars"}

    def test_quotes_report_native_prices_and_units(self, client):
        payload = client.get("/api/quotes").json()
        by_id = {quote["position_id"]: quote for quote in payload["quotes"]}

        assert by_id["apple"]["currency"] == "USD"
        assert by_id["apple"]["unit"] == "share"
        # 4400 USD/oz restated per gram, which is what this position is held in.
        assert by_id["gold-bars"]["unit"] == "gram"
        assert Decimal(by_id["gold-bars"]["price"]) == pytest.approx(Decimal("141.46"), abs=0.01)

    def test_markets_endpoint_exposes_the_public_registry(self, client):
        payload = client.get("/api/markets").json()
        ids = {market["id"] for market in payload["markets"]}
        assert {"nasdaq", "nyse", "metals_spot"} <= ids

    def test_healthz_needs_no_portfolio(self, broken_client):
        """Liveness must not depend on the private file existing."""
        client = broken_client(PortfolioError("no portfolio file"))
        assert client.get("/healthz").json() == {"status": "ok"}


class TestErrors:
    def test_missing_portfolio_renders_an_explanation(self, broken_client):
        client = broken_client(PortfolioError("no portfolio file at data/portfolio.yaml"))
        response = client.get("/")
        assert response.status_code == 500
        assert "no portfolio file" in response.text
        assert "offline=true" in response.text  # points at the cached view

    def test_network_failure_is_a_503(self, broken_client):
        client = broken_client(ProviderError("yahoo timed out"))
        assert client.get("/").status_code == 503
        response = client.get("/api/portfolio")
        assert response.status_code == 503
        assert "timed out" in response.json()["detail"]


class TestLoopbackGuard:
    def test_remote_client_is_refused(self, client, monkeypatch):
        response = client.get("/", headers={}, extensions={})
        assert response.status_code == 200  # TestClient counts as local

        from portfolio_tracker.config import Settings, get_settings

        get_settings.cache_clear()
        monkeypatch.setattr(api, "LOOPBACK_HOSTS", {"127.0.0.1"})
        try:
            assert client.get("/").status_code == 403
            assert "authentication" in client.get("/").json()["detail"]

            # ...unless the operator explicitly opts in.
            monkeypatch.setattr(
                api, "get_settings", lambda: Settings(allow_remote=True), raising=True
            )
            assert client.get("/").status_code == 200
        finally:
            get_settings.cache_clear()
