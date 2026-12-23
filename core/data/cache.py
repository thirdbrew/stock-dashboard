"""JSON cache helpers: NaN-safe writes and the keep-last-good rule."""

import datetime as dt
import json
import math
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import numpy as np
import pandas as pd

from core.symbols import canonical

T = TypeVar("T")


def clean_json(obj):
    """Copy of obj that json can write with allow_nan=False: NaN/inf -> None, tuples -> lists,
    dates -> ISO strings, numpy scalars -> Python scalars."""
    if obj is pd.NaT:
        return None
    if isinstance(obj, np.generic):
        obj = obj.item()
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): clean_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean_json(v) for v in obj]
    if isinstance(obj, dt.datetime):
        return obj.date().isoformat() if obj.time() == dt.time(0) else obj.isoformat()
    if isinstance(obj, dt.date):
        return obj.isoformat()
    return obj


def read_json(path: Path):
    """Parsed file, or None when it is missing or unreadable."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_json(path: Path, obj) -> None:
    """Write through a temp file and os.replace, so a crash never leaves half a file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(clean_json(obj), allow_nan=False, indent=1, ensure_ascii=False)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def keep_last_good(fetch: Callable[[], T], load: Callable[[], T | None],
                   save: Callable[[T], None],
                   valid: Callable[[T], bool] = lambda v: v is not None) -> tuple[T | None, bool]:
    """Try fetch; a valid result is saved and returned fresh. An exception or an invalid result
    returns the cached value (or None) with fresh False, and saves nothing. An exception is
    reported as one ASCII line on stderr naming its type only (never its text, which could carry
    a path or a secret), so a job's log shows when the source refuses it."""
    try:
        value = fetch()
        if valid(value):
            save(value)
            return value, True
    except Exception as exc:
        name = type(exc).__name__.encode("ascii", "replace").decode("ascii")
        print(f"fetch failed: {name}", file=sys.stderr)
    return load(), False


def purge_cached_files(cache_dir: Path, blocked) -> None:
    """Delete every cached file of every blocked ticker: its price file (and a half-written one) in
    cache_dir and its company record (likewise) in cache_dir/fundamentals. The short-interest file
    and every other name that is not a ticker are left alone."""
    cache_dir = Path(cache_dir)
    for folder in (cache_dir, cache_dir / "fundamentals"):
        if not folder.is_dir():
            continue
        for f in folder.iterdir():
            if not f.is_file():
                continue
            try:
                hit = canonical(f.name.split(".", 1)[0]) in blocked
            except ValueError:
                continue
            if hit:
                f.unlink(missing_ok=True)
