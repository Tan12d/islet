"""The welcome tour: a card that walks through Islet, opening the island on each page it talks about."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from thumbs import round_corners

# title, text, line icon (Island.draw_glyph key), island page to open (None = leave it closed)
STEPS = [
    ("Welcome to Islet", "Islet turns the top of your screen into a living island for music, files, timers and "
     "more. This tour takes a minute; skip it whenever you like.", "home", None),
    ("The island", "Rest the pointer on the island, or click it, and it opens into a card. Move away and it tucks "
     "back in. The dock along the bottom switches pages.", "home", "home"),
    ("Music", "Whatever is playing (Spotify, YouTube, any app) shows here with the artwork and the controls. "
     "Click the cover for the video.", "media", "media"),
    ("File Shelf", "Drag files onto the island to park them, then drag them out wherever you need them later. "
     "Ctrl+V pastes pictures and text in.", "shelf", "shelf"),
    ("Clipboard and notes", "Everything you copy is kept so you can paste it again, and notes are a click away.",
     "clipboard", "clipboard"),
    ("Timers and focus", "Timers, a stopwatch and a focus timer run on the island while you work.", "timers",
     "timers"),
    ("Taskbar and Alt+Tab", "Islet can replace Windows' taskbar with its own, and Alt+Tab with live window cards. "
     "Turn them on in Settings > Taskbar.", "taskbar", None),
    ("Make it yours", "Glass or solid, six colours, pets that live in the island and much more under Settings > "
     "Appearance and Pets.", "pets", None),
    ("Shortcuts", "Ctrl+Alt+N opens the island, Ctrl+Alt+P plays or pauses, Ctrl+Alt+M mutes the microphone. "
     "Change them in Settings > Keys.", "keys", None),
    ("You're all set", "Settings live behind the gear in the card and the tray icon. Find this tour again in "
     "Settings > About.", "open_settings", None),
]

CSS = """
QWidget#tour { background: #000; }
QWidget { color: #f2f2f7; font-size: 13px; }
QLabel#title { font-size: 20px; font-weight: 700; }
QLabel#body { color: rgba(235,235,245,0.7); font-size: 14px; }
QLabel#count { color: rgba(235,235,245,0.4); font-size: 12px; }
QPushButton { background: #1c1c1e; border: none; border-radius: 15px; padding: 7px 16px; font-weight: 600; }
QPushButton:hover { background: #2c2c2e; }
QPushButton#next { background: #f2f2f7; color: #000; }
QPushButton#skip { background: transparent; color: rgba(235,235,245,0.55); }
"""


class Art(QWidget):
    """The step's icon in a soft glowing tile, plus progress dots."""

    def __init__(self, tour):
        super().__init__()
        self.tour = tour
        self.setFixedHeight(96)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        t = self.tour
        c = QPointF(self.width() / 2, 44)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 16))
        p.drawRoundedRect(QRectF(c.x() - 36, c.y() - 36, 72, 72), 20, 20)
        t.isl.draw_glyph(p, STEPS[t.n][2], c.x(), c.y(), QColor("#f2f2f7"), 2.2)
        for i in range(len(STEPS)):
            p.setBrush(QColor(255, 255, 255, 230 if i == t.n else 60))
            w = 14 if i == t.n else 5
            x = self.width() / 2 - (len(STEPS) * 9) / 2 + i * 9
            p.drawRoundedRect(QRectF(x - (w - 5) / 2 if i == t.n else x, 88, w, 5), 2.5, 2.5)


class Tour(QWidget):
    def __init__(self, island):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.isl, self.n = island, 0
        self.setObjectName("tour")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(CSS)
        self.setFixedSize(460, 330)
        v = QVBoxLayout(self)
        v.setContentsMargins(28, 22, 28, 20)
        v.setSpacing(8)
        self.art = Art(self)
        v.addWidget(self.art)
        self.title = QLabel(objectName="title", alignment=Qt.AlignHCenter)
        self.body = QLabel(objectName="body", alignment=Qt.AlignHCenter, wordWrap=True)
        v.addWidget(self.title)
        v.addWidget(self.body, 1)
        row = QHBoxLayout()
        self.skip = QPushButton("Skip tour", objectName="skip", cursor=Qt.PointingHandCursor)
        self.count = QLabel(objectName="count")
        self.back = QPushButton("Back", cursor=Qt.PointingHandCursor)
        self.next = QPushButton("Next", objectName="next", cursor=Qt.PointingHandCursor)
        self.skip.clicked.connect(self.finish)
        self.back.clicked.connect(lambda: self.go(self.n - 1))
        self.next.clicked.connect(lambda: self.go(self.n + 1) if self.n < len(STEPS) - 1 else self.finish())
        for w in (self.skip, self.count):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(self.back)
        row.addWidget(self.next)
        v.addLayout(row)

    def start(self):
        g = (self.isl.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        self.move(g.center().x() - self.width() // 2, g.top() + int(g.height() * 0.48))
        self.isl.tour_open = True
        self.go(0)
        self.show()
        round_corners(int(self.winId()))
        self.activateWindow()

    def go(self, n):
        self.n = max(0, min(len(STEPS) - 1, n))
        title, body, _, page = STEPS[self.n]
        self.title.setText(title)
        self.body.setText(body)
        self.count.setText(f"{self.n + 1} of {len(STEPS)}")
        self.back.setVisible(self.n > 0)
        self.skip.setVisible(self.n < len(STEPS) - 1)
        self.next.setText("Done" if self.n == len(STEPS) - 1 else ("Start" if self.n == 0 else "Next"))
        isl = self.isl
        if page and page in isl.pages():   # show the real page on the island
            isl.expanded, isl.page, isl.slide_dir = True, page, 0
        else:
            isl.expanded = False
        self.art.update()

    def finish(self):
        self.isl.tour_open = False
        self.isl.expanded = False
        self.isl.set_look_option("tour_done", True)
        self.hide()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.finish()
        elif e.key() in (Qt.Key_Right, Qt.Key_Return, Qt.Key_Enter):
            self.next.click()
        elif e.key() == Qt.Key_Left and self.n:
            self.go(self.n - 1)
