"""Coin High/Low Tracker -- compares each coin's current price against its lowest
and highest price this year and all time (since futures listing), in two sections:
the curated default list, and the top N coins on the exchange trading closest to
their all-time low.
"""

import time
from concurrent.futures import ThreadPoolExecutor

import requests
import streamlit as st

from data_sources import fetch_active_symbols, price_extremes, with_exact_dates
from ui import (
    apply_theme, footer_and_auto_refresh, highlow_row, render_table, sidebar_actions, sidebar_refresh_controls,
)

_PRICE_LABEL = "Current Price (USDT)"

_DEFAULT_SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
    "GMTUSDT", "AVAXUSDT", "ADAUSDT",
    "SUIUSDT",
]

# Pegged coins always trade near their low, so they're left out of the ATL scan.
_STABLECOINS = {"USDCUSDT", "FDUSDUSDT", "USDEUSDT", "TUSDUSDT", "DAIUSDT", "USD1USDT", "PYUSDUSDT", "RLUSDUSDT"}

# Coins not listed here show "—" in the Coin Group column.
_COIN_GROUPS = {
    "BTCUSDT": "Layer 1", "ETHUSDT": "Layer 1", "SOLUSDT": "Layer 1", "BNBUSDT": "Layer 1",
    "XRPUSDT": "Layer 1", "ADAUSDT": "Layer 1", "AVAXUSDT": "Layer 1", "TRXUSDT": "Layer 1",
    "DOTUSDT": "Layer 1", "SUIUSDT": "Layer 1", "APTUSDT": "Layer 1", "NEARUSDT": "Layer 1",
    "TONUSDT": "Layer 1", "LTCUSDT": "Layer 1",
    "ARBUSDT": "Layer 2", "OPUSDT": "Layer 2", "POLUSDT": "Layer 2", "IMXUSDT": "Layer 2",
    "GMTUSDT": "Move-to-Earn", "AXSUSDT": "GameFi", "BIGTIMEUSDT": "GameFi",
    "SANDUSDT": "Metaverse", "MANAUSDT": "Metaverse", "GALAUSDT": "GameFi", "ENJUSDT": "GameFi",
    "FLOKIUSDT": "Meme", "DOGEUSDT": "Meme", "PEPEUSDT": "Meme", "SHIBUSDT": "Meme",
    "WIFUSDT": "Meme", "BONKUSDT": "Meme",
    "LINKUSDT": "Oracle",
    "TAOUSDT": "AI", "WLDUSDT": "AI", "VIRTUALUSDT": "AI", "KAITOUSDT": "AI", "FETUSDT": "AI",
    "UNIUSDT": "DeFi", "AAVEUSDT": "DeFi",
}

# ── Sidebar ───────────────────────────────────────────────────────────────────
with st.sidebar:
    st.title("⚙️ Settings")

    dark_mode = st.toggle("🌙 Dark mode", key="dark_mode")

    exchange = st.radio(
        "Data source",
        ["OKX", "Gate.io", "Bybit", "Binance"],
        horizontal=True,
        help="OKX / Gate.io work on Streamlit Cloud. Bybit / Binance may be geo-blocked on cloud servers.",
        key="exchange",
    )

    sidebar_refresh_controls()

    st.divider()
    st.subheader("Near All-Time Low scan")

    scan_enabled = st.toggle(
        "Scan all coins on exchange",
        help="Fetches price history for every active crypto perpetual on the exchange "
             "(stocks, commodities, forex and indices excluded) -- hundreds of symbols, so the first load is slow. "
             "Results are cached for the scan refresh period below.",
        key="scan_enabled",
    )
    top_n = st.number_input("Top N coins", min_value=5, max_value=100, step=5, key="top_n")
    min_months = st.number_input(
        "Min. months listed",
        min_value=0, max_value=60, step=1,
        help="Skip coins listed on the exchange for fewer months than this. Newly listed "
             "coins often sit near their all-time low simply because they have little history.",
        key="min_months",
    )
    scan_refresh_min = st.slider(
        "Scan refresh (minutes)", min_value=5, max_value=240, step=5, key="scan_refresh_min"
    )
    excluded_coins = st.text_area(
        "Excluded coins",
        help="Coins to hide from this section, separated by commas, spaces or new lines "
             "(e.g. FOGO, BILL). The USDT suffix is optional.",
        key="excluded_coins",
    )

    sidebar_actions()

apply_theme(dark_mode)

st.title("📉 Coin High/Low Tracker")
st.caption(
    "Current price vs. the lowest (LAT) and highest (HAT) price this year and all time. "
    "\"All time\" means since the coin's perpetual futures listing on the selected exchange. "
    "Dates are in UTC."
)

# ── Data fetching ────────────────────────────────────────────────────────────────
bust = int(time.time() // st.session_state.refresh_sec)
scan_bust = int(time.time() // (scan_refresh_min * 60))


def _fetch_one(symbol, src):
    """price_extremes with one retry -- exchanges occasionally rate-limit bursts."""
    for attempt in range(2):
        try:
            return price_extremes(symbol, src)
        except (ValueError, KeyError, requests.RequestException):
            if attempt == 0:
                time.sleep(1)
    raise ValueError(f"{symbol}: fetch failed")


@st.cache_data(show_spinner=False, max_entries=20)
def load_extremes(symbols, src, cache_bust):
    """Fetch price extremes for every symbol in parallel.

    Returns (extremes, failed) where extremes maps symbol to its price extremes and
    failed is a list of symbols that couldn't be resolved (missing data or a fetch error).
    """
    def work(symbol):
        try:
            return symbol, _fetch_one(symbol, src)
        except ValueError:
            return symbol, None

    # Few workers -- OKX's candles endpoint allows ~20 requests/second.
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(work, symbols))

    extremes, failed = {}, []
    for symbol, ext in results:
        if not ext or min(ext["year_low"], ext["atl"]) <= 0:
            failed.append(symbol)
            continue
        extremes[symbol] = ext
    return extremes, failed


def build_rows(extremes):
    """Table rows, in order, with the exact day of each high and low."""
    return [{
        "Coin": symbol.removesuffix("USDT"),
        "Coin Group": _COIN_GROUPS.get(symbol, "—"),
        **highlow_row(ext, _PRICE_LABEL),
    } for symbol, ext in with_exact_dates(extremes, exchange).items()]


# ── Section 1: default coin list ─────────────────────────────────────────────────
st.subheader("⭐ Watchlist")

try:
    with st.spinner(f"Fetching price history from {exchange} Futures…"):
        extremes, failed = load_extremes(tuple(_DEFAULT_SYMBOLS), exchange, bust)
        rows = build_rows(extremes)
except requests.ConnectionError:
    st.error(f"Cannot reach {exchange} API — check your internet connection.")
    st.stop()
except Exception as e:
    st.error(f"Unexpected error: {e}")
    st.stop()

if failed:
    st.warning(f"Couldn't resolve: {', '.join(failed)}. They may be delisted or unavailable on {exchange}.")

if rows:
    # Coins closest to this year's low first.
    render_table(sorted(rows, key=lambda r: r["% LAT This Year"]), _PRICE_LABEL)
else:
    st.info("No data available for the watchlist coins.")

# ── Section 2: coins closest to their all-time low ────────────────────────────────
st.subheader(f"🔻 Top {top_n} Coins Closest to All-Time Low")

if not scan_enabled:
    st.info("Turn on **Scan all coins on exchange** in the sidebar to load this section.")
else:
    scan_symbols = sorted(fetch_active_symbols(exchange, crypto_only=True) - _STABLECOINS)
    if not scan_symbols:
        st.error(f"Couldn't fetch active symbols from {exchange}. Try again later.")
    else:
        try:
            with st.spinner(f"Scanning {len(scan_symbols)} coins on {exchange} — first load can take a few minutes…"):
                scanned, scan_failed = load_extremes(tuple(scan_symbols), exchange, scan_bust)
        except requests.ConnectionError:
            st.error(f"Cannot reach {exchange} API — check your internet connection.")
            scanned, scan_failed = {}, []

        excluded = {c.upper().removesuffix("USDT") for c in excluded_coins.replace(",", " ").split()}
        eligible = [(s, ext) for s, ext in scanned.items()
                    if ext["months_listed"] >= min_months and s.removesuffix("USDT") not in excluded]
        top = dict(sorted(eligible, key=lambda item: item[1]["current"] / item[1]["atl"])[:top_n])
        st.caption(
            f"Scanned {len(scanned)} of {len(scan_symbols)} coins "
            f"({len(scan_failed)} unavailable), {len(eligible)} listed ≥ {min_months} months "
            f"after excluding {len(excluded)} coin(s). "
            f"Sorted by % above all-time low, closest to 0% first. "
            f"Scan refreshes every {scan_refresh_min} min."
        )
        if top:
            with st.spinner("Looking up dates…"):
                top_rows = build_rows(top)
            render_table(top_rows, _PRICE_LABEL)
        else:
            st.info("No coins match the current filters.")

footer_and_auto_refresh()
