"""Stage 1: the legs of every switching loop, routed first so they get the shortest, widest copper."""
import math
import sys

sys.dont_write_bytecode = True

import netroute  # noqa: E402
import pcbnew as pn  # noqa: E402
from checks import loops  # noqa: E402
import pours  # noqa: E402
from rc_common import P, U, V, dist  # noqa: E402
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


ESCAPE_MM = 1.2                   # run kept free outward from a loop IC pin that no stage-1 net uses


def escapes(ctx, c, stage_nets):
    """Strips stage 1 must keep free: outward from every pin of a loop's IC (a part of the loop with 3+ pads) whose
    net no loop leg or switching node uses (CTRL, VIN, COMP, FB ...), ESCAPE_MM beyond the pad edge, the pad's width
    plus the net clearance on each side. A ground return leg laid round the pin row walled those pins in, and nothing
    later could leave them (laemp route4: CTRL_RED/BLUE/WHITE, +15V on U4.6/U6.6, Q1-D on U2.6, ruling R27).
    An exposed pad at the part's centre gets none."""
    out = []
    rules = pours.Rules(ctx.b)
    fps = {f.GetReference(): f for f in ctx.fps}
    ics = {r for lp in c.loops for r, _n in lp.pads if r in fps and len({p.GetNumber() for p in fps[r].Pads()}) >= 3}
    for ref in sorted(ics):
        fp = fps[ref]
        fc = (U(fp.GetPosition().x), U(fp.GetPosition().y))
        for pad in fp.Pads():
            net = pad.GetNetname()
            if not net or net in stage_nets:
                continue
            pc = (U(pad.GetPosition().x), U(pad.GetPosition().y))
            dx, dy = pc[0] - fc[0], pc[1] - fc[1]
            if math.hypot(dx, dy) < 0.3:
                continue
            bb = pad.GetBoundingBox()
            hx, hy = U(bb.GetWidth()) / 2.0, U(bb.GetHeight()) / 2.0
            clr = rules.clearance(net)
            if abs(dx) >= abs(dy):
                s = 1.0 if dx > 0 else -1.0
                x0, x1 = sorted((pc[0], pc[0] + s * (hx + ESCAPE_MM)))
                rect = (x0, pc[1] - hy - clr, x1, pc[1] + hy + clr)
            else:
                s = 1.0 if dy > 0 else -1.0
                y0, y1 = sorted((pc[1], pc[1] + s * (hy + ESCAPE_MM)))
                rect = (pc[0] - hx - clr, y0, pc[0] + hx + clr, y1)
            ps = pn.SHAPE_POLY_SET()
            ch = pn.SHAPE_LINE_CHAIN()
            for x, y in ((rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])):
                ch.Append(V(x, y))
            ch.SetClosed(True)
            ps.AddOutline(ch)
            out.append(ps)
    return out


def route_loops(ctx, c):
    """Route every loop leg on the footprints' side at max(net rule width, net class width), shortest first; a
    ground (return) leg gets the loop width, the widest of the loop's other legs. Order: the loops' other legs, then
    the rest of each loop's switching node (e.g. the inductor's SW pad) at the switching legs' width, then the ground
    legs: a ground leg has to go round the converter and, routed earlier, closed the switching node off from its
    inductor on every laemp converter (ruling R24). Layers: outer copper the layer rules allow for the net. Tracks
    are locked. A leg that cannot be routed on one layer is logged as failed."""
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
    stage_nets = {n for _l, n, _a, _b, _i in legs} | {lp.sw_net for lp in c.loops if lp.sw_net}
    keep_free = escapes(ctx, c, stage_nets)
    added = {}                                           # loop id -> copper laid for it (legs, switching node)
    failed, sw_failed = {}, {}                           # (loop id, net) -> reason

    def _ids():
        return {t.m_Uuid.AsString() for t in ctx.items if ctx.alive(t)}

    def _new_since(before):
        return [t for t in ctx.items if ctx.alive(t) and t.m_Uuid.AsString() not in before]

    def route_legs(which, use_free):
        for leg in which:
            _length, net, pa, pb, lid = leg
            if len({netroute.components(ctx, net, [pa, pb]).find(i) for i in (0, 1)}) == 1:
                continue                                 # already joined by copper (an earlier leg or a pre-route)
            width = max(own_w(net), loop_w[lid]) if _is_ground(net) else own_w(net)
            # footprints' side first (leg_layers sorts), then the other outer layer; never an inner layer. route_leg
            # necks down at fine-pitch pads; a ground return leg that cannot get the loop width falls back to its own.
            # First round the pin escapes (keep_free) at the full width; when that fails, as before without them:
            # the escapes never cost a leg (ruling R27)
            before, ok = _ids(), False
            if use_free and keep_free:
                ok, why = netroute.route_leg(ctx, net, pa, pb, _outer(ctx, c, net), width, keep_free)
            if not ok:
                ok, why = netroute.route_leg(ctx, net, pa, pb, _outer(ctx, c, net), width,
                                             min_width=own_w(net) if _is_ground(net) else None)
            added.setdefault(lid, []).extend(_new_since(before))
            if not ok:
                failed.setdefault((lid, net), "%s.%s to %s.%s: %s" % (
                    pa.GetParentFootprint().GetReference(), pa.GetNumber(),
                    pb.GetParentFootprint().GetReference(), pb.GetNumber(), why))

    def route_sw(lp, use_free):
        # the switching node: every pad of sw_net joined (the loop legs only reach the loop's own pads)
        net = lp.sw_net
        if not net or not any(p.GetNetname() == net for p in ctx.pads):
            return
        width = max([own_w(n) for _l, n, _a, _b in _loop_legs(ctx, lp) if n == net] or [loop_w[lp.id] or own_w(net)])
        before, sub = _ids(), RouteLog()
        if use_free and keep_free:
            netroute.route_net(ctx, net, _outer(ctx, c, net), width, sub, keep_free)
        if not (use_free and keep_free) or sub.failed or sub.skipped:   # the escapes never cost the node either
            sub = RouteLog()
            netroute.route_net(ctx, net, _outer(ctx, c, net), width, sub)
        added.setdefault(lp.id, []).extend(_new_since(before))
        if sub.failed or sub.skipped:                    # skipped: a pad on the other side, a via is needed
            sw_failed[(lp.id, net)] = "switching node of %s: %s" % (lp.id, (sub.failed or sub.skipped)[0][1])

    def route_loop(lp, use_free):
        own = [t for t in legs if t[4] == lp.id]
        route_legs([t for t in own if not _is_ground(t[1])], use_free)
        route_sw(lp, use_free)
        route_legs([t for t in own if _is_ground(t[1])], use_free)

    def unroute(lp):
        # gone at once, not at save: the board itself must not show the discarded try (BOARD.Delete, never Remove)
        gone = {id(t) for t in added.get(lp.id, [])}
        ctx.items[:] = [t for t in ctx.items if id(t) not in gone]
        for t in added.pop(lp.id, []):
            ctx.b.Delete(t)
        for d in (failed, sw_failed):
            for k in [k for k in d if k[0] == lp.id]:
                del d[k]

    def area_of(lp):
        poly = loops.loop_polygon(netroute.view(ctx), lp, routed=True)
        return loops.polygon_area(poly) if len(poly) >= 3 else 0.0

    route_legs([t for t in legs if not _is_ground(t[1])], True)
    for lp in c.loops:
        route_sw(lp, True)
    route_legs([t for t in legs if _is_ground(t[1])], True)
    if keep_free:
        # a loop the escapes pushed over its area limit is routed again without them; when it is over the limit
        # without them too, the escapes stay (the loop fails either way, the pins keep their way out)
        for lp in c.loops:
            try:
                a1 = area_of(lp)
            except KeyError:
                continue
            if a1 <= float(lp.max_area_mm2):
                continue
            unroute(lp)
            route_loop(lp, False)
            if area_of(lp) > float(lp.max_area_mm2):   # over the limit either way: keep the pins' way out
                unroute(lp)
                route_loop(lp, True)
    fail_by_net = {}
    for (lid, net), why in sorted(failed.items()):
        fail_by_net.setdefault(net, why)
    sw_by_net = {}
    for (lid, net), why in sorted(sw_failed.items()):
        sw_by_net.setdefault(net, why)
    for net in sorted(fail_by_net):
        log.fail(net, fail_by_net[net])
    for net in sorted(n for n in sw_by_net if n not in fail_by_net):
        log.fail(net, sw_by_net[net])
    for _length, net, _pa, _pb, _lid in legs:
        if net not in fail_by_net and net not in sw_by_net:
            log.ok(net)
    for lp in c.loops:
        if lp.sw_net and lp.sw_net not in fail_by_net and lp.sw_net not in sw_by_net \
                and any(p.GetNetname() == lp.sw_net for p in ctx.pads):
            log.ok(lp.sw_net)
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
