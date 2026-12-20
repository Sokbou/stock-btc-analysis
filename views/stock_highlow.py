"""Stock High/Low page: the coin page's high/low table for stocks, a chart comparing the
% price change of selected stocks, and the stocks closest to their all-time low."""

import time

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from stock_data import (
    MAX_DAILY, YAHOO, YAHOO_SCAN_SIZE, exact_stock_dates, load_daily_closes, load_stock_extremes,
    parse_tickers, scan_near_low, to_pct_change,
)
from ui import apply_theme, footer_and_auto_refresh, highlow_row, render_table, \
    sidebar_actions, sidebar_refresh_controls

# Stocks not listed here show "—" in the Sector column.
_SECTORS = {
    "AAPL": "Technology", "MSFT": "Technology", "NVDA": "Semiconductors", "AMD": "Semiconductors",
    "INTC": "Semiconductors", "AVGO": "Semiconductors", "TSM": "Semiconductors", "MU": "Semiconductors",
    "GOOGL": "Communication", "GOOG": "Communication", "META": "Communication", "NFLX": "Communication",
    "AMZN": "Consumer", "TSLA": "Automotive", "ORCL": "Technology", "PLTR": "Technology",
    "COIN": "Crypto", "MSTR": "Crypto", "MARA": "Crypto", "RIOT": "Crypto", "CLSK": "Crypto", "HOOD": "Finance",
}

_PERIODS = {
    "1M": pd.DateOffset(months=1), "3M": pd.DateOffset(months=3), "6M": pd.DateOffset(months=6),
    "YTD": None, "1Y": pd.DateOffset(years=1), "5Y": pd.DateOffset(years=5), "Max": None,
}

# Colorblind-checked line colors, in fixed order, for each background.
_DARK_COLORS = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]
_LIGHT_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
_MAX_COMPARE = len(_DARK_COLORS)
_TOP_N = 10


def _period_start(period):
    today = pd.Timestamp.now().normalize()
    if period == "Max":
        return None
    start = pd.Timestamp(today.year, 1, 1) if period == "YTD" else today - _PERIODS[period]
    return start.strftime("%Y-%m-%d")


def _color_slots(tickers):
    """Give each ticker a color slot it keeps for as long as it stays selected."""
    old = st.session_state.get("_compare_slots", {})
    slots = {t: s for t, s in old.items() if t in tickers}
    free = [s for s in range(_MAX_COMPARE) if s not in slots.values()]
    for ticker in tickers:
        if ticker not in slots:
            slots[ticker] = free.pop(0)
    st.session_state["_compare_slots"] = slots
    return slots


def _compare_chart(pct, slots, dark):
    colors = _DARK_COLORS if dark else _LIGHT_COLORS
    ink, muted, grid, surface = (
        ("#FAFAFA", "#9c9c9c", "#262b34", "#0E1117") if dark else ("#1a1a1a", "#555555", "#e1e4e8", "#F5F7FA")
    )
    fig = go.Figure()
    for ticker in pct.columns:
        fig.add_trace(go.Scatter(
            x=pct.index, y=pct[ticker], mode="lines",
            name=f"{ticker} {pct[ticker].iloc[-1]:+,.1f}%",
            line=dict(color=colors[slots[ticker]], width=2),
            hovertemplate=f"<b>%{{y:+,.1f}}%</b> {ticker}<extra></extra>",
        ))
    fig.add_hline(y=0, line=dict(color=muted, width=1))
    fig.update_layout(
        height=460, margin=dict(l=60, r=10, t=40, b=30), hovermode="x unified",
        paper_bgcolor=surface, plot_bgcolor=surface, font=dict(color=ink), showlegend=True,
        legend=dict(orientation="h", y=1.02, yanchor="bottom", x=0, font=dict(color=ink)),
        hoverlabel=dict(bgcolor=surface, font=dict(color=ink)),
    )
    fig.update_xaxes(showgrid=False, tickfont=dict(color=muted), showspikes=True, spikemode="across",
                     spikethickness=1, spikedash="solid", spikecolor=muted)
    fig.update_yaxes(gridcolor=grid, zeroline=False, tickfont=dict(color=muted), ticksuffix="%", tickformat="+,")
    st.plotly_chart(fig, width="stretch", theme=None, config={"displaylogo": False})


# ── Sidebar ───────────────────────────────────────────────────────────────────
with st.sidebar:
    st.title("⚙️ Settings")
    dark_mode = st.toggle("🌙 Dark mode", key="dark_mode")
    source = st.radio(
        "Data source", [YAHOO, "OKX", "Gate.io", "Bybit", "Binance"], horizontal=True, key="stock_source",
        help="Yahoo Finance has the full price history. The exchanges list stock perpetual futures, "
             "so their \"all time\" only starts at the futures listing. "
             "Bybit / Binance may be geo-blocked on cloud servers.",
    )
    sidebar_refresh_controls()
    st.divider()
    watchlist_text = st.text_area(
        "Stock watchlist", key="stock_watchlist",
        help="Ticker symbols separated by commas, spaces or new lines. With Yahoo Finance you can add "
             "non-US stocks using its suffix, e.g. 7203.T or PTT.BK.",
    )
    st.divider()
    st.subheader("Near All-Time Low scan")
    scan_enabled = st.toggle(
        "Scan for stocks near their low", key="stock_scan_enabled",
        help=f"Yahoo Finance: checks the {YAHOO_SCAN_SIZE:,} largest US-listed stocks. Exchanges: checks every "
             "stock perpetual listed there, which can include ETFs. The first load is slow; results are then "
             "kept for the scan refresh period below.",
    )
    min_months = st.number_input(
        "Min. months listed", min_value=0, max_value=240, step=1, key="stock_min_months",
        help="Skip stocks listed for fewer months than this. Newly listed stocks often sit near their "
             "all-time low simply because they have little history.",
    )
    scan_refresh_min = st.slider(
        "Scan refresh (minutes)", min_value=5, max_value=240, step=5, key="stock_scan_refresh_min")
    excluded_text = st.text_area(
        "Excluded stocks", key="excluded_stocks",
        help="Tickers to hide from this section, separated by commas, spaces or new lines.",
    )
    sidebar_actions()

apply_theme(dark_mode)

st.title("📈 Stock High/Low Tracker")
st.caption(
    "Current price vs. the lowest (LAT) and highest (HAT) price this year and all time. "
    + ("Prices are adjusted for stock splits, not dividends, in each stock's own currency."
       if source == YAHOO else
       f"\"All time\" means since the stock's perpetual futures listing on {source}. Dates are in UTC.")
)
price_label = "Current Price" if source == YAHOO else "Current Price (USDT)"


def _near_low_section():
    """Runs last on the page, so that a slow first scan doesn't hold up the rest."""
    st.subheader(f"🔻 Top {_TOP_N} Stocks Closest to All-Time Low")
    if not scan_enabled:
        st.info("Turn on **Scan for stocks near their low** in the sidebar to load this section.")
        return
    try:
        with st.spinner(f"Scanning stocks on {source} — first load can take a few minutes…"):
            scan = scan_near_low(source, _TOP_N, min_months, tuple(sorted(parse_tickers(excluded_text))),
                                 int(time.time() // (scan_refresh_min * 60)))
            top = exact_stock_dates(scan["top"], source)
    except Exception as e:  # yfinance raises many types (rate limit, network, parsing)
        st.error(f"Couldn't scan stocks on {source}: {e}. Try again later.")
        return
    universe = "of the largest US-listed stocks" if source == YAHOO else f"stock perpetuals on {source}"
    st.caption(
        f"Checked {scan['scanned']:,} {universe} ({len(scan['failed'])} unavailable). "
        f"Sorted by % above all-time low, closest to 0% first. Scan refreshes every {scan_refresh_min} min."
    )
    if not top:
        st.info("No stocks match the current filters.")
        return
    names = scan["names"]
    render_table([{"Stock": t, **({"Company": names[t]} if names else {}), **highlow_row(ext, price_label)}
                  for t, ext in top.items()], price_label)


tickers = parse_tickers(watchlist_text)
if not tickers:
    st.info("Add at least one ticker to **Stock watchlist** in the sidebar.")
    _near_low_section()
    footer_and_auto_refresh()
    st.stop()

bust = int(time.time() // st.session_state.refresh_sec)

# ── Section 1: high/low table ─────────────────────────────────────────────────
st.subheader("⭐ Stock Watchlist")
with st.spinner(f"Fetching price history from {source}…"):
    extremes, failed = load_stock_extremes(tuple(tickers), source, bust)
    extremes = exact_stock_dates(extremes, source)

if failed:
    st.warning(f"Couldn't load from {source}: {', '.join(failed)}. Check the ticker, or try again "
               "in a minute in case the source is limiting requests.")
if extremes:
    rows = [{"Stock": t, "Sector": _SECTORS.get(t, "—"), **highlow_row(ext, price_label)}
            for t, ext in extremes.items()]
    # Stocks closest to this year's low first.
    render_table(sorted(rows, key=lambda r: r["% LAT This Year"]), price_label)

# ── Section 2: comparison chart ───────────────────────────────────────────────
st.subheader("📊 Compare Price Change")

# Drop saved picks that are no longer in the watchlist; the widget rejects them.
st.session_state.compare_stocks = [t for t in st.session_state.compare_stocks if t in tickers][:_MAX_COMPARE]
left, right = st.columns([2, 3])
with left:
    period = st.segmented_control("Period", list(_PERIODS), key="compare_period", required=True)
with right:
    selected = st.multiselect("Stocks to compare", tickers, key="compare_stocks", max_selections=_MAX_COMPARE)

if not selected:
    st.info("Pick one or more stocks to compare.")
else:
    with st.spinner("Loading chart data…"):
        closes, chart_failed = load_daily_closes(tuple(selected), source, _period_start(period), bust)
    if chart_failed:
        st.warning(f"No chart data from {source} for: {', '.join(chart_failed)}.")
    pct = to_pct_change(closes)
    if pct.empty:
        st.info("No overlapping price history for these stocks in this period.")
    else:
        _compare_chart(pct, _color_slots(selected), dark_mode)
        note = f"% change in daily closing price since {pct.index[0]:%d %b %Y}, the first date all shown stocks have data."
        if source != YAHOO:
            note += f" {source} provides at most {MAX_DAILY[source]} days of history."
        st.caption(note)
        with st.expander("Show chart data"):
            st.dataframe(pct.iloc[::-1].rename_axis("Date").style.format("{:+,.2f}%")
                         .format_index("{:%Y-%m-%d}"), width="stretch")

# ── Section 3: stocks closest to their all-time low ───────────────────────────
_near_low_section()

footer_and_auto_refresh()
