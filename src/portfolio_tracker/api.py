"""Read-only web dashboard.

There is deliberately no write path: the browser can look at the portfolio, never edit
it. Anything that changes your holdings goes through ``finance add`` (or your editor),
where it is validated and backed up.

The app also refuses requests from anywhere but this machine — it has no authentication,
so a stray ``--host 0.0.0.0`` should not be enough to publish your net worth. See
``Settings.allow_remote``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import render, report
from .config import get_settings
from .markets import MarketNotFoundError, load_markets
from .models import PortfolioView, Unit
from .providers.base import ProviderError
from .store import PortfolioError

PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = PACKAGE_DIR / "templates"
STATIC_DIR = PACKAGE_DIR / "static"

#: Addresses that count as "this machine".
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}

#: Errors that mean "your setup or the network is wrong", not "the app is broken".
USER_FACING_ERRORS = (PortfolioError, MarketNotFoundError, ProviderError, FileNotFoundError)

app = FastAPI(
    title="portfolio-tracker",
    description="Local, read-only view of your investment holdings.",
    version="0.1.0",
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
templates.env.filters.update(
    money=render.money,
    signed=render.signed_money,
    pct=render.percent,
    share=lambda value: render.percent(value, places=1, signed=False),
    qty=lambda value, unit=Unit.SHARE: render.quantity(value, unit),
    price=render.price,
    plclass=render.pl_style,
)


@app.middleware("http")
async def refuse_remote_clients(request: Request, call_next):  # noqa: ANN001, ANN201
    host = request.client.host if request.client else None
    if not get_settings().allow_remote and host not in LOOPBACK_HOSTS:
        return JSONResponse(
            status_code=403,
            content={
                "detail": (
                    "this dashboard serves only the machine it runs on and has no "
                    "authentication; set FINANCE_ALLOW_REMOTE=1 to override"
                )
            },
        )
    return await call_next(request)


async def _view(offline: bool, refresh: bool) -> PortfolioView:
    return await report.build_report(offline=offline, refresh=refresh)


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    offline: bool = Query(False, description="Use cached prices only."),
    refresh: bool = Query(False, description="Ignore fresh cache entries and refetch."),
    group_by: str = Query("kind", pattern="^(kind|market)$"),
) -> HTMLResponse:
    """The dashboard: holdings, totals, allocation and any warnings."""
    try:
        view = await _view(offline, refresh)
    except USER_FACING_ERRORS as exc:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": str(exc)},
            status_code=503 if isinstance(exc, ProviderError) else 500,
        )

    positions = sorted(
        view.positions,
        key=lambda p: p.market_value_base if p.market_value_base is not None else p.cost_base,
        reverse=True,
    )
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "view": view,
            "positions": positions,
            "groups": view.by_kind if group_by == "kind" else view.by_market,
            "group_by": group_by,
            "group_heading": "Asset class" if group_by == "kind" else "Market",
            "offline": offline,
        },
    )


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------


@app.get("/api/portfolio")
async def api_portfolio(offline: bool = False, refresh: bool = False) -> JSONResponse:
    """The whole valued view, exactly as the CLI's ``--json`` output."""
    try:
        view = await _view(offline, refresh)
    except USER_FACING_ERRORS as exc:
        return JSONResponse(status_code=_status_for(exc), content={"detail": str(exc)})
    return JSONResponse(content=view.model_dump(mode="json"))


@app.get("/api/quotes")
async def api_quotes(offline: bool = False, refresh: bool = False) -> JSONResponse:
    """Raw prices per holding, before currency and unit conversion."""
    try:
        view = await _view(offline, refresh)
    except USER_FACING_ERRORS as exc:
        return JSONResponse(status_code=_status_for(exc), content={"detail": str(exc)})

    quotes: list[dict[str, Any]] = [
        {
            "position_id": position.position_id,
            "ticker": position.ticker,
            "market": position.market_id,
            "price": str(position.price_native) if position.price_native is not None else None,
            "currency": position.quote_currency,
            "unit": position.unit.value,
            "as_of": position.as_of.isoformat() if position.as_of else None,
            "stale": position.stale,
            "error": position.error,
        }
        for position in view.positions
    ]
    return JSONResponse(
        content={
            "base_currency": view.base_currency,
            "fx_as_of": view.fx_as_of.isoformat() if view.fx_as_of else None,
            "quotes": quotes,
            "warnings": view.warnings,
        }
    )


@app.get("/api/markets")
async def api_markets() -> JSONResponse:
    """The public market registry. Contains no holdings, so it is safe to share."""
    try:
        registry = load_markets()
    except (FileNotFoundError, ValueError) as exc:
        return JSONResponse(status_code=500, content={"detail": str(exc)})
    return JSONResponse(
        content={"markets": [market.model_dump(mode="json") for market in registry.values()]}
    )


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness only — deliberately touches neither the portfolio file nor the network."""
    return {"status": "ok"}


def _status_for(exc: Exception) -> int:
    """503 when the outside world failed us, 500 when the local setup is wrong."""
    return 503 if isinstance(exc, ProviderError) else 500
