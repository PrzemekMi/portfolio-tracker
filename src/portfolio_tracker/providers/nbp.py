"""FX rates from Narodowy Bank Polski (free, no API key).

Chosen over a generic FX API for two reasons: the NBP mid-rate is the official rate Polish
reporting uses, and NBP publishes *historical* rates, which lets each buy lot be costed at
the rate that applied on its purchase date instead of today's.

NBP quotes everything against PLN. Any other base currency is handled by cross-rate
through PLN in :mod:`portfolio_tracker.fx`.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation

import httpx

from .base import ProviderError, SymbolNotFound, get_json

BASE_URL = "https://api.nbp.pl/api/exchangerates"

#: NBP publishes on business days only. A lot bought on a Saturday must fall back to
#: Friday's rate, and a purchase after a long holiday can be several days back.
LOOKBACK_DAYS = 10


class NbpFxProvider:
    """Mid-rates (table A) for the ~31 currencies NBP publishes."""

    name = "nbp"
    quote_currency = "PLN"

    async def current_table(
        self, client: httpx.AsyncClient
    ) -> tuple[dict[str, Decimal], dt.date]:
        """Latest published table: ``({code: mid_rate}, effective_date)``."""
        payload = await get_json(
            client, f"{BASE_URL}/tables/a/", params={"format": "json"}, label="nbp table A"
        )
        if not isinstance(payload, list) or not payload:
            raise ProviderError("nbp: unexpected response shape for table A")

        table = payload[0]
        rates: dict[str, Decimal] = {}
        for entry in table.get("rates") or []:
            code = str(entry.get("code") or "").upper()
            try:
                rates[code] = Decimal(str(entry["mid"]))
            except (KeyError, InvalidOperation):
                continue
        if not rates:
            raise ProviderError("nbp: table A contained no usable rates")

        rates[self.quote_currency] = Decimal(1)
        return rates, _parse_date(table.get("effectiveDate"))

    async def rate_on(
        self, client: httpx.AsyncClient, code: str, on: dt.date
    ) -> tuple[Decimal, dt.date]:
        """Mid-rate for ``code`` effective on or shortly before ``on``.

        Uses NBP's date-range endpoint so the weekend/holiday walk-back costs one request
        rather than one per day tried.
        """
        code = code.upper()
        if code == self.quote_currency:
            return Decimal(1), on

        today = dt.date.today()
        end = min(on, today)
        start = end - dt.timedelta(days=LOOKBACK_DAYS)

        try:
            payload = await get_json(
                client,
                f"{BASE_URL}/rates/a/{code.lower()}/{start.isoformat()}/{end.isoformat()}/",
                params={"format": "json"},
                label=f"nbp {code} {end.isoformat()}",
            )
        except SymbolNotFound as exc:
            raise SymbolNotFound(
                f"nbp published no {code} rate between {start} and {end}"
            ) from exc

        entries = payload.get("rates") if isinstance(payload, dict) else None
        if not entries:
            raise SymbolNotFound(f"nbp returned no {code} rates for {start}..{end}")

        best_rate: Decimal | None = None
        best_date: dt.date | None = None
        for entry in entries:
            effective = _parse_date(entry.get("effectiveDate"))
            if effective > end:
                continue
            if best_date is None or effective > best_date:
                try:
                    best_rate = Decimal(str(entry["mid"]))
                except (KeyError, InvalidOperation):
                    continue
                best_date = effective

        if best_rate is None or best_date is None:
            raise SymbolNotFound(f"nbp returned no usable {code} rate on or before {end}")
        return best_rate, best_date


def _parse_date(value: object) -> dt.date:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise ProviderError(f"nbp: unparseable effectiveDate {value!r}") from exc
