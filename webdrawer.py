"""Web drawer: sites you pin open in a rounded panel that drops down under the island."""
import os
import re

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from thumbs import round_corners

CSS = """
QWidget#drawer { background: #000; }
QWidget { color: #f2f2f7; font-size: 12px; }
QPushButton { background: transparent; border: none; border-radius: 13px; padding: 5px 11px; color: #e5e5ea; }
QPushButton:hover { background: #1c1c1e; }
QPushButton:checked { background: #f2f2f7; color: #000; font-weight: 600; }
QLabel#where { color: rgba(235,235,245,0.5); }
"""


def norm(url):
    url = url.strip()
    return url if re.match(r"^[a-z]+://", url, re.I) else "https://" + url


def site_name(url):
    host = QUrl(norm(url)).host()
    return re.sub(r"^www\.", "", host).split(".")[0].capitalize() or url


class Drawer(QWidget):
    def __init__(self, island, data_dir):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
        from PySide6.QtWebEngineWidgets import QWebEngineView
        self.isl = island
        self.setObjectName("drawer")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(CSS)
        # its own profile on disk, so sites you sign in to stay signed in
        self.profile = QWebEngineProfile("islet-web", self)
        self.profile.setPersistentStoragePath(os.path.join(data_dir, "web"))
        self.profile.setCachePath(os.path.join(data_dir, "web-cache"))
        self.view = QWebEngineView(self)
        self.view.setPage(QWebEnginePage(self.profile, self.view))
        self.view.urlChanged.connect(lambda u: self.where.setText(u.host()))
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 8, 10, 10)
        v.setSpacing(8)
        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.tabs = QHBoxLayout()
        self.tabs.setSpacing(4)
        bar.addLayout(self.tabs)
        bar.addStretch(1)
        self.where = QLabel(objectName="where")
        bar.addWidget(self.where)
        for label, tip, fn in (("‹", "Back", self.view.back), ("›", "Forward", self.view.forward),
                               ("↻", "Reload", self.view.reload),
                               ("↗", "Open in your browser", lambda: QDesktopServices.openUrl(self.view.url())),
                               ("✕", "Close", self.hide)):
            b = QPushButton(label, toolTip=tip, cursor=Qt.PointingHandCursor)
            b.clicked.connect(fn)
            bar.addWidget(b)
        v.addLayout(bar)
        v.addWidget(self.view, 1)
        self.buttons = []

    def sites(self):
        return [s for s in self.isl.settings.get("web_sites", []) if s.strip()]

    def build_tabs(self):
        for b in self.buttons:
            b.deleteLater()
        self.buttons = []
        for url in self.sites():
            b = QPushButton(site_name(url), checkable=True, cursor=Qt.PointingHandCursor, toolTip=norm(url))
            b.clicked.connect(lambda _=False, u=url: self.open(u))
            self.tabs.addWidget(b)
            self.buttons.append(b)

    def place(self):
        g = (self.isl.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        w, h = min(960, g.width() - 80), min(680, g.height() - 120)
        top = self.isl.mapToGlobal(self.isl.pill_rect().bottomLeft().toPoint()).y() + 10
        self.setGeometry(g.center().x() - w // 2, max(g.top() + 8, top), w, h)

    def open(self, url=None):
        """Show the drawer on a site (the first pinned one, or the last page, when none is given)."""
        if not self.buttons or len(self.buttons) != len(self.sites()):
            self.build_tabs()
        if url is None and self.view.url().isEmpty() and self.sites():
            url = self.sites()[0]
        if url:
            self.view.setUrl(QUrl(norm(url)))
        for b in self.buttons:
            b.setChecked(bool(url) and b.toolTip() == norm(url))
        self.place()
        self.show()
        round_corners(int(self.winId()))
        self.activateWindow()

    def toggle(self):
        self.hide() if self.isVisible() else self.open()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(e)
