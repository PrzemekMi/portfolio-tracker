"""Currency conversion into the portfolio's base currency.

Two kinds of rate are needed and they are not interchangeable:

* **current** — to value what you hold right now;
* **historical, per lot** — to state what a purchase actually cost you in base currency.
  Using today's rate for a 2024 purchase would silently fold two years of FX movement
  into what the app reports as your "buy price".

NBP quotes against PLN, so a non-PLN base currency is handled by cross-rate:
``rate(X -> base) = mid_PLN(X) / mid_PLN(base)``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from decimal import Decimal

import httpx

from .config import get_settings
from .models import FxRate
from .providers.base import ProviderError
from .providers.cache import JsonCache
from .providers.nbp import NbpFxProvider

PIVOT = "PLN"


class FxResolver:
    """Fetches and caches the rates a valuation run needs, then answers lookups."""

    def __init__(
        self,
        base: str,
        *,
        cache: JsonCache | None = None,
        provider: NbpFxProvider | None = None,
        offline: bool = False,
        ttl_seconds: float | None = None,
    ) -> None:
        settings = get_settings()
        self.base = base.upper()
        self.provider = provider or NbpFxProvider()
        self.cache = cache if cache is not None else JsonCache(settings.fx_cache_file)
        self.offline = offline
        self.ttl_seconds = settings.cache_ttl_seconds if ttl_seconds is None else ttl_seconds

        self.warnings: list[str] = []
        self.table_date: dt.date | None = None
        self._current: dict[str, Decimal] = {PIVOT: Decimal(1)}
        self._historical: dict[tuple[str, dt.date], tuple[Decimal, dt.date]] = {}

    # -- loading ------------------------------------------------------------

    async def load(
        self,
        client: httpx.AsyncClient,
        *,
        currencies: set[str],
        lot_dates: set[tuple[str, dt.date]],
    ) -> None:
        """Populate everything needed for one run, then flush the cache."""
        await self._load_current(client)

        wanted = {
            (code.upper(), date)
            for code, date in lot_dates
            if code.upper() != PIVOT or self.base != PIVOT
        }
        # The base currency's own rate on each lot date is needed for the cross-rate.
        if self.base != PIVOT:
            wanted |= {(self.base, date) for _, date in lot_dates}

        await asyncio.gather(
            *(self._load_historical(client, code, date) for code, date in sorted(wanted))
        )

        missing = {code.upper() for code in currencies} - set(self._current)
        if missing:
            self.warnings.append(
                f"no {self.base} rate available for: {', '.join(sorted(missing))}"
            )
        self.cache.flush()

    async def _load_current(self, client: httpx.AsyncClient) -> None:
        key = "nbp:table_a:current"
        cached = self.cache.get(key, max_age_seconds=None if self.offline else self.ttl_seconds)

        if cached is None and not self.offline:
            try:
                rates, effective = await self.provider.current_table(client)
            except ProviderError as exc:
                stale = self.cache.get(key, max_age_seconds=None)
                if stale is None:
                    self.warnings.append(f"FX unavailable: {exc}")
                    return
                self.warnings.append(f"using cached FX rates: {exc}")
                cached = stale
            else:
                cached = {
                    "rates": {code: str(rate) for code, rate in rates.items()},
                    "effective": effective.isoformat(),
                }
                self.cache.put(key, cached)

        if cached is None:
            self.warnings.append("FX unavailable: no cached rates and --offline was requested")
            return

        self._current = {
            code.upper(): Decimal(value) for code, value in (cached.get("rates") or {}).items()
        }
        self._current.setdefault(PIVOT, Decimal(1))
        self.table_date = dt.date.fromisoformat(cached["effective"])

    async def _load_historical(self, client: httpx.AsyncClient, code: str, date: dt.date) -> None:
        if code == PIVOT:
            self._historical[(code, date)] = (Decimal(1), date)
            return

        key = f"nbp:{code}:{date.isoformat()}"
        # Published rates never change, so any cached age is acceptable.
        cached = self.cache.get(key, max_age_seconds=None)

        if cached is None and not self.offline:
            try:
                rate, effective = await self.provider.rate_on(client, code, date)
            except ProviderError as exc:
                self.warnings.append(f"no historical rate for {code} on {date}: {exc}")
                return
            cached = {"rate": str(rate), "effective": effective.isoformat()}
            self.cache.put(key, cached)

        if cached is None:
            return
        self._historical[(code, date)] = (
            Decimal(cached["rate"]),
            dt.date.fromisoformat(cached["effective"]),
        )

    # -- lookups ------------------------------------------------------------

    def current(self, currency: str) -> FxRate | None:
        """Rate to convert one unit of ``currency`` into the base currency, today."""
        code = currency.upper()
        if code == self.base:
            return FxRate(
                currency=code, base=self.base, rate=Decimal(1), as_of=self.table_date
                or dt.date.today(), source="identity",
            )
        pivot_rate = self._current.get(code)
        base_rate = self._current.get(self.base)
        if pivot_rate is None or base_rate is None or base_rate == 0:
            return None
        return FxRate(
            currency=code,
            base=self.base,
            rate=pivot_rate / base_rate,
            as_of=self.table_date or dt.date.today(),
            source=self.provider.name,
        )

    def on(self, currency: str, date: dt.date) -> FxRate | None:
        """Rate that applied on ``date``; falls back to the current rate with a warning."""
        code = currency.upper()
        if code == self.base:
            return FxRate(
                currency=code, base=self.base, rate=Decimal(1), as_of=date, source="identity"
            )

        numerator = self._historical.get((code, date))
        denominator = (
            (Decimal(1), date) if self.base == PIVOT else self._historical.get((self.base, date))
        )

        if numerator is None or denominator is None or denominator[0] == 0:
            fallback = self.current(code)
            if fallback is not None:
                self.warnings.append(
                    f"{code} cost on {date} valued at today's rate "
                    "— no rate published for that date"
                )
            return fallback

        return FxRate(
            currency=code,
            base=self.base,
            rate=numerator[0] / denominator[0],
            as_of=numerator[1],
            source=self.provider.name,
        )
