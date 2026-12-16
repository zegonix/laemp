"""Stage 1: the legs of every switching loop, routed first so they get the shortest, widest copper."""
import sys

sys.dont_write_bytecode = True

import netroute  # noqa: E402
import pcbnew as pn  # noqa: E402
import pours  # noqa: E402
import vias  # noqa: E402
import widthsnap  # noqa: E402
from checks import loops  # noqa: E402
from rc_common import MM, P, V, dist, pad_min_dim  # noqa: E402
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


def plane_net(c, net):
    """True when the constraints give `net` a pour on a plane layer (a `no_tracks` layer, e.g. the In1 GND plane)."""
    planes = {lr.layer for lr in c.layers if lr.no_tracks}
    return any(p.net == net and set(p.layers) & planes for p in c.pours)


ESCAPE_MM = 1.5                   # run kept free outward from an IC's other pins next to a plane via


def _pin_ways_out(pad, net, keep):
    """Areas a plane via next to `pad` must stay out of: the outward way (ESCAPE_MM beyond the pad edge, as wide as
    the pin) of every other-net pin of the same IC (3+ pads), grown by `keep` (via radius + clearance + half the
    minimum track). Without it the via next to an LED driver's GND pin 3 sat 0.5 mm in front of COMP pin 2 and
    walled it in (laemp U2/U3/U6, ruling R28)."""
    fp = pad.GetParentFootprint()
    if fp is None or len({p.GetNumber() for p in fp.Pads()}) < 3:
        return []
    fc = P(fp.GetPosition())
    out = []
    for p in fp.Pads():
        if p.GetNetname() == net or not p.GetNetname():
            continue
        pc = P(p.GetPosition())
        dx, dy = pc[0] - fc[0], pc[1] - fc[1]
        if abs(dx) < 0.3 and abs(dy) < 0.3:
            continue                                     # an exposed pad at the centre leaves through vias
        bb = p.GetBoundingBox()
        hx, hy = pn.ToMM(bb.GetWidth()) / 2.0, pn.ToMM(bb.GetHeight()) / 2.0
        if abs(dx) >= abs(dy):
            s = 1.0 if dx > 0 else -1.0
            xs = sorted((pc[0], pc[0] + s * (hx + ESCAPE_MM)))
            rect = (xs[0], pc[1] - hy, xs[1], pc[1] + hy)
        else:
            s = 1.0 if dy > 0 else -1.0
            ys = sorted((pc[1], pc[1] + s * (hy + ESCAPE_MM)))
            rect = (pc[0] - hx, ys[0], pc[0] + hx, ys[1])
        ps = pn.SHAPE_POLY_SET()
        ch = pn.SHAPE_LINE_CHAIN()
        for x, y in ((rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])):
            ch.Append(V(x, y))
        ch.SetClosed(True)
        ps.AddOutline(ch)
        ps.Inflate(MM(keep), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS, MM(0.02))
        out.append(ps)
    return out


def plane_leg(ctx, c, net, pa, pb, trunk):
    """Join pa and pb through the plane instead of a surface leg: a locked through via next to each pad with a locked
    stub at the pad's width (the trunk, or the pad's branch width: one run from pad to via). A surface ground return
    laid round the IC walled in its other pins (laemp U2/U4/U6: CTRL_*, +15V, ruling R28). Returns ([(pad, via
    centre)], '') or (None, reason); nothing is left on the board when a pad finds no spot."""
    rules = pours.Rules(ctx.b)
    dia, drill = rules.via(net)
    area = pours.board_area(ctx.b, rules.edge_mm + dia / 2.0)
    kos_via = [pn.SHAPE_POLY_SET(z.Outline()) for z in ctx.b.Zones() if z.GetIsRuleArea() and z.GetDoNotAllowVias()]
    kos_trk = {}
    for z in ctx.b.Zones():
        if z.GetIsRuleArea() and z.GetDoNotAllowTracks():
            for l in (pn.F_Cu, pn.B_Cu):
                if z.IsOnLayer(l):
                    kos_trk.setdefault(l, []).append(pn.SHAPE_POLY_SET(z.Outline()))
    made, out = [], []
    r_keep = dia / 2.0 + rules.clearance(net) + rules.min_track_mm / 2.0
    for p in (pa, pb):
        layer = p.GetLayer() if p.GetLayer() in (pn.F_Cu, pn.B_Cu) else pn.F_Cu
        near = list(ctx.pads) + [t for t in ctx.items if ctx.alive(t)]
        own = [t for t in ctx.items if ctx.alive(t) and t.GetClass() == "PCB_VIA" and t.GetNetname() == net]
        w = min(trunk, pad_min_dim(p, layer))
        spot = vias.plane_via_spot(ctx.b, p, rules, net, near, kos_via, kos_trk, area, own, None, w,
                                   _pin_ways_out(p, net, r_keep))
        if spot is None:
            for it in made:
                ctx.items[:] = [x for x in ctx.items if x is not it]
                ctx.b.Delete(it)
            return None, "no room for a plane via next to %s.%s" % (p.GetParentFootprint().GetReference(), p.GetNumber())
        q, w = spot
        v = pn.PCB_VIA(ctx.b)
        v.SetViaType(pn.VIATYPE_THROUGH)
        v.SetPosition(V(*q))
        v.SetWidth(MM(dia))
        v.SetDrill(MM(drill))
        v.SetNet(p.GetNet())
        v.SetLocked(True)
        ctx.b.Add(v)
        ctx.items.append(v)
        t = ctx.add_track(p, layer, P(p.GetPosition()), q, w)
        t.SetLocked(True)
        made += [v, t]
        out.append((p, q))
    return out, ""


def route_loops(ctx, c):
    """Route every loop leg on the footprints' side at max(net rule width, net class width), shortest first; a
    ground (return) leg gets the loop width, the widest of the loop's other legs. Order: the loops' other legs, then
    the rest of each loop's switching node (e.g. the inductor's SW pad) at the switching legs' width, then the ground
    legs: a ground leg has to go round the converter and, routed earlier, closed the switching node off from its
    inductor on every laemp converter (ruling R24). Layers: outer copper the layer rules allow for the net. Tracks
    are locked. A leg that cannot be routed on one layer is logged as failed."""
    log = RouteLog()
    def own_w(net):                                      # one width per net trunk (ruling R28)
        return netroute.trunk_width(ctx, c, net)

    legs = []
    for lp in c.loops:
        lp_legs = _loop_legs(ctx, lp)
        legs += [(length, net, pa, pb, lp.id) for length, net, pa, pb in lp_legs]
    legs.sort(key=lambda t: (t[0], t[1], t[2].GetParentFootprint().GetReference(), t[2].GetNumber()))
    failed = {}
    plane_vias = {}                                      # loop id -> [(pad, via centre)] of its plane returns

    def route_legs(which):
        for _length, net, pa, pb, lid in which:
            if len({netroute.components(ctx, net, [pa, pb]).find(i) for i in (0, 1)}) == 1:
                continue                                 # already joined by copper (an earlier leg or a pre-route)
            width = own_w(net)
            if _is_ground(net) and plane_net(c, net):
                # the return goes down to the plane next to both pads (ruling R28): no surface leg round the IC
                joined, why = plane_leg(ctx, c, net, pa, pb, width)
                if joined:
                    log.notes.append("%s: %s.%s to %s.%s through the plane, vias at %s" % (
                        lid, pa.GetParentFootprint().GetReference(), pa.GetNumber(),
                        pb.GetParentFootprint().GetReference(), pb.GetNumber(),
                        ", ".join("(%.2f, %.2f)" % q for _p, q in joined)))
                    plane_vias[lid] = plane_vias.get(lid, []) + joined
                    continue
            # footprints' side first (leg_layers sorts), then the other outer layer; never an inner layer. One width
            # per run: the trunk, or a branch at a fine-pitch pad (route_leg)
            ok, why = netroute.route_leg(ctx, net, pa, pb, _outer(ctx, c, net), width)
            if not ok:
                failed.setdefault(net, "%s.%s to %s.%s: %s" % (
                    pa.GetParentFootprint().GetReference(), pa.GetNumber(),
                    pb.GetParentFootprint().GetReference(), pb.GetNumber(), why))

    route_legs([t for t in legs if not _is_ground(t[1])])
    # the switching node: every pad of sw_net joined (the loop legs only reach the loop's own pads)
    sw_failed = {}
    for lp in c.loops:
        net = lp.sw_net
        if not net or not any(p.GetNetname() == net for p in ctx.pads):
            continue
        width = own_w(net)
        sub = RouteLog()
        netroute.route_net(ctx, net, _outer(ctx, c, net), width, sub)
        if sub.failed or sub.skipped:                    # skipped: a pad on the other side, a via is needed
            sw_failed[net] = "switching node of %s: %s" % (lp.id, (sub.failed or sub.skipped)[0][1])
    route_legs([t for t in legs if _is_ground(t[1])])
    for net in sorted(failed):
        log.fail(net, failed[net])
    for net in sorted(n for n in sw_failed if n not in failed):
        log.fail(net, sw_failed[net])
    for _length, net, _pa, _pb, _lid in legs:
        if net not in failed and net not in sw_failed:
            log.ok(net)
    for lp in c.loops:
        if lp.sw_net and lp.sw_net not in failed and lp.sw_net not in sw_failed \
                and any(p.GetNetname() == lp.sw_net for p in ctx.pads):
            log.ok(lp.sw_net)
    widthsnap.snap_ctx(ctx, c, own=True)                 # one width per run past every junction (ruling R28)
    g = netroute.view(ctx)
    for lp in c.loops:                                   # the routed copper decides the loop area, not the pad centres
        try:
            poly = loops.loop_polygon(g, lp, routed=True)
        except KeyError:
            continue                                     # a loop pad missing from the board is the gate's finding
        if lp.id in plane_vias:
            # the return runs pad -> via -> plane -> via -> pad: the vias are corners of the loop
            at = {id(p): q for p, q in plane_vias[lp.id]}
            poly = []
            for ref, num in lp.pads:
                p = _find_pad(ctx, ref, num)
                if p is None:
                    continue
                c0 = P(p.GetPosition())
                poly += [at[id(p)], c0] if id(p) in at and poly and id(p) == id(plane_vias[lp.id][-1][0]) else [c0]
                if id(p) in at and id(p) != id(plane_vias[lp.id][-1][0]):
                    poly.append(at[id(p)])
        area = loops.polygon_area(poly) if len(poly) >= 3 else 0.0
        if lp.id in plane_vias:
            log.notes.append("%s: loop area with the return through the plane vias %.1f mm2" % (lp.id, area))
        if area > float(lp.max_area_mm2):
            log.fail(lp.id, "routed area %.1f mm² > %.1f mm²" % (area, float(lp.max_area_mm2)))
    return log
