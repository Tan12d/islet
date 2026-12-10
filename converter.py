"""
File Converter: turn images into JPG, PNG, PDF or ICO, optionally resized or squeezed to a target size.
Outputs are written next to each original (or to a chosen folder) and never overwrite: "photo (1).jpg".
Work runs on a background thread; Qt's own image readers are used (whatever formats this Qt build can read).
"""

import os
import subprocess
import threading

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMarginsF, QObject, QRectF, QSizeF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPageSize, QPainter, QPdfWriter, QPen
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout, QListWidget, QListWidgetItem, QMenu,
                               QPushButton, QSlider, QVBoxLayout, QWidget)

from drop import unique_path
from pages import SEG_CSS, PageWindow, label, line_icon, segmented

FORMATS = [("jpg", "JPG"), ("png", "PNG"), ("pdf", "PDF"), ("ico", "ICO")]
RESIZES = [("orig", "Original"), ("p75", "75%"), ("p50", "50%"), ("p25", "25%"), ("w3840", "Max 3840 px"),
           ("w2560", "Max 2560 px"), ("w1920", "Max 1920 px"), ("w1280", "Max 1280 px"), ("w1024", "Max 1024 px"),
           ("w512", "Max 512 px")]
TARGETS_KB = [50, 100, 150, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 5000]


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024


def resized(img, mode):
    if mode.startswith("p"):
        k = int(mode[1:]) / 100
        return img.scaled(max(1, int(img.width() * k)), max(1, int(img.height() * k)), Qt.KeepAspectRatio,
                          Qt.SmoothTransformation)
    if mode.startswith("w"):
        cap = int(mode[1:])
        if max(img.width(), img.height()) > cap:
            return img.scaled(cap, cap, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return img


def jpeg_bytes(img, quality):
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "JPG", quality)
    return bytes(data)


def flatten(img):
    """JPG has no transparency: put the picture on white."""
    if not img.hasAlphaChannel():
        return img
    out = QImage(img.size(), QImage.Format_RGB32)
    out.fill(QColor("white"))
    p = QPainter(out)
    p.drawImage(0, 0, img)
    p.end()
    return out


def convert_one(src, fmt, resize, mode, quality, target_kb, folder):
    """Convert one file; returns (output path, bytes written). Raises ValueError with a short reason."""
    reader = QImageReader(src)
    reader.setAutoTransform(True)   # respect phone photo rotation (EXIF)
    img = reader.read()
    if img.isNull():
        raise ValueError(reader.errorString() or "not an image this app can read")
    img = resized(img, resize)
    base = os.path.splitext(os.path.basename(src))[0]
    out = unique_path(folder or os.path.dirname(src), f"{base}.{fmt}")
    if fmt == "jpg":
        img = flatten(img)
        if mode == "target":   # highest quality that fits, by binary search
            lo, hi, best = 5, 95, None
            while lo <= hi:
                q = (lo + hi) // 2
                data = jpeg_bytes(img, q)
                if len(data) <= target_kb * 1024:
                    best, lo = data, q + 1
                else:
                    hi = q - 1
            data = best if best is not None else jpeg_bytes(img, 5)
        else:
            data = jpeg_bytes(img, quality)
        with open(out, "wb") as f:
            f.write(data)
    elif fmt == "png":
        if not img.save(out, "PNG"):
            raise ValueError("couldn't write PNG")
    elif fmt == "ico":
        if max(img.width(), img.height()) > 256:
            img = img.scaled(256, 256, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        if not img.save(out, "ICO"):
            raise ValueError("couldn't write ICO")
    else:   # pdf: one page the size of the picture
        pdf = QPdfWriter(out)
        pdf.setResolution(72)
        pdf.setPageSize(QPageSize(QSizeF(img.width(), img.height()), QPageSize.Point))
        pdf.setPageMargins(QMarginsF(0, 0, 0, 0))
        p = QPainter(pdf)
        p.drawImage(QRectF(0, 0, img.width(), img.height()), img)
        p.end()
    return out, os.path.getsize(out)


class Signals(QObject):
    done = Signal(list, list)   # [(src, out, size)], [(src, reason)]


class FileList(QListWidget):
    """The file list doubles as the drop/click target; empty, it paints its own hint."""
    pick = Signal()

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.count():
            return
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        r = self.viewport().rect()
        cx, cy = r.center().x(), r.center().y() - 12
        p.setPen(QPen(QColor("#c7c7cc"), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawArc(QRectF(cx - 9, cy - 8, 12, 12), 30 * 16, 150 * 16)
        p.drawArc(QRectF(cx - 2, cy - 11, 12, 12), 0, 160 * 16)
        p.drawLine(cx - 9, cy + 3, cx + 9, cy + 3)
        p.drawLine(cx, cy + 6, cx, cy - 3)
        p.drawLine(cx - 3, cy, cx, cy - 3)
        p.drawLine(cx + 3, cy, cx, cy - 3)
        p.setPen(QColor("#e5e5ea"))
        p.drawText(QRectF(r.left(), cy + 14, r.width(), 22), Qt.AlignCenter, "Drop files or click to add")

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        if not self.count() and e.button() == Qt.LeftButton:
            self.pick.emit()


class ConverterPage(PageWindow):
    def __init__(self, family, settings, save):
        super().__init__(family)
        self.setStyleSheet(self.styleSheet() + SEG_CSS + """
            QWidget#clear { background: transparent; }
            QLabel#capHead { color: #c7c7cc; font-size: 11px; font-weight: 600; letter-spacing: 0.5px; }
            QLabel#sub { color: #8e8e93; font-size: 12px; }
            QLabel#val { font-weight: 600; }
            QPushButton#menu { background: transparent; padding: 2px 4px; font-weight: 600; text-align: right; }
            QPushButton#menu:hover { color: #c7c7cc; }
            QPushButton#modeOn { background: transparent; padding: 0 2px; font-weight: 600; }
            QPushButton#modeOff { background: transparent; padding: 0 2px; color: #8e8e93; }
            QPushButton#go { background: #0A84FF; border-radius: 12px; padding: 6px 18px; font-weight: 600; }
            QPushButton#go:disabled { background: #1c1c1e; color: #636366; }
            QPushButton#link { background: transparent; color: #0A84FF; padding: 0 4px; font-weight: 600; }
            QFrame#vsep { background: #1f1f22; }
            QListWidget#files { border-right: none; }
            QListWidget#files::item { padding: 5px 6px; }
            QSlider { background: transparent; }
            QSlider::groove:horizontal { height: 4px; background: #3a3a3c; border-radius: 2px; }
            QSlider::sub-page:horizontal { background: #0A84FF; border-radius: 2px; }
            QSlider::handle:horizontal { background: white; width: 14px; margin: -5px 0; border-radius: 7px; }
        """)
        self.settings, self.save = settings, save
        self.cfg = settings.setdefault("converter", {"format": "jpg", "mode": "quality", "quality": 80,
                                                     "target": 5, "resize": "orig", "folder": ""})
        self.paths = []
        self.last_out = None
        self.signals = Signals()
        self.signals.done.connect(self.finished)
        self.setAcceptDrops(True)
        root = QHBoxLayout(self)
        root.setContentsMargins(8, 0, 8, 6)
        root.setSpacing(14)

        left = QVBoxLayout()
        head = QHBoxLayout()
        head.addWidget(label("FILES", "capHead"))
        head.addStretch()
        add = QPushButton()
        add.setObjectName("tool")
        add.setIcon(line_icon("plus", "#c7c7cc", 14))
        add.setToolTip("Add files")
        add.clicked.connect(self.add_files)
        head.addWidget(add)
        left.addLayout(head)
        self.list = FileList()
        self.list.setObjectName("files")
        self.list.setSelectionMode(QListWidget.ExtendedSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.list_menu)
        self.list.pick.connect(self.add_files)
        self.list.setCursor(Qt.PointingHandCursor)
        left.addWidget(self.list, 1)
        side = QWidget()
        side.setObjectName("clear")
        side.setLayout(left)
        root.addWidget(side, 1)
        line = QFrame()
        line.setObjectName("vsep")
        line.setFixedWidth(1)
        root.addWidget(line)

        right = QVBoxLayout()
        right.setSpacing(6)
        right.addWidget(label("FORMAT", "capHead"))
        right.addWidget(segmented(FORMATS, self.cfg["format"], self.set_format))
        size_head = QHBoxLayout()
        size_head.addWidget(label("SIZE", "capHead"))
        size_head.addStretch()
        self.b_quality = QPushButton("Quality")
        self.b_target = QPushButton("Target")
        self.b_quality.clicked.connect(lambda: self.set_mode("quality"))
        self.b_target.clicked.connect(lambda: self.set_mode("target"))
        size_head.addWidget(self.b_quality)
        size_head.addWidget(label("·", "sub"))
        size_head.addWidget(self.b_target)
        right.addLayout(size_head)
        sl = QHBoxLayout()
        self.slider = QSlider(Qt.Horizontal)
        self.slider.valueChanged.connect(self.slider_moved)
        sl.addWidget(self.slider, 1)
        self.value = label("", "val")
        self.value.setFixedWidth(64)
        self.value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        sl.addWidget(self.value)
        right.addLayout(sl)
        self.note = label("", "sub")
        right.addWidget(self.note)
        right.addWidget(self.sep())
        self.resize_btn = self.menu_row(right, "RESIZE", self.resize_menu)
        right.addWidget(self.sep())
        self.folder_btn = self.menu_row(right, "SAVE TO", self.folder_menu)
        right.addStretch()
        bottom = QHBoxLayout()
        self.status = label("", "sub")
        self.status.setWordWrap(True)
        bottom.addWidget(self.status, 1)
        self.show_btn = QPushButton("Show")
        self.show_btn.setObjectName("link")
        self.show_btn.clicked.connect(self.show_output)
        self.show_btn.hide()
        bottom.addWidget(self.show_btn)
        self.go = QPushButton("Convert")
        self.go.setObjectName("go")
        self.go.clicked.connect(self.convert)
        bottom.addWidget(self.go)
        right.addLayout(bottom)
        panel = QWidget()
        panel.setObjectName("clear")
        panel.setLayout(right)
        panel.setFixedWidth(400)
        root.addWidget(panel)
        self.update_controls()

    # ---- building blocks ----
    def sep(self):
        f = QFrame()
        f.setObjectName("vsep")
        f.setFixedHeight(1)
        return f

    def menu_row(self, layout, title, slot):
        row = QHBoxLayout()
        row.addWidget(label(title, "capHead"))
        row.addStretch()
        b = QPushButton()
        b.setObjectName("menu")
        b.setLayoutDirection(Qt.RightToLeft)   # chevron after the text
        b.setIcon(line_icon("down", "#8e8e93", 12))
        b.clicked.connect(slot)
        row.addWidget(b)
        layout.addLayout(row)
        return b

    # ---- options ----
    def set_format(self, fmt):
        self.cfg["format"] = fmt
        self.save(self.settings)
        self.update_controls()

    def set_mode(self, mode):
        if self.cfg["format"] != "jpg":
            return
        self.cfg["mode"] = mode
        self.save(self.settings)
        self.update_controls()

    def slider_moved(self, v):
        if self.cfg["mode"] == "target" and self.cfg["format"] == "jpg":
            self.cfg["target"] = v
        else:
            self.cfg["quality"] = v
        self.save(self.settings)
        self.update_value()

    def update_value(self):
        if self.cfg["format"] != "jpg":
            self.value.setText("—")
        elif self.cfg["mode"] == "target":
            kb = TARGETS_KB[self.cfg["target"]]
            self.value.setText(f"{kb} KB" if kb < 1000 else f"{kb / 1000:g} MB")
        else:
            self.value.setText(f"{self.cfg['quality']}%")

    def update_controls(self):
        fmt, mode = self.cfg["format"], self.cfg["mode"]
        lossy = fmt == "jpg"
        target = lossy and mode == "target"
        self.b_quality.setObjectName("modeOn" if not target else "modeOff")
        self.b_target.setObjectName("modeOn" if target else "modeOff")
        for b in (self.b_quality, self.b_target):
            b.setEnabled(lossy)
            b.style().unpolish(b)
            b.style().polish(b)
        self.slider.blockSignals(True)
        if target:
            self.slider.setRange(0, len(TARGETS_KB) - 1)
            self.slider.setValue(self.cfg["target"])
        else:
            self.slider.setRange(10, 100)
            self.slider.setValue(self.cfg["quality"])
        self.slider.blockSignals(False)
        self.slider.setEnabled(lossy)
        self.update_value()
        notes = {"png": "PNG is lossless: use Resize to make files smaller",
                 "pdf": "One PDF page per picture, at full quality",
                 "ico": "Icons are at most 256 × 256"}
        self.note.setText(notes.get(fmt, 'Saved next to each original · never overwrites (adds "(1)")')
                          if not self.cfg["folder"] else notes.get(fmt, "Never overwrites (adds \"(1)\")"))
        self.resize_btn.setText(dict(RESIZES).get(self.cfg["resize"], "Original"))
        folder = self.cfg["folder"]
        self.folder_btn.setText(os.path.basename(folder.rstrip("\\/")) or folder if folder else "Same folder")
        self.folder_btn.setToolTip(folder or "Next to each original")
        n = len(self.paths)
        self.go.setEnabled(n > 0)
        if not n:
            self.status.setText("Add files first")
            self.show_btn.hide()
        elif not self.status.property("result"):
            self.status.setText(f"{n} file{'s' * (n != 1)} · {human(sum(self.size_of(p) for p in self.paths))}")

    @staticmethod
    def size_of(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    def resize_menu(self):
        m = QMenu(self)
        for key, text in RESIZES:
            a = m.addAction(text, lambda k=key: self.set_cfg("resize", k))
            a.setCheckable(True)
            a.setChecked(key == self.cfg["resize"])
        m.exec(self.resize_btn.mapToGlobal(self.resize_btn.rect().bottomLeft()))

    def folder_menu(self):
        m = QMenu(self)
        m.addAction("Same folder", lambda: self.set_cfg("folder", ""))
        m.addAction("Choose folder…", self.choose_folder)
        m.exec(self.folder_btn.mapToGlobal(self.folder_btn.rect().bottomLeft()))

    def choose_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Save converted files to", self.cfg["folder"] or
                                             os.path.expanduser("~"))
        if d:
            self.set_cfg("folder", d)

    def set_cfg(self, key, value):
        self.cfg[key] = value
        self.save(self.settings)
        self.update_controls()

    # ---- files ----
    def add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Pictures to convert", "",
                                                "Images (*.jpg *.jpeg *.png *.webp *.bmp *.gif *.tif *.tiff *.ico);;All files (*)")
        self.add(paths)

    def add(self, paths):
        for p in paths:
            if os.path.isfile(p) and p not in self.paths:
                self.paths.append(p)
                it = QListWidgetItem(f"{os.path.basename(p)}    {human(self.size_of(p))}")
                it.setToolTip(p)
                it.setData(Qt.UserRole, p)
                self.list.addItem(it)
        self.status.setProperty("result", False)
        self.update_controls()

    def list_menu(self, pos):
        if not self.list.count():
            return
        m = QMenu(self)
        if self.list.selectedItems():
            m.addAction("Remove", self.remove_selected)
        m.addAction("Clear all", self.clear)
        m.exec(self.list.viewport().mapToGlobal(pos))

    def remove_selected(self):
        for it in self.list.selectedItems():
            self.paths.remove(it.data(Qt.UserRole))
            self.list.takeItem(self.list.row(it))
        self.update_controls()

    def clear(self):
        self.paths.clear()
        self.list.clear()
        self.status.setProperty("result", False)
        self.update_controls()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Delete:
            self.remove_selected()
        else:
            super().keyPressEvent(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

    # ---- converting ----
    def convert(self):
        if not self.paths:
            return
        c = dict(self.cfg)
        jobs = list(self.paths)
        self.go.setEnabled(False)
        self.status.setText(f"Converting {len(jobs)}…")
        self.show_btn.hide()

        def work():
            ok, bad = [], []
            for src in jobs:
                try:
                    out, size = convert_one(src, c["format"], c["resize"], c["mode"], c["quality"],
                                            TARGETS_KB[c["target"]], c["folder"])
                    ok.append((src, out, size))
                except (ValueError, OSError) as exc:
                    bad.append((src, str(exc)))
            self.signals.done.emit(ok, bad)
        threading.Thread(target=work, daemon=True).start()

    def finished(self, ok, bad):
        self.go.setEnabled(True)
        self.status.setProperty("result", True)
        parts = []
        if ok:
            before = sum(self.size_of(s) for s, _, _ in ok)
            after = sum(sz for _, _, sz in ok)
            parts.append(f"Converted {len(ok)} · {human(after)}" +
                         (f" ({round(100 - after * 100 / before)}% smaller)" if before and after < before else ""))
            self.last_out = ok[0][1]
            self.show_btn.show()
        if bad:
            parts.append(f"{len(bad)} failed: {os.path.basename(bad[0][0])} ({bad[0][1]})")
        self.status.setText(" · ".join(parts))

    def show_output(self):
        if self.last_out and os.path.exists(self.last_out):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(self.last_out)])

    def refresh(self):
        self.update_controls()
