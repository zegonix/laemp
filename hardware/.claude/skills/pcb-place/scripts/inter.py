"""Inter-block arrangement: simulated annealing of block rectangles inside the board area.

State: (x, y, rotation) per unpinned block, x/y on a 0.5 mm grid, rotation 0/90/180/270. Pinned blocks (locked anchor)
and obstacles are fixed rectangles. Everything in the inner loop is plain tuple arithmetic on rectangles."""
import math
import random
import sys

sys.dont_write_bytecode = True

from dataclasses import dataclass  # noqa: E402

import numpy as np  # noqa: E402
import pcbnew as pn  # noqa: E402

import geom  # noqa: E402

GRID_MM = 0.5
STEPS = 20000
COOLING = 0.995
T0_FRACTION = 0.10
MAX_SHIFT_MM = 5.0
APART_WEIGHT = 50.0
INVERSION_WEIGHT = 2.0
ROTATIONS = (0, 90, 180, 270)
MASK_GRID_MM = 0.5
EPS = 1e-6


class NoFit(Exception):
    """A block has no legal place. args[0] is the block id."""


@dataclass
class BlockGeom:
    """`rect` is the block outline relative to its origin (the anchor) for an unpinned block, and in board
    coordinates for a pinned one (then `pose` is only informational)."""
    id: str
    rect: geom.Rect
    pinned: bool = False
    pose: tuple = (0.0, 0.0, 0.0)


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


class _Area:
    """Containment test of a rectangle in a SHAPE_POLY_SET: bounding-box compare for a plain rectangle, else a
    summed-area table of cells whose centre is outside the polygon (the fit test is off by up to one cell at the outline)."""

    def __init__(self, poly):
        if poly.OutlineCount() == 0:
            raise ValueError("board area has no outline")
        bb = poly.BBox()
        self.x0, self.y0 = pn.ToMM(bb.GetLeft()), pn.ToMM(bb.GetTop())
        self.x1, self.y1 = pn.ToMM(bb.GetRight()), pn.ToMM(bb.GetBottom())
        poly_area = pn.ToMM(pn.ToMM(poly.Area()))
        self.simple = (poly.OutlineCount() == 1 and poly.HoleCount(0) == 0
                       and abs(poly_area - (self.x1 - self.x0) * (self.y1 - self.y0)) < 1e-3)
        if not self.simple:
            g = MASK_GRID_MM
            self.nx = max(1, int(math.ceil((self.x1 - self.x0) / g)))
            self.ny = max(1, int(math.ceil((self.y1 - self.y0) / g)))
            bad = np.zeros((self.ny + 1, self.nx + 1), dtype=np.int32)
            cells = np.zeros((self.ny, self.nx), dtype=np.int32)
            for j in range(self.ny):
                for i in range(self.nx):
                    p = pn.VECTOR2I(int(pn.FromMM(self.x0 + (i + 0.5) * g)), int(pn.FromMM(self.y0 + (j + 0.5) * g)))
                    cells[j, i] = 0 if poly.Contains(p) else 1
            bad[1:, 1:] = cells.cumsum(0).cumsum(1)
            self.bad = bad.tolist()

    def inside(self, r):
        if r[0] < self.x0 - EPS or r[1] < self.y0 - EPS or r[2] > self.x1 + EPS or r[3] > self.y1 + EPS:
            return False
        if self.simple:
            return True
        g = MASK_GRID_MM
        i0 = max(0, int(math.floor((r[0] - self.x0) / g + EPS)))
        j0 = max(0, int(math.floor((r[1] - self.y0) / g + EPS)))
        i1 = min(self.nx, int(math.ceil((r[2] - self.x0) / g - EPS)))
        j1 = min(self.ny, int(math.ceil((r[3] - self.y0) / g - EPS)))
        if i1 <= i0 or j1 <= j0:
            return True
        b = self.bad
        return b[j1][i1] - b[j0][i1] - b[j1][i0] + b[j0][i0] == 0


def _tup(r):
    return (r.x0, r.y0, r.x1, r.y1)


def place_blocks(blocks, flow, area, obstacles, apart, nets, seed=1):
    """Arrange the unpinned blocks. `nets[(a, b)]` is the (already weighted) connection count between blocks a and b
    (either key order); `apart` rules name block ids and need `min_mm` edge-to-edge between the block rectangles.
    Returns {block id: (x, y, rotation)} for the unpinned blocks. Raises NoFit(block id) when a block has no legal
    place. Deterministic for a given seed."""
    ar = _Area(area)
    fixed = [r for o in obstacles for r in (_tup(x) for x in geom.outline_rects(o))]
    fixed += [_tup(b.rect) for b in blocks if b.pinned]
    free = [b for b in blocks if not b.pinned]
    if not free:
        return {}
    idx = {b.id: i for i, b in enumerate(free)}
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

    def legal(state, i, x, y, rot):
        r = rr[i][rot]
        t = (r[0] + x, r[1] + y, r[2] + x, r[3] + y)
        if not ar.inside(t):
            return False
        for f in fixed:
            if _ov(t, f):
                return False
        for j, s in enumerate(state):
            if j != i and s is not None and _ov(t, placed(state, j)):
                return False
        return True

    # initial state: largest block first, first fit scanning rows on the 0.5 mm grid
    order = sorted(range(len(free)), key=lambda i: (-free[i].rect.width * free[i].rect.height, i))
    state = [None] * len(free)
    for i in order:
        done = False
        for rot in (0, 90):
            r = rr[i][rot]
            xa = int(math.ceil((ar.x0 - r[0]) / GRID_MM - EPS))
            xb = int(math.floor((ar.x1 - r[2]) / GRID_MM + EPS))
            ya = int(math.ceil((ar.y0 - r[1]) / GRID_MM - EPS))
            yb = int(math.floor((ar.y1 - r[3]) / GRID_MM + EPS))
            for gy in range(ya, yb + 1):
                for gx in range(xa, xb + 1):
                    if legal(state, i, gx * GRID_MM, gy * GRID_MM, rot):
                        state[i] = (gx * GRID_MM, gy * GRID_MM, rot)
                        done = True
                        break
                if done:
                    break
            if done:
                break
        if not done:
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
