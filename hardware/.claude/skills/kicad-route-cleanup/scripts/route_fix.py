"""Apply one clean-up pass to a KiCad board, in place, with clearance checks on every change.
Usage: route_fix.py board.kicad_pcb --pass NAME [--fixes fixes.json] [--avoid avoid.json] [options]

Passes (run them one at a time; run_cleanup.py does this and DRC-gates each one):
  tidy        drop zero-length and duplicate segments, segments buried inside one pad/via, dangling stubs and
              orphan vias; merge collinear segments of equal width
  vias        remove vias that only join tracks on one layer; replace short via hops (A -> via -> other layer ->
              via -> A) with a direct route on the original layer
  nudge       move small SMD parts (default <= 1.0 mm) when that shortens/straightens their attached tracks;
              attached track ends are dragged along
  straighten  replace detours and staircases with the shortest clear 0/45/90-degree path
  reroute     rip up traces that are mixed-width, under class width or detouring, and route each again on
              its layer at one width with a 45-degree grid router (A*); keep only clean, not-much-longer routes
  angles      chamfer corners sharper than 90 degrees (and 90-degree corners with --chamfer90)
  unify       give every trace one width: the net-class width or the widest width already in the trace,
              keeping only short necks (<= --neck mm) where it enters a fine-pitch pad
Every change is clearance-checked against foreign copper, holes, keepouts and the board edge; anything that
fails is left as it was and reported. The board's zones are not refilled here (run kicad-cli DRC with
--refill-zones --save-board afterwards)."""
import sys; sys.dont_write_bytecode = True
import argparse, fnmatch, json, math, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcbnew as pn
from rc_common import (Ctx, P, U, MM, V, key, dist, plen, turn_deg, unit, is_45, dogleg_candidates,
                       set_track_points, pad_min_dim, seg_point_dist)

STEPS = [3.0, 2.5, 2.0, 1.5, 1.2, 1.0, 0.8, 0.7, 0.6, 0.5, 0.45, 0.4, 0.35, 0.3, 0.25, 0.2, 0.15]
DEFAULT_KEEP = ["J*", "H*", "MH*", "FID*", "TP*", "SW*", "BT*"]


class Run:
    def __init__(self, ctx, args):
        self.ctx, self.args = ctx, args
        self.avoid = []
        if args.avoid and os.path.exists(args.avoid):
            self.avoid = [tuple(p) for p in json.load(open(args.avoid, encoding="utf-8"))]
        self.blocked = []

    def region_ok(self, pts, margin=1.0):
        if not self.avoid:
            return True
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, y0, x1, y1 = min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin
        return not any(x0 <= ax <= x1 and y0 <= ay <= y1 for ax, ay in self.avoid)


# ------------------------------------------------------------------------------------------------ tidy
def pass_tidy(run):
    ctx, n = run.ctx, 0
    g = ctx.build_graph()
    seen = {}
    for t in g.tracks:
        net, layer = t.GetNetname(), t.GetLayer()
        a, c = P(t.GetStart()), P(t.GetEnd())
        if dist(a, c) < 0.001:
            ctx.remove(t); ctx.record("tidy", "zero-length", net, layer, [a, c]); n += 1; continue
        k = (net, layer) + tuple(sorted([key(a), key(c)]))
        if k in seen:
            if U(seen[k].GetWidth()) < U(t.GetWidth()):
                seen[k].SetWidth(t.GetWidth())
            ctx.remove(t); ctx.record("tidy", "duplicate", net, layer, [a, c]); n += 1; continue
        seen[k] = t
        ta, tc = g.terminal(net, layer, a), g.terminal(net, layer, c)
        if ta and tc and ta[0] in ("pad", "via") and ta[0] == tc[0] and ta[1] is tc[1] and run.region_ok([a, c]):
            ctx.remove(t); ctx.record("tidy", "inside-" + ta[0], net, layer, [a, c]); n += 1
    # dangling stubs (repeat: removing one can expose the next) and orphan vias
    for _ in range(30):
        g = ctx.build_graph(); changed = False
        for t in g.tracks:
            net, layer = t.GetNetname(), t.GetLayer()
            for pt in (P(t.GetStart()), P(t.GetEnd())):
                tm = g.terminal(net, layer, pt)
                if tm is not None and tm[0] == "free" and run.region_ok([pt]):
                    ctx.remove(t); ctx.record("tidy", "dangling", net, layer, [P(t.GetStart()), P(t.GetEnd())]); n += 1
                    changed = True; break
        if not changed:
            break
    g = ctx.build_graph()
    for v in ctx.vias():
        net, pos = v.GetNetname(), P(v.GetPosition())
        if net in ctx.zone_nets or any(p.HitTest(v.GetPosition(), 0) for p in ctx.pads):
            continue
        r = U(v.GetWidth(pn.F_Cu)) / 2 + 1e-3
        if not any(t.GetNetname() == net and (dist(P(t.GetStart()), pos) <= r or dist(P(t.GetEnd()), pos) <= r) for t in g.tracks):
            ctx.remove(v); ctx.record("tidy", "orphan-via", net, None, [pos]); n += 1
    n += merge_collinear(run)
    return n


def merge_collinear(run):
    ctx, n = run.ctx, 0
    for _ in range(60):
        g = ctx.build_graph(); used = set(); merged = 0
        for (net, layer, k), lst in list(g.ends.items()):
            if len(lst) != 2:
                continue
            (s1, w1), (s2, w2) = lst
            if id(s1) in used or id(s2) in used or s1 is s2 or abs(s1.GetWidth() - s2.GetWidth()) > 1:
                continue
            j = g.endpoint(s1, w1)
            if g.terminal(net, layer, j) is not None:
                continue
            f1, f2 = g.endpoint(s1, 1 - w1), g.endpoint(s2, 1 - w2)
            if turn_deg(f1, j, f2) > 0.5 or not run.region_ok([f1, f2]):
                continue
            if w1 == 0:
                s1.SetStart(V(*f2))
            else:
                s1.SetEnd(V(*f2))
            ctx.remove(s2); used |= {id(s1), id(s2)}
            ctx.record("tidy", "merge-collinear", net, layer, [f1, f2]); merged += 1
        n += merged
        if not merged:
            break
    return n


# ------------------------------------------------------------------------------------------------ vias
def tracks_at(g, net, pos, r):
    return [(t, w) for t in g.tracks if t.GetNetname() == net
            for w, pt in ((0, P(t.GetStart())), (1, P(t.GetEnd()))) if dist(pt, pos) <= r]


def pass_vias(run):
    ctx, n = run.ctx, 0
    g = ctx.build_graph()
    for v in ctx.vias():
        net, pos = v.GetNetname(), P(v.GetPosition())
        if net in ctx.zone_nets or any(p.HitTest(v.GetPosition(), 0) for p in ctx.pads) or not run.region_ok([pos]):
            continue
        r = U(v.GetWidth(pn.F_Cu)) / 2 + 1e-3
        at = tracks_at(g, net, pos, r)
        layers = {t.GetLayer() for t, _ in at}
        if len(at) < 2 or len(layers) != 1:
            continue
        layer = next(iter(layers))
        off = [(t, w) for t, w in at if key(g.endpoint(t, w)) != key(pos)]
        # track ends that only touched the via's copper get a short bridge to its centre
        if all(ctx.path_clear([g.endpoint(t, w), pos], net, t.GetNetClassName(), layer, U(t.GetWidth()), step=0.02) for t, w in off):
            for t, w in off:
                ctx.add_track(t, layer, g.endpoint(t, w), pos, U(t.GetWidth()))
            ctx.remove(v); ctx.record("vias", "single-layer-via", net, layer, [pos], f"{len(off)} bridge(s)"); n += 1
    g = ctx.build_graph()
    done = set()
    for ch in g.chains():
        (ka, va), (kb, vb) = ch.term
        if ka != "via" or kb != "via" or va is vb or ch.net in ctx.zone_nets or ch.length() > 10.0:
            continue
        if id(va) in done or id(vb) in done or id(va) in ctx.dead or id(vb) in ctx.dead:
            continue
        pa, pb = P(va.GetPosition()), P(vb.GetPosition())
        if any(p.HitTest(va.GetPosition(), 0) or p.HitTest(vb.GetPosition(), 0) for p in ctx.pads):
            continue
        # the hop must leave from and return to one other layer (works for any copper layer count)
        ok, width, other = True, 0.0, None
        for vv, pp in ((va, pa), (vb, pb)):
            at = tracks_at(g, ch.net, pp, U(vv.GetWidth(pn.F_Cu)) / 2 + 1e-3)
            here = [(t, w) for t, w in at if t.GetLayer() == ch.layer]
            there = [(t, w) for t, w in at if t.GetLayer() != ch.layer]
            layers = {t.GetLayer() for t, _ in there}
            if len(here) != 1 or len(layers) != 1 or (other is not None and layers != {other}) \
                    or any(key(g.endpoint(t, w)) != key(pp) for t, w in there):
                ok = False; break
            other = next(iter(layers))
            width = max(width, max(U(t.GetWidth()) for t, _ in there))
        if not ok or not run.region_ok([pa, pb] + ch.pts):
            continue
        for cand in sorted(dogleg_candidates(pa, pb), key=plen):
            if ctx.path_clear(cand, ch.net, ch.netclass, other, width, step=run.args.step):
                for s in ch.segs:
                    ctx.remove(s)
                ctx.remove(va); ctx.remove(vb); done |= {id(va), id(vb)}
                for i in range(len(cand) - 1):
                    ctx.add_track(ch.segs[0], other, cand[i], cand[i + 1], width)
                ctx.record("vias", "via-hop", ch.net, other, ch.pts + cand, f"{len(ch.segs)} segs, 2 vias removed")
                n += 1; break
    return n


# ------------------------------------------------------------------------------------------------ straighten
def pass_straighten(run):
    ctx, n = run.ctx, 0
    g = ctx.build_graph()
    for ch in g.chains():
        if len(ch.segs) < 2 or any(id(s) in g.anchored for s in ch.segs):
            continue
        pts, ws = ch.pts, ch.widths()
        lo, hi = 0, len(pts) - 1
        if ch.term[0][0] == "pad" and ws[0] < max(ws) - 1e-4:
            lo = 1
        if ch.term[1][0] == "pad" and ws[-1] < max(ws) - 1e-4:
            hi = len(pts) - 2
        if hi - lo < 2:
            continue
        w = max(ws[lo:hi])
        new, i = [pts[lo]], lo
        while i < hi:
            found = None
            for j in range(min(hi, i + run.args.window), i + 1, -1):
                span = plen(pts[i:j + 1])
                for cand in sorted(dogleg_candidates(pts[i], pts[j]), key=plen):
                    if plen(cand) < span - 0.05 and ctx.path_clear(cand, ch.net, ch.netclass, ch.layer, w, step=run.args.step):
                        found = (j, cand); break
                if found:
                    break
            if found:
                new += found[1][1:]; i = found[0]
            else:
                new.append(pts[i + 1]); i += 1
        newpts = pts[:lo] + new + pts[hi + 1:]
        gain = plen(pts) - plen(newpts)
        if gain < max(0.3, 0.02 * plen(pts)) or not run.region_ok(pts + newpts):
            continue
        for s in ch.segs[lo:hi]:
            ctx.remove(s)
        for k in range(len(new) - 1):
            if dist(new[k], new[k + 1]) > 1e-4:
                ctx.add_track(ch.segs[0], ch.layer, new[k], new[k + 1], w)
        ctx.record("straighten", "shortcut", ch.net, ch.layer, pts + newpts, f"-{gain:.2f} mm")
        n += 1
    return n


# ------------------------------------------------------------------------------------------------ angles
def pass_angles(run):
    ctx, n = run.ctx, 0
    limit = 89.5 if run.args.chamfer90 else 90.5
    g = ctx.build_graph(); used = set()
    for (net, layer, k), lst in list(g.ends.items()):
        if len(lst) != 2:
            continue
        (s1, w1), (s2, w2) = lst
        if id(s1) in used or id(s2) in used:
            continue
        j = g.endpoint(s1, w1)
        if g.terminal(net, layer, j) is not None:
            continue
        f1, f2 = g.endpoint(s1, 1 - w1), g.endpoint(s2, 1 - w2)
        if turn_deg(f1, j, f2) < limit:
            continue
        u1, u2 = unit(j, f1), unit(j, f2)
        w = min(U(s1.GetWidth()), U(s2.GetWidth()))
        for d in (1.0, 0.6, 0.35, 0.2):
            d = min(d, 0.45 * dist(j, f1), 0.45 * dist(j, f2))
            p1, p2 = (j[0] + u1[0] * d, j[1] + u1[1] * d), (j[0] + u2[0] * d, j[1] + u2[1] * d)
            if d < 0.1 or not run.region_ok([p1, p2]):
                break
            if ctx.path_clear([p1, p2], net, s1.GetNetClassName(), layer, w, step=run.args.step):
                (s1.SetStart if w1 == 0 else s1.SetEnd)(V(*p1))
                (s2.SetStart if w2 == 0 else s2.SetEnd)(V(*p2))
                ctx.add_track(s1, layer, p1, p2, w); used |= {id(s1), id(s2)}
                ctx.record("angles", "chamfer", net, layer, [p1, j, p2], f"turn {turn_deg(f1, j, f2):.0f} deg")
                n += 1; break
    return n


# ------------------------------------------------------------------------------------------------ unify
def pass_unify(run):
    ctx, n, neck = run.ctx, 0, run.args.neck
    g = ctx.build_graph()
    for ch in g.chains():
        ws = ch.widths(); cw = ctx.class_width(ch.segs[0])
        L = [dist(ch.pts[i], ch.pts[i + 1]) for i in range(len(ch.segs))]
        pad_end = {}
        if ch.term[0][0] == "pad":
            pad_end[0] = (ch.term[0][1], 0)
        if ch.term[1][0] == "pad":
            pad_end[len(ch.segs) - 1] = (ch.term[1][1], 1)
        necks = {i for i in pad_end if L[i] <= neck}
        body = [i for i in range(len(ch.segs)) if i not in necks]
        if not body:
            continue
        cur_max, cur_min = max(ws[i] for i in body), min(ws[i] for i in body)
        if cur_max - cur_min < 1e-4 and cur_min >= cw - 1e-4:
            continue
        if not run.region_ok(ch.pts):
            continue
        top = max(cw, cur_max)
        cands = sorted({round(top, 3), round(cur_max, 3)} | {s for s in STEPS if cur_max - 1e-4 <= s <= top + 1e-4}, reverse=True)
        applied = None
        for W in cands:
            undo = []                                     # (track, old_width) and splits
            ok = True
            for i in body:
                s = ch.segs[i]
                if ws[i] >= W - 1e-4:
                    continue
                s.SetWidth(MM(W)); undo.append(("w", s, ws[i]))
                if ctx.track_clear(s):
                    continue
                s.SetWidth(MM(ws[i])); undo.pop()
                if i in pad_end and split_neck(run, ch, i, pad_end[i], W, ws[i], undo):
                    continue
                ok = False; break
            if ok:
                for i in necks:                            # widen necks too where they fit
                    s = ch.segs[i]
                    if ws[i] < W - 1e-4:
                        s.SetWidth(MM(W))
                        if not ctx.track_clear(s):
                            s.SetWidth(MM(ws[i]))
                applied = W; break
            for u in reversed(undo):
                if u[0] == "w":
                    u[1].SetWidth(MM(u[2]))
                else:                                      # undo a split
                    _, s, old_a, old_c, extra = u
                    set_track_points(s, old_a, old_c); ctx.remove(extra)
        if applied is not None:
            now = [U(s.GetWidth()) for s in ch.segs]
            if any(abs(x - y) > 1e-4 for x, y in zip(now, ws)) or len(ch.segs) != len(ws):
                ctx.record("unify", "width", ch.net, ch.layer, ch.pts, f"{sorted(set(round(w, 3) for w in ws))} -> {applied}")
                n += 1
            if applied < cw - 1e-4:
                run.blocked.append({"net": ch.net, "layer": ctx.b.GetLayerName(ch.layer), "widths": [round(applied, 3)],
                                    "class_width": cw, "at": [round(v, 2) for v in ch.pts[len(ch.pts) // 2]],
                                    "why": f"uniform at {applied} mm, below the {cw} mm class width (no room)"})
        else:
            run.blocked.append({"net": ch.net, "layer": ctx.b.GetLayerName(ch.layer), "widths": sorted(set(round(w, 3) for w in ws)),
                                "at": [round(v, 2) for v in ch.pts[len(ch.pts) // 2]], "why": "cannot reach one width without clearance violations"})
    return n


def split_neck(run, ch, i, pad_info, W, w_old, undo):
    """Keep a short neck of the old width at the pad end of segment i and widen the rest to W."""
    ctx, s = run.ctx, ch.segs[i]
    a, c = ch.pts[i], ch.pts[i + 1]
    pad_side = 0 if pad_info[1] == 0 else 1               # chain start or end
    pin, far = (a, c) if pad_side == 0 else (c, a)
    L = dist(pin, far)
    for nl in (0.3, 0.6, 1.0, run.args.neck):
        if nl >= L - 0.05:
            break
        u = unit(pin, far); m = (pin[0] + u[0] * nl, pin[1] + u[1] * nl)
        if not ctx.path_clear([m, far], ch.net, ch.netclass, ch.layer, W, step=run.args.step):
            continue
        old_a, old_c = P(s.GetStart()), P(s.GetEnd())
        # s keeps the far part (widened); a new neck segment pin->m keeps the old width
        s_start_is_pin = dist(old_a, pin) < 1e-6
        if s_start_is_pin:
            s.SetStart(V(*m))
        else:
            s.SetEnd(V(*m))
        s.SetWidth(MM(W))
        extra = ctx.add_track(s, ch.layer, pin, m, w_old)
        undo.append(("w", s, w_old)); undo.append(("split", s, old_a, old_c, extra))
        return True
    return False


# ------------------------------------------------------------------------------------------------ reroute
DIRS = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]


def pass_reroute(run):
    """Rip up one trace at a time and route it again at one width (class width or wider), on its own layer,
    with a grid A* that only makes 0/45/90-degree moves. Targets traces that are mixed-width, under their
    class width, or detour; a new route is kept only if it is clearance-clean and not much longer."""
    import time
    ctx, a, n = run.ctx, run.args, 0
    g = ctx.build_graph(); t0 = time.time()
    targets = []
    for ch in g.chains():
        if any(id(s) in g.anchored for s in ch.segs) or "free" in (ch.term[0][0], ch.term[1][0]):
            continue
        pts, ws = ch.pts, ch.widths(); cw = ctx.class_width(ch.segs[0])
        lo, hi = 0, len(pts) - 1
        if ch.term[0][0] == "pad" and ws[0] < max(ws) - 1e-4 and dist(pts[0], pts[1]) <= a.neck:
            lo = 1
        if ch.term[1][0] == "pad" and ws[-1] < max(ws) - 1e-4 and dist(pts[-2], pts[-1]) <= a.neck and hi - 1 > lo:
            hi -= 1
        body = ws[lo:hi]
        if not body:
            continue
        span = plen(pts[lo:hi + 1]); direct = min(plen(c) for c in dogleg_candidates(pts[lo], pts[hi]))
        mixed, under = max(body) - min(body) > 1e-4, min(body) < cw - 1e-4
        detour = span - direct > 2.0 and span > 1.3 * direct
        if mixed or under or detour:
            targets.append((ch, lo, hi, max(cw, max(body)), span))
    targets.sort(key=lambda x: x[4])
    for ch, lo, hi, W, span in targets:
        if time.time() - t0 > a.time_budget:
            run.blocked.append({"net": "-", "layer": "-", "widths": [], "at": [0, 0], "why": "reroute time budget reached"})
            break
        if not run.region_ok(ch.pts):
            continue
        A, B = ch.pts[lo], ch.pts[hi]
        path = None
        for w_try in [s for s in [W] + STEPS if s <= W + 1e-6 and s >= max(ch.widths()[lo:hi]) - 1e-6][:3]:
            path = astar(ctx, ch, A, B, w_try, a.grid, span)
            if path:
                W = w_try; break
        if not path:
            continue
        if plen(path) > max(1.5 * span, span + 4.0) or not ctx.path_clear(path, ch.net, ch.netclass, ch.layer, W, step=a.step):
            continue
        for s in ch.segs[lo:hi]:
            ctx.remove(s)
        for k in range(len(path) - 1):
            if dist(path[k], path[k + 1]) > 1e-4:
                ctx.add_track(ch.segs[0], ch.layer, path[k], path[k + 1], W)
        ctx.record("reroute", "reroute", ch.net, ch.layer, ch.pts + path,
                   f"{sorted(set(round(w, 3) for w in ch.widths()))} {span:.1f} mm -> {W} mm, {plen(path):.1f} mm")
        n += 1
    return n


def astar(ctx, ch, A, B, W, grid, span):
    import heapq
    r = W / 2.0; net, layer = ch.net, ch.layer; own = ctx.class_clr(ch.netclass)
    xs = [p[0] for p in ch.pts] + [A[0], B[0]]; ys = [p[1] for p in ch.pts] + [A[1], B[1]]
    m = 3.0
    x0, y0, x1, y1 = min(xs) - m, min(ys) - m, max(xs) + m, max(ys) + m
    nx, ny = int((x1 - x0) / grid) + 2, int((y1 - y0) / grid) + 2
    if nx * ny > 600000:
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
        cl = r + max(own, ctx.class_clr(p.GetNetClassName())) + 0.01
        mark(p.GetBoundingBox(), cl, lambda q, p=p, c=MM(cl): p.HitTest(q, c))
    for t in trks:
        cl = r + max(own, ctx.class_clr(t.GetNetClassName())) + 0.01
        mark(t.GetBoundingBox(), cl, lambda q, t=t, c=MM(cl): t.HitTest(q, c))
    for z in kos:
        o = pn.SHAPE_POLY_SET(z.Outline()); o.Inflate(MM(r + 0.01), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS, MM(0.02))
        mark(o.BBox(), 0.0, lambda q, o=o: o.Contains(q))
    need = ctx.edge_clr + r + 0.01
    for j in range(ny):
        y = y0 + j * grid
        for i in range(nx):
            x = x0 + i * grid
            if not blocked[j * nx + i] and (not ctx.outline.Contains(V(x, y)) or
                                            any(seg_point_dist(a, c, (x, y)) < need for a, c in ctx.edge_segs)):
                blocked[j * nx + i] = 1

    def node_near(P0):
        ci, cj = int(round((P0[0] - x0) / grid)), int(round((P0[1] - y0) / grid))
        best = None
        for rad in range(0, 12):
            for j in range(cj - rad, cj + rad + 1):
                for i in range(ci - rad, ci + rad + 1):
                    if max(abs(i - ci), abs(j - cj)) != rad or not (0 <= i < nx and 0 <= j < ny) or blocked[j * nx + i]:
                        continue
                    q = (x0 + i * grid, y0 + j * grid)
                    if ctx.path_clear([P0, q], net, ch.netclass, layer, W, step=0.05):
                        d = dist(P0, q)
                        if best is None or d < best[0]:
                            best = (d, i, j)
            if best:
                return best[1], best[2]
        return None
    s, e = node_near(A), node_near(B)
    if not s or not e:
        return None
    si, sj = s; ei, ej = e
    turn_cost = (0.0, 0.15, 0.5, 9e9, 9e9)               # 0, 45, 90 degrees; 135/180 forbidden

    def h(i, j):
        dx, dy = abs(i - ei), abs(j - ej)
        return grid * (max(dx, dy) + (2 ** 0.5 - 1) * min(dx, dy))
    start = (si, sj, -1)
    gs = {start: 0.0}; prev = {}
    heap = [(h(si, sj), 0.0, start)]
    limit = max(1.6 * span, span + 5.0) + 2.0
    expanded = 0
    while heap:
        f_, gc, st = heapq.heappop(heap)
        i, j, d = st
        if gc > gs.get(st, 9e9) + 1e-9:
            continue
        if (i, j) == (ei, ej):
            path = []
            while st in prev or st == start:
                path.append((x0 + st[0] * grid, y0 + st[1] * grid))
                if st == start:
                    break
                st = prev[st]
            path.reverse()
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


# ------------------------------------------------------------------------------------------------ nudge
def pass_nudge(run):
    ctx, a, n = run.ctx, run.args, 0
    keep = [p.strip() for p in (a.keep or "").split(",") if p.strip()] + DEFAULT_KEEP
    g = ctx.build_graph()
    via_pos = [(v, v.GetPosition()) for v in ctx.vias()]
    movable = []
    for f in ctx.fps:
        ref = f.GetReference()
        pads = list(f.Pads())
        if f.IsLocked() or any(fnmatch.fnmatch(ref, k) for k in keep) or not pads or len(pads) > a.max_pads:
            continue
        if any(p.GetAttribute() != pn.PAD_ATTRIB_SMD for p in pads):
            continue
        if any(p.HitTest(vp, 0) for p in pads for v, vp in via_pos if v.GetNetname() == p.GetNetname()):
            continue                                       # via-in-pad would be left behind
        movable.append(f)
    side_crt = lambda f: pn.F_CrtYd if f.GetLayer() == pn.F_Cu else pn.B_CrtYd
    grid = []
    st = a.move_step
    k = int(round(a.max_move / st))
    for ix in range(-k, k + 1):
        for iy in range(-k, k + 1):
            d = math.hypot(ix * st, iy * st)
            if 0 < d <= a.max_move + 1e-9:
                grid.append((ix * st, iy * st))
    grid.sort(key=lambda d: math.hypot(*d))
    for f in movable:
        layer = f.GetLayer()
        att = []                                           # (track, which) ends sitting on this part's pads
        for p in f.Pads():
            for t in g.tracks:
                if t.GetNetname() != p.GetNetname() or t.GetLayer() != layer:
                    continue
                for w, pt in ((0, t.GetStart()), (1, t.GetEnd())):
                    if p.HitTest(pt, 0):
                        att.append((t, w))
        if not att:
            continue
        others = [o for o in ctx.fps if o is not f and o.GetLayer() == layer and o.GetCourtyard(side_crt(o)).OutlineCount()]
        crt0 = pn.SHAPE_POLY_SET(f.GetCourtyard(side_crt(f)))
        base_overlap = sum(overlap_area(crt0, o.GetCourtyard(side_crt(o))) for o in others)
        silk_side = pn.F_SilkS if layer == pn.F_Cu else pn.B_SilkS
        foreign_silk, foreign_cu = silk_env(ctx, f, layer, silk_side)
        base_silk = silk_conflicts(f, layer, silk_side, foreign_silk, foreign_cu)
        score0 = nudge_score(att, g)
        best = None
        orig = {(id(t), w): (P(t.GetStart()) if w == 0 else P(t.GetEnd())) for t, w in att}
        for dx, dy in grid:
            move_part(f, att, dx, dy)
            ok = nudge_ok(run, f, att, others, side_crt, base_overlap) and \
                silk_conflicts(f, layer, silk_side, foreign_silk, foreign_cu) <= base_silk
            sc = nudge_score(att, g) if ok else None
            move_part(f, att, -dx, -dy)
            for t, w in att:                               # restore exact endpoints (avoid rounding drift)
                (t.SetStart if w == 0 else t.SetEnd)(V(*orig[(id(t), w)]))
            if ok and sc < score0 - a.min_gain and (best is None or sc < best[0]):
                best = (sc, dx, dy)
        if best:
            sc, dx, dy = best
            pos0 = P(f.GetPosition())
            if not run.region_ok([pos0, (pos0[0] + dx, pos0[1] + dy)], margin=2.0):
                continue
            move_part(f, att, dx, dy)
            ctx.record("nudge", "move-part", f.GetReference(), layer, [pos0, (pos0[0] + dx, pos0[1] + dy)],
                       f"{f.GetReference()} moved ({dx:+.2f}, {dy:+.2f}) mm, score {score0:.2f} -> {sc:.2f}")
            n += 1
    return n


def silk_boxes(f, silk_side):
    boxes = [it.GetBoundingBox() for it in f.GraphicalItems() if it.GetLayer() == silk_side]
    for txt in (f.Reference(), f.Value()):
        if txt.GetLayer() == silk_side and txt.IsVisible():
            boxes.append(txt.GetBoundingBox())
    return boxes


def silk_items(f, silk_side):
    items = [it for it in f.GraphicalItems() if it.GetLayer() == silk_side]
    for txt in (f.Reference(), f.Value()):
        if txt.GetLayer() == silk_side and txt.IsVisible():
            items.append(txt)
    return items


def silk_env(ctx, f, layer, silk_side):
    """Silkscreen items and pads of every other part on the same side (they don't move)."""
    fsilk, fcu = [], []
    for o in ctx.fps:
        if o is f:
            continue
        fsilk += silk_items(o, silk_side)
        fcu += [p for p in o.Pads() if p.IsOnLayer(layer)]
    return fsilk, fcu


def silk_conflicts(f, layer, silk_side, foreign_silk, foreign_cu):
    """Count exact shape collisions (glyph outlines, not bounding boxes) of this part's silkscreen with other
    silk and pads, and of its pads with other silk, so a move cannot add silk_overlap / silk_over_copper
    findings. Bounding boxes are only a cheap pre-filter: a reference text's box often overlaps a module
    outline already while the letters themselves don't."""
    n = 0
    for m in silk_items(f, silk_side):
        mb, ms = m.GetBoundingBox(), m.GetEffectiveShape(silk_side)
        for o in foreign_silk:
            if o.GetBoundingBox().Intersects(mb) and ms.Collide(o.GetEffectiveShape(silk_side), 0):
                n += 1
        for o in foreign_cu:
            if o.GetBoundingBox().Intersects(mb) and ms.Collide(o.GetEffectiveShape(layer), 0):
                n += 1
    for p in f.Pads():
        if not p.IsOnLayer(layer):
            continue
        pb, ps = p.GetBoundingBox(), p.GetEffectiveShape(layer)
        for o in foreign_silk:
            if o.GetBoundingBox().Intersects(pb) and ps.Collide(o.GetEffectiveShape(silk_side), 0):
                n += 1
    return n


def move_part(f, att, dx, dy):
    f.Move(V(dx, dy))
    if hasattr(f, "BuildCourtyardCaches"):
        f.BuildCourtyardCaches()
    for t, w in att:
        pt = P(t.GetStart()) if w == 0 else P(t.GetEnd())
        (t.SetStart if w == 0 else t.SetEnd)(V(pt[0] + dx, pt[1] + dy))


def nudge_score(att, g):
    """Attached track length + 0.5 per off-45 segment + 1.0 per sharp corner at the dragged ends."""
    sc = 0.0
    for t, w in att:
        a, c = P(t.GetStart()), P(t.GetEnd())
        sc += dist(a, c) + (0.0 if is_45(a, c) else 0.5)
        far = c if w == 0 else a
        nb = [s for s, _ in g.ends.get((t.GetNetname(), t.GetLayer(), key(far)), []) if s is not t]
        if len(nb) == 1:
            s = nb[0]; sa, sc2 = P(s.GetStart()), P(s.GetEnd())
            beyond = sc2 if dist(sa, far) < 1e-3 else sa
            near = a if w == 0 else c
            if turn_deg(near, far, beyond) > 90.5:
                sc += 1.0
    return sc


def overlap_area(p1, p2):
    if not p1.OutlineCount() or not p2.OutlineCount():
        return 0.0
    i = pn.SHAPE_POLY_SET(p1); i.BooleanIntersection(p2)
    return U(U(i.Area())) if i.OutlineCount() else 0.0


def nudge_ok(run, f, att, others, side_crt, base_overlap):
    ctx = run.ctx
    crt = f.GetCourtyard(side_crt(f))
    if crt.OutlineCount():
        if sum(overlap_area(pn.SHAPE_POLY_SET(crt), o.GetCourtyard(side_crt(o))) for o in others) > base_overlap + 1e-4:
            return False
        ch = crt.Outline(0)
        for k in range(ch.PointCount()):
            x, y = P(ch.CPoint(k))
            if not ctx.outline.Contains(V(x, y)) or any(seg_point_dist(a, c, (x, y)) < 0.1 for a, c in ctx.edge_segs):
                return False
    if any(z.GetDoNotAllowFootprints() and z.Outline().Contains(f.GetPosition()) for z in ctx.rules):
        return False
    own = {id(q) for q in run.ctx.pads if q.GetParentFootprint() is not None and q.GetParentFootprint().GetReference() == f.GetReference()}
    for p in f.Pads():
        L = pn.F_Cu if p.IsOnLayer(pn.F_Cu) else pn.B_Cu
        poly = p.GetEffectivePolygon(L, pn.ERROR_INSIDE)
        ring = [P(poly.Outline(0).CPoint(k)) for k in range(poly.Outline(0).PointCount())]
        pts = []
        for k in range(len(ring)):
            a, c = ring[k], ring[(k + 1) % len(ring)]
            m = max(1, int(dist(a, c) / 0.1))
            pts += [(a[0] + (c[0] - a[0]) * i / m, a[1] + (c[1] - a[1]) * i / m) for i in range(m)]
        if not ctx.path_clear(pts, p.GetNetname(), p.GetNetClassName(), L, 0.0, step=10.0, skip_pads=own):
            return False
    for t, _ in att:
        if not ctx.track_clear(t):
            return False
    return True


PASSES = {"tidy": pass_tidy, "vias": pass_vias, "nudge": pass_nudge, "straighten": pass_straighten,
          "reroute": pass_reroute, "angles": pass_angles, "unify": pass_unify}

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board"); ap.add_argument("--pass", dest="pass_name", required=True, choices=sorted(PASSES))
    ap.add_argument("--out", help="output board (default: overwrite input)")
    ap.add_argument("--fixes", help="write the list of applied fixes (JSON)")
    ap.add_argument("--avoid", help="JSON list of [x, y] points: no fix may touch within 1 mm of these")
    ap.add_argument("--neck", type=float, default=1.2, help="max length of a narrower neck at a pad (mm)")
    ap.add_argument("--step", type=float, default=0.1, help="clearance sampling step (mm)")
    ap.add_argument("--window", type=int, default=14, help="straighten: max vertices skipped per shortcut")
    ap.add_argument("--chamfer90", action="store_true", help="angles: also chamfer 90-degree corners")
    ap.add_argument("--keep", default="", help="nudge: extra comma-separated reference patterns never to move")
    ap.add_argument("--max-move", type=float, default=1.0, help="nudge: max part displacement (mm)")
    ap.add_argument("--move-step", type=float, default=0.25, help="nudge: grid step (mm)")
    ap.add_argument("--max-pads", type=int, default=8, help="nudge: only parts with at most this many pads")
    ap.add_argument("--min-gain", type=float, default=0.3, help="nudge: min score improvement (mm-equivalent)")
    ap.add_argument("--grid", type=float, default=0.1, help="reroute: router grid (mm)")
    ap.add_argument("--time-budget", type=float, default=300, help="reroute: seconds before it stops starting new traces")
    a = ap.parse_args()
    ctx = Ctx(a.board); run = Run(ctx, a)
    count = PASSES[a.pass_name](run)
    ctx.save(a.out or a.board)
    res = {"pass": a.pass_name, "applied": count, "fixes": ctx.fixes, "blocked": run.blocked}
    if a.fixes:
        json.dump(res, open(a.fixes, "w", encoding="utf-8"), indent=1)
    kinds = {}
    for fx in ctx.fixes:
        kinds[fx["kind"]] = kinds.get(fx["kind"], 0) + 1
    print(f"{a.pass_name}: {count} fixes {kinds}; blocked {len(run.blocked)}")
