import pytest

from core.symbols import canonical


@pytest.mark.parametrize("raw,want", [("brk.b", "BRK-B"), (" BRK-B ", "BRK-B"), ("spy", "SPY")])
def test_canonical(raw, want):
    assert canonical(raw) == want


@pytest.mark.parametrize("bad", ["", "A;B", "../x", "A" * 40, "BRK.B.C", "A B"])
def test_canonical_rejects(bad):
    with pytest.raises(ValueError):
        canonical(bad)


def test_error_quotes_at_most_twenty_characters():
    with pytest.raises(ValueError) as e:
        canonical("A" * 40)
    assert "A" * 21 not in str(e.value)


@pytest.mark.parametrize("bad", ["\u00dfa", "A\u00df", "\u017fpy", "SP\u017f", "\uff33\uff30\uff39",
                                 "spy\u212a", "\u0131bm"])
def test_non_ascii_never_maps_onto_an_ascii_ticker(bad):
    """Upper-casing alone would turn the sharp s into SS and the long s into S."""
    with pytest.raises(ValueError):
        canonical(bad)
