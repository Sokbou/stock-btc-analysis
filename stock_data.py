"""Stock prices from Yahoo Finance or from an exchange's tokenized-stock perpetuals."""

import re
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import streamlit as st
import yfinance as yf

from data_sources import (
    DAILY_BAR, _fetch_raw_candles, fetch_active_symbols, price_extremes, summarize_extremes, with_exact_dates,
)

YAHOO = "Yahoo Finance"
# Most daily candles one request can return.
MAX_DAILY = {"Binance": 1000, "Bybit": 1000, "OKX": 300, "Gate.io": 1000}


def parse_tickers(text):
    """Split user input into unique upper-case tickers, keeping their order."""
    return list(dict.fromkeys(text.upper().replace(",", " ").split()))


def _yahoo_history(ticker, interval, **window):
    # Yahoo writes share classes with a dash: BRK.B -> BRK-B.
    if ticker.endswith((".A", ".B")):
        ticker = ticker[:-2] + "-" + ticker[-1]
    # auto_adjust=False: adjusted for splits but not dividends, i.e. real traded prices.
    df = yf.Ticker(ticker).history(interval=interval, auto_adjust=False, **window)
    if df.empty:
        return df
    df.index = df.index.tz_localize(None).normalize()
    return df[["High", "Low", "Close"]].rename(columns=str.lower).dropna()


def _yahoo_extremes(ticker):
    # Daily, not monthly: Yahoo's monthly bars can miss a stock's earliest years.
    df = _yahoo_history(ticker, "1d", period="max")
    df = df[df["low"] > 0] if not df.empty else df  # very old rows can hold zeros
    if df.empty:
        return None
    ytd = df[df.index.year == pd.Timestamp.now("UTC").year]
    return summarize_extremes(df, ytd)


def _run_parallel(tickers, fetch):
    """Return ({ticker: result}, [failed tickers]); one bad ticker never stops the rest."""
    def work(ticker):
        for attempt in range(2):
            try:
                return fetch(ticker)
            except Exception:  # yfinance raises many types (rate limit, network, parsing)
                if attempt == 0:
                    time.sleep(1)
        return None

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = dict(zip(tickers, pool.map(work, tickers)))
    return ({t: r for t, r in results.items() if r is not None},
            [t for t, r in results.items() if r is None])


@st.cache_data(show_spinner=False, max_entries=20)
def load_stock_extremes(tickers, src, cache_bust):
    """({ticker: price extremes}, failed). Exchange dates still need `exact_stock_dates`."""
    return _fetch_extremes(tickers, src)


def _fetch_extremes(tickers, src):
    def fetch(ticker):
        ext = _yahoo_extremes(ticker) if src == YAHOO else price_extremes(ticker + "USDT", src)
        return ext if ext and min(ext["year_low"], ext["atl"]) > 0 else None
    return _run_parallel(tickers, fetch)


def exact_stock_dates(extremes, src):
    if src == YAHOO:
        return extremes  # built from daily prices, so already exact
    dated = with_exact_dates({t + "USDT": ext for t, ext in extremes.items()}, src)
    return {symbol[:-4]: ext for symbol, ext in dated.items()}


# ── Near all-time low scan ────────────────────────────────────────────────────
YAHOO_SCAN_SIZE = 1000  # largest US-listed stocks by market value
# Preferred shares and exchange-traded debt, which Yahoo lists as ordinary stocks.
_NOT_COMMON = re.compile(r"%|\b(notes?|debentures?|preferred|pfd|subordinated)\b", re.IGNORECASE)

# Many carry only the parent company's name, but Nasdaq marks them with a fifth letter.
_NASDAQ_NOT_COMMON = re.compile(r"[A-Z]{4}[GHIMNOPZ]")


def pct_above_low(ext):
    return (ext["current"] / ext["atl"] - 1) * 100


def _yahoo_universe():
    """[(ticker, company, % above 52-week low, months since listing)] for the scan."""
    query = yf.EquityQuery("and", [
        yf.EquityQuery("eq", ["region", "us"]),
        yf.EquityQuery("is-in", ["exchange", "NMS", "NGM", "NCM", "NYQ", "ASE"]),
    ])
    found = {}
    for offset in range(0, YAHOO_SCAN_SIZE, 250):
        page = yf.screen(query, offset=offset, size=250, sortField="intradaymarketcap", sortAsc=False)
        for q in page["quotes"]:
            names = f"{q.get('longName', '')} {q.get('shortName', '')}"
            if "-P" in q["symbol"] or _NASDAQ_NOT_COMMON.fullmatch(q["symbol"]) or _NOT_COMMON.search(names):
                continue
            price, low = q.get("regularMarketPrice"), q.get("fiftyTwoWeekLow")
            above = (price / low - 1) * 100 if price and low else 0.0
            listed = q.get("firstTradeDateMilliseconds")
            months = (time.time() * 1000 - listed) / (30.44 * 86400 * 1000) if listed is not None else None
            found[q["symbol"]] = (q["symbol"], q.get("longName") or q.get("shortName") or "—", above, months)
    return list(found.values())


@st.cache_data(show_spinner=False, max_entries=10)
def scan_near_low(src, top_n, min_months, excluded, cache_bust):
    """The `top_n` stocks trading closest above their all-time low.

    Returns {"top": {ticker: extremes}, "names": {ticker: company}, "scanned": stocks
    considered, "failed": [tickers]}. Raises if the list of stocks can't be loaded.
    """
    if src != YAHOO:
        tickers = sorted({s[:-4] for s in fetch_active_symbols(src, stocks_only=True)} - set(excluded))
        if not tickers:
            raise ValueError(f"{src} returned no stocks")
        extremes, failed = _fetch_extremes(tickers, src)
        names, scanned = {}, len(tickers)
    else:
        universe = [u for u in _yahoo_universe()
                    if u[0] not in excluded and (u[3] is None or u[3] >= min_months - 1)]
        if not universe:
            raise ValueError("Yahoo Finance returned no stocks")
        names, scanned = {u[0]: u[1] for u in universe}, len(universe)
        # A stock is never closer to its all-time low than to its 52-week low. So go
        # through them by distance from the 52-week low, and stop downloading full
        # histories once the next one can no longer make the top list.
        universe.sort(key=lambda u: u[2])
        extremes, failed = {}, []
        for i in range(0, len(universe), 25):
            best = sorted(pct_above_low(e) for e in extremes.values() if e["months_listed"] >= min_months)
            if len(best) >= top_n and best[top_n - 1] <= universe[i][2]:
                break
            loaded, bad = _fetch_extremes([u[0] for u in universe[i:i + 25]], src)
            extremes.update(loaded)
            failed += bad
    if not extremes:
        raise ValueError(f"{src} returned no price history")
    eligible = [(t, e) for t, e in extremes.items() if e["months_listed"] >= min_months]
    top = dict(sorted(eligible, key=lambda item: pct_above_low(item[1]))[:top_n])
    return {"top": top, "names": names, "scanned": scanned, "failed": failed}


@st.cache_data(show_spinner=False, max_entries=20)
def load_daily_closes(tickers, src, start, cache_bust):
    """Daily closes since `start` (None = all history): (DataFrame by ticker, failed)."""
    def fetch(ticker):
        if src == YAHOO:
            window = {"period": "max"} if start is None else {"start": start}
            df = _yahoo_history(ticker, "1d", **window)
        else:
            limit = MAX_DAILY[src]
            if start is not None:
                limit = min(limit, (pd.Timestamp.now() - pd.Timestamp(start)).days + 2)
            df = _fetch_raw_candles(ticker + "USDT", src, DAILY_BAR[src], limit)
            if start is not None:
                df = df[df.index >= pd.Timestamp(start)]
        return None if df.empty else df["close"]

    series, failed = _run_parallel(tickers, fetch)
    return pd.DataFrame(series).sort_index(), failed


def to_pct_change(closes):
    """% change of each column from the first date on which every column has a price."""
    if closes.empty:
        return closes
    common = closes.ffill().dropna()
    return (common / common.iloc[0] - 1) * 100 if not common.empty else common
