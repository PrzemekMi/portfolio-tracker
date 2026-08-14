"""Fetching current prices for a set of resolved positions.

Everything network-facing lives here so that :mod:`portfolio_tracker.valuation` can stay
pure. Failure is normal, not exceptional: a dead API or a laptop on a train should still
produce a usable table from cache, clearly marked stale, rather than a traceback.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import httpx

from .config import get_settings
from .fx import FxResolver
from .markets import ResolvedPosition
from .models import Quote
from .providers.base import ProviderError, http_client
from .providers.cache import JsonCache
from .providers.registry import get_provider


@dataclass(slots=True)
class PriceData:
    """Everything the valuation needs from the outside world."""

    quotes: dict[str, Quote] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def stale(self) -> bool:
        return any(quote.stale for quote in self.quotes.values())


def _cache_key(provider: str, symbol: str) -> str:
    return f"{provider}:{symbol}"


async def fetch_quotes(
    resolved: list[ResolvedPosition],
    *,
    offline: bool = False,
    refresh: bool = False,
    cache: JsonCache | None = None,
    client: httpx.AsyncClient | None = None,
) -> PriceData:
    """Price every resolved position, preferring fresh data and degrading to cache.

    ``offline`` never touches the network. ``refresh`` ignores fresh cache entries.
    """
    settings = get_settings()
    cache = cache if cache is not None else JsonCache(settings.price_cache_file)
    data = PriceData()

    # provider name -> symbols it must price
    wanted: dict[str, set[str]] = {}
    for item in resolved:
        wanted.setdefault(item.provider, set()).add(item.symbol)

    outstanding: dict[str, set[str]] = {}
    for provider_name, symbols in wanted.items():
        for symbol in symbols:
            cached = (
                None
                if refresh
                else cache.get(
                    _cache_key(provider_name, symbol),
                    max_age_seconds=None if offline else settings.cache_ttl_seconds,
                )
            )
            if cached is not None:
                quote = Quote.model_validate(cached)
                age = cache.age_seconds(_cache_key(provider_name, symbol))
                data.quotes[symbol] = quote.with_stale(age > settings.cache_ttl_seconds)
            else:
                outstanding.setdefault(provider_name, set()).add(symbol)

    if not outstanding:
        return data

    if offline:
        unpriced = sorted(symbol for symbols in outstanding.values() for symbol in symbols)
        data.warnings.append(
            f"--offline and nothing cached for: {', '.join(unpriced)}"
        )
        return data

    async def run(owned_client: httpx.AsyncClient) -> None:
        results = await asyncio.gather(
            *(
                _fetch_from_provider(owned_client, provider_name, sorted(symbols))
                for provider_name, symbols in outstanding.items()
            ),
            return_exceptions=True,
        )
        for (provider_name, symbols), result in zip(outstanding.items(), results, strict=True):
            if isinstance(result, BaseException):
                data.warnings.append(str(result))
                fetched: dict[str, Quote] = {}
            else:
                fetched = result

            for symbol, quote in fetched.items():
                data.quotes[symbol] = quote
                cache.put(_cache_key(provider_name, symbol), quote.model_dump(mode="json"))

            # Whatever the provider could not deliver, try to cover from stale cache.
            for symbol in symbols - set(fetched):
                stale = cache.get(_cache_key(provider_name, symbol), max_age_seconds=None)
                if stale is None:
                    data.warnings.append(f"no price for {symbol} and nothing cached")
                    continue
                data.quotes[symbol] = Quote.model_validate(stale).with_stale(True)
                data.warnings.append(f"{symbol}: using cached price")

    if client is not None:
        await run(client)
    else:
        async with http_client(settings) as owned:
            await run(owned)

    cache.flush()
    return data


async def _fetch_from_provider(
    client: httpx.AsyncClient, provider_name: str, symbols: list[str]
) -> dict[str, Quote]:
    try:
        provider = get_provider(provider_name)
    except ProviderError as exc:
        raise ProviderError(str(exc)) from exc
    return await provider.fetch(client, symbols)


async def fetch_all(
    resolved: list[ResolvedPosition],
    base_currency: str,
    *,
    offline: bool = False,
    refresh: bool = False,
) -> tuple[PriceData, FxResolver]:
    """Fetch prices and FX rates together over a single HTTP client."""
    settings = get_settings()
    fx = FxResolver(base_currency, offline=offline)

    currencies = {item.market.currency.upper() for item in resolved}
    lot_dates = {
        (lot.currency.upper(), lot.date) for item in resolved for lot in item.position.lots
    }
    currencies |= {code for code, _ in lot_dates}

    async with http_client(settings) as client:
        prices, _ = await asyncio.gather(
            fetch_quotes(resolved, offline=offline, refresh=refresh, client=client),
            fx.load(client, currencies=currencies, lot_dates=lot_dates),
        )

    return prices, fx
