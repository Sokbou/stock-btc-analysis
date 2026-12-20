"""Entry point: shared setup and navigation for the two High/Low tracker pages.

Run locally:  streamlit run streamlit_app.py
On Streamlit Cloud, set "Main file path" to streamlit_app.py.
"""

import streamlit as st

from ui import init_settings

st.set_page_config(
    page_title="High/Low Tracker",
    page_icon="📉",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Declare pages before init_settings(): it may rerun the script while loading saved
# settings, and a rerun before st.navigation() would lose a direct link to /stocks.
page = st.navigation([
    st.Page("views/coin_highlow.py", title="Coin High/Low", icon="📉", default=True),
    st.Page("views/stock_highlow.py", title="Stock High/Low", icon="📈", url_path="stocks"),
])
init_settings()
page.run()
