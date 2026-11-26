// client/player.js - Refined Native Audio Engine (YouTube & Spotify Streaming)

(function () {
  'use strict';

  // State Management
  const state = {
    activeSource: 'youtube', // 'youtube' | 'spotify'
    activeTab: 'discover',   // 'discover' | 'queue' | 'liked' | 'pl_...'
    activePlaylistId: null,
    currentList: [],
    queue: [],
    history: [],
    likedSongs: [],          // Array of track objects
    playlists: [],           // Array of { id, name, createdAt, tracks: [...] }
    currentIndex: -1,
    isPlaying: false,
    isMuted: false,
    previousVolume: 80,
    volume: 80,
    isLooping: false,
    isShuffling: false,
    currentTrack: null,
    isScrubbing: false,
    modalTargetTrack: null,
    activeCategory: 'all',
    discoverData: null,
    isSearchActive: false,
    playbackContext: 'discover' // 'discover' | 'search' | 'history' | 'playlist' | 'liked' | 'queue'
  };
  window.__playerState = state;

  const STORAGE_KEYS = {
    LIKED: 'tubefast_liked_songs',
    PLAYLISTS: 'tubefast_playlists',
    HISTORY: 'tubefast_history'
  };

  // Playback History Stack for 'Previous' button (remembers last 10 played songs)
  const playbackHistoryStack = [];
  let isNavigatingHistory = false;

  // Dual-Deck Gapless Audio Elements
  const deckA = document.getElementById('deckA') || document.getElementById('audioEngine');
  const deckB = document.getElementById('deckB') || document.createElement('audio');
  let currentDeck = deckA;
  let standbyDeck = deckB;
  let preloadedTrack = null;
  let isStandbyReady = false;
  const deadTracksSet = new Set();

  // DOM Elements
  const elements = {
    get audioEngine() { return currentDeck; },
    sourceBtnYouTube: document.getElementById('sourceBtnYouTube'),
    sourceBtnSpotify: document.getElementById('sourceBtnSpotify'),
    searchBoxWrap: document.getElementById('searchBoxWrap'),
    searchBox: document.getElementById('searchBox'),
    searchInput: document.getElementById('searchInput'),
    searchClearBtn: document.getElementById('searchClearBtn'),
    searchSubmitBtn: document.getElementById('searchSubmitBtn'),
    searchDropdown: document.getElementById('searchDropdown'),
    trackListContainer: document.getElementById('trackListContainer'),
    categoryPillBar: document.getElementById('categoryPillBar'),
    loader: document.getElementById('loader'),
    loaderText: document.getElementById('loaderText'),
    viewTitle: document.getElementById('viewTitle'),
    viewSubtitle: document.getElementById('viewSubtitle'),
    clearHistoryBtn: document.getElementById('clearHistoryBtn'),
    clearQueueBtn: document.getElementById('clearQueueBtn'),
    playlistPlayAllBtn: document.getElementById('playlistPlayAllBtn'),
    deletePlaylistBtn: document.getElementById('deletePlaylistBtn'),
    queueBadge: document.getElementById('queueBadge'),
    likedBadge: document.getElementById('likedBadge'),
    historyBadge: document.getElementById('historyBadge'),
    navHistoryBtn: document.getElementById('navHistoryBtn'),
    playlistsList: document.getElementById('playlistsList'),
    sidebarCreatePlaylistBtn: document.getElementById('sidebarCreatePlaylistBtn'),
    engineBadge: document.getElementById('engineBadge'),
    pipelineStatus: document.getElementById('pipelineStatus'),
    equalizerVisualizer: document.getElementById('equalizerVisualizer'),
    // Bottom Player Elements
    trackCover: document.getElementById('trackCover'),
    trackSourceTag: document.getElementById('trackSourceTag'),
    trackName: document.getElementById('trackName'),
    trackArtist: document.getElementById('trackArtist'),
    nowPlayingLikeBtn: document.getElementById('nowPlayingLikeBtn'),
    playPauseBtn: document.getElementById('playPauseBtn'),
    playIcon: document.getElementById('playIcon'),
    pauseIcon: document.getElementById('pauseIcon'),
    prevBtn: document.getElementById('prevBtn'),
    nextBtn: document.getElementById('nextBtn'),
    shuffleBtn: document.getElementById('shuffleBtn'),
    loopBtn: document.getElementById('loopBtn'),
    progressBar: document.getElementById('progressBar'),
    progressFill: document.getElementById('progressFill'),
    currentTimeLabel: document.getElementById('currentTime'),
    totalTimeLabel: document.getElementById('totalTime'),
    volumeBar: document.getElementById('volumeBar'),
    volumeFill: document.getElementById('volumeFill'),
    muteBtn: document.getElementById('muteBtn'),
    volIcon: document.getElementById('volIcon'),
    navItems: document.querySelectorAll('.nav-item'),
    // Modals
    createPlaylistModal: document.getElementById('createPlaylistModal'),
    playlistNameInput: document.getElementById('playlistNameInput'),
    confirmCreatePlaylistBtn: document.getElementById('confirmCreatePlaylistBtn'),
    cancelCreatePlaylistBtn: document.getElementById('cancelCreatePlaylistBtn'),
    closeCreatePlaylistModal: document.getElementById('closeCreatePlaylistModal'),
    addToPlaylistModal: document.getElementById('addToPlaylistModal'),
    modalTargetTrackSummary: document.getElementById('modalTargetTrackSummary'),
    modalPlaylistSelectList: document.getElementById('modalPlaylistSelectList'),
    modalNewPlaylistBtn: document.getElementById('modalNewPlaylistBtn'),
    modalDoneBtn: document.getElementById('modalDoneBtn'),
    closeAddToPlaylistModal: document.getElementById('closeAddToPlaylistModal'),
    // Window Controls
    winMinBtn: document.getElementById('winMinBtn'),
    winMaxBtn: document.getElementById('winMaxBtn'),
    winCloseBtn: document.getElementById('winCloseBtn'),
    topNav: document.querySelector('.top-nav')
  };

  // Range Slider Fill Utility (Hardware-Accelerated Dual-Layer DOM Fill)
  function updateSliderFill(slider) {
    if (!slider) return;
    const min = parseFloat(slider.min) || 0;
    const max = parseFloat(slider.max) || 100;
    const val = parseFloat(slider.value) || 0;
    const pct = Math.max(0, Math.min(100, ((val - min) / (max - min)) * 100));
    if (slider === elements.progressBar) {
      if (elements.progressFill) elements.progressFill.style.width = pct + '%';
    } else if (slider === elements.volumeBar) {
      if (elements.volumeFill) elements.volumeFill.style.width = pct + '%';
    }
  }

  // Persistent Disk & Local Storage Sync
  let libraryLoadedFromDisk = false;
  let saveDiskTimeout = null;
  function scheduleSaveLibraryToDisk() {
    clearTimeout(saveDiskTimeout);
    saveDiskTimeout = setTimeout(() => {
      saveLibraryToDiskNow();
    }, 200);
  }

  function saveLibraryToDiskNow() {
    if (!libraryLoadedFromDisk) return;
    const payload = JSON.stringify({
      liked: state.likedSongs,
      playlists: state.playlists,
      history: state.history
    });
    fetch('/api/library', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: payload
    }).catch(err => {
      console.warn('Could not sync library to disk:', err);
    });
  }

  function updateHistoryBadge() {
    if (elements.historyBadge) {
      elements.historyBadge.textContent = state.history.length;
    }
  }

  function saveHistory() {
    try {
      localStorage.setItem(STORAGE_KEYS.HISTORY, JSON.stringify(state.history));
    } catch (e) {}
    updateHistoryBadge();
    scheduleSaveLibraryToDisk();
  }

  function loadSavedData() {
    // 1. Instant local storage read for snappy initial paint
    let localLiked = [];
    let localPlaylists = [];
    let localHistory = [];
    try {
      const rawLiked = localStorage.getItem(STORAGE_KEYS.LIKED);
      if (rawLiked) localLiked = JSON.parse(rawLiked);
    } catch (e) {}
    try {
      const rawPlaylists = localStorage.getItem(STORAGE_KEYS.PLAYLISTS);
      if (rawPlaylists) localPlaylists = JSON.parse(rawPlaylists);
    } catch (e) {}
    try {
      const rawHistory = localStorage.getItem(STORAGE_KEYS.HISTORY);
      if (rawHistory) localHistory = JSON.parse(rawHistory);
    } catch (e) {}

    state.likedSongs = Array.isArray(localLiked) ? localLiked : [];
    state.playlists = Array.isArray(localPlaylists) ? localPlaylists : [];
    state.history = Array.isArray(localHistory) ? localHistory : [];
    updateLikedBadge();
    updateHistoryBadge();
    renderPlaylistsSidebar();

    // 2. Fetch authoritative persistent library from disk
    fetch('/api/library')
      .then(res => res.json())
      .then(data => {
        libraryLoadedFromDisk = true;
        if (data && Array.isArray(data.liked)) {
          state.likedSongs = data.liked;
        }
        if (data && Array.isArray(data.playlists)) {
          state.playlists = data.playlists;
        }
        if (data && Array.isArray(data.history)) {
          state.history = data.history;
        }
        try {
          localStorage.setItem(STORAGE_KEYS.LIKED, JSON.stringify(state.likedSongs));
          localStorage.setItem(STORAGE_KEYS.PLAYLISTS, JSON.stringify(state.playlists));
          localStorage.setItem(STORAGE_KEYS.HISTORY, JSON.stringify(state.history));
        } catch (e) {}
        updateLikedBadge();
        updateHistoryBadge();
        renderPlaylistsSidebar();
        if (state.activeTab === 'liked') {
          renderLikedSongsView();
        } else if (state.activeTab === 'history') {
          renderTrackList(state.history, false);
        } else if (state.activeTab && state.activeTab.startsWith('pl_')) {
          renderPlaylistView(state.activeTab);
        }
      })
      .catch(err => {
        libraryLoadedFromDisk = true;
        console.warn('Disk library fetch fallback:', err);
      });
  }

  function saveLikedSongs() {
    try {
      localStorage.setItem(STORAGE_KEYS.LIKED, JSON.stringify(state.likedSongs));
    } catch (e) {}
    scheduleSaveLibraryToDisk();
    updateLikedBadge();
    updateNowPlayingLikeBtn();
  }

  function savePlaylists() {
    try {
      localStorage.setItem(STORAGE_KEYS.PLAYLISTS, JSON.stringify(state.playlists));
    } catch (e) {}
    scheduleSaveLibraryToDisk();
    renderPlaylistsSidebar();
  }

  function updateLikedBadge() {
    if (elements.likedBadge) {
      elements.likedBadge.textContent = state.likedSongs.length;
    }
  }

  function isTrackLiked(trackId) {
    if (!trackId) return false;
    return state.likedSongs.some(t => t.id === trackId);
  }

  function toggleLikeTrack(track) {
    if (!track || !track.id) return;
    const idx = state.likedSongs.findIndex(t => t.id === track.id);
    if (idx >= 0) {
      state.likedSongs.splice(idx, 1);
    } else {
      // Ensure full track metadata is preserved
      state.likedSongs.unshift({
        id: track.id,
        source: track.source || 'youtube',
        title: track.title || 'Unknown Title',
        artist: track.artist || 'Unknown Artist',
        duration: track.duration || '--:--',
        thumbnail: track.thumbnail || ''
      });
    }
    saveLikedSongs();

    if (state.activeTab === 'liked') {
      renderTrackList(state.likedSongs, false, true);
      elements.viewSubtitle.textContent = `${state.likedSongs.length} liked track(s) • Auto-saved`;
    } else {
      updateTrackRowLikeVisuals(track.id);
    }
  }

  function updateTrackRowLikeVisuals(trackId) {
    const rows = elements.trackListContainer.querySelectorAll(`.track-row[data-id="${trackId}"]`);
    const liked = isTrackLiked(trackId);
    rows.forEach(r => {
      const btn = r.querySelector('.like-btn');
      if (btn) {
        btn.classList.toggle('liked', liked);
        btn.title = liked ? 'Unlike' : 'Like';
        const svg = btn.querySelector('svg');
        if (svg) svg.setAttribute('fill', liked ? 'currentColor' : 'none');
      }
    });
  }

  function updateNowPlayingLikeBtn() {
    if (!elements.nowPlayingLikeBtn) return;
    if (!state.currentTrack) {
      elements.nowPlayingLikeBtn.classList.remove('liked');
      const svg = elements.nowPlayingLikeBtn.querySelector('svg');
      if (svg) svg.setAttribute('fill', 'none');
      return;
    }
    const liked = isTrackLiked(state.currentTrack.id);
    elements.nowPlayingLikeBtn.classList.toggle('liked', liked);
    elements.nowPlayingLikeBtn.title = liked ? 'Unlike track' : 'Like track';
    const svg = elements.nowPlayingLikeBtn.querySelector('svg');
    if (svg) svg.setAttribute('fill', liked ? 'currentColor' : 'none');
  }

  // Custom Playlists Operations
  function createPlaylist(name) {
    if (!name || !name.trim()) return null;
    const pl = {
      id: 'pl_' + Date.now(),
      name: name.trim(),
      createdAt: Date.now(),
      tracks: []
    };
    state.playlists.push(pl);
    savePlaylists();
    return pl;
  }

  function deletePlaylist(playlistId) {
    state.playlists = state.playlists.filter(p => p.id !== playlistId);
    savePlaylists();
    if (state.activeTab === playlistId) {
      switchTab('discover');
    }
  }

  function addTrackToPlaylist(playlistId, track) {
    const pl = state.playlists.find(p => p.id === playlistId);
    if (!pl) return;
    if (!pl.tracks.some(t => t.id === track.id)) {
      pl.tracks.push({
        id: track.id,
        source: track.source || 'youtube',
        title: track.title || 'Unknown Title',
        artist: track.artist || 'Unknown Artist',
        duration: track.duration || '--:--',
        thumbnail: track.thumbnail || ''
      });
      savePlaylists();
    }
  }

  function removeTrackFromPlaylist(playlistId, trackId) {
    const pl = state.playlists.find(p => p.id === playlistId);
    if (!pl) return;
    pl.tracks = pl.tracks.filter(t => t.id !== trackId);
    savePlaylists();
    if (state.activeTab === playlistId) {
      renderTrackList(pl.tracks, false, false, pl.id);
      elements.viewSubtitle.textContent = `${pl.tracks.length} track(s) • Custom Playlist`;
    }
  }

  function toggleTrackInPlaylist(playlistId, track) {
    const pl = state.playlists.find(p => p.id === playlistId);
    if (!pl) return false;
    const exists = pl.tracks.some(t => t.id === track.id);
    if (exists) {
      removeTrackFromPlaylist(playlistId, track.id);
      return false;
    } else {
      addTrackToPlaylist(playlistId, track);
      return true;
    }
  }

  function renderPlaylistsSidebar() {
    if (!elements.playlistsList) return;
    elements.playlistsList.innerHTML = '';

    if (state.playlists.length === 0) {
      elements.playlistsList.innerHTML = `
        <div style="font-size: 0.74rem; color: var(--text-dim); padding: 6px 10px; font-style: italic;">
          No playlists yet. Click + above to create one.
        </div>
      `;
      return;
    }

    state.playlists.forEach(pl => {
      const item = document.createElement('div');
      item.className = `playlist-nav-item ${state.activeTab === pl.id ? 'active' : ''}`;
      item.setAttribute('data-playlist-id', pl.id);

      item.innerHTML = `
        <svg class="playlist-nav-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <line x1="8" y1="6" x2="21" y2="6"></line>
          <line x1="8" y1="12" x2="21" y2="12"></line>
          <line x1="8" y1="18" x2="21" y2="18"></line>
          <line x1="3" y1="6" x2="3.01" y2="6"></line>
          <line x1="3" y1="12" x2="3.01" y2="12"></line>
          <line x1="3" y1="18" x2="3.01" y2="18"></line>
        </svg>
        <span class="playlist-name-text" title="${pl.name}">${pl.name}</span>
        <span class="playlist-track-badge">${pl.tracks ? pl.tracks.length : 0}</span>
        <button class="playlist-delete-icon-btn" title="Delete Playlist">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
            <line x1="18" y1="6" x2="6" y2="18"></line>
            <line x1="6" y1="6" x2="18" y2="18"></line>
          </svg>
        </button>
      `;

      item.addEventListener('click', (e) => {
        if (e.target.closest('.playlist-delete-icon-btn')) {
          e.stopPropagation();
          if (confirm(`Delete playlist "${pl.name}"?`)) {
            deletePlaylist(pl.id);
          }
          return;
        }
        switchTab(pl.id);
      });

      elements.playlistsList.appendChild(item);
    });
  }

  // Format seconds to mm:ss
  function formatTime(seconds) {
    if (!seconds || isNaN(seconds) || seconds < 0) return '0:00';
    const mins = Math.floor(seconds / 60);
    const secs = Math.floor(seconds % 60);
    return `${mins}:${secs < 10 ? '0' : ''}${secs}`;
  }

  // Set active search source
  function setSource(source) {
    if (state.activeSource === source) return;
    state.activeSource = source;
    state.activeCategory = 'all';
    state.discoverData = null;

    if (source === 'youtube') {
      elements.sourceBtnYouTube.classList.add('active');
      elements.sourceBtnSpotify.classList.remove('active');
      elements.searchInput.placeholder = 'Search YouTube songs, artists, or paste link...';
    } else {
      elements.sourceBtnSpotify.classList.add('active');
      elements.sourceBtnYouTube.classList.remove('active');
      elements.searchInput.placeholder = 'Search Spotify songs, artists, or paste link...';
    }

    // Refresh smart queue when source switches so next song recommendation matches active mode
    smartAutoplayQueue = [];
    preloadedTrack = null;
    isStandbyReady = false;
    replenishSmartQueue(true);

    const query = elements.searchInput.value.trim();
    if (query) {
      executeSearch(query);
    } else {
      if (state.activeTab !== 'discover') {
        switchTab('discover');
      } else {
        loadPopularTracks();
      }
    }
  }

  // Switch View Tab (Discover vs Queue vs Liked vs Custom Playlist)
  function switchTab(tab) {
    state.activeTab = tab;
    state.isSearchActive = false;

    // Update active state across standard nav items
    document.querySelectorAll('.nav-item').forEach(item => {
      if (item.dataset.tab === tab) {
        item.classList.add('active');
      } else {
        item.classList.remove('active');
      }
    });

    // Update active state across custom playlist items
    document.querySelectorAll('.playlist-nav-item').forEach(item => {
      if (item.getAttribute('data-playlist-id') === tab) {
        item.classList.add('active');
      } else {
        item.classList.remove('active');
      }
    });

    // Reset action buttons visibility
    if (elements.clearHistoryBtn) elements.clearHistoryBtn.style.display = 'none';
    elements.clearQueueBtn.style.display = 'none';
    elements.playlistPlayAllBtn.style.display = 'none';
    elements.deletePlaylistBtn.style.display = 'none';

    if (tab === 'discover') {
      if (elements.categoryPillBar) elements.categoryPillBar.style.display = 'flex';
      const sourceLabel = state.activeSource === 'youtube' ? 'YouTube Discovery' : 'Spotify Discovery';
      elements.viewTitle.textContent = sourceLabel;
      elements.viewSubtitle.textContent = state.activeSource === 'youtube'
        ? 'Hip-hop, trap, rap & street anthems'
        : 'Pop, R&B & mainstream chart hits';
      const currentSource = (state.currentList && state.currentList[0]) ? state.currentList[0].source : null;
      if (!state.discoverData || currentSource !== state.activeSource) {
        loadPopularTracks();
      } else {
        renderCategoryPills();
        renderDiscoverContent();
      }
    } else {
      if (elements.categoryPillBar) elements.categoryPillBar.style.display = 'none';
      if (tab === 'history') {
        elements.viewTitle.textContent = 'Recently Listened';
        elements.viewSubtitle.textContent = `${state.history.length} recently played track(s)`;
        if (elements.clearHistoryBtn) elements.clearHistoryBtn.style.display = state.history.length > 0 ? 'inline-block' : 'none';
        elements.playlistPlayAllBtn.style.display = state.history.length > 0 ? 'inline-flex' : 'none';
        renderTrackList(state.history, false);
      } else if (tab === 'queue') {
        elements.viewTitle.textContent = 'Current Queue';
        elements.viewSubtitle.textContent = `${state.queue.length} track(s) in queue`;
        elements.clearQueueBtn.style.display = state.queue.length > 0 ? 'inline-block' : 'none';
        renderTrackList(state.queue, true);
      } else if (tab === 'liked') {
        elements.viewTitle.textContent = 'Liked Songs';
        elements.viewSubtitle.textContent = `${state.likedSongs.length} track(s) • Auto-saved`;
        elements.playlistPlayAllBtn.style.display = state.likedSongs.length > 0 ? 'inline-flex' : 'none';
        renderTrackList(state.likedSongs, false, true);
      } else if (tab.startsWith('pl_')) {
        const pl = state.playlists.find(p => p.id === tab);
        if (!pl) {
          switchTab('discover');
          return;
        }
        elements.viewTitle.textContent = pl.name;
        elements.viewSubtitle.textContent = `${pl.tracks.length} track(s) • Custom Playlist`;
        elements.playlistPlayAllBtn.style.display = pl.tracks.length > 0 ? 'inline-flex' : 'none';
        elements.deletePlaylistBtn.style.display = 'inline-block';
        renderTrackList(pl.tracks, false, false, pl.id);
      }
    }
  }

  // Render Tracks to UI
  function renderTrackList(tracks, isQueueView = false, isLikedView = false, playlistId = null, targetContainer = null) {
    const container = targetContainer || elements.trackListContainer;
    if (!targetContainer) {
      container.innerHTML = '';
    }

    if (!tracks || tracks.length === 0) {
      let emptyMsg = 'No tracks found. Try searching for a song or artist above.';
      if (isQueueView) emptyMsg = 'Your queue is empty. Click + on any track to add it here.';
      else if (isLikedView) emptyMsg = 'No liked songs yet. Click the heart icon on any track to add it here!';
      else if (playlistId) emptyMsg = 'This playlist is empty. Search for songs and click the playlist icon to add them.';

      container.innerHTML = `
        <div style="text-align: center; padding: 60px 0; color: var(--text-dim); font-size: 0.95rem;">
          ${emptyMsg}
        </div>
      `;
      return;
    }

    tracks.forEach((track, index) => {
      const isCurrent = state.currentTrack && state.currentTrack.id === track.id;
      const row = document.createElement('div');
      row.className = `track-row ${isCurrent ? 'now-playing' : ''}`;
      row.setAttribute('data-id', track.id);

      const sourceBadgeClass = track.source === 'spotify' ? 'badge-spotify' : 'badge-youtube';
      const sourceLabel = track.source === 'spotify' ? 'SPOTIFY' : 'YOUTUBE';
      const liked = isTrackLiked(track.id);

      row.innerHTML = `
        <div class="track-thumb-box">
          <img src="${track.thumbnail || 'https://images.unsplash.com/photo-1614613535308-eb5fbd3d2c17?w=100&q=80'}" alt="Thumb" loading="lazy">
          <div class="play-overlay" title="Play Now">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 3 20 12 6 21 6 3"></polygon></svg>
          </div>
        </div>
        <div class="track-info-col">
          <div class="track-title-text" title="${track.title}">${track.title}</div>
          <div class="track-artist-text">${track.artist}</div>
        </div>
        <div>
          <span class="track-source-badge ${sourceBadgeClass}">${sourceLabel}</span>
        </div>
        <div class="track-duration-text">${track.duration || '--:--'}</div>
        <div class="track-actions">
          <button class="track-action-btn like-btn ${liked ? 'liked' : ''}" title="${liked ? 'Unlike' : 'Like'}">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="${liked ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="2">
              <path d="M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z"/>
            </svg>
          </button>
          <button class="track-action-btn add-playlist-btn" title="Add to Playlist">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M11 12H3M16 6H3M16 18H3M18 9v6M15 12h6"/>
            </svg>
          </button>
          <button class="track-action-btn add-queue-btn" title="Add to Queue">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <line x1="12" y1="5" x2="12" y2="19"></line>
              <line x1="5" y1="12" x2="19" y2="12"></line>
            </svg>
          </button>
          ${playlistId ? `
          <button class="track-action-btn remove-track-btn" title="Remove from this playlist">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
              <line x1="18" y1="6" x2="6" y2="18"></line>
              <line x1="6" y1="6" x2="18" y2="18"></line>
            </svg>
          </button>
          ` : ''}
        </div>
      `;

      // Entire row is clickable to play immediately
      row.addEventListener('click', (e) => {
        if (e.target.closest('.track-action-btn')) return;
        if (isLikedView) {
          state.playbackContext = 'liked';
        } else if (playlistId) {
          state.playbackContext = 'playlist';
        } else if (isQueueView) {
          state.playbackContext = 'queue';
        } else if (state.activeTab === 'history') {
          state.playbackContext = 'history';
        } else if (state.isSearchActive) {
          state.playbackContext = 'search';
        } else {
          state.playbackContext = 'discover';
        }
        playTrackImmediately(track, { fromUserClick: true });
      });

      // Like Button
      const likeBtn = row.querySelector('.like-btn');
      likeBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        toggleLikeTrack(track);
      });

      // Add to Playlist Button
      const addPlaylistBtn = row.querySelector('.add-playlist-btn');
      addPlaylistBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        openAddToPlaylistModal(track);
      });

      // Add to Queue Button
      const addQueueBtn = row.querySelector('.add-queue-btn');
      addQueueBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        addToQueue(track);
      });

      // Remove from Playlist Button (if in a custom playlist)
      if (playlistId) {
        const removeBtn = row.querySelector('.remove-track-btn');
        if (removeBtn) {
          removeBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            removeTrackFromPlaylist(playlistId, track.id);
          });
        }
      }

      container.appendChild(row);
    });

    // Silently pre-warm top visible tracks so first click starts near-instantly
    committedNextTrack = null;
    preloadTracksBatch(tracks.slice(0, 4));
  }

  // Category Icon Resolver
  function getCategoryIcon(catId) {
    const icons = {
      for_you: '✨',
      all: '🔥',
      rap_trap: '⚡',
      drill_underground: '🎤',
      chill_lofi: '🌙',
      rock_alt: '🎸',
      viral_remix: '🔥',
      pop_hits: '🌟',
      hiphop_central: '💎',
      rnb_soul: '🔮',
      latin_fire: '🌴',
      edm_dance: '⚡'
    };
    return icons[catId] || '🎵';
  }

  // Batch Play All Songs In A Category
  function playCategoryBatch(tracks, catName) {
    if (!tracks || tracks.length === 0) return;
    state.queue = tracks.slice(1).map(t => ({ ...t }));
    updateQueueUI();
    playTrackImmediately(tracks[0]);
  }

  // Render Horizontal Category Filter Pills
  function renderCategoryPills() {
    if (!elements.categoryPillBar) return;
    if (state.activeTab !== 'discover') {
      elements.categoryPillBar.style.display = 'none';
      return;
    }
    elements.categoryPillBar.style.display = 'flex';
    elements.categoryPillBar.innerHTML = '';

    if (!state.discoverData || !state.discoverData.categories) return;

    // 1. "All Categories" pill
    const allPill = document.createElement('button');
    allPill.className = `category-pill ${state.activeCategory === 'all' ? 'active' : ''}`;
    allPill.dataset.catId = 'all';
    let totalTracks = 0;
    Object.values(state.discoverData.categories).forEach(c => {
      totalTracks += (c.tracks ? c.tracks.length : 0);
    });
    allPill.innerHTML = `<span>🔥 All Categories</span><span class="pill-badge">${totalTracks}</span>`;
    allPill.addEventListener('click', () => {
      state.activeCategory = 'all';
      updateActivePillClass();
      renderDiscoverContent();
    });
    elements.categoryPillBar.appendChild(allPill);

    // 2. "Made For You" pill (if available)
    if (state.discoverData.for_you && state.discoverData.for_you.length > 0) {
      const forYouPill = document.createElement('button');
      forYouPill.className = `category-pill ${state.activeCategory === 'for_you' ? 'active' : ''}`;
      forYouPill.dataset.catId = 'for_you';
      forYouPill.innerHTML = `<span>✨ Made For You</span><span class="pill-badge">${state.discoverData.for_you.length}</span>`;
      forYouPill.addEventListener('click', () => {
        state.activeCategory = 'for_you';
        updateActivePillClass();
        renderDiscoverContent();
      });
      elements.categoryPillBar.appendChild(forYouPill);
    }

    // 3. Platform Category Pills (25 tracks each)
    Object.entries(state.discoverData.categories).forEach(([catId, catInfo]) => {
      const pill = document.createElement('button');
      pill.className = `category-pill ${state.activeCategory === catId ? 'active' : ''}`;
      pill.dataset.catId = catId;
      const icon = getCategoryIcon(catId);
      const count = (catInfo.tracks && catInfo.tracks.length) || 0;
      pill.innerHTML = `<span>${icon} ${catInfo.name}</span><span class="pill-badge">${count}</span>`;
      pill.addEventListener('click', () => {
        state.activeCategory = catId;
        updateActivePillClass();
        renderDiscoverContent();
      });
      elements.categoryPillBar.appendChild(pill);
    });
  }

  function updateActivePillClass() {
    if (!elements.categoryPillBar) return;
    elements.categoryPillBar.querySelectorAll('.category-pill').forEach(pill => {
      if (pill.dataset.catId === state.activeCategory) {
        pill.classList.add('active');
      } else {
        pill.classList.remove('active');
      }
    });
  }

  // Render Categorized Sections or Single Category View
  function renderDiscoverContent() {
    if (!state.discoverData) return;
    elements.trackListContainer.innerHTML = '';

    const sourceName = state.activeSource === 'spotify' ? 'Spotify' : 'YouTube';

    state.isSearchActive = false;
    if (state.activeCategory === 'all') {
      const allFlat = [];
      if (Array.isArray(state.discoverData.for_you)) allFlat.push(...state.discoverData.for_you);
      if (state.discoverData.categories) {
        Object.values(state.discoverData.categories).forEach(cat => {
          if (Array.isArray(cat?.tracks)) allFlat.push(...cat.tracks);
        });
      }
      state.currentList = allFlat;
      elements.viewTitle.textContent = `${sourceName} Discovery`;
      elements.viewSubtitle.textContent = state.activeSource === 'youtube'
        ? '5 Curated Categories • 25 Tracks Each + Personalized Picks'
        : '5 Chart Categories • 25 Tracks Each + Personalized Picks';

      // Section 1: Made For You
      if (state.discoverData.for_you && state.discoverData.for_you.length > 0) {
        const forYouHeader = document.createElement('div');
        forYouHeader.className = 'category-section-header';
        forYouHeader.innerHTML = `
          <div class="category-section-title">
            <span class="cat-icon">✨</span>
            <span>Made For You</span>
            <span class="category-section-count">${state.discoverData.for_you.length} TRACKS</span>
          </div>
          <div style="display:flex; align-items:center; gap:12px;">
            <span style="font-size: 0.8rem; color: var(--text-dim);">${state.discoverData.for_you_reason || 'Similar to songs you listen to'}</span>
            <button class="category-play-btn" id="playMixBtn">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 3 20 12 6 21 6 3"></polygon></svg>
              Play Mix
            </button>
          </div>
        `;
        elements.trackListContainer.appendChild(forYouHeader);
        forYouHeader.querySelector('#playMixBtn').addEventListener('click', () => {
          playCategoryBatch(state.discoverData.for_you, 'Made For You');
        });

        const forYouBox = document.createElement('div');
        forYouBox.className = 'category-track-group';
        elements.trackListContainer.appendChild(forYouBox);
        renderTrackList(state.discoverData.for_you, false, false, null, forYouBox);
      }

      // Section 2..6: Each of the 5 categories
      if (state.discoverData.categories) {
        Object.entries(state.discoverData.categories).forEach(([catId, catInfo]) => {
          const catHeader = document.createElement('div');
          catHeader.className = 'category-section-header';
          const icon = getCategoryIcon(catId);
          const count = catInfo.tracks ? catInfo.tracks.length : 0;
          catHeader.innerHTML = `
            <div class="category-section-title">
              <span class="cat-icon">${icon}</span>
              <span>${catInfo.name}</span>
              <span class="category-section-count">${count} TRACKS</span>
            </div>
            <button class="category-play-btn">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 3 20 12 6 21 6 3"></polygon></svg>
              Play Category
            </button>
          `;
          elements.trackListContainer.appendChild(catHeader);
          catHeader.querySelector('.category-play-btn').addEventListener('click', () => {
            playCategoryBatch(catInfo.tracks, catInfo.name);
          });

          const catBox = document.createElement('div');
          catBox.className = 'category-track-group';
          elements.trackListContainer.appendChild(catBox);
          renderTrackList(catInfo.tracks, false, false, null, catBox);
        });
      }
      return;
    }

    if (state.activeCategory === 'for_you') {
      elements.viewTitle.textContent = '✨ Made For You';
      elements.viewSubtitle.textContent = state.discoverData.for_you_reason || 'Similar to songs you listen to';

      const forYouHeader = document.createElement('div');
      forYouHeader.className = 'category-section-header';
      forYouHeader.style.marginTop = '0px';
      forYouHeader.innerHTML = `
        <div class="category-section-title">
          <span class="cat-icon">✨</span>
          <span>Personalized Mix</span>
          <span class="category-section-count">${state.discoverData.for_you ? state.discoverData.for_you.length : 0} TRACKS</span>
        </div>
        <button class="category-play-btn" id="playMixBtnSingle">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 3 20 12 6 21 6 3"></polygon></svg>
          Play Mix
        </button>
      `;
      elements.trackListContainer.appendChild(forYouHeader);
      forYouHeader.querySelector('#playMixBtnSingle').addEventListener('click', () => {
        playCategoryBatch(state.discoverData.for_you, 'Made For You');
      });

      state.currentList = state.discoverData.for_you || [];
      renderTrackList(state.currentList, false, false, null, elements.trackListContainer);
      return;
    }

    // Specific category
    const cat = state.discoverData.categories ? state.discoverData.categories[state.activeCategory] : null;
    if (cat) {
      const icon = getCategoryIcon(state.activeCategory);
      elements.viewTitle.textContent = `${icon} ${cat.name}`;
      elements.viewSubtitle.textContent = cat.description || `${cat.tracks ? cat.tracks.length : 25} hand-picked tracks`;

      const catHeader = document.createElement('div');
      catHeader.className = 'category-section-header';
      catHeader.style.marginTop = '0px';
      catHeader.innerHTML = `
        <div class="category-section-title">
          <span class="cat-icon">${icon}</span>
          <span>${cat.name}</span>
          <span class="category-section-count">${cat.tracks ? cat.tracks.length : 0} TRACKS</span>
        </div>
        <button class="category-play-btn" id="playCatBtnSingle">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 3 20 12 6 21 6 3"></polygon></svg>
          Play Category
        </button>
      `;
      elements.trackListContainer.appendChild(catHeader);
      catHeader.querySelector('#playCatBtnSingle').addEventListener('click', () => {
        playCategoryBatch(cat.tracks, cat.name);
      });

      state.currentList = cat.tracks || [];
      renderTrackList(state.currentList, false, false, null, elements.trackListContainer);
    }
  }

  // Load Discover Categories and For You Mix
  let discoverFetchSeq = 0;
  let searchExecSeq = 0;

  async function loadPopularTracks() {
    state.isSearchActive = false;
    const reqSeq = ++discoverFetchSeq;
    const reqSrc = state.activeSource;
    showLoader(true, 'Loading discover categories...');
    try {
      const sourceLabel = state.activeSource === 'youtube' ? 'YouTube Discovery' : 'Spotify Discovery';
      elements.viewTitle.textContent = sourceLabel;
      elements.viewSubtitle.textContent = state.activeSource === 'youtube'
        ? 'Hip-hop, trap, rap & street anthems'
        : 'Pop, R&B & mainstream chart hits';

      const res = await fetch(`/api/discover?source=${reqSrc}`);
      const data = await res.json();
      if (reqSeq !== discoverFetchSeq || state.activeSource !== reqSrc || state.isSearchActive || state.activeTab !== 'discover') {
        return;
      }

      // Strict platform isolation on Discovery tab: only YouTube on YouTube mode, only Spotify on Spotify mode
      if (data.for_you && Array.isArray(data.for_you)) {
        data.for_you = data.for_you.filter(t => !t.source || t.source === reqSrc);
      }
      if (data.categories) {
        Object.values(data.categories).forEach(cat => {
          if (cat.tracks && Array.isArray(cat.tracks)) {
            cat.tracks = cat.tracks.filter(t => !t.source || t.source === reqSrc);
          }
        });
      }
      state.discoverData = data;

      // Flatten tracks into state.currentList for autoplay / indexing
      let allTracks = [];
      if (data.for_you && Array.isArray(data.for_you)) {
        allTracks.push(...data.for_you);
      }
      if (data.categories) {
        Object.values(data.categories).forEach(cat => {
          if (cat.tracks && Array.isArray(cat.tracks)) {
            allTracks.push(...cat.tracks);
          }
        });
      }
      state.currentList = allTracks;

      deadTracksSet.clear();

      renderCategoryPills();
      renderDiscoverContent();

      // Pre-buffer top track into standbyDeck for instant playback
      if (state.currentList.length > 0 && !state.isPlaying && !state.currentTrack) {
        preloadNextTrack(state.currentList[0]);
      }
    } catch (e) {
      if (reqSeq === discoverFetchSeq && !state.isSearchActive) {
        console.error('Failed to load discover categories:', e);
        renderTrackList([]);
      }
    } finally {
      if (reqSeq === discoverFetchSeq && !state.isSearchActive) {
        showLoader(false);
      }
    }
  }

  function escapeHtml(str) {
    return String(str || '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;'
    }[ch]));
  }

  // Live Instant Search Suggestions State & Engine
  let searchSuggestTimer = null;
  let searchSuggestAbortController = null;
  let searchSuggestResults = [];
  let searchSuggestActiveIndex = -1;
  const searchSuggestCache = new Map();

  function hideSearchDropdown() {
    if (elements.searchDropdown) {
      elements.searchDropdown.style.display = 'none';
    }
    searchSuggestActiveIndex = -1;
  }

  function updateSearchDropdownHighlight() {
    if (!elements.searchDropdown) return;
    const items = elements.searchDropdown.querySelectorAll('.search-suggest-item');
    items.forEach((el, idx) => {
      if (idx === searchSuggestActiveIndex) {
        el.classList.add('active');
        el.scrollIntoView({ block: 'nearest' });
      } else {
        el.classList.remove('active');
      }
    });
  }

  function getInstantLocalMatches(query, source) {
    const qLower = query.toLowerCase().trim();
    if (!qLower) return [];
    const seenIds = new Set();
    const matches = [];

    const collectFrom = (list) => {
      if (!Array.isArray(list)) return;
      for (const t of list) {
        if (!t || !t.id || seenIds.has(t.id)) continue;
        if (t.source && t.source !== source) continue;
        const hay = `${t.title || ''} ${t.artist || ''}`.toLowerCase();
        if (hay.includes(qLower)) {
          seenIds.add(t.id);
          matches.push(t);
          if (matches.length >= 4) return true;
        }
      }
      return false;
    };

    collectFrom(state.history);
    if (matches.length < 4) collectFrom(state.likedSongs);
    if (matches.length < 4) collectFrom(state.currentList);
    if (matches.length < 4 && state.discoverData) {
      collectFrom(state.discoverData.for_you);
      if (matches.length < 4 && state.discoverData.categories) {
        for (const cat of Object.values(state.discoverData.categories)) {
          if (collectFrom(cat?.tracks)) break;
        }
      }
    }
    return matches;
  }

  function renderSearchDropdown(tracks, query, isLoading = false) {
    const dropdown = elements.searchDropdown;
    if (!dropdown) return;
    const trimmed = (query || '').trim();
    if (!trimmed) {
      hideSearchDropdown();
      return;
    }

    searchSuggestResults = Array.isArray(tracks) ? tracks : [];
    searchSuggestActiveIndex = -1;
    dropdown.innerHTML = '';

    if (isLoading && searchSuggestResults.length === 0) {
      dropdown.innerHTML = `
        <div class="search-suggest-status">
          <div class="search-suggest-spinner"></div>
          <span>Searching ${state.activeSource.toUpperCase()} for "${escapeHtml(trimmed)}"...</span>
        </div>
      `;
      dropdown.style.display = 'flex';
      return;
    }

    if (searchSuggestResults.length === 0 && !isLoading) {
      const empty = document.createElement('div');
      empty.className = 'search-suggest-footer';
      empty.innerHTML = `<span>No instant matches — press Enter to search all of ${state.activeSource.toUpperCase()}</span><span>↵</span>`;
      empty.addEventListener('click', () => {
        hideSearchDropdown();
        executeSearch(trimmed);
      });
      dropdown.appendChild(empty);
      dropdown.style.display = 'flex';
      return;
    }

    searchSuggestResults.forEach((track) => {
      const row = document.createElement('div');
      row.className = 'search-suggest-item';
      const srcClass = track.source === 'spotify' ? 'sp' : 'yt';
      const srcLabel = track.source === 'spotify' ? 'SPOTIFY' : 'YT';
      const thumb = track.thumbnail || 'https://images.unsplash.com/photo-1614613535308-eb5fbd3d2c17?w=100&q=80';

      row.innerHTML = `
        <img class="search-suggest-thumb" src="${escapeHtml(thumb)}" alt="" loading="lazy">
        <div class="search-suggest-meta">
          <div class="search-suggest-title">${escapeHtml(track.title)}</div>
          <div class="search-suggest-sub">${escapeHtml(track.artist || 'Unknown Artist')}</div>
        </div>
        <div class="search-suggest-right">
          <span class="search-suggest-src ${srcClass}">${srcLabel}</span>
          <span class="search-suggest-dur">${escapeHtml(track.duration || '--:--')}</span>
          <button type="button" class="search-suggest-queue-btn" title="Add to Queue">+</button>
        </div>
      `;

      row.addEventListener('click', (e) => {
        if (e.target.closest('.search-suggest-queue-btn')) return;
        hideSearchDropdown();
        state.isSearchActive = true;
        state.playbackContext = 'search';
        playTrackImmediately(track, { fromUserClick: true });
      });

      const qBtn = row.querySelector('.search-suggest-queue-btn');
      if (qBtn) {
        qBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          addToQueue(track);
          qBtn.textContent = '✓';
          setTimeout(() => { qBtn.textContent = '+'; }, 900);
        });
      }

      dropdown.appendChild(row);
    });

    if (isLoading) {
      const loadingHint = document.createElement('div');
      loadingHint.className = 'search-suggest-status';
      loadingHint.innerHTML = `<div class="search-suggest-spinner"></div><span>Finding more on ${state.activeSource.toUpperCase()}...</span>`;
      dropdown.appendChild(loadingHint);
    }

    const footer = document.createElement('div');
    footer.className = 'search-suggest-footer';
    footer.innerHTML = `<span>See all results for "${escapeHtml(trimmed)}"</span><span>↵ Enter</span>`;
    footer.addEventListener('click', () => {
      hideSearchDropdown();
      executeSearch(trimmed);
    });
    dropdown.appendChild(footer);

    dropdown.style.display = 'flex';
    if (!isLoading && searchSuggestResults.length > 0) {
      preloadTracksBatch(searchSuggestResults.slice(0, 2));
    }
  }

  async function fetchSearchSuggestions(query) {
    const trimmed = (query || '').trim();
    if (trimmed.length < 2) {
      hideSearchDropdown();
      return;
    }

    const src = state.activeSource;
    const cacheKey = `${src}:${trimmed.toLowerCase()}`;
    if (searchSuggestCache.has(cacheKey)) {
      renderSearchDropdown(searchSuggestCache.get(cacheKey), trimmed, false);
      return;
    }

    const localMatches = getInstantLocalMatches(trimmed, src);
    renderSearchDropdown(localMatches, trimmed, true);

    if (searchSuggestAbortController) {
      try { searchSuggestAbortController.abort(); } catch (e) {}
    }
    searchSuggestAbortController = new AbortController();
    const signal = searchSuggestAbortController.signal;

    try {
      const res = await fetch(
        `/api/search_suggest?q=${encodeURIComponent(trimmed)}&source=${encodeURIComponent(src)}&limit=7`,
        { signal }
      );
      if (signal.aborted) return;
      const data = await res.json();
      if (elements.searchInput.value.trim() !== trimmed || state.activeSource !== src) return;

      const remoteTracks = Array.isArray(data.tracks) ? data.tracks : [];
      if (remoteTracks.length > 0) {
        if (searchSuggestCache.size >= 80) {
          const oldestKey = searchSuggestCache.keys().next().value;
          searchSuggestCache.delete(oldestKey);
        }
        searchSuggestCache.set(cacheKey, remoteTracks);
      }
      renderSearchDropdown(remoteTracks.length > 0 ? remoteTracks : localMatches, trimmed, false);
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      if (localMatches.length > 0) {
        renderSearchDropdown(localMatches, trimmed, false);
      } else {
        hideSearchDropdown();
      }
    }
  }

  // Execute Search
  async function executeSearch(query) {
    hideSearchDropdown();
    if (searchSuggestTimer) {
      clearTimeout(searchSuggestTimer);
      searchSuggestTimer = null;
    }
    if (searchSuggestAbortController) {
      try { searchSuggestAbortController.abort(); } catch (e) {}
    }

    if (!query.trim()) {
      if (elements.categoryPillBar && state.activeTab === 'discover') {
        elements.categoryPillBar.style.display = 'flex';
      }
      loadPopularTracks();
      return;
    }

    if (elements.categoryPillBar) {
      elements.categoryPillBar.style.display = 'none';
    }

    state.isSearchActive = true;
    discoverFetchSeq++;
    const reqSearchSeq = ++searchExecSeq;
    const reqSrc = state.activeSource;
    showLoader(true, `Searching ${state.activeSource.toUpperCase()} for "${query}"...`);
    elements.viewTitle.textContent = `Search: "${query}"`;
    elements.viewSubtitle.textContent = `Streaming via ${state.activeSource.toUpperCase()}`;

    try {
      const encoded = encodeURIComponent(query);
      const res = await fetch(`/api/search?q=${encoded}&source=${reqSrc}`);
      const data = await res.json();
      if (reqSearchSeq !== searchExecSeq || !state.isSearchActive || state.activeSource !== reqSrc) {
        return;
      }
      state.currentList = data.tracks || [];
      renderTrackList(state.currentList);
    } catch (err) {
      if (reqSearchSeq === searchExecSeq && state.isSearchActive) {
        console.error('Search error:', err);
        renderTrackList([]);
      }
    } finally {
      if (reqSearchSeq === searchExecSeq) {
        showLoader(false);
      }
    }
  }

  function showLoader(visible, msg = 'Loading...') {
    elements.loaderText.textContent = msg;
    elements.loader.style.display = visible ? 'flex' : 'none';
    if (visible) elements.trackListContainer.style.display = 'none';
    else elements.trackListContainer.style.display = 'flex';
  }

  // Queue Operations
  let committedNextTrack = null;
  const preloadedBatchIds = new Set();

  function preloadTracksBatch(tracks) {
    if (!Array.isArray(tracks) || tracks.length === 0) return;
    const toWarm = [];
    for (const t of tracks) {
      if (!t || !t.id || t.unplayable || deadTracksSet.has(t.id)) continue;
      if (preloadedBatchIds.has(t.id)) continue;
      preloadedBatchIds.add(t.id);
      if (preloadedBatchIds.size > 100) {
        const firstId = preloadedBatchIds.values().next().value;
        preloadedBatchIds.delete(firstId);
      }
      toWarm.push({ id: t.id, title: t.title || '', artist: t.artist || '' });
      if (toWarm.length >= 4) break;
    }
    if (toWarm.length === 0) return;
    fetch('/api/preload_batch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tracks: toWarm })
    }).catch(() => {});
  }

  function addToQueue(track) {
    state.queue.push(track);
    if (state.queue.length === 1) {
      committedNextTrack = null;
      ensureNextTrackPreloaded();
    } else {
      preloadTracksBatch([track]);
    }
    updateQueueUI();
  }

  function updateQueueUI() {
    elements.queueBadge.textContent = state.queue.length;
    if (state.activeTab === 'queue') {
      renderTrackList(state.queue, true);
    }
  }

  function clearQueue() {
    state.queue = [];
    state.currentIndex = -1;
    committedNextTrack = null;
    updateQueueUI();
  }

  // ============================================================
  // NATIVE AUDIO STREAMING ENGINE
  // ============================================================
  // Smart Autoplay & Continuous Radio Recommendation Buffer
  // ============================================================
  let smartAutoplayQueue = [];
  let smartQueueSeedArtist = '';
  let currentSimilarArtists = new Set();
  let currentSeedGenre = 'unknown';
  let activeRecPromise = null;
  let smartFetchSeq = 0;
  let smartFetchAbortController = null;
  let isFetchingRecommendation = false;
  let currentTrackLogged = false;
  let recentPlayedIds = [];
  let recentPlayedTitleKeys = new Set();
  let playbackWatchdogTimer = null;
  let lastAudioPosition = 0;
  let stallCounter = 0;

  const _VERSION_NOISE_JS = /\b(?:official\s+(?:music\s+)?(?:video|audio|lyric\s+video|visualizer)|lyric\s+video|lyrics|visualizer|slowed\s*(?:&|\+|and)?\s*reverb|slowed|reverb|sped\s*up|nightcore|8d\s*audio|bass\s*boosted|remaster(?:ed)?|explicit|clean|radio\s*edit|acoustic|live\s+performance|audio\s*only|hd|4k|hq)\b/gi;

  // Canonical song title key extractor for duplicate prevention
  function getSongTitleKey(title, artist = '') {
    if (!title) return '';
    let t = title.toLowerCase();
    t = t.replace(/[\(\[][^\)\]]*[\)\]]/g, '');
    t = t.replace(/\b(?:feat\.?|ft\.?|featuring)\b.*$/g, '');
    t = t.replace(_VERSION_NOISE_JS, '');
    t = t.replace(/\s*-\s*topic\b/g, '');
    t = t.replace(/\bvevo\b/g, '');

    const artistCompact = (artist || '').toLowerCase().replace(/[^a-z0-9]/g, '');
    let fullComp = t.replace(/[^a-z0-9]/g, '');

    if (t.includes(' - ')) {
      const parts = t.split(' - ');
      const p1Comp = parts[0].replace(/[^a-z0-9]/g, '');
      const p2Comp = parts[1].replace(/[^a-z0-9]/g, '');
      if (artistCompact && p1Comp.includes(artistCompact)) return p2Comp;
      if (artistCompact && p2Comp.includes(artistCompact)) return p1Comp;
      return p2Comp || fullComp;
    }

    if (artistCompact && fullComp.startsWith(artistCompact)) {
      fullComp = fullComp.slice(artistCompact.length);
    }
    return fullComp;
  }

  function getPrimaryArtistKey(track) {
    if (!track) return '';
    const title = (track.title || '').trim();
    if (title.includes(' - ')) {
      const prefix = title.split(' - ', 1)[0].trim();
      if (prefix && prefix.length < 40) {
        return prefix.split(/\s*(?:feat\.?|ft\.?|&|,|x)\s+/i)[0].trim().toLowerCase();
      }
    }
    let raw = (track.artist || '').replace(/\s*-\s*Topic$/i, '').replace(/VEVO$/i, '').trim();
    raw = raw.split(/\s*(?:feat\.?|ft\.?|&|,|x)\s+/i)[0].trim().toLowerCase();
    return raw;
  }

  function getAllArtistTokens(track) {
    if (!track) return [];
    const tokens = new Set();
    const pri = getPrimaryArtistKey(track);
    if (pri) tokens.add(pri);
    const addParts = (str) => {
      if (!str) return;
      const cleaned = str.replace(/\s*-\s*Topic$/i, '').replace(/VEVO$/i, '');
      for (const part of cleaned.split(/\s*(?:feat\.?|ft\.?|featuring|&|,|\bx\b)\s+/i)) {
        const norm = part.replace(/[\(\)\[\]]/g, '').trim().toLowerCase();
        if (norm && norm.length >= 2 && norm !== 'unknown artist') {
          tokens.add(norm);
        }
      }
    };
    addParts(track.artist);
    const title = (track.title || '').trim();
    const featMatch = title.match(/(?:\(|\[|\s)(?:feat\.?|ft\.?|featuring)\s+([^)\]]+)/i);
    if (featMatch && featMatch[1]) {
      addParts(featMatch[1]);
    }
    if (title.includes(' - ')) {
      const prefix = title.split(' - ', 1)[0].trim();
      if (prefix && prefix.length < 50) addParts(prefix);
    }
    return Array.from(tokens);
  }

  function isDuplicateSongTitle(candTitle, candArtist, referenceKeys) {
    const key = getSongTitleKey(candTitle, candArtist);
    if (!key || key.length < 3) return false;
    for (const ref of referenceKeys) {
      if (!ref || ref.length < 3) continue;
      if (key === ref) return true;
      if (key.length >= 5 && ref.length >= 5) {
        if (key.includes(ref) || ref.includes(key)) return true;
      }
    }
    return false;
  }

  // Decide whether Shuffle & Next should run Similarity Radio vs staying inside a focused playlist/category
  function shouldUseSimilarityRadio() {
    if (state.queue && state.queue.length > 0) return false;
    if (state.playbackContext === 'playlist' || state.playbackContext === 'liked' || state.playbackContext === 'queue') {
      return false;
    }
    if (state.playbackContext === 'search' || state.playbackContext === 'history' || state.isSearchActive) {
      return true;
    }
    if (state.playbackContext === 'discover' && (state.activeCategory === 'all' || state.activeCategory === 'for_you')) {
      return true;
    }
    return false;
  }

  // Active deck accessor
  function getActiveDeck() {
    return currentDeck;
  }

  function canSwapStandby(track) {
    return !!(
      track &&
      preloadedTrack &&
      preloadedTrack.id === track.id &&
      (isStandbyReady || standbyDeck.readyState >= 2)
    );
  }

  function pickSmartShuffleFromPool(pool) {
    if (!pool || pool.length === 0) return null;
    const currentKey = state.currentTrack ? getSongTitleKey(state.currentTrack.title, state.currentTrack.artist) : '';
    const refKeys = new Set([...recentPlayedTitleKeys, ...(currentKey ? [currentKey] : [])]);
    const curArtistKey = getPrimaryArtistKey(state.currentTrack);
    const curAllArtists = new Set(getAllArtistTokens(state.currentTrack));
    const curCategory = state.currentTrack?.category || (state.activeCategory && state.activeCategory !== 'all' && state.activeCategory !== 'for_you' ? state.activeCategory : '');

    const notDup = pool.filter(t => !isDuplicateSongTitle(t.title, t.artist, refKeys));
    const freshPool = (notDup.length > 0 ? notDup : pool);

    const unplayed = freshPool.filter(t => !recentPlayedIds.includes(t.id));
    const step1 = unplayed.length > 0 ? unplayed : freshPool;
    if (step1.length === 1) return step1[0];

    // Weighted similarity scoring: prioritize related artists, collaborators, & same category while avoiding back-to-back repeats
    const scored = step1.map(t => {
      let score = Math.random() * 25;
      const tPri = getPrimaryArtistKey(t);
      const tTokens = getAllArtistTokens(t);

      if (curArtistKey && tPri === curArtistKey) {
        score -= 300;
      }
      if ((tPri && currentSimilarArtists.has(tPri)) || tTokens.some(a => currentSimilarArtists.has(a))) {
        score += 120;
      }
      if (curAllArtists.size > 0 && tTokens.some(a => curAllArtists.has(a) && a !== curArtistKey)) {
        score += 70;
      }
      if (curCategory && t.category && t.category === curCategory) {
        score += 45;
      }
      return { track: t, score };
    });

    scored.sort((a, b) => b.score - a.score);
    const maxScore = scored[0].score;
    const topCluster = scored.filter(s => s.score >= maxScore - 25);
    return topCluster[Math.floor(Math.random() * topCluster.length)].track;
  }

  // Pick next track deterministically once so Shuffle and Sequential ALWAYS hit standby preload
  function pickNextTrackCandidate() {
    // 1. Manual user queue always takes priority
    while (state.queue.length > 0 && (state.queue[0].unplayable || deadTracksSet.has(state.queue[0].id))) {
      state.queue.shift();
      updateQueueUI();
    }

    if (state.queue.length > 0) {
      if (
        committedNextTrack &&
        !committedNextTrack.unplayable &&
        !deadTracksSet.has(committedNextTrack.id) &&
        state.queue.some(t => t.id === committedNextTrack.id)
      ) {
        return { source: 'queue', track: committedNextTrack };
      }
      const pool = state.queue.filter(t => !t.unplayable && !deadTracksSet.has(t.id));
      if (pool.length > 0) {
        const picked = state.isShuffling ? pickSmartShuffleFromPool(pool) : pool[0];
        committedNextTrack = picked;
        return { source: 'queue', track: picked };
      }
    }

    // 2. When listening from Discover All Categories, Search, Popup, or History:
    //    Use Similarity Radio (similar genre & vibe, different songs) instead of random unrelated list entries!
    const useRadio = shouldUseSimilarityRadio();

    // 3. Curated single-genre category, Saved Playlist, or Liked Songs:
    if (!useRadio && state.currentList && state.currentList.length > 0) {
      const validFn = (t) =>
        !t.unplayable &&
        !deadTracksSet.has(t.id) &&
        (!state.currentTrack || t.id !== state.currentTrack.id) &&
        (state.playbackContext === 'playlist' || !t.source || t.source === state.activeSource);

      if (state.isShuffling) {
        if (
          committedNextTrack &&
          validFn(committedNextTrack) &&
          state.currentList.some(t => t.id === committedNextTrack.id)
        ) {
          return { source: 'list', track: committedNextTrack };
        }
        const pool = state.currentList.filter(validFn);
        const picked = pickSmartShuffleFromPool(pool);
        if (picked) {
          committedNextTrack = picked;
          return { source: 'list', track: picked };
        }
      } else {
        const curIdx = state.currentList.findIndex(t => t.id === state.currentTrack?.id);
        if (curIdx !== -1) {
          const currentKey = state.currentTrack ? getSongTitleKey(state.currentTrack.title, state.currentTrack.artist) : '';
          for (let i = curIdx + 1; i < state.currentList.length; i++) {
            const cand = state.currentList[i];
            if (validFn(cand) && (!currentKey || !isDuplicateSongTitle(cand.title, cand.artist, [currentKey]))) {
              committedNextTrack = cand;
              return { source: 'list', track: cand };
            }
          }
          if (state.isLooping) {
            for (let i = 0; i <= curIdx; i++) {
              const cand = state.currentList[i];
              if (validFn(cand)) {
                committedNextTrack = cand;
                return { source: 'list', track: cand };
              }
            }
          }
        }
      }
    }

    // 4. Smart Autoplay Radio Queue (Strictly matching active platform & vibe, zero duplicate songs)
    const currentKey = state.currentTrack ? getSongTitleKey(state.currentTrack.title, state.currentTrack.artist) : '';
    const refKeys = new Set([...recentPlayedTitleKeys, ...(currentKey ? [currentKey] : [])]);
    const curArtistKey = getPrimaryArtistKey(state.currentTrack);

    while (smartAutoplayQueue.length > 0) {
      const cand = smartAutoplayQueue[0];
      if (
        cand.unplayable ||
        deadTracksSet.has(cand.id) ||
        (cand.source && cand.source !== state.activeSource) ||
        recentPlayedIds.includes(cand.id) ||
        isDuplicateSongTitle(cand.title, cand.artist, refKeys)
      ) {
        smartAutoplayQueue.shift();
      } else {
        // When in shuffle radio mode, avoid picking consecutive songs by exact same artist if another similar artist sits right behind it
        if (curArtistKey && getPrimaryArtistKey(cand) === curArtistKey && smartAutoplayQueue.length > 1) {
          const altIdx = smartAutoplayQueue.findIndex(
            t => !t.unplayable && !deadTracksSet.has(t.id) &&
                 (!t.source || t.source === state.activeSource) &&
                 !recentPlayedIds.includes(t.id) &&
                 !isDuplicateSongTitle(t.title, t.artist, refKeys) &&
                 getPrimaryArtistKey(t) !== curArtistKey
          );
          if (altIdx > 0) {
            const [picked] = smartAutoplayQueue.splice(altIdx, 1);
            smartAutoplayQueue.unshift(picked);
          }
        }
        committedNextTrack = smartAutoplayQueue[0];
        return { source: 'smart', track: committedNextTrack };
      }
    }

    return null;
  }

  function preloadUpcomingLookahead(firstTrack) {
    const lookahead = [];
    const seen = new Set(firstTrack ? [firstTrack.id] : []);
    if (state.currentTrack) seen.add(state.currentTrack.id);

    const pushIfNew = (t) => {
      if (!t || !t.id || seen.has(t.id) || t.unplayable || deadTracksSet.has(t.id)) return;
      if (state.playbackContext !== 'playlist' && t.source && t.source !== state.activeSource) return;
      seen.add(t.id);
      lookahead.push(t);
    };

    state.queue.slice(0, 3).forEach(pushIfNew);
    if (!shouldUseSimilarityRadio() && !state.isShuffling && state.currentList && state.currentList.length > 0) {
      const curIdx = state.currentList.findIndex(t => t.id === state.currentTrack?.id);
      if (curIdx !== -1) {
        state.currentList.slice(curIdx + 1, curIdx + 4).forEach(pushIfNew);
      }
    }
    smartAutoplayQueue.slice(0, 3).forEach(pushIfNew);
    if (lookahead.length > 0) {
      preloadTracksBatch(lookahead.slice(0, 3));
    }
  }

  // Pre-buffer upcoming track audio bytes on standbyDeck in background while current song plays
  function preloadNextTrack(track) {
    if (!track || !track.id) return;
    if (preloadedTrack && preloadedTrack.id === track.id && (isStandbyReady || standbyDeck.readyState >= 2)) return;

    preloadedTrack = track;
    isStandbyReady = false;

    const markReady = () => {
      if (preloadedTrack && preloadedTrack.id === track.id) {
        isStandbyReady = true;
      }
    };

    standbyDeck.onloadeddata = markReady;
    standbyDeck.oncanplay = markReady;
    standbyDeck.oncanplaythrough = markReady;

    standbyDeck.onerror = () => {
      if (preloadedTrack && preloadedTrack.id === track.id) {
        isStandbyReady = false;
        preloadedTrack = null;
      }
    };

    // Load directly into standby deck; backend deduplication caches head bytes + URL for instant swap
    const streamUrl = `/api/stream?id=${encodeURIComponent(track.id)}&title=${encodeURIComponent(track.title || '')}&artist=${encodeURIComponent(track.artist || '')}`;
    standbyDeck.src = streamUrl;
    standbyDeck.preload = 'auto';
    standbyDeck.volume = sliderToPerceptualVolume(state.volume);
    standbyDeck.load();
    preloadUpcomingLookahead(track);
  }

  // Determine what the upcoming song is and ensure it is preloaded immediately
  function ensureNextTrackPreloaded() {
    const pick = pickNextTrackCandidate();
    if (pick && pick.track) {
      preloadNextTrack(pick.track);
    } else {
      replenishSmartQueue().then(() => {
        const retryPick = pickNextTrackCandidate();
        if (retryPick && retryPick.track) {
          preloadNextTrack(retryPick.track);
        }
      });
    }
  }

  // Record track play to local Recently Listened history
  function recordRecentlyListened(track) {
    if (!track || !track.id) return;
    const cleanItem = {
      id: track.id,
      source: track.source || (state.activeSource || 'youtube'),
      title: track.title || 'Unknown Title',
      artist: track.artist || 'Unknown Artist',
      duration: track.duration || '--:--',
      thumbnail: track.thumbnail || '',
      playedAt: Date.now()
    };
    state.history = [cleanItem, ...state.history.filter(t => t.id !== track.id)].slice(0, 50);
    saveHistory();
    if (state.activeTab === 'history') {
      renderTrackList(state.history, false);
      elements.viewSubtitle.textContent = `${state.history.length} recently played track(s)`;
      if (elements.clearHistoryBtn) elements.clearHistoryBtn.style.display = state.history.length > 0 ? 'inline-block' : 'none';
      if (elements.playlistPlayAllBtn) elements.playlistPlayAllBtn.style.display = state.history.length > 0 ? 'inline-flex' : 'none';
    }
  }

  // Record track play to history & taste profile engine
  function logTrackPlay(track) {
    if (!track || !track.id) return;
    try {
      fetch('/api/history', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          id: track.id,
          title: track.title,
          artist: track.artist,
          source: track.source || 'youtube'
        })
      }).catch(() => {});
    } catch (_) {}
  }

  // Continuously replenish smart autoplay queue in the background (similar genre & vibe)
  function replenishSmartQueue(force = false) {
    if (isFetchingRecommendation && !force) {
      return activeRecPromise || Promise.resolve();
    }
    if (!force && smartAutoplayQueue.length >= 6) {
      return Promise.resolve();
    }

    if (force && smartFetchAbortController) {
      try { smartFetchAbortController.abort(); } catch (_) {}
    }

    smartFetchSeq++;
    const mySeq = smartFetchSeq;
    smartFetchAbortController = new AbortController();
    isFetchingRecommendation = true;

    const run = (async () => {
      try {
        const cur = state.currentTrack;
        if (cur) smartQueueSeedArtist = getPrimaryArtistKey(cur);

        const exclude = Array.from(new Set([
          ...recentPlayedIds,
          ...(cur ? [cur.id] : []),
          ...smartAutoplayQueue.map(t => t.id)
        ])).slice(0, 50).join(',');

        const excludeTitles = Array.from(recentPlayedTitleKeys).slice(-25).join(',');

        const params = new URLSearchParams({
          seed_id: cur ? cur.id : '',
          seed_title: cur ? cur.title : '',
          seed_artist: cur ? cur.artist : '',
          source: state.activeSource || (cur ? cur.source : 'youtube'),
          exclude_ids: exclude,
          exclude_titles: excludeTitles
        });

        const res = await fetch(`/api/recommendations?${params.toString()}`, {
          signal: smartFetchAbortController.signal
        });
        if (mySeq !== smartFetchSeq) return;
        if (res.ok) {
          const data = await res.json();
          if (mySeq !== smartFetchSeq) return;
          if (Array.isArray(data.similar_artists)) {
            currentSimilarArtists = new Set(
              data.similar_artists.map(s => String(s || '').trim().toLowerCase()).filter(Boolean)
            );
          }
          if (data.seed_genre) {
            currentSeedGenre = data.seed_genre;
          }
          const recs = data.recommendations || [];
          if (recs.length > 0) {
            const existingIds = new Set(smartAutoplayQueue.map(t => t.id));
            const currentKey = state.currentTrack ? getSongTitleKey(state.currentTrack.title, state.currentTrack.artist) : '';
            const activeKeys = new Set([...recentPlayedTitleKeys, ...(currentKey ? [currentKey] : [])]);

            for (const r of recs) {
              if (existingIds.has(r.id) || recentPlayedIds.includes(r.id)) continue;
              if (isDuplicateSongTitle(r.title, r.artist, activeKeys)) {
                console.log(`[SmartQueue] Filtered duplicate upload of song: ${r.title}`);
                continue;
              }
              existingIds.add(r.id);
              const rKey = getSongTitleKey(r.title, r.artist);
              if (rKey) activeKeys.add(rKey);
              smartAutoplayQueue.push(r);
            }
            // As soon as matched candidates arrive, preload onto standbyDeck
            committedNextTrack = null;
            ensureNextTrackPreloaded();
          }
        }
      } catch (e) {
        if (!e || e.name !== 'AbortError') {
          console.warn('Smart queue replenishment error:', e);
        }
      } finally {
        if (mySeq === smartFetchSeq) {
          isFetchingRecommendation = false;
          activeRecPromise = null;
        }
      }
    })();

    activeRecPromise = run;
    return run;
  }

  // Instant zero-delay deck swap
  function executeDeckSwapAndPlay(track) {
    currentDeck.pause();
    currentDeck.src = '';
    currentDeck.onloadeddata = null;
    currentDeck.oncanplay = null;
    currentDeck.oncanplaythrough = null;
    currentDeck.onerror = null;

    // Instant swap: standby becomes active
    const oldDeck = currentDeck;
    currentDeck = standbyDeck;
    standbyDeck = oldDeck;

    // Clear standby ready flag & committed reference so the following song starts preloading immediately
    preloadedTrack = null;
    isStandbyReady = false;
    committedNextTrack = null;

    if (state.currentTrack && state.currentTrack.id !== track.id && !isNavigatingHistory) {
      playbackHistoryStack.push(state.currentTrack);
      if (playbackHistoryStack.length > 10) {
        playbackHistoryStack.shift();
      }
    }

    state.currentTrack = track;
    recordRecentlyListened(track);
    currentTrackLogged = false;
    stallCounter = 0;
    lastAudioPosition = 0;
    if (track.id) {
      recentPlayedIds = [track.id, ...recentPlayedIds.filter(id => id !== track.id)].slice(0, 50);
    }
    if (track.title) {
      const songKey = getSongTitleKey(track.title, track.artist);
      if (songKey) recentPlayedTitleKeys.add(songKey);
    }

    updateNowPlayingMeta(track);
    if (elements.progressBar) {
      elements.progressBar.value = 0;
      updateSliderFill(elements.progressBar);
    }
    if (elements.currentTimeLabel) {
      elements.currentTimeLabel.textContent = '0:00';
    }
    elements.pipelineStatus.textContent = track.reason ? `✨ ${track.reason}` : (track.source === 'spotify' ? 'Spotify Direct' : 'YouTube Direct');
    elements.engineBadge.textContent = 'Streaming';
    currentDeck.volume = sliderToPerceptualVolume(state.volume);

    // Begin pre-buffering the next track synchronously right away
    ensureNextTrackPreloaded();
    replenishSmartQueue();

    // Play immediately without buffering pause (audio chunks already in memory!)
    currentDeck.play().then(() => {
      state.isPlaying = true;
      updatePlayPauseButton();
      elements.equalizerVisualizer.style.display = 'flex';
      ensureNextTrackPreloaded();
    }).catch(err => {
      if (err && (err.name === 'AbortError' || err.code === 20)) {
        return;
      }
      if (err && err.name === 'NotAllowedError') {
        console.warn('Playback paused pending user gesture.');
        state.isPlaying = false;
        updatePlayPauseButton();
        elements.pipelineStatus.textContent = 'Click Play to start listening';
        return;
      }
      console.warn('Instant deck play error:', err);
      handleDeckPlaybackError(track);
    });

    updateMediaSession(track);
  }

  // Gracefully handles deck playback error without rapid skips or freezing
  let consecutiveErrorCount = 0;
  let lastErrorTimestamp = 0;

  function handleDeckPlaybackError(track) {
    if (!track) return;
    const now = Date.now();
    if (now - lastErrorTimestamp < 3000) {
      consecutiveErrorCount++;
    } else {
      consecutiveErrorCount = 1;
    }
    lastErrorTimestamp = now;

    if (consecutiveErrorCount > 2) {
      console.warn('[Deck] Rapid playback errors detected. Stopping auto-skip cascade.');
      elements.pipelineStatus.textContent = 'Track unavailable (retry song)';
      state.isPlaying = false;
      updatePlayPauseButton();
      return;
    }

    console.warn(`[Deck] Playback error on track: ${track.title} (${track.id})`);
    elements.pipelineStatus.textContent = 'Finding next playable song...';

    if (preloadedTrack && canSwapStandby(preloadedTrack) && preloadedTrack.id !== track.id) {
      const next = preloadedTrack;
      executeDeckSwapAndPlay(next);
      return;
    }

    setTimeout(() => {
      findAndPlayNextPlayableTrack();
    }, 400);
  }

  // Finds next verified playable candidate and transitions cleanly without skipping
  async function findAndPlayNextPlayableTrack() {
    elements.pipelineStatus.textContent = 'Finding playable track...';

    // 1. Consume from smart queue
    while (smartAutoplayQueue.length > 0) {
      const cand = smartAutoplayQueue.shift();
      if (cand && (!state.currentTrack || cand.id !== state.currentTrack.id)) {
        playTrackImmediately(cand);
        replenishSmartQueue();
        return;
      }
    }

    // 2. Fetch fresh recommendations
    await replenishSmartQueue(true);
    while (smartAutoplayQueue.length > 0) {
      const cand = smartAutoplayQueue.shift();
      if (cand && (!state.currentTrack || cand.id !== state.currentTrack.id)) {
        playTrackImmediately(cand);
        replenishSmartQueue();
        return;
      }
    }

    // 3. Fallback to active discover / category tracks (NEVER hijack into Liked Songs!)
    if (state.discoverData && state.discoverData.categories) {
      const activeCat = state.discoverData.categories[state.activeCategory]?.tracks || [];
      const pool = activeCat.length > 0 ? activeCat : Object.values(state.discoverData.categories).flatMap(c => c.tracks || []);
      for (const cand of pool) {
        if (!cand.unplayable && !deadTracksSet.has(cand.id) && (!state.currentTrack || cand.id !== state.currentTrack.id)) {
          cand.reason = 'Discovery Radio';
          playTrackImmediately(cand);
          replenishSmartQueue();
          return;
        }
      }
    }

    // 4. Fallback to current list
    for (const cand of state.currentList) {
      if (cand && (!state.currentTrack || cand.id !== state.currentTrack.id) && !deadTracksSet.has(cand.id)) {
        playTrackImmediately(cand);
        replenishSmartQueue();
        return;
      }
    }
  }

  // Autonomous Smart Autoplay Trigger (Instantaneous 0ms switch + non-stop playback)
  async function triggerSmartAutoplay() {
    // 1. Consume from preloaded smart buffer if ready and strictly matching active platform
    if (preloadedTrack && canSwapStandby(preloadedTrack) && !preloadedTrack.unplayable && !deadTracksSet.has(preloadedTrack.id) && (!preloadedTrack.source || preloadedTrack.source === state.activeSource)) {
      const next = preloadedTrack;
      if (smartAutoplayQueue.length > 0 && smartAutoplayQueue[0].id === next.id) {
        smartAutoplayQueue.shift();
      }
      executeDeckSwapAndPlay(next);
      return;
    }

    while (smartAutoplayQueue.length > 0) {
      const next = smartAutoplayQueue.shift();
      if (!next.unplayable && !deadTracksSet.has(next.id) && (!next.source || next.source === state.activeSource)) {
        playTrackImmediately(next);
        replenishSmartQueue();
        return;
      }
    }

    // 2. If queue is dry, wait on an in-flight rec fetch for this artist or fetch fresh on-the-fly
    elements.pipelineStatus.textContent = '✨ Finding next track...';
    const curSeedKey = getPrimaryArtistKey(state.currentTrack);
    if (isFetchingRecommendation && activeRecPromise && smartQueueSeedArtist === curSeedKey) {
      await activeRecPromise;
    }
    if (smartAutoplayQueue.length === 0) {
      await replenishSmartQueue(true);
    }

    while (smartAutoplayQueue.length > 0) {
      const next = smartAutoplayQueue.shift();
      if (!next.unplayable && !deadTracksSet.has(next.id) && (!next.source || next.source === state.activeSource)) {
        playTrackImmediately(next);
        replenishSmartQueue();
        return;
      }
    }

    // 3. Fallback: Category or current list tracks strictly matching active platform (weighted by similarity)
    if (state.discoverData && state.discoverData.categories) {
      const activeCat = state.discoverData.categories[state.activeCategory]?.tracks || [];
      const pool = activeCat.length > 0 ? activeCat : Object.values(state.discoverData.categories).flatMap(c => c.tracks || []);
      const candidates = pool.filter(c => (!c.source || c.source === state.activeSource) && (!state.currentTrack || c.id !== state.currentTrack.id) && !deadTracksSet.has(c.id));
      if (candidates.length > 0) {
        const cand = pickSmartShuffleFromPool(candidates) || candidates[Math.floor(Math.random() * candidates.length)];
        cand.reason = 'Category Radio';
        playTrackImmediately(cand);
        replenishSmartQueue();
        return;
      }
    }

    if (state.currentList && state.currentList.length > 0) {
      for (const cand of state.currentList) {
        if (!cand.unplayable && !deadTracksSet.has(cand.id) && (!cand.source || cand.source === state.activeSource) && (!state.currentTrack || cand.id !== state.currentTrack.id)) {
          playTrackImmediately(cand);
          replenishSmartQueue();
          return;
        }
      }
    }
  }

  function playTrackImmediately(track, options = {}) {
    if (!track || !track.id) return;
    consecutiveErrorCount = 0;

    // If the requested track was already preloaded on standbyDeck, execute instant deck swap!
    if (canSwapStandby(track)) {
      executeDeckSwapAndPlay(track);
      return;
    }

    const newArtistKey = getPrimaryArtistKey(track);
    const seedChanged = Boolean(
      options.fromUserClick ||
      (smartQueueSeedArtist && newArtistKey && newArtistKey !== smartQueueSeedArtist)
    );

    if (seedChanged) {
      smartAutoplayQueue = [];
      smartQueueSeedArtist = newArtistKey;
      currentSimilarArtists.clear();
      currentSeedGenre = 'unknown';
    }

    preloadedTrack = null;
    isStandbyReady = false;
    committedNextTrack = null;

    if (state.currentTrack && state.currentTrack.id !== track.id && !isNavigatingHistory) {
      playbackHistoryStack.push(state.currentTrack);
      if (playbackHistoryStack.length > 10) {
        playbackHistoryStack.shift();
      }
    }

    state.currentTrack = track;
    recordRecentlyListened(track);
    currentTrackLogged = false;
    stallCounter = 0;
    lastAudioPosition = 0;

    if (track.id) {
      recentPlayedIds = [track.id, ...recentPlayedIds.filter(id => id !== track.id)].slice(0, 50);
    }
    if (track.title) {
      const songKey = getSongTitleKey(track.title, track.artist);
      if (songKey) recentPlayedTitleKeys.add(songKey);
    }

    updateNowPlayingMeta(track);
    if (elements.progressBar) {
      elements.progressBar.value = 0;
      updateSliderFill(elements.progressBar);
    }
    if (elements.currentTimeLabel) {
      elements.currentTimeLabel.textContent = '0:00';
    }

    const streamUrl = `/api/stream?id=${encodeURIComponent(track.id)}&title=${encodeURIComponent(track.title || '')}&artist=${encodeURIComponent(track.artist || '')}`;
    elements.pipelineStatus.textContent = track.reason ? `✨ ${track.reason}` : 'Streaming direct...';
    elements.engineBadge.textContent = 'Streaming';

    currentDeck.src = streamUrl;
    currentDeck.volume = sliderToPerceptualVolume(state.volume);

    // Fetch fresh vibe-matched recommendations on seed change, or immediately preload from list/radio
    if (seedChanged) {
      replenishSmartQueue(true);
    } else {
      ensureNextTrackPreloaded();
      replenishSmartQueue();
    }

    currentDeck.play().then(() => {
      state.isPlaying = true;
      updatePlayPauseButton();
      if (track.reason) {
        elements.pipelineStatus.textContent = `✨ ${track.reason}`;
      } else {
        elements.pipelineStatus.textContent = track.source === 'spotify' ? 'Spotify Direct' : 'YouTube Direct';
      }
      elements.equalizerVisualizer.style.display = 'flex';
      ensureNextTrackPreloaded();
    }).catch(err => {
      // AbortError is triggered when another track is selected or user skips — do NOT cascade as error!
      if (err && (err.name === 'AbortError' || err.code === 20)) {
        return;
      }
      if (err && err.name === 'NotAllowedError') {
        console.warn('Playback paused pending user gesture.');
        state.isPlaying = false;
        updatePlayPauseButton();
        elements.pipelineStatus.textContent = 'Click Play to start listening';
        return;
      }
      console.warn('Playback start error:', err);
      handleDeckPlaybackError(track);
    });

    updateMediaSession(track);
  }

  function updateNowPlayingMeta(track) {
    elements.trackCover.src = track.thumbnail || 'https://images.unsplash.com/photo-1614613535308-eb5fbd3d2c17?w=100&q=80';
    elements.trackName.textContent = track.title || 'Unknown Title';
    elements.trackArtist.textContent = track.artist || 'Unknown Artist';
    elements.trackSourceTag.textContent = track.source === 'spotify' ? 'SP' : 'YT';
    elements.trackSourceTag.style.color = track.source === 'spotify' ? 'var(--accent-sp)' : 'var(--accent-yt)';

    updateNowPlayingLikeBtn();

    // Update active row visual in current list
    const rows = elements.trackListContainer.querySelectorAll('.track-row');
    rows.forEach(r => {
      if (r.getAttribute('data-id') === track.id) {
        r.classList.add('now-playing');
      } else {
        r.classList.remove('now-playing');
      }
    });
  }

  function togglePlayPause() {
    if (!state.currentTrack) {
      if (state.currentList.length > 0) {
        playTrackImmediately(state.currentList[0]);
      }
      return;
    }

    if (elements.audioEngine.paused) {
      elements.audioEngine.play();
      state.isPlaying = true;
      elements.equalizerVisualizer.style.display = 'flex';
    } else {
      elements.audioEngine.pause();
      state.isPlaying = false;
      elements.equalizerVisualizer.style.display = 'none';
    }
    updatePlayPauseButton();
  }

  function updatePlayPauseButton() {
    if (state.isPlaying) {
      elements.playIcon.style.display = 'none';
      elements.pauseIcon.style.display = 'block';
    } else {
      elements.playIcon.style.display = 'block';
      elements.pauseIcon.style.display = 'none';
    }
  }

  function playNextTrack() {
    const pick = pickNextTrackCandidate();
    if (pick && pick.track) {
      const nextTrack = pick.track;
      if (pick.source === 'queue') {
        const qIdx = state.queue.findIndex(t => t.id === nextTrack.id);
        if (qIdx !== -1) state.queue.splice(qIdx, 1);
        updateQueueUI();
      } else if (pick.source === 'smart') {
        const sIdx = smartAutoplayQueue.findIndex(t => t.id === nextTrack.id);
        if (sIdx !== -1) smartAutoplayQueue.splice(sIdx, 1);
      }

      committedNextTrack = null;
      if (canSwapStandby(nextTrack)) {
        executeDeckSwapAndPlay(nextTrack);
      } else {
        playTrackImmediately(nextTrack);
      }
      return;
    }

    // Fallback: Intelligent Autoplay
    triggerSmartAutoplay();
  }

  function playPrevTrack() {
    if (currentDeck.currentTime > 3) {
      currentDeck.currentTime = 0;
      return;
    }

    // 1. Pop from the 10-track history stack (remembers last 10 played songs in true LIFO order)
    if (playbackHistoryStack.length > 0) {
      const prevTrack = playbackHistoryStack.pop();
      if (prevTrack && prevTrack.id) {
        isNavigatingHistory = true;
        playTrackImmediately(prevTrack);
        isNavigatingHistory = false;
        return;
      }
    }

    // 2. Otherwise step backward in currentList
    if (state.currentList && state.currentList.length > 0) {
      const curIdx = state.currentList.findIndex(t => t.id === state.currentTrack?.id);
      if (curIdx > 0) {
        for (let i = curIdx - 1; i >= 0; i--) {
          const cand = state.currentList[i];
          if (!cand.unplayable && !deadTracksSet.has(cand.id)) {
            playTrackImmediately(cand);
            return;
          }
        }
      } else if (state.isLooping && state.currentList.length > 0) {
        playTrackImmediately(state.currentList[state.currentList.length - 1]);
        return;
      }
    }

    // 3. Fallback: restart track from 0
    currentDeck.currentTime = 0;
  }

  // Perceptual exponential volume curve (gamma = 2.2)
  // Maps linear 0-100 slider into perceptual human hearing curve
  // Prevents jumping to loud volumes at low slider values and spreads volume control evenly
  function sliderToPerceptualVolume(val) {
    const norm = Math.max(0, Math.min(100, val)) / 100.0;
    return Math.pow(norm, 2.2);
  }

  function setVolume(val) {
    state.volume = Math.max(0, Math.min(100, val));
    const gain = sliderToPerceptualVolume(state.volume);
    deckA.volume = gain;
    deckB.volume = gain;
    if (elements.volumeBar) {
      elements.volumeBar.value = state.volume;
      updateSliderFill(elements.volumeBar);
    }

    if (state.volume === 0) {
      state.isMuted = true;
    } else {
      state.isMuted = false;
    }
  }

  function toggleMute() {
    if (state.isMuted) {
      state.isMuted = false;
      setVolume(state.previousVolume || 80);
    } else {
      state.previousVolume = state.volume;
      state.isMuted = true;
      setVolume(0);
    }
  }

  // Windows Media Overlay Integration (MediaSession API)
  function updateMediaSession(track) {
    if ('mediaSession' in navigator) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: track.title,
        artist: track.artist,
        album: 'Lightning Music',
        artwork: [
          { src: track.thumbnail, sizes: '512x512', type: 'image/jpeg' }
        ]
      });

      navigator.mediaSession.setActionHandler('play', () => togglePlayPause());
      navigator.mediaSession.setActionHandler('pause', () => togglePlayPause());
      navigator.mediaSession.setActionHandler('previoustrack', () => playPrevTrack());
      navigator.mediaSession.setActionHandler('nexttrack', () => playNextTrack());
      navigator.mediaSession.setActionHandler('seekto', (details) => {
        if (details.seekTime && elements.audioEngine.duration) {
          elements.audioEngine.currentTime = details.seekTime;
        }
      });
    }
  }

  // Audio Engine Event Listeners (Dual-Deck Setup)
  function initAudioEngineEvents() {
    function setupDeck(deck) {
      deck.addEventListener('play', () => {
        if (deck !== currentDeck) return;
        state.isPlaying = true;
        updatePlayPauseButton();
        elements.equalizerVisualizer.style.display = 'flex';
        elements.pipelineStatus.textContent = 'Playing';
      });

      deck.addEventListener('pause', () => {
        if (deck !== currentDeck) return;
        state.isPlaying = false;
        updatePlayPauseButton();
        elements.equalizerVisualizer.style.display = 'none';
        elements.pipelineStatus.textContent = 'Paused';
      });

      deck.addEventListener('waiting', () => {
        if (deck !== currentDeck) return;
        elements.pipelineStatus.textContent = 'Buffering...';
      });

      deck.addEventListener('playing', () => {
        if (deck !== currentDeck) return;
        elements.pipelineStatus.textContent = 'Playing';
      });

      deck.addEventListener('timeupdate', () => {
        if (deck !== currentDeck || state.isScrubbing) return;
        const cur = deck.currentTime || 0;
        const dur = deck.duration || 0;

        // Smart taste logging after 10 seconds of listening
        if (cur >= 10 && !currentTrackLogged && state.currentTrack) {
          currentTrackLogged = true;
          logTrackPlay(state.currentTrack);
        }

        // Proactively preload upcoming track as soon as current track plays (at >= 15% or 20s)
        if (dur > 0 && (cur / dur >= 0.15 || cur >= 20)) {
          ensureNextTrackPreloaded();
        }

        elements.currentTimeLabel.textContent = formatTime(cur);
        if (dur > 0) {
          elements.totalTimeLabel.textContent = formatTime(dur);
          elements.progressBar.value = (cur / dur) * 100;
          updateSliderFill(elements.progressBar);
        }
      });

      deck.addEventListener('ended', () => {
        if (deck !== currentDeck) return;
        if (state.isLooping && state.currentTrack) {
          deck.currentTime = 0;
          deck.play().catch(() => {});
        } else {
          playNextTrack();
        }
      });

      deck.addEventListener('error', (e) => {
        if (deck !== currentDeck) return;
        if (deck.error && deck.error.code === 1) {
          // MEDIA_ERR_ABORTED - normal during track transition or seek
          return;
        }
        handleDeckPlaybackError(state.currentTrack);
      });
    }

    setupDeck(deckA);
    setupDeck(deckB);

    // Active Watchdog to prevent music stopping on long sessions
    if (playbackWatchdogTimer) clearInterval(playbackWatchdogTimer);
    playbackWatchdogTimer = setInterval(() => {
      if (!state.isPlaying || state.isScrubbing || !state.currentTrack) return;
      const cur = currentDeck.currentTime || 0;
      const dur = currentDeck.duration || 0;

      // 1. End-of-track freeze detection: Audio within 0.8s of end without 'ended' event firing
      if (dur > 3 && cur >= dur - 0.8) {
        playNextTrack();
        return;
      }

      // 2. Buffer freeze / stall detection: ONLY if track was actively progressing (cur > 0.5) and stalled for > 12s
      if (!currentDeck.paused && cur > 0.5 && Math.abs(cur - lastAudioPosition) < 0.05) {
        stallCounter++;
        if (stallCounter === 5) {
          try { currentDeck.currentTime += 0.2; currentDeck.play().catch(() => {}); } catch (_) {}
        } else if (stallCounter >= 12) {
          stallCounter = 0;
          playNextTrack();
        }
      } else {
        stallCounter = 0;
      }
      lastAudioPosition = cur;
    }, 1000);
  }

  // Setup Global Keyboard & UI Event Listeners
  function initEventListeners() {
    initAudioEngineEvents();

    // Source Picker Buttons beside search bar
    elements.sourceBtnYouTube.addEventListener('click', () => setSource('youtube'));
    elements.sourceBtnSpotify.addEventListener('click', () => setSource('spotify'));

    // Search events & Live Suggestions Popup
    elements.searchSubmitBtn.addEventListener('click', () => {
      executeSearch(elements.searchInput.value.trim());
    });

    if (elements.searchBox) {
      elements.searchBox.addEventListener('click', (e) => {
        if (!e.target.closest('button') && document.activeElement !== elements.searchInput) {
          elements.searchInput.focus();
        }
      });
    }

    elements.searchInput.addEventListener('keydown', (e) => {
      const dropdownVisible = elements.searchDropdown && elements.searchDropdown.style.display !== 'none';
      if (e.key === 'ArrowDown' && dropdownVisible && searchSuggestResults.length > 0) {
        e.preventDefault();
        searchSuggestActiveIndex = (searchSuggestActiveIndex + 1) % searchSuggestResults.length;
        updateSearchDropdownHighlight();
        return;
      }
      if (e.key === 'ArrowUp' && dropdownVisible && searchSuggestResults.length > 0) {
        e.preventDefault();
        searchSuggestActiveIndex = searchSuggestActiveIndex <= 0 ? searchSuggestResults.length - 1 : searchSuggestActiveIndex - 1;
        updateSearchDropdownHighlight();
        return;
      }
      if (e.key === 'Escape') {
        hideSearchDropdown();
        return;
      }
      if (e.key === 'Enter') {
        if (dropdownVisible && searchSuggestActiveIndex >= 0 && searchSuggestResults[searchSuggestActiveIndex]) {
          e.preventDefault();
          const chosen = searchSuggestResults[searchSuggestActiveIndex];
          hideSearchDropdown();
          state.isSearchActive = true;
          state.playbackContext = 'search';
          playTrackImmediately(chosen, { fromUserClick: true });
          return;
        }
        executeSearch(elements.searchInput.value.trim());
      }
    });

    elements.searchInput.addEventListener('input', () => {
      const val = elements.searchInput.value;
      elements.searchClearBtn.style.display = val ? 'block' : 'none';

      if (searchSuggestTimer) {
        clearTimeout(searchSuggestTimer);
        searchSuggestTimer = null;
      }

      const trimmed = val.trim();
      if (!trimmed || trimmed.length < 2 || trimmed.startsWith('http://') || trimmed.startsWith('https://')) {
        if (searchSuggestAbortController) {
          try { searchSuggestAbortController.abort(); } catch (err) {}
        }
        hideSearchDropdown();
        return;
      }

      searchSuggestTimer = setTimeout(() => {
        fetchSearchSuggestions(trimmed);
      }, 220);
    });

    elements.searchInput.addEventListener('focus', () => {
      const trimmed = elements.searchInput.value.trim();
      if (trimmed.length >= 2 && !trimmed.startsWith('http')) {
        fetchSearchSuggestions(trimmed);
      }
    });

    document.addEventListener('click', (e) => {
      if (!e.target.closest('#searchBoxWrap')) {
        hideSearchDropdown();
      }
    });

    elements.searchClearBtn.addEventListener('click', () => {
      elements.searchInput.value = '';
      elements.searchClearBtn.style.display = 'none';
      hideSearchDropdown();
      if (searchSuggestAbortController) {
        try { searchSuggestAbortController.abort(); } catch (err) {}
      }
      loadPopularTracks();
    });

    // Navigation Tab Switching
    elements.navItems.forEach(item => {
      item.addEventListener('click', () => {
        switchTab(item.dataset.tab);
      });
    });

    elements.clearQueueBtn.addEventListener('click', clearQueue);

    if (elements.clearHistoryBtn) {
      elements.clearHistoryBtn.addEventListener('click', () => {
        if (!state.history || state.history.length === 0) return;
        if (confirm('Clear all recently listened songs?')) {
          state.history = [];
          saveHistory();
          renderTrackList([], false);
          elements.viewSubtitle.textContent = '0 recently played track(s)';
          elements.clearHistoryBtn.style.display = 'none';
          elements.playlistPlayAllBtn.style.display = 'none';
        }
      });
    }

    // Play All from Playlist / Liked Songs
    if (elements.playlistPlayAllBtn) {
      elements.playlistPlayAllBtn.addEventListener('click', handlePlayAll);
    }

    // Delete Current Custom Playlist
    if (elements.deletePlaylistBtn) {
      elements.deletePlaylistBtn.addEventListener('click', () => {
        if (state.activeTab && state.activeTab.startsWith('pl_')) {
          const pl = state.playlists.find(p => p.id === state.activeTab);
          if (pl && confirm(`Delete playlist "${pl.name}"?`)) {
            deletePlaylist(pl.id);
          }
        }
      });
    }

    // Now Playing Like Button
    if (elements.nowPlayingLikeBtn) {
      elements.nowPlayingLikeBtn.addEventListener('click', () => {
        if (state.currentTrack) {
          toggleLikeTrack(state.currentTrack);
        }
      });
    }

    // Sidebar Create Playlist Button
    if (elements.sidebarCreatePlaylistBtn) {
      elements.sidebarCreatePlaylistBtn.addEventListener('click', openCreatePlaylistModal);
    }

    // Create Playlist Modal Controls
    if (elements.closeCreatePlaylistModal) {
      elements.closeCreatePlaylistModal.addEventListener('click', closeCreatePlaylistModal);
    }
    if (elements.cancelCreatePlaylistBtn) {
      elements.cancelCreatePlaylistBtn.addEventListener('click', closeCreatePlaylistModal);
    }
    if (elements.confirmCreatePlaylistBtn) {
      elements.confirmCreatePlaylistBtn.addEventListener('click', handleConfirmCreatePlaylist);
    }
    if (elements.playlistNameInput) {
      elements.playlistNameInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') handleConfirmCreatePlaylist();
        if (e.key === 'Escape') closeCreatePlaylistModal();
      });
    }

    // Add To Playlist Modal Controls
    if (elements.closeAddToPlaylistModal) {
      elements.closeAddToPlaylistModal.addEventListener('click', closeAddToPlaylistModal);
    }
    if (elements.modalDoneBtn) {
      elements.modalDoneBtn.addEventListener('click', closeAddToPlaylistModal);
    }
    if (elements.modalNewPlaylistBtn) {
      elements.modalNewPlaylistBtn.addEventListener('click', () => {
        closeAddToPlaylistModal();
        openCreatePlaylistModal();
      });
    }

    // Custom In-App Window Controls
    if (elements.winMinBtn) {
      elements.winMinBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        fetch('/api/window/minimize', { method: 'POST' }).catch(() => {});
      });
    }

    if (elements.winMaxBtn) {
      elements.winMaxBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        fetch('/api/window/maximize', { method: 'POST' }).catch(() => {});
      });
    }

    if (elements.winCloseBtn) {
      elements.winCloseBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        fetch('/api/window/close', { method: 'POST' }).catch(() => {});
      });
    }

    // Top Header Dragging: allow dragging anywhere in header (brand, status pill, empty bar)
    // EXCEPT inside the search box, dropdown, buttons, and window controls so users can highlight/delete text freely.
    let isHeaderDragging = false;
    if (elements.topNav) {
      elements.topNav.addEventListener('mousedown', (e) => {
        if (
          e.button !== 0 ||
          e.target.closest('.search-box-wrap, .search-box, .search-dropdown, button, input, textarea, select, .window-controls')
        ) {
          e.stopPropagation();
          return;
        }
        isHeaderDragging = true;
        if (!window.pywebview) {
          fetch('/api/window/drag', { method: 'POST' }).catch(() => {});
        }
      });

      elements.topNav.addEventListener('dblclick', (e) => {
        if (e.target.closest('.search-box-wrap, .search-box, .search-dropdown, button, input, textarea, select, .window-controls')) {
          return;
        }
        fetch('/api/window/maximize', { method: 'POST' }).catch(() => {});
      });
    }

    // Player Controls
    elements.playPauseBtn.addEventListener('click', togglePlayPause);
    let isSkippingTrack = false;
    elements.nextBtn.addEventListener('click', () => {
      if (isSkippingTrack) return;
      isSkippingTrack = true;
      setTimeout(() => { isSkippingTrack = false; }, 350);
      playNextTrack();
    });
    elements.prevBtn.addEventListener('click', () => {
      if (isSkippingTrack) return;
      isSkippingTrack = true;
      setTimeout(() => { isSkippingTrack = false; }, 350);
      playPrevTrack();
    });

    elements.shuffleBtn.addEventListener('click', () => {
      state.isShuffling = !state.isShuffling;
      elements.shuffleBtn.classList.toggle('active', state.isShuffling);
      committedNextTrack = null;
      ensureNextTrackPreloaded();
    });

    elements.loopBtn.addEventListener('click', () => {
      state.isLooping = !state.isLooping;
      elements.loopBtn.classList.toggle('active', state.isLooping);
      committedNextTrack = null;
      ensureNextTrackPreloaded();
    });

    // Scrubber
    elements.progressBar.addEventListener('mousedown', () => { state.isScrubbing = true; });
    elements.progressBar.addEventListener('touchstart', () => { state.isScrubbing = true; });

    elements.progressBar.addEventListener('input', (e) => {
      const pct = parseFloat(e.target.value) || 0;
      if (elements.progressFill) elements.progressFill.style.width = pct + '%';
      const dur = elements.audioEngine.duration || 0;
      if (dur > 0 && isFinite(dur)) {
        const target = (pct / 100) * dur;
        elements.currentTimeLabel.textContent = formatTime(target);
      }
    });

    elements.progressBar.addEventListener('change', (e) => {
      const pct = parseFloat(e.target.value) || 0;
      if (elements.progressFill) elements.progressFill.style.width = pct + '%';
      const dur = elements.audioEngine.duration || 0;
      if (dur > 0 && isFinite(dur)) {
        const target = (pct / 100) * dur;
        elements.audioEngine.currentTime = target;
      }
      state.isScrubbing = false;
    });

    // Global release to guarantee scrubber & header drag state never lock up
    window.addEventListener('mouseup', () => {
      state.isScrubbing = false;
      isHeaderDragging = false;
    });
    window.addEventListener('mousemove', (e) => {
      if (window.pywebview && isHeaderDragging && e.buttons === 0) {
        isHeaderDragging = false;
        window.dispatchEvent(new MouseEvent('mouseup'));
      }
    });
    window.addEventListener('touchend', () => {
      state.isScrubbing = false;
      isHeaderDragging = false;
    });

    // Category Pill Bar: Lock vertical scroll to 0 and redirect mouse wheel horizontally
    if (elements.categoryPillBar) {
      elements.categoryPillBar.scrollTop = 0;
      elements.categoryPillBar.addEventListener('scroll', () => {
        if (elements.categoryPillBar.scrollTop !== 0) {
          elements.categoryPillBar.scrollTop = 0;
        }
      });
      elements.categoryPillBar.addEventListener('wheel', (e) => {
        if (e.deltaY !== 0) {
          e.preventDefault();
          elements.categoryPillBar.scrollLeft += e.deltaY;
        }
      }, { passive: false });
    }

    // Volume
    elements.volumeBar.addEventListener('input', (e) => {
      const vol = parseInt(e.target.value, 10);
      if (elements.volumeFill) elements.volumeFill.style.width = vol + '%';
      setVolume(vol);
    });

    elements.muteBtn.addEventListener('click', toggleMute);
  }

  // Modal & Playlist Action Handlers
  function openCreatePlaylistModal() {
    if (!elements.createPlaylistModal) return;
    elements.createPlaylistModal.style.display = 'flex';
    elements.playlistNameInput.value = '';
    setTimeout(() => elements.playlistNameInput.focus(), 50);
  }

  function closeCreatePlaylistModal() {
    if (!elements.createPlaylistModal) return;
    elements.createPlaylistModal.style.display = 'none';
    elements.playlistNameInput.value = '';
  }

  function handleConfirmCreatePlaylist() {
    const name = elements.playlistNameInput.value.trim();
    if (!name) return;
    const pl = createPlaylist(name);
    closeCreatePlaylistModal();
    if (pl) {
      // If we opened this while trying to add a track, add it to the newly created playlist!
      if (state.modalTargetTrack) {
        addTrackToPlaylist(pl.id, state.modalTargetTrack);
      }
      switchTab(pl.id);
    }
  }

  function openAddToPlaylistModal(track) {
    if (!elements.addToPlaylistModal || !track) return;
    state.modalTargetTrack = track;

    // Render Track Preview
    elements.modalTargetTrackSummary.innerHTML = `
      <img src="${track.thumbnail || 'https://images.unsplash.com/photo-1614613535308-eb5fbd3d2c17?w=100&q=80'}" alt="Cover">
      <div class="target-track-info">
        <div class="target-track-title">${track.title}</div>
        <div class="target-track-artist">${track.artist} • <span style="color: ${track.source === 'spotify' ? 'var(--accent-sp)' : 'var(--accent-yt)'}">${track.source.toUpperCase()}</span></div>
      </div>
    `;

    renderModalPlaylistOptions();
    elements.addToPlaylistModal.style.display = 'flex';
  }

  function closeAddToPlaylistModal() {
    if (!elements.addToPlaylistModal) return;
    elements.addToPlaylistModal.style.display = 'none';
    state.modalTargetTrack = null;
  }

  function renderModalPlaylistOptions() {
    if (!elements.modalPlaylistSelectList || !state.modalTargetTrack) return;
    elements.modalPlaylistSelectList.innerHTML = '';

    const track = state.modalTargetTrack;

    // 1. Liked Songs Row
    const isLiked = isTrackLiked(track.id);
    const likedRow = document.createElement('div');
    likedRow.className = `playlist-select-row ${isLiked ? 'in-playlist' : ''}`;
    likedRow.innerHTML = `
      <div style="display: flex; align-items: center; gap: 8px;">
        <span style="color: #ec4899; font-size: 1.1rem;">♥</span>
        <span class="playlist-select-name">Liked Songs</span>
      </div>
      <span class="playlist-select-status">${isLiked ? '✓ Saved' : '+ Save'}</span>
    `;
    likedRow.addEventListener('click', () => {
      toggleLikeTrack(track);
      renderModalPlaylistOptions();
    });
    elements.modalPlaylistSelectList.appendChild(likedRow);

    // 2. Custom Playlists
    if (state.playlists.length === 0) {
      const emptyNotice = document.createElement('div');
      emptyNotice.style.cssText = 'font-size: 0.8rem; color: var(--text-dim); padding: 8px 0; font-style: italic;';
      emptyNotice.textContent = 'No custom playlists yet. Click "+ Create New Playlist" below.';
      elements.modalPlaylistSelectList.appendChild(emptyNotice);
      return;
    }

    state.playlists.forEach(pl => {
      const inPl = pl.tracks && pl.tracks.some(t => t.id === track.id);
      const row = document.createElement('div');
      row.className = `playlist-select-row ${inPl ? 'in-playlist' : ''}`;
      row.innerHTML = `
        <div style="display: flex; align-items: center; gap: 8px;">
          <span style="color: var(--accent-cyan); font-size: 0.9rem;">♫</span>
          <span class="playlist-select-name">${pl.name}</span>
        </div>
        <span class="playlist-select-status">${inPl ? '✓ Added' : '+ Add'}</span>
      `;
      row.addEventListener('click', () => {
        toggleTrackInPlaylist(pl.id, track);
        renderModalPlaylistOptions();
        // If currently on this playlist tab, re-render
        if (state.activeTab === pl.id) {
          renderTrackList(pl.tracks, false, false, pl.id);
        }
      });
      elements.modalPlaylistSelectList.appendChild(row);
    });
  }

  function handlePlayAll() {
    let list = [];
    if (state.activeTab === 'liked') {
      list = state.likedSongs;
      state.playbackContext = 'liked';
    } else if (state.activeTab === 'history') {
      list = state.history;
      state.playbackContext = 'history';
    } else if (state.activeTab && state.activeTab.startsWith('pl_')) {
      const pl = state.playlists.find(p => p.id === state.activeTab);
      if (pl) list = pl.tracks;
      state.playbackContext = 'playlist';
    }

    if (!list || list.length === 0) return;

    // Load subsequent tracks into manual queue and play track 0
    state.queue = list.slice(1).map(t => ({ ...t }));
    updateQueueUI();
    playTrackImmediately(list[0]);
  }

  // Boot Application
  function init() {
    loadSavedData();
    initEventListeners();
    setVolume(state.volume);
    loadPopularTracks();

    // Initialize slider fills via top-level updateSliderFill
    if (elements.progressBar) {
      elements.progressBar.value = 0;
      updateSliderFill(elements.progressBar);
    }
    if (elements.volumeBar) {
      updateSliderFill(elements.volumeBar);
    }

    // Heartbeat to keep backend server alive while app window is open
    setInterval(() => {
      fetch('/api/heartbeat').catch(() => {});
    }, 2000);

    // Auto-Updater Check and Interactive Banner
    const updateBanner = document.getElementById('updateBanner');
    const updateBannerTitle = document.getElementById('updateBannerTitle');
    const updateBannerSub = document.getElementById('updateBannerSub');
    const updateDismissBtn = document.getElementById('updateDismissBtn');
    const updateApplyBtn = document.getElementById('updateApplyBtn');
    const updateProgressWrap = document.getElementById('updateProgressWrap');
    const updateProgressBar = document.getElementById('updateProgressBar');

    let isUpdating = false;

    async function pollUpdateStatus() {
      if (isUpdating) return;
      try {
        const res = await fetch('/api/update_status');
        const data = await res.json();
        if (data.update_available && !data.downloading) {
          updateBannerTitle.textContent = `⚡ Update v${data.latest_version} Available!`;
          updateBannerSub.textContent = data.changelog ? (data.changelog.slice(0, 75) + '...') : 'A new update is ready to install.';
          updateBanner.style.display = 'flex';
        }
      } catch (e) {}
    }

    if (updateDismissBtn) {
      updateDismissBtn.addEventListener('click', () => {
        updateBanner.style.display = 'none';
      });
    }

    if (updateApplyBtn) {
      updateApplyBtn.addEventListener('click', async () => {
        isUpdating = true;
        updateApplyBtn.disabled = true;
        updateDismissBtn.style.display = 'none';
        updateApplyBtn.textContent = 'Updating...';
        updateProgressWrap.style.display = 'block';

        try {
          await fetch('/api/trigger_update');
          const progressInterval = setInterval(async () => {
            try {
              const res = await fetch('/api/update_status');
              const data = await res.json();
              if (data.downloading) {
                updateProgressBar.style.width = `${data.progress || 0}%`;
                updateBannerSub.textContent = `Downloading update... ${data.progress}%`;
              } else if (data.ready_to_restart) {
                clearInterval(progressInterval);
                updateProgressBar.style.width = '100%';
                updateBannerTitle.textContent = '⚡ Restarting...';
                updateBannerSub.textContent = 'Applying updates and reopening Lightning Player!';
              } else if (data.error) {
                clearInterval(progressInterval);
                isUpdating = false;
                updateApplyBtn.disabled = false;
                updateDismissBtn.style.display = 'inline-block';
                updateApplyBtn.textContent = 'Retry';
                updateBannerSub.textContent = `Update failed: ${data.error}`;
              }
            } catch (err) {}
          }, 400);
        } catch (e) {
          isUpdating = false;
          updateApplyBtn.disabled = false;
          updateDismissBtn.style.display = 'inline-block';
          updateApplyBtn.textContent = 'Retry';
        }
      });
    }

    // Check updates 3s after boot, then every 10 minutes
    setTimeout(pollUpdateStatus, 3000);
    setInterval(pollUpdateStatus, 600000);

    // Send shutdown beacon when window is closed
    window.addEventListener('beforeunload', () => {
      try {
        navigator.sendBeacon('/api/shutdown');
      } catch (e) {}
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
