"""Shared routing helpers for critical.py, power.py and signals.py: net class lookup, connectivity of a net's pads,
single-leg routing on one layer and minimum-spanning-tree routing of a net. Vias are not made here (Task 11):
a leg whose pads share no allowed copper layer is reported as "needs via"."""
import math
import sys

sys.dont_write_bytecode = True

import gatectx  # noqa: E402
import pcbnew as pn  # noqa: E402
from rc_common import MM, P, V, dist, grid_route  # noqa: E402


# ---- net classes (LoadBoard under -I does not apply project net classes; GateCtx reads the .kicad_pro) -----------
def view(ctx):
    """A gatectx.GateCtx bound to the already loaded rc_common.Ctx (no second load), cached on the ctx."""
    g = getattr(ctx, "_gate_view", None)
    if g is None:
        g = gatectx.GateCtx.from_board(ctx.b, ctx.path, rc=ctx)
        ctx._gate_view = g
        ctx.netclass_of = g.netclass_of      # clearance of foreign copper needs real classes (LoadBoard -I has none)
    return g


def netclass_of(ctx, net):
    return view(ctx).netclass_of(net)


def class_width(ctx, net):
    return view(ctx).class_width(net)


# ---- layers --------------------------------------------------------------------------------------------------------
def copper_layers(ctx):
    return list(ctx.b.GetEnabledLayers().CuStack())


def layers_from_names(ctx, names):
    """Layer ids for names (None = every copper layer); names the board lacks are dropped."""
    cu = copper_layers(ctx)
    if names is None:
        return cu
    out = []
    for n in names:
        lid = ctx.b.GetLayerID(n)
        if lid in cu and lid not in out:
            out.append(lid)
    return out


def net_layer_names(ctx, c, net, base=None):
    """Copper layer names the constraints let `net` use: `base` names (None = the net's NetRule.layers_allowed, else
    every copper layer), minus layers with `no_tracks`, minus layers whose `forbidden_netclasses` hold the net's
    class. Board order."""
    cu = [ctx.b.GetLayerName(l) for l in copper_layers(ctx)]
    if base is None:
        rule = next((r for r in c.nets if r.net == net), None)
        base = rule.layers_allowed if rule is not None and rule.layers_allowed else cu
    cls = netclass_of(ctx, net)
    banned = {lr.layer for lr in c.layers if lr.no_tracks or cls in (lr.forbidden_netclasses or [])}
    return [n for n in cu if n in base and n not in banned]


def allowed_layers(ctx, c, net, base=None):
    """Layer ids of net_layer_names (the layer rules applied to every script-routed leg)."""
    return layers_from_names(ctx, net_layer_names(ctx, c, net, base))


def side_layer(pad):
    fp = pad.GetParentFootprint()
    return fp.GetLayer() if fp is not None else pn.F_Cu


def leg_layers(pa, pb, allowed):
    """Layers a leg between two pads can be routed on: allowed and carrying both pads, own side first."""
    ok = [l for l in allowed if pa.IsOnLayer(l) and pb.IsOnLayer(l)]
    first = [side_layer(pa), side_layer(pb)]
    return sorted(ok, key=lambda l: (first.index(l) if l in first else 2, allowed.index(l)))


# ---- connectivity --------------------------------------------------------------------------------------------------
class UF:
    def __init__(self, n=0):
        self.p = list(range(n))

    def find(self, i):
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def components(ctx, net, pads):
    """UF over indices of `pads`: pads joined by existing tracks/vias of `net` (endpoint graph per layer)."""
    uf = UF(len(pads))
    node = {}                                      # (rounded point, layer) -> id in a second UF space
    nodes_uf = UF(0)

    def nid(pt, layer):
        k = (round(pt[0], 3), round(pt[1], 3), layer)
        if k not in node:
            node[k] = len(nodes_uf.p)
            nodes_uf.p.append(node[k])
        return node[k]
    cu = copper_layers(ctx)
    for t in ctx.items:
        if not ctx.alive(t) or t.GetNetname() != net:
            continue
        if t.GetClass() == "PCB_TRACK":
            nodes_uf.union(nid(P(t.GetStart()), t.GetLayer()), nid(P(t.GetEnd()), t.GetLayer()))
        elif t.GetClass() == "PCB_VIA":
            ids = [nid(P(t.GetPosition()), l) for l in cu]
            for a, b in zip(ids, ids[1:]):
                nodes_uf.union(a, b)
    owner = {}                                     # node root -> first pad index touching it
    for i, pad in enumerate(pads):
        for (x, y, layer), n in list(node.items()):
            if pad.IsOnLayer(layer) and pad.HitTest(V(x, y), 0):
                root = nodes_uf.find(n)
                if root in owner:
                    uf.union(owner[root], i)
                else:
                    owner[root] = i
    for i in range(len(pads)):                     # coincident pads (e.g. an exposed pad numbered twice)
        for j in range(i):
            if dist(P(pads[i].GetPosition()), P(pads[j].GetPosition())) < 1e-6:
                uf.union(i, j)
    return uf


# ---- obstacles -----------------------------------------------------------------------------------------------------
def _hits(pts, obstacles, r, step=0.1):
    if not obstacles:
        return False
    infl = []
    for o in obstacles:
        c = pn.SHAPE_POLY_SET(o)
        c.Inflate(MM(r), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS, MM(0.02))
        infl.append(c)
    for a, b in zip(pts, pts[1:]):
        n = max(1, int(math.ceil(dist(a, b) / step)))
        for k in range(n + 1):
            q = V(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)
            if any(o.Contains(q) for o in infl):
                return True
    return False


# ---- routing -------------------------------------------------------------------------------------------------------
def add_polyline(ctx, pad, layer, pts, width):
    for a, b in zip(pts, pts[1:]):
        t = ctx.add_track(pad, layer, a, b, width)
        t.SetLocked(True)


def route_leg(ctx, net, pa, pb, allowed, width, obstacles=None):
    """Route pad pa to pad pb on the first layer that works. Returns (True, '') or (False, reason)."""
    layers = leg_layers(pa, pb, allowed)
    if not layers:
        return False, "needs via (pads %s.%s and %s.%s share no allowed layer)" % (
            pa.GetParentFootprint().GetReference(), pa.GetNumber(),
            pb.GetParentFootprint().GetReference(), pb.GetNumber())
    A, B = P(pa.GetPosition()), P(pb.GetPosition())
    cls = netclass_of(ctx, net)
    for layer in layers:
        pts = grid_route(ctx, net, cls, layer, A, B, width, span=dist(A, B), extra_obstacles=obstacles)
        if pts and not _hits(pts, obstacles, width / 2.0):
            add_polyline(ctx, pa, layer, pts, width)
            return True, ""
    return False, "no route on %s" % ", ".join(ctx.b.GetLayerName(l) for l in layers)


def route_net(ctx, net, allowed, width, log, obstacles=None, max_tries=6):
    """Join every pad of `net` in minimum-spanning-tree order (Prim over pad centres; pads already joined by copper
    count as one node). Logs the net as routed, or failed with the first reason."""
    pads = [p for p in ctx.pads if p.GetNetname() == net]
    if len(pads) < 2:
        return
    uf = components(ctx, net, pads)
    pos = [P(p.GetPosition()) for p in pads]
    if len({uf.find(i) for i in range(len(pads))}) == 1:
        log.ok(net)
        return
    first_fail = None
    while True:                                    # the tree is the component holding pad 0
        out = {uf.find(i) for i in range(len(pads))} - {uf.find(0)}
        if not out:
            break
        inside = [i for i in range(len(pads)) if uf.find(i) == uf.find(0)]
        cands = sorted((dist(pos[i], pos[j]), i, j) for i in inside for j in range(len(pads))
                       if uf.find(j) in out)
        tried, done = {}, False
        for d, i, j in cands:
            rj = uf.find(j)
            if tried.get(rj, 0) >= 2 or sum(tried.values()) >= max_tries:
                continue
            tried[rj] = tried.get(rj, 0) + 1
            ok, why = route_leg(ctx, net, pads[i], pads[j], allowed, width, obstacles)
            if ok:
                uf.union(i, j)
                done = True
                break
            first_fail = first_fail or why
        if not done:                               # nothing reachable from the tree: stop
            break
    if len({uf.find(k) for k in range(len(pads))}) == 1:
        log.ok(net)
    else:
        log.fail(net, first_fail or "no route")
