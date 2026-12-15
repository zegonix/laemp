"""In-block placement: anchor first, then switching-loop parts, the rest of each switching node (the inductor),
keep-near parts, the remaining members.
Deterministic: candidates are scanned in a fixed order and only a strictly lower cost replaces the best."""
import math
import sys

import pcbnew as pn

sys.dont_write_bytecode = True

import geom  # noqa: E402
from checks.loops import boot_cap_refs, mst_length, polygon_area  # noqa: E402  (layout-gate/scripts on sys.path, R1)

GRID_MM = 0.25
SEARCH_MM = 8.0
WIDER_MM = (12.0, 16.0)           # tried in turn, only when nothing fits within SEARCH_MM
ROTATIONS = (0, 90, 180, 270)
CONN_WEIGHT = 0.2
SHORTFALL_WEIGHT = 100.0          # mm2 of loop area per mm a loop part misses its own keep-near rule
PERIMETER_WEIGHT = 0.01           # loop-perimeter tie-break: near-equal areas prefer the compact pose
SW_WEIGHT = 1.0                   # mm2 of loop area per mm of switching node (pad-centre tree) for a loop part on it
MARGIN_MM = 1.0


class PlacementError(Exception):
    """A block could not be placed (a part has no room). `block` is its id; `unplaced` lists the parts with no room."""

    def __init__(self, message, block=None, unmet=(), unplaced=()):
        super().__init__(message)
        self.block, self.unmet, self.unplaced = block, list(unmet), list(unplaced)


class Poses(dict):
    """{ref: (x, y, rotation)} plus `unmet`: [(ref, to_ref, pad, distance mm, max mm)] (pad: the nearest of the
    rule's target pads) for keep-near rules the
    best pose found could not meet (the part is placed anyway; the placement gate fails on it), and `widened`:
    {ref: search radius mm} for parts that only fitted beyond SEARCH_MM, and `sw_long`: [(loop id, sw_net, length mm,
    max mm)] for switching nodes whose pad-centre spanning tree exceeds the loop's max_sw_len_mm."""

    def __init__(self, *a, unmet=(), widened=None, sw_long=(), **kw):
        super().__init__(*a, **kw)
        self.unmet = list(unmet)
        self.widened = dict(widened or {})
        self.sw_long = list(sw_long)


def _ring(r_in, r_out):
    """Grid offsets with r_in < distance <= r_out, in the fixed scan order (rows of i, then j). r_in < 0: the disc."""
    n = int(r_out / GRID_MM)
    return [(i * GRID_MM, j * GRID_MM) for i in range(-n, n + 1) for j in range(-n, n + 1)
            if r_in + 1e-9 < math.hypot(i * GRID_MM, j * GRID_MM) <= r_out + 1e-9]


# (radius, offsets of the ring out to that radius): the 8 mm disc first, then each wider ring on its own, so a
# widened search scans only the new ring and a part that fits within 8 mm sees exactly the old candidates
_RINGS = []
for _r_in, _r_out in zip((-1.0, SEARCH_MM) + WIDER_MM[:-1], (SEARCH_MM,) + WIDER_MM):
    _RINGS.append((_r_out, _ring(_r_in, _r_out)))


def _area(pts):
    """Loop area: the union of the polygon's lobes (a figure-eight counts both lobes, never their difference)."""
    return polygon_area(pts) if len(pts) >= 3 else 0.0


def _perimeter(pts):
    """Length of the closed pad-centre polygon (0 for fewer than two points)."""
    if len(pts) < 2:
        return 0.0
    return sum(math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]) for i in range(len(pts)))


def _set_dist(pads, x, y, s):
    """Keep-near distance of a candidate (`pads` local, placed at x, y) to a target pad set s = [(xy, net)]: from the
    candidate's pads on the target pad's net (all its pads when none shares it) to the nearest pad of the set; the
    gate measures the same way (checks.proximity.keep_near_pads)."""
    best = None
    for t, tn in s:
        ds = [math.hypot(px + x - t[0], py + y - t[1]) for _n, net, px, py in pads if tn and net == tn]
        ds = ds or [math.hypot(px + x - t[0], py + y - t[1]) for _n, _net, px, py in pads]
        best = min(ds) if best is None else min(best, min(ds))
    return best


class _Placer:
    def __init__(self, board, block, obstacles, area=None):
        self.block = block
        self.fps = {f.GetReference(): f for f in board.GetFootprints()}
        self.members = [block.anchor] + [m for m in block.members if m != block.anchor]
        missing = [r for r in self.members if r not in self.fps]
        if missing:
            raise ValueError("block %s names part(s) not on the board: %s" % (block.id, ", ".join(missing)))
        self.models = {}
        self.poses = {}
        self.external = set()           # locked parts outside the block that keep-near rules point at
        self.pads = []                  # (ref, number, net, x, y) of placed parts
        self.rects = []                 # (courtyard rectangle, sides) of placed parts and obstacles
        self.area = geom.Area(area) if area is not None else None
        for o, sides in geom.tagged(obstacles):
            self.rects.extend((r, sides) for r in geom.outline_rects(o))
        self.widened = {}               # ref -> radius (mm) of the ring it was placed in, beyond SEARCH_MM

    def model(self, ref, rot):
        key = (ref, rot)
        if key not in self.models:
            self.models[key] = geom.local_model(self.fps[ref], rot)
        return self.models[key]

    def commit(self, ref, x, y, rot):
        rect, pads = self.model(ref, rot)
        self.poses[ref] = (x, y, rot)
        self.rects.append((rect.moved(x, y), geom.fp_sides(self.fps[ref])))
        self.pads.extend((ref, num, net, px + x, py + y) for num, net, px, py in pads)

    def add_external(self, ref):
        """Seed a locked footprint outside the block at its real pose (target of a keep-near rule)."""
        fp = self.fps[ref]
        pos = fp.GetPosition()
        x, y = pn.ToMM(pos.x), pn.ToMM(pos.y)
        rect, pads = self.model(ref, fp.GetOrientationDegrees())
        self.external.add(ref)
        self.rects.append((rect.moved(x, y), geom.fp_sides(fp)))
        self.pads.extend((ref, num, net, px + x, py + y) for num, net, px, py in pads)

    def pad_xy(self, ref, num):
        for r, n, _net, x, y in self.pads:
            if r == ref and n == str(num):
                return (x, y)
        return None

    def conn_len(self, pads, x, y):
        """Sum over the candidate's pads of the distance to the nearest placed pad on the same net."""
        total = 0.0
        for _num, net, px, py in pads:
            if not net:
                continue
            best = min((math.hypot(px + x - qx, py + y - qy) for _r, _n, qnet, qx, qy in self.pads if qnet == net),
                       default=None)
            if best is not None:
                total += best
        return total

    def search(self, ref, center, cost, offsets=None):
        """Best (cost, x, y, rot) on the 0.25 mm grid among `offsets` around `center` (default: within SEARCH_MM);
        None if nothing fits."""
        gx = round(center[0] / GRID_MM) * GRID_MM
        gy = round(center[1] / GRID_MM) * GRID_MM
        best = None
        sides = geom.fp_sides(self.fps[ref])
        rects = [o for o, s in self.rects if s & sides]        # only courtyards on a side this part occupies
        for rot in ROTATIONS:
            rect, pads = self.model(ref, rot)
            for ox, oy in (_RINGS[0][1] if offsets is None else offsets):
                x, y = gx + ox, gy + oy
                r = rect.moved(x, y)
                if any(geom.overlaps(r, o) for o in rects):
                    continue
                if self.area is not None and not self.area.inside((r.x0, r.y0, r.x1, r.y1)):
                    continue
                c = cost(pads, x, y)
                if best is None or c < best[0] - 1e-9:
                    best = (c, x, y, rot)
        return best

    def put(self, ref, center, cost):
        """Place at the best pose within SEARCH_MM; when nothing fits there, at the best pose of the next wider ring
        (12, then 16 mm), recorded in self.widened. PlacementError when even the widest ring has no room."""
        for radius, offsets in _RINGS:
            found = self.search(ref, center, cost, offsets)
            if found is not None:
                break
        else:
            raise PlacementError("no room for %s in block %s (searched %g mm around it)"
                                 % (ref, self.block.id, _RINGS[-1][0]), self.block.id, (), [ref])
        if radius > SEARCH_MM:
            self.widened[ref] = radius
        _c, x, y, rot = found
        self.commit(ref, x, y, rot)

    def nearest_placed(self, pads):
        """Position of the placed pad closest to the anchor that shares a net with `pads`; anchor position if none."""
        nets = {net for _n, net, _x, _y in pads if net}
        ax, ay, _ = self.poses[self.block.anchor]
        hits = [(math.hypot(x - ax, y - ay), x, y) for _r, _n, net, x, y in self.pads if net in nets]
        if hits:
            _d, x, y = min(hits)
            return (x, y)
        return (ax, ay)


def place_block(board, block, loops, near, anchor_pose, obstacles, area=None):
    """Place the members of `block`. Returns Poses {ref: (x, y, rotation)}: board coordinates when `anchor_pose` is
    given, else block-local with the anchor at the origin. Obstacles: SHAPE_POLY_SETs (both sides) or
    (SHAPE_POLY_SET, sides) tuples; a part only collides with courtyards on a side it occupies. `area` (board
    coordinates, with anchor_pose): candidates whose courtyard leaves it are rejected. Raises PlacementError only when
    a part has no room; a keep-near distance the best pose cannot meet is recorded in Poses.unmet."""
    p = _Placer(board, block, obstacles, area)
    p.commit(block.anchor, *(anchor_pose if anchor_pose is not None else (0.0, 0.0, 0.0)))
    members = set(p.members)

    # locked members never move: seed them at their real board pose
    for ref in p.members[1:]:
        fp = p.fps[ref]
        if fp.IsLocked():
            if anchor_pose is None:
                raise ValueError("block %s has locked member %s: block-local placement cannot keep it in place; "
                                 "pass anchor_pose" % (block.id, ref))
            pos = fp.GetPosition()
            p.commit(ref, pn.ToMM(pos.x), pn.ToMM(pos.y), fp.GetOrientationDegrees())

    # keep-near targets outside the block must be locked footprints (real pose), else fail up front
    for k in near:
        if k.ref in members and k.to_ref not in members and k.to_ref not in p.external:
            tf = p.fps.get(k.to_ref)
            if tf is None or not tf.IsLocked():
                raise PlacementError("keep-near target %s for %s is not in block %s and not locked"
                                     % (k.to_ref, k.ref, block.id), block.id, [k.ref])
            p.add_external(k.to_ref)

    by_ref = {}                                       # keep-near rules per part of this block
    for k in near:
        if k.ref in members:
            by_ref.setdefault(k.ref, []).append(k)

    def target_sets(rules):
        """Per rule: (max_mm, [(target pad xy, its net)]) over the rule's placed target pads; rules whose target
        pads are not placed yet are left out."""
        out = []
        for k in rules:
            s = [(p.pad_xy(k.to_ref, n), next((net for r, nn, net, _x, _y in p.pads if (r, nn) == (k.to_ref, n)), ""))
                 for n in k.target_pads()]
            s = [(t, tn) for t, tn in s if t is not None]
            if s:
                out.append((k.max_mm, s))
        return out

    # 2. loop parts, in loop order. Cost: loop area + 100 mm2 per mm a part's own keep-near rule is missed (the
    # pad-centre area is blind to distance: a collinear pose scores ~0 however far out a cap sits, laemp C13, ruling
    # R23) + 0.01 x the loop perimeter as a tie-break towards the compact pose + the connection-length term; a part
    # with a pad on the loop's sw_net also pays 1 mm2 per mm of the switching node's pad-centre tree and 100 mm2 per
    # mm over max_sw_len_mm (a collinear diode 4.5 mm out scored ~0 on area alone, ruling R25)
    # a bootstrap cap on a switching node does not count towards its length (BOOT-SW gate charge only, ruling R26)
    boot = {lp.sw_net: boot_cap_refs(p.fps.values(), lp.sw_net) for lp in loops if lp.sw_net}
    for loop in loops:
        for idx, (ref, _num) in enumerate(loop.pads):
            if ref in p.poses or ref not in members:
                continue
            center = None
            for j in list(range(idx - 1, -1, -1)) + list(range(idx + 1, len(loop.pads))):
                center = p.pad_xy(*loop.pads[j])
                if center is not None:
                    break
            if center is None:
                center = p.poses[block.anchor][:2]

            kn = target_sets(by_ref.get(ref, []))
            sw_skip = boot.get(loop.sw_net, set())
            sw_fixed = [(x, y) for r, _n, n, x, y in p.pads if loop.sw_net and n == loop.sw_net and r not in sw_skip]

            def cost(pads, x, y, loop=loop, ref=ref, kn=kn, sw_fixed=sw_fixed):
                poly = []
                for r, n in loop.pads:
                    if r == ref:
                        poly.extend((px + x, py + y) for num, _net, px, py in pads if num == str(n))
                    else:
                        xy = p.pad_xy(r, n)
                        if xy is not None:
                            poly.append(xy)
                c = _area(poly) + PERIMETER_WEIGHT * _perimeter(poly) + CONN_WEIGHT * p.conn_len(pads, x, y)
                for mx, s in kn:
                    c += SHORTFALL_WEIGHT * max(0.0, _set_dist(pads, x, y, s) - mx)
                own_sw = [(px + x, py + y) for _num, n, px, py in pads
                          if loop.sw_net and n == loop.sw_net and ref not in boot.get(loop.sw_net, ())]
                if own_sw:                     # a loop pad on the switching node (the diode): keep the node short
                    tree = mst_length(sw_fixed + own_sw)
                    c += SW_WEIGHT * tree + SHORTFALL_WEIGHT * max(0.0, tree - float(loop.max_sw_len_mm))
                return c

            p.put(ref, center, cost)

    # 2b. the rest of each switching node (the inductor's SW pad: off the loop polygon), right after the loop parts.
    # Cost: the gap from the part's sw_net pad to the nearest placed sw_net pad, which keeps the node short, + the
    # part's own keep-near shortfall + the connection-length tie-break. Placed later by connection length alone, the
    # inductor was pulled towards its output side or found the room by the IC taken (laemp: 7-12 mm out, ruling R25)
    for loop in loops:
        net = loop.sw_net
        if not net:
            continue
        for ref in p.members:
            if ref in p.poses or ref in boot[net] or not any(n == net for _num, n, _x, _y in p.model(ref, 0)[1]):
                continue
            placed = [(x, y) for r, _n, n, x, y in p.pads if n == net and r not in boot[net]]
            if not placed:
                continue
            kn = target_sets(by_ref.get(ref, []))

            def cost(pads, x, y, net=net, placed=placed, kn=kn):
                gap = min(math.hypot(px + x - qx, py + y - qy) for _num, n, px, py in pads if n == net
                          for qx, qy in placed)
                c = gap + CONN_WEIGHT * p.conn_len(pads, x, y)
                for mx, s in kn:
                    c += SHORTFALL_WEIGHT * max(0.0, _set_dist(pads, x, y, s) - mx)
                return c

            p.put(ref, min(placed, key=lambda q: math.hypot(q[0] - p.poses[block.anchor][0],
                                                           q[1] - p.poses[block.anchor][1])), cost)

    # 3. keep-near parts (a part may carry several rules; its target must already be placed)
    pending = [r for r in p.members if r in by_ref and r not in p.poses]
    while pending:
        ready = [r for r in pending if all(k.to_ref in p.poses or k.to_ref in p.external for k in by_ref[r])]
        if not ready:
            break
        # tightest rule first (smallest max_mm), ties in member order: a feedback divider (3 mm) must not find the
        # room round its pin taken by bulk caps with looser limits (laemp R7/R8, ruling R22)
        ref = min(ready, key=lambda r: min(k.max_mm for k in by_ref[r]))
        rules = by_ref[ref]
        # per rule: [(target pad xy, its net)], one entry per target pad (a to_pads set counts its nearest pad)
        sets = [[(p.pad_xy(k.to_ref, n), n) for n in k.target_pads()] for k in rules]
        bad = [k.to_ref + "." + n for k, s in zip(rules, sets) for t, n in s if t is None]
        if bad:
            raise ValueError("keep-near target pad not found: %s" % ", ".join(bad))
        sets = [[(t, next(net for r, nn, net, _x, _y in p.pads if (r, nn) == (k.to_ref, n))) for t, n in s]
                for k, s in zip(rules, sets)]

        def cost(pads, x, y, sets=sets):
            return sum(_set_dist(pads, x, y, s) for s in sets)

        p.put(ref, sets[0][0][0], cost)
        pending.remove(ref)

    # 4. everything else: minimise connection length
    for ref in p.members:
        if ref in p.poses:
            continue
        pads = p.model(ref, 0)[1]
        p.put(ref, p.nearest_placed(pads), lambda pads, x, y: p.conn_len(pads, x, y))

    unmet = []
    for ref, rules in by_ref.items():
        for k in rules:
            best = None                                  # (distance, target pad) to the nearest target pad
            for num in k.target_pads():
                t = p.pad_xy(k.to_ref, num)
                if t is None:
                    continue
                tnet = next(net for r, n, net, _x, _y in p.pads if (r, n) == (k.to_ref, num))
                ds = [math.hypot(x - t[0], y - t[1]) for r, _n, net, x, y in p.pads if r == ref and tnet and net == tnet]
                ds = ds or [math.hypot(x - t[0], y - t[1]) for r, _n, _net, x, y in p.pads if r == ref]
                d = min(ds) if ds else float("inf")
                if best is None or d < best[0]:
                    best = (d, num)
            if best is not None and best[0] > k.max_mm + 1e-9:
                unmet.append((ref, k.to_ref, best[1], best[0], k.max_mm))
    # switching nodes over their limit, measured as the gate does at placement (spanning tree of the pad centres;
    # pads of the net outside this block are not seen here)
    sw_long, seen = [], set()
    for loop in loops:
        if loop.sw_net and loop.sw_net not in seen:
            seen.add(loop.sw_net)
            ln = mst_length([(x, y) for r, _n, n, x, y in p.pads if n == loop.sw_net and r not in boot[loop.sw_net]])
            if ln > float(loop.max_sw_len_mm) + 1e-9:
                sw_long.append((loop.id, loop.sw_net, ln, float(loop.max_sw_len_mm)))
    return Poses(p.poses, unmet=unmet, widened=p.widened, sw_long=sw_long)


def block_outline(board, poses):
    """Union of the courtyards of the placed parts plus a 1.0 mm margin."""
    fps = {f.GetReference(): f for f in board.GetFootprints()}
    out = None
    for ref, (x, y, rot) in poses.items():
        r = geom.local_model(fps[ref], rot)[0].moved(x, y)
        out = r if out is None else out.union(r)
    if out is None:
        raise ValueError("no parts to outline")
    return out.grown(MARGIN_MM)

