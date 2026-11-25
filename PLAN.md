# Execution Plan: Zero-Buffering Pure-Audio Streaming Engine

## 1. Root Cause Bottlenecks Identified & Eliminated
- **Slow Multi-Client Fallback & Video-Muxed MP4 Fallbacks**:
  - `get_thread_stream_ydl()` used `['mweb', 'android', 'ios', 'web']` with restrictive format strings, wasting 3–15s on failing JS/PoToken clients and frequently falling back to huge muxed H.264 video+audio MP4 files (`itag 18`), causing 20s startup buffering.
- **Shuffle Preload Mismatch Bug**:
  - `ensureNextTrackPreloaded()` picked one random song onto `standbyDeck`, then `playNextTrack()` rolled a different random song when skipping/finishing, discarding the preloaded standby buffer ~96% of the time in Shuffle mode.
- **Per-Request Cold TLS + Missing Head Cache + Stutter Trims**:
  - Every HTTP range request opened a fresh `urllib.request.urlopen()` socket without keep-alive or head-byte RAM caching, while duplicate concurrent `yt-dlp` extractions ran on `/api/preload` + `/api/stream` and `EmptyWorkingSet` ran inside hot path calls.

## 2. Implemented Optimizations
- **`app.py` (Backend Audio Pipeline)**:
  - **Pure-Audio Extraction (`tv_embedded`)**: Configured `get_thread_stream_ydl()` to use `['tv_embedded']` and `_pick_fastest_audio_format()`, selecting lightweight `itag 140` `m4a` audio-only streams (~1.3s cold extraction vs 3–15s+, ~3MB vs 25MB+ muxed MP4).
  - **768KB LRU RAM Head Buffer (`AUDIO_HEAD_CACHE`)**: Keeps the first 768KB (~45 seconds of AAC audio + MP4 headers) of up to 20 tracks hot in RAM; serves matching HTTP Range slices in **~1ms** and seamlessly pipes remaining tail bytes over a persistent keep-alive `requests.Session` pool (`pool_connections=32, pool_maxsize=32`).
  - **In-Flight Deduplication**: Added `INFLIGHT_RESOLVE`, `INFLIGHT_STREAM`, and `INFLIGHT_HEAD` event barriers so overlapping preload/playback requests share one extraction.
  - **4-Worker Parallel Preloader & `/api/preload_batch`**: Pre-warms top startup tracks, visible tracks, and upcoming songs in parallel without blocking HTTP workers (`ThreadPooledHTTPServer max_workers=16`).
- **`client/player.js` (Frontend Dual-Deck Engine)**:
  - **Deterministic Candidate Locking (`committedNextTrack`)**: Both Shuffle and Sequential preloads commit the exact upcoming candidate so `playNextTrack()` hits `standbyDeck` (`executeDeckSwapAndPlay`) 100% of the time.
  - **Instant Ready Trigger (`canSwapStandby`)**: Swaps as soon as `loadeddata`/`canplay` (`readyState >= 2`) fires, starts preloading immediately inside `playTrackImmediately` & `executeDeckSwapAndPlay`, and batch pre-warms top 4 visible tracks (`renderTrackList`) and top 2 live search suggestions (`renderSearchDropdown`).

## 3. Verified Benchmark Results
- **Cold Pure-Audio Extraction**: `1.31s` (`itag 140 m4a`, verified via `scratch/verify_instant_playback.py`).
- **Parallel 768KB Head Pre-Buffer (2 tracks)**: `1.55s` (`786,432 / 4,261,524 bytes`).
- **Cached `/api/stream` Delivery**: **`1.1ms`** (`HTTP 206`, verified on both source server and compiled `Lightning Player.exe`).
- **RAM -> Network Tail Boundary Splice**: `16ms` (`200,001 bytes`).
- **Shuffled Track Skip (`#nextBtn`) in Headless Edge**: **`47ms`** to full duration decode & playback readiness (`Feel Good Inc.`, `3:59`).
- **Regression Check**: `scratch/verify_drag_and_suggest.py` passed cleanly after all edits.
