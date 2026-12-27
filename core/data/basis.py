"""Stock splits between a cached company record and a price history.

The two are fetched at different times, and after a split the source restates the whole price
history at once, so a value, a dividend or a share count from before it no longer fits the price.
Each record therefore carries `price_marks`: some of the closes its fetch saw, and the splits listed
with them. On a date that both have, a record and a history on the same share count agree, and
otherwise differ by the splits the source lists. Nothing here is stored: `restated` works out the
difference anew each time a record is read, so a source that takes a restatement back, or gives it in
stages, leaves nothing behind.
"""

import copy
import math
from datetime import date, timedelta
from itertools import product

import pandas as pd

MARK_WEEKS = 52
CLOSE_ENOUGH = 0.1          # log distance between what the closes show and what the splits explain
PLAIN_MOVE = math.log(1.2)  # a smaller step can be a day's price move
REVERT_DAYS = 60            # a source takes a restatement back soon or not at all
MAX_SPLITS = 4
STEP_ROWS = 3               # closes that are restated in stages can jump some days beside the split
COUNT_JUMP = math.log(1.4)  # more than buybacks and new shares change a share count in some weeks
REFUSE_DAYS = 10            # one weekly run
SPLIT_SETTLES = 30          # by then the source has the new share count everywhere


def listed_splits(frame: pd.DataFrame) -> dict[str, float]:
    """{ISO date: new shares for one old} of the splits in a price history from the library."""
    if "Stock Splits" not in frame:
        return {}
    s = frame["Stock Splits"].dropna()
    return {d.date().isoformat(): float(r) for d, r in s[s != 0].items()}


def price_marks(frame: pd.DataFrame, before: date) -> dict | None:
    """What a record keeps of the price history it was fetched with: `closes`, the last close of each
    of the last 52 weeks and the last five closes, all of days before `before`; `newest`, the price
    of `before` itself, whose session may still be open; and `splits`, the listed ones. None without
    any close."""
    s = frame["Close"].dropna()
    if not isinstance(s.index, pd.DatetimeIndex):
        return None             # what the library gives when the request failed
    s = pd.Series(s.to_numpy(dtype=float), index=s.index.tz_localize(None).normalize())
    s = s[(s.index <= pd.Timestamp(before)) & (s > 0)]
    s = s[~s.index.duplicated(keep="last")].sort_index()
    newest, s = s[s.index == pd.Timestamp(before)], s[s.index < pd.Timestamp(before)]
    if s.empty:
        return None
    weeks = s.groupby(s.index.to_period("W-SUN")).tail(1).iloc[-MARK_WEEKS:]
    closes = pd.concat([weeks, s.iloc[-5:]]).groupby(level=0).last()
    return {"closes": {d.date().isoformat(): float(v) for d, v in closes.items()},
            "newest": {before.isoformat(): float(v) for v in newest}, "splits": listed_splits(frame)}


def _block(record, key: str) -> dict:
    block = record.get(key) if isinstance(record, dict) else None
    return block if isinstance(block, dict) else {}


def _fetched(record) -> date | None:
    try:
        return date.fromisoformat(record["fetched"])
    except (TypeError, KeyError, ValueError):
        return None


def _marks(record, key: str = "closes") -> dict[str, float]:
    return {d: v for d, v in _block(_block(record, "price_marks"), key).items()
            if isinstance(v, (int, float)) and v > 0}


def _rows(record) -> dict[str, float]:
    """The closes of a record's marks and after them the price of the day it was fetched."""
    return _marks(record) | _marks(record, "newest")


def _splits(*lists: dict) -> dict[date, float]:
    """{date: ratio} of the usable entries, in the order of the dates."""
    out = {}
    for day, ratio in (item for listed in lists for item in listed.items()):
        try:
            d, r = date.fromisoformat(str(day)), float(ratio)
        except (TypeError, ValueError):
            continue
        if math.isfinite(r) and r > 0 and r != 1:
            out[d] = r
    return dict(sorted(out.items()))


def _new_shares(ratio: float) -> bool:
    """Whether a listed ratio is a split of shares (3 for 2, 21 for 20). The source also lists
    spin-offs, with a price ratio such as 1.281: the price falls, the number of shares stays."""
    r = max(ratio, 1 / ratio)
    return any(abs(r * q - round(r * q)) < 5e-4 for q in (1, 2, 3, 4, 5, 10, 20))


def _step(days: dict[str, float], start: str, split: date, size: float) -> int:
    """1 when the closes `days` go from the old shares to the new ones by a jump near the day of the
    split and after `start`, because the source has not restated the older ones; else 0."""
    rows = list(days.items())
    at = sum(day < split.isoformat() for day, _v in rows)
    beside = STEP_ROWS if abs(size) > COUNT_JUMP else 0         # a small jump can be a price move
    near = range(max(at - beside, 1), min(at + beside + 1, len(rows)))
    return int(any(rows[i - 1][0] >= start and
                   abs(math.log(rows[i - 1][1] / rows[i][1]) - size) <= abs(size) / 4 for i in near))


def _steps(record: dict, days: dict[str, float], listed: dict) -> list[tuple[float, int]]:
    """[(ratio, steps)] of the splits between the record and the newest of the closes `days` ({ISO
    date: close}, in order): 1 when those are past the split and the record is not, -1 the other
    way round. `listed` are the splits that came with the closes.

    The newest date that both have shows on which side of a split each was there; a jump after that
    date shows a side whose older closes were not restated. A split before that date is one that the
    record knew, so there the closes can only have gone back."""
    marks = _marks(record)
    shared = max(set(marks) & set(days), default=None)
    if shared is None:
        return []
    at = date.fromisoformat(shared)
    known = _splits(_block(_block(record, "price_marks"), "splits"), listed)
    near = [(d, r, math.log(r)) for d, r in known.items()
            if d > at or (at - d <= timedelta(days=REVERT_DAYS) and abs(math.log(r)) > PLAIN_MOVE)]
    near = near[-MAX_SPLITS:]
    seen = math.log(marks[shared] / days[shared])

    def off(way) -> float:
        return abs(seen - sum(a * size for a, (_d, _r, size) in zip(way, near)))

    ways = product(*((0, 1, -1) if d > at else (0, -1) for d, _r, _size in near))
    best = min(sorted(ways, key=lambda w: sum(map(abs, w))), key=off)
    if off(best) > CLOSE_ENOUGH:
        best = (0,) * len(near)
    out = []
    for (d, r, size), way in zip(near, best):
        if abs(size) > PLAIN_MOVE:
            closes = way < (1 if d > at else 0) and _step(days, shared, d, size)
            own = d > at and way > -1 and _step(_rows(record), shared, d, size)
            way += closes - own
        if way:
            out.append((r, way))
    return out


def _new_for_old(steps: list[tuple[float, int]]) -> float:
    """New shares for one old over these splits; a spin-off gives none."""
    return math.prod(r ** way for r, way in steps if _new_shares(r))


def restated(record, closes: pd.Series | None):
    """The record as a fetch would give it on the basis of the newest close: share counts times the
    new shares for one old, the values per share divided by the same, and the dividends, which the
    source restates like the closes, divided by every listed ratio. The record itself (never changed)
    when there is no split between the two, or when nothing shows one."""
    if not _marks(record) or closes is None or not len(closes):
        return record
    days = dict(zip(closes.index.strftime("%Y-%m-%d"), closes.tolist()))
    steps = _steps(record, days, closes.attrs.get("splits") or {})
    if not steps:
        return record
    count = _new_for_old(steps)
    out = copy.deepcopy(record)
    for place in ("base", "bull", "bear", "extra"):
        block = _block(out, place)
        for key, by in (("per_share", 1 / count), ("shares", count), ("shares_all", count),
                        ("dividends_12m", 1 / math.prod(r ** way for r, way in steps))):
            if isinstance(block.get(key), (int, float)):
                block[key] *= by
    return out


def mixed(new: dict, old: dict | None) -> bool:
    """Whether the source seems to have been half way through a split when `new` was fetched: since
    `old` a share count moved and the closes did not, or the other way round, or the closes went back
    to before a split. Not when one of them only catches up with a split from before `old`. Only within ten days of `old` or thirty of a
    listed split; after that the new record is believed, because a company can also issue that many
    shares."""
    today, before = _fetched(new), _fetched(old)
    if today is None or old is None:
        return False
    if before is not None and before > today:
        before = None
    listed = _splits(*(_block(_block(rec, "price_marks"), "splits") for rec in (old, new)))
    recent = [abs(math.log(r)) for d, r in listed.items() if today - d <= timedelta(days=SPLIT_SETTLES)]
    if not recent and (before is None or today - before > timedelta(days=REFUSE_DAYS)):
        return False
    now, then = _marks(new), _marks(old)
    shared = max(set(now) & set(then), default=None)
    if shared is not None:
        steps = _steps(old, _rows(new), listed)
        if any(way < 0 for _r, way in steps):
            return True
        closes = math.log(_new_for_old(steps)) if steps else math.log(then[shared] / now[shared])
        last = max(then)
    elif now and before is not None:        # `old` is from before the marks: go by the dates
        steps = [(r, 1) for d, r in listed.items() if d > before]
        closes, last = math.log(_new_for_old(steps)), before.isoformat()
    else:
        return False
    most = min([COUNT_JUMP, *(max(CLOSE_ENOUGH, size / 2) for size in recent)])

    def catches_up(move: float, other: float, until: str) -> bool:
        return abs(other) <= CLOSE_ENOUGH and any(
            abs(move - math.log(r)) <= CLOSE_ENOUGH for d, r in listed.items()
            if d.isoformat() <= until and _new_shares(r))

    for block, key in (("base", "shares"), ("extra", "shares"), ("extra", "shares_all")):
        a, b = (_block(rec, block).get(key) for rec in (new, old))
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and a > 0 and b > 0:
            count = math.log(a / b)
            if abs(count - closes) > most \
                    and not (before is not None and catches_up(count, closes, before.isoformat())) \
                    and not (not steps and catches_up(closes, count, last)):
                return True
    return False
