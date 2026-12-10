"""
Calendar page: an Agenda view (week strip, the coming days' events, your reminders) and a Month view (grid with
dots on busy days, the selected day's events and what's up next). The island header holds the month title, the
‹ › arrows, the Agenda/Month switch, + (new event) and ··· (more); it calls header_action() here.
Your own events live in settings["local_events"], reminders in settings["reminders"].
"""

import time
import uuid

from PySide6.QtCore import QDate, QDateTime, QLocale, QPointF, QRectF, QSize, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QPainter
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMenu, QPushButton, QStackedLayout, QTimeEdit, QVBoxLayout, QWidget)

import pages
from pages import PageWindow, label, line_icon, open_url

DURATIONS = [(15, "15 min"), (30, "30 min"), (45, "45 min"), (60, "1 hour"), (90, "1.5 hours"), (120, "2 hours")]


def day_of(ts):
    return QDateTime.fromSecsSinceEpoch(int(ts)).date()


def events_on(events, day):
    """Events that touch the given QDate (all-day events end at midnight, so the end is exclusive)."""
    start = QDateTime(day, QTime(0, 0)).toSecsSinceEpoch()
    end = start + 86400
    return [e for e in events if e["start"] < end and e["end"] > start]


def first_day():
    return QLocale.system().firstDayOfWeek().value   # 1 = Monday ... 7 = Sunday


def clear(layout):
    while layout.count():
        it = layout.takeAt(0)
        if it.widget():
            it.widget().deleteLater()
        elif it.layout():
            clear(it.layout())


def day_cell(p, r, today, selected, hover):
    """Shared look: today = tinted cell + accent circle, selected = soft cell."""
    acc = QColor(pages.ACCENT)
    p.setPen(Qt.NoPen)
    if today:
        tint = QColor(acc)
        tint.setAlpha(42)
        p.setBrush(tint)
        p.drawRoundedRect(r, 10, 10)
    elif selected:
        p.setBrush(QColor(255, 255, 255, 22))
        p.drawRoundedRect(r, 10, 10)
    elif hover:
        p.setBrush(QColor(255, 255, 255, 10))
        p.drawRoundedRect(r, 10, 10)


class WeekStrip(QWidget):
    picked = Signal(QDate)

    def __init__(self, family, page):
        super().__init__()
        self.family, self.page = family, page
        self.setFixedHeight(48)
        self.setMouseTracking(True)
        self.hover = None

    def start_day(self):
        sel = self.page.selected
        return sel.addDays(-((sel.dayOfWeek() - first_day()) % 7))

    def cell(self, k):
        w = self.width() / 7
        return QRectF(k * w + 3, 0, w - 6, self.height())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = QFont(self.family)
        start, today = self.start_day(), QDate.currentDate()
        for k in range(7):
            day, r = start.addDays(k), self.cell(k)
            day_cell(p, r, day == today, day == self.page.selected, self.hover == k)
            f.setPixelSize(11)
            f.setWeight(QFont.Normal)
            p.setFont(f)
            p.setPen(QColor(255, 255, 255) if day == today else QColor(142, 142, 147))
            p.drawText(QRectF(r.left(), 4, r.width(), 16), Qt.AlignCenter, QLocale.system().dayName(day.dayOfWeek(), QLocale.ShortFormat))
            f.setPixelSize(13)
            f.setWeight(QFont.DemiBold if day == today else QFont.Normal)
            p.setFont(f)
            num = QRectF(r.center().x() - 11, 21, 22, 22)
            if day == today:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(pages.ACCENT))
                p.drawEllipse(num)
            p.setPen(QColor(255, 255, 255))
            p.drawText(num, Qt.AlignCenter, str(day.day()))

    def index_at(self, pos):
        k = int(pos.x() // (self.width() / 7))
        return k if 0 <= k < 7 else None

    def mouseMoveEvent(self, e):
        k = self.index_at(e.position())
        if k != self.hover:
            self.hover = k
            self.update()

    def leaveEvent(self, _):
        self.hover = None
        self.update()

    def mousePressEvent(self, e):
        k = self.index_at(e.position())
        if k is not None:
            self.picked.emit(self.start_day().addDays(k))


class MonthView(QWidget):
    picked = Signal(QDate)
    moved = Signal()           # shown month changed (arrows / wheel)

    def __init__(self, family, page=None):
        super().__init__()
        self.family, self.page = family, page
        self.month = QDate.currentDate().addDays(1 - QDate.currentDate().day())
        self._selected = QDate.currentDate()
        self.busy = set()          # dates (as julian days) that have events
        self.setMouseTracking(True)
        self.hover = None
        self.first = first_day()

    @property
    def selected(self):
        return self.page.selected if self.page else self._selected

    @selected.setter
    def selected(self, day):
        if self.page:
            self.page.selected = day
        else:
            self._selected = day

    def start_day(self):
        back = (self.month.dayOfWeek() - self.first) % 7
        return self.month.addDays(-back)

    def cell(self, i):
        w, top = self.width() / 7, 22
        h = (self.height() - top) / 6
        return QRectF((i % 7) * w, top + (i // 7) * h, w, h)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = QFont(self.family)
        f.setPixelSize(11)
        p.setFont(f)
        p.setPen(QColor(142, 142, 147))
        w = self.width() / 7
        for k in range(7):
            name = QLocale.system().dayName((self.first - 1 + k) % 7 + 1, QLocale.ShortFormat)[:1]
            p.drawText(QRectF(k * w, 0, w, 18), Qt.AlignCenter, name)
        f.setPixelSize(13)
        start, today = self.start_day(), QDate.currentDate()
        for i in range(42):
            day = start.addDays(i)
            r = self.cell(i)
            c = r.center()
            day_cell(p, r.adjusted(3, 1, -3, -1), day == today, day == self.selected, self.hover == i)
            num = QRectF(c.x() - 12, c.y() - 14, 24, 24)
            f.setWeight(QFont.DemiBold if day == today else QFont.Normal)
            p.setFont(f)
            if day == today:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(pages.ACCENT))
                p.drawEllipse(num)
            in_month = day.month() == self.month.month()
            p.setPen(QColor(255, 255, 255) if in_month or day == today else QColor(80, 80, 84))
            p.drawText(num, Qt.AlignCenter, str(day.day()))
            if day.toJulianDay() in self.busy:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(142, 142, 147) if in_month else QColor(70, 70, 74))
                p.drawEllipse(QPointF(c.x(), num.bottom() + 4), 2, 2)

    def index_at(self, pos):
        for i in range(42):
            if self.cell(i).contains(pos):
                return i
        return None

    def mouseMoveEvent(self, e):
        i = self.index_at(e.position())
        if i != self.hover:
            self.hover = i
            self.update()

    def leaveEvent(self, _):
        self.hover = None
        self.update()

    def mousePressEvent(self, e):
        i = self.index_at(e.position())
        if i is not None:
            day = self.start_day().addDays(i)
            if day.month() != self.month.month():
                self.month = day.addDays(1 - day.day())
            self.selected = day
            self.update()
            self.picked.emit(day)

    def wheelEvent(self, e):
        self.step(-1 if e.angleDelta().y() > 0 else 1)

    def step(self, months):
        self.month = self.month.addMonths(months)
        self.update()
        self.moved.emit()


def span_text(island, e):
    if e["all_day"]:
        return "All day"
    fmt = QLocale.system().timeFormat(QLocale.ShortFormat)
    return QDateTime.fromSecsSinceEpoch(int(e["start"])).time().toString(fmt)


def day_title(day):
    today = QDate.currentDate()
    return "Today" if day == today else "Tomorrow" if day == today.addDays(1) else day.toString("ddd d MMM")


class CalendarPage(PageWindow):
    def __init__(self, family, island):
        super().__init__(family)
        self.setStyleSheet(self.styleSheet() + """
            QWidget#clear { background: transparent; }
            QFrame#card QLabel, QFrame#card QListWidget { background: transparent; }
            QLabel#sec { color: #8e8e93; font-size: 12px; font-weight: 600; }
            QLabel#sub { color: #8e8e93; }
            QLabel#evTime { color: #8e8e93; }
            QLabel#evTitle { font-size: 14px; }
            QLabel#cardHead { color: #c7c7cc; font-size: 12px; font-weight: 600; }
            QLabel#bigDay { font-size: 20px; font-weight: 700; }
            QLabel#small { color: #8e8e93; font-size: 12px; }
            QLabel#done { color: #636366; text-decoration: line-through; }
            QListWidget#agenda::item, QListWidget#rem::item { padding: 0; margin: 0; background: transparent; }
            QListWidget#agenda::item:hover, QListWidget#rem::item:hover { background: transparent; }
            QPushButton#pill { background: #1c1c1e; border-radius: 13px; padding: 6px 14px; font-weight: 600; }
            QPushButton#pill:hover { background: #2c2c2e; }
            QPushButton#round { background: #1c1c1e; border-radius: 14px; padding: 0; }
            QPushButton#round:hover { background: #2c2c2e; }
            QPushButton#join { background: #0A84FF; border-radius: 9px; padding: 2px 10px; font-weight: 600; }
            QPushButton#check { background: transparent; border: 1.5px solid #636366; border-radius: 8px; padding: 0; }
            QPushButton#check:checked { background: #0A84FF; border-color: #0A84FF; }
            QLineEdit#bare2 { background: transparent; border: none; padding: 4px 2px; font-size: 14px; }
            QFrame#form { background: #1c1c1e; border-radius: 14px; }
            QFrame#form QLabel, QFrame#form QCheckBox { background: transparent; }
            QFrame#form QLineEdit { background: #2c2c2e; }
            QTimeEdit, QComboBox { background: #2c2c2e; border: none; border-radius: 7px; padding: 4px 8px; }
            QComboBox QAbstractItemView { background: #1c1c1e; color: white; selection-background-color: #0A84FF; }
        """)
        self.island = island
        self.selected = QDate.currentDate()
        self.view = island.settings.get("calendar_view", "agenda")
        self.stack = QStackedLayout(self)

        # ---- agenda ----
        ag = QWidget()
        al = QVBoxLayout(ag)
        al.setContentsMargins(10, 0, 10, 8)
        al.setSpacing(6)
        self.week = WeekStrip(family, self)
        self.week.picked.connect(self.pick)
        al.addWidget(self.week)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.agenda = QListWidget()
        self.agenda.setObjectName("agenda")
        self.agenda.setSelectionMode(QListWidget.NoSelection)
        self.agenda.setFocusPolicy(Qt.NoFocus)
        self.agenda.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.agenda.setContextMenuPolicy(Qt.CustomContextMenu)
        self.agenda.customContextMenuRequested.connect(self.event_menu)
        row.addWidget(self.agenda, 1)
        rem = QFrame()
        rem.setObjectName("card")
        rem.setFixedWidth(260)
        rl = QVBoxLayout(rem)
        rl.setContentsMargins(14, 12, 14, 8)
        rl.setSpacing(4)
        rl.addWidget(label("Reminders", "cardHead"))
        self.rem_list = QListWidget()
        self.rem_list.setObjectName("rem")
        self.rem_list.setSelectionMode(QListWidget.NoSelection)
        self.rem_list.setFocusPolicy(Qt.NoFocus)
        self.rem_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.rem_list.customContextMenuRequested.connect(self.reminder_menu)
        rl.addWidget(self.rem_list, 1)
        self.rem_empty = label("No reminders yet", "sub")
        self.rem_empty.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        rl.addWidget(self.rem_empty, 1)
        add = QHBoxLayout()
        plus = QLabel()
        plus.setPixmap(line_icon("plus", "#8e8e93", 14).pixmap(14, 14))
        add.addWidget(plus)
        self.rem_edit = QLineEdit()
        self.rem_edit.setObjectName("bare2")
        self.rem_edit.setPlaceholderText("Add a reminder")
        self.rem_edit.setMaxLength(120)
        self.rem_edit.returnPressed.connect(self.add_reminder)
        add.addWidget(self.rem_edit, 1)
        rl.addLayout(add)
        row.addWidget(rem)
        al.addLayout(row, 1)
        self.stack.addWidget(ag)

        # ---- month ----
        mo = QWidget()
        ml = QHBoxLayout(mo)
        ml.setContentsMargins(10, 0, 10, 8)
        ml.setSpacing(12)
        self.month = MonthView(family, self)
        self.month.picked.connect(self.pick)
        self.month.moved.connect(self.fill)
        ml.addWidget(self.month, 1)
        card = QFrame()
        card.setObjectName("card")
        card.setFixedWidth(250)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 12, 10)
        cl.setSpacing(4)
        top = QHBoxLayout()
        names = QVBoxLayout()
        names.setSpacing(0)
        self.big_day = label("", "bigDay")
        self.big_date = label("", "sub")
        names.addWidget(self.big_day)
        names.addWidget(self.big_date)
        top.addLayout(names, 1)
        rp = QPushButton()
        rp.setObjectName("round")
        rp.setFixedSize(28, 28)
        rp.setIcon(line_icon("plus", "#ffffff", 14))
        rp.setToolTip("New event on this day")
        rp.clicked.connect(lambda: self.add_event())
        top.addWidget(rp, 0, Qt.AlignTop)
        cl.addLayout(top)
        cl.addSpacing(8)
        self.day_box = QVBoxLayout()
        self.day_box.setSpacing(4)
        cl.addLayout(self.day_box)
        cl.addSpacing(4)
        ae = QPushButton("Add event")
        ae.setObjectName("pill")
        ae.clicked.connect(lambda: self.add_event())
        cl.addWidget(ae, 0, Qt.AlignLeft)
        cl.addSpacing(8)
        self.next_head = label("Up next", "small")
        cl.addWidget(self.next_head)
        self.next_box = QVBoxLayout()
        self.next_box.setSpacing(6)
        cl.addLayout(self.next_box)
        cl.addStretch()
        ml.addWidget(card)
        self.stack.addWidget(mo)

        # ---- new-event form, floating over the right side ----
        self.form = QFrame(self)
        self.form.setObjectName("form")
        fl = QVBoxLayout(self.form)
        fl.setContentsMargins(14, 12, 14, 12)
        fl.setSpacing(8)
        self.form_head = label("", "cardHead")
        fl.addWidget(self.form_head)
        self.title = QLineEdit()
        self.title.setPlaceholderText("Event name")
        self.title.setMaxLength(120)
        self.title.returnPressed.connect(self.save_event)
        fl.addWidget(self.title)
        tr = QHBoxLayout()
        self.time = QTimeEdit()
        self.time.setDisplayFormat("h:mm AP" if "AP" in QLocale.system().timeFormat(QLocale.ShortFormat).upper()
                                   else "HH:mm")
        self.length = QComboBox()
        for minutes, text in DURATIONS:
            self.length.addItem(text, minutes)
        self.length.setCurrentIndex(1)
        tr.addWidget(self.time)
        tr.addWidget(self.length, 1)
        fl.addLayout(tr)
        self.allday = QCheckBox("All day")
        self.allday.toggled.connect(lambda on: (self.time.setEnabled(not on), self.length.setEnabled(not on)))
        fl.addWidget(self.allday)
        fl.addStretch()
        br = QHBoxLayout()
        br.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.form.hide)
        save = QPushButton("Add")
        save.setObjectName("accent")
        save.clicked.connect(self.save_event)
        br.addWidget(cancel)
        br.addWidget(save)
        fl.addLayout(br)
        self.form.hide()

        self.set_view(self.view, save=False)

    # ---- header (called by the island) ----
    def header_month(self):
        return self.month.month if self.view == "month" else self.selected

    def header_action(self, name):
        if name == "cal_prev":
            self.step(-1)
        elif name == "cal_next":
            self.step(1)
        elif name == "cal_add":
            self.add_event()
        elif name == "cal_more":
            self.more_menu()
        elif name.startswith("cal_view:"):
            self.set_view(name.split(":", 1)[1])

    def set_view(self, view, save=True):
        self.view = view if view in ("agenda", "month") else "agenda"
        self.stack.setCurrentIndex(0 if self.view == "agenda" else 1)
        if save:
            self.island.settings["calendar_view"] = self.view
            self.island.persist()
        self.fill()

    def step(self, n):
        if self.view == "month":
            self.month.step(n)
        else:
            self.pick(self.selected.addDays(7 * n))

    def pick(self, day):
        self.selected = day
        if self.view == "agenda" or day.month() != self.month.month.month() or day.year() != self.month.month.year():
            self.month.month = day.addDays(1 - day.day())
        self.fill()

    def go_today(self):
        self.pick(QDate.currentDate())

    def more_menu(self):
        m = QMenu(self)
        m.addAction("Go to today", self.go_today)
        m.addSeparator()
        connected = bool(self.island.settings.get("calendar_urls"))
        m.addAction("Calendar settings…" if connected else "Connect a calendar…",
                    lambda: self.island.open_settings("Calendar"))
        m.exec(QCursor.pos())

    def refresh(self):
        self.fill()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.form.setGeometry(self.width() - 10 - 260, 0, 260, self.height() - 8)

    # ---- filling ----
    def fill(self):
        isl = self.island
        busy = set()
        for e in isl.events:   # mark each day an event touches (all-day events end at the next midnight)
            d, last = day_of(e["start"]), day_of(e["end"] - 1)
            while d <= last and len(busy) < 2000:
                busy.add(d.toJulianDay())
                d = d.addDays(1)
        self.month.busy = busy
        self.month.update()
        self.week.update()
        if self.view == "agenda":
            self.fill_agenda()
            self.fill_reminders()
        else:
            self.fill_day()
        isl.update()   # header month title

    def sorted_on(self, day):
        return sorted(events_on(self.island.events, day), key=lambda e: (not e["all_day"], e["start"]))

    def fill_agenda(self):
        self.agenda.clear()
        day, shown = self.selected, 0
        for n in range(90):
            evs = self.sorted_on(day)
            if n == 0 or evs:
                self.add_item(label(day_title(day), "sec"), 26)
                if not evs:
                    msg = "Nothing planned today" if day == QDate.currentDate() else "Nothing planned"
                    if self.island.cal_status and not self.island.events:
                        msg = self.island.cal_status
                    self.add_item(label(msg, "sub"), 30)
                for e in evs:
                    self.add_item(self.event_row(e), 34, e)
                    shown += 1
            if shown >= 40:
                break
            day = day.addDays(1)

    def add_item(self, w, h, event=None):
        it = QListWidgetItem()
        it.setSizeHint(QSize(0, h))
        it.setData(Qt.UserRole, event)
        self.agenda.addItem(it)
        self.agenda.setItemWidget(it, w)

    def event_row(self, e):
        now = time.time()
        live = not e["all_day"] and e["start"] <= now < e["end"]
        w = QWidget()
        w.setObjectName("clear")
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 4, 0)
        h.setSpacing(10)
        t = label("Now" if live else span_text(self.island, e), "evTime")
        t.setFixedWidth(70)
        h.addWidget(t)
        bar = QFrame()
        bar.setFixedSize(2, 16)
        bar.setStyleSheet(f"background: {'#30D158' if live else '#8e8e93' if e['all_day'] else pages.ACCENT};"
                          "border-radius: 1px;")
        h.addWidget(bar)
        title = label(e["title"], "evTitle")
        title.setToolTip(self.island.event_span(e) + (f"\n{e['location']}" if e.get("location") else ""))
        h.addWidget(title, 1)
        if e.get("link"):
            j = QPushButton("Join")
            j.setObjectName("join")
            j.clicked.connect(lambda _=False, u=e["link"]: open_url(u))
            h.addWidget(j)
        return w

    def event_menu(self, pos):
        it = self.agenda.itemAt(pos)
        e = it.data(Qt.UserRole) if it else None
        if not e:
            return
        m = QMenu(self)
        if e.get("link"):
            m.addAction("Join", lambda: open_url(e["link"]))
        if e.get("local"):
            m.addAction("Delete event", lambda: self.delete_event(e["uid"]))
        if not m.isEmpty():
            m.exec(self.agenda.viewport().mapToGlobal(pos))

    def fill_day(self):
        day = self.selected
        self.big_day.setText(QLocale.system().standaloneDayName(day.dayOfWeek()))
        self.big_date.setText(day.toString("d MMMM"))
        clear(self.day_box)
        evs = self.sorted_on(day)
        if not evs:
            self.day_box.addWidget(label("Nothing planned", "sub"))
        for e in evs[:3]:
            row = QHBoxLayout()
            row.addWidget(label(span_text(self.island, e), "evTime"))
            row.addWidget(label(e["title"], "evTitle"), 1)
            if e.get("local"):
                b = QPushButton()
                b.setObjectName("tool")
                b.setIcon(line_icon("trash", "#8e8e93", 13))
                b.setToolTip("Delete this event")
                b.clicked.connect(lambda _=False, u=e["uid"]: self.delete_event(u))
                row.addWidget(b)
            self.day_box.addLayout(row)
        if len(evs) > 3:
            self.day_box.addWidget(label(f"+{len(evs) - 3} more", "small"))
        clear(self.next_box)
        after = QDateTime(day.addDays(1), QTime(0, 0)).toSecsSinceEpoch()
        upcoming = sorted((e for e in self.island.events if e["start"] >= after), key=lambda e: e["start"])[:3]
        self.next_head.setVisible(bool(upcoming))
        for e in upcoming:
            d = day_of(e["start"])
            row = QHBoxLayout()
            row.setSpacing(8)
            when = label(d.toString("ddd d") if d.month() == day.month() else d.toString("d MMM"), "sub")
            when.setFixedWidth(56)
            row.addWidget(when)
            dot = QFrame()
            dot.setFixedSize(6, 6)
            dot.setStyleSheet(f"background: {'#FF453A' if e['all_day'] else pages.ACCENT}; border-radius: 3px;")
            row.addWidget(dot)
            row.addWidget(label(e["title"]), 1)
            self.next_box.addLayout(row)

    # ---- reminders ----
    def reminders(self):
        return self.island.settings.setdefault("reminders", [])

    def fill_reminders(self):
        self.rem_list.clear()
        for r in self.reminders():
            w = QWidget()
            w.setObjectName("clear")
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(8)
            c = QPushButton()
            c.setObjectName("check")
            c.setCheckable(True)
            c.setChecked(r.get("done", False))
            c.setFixedSize(16, 16)
            c.setToolTip("Mark as done")
            c.toggled.connect(lambda on, rid=r["id"]: self.tick_reminder(rid, on))
            h.addWidget(c)
            t = label(r["text"], "done" if r.get("done") else None)
            t.setToolTip(r["text"])
            h.addWidget(t, 1)
            it = QListWidgetItem()
            it.setSizeHint(QSize(0, 28))
            it.setData(Qt.UserRole, r["id"])
            self.rem_list.addItem(it)
            self.rem_list.setItemWidget(it, w)
        has = bool(self.reminders())
        self.rem_list.setVisible(has)
        self.rem_empty.setVisible(not has)

    def add_reminder(self):
        text = self.rem_edit.text().strip()
        if not text:
            return
        self.reminders().append({"id": uuid.uuid4().hex, "text": text, "done": False})
        self.island.persist()
        self.rem_edit.clear()
        self.fill_reminders()

    def tick_reminder(self, rid, on):
        for r in self.reminders():
            if r["id"] == rid:
                r["done"] = on
        self.island.persist()
        self.fill_reminders()
        if on:   # done ones tidy themselves away after a moment
            QTimer.singleShot(1500, lambda: self.remove_reminder(rid, only_done=True))

    def remove_reminder(self, rid, only_done=False):
        rs = self.reminders()
        keep = [r for r in rs if r["id"] != rid or (only_done and not r.get("done"))]
        if len(keep) != len(rs):
            rs[:] = keep
            self.island.persist()
            self.fill_reminders()

    def reminder_menu(self, pos):
        it = self.rem_list.itemAt(pos)
        if it:
            m = QMenu(self)
            m.addAction("Delete", lambda: self.remove_reminder(it.data(Qt.UserRole)))
            m.exec(self.rem_list.viewport().mapToGlobal(pos))

    # ---- events ----
    def add_event(self):
        day = self.selected
        self.form_head.setText("New event · " + day_title(day))
        now = QTime.currentTime()
        self.time.setTime(QTime(min(now.hour() + 1, 23), 0))
        self.form.show()
        self.form.raise_()
        self.activateWindow()
        self.title.setFocus()

    def save_event(self):
        title = self.title.text().strip()
        if not title:
            self.title.setFocus()
            return
        day = self.selected
        if self.allday.isChecked():
            start = QDateTime(day, QTime(0, 0)).toSecsSinceEpoch()
            end = start + 86400
        else:
            start = QDateTime(day, self.time.time()).toSecsSinceEpoch()
            end = start + self.length.currentData() * 60
        self.island.add_local_event({"title": title[:120], "start": start, "end": end,
                                     "all_day": self.allday.isChecked(), "location": "", "link": "",
                                     "uid": "local-" + uuid.uuid4().hex, "local": True})
        self.title.clear()
        self.form.hide()
        self.fill()

    def delete_event(self, uid):
        self.island.delete_local_event(uid)
        self.fill()
