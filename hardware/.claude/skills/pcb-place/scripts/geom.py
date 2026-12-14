"""Courtyard geometry for placement: footprint courtyards, axis-aligned rectangles, per-rotation local models."""
import sys

sys.dont_write_bytecode = True

from dataclasses import dataclass  # noqa: E402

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

