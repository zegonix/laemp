"""Shared helpers for kicad-route-cleanup. Run every script with KiCad's bundled Python, e.g.
   "C:/Program Files/KiCad/10.0/bin/python.exe" -I <script> ...
Geometry is in millimetres; pcbnew internal units are converted at the edges."""
import json, math, os
from collections import defaultdict
import pcbnew as pn

U, MM = pn.ToMM, pn.FromMM
F_CU, B_CU = pn.F_Cu, pn.B_Cu


def V(x, y):
    return pn.VECTOR2I(int(round(MM(x))), int(round(MM(y))))


def P(v):
    return (U(v.x), U(v.y))


def key(pt):
    return (round(pt[0], 3), round(pt[1], 3))


def dist(a, c):
    return math.hypot(c[0] - a[0], c[1] - a[1])


def plen(pts):
    return sum(dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))


def unit(a, c):
    d = dist(a, c)
    return ((c[0] - a[0]) / d, (c[1] - a[1]) / d) if d > 1e-9 else (0.0, 0.0)


def turn_deg(a, j, c):
    """Direction change at joint j for the path a->j->c (0 = straight on, 180 = full reversal)."""
    u1, u2 = unit(a, j), unit(j, c)
    dot = max(-1.0, min(1.0, u1[0] * u2[0] + u1[1] * u2[1]))
    return math.degrees(math.acos(dot))


def is_45(a, c, tol=1.0):
    ang = math.degrees(math.atan2(c[1] - a[1], c[0] - a[0])) % 45.0
    return ang < tol or ang > 45.0 - tol


def dogleg_candidates(a, c):
    """Straight line if already on a 0/45/90 axis, else the two 45-degree doglegs between a and c."""
    dx, dy = c[0] - a[0], c[1] - a[1]
    if abs(dx) < 1e-6 or abs(dy) < 1e-6 or abs(abs(dx) - abs(dy)) < 1e-6:
        return [[a, c]]
    d = min(abs(dx), abs(dy)); sx, sy = math.copysign(1, dx), math.copysign(1, dy)
    diag = (sx * d, sy * d)
    m1 = (a[0] + diag[0], a[1] + diag[1])                    # diagonal first
    m2 = (c[0] - diag[0], c[1] - diag[1])                    # straight first
    return [[a, m1, c], [a, m2, c]]


def load_rules(board_path):
    """Net-class widths/clearances and copper-edge clearance from the .kicad_pro next to the board."""
    classes = {"Default": {"track_width": 0.2, "clearance": 0.2}}
    edge = 0.5
    pro = os.path.splitext(board_path)[0] + ".kicad_pro"
    if os.path.exists(pro):
        d = json.load(open(pro, encoding="utf-8"))
        for c in d.get("net_settings", {}).get("classes", []):
            classes[c["name"]] = c
        edge = d.get("board", {}).get("design_settings", {}).get("rules", {}).get("min_copper_edge_clearance") or edge
    return classes, float(edge)


class Ctx:
    """One loaded board. pcbnew's SWIG wrappers become unreliable after BOARD.Remove(), so the item list is
    fetched once, removals are only recorded (self.dead) and applied in save() with BOARD.Delete() (never Remove:
    a garbage-collected Remove()d wrapper corrupts pcbnew's SWIG types for the whole process). The deleted wrappers
    stay in self.items but are dead (filtered by self.dead); never touch them."""

    def __init__(self, path):
        self.path = path
        self.b = pn.LoadBoard(path)
        self.items = list(self.b.Tracks())
        self.fps = list(self.b.GetFootprints())
        self.pads = [p for f in self.fps for p in f.Pads()]
        self.zones = [z for z in self.b.Zones()]
        self.rules = [z for z in self.zones if z.GetIsRuleArea()] + \
                     [z for f in self.fps for z in f.Zones() if z.GetIsRuleArea()]
        self.classes, self.edge_clr = load_rules(path)
        self.netclass_of = None                       # optional resolver, see class_of
        self.dead, self.pending_remove, self.fixes = set(), [], []
        o = pn.SHAPE_POLY_SET(); self.b.GetBoardPolygonOutlines(o, True)
        self.outline = o
        self.edge_segs = []
        for i in range(o.OutlineCount()):
            ch = o.Outline(i); n = ch.PointCount()
            pts = [P(ch.CPoint(k)) for k in range(n)]
            self.edge_segs += [(pts[k], pts[(k + 1) % n]) for k in range(n)]
        self.zone_nets = {z.GetNetname() for z in self.zones if not z.GetIsRuleArea()}

    # ---- item access -------------------------------------------------------------------------
    def alive(self, t):
        return id(t) not in self.dead

    def tracks(self):
        return [t for t in self.items if t.GetClass() == "PCB_TRACK" and id(t) not in self.dead]

    def vias(self):
        return [t for t in self.items if t.GetClass() == "PCB_VIA" and id(t) not in self.dead]

    def cls(self, item):
        return self.classes.get(item.GetNetClassName(), self.classes["Default"])

    def class_width(self, item):
        return float(self.cls(item).get("track_width") or 0.2)

    def class_of(self, item):
        """Net class name of an item. self.netclass_of (optional net name -> class name resolver) wins over
        GetNetClassName(), which is 'Default' for every net when the board is loaded under -I."""
        if self.netclass_of is not None:
            return self.netclass_of(item.GetNetname())
        return item.GetNetClassName()

    def class_clr(self, name):
        return float(self.classes.get(name, self.classes["Default"]).get("clearance") or 0.2)

    def remove(self, t):
        if t.IsLocked():
            return                                       # locked copper is never removed (safety net behind the passes)
        if id(t) not in self.dead:
            self.dead.add(id(t)); self.pending_remove.append(t)

    def add_track(self, like, layer, a, c, w):
        t = pn.PCB_TRACK(self.b)
        t.SetStart(V(*a)); t.SetEnd(V(*c)); t.SetWidth(MM(w)); t.SetLayer(layer); t.SetNet(like.GetNet())
        self.b.Add(t); self.items.append(t); return t

    def record(self, pass_name, kind, net, layer, pts, detail=""):
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        self.fixes.append({"pass": pass_name, "kind": kind, "net": net,
                           "layer": self.b.GetLayerName(layer) if layer is not None else "",
                           "bbox": [round(min(xs), 3), round(min(ys), 3), round(max(xs), 3), round(max(ys), 3)],
                           "detail": detail})

    def save(self, out):
        for t in self.pending_remove:
            self.b.Delete(t)        # never Remove: a garbage-collected Remove()d wrapper corrupts pcbnew's SWIG types
        self.pending_remove = []    # the deleted wrappers are dead; save() may run again
        self.b.Save(out)

    # ---- clearance ---------------------------------------------------------------------------
    def _edge_ok(self, x, y, r):
        q = V(x, y)
        if not self.outline.Contains(q):
            return False
        need = self.edge_clr + r
        for a, c in self.edge_segs:
            if seg_point_dist(a, c, (x, y)) < need:
                return False
        return True

    def neighbours(self, pts, net, layer, r):
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        m = r + 1.0
        box = pn.BOX2I(V(min(xs) - m, min(ys) - m), pn.VECTOR2L(MM(max(xs) - min(xs) + 2 * m), MM(max(ys) - min(ys) + 2 * m)))
        pads = [p for p in self.pads
                if (p.GetNetname() != net or p.GetAttribute() == pn.PAD_ATTRIB_NPTH)
                and (p.IsOnLayer(layer) or p.GetAttribute() in (pn.PAD_ATTRIB_NPTH, pn.PAD_ATTRIB_PTH))
                and p.GetBoundingBox().Intersects(box)]
        trks = [t for t in self.items if id(t) not in self.dead and t.GetNetname() != net
                and (t.GetClass() == "PCB_VIA" or t.GetLayer() == layer) and t.GetBoundingBox().Intersects(box)]
        kos = [z for z in self.rules if z.GetDoNotAllowTracks() and z.IsOnLayer(layer) and z.GetBoundingBox().Intersects(box)]
        return pads, trks, kos

    def path_clear(self, pts, net, netclass, layer, w, step=0.05, skip_pads=None):
        """True if the polyline pts (width w, on layer) keeps net-class clearance to all foreign copper, holes,
        no-track keepouts and the board edge. Same-net copper is ignored (overlap is a connection).
        skip_pads: ids of pads to ignore (a part's own pads when checking that part's pads)."""
        r = w / 2.0
        pads, trks, kos = self.neighbours(pts, net, layer, r)
        if skip_pads:
            pads = [p for p in pads if id(p) not in skip_pads]
        own = self.class_clr(netclass)
        pad_c = [(p, MM(r + max(own, self.class_clr(self.class_of(p))) + 0.005)) for p in pads]
        trk_c = [(t, MM(r + max(own, self.class_clr(self.class_of(t))) + 0.005)) for t in trks]
        ko_p = []
        for z in kos:
            o = pn.SHAPE_POLY_SET(z.Outline()); o.Inflate(MM(r), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS, MM(0.02)); ko_p.append(o)
        for i in range(len(pts) - 1):
            a, c = pts[i], pts[i + 1]
            n = max(1, int(math.ceil(dist(a, c) / step)))
            for k in range(n + 1):
                x, y = a[0] + (c[0] - a[0]) * k / n, a[1] + (c[1] - a[1]) * k / n
                q = V(x, y)
                if not self._edge_ok(x, y, r):
                    return False
                if any(p.HitTest(q, cl) for p, cl in pad_c):
                    return False
                if any(t.HitTest(q, cl) for t, cl in trk_c):
                    return False
                if any(o.Contains(q) for o in ko_p):
                    return False
        return True

    def track_clear(self, t, w=None):
        a, c = P(t.GetStart()), P(t.GetEnd())
        return self.path_clear([a, c], t.GetNetname(), t.GetNetClassName(), t.GetLayer(), U(t.GetWidth()) if w is None else w)

    # ---- connectivity graph ------------------------------------------------------------------
    def build_graph(self):
        return Graph(self)


def seg_point_dist(a, c, p):
    dx, dy = c[0] - a[0], c[1] - a[1]
    L2 = dx * dx + dy * dy
    if L2 < 1e-12:
        return dist(a, p)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return dist((a[0] + t * dx, a[1] + t * dy), p)


class Chain:
    __slots__ = ("net", "layer", "segs", "pts", "term", "netclass")

    def __init__(self, net, layer, segs, pts, term, netclass):
        self.net, self.layer, self.segs, self.pts, self.term, self.netclass = net, layer, segs, pts, term, netclass

    def length(self):
        return plen(self.pts)

    def widths(self):
        return [U(s.GetWidth()) for s in self.segs]


class Graph:
    """Track topology per (net, layer). A joint is an endpoint shared by exactly two segments and touching no
    pad, via or other track body; chains are maximal runs of segments through joints. Terminals are
    ('pad', pad) | ('via', via) | ('junction', None) | ('T', host) | ('zone', None) | ('free', None)."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.ends = defaultdict(list)                      # (net, layer, key) -> [(track, 0|1)]
        self.tracks = ctx.tracks()
        self.pads_by_net = defaultdict(list)
        for p in ctx.pads:
            self.pads_by_net[p.GetNetname()].append(p)
        self.vias_by_net = defaultdict(list)
        for v in ctx.vias():
            self.vias_by_net[v.GetNetname()].append(v)
        self.trk_by_nl = defaultdict(list)
        for t in self.tracks:
            nl = (t.GetNetname(), t.GetLayer())
            self.trk_by_nl[nl].append(t)
            self.ends[nl + (key(P(t.GetStart())),)].append((t, 0))
            self.ends[nl + (key(P(t.GetEnd())),)].append((t, 1))
        self.anchored = set()                              # ids of tracks hosting a T-junction
        self._term_cache = {}

    def endpoint(self, t, which):
        return P(t.GetStart()) if which == 0 else P(t.GetEnd())

    def terminal(self, net, layer, pt):
        ck = (net, layer, key(pt))
        if ck in self._term_cache:
            return self._term_cache[ck]
        q = V(*pt)
        res = None
        for p in self.pads_by_net.get(net, []):
            if p.IsOnLayer(layer) and p.HitTest(q, 0):
                res = ("pad", p); break
        if res is None:
            for v in self.vias_by_net.get(net, []):
                if dist(P(v.GetPosition()), pt) <= U(v.GetWidth(layer)) / 2 + 1e-3:
                    res = ("via", v); break
        if res is None:
            here = {id(t) for t, _ in self.ends.get(ck, [])}
            for t in self.trk_by_nl.get((net, layer), []):
                if id(t) not in here and t.HitTest(q, 0):
                    self.anchored.add(id(t)); res = ("T", t); break
        if res is None:
            deg = len(self.ends.get(ck, []))
            if deg >= 3:
                res = ("junction", None)
            elif deg == 1:
                inside = any(z.GetNetname() == net and not z.GetIsRuleArea() and z.IsOnLayer(layer)
                             and z.GetFilledPolysList(layer).Contains(q) for z in self.ctx.zones)
                res = ("zone", None) if inside else ("free", None)
            else:
                res = None                                   # a joint
        self._term_cache[ck] = res
        return res

    def chains(self):
        seen, out = set(), []
        for t in self.tracks:
            if id(t) in seen:
                continue
            net, layer = t.GetNetname(), t.GetLayer()
            # walk to one end
            segs, pts = [t], [self.endpoint(t, 0), self.endpoint(t, 1)]
            seen.add(id(t))
            for direction in (1, 0):
                while True:
                    tip = pts[-1] if direction == 1 else pts[0]
                    if self.terminal(net, layer, tip) is not None:
                        break
                    nxt = [(s, w) for s, w in self.ends[(net, layer, key(tip))] if id(s) not in seen]
                    if len(nxt) != 1:
                        break
                    s, w = nxt[0]; seen.add(id(s))
                    far = self.endpoint(s, 1 - w)
                    if direction == 1:
                        segs.append(s); pts.append(far)
                    else:
                        segs.insert(0, s); pts.insert(0, far)
            term = (self.terminal(net, layer, pts[0]) or ("junction", None), self.terminal(net, layer, pts[-1]) or ("junction", None))
            out.append(Chain(net, layer, segs, pts, term, t.GetNetClassName()))
        return out


def set_track_points(t, a, c):
    t.SetStart(V(*a)); t.SetEnd(V(*c))


def pad_min_dim(p, layer):
    s = p.GetSize(layer)
    return min(U(s.x), U(s.y))


DIRS = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]


def compress(pts):
    out = [pts[0]]
    for p in pts[1:]:
        if dist(out[-1], p) < 1e-6:
            continue
        if len(out) >= 2 and turn_deg(out[-2], out[-1], p) < 0.5:
            out[-1] = p
        else:
            out.append(p)
    return out


GRID_CELLS_MAX = 600000


def grid_cells(A, B, span, grid=0.1, extent=None):
    """Number of grid cells grid_route would allocate for this search (it gives up above GRID_CELLS_MAX)."""
    xs = [p[0] for p in (extent or [])] + [A[0], B[0]]; ys = [p[1] for p in (extent or [])] + [A[1], B[1]]
    m = 3.0 if extent else max(3.0, span / 2.0)
    return (int((max(xs) - min(xs) + 2 * m) / grid) + 2) * (int((max(ys) - min(ys) + 2 * m) / grid) + 2)


def grid_route(ctx, net, netclass, layer, A, B, W, grid=0.1, span=6.0, skip_pads=None, extent=None,
               extra_obstacles=None, neck_a=None, neck_b=None, neck_len=1.2):
    """Grid A* from A to B for net/netclass on layer at track width W (mm): 0/45/90-degree moves, turn penalty,
    no acute turns. span is the expected path length (limits the search). extent: extra points (e.g. the trace
    being replaced) to include in the search window (margin 3 mm around it; without it the margin is span/2).
    extra_obstacles: optional list of SHAPE_POLY_SET regions (keep-apart areas) the track must stay out of (applies on
    every layer; the track half-width is added). Returns the compressed, clearance-checked polyline
    [A, ..., B] or None.

    neck_a / neck_b (mm, optional): the pad at A / B is narrower than W, so the track may leave it as a neck: the stub
    from the pad centre to the first grid node is checked at that width and is at most neck_len long, the grid path is
    still clear at W. Every free node within neck_len is a possible start (not only the nearest), and a neck must end
    where layout-gate's width check sees a neck: off the net's pads and tracks, not over a track end of the net, and
    (necks at both ends) with a W-wide body between them on which neither neck's joint lies. With a neck the result is
    [A, first node, ..., last node, B] and its first / last segment is the stub; draw it at the neck width. Without
    necks the search is the one it always was."""
    import heapq
    r = W / 2.0; own = ctx.class_clr(netclass)
    xs = [p[0] for p in (extent or [])] + [A[0], B[0]]; ys = [p[1] for p in (extent or [])] + [A[1], B[1]]
    m = 3.0 if extent else max(3.0, span / 2.0)          # no extent given: let the search detour around obstacles
    x0, y0, x1, y1 = min(xs) - m, min(ys) - m, max(xs) + m, max(ys) + m
    nx, ny = int((x1 - x0) / grid) + 2, int((y1 - y0) / grid) + 2
    if nx * ny > GRID_CELLS_MAX:
        return None
    blocked = bytearray(nx * ny)
    pads, trks, kos = ctx.neighbours([(x0, y0), (x1, y1)], net, layer, r)

    def mark(bb, cl_mm, hit):
        bx0, by0 = U(bb.GetLeft()) - cl_mm, U(bb.GetTop()) - cl_mm
        bx1, by1 = U(bb.GetRight()) + cl_mm, U(bb.GetBottom()) + cl_mm
        i0, i1 = max(0, int((bx0 - x0) / grid)), min(nx - 1, int((bx1 - x0) / grid) + 1)
        j0, j1 = max(0, int((by0 - y0) / grid)), min(ny - 1, int((by1 - y0) / grid) + 1)
        for j in range(j0, j1 + 1):
            y = y0 + j * grid; row = j * nx
            for i in range(i0, i1 + 1):
                if not blocked[row + i] and hit(V(x0 + i * grid, y)):
                    blocked[row + i] = 1
    for p in pads:
        cl = r + max(own, ctx.class_clr(ctx.class_of(p))) + 0.01
        mark(p.GetBoundingBox(), cl, lambda q, p=p, c=MM(cl): p.HitTest(q, c))
    for t in trks:
        cl = r + max(own, ctx.class_clr(ctx.class_of(t))) + 0.01
        mark(t.GetBoundingBox(), cl, lambda q, t=t, c=MM(cl): t.HitTest(q, c))
    for z in kos:
        o = pn.SHAPE_POLY_SET(z.Outline()); o.Inflate(MM(r + 0.01), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS, MM(0.02))
        mark(o.BBox(), 0.0, lambda q, o=o: o.Contains(q))
    for z in (extra_obstacles or []):
        o = pn.SHAPE_POLY_SET(z); o.Inflate(MM(r + 0.01), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS, MM(0.02))
        mark(o.BBox(), 0.0, lambda q, o=o: o.Contains(q))
    need = ctx.edge_clr + r + 0.01
    for j in range(ny):
        y = y0 + j * grid
        for i in range(nx):
            x = x0 + i * grid
            if not blocked[j * nx + i] and (not ctx.outline.Contains(V(x, y)) or
                                            any(seg_point_dist(a, c, (x, y)) < need for a, c in ctx.edge_segs)):
                blocked[j * nx + i] = 1

    own_pads = [p for p in ctx.pads if p.GetNetname() == net and p.IsOnLayer(layer)]
    own_trk = [(P(t.GetStart()), P(t.GetEnd()), U(t.GetWidth())) for t in ctx.tracks()
               if t.GetNetname() == net and t.GetLayer() == layer]
    own_joints = [e for a, c, _w in own_trk for e in (a, c) if not any(p.HitTest(V(*e), 0) for p in own_pads)]

    def neck_ok(P0, q, neck):
        """A neck must end at a real joint with the W-wide body (what layout-gate's width check calls a neck): not on
        a pad of the net (then it is a thin pad-to-pad run, laemp U2.4 -> D1.2), not on a track of the net, and its
        body must not cover a track end of the net outside the pads (that end becomes a T on thin copper: a second
        neck from the same pad over the first one's joint, laemp U5.2)."""
        if any(p.HitTest(V(*q), 0) for p in own_pads):
            return False
        if any(seg_point_dist(a, c, q) < tw / 2.0 + 0.005 for a, c, tw in own_trk):
            return False
        return not any(seg_point_dist(P0, q, e) < neck / 2.0 + 0.005 for e in own_joints)

    def node_near(P0, neck=None):
        """[(stub length, i, j)]: without a neck the nearest free node whose stub is clear at W (one entry); with a
        neck every free node within neck_len whose stub is clear at the neck width and passes neck_ok, nearest first
        (the nearest may sit in a pocket the W-wide path cannot leave, e.g. between the pin rows of a SOT-23)."""
        ci, cj = int(round((P0[0] - x0) / grid)), int(round((P0[1] - y0) / grid))
        found = []
        rads = 12 if neck is None else max(12, int(neck_len / grid) + 1)
        for rad in range(0, rads):
            for j in range(cj - rad, cj + rad + 1):
                for i in range(ci - rad, ci + rad + 1):
                    if max(abs(i - ci), abs(j - cj)) != rad or not (0 <= i < nx and 0 <= j < ny) or blocked[j * nx + i]:
                        continue
                    q = (x0 + i * grid, y0 + j * grid)
                    if neck is not None and (dist(P0, q) > neck_len + 1e-9 or not neck_ok(P0, q, neck)):
                        continue
                    if ctx.path_clear([P0, q], net, netclass, layer, W if neck is None else neck, step=0.05,
                                      skip_pads=skip_pads):
                        found.append((dist(P0, q), i, j))
            if found and neck is None:
                return [min(found)]
        return sorted(found)
    necked = neck_a is not None or neck_b is not None
    ss, es = node_near(A, neck_a), node_near(B, neck_b)
    if not ss or not es:
        return None
    ei, ej = es[0][1], es[0][2]
    goals = {(i, j): d for d, i, j in es}
    turn_cost = (0.0, 0.15, 0.5, 9e9, 9e9)               # 0, 45, 90 degrees; 135/180 forbidden

    def h(i, j):
        dx, dy = abs(i - ei), abs(j - ej)
        return grid * (max(dx, dy) + (2 ** 0.5 - 1) * min(dx, dy))
    starts = {(i, j, -1) for _d, i, j in ss}
    gs, prev, heap = {}, {}, []
    for d0, si, sj in ss:                                # one start without a neck; every stub node with one
        d0 = d0 if necked else 0.0                       # (no neck: exactly the search it always was)
        gs[(si, sj, -1)] = d0
        heap.append((d0 + h(si, sj), d0, (si, sj, -1)))
    heapq.heapify(heap)
    limit = max(1.6 * span, span + 5.0) + 2.0 + (2 * neck_len if necked else 0.0)
    both = neck_a is not None and neck_b is not None

    def body_ok(st, gi, gj):
        if st in starts:
            return False
        s = st
        while s not in starts:
            s = prev[s]
        qa, qb = (x0 + s[0] * grid, y0 + s[1] * grid), (x0 + gi * grid, y0 + gj * grid)
        return seg_point_dist(qb, B, qa) >= neck_b / 2.0 + 0.005 and seg_point_dist(A, qa, qb) >= neck_a / 2.0 + 0.005
    expanded = 0
    while heap:
        f_, gc, st = heapq.heappop(heap)
        i, j, d = st
        if gc > gs.get(st, 9e9) + 1e-9:
            continue
        # with necks at both ends the W-wide body between them must not be empty and neither neck's joint may lie on
        # the other neck: else the two necks are one thin pad-to-pad run to layout-gate (laemp U1.2 -> U1.3)
        if (i, j) in goals and (necked or (i, j) == (ei, ej)) and not (both and not body_ok(st, i, j)):
            path = []
            while True:
                path.append((x0 + st[0] * grid, y0 + st[1] * grid))
                if st in starts:
                    break
                st = prev[st]
            path.reverse()
            if necked:                                   # keep the stub vertices: the width changes there
                return [A] + compress(path) + [B]
            return compress([A] + path + [B])
        expanded += 1
        if expanded > 400000 or f_ > limit:
            return None
        for k, (di, dj) in enumerate(DIRS):
            ni, nj = i + di, j + dj
            if not (0 <= ni < nx and 0 <= nj < ny) or blocked[nj * nx + ni]:
                continue
            if di and dj and (blocked[j * nx + ni] or blocked[nj * nx + i]):
                continue
            tc = 0.0
            if d >= 0:
                diff = min((k - d) % 8, (d - k) % 8)
                tc = turn_cost[diff]
                if tc > 1e9:
                    continue
            ng = gc + grid * (1.41421356 if di and dj else 1.0) + tc
            nst = (ni, nj, k)
            if ng < gs.get(nst, 9e9) - 1e-9:
                gs[nst] = ng; prev[nst] = st
                heapq.heappush(heap, (ng + h(ni, nj), ng, nst))
    return None
