"""Live window thumbnails drawn by Windows (DWM) into our own windows: taskbar previews and the Alt+Tab switcher."""
import ctypes
from ctypes import wintypes

dwm = ctypes.WinDLL("dwmapi")


class PROPS(ctypes.Structure):
    _fields_ = [("dwFlags", wintypes.DWORD), ("rcDestination", wintypes.RECT), ("rcSource", wintypes.RECT),
                ("opacity", ctypes.c_ubyte), ("fVisible", wintypes.BOOL), ("fSourceClientAreaOnly", wintypes.BOOL)]


dwm.DwmRegisterThumbnail.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)]
dwm.DwmUnregisterThumbnail.argtypes = [ctypes.c_void_p]
dwm.DwmUpdateThumbnailProperties.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROPS)]
dwm.DwmQueryThumbnailSourceSize.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.SIZE)]
dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]


def round_corners(hwnd):
    """Windows 11 rounds the corners of our frameless window (DWMWA_WINDOW_CORNER_PREFERENCE = round)."""
    v = ctypes.c_int(2)
    dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(v), 4)


class Thumb:
    """One live thumbnail of window `src`, shown inside window `dest`."""

    def __init__(self, dest, src):
        self.handle = ctypes.c_void_p()
        self.ok = dwm.DwmRegisterThumbnail(dest, src, ctypes.byref(self.handle)) == 0

    def source_size(self):
        size = wintypes.SIZE()
        if self.ok and dwm.DwmQueryThumbnailSourceSize(self.handle, ctypes.byref(size)) == 0:
            return size.cx, size.cy
        return 0, 0

    def place(self, x, y, w, h, scale=1.0):
        """Fit the thumbnail inside the box (logical pixels; scale = the window's device pixel ratio)."""
        sw, sh = self.source_size()
        if not self.ok or sw <= 0 or sh <= 0:
            return None
        k = min(w / sw, h / sh)
        tw, th = sw * k, sh * k
        left, top = x + (w - tw) / 2, y + (h - th) / 2
        p = PROPS()
        p.dwFlags = 0x1 | 0x4 | 0x8 | 0x10   # destination, opacity, visible, client area only
        p.rcDestination = wintypes.RECT(int(left * scale), int(top * scale), int((left + tw) * scale),
                                        int((top + th) * scale))
        p.opacity, p.fVisible, p.fSourceClientAreaOnly = 255, True, False
        dwm.DwmUpdateThumbnailProperties(self.handle, ctypes.byref(p))
        return left, top, tw, th

    def close(self):
        if self.ok:
            dwm.DwmUnregisterThumbnail(self.handle)
            self.ok = False
