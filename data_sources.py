"""Shared exchange data-fetching helpers (crypto and tokenized-stock perpetuals)."""

import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import pandas as pd
import requests
import streamlit as st

_BINANCE_URL      = "https://fapi.binance.com/fapi/v1/klines"
_BYBIT_URL        = "https://api.bybit.com/v5/market/kline"
_OKX_URL          = "https://www.okx.com/api/v5/market/candles"
_OKX_HISTORY_URL  = "https://www.okx.com/api/v5/market/history-candles"
_GATE_URL         = "https://api.gateio.ws/api/v4/futures/usdt/candlesticks"

_BINANCE_COLS = [
    "open_time", "open", "high", "low", "close", "volume",
    "close_time", "qvol", "trades", "tbv", "tqv", "_",
]


def _okx_symbol(s: str) -> str:
    # BTCUSDT → BTC-USDT-SWAP
    return (s[:-4] + "-USDT-SWAP") if s.upper().endswith("USDT") else s


def _gate_symbol(s: str) -> str:
    # BTCUSDT → BTC_USDT
    return (s[:-4] + "_USDT") if s.upper().endswith("USDT") else s


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_active_symbols(src: str, stocks_only: bool = False, crypto_only: bool = False) -> set:
    """Return the set of currently-tradable USDT-margined perpetual symbols on `src`,
    in the app's canonical "TICKERUSDT" form. Returns an empty set on any failure so
    callers can fall back to a hardcoded list.

    Each exchange lists crypto, tokenized equities, and (on some) commodities/indices/
    forex side by side under the same perpetual-futures endpoint, so `stocks_only`
    filters down to just the tokenized-equity perpetuals using each exchange's own
    instrument-classification field rather than guessing from the ticker text.
    `crypto_only` likewise keeps just the crypto perpetuals.
    """
    try:
        if src == "Binance":
            r = requests.get("https://fapi.binance.com/fapi/v1/exchangeInfo", timeout=10)
            r.raise_for_status()
            return {s["symbol"] for s in r.json()["symbols"]
                    if s.get("status") == "TRADING"
                    and (not stocks_only or s.get("underlyingType") == "EQUITY")
                    and (not crypto_only or s.get("underlyingType") == "COIN")}

        elif src == "Bybit":
            r = requests.get("https://api.bybit.com/v5/market/instruments-info",
                             params={"category": "linear"}, timeout=10)
            r.raise_for_status()
            body = r.json()
            if body.get("retCode") != 0:
                return set()
            return {s["symbol"] for s in body["result"]["list"]
                    if s.get("status") == "Trading"
                    and (not stocks_only or s.get("symbolType") == "stock")
                    and (not crypto_only or s.get("symbolType") in ("", "innovation"))}

        elif src == "OKX":
            r = requests.get("https://www.okx.com/api/v5/public/instruments",
                             params={"instType": "SWAP"}, timeout=10)
            r.raise_for_status()
            body = r.json()
            if body.get("code") != "0":
                return set()
            return {d["instId"][:-10] + "USDT" for d in body["data"]
                    if d.get("state") == "live" and d["instId"].endswith("-USDT-SWAP")
                    and (not stocks_only or d.get("instCategory") == "3")
                    and (not crypto_only or d.get("instCategory") == "1")}

        else:  # Gate.io
            r = requests.get("https://api.gateio.ws/api/v4/futures/usdt/contracts", timeout=10)
            r.raise_for_status()
            return {c["name"][:-5] + "USDT" for c in r.json()
                    if not c.get("in_delisting") and c.get("name", "").endswith("_USDT")
                    and (not stocks_only or c.get("contract_type") == "stocks")
                    and (not crypto_only or c.get("contract_type") == "")}
    except (requests.RequestException, KeyError, ValueError, TypeError):
        return set()


# Exchange-native codes for the long candles that cover a symbol's whole history, and
# how many to request. Gate.io has no calendar month and its 30-day candles are broken
# for older contracts (flat price, zero volume), so it uses weekly ones.
_LONG_BAR = {"Binance": ("1M", 120), "Bybit": ("M", 120), "OKX": ("1Mutc", 120), "Gate.io": ("7d", 2000)}
DAILY_BAR = {"Binance": "1d", "Bybit": "D", "OKX": "1Dutc", "Gate.io": "1d"}


def _fetch_raw_candles(symbol: str, src: str, bar: str, limit: int = 120,
                       from_ms: int = None, to_ms: int = None) -> pd.DataFrame:
    """Fetch candles using an exchange-native `bar` code (e.g. monthly): the latest `limit`
    candles, or those opening between `from_ms` and `to_ms` (inclusive) when given."""
    if from_ms is not None and to_ms is None:
        to_ms = int(time.time() * 1000)
    if src == "Binance":
        params = {"symbol": symbol, "interval": bar, "limit": limit}
        if from_ms is not None:
            params.update(startTime=from_ms, endTime=to_ms)
        r = requests.get(_BINANCE_URL, params=params, timeout=10)
        r.raise_for_status()
        df = pd.DataFrame(r.json(), columns=_BINANCE_COLS)
        df["open_time"] = pd.to_datetime(df["open_time"], unit="ms")

    elif src == "Bybit":
        params = {"category": "linear", "symbol": symbol, "interval": bar, "limit": limit}
        if from_ms is not None:
            params.update(start=from_ms, end=to_ms)
        r = requests.get(_BYBIT_URL, params=params, timeout=10)
        r.raise_for_status()
        body = r.json()
        if body.get("retCode") != 0:
            raise ValueError(body.get("retMsg", "Bybit error"))
        df = pd.DataFrame(body["result"]["list"],
                          columns=["open_time", "open", "high", "low", "close", "volume", "turnover"])
        df = df.iloc[::-1].reset_index(drop=True)
        df["open_time"] = pd.to_datetime(df["open_time"].astype(int), unit="ms")

    elif src == "OKX":
        url = _OKX_URL
        params = {"instId": _okx_symbol(symbol), "bar": bar, "limit": min(limit, 300)}
        if from_ms is not None:
            # OKX's bounds are exclusive, and "after" means older than.
            params.update(before=from_ms - 1, after=to_ms + 1)
            # The main endpoint only reaches back 1,440 candles; the history one goes
            # further but may lack the newest candles.
            if from_ms < (time.time() - 1400 * 86400) * 1000:
                url = _OKX_HISTORY_URL
                params["limit"] = min(limit, 100)
        r = requests.get(url, params=params, timeout=10)
        r.raise_for_status()
        body = r.json()
        if body.get("code") != "0":
            raise ValueError(body.get("msg", "OKX error"))
        df = pd.DataFrame(body["data"],
                          columns=["open_time", "open", "high", "low", "close",
                                   "vol", "volCcy", "volCcyQuote", "confirm"])
        df = df.iloc[::-1].reset_index(drop=True)
        df["open_time"] = pd.to_datetime(df["open_time"].astype(int), unit="ms")

    else:  # Gate.io
        params = {"contract": _gate_symbol(symbol), "interval": bar}
        if from_ms is not None:
            params.update({"from": from_ms // 1000, "to": to_ms // 1000})  # rejects "limit" here
        else:
            params["limit"] = limit
        r = requests.get(_GATE_URL, params=params, timeout=10)
        r.raise_for_status()
        body = r.json()
        if isinstance(body, dict) and "label" in body:
            raise ValueError(body.get("message", "Gate.io error"))
        df = pd.DataFrame(body).rename(
            columns={"t": "open_time", "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})
        if df.empty:
            return pd.DataFrame(columns=["open", "high", "low", "close"],
                                index=pd.DatetimeIndex([], name="open_time"))
        df["open_time"] = pd.to_datetime(df["open_time"].astype(int), unit="s")

    if df.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close"],
                            index=pd.DatetimeIndex([], name="open_time"))

    for col in ["open", "high", "low", "close"]:
        df[col] = df[col].astype(float)
    return df[["open_time", "open", "high", "low", "close"]].set_index("open_time")


def price_extremes(symbol: str, src: str) -> dict:
    """Current price plus this-year and all-time (since futures listing) high/low for
    `symbol` on `src`. Uses long candles so the whole history fits in one request; the
    "*_date" values are therefore candle open dates until `with_exact_dates` refines them.
    Returns None when the exchange has no data for the symbol.

    Not cached on purpose so it's safe to call from worker threads; callers cache the
    aggregated result instead.
    """
    candles = _fetch_raw_candles(symbol, src, *_LONG_BAR[src])
    if candles.empty:
        return None

    year_start = pd.Timestamp(pd.Timestamp.now("UTC").year, 1, 1)
    if src == "Gate.io":
        ytd = _fetch_raw_candles(symbol, src, DAILY_BAR[src], from_ms=int(year_start.timestamp() * 1000))
    else:
        ytd = candles[candles.index >= year_start]
    return summarize_extremes(candles, ytd)


def summarize_extremes(candles, ytd):
    """The price-extremes dict used by both pages, from all candles and this year's."""
    if ytd.empty:
        ytd = candles.iloc[-1:]
    return {
        "current": float(candles["close"].iloc[-1]),
        "year_low": float(ytd["low"].min()),
        "year_low_date": ytd["low"].idxmin(),
        "year_high": float(ytd["high"].max()),
        "year_high_date": ytd["high"].idxmax(),
        "ath": float(candles["high"].max()),
        "ath_date": candles["high"].idxmax(),
        "atl": float(candles["low"].min()),
        "atl_date": candles["low"].idxmin(),
        "months_listed": candles.index.to_period("M").nunique(),
    }


@lru_cache(maxsize=5000)
def _exact_day(symbol, src, candle_start, column, price):
    """The (UTC) day `price` was reached within the long candle opening at `candle_start`.
    Raises when it can't be determined, so that failures aren't cached."""
    span = pd.Timedelta(days=7) if src == "Gate.io" else pd.offsets.MonthBegin(1)
    end = candle_start + span - pd.Timedelta(milliseconds=1)
    days = _fetch_raw_candles(symbol, src, DAILY_BAR[src], limit=31,
                              from_ms=int(candle_start.timestamp() * 1000), to_ms=int(end.timestamp() * 1000))
    reached = days[days["low"] <= price] if column == "low" else days[days["high"] >= price]
    if reached.empty:
        raise ValueError(f"{symbol}: no day matches {column} {price}")
    return reached.index[0]


@st.cache_data(show_spinner=False, max_entries=50)
def with_exact_dates(extremes, src):
    """Copy of {symbol: price_extremes(...)} with every "*_date" narrowed to the exact day,
    or None where that fails. Costs up to four requests per symbol, so call it only for
    the rows being shown."""
    def work(item):
        symbol, ext = item
        ext = dict(ext)
        for key, column in (("year_low", "low"), ("year_high", "high"), ("ath", "high"), ("atl", "low")):
            if src == "Gate.io" and key.startswith("year"):
                continue  # already from daily candles
            try:
                ext[f"{key}_date"] = _exact_day(symbol, src, ext[f"{key}_date"], column, ext[key])
            except (requests.RequestException, KeyError, ValueError, TypeError):
                ext[f"{key}_date"] = None
        return symbol, ext

    with ThreadPoolExecutor(max_workers=5) as pool:
        return dict(pool.map(work, extremes.items()))
