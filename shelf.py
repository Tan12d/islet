"""
File Shelf page: named shelves of parked files. Drop files on it, paste images or text with Ctrl+V,
drag files back out, double-click to open. The shelves themselves live in Islet's settings (island.shelves).
"""

import os
import time

from PySide6.QtCore import QMimeData, QPointF, QRectF, QSize, Qt, QUrl
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QImage, QKeySequence, QLinearGradient, QPainter,
                           QPainterPath, QPen, QRadialGradient, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QListView,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QStackedLayout,
                               QVBoxLayout, QWidget)

from pages import PageWindow, label, line_icon

IMAGES = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")
VIDEOS = (".mp4", ".mov", ".mkv", ".avi", ".webm", ".wmv", ".m4v")
AUDIO = (".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".wma", ".opus")
# documents: extensions -> (label colour, page colour)
DOCS = [((".pdf",), "#E5484D", "#F6D5D2"), ((".zip", ".rar", ".7z", ".tar", ".gz"), "#C9952B", "#F1E3C4"),
        ((".doc", ".docx", ".rtf", ".odt"), "#2F6FE4", "#D6E2F8"), ((".xls", ".xlsx", ".csv", ".ods"), "#25A55F", "#D3EFDD"),
        ((".ppt", ".pptx", ".key", ".odp"), "#E8772E", "#F8DEC9"), ((".txt", ".md", ".log"), "#8E8E93", "#E9E9EC"),
        ((".py", ".js", ".ts", ".html", ".css", ".json", ".cpp", ".c", ".java", ".go", ".rs"), "#8E5BE8", "#E3D8F8"),
        ((".exe", ".msi", ".bat", ".ps1"), "#1FA3A3", "#CFEDED")]


def file_tile(path, px):
    """A drawn icon for a shelf file, by type: framed photo, film strip, record, folder or a labelled page."""
    img = QImage(px, px, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
    p.scale(px / 64, px / 64)   # drawn on a 64 x 64 grid
    ext = os.path.splitext(path)[1].lower()
    photo = QImage(path) if ext in IMAGES else QImage()
    shadow = lambda r, rad: (p.setPen(Qt.NoPen), p.setBrush(QColor(0, 0, 0, 70)), p.drawRoundedRect(r.translated(0, 2), rad, rad))
    if os.path.isdir(path):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#3A8DDE"))
        p.drawRoundedRect(QRectF(6, 12, 24, 12), 3, 3)
        g = QLinearGradient(0, 16, 0, 54)
        g.setColorAt(0, QColor("#6FB6F5"))
        g.setColorAt(1, QColor("#3F92E2"))
        p.setBrush(g)
        p.drawRoundedRect(QRectF(6, 17, 52, 36), 5, 5)
    elif not photo.isNull():   # photo in a white frame, a little tilted
        p.translate(32, 32)
        p.rotate(-4)
        p.translate(-32, -32)
        frame = QRectF(9, 8, 46, 50)
        shadow(frame, 4)
        p.setBrush(QColor("#FAFAF7"))
        p.drawRoundedRect(frame, 4, 4)
        win = QRectF(13, 12, 38, 36)
        k = max(win.width() / photo.width(), win.height() / photo.height())
        src = QRectF((photo.width() - win.width() / k) / 2, (photo.height() - win.height() / k) / 2,
                     win.width() / k, win.height() / k)
        p.drawImage(win, photo, src)
    elif ext in VIDEOS:   # film strip with a play button
        strip = QRectF(4, 12, 56, 40)
        shadow(strip, 7)
        p.setBrush(QColor("#1C1C22"))
        p.drawRoundedRect(strip, 7, 7)
        g = QLinearGradient(0, 18, 0, 46)
        g.setColorAt(0, QColor("#4F8DFF"))
        g.setColorAt(1, QColor("#2D5BE0"))
        p.setBrush(g)
        p.drawRoundedRect(QRectF(9, 18, 46, 28), 3, 3)
        p.setBrush(QColor(255, 255, 255, 200))
        for n in range(6):
            x = 8 + n * 9
            p.drawRoundedRect(QRectF(x, 13.5, 5, 3), 1, 1)
            p.drawRoundedRect(QRectF(x, 47.5, 5, 3), 1, 1)
        p.setBrush(QColor("#173B9C"))
        p.drawEllipse(QPointF(32, 32), 9, 9)
        p.setBrush(QColor("#FFFFFF"))
        tri = QPainterPath(QPointF(29.5, 27.5))
        tri.lineTo(37, 32)
        tri.lineTo(29.5, 36.5)
        tri.closeSubpath()
        p.drawPath(tri)
    elif ext in AUDIO:   # a record
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 70))
        p.drawEllipse(QPointF(32, 34), 27, 27)
        g = QRadialGradient(QPointF(26, 26), 34)
        g.setColorAt(0, QColor("#3A3A40"))
        g.setColorAt(1, QColor("#0E0E10"))
        p.setBrush(g)
        p.drawEllipse(QPointF(32, 32), 27, 27)
        p.setBrush(Qt.NoBrush)
        for r in (23, 19.5, 16):
            p.setPen(QPen(QColor(255, 255, 255, 18), 0.8))
            p.drawEllipse(QPointF(32, 32), r, r)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FF3B5C"))
        p.drawEllipse(QPointF(32, 32), 9, 9)
        p.setBrush(QColor("#1C1C22"))
        p.drawEllipse(QPointF(32, 32), 2.2, 2.2)
    else:   # a page with a folded corner and a coloured label
        label_c, page_c = next(((lc, pc) for exts, lc, pc in DOCS if ext in exts), ("#8E8E93", "#E9E9EC"))
        page = QPainterPath(QPointF(12, 5))
        page.lineTo(40, 5)
        page.lineTo(53, 18)
        page.lineTo(53, 57)
        page.quadTo(53, 60, 50, 60)
        page.lineTo(14, 60)
        page.quadTo(11, 60, 11, 57)
        page.lineTo(11, 8)
        page.quadTo(11, 5, 14, 5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 70))
        p.drawPath(page.translated(0, 2))
        p.setBrush(QColor(page_c))
        p.drawPath(page)
        fold = QPainterPath(QPointF(40, 5))
        fold.lineTo(40, 15)
        fold.quadTo(40, 18, 43, 18)
        fold.lineTo(53, 18)
        fold.closeSubpath()
        p.setBrush(QColor(page_c).darker(118))
        p.drawPath(fold)
        p.setBrush(QColor(label_c))
        band = QRectF(7, 36, 42, 15)
        p.drawRoundedRect(band, 3, 3)
        text = (ext[1:] or "FILE").upper()[:4]
        f = QFont("Segoe UI", 1, QFont.Bold)
        f.setPixelSize(10 if len(text) <= 3 else 8)
        p.setFont(f)
        p.setPen(QColor("#FFFFFF"))
        p.drawText(band, Qt.AlignCenter, text)
    p.end()
    return img


SORTS = [("recent", "Recent"), ("name", "Name"), ("type", "Type"), ("size", "Size")]
MENU_CSS = ("QMenu { background: #1c1c1e; border: 1px solid #2c2c2e; border-radius: 8px; padding: 4px; }"
            "QMenu::item { padding: 5px 16px 5px 12px; border-radius: 5px; color: white; }"
            "QMenu::item:selected { background: #2c2c2e; }")


class FileGrid(QListWidget):
    """Icon grid whose items drag out as real files."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)
        self.setMovement(QListView.Static)
        self.setIconSize(QSize(56, 56))
        self.setGridSize(QSize(104, 96))
        self.setWordWrap(False)
        self.setTextElideMode(Qt.ElideMiddle)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def mimeData(self, items):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(i.data(Qt.UserRole)) for i in items])
        return mime

    def supportedDragActions(self):
        return Qt.CopyAction | Qt.MoveAction

    def startDrag(self, actions):
        paths = [i.data(Qt.UserRole) for i in self.selectedItems()]
        super().startDrag(actions)
        self.page.dragged_out(paths)


class ShelfPage(PageWindow):
    def __init__(self, family, island, folder):
        super().__init__(family)
        self.island = island
        self.folder = folder   # where pasted images and text are saved as files
        self.sort = "recent"
        self.setAcceptDrops(True)
        root = QHBoxLayout(self)
        root.setContentsMargins(10, 2, 14, 8)
        root.setSpacing(14)

        # shelves
        left = QVBoxLayout()
        left.setSpacing(4)
        head = label("SHELVES", "group")
        head.setContentsMargins(8, 4, 0, 2)
        left.addWidget(head)
        self.shelves = QListWidget()
        self.shelves.setObjectName("shelves")
        self.shelves.setIconSize(QSize(16, 16))
        self.shelves.setContextMenuPolicy(Qt.CustomContextMenu)
        self.shelves.customContextMenuRequested.connect(self.shelf_menu)
        self.shelves.currentRowChanged.connect(self.pick_shelf)
        left.addWidget(self.shelves, 1)
        line = QFrame()
        line.setObjectName("vsep")
        line.setFixedHeight(1)
        left.addWidget(line)
        new = QPushButton("  New shelf")
        new.setObjectName("newShelf")
        new.setIcon(line_icon("plus", "#bbbbbb", 14))
        new.clicked.connect(self.new_shelf)
        left.addWidget(new)
        side = QWidget()
        side.setLayout(left)
        side.setFixedWidth(180)
        root.addWidget(side)
        from pages import vsep
        root.addWidget(vsep())

        # files
        right = QVBoxLayout()
        right.setSpacing(8)
        bar = QHBoxLayout()
        self.name = label("", "shelfName")
        self.count = label("", "dim")
        bar.addWidget(self.name)
        bar.addSpacing(6)
        bar.addWidget(self.count)
        bar.addStretch()
        self.sort_btn = QPushButton("Recent  ▾")
        self.sort_btn.setObjectName("tool")
        menu = QMenu(self.sort_btn)
        menu.setStyleSheet(MENU_CSS)
        for key, text in SORTS:
            menu.addAction(text, lambda k=key, t=text: self.set_sort(k, t))
        self.sort_btn.setMenu(menu)
        self.sort_btn.setStyleSheet("QPushButton::menu-indicator { width: 0; }")
        bar.addWidget(self.sort_btn)
        self.select_btn = QPushButton("Select")
        self.select_btn.setObjectName("tool")
        self.select_btn.setCheckable(True)
        self.select_btn.toggled.connect(self.toggle_select)
        bar.addWidget(self.select_btn)
        self.copy_btn = QPushButton("Copy all")
        self.copy_btn.setObjectName("tool")
        self.copy_btn.clicked.connect(self.copy_files)
        bar.addWidget(self.copy_btn)
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.setObjectName("tool")
        self.clear_btn.clicked.connect(self.clear_or_remove)
        bar.addWidget(self.clear_btn)
        right.addLayout(bar)

        self.zone = QFrame()
        self.zone.setObjectName("dropzone")
        self.stack = QStackedLayout(self.zone)
        empty = QWidget()
        el = QHBoxLayout(empty)
        el.addStretch()
        self.empty_text = label("", "dim")
        el.addWidget(self.empty_text)
        el.addSpacing(10)
        bar_sep = QFrame()
        bar_sep.setObjectName("vsep")
        bar_sep.setFixedSize(1, 16)
        el.addWidget(bar_sep)
        choose = QPushButton("Choose files")
        choose.setObjectName("tool")
        choose.clicked.connect(self.choose_files)
        el.addWidget(choose)
        el.addStretch()
        self.stack.addWidget(empty)
        self.grid = FileGrid(self)
        self.grid.itemDoubleClicked.connect(lambda it: os.startfile(it.data(Qt.UserRole)))
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.file_menu)
        self.stack.addWidget(self.grid)
        right.addWidget(self.zone, 1)
        root.addLayout(right, 1)

        QShortcut(QKeySequence.Paste, self, self.paste)
        QShortcut(QKeySequence.Delete, self.grid, self.remove_selected)
        self.setStyleSheet(self.styleSheet() + """
            QLabel#group { color: #8e8e93; font-size: 11px; font-weight: 600; }
            QLabel#shelfName { font-size: 15px; font-weight: 600; }
            QListWidget#shelves::item { padding: 7px 8px; border-radius: 10px; }
            QListWidget#shelves::item:selected { background: #1c1c1e; }
            QPushButton#newShelf { background: transparent; text-align: left; color: #ddd; padding: 6px 8px; }
            QPushButton#newShelf:hover { background: #161618; }
            QFrame#dropzone { border: 1px dashed #3a3a3c; border-radius: 12px; }
            QFrame#dropzone[hover="true"] { border: 1px dashed #0A84FF; background: #07101c; }
        """)

    # ---- shelves ----
    def refresh(self):
        isl = self.island
        self.shelves.blockSignals(True)
        self.shelves.clear()
        for s in isl.shelves:
            it = QListWidgetItem(line_icon("folder", "#e5e5ea", 16), s["name"])
            self.shelves.addItem(it)
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 8, 0)
            h.addStretch()
            n = label(str(len(s["items"])), "dim")
            n.setAttribute(Qt.WA_TransparentForMouseEvents)
            h.addWidget(n)
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
            w.setStyleSheet("background: transparent;")   # don't hide the shelf name under the count
            self.shelves.setItemWidget(it, w)
        self.shelves.setCurrentRow(isl.shelf_index)
        self.shelves.blockSignals(False)
        self.fill()

    def pick_shelf(self, row):
        if 0 <= row < len(self.island.shelves):
            self.island.select_shelf(row)
            self.fill()

    def new_shelf(self):
        name, ok = QInputDialog.getText(self, "New shelf", "Name:", text=f"Shelf {len(self.island.shelves) + 1}")
        if ok and name.strip():
            self.island.shelves.append({"name": name.strip()[:30], "items": []})
            self.island.select_shelf(len(self.island.shelves) - 1)
            self.refresh()

    def shelf_menu(self, pos):
        row = self.shelves.indexAt(pos).row()
        if row < 0:
            return
        isl = self.island
        menu = QMenu(self)
        menu.setStyleSheet(MENU_CSS)
        menu.addAction("Rename…", lambda: self.rename_shelf(row))
        if len(isl.shelves) > 1:
            menu.addAction("Delete shelf", lambda: self.delete_shelf(row))
        menu.exec(self.shelves.mapToGlobal(pos))

    def rename_shelf(self, row):
        s = self.island.shelves[row]
        name, ok = QInputDialog.getText(self, "Rename shelf", "Name:", text=s["name"])
        if ok and name.strip():
            s["name"] = name.strip()[:30]
            self.island.save_shelf()
            self.refresh()

    def delete_shelf(self, row):
        s = self.island.shelves[row]
        if s["items"] and QMessageBox.question(self, "Delete shelf", f"Delete “{s['name']}”? The files themselves "
                                               "stay where they are.") != QMessageBox.Yes:
            return
        self.island.shelves.pop(row)
        self.island.select_shelf(min(self.island.shelf_index, len(self.island.shelves) - 1))
        self.refresh()

    # ---- files ----
    def ordered(self):
        items = [p for p in self.island.shelf if os.path.exists(p)]
        if self.sort == "recent":
            return items[::-1]
        if self.sort == "name":
            return sorted(items, key=lambda p: os.path.basename(p).lower())
        if self.sort == "type":
            return sorted(items, key=lambda p: (os.path.splitext(p)[1].lower(), os.path.basename(p).lower()))
        return sorted(items, key=lambda p: -os.path.getsize(p) if os.path.isfile(p) else 0)

    def fill(self):
        isl = self.island
        shelf = isl.shelves[isl.shelf_index]
        self.name.setText(shelf["name"])
        n = len(isl.shelf)
        self.count.setText(f"{n} file{'s' if n != 1 else ''}" if n else "Empty")
        self.empty_text.setText(f"Nothing on {shelf['name']} yet · drop files or paste with Ctrl+V")
        self.grid.clear()
        for path in self.ordered():
            it = QListWidgetItem(isl.shelf_icon(path, 56), os.path.basename(path) or path)
            it.setData(Qt.UserRole, path)
            it.setToolTip(path)
            self.grid.addItem(it)
        self.stack.setCurrentIndex(1 if n else 0)
        for b in (self.copy_btn, self.clear_btn, self.select_btn, self.sort_btn):
            b.setEnabled(bool(n))
        row = self.shelves.currentRow()
        if 0 <= row < self.shelves.count():   # keep the count next to the shelf name current
            w = self.shelves.itemWidget(self.shelves.item(row))
            if w is not None:
                w.findChild(type(self.empty_text)).setText(str(n))

    def set_sort(self, key, text):
        self.sort = key
        self.sort_btn.setText(text + "  ▾")
        self.fill()

    def toggle_select(self, on):
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection if on else QAbstractItemView.SingleSelection)
        self.grid.clearSelection()
        self.copy_btn.setText("Copy" if on else "Copy all")
        self.clear_btn.setText("Remove" if on else "Clear")

    def targets(self):
        if self.select_btn.isChecked():
            return [i.data(Qt.UserRole) for i in self.grid.selectedItems()]
        return self.ordered()

    def copy_files(self):
        paths = self.targets()
        if paths:
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
            QGuiApplication.clipboard().setMimeData(mime)

    def clear_or_remove(self):
        if self.select_btn.isChecked():
            self.remove_selected()
        else:
            for p in list(self.island.shelf):
                self.forget(p)
            self.island.save_shelf()
            self.fill()

    def remove_selected(self):
        for i in self.grid.selectedItems():
            self.forget(i.data(Qt.UserRole))
        self.island.save_shelf()
        self.fill()

    def forget(self, path):
        self.island.remove_from_shelf(path)
        if os.path.dirname(path) == self.folder:   # a pasted image or text: Islet made it, so remove the file too
            try:
                os.remove(path)
            except OSError:
                pass

    def file_menu(self, pos):
        it = self.grid.itemAt(pos)
        if it is None:
            return
        path = it.data(Qt.UserRole)
        menu = QMenu(self)
        menu.setStyleSheet(MENU_CSS)
        menu.addAction("Open", lambda: os.startfile(path))
        menu.addAction("Show in folder", lambda: __import__("subprocess").Popen(["explorer", "/select,", path]))
        menu.addAction("Remove from shelf", lambda: (self.forget(path), self.island.save_shelf(), self.fill()))
        menu.exec(self.grid.mapToGlobal(pos))

    def dragged_out(self, paths):
        if self.island.settings.get("shelf_remove_on_drag"):
            for p in paths:
                self.island.remove_from_shelf(p)
        self.fill()

    def add(self, paths):
        if self.island.add_to_shelf(paths):
            self.fill()

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add files to the shelf")
        self.add(paths)

    def save_snippet(self, mime):
        """Pasted or dropped images and text become files in the shelf folder."""
        os.makedirs(self.folder, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H.%M.%S")
        if mime.hasImage():
            img = QGuiApplication.clipboard().image() if mime is QGuiApplication.clipboard().mimeData() \
                else mime.imageData()
            path = os.path.join(self.folder, f"Image {stamp}.png")
            if img is not None and not img.isNull() and img.save(path, "PNG"):
                return path
        elif mime.hasText() and mime.text().strip():
            path = os.path.join(self.folder, f"Text {stamp}.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write(mime.text())
            return path
        return None

    def paste(self):
        mime = QGuiApplication.clipboard().mimeData()
        if mime is None:
            return
        if mime.hasUrls() and all(u.isLocalFile() for u in mime.urls()):
            self.add([u.toLocalFile() for u in mime.urls()])
        else:
            path = self.save_snippet(mime)
            if path:
                self.add([path])

    def set_hover(self, on):
        self.zone.setProperty("hover", on)
        self.zone.style().unpolish(self.zone)
        self.zone.style().polish(self.zone)

    def dragEnterEvent(self, e):
        m = e.mimeData()
        if m.hasUrls() or m.hasImage() or m.hasText():
            e.acceptProposedAction()
            self.set_hover(True)

    def dragLeaveEvent(self, e):
        self.set_hover(False)

    def dropEvent(self, e):
        self.set_hover(False)
        m = e.mimeData()
        if m.hasUrls() and any(u.isLocalFile() for u in m.urls()):
            self.add([u.toLocalFile() for u in m.urls() if u.isLocalFile()])
        else:
            path = self.save_snippet(m)
            if path:
                self.add([path])
        e.acceptProposedAction()
