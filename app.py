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
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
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
    try:
        if "DISCORD_RPC" in globals() and DISCORD_RPC:
            DISCORD_RPC.shutdown()
    except Exception:
        pass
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
            if isinstance(data.get("taste_profile"), dict):
                taste_profile = data["taste_profile"]
            elif data.get("reset_taste"):
                taste_profile = {"artists": {}}
            else:
                taste_profile = {"artists": {}}
                if os.path.exists(LIBRARY_FILE):
                    try:
                        with open(LIBRARY_FILE, "r", encoding="utf-8") as ef:
                            existing = json.load(ef)
                        if isinstance(existing, dict) and isinstance(existing.get("taste_profile"), dict):
                            taste_profile = existing["taste_profile"]
                    except Exception:
                        pass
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

def clear_history_on_disk():
    with LIBRARY_LOCK:
        try:
            liked = []
            playlists = []
            if os.path.exists(LIBRARY_FILE):
                try:
                    with open(LIBRARY_FILE, "r", encoding="utf-8") as ef:
                        existing = json.load(ef)
                    if isinstance(existing, dict):
                        liked = existing.get("liked", [])
                        playlists = existing.get("playlists", [])
                except Exception:
                    pass
            payload = {
                "liked": liked,
                "playlists": playlists,
                "history": [],
                "taste_profile": {"artists": {}},
                "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            }
            tmp_path = LIBRARY_FILE + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
            if os.path.exists(LIBRARY_FILE):
                os.replace(tmp_path, LIBRARY_FILE)
            else:
                os.rename(tmp_path, LIBRARY_FILE)
        except Exception as e:
            log(f"Error clearing history on disk: {e}")
            return False

    with REC_CACHE_LOCK:
        EXPLORE_CATALOG_CACHE.clear()
        YT_MIX_CACHE.clear()
        SPOTIFY_RADIO_POOL_CACHE.clear()
        SIMILAR_ARTISTS_CACHE.clear()
        RECENT_RECOMMENDED_IDS.clear()
        RECENT_RECOMMENDED_KEYS.clear()
    log("Cleared listening history, taste profile, and discovery caches.")
    return True

_VERSION_NOISE_RE = re.compile(
    r'\b(?:official\s+(?:music\s+)?(?:video|audio|lyric\s+video|visualizer)|'
    r'lyric\s+video|lyrics|visualizer|slowed\s*(?:&|\+|and)?\s*reverb|slowed|reverb|'
    r'sped\s*up|nightcore|8d\s*audio|bass\s*boosted|remaster(?:ed)?|explicit|clean|'
    r'radio\s*edit|acoustic|live\s+performance|audio\s*only|hd|4k|hq)\b',
    flags=re.IGNORECASE
)

def parse_track_metadata(title, artist):
    clean_title = (title or "").strip()
    title_prefix_artists = []
    feat_artists = []

    # Strip brackets like (Lyrics), (Official Music Video), [Audio], etc.
    bracket_pat = r'\s*[\(\[](?:official|music|video|lyrics?|audio|visualizer|hd|4k|hq|remastered?|explicit|clean|prod|produced|slowed|reverb|sped\s*up|live|version|remix|edit)[^\)\]]*[\)\]]'
    clean_title = re.sub(bracket_pat, '', clean_title, flags=re.IGNORECASE).strip()

    # If title has 'Artist - Song'
    if ' - ' in clean_title:
        p1, p2 = clean_title.split(' - ', 1)
        if 0 < len(p1.strip()) < 45:
            for sub in re.split(r'\s*(?:feat\.?|ft\.?|featuring|&|,)\s+', p1.strip(), flags=re.IGNORECASE):
                if sub.strip():
                    title_prefix_artists.append(sub.strip())
            clean_title = p2.strip()

    # Extract features from title: ft., feat., featuring
    feat_pat = r'(?:feat\.?|ft\.?|featuring)\s+([^,\(\)\[\]\-]+)'
    feats = re.findall(feat_pat, clean_title, flags=re.IGNORECASE)
    for f in feats:
        clean_title = re.sub(r'(?:feat\.?|ft\.?|featuring)\s+' + re.escape(f), '', clean_title, flags=re.IGNORECASE).strip()
        for sub in re.split(r'[,&/]', f):
            if sub.strip():
                feat_artists.append(sub.strip())

    clean_title = _VERSION_NOISE_RE.sub('', clean_title).strip()
    clean_title = re.sub(r'\s*[\(\[\{\)\]\}]\s*', ' ', clean_title).strip()
    clean_title = re.sub(r'\s{2,}', ' ', clean_title).strip(" -|•")

    # Raw artist cleanup & collaborative splitting (main artist BEFORE featured artists)
    raw = (artist or "").strip()
    raw = re.sub(r'\s*-\s*Topic$', '', raw, flags=re.IGNORECASE)
    raw = re.sub(r'VEVO$', '', raw, flags=re.IGNORECASE).strip()
    generic_channels = {
        'fox music', 'lyrical lemonade', 'trap city', 'various artists', 'unknown artist',
        'trap nation', 'chillhop music', 'lofi girl synthwave', 'worldstarhiphop', 'raptv',
        'colors', 'genius', 'proximity', 'ncs', 'nocopyrightsounds', 'monstercat',
        'cloudkid', 'elevator', 'dank music channel'
    }
    raw_artists = []
    if raw and raw.lower() not in generic_channels:
        for sub in re.split(r'\s*(?:feat\.?|ft\.?|featuring|&|,)\s+', raw, flags=re.IGNORECASE):
            if sub.strip():
                raw_artists.append(sub.strip())

    # Deduplicate while preserving priority: title_prefix -> main artist -> featured artists
    seen = set()
    final_artists = []
    for a in title_prefix_artists + raw_artists + feat_artists:
        norm = a.lower()
        if norm not in seen and len(a) > 1:
            seen.add(norm)
            final_artists.append(a)

    primary_artist = final_artists[0] if final_artists else (raw or "Unknown Artist")
    secondary_artists = final_artists[1:] if len(final_artists) > 1 else []

    return clean_title, primary_artist, secondary_artists

def get_song_title_keys(title, artist=''):
    """Extract distinct canonical title fingerprints (stripping slowed/reverb/lyrics/remixes) for duplicate prevention."""
    t = (title or "").strip()
    a = (artist or "").strip()

    bracket_pat = r'\s*[\(\[][^\)\]]*[\)\]]'
    clean_t = re.sub(bracket_pat, '', t, flags=re.IGNORECASE).strip()
    feat_pat = r'\b(?:feat\.?|ft\.?|featuring)\b.*$'
    clean_t = re.sub(feat_pat, '', clean_t, flags=re.IGNORECASE).strip()
    clean_t = _VERSION_NOISE_RE.sub('', clean_t).strip()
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

RECENT_RECOMMENDED_IDS = deque(maxlen=40)
RECENT_RECOMMENDED_KEYS = deque(maxlen=60)

SIMILAR_ARTISTS_CACHE = {}
YT_MIX_CACHE = {}
DEEZER_ARTIST_CACHE = {}
SPOTIFY_RADIO_POOL_CACHE = {}
ARTIST_DETAIL_CACHE = {}
ALBUM_DETAIL_CACHE = {}
EXPLORE_CATALOG_CACHE = {}
REC_CACHE_LOCK = threading.Lock()

# Genre taxonomy and clustering for intelligent, genre-locked recommendations
GENRE_FAMILIES = [
    ("latin", ["urbano latino", "latin urban", "latin", "latino", "reggaeton", "música mexicana", "regional mexicano", "musica mexicana", "bachata", "salsa", "corridos"]),
    ("rap", ["hip-hop/rap", "hip-hop", "hip hop", "gangsta rap", "hardcore rap", "trap", "drill", "rap", "dirty south"]),
    ("pop", ["dance-pop", "teen pop", "synth-pop", "indie pop", "electropop", "k-pop", "pop"]),
    ("rnb", ["r&b/soul", "r&b", "soul", "neo-soul", "contemporary r&b"]),
    ("rock", ["alternative", "alt-rock", "metal", "hard rock", "punk", "indie rock", "grunge", "rock"]),
    ("edm", ["dance", "electronic", "edm", "house", "techno", "dubstep", "trance"]),
    ("lofi", ["lo-fi", "chillhop", "ambient", "chill", "study beats"]),
    ("country", ["country", "americana", "bluegrass"])
]

CATEGORY_TO_FAMILY = {
    "hiphop_central": "rap",
    "rap_trap": "rap",
    "drill_underground": "rap",
    "viral_remix": "rap",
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
        ("youtube", "viral_remix"), ("spotify", "latin_fire"), ("spotify", "pop_hits"),
        ("spotify", "rnb_soul"), ("spotify", "edm_dance"), ("youtube", "rock_alt"), ("youtube", "chill_lofi")
    ]
    for src, cname in cat_order:
        fam = CATEGORY_TO_FAMILY.get(cname)
        if not fam:
            continue
        cdata = cat.get(src, {}).get(cname, {})
        tracks = cdata.get("tracks", [])
        # Pass 1: assign lead/primary artists per category first so cameo features don't hijack a featured artist's home genre
        for t in tracks:
            t_copy = dict(t)
            t_copy["source"] = src
            FAMILY_TO_TRACKS[fam][src].append(t_copy)
            art = t.get("artist", "")
            if art:
                parts = re.split(r'\s*(?:feat\.?|ft\.?|&|,|x)\s+', art, flags=re.IGNORECASE)
                lead = (parts[0] if parts else "").strip()
                if lead and len(lead) > 1:
                    low = lead.lower()
                    if low not in ARTIST_TO_FAMILY:
                        ARTIST_TO_FAMILY[low] = fam
                        FAMILY_TO_ARTISTS[fam].add(lead)
                if art.lower() not in ARTIST_TO_FAMILY:
                    ARTIST_TO_FAMILY[art.lower()] = fam
                    FAMILY_TO_ARTISTS[fam].add(art)
    # Pass 2: index secondary featured collaborators only if not already claimed as a lead artist
    for src, cname in cat_order:
        fam = CATEGORY_TO_FAMILY.get(cname)
        if not fam:
            continue
        cdata = cat.get(src, {}).get(cname, {})
        for t in cdata.get("tracks", []):
            art = t.get("artist", "")
            if art:
                for sub_art in re.split(r'\s*(?:feat\.?|ft\.?|&|,|x)\s+', art, flags=re.IGNORECASE):
                    clean_art = sub_art.strip()
                    if clean_art and len(clean_art) > 1:
                        low = clean_art.lower()
                        if low not in ARTIST_TO_FAMILY:
                            ARTIST_TO_FAMILY[low] = fam
                            FAMILY_TO_ARTISTS[fam].add(clean_art)
    GENRE_CATALOG_INITIALIZED = True
    log(f"Genre catalog initialized: {len(ARTIST_TO_FAMILY)} artists indexed across {len(FAMILY_TO_ARTISTS)} genre families.")

def _match_genre_tag(raw_genre):
    rg = (raw_genre or "").lower()
    if not rg:
        return None
    for fam, tags in GENRE_FAMILIES:
        for tag in tags:
            if tag in rg:
                return fam
    return None

def detect_genre_family(seed_title, seed_artist):
    init_genre_catalog()
    clean_title, primary_art, sec_arts = parse_track_metadata(seed_title, seed_artist)
    candidates = [primary_art] + sec_arts + [(seed_artist or "").strip()]

    for cand in candidates:
        c_low = (cand or "").strip().lower()
        if not c_low or c_low == "unknown artist":
            continue
        if c_low in ARTIST_TO_FAMILY:
            return ARTIST_TO_FAMILY[c_low]
        for known_art, fam in ARTIST_TO_FAMILY.items():
            if len(known_art) >= 4 and (known_art == c_low or (known_art in c_low and len(c_low) - len(known_art) < 8)):
                ARTIST_TO_FAMILY[c_low] = fam
                return fam

    # Real-time Apple iTunes Search API resolution on true primary artist (never raw channel name)
    query_art = primary_art if (primary_art and primary_art.lower() != "unknown artist") else ""
    if query_art:
        try:
            url = f"https://itunes.apple.com/search?term={urllib.parse.quote(query_art)}&entity=musicArtist&limit=2"
            r = STREAM_SESSION.get(url, timeout=2.5)
            if r.status_code == 200:
                results = r.json().get("results", [])
                for item in results:
                    fam = _match_genre_tag(item.get("primaryGenreName"))
                    if fam:
                        q_low = query_art.lower()
                        ARTIST_TO_FAMILY[q_low] = fam
                        FAMILY_TO_ARTISTS[fam].add(query_art)
                        log(f"Detected genre '{fam}' (iTunes artist '{query_art}': '{item.get('primaryGenreName')}')")
                        return fam
        except Exception as e:
            log(f"iTunes artist genre lookup failed for '{query_art}': {e}")

    # Song-level iTunes fallback when channel/artist alone wasn't matched
    song_q = f"{query_art} {clean_title}".strip()
    if song_q and len(song_q) >= 4:
        try:
            url = f"https://itunes.apple.com/search?term={urllib.parse.quote(song_q)}&media=music&entity=song&limit=1"
            r = STREAM_SESSION.get(url, timeout=2.5)
            if r.status_code == 200:
                results = r.json().get("results", [])
                if results:
                    fam = _match_genre_tag(results[0].get("primaryGenreName"))
                    if fam:
                        if query_art:
                            ARTIST_TO_FAMILY[query_art.lower()] = fam
                            FAMILY_TO_ARTISTS[fam].add(query_art)
                        return fam
        except Exception:
            pass

    # Keyword detection (no blind default to rap for unknown artists!)
    t_low = f"{seed_title or ''} {seed_artist or ''}".lower()
    keyword_rules = [
        ("latin", ("reggaeton", "bachata", "corridos", "salsa", "urbano latino", "musica mexicana", "dembow")),
        ("lofi", ("lofi", "lo-fi", "chillhop", "study beat", "sleep beat")),
        ("rock", ("rock", "metal", "punk", "grunge", "alt rock", "guitar")),
        ("edm", ("edm", "house mix", "techno", "dubstep", "electronic", "synthwave")),
        ("country", ("country", "nashville", "bluegrass")),
        ("rnb", ("r&b", "rnb", "neo soul", "slow jams")),
        ("pop", ("synthpop", "dance pop", "pop hits")),
        ("rap", ("drill", "freestyle", "rap", "trap", "hip hop", "hiphop"))
    ]
    for fam, kws in keyword_rules:
        if any(kw in t_low for kw in kws):
            return fam

    return "unknown"

def get_deezer_artist_info(artist_name):
    """Resolve and cache canonical Deezer artist ID & name for an artist."""
    clean_name = (artist_name or "").strip()
    if not clean_name or clean_name.lower() == "unknown artist":
        return None, ""
    key = clean_name.lower()
    now = time.time()
    with REC_CACHE_LOCK:
        cached = DEEZER_ARTIST_CACHE.get(key)
        if cached and now - cached[0] < 21600:
            return cached[1], cached[2]

    aid, official_name = None, ""
    try:
        r1 = STREAM_SESSION.get(
            f"https://api.deezer.com/search/artist?q={urllib.parse.quote(clean_name)}&limit=5",
            timeout=2.8
        )
        if r1.status_code == 200:
            artists = r1.json().get("data") or []
            if artists:
                best = artists[0]
                for a in artists:
                    if (a.get("name") or "").strip().lower() == key:
                        best = a
                        break
                aid = best.get("id")
                official_name = (best.get("name") or clean_name).strip()
    except Exception as e:
        log(f"Deezer artist lookup skipped for '{clean_name}': {e}")

    with REC_CACHE_LOCK:
        if len(DEEZER_ARTIST_CACHE) > 400:
            DEEZER_ARTIST_CACHE.clear()
        DEEZER_ARTIST_CACHE[key] = (now, aid, official_name)
    return aid, official_name

def _format_deezer_track(tr, sim_tier=0):
    """Convert a Deezer track object into a Spotify-mode track dict & register metadata."""
    if not isinstance(tr, dict):
        return None
    dz_id = tr.get("id")
    title = (tr.get("title") or tr.get("title_short") or "").strip()
    art_obj = tr.get("artist") or {}
    artist = (art_obj.get("name") or "").strip()
    dur_s = int(tr.get("duration") or 0)
    if not dz_id or not title or not artist or dur_s < 30 or dur_s > 600:
        return None
    tid = f"sp-dz-{dz_id}"
    m, s_sec = divmod(dur_s, 60)
    alb = tr.get("album") or {}
    thumb = alb.get("cover_big") or alb.get("cover_medium") or alb.get("cover_small") or ""
    SPOTIFY_META_CACHE[tid] = (title, artist)
    return {
        "id": tid,
        "source": "spotify",
        "title": title,
        "artist": artist,
        "duration": f"{m}:{s_sec:02d}",
        "thumbnail": thumb,
        "_sim_tier": sim_tier,
        "_dz_lead": artist.lower(),
    }

def get_deezer_similar_artists(artist_name, limit=8):
    """Fetch closely related artists in the exact sub-genre/era via Deezer related-artist graph."""
    clean_name = (artist_name or "").strip()
    if not clean_name or clean_name.lower() == "unknown artist":
        return []
    key = clean_name.lower()
    now = time.time()
    with REC_CACHE_LOCK:
        cached = SIMILAR_ARTISTS_CACHE.get(key)
        if cached and now - cached[0] < 7200:
            return list(cached[1])[:limit]

    similar = []
    try:
        aid, _ = get_deezer_artist_info(clean_name)
        if aid:
            r2 = STREAM_SESSION.get(
                f"https://api.deezer.com/artist/{aid}/related?limit={max(limit, 8)}",
                timeout=2.8
            )
            if r2.status_code == 200:
                rel_items = r2.json().get("data") or []
                for a in rel_items:
                    nm = (a.get("name") or "").strip()
                    if nm:
                        similar.append(nm)
                        if a.get("id"):
                            with REC_CACHE_LOCK:
                                DEEZER_ARTIST_CACHE.setdefault(nm.lower(), (now, a["id"], nm))
    except Exception as e:
        log(f"Deezer related-artist lookup skipped for '{clean_name}': {e}")

    with REC_CACHE_LOCK:
        if len(SIMILAR_ARTISTS_CACHE) > 200:
            SIMILAR_ARTISTS_CACHE.clear()
        SIMILAR_ARTISTS_CACHE[key] = (now, similar)
    return similar[:limit]

def get_deezer_spotify_radio_pool(primary_seed, secondary_seeds=None, limit_related=6):
    """Fetch high-precision curated artist radio + lead-artist-filtered related top tracks from Deezer."""
    clean_seed = (primary_seed or "").strip()
    if not clean_seed or clean_seed.lower() == "unknown artist":
        return [], []
    key = clean_seed.lower()
    now = time.time()

    with REC_CACHE_LOCK:
        cached = SPOTIFY_RADIO_POOL_CACHE.get(key)
        if cached and now - cached[0] < 1800:
            tracks_copy = []
            for item in cached[1]:
                SPOTIFY_META_CACHE[item["id"]] = (item["title"], item["artist"])
                tracks_copy.append(dict(item))
            return tracks_copy, list(cached[2])

    aid, official_seed_name = get_deezer_artist_info(clean_seed)
    if not aid:
        return [], []

    radio_raw = []
    seed_top_raw = []
    related_items = []
    rel_names = []

    def _fetch_radio():
        r = STREAM_SESSION.get(f"https://api.deezer.com/artist/{aid}/radio?limit=25", timeout=3.0)
        return (r.json().get("data") or []) if r.status_code == 200 else []

    def _fetch_related():
        r = STREAM_SESSION.get(f"https://api.deezer.com/artist/{aid}/related?limit=8", timeout=2.8)
        return (r.json().get("data") or []) if r.status_code == 200 else []

    def _fetch_top(ra_id, ra_name, top_lim=5, max_keep=5):
        r = STREAM_SESSION.get(f"https://api.deezer.com/artist/{ra_id}/top?limit={top_lim}", timeout=2.8)
        items = (r.json().get("data") or []) if r.status_code == 200 else []
        ra_low = ra_name.strip().lower()
        filtered = []
        for tr in items:
            lead_name = ((tr.get("artist") or {}).get("name") or "").strip()
            _, lead_pri, _ = parse_track_metadata("", lead_name)
            lead_low = (lead_pri or lead_name).strip().lower()
            # Strict lead-artist equality prevents cameo pollution (e.g. pop/EDM tracks featuring a rap/RnB artist)
            if lead_low == ra_low:
                filtered.append(tr)
        return filtered[:max_keep]

    pool_tracks = []
    seen_dz_ids = set()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=9) as ex:
            f_rad = ex.submit(_fetch_radio)
            f_rel = ex.submit(_fetch_related)
            f_seed_top = ex.submit(_fetch_top, aid, official_seed_name or clean_seed, 8, 8)
            try:
                related_items = f_rel.result(timeout=3.0) or []
            except Exception:
                related_items = []

            rel_targets = []
            seen_target_ids = {aid}
            for ra in related_items:
                nm = (ra.get("name") or "").strip()
                rid = ra.get("id")
                if nm:
                    rel_names.append(nm)
                    if rid:
                        with REC_CACHE_LOCK:
                            DEEZER_ARTIST_CACHE.setdefault(nm.lower(), (now, rid, nm))
                        if rid not in seen_target_ids and len(rel_targets) < limit_related:
                            seen_target_ids.add(rid)
                            rel_targets.append((rid, nm))

            if secondary_seeds:
                for sec in secondary_seeds[:2]:
                    if sec and sec.strip().lower() != key:
                        s_aid, s_name = get_deezer_artist_info(sec)
                        if s_aid and s_aid not in seen_target_ids:
                            seen_target_ids.add(s_aid)
                            rel_targets.append((s_aid, s_name or sec))

            top_futs = [ex.submit(_fetch_top, rid, rname, 5, 5) for rid, rname in rel_targets]
            try:
                radio_raw = f_rad.result(timeout=3.2) or []
            except Exception:
                radio_raw = []
            try:
                seed_top_raw = f_seed_top.result(timeout=2.8) or []
            except Exception:
                seed_top_raw = []

            rel_top_raw = []
            if top_futs:
                done, _ = concurrent.futures.wait(top_futs, timeout=3.0)
                for tf in top_futs:
                    if tf in done:
                        try:
                            rel_top_raw.extend(tf.result() or [])
                        except Exception:
                            pass

        # Populate SIMILAR_ARTISTS_CACHE so caller does not need a duplicate /related round-trip
        if rel_names:
            with REC_CACHE_LOCK:
                if len(SIMILAR_ARTISTS_CACHE) > 200:
                    SIMILAR_ARTISTS_CACHE.clear()
                SIMILAR_ARTISTS_CACHE[key] = (now, rel_names)

        # Tier 0: Curated Radio tracks from other artists + lead-matched Related Artist Top tracks
        # Tier 1: Same primary_seed tracks (from Radio + Seed Top)
        for tr in radio_raw:
            dz_id = tr.get("id")
            if not dz_id or dz_id in seen_dz_ids:
                continue
            lead_name = ((tr.get("artist") or {}).get("name") or "").strip()
            _, lead_pri, _ = parse_track_metadata("", lead_name)
            tier = 1 if (lead_pri or lead_name).strip().lower() == key else 0
            fmt = _format_deezer_track(tr, sim_tier=tier)
            if fmt:
                seen_dz_ids.add(dz_id)
                pool_tracks.append(fmt)

        for tr in rel_top_raw:
            dz_id = tr.get("id")
            if not dz_id or dz_id in seen_dz_ids:
                continue
            fmt = _format_deezer_track(tr, sim_tier=0)
            if fmt:
                seen_dz_ids.add(dz_id)
                pool_tracks.append(fmt)

        for tr in seed_top_raw:
            dz_id = tr.get("id")
            if not dz_id or dz_id in seen_dz_ids:
                continue
            fmt = _format_deezer_track(tr, sim_tier=1)
            if fmt:
                seen_dz_ids.add(dz_id)
                pool_tracks.append(fmt)
    except Exception as e:
        log(f"Deezer Spotify radio pool error for '{clean_seed}': {e}")

    if pool_tracks:
        with REC_CACHE_LOCK:
            if len(SPOTIFY_RADIO_POOL_CACHE) > 120:
                SPOTIFY_RADIO_POOL_CACHE.clear()
            SPOTIFY_RADIO_POOL_CACHE[key] = (now, [dict(x) for x in pool_tracks], list(rel_names))

    return [dict(x) for x in pool_tracks], list(rel_names)

STYLE_CURATIONS = [
    {
        "id": "hiphop_central",
        "name": "Hip-Hop & Trap",
        "family": "rap",
        "deezer_genre_id": 116,
        "tagline": "Heavy 808s, street anthems & modern rap",
        "gradient": "linear-gradient(135deg, rgba(124, 58, 237, 0.45), rgba(232, 121, 249, 0.22))",
        "accent": "#a855f7",
        "artists": ["Kendrick Lamar", "Future", "Travis Scott", "Drake", "Metro Boomin", "Don Toliver", "21 Savage", "Lil Baby", "King Von", "Gunna"]
    },
    {
        "id": "rnb_soul",
        "name": "Late Night R&B",
        "family": "rnb",
        "deezer_genre_id": 165,
        "tagline": "Alt-R&B, vocals & after-hours rotations",
        "gradient": "linear-gradient(135deg, rgba(236, 72, 153, 0.4), rgba(99, 102, 241, 0.25))",
        "accent": "#f472b6",
        "artists": ["SZA", "The Weeknd", "Frank Ocean", "Brent Faiyaz", "Summer Walker", "Daniel Caesar", "Bryson Tiller", "Chris Brown", "Jhené Aiko", "PARTYNEXTDOOR"]
    },
    {
        "id": "drill_street",
        "name": "Drill & Street",
        "family": "rap",
        "deezer_genre_id": 116,
        "tagline": "Chicago, NY & ATL drill essentials",
        "gradient": "linear-gradient(135deg, rgba(239, 68, 68, 0.42), rgba(15, 23, 42, 0.45))",
        "accent": "#f87171",
        "artists": ["King Von", "Lil Durk", "Pop Smoke", "Polo G", "G Herbo", "NBA YoungBoy", "Chief Keef", "NLE Choppa", "Lil Tjay", "Sleepy Hallow"]
    },
    {
        "id": "pop_hits",
        "name": "Pop & Chart",
        "family": "pop",
        "deezer_genre_id": 132,
        "tagline": "Global hits & chart-topping hooks",
        "gradient": "linear-gradient(135deg, rgba(56, 189, 248, 0.42), rgba(124, 58, 237, 0.25))",
        "accent": "#38bdf8",
        "artists": ["Taylor Swift", "Ariana Grande", "Sabrina Carpenter", "Dua Lipa", "Billie Eilish", "Doja Cat", "Olivia Rodrigo", "Justin Bieber", "Post Malone"]
    },
    {
        "id": "latin_fire",
        "name": "Latin & Urbano",
        "family": "latin",
        "deezer_genre_id": 197,
        "tagline": "Reggaeton, urbano & corrida heat",
        "gradient": "linear-gradient(135deg, rgba(249, 115, 22, 0.42), rgba(239, 68, 68, 0.25))",
        "accent": "#fb923c",
        "artists": ["Bad Bunny", "Feid", "Karol G", "Rauw Alejandro", "Anuel AA", "Myke Towers", "Peso Pluma", "J Balvin"]
    },
    {
        "id": "dance_electronic",
        "name": "Dance & Club",
        "family": "edm",
        "deezer_genre_id": 113,
        "tagline": "House rhythms, club flips & electronic drops",
        "gradient": "linear-gradient(135deg, rgba(16, 185, 129, 0.42), rgba(6, 182, 212, 0.25))",
        "accent": "#34d399",
        "artists": ["Fred again..", "Calvin Harris", "Disclosure", "Daft Punk", "Kaytranada", "ODESZA", "RÜFÜS DU SOL", "Skrillex"]
    }
]

APPLE_RSS_CACHE = {}
STYLE_COVERS_CACHE = {}

_ALBUM_EDITION_RE = re.compile(
    r'\s*[\(\[]\s*(?:deluxe|explicit|clean|expanded|special|collector|bonus|anniversary|remaster(?:ed)?|international|complete|super\s*deluxe|chopped|slowed)[^\)\]]*[\)\]]|\s*-\s*(?:single|ep|deluxe)$',
    flags=re.IGNORECASE
)

def _normalize_album_dedup_key(title, artist=""):
    clean_t = _ALBUM_EDITION_RE.sub("", (title or "").strip()).strip()
    # Second pass in case two stacked tags exist like "Album (Deluxe) [Explicit]"
    clean_t = _ALBUM_EDITION_RE.sub("", clean_t).strip()
    t_norm = re.sub(r'[^a-z0-9]', '', clean_t.lower())
    _, pri_art, _ = parse_track_metadata("", artist or "")
    a_norm = re.sub(r'[^a-z0-9]', '', (pri_art or artist or "").lower())
    return (t_norm or re.sub(r'[^a-z0-9]', '', (title or "").lower()), a_norm)

def _dedupe_album_cards(cards):
    out = []
    seen_ids = set()
    seen_keys = set()
    for c in (cards or []):
        if not c or not c.get("title"):
            continue
        cid = c.get("id")
        if cid and cid in seen_ids:
            continue
        dkey = _normalize_album_dedup_key(c.get("title", ""), c.get("artist", ""))
        if dkey in seen_keys:
            continue
        if cid:
            seen_ids.add(cid)
        seen_keys.add(dkey)
        out.append(c)
    return out

def _format_deezer_artist_card(art_obj, genre_hint=""):
    if not isinstance(art_obj, dict) or not art_obj.get("id") or not art_obj.get("name"):
        return None
    pic = art_obj.get("picture_big") or art_obj.get("picture_medium") or art_obj.get("picture_xl") or art_obj.get("picture") or ""
    nm = art_obj["name"].strip()
    fam = genre_hint or ARTIST_TO_FAMILY.get(nm.lower(), "")
    return {
        "id": f"dz-art-{art_obj['id']}",
        "deezer_id": art_obj["id"],
        "name": nm,
        "picture": pic,
        "picture_small": art_obj.get("picture_medium") or pic,
        "nb_fan": int(art_obj.get("nb_fan") or 0),
        "genre": fam.upper() if fam and fam != "unknown" else "ARTIST",
    }

def _format_deezer_album_card(alb_obj, fallback_artist=""):
    if not isinstance(alb_obj, dict) or not alb_obj.get("id") or not alb_obj.get("title"):
        return None
    art_obj = alb_obj.get("artist") or {}
    art_name = (art_obj.get("name") or fallback_artist or "Unknown Artist").strip()
    rel = (alb_obj.get("release_date") or "").strip()
    year = rel.split("-")[0] if "-" in rel else rel[:4]
    cover = alb_obj.get("cover_big") or alb_obj.get("cover_medium") or alb_obj.get("cover_xl") or alb_obj.get("cover") or ""
    return {
        "id": f"dz-alb-{alb_obj['id']}",
        "deezer_id": alb_obj["id"],
        "title": alb_obj["title"].strip(),
        "artist": art_name,
        "cover": cover,
        "cover_small": alb_obj.get("cover_medium") or cover,
        "release_date": rel,
        "year": year,
        "record_type": (alb_obj.get("record_type") or "album").lower(),
        "nb_tracks": int(alb_obj.get("nb_tracks") or 0),
    }

ARTIST_CARD_CACHE = {}

def _fetch_artist_card_by_name(artist_name, genre_hint=""):
    clean = (artist_name or "").strip()
    if not clean or clean.lower() == "unknown artist":
        return None
    key = clean.lower()
    now = time.time()
    with REC_CACHE_LOCK:
        cached = ARTIST_CARD_CACHE.get(key)
        if cached and now - cached[0] < 3600:
            card = dict(cached[1])
            if genre_hint and card.get("genre") == "ARTIST":
                card["genre"] = genre_hint.upper()
            return card
    for attempt in range(2):
        try:
            r = STREAM_SESSION.get(
                f"https://api.deezer.com/search/artist?q={urllib.parse.quote(clean)}&limit=3",
                timeout=2.6
            )
            if r.status_code == 200:
                rjson = r.json()
                if rjson.get("error") and attempt == 0:
                    time.sleep(0.35)
                    continue
                items = rjson.get("data") or []
                if items:
                    best = items[0]
                    for it in items:
                        if (it.get("name") or "").strip().lower() == key:
                            best = it
                            break
                    card = _format_deezer_artist_card(best, genre_hint=genre_hint)
                    with REC_CACHE_LOCK:
                        DEEZER_ARTIST_CACHE.setdefault(key, (now, best.get("id"), best.get("name", clean)))
                        if card:
                            if len(ARTIST_CARD_CACHE) > 600:
                                ARTIST_CARD_CACHE.clear()
                            ARTIST_CARD_CACHE[key] = (now, card)
                    return card
            break
        except Exception:
            if attempt == 0:
                time.sleep(0.2)
    return None

def get_artist_spotlight(artist_name, source="youtube"):
    """Fetch artist portrait, fan metrics, top tracks, studio albums/EPs, and related artists."""
    init_genre_catalog()
    clean = (artist_name or "").strip()
    if not clean or clean.lower() == "unknown artist":
        return {"artist": None, "top_tracks": [], "albums": [], "related_artists": []}

    _, pri_artist, _ = parse_track_metadata("", clean)
    query_name = pri_artist or clean
    src = "spotify" if str(source).lower() == "spotify" else "youtube"
    ckey = f"{src}:{query_name.lower()}"
    now = time.time()

    with REC_CACHE_LOCK:
        cached = ARTIST_DETAIL_CACHE.get(ckey)
        if cached and now - cached[0] < 3600:
            res = dict(cached[1])
            for tr in res.get("top_tracks", []):
                SPOTIFY_META_CACHE[tr["id"]] = (tr["title"], tr["artist"])
            return res

    aid, official_name = get_deezer_artist_info(query_name)
    if not aid:
        return {"artist": {"name": query_name, "genre": "ARTIST", "picture": "", "nb_fan": 0}, "top_tracks": [], "albums": [], "related_artists": []}

    art_profile = None
    top_raw = []
    albums_raw = []
    rel_raw = []

    def _f_profile():
        r = STREAM_SESSION.get(f"https://api.deezer.com/artist/{aid}", timeout=2.8)
        return r.json() if r.status_code == 200 else None

    def _f_top():
        r = STREAM_SESSION.get(f"https://api.deezer.com/artist/{aid}/top?limit=16", timeout=2.8)
        return (r.json().get("data") or []) if r.status_code == 200 else []

    def _f_albums():
        r = STREAM_SESSION.get(f"https://api.deezer.com/artist/{aid}/albums?limit=30", timeout=3.0)
        return (r.json().get("data") or []) if r.status_code == 200 else []

    def _f_rel():
        r = STREAM_SESSION.get(f"https://api.deezer.com/artist/{aid}/related?limit=10", timeout=2.8)
        return (r.json().get("data") or []) if r.status_code == 200 else []

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        f1 = ex.submit(_f_profile)
        f2 = ex.submit(_f_top)
        f3 = ex.submit(_f_albums)
        f4 = ex.submit(_f_rel)
        try:
            art_profile = f1.result(timeout=3.2)
        except Exception:
            pass
        try:
            top_raw = f2.result(timeout=3.2) or []
        except Exception:
            pass
        try:
            albums_raw = f3.result(timeout=3.4) or []
        except Exception:
            pass
        try:
            rel_raw = f4.result(timeout=3.2) or []
        except Exception:
            pass

    fam = ARTIST_TO_FAMILY.get((official_name or query_name).lower()) or detect_genre_family("", query_name)
    artist_card = _format_deezer_artist_card(art_profile or {"id": aid, "name": official_name or query_name}, genre_hint=fam)

    top_tracks = []
    seen_titles = set()
    for tr in top_raw:
        fmt = _format_deezer_track(tr, sim_tier=0)
        if not fmt:
            continue
        tkey = re.sub(r'[^a-z0-9]', '', fmt["title"].lower())
        if tkey in seen_titles:
            continue
        seen_titles.add(tkey)
        fmt["source"] = src
        fmt.pop("_sim_tier", None)
        fmt.pop("_dz_lead", None)
        alb_obj = tr.get("album") or {}
        if alb_obj.get("id") and alb_obj.get("title"):
            fmt["album"] = alb_obj["title"].strip()
            fmt["album_id"] = f"dz-alb-{alb_obj['id']}"
        top_tracks.append(fmt)

    raw_formatted = []
    for a in albums_raw:
        card = _format_deezer_album_card(a, fallback_artist=official_name or query_name)
        if card:
            raw_formatted.append(card)
    albums_formatted = _dedupe_album_cards(raw_formatted)

    # Sort full albums first by release_date desc, then EPs/singles by release_date desc
    type_rank = {"album": 0, "ep": 1, "single": 2, "compile": 3}
    albums_formatted.sort(key=lambda x: (type_rank.get(x["record_type"], 4), -(int(x["year"]) if x["year"].isdigit() else 0)))

    related_cards = []
    for ra in rel_raw[:8]:
        rc = _format_deezer_artist_card(ra, genre_hint=fam)
        if rc:
            related_cards.append(rc)

    payload = {
        "artist": artist_card,
        "genre": fam,
        "top_tracks": top_tracks[:15],
        "albums": albums_formatted[:20],
        "related_artists": related_cards,
    }
    with REC_CACHE_LOCK:
        if len(ARTIST_DETAIL_CACHE) > 80:
            ARTIST_DETAIL_CACHE.clear()
        ARTIST_DETAIL_CACHE[ckey] = (now, payload)
    return payload

def get_album_detail(album_id="", artist_hint="", title_hint="", source="youtube"):
    """Fetch full album metadata and ordered playable tracklist for Spotify or YouTube playback."""
    src = "spotify" if str(source).lower() == "spotify" else "youtube"
    num_id = ""
    raw_id = (album_id or "").strip()
    if raw_id.startswith("dz-alb-"):
        num_id = raw_id.replace("dz-alb-", "", 1)
    elif raw_id.isdigit():
        num_id = raw_id

    if not num_id and (title_hint or artist_hint):
        q_search = f"{artist_hint} {title_hint}".strip()
        try:
            rs = STREAM_SESSION.get(
                f"https://api.deezer.com/search/album?q={urllib.parse.quote(q_search)}&limit=5",
                timeout=2.8
            )
            if rs.status_code == 200:
                cands = rs.json().get("data") or []
                if cands:
                    num_id = str(cands[0]["id"])
        except Exception:
            pass

    if not num_id:
        return {"album": None, "tracks": []}

    ckey = f"{src}:{num_id}"
    now = time.time()
    with REC_CACHE_LOCK:
        cached = ALBUM_DETAIL_CACHE.get(ckey)
        if cached and now - cached[0] < 7200:
            res = dict(cached[1])
            for tr in res.get("tracks", []):
                SPOTIFY_META_CACHE[tr["id"]] = (tr["title"], tr["artist"])
            return res

    try:
        r = STREAM_SESSION.get(f"https://api.deezer.com/album/{num_id}", timeout=3.2)
        if r.status_code != 200:
            return {"album": None, "tracks": []}
        data = r.json()
        if not data or not data.get("id") or data.get("error"):
            return {"album": None, "tracks": []}

        album_card = _format_deezer_album_card(data)
        genres_list = [g.get("name") for g in ((data.get("genres") or {}).get("data") or []) if g.get("name")]
        if album_card:
            album_card["genres"] = genres_list
            album_card["label"] = data.get("label") or ""
            album_card["nb_tracks"] = int(data.get("nb_tracks") or len((data.get("tracks") or {}).get("data") or []))

        cover = album_card["cover"] if album_card else ""
        alb_title = album_card["title"] if album_card else ""
        raw_tracks = (data.get("tracks") or {}).get("data") or []
        tracks = []
        for idx, tr in enumerate(raw_tracks):
            dz_id = tr.get("id")
            t_title = (tr.get("title") or tr.get("title_short") or "").strip()
            t_art = ((tr.get("artist") or {}).get("name") or (album_card["artist"] if album_card else "")).strip()
            dur_s = int(tr.get("duration") or 0)
            if not dz_id or not t_title:
                continue
            m, s_sec = divmod(max(0, dur_s), 60)
            tid = f"sp-dz-{dz_id}"
            SPOTIFY_META_CACHE[tid] = (t_title, t_art)
            tracks.append({
                "id": tid,
                "source": src,
                "title": t_title,
                "artist": t_art,
                "album": alb_title,
                "album_id": f"dz-alb-{num_id}",
                "track_number": int(tr.get("track_position") or (idx + 1)),
                "duration": f"{m}:{s_sec:02d}" if dur_s > 0 else "Studio",
                "thumbnail": cover,
                "category": detect_genre_family("", t_art),
            })

        payload = {"album": album_card, "tracks": tracks}
        with REC_CACHE_LOCK:
            if len(ALBUM_DETAIL_CACHE) > 120:
                ALBUM_DETAIL_CACHE.clear()
            ALBUM_DETAIL_CACHE[ckey] = (now, payload)
        return payload
    except Exception as e:
        log(f"Album detail fetch error for {num_id}: {e}")
        return {"album": None, "tracks": []}

def search_artists_and_albums(query, limit_artists=6, limit_albums=8):
    """Fast concurrent Deezer artist & album search for Discovery and top Search enrichment."""
    q = (query or "").strip()
    if not q:
        return [], []
    ckey = f"search:{q.lower()}:{limit_artists}:{limit_albums}"
    now = time.time()
    with REC_CACHE_LOCK:
        cached = EXPLORE_CATALOG_CACHE.get(ckey)
        if cached and now - cached[0] < 900:
            return list(cached[1][0]), list(cached[1][1])

    artists_out = []
    albums_out = []

    def _s_art():
        r = STREAM_SESSION.get(f"https://api.deezer.com/search/artist?q={urllib.parse.quote(q)}&limit={limit_artists}", timeout=2.2)
        return (r.json().get("data") or []) if r.status_code == 200 else []

    def _s_alb():
        fetch_lim = min(30, max(12, limit_albums * 2))
        r = STREAM_SESSION.get(f"https://api.deezer.com/search/album?q={urllib.parse.quote(q)}&limit={fetch_lim}", timeout=2.4)
        return (r.json().get("data") or []) if r.status_code == 200 else []

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        f_a = ex.submit(_s_art)
        f_b = ex.submit(_s_alb)
        try:
            for a in (f_a.result(timeout=2.4) or []):
                card = _format_deezer_artist_card(a)
                if card:
                    artists_out.append(card)
        except Exception:
            pass
        try:
            for b in (f_b.result(timeout=2.6) or []):
                card = _format_deezer_album_card(b)
                if card:
                    albums_out.append(card)
        except Exception:
            pass

    albums_out = _dedupe_album_cards(albums_out)[:limit_albums]

    if artists_out or albums_out:
        with REC_CACHE_LOCK:
            if len(EXPLORE_CATALOG_CACHE) > 100:
                EXPLORE_CATALOG_CACHE.clear()
            EXPLORE_CATALOG_CACHE[ckey] = (now, (artists_out, albums_out))
    return artists_out, albums_out

def fetch_apple_top_albums(limit=35):
    """Fetch live US Most-Played Albums (rss.applemarketingtools -> iTunes US RSS + Deezer chart backup)."""
    now = time.time()
    with REC_CACHE_LOCK:
        cached = APPLE_RSS_CACHE.get("apple_albums_master")
        if cached and now - cached[0] < 600:
            return list(cached[1])[:limit]
    out = []
    for feed_size in (50, 10):
        try:
            r = STREAM_SESSION.get(
                f"https://rss.applemarketingtools.com/api/v2/us/music/most-played/{feed_size}/albums.json",
                timeout=3.0
            )
            if r.status_code == 200:
                results = (r.json().get("feed") or {}).get("results") or []
                for it in results:
                    title = (it.get("name") or "").strip()
                    artist = (it.get("artistName") or "").strip()
                    if not title or not artist:
                        continue
                    gnames = [g.get("name") for g in (it.get("genres") or []) if isinstance(g, dict) and g.get("name")]
                    if any("holiday" in gn.lower() or "christmas" in gn.lower() for gn in gnames):
                        continue
                    art_url = (it.get("artworkUrl100") or "").replace("100x100bb", "500x500bb")
                    rel = (it.get("releaseDate") or "").strip()
                    yr = rel.split("-")[0] if "-" in rel else rel[:4]
                    out.append({
                        "id": f"apl-alb-{it.get('id', '')}",
                        "apple_id": it.get("id", ""),
                        "title": title,
                        "artist": artist,
                        "cover": art_url,
                        "cover_small": (it.get("artworkUrl100") or "").replace("100x100bb", "250x250bb"),
                        "release_date": rel,
                        "year": yr,
                        "record_type": "album",
                        "genres": gnames,
                    })
                if out:
                    break
        except Exception as e:
            log(f"Apple RSS albums ({feed_size}) fetch fallback: {e}")

    # Fast reliable backup: iTunes US Hip-Hop/Pop RSS + Deezer genre chart if Marketing RSS timed out
    if len(out) < 10:
        for gid, gname in ((18, "Hip-Hop/Rap"), (15, "R&B/Soul")):
            try:
                ir = STREAM_SESSION.get(f"https://itunes.apple.com/us/rss/topalbums/limit=20/genre={gid}/json", timeout=2.8)
                if ir.status_code == 200:
                    ents = (ir.json().get("feed") or {}).get("entry") or []
                    for ent in ents:
                        title = ((ent.get("im:name") or {}).get("label") or "").strip()
                        artist = ((ent.get("im:artist") or {}).get("label") or "").strip()
                        aid = ((ent.get("id") or {}).get("attributes") or {}).get("im:id") or ""
                        imgs = ent.get("im:image") or []
                        cov = (imgs[-1].get("label") or "").replace("170x170bb", "500x500bb") if imgs else ""
                        rel = ((ent.get("im:releaseDate") or {}).get("label") or "")[:10]
                        if title and artist:
                            out.append({
                                "id": f"apl-it-{aid or abs(hash(title + artist))}",
                                "title": title,
                                "artist": artist,
                                "cover": cov,
                                "cover_small": cov,
                                "release_date": rel,
                                "year": rel[:4] if rel else "",
                                "record_type": "album",
                                "genres": [gname],
                            })
            except Exception:
                pass
        if len(out) < 12:
            out.extend(fetch_deezer_chart_albums(116, 20) or [])

    out = _dedupe_album_cards(out)
    if out:
        with REC_CACHE_LOCK:
            APPLE_RSS_CACHE["apple_albums_master"] = (now, out)
    return out[:limit]

def fetch_apple_top_songs(source="youtube", limit=12):
    """Fetch live US Most-Played Songs with fast iTunes US RSS + Deezer chart backup."""
    src = "spotify" if str(source).lower() == "spotify" else "youtube"
    now = time.time()
    cached_tracks = None
    with REC_CACHE_LOCK:
        cached = APPLE_RSS_CACHE.get("apple_songs_norm_master")
        if cached and now - cached[0] < 600:
            cached_tracks = list(cached[1])

    if cached_tracks is None:
        norm = []
        # 1. Primary: Apple Marketing Tools Most-Played Songs
        for feed_size in (25, 10):
            try:
                r = STREAM_SESSION.get(
                    f"https://rss.applemarketingtools.com/api/v2/us/music/most-played/{feed_size}/songs.json",
                    timeout=2.6
                )
                if r.status_code == 200:
                    for it in ((r.json().get("feed") or {}).get("results") or []):
                        title = (it.get("name") or "").strip()
                        artist = (it.get("artistName") or "").strip()
                        aid = str(it.get("id") or "").strip()
                        if title and artist and aid:
                            norm.append({
                                "id": f"sp-apl-{aid}",
                                "title": title,
                                "artist": artist,
                                "thumbnail": (it.get("artworkUrl100") or "").replace("100x100bb", "500x500bb"),
                            })
                    if norm:
                        break
            except Exception:
                pass

        # 2. Instant fallback: iTunes US Top Songs RSS (~0.4s)
        if len(norm) < 8:
            try:
                ir = STREAM_SESSION.get("https://itunes.apple.com/us/rss/topsongs/limit=25/json", timeout=2.8)
                if ir.status_code == 200:
                    for ent in ((ir.json().get("feed") or {}).get("entry") or []):
                        title = ((ent.get("im:name") or {}).get("label") or "").strip()
                        artist = ((ent.get("im:artist") or {}).get("label") or "").strip()
                        aid = str(((ent.get("id") or {}).get("attributes") or {}).get("im:id") or "")
                        imgs = ent.get("im:image") or []
                        cov = (imgs[-1].get("label") or "").replace("170x170bb", "500x500bb") if imgs else ""
                        if title and artist and aid:
                            norm.append({"id": f"sp-it-{aid}", "title": title, "artist": artist, "thumbnail": cov})
            except Exception:
                pass

        # 3. Secondary backup: Deezer US/Hip-Hop top tracks (~0.3s)
        if len(norm) < 8:
            try:
                dr = STREAM_SESSION.get("https://api.deezer.com/chart/116/tracks?limit=18", timeout=2.5)
                if dr.status_code == 200:
                    for tr in (dr.json().get("data") or []):
                        fmt = _format_deezer_track(tr, sim_tier=0)
                        if fmt:
                            norm.append({
                                "id": fmt["id"],
                                "title": fmt["title"],
                                "artist": fmt["artist"],
                                "thumbnail": fmt.get("thumbnail", ""),
                            })
            except Exception:
                pass

        if norm:
            with REC_CACHE_LOCK:
                APPLE_RSS_CACHE["apple_songs_norm_master"] = (now, norm)
        cached_tracks = norm

    tracks_out = []
    seen_k = set()
    for item in cached_tracks:
        t = item["title"]
        a = item["artist"]
        tid = item["id"]
        k = (re.sub(r'[^a-z0-9]', '', t.lower()), re.sub(r'[^a-z0-9]', '', a.lower()))
        if k in seen_k:
            continue
        seen_k.add(k)
        SPOTIFY_META_CACHE[tid] = (t, a)
        tracks_out.append({
            "id": tid,
            "source": src,
            "title": t,
            "artist": a,
            "duration": "Chart",
            "thumbnail": item.get("thumbnail", ""),
            "category": detect_genre_family(t, a),
            "reason": "Trending Chart Hit",
        })
        if len(tracks_out) >= limit:
            break
    return tracks_out

def fetch_deezer_chart_albums(deezer_genre_id=0, limit=30):
    """Fetch live Deezer chart albums (0=Global, 116=Rap, 165=R&B, 132=Pop, 197=Latin, 152=Rock, 113=Dance)."""
    ckey = f"dz_chart_alb_m:{deezer_genre_id}"
    now = time.time()
    with REC_CACHE_LOCK:
        cached = EXPLORE_CATALOG_CACHE.get(ckey)
        if cached and now - cached[0] < 600:
            return list(cached[1])[:limit]
    cards = []
    for attempt in range(2):
        try:
            r = STREAM_SESSION.get(
                f"https://api.deezer.com/chart/{int(deezer_genre_id)}/albums?limit=45",
                timeout=3.0
            )
            if r.status_code == 200:
                rj = r.json()
                if rj.get("error") and attempt == 0:
                    time.sleep(0.4)
                    continue
                for item in (rj.get("data") or []):
                    ac = _format_deezer_album_card(item)
                    if ac:
                        cards.append(ac)
            break
        except Exception:
            if attempt == 0:
                time.sleep(0.25)
    cards = _dedupe_album_cards(cards)
    if cards:
        with REC_CACHE_LOCK:
            EXPLORE_CATALOG_CACHE[ckey] = (now, cards)
    return cards[:limit]

def get_style_explore_bundle(genre_id="", taste_artists=None, limit_artists=8, limit_albums=12, refresh=False, album_offset_per_artist=0):
    """Build featured artist cards & deduplicated, round-robin interleaved album shelves."""
    init_genre_catalog()
    seed_list = []
    fam_hint = ""
    if genre_id and genre_id not in ("all", "for_you"):
        for sc in STYLE_CURATIONS:
            if sc["id"] == genre_id or sc["family"] == genre_id:
                seed_list = list(sc["artists"])
                fam_hint = sc["family"]
                break
        if not seed_list and genre_id in FAMILY_TO_ARTISTS:
            seed_list = list(FAMILY_TO_ARTISTS[genre_id])[:10]
            fam_hint = genre_id
    else:
        for a in (taste_artists or []):
            _, pri, _ = parse_track_metadata("", a)
            if pri and pri.lower() != "unknown artist" and all(s.lower() != pri.lower() for s in seed_list):
                seed_list.append(pri)
        # Expand 1-hop related artists from top taste seed so albums stay dynamic
        if seed_list and (refresh or len(seed_list) < limit_artists):
            try:
                rels = get_deezer_similar_artists(seed_list[0], limit=6) or []
                for rel_name in rels:
                    if all(s.lower() != rel_name.lower() for s in seed_list):
                        seed_list.append(rel_name)
            except Exception:
                pass
        for default_art in ["Kendrick Lamar", "SZA", "The Weeknd", "Future", "Taylor Swift", "Bad Bunny", "Don Toliver", "Lil Baby", "Brent Faiyaz", "21 Savage"]:
            if len(seed_list) >= max(limit_artists, 10):
                break
            if all(s.lower() != default_art.lower() for s in seed_list):
                seed_list.append(default_art)

    if refresh and len(seed_list) > 2:
        # Keep #1 top seed near front or shuffle full rotation cleanly
        tail = list(seed_list[1:])
        random.shuffle(tail)
        seed_list = [seed_list[0]] + tail if (taste_artists and genre_id in ("", "all", "for_you")) else sorted(seed_list, key=lambda _: random.random())

    seed_sig = ",".join(s.lower() for s in seed_list[:limit_artists])
    ckey = f"bundle:{genre_id}:{seed_sig}:{album_offset_per_artist}"
    now = time.time()
    if not refresh:
        with REC_CACHE_LOCK:
            cached = EXPLORE_CATALOG_CACHE.get(ckey)
            if cached and now - cached[0] < 600:
                return list(cached[1][0]), list(cached[1][1])

    ARTIST_ALBUMS_CACHE_TTL = 1800
    artists_cards = []
    per_artist_buckets = []

    def _load_artist_and_albums(name):
        card = _fetch_artist_card_by_name(name, genre_hint=fam_hint)
        albs = []
        if card and card.get("deezer_id"):
            did = card["deezer_id"]
            alb_ckey = f"art_albs:{did}"
            cached_albs = None
            with REC_CACHE_LOCK:
                c_ent = ARTIST_CARD_CACHE.get(alb_ckey)
                if c_ent and now - c_ent[0] < ARTIST_ALBUMS_CACHE_TTL:
                    cached_albs = list(c_ent[1])
            if cached_albs is not None:
                albs = cached_albs
            else:
                for attempt in range(2):
                    try:
                        ra = STREAM_SESSION.get(
                            f"https://api.deezer.com/artist/{did}/albums?limit=15",
                            timeout=2.6
                        )
                        if ra.status_code == 200:
                            rjson = ra.json()
                            if rjson.get("error") and attempt == 0:
                                time.sleep(0.35)
                                continue
                            raw_albs = []
                            for item in (rjson.get("data") or []):
                                if (item.get("record_type") or "album").lower() in ("album", "ep"):
                                    ac = _format_deezer_album_card(item, fallback_artist=card["name"])
                                    if ac:
                                        raw_albs.append(ac)
                            albs = _dedupe_album_cards(raw_albs)
                            if albs:
                                with REC_CACHE_LOCK:
                                    ARTIST_CARD_CACHE[alb_ckey] = (now, albs)
                        break
                    except Exception:
                        if attempt == 0:
                            time.sleep(0.2)
            if album_offset_per_artist > 0 and len(albs) > 2:
                rot = album_offset_per_artist % len(albs)
                albs = albs[rot:] + albs[:rot]
        return card, albs

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(_load_artist_and_albums, a) for a in seed_list[:limit_artists]]
        done, _ = concurrent.futures.wait(futs, timeout=4.5)
        for f in futs:
            if f in done:
                try:
                    c, albs = f.result()
                    if c:
                        artists_cards.append(c)
                    if albs:
                        per_artist_buckets.append(albs[:4])
                except Exception:
                    pass

    # Round-robin interleave across artists so every slot shows a fresh release instead of two from one artist
    interleaved = []
    max_depth = max((len(b) for b in per_artist_buckets), default=0)
    for depth in range(max_depth):
        for b in per_artist_buckets:
            if depth < len(b):
                interleaved.append(b[depth])
    albums_cards = _dedupe_album_cards(interleaved)[:limit_albums]

    if (artists_cards or albums_cards) and not refresh:
        with REC_CACHE_LOCK:
            if len(EXPLORE_CATALOG_CACHE) > 120:
                EXPLORE_CATALOG_CACHE.clear()
            EXPLORE_CATALOG_CACHE[ckey] = (now, (artists_cards, albums_cards))
    return artists_cards, albums_cards

def get_dynamic_albums_catalog(genre="all", sort_mode="matched", taste_artists=None, offset=0, limit=18, refresh=False):
    """Dynamic Albums Browser source supporting Matched For You, Top Charts, New Releases, genre switching & pagination."""
    g = (genre or "all").strip().lower()
    mode = (sort_mode or "matched").strip().lower()
    if mode not in ("matched", "charts", "new"):
        mode = "matched"

    dz_genre_map = {
        "all": 0, "rap": 116, "hiphop_central": 116, "drill_street": 116,
        "rnb": 165, "rnb_soul": 165, "pop": 132, "pop_hits": 132,
        "latin": 197, "latin_fire": 197, "rock": 152, "edm": 113, "dance_electronic": 113
    }
    dz_gid = dz_genre_map.get(g, 0)

    artists_cards = []
    all_albums = []

    if mode == "charts":
        if g == "all":
            all_albums.extend(fetch_apple_top_albums(50) or [])
        if dz_gid != 0:
            all_albums.extend(fetch_deezer_chart_albums(dz_gid, 40) or [])
        if len(all_albums) < 14:
            arts_b, albs_b = get_style_explore_bundle(g, taste_artists, 8, 24, refresh, (offset // max(1, limit)))
            artists_cards = arts_b
            all_albums.extend(albs_b)
    elif mode == "new":
        rot = 1 if refresh else (offset // max(1, limit))
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            f_ap = ex.submit(fetch_apple_top_albums, 50)
            f_art = ex.submit(get_style_explore_bundle, g, taste_artists, 8, 28, refresh, rot)
            if g == "all":
                try:
                    all_albums.extend(f_ap.result(timeout=4.0) or [])
                except Exception:
                    pass
            try:
                arts_b, albs_b = f_art.result(timeout=5.5)
                artists_cards = arts_b
                all_albums.extend(albs_b)
            except Exception:
                pass
            if g != "all":
                try:
                    ap_all = f_ap.result(timeout=2.0) or []
                    for it in ap_all:
                        g_names = " ".join(it.get("genres") or []).lower()
                        if (g == "rap" and ("hip-hop" in g_names or "rap" in g_names)) or (g in g_names):
                            all_albums.append(it)
                except Exception:
                    pass
        all_albums = _dedupe_album_cards(all_albums)
        all_albums.sort(key=lambda x: (x.get("release_date") or x.get("year") or ""), reverse=True)
    else:
        # "matched": prioritize personalized + 1-hop related artist albums, then US/genre charts
        rot = random.randint(1, 5) if refresh else (offset // max(1, limit))
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            f_art = ex.submit(get_style_explore_bundle, g, taste_artists, 8, 28, refresh, rot)
            f_supp = ex.submit(fetch_apple_top_albums, 24) if dz_gid == 0 else ex.submit(fetch_deezer_chart_albums, dz_gid, 18)
            try:
                arts_b, albs_b = f_art.result(timeout=7.5)
                artists_cards = arts_b
                all_albums.extend(albs_b)
            except Exception:
                pass
            try:
                all_albums.extend(f_supp.result(timeout=4.5) or [])
            except Exception:
                pass

    if not all_albums:
        all_albums.extend(fetch_apple_top_albums(24))

    deduped = _dedupe_album_cards(all_albums)
    if refresh and len(deduped) > 4:
        random.shuffle(deduped)

    sliced = deduped[offset: offset + limit]
    return {
        "artists": artists_cards,
        "albums": sliced,
        "total": len(deduped),
        "has_more": (offset + len(sliced)) < len(deduped),
    }

_STYLE_COVERS_LOCK = threading.Lock()

def get_styles_with_covers():
    """Return STYLE_CURATIONS enriched with up to 4 real cover URLs per vibe, deduplicating concurrent boots."""
    now = time.time()
    with REC_CACHE_LOCK:
        cached = STYLE_COVERS_CACHE.get("styles")
        if cached and now - cached[0] < 3600:
            return cached[1]

    with _STYLE_COVERS_LOCK:
        now2 = time.time()
        with REC_CACHE_LOCK:
            cached2 = STYLE_COVERS_CACHE.get("styles")
            if cached2 and now2 - cached2[0] < 3600:
                return cached2[1]

        unique_artists = []
        seen_a = set()
        for sc in STYLE_CURATIONS:
            for art_name in sc.get("artists", [])[:4]:
                k = art_name.lower()
                if k not in seen_a:
                    seen_a.add(k)
                    unique_artists.append((art_name, sc.get("family", "")))

        pic_map = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            fut_to_key = {ex.submit(_fetch_artist_card_by_name, nm, fam): nm.lower() for nm, fam in unique_artists}
            done, _ = concurrent.futures.wait(list(fut_to_key.keys()), timeout=4.5)
            for f in done:
                try:
                    c = f.result()
                    if c and c.get("picture"):
                        pic_map[fut_to_key[f]] = c["picture"]
                except Exception:
                    pass

        enriched = []
        for sc in STYLE_CURATIONS:
            item = dict(sc)
            item["covers"] = [pic_map[a.lower()] for a in sc.get("artists", [])[:4] if a.lower() in pic_map][:4]
            enriched.append(item)

        if any(len(x["covers"]) >= 2 for x in enriched):
            with REC_CACHE_LOCK:
                STYLE_COVERS_CACHE["styles"] = (now2, enriched)
        return enriched

def get_style_tracks_for_source(genre_id="", source="youtube", artists_cards=None, limit=15):
    """Return curated style tracks tagged with active playback source across both YouTube & Spotify."""
    init_genre_catalog()
    src = "spotify" if str(source).lower() == "spotify" else "youtube"
    fam = genre_id
    for sc in STYLE_CURATIONS:
        if sc["id"] == genre_id or sc["family"] == genre_id:
            fam = sc["family"]
            break

    tracks_out = []
    seen_ids = set()

    # 1. Include platform-native curated genre catalog tracks if present
    native_tracks = list((FAMILY_TO_TRACKS.get(fam) or {}).get(src, []))
    if native_tracks:
        random.shuffle(native_tracks)
        for nt in native_tracks[:limit]:
            tid = nt.get("id")
            if tid and tid not in seen_ids:
                seen_ids.add(tid)
                tcopy = dict(nt)
                tcopy["source"] = src
                tracks_out.append(tcopy)

    # 2. If native platform didn't carry that genre's catalog (e.g. R&B/Pop on YouTube mode), pull top tracks from style artists
    if len(tracks_out) < 10 and artists_cards:
        top_buckets = []
        def _f_art_top(card):
            aid = card.get("deezer_id")
            if not aid:
                return []
            try:
                r = STREAM_SESSION.get(f"https://api.deezer.com/artist/{aid}/top?limit=4", timeout=2.4)
                if r.status_code != 200:
                    return []
                out = []
                for tr in (r.json().get("data") or []):
                    fmt = _format_deezer_track(tr, sim_tier=0)
                    if fmt:
                        fmt["source"] = src
                        fmt.pop("_sim_tier", None)
                        fmt.pop("_dz_lead", None)
                        alb_obj = tr.get("album") or {}
                        if alb_obj.get("id") and alb_obj.get("title"):
                            fmt["album"] = alb_obj["title"].strip()
                            fmt["album_id"] = f"dz-alb-{alb_obj['id']}"
                        out.append(fmt)
                return out
            except Exception:
                return []

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
            futs = [ex.submit(_f_art_top, c) for c in artists_cards[:5]]
            done, _ = concurrent.futures.wait(futs, timeout=2.8)
            for f in futs:
                if f in done:
                    try:
                        b = f.result()
                        if b:
                            top_buckets.append(b)
                    except Exception:
                        pass

        # Interleave across artists round-robin so style station never feels repetitive
        idx = 0
        while len(tracks_out) < limit and any(idx < len(b) for b in top_buckets):
            for b in top_buckets:
                if idx < len(b):
                    t = b[idx]
                    if t["id"] not in seen_ids:
                        seen_ids.add(t["id"])
                        tracks_out.append(t)
                        if len(tracks_out) >= limit:
                            break
            idx += 1

    return tracks_out[:limit]

def get_youtube_mix_radio(video_id, limit=20):
    """Extract YouTube's curated Up-Next / RD Mix radio graph for a seed video ID."""
    vid = (video_id or "").strip()
    if not vid or vid.startswith("sp-") or len(vid) != 11:
        return []
    now = time.time()
    with REC_CACHE_LOCK:
        cached = YT_MIX_CACHE.get(vid)
        if cached and now - cached[0] < 1800:
            return [dict(item) for item in cached[1]]

    tracks = []
    try:
        opts = {
            'quiet': True,
            'no_warnings': True,
            'extract_flat': True,
            'skip_download': True,
            'ignoreerrors': True,
            'playlistend': limit
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}&list=RD{vid}", download=False)
        for e in (info or {}).get("entries", []):
            eid = e.get("id") if e else None
            if not eid or eid == vid:
                continue
            dur = e.get("duration")
            if dur:
                m, s = divmod(int(dur), 60)
                h, m = divmod(m, 60)
                dur_str = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
            else:
                dur_str = "3:30"
            tracks.append({
                "id": eid,
                "source": "youtube",
                "title": e.get("title") or "Unknown Title",
                "artist": e.get("uploader") or e.get("channel") or "Unknown Artist",
                "duration": dur_str,
                "thumbnail": e.get("thumbnail") or f"https://i.ytimg.com/vi/{eid}/hqdefault.jpg",
                "_from_mix": True
            })
    except Exception as e:
        log(f"YouTube RD Mix extraction skipped for {vid}: {e}")

    with REC_CACHE_LOCK:
        if len(YT_MIX_CACHE) > 100:
            YT_MIX_CACHE.clear()
        YT_MIX_CACHE[vid] = (now, tracks)
    return [dict(item) for item in tracks]

def _interleave_similar_tracks(candidates, primary_seed, max_items=20):
    """Order recommendations with similarity tiers, max-2 artist cap, and zero back-to-back same artist."""
    p_seed_low = (primary_seed or "").strip().lower()
    tier0 = []  # Related/similar artists (from Deezer / YT Mix RD)
    tier1 = []  # Other songs by seed artist or same genre catalog
    tier2 = []  # Backfill

    for c in candidates:
        tier = c.pop("_sim_tier", 1)
        if tier == 0:
            tier0.append(c)
        elif tier == 1:
            tier1.append(c)
        else:
            tier2.append(c)

    random.shuffle(tier0)
    random.shuffle(tier1)
    random.shuffle(tier2)
    ordered_pool = tier0 + tier1 + tier2

    selected = []
    artist_counts = {}
    remaining = list(ordered_pool)
    last_artist = ""

    # Pass 1: strict max 2 per artist, never back-to-back same artist
    while remaining and len(selected) < max_items:
        picked_idx = -1
        for i, cand in enumerate(remaining):
            _, c_pri, _ = parse_track_metadata(cand.get("title", ""), cand.get("artist", ""))
            art_key = (c_pri or "").lower()
            cap = 2
            if art_key and artist_counts.get(art_key, 0) >= cap:
                continue
            if art_key and art_key == last_artist:
                continue
            picked_idx = i
            break

        if picked_idx == -1:
            # Relax back-to-back constraint before relaxing max-2 artist cap
            for i, cand in enumerate(remaining):
                _, c_pri, _ = parse_track_metadata(cand.get("title", ""), cand.get("artist", ""))
                art_key = (c_pri or "").lower()
                if not art_key or artist_counts.get(art_key, 0) < 2:
                    picked_idx = i
                    break

        if picked_idx == -1:
            break

        chosen = remaining.pop(picked_idx)
        _, c_pri, _ = parse_track_metadata(chosen.get("title", ""), chosen.get("artist", ""))
        art_key = (c_pri or "").lower()
        artist_counts[art_key] = artist_counts.get(art_key, 0) + 1
        last_artist = art_key
        selected.append(chosen)

    # Pass 2: only if under max_items (small artist pool), top up respecting non-consecutive order
    if len(selected) < max_items and remaining:
        for chosen in remaining:
            if len(selected) >= max_items:
                break
            selected.append(chosen)

    return selected

def _compute_smart_recommendations(seed_id, seed_title, seed_artist, source="youtube", exclude_ids=None, exclude_titles=None, record_history=True, anchor_artist="", anchor_genre=""):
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

    valid_families = ("rap", "pop", "rnb", "latin", "rock", "edm", "lofi", "country")
    _, anchor_pri, _ = parse_track_metadata("", anchor_artist or "")
    anchor_fam = (anchor_genre or "").strip().lower()
    if anchor_fam not in valid_families and anchor_pri:
        anchor_fam = ARTIST_TO_FAMILY.get(anchor_pri.lower(), "unknown")
    if anchor_fam not in valid_families:
        anchor_fam = "unknown"

    # Prevent multi-hop random-walk drift: keep session anchored to chosen genre & seed style
    anchor_drifted = False
    if anchor_fam != "unknown":
        if seed_family == "unknown" or seed_family != anchor_fam:
            seed_family = anchor_fam
            anchor_drifted = True

    log(f"Smart Radio seed: '{clean_title}' | Primary: '{primary_seed}' | Genre: '{seed_family}' (Anchor: '{anchor_pri}'/{anchor_fam}) | Source: {source}")

    # Parallel similarity discovery:
    # - Spotify mode: curated Deezer Artist Radio + lead-matched Related Top tracks (cached 30m, avoids noisy iTunes text search)
    # - YouTube mode: Deezer related artists + YouTube Mix RD radio + anchor recovery + targeted official-audio queries
    is_sp_only = (source == "spotify")
    is_yt_only = (source == "youtube")
    is_mixed = not (is_sp_only or is_yt_only)

    deezer_similars = []
    anchor_similars = []
    deezer_sp_pool = []
    mix_tracks = []

    use_anchor_art = anchor_pri and (anchor_drifted or (anchor_pri.lower() != (primary_seed or "").lower()))

    if is_sp_only:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as sp_exec:
            f_main = sp_exec.submit(get_deezer_spotify_radio_pool, primary_seed, secondary_seeds, 6)
            f_anc = sp_exec.submit(get_deezer_spotify_radio_pool, anchor_pri, None, 4) if anchor_drifted and anchor_pri else None
            deezer_sp_pool, deezer_similars = f_main.result(timeout=4.0)
            if f_anc:
                try:
                    anc_pool, anchor_similars = f_anc.result(timeout=3.5)
                    deezer_sp_pool = list(anc_pool) + list(deezer_sp_pool)
                except Exception:
                    anchor_similars = []
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as sim_exec:
            f_dz = sim_exec.submit(get_deezer_spotify_radio_pool, primary_seed, secondary_seeds, 6) if is_mixed else sim_exec.submit(get_deezer_similar_artists, primary_seed, 8)
            f_anc = sim_exec.submit(get_deezer_similar_artists, anchor_pri, 7) if use_anchor_art else None
            f_mix = sim_exec.submit(get_youtube_mix_radio, seed_id, 22) if (seed_id and len(seed_id) == 11 and not seed_id.startswith("sp-")) else None
            try:
                res_dz = f_dz.result(timeout=3.4)
                if is_mixed and isinstance(res_dz, tuple):
                    deezer_sp_pool, deezer_similars = res_dz
                else:
                    deezer_similars = res_dz or []
            except Exception:
                deezer_similars = []
                deezer_sp_pool = []
            if f_anc:
                try:
                    anchor_similars = f_anc.result(timeout=3.0) or []
                except Exception:
                    anchor_similars = []
            if f_mix:
                try:
                    mix_tracks = f_mix.result(timeout=3.2) or []
                except Exception:
                    mix_tracks = []

    # Vote-infer genre family from verified related artists when primary track uploader/artist wasn't indexed
    if seed_family == "unknown":
        votes = {}
        for sa in (anchor_similars + deezer_similars):
            fam_v = ARTIST_TO_FAMILY.get((sa or "").strip().lower())
            if fam_v:
                votes[fam_v] = votes.get(fam_v, 0) + 1
        if votes:
            seed_family = max(votes.items(), key=lambda kv: kv[1])[0]

    # Supplement with same-genre catalog artists & taste favorites matching the SAME genre family
    fam_artists = [
        a for a in FAMILY_TO_ARTISTS.get(seed_family, [])
        if a.lower() != primary_seed.lower() and a.lower() not in [s.lower() for s in secondary_seeds]
    ] if seed_family != "unknown" else []

    top_artists = sorted(taste.keys(), key=lambda a: taste[a], reverse=True)
    fav_candidates = [
        a for a in top_artists
        if a.lower() != primary_seed.lower()
        and a.lower() not in [s.lower() for s in secondary_seeds]
        and seed_family != "unknown"
        and ARTIST_TO_FAMILY.get(a.lower()) == seed_family
    ]

    sim_artists_ordered = []
    seen_sim_low = {primary_seed.lower()}
    # If track drifted off session genre, pull session anchor artist + anchor similars back to front
    base_sim_chain = (
        ([anchor_pri] + anchor_similars + deezer_similars) if anchor_drifted
        else (deezer_similars + ([anchor_pri] if anchor_pri else []) + anchor_similars[:3])
    )
    for cand_a in (base_sim_chain + secondary_seeds + fav_candidates[:3] + (random.sample(fam_artists, min(5, len(fam_artists))) if fam_artists else [])):
        c_low = (cand_a or "").strip().lower()
        if c_low and c_low not in seen_sim_low and c_low != "unknown artist":
            seen_sim_low.add(c_low)
            sim_artists_ordered.append(cand_a.strip())

    # Cache verified related artists inside seed_family ONLY if not already claimed cleanly in another home genre
    if seed_family != "unknown" and not anchor_drifted:
        for sa in deezer_similars:
            if sa.lower() not in ARTIST_TO_FAMILY:
                ARTIST_TO_FAMILY[sa.lower()] = seed_family

    # Build targeted platform queries
    sp_queries = []
    yt_queries = []

    raw_sp = list(deezer_sp_pool)
    raw_yt = []

    # Only fall back to iTunes search_spotify if Deezer returned < 8 tracks (e.g. obscure or Unknown Artist seeds)
    if (is_sp_only or is_mixed) and len(raw_sp) < 8:
        for sa in sim_artists_ordered[:4]:
            sp_queries.append((sa, 0))
        if primary_seed and primary_seed.lower() != "unknown artist" and not anchor_drifted:
            sp_queries.append((primary_seed, 1))
        elif anchor_pri:
            sp_queries.append((anchor_pri, 0))
        elif seed_family != "unknown":
            sp_queries.append((f"{seed_family} top hits", 1))

    if is_yt_only or is_mixed:
        yt_need = 4 if len(mix_tracks) < 10 else 3
        for sa in sim_artists_ordered[:yt_need]:
            yt_queries.append((f"{sa} official audio", 0))
        if anchor_drifted and anchor_pri:
            yt_queries.append((f"{anchor_pri} official audio", 0))
        elif len(mix_tracks) < 8 and primary_seed and primary_seed.lower() != "unknown artist":
            yt_queries.append((f"{primary_seed} official audio", 1))

    # Tag Mix Radio tracks cleanly (skip mix completely if seed artist drifted away from session genre!)
    if not anchor_drifted:
        for mt in mix_tracks:
            _, mt_pri, _ = parse_track_metadata(mt.get("title", ""), mt.get("artist", ""))
            mt["_sim_tier"] = 1 if (primary_seed and mt_pri.lower() == primary_seed.lower()) else 0
            raw_yt.append(mt)

    def run_sp_tagged(q_tier):
        q, tier = q_tier
        res = search_spotify(q, max_results=6)
        for item in res:
            item["_sim_tier"] = tier
        return res

    def run_yt_tagged(q_tier):
        q, tier = q_tier
        res = search_youtube(q, max_results=6)
        for item in res:
            item["_sim_tier"] = tier
        return res

    if sp_queries or yt_queries:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
            f_sp = [executor.submit(run_sp_tagged, qt) for qt in sp_queries[:4]]
            f_yt = [executor.submit(run_yt_tagged, qt) for qt in yt_queries[:4]]

            all_futures = f_sp + f_yt
            if all_futures:
                done, _ = concurrent.futures.wait(all_futures, timeout=3.8)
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

    seen_title_keys = set(exclude_titles or [])
    seen_title_keys.update(get_song_title_keys(seed_title, seed_artist))
    seen_title_keys.update(list(RECENT_RECOMMENDED_KEYS))

    for item in history[:40]:
        if item.get("id"):
            seen_ids.add(item["id"])
        seen_title_keys.update(get_song_title_keys(item.get("title", ""), item.get("artist", "")))

    sim_lower_set = {s.lower() for s in sim_artists_ordered} | ({primary_seed.lower()} if primary_seed else set())
    non_song_noise = ("type beat", "instrumental", "karaoke", "reaction", "podcast", "interview", "full album", "1 hour", "playlist mix")

    def is_valid_song_duration(dur_str):
        if not dur_str or dur_str == "Live" or dur_str == "Studio":
            return True
        parts = str(dur_str).split(":")
        if len(parts) >= 3:
            return False
        if len(parts) == 2:
            try:
                m, s = int(parts[0]), int(parts[1])
                if m > 10 or (m == 0 and s < 30):
                    return False
            except ValueError:
                return False
        return True

    def is_candidate_genre_compatible(c, strict=False):
        t_low = (c.get("title") or "").lower()
        if any(noise in t_low for noise in non_song_noise):
            return False

        _, c_primary, c_secs = parse_track_metadata(c.get("title", ""), c.get("artist", ""))
        c_pri_low = (c_primary or "").lower()
        c_raw_low = (c.get("artist") or "").lower()

        fam = ARTIST_TO_FAMILY.get(c_pri_low) or ARTIST_TO_FAMILY.get(c_raw_low)
        # Never allow an artist explicitly indexed in a conflicting genre (blocks late YouTube RD Mix drift!)
        if fam and seed_family != "unknown" and fam != seed_family:
            if not (c_pri_low in sim_lower_set or (anchor_pri and c_pri_low == anchor_pri.lower())):
                return False

        # Cross-genre safety guard applies to BOTH searches and YouTube Mix RD tracks
        if seed_family == "rap":
            banned = ("bad bunny", "feid", "karol g", "ozuna", "peso pluma", "rauw alejandro", "anuel aa", "j balvin", "maluma", "daddy yankee", "taylor swift", "harry styles", "dua lipa", "olivia rodrigo", "ed sheeran", "katy perry", "bts", "sabrina carpenter", "chappell roan", "morgan wallen", "luke combs", "linkin park", "nirvana", "metallica")
            if any(b in c_raw_low or b in t_low for b in banned):
                return False
        elif seed_family == "pop":
            banned = ("king von", "lil durk", "pooh shiesty", "nba youngboy", "fivio foreign", "peso pluma", "metallica", "slipknot")
            if any(b in c_raw_low or b in t_low for b in banned):
                return False
        elif seed_family == "latin":
            banned = ("king von", "lil baby", "polo g", "pop smoke", "morgan wallen", "taylor swift", "linkin park")
            if any(b in c_raw_low or b in t_low for b in banned):
                return False
        elif seed_family == "rock":
            banned = ("bad bunny", "king von", "lil baby", "sexyy red", "ice spice", "morgan wallen", "taylor swift")
            if any(b in c_raw_low or b in t_low for b in banned):
                return False
        elif seed_family == "rnb":
            banned = ("king von", "pooh shiesty", "peso pluma", "morgan wallen", "metallica", "slipknot")
            if any(b in c_raw_low or b in t_low for b in banned):
                return False

        if c_pri_low in sim_lower_set or any(sa in c_raw_low for sa in sim_lower_set if len(sa) >= 4):
            return True

        if c.get("_from_mix"):
            return True

        if seed_family == "unknown":
            return not strict

        if fam:
            return fam == seed_family

        if strict:
            return False

        return True

    def process_bucket(raw_list, strict_genre=False):
        cleaned = []
        for c in raw_list:
            cid = c.get("id")
            cdur = c.get("duration")
            if not cid or cid in DEAD_TRACK_CACHE or not is_valid_song_duration(cdur):
                continue
            if cid in seen_ids:
                continue
            if not is_candidate_genre_compatible(c, strict=strict_genre):
                continue

            c_keys = get_song_title_keys(c.get("title", ""), c.get("artist", ""))
            if not c_keys or is_duplicate_song(c_keys, seen_title_keys):
                continue

            seen_ids.add(cid)
            seen_title_keys.update(c_keys)
            cleaned.append(c)
        return cleaned

    sp_pool = process_bucket(raw_sp) if (is_sp_only or is_mixed) else []
    yt_pool = process_bucket(raw_yt) if (is_yt_only or is_mixed) else []

    # Same-genre catalog backfill ONLY (never cross-genre random tracks)
    if seed_family != "unknown":
        fam_tracks = FAMILY_TO_TRACKS.get(seed_family, {"spotify": [], "youtube": []})
        if (is_sp_only or is_mixed) and len(sp_pool) < 10 and fam_tracks.get("spotify"):
            bf = [dict(x, _sim_tier=2) for x in fam_tracks["spotify"]]
            random.shuffle(bf)
            sp_pool.extend(process_bucket(bf, strict_genre=True))
        if (is_yt_only or is_mixed) and len(yt_pool) < 10 and fam_tracks.get("youtube"):
            bf = [dict(x, _sim_tier=2) for x in fam_tracks["youtube"]]
            random.shuffle(bf)
            yt_pool.extend(process_bucket(bf, strict_genre=True))

    # Secondary Deezer-guided YouTube wave if long-session exclusions thinned out yt_pool
    if (is_yt_only or is_mixed) and len(yt_pool) < 6 and len(sim_artists_ordered) > 3:
        extra_yt = []
        extra_queries = [(f"{sa} official audio", 0) for sa in sim_artists_ordered[4:7]]
        if extra_queries:
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex2:
                f_ex = [ex2.submit(run_yt_tagged, qt) for qt in extra_queries]
                done2, _ = concurrent.futures.wait(f_ex, timeout=3.0)
                for f in f_ex:
                    if f in done2:
                        try:
                            extra_yt.extend(f.result())
                        except Exception:
                            pass
        if extra_yt:
            yt_pool.extend(process_bucket(extra_yt))

    # Strict genre-locked fallback from featured ONLY when genuinely sparse & genre-matched (never dump random genres)
    if (is_sp_only or is_mixed) and len(sp_pool) < 4 and seed_family != "unknown":
        bf_sp = [dict(x, _sim_tier=2) for x in SPOTIFY_FEATURED]
        sp_pool.extend(process_bucket(bf_sp, strict_genre=True))
    if (is_yt_only or is_mixed) and len(yt_pool) < 4 and seed_family != "unknown":
        bf_yt = [dict(x, _sim_tier=2) for x in YOUTUBE_FEATURED]
        yt_pool.extend(process_bucket(bf_yt, strict_genre=True))

    sp_ordered = _interleave_similar_tracks(sp_pool, primary_seed, max_items=20) if sp_pool else []
    yt_ordered = _interleave_similar_tracks(yt_pool, primary_seed, max_items=20) if yt_pool else []

    for c in sp_ordered:
        c["source"] = "spotify"
        c.pop("_from_mix", None)
        c.pop("_dz_lead", None)
        _, c_pri, _ = parse_track_metadata(c.get("title", ""), c.get("artist", ""))
        if primary_seed and primary_seed.lower() in (c.get("artist") or "").lower():
            c["reason"] = f"Spotify • More from {primary_seed}"
        elif deezer_similars and any(s.lower() == c_pri.lower() for s in deezer_similars):
            c["reason"] = f"Spotify • Similar to {primary_seed}"
        else:
            c["reason"] = f"Spotify • {c_pri} ({seed_family.upper()})" if seed_family != "unknown" else f"Spotify • Radio for {primary_seed}"

    for c in yt_ordered:
        c["source"] = "youtube"
        c.pop("_from_mix", None)
        c.pop("_dz_lead", None)
        _, c_pri, _ = parse_track_metadata(c.get("title", ""), c.get("artist", ""))
        if primary_seed and primary_seed.lower() in (c.get("artist") or "").lower():
            c["reason"] = f"YouTube • More from {primary_seed}"
        elif deezer_similars and any(s.lower() == c_pri.lower() for s in deezer_similars):
            c["reason"] = f"YouTube • Similar to {primary_seed}"
        else:
            c["reason"] = f"YouTube • {seed_family.capitalize()} Radio" if seed_family != "unknown" else f"YouTube • Radio for {primary_seed}"

    def _record_rec_history(recs):
        if not record_history:
            return
        for c in recs[:6]:
            RECENT_RECOMMENDED_IDS.append(c["id"])
            for k in get_song_title_keys(c.get("title", ""), c.get("artist", "")):
                RECENT_RECOMMENDED_KEYS.append(k)

    sim_meta = [sa.lower() for sa in sim_artists_ordered[:15]]

    if is_sp_only:
        final_recs = sp_ordered[:20]
        _record_rec_history(final_recs)
        return {"recommendations": final_recs, "similar_artists": sim_meta, "seed_genre": seed_family}

    if is_yt_only:
        final_recs = yt_ordered[:20]
        _record_rec_history(final_recs)
        return {"recommendations": final_recs, "similar_artists": sim_meta, "seed_genre": seed_family}

    interleaved = []
    first_pool = list(sp_ordered)
    second_pool = list(yt_ordered)
    while first_pool or second_pool:
        if first_pool:
            interleaved.append(first_pool.pop(0))
        if second_pool:
            interleaved.append(second_pool.pop(0))

    final_recs = interleaved[:20]
    _record_rec_history(final_recs)
    return {"recommendations": final_recs, "similar_artists": sim_meta, "seed_genre": seed_family}

def get_smart_recommendations_with_meta(seed_id, seed_title, seed_artist, source="youtube", exclude_ids=None, exclude_titles=None, record_history=True, anchor_artist="", anchor_genre=""):
    return _compute_smart_recommendations(
        seed_id, seed_title, seed_artist,
        source=source, exclude_ids=exclude_ids, exclude_titles=exclude_titles,
        record_history=record_history, anchor_artist=anchor_artist, anchor_genre=anchor_genre
    )

def get_smart_recommendations(seed_id, seed_title, seed_artist, source="youtube", exclude_ids=None, exclude_titles=None, record_history=True, anchor_artist="", anchor_genre=""):
    return _compute_smart_recommendations(
        seed_id, seed_title, seed_artist,
        source=source, exclude_ids=exclude_ids, exclude_titles=exclude_titles,
        record_history=record_history, anchor_artist=anchor_artist, anchor_genre=anchor_genre
    ).get("recommendations", [])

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
DISCORD_CONFIG_FILE = get_cache_path("tubefast_discord.json")

# Pre-configured Discord Application ID registered as "Lightning Music" on Discord Developer Portal
DEFAULT_DISCORD_CLIENT_ID = "1575660127984427098"

class DiscordPresenceManager:
    """Zero-dependency Windows named-pipe Discord Rich Presence engine (type 2 = Listening)."""

    def __init__(self, config_path, pipe_prefix=r"\\.\pipe\discord-ipc-", default_client_id=None):
        self.config_path = config_path
        self.pipe_prefix = pipe_prefix
        self.default_client_id = DEFAULT_DISCORD_CLIENT_ID if default_client_id is None else str(default_client_id)
        self._lock = threading.Lock()
        self._wakeup = threading.Event()
        self._pipe = None
        self._pipe_path = ""
        self._enabled = True
        self._client_id = ""
        self._connected = False
        self._last_error = ""
        self._current_track = None
        self._desired_seq = 0
        self._sent_seq = -1
        self._last_sent_sig = None
        self._stop = False
        self._load_config()
        if self._enabled and self._client_id:
            self._wakeup.set()
        self._worker = threading.Thread(target=self._run_loop, name="DiscordRPCWorker", daemon=True)
        self._worker.start()

    def _load_config(self):
        env_id = os.environ.get("LIGHTNING_DISCORD_CLIENT_ID", "").strip()
        saved_id = ""
        saved_enabled = True
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                if isinstance(cfg, dict):
                    saved_id = str(cfg.get("client_id") or "").strip()
                    saved_enabled = bool(cfg.get("enabled", True))
            except Exception:
                pass
        self._client_id = saved_id or self.default_client_id or env_id
        self._enabled = saved_enabled

    def _save_config(self):
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump({"client_id": self._client_id, "enabled": self._enabled}, f, indent=2)
        except Exception as e:
            log(f"Discord RPC config save error: {e}")

    def get_status(self):
        with self._lock:
            return {
                "enabled": self._enabled,
                "configured": bool(self._client_id),
                "client_id": self._client_id,
                "connected": self._connected,
                "last_error": self._last_error,
                "current_track": dict(self._current_track) if self._current_track else None,
            }

    def configure(self, client_id=None, enabled=None):
        with self._lock:
            reconnect_needed = False
            if client_id is not None:
                clean_id = re.sub(r"\s+", "", str(client_id)).strip()
                if clean_id != self._client_id:
                    self._client_id = clean_id
                    reconnect_needed = True
            if enabled is not None:
                new_en = bool(enabled)
                if new_en != self._enabled:
                    self._enabled = new_en
                    if not self._enabled:
                        self._last_sent_sig = None
            self._save_config()
            if reconnect_needed:
                self._close_pipe_locked()
                self._last_error = ""
                self._last_sent_sig = None
            self._desired_seq += 1
        self._wakeup.set()
        return self.get_status()

    def update_presence(self, payload):
        with self._lock:
            if not isinstance(payload, dict) or not payload.get("title"):
                self._current_track = None
            else:
                self._current_track = {
                    "title": str(payload.get("title") or "").strip(),
                    "artist": str(payload.get("artist") or "Unknown Artist").strip(),
                    "thumbnail": str(payload.get("thumbnail") or "").strip(),
                    "source": str(payload.get("source") or "youtube").strip(),
                    "album": str(payload.get("album") or "").strip(),
                    "is_playing": bool(payload.get("is_playing", False)),
                    "position": float(payload.get("position") or 0.0),
                    "duration": float(payload.get("duration") or 0.0),
                    "updated_at": time.time(),
                }
            self._desired_seq += 1
        self._wakeup.set()
        return self.get_status()

    def clear_presence(self):
        return self.update_presence(None)

    def shutdown(self):
        self._stop = True
        with self._lock:
            self._current_track = None
            self._desired_seq += 1
        self._wakeup.set()
        try:
            self._worker.join(timeout=1.0)
        except Exception:
            pass
        with self._lock:
            self._close_pipe_locked()

    def _close_pipe_locked(self):
        if self._pipe is not None:
            try:
                self._pipe.close()
            except Exception:
                pass
            self._pipe = None
        self._pipe_path = ""
        self._connected = False

    @staticmethod
    def _encode_packet(opcode, payload_dict):
        raw = json.dumps(payload_dict, ensure_ascii=False).encode("utf-8")
        return struct.pack("<II", opcode, len(raw)) + raw

    def _peek_available(self, pipe_file):
        if os.name != "nt" or not kernel32:
            return 8
        try:
            import msvcrt
            handle = msvcrt.get_osfhandle(pipe_file.fileno())
            avail = ctypes.c_uint32(0)
            ok = kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None)
            if ok:
                return int(avail.value)
        except Exception:
            return 0
        return 0

    def _read_exact(self, pipe_file, nbytes, timeout=1.5):
        buf = bytearray()
        deadline = time.time() + timeout
        while len(buf) < nbytes and time.time() < deadline and not self._stop:
            avail = self._peek_available(pipe_file)
            if avail > 0:
                chunk = pipe_file.read(min(avail, nbytes - len(buf)))
                if not chunk:
                    return None
                buf.extend(chunk)
            else:
                time.sleep(0.02)
        return bytes(buf) if len(buf) == nbytes else None

    def _read_packet(self, pipe_file, timeout=1.5):
        hdr = self._read_exact(pipe_file, 8, timeout=timeout)
        if not hdr or len(hdr) < 8:
            return None, None
        op, length = struct.unpack("<II", hdr)
        if length == 0 or length > 262144:
            return op, {}
        raw = self._read_exact(pipe_file, length, timeout=max(1.0, timeout))
        if not raw:
            return None, None
        try:
            return op, json.loads(raw.decode("utf-8", errors="ignore"))
        except Exception:
            return op, {}

    def _drain_pending(self, pipe_file):
        while self._peek_available(pipe_file) >= 8:
            self._read_packet(pipe_file, timeout=0.05)

    def _connect_pipe(self, client_id):
        if os.name != "nt" or not client_id:
            return None, ""
        last_err = ""
        for idx in range(10):
            path = f"{self.pipe_prefix}{idx}"
            for attempt in range(2):
                f = None
                fd = None
                try:
                    flags = os.O_RDWR | getattr(os, "O_BINARY", 0)
                    fd = os.open(path, flags)
                    f = os.fdopen(fd, "r+b", buffering=0)
                    fd = None
                    f.write(self._encode_packet(0, {"v": 1, "client_id": client_id}))
                    f.flush()
                    op, body = self._read_packet(f, timeout=1.5)
                    if op == 1 and isinstance(body, dict) and body.get("evt") != "ERROR":
                        return f, path
                    if isinstance(body, dict) and body.get("data"):
                        last_err = str((body["data"] or {}).get("message") or "Discord IPC handshake rejected")
                    else:
                        last_err = "Discord IPC handshake rejected"
                    f.close()
                    f = None
                    break
                except FileNotFoundError:
                    break
                except OSError as oe:
                    last_err = str(oe)
                    if f is not None:
                        try:
                            f.close()
                        except Exception:
                            pass
                    if attempt == 0:
                        try:
                            if kernel32:
                                kernel32.WaitNamedPipeW(str(path), 350)
                        except Exception:
                            pass
                        time.sleep(0.08)
                        continue
                except Exception as ex:
                    last_err = str(ex)
                    if f is not None:
                        try:
                            f.close()
                        except Exception:
                            pass
                    break
                finally:
                    if fd is not None:
                        try:
                            os.close(fd)
                        except Exception:
                            pass
        return None, last_err or "Discord desktop client not running"

    @staticmethod
    def _build_activity(track_info):
        if not track_info or not track_info.get("is_playing") or not track_info.get("title"):
            return None, ("idle",)

        title = track_info["title"][:128]
        artist = (track_info.get("artist") or "Lightning Music")[:128]
        src_label = "Spotify" if track_info.get("source") == "spotify" else "YouTube"
        alb = track_info.get("album") or ""
        thumb = track_info.get("thumbnail") or ""
        dur = float(track_info.get("duration") or 0.0)
        pos = float(track_info.get("position") or 0.0)
        elapsed_since = max(0.0, time.time() - float(track_info.get("updated_at") or time.time()))
        cur_pos = max(0.0, pos + elapsed_since)

        now_sec = int(time.time())
        start_ts = max(0, int(now_sec - cur_pos))
        timestamps = {"start": start_ts}
        if 1.0 < dur < 86400.0 and cur_pos < dur + 5.0:
            timestamps["end"] = int(start_ts + dur)

        assets = {
            "large_text": (f"{alb} • Lightning Music" if alb else f"Lightning Music ({src_label})")[:128],
            "small_text": f"Lightning Music • {src_label}",
        }
        if thumb.startswith(("http://", "https://")):
            assets["large_image"] = thumb[:256]

        activity = {
            "type": 2,
            "status_display_type": 0,
            "details": title,
            "state": artist,
            "timestamps": timestamps,
            "assets": assets,
        }
        sig = (title, artist, thumb, int(dur), round(pos), src_label)
        return activity, sig

    def _run_loop(self):
        while not self._stop:
            self._wakeup.wait(timeout=8.0)
            self._wakeup.clear()

            with self._lock:
                enabled = self._enabled
                client_id = self._client_id
                seq = self._desired_seq
                track = dict(self._current_track) if self._current_track else None
                pipe = self._pipe

            if self._stop:
                break

            if not enabled or not client_id:
                if pipe is not None:
                    try:
                        clear_pkt = self._encode_packet(1, {
                            "cmd": "SET_ACTIVITY",
                            "args": {"pid": os.getpid(), "activity": None},
                            "nonce": str(uuid.uuid4())
                        })
                        pipe.write(clear_pkt)
                        pipe.flush()
                    except Exception:
                        pass
                    with self._lock:
                        self._close_pipe_locked()
                        self._last_sent_sig = None
                continue

            if pipe is None:
                new_pipe, info = self._connect_pipe(client_id)
                with self._lock:
                    if new_pipe is not None:
                        self._pipe = new_pipe
                        self._pipe_path = info
                        self._connected = True
                        self._last_error = ""
                        pipe = new_pipe
                    else:
                        self._connected = False
                        self._last_error = info
                if pipe is None:
                    continue

            activity, sig = self._build_activity(track)
            with self._lock:
                if sig == self._last_sent_sig and seq == self._sent_seq:
                    continue

            cmd_payload = {
                "cmd": "SET_ACTIVITY",
                "args": {"pid": os.getpid(), "activity": activity},
                "nonce": str(uuid.uuid4())
            }
            try:
                self._drain_pending(pipe)
                pipe.write(self._encode_packet(1, cmd_payload))
                pipe.flush()
                op, ack = self._read_packet(pipe, timeout=1.0)
                with self._lock:
                    if isinstance(ack, dict) and ack.get("evt") == "ERROR":
                        self._last_error = str((ack.get("data") or {}).get("message") or "SET_ACTIVITY error")
                    else:
                        self._last_error = ""
                        self._last_sent_sig = sig
                        self._sent_seq = seq
            except Exception as e:
                with self._lock:
                    self._close_pipe_locked()
                    self._last_error = str(e)
                    self._last_sent_sig = None

        # Best-effort clear before worker exits
        with self._lock:
            if self._pipe is not None:
                try:
                    self._pipe.write(self._encode_packet(1, {
                        "cmd": "SET_ACTIVITY",
                        "args": {"pid": os.getpid(), "activity": None},
                        "nonce": str(uuid.uuid4())
                    }))
                    self._pipe.flush()
                except Exception:
                    pass
                self._close_pipe_locked()

DISCORD_RPC = DiscordPresenceManager(DISCORD_CONFIG_FILE)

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
                loaded = json.load(f)
                # Drop stale lo-fi study stream clutter
                if isinstance(loaded.get("youtube"), dict):
                    loaded["youtube"].pop("chill_lofi", None)
                if isinstance(loaded.get("spotify"), dict):
                    loaded["spotify"].pop("chill_lofi", None)
                for plat in ["spotify", "youtube"]:
                    for cname, cdata in loaded.get(plat, {}).items():
                        for tr in cdata.get("tracks", []):
                            if isinstance(tr, dict):
                                tr["category"] = cname
                CATEGORIES_CATALOG = loaded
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

        # 2a. Discover endpoint with rich Artists, Albums, Styles, Categories & personalized "For You"
        if parsed.path == "/api/discover":
            src = params.get("source", ["youtube"])[0].lower()
            refresh_mix = params.get("refresh", ["0"])[0] == "1"
            try:
                catalog = load_categories_catalog()
                platform_cats = catalog.get(src, {})

                lib = load_library_from_disk()
                taste = lib.get("taste_profile", {}).get("artists", {})
                history = lib.get("history", [])

                top_artists = sorted(taste.keys(), key=lambda a: taste[a], reverse=True)
                seed_idx = random.randint(0, min(2, len(top_artists) - 1)) if (refresh_mix and len(top_artists) > 1) else 0
                seed_artist = top_artists[seed_idx] if top_artists else ""
                seed_title = history[0].get("title", "") if history else ""

                if not seed_artist:
                    seed_artist = "The Weeknd" if src == "spotify" else "Travis Scott"

                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as dex:
                    f_rec = dex.submit(
                        get_smart_recommendations,
                        "", seed_title, seed_artist, src, [], None, False
                    )
                    f_exp = dex.submit(get_style_explore_bundle, "all", top_artists, 8, 12, refresh_mix, 1 if refresh_mix else 0)
                    f_trd = dex.submit(fetch_apple_top_songs, src, 12)
                    f_sty = dex.submit(get_styles_with_covers)

                    for_you_tracks = f_rec.result(timeout=5.0) or []
                    featured_artists, featured_albums = f_exp.result(timeout=5.0)
                    try:
                        trending_tracks = f_trd.result(timeout=4.0) or []
                    except Exception:
                        trending_tracks = []
                    try:
                        styles_list = f_sty.result(timeout=4.5) or STYLE_CURATIONS
                    except Exception:
                        styles_list = STYLE_CURATIONS

                for t in for_you_tracks:
                    t["source"] = src

                seed_fam = detect_genre_family(seed_title, seed_artist)
                reason_str = f"Tuned to {seed_artist}" + (f" & your {seed_fam.upper()} rotation" if seed_fam != "unknown" else "") if top_artists else "Curated discovery mix for your starter vibe"

                body = json.dumps({
                    "source": src,
                    "for_you": for_you_tracks[:15],
                    "for_you_reason": reason_str,
                    "trending_tracks": trending_tracks,
                    "categories": platform_cats,
                    "featured_artists": featured_artists,
                    "featured_albums": featured_albums,
                    "styles": styles_list,
                    "taste_summary": {
                        "top_artists": top_artists[:6],
                        "seed_artist": seed_artist,
                        "primary_genre": seed_fam,
                        "total_plays": len(history),
                    },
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
                    "featured_artists": [],
                    "featured_albums": [],
                    "styles": STYLE_CURATIONS,
                    "taste_summary": {"top_artists": [], "seed_artist": "", "primary_genre": "unknown", "total_plays": 0},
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

        if parsed.path == "/api/artist_detail":
            name = params.get("name", [""])[0].strip()
            src = params.get("source", ["youtube"])[0].lower()
            data = get_artist_spotlight(name, source=src)
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/api/album":
            alb_id = params.get("id", [""])[0].strip()
            art_hint = params.get("artist", [""])[0].strip()
            tit_hint = params.get("title", [""])[0].strip()
            src = params.get("source", ["youtube"])[0].lower()
            data = get_album_detail(album_id=alb_id, artist_hint=art_hint, title_hint=tit_hint, source=src)
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/api/explore_catalog":
            q = params.get("q", [""])[0].strip()
            genre = params.get("genre", ["all"])[0].strip().lower()
            sort_mode = params.get("sort", ["matched"])[0].strip().lower()
            refresh = params.get("refresh", ["0"])[0] == "1"
            try:
                offset = max(0, int(params.get("offset", ["0"])[0]))
            except Exception:
                offset = 0
            try:
                limit = min(40, max(6, int(params.get("limit", ["18"])[0])))
            except Exception:
                limit = 18
            src = params.get("source", ["youtube"])[0].lower()

            style_tracks = []
            total_albs = 0
            has_more = False
            if q:
                arts, albs = search_artists_and_albums(q, limit_artists=10, limit_albums=max(limit, 18))
                total_albs = len(albs)
            else:
                lib = load_library_from_disk()
                taste = lib.get("taste_profile", {}).get("artists", {})
                top_a = sorted(taste.keys(), key=lambda a: taste[a], reverse=True)
                dyn = get_dynamic_albums_catalog(
                    genre=genre,
                    sort_mode=sort_mode,
                    taste_artists=top_a,
                    offset=offset,
                    limit=limit,
                    refresh=refresh,
                )
                arts = dyn.get("artists", [])
                albs = dyn.get("albums", [])
                total_albs = dyn.get("total", len(albs))
                has_more = bool(dyn.get("has_more", False))
                if genre and genre != "all":
                    style_tracks = get_style_tracks_for_source(genre_id=genre, source=src, artists_cards=arts, limit=15)
            body = json.dumps({
                "query": q,
                "genre": genre,
                "sort": sort_mode,
                "source": src,
                "artists": arts,
                "albums": albs,
                "tracks": style_tracks,
                "total": total_albs,
                "has_more": has_more,
            }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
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

        # 3. Search endpoint (Real YouTube vs Real Spotify Mode + Artists & Albums Enrichment on full search)
        if parsed.path in ("/api/search", "/api/search_suggest"):
            q = params.get("q", [""])[0].strip()
            source = params.get("source", ["youtube"])[0].lower()
            is_suggest = (parsed.path == "/api/search_suggest")
            default_limit = 7 if is_suggest else 15
            try:
                limit = max(1, min(25, int(params.get("limit", [str(default_limit)])[0])))
            except Exception:
                limit = default_limit

            artists_hits = []
            albums_hits = []
            if not q:
                results = FEATURED_TRACKS[:limit]
            elif is_suggest:
                results = cached_search_tracks(q, source=source, max_results=limit)
            else:
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as sx:
                    f_tr = sx.submit(cached_search_tracks, q, source, limit)
                    f_aa = sx.submit(search_artists_and_albums, q, 4, 6)
                    results = f_tr.result(timeout=8.0) or []
                    try:
                        artists_hits, albums_hits = f_aa.result(timeout=2.2)
                    except Exception:
                        artists_hits, albums_hits = [], []

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            payload = {"tracks": results}
            if not is_suggest:
                payload["artists"] = artists_hits
                payload["albums"] = albums_hits
            self.wfile.write(json.dumps(payload).encode("utf-8"))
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
            anchor_artist = params.get("anchor_artist", [""])[0]
            anchor_genre = params.get("anchor_genre", [""])[0]
            src = params.get("source", ["youtube"])[0]
            raw_ex = params.get("exclude_ids", [""])[0]
            exclude_ids = [x.strip() for x in raw_ex.split(",") if x.strip()]
            raw_ext = params.get("exclude_titles", [""])[0]
            exclude_titles = [x.strip() for x in raw_ext.split(",") if x.strip()]

            rec_payload = get_smart_recommendations_with_meta(
                seed_id, seed_title, seed_artist,
                source=src, exclude_ids=exclude_ids, exclude_titles=exclude_titles,
                anchor_artist=anchor_artist, anchor_genre=anchor_genre
            )
            recs = rec_payload.get("recommendations", [])
            if recs:
                queue_preload_batch(recs[:3])

            body = json.dumps({
                "recommendations": recs,
                "similar_artists": rec_payload.get("similar_artists", []),
                "seed_genre": rec_payload.get("seed_genre", "unknown")
            }).encode("utf-8")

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

        if parsed.path == "/api/discord_rpc":
            body = json.dumps(DISCORD_RPC.get_status()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        return super().do_GET()

    def do_POST(self):
        global SHUTDOWN_REQUESTED, IS_MAXIMIZED
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/discord_rpc":
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                post_body = self.rfile.read(content_len).decode("utf-8") if content_len > 0 else "{}"
                data = json.loads(post_body) if post_body else {}
                if "client_id" in data or "enabled" in data:
                    status = DISCORD_RPC.configure(
                        client_id=data.get("client_id"),
                        enabled=data.get("enabled")
                    )
                else:
                    status = DISCORD_RPC.update_presence(data)
                body = json.dumps(status).encode("utf-8")
            except Exception as e:
                log(f"Discord RPC POST error: {e}")
                body = json.dumps({"error": str(e)}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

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

        if parsed.path == "/api/clear_history":
            ok = clear_history_on_disk()
            res = b'{"status":"cleared"}' if ok else b'{"status":"error"}'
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
        DISCORD_RPC.shutdown()
    except Exception:
        pass
    try:
        server.shutdown()
    except Exception:
        pass
