"""Reading and writing the private portfolio file.

Writes go through ruamel's round-trip loader so that your comments, key order and
formatting survive ``finance add`` — a hand-maintained file you keep notes in is worth
more than one the tool reformats every time it touches it.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import tempfile
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from .config import get_settings
from .models import Portfolio, Unit


class PortfolioError(Exception):
    """Anything wrong with the portfolio file that the user needs to fix."""


def _round_trip_yaml() -> YAML:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 120
    return yaml


def portfolio_path(path: Path | None = None) -> Path:
    return path or get_settings().resolved_portfolio_file


def load_raw(path: Path | None = None) -> CommentedMap:
    """Load the file as an editable, comment-preserving document."""
    target = portfolio_path(path)
    if not target.is_file():
        raise PortfolioError(
            f"no portfolio file at {target}\n"
            "Create one from the committed example with:  finance init"
        )
    data = _round_trip_yaml().load(target.read_text(encoding="utf-8"))
    if not isinstance(data, CommentedMap):
        raise PortfolioError(f"{target} must contain a YAML mapping at the top level")
    return data


def load(path: Path | None = None) -> Portfolio:
    """Load and validate the portfolio, turning pydantic errors into readable advice."""
    target = portfolio_path(path)
    raw = load_raw(target)
    try:
        return Portfolio.model_validate(raw)
    except ValidationError as exc:
        raise PortfolioError(_format_validation_error(target, exc)) from exc


def _format_validation_error(target: Path, exc: ValidationError) -> str:
    lines = [f"{target} is not valid:"]
    for error in exc.errors():
        location = ".".join(str(part) for part in error["loc"]) or "(root)"
        lines.append(f"  {location}: {error['msg']}")
    return "\n".join(lines)


def write_raw(document: CommentedMap, path: Path | None = None) -> None:
    """Persist the document atomically, keeping a .bak of the previous contents.

    Atomic because a half-written portfolio file is a genuinely annoying thing to lose;
    the backup is cheap insurance on top.
    """
    target = portfolio_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
        delete=False,
    )
    temp_path = Path(handle.name)
    try:
        with handle:
            _round_trip_yaml().dump(document, handle)
        if target.exists():
            shutil.copy2(target, target.with_suffix(target.suffix + ".bak"))
        os.replace(temp_path, target)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def init_from_example(path: Path | None = None, *, force: bool = False) -> Path:
    """Copy the committed example to the (gitignored) private portfolio file."""
    settings = get_settings()
    target = portfolio_path(path)
    if target.exists() and not force:
        raise PortfolioError(f"{target} already exists; pass --force to overwrite it")
    if not settings.example_portfolio_file.is_file():
        raise PortfolioError(f"missing example file: {settings.example_portfolio_file}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(settings.example_portfolio_file, target)
    return target


def _decimal_scalar(value: Decimal) -> float | int:
    """Render a Decimal for YAML output without exponent notation or float noise."""
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return int(normalized)
    return float(value)


def add_lot(
    *,
    position_id: str,
    market: str,
    ticker: str,
    quantity: Decimal,
    price: Decimal,
    currency: str,
    date: dt.date,
    fee: Decimal = Decimal(0),
    name: str | None = None,
    unit: Unit | None = None,
    path: Path | None = None,
) -> tuple[Path, bool]:
    """Append a lot, creating the position if it doesn't exist yet.

    Returns ``(file, created_position)``. Validates the whole document afterwards so a
    bad edit is rejected before it is written, not after.
    """
    target = portfolio_path(path)
    document = load_raw(target)

    positions = document.get("positions")
    if positions is None:
        positions = CommentedSeq()
        document["positions"] = positions

    lot = CommentedMap()
    lot["date"] = date
    lot["quantity"] = _decimal_scalar(quantity)
    lot["price"] = _decimal_scalar(price)
    lot["currency"] = currency.upper()
    if fee:
        lot["fee"] = _decimal_scalar(fee)
    lot.fa.set_flow_style()  # keep lots as compact one-liners, matching the example file

    existing = next((entry for entry in positions if entry.get("id") == position_id), None)
    created = existing is None

    if existing is not None:
        if existing.get("market") != market or existing.get("ticker") != ticker.upper():
            raise PortfolioError(
                f"position {position_id!r} already exists as "
                f"{existing.get('ticker')} on {existing.get('market')}; "
                "use a different --id for a different instrument"
            )
        existing.setdefault("lots", CommentedSeq()).append(lot)
    else:
        position = CommentedMap()
        position["id"] = position_id
        position["market"] = market
        position["ticker"] = ticker.upper()
        if name:
            position["name"] = name
        if unit is not None:
            position["unit"] = str(unit)
        lots = CommentedSeq()
        lots.append(lot)
        position["lots"] = lots
        positions.append(position)
        if len(positions) > 1:
            # Blank line between positions, so an appended one reads like the hand-written
            # ones above it rather than being glued to the previous block.
            positions.yaml_set_comment_before_after_key(len(positions) - 1, before="\n")

    try:
        Portfolio.model_validate(document)
    except ValidationError as exc:
        raise PortfolioError(
            "refusing to write — the result would be invalid:\n"
            + _format_validation_error(target, exc)
        ) from exc

    write_raw(document, target)
    return target, created
