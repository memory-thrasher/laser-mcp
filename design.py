"""Design authoring: declarative shapes -> OBJ text -> .rld.

Shapes are emitted as OBJ line segments (the format obj2rld consumes), then
converted through rld.py. Coordinates are in millimeters, Y-up, and the
converter flattens to the thinnest axis automatically.

Supported primitives:
  - rect(x, y, w, h)            axis-aligned rectangle
  - circle(cx, cy, r, n)        regular n-gon approximating a circle
  - polygon(points)             arbitrary closed polygon
  - hole(...)                   inner contour (for plates with cutouts)
  - text(...)                   text -> outline (requires a font; see _text_paths)

A Design is a list of contours. Each contour becomes a closed path in the
.rld. Holes are just additional contours; the laser cuts all of them.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass
class Contour:
    """A closed polyline (list of (x, y) points)."""

    points: list[tuple[float, float]]

    def __post_init__(self) -> None:
        if len(self.points) < 2:
            raise ValueError("contour needs >= 2 points")


@dataclass
class Design:
    """A cut design: a list of closed contours."""

    contours: list[Contour] = field(default_factory=list)
    name: str = "design"

    def add(self, *points: tuple[float, float]) -> "Design":
        self.contours.append(Contour(list(points)))
        return self

    def bounds(self) -> tuple[float, float, float, float]:
        xs = [p[0] for c in self.contours for p in c.points]
        ys = [p[1] for c in self.contours for p in c.points]
        return min(xs), min(ys), max(xs), max(ys)

    def to_obj(self) -> str:
        """Emit OBJ text with one `o` object per contour and `l` line segments."""
        out = [f"o {self.name}"]
        idx = 1
        for c in self.contours:
            for (x, y) in c.points:
                out.append(f"v {x:.6f} {y:.6f} 0")
            n = len(c.points)
            for i in range(n):
                a = idx + i
                b = idx + ((i + 1) % n)
                out.append(f"l {a} {b}")
            idx += n
        return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# primitive constructors
# ---------------------------------------------------------------------------
def rect(x: float, y: float, w: float, h: float) -> Contour:
    """Axis-aligned rectangle with lower-left corner at (x, y)."""
    return Contour([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])


def circle(cx: float, cy: float, r: float, n: int = 64) -> Contour:
    """Regular n-gon approximating a circle of radius r centered at (cx, cy)."""
    if n < 3:
        raise ValueError("circle needs n >= 3")
    return Contour(
        [(cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n))
         for i in range(n)]
    )


def regular_polygon(cx: float, cy: float, r: float, sides: int, rotation: float = 0.0) -> Contour:
    """Regular polygon centered at (cx, cy)."""
    if sides < 3:
        raise ValueError("polygon needs >= 3 sides")
    return Contour(
        [(cx + r * math.cos(2 * math.pi * i / sides + rotation),
          cy + r * math.sin(2 * math.pi * i / sides + rotation))
         for i in range(sides)]
    )


def rounded_rect(x: float, y: float, w: float, h: float, r: float, seg: int = 8) -> Contour:
    """Rectangle with rounded corners of radius r."""
    if r <= 0:
        return rect(x, y, w, h)
    if r > min(w, h) / 2:
        raise ValueError("corner radius too large")
    pts: list[tuple[float, float]] = []
    # corner centers
    centers = [
        (x + r, y + r, math.pi, 1.5 * math.pi),        # bottom-left
        (x + w - r, y + r, 1.5 * math.pi, 2 * math.pi),  # bottom-right
        (x + w - r, y + h - r, 0, 0.5 * math.pi),        # top-right
        (x + r, y + h - r, 0.5 * math.pi, math.pi),      # top-left
    ]
    for (ccx, ccy, a0, a1) in centers:
        for i in range(seg + 1):
            a = a0 + (a1 - a0) * i / seg
            pts.append((ccx + r * math.cos(a), ccy + r * math.sin(a)))
    # dedupe consecutive duplicates
    out = [pts[0]]
    for p in pts[1:]:
        if p != out[-1]:
            out.append(p)
    if out[0] == out[-1]:
        out.pop()
    return Contour(out)


def slot(cx: float, cy: float, length: float, width: float, angle: float = 0.0) -> Contour:
    """A slot (obround): rectangle with semicircular ends, centered at (cx, cy)."""
    r = width / 2
    half = length / 2 - r
    pts: list[tuple[float, float]] = []
    seg = 16
    # right semicircle
    for i in range(seg + 1):
        a = -math.pi / 2 + math.pi * i / seg
        pts.append((half + r * math.cos(a), r * math.sin(a)))
    # left semicircle
    for i in range(seg + 1):
        a = math.pi / 2 + math.pi * i / seg
        pts.append((-half + r * math.cos(a), r * math.sin(a)))
    if angle:
        ca, sa = math.cos(angle), math.sin(angle)
        pts = [(px * ca - py * sa, px * sa + py * ca) for (px, py) in pts]
    pts = [(px + cx, py + cy) for (px, py) in pts]
    return Contour(pts)


def text_contour(s: str, size: float = 10.0) -> list[Contour]:
    """Convert a string to outline contours.

    Uses a built-in stroke font (simple vector glyphs) so no external font
    dependency is required. Each glyph is a set of line strokes; strokes are
    emitted as thin closed rectangles (contours) so the laser can cut them.
    For true outline text, install a font and use _text_outline().
    """
    return _stroke_text(s, size)


# ---------------------------------------------------------------------------
# built-in stroke font (for simple text without font dependencies)
# ---------------------------------------------------------------------------
# Each glyph is a list of strokes; each stroke is a list of (x, y) in a
# unit em (0..1 wide, 0..1 tall). Strokes are thin closed paths.
_STROKE_FONT: dict[str, list[list[tuple[float, float]]]] = {
    "A": [[(0, 0), (0.5, 1), (1, 0)], [(0.25, 0.4), (0.75, 0.4)]],
    "B": [[(0, 0), (0, 1), (0.7, 1), (0.9, 0.8), (0.7, 0.55), (0, 0.55)],
          [(0.7, 0.55), (0.95, 0.3), (0.7, 0), (0, 0)]],
    "C": [[(1, 0.8), (0.7, 1), (0.2, 1), (0, 0.7), (0, 0.3), (0.2, 0), (0.7, 0), (1, 0.2)]],
    "D": [[(0, 0), (0, 1), (0.6, 1), (1, 0.7), (1, 0.3), (0.6, 0), (0, 0)]],
    "E": [[(1, 1), (0, 1), (0, 0), (1, 0)], [(0, 0.5), (0.7, 0.5)]],
    "F": [[(1, 1), (0, 1), (0, 0)], [(0, 0.5), (0.7, 0.5)]],
    "G": [[(1, 0.8), (0.7, 1), (0.2, 1), (0, 0.7), (0, 0.3), (0.2, 0), (0.8, 0), (1, 0.2), (1, 0.45), (0.5, 0.45)]],
    "H": [[(0, 0), (0, 1)], [(1, 0), (1, 1)], [(0, 0.5), (1, 0.5)]],
    "I": [[(0.5, 0), (0.5, 1)]],
    "J": [[(1, 1), (1, 0.2), (0.8, 0), (0.3, 0), (0.1, 0.2)]],
    "K": [[(0, 0), (0, 1)], [(1, 1), (0, 0.45), (1, 0)]],
    "L": [[(0, 1), (0, 0), (1, 0)]],
    "M": [[(0, 0), (0, 1), (0.5, 0.4), (1, 1), (1, 0)]],
    "N": [[(0, 0), (0, 1), (1, 0), (1, 1)]],
    "O": [[(0.5, 0), (0.8, 0.15), (1, 0.5), (0.8, 0.85), (0.5, 1), (0.2, 0.85), (0, 0.5), (0.2, 0.15), (0.5, 0)]],
    "P": [[(0, 0), (0, 1), (0.7, 1), (1, 0.75), (0.7, 0.5), (0, 0.5)]],
    "Q": [[(0.5, 0), (0.8, 0.15), (1, 0.5), (0.8, 0.85), (0.5, 1), (0.2, 0.85), (0, 0.5), (0.2, 0.15), (0.5, 0)],
          [(0.6, 0.3), (1, -0.1)]],
    "R": [[(0, 0), (0, 1), (0.7, 1), (1, 0.75), (0.7, 0.5), (0, 0.5)], [(0.5, 0.5), (1, 0)]],
    "S": [[(1, 0.85), (0.7, 1), (0.2, 1), (0, 0.75), (0.2, 0.55), (0.8, 0.45), (1, 0.25), (0.8, 0), (0.2, 0), (0, 0.15)]],
    "T": [[(0, 1), (1, 1)], [(0.5, 1), (0.5, 0)]],
    "U": [[(0, 1), (0, 0.2), (0.2, 0), (0.8, 0), (1, 0.2), (1, 1)]],
    "V": [[(0, 1), (0.5, 0), (1, 1)]],
    "W": [[(0, 1), (0.25, 0), (0.5, 0.6), (0.75, 0), (1, 1)]],
    "X": [[(0, 0), (1, 1)], [(0, 1), (1, 0)]],
    "Y": [[(0, 1), (0.5, 0.5), (1, 1)], [(0.5, 0.5), (0.5, 0)]],
    "Z": [[(0, 1), (1, 1), (0, 0), (1, 0)]],
    "0": [[(0.5, 0), (0.8, 0.15), (1, 0.5), (0.8, 0.85), (0.5, 1), (0.2, 0.85), (0, 0.5), (0.2, 0.15), (0.5, 0)]],
    "1": [[(0.3, 0.8), (0.5, 1), (0.5, 0)], [(0.2, 0), (0.8, 0)]],
    "2": [[(0, 0.8), (0.2, 1), (0.8, 1), (1, 0.8), (1, 0.6), (0, 0), (1, 0)]],
    "3": [[(0, 1), (1, 1), (0.5, 0.5), (1, 0.3), (0.8, 0), (0, 0)]],
    "4": [[(0.7, 0), (0.7, 1), (0, 0.3), (1, 0.3)]],
    "5": [[(1, 1), (0, 1), (0, 0.55), (0.8, 0.55), (1, 0.35), (0.8, 0), (0, 0)]],
    "6": [[(1, 0.85), (0.7, 1), (0.2, 1), (0, 0.6), (0, 0.2), (0.2, 0), (0.8, 0), (1, 0.2), (1, 0.4), (0.8, 0.55), (0.2, 0.55), (0, 0.4)]],
    "7": [[(0, 1), (1, 1), (0.3, 0)]],
    "8": [[(0.5, 0.5), (0.2, 0.65), (0, 0.5), (0.2, 0.35), (0.5, 0.5), (0.8, 0.65), (1, 0.5), (0.8, 0.35), (0.5, 0.5),
           (0.2, 0.85), (0.5, 1), (0.8, 0.85), (0.5, 0.5), (0.2, 0.15), (0.5, 0), (0.8, 0.15), (0.5, 0.5)]],
    "9": [[(0, 0.15), (0.3, 0), (0.8, 0), (1, 0.4), (1, 0.8), (0.8, 1), (0.2, 1), (0, 0.6), (0, 0.4), (0.2, 0.25), (0.8, 0.25), (1, 0.4)]],
    "-": [[(0.1, 0.5), (0.9, 0.5)]],
    "_": [[(0, 0), (1, 0)]],
    ".": [[(0.4, 0), (0.6, 0), (0.6, 0.1), (0.4, 0.1), (0.4, 0)]],
    "/": [[(0, 0), (1, 1)]],
    " ": [],
}


def _stroke_to_contour(stroke: list[tuple[float, float]], thickness: float) -> Contour | None:
    """Turn a stroke (polyline) into a thin closed rectangle contour.

    Each segment becomes a rectangle of the given thickness. Overlapping
    rectangles are fine — the laser cuts each contour independently.
    For simplicity we emit the stroke as a single closed "outline" by
    offsetting both sides. This is approximate but works for cutting.
    """
    if len(stroke) < 2:
        return None
    # Build a thin ribbon around the polyline: offset left and right.
    # For axis-aligned or simple strokes, this gives a closed contour.
    half = thickness / 2
    left: list[tuple[float, float]] = []
    right: list[tuple[float, float]] = []
    for i in range(len(stroke) - 1):
        x0, y0 = stroke[i]
        x1, y1 = stroke[i + 1]
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy)
        if length == 0:
            continue
        nx, ny = -dy / length, dx / length  # normal
        left.append((x0 + nx * half, y0 + ny * half))
        left.append((x1 + nx * half, y1 + ny * half))
        right.append((x0 - nx * half, y0 - ny * half))
        right.append((x1 - nx * half, y1 - ny * half))
    if not left:
        return None
    # left side forward, right side backward
    contour = left + right[::-1]
    return Contour(contour)


def _stroke_text(s: str, size: float, thickness: float | None = None) -> list[Contour]:
    """Render text as thin closed contours using the built-in stroke font."""
    thickness = thickness if thickness is not None else size * 0.12
    contours: list[Contour] = []
    x_cursor = 0.0
    char_width = size * 0.6
    char_gap = size * 0.15
    for ch in s.upper():
        glyph = _STROKE_FONT.get(ch, _STROKE_FONT.get("?"))
        if glyph is None:
            x_cursor += char_width + char_gap
            continue
        for stroke in glyph:
            scaled = [(x_cursor + px * char_width, py * size) for (px, py) in stroke]
            c = _stroke_to_contour(scaled, thickness)
            if c:
                contours.append(c)
        x_cursor += char_width + char_gap
    return contours


def text(s: str, x: float = 0.0, y: float = 0.0, size: float = 10.0) -> list[Contour]:
    """Text contours positioned at (x, y)."""
    contours = _stroke_text(s, size)
    return [Contour([(px + x, py + y) for (px, py) in c.points]) for c in contours]
