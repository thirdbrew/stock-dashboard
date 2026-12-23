"""The ticker universe: a fixed ETF list plus the S&P 500, minus blocked tickers."""

import csv
import html
import os
import re
from collections.abc import Iterable
from pathlib import Path

import requests

from core.symbols import canonical

ETFS: list[tuple[str, str]] = [
    ("SPY", "SPDR S&P 500 ETF Trust"), ("IVV", "iShares Core S&P 500 ETF"),
    ("VOO", "Vanguard S&P 500 ETF"), ("VTI", "Vanguard Total Stock Market ETF"),
    ("QQQ", "Invesco QQQ Trust"), ("IWM", "iShares Russell 2000 ETF"),
    ("DIA", "SPDR Dow Jones Industrial Average ETF Trust"), ("VT", "Vanguard Total World Stock ETF"),
    ("VEA", "Vanguard FTSE Developed Markets ETF"), ("VWO", "Vanguard FTSE Emerging Markets ETF"),
    ("EFA", "iShares MSCI EAFE ETF"), ("EEM", "iShares MSCI Emerging Markets ETF"),
    ("VXUS", "Vanguard Total International Stock ETF"), ("ACWI", "iShares MSCI ACWI ETF"),
    ("XLB", "Materials Select Sector SPDR Fund"), ("XLC", "Communication Services Select Sector SPDR Fund"),
    ("XLE", "Energy Select Sector SPDR Fund"), ("XLF", "Financial Select Sector SPDR Fund"),
    ("XLI", "Industrial Select Sector SPDR Fund"), ("XLK", "Technology Select Sector SPDR Fund"),
    ("XLP", "Consumer Staples Select Sector SPDR Fund"), ("XLRE", "Real Estate Select Sector SPDR Fund"),
    ("XLU", "Utilities Select Sector SPDR Fund"), ("XLV", "Health Care Select Sector SPDR Fund"),
    ("XLY", "Consumer Discretionary Select Sector SPDR Fund"), ("SMH", "VanEck Semiconductor ETF"),
    ("XBI", "SPDR S&P Biotech ETF"), ("KRE", "SPDR S&P Regional Banking ETF"),
    ("ITB", "iShares U.S. Home Construction ETF"), ("AGG", "iShares Core U.S. Aggregate Bond ETF"),
    ("BND", "Vanguard Total Bond Market ETF"), ("TLT", "iShares 20+ Year Treasury Bond ETF"),
    ("IEF", "iShares 7-10 Year Treasury Bond ETF"), ("SHY", "iShares 1-3 Year Treasury Bond ETF"),
    ("LQD", "iShares iBoxx $ Investment Grade Corporate Bond ETF"),
    ("HYG", "iShares iBoxx $ High Yield Corporate Bond ETF"),
    ("TIP", "iShares TIPS Bond ETF"), ("MUB", "iShares National Muni Bond ETF"),
    ("BIL", "SPDR Bloomberg 1-3 Month T-Bill ETF"), ("SGOV", "iShares 0-3 Month Treasury Bond ETF"),
    ("EMB", "iShares J.P. Morgan USD Emerging Markets Bond ETF"),
    ("MTUM", "iShares MSCI USA Momentum Factor ETF"), ("QUAL", "iShares MSCI USA Quality Factor ETF"),
    ("USMV", "iShares MSCI USA Min Vol Factor ETF"), ("VLUE", "iShares MSCI USA Value Factor ETF"),
    ("SIZE", "iShares MSCI USA Size Factor ETF"), ("IWD", "iShares Russell 1000 Value ETF"),
    ("IWF", "iShares Russell 1000 Growth ETF"), ("VUG", "Vanguard Growth ETF"),
    ("VTV", "Vanguard Value ETF"), ("SCHD", "Schwab U.S. Dividend Equity ETF"),
    ("VIG", "Vanguard Dividend Appreciation ETF"), ("RSP", "Invesco S&P 500 Equal Weight ETF"),
    ("SPLV", "Invesco S&P 500 Low Volatility ETF"), ("GLD", "SPDR Gold Shares"),
    ("SLV", "iShares Silver Trust"), ("DBC", "Invesco DB Commodity Index Tracking Fund"),
    ("VNQ", "Vanguard Real Estate ETF"), ("GDX", "VanEck Gold Miners ETF"),
    ("IBIT", "iShares Bitcoin Trust ETF"), ("FBTC", "Fidelity Wise Origin Bitcoin Fund"),
    ("GBTC", "Grayscale Bitcoin Trust ETF"), ("ETHA", "iShares Ethereum Trust ETF"),
    ("ETHE", "Grayscale Ethereum Trust ETF"), ("BSOL", "Bitwise Solana Staking ETF"),
]

# What each fund of the list above holds, in the words the page shows. Every fund has one.
ETF_GROUPS: dict[str, str] = {t: group for group, tickers in (
    ("Broad US funds", "SPY IVV VOO VTI QQQ IWM DIA"),
    ("World funds", "VT VEA VWO EFA EEM VXUS ACWI"),
    ("Sector funds", "XLB XLC XLE XLF XLI XLK XLP XLRE XLU XLV XLY SMH XBI KRE ITB GDX"),
    ("Bond funds", "AGG BND TLT IEF SHY LQD HYG TIP MUB BIL SGOV EMB"),
    ("Factor funds", "MTUM QUAL USMV VLUE SIZE IWD IWF VUG VTV SCHD VIG RSP SPLV"),
    ("Commodity funds", "GLD SLV DBC"),
    ("Real estate funds", "VNQ"),
    ("Crypto funds", "IBIT FBTC GBTC ETHA ETHE BSOL"),
) for t in tickers.split()}

# The companies with two listed share classes on the list. Each class carries its own share count
# there, so that the company is not counted twice; everywhere else a company's value is made with the
# shares of all its classes. A test looks for a pair in the committed list that is missing here.
SHARE_CLASSES: tuple[tuple[str, str], ...] = (("GOOGL", "GOOG"), ("FOXA", "FOX"), ("NWSA", "NWS"))

# The eleven sector names of the constituents table. A cell that holds anything else is not a
# sector (the table's columns may move one day) and is never written to the universe file.
SECTORS = ("Communication Services", "Consumer Discretionary", "Consumer Staples", "Energy",
           "Financials", "Health Care", "Industrials", "Information Technology", "Materials",
           "Real Estate", "Utilities")

SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
_TABLE = re.compile(r'<table[^>]*id="constituents".*?</table>', re.S)
_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_TAG = re.compile(r"<[^>]+>")


def _text(cell: str) -> str:
    return " ".join(html.unescape(_TAG.sub("", cell)).split())


def load_universe(path: Path, blocked: set[str]) -> list[dict]:
    """Rows of the universe file with canonical tickers; blocked and junk rows are dropped.
    `sector` is "" for a fund and wherever the file holds none (a file written before the column
    existed has none at all)."""
    out = []
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            try:
                t = canonical(row.get("ticker", ""))
            except ValueError:
                continue
            kind = "etf" if (row.get("kind") or "").strip() == "etf" else "stock"
            if t in blocked:
                continue
            out.append({"ticker": t, "name": (row.get("name") or "").strip(), "kind": kind,
                        "sector": (row.get("sector") or "").strip()})
    return out


def _sector(text: str) -> str:
    return text if text in SECTORS else ""


def fetch_sp500(get=requests.get) -> list[tuple[str, str, str]]:
    """(canonical ticker, name, sector) for each row of the constituents table; the sector is ""
    when the third cell is missing or is not one of SECTORS. Network: tests pass get."""
    r = get(SP500_URL, headers={"User-Agent": "stock-dashboard/1.0"}, timeout=30)
    r.raise_for_status()
    table = _TABLE.search(r.text)
    if not table:
        return []
    out = []
    for row in _ROW.findall(table.group(0)):
        cells = _CELL.findall(row)
        if len(cells) < 2:
            continue
        try:
            out.append((canonical(_text(cells[0])), _text(cells[1]),
                        _sector(_text(cells[2]) if len(cells) > 2 else "")))
        except ValueError:
            continue
    return out


def _canon_or_none(t: str) -> str | None:
    try:
        return canonical(t)
    except ValueError:
        return None


def refresh_universe(path: Path, fetch=fetch_sp500, min_rows: int = 480,
                     blocked: Iterable[str] = ()) -> bool:
    """Replace the stock rows with a fresh list, keeping ETF rows. A failed or short fetch leaves
    the file untouched and returns False. Blocked tickers are never written: not from the fetch,
    not from rows already in the file. min_rows is checked before blocked rows are removed.
    A stock the fetch gives no sector for keeps the sector the file has for it."""
    try:
        stocks = fetch()
    except Exception:
        return False
    if len(stocks) < min_rows:
        return False
    block = {c for c in (_canon_or_none(b) for b in blocked) if c}
    with open(path, encoding="utf-8", newline="") as f:
        old = list(csv.DictReader(f))
    etfs = [(r["ticker"], r["name"]) for r in old
            if r.get("kind") == "etf" and _canon_or_none(r["ticker"]) not in block]
    known = {_canon_or_none(r["ticker"]): _sector(r.get("sector") or "") for r in old}
    stocks = [(t, n, _sector(rest[0] if rest else "") or known.get(t, ""))
              for t, n, *rest in stocks if t not in block]
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["ticker", "name", "kind", "sector"])
        w.writerows([t, n, "etf", ""] for t, n in etfs)
        w.writerows([t, n, "stock", s] for t, n, s in stocks)
    os.replace(tmp, path)
    return True
