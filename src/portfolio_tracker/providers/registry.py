"""Provider lookup.

Adding a price source is: write a module implementing
:class:`~portfolio_tracker.providers.base.PriceProvider`, add one line to
``_PROVIDERS``, then reference it from a market in ``data/markets.yaml``.
"""

from __future__ import annotations

from .base import PriceProvider, ProviderError
from .metals import MetalsProvider
from .yahoo import YahooProvider

_PROVIDERS: dict[str, PriceProvider] = {
    provider.name: provider for provider in (YahooProvider(), MetalsProvider())
}


def get_provider(name: str) -> PriceProvider:
    provider = _PROVIDERS.get(name)
    if provider is None:
        known = ", ".join(sorted(_PROVIDERS))
        raise ProviderError(f"unknown price provider {name!r}. Available: {known}")
    return provider


def provider_names() -> list[str]:
    return sorted(_PROVIDERS)
