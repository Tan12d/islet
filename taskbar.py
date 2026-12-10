"""Islet's own taskbar: Start, pinned and open apps, the song, quick settings and the clock, drawn like the island."""
import ctypes
import math
import os
import time
from ctypes import wintypes

import psutil
from PySide6.QtCore import QDate, QFileInfo, QLocale, QPoint, QPointF, QProcess, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFileIconProvider, QMenu, QWidget

u32 = ctypes.WinDLL("user32")
dwm = ctypes.WinDLL("dwmapi")
H = wintypes.HWND
for name, args, res in (("GetWindow", [H, ctypes.c_uint], H), ("GetForegroundWindow", [], H),
                        ("IsWindowVisible", [H], wintypes.BOOL), ("IsIconic", [H], wintypes.BOOL),
                        ("IsZoomed", [H], wintypes.BOOL), ("GetWindowLongW", [H, ctypes.c_int], wintypes.LONG),
                        ("GetWindowTextLengthW", [H], ctypes.c_int),
                        ("GetWindowTextW", [H, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
                        ("GetClassNameW", [H, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
                        ("GetWindowThreadProcessId", [H, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
                        ("ShowWindow", [H, ctypes.c_int], wintypes.BOOL), ("SetForegroundWindow", [H], wintypes.BOOL),
                        ("PostMessageW", [H, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL)):
    f = getattr(u32, name)
    f.argtypes, f.restype = args, res
dwm.DwmGetWindowAttribute.argtypes = [H, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, H, wintypes.LPARAM)
SKIP_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
SLOT, HEIGHT = 44, 48
# dock magnification: icons grow along a cosine bump under the pointer and push their neighbours apart
ICON, PAD, MAX_SCALE, EFFECT = 28, 16, 1.8, 240
HEAD = int(ICON * (MAX_SCALE - 1)) + 10   # clear space above the bar that grown icons rise into


def dock_scales(centers, mouse):
    """Target scale per icon: 1 outside the effect width, up to MAX_SCALE right under the pointer."""
    if mouse is None:
        return [1.0] * len(centers)
    out = []
    for c in centers:
        theta = (c - (mouse - EFFECT / 2)) / EFFECT * 2 * math.pi
        out.append(1.0 if not 0 <= theta <= 2 * math.pi else 1 + (1 - math.cos(theta)) / 2 * (MAX_SCALE - 1))
    return out


def app_windows():
    """[(hwnd, title, exe)] of the windows Windows' own taskbar would list, front-most first."""
    me, out = os.getpid(), []

    def visit(h, _):
        if not u32.IsWindowVisible(h) or u32.GetWindow(h, 4):   # GW_OWNER: dialogs belong to their owner
            return True
        ex = u32.GetWindowLongW(h, -20)
        if ex & 0x80 and not ex & 0x40000:   # tool window, not marked as an app window
            return True
        n = u32.GetWindowTextLengthW(h)
        cloaked = ctypes.c_int(0)
        dwm.DwmGetWindowAttribute(h, 14, ctypes.byref(cloaked), 4)   # DWMWA_CLOAKED: other desktops, suspended apps
        cls = ctypes.create_unicode_buffer(64)
        u32.GetClassNameW(h, cls, 64)
        if not n or cloaked.value or cls.value in SKIP_CLASSES:
            return True
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value == me:
            return True
        try:
            exe = psutil.Process(pid.value).exe()
        except (psutil.Error, OSError):
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        u32.GetWindowTextW(h, buf, n + 1)
        out.append((int(h), buf.value, exe))
        return True

    u32.EnumWindows(ENUM(visit), 0)
    return out


def focus(hwnd):
    if u32.IsIconic(hwnd):
        u32.ShowWindow(hwnd, 9)   # SW_RESTORE
    u32.keybd_event(0x12, 0, 0, 0)   # a tap of Alt lets a background app hand over the foreground
    u32.keybd_event(0x12, 0, 2, 0)
    u32.SetForegroundWindow(hwnd)


def press(*keys):
    for k in keys:
        u32.keybd_event(k, 0, 0, 0)
    for k in reversed(keys):
        u32.keybd_event(k, 0, 2, 0)


def app_name(exe):
    return os.path.splitext(os.path.basename(exe))[0]


class Bar(QWidget):
    """A bar along the bottom of the main screen. Style "notch" hangs from the edge, "island" floats above it."""

    def __init__(self, island, fullscreen):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.isl, self.fullscreen = island, fullscreen   # fullscreen(own_hwnd) -> bool, from island.py
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.icons, self.apps, self.slots, self.hover, self.offset = {}, [], [], None, 0.0
        self.scales, self.mouse, self.bounce = {}, None, {}   # dock state: exe -> current scale, pointer x, click time
        self.anim = QTimer(self, interval=16, timeout=self.animate)
        self.timer = QTimer(self, interval=40, timeout=self.step)
        self.start, self.preview, self.preview_for = None, None, None
        self.preview_wait = QTimer(self, singleShot=True, interval=450, timeout=self.show_preview)
        self.refresh = QTimer(self, interval=1000, timeout=self.update_apps)

    # ---- state ----
    def on(self):
        return bool(self.isl.settings.get("islet_taskbar"))

    def apply(self):
        if not self.on():
            self.hide_preview()
            self.timer.stop()
            self.refresh.stop()
            self.hide()
            return
        self.update_apps()
        self.show()
        self.timer.start()
        self.refresh.start()

    def pins(self):
        return list(self.isl.settings.get("tb_pins", []))

    def update_apps(self):
        wins = app_windows()
        groups = {}
        for h, title, exe in wins:
            groups.setdefault(exe.lower(), (exe, []))[1].append((h, title))
        order = [p for p in self.pins()] + [exe for exe, _ in groups.values()
                                            if exe.lower() not in {p.lower() for p in self.pins()}]
        fg = int(u32.GetForegroundWindow() or 0)
        self.apps = [(exe, groups.get(exe.lower(), (exe, []))[1], any(h == fg for h, _ in groups.get(exe.lower(), ("", []))[1]))
                     for exe in order]
        self.layout_bar()
        self.update()

    def icon(self, exe):
        if exe not in self.icons:
            self.icons[exe] = QFileIconProvider().icon(QFileInfo(exe)).pixmap(64, 64)
        return self.icons[exe]

    def song(self):
        info = self.isl.info
        return info.get("title", "") if info else ""

    def layout_bar(self):
        """Slots: (kind, key, x, width) left to right; the window is sized to fit them."""
        x, slots = 10, [("start", None, 10, SLOT)]
        x += SLOT + 4
        self.apps_x = x   # where the apps start, before any magnification
        for exe, _, _ in self.apps:
            w = ICON * self.scales.get(exe, 1.0) + PAD
            slots.append(("app", exe, x, w))
            x += w
        x += 8
        title = self.song()
        if title:
            w = min(170, QFontMetrics(QFont(self.font().family(), 9)).horizontalAdvance(title) + 40)
            slots.append(("song", None, x, w))
            x += w
        slots.append(("quick", None, x, 88))
        x += 88
        slots.append(("clock", None, x, 82))
        x += 82 + 10
        self.slots = slots
        scr = QGuiApplication.primaryScreen().geometry()
        island = self.isl.settings.get("tb_style", "notch") == "island"
        w, h = int(x), HEIGHT + HEAD
        self.base_w = x - sum((ICON * self.scales.get(e, 1.0) - ICON) for e, _, _ in self.apps)
        y = scr.bottom() + 1 - h - (8 if island else 0) + int(self.offset)
        self.setGeometry(scr.center().x() - w // 2, y, w, h)

    def animate(self):
        """One frame of the dock: ease every icon toward its target size (faster in, slower out), like the macOS dock."""
        scr = QGuiApplication.primaryScreen().geometry()
        left = scr.center().x() - self.base_w / 2 + self.apps_x   # unmagnified layout, so targets don't chase the motion
        exes = [e for e, _, _ in self.apps]
        targets = dock_scales([left + n * (ICON + PAD) + (ICON + PAD) / 2 for n in range(len(exes))], self.mouse)
        k = 0.2 if self.mouse is not None else 0.12
        busy = any(time.monotonic() - t < 0.45 for t in self.bounce.values())
        for e, t in zip(exes, targets):
            cur = self.scales.get(e, 1.0)
            cur += (t - cur) * k
            busy |= abs(t - cur) > 0.002
            self.scales[e] = cur
        self.layout_bar()
        self.update()
        if not busy and self.mouse is None:
            self.anim.stop()

    def step(self):
        """Hide for fullscreen games; step aside over maximized windows until the pointer reaches the edge."""
        fg = u32.GetForegroundWindow()
        scr = QGuiApplication.primaryScreen().geometry()
        cur = QCursor.pos()
        near = cur.y() >= scr.bottom() - 2 or self.geometry().contains(cur)
        aside = False
        if fg and int(fg) != int(self.winId()):
            if self.fullscreen(int(self.winId())):
                aside = True
            elif self.isl.settings.get("tb_hide_max", True) and u32.IsZoomed(fg) and not near:
                aside = True
        if self.preview and self.preview.isVisible() and not near and not self.preview.geometry().contains(cur):
            self.hide_preview()
        target = HEIGHT + 12 if aside else 0.0
        if abs(target - self.offset) > 0.5:
            self.offset += (target - self.offset) * 0.35
            self.layout_bar()
        if self.song() != getattr(self, "_song", None):
            self._song = self.song()
            self.layout_bar()
        self.update()

    # ---- drawing ----
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0, HEAD, 0, 0)
        path = QPainterPath()
        if self.isl.settings.get("tb_style", "notch") == "island":
            path.addRoundedRect(r, 18, 18)
        else:   # rounded on top only, flat against the screen edge
            path.addRoundedRect(r.adjusted(0, 0, 0, 24), 18, 18)
        p.fillPath(path, QColor(0, 0, 0, 245))
        p.setPen(QPen(QColor(255, 255, 255, 22), 1))
        p.drawPath(path)
        for kind, key, x, w in self.slots:
            box = QRectF(x, HEAD + 4, w, HEIGHT - 8)
            if self.hover == (kind, key):
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 26))
                p.drawRoundedRect(box, 10, 10)
            getattr(self, "draw_" + kind)(p, box, key)

    def draw_start(self, p, box, _):
        c = box.center()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#f2f2f7"))
        for dx in (-5.5, 5.5):
            for dy in (-5.5, 5.5):
                p.drawRoundedRect(QRectF(c.x() + dx - 4.5, c.y() + dy - 4.5, 9, 9), 2.5, 2.5)

    def draw_app(self, p, box, exe):
        wins, active = next(((w, a) for e, w, a in self.apps if e == exe), ([], False))
        pix = self.icon(exe)
        s = ICON * self.scales.get(exe, 1.0)
        el = time.monotonic() - self.bounce.get(exe, -9)
        hop = ICON * (0.2 if s > ICON * 1.3 else 0.15) * math.sin(math.pi * el / 0.4) if el < 0.4 else 0.0
        bottom = box.bottom() - 7   # grows from the bottom, up out of the bar
        p.drawPixmap(QRectF(box.center().x() - s / 2, bottom - s - hop, s, s), pix, QRectF(pix.rect()))
        if wins:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#f2f2f7") if active else QColor(255, 255, 255, 110))
            w = 14 if active else 5
            p.drawRoundedRect(QRectF(box.center().x() - w / 2, box.bottom() - 5, w, 3), 1.5, 1.5)

    def draw_song(self, p, box, _):
        playing = bool(self.isl.info and self.isl.info.get("playing"))
        p.setPen(QPen(QColor("#f2f2f7"), 2, Qt.SolidLine, Qt.RoundCap))
        x, y = box.left() + 14, box.center().y()
        for n, hgt in enumerate((6, 11, 8)):   # a little level meter; flat when paused
            hh = hgt if playing else 3
            p.drawLine(QPointF(x + n * 5, y + hh / 2), QPointF(x + n * 5, y - hh / 2))
        p.setFont(QFont(self.font().family(), 9))
        p.setPen(QColor("#f2f2f7"))
        text = QFontMetrics(p.font()).elidedText(self.song(), Qt.ElideRight, int(box.width() - 36))
        p.drawText(QRectF(box.left() + 30, box.top(), box.width() - 34, box.height()), Qt.AlignVCenter, text)

    def draw_quick(self, p, box, _):
        p.setPen(QPen(QColor("#f2f2f7"), 1.6, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(Qt.NoBrush)
        y = box.center().y()
        x = box.left() + 18   # wifi
        for n in range(3):
            rr = 3 + n * 3.5
            p.drawArc(QRectF(x - rr, y + 4 - rr, rr * 2, rr * 2), 50 * 16, 80 * 16)
        x += 26   # speaker
        sp = QPainterPath(QPointF(x - 6, y - 2))
        for pt in ((x - 3, y - 2), (x + 1, y - 6), (x + 1, y + 6), (x - 3, y + 2), (x - 6, y + 2)):
            sp.lineTo(*pt)
        sp.closeSubpath()
        p.drawPath(sp)
        p.drawArc(QRectF(x, y - 4, 7, 8), -60 * 16, 120 * 16)
        x += 22   # battery, or a plug on a desktop
        bat = psutil.sensors_battery()
        p.drawRoundedRect(QRectF(x - 2, y - 5, 18, 10), 2.5, 2.5)
        p.drawLine(QPointF(x + 17.5, y - 2), QPointF(x + 17.5, y + 2))
        if bat:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#30D158") if bat.power_plugged else QColor("#f2f2f7"))
            p.drawRoundedRect(QRectF(x, y - 3, 14 * max(0.08, bat.percent / 100), 6), 1.2, 1.2)

    def draw_clock(self, p, box, _):
        p.setPen(QColor("#f2f2f7"))
        p.setFont(QFont(self.font().family(), 9, QFont.DemiBold))
        p.drawText(QRectF(box.left(), box.top() + 3, box.width(), box.height() / 2), Qt.AlignHCenter | Qt.AlignBottom,
                   self.isl.clock_text())
        p.setFont(QFont(self.font().family(), 8))
        p.setPen(QColor(235, 235, 245, 150))
        p.drawText(QRectF(box.left(), box.center().y() + 1, box.width(), box.height() / 2), Qt.AlignHCenter | Qt.AlignTop,
                   QLocale.system().toString(QDate.currentDate(), QLocale.ShortFormat))

    # ---- input ----
    def slot_at(self, pos):
        return next(((k, key) for k, key, x, w in self.slots if x <= pos.x() < x + w), None)

    def mouseMoveEvent(self, e):
        self.mouse = e.globalPosition().x() if e.position().y() >= HEAD - 4 or self.mouse is not None else None
        if self.mouse is not None and not self.anim.isActive():
            self.anim.start()
        hit = self.slot_at(e.position())
        if hit != self.hover:
            self.hover = hit
            app = hit and hit[0] == "app" and next((w for ex, w, _ in self.apps if ex == hit[1]), None)
            self.setToolTip("" if app else (app_name(hit[1]) if hit and hit[0] == "app" else ""))
            if app:
                self.preview_for = hit[1]
                self.preview_wait.start(120 if self.preview and self.preview.isVisible() else 450)
            else:
                self.preview_wait.stop()
            self.update()

    def leaveEvent(self, _):
        self.hover, self.mouse = None, None
        self.anim.start()   # ease back down
        self.update()

    def mouseReleaseEvent(self, e):
        hit = self.slot_at(e.position())
        if not hit:
            return
        kind, key = hit
        self.hide_preview()
        if e.button() == Qt.RightButton:
            if kind == "app":
                self.app_menu(key)
            return
        if kind == "start":
            if self.isl.settings.get("tb_start", True):
                if self.start is None:
                    from startmenu import StartMenu
                    self.start = StartMenu(self.isl)
                self.start.toggle(self.mapToGlobal(QPoint(0, 0)))
            else:
                press(0x5B)   # the Windows key: Windows' own Start
        elif kind == "quick":
            press(0x5B, 0x41)   # Win+A: quick settings
        elif kind == "clock":
            press(0x5B, 0x4E)   # Win+N: notifications and calendar
        elif kind == "song":
            self.isl.media.command("toggle")
        elif kind == "app":
            self.bounce[key] = time.monotonic()
            self.anim.start()
            self.click_app(key)

    def show_preview(self):
        wins = next((w for ex, w, _ in self.apps if ex == self.preview_for), [])
        hit = self.slot_at(self.mapFromGlobal(QCursor.pos()))
        if not wins or not hit or hit != ("app", self.preview_for):
            return
        from switcher import Cards
        if self.preview is None:
            self.preview = Cards(200, 132, cols=4, closable=True)
            self.preview.picked.connect(lambda h: (self.hide_preview(), focus(h)))
            self.preview.closed.connect(lambda h: (u32.PostMessageW(h, 0x10, 0, 0), self.hide_preview(),
                                                   QTimer.singleShot(300, self.update_apps)))
        self.preview.hide()
        self.preview.set_windows([(h, t, self.preview_for) for h, t in wins], self.icon)
        x = next(x + w / 2 for k, key, x, w in self.slots if key == self.preview_for)
        g = QGuiApplication.primaryScreen().geometry()
        pos = self.mapToGlobal(QPoint(int(x), 0))
        self.preview.move(max(g.left() + 8, min(pos.x() - self.preview.width() // 2, g.right() - self.preview.width() - 8)),
                          pos.y() - self.preview.height() - 10)
        self.preview.show()

    def hide_preview(self):
        self.preview_wait.stop()
        if self.preview:
            self.preview.hide()

    def click_app(self, exe):
        wins = next((w for ex, w, _ in self.apps if ex == exe), [])
        if not wins:
            QProcess.startDetached(exe, [], os.path.dirname(exe))
            return
        fg = int(u32.GetForegroundWindow() or 0)
        hs = [h for h, _ in wins]
        if fg in hs and len(hs) == 1:
            u32.ShowWindow(hs[0], 6)   # SW_MINIMIZE: a second click puts it away
        else:   # several windows: each click brings the next one forward
            focus(hs[(hs.index(fg) + 1) % len(hs)] if fg in hs else hs[0])
        QTimer.singleShot(150, self.update_apps)

    def app_menu(self, exe):
        m = QMenu()
        m.setStyleSheet("QMenu { background:#1c1c1e; color:#f2f2f7; border:1px solid #2c2c2e; border-radius:8px; "
                        "padding:4px; } QMenu::item { padding:6px 14px; border-radius:6px; } "
                        "QMenu::item:selected { background:#2c2c2e; }")
        wins = next((w for ex, w, _ in self.apps if ex == exe), [])
        for h, title in wins:
            m.addAction(title[:60], lambda h=h: focus(h))
        if wins:
            m.addSeparator()
        m.addAction("Open a new one", lambda: QProcess.startDetached(exe, [], os.path.dirname(exe)))
        pinned = exe.lower() in {p.lower() for p in self.pins()}
        m.addAction("Unpin" if pinned else "Pin to the taskbar", lambda: self.set_pin(exe, not pinned))
        if wins:
            m.addAction("Close window" if len(wins) == 1 else "Close all windows",
                        lambda: [u32.PostMessageW(h, 0x10, 0, 0) for h, _ in wins])   # WM_CLOSE: the app may ask to save
        m.exec(QCursor.pos())

    def set_pin(self, exe, on):
        pins = [p for p in self.pins() if p.lower() != exe.lower()] + ([exe] if on else [])
        self.isl.set_look_option("tb_pins", pins)
        self.update_apps()
