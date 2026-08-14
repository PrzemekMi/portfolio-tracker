"""A tiny JSON cache on disk.

Two jobs:

* keep the app usable when the network is not (``--offline``), and
* avoid hammering free APIs that cost nothing precisely because nobody abuses them.

The cache files live in ``.cache/``, which is gitignored — **they contain your ticker
list**, so they are private data just like the portfolio file itself.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from pathlib import Path
from typing import Any

#: Sentinel for entries that never go stale, e.g. a published historical FX rate.
NEVER_EXPIRES = None


class JsonCache:
    """Key -> JSON value with a stored-at timestamp. Loads lazily, writes on flush."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._entries: dict[str, dict[str, Any]] | None = None
        self._dirty = False

    @property
    def entries(self) -> dict[str, dict[str, Any]]:
        if self._entries is None:
            self._entries = self._read()
        return self._entries

    def _read(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # A corrupt cache is never worth failing a run over; treat it as empty.
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, key: str, *, max_age_seconds: float | None) -> Any | None:
        """Return the cached value, or None if absent or older than ``max_age_seconds``.

        ``max_age_seconds=None`` accepts any age — used by ``--offline`` and by
        historical FX rates, which never change once published.
        """
        entry = self.entries.get(key)
        if not entry or "value" not in entry:
            return None
        if max_age_seconds is not None and self.age_seconds(key) > max_age_seconds:
            return None
        return entry["value"]

    def age_seconds(self, key: str) -> float:
        entry = self.entries.get(key)
        if not entry:
            return float("inf")
        try:
            stored_at = dt.datetime.fromisoformat(entry["stored_at"])
        except (KeyError, TypeError, ValueError):
            return float("inf")
        if stored_at.tzinfo is None:
            stored_at = stored_at.replace(tzinfo=dt.UTC)
        return (dt.datetime.now(tz=dt.UTC) - stored_at).total_seconds()

    def put(self, key: str, value: Any) -> None:
        self.entries[key] = {
            "stored_at": dt.datetime.now(tz=dt.UTC).isoformat(),
            "value": value,
        }
        self._dirty = True

    def flush(self) -> None:
        """Write atomically; a failure here must not break an otherwise good run."""
        if not self._dirty or self._entries is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            )
            temp_path = Path(handle.name)
            with handle:
                json.dump(self._entries, handle, indent=2, sort_keys=True)
            os.replace(temp_path, self.path)
            self._dirty = False
        except OSError:
            return
