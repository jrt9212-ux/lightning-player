# Execution Plan: Search Box Text-Drag Fix & Live Instant Search Suggestions

## 1. Root Cause Analysis (Resolved)
- **Window Drag vs. Text Selection Conflict**:
  - `webview.create_window(...)` defaulted to `text_select=False`, while `<header class="top-nav pywebview-drag-region">` wrapped `.search-box` / `#searchInput`.
  - PyWebView's `customize.js` walked DOM ancestors on `mousedown` up to `.pywebview-drag-region` and captured the drag as `pywebviewMoveWindow` even inside `<input id="searchInput">`, preventing users from dragging across typed song text to delete it.
  - Meanwhile, `.brand` and `.header-right-group` (`.header-status` pill) had `-webkit-app-region: no-drag`, and Edge/Win32 `/api/window/drag` raced with PyWebView's JS drag handler.
- **No Live Suggestions on Typing**:
  - Search previously ran only on Enter / Search button click, with no popup dropdown showing tracks as you type.

## 2. Implemented Changes
- **`app.py`**:
  - Added `text_select=True` on `webview.create_window(...)`.
  - Added `SEARCH_RESPONSE_CACHE` (600s TTL, 120 entries) and `cached_search_tracks(...)`.
  - Added `/api/search_suggest` endpoint serving up to 7 fast platform-matched tracks (`youtube` or `spotify`).
- **`client/index.html` & `client/style.css`**:
  - Added `<div class="search-box-wrap">` and frosted glass `#searchDropdown` container with track artwork, title, artist, source badge, duration, `+` quick-queue button, and full-search footer.
  - Enabled `user-select: text !important` and full vertical hit area (`height: 100%`) on `.search-box input`.
  - Restricted `-webkit-app-region: no-drag` strictly to `.search-box-wrap`, `.search-box`, `.search-dropdown`, `.source-picker button`, `.window-controls`, buttons, and inputs — making `.top-nav`, `.brand`, and `.header-status` freely draggable.
- **`client/player.js`**:
  - Stopped `mousedown` propagation inside `elements.topNav` when targeting `.search-box-wrap, .search-box, .search-dropdown, button, input, textarea, select, .window-controls` so dragging to highlight/delete text in the search box never drags the window.
  - Dispatched Win32 `/api/window/drag` only when `!window.pywebview` (avoiding capture conflicts), added sticky-drag safety release on `mousemove`, and added double-click header maximize/restore.
  - Implemented 220ms debounced `fetchSearchSuggestions` with `AbortController`, instant local cache/history/liked matches (`getInstantLocalMatches`), client `Map` cache, ArrowUp/ArrowDown/Enter/Escape keyboard controls, and immediate click-to-play / quick-queue (`+`).
- **Build & Packaging**:
  - Recompiled standalone `dist/Lightning Player.exe` -> `Lightning Player.exe` (`v2.1.0.0`) and `Lightning-Player-v2.1.0-Windows-x64.zip`.

## 3. Verification Results (All Passed)
- `scratch/verify_drag_and_suggest.py`:
  - Spotify & YouTube `/api/search_suggest` endpoints and 1.5ms cache hits verified.
  - Headless Edge CDP verified CSS `-webkit-app-region` and `user-select: text` rules, event propagation isolation (`searchInput` = 0 body hits; `.header-status` & `.brand` = 1 body hit), live 7-item popup rendering, keyboard `ArrowDown` highlight, `+` quick-queue without closing, and `Escape` dismissal.
- `scratch/verify_frozen_exe.py`:
  - Launched compiled `Lightning Player.exe` (`v2.1.0.0`) and verified live `/api/search_suggest` response directly from the frozen executable bundle.
