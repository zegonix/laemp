"""Stage 1: the legs of every switching loop, routed first so they get the shortest, widest copper."""
import sys

sys.dont_write_bytecode = True

import netroute  # noqa: E402
import pcbnew as pn  # noqa: E402
from checks import loops  # noqa: E402
from rc_common import P, dist  # noqa: E402
from routelog import RouteLog  # noqa: E402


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


def _is_ground(net):
    return "GND" in net.upper()


def _outer(ctx, c, net):
    """Outer copper layers the layer rules allow for `net` (loop legs and switching nodes stay off inner layers)."""
    return [l for l in netroute.allowed_layers(ctx, c, net) if l in (pn.F_Cu, pn.B_Cu)]


def route_loops(ctx, c):
    """Route every loop leg on the footprints' side at max(net rule width, net class width), shortest first; a
    ground (return) leg gets the loop width, the widest of the loop's other legs. Then the rest of each loop's
    switching node (e.g. the inductor's SW pad) at the switching legs' width. Layers: outer copper the layer rules
    allow for the net. Tracks are locked. A leg that cannot be routed on one layer is logged as failed."""
    log = RouteLog()
    rule_w = {n.net: float(n.min_width_mm or 0.0) for n in c.nets}

    def own_w(net):
        return max(rule_w.get(net, 0.0), netroute.class_width(ctx, net))

    legs, loop_w = [], {}
    for lp in c.loops:
        lp_legs = _loop_legs(ctx, lp)
        loop_w[lp.id] = max([own_w(n) for _l, n, _a, _b in lp_legs if not _is_ground(n)] or [0.0])
        legs += [(length, net, pa, pb, lp.id) for length, net, pa, pb in lp_legs]
    legs.sort(key=lambda t: (t[0], t[1], t[2].GetParentFootprint().GetReference(), t[2].GetNumber()))
    failed = {}
    for _length, net, pa, pb, lid in legs:
        if len({netroute.components(ctx, net, [pa, pb]).find(i) for i in (0, 1)}) == 1:
            continue                                     # already joined by copper (an earlier leg or a pre-route)
        width = max(own_w(net), loop_w[lid]) if _is_ground(net) else own_w(net)
        # footprints' side first (leg_layers sorts), then the other outer layer; never an inner layer
        ok, why = netroute.route_leg(ctx, net, pa, pb, _outer(ctx, c, net), width)
        if not ok:
            failed.setdefault(net, "%s.%s to %s.%s: %s" % (
                pa.GetParentFootprint().GetReference(), pa.GetNumber(),
                pb.GetParentFootprint().GetReference(), pb.GetNumber(), why))
    for net in sorted(failed):
        log.fail(net, failed[net])
    for _length, net, _pa, _pb, _lid in legs:
        if net not in failed:
            log.ok(net)
    # the switching node: every pad of sw_net joined (the loop legs only reach the loop's own pads)
    for lp in c.loops:
        net = lp.sw_net
        if not net or not any(p.GetNetname() == net for p in ctx.pads):
            continue
        width = max([own_w(n) for _l, n, _a, _b in _loop_legs(ctx, lp) if n == net] or [loop_w[lp.id] or own_w(net)])
        sub = RouteLog()
        netroute.route_net(ctx, net, _outer(ctx, c, net), width, sub)
        if sub.failed:
            log.fail(net, "switching node of %s: %s" % (lp.id, sub.failed[0][1]))
        elif net not in failed:
            log.ok(net)
    g = netroute.view(ctx)
    for lp in c.loops:                                   # the routed copper decides the loop area, not the pad centres
        try:
            poly = loops.loop_polygon(g, lp, routed=True)
        except KeyError:
            continue                                     # a loop pad missing from the board is the gate's finding
        area = loops.polygon_area(poly) if len(poly) >= 3 else 0.0
        if area > float(lp.max_area_mm2):
            log.fail(lp.id, "routed area %.1f mm² > %.1f mm²" % (area, float(lp.max_area_mm2)))
    return log
