"""Proximity rules: keep-near (pad centre to pad centre) and keep-apart (edge to edge: courtyards, or a net's copper)."""
import math
import sys

sys.dont_write_bytecode = True

import gatectx  # noqa: E402,F401
import pcbnew as pn  # noqa: E402
from pcbkit.results import CheckResult, Offender  # noqa: E402
from rc_common import P, dist  # noqa: E402


def _seg_seg(a, b, c, d):
    """Minimum distance between segments ab and cd (0 when they cross)."""
    def ccw(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    if (ccw(a, b, c) * ccw(a, b, d) < 0) and (ccw(c, d, a) * ccw(c, d, b) < 0):
        return 0.0

    def ps(p, s, e):
        dx, dy = e[0] - s[0], e[1] - s[1]
        l2 = dx * dx + dy * dy
        t = 0.0 if l2 < 1e-18 else max(0.0, min(1.0, ((p[0] - s[0]) * dx + (p[1] - s[1]) * dy) / l2))
        return math.hypot(p[0] - s[0] - t * dx, p[1] - s[1] - t * dy)
    return min(ps(a, c, d), ps(b, c, d), ps(c, a, b), ps(d, a, b))


def _inside(pt, poly):
    ins = False
    n = len(poly)
    for i in range(n):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % n]
        if (y1 > pt[1]) != (y2 > pt[1]) and pt[0] < (x2 - x1) * (pt[1] - y1) / (y2 - y1) + x1:
            ins = not ins
    return ins


class _Shape:
    """Closed polygon (poly) or a segment chain (pts) fattened by `r` mm."""

    def __init__(self, pts, closed, r=0.0):
        self.pts, self.closed, self.r = pts, closed, r

    def segs(self):
        n = len(self.pts)
        if n == 1:
            return [(self.pts[0], self.pts[0])]
        last = n if self.closed else n - 1
        return [(self.pts[i], self.pts[(i + 1) % n]) for i in range(last)]


def _shape_dist(s1, s2):
    if s1.closed and _inside(s2.pts[0], s1.pts) or s2.closed and _inside(s1.pts[0], s2.pts):
        return 0.0
    d = min(_seg_seg(a, b, c, e) for a, b in s1.segs() for c, e in s2.segs())
    return max(0.0, d - s1.r - s2.r)


def _poly_pts(sps):
    """First outline of a SHAPE_POLY_SET as mm points (empty if none)."""
    if sps.OutlineCount() == 0:
        return []
    ch = sps.Outline(0)
    return [P(ch.CPoint(i)) for i in range(ch.PointCount())]


def _courtyard(fp):
    lay = pn.B_CrtYd if fp.GetLayer() == pn.B_Cu else pn.F_CrtYd
    pts = _poly_pts(fp.GetCourtyard(lay))
    if len(pts) >= 3:
        return [_Shape(pts, True)]
    bb = fp.GetBoundingBox(False)
    x0, y0, x1, y1 = (pn.ToMM(v) for v in (bb.GetX(), bb.GetY(), bb.GetRight(), bb.GetBottom()))
    return [_Shape([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], True)]


def _pad_shape(pad):
    lay = pad.GetLayer()
    try:
        pts = _poly_pts(pad.GetEffectivePolygon(lay, pn.ERROR_INSIDE))
    except Exception:  # noqa: BLE001
        pts = []
    if len(pts) < 3:
        bb = pad.GetBoundingBox()
        x0, y0, x1, y1 = (pn.ToMM(v) for v in (bb.GetX(), bb.GetY(), bb.GetRight(), bb.GetBottom()))
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return _Shape(pts, True)


def _side(g, name):
    """(shapes, label centre) of a rule side: a ref (courtyard) or 'net:<name>' (tracks and pads), or None."""
    if name.startswith("net:"):
        net = name[4:]
        shapes = [_Shape([P(t.GetStart()), P(t.GetEnd())], False, pn.ToMM(t.GetWidth()) / 2)
                  for t in g.tracks_of_net(net)]
        shapes += [_pad_shape(p) for p in g.pads_of_net(net)]
    else:
        fp = next((f for f in g.rc.fps if f.GetReference() == name), None)
        shapes = _courtyard(fp) if fp is not None else []
    if not shapes:
        return None
    xs = [p[0] for s in shapes for p in s.pts]
    ys = [p[1] for s in shapes for p in s.pts]
    return shapes, ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)


def keep_near_pads(pads, target_net):
    """The part's pads a keep-near distance is measured from: those on the target pad's net (a decoupling cap's rail
    pad, not its ground pad), or all of them when none shares the net. pcb-place's placer measures the same way."""
    same = [p for p in pads if target_net and p.GetNetname() == target_net]
    return same or pads


def check_proximity(g, c):
    offenders, notes = [], []
    worst = 0.0
    for k in c.keep_near:
        fp = next((f for f in g.rc.fps if f.GetReference() == k.ref), None)
        targets, missing = {}, []                 # a pad set (to_pads) is measured to its nearest pad
        for num in k.target_pads():
            try:
                tp = g.pad(k.to_ref, num)
                targets[num] = (P(tp.GetPosition()), tp.GetNetname())
            except KeyError:
                missing.append(num)
        if missing:
            offenders.append(Offender(k.ref, None, None, "keep-near rule target pad %s does not exist on the board"
                                      % ", ".join("%s.%s" % (k.to_ref, n) for n in missing)))
            continue
        pads = list(fp.Pads()) if fp is not None else []
        if not pads:
            offenders.append(Offender(k.ref, None, None, "%s has no pads to measure from" % k.ref))
            continue
        d, pos, num = min((dist(P(p.GetPosition()), t), P(p.GetPosition()), n)
                          for n, (t, _net) in targets.items() for p in keep_near_pads(pads, targets[n][1]))
        worst = max(worst, d / k.max_mm if k.max_mm > 0 else 0.0)
        if d > k.max_mm:
            offenders.append(Offender(k.ref, round(pos[0], 3), round(pos[1], 3),
                                      "%.2f mm from %s.%s, max %.2f mm" % (d, k.to_ref, num, k.max_mm)))
    for k in c.keep_apart:
        a, b = _side(g, k.a), _side(g, k.b)
        if a is None or b is None:
            offenders.append(Offender("%s~%s" % (k.a, k.b), None, None,
                                      "nothing to measure on the board for %s (no courtyard or copper), rule not checked"
                                      % (k.a if a is None else k.b)))
            continue
        d = min(_shape_dist(s1, s2) for s1 in a[0] for s2 in b[0])
        if d < k.min_mm:
            mx, my = (a[1][0] + b[1][0]) / 2, (a[1][1] + b[1][1]) / 2
            offenders.append(Offender("%s~%s" % (k.a, k.b), round(mx, 3), round(my, 3),
                                      "%.2f mm apart, min %.2f mm" % (d, k.min_mm)))
    return CheckResult("proximity", not offenders, worst, 1.0, offenders, notes)
