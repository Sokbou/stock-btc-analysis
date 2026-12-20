"""Settings, theme, table and refresh helpers shared by both pages."""

import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import streamlit as st

from settings_store import restore_and_track, save as save_settings

_STORAGE_KEY = "stockbtc_settings"
_GMT7 = timezone(timedelta(hours=7))

# Every saved widget value, by widget key. Widgets take their defaults from here, so
# they are created with `key=` only and no `value=` / `index=`.
DEFAULTS = {
    # Shared
    "dark_mode": True,
    "refresh_sec": 60,
    "auto_refresh": False,
    # Coin page
    "exchange": "OKX",
    "scan_enabled": True,
    "top_n": 20,
    "min_months": 0,
    "scan_refresh_min": 60,
    "excluded_coins": "BILLUSDT",
    # Stock page
    "stock_source": "Yahoo Finance",
    "stock_watchlist": "AAPL, MSFT, NVDA, GOOGL, AMZN, META, TSLA, AMD, NFLX",
    "compare_stocks": ["AAPL", "MSFT", "NVDA", "GOOGL"],
    "compare_period": "1Y",
    "stock_scan_enabled": True,
    "stock_min_months": 0,
    "stock_scan_refresh_min": 60,
    "excluded_stocks": "",
}


def init_settings():
    """Load saved settings and keep them alive while switching pages.

    Streamlit drops a widget's value once its page is no longer shown. Writing each
    value back to session_state on every run prevents that.
    """
    restore_and_track(_STORAGE_KEY, list(DEFAULTS))
    for key, default in DEFAULTS.items():
        st.session_state[key] = st.session_state.get(key, default)


def sidebar_refresh_controls():
    st.slider("Auto-refresh (seconds)", min_value=15, max_value=300, step=15, key="refresh_sec")
    st.toggle("Auto-refresh", key="auto_refresh")


def sidebar_actions():
    st.divider()
    if st.button("🔄 Refresh Now", width="stretch"):
        st.cache_data.clear()
        st.rerun()
    if st.button("💾 Save Setting", width="stretch"):
        save_settings(True, _STORAGE_KEY, list(DEFAULTS))
        st.toast("Settings saved to this browser.", icon="💾")
    st.caption("Click **💾 Save Setting** to keep your current settings for the next time you open this page.")


def apply_theme(dark_mode):
    if dark_mode:
        st.markdown("""
        <style>
        .stApp, .main { background-color: #0E1117 !important; color: #FAFAFA !important; }
        section[data-testid="stSidebar"] { background-color: #161B22 !important; }
        </style>
        """, unsafe_allow_html=True)
    else:
        st.markdown("""
        <style>
        .stApp, .main, .block-container { background-color: #F5F7FA !important; color: #1a1a1a !important; }
        section[data-testid="stSidebar"] { background-color: #FFFFFF !important; color: #1a1a1a !important; }
        h1, h2, h3, h4, p, label, span, .stMarkdown,
        [data-testid="stHeading"], [data-testid="stMarkdownContainer"] { color: #1a1a1a !important; }
        [data-testid="stMetricValue"], [data-testid="stMetricLabel"] { color: #1a1a1a !important; }
        .stTextInput label, .stSelectbox label, .stSlider label,
        .stNumberInput label, .stToggle label, .stButton label, .stCheckbox label { color: #1a1a1a !important; }
        .stCaption, [data-testid="stCaptionContainer"] { color: #555555 !important; }
        .stAlert { background-color: rgba(0,0,0,0.05) !important; color: #1a1a1a !important; }
        hr { border-color: #cccccc !important; }
        [data-testid="stDataFrame"] { background-color: #ffffff !important; color: #1a1a1a !important; }
        /* Controls keep the dark base theme's fill unless overridden. */
        .stButton button, [data-baseweb="select"] > div, [data-baseweb="input"], [data-baseweb="base-input"],
        .stTextArea textarea, .stNumberInput input, .stNumberInput button, [data-testid="stHeader"],
        [data-testid="stButtonGroup"] button {
            background-color: #FFFFFF !important; color: #1a1a1a !important; }
        [data-testid="stMultiSelect"] > div:last-of-type, [data-testid="stMultiSelect"] > div:last-of-type > div,
        [data-testid="stMultiSelect"] input { background-color: #FFFFFF !important; color: #1a1a1a !important; }
        .stButton button, [data-testid="stButtonGroup"] button:not([aria-checked="true"]) {
            border: 1px solid #cccccc !important; }
        /* Switched-off toggles would otherwise be white on white. */
        [data-testid="stCheckbox"] label:has(input:not(:checked)) > div:first-of-type,
        [data-testid="stCheckbox"] label:has(input:not(:checked)) > span:first-of-type {
            background-color: #b4b9c2 !important; }
        </style>
        """, unsafe_allow_html=True)


# ── High/low table ────────────────────────────────────────────────────────────
_GREEN, _YELLOW, _RED = (0, 200, 150), (230, 170, 0), (255, 107, 107)


def _format_date(date):
    return "—" if date is None else f"{date:%Y-%m-%d}"


def highlow_row(ext, price_label):
    """The price columns of one table row, from a price-extremes dict."""
    cur = ext["current"]
    return {
        price_label: cur,
        "% LAT This Year": (cur - ext["year_low"]) / ext["year_low"] * 100,
        "Low All Time (LAT) This Year": ext["year_low"],
        "LAT This Year Date": _format_date(ext["year_low_date"]),
        # HAT columns are measured against the current price (how far the price
        # must rise, as a multiple of itself, to get back to the high).
        "% HAT This Year": (cur - ext["year_high"]) / cur * 100,
        "High All Time (HAT) This Year": ext["year_high"],
        "HAT This Year Date": _format_date(ext["year_high_date"]),
        "HAT (Times)": (cur - ext["ath"]) / cur * 100,
        "High All Time (HAT)": ext["ath"],
        "HAT Date": _format_date(ext["ath_date"]),
        "% LAT": (cur - ext["atl"]) / ext["atl"] * 100,
        "Low All Time": ext["atl"],
        "LAT Date": _format_date(ext["atl_date"]),
    }


def _format_price(price):
    if price < 0.01:
        return f"{price:,.6f}"
    if price < 1:
        return f"{price:,.4f}"
    return f"{price:,.2f}"


def _bg(rgb):
    r, g, b = rgb
    return f"background-color: rgba({r},{g},{b},0.22); color: rgb({r},{g},{b}); font-weight: 600;"


def render_table(rows, price_label):
    df = pd.DataFrame(rows)
    price_cols = [price_label, "Low All Time (LAT) This Year", "High All Time (HAT) This Year",
                  "High All Time (HAT)", "Low All Time"]
    pct_cols = ["% LAT This Year", "% HAT This Year", "% LAT"]
    styled = (
        df.style
        .format({**{c: _format_price for c in price_cols}, **{c: "{:+,.2f}%" for c in pct_cols},
                 "HAT (Times)": "{:,.0f}%"})
        .map(lambda _: _bg(_GREEN), subset=["% LAT This Year", "% LAT"])
        .map(lambda _: _bg(_YELLOW), subset=["% HAT This Year"])
        .map(lambda _: _bg(_RED), subset=["HAT (Times)"])
    )
    st.dataframe(styled, width="stretch", hide_index=True)


# ── Footer and auto-refresh ───────────────────────────────────────────────────
def footer_and_auto_refresh():
    """Call last on a page: shows the update time, then waits and reruns if enabled."""
    auto, seconds = st.session_state.auto_refresh, st.session_state.refresh_sec
    now = datetime.now(tz=_GMT7).strftime("%H:%M:%S")
    st.caption(f"🕐 Last updated (GMT+7): {now} · {f'every {seconds}s' if auto else 'manual'}")
    if auto:
        # Wait in 1-second steps: each st call lets Streamlit interrupt the wait, so
        # clicks and page switches respond at once instead of after the full period.
        countdown = st.empty()
        for left in range(seconds, 0, -1):
            countdown.caption(f"Next refresh in {left}s")
            time.sleep(1)
        st.rerun()
