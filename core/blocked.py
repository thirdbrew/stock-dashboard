"""Blocked tickers: environment variable STOCKDASH_BLOCKED (comma-separated) plus the repo file
config/blocked_tickers.txt (one per line or comma-separated, '#' starts a comment).

A blocked ticker is removed from the universe before any fetch, gets no page and no forecast, and
no published file names it. The repo file is empty on purpose; a deployment adds names through the
environment."""

import os
from pathlib import Path
from typing import Iterable, Mapping

from core.symbols import canonical

ENV_VAR = "STOCKDASH_BLOCKED"
BLOCKED_FILE = Path(__file__).resolve().parent.parent / "config" / "blocked_tickers.txt"


def parse_blocked(text: str) -> set[str]:
    """Split on commas and newlines, drop '#' comments and blanks, canonicalise each name.

    A malformed entry raises ValueError naming its 1-based position among the entries and never
    its text: the nightly job's log is public."""
    out: set[str] = set()
    position = 0
    for line in text.splitlines():
        for token in line.split("#", 1)[0].split(","):
            token = token.strip()
            if token:
                position += 1
                try:
                    out.add(canonical(token))
                except ValueError:
                    raise ValueError(f"blocked list entry {position} is not a ticker") from None
    return out


def blocked_tickers(env: Mapping[str, str] | None = None, path: Path = BLOCKED_FILE,
                    extra: Iterable[str] = ()) -> set[str]:
    """Union of the environment variable, the file (a missing file is empty) and `extra`."""
    env = os.environ if env is None else env
    found = parse_blocked(env.get(ENV_VAR, ""))
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        text = ""
    found |= parse_blocked(text)
    found |= {canonical(t) for t in extra}
    return found
