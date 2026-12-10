"""
Phone Drop: send files between this PC and a phone on the same Wi-Fi.

While a session is open, a small web server runs on a random port of this PC's local address. The phone opens the
page (QR code), enters the 4-digit PIN shown on the PC, then can upload files to the PC and download the files you
dropped on the PC. The session ends after 10 minutes, on Cancel, or after 5 wrong PINs. Nothing goes over the internet.
"""

import json
import os
import secrets
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QStackedLayout, QVBoxLayout, QWidget)

import pages
from pages import PageWindow, label, line_icon

SESSION_SECONDS = 600
MAX_PIN_TRIES = 5


def lan_ip():
    """This PC's address on the local network (no packets are sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def unique_path(folder, name):
    name = os.path.basename(name.replace("\\", "/")).strip() or "file"
    name = "".join(c for c in name if c not in '<>:"/\\|?*' and ord(c) >= 32)[:150] or "file"
    base, ext = os.path.splitext(name)
    path, n = os.path.join(folder, name), 1
    while os.path.exists(path):
        path = os.path.join(folder, f"{base} ({n}){ext}")
        n += 1
    return path


class DropSignals(QObject):
    received = Signal(str)     # path of a file the phone sent
    connected = Signal()       # the phone entered the right PIN
    ended = Signal(str)        # reason


class DropSession:
    def __init__(self, save_dir):
        self.save_dir = save_dir
        self.pin = f"{secrets.randbelow(10000):04d}"
        self.token = secrets.token_urlsafe(18)
        self.expires = time.time() + SESSION_SECONDS
        self.outgoing = []
        self.tries = 0
        self.active = True
        self.signals = DropSignals()
        session = self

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

            def authed(self, q):
                tok = self.headers.get("X-Token") or (q.get("t") or [""])[0]
                if not session.alive():
                    self.send(410, {"error": "This session has ended. Start a new one on your PC."})
                    return False
                if not secrets.compare_digest(tok, session.token):
                    self.send(403, {"error": "Enter the PIN first"})
                    return False
                return True

            def do_GET(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                if u.path == "/":
                    self.send(200, PHONE_PAGE, "text/html; charset=utf-8")
                elif u.path == "/files":
                    if self.authed(q):
                        self.send(200, {"files": [{"name": os.path.basename(p), "size": os.path.getsize(p)}
                                                  for p in session.outgoing if os.path.exists(p)],
                                        "left": int(session.expires - time.time())})
                elif u.path.startswith("/file/"):
                    if not self.authed(q):
                        return
                    try:
                        path = session.outgoing[int(u.path.rsplit("/", 1)[1])]
                        size = os.path.getsize(path)
                    except (ValueError, IndexError, OSError):
                        self.send(404, {"error": "Not found"})
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(size))
                    self.send_header("Content-Disposition",
                                     "attachment; filename*=UTF-8''" + quote(os.path.basename(path)))
                    self.end_headers()
                    with open(path, "rb") as f:
                        while chunk := f.read(1 << 16):
                            self.wfile.write(chunk)
                else:
                    self.send(404, {"error": "Not found"})

            def do_POST(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                length = int(self.headers.get("Content-Length") or 0)
                if u.path == "/auth":
                    pin = self.rfile.read(min(length, 64)).decode(errors="ignore").strip()
                    if not session.alive():
                        self.send(410, {"error": "This session has ended. Start a new one on your PC."})
                    elif secrets.compare_digest(pin, session.pin):
                        self.send(200, {"token": session.token, "left": int(session.expires - time.time())})
                        session.signals.connected.emit()
                    else:
                        session.tries += 1
                        if session.tries >= MAX_PIN_TRIES:
                            session.stop("Too many wrong PINs")
                        self.send(403, {"error": "Wrong PIN"})
                elif u.path == "/upload":
                    if not self.authed(q):
                        return
                    name = unquote((q.get("name") or ["file"])[0])
                    os.makedirs(session.save_dir, exist_ok=True)
                    path = unique_path(session.save_dir, name)
                    left = length
                    try:
                        with open(path, "wb") as f:
                            while left > 0:
                                chunk = self.rfile.read(min(left, 1 << 16))
                                if not chunk:
                                    break
                                f.write(chunk)
                                left -= len(chunk)
                    except OSError as exc:
                        self.send(500, {"error": str(exc)})
                        return
                    if left > 0:   # connection dropped: don't keep half a file
                        os.remove(path)
                        self.send(400, {"error": "Upload interrupted"})
                        return
                    session.signals.received.emit(path)
                    self.send(200, {"saved": os.path.basename(path)})
                else:
                    self.send(404, {"error": "Not found"})

        self.server = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = f"http://{lan_ip()}:{self.port}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def alive(self):
        return self.active and time.time() < self.expires

    def stop(self, reason="Stopped"):
        if not self.active:
            return
        self.active = False
        threading.Thread(target=self._shutdown, daemon=True).start()
        self.signals.ended.emit(reason)

    def _shutdown(self):
        self.server.shutdown()
        self.server.server_close()


def qr_pixmap(text, size):
    """QR code as a white-on-black-friendly pixmap (dark modules on white, quiet zone included)."""
    import segno
    rows = [list(r) for r in segno.make(text, error="m").matrix_iter(border=2)]
    n = len(rows)
    img = QImage(size, size, QImage.Format_RGB32)
    img.fill(QColor("white"))
    p = QPainter(img)
    cell = size / n
    for y, row in enumerate(rows):
        for x, on in enumerate(row):
            if on:
                p.fillRect(QRectF(x * cell, y * cell, cell + 0.5, cell + 0.5), QColor("black"))
    p.end()
    return QPixmap.fromImage(img)


def phone_badge(size, ring=False, color=None):
    """Phone-with-up-arrow glyph inside a tinted circle (idle) or a grey ring (phone connected)."""
    acc = QColor(color or pages.ACCENT)
    dpr = 2.0
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    c = size / 2
    if ring:
        p.setPen(QPen(QColor("#2c2c2e"), 6))
        p.drawEllipse(QRectF(3, 3, size - 6, size - 6))
    else:
        tint = QColor(acc)
        tint.setAlpha(46)
        p.setPen(Qt.NoPen)
        p.setBrush(tint)
        p.drawEllipse(QRectF(0, 0, size, size))
    s = min(size, 72) / 72   # glyph scale
    p.translate(c, c)
    p.scale(s, s)
    p.setPen(QPen(acc, 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(QRectF(-10, -16, 20, 32), 4.5, 4.5)
    p.drawLine(QPointF(0, 6), QPointF(0, -7))
    p.drawLine(QPointF(-4, -3), QPointF(0, -7))
    p.drawLine(QPointF(4, -3), QPointF(0, -7))
    p.drawLine(QPointF(-3, 11), QPointF(3, 11))
    p.end()
    return pm


def check_badge(size):
    dpr = 2.0
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    green = QColor("#30D158")
    fill = QColor(green)
    fill.setAlpha(40)
    p.setBrush(fill)
    p.setPen(QPen(green, 2.2))
    p.drawEllipse(QRectF(2, 2, size - 4, size - 4))
    p.setPen(QPen(green, 3.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    c = size / 2
    p.drawPolyline([QPointF(c - 12, c), QPointF(c - 3, c + 9), QPointF(c + 13, c - 8)])
    p.end()
    return pm


class DropZone(QFrame):
    """Dashed rounded area; a click picks files."""
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.hot = False

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(pages.ACCENT) if self.hot else QColor("#3a3a3c"), 1.2, Qt.DashLine)
        pen.setDashPattern([5, 4])
        p.setPen(pen)
        p.setBrush(QColor(255, 255, 255, 8) if self.hot else Qt.NoBrush)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 14, 14)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()


def centered(*widgets):
    box = QVBoxLayout()
    box.setSpacing(4)
    box.addStretch()
    for w in widgets:
        if isinstance(w, int):
            box.addSpacing(w)
        else:
            box.addWidget(w, 0, Qt.AlignHCenter)
    box.addStretch()
    return box


class DropPage(PageWindow):
    """Phone Drop: drop or pick files to send, or receive from the phone, over a local QR + PIN session."""

    def __init__(self, family, save_dir):
        super().__init__(family)
        self.setStyleSheet(self.styleSheet() + """
            QLabel#title { font-size: 15px; font-weight: 600; }
            QLabel#title2 { font-size: 14px; font-weight: 600; }
            QLabel#sub { color: #8e8e93; }
            QLabel#small { color: #8e8e93; font-size: 12px; }
            QLabel#pin { font-size: 22px; font-weight: 700; letter-spacing: 7px; }
            QPushButton#pill { background: #1c1c1e; border-radius: 13px; padding: 7px 16px; font-weight: 600; }
            QPushButton#pill:hover { background: #2c2c2e; }
            QPushButton#link { background: transparent; padding: 4px 8px; font-weight: 600; }
            QPushButton#link:hover { color: #c7c7cc; }
            QPushButton#accent { border-radius: 10px; padding: 7px 16px; }
            QPushButton#grey { background: #2c2c2e; border-radius: 10px; padding: 7px 16px; font-weight: 600; }
            QPushButton#grey:hover { background: #3a3a3c; }
            QFrame#qrcard { background: white; border-radius: 12px; }
            QWidget#clear { background: transparent; }
            QListWidget::item { padding: 4px 6px; }
        """)
        self.save_dir = save_dir
        self.session = None
        self.files = []          # offered to the phone (the session serves this same list)
        self.got = []            # received this session
        self.mode = "receive"
        self.setAcceptDrops(True)
        self.stack = QStackedLayout(self)

        # idle: one big drop zone
        idle = QWidget()
        il = QVBoxLayout(idle)
        il.setContentsMargins(10, 2, 10, 8)
        self.zone = DropZone()
        self.zone.clicked.connect(self.add_files)
        badge = QLabel()
        badge.setPixmap(phone_badge(72))
        recv = QPushButton("  Receive from phone")
        recv.setObjectName("pill")
        recv.setIcon(line_icon("down", "#ffffff", 14))
        recv.clicked.connect(lambda: self.start("receive"))
        self.idle_note = label("", "small")
        self.zone.setLayout(centered(badge, 10, label("Drop files to send to your phone", "title"),
                                     label("Or click to choose files", "sub"), 12, recv, 4, self.idle_note))
        il.addWidget(self.zone)
        self.stack.addWidget(idle)

        # session: list on the left, QR / connected on the right
        sess = QWidget()
        sl = QHBoxLayout(sess)
        sl.setContentsMargins(10, 2, 10, 8)
        sl.setSpacing(10)
        left = QFrame()
        left.setObjectName("card")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(14, 10, 14, 10)
        self.left_title = label("", "small")
        self.left_title.setMinimumWidth(10)
        ll.addWidget(self.left_title)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda it: QDesktopServices.openUrl(
            QUrl.fromLocalFile(it.data(Qt.UserRole))))
        ll.addWidget(self.list, 1)
        arrow = QLabel()
        arrow.setPixmap(line_icon("down", "#8e8e93", 18).pixmap(18, 18))
        self.empty_text = label("", "sub")
        self.empty_text.setWordWrap(True)
        self.empty_text.setAlignment(Qt.AlignCenter)
        self.empty = QWidget()
        self.empty.setObjectName("clear")
        self.empty.setLayout(centered(arrow, 6, self.empty_text))
        ll.addWidget(self.empty, 1)
        sl.addWidget(left, 1)

        right = QFrame()
        right.setObjectName("card")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(14, 14, 14, 10)
        self.right_stack = QStackedLayout()
        qrv = QWidget()
        qrv.setObjectName("clear")
        ql = QHBoxLayout(qrv)
        ql.setContentsMargins(0, 0, 0, 0)
        ql.setSpacing(16)
        qrcard = QFrame()
        qrcard.setObjectName("qrcard")
        qrcard.setFixedSize(150, 150)
        qcl = QVBoxLayout(qrcard)
        qcl.setContentsMargins(9, 9, 9, 9)
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignCenter)
        qcl.addWidget(self.qr)
        ql.addWidget(qrcard, 0, Qt.AlignVCenter)
        txt = QVBoxLayout()
        txt.setSpacing(4)
        self.qr_title = label("", "title2")
        self.qr_title.setWordWrap(True)
        self.qr_sub = label("", "sub")
        self.qr_sub.setWordWrap(True)
        txt.addWidget(self.qr_title)
        txt.addWidget(self.qr_sub)
        pr = QHBoxLayout()
        pr.addWidget(label("PIN", "small"))
        pr.addSpacing(8)
        self.pin = label("", "pin")
        pr.addWidget(self.pin)
        pr.addStretch()
        txt.addSpacing(4)
        txt.addLayout(pr)
        txt.addStretch()
        ql.addLayout(txt, 1)
        self.right_stack.addWidget(qrv)
        conn = QWidget()
        conn.setObjectName("clear")
        cl = QHBoxLayout(conn)
        cl.setContentsMargins(16, 0, 0, 0)
        cl.setSpacing(22)
        ringl = QLabel()
        ringl.setPixmap(phone_badge(124, ring=True))
        cl.addWidget(ringl, 0, Qt.AlignVCenter)
        ct = QVBoxLayout()
        ct.addStretch()
        ct.addWidget(label("Phone connected", "title2"))
        self.conn_sub = label("", "sub")
        self.conn_sub.setWordWrap(True)
        ct.addWidget(self.conn_sub)
        ct.addStretch()
        cl.addLayout(ct, 1)
        self.right_stack.addWidget(conn)
        rl.addLayout(self.right_stack, 1)
        foot = QHBoxLayout()
        self.expires = label("", "small")
        foot.addWidget(self.expires)
        foot.addStretch()
        cancel = QPushButton("Cancel")
        cancel.setObjectName("link")
        cancel.clicked.connect(self.cancel)
        foot.addWidget(cancel)
        rl.addLayout(foot)
        sl.addWidget(right, 1)
        self.stack.addWidget(sess)

        # done: what the phone sent
        done = QWidget()
        dl = QVBoxLayout(done)
        dl.setContentsMargins(10, 2, 10, 8)
        card = QFrame()
        card.setObjectName("card")
        ok = QLabel()
        ok.setPixmap(check_badge(64))
        self.done_sub = label("", "sub")
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch()
        b_open = QPushButton("  Open")
        b_open.setObjectName("accent")
        b_open.setIcon(line_icon("external", "#ffffff", 14))
        b_open.clicked.connect(self.open_last)
        b_show = QPushButton("  Show in folder")
        b_show.setObjectName("grey")
        b_show.setIcon(line_icon("folder", "#ffffff", 14))
        b_show.clicked.connect(self.show_in_folder)
        b_done = QPushButton("Done")
        b_done.setObjectName("link")
        b_done.clicked.connect(self.cancel)
        for b in (b_open, b_show, b_done):
            btns.addWidget(b)
        btns.addStretch()
        lay = centered(ok, 8, label("Received ✓", "title"), self.done_sub, 12)
        lay.insertLayout(lay.count() - 1, btns)
        card.setLayout(lay)
        dl.addWidget(card)
        self.stack.addWidget(done)

        self.timer = QTimer(self, interval=1000, timeout=self.tick)
        self.settle = QTimer(self, singleShot=True, interval=1500, timeout=self.show_done)

    # ---- session ----
    def start(self, mode="receive"):
        self.mode = mode
        if not (self.session and self.session.alive()):
            try:
                self.session = DropSession(self.save_dir)
            except OSError as exc:
                self.idle_note.setText(f"Couldn't start: {exc}")
                return
            self.session.outgoing = self.files
            self.session.signals.received.connect(self.on_received)
            # bound methods (not lambdas) so Qt runs them on the UI thread, not the server thread
            self.session.signals.connected.connect(self.on_connected)
            self.session.signals.ended.connect(self.on_ended)
            self.got = []
            self.list.clear()
            for path in self.files:
                self.add_row("↑", path)
            self.qr.setPixmap(qr_pixmap(self.session.url, 132))
            self.pin.setText(self.session.pin)
            self.right_stack.setCurrentIndex(0)
            self.timer.start()
        if mode == "send":
            n = len(self.files)
            self.qr_title.setText("Get files on your phone")
            self.qr_sub.setText(f"Scan the code, enter the PIN and tap Download. {n} file{'s' * (n != 1)} ready.")
            self.left_title.setText("Sending to your phone")
            self.conn_sub.setText("Download the files on your phone")
        else:
            self.qr_title.setText("Choose files on your phone")
            self.qr_sub.setText("Scan the code, then pick photos or files to send to this PC.")
            self.left_title.setText("Saving to " + os.path.basename(self.save_dir))
            self.conn_sub.setText("Choose files on your phone")
        self.empty_text.setText("Files from your phone appear here")
        self.qr.setToolTip(self.session.url)
        self.update_list()
        self.tick()
        self.stack.setCurrentIndex(1)

    def tick(self):
        s = self.session
        if not s:
            return
        if not s.alive():
            s.stop("Session ended")
            return
        left = int(s.expires - time.time())
        self.expires.setText(f"Expires in {left // 60}:{left % 60:02d}")

    def on_connected(self):
        self.right_stack.setCurrentIndex(1)

    def on_ended(self, reason):
        self.timer.stop()
        self.settle.stop()
        self.idle_note.setText("" if reason in ("Cancelled", "Stopped") else reason)
        self.stack.setCurrentIndex(0)

    def cancel(self):
        if self.session:
            self.session.stop("Cancelled")
        self.files.clear()
        self.stack.setCurrentIndex(0)

    def stop(self):
        if self.session:
            self.session.stop("Stopped")

    # ---- phone -> PC ----
    def on_received(self, path):
        self.got.append(path)
        self.add_row("↓", path)
        self.update_list()
        if self.stack.currentIndex() == 2:
            self.show_done()
        else:
            self.settle.start()   # wait for the rest of the batch

    def show_done(self):
        n = len(self.got)
        self.done_sub.setText(f"{n} file{'s' * (n != 1)} saved to {os.path.basename(self.save_dir)}")
        self.stack.setCurrentIndex(2)

    def open_last(self):
        if self.got:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.got[-1]))

    def show_in_folder(self):
        if self.got and os.path.exists(self.got[-1]):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(self.got[-1])])
        else:
            self.open_folder()

    def open_folder(self):
        os.makedirs(self.save_dir, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.save_dir))

    # ---- PC -> phone ----
    def add_row(self, arrow, path):
        it = QListWidgetItem(f"{arrow}  {os.path.basename(path)}")
        it.setData(Qt.UserRole, path)
        it.setToolTip(path)
        self.list.insertItem(0, it)

    def update_list(self):
        has = self.list.count() > 0
        self.list.setVisible(has)
        self.empty.setVisible(not has)

    def add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Files to send to your phone")
        self.offer(paths)

    def offer(self, paths):
        new = [p for p in paths if os.path.isfile(p) and p not in self.files]
        if not new:
            return
        self.files.extend(new)   # same list object the session serves
        for path in new:
            if self.session and self.session.alive():
                self.add_row("↑", path)
        self.start(self.mode if self.stack.currentIndex() == 1 else "send")   # keep a running receive session

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.zone.hot = True
            self.zone.update()

    def dragLeaveEvent(self, e):
        self.zone.hot = False
        self.zone.update()

    def dropEvent(self, e):
        self.zone.hot = False
        self.zone.update()
        self.offer([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])


PHONE_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>Islet Drop</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; background: #000; color: #f2f2f7; font: 16px -apple-system, system-ui, "Segoe UI", Roboto, sans-serif; }
  main { max-width: 480px; margin: 0 auto; padding: 28px 22px 40px; }
  h1 { font-size: 30px; margin: 18px 0 6px; }
  .sub { color: #8e8e93; margin: 0 0 24px; }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 600; }
  .pill { width: 34px; height: 14px; background: #fff; border-radius: 8px; display: inline-block; }
  .card { background: #111113; border: 1px solid #222; border-radius: 22px; padding: 20px; margin-bottom: 16px; }
  .pin { display: flex; gap: 10px; justify-content: center; }
  .pin input { width: 58px; height: 68px; text-align: center; font-size: 30px; font-weight: 700; color: #fff;
               background: #1c1c1e; border: 1px solid #333; border-radius: 16px; outline: none; }
  .pin input:focus { border-color: #0a84ff; }
  .err { color: #ff453a; text-align: center; min-height: 20px; margin-top: 10px; font-size: 14px; }
  label.drop { display: block; text-align: center; padding: 34px 10px; border: 2px dashed #333; border-radius: 22px; }
  label.drop b { display: block; font-size: 19px; margin-top: 12px; }
  .up { width: 62px; height: 62px; border-radius: 50%; background: #fff; color: #000; font-size: 30px;
        line-height: 62px; margin: 0 auto; }
  .row { display: flex; justify-content: space-between; gap: 10px; padding: 10px 0; border-top: 1px solid #222; }
  .row:first-child { border-top: none; }
  .row span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .muted { color: #8e8e93; font-size: 14px; }
  a.dl { color: #0a84ff; text-decoration: none; font-weight: 600; white-space: nowrap; }
  footer { text-align: center; color: #636366; font-size: 13px; margin-top: 26px; }
  .hidden { display: none; }
</style></head>
<body><main>
  <div class="brand"><span class="pill"></span> Islet Drop</div>
  <h1>Send to your PC</h1>
  <p class="sub">Photos, videos or any file, saved straight to your PC over your Wi-Fi.</p>

  <div id="login" class="card">
    <p class="muted" style="text-align:center;margin-top:0">Enter the PIN shown on your PC</p>
    <div class="pin">
      <input inputmode="numeric" maxlength="1"><input inputmode="numeric" maxlength="1">
      <input inputmode="numeric" maxlength="1"><input inputmode="numeric" maxlength="1">
    </div>
    <div id="err" class="err"></div>
  </div>

  <div id="app" class="hidden">
    <label class="drop card"><div class="up">&#8593;</div><b>Tap to choose photos or files</b>
      <span class="muted">Any size, as many as you like</span>
      <input id="pick" type="file" multiple hidden></label>
    <div class="card"><div class="muted" style="margin-bottom:6px">Sent to PC</div><div id="sent">
      <div class="muted">Nothing yet</div></div></div>
    <div class="card"><div class="muted" style="margin-bottom:6px">From your PC</div><div id="fromPc">
      <div class="muted">Drop files on Islet's Phone Drop page to get them here</div></div></div>
  </div>
  <footer>Private &middot; local network only &middot; <span id="left">ends in 10:00</span></footer>
</main>
<script>
let token = "", left = 600;
const boxes = [...document.querySelectorAll(".pin input")];
boxes[0].focus();
boxes.forEach((b, i) => {
  b.addEventListener("input", () => {
    b.value = b.value.replace(/\\D/g, "");
    if (b.value && i < 3) boxes[i + 1].focus();
    const pin = boxes.map(x => x.value).join("");
    if (pin.length === 4) login(pin);
  });
  b.addEventListener("keydown", e => { if (e.key === "Backspace" && !b.value && i) boxes[i - 1].focus(); });
});
async function login(pin) {
  const r = await fetch("/auth", {method: "POST", body: pin});
  const j = await r.json();
  if (!r.ok) {
    document.getElementById("err").textContent = j.error;
    boxes.forEach(x => x.value = ""); boxes[0].focus(); return;
  }
  token = j.token; left = j.left;
  document.getElementById("login").classList.add("hidden");
  document.getElementById("app").classList.remove("hidden");
  refresh(); setInterval(refresh, 3000);
}
setInterval(() => {
  left = Math.max(0, left - 1);
  document.getElementById("left").textContent =
    left ? "ends in " + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0") : "session ended";
}, 1000);
function esc(s) { return s.replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c])); }
function size(n) { return n > 1e9 ? (n / 1e9).toFixed(1) + " GB" : n > 1e6 ? (n / 1e6).toFixed(1) + " MB" :
                   Math.max(1, Math.round(n / 1e3)) + " KB"; }
async function refresh() {
  const r = await fetch("/files", {headers: {"X-Token": token}});
  if (!r.ok) return;
  const j = await r.json(); left = j.left;
  const box = document.getElementById("fromPc");
  if (j.files.length) box.innerHTML = j.files.map((f, i) =>
    `<div class="row"><span>${esc(f.name)} <span class="muted">${size(f.size)}</span></span>` +
    `<a class="dl" href="/file/${i}?t=${token}" download>Download</a></div>`).join("");
}
document.getElementById("pick").addEventListener("change", e => {
  const sent = document.getElementById("sent");
  if (sent.querySelector(".muted") && !sent.querySelector(".row")) sent.innerHTML = "";
  for (const f of e.target.files) {
    const row = document.createElement("div");
    row.className = "row";
    row.innerHTML = `<span>${esc(f.name)}</span><span class="muted">0%</span>`;
    sent.prepend(row);
    const x = new XMLHttpRequest();
    x.open("POST", "/upload?name=" + encodeURIComponent(f.name));
    x.setRequestHeader("X-Token", token);
    x.upload.onprogress = ev => { if (ev.lengthComputable) row.lastChild.textContent = Math.round(ev.loaded / ev.total * 100) + "%"; };
    x.onload = () => { row.lastChild.textContent = x.status === 200 ? "Sent \\u2713" : "Failed"; };
    x.onerror = () => { row.lastChild.textContent = "Failed"; };
    x.send(f);
  }
  e.target.value = "";
});
</script></body></html>
"""
