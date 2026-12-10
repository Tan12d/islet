"""Islet's Start menu for its taskbar: search, pinned apps, every app from Windows' Start folders, and power."""
import ctypes
import os
import subprocess
import time

from PySide6.QtCore import QFileInfo, QSize, Qt
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import (QFileIconProvider, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QPushButton, QVBoxLayout, QWidget)

from thumbs import round_corners

FOLDERS = [os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
           os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs")]
SKIP = ("uninstall", "readme", "help", "release notes", "license", "website")

CSS = """
QWidget#start { background: #000; }
QWidget { color: #f2f2f7; font-size: 13px; }
QLineEdit { background: #1c1c1e; border: 1px solid #2c2c2e; border-radius: 16px; padding: 8px 14px; }
QLineEdit:focus { border: 1px solid #3a3a3c; }
QLabel#head { font-size: 11px; font-weight: 600; color: rgba(235,235,245,0.5); letter-spacing: 0.5px; }
QListWidget { background: transparent; border: none; outline: 0; }
QListWidget::item { border-radius: 8px; padding: 4px; }
QListWidget::item:hover { background: #1c1c1e; }
QListWidget::item:selected { background: #2c2c2e; }
QPushButton { background: #1c1c1e; border: none; border-radius: 8px; padding: 7px 12px; }
QPushButton:hover { background: #2c2c2e; }
QScrollBar:vertical { width: 6px; background: transparent; }
QScrollBar::handle:vertical { background: rgba(255,255,255,0.15); border-radius: 3px; min-height: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
"""


def all_apps():
    """{name: shortcut path} from both Start menu folders (the user's own win a clash)."""
    found = {}
    for root in FOLDERS:
        for folder, _, files in os.walk(root):
            for f in files:
                name, ext = os.path.splitext(f)
                if ext.lower() in (".lnk", ".url") and not any(w in name.lower() for w in SKIP):
                    found[name] = os.path.join(folder, f)
    return dict(sorted(found.items(), key=lambda kv: kv[0].lower()))


def power(action):
    if action == "lock":
        ctypes.windll.user32.LockWorkStation()
    elif action == "sleep":
        ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
    elif action in ("restart", "shutdown"):
        subprocess.Popen(["shutdown", "/r" if action == "restart" else "/s", "/t", "0"],
                         creationflags=0x08000000)   # CREATE_NO_WINDOW


class StartMenu(QWidget):
    def __init__(self, island):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.isl = island
        self.setObjectName("start")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(CSS)
        self.resize(560, 600)
        self.icons, self.apps, self.hidden_at = QFileIconProvider(), {}, 0.0
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 22, 22, 16)
        v.setSpacing(10)
        self.search = QLineEdit(placeholderText="Search apps")
        self.search.textChanged.connect(self.fill)
        self.search.returnPressed.connect(self.launch_first)
        v.addWidget(self.search)
        self.pin_head = QLabel("PINNED", objectName="head")
        v.addWidget(self.pin_head)
        self.pinned = QListWidget()
        self.pinned.setViewMode(QListWidget.IconMode)
        self.pinned.setIconSize(QSize(32, 32))
        self.pinned.setGridSize(QSize(84, 76))
        self.pinned.setMovement(QListWidget.Static)
        self.pinned.setFixedHeight(160)
        self.pinned.setWordWrap(True)
        v.addWidget(self.pinned)
        self.all_head = QLabel("ALL APPS", objectName="head")
        v.addWidget(self.all_head)
        self.list = QListWidget()
        self.list.setIconSize(QSize(22, 22))
        v.addWidget(self.list, 1)
        for w in (self.pinned, self.list):
            w.itemClicked.connect(self.launch)
            w.setContextMenuPolicy(Qt.CustomContextMenu)
            w.customContextMenuRequested.connect(lambda pos, w=w: self.menu(w.itemAt(pos)))
        row = QHBoxLayout()
        row.addStretch(1)
        for key, label in (("lock", "Lock"), ("sleep", "Sleep"), ("restart", "Restart"), ("shutdown", "Shut down")):
            b = QPushButton(label)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: (self.hide(), power(k)))
            row.addWidget(b)
        v.addLayout(row)

    def pins(self):
        return list(self.isl.settings.get("start_pins", []))

    def item(self, name, path):
        it = QListWidgetItem(self.icons.icon(QFileInfo(path)), name)
        it.setData(Qt.UserRole, path)
        it.setToolTip(name)
        return it

    def fill(self):
        q = self.search.text().strip().lower()
        self.pinned.clear()
        self.list.clear()
        for path in self.pins():
            if os.path.exists(path):
                self.pinned.addItem(self.item(os.path.splitext(os.path.basename(path))[0], path))
        for name, path in self.apps.items():
            if not q or q in name.lower():
                self.list.addItem(self.item(name, path))
        searching = bool(q)
        for w in (self.pin_head, self.pinned):
            w.setVisible(not searching and self.pinned.count() > 0)
        self.all_head.setText("RESULTS" if searching else "ALL APPS")
        if self.list.count():
            self.list.setCurrentRow(0)

    def toggle(self, anchor):
        """Open above the taskbar's Start button (anchor: the bar's top-left point, global)."""
        if self.isVisible() or time.monotonic() - self.hidden_at < 0.3:   # that click is what just closed it
            self.hide()
            return
        self.apps = all_apps()
        self.search.clear()
        self.fill()
        g = QGuiApplication.primaryScreen().availableGeometry()
        self.move(max(g.left() + 8, min(anchor.x(), g.right() - self.width() - 8)), anchor.y() - self.height() - 10)
        self.show()
        round_corners(int(self.winId()))
        self.activateWindow()
        self.search.setFocus()

    def launch(self, it):
        if it:
            self.hide()
            os.startfile(it.data(Qt.UserRole))

    def launch_first(self):
        self.launch(self.list.currentItem())

    def menu(self, it):
        if not it:
            return
        path = it.data(Qt.UserRole)
        pinned = path in self.pins()
        m = QMenu(self)
        m.addAction("Unpin from Start" if pinned else "Pin to Start", lambda: self.set_pin(path, not pinned))
        m.addAction("Open file location", lambda: subprocess.Popen(["explorer", "/select,", path]))
        m.exec(QCursor.pos())

    def set_pin(self, path, on):
        pins = [p for p in self.pins() if p != path] + ([path] if on else [])
        self.isl.set_look_option("start_pins", pins)
        self.fill()

    def hideEvent(self, _):
        self.hidden_at = time.monotonic()

    def changeEvent(self, e):
        if e.type() == e.Type.ActivationChange and not self.isActiveWindow():   # click elsewhere closes it
            self.hide()
        super().changeEvent(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.hide()
        elif e.key() in (Qt.Key_Down, Qt.Key_Up):
            self.list.setCurrentRow(max(0, min(self.list.count() - 1,
                                              self.list.currentRow() + (1 if e.key() == Qt.Key_Down else -1))))
        else:
            super().keyPressEvent(e)
