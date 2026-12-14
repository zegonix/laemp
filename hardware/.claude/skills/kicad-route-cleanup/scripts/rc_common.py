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
    fetched once, removals are only recorded (self.dead) and applied in save()."""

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

    def class_clr(self, name):
        return float(self.classes.get(name, self.classes["Default"]).get("clearance") or 0.2)

    def remove(self, t):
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
            self.b.Remove(t)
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
        pad_c = [(p, MM(r + max(own, self.class_clr(p.GetNetClassName())) + 0.005)) for p in pads]
        trk_c = [(t, MM(r + max(own, self.class_clr(t.GetNetClassName())) + 0.005)) for t in trks]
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
