"""The one path from files + network to a valued view.

The CLI wraps this in ``asyncio.run``; the web app awaits it directly. Keeping it here
means neither interface owns the sequence load -> resolve -> price -> value, so the two
can never drift into reporting different numbers.

Errors are not translated: callers know how to present them (a red line in a terminal,
an HTTP status in a browser).
"""

from __future__ import annotations

from pathlib import Path

from . import store
from .markets import load_markets, resolve_all
from .models import PortfolioView
from .pricing import fetch_all
from .valuation import build_view


async def build_report(
    *,
    offline: bool = False,
    refresh: bool = False,
    portfolio_file: Path | None = None,
) -> PortfolioView:
    """Load the portfolio, price it and return the fully valued view."""
    portfolio = store.load(portfolio_file)
    registry = load_markets()
    resolved = resolve_all(portfolio.positions, registry)

    prices, fx = await fetch_all(
        resolved, portfolio.base_currency, offline=offline, refresh=refresh
    )
    return build_view(
        resolved,
        prices.quotes,
        fx,
        base_currency=portfolio.base_currency,
        extra_warnings=prices.warnings,
    )
