import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest

from core.data.cache import clean_json, keep_last_good, read_json, write_json


def boom(name):
    raise AssertionError(f"non-standard constant {name}")


def test_keep_last_good_on_exception_and_invalid():
    saved = []

    def bad():
        raise RuntimeError("down")

    assert keep_last_good(bad, lambda: {"a": 1}, saved.append) == ({"a": 1}, False)
    assert keep_last_good(lambda: None, lambda: {"a": 1}, saved.append) == ({"a": 1}, False)
    assert keep_last_good(lambda: [], lambda: [9], saved.append, valid=bool) == ([9], False)
    assert keep_last_good(bad, lambda: None, saved.append) == (None, False)
    assert saved == []
    assert keep_last_good(lambda: {"b": 2}, lambda: {"a": 1}, saved.append) == ({"b": 2}, True)
    assert saved == [{"b": 2}]


def test_write_json_nan_is_null(tmp_path):
    p = tmp_path / "sub" / "x.json"
    obj = {"a": float("nan"), "b": [float("inf"), -float("inf"), 1.5], "c": (1, 2),
           "d": dt.date(2026, 1, 2), "e": np.float64("nan"), "f": np.int64(3),
           "g": pd.Timestamp("2026-03-04"), "h": pd.NaT}
    write_json(p, obj)
    got = json.loads(p.read_text(encoding="utf-8"), parse_constant=boom)
    assert got == {"a": None, "b": [None, None, 1.5], "c": [1, 2], "d": "2026-01-02",
                   "e": None, "f": 3, "g": "2026-03-04", "h": None}
    assert read_json(p) == got
    assert [f.name for f in p.parent.iterdir()] == ["x.json"]


def test_read_json_missing_or_corrupt_is_none(tmp_path):
    assert read_json(tmp_path / "nope.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert read_json(bad) is None


def test_clean_json_is_pure():
    src = {"a": (1, float("nan"))}
    assert clean_json(src) == {"a": [1, None]}
    assert isinstance(src["a"], tuple)


def test_keep_last_good_reports_the_exception_type_only_on_stderr(capsys):
    def bad():
        raise ConnectionError("secret path C:/somewhere and a token")

    assert keep_last_good(bad, lambda: {"a": 1}, lambda v: None) == ({"a": 1}, False)
    out, err = capsys.readouterr()
    assert out == "" and err == "fetch failed: ConnectionError\n"
    assert err.isascii() and "secret" not in err
    # an invalid result is not an exception and says nothing
    keep_last_good(lambda: None, lambda: None, lambda v: None)
    assert capsys.readouterr() == ("", "")
