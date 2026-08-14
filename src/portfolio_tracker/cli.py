"""Command-line interface.

    finance init            create your private portfolio file from the example
    finance show            the main report: cost, value, P/L
    finance add             append a buy lot
    finance prices          raw quotes for the symbols you hold
    finance markets         list the public market registry
    finance validate        check the portfolio file
    finance serve           run the local web dashboard
    finance check-privacy   audit the working tree for leaks
    finance install-hooks   enable the pre-commit leak guard
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import subprocess
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated

import typer
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import render, report, store
from .config import get_settings
from .markets import MarketNotFoundError, load_markets, resolve_all
from .models import PortfolioView, Unit
from .providers.base import ProviderError
from .store import PortfolioError


def _force_utf8_output() -> None:
    """Emit UTF-8 regardless of the Windows code page.

    Without this, Python encodes to cp1252 on a stock Windows install while Git Bash and
    Windows Terminal both decode as UTF-8, so every non-ASCII character in a market name
    arrives as a replacement glyph.
    """
    for stream in (sys.stdout, sys.stderr):
        encoding = getattr(stream, "encoding", None) or ""
        if encoding.lower().replace("-", "") != "utf8":
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError):
                pass


_force_utf8_output()

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Track investment holdings: buy price vs current market value.",
)
console = Console()
error_console = Console(stderr=True)


def _fail(message: str) -> None:
    error_console.print(f"[red]error:[/red] {message}")
    raise typer.Exit(code=1)


def _decimal(value: str, field: str) -> Decimal:
    try:
        return Decimal(value.replace(",", ".").replace(" ", ""))
    except InvalidOperation:
        _fail(f"{field} is not a number: {value!r}")
        raise  # unreachable; keeps type checkers happy


def _build_view(*, offline: bool, refresh: bool, portfolio_file: Path | None) -> PortfolioView:
    """Load, price and value the portfolio — the path every reporting command shares."""
    try:
        return asyncio.run(
            report.build_report(offline=offline, refresh=refresh, portfolio_file=portfolio_file)
        )
    except (
        PortfolioError,
        MarketNotFoundError,
        ProviderError,
        FileNotFoundError,
        ValueError,
    ) as exc:
        _fail(str(exc))
        raise


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


@app.command()
def show(
    offline: Annotated[
        bool, typer.Option("--offline", help="Never touch the network; use cached prices.")
    ] = False,
    refresh: Annotated[
        bool, typer.Option("--refresh", help="Ignore cached prices even if still fresh.")
    ] = False,
    group_by: Annotated[
        str, typer.Option("--group-by", help="Subtotal by 'kind' or 'market'.")
    ] = "kind",
    as_json: Annotated[
        bool, typer.Option("--json", help="Emit the full valued portfolio as JSON.")
    ] = False,
    lots: Annotated[bool, typer.Option("--lots", help="Show individual buy lots.")] = False,
    portfolio_file: Annotated[
        Path | None, typer.Option("--file", help="Portfolio file to read.")
    ] = None,
) -> None:
    """Show holdings with cost basis, current value and profit/loss."""
    if group_by not in {"kind", "market"}:
        _fail("--group-by must be 'kind' or 'market'")

    view = _build_view(offline=offline, refresh=refresh, portfolio_file=portfolio_file)

    if as_json:
        console.print_json(json.dumps(view.model_dump(mode="json")))
        return

    if not view.positions:
        console.print("[yellow]No positions yet.[/yellow] Add one with:  finance add --help")
        return

    console.print(_holdings_table(view))
    if lots:
        for table in _lot_tables(view):
            console.print(table)
    console.print(_groups_table(view, group_by))
    console.print(_footer(view, offline=offline))
    for warning in view.warnings:
        error_console.print(f"[yellow]warning:[/yellow] {warning}")


def _holdings_table(view: PortfolioView) -> Table:
    base = view.base_currency
    # SIMPLE_HEAD instead of a full box: nine columns of borders cost ~20 characters of
    # width, which is the difference between fitting an 80-column terminal and wrapping.
    table = Table(
        title=f"Holdings ({base})",
        title_justify="left",
        header_style="bold",
        box=box.SIMPLE_HEAD,
        pad_edge=False,
    )
    table.add_column("Holding")
    table.add_column("Qty", justify="right")
    table.add_column(f"Avg buy\n{base}/unit", justify="right")
    table.add_column(f"Price\n{base}/unit", justify="right")
    table.add_column(f"Cost\n{base}", justify="right")
    table.add_column(f"Value\n{base}", justify="right")
    table.add_column(f"P/L\n{base}", justify="right")
    table.add_column("P/L %", justify="right")
    table.add_column("Wgt", justify="right")

    for position in sorted(
        view.positions, key=lambda p: p.market_value_base or Decimal(0), reverse=True
    ):
        label = Text(position.display_name)
        label.append(f"\n{position.ticker} @ {position.market_name}", style="dim")
        if position.stale:
            label.append("  (cached)", style="yellow")
        if position.error:
            label.append(f"\n{position.error}", style="red")

        style = render.pl_style(position.pl_base)
        table.add_row(
            label,
            render.quantity(position.quantity, position.unit),
            render.price(position.avg_buy_price_base),
            render.price(position.price_base),
            render.money(position.cost_base),
            render.money(position.market_value_base),
            Text(render.signed_money(position.pl_base), style=style),
            Text(render.percent(position.pl_pct), style=style),
            render.percent(position.weight_pct, places=1, signed=False),
        )

    total_style = render.pl_style(view.pl_base)
    table.add_section()
    table.add_row(
        Text("TOTAL", style="bold"),
        "",
        "",
        "",
        Text(render.money(view.cost_base), style="bold"),
        Text(render.money(view.market_value_base), style="bold"),
        Text(render.signed_money(view.pl_base), style=f"bold {total_style}"),
        Text(render.percent(view.pl_pct), style=f"bold {total_style}"),
        "",
    )
    return table


def _lot_tables(view: PortfolioView) -> list[Table]:
    tables = []
    for position in view.positions:
        table = Table(
            title=f"{position.display_name} - buy lots",
            title_justify="left",
            header_style="bold",
            show_edge=False,
        )
        table.add_column("Date")
        table.add_column("Qty", justify="right")
        table.add_column("Price", justify="right")
        table.add_column("Fee", justify="right")
        table.add_column("Cur")
        table.add_column("FX rate", justify="right")
        table.add_column("FX date")
        table.add_column(f"Cost {view.base_currency}", justify="right")
        for valued in position.lots:
            table.add_row(
                valued.lot.date.isoformat(),
                render.quantity(valued.lot.quantity, position.unit),
                render.price(valued.lot.price),
                render.money(valued.lot.fee),
                valued.lot.currency,
                render.money(valued.fx_rate, places=4),
                valued.fx_date.isoformat() if valued.fx_date else render.DASH,
                render.money(valued.cost_base),
            )
        tables.append(table)
    return tables


def _groups_table(view: PortfolioView, group_by: str) -> Table:
    groups = view.by_kind if group_by == "kind" else view.by_market
    heading = "Asset class" if group_by == "kind" else "Market"
    table = Table(title=f"By {heading.lower()}", title_justify="left", header_style="bold")
    table.add_column(heading)
    table.add_column(f"Cost {view.base_currency}", justify="right")
    table.add_column(f"Value {view.base_currency}", justify="right")
    table.add_column("P/L", justify="right")
    table.add_column("P/L %", justify="right")
    table.add_column("Wgt", justify="right")

    for group in groups:
        style = render.pl_style(group.pl_base)
        table.add_row(
            group.label,
            render.money(group.cost_base),
            render.money(group.market_value_base),
            Text(render.signed_money(group.pl_base), style=style),
            Text(render.percent(group.pl_pct), style=style),
            render.percent(group.weight_pct, places=1, signed=False),
        )
    return table


def _footer(view: PortfolioView, *, offline: bool = False) -> Text:
    parts = [f"base {view.base_currency}"]
    if view.fx_as_of:
        parts.append(f"NBP rates {view.fx_as_of.isoformat()}")
    as_of = [p.as_of for p in view.positions if p.as_of]
    if as_of:
        parts.append(f"prices {max(as_of).astimezone().strftime('%Y-%m-%d %H:%M %Z')}")
    # `stale` means "older than the cache TTL", which a fresh --offline run is not. Say so
    # anyway: otherwise nothing on screen distinguishes a cached run from a live one.
    if offline:
        parts.append("offline, no network calls")
    if view.stale:
        parts.append("some prices from cache")
    return Text("  |  ".join(parts), style="dim")


@app.command()
def prices(
    offline: Annotated[bool, typer.Option("--offline")] = False,
    refresh: Annotated[bool, typer.Option("--refresh")] = False,
    portfolio_file: Annotated[Path | None, typer.Option("--file")] = None,
) -> None:
    """Show the raw quotes behind the report, before any conversion."""
    view = _build_view(offline=offline, refresh=refresh, portfolio_file=portfolio_file)

    table = Table(title="Quotes", title_justify="left", header_style="bold")
    table.add_column("Holding")
    table.add_column("Market")
    table.add_column("Price", justify="right")
    table.add_column("Cur")
    table.add_column("Per")
    table.add_column("As of")
    table.add_column("Source")

    for position in view.positions:
        as_of = (
            position.as_of.astimezone().strftime("%Y-%m-%d %H:%M")
            if position.as_of
            else render.DASH
        )
        table.add_row(
            f"{position.display_name} ({position.ticker})",
            position.market_name,
            render.price(position.price_native),
            position.quote_currency,
            {Unit.GRAM: "gram", Unit.TROY_OUNCE: "troy oz"}.get(position.unit, "share"),
            as_of,
            "cache" if position.stale or offline else "live",
        )
    console.print(table)
    footer = [f"NBP table A effective {view.fx_as_of.isoformat()}"] if view.fx_as_of else []
    if offline:
        footer.append("offline, no network calls")
    if footer:
        console.print(Text("  |  ".join(footer), style="dim"))
    for warning in view.warnings:
        error_console.print(f"[yellow]warning:[/yellow] {warning}")


@app.command()
def markets() -> None:
    """List the public market registry (contains no holdings of yours)."""
    try:
        registry = load_markets()
    except (FileNotFoundError, ValueError) as exc:
        _fail(str(exc))
        raise

    table = Table(title="Markets", title_justify="left", header_style="bold")
    table.add_column("id")
    table.add_column("Name")
    table.add_column("Kind")
    table.add_column("Cur")
    table.add_column("Symbol")
    table.add_column("Provider")
    table.add_column("Notes")

    for market in registry.values():
        notes = []
        if market.price_divisor != 1:
            notes.append(f"quote / {market.price_divisor:g}")
        if market.quote_unit is not Unit.SHARE:
            notes.append(f"per {market.quote_unit.value}")
        table.add_row(
            market.id,
            market.name,
            market.kind.value,
            market.currency,
            market.symbol_template,
            market.provider,
            ", ".join(notes),
        )
    console.print(table)


# ---------------------------------------------------------------------------
# Editing
# ---------------------------------------------------------------------------


@app.command()
def init(
    force: Annotated[bool, typer.Option("--force", help="Overwrite an existing file.")] = False,
    portfolio_file: Annotated[Path | None, typer.Option("--file")] = None,
) -> None:
    """Create your private portfolio file from the committed example."""
    try:
        target = store.init_from_example(portfolio_file, force=force)
    except PortfolioError as exc:
        _fail(str(exc))
        raise

    console.print(f"[green]created[/green] {target}")
    console.print(
        "This file is gitignored. Replace the example positions with your own, "
        "then run:  finance show"
    )


@app.command()
def add(
    market: Annotated[str, typer.Option("--market", help="Market id from `finance markets`.")],
    ticker: Annotated[str, typer.Option("--ticker", help="Ticker or metal code (XAU, XPT...).")],
    quantity: Annotated[str, typer.Option("--qty", help="Units bought.")],
    price: Annotated[str, typer.Option("--price", help="Price per unit paid.")],
    date: Annotated[
        dt.datetime | None, typer.Option("--date", formats=["%Y-%m-%d"], help="Purchase date.")
    ] = None,
    currency: Annotated[
        str | None, typer.Option("--currency", help="Defaults to the market's currency.")
    ] = None,
    fee: Annotated[str, typer.Option("--fee", help="Commission paid.")] = "0",
    position_id: Annotated[
        str | None, typer.Option("--id", help="Position id; defaults to the lowercased ticker.")
    ] = None,
    name: Annotated[str | None, typer.Option("--name", help="Display name.")] = None,
    unit: Annotated[
        Unit | None, typer.Option("--unit", help="For metals: gram or troy_ounce.")
    ] = None,
    portfolio_file: Annotated[Path | None, typer.Option("--file")] = None,
) -> None:
    """Append a buy lot, creating the position if it does not exist yet."""
    try:
        registry = load_markets()
    except (FileNotFoundError, ValueError) as exc:
        _fail(str(exc))
        raise

    if market not in registry:
        _fail(f"unknown market {market!r}. Run `finance markets` to see the options.")
    resolved_market = registry[market]

    if unit is None and resolved_market.quote_unit is not Unit.SHARE:
        _fail(
            f"{market} is priced per {resolved_market.quote_unit.value}; "
            "pass --unit gram or --unit troy_ounce so the quantity is unambiguous"
        )

    try:
        target, created = store.add_lot(
            position_id=position_id or ticker.lower(),
            market=market,
            ticker=ticker,
            quantity=_decimal(quantity, "--qty"),
            price=_decimal(price, "--price"),
            currency=(currency or resolved_market.currency).upper(),
            date=(date.date() if date else dt.date.today()),
            fee=_decimal(fee, "--fee"),
            name=name,
            unit=unit,
            path=portfolio_file,
        )
    except PortfolioError as exc:
        _fail(str(exc))
        raise

    action = "created position and added lot" if created else "added lot"
    console.print(f"[green]{action}[/green] in {target}")


@app.command()
def validate(
    portfolio_file: Annotated[Path | None, typer.Option("--file")] = None,
) -> None:
    """Check the portfolio file without touching the network."""
    try:
        portfolio = store.load(portfolio_file)
        registry = load_markets()
        resolved = resolve_all(portfolio.positions, registry)
    except (PortfolioError, MarketNotFoundError, FileNotFoundError, ValueError) as exc:
        _fail(str(exc))
        raise

    console.print(
        f"[green]valid[/green] - {len(resolved)} position(s), "
        f"{sum(len(item.position.lots) for item in resolved)} lot(s), "
        f"base {portfolio.base_currency}"
    )
    for item in resolved:
        console.print(
            f"  {item.position.id:<16} {item.symbol:<12} via {item.provider:<8} "
            f"per {item.unit.value}",
            style="dim",
        )


# ---------------------------------------------------------------------------
# Web
# ---------------------------------------------------------------------------


@app.command()
def serve(
    host: Annotated[
        str, typer.Option("--host", help="Bind address. Localhost by default: there is no auth.")
    ] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port")] = 8000,
    reload: Annotated[bool, typer.Option("--reload", help="Auto-reload on code changes.")] = False,
) -> None:
    """Run the read-only web dashboard."""
    import uvicorn

    if host not in {"127.0.0.1", "localhost", "::1"}:
        error_console.print(
            f"[yellow]warning:[/yellow] binding {host} exposes your portfolio on the network "
            "with no authentication."
        )

    console.print(f"dashboard on [bold]http://{host}:{port}[/bold]  (ctrl-c to stop)")
    uvicorn.run(
        "portfolio_tracker.api:app",
        host=host,
        port=port,
        reload=reload,
        log_level="warning",
    )


# ---------------------------------------------------------------------------
# Privacy
# ---------------------------------------------------------------------------


@app.command(name="check-privacy")
def check_privacy() -> None:
    """Audit the working tree for anything that would leak your holdings."""
    settings = get_settings()
    script = settings.project_root / "scripts" / "check_private.py"
    if not script.is_file():
        _fail(f"missing {script}")

    problems: list[str] = []

    portfolio = settings.resolved_portfolio_file
    if portfolio.exists():
        relative = portfolio.relative_to(settings.project_root)
        tracked = subprocess.run(
            ["git", "ls-files", "--error-unmatch", str(relative)],
            cwd=settings.project_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if tracked.returncode == 0:
            problems.append(
                f"{portfolio} is TRACKED by git. Remove it from the index with:\n"
                f"    git rm --cached {relative}\n"
                "  and remember that any past commit still contains it."
            )
        else:
            console.print(f"[green]ok[/green] {portfolio.name} exists and is untracked")

    hooks_path = subprocess.run(
        ["git", "config", "--get", "core.hooksPath"],
        cwd=settings.project_root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if hooks_path != ".githooks":
        problems.append(
            "the pre-commit leak guard is not enabled. Turn it on with:  finance install-hooks"
        )
    else:
        console.print("[green]ok[/green] pre-commit leak guard enabled")

    result = subprocess.run(
        [sys.executable, str(script), "--working-tree"],
        cwd=settings.project_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        problems.append(result.stderr.strip() or result.stdout.strip())
    else:
        console.print(f"[green]ok[/green] {result.stdout.strip()}")

    if problems:
        error_console.print(
            Panel("\n\n".join(problems), title="privacy problems", border_style="red")
        )
        raise typer.Exit(code=1)
    console.print("[green]no privacy problems found[/green]")


@app.command(name="install-hooks")
def install_hooks() -> None:
    """Point git at .githooks so the pre-commit leak guard runs."""
    settings = get_settings()
    result = subprocess.run(
        ["git", "config", "core.hooksPath", ".githooks"],
        cwd=settings.project_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        _fail(f"git config failed: {result.stderr.strip()}")
    console.print("[green]installed[/green] pre-commit leak guard (core.hooksPath=.githooks)")


if __name__ == "__main__":
    app()
