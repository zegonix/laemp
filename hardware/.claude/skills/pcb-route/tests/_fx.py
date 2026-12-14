import _paths  # noqa: F401
import sys

sys.dont_write_bytecode = True
import pcbnew as pn  # noqa: E402
from pcbkit.constraints import Block, Constraints, KeepApart, Loop, NetRule, Source  # noqa: E402

SRC = Source("user", "test")
BOOST_MEMBERS = ["U1", "L1", "D1", "C1", "C2", "C3", "R1", "R2"]


def boost_loop():
    return Loop("U1_loop", "B1", [("U1", "1"), ("D1", "2"), ("D1", "1"), ("C2", "1"), ("C2", "2"), ("U1", "2")],
                30.0, "SW", 5.0, SRC)


def boost_block():
    return Block("B1", "boost", "U1", list(BOOST_MEMBERS), None, SRC)


def cons(**kw):
    return Constraints(board="proj", **kw)


def compact_loop(ctx):
    """Pull D1/C2 of the boost fixture in (in memory). Its own placement forces a one-layer GND return to wrap
    round the loop (routed area ~71 mm2), which also walls in the FB pin."""
    import rc_common
    for f in ctx.fps:
        if f.GetReference() == "D1":
            f.SetPosition(rc_common.V(26.5, 22.0))
        elif f.GetReference() == "C2":
            f.SetPosition(rc_common.V(24.0, 29.0))


def tracks_of(ctx, net):
    return [t for t in ctx.b.Tracks() if t.GetNetname() == net and t.GetClass() == "PCB_TRACK"]


def seg_dist_pt(a, c, p):
    import math
    dx, dy = c[0] - a[0], c[1] - a[1]
    l2 = dx * dx + dy * dy
    t = 0.0 if l2 < 1e-12 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def min_dist_tracks(ctx, net_a, net_b):
    """Smallest edge-to-edge distance (mm) between the tracks of net_a and the copper (tracks, pads) of net_b."""
    U = pn.ToMM
    best = 1e9
    for t in tracks_of(ctx, net_a):
        a, c = (U(t.GetStart().x), U(t.GetStart().y)), (U(t.GetEnd().x), U(t.GetEnd().y))
        n = max(1, int(((c[0] - a[0]) ** 2 + (c[1] - a[1]) ** 2) ** 0.5 / 0.05 + 1))
        pts = [(a[0] + (c[0] - a[0]) * k / n, a[1] + (c[1] - a[1]) * k / n) for k in range(n + 1)]
        ra = U(t.GetWidth()) / 2
        for o in tracks_of(ctx, net_b):
            oa, oc = (U(o.GetStart().x), U(o.GetStart().y)), (U(o.GetEnd().x), U(o.GetEnd().y))
            for p in pts:
                best = min(best, seg_dist_pt(oa, oc, p) - ra - U(o.GetWidth()) / 2)
        for pad in ctx.pads:
            if pad.GetNetname() != net_b:
                continue
            bb = pad.GetBoundingBox()
            x0, y0, x1, y1 = U(bb.GetLeft()), U(bb.GetTop()), U(bb.GetRight()), U(bb.GetBottom())
            for p in pts:
                dx, dy = max(x0 - p[0], 0, p[0] - x1), max(y0 - p[1], 0, p[1] - y1)
                best = min(best, (dx * dx + dy * dy) ** 0.5 - ra)
    return best


__all__ = ["SRC", "boost_loop", "boost_block", "cons", "tracks_of", "min_dist_tracks", "NetRule", "KeepApart"]
