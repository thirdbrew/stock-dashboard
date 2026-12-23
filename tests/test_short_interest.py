import datetime as dt
import json

from core.data.short_interest import load_short_interest

DAY = dt.date(2026, 12, 6)
ROWS = [{"symbol": "AAA", "short": 5}, {"symbol": "ZZBLK", "short": 9}]


def test_short_interest_keeps_last_good(tmp_path):
    v, fresh = load_short_interest(DAY, tmp_path, fetch=lambda d: (ROWS, dt.date(2026, 11, 28)))
    assert fresh and v["settlement"] == "2026-11-28" and len(v["rows"]) == 2
    saved = json.loads((tmp_path / "short_interest.json").read_text(encoding="utf-8"))
    assert saved == v

    def down(d):
        raise RuntimeError("down")

    v2, fresh2 = load_short_interest(DAY, tmp_path, fetch=down)
    assert not fresh2 and v2 == v
    v3, fresh3 = load_short_interest(DAY, tmp_path, fetch=lambda d: ([], dt.date(2026, 12, 12)))
    assert not fresh3 and v3 == v
    assert load_short_interest(DAY, tmp_path / "empty", fetch=down) == (None, False)


def _down(d):
    raise RuntimeError("down")


def test_every_row_of_the_source_is_kept_on_disk_and_returned(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKDASH_BLOCKED", "zzblk")
    v, fresh = load_short_interest(DAY, tmp_path, fetch=lambda d: (ROWS, "2026-11-28"))
    assert fresh and [r["symbol"] for r in v["rows"]] == [r["symbol"] for r in ROWS]
    saved = json.loads((tmp_path / "short_interest.json").read_text(encoding="utf-8"))
    assert [r["symbol"] for r in saved["rows"]] == [r["symbol"] for r in ROWS]
    assert saved["rows"] == ROWS


def test_a_blocked_ticker_does_not_change_the_cached_file(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKDASH_BLOCKED", "zzblk")
    v, fresh = load_short_interest(DAY, tmp_path / "a", fetch=lambda d: (ROWS, "2026-11-28"))
    monkeypatch.delenv("STOCKDASH_BLOCKED")
    w, _ = load_short_interest(DAY, tmp_path / "b", fetch=lambda d: (ROWS, "2026-11-28"))
    assert fresh and v == w
    assert ((tmp_path / "a" / "short_interest.json").read_bytes()
            == (tmp_path / "b" / "short_interest.json").read_bytes())


def test_a_failed_fetch_returns_the_cached_file_whole(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKDASH_BLOCKED", "zzblk")
    path = tmp_path / "short_interest.json"
    path.write_text(json.dumps({"rows": ROWS, "settlement": "2026-11-28"}), encoding="utf-8")
    before = path.read_bytes()
    v, fresh = load_short_interest(DAY, tmp_path, fetch=_down)
    assert not fresh and v["rows"] == ROWS
    assert path.read_bytes() == before
