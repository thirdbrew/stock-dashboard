from pathlib import Path

import pytest

from core.blocked import BLOCKED_FILE, ENV_VAR, blocked_tickers, parse_blocked


def test_parse_blocked_commas_newlines_comments_blanks():
    assert parse_blocked("# c\nzzf1, zzf2 # trailing\n\n,\nBRK.B\n") == {"ZZF1", "ZZF2", "BRK-B"}


def test_env_and_file_union(tmp_path):
    f = tmp_path / "b.txt"
    f.write_text("# c\nzzf1\n", encoding="utf-8")
    assert ENV_VAR == "STOCKDASH_BLOCKED"
    assert blocked_tickers({"STOCKDASH_BLOCKED": " zzb1, ZZB2 ,,"}, f) == {"ZZB1", "ZZB2", "ZZF1"}


def test_extra_is_added_and_canonical(tmp_path):
    assert blocked_tickers({}, tmp_path / "missing.txt", extra=["zz.x"]) == {"ZZ-X"}


def test_missing_file_is_empty(tmp_path):
    assert blocked_tickers({}, tmp_path / "missing.txt") == set()


def test_repo_file_is_empty():
    assert BLOCKED_FILE.name == "blocked_tickers.txt"
    assert blocked_tickers({}) == set()


def test_file_with_a_utf8_bom_is_read(tmp_path):
    f = tmp_path / "b.txt"
    f.write_bytes(b"\xef\xbb\xbf# c\nzzf1\n")
    assert blocked_tickers({}, f) == {"ZZF1"}
    g = tmp_path / "c.txt"
    g.write_bytes(b"\xef\xbb\xbfzzf2\n")
    assert blocked_tickers({}, g) == {"ZZF2"}


def test_a_malformed_entry_names_its_position_and_never_its_text():
    secret = "ZZBLK;oops"
    with pytest.raises(ValueError) as e:
        parse_blocked(f"# c\nzzf1, zzf2\n\n{secret}\n")
    assert str(e.value) == "blocked list entry 3 is not a ticker"
    assert "ZZBLK" not in str(e.value) and "oops" not in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__ is True
    assert "ZZBLK" not in repr(e.value.args)


def test_the_position_counts_entries_not_lines():
    with pytest.raises(ValueError, match=r"^blocked list entry 1 is not a ticker$"):
        parse_blocked("a b")
    with pytest.raises(ValueError, match=r"^blocked list entry 4 is not a ticker$"):
        parse_blocked("one, two # note\n,\nthree, ../x")


def test_the_environment_variable_error_does_not_echo_the_entry():
    with pytest.raises(ValueError) as e:
        blocked_tickers({"STOCKDASH_BLOCKED": "zzb1,not a ticker"}, Path("missing.txt"))
    assert str(e.value) == "blocked list entry 2 is not a ticker"
