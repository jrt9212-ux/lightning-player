# Execution Plan: Smart Similarity Radio, Context-Aware Shuffle & Duplicate Elimination

## 1. Root Cause Issues Identified & Eliminated
- **Random Cross-Genre Jumps on Shuffle & Next**:
  - Playing from `Discover -> All Categories` (140+ mixed-genre tracks) or clicking a specific category pill (`renderDiscoverContent`) left `state.currentList` populated with all mixed genres, causing Shuffle and Next to pick random Lo-Fi, Rock, Pop, or Latin songs instead of querying similar artists/songs.
- **Featured Artist Priority Bug (`parse_track_metadata`)**:
  - Tracks like `MÍA (feat. Drake)` by `Bad Bunny` appended featured artists *before* the primary artist, misclassifying Latin/Pop songs as `Drake` (Rap).
- **Duplicate Remixes / Slowed Uploads Slipping Through**:
  - Searches & radios did not strip non-parenthesized version tags (`slowed`, `reverb`, `sped up`, `lyrics`, `nightcore`, `8d audio`, `bass boosted`), allowing multiple versions of the exact same song to play consecutively.
- **Stale Radio Queue & Async Discover/Search Race**:
  - Switching genres/artists left the previous artist's `smartAutoplayQueue` untouched until empty, and rapid source switches + searches allowed stale Discover responses to overwrite Search results.

## 2. Architecture & Fixes Implemented
- **`app.py` (Neural Mix Graph + Related Artist Similarity Engine)**:
  - Fixed `parse_track_metadata()` priority order: `title_prefix -> main artist -> featured artists`.
  - Fixed `CATEGORY_TO_FAMILY["viral_remix"]` to `"rap"` matching actual catalog tracks, and stopped `detect_genre_family()` from defaulting unknown artists into `"rap"`.
  - Added **Deezer Related Artists (`get_deezer_similar_artists`)** and **YouTube Mix `RD` Neural Radio (`get_youtube_mix_radio`)**, executed concurrently with genre-compatibility filtering.
  - Added `_interleave_similar_tracks()`: enforces tiered similarity ranking, max-2 artist cap per batch, and zero consecutive same-artist repeats.
  - Upgraded `_VERSION_NOISE_RE`, `get_song_title_keys()`, and `RECENT_RECOMMENDED_KEYS` + frontend `exclude_titles` filtering.
- **`client/player.js` (Context-Aware Smart Shuffle & Instant Seed Flushing)**:
  - Fixed `renderDiscoverContent()` so single category pills bind `state.currentList` strictly to that category.
  - Added `shouldUseSimilarityRadio()`: routes `All Categories`, `Search`, `Live Popup`, and `Recently Listened` straight into Similarity Radio (`smartAutoplayQueue`) for both Shuffle and Next; keeps focused single-genre categories, saved playlists, and Liked Songs cohesive with `pickSmartShuffleFromPool()` (anti-duplicate + anti-back-to-back artist).
  - Flushes stale `smartAutoplayQueue`, bumps `smartFetchSeq`, and aborts old `/api/recommendations` calls on manual track click or artist change.
  - Added sequence guards (`discoverFetchSeq`, `searchExecSeq`) to prevent Discover/Search races.

## 3. Verified Test Suite Results
- **`scratch/verify_smart_radio.py`**:
  - YouTube Rap (`FE!N`) -> `Kendrick Lamar`, `Don Toliver`, `21 Savage` (`consec=0`, zero FE!N remixes).
  - Spotify Rap (`FE!N`) -> `Metro Boomin`, `YFN Lucci`, `Don Toliver`, `SZA` (`0.32s`).
  - Spotify Pop (`Taylor Swift - Cruel Summer`) -> `Shawn Mendes`, `Miley Cyrus`, `Sabrina Carpenter`, `Demi Lovato` (`0.65s`).
  - Spotify Latin (`Bad Bunny - MÍA feat. Drake`) -> `Rauw Alejandro`, `Myke Towers`, `ROSALÍA`, `J Balvin` (`0.65s`).
  - YouTube Rock (`Linkin Park - Numb`) -> `OneRepublic`, `Thirty Seconds To Mars`, `Dead By Sunrise`, `Hoobastank` (`1.95s`).
  - Headless Edge CDP Search -> Shuffle Next: *Taylor Swift - Cruel Summer* skipped cleanly to *Sabrina Carpenter - Taste* (`Playing`).
- **Regression & Frozen Binary Verification**:
  - `scratch/verify_drag_and_suggest.py`: All drag-region & live search popup checks passed.
  - `scratch/verify_instant_playback.py`: `1.4ms` RAM stream delivery, `61ms` shuffled vibe-locked skip.
  - `scratch/verify_frozen_radio.py`: Verified live recommendations directly on compiled `Lightning Player.exe` (`v2.1.0.0`).
