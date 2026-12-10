"""
AI Coding: today's Claude Code usage, read from the local session logs in ~/.claude/projects (nothing leaves the PC).
Only counts are read: token usage, model, timestamps, tool-call ids and the working folder name; message text is not
kept. Cost is an estimate at Anthropic's public API prices (a subscription plan is billed differently).
"""

import glob
import json
import os
import threading
from collections import defaultdict
from datetime import date, datetime, timedelta

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPainterPath
from PySide6.QtWidgets import QFrame, QHBoxLayout, QInputDialog, QLabel, QPushButton, QVBoxLayout, QWidget

import pages
from pages import PageWindow, label, line_icon

LOG_DIR = os.path.join(os.path.expanduser("~"), ".claude", "projects")
PLAN_URL = "https://claude.ai/settings/usage"
# $ per million tokens: input, output, 5-minute cache write, cache read (1-hour cache writes are 2x input).
# Source: Anthropic's published API prices (cached 2026-11).
PRICES = {
    "claude-fable-5-2": (8, 40, 10, 0.20), "claude-mythos-5-2": (8, 40, 10, 0.20),
    "claude-fable-5-1": (10, 50, 12.5, 0.25), "claude-mythos-5-1": (10, 50, 12.5, 0.25),
    "claude-fable-5": (10, 50, 12.5, 1.0), "claude-mythos-5": (10, 50, 12.5, 1.0),
    "claude-opus-5-5": (4, 20, 5, 0.20), "claude-opus-5": (5, 25, 6.25, 0.50),
    "claude-opus-4-8": (5, 25, 6.25, 0.50), "claude-opus-4-7": (5, 25, 6.25, 0.50), "claude-opus-4-6": (5, 25, 6.25, 0.50),
    "claude-sonnet-5-5": (2, 10, 2.5, 0.10), "claude-sonnet-5": (2, 10, 2.5, 0.20),
    "claude-sonnet-4-6": (3, 15, 3.75, 0.30), "claude-sonnet-4-5": (3, 15, 3.75, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01), "claude-haiku-4-5": (1, 5, 1.25, 0.10),
}
FAMILY = {"fable": (8, 40, 10, 0.20), "mythos": (8, 40, 10, 0.20), "opus": (5, 25, 6.25, 0.50),
          "sonnet": (3, 15, 3.75, 0.30), "haiku": (1, 5, 1.25, 0.10)}
KINDS = ("Input", "Output", "Cache write", "Cache read")


def price_for(model):
    best = max((k for k in PRICES if model.startswith(k)), key=len, default=None)   # longest prefix: 5-5 before 5
    if best:
        return PRICES[best]
    return next((v for k, v in FAMILY.items() if k in model), FAMILY["opus"])


def cost_of(model, t):
    """t = [input, output, cache write 5m, cache write 1h, cache read] tokens."""
    i, o, cw, cr = price_for(model)
    return (t[0] * i + t[1] * o + t[2] * cw + t[3] * i * 2 + t[4] * cr) / 1e6


def pretty_model(model):
    parts = model.replace("claude-", "").split("-")
    name = parts[0].capitalize()
    nums = [p for p in parts[1:] if p.isdigit() and len(p) < 4]
    return f"{name} {'.'.join(nums)}".strip()


def short(n):
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= div:
            v = n / div
            return f"{v:.1f}{suf}" if v < 100 else f"{v:.0f}{suf}"
    return str(int(n))


def local_day_hour(ts):
    try:
        t = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
    except (ValueError, AttributeError):
        return None, None, None
    return t.date().isoformat(), t.hour, t.timestamp()


def scan_file(path):
    """Per local day: models -> token list, messages, tool calls, sessions, activity per hour; plus the last cwd."""
    days = defaultdict(lambda: {"models": defaultdict(lambda: [0, 0, 0, 0, 0]), "msgs": 0, "tools": 0,
                                "sessions": set(), "hours": [0] * 24})
    seen_msg, seen_tool = set(), set()
    last = (0, "")
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            if '"assistant"' not in line and '"user"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            kind = d.get("type")
            if kind not in ("assistant", "user"):
                continue
            day, hour, stamp = local_day_hour(d.get("timestamp", ""))
            if day is None:
                continue
            m = d.get("message") if isinstance(d.get("message"), dict) else {}
            rec = days[day]
            if d.get("sessionId"):
                rec["sessions"].add(d["sessionId"])
            if stamp > last[0] and d.get("cwd"):
                last = (stamp, d["cwd"])
            if kind == "user":
                content = m.get("content")
                is_prompt = isinstance(content, str) or (isinstance(content, list) and not any(
                    isinstance(c, dict) and c.get("type") == "tool_result" for c in content))
                if is_prompt and not d.get("isSidechain"):
                    rec["msgs"] += 1
                continue
            model = m.get("model") or ""
            for c in m.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("id") not in seen_tool:
                    seen_tool.add(c.get("id"))
                    rec["tools"] += 1
            mid = m.get("id")
            if not mid or mid in seen_msg or model.startswith("<"):
                continue   # one API message is logged as several lines that repeat the same usage
            seen_msg.add(mid)
            u = m.get("usage") or {}
            cc = u.get("cache_creation") or {}
            one_h = cc.get("ephemeral_1h_input_tokens") or 0
            write = u.get("cache_creation_input_tokens") or 0
            t = rec["models"][model]
            t[0] += u.get("input_tokens") or 0
            t[1] += u.get("output_tokens") or 0
            t[2] += max(0, write - one_h)
            t[3] += one_h
            t[4] += u.get("cache_read_input_tokens") or 0
            rec["msgs"] += 1
            rec["hours"][hour] += 1
    return {k: {**v, "models": dict(v["models"])} for k, v in days.items()}, last


_CACHE = {}   # path -> ((mtime, size), result)
_LOCK = threading.Lock()


def scan_all(max_age_days=62):
    cutoff = (datetime.now() - timedelta(days=max_age_days)).timestamp()
    out = []
    for path in glob.glob(os.path.join(LOG_DIR, "*", "*.jsonl")):
        try:
            st = os.stat(path)
        except OSError:
            continue
        if st.st_mtime < cutoff:
            continue
        key = (st.st_mtime, st.st_size)
        with _LOCK:
            hit = _CACHE.get(path)
        if hit and hit[0] == key:
            out.append(hit[1])
            continue
        try:
            res = scan_file(path)
        except OSError:
            continue
        with _LOCK:
            _CACHE[path] = (key, res)
        out.append(res)
    return out


def summarize(results, today=None):
    today = today or date.today()
    tkey, month = today.isoformat(), today.strftime("%Y-%m")
    s = {"tokens": 0, "cost": 0.0, "msgs": 0, "tools": 0, "sessions": set(), "hours": [0] * 24,
         "models": defaultdict(lambda: [0, 0, 0, 0, 0]), "month_cost": 0.0, "active_days": set(), "project": ""}
    last = (0, "")
    for days, lst in results:
        if lst[0] > last[0]:
            last = lst
        for day, rec in days.items():
            if rec["msgs"]:
                s["active_days"].add(day)
            day_cost = sum(cost_of(m, t) for m, t in rec["models"].items())
            if day.startswith(month):
                s["month_cost"] += day_cost
            if day != tkey:
                continue
            s["cost"] += day_cost
            s["msgs"] += rec["msgs"]
            s["tools"] += rec["tools"]
            s["sessions"] |= rec["sessions"]
            s["hours"] = [a + b for a, b in zip(s["hours"], rec["hours"])]
            for m, t in rec["models"].items():
                s["models"][m] = [a + b for a, b in zip(s["models"][m], t)]
    s["tokens"] = sum(sum(t) for t in s["models"].values())
    s["project"] = os.path.basename(last[1].rstrip("\\/")) if last[1] else ""
    d = today if tkey in s["active_days"] else today - timedelta(days=1)
    streak = 0
    while d.isoformat() in s["active_days"]:
        streak += 1
        d -= timedelta(days=1)
    s["streak"] = streak
    s["models"] = dict(s["models"])
    return s


def peak_text(hours):
    if not any(hours):
        return ""
    start = max(range(24), key=lambda h: hours[h] + hours[(h + 1) % 24])

    def fmt(h):
        return f"{h % 12 or 12} {'AM' if h < 12 else 'PM'}"
    a, b = fmt(start), fmt((start + 2) % 24)
    if a[-2:] == b[-2:]:
        a = a[:-3]
    return f"Peak {a} – {b}"


class HourBars(QWidget):
    def __init__(self, family):
        super().__init__()
        self.family = family
        self.hours = [0] * 24
        self.setMinimumHeight(60)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height() - 18
        top = max(self.hours) or 1
        now = datetime.now().hour
        step = w / 24
        for k, v in enumerate(self.hours):
            x = k * step + step / 2 - 3
            if v:
                bh = max(6, h * v / top)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("white") if k == now else QColor(255, 255, 255, 110))
                p.drawRoundedRect(QRectF(x, h - bh, 6, bh), 3, 3)
            else:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 40))
                p.drawRoundedRect(QRectF(x, h - 2, 6, 2), 1, 1)
        f = QFont(self.family)
        f.setPixelSize(11)
        p.setFont(f)
        p.setPen(QColor(142, 142, 147))
        for k, text in ((0, "12 AM"), (6, "6 AM"), (12, "12 PM"), (18, "6 PM")):
            p.drawText(QRectF(k * step - 4, h + 4, 60, 14), Qt.AlignLeft | Qt.AlignVCenter, text)


class Spark(QLabel):
    """Claude-style orange burst."""

    def __init__(self, size=22):
        super().__init__()
        self.setFixedSize(size, size)

    def paintEvent(self, _):
        import math
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(self.width() / 2, self.height() / 2)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#D97757"))
        r = self.width() / 2
        path = QPainterPath()
        for k in range(12):
            a = k * math.pi / 6
            path.moveTo(0, 0)
            path.lineTo(math.cos(a - 0.12) * r * 0.25, math.sin(a - 0.12) * r * 0.25)
            path.lineTo(math.cos(a) * r, math.sin(a) * r)
            path.lineTo(math.cos(a + 0.12) * r * 0.25, math.sin(a + 0.12) * r * 0.25)
            path.closeSubpath()
        p.drawPath(path)


class Bar(QWidget):
    def __init__(self, height=4):
        super().__init__()
        self.frac = 0.0
        self.setFixedHeight(height)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        rad = r.height() / 2
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 30))
        p.drawRoundedRect(r, rad, rad)
        if self.frac > 0:
            r.setWidth(max(r.height(), r.width() * min(1.0, self.frac)))
            p.setBrush(QColor(pages.ACCENT))
            p.drawRoundedRect(r, rad, rad)


class Sig(QObject):
    done = Signal(object)


def card(title, icon):
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(14, 10, 14, 10)
    lay.setSpacing(4)
    head = QHBoxLayout()
    head.setSpacing(6)
    ic = QLabel()
    ic.setPixmap(line_icon(icon, "#8e8e93", 12).pixmap(12, 12))
    head.addWidget(ic)
    head.addWidget(label(title, "cardHead"))
    head.addStretch()
    lay.addLayout(head)
    return f, lay, head


class AICodingPage(PageWindow):
    def __init__(self, family, settings, save):
        super().__init__(family)
        self.setStyleSheet(self.styleSheet() + """
            QFrame#card QLabel { background: transparent; }
            QLabel#cardHead { color: #c7c7cc; font-size: 12px; font-weight: 600; }
            QLabel#big { font-size: 30px; font-weight: 700; }
            QLabel#bigUnit { font-size: 15px; font-weight: 600; color: #e5e5ea; }
            QLabel#money { font-size: 22px; font-weight: 700; }
            QLabel#stat { font-size: 20px; font-weight: 700; }
            QLabel#cap { color: #8e8e93; font-size: 11px; }
            QLabel#sub { color: #8e8e93; font-size: 12px; }
            QLabel#val { font-size: 12px; }
            QLabel#modelName { font-size: 14px; font-weight: 600; }
            QPushButton#link { background: transparent; padding: 0; color: #c7c7cc; }
            QPushButton#link:hover { color: white; }
        """)
        self.family, self.settings, self.save = family, settings, save
        self.sig = Sig()
        self.sig.done.connect(self.show_data)
        self.busy = False
        root = QHBoxLayout(self)
        root.setContentsMargins(10, 0, 10, 8)
        root.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(10)

        today, tl, _ = card("Today", "data")
        row = QHBoxLayout()
        num = QVBoxLayout()
        num.setSpacing(0)
        nr = QHBoxLayout()
        nr.setSpacing(6)
        self.tokens = label("—", "big")
        nr.addWidget(self.tokens, 0, Qt.AlignBottom)
        self.tokens_unit = label("tokens", "bigUnit")
        nr.addWidget(self.tokens_unit, 0, Qt.AlignBottom)
        nr.addStretch()
        num.addLayout(nr)
        self.value = label("", "sub")
        num.addWidget(self.value)
        row.addLayout(num, 1)
        self.stats = {}
        for key, cap in (("msgs", "Messages"), ("tools", "Tool calls"), ("sessions", "Sessions")):
            col = QVBoxLayout()
            col.setSpacing(0)
            v = label("0", "stat")
            v.setAlignment(Qt.AlignCenter)
            c = label(cap, "cap")
            c.setAlignment(Qt.AlignCenter)
            col.addWidget(v)
            col.addWidget(c)
            row.addSpacing(14)
            row.addLayout(col)
            self.stats[key] = v
        tl.addLayout(row)
        tl.addStretch()
        foot = QHBoxLayout()
        foot.setSpacing(6)
        fi = QLabel()
        fi.setPixmap(line_icon("folder", "#8e8e93", 12).pixmap(12, 12))
        foot.addWidget(fi)
        self.foot = label("", "sub")
        foot.addWidget(self.foot, 1)
        tl.addLayout(foot)
        left.addWidget(today, 5)

        hours, hl, hh = card("Active hours", "data")
        self.peak = label("", "sub")
        hh.addWidget(self.peak)
        self.bars = HourBars(family)
        hl.addWidget(self.bars, 1)
        left.addWidget(hours, 4)
        root.addLayout(left, 1)

        right = QVBoxLayout()
        right.setSpacing(10)
        month, ml, mh = card("This month", "clock")
        plan = QPushButton("View plan usage ↗")
        plan.setObjectName("link")
        plan.setCursor(Qt.PointingHandCursor)
        plan.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(PLAN_URL)))
        mh.addWidget(plan)
        mr = QHBoxLayout()
        self.month_cost = label("—", "money")
        mr.addWidget(self.month_cost)
        self.budget_btn = QPushButton("Set budget")
        self.budget_btn.setObjectName("link")
        self.budget_btn.setCursor(Qt.PointingHandCursor)
        self.budget_btn.clicked.connect(self.set_budget)
        mr.addWidget(self.budget_btn, 0, Qt.AlignBottom)
        mr.addStretch()
        ml.addLayout(mr)
        self.budget_bar = Bar(4)
        ml.addWidget(self.budget_bar)
        self.month_sub = label("Estimated at API prices", "sub")
        ml.addWidget(self.month_sub)
        right.addWidget(month)

        model, bl, _ = card("By model", "data")
        top = QHBoxLayout()
        self.spark = Spark(20)
        top.addWidget(self.spark)
        self.model_name = label("", "modelName")
        top.addWidget(self.model_name, 1)
        mv = QVBoxLayout()
        mv.setSpacing(0)
        self.model_tokens = label("", "modelName")
        self.model_tokens.setAlignment(Qt.AlignRight)
        self.model_cost = label("", "cap")
        self.model_cost.setAlignment(Qt.AlignRight)
        mv.addWidget(self.model_tokens)
        mv.addWidget(self.model_cost)
        top.addLayout(mv)
        bl.addLayout(top)
        self.model_bar = Bar(4)
        bl.addWidget(self.model_bar)
        self.kind_rows = []
        for k in KINDS:
            r = QHBoxLayout()
            r.setSpacing(8)
            name = label(k, "val")
            name.setFixedWidth(72)
            r.addWidget(name)
            b = Bar(2)
            r.addWidget(b, 1)
            v = label("0", "val")
            v.setFixedWidth(44)
            v.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            r.addWidget(v)
            bl.addLayout(r)
            self.kind_rows.append((b, v))
        bl.addStretch()
        right.addWidget(model, 1)
        side = QWidget()
        side.setObjectName("clearSide")
        side.setStyleSheet("QWidget#clearSide { background: transparent; }")
        side.setLayout(right)
        side.setFixedWidth(300)
        root.addWidget(side)

        self.timer = QTimer(self, interval=60000, timeout=self.refresh)
        self.summary = None

    def refresh(self):
        if self.busy:
            return
        self.busy = True

        def work():
            try:
                s = summarize(scan_all())
            except Exception:   # a malformed log must never take the island down
                s = None
            self.sig.done.emit(s)
        threading.Thread(target=work, daemon=True).start()

    def showEvent(self, e):
        super().showEvent(e)
        self.timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()

    def show_data(self, s):
        self.busy = False
        self.summary = s
        if s is None or not os.path.isdir(LOG_DIR):
            self.tokens.setText("—")
            self.value.setText("No Claude Code activity found on this PC")
            return
        self.tokens.setText(short(s["tokens"]))
        self.value.setText(f"≈ ${s['cost']:,.2f} API value")
        self.stats["msgs"].setText(f"{s['msgs']:,}")
        self.stats["tools"].setText(f"{s['tools']:,}")
        self.stats["sessions"].setText(str(len(s["sessions"])))
        bits = [s["project"]] if s["project"] else []
        if s["streak"]:
            bits.append(f"{s['streak']}-day streak")
        self.foot.setText("  ·  ".join(bits) or "No sessions yet today")
        self.peak.setText(peak_text(s["hours"]))
        self.bars.hours = s["hours"]
        self.bars.update()
        self.update_budget()
        models = sorted(s["models"].items(), key=lambda kv: -sum(kv[1]))
        if models:
            name, t = models[0]
            self.model_name.setText(pretty_model(name) + (f"  +{len(models) - 1}" if len(models) > 1 else ""))
            self.model_tokens.setText(short(sum(t)))
            self.model_cost.setText(f"≈ ${cost_of(name, t):,.2f}")
            self.model_bar.frac = sum(t) / max(1, s["tokens"])
        else:
            self.model_name.setText("No usage today")
            self.model_tokens.setText("")
            self.model_cost.setText("")
            self.model_bar.frac = 0
        self.model_bar.update()
        kinds = [0, 0, 0, 0]
        for t in s["models"].values():
            kinds[0] += t[0]
            kinds[1] += t[1]
            kinds[2] += t[2] + t[3]
            kinds[3] += t[4]
        top = max(kinds) or 1
        for (bar, val), n in zip(self.kind_rows, kinds):
            bar.frac = n / top
            bar.update()
            val.setText(short(n))

    def update_budget(self):
        s = self.summary
        if not s:
            return
        budget = self.settings.get("ai_budget") or 0
        self.month_cost.setText(f"≈ ${s['month_cost']:,.2f}")
        self.budget_btn.setText(f"of ${budget:,.0f}" if budget else "Set budget")
        self.budget_bar.setVisible(bool(budget))
        self.budget_bar.frac = s["month_cost"] / budget if budget else 0
        self.budget_bar.update()
        over = budget and s["month_cost"] > budget
        self.month_sub.setText("Over budget · estimated at API prices" if over else "Estimated at API prices")

    def set_budget(self):
        v, ok = QInputDialog.getDouble(self, "Monthly budget", "Budget in dollars (0 = none):",
                                       self.settings.get("ai_budget") or 0, 0, 1e6, 0)
        if ok:
            self.settings["ai_budget"] = v
            self.save(self.settings)
            self.update_budget()


# ---- live status for the island (tool names only; never message text) ----
STEPS = {"Bash": "Running a command", "PowerShell": "Running a command", "Edit": "Editing files",
         "Write": "Writing a file", "NotebookEdit": "Editing a notebook", "Read": "Reading files",
         "Grep": "Searching code", "Glob": "Finding files", "WebFetch": "Reading the web", "WebSearch": "Searching the web",
         "Agent": "Running a helper agent", "Task": "Running a helper agent"}


def step_text(tool):
    if tool in STEPS:
        return STEPS[tool]
    name = tool.split("__")[-1] if tool.startswith("mcp__") else tool
    return name.replace("_", " ").strip().capitalize() or "Working"


def last_state(path, tail=65536):
    """(state, tool, project folder name) from the end of a transcript; state is tool / thinking / done."""
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - tail))
        lines = f.read().decode("utf-8", "ignore").splitlines()
    for line in reversed(lines):
        try:
            obj = json.loads(line)
        except ValueError:
            continue   # first line of the tail is usually cut
        kind = obj.get("type")
        where = os.path.basename(obj.get("cwd") or "")
        if kind == "user":
            return "thinking", None, where
        if kind == "assistant":
            msg = obj.get("message") or {}
            tools = [b.get("name", "") for b in msg.get("content") or [] if isinstance(b, dict)
                     and b.get("type") == "tool_use"]
            if tools:
                return "tool", tools[-1], where
            return ("done" if msg.get("stop_reason") == "end_turn" else "thinking"), None, where
    return None, None, ""


def agent_status(max_age=15.0, now=None):
    """What Claude Code is doing right now, from the newest transcript, or None when it's idle."""
    import time
    now = now or time.time()
    newest, mtime = None, 0.0
    try:
        for d in os.scandir(LOG_DIR):
            if not d.is_dir():
                continue
            for f in os.scandir(d.path):
                if f.name.endswith(".jsonl"):
                    m = f.stat().st_mtime
                    if m > mtime:
                        newest, mtime = f.path, m
    except OSError:
        return None
    if newest is None or now - mtime > max_age:
        return None
    try:
        state, tool, where = last_state(newest)
    except OSError:
        return None
    if state is None:
        return None
    return {"state": state, "tool": tool, "step": "Done" if state == "done" else
            ("Thinking" if state == "thinking" else step_text(tool)), "project": where, "path": newest}
