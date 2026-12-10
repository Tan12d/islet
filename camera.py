"""Camera: the island's Camera page and a round, always-on-top bubble you can drag anywhere, sharing one webcam feed."""
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

MIN, MAX = 120, 420


def devices():
    from PySide6.QtMultimedia import QMediaDevices
    return QMediaDevices.videoInputs()


class Feed(QObject):
    """One webcam, on while anything holds it (the island's page, the bubble) and off when nothing does."""
    changed = Signal()

    def __init__(self, settings):
        super().__init__()
        self.settings, self.holders = settings, set()
        self.camera = self.session = self.sink = None
        self.frame, self.status = QImage(), "Starting camera…"

    def hold(self, who, on):
        was = bool(self.holders)
        (self.holders.add if on else self.holders.discard)(who)
        if bool(self.holders) != was:
            self.start() if self.holders else self.stop()

    def start(self):
        from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QVideoSink
        self.stop()
        cams = devices()
        if not cams:
            self.status = "No camera found"
            self.changed.emit()
            return
        want = self.settings.get("camera_device", "")
        dev = next((d for d in cams if d.id().data().decode(errors="ignore") == want), cams[0])
        self.camera = QCamera(dev)
        self.camera.errorOccurred.connect(self.on_error)
        self.session, self.sink = QMediaCaptureSession(), QVideoSink()
        self.session.setCamera(self.camera)
        self.session.setVideoSink(self.sink)
        self.sink.videoFrameChanged.connect(self.on_frame)
        self.status = "Starting camera…"
        self.camera.start()

    def restart(self):
        if self.holders:
            self.start()

    def stop(self):
        if self.camera:
            self.camera.stop()   # the camera light goes off
            self.camera.deleteLater()
        self.camera, self.frame = None, QImage()
        self.changed.emit()

    def on_error(self, _err, text):
        self.status = text or "The camera is busy in another app"
        self.changed.emit()

    def on_frame(self, f):
        img = f.toImage()
        if not img.isNull():
            self.frame = img
            self.changed.emit()


def draw_round(p, r, feed, mirror, family):
    """The feed's picture (centre square) in circle r, or its status text when there's no picture yet."""
    circle = QPainterPath()
    circle.addEllipse(r)
    p.fillPath(circle, QColor("#1c1c1e"))
    f = feed.frame
    if not f.isNull():
        side = min(f.width(), f.height())
        src = QRectF((f.width() - side) / 2, (f.height() - side) / 2, side, side)
        p.save()
        p.setClipPath(circle)
        if mirror:   # like a mirror, the way people expect to see themselves
            p.translate(r.center().x() * 2, 0)
            p.scale(-1, 1)
        p.drawImage(r, f, src)
        p.restore()
    else:
        p.setPen(QColor(235, 235, 245, 160))
        p.setFont(QFont(family, 10))
        p.drawText(r.adjusted(16, 0, -16, 0), Qt.AlignCenter | Qt.TextWordWrap, feed.status)


class Bubble(QWidget):
    def __init__(self, island):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.isl = island
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.feed = island.cam_feed
        self.feed.changed.connect(self.update)
        self.drag, self.hover = None, False

    def cfg(self, key, default):
        return self.isl.settings.get(key, default)

    def toggle(self):
        if self.isVisible():
            self.close_bubble()
        else:
            self.open()

    def open(self):
        size = int(self.cfg("camera_size", 200))
        g = QGuiApplication.primaryScreen().availableGeometry()
        x, y = self.cfg("camera_pos", [g.right() - size - 40, g.bottom() - size - 40])
        self.setGeometry(int(x), int(y), size, size)
        self.show()
        self.feed.hold("bubble", True)

    def close_bubble(self):
        self.feed.hold("bubble", False)
        self.hide()

    # ---- drawing ----
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        draw_round(p, QRectF(self.rect()).adjusted(3, 3, -3, -3), self.feed, self.cfg("camera_mirror", True),
                   self.font().family())
        if self.hover:   # close button at the top
            c = self.close_center()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawEllipse(c, 13, 13)
            p.setPen(QPen(QColor("#f2f2f7"), 1.8, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(c + QPointF(-4.5, -4.5), c + QPointF(4.5, 4.5))
            p.drawLine(c + QPointF(4.5, -4.5), c + QPointF(-4.5, 4.5))

    def close_center(self):
        return QPointF(self.width() / 2, 22)

    # ---- input: drag to move, wheel to resize, x to close ----
    def enterEvent(self, _):
        self.hover = True
        self.update()

    def leaveEvent(self, _):
        self.hover = False
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.drag = (e.globalPosition(), QPointF(self.pos()), False)

    def mouseMoveEvent(self, e):
        if self.drag:
            start, origin, _ = self.drag
            d = e.globalPosition() - start
            if abs(d.x()) + abs(d.y()) > 3:
                self.drag = (start, origin, True)
                self.move((origin + d).toPoint())

    def mouseReleaseEvent(self, e):
        moved = self.drag and self.drag[2]
        self.drag = None
        if moved:
            self.isl.set_look_option("camera_pos", [self.x(), self.y()])
        elif (e.position() - self.close_center()).manhattanLength() < 16:
            self.close_bubble()

    def wheelEvent(self, e):
        size = max(MIN, min(MAX, self.width() + (20 if e.angleDelta().y() > 0 else -20)))
        c = self.geometry().center()
        self.setGeometry(c.x() - size // 2, c.y() - size // 2, size, size)
        self.isl.set_look_option("camera_size", size)
        self.isl.set_look_option("camera_pos", [self.x(), self.y()])

    def resize_to(self, size):
        self.isl.set_look_option("camera_size", size)
        if self.isVisible():
            c = self.geometry().center()
            self.setGeometry(c.x() - size // 2, c.y() - size // 2, size, size)
