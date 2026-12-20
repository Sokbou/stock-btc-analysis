"""Persist Streamlit widget values to the browser's local storage across page refreshes.

Usage: call `restore_and_track(...)` before creating any widget whose key is in
`persist_keys`, then call `save(...)` from a "Save Setting" button so the user
explicitly controls when their current values get persisted.

We talk to the `streamlit_local_storage` package's underlying declared component
(`_st_local_storage`) directly rather than using its `LocalStorage` class, for two
reasons:

1. `LocalStorage.__init__` fetches all local storage items via a custom component
   call with `default={}`, then does `while st.session_state[key] is None:
   time.sleep(0.1)`. Since the placeholder is `{}` (not `None`), that wait is a
   no-op the first time it's called in a session -- it returns before the browser
   has actually responded, so `storedItems` is stuck empty. We work around this by
   calling the component ourselves with `default=None`, a real "not answered yet"
   sentinel, and retrying (see below).
2. `LocalStorage.__init__`'s cached-read branch does `st.session_state[key] =
   self.storedItems` -- an explicit write back to a widget-backed session_state
   key. Newer Streamlit versions raise `StreamlitAPIException` for this once that
   key belongs to a widget from an earlier run ("cannot be modified after the
   widget ... is instantiated"), which made constructing `LocalStorage` a second
   time in a later rerun hang instead of failing (a component stuck retrying
   under the exception). Calling the declared component function directly avoids
   this: it's the same call pattern every normal Streamlit widget uses.

On a fresh session the browser component answers asynchronously, so the very
first script run can't have the saved data yet. Rather than assume Streamlit
will rerun on its own once the component responds (unreliable in practice),
`restore_and_track` explicitly retries with `st.rerun()` a bounded number of
times, giving the round trip time to complete before falling back to widget
defaults.
"""

import json
import time

import streamlit as st
from streamlit_local_storage import _st_local_storage

_MAX_RESTORE_ATTEMPTS = 10
_RESTORE_RETRY_DELAY_SEC = 0.3


def _get_all_local_storage(component_key: str):
    """Non-blocking fetch of all local storage items for `component_key`.

    Returns None if the browser hasn't responded yet this run (a dict, possibly
    empty, once it has).
    """
    try:
        return _st_local_storage(method="getAll", key=component_key, default=None)
    except Exception:
        return None


def restore_and_track(storage_key: str, persist_keys: list[str]) -> bool:
    """Restore previously-saved widget values into session_state.

    Call before creating any widget whose key is in `persist_keys`. On a fresh
    session this retries (via `st.rerun()`) for up to ~3 seconds while the
    browser component responds, then gives up and proceeds with defaults.

    Returns True once restoration has been attempted (whether or not anything
    was actually saved) -- pass this straight through to save(). Never triggers
    another rerun once already True for this session.
    """
    component_key = f"{storage_key}_ls"
    restored_flag = f"_{storage_key}_restored"

    if st.session_state.get(restored_flag):
        return True

    all_items = _get_all_local_storage(component_key)

    if all_items is None:
        attempts_flag = f"_{storage_key}_restore_attempts"
        attempts = st.session_state.get(attempts_flag, 0)
        if attempts < _MAX_RESTORE_ATTEMPTS:
            st.session_state[attempts_flag] = attempts + 1
            st.caption("⏳ Loading your saved settings…")
            time.sleep(_RESTORE_RETRY_DELAY_SEC)
            st.rerun()
        # Gave up waiting for the browser component -- proceed with defaults.
        st.session_state[restored_flag] = True
        return True

    try:
        raw = all_items.get(storage_key)
        saved = json.loads(raw) if isinstance(raw, str) else (raw or {})
        for k, v in saved.items():
            if k in persist_keys:
                st.session_state[k] = v
    except Exception:
        pass
    st.session_state[restored_flag] = True
    return True


def save(ready: bool, storage_key: str, persist_keys: list[str]) -> None:
    """Write current widget values to local storage if they changed since the last save."""
    if not ready:
        return
    try:
        current = {k: st.session_state[k] for k in persist_keys if k in st.session_state}
        payload = json.dumps(current, sort_keys=True)
        cache_flag = f"_{storage_key}_last_saved"
        if st.session_state.get(cache_flag) != payload:
            _st_local_storage(
                method="setItem", itemKey=storage_key, itemValue=payload, key=f"{storage_key}_save"
            )
            st.session_state[cache_flag] = payload
    except Exception:
        pass
