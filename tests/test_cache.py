"""Tests for the on-disk JSON cache that backs --offline."""

from __future__ import annotations

import datetime as dt
import json

from portfolio_tracker.providers.cache import JsonCache


def test_round_trip(tmp_path):
    cache = JsonCache(tmp_path / "prices.json")
    cache.put("yahoo:INTC", {"price": "97.52"})
    cache.flush()

    reopened = JsonCache(tmp_path / "prices.json")
    assert reopened.get("yahoo:INTC", max_age_seconds=60) == {"price": "97.52"}


def test_missing_key_returns_none(tmp_path):
    assert JsonCache(tmp_path / "prices.json").get("absent", max_age_seconds=60) is None


def test_entry_older_than_ttl_is_not_returned(tmp_path):
    path = tmp_path / "prices.json"
    stale_time = dt.datetime.now(tz=dt.UTC) - dt.timedelta(hours=2)
    path.write_text(
        json.dumps({"k": {"stored_at": stale_time.isoformat(), "value": {"price": "1"}}}),
        encoding="utf-8",
    )
    cache = JsonCache(path)

    assert cache.get("k", max_age_seconds=900) is None
    # max_age None means "any age", which is what --offline relies on.
    assert cache.get("k", max_age_seconds=None) == {"price": "1"}
    assert cache.age_seconds("k") > 900


def test_corrupt_cache_is_treated_as_empty(tmp_path):
    path = tmp_path / "prices.json"
    path.write_text("{not json", encoding="utf-8")

    cache = JsonCache(path)
    assert cache.get("k", max_age_seconds=None) is None

    # ...and remains usable, so one bad file does not wedge the tool permanently.
    cache.put("k", {"price": "2"})
    cache.flush()
    assert JsonCache(path).get("k", max_age_seconds=None) == {"price": "2"}


def test_flush_without_changes_does_not_create_a_file(tmp_path):
    path = tmp_path / "prices.json"
    JsonCache(path).flush()
    assert not path.exists()


def test_missing_stored_at_counts_as_infinitely_old(tmp_path):
    path = tmp_path / "prices.json"
    path.write_text(json.dumps({"k": {"value": {"price": "1"}}}), encoding="utf-8")
    cache = JsonCache(path)

    assert cache.age_seconds("k") == float("inf")
    assert cache.get("k", max_age_seconds=900) is None
