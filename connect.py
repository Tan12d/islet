"""
Analytics (Plausible, DataFast) and Revenue (Stripe, Gumroad) pages.

Read-only: each provider is asked only for stats. API keys are encrypted with Windows DPAPI (only this Windows user
on this PC can decrypt them), stored in settings["connections"], and sent only to the provider they belong to,
in an Authorization header. Until something is connected, the card shows clearly-labelled sample numbers.
"""

import base64
import ctypes
import json
from ctypes import wintypes
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, urlencode

from PySide6.QtCore import QByteArray, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QStackedLayout, QVBoxLayout,
                               QWidget)

from pages import PageWindow, label


# ---- Windows DPAPI ------------------------------------------------------------------------------------------- #
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _crypt(data, protect):
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    src, _keep = _blob(data)
    out = _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):   # 0x1 = no UI
        raise OSError("DPAPI failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def seal(text):
    return base64.b64encode(_crypt(text.encode(), True)).decode()


def unseal(token):
    try:
        return _crypt(base64.b64decode(token), False).decode()
    except (OSError, ValueError):
        return ""


# ---- networking ---------------------------------------------------------------------------------------------- #
_NAM = None


def request(method, url, headers, body, callback):
    """callback(status, parsed_json_or_None) on the GUI thread."""
    global _NAM
    from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
    if _NAM is None:
        _NAM = QNetworkAccessManager()
    req = QNetworkRequest(QUrl(url))
    req.setRawHeader(b"User-Agent", b"Islet")
    req.setTransferTimeout(20000)
    for k, v in headers.items():
        req.setRawHeader(k.encode(), v.encode())
    if method == "POST":
        req.setHeader(QNetworkRequest.ContentTypeHeader, "application/json")
        reply = _NAM.post(req, QByteArray(json.dumps(body).encode()))
    else:
        reply = _NAM.get(req)

    def done():
        status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) or 0
        try:
            data = json.loads(bytes(reply.readAll()) or b"null")
        except ValueError:
            data = None
        reply.deleteLater()
        callback(int(status), data)
    reply.finished.connect(done)


def gather(calls, callback):
    """Run several (method, url, headers, body) requests; callback([(status, data), ...]) in order."""
    results = [None] * len(calls)
    left = [len(calls)]

    def one(i):
        def cb(status, data):
            results[i] = (status, data)
            left[0] -= 1
            if not left[0]:
                callback(results)
        return cb
    for i, (m, u, h, b) in enumerate(calls):
        request(m, u, h, b, one(i))


def last_days(n=7):
    today = date.today()
    return [today - timedelta(days=n - 1 - k) for k in range(n)]


def error_text(status, data):
    msg = ""
    if isinstance(data, dict):
        e = data.get("error")
        msg = (e.get("message") if isinstance(e, dict) else e) or data.get("message") or ""
    if status in (401, 403):
        return "That key was refused. Check it and its permissions."
    if status == 0:
        return "Couldn't reach the service. Check your connection."
    return str(msg)[:120] or f"The service answered {status}."


def money(cents, symbol="$"):
    return f"{symbol}{cents / 100:,.2f}"


# ---- providers ----------------------------------------------------------------------------------------------- #
# each: key, name, badge text, colour, description, fields [(id, placeholder, secret)], hint, sample card, fetch
def plausible_fetch(c, done):
    h = {"Authorization": "Bearer " + c["key"]}
    site = c["site"].strip().replace("https://", "").replace("http://", "").strip("/")
    url = "https://plausible.io/api/v2/query"
    q = {"site_id": site, "metrics": ["visitors"], "date_range": "7d"}
    calls = [("POST", url, h, dict(q, dimensions=["time:day"])),
             ("POST", url, h, q),
             ("POST", url, h, dict(q, dimensions=["event:page"], order_by=[["visitors", "desc"]],
                                   pagination={"limit": 2, "offset": 0})),
             ("GET", "https://plausible.io/api/v1/stats/realtime/visitors?site_id=" + quote(site), h, None)]

    def got(res):
        (s1, d1), (s2, d2), (s3, d3), (s4, d4) = res
        if s2 != 200 or not isinstance(d2, dict):
            return done(None, error_text(s2, d2))
        by_day = {r["dimensions"][0]: r["metrics"][0] for r in (d1 or {}).get("results", [])}
        total = (d2.get("results") or [{"metrics": [0]}])[0]["metrics"][0]
        pages = [(r["dimensions"][0], f"{r['metrics'][0]:,}") for r in (d3 or {}).get("results", [])[:2]]
        done({"sub_left": f"{site} · last 7 days", "online": d4 if s4 == 200 and isinstance(d4, int) else None,
              "big": f"{total:,}", "series": [by_day.get(d.isoformat(), 0) for d in last_days()],
              "rows": pages or [("No pages yet", "")]}, "")
    gather(calls, got)


def datafast_fetch(c, done):
    h = {"Authorization": "Bearer " + c["key"]}
    days = last_days()
    rng = {"startAt": days[0].isoformat(), "endAt": days[-1].isoformat()}
    base = "https://datafa.st/api/v1/analytics/"
    calls = [("GET", base + "timeseries?" + urlencode(dict(rng, fields="visitors", interval="day")), h, None),
             ("GET", base + "realtime", h, None),
             ("GET", base + "pages?" + urlencode(dict(rng, limit=2)), h, None)]

    def got(res):
        (s1, d1), (s2, d2), (s3, d3) = res
        if s1 != 200 or not isinstance(d1, dict):
            return done(None, error_text(s1, d1))
        rows = d1.get("data") or []
        by_day = {r.get("timestamp", "")[:10]: r.get("visitors", 0) for r in rows}
        total = (d1.get("totals") or {}).get("visitors", sum(by_day.values()))
        online = None
        if s2 == 200 and isinstance(d2, dict) and d2.get("data"):
            online = d2["data"][0].get("visitors")
        pages = [(r.get("path", "/"), f"{r.get('visitors', 0):,}") for r in ((d3 or {}).get("data") or [])[:2]]
        done({"sub_left": "Last 7 days", "online": online, "big": f"{total:,}",
              "series": [by_day.get(d.isoformat(), 0) for d in days], "rows": pages or [("No pages yet", "")]}, "")
    gather(calls, got)


def stripe_fetch(c, done, pages_left=5, acc=None):
    h = {"Authorization": "Bearer " + c["key"]}
    days = last_days()
    since = int(datetime.combine(days[0], datetime.min.time()).timestamp())
    acc = acc if acc is not None else {"charges": [], "after": None}
    q = {"created[gte]": since, "limit": 100}
    if acc["after"]:
        q["starting_after"] = acc["after"]
    calls = [("GET", "https://api.stripe.com/v1/charges?" + urlencode(q), h, None)]
    if acc["after"] is None:
        calls += [("GET", "https://api.stripe.com/v1/balance", h, None),
                  ("GET", "https://api.stripe.com/v1/balance_transactions?" +
                   urlencode({"created[gte]": since, "limit": 100}), h, None)]

    def got(res):
        s1, d1 = res[0]
        if s1 != 200 or not isinstance(d1, dict):
            return done(None, error_text(s1, d1))
        if len(res) > 1:
            acc["balance"], acc["txns"] = res[1], res[2]
        acc["charges"] += d1.get("data") or []
        if d1.get("has_more") and pages_left > 1 and acc["charges"]:
            acc["after"] = acc["charges"][-1]["id"]
            return stripe_fetch(c, done, pages_left - 1, acc)
        paid = [ch for ch in acc["charges"] if ch.get("paid") and ch.get("status") == "succeeded"]
        by_day = {}
        for ch in paid:
            d = datetime.fromtimestamp(ch["created"]).date().isoformat()
            by_day[d] = by_day.get(d, 0) + ch.get("amount", 0) - ch.get("amount_refunded", 0)
        cur = (paid[0]["currency"] if paid else "usd").upper()
        sym = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹", "JPY": "¥"}.get(cur, cur + " ")
        sb, db = acc.get("balance", (0, None))
        st, dt = acc.get("txns", (0, None))
        net = sum(t.get("net", 0) for t in (dt or {}).get("data", []) if t.get("type") not in ("payout", "transfer"))
        avail = sum(a.get("amount", 0) for a in (db or {}).get("available", []) if a.get("currency", "").upper() == cur)
        n = len(paid)
        done({"big": money(sum(by_day.values()), sym), "sub2": f"{n} sale{'s' * (n != 1)} · last 7 days",
              "series": [by_day.get(d.isoformat(), 0) for d in days],
              "rows": [("Net after fees", money(net, sym) if st == 200 else "—"),
                       ("Available to pay out", money(avail, sym) if sb == 200 else "—")]}, "")
    gather(calls, got)


def gumroad_fetch(c, done, pages_left=5, acc=None, page_key=None):
    h = {"Authorization": "Bearer " + c["key"]}
    days = last_days()
    acc = acc if acc is not None else []
    q = {"after": (days[0] - timedelta(days=1)).isoformat()}
    if page_key:
        q["page_key"] = page_key

    def got(status, data):
        if status != 200 or not isinstance(data, dict) or data.get("success") is False:
            return done(None, error_text(status, data))
        acc.extend(data.get("sales") or [])
        nxt = data.get("next_page_key")
        if nxt and pages_left > 1:
            return gumroad_fetch(c, done, pages_left - 1, acc, nxt)
        start = days[0].isoformat()
        sales = [s for s in acc if not s.get("refunded") and (s.get("created_at") or "")[:10] >= start]
        refunds = sum(1 for s in acc if s.get("refunded"))
        by_day = {}
        for s in sales:
            d = (s.get("created_at") or "")[:10]
            by_day[d] = by_day.get(d, 0) + (s.get("price") or 0)
        sym = (sales[0].get("currency_symbol") if sales else None) or "$"
        net = sum((s.get("price") or 0) - (s.get("gumroad_fee") or 0) for s in sales)
        n = len(sales)
        done({"big": money(sum(by_day.values()), sym), "sub2": f"{n} sale{'s' * (n != 1)} · last 7 days",
              "series": [by_day.get(d.isoformat(), 0) for d in days],
              "rows": [("Net after Gumroad fees", money(net, sym)), ("Refunds", str(refunds))]}, "")
    request("GET", "https://api.gumroad.com/v2/sales?" + urlencode(q), h, None, got)


ANALYTICS = {
    "title": "Connect your site",
    "intro": "See your website's visitors right in the notch. Read-only — your key is encrypted on this PC and "
             "only sent to the provider you pick.",
    "providers": [
        {"key": "plausible", "name": "Plausible", "badge": "P", "color": "#5850EC",
         "desc": "Visitors, top pages, sources and live users",
         "fields": [("site", "Site domain, e.g. example.com", False), ("key", "Stats API key", True)],
         "hint": "Plausible → Account settings → API keys → New API key (Stats API).", "fetch": plausible_fetch},
        {"key": "datafast", "name": "DataFast", "badge": "DF", "color": "#F26B3A",
         "desc": "Visitors, revenue, top pages and live users",
         "fields": [("key", "Website API key (df_…)", True)],
         "hint": "DataFast → your website → Settings → API → Generate key.", "fetch": datafast_fetch},
    ],
    "sample": {"sub_left": "example.com · last 7 days", "online": 12, "big": "2,847",
               "series": [380, 410, 395, 430, 445, 415, 470], "rows": [("/", "1,204"), ("/pricing", "512")]},
}
REVENUE = {
    "title": "Connect your sales",
    "intro": "See today's sales and your balance right in the notch. Read-only — your key is encrypted on this PC "
             "and only sent to the provider you pick.",
    "providers": [
        {"key": "stripe", "name": "Stripe", "badge": "S", "color": "#635BFF",
         "desc": "Sales, net after fees, refunds and your balance",
         "fields": [("key", "Restricted key (rk_live_…) with read access", True)],
         "hint": "Stripe → Developers → API keys → Create restricted key: Read for Charges and Balance.",
         "fetch": stripe_fetch},
        {"key": "gumroad", "name": "Gumroad", "badge": "G", "color": "#FF90E8",
         "desc": "Sales, net after Gumroad fees and refunds",
         "fields": [("key", "Access token", True)],
         "hint": "Gumroad → Settings → Advanced → Applications → create one → Generate access token.",
         "fetch": gumroad_fetch},
    ],
    "sample": {"big": "$1,248.00", "sub2": "18 sales · last 7 days", "series": [120, 95, 210, 160, 230, 180, 253],
               "rows": [("Net after fees", "$1,201.40"), ("Available to pay out", "$3,420.00")]},
}


# ---- widgets ------------------------------------------------------------------------------------------------- #
class Sparkline(QWidget):
    def __init__(self):
        super().__init__()
        self.values = []
        self.setMinimumHeight(48)

    def paintEvent(self, _):
        if len(self.values) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        lo, hi = min(self.values), max(self.values)
        span = (hi - lo) or 1
        pts = [QPointF(k * w / (len(self.values) - 1), h - 4 - (v - lo) / span * (h - 14))
               for k, v in enumerate(self.values)]
        fill = QPainterPath(QPointF(0, h))
        for pt in pts:
            fill.lineTo(pt)
        fill.lineTo(QPointF(w, h))
        fill.closeSubpath()
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0, QColor(30, 58, 110, 200))
        g.setColorAt(1, QColor(20, 34, 60, 120))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawPath(fill)
        line = QPainterPath(pts[0])
        for pt in pts[1:]:
            line.lineTo(pt)
        p.setPen(QPen(QColor("white"), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawPath(line)


def badge(text, color, size=32):
    b = QLabel(text)
    b.setFixedSize(size, size)
    b.setAlignment(Qt.AlignCenter)
    b.setStyleSheet(f"background: {color}; color: white; border-radius: {size // 4}px; font-weight: 700;"
                    f"font-size: {13 if len(text) > 1 else 15}px;")
    return b


class ConnectPage(PageWindow):
    def __init__(self, family, settings, save, spec):
        super().__init__(family)
        self.setStyleSheet(self.styleSheet() + """
            QWidget#clear { background: transparent; }
            QFrame#card QLabel { background: transparent; }
            QLabel#title { font-size: 15px; font-weight: 600; }
            QLabel#sub { color: #8e8e93; font-size: 12px; }
            QLabel#pname { font-size: 13px; font-weight: 600; }
            QLabel#chip { background: #2c2c2e; color: #c7c7cc; border-radius: 7px; padding: 1px 7px; font-size: 11px; }
            QLabel#chipLive { background: #12351f; color: #30D158; border-radius: 7px; padding: 1px 7px; font-size: 11px; }
            QLabel#big { font-size: 26px; font-weight: 700; }
            QLabel#online { color: #e5e5ea; font-size: 12px; }
            QLabel#err { color: #FF6B5A; font-size: 12px; }
            QPushButton#connect { background: transparent; padding: 4px 6px; text-align: right; }
            QPushButton#connect:hover { color: #c7c7cc; }
            QPushButton#accent { border-radius: 9px; padding: 5px 14px; }
            QFrame#form QLineEdit { background: #1c1c1e; }
            QWidget#prow { background: transparent; border-radius: 10px; }
            QWidget#prow:hover { background: #0e0e10; }
        """)
        self.settings, self.save, self.spec = settings, save, spec
        self.conns = settings.setdefault("connections", {})
        self.providers = {p["key"]: p for p in spec["providers"]}
        self.active = None       # provider key shown in the card
        self.data = {}           # provider -> last card dict
        self.form_for = None
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 0, 12, 8)
        root.setSpacing(16)

        self.left_stack = QStackedLayout()
        home = QWidget()
        home.setObjectName("clear")
        hl = QVBoxLayout(home)
        hl.setContentsMargins(0, 10, 0, 0)
        hl.setSpacing(6)
        hl.addWidget(label(spec["title"], "title"))
        intro = label(spec["intro"], "sub")
        intro.setWordWrap(True)
        hl.addWidget(intro)
        hl.addSpacing(6)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        hl.addLayout(self.rows)
        hl.addStretch()
        self.left_stack.addWidget(home)

        form = QFrame()
        form.setObjectName("form")
        fl = QVBoxLayout(form)
        fl.setContentsMargins(0, 10, 0, 0)
        fl.setSpacing(8)
        self.form_title = label("", "title")
        fl.addWidget(self.form_title)
        self.form_hint = label("", "sub")
        self.form_hint.setWordWrap(True)
        fl.addWidget(self.form_hint)
        self.inputs = {}
        for fid, secret in (("site", False), ("key", True)):
            e = QLineEdit()
            if secret:
                e.setEchoMode(QLineEdit.Password)
            e.returnPressed.connect(self.try_connect)
            fl.addWidget(e)
            self.inputs[fid] = e
        self.form_err = label("", "err")
        self.form_err.setWordWrap(True)
        fl.addWidget(self.form_err)
        fl.addStretch()
        br = QHBoxLayout()
        br.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(lambda: self.left_stack.setCurrentIndex(0))
        self.form_go = QPushButton("Connect")
        self.form_go.setObjectName("accent")
        self.form_go.clicked.connect(self.try_connect)
        br.addWidget(cancel)
        br.addWidget(self.form_go)
        fl.addLayout(br)
        self.left_stack.addWidget(form)
        lw = QWidget()
        lw.setObjectName("clear")
        lw.setLayout(self.left_stack)
        root.addWidget(lw, 1)

        card = QFrame()
        card.setObjectName("card")
        card.setFixedWidth(316)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 12, 16, 12)
        cl.setSpacing(4)
        top = QHBoxLayout()
        self.card_badge_box = QHBoxLayout()
        top.addLayout(self.card_badge_box)
        self.card_title = label("What you'll see", "sub")
        top.addWidget(self.card_title, 1)
        self.chip = label("Sample", "chip")
        top.addWidget(self.chip)
        cl.addLayout(top)
        cl.addSpacing(4)
        line = QHBoxLayout()
        self.sub_left = label("", "sub")
        line.addWidget(self.sub_left, 1)
        self.online = label("", "online")
        line.addWidget(self.online)
        cl.addLayout(line)
        self.big = label("", "big")
        cl.addWidget(self.big)
        self.sub2 = label("", "sub")
        cl.addWidget(self.sub2)
        self.spark = Sparkline()
        cl.addWidget(self.spark, 1)
        self.row_labels = []
        for _ in range(2):
            r = QHBoxLayout()
            a, b = label(""), label("")
            b.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            r.addWidget(a, 1)
            r.addWidget(b)
            cl.addLayout(r)
            self.row_labels.append((a, b))
        self.card_err = label("", "err")
        self.card_err.setWordWrap(True)
        cl.addWidget(self.card_err)
        root.addWidget(card)

        self.timer = QTimer(self, interval=5 * 60 * 1000, timeout=self.refresh)
        self.build_rows()

    # ---- left side ----
    def connected(self, key):
        return key in self.conns and bool(unseal(self.conns[key].get("key", "")))

    def build_rows(self):
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            if w:
                w.setParent(None)  # detach now; deleteLater alone leaves it painted until the loop runs
                w.deleteLater()
        for p in self.spec["providers"]:
            row = QWidget()
            row.setObjectName("prow")
            row.setAttribute(Qt.WA_StyledBackground, True)
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 4, 0, 4)
            h.setSpacing(12)
            h.addWidget(badge(p["badge"], p["color"]))
            t = QVBoxLayout()
            t.setSpacing(0)
            t.addWidget(label(p["name"], "pname"))
            t.addWidget(label(p["desc"], "sub"))
            h.addLayout(t, 1)
            on = self.connected(p["key"])
            if on:
                if self.active != p["key"]:
                    show = QPushButton("Show")
                    show.setObjectName("connect")
                    show.clicked.connect(lambda _=False, k=p["key"]: self.show_provider(k))
                    h.addWidget(show)
                off = QPushButton("Disconnect")
                off.setObjectName("connect")
                off.clicked.connect(lambda _=False, k=p["key"]: self.unlink(k))
                h.addWidget(off)
            else:
                b = QPushButton("Connect  ›")
                b.setObjectName("connect")
                b.clicked.connect(lambda _=False, k=p["key"]: self.open_form(k))
                h.addWidget(b)
            self.rows.addWidget(row)
        if self.active is None or not self.connected(self.active):
            self.active = next((p["key"] for p in self.spec["providers"] if self.connected(p["key"])), None)
        self.render()

    def open_form(self, key):
        p = self.providers[key]
        self.form_for = key
        self.form_title.setText("Connect " + p["name"])
        self.form_hint.setText(p["hint"])
        ids = {fid: ph for fid, ph, _ in p["fields"]}
        for fid, e in self.inputs.items():
            e.clear()
            e.setVisible(fid in ids)
            e.setPlaceholderText(ids.get(fid, ""))
        self.form_err.setText("")
        self.form_go.setEnabled(True)
        self.left_stack.setCurrentIndex(1)
        self.activateWindow()
        next(e for fid, e in self.inputs.items() if fid in ids).setFocus()

    def try_connect(self):
        p = self.providers[self.form_for]
        creds = {fid: self.inputs[fid].text().strip() for fid, _, _ in p["fields"]}
        if not all(creds.values()):
            self.form_err.setText("Fill in every field.")
            return
        self.form_go.setEnabled(False)
        self.form_err.setText("Checking…")
        key = self.form_for

        def done(card, err):
            self.form_go.setEnabled(True)
            if card is None:
                self.form_err.setText(err)
                return
            stored = {k: v for k, v in creds.items() if k != "key"}
            stored["key"] = seal(creds["key"])
            self.conns[key] = stored
            self.save(self.settings)
            self.data[key] = card
            self.active = key
            self.left_stack.setCurrentIndex(0)
            self.build_rows()
        p["fetch"](creds, done)

    def unlink(self, key):
        self.conns.pop(key, None)
        self.data.pop(key, None)
        self.save(self.settings)
        if self.active == key:
            self.active = None
        self.build_rows()

    def show_provider(self, key):
        self.active = key
        self.build_rows()
        if key not in self.data:
            self.refresh()

    # ---- card ----
    def render(self):
        while self.card_badge_box.count():
            w = self.card_badge_box.takeAt(0).widget()
            if w:
                w.deleteLater()
        live = self.active is not None
        p = self.providers.get(self.active) if live else None
        d = self.data.get(self.active) if live else self.spec["sample"]
        if p:
            self.card_badge_box.addWidget(badge(p["badge"], p["color"], 22))
            self.card_title.setText(p["name"])
        else:
            self.card_badge_box.addWidget(badge(self.spec["providers"][0]["badge"],
                                                self.spec["providers"][0]["color"], 22))
            self.card_title.setText("What you'll see")
        self.chip.setText("Live" if live else "Sample")
        self.chip.setObjectName("chipLive" if live else "chip")
        self.chip.style().unpolish(self.chip)
        self.chip.style().polish(self.chip)
        if live and d is None:
            d = {"big": "…", "rows": [], "series": []}
        self.sub_left.setText(d.get("sub_left", ""))
        self.sub_left.setVisible(bool(d.get("sub_left")))
        online = d.get("online")
        self.online.setText(f"<span style='color:#30D158'>●</span> {online} online" if online is not None else "")
        self.big.setText(d.get("big", ""))
        self.sub2.setText(d.get("sub2", ""))
        self.sub2.setVisible(bool(d.get("sub2")))
        self.spark.values = d.get("series", [])
        self.spark.update()
        rows = d.get("rows", [])
        for k, (a, b) in enumerate(self.row_labels):
            a.setText(rows[k][0] if k < len(rows) else "")
            b.setText(rows[k][1] if k < len(rows) else "")
        self.card_err.setText(d.get("error", ""))

    def refresh(self):
        key = self.active
        if not key:
            return
        stored = self.conns.get(key, {})
        creds = dict(stored, key=unseal(stored.get("key", "")))
        if not creds["key"]:
            return

        def done(card, err):
            if card is None:
                old = dict(self.data.get(key) or {"big": "—", "rows": [], "series": []})
                old["error"] = err
                card = old
            self.data[key] = card
            if self.active == key:
                self.render()
        self.providers[key]["fetch"](creds, done)

    def showEvent(self, e):
        super().showEvent(e)
        self.timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()


class AnalyticsPage(ConnectPage):
    def __init__(self, family, settings, save):
        super().__init__(family, settings, save, ANALYTICS)


class RevenuePage(ConnectPage):
    def __init__(self, family, settings, save):
        super().__init__(family, settings, save, REVENUE)


def _selftest():
    assert unseal(seal("secret-123")) == "secret-123"
    assert unseal("not base64!") == ""
    assert money(124800) == "$1,248.00"
    assert len(last_days()) == 7 and last_days()[-1] == date.today()
    return datetime.now(timezone.utc) is not None
