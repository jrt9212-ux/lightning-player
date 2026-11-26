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

- **Spotify Mode Low-Signal iTunes Lookup Pollution & Blind Category/Playlist Shuffle**:
  - Spotify recommendations previously relied on raw iTunes `search?term=...` text searches that returned unrelated tracks named after artists (e.g., `J. Monty - 21 Savage`), cameos (`TWICE`, `Mario`, `Justice`), and multi-search overhead.
  - Clicking `Made For You` (`for_you`) did not route through `shouldUseSimilarityRadio()`, and `pickSmartShuffleFromPool()` used uniform random sampling without artist-affinity or collaborator weighting.

## 2. Architecture & Fixes Implemented
- **`app.py` (Neural Mix Graph + Deezer Curated Radio + 30m Pool Cache)**:
  - Fixed `parse_track_metadata()` priority order: `title_prefix -> main artist -> featured artists`.
  - Fixed `init_genre_catalog()` two-pass indexing (primary lead artists indexed before cameo features) so R&B/Pop artists are never hijacked by Hip-Hop cameo appearances; stamped `.category` onto catalog tracks in `load_categories_catalog()`.
  - Added **Deezer Artist ID Cache (`DEEZER_ARTIST_CACHE`)**, **30-min Spotify Radio Pool Cache (`SPOTIFY_RADIO_POOL_CACHE`)**, and **`get_deezer_spotify_radio_pool()`**: fetches Deezer Artist Radio (`/radio`) + lead-artist-filtered Related Top tracks (`/top`) + primary artist top tracks concurrently in one parallel pass (`~0.4–1.0s` cold, `~2–4ms` cached), eliminating polluted iTunes text-search recommendations (`sp-dz-*` metadata registered directly in `SPOTIFY_META_CACHE`).
  - Added **Deezer Related Artists (`get_deezer_similar_artists`)** and **YouTube Mix `RD` Neural Radio (`get_youtube_mix_radio`)**, executed concurrently with genre-compatibility filtering.
  - Added `_interleave_similar_tracks()`: enforces tiered similarity ranking, max-2 artist cap per batch, and zero consecutive same-artist repeats; prevented Discover previews (`record_history=False`) and unplayed recommendations from exhausting the artist pool (`recs[:6]` history window).
  - `/api/recommendations` now returns `{"recommendations", "similar_artists", "seed_genre"}` with zero extra network calls.
  - Upgraded `_VERSION_NOISE_RE`, `get_song_title_keys()`, and `RECENT_RECOMMENDED_KEYS` + frontend `exclude_titles` filtering.
- **`client/player.js` (Affinity-Weighted Smart Shuffle & Promise Coalescing)**:
  - Fixed `renderDiscoverContent()` so single category pills bind `state.currentList` strictly to that category.
  - Updated `shouldUseSimilarityRadio()`: routes `All Categories`, `Made For You` (`for_you`), `Search`, `Live Popup`, and `Recently Listened` straight into Similarity Radio (`smartAutoplayQueue`) for both Shuffle and Next.
  - Upgraded `pickSmartShuffleFromPool()`: weighted affinity scoring (`+120` similar artist, `+70` shared collaborator, `+45` same category, `-300` same primary artist back-to-back, `+0..25` random jitter) selecting from the top-scoring cluster (`maxScore - 25`).
  - Tracked `activeRecPromise` inside `replenishSmartQueue()` so `triggerSmartAutoplay()` awaits matching in-flight fetches rather than dropping prematurely into fallback; upgraded fallback to use `pickSmartShuffleFromPool()`.
  - Flushes stale `smartAutoplayQueue` & `currentSimilarArtists`, bumps `smartFetchSeq`, and aborts old `/api/recommendations` calls on manual track click or artist change.

## 3. Verified Test Suite Results
- **`scratch/verify_spotify_smart_shuffle.py`**:
  - Spotify Deezer Radio backend zero-pollution & cache overhead (`Kendrick Lamar` `0.83–1.04s` cold / `3.2ms` warm, `SZA` `0.67–0.87s` / `4.7ms`, `Future` `1.15–1.29s` / `3.5ms`, `Doja Cat` `0.45–0.70s` / `5.4ms`; zero `J. Monty`/`TWICE`/`Mario`/`Justice` leaks).
  - Headless Edge CDP `/api/recommendations` (`sp-dz-*` + `similar_artists`), `/api/discover` `.category` stamping, `Made For You` Similarity Radio (`Gucci Mane - Wake Up in the Sky` -> `Migos - Brown Paper Bag`), and weighted playlist shuffle (`Taylor Swift` -> `Katy Perry - Teenage Dream` over `King Von`/`Bad Bunny`).
- **`scratch/verify_smart_radio.py`**:
  - YT Rap (`FE!N`), YT Rock (`Linkin Park - Numb`), Spotify Rap (`0.53s`), Spotify Pop (`0.87s`), Spotify Latin (`0.82s`), and Search -> Shuffle Next (`Taylor Swift - Cruel Summer` -> `Katy Perry - Dark Horse`) all passed.
- **Regression & Frozen Binary Verification**:
  - `scratch/verify_drag_and_suggest.py`: All drag-region & live search popup checks passed.
  - `scratch/verify_instant_playback.py`: `0.0ms` RAM stream delivery, `9ms` shuffled vibe-locked skip.
  - `scratch/verify_frozen_radio.py`: Verified live YT & Spotify Deezer Radio recommendations + warm caching directly on compiled `Lightning Player.exe` (`v2.1.0.0`).
