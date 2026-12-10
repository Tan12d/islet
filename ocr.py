"""Screen text: drag a box over the frozen screen and Windows' own OCR reads the text in it."""
import asyncio

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QCursor, QFont, QGuiApplication, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget


def recognize(img: QImage) -> str:
    """Text in the picture, lines kept, using the languages set up in Windows. Blocking: call it off the UI thread."""
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    img = img.convertToFormat(QImage.Format_ARGB32)   # BGRA in memory, what Windows wants
    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise RuntimeError("No OCR language installed in Windows")
    if max(img.width(), img.height()) > OcrEngine.max_image_dimension:
        img = img.scaled(OcrEngine.max_image_dimension, OcrEngine.max_image_dimension, Qt.KeepAspectRatio,
                         Qt.SmoothTransformation)
    elif img.height() < 40:   # tiny text reads better a bit bigger
        img = img.scaledToHeight(img.height() * 2, Qt.SmoothTransformation)
    w = DataWriter()
    w.write_bytes(bytes(img.constBits())[:img.sizeInBytes()])
    bmp = SoftwareBitmap.create_copy_from_buffer(w.detach_buffer(), BitmapPixelFormat.BGRA8, img.width(), img.height())
    result = asyncio.run(_read(engine, bmp))
    return "\n".join(line.text for line in result.lines)


async def _read(engine, bmp):
    return await engine.recognize_async(bmp)


class Snip(QWidget):
    """The screen under the pointer, frozen and dimmed; drag a box and let go to read it. Esc cancels."""

    def __init__(self, on_done):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.on_done = on_done
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self.shot = screen.grabWindow(0)
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CrossCursor)
        self.start = self.sel = None

    def go(self):
        self.show()
        self.raise_()
        self.activateWindow()

    def paintEvent(self, _):
        p = QPainter(self)
        p.drawPixmap(self.rect(), self.shot)
        dim = QPainterPath()
        dim.addRect(QRectF(self.rect()))
        if self.sel:
            hole = QPainterPath()
            hole.addRoundedRect(self.sel, 6, 6)
            dim = dim.subtracted(hole)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillPath(dim, QColor(0, 0, 0, 110))
        if self.sel:
            p.setPen(QPen(QColor(255, 255, 255, 230), 1.5))
            p.drawRoundedRect(self.sel, 6, 6)
        else:   # hint pill at the top
            f = QFont(self.font())
            f.setPixelSize(14)
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
            text = "Drag over the text you want to copy   ·   Esc cancels"
            w = p.fontMetrics().horizontalAdvance(text) + 40
            pill = QRectF(self.width() / 2 - w / 2, 70, w, 38)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 220))
            p.drawRoundedRect(pill, 19, 19)
            p.setPen(QColor("#f2f2f7"))
            p.drawText(pill, Qt.AlignCenter, text)

    def mousePressEvent(self, e):
        self.start, self.sel = e.position(), None

    def mouseMoveEvent(self, e):
        if self.start is not None:
            self.sel = QRectF(self.start, e.position()).normalized()
            self.update()

    def mouseReleaseEvent(self, e):
        sel, self.start = self.sel, None
        self.close()
        if sel and sel.width() > 6 and sel.height() > 6:
            k = self.shot.devicePixelRatio()
            r = QRect(int(sel.x() * k), int(sel.y() * k), int(sel.width() * k), int(sel.height() * k))
            self.on_done(self.shot.copy(r).toImage())

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()


if __name__ == "__main__":   # self-check: render known text, read it back
    import sys
    from PySide6.QtWidgets import QApplication
    app = QApplication(sys.argv)
    img = QImage(520, 90, QImage.Format_ARGB32)
    img.fill(QColor("white"))
    p = QPainter(img)
    f = QFont("Segoe UI")
    f.setPixelSize(34)
    p.setFont(f)
    p.setPen(QColor("black"))
    p.drawText(QPointF(16, 58), "Islet reads 12345 text")
    p.end()
    got = recognize(img)
    assert "12345" in got and "Islet" in got, got
    print("ocr ok:", got)
