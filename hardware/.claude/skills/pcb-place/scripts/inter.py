"""Inter-block arrangement: simulated annealing of block rectangles inside the board area.

State: (x, y, rotation) per unpinned block, x/y on a 0.5 mm grid, rotation 0/90/180/270. Pinned blocks (locked anchor)
and obstacles are fixed rectangles. Everything in the inner loop is plain tuple arithmetic on rectangles."""
import math
import random
import sys

sys.dont_write_bytecode = True

from dataclasses import dataclass  # noqa: E402


import geom  # noqa: E402

GRID_MM = 0.5
STEPS = 20000
COOLING = 0.995
T0_FRACTION = 0.10
MAX_SHIFT_MM = 5.0
APART_WEIGHT = 50.0
INVERSION_WEIGHT = 2.0
ROTATIONS = (0, 90, 180, 270)
EPS = 1e-6


class NoFit(Exception):
    """A block has no legal place. args[0] is the block id; args[1], when present, names the keep-apart rule that
    ruled out the places it would otherwise fit."""


@dataclass
class HardApart:
    """A keep-apart between parts of two different blocks, a hard limit (ruling R26): every rectangle of side a stays
    at least `min_mm` edge to edge from every rectangle of side b. A side owned by an unpinned block (`a_block` /
    `b_block` its id) has rectangles relative to the block origin, like BlockGeom.rect; a side with block None is
    fixed (pinned block, locked or unassigned part) and has board coordinates. The rectangles cover the real shapes
    (courtyard, pads), so a pose that keeps the rectangles apart keeps the shapes apart."""
    a_block: object
    a_rects: list
    b_block: object
    b_rects: list
    min_mm: float
    label: str


@dataclass
class BlockGeom:
    """`rect` is the block outline relative to its origin (the anchor) for an unpinned block, and in board
    coordinates for a pinned one (then `pose` is only informational)."""
    id: str
    rect: geom.Rect
    pinned: bool = False
    pose: tuple = (0.0, 0.0, 0.0)
    sides: frozenset = geom.BOTH        # board sides the block occupies (union of its members' sides)


def rotate_rect(r, rot):
    """Rect turned by `rot` degrees about the origin, KiCad convention (positive = counter-clockwise on screen,
    y down): (x, y) -> (x cos + y sin, -x sin + y cos)."""
    rot = int(rot) % 360
    if rot == 0:
        return r
    if rot == 90:
        return geom.Rect(r.y0, -r.x1, r.y1, -r.x0)
    if rot == 180:
        return geom.Rect(-r.x1, -r.y1, -r.x0, -r.y0)
    if rot == 270:
        return geom.Rect(-r.y1, r.x0, -r.y0, r.x1)
    raise ValueError("rotation must be a multiple of 90, got %s" % rot)


def rect_gap(a, b):
    """Edge-to-edge distance of two (x0, y0, x1, y1) tuples; 0 when they touch or overlap."""
    dx = max(b[0] - a[2], a[0] - b[2], 0.0)
    dy = max(b[1] - a[3], a[1] - b[3], 0.0)
    return math.hypot(dx, dy)


def _ov(a, b):
    return a[0] < b[2] - EPS and b[0] < a[2] - EPS and a[1] < b[3] - EPS and b[1] < a[3] - EPS


_Area = geom.Area


def _tup(r):
    return (r.x0, r.y0, r.x1, r.y1)


def place_blocks(blocks, flow, area, obstacles, apart, nets, seed=1, hard=()):
    """Arrange the unpinned blocks. `nets[(a, b)]` is the (already weighted) connection count between blocks a and b
    (either key order); `apart` rules name block ids and need `min_mm` edge-to-edge between the block rectangles
    (a cost). `hard`: HardApart rules, legal or not like an overlap, in the start search and in every move; a block
    with no legal start because of one raises NoFit(block id, "keep-apart <label> (min <m> mm)").
    Obstacles are SHAPE_POLY_SETs (both sides) or (SHAPE_POLY_SET, sides) tuples; a block collides only with blocks
    and obstacles on a side it occupies (BlockGeom.sides; a block with a THT part occupies both).
    Returns {block id: (x, y, rotation)} for the unpinned blocks. Raises NoFit(block id) when a block has no legal
    place. Deterministic for a given seed."""
    ar = _Area(area)
    fixed = [(r, sides) for o, sides in geom.tagged(obstacles) for r in (_tup(x) for x in geom.outline_rects(o))]
    fixed += [(_tup(b.rect), b.sides) for b in blocks if b.pinned]
    free = [b for b in blocks if not b.pinned]
    if not free:
        return {}
    idx = {b.id: i for i, b in enumerate(free)}
    sides = [b.sides for b in free]
    rr = [{rot: _tup(rotate_rect(b.rect, rot)) for rot in ROTATIONS} for b in free]
    pinned_centre = {b.id: ((b.rect.x0 + b.rect.x1) / 2, (b.rect.y0 + b.rect.y1) / 2) for b in blocks if b.pinned}
    pairs = []
    for (a, b), n in nets.items():
        if n and a != b and (a in idx or a in pinned_centre) and (b in idx or b in pinned_centre):
            pairs.append((idx.get(a), pinned_centre.get(a), idx.get(b), pinned_centre.get(b), float(n)))
    rules = [(idx.get(k.a), k.a, idx.get(k.b), k.b, float(k.min_mm)) for k in apart
             if (k.a in idx or k.a in pinned_centre) and (k.b in idx or k.b in pinned_centre) and k.a != k.b]
    pinned_rect = {b.id: _tup(b.rect) for b in blocks if b.pinned}
    inv_pairs = []                      # flow order along the x axis: every earlier/later pair is one inversion test
    ids = [f for f in flow if f in idx or f in pinned_centre]
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            inv_pairs.append((idx.get(ids[i]), pinned_centre.get(ids[i]), idx.get(ids[j]), pinned_centre.get(ids[j])))

    def placed(state, i):
        x, y, rot = state[i]
        r = rr[i][rot]
        return (r[0] + x, r[1] + y, r[2] + x, r[3] + y)

    # hard keep-apart rules per unpinned block: (my side's rects per rotation, other block index or None, the other
    # side's rects (per rotation, or fixed board tuples), min mm, label)
    hard_of = [[] for _ in free]
    for h in hard:
        ia = idx.get(h.a_block) if h.a_block is not None else None
        ib = idx.get(h.b_block) if h.b_block is not None else None
        if (ia is None and ib is None) or ia == ib:
            continue

        def side(i, rects):
            if i is None:
                return [_tup(r) for r in rects]
            return {rot: [_tup(rotate_rect(r, rot)) for r in rects] for rot in ROTATIONS}
        sa, sb = side(ia, h.a_rects), side(ib, h.b_rects)
        if ia is not None:
            hard_of[ia].append((sa, ib, sb, float(h.min_mm), h.label))
        if ib is not None:
            hard_of[ib].append((sb, ia, sa, float(h.min_mm), h.label))

    def hard_broken(state, i, x, y, rot):
        """Label of the first hard keep-apart the pose breaks (against fixed sides and placed blocks), or None."""
        for mine, j, other, m, label in hard_of[i]:
            if j is None:
                theirs = other
            elif state[j] is None:
                continue
            else:
                jx, jy, jr = state[j]
                theirs = [(r[0] + jx, r[1] + jy, r[2] + jx, r[3] + jy) for r in other[jr]]
            for r in mine[rot]:
                t = (r[0] + x, r[1] + y, r[2] + x, r[3] + y)
                if any(rect_gap(t, o) < m - EPS for o in theirs):
                    return label + " (min %g mm)" % m
        return None

    def legal(state, i, x, y, rot, why=None):
        r = rr[i][rot]
        t = (r[0] + x, r[1] + y, r[2] + x, r[3] + y)
        if not ar.inside(t):
            return False
        si = sides[i]
        for f, fs in fixed:
            if si & fs and _ov(t, f):
                return False
        for j, s in enumerate(state):
            if j != i and s is not None and si & sides[j] and _ov(t, placed(state, j)):
                return False
        broken = hard_broken(state, i, x, y, rot) if hard_of[i] else None
        if broken:
            if why is not None:
                why[broken] = why.get(broken, 0) + 1
            return False
        return True

    # initial state: largest block first, first fit scanning rows on the 0.5 mm grid
    order = sorted(range(len(free)), key=lambda i: (-free[i].rect.width * free[i].rect.height, i))
    state = [None] * len(free)
    for i in order:
        done = False
        why = {}
        for rot in (0, 90):
            r = rr[i][rot]
            xa = int(math.ceil((ar.x0 - r[0]) / GRID_MM - EPS))
            xb = int(math.floor((ar.x1 - r[2]) / GRID_MM + EPS))
            ya = int(math.ceil((ar.y0 - r[1]) / GRID_MM - EPS))
            yb = int(math.floor((ar.y1 - r[3]) / GRID_MM + EPS))
            for gy in range(ya, yb + 1):
                for gx in range(xa, xb + 1):
                    if legal(state, i, gx * GRID_MM, gy * GRID_MM, rot, why):
                        state[i] = (gx * GRID_MM, gy * GRID_MM, rot)
                        done = True
                        break
                if done:
                    break
            if done:
                break
        if not done:
            if why:                                 # it would fit but for a keep-apart: name the rule
                raise NoFit(free[i].id, "keep-apart " + max(sorted(why), key=why.get))
            raise NoFit(free[i].id)

    def centre(state, i, fixed_c):
        if i is None:
            return fixed_c
        p = placed(state, i)
        return ((p[0] + p[2]) / 2, (p[1] + p[3]) / 2)

    def cost(state):
        total = 0.0
        for ia, ca, ib, cb, n in pairs:
            a, b = centre(state, ia, ca), centre(state, ib, cb)
            total += n * math.hypot(a[0] - b[0], a[1] - b[1])
        for ia, ida, ib, idb, m in rules:
            ra = placed(state, ia) if ia is not None else pinned_rect[ida]
            rb = placed(state, ib) if ib is not None else pinned_rect[idb]
            gap = rect_gap(ra, rb)
            if gap < m:
                total += APART_WEIGHT * (m - gap)
        for ia, ca, ib, cb in inv_pairs:
            if centre(state, ia, ca)[0] > centre(state, ib, cb)[0] + EPS:
                total += INVERSION_WEIGHT
        return total

    rng = random.Random(seed)
    cur = cost(state)
    best, best_cost = list(state), cur
    temp = max(T0_FRACTION * cur, 1e-3)
    sizes = [(round(b.rect.width, 6), round(b.rect.height, 6)) for b in free]
    n = len(free)
    for _ in range(STEPS):
        if best_cost <= 0.0:
            break
        kind = rng.random()
        cand = list(state)
        if kind < 0.6:
            i = rng.randrange(n)
            x, y, rot = state[i]
            dx = round(rng.uniform(-MAX_SHIFT_MM, MAX_SHIFT_MM) / GRID_MM) * GRID_MM
            dy = round(rng.uniform(-MAX_SHIFT_MM, MAX_SHIFT_MM) / GRID_MM) * GRID_MM
            if dx == 0 and dy == 0:
                temp *= COOLING
                continue
            if not legal(state, i, x + dx, y + dy, rot):
                temp *= COOLING
                continue
            cand[i] = (x + dx, y + dy, rot)
        elif kind < 0.8:
            i = rng.randrange(n)
            x, y, rot = state[i]
            nrot = rng.choice([r for r in ROTATIONS if r != rot])
            if not legal(state, i, x, y, nrot):
                temp *= COOLING
                continue
            cand[i] = (x, y, nrot)
        else:
            i, j = rng.randrange(n), rng.randrange(n)
            if i == j or sizes[i] != sizes[j]:
                temp *= COOLING
                continue
            cand[i], cand[j] = state[j], state[i]
            xi, yi, ri = cand[i]
            xj, yj, rj = cand[j]
            cand[i] = None
            ok = legal(cand, j, xj, yj, rj)
            cand[i] = (xi, yi, ri)
            if not ok or not legal(cand, i, xi, yi, ri):
                temp *= COOLING
                continue
        c = cost(cand)
        d = c - cur
        if d <= 0 or rng.random() < math.exp(-d / temp):
            state, cur = cand, c
            if cur < best_cost - 1e-12:
                best, best_cost = list(state), cur
        temp *= COOLING
    return {free[i].id: (float(best[i][0]), float(best[i][1]), float(best[i][2])) for i in range(n)}
