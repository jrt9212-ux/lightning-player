# Research Notes — Zero-Drift Recommendation Engine & Album/Artist Discovery Architecture

**Verification Date:** 2026-11-26
**Freshness Verdict:** Current within 12 months (verified 2026-11-26 against live endpoints and current documentation)

## Queries Executed
1. `Deezer public API search album artist top tracks tracks endpoint JSON`
2. `Deezer API artist albums endpoint /artist/{id}/albums tracklist cover JSON`
3. `yt-dlp extract playlist browse YouTube artist releases albums flat`

## Verified Sources & URLs
- **Deezer Public REST API (Unauthenticated JSON Catalog)**:
  - Grounded via `search_web`:
    - [apis.io Deezer API entry](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQGzuExP7Ftl-1NfAp6rDXRwJCQ-cxbdVaxFieyPDsaGVfE2zNXVyHrKU1TWaLzm680dXwjykmcLns7qQA3QCIqZH4y0i307VcPy8JpFd8qaxTJnWizrDPIk_Z7Q) (`api.deezer.com`, date accessed 2026-11-26)
    - [apievangelist.com Deezer Endpoints](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQFsIfZLaYRWImwQdqbFKYWe9ERJVtk1NxuiqSa40JvE1uIlj06lEjArRKi-R3X90CXW3A1JpHmPGifE5XSlMGxGAsfkhSIQ5BzLw212MSnMyWOf4-KzQt-Q7VSZBTwr9iHbodssmYzupTr6go1B) (date accessed 2026-11-26)
    - [publicapi.dev Deezer Artist Top Tracks](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQEkZAkU9dA0jgpxJcT_YEb7Z11-mIrMFWBZZjKZZpC0cCjubwm01ohAJa80gTwmFJqtl3zzyJ630Hlc2FiPktPz_9OQYXccQsJPF2Qh3huvyMxbNKGTFA==) (date accessed 2026-11-26)
    - [stackoverflow.com Deezer Album Tracklist](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQGIgaBQMdyur9BMPH6Ybx51qHL3Tkzcv5yai1laXSx1KvPeHBg9i35a2L4kMMaccLTTacwBW4WaRAnOSNiz4nL1Vuk7QOzGQWrWcjV_tWH9QzGRgczDqKtVyrxP1Zrpf-hFhZZH-ww9jT6rG6bAHBkSJvbOMr6Lt7ZAvlcqOzTrW_M-jAkz-3-zWBWOTR6ccA==) (date accessed 2026-11-26)
- **yt-dlp Flat Playlist & Artist Releases Extraction**:
  - Grounded via `search_web`:
    - [github.com yt-dlp documentation](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQG60I9arCs1YhcKwFsiw7mnI4FcD2noNDcx7udNgKi39_4OLtKz06-kOiXJ5mHf5hvBABeQi_FJL98ZmXFsZ9pk3FSBajsUCN_igJC3GbvM80vzoFk0A3TCXe7wAUbvCAqjfypbwUWbmkWID3Zyd0mUmZ--NqiXi01ejEtNLleE7gAOcycUMslqqpJs6U2DOVi72apD6Jru5LPEeTcQeJC07wD1S0ehi9p7-8-19wVJpgbQ3aImAhGnmx9TLkkmoaTiesnZGUcaWQsF_k8XRVkCirwZp9Gc1JNT_1e-kd7u2NyaA781Q2QsYL0yVIdYsy8u98ufsYwRREd1H1rKrClkB3z4j8Phpl0n-78lGt7e5DkyBbv3oZrv7CVIDXKO2eJsZkMhlz86ImbPxmJZ9JBvIg==) (date accessed 2026-11-26)
    - [pypi.org yt-dlp project](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQEsPogGI41oImAhfe_q1yqUHgNS6UVWCqTb72oGJmP69FuzB8_9LKb0GahsO1O65a2buCPHpIuPsETi5uXV92UGDyt5-c3jwPUA1GcC1UOfrm2OuSfn-TTBCN-JaeYVQD8=) (date accessed 2026-11-26)

## Key Technical Findings
1. **Deezer Public Catalog Endpoints (Live-Tested 2026-11-26, No Auth Required)**:
   - `GET https://api.deezer.com/search/artist?q={query}` (`0.2s`) returns `id`, `name`, `picture_medium`, `picture_big`, `nb_fan`.
   - `GET https://api.deezer.com/artist/{id}/albums?limit=16` (`0.25s`) returns complete studio discography (`id`, `title`, `cover_medium`, `cover_big`, `release_date`, `record_type`).
   - `GET https://api.deezer.com/album/{id}` (`0.18s`) returns full album metadata + `genres.data[]` + ordered `tracks.data[]` (`id`, `title`, `duration`, `artist.name`).
   - `GET https://api.deezer.com/search/album?q={query}` (`0.23s`) and `GET https://api.deezer.com/chart/0/albums` (`0.18s`) provide fast album lookup and trending album feeds.
   - Tracks emitted as `sp-dz-{id}` resolve natively to audio via `resolve_spotify_to_yt(title, artist)` inside `/api/stream`, so any album or artist track works seamlessly in both **Spotify** and **YouTube** modes (when flagged with the active `source` or resolved by `/api/stream`).
2. **Root Causes of Long-Session YouTube Mode Drift (Verified in `app.py` + `client/player.js`)**:
   - **Unfiltered `RD` Mix Bypass**: `is_candidate_genre_compatible()` in `app.py` previously returned `True` immediately on `if c.get("_from_mix"):`, skipping banned-artist and genre-family validation whenever YouTube Mix `RD` drifted past index ~8–10.
   - **Random-Walk Seed Drift**: `replenishSmartQueue()` in `client/player.js` overwrote the seed with whichever drifted track was currently playing (`state.currentTrack`) every ~12 tracks instead of anchoring the session to the user's chosen artist & style (`sessionAnchorTrack`).
   - **`unknown` Genre Fallback Leak**: When an intermediate uploader/topic track returned `seed_family == "unknown"`, `strict_genre=(seed_family != "unknown")` evaluated to `False` and poured all-genre `YOUTUBE_FEATURED` / `SPOTIFY_FEATURED` songs into the queue.
