"""
Islet - a little island for the top of your Windows screen.

A black pill sits at the top-center of your screen.

  * Compact: time + battery, or a live activity (timer, stopwatch, music).
  * Pop-ups: volume, brightness, copied-to-clipboard, Wi-Fi, camera/mic in use,
    charger, low battery, Caps Lock, new track, timer finished.
  * Hover: music controls, or a dashboard with system stats and quick actions
    (timer, stopwatch, screenshot, mute).
  * Scroll over the island to change the volume.

Run:  .venv\\Scripts\\pythonw.exe island.py
"""

import asyncio
import ctypes
import math
import os
import subprocess
import sys
import threading
import time
import winreg
import winsound
from collections import deque
from ctypes import wintypes

import psutil

try:  # system volume (must be imported before Qt sets up COM)
    from comtypes import CLSCTX_ALL, POINTER, cast
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    HAVE_PYCAW = True
except Exception:
    HAVE_PYCAW = False

from PySide6.QtCore import QAbstractNativeEventFilter, QDate, QDateTime, QTimeZone, QEasingCurve, QElapsedTimer, QLocale, QVariantAnimation, QObject, QPointF, QRectF, Qt, QTime, QTimer, Signal
from PySide6.QtGui import (QRadialGradient, QAction, QBrush, QColor, QCursor, QFont, QFontDatabase, QFontMetrics, QGuiApplication,
                           QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF,
                           QTransform)
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

try:
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as MediaManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
    )
    from winrt.windows.storage.streams import DataReader
    HAVE_WINRT = True
    try:
        from winrt.windows.media import MediaPlaybackAutoRepeatMode as RepeatMode
    except Exception:
        RepeatMode = None
except Exception:  # media just gets disabled
    HAVE_WINRT = False

APP_NAME = "WinIsland"          # internal id (settings folder, registry, single-instance lock)
DISPLAY_NAME = "Islet"          # the name people see
VERSION = "3.7.0"
FROZEN = getattr(sys, "frozen", False)   # True when running as the packaged Islet.exe
ASSETS = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "assets")

# --------------------------------------------------------------------------- #
# Win32 helpers
# --------------------------------------------------------------------------- #
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetTickCount64.restype = ctypes.c_ulonglong
shell32 = ctypes.WinDLL("shell32")
shell32.SHAppBarMessage.argtypes = [wintypes.DWORD, ctypes.c_void_p]
shell32.SHAppBarMessage.restype = ctypes.c_size_t
user32.FindWindowW.restype = wintypes.HWND
user32.FindWindowExW.restype = wintypes.HWND
user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]

user32.GetWindowLongW.restype = wintypes.LONG
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongW.restype = wintypes.LONG
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.GetKeyState.restype = ctypes.c_short
user32.GetAsyncKeyState.restype = ctypes.c_short

GWL_STYLE, GWL_EXSTYLE = -16, -20
WS_CAPTION = 0x00C00000
WS_EX_TRANSPARENT, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x20, 0x80000, 0x08000000
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
CREATE_NO_WINDOW = 0x08000000


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


def caps_lock_on() -> bool:
    return bool(user32.GetKeyState(0x14) & 1)


class APPBARDATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uCallbackMessage", wintypes.UINT),
                ("uEdge", wintypes.UINT), ("rc", wintypes.RECT), ("lParam", wintypes.LPARAM)]


def taskbar_windows():
    """Windows' main taskbar and the ones on other screens."""
    found, h = [user32.FindWindowW("Shell_TrayWnd", None)], 0
    while True:
        h = user32.FindWindowExW(None, h, "Shell_SecondaryTrayWnd", None)
        if not h:
            return [w for w in found if w]
        found.append(h)


def taskbar_state(state=None):
    """Read (or set) Windows' taskbar auto-hide state: 1 = auto-hide, 2 = always on top."""
    abd = APPBARDATA()
    abd.cbSize = ctypes.sizeof(abd)
    abd.hWnd = user32.FindWindowW("Shell_TrayWnd", None)
    if state is None:
        return int(shell32.SHAppBarMessage(0x04, ctypes.byref(abd)))   # ABM_GETSTATE
    abd.lParam = state
    shell32.SHAppBarMessage(0x0A, ctypes.byref(abd))                    # ABM_SETSTATE


class HIGHCONTRAST(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwFlags", wintypes.DWORD), ("lpszDefaultScheme", wintypes.LPWSTR)]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def idle_seconds() -> float:
    li = LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(li)
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return 0.0
    return ((kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000.0


def foreground_exe():
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        return psutil.Process(pid.value).exe()
    except (psutil.Error, OSError):
        return None


def exe_description(path):
    """The app's friendly name from its file properties (e.g. 'Google Chrome'), else the file name."""
    try:
        ver = ctypes.windll.version
        size = ver.GetFileVersionInfoSizeW(path, None)
        if size:
            buf = ctypes.create_string_buffer(size)
            ptr, n = ctypes.c_void_p(), wintypes.UINT()
            ok = ver.GetFileVersionInfoW(path, 0, size, buf) and ver.VerQueryValueW(
                buf, r"\VarFileInfo\Translation", ctypes.byref(ptr), ctypes.byref(n))
            if ok and n.value >= 4:
                lang = (wintypes.WORD * 2).from_address(ptr.value)
                key = "\\StringFileInfo\\%04x%04x\\FileDescription" % (lang[0], lang[1])
                if ver.VerQueryValueW(buf, key, ctypes.byref(ptr), ctypes.byref(n)) and n.value > 1:
                    desc = ctypes.wstring_at(ptr.value).strip()
                    if desc:
                        return desc
    except (OSError, ValueError):
        pass
    return os.path.splitext(os.path.basename(path))[0].capitalize()


def fmt_dur(seconds):
    m = int(seconds) // 60
    if m < 1:
        return "<1m" if seconds else "0m"
    return f"{m // 60}h {m % 60}m" if m >= 60 else f"{m}m"


def foreground_is_fullscreen(own_hwnd: int) -> bool:
    """True when the foreground window covers the whole monitor our island is on."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd or hwnd == own_hwnd:
        return False
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        return False
    if user32.GetWindowLongW(hwnd, GWL_STYLE) & WS_CAPTION == WS_CAPTION:
        return False  # regular windows with a title bar are never "fullscreen"
    mon = user32.MonitorFromWindow(hwnd, 2)
    if mon != user32.MonitorFromWindow(own_hwnd, 2):
        return False
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(mon, ctypes.byref(mi))
    m = mi.rcMonitor
    return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom


def foreground_is_maximized(own_hwnd: int) -> bool:
    """True when a maximized window is in front on the island's monitor (for the Smart visibility mode)."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd or hwnd == own_hwnd or not user32.IsZoomed(hwnd):
        return False
    return user32.MonitorFromWindow(hwnd, 2) == user32.MonitorFromWindow(own_hwnd, 2)


# --------------------------------------------------------------------------- #
# Window mirroring (shows Spotify's own video panel inside the island)
# --------------------------------------------------------------------------- #
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
HDC = HBITMAP = ctypes.c_void_p
user32.GetDC.restype = HDC
user32.GetDC.argtypes = [wintypes.HWND]
user32.ReleaseDC.argtypes = [wintypes.HWND, HDC]
user32.PrintWindow.argtypes = [wintypes.HWND, HDC, wintypes.UINT]
user32.PrintWindow.restype = wintypes.BOOL
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindow.restype = wintypes.HWND
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
gdi32.CreateCompatibleDC.restype = HDC
gdi32.CreateCompatibleDC.argtypes = [HDC]
gdi32.CreateCompatibleBitmap.restype = HBITMAP
gdi32.CreateCompatibleBitmap.argtypes = [HDC, ctypes.c_int, ctypes.c_int]
gdi32.SelectObject.restype = ctypes.c_void_p
gdi32.SelectObject.argtypes = [HDC, ctypes.c_void_p]
gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
gdi32.DeleteDC.argtypes = [HDC]
gdi32.BitBlt.argtypes = [HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, HDC, ctypes.c_int,
                         ctypes.c_int, wintypes.DWORD]
gdi32.GetDIBits.argtypes = [HDC, HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p,
                            wintypes.UINT]
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]

PW_CLIENTONLY, PW_RENDERFULLCONTENT, SRCCOPY = 0x1, 0x2, 0x00CC0020
MIRROR_PROCESS = "spotify.exe"


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


def find_main_window(process_name: str):
    """Largest visible top-level window that belongs to the given process."""
    best, best_area = None, 0
    names = {}

    def cb(hwnd, _):
        nonlocal best, best_area
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4) or not user32.GetWindowTextLengthW(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in names:
            try:
                names[pid.value] = psutil.Process(pid.value).name().lower()
            except Exception:
                names[pid.value] = ""
        if names[pid.value] != process_name:
            return True
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        area = (r.right - r.left) * (r.bottom - r.top)
        if area > best_area:
            best, best_area = hwnd, area
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return best


def client_size(hwnd):
    r = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    return r.right, r.bottom


def capture_window(hwnd, crop=None):
    """Grab a window's contents (even when other windows cover it) as a QImage.

    crop is (x, y, w, h) in the window's client pixels; None grabs everything.
    """
    W, H = client_size(hwnd)
    if W <= 0 or H <= 0:
        return None
    x, y, w, h = crop or (0, 0, W, H)
    x, y = max(0, min(x, W - 1)), max(0, min(y, H - 1))
    w, h = max(1, min(w, W - x)), max(1, min(h, H - y))
    screen = user32.GetDC(None)
    full_dc = gdi32.CreateCompatibleDC(screen)
    full_bmp = gdi32.CreateCompatibleBitmap(screen, W, H)
    old_full = gdi32.SelectObject(full_dc, full_bmp)
    out_dc = gdi32.CreateCompatibleDC(screen)
    out_bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
    old_out = gdi32.SelectObject(out_dc, out_bmp)
    img = None
    try:
        if user32.PrintWindow(hwnd, full_dc, PW_CLIENTONLY | PW_RENDERFULLCONTENT):
            gdi32.BitBlt(out_dc, 0, 0, w, h, full_dc, x, y, SRCCOPY)
            gdi32.SelectObject(out_dc, old_out)
            old_out = None
            bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
            buf = ctypes.create_string_buffer(w * h * 4)
            if gdi32.GetDIBits(out_dc, out_bmp, 0, h, buf, ctypes.byref(bmi), 0):
                img = QImage(buf.raw, w, h, w * 4, QImage.Format_RGB32).copy()
    finally:
        if old_out is not None:
            gdi32.SelectObject(out_dc, old_out)
        gdi32.SelectObject(full_dc, old_full)
        gdi32.DeleteObject(out_bmp)
        gdi32.DeleteObject(full_bmp)
        gdi32.DeleteDC(out_dc)
        gdi32.DeleteDC(full_dc)
        user32.ReleaseDC(None, screen)
    return img


def looks_blank(img: QImage) -> bool:
    small = img.scaled(16, 16, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    values = [small.pixelColor(x, y).lightness() for x in range(16) for y in range(16)]
    return max(values) < 18 or max(values) - min(values) < 4


class WindowMirror(QObject):
    """Captures part of the Spotify window ~20 times a second while `active`."""
    frame = Signal(object, str)   # QImage or None, status: ok / blank / minimized / closed

    def __init__(self, region=None):
        super().__init__()
        self.active = False
        self.region = region      # {"right", "top", "w", "h"} in window pixels, anchored to the right edge
        self.hwnd = None
        threading.Thread(target=self._run, daemon=True).start()

    def crop_for(self, W, H):
        r = self.region
        if not r:  # default: top of Spotify's "Now Playing" panel on the right, where Canvas plays
            w = int(min(400, W * 0.23))
            return W - w - 8, 112, w, int(max(100, (H - 160) * 0.55 - 48))
        w, h = min(r["w"], W), min(r["h"], H)
        return max(0, W - r["right"] - w), max(0, min(r["top"], H - h)), w, h

    def _run(self):
        last_status = None
        while True:
            if not self.active:
                time.sleep(0.15)
                continue
            start = time.perf_counter()
            img, status = None, "closed"
            try:
                if not (self.hwnd and user32.IsWindow(self.hwnd)):
                    self.hwnd = find_main_window(MIRROR_PROCESS)
                if self.hwnd:
                    if user32.IsIconic(self.hwnd):
                        status = "minimized"
                    else:
                        img = capture_window(self.hwnd, self.crop_for(*client_size(self.hwnd)))
                        status = "ok" if img is not None and not looks_blank(img) else "blank"
            except Exception:
                status = "blank"
            if status == "ok" or status != last_status:
                self.frame.emit(img if status == "ok" else None, status)
            last_status = status
            time.sleep(max(0.0, 1 / 20 - (time.perf_counter() - start)))


# --------------------------------------------------------------------------- #
# YouTube music videos (official Data API search + official embedded player)
# --------------------------------------------------------------------------- #
def track_key(info) -> str:
    return f"{info.get('artist', '')} - {info.get('title', '')}".strip(" -").lower() if info else ""


class YouTubeSearch(QObject):
    """Looks up music videos for a song on a background thread."""
    result = Signal(str, object, str)   # track key, [video ids], error message

    def search(self, api_key, track, artist, title):
        threading.Thread(target=self._run, args=(api_key, track, artist, title), daemon=True).start()

    def _run(self, api_key, track, artist, title):
        query = f"{artist} {title} official music video".strip()
        if not api_key:
            self._run_ytdlp(track, query)
            return
        import json
        import urllib.error
        import urllib.parse
        import urllib.request
        url = "https://www.googleapis.com/youtube/v3/search?" + urllib.parse.urlencode({
            "part": "id", "type": "video", "maxResults": 6, "videoEmbeddable": "true",
            "videoCategoryId": "10", "q": query,
        })
        req = urllib.request.Request(url, headers={"X-Goog-Api-Key": api_key})  # key in a header, not the URL
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.load(resp)
            ids = [it["id"]["videoId"] for it in data.get("items", []) if it.get("id", {}).get("videoId")]
            self.result.emit(track, ids, "")
        except urllib.error.HTTPError as e:
            reason = ""
            try:
                body = json.load(e)
                reason = body["error"]["errors"][0].get("reason", "") or body["error"].get("message", "")
            except Exception:
                pass
            msg = {"quotaExceeded": "Daily YouTube search limit reached. Try again tomorrow.",
                   "keyInvalid": "That YouTube API key isn't valid.",
                   "badRequest": "That YouTube API key isn't valid.",
                   "accessNotConfigured": "Turn on \"YouTube Data API v3\" for your key in Google Cloud.",
                   "forbidden": "Turn on \"YouTube Data API v3\" for your key in Google Cloud."}.get(
                reason, f"YouTube search failed ({e.code} {reason}).")
            self.result.emit(track, None, msg)
        except Exception:
            self.result.emit(track, None, "Couldn't reach YouTube. Check your internet connection.")

    def _run_ytdlp(self, track, query):
        """No-key search using yt-dlp (unofficial; may break briefly when YouTube changes)."""
        try:
            import yt_dlp
        except ImportError:
            self.result.emit(track, None, "No-key search needs yt-dlp. Run Setup.bat, or add a YouTube API key.")
            return
        try:
            opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
            with yt_dlp.YoutubeDL(opts) as ydl:
                res = ydl.extract_info(f"ytsearch8:{query}", download=False)
            ids = [e["id"] for e in (res or {}).get("entries", [])
                   if e and e.get("id") and (e.get("duration") or 0) <= 900]  # skip hour-long mixes
            self.result.emit(track, ids, "")
        except Exception:
            self.result.emit(track, None, "Couldn't search YouTube right now. Updating yt-dlp (Setup.bat) "
                                          "or adding an API key may help.")


PLAYER_HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
html,body{margin:0;height:100%;background:#000;overflow:hidden}
#p{position:absolute;left:0;top:-64px;width:100%;height:calc(100% + 128px);pointer-events:none}
</style></head><body><div id="p"></div>
<script src="https://www.youtube.com/iframe_api"></script><script>
var player, ready = false;
function onYouTubeIframeAPIReady() {
  player = new YT.Player('p', {videoId: '__VID__',
    playerVars: {autoplay: 1, mute: 1, controls: 0, disablekb: 1, fs: 0, iv_load_policy: 3, playsinline: 1, rel: 0,
                 cc_load_policy: 0,
                 start: __START__},
    events: {
      onReady: function (e) {
        ready = true; e.target.mute();
        try { e.target.unloadModule('captions'); e.target.unloadModule('cc'); } catch (x) {}
        e.target.playVideo(); document.title = 'ready';
      },
      onApiChange: function (e) {  // captions module loads late; switch it off when it appears
        try { e.target.unloadModule('captions'); e.target.unloadModule('cc'); } catch (x) {}
      },
      onError: function (e) { document.title = 'error:' + e.data; }
    }});
}
function cmd(play, pos) {
  if (!ready) return;
  player.mute();
  if (pos !== null) player.seekTo(pos, true);
  if (play) player.playVideo(); else player.pauseVideo();
}
</script></body></html>"""


class _ClickShield(QWidget):
    """Invisible layer over the video so clicks reach the island instead of YouTube."""

    def __init__(self, parent, island):
        super().__init__(parent)
        self.island = island

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            self.island.menu.popup(e.globalPosition().toPoint())
        elif e.button() == Qt.LeftButton:
            self.island.on_button("toggle")


class VideoWindow(QWidget):
    """Small always-on-top window that plays the muted YouTube video over the island."""
    status = Signal(str)   # "ready" or "error:<code>"

    def __init__(self, island):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                         Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        from PySide6.QtCore import QUrl
        from PySide6.QtWebEngineCore import QWebEngineSettings
        from PySide6.QtWebEngineWidgets import QWebEngineView
        self._QUrl = QUrl
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet("background: black;")
        self.view = QWebEngineView(self)
        self.view.settings().setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
        self.view.page().setBackgroundColor(Qt.black)
        self.view.titleChanged.connect(self._title)
        self.shield = _ClickShield(self, island)
        self.loaded = None

    def resizeEvent(self, e):
        self.view.setGeometry(self.rect())
        self.shield.setGeometry(self.rect())
        self.shield.raise_()

    def showEvent(self, e):
        super().showEvent(e)
        try:  # rounded corners on Windows 11
            pref = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(wintypes.HWND(int(self.winId())), 33,
                                                       ctypes.byref(pref), ctypes.sizeof(pref))
        except Exception:
            pass

    def load(self, video_id, start):
        self.loaded = video_id
        html = PLAYER_HTML.replace("__VID__", video_id).replace("__START__", str(max(0, int(start))))
        self.view.setHtml(html, self._QUrl("http://127.0.0.1/"))

    def command(self, playing, seek=None):
        js = f"cmd({'true' if playing else 'false'}, {'null' if seek is None else f'{seek:.1f}'})"
        self.view.page().runJavaScript(js)

    def _title(self, t):
        if t == "ready" or t.startswith("error:"):
            self.status.emit(t)


# --------------------------------------------------------------------------- #
# Settings (saved in %APPDATA%\WinIsland\settings.json)
# --------------------------------------------------------------------------- #
SETTINGS_PATH = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME, "settings.json")


FIRST_RUN = not os.path.exists(SETTINGS_PATH)   # a fresh install: the welcome tour opens once


def load_settings() -> dict:
    try:
        import json
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(data: dict) -> None:
    import json
    os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


# --------------------------------------------------------------------------- #
# Start with Windows (HKCU Run key)
# --------------------------------------------------------------------------- #
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def startup_command() -> str:
    if FROZEN:
        return f'"{sys.executable}"'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pyw):
        pyw = sys.executable
    return f'"{pyw}" "{os.path.abspath(__file__)}"'


def startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_startup(enabled: bool) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except OSError:
                pass


# --------------------------------------------------------------------------- #
# System volume
# --------------------------------------------------------------------------- #
class Volume:
    def __init__(self):
        self.ev = None
        self.acquire()

    def acquire(self):
        if not HAVE_PYCAW:
            return
        try:
            sp = AudioUtilities.GetSpeakers()
            ev = getattr(sp, "EndpointVolume", None)
            if ev is None:
                ev = cast(sp.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
            self.ev = ev
        except Exception:
            self.ev = None

    def read(self):
        if self.ev is None:
            return None
        try:
            return float(self.ev.GetMasterVolumeLevelScalar()), bool(self.ev.GetMute())
        except Exception:
            self.ev = None
            return None

    def set(self, level):
        if self.ev is not None:
            try:
                self.ev.SetMasterVolumeLevelScalar(max(0.0, min(1.0, level)), None)
            except Exception:
                self.ev = None

    def set_mute(self, muted):
        if self.ev is not None:
            try:
                self.ev.SetMute(int(muted), None)
            except Exception:
                self.ev = None


# Global hotkeys: action -> (label, default). Settings > Keys changes them; stored as Qt's portable text.
HOTKEYS = {
    "island": ("Open or close the island", "Ctrl+Alt+N"),
    "play": ("Play / pause", "Ctrl+Alt+P"),
    "timer": ("Start, pause or resume the timer", "Ctrl+Alt+T"),
    "hide": ("Hide or show Islet", "Ctrl+Alt+H"),
    "mic": ("Mute or unmute the microphone", "Ctrl+Alt+M"),
    "obs_rec": ("OBS: start or stop recording", "Ctrl+Alt+R"),
    "obs_live": ("OBS: start or stop streaming", ""),
    "web": ("Open or close the web drawer", "Ctrl+Alt+W"),
    "camera": ("Show or hide the camera bubble", ""),
    "ocr": ("Copy text from the screen", "Ctrl+Alt+O"),
    "voice": ("Voice command (say \"next song\", \"open weather\"…)", "Ctrl+Alt+V"),
}


def hotkey_vk(text):
    """(modifiers, virtual key) for RegisterHotKey from text like 'Ctrl+Alt+N', or None if it can't be one."""
    from PySide6.QtGui import QKeySequence
    seq = QKeySequence(text)
    if seq.isEmpty():
        return None
    combo = seq[0]
    key, mods = combo.key(), combo.keyboardModifiers()
    if Qt.Key_A <= key <= Qt.Key_Z or Qt.Key_0 <= key <= Qt.Key_9:
        vk = int(key.value) if hasattr(key, "value") else int(key)
    elif Qt.Key_F1 <= key <= Qt.Key_F24:
        vk = 0x70 + (int(key.value) - int(Qt.Key_F1.value))
    else:   # shortcut: only letters, digits and F-keys; extend with a key table if people ask for more
        return None
    flags = [(Qt.AltModifier, 1), (Qt.ControlModifier, 2), (Qt.ShiftModifier, 4), (Qt.MetaModifier, 8)]
    m = sum(bit for flag, bit in flags if mods & flag)
    if not m and not Qt.Key_F1 <= key <= Qt.Key_F24:
        return None   # a bare letter would steal typing
    return m | 0x4000, vk   # MOD_NOREPEAT


class HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, on_hotkey):
        super().__init__()
        self.on_hotkey = on_hotkey

    def nativeEventFilter(self, kind, message):
        if kind == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0312:   # WM_HOTKEY
                self.on_hotkey(int(msg.wParam))
                return True, 0
        return False, 0


_reader_seen = [0.0, False]


def screen_reader_on():
    """True while Narrator, NVDA or another screen reader is running: Windows' screen-reader flag, or (Narrator
    doesn't always set it) its program running. The process check is cached for 2 s."""
    on = ctypes.c_int(0)
    if user32.SystemParametersInfoW(0x0046, 0, ctypes.byref(on), 0) and on.value:   # SPI_GETSCREENREADER
        return True
    if time.monotonic() - _reader_seen[0] > 2:
        import psutil
        names = {"narrator.exe", "nvda.exe", "jfw.exe"}
        try:
            _reader_seen[1] = any((p.info["name"] or "").lower() in names for p in psutil.process_iter(["name"]))
        except psutil.Error:
            _reader_seen[1] = False
        _reader_seen[0] = time.monotonic()
    return _reader_seen[1]


# What Narrator says for buttons that only show an icon (buttons with text say their text)
BUTTON_LABELS = {
    "toggle": "Play or pause", "next": "Next track", "prev": "Previous track", "shuffle": "Shuffle", "repeat": "Repeat",
    "mute": "Mute", "spotify": "Open Spotify", "video": "Show the video", "collapse": "Close the island",
    "open_settings": "Settings", "dock_more": "More tools", "dock_edit": "Edit the dock", "timer": "Timer",
    "auto": "Automatic", "cal_next": "Next month", "cal_prev": "Previous month", "new_note": "New note",
    "remind": "Remind me", "water:+": "Add a glass of water", "water:-": "Remove a glass of water",
    "page_media": "Music page", "call_mute": "Mute the call", "cam_shot": "Take a photo",
    "dev_pick": "Choose project folder",
    "tmode:pomodoro": "Pomodoro mode", "tmode:countdown": "Countdown mode", "tmode:stopwatch": "Stopwatch mode",
    "tmode:water": "Water reminder mode", "pomo:reset": "Reset", "pomo:toggle": "Start or pause", "pomo:skip": "Skip",
    "pomo:auto": "Start the next round automatically", "cal_view:agenda": "Agenda view", "cal_view:month": "Month view",
    "cal_add": "Add an event", "cal_more": "More events",
}


# Gamer overlay readings: key -> label (Settings > Gaming turns each on or off)
STRIP_ITEMS = {"fps": "FPS", "ping": "Ping", "cpu": "CPU", "ram": "RAM", "down": "Network", "up": "Upload",
               "clock": "Clock"}


# island colours (Settings > Appearance > Colour): key -> (label, fill)
THEMES = {"black": ("Black", "#000000"), "graphite": ("Graphite", "#232326"), "midnight": ("Midnight", "#10162A"),
          "plum": ("Plum", "#22132A"), "forest": ("Forest", "#0E1F17"), "cocoa": ("Cocoa", "#24180F")}


class Mic(Volume):
    """The default microphone's mute switch (same calls as the speakers)."""

    def acquire(self):
        if not HAVE_PYCAW:
            return
        try:
            dev = AudioUtilities.GetMicrophone()
            self.ev = cast(dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
        except Exception:
            self.ev = None


# --------------------------------------------------------------------------- #
# Background sensors: brightness, camera/mic use, Wi-Fi name
# --------------------------------------------------------------------------- #
CONSENT = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore"


def _pretty_app(key_name: str) -> str:
    if "#" in key_name:  # NonPackaged: C:#Program Files#Zoom#bin#Zoom.exe
        name = key_name.split("#")[-1]
        return os.path.splitext(name)[0]
    name = key_name.split("_")[0]  # Microsoft.WindowsCamera_8wekyb3d8bbwe
    return name.split(".")[-1]


def apps_using(capability: str):
    """Apps currently using the webcam / microphone, from Windows' privacy records."""
    found = []

    def check(path, name):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
                stop = winreg.QueryValueEx(k, "LastUsedTimeStop")[0]
                start = winreg.QueryValueEx(k, "LastUsedTimeStart")[0]
                if stop == 0 and start > 0:
                    found.append(_pretty_app(name))
        except OSError:
            pass

    base = f"{CONSENT}\\{capability}"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as k:
            names = [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
    except OSError:
        return found
    for name in names:
        if name == "NonPackaged":
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{base}\\NonPackaged") as k:
                    subs = [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
            except OSError:
                subs = []
            for sub in subs:
                check(f"{base}\\NonPackaged\\{sub}", sub)
        else:
            check(f"{base}\\{name}", name)
    return found


def wifi_ssid():
    try:
        out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True,
                             timeout=4, creationflags=CREATE_NO_WINDOW).stdout
    except Exception:
        return None
    ssid, connected = None, False
    for line in out.splitlines():
        key, _, val = line.partition(":")
        key, val = key.strip(), val.strip()
        if key == "SSID":
            ssid = val
        elif key == "State":
            connected = val.lower() == "connected"
    return ssid if connected and ssid else None


class SensorWorker(QObject):
    brightness = Signal(int)
    privacy = Signal(object)
    wifi = Signal(object)

    def __init__(self):
        super().__init__()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        wmi_conn = None
        try:
            import pythoncom
            import wmi
            pythoncom.CoInitialize()
            wmi_conn = wmi.WMI(namespace="wmi")
            wmi_conn.WmiMonitorBrightness()
        except Exception:
            wmi_conn = None  # desktop monitor or WMI unavailable
        last_b, last_priv, last_wifi = None, None, "?"
        i = 0
        while True:
            if wmi_conn is not None:
                try:
                    b = int(wmi_conn.WmiMonitorBrightness()[0].CurrentBrightness)
                    if b != last_b:
                        last_b = b
                        self.brightness.emit(b)
                except Exception:
                    pass
            if i % 4 == 0:
                priv = {"webcam": apps_using("webcam"), "microphone": apps_using("microphone")}
                if priv != last_priv:
                    last_priv = priv
                    self.privacy.emit(priv)
            if i % 20 == 0:
                w = wifi_ssid()
                if w != last_wifi:
                    last_wifi = w
                    self.wifi.emit(w)
            i += 1
            time.sleep(0.4)


# --------------------------------------------------------------------------- #
# Calendar: reads private iCal links (Google / Outlook / iCloud), no sign-in needed
# --------------------------------------------------------------------------- #
import re  # noqa: E402
from pages import (ClipboardPage, ClipStore, ClockPage, LinkStore, LinksPage, NotesPage, NoteStore,  # noqa: E402
                   UnitsPage, MessagePage, WeatherPage, AddToolsPage, ago, load_json, save_json)
from converter import ConverterPage, human
import aicoding
from aicoding import AICodingPage
from connect import AnalyticsPage, RevenuePage, seal, unseal
import obs  # noqa: E402
import pets  # noqa: E402
import taskbar  # noqa: E402
import switcher  # noqa: E402
import webdrawer  # noqa: E402
import camera  # noqa: E402
import tour  # noqa: E402
import gamestats  # noqa: E402
import lyrics  # noqa: E402
import ocr  # noqa: E402
import phone  # noqa: E402
import devtools  # noqa: E402


class Relay(QObject):
    """Runs a function on the UI thread when a worker thread emits it."""
    fire = Signal(object)
from deck import DeckPage, DeckServer
from calc import CalcPage
import hello
import podview
import voice
from drop import DropPage  # noqa: E402
from shelf import ShelfPage  # noqa: E402
from calendar_page import CalendarPage  # noqa: E402
import pages  # noqa: E402  (pages.ACCENT follows the accent colour)

MEETING_LINK = re.compile(
    r"https://(?:[\w-]+\.)?(?:zoom\.us/(?:j|my|w|s)/[^\s\"'<>\\]+|teams\.microsoft\.com/l/meetup-join/[^\s\"'<>\\]+"
    r"|teams\.live\.com/meet/[^\s\"'<>\\]+|meet\.google\.com/[a-z]{3,4}-[a-z]{3,4}-[a-z]{3,4}[^\s\"'<>\\]*"
    r"|[\w-]+\.webex\.com/[^\s\"'<>\\]+|meet\.jit\.si/[^\s\"'<>\\]+)", re.I)


def find_meeting_link(text: str):
    m = MEETING_LINK.search(text.replace("\\n", " ").replace("\\,", ",").replace("\\;", ";"))
    return m.group(0).rstrip(".,);>") if m else None


class CalendarWorker(QObject):
    """Downloads the calendar links every 10 minutes (or right away when they change)."""
    updated = Signal(object, str)   # events (list of dicts), status / error text

    def __init__(self, urls):
        super().__init__()
        self.urls = list(urls)
        self._wake = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def set_urls(self, urls):
        self.urls = list(urls)
        self._wake.set()

    def refresh(self):
        self._wake.set()

    def _run(self):
        while True:
            if self.urls:
                events, status = self._fetch_all()
                try:
                    self.updated.emit(events, status)
                except RuntimeError:
                    return
            else:
                try:
                    self.updated.emit([], "")
                except RuntimeError:
                    return
            self._wake.wait(600)
            self._wake.clear()

    def _fetch_all(self):
        import datetime as dt
        import urllib.request
        try:
            import icalendar
            import recurring_ical_events
        except ImportError:
            return [], "Calendar support isn't installed. Run Setup.bat."
        now = dt.datetime.now().astimezone()
        window = (now - dt.timedelta(days=62), now + dt.timedelta(days=92))   # enough for the month view
        events, errors = [], []
        for url in self.urls:
            url = url.strip()
            if not url:
                continue
            if url.lower().startswith("webcal://"):
                url = "https://" + url[9:]
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Islet calendar"})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    cal = icalendar.Calendar.from_ical(resp.read())
                for ev in recurring_ical_events.of(cal).between(*window):
                    if str(ev.get("STATUS", "")).upper() == "CANCELLED":
                        continue
                    start = ev.get("DTSTART").dt
                    end = ev.get("DTEND").dt if ev.get("DTEND") else None
                    all_day = not isinstance(start, dt.datetime)
                    if all_day:
                        start = dt.datetime.combine(start, dt.time()).astimezone()
                        end = dt.datetime.combine(end, dt.time()).astimezone() if end else start + dt.timedelta(days=1)
                    else:
                        start = start.astimezone() if start.tzinfo else start.replace(tzinfo=now.tzinfo)
                        if end is None:
                            end = start + dt.timedelta(minutes=30)
                        else:
                            end = end.astimezone() if end.tzinfo else end.replace(tzinfo=now.tzinfo)
                    text = " ".join(str(ev.get(k, "")) for k in
                                    ("LOCATION", "DESCRIPTION", "URL", "X-GOOGLE-CONFERENCE",
                                     "X-MICROSOFT-SKYPETEAMSMEETINGURL"))
                    events.append({
                        "title": str(ev.get("SUMMARY", "")).strip() or "(No title)",
                        "start": start.timestamp(), "end": end.timestamp(), "all_day": all_day,
                        "location": str(ev.get("LOCATION", "")).strip(),
                        "link": find_meeting_link(text),
                        "uid": f"{ev.get('UID', '')}|{start.timestamp()}",
                    })
            except Exception as exc:
                errors.append(type(exc).__name__)
        events.sort(key=lambda e: (e["start"], e["title"]))
        if errors and not events:
            return [], "Couldn't load the calendar. Check the link and your internet connection."
        if errors:
            return events, "Some calendars couldn't be loaded."
        return events, f"Synced {time.strftime('%H:%M')} · {len(events)} events in the next 3 days"


def open_link(url):
    try:
        os.startfile(url)
    except OSError:
        import webbrowser
        webbrowser.open(url)


# --------------------------------------------------------------------------- #
# Bluetooth headphones: connect / disconnect and battery (when the device reports it)
# --------------------------------------------------------------------------- #
BT_BATTERY = "{104EA319-6EE2-4701-BD47-8DDBF425BBE5} 2"
BT_AQS = ('System.Devices.Aep.ProtocolId:="{e0cbf06c-cd8b-4647-bb8a-263b43f0f974}" OR '
          'System.Devices.Aep.ProtocolId:="{bb7bb05e-5972-42b5-94fc-76eaa7084d49}"')
BT_LOG = os.path.join(os.path.dirname(SETTINGS_PATH), "bluetooth.log")
voice.LOG = os.path.join(os.path.dirname(SETTINGS_PATH), "voice.log")
A11Y_LOG = os.path.join(os.path.dirname(SETTINGS_PATH), "narrator.log")


def a11y_log(msg):
    """What Islet spoke for a screen reader (or why it couldn't), in %APPDATA%\\WinIsland\\narrator.log."""
    try:
        if os.path.exists(A11Y_LOG) and os.path.getsize(A11Y_LOG) > 64_000:
            os.replace(A11Y_LOG, A11Y_LOG + ".old")
        with open(A11Y_LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def bt_log(msg):
    """One line in %APPDATA%\\WinIsland\\bluetooth.log, so a pop-up that never showed can be explained."""
    try:
        os.makedirs(os.path.dirname(BT_LOG), exist_ok=True)
        if os.path.exists(BT_LOG) and os.path.getsize(BT_LOG) > 64_000:
            os.replace(BT_LOG, BT_LOG + ".old")
        with open(BT_LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


class BluetoothWorker(QObject):
    changed = Signal(object)   # {container_id: {"name", "connected", "battery"}}

    def __init__(self):
        super().__init__()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            import winrt.system as wsys
            from winrt.windows.devices.enumeration import DeviceInformation, DeviceInformationKind
        except Exception:
            return
        self._sys, self._D, self._K = wsys, DeviceInformation, DeviceInformationKind
        asyncio.run(self._main())

    def _unbox(self, obj, kind):
        if obj is None:
            return None
        try:
            return getattr(self._sys, "unbox_" + kind)(obj)
        except Exception:
            return None

    async def _main(self):
        last = None
        while True:
            try:   # a scan can fail now and then ("Operation aborted" while a device pairs): just try again
                devs = await self._scan()   # no timeout: an abandoned query keeps running in Windows and they pile up
            except Exception as exc:
                bt_log(f"scan failed: {type(exc).__name__} {exc}")
                devs = last
            if devs != last:
                last = devs
                try:
                    self.changed.emit(devs)
                except RuntimeError:
                    return  # app shutting down: the signal's owner is gone
            await asyncio.sleep(3)

    async def _scan(self):
        props = ["System.Devices.Aep.IsConnected", "System.Devices.Aep.ContainerId",
                 "System.Devices.Aep.Bluetooth.Cod.Major"]
        out = {}
        for d in await self._D.find_all_async(BT_AQS, props, self._K.ASSOCIATION_ENDPOINT):
            pr = d.properties
            get = lambda k: pr.lookup(k) if pr.has_key(k) else None
            if self._unbox(get(props[2]), "uint16") != 4:   # 4 = audio (headphones, earbuds, speakers)
                continue
            cont = self._unbox(get(props[1]), "guid")
            connected = bool(self._unbox(get(props[0]), "boolean"))
            key = str(cont or d.id)
            if key in out and not connected:
                continue
            battery = await self._battery(cont) if connected and cont else None
            out[key] = {"name": d.name, "connected": connected, "battery": battery}
        return out

    async def _battery(self, cont):
        res = await self._D.find_all_async(f'System.Devices.ContainerId:="{{{cont}}}"', [BT_BATTERY],
                                           self._K.DEVICE)
        for d in res:
            pr = d.properties
            if pr.has_key(BT_BATTERY):
                v = self._unbox(pr.lookup(BT_BATTERY), "uint8")
                if v is not None:
                    return int(v)
        return None


# --------------------------------------------------------------------------- #
# Media (Windows "Now Playing" sessions: Spotify, browsers, Media Player, ...)
# --------------------------------------------------------------------------- #
class MediaWorker(QObject):
    updated = Signal(object)

    def __init__(self):
        super().__init__()
        self.mgr = None
        self.loop = asyncio.new_event_loop()
        self._wake = None
        self._key = None
        self._thumb = None
        self._thumb_ver = 0
        self._thumb_tries = 0
        if HAVE_WINRT:
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._main())

    async def _main(self):
        self._wake = asyncio.Event()
        while True:
            try:
                if self.mgr is None:
                    self.mgr = await MediaManager.request_async()
                info = await self._poll()
            except Exception:
                info = None
            try:
                self.updated.emit(info)
            except RuntimeError:  # app is shutting down
                return
            try:
                await asyncio.wait_for(self._wake.wait(), 0.6)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def _poll(self):
        s = self.mgr.get_current_session()
        if s is None:
            return None
        props = await s.try_get_media_properties_async()
        title = (props.title or "").strip()
        if not title:
            return None
        artist = (props.artist or props.album_artist or "").strip()
        key = (title, artist, props.album_title)
        if key != self._key:
            self._key, self._thumb, self._thumb_tries = key, None, 0
        if self._thumb is None and self._thumb_tries < 8:  # some apps load art late
            self._thumb_tries += 1
            data = await self._read_thumb(props.thumbnail)
            if data:
                self._thumb = data
                self._thumb_ver += 1
        pb = s.get_playback_info()
        playing = pb.playback_status == PlaybackStatus.PLAYING
        shuffle = repeat = None
        can_shuffle = can_repeat = False
        try:
            can_shuffle = bool(pb.controls.is_shuffle_enabled)
            can_repeat = bool(pb.controls.is_repeat_enabled)
            shuffle = None if pb.is_shuffle_active is None else bool(pb.is_shuffle_active)
            repeat = None if pb.auto_repeat_mode is None else int(pb.auto_repeat_mode)
        except Exception:
            pass
        tl = s.get_timeline_properties()
        pos = tl.position.total_seconds()
        end = tl.end_time.total_seconds()
        try:
            upd = tl.last_updated_time.timestamp()
        except Exception:
            upd = time.time()
        if upd < 946684800 or upd > time.time() + 5:
            upd = time.time()
        return {
            "title": title, "artist": artist, "thumb": self._thumb, "thumb_ver": self._thumb_ver,
            "playing": playing, "pos": pos, "end": end if end > 1 else 0.0, "updated": upd,
            "app": s.source_app_user_model_id or "",
            "shuffle": shuffle, "repeat": repeat, "can_shuffle": can_shuffle, "can_repeat": can_repeat,
        }

    async def _read_thumb(self, ref):
        if ref is None:
            return None
        try:
            stream = await ref.open_read_async()
            size = stream.size
            if not size:
                return None
            reader = DataReader(stream.get_input_stream_at(0))
            await reader.load_async(size)
            buf = bytearray(size)
            reader.read_bytes(buf)
            return bytes(buf)
        except Exception:
            return None

    def command(self, name, arg=None):
        if self.mgr is not None:
            asyncio.run_coroutine_threadsafe(self._cmd(name, arg), self.loop)

    async def _cmd(self, name, arg):
        try:
            s = self.mgr.get_current_session()
            if s is None:
                return
            if name == "toggle":
                await s.try_toggle_play_pause_async()
            elif name == "next":
                await s.try_skip_next_async()
            elif name == "prev":
                await s.try_skip_previous_async()
            elif name == "seek":
                await s.try_change_playback_position_async(int(arg * 10_000_000))
            elif name == "shuffle":
                await s.try_change_shuffle_active_async(bool(arg))
            elif name == "repeat" and RepeatMode is not None:
                await s.try_change_auto_repeat_mode_async(RepeatMode(int(arg)))
        except Exception:
            pass
        await asyncio.sleep(0.15)
        self._wake.set()


# --------------------------------------------------------------------------- #
# Look & feel
# --------------------------------------------------------------------------- #
WIN_W, WIN_H = 820, 480          # transparent canvas; the pill is drawn inside
TOP_MARGIN = 8                   # gap between screen top and the pill

PANEL_W = 740                    # width of the opened panel (header + page + dock)
HEADER_H = 44                    # title bar at the top of the opened panel
DOCK_H = 58                      # icon dock at the bottom of the opened panel
DOTS_H = 14                      # bottom space older page layouts reserve (the dock covers it now)

# page body sizes; the panel adds the header and the dock around them
BODY = {
    "expanded_home": (PANEL_W, 254 + DOTS_H),
    "expanded_system": (PANEL_W, 254 + DOTS_H),
    "expanded_media": (PANEL_W, 194),
    "expanded_video": (340, 324),
    "expanded_yt": (420, 364),
    "expanded_shelf": (PANEL_W, 240 + DOTS_H),
    "expanded_calendar": (PANEL_W, 250 + DOTS_H),
    "expanded_addtools": (PANEL_W, 250 + DOTS_H),
    "expanded_converter": (PANEL_W, 250 + DOTS_H),
    "expanded_analytics": (PANEL_W, 250 + DOTS_H),
    "expanded_revenue": (PANEL_W, 250 + DOTS_H),
    "expanded_aicoding": (PANEL_W, 250 + DOTS_H),
    "expanded_deck": (PANEL_W, 230 + DOTS_H),
    "expanded_calculator": (PANEL_W, 200 + DOTS_H),
    "expanded_clipboard": (PANEL_W, 254 + DOTS_H),
    "expanded_timers": (PANEL_W, 254 + DOTS_H),
    "expanded_clock": (PANEL_W, 254 + DOTS_H),
    "expanded_units": (PANEL_W, 254 + DOTS_H),
    "expanded_weather": (PANEL_W, 254 + DOTS_H),
    "expanded_message": (PANEL_W, 254 + DOTS_H),
    "expanded_drop": (PANEL_W, 300 + DOTS_H),
    "expanded_screentime": (PANEL_W, 254 + DOTS_H),
    "expanded_notes": (PANEL_W, 254 + DOTS_H),
    "expanded_links": (PANEL_W, 254 + DOTS_H),
    "expanded_camera": (PANEL_W, 254 + DOTS_H),
    "expanded_ocr": (PANEL_W, 254 + DOTS_H),
    "expanded_phone": (PANEL_W, 254 + DOTS_H),
    "expanded_dev": (PANEL_W, 384 + DOTS_H),
}
SIZES = {
    "compact": (196, 36),
    "compact_media": (264, 36),
    "compact_live": (236, 36),
    "compact_call": (250, 36),
    "compact_obs": (270, 36),
    "compact_strip": (300, 30),   # width follows the readings picked (see strip_items)
    "activity": (340, 46),
    "expanded_mini": (420, 178),   # compact Now Playing card: page icons on top, no header or dock
}
for _st, (_w, _h) in BODY.items():
    SIZES[_st] = (max(_w, 360), HEADER_H + _h - DOTS_H + DOCK_H)

# dock: page key, label
DOCK = [("home", "Home"), ("system", "System"), ("media", "Music"), ("clipboard", "Clipboard"), ("notes", "Notes"),
        ("timers", "Timers"), ("shelf", "File Shelf"), ("calendar", "Calendar"), ("weather", "Weather"), ("clock", "Clock"),
        ("units", "Units"), ("links", "Links"), ("message", "Message"), ("drop", "Phone Drop"), ("screentime", "Screen Time"),
        ("converter", "File Converter"), ("analytics", "Analytics"), ("revenue", "Revenue"), ("aicoding", "AI Coding"),
        ("deck", "Phone Deck"), ("calculator", "Calculator"), ("camera", "Camera"),
        ("ocr", "Screen Text"), ("phone", "Phone"), ("dev", "Developer")]
TEXT_PAGES = ("clipboard", "notes", "links", "clock", "units", "weather", "message", "drop", "shelf", "calendar",
              "addtools", "converter", "analytics", "revenue", "aicoding", "deck", "calculator")   # pages drawn by a focusable window (pages.py) so you can type

# not in the dock at first; added from More tools (+)
MORE_TOOLS = ("ocr", "phone", "dev", "clock", "units", "links", "message", "drop", "screentime", "converter", "analytics", "revenue",
              "aicoding", "deck", "calculator")

# Add to dock: description and search keywords for each tool
DOCK_INFO = {
    "home": ("Your widgets at a glance", "dashboard widgets overview"),
    "system": ("Live performance at a glance", "cpu ram battery network audio performance"),
    "media": ("Now playing controls", "music spotify song player video"),
    "clipboard": ("Everything you copied", "copy paste history images"),
    "notes": ("Quick notes and checklists", "note todo checklist write"),
    "timers": ("Focus timer and stopwatch", "pomodoro focus timer stopwatch countdown"),
    "shelf": ("Park files for later", "files drag drop shelf"),
    "calendar": ("Agenda, month and reminders", "events schedule meetings reminders agenda"),
    "weather": ("Forecast for your city", "rain temperature forecast"),
    "clock": ("Time and world clocks", "time zone world clock"),
    "units": ("Convert units and currency", "convert length weight temperature currency"),
    "links": ("Quick bookmarks", "bookmarks urls websites"),
    "message": ("Show a banner on the island", "banner text flash notch"),
    "drop": ("Send files to and from your phone", "phone wifi transfer qr share"),
    "screentime": ("Your app usage today", "usage apps time limit"),
    "converter": ("Convert images to JPG, PNG, PDF or ICO", "convert image resize compress jpg png pdf ico files"),
    "analytics": ("Visitors from Plausible or DataFast", "website traffic visitors plausible datafast stats"),
    "revenue": ("Sales from Stripe or Gumroad", "money sales stripe gumroad income revenue"),
    "aicoding": ("Claude Code tokens and cost", "claude code ai tokens usage cost budget"),
    "deck": ("Your phone as a trackpad and remote", "phone remote trackpad mouse keyboard presentation game"),
    "calculator": ("Type a sum, get the answer", "calculator math sum maths percent"),
    "camera": ("See yourself, take a photo, pop out a camera bubble", "camera webcam bubble video face photo"),
    "ocr": ("Copy text from anywhere on screen", "ocr text screen copy read scan picture"),
    "phone": ("Calls and notifications from Phone Link", "phone link android iphone calls notifications sms"),
    "dev": ("Dev servers, git, CI and Docker", "developer code ports localhost git ci docker build"),
}

# app-style dock icons: page key -> (top colour, bottom colour, glyph colour); light ones get a coloured glyph
APP_ICONS = {
    "home": ("#5AA9FF", "#1E6FE8", "#FFFFFF"), "system": ("#4BE3C1", "#13A58A", "#FFFFFF"),
    "media": ("#FF6A88", "#E5254F", "#FFFFFF"), "timers": ("#FFB443", "#F27A0C", "#FFFFFF"),
    "clipboard": ("#8E8CFF", "#5148E0", "#FFFFFF"), "links": ("#FFFFFF", "#E6E8EE", "#1E6FE8"),
    "shelf": ("#6FD3FF", "#1D9BF0", "#FFFFFF"), "units": ("#C9A27A", "#8C6844", "#FFFFFF"),
    "message": ("#5EE07A", "#21B34B", "#FFFFFF"), "drop": ("#3A3A3E", "#18181A", "#FFFFFF"),
    "screentime": ("#9F7BFF", "#5E3BD6", "#FFFFFF"), "converter": ("#E58BFF", "#9C3BE0", "#FFFFFF"),
    "analytics": ("#FFFFFF", "#E6E8EE", "#22A447"), "revenue": ("#4CD97B", "#178A43", "#FFFFFF"),
    "aicoding": ("#F0936F", "#C4532F", "#FFFFFF"), "deck": ("#7D7AFF", "#3634A3", "#FFFFFF"),
    "calculator": ("#FFB84D", "#F08A00", "#FFFFFF"), "camera": ("#6B6B73", "#2C2C30", "#FFFFFF"),
    "ocr": ("#FFFFFF", "#E6E8EE", "#5148E0"), "phone": ("#5EE07A", "#21B34B", "#FFFFFF"),
    "dev": ("#3A3A3E", "#18181A", "#4BE3C1"),
}

# which Settings → Notifications switch controls each pop-up
KIND_GROUP = {
    "volume": "volume", "brightness": "brightness", "clip": "clipboard", "wifi": "wifi",
    "camera": "privacy", "mic": "privacy", "charge": "battery", "unplug": "battery", "low": "battery",
    "caps": "caps", "track": "track", "earbuds": "earbuds",
    "meeting_soon": "cal_soon", "meeting_now": "cal_now", "download": "downloads", "agent": "agent", "phone": "phone",
}
NOTIFY_LABELS = [
    ("volume", "Volume", "Show a bar when the volume changes"),
    ("brightness", "Brightness", "Show a bar when screen brightness changes"),
    ("track", "New song", "Show the song name when a new track starts"),
    ("earbuds", "Headphones", "Bluetooth headphones connect / disconnect, with battery"),
    ("cal_soon", "Meeting in 10 minutes", "A heads-up before calendar events"),
    ("cal_now", "Meeting starting", "An alert with a Join button when an event starts"),
    ("clipboard", "Copied", "Show a pop-up when you copy something"),
    ("clip_text", "Preview copied text", "Include the copied text in that pop-up"),
    ("wifi", "Wi‑Fi", "Wi‑Fi connected / disconnected"),
    ("privacy", "Camera & microphone", "Show which app starts using them"),
    ("battery", "Battery", "Charger plugged in / unplugged, low battery"),
    ("caps", "Caps Lock", "Show Caps Lock on / off"),
    ("downloads", "Downloads", "The file, its size and where it went, as it lands in Downloads"),
    ("agent", "Claude Code", "What Claude Code is doing, step by step (tool names only)"),
    ("phone", "Phone", "Calls and notifications that Phone Link brings over from your phone"),
]

LYR_H = 44                       # lyrics line under the player
YT_VIDEO_W = 396                 # 16:9 video area inside the YouTube view
YT_VIDEO_H = round(YT_VIDEO_W * 9 / 16)

SPOTIFY_GREEN = QColor(30, 215, 96)


def is_spotify(info) -> bool:
    return bool(info) and "spotify" in (info.get("app") or "").lower()


def open_spotify():
    """Open (or bring to front) the Spotify app; fall back to the web player."""
    try:
        os.startfile("spotify:")
    except OSError:
        import webbrowser
        webbrowser.open("https://open.spotify.com")


WHITE = QColor(255, 255, 255)
GRAY = QColor(235, 235, 245, 150)   # Apple "secondary label"
DIM = QColor(235, 235, 245, 76)     # Apple "tertiary label"
GREEN = QColor(52, 211, 107)
RED = QColor(255, 69, 58)
YELLOW = QColor(255, 204, 0)
ORANGE = QColor(255, 159, 10)
BLUE = QColor(10, 132, 255)   # the accent colour; Settings → Appearance changes it in place


def accent(alpha=255):
    return QColor(BLUE.red(), BLUE.green(), BLUE.blue(), alpha)
FAMILY = "Segoe UI"


_FONT_CACHE = {}


def font(px, weight=QFont.Normal):
    key = (px, weight)
    f = _FONT_CACHE.get(key)
    if f is None:
        f = QFont(FAMILY)
        f.setPixelSize(px)
        f.setWeight(weight)
        f.setHintingPreference(QFont.PreferNoHinting)   # smoother, Mac-like glyph shapes
        if px >= 15:   # Apple tightens tracking on larger text
            f.setLetterSpacing(QFont.PercentageSpacing, 100 - min(4.0, (px - 14) * 0.25))
        _FONT_CACHE[key] = f
    return f


def smoothstep(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


def _corner_params(radius, w, h):
    """Apple-style 'continuous' corner: longer, gentler curve that becomes a circle at capsule size."""
    half = max(0.5, min(w, h) / 2)
    radius = max(0.0, min(radius, half))
    c = min(radius * 1.28, half)
    blend = 1.0 if radius <= 0 else max(0.0, min(1.0, (radius * 1.28 - half) / (radius * 0.28 + 1e-6)))
    k = 0.28 + (0.448 - 0.28) * blend
    return c, k


def smooth_rect_path(r: QRectF, radius) -> QPainterPath:
    x0, y0, x1, y1 = r.left(), r.top(), r.right(), r.bottom()
    c, k = _corner_params(radius, r.width(), r.height())
    p = QPainterPath()
    p.moveTo(x0 + c, y0)
    p.lineTo(x1 - c, y0)
    p.cubicTo(x1 - k * c, y0, x1, y0 + k * c, x1, y0 + c)
    p.lineTo(x1, y1 - c)
    p.cubicTo(x1, y1 - k * c, x1 - k * c, y1, x1 - c, y1)
    p.lineTo(x0 + c, y1)
    p.cubicTo(x0 + k * c, y1, x0, y1 - k * c, x0, y1 - c)
    p.lineTo(x0, y0 + c)
    p.cubicTo(x0, y0 + k * c, x0 + k * c, y0, x0 + c, y0)
    p.closeSubpath()
    return p


def notch_path(r: QRectF, radius, shoulder=10.0) -> QPainterPath:
    """MacBook-notch outline: flat top glued to the screen edge, curved 'shoulders', soft bottom corners."""
    x0, y0, x1, y1 = r.left(), r.top(), r.right(), r.bottom()
    s = min(shoulder, r.height() / 3)
    c, k = _corner_params(radius, r.width(), (r.height() - s) * 2)
    p = QPainterPath()
    p.moveTo(x0 - s, y0)
    p.lineTo(x1 + s, y0)
    p.cubicTo(x1 + s * 0.45, y0, x1, y0 + s * 0.45, x1, y0 + s)   # right shoulder (concave)
    p.lineTo(x1, y1 - c)
    p.cubicTo(x1, y1 - k * c, x1 - k * c, y1, x1 - c, y1)
    p.lineTo(x0 + c, y1)
    p.cubicTo(x0 + k * c, y1, x0, y1 - k * c, x0, y1 - c)
    p.lineTo(x0, y0 + s)
    p.cubicTo(x0, y0 + s * 0.45, x0 - s * 0.45, y0, x0 - s, y0)   # left shoulder (concave)
    p.closeSubpath()
    return p


def fmt_time(seconds):
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_rate(bps):
    if bps < 1024:
        return f"{int(bps)} B/s"
    if bps < 1024 ** 2:
        return f"{bps / 1024:.0f} KB/s"
    return f"{bps / 1024 ** 2:.1f} MB/s"


def vivid_color(img: QImage) -> QColor:
    small = img.scaled(12, 12, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    best, best_score = None, 0.25
    for x in range(small.width()):
        for y in range(small.height()):
            c = small.pixelColor(x, y)
            _, s, v, _ = c.getHsvF()
            score = s * 0.75 + v * 0.25 if v > 0.3 else 0
            if score > best_score:
                best, best_score = c, score
    if best is None:
        return QColor(235, 235, 235)
    h, s, v, _ = best.getHsvF()
    return QColor.fromHsvF(max(h, 0.0), min(1.0, s * 1.05), max(v, 0.85))


class Spring:
    """Slightly under-damped spring - gives the bouncy island feel."""

    def __init__(self, value, k, d):
        self.x = self.target = float(value)
        self.v = 0.0
        self.k, self.d = k, d

    def step(self, dt):
        steps = max(1, int(dt / (1 / 240)))
        h = dt / steps
        for _ in range(steps):
            a = self.k * (self.target - self.x) - self.d * self.v
            self.v += a * h
            self.x += self.v * h
        return abs(self.target - self.x) > 0.05 or abs(self.v) > 0.5


# --------------------------------------------------------------------------- #
# Picker: drag a box over the part of the Spotify window that shows the video
# --------------------------------------------------------------------------- #
class RegionPicker(QWidget):
    BAR = 48

    def __init__(self, img: QImage, on_done):
        super().__init__(None, Qt.Window | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("Islet - drag a box around Spotify's video")
        self.img, self.on_done = img, on_done
        avail = QGuiApplication.primaryScreen().availableGeometry()
        self.s = min(avail.width() * 0.85 / img.width(), (avail.height() * 0.85 - self.BAR) / img.height(), 1.0)
        self.iw, self.ih = img.width() * self.s, img.height() * self.s
        self.setFixedSize(int(self.iw), int(self.ih + self.BAR))
        self.start = None
        self.sel = None

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(QRectF(0, 0, self.iw, self.ih), self.img)
        if self.sel:
            outside = QPainterPath()
            outside.addRect(QRectF(0, 0, self.iw, self.ih))
            inner = QPainterPath()
            inner.addRect(self.sel)
            p.fillPath(outside.subtracted(inner), QColor(0, 0, 0, 150))
            p.setPen(QPen(SPOTIFY_GREEN, 2))
            p.setBrush(Qt.NoBrush)
            p.drawRect(self.sel)
        p.fillRect(QRectF(0, self.ih, self.iw, self.BAR), QColor(20, 20, 20))
        p.setPen(WHITE)
        p.setFont(font(13))
        hint = ("Drag a box over the area where Spotify shows the video, then press Enter.   Esc cancels."
                if not self.sel else "Press Enter to save this area, or drag again.   Esc cancels.")
        p.drawText(QRectF(16, self.ih, self.iw - 32, self.BAR), Qt.AlignVCenter | Qt.AlignLeft, hint)

    def _clamp(self, pt):
        return QPointF(max(0.0, min(self.iw, pt.x())), max(0.0, min(self.ih, pt.y())))

    def mousePressEvent(self, e):
        self.start = self._clamp(e.position())
        self.sel = None
        self.update()

    def mouseMoveEvent(self, e):
        if self.start is not None:
            self.sel = QRectF(self.start, self._clamp(e.position())).normalized()
            self.update()

    def mouseReleaseEvent(self, e):
        self.start = None
        if self.sel and (self.sel.width() < 12 or self.sel.height() < 12):
            self.sel = None
        self.update()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter) and self.sel:
            r = self.sel
            from PySide6.QtCore import QRect
            self.on_done(QRect(int(r.x() / self.s), int(r.y() / self.s), int(r.width() / self.s),
                               int(r.height() / self.s)))
            self.close()


# --------------------------------------------------------------------------- #
# Settings window (macOS System Settings style)
# --------------------------------------------------------------------------- #
from PySide6.QtWidgets import (QAbstractButton, QComboBox, QSlider, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,  # noqa: E402
                               QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QStackedWidget,
                               QGridLayout, QSizePolicy, QVBoxLayout)
from PySide6.QtGui import QIntValidator, QKeySequence, QShortcut  # noqa: E402
from PySide6.QtCore import QProcess, QSize  # noqa: E402
import json  # noqa: E402
import zipfile  # noqa: E402


def export_backup(path, folder, images=False):
    """Zip Islet's data files (and optionally the clipboard images). Returns how many files were written."""
    n = 0
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name in BACKUP_FILES:
            full = os.path.join(folder, name)
            if os.path.isfile(full):
                z.write(full, name)
                n += 1
        img_dir = os.path.join(folder, "clipboard_images")
        if images and os.path.isdir(img_dir):
            for name in os.listdir(img_dir):
                z.write(os.path.join(img_dir, name), "clipboard_images/" + name)
                n += 1
    return n


def import_backup(path, folder):
    """Restore a backup made by export_backup. Only known file names are extracted (no paths from the zip)."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if "settings.json" not in names:
            raise ValueError("This isn't an Islet backup (no settings.json inside).")
        for name in names:
            if name in BACKUP_FILES:
                target = os.path.join(folder, name)
            elif name.startswith("clipboard_images/") and re.fullmatch(r"[\w.-]+\.png", name.split("/", 1)[1]):
                os.makedirs(os.path.join(folder, "clipboard_images"), exist_ok=True)
                target = os.path.join(folder, "clipboard_images", name.split("/", 1)[1])
            else:
                continue
            data = z.read(name)
            if name.endswith(".json"):
                json.loads(data)   # refuse broken files instead of replacing good ones
            with open(target + ".tmp", "wb") as f:
                f.write(data)
            os.replace(target + ".tmp", target)


def restart_islet():
    """Start a new Islet and leave at once, without saving (so restored files aren't overwritten)."""
    args = [a for a in sys.argv[1:] if a != "--restarted"] + ["--restarted"]
    if not getattr(sys, "frozen", False):
        args = [os.path.abspath(__file__)] + args
    QProcess.startDetached(sys.executable, args)
    os._exit(0)


class MacSwitch(QAbstractButton):
    """Animated on/off switch (capsule track + sliding knob)."""

    def __init__(self, checked=False, on_toggle=None):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(48, 28)
        self.setCursor(Qt.PointingHandCursor)
        self._t = 1.0 if checked else 0.0
        self._anim = QTimer(self)
        self._anim.timeout.connect(self._step)
        self.toggled.connect(lambda _: self._anim.start(12))
        if on_toggle:
            self.toggled.connect(on_toggle)

    def _step(self):
        target = 1.0 if self.isChecked() else 0.0
        self._t += (target - self._t) * 0.35
        if abs(target - self._t) < 0.01:
            self._t = target
            self._anim.stop()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setOpacity(1.0 if self.isEnabled() else 0.4)
        p.setRenderHint(QPainter.Antialiasing)
        t = self._t
        mix = lambda a, b: QColor(*(int(a[k] + (b[k] - a[k]) * t) for k in range(3)))
        p.setPen(QPen(QColor(58, 58, 62, int(255 * (1 - t))), 1))
        p.setBrush(mix((22, 22, 24), (229, 229, 234)))
        p.drawRoundedRect(QRectF(0.5, 1.5, 47, 25), 12.5, 12.5)
        p.setPen(Qt.NoPen)
        p.setBrush(mix((92, 92, 96), (12, 12, 13)))
        x = 4 + 20 * t
        p.drawEllipse(QRectF(x, 5, 18, 18))


class Segmented(QFrame):
    """macOS segmented control."""

    def __init__(self, options, current, on_change):
        super().__init__()
        self.setObjectName("segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        self.buttons = {}
        for key, label in options:
            b = QPushButton(label)
            b.setObjectName("segment")
            b.setCheckable(True)
            b.setChecked(key == current)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._pick(k, on_change))
            lay.addWidget(b)
            self.buttons[key] = b

    def _pick(self, key, on_change):
        for k, b in self.buttons.items():
            b.setChecked(k == key)
        on_change(key)


SETTINGS_CSS = """
QWidget#settings { background: #0b0b0c; }
QWidget { color: #f2f2f7; font-family: '%(family)s'; font-size: 13px; }
QWidget#sidePane { background: #0b0b0c; border-right: 1px solid #1c1c1e; }
QLabel#brand { font-size: 15px; font-weight: 700; }
QLabel#brandSub { font-size: 12px; color: rgba(235,235,245,0.45); font-family: Consolas; }
QPushButton#closeX { background: transparent; border: none; border-radius: 14px; color: rgba(235,235,245,0.7);
                     font-size: 15px; }
QPushButton#closeX:hover { background: #1c1c1e; color: white; }
QLabel#eyebrow { font-family: Consolas; font-size: 11px; font-weight: 400; color: rgba(235,235,245,0.45); letter-spacing: 1px; }
QWidget#row { border-bottom: 1px solid #1c1c1e; }
QLineEdit#search { background: #0b0b0c; border: 1px solid #2c2c2e; border-radius: 16px; padding: 8px 10px 8px 4px;
                   min-width: 0; font-size: 13px; }
QLineEdit#search:focus { border: 1px solid #0a84ff; }
QLabel#kbd { background: #1f1f22; border-radius: 5px; padding: 2px 6px; font-size: 11px;
             color: rgba(235,235,245,0.6); }
QListWidget#sidebar { background: transparent; border: none; padding: 4px 12px; outline: 0; }
QListWidget#sidebar::item { padding: 6px 8px; border-radius: 8px; margin: 1px 0; color: #e5e5ea; font-size: 14px; }
QListWidget#sidebar::item:selected { background: %(sel)s; color: white; }
QListWidget#sidebar::item:hover:!selected { background: #141416; }
QListWidget#sidebar::item:disabled { padding: 0; margin: 5px 6px; background: #1c1c1e; min-height: 1px;
                                     max-height: 1px; }
QLabel#footer { font-size: 12px; color: rgba(235,235,245,0.5); }
QLabel#pageTitle { font-size: 30px; font-weight: 700; }
QLabel#pageSub { font-size: 13px; color: rgba(235,235,245,0.6); }
QLabel#rowTitle { font-size: 14px; font-weight: 600; }
QLabel#rowSub, QLabel#hint { font-size: 13px; color: rgba(235,235,245,0.55); }
QLabel#section { font-family: Consolas; font-size: 11px; font-weight: 400; color: rgba(235,235,245,0.45); padding: 22px 0 9px 0;
                 letter-spacing: 0.5px; border-bottom: 1px solid #1c1c1e; }
QLabel#value { font-size: 14px; color: rgba(235,235,245,0.6); }
QFrame#segmented { background: #0b0b0c; border: 1px solid #2c2c2e; border-radius: 17px; }
QPushButton#segment { background: transparent; border: none; border-radius: 13px; padding: 6px 14px; color: #e5e5ea;
                      font-size: 13px; font-weight: 600; }
QPushButton#segment:checked { background: #f2f2f7; color: #000; }
QPushButton#segment:disabled { color: rgba(235,235,245,0.3); }
QPushButton#segment:checked:disabled { background: #5a5a5e; color: #1c1c1e; }
QPushButton#action { background: #1c1c1e; border: none; border-radius: 8px; padding: 8px 16px; font-weight: 600; }
QPushButton#action:hover { background: #2c2c2e; }
QPushButton#primary { background: #0a84ff; border: none; border-radius: 8px; padding: 8px 16px; color: white;
                      font-weight: 600; }
QPushButton#danger { background: #ff453a; border: none; border-radius: 8px; padding: 8px 16px; color: white;
                     font-weight: 600; }
QLineEdit { background: #161618; border: 1px solid #1f1f22; border-radius: 8px; padding: 7px 10px;
            selection-background-color: #0a84ff; }
QLineEdit:focus { border: 1px solid #0a84ff; }
QComboBox { background: #0b0b0c; border: 1px solid #2c2c2e; border-radius: 8px; padding: 6px 10px; min-width: 170px; }
QComboBox:hover { border: 1px solid #3a3a3c; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox QAbstractItemView { background: #1c1c1e; border: 1px solid #2c2c2e; selection-background-color: #2c2c2e;
                              outline: 0; padding: 4px; }
QSlider::groove:horizontal { height: 4px; background: #2c2c2e; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #e5e5ea; border-radius: 2px; }
QSlider::handle:horizontal { background: white; width: 16px; height: 16px; margin: -6px 0; border-radius: 8px; }
QLabel#mono { font-family: Consolas; font-size: 13px; color: #e5e5ea; }
QLabel:disabled, QLabel#rowSub:disabled, QLabel#mono:disabled { color: rgba(235,235,245,0.28); }
QSlider::handle:horizontal:disabled { background: #5a5a5e; }
QSlider::sub-page:horizontal:disabled { background: #3a3a3c; }
QScrollArea { border: none; background: #0b0b0c; }
QWidget#pageInner { background: #0b0b0c; }
QScrollBar:vertical { width: 6px; background: transparent; margin: 4px 1px 4px 0; }
QScrollBar::handle:vertical { background: rgba(255,255,255,0.13); border-radius: 2px; min-height: 40px; }
QScrollBar::handle:vertical:hover { background: rgba(255,255,255,0.3); }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
"""

# name, subtitle, icon (Island.draw_glyph key), tile colour; None = a divider in the sidebar
SETTINGS_SECTIONS = [
    ("General", "Startup, time and units", "open_settings", "#636366"),
    ("Accessibility", "Text size, contrast and motion", "eye", "#0A84FF"),
    ("Island", "Placement, behaviour and readouts", "system", "#3A3A3C"),
    ("Taskbar", "Windows' taskbar and tray icons", "taskbar", "#3A3A3C"),
    ("Panels", "Files, clipboard and the card's tabs", "panels", "#64D2FF"),
    ("Widgets", "What Home shows, and the focus timer", "widgets", "#FF9F0A"),
    ("Calls", "Call timer and microphone", "mic", "#30D158"),
    ("Gaming", "Fullscreen and the gamer overlay", "gaming", "#30D158"),
    ("Streaming", "Screen capture and OBS", "stream", "#FF453A"),
    ("Tools", "Export folders and the notify endpoint", "tools", "#FFD60A"),
    ("AI Agents", "Coding agents on the island", "aicoding", "#D97757"),
    ("Keys", "Global keyboard shortcuts", "keys", "#8E8E93"),
    ("Pets", "Little animals on your desktop", "pets", "#F2A65A"),
    ("Appearance", "Accent colour and glow", "focus", "#5E5CE6"),
    ("Modules", "Choose what lives in your dock", "home", "#0A84FF"),
    None,
    ("Live Activities", "Which events may open the island", "message", "#FF453A"),
    ("Music & Video", "Video view and sources", "media", "#FF375F"),
    ("Calendar", "Calendar feeds and meeting alerts", "calendar", "#FF9F0A"),
    None,
    ("Privacy & Backup", "What Islet keeps on this PC", "notes", "#30D158"),
    ("About", "Version and data folder", "clock", "#0A84FF")]
BACKUP_FILES = ("settings.json", "notes.json", "links.json", "clipboard.json", "screentime.json", "weather.json",
                "currency.json")

ACCENT_DOTS = ("#FFFFFF", "#7B2CBF", "#0A84FF", "#BF5AF2", "#FF375F", "#FF9F0A", "#30D158", "#64D2FF",
               "#FF8FB1", "#B79CFF", "#F4A582", "#FFB3C1")
FONT_CHOICES = ("Inter", "Geist", "Roboto", "Noto Sans", "Manrope", "Nunito", "Open Sans", "Lato", "Poppins")

# Modules: group, then tile colour for each dock page
MODULE_GROUPS = [
    ("Essentials", ("home", "system", "media", "timers", "weather", "clock", "calendar")),
    ("Productivity", ("clipboard", "notes", "links", "shelf", "message", "drop", "converter", "units", "calculator")),
    ("Insights", ("screentime", "analytics", "revenue", "aicoding")),
    ("Remote", ("deck",)),
]
TILE_COLOURS = {
    "home": "#0A84FF", "system": "#30B0A0", "media": "#FF375F", "timers": "#FF9F0A", "weather": "#64D2FF",
    "clock": "#FFB340", "calendar": "#FF453A", "clipboard": "#5E5CE6", "notes": "#FFD60A", "links": "#0A84FF",
    "shelf": "#64D2FF", "message": "#30D158", "drop": "#8E8E93", "converter": "#BF5AF2", "units": "#AC8E68",
    "screentime": "#5E5CE6", "analytics": "#30D158", "revenue": "#34C759", "aicoding": "#D97757"}
# Live Activities: section, then (notify key, glyph, tile colour)
NOTIFY_GROUPS = [
    ("Music", (("track", "media", "#0A84FF"),)),
    ("Files & coding", (("downloads", "shelf", "#1D9BF0"), ("agent", "aicoding", "#D97757"))),
    ("Calendar", (("cal_soon", "calendar", "#FF453A"), ("cal_now", "calendar", "#FF453A"))),
    ("Clipboard", (("clipboard", "clipboard", "#5E5CE6"), ("clip_text", "clipboard", "#5E5CE6"))),
    ("System", (("volume", "volume", "#636366"), ("brightness", "weather", "#FF9F0A"), ("earbuds", "media", "#64D2FF"),
                ("wifi", "wifi", "#0A84FF"), ("battery", "battery", "#30B0A0"), ("privacy", "system", "#FF9F0A"),
                ("caps", "units", "#636366"))),
]
# Home widgets: key -> (name, what it shows, glyph); Settings > Widgets picks up to six, in order
HOME_WIDGETS = {
    "media": ("Now playing", "The song playing, with play and pause.", "media"),
    "system": ("System", "CPU, memory and disk as rings.", "system"),
    "upnext": ("Up next", "Your next calendar event, with a Join button.", "calendar"),
    "focus": ("Focus timer", "A timer you start from Home, and a stopwatch.", "focus"),
    "clipboard": ("Clipboard", "The last thing you copied.", "clipboard"),
    "notes": ("Notes", "Your latest note, and + for a new one.", "notes"),
    "weather": ("Weather", "Now, and today's high and low.", "weather"),
    "clock": ("Clock", "Your time, and the first city on the Clock tab.", "clock"),
    "battery": ("Battery", "Charge left, and whether it's charging.", "battery"),
}
HOME_DEFAULT = ["media", "system", "upnext", "focus", "clipboard", "notes"]
NAVY = QColor(19, 26, 40)   # backdrop behind the little notch drawings


class WidgetTile(QAbstractButton):
    """A widget card in Settings > Widgets: name, what it shows, and its place on Home when picked."""

    def __init__(self, key, order, on_click, icon):
        super().__init__()
        self.key, self.order, self.icon = key, order, icon
        self.setFixedHeight(96)
        self.setMinimumWidth(150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(lambda: on_click(key))
        self.setToolTip(("Remove from" if order else "Add to") + " Home")

    def paintEvent(self, _):
        name, desc, _ = HOME_WIDGETS[self.key]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(QColor(255, 255, 255, 230) if self.order else QColor(255, 255, 255, 28), 1.4))
        p.setBrush(QColor(28, 28, 30) if self.underMouse() else QColor(20, 20, 22))
        p.drawRoundedRect(r, 14, 14)
        p.drawPixmap(QPointF(r.left() + 14, r.top() + 14), self.icon)
        f = QFont(self.font())
        f.setPixelSize(round(14 * pages.TEXT_SCALE))
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.setPen(WHITE)
        p.drawText(QRectF(r.left() + 42, r.top() + 12, r.width() - 80, 24), Qt.AlignLeft | Qt.AlignVCenter, name)
        f.setPixelSize(round(12 * pages.TEXT_SCALE))
        f.setWeight(QFont.Normal)
        p.setFont(f)
        p.setPen(QColor(235, 235, 245, 150))
        p.drawText(QRectF(r.left() + 14, r.top() + 44, r.width() - 28, r.height() - 50),
                   Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop, desc)
        c = QPointF(r.right() - 22, r.top() + 24)
        if self.order:
            p.setPen(Qt.NoPen)
            p.setBrush(WHITE)
            p.drawEllipse(c, 11, 11)
            p.setPen(QColor(0, 0, 0))
            p.drawText(QRectF(c.x() - 11, c.y() - 11, 22, 22), Qt.AlignCenter, str(self.order))
        else:
            p.setPen(QPen(QColor(255, 255, 255, 90), 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, 11, 11)
            p.drawLine(QPointF(c.x() - 4, c.y()), QPointF(c.x() + 4, c.y()))
            p.drawLine(QPointF(c.x(), c.y() - 4), QPointF(c.x(), c.y() + 4))


class ChevronCombo(QComboBox):
    """Drop-down with a thin chevron (a styled QComboBox loses its arrow)."""

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(235, 235, 245, 170), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        x, y = self.width() - 18, self.height() / 2
        p.drawPolyline(QPolygonF([QPointF(x - 4, y - 2), QPointF(x, y + 2), QPointF(x + 4, y - 2)]))


class AccentDots(QWidget):
    """Row of colour dots; the picked one gets a ring."""

    def __init__(self, colours, current, on_pick, per_row=8):
        super().__init__()
        self.colours, self.current, self.on_pick, self.per_row = colours, current.upper(), on_pick, per_row
        rows = (len(colours) + per_row - 1) // per_row
        self.setFixedSize(per_row * 36, rows * 32)
        self.setCursor(Qt.PointingHandCursor)

    def centre(self, n):
        return QPointF(18 + (n % self.per_row) * 36, 16 + (n // self.per_row) * 32)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        for n, c in enumerate(self.colours):
            pt = self.centre(n)
            if c.upper() == self.current:
                p.setPen(QPen(WHITE, 1.6))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(pt, 13, 13)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c))
            p.drawEllipse(pt, 9.5, 9.5)

    def mousePressEvent(self, e):
        for n, c in enumerate(self.colours):
            d = e.position() - self.centre(n)
            if d.x() ** 2 + d.y() ** 2 < 14 ** 2:
                self.current = c.upper()
                self.update()
                self.on_pick(c)


def mini_notch(p, cx, top, w, h, look="notch", outline=True):
    """The black notch (or floating pill) used in the Settings drawings."""
    if look == "notch":
        path = notch_path(QRectF(cx - w / 2, top, w, h), h * 0.45, min(8.0, h / 3))
    else:
        path = smooth_rect_path(QRectF(cx - w / 2, top + 4, w, h), h / 2)
    p.setPen(QPen(QColor(255, 255, 255, 60), 1) if outline else Qt.NoPen)
    p.setBrush(QColor(0, 0, 0))
    p.drawPath(path)


class NotchPreview(QWidget):
    """Live preview of the closed island: resting or hovered, in the current style."""

    def __init__(self, island):
        super().__init__()
        self.island, self.hover = island, False
        self.setFixedHeight(180)
        self.timer = QTimer(self, interval=1000, timeout=self.update)

    def showEvent(self, e):
        self.timer.start()

    def hideEvent(self, e):
        self.timer.stop()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.NoPen)
        p.setBrush(NAVY)
        p.drawRoundedRect(r, 10, 10)
        isl = self.island
        w, h = (250, 38) if self.hover else (196, 30)
        mini_notch(p, r.center().x(), r.top(), w, h, isl.look, outline=False)
        y = r.top() + (4 if isl.look == "island" else 0)
        h24 = isl.settings.get("clock", {}).get("h24")
        if h24 is None:
            h24 = "AP" not in QLocale.system().timeFormat(QLocale.ShortFormat).upper()
        now = QTime.currentTime().toString("HH:mm" if h24 else "h:mm AP")
        p.setPen(WHITE)
        p.setFont(font(12 if not self.hover else 13, QFont.DemiBold))
        p.drawText(QRectF(r.center().x() - w / 2 + 16, y, 90, h), Qt.AlignLeft | Qt.AlignVCenter, now)
        bat = isl.battery
        if bat:
            pct = int(bat.percent)
            p.setPen(GREEN if bat.power_plugged else WHITE)
            p.drawText(QRectF(r.center().x() + w / 2 - 62, y, 46, h), Qt.AlignRight | Qt.AlignVCenter, f"{pct}%")


class SettingsMorph(QWidget):
    """Click-through black panel that grows from the notch into the Settings window (and back)."""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.src = self.dst = QRectF()
        self.opening, self.k, self.done = True, 0.0, None
        self.anim = QVariantAnimation(self, startValue=0.0, endValue=1.0)
        self.anim.valueChanged.connect(self._step)
        self.anim.finished.connect(lambda: self.done and self.done())

    def run(self, src, dst, opening, done):
        self.setGeometry(QGuiApplication.primaryScreen().geometry())
        self.src, self.dst, self.opening, self.done = src, dst, opening, done
        self.anim.stop()
        self.anim.setDuration(460 if opening else 300)
        curve = QEasingCurve(QEasingCurve.OutBack if opening else QEasingCurve.InCubic)
        curve.setOvershoot(1.1)   # a light spring past the final size, like the reference
        self.anim.setEasingCurve(curve)
        self.k = 0.0
        self.show()
        self.raise_()
        self.anim.start()

    def _step(self, k):
        self.k = k
        self.update()

    def rect_now(self):
        s, d, k = self.src, self.dst, self.k
        lerp = lambda a, b: a + (b - a) * k
        o = QPointF(self.geometry().topLeft())
        return QRectF(lerp(s.left(), d.left()), lerp(s.top(), d.top()), max(1.0, lerp(s.width(), d.width())),
                      max(1.0, lerp(s.height(), d.height()))).translated(-o)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.rect_now()
        p.setPen(QPen(QColor(255, 255, 255, 18), 1))
        p.setBrush(QColor(11, 11, 12))
        p.drawPath(smooth_rect_path(r, min(12.0, r.height() / 2, r.width() / 2)))


class SettingsWindow(QWidget):
    def __init__(self, island):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint)
        self.island = island
        self.setObjectName("settings")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setWindowTitle("Islet Settings")
        self.setWindowIcon(make_tray_icon())
        avail = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(860, min(760, avail.height() - 70))   # shortcut: fixed size (frameless), add a size grip if asked
        self.drag_from = None
        self.morph = SettingsMorph()
        self.restyle()
        self.search_text = {}   # stack index -> searchable text of that page

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        side = QWidget()
        side.setObjectName("sidePane")
        side.setAttribute(Qt.WA_StyledBackground)
        side.setFixedWidth(248)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 16, 0, 14)
        sl.setSpacing(0)
        brand = QHBoxLayout()
        brand.setContentsMargins(18, 2, 16, 18)
        brand.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(self._logo(26))
        brand.addWidget(logo)
        n = QLabel(DISPLAY_NAME)
        n.setObjectName("brand")
        v = QLabel(VERSION)
        v.setObjectName("brandSub")
        brand.addWidget(n)
        brand.addWidget(v, 1)
        sl.addLayout(brand)

        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("Search settings")
        self.search.textChanged.connect(self.filter)
        self.search.addAction(QIcon(self._search_icon()), QLineEdit.LeadingPosition)
        wrap = QHBoxLayout()
        wrap.setContentsMargins(16, 0, 16, 12)
        wrap.addWidget(self.search)
        sl.addLayout(wrap)
        QShortcut(QKeySequence("Ctrl+K"), self, activated=lambda: (self.search.setFocus(), self.search.selectAll()))
        QShortcut(QKeySequence("Ctrl+F"), self, activated=lambda: (self.search.setFocus(), self.search.selectAll()))

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setIconSize(QSize(18, 18))
        sl.addWidget(self.sidebar, 1)
        self.stack = QStackedWidget()
        root.addWidget(side)
        root.addWidget(self.stack, 1)
        self.close_btn = QPushButton("✕", self)
        self.close_btn.setObjectName("closeX")
        self.close_btn.setFixedSize(28, 28)
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.clicked.connect(self.close)
        QShortcut(QKeySequence("Esc"), self, activated=self.close)

        builders = {"General": self._general_page, "Accessibility": self._a11y_page, "Island": self._island_page,
                    "Taskbar": self._taskbar_page, "Widgets": self._widgets_page, "Calls": self._calls_page, "Streaming": self._streaming_page, "Tools": self._tools_page, "Keys": self._keys_page, "Gaming": self._gaming_page, "Pets": self._pets_page, "AI Agents": self._agents_page, "Appearance": self._appearance_page,
                    "Modules": self._modules_page, "Live Activities": self._notify_page,
                    "Music & Video": self._music_page, "Calendar": self._calendar_page, "Panels": self._panels_page,
                    "Privacy & Backup": self._privacy_page, "About": self._about_page}
        for entry in SETTINGS_SECTIONS:
            if entry is None:
                sep = QListWidgetItem()
                sep.setFlags(Qt.NoItemFlags)
                sep.setSizeHint(QSize(10, 11))
                self.sidebar.addItem(sep)
                continue
            name, sub, icon, colour = entry
            self._words = [name, sub]
            self._sub = sub
            self._add_page(name, builders[name](), self._line_icon(icon))
            self.search_text[self.stack.count() - 1] = self._norm(" ".join(self._words))
        self.sidebar.currentItemChanged.connect(self._picked)
        self.sidebar.setCurrentRow(0)

    def restyle(self):
        a = BLUE
        self.setStyleSheet(pages.a11y_css((SETTINGS_CSS % {"family": FAMILY, "sel": "#1c1c1e"})
                                          .replace("#0a84ff", a.name())))

    def _logo(self, size):
        logo = QPixmap(os.path.join(ASSETS, "islet.png"))
        if logo.isNull():
            return make_tray_icon().pixmap(size, size)
        dpr = self.devicePixelRatioF()
        logo = logo.scaled(int(size * dpr), int(size * dpr), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        logo.setDevicePixelRatio(dpr)
        return logo

    def _search_icon(self):
        pm = QPixmap(32, 32)
        pm.setDevicePixelRatio(2)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(GRAY, 1.5))
        p.drawEllipse(QRectF(3, 3, 8, 8))
        p.drawLine(QPointF(10, 10), QPointF(13, 13))
        p.end()
        return pm

    def _line_icon(self, key, size=20):
        """Monochrome sidebar icon (the island's own line glyphs)."""
        pm = QPixmap(size * 2, size * 2)
        pm.setDevicePixelRatio(2)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        self.island.draw_glyph(p, key, size / 2, size / 2, QColor(200, 200, 205), 0.95)
        p.end()
        return pm

    def resizeEvent(self, e):
        self.close_btn.move(self.width() - 40, 14)

    def mousePressEvent(self, e):   # drag the window by any empty spot
        if e.button() == Qt.LeftButton:
            self.drag_from = e.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, e):
        if self.drag_from is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self.drag_from)

    def mouseReleaseEvent(self, e):
        self.drag_from = None

    def notch_rect(self):
        isl = self.island
        g = isl.geometry()
        w, h = max(isl.spw.x, 120), max(isl.sph.x, 24)
        return QRectF(g.left() + (g.width() - w) / 2, g.top(), w, h)

    def open_animated(self):
        """Grow a black panel out of the notch, then fade the settings in on top of it."""
        if self.isVisible() and not self.morph.isVisible():
            self.raise_()
            self.activateWindow()
            return
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.move(screen.left() + (screen.width() - self.width()) // 2, screen.top() + 44)
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        self.activateWindow()

        def reveal():
            fade = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=200)
            fade.valueChanged.connect(self.setWindowOpacity)
            fade.finished.connect(self.morph.hide)
            fade.start(QVariantAnimation.DeleteWhenStopped)
        self.morph.run(self.notch_rect(), QRectF(self.frameGeometry()), True, reveal)

    def closeEvent(self, e):
        """Content goes at once; the panel shrinks back into the notch."""
        e.ignore()
        if self.morph.isVisible() and not self.morph.opening:
            return
        rect = QRectF(self.frameGeometry())
        self.setWindowOpacity(0.0)
        self.morph.run(rect, self.notch_rect(), False, lambda: (self.hide(), self.morph.hide()))

    def _tile(self, key, colour, size=24):
        dpr = 2.0
        pm = QPixmap(int(size * dpr), int(size * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        self.island.draw_app_icon(p, key, QRectF(0.5, 0.5, size - 1, size - 1), colour)
        p.end()
        return pm

    def showEvent(self, e):
        super().showEvent(e)
        try:  # dark title bar + rounded corners on Windows 11
            hwnd = wintypes.HWND(int(self.winId()))
            for attr, val in ((20, 1), (33, 2)):
                v = ctypes.c_int(val)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
        except Exception:
            pass
        if hasattr(self, "shelf_count"):
            self.shelf_count.setText(self._shelf_text())
        self.sidebar.setFocus()

    def _picked(self, item, _prev=None):
        if item is not None and item.data(Qt.UserRole) is not None:
            self.stack.setCurrentIndex(item.data(Qt.UserRole))

    def go_to(self, name):
        name = {"Look": "Island", "Notch": "Island", "Notifications": "Live Activities",
                "Shelf": "Panels"}.get(name, name)
        for i in range(self.sidebar.count()):
            if self.sidebar.item(i).text() == name:
                self.sidebar.setCurrentRow(i)

    @staticmethod
    def _norm(text):
        return text.lower().replace("‑", "").replace("-", "")   # "Wi‑Fi" matches "wifi"

    def filter(self, text):
        """Search: keep only the sections whose names or settings match, and open the first one."""
        q = self._norm(text.strip())
        first = None
        for i in range(self.sidebar.count()):
            item = self.sidebar.item(i)
            idx = item.data(Qt.UserRole)
            if idx is None:
                item.setHidden(bool(q))
                continue
            hit = not q or all(word in self.search_text.get(idx, "") for word in q.split())
            item.setHidden(not hit)
            if hit and first is None:
                first = i
        if q and first is not None:
            self.sidebar.setCurrentRow(first)

    def update_calendar_status(self):
        if hasattr(self, "cal_status"):
            self.cal_status.setText(self.island.cal_status or "")

    # building blocks
    def _add_page(self, name, widget, icon=None):
        item = QListWidgetItem(QIcon(icon), name) if icon else QListWidgetItem(name)
        item.setData(Qt.UserRole, self.stack.count())
        self.sidebar.addItem(item)
        self.stack.addWidget(widget)

    def _page(self, title):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("pageInner")
        inner.setAttribute(Qt.WA_StyledBackground)
        inner.setMaximumWidth(620)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(36, 22, 34, 32)
        lay.setSpacing(0)
        eb = QLabel("SETTINGS")
        eb.setObjectName("eyebrow")
        lay.addWidget(eb)
        t = QLabel(title)
        t.setObjectName("pageTitle")
        lay.addWidget(t)
        s = QLabel(getattr(self, "_sub", ""))
        s.setObjectName("pageSub")
        s.hide()   # kept for search words; the new look has no subtitle
        lay.addWidget(s)
        lay.addSpacing(8)
        outer = QWidget()
        outer.setObjectName("pageInner")
        outer.setAttribute(Qt.WA_StyledBackground)
        oh = QHBoxLayout(outer)
        oh.setContentsMargins(0, 0, 0, 0)
        oh.addWidget(inner, 1)
        scroll.setWidget(outer)
        return scroll, lay

    def _section(self, lay, text):
        s = QLabel(text.upper())
        s.setObjectName("section")
        lay.addWidget(s)
        self._words.append(text)

    def _card(self, lay):
        """A group of rows (no box around it; rows are separated by space)."""
        v = QVBoxLayout()
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        lay.addLayout(v)
        return v

    def _row(self, card, title, sub, control, tile=None):
        row = QWidget()
        row.setObjectName("row")
        row.setAttribute(Qt.WA_StyledBackground)
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 14, 0, 14)
        h.setSpacing(18)
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(3)
        a = QLabel(title)
        a.setObjectName("rowTitle")
        text.addWidget(a)
        if sub:
            b = QLabel(sub)
            b.setObjectName("rowSub")
            b.setWordWrap(True)
            text.addWidget(b)
        box = QWidget()
        box.setLayout(text)
        h.addWidget(box, 1, Qt.AlignVCenter)
        if tile is not None:   # little app icon next to the control
            pic = QLabel()
            pic.setPixmap(self._tile(*tile, size=24))
            h.addWidget(pic, 0, Qt.AlignVCenter)
        if control is not None:
            h.addWidget(control, 0, Qt.AlignRight | Qt.AlignVCenter)
        card.addWidget(row)
        self._words += [title, sub or ""]
        return row

    def _button(self, label, slot, name="action"):
        b = QPushButton(label)
        b.setObjectName(name)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(slot)
        return b

    def _hint(self, lay, text):
        h = QLabel(text)
        h.setObjectName("hint")
        h.setWordWrap(True)
        lay.addWidget(h)
        self._words.append(text)
        return h

    def _set(self, key, sub, value, rebuild=None):
        """Change settings[key][sub]; pages that cache the value are rebuilt next time they open."""
        isl = self.island
        isl.settings.setdefault(key, {})[sub] = value
        save_settings(isl.settings)
        w = isl.page_windows.pop(rebuild, None) if rebuild else None
        if w is not None:
            w.hide()
            w.deleteLater()
        isl.update()

    # pages
    def _general_page(self):
        isl = self.island
        page, lay = self._page("General")
        self._section(lay, "General")
        card = self._card(lay)
        self._row(card, "Run at startup", f"Start {DISPLAY_NAME} when you sign in to Windows.",
                  MacSwitch(startup_enabled(), set_startup))
        self._row(card, "When the island opens",
                  "Last tab opens the island on the page you were on when it closed. Music always opens on the music "
                  "card, or on Home while nothing is playing.",
                  Segmented([("last", "Last tab"), ("music", "Music")], isl.settings.get("open_on", "last"),
                            lambda k: (isl.settings.__setitem__("open_on", k), save_settings(isl.settings))))
        self._section(lay, "Time and units")
        card = self._card(lay)
        clock = isl.settings.get("clock", {})
        h24 = clock.get("h24")
        self._row(card, "Time format", "Used by the island, Home and Clock",
                  Segmented([("system", "System"), ("12", "12-hour"), ("24", "24-hour")],
                            "system" if h24 is None else ("24" if h24 else "12"),
                            lambda k: self._set("clock", "h24", None if k == "system" else k == "24", "clock")))
        self._row(card, "Show seconds", "On the Clock page",
                  MacSwitch(bool(clock.get("seconds")), lambda on: self._set("clock", "seconds", on, "clock")))
        self._row(card, "Temperature", "Weather, Home and the island",
                  Segmented([("C", "°C"), ("F", "°F")], isl.settings.get("weather", {}).get("unit", "C"),
                            lambda k: self._set("weather", "unit", k, "weather")))
        self._section(lay, "Gestures")
        tips = self._card(lay)
        for title, sub in (("Hover", "Opens the island"),
                           ("Scroll", "Changes the volume (or the timer minutes over the Timer button)"),
                           ("Swipe sideways", "Switches pages; over the song (or the small pill) it skips tracks"),
                           ("Drag a file onto the island", "Keeps it on the Shelf"),
                           ("Right-click", "Settings and Quit")):
            self._row(tips, title, sub, None)
        lay.addStretch(1)
        return page

    def _combo(self, options, current, on_change):
        c = ChevronCombo()
        c.setCursor(Qt.PointingHandCursor)
        for key, label in options:
            c.addItem(label, key)
        c.setCurrentIndex(max(0, c.findData(current)))
        c.currentIndexChanged.connect(lambda i: on_change(c.itemData(i)))
        return c

    def _pin_preview(self, page):
        """Live island preview that stays put above the scrolling settings."""
        preview = NotchPreview(self.island)
        preview.setMaximumWidth(550)
        over = QHBoxLayout(preview)
        over.setContentsMargins(0, 0, 12, 12)
        over.addStretch(1)
        over.addWidget(Segmented([("rest", "Resting"), ("hover", "Open")], "rest",
                                 lambda k: (setattr(preview, "hover", k == "hover"), preview.update())),
                       0, Qt.AlignBottom)
        wrap = QWidget()
        wrap.setObjectName("pageInner")
        wrap.setAttribute(Qt.WA_StyledBackground)
        v = QVBoxLayout(wrap)
        v.setContentsMargins(36, 20, 34, 0)
        v.setSpacing(8)
        v.addWidget(preview)
        v.addWidget(page, 1)
        page.widget().layout().itemAt(0).widget().layout().setContentsMargins(0, 10, 0, 32)
        self.previews = getattr(self, "previews", []) + [preview]
        return wrap

    def _slider(self, lo, hi, value, fmt, on_change):
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(14)
        sl = QSlider(Qt.Horizontal)
        sl.setRange(lo, hi)
        sl.setValue(value)
        sl.setFixedWidth(160)
        sl.setCursor(Qt.PointingHandCursor)
        lab = QLabel(fmt(value))
        lab.setObjectName("mono")
        lab.setFixedWidth(52)
        lab.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        sl.valueChanged.connect(lambda v: (lab.setText(fmt(v)), on_change(v)))
        h.addWidget(sl)
        h.addWidget(lab)
        return box

    def _a11y_page(self):
        isl = self.island
        page, lay = self._page("Accessibility")
        cfg = isl.settings.get("a11y", {})
        system = ("system", "Same as Windows")

        def put(key, value):
            isl.settings.setdefault("a11y", {})[key] = value
            save_settings(isl.settings)
            isl.apply_a11y()

        self._section(lay, "Reading")
        card = self._card(lay)
        self._row(card, "Text size", f"Text in Settings and {DISPLAY_NAME}'s other windows. Same as Windows follows "
                  "Text size in Windows' Accessibility settings.",
                  self._combo([system, ("100", "Default"), ("115", "Large"), ("130", "Larger")],
                              cfg.get("text", "system"), lambda k: put("text", k)))
        self._row(card, "Higher contrast text", "Descriptions and other secondary text are drawn brighter, in these "
                  "windows and on the island. Same as Windows turns it on with a Windows contrast theme.",
                  self._combo([system, ("on", "On"), ("off", "Off")], cfg.get("contrast", "system"),
                              lambda k: put("contrast", k)))
        self._section(lay, "Motion and timing")
        card = self._card(lay)
        self._row(card, "Reduce motion", "The island opens and closes without bouncing, and the dock icons don't "
                  "pop or hop. Same as Windows follows Animation effects in Windows settings.",
                  self._combo([system, ("on", "On"), ("off", "Off")], cfg.get("motion", "system"),
                              lambda k: put("motion", k)))
        self._row(card, "Keep notices longer", "Notices, reminders and other messages stay on the island twice as "
                  "long, so there is time to read them.",
                  MacSwitch(bool(cfg.get("longer")), lambda on: put("longer", on)))
        lay.addSpacing(12)
        self._hint(lay, "To make the island itself bigger, use the Notch section.")
        lay.addStretch(1)
        return self._pin_preview(page)

    def _pets_page(self):
        isl = self.island
        page, lay = self._page("Pets")
        get, put = isl.settings.get, isl.set_look_option
        rows = []

        def master(on):
            put("pets_on", on)
            for r in rows:
                r.setEnabled(on)
            isl.yard.sync(isl.settings)

        def kind(k, on):
            cfg = dict(get("pets", {}))
            cfg[k] = on
            put("pets", cfg)
            isl.yard.sync(isl.settings)

        self._section(lay, "Pets")
        card = self._card(lay)
        self._row(card, "Island pets", "Little animals that live in the closed island, between the clock and the "
                  "battery. The island grows a little to give them room. Point at one and it hops with a heart.",
                  MacSwitch(bool(get("pets_on")), master))
        self._section(lay, "Who's here")
        card = self._card(lay)
        subs = {"cat": "Naps a lot, swishes its tail.", "dog": "Wags harder when you pet it.",
                "slime": "Squishes as it goes."}
        for k, (label, _) in pets.KINDS.items():
            rows.append(self._row(card, label, subs[k], MacSwitch(get("pets", {}).get(k, k == "cat"),
                                                                 lambda on, k=k: kind(k, on))))
        for r in rows:
            r.setEnabled(bool(get("pets_on")))
        lay.addStretch(1)
        return page

    def _gaming_page(self):
        isl = self.island
        page, lay = self._page("Gaming")
        get, put = isl.settings.get, isl.set_look_option
        self._section(lay, "When an app fills the screen")
        card = self._card(lay)
        self._row(card, "Fullscreen and maximized apps", "Thin line shrinks the island to a slim bar at the top so it "
                  "covers nothing (hover it to open); Hide takes it away; Keep leaves it as it is.",
                  Segmented([("line", "Thin line"), ("hide", "Hide"), ("keep", "Keep")], isl.fill_mode(),
                            lambda v: put("fill_mode", v)))
        self._row(card, "Gamer overlay", "In fullscreen show a slim CPU, RAM, network and clock strip instead of "
                  "hiding. Set the game to borderless or windowed fullscreen: in exclusive fullscreen nothing can draw "
                  "over it.", MacSwitch(bool(get("gamer_strip")), lambda on: put("gamer_strip", on)))
        self._row(card, "Show it everywhere", "Keep the strip up all the time, not only in fullscreen. Hover it and the "
                  "card opens as usual.", MacSwitch(bool(get("strip_always")), lambda on: put("strip_always", on)))

        self._section(lay, "What the overlay shows")
        card = self._card(lay)
        subs = {"fps": "Frames Windows puts on screen each second: the game's frame rate when it runs borderless or "
                       "windowed, up to your screen's refresh rate.",
                "ping": "Round trip to 1.1.1.1 every 2 seconds. Your game's own server can be slower or faster.",
                "down": "Download rate.", "up": "Upload rate, for streaming and big uploads.",
                "clock": "The strip shrinks to fit what you keep; turn everything off and it stays hidden."}

        def item(key, on):
            cfg = dict(get("strip", {}))
            cfg[key] = on
            put("strip", cfg)

        for key, label in STRIP_ITEMS.items():
            self._row(card, label, subs.get(key),
                      MacSwitch(get("strip", {}).get(key, True), lambda on, k=key: item(k, on)))
        lay.addSpacing(12)
        self._hint(lay, "GPU readings, usage bars, a glass strip and per-app rules aren't built yet.")
        lay.addStretch(1)
        return page

    def _agents_page(self):
        isl = self.island
        page, lay = self._page("AI Agents")
        get, put = isl.settings.get, isl.set_look_option
        self._section(lay, "On the island")
        card = self._card(lay)
        self._row(card, "Show AI agents", "Claude Code and your own agents on the island: the pill shows what an agent "
                  "is doing while it works.", MacSwitch(isl.notify_on("agent"), lambda on: isl.set_notify("agent", on)))
        self._row(card, "Tell me when one finishes", "A notice when an agent ends its turn.",
                  MacSwitch(get("agent_done", True), lambda on: put("agent_done", on)))

        self._section(lay, "Agents")
        card = self._card(lay)
        found = os.path.isdir(aicoding.LOG_DIR)
        state = QLabel("Found" if found else "Not found")
        state.setObjectName("mono")
        self._row(card, "Claude Code", "Read from Claude Code's own session files on this PC; nothing to install or "
                  "connect.\n" + aicoding.LOG_DIR, state)

        self._section(lay, "Your own agents")
        self._hint(lay, "A harness or a script of your own: add it by name, then have it call the notify endpoint "
                   "(turn it on under Tools). Only the names here are heard.")
        card = self._card(lay)
        name = QLineEdit()
        name.setPlaceholderText("my-agent")
        name.setFixedWidth(200)
        names = QLabel()
        names.setObjectName("rowSub")
        names.setWordWrap(True)
        example = QLabel()
        example.setObjectName("mono")
        example.setTextInteractionFlags(Qt.TextSelectableByMouse)
        example.setStyleSheet("background:#141416; border-radius:12px; padding:12px;")

        def show():
            own = get("own_agents", [])
            names.setText(", ".join(own) if own else "None yet.")
            n, port = (own[0] if own else "my-agent"), get("notify_port", 47823)
            example.setText(f'curl "http://127.0.0.1:{port}/agent?name={n}&step=Running%20tests"\n'
                            f'curl "http://127.0.0.1:{port}/agent?name={n}&state=done"')

        def add():
            n = name.text().strip()
            if n and n not in get("own_agents", []):
                put("own_agents", get("own_agents", []) + [n])
            name.clear()
            show()

        def clear():
            put("own_agents", [])
            show()

        name.returnPressed.connect(add)
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(name)
        h.addWidget(self._button("Add", add))
        self._row(card, "Add an agent", "The name it shows under on the island.", box)
        row = self._row(card, "Your agents", None, self._button("Remove all", clear))
        row.layout().itemAt(0).widget().layout().addWidget(names)
        show()
        lay.addSpacing(8)
        lay.addWidget(example)
        lay.addSpacing(12)
        self._hint(lay, "Codex, Antigravity and Hermes, and an Agents tab listing every session, aren't built yet.")
        lay.addStretch(1)
        return page

    def _keys_page(self):
        from PySide6.QtWidgets import QKeySequenceEdit
        from PySide6.QtGui import QKeySequence
        isl = self.island
        page, lay = self._page("Keys")
        self._section(lay, "Hotkeys")
        self._hint(lay, "Click a box and press the combination; Backspace or the clear button removes it. Use Ctrl, "
                   "Alt, Shift or Win with a letter, digit or F-key. A shortcut another app already owns is skipped.")
        card = self._card(lay)
        subs = {}

        def status(action):
            return "Another app already uses this shortcut" if action in isl.hotkey_taken else None

        def save(action, edit):
            text = edit.keySequence().toString(QKeySequence.PortableText)
            if text and hotkey_vk(text) is None:
                edit.setKeySequence(QKeySequence(isl.hotkey(action)))   # not usable: put the old one back
                return
            keys = dict(isl.settings.get("hotkeys", {}))
            keys[action] = text
            isl.set_look_option("hotkeys", keys)
            isl.apply_hotkeys()
            for a, lab in subs.items():
                lab.setText(status(a) or "")
                lab.setVisible(bool(status(a)))

        for action, (title, _) in HOTKEYS.items():
            edit = QKeySequenceEdit(QKeySequence(isl.hotkey(action)))
            edit.setMaximumSequenceLength(1)
            edit.setClearButtonEnabled(True)
            edit.setFixedWidth(176)
            inner = edit.findChild(QLineEdit)
            inner.setFixedWidth(168)
            inner.setAlignment(Qt.AlignCenter)
            inner.setPlaceholderText("Not set")
            edit.editingFinished.connect(lambda a=action, e=edit: save(a, e))
            edit.keySequenceChanged.connect(lambda seq, a=action, e=edit: seq.isEmpty() and save(a, e))
            row = self._row(card, title, status(action) or " ", edit)
            sub = row.findChild(QLabel, "rowSub")
            if sub is not None:
                subs[action] = sub
                sub.setVisible(bool(status(action)))
        lay.addSpacing(12)
        self._hint(lay, "Shortcuts for the screenshot, colour picker, audio output, power mode, reminders and stream "
                   "chat aren't built yet.")
        lay.addStretch(1)
        return page

    def _tools_page(self):
        isl = self.island
        page, lay = self._page("Tools")
        get, put = isl.settings.get, isl.set_look_option
        self._section(lay, "Video and photo")
        card = self._card(lay)
        dirs = QLineEdit(get("export_dirs", ""))
        dirs.setPlaceholderText(r"D:\Renders; C:\Exports")
        dirs.setFixedWidth(260)
        dirs.editingFinished.connect(lambda: put("export_dirs", dirs.text().strip()))
        self._row(card, "Export folders", "Where your editor writes its renders, separated by semicolons. A file "
                  "growing there shows in the pill with its size, speed and time, and a readout says when it is done.",
                  dirs)
        self._section(lay, "Scripts and builds")
        card = self._card(lay)
        port = QLineEdit(str(get("notify_port", 47823)))
        port.setFixedWidth(90)
        port.setValidator(QIntValidator(1024, 65535))

        def save_port():
            if port.text().isdigit():
                put("notify_port", int(port.text()))
                isl.apply_endpoint()
                examples.setText(sample())

        port.editingFinished.connect(save_port)
        self._row(card, "Notify endpoint", "Lets your scripts and builds put a line on the island or a finished file "
                  "on the shelf. Only programs on this PC can reach it; browsers are refused. Examples below.",
                  MacSwitch(bool(get("notify_ep")), lambda on: (put("notify_ep", on), isl.apply_endpoint())))
        self._row(card, "Port", None, port)

        def add_ping():
            put("notify_ep", True)
            isl.apply_endpoint()
            try:
                paths = devtools.install_prompt_ping(get("notify_port", 47823))
            except OSError as exc:
                QMessageBox.warning(self, "Islet", f"Couldn't write your PowerShell profile:\n{exc}")
                return
            QMessageBox.information(self, "Islet", "Done. Open a new PowerShell window: any command that runs 15 "
                                    "seconds or more puts a Finished or Failed line on the island.\n\n"
                                    + "\n".join(paths))
        self._row(card, "Ping when a long command finishes", "Adds a few lines to your PowerShell profile (5 and 7) and "
                  "turns the endpoint on. Remove them from the profile any time to stop.",
                  self._button("Add to PowerShell", add_ping))

        def sample():
            n = get("notify_port", 47823)
            return (f'curl "http://127.0.0.1:{n}/notify?title=Build&body=failed"\n'
                    f'curl "http://127.0.0.1:{n}/shelf?path=C:\\renders\\final.mp4"')

        examples = QLabel(sample())
        examples.setObjectName("mono")
        examples.setTextInteractionFlags(Qt.TextSelectableByMouse)
        examples.setStyleSheet("background:#141416; border-radius:12px; padding:12px;")
        lay.addSpacing(8)
        lay.addWidget(examples)
        lay.addSpacing(12)
        self._section(lay, "Web drawer")
        card = self._card(lay)
        web_rows = []

        def web(on):
            put("web_on", on)
            isl.apply_hotkeys()
            for r in web_rows:
                r.setEnabled(on)
            if not on and getattr(isl, "drawer", None):
                isl.drawer.hide()

        self._row(card, "Web drawer", "Sites you pin open in a rounded drawer that drops down under the island, "
                  "with your sign-ins kept. Open or close it with " + (isl.hotkey("web") or "a key set under Keys") +
                  ".", MacSwitch(bool(get("web_on")), web))
        sites = QLineEdit(", ".join(get("web_sites", [])))
        sites.setPlaceholderText("chatgpt.com, notion.so, web.whatsapp.com")
        sites.setFixedWidth(260)

        def save_sites():
            put("web_sites", [x.strip() for x in sites.text().split(",") if x.strip()])
            if getattr(isl, "drawer", None):
                isl.drawer.build_tabs()

        sites.editingFinished.connect(save_sites)
        web_rows.append(self._row(card, "Pinned sites", "Separated by commas. Each one gets a tab along the top "
                                  "of the drawer.", sites))
        web_rows.append(self._row(card, "Open links in the drawer", "Links and searches from the card's Links tab "
                                  "open in the drawer instead of your browser.",
                                  MacSwitch(bool(get("web_links")), lambda on: put("web_links", on))))
        web_rows.append(self._row(card, "Open it now", None, self._button("Open drawer", lambda: isl.web_drawer().open())))
        for r in web_rows:
            r.setEnabled(bool(get("web_on")))
        lay.addSpacing(12)
        self._hint(lay, "A night light warning for photo apps, media info on drop and script tiles in the card "
                   "aren't built yet.")
        lay.addStretch(1)
        return page

    def _streaming_page(self):
        isl = self.island
        page, lay = self._page("Streaming")
        get, put = isl.settings.get, isl.set_look_option
        self._section(lay, "Camera bubble")
        card = self._card(lay)
        cam_names = [(d.id().data().decode(errors="ignore"), d.description()) for d in camera.devices()]
        key = isl.hotkey("camera")
        self._row(card, "Camera bubble", "Your webcam in a circle that floats over everything, for screen "
                  "recordings and calls. Drag it anywhere, scroll on it to resize, and close it with the x on top. "
                  "Also on the island's Camera page" + (f" and on {key}" if key else "; give it a key under Keys") +
                  ".",
                  self._button("Show / hide", lambda: isl.camera_bubble().toggle()))
        if len(cam_names) > 1:
            def pick_cam(k):
                put("camera_device", k)
                isl.cam_feed.restart()
            self._row(card, "Camera", None, self._combo(cam_names, get("camera_device", cam_names[0][0]), pick_cam))
        self._row(card, "Size", None, self._slider(camera.MIN, camera.MAX, get("camera_size", 200),
                                                   lambda v: f"{v} px", lambda v: isl.camera_bubble().resize_to(v)))
        self._row(card, "Mirror", "Flip the picture like a mirror, the way you're used to seeing yourself.",
                  MacSwitch(get("camera_mirror", True),
                            lambda on: (put("camera_mirror", on), isl.camera_bubble().update(), isl.update())))

        self._section(lay, "On stream")
        card = self._card(lay)
        self._row(card, "Hide from screenshots and recordings", "You still see the island; screenshots, screen "
                  "recordings, streams and screen sharing do not.",
                  MacSwitch(bool(get("hide_capture")), lambda on: (put("hide_capture", on), isl.apply_capture())))

        self._section(lay, "OBS Studio")
        card = self._card(lay)
        found = obs.obs_installed()
        self.obs_status = QLabel(isl.obs.status if get("obs_on") else ("Found" if found else "Not found"))
        self.obs_status.setObjectName("mono")
        port = QLineEdit(str(get("obs_port", 4455)))
        port.setFixedWidth(90)
        port.setValidator(QIntValidator(1, 65535))
        pw = QLineEdit()
        pw.setEchoMode(QLineEdit.Password)
        pw.setPlaceholderText("Saved" if get("obs_pw") else "No password")
        pw.setFixedWidth(200)
        manual = []

        def reconnect():
            isl.apply_obs()
            self.obs_status.setText(isl.obs.status if get("obs_on") else ("Found" if found else "Not found"))

        def set_auto(on):
            put("obs_auto", on)
            for row in manual:
                row.setEnabled(not on)
            reconnect()

        def save_port():
            if port.text().isdigit():
                put("obs_port", int(port.text()))
                reconnect()

        def save_pw():
            put("obs_pw", seal(pw.text()) if pw.text() else "")
            pw.clear()
            pw.setPlaceholderText("Saved" if get("obs_pw") else "No password")
            reconnect()

        port.editingFinished.connect(save_port)
        pw.editingFinished.connect(save_pw)
        self._row(card, "Connect to OBS", "REC or LIVE with the elapsed time and scene in the closed island. Turn on "
                  "the WebSocket server in OBS first: Tools, WebSocket Server Settings.",
                  MacSwitch(bool(get("obs_on")), lambda on: (put("obs_on", on), reconnect())))
        self._row(card, "OBS on this PC", "Installed" if found else "OBS Studio is not installed on this PC.",
                  self.obs_status)
        self._row(card, "Use OBS's own settings", "On: the port and password are read from OBS on this PC. Off: type "
                  "them below yourself.", MacSwitch(get("obs_auto", True), set_auto))
        manual.append(self._row(card, "Port", "Only used with the switch above off.", port))
        manual.append(self._row(card, "Password", "Only used with the switch above off. Leave empty if "
                                "authentication is off in OBS. Saved encrypted for your Windows account.", pw))
        for row in manual:
            row.setEnabled(not get("obs_auto", True))
        lay.addSpacing(12)
        self._hint(lay, "Stream chat from Twitch or YouTube, and hotkeys to start recording or streaming, aren't "
                   "built yet.")
        lay.addStretch(1)
        return page

    def _calls_page(self):
        isl = self.island
        page, lay = self._page("Calls")
        get, put = isl.settings.get, isl.set_look_option
        self._section(lay, "Calls")
        card = self._card(lay)
        self._row(card, "Call timer", "While an app has the microphone open, the closed island shows how long you "
                  "have been talking. Click the mic in it to mute or unmute.",
                  MacSwitch(get("call_timer", True), lambda on: put("call_timer", on)))
        self._row(card, "Microphone HUD", "Show a readout whenever the microphone is muted or unmuted, including by "
                  "other apps.", MacSwitch(get("mic_hud", True), lambda on: put("mic_hud", on)))
        self._row(card, "Meeting clock", "In a call that overlaps a calendar event, the pill shows how long the "
                  "meeting has left.", MacSwitch(get("meeting_clock", True), lambda on: put("meeting_clock", on)))
        lay.addSpacing(12)
        self._hint(lay, "A Call tab with speaker and camera controls, and a mute hotkey, aren't built yet.")
        lay.addStretch(1)
        return page

    def _widgets_page(self):
        isl = self.island
        page, lay = self._page("Widgets")
        self._section(lay, "On Home")
        count = QLabel()
        count.setObjectName("rowSub")
        count.setWordWrap(True)
        lay.addWidget(count)
        box = QWidget()
        grid = QGridLayout(box)
        grid.setContentsMargins(0, 4, 0, 4)
        grid.setSpacing(10)
        lay.addWidget(box)

        def fill():
            keys = isl.settings.get("home_widgets", HOME_DEFAULT)
            count.setText(f"{len(keys)} of 6 on Home. Click to add or remove; they show in the order you add them.")
            while grid.count():
                grid.takeAt(0).widget().deleteLater()
            for n, key in enumerate(HOME_WIDGETS):
                grid.addWidget(WidgetTile(key, keys.index(key) + 1 if key in keys else 0, toggle,
                                           self._line_icon(HOME_WIDGETS[key][2])), n // 3, n % 3)

        def toggle(key):
            keys = list(isl.settings.get("home_widgets", HOME_DEFAULT))
            if key in keys:
                keys.remove(key)
            elif len(keys) < 6:
                keys.append(key)
            isl.set_look_option("home_widgets", keys)
            fill()
            isl.update()

        fill()
        tcfg = isl.tcfg

        def minutes(key, v):
            tcfg[key] = v
            save_settings(isl.settings)
            if not isl.timer_end and isl.timer_kind == "pomo":
                isl.timer_paused = isl.timer_total = float(isl.pomo_length())

        self._section(lay, "Focus timer")
        card = self._card(lay)
        self._row(card, "Focus minutes", "How long each focus round of the Pomodoro timer lasts.",
                  self._slider(5, 90, tcfg["focus"], lambda v: f"{v} min", lambda v: minutes("focus", v)))
        self._row(card, "Break minutes", "The short break after each focus round.",
                  self._slider(1, 30, tcfg["short"], lambda v: f"{v} min", lambda v: minutes("short", v)))
        lay.addSpacing(12)
        self._hint(lay, "The weather's city and the Clock's cities are picked on their tabs in the island; time "
                   "format and temperature unit are under General.")
        for name, desc, _ in HOME_WIDGETS.values():
            self._words.append(f"{name} {desc}")
        lay.addStretch(1)
        return page

    def _taskbar_page(self):
        isl = self.island
        page, lay = self._page("Taskbar")
        put = isl.set_look_option

        def taskbar(key, on):
            put(key, on)
            isl.apply_taskbar()

        get = isl.settings.get
        self._section(lay, "Islet taskbar")
        card = self._card(lay)
        style_rows = []

        def islet(on):
            taskbar("islet_taskbar", on)
            for r in style_rows:
                r.setEnabled(on)

        self._row(card, "Islet taskbar", "A bar along the bottom of your main screen in place of Windows' taskbar, in "
                  "the island's look: Start, your pinned and open apps, the song playing, quick settings and the clock. "
                  "Right-click an app to pin it. Windows' taskbar comes back as it was when you turn this off or quit "
                  "Islet.", MacSwitch(bool(get("islet_taskbar")), islet))
        style_rows.append(self._row(card, "Style", "Notch hangs from the bottom edge of the screen, the way the island "
                                    "hangs from the top. Island floats a little above the edge as a rounded pill.",
                                    Segmented([("notch", "Notch"), ("island", "Island")], get("tb_style", "notch"),
                                              lambda k: (put("tb_style", k), isl.bar.layout_bar(), isl.bar.update()))))
        style_rows.append(self._row(card, "Islet Start menu", "The Start button opens Islet's own Start: search, "
                                    "apps you pin, every app and power. Off, it opens Windows' Start. The Windows "
                                    "key always opens Windows' Start.",
                                    MacSwitch(get("tb_start", True), lambda on: put("tb_start", on))))
        style_rows.append(self._row(card, "Hide over maximized windows", "Maximized windows get the whole screen and the "
                                    "bar steps aside while one is in front. Push the pointer to the bottom edge to "
                                    "bring it back. It always steps aside for fullscreen games and videos.",
                                    MacSwitch(get("tb_hide_max", True), lambda on: put("tb_hide_max", on))))
        for r in style_rows:
            r.setEnabled(bool(get("islet_taskbar")))

        self._section(lay, "Alt+Tab")
        card = self._card(lay)

        def alt_tab(on):
            put("alt_tab", on)
            isl.switcher.enable(on)

        self._row(card, "Islet's Alt+Tab", "Alt+Tab shows your windows as live cards in the island's look; keep Alt "
                  "held and press Tab (Shift+Tab to go back) or the arrow keys, let go to switch, Esc to stay. Works "
                  "with or without the Islet taskbar.", MacSwitch(bool(get("alt_tab")), alt_tab))

        self._section(lay, "Windows' taskbar")
        card = self._card(lay)
        self._row(card, "Hide the taskbar", "Takes Windows' taskbar off the screen, so the island is all there is at the "
                  "edges and windows get the full height. Start still opens with the Windows key, and Islet's settings "
                  "from the gear in the open island. The taskbar comes back as it was when you turn this off or quit "
                  "Islet.",
                  MacSwitch(bool(isl.settings.get("taskbar_hide")), lambda on: taskbar("taskbar_hide", on)))
        self._row(card, "Auto-hide the taskbar", "The taskbar slides away until you push the pointer to the bottom of "
                  "the screen, so the screen stays clean round the island.",
                  MacSwitch(bool(isl.settings.get("taskbar_autohide")), lambda on: taskbar("taskbar_autohide", on)))
        self._section(lay, "System tray")
        card = self._card(lay)
        self._row(card, "Choose which icons show", "The tray icons turned on under Other system tray icons in Windows' "
                  "taskbar settings sit on the taskbar; the rest stay behind the arrow.",
                  self._button("Open Windows settings", lambda: os.startfile("ms-settings:taskbar")))
        lay.addSpacing(12)
        self._hint(lay, "Hover an app to see its windows live; the Wi-Fi, sound and battery icons and the clock open "
                   "Windows' quick settings and notifications. Tray icons, Win+1 to Win+0, a taskbar on every screen "
                   "and the left or right side aren't built yet.")
        lay.addStretch(1)
        return page

    def _island_page(self):
        isl = self.island
        page, lay = self._page("Island")
        put = isl.set_look_option
        get = isl.settings.get
        margin_row = []

        def position(k):
            put("position", k)
            for r in margin_row:
                r.setEnabled(k != "center")

        self._section(lay, "Placement")
        card = self._card(lay)
        self._row(card, "Position", "Where the island sits along the top edge of the screen.",
                  Segmented([("left", "Left"), ("center", "Center"), ("right", "Right")], get("position", "center"),
                            position))
        margin_row.append(self._row(card, "Edge margin", "Distance from the side of the screen when the island is "
                                    "left or right along the top.",
                                    self._slider(0, 200, get("edge_margin", 24), lambda v: f"{v} px",
                                                 lambda v: put("edge_margin", v))))
        margin_row[0].setEnabled(get("position", "center") != "center")
        screens = [("0", "Main display")] + [
            (str(n), f"Screen {n} · {sc.size().width()} × {sc.size().height()}")
            for n, sc in enumerate(QGuiApplication.screens(), 1)]
        self._row(card, "Monitor", "The screen the island shows on. Main display follows the one Windows calls main. "
                  "A screen that is unplugged hands the island to the main display until it is back.",
                  self._combo(screens, str(get("monitor", 0)), lambda k: put("monitor", int(k))))
        self._row(card, "Show the island", "Always on screen; Smart tucks it away over maximized apps; Minimal keeps "
                  "just a small handle at the top.",
                  Segmented([("always", "Always"), ("smart", "Smart"), ("minimal", "Minimal")],
                            get("visibility", "always"), isl.set_visibility))

        self._section(lay, "Behaviour")
        card = self._card(lay)
        self._row(card, "Hidden until hover", "Nothing on screen until you rest the pointer where the island would be; "
                  "then it opens as usual. Volume, notices and timers still show.",
                  MacSwitch(bool(get("hidden")), lambda on: put("hidden", on)))
        self._row(card, "Open delay", "How long the pointer rests on the island before it opens.",
                  self._slider(0, 600, get("open_delay", 180), lambda v: f"{v} ms", lambda v: put("open_delay", v)))
        self._row(card, "Reverse scrolling on the island", "The wheel turns the music volume and lists the other way. "
                  "Turn it on if you reversed your wheel in your mouse's own app.",
                  MacSwitch(bool(get("reverse_scroll")), lambda on: put("reverse_scroll", on)))
        self._row(card, "Animation speed", "How fast the island opens, closes and changes shape. Quick takes about a "
                  "third less time. How long it waits before opening is the open delay above.",
                  Segmented([("relaxed", "Relaxed"), ("normal", "Normal"), ("quick", "Quick")],
                            get("anim_speed", "normal"), lambda k: (put("anim_speed", k), isl.apply_a11y())))

        self._section(lay, "HUDs")
        card = self._card(lay)
        for key, title, sub in (("volume", "Volume", "Show volume changes in the island."),
                                ("brightness", "Brightness", "Show screen brightness changes."),
                                ("battery", "Battery", "Charging, unplugged and low battery."),
                                ("earbuds", "Bluetooth devices", "Headphones connecting and disconnecting, with "
                                 "battery level when the device reports one."),
                                ("caps", "Caps Lock", "Show when Caps Lock is turned on or off.")):
            self._row(card, title, sub, MacSwitch(isl.notify_on(key), lambda on, k=key: isl.set_notify(k, on)))
        self._row(card, "Battery time left", "Windows' estimate next to the label in the battery notice.",
                  MacSwitch(get("battery_left", True), lambda on: put("battery_left", on)))

        self._section(lay, "Live activities")
        card = self._card(lay)
        self._row(card, "Downloads", "Show files arriving in your Downloads folder, and a readout when one finishes. "
                  "Works with any browser.",
                  MacSwitch(isl.notify_on("downloads"), lambda on: isl.set_notify("downloads", on)))
        self._row(card, "Sensor indicator", "A notice on the island when the microphone or camera turns on.",
                  MacSwitch(isl.notify_on("privacy"), lambda on: isl.set_notify("privacy", on)))

        self._section(lay, "Now playing")
        card = self._card(lay)
        self._row(card, "Show the song title in the closed island", "While music plays, the closed island shows the "
                  "song's title between the cover and the bars. The island grows a little wider for it.",
                  MacSwitch(bool(get("pill_title")), lambda on: put("pill_title", on)))
        apps = QLineEdit(get("music_apps", ""))
        apps.setFixedWidth(220)
        apps.setPlaceholderText("Spotify, foobar2000")
        apps.editingFinished.connect(lambda: put("music_apps", apps.text().strip()))
        self._row(card, "Music from", "Which apps the music card shows. Choose your music player so videos in the "
                  "browser and games never take the card over.",
                  Segmented([("all", "Every app"), ("only", "Only these apps"), ("except", "All but these apps")],
                            get("music_from", "all"), lambda k: put("music_from", k)))
        self._row(card, "Apps", "App names, separated by commas, as they appear in Task Manager.", apps)
        lay.addStretch(1)
        return self._pin_preview(page)

    def _appearance_page(self):
        isl = self.island
        page, lay = self._page("Appearance")
        put = isl.set_look_option
        get = isl.settings.get

        def shape(k):
            isl.set_look(k)
            for pv in getattr(self, "previews", []):
                pv.update()

        self._section(lay, "Appearance")
        card = self._card(lay)
        self._row(card, "Shape", "Island floats just below the top edge, round all over. Notch hangs from the edge "
                  "and curves into it, like a MacBook's.",
                  Segmented([("island", "Island"), ("notch", "Notch")], isl.look, shape))
        self._row(card, "Material", "Glass blurs whatever is behind the island, live, under a tint of its colour. "
                  "To see behind itself the island stays out of screenshots and recordings while glass is on.",
                  Segmented([("solid", "Solid"), ("glass", "Glass")], "glass" if get("glass") else "solid",
                            lambda k: (put("glass", k == "glass"), isl.apply_capture())))
        self._row(card, "Colour", "The island's own colour. Black blends into a notch on a dark screen; the others "
                  "are soft tints that still read as dark.",
                  self._combo([(k, v[0]) for k, v in THEMES.items()], get("theme", "black"),
                              lambda k: (put("theme", k), isl.update())))
        self._row(card, "Distance from top", "Space between the top of the screen and the island. The Notch shape "
                  "always hangs from the edge.",
                  self._slider(0, 40, get("top_gap", TOP_MARGIN), lambda v: f"{v} px", lambda v: put("top_gap", v)))
        self._row(card, "When resting, show", "What the island shows while nothing plays and nothing is going on. "
                  "Music, timers and notices still take it over.",
                  self._combo([("clock", "Time and battery"), ("nothing", "Nothing, just the island")],
                              get("resting", "clock"), lambda k: put("resting", k)))
        self._row(card, "Motion", "Fluid moves at your screen's full refresh rate. Battery saver keeps it at 30 frames "
                  "a second, and Balanced runs at 60 and does that only on battery.",
                  Segmented([("fluid", "Fluid"), ("balanced", "Balanced"), ("saver", "Battery saver")],
                            get("motion", "balanced"), lambda k: put("motion", k)))
        self._row(card, "Visualizer", "What plays beside the artwork on the pill while music plays: bars of square "
                  "pixels, or smooth rounded bars.",
                  Segmented([("pixels", "Pixels"), ("bars", "Bars")], get("visualizer", "bars"),
                            lambda k: put("visualizer", k)))
        installed = set(QFontDatabase.families())
        fonts = [("", "System (Segoe UI)")] + [(n, n) for n in FONT_CHOICES if n in installed]
        self._row(card, "Font", "The letters the island and this window write in. Only fonts installed on this PC are "
                  "listed; numbers keep their own even-width font.",
                  self._combo(fonts, get("font", ""), isl.set_font))
        self._row(card, "Corners", "How round the corners are, from square to fully round. The pill and the open "
                  "island follow it.",
                  self._slider(0, 100, get("corners", 100), lambda v: f"{v}%", lambda v: put("corners", v)))
        self._row(card, "Accent", "Colours the buttons, switches, sliders and highlights.",
                  AccentDots(ACCENT_DOTS, get("accent", "#0A84FF"), isl.set_accent))

        self._section(lay, "Music card")
        card = self._card(lay)
        self._row(card, "Background", "Behind the music card: a soft glow in the cover's colour, or the island's plain "
                  "surface.",
                  Segmented([("album", "Album colours"), ("plain", "Plain")], get("music_bg", "album"),
                            lambda k: put("music_bg", k)))
        self._row(card, "Progress bar", "How the card shows how far the song has played. Wave ripples while it plays "
                  "and lies flat when paused; Pixels shimmer behind a glowing head; Comet pulses and sheds sparks; "
                  "Simple is a plain line.",
                  Segmented([("wave", "Wave"), ("pixels", "Pixels"), ("comet", "Comet"), ("simple", "Simple")],
                            get("progress", "wave"), lambda k: put("progress", k)))

        self._section(lay, "Glow")
        card = self._card(lay)
        self._row(card, "Glow while music plays", "A soft halo around the island that pulses with the music",
                  MacSwitch(get("glow", True), isl.set_glow))
        self._row(card, "Glow colour", "A spinning RGB rainbow, or the album cover's colour",
                  Segmented([("rgb", "RGB"), ("album", "Album")], get("glow_mode", "rgb"), isl.set_glow_mode))
        lay.addStretch(1)
        return self._pin_preview(page)

    def _modules_page(self):
        isl = self.island
        page, lay = self._page("Modules")
        off = set(isl.settings.get("hidden_pages", []))
        names = dict(DOCK)
        placed = set()
        groups = [(g, [k for k in keys if k in names]) for g, keys in MODULE_GROUPS]
        rest = [k for k in names if not any(k in keys for _, keys in groups)]
        if rest:
            groups.append(("More", rest))
        for title, keys in groups:
            self._section(lay, title)
            card = self._card(lay)
            for key in keys:
                placed.add(key)
                sw = MacSwitch(key == "home" or key not in off, lambda on, k=key: isl.set_page_enabled(k, on))
                if key == "home":
                    sw.setEnabled(False)
                    sw.setToolTip("Home is always in the dock")
                desc = DOCK_INFO.get(key, ("", ""))[0]
                if key == "media":
                    desc += " (shown only while something plays)"
                self._row(card, names[key], desc, sw, (key, TILE_COLOURS.get(key, "#636366")))
                self._words.append(DOCK_INFO.get(key, ("", ""))[1])
        lay.addStretch(1)
        return page

    def _notify_page(self):
        isl = self.island
        page, lay = self._page("Live Activities")
        labels = {k: (t, s) for k, t, s in NOTIFY_LABELS}
        done = set()
        for section, items in NOTIFY_GROUPS:
            self._section(lay, section)
            card = self._card(lay)
            for key, glyph, colour in items:
                if key not in labels:
                    continue
                done.add(key)
                t, s = labels[key]
                self._row(card, t, s, MacSwitch(isl.notify_on(key), lambda on, k=key: isl.set_notify(k, on)),
                          (glyph, colour))
        rest = [k for k, _, _ in NOTIFY_LABELS if k not in done]
        if rest:
            self._section(lay, "Other")
            card = self._card(lay)
            for key in rest:
                t, s = labels[key]
                self._row(card, t, s, MacSwitch(isl.notify_on(key), lambda on, k=key: isl.set_notify(k, on)),
                          ("message", "#636366"))
        lay.addStretch(1)
        return page

    def _privacy_page(self):
        isl = self.island
        page, lay = self._page("Privacy & Backup")
        self._hint(lay, "Everything Islet stores stays on this PC, in %APPDATA%\\WinIsland. Weather, currency, "
                   "calendar feeds and the analytics or sales accounts you connect are fetched from the internet; "
                   "nothing about you is sent anywhere else. Keys you connect are encrypted for your Windows "
                   "account.")
        self._section(lay, "Clipboard")
        card = self._card(lay)
        self._row(card, "Keep clipboard history", "Save what you copy for the Clipboard page. Text from password "
                  "managers is never saved.",
                  MacSwitch(isl.settings.get("clip_history", True), isl.set_clip_history))
        self._row(card, "Clear clipboard history", "Pinned items are kept", self._button("Clear", isl.clear_clips))
        self._section(lay, "Backup & restore")
        self._hint(lay, "Backups stay on this PC unless you move them. They are not encrypted, so keep them "
                   "somewhere private. Connected keys and calendar links are not included.")
        card = self._card(lay)
        self.backup_images = MacSwitch(False)
        self._row(card, "Include clipboard images", "Text history is always included; makes the backup larger",
                  self.backup_images)
        self._row(card, "Export backup", "Settings, notes, links, clipboard and screen time, as one .zip file",
                  self._button("Export backup…", self.export_backup))
        self._row(card, "Restore a backup", "Replaces your current data, then restarts Islet",
                  self._button("Import…", self.import_backup))
        lay.addStretch(1)
        return page

    def export_backup(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Islet backup",
                                              os.path.join(os.path.expanduser("~"), "Documents",
                                                           f"Islet backup {time.strftime('%Y-%m-%d')}.zip"),
                                              "Zip files (*.zip)")
        if not path:
            return
        try:
            n = export_backup(path, os.path.dirname(SETTINGS_PATH), self.backup_images.isChecked())
            QMessageBox.information(self, "Backup saved", f"Saved {n} files to\n{path}")
        except OSError as exc:
            QMessageBox.warning(self, "Backup failed", str(exc))

    def import_backup(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import Islet backup", os.path.expanduser("~"),
                                              "Zip files (*.zip)")
        if not path:
            return
        if QMessageBox.question(self, "Import backup", "This replaces your current Islet settings and data with the "
                                "backup, then restarts Islet. Continue?") != QMessageBox.Yes:
            return
        try:
            import_backup(path, os.path.dirname(SETTINGS_PATH))
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            QMessageBox.warning(self, "Import failed", str(exc))
            return
        restart_islet()

    def _music_page(self):
        isl = self.island
        page, lay = self._page("Music & Video")
        card = self._card(lay)
        self._row(card, "Now Playing card", "Compact is a small card washed in the album's colour, with the pages as "
                  "icons along its top. Full panel is the wide card with the title bar and the dock.",
                  Segmented([("compact", "Compact"), ("full", "Full panel")],
                            isl.settings.get("music_card", "compact"), lambda k: isl.set_look_option("music_card", k)))
        self._row(card, "Synced lyrics", "The line being sung, under the player. Lyrics come from LRCLIB "
                  "(lrclib.net), which is sent the song's title and artist.",
                  MacSwitch(isl.settings.get("lyrics", True), lambda on: isl.set_look_option("lyrics", on)))
        self._row(card, "Music video source", "What the video view shows (click the album cover to open it)",
                  Segmented([("youtube", "YouTube"), ("canvas", "Spotify Canvas")], isl.video_source,
                            isl.set_video_source))
        key = QLineEdit(isl.yt_key)
        key.setFixedWidth(220)
        key.setEchoMode(QLineEdit.Password)
        key.setPlaceholderText("Optional")
        key.editingFinished.connect(lambda: isl.set_yt_key(key.text()))
        self._row(card, "YouTube API key", "Not needed: videos are found without a key. A key uses YouTube's "
                  "official search instead.", key)
        area = QWidget()
        h = QHBoxLayout(area)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self._button("Choose…", isl.pick_video_area))
        h.addWidget(self._button("Reset", isl.reset_video_area))
        self._row(card, "Spotify Canvas area", "Which part of the Spotify window holds the video", area)
        lay.addStretch(1)
        return page

    def _calendar_page(self):
        from PySide6.QtWidgets import QPlainTextEdit
        isl = self.island
        page, lay = self._page("Calendar")
        self._hint(lay, "Paste your calendar's private iCal link. Islet shows what's next, reminds you 10 minutes "
                   "before, and gives you a Join button for Teams, Google Meet, Zoom and Webex meetings. "
                   "No sign-in needed; you can add several links, one per line.")
        box = QPlainTextEdit("\n".join(isl.settings.get("calendar_urls", [])))
        box.setPlaceholderText("https://calendar.google.com/calendar/ical/…/basic.ics")
        box.setFixedHeight(84)
        box.setStyleSheet("QPlainTextEdit { background: #161618; border: 1px solid #1f1f22; "
                          "border-radius: 8px; padding: 6px; font-family: Consolas; font-size: 12px; }")
        lay.addWidget(box)
        row = QHBoxLayout()
        row.addWidget(self._button("Save", lambda: isl.set_calendar_urls(box.toPlainText().splitlines()), "primary"))
        row.addWidget(self._button("Sync now", isl.calendar.refresh))
        self.cal_status = QLabel(isl.cal_status)
        self.cal_status.setObjectName("rowSub")
        row.addWidget(self.cal_status, 1)
        lay.addLayout(row)
        self._section(lay, "Where to find the link")
        how = self._card(lay)
        self._row(how, "Google Calendar", "calendar.google.com → ⚙ Settings → click your calendar on the "
                  "left → Integrate calendar → copy “Secret address in iCal format”", None)
        self._row(how, "Outlook / Microsoft 365", "outlook.com (or Outlook on the web) → ⚙ Settings → Calendar "
                  "→ Shared calendars → Publish a calendar → “Can view all details” → copy the ICS link",
                  None)
        self._row(how, "iCloud", "iCloud Calendar → share icon next to a calendar → Public Calendar → copy link",
                  None)
        self._hint(lay, "Keep these links private: anyone with the link can read the calendar. Islet only stores "
                   "them on this PC and refreshes every 10 minutes.")
        lay.addStretch(1)
        return page

    def _shelf_text(self):
        n = len(self.island.shelf)
        return f"{n} file{'s' if n != 1 else ''} on the shelf"

    def _panels_page(self):
        isl = self.island
        page, lay = self._page("Panels")
        put = isl.set_look_option
        off = set(isl.settings.get("hidden_pages", []))

        def tab(key):
            return MacSwitch(key not in off, lambda on: isl.set_page_enabled(key, on))

        def limit(key, attr, v):
            put(key, v)
            setattr(isl.clips, attr, v)
            isl.clips._trim()
            isl.refresh_page("clipboard")

        self._section(lay, "Files")
        card = self._card(lay)
        self._row(card, "Files tab", "Drop files on the island to park them, then drag them out into an email, chat "
                  "or folder. Double-click a file to open it.", tab("shelf"))
        self._row(card, "Send to phone", "A tab that shows a code: scan it on the same Wi-Fi to download files, or "
                  "send photos and files from your phone to this PC. Nothing leaves your network.", tab("drop"))
        self._row(card, "Remove after dragging out", "Otherwise files stay on the shelf until you remove them",
                  MacSwitch(bool(isl.settings.get("shelf_remove_on_drag")), isl.set_shelf_remove))
        self.shelf_count = QLabel(self._shelf_text())
        self.shelf_count.setObjectName("rowSub")

        def clear():
            isl.clear_shelf()
            self.shelf_count.setText(self._shelf_text())

        row = self._row(card, "Clear shelf", None, self._button("Clear", clear))
        row.layout().itemAt(0).widget().layout().addWidget(self.shelf_count)
        self._section(lay, "Clipboard")
        card = self._card(lay)
        self._row(card, "Clipboard tab", "Everything you copied, in a tab of the card. Pin an entry to keep it.",
                  tab("clipboard"))
        self._row(card, "Clipboard history", "Keeps what you copy, even across a restart. Password managers' copies "
                  "are skipped.", MacSwitch(isl.settings.get("clip_history", True), isl.set_clip_history))
        self._row(card, "Entries to keep", "Copied text; pinned entries don't count and stay until you remove them.",
                  self._slider(10, ClipStore.MAX_TEXT, isl.clips.max_text, str,
                               lambda v: limit("clip_keep", "max_text", v)))
        self._row(card, "Hours to keep them", "Older copies are removed, pinned ones stay. Forever keeps them until "
                  "the limit above.",
                  self._slider(0, 168, isl.clips.max_hours, lambda v: f"{v} h" if v else "Forever",
                               lambda v: limit("clip_hours", "max_hours", v)))
        self._row(card, "Clear clipboard history", "Pinned entries are kept", self._button("Clear", isl.clear_clips))
        self._section(lay, "Controls")
        card = self._card(lay)
        self._row(card, "Controls tab", "Live performance, volume, brightness and quick switches, in the card.",
                  tab("system"))
        self._section(lay, "PC Deck")
        card = self._card(lay)
        self._row(card, "Deck tab", "Turn your phone into a trackpad and remote for this PC by scanning a code.",
                  tab("deck"))
        lay.addSpacing(12)
        self._hint(lay, "Mirroring Windows notifications, a web tab and a launcher with app slots aren't built yet.")
        lay.addStretch(1)
        return page

    def _about_page(self):
        page, lay = self._page("About")
        self._section(lay, "About")
        card = self._card(lay)
        self._row(card, f"{DISPLAY_NAME} {VERSION}", "Not affiliated with Apple Inc. Dynamic Island is a trademark of "
                  "Apple Inc.", QLabel())
        folder = os.path.dirname(SETTINGS_PATH)
        shown = folder.replace(os.environ.get("APPDATA") or "%APPDATA%", "%APPDATA%")
        self._row(card, "Data folder", shown, self._button("Open", lambda: os.startfile(folder)))
        self._row(card, "Welcome tour", "A minute's walk through what Islet can do, page by page.",
                  self._button("Take the tour", lambda: (self.close(), self.island.show_tour())))
        self._row(card, f"Quit {DISPLAY_NAME}", "Closes the island until you start it again",
                  self._button("Quit", QApplication.quit, "danger"))

        self._section(lay, "Footprint")
        card = self._card(lay)
        proc = psutil.Process()
        proc.cpu_percent(None)   # first call only starts the measurement

        def measure():
            mb = proc.memory_info().rss / 2 ** 20
            cpu = proc.cpu_percent(None) / (psutil.cpu_count() or 1)
            return f"Using {mb:.1f} MB · {cpu:.1f}% CPU right now"

        row = self._row(card, measure(), "Measured with this window open; closed, Islet uses less.",
                        self._button("Copy as image", lambda: QApplication.clipboard().setPixmap(row.grab())))
        title = row.findChild(QLabel, "rowTitle")
        timer = QTimer(page, interval=2000)
        timer.timeout.connect(lambda: title is not None and page.isVisible() and title.setText(measure()))
        timer.start()
        lay.addStretch(1)
        return page


# --------------------------------------------------------------------------- #
# The island
# --------------------------------------------------------------------------- #
class Island(QWidget):
    def __init__(self, media: MediaWorker, sensors: SensorWorker):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                         Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle(DISPLAY_NAME)
        self.setFixedSize(WIN_W, WIN_H)

        # media
        self.media = media
        media.updated.connect(self.on_media)
        self.info = None
        self.glass_img, self.glass_rect = None, QRectF()
        self.glass_timer = QTimer(self, interval=100, timeout=self.grab_glass)
        self.art = None
        self.art_ver = -1
        self.art_cache = {}
        self.accent = QColor(235, 235, 235)

        # sensors
        sensors.brightness.connect(self.on_brightness)
        sensors.privacy.connect(self.on_privacy)
        sensors.wifi.connect(self.on_wifi)
        self.brightness = None
        self.privacy = {"webcam": [], "microphone": []}
        self.ssid = "?"
        self.volume = Volume()
        self.mic = Mic()
        self.obs = obs.OBSLink()
        self.obs.changed.connect(self.on_obs)
        self.call_start, self.mic_muted = None, None
        v = self.volume.read()
        self.vol_level, self.vol_muted = v if v else (None, False)
        self.vol_changed_at = -10.0
        self.vol_poll_at = 0.0

        # Spotify video mirror
        self.settings = load_settings()
        self.mirror = WindowMirror(self.settings.get("mirror"))
        self.mirror.frame.connect(self.on_frame)
        self.video_frame = None
        self.video_status = "closed"
        self.prefer_video = False   # Music always opens on Now Playing; the cover opens the video for that visit
        self.settings.pop("prefer_video", None)
        self.picker = None

        # look & motion
        self.look = self.settings.get("look", "notch")      # "notch" (Mac) or "island" (floating)
        self.apply_accent(self.settings.get("accent", "#0A84FF"))
        self.prev_state = None
        self.bubble = Spring(0.0, 260, 24)                   # split-off timer bubble (0 = merged, 1 = out)
        self.bar_lv = [0.2] * 6
        self.bar_tg = [0.2] * 6
        self.bar_next = 0.0
        self.press = (None, -10.0)
        self.slide_dir = 0                 # page slide direction (-1 / +1)
        self.addtools_from = "home"        # page to go back to when Add to dock closes
        self.glow = 0.0                    # album glow strength (eases in / out)
        self.marquee_t0 = 0.0
        self.activity_t0 = -10.0
        self.swipe_acc = 0.0
        self.swipe_at = -10.0
        self.scrubbing = False
        self.scrub_pos = 0.0
        self.scrub_h = 0.0
        self.notify = self.settings.setdefault("notify", {})
        if not self.settings.get("dock_trimmed"):
            self.settings["hidden_pages"] = sorted(set(self.settings.get("hidden_pages", [])) | set(MORE_TOOLS))
            self.settings["dock_trimmed"] = True
        self.dock_editing = False
        self.dock_lift, self.dock_bounce, self.dock_open_at = {}, (None, 0.0), 0.0

        # file shelf
        # several named shelves; self.shelf is the open one's list of paths
        self.shelves = self.settings.get("shelves") or [{"name": "Desk", "items": self.settings.get("shelf", [])}]
        for sh in self.shelves:
            sh["items"] = [f for f in sh["items"] if os.path.exists(f)]
        self.shelf_index = min(max(0, self.settings.get("shelf_current", 0)), len(self.shelves) - 1)
        self.shelf = self.shelves[self.shelf_index]["items"]
        self.shelf_scroll = 0
        self.shelf_icons = {}
        self.drag_hover = False
        self.drag_candidate = None
        self.enter_with_button = False
        self.setAcceptDrops(True)

        # calendar: events from the iCal links plus the ones you add on the Calendar page
        self.ical_events = []
        self.events = sorted(self.settings.get("local_events", []), key=lambda e: (e["start"], e["title"]))
        self.cal_status = ""
        self.cal_alerted = set()
        self.calendar = CalendarWorker(self.settings.get("calendar_urls", []))
        self.calendar.updated.connect(self.on_calendar)

        # bluetooth headphones
        self.bt = None
        self.settings_window = None

        # YouTube music video
        self.video_source = self.settings.get("video_source", "youtube")
        self.yt_key = self.settings.get("yt_key", "")
        self.yt_cache = self.settings.setdefault("yt_cache", {})
        self.yt_search = YouTubeSearch()
        self.yt_search.result.connect(self.on_yt_result)
        self.yt_track = None          # song the current candidates belong to
        self.yt_ids = []
        self.yt_index = 0
        self.yt_status = ""           # searching / loading / ready / notfound / error text
        self.yt_window = None
        self.yt_last_sync = 0.0
        self.yt_last_pos = None

        # clipboard history, notes, links (pages.py)
        data_dir = os.path.dirname(SETTINGS_PATH)
        self.clips = ClipStore(data_dir)
        self.clips.max_text = self.settings.get("clip_keep", ClipStore.MAX_TEXT)
        self.clips.max_hours = self.settings.get("clip_hours", 0)
        self.notes = NoteStore(data_dir)
        self.links = LinkStore(data_dir)
        self.page_windows = {}
        self.st_path = os.path.join(data_dir, "screentime.json")
        self.st = load_json(self.st_path, {})
        self.st_alerted = None
        self.app_names, self.app_icons = {}, {}
        self.clip_thumbs = {}

        # clipboard
        self.started_at = time.time()
        QApplication.clipboard().dataChanged.connect(self.on_clipboard)

        # timer / stopwatch
        self.timer_minutes = 5
        self.timer_end = None
        self.timer_total = 300.0           # length of the running countdown / pomodoro phase (seconds)
        self.timer_kind = "countdown"      # "countdown" or "pomo"
        self.timer_paused = None           # seconds left while paused
        self.stopwatch_start = None
        self.stopwatch_acc = 0.0           # time banked before the last pause
        self.laps = []
        self.timer_mode = "pomodoro"       # selected row on the Timers page
        self.tcfg = self.settings.setdefault("timers", {"focus": 25, "short": 5, "long": 15, "cycles": 4,
                                                        "auto": True})
        self.pomo = {"phase": "focus", "round": 1}
        self.water = self.settings.setdefault("water", {"goal": 8, "every": 45, "remind": False, "log": {}})
        self.water_next = time.time() + self.water["every"] * 60

        # shape & state
        self.state = "compact"
        self.placed_w = 70
        self.spw = Spring(70, 230, 22)   # width
        self.sph = Spring(22, 300, 28)   # height
        self.reduce_motion = False
        self.spw.target, self.sph.target = SIZES["compact"]
        self.fade = 0.0
        self.page = "media"
        self.frame_a = 0.0                 # header + dock visibility (eases in as the panel opens)
        self.vol_hit = None                # System page volume slider
        self.vol_drag = False
        self.hist = {k: deque([0.0] * 40, maxlen=40) for k in ("cpu", "ram", "down", "up")}
        self.disk = 0.0
        logo = os.path.join(ASSETS, "png", "islet-48.png")
        self.logo = QPixmap(logo) if os.path.exists(logo) else None

        self.expanded = False
        self.hover_block = False
        self.inside = False
        self.hover_since = None
        self.leave_since = None
        self.cursor_local = QPointF(-1, -1)
        self.activity = None
        self.buttons = []
        self.progress_hit = None

        # system stats
        self.battery = psutil.sensors_battery()
        self.cpu = psutil.cpu_percent(None)
        self.net_last = psutil.net_io_counters()
        self.net_down = self.net_up = 0.0
        self.caps = caps_lock_on()

        self.opacity = 0.0
        self.opacity_target = 1.0
        self.clickthrough = None
        self.slow_count = 0

        self.clock = QElapsedTimer()
        self.clock.start()
        self.now = 0.0
        self.last_paint = 0.0

        self.menu = self.build_menu()

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.timer.start(16)
        self.slow = QTimer(self)
        self.slow.timeout.connect(self.slow_tick)
        self.slow.start(1000)
        self.agent_seen = None   # transcript we last showed as working (to say "Done" once)
        self.watch_downloads()
        self.deck, self.deck_art_key = None, None
        self.apply_a11y()
        global FAMILY
        self.default_family = FAMILY
        if self.settings.get("font") in QFontDatabase.families():
            FAMILY = self.settings["font"]
        self.hello_strokes = [(hello.sample(hello.parse(d)), dur * hello.SPEED, delay * hello.SPEED)
                              for d, dur, delay in hello.STROKES]
        if kernel32.GetTickCount64() < 10 * 60 * 1000:   # the laptop was just switched on: say hello
            QTimer.singleShot(1500, lambda: self.show_activity(
                "hello", 0.4 + hello.FADE_IN + hello.WRITE + hello.HOLD, loop=False))
        if self.settings.get("deck", {}).get("on"):
            self.set_deck(True)

        self.place()
        QGuiApplication.primaryScreen().geometryChanged.connect(self.place)
        QGuiApplication.instance().screenAdded.connect(self.place)
        QGuiApplication.instance().aboutToQuit.connect(lambda: self.apply_taskbar(quitting=True))
        if self.settings.get("taskbar_hide") or self.settings.get("taskbar_autohide"):
            self.apply_taskbar()
        QGuiApplication.instance().screenRemoved.connect(lambda *_: QTimer.singleShot(500, self.place))
        self.apply_capture()
        self.apply_obs()
        self.bar = taskbar.Bar(self, foreground_is_fullscreen)
        self.bar.apply()
        self.switcher = switcher.Switcher(self.bar.icon)
        pages.URL_OPENER = self.open_url_hook
        self.switcher.enable(bool(self.settings.get("alt_tab")))
        self.yard = pets.Yard()   # pets living in the closed island
        self.yard.sync(self.settings)
        self.yard_rect = QRectF()
        self.tour_open, self.tour, self.cam = False, None, None
        self.cam_feed = camera.Feed(self.settings)
        self.cam_feed.changed.connect(lambda: self.state == "expanded_camera" and self.update())
        self.cam_flash = -10.0
        self.relay = Relay()
        self.relay.fire.connect(lambda fn: fn())
        self.fps, self.ping = gamestats.Fps(), gamestats.Ping()
        self.lyr = lyrics.Lyrics(lambda: self.relay.fire.emit(self.update))
        self.ocr_text, self.ocr_busy, self.snip = "", False, None
        self.phone = phone.Bridge()
        self.dev = devtools.Watch(lambda: self.relay.fire.emit(self.update))
        self.voice, self.voice_busy = voice.Listener(), False
        self.kb_ids, self.kb_focus, self.btn_labels, self.speech, self.kb_mode = {}, None, {}, None, False
        if FIRST_RUN and not self.settings.get("tour_done"):
            QTimer.singleShot(2500, self.show_tour)
        self.exports = {}
        self.apply_endpoint()
        self.hotkey_ids, self.hotkey_taken = {}, set()
        self.hotkey_filter = HotkeyFilter(self.on_hotkey)
        QApplication.instance().installNativeEventFilter(self.hotkey_filter)
        self.apply_hotkeys()

    # ---- window plumbing -------------------------------------------------- #
    def place(self, *_):
        g = self.target_screen().geometry()
        top = 0 if self.look == "notch" else int(self.settings.get("top_gap", TOP_MARGIN))
        pos, m, w = self.settings.get("position", "center"), int(self.settings.get("edge_margin", 24)), self.spw.x
        x = {"left": g.x() + m - (WIN_W - w) / 2,
             "right": g.x() + g.width() - m - (WIN_W + w) / 2}.get(pos, g.x() + (g.width() - WIN_W) / 2)
        self.placed_w = w
        self.move(int(x), g.y() + top)

    def set_look(self, look):
        self.look = look
        for k, act in self.look_actions.items():
            act.setChecked(k == look)
        self.settings["look"] = look
        save_settings(self.settings)
        self.place()
        self.update()

    def showEvent(self, e):
        super().showEvent(e)
        hwnd = int(self.winId())
        st = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, st | WS_EX_NOACTIVATE)

    def set_clickthrough(self, on):
        if on == self.clickthrough:
            return
        hwnd = int(self.winId())
        st = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if not st & WS_EX_LAYERED:
            return  # per-pixel transparency already passes clicks through
        new = (st | WS_EX_TRANSPARENT) if on else (st & ~WS_EX_TRANSPARENT)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new)
        self.clickthrough = on

    def build_menu(self):
        m = QMenu()
        m.setWindowFlags(m.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        m.setAttribute(Qt.WA_TranslucentBackground)
        m.setStyleSheet(f"""
            QMenu {{ background: rgba(32, 32, 34, 245); border: 1px solid rgba(255,255,255,28);
                     border-radius: 10px; padding: 5px; color: white; font-family: '{FAMILY}'; font-size: 13px; }}
            QMenu::item {{ padding: 5px 22px 5px 24px; border-radius: 6px; }}
            QMenu::item:selected {{ background: {BLUE.name()}; }}
            QMenu::separator {{ height: 1px; background: rgba(255,255,255,30); margin: 5px 8px; }}
            QMenu::indicator {{ width: 14px; left: 6px; }}
        """)
        self.look_actions, self.src_actions = {}, {}   # options now live in the Settings window
        tour_action = QAction("Take the tour", m)
        tour_action.triggered.connect(self.show_tour)
        m.addAction(tour_action)
        settings_action = QAction("Settings…", m)
        settings_action.triggered.connect(self.open_settings)
        m.addAction(settings_action)
        m.addSeparator()
        quit_action = QAction("Quit Islet", m)
        quit_action.triggered.connect(QApplication.quit)
        m.addAction(quit_action)
        for sub in m.findChildren(QMenu):  # rounded, shadow-free submenus too
            sub.setWindowFlags(sub.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
            sub.setAttribute(Qt.WA_TranslucentBackground)
        return m

    # ---- data ------------------------------------------------------------- #
    def on_media(self, info):
        if not self.music_allowed(info):   # Island → Music from
            info = None
        old = self.info
        if info and info["thumb"] and info["thumb_ver"] != self.art_ver:
            img = QImage.fromData(info["thumb"])
            if not img.isNull():
                self.art = img
                self.accent = vivid_color(img)
                self.art_cache.clear()
            self.art_ver = info["thumb_ver"]
        if info and not info["thumb"]:
            self.art, self.art_ver, self.accent = None, -1, QColor(235, 235, 235)
            self.art_cache.clear()
        if (info and old and info["playing"] and
                (info["title"], info["artist"]) != (old["title"], old["artist"])):
            self.show_activity("track", 3.0)
        if info and (not old or info["title"] != old["title"]):
            self.marquee_t0 = self.now
        if info and self.settings.get("lyrics", True):
            self.lyr.load(info["title"], info["artist"], info.get("album", ""), info.get("end") or 0)
        self.info = info
        self.update()

    def on_frame(self, img, status):
        self.video_status = status
        self.video_frame = img
        if self.state == "expanded_video":
            self.update()

    def pick_video_area(self):
        hwnd = find_main_window(MIRROR_PROCESS)
        if not hwnd or user32.IsIconic(hwnd):
            self.show_activity("notice", 3.0, force=True, text="Open Spotify first (not minimized)")
            return
        img = capture_window(hwnd)
        if img is None:
            return

        def done(rect):
            W, H = img.width(), img.height()
            region = {"right": W - rect.right(), "top": rect.top(), "w": rect.width(), "h": rect.height()}
            self.mirror.region = region
            self.settings["mirror"] = region
            save_settings(self.settings)

        self.picker = RegionPicker(img, done)
        self.picker.show()
        self.picker.raise_()
        self.picker.activateWindow()

    def reset_video_area(self):
        self.mirror.region = None
        self.settings.pop("mirror", None)
        save_settings(self.settings)

    # ---- YouTube --------------------------------------------------------- #
    def set_video_source(self, key):
        self.video_source = key
        for k, act in self.src_actions.items():
            act.setChecked(k == key)
        self.settings["video_source"] = key
        save_settings(self.settings)

    def ask_yt_key(self):
        from PySide6.QtWidgets import QInputDialog, QLineEdit
        key, ok = QInputDialog.getText(
            None, "Islet - YouTube API key",
            "Optional: music videos already work without a key. A key uses YouTube's official search instead.\n"
            "Leave empty to use the no-key search.\n\n"
            "Paste your YouTube Data API v3 key.\n\n"
            "Get one free: console.cloud.google.com → create a project → enable \"YouTube Data API v3\"\n"
            "→ Credentials → Create credentials → API key.",
            QLineEdit.Normal, self.yt_key)
        if ok:
            self.yt_key = key.strip()
            self.settings["yt_key"] = self.yt_key
            save_settings(self.settings)
            self.yt_track = None  # search again with the new key

    def set_yt_key(self, key):
        key = key.strip()
        if key != self.yt_key:
            self.yt_key = key
            self.settings["yt_key"] = key
            save_settings(self.settings)
            self.yt_track = None  # search again with the new key

    def apply_accent(self, hexcolor):
        old = pages.ACCENT
        BLUE.setNamedColor(hexcolor)
        pages.ACCENT = hexcolor
        for w in getattr(self, "page_windows", {}).values():
            w.setStyleSheet(w.styleSheet().replace(old, hexcolor))
        sw = getattr(self, "settings_window", None)
        if sw is not None:
            sw.restyle()
        if getattr(self, "menu", None) is not None:
            self.menu.setStyleSheet(self.menu.styleSheet().replace(QColor(old).name(), BLUE.name()))
        self.update()

    def set_look_option(self, key, value):
        self.settings[key] = value
        save_settings(self.settings)
        if key in ("top_gap", "position", "edge_margin", "monitor"):
            self.place()
        self.update()

    def set_font(self, name):
        global FAMILY
        self.settings["font"] = name
        save_settings(self.settings)
        FAMILY = name or self.default_family
        _FONT_CACHE.clear()
        for key in list(self.page_windows):   # pages reopen in the new font
            w = self.page_windows.pop(key)
            w.hide()
            w.deleteLater()
        if self.settings_window is not None:
            self.settings_window.restyle()
        self.update()

    def apply_taskbar(self, quitting=False):
        """Hide / auto-hide Windows' taskbar; Windows' own setting is remembered and put back."""
        hide = bool(self.settings.get("taskbar_hide") or self.settings.get("islet_taskbar")) and not quitting
        if getattr(self, "bar", None):
            self.bar.apply()
        auto = bool(self.settings.get("taskbar_autohide")) and not quitting
        if (hide or auto) and "taskbar_orig" not in self.settings:   # first change: remember how Windows had it
            self.settings["taskbar_orig"] = taskbar_state()
            save_settings(self.settings)
        if "taskbar_orig" not in self.settings:
            return
        orig = self.settings["taskbar_orig"]
        taskbar_state(1 if (hide or auto) else orig)
        for hwnd in taskbar_windows():
            user32.ShowWindow(hwnd, 0 if hide else 8)   # SW_HIDE / SW_SHOWNA
        if not (hide or auto) and not quitting:
            self.settings.pop("taskbar_orig", None)
            save_settings(self.settings)

    def target_screen(self):
        n = int(self.settings.get("monitor", 0))
        screens = QGuiApplication.screens()
        return screens[n - 1] if 0 < n <= len(screens) else QGuiApplication.primaryScreen()

    def show_tour(self):
        if self.tour is None:
            self.tour = tour.Tour(self)
        self.tour.start()

    def camera_bubble(self):
        if self.cam is None:
            self.cam = camera.Bubble(self)
        return self.cam

    def web_drawer(self):
        if getattr(self, "drawer", None) is None:
            self.drawer = webdrawer.Drawer(self, os.path.dirname(SETTINGS_PATH))
        return self.drawer

    def open_url_hook(self, url):
        """Links from the card open in the web drawer when that's turned on (pages.open_url asks here first)."""
        if self.settings.get("web_on") and self.settings.get("web_links"):
            self.web_drawer().open(url)
            return True
        return False

    def island_fill(self):
        return QColor(THEMES.get(self.settings.get("theme", "black"), THEMES["black"])[1])

    def grab_glass(self):
        """Blur the screen behind the island. The island is kept out of screen captures while glass is on,
        so the grab sees only what's under it."""
        if not self.settings.get("glass") or not self.isVisible():
            self.glass_img = None
            return
        r = self.pill_rect().adjusted(-4, -4, 4, 4)
        top_left = self.mapToGlobal(r.topLeft().toPoint())
        scr = self.screen()
        g = scr.geometry()
        shot = scr.grabWindow(0, top_left.x() - g.x(), top_left.y() - g.y(), int(r.width()), int(r.height()))
        if shot.isNull():
            self.glass_img = None
            return
        img = shot.toImage()
        for k in (10, 4):   # down and up twice: a cheap, soft blur
            small = img.scaled(max(1, img.width() // k), max(1, img.height() // k), Qt.IgnoreAspectRatio,
                               Qt.SmoothTransformation)
            img = small.scaled(int(r.width()), int(r.height()), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self.glass_img, self.glass_rect = img, r
        self.update()

    def apply_capture(self):
        """Keep the island and its pages out of screenshots and recordings (Windows 10 2004+)."""
        glass = bool(self.settings.get("glass"))   # glass needs to grab the screen without itself in it
        flag = 0x11 if self.settings.get("hide_capture") or glass else 0   # WDA_EXCLUDEFROMCAPTURE
        self.glass_timer.start() if glass else self.glass_timer.stop()
        self.glass_img = None
        for w in [self, *self.page_windows.values()]:
            user32.SetWindowDisplayAffinity(int(w.winId()), flag)

    def music_allowed(self, info):
        mode = self.settings.get("music_from", "all")
        if not info or mode == "all":
            return True
        apps = [a.strip().lower() for a in self.settings.get("music_apps", "").split(",") if a.strip()]
        hit = any(a in (info.get("app") or "").lower() for a in apps)
        return hit if mode == "only" else not hit

    def frame_ms(self):
        mode = self.settings.get("motion", "balanced")
        on_battery = bool(self.battery and self.battery.power_plugged is False)
        if mode == "saver" or (mode == "balanced" and on_battery):
            return 33
        if mode == "fluid":
            return max(4, int(1000 / max(60.0, QGuiApplication.primaryScreen().refreshRate())))
        return 16

    def set_accent(self, hexcolor):
        self.settings["accent"] = hexcolor
        save_settings(self.settings)
        self.apply_accent(hexcolor)

    def set_clip_history(self, on):
        self.settings["clip_history"] = bool(on)
        save_settings(self.settings)

    def clear_clips(self):
        self.clips.clear()
        self.refresh_page("clipboard")
        self.update()

    def fill_mode(self):
        """What the island does over fullscreen and maximized apps: line, hide or keep."""
        return self.settings.get("fill_mode") or ("line" if self.settings.get("fs_hide", True) else "keep")

    def set_visibility(self, mode):
        self.settings["visibility"] = mode
        save_settings(self.settings)

    def persist(self):
        save_settings(self.settings)

    def page_in_dock(self, key):
        return key == "home" or key not in self.settings.get("hidden_pages", [])

    def glyph_pixmap(self, key, size=32, color=None):
        """App-style icon as a pixmap (Add to dock, Settings)."""
        pm = QPixmap(size * 2, size * 2)
        pm.setDevicePixelRatio(2)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        self.draw_app_icon(p, key, QRectF(0, 0, size, size), color)
        p.end()
        return pm

    def draw_app_icon(self, p, key, r, fallback=None):
        """A rounded-square app icon: gradient body, soft top shine, glyph; a few pages get their own drawing."""
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        w = r.width()
        path = smooth_rect_path(r, w * 0.235)
        spec = APP_ICONS.get(key)
        if spec is None:
            base = QColor(fallback or "#636366")
            spec = (base.lighter(135).name(), base.darker(115).name(), "#FFFFFF")
        if key in ("notes", "calendar", "clock", "weather"):
            spec = {"notes": ("#FFFFFF", "#EDEDED", ""), "calendar": ("#FFFFFF", "#ECECEC", ""),
                    "clock": ("#3A3A3C", "#141416", ""), "weather": ("#5DB8FF", "#2A74E6", "")}[key]
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor(spec[0]))
        g.setColorAt(1, QColor(spec[1]))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 70))
        p.drawPath(path.translated(0, w * 0.03))
        p.setBrush(g)
        p.drawPath(path)
        p.setClipPath(path)
        cx, cy, u = r.center().x(), r.center().y(), w / 32
        if key == "notes":
            band = QLinearGradient(0, r.top(), 0, r.top() + 9 * u)
            band.setColorAt(0, QColor("#FFD84A"))
            band.setColorAt(1, QColor("#F5BE0B"))
            p.fillRect(QRectF(r.left(), r.top(), w, 9 * u), band)
            p.setPen(QPen(QColor(0, 0, 0, 40), 1.1 * u))
            for k in range(3):
                y = r.top() + (15 + k * 5.5) * u
                p.drawLine(QPointF(r.left() + 6 * u, y), QPointF(r.right() - 6 * u, y))
        elif key == "calendar":
            p.fillRect(QRectF(r.left(), r.top(), w, 9 * u), QColor("#FF453A"))
            p.setPen(WHITE)
            p.setFont(font(max(5, int(5.2 * u)), QFont.Bold))
            p.drawText(QRectF(r.left(), r.top(), w, 9 * u), Qt.AlignCenter,
                       QLocale().standaloneMonthName(QDate.currentDate().month(), QLocale.ShortFormat).upper())
            p.setPen(QColor(28, 28, 30))
            p.setFont(font(max(8, int(14 * u)), QFont.DemiBold))
            p.drawText(QRectF(r.left(), r.top() + 9 * u, w, w - 10 * u), Qt.AlignCenter,
                       str(QDate.currentDate().day()))
        elif key == "clock":
            face = QRectF(cx - 11.5 * u, cy - 11.5 * u, 23 * u, 23 * u)
            p.setBrush(QColor("#F7F7F7"))
            p.drawEllipse(face)
            p.setPen(QPen(QColor(28, 28, 30), 0.9 * u, Qt.SolidLine, Qt.RoundCap))
            for k in range(12):
                a = k * math.pi / 6
                p.drawLine(QPointF(cx + 9.5 * u * math.cos(a), cy + 9.5 * u * math.sin(a)),
                           QPointF(cx + 10.7 * u * math.cos(a), cy + 10.7 * u * math.sin(a)))
            t = QTime.currentTime()
            for frac, length, width in ((((t.hour() % 12) + t.minute() / 60) / 12, 5.5, 1.6),
                                        (t.minute() / 60, 8.5, 1.2)):
                a = frac * 2 * math.pi - math.pi / 2
                p.setPen(QPen(QColor(28, 28, 30), width * u, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(cx, cy), QPointF(cx + length * u * math.cos(a), cy + length * u * math.sin(a)))
            a = t.second() / 60 * 2 * math.pi - math.pi / 2
            p.setPen(QPen(QColor("#FF9F0A"), 0.7 * u, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(cx, cy), QPointF(cx + 9.5 * u * math.cos(a), cy + 9.5 * u * math.sin(a)))
        elif key == "weather":
            p.setBrush(QColor("#FFD23F"))
            p.drawEllipse(QPointF(cx + 4.5 * u, cy - 4.5 * u), 6.5 * u, 6.5 * u)
            cloud = QPainterPath()
            cloud.setFillRule(Qt.WindingFill)
            cloud.addEllipse(QPointF(cx - 4 * u, cy + 3 * u), 6 * u, 5.5 * u)
            cloud.addEllipse(QPointF(cx + 2.5 * u, cy + 1 * u), 6.5 * u, 6.5 * u)
            cloud.addRoundedRect(QRectF(cx - 10.5 * u, cy + 3 * u, 21 * u, 6 * u), 3 * u, 3 * u)
            p.setBrush(QColor(0, 0, 0, 30))
            p.drawPath(cloud.simplified().translated(0, 0.8 * u))
            p.setBrush(QColor("#FFFFFF"))
            p.drawPath(cloud.simplified())
        else:
            glyph = QColor(spec[2])
            if key == "media" and self.info and self.info["playing"]:   # the note sways to the music
                p.translate(cx, cy)
                p.rotate(9 * math.sin(self.now * 5))
                p.translate(-cx, -cy)
            if glyph == WHITE:   # a faint shadow lifts white glyphs off the colour
                self.draw_glyph(p, key, cx, cy + 0.7 * u, QColor(0, 0, 0, 60), 1.12 * u)
            self.draw_glyph(p, key, cx, cy, glyph, 1.12 * u)
        p.setClipping(False)
        shine = QLinearGradient(r.topLeft(), r.bottomLeft())
        shine.setColorAt(0, QColor(255, 255, 255, 90))
        shine.setColorAt(0.5, QColor(255, 255, 255, 0))
        p.setPen(QPen(QBrush(shine), max(0.8, 0.9 * u)))
        p.setBrush(Qt.NoBrush)
        p.drawPath(smooth_rect_path(r.adjusted(0.4, 0.4, -0.4, -0.4), w * 0.235))
        p.restore()

    def set_page_enabled(self, key, on):
        off = set(self.settings.get("hidden_pages", []))
        (off.discard if on else off.add)(key)
        self.settings["hidden_pages"] = sorted(off)
        save_settings(self.settings)
        if not on and self.page_group() == key:
            self.set_page("home")
        self.update()

    def set_glow(self, on):
        self.settings["glow"] = bool(on)
        save_settings(self.settings)

    def set_glow_mode(self, mode):
        self.settings["glow_mode"] = mode
        save_settings(self.settings)
        self.update()

    def set_shelf_remove(self, on):
        self.settings["shelf_remove_on_drag"] = bool(on)
        save_settings(self.settings)

    def open_settings(self, section=None):
        if self.settings_window is None:
            self.settings_window = SettingsWindow(self)
        if isinstance(section, str):
            self.settings_window.go_to(section)
        self.expanded = False
        self.hover_block = True
        self.settings_window.open_animated()

    def on_yt_result(self, track, ids, error):
        if ids is not None:
            self.yt_cache[track] = ids
            if len(self.yt_cache) > 300:
                for old in list(self.yt_cache)[:50]:
                    del self.yt_cache[old]
            save_settings(self.settings)
        if track != self.yt_track:
            return
        if error:
            self.yt_status = error
        elif not ids:
            self.yt_status = "notfound"
        else:
            self.yt_ids, self.yt_index, self.yt_status = ids, 0, "loading"
        self.update()

    def on_yt_status(self, status):
        if status == "ready":
            self.yt_status = "ready"
            self.yt_last_pos = None  # force a sync
        elif status.startswith("error:"):  # owner blocked embedding etc. -> try the next result
            self.yt_index += 1
            if self.yt_index >= len(self.yt_ids):
                self.yt_status = "notfound"
            else:
                self.yt_status = "loading"
        self.update()

    def yt_video_rect(self):
        L = QRectF((WIN_W - BODY["expanded_yt"][0]) / 2, HEADER_H, *BODY["expanded_yt"])
        return QRectF(L.left() + 12, L.top() + 12, YT_VIDEO_W, YT_VIDEO_H)

    def page_window_active(self):
        w = QApplication.activeWindow()
        return self.expanded and w is not None and w in self.page_windows.values()

    def refresh_page(self, key):
        w = self.page_windows.get(key)
        if w is not None and w.isVisible():
            w.refresh()

    def clip_thumb(self, item):
        img = self.clip_thumbs.get(item["path"])
        if img is None:
            img = QImage(item["path"])
            img = None if img.isNull() else img.scaled(192, 120, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            self.clip_thumbs = {item["path"]: img}   # only the newest one is shown
        return img

    def update_page_windows(self):
        """Show the focusable page window over the panel body once the panel has settled."""
        settled = (self.fade >= 1.0 and self.frame_a > 0.9 and self.opacity > 0.9 and
                   abs(self.sph.x - self.sph.target) < 1.5 and abs(self.spw.x - self.spw.target) < 1.5)
        for key in TEXT_PAGES:
            want = self.state == "expanded_" + key and settled
            w = self.page_windows.get(key)
            if want and w is None:
                if key == "clipboard":
                    w = ClipboardPage(FAMILY, self.clips)
                elif key == "notes":
                    w = NotesPage(FAMILY, self.notes)
                elif key == "clock":
                    w = ClockPage(FAMILY, self.settings, save_settings)
                elif key == "units":
                    w = UnitsPage(FAMILY, os.path.dirname(SETTINGS_PATH))
                elif key == "weather":
                    w = WeatherPage(FAMILY, self.settings, save_settings, os.path.dirname(SETTINGS_PATH))
                elif key == "calendar":
                    w = CalendarPage(FAMILY, self)
                elif key == "shelf":
                    w = ShelfPage(FAMILY, self, os.path.join(os.path.dirname(SETTINGS_PATH), "shelf_files"))
                elif key == "drop":
                    w = DropPage(FAMILY, os.path.join(os.path.expanduser("~"), "Downloads", "Islet Drop"))
                elif key == "addtools":
                    w = AddToolsPage(FAMILY, [(k, n) + DOCK_INFO.get(k, ("", "")) for k, n in DOCK],
                                     self.page_in_dock, self.set_page_enabled, self.glyph_pixmap)
                elif key == "converter":
                    w = ConverterPage(FAMILY, self.settings, save_settings)
                elif key == "analytics":
                    w = AnalyticsPage(FAMILY, self.settings, save_settings)
                elif key == "revenue":
                    w = RevenuePage(FAMILY, self.settings, save_settings)
                elif key == "aicoding":
                    w = AICodingPage(FAMILY, self.settings, save_settings)
                elif key == "deck":
                    w = DeckPage(FAMILY, self)
                elif key == "calculator":
                    w = CalcPage(FAMILY, self.settings, save_settings)
                elif key == "message":
                    w = MessagePage(FAMILY, self.settings, save_settings)
                    w.flash.connect(self.flash_message)
                    w.take_down.connect(self.take_down_message)
                else:
                    w = LinksPage(FAMILY, self.links, self.clips)
                w.close_panel.connect(lambda: self.on_button("collapse"))
                w.setWindowIcon(make_tray_icon())
                self.page_windows[key] = w
            if w is None:
                continue
            if want and not w.isVisible():
                bw, bh = BODY["expanded_" + key]
                top_left = self.mapToGlobal(QPointF((WIN_W - bw) / 2, HEADER_H).toPoint())
                w.setFixedSize(bw, bh - DOTS_H)
                w.move(top_left)
                w.refresh()
                w.show()
                w.raise_()
            elif not want and w.isVisible():
                w.hide()

    def update_video_window(self):
        in_view = self.state == "expanded_yt" and bool(self.info)
        if in_view:
            track = track_key(self.info)
            if track != self.yt_track:
                self.yt_track, self.yt_ids, self.yt_index = track, [], 0
                if track in self.yt_cache:
                    self.yt_ids = self.yt_cache[track]
                    self.yt_status = "loading" if self.yt_ids else "notfound"
                else:
                    self.yt_status = "searching"
                    self.yt_search.search(self.yt_key, track, self.info["artist"], self.info["title"])
            if self.yt_status == "loading" and self.yt_index < len(self.yt_ids):
                vid = self.yt_ids[self.yt_index]
                if self.yt_window is None:
                    self.yt_window = VideoWindow(self)
                    self.yt_window.status.connect(self.on_yt_status)
                if self.yt_window.loaded != vid:
                    self.yt_window.load(vid, self.media_position())
                    self.yt_last_pos = None

        settled = (abs(self.spw.x - SIZES["expanded_yt"][0]) < 4 and abs(self.sph.x - SIZES["expanded_yt"][1]) < 4
                   and self.fade > 0.6 and self.opacity > 0.9)
        show = in_view and settled and self.yt_status in ("loading", "ready") and self.yt_window is not None
        win = self.yt_window
        if win is None:
            return
        if not show:
            if win.isVisible():
                win.command(False)
                win.hide()
            return
        r = self.yt_video_rect()
        top_left = self.mapToGlobal(r.topLeft().toPoint())
        if win.pos() != top_left or win.width() != int(r.width()):
            win.setGeometry(top_left.x(), top_left.y(), int(r.width()), int(r.height()))
        if not win.isVisible():
            win.show()
            win.raise_()
            self.yt_last_pos = None
        # keep the muted video roughly in step with the song (seek only when the song jumps)
        if self.now - self.yt_last_sync > 0.5:
            pos = self.media_position()
            expected = None if self.yt_last_pos is None else self.yt_last_pos + (
                (self.now - self.yt_last_sync) if self.info["playing"] else 0)
            jumped = expected is None or abs(pos - expected) > 3
            win.command(self.info["playing"], pos if jumped else None)
            self.yt_last_pos, self.yt_last_sync = pos, self.now

    def set_prefer_video(self, value):
        self.prefer_video = value
        self.settings["prefer_video"] = value
        save_settings(self.settings)

    def on_brightness(self, value):
        first = self.brightness is None
        self.brightness = value
        if not first:
            self.show_activity("brightness", 1.6)

    def on_privacy(self, priv):
        old = self.privacy
        self.privacy = priv
        new_cam = [a for a in priv["webcam"] if a not in old["webcam"]]
        new_mic = [a for a in priv["microphone"] if a not in old["microphone"]]
        if new_cam:
            self.show_activity("camera", 3.0, app=new_cam[0])
        elif new_mic:
            self.show_activity("mic", 3.0, app=new_mic[0])

    def on_wifi(self, ssid):
        old, self.ssid = self.ssid, ssid
        if old == "?":
            return
        self.show_activity("wifi", 2.6, ssid=ssid, was=old)

    def on_clipboard(self):
        if time.time() - self.started_at < 2:
            return
        md = QApplication.clipboard().mimeData()
        if md is None:
            return
        fmts = " ".join(md.formats())
        private = any(k in fmts for k in ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore"))
        # CanIncludeInClipboardHistory is a DWORD: 0 = keep out of history (password managers), 1 = allowed
        for f in md.formats():
            if "CanIncludeInClipboardHistory" in f and bytes(md.data(f))[:1] in (b"", b"\x00"):
                private = True
        if md.hasImage():
            img = QApplication.clipboard().image()
            if not private and self.settings.get("clip_history", True):
                self.clips.add_image(img)
                self.refresh_page("clipboard")
            self.show_activity("clip", 2.4, image=None if img.isNull() else img, text=None)
        elif md.hasText():
            if not private and self.settings.get("clip_history", True):
                self.clips.add_text(md.text())
                self.refresh_page("clipboard")
                self.refresh_page("links")
            text = " ".join(md.text().split())
            if not text:
                return
            if private or not self.notify_on("clip_text"):
                text = ""
            self.show_activity("clip", 2.0, image=None, text=text)

    def notify_on(self, group):
        return bool(self.notify.get(group, True))

    def set_notify(self, group, on):
        self.notify[group] = bool(on)
        save_settings(self.settings)

    def a11y_values(self):
        """(text scale, high contrast, reduce motion) after resolving 'Same as Windows'."""
        cfg = self.settings.get("a11y", {})
        text = cfg.get("text", "system")
        if text == "system":
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Accessibility") as k:
                    text = winreg.QueryValueEx(k, "TextScaleFactor")[0]
            except OSError:
                text = 100
        hc = HIGHCONTRAST()
        hc.cbSize = ctypes.sizeof(hc)
        win_contrast = bool(user32.SystemParametersInfoW(0x42, hc.cbSize, ctypes.byref(hc), 0) and hc.dwFlags & 1)
        anim = wintypes.BOOL(True)
        user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(anim), 0)   # SPI_GETCLIENTAREAANIMATION
        pick = lambda key, win: win if cfg.get(key, "system") == "system" else cfg.get(key) == "on"
        return (int(text) / 100, pick("contrast", win_contrast), pick("motion", not anim.value),
                self.settings.get("anim_speed", "normal"))

    def apply_a11y(self):
        values = self.a11y_values()
        if values == getattr(self, "a11y_now", None):
            return
        self.a11y_now = values
        pages.TEXT_SCALE, pages.CONTRAST, self.reduce_motion, speed = values
        GRAY.setAlpha(225 if pages.CONTRAST else 150)   # every island drawing shares this colour
        f = {"relaxed": 0.55, "quick": 1.8}.get(speed, 1.0)   # stiffer spring = faster; damping keeps the bounce
        for spring, k, d in ((self.spw, 230, 22), (self.sph, 300, 28)):
            spring.k = k * f
            spring.d = 2 * math.sqrt(k * f) + 2 if self.reduce_motion else d * math.sqrt(f)
        for key in list(self.page_windows):   # pages pick up the new text next time they open
            w = self.page_windows.pop(key)
            w.hide()
            w.deleteLater()
        if self.settings_window is not None:
            self.settings_window.restyle()
        self.update()

    def show_activity(self, kind, duration, force=False, **data):
        if self.settings.get("a11y", {}).get("longer") and kind not in ("volume", "brightness", "hello"):
            duration *= 2
        group = KIND_GROUP.get(kind)
        if group and not self.notify_on(group):
            return
        if self.expanded and not force:
            return
        if force:
            self.expanded = False
            self.hover_block = True
        same_kind = self.activity is not None and self.activity["kind"] == kind
        was_showing = self.state == "activity"
        self.activity = {"kind": kind, "until": self.now + duration, **data}
        self.say(self.activity_speech(kind, data))
        if not same_kind:  # lively entrance: a springy bounce plus a light shimmer
            self.activity_t0 = self.now
            if not self.reduce_motion:
                self.sph.v += 150
                self.spw.v += 220
            if was_showing:
                self.fade = 0.0
        self.update()

    # ---- calendar --------------------------------------------------------- #
    def on_calendar(self, events, status):
        self.ical_events, self.cal_status = events, status
        self.merge_events()
        if self.settings_window is not None:
            self.settings_window.update_calendar_status()

    def merge_events(self):
        self.events = sorted(self.ical_events + self.settings.get("local_events", []),
                             key=lambda e: (e["start"], e["title"]))
        self.refresh_page("calendar")
        self.update()

    def add_local_event(self, event):
        self.settings.setdefault("local_events", []).append(event)
        save_settings(self.settings)
        self.merge_events()

    def delete_local_event(self, uid):
        self.settings["local_events"] = [e for e in self.settings.get("local_events", []) if e["uid"] != uid]
        save_settings(self.settings)
        self.merge_events()

    def set_calendar_urls(self, urls):
        urls = [u.strip() for u in urls if u.strip()]
        self.settings["calendar_urls"] = urls
        save_settings(self.settings)
        self.cal_status = "Syncing…" if urls else ""
        self.calendar.set_urls(urls)

    def upcoming_events(self, limit=3):
        now = time.time()
        timed = [e for e in self.events if not e["all_day"] and e["end"] > now]
        all_day = [e for e in self.events if e["all_day"] and e["start"] <= now < e["end"]]
        return (all_day[:1] + timed)[:limit]

    def check_meetings(self):
        now = time.time()
        for e in self.events:
            if e["all_day"]:
                continue
            until = e["start"] - now
            if 0 < until <= 600 and (e["uid"], "soon") not in self.cal_alerted and until > 60:
                self.cal_alerted.add((e["uid"], "soon"))
                self.show_activity("meeting_soon", 6.0, event=e)
            elif -90 <= until <= 60 and (e["uid"], "now") not in self.cal_alerted:
                self.cal_alerted.add((e["uid"], "now"))
                self.cal_alerted.add((e["uid"], "soon"))
                if self.notify_on("cal_now"):
                    self.show_activity("meeting_now", 45.0, force=True, event=e)
                    winsound.PlaySound("SystemAsterisk", winsound.SND_ALIAS | winsound.SND_ASYNC)

    @staticmethod
    def event_when(e):
        """'Now', 'in 12 min', 'in 2 h', or a clock time / 'Tomorrow 9:00'."""
        now = time.time()
        if e["all_day"]:
            return "All day"
        if e["start"] <= now < e["end"]:
            return "Now"
        mins = int((e["start"] - now) // 60) + 1
        if mins < 60:
            return f"in {mins} min"
        if mins < 180:
            return f"in {mins // 60} h {mins % 60:02d} m" if mins % 60 else f"in {mins // 60} h"
        start = QDate.fromString(time.strftime("%Y-%m-%d", time.localtime(e["start"])), "yyyy-MM-dd")
        clock = QLocale.system().toString(QTime.fromString(time.strftime("%H:%M", time.localtime(e["start"])), "HH:mm"),
                                          QLocale.ShortFormat)
        if start == QDate.currentDate():
            return clock
        if start == QDate.currentDate().addDays(1):
            return f"Tomorrow {clock}"
        return f"{start.toString('ddd')} {clock}"

    @staticmethod
    def event_span(e):
        if e["all_day"]:
            return "All day"
        fmt = lambda ts: QLocale.system().toString(  # noqa: E731
            QTime.fromString(time.strftime("%H:%M", time.localtime(ts)), "HH:mm"), QLocale.ShortFormat)
        return f"{fmt(e['start'])} – {fmt(e['end'])}"

    def draw_calendar_icon(self, p, cx, cy, size=22):
        """Little calendar page: red header strip + today's date."""
        r = QRectF(cx - size / 2, cy - size / 2, size, size)
        p.setPen(Qt.NoPen)
        p.setBrush(WHITE)
        p.drawPath(smooth_rect_path(r, size * 0.24))
        p.save()
        p.setClipPath(smooth_rect_path(r, size * 0.24))
        p.fillRect(QRectF(r.left(), r.top(), r.width(), size * 0.3), RED)
        p.restore()
        p.setPen(QColor(20, 20, 20))
        p.setFont(font(int(size * 0.5), QFont.DemiBold))
        p.drawText(QRectF(r.left(), r.top() + size * 0.26, r.width(), r.height() * 0.74), Qt.AlignCenter,
                   str(QDate.currentDate().day()))

    def join_button(self, p, rect, link):
        hov = self.hovered(rect)
        p.setPen(Qt.NoPen)
        p.setBrush(accent() if not hov else accent().lighter(125))
        p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        self.text(p, rect, "Join", 12, WHITE, QFont.DemiBold, Qt.AlignCenter)
        self.buttons.insert(0, (rect, "join:" + link))

    # ---- bluetooth -------------------------------------------------------- #
    def on_bluetooth(self, devs):
        old, self.bt = self.bt, devs
        if old is None:
            bt_log("start: " + ", ".join(f"{d['name']}={'on' if d['connected'] else 'off'}" for d in devs.values()))
            return  # first scan is just the baseline
        for key, d in devs.items():
            before = old.get(key)
            if d["connected"] and not (before and before["connected"]):
                why = ("skipped: island open" if self.expanded else
                       "skipped: headphone pop-ups turned off" if not self.notify_on(KIND_GROUP.get("earbuds")) else "card shown")
                bt_log(f"connected {d['name']} (battery {d['battery']}): {why}")
                self.show_activity("earbuds", 5.0, name=d["name"], battery=d["battery"], connected=True,
                                   model=podview.kind_for(d["name"]))
            elif not d["connected"] and before and before["connected"]:
                bt_log(f"disconnected {d['name']}")
                self.show_activity("earbuds", 2.4, name=d["name"], battery=None, connected=False)
            elif (d["connected"] and d["battery"] is not None and before and before.get("battery") is not None
                  and d["battery"] <= 20 < before["battery"]):
                self.show_activity("earbuds", 4.0, name=d["name"], battery=d["battery"], connected=True, low=True)

    # ---- file shelf ------------------------------------------------------- #
    def save_shelf(self):
        self.settings["shelves"] = self.shelves
        self.settings["shelf_current"] = self.shelf_index
        self.settings.pop("shelf", None)
        save_settings(self.settings)

    def select_shelf(self, index):
        self.shelf_index = index
        self.shelf = self.shelves[index]["items"]
        self.save_shelf()
        self.update()

    def add_to_shelf(self, paths):
        added = 0
        for path in paths:
            path = os.path.normpath(path)
            if os.path.exists(path) and path not in self.shelf:
                self.shelf.append(path)
                added += 1
        if added:
            self.save_shelf()
        return added

    def remove_from_shelf(self, path):
        if path in self.shelf:
            self.shelf.remove(path)
            self.shelf_icons.pop(path, None)
            self.save_shelf()

    def clear_shelf(self):
        self.shelf.clear()
        self.refresh_page("shelf")
        self.shelf_icons.clear()
        self.save_shelf()
        self.update()

    def shelf_icon(self, path, size):
        key = (path, size)
        pm = self.shelf_icons.get(key)
        if pm is None:
            import shelf
            dpr = self.devicePixelRatioF()
            pm = QPixmap.fromImage(shelf.file_tile(path, int(size * dpr)))   # drawn by type (shelf.py)
            pm.setDevicePixelRatio(dpr)
            self.shelf_icons[key] = pm
        return pm

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.drag_hover = True
            self.expanded = True
            self.set_page("shelf")
            self.leave_since = None

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.leave_since = None

    def dragLeaveEvent(self, e):
        self.drag_hover = False

    def dropEvent(self, e):
        self.drag_hover = False
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if self.add_to_shelf(paths):
            e.acceptProposedAction()
            self.shelf_scroll = max(0, len(self.shelf) - 5)
            self.refresh_page("shelf")
        self.update()

    def start_shelf_drag(self, index):
        if not (0 <= index < len(self.shelf)):
            return
        from PySide6.QtCore import QMimeData, QUrl
        from PySide6.QtGui import QDrag
        path = self.shelf[index]
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(path)])
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(self.shelf_icon(path, 48))
        result = drag.exec(Qt.CopyAction | Qt.MoveAction, Qt.CopyAction)
        if not os.path.exists(path) or (result != Qt.IgnoreAction and self.settings.get("shelf_remove_on_drag")):
            self.remove_from_shelf(path)
        self.update()

    def media_position(self):
        i = self.info
        pos = i["pos"] + ((time.time() - i["updated"]) if i["playing"] else 0)
        return min(pos, i["end"]) if i["end"] else pos

    def poll_volume(self):
        v = self.volume.read()
        if v is None:
            return
        level, muted = v
        if self.vol_level is not None and (abs(level - self.vol_level) > 0.004 or muted != self.vol_muted):
            self.vol_changed_at = self.now
            self.show_activity("volume", 1.6)
        self.vol_level, self.vol_muted = level, muted

    # ---- timer / stopwatch ----------------------------------------------- #
    def timer_left(self):
        return max(0.0, self.timer_end - time.time()) if self.timer_end else 0.0

    def stopwatch_elapsed(self):
        return self.stopwatch_acc + (time.time() - self.stopwatch_start if self.stopwatch_start else 0.0)

    def start_timer(self, seconds, kind, total=None):
        self.timer_kind, self.timer_paused = kind, None
        self.timer_total = float(total or seconds)
        self.timer_end = time.time() + seconds

    def pause_timer(self):
        if self.timer_end:
            self.timer_paused, self.timer_end = self.timer_left(), None
        elif self.timer_paused:
            self.start_timer(self.timer_paused, self.timer_kind, self.timer_total)

    def reset_timer(self):
        self.timer_end = self.timer_paused = None

    def toggle_timer(self):   # Home card: start / stop a countdown
        if self.timer_end:
            self.reset_timer()
        else:
            self.start_timer(self.timer_minutes * 60, "countdown")

    def toggle_stopwatch(self):   # Home card: start / stop (and show the total)
        if self.stopwatch_start:
            total = self.stopwatch_elapsed()
            self.stopwatch_start, self.stopwatch_acc, self.laps = None, 0.0, []
            self.show_activity("stopwatch", 4.0, force=True, total=total)
        else:
            self.stopwatch_start = time.time()

    # pomodoro: focus -> short break ... after the last round a long break, then round 1 again
    def pomo_length(self, phase=None):
        return self.tcfg[phase or self.pomo["phase"]] * 60

    def pomo_next(self, finished):
        ph = self.pomo
        if ph["phase"] == "focus":
            if finished:
                today = time.strftime("%Y-%m-%d")
                done = self.tcfg.get("done", {})
                self.tcfg["done"] = {"date": today, "count": (done.get("count", 0) if done.get("date") == today else 0) + 1}
            ph["phase"] = "long" if ph["round"] >= self.tcfg["cycles"] else "short"
        else:
            ph["round"] = 1 if ph["phase"] == "long" else ph["round"] + 1
            ph["phase"] = "focus"
        running = bool(self.timer_end and self.timer_kind == "pomo")
        if (finished and self.tcfg.get("auto", True)) or (not finished and running):
            self.start_timer(self.pomo_length(), "pomo")
        else:
            self.timer_end, self.timer_kind = None, "pomo"
            self.timer_paused = self.timer_total = float(self.pomo_length())
        if finished:
            label = "Focus done · take a break" if ph["phase"] != "focus" else "Break over · time to focus"
            self.show_activity("timer_done", 6.0, force=True, label=label)
            winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC)
        save_settings(self.settings)

    def pomo_done_today(self):
        d = self.tcfg.get("done", {})
        return d.get("count", 0) if d.get("date") == time.strftime("%Y-%m-%d") else 0

    def water_today(self):
        return self.water["log"].get(time.strftime("%Y-%m-%d"), 0)

    def add_water(self, n):
        log = self.water["log"]
        today = time.strftime("%Y-%m-%d")
        log[today] = max(0, log.get(today, 0) + n)
        for day in sorted(log)[:-14]:   # keep two weeks
            del log[day]
        save_settings(self.settings)

    # ---- loop ------------------------------------------------------------- #
    # ---- pages ----------------------------------------------------------- #
    def pages(self):
        off = set(self.settings.get("hidden_pages", []))
        return [k for k, _ in DOCK if (k != "media" or self.info) and (k == "home" or k not in off)]

    def page_group(self):
        p = "media" if self.page == "video" else self.page
        if p == "media" and not self.info:
            p = "home"
        return p

    def set_page(self, page):
        pages = self.pages()
        old = self.page_group()
        if page in pages and old in pages and page != old:
            self.slide_dir = 1 if pages.index(page) > pages.index(old) else -1
        self.page = page

    def step_page(self, direction):
        pages = self.pages()
        cur = self.page_group()
        i = pages.index(cur) if cur in pages else 0
        j = max(0, min(len(pages) - 1, i + direction))
        if j != i:
            target = pages[j]
            if target == "media" and self.prefer_video:
                target = "video"
            self.set_page(target)

    def target_state(self):
        if not self.expanded:
            self.dock_editing = False
        if self.expanded:
            if self.info and self.page == "video":
                if self.video_source == "youtube":
                    return "expanded_yt"
                if is_spotify(self.info):
                    return "expanded_video"
            if self.info and self.page == "media" and self.settings.get("music_card", "compact") == "compact":
                return "expanded_mini"
            if self.info and self.page in ("media", "video"):
                return "expanded_media"
            if self.page in ("system", "timers", "screentime", "camera", "ocr", "phone", "dev"):
                return "expanded_" + self.page
            if self.page in TEXT_PAGES:
                return "expanded_" + self.page
            return "expanded_home"
        if self.activity and self.now < self.activity["until"]:
            return "activity"
        self.activity = None
        if self.call_start:
            return "compact_call"
        if self.obs.rec_since or self.obs.live_since:
            return "compact_obs"
        if getattr(self, "squeeze", False):   # an app fills the screen: just the thin line
            return "compact"
        if getattr(self, "strip_on", False):
            return "compact_strip"
        if self.info and self.info["playing"]:
            return "compact_media"          # a running timer then shows in the split bubble
        if self.timer_end or self.stopwatch_start:
            return "compact_live"
        return "compact"

    def bubble_wanted(self):
        return self.state == "compact_media" and bool(self.timer_end or self.stopwatch_start)

    def bubble_geom(self, r):
        """Center x, center y and radius of the split-off bubble next to the pill."""
        b = max(0.0, self.bubble.x)
        radius = 17 * min(1.0, b)
        cx = r.right() + (7 + radius) * b - (1 - min(1.0, b)) * 10
        return cx, min(r.height(), 36) / 2, radius

    def pill_rect(self):
        w, h = self.spw.x, self.sph.x
        return QRectF((WIN_W - w) / 2, 0, w, h)

    def corner(self):
        return self.settings.get("corners", 100) / 100

    def pill_path(self, r):
        if self.look == "notch":
            radius = max(10.0, min(r.height() * 0.38, 30.0))
            return notch_path(r, max(2.0, radius * self.corner()))
        return smooth_rect_path(r, max(2.0, min(r.height() / 2, 36) * self.corner()))

    def update_hover(self):
        local = QPointF(self.mapFromGlobal(QCursor.pos()))
        self.cursor_local = local
        r = self.pill_rect().adjusted(-6, -TOP_MARGIN - 2, 6, 6)
        if self.bubble.x > 0.5:  # the bubble counts as part of the island
            bx, _, br = self.bubble_geom(self.pill_rect())
            r.setRight(max(r.right(), bx + br + 4))
        inside = self.opacity_target > 0 and r.contains(local)
        if inside:
            self.leave_since = None
            if self.hover_since is None:
                self.hover_since = self.now
                # arriving with the mouse button held = dragging something in -> open the shelf right away
                self.enter_with_button = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
                if self.enter_with_button and not self.expanded:
                    self.expanded = True
                    self.slide_dir = 0
                    self.page = "shelf"
            on_mute = any(n == "call_mute" and r.contains(self.cursor_local) for r, n in self.buttons)
            if not self.expanded and not self.hover_block and not on_mute and \
                    self.now - self.hover_since > self.settings.get("open_delay", 180) / 1000:
                self.expanded = True
                self.slide_dir = 0
        elif self.page_window_active():   # typing in Notes / Links: stay open until you click elsewhere
            self.leave_since = None
        else:
            self.hover_since = None
            self.hover_block = False
            if self.expanded:
                if self.leave_since is None:
                    self.leave_since = self.now
                elif self.now - self.leave_since > 0.35 and not self.menu.isVisible() and not self.scrubbing \
                        and not self.vol_drag and not self.tour_open and not self.kb_mode:
                    # the tour holds the island open, and so does keyboard mode (the mouse is usually elsewhere)
                    self.expanded = False
                    self.leave_since = None
                    self.drag_hover = False
                    self.slide_dir = 0
                    self.page = "video" if self.prefer_video else "media"
        self.inside = inside
        self.set_clickthrough(not inside)

    def tick(self):
        t = self.clock.elapsed() / 1000.0
        dt = min(t - self.now, 0.05)
        self.now = t
        if self.kb_mode and not self.expanded:   # closed some other way: give the keys back
            self.kb_stop()

        self.update_hover()
        caps = caps_lock_on()
        if caps != self.caps:
            self.caps = caps
            self.show_activity("caps", 1.6)
        if t - self.vol_poll_at > 0.12:
            self.vol_poll_at = t
            self.poll_volume()
        if self.timer_end and time.time() >= self.timer_end:
            self.timer_end = None
            if self.timer_kind == "pomo":
                self.pomo_next(finished=True)
            else:
                self.show_activity("timer_done", 6.0, force=True)
                winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC)

        if self.expanded and not self.state.startswith("expanded") and self.settings.get("open_on") == "music":
            self.page = "media" if self.info and self.info["playing"] else "home"
        state = self.target_state()
        if state != self.state:
            if not (state.startswith("expanded") and self.state.startswith("expanded")):
                self.slide_dir = 0   # slide only between pages, not when opening / closing
                if state.startswith("expanded"):
                    self.dock_open_at = t   # dock icons pop in one after another
            self.prev_state = self.state
            self.state = state
            self.fade = 0.0
            self.spw.target, self.sph.target = self.size_of(state)
        if self.state == "activity" and self.activity:   # one pop-up can replace another without a state change
            self.spw.target, self.sph.target = self.size_of("activity")
        if self.state == "activity" and self.activity and self.activity["kind"] == "message":
            self.spw.target = self.activity["w"]
        if self.activity and self.activity["kind"] == "hello":
            if self.activity["loop"] and idle_seconds() < 1:   # back at the laptop: put it away
                self.activity = None
            elif self.state == "activity":
                self.spw.target, self.sph.target = 320, 112
        if self.state == "compact":   # Minimal: a thin handle until you hover
            self.spw.target, self.sph.target = (110, 7) if self.settings.get("visibility") == "minimal" or getattr(self, "squeeze", False)                 else SIZES["compact"]
            if self.yard.sprites and self.sph.target > 7:
                self.spw.target += self.yard.width()
                self.yard.step(dt, self.yard_rect)
        if self.settings.get("position", "center") != "center" and abs(self.spw.x - self.placed_w) > 1:
            self.place()
        if self.state == "compact_media" and self.settings.get("pill_title") and self.info:
            self.spw.target = SIZES["compact_media"][0] + 150   # room for the song title
        if self.state == "compact_strip":
            self.spw.target = self.size_of("compact_strip")[0]
        if self.state in ("expanded_media", "expanded_mini"):   # lyrics can arrive after the card opened
            self.sph.target = self.size_of(self.state)[1]
        self.mirror.active = self.state == "expanded_video"
        self.update_video_window()
        self.update_page_windows()

        # organic visualizer: each bar eases toward a new random height a few times a second
        playing = bool(self.info and self.info["playing"])
        if t >= self.bar_next:
            import random
            self.bar_next = t + random.uniform(0.09, 0.16)
            self.bar_tg = [random.uniform(0.28, 1.0) if playing else 0.18 for _ in self.bar_tg]
        ease = min(1.0, dt * 14)
        self.bar_lv = [lv + (tg - lv) * ease for lv, tg in zip(self.bar_lv, self.bar_tg)]

        # album glow eases in while music plays (and the setting is on)
        needs_art = self.settings.get("glow_mode", "rgb") != "rgb"
        glow_on = (self.settings.get("glow", True) and playing and (self.art is not None or not needs_art) and
                   self.state in ("compact_media", "expanded_media", "expanded_yt", "expanded_video", "activity"))
        self.glow += ((1.0 if glow_on else 0.0) - self.glow) * min(1.0, dt * 4)
        # progress bar thickens while hovered or dragged
        hovering_bar = self.scrubbing or bool(self.progress_hit and self.progress_hit[0].contains(self.cursor_local))
        self.scrub_h += ((1.0 if hovering_bar else 0.0) - self.scrub_h) * min(1.0, dt * 14)

        self.bubble.target = 1.0 if self.bubble_wanted() else 0.0
        moving = self.spw.step(dt) | self.sph.step(dt) | self.bubble.step(dt)
        fading = self.fade < 1.0
        self.fade = min(1.0, self.fade + dt / 0.3)
        frame_t = 1.0 if self.state in BODY and self.fade > 0.25 else 0.0
        self.frame_a += (frame_t - self.frame_a) * min(1.0, dt * (12 if frame_t else 20))
        fading_win = abs(self.opacity - self.opacity_target) > 0.01
        self.opacity += (self.opacity_target - self.opacity) * min(1.0, dt * 10)
        live = bool(self.info and self.info["playing"] and self.state != "compact")
        live = live or bool(self.timer_end or self.stopwatch_start) or self.state.startswith("expanded")
        live = live or self.now - self.activity_t0 < 1.0 or self.glow > 0.02
        live = live or bool(self.state == "compact" and self.yard.sprites)
        self.cam_feed.hold("page", self.state == "expanded_camera")   # the webcam runs only while it's shown

        if moving or fading or fading_win:
            self.update()
        elif live and t - self.last_paint > 1 / 30:
            self.update()

    # ---- Downloads and Claude Code live activities ------------------------- #
    def watch_downloads(self):
        from PySide6.QtCore import QFileSystemWatcher
        self.dl_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        try:
            self.dl_known = set(os.listdir(self.dl_dir))
        except OSError:
            self.dl_known = set()
            return
        self.dl_watch = QFileSystemWatcher([self.dl_dir], self)
        # wait a moment: browsers rename the finished file and antivirus may still hold it
        self.dl_watch.directoryChanged.connect(lambda _: QTimer.singleShot(1500, self.check_downloads))

    def check_downloads(self):
        try:
            names = set(os.listdir(self.dl_dir))
        except OSError:
            return
        new, self.dl_known = names - self.dl_known, names
        for name in sorted(new):
            low = name.lower()
            if low.startswith((".", "~$")) or low.endswith((".crdownload", ".part", ".partial", ".tmp", ".download",
                                                             ".opdownload")):
                continue
            path = os.path.join(self.dl_dir, name)
            if os.path.isfile(path):
                self.show_activity("download", 5.0, name=name, size=os.path.getsize(path), path=path)

    def poll_exports(self):
        """Once a second: a file growing in an export folder shows in the pill; a readout when it stops growing."""
        now = time.time()
        for folder in [d.strip() for d in self.settings.get("export_dirs", "").split(";") if d.strip()]:
            try:
                entries = [e for e in os.scandir(folder) if e.is_file()]
            except OSError:
                continue
            for e in entries:
                st = e.stat()
                job = self.exports.get(e.path)
                if job is None:
                    if now - st.st_mtime < 5:   # only files being written now, not what was there before
                        self.exports[e.path] = {"size": st.st_size, "start": now, "first": st.st_size, "still": now}
                    continue
                if st.st_size != job["size"]:
                    job["size"], job["still"] = st.st_size, now
                    secs = max(1.0, now - job["start"])
                    self.show_activity("export", 2.5, name=e.name, size=st.st_size,
                                       speed=(st.st_size - job["first"]) / secs, secs=secs)
        for path, job in list(self.exports.items()):
            if now - job["still"] >= 4:   # stopped growing: the render is done
                del self.exports[path]
                if job["size"] != job["first"] and os.path.exists(path):
                    self.show_activity("download", 6.0, name=os.path.basename(path), size=job["size"], path=path,
                                       where="Export done")

    def hotkey(self, action):
        return self.settings.get("hotkeys", {}).get(action, HOTKEYS[action][1])

    def apply_hotkeys(self):
        hwnd = int(self.winId())
        for n in self.hotkey_ids:
            user32.UnregisterHotKey(wintypes.HWND(hwnd), n)
        self.hotkey_ids, self.hotkey_taken = {}, set()
        for n, action in enumerate(HOTKEYS, 1):
            if action == "web" and not self.settings.get("web_on"):
                continue   # don't hold the key while the drawer is off
            vk = hotkey_vk(self.hotkey(action))
            if vk is None:
                continue
            if user32.RegisterHotKey(wintypes.HWND(hwnd), n, vk[0], vk[1]):
                self.hotkey_ids[n] = action
            else:
                self.hotkey_taken.add(action)   # another app owns it: skipped

    def on_hotkey(self, n):
        self.run_hotkey(self.hotkey_ids.get(n) or self.kb_ids.get(n))

    def run_hotkey(self, action):
        if action == "voice":
            self.listen_voice()
        elif action == "island":
            self.expanded = not self.expanded
            self.slide_dir = 0
            self.kb_start() if self.expanded else self.kb_stop()
        elif action and action.startswith("kb_"):
            self.kb_key(action[3:])
        elif action == "play":
            self.media.command("toggle")
        elif action == "timer":
            self.toggle_timer()
        elif action == "hide":
            self.setVisible(not self.isVisible())
        elif action == "web":
            self.web_drawer().toggle()
        elif action == "camera":
            self.camera_bubble().toggle()
        elif action == "ocr":
            self.start_ocr()
        elif action == "mic":
            r = self.mic.read()
            if r is not None:
                self.mic.set_mute(not r[1])
                self.poll_call()
        elif action in ("obs_rec", "obs_live"):
            self.obs.request("ToggleRecord" if action == "obs_rec" else "ToggleStream")
        self.update()

    # ---- screen reader (Narrator) ------------------------------------------- #
    def say(self, text, urgent=False):
        """Speak text while Narrator (or another screen reader) is on; silent otherwise.
        Narrator ignores announcements from windows that aren't in front, and the island never takes the front,
        so Islet speaks with Windows' own voice. urgent cuts off whatever it was still saying."""
        if not text or not screen_reader_on():
            return
        try:
            if self.speech is None:
                import comtypes.client
                self.speech = comtypes.client.CreateObject("SAPI.SpVoice", dynamic=True)   # no generated code: works when packaged
            self.speech.Speak(text, 1 | (2 if urgent else 0))   # async, and purge the queue when urgent
            a11y_log("spoke: " + text)
        except Exception as exc:
            a11y_log(f"could not speak ({type(exc).__name__}: {exc}): {text}")
            self.speech = None

    def activity_speech(self, kind, d):
        """One sentence for a pop-up, as a person would say it."""
        if kind == "notice":
            return d.get("text", "")
        if kind == "earbuds":
            if not d.get("connected"):
                return f"{d.get('name', 'Headphones')} disconnected"
            batt = f", battery {d['battery']} percent" if d.get("battery") is not None else ""
            return f"{d.get('name', 'Headphones')} {'battery low' if d.get('low') else 'connected'}{batt}"
        if kind == "track" and self.info:
            return f"Now playing {self.info.get('title', '')}" + (f" by {self.info['artist']}"
                                                                   if self.info.get("artist") else "")
        if kind == "volume" and self.vol_level is not None:
            return "Muted" if self.vol_muted else f"Volume {round(self.vol_level * 100)} percent"
        if kind == "brightness" and self.brightness is not None:
            return f"Brightness {self.brightness} percent"
        if kind == "phone":
            return f"{d.get('app', 'Phone')}: {d.get('title', '')}"
        if kind == "timer_done":
            return f"{d.get('label') or 'Timer'} done"
        if kind in ("meeting_soon", "meeting_now"):
            e = d.get("event")
            title = getattr(e, "title", None) or (e.get("title") if isinstance(e, dict) else "") or "Meeting"
            return f"{title} {'starting now' if kind == 'meeting_now' else 'starts soon'}"
        if kind in ("download", "export"):
            return f"{d.get('name', 'File')} {'downloaded' if kind == 'download' else 'exported'}"
        if kind == "micmute":
            return "Microphone muted" if d.get("muted") else "Microphone on"
        if kind in ("mic", "camera"):
            return f"{d.get('app', 'An app')} is using the {'microphone' if kind == 'mic' else 'camera'}"
        if kind == "wifi":
            return f"Connected to {d['ssid']}" if d.get("ssid") else "Wi-Fi disconnected"
        if kind == "clip":
            return "Copied to clipboard"
        if kind == "caps":
            return "Caps Lock " + ("on" if caps_lock_on() else "off")
        if kind == "low":
            return "Battery low"
        if kind == "agent":
            return f"{d.get('agent', 'Agent')} {d.get('state', '')}".strip()
        return ""

    def button_label(self, name):
        if name in self.btn_labels:
            return self.btn_labels[name]
        if name in BUTTON_LABELS:
            return BUTTON_LABELS[name]
        key, _, arg = name.partition(":")
        pages = dict(DOCK)
        if key == "page" and arg in pages:
            return pages[arg] + " page"
        if key == "dev_kill":
            return "Stop this server"
        if key == "dev_open":
            return f"Open localhost {arg} in the browser"
        if key == "dev_copy":
            row = next((r for r in self.dev.graph if r["hash"] == arg), None)
            return f"Commit {row['subject']}, by {row['author']}, {pages.ago(row['time'])}. Press Enter to copy its hash" \
                if row else "Copy commit hash"
        return name.replace("_", " ").replace(":", " ")

    KB_KEYS = {"tab": (0, 0x09), "back": (4, 0x09), "enter": (0, 0x0D), "space": (0, 0x20), "esc": (0, 0x1B),
               "page_next": (2, 0x09), "page_prev": (6, 0x09)}   # (modifiers: 2 Ctrl, 4 Shift, 6 both), key

    def kb_start(self):
        """Keyboard mode while the island is open from its hotkey: Tab moves between buttons, Enter presses,
        Ctrl+Tab changes page, Esc closes. The keys are only held while the island is open."""
        hwnd = wintypes.HWND(int(self.winId()))
        self.kb_mode = True
        if not self.kb_ids:
            for n, (key, (mods, vk)) in enumerate(self.KB_KEYS.items(), 200):
                if user32.RegisterHotKey(hwnd, n, mods, vk):
                    self.kb_ids[n] = "kb_" + key
            a11y_log(f"keyboard mode on, screen reader {'on' if screen_reader_on() else 'NOT detected'}, keys held: "
                     + ", ".join(a[3:] for a in self.kb_ids.values()))
        self.kb_focus = None
        self.say(f"Islet open, {self.page_name()} page. Tab moves between buttons, Enter presses, "
                 "Control Tab changes page, Escape closes.", urgent=True)

    def kb_stop(self):
        hwnd = wintypes.HWND(int(self.winId()))
        for n in self.kb_ids:
            user32.UnregisterHotKey(hwnd, n)
        self.kb_ids, self.kb_focus, self.kb_mode = {}, None, False

    def page_name(self):
        return dict(DOCK).get(self.page_group(), "Home")

    def kb_order(self):
        """The island's buttons in reading order (top to bottom, left to right), one per name."""
        seen, out = set(), []
        for r, name in sorted(self.buttons, key=lambda b: (round(b[0].center().y() / 14), b[0].left())):
            if name not in seen and r.width() > 2:
                seen.add(name)
                out.append((r, name))
        return out

    def kb_key(self, key):
        if key == "esc":
            self.expanded = False
            self.kb_stop()
            self.say("Islet closed", urgent=True)
        elif key in ("page_next", "page_prev"):
            self.step_page(1 if key == "page_next" else -1)
            self.kb_focus = None
            text_page = self.page in TEXT_PAGES
            self.say(f"{self.page_name()} page" + (", press Tab to type in it" if text_page else ""), urgent=True)
            if text_page:
                w = self.page_windows.get(self.page)
                if w:
                    w.activateWindow()
        elif key in ("tab", "back"):
            order = self.kb_order()
            if not order:
                self.say("No buttons on this page", urgent=True)
                return
            names = [n for _, n in order]
            i = names.index(self.kb_focus) if self.kb_focus in names else -1
            i = (i + (1 if key == "tab" else -1)) % len(names) if i >= 0 else (0 if key == "tab" else len(names) - 1)
            self.kb_focus = names[i]
            self.say(f"{self.button_label(self.kb_focus)}, button, {i + 1} of {len(names)}", urgent=True)
        elif key in ("enter", "space") and self.kb_focus:
            label = self.button_label(self.kb_focus)
            self.on_button(self.kb_focus)
            self.say(f"{label} pressed")
        self.update()

    # ---- voice commands ---------------------------------------------------- #
    def voice_table(self):
        return voice.phrases([(k, label) for k, label in DOCK if k in self.pages()])

    def listen_voice(self):
        if self.voice_busy:
            return
        self.voice_busy = True
        table = self.voice_table()
        fire = self.relay.fire.emit
        self.show_activity("notice", 3.0, force=True, text="Getting the microphone ready…")
        self.voice.listen(table, lambda text, err: fire(lambda: self.on_voice(text, err, table)), seconds=5.0,
                          ready=lambda: fire(lambda: self.show_activity("notice", 9.0, force=True,
                                                                        text="Listening…  say a command")))

    def on_voice(self, text, err, table):
        self.voice_busy = False
        cmd = voice.match(text, table)
        if err or not cmd:
            self.show_activity("notice", 2.4, force=True, text="Voice: " + err[:48] if err else
                               "Didn't catch that. Try \"next song\"")
            return
        op, arg = cmd
        if op == "page":
            self.activity = None
            self.expanded = True
            self.set_page(arg)
        elif op == "island":
            self.activity = None
            self.expanded = arg == "open"
        elif op == "say":
            self.show_activity("notice", 3.0, force=True, text=time.strftime("It's %I:%M %p").replace(" 0", " "))
        else:
            self.show_activity("notice", 1.6, force=True, text=f"“{text.capitalize()}”")
            if op == "media":
                self.on_button(arg)
            elif op == "volume":
                r = self.volume.read()
                if r is not None:
                    if arg in ("up", "down"):
                        self.volume.set(r[0] + (0.1 if arg == "up" else -0.1))
                    else:
                        self.volume.set_mute(arg == "mute")
                    self.poll_volume()
            elif op == "hotkey":
                self.run_hotkey(arg)
        self.update()

    def apply_endpoint(self):
        """Local HTTP endpoint for scripts: /notify?title=&body= and /shelf?path=. Only this PC, never browsers."""
        from PySide6.QtNetwork import QHostAddress, QTcpServer
        if getattr(self, "endpoint", None):
            self.endpoint.close()
            self.endpoint = None
        if not self.settings.get("notify_ep"):
            return
        self.endpoint = QTcpServer(self)
        self.endpoint.newConnection.connect(self.on_endpoint)
        self.endpoint.listen(QHostAddress.LocalHost, int(self.settings.get("notify_port", 47823)))

    def on_endpoint(self):
        while self.endpoint and self.endpoint.hasPendingConnections():
            sock = self.endpoint.nextPendingConnection()
            sock.readyRead.connect(lambda s=sock: self.endpoint_request(s))

    def endpoint_request(self, sock):
        from urllib.parse import parse_qs, urlsplit
        raw = bytes(sock.readAll()).decode("utf-8", "replace")
        head = raw.split("\r\n\r\n")[0].split("\r\n")
        code, body = 200, "ok"
        parts = head[0].split(" ")
        if any(h.lower().startswith(("origin:", "sec-fetch-")) for h in head[1:]):
            code, body = 403, "browsers are not allowed"   # a web page must not drive the island
        elif len(parts) < 2:
            code, body = 400, "bad request"
        else:
            url = urlsplit(parts[1])
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if url.path == "/notify":
                text = " · ".join(t for t in (q.get("title", ""), q.get("body", "")) if t)[:200]
                self.show_activity("notice", 5.0, force=True, text=text or "Notification")
            elif url.path == "/agent":
                name = q.get("name", "")
                if name not in self.settings.get("own_agents", []):
                    code, body = 403, "add this agent's name in Settings > AI Agents first"
                elif self.notify_on("agent"):
                    state = "done" if q.get("state") == "done" else "working"
                    if state == "working" or self.settings.get("agent_done", True):
                        self.show_activity("agent", 4.0 if state == "done" else 8.0, agent=name[:40], state=state,
                                           step=(q.get("step") or ("Done" if state == "done" else "Working"))[:80],
                                           project=q.get("project", "")[:40])
            elif url.path == "/shelf" and os.path.isfile(q.get("path", "")):
                self.add_to_shelf([q["path"]])
            else:
                code, body = 404, "use /notify?title=&body=, /agent?name=&step=&state= or /shelf?path="
        reason = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found"}[code]
        sock.write(f"HTTP/1.1 {code} {reason}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\n"
                   f"Connection: close\r\n\r\n{body}".encode())
        sock.disconnectFromHost()

    def poll_agent(self):
        if not self.notify_on("agent"):
            return
        st = aicoding.agent_status()
        if st is None:
            return
        if st["state"] == "done":
            if self.agent_seen == st["path"]:   # it was working a moment ago
                self.agent_seen = None
                if self.settings.get("agent_done", True):
                    self.show_activity("agent", 4.0, **st)
            return
        self.agent_seen = st["path"]
        busy = self.activity is not None and self.activity["kind"] not in ("agent",)
        if not busy or self.now >= self.activity["until"]:
            self.show_activity("agent", 6.0, **st)

    # ---- Phone Deck -------------------------------------------------------- #
    def set_deck(self, on):
        cfg = self.settings.setdefault("deck", {})
        if on and self.deck is None:
            try:
                self.deck = DeckServer(self.settings, save_settings)
            except OSError as exc:
                self.show_activity("notice", 4.0, force=True, text=f"Phone Deck couldn't start: {exc}")
                return
            self.deck.signals.command.connect(self.deck_command)
            self.deck.signals.phones.connect(self.deck_phones)
            self.deck_art_key = None
            self.deck_icons()
            self.update_deck()
        elif not on and self.deck is not None:
            self.deck.stop()
            self.deck = None
        cfg["on"] = bool(on)
        save_settings(self.settings)
        self.update()

    def deck_phones(self):
        w = self.page_windows.get("deck")
        if w is not None:
            w.refresh()
        if self.deck and self.deck.waiting() and not (self.expanded and self.page == "deck"):
            self.show_activity("notice", 6.0, text="A phone wants to use Phone Deck · open it to allow")

    def deck_icons(self):
        """App icons for the phone's Apps tab (made here: icons need the main thread)."""
        import shutil
        from PySide6.QtCore import QBuffer, QFileInfo
        from PySide6.QtWidgets import QFileIconProvider
        prov = QFileIconProvider()
        for app in self.deck.cfg["apps"]:
            if app["path"] in self.deck.icons:
                continue
            path = app["path"] if os.path.isabs(app["path"]) else (shutil.which(app["path"]) or app["path"])
            pm = prov.icon(QFileInfo(path)).pixmap(96, 96)
            buf = QBuffer()
            buf.open(QBuffer.WriteOnly)
            pm.save(buf, "PNG")
            self.deck.icons[app["path"]] = bytes(buf.data())

    def deck_command(self, cmd):
        op = cmd.get("op")
        if op == "media" and cmd.get("cmd") in ("toggle", "next", "prev"):
            self.media.command(cmd["cmd"])
        elif op == "volume":
            self.volume.set(float(cmd.get("level", 0)))
            self.poll_volume()
        elif op == "launch" and self.deck:
            try:
                os.startfile(self.deck.cfg["apps"][int(cmd.get("i", -1))]["path"])
            except (OSError, IndexError, ValueError):
                pass
        elif op == "icons" and self.deck:
            self.deck_icons()
        elif op == "power" and cmd.get("action") in ("restart", "shutdown"):
            self.show_activity("notice", 8.0, force=True,
                               text=("Restarting" if cmd["action"] == "restart" else "Shutting down") +
                               " in 30 seconds · save your work")

    def update_deck(self):
        """Fresh numbers for the phone (read on the main thread, served from the deck's thread)."""
        d = self.deck
        vol = self.volume.read()
        media = None
        if self.info:
            key = track_key(self.info) + str(id(self.art))   # the cover may arrive after the title
            if key != self.deck_art_key:
                self.deck_art_key = key
                from PySide6.QtCore import QBuffer
                buf = QBuffer()
                buf.open(QBuffer.WriteOnly)
                if self.art is not None:
                    self.art.scaled(480, 480, Qt.KeepAspectRatio, Qt.SmoothTransformation).save(buf, "PNG")
                d.art = bytes(buf.data())
            media = {"title": self.info.get("title", ""), "artist": self.info.get("artist", ""),
                     "playing": bool(self.info.get("playing")),
                     "art": str(abs(hash(self.deck_art_key)) % 10 ** 8) if d.art else ""}
        d.state.update(cpu=int(self.cpu or 0), ram=int(psutil.virtual_memory().percent), disk=int(self.disk or 0),
                       volume=None if vol is None else round(vol[0] * 100), media=media)

    def slow_tick(self):
        self.slow_count += 1
        if self.timer.interval() != self.frame_ms():   # Appearance → Motion
            self.timer.setInterval(self.frame_ms())
        if self.slow_count % 10 == 0:   # follow Windows if it is set to "Same as Windows"
            self.apply_a11y()
        idle_min = self.settings.get("hello_idle_min", 2)   # 0 turns the idle hello off
        if idle_min and not (self.activity and self.activity["kind"] == "hello") \
                and idle_seconds() > idle_min * 60 and not (self.info and self.info["playing"]):   # not over music
            self.show_activity("hello", 1e9, loop=True)   # writes until the mouse or keyboard is used
        if self.deck is not None:
            self.update_deck()
        if self.slow_count % 3 == 0:
            self.poll_agent()
        b = psutil.sensors_battery()
        old = self.battery
        if b and old and b.power_plugged is not None and old.power_plugged is not None:
            if b.power_plugged != old.power_plugged:
                self.show_activity("charge" if b.power_plugged else "unplug", 2.6)
            elif not b.power_plugged and int(b.percent) in (20, 10, 5) and int(old.percent) != int(b.percent):
                self.show_activity("low", 4.0)
        self.battery = b
        self.check_meetings()
        self.track_screen_time()
        if time.time() >= self.water_next:
            self.water_next = time.time() + self.water["every"] * 60
            if self.water.get("remind") and self.water_today() < self.water["goal"]:
                self.show_activity("water", 6.0)
        self.cpu = psutil.cpu_percent(None)
        net = psutil.net_io_counters()
        self.net_down = max(0, net.bytes_recv - self.net_last.bytes_recv)
        self.net_up = max(0, net.bytes_sent - self.net_last.bytes_sent)
        self.net_last = net
        for k, v in (("cpu", self.cpu), ("ram", psutil.virtual_memory().percent),
                     ("down", self.net_down), ("up", self.net_up)):
            self.hist[k].append(float(v))
        if self.slow_count % 10 == 1:
            try:
                self.disk = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\").percent
            except OSError:
                pass

        hwnd = int(self.winId())
        full = foreground_is_fullscreen(hwnd)
        self.strip_on = bool(self.settings.get("gamer_strip") and self.strip_items() and
                             (full or self.settings.get("strip_always")))
        fills = (full or foreground_is_maximized(hwnd)) and not self.strip_on
        hide = fills and self.fill_mode() == "hide"
        self.squeeze = fills and self.fill_mode() == "line"
        items = self.strip_items() if self.strip_on else []
        if "fps" in items:
            self.fps.sample()
        else:
            self.fps.last = self.fps.value = None
        self.ping.run("ping" in items)
        if self.slow_count % 2 == 0:
            self.poll_phone()
        self.dev.run(self.state == "expanded_dev", self.settings.get("dev_folder", ""))
        if self.settings.get("visibility") == "smart" and not self.expanded and self.state != "activity":
            hide = hide or foreground_is_maximized(hwnd)
        self.opacity_target = 0.0 if hide else 1.0
        self.poll_call()
        self.poll_exports()
        h = self.clips.max_hours
        if self.slow_count % 60 == 0 and h and any(not i["pinned"] and i["t"] < time.time() - h * 3600
                                                    for i in self.clips.items):
            self.clips._trim()
            self.refresh_page("clipboard")
        if self.slow_count % 5 == 0 and self.settings.get("taskbar_hide"):   # Explorer sometimes shows it again
            for tb in taskbar_windows():
                if user32.IsWindowVisible(tb):
                    user32.ShowWindow(tb, 0)
        if self.slow_count % 5 == 0:  # stay above other always-on-top windows; follow audio device changes
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            # video and typing pages sit on top of the island's panel: keep them above it
            self.apply_capture()
            for w in [self.yt_window, *self.page_windows.values()]:
                if w is not None and w.isVisible():
                    user32.SetWindowPos(int(w.winId()), HWND_TOPMOST, 0, 0, 0, 0,
                                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            self.volume.acquire()
        self.update()

    # ---- input ------------------------------------------------------------ #
    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            self.menu.popup(e.globalPosition().toPoint())
            return
        if e.button() != Qt.LeftButton:
            return
        pt = e.position()
        if self.vol_hit is not None and self.vol_hit.contains(pt):
            self.vol_drag = True
            self.drag_volume(pt)
            return
        for rect, name in self.buttons:
            if rect.contains(pt):
                if name.startswith("shelf_item:"):   # may become a drag-out
                    self.drag_candidate = (int(name.split(":")[1]), QPointF(pt))
                    return
                self.on_button(name)
                self.update()
                return
        if self.progress_hit and self.info and self.info["end"]:
            hit, left, width = self.progress_hit
            if hit.contains(pt):  # start scrubbing; the seek happens on release
                self.scrubbing = True
                self.scrub_pos = max(0.0, min(1.0, (pt.x() - left) / width)) * self.info["end"]
                self.update()
                return
        if self.state == "activity":
            if self.activity and self.activity["kind"] == "download" and os.path.exists(self.activity["path"]):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(self.activity["path"])])
            self.activity = None
            self.hover_block = True
            return
        if not self.expanded:
            self.expanded = True

    def drag_volume(self, pt):
        r = self.vol_hit.adjusted(8, 0, -8, 0)
        level = max(0.0, min(1.0, (pt.x() - r.left()) / r.width()))
        if self.vol_muted and level > 0:
            self.volume.set_mute(False)
        self.volume.set(level)
        self.poll_volume()
        self.update()

    def mouseMoveEvent(self, e):
        pt = e.position()
        if self.vol_drag and self.vol_hit is not None:
            self.drag_volume(pt)
            return
        if self.scrubbing and self.progress_hit and self.info and self.info["end"]:
            _, left, width = self.progress_hit
            self.scrub_pos = max(0.0, min(1.0, (pt.x() - left) / width)) * self.info["end"]
            self.update()
        elif self.drag_candidate is not None:
            index, start = self.drag_candidate
            if (pt - start).manhattanLength() > 6:
                self.drag_candidate = None
                self.start_shelf_drag(index)

    def mouseReleaseEvent(self, e):
        self.vol_drag = False
        if self.scrubbing:
            self.scrubbing = False
            if self.info:
                self.media.command("seek", self.scrub_pos)
                self.info["pos"], self.info["updated"] = self.scrub_pos, time.time()
            self.update()
        self.drag_candidate = None

    def mouseDoubleClickEvent(self, e):
        for rect, name in self.buttons:
            if name.startswith("shelf_item:") and rect.contains(e.position()):
                i = int(name.split(":")[1])
                if 0 <= i < len(self.shelf):
                    try:
                        os.startfile(self.shelf[i])
                    except OSError:
                        pass
                return
        self.mousePressEvent(e)

    def on_button(self, name):
        self.press = (name, self.now)
        if self.timers_button(name):
            return
        if name.startswith("st_limit:"):
            lim = self.settings.get("screen_limit", 0) + (30 if name.endswith("+") else -30)
            self.settings["screen_limit"] = max(0, min(16 * 60, lim))
            save_settings(self.settings)
            return
        if name == "cam_shot":
            self.take_photo()
            return
        if name == "ocr_go":
            self.start_ocr()
            return
        if name == "ocr_copy" and self.ocr_text:
            QGuiApplication.clipboard().setText(self.ocr_text)
            self.show_activity("notice", 2.0, force=True, text="Copied")
            return
        if name == "phone_open":
            subprocess.Popen(["explorer.exe", r"shell:AppsFolder\Microsoft.YourPhone_8wekyb3d8bbwe!App"])
            return
        if name == "dev_pick":
            from PySide6.QtWidgets import QFileDialog
            folder = QFileDialog.getExistingDirectory(None, "Pick your project folder",
                                                      self.settings.get("dev_folder", "") or os.path.expanduser("~"))
            if folder:
                self.set_look_option("dev_folder", os.path.normpath(folder))
            return
        if name.startswith("dev_kill:"):
            devtools.kill(int(name.split(":")[1]))
            self.dev.refresh()
            return
        if name.startswith("dev_copy:"):
            QGuiApplication.clipboard().setText(name.split(":")[1])
            self.show_activity("notice", 2.0, force=True, text="Copied commit " + name.split(":")[1][:7])
            return
        if name.startswith("dev_open:"):
            self.open_url_hook("http://localhost:" + name.split(":")[1])
            return
        if name == "cam_pop":
            self.camera_bubble().toggle()
            return
        if name == "cam_mirror":
            self.set_look_option("camera_mirror", not self.settings.get("camera_mirror", True))
            if self.cam:
                self.cam.update()
            return
        if name == "dock_edit":
            self.dock_editing = not self.dock_editing
            return
        if name.startswith("page:") and self.dock_editing:
            key = name.split(":", 1)[1]
            if key != "home":
                self.set_page_enabled(key, False)
            return
        if name.startswith("page:"):
            target = name.split(":", 1)[1]
            self.dock_bounce = (target, self.now)
            if target == "media" and self.prefer_video:
                target = "video"
            self.set_page(target)
            return
        if name.startswith("shelf_remove:"):
            i = int(name.split(":")[1])
            if 0 <= i < len(self.shelf):
                self.remove_from_shelf(self.shelf[i])
            return
        if name == "shelf_clear":
            self.clear_shelf()
            return
        if name.startswith("join:"):
            open_link(name.split(":", 1)[1])
            self.activity = None
            self.expanded = False
            self.hover_block = True
            return
        if name.startswith("cal_"):
            cal = self.page_windows.get("calendar")
            if cal:
                cal.header_action(name)
            return
        if name == "dock_more":
            if self.page == "addtools":
                self.page = self.addtools_from
            else:
                self.addtools_from = self.page_group()
                self.page = "addtools"
            self.slide_dir = 0
            return
        if name == "call_mute":
            if self.mic_muted is not None:
                self.mic.set_mute(not self.mic_muted)
                self.poll_call()
            return
        if name == "open_settings_widgets":
            self.open_settings("Widgets")
            return
        if name == "open_settings_calendar":
            self.open_settings("Calendar")
            return
        if name in ("toggle", "next", "prev"):
            self.media.command(name)
            if name == "toggle" and self.info:
                self.info["pos"] = self.media_position()
                self.info["updated"] = time.time()
                self.info["playing"] = not self.info["playing"]
        elif name == "shuffle" and self.info:
            new = not bool(self.info.get("shuffle"))
            self.media.command("shuffle", new)
            self.info["shuffle"] = new
        elif name == "repeat" and self.info:
            new = {0: 2, 2: 1, 1: 0}.get(self.info.get("repeat") or 0, 0)  # off -> all -> one -> off
            self.media.command("repeat", new)
            self.info["repeat"] = new
        elif name == "spotify":
            self.expanded = False
            self.hover_block = True
            open_spotify()
        elif name == "video":
            self.page = "video"
        elif name == "page_dash":
            self.set_page("home")
        elif name == "new_note":
            self.notes.create()
            self.set_page("notes")
        elif name == "open_settings":
            self.open_settings()
        elif name == "collapse":
            self.expanded = False
            self.hover_block = True
            self.page = "video" if self.prefer_video else "media"
        elif name == "page_media":
            if self.page == "video":
                self.set_prefer_video(False)
            self.page = "media"
        elif name == "timer":
            self.toggle_timer()
        elif name == "stopwatch":
            self.toggle_stopwatch()
        elif name == "mute":
            self.volume.set_mute(not self.vol_muted)
        elif name == "snip":
            self.expanded = False
            self.hover_block = True
            QTimer.singleShot(250, lambda: os.startfile("ms-screenclip:"))

    def wheelEvent(self, e):
        dx, dy = e.angleDelta().x(), e.angleDelta().y()
        if self.settings.get("reverse_scroll"):
            dx, dy = -dx, -dy
        if abs(dx) > abs(dy):   # horizontal two-finger swipe
            self.swipe_acc += dx
            if abs(self.swipe_acc) >= 110 and self.now - self.swipe_at > 0.45:
                direction = 1 if self.swipe_acc < 0 else -1   # swipe left = next
                self.swipe_acc, self.swipe_at = 0.0, self.now
                over_track = self.page_group() == "media" and e.position().y() < HEADER_H + 96
                if not self.expanded or over_track:
                    if self.info:   # swipe over the song (or the small pill) skips tracks
                        self.on_button("next" if direction > 0 else "prev")
                        self.marquee_t0 = self.now
                else:
                    self.step_page(direction)
                self.update()
            return
        self.swipe_acc = 0.0
        notches = dy / 120
        if not notches:
            return
        if self.state == "expanded_shelf" and len(self.shelf) > 5:  # scroll through shelf files
            self.shelf_scroll = max(0, min(len(self.shelf) - 5, self.shelf_scroll + (1 if notches < 0 else -1)))
            self.update()
            return
        for rect, name in self.buttons:  # scroll over the timer chip to pick minutes
            if name == "timer" and not self.timer_end and rect.contains(e.position()):
                self.timer_minutes = int(max(1, min(120, self.timer_minutes + (1 if notches > 0 else -1))))
                self.update()
                return
        if self.vol_level is None:
            return
        level = self.vol_level + 0.02 * notches
        if self.vol_muted and notches > 0:
            self.volume.set_mute(False)
        self.volume.set(level)
        self.poll_volume()

    # ---- painting --------------------------------------------------------- #
    def paintEvent(self, _):
        self.last_paint = self.now
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        self.buttons, self.progress_hit, self.vol_hit = [], None, None
        self.btn_labels = {}
        if self.opacity < 0.01:
            return
        if self.settings.get("hidden") and self.state.startswith("compact") and self.hover_since is None \
                and not self.expanded:   # Hidden until hover
            return
        p.setOpacity(self.opacity)
        r = self.pill_rect()
        path = self.pill_path(r)

        # soft shadow that grows as the island opens (stacked translucent layers = cheap blur)
        lift = smoothstep((r.height() - 40) / 80)
        if lift > 0.01:
            p.setPen(Qt.NoPen)
            for i in range(9, 0, -1):
                spread = i * 2.2
                sr = r.adjusted(-spread * 0.6, -spread * 0.3 + 3, spread * 0.6, spread + 3)
                p.setBrush(QColor(0, 0, 0, int(13 * lift * (1 - i / 10) + 2 * lift)))
                p.drawPath(smooth_rect_path(sr, min(sr.height() / 2, 36 + spread) * self.corner()))

        # glow that breathes with the music: a spinning RGB rainbow (default) or the album's colour
        rgb = self.settings.get("glow_mode", "rgb") == "rgb"
        if self.glow > 0.02:
            energy = sum(self.bar_lv) / len(self.bar_lv)
            strength = self.glow * (0.6 + 0.7 * energy)
            p.setPen(Qt.NoPen)
            for i in range(8, 0, -1):
                spread = i * 2.7 * (0.85 + 0.3 * energy)   # the halo swells on loud beats
                gr = r.adjusted(-spread, -spread if self.look != "notch" else 0, spread, spread)
                alpha = int(min(255, (40 if rgb else 34) * strength * (1 - i / 9)))
                p.setBrush(self.rgb_brush(r, alpha) if rgb else QColor(
                    self.accent.red(), self.accent.green(), self.accent.blue(), alpha))
                p.drawPath(smooth_rect_path(gr, min(gr.height() / 2, 36 + spread) * self.corner()))

        fill = self.island_fill()
        if self.settings.get("glass") and self.glass_img is not None:   # live blur of what's behind, then a tint
            p.save()
            p.setClipPath(path)
            p.drawImage(self.glass_rect, self.glass_img)
            p.restore()
            fill.setAlpha(150)
        p.fillPath(path, fill)
        if self.glow > 0.02 and rgb:  # thin RGB edge that runs around the island
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QBrush(self.rgb_brush(r, int(210 * self.glow))), 1.6))
            p.drawPath(path)
        if self.look != "notch":  # hairline edge so the floating island reads on dark wallpapers
            p.setPen(QPen(QColor(255, 255, 255, 14), 1))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)

        p.save()
        p.setClipPath(path)
        # outgoing content: quick fade + slight zoom-out, like iOS
        out = 1 - smoothstep(self.fade / 0.4)
        slide = 44 * self.slide_dir
        if out > 0.01 and self.prev_state and self.prev_state != self.state:
            if slide:   # page change: old page slides away
                self._draw_content(p, self.prev_state, out, 1.0, 0.0, -slide * (1 - out))
            else:
                self._draw_content(p, self.prev_state, out, 1 + 0.06 * (1 - out))
            self.buttons, self.progress_hit, self.vol_hit = [], None, None
        # incoming content: starts a beat later, fades + scales up from 92% (or slides in)
        a = smoothstep((self.fade - 0.18) / 0.82)
        if a > 0:
            if slide:
                self._draw_content(p, self.state, a, 1.0, 0.0, slide * (1 - a))
            else:
                self._draw_content(p, self.state, a, 0.92 + 0.08 * a, (1 - a) * -6)
        if self.kb_focus:   # keyboard focus ring, so sighted helpers can follow along
            hit = next((b for b, n in self.buttons if n == self.kb_focus), None)
            if hit is not None:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(10, 132, 255), 2.4))
                p.drawRoundedRect(hit.adjusted(-3, -3, 3, 3), 9, 9)
        # shimmer sweeping across a fresh pop-up
        k = (self.now - self.activity_t0) / 0.8
        if self.state == "activity" and 0 <= k < 1:
            x = r.left() - 80 + (r.width() + 160) * smoothstep(k)
            g = QLinearGradient(x - 50, r.top(), x + 50, r.bottom())
            g.setColorAt(0, QColor(255, 255, 255, 0))
            g.setColorAt(0.5, QColor(255, 255, 255, int(46 * (1 - k))))
            g.setColorAt(1, QColor(255, 255, 255, 0))
            p.fillRect(r, g)
        p.restore()

        # header + dock of the opened panel (they stay put while pages slide)
        if self.frame_a > 0.01:
            p.save()
            p.setClipPath(path)
            p.setOpacity(self.opacity * self.frame_a)
            self.draw_panel_frame(p, r)
            p.restore()

        # split-off bubble (timer / stopwatch while music plays)
        if self.bubble.x > 0.02:
            self.draw_bubble(p, r)

        # privacy dots next to the island (like the green/orange dots on a phone)
        x, cy = r.right() + 10, min(r.height(), 36) / 2
        if self.bubble.x > 0.02:
            bx, _, br = self.bubble_geom(r)
            x = max(x, bx + br + 10)
        for apps, color in ((self.privacy["webcam"], GREEN), (self.privacy["microphone"], ORANGE)):
            if apps:
                p.setPen(Qt.NoPen)
                p.setBrush(color)
                p.drawEllipse(QPointF(x, cy), 4, 4)
                x += 12
        p.end()

    def rgb_brush(self, r, alpha):
        """Rainbow gradient that rotates around the island (one turn every ~5 s)."""
        from PySide6.QtGui import QConicalGradient
        g = QConicalGradient(r.center(), (self.now * 72) % 360)
        for k in range(7):  # red -> yellow -> green -> cyan -> blue -> magenta -> red
            c = QColor.fromHsvF((k / 6) % 1.0, 0.85, 1.0)
            c.setAlpha(max(0, min(255, alpha)))
            g.setColorAt(k / 6, c)
        return QBrush(g)

    def _draw_content(self, p, state, alpha, scale, dy=0.0, dx=0.0):
        if state == "compact" and self.sph.x < 24:
            return   # Minimal handle: no room for the clock
        tw, th = self.size_of(state)
        layout = QRectF((WIN_W - tw) / 2, 0, tw, th)
        if state in BODY:  # opened panel: the page body sits between the header and the dock
            bw, bh = BODY[state]
            bh += th - SIZES[state][1]
            layout = QRectF((WIN_W - bw) / 2, 0, bw, bh)
            dy += HEADER_H
        p.save()
        p.setOpacity(self.opacity * alpha)
        c = layout.center()
        p.translate(c.x() + dx, c.y() + dy)
        p.scale(scale, scale)
        p.translate(-c.x(), -c.y())
        n, cursor = len(self.buttons), self.cursor_local
        prog, vol = self.progress_hit, self.vol_hit
        if state in BODY:  # hover checks run in body coordinates
            self.cursor_local = cursor - QPointF(0, HEADER_H)
        try:
            getattr(self, "draw_" + state)(p, layout)
        except Exception as exc:  # never let one bad frame kill painting
            print("paint error:", exc, file=sys.stderr)
        finally:
            self.cursor_local = cursor
        p.restore()
        if state in BODY:  # hit areas drawn just now go back into window coordinates
            self.buttons[n:] = [(rc.translated(0, HEADER_H), nm) for rc, nm in self.buttons[n:]]
            if self.progress_hit is not prog:
                hit, left, width = self.progress_hit
                self.progress_hit = (hit.translated(0, HEADER_H), left, width)
            if self.vol_hit is not vol:
                self.vol_hit = self.vol_hit.translated(0, HEADER_H)

    def draw_bubble(self, p, r):
        cx, cy, radius = self.bubble_geom(r)
        b = min(1.0, self.bubble.x)
        # gooey bridge while the bubble splits off / merges back
        if b < 0.85:
            bridge = QPainterPath()
            w = radius * 1.1 * (1 - b)
            bridge.addRoundedRect(QRectF(r.right() - 12, cy - w, cx - r.right() + 12, 2 * w), w, w)
            p.fillPath(bridge, self.island_fill())
        p.setPen(Qt.NoPen)
        p.setBrush(self.island_fill())
        p.drawEllipse(QPointF(cx, cy), radius, radius)
        if radius < 8:
            return
        p.save()
        p.setOpacity(self.opacity * smoothstep((b - 0.5) / 0.5))
        if self.timer_end:
            total = max(1.0, self.timer_total)
            ring = QRectF(cx - 10, cy - 10, 20, 20)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(255, 159, 10, 60), 3))
            p.drawEllipse(ring)
            p.setPen(QPen(ORANGE, 3, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(ring, 90 * 16, int(360 * 16 * self.timer_left() / total))
        else:
            self.draw_clock_icon(p, cx, cy, YELLOW)
        p.restore()

    # helpers
    def text(self, p, rect, s, px, color=WHITE, weight=QFont.Normal, align=Qt.AlignLeft | Qt.AlignVCenter,
             marquee=False, fade_edges=True):
        f = font(px, weight)
        p.setFont(f)
        p.setPen(color)
        fm = QFontMetrics(f)
        tw = fm.horizontalAdvance(s)
        if marquee and tw > rect.width():
            # Apple-style marquee: hold, glide left at a steady pace, loop with a gap
            gap, speed, hold = 46, 32.0, 2.2
            cycle = hold + (tw + gap) / speed
            t = (self.now - self.marquee_t0) % cycle
            off = 0.0 if t < hold else (t - hold) * speed
            # drawn on its own layer so the edges fade to clear over any background (album wash, glass, themes)
            dpr = max(1.0, p.device().devicePixelRatioF())
            layer = QImage(int(rect.width() * dpr) + 1, int(rect.height() * dpr) + 1, QImage.Format_ARGB32_Premultiplied)
            layer.setDevicePixelRatio(dpr)
            layer.fill(Qt.transparent)
            q = QPainter(layer)
            q.setRenderHints(p.renderHints())
            q.setFont(p.font())
            q.setPen(p.pen())
            for x in (-off, -off + tw + gap):
                q.drawText(QRectF(x, 0, tw + 2, rect.height()), Qt.AlignLeft | Qt.AlignVCenter, s)
            if fade_edges:
                g = QLinearGradient(0, 0, rect.width(), 0)
                left = 14 / rect.width() if off > 0 else 0.0
                g.setColorAt(0, QColor(0, 0, 0, 0 if off > 0 else 255))
                g.setColorAt(left, QColor(0, 0, 0, 255))
                g.setColorAt(1 - 18 / rect.width(), QColor(0, 0, 0, 255))
                g.setColorAt(1, QColor(0, 0, 0, 0))
                q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                q.fillRect(QRectF(0, 0, rect.width(), rect.height()), g)
            q.end()
            p.drawImage(rect.topLeft(), layer)
            return
        s = fm.elidedText(s, Qt.ElideRight, int(rect.width()))
        p.drawText(rect, align, s)

    def shown_position(self):
        """Song position to display: follows your finger while scrubbing."""
        return self.scrub_pos if self.scrubbing else self.media_position()

    def draw_scrubber(self, p, track, frac, color):
        """Apple Music-style progress bar: thickens on hover, knob appears, drag to scrub."""
        grow = self.scrub_h
        h = track.height() + 4 * grow
        bar = QRectF(track.left(), track.center().y() - h / 2, track.width(), h)
        self.draw_level(p, bar, frac, color)
        if grow > 0.05:
            x = bar.left() + bar.width() * max(0.0, min(1.0, frac))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, int(255 * grow)))
            p.drawEllipse(QPointF(x, bar.center().y()), 2 + 4 * grow, 2 + 4 * grow)
        self.progress_hit = (track.adjusted(-4, -10, 4, 10), track.left(), track.width())

    def draw_image(self, p, rect, radius, img, cache_key):
        dpr = self.devicePixelRatioF()
        key = (cache_key, round(rect.width()), round(rect.height()), dpr)
        pm = self.art_cache.get(key)
        if pm is None:
            w, h = int(rect.width() * dpr), int(rect.height() * dpr)
            scaled = img.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            scaled = scaled.copy((scaled.width() - w) // 2, (scaled.height() - h) // 2, w, h)
            pm = QPixmap.fromImage(scaled)
            self.art_cache[key] = pm
        brush = QBrush(pm)
        t = QTransform()
        t.translate(rect.x(), rect.y())
        t.scale(1 / dpr, 1 / dpr)
        brush.setTransform(t)
        p.setPen(Qt.NoPen)
        p.setBrush(brush)
        p.drawPath(smooth_rect_path(rect, radius))

    def draw_art(self, p, rect, radius):
        if self.art is not None:
            self.draw_image(p, rect, radius, self.art, "art")
            return
        g = QLinearGradient(rect.topLeft(), rect.bottomRight())
        g.setColorAt(0, QColor(90, 90, 100))
        g.setColorAt(1, QColor(40, 40, 48))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawPath(smooth_rect_path(rect, radius))
        self.text(p, rect, "♪", int(rect.height() * 0.5), GRAY, align=Qt.AlignCenter)

    def draw_bars(self, p, right, cy, max_h, n=4, bw=3.0, gap=2.6):
        """Waveform in the album's colour, softly graded like the iOS Now Playing activity."""
        p.setPen(Qt.NoPen)
        rgb = self.settings.get("glow_mode", "rgb") == "rgb"
        top = QColor(self.accent).lighter(135)
        x = right - n * bw - (n - 1) * gap
        for i in range(n):
            lv = self.bar_lv[i % len(self.bar_lv)]
            if n > 4 and i in (0, n - 1):  # taper the outer bars
                lv *= 0.7
            h = max(bw, max_h * lv)
            g = QLinearGradient(0, cy - h / 2, 0, cy + h / 2)
            if rgb:  # each bar its own colour, drifting through the rainbow with the glow
                hue = (self.now * 0.2 + i * 0.12) % 1.0
                g.setColorAt(0, QColor.fromHsvF(hue, 0.55, 1.0))
                g.setColorAt(1, QColor.fromHsvF(hue, 0.85, 1.0))
            else:
                g.setColorAt(0, top)
                g.setColorAt(1, self.accent)
            p.setBrush(g)
            if self.settings.get("visualizer") == "pixels":   # stacked square pixels
                cells = max(1, round(h / (bw + 1)))
                for c in range(cells):
                    p.drawRect(QRectF(x, cy + cells * (bw + 1) / 2 - (c + 1) * (bw + 1), bw, bw))
            else:
                p.drawRoundedRect(QRectF(x, cy - h / 2, bw, h), bw / 2, bw / 2)
            x += bw + gap

    def battery_color(self):
        b = self.battery
        if b.power_plugged:
            return GREEN
        if b.percent <= 20:
            return RED
        return WHITE

    def draw_battery_icon(self, p, right, cy, w=24, h=12, color=None):
        b = self.battery
        color = color or self.battery_color()
        # solid pill: colour fill over a dim track of the same colour, coloured nub, white bolt while charging
        body = QRectF(right - w - 3, cy - h / 2, w, h)
        r = h * 0.3
        p.setPen(Qt.NoPen)
        track = QColor(color)
        track.setAlpha(70)
        p.setBrush(track)
        p.drawRoundedRect(body, r, r)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(body.right() + 1, cy - h * 0.2, 2, h * 0.4), 1, 1)
        frac = max(0.0, min(1.0, b.percent / 100))
        if frac > 0:
            p.save()
            p.setClipRect(QRectF(body.left(), body.top(), body.width() * frac, body.height()))
            p.drawRoundedRect(body, r, r)
            p.restore()
        if b.power_plugged:
            self.draw_bolt(p, body.center().x(), cy, h / 19, QColor(255, 255, 255))
        return body.left()

    def draw_bolt(self, p, cx, cy, s=1.0, color=GREEN):
        pts = [(1.5, -7), (-4.5, 1), (-0.5, 1), (-1.5, 7), (4.5, -1), (0.5, -1)]
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawPolygon(QPolygonF([QPointF(cx + x * s, cy + y * s) for x, y in pts]))

    def draw_speaker(self, p, x, cy, muted, color=WHITE):
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        pts = [(0, -3.5), (4, -3.5), (9, -8), (9, 8), (4, 3.5), (0, 3.5)]
        p.drawPolygon(QPolygonF([QPointF(x + a, cy + b) for a, b in pts]))
        pen = QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        if muted:
            p.drawLine(QPointF(x + 13, cy - 4), QPointF(x + 20, cy + 4))
            p.drawLine(QPointF(x + 20, cy - 4), QPointF(x + 13, cy + 4))
        else:
            level = self.vol_level or 0
            if level > 0.01:
                p.drawArc(QRectF(x + 5, cy - 5, 10, 10), -55 * 16, 110 * 16)
            if level > 0.4:
                p.drawArc(QRectF(x + 4, cy - 9, 18, 18), -55 * 16, 110 * 16)

    def draw_sun(self, p, cx, cy, color=YELLOW):
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(cx, cy), 4, 4)
        p.setPen(QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap))
        for i in range(8):
            ang = i * math.pi / 4
            p.drawLine(QPointF(cx + math.cos(ang) * 6.5, cy + math.sin(ang) * 6.5),
                       QPointF(cx + math.cos(ang) * 9, cy + math.sin(ang) * 9))

    def draw_clock_icon(self, p, cx, cy, color=ORANGE, progress=None):
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(color.red(), color.green(), color.blue(), 70), 2.2))
        p.drawEllipse(QPointF(cx, cy), 8, 8)
        p.setPen(QPen(color, 2.2, Qt.SolidLine, Qt.RoundCap))
        if progress is None:
            p.drawEllipse(QPointF(cx, cy), 8, 8)
            p.drawLine(QPointF(cx, cy), QPointF(cx, cy - 4.5))
            p.drawLine(QPointF(cx, cy), QPointF(cx + 3, cy + 1.5))
        else:  # ring that empties as the timer runs down
            p.drawArc(QRectF(cx - 8, cy - 8, 16, 16), 90 * 16, int(360 * 16 * progress))

    def draw_level(self, p, rect, frac, color=WHITE):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 45))
        p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        done = QRectF(rect)
        done.setWidth(max(rect.height(), rect.width() * max(0.0, min(1.0, frac))))
        p.setBrush(color)
        p.drawRoundedRect(done, rect.height() / 2, rect.height() / 2)

    def draw_volume_row(self, p, L, cy):
        self.draw_speaker(p, L.left() + 22, cy, self.vol_muted)
        frac = 0 if self.vol_muted else (self.vol_level or 0)
        self.draw_level(p, QRectF(L.left() + 54, cy - 3, L.width() - 54 - 64, 6), frac)
        self.text(p, QRectF(L.right() - 58, cy - 10, 40, 20), "Muted" if self.vol_muted else f"{round(frac * 100)}%",
                  12, GRAY, QFont.DemiBold, Qt.AlignRight | Qt.AlignVCenter)

    def draw_battery_cluster(self, p, right, cy, px=13):
        if not self.battery:
            return
        left = self.draw_battery_icon(p, right, cy)
        pct = f"{int(self.battery.percent)}%"
        self.text(p, QRectF(left - 50, cy - 10, 44, 20), pct, px, WHITE, QFont.DemiBold,
                  Qt.AlignRight | Qt.AlignVCenter)

    def clock_text(self):
        cfg = self.settings.get("clock", {})
        if cfg.get("h24") is None and not cfg.get("seconds"):
            return QLocale.system().toString(QTime.currentTime(), QLocale.ShortFormat)
        if cfg.get("h24") is None:   # follow Windows' 12/24-hour choice
            cfg = dict(cfg, h24="AP" not in QLocale.system().timeFormat(QLocale.ShortFormat).upper())
        fmt = ("HH:mm" if cfg.get("h24") else "h:mm") + (":ss" if cfg.get("seconds") else "") +             ("" if cfg.get("h24") else " AP")
        return QTime.currentTime().toString(fmt)

    def hovered(self, rect):
        return rect.contains(self.cursor_local)

    def icon_button(self, p, cx, cy, name, size=40):
        rect = QRectF(cx - size / 2, cy - size / 2, size, size)
        self.buttons.append((rect, name))
        # press feedback: shrink to 82% and spring back
        pressed_name, pressed_at = self.press
        k = (self.now - pressed_at) / 0.28 if pressed_name == name else 1.0
        scale = 1.0 if k >= 1 else 0.82 + 0.18 * smoothstep(k)
        p.save()
        if scale != 1.0:
            p.translate(cx, cy)
            p.scale(scale, scale)
            p.translate(-cx, -cy)
        if self.hovered(rect):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 22))
            p.drawEllipse(rect)
        try:
            self._icon_body(p, cx, cy, name, rect)
        finally:
            p.restore()

    def _icon_body(self, p, cx, cy, name, rect):
        p.setPen(Qt.NoPen)
        p.setBrush(WHITE)
        if name in ("toggle", "next", "prev"):  # rounded corners, like SF Symbols
            p.setPen(QPen(WHITE, 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        tri = lambda pts: p.drawPolygon(QPolygonF([QPointF(cx + x, cy + y) for x, y in pts]))
        if name == "toggle":
            if self.info and self.info["playing"]:
                p.setPen(Qt.NoPen)
                p.drawRoundedRect(QRectF(cx - 7.5, cy - 9.5, 5.5, 19), 2, 2)
                p.drawRoundedRect(QRectF(cx + 2, cy - 9.5, 5.5, 19), 2, 2)
            else:
                tri([(-5, -8.5), (-5, 8.5), (9, 0)])
        elif name == "next":
            tri([(-9, -6), (-9, 6), (-1, 0)])
            tri([(0, -6), (0, 6), (8, 0)])
        elif name == "prev":
            tri([(9, -6), (9, 6), (1, 0)])
            tri([(0, -6), (0, 6), (-8, 0)])
        elif name == "page_dash":  # 2x2 grid
            p.setBrush(GRAY)
            for dx in (-5.5, 1):
                for dy in (-5.5, 1):
                    p.drawRoundedRect(QRectF(cx + dx, cy + dy, 4.5, 4.5), 1.2, 1.2)
        elif name == "page_media":
            self.text(p, rect, "♫", 16, GRAY, align=Qt.AlignCenter)
        elif name == "video":  # little screen with a play triangle
            p.setPen(QPen(GRAY, 1.6))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(cx - 8, cy - 6, 16, 12), 3, 3)
            p.setPen(Qt.NoPen)
            p.setBrush(GRAY)
            tri([(-2.5, -3.5), (-2.5, 3.5), (3.5, 0)])
        elif name == "spotify":
            self.draw_spotify_logo(p, cx, cy, 9)
        elif name in ("shuffle", "repeat"):
            i = self.info or {}
            active = bool(i.get("shuffle")) if name == "shuffle" else bool(i.get("repeat"))
            usable = i.get("can_shuffle" if name == "shuffle" else "can_repeat") or is_spotify(i)
            color = SPOTIFY_GREEN if active else (GRAY if usable else DIM)
            pen = QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            if name == "shuffle":
                p.drawLine(QPointF(cx - 8, cy + 5), QPointF(cx + 5, cy - 5))
                p.drawLine(QPointF(cx - 8, cy - 5), QPointF(cx + 5, cy + 5))
                p.setPen(Qt.NoPen)
                p.setBrush(color)
                tri([(4, -8.5), (4, -1.5), (9, -5)])
                tri([(4, 1.5), (4, 8.5), (9, 5)])
            else:
                p.drawRoundedRect(QRectF(cx - 8, cy - 5, 16, 10), 4, 4)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(0, 0, 0))
                p.drawRect(QRectF(cx - 1, cy - 7, 4, 4))  # gap in the loop for the arrow
                p.setBrush(color)
                tri([(-1, -8.5), (-1, -1.5), (4, -5)])
                if i.get("repeat") == 1:  # repeat one
                    p.setBrush(QColor(0, 0, 0))
                    p.drawEllipse(QPointF(cx + 8, cy + 5), 5, 5)
                    self.text(p, QRectF(cx + 3, cy, 10, 10), "1", 8, color, QFont.Bold, Qt.AlignCenter)
            if active:
                p.setPen(Qt.NoPen)
                p.setBrush(SPOTIFY_GREEN)
                p.drawEllipse(QPointF(cx, cy + 12), 1.8, 1.8)

    def draw_spotify_logo(self, p, cx, cy, r=9):
        p.setPen(Qt.NoPen)
        p.setBrush(SPOTIFY_GREEN)
        p.drawEllipse(QPointF(cx, cy), r, r)
        black = QColor(0, 0, 0)
        for w, y, pen_w in ((r * 1.25, -r * 0.32, r * 0.2), (r * 1.0, r * 0.05, r * 0.17), (r * 0.75, r * 0.4, r * 0.15)):
            p.setPen(QPen(black, pen_w, Qt.SolidLine, Qt.RoundCap))
            p.setBrush(Qt.NoBrush)
            p.drawArc(QRectF(cx - w / 2 - r * 0.05, cy + y, w, w * 0.7), 35 * 16, 110 * 16)

    def chip(self, p, rect, label, name, tint=None):
        hov = self.hovered(rect)
        base = tint if tint is not None else QColor(255, 255, 255)
        bg = QColor(base.red(), base.green(), base.blue(), (70 if hov else 45) if tint else (34 if hov else 20))
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        self.text(p, rect, label, 12, tint if tint else WHITE, QFont.DemiBold, Qt.AlignCenter)
        self.buttons.append((rect, name))
        self.btn_labels[name] = label

    # ---- opened panel: header, dock, cards -------------------------------- #
    def panel_titles(self):
        date = QDate.currentDate().toString("dddd, d MMM")
        n = len(self.shelf)
        titles = {
            "expanded_home": ("Home", date),
            "expanded_system": ("System", "Power · Network · Audio"),
            "expanded_media": ("Music", "Spotify" if is_spotify(self.info) else "Now playing"),
            "expanded_video": ("Video", "Spotify Canvas"),
            "expanded_yt": ("Video", "YouTube"),
            "expanded_calendar": ("Calendar", date),
            "expanded_shelf": ("File Shelf", f"{n} file{'s' if n != 1 else ''}" if n else "Parked files"),
            "expanded_clipboard": ("Clipboard", f"{len(self.clips.items)} items"),
            "expanded_notes": ("Notes", f"{len(self.notes.notes)} note{'s' if len(self.notes.notes) != 1 else ''}"),
            "expanded_links": ("Links", "Quick bookmarks"),
            "expanded_timers": ("Timers", "Focus & intervals"),
            "expanded_clock": ("Clock", "Local Time & Date"),
            "expanded_units": ("Units", "Conversion"),
            "expanded_weather": ("Weather", self.settings.get("weather", {}).get("label") or "Forecast"),
            "expanded_message": ("Message", "Island banner"),
            "expanded_drop": ("Phone Drop", "Send files over Wi-Fi"),
            "expanded_camera": ("Camera", "On" if self.cam_feed.camera else "Off"),
            "expanded_ocr": ("Screen Text", "Copy text from anywhere"),
            "expanded_phone": ("Phone", "Through Phone Link"),
            "expanded_dev": ("Developer", os.path.basename(self.settings.get("dev_folder", "")) or "This PC"),
            "expanded_screentime": ("Screen Time", QDate.currentDate().toString("ddd, d MMM")),
            "expanded_converter": ("File Converter", "Files"),
            "expanded_analytics": ("Analytics", "Your site"),
            "expanded_revenue": ("Revenue", "Sales"),
            "expanded_aicoding": ("AI Coding", "Claude Code · Today"),
            "expanded_deck": ("Phone Deck", "On" if self.deck else "Off"),
            "expanded_calculator": ("Calculator", "Enter keeps it"),
        }
        state = "expanded_" + self.addtools_from if self.state == "expanded_addtools" else self.state
        return titles.get(state, titles.get("expanded_home"))

    def draw_panel_frame(self, p, r):
        cy = r.top() + 24
        x = r.left() + 18
        if self.logo is not None:
            p.drawPixmap(QRectF(x, cy - 11, 22, 22), self.logo, QRectF(self.logo.rect()))
        x += 32
        title, sub = self.panel_titles()
        self.text(p, QRectF(x, cy - 11, 120, 22), title, 15, WHITE, QFont.Bold)
        x += QFontMetrics(font(15, QFont.Bold)).horizontalAdvance(title) + 14
        if self.state == "expanded_calendar":
            self.draw_calendar_header(p, x, cy)
            sub = ""
        else:
            p.setPen(QPen(QColor(255, 255, 255, 40), 1))
            p.drawLine(QPointF(x, cy - 9), QPointF(x, cy + 9))
        right = r.right() - 18
        self.header_button(p, right - 9, cy, "collapse")
        self.header_button(p, right - 43, cy, "open_settings")
        p.setPen(QPen(QColor(255, 255, 255, 40), 1))
        p.drawLine(QPointF(right - 66, cy - 9), QPointF(right - 66, cy + 9))
        bat_right = right - 80
        if self.battery:
            self.draw_battery_icon(p, bat_right, cy, 24, 12)
            self.text(p, QRectF(bat_right - 79, cy - 10, 46, 20), f"{int(self.battery.percent)}%", 13, WHITE,
                      QFont.DemiBold, Qt.AlignRight | Qt.AlignVCenter)
            bat_right -= 80
        label = "Done" if self.dock_editing else "Edit"
        pill = QRectF(bat_right - 50, cy - 12, 50, 24)
        hov = self.hovered(pill)
        p.setPen(Qt.NoPen)
        p.setBrush(WHITE if self.dock_editing else QColor(255, 255, 255, 40 if hov else 22))
        p.drawRoundedRect(pill, 12, 12)
        self.text(p, pill, label, 12, QColor(0, 0, 0) if self.dock_editing else WHITE, QFont.DemiBold, Qt.AlignCenter)
        self.buttons.append((pill, "dock_edit"))
        bat_right -= 62
        self.text(p, QRectF(x + 14, cy - 10, max(0.0, bat_right - x - 18), 20), sub, 14, GRAY)

        # dock
        items = [(k, label) for k, label in DOCK if k in self.pages()]
        size, gap = 36, 10
        w = len(items) * size + (len(items) - 1) * gap + 16 + 2 * gap + 1 + size   # + divider and the More tools button
        if w > r.width() - 24:   # many tools: tighten the gaps, then shrink the buttons
            gap = max(4.0, gap - (w - r.width() + 24) / (len(items) + 1))
            w = len(items) * size + (len(items) - 1) * gap + 16 + 2 * gap + 1 + size
            if w > r.width() - 24:
                size = max(26.0, (r.width() - 24 - 16 - (len(items) + 1) * gap - 1) / (len(items) + 1))
                w = len(items) * size + (len(items) - 1) * gap + 16 + 2 * gap + 1 + size
        if w > r.width() - 24:   # still too many (narrow video panel): show the stretch around the open page
            fit = max(1, int((r.width() - 24 - 16 - 2 * gap - 1 - size + gap) // (size + gap)))
            keys = [k for k, _ in items]
            at = keys.index(self.page_group()) if self.page_group() in keys else 0
            start = max(0, min(len(items) - fit, at - fit // 2))
            items = items[start:start + fit]
            w = len(items) * size + (len(items) - 1) * gap + 16 + 2 * gap + 1 + size
        cap = QRectF(r.center().x() - w / 2, r.bottom() - 8 - 48, w, 48)
        p.setPen(QPen(QColor(255, 255, 255, 16), 1))
        p.setBrush(QColor(255, 255, 255, 14))
        p.drawRoundedRect(cap, 24, 24)
        cur = self.page_group()
        tip = None
        for n, (key, label) in enumerate(items):
            cx = cap.left() + 8 + size / 2 + n * (size + gap)
            rect = QRectF(cx - size / 2, cap.center().y() - size / 2, size, size)
            hov = self.hovered(rect)
            # magnify: the icon under the mouse grows and lifts, its neighbours a little
            near = cap.adjusted(0, -12, 0, 0).contains(self.cursor_local) and not self.dock_editing
            want = max(0.0, 1 - abs(self.cursor_local.x() - cx) / (1.3 * (size + gap))) if near else 0.0
            lift = self.dock_lift.get(key, 0.0)
            lift += (want - lift) * 0.22
            self.dock_lift[key] = lift
            pop = min(1.0, max(0.0, (self.now - self.dock_open_at - n * 0.035) / 0.38))
            pop = 1.0 if self.reduce_motion else 1 + 2.7 * (pop - 1) ** 3 + 1.7 * (pop - 1) ** 2   # ease-out-back
            el = self.now - self.dock_bounce[1]
            hop = 9 * abs(math.sin(el * math.pi * 2.4)) * (1 - el / 0.75) \
                if self.dock_bounce[0] == key and el < 0.75 and not self.reduce_motion else 0
            s_ = (size - 4) * (1 + 0.2 * lift) * pop
            base = rect.top() + 1 + (size - 4)
            icon = QRectF(cx - s_ / 2, base - s_ - 5 * lift - hop, s_, s_)
            p.setOpacity(min(1.0, max(0.0, pop)))
            if key != cur and not hov and not self.dock_editing:
                p.setOpacity(p.opacity() * 0.82)
            if self.dock_editing and key != "home":
                p.save()
                p.translate(icon.center())
                p.rotate(2.2 * math.sin(self.now * 18 + n * 1.7))
                p.translate(-icon.center())
                self.draw_app_icon(p, key, icon)
                p.restore()
                p.setPen(QPen(QColor(0, 0, 0), 1.5))
                p.setBrush(QColor(110, 110, 115))
                badge = QPointF(icon.left() + 1, icon.top() + 1)
                p.drawEllipse(badge, 7, 7)
                p.setPen(QPen(WHITE, 1.8, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(badge.x() - 3, badge.y()), QPointF(badge.x() + 3, badge.y()))
            else:
                self.draw_app_icon(p, key, icon)
            p.setOpacity(1.0)
            if key == cur:   # the open page: a small dot under its icon
                p.setPen(Qt.NoPen)
                p.setBrush(WHITE)
                p.drawEllipse(QPointF(cx, cap.bottom() - 4), 1.8, 1.8)
            self.buttons.append((rect, "page:" + key))
            if hov:
                tip = (cx, ("Remove " if self.dock_editing and key != "home" else "") + label)
        dx = cap.right() - 8 - size - gap
        p.setPen(QPen(QColor(255, 255, 255, 40), 1))
        p.drawLine(QPointF(dx, cap.center().y() - 10), QPointF(dx, cap.center().y() + 10))
        cx = cap.right() - 8 - size / 2
        rect = QRectF(cx - size / 2, cap.center().y() - size / 2, size, size)
        hov, open_ = self.hovered(rect), self.page == "addtools"
        p.setPen(Qt.NoPen)
        if open_ or hov:
            p.setBrush(WHITE if open_ else QColor(255, 255, 255, 30))
            p.drawEllipse(rect)
        self.draw_glyph(p, "collapse" if open_ else "plus", cx, rect.center().y(), QColor(0, 0, 0) if open_ else GRAY)
        self.buttons.append((rect, "dock_more"))
        if hov:
            tip = (cx, "Close" if open_ else "More tools")
        if tip:  # little label above the hovered dock icon
            fm = QFontMetrics(font(12))
            tw = fm.horizontalAdvance(tip[1]) + 18
            box = QRectF(tip[0] - tw / 2, cap.top() - 30, tw, 24)
            p.setPen(QPen(QColor(255, 255, 255, 30), 1))
            p.setBrush(QColor(28, 28, 30))
            p.drawRoundedRect(box, 12, 12)
            self.text(p, box, tip[1], 12, WHITE, align=Qt.AlignCenter)

    def draw_calendar_header(self, p, x, cy):
        """Month title, ‹ ›, Agenda/Month switch, + and ··· for the Calendar page."""
        cal = self.page_windows.get("calendar")
        d = cal.header_month() if cal else QDate.currentDate()
        view = cal.view if cal else self.settings.get("calendar_view", "agenda")
        month = QLocale.system().standaloneMonthName(d.month())
        self.text(p, QRectF(x, cy - 11, 140, 22), month, 15, WHITE, QFont.Bold)
        x += QFontMetrics(font(15, QFont.Bold)).horizontalAdvance(month) + 5
        self.text(p, QRectF(x, cy - 11, 60, 22), str(d.year()), 15, GRAY)
        x += QFontMetrics(font(15)).horizontalAdvance(str(d.year())) + 14
        self.header_button(p, x + 12, cy, "cal_prev")
        self.header_button(p, x + 40, cy, "cal_next")
        x += 62
        seg = QRectF(x, cy - 15, 138, 30)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 18))
        p.drawRoundedRect(seg, 15, 15)
        for n, (key, text) in enumerate((("agenda", "Agenda"), ("month", "Month"))):
            half = QRectF(seg.left() + 3 + n * 66, seg.top() + 3, 66, seg.height() - 6)
            if key == view:
                p.setBrush(QColor(255, 255, 255, 46))
                p.drawRoundedRect(half, 12, 12)
            elif self.hovered(half):
                p.setBrush(QColor(255, 255, 255, 14))
                p.drawRoundedRect(half, 12, 12)
            self.text(p, half, text, 12, WHITE if key == view else GRAY, QFont.DemiBold if key == view else QFont.Normal,
                      Qt.AlignCenter)
            self.buttons.append((half, "cal_view:" + key))
        x = seg.right() + 10
        for name in ("cal_add", "cal_more"):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 18))
            p.drawEllipse(QRectF(x, cy - 14, 28, 28))
            self.header_button(p, x + 14, cy, name)
            x += 34

    def header_button(self, p, cx, cy, name):
        rect = QRectF(cx - 14, cy - 14, 28, 28)
        if self.hovered(rect):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 28))
            p.drawEllipse(rect)
        self.draw_glyph(p, name, cx, cy, WHITE if self.hovered(rect) else GRAY)
        self.buttons.append((rect, name))

    def draw_glyph(self, p, key, cx, cy, color, s=1.0):
        """Small line icons for the dock, header and card titles (drawn around cx, cy)."""
        p.save()
        p.translate(cx, cy)
        p.scale(s, s)
        p.setPen(QPen(color, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        pt = QPointF
        if key == "camera":
            p.drawRoundedRect(QRectF(-8.5, -5, 17, 12), 3, 3)
            p.drawEllipse(pt(0, 1), 3.4, 3.4)
            p.drawLine(pt(-3, -5), pt(-1.8, -7.5))
            p.drawLine(pt(-1.8, -7.5), pt(1.8, -7.5))
            p.drawLine(pt(1.8, -7.5), pt(3, -5))
        elif key == "ocr":   # scan corners around two lines of text
            for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                p.drawPolyline(QPolygonF([pt(8 * sx, 3.5 * sy), pt(8 * sx, 7.5 * sy), pt(4 * sx, 7.5 * sy)]))
            p.drawLine(pt(-4, -2), pt(4, -2))
            p.drawLine(pt(-4, 2), pt(1.5, 2))
        elif key == "phone":
            p.drawRoundedRect(QRectF(-5, -8.5, 10, 17), 2.5, 2.5)
            p.drawLine(pt(-1.5, 5.5), pt(1.5, 5.5))
        elif key == "dev":   # </>
            p.drawPolyline(QPolygonF([pt(-4, -5), pt(-8.5, 0), pt(-4, 5)]))
            p.drawPolyline(QPolygonF([pt(4, -5), pt(8.5, 0), pt(4, 5)]))
            p.drawLine(pt(1.8, -7), pt(-1.8, 7))
        elif key == "home":
            p.drawPolyline(QPolygonF([pt(-7.5, -0.5), pt(0, -7.5), pt(7.5, -0.5)]))
            p.drawPolyline(QPolygonF([pt(-5.5, -2), pt(-5.5, 7), pt(5.5, 7), pt(5.5, -2)]))
            p.drawLine(pt(-1.5, 7), pt(-1.5, 3))
            p.drawLine(pt(-1.5, 3), pt(1.5, 3))
            p.drawLine(pt(1.5, 3), pt(1.5, 7))
        elif key == "system":
            p.drawRoundedRect(QRectF(-5.5, -5.5, 11, 11), 2, 2)
            p.drawRect(QRectF(-2, -2, 4, 4))
            for k in (-2.5, 2.5):
                p.drawLine(pt(k, -5.5), pt(k, -8.5))
                p.drawLine(pt(k, 5.5), pt(k, 8.5))
                p.drawLine(pt(-5.5, k), pt(-8.5, k))
                p.drawLine(pt(5.5, k), pt(8.5, k))
        elif key == "media":
            p.drawLine(pt(-2, 5), pt(-2, -7))
            p.drawLine(pt(-2, -7), pt(6, -8.5))
            p.drawLine(pt(6, -8.5), pt(6, 3.5))
            p.setBrush(color)
            p.drawEllipse(pt(-4.5, 5.5), 2.8, 2.3)
            p.drawEllipse(pt(3.5, 4), 2.8, 2.3)
        elif key == "calendar":
            p.drawRoundedRect(QRectF(-7, -5.5, 14, 13), 2.5, 2.5)
            p.drawLine(pt(-7, -1.5), pt(7, -1.5))
            p.drawLine(pt(-3.5, -8), pt(-3.5, -4))
            p.drawLine(pt(3.5, -8), pt(3.5, -4))
        elif key == "shelf":
            path = QPainterPath(pt(-7.5, 6))
            for x, y in ((-7.5, -6), (-2.5, -6), (-0.5, -3.5), (7.5, -3.5), (7.5, 6), (-7.5, 6)):
                path.lineTo(x, y)
            p.drawPath(path)
            p.drawLine(pt(-7.5, -0.5), pt(7.5, -0.5))
        elif key == "clipboard":
            p.drawRoundedRect(QRectF(-6, -6, 12, 14), 2, 2)
            p.drawRoundedRect(QRectF(-3, -8.5, 6, 4), 1.2, 1.2)
            for y in (0, 3.5):
                p.drawLine(pt(-3, y), pt(3, y))
        elif key == "notes":
            path = QPainterPath(pt(-7, -7))
            for x, y in ((7, -7), (7, 2), (2, 7), (-7, 7), (-7, -7)):
                path.lineTo(x, y)
            p.drawPath(path)
            p.drawPolyline(QPolygonF([pt(2, 7), pt(2, 2), pt(7, 2)]))
        elif key == "links":
            for sx in (-1, 1):
                p.drawRoundedRect(QRectF(-8.5 if sx < 0 else 0.5, -3.5, 8, 7), 3.5, 3.5)
            p.drawLine(pt(-3, 0), pt(3, 0))
        elif key == "pets":   # a paw
            p.drawEllipse(QRectF(-4.5, -0.5, 9, 7.5))
            for dx, dy in ((-6.5, -3.5), (-2.3, -7.5), (2.3, -7.5), (6.5, -3.5)):
                p.drawEllipse(QPointF(dx, dy), 1.6, 1.9)
        elif key == "gaming":
            p.drawRoundedRect(QRectF(-9, -5, 18, 11), 5, 5)
            p.drawLine(pt(-5, 0.5), pt(-1, 0.5))
            p.drawLine(pt(-3, -1.5), pt(-3, 2.5))
            p.drawPoint(pt(4, -0.5))
            p.drawPoint(pt(5.5, 1.5))
        elif key == "keys":
            p.drawRoundedRect(QRectF(-9, -6, 18, 12), 2.5, 2.5)
            for x in (-5, -1, 3):
                p.drawPoint(pt(x, -2))
            p.drawLine(pt(-4, 2.5), pt(4, 2.5))
        elif key == "tools":
            p.drawPolyline(QPolygonF([pt(2, -9), pt(-5, 1), pt(0, 1), pt(-2, 9), pt(5, -1), pt(0, -1), pt(2, -9)]))
        elif key == "stream":
            p.drawEllipse(QRectF(-2, -2, 4, 4))
            for r in (6, 10):
                p.drawArc(QRectF(-r, -r, 2 * r, 2 * r), -40 * 16, 80 * 16)
                p.drawArc(QRectF(-r, -r, 2 * r, 2 * r), 140 * 16, 80 * 16)
        elif key == "mic":
            p.drawRoundedRect(QRectF(-3.5, -9, 7, 12), 3.5, 3.5)
            p.drawArc(QRectF(-6.5, -5, 13, 11), 200 * 16, 140 * 16)
            p.drawLine(pt(0, 6), pt(0, 9))
        elif key == "widgets":
            p.drawArc(QRectF(-8, -6, 16, 16), 20 * 16, 140 * 16)
            p.drawLine(pt(0, 2), pt(4, -2))
        elif key == "panels":
            for x, y in ((-7, -7), (1, -7), (-7, 1), (1, 1)):
                p.drawRoundedRect(QRectF(x, y, 6, 6), 1.5, 1.5)
        elif key == "taskbar":
            p.drawRoundedRect(QRectF(-8, -7, 16, 14), 3, 3)
            p.drawLine(pt(-8, 3), pt(8, 3))
        elif key == "eye":
            eye = QPainterPath(pt(-8, 0))
            eye.quadTo(pt(0, -8.5), pt(8, 0))
            eye.quadTo(pt(0, 8.5), pt(-8, 0))
            p.drawPath(eye)
            p.drawEllipse(pt(0, 0), 2.6, 2.6)
        elif key == "focus":
            p.drawEllipse(pt(0, 1), 6.5, 6.5)
            p.drawLine(pt(0, 1), pt(0, -2.5))
            p.drawLine(pt(-2, -7.5), pt(2, -7.5))
        elif key == "wifi":
            for rad in (8.5, 5.5):
                p.drawArc(QRectF(-rad, -rad + 4, 2 * rad, 2 * rad), 45 * 16, 90 * 16)
            p.setBrush(color)
            p.drawEllipse(pt(0, 4), 1.4, 1.4)
        elif key == "battery":
            p.drawRoundedRect(QRectF(-8, -4.5, 14, 9), 2, 2)
            p.drawLine(pt(8, -1.5), pt(8, 1.5))
        elif key == "volume":
            p.drawPolygon(QPolygonF([pt(-7, -2.5), pt(-4, -2.5), pt(0, -6), pt(0, 6), pt(-4, 2.5), pt(-7, 2.5)]))
            p.drawArc(QRectF(-3, -5, 8, 10), -50 * 16, 100 * 16)
        elif key == "open_settings":
            p.drawEllipse(pt(0, 0), 2.6, 2.6)
            p.drawEllipse(pt(0, 0), 6, 6)
            for k in range(8):
                a = k * math.pi / 4
                p.drawLine(pt(6 * math.cos(a), 6 * math.sin(a)), pt(8 * math.cos(a), 8 * math.sin(a)))
        elif key == "clock":
            p.drawEllipse(pt(0, 0), 7.5, 7.5)
            p.drawPolyline(QPolygonF([pt(0, -4.5), pt(0, 0), pt(3.5, 2)]))
        elif key == "units":
            p.drawRoundedRect(QRectF(-8.5, -4, 17, 8), 1.5, 1.5)
            for k, x in enumerate((-5, -2, 1, 4)):
                p.drawLine(pt(x, -4), pt(x, -1.5 if k % 2 else 0))
        elif key == "weather":
            p.drawEllipse(pt(-3, -3), 3.5, 3.5)
            path = QPainterPath(pt(-6, 7))
            path.cubicTo(pt(-9, 7), pt(-9, 2), pt(-5, 2.5))
            path.cubicTo(pt(-4, -1.5), pt(3, -2), pt(4, 2))
            path.cubicTo(pt(9, 1.5), pt(9, 7), pt(5, 7))
            path.lineTo(pt(-6, 7))
            p.setBrush(WHITE if color == QColor(0, 0, 0) else QColor(0, 0, 0))
            p.drawPath(path)
        elif key == "screentime":
            for x, h in ((-5, 6), (0, 12), (5, 9)):
                p.drawLine(pt(x, 7), pt(x, 7 - h))
        elif key == "message":
            p.drawRoundedRect(QRectF(-8, -6, 16, 12), 3, 3)
            p.drawLine(pt(-4.5, -1.5), pt(4.5, -1.5))
            p.drawLine(pt(-4.5, 2), pt(1.5, 2))
        elif key == "drop":
            p.drawRoundedRect(QRectF(-5, -8.5, 10, 17), 2.5, 2.5)
            p.drawLine(pt(-1.5, 6), pt(1.5, 6))
        elif key == "calculator":
            p.drawRoundedRect(QRectF(-6.5, -8.5, 13, 17), 2.5, 2.5)
            p.drawRoundedRect(QRectF(-4, -6, 8, 4), 1, 1)
            for gx in (-3, 0, 3):
                for gy in (1.5, 5):
                    p.drawPoint(pt(gx, gy))
        elif key == "deck":   # phone with a trackpad and two buttons
            p.drawRoundedRect(QRectF(-5.5, -8.5, 11, 17), 2.5, 2.5)
            p.drawRoundedRect(QRectF(-3.2, -5.5, 6.4, 6.5), 1, 1)
            p.drawLine(pt(-3.2, 4), pt(-0.8, 4))
            p.drawLine(pt(0.8, 4), pt(3.2, 4))
        elif key == "converter":   # two arrows swapping
            p.drawLine(pt(-7, -3), pt(6, -3))
            p.drawPolyline(QPolygonF([pt(3, -6.5), pt(6.5, -3), pt(3, 0.5)]))
            p.drawLine(pt(7, 3.5), pt(-6, 3.5))
            p.drawPolyline(QPolygonF([pt(-3, 0), pt(-6.5, 3.5), pt(-3, 7)]))
        elif key == "analytics":   # rising trend line
            p.drawPolyline(QPolygonF([pt(-8, 5), pt(-3, -0.5), pt(1, 3), pt(7.5, -5)]))
            p.drawPolyline(QPolygonF([pt(3.5, -5.5), pt(7.5, -5), pt(7.5, -1)]))
        elif key == "revenue":   # banknote
            p.drawRoundedRect(QRectF(-8.5, -5, 17, 10), 2, 2)
            p.drawEllipse(pt(0, 0), 2.5, 2.5)
            p.drawLine(pt(-5.5, 0), pt(-5, 0))
            p.drawLine(pt(5, 0), pt(5.5, 0))
        elif key == "aicoding":   # Claude-style burst
            for k in range(6):
                a = k * math.pi / 6
                p.drawLine(pt(-7.5 * math.cos(a), -7.5 * math.sin(a)), pt(7.5 * math.cos(a), 7.5 * math.sin(a)))
        elif key == "water":
            path = QPainterPath(pt(0, -8))
            path.cubicTo(pt(3, -3), pt(6, 0), pt(6, 3))
            path.cubicTo(pt(6, 6.5), pt(3.3, 8.5), pt(0, 8.5))
            path.cubicTo(pt(-3.3, 8.5), pt(-6, 6.5), pt(-6, 3))
            path.cubicTo(pt(-6, 0), pt(-3, -3), pt(0, -8))
            p.drawPath(path)
        elif key == "hourglass":
            p.drawLine(pt(-5.5, -8), pt(5.5, -8))
            p.drawLine(pt(-5.5, 8), pt(5.5, 8))
            p.drawPolyline(QPolygonF([pt(-4.5, -8), pt(-4.5, -5), pt(4.5, 5), pt(4.5, 8)]))
            p.drawPolyline(QPolygonF([pt(4.5, -8), pt(4.5, -5), pt(-4.5, 5), pt(-4.5, 8)]))
        elif key in ("stopwatch", "timers"):
            p.drawEllipse(pt(0, 1.5), 6.5, 6.5)
            p.drawLine(pt(0, 1.5), pt(2.5, -1.5))
            p.drawLine(pt(-2, -7.5), pt(2, -7.5))
            p.drawLine(pt(0, -7.5), pt(0, -5))
        elif key == "reset":
            p.drawArc(QRectF(-6.5, -6.5, 13, 13), 100 * 16, 290 * 16)
            p.drawPolyline(QPolygonF([pt(-4.5, -9), pt(-1.5, -6.3), pt(-4.5, -3.5)]))
        elif key == "skip":
            p.setBrush(color)
            p.drawPolygon(QPolygonF([pt(-5, -6), pt(-5, 6), pt(3, 0)]))
            p.drawLine(pt(5.5, -6), pt(5.5, 6))
        elif key == "flag":
            p.drawLine(pt(-5, 8), pt(-5, -8))
            p.drawPolygon(QPolygonF([pt(-5, -8), pt(6, -5), pt(-5, -1)]))
        elif key == "minus":
            p.drawLine(pt(-6.5, 0), pt(6.5, 0))
        elif key in ("plus", "cal_add"):
            p.drawLine(pt(0, -6.5), pt(0, 6.5))
            p.drawLine(pt(-6.5, 0), pt(6.5, 0))
        elif key == "cal_prev":
            p.drawPolyline(QPolygonF([pt(2.5, -5), pt(-2.5, 0), pt(2.5, 5)]))
        elif key == "cal_next":
            p.drawPolyline(QPolygonF([pt(-2.5, -5), pt(2.5, 0), pt(-2.5, 5)]))
        elif key == "cal_more":
            p.setBrush(color)
            p.setPen(Qt.NoPen)
            for k in (-5, 0, 5):
                p.drawEllipse(pt(k, 0), 1.4, 1.4)
        elif key == "collapse":
            p.drawLine(pt(-5.5, -5.5), pt(5.5, 5.5))
            p.drawLine(pt(-5.5, 5.5), pt(5.5, -5.5))
        p.restore()

    def card(self, p, rect, title, glyph):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 30 if self.hovered(rect) and title in self.card_links else 18))
        p.drawPath(smooth_rect_path(rect, 16))
        self.draw_glyph(p, glyph, rect.left() + 22, rect.top() + 20, DIM, 0.75)
        self.text(p, QRectF(rect.left() + 34, rect.top() + 11, rect.width() - 50, 18), title.upper(), 11, GRAY,
                  QFont.DemiBold)

    card_links = ("Now playing", "System", "Up next", "Clipboard", "Notes", "Focus")

    def draw_ring(self, p, c, rad, frac, color, label):
        ring = QRectF(c.x() - rad, c.y() - rad, 2 * rad, 2 * rad)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 30), 4.5, Qt.SolidLine, Qt.RoundCap))
        p.drawEllipse(ring)
        p.setPen(QPen(color, 4.5, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(ring, 90 * 16, -int(360 * 16 * max(0.0, min(1.0, frac))))
        self.text(p, ring, label, 12, WHITE, QFont.DemiBold, Qt.AlignCenter)

    def draw_spark(self, p, rect, values, color, top=None):
        vals = list(values)
        top = top or max(max(vals), 1e-9)
        if len(vals) < 2:
            return
        step = rect.width() / (len(vals) - 1)
        pts = [QPointF(rect.left() + i * step, rect.bottom() - rect.height() * min(1.0, v / top))
               for i, v in enumerate(vals)]
        area = QPainterPath(QPointF(rect.left(), rect.bottom()))
        for q in pts:
            area.lineTo(q)
        area.lineTo(rect.right(), rect.bottom())
        g = QLinearGradient(0, rect.top(), 0, rect.bottom())
        g.setColorAt(0, QColor(color.red(), color.green(), color.blue(), 70))
        g.setColorAt(1, QColor(color.red(), color.green(), color.blue(), 0))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawPath(area)
        p.setPen(QPen(color, 1.4))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline(QPolygonF(pts))

    def round_button(self, p, cx, cy, name, size=40, fill=None):
        rect = QRectF(cx - size / 2, cy - size / 2, size, size)
        p.setPen(Qt.NoPen)
        p.setBrush(fill or QColor(255, 255, 255, 46 if self.hovered(rect) else 28))
        p.drawEllipse(rect)
        self.buttons.append((rect, name))
        return rect

    def grid(self, L, cols, rows):
        gap, top = 10, 4
        cw = (L.width() - 24 - gap * (cols - 1)) / cols
        ch = (L.height() - DOTS_H - top - 6 - gap * (rows - 1)) / rows
        return [QRectF(L.left() + 12 + c * (cw + gap), L.top() + top + rw * (ch + gap), cw, ch)
                for rw in range(rows) for c in range(cols)]

    def draw_expanded_clipboard(self, p, L):
        pass   # drawn by ClipboardPage (pages.py) once the panel settles

    draw_expanded_notes = draw_expanded_links = draw_expanded_clock = draw_expanded_units = \
        draw_expanded_weather = draw_expanded_message = draw_expanded_drop = draw_expanded_shelf = draw_expanded_calendar = draw_expanded_addtools = draw_expanded_clipboard
    draw_expanded_deck = draw_expanded_calculator = draw_expanded_clipboard
    draw_expanded_converter = draw_expanded_analytics = draw_expanded_revenue = draw_expanded_aicoding = draw_expanded_clipboard

    def draw_expanded_home(self, p, L):
        keys = [k for k in self.settings.get("home_widgets", HOME_DEFAULT) if k in HOME_WIDGETS][:6]
        if not keys:
            self.text(p, QRectF(L.left(), L.top() + 60, L.width(), 24), "No widgets on Home", 16, WHITE,
                      QFont.DemiBold, align=Qt.AlignCenter)
            self.chip(p, QRectF(L.center().x() - 64, L.top() + 100, 128, 26), "Add widgets", "open_settings_widgets")
            return
        n = len(keys)
        cols = 2 if n == 4 else min(3, n)
        links = []
        for key, c in zip(keys, self.grid(L, cols, (n + cols - 1) // cols)):
            getattr(self, "home_" + key)(p, c, links)
        self.buttons += links   # last, so buttons inside a card win

    def home_media(self, p, c, links):
        self.card(p, c, "Now playing", "media")
        i = self.info
        if i:
            art = QRectF(c.left() + 16, c.top() + 38, 58, 58)
            self.draw_art(p, art, 12)
            tx, tw = art.right() + 12, c.right() - art.right() - 12 - 58
            self.text(p, QRectF(tx, c.top() + 40, tw, 20), i["title"], 14, WHITE, QFont.DemiBold, marquee=True,
                      fade_edges=False)
            self.text(p, QRectF(tx, c.top() + 60, tw, 18), i["artist"] or "Unknown artist", 12, GRAY)
            self.draw_bars(p, tx + 2 + 4 * 3 + 3 * 2.6, c.top() + 88, 9)
            self.round_button(p, c.right() - 34, c.top() + 66, "toggle", 42)
            p.save()
            p.translate(c.right() - 34, c.top() + 66)
            p.scale(0.75, 0.75)
            p.translate(-(c.right() - 34), -(c.top() + 66))
            self._icon_body(p, c.right() - 34, c.top() + 66, "toggle", QRectF())
            p.restore()
            links.append((c, "page:media"))
        else:
            self.text(p, QRectF(c.left() + 16, c.top() + 38, c.width() - 32, 24), "Nothing playing", 16, WHITE,
                      QFont.DemiBold)
            self.text(p, QRectF(c.left() + 16, c.top() + 62, c.width() - 32, 18), "Music from any app shows here",
                      12, GRAY)
            self.chip(p, QRectF(c.left() + 16, c.bottom() - 36, 112, 26), "Open Spotify", "spotify")

    def home_system(self, p, c, links):
        self.card(p, c, "System", "system")
        ram = psutil.virtual_memory().percent
        for n, (label, val) in enumerate((("CPU", self.cpu), ("RAM", ram), ("Disk", self.disk))):
            cx = c.left() + c.width() * (n + 0.5) / 3
            self.draw_ring(p, QPointF(cx, c.top() + 64), 22, val / 100, BLUE, f"{int(val)}%")
            self.text(p, QRectF(cx - 30, c.top() + 90, 60, 18), label, 11, GRAY, align=Qt.AlignCenter)
        links.append((c, "page:system"))

    def home_upnext(self, p, c, links):
        self.card(p, c, "Up next", "calendar")
        inner = QRectF(c.left() + 16, c.top() + 38, c.width() - 32, c.height() - 46)
        events = self.upcoming_events(1)
        if not self.settings.get("calendar_urls"):
            self.text(p, QRectF(inner.left(), inner.top(), inner.width(), 24), "No calendar yet", 16, WHITE,
                      QFont.DemiBold)
            self.chip(p, QRectF(inner.left(), c.bottom() - 36, 118, 26), "Add calendar", "open_settings_calendar")
        elif events:
            e = events[0]
            when = self.event_when(e)
            self.text(p, QRectF(inner.left(), inner.top(), inner.width(), 24), e["title"], 15, WHITE,
                      QFont.DemiBold, marquee=True, fade_edges=False)
            self.text(p, QRectF(inner.left(), inner.top() + 24, inner.width(), 18), self.event_span(e), 12, GRAY)
            self.text(p, QRectF(inner.left(), c.bottom() - 36, 120, 26), when, 13,
                      GREEN if when == "now" else WHITE, QFont.DemiBold)
            if e["link"]:
                self.join_button(p, QRectF(c.right() - 70, c.bottom() - 36, 54, 26), e["link"])
            links.append((c, "page:calendar"))
        else:
            self.text(p, QRectF(inner.left(), inner.top(), inner.width(), 24), "All clear", 16, WHITE,
                      QFont.DemiBold)
            self.text(p, QRectF(inner.left(), inner.top() + 24, inner.width(), 18), "Nothing else on your calendar",
                      12, GRAY)
            links.append((c, "page:calendar"))

    def home_focus(self, p, c, links):
        self.card(p, c, "Focus", "focus")
        if self.timer_end:
            big, sub, col = fmt_time(math.ceil(self.timer_left())), "Running", ORANGE
        else:
            big, sub, col = f"{self.timer_minutes:02d}:00", "Scroll to set minutes", WHITE
        self.text(p, QRectF(c.left() + 16, c.top() + 32, c.width() - 80, 38), big, 30, col, QFont.DemiBold)
        self.text(p, QRectF(c.left() + 16, c.top() + 68, c.width() - 80, 16), sub, 12, GRAY)
        bc = QPointF(c.right() - 36, c.bottom() - 34)
        self.round_button(p, bc.x(), bc.y(), "timer", 44)
        p.setPen(Qt.NoPen)
        p.setBrush(WHITE)
        if self.timer_end:
            p.drawRoundedRect(QRectF(bc.x() - 6, bc.y() - 6, 12, 12), 2, 2)
        else:
            p.drawPolygon(QPolygonF([QPointF(bc.x() - 4, bc.y() - 7), QPointF(bc.x() - 4, bc.y() + 7),
                                     QPointF(bc.x() + 7, bc.y())]))
        links.append((c, "page:timers"))
        sw = fmt_time(self.stopwatch_elapsed()) if self.stopwatch_start else "Stopwatch"
        self.chip(p, QRectF(c.left() + 16, c.bottom() - 34, 104, 24), sw, "stopwatch",
                  YELLOW if self.stopwatch_start else None)

    def home_clipboard(self, p, c, links):
        self.card(p, c, "Clipboard", "clipboard")
        last = self.clips.items[0] if self.clips.items else None
        if last is None:
            self.text(p, QRectF(c.left() + 16, c.top() + 36, c.width() - 32, 24), "Nothing copied yet", 15, WHITE,
                      QFont.DemiBold)
            self.text(p, QRectF(c.left() + 16, c.top() + 60, c.width() - 32, 18), "Copied items appear here", 12, GRAY)
        elif last["kind"] == "image":
            img = self.clip_thumb(last)
            if img is not None:
                self.draw_image(p, QRectF(c.left() + 16, c.top() + 38, 96, 60), 8, img, "clip:" + last["path"])
            self.text(p, QRectF(c.left() + 122, c.top() + 44, c.width() - 138, 20), "Image", 14, WHITE, QFont.DemiBold)
            self.text(p, QRectF(c.left() + 122, c.top() + 64, c.width() - 138, 18),
                      f"{last['w']} × {last['h']} · {ago(last['t'])}", 12, GRAY)
        else:
            p.setFont(font(13))
            p.setPen(WHITE)
            box = QRectF(c.left() + 16, c.top() + 36, c.width() - 32, 40)
            fm = QFontMetrics(font(13))
            body = fm.elidedText(" ".join(last["text"].split()), Qt.ElideRight, int(box.width() * 2 - 20))
            p.drawText(box, Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop, body)
            self.text(p, QRectF(c.left() + 16, c.bottom() - 30, c.width() - 32, 18),
                      ("Link · " if last["kind"] == "link" else "") + ago(last["t"]), 12, GRAY)
        links.append((c, "page:clipboard"))

    def home_notes(self, p, c, links):
        self.card(p, c, "Notes", "notes")
        note = self.notes.ordered()[0] if self.notes.notes else None
        self.text(p, QRectF(c.left() + 16, c.top() + 36, c.width() - 70, 24),
                  (note["title"] or "New note") if note else "No notes yet", 15, WHITE, QFont.DemiBold)
        sub = " ".join(note.get("text", "").split()) if note else "Jot something down"
        self.text(p, QRectF(c.left() + 16, c.top() + 60, c.width() - 32, 18), sub or "Empty note", 12, GRAY)
        if note:
            self.text(p, QRectF(c.left() + 16, c.bottom() - 30, c.width() - 70, 18), "Edited " + ago(note["updated"]),
                      12, DIM)
        nb = self.round_button(p, c.right() - 30, c.bottom() - 28, "new_note", 32)
        self.draw_glyph(p, "plus", nb.center().x(), nb.center().y(), WHITE, 0.8)
        links.append((c, "page:notes"))

    def home_weather(self, p, c, links):
        self.card(p, c, "Weather", "weather")
        path = os.path.join(os.path.dirname(SETTINGS_PATH), "weather.json")
        mtime = os.path.getmtime(path) if os.path.exists(path) else 0
        if getattr(self, "_wx", (None,))[0] != mtime:   # re-read only when the Weather page saved a new forecast
            self._wx = (mtime, load_json(path, {}))
        cfg, cache = self.settings.get("weather", {}), self._wx[1]
        d = cache.get("data") if cache.get("city") == cfg.get("city") else None
        links.append((c, "page:weather"))
        if not d:
            self.text(p, QRectF(c.left() + 16, c.top() + 38, c.width() - 32, 24), "No city yet", 16, WHITE,
                      QFont.DemiBold)
            self.text(p, QRectF(c.left() + 16, c.top() + 62, c.width() - 32, 18), "Pick one on the Weather tab", 12,
                      GRAY)
            return
        t = (lambda v: round(v * 9 / 5 + 32)) if cfg.get("unit") == "F" else round
        cur, day = d["current"], d["daily"]
        self.text(p, QRectF(c.left() + 16, c.top() + 32, c.width() - 32, 40), f"{t(cur['temperature_2m'])}°", 30,
                  WHITE, QFont.DemiBold)
        self.text(p, QRectF(c.left() + 16, c.top() + 70, c.width() - 32, 18), pages.wmo(cur["weather_code"])[0], 13,
                  WHITE)
        self.text(p, QRectF(c.left() + 16, c.bottom() - 30, c.width() - 32, 18),
                  f"{cfg.get('label') or cfg.get('city', '')}  ·  H {t(day['temperature_2m_max'][0])}°  "
                  f"L {t(day['temperature_2m_min'][0])}°", 12, GRAY)

    def home_clock(self, p, c, links):
        self.card(p, c, "Clock", "clock")
        self.text(p, QRectF(c.left() + 16, c.top() + 32, c.width() - 32, 40), self.clock_text(), 30, WHITE,
                  QFont.DemiBold)
        self.text(p, QRectF(c.left() + 16, c.top() + 70, c.width() - 32, 18),
                  QLocale.system().toString(QDate.currentDate(), "dddd d MMMM"), 13, GRAY)
        cities = self.settings.get("clock", {}).get("cities") or []
        if cities:
            zone = QTimeZone(cities[0].encode())
            now = QDateTime.currentDateTime().toTimeZone(zone)
            h24 = self.settings.get("clock", {}).get("h24")
            if h24 is None:
                h24 = "AP" not in QLocale.system().timeFormat(QLocale.ShortFormat).upper()
            city = cities[0].split("/")[-1].replace("_", " ")
            self.text(p, QRectF(c.left() + 16, c.bottom() - 30, c.width() - 32, 18),
                      f"{city}  {now.toString('HH:mm' if h24 else 'h:mm AP')}", 12, WHITE, QFont.DemiBold)
        links.append((c, "page:clock"))

    def home_battery(self, p, c, links):
        self.card(p, c, "Battery", "battery")
        b = self.battery
        if b is None:
            self.text(p, QRectF(c.left() + 16, c.top() + 38, c.width() - 32, 24), "No battery", 16, WHITE,
                      QFont.DemiBold)
            self.text(p, QRectF(c.left() + 16, c.top() + 62, c.width() - 32, 18), "This PC runs on mains power", 12,
                      GRAY)
        else:
            self.text(p, QRectF(c.left() + 16, c.top() + 32, c.width() - 32, 40), f"{int(b.percent)}%", 30, WHITE,
                      QFont.DemiBold)
            sub = ("Fully charged" if b.percent >= 100 else "Charging") if b.power_plugged else "On battery"
            self.text(p, QRectF(c.left() + 16, c.top() + 70, c.width() - 32, 18), sub, 13, GRAY)
            self.draw_level(p, QRectF(c.left() + 16, c.bottom() - 26, c.width() - 32, 8), b.percent / 100,
                            self.battery_color())
        links.append((c, "page:system"))

    def draw_expanded_system(self, p, L):
        cards = self.grid(L, 2, 2)
        # battery
        c = cards[0]
        self.card(p, c, "Battery", "battery")
        b = self.battery
        if b:
            self.text(p, QRectF(c.left() + 16, c.top() + 32, 100, 40), f"{int(b.percent)}%", 30, WHITE, QFont.DemiBold)
            if b.power_plugged:
                sub = "Fully charged" if b.percent >= 100 else "Charging"
            elif b.secsleft not in (psutil.POWER_TIME_UNKNOWN, psutil.POWER_TIME_UNLIMITED) and b.secsleft > 0:
                hrs, mins = divmod(int(b.secsleft) // 60, 60)
                sub = (f"{hrs}h {mins}m" if hrs else f"{mins}m") + " left"
            else:
                sub = "On battery"
            fm = QFontMetrics(font(30, QFont.DemiBold))
            self.text(p, QRectF(c.left() + 26 + fm.horizontalAdvance(f"{int(b.percent)}%"), c.top() + 44, 160, 20),
                      sub, 13, GRAY)
            bar = QRectF(c.left() + 16, c.bottom() - 28, c.width() - 32, 8)
            self.draw_level(p, bar, b.percent / 100, self.battery_color())
        else:
            self.text(p, QRectF(c.left() + 16, c.top() + 36, c.width() - 32, 30), "No battery", 20, WHITE,
                      QFont.DemiBold)
        # network
        c = cards[1]
        self.card(p, c, "Network", "wifi")
        online = self.ssid not in (None, "?")
        self.text(p, QRectF(c.left() + 16, c.top() + 30, c.width() - 32, 34), self.ssid if online else "Offline",
                  24, WHITE, QFont.DemiBold)
        self.text(p, QRectF(c.left() + 16, c.top() + 62, c.width() - 32, 16), "Wi‑Fi" if online else "", 12, GRAY)
        half = (c.width() - 32 - 16) / 2
        for k, (arrow, key, rate) in enumerate((("↓", "down", self.net_down), ("↑", "up", self.net_up))):
            x = c.left() + 16 + k * (half + 16)
            self.text(p, QRectF(x, c.bottom() - 30, 74, 20), f"{arrow} {fmt_rate(rate)}", 12, WHITE, QFont.DemiBold)
            self.draw_spark(p, QRectF(x + 78, c.bottom() - 32, half - 78, 20), self.hist[key], BLUE)
        # performance
        c = cards[2]
        self.card(p, c, "Performance", "system")
        col = (c.width() - 32) / 3
        ram = psutil.virtual_memory().percent
        for k, (label, val, key) in enumerate((("CPU", self.cpu, "cpu"), ("RAM", ram, "ram"), ("Disk", self.disk, None))):
            x = c.left() + 16 + k * col
            if k:
                p.setPen(QPen(QColor(255, 255, 255, 22), 1))
                p.drawLine(QPointF(x - 8, c.top() + 38), QPointF(x - 8, c.bottom() - 12))
            self.text(p, QRectF(x, c.top() + 32, col - 16, 30), f"{int(val)}%", 22, WHITE, QFont.DemiBold)
            self.text(p, QRectF(x, c.top() + 60, col - 16, 16), label + (" used" if key is None else ""), 11, GRAY)
            area = QRectF(x, c.bottom() - 30, col - 20, 18)
            if key:
                self.draw_spark(p, area, self.hist[key], BLUE, 100)
            else:
                self.draw_level(p, QRectF(area.left(), area.bottom() - 6, area.width(), 6), val / 100, BLUE)
        # volume
        c = cards[3]
        self.card(p, c, "Volume", "volume")
        if self.vol_level is None:
            self.text(p, QRectF(c.left() + 16, c.top() + 36, c.width() - 32, 30), "No audio device", 18, WHITE,
                      QFont.DemiBold)
            return
        self.text(p, QRectF(c.left() + 16, c.top() + 32, 160, 40),
                  "Muted" if self.vol_muted else f"{round(self.vol_level * 100)}%", 30, WHITE, QFont.DemiBold)
        mc = QPointF(c.right() - 36, c.top() + 46)
        self.round_button(p, mc.x(), mc.y(), "mute", 40, QColor(255, 69, 58, 60) if self.vol_muted else None)
        self.draw_speaker(p, mc.x() - 8, mc.y(), self.vol_muted, RED if self.vol_muted else WHITE)
        track = QRectF(c.left() + 16, c.bottom() - 30, c.width() - 32, 6)
        frac = 0.0 if self.vol_muted else self.vol_level
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 34))
        p.drawRoundedRect(track, 3, 3)
        p.setBrush(BLUE)
        p.drawRoundedRect(QRectF(track.left(), track.top(), track.width() * frac, track.height()), 3, 3)
        p.setBrush(WHITE)
        p.drawEllipse(QPointF(track.left() + track.width() * frac, track.center().y()), 8, 8)
        self.vol_hit = track.adjusted(-8, -12, 8, 12)

    # ---- Timers page ------------------------------------------------------ #
    def pill_button(self, p, rect, label, name, fill=None, color=WHITE, px=12):
        hov = self.hovered(rect)
        p.setPen(Qt.NoPen)
        p.setBrush(fill or QColor(255, 255, 255, 40 if hov else 22))
        p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        self.text(p, rect, label, px, color, QFont.DemiBold, Qt.AlignCenter)
        self.buttons.append((rect, name))
        self.btn_labels[name] = label

    def stepper(self, p, rect, label, name):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 18))
        p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        self.text(p, rect, label, 12, WHITE, QFont.DemiBold, Qt.AlignCenter)
        h = rect.height()
        for sign, x in (("-", rect.left()), ("+", rect.right() - h)):
            b = QRectF(x, rect.top(), h, h)
            if self.hovered(b):
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 30))
                p.drawEllipse(b.adjusted(3, 3, -3, -3))
            self.text(p, b, "−" if sign == "-" else "+", 15, GRAY, align=Qt.AlignCenter)
            self.buttons.append((b, f"{name}:{sign}"))
            self.btn_labels[f"{name}:{sign}"] = f"{label}, {'less' if sign == '-' else 'more'}"

    def switch(self, p, rect, on, name):
        p.setPen(Qt.NoPen)
        p.setBrush(BLUE if on else QColor(255, 255, 255, 46))
        p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        d = rect.height() - 4
        p.setBrush(WHITE)
        p.drawEllipse(QRectF(rect.right() - d - 2 if on else rect.left() + 2, rect.top() + 2, d, d))
        self.buttons.append((rect.adjusted(-4, -4, 4, 4), name))

    def transport(self, p, cx, cy, left, mid_running, right):
        """reset / play-pause / extra button row; names are given by the caller."""
        if left:
            self.round_button(p, cx - 56, cy, left[0], 36)
            self.draw_glyph(p, left[1], cx - 56, cy, GRAY, 0.85)
        b = self.round_button(p, cx, cy, mid_running[0], 48, BLUE)
        p.setPen(Qt.NoPen)
        p.setBrush(WHITE)
        if mid_running[1]:
            p.drawRoundedRect(QRectF(cx - 7, cy - 8, 5, 16), 1.5, 1.5)
            p.drawRoundedRect(QRectF(cx + 2, cy - 8, 5, 16), 1.5, 1.5)
        else:
            p.drawPolygon(QPolygonF([QPointF(cx - 5, cy - 8), QPointF(cx - 5, cy + 8), QPointF(cx + 8, cy)]))
        if right:
            self.round_button(p, cx + 56, cy, right[0], 36)
            self.draw_glyph(p, right[1], cx + 56, cy, GRAY, 0.85)
        return b

    def draw_expanded_timers(self, p, L):
        mode = self.timer_mode
        pomo_on = self.timer_kind == "pomo" and (self.timer_end or self.timer_paused)
        cd_on = self.timer_kind == "countdown" and (self.timer_end or self.timer_paused)
        cur = math.ceil(self.timer_left() if self.timer_end else (self.timer_paused or 0))
        rows = [
            ("pomodoro", "Pomodoro", "focus",
             (fmt_time(cur) if pomo_on else fmt_time(self.pomo_length("focus"))) +
             f"   {self.pomo['phase'].capitalize() if self.pomo['phase'] == 'focus' else 'Break'} · "
             f"{self.pomo['round']} of {self.tcfg['cycles']}"),
            ("countdown", "Countdown", "hourglass", fmt_time(cur) if cd_on else f"{self.timer_minutes}:00"),
            ("stopwatch", "Stopwatch", "stopwatch", self.fmt_sw(self.stopwatch_elapsed())),
            ("water", "Water", "water", f"{self.water_today()} / {self.water['goal']}"),
        ]
        rh = (L.height() - DOTS_H - 8) / 4
        for n, (key, title, glyph, sub) in enumerate(rows):
            row = QRectF(L.left() + 12, L.top() + 2 + n * rh, 186, rh - 4)
            if key == mode or self.hovered(row):
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 26 if key == mode else 12))
                p.drawPath(smooth_rect_path(row, 12))
            self.draw_glyph(p, glyph, row.left() + 20, row.center().y(), WHITE)
            self.text(p, QRectF(row.left() + 38, row.top() + 6, 140, 20), title, 14, WHITE, QFont.DemiBold)
            self.text(p, QRectF(row.left() + 38, row.top() + 26, 146, 18), sub, 11, GRAY)
            self.buttons.append((row, "tmode:" + key))

        # ring
        c = QPointF(L.left() + 318, L.top() + 122)
        rad = 76
        ring = QRectF(c.x() - rad, c.y() - rad, 2 * rad, 2 * rad)
        frac, big, sub, col = 0.0, "", "", BLUE
        if mode == "pomodoro":
            total = self.timer_total if pomo_on else self.pomo_length()
            left = cur if pomo_on else total
            frac, big = left / max(1, total), fmt_time(left)
            sub = {"focus": "Focus", "short": "Short break", "long": "Long break"}[self.pomo["phase"]]
            col = BLUE if self.pomo["phase"] == "focus" else GREEN
        elif mode == "countdown":
            if cd_on:
                frac, big, sub = cur / max(1, self.timer_total), fmt_time(cur), "Countdown"
            else:
                frac, big, sub = 1.0, f"{self.timer_minutes}:00", "Scroll to change"
            self.buttons.append((ring, "timer"))   # scroll over the ring to set minutes
        elif mode == "stopwatch":
            e = self.stopwatch_elapsed()
            frac, big, sub = (e % 60) / 60, self.fmt_sw(e, short=True), "Stopwatch"
        else:
            frac = self.water_today() / max(1, self.water["goal"])
            big, sub = f"{self.water_today()} / {self.water['goal']}", "glasses today"
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 28), 7))
        p.drawEllipse(ring)
        if frac > 0:
            p.setPen(QPen(col, 7, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(ring, 90 * 16, -int(360 * 16 * min(1.0, frac)))
        self.text(p, QRectF(ring.left(), c.y() - 26, ring.width(), 42), big, 32, WHITE, QFont.DemiBold, Qt.AlignCenter)
        self.text(p, QRectF(ring.left(), c.y() + 16, ring.width(), 18), sub, 12, GRAY, align=Qt.AlignCenter)

        # controls
        rx = L.left() + 588
        top = L.top()
        if mode == "pomodoro":
            nxt = "Long break" if self.pomo["phase"] == "focus" and self.pomo["round"] >= self.tcfg["cycles"] \
                else ("Break" if self.pomo["phase"] == "focus" else "Focus")
            nxt_len = self.tcfg["long" if nxt == "Long break" else ("short" if nxt == "Break" else "focus")]
            self.text(p, QRectF(rx - 140, top + 6, 280, 20), f"Round {self.pomo['round']} of {self.tcfg['cycles']}",
                      14, WHITE, QFont.DemiBold, Qt.AlignCenter)
            n = self.tcfg["cycles"]
            for k in range(n):
                p.setPen(Qt.NoPen)
                p.setBrush(BLUE if k < self.pomo["round"] else QColor(255, 255, 255, 50))
                p.drawEllipse(QPointF(rx + (k - (n - 1) / 2) * 12, top + 32), 3, 3)
            self.text(p, QRectF(rx - 140, top + 40, 280, 18), f"{nxt} {nxt_len:02d}:00 next", 12, GRAY,
                      align=Qt.AlignCenter)
            self.transport(p, rx, top + 86, ("pomo:reset", "reset"), ("pomo:toggle", bool(self.timer_end and pomo_on)),
                           ("pomo:skip", "skip"))
            for k, (key, label) in enumerate((("focus", "Focus"), ("short", "Break"), ("long", "Long"),
                                             ("cycles", "Rounds"))):
                unit = "" if key == "cycles" else "m"
                r = QRectF(rx - 144 + (k % 2) * 148, top + 124 + (k // 2) * 36, 140, 28)
                self.stepper(p, r, f"{label} {self.tcfg[key]}{unit}", "pomo:" + key)
            self.text(p, QRectF(rx - 110, top + 198, 130, 22), "Auto-start next", 12, GRAY,
                      align=Qt.AlignRight | Qt.AlignVCenter)
            self.switch(p, QRectF(rx + 28, top + 200, 38, 20), self.tcfg.get("auto", True), "pomo:auto")
            self.text(p, QRectF(rx - 140, top + 224, 280, 18), f"{self.pomo_done_today()} completed today", 11, DIM,
                      align=Qt.AlignCenter)
        elif mode == "countdown":
            presets = (5, 10, 15, 25, 45, 60)
            for k, m in enumerate(presets):
                r = QRectF(rx - 140 + k * 47, top + 40, 42, 26)
                sel = not cd_on and self.timer_minutes == m
                self.pill_button(p, r, f"{m}m", f"cd:preset:{m}", accent(90) if sel else None)
            running = bool(self.timer_end and cd_on)
            self.transport(p, rx, top + 112, ("cd:reset", "reset"), ("cd:toggle", running), ("cd:add", "plus"))
            self.text(p, QRectF(rx - 140, top + 150, 280, 18), "+ adds a minute · scroll the ring to set minutes",
                      11, DIM, align=Qt.AlignCenter)
        elif mode == "stopwatch":
            self.transport(p, rx, top + 64, ("sw:reset", "reset"), ("sw:toggle", bool(self.stopwatch_start)),
                           ("sw:lap", "flag"))
            if self.laps:
                for k, (n, t) in enumerate(list(enumerate(self.laps, 1))[::-1][:4]):
                    y = top + 108 + k * 26
                    self.text(p, QRectF(rx - 120, y, 100, 22), f"Lap {n}", 13, GRAY)
                    self.text(p, QRectF(rx, y, 120, 22), self.fmt_sw(t), 13, WHITE, QFont.DemiBold,
                              Qt.AlignRight | Qt.AlignVCenter)
            else:
                self.text(p, QRectF(rx - 140, top + 110, 280, 18), "Laps appear here", 12, DIM, align=Qt.AlignCenter)
        else:
            goal, today = self.water["goal"], self.water_today()
            shown = min(goal, 10)
            gw = min(30, (300 - 6 * (shown - 1)) / shown)
            for k in range(shown):
                r = QRectF(rx - (shown * gw + (shown - 1) * 6) / 2 + k * (gw + 6), top + 6, gw, 34)
                full = k < today
                p.setPen(QPen(BLUE if full else QColor(255, 255, 255, 70), 1.6))
                p.setBrush(accent(150) if full else Qt.NoBrush)
                cup = QPolygonF([QPointF(r.left() + 4, r.top() + 6), QPointF(r.right() - 4, r.top() + 6),
                                 QPointF(r.right() - 7, r.bottom() - 4), QPointF(r.left() + 7, r.bottom() - 4)])
                p.drawPolygon(cup)
            self.round_button(p, rx - 40, top + 72, "water:-", 36)
            self.draw_glyph(p, "minus", rx - 40, top + 72, GRAY, 0.85)
            self.round_button(p, rx + 20, top + 72, "water:+", 48, BLUE)
            self.draw_glyph(p, "plus", rx + 20, top + 72, WHITE)
            self.stepper(p, QRectF(rx - 144, top + 108, 140, 28), f"Every {self.water['every']}m", "water:every")
            self.stepper(p, QRectF(rx + 4, top + 108, 140, 28), f"Goal {goal}", "water:goal")
            self.text(p, QRectF(rx - 110, top + 144, 130, 22), "Reminders", 12, GRAY,
                      align=Qt.AlignRight | Qt.AlignVCenter)
            self.switch(p, QRectF(rx + 28, top + 146, 38, 20), self.water.get("remind"), "water:remind")
            if self.water.get("remind"):
                mins = max(0, int((self.water_next - time.time()) / 60))
                self.text(p, QRectF(rx - 140, top + 166, 280, 16), f"Next in {mins} min", 11, DIM, align=Qt.AlignCenter)
            day = QDate.currentDate()
            monday = day.addDays(1 - day.dayOfWeek())
            for k in range(7):
                d = monday.addDays(k)
                cnt = self.water["log"].get(d.toString("yyyy-MM-dd"), 0)
                bx = rx - 3 * 34 + k * 34
                bar = QRectF(bx - 8, top + 188, 16, 34)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 22))
                p.drawRoundedRect(bar, 4, 4)
                h = bar.height() * min(1.0, cnt / max(1, goal))
                if h:
                    p.setBrush(BLUE)
                    p.drawRoundedRect(QRectF(bar.left(), bar.bottom() - h, bar.width(), h), 4, 4)
                self.text(p, QRectF(bx - 10, bar.bottom() + 1, 20, 14), "MTWTFSS"[k], 10,
                          WHITE if d == day else DIM, align=Qt.AlignCenter)

    def fmt_sw(self, e, short=False):
        m, s = divmod(e, 60)
        h, m = divmod(int(m), 60)
        cs = int(e * 100) % 100
        if short:
            return f"{h}:{m:02d}:{int(s):02d}" if h else f"{m:02d}:{int(s):02d}.{cs:02d}"
        return f"{h:02d}:{m:02d}:{int(s):02d}.{cs:02d}"

    def timers_button(self, name):
        """Buttons on the Timers page. Returns True when handled."""
        parts = name.split(":")
        kind, act = parts[0], parts[1] if len(parts) > 1 else ""
        if kind == "tmode":
            self.timer_mode = act
        elif kind == "pomo":
            if act == "toggle":
                if self.timer_kind == "pomo" and (self.timer_end or self.timer_paused):
                    self.pause_timer()
                else:
                    self.start_timer(self.pomo_length(), "pomo")
            elif act == "reset":
                self.reset_timer() if self.timer_kind == "pomo" else None
                self.pomo = {"phase": "focus", "round": 1}
            elif act == "skip":
                self.pomo_next(finished=False)
            elif act == "auto":
                self.tcfg["auto"] = not self.tcfg.get("auto", True)
            else:   # stepper: focus / short / long / cycles
                lo, hi, step = {"focus": (5, 120, 5), "short": (1, 30, 1), "long": (5, 60, 5), "cycles": (1, 8, 1)}[act]
                self.tcfg[act] = max(lo, min(hi, self.tcfg[act] + (step if parts[2] == "+" else -step)))
                self.pomo["round"] = min(self.pomo["round"], self.tcfg["cycles"])
            save_settings(self.settings)
        elif kind == "cd":
            if act == "preset":
                self.timer_minutes = int(parts[2])
                if self.timer_kind == "countdown":
                    self.reset_timer()
            elif act == "toggle":
                if self.timer_kind == "countdown" and (self.timer_end or self.timer_paused):
                    self.pause_timer()
                else:
                    self.start_timer(self.timer_minutes * 60, "countdown")
            elif act == "reset":
                if self.timer_kind == "countdown":
                    self.reset_timer()
            elif act == "add":
                if self.timer_kind == "countdown" and self.timer_end:
                    self.timer_end += 60
                    self.timer_total += 60
                elif self.timer_kind == "countdown" and self.timer_paused:
                    self.timer_paused += 60
                    self.timer_total += 60
                else:
                    self.timer_minutes = min(180, self.timer_minutes + 1)
        elif kind == "sw":
            if act == "toggle":
                if self.stopwatch_start:
                    self.stopwatch_acc, self.stopwatch_start = self.stopwatch_elapsed(), None
                else:
                    self.stopwatch_start = time.time()
            elif act == "reset":
                self.stopwatch_start, self.stopwatch_acc, self.laps = None, 0.0, []
            elif act == "lap" and self.stopwatch_elapsed() > 0:
                self.laps.append(self.stopwatch_elapsed())
        elif kind == "water":
            if act in ("+", "-"):
                self.add_water(1 if act == "+" else -1)
            elif act == "remind":
                self.water["remind"] = not self.water.get("remind")
                self.water_next = time.time() + self.water["every"] * 60
            else:
                lo, hi, step = {"every": (15, 180, 15), "goal": (1, 16, 1)}[act]
                self.water[act] = max(lo, min(hi, self.water[act] + (step if parts[2] == "+" else -step)))
                self.water_next = time.time() + self.water["every"] * 60
            save_settings(self.settings)
        else:
            return False
        return True

    # ---- Screen time page -------------------------------------------------- #
    def track_screen_time(self):
        """Called every second: add a second to the app in front (skips when you're away or locked)."""
        today = time.strftime("%Y-%m-%d")
        if idle_seconds() < 120:
            exe = foreground_exe()
            if exe and os.path.basename(exe).lower() not in ("lockapp.exe", "logonui.exe"):
                day = self.st.setdefault(today, {})
                day[exe] = day.get(exe, 0) + 1
                limit = self.settings.get("screen_limit", 0) * 60
                if limit and self.st_alerted != today and sum(day.values()) >= limit:
                    self.st_alerted = today
                    self.show_activity("notice", 5.0, text="You've reached today's screen-time limit")
        if self.slow_count % 60 == 0:
            for d in sorted(self.st)[:-8]:   # keep a week
                del self.st[d]
            save_json(self.st_path, self.st)

    def app_name(self, exe):
        name = self.app_names.get(exe)
        if name is None:
            name = self.app_names[exe] = exe_description(exe)
        return name

    def app_icon(self, exe, px=22):
        pm = self.app_icons.get(exe)
        if pm is None:
            from PySide6.QtCore import QFileInfo
            from PySide6.QtWidgets import QFileIconProvider
            pm = self.app_icons[exe] = QFileIconProvider().icon(QFileInfo(exe)).pixmap(px * 2, px * 2)
        return pm

    def draw_expanded_camera(self, p, L):
        """The webcam in a circle, with buttons to pop it out as a floating bubble and to mirror it."""
        d = min(L.height() - 34, 210)
        r = QRectF(L.left() + 40, L.top() + (L.height() - d) / 2 - 6, d, d)
        camera.draw_round(p, r, self.cam_feed, self.settings.get("camera_mirror", True), FAMILY or "Segoe UI")
        flash = 1 - (self.now - self.cam_flash) / 0.4
        if flash > 0:   # the photo's flash
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, int(230 * flash)))
            p.drawEllipse(r)
        if not self.cam_feed.frame.isNull():   # shutter button on the picture
            shot = QRectF(r.center().x() - 21, r.bottom() - 56, 42, 42)
            p.setPen(QPen(QColor(255, 255, 255, 235), 2.5))
            p.setBrush(QColor(0, 0, 0, 60))
            p.drawEllipse(shot)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 255 if self.hovered(shot) else 215))
            p.drawEllipse(shot.adjusted(5, 5, -5, -5))
            self.buttons.append((shot, "cam_shot"))
        x = r.right() + 40
        self.text(p, QRectF(x, r.top() + 18, L.right() - x - 30, 30), "Camera", 22, WHITE, QFont.Bold)
        self.text(p, QRectF(x, r.top() + 52, L.right() - x - 30, 22),
                  "Live" if not self.cam_feed.frame.isNull() else self.cam_feed.status, 14, GRAY)
        bubble = bool(self.cam and self.cam.isVisible())
        y = r.top() + 96
        for name, label, on in (("cam_pop", "Close bubble" if bubble else "Pop out bubble", bubble),
                                ("cam_mirror", "Mirror", self.settings.get("camera_mirror", True))):
            w = QFontMetrics(font(13, QFont.DemiBold)).horizontalAdvance(label) + 36
            pill = QRectF(x, y, w, 34)
            p.setPen(Qt.NoPen)
            p.setBrush(WHITE if on else QColor(255, 255, 255, 40 if self.hovered(pill) else 24))
            p.drawRoundedRect(pill, 17, 17)
            self.text(p, pill, label, 13, QColor(0, 0, 0) if on else WHITE, QFont.DemiBold, Qt.AlignCenter)
            self.buttons.append((pill, name))
            self.btn_labels[name] = label
            x += w + 10
        p.setFont(font(12))
        p.setPen(GRAY)
        p.drawText(QRectF(r.right() + 40, y + 48, L.right() - r.right() - 70, 60), Qt.AlignLeft | Qt.AlignTop |
                   Qt.TextWordWrap, "The shutter saves a photo to Pictures > Islet and puts it on your shelf. The "
                   "bubble floats over everything; drag it and scroll on it to resize.")

    def take_photo(self):
        from PySide6.QtCore import QStandardPaths
        img = self.cam_feed.frame
        if img.isNull():
            return
        if self.settings.get("camera_mirror", True):   # save what you saw
            img = img.mirrored(True, False)
        folder = os.path.join(QStandardPaths.writableLocation(QStandardPaths.PicturesLocation), "Islet")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, time.strftime("Photo %Y-%m-%d %H%M%S.jpg"))
        if img.save(path, "JPG", 92):
            self.cam_flash = self.now
            self.add_to_shelf([path])
            self.refresh_page("shelf")
        self.update()

    # ---- screen text (OCR) ----
    def start_ocr(self):
        if self.snip and self.snip.isVisible():
            return
        self.expanded = False   # out of the way before the screen is frozen
        QTimer.singleShot(300, self.open_snip)

    def open_snip(self):
        self.snip = ocr.Snip(self.on_snip)
        self.snip.go()

    def on_snip(self, img):
        self.ocr_busy = True

        def work():
            try:
                text, err = ocr.recognize(img).strip(), ""
            except Exception as exc:
                text, err = "", str(exc)
            self.relay.fire.emit(lambda: self.ocr_done(text, err))
        threading.Thread(target=work, daemon=True).start()

    def ocr_done(self, text, err):
        self.ocr_busy = False
        if text:
            self.ocr_text = text
            QGuiApplication.clipboard().setText(text)
            self.show_activity("notice", 4.0, force=True, text="Copied  ·  " + text.splitlines()[0][:70])
        else:
            self.show_activity("notice", 3.0, force=True, text=err or "No text found there")
        self.update()

    def pill(self, p, x, y, label, name, on=False, h=30):
        """A rounded text button at (x, y); returns its right edge."""
        r = QRectF(x, y, QFontMetrics(font(12, QFont.DemiBold)).horizontalAdvance(label) + 30, h)
        p.setPen(Qt.NoPen)
        p.setBrush(WHITE if on else QColor(255, 255, 255, 40 if self.hovered(r) else 24))
        p.drawRoundedRect(r, h / 2, h / 2)
        self.text(p, r, label, 12, QColor(0, 0, 0) if on else WHITE, QFont.DemiBold, Qt.AlignCenter)
        self.buttons.append((r, name))
        self.btn_labels[name] = label
        return r.right()

    def draw_expanded_ocr(self, p, L):
        x = L.left() + 24
        right = self.pill(p, x, L.top() + 6, "Select text on screen", "ocr_go", on=True)
        if self.ocr_text:
            right = self.pill(p, right + 8, L.top() + 6, "Copy again", "ocr_copy")
        key = self.hotkey("ocr")
        self.text(p, QRectF(right + 14, L.top() + 6, L.right() - right - 38, 30),
                  f"or press {key} anywhere" if key else "Set a key in Settings > Keys", 12, GRAY)
        box = QRectF(x, L.top() + 48, L.width() - 48, L.height() - DOTS_H - 60)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 14))
        p.drawRoundedRect(box, 14, 14)
        p.setFont(font(13))
        p.setPen(WHITE if self.ocr_text and not self.ocr_busy else GRAY)
        msg = "Reading…" if self.ocr_busy else (self.ocr_text or "Drag a box over any text on your screen, in a "
                                                "picture, a video or an app, and it lands here and on your clipboard.")
        p.drawText(box.adjusted(14, 10, -14, -10), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, msg)

    # ---- phone bridge ----
    def poll_phone(self):
        for n in self.phone.poll():
            if time.time() - n["t"] < 300:   # don't replay old ones after a restart
                self.show_activity("phone", 15.0 if n["call"] else 5.0, app=n["app"], title=n["title"],
                                   body=n["body"], call=n["call"])
        if self.state == "expanded_phone":
            self.update()

    def draw_expanded_phone(self, p, L):
        from pages import ago
        x, w = L.left() + 24, L.width() - 48
        bw = QFontMetrics(font(12, QFont.DemiBold)).horizontalAdvance("Open Phone Link") + 30
        self.pill(p, L.right() - 24 - bw, L.top() + 4, "Open Phone Link", "phone_open")
        self.text(p, QRectF(x, L.top() + 4, w - bw - 10, 30), "Recent from your phone", 15, WHITE, QFont.Bold)
        items = self.phone.items[:4]
        if not items:
            p.setFont(font(13))
            p.setPen(GRAY)
            p.drawText(QRectF(x, L.top() + 50, w, 120), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap,
                       "Nothing yet. Connect your phone in Phone Link (it comes with Windows) and let it show your "
                       "phone's notifications: calls, messages and app notifications then appear here and pop up on "
                       "the island. Phone Link doesn't share your phone's battery with other apps, so that can't "
                       "show here.")
            return
        y = L.top() + 44
        for n in items:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(48, 209, 88, 60) if n["call"] else QColor(255, 255, 255, 22))
            p.drawEllipse(QPointF(x + 16, y + 20), 15, 15)
            self.text(p, QRectF(x + 1, y + 5, 30, 30), (n["app"][:1] or "?").upper(), 13, WHITE, QFont.Bold,
                      Qt.AlignCenter)
            self.text(p, QRectF(x + w - 80, y, 80, 20), ago(n["t"]) if n["t"] > 0 else "", 11, GRAY,
                      align=Qt.AlignRight | Qt.AlignVCenter)
            head = ("Call · " if n["call"] else n["app"] + " · ") + n["title"]
            self.text(p, QRectF(x + 42, y, w - 130, 20), head, 13, WHITE, QFont.DemiBold)
            self.text(p, QRectF(x + 42, y + 19, w - 42, 18), n["body"], 12, GRAY)
            y += 46

    # ---- developer ----
    def draw_expanded_dev(self, p, L):
        d, g = self.dev, 10
        top_h = 150
        c1 = QRectF(L.left() + 12, L.top() + 4, (L.width() - 24 - g) * 0.46, top_h)
        c2 = QRectF(c1.right() + g, c1.top(), L.right() - 12 - c1.right() - g, top_h)
        c3 = QRectF(c1.left(), c1.bottom() + g, L.width() - 24, L.height() - DOTS_H - 10 - top_h - g)
        self.card(p, c1, "Servers on this PC", "dev")
        y = c1.top() + 36
        for port, pid, name in d.ports[:3]:
            row = QRectF(c1.left() + 12, y, c1.width() - 24, 28)
            p.setPen(Qt.NoPen)
            if self.hovered(row):
                p.setBrush(QColor(255, 255, 255, 18))
                p.drawRoundedRect(row, 8, 8)
            p.setBrush(GREEN)
            p.drawEllipse(QPointF(row.left() + 10, row.center().y()), 3.5, 3.5)
            self.text(p, QRectF(row.left() + 20, y, 60, 28), f":{port}", 14, WHITE, QFont.DemiBold)
            self.text(p, QRectF(row.left() + 80, y, row.width() - 112, 28), name.removesuffix(".exe"), 12, GRAY)
            kill = QRectF(row.right() - 26, y + 3, 22, 22)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 69, 58, 200 if self.hovered(kill) else 60))
            p.drawEllipse(kill)
            p.setPen(QPen(WHITE, 1.6, Qt.SolidLine, Qt.RoundCap))
            c = kill.center()
            p.drawLine(c + QPointF(-3.5, -3.5), c + QPointF(3.5, 3.5))
            p.drawLine(c + QPointF(3.5, -3.5), c + QPointF(-3.5, 3.5))
            self.buttons.append((kill, f"dev_kill:{pid}"))
            self.buttons.append((QRectF(row.left(), y, row.width() - 30, 28), f"dev_open:{port}"))
            y += 30
        if not d.ports:
            self.text(p, QRectF(c1.left() + 16, y, c1.width() - 32, 24), "No dev servers running", 13, GRAY)
        elif len(d.ports) > 3:
            self.text(p, QRectF(c1.left() + 16, y - 2, c1.width() - 32, 20), f"+{len(d.ports) - 3} more", 12, GRAY)

        self.card(p, c2, "Project", "home")
        x, w, y = c2.left() + 16, c2.width() - 32, c2.top() + 34
        folder = self.settings.get("dev_folder", "")
        if not folder:
            self.text(p, QRectF(x, y, w, 20), "Pick a folder for its git branch, commits and CI", 12, GRAY)
            self.pill(p, x, y + 28, "Choose project folder", "dev_pick", on=True)
        else:
            self.text(p, QRectF(x, y, w - 64, 22), os.path.basename(folder), 14, WHITE, QFont.DemiBold)
            change = QRectF(c2.right() - 70, y, 56, 22)
            self.text(p, change, "Change", 12, WHITE if self.hovered(change) else GRAY, QFont.DemiBold,
                      Qt.AlignRight | Qt.AlignVCenter)
            self.buttons.append((change, "dev_pick"))
            gs = d.git
            if gs:
                sync = (f"  ↑{gs['ahead']}" if gs["ahead"] else "") + (f"  ↓{gs['behind']}" if gs["behind"] else "")
                self.text(p, QRectF(x, y + 24, w, 20), "⎇ " + gs["branch"] + sync, 13, WHITE)
                n = gs["dirty"]
                label = f"{n} uncommitted file{'s' if n != 1 else ''}" if n else "Clean"
                fm = QFontMetrics(font(12, QFont.DemiBold))
                self.text(p, QRectF(x, y + 46, w, 20), label, 12, ORANGE if n else GREEN, QFont.DemiBold)
                if n and d.lines:   # lines added / removed, like a diff header
                    lx = x + fm.horizontalAdvance(label) + 10
                    plus = f"+{d.lines[0]}"
                    self.text(p, QRectF(lx, y + 46, w, 20), plus, 12, GREEN, QFont.DemiBold)
                    self.text(p, QRectF(lx + fm.horizontalAdvance(plus) + 6, y + 46, w, 20), f"−{d.lines[1]}", 12,
                              RED, QFont.DemiBold)
            else:
                self.text(p, QRectF(x, y + 24, w, 20), "Not a git repository", 12, GRAY)
            ci = d.ci
            if ci:
                if ci.get("status") != "completed":
                    label, col = "Running", ORANGE
                elif ci.get("conclusion") == "success":
                    label, col = "Passed", GREEN
                else:
                    label, col = (ci.get("conclusion") or "failed").capitalize(), RED
                self.text(p, QRectF(x, y + 68, w, 20), f"CI  {label} · {ci.get('workflowName', '')}", 12, col,
                          QFont.DemiBold)
            else:
                self.text(p, QRectF(x, y + 68, w, 20), "CI  no runs found (GitHub CLI)", 12, GRAY)
        dk = d.docker
        self.text(p, QRectF(x, y + 90, w, 18), "Docker isn't running" if dk is None else
                  "Docker · no containers running" if not dk else
                  f"Docker · {len(dk)} running: " + ", ".join(n for n, _ in dk[:3]), 12, WHITE if dk else GRAY,
                  QFont.DemiBold if dk else QFont.Normal)

        self.card(p, c3, "Commits", "dev")
        self.draw_git_graph(p, QRectF(c3.left() + 12, c3.top() + 34, c3.width() - 24, c3.height() - 40))

    LANE_COLORS = (QColor(75, 227, 193), QColor(10, 132, 255), QColor(255, 159, 10), QColor(191, 90, 242),
                   QColor(255, 69, 58), QColor(255, 214, 10))

    def draw_git_graph(self, p, r):
        """Commits across all branches with their lanes, branch and tag labels. Hover a row for details,
        click it to copy the commit's hash."""
        rows = self.dev.graph
        if not rows:
            msg = ("Pick a project folder to see its commits" if not self.settings.get("dev_folder")
                   else "No commits yet" if self.dev.git else "Not a git repository")
            self.text(p, QRectF(r.left() + 4, r.top(), r.width(), 22), msg, 12, GRAY)
            return
        rh = 22
        rows = rows[:max(1, int(r.height() // rh))]
        lw = 14
        lane_x = lambda i: r.left() + 10 + i * lw
        width = max(max(len(x["before"]), len(x["after"]), x["col"] + 1) for x in rows)
        tx = lane_x(min(width, 6)) + 8
        for k, row in enumerate(rows):
            top = r.top() + k * rh
            mid = top + rh / 2
            box = QRectF(r.left(), top, r.width(), rh)
            hot = self.hovered(box)
            if hot:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 18))
                p.drawRoundedRect(box, 7, 7)
            # lanes: every lane above joins its place below, the commit's own lane ends in its dot
            p.save()
            p.setBrush(Qt.NoBrush)
            col = row["col"]
            for i, h in enumerate(row["before"]):
                c = self.LANE_COLORS[i % len(self.LANE_COLORS)]
                p.setPen(QPen(c, 2, Qt.SolidLine, Qt.RoundCap))
                if h == row["hash"]:
                    self._lane(p, lane_x(i), top, lane_x(col), mid)
                elif h in row["after"]:
                    self._lane(p, lane_x(i), top, lane_x(row["after"].index(h)), top + rh)
            for j, ph in enumerate(row["parents"]):
                if ph in row["after"]:
                    i = row["after"].index(ph)
                    c = self.LANE_COLORS[(i if j else col) % len(self.LANE_COLORS)]
                    p.setPen(QPen(c, 2, Qt.SolidLine, Qt.RoundCap))
                    self._lane(p, lane_x(col), mid, lane_x(i), top + rh)
            c = self.LANE_COLORS[col % len(self.LANE_COLORS)]
            p.setPen(QPen(c, 2))
            p.setBrush(QColor(24, 24, 26) if len(row["parents"]) > 1 else c)   # merges are hollow
            p.drawEllipse(QPointF(lane_x(col), mid), 4.5, 4.5)
            p.restore()
            # labels: branches and tags as chips, then the subject, then author and age on the right
            x = tx
            for ref in row["refs"][:2]:
                label = ref.replace("HEAD -> ", "").replace("tag: ", "#")
                fm = QFontMetrics(font(11, QFont.DemiBold))
                cw = min(fm.horizontalAdvance(label) + 14, 140)
                chip = QRectF(x, mid - 8, cw, 16)
                head = ref.startswith("HEAD")
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(c.red(), c.green(), c.blue(), 200 if head else 60))
                p.drawRoundedRect(chip, 8, 8)
                self.text(p, chip, label, 11, QColor(0, 0, 0) if head else WHITE, QFont.DemiBold, Qt.AlignCenter)
                x += cw + 6
            age = pages.ago(row["time"])
            meta = f"{row['hash'][:7]} · {row['author']} · {age}" if hot else age
            fm = QFontMetrics(font(11))
            mw = fm.horizontalAdvance(meta) + 8
            self.text(p, QRectF(r.right() - mw - 6, top, mw, rh), meta, 11, GRAY, align=Qt.AlignRight | Qt.AlignVCenter)
            self.text(p, QRectF(x, top, r.right() - mw - 14 - x, rh), row["subject"], 12,
                      WHITE if hot or k == 0 else QColor(220, 220, 226))
            self.buttons.append((box, "dev_copy:" + row["hash"]))

    @staticmethod
    def _lane(p, x0, y0, x1, y1):
        if abs(x0 - x1) < 0.5:
            p.drawLine(QPointF(x0, y0), QPointF(x1, y1))
        else:   # a soft S-curve when a lane moves sideways
            path = QPainterPath(QPointF(x0, y0))
            ym = (y0 + y1) / 2
            path.cubicTo(QPointF(x0, ym), QPointF(x1, ym), QPointF(x1, y1))
            p.drawPath(path)

    # ---- lyrics ----
    def lyrics_shown(self):
        i = self.info
        return bool(i and self.settings.get("lyrics", True) and self.lyr.lines and
                    self.lyr.key == (i["title"], i["artist"]))

    def size_of(self, state):
        w, h = SIZES[state]
        if state == "compact_strip":   # as wide as the readings picked
            w = 36 + 84 * len(self.strip_items())
        if state == "activity" and self.activity and self.activity.get("model"):   # headphones card with the 3D model
            w, h = 340, 132
        if state in ("expanded_media", "expanded_mini") and self.lyrics_shown():
            h += LYR_H
        return w, h

    def draw_lyrics(self, p, r):
        lines = self.lyr.lines
        pos = self.shown_position() + 0.3   # a hair early reads better
        i = self.lyr.index_at(pos)
        cur = (lines[i][1] if i >= 0 else "") or "♪"
        nxt = next((t for _, t in lines[i + 1:] if t), "")
        fade = min(1.0, max(0.0, (pos - lines[i][0]) / 0.25)) if i >= 0 else 1.0
        self.text(p, QRectF(r.left(), r.top(), r.width(), 22), cur, 15, QColor(255, 255, 255, int(110 + 145 * fade)),
                  QFont.Bold, Qt.AlignCenter)
        self.text(p, QRectF(r.left(), r.top() + 22, r.width(), 18), nxt, 12, GRAY, align=Qt.AlignCenter)

    def draw_expanded_screentime(self, p, L):
        today = QDate.currentDate()
        usage = self.st.get(today.toString("yyyy-MM-dd"), {})
        total = sum(usage.values())
        g = 10
        left_w = L.width() - 24 - 250 - g
        c1 = QRectF(L.left() + 12, L.top() + 4, left_w, 100)
        c2 = QRectF(L.left() + 12, c1.bottom() + g, left_w, L.height() - DOTS_H - 6 - c1.height() - g - 4)
        c3 = QRectF(c1.right() + g, L.top() + 4, 250, L.height() - DOTS_H - 10)
        # today
        self.card(p, c1, "Today", "screentime")
        col = (c1.width() - 32) / 3
        self.text(p, QRectF(c1.left() + 16, c1.top() + 34, col, 34), fmt_dur(total), 28, WHITE, QFont.DemiBold,
                  Qt.AlignCenter)
        self.text(p, QRectF(c1.left() + 16, c1.top() + 68, col, 18), "Screen time", 12, GRAY, align=Qt.AlignCenter)
        limit = self.settings.get("screen_limit", 0) * 60
        mx = c1.left() + 16 + col
        ring_c = QPointF(mx + 22, c1.top() + 50)
        frac = min(1.0, total / limit) if limit else 0
        self.draw_ring(p, ring_c, 16, 1 - frac if limit else 0, RED if limit and frac >= 1 else WHITE, "")
        self.text(p, QRectF(mx + 46, c1.top() + 37, col - 50, 26),
                  fmt_dur(max(0, limit - total)) if limit else "No limit", 18, WHITE, QFont.DemiBold)
        self.stepper(p, QRectF(mx + 4, c1.top() + 72, col - 8, 22),
                     f"{fmt_dur(limit)} limit" if limit else "Set limit", "st_limit")
        self.text(p, QRectF(mx + col, c1.top() + 34, col, 34), str(len(usage)), 28, WHITE, QFont.DemiBold,
                  Qt.AlignCenter)
        self.text(p, QRectF(mx + col, c1.top() + 68, col, 18), "Apps used", 12, GRAY, align=Qt.AlignCenter)
        # last 7 days
        self.card(p, c2, "Last 7 days", "calendar")
        days = [today.addDays(k - 6) for k in range(7)]
        vals = [sum(self.st.get(d.toString("yyyy-MM-dd"), {}).values()) for d in days]
        used = [v for v in vals if v]
        if used:
            self.text(p, QRectF(c2.right() - 140, c2.top() + 11, 124, 18), f"avg {fmt_dur(sum(used) / len(used))}",
                      12, GRAY, align=Qt.AlignRight | Qt.AlignVCenter)
        top_v = max(vals + [1])
        bw = (c2.width() - 32) / 7
        base = c2.bottom() - 26
        for k, (d, v) in enumerate(zip(days, vals)):
            cx = c2.left() + 16 + bw * (k + 0.5)
            h = (base - c2.top() - 48) * v / top_v
            p.setPen(Qt.NoPen)
            p.setBrush(WHITE if k == 6 else QColor(255, 255, 255, 60))
            p.drawRoundedRect(QRectF(cx - 9, base - max(3, h), 18, max(3, h)), 4, 4)
            if k == 6 and v:
                self.text(p, QRectF(cx - 40, base - h - 18, 80, 16), fmt_dur(v), 11, WHITE, QFont.DemiBold,
                          Qt.AlignCenter)
            self.text(p, QRectF(cx - 20, base + 4, 40, 16), d.toString("ddd"), 11, WHITE if k == 6 else GRAY,
                      align=Qt.AlignCenter)
        # by app
        self.card(p, c3, "By app", "screentime")
        apps = sorted(usage.items(), key=lambda kv: -kv[1])[:5]
        if not apps:
            self.text(p, QRectF(c3.left() + 16, c3.top() + 40, c3.width() - 32, 40), "Counting starts now", 13, GRAY)
        for k, (exe, secs) in enumerate(apps):
            y = c3.top() + 36 + k * 38
            p.drawPixmap(QRectF(c3.left() + 14, y + 3, 24, 24), self.app_icon(exe), QRectF(self.app_icon(exe).rect()))
            self.text(p, QRectF(c3.left() + 46, y, c3.width() - 46 - 70, 18), self.app_name(exe), 13, WHITE,
                      QFont.DemiBold)
            self.text(p, QRectF(c3.right() - 70, y, 56, 18), fmt_dur(secs), 13, WHITE, QFont.DemiBold,
                      Qt.AlignRight | Qt.AlignVCenter)
            self.text(p, QRectF(c3.right() - 70, y + 17, 56, 14), f"{round(100 * secs / max(1, total))}%", 10, GRAY,
                      align=Qt.AlignRight | Qt.AlignVCenter)
            self.draw_level(p, QRectF(c3.left() + 46, y + 22, c3.width() - 46 - 80, 4), secs / max(1, apps[0][1]),
                            WHITE)

    # ---- Message banner ---------------------------------------------------- #
    def flash_message(self, cfg):
        tw = QFontMetrics(font(15, QFont.DemiBold)).horizontalAdvance(cfg["text"])
        width = max(220, min(PANEL_W - 60, tw + 80))
        data = {k: v for k, v in cfg.items() if k != "duration"}
        self.show_activity("message", 10 ** 9 if cfg.get("repeat") else cfg.get("duration", 5), force=True,
                           w=width, **data)

    def take_down_message(self):
        if self.activity and self.activity["kind"] == "message":
            self.activity = None

    def draw_message(self, p, L, act):
        w = self.spw.x
        box = QRectF((WIN_W - w) / 2 + 20, L.top(), w - 40, L.height())
        t = (self.now - self.activity_t0) * act.get("speed", 1.0)
        pages.paint_message(p, box, act.get("text", ""), act, t, self.now, font(15, QFont.DemiBold))

    # ---- states ----------------------------------------------------------- #
    def draw_compact(self, p, L):
        if self.yard.sprites and L.height() > 20:
            pr = self.pill_rect()   # the layout box keeps the plain width; the yard needs the grown one
            L = QRectF(pr.left(), L.top(), pr.width(), L.height())
            self.yard_rect = QRectF(L.left() + 92, L.top() + 4, max(40.0, L.width() - 92 - 82), L.height() - 6)
            if self.yard_rect.contains(self.cursor_local):
                self.yard.poke_at(self.cursor_local, self.yard_rect)
            self.yard.draw(p, self.yard_rect)
        if self.settings.get("resting") == "nothing":
            return
        cy = L.center().y()
        self.text(p, QRectF(L.left() + 18, L.top(), 110, L.height()), self.clock_text(), 13, WHITE, QFont.DemiBold)
        if self.battery:
            self.draw_battery_cluster(p, L.right() - 14, cy)
        else:
            self.text(p, QRectF(L.right() - 100, L.top(), 84, L.height()), QDate.currentDate().toString("ddd d MMM"),
                      12, GRAY, align=Qt.AlignRight | Qt.AlignVCenter)

    def draw_compact_media(self, p, L):
        cy = L.center().y()
        self.draw_art(p, QRectF(L.left() + 8, cy - 11, 22, 22), 6)
        self.draw_bars(p, L.right() - 14, cy, 15)
        tx = L.left() + 40
        if is_spotify(self.info):
            self.draw_spotify_logo(p, L.left() + 44, cy, 7)
            tx += 16
        if self.settings.get("pill_title") and self.spw.x > SIZES["compact_media"][0] + 60:
            i = self.info
            title = i["title"] + (f"  ·  {i['artist']}" if i["artist"] else "")
            self.text(p, QRectF(tx, L.top(), L.right() - 44 - tx, L.height()), title, 12, WHITE, QFont.DemiBold,
                      marquee=True)

    def draw_compact_live(self, p, L):
        cy = L.center().y()
        if self.timer_end:
            left = self.timer_left()
            total = max(1.0, self.timer_total)
            self.draw_clock_icon(p, L.left() + 22, cy, ORANGE, left / total)
            label = {"focus": "Focus", "short": "Break", "long": "Long break"}[self.pomo["phase"]] \
                if self.timer_kind == "pomo" else "Timer"
            self.text(p, QRectF(L.left() + 38, L.top(), 90, L.height()), label, 13, ORANGE, QFont.DemiBold)
            value, color = fmt_time(math.ceil(left)), ORANGE
        else:
            self.draw_clock_icon(p, L.left() + 22, cy, YELLOW)
            self.text(p, QRectF(L.left() + 38, L.top(), 90, L.height()), "Stopwatch", 13, YELLOW, QFont.DemiBold)
            e = self.stopwatch_elapsed()
            value, color = f"{fmt_time(e)}.{int(e * 10) % 10}", YELLOW
        self.text(p, QRectF(L.right() - 96, L.top(), 80, L.height()), value, 15, color, QFont.DemiBold,
                  Qt.AlignRight | Qt.AlignVCenter)

    def apply_obs(self):
        """Connect to OBS's WebSocket server with OBS's own port and password, or the ones typed in Settings."""
        if not self.settings.get("obs_on"):
            self.obs.stop()
            return
        auto = obs.obs_config() if self.settings.get("obs_auto", True) else None
        if auto:
            port, pw = auto
        else:
            port = self.settings.get("obs_port", 4455)
            try:
                pw = unseal(self.settings["obs_pw"]) if self.settings.get("obs_pw") else None
            except Exception:
                pw = None
        self.obs.start(port, pw)

    def on_obs(self):
        if hasattr(getattr(self, "settings_window", None), "obs_status"):
            self.settings_window.obs_status.setText(self.obs.status)
        self.update()

    def strip_items(self):
        on = self.settings.get("strip", {})
        return [k for k in STRIP_ITEMS if on.get(k, True)]

    def draw_compact_strip(self, p, L):
        keys = self.strip_items()
        if not keys:
            return
        ram = psutil.virtual_memory().percent
        fps, ping = self.fps.value, self.ping.value
        values = {"fps": ("FPS", "–" if fps is None else str(fps)),
                  "ping": ("Ping", "–" if ping is None else f"{ping} ms"),
                  "cpu": ("CPU", f"{int(self.cpu)}%"), "ram": ("RAM", f"{int(ram)}%"),
                  "down": ("↓", fmt_rate(self.net_down)), "up": ("↑", fmt_rate(self.net_up)),
                  "clock": ("", self.clock_text())}
        w = (L.width() - 24) / len(keys)
        for n, k in enumerate(keys):
            label, value = values[k]
            box = QRectF(L.left() + 12 + n * w, L.top(), w, L.height())
            lw = QFontMetrics(font(11, QFont.DemiBold)).horizontalAdvance(label) + 5 if label else 0
            vw = QFontMetrics(font(12, QFont.DemiBold)).horizontalAdvance(value)
            x = box.center().x() - (lw + vw) / 2
            if label:
                self.text(p, QRectF(x, box.top(), lw, box.height()), label, 11, GRAY, QFont.DemiBold)
            self.text(p, QRectF(x + lw, box.top(), vw + 2, box.height()), value, 12, WHITE, QFont.DemiBold)

    def draw_compact_obs(self, p, L):
        cy = L.center().y()
        o = self.obs
        live = bool(o.live_since)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 69, 58, int(150 + 105 * (0.5 + 0.5 * math.sin(self.now * 4)))))
        p.drawEllipse(QPointF(L.left() + 22, cy), 5, 5)
        self.text(p, QRectF(L.left() + 34, L.top(), 44, L.height()), "LIVE" if live else "REC", 13, RED,
                  QFont.DemiBold)
        self.text(p, QRectF(L.left() + 78, L.top(), L.width() - 178, L.height()), o.scene, 12, GRAY)
        since = min(t for t in (o.live_since, o.rec_since) if t)
        self.text(p, QRectF(L.right() - 96, L.top(), 80, L.height()), fmt_time(time.time() - since), 15, WHITE,
                  QFont.DemiBold, Qt.AlignRight | Qt.AlignVCenter)

    def poll_call(self):
        """Once a second: call timer while an app has the mic open; readout when the mic is (un)muted."""
        talking = bool(self.privacy["microphone"]) and self.settings.get("call_timer", True)
        if talking and self.call_start is None:
            self.call_start = time.time()
        elif not talking:
            self.call_start = None
        r = self.mic.read()
        muted = None if r is None else r[1]
        if muted is not None and self.mic_muted is not None and muted != self.mic_muted \
                and self.settings.get("mic_hud", True):
            self.show_activity("micmute", 1.8, muted=muted)
        self.mic_muted = muted

    def meeting_left(self):
        """Seconds left in the calendar event happening now, or None."""
        now = time.time()
        e = next((e for e in self.events if not e["all_day"] and e["start"] <= now < e["end"]), None)
        return e["end"] - now if e else None

    def draw_mic(self, p, cx, cy, color, muted):
        p.setPen(QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(cx - 3.5, cy - 9, 7, 12), 3.5, 3.5)
        p.drawArc(QRectF(cx - 6.5, cy - 5, 13, 11), 200 * 16, 140 * 16)
        p.drawLine(QPointF(cx, cy + 6), QPointF(cx, cy + 9))
        if muted:
            p.drawLine(QPointF(cx - 8, cy - 9), QPointF(cx + 8, cy + 9))

    def draw_compact_call(self, p, L):
        cy = L.center().y()
        muted = bool(self.mic_muted)
        color = RED if muted else ORANGE
        btn = QRectF(L.left() + 8, cy - 15, 30, 30)
        if self.hovered(btn):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 30))
            p.drawEllipse(btn)
        self.draw_mic(p, btn.center().x(), btn.center().y(), color, muted)
        self.buttons.append((btn, "call_mute"))
        left = self.meeting_left() if self.settings.get("meeting_clock", True) else None
        label = "Muted" if muted else (f"{math.ceil(left / 60)}m left" if left else "On a call")
        self.text(p, QRectF(L.left() + 42, L.top(), 110, L.height()), label, 13, color, QFont.DemiBold)
        self.text(p, QRectF(L.right() - 96, L.top(), 80, L.height()), fmt_time(time.time() - self.call_start), 15,
                  WHITE, QFont.DemiBold, Qt.AlignRight | Qt.AlignVCenter)

    def draw_hello(self, p, L, loop):
        """The handwritten hello, stroke by stroke; idle mode rewrites it every few seconds."""
        write, hold, fade = hello.WRITE, hello.HOLD, hello.FADE_OUT
        t = self.now - self.activity_t0 - 0.4   # let the island grow first
        ink = 1.0
        if loop and t > 0:
            t %= write + hold + fade
            ink = max(0.0, 1 - (t - write - hold) / fade) if t > write + hold else 1.0
        L = QRectF(L.center().x() - 160, L.top(), 320, 112)   # the island grows to this for hello (see tick)
        scale = min((L.width() - 60) / 638, (L.height() - 24) / 200)
        p.save()
        p.translate(L.center().x() - 319 * scale, L.center().y() - 100 * scale)
        p.scale(scale, scale)
        p.setOpacity(p.opacity() * ink)
        p.setPen(QPen(WHITE, 14.8883, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for pts, dur, delay in self.hello_strokes:
            k = hello.ease((t - delay) / dur)
            if k > 0:
                p.drawPolyline(QPolygonF(pts[:max(2, int(len(pts) * k))]))
        p.restore()

    def draw_activity(self, p, L):
        act = self.activity or {"kind": ""}
        kind = act["kind"]
        cy = L.center().y()
        left = QRectF(L.left() + 18, L.top(), L.width() / 2, L.height())
        right_edge = L.right() - 16
        right_box = QRectF(right_edge - 150, L.top(), 150, L.height())
        ra = Qt.AlignRight | Qt.AlignVCenter

        if kind == "volume":
            self.draw_volume_row(p, L, cy)
        elif kind == "hello":
            self.draw_hello(p, L, act["loop"])
        elif kind == "brightness":
            self.draw_sun(p, L.left() + 30, cy)
            frac = (self.brightness or 0) / 100
            self.draw_level(p, QRectF(L.left() + 54, cy - 3, L.width() - 54 - 64, 6), frac)
            self.text(p, QRectF(L.right() - 58, cy - 10, 40, 20), f"{self.brightness}%", 12, GRAY, QFont.DemiBold, ra)
        elif kind == "caps":
            on = self.caps
            self.text(p, left, "⇪  Caps Lock", 14, WHITE, QFont.DemiBold)
            self.text(p, right_box, "On" if on else "Off", 14, YELLOW if on else GRAY, QFont.DemiBold, ra)
        elif kind in ("charge", "unplug", "low") and self.battery:
            label, color = {"charge": ("Charging", GREEN), "unplug": ("On Battery", WHITE),
                            "low": ("Low Battery", RED)}[kind]
            x = L.left() + 18
            if kind == "charge":
                self.draw_bolt(p, x + 5, cy, 1.0)
                x += 18
            left_s = self.battery.secsleft
            if kind != "charge" and self.settings.get("battery_left", True) and \
                    left_s not in (psutil.POWER_TIME_UNKNOWN, psutil.POWER_TIME_UNLIMITED) and left_s > 0:
                label += f"  ·  {left_s // 3600}h {left_s // 60 % 60}m"
            self.text(p, QRectF(x, L.top(), 200, L.height()), label, 14, color, QFont.DemiBold)
            bl = self.draw_battery_icon(p, right_edge, cy, 28, 14, color)
            self.text(p, QRectF(bl - 60, L.top(), 52, L.height()), f"{int(self.battery.percent)}%", 14, color,
                      QFont.DemiBold, ra)
        elif kind == "track" and self.info:
            self.draw_art(p, QRectF(L.left() + 9, cy - 14, 28, 28), 8)
            tr = QRectF(L.left() + 46, L.top(), L.width() - 46 - 44, L.height())
            title = self.info["title"] + (f"  ·  {self.info['artist']}" if self.info["artist"] else "")
            self.text(p, tr, title, 13, WHITE, QFont.DemiBold, marquee=True)
            self.draw_bars(p, right_edge, cy, 16)
        elif kind == "clip":
            img = act.get("image")
            p.setPen(Qt.NoPen)
            p.setBrush(accent(60))
            p.drawEllipse(QPointF(L.left() + 28, cy), 12, 12)
            self.text(p, QRectF(L.left() + 16, L.top(), 24, L.height()), "✓", 14, BLUE, QFont.Bold, Qt.AlignCenter)
            if img is not None:
                self.text(p, QRectF(L.left() + 48, L.top(), 180, L.height()), "Image copied", 14, WHITE, QFont.DemiBold)
                self.draw_image(p, QRectF(right_edge - 44, cy - 15, 44, 30), 6, img, ("clip", act["until"]))
            else:
                self.text(p, QRectF(L.left() + 48, L.top(), 70, L.height()), "Copied", 14, WHITE, QFont.DemiBold)
                if act.get("text"):
                    self.text(p, QRectF(L.left() + 116, L.top(), right_edge - L.left() - 116, L.height()),
                              f"“{act['text']}”", 12, GRAY, align=ra)
        elif kind == "wifi":
            ssid = act.get("ssid")
            if ssid:
                self.text(p, left, "Wi‑Fi Connected", 14, BLUE, QFont.DemiBold)
                self.text(p, right_box, ssid, 13, GRAY, QFont.DemiBold, ra)
            else:
                self.text(p, left, "Wi‑Fi Disconnected", 14, RED, QFont.DemiBold)
                self.text(p, right_box, act.get("was") or "", 13, GRAY, QFont.DemiBold, ra)
        elif kind == "micmute":
            muted = act.get("muted")
            color = RED if muted else WHITE
            self.draw_mic(p, L.left() + 26, cy, color, muted)
            self.text(p, QRectF(L.left() + 44, L.top(), 220, L.height()),
                      "Microphone muted" if muted else "Microphone on", 14, color, QFont.DemiBold)
        elif kind in ("camera", "mic"):
            color = GREEN if kind == "camera" else ORANGE
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawEllipse(QPointF(L.left() + 24, cy), 5, 5)
            label = "Camera in use" if kind == "camera" else "Microphone in use"
            self.text(p, QRectF(L.left() + 38, L.top(), 180, L.height()), label, 14, color, QFont.DemiBold)
            self.text(p, QRectF(right_edge - 100, L.top(), 100, L.height()), act.get("app", ""), 13, GRAY,
                      QFont.DemiBold, ra)
        elif kind == "timer_done":
            pulse = 0.5 + 0.5 * math.sin(self.now * 8)
            self.draw_clock_icon(p, L.left() + 28, cy, ORANGE)
            self.text(p, QRectF(L.left() + 46, L.top(), 200, L.height()), act.get("label", "Timer done"), 15, ORANGE,
                      QFont.DemiBold)
            self.text(p, right_box, "Click to dismiss", 12, QColor(255, 255, 255, int(90 + 80 * pulse)), align=ra)
        elif kind in ("meeting_soon", "meeting_now"):
            e = act.get("event") or {}
            now_phase = kind == "meeting_now"
            self.draw_calendar_icon(p, L.left() + 30, cy, 22)
            link = e.get("link")
            right_w = (66 if link else 0) + 74
            self.text(p, QRectF(L.left() + 50, L.top(), L.width() - 50 - right_w - 16, L.height()),
                      e.get("title", "Meeting"), 13, WHITE, QFont.DemiBold, marquee=True)
            when = "Now" if now_phase else self.event_when(e)
            self.text(p, QRectF(right_edge - right_w, L.top(), 70, L.height()), when, 13,
                      GREEN if now_phase else ORANGE, QFont.DemiBold, ra)
            if link:
                self.join_button(p, QRectF(right_edge - 58, cy - 12, 58, 24), link)
        elif kind == "earbuds" and act.get("model") and L.height() > 90:   # just connected: 3D model turning
            size = L.height() - 24
            podview.draw(p, L.left() + 16 + size / 2, cy, size, act["model"], self.now - self.activity_t0)
            x = L.left() + 30 + size
            self.text(p, QRectF(x, cy - 34, right_edge - x, 24), act.get("name", "Headphones"), 15, WHITE,
                      QFont.DemiBold, marquee=True)
            self.text(p, QRectF(x, cy - 10, right_edge - x, 20), "Connected", 13, GREEN, QFont.DemiBold)
            batt = act.get("battery")
            if batt is not None:
                bc = RED if batt <= 20 else GREEN
                ring = QRectF(x, cy + 16, 18, 18)
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(bc.red(), bc.green(), bc.blue(), 60), 2.6))
                p.drawEllipse(ring)
                p.setPen(QPen(bc, 2.6, Qt.SolidLine, Qt.RoundCap))
                p.drawArc(ring, 90 * 16, -int(360 * 16 * batt / 100))
                self.text(p, QRectF(x + 26, cy + 15, 80, 20), f"{batt}%", 14, bc, QFont.DemiBold)
        elif kind == "earbuds":
            connected = act.get("connected", True)
            color = (RED if act.get("low") else WHITE) if connected else GRAY
            self.draw_earbuds_icon(p, L.left() + 30, cy, color)
            label = act.get("name", "Headphones")
            self.text(p, QRectF(L.left() + 50, L.top(), L.width() - 50 - 110, L.height()), label, 13, WHITE,
                      QFont.DemiBold, marquee=True)
            batt = act.get("battery")
            if connected and batt is not None:
                ring = QRectF(right_edge - 18, cy - 9, 18, 18)
                bc = RED if batt <= 20 else GREEN
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(bc.red(), bc.green(), bc.blue(), 60), 2.6))
                p.drawEllipse(ring)
                p.setPen(QPen(bc, 2.6, Qt.SolidLine, Qt.RoundCap))
                p.drawArc(ring, 90 * 16, -int(360 * 16 * batt / 100))
                self.text(p, QRectF(right_edge - 76, L.top(), 52, L.height()), f"{batt}%", 14, bc, QFont.DemiBold, ra)
            else:
                self.text(p, QRectF(right_edge - 100, L.top(), 100, L.height()),
                          "Connected" if connected else "Disconnected", 13, GREEN if connected else GRAY,
                          QFont.DemiBold, ra)
        elif kind == "message":
            self.draw_message(p, L, act)
        elif kind == "water":
            self.draw_glyph(p, "water", L.left() + 30, cy, BLUE, 1.1)
            self.text(p, QRectF(L.left() + 50, L.top(), 200, L.height()), "Time for some water", 14, WHITE,
                      QFont.DemiBold)
            self.text(p, right_box, f"{self.water_today()} / {self.water['goal']} glasses", 13, BLUE, QFont.DemiBold, ra)
        elif kind == "export":
            self.draw_glyph(p, "shelf", L.left() + 28, cy, ORANGE, 0.9)
            meta = f"{human(act['size'])} · {human(act['speed'])}/s · {fmt_time(act['secs'])}"
            mw = QFontMetrics(font(12)).horizontalAdvance(meta) + 4
            self.text(p, QRectF(L.left() + 48, L.top(), right_edge - L.left() - 48 - mw - 10, L.height()),
                      act["name"], 13, WHITE, QFont.DemiBold, marquee=True)
            self.text(p, QRectF(right_edge - mw, L.top(), mw, L.height()), meta, 12, ORANGE, align=ra)
        elif kind == "phone":
            call = act.get("call")
            self.draw_glyph(p, "phone", L.left() + 26, cy, GREEN if call else WHITE, 0.9)
            head = "Incoming call" if call else act.get("app", "Phone")
            hw = QFontMetrics(font(13, QFont.DemiBold)).horizontalAdvance(head) + 10
            self.text(p, QRectF(L.left() + 44, L.top(), hw, L.height()), head, 13, GREEN if call else GRAY,
                      QFont.DemiBold)
            line = "  ".join(t for t in (act.get("title", ""), act.get("body", "")) if t)
            self.text(p, QRectF(L.left() + 44 + hw, L.top(), right_edge - L.left() - 44 - hw, L.height()), line, 13,
                      WHITE, QFont.DemiBold, marquee=True)
        elif kind == "notice":
            self.text(p, QRectF(L.left() + 18, L.top(), L.width() - 36, L.height()), act.get("text", ""), 13, WHITE,
                      QFont.DemiBold, Qt.AlignCenter)
        elif kind == "download":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(48, 209, 88, 50))
            p.drawEllipse(QPointF(L.left() + 28, cy), 12, 12)
            p.setPen(QPen(GREEN, 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolyline(QPolygonF([QPointF(L.left() + 22.5, cy), QPointF(L.left() + 26.5, cy + 4),
                                      QPointF(L.left() + 33.5, cy - 4)]))
            meta = f"{human(act.get('size', 0))} · {act.get('where', 'Downloads')}"
            mw = QFontMetrics(font(12)).horizontalAdvance(meta) + 4
            self.text(p, QRectF(L.left() + 48, L.top(), right_edge - L.left() - 48 - mw - 10, L.height()),
                      act.get("name", ""), 13, WHITE, QFont.DemiBold, marquee=True)
            self.text(p, QRectF(right_edge - mw, L.top(), mw, L.height()), meta, 12, GRAY, align=ra)
        elif kind == "agent":
            done = act.get("state") == "done"
            p.save()
            p.translate(L.left() + 28, cy)
            p.rotate(0 if done else (self.now * 120) % 360)
            self.draw_glyph(p, "aicoding", 0, 0, QColor("#E58A64"), 0.95)
            p.restore()
            label = act.get("agent", "Claude Code")
            lw = QFontMetrics(font(13, QFont.DemiBold)).horizontalAdvance(label) + 8
            self.text(p, QRectF(L.left() + 46, L.top(), lw, L.height()), label, 13, WHITE, QFont.DemiBold)
            proj = act.get("project", "")
            pw = min(110, QFontMetrics(font(12)).horizontalAdvance(proj) + 4) if proj else 0
            self.text(p, QRectF(L.left() + 46 + lw, L.top(), right_edge - L.left() - 46 - lw - pw - 8, L.height()),
                      act.get("step", ""), 13, GREEN if done else GRAY, QFont.DemiBold if done else QFont.Normal)
            if proj:
                self.text(p, QRectF(right_edge - pw, L.top(), pw, L.height()), proj, 12, DIM, align=ra)
        elif kind == "stopwatch":
            self.draw_clock_icon(p, L.left() + 28, cy, YELLOW)
            self.text(p, QRectF(L.left() + 46, L.top(), 160, L.height()), "Stopwatch", 14, YELLOW, QFont.DemiBold)
            tot = act.get("total", 0)
            self.text(p, right_box, f"{fmt_time(tot)}.{int(tot * 10) % 10}", 15, WHITE, QFont.DemiBold, ra)

    def draw_cover(self, p, rect, img):
        """Draw img filling rect, cropping the overflow (like CSS object-fit: cover)."""
        iw, ih = img.width(), img.height()
        if iw <= 0 or ih <= 0:
            return
        ra = rect.width() / rect.height()
        if iw / ih > ra:
            sw = ih * ra
            src = QRectF((iw - sw) / 2, 0, sw, ih)
        else:
            sh = iw / ra
            src = QRectF(0, (ih - sh) / 2, iw, sh)
        p.drawImage(rect, img, src)

    def draw_expanded_video(self, p, L):
        i = self.info
        if self.video_frame is not None:
            self.draw_cover(p, L, self.video_frame)
        else:
            if self.art is not None:
                self.draw_cover(p, L, self.art)
                p.fillRect(L, QColor(0, 0, 0, 170))
            msg = {
                "minimized": "Spotify is minimized.\nRestore its window to see the video.",
                "closed": "Open Spotify to see the video.",
                "blank": "No video right now.\nPlay a song with a Canvas and open Spotify's Now Playing view "
                         "(right-click the island → Choose Spotify video area if it's elsewhere).",
            }.get(self.video_status, "")
            p.setFont(font(12))
            p.setPen(GRAY)
            p.drawText(QRectF(L.left() + 34, L.top() + 56, L.width() - 68, 120), Qt.AlignCenter | Qt.TextWordWrap, msg)

        top = QLinearGradient(0, L.top(), 0, L.top() + 64)
        top.setColorAt(0, QColor(0, 0, 0, 150))
        top.setColorAt(1, QColor(0, 0, 0, 0))
        p.fillRect(QRectF(L.left(), L.top(), L.width(), 64), top)
        bottom = QLinearGradient(0, L.bottom() - 150, 0, L.bottom())
        bottom.setColorAt(0, QColor(0, 0, 0, 0))
        bottom.setColorAt(0.55, QColor(0, 0, 0, 170))
        bottom.setColorAt(1, QColor(0, 0, 0, 240))
        p.fillRect(QRectF(L.left(), L.bottom() - 150, L.width(), 150), bottom)

        self.icon_button(p, L.left() + 28, L.top() + 26, "spotify", 30)
        self.icon_button(p, L.right() - 28, L.top() + 26, "page_media", 30)

        self.text(p, QRectF(L.left() + 22, L.bottom() - 112, L.width() - 44, 24), i["title"], 16, WHITE, QFont.DemiBold,
                  marquee=True, fade_edges=False)
        self.text(p, QRectF(L.left() + 22, L.bottom() - 90, L.width() - 44, 20), i["artist"] or "", 13, GRAY)
        y = L.bottom() - 62
        if self.now - self.vol_changed_at < 1.5:
            self.draw_volume_row(p, L, y)
        elif i["end"]:
            pos = self.shown_position()
            track = QRectF(L.left() + 22, y - 2, L.width() - 44, 4)
            self.draw_scrubber(p, track, pos / i["end"], SPOTIFY_GREEN)
        cx, cy = L.center().x(), L.bottom() - 32
        self.icon_button(p, cx - 112, cy, "shuffle", 34)
        self.icon_button(p, cx - 56, cy, "prev", 38)
        self.icon_button(p, cx, cy, "toggle", 44)
        self.icon_button(p, cx + 56, cy, "next", 38)
        self.icon_button(p, cx + 112, cy, "repeat", 34)

    def draw_expanded_yt(self, p, L):
        i = self.info
        vr = QRectF(L.left() + 12, L.top() + 12, YT_VIDEO_W, YT_VIDEO_H)
        # backdrop under the video window (also what you see while it loads or if there's no video)
        if self.art is not None:
            self.draw_image(p, vr, 10, self.art, "yt_bg")
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 175))
            p.drawRoundedRect(vr, 10, 10)
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(24, 24, 24))
            p.drawRoundedRect(vr, 10, 10)
        msg = {
            "nokey": "To show music videos, add a free YouTube API key:\n"
                     "right-click the island → Set YouTube API key…",
            "searching": "Finding the music video…",
            "loading": "Loading video…",
            "ready": "",
            "notfound": "No playable music video found for this song.",
        }.get(self.yt_status, self.yt_status)
        if msg:
            p.setFont(font(12))
            p.setPen(GRAY)
            p.drawText(vr.adjusted(24, 0, -24, 0), Qt.AlignCenter | Qt.TextWordWrap, msg)

        spotify = is_spotify(i)
        ty = vr.bottom() + 10
        tw = L.width() - 44 - (66 if spotify else 34)
        self.text(p, QRectF(L.left() + 22, ty, tw, 22), i["title"], 15, WHITE, QFont.DemiBold, marquee=True)
        self.text(p, QRectF(L.left() + 22, ty + 21, tw, 18), i["artist"] or "", 12, GRAY)
        self.icon_button(p, L.right() - 28, ty + 20, "page_media", 30)
        if spotify:
            self.icon_button(p, L.right() - 60, ty + 20, "spotify", 30)

        y = vr.bottom() + 58
        if self.now - self.vol_changed_at < 1.5:
            self.draw_volume_row(p, L, y)
        elif i["end"]:
            pos = self.shown_position()
            self.text(p, QRectF(L.left() + 18, y - 9, 42, 18), fmt_time(pos), 11, GRAY)
            self.text(p, QRectF(L.right() - 60, y - 9, 42, 18), "-" + fmt_time(i["end"] - pos), 11, GRAY,
                      align=Qt.AlignRight | Qt.AlignVCenter)
            track = QRectF(L.left() + 64, y - 2, L.width() - 128, 4)
            self.draw_scrubber(p, track, pos / i["end"], SPOTIFY_GREEN if spotify else WHITE)
        cx, cy = L.center().x(), vr.bottom() + 88
        if spotify or i.get("can_shuffle") or i.get("can_repeat"):
            self.icon_button(p, cx - 120, cy, "shuffle", 34)
            self.icon_button(p, cx + 120, cy, "repeat", 34)
        self.icon_button(p, cx - 60, cy, "prev", 38)
        self.icon_button(p, cx, cy, "toggle", 44)
        self.icon_button(p, cx + 60, cy, "next", 38)

    def draw_earbuds_icon(self, p, cx, cy, color):
        """Two little earbuds (stem + bud), drawn rather than an emoji so it matches the other icons."""
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        for sx in (-1, 1):
            x = cx + sx * 5.5
            p.drawEllipse(QPointF(x, cy - 3.5), 4.2, 4.2)
            p.drawRoundedRect(QRectF(x - 1.6 + sx * 1.6, cy - 2, 3.2, 10.5), 1.6, 1.6)

    def draw_progress(self, p, bar_l, bar_r, x, y, tint, moving):
        """Song progress in the style picked under Appearance → Progress bar."""
        style = self.settings.get("progress", "wave")
        p.setBrush(Qt.NoBrush)
        if style == "pixels":   # square pixels that shimmer, brightest near the head
            p.setPen(Qt.NoPen)
            k, n = bar_l, 0
            while k <= bar_r:
                played = k <= x
                a = 60 if not played else int(150 + 105 * (0.5 + 0.5 * math.sin(self.now * 6 - n * 0.6))
                                              * min(1.0, 1 - (x - k) / max(1.0, x - bar_l) * 0.6))
                c = QColor(tint) if played else QColor(255, 255, 255)
                c.setAlpha(a)
                p.setBrush(c)
                p.drawRect(QRectF(k, y - 2, 4, 4))
                k, n = k + 6, n + 1
            p.setBrush(WHITE)
            p.drawRect(QRectF(x - 3, y - 3, 6, 6))
            return
        if style == "comet":   # fading tail, pulsing head and a few sparks
            tail = QLinearGradient(QPointF(bar_l, y), QPointF(x, y))
            tail.setColorAt(0, QColor(tint.red(), tint.green(), tint.blue(), 0))
            tail.setColorAt(1, tint)
            p.setPen(QPen(QColor(255, 255, 255, 40), 2.6, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(x, y), QPointF(bar_r, y))
            p.setPen(QPen(QBrush(tail), 3, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(bar_l, y), QPointF(x, y))
            pulse = 1 + (0.25 * math.sin(self.now * 7) if moving else 0)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(tint.red(), tint.green(), tint.blue(), 70))
            p.drawEllipse(QPointF(x, y), 9 * pulse, 9 * pulse)
            if moving:
                for n in range(5):
                    age = (self.now * 1.6 + n / 5) % 1.0
                    p.setBrush(QColor(255, 255, 255, int(200 * (1 - age))))
                    p.drawEllipse(QPointF(x - age * 26, y + math.sin(n * 2.3 + self.now) * 6 * age), 1.4, 1.4)
            p.setBrush(WHITE)
            p.drawEllipse(QPointF(x, y), 4.5, 4.5)
            return
        if style == "simple":
            p.setPen(QPen(tint, 2.6, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(bar_l, y), QPointF(x, y))
        else:   # wave: ripples while playing, flat when paused
            amp = 3.2 if moving else 1.2
            phase = self.now * 5.5 if moving else 0
            wave = QPainterPath(QPointF(bar_l, y))
            k = bar_l
            while k <= x:
                wave.lineTo(k, y + amp * math.sin((k - bar_l) / 18 * 2 * math.pi - phase))
                k += 2
            p.setPen(QPen(tint, 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(wave)
        p.setPen(QPen(QColor(255, 255, 255, 50), 2.6, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(x + 6, y), QPointF(bar_r, y))
        p.setPen(Qt.NoPen)
        p.setBrush(WHITE)
        p.drawRoundedRect(QRectF(x - 2, y - 8, 4, 16), 2, 2)

    def draw_expanded_mini(self, p, L):
        """Compact Now Playing: the album's colour washes the card, page icons along the top, the player below."""
        a = QColor(self.accent)
        wash = QLinearGradient(L.topLeft(), L.topRight())
        wash.setColorAt(0, QColor.fromHslF(a.hslHueF() if a.hslHueF() >= 0 else 0.6, a.hslSaturationF(), 0.10))
        wash.setColorAt(1, QColor.fromHslF(a.hslHueF() if a.hslHueF() >= 0 else 0.6, a.hslSaturationF(), 0.34))
        p.fillRect(L.adjusted(-2, -2, 2, 2), wash)
        shade = QLinearGradient(L.topLeft(), L.bottomLeft())
        shade.setColorAt(0.55, QColor(0, 0, 0, 0))
        shade.setColorAt(1, QColor(0, 0, 0, 120))
        p.fillRect(L.adjusted(-2, -2, 2, 2), shade)
        # page icons: the open one white, the rest grey; gear on the right
        cy, x = L.top() + 17, L.left() + 30
        keys = [k for k, _ in DOCK if k in self.pages()][:10]
        for key in keys:
            box = QRectF(x - 12, cy - 12, 24, 24)
            on = key == "media"
            self.draw_glyph(p, key, x, cy, WHITE if on or self.hovered(box) else GRAY, 0.85)
            self.buttons.append((box, "page:" + key))
            x += 28
        gear = QRectF(L.right() - 36, cy - 12, 24, 24)
        p.setPen(QPen(QColor(255, 255, 255, 40), 1))
        p.drawLine(QPointF(gear.left() - 8, cy - 8), QPointF(gear.left() - 8, cy + 8))
        self.draw_glyph(p, "open_settings", gear.center().x(), cy, WHITE if self.hovered(gear) else GRAY, 0.85)
        self.buttons.append((gear, "open_settings"))
        self.draw_expanded_media(p, QRectF(L.left(), L.top() + 34, L.width(), L.height() - 34), wash=False)

    def draw_expanded_media(self, p, L, wash=True):
        """Now Playing: cover with the app badge, big title, controls on the right, wavy progress, volume."""
        i = self.info
        spotify = is_spotify(i)
        tint = QColor(self.accent)
        if tint.lightnessF() < 0.55:   # keep the artist line and wave readable on black
            tint = QColor.fromHslF(tint.hslHueF() if tint.hslHueF() >= 0 else 0.6, min(1.0, tint.hslSaturationF()), 0.7)
        # soft glow of the album colour behind everything
        if wash and self.settings.get("music_bg", "album") == "album":
            p.save()
            p.setClipRect(L)
            glow = QRadialGradient(QPointF(L.left() + 80, L.top() + 70), L.width() * 0.75)
            glow.setColorAt(0, QColor(self.accent.red(), self.accent.green(), self.accent.blue(), 95))
            glow.setColorAt(1, QColor(0, 0, 0, 0))
            p.fillRect(L, glow)
            p.restore()

        small = L.width() < 500   # the compact card
        art = 74 if small else 84
        art_rect = QRectF(L.left() + 22, L.top() + (6 if small else 14), art, art)
        self.draw_art(p, art_rect, 14)
        if spotify:   # app badge on the cover's corner
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0))
            p.drawEllipse(QPointF(art_rect.right() - 4, art_rect.bottom() - 4), 14, 14)
            self.draw_spotify_logo(p, art_rect.right() - 4, art_rect.bottom() - 4, 10.5)
        has_video = spotify or self.video_source == "youtube"
        if has_video:
            self.buttons.append((art_rect, "video"))   # click the cover to see the video

        cy = art_rect.center().y()
        right = L.right() - (26 if small else 34)
        step, big, size = (46, 46, 38) if small else (62, 54, 46)
        self.icon_button(p, right, cy, "next", size)
        self.icon_button(p, right - step, cy, "toggle", big)
        self.icon_button(p, right - 2 * step, cy, "prev", size)
        tx = art_rect.right() + (16 if small else 22)
        tw = right - 2 * step - size * 0.75 - tx
        self.text(p, QRectF(tx, cy - 26, tw, 30), i["title"], 18 if small else 22, WHITE, QFont.Bold, marquee=True)
        self.text(p, QRectF(tx, cy + 4, tw, 22), i["artist"] or "Unknown artist", 14 if small else 15, tint,
                  QFont.DemiBold)

        # progress: a gentle wave for the part that has played, a flat line for the rest
        y = art_rect.bottom() + (20 if small else 26)
        bar_l, bar_r = L.left() + 22, L.right() - 22
        end = i["end"] or 0
        pos = self.shown_position() if end else 0
        frac = max(0.0, min(1.0, pos / end)) if end else 0
        x = bar_l + (bar_r - bar_l) * frac
        self.draw_progress(p, bar_l, bar_r, x, y, tint, i["playing"] and not self.scrubbing)
        if end:
            self.progress_hit = (QRectF(bar_l - 4, y - 12, bar_r - bar_l + 8, 24), bar_l, bar_r - bar_l)

        # times and volume
        by = y + (24 if small else 28)
        mono = QFont("Consolas")
        mono.setPixelSize(13)
        p.setFont(mono)
        p.setPen(GRAY)
        p.drawText(QRectF(bar_l, by - 10, 80, 20), Qt.AlignLeft | Qt.AlignVCenter, fmt_time(pos) if end else "--:--")
        p.drawText(QRectF(bar_r - 80, by - 10, 80, 20), Qt.AlignRight | Qt.AlignVCenter,
                   "-" + fmt_time(end - pos) if end else "--:--")
        vw = 110 if small else 150
        vx = L.center().x() - vw / 2 + 10
        self.draw_speaker(p, vx - 26, by, self.vol_muted, GRAY)
        track = QRectF(vx, by - 2, vw, 4)
        self.draw_level(p, track, 0 if self.vol_muted else (self.vol_level or 0))
        self.vol_hit = track.adjusted(-8, -12, 8, 12)
        if self.lyrics_shown():
            self.draw_lyrics(p, QRectF(bar_l, by + 16, bar_r - bar_l, 40))


def make_tray_icon():
    ico = os.path.join(ASSETS, "islet.ico")
    if os.path.exists(ico):
        return QIcon(ico)
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(255, 255, 255), 3))
    p.setBrush(QColor(0, 0, 0))
    p.drawRoundedRect(QRectF(4, 20, 56, 24), 12, 12)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(52, 211, 107))
    p.drawEllipse(QRectF(42, 28, 8, 8))
    p.end()
    return QIcon(pm)


def self_test(report_path):
    """Hidden diagnostic (Islet.exe --self-test report.json): checks every component of a packaged build."""
    import json
    results = {"version": VERSION, "frozen": FROZEN}
    for name in ("icalendar", "recurring_ical_events", "yt_dlp", "pycaw.pycaw", "wmi",
                 "winrt.windows.media.control", "winrt.windows.devices.enumeration", "winrt.windows.media"):
        try:
            __import__(name)
            results[name] = "ok"
        except Exception as exc:
            results[name] = f"FAIL {exc}"
    results["icon"] = "ok" if os.path.exists(os.path.join(ASSETS, "islet.ico")) else "FAIL missing"
    app = QApplication(sys.argv)
    try:
        results["volume"] = "ok" if Volume().read() is not None else "no device"
    except Exception as exc:
        results["volume"] = f"FAIL {exc}"
    try:   # camera bubble: Qt's camera libraries are packaged (lists cameras, doesn't turn one on)
        results["cameras"] = len(camera.devices())
    except Exception as exc:
        results["cameras"] = f"FAIL {exc}"
    try:   # screen text: Windows OCR reads a rendered line back
        pic = QImage(420, 70, QImage.Format_ARGB32)
        pic.fill(QColor("white"))
        q = QPainter(pic)
        q.setFont(font(30))
        q.setPen(QColor("black"))
        q.drawText(QRectF(pic.rect()), Qt.AlignCenter, "Islet 2468")
        q.end()
        results["ocr"] = "ok" if "2468" in ocr.recognize(pic) else "FAIL unread"
    except Exception as exc:
        results["ocr"] = f"FAIL {exc}"
    results["fps_reading"] = "ok" if gamestats.composed_frames() is not None else "FAIL"
    try:   # Bluetooth headphones: one scan, the same way the island's watcher does it
        import winrt.system as wsys
        from winrt.windows.devices.enumeration import DeviceInformation, DeviceInformationKind
        bt = BluetoothWorker.__new__(BluetoothWorker)   # no watcher thread, just the scan
        bt._sys, bt._D, bt._K = wsys, DeviceInformation, DeviceInformationKind
        devs = asyncio.run(bt._scan())
        results["bluetooth"] = f"{sum(d['connected'] for d in devs.values())} connected of {len(devs)} audio devices"
    except Exception as exc:
        results["bluetooth"] = f"FAIL {exc}"
    try:   # the voice Islet speaks with for screen-reader users, muted
        import comtypes.client
        v = comtypes.client.CreateObject("SAPI.SpVoice", dynamic=True)
        v.Volume = 0
        v.Speak("Islet", 0)
        results["speech"] = "ok"
    except Exception as exc:
        results["speech"] = f"FAIL {type(exc).__name__}: {exc}"

    class _Host:  # minimal stand-in for the island so VideoWindow can be created
        menu = QMenu()

        def on_button(self, _):
            pass

    win = VideoWindow(_Host())
    win.setGeometry(-2000, -2000, 320, 180)
    win.show()
    win.load("jNQXAC9IVRw", 1)   # short public test video that allows embedding

    def finish():
        def got(state):
            results["webengine_player_state"] = state
            with open(report_path, "w", encoding="utf-8") as f:
                json.dump(results, f, indent=2)
            app.quit()
        win.view.page().runJavaScript("ready ? player.getPlayerState() : 'not ready'", 0, got)

    QTimer.singleShot(12000, finish)
    app.exec()


def main():
    if "--self-test" in sys.argv:
        self_test(sys.argv[sys.argv.index("--self-test") + 1])
        return
    for _ in range(40 if "--restarted" in sys.argv else 1):   # after a restart, wait for the old Islet to exit
        mutex = kernel32.CreateMutexW(None, False, "Local\\WinIslandSingleInstance")  # noqa: F841 (kept alive)
        if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
            break
        kernel32.CloseHandle(mutex)
        time.sleep(0.25)
    else:
        return

    try:  # own taskbar identity, so Islet's windows show the Islet icon instead of Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Islet.App")
    except Exception:
        pass
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(DISPLAY_NAME)
    app.setWindowIcon(make_tray_icon())

    global FAMILY
    families = set(QFontDatabase.families())
    for name in ("Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI"):
        if name in families:
            FAMILY = name
            break

    island = Island(MediaWorker(), SensorWorker())
    bluetooth = BluetoothWorker()
    bluetooth.changed.connect(island.on_bluetooth)
    island.show()

    tray = QSystemTrayIcon(make_tray_icon(), app)
    tray.setToolTip("Islet - click for Settings")
    tray.setContextMenu(island.menu)
    tray.activated.connect(lambda reason: island.open_settings()
                           if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) else None)
    tray.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
