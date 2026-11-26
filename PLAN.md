# Execution Plan: Zero-Drift Radio Engine & Interactive Discovery Hub (Artists, Albums, Styles)

## 1. Research Foundation
1. `research_notes.md` — Verified Deezer unauthenticated Artist/Album/Track endpoints (`/search/artist`, `/artist/{id}/albums`, `/album/{id}`, `/search/album`, `/chart/0/albums`) and `yt-dlp` flat playlist/channel extraction, plus diagnosed the 3 root causes of long-session YouTube recommendation drift.

## 2. Part A — Eliminate Long-Session Unrelated Drift (YouTube & Spotify)
- **Fix `_from_mix` Unconditional Genre Bypass (`app.py`)**:
  - Update `is_candidate_genre_compatible()` inside `_compute_smart_recommendations()` so YouTube `RD` Mix tracks (`_from_mix`) NO LONGER return `True` unconditionally before checking `banned` lists and known conflicting `ARTIST_TO_FAMILY` genre assignments (`fam != seed_family`).
- **Fix `unknown` Genre Fallback Leak (`app.py`)**:
  - When `detect_genre_family(seed_title, seed_artist)` returns `"unknown"`, infer genre family from `anchor_genre`, `ARTIST_TO_FAMILY` votes across `deezer_similars`, or Deezer's primary artist genre lookup before falling back.
  - Eliminate dumping unfiltered mixed-genre `YOUTUBE_FEATURED` / `SPOTIFY_FEATURED` tracks whenever a pool gets thin; instead expand queries across `sim_artists_ordered[4:8]` on YouTube or Deezer related artist radio on Spotify, only allowing catalog fallback with `strict_genre=True` when `seed_family != "unknown"`.
- **Add Session Anchor Propagation (`client/player.js` + `app.py`)**:
  - Track `sessionAnchorTrack` (`{ id, title, artist, genre }`) set on explicit user track clicks (`fromUserClick`) or category/album starts, distinct from the auto-advancing `state.currentTrack`.
  - Pass `anchor_artist` and `anchor_genre` in `/api/recommendations` queries during continuous playback so 15–30 tracks deep, a crossover/collab/topic uploader never random-walks the session into an unrelated genre.
  - If an auto-played track resolves in a conflicting genre from `anchor_genre`, re-anchor `seed_family = anchor_genre` and blend `get_deezer_similar_artists(anchor_artist, 8)` directly into `sim_artists_ordered`.

## 3. Part B — Complete Discovery Hub Redesign (`app.py`, `client/index.html`, `client/style.css`, `client/player.js`)
- **Backend Discovery & Explorer Endpoints (`app.py`)**:
  - Add cached helpers & endpoints using `STREAM_SESSION` + `REC_CACHE_LOCK`:
    - `GET /api/discover?source=...&refresh=...`: Returns personalized `for_you` tracks, `for_you_reason`, curated `styles` / `categories` with gradients/tags/descriptions, `featured_artists` (portrait, name, genre, fan/subtitle — personalized around `taste_profile` + genre diversity), `featured_albums` (cover_big, title, artist, year, album ID — personalized around `taste_profile` + popular releases), and `taste_summary` (top artists + primary vibe labels).
    - `GET /api/artist_detail?name=...&source=...`: Returns artist profile (`id`, `name`, `picture_big`, `nb_fan`, `genres`), `top_tracks`, `albums` (filtered & deduped albums + EPs/singles sorted newest first), and `related_artists` (clickable circular cards).
    - `GET /api/album?id=...&source=...&artist=...&title=...`: Returns full album metadata (`id`, `title`, `artist`, `cover_big`, `release_date`, `genres`, `nb_tracks`) and ordered tracklist ready for direct streaming in both `spotify` and `youtube` modes (`sp-dz-{id}` + `SPOTIFY_META_CACHE` + active `source`).
    - `GET /api/explore_catalog?q=...&type=all|artists|albums&genre=...&source=...`: Instant album & artist search + style-filtered discovery browsing.
    - Enhance `/api/search?q=...&source=...` to also return top matching `artists` (up to 4) and `albums` (up to 6) alongside `tracks` so searching lets users dive into full discographies & albums directly.
- **Navigable & Captivating Discovery UI (`client/style.css`, `client/player.js`)**:
  - **Sticky Discovery Sub-Header & Breadcrumb Trail**:
    - Clean mode switcher pills (`🏠 Hub`, `🎨 Music Styles`, `💿 Albums`, `🎤 Artists`, plus `↻ Refresh Vibe`) and quick style filter chips.
    - When drilling down into an Artist, Album, or Style Station, render a crisp interactive breadcrumb header (`← Back • Discover / SZA / SOS`) powered by a clean `exploreNavStack`.
  - **Vibe DNA Hero Spotlight Banner**:
    - Animated ambient cover glow showing your active taste profile (`Based on Kendrick Lamar, SZA, Future...` or starter vibe), instant **Play Vibe Mix** button, and **Explore Top Artist / Featured Album** actions.
  - **Horizontal Scrollable Shelves & Portals (Replacing Endless Flat Rows)**:
    - **Recommended Artists Carousel**: Circular frosted portraits with neon hover aura, genre badge, quick-play Radio button, and click-to-open Artist Spotlight page.
    - **Recommended Albums Carousel**: Square cover cards with release year, hover Play Album overlay, and click-to-open Full Album Tracklist page.
    - **Explore Styles & Moods Grid**: Gradient glassmorphic style cards (`Hip-Hop & Trap`, `R&B & Soul`, `Pop Anthems`, `Latin Heat`, `Rock & Alt`, `EDM & Dance`, `Chill / Lo-Fi`, `Drill & Underground`) — clicking opens a rich **Style Station** showing curated tracks + key artists + essential albums for that style.
    - **For You Track Picks**: Clean compact list with inline clickable artist links & **"Start Radio"** action.
  - **Drill-Down Pages**:
    - **Artist Spotlight Page**: Blurred hero backdrop + circular portrait + fan count + **Play Radio** / **Shuffle Hits** + Top Tracks list + Discography Album/Single filter tabs + clickable **Fans Also Like** carousel.
    - **Album Detail Page**: Glowing cover art + album title + **clickable artist link** + year/genre metadata + **Play Album** / **Shuffle** / **Start Album Radio** + numbered `#01` tracklist.
    - **Dedicated `Artists` & `Albums` Browser Subviews**: Instant search filter input right inside the Discovery browser to find any artist discography or album catalog without leaving Discover.
    - **Search Upgrades**: Searching via the top bar renders matching **Artists** & **Albums** shelves directly above song results! Clicking any track's **Artist name** anywhere in track lists or the Now Playing bottom bar opens that Artist's Spotlight page seamlessly.

## 4. Verification Plan
1. Multi-hop 20-step YouTube mode radio simulation test in Python (`scratch/verify_yt_zero_drift.py`) verifying 0% cross-genre leak (`linkin park`, `morgan wallen`, `bad bunny`, `taylor swift`) over 20 consecutive replenishments from Rap, Rock, R&B, and Latin seeds.
2. Backend + CDP E2E tests (`scratch/verify_discovery_redesign.py`) verifying:
   - `/api/discover` returns `for_you`, `featured_artists`, `featured_albums`, `categories`, and `taste_summary`.
   - `/api/artist_detail` returns artist metadata, top tracks, albums, and related artists.
   - `/api/album` returns ordered playable tracks + album metadata in both `youtube` and `spotify` modes.
   - `/api/search` returns matching `artists` & `albums` cards above `tracks`.
   - Headless Edge CDP UI verification: Discovery Hero banner, Hub sub-navigation pills, clicking Artist card opens Artist Spotlight + back stack works, clicking Album card opens full tracklist & initiates audio playback cleanly, clicking Artist name on track row or Now Playing opens Artist Spotlight, and Style Station renders cohesive artists/albums/tracks.
3. Re-run `verify_smart_radio.py`, `verify_spotify_smart_shuffle.py`, `verify_instant_playback.py`, `verify_drag_and_suggest.py`.
4. Rebuild `Lightning Player.exe`, repackage `Lightning-Player-v2.1.0-Windows-x64.zip`, run frozen `.exe` verification (`verify_frozen_radio.py` extended with album/artist API checks), confirm 0 background processes, and commit locally.
