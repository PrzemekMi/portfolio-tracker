"""Tests for the leak guard in scripts/check_private.py.

The path checks need no git repository, so they run anywhere. The denylist check is
exercised through the module's own helpers with the file monkeypatched into place.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check_private.py"


@pytest.fixture(scope="module")
def guard():
    spec = importlib.util.spec_from_file_location("check_private", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def no_denylist(guard, monkeypatch, tmp_path):
    """Point the denylist at a nonexistent file so only the path checks run."""
    monkeypatch.setattr(guard, "DENYLIST_FILE", tmp_path / "absent")
    return guard


class TestAllowedPaths:
    @pytest.mark.parametrize(
        "path",
        [
            "data/markets.yaml",
            "data/portfolio.example.yaml",
            "README.md",
            "src/portfolio_tracker/cli.py",
            "tests/test_privacy.py",
        ],
    )
    def test_public_files_pass(self, no_denylist, path):
        assert no_denylist.check([path], label="staged") == []


class TestBlockedPaths:
    @pytest.mark.parametrize(
        "path",
        [
            "data/portfolio.yaml",
            "data/portfolio.yml",
            "data/holdings.private.yaml",
            # The whole point of the data/ allowlist: a name no .gitignore rule anticipates.
            "data/my-secret-stuff.yaml",
            "data/notes.txt",
        ],
    )
    def test_private_data_files_are_rejected(self, no_denylist, path):
        problems = no_denylist.check([path], label="staged")
        assert problems, f"{path} should have been rejected"
        assert path in problems[0]

    @pytest.mark.parametrize(
        "path",
        [
            ".cache/prices.json",
            ".privacy-denylist",
            "notes.private.yaml",
            "subdir/portfolio.yaml",
            # `finance add` writes a .bak of the file it rewrote: same holdings, same risk.
            "notes.yaml.bak",
            "data/portfolio.yaml.bak",
        ],
    )
    def test_private_paths_outside_data_are_rejected(self, no_denylist, path):
        assert no_denylist.check([path], label="staged")

    def test_error_message_explains_the_fix(self, no_denylist):
        problems = no_denylist.check(["data/portfolio.yaml"], label="staged")
        assert "gitignored" in problems[0]


class TestDenylist:
    def test_absent_denylist_is_a_no_op(self, no_denylist):
        assert no_denylist.load_denylist() == []

    def test_comments_and_blanks_are_ignored(self, guard, monkeypatch, tmp_path):
        denylist = tmp_path / ".privacy-denylist"
        denylist.write_text(
            "# my real holdings\nINTC\n\nUNH   # health insurer\nNOVO-B\n", encoding="utf-8"
        )
        monkeypatch.setattr(guard, "DENYLIST_FILE", denylist)
        assert guard.load_denylist() == ["INTC", "UNH", "NOVO-B"]

    def test_denylisted_symbol_in_an_added_line_is_rejected(self, guard, monkeypatch, tmp_path):
        denylist = tmp_path / ".privacy-denylist"
        denylist.write_text("INTC\n", encoding="utf-8")
        monkeypatch.setattr(guard, "DENYLIST_FILE", denylist)
        monkeypatch.setattr(
            guard, "added_lines", lambda paths: [("README.md", "  - ticker: INTC")]
        )

        problems = guard.check(["README.md"], label="staged")
        assert any("INTC" in problem for problem in problems)

    def test_substring_matches_do_not_fire(self, guard, monkeypatch, tmp_path):
        """'XAU' must not trip on 'XAUUSD' — false alarms train people to use --no-verify."""
        denylist = tmp_path / ".privacy-denylist"
        denylist.write_text("XAU\n", encoding="utf-8")
        monkeypatch.setattr(guard, "DENYLIST_FILE", denylist)
        monkeypatch.setattr(
            guard, "added_lines", lambda paths: [("docs.md", "the XAUUSD pair is not XAU alone")]
        )

        # The line does contain a standalone "XAU", so it is correctly flagged...
        assert guard.check(["docs.md"], label="staged")

        monkeypatch.setattr(guard, "added_lines", lambda paths: [("docs.md", "XAUUSD only")])
        # ...but the compound symbol on its own is not.
        assert guard.check(["docs.md"], label="staged") == []

    def test_case_insensitive(self, guard, monkeypatch, tmp_path):
        denylist = tmp_path / ".privacy-denylist"
        denylist.write_text("intc\n", encoding="utf-8")
        monkeypatch.setattr(guard, "DENYLIST_FILE", denylist)
        monkeypatch.setattr(guard, "added_lines", lambda paths: [("a.md", "INTC")])
        assert guard.check(["a.md"], label="staged")


def test_repo_data_allowlist_matches_what_is_on_disk(guard):
    """The allowlist and the actual public data files must not drift apart."""
    on_disk = {
        f"data/{path.name}"
        for path in (REPO_ROOT / "data").glob("*")
        if path.is_file() and not path.name.endswith(".bak")
    }
    assert on_disk <= guard.DATA_ALLOWLIST | {"data/portfolio.yaml"}
