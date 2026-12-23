"""FINRA short interest with a keep-last-good JSON cache (cache/short_interest.json).

The cache holds every row of the source file, exactly as published: the percentile of a stock is
its place among all rows, so the file is kept whole."""

from datetime import date
from pathlib import Path

from core.data.cache import keep_last_good, read_json, write_json
from core.metrics import fair_value


def _valid(v) -> bool:
    return (isinstance(v, dict) and isinstance(v.get("rows"), list) and len(v["rows"]) > 0
            and bool(v.get("settlement")))


def load_short_interest(today: date, cache_dir: Path,
                        fetch=fair_value.fetch_short_interest) -> tuple[dict | None, bool]:
    """({"rows": [...], "settlement": "YYYY-MM-DD"}, fresh). An empty or failed fetch leaves the
    cache alone and returns it with fresh False. Every row of the source is kept, on disk and
    returned."""
    path = Path(cache_dir) / "short_interest.json"

    def get():
        rows, settlement = fetch(today)
        return {"rows": list(rows or []),
                "settlement": settlement.isoformat() if hasattr(settlement, "isoformat")
                else settlement}

    def load():
        v = read_json(path)
        return {"rows": v["rows"], "settlement": v["settlement"]} if _valid(v) else None

    return keep_last_good(get, load, lambda v: write_json(path, v), _valid)
