"""Stage 3: sensitive signals. Feedback nets, and the nets of MCU blocks that come close to a switching block, are routed
at the net-class width with the keep-apart regions of constraints.yaml (inflated by min_mm) as obstacles."""
import math
import re
import sys

sys.dont_write_bytecode = True

import netroute  # noqa: E402
import pcbnew as pn  # noqa: E402
from rc_common import MM, P, V, dist, seg_point_dist  # noqa: E402
from routelog import RouteLog  # noqa: E402
import widthsnap  # noqa: E402

NEAR_SWITCHING_MM = 10.0
FB_RE = re.compile(r"(^|[^A-Za-z0-9])V?FB\d*([^A-Za-z0-9]|$)", re.I)
GND_RE = re.compile(r"(^|[^A-Za-z0-9])[A-Z]?GND[A-Z]?\d*([^A-Za-z0-9]|$)", re.I)


# ---- geometry ------------------------------------------------------------------------------------------------------
def _poly_from(pts):
    ol = pn.SHAPE_LINE_CHAIN()
    for p in pts:
        ol.Append(V(*p))
    ol.SetClosed(True)
    s = pn.SHAPE_POLY_SET()
    s.AddOutline(ol)
    return s


def _capsule(a, b, radius, n=16):
    """Polygon (as SHAPE_POLY_SET) covering the segment a-b fattened by `radius`, never smaller than the true capsule."""
    R = radius / math.cos(math.pi / (2 * n))
    ang = math.atan2(b[1] - a[1], b[0] - a[0])
    pts = [(b[0] + R * math.cos(ang - math.pi / 2 + math.pi * k / n), b[1] + R * math.sin(ang - math.pi / 2 + math.pi * k / n))
           for k in range(n + 1)]
    pts += [(a[0] + R * math.cos(ang + math.pi / 2 + math.pi * k / n), a[1] + R * math.sin(ang + math.pi / 2 + math.pi * k / n))
            for k in range(n + 1)]
    return _poly_from(pts)


def _inflated(poly, mm):
    out = pn.SHAPE_POLY_SET(poly)
    out.Inflate(MM(mm), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS, MM(0.02))
    return out


def _bbox_poly(bb):
    x0, y0, x1, y1 = (pn.ToMM(v) for v in (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom()))
    return _poly_from([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def _courtyard(fp):
    lay = pn.B_CrtYd if fp.GetLayer() == pn.B_Cu else pn.F_CrtYd
    cy = fp.GetCourtyard(lay)
    if cy.OutlineCount() == 0:
        return _bbox_poly(fp.GetBoundingBox(False))
    return pn.SHAPE_POLY_SET(cy)


def _pad_poly(pad):
    try:
        s = pad.GetEffectivePolygon(pad.GetLayer(), pn.ERROR_INSIDE)
        if s.OutlineCount():
            return pn.SHAPE_POLY_SET(s)
    except Exception:  # noqa: BLE001
        pass
    return _bbox_poly(pad.GetBoundingBox())


def _dist_to_poly(pt, poly):
    if poly.Contains(V(*pt)):
        return 0.0
    best = 1e18
    for i in range(poly.OutlineCount()):
        ch = poly.Outline(i)
        n = ch.PointCount()
        pts = [P(ch.CPoint(k)) for k in range(n)]
        best = min(best, min(seg_point_dist(pts[k], pts[(k + 1) % n], pt) for k in range(n)))
    return best


# ---- which nets ----------------------------------------------------------------------------------------------------
def _switching_blocks(c):
    ids = {lp.block for lp in c.loops}
    return [b for b in c.blocks if b.kind in ("buck", "boost") or b.id in ids]


def _members(b):
    return list(dict.fromkeys(([b.anchor] if b.anchor else []) + list(b.members or [])))


def _near_switching(ctx, c, net):
    polys = []
    for b in _switching_blocks(c):
        for f in ctx.fps:
            if f.GetReference() in _members(b):
                polys.append(_courtyard(f))
    pads = [p for p in ctx.pads if p.GetNetname() == net]
    return any(_dist_to_poly(P(p.GetPosition()), poly) <= NEAR_SWITCHING_MM for p in pads for poly in polys)


def sensitive_nets(ctx, c):
    """(nets to route, [(net, reason)] candidates dropped). Candidates: nets named like a feedback node, plus nets of
    MCU blocks within 10 mm of a switching block. Power nets (net rule, pour, non-Default class, switch node) and
    ground are not signals; single-pad nets have nothing to route."""
    count = {}
    for p in ctx.pads:
        if p.GetNetname():
            count[p.GetNetname()] = count.get(p.GetNetname(), 0) + 1
    power = {n.net for n in c.nets} | {p.net for p in c.pours} | {lp.sw_net for lp in c.loops if lp.sw_net}
    fb = {n for n in count if FB_RE.search(n)}
    out = set(fb)
    for b in c.blocks:
        if b.kind != "mcu":
            continue
        refs = set(_members(b))
        for f in ctx.fps:
            if f.GetReference() in refs:
                for p in f.Pads():
                    n = p.GetNetname()
                    if n and _near_switching(ctx, c, n):
                        out.add(n)
    keep, skipped = [], []
    for n in sorted(out):
        if count.get(n, 0) < 2:
            skipped.append((n, "single pad, nothing to route"))
        elif n in fb:
            keep.append(n)                           # feedback nets are signals whatever their class
        elif n in power:
            skipped.append((n, "power net (net rule, pour or switch node), not a signal"))
        elif GND_RE.search(n):
            skipped.append((n, "ground net, not a signal"))
        elif netroute.netclass_of(ctx, n) != "Default":
            skipped.append((n, "net class %s is not Default, not treated as a signal" % netroute.netclass_of(ctx, n)))
        else:
            keep.append(n)
    return keep, skipped


# ---- keep-apart obstacles ------------------------------------------------------------------------------------------
def _belongs(ctx, side, net):
    if side.startswith("net:"):
        return side[4:] == net
    return any(p.GetNetname() == net and p.GetParentFootprint().GetReference() == side for p in ctx.pads)


def _region(ctx, side, mm):
    """Polygons covering a rule side (net copper or part courtyard) grown by mm."""
    out = []
    if side.startswith("net:"):
        net = side[4:]
        for t in ctx.items:
            if not ctx.alive(t) or t.GetNetname() != net:
                continue
            if t.GetClass() == "PCB_TRACK":
                out.append(_capsule(P(t.GetStart()), P(t.GetEnd()), pn.ToMM(t.GetWidth()) / 2 + mm))
            elif t.GetClass() == "PCB_VIA":
                c = P(t.GetPosition())
                out.append(_capsule(c, c, pn.ToMM(t.GetWidth()) / 2 + mm))
        out += [_inflated(_pad_poly(p), mm) for p in ctx.pads if p.GetNetname() == net]
    else:
        out += [_inflated(_courtyard(f), mm) for f in ctx.fps if f.GetReference() == side]
    return out


EXIT_MARGIN_MM = 1.0


def keep_apart_obstacles(ctx, c, net):
    """(obstacle polygons, notes). A keep-apart region that already holds a pad of the net itself (an MCU control line
    ending on a converter pin next to its switch node, laemp CTRL_*) cannot be met at that pad: the region gets a hole
    round the pad, as deep as the pad sits inside it plus EXIT_MARGIN_MM, so the track enters it only there, and a
    note names the rule. Without the hole the net could not be routed at all and Freerouting would get it with no
    keep-apart at all (ruling R24)."""
    obs, notes = [], []
    own = [P(p.GetPosition()) for p in ctx.pads if p.GetNetname() == net]
    for k in c.keep_apart:
        for mine, other in ((k.a, k.b), (k.b, k.a)):
            if _belongs(ctx, mine, net) and not _belongs(ctx, other, net):
                core = _region(ctx, other, 0.0)
                for poly in _region(ctx, other, float(k.min_mm)):
                    inside = [pt for pt in own if poly.Contains(V(*pt))]
                    for pt in inside:
                        depth = float(k.min_mm) - min(_dist_to_poly(pt, q) for q in core)
                        poly.BooleanSubtract(_capsule(pt, pt, max(0.0, depth) + EXIT_MARGIN_MM))
                    if inside:
                        note = ("a pad of %s lies inside keep-apart %s ~ %s (%.1f mm): the track enters it only at "
                                "that pad" % (net, k.a, k.b, k.min_mm))
                        if note not in notes:
                            notes.append(note)
                    obs.append(poly)
    return obs, notes


def net_span(ctx, net):
    """Length (mm) of the net's pad-to-pad spanning tree (Prim), the routing order key: short nets first, so a long
    run cannot wall in a short one (laemp: the A1 -> J1 display lines closed off the encoder legs next to J1)."""
    pts = [P(p.GetPosition()) for p in ctx.pads if p.GetNetname() == net]
    if len(pts) < 2:
        return 0.0
    best = {i: dist(pts[0], pts[i]) for i in range(1, len(pts))}
    total = 0.0
    while best:
        i = min(best, key=best.get)
        total += best.pop(i)
        for j in best:
            best[j] = min(best[j], dist(pts[i], pts[j]))
    return total


def route_sensitive(ctx, c):
    log = RouteLog()
    nets, skipped = sensitive_nets(ctx, c)
    log.skipped.extend(skipped)
    for net in sorted(nets, key=lambda n: (net_span(ctx, n), n)):
        obs, notes = keep_apart_obstacles(ctx, c, net)
        n_before = len(log.failed)
        allowed = netroute.allowed_layers(ctx, c, net)
        before = {id(t) for t in ctx.items}
        netroute.route_net(ctx, net, allowed, netroute.trunk_width(ctx, c, net), log, obstacles=obs)
        if len(log.failed) > n_before:
            # the script router has one layer and no vias: a net it cannot finish (crossing nets, laemp's display and
            # encoder lines) is left whole to Freerouting, its partial legs removed so they wall in no later net
            for t in [t for t in ctx.items if id(t) not in before and ctx.alive(t)]:
                t.SetLocked(False)
                ctx.remove(t)
            n, why = log.failed[-1]
            log.failed[-1] = (n, why + "".join("; " + x for x in notes) + "; partial legs removed, left to Freerouting")
        elif notes:
            log.notes += notes
    widthsnap.snap_ctx(ctx, c, own=True)                 # one width per run past every junction (ruling R28)
    return log
