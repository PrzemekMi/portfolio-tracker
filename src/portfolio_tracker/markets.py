"""Loading the public market registry and resolving positions against it."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ruamel.yaml import YAML

from .config import get_settings
from .models import Market, Position, Unit

_yaml = YAML(typ="safe")


class MarketNotFoundError(KeyError):
    """Raised when a position references a market id that isn't in the registry."""


@lru_cache(maxsize=8)
def load_markets(path: Path | None = None) -> dict[str, Market]:
    """Parse ``data/markets.yaml`` into ``{market_id: Market}``."""
    markets_path = path or get_settings().resolved_markets_file
    if not markets_path.is_file():
        raise FileNotFoundError(f"market registry not found: {markets_path}")

    raw = _yaml.load(markets_path.read_text(encoding="utf-8")) or {}
    entries = raw.get("markets") or []
    if not entries:
        raise ValueError(f"{markets_path} contains no markets")

    registry: dict[str, Market] = {}
    for entry in entries:
        market = Market.model_validate(entry)
        if market.id in registry:
            raise ValueError(f"duplicate market id {market.id!r} in {markets_path}")
        registry[market.id] = market
    return registry


@dataclass(frozen=True, slots=True)
class ResolvedPosition:
    """A position joined to its market — the shape the pricing and valuation code wants."""

    position: Position
    market: Market
    symbol: str
    unit: Unit

    @property
    def provider(self) -> str:
        return self.market.provider


def resolve(position: Position, registry: dict[str, Market]) -> ResolvedPosition:
    """Join one position to its market, raising a helpful error if the id is unknown."""
    market = registry.get(position.market)
    if market is None:
        known = ", ".join(sorted(registry))
        raise MarketNotFoundError(
            f"position {position.id!r} references unknown market {position.market!r}. "
            f"Known markets: {known}"
        )
    return ResolvedPosition(
        position=position,
        market=market,
        symbol=market.symbol_for(position.ticker),
        unit=position.unit_for(market),
    )


def resolve_all(
    positions: list[Position], registry: dict[str, Market] | None = None
) -> list[ResolvedPosition]:
    registry = registry if registry is not None else load_markets()
    return [resolve(position, registry) for position in positions]
