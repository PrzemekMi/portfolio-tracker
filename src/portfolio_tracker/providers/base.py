"""Shared plumbing for every price provider: the protocol, errors and HTTP helpers."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, Protocol, runtime_checkable

import httpx

from ..config import Settings, get_settings
from ..models import Quote

#: HTTP statuses that are worth a second attempt.
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


class ProviderError(Exception):
    """A provider could not deliver a price. The message is shown to the user verbatim."""


class SymbolNotFound(ProviderError):
    """The provider answered, but does not know this symbol."""


@runtime_checkable
class PriceProvider(Protocol):
    """One price source.

    Implement this plus a line in ``registry.py`` and a new data source is wired in;
    nothing else in the codebase needs to change.
    """

    name: str

    async def fetch(self, client: httpx.AsyncClient, symbols: Sequence[str]) -> dict[str, Quote]:
        """Return ``{symbol: Quote}``, omitting symbols that could not be priced."""
        ...


@asynccontextmanager
async def http_client(settings: Settings | None = None) -> AsyncIterator[httpx.AsyncClient]:
    """One shared client for a whole run.

    ``trust_env`` is left at its default so HTTPS_PROXY/NO_PROXY are honoured — that is
    all the proxy support a corporate network needs.
    """
    settings = settings or get_settings()
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(settings.http_timeout_seconds),
        headers={"User-Agent": settings.user_agent, "Accept": "application/json"},
        follow_redirects=True,
    ) as client:
        yield client


async def get_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    attempts: int | None = None,
    label: str = "request",
) -> Any:
    """GET a JSON document, retrying transient failures with a short backoff."""
    settings = get_settings()
    total_attempts = attempts if attempts is not None else settings.http_attempts
    last_error: str = "unknown error"

    for attempt in range(1, total_attempts + 1):
        try:
            response = await client.get(url, params=params)
        except httpx.TimeoutException:
            last_error = (
                f"{label}: timed out after {settings.http_timeout_seconds:g}s. "
                "If you are on a corporate network, set HTTPS_PROXY."
            )
        except httpx.TransportError as exc:
            last_error = f"{label}: network error ({type(exc).__name__}: {exc})"
        else:
            if response.status_code == 404:
                raise SymbolNotFound(f"{label}: not found (HTTP 404)")
            if response.status_code in RETRYABLE_STATUS:
                last_error = f"{label}: HTTP {response.status_code}"
            elif response.is_error:
                raise ProviderError(f"{label}: HTTP {response.status_code}")
            else:
                try:
                    return response.json()
                except ValueError as exc:
                    raise ProviderError(f"{label}: response was not JSON ({exc})") from exc

        if attempt < total_attempts:
            await asyncio.sleep(0.5 * attempt)

    raise ProviderError(last_error)


def parse_epoch(value: Any) -> dt.datetime:
    """Unix seconds -> aware UTC datetime, falling back to now for missing timestamps."""
    try:
        return dt.datetime.fromtimestamp(int(value), tz=dt.UTC)
    except (TypeError, ValueError):
        return dt.datetime.now(tz=dt.UTC)


def parse_iso8601(value: Any) -> dt.datetime:
    """ISO-8601 (including a trailing ``Z``) -> aware UTC datetime."""
    if isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = dt.datetime.fromisoformat(text)
        except ValueError:
            return dt.datetime.now(tz=dt.UTC)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
    return dt.datetime.now(tz=dt.UTC)
