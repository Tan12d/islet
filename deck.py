"""Phone Deck: your phone as a trackpad, music remote, app launcher and shortcut deck for this PC.

The phone opens a web page served by Islet on the local network (no app to install). Off until you turn it
on; each phone must be allowed on the PC once. Only private-network addresses are answered.
"""

import ctypes
import ipaddress
import json
import os
import secrets
import subprocess
import threading
import time
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QStackedLayout, QVBoxLayout, QWidget

import pages
from drop import lan_ip, qr_pixmap
from pages import PageWindow, label

PORT = 47821   # fixed, so a phone's saved home-screen link keeps working

# ---- input injection (SendInput) ----
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


VK = {"win": 0x5B, "alt": 0x12, "ctrl": 0x11, "shift": 0x10, "tab": 0x09, "esc": 0x1B, "left": 0x25, "up": 0x26,
      "right": 0x27, "down": 0x28, "enter": 0x0D, "back": 0x08, "space": 0x20, "prtsc": 0x2C, "delete": 0x2E,
      "f4": 0x73, "f5": 0x74, "f11": 0x7A, "mute": 0xAD, "voldown": 0xAE, "volup": 0xAF, "playpause": 0xB3,
      "home": 0x24, "end": 0x23, "pgup": 0x21, "pgdn": 0x22}
EXTENDED = {0x5B, 0x25, 0x26, 0x27, 0x28, 0x2E, 0x24, 0x23, 0x21, 0x22, 0xAD, 0xAE, 0xAF, 0xB3}


def _send(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _mouse(flags, dx=0, dy=0, data=0):
    return INPUT(0, _U(mi=MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)))


def _key(vk, up=False, scan=0, unicode=False):
    flags = (2 if up else 0) | (4 if unicode else 0) | (1 if vk in EXTENDED and not unicode else 0)
    return INPUT(1, _U(ki=KEYBDINPUT(0 if unicode else vk, scan, flags, 0, 0)))


def move(dx, dy):
    _send(_mouse(0x0001, int(dx), int(dy)))


def click(button="left"):
    down, up = (0x0008, 0x0010) if button == "right" else (0x0002, 0x0004)
    _send(_mouse(down), _mouse(up))


def scroll(dy, dx=0):
    if dy:
        _send(_mouse(0x0800, data=int(dy)))
    if dx:
        _send(_mouse(0x1000, data=int(dx)))


def combo(names):
    """Press keys together, e.g. ["win", "shift", "s"]."""
    vks = [VK.get(n, ord(n.upper()) if len(n) == 1 else 0) for n in names]
    vks = [v for v in vks if v]
    _send(*[_key(v) for v in vks], *[_key(v, True) for v in reversed(vks)])


def type_text(text):
    seq = []
    for ch in text[:2000]:
        if ch == "\n":
            seq += [_key(VK["enter"]), _key(VK["enter"], True)]
            continue
        units = ch.encode("utf-16-le")
        for i in range(0, len(units), 2):
            code = int.from_bytes(units[i:i + 2], "little")
            seq += [_key(0, scan=code, unicode=True), _key(0, True, scan=code, unicode=True)]
    if seq:
        _send(*seq)


# what each Modes button presses
MODES = {
    "Game": [("gamebar", "Game Bar", ["win", "g"]), ("shot", "Screenshot", ["win", "alt", "prtsc"]),
             ("clip", "Save clip", ["win", "alt", "g"]), ("record", "Record", ["win", "alt", "r"]),
             ("switch", "Switch", ["alt", "tab"]), ("mic", "Mic", ["win", "alt", "m"])],
    "Present": [("prev", "Previous", ["left"]), ("next", "Next", ["right"]), ("start", "Start", ["f5"]),
                ("current", "From here", ["shift", "f5"]), ("black", "Black screen", ["b"]),
                ("stop", "End show", ["esc"])],
    "Movie": [("pp", "Play / Pause", ["space"]), ("full", "Fullscreen", ["f"]), ("back", "Back", ["left"]),
              ("fwd", "Forward", ["right"]), ("mute", "Mute", ["mute"]), ("cc", "Captions", ["c"])],
    "Work": [("snip", "Snip", ["win", "shift", "s"]), ("windows", "All windows", ["win", "tab"]),
             ("switch", "Switch", ["alt", "tab"]), ("copy", "Copy", ["ctrl", "c"]), ("paste", "Paste", ["ctrl", "v"]),
             ("undo", "Undo", ["ctrl", "z"]), ("close", "Close window", ["alt", "f4"]),
             ("desktop", "Desktop", ["win", "d"])],
}
MODE_KEYS = {f"{m}:{k}": keys for m, items in MODES.items() for k, _, keys in items}


def power(action):
    if action == "lock":
        ctypes.windll.user32.LockWorkStation()
    elif action == "sleep":
        ctypes.windll.powrprof.SetSuspendState(False, False, False)
    elif action in ("restart", "shutdown"):   # 30 s so you can save your work; "cancel" stops it
        subprocess.Popen(["shutdown", "/r" if action == "restart" else "/s", "/t", "30"],
                         creationflags=subprocess.CREATE_NO_WINDOW)
    elif action == "cancel":
        subprocess.Popen(["shutdown", "/a"], creationflags=subprocess.CREATE_NO_WINDOW)


def start_menu_apps():
    """Shortcuts from the Start menu: [(name, path)], sorted by name."""
    roots = [os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), r"Microsoft\Windows\Start Menu\Programs"),
             os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs")]
    found = {}
    for root in roots:
        for folder, _, files in os.walk(root):
            for f in files:
                low = f.lower()
                if low.endswith((".lnk", ".url")) and not any(w in low for w in ("uninstall", "readme", "help")):
                    found.setdefault(f.rsplit(".", 1)[0], os.path.join(folder, f))
    return sorted(found.items(), key=lambda kv: kv[0].lower())


def private(ip):
    try:
        a = ipaddress.ip_address(ip)
        return a.is_private or a.is_loopback or a.is_link_local
    except ValueError:
        return False


class DeckSignals(QObject):
    command = Signal(dict)     # handled on the main thread (media, volume, apps, icons)
    phones = Signal()          # a phone asked to connect, or the list changed


class DeckServer:
    def __init__(self, settings, save):
        self.settings, self.save = settings, save
        cfg = settings.setdefault("deck", {})
        cfg.setdefault("devices", {})          # token -> {"name", "added"}
        cfg.setdefault("apps", [{"name": "File Explorer", "path": "explorer.exe"}])
        if not cfg.get("key"):
            cfg["key"] = secrets.token_urlsafe(9)
            save(settings)
        self.cfg = cfg
        self.pending = {}                       # request id -> {"name", "ip", "t", "token"}
        self.state = {"name": os.environ.get("COMPUTERNAME", "This PC")}
        self.art, self.icons = b"", {}          # PNG bytes, kept fresh by the island
        self.apps_cache = None
        self.signals = DeckSignals()
        deck = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, body=b"", ctype="application/json"):
                if isinstance(body, (dict, list)):
                    body = json.dumps(body).encode()
                elif isinstance(body, str):
                    body = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def allowed(self):
                if not private(self.client_address[0]):
                    self.send(403, {"error": "Local network only"})
                    return False
                return True

            def authed(self):
                # images can't send headers, so they pass the token as ?t=
                tok = self.headers.get("X-Token", "") or (parse_qs(urlparse(self.path).query).get("t") or [""])[0]
                if tok and any(secrets.compare_digest(tok, t) for t in deck.cfg["devices"]):
                    return True
                self.send(401, {"error": "This phone isn't allowed yet"})
                return False

            def do_GET(self):
                if not self.allowed():
                    return
                u = urlparse(self.path)
                q = parse_qs(u.query)
                if u.path in ("/", "/deck"):
                    self.send(200, PHONE_PAGE, "text/html; charset=utf-8")
                elif u.path == "/manifest.json":
                    self.send(200, {"name": "Islet Deck", "short_name": "Deck", "display": "standalone",
                                    "background_color": "#141418", "theme_color": "#141418", "start_url": "/"})
                elif not self.authed():
                    return
                elif u.path == "/api/state":
                    self.send(200, {**deck.state, "apps": [a["name"] for a in deck.cfg["apps"]],
                                    "modes": {m: [(k, n) for k, n, _ in items] for m, items in MODES.items()}})
                elif u.path == "/api/art":
                    self.send(200, deck.art, "image/png") if deck.art else self.send(404, {})
                elif u.path == "/api/icon":
                    try:
                        png = deck.icons.get(deck.cfg["apps"][int(q.get("i", ["-1"])[0])]["path"])
                    except (ValueError, IndexError):
                        png = None
                    self.send(200, png, "image/png") if png else self.send(404, {})
                elif u.path == "/api/startapps":
                    if deck.apps_cache is None:
                        deck.apps_cache = start_menu_apps()
                    self.send(200, [n for n, _ in deck.apps_cache])
                else:
                    self.send(404, {"error": "Not found"})

            def do_POST(self):
                if not self.allowed():
                    return
                try:
                    body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 65536))
                                      or b"{}")
                except ValueError:
                    return self.send(400, {"error": "Bad request"})
                if urlparse(self.path).path == "/api/hello":
                    return self.send(*deck.hello(body, self.client_address[0]))
                if not self.authed():
                    return
                try:
                    self.send(200, deck.run(body) or {"ok": True})
                except Exception as exc:   # one bad command shouldn't stop the deck
                    self.send(500, {"error": str(exc)})

        try:
            self.server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
        except OSError:
            self.server = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = f"http://{lan_ip()}:{self.port}/?k={cfg['key']}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        threading.Thread(target=lambda: (self.server.shutdown(), self.server.server_close()), daemon=True).start()

    # ---- pairing ----
    def hello(self, body, ip):
        rid = str(body.get("id", ""))[:40]
        req = self.pending.get(rid)
        if req and req.get("token"):
            self.pending.pop(rid, None)
            self.signals.phones.emit()
            return 200, {"status": "ok", "token": req["token"]}
        if req and req.get("denied"):
            self.pending.pop(rid, None)
            return 403, {"status": "denied", "error": "The PC said no"}
        if not secrets.compare_digest(str(body.get("key", "")), self.cfg["key"]):
            return 403, {"error": "Scan the QR code on your PC again"}
        if not rid:
            return 400, {"error": "Bad request"}
        if rid not in self.pending:
            if len(self.pending) >= 5:
                return 429, {"error": "Too many requests; try again in a minute"}
            self.pending[rid] = {"name": str(body.get("name", "Phone"))[:40], "ip": ip, "t": time.time()}
            self.signals.phones.emit()
        return 200, {"status": "pending"}

    def allow(self, rid):
        req = self.pending.get(rid)
        if req:
            tok = secrets.token_urlsafe(24)
            self.cfg["devices"][tok] = {"name": req["name"], "added": time.strftime("%d %b %Y")}
            req["token"] = tok
            self.save(self.settings)
            self.signals.phones.emit()

    def deny(self, rid):
        if rid in self.pending:
            self.pending[rid]["denied"] = True
            self.signals.phones.emit()

    def forget(self, tok):
        self.cfg["devices"].pop(tok, None)
        self.save(self.settings)
        self.signals.phones.emit()

    def waiting(self):
        now = time.time()
        for rid in [r for r, v in self.pending.items() if now - v["t"] > 120]:
            self.pending.pop(rid, None)   # a phone that gave up
        return [(r, v) for r, v in self.pending.items() if not v.get("token") and not v.get("denied")]

    # ---- commands from an allowed phone ----
    def run(self, b):
        op = b.get("op")
        if op == "move":
            move(b.get("dx", 0), b.get("dy", 0))
        elif op == "click":
            click("right" if b.get("button") == "right" else "left")
        elif op == "scroll":
            scroll(b.get("dy", 0), b.get("dx", 0))
        elif op == "type":
            type_text(str(b.get("text", "")))
        elif op == "key":
            combo([str(k) for k in b.get("keys", [])][:4])
        elif op == "mode":
            keys = MODE_KEYS.get(str(b.get("id")))
            if keys:
                combo(keys)
        elif op == "power" and b.get("action") in ("lock", "sleep", "restart", "shutdown", "cancel"):
            power(b["action"])
            self.signals.command.emit({"op": "power", "action": b["action"]})
        elif op == "apps_add":
            if self.apps_cache is None:
                self.apps_cache = start_menu_apps()
            match = dict(self.apps_cache).get(str(b.get("name")))
            if match and not any(a["path"] == match for a in self.cfg["apps"]):
                self.cfg["apps"].append({"name": b["name"], "path": match})
                self.save(self.settings)
                self.signals.command.emit({"op": "icons"})
        elif op == "apps_remove":
            i = int(b.get("i", -1))
            if 0 <= i < len(self.cfg["apps"]):
                self.cfg["apps"].pop(i)
                self.save(self.settings)
        elif op in ("media", "volume", "launch"):
            self.signals.command.emit(dict(b))
        else:
            return {"error": "Unknown command"}


# --------------------------------------------------------------------------- #
# The island page
# --------------------------------------------------------------------------- #
DECK_CSS = """
QLabel#hero { font-size: 19px; font-weight: 600; color: white; }
QLabel#body { font-size: 14px; color: rgba(235,235,245,0.6); }
QLabel#small { font-size: 12px; color: rgba(235,235,245,0.55); }
QLabel#url { font-size: 12px; color: rgba(235,235,245,0.7); }
QPushButton#pill { background: #1c1c1e; border: none; border-radius: 14px; padding: 7px 16px; color: white;
                   font-size: 13px; font-weight: 600; }
QPushButton#pill:hover { background: #2c2c2e; }
QPushButton#white { background: #f2f2f7; border: none; border-radius: 14px; padding: 7px 16px; color: black;
                    font-size: 13px; font-weight: 600; }
QPushButton#white:hover { background: white; }
QWidget#clear { background: transparent; }
QWidget#card { background: #111113; border: 1px solid #1f1f22; border-radius: 14px; }
"""


def pill(text, icon=None, white=False, slot=None):
    b = QPushButton(("  " if icon else "") + text)
    b.setObjectName("white" if white else "pill")
    b.setCursor(Qt.PointingHandCursor)
    if icon:
        b.setIcon(pages.line_icon(icon, "#000000" if white else "#FFFFFF", 16))
    if slot:
        b.clicked.connect(slot)
    return b


class DeckPage(PageWindow):
    def __init__(self, family, island):
        super().__init__(family)
        self.setStyleSheet(self.styleSheet() + DECK_CSS)
        self.island = island
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 16)
        self.stack = QStackedLayout()
        root.addLayout(self.stack)

        # off: what it is
        off = QWidget()
        off.setObjectName("clear")
        v = QVBoxLayout(off)
        v.setContentsMargins(0, 6, 0, 0)
        v.setSpacing(4)
        v.addWidget(label("Your phone, as a deck for this PC", "hero"))
        self.blurb = label("A trackpad, music, apps, and modes for games and slides.\nNothing to install: it opens "
                           "in your phone's browser on the same Wi‑Fi.\nOff until you turn it on. Allow each phone "
                           "here.", "body")
        self.blurb.setWordWrap(True)
        v.addSpacing(4)
        v.addWidget(self.blurb)
        v.addStretch(1)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(pill("Turn on", "bolt", True, self.turn_on))
        row.addWidget(pill("Get the app", "screen", False, self.show_app_help))
        row.addWidget(pill("Tutorial", "play", False, self.show_tutorial))
        row.addStretch(1)
        v.addLayout(row)
        self.stack.addWidget(off)

        # on: QR + phones
        on = QWidget()
        on.setObjectName("clear")
        h = QHBoxLayout(on)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(18)
        left = QVBoxLayout()
        left.setSpacing(6)
        self.qr = QLabel()
        self.qr.setFixedSize(132, 132)
        left.addWidget(self.qr)
        left.addWidget(label("Scan with your phone", "small"))
        left.addStretch(1)
        h.addLayout(left)
        right = QVBoxLayout()
        right.setSpacing(6)
        right.addWidget(label("Phone Deck is on", "hero"))
        self.url = label("", "url")
        self.url.setTextInteractionFlags(Qt.TextSelectableByMouse)
        right.addWidget(self.url)
        right.addSpacing(4)
        self.phone_box = QVBoxLayout()
        self.phone_box.setSpacing(6)
        right.addLayout(self.phone_box)
        right.addStretch(1)
        row = QHBoxLayout()
        row.addWidget(pill("Turn off", "bolt", False, self.turn_off))
        row.addWidget(pill("Tutorial", "play", False, self.show_tutorial))
        row.addStretch(1)
        right.addLayout(row)
        h.addLayout(right, 1)
        self.stack.addWidget(on)

        # help (Get the app / Tutorial)
        helpw = QWidget()
        helpw.setObjectName("clear")
        hv = QVBoxLayout(helpw)
        hv.setContentsMargins(0, 6, 0, 0)
        self.help_title = label("", "hero")
        self.help_text = label("", "body")
        self.help_text.setWordWrap(True)
        hv.addWidget(self.help_title)
        hv.addSpacing(4)
        hv.addWidget(self.help_text)
        hv.addStretch(1)
        row = QHBoxLayout()
        self.help_on = pill("Turn on", "bolt", True, self.turn_on)
        row.addWidget(self.help_on)
        row.addWidget(pill("Back", None, False, self.refresh))
        row.addStretch(1)
        hv.addLayout(row)
        self.stack.addWidget(helpw)

    @property
    def deck(self):
        return self.island.deck

    def turn_on(self):
        self.island.set_deck(True)
        self.refresh()

    def turn_off(self):
        self.island.set_deck(False)
        self.refresh()

    def show_help(self, title, text):
        self.help_title.setText(title)
        self.help_text.setText(text)
        self.help_on.setVisible(self.deck is None)
        self.stack.setCurrentIndex(2)

    def show_app_help(self):
        self.show_help("Get the app", "There's nothing to download. Turn Phone Deck on and scan the QR code with "
                       "your phone's camera; it opens in the browser. Then use “Add to Home screen” in the "
                       "browser's menu to keep it like an app. Your phone and PC must be on the same Wi‑Fi.")

    def show_tutorial(self):
        self.show_help("How to use it", "Now: play, skip and set the volume.   Pad: slide one finger to move "
                       "the pointer, tap to click, tap with two fingers to right-click, slide two fingers to "
                       "scroll; type and Send to write on your PC.   Apps: open your favourite apps.   Modes: "
                       "shortcut buttons for games, slides, movies and work.   PC: lock, sleep, restart or shut "
                       "down (hold the button), and pointer speed.")

    def refresh(self):
        d = self.deck
        if d is None:
            self.stack.setCurrentIndex(0)
            return
        self.stack.setCurrentIndex(1)
        self.qr.setPixmap(qr_pixmap(d.url, 132 * 2).scaled(132, 132, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.url.setText(d.url.split("?")[0])
        while self.phone_box.count():
            w = self.phone_box.takeAt(0).widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        rows = 0
        for rid, req in d.waiting():
            self.phone_box.addWidget(self.phone_row(f"{req['name']} wants to connect", req["ip"],
                                                    [("Allow", True, lambda _=False, r=rid: self.act(d.allow, r)),
                                                     ("Deny", False, lambda _=False, r=rid: self.act(d.deny, r))]))
            rows += 1
        for tok, dev in list(d.cfg["devices"].items())[-3:]:
            self.phone_box.addWidget(self.phone_row(dev["name"], "Allowed · " + dev.get("added", ""),
                                                    [("Remove", False, lambda _=False, t=tok: self.act(d.forget, t))]))
            rows += 1
        if not rows:
            self.phone_box.addWidget(label("No phones yet. Scan the code; you'll be asked to allow it here.", "small"))

    def act(self, fn, arg):
        fn(arg)
        self.refresh()

    def phone_row(self, title, sub, buttons):
        w = QWidget()
        w.setObjectName("clear")
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        t = QVBoxLayout()
        t.setSpacing(0)
        t.addWidget(label(title))
        t.addWidget(label(sub, "small"))
        h.addLayout(t, 1)
        for text, white, slot in buttons:
            h.addWidget(pill(text, None, white, slot))
        return w


# --------------------------------------------------------------------------- #
# The phone page (one file, no external requests)
# --------------------------------------------------------------------------- #
PHONE_PAGE = r"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="theme-color" content="#1a1a1e"><meta name="apple-mobile-web-app-capable" content="yes">
<link rel="manifest" href="/manifest.json"><title>Islet Deck</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent;margin:0}
html,body{height:100%;background:#0c0b14;color:#f2f2f7;font:16px -apple-system,"Segoe UI",Roboto,system-ui,sans-serif;
 overscroll-behavior:none;user-select:none;-webkit-user-select:none}
body{background:linear-gradient(180deg,#262628 0%,#1e1d23 45%,#0e0c1c 100%) fixed}
#app{display:flex;flex-direction:column;height:100%;padding:calc(env(safe-area-inset-top) + 34px) 16px 0}
.island{align-self:center;display:flex;align-items:center;gap:12px;background:#000;border-radius:24px;
 padding:9px 18px 9px 16px;font-weight:600;letter-spacing:.3px;box-shadow:0 0 0 1px #ffffff14}
.island i{width:11px;height:11px;border-radius:2px;background:#fff;box-shadow:0 0 12px #fff}
.island.off i{background:#ff453a;box-shadow:0 0 12px #ff453a}
main{flex:1;overflow:auto;padding:18px 0 110px}
.glass{background:linear-gradient(180deg,#ffffff24,#ffffff0e);border:1px solid #ffffff1f;border-radius:22px}
.tab{display:none}.tab.on{display:block}
nav{position:fixed;left:14px;right:14px;bottom:calc(env(safe-area-inset-bottom) + 14px);display:flex;padding:6px;
 border-radius:30px;background:linear-gradient(180deg,#45454acc,#2e2e34cc);backdrop-filter:blur(20px);
 -webkit-backdrop-filter:blur(20px);border:1px solid #ffffff1f}
nav button{flex:1;background:none;border:0;color:#d1d1d6;font:500 12px inherit;display:flex;flex-direction:column;
 align-items:center;gap:4px;padding:8px 0;border-radius:24px}
nav button.on{background:#ffffff26;color:#fff}
svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
h1{font-size:30px;font-weight:700;margin:4px 0 16px}
h3{font-size:16px;font-weight:500;color:#c7c7cc;margin:18px 0 12px}
.art{width:84%;aspect-ratio:1;margin:22px auto 0;display:flex;align-items:center;justify-content:center;
 overflow:hidden;background-size:cover;background-position:center}
.art svg{width:96px;height:96px;stroke:#8e8e93;stroke-width:1.4}
.title{text-align:center;font-size:24px;font-weight:700;margin-top:34px;white-space:nowrap;overflow:hidden;
 text-overflow:ellipsis}.sub{text-align:center;color:#aeaeb2;margin-top:6px}
.ctrl{display:flex;justify-content:center;align-items:center;gap:26px;margin-top:30px}
.round{width:52px;height:52px;border-radius:50%;display:flex;align-items:center;justify-content:center;color:#fff}
.play{width:72px;height:72px;border-radius:50%;background:#f2f2f7;color:#000;border:0;display:flex;
 align-items:center;justify-content:center;box-shadow:0 0 24px #ffffff40}.play svg{width:28px;height:28px}
.vol{display:flex;align-items:center;gap:16px;margin-top:30px}.vol .round{width:38px;height:38px}
input[type=range]{flex:1;-webkit-appearance:none;height:6px;border-radius:3px;background:#3a3a40;outline:0}
input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;width:22px;height:22px;border-radius:50%;background:#fff}
.vol b{width:30px;text-align:right;color:#aeaeb2;font-weight:500}
#pad{height:calc(100vh - 360px);min-height:240px;touch-action:none;
 background-image:radial-gradient(#ffffff14 1px,transparent 1.2px),linear-gradient(180deg,#58585cdd,#33323cdd);
 background-size:15px 15px,100% 100%}
.row{display:flex;gap:12px;margin-top:12px}
.btn{flex:1;height:54px;color:#fff;font:600 17px inherit;display:flex;align-items:center;justify-content:center}
.btn.sq{flex:0 0 64px}
.typer{flex:1;height:48px;border-radius:16px;background:#ffffff0d;border:1px solid #ffffff1a;color:#fff;
 font:16px inherit;padding:0 16px;outline:0;user-select:text;-webkit-user-select:text}
.send{height:48px;padding:0 24px;border-radius:24px;background:#f2f2f7;color:#000;border:0;font:600 17px inherit}
.top{display:flex;justify-content:space-between;align-items:center}
.small{height:40px;padding:0 22px;color:#fff;font:600 16px inherit;border-radius:20px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
.tile{aspect-ratio:1.15;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;
 color:#e5e5ea;font-size:15px;font-weight:500;position:relative;text-align:center;padding:4px}
.tile img{width:44px;height:44px}.tile.red{color:#ff6961}
.tile .x{position:absolute;top:-6px;right:-6px;width:24px;height:24px;border-radius:50%;background:#ff453a;color:#fff;
 display:none;align-items:center;justify-content:center;font-weight:700}.editing .x{display:flex}
.seg{display:flex;padding:5px;border-radius:24px}.seg button{flex:1;background:none;border:0;color:#aeaeb2;
 font:500 16px inherit;padding:11px 0;border-radius:18px}.seg button.on{background:#ffffff26;color:#fff;font-weight:600}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
.stat{padding:18px 6px;text-align:center;position:relative;overflow:hidden}
.stat b{display:block;font-size:26px}.stat span{color:#c7c7cc;font-size:14px}
.stat.hot{background:linear-gradient(180deg,#ff6b6b55,#ff453a33)}
.pow{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.pow button{height:92px;color:#e5e5ea;font:500 16px inherit;display:flex;flex-direction:column;align-items:center;
 justify-content:center;gap:10px;position:relative;overflow:hidden}
.pow .red{color:#ff6961}.pow i{position:absolute;left:0;bottom:0;height:4px;width:0;background:#ff6961}
.note{color:#8e8e93;font-size:14px;line-height:1.4;margin-top:14px}
.sheet{position:fixed;inset:0;background:#000a;display:none;align-items:flex-end;z-index:9}
.sheet.on{display:flex}.sheet>div{width:100%;max-height:75%;overflow:auto;border-radius:24px 24px 0 0;
 background:#1c1c20;padding:16px}.sheet input{width:100%;margin-bottom:10px}
.app{padding:14px 6px;border-bottom:1px solid #ffffff12}
#pair{position:fixed;inset:0;display:none;flex-direction:column;align-items:center;justify-content:center;
 text-align:center;padding:30px;background:#141418;z-index:10}#pair.on{display:flex}
#pair h2{font-size:24px;margin:20px 0 10px}#pair p{color:#aeaeb2;line-height:1.45}
.spin{width:34px;height:34px;border-radius:50%;border:3px solid #ffffff22;border-top-color:#fff;animation:s 1s linear infinite}
@keyframes s{to{transform:rotate(360deg)}}
</style></head><body><div id="app">
<div class="island" id="isl"><i></i><span id="pcname">PC</span></div>
<main>
<section class="tab on" id="t-now">
 <div class="art glass" id="art"><svg viewBox="0 0 24 24"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg></div>
 <div class="title" id="song">Nothing playing</div><div class="sub" id="artist">Start some music on your PC</div>
 <div class="ctrl"><button class="round glass" data-media="prev"><svg viewBox="0 0 24 24"><path d="M6 5v14M18 6l-9 6 9 6z"/></svg></button>
 <button class="play" data-media="toggle" id="pp"><svg viewBox="0 0 24 24"><path d="M7 4l13 8-13 8z"/></svg></button>
 <button class="round glass" data-media="next"><svg viewBox="0 0 24 24"><path d="M18 5v14M6 6l9 6-9 6z"/></svg></button></div>
 <div class="vol"><div class="round glass"><svg viewBox="0 0 24 24"><path d="M4 9h4l5-4v14l-5-4H4zM17 9a4 4 0 0 1 0 6"/></svg></div>
 <input type="range" id="vol" min="0" max="100"><b id="volv">–</b></div>
</section>
<section class="tab" id="t-pad">
 <div id="pad" class="glass"></div>
 <div class="row"><button class="btn glass" data-click="left">Left</button><button class="btn glass" data-click="right">Right</button>
 <button class="btn glass sq" id="kb"><svg viewBox="0 0 24 24"><rect x="3" y="6" width="18" height="12" rx="2"/><path d="M7 10h.01M11 10h.01M15 10h.01M8 14h8"/></svg></button></div>
 <div class="row"><input class="typer" id="typer" placeholder="Type on your PC" autocomplete="off" autocorrect="off"><button class="send" id="send">Send</button></div>
</section>
<section class="tab" id="t-apps">
 <div class="top"><h1>Apps</h1><button class="small glass" id="edit">Edit</button></div>
 <div class="grid" id="apps"></div>
</section>
<section class="tab" id="t-modes"><div class="seg glass" id="modeseg"></div><div class="grid" id="modes" style="margin-top:16px"></div></section>
<section class="tab" id="t-pc">
 <h1 id="pctitle">PC</h1>
 <div class="stats"><div class="stat glass"><b id="cpu">–</b><span>CPU</span></div><div class="stat glass" id="ramt"><b id="ram">–</b><span>RAM</span></div><div class="stat glass"><b id="disk">–</b><span>Disk</span></div></div>
 <h3>Power</h3>
 <div class="pow"><button class="glass" data-power="lock"><svg viewBox="0 0 24 24"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>Lock</button>
 <button class="glass" data-power="sleep"><svg viewBox="0 0 24 24"><path d="M20 15A8 8 0 1 1 9 4a7 7 0 0 0 11 11z"/></svg>Sleep</button>
 <button class="glass red" data-power="restart" data-hold><i></i><svg viewBox="0 0 24 24"><path d="M4 12a8 8 0 1 0 3-6.3M4 4v4h4"/></svg>Restart</button>
 <button class="glass red" data-power="shutdown" data-hold><i></i><svg viewBox="0 0 24 24"><path d="M12 3v9M6.3 6.3a8 8 0 1 0 11.4 0"/></svg>Shut down</button></div>
 <p class="note" id="pnote">Restart and Shut down wait 30 seconds on the PC, so you can save your work. Hold to use them.</p>
 <h3>Trackpad speed</h3><div class="seg glass" id="tspeed"></div>
 <h3>Scroll speed</h3><div class="seg glass" id="sspeed"></div>
 <p class="note">How far the pointer moves for a finger's move, and how fast two fingers scroll.</p>
</section>
</main>
<nav id="nav"></nav></div>
<div class="sheet" id="sheet"><div><input class="typer" id="find" placeholder="Search apps"><div id="startapps"></div></div></div>
<div id="pair"><div class="spin"></div><h2 id="ph">Waiting for your PC</h2><p id="pp2">Click <b>Allow</b> on the island's Phone Deck page to let this phone in.</p></div>
<script>
const $=s=>document.querySelector(s),$$=s=>[...document.querySelectorAll(s)];
const IC={now:'<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
pad:'<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M4 14h16M12 14v6"/>',
apps:'<rect x="4" y="4" width="6" height="6" rx="1"/><rect x="14" y="4" width="6" height="6" rx="1"/><rect x="4" y="14" width="6" height="6" rx="1"/><rect x="14" y="14" width="6" height="6" rx="1"/>',
modes:'<path d="M4 7h16M4 12h16M4 17h16M9 5v4M15 10v4M8 15v4"/>',pc:'<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
gamebar:'<rect x="3" y="8" width="18" height="9" rx="4"/><path d="M7 12h3M8.5 10.5v3M15 12h.01M17 12h.01"/>',shot:'<path d="M4 8h3l2-2h6l2 2h3v11H4z"/><circle cx="12" cy="13" r="3"/>',
clip:'<rect x="4" y="5" width="16" height="14" rx="2"/><path d="M4 9h16M10 12l4 2.5-4 2.5z"/>',record:'<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/>',
switch:'<path d="M5 8h14l-3-3M19 16H5l3 3"/>',mic:'<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
prev:'<path d="M15 6l-6 6 6 6"/>',next:'<path d="M9 6l6 6-6 6"/>',start:'<path d="M7 4l13 8-13 8z"/>',current:'<path d="M5 5v14M9 5l11 7-11 7z"/>',
black:'<rect x="4" y="5" width="16" height="12" rx="1"/><path d="M8 21h8"/>',stop:'<rect x="6" y="6" width="12" height="12" rx="2"/>',
pp:'<path d="M8 5v14M16 5v14"/>',full:'<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',back:'<path d="M11 7l-5 5 5 5M18 7l-5 5 5 5"/>',
fwd:'<path d="M13 7l5 5-5 5M6 7l5 5-5 5"/>',mute:'<path d="M4 9h4l5-4v14l-5-4H4zM17 9l4 6M21 9l-4 6"/>',cc:'<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M10 10.5a2 2 0 1 0 0 3M16 10.5a2 2 0 1 0 0 3"/>',
snip:'<path d="M4 8V4h4M16 4h4v4M20 16v4h-4M8 20H4v-4M12 9v6M9 12h6"/>',windows:'<rect x="3" y="5" width="7" height="14" rx="1"/><rect x="13" y="5" width="8" height="6" rx="1"/><rect x="13" y="13" width="8" height="6" rx="1"/>',
copy:'<rect x="8" y="8" width="12" height="12" rx="1"/><path d="M4 16V4h12"/>',paste:'<rect x="5" y="5" width="14" height="16" rx="1"/><path d="M9 3h6v4H9z"/>',
undo:'<path d="M9 14L4 9l5-5M4 9h10a6 6 0 0 1 0 12h-3"/>',close:'<rect x="3" y="5" width="18" height="14" rx="1"/><path d="M9 9l6 6M15 9l-6 6"/>',
desktop:'<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>'};
const svg=k=>`<svg viewBox="0 0 24 24">${IC[k]||IC.pc}</svg>`;
const key=new URLSearchParams(location.search).get('k');
let tok=localStorage.getItem('deckTok'),S={},mode=localStorage.getItem('deckMode')||'Game';
const TS=[['Slow',1],['Normal',1.8],['Fast',2.8],['Faster',4]],SS=[['Slow',0.5],['Normal',1],['Fast',2]];
let tsp=+(localStorage.getItem('deckTS')||1.8),ssp=+(localStorage.getItem('deckSS')||1);
async function api(body){if(!tok)return{};try{const r=await fetch('/api',{method:'POST',headers:{'X-Token':tok,'Content-Type':'application/json'},body:JSON.stringify(body)});
 if(r.status==401){unpair();return{}}return await r.json()}catch(e){$('#isl').classList.add('off');return{}}}
function unpair(){tok=null;localStorage.removeItem('deckTok');pair()}
async function pair(){const p=$('#pair');p.classList.add('on');
 if(!key){$('#ph').textContent='Scan the code on your PC';$('#pp2').textContent='Open Phone Deck on the island and scan its QR code with your camera.';$('.spin').style.display='none';return}
 let id=localStorage.getItem('deckId');if(!id){id=Math.random().toString(36).slice(2);localStorage.setItem('deckId',id)}
 const ua=navigator.userAgent,name=/iPhone/.test(ua)?'iPhone':/iPad/.test(ua)?'iPad':/Android/.test(ua)?'Android phone':'Phone';
 for(;;){try{const r=await fetch('/api/hello',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key,id,name})});
  const j=await r.json();if(j.token){tok=j.token;localStorage.setItem('deckTok',tok);p.classList.remove('on');history.replaceState(null,'','/');start();return}
  if(r.status>=400){$('#ph').textContent=j.status=='denied'?'Not allowed':'Can’t connect';$('#pp2').textContent=j.error||'';$('.spin').style.display='none';
   if(j.status=='denied')localStorage.removeItem('deckId');return}}catch(e){}
  await new Promise(r=>setTimeout(r,1500))}}
// nav
const TABS=[['now','Now'],['pad','Pad'],['apps','Apps'],['modes','Modes'],['pc','PC']];
$('#nav').innerHTML=TABS.map(([k,n])=>`<button data-tab="${k}">${svg(k)}${n}</button>`).join('');
function show(k){$$('.tab').forEach(t=>t.classList.toggle('on',t.id=='t-'+k));$$('nav button').forEach(b=>b.classList.toggle('on',b.dataset.tab==k));localStorage.setItem('deckTab',k)}
$$('nav button').forEach(b=>b.onclick=()=>show(b.dataset.tab));show(localStorage.getItem('deckTab')||'now');
// now
$$('[data-media]').forEach(b=>b.onclick=()=>api({op:'media',cmd:b.dataset.media}));
let volT;$('#vol').oninput=e=>{$('#volv').textContent=e.target.value;clearTimeout(volT);volT=setTimeout(()=>api({op:'volume',level:e.target.value/100}),60)};
// pad
const pad=$('#pad');let pts={},start0=0,moved=0,maxT=0,acc={x:0,y:0,s:0},sending=false;
function flush(){if(sending)return;const b=acc;if(!b.x&&!b.y&&!b.s)return;acc={x:0,y:0,s:0};sending=true;
 const p=b.s?api({op:'scroll',dy:Math.round(-b.s*ssp*4)}):api({op:'move',dx:Math.round(b.x),dy:Math.round(b.y)});p.finally(()=>{sending=false;flush()})}
pad.addEventListener('touchstart',e=>{e.preventDefault();for(const t of e.changedTouches)pts[t.identifier]={x:t.clientX,y:t.clientY};
 const n=Object.keys(pts).length;if(n==1){start0=Date.now();moved=0;maxT=1}maxT=Math.max(maxT,n)},{passive:false});
pad.addEventListener('touchmove',e=>{e.preventDefault();const n=Object.keys(pts).length;let sx=0,sy=0,c=0;
 for(const t of e.changedTouches){const o=pts[t.identifier];if(!o)continue;const dx=t.clientX-o.x,dy=t.clientY-o.y;sx+=dx;sy+=dy;c++;o.x=t.clientX;o.y=t.clientY}
 if(!c)return;sx/=c;sy/=c;moved+=Math.abs(sx)+Math.abs(sy);
 if(n>=2)acc.s+=sy;else{const v=Math.hypot(sx,sy),g=tsp*(1+Math.min(v,40)*0.05);acc.x+=sx*g;acc.y+=sy*g}flush()},{passive:false});
pad.addEventListener('touchend',e=>{e.preventDefault();for(const t of e.changedTouches)delete pts[t.identifier];
 if(!Object.keys(pts).length&&Date.now()-start0<260&&moved<10)api({op:'click',button:maxT>=2?'right':'left'})},{passive:false});
let mdown=null;pad.onmousedown=e=>{mdown={x:e.clientX,y:e.clientY,m:0}};onmouseup=()=>{if(mdown&&mdown.m<4)api({op:'click'});mdown=null};
pad.onmousemove=e=>{if(!mdown)return;const dx=e.clientX-mdown.x,dy=e.clientY-mdown.y;mdown.x=e.clientX;mdown.y=e.clientY;mdown.m+=Math.abs(dx)+Math.abs(dy);acc.x+=dx*tsp;acc.y+=dy*tsp;flush()};
$$('[data-click]').forEach(b=>b.onclick=()=>api({op:'click',button:b.dataset.click}));
const typer=$('#typer');let live=false;
$('#send').onclick=()=>{if(typer.value){api({op:'type',text:typer.value});typer.value=''}};
typer.onkeydown=e=>{if(e.key=='Enter'){e.preventDefault();live?api({op:'key',keys:['enter']}):$('#send').click()}else if(live&&e.key=='Backspace'&&!typer.value)api({op:'key',keys:['back']})};
typer.oninput=e=>{if(live&&typer.value){api({op:'type',text:typer.value});typer.value=''}};
$('#kb').onclick=()=>{live=!live;$('#kb').style.background=live?'#ffffff40':'';typer.placeholder=live?'Keys go straight to your PC':'Type on your PC';typer.focus()};
// apps
let editing=false;$('#edit').onclick=()=>{editing=!editing;$('#edit').textContent=editing?'Done':'Edit';$('#apps').classList.toggle('editing',editing)};
function drawApps(){const a=S.apps||[];$('#apps').innerHTML=a.map((n,i)=>`<div class="tile glass" data-i="${i}"><img src="/api/icon?i=${i}&t=${tok}&v=${encodeURIComponent(n)}" onerror="this.style.visibility='hidden'"><span>${esc(n)}</span><div class="x" data-x="${i}">×</div></div>`).join('')+
 `<div class="tile glass" id="add">${'<svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>'}<span>Add</span></div>`;
 $$('#apps .tile[data-i]').forEach(t=>t.onclick=e=>{if(e.target.dataset.x!=null){api({op:'apps_remove',i:+e.target.dataset.x}).then(load)}else if(!editing)api({op:'launch',i:+t.dataset.i})});
 $('#add').onclick=openSheet}
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let all=[];async function openSheet(){$('#sheet').classList.add('on');$('#startapps').textContent='Loading…';
 try{all=await (await fetch('/api/startapps',{headers:{'X-Token':tok}})).json()}catch(e){all=[]}listApps('')}
function listApps(q){$('#startapps').innerHTML=all.filter(n=>n.toLowerCase().includes(q.toLowerCase())).slice(0,80).map(n=>`<div class="app">${esc(n)}</div>`).join('');
 $$('.app').forEach(d=>d.onclick=()=>{api({op:'apps_add',name:d.textContent}).then(()=>{$('#sheet').classList.remove('on');setTimeout(load,600)})})}
$('#find').oninput=e=>listApps(e.target.value);$('#sheet').onclick=e=>{if(e.target.id=='sheet')$('#sheet').classList.remove('on')};
// modes
function drawModes(){const m=S.modes||{};$('#modeseg').innerHTML=Object.keys(m).map(k=>`<button class="${k==mode?'on':''}">${k}</button>`).join('');
 $$('#modeseg button').forEach(b=>b.onclick=()=>{mode=b.textContent;localStorage.setItem('deckMode',mode);drawModes()});
 $('#modes').innerHTML=(m[mode]||[]).map(([k,n])=>`<button class="tile glass${k=='close'?' red':''}" data-mode="${mode}:${k}">${svg(k)}<span>${n}</span></button>`).join('');
 $$('[data-mode]').forEach(b=>b.onclick=()=>api({op:'mode',id:b.dataset.mode}))}
// pc
function seg(el,opts,cur,set){el.innerHTML=opts.map(([n,v])=>`<button class="${v==cur?'on':''}">${n}</button>`).join('');
 [...el.children].forEach((b,i)=>b.onclick=()=>{set(opts[i][1]);seg(el,opts,opts[i][1],set)})}
seg($('#tspeed'),TS,tsp,v=>{tsp=v;localStorage.setItem('deckTS',v)});seg($('#sspeed'),SS,ssp,v=>{ssp=v;localStorage.setItem('deckSS',v)});
$$('[data-power]').forEach(b=>{const a=b.dataset.power;if(!b.hasAttribute('data-hold')){b.onclick=()=>api({op:'power',action:a});return}
 let t,bar=b.querySelector('i');const go=e=>{e.preventDefault();bar.style.transition='width 1s linear';bar.style.width='100%';
  t=setTimeout(()=>{api({op:'power',action:a});$('#pnote').innerHTML=(a=='restart'?'Restarting':'Shutting down')+' in 30 seconds. <u id="cancel">Cancel</u>';$('#cancel').onclick=()=>{api({op:'power',action:'cancel'});$('#pnote').textContent='Cancelled.'}},1000)};
 const stop=()=>{clearTimeout(t);bar.style.transition='none';bar.style.width='0'};
 b.addEventListener('touchstart',go,{passive:false});b.addEventListener('mousedown',go);['touchend','touchcancel','mouseup','mouseleave'].forEach(x=>b.addEventListener(x,stop))});
// state
let lastArt='',lastApps='';
async function load(){if(!tok)return;try{const r=await fetch('/api/state',{headers:{'X-Token':tok}});if(r.status==401)return unpair();
 S=await r.json();$('#isl').classList.remove('off')}catch(e){$('#isl').classList.add('off');return}
 $('#pcname').textContent=$('#pctitle').textContent=S.name;
 const m=S.media;$('#song').textContent=m?m.title:'Nothing playing';$('#artist').textContent=m?(m.artist||''):'Start some music on your PC';
 $('#pp').innerHTML=svg(m&&m.playing?'pp':'start');
 const art=m&&m.art?m.art:'';if(art!=lastArt){lastArt=art;$('#art').style.backgroundImage=art?`url(/api/art?v=${art}&t=${tok})`:'';$('#art svg').style.display=art?'none':''}
 if(S.volume!=null&&document.activeElement!=$('#vol')){$('#vol').value=S.volume;$('#volv').textContent=S.volume}
 $('#cpu').textContent=S.cpu+'%';$('#ram').textContent=S.ram+'%';$('#disk').textContent=S.disk+'%';$('#ramt').classList.toggle('hot',S.ram>85);
 const ak=JSON.stringify(S.apps);if(ak!=lastApps){lastApps=ak;drawApps()}if(!$('#modes').children.length)drawModes()}
function start(){load();setInterval(()=>{if(!document.hidden)load()},1500)}
tok?start():pair();
</script></body></html>"""
