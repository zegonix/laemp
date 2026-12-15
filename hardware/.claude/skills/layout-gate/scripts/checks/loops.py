"""Switching-loop checks: loop polygon area (pad centres at placement, copper path once routed) and switch-node length."""
import heapq
import sys

sys.dont_write_bytecode = True

import gatectx  # noqa: E402,F401
import pcbnew as pn  # noqa: E402
from pcbkit.results import CheckResult, Offender  # noqa: E402
from rc_common import P, dist, key  # noqa: E402


def _shoelace(pts):
    n = len(pts)
    return 0.5 * sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))


def polygon_area(pts):
    """Enclosed area (mm2) of a closed polygon that may cross itself: the area of the union of its lobes. The signed
    shoelace lets the lobes of a figure-8 cancel; here the outline is simplified (self-intersections resolved) and the
    resulting outlines are summed (holes subtracted). Shared by pcb-place and pcb-route (ruling R1)."""
    if len(pts) < 3:
        return 0.0
    ch = pn.SHAPE_LINE_CHAIN()
    for x, y in pts:
        ch.Append(pn.VECTOR2I(int(round(pn.FromMM(x))), int(round(pn.FromMM(y)))))
    ch.SetClosed(True)
    ps = pn.SHAPE_POLY_SET()
    ps.AddOutline(ch)
    ps.Simplify()
    return pn.ToMM(pn.ToMM(ps.Area())) if ps.OutlineCount() else 0.0


def _loop_pads(g, loop):
    """(ref, num, pad) in loop order; consecutive duplicates (same pad, or a pad at the same spot such as an
    exposed pad numbered twice) are dropped, including the wrap-around one."""
    out = []
    for ref, num in loop.pads:
        pad = g.pad(ref, num)
        pos = P(pad.GetPosition())
        if out and (out[-1][:2] == (ref, str(num)) or dist(out[-1][3], pos) < 1e-6):
            continue
        out.append((ref, str(num), pad, pos))
    while len(out) > 1 and dist(out[0][3], out[-1][3]) < 1e-6:
        out.pop()
    return out


class _Copper:
    """Track/via graph of one net. Nodes are (point key, layer); a via joins every layer present at its point."""

    def __init__(self, g, net):
        self.adj, self.pt = {}, {}
        vias = []
        for t in g.rc.items:
            if t.GetNetname() != net or not g.rc.alive(t):
                continue
            if t.GetClass() == "PCB_VIA":
                vias.append((P(t.GetPosition()), list(t.GetLayerSet().CuStack())))
            elif t.GetClass() == "PCB_TRACK":
                a, b, lay = P(t.GetStart()), P(t.GetEnd()), t.GetLayer()
                self._edge((key(a), lay), a, (key(b), lay), b, dist(a, b))
        for v, layers in vias:      # a via joins every copper layer it spans, at its point
            nodes = [(key(v), lay) for lay in layers]
            for i in range(len(nodes) - 1):
                self._edge(nodes[i], v, nodes[i + 1], v, 0.0)

    def _edge(self, n1, p1, n2, p2, w):
        self.pt[n1], self.pt[n2] = p1, p2
        self.adj.setdefault(n1, []).append((n2, w))
        self.adj.setdefault(n2, []).append((n1, w))

    def nodes_in_pad(self, pad):
        return [n for n, p in self.pt.items() if pad.IsOnLayer(n[1]) and pad.HitTest(pn.VECTOR2I(
            int(round(pn.FromMM(p[0]))), int(round(pn.FromMM(p[1])))))]

    def path(self, pa, pb):
        """Shortest copper path (list of points) between two pads, or None."""
        src, dst = set(self.nodes_in_pad(pa)), set(self.nodes_in_pad(pb))
        if not src or not dst:
            return None
        best = {n: 0.0 for n in src}
        prev = {}
        heap = [(0.0, i, n) for i, n in enumerate(src)]
        heapq.heapify(heap)
        cnt = len(heap)
        while heap:
            d, _, n = heapq.heappop(heap)
            if d > best.get(n, 1e18):
                continue
            if n in dst:
                pts = [self.pt[n]]
                while n in prev:
                    n = prev[n]
                    pts.append(self.pt[n])
                return pts[::-1]
            for m, w in self.adj[n]:
                if d + w < best.get(m, 1e18) - 1e-12:
                    best[m] = d + w
                    prev[m] = n
                    cnt += 1
                    heapq.heappush(heap, (d + w, cnt, m))
        return None


def loop_polygon(g, loop, routed):
    """Closed polygon (list of (x, y) mm) of a switching loop. Placement: pad centres in order. Routed: legs between
    pads of one footprint are straight, other legs follow the net's copper (straight if only a pour connects them)."""
    pads = _loop_pads(g, loop)
    if not routed:
        return [p[3] for p in pads]
    poly, cache = [], {}
    for i, (ref, num, pad, pos) in enumerate(pads):
        nref, nnum, npad, npos = pads[(i + 1) % len(pads)]
        poly.append(pos)
        if ref == nref or len(pads) < 2:
            continue
        net = pad.GetNetname()
        if not net or net != npad.GetNetname():
            continue
        if net not in cache:
            cache[net] = _Copper(g, net)
        route = cache[net].path(pad, npad)
        if route:
            poly.extend(route)
    return poly


def sw_node_length(g, net):
    """Total track length of `net` over all layers, mm."""
    return sum(dist(P(t.GetStart()), P(t.GetEnd())) for t in g.tracks_of_net(net))


def mst_length(pts):
    """Length (mm) of the minimum spanning tree of points (Prim); 0 for fewer than two points. Shared by pcb-place
    (ruling R1): the pad-centre switching-node length before routing."""
    if len(pts) < 2:
        return 0.0
    best = {i: dist(pts[i], pts[0]) for i in range(1, len(pts))}
    total = 0.0
    while best:
        i = min(best, key=best.get)
        total += best.pop(i)
        for j in best:
            best[j] = min(best[j], dist(pts[i], pts[j]))
    return total


def sw_node_pad_length(g, net):
    """Placement-stage switching-node length: the spanning tree of the net's pad centres, mm. Copper can only be
    longer, so a node over its limit here fails once routed too."""
    return mst_length([P(p.GetPosition()) for p in g.pads_of_net(net)])


def _anchor_xy(g, ref):
    for f in g.rc.fps:
        if f.GetReference() == ref:
            x, y = P(f.GetPosition())
            return round(x, 3), round(y, 3)
    return None, None


def check_loops(g, c, routed):
    """Loop area per loop rule (union of lobes), switch-node length (track length once routed, the pad-centre
    spanning tree at placement), and one failing offender per
    switching regulator in c.loops_unknown: a board with switching regulators never passes on zero loop rules."""
    offenders, worst, notes = [], 0.0, []
    reported_sw = set()
    for ref in getattr(c, "loops_unknown", None) or []:
        x, y = _anchor_xy(g, ref)
        offenders.append(Offender(ref, x, y, "switching regulator %s has no loop rule (add one to board_rules.yaml "
                                             "`loops:` or fix the pin names, then rebuild the constraints)" % ref))
    for lp in c.loops:
        if len(_loop_pads(g, lp)) < 3:
            offenders.append(Offender(lp.id, None, None, "loop %s has <3 distinct pads, area not checked" % lp.id))
            continue
        poly = loop_polygon(g, lp, routed)
        area = polygon_area(poly)
        limit = float(lp.max_area_mm2)
        ratio = area / limit if limit > 0 else (float("inf") if area > 0 else 0.0)
        worst = max(worst, ratio)
        if area > limit:
            cx = sum(p[0] for p in poly) / len(poly)
            cy = sum(p[1] for p in poly) / len(poly)
            offenders.append(Offender(lp.id, round(cx, 3), round(cy, 3),
                                      "loop area %.2f mm2 > %.2f mm2" % (area, limit)))
        if routed and lp.sw_net and lp.sw_net not in reported_sw:
            ln = sw_node_length(g, lp.sw_net)
            if ln > float(lp.max_sw_len_mm):
                reported_sw.add(lp.sw_net)
                ts = g.tracks_of_net(lp.sw_net)
                x, y = P(ts[0].GetStart())
                offenders.append(Offender(lp.sw_net, round(x, 3), round(y, 3),
                                          "switching node %.2f mm > %.2f mm" % (ln, lp.max_sw_len_mm)))
        if not routed and lp.sw_net and lp.sw_net not in reported_sw:
            ln = sw_node_pad_length(g, lp.sw_net)
            if ln > float(lp.max_sw_len_mm) + 1e-9:
                reported_sw.add(lp.sw_net)
                x, y = P(g.pads_of_net(lp.sw_net)[0].GetPosition())
                offenders.append(Offender(lp.sw_net, round(x, 3), round(y, 3), "switching node %.2f mm (pad-centre "
                                          "tree) > %.2f mm" % (ln, lp.max_sw_len_mm)))
    return CheckResult("loops", not offenders, worst, 1.0, offenders, notes)
