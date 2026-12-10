"""Island pets: small drawn animals that wander inside the closed island. Point at one and it hops with a heart."""
import math
import random

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen

KINDS = {"cat": ("Cat", "#F2A65A"), "dog": ("Dog", "#C8A27A"), "slime": ("Slime", "#64D2FF")}
W, H = 64, 56      # drawing box of one pet, before scaling
SCALE = 0.5        # pets are drawn at half size inside the island
STEP = 1 / 30      # pets move 30 times a second


class Sprite:
    def __init__(self, kind):
        self.kind, self.colour = kind, QColor(KINDS[kind][1])
        self.x, self.dir = random.uniform(0, 40), random.choice((-1, 1))
        self.state, self.t, self.until, self.idle, self.heart, self.hop = "walk", 0, 60, 0, 0, 0.0

    def tick(self, room):
        """One step; room = how far the pet can walk, in drawing units."""
        self.t += 1
        if self.t >= self.until:
            self.idle += self.state != "walk"
            self.state = "sleep" if self.idle > 6 else random.choice(("walk", "walk", "idle", "sit"))
            if self.state == "walk":
                self.idle = 0
                self.dir = random.choice((-1, 1)) if random.random() < 0.4 else self.dir
            self.until = self.t + random.randint(60, 200) * (3 if self.state == "sleep" else 1)
        if self.state == "walk":
            self.x += self.dir * (1.6 if self.kind != "slime" else 1.0)
        if self.x < 0 or self.x > room - W:   # also when the island shrinks under it
            self.dir = 1 if self.x < 0 else -1
            self.x = max(0.0, min(room - W, self.x))
        self.heart = max(0, self.heart - 1)
        self.hop = max(0.0, self.hop - 1.5)

    def poke(self):
        if not self.heart:
            self.heart, self.idle, self.hop = 40, 0, 14
            self.state, self.until = "idle", self.t + 50

    # ---- drawing (facing right; flipped when walking left), in a W x H box ----
    def draw(self, p):
        p.save()
        p.translate(0, -self.hop)
        if self.heart:
            p.setFont(QFont("Segoe UI Symbol", 13))
            p.setPen(QColor("#FF375F"))
            p.drawText(QRectF(0, -6, W, 22), Qt.AlignHCenter, "♥")
        if self.state == "sleep":
            p.setFont(QFont("Segoe UI", 11, QFont.Bold))
            p.setPen(QColor(255, 255, 255, 200))
            p.drawText(QRectF(W - 22, (self.t // 20) % 3, 24, 18), Qt.AlignLeft, "z" * (1 + (self.t // 30) % 3))
        if self.dir < 0:
            p.translate(W, 0)
            p.scale(-1, 1)
        p.translate(0, H - 50)
        getattr(self, "draw_" + self.kind)(p)
        p.restore()

    def legs(self, p, xs, top, length):
        walking = self.state == "walk"
        p.setPen(QPen(self.colour.darker(130), 4, Qt.SolidLine, Qt.RoundCap))
        for n, x in enumerate(xs):
            swing = math.sin(self.t * 0.35 + n * math.pi) * 3 if walking else 0
            p.drawLine(QPointF(x, top), QPointF(x + swing, top + length))

    def eyes(self, p, pts):
        p.setPen(QPen(QColor("#1c1c1e"), 2, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(QColor("#1c1c1e"))
        blink = self.t % 90 < 4
        for x, y in pts:
            if self.state == "sleep" or blink:
                p.drawLine(QPointF(x - 2, y), QPointF(x + 2, y))
            else:
                p.drawEllipse(QPointF(x, y), 1.8, 2.2)

    def draw_cat(self, p):
        sit = self.state in ("sit", "sleep")
        c = self.colour
        p.setPen(QPen(c.darker(115), 4, Qt.SolidLine, Qt.RoundCap))
        sway = math.sin(self.t * 0.12) * 4
        tail = QPainterPath(QPointF(14, 30))
        tail.cubicTo(4, 26, 2 + sway, 14, 8 + sway, 8)
        p.setBrush(Qt.NoBrush)
        p.drawPath(tail)
        if not sit:
            self.legs(p, (18, 24, 34, 40), 34, 12)
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawEllipse(QRectF(12, 22 if not sit else 26, 34, 18 if not sit else 20))
        hx, hy = 44, 22 if not sit else 24
        for ear in ((hx - 9, hy - 6, hx - 6, hy - 16, hx - 1, hy - 8), (hx + 1, hy - 8, hx + 6, hy - 16, hx + 9, hy - 6)):
            p.drawPolygon([QPointF(ear[0], ear[1]), QPointF(ear[2], ear[3]), QPointF(ear[4], ear[5])])
        p.drawEllipse(QPointF(hx, hy), 11, 10)
        self.eyes(p, ((hx - 4, hy - 1), (hx + 5, hy - 1)))
        p.setPen(QPen(QColor("#FF6482"), 2))
        p.drawPoint(QPointF(hx + 1, hy + 3))

    def draw_dog(self, p):
        sit = self.state in ("sit", "sleep")
        c = self.colour
        p.setPen(QPen(c.darker(115), 4, Qt.SolidLine, Qt.RoundCap))
        wag = math.sin(self.t * (0.6 if self.heart else 0.2)) * 5
        p.drawLine(QPointF(13, 27), QPointF(5, 18 + wag))
        if not sit:
            self.legs(p, (18, 24, 34, 40), 34, 12)
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(11, 21 if not sit else 25, 36, 18 if not sit else 21), 9, 9)
        hx, hy = 45, 21 if not sit else 23
        p.drawEllipse(QPointF(hx, hy), 10, 10)
        p.drawRoundedRect(QRectF(hx + 4, hy, 10, 7), 3, 3)   # snout
        p.setBrush(c.darker(140))
        p.drawEllipse(QRectF(hx - 10, hy - 6, 7, 14))   # floppy ear
        p.setBrush(QColor("#1c1c1e"))
        p.drawEllipse(QPointF(hx + 13, hy + 2), 2, 1.8)
        self.eyes(p, ((hx + 3, hy - 3),))

    def draw_slime(self, p):
        squash = 1 + (0.12 * math.sin(self.t * 0.3) if self.state == "walk" else 0.04 * math.sin(self.t * 0.08))
        w, h = 40 * squash, 26 / squash
        c = QColor(self.colour)
        c.setAlpha(225)
        body = QPainterPath()
        body.moveTo(32 - w / 2, 48)
        body.cubicTo(32 - w / 2, 48 - h * 1.2, 32 + w / 2, 48 - h * 1.2, 32 + w / 2, 48)
        body.closeSubpath()
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawPath(body)
        p.setBrush(QColor(255, 255, 255, 120))
        p.drawEllipse(QPointF(32 - w / 4, 48 - h * 0.65), 4, 2.5)
        self.eyes(p, ((30, 48 - h * 0.45), (39, 48 - h * 0.45)))


class Yard:
    """The pets picked in Settings > Pets, living in a strip of the closed island."""

    def __init__(self):
        self.sprites, self.acc = [], 0.0

    def sync(self, settings):
        cfg = settings.get("pets", {})
        want = [k for k in KINDS if cfg.get(k, k == "cat")] if settings.get("pets_on") else []   # cat by default
        self.sprites = [s for s in self.sprites if s.kind in want]
        have = {s.kind for s in self.sprites}
        self.sprites += [Sprite(k) for k in want if k not in have]

    def width(self):
        """Extra island width the yard needs."""
        return 30 + 40 * len(self.sprites) if self.sprites else 0

    def step(self, dt, rect):
        self.acc = min(self.acc + dt, 0.2)
        while self.acc >= STEP:
            self.acc -= STEP
            for s in self.sprites:
                s.tick(rect.width() / SCALE)

    def poke_at(self, pt, rect):
        for s in self.sprites:
            if self.box(s, rect).contains(pt):
                s.poke()

    def box(self, s, rect):
        return QRectF(rect.left() + s.x * SCALE, rect.bottom() - H * SCALE, W * SCALE, H * SCALE)

    def draw(self, p, rect):
        p.save()
        p.setClipRect(rect.adjusted(0, -8, 0, 0))
        for s in self.sprites:
            p.save()
            p.translate(self.box(s, rect).topLeft())
            p.scale(SCALE, SCALE)
            s.draw(p)
            p.restore()
        p.restore()


if __name__ == "__main__":   # self-check: pets stay inside their yard
    from PySide6.QtGui import QGuiApplication, QImage
    app = QGuiApplication([])
    y = Yard()
    y.sync({"pets_on": True, "pets": {"dog": True, "slime": True}})
    assert [s.kind for s in y.sprites] == ["cat", "dog", "slime"]
    r = QRectF(0, 0, 120, 30)
    for _ in range(3000):
        y.step(STEP, r)
        assert all(0 <= s.x <= r.width() / SCALE - W for s in y.sprites)
    img = QImage(120, 30, QImage.Format_ARGB32)
    p = QPainter(img)
    y.draw(p, r)
    p.end()
    y.sync({"pets_on": False})
    assert not y.sprites
    print("PETS OK")
