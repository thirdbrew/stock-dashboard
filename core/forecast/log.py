"""Append-only forecast log: one row per ticker and horizon, written before the outcome is known.

The files are committed to git, so the claim "written down in advance" rests on two rules kept
here: no row is appended once the next session may have opened (cutoff), and a file is only ever
opened in append mode, so bytes already in it never change.
"""

import csv
import io
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

MODEL_VERSION = "har-1"
LOG_COLUMNS = ["date", "ticker", "horizon", "sigma", "lo68", "hi68", "lo95", "hi95",
               "base_sigma", "base_lo68", "base_hi68", "base_lo95", "base_hi95",
               "fallback", "model_version"]
KEY = ("date", "ticker", "horizon")
NY = ZoneInfo("America/New_York")

_STR_COLUMNS = ("date", "outcome_date", "ticker", "model_version")
_INT_COLUMNS = ("horizon", "fallback", "hit68", "hit95", "base_hit68", "base_hit95")


def cutoff(as_of: date) -> datetime:
    """09:30 New York on the first Monday-to-Friday day after as_of (holidays ignored)."""
    d = as_of + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return datetime(d.year, d.month, d.day, 9, 30, tzinfo=NY)


def may_write(as_of: date, now: datetime) -> bool:
    """True strictly before the cutoff. now must be timezone-aware."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return now < cutoff(as_of)


def forecast_rows(as_of: date, ticker: str, fc: dict[int, dict]) -> list[dict]:
    """One file-ready row per horizon, in fc order. No price level is ever included."""
    rows = []
    for h, rec in fc.items():
        row = {"date": as_of.isoformat(), "ticker": ticker, "horizon": int(h)}
        for col in LOG_COLUMNS[3:13]:
            row[col] = "%.6f" % rec[col]
        row["fallback"] = int(rec["fallback"])
        row["model_version"] = MODEL_VERSION
        rows.append(row)
    return rows


def month_file(root: Path, kind: str, month: str) -> Path:
    """root/forecasts/<kind>/<month>.csv, with month as 'YYYY-MM'."""
    return Path(root) / "forecasts" / kind / f"{month}.csv"


def _drop_damaged_lines(text: str, name: str, columns: list[str] | None = None) -> tuple[str, int]:
    """(text without its damaged lines, how many were left out).

    A damaged line is a data line, anywhere in the file, whose number of fields is not the number
    of fields of the header: a write that was cut short leaves such a fragment, and the next
    append puts it on a line of its own. It is left out of the text that is parsed; the file
    itself is never touched. A line with the right number of fields but a bad value is not
    damaged in this sense and raises when it is parsed. With `columns`, the header must be
    exactly those names or ValueError is raised (naming the file, never its content)."""
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return text, 0
    header = next(csv.reader([lines[0]]))
    if columns is not None and header != columns:
        raise ValueError(f"{name}: the header is not the expected one")
    keep, skipped = [lines[0]], 0
    for line in lines[1:]:
        if not line.strip():
            continue
        if len(next(csv.reader([line]))) == len(header):
            keep.append(line)
        else:
            skipped += 1
    if not skipped:
        return text, 0
    newline = chr(10)
    return newline.join(keep) + newline, skipped


def _read_files(folder: Path, columns: list[str],
                damaged: dict[str, int] | None = None) -> pd.DataFrame:
    """Every file of the folder as one frame. Damaged lines (see _drop_damaged_lines) are
    skipped; when `damaged` is given, each file that had any is entered in it with the count."""
    frames = []
    for path in sorted(folder.glob("*.csv")) if folder.is_dir() else []:
        text, skipped = _drop_damaged_lines(path.read_bytes().decode("utf-8"), path.name, columns)
        if skipped and damaged is not None:
            damaged[path.name] = skipped
        df = pd.read_csv(io.StringIO(text), dtype={c: str for c in _STR_COLUMNS if c in columns},
                         keep_default_na=False)
        frames.append(df.reindex(columns=columns))
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=columns)
    for c in columns:
        if c in _STR_COLUMNS:
            df[c] = df[c].astype(str)
        elif c in _INT_COLUMNS:
            df[c] = df[c].astype(int)
        else:
            df[c] = df[c].astype(float)
    return df


def read_log(root: Path, damaged: dict[str, int] | None = None) -> pd.DataFrame:
    """Every logged forecast, in file order (files in name order). A line with the wrong number
    of fields is skipped wherever it is, and counted per file in `damaged` when that is given;
    a wrong header, or a right-sized line with a bad value, raises."""
    return _read_files(Path(root) / "forecasts" / "log", LOG_COLUMNS, damaged)


def append_csv_rows(path: Path, columns: list[str], rows: list[dict]) -> None:
    """Append rows in append mode only, as one write of a block built in memory.

    The block holds the header (only when the file is new or empty), a newline first when the
    existing file does not end with one, then the rows.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    size = path.stat().st_size if path.exists() else 0
    buf = io.StringIO(newline="")
    if size:
        with open(path, "rb") as f:
            f.seek(-1, 2)
            if f.read(1) != b"\n":
                buf.write("\n")
    w = csv.DictWriter(buf, fieldnames=columns, lineterminator="\n")
    if not size:
        w.writeheader()
    w.writerows(rows)
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write(buf.getvalue())


def existing_keys(path: Path) -> set[tuple[str, str, str]]:
    """(date, ticker, horizon) strings already in a file, damaged lines ignored; empty when it does
    not exist."""
    if not path.exists() or path.stat().st_size == 0:
        return set()
    text, _skipped = _drop_damaged_lines(path.read_bytes().decode("utf-8"), path.name)
    df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
    return {tuple(r) for r in df[list(KEY)].itertuples(index=False, name=None)}


def append_forecasts(root: Path, rows: list[dict], as_of: date, now: datetime) -> int:
    """Append new rows to the log of the forecast month; return how many were added.

    now must be read from the clock immediately before this call, never at process start.
    Raises ValueError, before touching any file, when the cutoff has passed, a row does not have
    exactly the LOG_COLUMNS, or a row's date is not as_of. Keys already in the file, and repeats
    within rows, are skipped.
    """
    if not may_write(as_of, now):
        raise ValueError(f"cutoff {cutoff(as_of).isoformat()} has passed for {as_of.isoformat()}")
    iso = as_of.isoformat()
    for r in rows:
        if set(r) != set(LOG_COLUMNS):
            raise ValueError(f"row columns {sorted(r)} are not the log columns")
    for r in rows:
        if r["date"] != iso:
            raise ValueError(f"row dated {r['date']} does not match as_of {iso}")
    path = month_file(root, "log", iso[:7])
    seen = existing_keys(path)
    new = []
    for r in rows:
        k = tuple(str(r[c]) for c in KEY)
        if k not in seen:
            seen.add(k)
            new.append(r)
    if new:
        append_csv_rows(path, LOG_COLUMNS, new)
    return len(new)
