"""Courtyard geometry for placement: footprint courtyards, axis-aligned rectangles, per-rotation local models."""
import math
import sys

sys.dont_write_bytecode = True

from dataclasses import dataclass  # noqa: E402

import numpy as np  # noqa: E402

import pcbnew as pn  # noqa: E402

PAD_FALLBACK_MM = 0.25


@dataclass(frozen=True)
class Rect:
    x0: float
    y0: float
    x1: float
    y1: float

    def moved(self, dx, dy):
        return Rect(self.x0 + dx, self.y0 + dy, self.x1 + dx, self.y1 + dy)

    def grown(self, m):
        return Rect(self.x0 - m, self.y0 - m, self.x1 + m, self.y1 + m)

    def union(self, o):
        return Rect(min(self.x0, o.x0), min(self.y0, o.y0), max(self.x1, o.x1), max(self.y1, o.y1))

    @property
    def width(self):
        return self.x1 - self.x0

    @property
    def height(self):
        return self.y1 - self.y0


def overlaps(a, b):
    """True when two rectangles share area (touching edges do not overlap)."""
    eps = 1e-6
    return a.x0 < b.x1 - eps and b.x0 < a.x1 - eps and a.y0 < b.y1 - eps and b.y0 < a.y1 - eps


BOTH = frozenset(("F", "B"))


def is_tht(fp):
    """True when the footprint has a drilled pad, plated (PTH) or not (NPTH, e.g. the locating holes of laemp's
    RaspberryPi_Pico_W_SMD): leads or pegs go through the board, so it occupies both sides."""
    return any(p.GetAttribute() in (pn.PAD_ATTRIB_PTH, pn.PAD_ATTRIB_NPTH) for p in fp.Pads())


def fp_sides(fp):
    """Board sides the footprint occupies: {'F'} or {'B'} for SMD-only parts, both for parts with a drilled pad."""
    if is_tht(fp):
        return BOTH
    return frozenset(("B",)) if fp.IsFlipped() else frozenset(("F",))


def tagged(obstacles):
    """Obstacles as [(SHAPE_POLY_SET, sides)]: a plain SHAPE_POLY_SET blocks both sides."""
    return [o if isinstance(o, tuple) else (o, BOTH) for o in obstacles]


class Area:
    """Containment test of a rectangle in a SHAPE_POLY_SET: bounding-box compare for a plain rectangle, else a
    summed-area table of cells whose centre is outside the polygon (the fit test is off by up to one cell at the
    outline). inside() takes an (x0, y0, x1, y1) tuple."""
    MASK_GRID_MM = 0.5
    EPS = 1e-6

    def __init__(self, poly):
        if poly.OutlineCount() == 0:
            raise ValueError("board area has no outline")
        bb = poly.BBox()
        self.x0, self.y0 = pn.ToMM(bb.GetLeft()), pn.ToMM(bb.GetTop())
        self.x1, self.y1 = pn.ToMM(bb.GetRight()), pn.ToMM(bb.GetBottom())
        poly_area = pn.ToMM(pn.ToMM(poly.Area()))
        self.simple = (poly.OutlineCount() == 1 and poly.HoleCount(0) == 0
                       and abs(poly_area - (self.x1 - self.x0) * (self.y1 - self.y0)) < 1e-3)
        if not self.simple:
            g = self.MASK_GRID_MM
            self.nx = max(1, int(math.ceil((self.x1 - self.x0) / g)))
            self.ny = max(1, int(math.ceil((self.y1 - self.y0) / g)))
            bad = np.zeros((self.ny + 1, self.nx + 1), dtype=np.int32)
            cells = np.zeros((self.ny, self.nx), dtype=np.int32)
            for j in range(self.ny):
                for i in range(self.nx):
                    p = pn.VECTOR2I(int(pn.FromMM(self.x0 + (i + 0.5) * g)), int(pn.FromMM(self.y0 + (j + 0.5) * g)))
                    cells[j, i] = 0 if poly.Contains(p) else 1
            bad[1:, 1:] = cells.cumsum(0).cumsum(1)
            self.bad = bad.tolist()

    def inside(self, r):
        eps = self.EPS
        if r[0] < self.x0 - eps or r[1] < self.y0 - eps or r[2] > self.x1 + eps or r[3] > self.y1 + eps:
            return False
        if self.simple:
            return True
        g = self.MASK_GRID_MM
        i0 = max(0, int(math.floor((r[0] - self.x0) / g + eps)))
        j0 = max(0, int(math.floor((r[1] - self.y0) / g + eps)))
        i1 = min(self.nx, int(math.ceil((r[2] - self.x0) / g - eps)))
        j1 = min(self.ny, int(math.ceil((r[3] - self.y0) / g - eps)))
        if i1 <= i0 or j1 <= j0:
            return True
        b = self.bad
        return b[j1][i1] - b[j0][i1] - b[j1][i0] + b[j0][i0] == 0


def _box_rect(bb):
    return Rect(pn.ToMM(bb.GetLeft()), pn.ToMM(bb.GetTop()), pn.ToMM(bb.GetRight()), pn.ToMM(bb.GetBottom()))


def outline_rects(poly_set):
    """Bounding rectangle of every outline of a SHAPE_POLY_SET."""
    return [_box_rect(poly_set.Outline(i).BBox()) for i in range(poly_set.OutlineCount())]


def courtyard(fp):
    """Courtyard of a footprint as a SHAPE_POLY_SET in board coordinates: the courtyard layer on the footprint's side,
    else the other side's, else the pad bounding box grown by 0.25 mm."""
    first = pn.B_CrtYd if fp.IsFlipped() else pn.F_CrtYd
    second = pn.F_CrtYd if fp.IsFlipped() else pn.B_CrtYd
    for layer in (first, second):
        cy = fp.GetCourtyard(layer)
        if cy is not None and cy.OutlineCount() > 0:
            return pn.SHAPE_POLY_SET(cy)
    pads = list(fp.Pads())
    out = pn.SHAPE_POLY_SET()
    if not pads:
        return out
    x0 = min(p.GetBoundingBox().GetLeft() for p in pads)
    y0 = min(p.GetBoundingBox().GetTop() for p in pads)
    x1 = max(p.GetBoundingBox().GetRight() for p in pads)
    y1 = max(p.GetBoundingBox().GetBottom() for p in pads)
    m = pn.FromMM(PAD_FALLBACK_MM)
    ol = pn.SHAPE_LINE_CHAIN()
    for x, y in ((x0 - m, y0 - m), (x1 + m, y0 - m), (x1 + m, y1 + m), (x0 - m, y1 + m)):
        ol.Append(pn.VECTOR2I(int(x), int(y)))
    ol.SetClosed(True)
    out.AddOutline(ol)
    return out


def courtyard_rect(fp):
    """Bounding rectangle (mm, board coordinates) of the footprint's courtyard."""
    rects = outline_rects(courtyard(fp))
    if not rects:               # no courtyard and no pads: a zero-size rectangle at the footprint origin
        pos = fp.GetPosition()
        x, y = pn.ToMM(pos.x), pn.ToMM(pos.y)
        return Rect(x, y, x, y)
    r = rects[0]
    for o in rects[1:]:
        r = r.union(o)
    return r


def local_model(fp, rot):
    """Footprint at origin turned to `rot` degrees: (courtyard Rect, [(pad number, net name, x, y)]) in mm.
    Built on a detached copy so side, flip and library quirks are handled by pcbnew itself."""
    c = pn.FOOTPRINT(fp)
    c.SetPosition(pn.VECTOR2I(0, 0))
    c.SetOrientationDegrees(rot)
    pads = [(p.GetNumber(), p.GetNetname(), pn.ToMM(p.GetPosition().x), pn.ToMM(p.GetPosition().y))
            for p in c.Pads()]
    return courtyard_rect(c), pads

