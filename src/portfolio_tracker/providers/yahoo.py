"""Equity/ETF prices from Yahoo Finance's chart endpoint.

Why this endpoint and not the ``yfinance`` package: the chart API answers without an API
key, a cookie or a crumb, and returns everything we need in ``chart.result[0].meta``.
``yfinance`` is a large dependency whose scraping breaks whenever Yahoo shifts.

Why one request per symbol: the multi-symbol ``v7/finance/quote`` endpoint requires a
cookie + crumb handshake. Requests are issued concurrently, so the wall-clock cost of
fanning out over a handful of symbols is roughly one request.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation

import httpx

from ..models import Quote
from .base import ProviderError, SymbolNotFound, get_json, parse_epoch

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"


class YahooProvider:
    """Prices for anything Yahoo lists — US, European and other venues."""

    name = "yahoo"

    async def fetch(self, client: httpx.AsyncClient, symbols: Sequence[str]) -> dict[str, Quote]:
        unique = list(dict.fromkeys(symbols))
        results = await asyncio.gather(
            *(self._fetch_one(client, symbol) for symbol in unique),
            return_exceptions=True,
        )

        quotes: dict[str, Quote] = {}
        errors: list[str] = []
        for symbol, result in zip(unique, results, strict=True):
            if isinstance(result, Quote):
                quotes[symbol] = result
            elif isinstance(result, BaseException):
                errors.append(f"{symbol}: {result}")

        # Partial success is still useful: return what we have and only complain when
        # nothing at all came back.
        if not quotes and errors:
            raise ProviderError("yahoo: " + "; ".join(errors))
        return quotes

    async def _fetch_one(self, client: httpx.AsyncClient, symbol: str) -> Quote:
        payload = await get_json(
            client,
            CHART_URL.format(symbol=symbol),
            params={"range": "1d", "interval": "1d"},
            label=f"yahoo {symbol}",
        )

        chart = payload.get("chart") or {}
        if chart.get("error"):
            description = chart["error"].get("description") or chart["error"]
            raise SymbolNotFound(f"yahoo rejected {symbol}: {description}")

        results = chart.get("result") or []
        if not results:
            raise SymbolNotFound(f"yahoo returned no data for {symbol}")

        meta = results[0].get("meta") or {}
        raw_price = meta.get("regularMarketPrice")
        if raw_price is None:
            raise ProviderError(f"yahoo returned no regularMarketPrice for {symbol}")

        try:
            price = Decimal(str(raw_price))
        except InvalidOperation as exc:
            raise ProviderError(f"yahoo price for {symbol} is not a number: {raw_price!r}") from exc

        return Quote(
            symbol=symbol,
            price=price,
            currency=str(meta.get("currency") or "").upper() or "USD",
            as_of=parse_epoch(meta.get("regularMarketTime")),
            source=self.name,
        )
