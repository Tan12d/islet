"""The handwritten "hello" strokes the island writes when the laptop starts and when it sits idle."""

import math
import re

from PySide6.QtGui import QPainterPath

# (path, duration, delay) in seconds, from the user's hello component (viewBox 638 x 200, stroke 14.9)
STROKES = (
    ("M8.69214 166.553C36.2393 151.239 61.3409 131.548 89.8191 98.0295C109.203 75.1488 119.625 49.0228 120.122 31.0026"
     "C120.37 17.6036 113.836 7.43883 101.759 7.43883C88.3598 7.43883 79.9231 17.6036 74.7122 40.9363C69.005 66.5793 "
     "64.7866 96.0036 54.1166 190.356", 0.8, 0.0),
    ("M55.1624 181.135C60.6251 133.114 81.4118 98.0479 107.963 98.0479C123.844 98.0479 133.937 110.703 131.071 128.817"
     "C129.457 139.487 127.587 150.405 125.408 163.06C122.869 178.941 130.128 191.348 152.122 191.348C184.197 191.348 "
     "219.189 173.523 237.097 145.915C243.198 136.509 245.68 128.073 245.928 119.884C246.176 104.996 237.739 93.8296 "
     "222.851 93.8296C203.992 93.8296 189.6 115.17 189.6 142.465C189.6 171.745 205.481 192.341 239.208 192.341C285.066 "
     "192.341 335.86 137.292 359.199 75.8585C365.788 58.513 368.26 42.4065 368.26 31.1512C368.26 17.8057 364.042 "
     "7.55823 352.131 7.55823C340.469 7.55823 332.777 16.6141 325.829 30.9129C317.688 47.4967 311.667 71.4162 309.203 "
     "98.4549C303 166.301 316.896 191.348 349.936 191.348C390 191.348 434.542 135.534 457.286 75.6686C463.803 58.513 "
     "466.275 42.4065 466.275 31.1512C466.275 17.8057 462.057 7.55823 450.146 7.55823C438.484 7.55823 430.792 16.6141 "
     "423.844 30.9129C415.703 47.4967 409.682 71.4162 407.218 98.4549C401.015 166.301 414.911 191.348 444.416 191.348"
     "C473.874 191.348 489.877 165.67 499.471 138.402C508.955 111.447 520.618 94.8221 544.935 94.8221C565.035 94.8221 "
     "580.916 109.71 580.916 137.75C580.916 168.768 560.792 192.093 535.362 192.341C512.984 192.589 498.285 174.475 "
     "499.774 147.179C501.511 116.907 519.873 94.8221 543.943 94.8221C557.839 94.8221 569.51 100.999 578.682 107.725"
     "C603.549 125.866 622.709 114.656 630.047 96.7186", 2.8, 0.7),
)
SPEED = 1.1                       # the demo's speed: a little slower than the original
FADE_IN, HOLD, FADE_OUT = 0.5, 1.6, 0.7
WRITE = max(d + t for _, d, t in STROKES) * SPEED


def parse(d):
    """SVG path data with absolute M and C only (all this artwork uses) -> QPainterPath."""
    path, nums = QPainterPath(), []
    for cmd, args in re.findall(r"([MC])([^MC]*)", d):
        nums = [float(n) for n in re.findall(r"-?\d*\.?\d+", args)]
        if cmd == "M":
            path.moveTo(nums[0], nums[1])
        else:
            for k in range(0, len(nums), 6):
                path.cubicTo(*nums[k:k + 6])
    return path


def sample(path, n=500):
    return [path.pointAtPercent(path.percentAtLength(path.length() * k / n)) for k in range(n + 1)]


def ease(t):   # easeInOut
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


if __name__ == "__main__":
    paths = [parse(d) for d, _, _ in STROKES]
    assert all(pth.elementCount() > 10 for pth in paths)
    r = paths[1].boundingRect()
    assert 40 < r.left() < 60 and 620 < r.right() < 640 and r.bottom() < 200, r
    assert ease(0) == 0 and ease(1) == 1 and abs(ease(0.5) - 0.5) < 1e-9 and math.isclose(WRITE, 3.85)
    print("hello ok")
