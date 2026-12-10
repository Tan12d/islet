"""
Islet text pages: Clipboard history, Notes and Links.

These pages need typing, which the island window can't take (it never steals focus), so each one is a small
focusable window that Islet places exactly over the panel body while the page is open.
Data lives next to settings.json in %APPDATA%\\WinIsland.
"""

import hashlib
import json
import math
import os
import re
import time
import uuid
import webbrowser
from urllib.parse import quote_plus

from PySide6.QtCore import QDate, QDateTime, QEvent, QLocale, QPointF, QRectF, QSize, Qt, QTimer, QTimeZone, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen,
                           QPolygonF, QIcon, QImage, QPixmap, QTextBlockFormat, QTextCharFormat, QTextCursor,
                           QTextListFormat)
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QCompleter, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QSlider, QTextEdit,
                               QVBoxLayout, QWidget)

URL_RE = re.compile(r"^(https?://|www\.)\S+$", re.I)


def ago(t):
    s = max(0, int(time.time() - t))
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)   # never leaves a half-written file behind


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #
class ClipStore:
    MAX_TEXT, MAX_IMAGES, MAX_CHARS = 200, 30, 20000

    def __init__(self, folder):
        self.path = os.path.join(folder, "clipboard.json")
        self.img_dir = os.path.join(folder, "clipboard_images")
        self.max_text, self.max_hours = self.MAX_TEXT, 0   # Settings > Panels; 0 hours = keep until the limit
        self.items = [i for i in load_json(self.path, []) if i.get("kind") != "image" or os.path.exists(i["path"])]
        seen = set()
        for i in [i for i in self.items if i["kind"] == "image"]:   # drop doubles saved before images had a hash
            if "hash" not in i:
                img = QImage(i["path"]).convertToFormat(QImage.Format_ARGB32)
                i["hash"] = hashlib.sha1(bytes(img.constBits())).hexdigest()
            if i["hash"] in seen:
                self.remove(i, save=False)
            seen.add(i["hash"])

    def save(self):
        save_json(self.path, self.items)

    def add_text(self, text):
        text = text.strip()[: self.MAX_CHARS]
        if not text:
            return
        old = next((i for i in self.items if i.get("text") == text), None)
        if old:
            self.items.remove(old)
        kind = "link" if URL_RE.match(text) else "text"
        self.items.insert(0, {"kind": kind, "text": text, "t": time.time(), "pinned": bool(old and old["pinned"])})
        self._trim()

    def add_image(self, img: QImage):
        if img.isNull():
            return
        img = img.convertToFormat(QImage.Format_ARGB32)
        digest = hashlib.sha1(bytes(img.constBits())).hexdigest()
        old = next((i for i in self.items if i.get("hash") == digest), None)
        if old:   # same picture again (Windows often reports one copy twice): move it to the top
            self.items.remove(old)
            old["t"] = time.time()
            self.items.insert(0, old)
            self.save()
            return
        os.makedirs(self.img_dir, exist_ok=True)
        path = os.path.join(self.img_dir, f"{int(time.time() * 1000)}.png")
        if not img.save(path, "PNG"):
            return
        self.items.insert(0, {"kind": "image", "path": path, "w": img.width(), "h": img.height(),
                              "t": time.time(), "pinned": False, "hash": digest})
        self._trim()

    def _trim(self):
        if self.max_hours:
            cut = time.time() - self.max_hours * 3600
            for i in [i for i in self.items if not i["pinned"] and i["t"] < cut]:
                self.remove(i, save=False)
        for kind, limit in (("image", self.MAX_IMAGES), (None, self.max_text)):
            mine = [i for i in self.items if (i["kind"] == "image") == (kind == "image")]
            for i in [i for i in mine if not i["pinned"]][limit:]:   # pinned entries don't count
                self.remove(i, save=False)
        self.save()

    def remove(self, item, save=True):
        if item in self.items:
            self.items.remove(item)
            if item["kind"] == "image":
                try:
                    os.remove(item["path"])
                except OSError:
                    pass
        if save:
            self.save()

    def clear(self):
        for i in [i for i in self.items if not i["pinned"]]:
            self.remove(i, save=False)
        self.save()


class NoteStore:
    def __init__(self, folder):
        self.path = os.path.join(folder, "notes.json")
        self.notes = load_json(self.path, [])

    def save(self):
        save_json(self.path, self.notes)

    def ordered(self):
        return sorted(self.notes, key=lambda n: (not n.get("pinned"), -n["updated"]))

    def create(self, title="", html=""):
        note = {"id": uuid.uuid4().hex, "title": title, "html": html, "text": "", "updated": time.time(),
                "pinned": False}
        self.notes.append(note)
        self.save()
        return note


ENGINES = [
    ("Google", "https://www.google.com/search?q="),
    ("YouTube", "https://www.youtube.com/results?search_query="),
    ("GitHub", "https://github.com/search?q="),
    ("Stack Overflow", "https://stackoverflow.com/search?q="),
    ("ChatGPT", "https://chatgpt.com/?q="),
    ("Perplexity", "https://www.perplexity.ai/search?q="),
]


class LinkStore:
    def __init__(self, folder):
        self.path = os.path.join(folder, "links.json")
        data = load_json(self.path, {})
        self.saved = data.get("saved", [])
        self.engine = data.get("engine", "Google")

    def save(self):
        save_json(self.path, {"saved": self.saved, "engine": self.engine})


URL_OPENER = None   # island.py sets this: returns True when it opened the link itself (web drawer)


def open_url(url):
    if not re.match(r"^[a-z]+://", url, re.I):
        url = "https://" + url
    if URL_OPENER and URL_OPENER(url):
        return
    webbrowser.open(url)


# --------------------------------------------------------------------------- #
# Page windows
# --------------------------------------------------------------------------- #
CSS = """
QWidget { background: #000; color: #fff; font-family: "%s"; font-size: 13px; }
QLabel { background: transparent; }
QLabel#dim { color: #8e8e93; font-size: 12px; }
QLabel#head { font-size: 13px; font-weight: 600; }
QLineEdit { background: #1c1c1e; border: none; border-radius: 9px; padding: 6px 10px;
            selection-background-color: #0A84FF; }
QLineEdit#bare { background: transparent; padding: 2px 0; font-size: 19px; font-weight: 600; }
QListWidget { background: transparent; border: none; outline: 0; }
QListWidget::item { border-radius: 9px; padding: 5px 8px; margin: 1px 0; color: #fff; }
QListWidget::item:selected { background: #2a2a2c; }
QListWidget::item:hover:!selected { background: #161618; }
QPushButton { background: #1c1c1e; border: none; border-radius: 9px; padding: 5px 12px; }
QPushButton:hover { background: #2c2c2e; }
QPushButton#accent { background: #0A84FF; font-weight: 600; }
QPushButton#accent:hover { background: #2490ff; }
QPushButton#tab { background: transparent; color: #8e8e93; padding: 4px 4px; border-radius: 0; }
QPushButton#tab:checked { color: #fff; border-bottom: 2px solid #0A84FF; }
QPushButton#chip { background: transparent; color: #ddd; padding: 4px 10px; border-radius: 12px; }
QPushButton#chip:hover { background: #1c1c1e; }
QPushButton#chip:checked { background: #1d2a44; color: #fff; }
QPushButton#tool { background: transparent; border-radius: 6px; padding: 3px 7px; color: #ddd; }
QPushButton#tool:hover { background: #2c2c2e; }
QPushButton#tool:checked { background: #3a3a3c; color: #fff; }
QTextEdit, QPlainTextEdit { background: transparent; border: none; selection-background-color: #0A84FF; }
QFrame#card { background: #121214; border-radius: 14px; }
QFrame#vsep { background: #1f1f22; }
QScrollBar:vertical { width: 6px; background: transparent; margin: 2px; border: none; }
QScrollBar:horizontal { height: 6px; background: transparent; margin: 2px; border: none; }
QScrollBar::handle:horizontal { background: #3a3a3c; border-radius: 3px; min-width: 24px; }
QScrollBar::handle:vertical { background: #3a3a3c; border-radius: 3px; min-height: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; background: none; border: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
"""


ACCENT = "#0A84FF"   # set by Islet from Settings → Appearance
TEXT_SCALE, CONTRAST = 1.0, False   # set by Islet from Settings → Accessibility


def a11y_css(css):
    """Bigger text and brighter secondary text, as chosen under Accessibility."""
    if TEXT_SCALE != 1.0:
        css = re.sub(r"font-size:\s*(\d+(?:\.\d+)?)px",
                     lambda m: f"font-size: {round(float(m.group(1)) * TEXT_SCALE)}px", css)
    if CONTRAST:
        css = re.sub(r"rgba\(\s*235,\s*235,\s*245,\s*0?\.\d+\s*\)", "rgba(235,235,245,0.88)", css)
    return css


class PageWindow(QWidget):
    """Focusable frameless window drawn over the island's page area."""
    close_panel = Signal()

    def setStyleSheet(self, css):
        # pages extend their sheet with setStyleSheet(styleSheet() + more): keep the raw text so scaling runs once
        done = super().styleSheet()
        self._raw = getattr(self, "_raw", "") + css[len(done):] if done and css.startswith(done) else css
        super().setStyleSheet(a11y_css(re.sub("#0A84FF", ACCENT, self._raw, flags=re.I)))

    def __init__(self, family):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint |
                         Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet(CSS % family)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close_panel.emit()
        else:
            super().keyPressEvent(e)

    def refresh(self):
        pass


def vsep():
    f = QFrame()
    f.setObjectName("vsep")
    f.setFixedWidth(1)
    return f


def label(text, name=None):
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    return lb


def tool(text, tip, slot, checkable=False, bold=False):
    b = QPushButton(text)
    b.setObjectName("tool")
    b.setToolTip(tip)
    b.setCheckable(checkable)
    if bold:
        f = b.font()
        f.setBold(True)
        b.setFont(f)
    b.clicked.connect(slot)
    return b


class ClipboardPage(PageWindow):
    def __init__(self, family, store: ClipStore):
        super().__init__(family)
        self.store = store
        self.filter = "all"
        root = QHBoxLayout(self)
        root.setContentsMargins(14, 2, 14, 8)
        root.setSpacing(14)

        left = QVBoxLayout()
        tabs = QHBoxLayout()
        tabs.setSpacing(6)
        self.tab_buttons = {}
        group = QButtonGroup(self)
        for key in ("all", "text", "image", "link"):
            b = QPushButton()
            b.setObjectName("tab")
            b.setCheckable(True)
            b.setChecked(key == "all")
            b.clicked.connect(lambda _=False, k=key: self.set_filter(k))
            group.addButton(b)
            tabs.addWidget(b)
            self.tab_buttons[key] = b
        tabs.addStretch()
        tabs.addWidget(tool("Clear", "Remove everything except pinned items", self.clear))
        left.addLayout(tabs)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search clipboard")
        self.search.textChanged.connect(self.refresh)
        left.addWidget(self.search)
        self.list = QListWidget()
        self.list.setIconSize(QSize(34, 34))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.currentRowChanged.connect(self.show_item)
        self.list.itemDoubleClicked.connect(lambda _: self.copy())
        left.addWidget(self.list, 1)
        side = QWidget()
        side.setLayout(left)
        side.setFixedWidth(320)
        root.addWidget(side)
        root.addWidget(vsep())

        right = QVBoxLayout()
        top = QHBoxLayout()
        self.meta = label("", "dim")
        top.addWidget(self.meta, 1)
        self.pin_btn = tool("Pin", "Keep this item when clearing", self.toggle_pin, checkable=True)
        top.addWidget(self.pin_btn)
        top.addWidget(tool("Delete", "Delete this item", self.delete))
        right.addLayout(top)
        self.preview_text = QPlainTextEdit()
        self.preview_text.setReadOnly(True)
        self.preview_img = QLabel()
        self.preview_img.setAlignment(Qt.AlignCenter)
        self.preview_img.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)   # never grows the window
        self.empty = label("Nothing copied yet\nCopied text, images and links appear here", "dim")
        self.empty.setAlignment(Qt.AlignCenter)
        for w in (self.preview_text, self.preview_img, self.empty):
            right.addWidget(w, 1)
        bottom = QHBoxLayout()
        self.info = label("", "dim")
        bottom.addWidget(self.info, 1)
        self.save_btn = QPushButton("Save…")
        self.save_btn.clicked.connect(self.save_image)
        bottom.addWidget(self.save_btn)
        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setObjectName("accent")
        self.copy_btn.clicked.connect(self.copy)
        bottom.addWidget(self.copy_btn)
        right.addLayout(bottom)
        root.addLayout(right, 1)
        self.shown = []

    def set_filter(self, key):
        self.filter = key
        self.refresh()

    def refresh(self):
        items = self.store.items
        counts = {"all": len(items)}
        for k in ("text", "image", "link"):
            counts[k] = sum(i["kind"] == k for i in items)
        for k, b in self.tab_buttons.items():
            b.setText({"all": "All", "text": "Text", "image": "Images", "link": "Links"}[k] + f"  {counts[k]}")
        q = self.search.text().lower()
        self.shown = [i for i in items if (self.filter == "all" or i["kind"] == self.filter) and
                      (not q or q in i.get("text", "").lower())]
        keep = self.list.currentRow()
        self.list.blockSignals(True)
        self.list.clear()
        for i in self.shown:
            if i["kind"] == "image":
                title = "Image"
                sub = f"{i['w']} × {i['h']} · {ago(i['t'])}"
            else:
                title = " ".join(i["text"].split())[:60]
                sub = ("Link · " if i["kind"] == "link" else "") + ago(i["t"])
            it = QListWidgetItem(("📌 " if i["pinned"] else "") + title + "\n" + sub)
            if i["kind"] == "image":
                it.setIcon(QPixmap(i["path"]).scaled(34, 34, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self.list.addItem(it)
        self.list.blockSignals(False)
        self.list.setCurrentRow(min(max(keep, 0), len(self.shown) - 1))
        self.show_item(self.list.currentRow())

    def current(self):
        r = self.list.currentRow()
        return self.shown[r] if 0 <= r < len(self.shown) else None

    def show_item(self, _row):
        i = self.current()
        self.preview_text.setVisible(bool(i) and i["kind"] != "image")
        self.preview_img.setVisible(bool(i) and i["kind"] == "image")
        self.empty.setVisible(not i)
        for w in (self.pin_btn, self.copy_btn):
            w.setEnabled(bool(i))
        self.save_btn.setVisible(bool(i) and i["kind"] == "image")
        if not i:
            self.meta.setText("")
            self.info.setText("")
            return
        self.pin_btn.setChecked(i["pinned"])
        kind = {"text": "Text", "link": "Link", "image": "Image"}[i["kind"]]
        self.meta.setText(f"{kind} · {ago(i['t'])}")
        if i["kind"] == "image":
            pm = QPixmap(i["path"])
            box = self.preview_img.size() if self.preview_img.width() > 40 else QSize(360, 170)
            self.preview_img.setPixmap(pm.scaled(box, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            size = os.path.getsize(i["path"]) / 1024 if os.path.exists(i["path"]) else 0
            self.info.setText(f"{i['w']} × {i['h']} · {size:.1f} KB")
        else:
            self.preview_text.setPlainText(i["text"])
            self.info.setText(f"{len(i['text'])} characters")

    def copy(self):
        i = self.current()
        if not i:
            return
        cb = QGuiApplication.clipboard()
        if i["kind"] == "image":
            cb.setImage(QImage(i["path"]))
        else:
            cb.setText(i["text"])

    def toggle_pin(self):
        i = self.current()
        if i:
            i["pinned"] = not i["pinned"]
            self.store.save()
            self.refresh()

    def delete(self):
        i = self.current()
        if i:
            self.store.remove(i)
            self.refresh()

    def clear(self):
        if self.store.items and QMessageBox.question(
                self, "Clear clipboard history", "Remove all clipboard items except pinned ones?") == QMessageBox.Yes:
            self.store.clear()
            self.refresh()

    def save_image(self):
        i = self.current()
        if i and i["kind"] == "image":
            dest, _ = QFileDialog.getSaveFileName(self, "Save image", os.path.expanduser("~/Pictures/clip.png"),
                                                  "PNG image (*.png)")
            if dest:
                QImage(i["path"]).save(dest, "PNG")


def line_icon(kind, color="#e5e5ea", size=18):
    """Small line icons for the page toolbars (search, plus, pin, copy, trash, list, check, note)."""
    dpr = 2.0
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(size / 2, size / 2)
    p.scale(size / 18, size / 18)
    p.setPen(QPen(QColor(color), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    pt = QPointF
    if kind == "search":
        p.drawEllipse(pt(-1.5, -1.5), 5, 5)
        p.drawLine(pt(2.2, 2.2), pt(6, 6))
    elif kind == "plus":
        p.drawLine(pt(0, -6.5), pt(0, 6.5))
        p.drawLine(pt(-6.5, 0), pt(6.5, 0))
    elif kind == "pin":
        path = QPainterPath(pt(-2.5, -6.5))
        for x, y in ((2.5, -6.5), (1.8, -1.5), (4.5, 1.5), (-4.5, 1.5), (-1.8, -1.5), (-2.5, -6.5)):
            path.lineTo(pt(x, y))
        p.drawPath(path)
        p.drawLine(pt(0, 1.5), pt(0, 7))
    elif kind == "copy":
        p.drawRoundedRect(QRectF(-3.5, -3.5, 9.5, 10), 2, 2)
        p.drawPolyline(QPolygonF([pt(-6, 3.5), pt(-6, -6.5), pt(3, -6.5)]))
    elif kind == "trash":
        p.drawLine(pt(-6.5, -4.5), pt(6.5, -4.5))
        p.drawPolyline(QPolygonF([pt(-2.5, -4.5), pt(-2.5, -6.5), pt(2.5, -6.5), pt(2.5, -4.5)]))
        p.drawPolyline(QPolygonF([pt(-5, -4.5), pt(-4.2, 6.5), pt(4.2, 6.5), pt(5, -4.5)]))
        p.drawLine(pt(-1.3, -1.5), pt(-1.3, 3.5))
        p.drawLine(pt(1.3, -1.5), pt(1.3, 3.5))
    elif kind == "list":
        for y in (-4.5, 0, 4.5):
            p.drawPoint(pt(-5.5, y))
            p.drawLine(pt(-2.5, y), pt(6, y))
    elif kind == "check":
        p.drawRoundedRect(QRectF(-6, -6, 12, 12), 2.5, 2.5)
        p.drawPolyline(QPolygonF([pt(-3, 0), pt(-0.8, 2.4), pt(3.3, -2.4)]))
    elif kind == "clock":
        p.drawEllipse(pt(0, 0), 7, 7)
        p.drawPolyline(QPolygonF([pt(0, -4), pt(0, 0), pt(3, 2)]))
    elif kind == "globe":
        p.drawEllipse(pt(0, 0), 7, 7)
        p.drawEllipse(pt(0, 0), 3, 7)
        p.drawLine(pt(-7, 0), pt(7, 0))
    elif kind == "ruler":
        p.drawRoundedRect(QRectF(-7.5, -3, 15, 6), 1.5, 1.5)
        for x in (-4.5, -1.5, 1.5, 4.5):
            p.drawLine(pt(x, -3), pt(x, -0.5 if x in (-1.5, 4.5) else 0.5))
    elif kind == "weight":
        p.drawEllipse(pt(0, -5), 1.8, 1.8)
        path = QPainterPath(pt(-4, -2.5))
        for x, y in ((4, -2.5), (6.5, 6.5), (-6.5, 6.5), (-4, -2.5)):
            path.lineTo(pt(x, y))
        p.drawPath(path)
    elif kind == "thermo":
        p.drawRoundedRect(QRectF(-2, -7.5, 4, 10), 2, 2)
        p.drawEllipse(pt(0, 4.5), 3.2, 3.2)
    elif kind == "data":
        p.drawEllipse(QRectF(-6, -7, 12, 4))
        p.drawLine(pt(-6, -5), pt(-6, 5))
        p.drawLine(pt(6, -5), pt(6, 5))
        p.drawArc(QRectF(-6, -2, 12, 4), 180 * 16, 180 * 16)
        p.drawArc(QRectF(-6, 3, 12, 4), 180 * 16, 180 * 16)
    elif kind == "cup":
        path = QPainterPath(pt(-5.5, -6))
        for x, y in ((5.5, -6), (4, 7), (-4, 7), (-5.5, -6)):
            path.lineTo(pt(x, y))
        p.drawPath(path)
        p.drawLine(pt(-5, -2), pt(5, -2))
    elif kind == "gauge":
        p.drawArc(QRectF(-7, -5, 14, 14), 0, 180 * 16)
        p.drawLine(pt(-7, 2), pt(7, 2))
        p.drawLine(pt(0, 2), pt(3.5, -2.5))
    elif kind == "money":
        p.drawRoundedRect(QRectF(-7.5, -4.5, 15, 9), 1.5, 1.5)
        p.drawEllipse(pt(0, 0), 2.2, 2.2)
    elif kind == "swap":
        p.drawLine(pt(-2.5, -6), pt(-2.5, 6))
        p.drawPolyline(QPolygonF([pt(-5, -3.5), pt(-2.5, -6), pt(0, -3.5)]))
        p.drawLine(pt(2.5, 6), pt(2.5, -6))
        p.drawPolyline(QPolygonF([pt(0, 3.5), pt(2.5, 6), pt(5, 3.5)]))
    elif kind == "down":
        p.drawLine(pt(0, -6.5), pt(0, 6.5))
        p.drawLine(pt(-5, 1.5), pt(0, 6.5))
        p.drawLine(pt(5, 1.5), pt(0, 6.5))
    elif kind == "external":
        p.drawRoundedRect(QRectF(-6.5, -4.5, 11, 11), 2.5, 2.5)
        p.drawLine(pt(-0.5, 0.5), pt(6.5, -6.5))
        p.drawLine(pt(1.5, -6.5), pt(6.5, -6.5))
        p.drawLine(pt(6.5, -6.5), pt(6.5, -1.5))
    elif kind == "play":
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([pt(-4, -6), pt(6, 0), pt(-4, 6)]))
    elif kind == "brush":
        p.drawEllipse(pt(0, 1), 6.5, 6.5)
        p.drawEllipse(pt(-2.5, -1.5), 1.2, 1.2)
        p.drawEllipse(pt(2.5, -1.5), 1.2, 1.2)
        p.drawEllipse(pt(0, 3.5), 1.2, 1.2)
    elif kind == "screen":
        p.drawRoundedRect(QRectF(-7, -5, 14, 10), 2.5, 2.5)
    elif kind == "msg":
        p.drawRoundedRect(QRectF(-7, -5.5, 14, 11), 3, 3)
        p.drawLine(pt(-3.5, -1.5), pt(3.5, -1.5))
        p.drawLine(pt(-3.5, 1.8), pt(1.5, 1.8))
    elif kind == "bolt":
        p.drawPolygon(QPolygonF([pt(1.5, -7.5), pt(-4.5, 1), pt(-0.5, 1), pt(-1.5, 7.5), pt(4.5, -1), pt(0.5, -1)]))
    elif kind == "folder":
        path = QPainterPath(pt(-7, -5))
        for x, y in ((-2.5, -5), (-1, -3), (7, -3), (7, 6), (-7, 6), (-7, -5)):
            path.lineTo(pt(x, y))
        p.drawPath(path)
    elif kind == "note":
        path = QPainterPath(pt(-6, -6))
        for x, y in ((6, -6), (6, 2), (2, 6), (-6, 6), (-6, -6)):
            path.lineTo(pt(x, y))
        p.drawPath(path)
        p.drawPolyline(QPolygonF([pt(6, 2), pt(2, 2), pt(2, 6)]))
    p.end()
    return QIcon(pm)


def icon_button(kind, tip, slot, checkable=False):
    b = QPushButton()
    b.setObjectName("tool")
    b.setIcon(line_icon(kind))
    b.setIconSize(QSize(16, 16))
    b.setFixedSize(26, 26)
    b.setToolTip(tip)
    b.setCheckable(checkable)
    b.clicked.connect(slot)
    return b


NOTE_COLORS = [("Default", None), ("Red", "#FF453A"), ("Orange", "#FF9F0A"), ("Yellow", "#FFD60A"),
               ("Green", "#30D158"), ("Blue", "#0A84FF"), ("Purple", "#BF5AF2"), ("Gray", "#8E8E93")]


class NotesPage(PageWindow):
    def __init__(self, family, store: NoteStore):
        super().__init__(family)
        self.store = store
        self.note = None
        self.save_timer = QTimer(self, singleShot=True, interval=500, timeout=self.save_note)
        root = QHBoxLayout(self)
        root.setContentsMargins(10, 2, 14, 8)
        root.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(6)
        head = QHBoxLayout()
        head.setContentsMargins(6, 0, 0, 0)
        head.addWidget(label("All notes", "notesHead"), 1)
        head.addWidget(icon_button("search", "Search notes", self.toggle_search))
        head.addWidget(icon_button("plus", "New note", self.new_note))
        left.addLayout(head)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search notes")
        self.search.textChanged.connect(self.refresh)
        self.search.hide()
        left.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("notesList")
        self.list.setIconSize(QSize(16, 16))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.currentItemChanged.connect(lambda it, _: self.open_item(it))
        left.addWidget(self.list, 1)
        side = QWidget()
        side.setLayout(left)
        side.setFixedWidth(220)
        root.addWidget(side)
        root.addWidget(vsep())

        right = QVBoxLayout()
        right.setSpacing(6)
        bar = QHBoxLayout()
        bar.setSpacing(2)
        self.fmt = {}
        for key, text, tip in (("b", "B", "Bold (Ctrl+B)"), ("i", "I", "Italic (Ctrl+I)"),
                               ("u", "U", "Underline (Ctrl+U)"), ("s", "S", "Strikethrough")):
            b = tool(text, tip, lambda _=False, k=key: self.toggle_fmt(k), checkable=True, bold=key == "b")
            f = b.font()
            f.setPixelSize(15)
            f.setItalic(key == "i")
            f.setUnderline(key == "u")
            f.setStrikeOut(key == "s")
            b.setFont(f)
            b.setFixedSize(25, 26)
            self.fmt[key] = b
            bar.addWidget(b)
        bar.addWidget(vsep())
        self.levels = {}
        for size, text, tip in ((20, "H1", "Big heading"), (16, "H2", "Heading"), (0, "T", "Normal text")):
            b = tool(text, tip, lambda _=False, s=size: self.heading(s), checkable=True)
            b.setFixedSize(28 if text != "T" else 25, 26)
            self.levels[size] = b
            bar.addWidget(b)
        bar.addWidget(vsep())
        bar.addWidget(icon_button("list", "Bulleted list", self.bullets))
        bar.addWidget(icon_button("check", "Checklist", self.checklist))
        self.color_btn = QPushButton("●  ▾")
        self.color_btn.setObjectName("tool")
        self.color_btn.setToolTip("Text colour")
        menu = QMenu(self.color_btn)
        menu.setStyleSheet("QMenu { background: #1c1c1e; border: 1px solid #2c2c2e; border-radius: 8px; padding: 4px; }"
                           "QMenu::item { padding: 5px 16px 5px 10px; border-radius: 5px; color: white; }"
                           "QMenu::item:selected { background: #2c2c2e; }")
        for name, col in NOTE_COLORS:
            pm = QPixmap(12, 12)
            pm.fill(Qt.transparent)
            dp = QPainter(pm)
            dp.setRenderHint(QPainter.Antialiasing)
            dp.setPen(Qt.NoPen)
            dp.setBrush(QColor(col or "#FFFFFF"))
            dp.drawEllipse(1, 1, 10, 10)
            dp.end()
            menu.addAction(QIcon(pm), name, lambda c=col: self.set_color(c))
        self.color_btn.setMenu(menu)
        self.color_btn.setStyleSheet("QPushButton::menu-indicator { width: 0; }")
        bar.addWidget(self.color_btn)
        bar.addStretch()
        self.pin_btn = icon_button("pin", "Keep this note at the top", self.toggle_pin, checkable=True)
        bar.addWidget(self.pin_btn)
        bar.addWidget(icon_button("copy", "Copy the note's text", self.copy_note))
        bar.addWidget(icon_button("trash", "Delete this note", self.delete_note))
        self.edited = label("", "dim")
        self.edited.setMinimumWidth(self.edited.fontMetrics().horizontalAdvance("Edited 12:59 PM") + 4)
        bar.addSpacing(4)
        bar.addWidget(self.edited)
        right.addLayout(bar)
        line = QFrame()
        line.setObjectName("vsep")
        line.setFixedHeight(1)
        right.addWidget(line)
        self.title = QLineEdit()
        self.title.setObjectName("bare")
        self.title.setPlaceholderText("Title")
        self.title.textEdited.connect(lambda _: self.save_timer.start())
        right.addWidget(self.title)
        self.body = QTextEdit()
        self.body.setPlaceholderText("Start writing")
        self.body.setAcceptRichText(False)   # pasted text comes in plain; formatting comes from the toolbar
        self.body.textChanged.connect(self.body_changed)
        self.body.cursorPositionChanged.connect(self.sync_buttons)
        self._viewport = self.body.viewport()
        self._viewport.installEventFilter(self)   # clicks on checklist boxes
        self.body.installEventFilter(self)        # Enter on an empty list line ends the list
        right.addWidget(self.body, 1)
        self.words = label("0 words", "dim")
        self.words.setAlignment(Qt.AlignRight)
        right.addWidget(self.words)
        root.addLayout(right, 1)
        self.shown = []
        self.setStyleSheet(self.styleSheet() + """
            QLabel#notesHead { font-size: 14px; }
            QLabel#group { color: #8e8e93; font-size: 11px; font-weight: 600; }
            QListWidget#notesList::item { padding: 7px 8px; margin: 1px 0; border-left: 2px solid transparent;
                                          border-radius: 10px; }
            QListWidget#notesList::item:selected { background: #1c1c1e; border-left: 2px solid white; }
            QListWidget#notesList::item:disabled { color: #8e8e93; padding: 8px 6px 2px 6px; background: transparent; }
            QLineEdit#bare { font-size: 20px; padding: 4px 0 0 0; }
        """)

    # list
    def toggle_search(self):
        self.search.setVisible(not self.search.isVisible())
        if self.search.isVisible():
            self.search.setFocus()
        else:
            self.search.clear()

    @staticmethod
    def group_of(note):
        if note.get("pinned"):
            return "Pinned"
        age = (QDate.currentDate().toJulianDay() -
               QDateTime.fromSecsSinceEpoch(int(note["updated"])).date().toJulianDay())
        return "Today" if age == 0 else "This week" if age < 7 else "This month" if age < 31 else "Earlier"

    def note_label(self, n):
        when = QDateTime.fromSecsSinceEpoch(int(n["updated"])).date().toString("MMM d")
        return (n["title"] or "New note") + "\n" + when

    def refresh(self):
        q = self.search.text().lower()
        self.shown = [n for n in self.store.ordered()
                      if not q or q in n["title"].lower() or q in n.get("text", "").lower()]
        self.list.blockSignals(True)
        self.list.clear()
        group, current = None, None
        for n in self.shown:
            g = self.group_of(n)
            if g != group:
                group = g
                h = QListWidgetItem(g)
                h.setFlags(Qt.NoItemFlags)
                f = h.font()
                f.setPixelSize(11)
                f.setBold(True)
                h.setFont(f)
                self.list.addItem(h)
            it = QListWidgetItem(line_icon("note", "#bbbbbb"), self.note_label(n))
            it.setData(Qt.UserRole, n["id"])
            self.list.addItem(it)
            if n is self.note:
                current = it
        if current is None and self.shown:
            current = next(self.list.item(i) for i in range(self.list.count())
                           if self.list.item(i).data(Qt.UserRole))
        if current is not None:
            self.list.setCurrentItem(current)
        self.list.blockSignals(False)
        target = self.note_by_id(current.data(Qt.UserRole)) if current is not None else None
        if target is not None and target is not self.note:
            self.load(target)
        elif target is None and not q:
            self.load(None)

    def note_by_id(self, nid):
        return next((n for n in self.store.notes if n["id"] == nid), None)

    def open_item(self, it):
        n = self.note_by_id(it.data(Qt.UserRole)) if it is not None else None
        if n is not None and n is not self.note:
            self.save_note()
            self.load(n)

    def load(self, note):
        self.note = note
        for w in (self.title, self.body):
            w.blockSignals(True)
        self.title.setText(note["title"] if note else "")
        self.body.setHtml(note["html"]) if note and note["html"] else self.body.clear()
        for w in (self.title, self.body):
            w.blockSignals(False)
        self.title.setEnabled(bool(note))
        self.body.setEnabled(bool(note))
        self.update_placeholder()
        self.pin_btn.setChecked(bool(note and note.get("pinned")))
        self.update_meta()

    def update_meta(self):
        n = self.note
        self.edited.setText("Edited " + QDateTime.fromSecsSinceEpoch(int(n["updated"])).toString("h:mm AP")
                            if n else "")
        words = len(self.body.toPlainText().split())
        self.words.setText(f"{words} word{'s' if words != 1 else ''}")

    def body_changed(self):
        self.update_placeholder()
        self.update_meta()
        self.save_timer.start()

    def save_note(self):
        n = self.note
        if not n:
            return
        text = self.body.toPlainText()
        title = self.title.text().strip()
        if title == n["title"] and text == n.get("text", "") and (text or not n["html"]):
            return
        n["title"], n["text"], n["updated"] = title, text, time.time()
        n["html"] = self.body.toHtml() if text else ""
        self.store.save()
        self.update_meta()
        cur = self.list.currentItem()
        if cur:  # keep the list label in step without rebuilding it while typing
            cur.setText(self.note_label(n))

    def new_note(self):
        self.save_note()
        self.note = self.store.create()
        self.search.clear()
        self.refresh()
        self.load(self.note)
        self.activateWindow()
        self.title.setFocus()

    def toggle_pin(self):
        if self.note:
            self.note["pinned"] = not self.note.get("pinned")
            self.store.save()
            self.refresh()

    def copy_note(self):
        if self.note:
            QGuiApplication.clipboard().setText((self.title.text() + "\n\n" + self.body.toPlainText()).strip())

    def delete_note(self):
        n = self.note
        if not n:
            return
        has_text = n["title"] or self.body.toPlainText().strip()
        if has_text and QMessageBox.question(self, "Delete note",
                                             f"Delete “{n['title'] or 'New note'}”? This can't be undone.") \
                != QMessageBox.Yes:
            return
        self.store.notes.remove(n)
        self.store.save()
        self.note = None
        self.refresh()

    # formatting
    def toggle_fmt(self, key):
        f = QTextCharFormat()
        on = self.fmt[key].isChecked()
        if key == "b":
            f.setFontWeight(QFont.Bold if on else QFont.Normal)
        elif key == "i":
            f.setFontItalic(on)
        elif key == "u":
            f.setFontUnderline(on)
        else:
            f.setFontStrikeOut(on)
        self.body.mergeCurrentCharFormat(f)
        self.body.setFocus()

    def heading(self, size):
        c = self.body.textCursor()
        c.select(c.SelectionType.BlockUnderCursor)
        f = QTextCharFormat()
        f.setFontPointSize(size or self.body.font().pointSizeF())
        f.setFontWeight(QFont.Bold if size else QFont.Normal)
        c.mergeCharFormat(f)
        self.body.setFocus()

    def bullets(self):
        c = self.body.textCursor()
        bf = c.blockFormat()
        if c.currentList() and bf.marker() != QTextBlockFormat.MarkerType.NoMarker:
            bf.setMarker(QTextBlockFormat.MarkerType.NoMarker)   # checklist line -> plain bullet
            c.setBlockFormat(bf)
        elif c.currentList():
            self.leave_list(c)
        else:
            c.createList(QTextListFormat.ListDisc)
        self.update_placeholder()
        self.body.setFocus()

    @staticmethod
    def leave_list(c):
        bf = c.blockFormat()
        bf.setMarker(QTextBlockFormat.MarkerType.NoMarker)
        c.setBlockFormat(bf)
        c.currentList().remove(c.block())
        bf = c.blockFormat()
        bf.setIndent(0)
        c.setBlockFormat(bf)

    def update_placeholder(self):
        # the grey hint would draw over an empty bullet or checkbox, so hide it while the first line is a list
        empty_list = self.body.document().firstBlock().textList() is not None
        self.body.setPlaceholderText("" if empty_list else "Start writing" if self.note else "Press + to make a note")

    def checklist(self):
        c = self.body.textCursor()
        bf = c.blockFormat()
        if c.currentList() and bf.marker() != QTextBlockFormat.MarkerType.NoMarker:
            self.leave_list(c)
        else:
            if not c.currentList():
                c.createList(QTextListFormat.ListDisc)
            bf = c.blockFormat()
            bf.setMarker(QTextBlockFormat.MarkerType.Unchecked)
            c.setBlockFormat(bf)
        self.update_placeholder()
        self.body.setFocus()

    def eventFilter(self, obj, e):
        if e.type() == QEvent.KeyPress and obj is self.body and e.key() in (Qt.Key_Return, Qt.Key_Enter):
            c = self.body.textCursor()
            if c.currentList() and not c.block().text() and not e.modifiers():
                self.leave_list(c)
                self.update_placeholder()
                return True
        # a click left of a checklist line's text toggles its box
        if e.type() == QEvent.MouseButtonPress and obj is self._viewport:
            c = self.body.cursorForPosition(e.position().toPoint())
            block = c.block()
            bf = block.blockFormat()
            if block.textList() and bf.marker() != QTextBlockFormat.MarkerType.NoMarker:
                start = QTextCursor(block)
                if e.position().x() < self.body.cursorRect(start).left():
                    checked = bf.marker() == QTextBlockFormat.MarkerType.Checked
                    bf.setMarker(QTextBlockFormat.MarkerType.Unchecked if checked
                                 else QTextBlockFormat.MarkerType.Checked)
                    start.setBlockFormat(bf)
                    return True
        return super().eventFilter(obj, e)

    def set_color(self, col):
        f = QTextCharFormat()
        if col:
            f.setForeground(QColor(col))
        else:
            f.clearForeground()
        self.body.mergeCurrentCharFormat(f)
        self.body.setFocus()

    def sync_buttons(self):
        f = self.body.currentCharFormat()
        states = {"b": f.fontWeight() >= QFont.Bold, "i": f.fontItalic(), "u": f.fontUnderline(),
                  "s": f.fontStrikeOut()}
        for k, on in states.items():
            self.fmt[k].setChecked(on)
        size = round(f.fontPointSize())
        level = size if size in (20, 16) else 0
        for k, b in self.levels.items():
            b.setChecked(k == level)
        col = f.foreground().color() if f.hasProperty(QTextCharFormat.ForegroundBrush) else QColor("white")
        self.color_btn.setStyleSheet(f"QPushButton {{ color: {col.name()}; }} QPushButton::menu-indicator {{ width: 0; }}")

    def hideEvent(self, e):
        self.save_note()
        super().hideEvent(e)


class LinksPage(PageWindow):
    def __init__(self, family, store: LinkStore, clips: ClipStore):
        super().__init__(family)
        self.store, self.clips = store, clips
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 2, 12, 8)
        root.setSpacing(10)

        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 10, 14, 10)
        row = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("Search the web, or type an address")
        self.query.returnPressed.connect(self.search)
        row.addWidget(self.query, 1)
        go = QPushButton("Search ↗")
        go.setObjectName("accent")
        go.clicked.connect(self.search)
        row.addWidget(go)
        lay.addLayout(row)
        chips = QHBoxLayout()
        chips.setSpacing(4)
        group = QButtonGroup(self)
        for name, _ in ENGINES:
            b = QPushButton(name)
            b.setObjectName("chip")
            b.setCheckable(True)
            b.setChecked(name == self.store.engine)
            b.clicked.connect(lambda _=False, n=name: self.set_engine(n))
            group.addButton(b)
            chips.addWidget(b)
        chips.addStretch()
        lay.addLayout(chips)
        root.addWidget(card)

        card2 = QFrame()
        card2.setObjectName("card")
        lay2 = QVBoxLayout(card2)
        lay2.setContentsMargins(14, 10, 14, 8)
        head = QHBoxLayout()
        self.count = label("Saved links", "head")
        head.addWidget(self.count, 1)
        add = QPushButton("+ Add link")
        add.setObjectName("accent")
        add.clicked.connect(self.toggle_add)
        head.addWidget(add)
        lay2.addLayout(head)
        self.add_row = QWidget()
        ar = QHBoxLayout(self.add_row)
        ar.setContentsMargins(0, 0, 0, 0)
        self.new_url = QLineEdit()
        self.new_url.setPlaceholderText("https://…")
        self.new_name = QLineEdit()
        self.new_name.setPlaceholderText("Name (optional)")
        save = QPushButton("Save")
        save.clicked.connect(self.add_link)
        self.new_url.returnPressed.connect(self.add_link)
        self.new_name.returnPressed.connect(self.add_link)
        ar.addWidget(self.new_url, 3)
        ar.addWidget(self.new_name, 2)
        ar.addWidget(save)
        self.add_row.hide()
        lay2.addWidget(self.add_row)
        self.list = QListWidget()
        self.list.itemClicked.connect(self.open_item)
        lay2.addWidget(self.list, 1)
        self.empty = label("No saved links yet. Links you copy appear here.", "dim")
        self.empty.setAlignment(Qt.AlignCenter)
        lay2.addWidget(self.empty, 1)
        root.addWidget(card2, 1)

    def set_engine(self, name):
        self.store.engine = name
        self.store.save()

    def search(self):
        q = self.query.text().strip()
        if not q:
            return
        if " " not in q and ("." in q or q.startswith("localhost")) and not q.endswith("."):
            open_url(q)
        else:
            base = dict(ENGINES).get(self.store.engine, ENGINES[0][1])
            open_url(base + quote_plus(q))
        self.query.clear()
        self.close_panel.emit()

    def toggle_add(self):
        self.add_row.setVisible(not self.add_row.isVisible())
        if self.add_row.isVisible():
            self.activateWindow()
            self.new_url.setFocus()

    def add_link(self, url=None, name=None):
        url = (url or self.new_url.text()).strip()
        if not url:
            return
        if not any(s["url"] == url for s in self.store.saved):
            self.store.saved.insert(0, {"url": url, "title": (name or self.new_name.text()).strip()})
            self.store.save()
        self.new_url.clear()
        self.new_name.clear()
        self.add_row.hide()
        self.refresh()

    def remove_link(self, url):
        self.store.saved = [s for s in self.store.saved if s["url"] != url]
        self.store.save()
        self.refresh()

    def refresh(self):
        self.list.clear()
        saved = {s["url"] for s in self.store.saved}
        rows = [(s["url"], s["title"], True) for s in self.store.saved]
        rows += [(i["text"], "", False) for i in self.clips.items if i["kind"] == "link" and i["text"] not in saved][:20]
        self.count.setText(f"Saved links  ·  {len(self.store.saved)}")
        for url, title, is_saved in rows:
            it = QListWidgetItem()
            it.setData(Qt.UserRole, url)
            w = QWidget()
            w.setStyleSheet("background: transparent;")
            h = QHBoxLayout(w)
            h.setContentsMargins(4, 2, 4, 2)
            text = QLabel(f"<b>{_esc(title)}</b>&nbsp;&nbsp;<span style='color:#8e8e93'>{_esc(url)}</span>"
                          if title else f"{_esc(url)}" + ("" if is_saved else
                                                            "&nbsp;&nbsp;<span style='color:#8e8e93'>copied</span>"))
            text.setTextFormat(Qt.RichText)
            h.addWidget(text, 1)
            btn = tool("×" if is_saved else "Save", "Remove" if is_saved else "Save this link",
                       (lambda _=False, u=url: self.remove_link(u)) if is_saved
                       else (lambda _=False, u=url: self.add_link(u, "")))
            h.addWidget(btn)
            it.setSizeHint(QSize(10, 32))
            self.list.addItem(it)
            self.list.setItemWidget(it, w)
        self.list.setVisible(bool(rows))
        self.empty.setVisible(not rows)

    def open_item(self, it):
        open_url(it.data(Qt.UserRole))
        self.close_panel.emit()


def _esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --------------------------------------------------------------------------- #
# Clock: big local clock (digital or analog) + world clocks
# --------------------------------------------------------------------------- #


def city_zones():
    """'New York' -> b'America/New_York' for every zone Windows knows."""
    out = {}
    for z in QTimeZone.availableTimeZoneIds():
        zid = bytes(z).decode()
        if "/" in zid and not zid.startswith(("Etc/", "SystemV/")):
            out.setdefault(zid.rsplit("/", 1)[1].replace("_", " "), zid)
    return out


def offset_text(seconds):
    sign = "+" if seconds >= 0 else "−"
    h, m = divmod(abs(seconds) // 60, 60)
    return f"{sign}{h}h" + (f" {m}m" if m else "") if seconds else "same time"


def abbr(tz, when):
    """Zone abbreviation like 'IST · ' (Windows sometimes gives junk for these; then leave it out)."""
    a = tz.abbreviation(when).strip()
    return f"{a} · " if a and a.isascii() and len(a) <= 6 else ""


class AnalogClock(QWidget):
    def __init__(self):
        super().__init__()
        self.seconds = True
        self.setMinimumSize(110, 110)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        side = min(self.width(), self.height()) - 6
        p.translate(self.width() / 2, self.height() / 2)
        r = side / 2
        p.setPen(QPen(QColor(255, 255, 255, 40), 2))
        p.drawEllipse(QPointF(0, 0), r, r)
        for k in range(12):
            p.save()
            p.rotate(k * 30)
            p.setPen(QPen(QColor(255, 255, 255, 200 if k % 3 == 0 else 90), 2.2 if k % 3 == 0 else 1.4, Qt.SolidLine,
                          Qt.RoundCap))
            p.drawLine(QPointF(0, -r + 5), QPointF(0, -r + (12 if k % 3 == 0 else 9)))
            p.restore()
        t = QDateTime.currentDateTime().time()
        hands = [((t.hour() % 12 + t.minute() / 60) * 30, r * 0.5, 4, QColor(255, 255, 255)),
                 ((t.minute() + t.second() / 60) * 6, r * 0.75, 3, QColor(255, 255, 255))]
        if self.seconds:
            hands.append((t.second() * 6, r * 0.82, 1.4, QColor(255, 159, 10)))
        for angle, length, width, color in hands:
            p.save()
            p.rotate(angle)
            p.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(0, 6), QPointF(0, -length))
            p.restore()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 159, 10))
        p.drawEllipse(QPointF(0, 0), 3, 3)


def switch_button(text, checked, slot):
    b = QPushButton(text)
    b.setObjectName("chip")
    b.setCheckable(True)
    b.setChecked(checked)
    b.toggled.connect(slot)
    return b


class Toggle(QPushButton):
    """Small on/off switch for the pages (painted, follows the accent colour)."""

    def __init__(self, checked, slot):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(36, 22)
        self.setCursor(Qt.PointingHandCursor)
        self.toggled.connect(slot)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on = self.isChecked()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(ACCENT) if on else QColor(72, 72, 76))
        p.drawRoundedRect(QRectF(0, 2, 36, 18), 9, 9)
        p.setBrush(QColor(255, 255, 255))
        p.drawEllipse(QRectF(20 if on else 2, 4, 14, 14))


def segmented(options, current, on_change):
    """Row of exclusive buttons in a rounded track; the chosen one gets an accent outline."""
    box = QFrame()
    box.setObjectName("seg")
    h = QHBoxLayout(box)
    h.setContentsMargins(2, 2, 2, 2)
    h.setSpacing(2)
    group = QButtonGroup(box)
    for key, text in options:
        b = QPushButton(text)
        b.setObjectName("segbtn")
        b.setCheckable(True)
        b.setChecked(key == current)
        b.clicked.connect(lambda _=False, k=key: on_change(k))
        group.addButton(b)
        h.addWidget(b)
    return box


SEG_CSS = """
QFrame#seg { background: #1c1c1e; border-radius: 10px; }
QPushButton#segbtn { background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 3px 12px;
                     color: #c7c7cc; }
QPushButton#segbtn:checked { background: #14233a; border: 1px solid #0A84FF; color: white; font-weight: 600; }
"""
DATE_STYLES = {"full": "dddd, dd MMMM yyyy", "short": "ddd, d MMM", "compact": "dd/MM/yy"}


class ClockPage(PageWindow):
    DEFAULT_CITIES = ["America/New_York", "Europe/London", "Asia/Tokyo"]

    def __init__(self, family, settings, save):
        super().__init__(family)
        self.settings, self.save = settings, save
        self.cfg = settings.setdefault("clock", {"analog": False, "seconds": False, "h24": None,
                                                 "cities": self.DEFAULT_CITIES})
        self.cfg.setdefault("cities", list(self.DEFAULT_CITIES))
        self.zones = city_zones()
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 2, 12, 8)
        root.setSpacing(10)

        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 10, 16, 12)
        lay.setSpacing(4)
        top = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(line_icon("clock", "#c7c7cc", 14).pixmap(14, 14))
        top.addWidget(icon)
        top.addWidget(label("Clock", "cardHead"))
        top.addStretch()
        top.addWidget(label("This view only", "dim"))
        top.addWidget(segmented([("digital", "Digital"), ("analog", "Analog")],
                                "analog" if self.cfg.get("analog") else "digital",
                                lambda k: self.set_analog(k == "analog")))
        lay.addLayout(top)
        body = QHBoxLayout()
        self.analog = AnalogClock()
        self.analog.setFixedSize(76, 76)
        body.addWidget(self.analog)
        info = QVBoxLayout()
        info.setSpacing(1)
        self.big = QLabel()
        self.big.setObjectName("clockbig")
        self.date = label("")
        self.zone = label("", "dim")
        info.addWidget(self.big)
        info.addWidget(self.date)
        info.addWidget(self.zone)
        body.addLayout(info, 1)
        lay.addLayout(body)
        line = QFrame()
        line.setObjectName("vsep")
        line.setFixedHeight(1)
        lay.addSpacing(4)
        lay.addWidget(line)
        lay.addSpacing(2)

        from PySide6.QtWidgets import QGridLayout
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        grid.addWidget(label("Time format"), 0, 0)
        self.fmt_label = label("")
        grid.addWidget(self.fmt_label, 0, 2, Qt.AlignRight)
        change = QPushButton("Change")
        change.setObjectName("tool")
        change.clicked.connect(self.cycle_format)
        grid.addWidget(change, 0, 3, Qt.AlignRight)
        grid.addWidget(label("Show seconds"), 1, 0)
        grid.addWidget(Toggle(bool(self.cfg.get("seconds")), lambda on: self.set_opt("seconds", on)), 1, 1,
                       Qt.AlignRight)
        grid.addWidget(label("Show date"), 1, 2, Qt.AlignRight)
        grid.addWidget(Toggle(self.cfg.get("show_date", True), lambda on: self.set_opt("show_date", on)), 1, 3,
                       Qt.AlignRight)
        grid.addWidget(label("Date style"), 2, 0)
        grid.addWidget(segmented([("full", "Full"), ("short", "Short"), ("compact", "Compact")],
                                 self.cfg.get("date_style", "full"), lambda k: self.set_opt("date_style", k)),
                       2, 1, 1, 3, Qt.AlignRight)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        lay.addLayout(grid)
        lay.addStretch()
        root.addWidget(card, 3)

        card2 = QFrame()
        card2.setObjectName("card")
        lay2 = QVBoxLayout(card2)
        lay2.setContentsMargins(14, 10, 14, 8)
        head = QHBoxLayout()
        globe = QLabel()
        globe.setPixmap(line_icon("globe", "#c7c7cc", 14).pixmap(14, 14))
        head.addWidget(globe)
        head.addWidget(label("World clocks", "cardHead"), 1)
        add = QPushButton("+ Add city")
        add.setObjectName("tool")
        add.clicked.connect(self.toggle_add)
        head.addWidget(add)
        lay2.addLayout(head)
        self.city = QLineEdit()
        self.city.setPlaceholderText("Type a city, e.g. Dubai")
        comp = QCompleter(sorted(self.zones), self)
        comp.setCaseSensitivity(Qt.CaseInsensitive)
        comp.setFilterMode(Qt.MatchContains)
        comp.popup().setStyleSheet("background: #1c1c1e; color: white; border: none;")
        comp.activated.connect(self.add_city)
        self.city.setCompleter(comp)
        self.city.returnPressed.connect(lambda: self.add_city(self.city.text()))
        self.city.hide()
        lay2.addWidget(self.city)
        self.list = QListWidget()
        self.list.setObjectName("world")
        self.list.setSelectionMode(QListWidget.NoSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.city_menu)
        lay2.addWidget(self.list, 1)
        root.addWidget(card2, 2)

        self.timer = QTimer(self, interval=1000, timeout=self.tick)
        self.setStyleSheet(self.styleSheet() + SEG_CSS + """
            QLabel#cardHead { font-weight: 600; color: #e5e5ea; }
            QLabel#clockbig { font-size: 30px; font-weight: 700; }
            QLabel#cityName { font-weight: 600; }
            QLabel#cityclock { font-size: 14px; font-weight: 600; }
            QListWidget#world::item { border-bottom: 1px solid #1f1f22; border-radius: 0; padding: 0; margin: 0; }
            QListWidget#world::item:hover { background: transparent; }
        """)
        self.set_analog(self.cfg.get("analog", False), save=False)

    def set_analog(self, on, save=True):
        self.cfg["analog"] = on
        self.analog.setVisible(on)
        if save:
            self.save(self.settings)

    def set_opt(self, key, value):
        self.cfg[key] = value
        self.save(self.settings)
        self.tick()

    def cycle_format(self):
        # Windows default -> 12-hour -> 24-hour -> Windows default
        self.cfg["h24"] = {None: False, False: True}.get(self.cfg.get("h24"))
        self.save(self.settings)
        self.tick()

    def windows_h24(self):
        return "AP" not in QLocale.system().timeFormat(QLocale.ShortFormat).upper()

    def city_menu(self, pos):
        it = self.list.itemAt(pos)
        zid = it.data(Qt.UserRole) if it else None
        if not zid or zid == "local":
            return
        menu = QMenu(self)
        menu.setStyleSheet("QMenu { background: #1c1c1e; border: 1px solid #2c2c2e; border-radius: 8px; padding: 4px; }"
                           "QMenu::item { padding: 5px 16px 5px 12px; border-radius: 5px; color: white; }"
                           "QMenu::item:selected { background: #2c2c2e; }")
        menu.addAction("Remove", lambda: self.remove_city(zid))
        menu.exec(self.list.mapToGlobal(pos))

    def toggle_add(self):
        self.city.setVisible(not self.city.isVisible())
        if self.city.isVisible():
            self.activateWindow()
            self.city.setFocus()

    def add_city(self, name):
        zid = self.zones.get(name.strip()) or next((z for n, z in self.zones.items()
                                                    if n.lower() == name.strip().lower()), None)
        if zid and zid not in self.cfg["cities"]:
            self.cfg["cities"].append(zid)
            self.save(self.settings)
        self.city.clear()
        self.city.hide()
        self.refresh()

    def remove_city(self, zid):
        self.cfg["cities"] = [c for c in self.cfg["cities"] if c != zid]
        self.save(self.settings)
        self.refresh()

    def time_format(self):
        h24 = self.cfg.get("h24")
        if h24 is None:
            h24 = self.windows_h24()
        fmt = ("HH:mm" if h24 else "h:mm") + (":ss" if self.cfg.get("seconds") else "")
        return fmt + ("" if h24 else " AP")

    def refresh(self):
        self.list.clear()
        self.rows = []
        here = QDateTime.currentDateTime()
        for zid in ["local"] + self.cfg["cities"]:
            tz = QTimeZone.systemTimeZone() if zid == "local" else QTimeZone(zid.encode())
            if not tz.isValid():
                continue
            it = QListWidgetItem()
            it.setData(Qt.UserRole, zid)
            w = QWidget()
            w.setStyleSheet("background: transparent;")
            if zid != "local":
                w.setToolTip("Right-click to remove")
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 2, 2, 2)
            name = "Local" if zid == "local" else zid.rsplit("/", 1)[1].replace("_", " ")
            diff = tz.offsetFromUtc(here) - QTimeZone.systemTimeZone().offsetFromUtc(here)
            text = QVBoxLayout()
            text.setSpacing(0)
            text.addWidget(label(name, "cityName"))
            sub = abbr(tz, here) + ("" if zid == "local" else offset_text(diff))
            text.addWidget(label(sub.rstrip(" ·"), "dim"))
            t = QLabel()
            t.setObjectName("cityclock")
            h.addLayout(text, 1)
            h.addWidget(t)
            it.setSizeHint(QSize(10, 40))
            self.list.addItem(it)
            self.list.setItemWidget(it, w)
            self.rows.append((tz, t))
        self.analog.seconds = self.cfg["seconds"]
        self.tick()

    def tick(self):
        now = QDateTime.currentDateTime()
        fmt = self.time_format()
        self.big.setText(now.toString(fmt))
        self.date.setText(now.toString(DATE_STYLES.get(self.cfg.get("date_style"), DATE_STYLES["full"])))
        self.date.setVisible(self.cfg.get("show_date", True))
        tz = QTimeZone.systemTimeZone()
        off = tz.offsetFromUtc(now)
        hh, mm = divmod(abs(off) // 60, 60)
        name = abbr(tz, now).rstrip(" ·")
        self.zone.setText(f"{name + ' ' if name else ''}(UTC{'+' if off >= 0 else '−'}{hh:02d}:{mm:02d})")
        h24 = self.cfg.get("h24")
        self.fmt_label.setText(("24-hour" if self.windows_h24() else "12-hour") + " (Windows)" if h24 is None
                               else "24-hour" if h24 else "12-hour")
        for ztz, lb in getattr(self, "rows", []):
            lb.setText(now.toTimeZone(ztz).toString(fmt.replace(":ss", "")))
        self.analog.update()

    def showEvent(self, e):
        self.timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)


# --------------------------------------------------------------------------- #
# Units converter (currency rates from open.er-api.com, no key, cached for 12 h)
# --------------------------------------------------------------------------- #
UNITS = {
    "Length": [("Meters", "m", 1), ("Kilometers", "km", 1000), ("Centimeters", "cm", .01), ("Millimeters", "mm", .001),
               ("Miles", "mi", 1609.344), ("Yards", "yd", .9144), ("Feet", "ft", .3048), ("Inches", "in", .0254),
               ("Nautical miles", "nmi", 1852)],
    "Mass": [("Kilograms", "kg", 1), ("Grams", "g", .001), ("Milligrams", "mg", 1e-6), ("Tonnes", "t", 1000),
             ("Pounds", "lb", .45359237), ("Ounces", "oz", .028349523125), ("Stone", "st", 6.35029318)],
    "Temperature": [("Celsius", "°C", None), ("Fahrenheit", "°F", None), ("Kelvin", "K", None)],
    "Data": [("Bytes", "B", 1), ("Kilobytes", "KB", 1e3), ("Megabytes", "MB", 1e6), ("Gigabytes", "GB", 1e9),
             ("Terabytes", "TB", 1e12), ("Bits", "bit", .125), ("Kibibytes", "KiB", 1024), ("Mebibytes", "MiB", 1024 ** 2),
             ("Gibibytes", "GiB", 1024 ** 3)],
    "Volume": [("Liters", "L", 1), ("Milliliters", "mL", .001), ("Cubic meters", "m³", 1000),
               ("US gallons", "gal", 3.785411784), ("US cups", "cup", .2365882365), ("US fluid ounces", "fl oz", .0295735296),
               ("Tablespoons", "tbsp", .0147867648), ("Teaspoons", "tsp", .00492892159)],
    "Speed": [("Kilometers/hour", "km/h", 1 / 3.6), ("Meters/second", "m/s", 1), ("Miles/hour", "mph", .44704),
              ("Knots", "kn", .514444), ("Feet/second", "ft/s", .3048)],
    "Time": [("Seconds", "s", 1), ("Minutes", "min", 60), ("Hours", "h", 3600), ("Days", "d", 86400),
             ("Weeks", "wk", 604800), ("Milliseconds", "ms", .001), ("Years", "yr", 31557600)],
    "Currency": [],   # filled from the rates
}
DEFAULT_PAIR = {"Length": (0, 6), "Mass": (0, 4), "Temperature": (0, 1), "Data": (3, 2), "Volume": (0, 3),
                "Speed": (0, 2), "Time": (2, 1)}
COMMON_CURRENCIES = ["USD", "EUR", "GBP", "INR", "JPY", "CNY", "AUD", "CAD", "CHF", "SGD", "AED", "HKD", "NZD", "SEK",
                     "KRW", "BRL", "ZAR", "RUB", "MXN", "THB", "IDR", "MYR", "PHP", "SAR", "TRY", "PKR", "BDT", "NPR",
                     "LKR"]


def to_base(cat, unit, v):
    if cat == "Temperature":
        return {"°C": v, "°F": (v - 32) * 5 / 9, "K": v - 273.15}[unit]
    return v * unit_factor(cat, unit)


def from_base(cat, unit, v):
    if cat == "Temperature":
        return {"°C": v, "°F": v * 9 / 5 + 32, "K": v + 273.15}[unit]
    return v / unit_factor(cat, unit)


def unit_factor(cat, unit):
    return next(f for _, sym, f in UNITS[cat] if sym == unit)


def convert(cat, a, b, v):
    return from_base(cat, b, to_base(cat, a, v))


def fmt_num(v):
    a = abs(v)
    if a == 0:
        return "0"
    if 1e6 <= a < 1e15:
        return f"{v:,.0f}"
    if 1e-6 <= a < 1e6:
        s = f"{v:.6g}"
        return s if "e" not in s else f"{v:.2f}"
    return f"{v:.4e}"


RATE_SOURCES = [  # (url, source name); the first that answers wins
    ("https://api.frankfurter.dev/v1/latest?base=USD", "European Central Bank"),
    ("https://open.er-api.com/v6/latest/USD", "open.er-api.com"),
]


UNIT_ICONS = {"Length": "ruler", "Mass": "weight", "Temperature": "thermo", "Data": "data", "Volume": "cup",
              "Speed": "gauge", "Time": "clock", "Currency": "money"}


class UnitsPage(PageWindow):
    def __init__(self, family, folder):
        super().__init__(family)
        self.rates_path = os.path.join(folder, "currency.json")
        self.rates = load_json(self.rates_path, {})
        self.fetching = False
        self.cat = None
        self.recent = []
        root = QHBoxLayout(self)
        root.setContentsMargins(6, 2, 14, 8)
        root.setSpacing(14)
        self.cats = QListWidget()
        self.cats.setObjectName("cats")
        self.cats.setFixedWidth(176)
        self.cats.setIconSize(QSize(16, 16))
        for cat in UNITS:
            self.cats.addItem(QListWidgetItem(line_icon(UNIT_ICONS[cat], "#e5e5ea", 16), cat))
        self.cats.currentTextChanged.connect(self.set_cat)
        root.addWidget(self.cats)
        root.addWidget(vsep())

        right = QVBoxLayout()
        right.setSpacing(2)
        right.addWidget(label("From", "dim"))
        row = QHBoxLayout()
        self.value = QLineEdit("1")
        self.value.setObjectName("big")
        self.value.textChanged.connect(self.update_result)
        self.from_unit = QComboBox()
        self.from_unit.currentIndexChanged.connect(self.update_result)
        row.addWidget(self.value, 1)
        row.addWidget(self.from_unit)
        right.addLayout(row)
        mid = QHBoxLayout()
        mid.setSpacing(0)
        for stretch in (1, 0, 6):
            if stretch:
                line = QFrame()
                line.setObjectName("vsep")
                line.setFixedHeight(1)
                mid.addWidget(line, stretch)
            else:
                swap = QPushButton()
                swap.setObjectName("swap")
                swap.setIcon(line_icon("swap", "#ffffff", 14))
                swap.setFixedSize(28, 28)
                swap.setToolTip("Swap units")
                swap.clicked.connect(self.swap)
                mid.addWidget(swap)
        right.addLayout(mid)
        right.addWidget(label("To", "dim"))
        row2 = QHBoxLayout()
        self.result = QLabel("")
        self.result.setObjectName("result")
        self.result.setTextInteractionFlags(Qt.TextSelectableByMouse)
        copy = QPushButton()
        copy.setObjectName("tool")
        copy.setIcon(line_icon("copy", "#8e8e93", 14))
        copy.setToolTip("Copy the result")
        copy.clicked.connect(self.copy)
        self.to_unit = QComboBox()
        self.to_unit.currentIndexChanged.connect(self.update_result)
        row2.addWidget(self.result)
        row2.addWidget(copy)
        row2.addStretch(1)
        row2.addWidget(self.to_unit)
        right.addLayout(row2)
        self.others = QVBoxLayout()
        self.others.setSpacing(0)
        right.addLayout(self.others)
        right.addStretch()
        self.foot = label("", "dim")
        right.addWidget(self.foot)
        root.addLayout(right, 1)
        self.setStyleSheet(self.styleSheet() + """
            QListWidget#cats::item { padding: 4px 8px; margin: 0; color: #d1d1d6; }
            QListWidget#cats::item:selected { background: #161618; color: white; }
            QLineEdit#big { background: transparent; font-size: 28px; font-weight: 700; padding: 0; }
            QLabel#result { font-size: 28px; font-weight: 700; }
            QLabel#unitSym { color: #8e8e93; }
            QFrame#otherRow { border-top: 1px solid #1f1f22; }
            QPushButton#swap { background: #1c1c1e; border-radius: 14px; padding: 0; }
            QPushButton#swap:hover { background: #2c2c2e; }
            QComboBox { background: transparent; border: none; padding: 2px 4px; font-size: 14px; }
            QComboBox:hover { background: #161618; border-radius: 7px; }
            QComboBox QAbstractItemView { background: #1c1c1e; color: white; selection-background-color: #0A84FF;
                                          min-width: 180px; }
            QComboBox::drop-down { border: none; width: 16px; }
            QComboBox::down-arrow { image: url(%s); width: 10px; height: 10px; }
        """ % self.chevron(folder))
        self.cats.setCurrentRow(0)

    def set_cat(self, cat):
        self.cat = cat
        units = self.currency_units() if cat == "Currency" else UNITS[cat]
        for combo in (self.from_unit, self.to_unit):
            combo.blockSignals(True)
            combo.clear()
            for name, sym, _ in units:
                combo.addItem(f"{name}  {sym}" if name != sym else sym, sym)
            combo.blockSignals(False)
        if cat == "Currency":
            if not self.rates.get("rates") or time.time() - self.rates.get("t", 0) > 12 * 3600:
                self.fetch_rates()
            local = QLocale.system().currencySymbol(QLocale.CurrencyIsoCode) or "EUR"
            a, b = 0, max(0, self.to_unit.findData(local if local != "USD" else "EUR"))
        else:
            a, b = DEFAULT_PAIR.get(cat, (0, 1))
        self.from_unit.setCurrentIndex(a)
        self.to_unit.setCurrentIndex(b)
        self.update_result()

    def currency_units(self):
        rates = self.rates.get("rates") or {}
        codes = [c for c in COMMON_CURRENCIES if c in rates] + sorted(c for c in rates if c not in COMMON_CURRENCIES)
        UNITS["Currency"] = [(c, c, 1 / rates[c]) for c in codes]   # factor = USD per unit
        return UNITS["Currency"]

    def fetch_rates(self, source=0):
        if self.fetching and source == 0:
            return
        self.fetching = True
        self.foot.setText("Getting today's exchange rates…")
        url, name = RATE_SOURCES[source]
        fetch_json(url, lambda data: self.got_rates(data, source, name))

    def got_rates(self, data, source, name):
        rates = dict((data or {}).get("rates") or {})
        if not rates and source + 1 < len(RATE_SOURCES):
            self.fetch_rates(source + 1)
            return
        self.fetching = False
        if rates:
            rates["USD"] = 1.0
            day = data.get("date") or data.get("time_last_update_utc", "")[5:16]
            self.rates = {"rates": rates, "date": day, "source": name, "t": time.time()}
            save_json(self.rates_path, self.rates)
        if self.cat == "Currency":
            self.set_cat("Currency")

    def update_result(self):
        cat = self.cat
        a, b = self.from_unit.currentData(), self.to_unit.currentData()
        try:
            v = float(self.value.text().replace(",", "").strip() or "0")
        except ValueError:
            self.result.setText("—")
            return
        if not a or not b:
            self.result.setText("—")
            self.set_others([])
            self.foot.setText("Exchange rates need an internet connection" if cat == "Currency" else "")
            return
        self.result.setText(fmt_num(convert(cat, a, b, v)))
        units = UNITS[cat]
        rest = [(n, s) for n, s, _ in units if s not in (a, b)][:3]
        self.set_others([(n, fmt_num(convert(cat, a, s, v)), s) for n, s in rest])
        if cat == "Currency":
            day = self.rates.get("date", "")
            self.foot.setText(f"Rates from {day} · {self.rates.get('source', '')}" if day else "")
        else:
            self.foot.setText("Recent    " + "   ·   ".join(self.recent) if self.recent else "")
        line = f"{fmt_num(v)} {a} → {fmt_num(convert(cat, a, b, v))} {b}"
        if v and a != b and (not self.recent or self.recent[0] != line):
            if self.recent and self.recent[0].split(" → ")[0].split(" ")[-1] == a:
                self.recent[0] = line     # still typing the same conversion
            else:
                self.recent.insert(0, line)
            self.recent = self.recent[:3]

    @staticmethod
    def chevron(folder):
        """Stylesheets need a file for the drop-down arrow, so draw one into Islet's data folder."""
        path = os.path.join(folder, "chevron.png")
        if not os.path.exists(path):
            os.makedirs(folder, exist_ok=True)
            pm = QPixmap(20, 20)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(142, 142, 147), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolyline(QPolygonF([QPointF(5, 8), QPointF(10, 13), QPointF(15, 8)]))
            p.end()
            pm.save(path, "PNG")
        return path.replace("\\", "/")

    def set_others(self, rows):
        """Three more conversions under the result, one per line with a divider."""
        while self.others.count():
            w = self.others.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        for name, value, sym in rows:
            row = QFrame()
            row.setObjectName("otherRow")
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 4, 0, 4)
            h.addWidget(label(name), 1)
            h.addWidget(label(value))
            h.addWidget(label(sym, "unitSym"))
            self.others.addWidget(row)

    def swap(self):
        a, b = self.from_unit.currentIndex(), self.to_unit.currentIndex()
        self.from_unit.setCurrentIndex(b)
        self.to_unit.setCurrentIndex(a)

    def copy(self):
        QGuiApplication.clipboard().setText(self.result.text().replace(",", ""))


# --------------------------------------------------------------------------- #
# Network helper: Qt networking uses Windows' certificate handling, which works on PCs
# where Python's own certificate check fails ("certificate has expired").
# --------------------------------------------------------------------------- #
_NAM = None


def fetch_json(url, callback):
    """GET url and call callback(dict) or callback(None) on the GUI thread."""
    global _NAM
    from PySide6.QtCore import QUrl
    from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
    if _NAM is None:
        _NAM = QNetworkAccessManager()
    req = QNetworkRequest(QUrl(url))
    req.setRawHeader(b"User-Agent", b"Islet")
    req.setTransferTimeout(15000)
    reply = _NAM.get(req)

    def done():
        data = None
        if reply.error() == QNetworkReply.NoError:
            try:
                data = json.loads(bytes(reply.readAll()))
            except ValueError:
                data = None
        reply.deleteLater()
        callback(data)
    reply.finished.connect(done)


# --------------------------------------------------------------------------- #
# Weather (Open-Meteo: free, no key)
# --------------------------------------------------------------------------- #


def wmo(code):
    """Weather code -> (description, icon kind)."""
    code = int(code or 0)
    table = [((0,), "Clear sky", "clear"), ((1,), "Mainly clear", "clear"), ((2,), "Partly cloudy", "partly"),
             ((3,), "Overcast", "cloud"), ((45, 48), "Fog", "fog"), (range(51, 58), "Drizzle", "rain"),
             (range(61, 68), "Rain", "rain"), (range(71, 78), "Snow", "snow"), (range(80, 83), "Showers", "rain"),
             ((85, 86), "Snow showers", "snow"), (range(95, 100), "Thunderstorm", "storm")]
    for codes, text, kind in table:
        if code in codes:
            return text, kind
    return "Unknown", "cloud"


def draw_weather_icon(p, kind, cx, cy, s, day=True, color=QColor(255, 255, 255)):
    """Line-style weather icon centred on (cx, cy), about s pixels wide."""
    p.save()
    p.translate(cx, cy)
    k = s / 24.0
    p.scale(k, k)
    pen = QPen(color, 1.7 / max(k, 0.6) * 1.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    def sun(x, y, r):
        p.drawEllipse(QPointF(x, y), r, r)
        import math
        for i in range(8):
            a = i * math.pi / 4
            p.drawLine(QPointF(x + (r + 2.5) * math.cos(a), y + (r + 2.5) * math.sin(a)),
                       QPointF(x + (r + 5) * math.cos(a), y + (r + 5) * math.sin(a)))

    def moon(x, y, r):
        path = QPainterPath()
        path.addEllipse(QPointF(x, y), r, r)
        cut = QPainterPath()
        cut.addEllipse(QPointF(x + r * 0.55, y - r * 0.45), r * 0.85, r * 0.85)
        p.drawPath(path.subtracted(cut))

    def cloud(dx=0.0, dy=0.0):
        path = QPainterPath()
        for x, y, r in ((-5, 2, 5), (1, -2, 6.5), (6.5, 2.5, 4.5)):
            c = QPainterPath()
            c.addEllipse(QPointF(x + dx, y + dy), r, r)
            path = path.united(c)
        base = QPainterPath()
        base.addRoundedRect(QRectF(-10 + dx, 1 + dy, 21, 6), 3, 3)
        path = path.united(base)
        p.setBrush(QColor(0, 0, 0))
        p.drawPath(path)
        p.setBrush(Qt.NoBrush)

    if kind == "clear":
        sun(0, 0, 5.5) if day else moon(0, 0, 7)
    elif kind == "partly":
        sun(-4, -4, 4) if day else moon(-4, -5, 5)
        cloud(2, 3)
    elif kind == "fog":
        for y, w in ((-5, 18), (0, 22), (5, 16)):
            p.drawLine(QPointF(-w / 2, y), QPointF(w / 2, y))
    else:
        cloud(0, -3)
        if kind == "rain":
            for x in (-5, 0, 5):
                p.drawLine(QPointF(x, 7), QPointF(x - 2, 11))
        elif kind == "snow":
            p.setBrush(color)
            for x in (-5, 0, 5):
                p.drawEllipse(QPointF(x, 9), 1.2, 1.2)
        elif kind == "storm":
            p.drawPolyline(QPolygonF([QPointF(1, 5), QPointF(-2, 9), QPointF(1.5, 9), QPointF(-1, 13)]))
    p.restore()


class WeatherView(QWidget):
    """Painted cards: now, hourly, 5-day."""

    def __init__(self, page):
        super().__init__()
        self.page = page

    def t(self, c):
        return round(c * 9 / 5 + 32) if self.page.cfg.get("unit") == "F" else round(c)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        d = self.page.data
        W, H = self.width(), self.height()
        gap = 10
        widths = [W * 0.30, W * 0.40, W * 0.30 - 2 * gap]
        xs = [0, widths[0] + gap, widths[0] + widths[1] + 2 * gap]
        cards = [QRectF(x, 0, w, H) for x, w in zip(xs, widths)]
        for c in cards:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(18, 18, 20))
            p.drawRoundedRect(c, 14, 14)
        fam = self.font().family()

        def text(rect, s, px, color=QColor(255, 255, 255), bold=False, align=Qt.AlignLeft | Qt.AlignVCenter):
            f = QFont(fam)
            f.setPixelSize(px)
            f.setWeight(QFont.DemiBold if bold else QFont.Normal)
            p.setFont(f)
            p.setPen(color)
            p.drawText(rect, align, s)

        gray, dim = QColor(142, 142, 147), QColor(99, 99, 102)
        if not d:
            msg = self.page.status or "Set your city with “Change city”"
            text(QRectF(0, 0, W, H), msg, 13, gray, align=Qt.AlignCenter)
            return
        cur, daily, hourly = d["current"], d["daily"], d["hourly"]
        unit = "°"
        # now
        c = cards[0]
        desc, kind = wmo(cur["weather_code"])
        draw_weather_icon(p, kind, c.left() + 34, c.top() + 34, 34, bool(cur.get("is_day", 1)))
        text(QRectF(c.left() + 16, c.top() + 58, c.width() - 32, 44), f"{self.t(cur['temperature_2m'])}{unit}", 36,
             bold=True)
        text(QRectF(c.left() + 16, c.top() + 102, c.width() - 32, 20), desc, 14)
        text(QRectF(c.left() + 16, c.top() + 122, c.width() - 32, 18),
             f"H {self.t(daily['temperature_2m_max'][0])}°  L {self.t(daily['temperature_2m_min'][0])}°  ·  "
             f"Feels {self.t(cur['apparent_temperature'])}°", 12, gray)
        p.setPen(QPen(QColor(255, 255, 255, 22), 1))
        p.drawLine(QPointF(c.left() + 16, c.bottom() - 46), QPointF(c.right() - 16, c.bottom() - 46))
        rise, sett = daily["sunrise"][0][11:16], daily["sunset"][0][11:16]
        text(QRectF(c.left() + 16, c.bottom() - 42, c.width() - 32, 18), f"Sunrise {rise}  ·  Sunset {sett}", 11, gray)
        text(QRectF(c.left() + 16, c.bottom() - 24, c.width() - 32, 18),
             "Updated " + time.strftime("%H:%M", time.localtime(self.page.updated)), 11, dim)
        # hourly
        c = cards[1]
        text(QRectF(c.left() + 14, c.top() + 8, 100, 18), "Hourly", 12, gray, bold=True)
        now_key = cur["time"][:13]
        start = next((i for i, tm in enumerate(hourly["time"]) if tm[:13] >= now_key), 0)
        idx = list(range(start, min(start + 6, len(hourly["time"]))))
        if idx:
            colw = (c.width() - 28) / len(idx)
            temps = [hourly["temperature_2m"][i] for i in idx]
            lo, hi = min(temps), max(temps)
            pts = []
            for n, i in enumerate(idx):
                x = c.left() + 14 + colw * (n + 0.5)
                hh = int(hourly["time"][i][11:13])
                lab = "Now" if n == 0 else f"{(hh % 12) or 12} {'AM' if hh < 12 else 'PM'}"
                text(QRectF(x - colw / 2, c.top() + 28, colw, 16), lab, 11, QColor(255, 255, 255) if n == 0 else gray,
                     align=Qt.AlignCenter)
                draw_weather_icon(p, wmo(hourly["weather_code"][i])[1], x, c.top() + 58, 18,
                                  bool(hourly["is_day"][i]))
                text(QRectF(x - colw / 2, c.top() + 72, colw, 18), f"{self.t(temps[n])}°", 13, bold=True,
                     align=Qt.AlignCenter)
                y = c.top() + 150 - (temps[n] - lo) / max(0.5, hi - lo) * 44
                pts.append(QPointF(x, y))
            area = QPainterPath(QPointF(pts[0].x(), c.top() + 158))
            for q in pts:
                area.lineTo(q)
            area.lineTo(pts[-1].x(), c.top() + 158)
            g = QLinearGradient(0, c.top() + 100, 0, c.top() + 158)
            g.setColorAt(0, QColor(10, 132, 255, 90))
            g.setColorAt(1, QColor(10, 132, 255, 10))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(g))
            p.drawPath(area)
            p.setPen(QPen(QColor(255, 255, 255, 220), 1.6))
            p.setBrush(Qt.NoBrush)
            p.drawPolyline(QPolygonF(pts))
            p.setBrush(QColor(255, 255, 255))
            for q in pts:
                p.drawEllipse(q, 2.6, 2.6)
        p.setPen(QPen(QColor(255, 255, 255, 22), 1))
        p.drawLine(QPointF(c.left() + 14, c.bottom() - 42), QPointF(c.right() - 14, c.bottom() - 42))
        wind = cur["wind_speed_10m"]
        wind_s = f"{round(wind * 0.621371)} mph" if self.page.cfg.get("unit") == "F" else f"{round(wind)} km/h"
        uv = daily.get("uv_index_max", [0])[0] or 0
        uv_s = f"{round(uv)} " + ("Low" if uv < 3 else "Moderate" if uv < 6 else "High" if uv < 8 else "Very high")
        stats = (("Humidity", f"{cur['relative_humidity_2m']}%"), ("Wind", wind_s), ("UV index", uv_s))
        sw = (c.width() - 28) / 3
        for n, (k, v) in enumerate(stats):
            x = c.left() + 14 + n * sw
            text(QRectF(x, c.bottom() - 38, sw, 15), k, 11, gray)
            text(QRectF(x, c.bottom() - 22, sw, 18), v, 13, bold=True)
        # 5-day
        c = cards[2]
        text(QRectF(c.left() + 14, c.top() + 8, 100, 18), "5-Day", 12, gray, bold=True)
        days = list(range(min(5, len(daily["time"]))))
        lo_all = min(daily["temperature_2m_min"][i] for i in days)
        hi_all = max(daily["temperature_2m_max"][i] for i in days)
        rh = (c.height() - 34) / max(1, len(days))
        for n in days:
            y = c.top() + 30 + n * rh
            name = "Today" if n == 0 else QDateTime.fromString(daily["time"][n], "yyyy-MM-dd").toString("ddd")
            text(QRectF(c.left() + 14, y, 48, rh), name, 13)
            draw_weather_icon(p, wmo(daily["weather_code"][n])[1], c.left() + 72, y + rh / 2, 16)
            lo, hi = daily["temperature_2m_min"][n], daily["temperature_2m_max"][n]
            text(QRectF(c.left() + 84, y, 34, rh), f"{self.t(lo)}°", 12, gray, align=Qt.AlignRight | Qt.AlignVCenter)
            bar = QRectF(c.left() + 124, y + rh / 2 - 2, c.width() - 124 - 50, 4)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 30))
            p.drawRoundedRect(bar, 2, 2)
            span = max(0.5, hi_all - lo_all)
            a = bar.left() + bar.width() * (lo - lo_all) / span
            b = bar.left() + bar.width() * (hi - lo_all) / span
            g = QLinearGradient(bar.left(), 0, bar.right(), 0)
            g.setColorAt(0, QColor(90, 200, 250))
            g.setColorAt(1, QColor(255, 159, 10))
            p.setBrush(QBrush(g))
            p.drawRoundedRect(QRectF(a, bar.top(), max(4, b - a), 4), 2, 2)
            text(QRectF(c.right() - 46, y, 34, rh), f"{self.t(hi)}°", 12, bold=True,
                 align=Qt.AlignRight | Qt.AlignVCenter)


class WeatherPage(PageWindow):
    REFRESH = 30 * 60

    def __init__(self, family, settings, save, folder):
        super().__init__(family)
        self.settings, self.save = settings, save
        self.cfg = settings.setdefault("weather", {"unit": "C"})
        self.cache_path = os.path.join(folder, "weather.json")
        cache = load_json(self.cache_path, {})
        same = cache.get("city") == self.cfg.get("city")
        self.data = cache.get("data") if same else None
        self.updated = cache.get("t", 0) if same else 0
        self.status = ""
        self.results = []
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 0, 12, 8)
        root.setSpacing(8)
        top = QHBoxLayout()
        self.city_label = label(self.city_text(), "head")
        top.addWidget(self.city_label)
        top.addStretch()
        group = QButtonGroup(self)
        for u in ("C", "F"):
            b = switch_button(f"°{u}", self.cfg.get("unit", "C") == u, lambda on, u=u: on and self.set_unit(u))
            group.addButton(b)
            top.addWidget(b)
        change = QPushButton("Change city")
        change.setObjectName("tool")
        change.clicked.connect(self.toggle_search)
        top.addWidget(change)
        root.addLayout(top)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Type your city and press Enter")
        self.search.returnPressed.connect(self.find_city)
        self.search.hide()
        root.addWidget(self.search)
        self.picks = QListWidget()
        self.picks.itemClicked.connect(self.pick_city)
        self.picks.hide()
        root.addWidget(self.picks, 1)
        self.view = WeatherView(self)
        root.addWidget(self.view, 1)
        self.timer = QTimer(self, interval=60 * 1000, timeout=self.maybe_refresh)

    def city_text(self):
        return self.cfg.get("label") or self.cfg.get("city") or "Weather"

    def set_unit(self, u):
        self.cfg["unit"] = u
        self.save(self.settings)
        self.view.update()

    def toggle_search(self):
        show = not self.search.isVisible()
        self.search.setVisible(show)
        self.picks.hide()
        self.view.setVisible(True)
        if show:
            self.activateWindow()
            self.search.setFocus()

    def find_city(self):
        q = self.search.text().strip()
        if not q:
            return
        self.status = "Searching…"
        self.view.update()
        fetch_json("https://geocoding-api.open-meteo.com/v1/search?count=5&name=" + quote_plus(q), self.got_cities)

    def got_cities(self, data):
        self.results = (data or {}).get("results") or []
        self.picks.clear()
        if not self.results:
            self.status = "City not found" if data is not None else "No internet connection"
            self.view.update()
            return
        for r in self.results:
            self.picks.addItem(", ".join(x for x in (r.get("name"), r.get("admin1"), r.get("country")) if x))
        self.picks.show()
        self.view.hide()

    def pick_city(self, item):
        r = self.results[self.picks.row(item)]
        self.cfg.update({"city": r["name"], "label": r["name"], "lat": r["latitude"], "lon": r["longitude"]})
        self.save(self.settings)
        self.city_label.setText(self.city_text())
        self.search.clear()
        self.search.hide()
        self.picks.hide()
        self.view.show()
        self.data = None
        self.refresh(force=True)

    def maybe_refresh(self):
        self.refresh()

    def refresh(self, force=False):
        if "lat" not in self.cfg:
            self.view.update()
            return
        if not force and self.data and time.time() - self.updated < self.REFRESH:
            self.view.update()
            return
        if not self.data:
            self.status = "Loading weather…"
        url = ("https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
               "&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,is_day"
               "&hourly=temperature_2m,weather_code,is_day"
               "&daily=weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset,uv_index_max"
               "&timezone=auto&forecast_days=6").format(lat=self.cfg["lat"], lon=self.cfg["lon"])
        fetch_json(url, self.got_weather)

    def got_weather(self, data):
        if data and "current" in data:
            self.data, self.updated, self.status = data, time.time(), ""
            save_json(self.cache_path, {"city": self.cfg.get("city"), "t": self.updated, "data": data})
        elif not self.data:
            self.status = "Couldn't load the weather. Check your internet connection."
        self.view.update()

    def showEvent(self, e):
        self.timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)


# --------------------------------------------------------------------------- #
# Message banner: type a line and the island flashes it
# --------------------------------------------------------------------------- #

MESSAGE_COLORS = ["#FFFFFF", "#F5E6CC", "#FF9F0A", "#FF6B5A", "#FF375F", "#BF5AF2", "#64D2FF"]
ANIMATIONS = [("slide", "Slide"), ("fade", "Fade"), ("type", "Type-on"), ("scroll", "Scroll"), ("blur", "Blur"),
              ("pulse", "Pulse")]
FINISHES = [("solid", "Solid"), ("metal", "Metal"), ("ocean", "Ocean"), ("gradient", "Gradient")]


def finish_brush(finish, color, x, w, now):
    """Pen brush for the message text: a solid colour, or a moving metal / ocean / rainbow gradient."""
    if finish == "solid":
        return QBrush(QColor(color))
    g = QLinearGradient(x, 0, x + max(w, 1), 0)
    if finish == "gradient":
        for k in range(7):
            g.setColorAt(k / 6, QColor.fromHsvF((k / 6 + now * 0.25) % 1.0, 0.75, 1.0))
    else:
        a, b = ((QColor(150, 150, 158), QColor(255, 255, 255)) if finish == "metal"
                else (QColor(10, 132, 255), QColor(100, 230, 255)))
        shine = (now * 0.5) % 1.4 - 0.2   # a highlight that sweeps across
        g.setColorAt(0, a)
        g.setColorAt(max(0.0, min(1.0, shine)), b)
        g.setColorAt(1, a)
    return QBrush(g)


def paint_message(p, box, text, cfg, t, now, f):
    """Draw the banner text animated (shared by the island banner and the live preview)."""
    finish = cfg.get("finish", "solid")
    color = cfg.get("color", "#FFFFFF")
    if color == "rainbow":   # older setting
        finish, color = "gradient", "#FFFFFF"
    anim = cfg.get("anim", "slide")
    tw = QFontMetrics(f).horizontalAdvance(text)
    x = box.center().x() - tw / 2
    s = text
    p.save()
    p.setClipRect(box)
    if anim == "slide":
        x += (1 - smoothstep_(t / 0.6)) * (box.width() / 2 + tw / 2)
    elif anim == "fade":
        p.setOpacity(p.opacity() * smoothstep_(t / 0.8))
    elif anim == "type":
        n = min(len(s), int(t * 16))
        s = s[:n] + ("▏" if n < len(s) or int(t * 2) % 2 == 0 else "")
    elif anim == "scroll":
        x = box.right() - (t * 70) % (box.width() + tw)
    elif anim == "pulse":
        p.setOpacity(p.opacity() * (0.55 + 0.45 * (0.5 + 0.5 * math.sin(t * 4))))
    p.setFont(f)
    rect = QRectF(x, box.top(), tw + 20, box.height())
    pen = QPen(finish_brush(finish, color, x, tw, now), 1)
    if anim == "blur":   # soft copies that pull together while the text comes into focus
        k = smoothstep_(t / 0.9)
        spread = (1 - k) * 6
        if spread > 0.2:
            base = p.opacity()
            p.setPen(pen)
            for i in range(8):
                ang = i * math.pi / 4
                p.setOpacity(base * 0.12)
                p.drawText(rect.translated(math.cos(ang) * spread, math.sin(ang) * spread),
                           Qt.AlignLeft | Qt.AlignVCenter, s)
            p.setOpacity(base * k)
    p.setPen(pen)
    p.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, s)
    p.restore()


def smoothstep_(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


class MessagePreview(QWidget):
    """A small notch that plays the message the way the island will."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.t0 = time.monotonic()
        self.setMinimumHeight(54)
        self.timer = QTimer(self, interval=33, timeout=self.update)

    def restart(self):
        self.t0 = time.monotonic()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cfg, text = self.page.cfg, self.page.edit.text().strip()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#121214"))
        p.drawRoundedRect(QRectF(self.rect()), 14, 14)
        p.drawPixmap(14, 12, line_icon("screen", "#c7c7cc", 13).pixmap(13, 13))
        hf = QFont(self.page.family)
        hf.setPixelSize(12)
        hf.setWeight(QFont.DemiBold)
        p.setFont(hf)
        p.setPen(QColor("#e5e5ea"))
        p.drawText(QRectF(33, 6, 150, 24), Qt.AlignLeft | Qt.AlignVCenter, "Live preview")
        hf.setWeight(QFont.Normal)
        p.setFont(hf)
        p.setPen(QColor("#c7c7cc"))
        p.drawText(QRectF(self.width() - 214, 6, 200, 24), Qt.AlignRight | Qt.AlignVCenter, self.page.shows_text())
        f = QFont(self.page.family)
        f.setPixelSize(13)
        f.setWeight(QFont.DemiBold)
        tw = QFontMetrics(f).horizontalAdvance(text) if text else 0
        w = max(130, min(self.width() - 40, tw + 50))
        r = QRectF((self.width() - w) / 2, 0, w, 30)
        path = QPainterPath()
        path.moveTo(r.left() - 8, r.top())
        path.quadTo(r.left(), r.top(), r.left(), r.top() + 8)
        path.lineTo(r.left(), r.bottom() - 10)
        path.quadTo(r.left(), r.bottom(), r.left() + 10, r.bottom())
        path.lineTo(r.right() - 10, r.bottom())
        path.quadTo(r.right(), r.bottom(), r.right(), r.bottom() - 10)
        path.lineTo(r.right(), r.top() + 8)
        path.quadTo(r.right(), r.top(), r.right() + 8, r.top())
        path.closeSubpath()
        p.setPen(QPen(QColor(255, 255, 255, 22), 1))
        p.setBrush(QColor(0, 0, 0))
        p.drawPath(path)
        if text:
            period = (cfg.get("duration") or 5) + 1.0
            t = ((time.monotonic() - self.t0) % period) * cfg.get("speed", 1.0)
            paint_message(p, r.adjusted(12, 0, -12, 0), text, cfg, t, time.monotonic(), f)

    def showEvent(self, e):
        self.timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)


def card_head(icon, text):
    h = QHBoxLayout()
    h.setSpacing(6)
    ic = QLabel()
    ic.setPixmap(line_icon(icon, "#c7c7cc", 13).pixmap(13, 13))
    h.addWidget(ic)
    h.addWidget(label(text, "cardHead"))
    h.addStretch()
    return h


class MessagePage(PageWindow):
    flash = Signal(dict)
    take_down = Signal()

    def __init__(self, family, settings, save):
        super().__init__(family)
        self.family = family
        self.settings, self.save = settings, save
        self.cfg = settings.setdefault("message", {"anim": "slide", "speed": 1.0, "color": "#FFFFFF",
                                                   "duration": 5, "repeat": False})
        if self.cfg.get("color") == "rainbow":
            self.cfg.update(color="#FFFFFF", finish="gradient")
        self.cfg.setdefault("finish", "solid")
        self.setStyleSheet(self.styleSheet() + SEG_CSS + """
            QFrame#card QLabel, QFrame#field QLabel { background: transparent; }
            QPushButton#segbtn { padding: 3px 6px; }
            QLabel#cardHead { font-weight: 600; color: #e5e5ea; }
            QLabel#strong { font-weight: 600; }
            QLabel#tiny { font-size: 11px; color: #8e8e93; }
            QFrame#field { background: #121214; border-radius: 12px; min-height: 36px; }
            QFrame#field QLineEdit { background: transparent; border: none; padding: 6px 4px; font-size: 14px; }
            QPushButton#flash { background: #0A84FF; border-radius: 12px; min-height: 36px; font-weight: 600; }
            QPushButton#flash:disabled { background: #0e2a4d; color: #6f87a6; }
            QPushButton#plain { background: #121214; border-radius: 12px; min-height: 36px; color: #c7c7cc; }
            QPushButton#plain:hover { background: #1c1c1e; }
            QPushButton#pick { background: #1c1c1e; border: 1px solid transparent; border-radius: 8px;
                               padding: 3px 6px; color: #c7c7cc; }
            QPushButton#pick:hover { background: #2c2c2e; }
            QPushButton#pick:checked { background: #14233a; border: 1px solid #0A84FF; color: white; font-weight: 600; }
            QPushButton#plus { background: #1c1c1e; border-radius: 10px; padding: 0; color: #c7c7cc; }
            QSpinBox { background: #1c1c1e; border: none; border-radius: 7px; padding: 3px 6px; }
            QFrame#card QSlider { background: transparent; }
            QSlider::groove:horizontal { height: 4px; background: #3a3a3c; border-radius: 2px; }
            QSlider::sub-page:horizontal { background: #0A84FF; border-radius: 2px; }
            QSlider::add-page:horizontal { background: #3a3a3c; border-radius: 2px; }
            QSlider::handle:horizontal { background: white; width: 14px; margin: -5px 0; border-radius: 7px; }
        """)
        from PySide6.QtWidgets import QGridLayout, QSpinBox
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 2, 12, 8)
        root.setSpacing(8)

        self.preview = MessagePreview(self)
        root.addWidget(self.preview)

        row = QHBoxLayout()
        field = QFrame()
        field.setObjectName("field")
        fl = QHBoxLayout(field)
        fl.setContentsMargins(12, 0, 12, 0)
        ic = QLabel()
        ic.setPixmap(line_icon("msg", "#8e8e93", 14).pixmap(14, 14))
        fl.addWidget(ic)
        self.edit = QLineEdit()
        self.edit.setObjectName("bareInput")
        self.edit.setMaxLength(60)
        self.edit.setPlaceholderText("Type a message")
        self.edit.textChanged.connect(self.text_changed)
        self.edit.returnPressed.connect(self.do_flash)
        fl.addWidget(self.edit, 1)
        self.count = label("0/60", "dim")
        fl.addWidget(self.count)
        row.addWidget(field, 1)
        self.go = QPushButton("  Flash")
        self.go.setObjectName("flash")
        self.go.setIcon(line_icon("bolt", "#ffffff", 14))
        self.go.setFixedWidth(104)
        self.go.clicked.connect(self.do_flash)
        clear = QPushButton("Clear")
        clear.setObjectName("plain")
        clear.setFixedWidth(90)
        clear.clicked.connect(self.clear)
        row.addWidget(self.go)
        row.addWidget(clear)
        root.addLayout(row)

        cards = QHBoxLayout()
        cards.setSpacing(10)
        # animation
        a = QFrame()
        a.setObjectName("card")
        al = QVBoxLayout(a)
        al.setContentsMargins(12, 8, 12, 8)
        al.addLayout(card_head("play", "Animation"))
        grid = QGridLayout()
        grid.setSpacing(4)
        group = QButtonGroup(self)
        for n, (key, name) in enumerate(ANIMATIONS):
            b = QPushButton(name)
            b.setObjectName("pick")
            b.setCheckable(True)
            b.setChecked(self.cfg["anim"] == key)
            b.clicked.connect(lambda _=False, k=key: self.set("anim", k))
            group.addButton(b)
            grid.addWidget(b, n // 3, n % 3)
        al.addLayout(grid)
        sp = QHBoxLayout()
        sp.addWidget(label("Speed"))
        self.speed = QSlider(Qt.Horizontal)
        self.speed.setRange(5, 20)
        self.speed.setValue(int(self.cfg["speed"] * 10))
        self.speed.valueChanged.connect(lambda v: self.set("speed", v / 10))
        sp.addWidget(self.speed, 1)
        self.speed_label = label("", "strong")
        self.speed_label.setFixedWidth(50)
        self.speed_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        sp.addWidget(self.speed_label)
        al.addLayout(sp)
        cards.addWidget(a, 1)
        # colour
        c = QFrame()
        c.setObjectName("card")
        cl = QVBoxLayout(c)
        cl.setContentsMargins(12, 8, 12, 8)
        cl.addLayout(card_head("brush", "Colour"))
        sw = QHBoxLayout()
        sw.setSpacing(6)
        self.cgroup = QButtonGroup(self)
        self.swatches = sw
        for col in MESSAGE_COLORS:
            self.add_swatch(col)
        if self.cfg["color"] not in MESSAGE_COLORS:
            self.add_swatch(self.cfg["color"])
        plus = QPushButton("+")
        plus.setObjectName("plus")
        plus.setFixedSize(20, 20)
        plus.setToolTip("Pick any colour")
        plus.clicked.connect(self.pick_color)
        sw.addWidget(plus)
        sw.addStretch()
        cl.addLayout(sw)
        line = QFrame()
        line.setObjectName("vsep")
        line.setFixedHeight(1)
        cl.addWidget(line)
        fin = QHBoxLayout()
        fin.addWidget(label("Finish"))
        fgroup = QButtonGroup(self)
        self.finish_labels = {}
        for key, name in FINISHES:
            col = QVBoxLayout()
            col.setSpacing(1)
            b = QPushButton()
            b.setCheckable(True)
            b.setChecked(self.cfg["finish"] == key)
            b.setFixedSize(24, 24)
            b.setToolTip(name)
            bg = {"solid": "#1c1c1e",
                  "metal": "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #e5e5ea, stop:1 #5a5a60)",
                  "ocean": "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #64d2ff, stop:1 #0a84ff)",
                  "gradient": "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #ff375f, stop:0.5 #bf5af2, "
                              "stop:1 #64d2ff)"}[key]
            b.setStyleSheet(f"QPushButton {{ background: {bg}; border-radius: 12px; border: 2px solid #3a3a3c; }}"
                            "QPushButton:checked { border: 2px solid white; }")
            b.clicked.connect(lambda _=False, k=key: self.set_finish(k))
            fgroup.addButton(b)
            col.addWidget(b, 0, Qt.AlignHCenter)
            lb = label(name, "tiny")
            lb.setAlignment(Qt.AlignHCenter)
            self.finish_labels[key] = lb
            col.addWidget(lb)
            fin.addLayout(col)
        cl.addLayout(fin)
        cards.addWidget(c, 1)
        # duration
        d = QFrame()
        d.setObjectName("card")
        dl = QVBoxLayout(d)
        dl.setContentsMargins(12, 8, 12, 8)
        dl.addLayout(card_head("clock", "Duration"))
        custom = self.cfg["duration"] not in (3, 5, 10)
        dl.addWidget(segmented([(3, "3s"), (5, "5s"), (10, "10s"), ("custom", "Custom")],
                               "custom" if custom else self.cfg["duration"], self.set_duration))
        self.custom = QSpinBox()
        self.custom.setRange(1, 600)
        self.custom.setSuffix(" seconds")
        self.custom.setValue(self.cfg["duration"] if custom else 20)
        self.custom.valueChanged.connect(lambda v: self.set("duration", v))
        self.custom.setVisible(custom)
        dl.addWidget(self.custom)
        line2 = QFrame()
        line2.setObjectName("vsep")
        line2.setFixedHeight(1)
        dl.addWidget(line2)
        rep = QHBoxLayout()
        rep.addWidget(label("Repeat until taken down"), 1)
        rep.addWidget(Toggle(self.cfg["repeat"], lambda on: self.set("repeat", on)))
        dl.addLayout(rep)
        dl.addStretch()
        cards.addWidget(d, 1)
        root.addLayout(cards, 1)
        self.text_changed("")
        self.update_labels()

    def add_swatch(self, col):
        b = QPushButton()
        b.setCheckable(True)
        b.setChecked(self.cfg["color"] == col)
        b.setFixedSize(20, 20)
        b.setStyleSheet(f"QPushButton {{ background: {col}; border-radius: 10px; border: 2px solid #121214; }}"
                        f"QPushButton:checked {{ border: 2px solid white; }}")
        b.setToolTip(col)
        b.clicked.connect(lambda _=False, k=col: self.set("color", k))
        self.cgroup.addButton(b)
        self.swatches.insertWidget(max(0, self.swatches.count() - 2) if self.swatches.count() > len(MESSAGE_COLORS)
                                   else self.swatches.count(), b)
        return b

    def pick_color(self):
        from PySide6.QtWidgets import QColorDialog
        col = QColorDialog.getColor(QColor(self.cfg["color"]), self, "Message colour")
        if col.isValid():
            b = self.add_swatch(col.name().upper())
            b.setChecked(True)
            self.set("color", col.name().upper())

    def set(self, key, value):
        self.cfg[key] = value
        self.save(self.settings)
        self.update_labels()
        self.preview.restart()

    def set_finish(self, key):
        self.set("finish", key)

    def set_duration(self, key):
        self.custom.setVisible(key == "custom")
        self.set("duration", self.custom.value() if key == "custom" else key)

    def update_labels(self):
        v = self.cfg["speed"]
        self.speed_label.setText("Slow" if v < 0.9 else "Fast" if v > 1.3 else "Normal")
        for k, lb in self.finish_labels.items():
            lb.setStyleSheet("color: white; font-weight: 600;" if k == self.cfg["finish"] else "")

    def shows_text(self):
        return "Shows until taken down" if self.cfg["repeat"] else f"Shows for {self.cfg['duration']}s"

    def text_changed(self, t):
        self.count.setText(f"{len(t)}/60")
        self.go.setEnabled(bool(t.strip()))
        self.preview.restart()

    def clear(self):
        self.edit.clear()
        self.take_down.emit()

    def do_flash(self):
        text = self.edit.text().strip()
        if text:
            self.flash.emit(dict(self.cfg, text=text))


class ToolRow(QWidget):
    """One tool in Add to dock: icon tile, name, description and In dock / Add / Remove on the right."""

    def __init__(self, tool, on, locked, glyph, toggle):
        super().__init__()
        self.setObjectName("toolRow")
        self.setAttribute(Qt.WA_StyledBackground, True)
        key, name, desc = tool[:3]
        h = QHBoxLayout(self)
        h.setContentsMargins(4, 4, 12, 4)
        h.setSpacing(10)
        tile = QLabel()
        tile.setObjectName("tile")
        tile.setFixedSize(32, 32)
        tile.setAlignment(Qt.AlignCenter)
        tile.setPixmap(glyph(key))
        h.addWidget(tile)
        text = QVBoxLayout()
        text.setSpacing(0)
        text.addWidget(label(name, "toolName"))
        text.addWidget(label(desc, "toolDesc"))
        h.addLayout(text, 1)
        self.state = label("In dock", "toolState") if on else None
        self.btn = None
        if on and not locked:
            self.btn = QPushButton("Remove")
            self.btn.setObjectName("toolRemove")
            self.btn.hide()
        elif not on:
            self.btn = QPushButton("Add")
            self.btn.setObjectName("toolAdd")
        if self.btn:
            self.btn.clicked.connect(lambda: toggle(key, not on))
            h.addWidget(self.btn)
        if self.state:
            h.addWidget(self.state)

    def enterEvent(self, e):
        if self.state and self.btn:   # in dock: hover swaps the label for Remove
            self.state.hide()
            self.btn.show()
        super().enterEvent(e)

    def leaveEvent(self, e):
        if self.state and self.btn:
            self.btn.hide()
            self.state.show()
        super().leaveEvent(e)


class AddToolsPage(PageWindow):
    """Add to dock: search every tool, see what's in the dock, add or remove tools."""

    def __init__(self, family, tools, is_on, set_on, glyph):
        super().__init__(family)
        self.setStyleSheet(self.styleSheet() + """
            QLabel#bigHead { font-size: 19px; font-weight: 700; }
            QLabel#sec { color: #8e8e93; font-size: 12px; }
            QLabel#toolName { font-size: 13px; }
            QLabel#toolDesc { color: #8e8e93; font-size: 11px; }
            QLabel#toolState { color: #8e8e93; font-size: 11px; }
            QLabel#tile { background: #1c1c1e; border-radius: 9px; }
            QWidget#toolRow { background: transparent; border-radius: 10px; }
            QWidget#toolRow:hover { background: #121214; }
            QPushButton#toolAdd { background: #0A84FF; border-radius: 9px; padding: 3px 12px; font-weight: 600; }
            QPushButton#toolRemove { background: #2c2c2e; border-radius: 9px; padding: 3px 12px; color: #FF6B5A; }
            QLineEdit#search { background: #1c1c1e; border-radius: 10px; padding: 7px 12px; font-size: 13px; }
            QListWidget#tools::item { padding: 0; margin: 0; background: transparent; }
            QListWidget#tools::item:hover { background: transparent; }
        """)
        self.tools, self.is_on, self.set_on, self.glyph = tools, is_on, set_on, glyph
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 0, 16, 6)
        root.setSpacing(8)
        root.addWidget(label("Add to dock", "bigHead"))
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("Search tools and keywords")
        self.search.textChanged.connect(lambda _: self.refresh())
        root.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("tools")
        self.list.setSelectionMode(QListWidget.NoSelection)
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        root.addWidget(self.list, 1)

    def refresh(self):
        q = self.search.text().strip().lower()
        match = [t for t in self.tools if not q or all(w in " ".join(t[1:]).lower() for w in q.split())]
        bar = self.list.verticalScrollBar().value()
        self.list.clear()
        for title, on in (("In your dock", True), ("More tools", False)):
            group = [t for t in match if self.is_on(t[0]) == on]
            if not group:
                continue
            self.add(label(title, "sec"), 28)
            for t in group:
                self.add(ToolRow(t, on, t[0] == "home", self.glyph, self.toggle), 50)
        if not match:
            self.add(label("No tools match", "sec"), 28)
        self.list.verticalScrollBar().setValue(bar)

    def add(self, w, h):
        it = QListWidgetItem()
        it.setSizeHint(QSize(0, h))
        self.list.addItem(it)
        self.list.setItemWidget(it, w)

    def toggle(self, key, on):
        self.set_on(key, on)
        QTimer.singleShot(0, self.refresh)   # rebuild after the click finishes (the row is deleted)

    def showEvent(self, e):
        super().showEvent(e)
        self.search.clear()
        self.search.setFocus()
