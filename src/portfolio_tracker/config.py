"""Runtime settings.

Every value can be overridden by a ``FINANCE_``-prefixed environment variable or a
``.env`` file, e.g. ``FINANCE_CACHE_TTL_SECONDS=60``.

Proxies are deliberately *not* configured here: httpx honours the standard
``HTTPS_PROXY`` / ``HTTP_PROXY`` / ``NO_PROXY`` variables on its own, which is what you
need on a corporate network.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_MARKER = "data/markets.yaml"


def _find_project_root() -> Path:
    """Locate the checkout by walking up from the CWD looking for data/markets.yaml.

    Falls back to the source tree's own root, which is what happens when the package is
    installed and invoked from an unrelated directory.
    """
    for candidate in (Path.cwd(), *Path.cwd().parents):
        if (candidate / _MARKER).is_file():
            return candidate
    return Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FINANCE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    project_root: Path = Field(default_factory=_find_project_root)

    data_dir: Path | None = None
    cache_dir: Path | None = None
    portfolio_file: Path | None = None
    markets_file: Path | None = None

    #: How long a fetched price stays fresh. Quotes older than this trigger a refetch.
    cache_ttl_seconds: int = 900
    http_timeout_seconds: float = 10.0
    #: Yahoo rejects some default clients, so we present a browser-ish UA.
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
    #: Attempts per request, including the first. 2 = one retry.
    http_attempts: int = 2

    #: The dashboard has no authentication, so requests from anywhere but this machine are
    #: refused. Opt out only if you know what you are exposing: FINANCE_ALLOW_REMOTE=1.
    allow_remote: bool = False

    @property
    def resolved_data_dir(self) -> Path:
        return self.data_dir or self.project_root / "data"

    @property
    def resolved_cache_dir(self) -> Path:
        return self.cache_dir or self.project_root / ".cache"

    @property
    def resolved_portfolio_file(self) -> Path:
        return self.portfolio_file or self.resolved_data_dir / "portfolio.yaml"

    @property
    def example_portfolio_file(self) -> Path:
        return self.resolved_data_dir / "portfolio.example.yaml"

    @property
    def resolved_markets_file(self) -> Path:
        return self.markets_file or self.resolved_data_dir / "markets.yaml"

    @property
    def price_cache_file(self) -> Path:
        return self.resolved_cache_dir / "prices.json"

    @property
    def fx_cache_file(self) -> Path:
        return self.resolved_cache_dir / "fx.json"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
