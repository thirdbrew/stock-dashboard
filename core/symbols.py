"""One canonical spelling for a ticker, and a refusal for anything that is not one."""

import re

_TICKER = re.compile(r"^[A-Z0-9]{1,6}(-[A-Z0-9]{1,3})?$")
_COIN = re.compile(r"-(USD|EUR|GBP|CAD|AUD|JPY)$")


def canonical(ticker: str) -> str:
    """'brk.b', ' BRK-B ' -> 'BRK-B'. Raises ValueError for anything else, before it can reach a
    fetch or a file path."""
    t = str(ticker).strip()
    if t.isascii():              # before upper-casing: a sharp s or a long s must not become S
        t = t.upper().replace(".", "-")
    if not t.isascii() or not _TICKER.match(t):
        raise ValueError(f"not a valid ticker: {str(ticker)[:20]!r}")
    return t


def is_coin(ticker: str) -> bool:
    """True for a coin, which the price source names with the currency it is priced in: BTC-USD.
    `ticker` is canonical."""
    return _COIN.search(ticker) is not None
