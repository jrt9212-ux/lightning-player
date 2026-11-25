#!/usr/bin/env python3
"""
app.py - Standalone Desktop Launcher for TubeFast
Dual-source streaming architecture:
- YouTube mode: searches YouTube's open catalog (includes remixes, leaks, live versions)
- Spotify mode: searches official commercial release catalog (Spotify/Apple Music library)
Zero whole-song disk downloads. 100% in-memory streaming audio.
"""
import http.server
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
import gc
import ctypes
import concurrent.futures
from collections import OrderedDict, deque
import requests
from requests.adapters import HTTPAdapter

# Configure Microsoft Edge WebView2 for minimal RAM footprint (<150MB total)
if "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS" not in os.environ:
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        "--autoplay-policy=no-user-gesture-required "
        "--renderer-process-limit=1 "
        "--js-flags=--max-old-space-size=96 "
        "--disable-gpu-shader-disk-cache "
        "--disable-background-networking "
        "--disable-component-update "
        "--disable-features=OptimizationHints,Translate,MediaRouter,CalculateNativeWinOcclusion "
        "--disk-cache-size=16777216 "
        "--media-cache-size=16777216 "
        "--disable-extensions"
    )

kernel32 = ctypes.windll.kernel32 if os.name == 'nt' else None
user32 = ctypes.windll.user32 if os.name == 'nt' else None

def trim_process_memory():
    """Trim unreferenced heap objects and discard unused physical pages back to Windows OS."""
    try:
        gc.collect()
        if kernel32 and os.name == 'nt':
            try:
                ctypes.windll.psapi.EmptyWorkingSet(kernel32.GetCurrentProcess())
            except Exception:
                pass
    except Exception:
        pass

def memory_watchdog_thread():
    """Periodically trims process working set memory to maintain minimal RAM footprint (<100MB)."""
    while not SHUTDOWN_REQUESTED:
        time.sleep(30)
        trim_process_memory()

MUTEX_NAME = "Local\\LightningPlayer_SingleInstance_App_Mutex_8420"
ERROR_ALREADY_EXISTS = 183
APP_MUTEX = None

def enforce_single_instance():
    global APP_MUTEX
    if not kernel32:
        return
    APP_MUTEX = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    err = kernel32.GetLastError()
    if err == ERROR_ALREADY_EXISTS:
        log("Existing Lightning Player instance detected. Restoring focus and exiting.")
        if user32:
            hwnd = find_app_window()
            if hwnd:
                if user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, 9)
                user32.SetForegroundWindow(hwnd)
        sys.exit(0)

def suppress_unhandled_exceptions(exctype, value, tb):
    if issubclass(exctype, (KeyboardInterrupt, SystemExit)):
        sys.__excepthook__(exctype, value, tb)
        return
    log(f"Suppressed exception on exit: {exctype.__name__}: {value}")

sys.excepthook = suppress_unhandled_exceptions

class POINT(ctypes.Structure):
    _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]

class RECT(ctypes.Structure):
    _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long), ('right', ctypes.c_long), ('bottom', ctypes.c_long)]

class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ('length', ctypes.c_uint),
        ('flags', ctypes.c_uint),
        ('showCmd', ctypes.c_uint),
        ('ptMinPosition', POINT),
        ('ptMaxPosition', POINT),
        ('rcNormalPosition', RECT)
    ]

WINDOW_HWND = None
WEBVIEW_WINDOW = None
IS_MAXIMIZED = False
CLOSING = False
CLOSING_LOCK = threading.Lock()

APP_VERSION = "2.1.0"

UPDATE_STATE = {
    "current_version": APP_VERSION,
    "latest_version": APP_VERSION,
    "update_available": False,
    "download_url": "",
    "changelog": "",
    "downloading": False,
    "progress": 0,
    "ready_to_restart": False,
    "error": None
}
UPDATE_LOCK = threading.Lock()

def get_updater_config():
    base_dir = os.path.dirname(os.path.abspath(sys.argv[0] if sys.argv else "."))
    cfg_path = os.path.join(base_dir, "updater_config.json")
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            log(f"Error reading updater_config.json: {e}")
    return {
        "github_repo": "jrt9212-ux/lightning-player",
        "update_url": "",
        "auto_check": True,
        "auto_apply": False
    }

def is_version_newer(latest, current):
    def parse_v(v):
        parts = [int(x) for x in re.findall(r'\d+', str(v))]
        while len(parts) < 3:
            parts.append(0)
        return parts[:3]
    try:
        p_latest = parse_v(latest)
        p_current = parse_v(current)
        return p_latest > p_current
    except Exception:
        return False

def check_for_updates():
    cfg = get_updater_config()
    if not cfg.get("auto_check", True):
        return None

    repo = cfg.get("github_repo", "").strip()
    custom_url = cfg.get("update_url", "").strip()

    # 1. Custom JSON URL check
    if custom_url and custom_url.startswith("http"):
        try:
            req = urllib.request.Request(custom_url, headers={"User-Agent": f"LightningPlayer/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                remote_v = data.get("version", "").lstrip("v")
                dl_url = data.get("url", "") or data.get("download_url", "")
                notes = data.get("notes", "") or data.get("changelog", "")
                if remote_v and is_version_newer(remote_v, APP_VERSION) and dl_url:
                    with UPDATE_LOCK:
                        UPDATE_STATE["latest_version"] = remote_v
                        UPDATE_STATE["update_available"] = True
                        UPDATE_STATE["download_url"] = dl_url
                        UPDATE_STATE["changelog"] = notes
                    log(f"Update available via custom URL: v{remote_v}")
                    return UPDATE_STATE
        except Exception as e:
            log(f"Custom URL update check failed: {e}")

    # 2. GitHub Releases API check
    if repo and "/" in repo and not repo.startswith("your-github-username"):
        try:
            api_url = f"https://api.github.com/repos/{repo}/releases/latest"
            req = urllib.request.Request(api_url, headers={
                "User-Agent": f"LightningPlayer/{APP_VERSION}",
                "Accept": "application/vnd.github.v3+json"
            })
            with urllib.request.urlopen(req, timeout=8) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    tag = data.get("tag_name", "").lstrip("v")
                    body = data.get("body", "")
                    assets = data.get("assets", [])
                    download_url = None

                    # Prioritize .exe assets first
                    for a in assets:
                        name = a.get("name", "").lower()
                        if name.endswith(".exe"):
                            download_url = a.get("browser_download_url")
                            break

                    # Fallback to .zip containing the windows executable
                    if not download_url:
                        for a in assets:
                            name = a.get("name", "").lower()
                            if name.endswith(".zip") and ("win" in name or "x64" in name or "player" in name):
                                download_url = a.get("browser_download_url")
                                break

                    if not download_url and assets:
                        download_url = assets[0].get("browser_download_url")

                    if tag and is_version_newer(tag, APP_VERSION) and download_url:
                        with UPDATE_LOCK:
                            UPDATE_STATE["latest_version"] = tag
                            UPDATE_STATE["update_available"] = True
                            UPDATE_STATE["download_url"] = download_url
                            UPDATE_STATE["changelog"] = body
                        log(f"Update available via GitHub: v{tag} -> {download_url}")
                        return UPDATE_STATE
        except Exception as e:
            log(f"GitHub update check failed for {repo}: {e}")

    return None

def trigger_update_download():
    with UPDATE_LOCK:
        if UPDATE_STATE["downloading"] or not UPDATE_STATE["download_url"]:
            return False
        UPDATE_STATE["downloading"] = True
        UPDATE_STATE["progress"] = 0
        UPDATE_STATE["error"] = None

    def worker():
        try:
            import zipfile, shutil
            url = UPDATE_STATE["download_url"]
            temp_dir = tempfile.gettempdir()
            is_zip = url.lower().endswith(".zip") or ".zip?" in url.lower()
            download_dest = os.path.join(temp_dir, f"lp_dl_{int(time.time())}.zip" if is_zip else f"lp_dl_{int(time.time())}.exe")

            log(f"Downloading update from {url} to {download_dest}...")
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                total_len = int(resp.headers.get("content-length", 0))
                downloaded = 0
                with open(download_dest, "wb") as f:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total_len > 0:
                            pct = int((downloaded / total_len) * 100)
                            with UPDATE_LOCK:
                                UPDATE_STATE["progress"] = min(99, pct)

            if is_zip:
                extracted_exe = os.path.join(temp_dir, f"lp_extracted_{int(time.time())}.exe")
                with zipfile.ZipFile(download_dest, "r") as z:
                    exe_members = [m for m in z.namelist() if m.lower().endswith(".exe")]
                    if not exe_members:
                        raise RuntimeError("No executable found inside downloaded update archive.")
                    with z.open(exe_members[0]) as zf, open(extracted_exe, "wb") as out_f:
                        shutil.copyfileobj(zf, out_f)
                new_exe = extracted_exe
            else:
                new_exe = download_dest

            with UPDATE_LOCK:
                UPDATE_STATE["downloading"] = False
                UPDATE_STATE["progress"] = 100
                UPDATE_STATE["ready_to_restart"] = True
            log(f"Update download complete ({new_exe}). Executing in-place restart...")
            execute_windows_swap_and_restart(new_exe)
        except Exception as e:
            log(f"Update download failure: {e}")
            with UPDATE_LOCK:
                UPDATE_STATE["downloading"] = False
                UPDATE_STATE["error"] = str(e)

    threading.Thread(target=worker, daemon=True).start()
    return True

def execute_windows_swap_and_restart(new_exe_path):
    time.sleep(0.5)
    if getattr(sys, 'frozen', False):
        target_exe = os.path.abspath(sys.executable)
    else:
        target_exe = os.path.abspath("Lightning Player.exe")

    target_dir = os.path.dirname(target_exe)
    target_name = os.path.basename(target_exe)
    current_pid = os.getpid()

    ts = int(time.time())
    bat_path = os.path.join(tempfile.gettempdir(), f"lp_swap_{ts}.bat")
    vbs_path = os.path.join(tempfile.gettempdir(), f"lp_run_{ts}.vbs")

    bat_content = f"""@echo off
chcp 65001 >nul
set _MEIPASS2=
set _MEIPASS=
set _PYI_APPLICATION_HOME_DIR=
set _PYI_PARENT_PROCESS_LEVEL=
set _PYI_ARCHIVE_FILE=
set _PYI_SPLASH_IPC=
set PYINSTALLER_RESET_ENVIRONMENT=
set PYINSTALLER_STRICT_UNPACK_MODE=

REM Step 1: Force terminate old process and child instances to release OS file locks immediately
taskkill /f /pid {current_pid} >nul 2>&1
timeout /t 1 /nobreak >nul
taskkill /f /im "{target_name}" >nul 2>&1

REM Step 2: Loop until process is completely absent from tasklist
set /a attempts=0
:wait_process
timeout /t 1 /nobreak >nul
tasklist /fi "pid eq {current_pid}" 2>nul | find /i "{current_pid}" >nul
if not errorlevel 1 (
    set /a attempts+=1
    if %attempts% leq 8 goto wait_process
)

REM Step 3: Replace target executable with newly downloaded version
set /a move_attempts=0
:move_loop
move /y "{new_exe_path}" "{target_exe}" >nul 2>&1
if errorlevel 1 (
    set /a move_attempts+=1
    if %move_attempts% leq 10 (
        timeout /t 1 /nobreak >nul
        goto move_loop
    )
    copy /y "{new_exe_path}" "{target_exe}" >nul 2>&1
)

REM Step 4: Restart application cleanly from its true root working directory
cd /d "{target_dir}"
start "" "{target_exe}"

REM Step 5: Clean up temporary files
del "{new_exe_path}" >nul 2>&1
del "%~f0" >nul 2>&1
"""

    vbs_content = (
        'Set WshShell = CreateObject("WScript.Shell")\r\n'
        f'WshShell.Run "cmd.exe /c " & Chr(34) & "{bat_path}" & Chr(34), 0, False\r\n'
        'Set fso = CreateObject("Scripting.FileSystemObject")\r\n'
        'On Error Resume Next\r\n'
        'fso.DeleteFile WScript.ScriptFullName\r\n'
    )
    try:
        with open(bat_path, "w", encoding="utf-8") as f:
            f.write(bat_content)
        with open(vbs_path, "w", encoding="utf-8") as f:
            f.write(vbs_content)

        clean_env = os.environ.copy()
        for k in list(clean_env.keys()):
            if k.startswith("_PYI") or k.startswith("_MEI") or "PYINSTALLER" in k:
                clean_env.pop(k, None)

        subprocess.Popen(["wscript.exe", vbs_path], env=clean_env, close_fds=True)
        log("Dispatched silent VBS updater runner. Terminating host application.")
    except Exception as e:
        log(f"Error launching restart runner: {e}")

    safe_close_window()
    os._exit(0)

def auto_update_watchdog_thread():
    time.sleep(15)
    while not SHUTDOWN_REQUESTED:
        try:
            check_for_updates()
        except Exception:
            pass
        time.sleep(900)  # check every 15 minutes

def safe_close_window():
    global CLOSING, SHUTDOWN_REQUESTED
    with CLOSING_LOCK:
        if CLOSING:
            return
        CLOSING = True
    SHUTDOWN_REQUESTED = True
    log("Clean window shutdown triggered.")
    if WEBVIEW_WINDOW:
        try:
            WEBVIEW_WINDOW.destroy()
        except Exception:
            pass
    elif user32:
        hwnd = find_app_window()
        if hwnd:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)

def set_window_icon(hwnd):
    if not user32: return
    try:
        base_dir = get_base_dir()
        icon_path = os.path.join(base_dir, "icon.ico")
        if not os.path.exists(icon_path):
            icon_path = os.path.abspath("icon.ico")
        if os.path.exists(icon_path):
            WM_SETICON = 0x0080
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            h_icon_big = user32.LoadImageW(None, icon_path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE)
            h_icon_small = user32.LoadImageW(None, icon_path, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            if h_icon_big:
                user32.SendMessageW(hwnd, WM_SETICON, 1, h_icon_big)
            if h_icon_small:
                user32.SendMessageW(hwnd, WM_SETICON, 0, h_icon_small)
            log(f"Applied custom lightning icon on HWND {hex(hwnd)}")
    except Exception as e:
        log(f"set_window_icon error: {e}")

def strip_window_decorations(hwnd):
    if not user32: return
    try:
        set_window_icon(hwnd)
        GWL_STYLE = -16
        WS_CAPTION = 0x00C00000
        WS_SYSMENU = 0x00080000
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        if style & WS_CAPTION:
            style &= ~WS_CAPTION
            style &= ~WS_SYSMENU
            user32.SetWindowLongW(hwnd, GWL_STYLE, style)
            user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0004 | 0x0020)
            log(f"Stripped top native titlebar from HWND {hex(hwnd)}")
    except Exception as e:
        log(f"strip_window_decorations error: {e}")

def find_app_window():
    global WINDOW_HWND
    if not user32: return None
    if WINDOW_HWND and user32.IsWindow(WINDOW_HWND):
        return WINDOW_HWND

    hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
    found = []
    def cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buff = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buff, length + 1)
                val = buff.value.lower()
                if "lightning" in val or "tubefast" in val:
                    found.append(hwnd)
        return 1

    CB = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(cb)
    try:
        if hdesk:
            user32.EnumDesktopWindows(hdesk, CB, 0)
        else:
            user32.EnumWindows(CB, 0)
    except Exception:
        pass

    if found:
        WINDOW_HWND = found[0]
        log(f"Located TubeFast HWND: {hex(WINDOW_HWND)}")
        strip_window_decorations(WINDOW_HWND)
        return WINDOW_HWND
    return None

try:
    import yt_dlp
except ImportError:
    if not getattr(sys, 'frozen', False):
        try:
            subprocess.check_call([sys.executable, "-m", "pip", "install", "yt-dlp", "-q"])
            import yt_dlp
        except Exception:
            pass

def get_base_dir():
    if hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))

CLIENT_DIR = os.path.join(get_base_dir(), "client")
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0] if sys.argv else ".")), "tubefast.log")

def get_library_path():
    base_dir = os.path.dirname(os.path.abspath(sys.argv[0] if sys.argv else "."))
    target = os.path.join(base_dir, "tubefast_library.json")
    try:
        with open(target, "a", encoding="utf-8") as f:
            pass
        return target
    except Exception:
        appdata = os.environ.get("APPDATA", os.path.expanduser("~"))
        fallback_dir = os.path.join(appdata, "TubeFast")
        os.makedirs(fallback_dir, exist_ok=True)
        return os.path.join(fallback_dir, "tubefast_library.json")

LIBRARY_FILE = get_library_path()
LIBRARY_LOCK = threading.Lock()

def load_library_from_disk():
    with LIBRARY_LOCK:
        if os.path.exists(LIBRARY_FILE):
            try:
                with open(LIBRARY_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return {
                            "liked": data.get("liked", []),
                            "playlists": data.get("playlists", []),
                            "history": data.get("history", []),
                            "taste_profile": data.get("taste_profile", {"artists": {}})
                        }
            except Exception as e:
                log(f"Error reading library from {LIBRARY_FILE}: {e}")
        return {"liked": [], "playlists": [], "history": [], "taste_profile": {"artists": {}}}

def save_library_to_disk(data):
    with LIBRARY_LOCK:
        try:
            liked = data.get("liked", [])
            playlists = data.get("playlists", [])
            history = data.get("history", [])
            taste_profile = data.get("taste_profile", {"artists": {}})
            payload = {
                "liked": liked,
                "playlists": playlists,
                "history": history[:150],
                "taste_profile": taste_profile,
                "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            }
            tmp_path = LIBRARY_FILE + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
            if os.path.exists(LIBRARY_FILE):
                os.replace(tmp_path, LIBRARY_FILE)
            else:
                os.rename(tmp_path, LIBRARY_FILE)
            log(f"Persisted library ({len(liked)} liked, {len(playlists)} playlists, {len(history)} history) to disk: {LIBRARY_FILE}")
            return True
        except Exception as e:
            log(f"Error saving library to disk: {e}")
            return False

def parse_track_metadata(title, artist):
    clean_title = (title or "").strip()
    extracted_artists = []

    # Strip brackets like (Lyrics), (Official Music Video), [Audio], etc.
    bracket_pat = r'\s*[\(\[](?:official|music|video|lyrics?|audio|visualizer|hd|4k|hq|remastered?|explicit|clean|prod|produced|slowed|reverb)[\w\s]*[\)\]]'
    clean_title = re.sub(bracket_pat, '', clean_title, flags=re.IGNORECASE).strip()

    # If title has 'Artist - Song'
    if ' - ' in clean_title:
        p1, p2 = clean_title.split(' - ', 1)
        if 0 < len(p1.strip()) < 45:
            extracted_artists.append(p1.strip())
            clean_title = p2.strip()

    # Extract features from title or artist: ft., feat., featuring, &
    feat_pat = r'(?:feat\.?|ft\.?|featuring)\s+([^,\(\)\[\]\-]+)'
    feats = re.findall(feat_pat, clean_title, flags=re.IGNORECASE)
    for f in feats:
        clean_title = re.sub(r'(?:feat\.?|ft\.?|featuring)\s+' + re.escape(f), '', clean_title, flags=re.IGNORECASE).strip()
        for sub in re.split(r'[,&/]', f):
            if sub.strip():
                extracted_artists.append(sub.strip())

    # Clean leftover empty brackets
    clean_title = re.sub(r'\s*[\(\[\{\)\]\}]\s*', ' ', clean_title).strip()

    # Raw artist cleanup
    raw = (artist or "").strip()
    raw = re.sub(r'\s*-\s*Topic$', '', raw, flags=re.IGNORECASE)
    raw = re.sub(r'VEVO$', '', raw, flags=re.IGNORECASE).strip()
    generic_channels = {'fox music', 'lyrical lemonade', 'trap city', 'various artists', 'unknown artist', 'trap nation', 'chillhop music', 'lofi girl synthwave'}
    if raw and raw.lower() not in generic_channels:
        extracted_artists.append(raw)

    # Deduplicate while preserving order
    seen = set()
    final_artists = []
    for a in extracted_artists:
        norm = a.lower()
        if norm not in seen and len(a) > 1:
            seen.add(norm)
            final_artists.append(a)

    primary_artist = final_artists[0] if final_artists else (raw or "Unknown Artist")
    secondary_artists = final_artists[1:] if len(final_artists) > 1 else []

    return clean_title, primary_artist, secondary_artists

def get_song_title_keys(title, artist=''):
    """Extract distinct canonical title fingerprints from title and artist for duplicate prevention."""
    t = (title or "").strip()
    a = (artist or "").strip()

    bracket_pat = r'\s*[\(\[][^\)\]]*[\)\]]'
    clean_t = re.sub(bracket_pat, '', t, flags=re.IGNORECASE).strip()
    feat_pat = r'\b(?:feat\.?|ft\.?|featuring)\b.*$'
    clean_t = re.sub(feat_pat, '', clean_t, flags=re.IGNORECASE).strip()
    clean_t = re.sub(r'\s*-\s*topic\b', '', clean_t, flags=re.IGNORECASE)
    clean_t = re.sub(r'\bvevo\b', '', clean_t, flags=re.IGNORECASE).strip()

    artist_words = set(re.findall(r'\b[a-z0-9]+\b', a.lower()))
    artist_compact = "".join(ch for ch in a.lower() if ch.isalnum())

    title_keys = set()

    if ' - ' in clean_t:
        p1, p2 = clean_t.split(' - ', 1)
        p1_comp = "".join(ch for ch in p1.lower() if ch.isalnum())
        p2_comp = "".join(ch for ch in p2.lower() if ch.isalnum())

        if p1_comp == artist_compact or any(w in artist_words for w in re.findall(r'\b[a-z0-9]+\b', p1.lower())):
            title_keys.add(p2_comp)
        elif p2_comp == artist_compact or any(w in artist_words for w in re.findall(r'\b[a-z0-9]+\b', p2.lower())):
            title_keys.add(p1_comp)
        else:
            title_keys.add(p1_comp)
            title_keys.add(p2_comp)
    else:
        full_comp = "".join(ch for ch in clean_t.lower() if ch.isalnum())
        if artist_compact and full_comp.startswith(artist_compact):
            stripped = full_comp[len(artist_compact):]
            if len(stripped) >= 3:
                title_keys.add(stripped)
            else:
                title_keys.add(full_comp)
        elif artist_compact and full_comp.endswith(artist_compact):
            stripped = full_comp[:-len(artist_compact)]
            if len(stripped) >= 3:
                title_keys.add(stripped)
            else:
                title_keys.add(full_comp)
        else:
            title_keys.add(full_comp)

    title_keys.discard(artist_compact)
    return {k for k in title_keys if len(k) >= 3}

def is_duplicate_song(cand_title_keys, seen_title_keys):
    """Check if candidate song title matches any already-played or current song title."""
    if not cand_title_keys or not seen_title_keys:
        return False
    if cand_title_keys.intersection(seen_title_keys):
        return True
    for ck in cand_title_keys:
        if len(ck) < 5:
            continue
        for sk in seen_title_keys:
            if len(sk) < 5:
                continue
            if ck == sk or ck in sk or sk in ck:
                return True
    return False

def record_track_played(track_info):
    title = (track_info.get("title") or "").strip()
    artist = (track_info.get("artist") or "").strip()
    track_id = (track_info.get("id") or "").strip()
    source = track_info.get("source", "youtube")
    if not track_id or not title:
        return

    lib = load_library_from_disk()
    history = lib.get("history", [])
    taste = lib.get("taste_profile", {})
    artists = taste.get("artists", {})

    clean_title, primary_artist, secondary_artists = parse_track_metadata(title, artist)

    if primary_artist and primary_artist.lower() != "unknown artist":
        artists[primary_artist] = artists.get(primary_artist, 0) + 2

    for sec in secondary_artists:
        if sec and sec.lower() != "unknown artist":
            artists[sec] = artists.get(sec, 0) + 1

    if len(artists) > 120:
        top_keys = sorted(artists.keys(), key=lambda k: artists[k], reverse=True)[:100]
        artists = {k: artists[k] for k in top_keys}

    if not (history and history[0].get("id") == track_id):
        history.insert(0, {
            "id": track_id,
            "title": title,
            "artist": artist,
            "clean_title": clean_title,
            "primary_artist": primary_artist,
            "source": source,
            "playedAt": int(time.time())
        })

    lib["history"] = history[:150]
    lib["taste_profile"] = {"artists": artists}
    save_library_to_disk(lib)
    log(f"Recorded track play: '{title}' by '{artist}' -> Primary: '{primary_artist}', Features: {secondary_artists}")

RECENT_RECOMMENDED_IDS = deque(maxlen=80)

# Genre taxonomy and clustering for intelligent, genre-locked recommendations
GENRE_FAMILIES = [
    ("latin", ["urbano latino", "latin urban", "latin", "latino", "reggaeton", "música mexicana", "regional mexicano", "musica mexicana", "bachata", "salsa"]),
    ("rap", ["hip-hop/rap", "hip-hop", "hip hop", "gangsta rap", "hardcore rap", "trap", "drill", "rap"]),
    ("pop", ["dance-pop", "teen pop", "synth-pop", "indie pop", "electropop", "pop"]),
    ("rnb", ["r&b/soul", "r&b", "soul", "neo-soul"]),
    ("rock", ["alternative", "alt-rock", "metal", "hard rock", "punk", "indie rock", "rock"]),
    ("edm", ["dance", "electronic", "edm", "house", "techno"]),
    ("lofi", ["lo-fi", "chillhop", "ambient", "chill"]),
    ("country", ["country"])
]

CATEGORY_TO_FAMILY = {
    "hiphop_central": "rap",
    "rap_trap": "rap",
    "drill_underground": "rap",
    "viral_remix": "pop",
    "pop_hits": "pop",
    "rnb_soul": "rnb",
    "latin_fire": "latin",
    "rock_alt": "rock",
    "edm_dance": "edm",
    "chill_lofi": "lofi"
}

ARTIST_TO_FAMILY = {}
FAMILY_TO_ARTISTS = {k: set() for k in ["rap", "pop", "rnb", "latin", "rock", "edm", "lofi", "country"]}
FAMILY_TO_TRACKS = {k: {"spotify": [], "youtube": []} for k in ["rap", "pop", "rnb", "latin", "rock", "edm", "lofi", "country"]}
GENRE_CATALOG_INITIALIZED = False

def init_genre_catalog():
    global GENRE_CATALOG_INITIALIZED
    if GENRE_CATALOG_INITIALIZED:
        return
    cat = load_categories_catalog()
    cat_order = [
        ("spotify", "hiphop_central"), ("youtube", "rap_trap"), ("youtube", "drill_underground"),
        ("spotify", "latin_fire"), ("spotify", "pop_hits"), ("spotify", "rnb_soul"),
        ("spotify", "edm_dance"), ("youtube", "rock_alt"), ("youtube", "chill_lofi"), ("youtube", "viral_remix")
    ]
    for src, cname in cat_order:
        fam = CATEGORY_TO_FAMILY.get(cname)
        if not fam:
            continue
        cdata = cat.get(src, {}).get(cname, {})
        tracks = cdata.get("tracks", [])
        for t in tracks:
            t_copy = dict(t)
            t_copy["source"] = src
            FAMILY_TO_TRACKS[fam][src].append(t_copy)
            art = t.get("artist", "")
            if art:
                clean_art = re.split(r'\s*(?:feat\.?|ft\.?|&|,|x)\s+', art, flags=re.IGNORECASE)[0].strip()
                if clean_art and len(clean_art) > 1:
                    low = clean_art.lower()
                    if low not in ARTIST_TO_FAMILY:
                        ARTIST_TO_FAMILY[low] = fam
                        FAMILY_TO_ARTISTS[fam].add(clean_art)
                if art.lower() not in ARTIST_TO_FAMILY:
                    ARTIST_TO_FAMILY[art.lower()] = fam
                    FAMILY_TO_ARTISTS[fam].add(art)
    GENRE_CATALOG_INITIALIZED = True
    log(f"Genre catalog initialized: {len(ARTIST_TO_FAMILY)} artists indexed across {len(FAMILY_TO_ARTISTS)} genre families.")

def detect_genre_family(seed_title, seed_artist):
    init_genre_catalog()
    raw_art = (seed_artist or "").strip()
    if not raw_art:
        return "rap"

    art_low = raw_art.lower()
    if art_low in ARTIST_TO_FAMILY:
        return ARTIST_TO_FAMILY[art_low]

    primary_art = re.split(r'\s*(?:feat\.?|ft\.?|&|,|x)\s+', raw_art, flags=re.IGNORECASE)[0].strip()
    if primary_art:
        p_low = primary_art.lower()
        if p_low in ARTIST_TO_FAMILY:
            return ARTIST_TO_FAMILY[p_low]

    for known_art, fam in ARTIST_TO_FAMILY.items():
        if len(known_art) >= 4 and (known_art in art_low or art_low in known_art):
            ARTIST_TO_FAMILY[art_low] = fam
            return fam

    # Real-time Apple iTunes Search API resolution
    try:
        query_art = primary_art or raw_art
        url = f"https://itunes.apple.com/search?term={urllib.parse.quote(query_art)}&entity=musicArtist&limit=1"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            results = data.get("results", [])
            if results:
                raw_genre = (results[0].get("primaryGenreName") or "").lower()
                for fam, tags in GENRE_FAMILIES:
                    for tag in tags:
                        if tag in raw_genre:
                            ARTIST_TO_FAMILY[art_low] = fam
                            FAMILY_TO_ARTISTS[fam].add(raw_art)
                            log(f"Detected genre '{fam}' (iTunes: '{raw_genre}') for artist '{raw_art}'")
                            return fam
    except Exception as e:
        log(f"iTunes genre lookup failed for '{raw_art}': {e}")

    # Fallback keyword detection
    t_low = (seed_title or "").lower()
    rap_keywords = ("drill", "freestyle", "rap", "trap", "hip hop", "hiphop", "prod by", "beat", "instrumental", "type beat")
    latin_keywords = ("reggaeton", "bachata", "corridos", "salsa", "remix latino", "musica mexicana")
    pop_keywords = ("pop", "acoustic", "radio edit")
    rock_keywords = ("rock", "guitar", "metal", "punk", "hardcore")

    for kw in latin_keywords:
        if kw in t_low or kw in art_low:
            ARTIST_TO_FAMILY[art_low] = "latin"
            return "latin"

    for kw in rap_keywords:
        if kw in t_low or kw in art_low:
            ARTIST_TO_FAMILY[art_low] = "rap"
            return "rap"

    for kw in rock_keywords:
        if kw in t_low or kw in art_low:
            ARTIST_TO_FAMILY[art_low] = "rock"
            return "rock"

    for kw in pop_keywords:
        if kw in t_low or kw in art_low:
            ARTIST_TO_FAMILY[art_low] = "pop"
            return "pop"

    ARTIST_TO_FAMILY[art_low] = "rap"
    return "rap"

def get_smart_recommendations(seed_id, seed_title, seed_artist, source="youtube", exclude_ids=None):
    if exclude_ids is None:
        exclude_ids = set()
    else:
        exclude_ids = set(exclude_ids)
    if seed_id:
        exclude_ids.add(seed_id)

    init_genre_catalog()
    lib = load_library_from_disk()
    taste = lib.get("taste_profile", {}).get("artists", {})
    history = lib.get("history", [])

    for h in history[:40]:
        if h.get("id"):
            exclude_ids.add(h["id"])

    for rid in list(RECENT_RECOMMENDED_IDS):
        exclude_ids.add(rid)

    clean_title, primary_seed, secondary_seeds = parse_track_metadata(seed_title, seed_artist)
    seed_family = detect_genre_family(seed_title, seed_artist)
    log(f"Smart recommendations for '{seed_title}' by '{seed_artist}' -> Detected Genre Family: '{seed_family}'")

    # Sample sibling artists strictly from the SAME genre family
    fam_artists = [
        a for a in FAMILY_TO_ARTISTS.get(seed_family, [])
        if a.lower() != primary_seed.lower() and a.lower() not in [s.lower() for s in secondary_seeds]
    ]
    sampled_similars = []
    if fam_artists:
        sample_n = min(3, len(fam_artists))
        sampled_similars = random.sample(fam_artists, sample_n)

    top_artists = sorted(taste.keys(), key=lambda a: taste[a], reverse=True)
    fav_candidates = [
        a for a in top_artists
        if a.lower() != primary_seed.lower()
        and a.lower() not in [s.lower() for s in secondary_seeds]
        and ARTIST_TO_FAMILY.get(a.lower()) == seed_family  # ONLY match same genre
    ]

    sampled_taste = []
    if fav_candidates:
        weights = [taste.get(a, 1) for a in fav_candidates]
        sample_k = min(2, len(fav_candidates))
        chosen = random.choices(fav_candidates, weights=weights, k=sample_k * 2)
        for c in chosen:
            if c not in sampled_taste:
                sampled_taste.append(c)
            if len(sampled_taste) >= sample_k:
                break

    # Strict platform routing: YouTube mode -> 100% YouTube, Spotify mode -> 100% Spotify.
    # Only mixed/playlist mode queries and returns both platforms.
    is_sp_only = (source == "spotify")
    is_yt_only = (source == "youtube")
    is_mixed = not (is_sp_only or is_yt_only)

    sp_queries = []
    yt_queries = []

    if is_sp_only or is_mixed:
        if primary_seed and primary_seed.lower() != "unknown artist":
            sp_queries.append(primary_seed)
            if clean_title:
                sp_queries.append(f"{primary_seed} {clean_title}")
        else:
            sp_queries.append(f"{seed_family} hits")
        for sim in sampled_similars:
            sp_queries.append(sim)
        if secondary_seeds:
            sp_queries.append(secondary_seeds[0])
        for tfav in sampled_taste:
            sp_queries.append(tfav)

    if is_yt_only or is_mixed:
        if primary_seed and primary_seed.lower() != "unknown artist":
            yt_queries.append(f"{primary_seed} official audio")
            yt_queries.append(f"{primary_seed} songs")
        else:
            yt_queries.append(f"{seed_family} music songs")
        for sim in sampled_similars:
            yt_queries.append(f"{sim} official audio")
        if secondary_seeds:
            yt_queries.append(secondary_seeds[0])
        for tfav in sampled_taste:
            yt_queries.append(f"{tfav} songs")

    raw_sp = []
    raw_yt = []

    def run_sp(q):
        try:
            return search_spotify(q, max_results=8)
        except Exception:
            return []

    def run_yt(q):
        try:
            return search_youtube(q, max_results=8)
        except Exception:
            return []

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        f_sp = [executor.submit(run_sp, q) for q in sp_queries[:4]] if (is_sp_only or is_mixed) else []
        f_yt = [executor.submit(run_yt, q) for q in yt_queries[:4]] if (is_yt_only or is_mixed) else []

        all_futures = f_sp + f_yt
        if all_futures:
            done, _ = concurrent.futures.wait(all_futures, timeout=3.5)
            for f in f_sp:
                if f in done:
                    try:
                        raw_sp.extend(f.result())
                    except Exception:
                        pass
            for f in f_yt:
                if f in done:
                    try:
                        raw_yt.extend(f.result())
                    except Exception:
                        pass

    seen_ids = set(exclude_ids or [])
    if seed_id:
        seen_ids.add(seed_id)
    seen_title_keys = set()
    seed_keys = get_song_title_keys(seed_title, seed_artist)
    seen_title_keys.update(seed_keys)

    try:
        lib = load_library_from_disk()
        for item in lib.get("history", [])[:30]:
            if item.get("id"):
                seen_ids.add(item["id"])
            h_keys = get_song_title_keys(item.get("title", ""), item.get("artist", ""))
            seen_title_keys.update(h_keys)
    except Exception:
        pass

    def is_valid_song_duration(dur_str):
        if not dur_str or dur_str == "Live" or dur_str == "Studio":
            return True
        parts = str(dur_str).split(":")
        if len(parts) >= 3:
            return False
        if len(parts) == 2:
            try:
                m = int(parts[0])
                s = int(parts[1])
                if m > 12:
                    return False
                if m == 0 and s < 25:
                    return False
            except ValueError:
                return False
        return True

    def is_candidate_genre_compatible(c):
        c_art = (c.get("artist") or "").lower()
        if not c_art:
            return True
        c_primary = re.split(r'\s*(?:feat\.?|ft\.?|&|,|x)\s+', c_art, flags=re.IGNORECASE)[0].strip()
        fam = ARTIST_TO_FAMILY.get(c_art) or ARTIST_TO_FAMILY.get(c_primary)
        if fam and fam != seed_family:
            return False

        if seed_family == "rap":
            banned_latin = ("bad bunny", "feid", "karol g", "ozuna", "peso pluma", "rauw alejandro", "anuel aa", "j balvin", "maluma", "rosalía", "daddy yankee", "bomba estéreo")
            banned_pop = ("taylor swift", "harry styles", "dua lipa", "olivia rodrigo", "ed sheeran", "katy perry", "bts", "billie eilish", "sabrina carpenter", "chappell roan")
            for b in banned_latin + banned_pop:
                if b in c_art:
                    return False
        elif seed_family == "latin":
            banned_rap = ("lil baby", "king von", "tee grizzley", "durk", "polo g", "pop smoke")
            for b in banned_rap:
                if b in c_art:
                    return False
        return True

    def process_bucket(raw_list):
        cleaned = []
        for c in raw_list:
            cid = c.get("id")
            cdur = c.get("duration")
            if not cid or cid in DEAD_TRACK_CACHE or not is_valid_song_duration(cdur):
                continue
            if cid in seen_ids:
                continue
            if not is_candidate_genre_compatible(c):
                continue

            c_keys = get_song_title_keys(c.get("title", ""), c.get("artist", ""))
            if is_duplicate_song(c_keys, seen_title_keys):
                continue

            seen_ids.add(cid)
            seen_title_keys.update(c_keys)
            cleaned.append(c)
        return cleaned

    sp_pool = process_bucket(raw_sp) if (is_sp_only or is_mixed) else []
    yt_pool = process_bucket(raw_yt) if (is_yt_only or is_mixed) else []

    # Category-locked backfill from local catalog
    fam_tracks = FAMILY_TO_TRACKS.get(seed_family, {"spotify": [], "youtube": []})
    fam_sp_backfill = fam_tracks.get("spotify", [])
    fam_yt_backfill = fam_tracks.get("youtube", [])

    if (is_sp_only or is_mixed) and len(sp_pool) < 12 and fam_sp_backfill:
        shuffled_sp_bf = list(fam_sp_backfill)
        random.shuffle(shuffled_sp_bf)
        sp_pool.extend(process_bucket(shuffled_sp_bf))

    if (is_yt_only or is_mixed) and len(yt_pool) < 12 and fam_yt_backfill:
        shuffled_yt_bf = list(fam_yt_backfill)
        random.shuffle(shuffled_yt_bf)
        yt_pool.extend(process_bucket(shuffled_yt_bf))

    # General backfill only if still below 10 (guaranteed genre-filtered)
    if (is_sp_only or is_mixed) and len(sp_pool) < 10:
        sp_pool.extend(process_bucket(SPOTIFY_FEATURED))
    if (is_yt_only or is_mixed) and len(yt_pool) < 10:
        yt_pool.extend(process_bucket(YOUTUBE_FEATURED))

    random.shuffle(sp_pool)
    random.shuffle(yt_pool)

    # Assign informative reasons
    for c in sp_pool:
        c["source"] = "spotify"
        cartist = (c.get("artist") or "").lower()
        if primary_seed and primary_seed.lower() in cartist:
            c["reason"] = f"Spotify • More from {primary_seed}"
        else:
            c["reason"] = f"Spotify • Similar to {primary_seed}" if primary_seed else f"Spotify • Top {seed_family.capitalize()}"

    for c in yt_pool:
        c["source"] = "youtube"
        cartist = (c.get("artist") or "").lower()
        if primary_seed and primary_seed.lower() in cartist:
            c["reason"] = f"YouTube • More from {primary_seed}"
        else:
            c["reason"] = f"YouTube • Similar to {primary_seed}" if primary_seed else f"YouTube • Trending {seed_family.capitalize()}"

    # Strict platform mode: Spotify mode returns 100% Spotify tracks; YouTube mode returns 100% YouTube tracks
    if is_sp_only:
        for c in sp_pool[:20]:
            RECENT_RECOMMENDED_IDS.append(c["id"])
        return sp_pool[:20]

    if is_yt_only:
        for c in yt_pool[:20]:
            RECENT_RECOMMENDED_IDS.append(c["id"])
        return yt_pool[:20]

    # Mixed mode: interleaved 50/50 balance (only for playlist context or explicit mixed mode)
    interleaved = []
    first_pool = sp_pool
    second_pool = yt_pool

    while first_pool or second_pool:
        if first_pool:
            c = first_pool.pop(0)
            interleaved.append(c)
            RECENT_RECOMMENDED_IDS.append(c["id"])
        if second_pool:
            c = second_pool.pop(0)
            interleaved.append(c)
            RECENT_RECOMMENDED_IDS.append(c["id"])

    return interleaved[:20]

def log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass

# In-memory stream URL cache (video_id -> (url, expire_timestamp))
STREAM_CACHE = {}
# In-memory Spotify-to-YouTube resolution cache (spotify_id -> yt_video_id)
RESOLVE_CACHE = {}
# In-memory Spotify metadata cache (sp_id -> (title, artist))
SPOTIFY_META_CACHE = {}
# Set of tracks that failed playback or were removed/geo-blocked so they are never offered again
DEAD_TRACK_CACHE = set()

# Stream HTTP headers & persistent connection pool (keeps TCP+TLS sockets warm to googlevideo.com)
STREAM_HEADERS = {}
STREAM_CACHE_LOCK = threading.Lock()
RESOLVE_CACHE_LOCK = threading.Lock()

STREAM_SESSION = requests.Session()
STREAM_SESSION.headers.update({"User-Agent": "Mozilla/5.0"})
_stream_adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32)
STREAM_SESSION.mount("https://", _stream_adapter)
STREAM_SESSION.mount("http://", _stream_adapter)

# In-memory LRU head byte buffer (first 768KB of audio per track = ~45s instant playback)
HEAD_CACHE_BYTES = 786432
HEAD_CACHE_MAX_ITEMS = 20
AUDIO_HEAD_CACHE = OrderedDict()
AUDIO_HEAD_LOCK = threading.Lock()

# In-flight deduplication events so parallel requests never extract the same track twice
INFLIGHT_RESOLVE = {}
INFLIGHT_RESOLVE_LOCK = threading.Lock()
INFLIGHT_STREAM = {}
INFLIGHT_STREAM_LOCK = threading.Lock()
INFLIGHT_HEAD = {}
INFLIGHT_HEAD_LOCK = threading.Lock()

def get_cache_path(filename):
    base_dir = os.path.dirname(os.path.abspath(sys.argv[0] if sys.argv else "."))
    target = os.path.join(base_dir, filename)
    try:
        with open(target, "a", encoding="utf-8") as f:
            pass
        return target
    except Exception:
        appdata = os.environ.get("APPDATA", os.path.expanduser("~"))
        fallback_dir = os.path.join(appdata, "TubeFast")
        os.makedirs(fallback_dir, exist_ok=True)
        return os.path.join(fallback_dir, filename)

STREAM_CACHE_FILE = get_cache_path("tubefast_cache.json")
RESOLVE_CACHE_FILE = get_cache_path("tubefast_resolve_cache.json")
DEAD_TRACKS_FILE = get_cache_path("tubefast_dead.json")

def load_stream_cache():
    try:
        if os.path.exists(STREAM_CACHE_FILE):
            with open(STREAM_CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                now = time.time()
                for k, v in data.items():
                    if isinstance(v, list) and len(v) == 2:
                        url, exp = v
                        if exp > now + 300:
                            STREAM_CACHE[k] = (url, exp)
            log(f"Loaded {len(STREAM_CACHE)} active stream URLs from disk cache")
    except Exception as e:
        log(f"Stream cache load error: {e}")

def save_stream_cache():
    try:
        now = time.time()
        to_save = {}
        for k, v in list(STREAM_CACHE.items()):
            url, exp = v
            if exp > now + 300:
                to_save[k] = [url, exp]
        with open(STREAM_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(to_save, f)
    except Exception as e:
        log(f"Stream cache save error: {e}")

def load_resolve_cache():
    try:
        if os.path.exists(RESOLVE_CACHE_FILE):
            with open(RESOLVE_CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    RESOLVE_CACHE.update(data)
            log(f"Loaded {len(RESOLVE_CACHE)} Spotify-to-YouTube resolutions from disk cache")
    except Exception as e:
        log(f"Resolve cache load error: {e}")

def save_resolve_cache():
    try:
        with open(RESOLVE_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(RESOLVE_CACHE, f)
    except Exception as e:
        log(f"Resolve cache save error: {e}")

def load_dead_cache():
    DEAD_TRACK_CACHE.clear()

def save_dead_cache():
    pass

# Pre-load caches on boot
load_stream_cache()
load_resolve_cache()

# Watchdog state for standalone native window
LAST_HEARTBEAT = time.time()
HEARTBEAT_RECEIVED = False
SHUTDOWN_REQUESTED = False

YOUTUBE_FEATURED = [
    {
        "id": "ya8_AwKmv6U",
        "title": "From The D To The A",
        "artist": "Tee Grizzley",
        "duration": "2:39",
        "thumbnail": "https://i.ytimg.com/vi/ya8_AwKmv6U/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "GX8Hg6kWQYI",
        "title": "Moonlight",
        "artist": "XXXTENTACION",
        "duration": "2:17",
        "thumbnail": "https://i.ytimg.com/vi/GX8Hg6kWQYI/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "mzB1VGEGcSU",
        "title": "Lucid Dreams",
        "artist": "Juice WRLD",
        "duration": "3:50",
        "thumbnail": "https://i.ytimg.com/vi/mzB1VGEGcSU/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "H58vbez_m4E",
        "title": "Not Like Us",
        "artist": "Kendrick Lamar",
        "duration": "5:54",
        "thumbnail": "https://i.ytimg.com/vi/H58vbez_m4E/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "tvTRZJ-4EyI",
        "title": "HUMBLE.",
        "artist": "Kendrick Lamar",
        "duration": "3:04",
        "thumbnail": "https://i.ytimg.com/vi/tvTRZJ-4EyI/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "aWb8z-KhZdo",
        "title": "Mask Off",
        "artist": "Future",
        "duration": "3:24",
        "thumbnail": "https://i.ytimg.com/vi/aWb8z-KhZdo/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "ZBOoVj6IW3s",
        "title": "Life Is Good",
        "artist": "Future ft. Drake",
        "duration": "3:59",
        "thumbnail": "https://i.ytimg.com/vi/ZBOoVj6IW3s/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "m1a_GqJf02M",
        "title": "God's Plan",
        "artist": "Drake",
        "duration": "3:19",
        "thumbnail": "https://i.ytimg.com/vi/m1a_GqJf02M/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "R0ykLlhg0AQ",
        "title": "Money in the Grave",
        "artist": "Drake ft. Rick Ross",
        "duration": "4:18",
        "thumbnail": "https://i.ytimg.com/vi/R0ykLlhg0AQ/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "d-JBBNg8YKs",
        "title": "SICKO MODE",
        "artist": "Travis Scott",
        "duration": "5:14",
        "thumbnail": "https://i.ytimg.com/vi/d-JBBNg8YKs/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "uLHqpjW3aDs",
        "title": "The Box",
        "artist": "Roddy Ricch",
        "duration": "3:17",
        "thumbnail": "https://i.ytimg.com/vi/uLHqpjW3aDs/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "THcVOf1kNh0",
        "title": "Drip Too Hard",
        "artist": "Lil Baby & Gunna",
        "duration": "2:27",
        "thumbnail": "https://i.ytimg.com/vi/THcVOf1kNh0/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "DF2BcR1cRHw",
        "title": "Drip or Drown",
        "artist": "Gunna",
        "duration": "2:06",
        "thumbnail": "https://i.ytimg.com/vi/DF2BcR1cRHw/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "hLw4qUBfhVY",
        "title": "Pop Out",
        "artist": "Polo G ft. Lil Tjay",
        "duration": "2:45",
        "thumbnail": "https://i.ytimg.com/vi/hLw4qUBfhVY/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "rBRTamq0v-Q",
        "title": "Outside Today",
        "artist": "NBA YoungBoy",
        "duration": "2:09",
        "thumbnail": "https://i.ytimg.com/vi/rBRTamq0v-Q/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "83xBPCw5hh4",
        "title": "ROCKSTAR",
        "artist": "DaBaby ft. Roddy Ricch",
        "duration": "3:02",
        "thumbnail": "https://i.ytimg.com/vi/83xBPCw5hh4/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "4GFAZBKZVJY",
        "title": "rockstar",
        "artist": "Post Malone ft. 21 Savage",
        "duration": "3:38",
        "thumbnail": "https://i.ytimg.com/vi/4GFAZBKZVJY/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "R8vpQdZErbw",
        "title": "Congratulations",
        "artist": "Post Malone ft. Quavo",
        "duration": "3:40",
        "thumbnail": "https://i.ytimg.com/vi/R8vpQdZErbw/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "0j82Oygrol0",
        "title": "Stir Fry",
        "artist": "Migos",
        "duration": "3:10",
        "thumbnail": "https://i.ytimg.com/vi/0j82Oygrol0/hqdefault.jpg",
        "source": "youtube"
    },
    {
        "id": "6ONRf7h3Mdk",
        "title": "SICKO MODE",
        "artist": "Travis Scott ft. Drake",
        "duration": "5:12",
        "thumbnail": "https://i.ytimg.com/vi/6ONRf7h3Mdk/hqdefault.jpg",
        "source": "youtube"
    }
]

SPOTIFY_FEATURED = [
    {
        "id": "Rif-RTvmmss",
        "title": "Starboy",
        "artist": "The Weeknd",
        "duration": "3:51",
        "thumbnail": "https://i.ytimg.com/vi/Rif-RTvmmss/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "fHI8X4OXluQ",
        "title": "Blinding Lights",
        "artist": "The Weeknd",
        "duration": "3:23",
        "thumbnail": "https://i.ytimg.com/vi/fHI8X4OXluQ/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "u6lihZAcy4s",
        "title": "Save Your Tears",
        "artist": "The Weeknd",
        "duration": "3:37",
        "thumbnail": "https://i.ytimg.com/vi/u6lihZAcy4s/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "WHuBW3qKm9g",
        "title": "Levitating",
        "artist": "Dua Lipa",
        "duration": "3:41",
        "thumbnail": "https://i.ytimg.com/vi/WHuBW3qKm9g/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "7-x3uD5z1bQ",
        "title": "Watermelon Sugar",
        "artist": "Harry Styles",
        "duration": "2:54",
        "thumbnail": "https://i.ytimg.com/vi/7-x3uD5z1bQ/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "V1Z586zoeeE",
        "title": "As It Was",
        "artist": "Harry Styles",
        "duration": "2:46",
        "thumbnail": "https://i.ytimg.com/vi/V1Z586zoeeE/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "YD4utuFiexw",
        "title": "bad guy",
        "artist": "Billie Eilish",
        "duration": "3:14",
        "thumbnail": "https://i.ytimg.com/vi/YD4utuFiexw/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "tNJhkrpLGT8",
        "title": "drivers license",
        "artist": "Olivia Rodrigo",
        "duration": "4:02",
        "thumbnail": "https://i.ytimg.com/vi/tNJhkrpLGT8/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "aeDdS9aIpck",
        "title": "good 4 u",
        "artist": "Olivia Rodrigo",
        "duration": "2:58",
        "thumbnail": "https://i.ytimg.com/vi/aeDdS9aIpck/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "SQnc1QibapQ",
        "title": "Kill Bill",
        "artist": "SZA",
        "duration": "2:36",
        "thumbnail": "https://i.ytimg.com/vi/SQnc1QibapQ/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "uAYG46w1SCA",
        "title": "Say So",
        "artist": "Doja Cat",
        "duration": "3:59",
        "thumbnail": "https://i.ytimg.com/vi/uAYG46w1SCA/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "Qb8q4ijHk_M",
        "title": "Stay",
        "artist": "The Kid LAROI",
        "duration": "2:21",
        "thumbnail": "https://i.ytimg.com/vi/Qb8q4ijHk_M/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "ay9y3CTkT40",
        "title": "Peaches",
        "artist": "Justin Bieber",
        "duration": "3:18",
        "thumbnail": "https://i.ytimg.com/vi/ay9y3CTkT40/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "JGwWNGJdvx8",
        "title": "Shape of You",
        "artist": "Ed Sheeran",
        "duration": "4:23",
        "thumbnail": "https://i.ytimg.com/vi/JGwWNGJdvx8/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "tvTRZJ-4EyI",
        "title": "HUMBLE.",
        "artist": "Kendrick Lamar",
        "duration": "2:57",
        "thumbnail": "https://i.ytimg.com/vi/tvTRZJ-4EyI/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "CevxZvSJLk8",
        "title": "Roar",
        "artist": "Katy Perry",
        "duration": "4:29",
        "thumbnail": "https://i.ytimg.com/vi/CevxZvSJLk8/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "KT7F15T9VBI",
        "title": "Heat Waves",
        "artist": "Glass Animals",
        "duration": "3:58",
        "thumbnail": "https://i.ytimg.com/vi/KT7F15T9VBI/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "OiMWFojB9Ok",
        "title": "Dynamite",
        "artist": "BTS",
        "duration": "3:20",
        "thumbnail": "https://i.ytimg.com/vi/OiMWFojB9Ok/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "Dst9gZkq1a8",
        "title": "goosebumps",
        "artist": "Travis Scott",
        "duration": "4:03",
        "thumbnail": "https://i.ytimg.com/vi/Dst9gZkq1a8/hqdefault.jpg",
        "source": "spotify"
    },
    {
        "id": "Aztdmq1tYY8",
        "title": "EARFQUAKE",
        "artist": "Tyler, the Creator",
        "duration": "3:10",
        "thumbnail": "https://i.ytimg.com/vi/Aztdmq1tYY8/hqdefault.jpg",
        "source": "spotify"
    }
]

# Combined list (used in recommendation seeding & catalog resolution)
FEATURED_TRACKS = YOUTUBE_FEATURED + SPOTIFY_FEATURED

CATEGORIES_CATALOG = None

def load_categories_catalog():
    global CATEGORIES_CATALOG
    if CATEGORIES_CATALOG is not None:
        return CATEGORIES_CATALOG
    base_dir = get_base_dir()
    target = os.path.join(base_dir, "categories_catalog.json")
    if not os.path.exists(target):
        target = os.path.abspath("categories_catalog.json")
    if os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                CATEGORIES_CATALOG = json.load(f)
                return CATEGORIES_CATALOG
        except Exception as e:
            log(f"Error loading categories_catalog.json: {e}")
    return {"spotify": {}, "youtube": {}}

def get_all_catalog_track_ids():
    ids = {t["id"] for t in FEATURED_TRACKS if t.get("id")}
    cat = load_categories_catalog()
    for plat in ["spotify", "youtube"]:
        for cdata in cat.get(plat, {}).values():
            for t in cdata.get("tracks", []):
                if t.get("id"):
                    ids.add(t["id"])
    return ids

FEATURED_TRACK_IDS = get_all_catalog_track_ids()
load_dead_cache()

THREAD_LOCAL = threading.local()

def get_thread_search_ydl():
    if not hasattr(THREAD_LOCAL, "search_ydl") or THREAD_LOCAL.search_ydl is None:
        opts = {
            'format': 'bestaudio/best',
            'quiet': True,
            'no_warnings': True,
            'extract_flat': True,
            'skip_download': True,
            'ignoreerrors': True,
            'noplaylist': True,
        }
        THREAD_LOCAL.search_ydl = yt_dlp.YoutubeDL(opts)
    return THREAD_LOCAL.search_ydl

def get_thread_stream_ydl():
    """Fast pure-audio extractor using tv_embedded client (no format rejection slowdowns)."""
    if not hasattr(THREAD_LOCAL, "stream_ydl") or THREAD_LOCAL.stream_ydl is None:
        opts = {
            'quiet': True,
            'no_warnings': True,
            'skip_download': True,
            'ignoreerrors': True,
            'noplaylist': True,
            'extractor_args': {
                'youtube': {
                    'player_client': ['tv_embedded']
                }
            }
        }
        THREAD_LOCAL.stream_ydl = yt_dlp.YoutubeDL(opts)
    return THREAD_LOCAL.stream_ydl

def get_thread_fallback_ydl():
    """Fallback extractor if tv_embedded is blocked for a specific track."""
    if not hasattr(THREAD_LOCAL, "fallback_ydl") or THREAD_LOCAL.fallback_ydl is None:
        opts = {
            'format': 'ba[ext=m4a]/140/ba[ext=webm]/ba/b[height<=480]/18/best',
            'quiet': True,
            'no_warnings': True,
            'skip_download': True,
            'ignoreerrors': True,
            'noplaylist': True,
            'extractor_args': {
                'youtube': {
                    'player_client': ['android', 'web']
                }
            }
        }
        THREAD_LOCAL.fallback_ydl = yt_dlp.YoutubeDL(opts)
    return THREAD_LOCAL.fallback_ydl

PRELOAD_QUEUE = deque(maxlen=12)
PRELOAD_LOCK = threading.Lock()
PRELOAD_EVENT = threading.Event()
PRELOAD_PENDING_IDS = set()
PRELOAD_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="PreloadWorker")

def queue_preload(vid, title="", artist=""):
    if not vid or vid in DEAD_TRACK_CACHE:
        return
    with AUDIO_HEAD_LOCK:
        if vid in AUDIO_HEAD_CACHE and time.time() < AUDIO_HEAD_CACHE[vid]["exp"]:
            return
    with PRELOAD_LOCK:
        if vid in PRELOAD_PENDING_IDS:
            return
        for item in PRELOAD_QUEUE:
            if item[0] == vid:
                return
        PRELOAD_QUEUE.append((vid, title, artist))
        PRELOAD_EVENT.set()

def queue_preload_batch(items):
    if not isinstance(items, list):
        return
    for tr in items[:6]:
        if isinstance(tr, dict) and tr.get("id"):
            queue_preload(tr["id"], tr.get("title", ""), tr.get("artist", ""))

def _run_preload_job(vid, title, artist):
    try:
        warmup_stream_cache(vid, title, artist, fetch_head=True)
    except Exception:
        pass
    finally:
        with PRELOAD_LOCK:
            PRELOAD_PENDING_IDS.discard(vid)

def preload_worker_loop():
    while not SHUTDOWN_REQUESTED:
        PRELOAD_EVENT.wait(timeout=1.0)
        while not SHUTDOWN_REQUESTED:
            item = None
            with PRELOAD_LOCK:
                if not PRELOAD_QUEUE:
                    PRELOAD_EVENT.clear()
                    break
                item = PRELOAD_QUEUE.popleft()
                if item and item[0] not in PRELOAD_PENDING_IDS:
                    PRELOAD_PENDING_IDS.add(item[0])
                else:
                    item = None
            if item:
                PRELOAD_EXECUTOR.submit(_run_preload_job, item[0], item[1], item[2])
            time.sleep(0.01)

def search_youtube(query, max_results=15):
    """Search YouTube catalog via thread-local yt-dlp instance for non-blocking concurrent access."""
    try:
        ydl = get_thread_search_ydl()
        info = ydl.extract_info(f"ytsearch{max_results}:{query}", download=False)
        tracks = []
        for e in info.get("entries", []):
            if not e or not e.get("id"):
                continue
            dur = e.get("duration")
            if dur:
                m, s = divmod(int(dur), 60)
                h, m = divmod(m, 60)
                dur_str = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
            else:
                dur_str = "Live"
            vid_id = e.get("id")
            tracks.append({
                "id": vid_id,
                "source": "youtube",
                "title": e.get("title", "Unknown Title"),
                "artist": e.get("uploader") or e.get("channel") or "Unknown Artist",
                "duration": dur_str,
                "thumbnail": e.get("thumbnail") or f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg"
            })
        log(f"YouTube search for '{query}' found {len(tracks)} tracks")
        return tracks if tracks else fallback_search(query)
    except Exception as e:
        log(f"YouTube search error for '{query}': {e}")
        return fallback_search(query)

def search_spotify(query, max_results=15):
    """
    Search official commercial music catalog (Spotify/Apple Music library).
    Only returns officially released studio tracks, albums, and singles.
    Will NEVER return unreleased YouTube leaks or fan mashups that aren't on streaming services.
    """
    # 1. Check if user pasted a Spotify URL directly
    sp_match = query.strip().startswith("https://open.spotify.com/")
    if sp_match:
        try:
            oe_url = f"https://open.spotify.com/oembed?url={urllib.parse.quote(query)}"
            req = urllib.request.Request(oe_url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode())
                title = data.get("title", "Spotify Track")
                artist = data.get("author_name", "Spotify Artist")
                thumb = data.get("thumbnail_url", "")
                return [{
                    "id": f"sp-{hash(query) & 0xffffffff}",
                    "source": "spotify",
                    "title": title,
                    "artist": artist,
                    "duration": "Studio",
                    "thumbnail": thumb,
                    "resolveQuery": f"{title} {artist}"
                }]
        except Exception as e:
            log(f"Spotify oEmbed error: {e}")

    # 2. Query official commercial music catalog
    try:
        encoded = urllib.parse.quote(query)
        url = f"https://itunes.apple.com/search?term={encoded}&media=music&entity=song&limit={max_results}"
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        tracks = []
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode())
            for item in data.get("results", []):
                dur_ms = item.get("trackTimeMillis", 0)
                dur_s = dur_ms // 1000
                m, s = divmod(dur_s, 60)
                title = item.get("trackName", "Unknown Title")
                artist = item.get("artistName", "Unknown Artist")
                album = item.get("collectionName", "")
                art = item.get("artworkUrl100", "").replace("100x100bb", "600x600bb")
                track_id = f"sp-{item.get('trackId')}"
                SPOTIFY_META_CACHE[track_id] = (title, artist)

                tracks.append({
                    "id": track_id,
                    "source": "spotify",
                    "title": title,
                    "artist": artist,
                    "album": album,
                    "duration": f"{m}:{s:02d}",
                    "thumbnail": art,
                    "resolveQuery": f"{title} {artist}"
                })
        log(f"Spotify catalog search for '{query}' found {len(tracks)} official tracks")
        return tracks
    except Exception as e:
        log(f"Spotify catalog search error for '{query}': {e}")
        return []

SEARCH_RESPONSE_CACHE = {}
SEARCH_CACHE_LOCK = threading.Lock()
SEARCH_CACHE_TTL = 600

def cached_search_tracks(query, source="youtube", max_results=15):
    """Cached search helper supporting instant live suggestions and full searches."""
    q_norm = query.strip()
    if not q_norm:
        return []
    src = "spotify" if str(source).lower() == "spotify" else "youtube"
    q_key = q_norm.lower()
    now = time.time()

    with SEARCH_CACHE_LOCK:
        # Check exact key or larger cached result set
        for check_limit in (max_results, 15):
            entry = SEARCH_RESPONSE_CACHE.get((src, q_key, check_limit))
            if entry and (now - entry[0] < SEARCH_CACHE_TTL):
                return entry[1][:max_results]

    results = search_spotify(q_norm, max_results=max_results) if src == "spotify" else search_youtube(q_norm, max_results=max_results)
    if results:
        with SEARCH_CACHE_LOCK:
            if len(SEARCH_RESPONSE_CACHE) >= 120:
                oldest_key = min(SEARCH_RESPONSE_CACHE.items(), key=lambda kv: kv[1][0])[0]
                SEARCH_RESPONSE_CACHE.pop(oldest_key, None)
            SEARCH_RESPONSE_CACHE[(src, q_key, max_results)] = (now, results)
    return results

def resolve_spotify_to_yt(title, artist):
    """Find the matching official audio stream on YouTube for a Spotify track with in-flight deduplication."""
    cache_key = f"{title.lower()} - {artist.lower()}".strip()
    with RESOLVE_CACHE_LOCK:
        if cache_key in RESOLVE_CACHE:
            return RESOLVE_CACHE[cache_key]

    ev = None
    is_owner = False
    with INFLIGHT_RESOLVE_LOCK:
        with RESOLVE_CACHE_LOCK:
            if cache_key in RESOLVE_CACHE:
                return RESOLVE_CACHE[cache_key]
        if cache_key in INFLIGHT_RESOLVE:
            ev = INFLIGHT_RESOLVE[cache_key]
        else:
            ev = threading.Event()
            INFLIGHT_RESOLVE[cache_key] = ev
            is_owner = True

    if not is_owner:
        ev.wait(timeout=10)
        with RESOLVE_CACHE_LOCK:
            return RESOLVE_CACHE.get(cache_key)

    try:
        query = f"{title} {artist} official audio"
        ydl = get_thread_search_ydl()
        info = ydl.extract_info(f"ytsearch3:{query}", download=False)
        entries = info.get("entries", []) if info else []
        for e in entries:
            if e and e.get("id"):
                vid_id = e.get("id")
                with RESOLVE_CACHE_LOCK:
                    RESOLVE_CACHE[cache_key] = vid_id
                save_resolve_cache()
                log(f"Resolved Spotify track '{title}' -> YouTube ID {vid_id}")
                return vid_id
    except Exception as e:
        log(f"Resolve error for '{title}': {e}")
    finally:
        with INFLIGHT_RESOLVE_LOCK:
            INFLIGHT_RESOLVE.pop(cache_key, None)
        ev.set()
    return None

def _pick_fastest_audio_format(info):
    if not info:
        return None, {}
    hdrs = dict(info.get("http_headers") or {})
    formats = info.get("formats") or []
    audio_only = [f for f in formats if f.get("acodec") != "none" and f.get("vcodec") == "none" and f.get("url")]
    if audio_only:
        m4a = [f for f in audio_only if f.get("ext") == "m4a"]
        pool = m4a if m4a else audio_only
        best = sorted(pool, key=lambda x: x.get("abr") or 0, reverse=True)[0]
        if best.get("http_headers"):
            hdrs.update(best["http_headers"])
        return best["url"], hdrs
    if info.get("url"):
        return info["url"], hdrs
    for f in reversed(formats):
        if f.get("url") and f.get("acodec") != "none":
            if f.get("http_headers"):
                hdrs.update(f["http_headers"])
            return f["url"], hdrs
    return None, hdrs

def get_audio_stream_url(video_id):
    """Resolve direct pure-audio stream URL with tv_embedded primary client & in-flight deduplication."""
    now = time.time()
    with STREAM_CACHE_LOCK:
        if video_id in STREAM_CACHE:
            url, exp = STREAM_CACHE[video_id]
            if now < exp:
                return url

    ev = None
    is_owner = False
    with INFLIGHT_STREAM_LOCK:
        now = time.time()
        with STREAM_CACHE_LOCK:
            if video_id in STREAM_CACHE:
                url, exp = STREAM_CACHE[video_id]
                if now < exp:
                    return url
        if video_id in INFLIGHT_STREAM:
            ev = INFLIGHT_STREAM[video_id]
        else:
            ev = threading.Event()
            INFLIGHT_STREAM[video_id] = ev
            is_owner = True

    if not is_owner:
        ev.wait(timeout=12)
        with STREAM_CACHE_LOCK:
            entry = STREAM_CACHE.get(video_id)
            return entry[0] if entry and time.time() < entry[1] else None

    try:
        watch_url = f"https://www.youtube.com/watch?v={video_id}"
        for getter in (get_thread_stream_ydl, get_thread_fallback_ydl):
            try:
                ydl = getter()
                info = ydl.extract_info(watch_url, download=False)
                stream_url, hdrs = _pick_fastest_audio_format(info)
                if stream_url:
                    with STREAM_CACHE_LOCK:
                        STREAM_CACHE[video_id] = (stream_url, time.time() + (3600 * 5))
                        if hdrs:
                            STREAM_HEADERS[video_id] = hdrs
                    save_stream_cache()
                    return stream_url
            except Exception as e:
                log(f"Stream resolution attempt error for {video_id}: {e}")
    finally:
        with INFLIGHT_STREAM_LOCK:
            INFLIGHT_STREAM.pop(video_id, None)
        ev.set()
    return None

def _store_audio_head(vid, raw_bytes, total_size, ctype):
    if not raw_bytes or total_size <= 0:
        return
    with AUDIO_HEAD_LOCK:
        AUDIO_HEAD_CACHE[vid] = {
            "bytes": bytes(raw_bytes[:HEAD_CACHE_BYTES]),
            "total": int(total_size),
            "ctype": ctype or "audio/mp4",
            "exp": time.time() + (3600 * 4)
        }
        AUDIO_HEAD_CACHE.move_to_end(vid)
        while len(AUDIO_HEAD_CACHE) > HEAD_CACHE_MAX_ITEMS:
            AUDIO_HEAD_CACHE.popitem(last=False)

def _evict_track_stream_cache(vid):
    with STREAM_CACHE_LOCK:
        STREAM_CACHE.pop(vid, None)
        STREAM_HEADERS.pop(vid, None)
    with AUDIO_HEAD_LOCK:
        AUDIO_HEAD_CACHE.pop(vid, None)

def ensure_audio_head_cached(vid, stream_url):
    """Pre-fetch the first 768KB of audio into RAM so playback starts in <5ms."""
    with AUDIO_HEAD_LOCK:
        entry = AUDIO_HEAD_CACHE.get(vid)
        if entry and time.time() < entry["exp"]:
            return entry

    ev = None
    is_owner = False
    with INFLIGHT_HEAD_LOCK:
        with AUDIO_HEAD_LOCK:
            entry = AUDIO_HEAD_CACHE.get(vid)
            if entry and time.time() < entry["exp"]:
                return entry
        if vid in INFLIGHT_HEAD:
            ev = INFLIGHT_HEAD[vid]
        else:
            ev = threading.Event()
            INFLIGHT_HEAD[vid] = ev
            is_owner = True

    if not is_owner:
        ev.wait(timeout=8)
        with AUDIO_HEAD_LOCK:
            entry = AUDIO_HEAD_CACHE.get(vid)
            return entry if entry and time.time() < entry["exp"] else None

    try:
        for attempt in range(2):
            hdrs = dict(STREAM_HEADERS.get(vid) or {"User-Agent": "Mozilla/5.0"})
            hdrs["Range"] = f"bytes=0-{HEAD_CACHE_BYTES - 1}"
            r = STREAM_SESSION.get(stream_url, headers=hdrs, timeout=8)
            if r.status_code in (403, 404, 410) and attempt == 0:
                _evict_track_stream_cache(vid)
                stream_url = get_audio_stream_url(vid)
                if not stream_url:
                    break
                continue
            if r.status_code in (200, 206) and r.content:
                total_size = 0
                cr = r.headers.get("Content-Range", "")
                if "/" in cr:
                    try:
                        total_size = int(cr.split("/")[-1])
                    except Exception:
                        total_size = 0
                if total_size <= 0 and r.status_code == 200:
                    total_size = len(r.content)
                ctype = r.headers.get("Content-Type", "audio/mp4")
                _store_audio_head(vid, r.content, total_size, ctype)
                with AUDIO_HEAD_LOCK:
                    return AUDIO_HEAD_CACHE.get(vid)
            break
    except Exception as e:
        log(f"Head pre-buffer error for {vid}: {e}")
    finally:
        with INFLIGHT_HEAD_LOCK:
            INFLIGHT_HEAD.pop(vid, None)
        ev.set()
    return None

def warmup_stream_cache(vid, title="", artist="", fetch_head=True):
    """Asynchronously resolve stream URL & pre-fetch audio head bytes before playback."""
    try:
        if vid.startswith("sp-") or (not vid.isalnum() and len(vid) != 11):
            resolved_id = resolve_spotify_to_yt(title, artist)
            if resolved_id:
                vid = resolved_id
            else:
                return

        stream_url = get_audio_stream_url(vid)
        if stream_url and fetch_head:
            ensure_audio_head_cached(vid, stream_url)
        log(f"Pre-warmed stream + RAM head buffer for {vid}")
    except Exception as e:
        log(f"Stream pre-warm error for {vid}: {e}")

def warmup_initial_catalog():
    """Pre-warm top tracks on boot so the very first click plays instantly."""
    try:
        lib = load_library_from_disk()
        candidates = (lib.get("history", [])[:2] or []) + (lib.get("liked", [])[:2] or []) + (FEATURED_TRACK_IDS[:3] and FEATURED_TRACKS[:3] or [])
        seen = set()
        batch = []
        for t in candidates:
            if isinstance(t, dict) and t.get("id") and t["id"] not in seen:
                seen.add(t["id"])
                batch.append(t)
                if len(batch) >= 3:
                    break
        queue_preload_batch(batch)
    except Exception as e:
        log(f"Initial warm error: {e}")

def fallback_search(query):
    q = query.lower()
    return [
        t for t in FEATURED_TRACKS
        if q in t["title"].lower() or q in t["artist"].lower()
    ]

class DualStreamHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=CLIENT_DIR, **kwargs)

    def end_headers(self):
        has_cache = any(b"Cache-Control" in h for h in getattr(self, "_headers_buffer", []))
        if not has_cache:
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        super().end_headers()

    def _pipe_upstream_chunks(self, resp, record_head_vid=None, record_total=0, record_ctype="audio/mp4"):
        first_chunk = True
        head_acc = bytearray() if record_head_vid else None
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            if head_acc is not None:
                need = HEAD_CACHE_BYTES - len(head_acc)
                if need > 0:
                    head_acc.extend(chunk[:need])
            try:
                self.wfile.write(chunk)
                if first_chunk:
                    self.wfile.flush()
                    first_chunk = False
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                break
            except Exception as ce:
                if "10053" in str(ce) or "10054" in str(ce):
                    break
                raise
        if head_acc is not None and len(head_acc) > 0 and record_total > 0:
            _store_audio_head(record_head_vid, head_acc, record_total, record_ctype)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)

        # 1. Audio Stream Proxy Endpoint (RAM Head-Buffer + Keep-Alive Range Streaming)
        if parsed.path == "/api/stream":
            vid = params.get("id", [""])[0]
            title = params.get("title", [""])[0]
            artist = params.get("artist", [""])[0]

            if vid.startswith("sp-") or (not vid.isalnum() and len(vid) != 11):
                if (not title or not artist) and vid in SPOTIFY_META_CACHE:
                    cached_t, cached_a = SPOTIFY_META_CACHE[vid]
                    title = title or cached_t
                    artist = artist or cached_a

                resolved_id = resolve_spotify_to_yt(title, artist)
                if resolved_id:
                    vid = resolved_id
                else:
                    self.send_error(404, "Could not match Spotify track to audio stream")
                    return

            try:
                stream_url = get_audio_stream_url(vid)
                if not stream_url:
                    self.send_error(404, "Stream URL not found")
                    return

                range_header = self.headers.get("Range")
                req_start = 0
                req_end = None
                is_range_req = False
                if range_header:
                    m = re.match(r"bytes=(\d+)-(\d*)", range_header.strip())
                    if m:
                        is_range_req = True
                        req_start = int(m.group(1))
                        req_end = int(m.group(2)) if m.group(2) else None

                # Fast Path: Serve cached head bytes immediately from RAM (< 1ms)
                head_entry = None
                with AUDIO_HEAD_LOCK:
                    cached = AUDIO_HEAD_CACHE.get(vid)
                    if cached and time.time() < cached["exp"]:
                        AUDIO_HEAD_CACHE.move_to_end(vid)
                        head_entry = cached

                if head_entry and head_entry["total"] > 0:
                    total_len = head_entry["total"]
                    head_bytes = head_entry["bytes"]
                    head_len = len(head_bytes)
                    ctype = head_entry["ctype"]

                    if is_range_req and req_start >= total_len:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{total_len}")
                        self.end_headers()
                        return

                    if req_start < head_len:
                        actual_end = min(req_end, total_len - 1) if req_end is not None else (total_len - 1)
                        resp_len = actual_end - req_start + 1

                        if is_range_req:
                            self.send_response(206)
                            self.send_header("Content-Range", f"bytes {req_start}-{actual_end}/{total_len}")
                        else:
                            self.send_response(200)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(resp_len))
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Access-Control-Allow-Origin", "*")
                        self.send_header("Cache-Control", "no-cache")
                        self.end_headers()

                        ram_slice_end = min(head_len, actual_end + 1)
                        try:
                            self.wfile.write(head_bytes[req_start:ram_slice_end])
                            self.wfile.flush()
                        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                            return
                        except Exception as ce:
                            if "10053" in str(ce) or "10054" in str(ce):
                                return
                            raise

                        if actual_end + 1 > head_len:
                            tail_range = f"bytes={head_len}-{actual_end}"
                            for attempt in range(2):
                                hdrs = dict(STREAM_HEADERS.get(vid) or {"User-Agent": "Mozilla/5.0"})
                                hdrs["Range"] = tail_range
                                upstream = STREAM_SESSION.get(stream_url, headers=hdrs, stream=True, timeout=12)
                                if upstream.status_code in (403, 404, 410) and attempt == 0:
                                    upstream.close()
                                    _evict_track_stream_cache(vid)
                                    stream_url = get_audio_stream_url(vid)
                                    if not stream_url:
                                        return
                                    continue
                                with upstream:
                                    if upstream.status_code in (200, 206):
                                        self._pipe_upstream_chunks(upstream)
                                break
                        return

                # Direct Persistent Pool Stream (for un-cached tracks or mid-song seeks)
                upstream = None
                for attempt in range(2):
                    hdrs = dict(STREAM_HEADERS.get(vid) or {"User-Agent": "Mozilla/5.0"})
                    if range_header:
                        hdrs["Range"] = range_header
                    upstream = STREAM_SESSION.get(stream_url, headers=hdrs, stream=True, timeout=12)
                    if upstream.status_code in (403, 404, 410) and attempt == 0:
                        upstream.close()
                        _evict_track_stream_cache(vid)
                        stream_url = get_audio_stream_url(vid)
                        if not stream_url:
                            self.send_error(404, "Stream expired and could not refresh")
                            return
                        continue
                    break

                with upstream:
                    self.send_response(upstream.status_code)
                    for h in ["Content-Type", "Content-Range", "Content-Length", "Accept-Ranges"]:
                        val = upstream.headers.get(h)
                        if val:
                            self.send_header(h, val)
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()

                    total_size = 0
                    cr = upstream.headers.get("Content-Range", "")
                    if "/" in cr:
                        try:
                            total_size = int(cr.split("/")[-1])
                        except Exception:
                            total_size = 0
                    elif upstream.status_code == 200:
                        try:
                            total_size = int(upstream.headers.get("Content-Length", 0))
                        except Exception:
                            total_size = 0
                    ctype = upstream.headers.get("Content-Type", "audio/mp4")

                    self._pipe_upstream_chunks(
                        upstream,
                        record_head_vid=(vid if req_start == 0 else None),
                        record_total=total_size,
                        record_ctype=ctype
                    )
                return
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                return
            except Exception as e:
                err_str = str(e)
                if "10053" in err_str or "10054" in err_str:
                    return
                log(f"Stream proxy error for {vid}: {e}")
                try:
                    self.send_error(500, f"Streaming error: {e}")
                except Exception:
                    pass
                return

        # 2a. Discover endpoint with 5 categories (25 songs each) + dynamic personalized "For You"
        if parsed.path == "/api/discover":
            src = params.get("source", ["youtube"])[0].lower()
            try:
                catalog = load_categories_catalog()
                platform_cats = catalog.get(src, {})

                lib = load_library_from_disk()
                taste = lib.get("taste_profile", {}).get("artists", {})
                history = lib.get("history", [])

                top_artists = sorted(taste.keys(), key=lambda a: taste[a], reverse=True)
                seed_artist = top_artists[0] if top_artists else ""
                seed_title = history[0].get("title", "") if history else ""

                if not seed_artist:
                    seed_artist = "The Weeknd" if src == "spotify" else "Travis Scott"

                for_you_tracks = get_smart_recommendations(
                    seed_id="",
                    seed_title=seed_title,
                    seed_artist=seed_artist,
                    source=src,
                    exclude_ids=[]
                )

                reason_str = f"Based on your listening to {seed_artist}" if top_artists else f"Curated trending picks for you"
                body = json.dumps({
                    "source": src,
                    "for_you": for_you_tracks[:15],
                    "for_you_reason": reason_str,
                    "categories": platform_cats,
                    "dead_tracks": list(DEAD_TRACK_CACHE)
                }, ensure_ascii=False).encode("utf-8")

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            except Exception as de:
                log(f"Discover endpoint exception: {de}")
                catalog = load_categories_catalog()
                fallback_body = json.dumps({
                    "source": src,
                    "for_you": [],
                    "for_you_reason": "Curated picks for you",
                    "categories": catalog.get(src, {}),
                    "dead_tracks": list(DEAD_TRACK_CACHE)
                }, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(fallback_body)))
                self.end_headers()
                self.wfile.write(fallback_body)
                return

        # 2. Popular / Initial tracks
        if parsed.path == "/api/popular":
            source_filter = params.get('source', ['youtube'])[0].lower()
            if source_filter == 'spotify':
                featured = SPOTIFY_FEATURED
            else:
                featured = YOUTUBE_FEATURED
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps({
                "tracks": featured,
                "dead_tracks": list(DEAD_TRACK_CACHE)
            }).encode("utf-8"))
            return

        # 2b. Quarantine dead/unplayable track endpoint
        if parsed.path == "/api/dead_track":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
            return

        # 2c. Check / Status of Update
        if parsed.path == "/api/update_status":
            with UPDATE_LOCK:
                data = dict(UPDATE_STATE)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode("utf-8"))
            return

        # 2d. Trigger Background Update & Restart
        if parsed.path == "/api/trigger_update":
            ok = trigger_update_download()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "started" if ok else "ignored"}).encode("utf-8"))
            return

        # 3. Search endpoint (Real YouTube vs Real Spotify Mode)
        if parsed.path in ("/api/search", "/api/search_suggest"):
            q = params.get("q", [""])[0].strip()
            source = params.get("source", ["youtube"])[0].lower()
            default_limit = 7 if parsed.path == "/api/search_suggest" else 15
            try:
                limit = max(1, min(25, int(params.get("limit", [str(default_limit)])[0])))
            except Exception:
                limit = default_limit

            if not q:
                results = FEATURED_TRACKS[:limit]
            else:
                results = cached_search_tracks(q, source=source, max_results=limit)

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps({"tracks": results}).encode("utf-8"))
            return

        # 4. Resolve track endpoint
        if parsed.path == "/api/resolve":
            title = params.get("title", [""])[0]
            artist = params.get("artist", [""])[0]
            yt_id = resolve_spotify_to_yt(title, artist)
            match = {"id": yt_id} if yt_id else None

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps({"match": match}).encode("utf-8"))
            return

        if parsed.path == "/api/heartbeat":
            global LAST_HEARTBEAT, HEARTBEAT_RECEIVED
            LAST_HEARTBEAT = time.time()
            HEARTBEAT_RECEIVED = True
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
            return

        if parsed.path == "/api/library":
            data = load_library_from_disk()
            body = json.dumps(data).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/api/recommendations":
            seed_id = params.get("seed_id", [""])[0]
            seed_title = params.get("seed_title", [""])[0]
            seed_artist = params.get("seed_artist", [""])[0]
            src = params.get("source", ["youtube"])[0]
            raw_ex = params.get("exclude_ids", [""])[0]
            exclude_ids = [x.strip() for x in raw_ex.split(",") if x.strip()]

            recs = get_smart_recommendations(seed_id, seed_title, seed_artist, source=src, exclude_ids=exclude_ids)
            if recs:
                queue_preload_batch(recs[:3])

            body = json.dumps({"recommendations": recs}).encode("utf-8")

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/api/preload":
            vid = params.get("id", [""])[0]
            title = params.get("title", [""])[0]
            artist = params.get("artist", [""])[0]
            if vid:
                queue_preload(vid, title, artist)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b'{"status":"preloading"}')
            return

        if parsed.path == "/api/taste":
            lib = load_library_from_disk()
            taste = lib.get("taste_profile", {})
            body = json.dumps({"taste_profile": taste, "history": lib.get("history", [])[:20]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        return super().do_GET()

    def do_POST(self):
        global SHUTDOWN_REQUESTED, IS_MAXIMIZED
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/library":
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                post_body = self.rfile.read(content_len).decode("utf-8") if content_len > 0 else "{}"
                data = json.loads(post_body)
                save_library_to_disk(data)
                res = b'{"status":"saved"}'
            except Exception as e:
                log(f"Failed to process library POST: {e}")
                res = b'{"status":"error"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(res)))
            self.end_headers()
            self.wfile.write(res)
            return

        if parsed.path == "/api/history":
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                post_body = self.rfile.read(content_len).decode("utf-8") if content_len > 0 else "{}"
                data = json.loads(post_body)
                record_track_played(data)
                res = b'{"status":"recorded"}'
            except Exception as e:
                log(f"Failed to record history POST: {e}")
                res = b'{"status":"error"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(res)))
            self.end_headers()
            self.wfile.write(res)
            return

        if parsed.path == "/api/preload_batch":
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                post_body = self.rfile.read(content_len).decode("utf-8") if content_len > 0 else "{}"
                data = json.loads(post_body)
                queue_preload_batch(data.get("tracks", []))
                res = b'{"status":"queued"}'
            except Exception as e:
                log(f"Failed preload_batch POST: {e}")
                res = b'{"status":"error"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(res)))
            self.end_headers()
            self.wfile.write(res)
            return

        if parsed.path in ("/api/shutdown", "/api/window/close"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            try:
                self.wfile.write(b'{"status":"closing"}')
                self.wfile.flush()
            except Exception:
                pass
            threading.Thread(target=safe_close_window, daemon=True).start()
            return

        if parsed.path == "/api/window/minimize":
            if WEBVIEW_WINDOW:
                try:
                    WEBVIEW_WINDOW.minimize()
                except Exception:
                    pass
            elif user32:
                hwnd = find_app_window()
                if hwnd:
                    user32.ShowWindow(hwnd, 6)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b'{"status":"minimized"}')
            return

        if parsed.path == "/api/window/maximize":
            if WEBVIEW_WINDOW:
                try:
                    if IS_MAXIMIZED:
                        WEBVIEW_WINDOW.restore()
                        IS_MAXIMIZED = False
                    else:
                        WEBVIEW_WINDOW.maximize()
                        IS_MAXIMIZED = True
                except Exception:
                    pass
            elif user32:
                hwnd = find_app_window()
                if hwnd:
                    if user32.IsZoomed(hwnd):
                        user32.ShowWindow(hwnd, 9)
                    else:
                        user32.ShowWindow(hwnd, 3)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b'{"status":"toggled"}')
            return

        if parsed.path == "/api/window/drag":
            hwnd = find_app_window()
            if hwnd and user32:
                user32.ReleaseCapture()
                user32.SendMessageW(hwnd, 0x00A1, 2, 0)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b'{"status":"drag"}')
            return

        self.send_error(404, "Endpoint not found")

    def log_message(self, format, *args):
        pass

class ThreadPooledHTTPServer(http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, server_address, RequestHandlerClass):
        super().__init__(server_address, RequestHandlerClass)
        self.executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=16,
            thread_name_prefix="HttpWorker"
        )

    def process_request(self, request, client_address):
        self.executor.submit(self.process_request_thread, request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)

    def handle_error(self, request, client_address):
        import traceback
        log(f"HTTP Server Exception:\n{traceback.format_exc()}")

    def server_close(self):
        super().server_close()
        try:
            self.executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

def get_server(preferred_ports=(8420, 8421, 8422, 3844, 3000)):
    for p in preferred_ports:
        try:
            srv = ThreadPooledHTTPServer(("127.0.0.1", p), DualStreamHandler)
            log(f"Successfully bound server on port {p}")
            return srv, p
        except OSError:
            continue
    srv = ThreadPooledHTTPServer(("127.0.0.1", 0), DualStreamHandler)
    p = srv.server_address[1]
    log(f"Bound server on dynamic port {p}")
    return srv, p

def wait_for_server(port, max_seconds=4.0):
    start = time.time()
    url = f"http://127.0.0.1:{port}/api/popular"
    while time.time() - start < max_seconds:
        try:
            with urllib.request.urlopen(url, timeout=0.5) as resp:
                if resp.status == 200:
                    log(f"Server verified responding on port {port}")
                    return True
        except Exception:
            time.sleep(0.1)
    log(f"Server readiness timeout on port {port}")
    return False

def launch_native_window(url):
    edge_paths = [
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe")
    ]
    chrome_paths = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe")
    ]

    profile_dir = os.path.join(tempfile.gettempdir(), "TubeFast_Profile")
    os.makedirs(profile_dir, exist_ok=True)

    for exe in edge_paths + chrome_paths:
        if os.path.exists(exe):
            cmd = [
                exe,
                f"--app={url}",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--autoplay-policy=no-user-gesture-required",
                "--enable-features=WindowControlsOverlay",
                "--window-size=1280,840"
            ]
            log(f"Launching desktop window via: {exe}")
            subprocess.Popen(cmd, creationflags=0x08000000)
            return

    log("Opening default browser.")
    webbrowser.open(url)

if __name__ == "__main__":
    enforce_single_instance()
    log("Lightning Player startup initiated.")
    server, port = get_server()
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    threading.Thread(target=preload_worker_loop, daemon=True).start()
    threading.Thread(target=memory_watchdog_thread, daemon=True).start()
    threading.Thread(target=warmup_initial_catalog, daemon=True).start()
    threading.Thread(target=auto_update_watchdog_thread, daemon=True).start()

    if not wait_for_server(port):
        log("Warning: Proceeding with window launch despite readiness check timeout.")

    app_url = f"http://127.0.0.1:{port}"

    profile_dir = os.path.join(os.path.expanduser("~"), ".tubefast_profile")
    os.makedirs(profile_dir, exist_ok=True)
    os.environ["WEBVIEW2_USER_DATA_FOLDER"] = profile_dir

    used_pywebview = False
    try:
        import webview
        log("Launching 100% frameless desktop window via pywebview (WebView2).")
        WEBVIEW_WINDOW = webview.create_window(
            title="Lightning Player",
            url=app_url,
            width=1280,
            height=840,
            frameless=True,
            easy_drag=False,
            resizable=True,
            text_select=True,
            background_color="#0b0e14"
        )
        used_pywebview = True
        webview.start(debug=False)
        log("pywebview window closed.")
    except Exception as e:
        log(f"pywebview startup failed ({e}); falling back to browser window.")
        used_pywebview = False

    if not used_pywebview:
        launch_native_window(app_url)
        # Watchdog loop: Keep server alive while window is open
        start_time = time.time()
        stripped_decorations = False
        try:
            while True:
                time.sleep(0.5)
                if not stripped_decorations:
                    hwnd = find_app_window()
                    if hwnd:
                        strip_window_decorations(hwnd)
                        stripped_decorations = True
                if SHUTDOWN_REQUESTED:
                    log("Shutdown requested by UI client.")
                    break
                if HEARTBEAT_RECEIVED:
                    if time.time() - LAST_HEARTBEAT > 300.0:
                        hwnd = find_app_window()
                        if not (hwnd and user32 and user32.IsWindow(hwnd)):
                            log("Heartbeat timed out and desktop window closed. Server shutting down.")
                            break
                else:
                    if time.time() - start_time > 120.0:
                        hwnd = find_app_window()
                        if not (hwnd and user32 and user32.IsWindow(hwnd)):
                            log("Initial client heartbeat timed out after 120 seconds.")
                            break
        except KeyboardInterrupt:
            pass

    log("Shutting down server.")
    try:
        server.shutdown()
    except Exception:
        pass
