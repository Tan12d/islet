"""Window cards with live thumbnails: the taskbar's hover previews and an island-styled Alt+Tab switcher."""
import ctypes
from ctypes import wintypes

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

import taskbar
from thumbs import Thumb, round_corners

PAD, GAP, TITLE_H = 14, 10, 26


class Cards(QWidget):
    """A grid of windows: each card is a live thumbnail with the app's icon and the window's title."""
    picked = Signal(int)
    closed = Signal(int)

    def __init__(self, card_w=220, card_h=150, cols=5, closable=False):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.card_w, self.card_h, self.cols, self.closable = card_w, card_h, cols, closable
        self.items, self.thumbs, self.sel, self.hover = [], [], 0, -1
        self.setStyleSheet("background:#000;")

    def set_windows(self, items, icon_for):
        """items: [(hwnd, title, exe)]"""
        self.drop_thumbs()
        self.items, self.icon_for = items, icon_for
        cols = max(1, min(self.cols, len(items)))
        rows = (len(items) + cols - 1) // cols
        self.resize(PAD * 2 + cols * self.card_w + (cols - 1) * GAP, PAD * 2 + rows * self.card_h + (rows - 1) * GAP)

    def card(self, n):
        cols = max(1, min(self.cols, len(self.items)))
        r, c = divmod(n, cols)
        return QRectF(PAD + c * (self.card_w + GAP), PAD + r * (self.card_h + GAP), self.card_w, self.card_h)

    def close_box(self, n):
        c = self.card(n)
        return QRectF(c.right() - 26, c.top() + 4, 22, 20)

    def showEvent(self, _):
        hwnd = int(self.winId())
        round_corners(hwnd)
        self.drop_thumbs()
        scale = self.devicePixelRatioF()
        for n, (h, _, _) in enumerate(self.items):
            t = Thumb(hwnd, h)
            c = self.card(n)
            t.place(c.left() + 6, c.top() + TITLE_H, c.width() - 12, c.height() - TITLE_H - 6, scale)
            self.thumbs.append(t)

    def hideEvent(self, _):
        self.drop_thumbs()

    def drop_thumbs(self):
        for t in self.thumbs:
            t.close()
        self.thumbs = []

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#000"))
        f = QFont(self.font().family(), 9)
        fm = QFontMetrics(f)
        p.setFont(f)
        for n, (h, title, exe) in enumerate(self.items):
            c = self.card(n)
            if n == self.sel or n == self.hover:
                p.setPen(QPen(QColor(255, 255, 255, 200 if n == self.sel else 60), 2))
                p.setBrush(QColor(255, 255, 255, 22 if n == self.sel else 12))
                p.drawRoundedRect(c.adjusted(1, 1, -1, -1), 10, 10)
            pix = self.icon_for(exe)
            p.drawPixmap(QRectF(c.left() + 8, c.top() + 5, 16, 16), pix, QRectF(pix.rect()))
            p.setPen(QColor("#f2f2f7"))
            room = int(c.width() - 40 - (24 if self.closable else 0))
            p.drawText(QRectF(c.left() + 30, c.top() + 3, room, 20), Qt.AlignVCenter, fm.elidedText(title, Qt.ElideRight, room))
            if self.closable and n == self.hover:
                p.setPen(QPen(QColor("#f2f2f7"), 1.5))
                b = self.close_box(n).adjusted(6, 5, -6, -5)
                p.drawLine(b.topLeft(), b.bottomRight())
                p.drawLine(b.topRight(), b.bottomLeft())

    def at(self, pos):
        return next((n for n in range(len(self.items)) if self.card(n).contains(pos)), -1)

    def mouseMoveEvent(self, e):
        n = self.at(e.position())
        if n != self.hover:
            self.hover = n
            self.update()

    def leaveEvent(self, _):
        self.hover = -1
        self.update()

    def mouseReleaseEvent(self, e):
        n = self.at(e.position())
        if n < 0:
            return
        h = self.items[n][0]
        if self.closable and self.close_box(n).contains(e.position()):
            self.closed.emit(h)
        else:
            self.picked.emit(h)


# ---- Alt+Tab ------------------------------------------------------------------------------------------------------ #
u32 = ctypes.WinDLL("user32")
k32 = ctypes.WinDLL("kernel32")
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
u32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
u32.SetWindowsHookExW.restype = wintypes.HHOOK
u32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
u32.CallNextHookEx.restype = LRESULT
u32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
u32.GetAsyncKeyState.restype = ctypes.c_short
k32.GetModuleHandleW.restype = wintypes.HMODULE


class KBD(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


ALTS = (0x12, 0xA4, 0xA5)


class Switcher:
    """Takes over Alt+Tab while on: a low-level keyboard hook swallows Alt+Tab and drives our cards instead."""

    def __init__(self, icon_for):
        self.cards = Cards(cols=5)
        self.cards.picked.connect(self.pick)
        self.icon_for, self.hook, self.proc, self.armed = icon_for, None, HOOKPROC(self.on_key), False

    def enable(self, on):
        if on and not self.hook:
            self.hook = u32.SetWindowsHookExW(13, self.proc, k32.GetModuleHandleW(None), 0)   # WH_KEYBOARD_LL
        elif not on and self.hook:
            u32.UnhookWindowsHookEx(self.hook)
            self.hook = None
            self.cards.hide()

    def on_key(self, code, msg, lp):
        """Keep this quick: Windows drops a hook that stalls the keyboard. Real work runs on the next loop turn."""
        if code == 0:
            k = ctypes.cast(lp, ctypes.POINTER(KBD)).contents
            down, injected = msg in (0x100, 0x104), bool(k.flags & 0x10)
            showing = self.armed   # Alt+Tab pressed and Alt not let go yet
            if not injected:
                if k.vkCode == 0x09 and down and k.flags & 0x20:   # Tab with Alt held
                    self.armed = True
                    back = bool(u32.GetAsyncKeyState(0x10) & 0x8000)
                    QTimer.singleShot(0, lambda: self.step(-1 if back else 1))
                    return 1
                if showing and down and k.vkCode in (0x1B, 0x25, 0x27):   # Esc, Left, Right
                    QTimer.singleShot(0, lambda v=k.vkCode: self.cancel() if v == 0x1B else self.step(-1 if v == 0x25 else 1))
                    return 1
                if showing and not down and k.vkCode in ALTS:
                    QTimer.singleShot(0, self.commit)
                    return 1   # held back; commit() lets it go behind a dummy key so the app's menu doesn't open
        return u32.CallNextHookEx(None, code, msg, lp)

    def step(self, d):
        if not self.cards.isVisible():
            wins = taskbar.app_windows()
            if not wins:
                return
            self.cards.set_windows(wins, self.icon_for)
            self.cards.sel = (1 if len(wins) > 1 else 0) if d > 0 else len(wins) - 1
            scr = QGuiApplication.screenAt(QGuiApplication.primaryScreen().geometry().center()) or \
                QGuiApplication.primaryScreen()
            g = scr.availableGeometry()
            self.cards.move(g.center().x() - self.cards.width() // 2, g.top() + 70)
            self.cards.show()
        else:
            self.cards.sel = (self.cards.sel + d) % max(1, len(self.cards.items))
        self.cards.update()

    def release_alt(self):
        u32.keybd_event(0xE8, 0, 0, 0)   # an unassigned key between Alt down and up
        u32.keybd_event(0xE8, 0, 2, 0)
        u32.keybd_event(0x12, 0, 2, 0)

    def commit(self):
        self.armed = False
        items, sel = self.cards.items, self.cards.sel
        self.cards.hide()
        self.release_alt()
        if 0 <= sel < len(items):
            taskbar.focus(items[sel][0])

    def cancel(self):
        self.armed = False
        self.cards.hide()

    def pick(self, hwnd):
        self.cards.hide()
        if u32.GetAsyncKeyState(0x12) & 0x8000:
            self.release_alt()
        taskbar.focus(hwnd)
