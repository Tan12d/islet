"""A small 3D model of earbuds or over-ear headphones, drawn with QPainter and spinning 360 degrees.

Meshes are built once from simple solids (ellipsoids, tubes, a torus arc), then rotated, flat-shaded
and painted back to front every frame. No 3D engine needed.
"""

import math
import re

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QPen, QPolygonF

BUDS_RE = re.compile(r"bud|pod|dope|tws|\bear\b|ear ?\(|free|beam|wf-|elite|\bfit\b", re.I)


def kind_for(name):
    """'buds' for true wireless earbuds, 'headphones' for everything else (over-ear, on-ear, speakers)."""
    return "buds" if BUDS_RE.search(name or "") else "headphones"


# ---- tiny vector helpers ---------------------------------------------------
def _sub(a, b): return (a[0] - b[0], a[1] - b[1], a[2] - b[2])
def _add(a, b): return (a[0] + b[0], a[1] + b[1], a[2] + b[2])
def _mul(a, k): return (a[0] * k, a[1] * k, a[2] * k)
def _dot(a, b): return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
def _cross(a, b): return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a):
    n = math.sqrt(_dot(a, a)) or 1.0
    return (a[0] / n, a[1] / n, a[2] / n)


def _basis(axis):
    a = _norm(axis)
    h = (0, 0, 1) if abs(a[2]) < 0.9 else (1, 0, 0)
    u = _norm(_cross(a, h))
    return a, u, _cross(a, u)


# ---- solids: each face is (points, inside reference point, colour) ----------
def ellipsoid(c, r, col, nu=14, nv=10):
    faces = []
    pt = lambda i, j: (c[0] + r[0] * math.sin(math.pi * j / nv) * math.cos(2 * math.pi * i / nu),
                       c[1] + r[1] * math.cos(math.pi * j / nv),
                       c[2] + r[2] * math.sin(math.pi * j / nv) * math.sin(2 * math.pi * i / nu))
    for i in range(nu):
        for j in range(nv):
            faces.append(([pt(i, j), pt(i + 1, j), pt(i + 1, j + 1), pt(i, j + 1)], c, col))
    return faces


def tube(p0, p1, r0, r1, col, n=14, caps=True, cap_col=None):
    a, u, v = _basis(_sub(p1, p0))
    ring = lambda p, r: [_add(p, _add(_mul(u, r * math.cos(2 * math.pi * k / n)), _mul(v, r * math.sin(2 * math.pi * k / n))))
                         for k in range(n)]
    A, B = ring(p0, r0), ring(p1, r1)
    mid = _mul(_add(p0, p1), 0.5)
    faces = [([A[k], A[(k + 1) % n], B[(k + 1) % n], B[k]], mid, col) for k in range(n)]
    if caps:
        faces += [(A, mid, cap_col or col), (B, mid, cap_col or col)]
    return faces


def torus_arc(c, R, r, a0, a1, col, nu=26, nv=8):
    """A tube bent along a circle in the XY plane (a headband), from angle a0 to a1."""
    faces = []
    def pt(i, j):
        t = a0 + (a1 - a0) * i / nu
        s = 2 * math.pi * j / nv
        ring = R + r * math.cos(s)
        return (c[0] + ring * math.cos(t), c[1] + ring * math.sin(t), c[2] + r * math.sin(s))
    for i in range(nu):
        t = a0 + (a1 - a0) * (i + 0.5) / nu
        centre = (c[0] + R * math.cos(t), c[1] + R * math.sin(t), c[2])
        for j in range(nv):
            faces.append(([pt(i, j), pt(i + 1, j), pt(i + 1, j + 1), pt(i, j + 1)], centre, col))
    return faces


# ---- the two models (y is up, roughly unit size) ----------------------------
WHITE, GREY, DARK, MESH, CAP = (QColor(242, 242, 246), QColor(150, 150, 158), QColor(58, 58, 64),
                               QColor(28, 28, 32), QColor(96, 96, 104))


def _buds():
    faces = []
    for sx in (-1, 1):
        x = sx * 0.5
        head = (x, 0.38, 0.0)
        faces += ellipsoid(head, (0.34, 0.27, 0.28), WHITE, 18, 12)
        faces += ellipsoid((x - sx * 0.2, 0.36, 0.0), (0.08, 0.12, 0.12), MESH, 8, 6)   # speaker grille
        faces += tube((x + sx * 0.08, 0.22, 0.0), (x + sx * 0.14, -0.55, 0.0), 0.11, 0.095, WHITE, 14, True, GREY)
    return faces


def _headphones():
    faces = torus_arc((0, -0.15, 0), 0.95, 0.075, math.radians(14), math.radians(166), DARK)
    for sx in (-1, 1):
        x = sx * 0.95
        faces += tube((x, 0.2, 0), (x, -0.05, 0), 0.05, 0.05, GREY, 8)                       # yoke
        faces += tube((x + sx * 0.12, -0.42, 0), (x - sx * 0.1, -0.42, 0), 0.36, 0.36, DARK, 18, True, CAP)
        faces += ellipsoid((x - sx * 0.12, -0.42, 0), (0.08, 0.33, 0.33), MESH, 16, 8)       # cushion
    return faces


MODELS = {"buds": _buds(), "headphones": _headphones()}
LIGHT = _norm((-0.45, 0.6, 0.75))


def project(kind, angle, tilt=-0.28):
    """Rotate the model by angle (radians, around the vertical axis) and return faces as
    (depth, 2D points in model units, shade colour), farthest first. Pure maths, no painting."""
    ca, sa, ct, st = math.cos(angle), math.sin(angle), math.cos(tilt), math.sin(tilt)
    def rot(p):
        x, y, z = p[0] * ca + p[2] * sa, p[1], -p[0] * sa + p[2] * ca
        return (x, y * ct - z * st, y * st + z * ct)
    out = []
    for pts, ref, col in MODELS[kind]:
        q = [rot(p) for p in pts]
        # Newell's normal: works for the triangles at the ellipsoid poles (two corners coincide) too
        n = (0.0, 0.0, 0.0)
        for k, a in enumerate(q):
            n = _add(n, _cross(a, q[(k + 1) % len(q)]))
        n = _norm(n)
        if _dot(n, n) < 0.5:
            continue
        centre = _mul(tuple(map(sum, zip(*q))), 1 / len(q))
        if _dot(n, _sub(centre, rot(ref))) < 0:
            n = _mul(n, -1)
        if n[2] <= 0:          # facing away from the camera
            continue
        lit = 0.38 + 0.62 * max(0.0, _dot(n, LIGHT))
        spec = max(0.0, _dot(_norm(_add(LIGHT, (0, 0, 1))), n)) ** 24 * 0.5
        shade = QColor(min(255, int(col.red() * lit + 255 * spec)), min(255, int(col.green() * lit + 255 * spec)),
                       min(255, int(col.blue() * lit + 255 * spec)))
        persp = [(x * 4 / (4 - z), y * 4 / (4 - z)) for x, y, z in q]
        out.append((centre[2], persp, shade))
    out.sort(key=lambda f: f[0])
    return out


def draw(p, cx, cy, size, kind, t, alpha=1.0):
    """Paint the model centred on (cx, cy), about size pixels across, turning once every 6 seconds."""
    scale = size / 2.3
    p.save()
    p.setOpacity(p.opacity() * alpha)
    for _, pts, shade in project(kind, t * 2 * math.pi / 6):
        p.setPen(QPen(shade, 0.8))   # same-colour outline hides the seams between faces
        p.setBrush(shade)
        p.drawPolygon(QPolygonF([QPointF(cx + x * scale, cy - y * scale) for x, y in pts]))
    p.restore()


if __name__ == "__main__":   # self-check: both models render and turn
    assert kind_for("AirPods Pro") == "buds" and kind_for("Galaxy Buds2") == "buds"
    assert kind_for("WH-1000XM4") == "headphones" and kind_for("boAt Airdopes 141") == "buds"
    for k in MODELS:
        a, b = project(k, 0.0), project(k, 1.3)
        assert a and b, k
    print("podview ok")
