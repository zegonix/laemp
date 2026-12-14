"""Stage 1: the legs of every switching loop, routed first so they get the shortest, widest copper."""
import sys

sys.dont_write_bytecode = True

import netroute  # noqa: E402
import pcbnew as pn  # noqa: E402
from checks import loops  # noqa: E402
from rc_common import P, dist  # noqa: E402
from routelog import RouteLog  # noqa: E402


def _shoelace(pts):
    n = len(pts)
    return 0.5 * sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))


def _find_pad(ctx, ref, num):
    for f in ctx.fps:
        if f.GetReference() == ref:
            p = f.FindPadByNumber(str(num))
            if p is not None:
                return p
    return None


def _loop_legs(ctx, loop):
    """[(length, net, pad_a, pad_b)] of the legs between pads of different footprints on one net. The loop is
    closed, so the last pad also pairs with the first."""
    pads = []
    for ref, num in loop.pads:
        p = _find_pad(ctx, ref, num)
        if p is not None:
            pads.append((ref, p))
    legs = []
    for i in range(len(pads)):
        (ra, pa), (rb, pb) = pads[i], pads[(i + 1) % len(pads)]
        net = pa.GetNetname()
        if ra == rb or not net or net != pb.GetNetname():
            continue
        legs.append((dist(P(pa.GetPosition()), P(pb.GetPosition())), net, pa, pb))
    return legs


def route_loops(ctx, c):
    """Route every loop leg on the footprints' side at max(net rule width, net class width), shortest first.
    Tracks are locked. A leg that cannot be routed on one layer is logged as failed (reason says why)."""
    log = RouteLog()
    rule_w = {n.net: float(n.min_width_mm or 0.0) for n in c.nets}
    legs = []
    for lp in c.loops:
        legs += _loop_legs(ctx, lp)
    legs.sort(key=lambda t: (t[0], t[1], t[2].GetParentFootprint().GetReference(), t[2].GetNumber()))
    # footprints' side first (leg_layers sorts), then the other outer layer; never an inner layer
    allowed = [l for l in netroute.copper_layers(ctx) if l in (pn.F_Cu, pn.B_Cu)]
    failed = {}
    for _length, net, pa, pb in legs:
        if len({netroute.components(ctx, net, [pa, pb]).find(i) for i in (0, 1)}) == 1:
            continue                                     # already joined by copper (an earlier leg or a pre-route)
        width = max(rule_w.get(net, 0.0), netroute.class_width(ctx, net))
        ok, why = netroute.route_leg(ctx, net, pa, pb, allowed, width)
        if not ok:
            failed.setdefault(net, "%s.%s to %s.%s: %s" % (
                pa.GetParentFootprint().GetReference(), pa.GetNumber(),
                pb.GetParentFootprint().GetReference(), pb.GetNumber(), why))
    for net in sorted(failed):
        log.fail(net, failed[net])
    for _length, net, _pa, _pb in legs:
        if net not in failed:
            log.ok(net)
    g = netroute.view(ctx)
    for lp in c.loops:                                   # the routed copper decides the loop area, not the pad centres
        try:
            poly = loops.loop_polygon(g, lp, routed=True)
        except KeyError:
            continue                                     # a loop pad missing from the board is the gate's finding
        area = abs(_shoelace(poly)) if len(poly) >= 3 else 0.0
        if area > float(lp.max_area_mm2):
            log.fail(lp.id, "routed area %.1f mm² > %.1f mm²" % (area, float(lp.max_area_mm2)))
    return log
