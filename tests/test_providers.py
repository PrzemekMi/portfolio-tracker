"""Provider tests against recorded API shapes.

The fixtures are trimmed copies of real responses captured on 2026-08-11, so these tests
verify our parsing rather than Yahoo's or NBP's uptime.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import httpx
import pytest
import respx

from portfolio_tracker.providers.base import ProviderError, SymbolNotFound, get_json
from portfolio_tracker.providers.metals import PRICE_URL, MetalsProvider
from portfolio_tracker.providers.nbp import BASE_URL, NbpFxProvider
from portfolio_tracker.providers.yahoo import CHART_URL, YahooProvider


def chart_payload(symbol: str, price: float, currency: str = "USD", epoch: int = 1786455503):
    return {
        "chart": {
            "result": [
                {
                    "meta": {
                        "currency": currency,
                        "symbol": symbol,
                        "exchangeName": "NMS",
                        "instrumentType": "EQUITY",
                        "regularMarketTime": epoch,
                        "regularMarketPrice": price,
                    }
                }
            ],
            "error": None,
        }
    }


@pytest.fixture
async def client():
    async with httpx.AsyncClient() as async_client:
        yield async_client


class TestYahoo:
    @respx.mock
    async def test_parses_us_equity(self, client):
        respx.get(CHART_URL.format(symbol="INTC")).respond(json=chart_payload("INTC", 97.52))
        quotes = await YahooProvider().fetch(client, ["INTC"])

        quote = quotes["INTC"]
        assert quote.price == Decimal("97.52")
        assert quote.currency == "USD"
        assert quote.source == "yahoo"
        assert quote.as_of == dt.datetime.fromtimestamp(1786455503, tz=dt.UTC)
        assert quote.stale is False

    @respx.mock
    async def test_parses_non_usd_venue(self, client):
        respx.get(CHART_URL.format(symbol="NOVO-B.CO")).respond(
            json=chart_payload("NOVO-B.CO", 308.6, "DKK")
        )
        quotes = await YahooProvider().fetch(client, ["NOVO-B.CO"])
        assert quotes["NOVO-B.CO"].currency == "DKK"
        assert quotes["NOVO-B.CO"].price == Decimal("308.6")

    @respx.mock
    async def test_partial_failure_still_returns_good_symbols(self, client):
        respx.get(CHART_URL.format(symbol="INTC")).respond(json=chart_payload("INTC", 97.52))
        respx.get(CHART_URL.format(symbol="NOPE")).respond(404)

        quotes = await YahooProvider().fetch(client, ["INTC", "NOPE"])
        assert set(quotes) == {"INTC"}

    @respx.mock
    async def test_all_symbols_failing_raises(self, client):
        respx.get(CHART_URL.format(symbol="NOPE")).respond(404)
        with pytest.raises(ProviderError, match="NOPE"):
            await YahooProvider().fetch(client, ["NOPE"])

    @respx.mock
    async def test_explicit_error_field_is_reported(self, client):
        respx.get(CHART_URL.format(symbol="BAD")).respond(
            json={"chart": {"result": None, "error": {"description": "No data found"}}}
        )
        with pytest.raises(ProviderError, match="No data found"):
            await YahooProvider().fetch(client, ["BAD"])

    @respx.mock
    async def test_missing_price_raises(self, client):
        payload = chart_payload("INTC", 0)
        del payload["chart"]["result"][0]["meta"]["regularMarketPrice"]
        respx.get(CHART_URL.format(symbol="INTC")).respond(json=payload)
        with pytest.raises(ProviderError, match="regularMarketPrice"):
            await YahooProvider().fetch(client, ["INTC"])

    @respx.mock
    async def test_duplicate_symbols_fetched_once(self, client):
        route = respx.get(CHART_URL.format(symbol="INTC")).respond(
            json=chart_payload("INTC", 97.52)
        )
        await YahooProvider().fetch(client, ["INTC", "INTC"])
        assert route.call_count == 1


class TestMetals:
    @respx.mock
    async def test_parses_spot_price(self, client):
        respx.get(PRICE_URL.format(symbol="XAU")).respond(
            json={
                "currency": "USD",
                "name": "Gold",
                "price": 4399.700195,
                "symbol": "XAU",
                "updatedAt": "2026-08-11T13:38:06Z",
            }
        )
        quotes = await MetalsProvider().fetch(client, ["XAU"])

        quote = quotes["XAU"]
        assert quote.price == Decimal("4399.700195")
        assert quote.currency == "USD"
        assert quote.as_of == dt.datetime(2026, 8, 11, 13, 38, 6, tzinfo=dt.UTC)

    async def test_unsupported_symbol_fails_before_any_request(self, client):
        with pytest.raises(ProviderError, match="unsupported symbol"):
            await MetalsProvider().fetch(client, ["XCU"])

    @respx.mock
    async def test_rejects_implausible_price(self, client):
        respx.get(PRICE_URL.format(symbol="XPT")).respond(
            json={
                "currency": "USD",
                "price": 0,
                "symbol": "XPT",
                "updatedAt": "2026-08-11T00:00:00Z",
            }
        )
        with pytest.raises(ProviderError, match="implausible"):
            await MetalsProvider().fetch(client, ["XPT"])


class TestNbp:
    @respx.mock
    async def test_current_table(self, client):
        respx.get(f"{BASE_URL}/tables/a/").respond(
            json=[
                {
                    "table": "A",
                    "no": "154/A/NBP/2026",
                    "effectiveDate": "2026-08-11",
                    "rates": [
                        {"currency": "dolar amerykanski", "code": "USD", "mid": 3.7270},
                        {"currency": "korona dunska", "code": "DKK", "mid": 0.5757},
                    ],
                }
            ]
        )
        rates, effective = await NbpFxProvider().current_table(client)

        assert rates["USD"] == Decimal("3.7270")
        assert rates["DKK"] == Decimal("0.5757")
        assert rates["PLN"] == Decimal(1)  # PLN is implicit in table A
        assert effective == dt.date(2026, 8, 11)

    async def test_pln_needs_no_request(self, client):
        rate, effective = await NbpFxProvider().rate_on(client, "PLN", dt.date(2026, 8, 8))
        assert rate == Decimal(1)
        assert effective == dt.date(2026, 8, 8)

    @respx.mock
    async def test_weekend_walks_back_to_last_published_rate(self, client):
        """A Saturday purchase must use Friday's rate: NBP publishes on business days only."""
        saturday = dt.date(2026, 8, 8)
        respx.get(url__regex=rf"{BASE_URL}/rates/a/usd/.*").respond(
            json={
                "table": "A",
                "code": "USD",
                "rates": [
                    {"no": "150/A/NBP/2026", "effectiveDate": "2026-08-05", "mid": 3.7100},
                    {"no": "151/A/NBP/2026", "effectiveDate": "2026-08-07", "mid": 3.7226},
                ],
            }
        )
        rate, effective = await NbpFxProvider().rate_on(client, "USD", saturday)
        assert rate == Decimal("3.7226")
        assert effective == dt.date(2026, 8, 7)

    @respx.mock
    async def test_rates_after_the_target_date_are_ignored(self, client):
        respx.get(url__regex=rf"{BASE_URL}/rates/a/usd/.*").respond(
            json={
                "rates": [
                    {"effectiveDate": "2026-08-05", "mid": 3.7100},
                    {"effectiveDate": "2026-08-20", "mid": 9.9999},
                ]
            }
        )
        rate, effective = await NbpFxProvider().rate_on(client, "USD", dt.date(2026, 8, 6))
        assert rate == Decimal("3.7100")
        assert effective == dt.date(2026, 8, 5)

    @respx.mock
    async def test_no_published_rate_raises_symbol_not_found(self, client):
        respx.get(url__regex=rf"{BASE_URL}/rates/a/usd/.*").respond(404)
        with pytest.raises(SymbolNotFound):
            await NbpFxProvider().rate_on(client, "USD", dt.date(2026, 1, 1))


class TestHttpHelpers:
    @respx.mock
    async def test_retries_transient_status(self, client):
        route = respx.get("https://example.test/data")
        route.side_effect = [httpx.Response(503), httpx.Response(200, json={"ok": True})]

        assert await get_json(client, "https://example.test/data") == {"ok": True}
        assert route.call_count == 2

    @respx.mock
    async def test_gives_up_after_attempts(self, client):
        respx.get("https://example.test/data").respond(503)
        with pytest.raises(ProviderError, match="503"):
            await get_json(client, "https://example.test/data")

    @respx.mock
    async def test_404_is_not_retried(self, client):
        route = respx.get("https://example.test/data").respond(404)
        with pytest.raises(SymbolNotFound):
            await get_json(client, "https://example.test/data")
        assert route.call_count == 1

    @respx.mock
    async def test_timeout_message_mentions_proxy(self, client):
        respx.get("https://example.test/data").mock(side_effect=httpx.ConnectTimeout("slow"))
        with pytest.raises(ProviderError, match="HTTPS_PROXY"):
            await get_json(client, "https://example.test/data")

    @respx.mock
    async def test_non_json_body_raises(self, client):
        respx.get("https://example.test/data").respond(200, text="<html>nope</html>")
        with pytest.raises(ProviderError, match="not JSON"):
            await get_json(client, "https://example.test/data")
