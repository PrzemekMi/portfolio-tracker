"""Spot precious-metal prices from gold-api.com (free, no API key).

Spot rather than futures on purpose: Yahoo's ``GC=F``/``PL=F`` are dated contracts that
trade around 1% away from spot, which is the wrong number for physical bullion sitting
in a safe. Prices are per **troy ounce** in USD; the gram conversion happens in
``valuation.py`` via the market's ``quote_unit``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation

import httpx

from ..models import Quote
from .base import ProviderError, get_json, parse_iso8601

PRICE_URL = "https://api.gold-api.com/price/{symbol}"

#: Symbols the API understands, for a clearer error than a bare 404.
KNOWN_SYMBOLS = {"XAU": "gold", "XAG": "silver", "XPT": "platinum", "XPD": "palladium"}


class MetalsProvider:
    name = "metals"

    async def fetch(self, client: httpx.AsyncClient, symbols: Sequence[str]) -> dict[str, Quote]:
        unique = list(dict.fromkeys(symbol.upper() for symbol in symbols))

        unknown = [symbol for symbol in unique if symbol not in KNOWN_SYMBOLS]
        if unknown:
            supported = ", ".join(f"{code} ({name})" for code, name in KNOWN_SYMBOLS.items())
            raise ProviderError(
                f"metals: unsupported symbol(s) {', '.join(unknown)}. Supported: {supported}"
            )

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

        if not quotes and errors:
            raise ProviderError("metals: " + "; ".join(errors))
        return quotes

    async def _fetch_one(self, client: httpx.AsyncClient, symbol: str) -> Quote:
        payload = await get_json(
            client, PRICE_URL.format(symbol=symbol), label=f"metals {symbol}"
        )

        raw_price = payload.get("price")
        if raw_price is None:
            raise ProviderError(f"metals: no price field for {symbol}")
        try:
            price = Decimal(str(raw_price))
        except InvalidOperation as exc:
            raise ProviderError(
                f"metals: price for {symbol} is not a number: {raw_price!r}"
            ) from exc
        if price <= 0:
            raise ProviderError(f"metals: implausible price {price} for {symbol}")

        return Quote(
            symbol=symbol,
            price=price,
            currency=str(payload.get("currency") or "USD").upper(),
            as_of=parse_iso8601(payload.get("updatedAt")),
            source=self.name,
        )
