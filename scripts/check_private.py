#!/usr/bin/env python3
"""Refuse to let private holdings reach a public remote.

Run as a pre-commit hook (see .githooks/pre-commit) or on demand via
`finance check-privacy`. Pure stdlib so it works before dependencies are installed.

Three independent checks, because .gitignore alone is one `git add -f` or one rename
away from publishing a portfolio:

1. data/ allowlist  Only markets.yaml and portfolio.example.yaml may ever be committed
                    under data/. A file named data/my-stuff.yaml is rejected even though
                    no .gitignore rule mentions it.
2. path patterns    Private paths anywhere in the tree (caches, *.private.*) are rejected.
3. symbol denylist  Added lines may not mention a symbol listed in .privacy-denylist.
                    That file is itself gitignored, so this check silently no-ops for
                    anyone else who clones the repo.

Exit code 0 = clean, 1 = would leak.
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

#: The only files permitted under data/. Everything else there is assumed private.
DATA_ALLOWLIST = {"data/markets.yaml", "data/portfolio.example.yaml"}

#: Private paths anywhere in the tree.
PRIVATE_PATTERNS = (
    "**/portfolio.yaml",
    "**/portfolio.yml",
    "*.private.yaml",
    "*.private.yml",
    "**/*.private.yaml",
    "**/*.private.yml",
    ".privacy-denylist",
    ".cache/*",
    "**/.cache/*",
    # write_raw() leaves a .bak beside the file it rewrote; it holds the same holdings.
    "*.bak",
    "**/*.bak",
)

DENYLIST_FILE = REPO_ROOT / ".privacy-denylist"


def _git(*args: str) -> str:
    """Run a git command in the repo root, returning stdout ('' on failure)."""
    try:
        result = subprocess.run(
            ("git", *args),
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ""
    return result.stdout if result.returncode == 0 else ""


def staged_paths() -> list[str]:
    """Paths staged for commit, as forward-slash repo-relative strings."""
    out = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR")
    return [line.strip() for line in out.splitlines() if line.strip()]


def tracked_paths() -> list[str]:
    out = _git("ls-files")
    return [line.strip() for line in out.splitlines() if line.strip()]


def added_lines(paths: list[str]) -> list[tuple[str, str]]:
    """(path, line) for every line ADDED in the staged diff, excluding the denylist itself."""
    results: list[tuple[str, str]] = []
    for path in paths:
        if Path(path).name == ".privacy-denylist":
            continue
        diff = _git("diff", "--cached", "--unified=0", "--", path)
        for line in diff.splitlines():
            if line.startswith("+") and not line.startswith("+++"):
                results.append((path, line[1:]))
    return results


def load_denylist() -> list[str]:
    """Symbols that must never appear in committed content. Missing file -> no-op."""
    if not DENYLIST_FILE.is_file():
        return []
    symbols = []
    for raw in DENYLIST_FILE.read_text(encoding="utf-8").splitlines():
        entry = raw.split("#", 1)[0].strip()
        if entry:
            symbols.append(entry)
    return symbols


def matches_private_pattern(path: str) -> bool:
    return any(fnmatch.fnmatch(path, pattern) for pattern in PRIVATE_PATTERNS)


def check(paths: list[str], *, label: str) -> list[str]:
    """Return a list of human-readable problems for the given paths."""
    problems: list[str] = []

    for path in paths:
        if path.startswith("data/") and path not in DATA_ALLOWLIST:
            problems.append(
                f"{path} is {label} but is not in the data/ allowlist "
                f"({', '.join(sorted(DATA_ALLOWLIST))}). "
                "Private holdings belong in a gitignored file."
            )
        elif matches_private_pattern(path):
            problems.append(f"{path} is {label} but matches a private-data pattern.")

    denylist = load_denylist()
    if denylist:
        # Word-boundary-ish match so "XAU" does not fire inside "XAUUSD_EXAMPLE".
        patterns = {
            symbol: re.compile(rf"(?<![A-Za-z0-9]){re.escape(symbol)}(?![A-Za-z0-9])", re.I)
            for symbol in denylist
        }
        for path, line in added_lines(paths):
            for symbol, pattern in patterns.items():
                if pattern.search(line):
                    problems.append(
                        f"{path} adds a line mentioning {symbol!r}, which is on your "
                        f".privacy-denylist:\n      {line.strip()[:100]}"
                    )
                    break

    return problems


def main(argv: list[str]) -> int:
    working_tree = "--working-tree" in argv

    if working_tree:
        paths = tracked_paths()
        problems = check(paths, label="tracked by git")
        scope = f"{len(paths)} tracked file(s)"
    else:
        paths = staged_paths()
        if not paths:
            return 0
        problems = check(paths, label="staged")
        scope = f"{len(paths)} staged file(s)"

    if problems:
        # ASCII only: this runs from a git hook, where stdout may be a legacy Windows code
        # page and a mangled warning is a warning people learn to ignore.
        print("PRIVACY CHECK FAILED - this would publish private holdings:\n", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        print(
            "\nFix: unstage the file (git restore --staged <path>) and keep real holdings "
            "in data/portfolio.yaml, which is gitignored.\n"
            "Override only if you are certain: git commit --no-verify",
            file=sys.stderr,
        )
        return 1

    denylist_note = "" if load_denylist() else " (no .privacy-denylist, symbol check skipped)"
    print(f"privacy check passed: {scope} clean{denylist_note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
