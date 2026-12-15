"""pcb-place CLI: place all parts of a KiCad board from scratch, grouped by function block.

Usage: place.py <board> --constraints c.yaml --work DIR [--seed 1] [--lock "J1,J2,..."]
Works on a scratch copy: DIR/proj/<name>.kicad_pcb (placed), DIR/placement.md, DIR/top.png, DIR/bottom.png,
DIR/source.json (the project board's path and its sha256 taken before the copy, for apply_candidate).
The project board is never written. Exit 0 placed and gate passed, 1 placement gate failed (outputs still written;
an unmet keep-near lands here), 2 error or stale constraints, 3 no locked footprint, 4 a block does not fit (no room
on the board, or no room for a part inside its block)."""
import sys

sys.dont_write_bytecode = True
import argparse  # noqa: E402
import itertools  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
from dataclasses import replace  # noqa: E402
from pathlib import Path  # noqa: E402

_HERE = Path(__file__).resolve().parent
_SKILLS = _HERE.parents[1]
for _p in (_SKILLS / "_pcbkit", _SKILLS / "layout-gate" / "scripts", _HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import pcbnew as pn  # noqa: E402

import gate  # noqa: E402
import gatectx  # noqa: E402
import geom  # noqa: E402
import inter  # noqa: E402
import intra  # noqa: E402
import locks  # noqa: E402
import render_blocks  # noqa: E402
import strip  # noqa: E402
from checks import loops as gate_loops  # noqa: E402
from checks import proximity  # noqa: E402
from pcbkit import constraints as cons  # noqa: E402
from pcbkit import safewrite  # noqa: E402

RAIL_WEIGHT = 2
FALLBACK_EDGE_CLEARANCE_MM = 0.5
KEEP_APART_BLOCK_SLACK_MM = 2 * intra.MARGIN_MM    # block rectangles carry a 1 mm margin on every side


class Exit(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _mm(v):
    return pn.ToMM(v)


def _vec(x, y):
    return pn.VECTOR2I(int(round(pn.FromMM(x))), int(round(pn.FromMM(y))))


def _pose(fp):
    p = fp.GetPosition()
    return (_mm(p.x), _mm(p.y), fp.GetOrientationDegrees())


def _rot_point(x, y, rot):
    """Turn (x, y) by `rot` degrees (multiple of 90), KiCad convention (counter-clockwise on screen, y down)."""
    rot = int(round(rot)) % 360
    return {0: (x, y), 90: (y, -x), 180: (-x, -y), 270: (-y, x)}[rot]


def _rect_poly(r):
    ps = pn.SHAPE_POLY_SET()
    ol = pn.SHAPE_LINE_CHAIN()
    for x, y in ((r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)):
        ol.Append(_vec(x, y))
    ol.SetClosed(True)
    ps.AddOutline(ol)
    return ps


def _is_gnd(net):
    return "GND" in net.upper()


def _tagged_courtyard(fp):
    return (geom.courtyard(fp), geom.fp_sides(fp))


def keepout_obstacles(board, fixed_fps=()):
    """Rule areas that forbid footprints, pads or tracks on an outer copper layer: (outline, sides) obstacles.
    Board-level rule areas and those inside the footprints that stay where they are (`fixed_fps`, e.g. a radio
    module's RF keepout, which reaches beyond its courtyard): a pad placed there could never be reached by a track."""
    out = []
    for z in list(board.Zones()) + [z for f in fixed_fps for z in f.Zones()]:
        if not z.GetIsRuleArea():
            continue
        if not (z.GetDoNotAllowFootprints() or z.GetDoNotAllowPads() or z.GetDoNotAllowTracks()):
            continue
        layers = z.GetLayerSet()
        sides = frozenset(s for s, lay in (("F", pn.F_Cu), ("B", pn.B_Cu)) if layers.Contains(lay))
        if sides:
            out.append((pn.SHAPE_POLY_SET(z.Outline()), sides))
    return out


def block_nets(c, fps, block_of):
    """Weighted connection counts between blocks: {(a, b): n}, a < b.
    Every net shared by two blocks (pads of their members) counts 1, x2 for the nets named in the constraints'
    `nets` (power rails). Ground nets count as rails but only once per block pair in total, so GND does not
    dominate the arrangement."""
    per_net = {}
    for ref, bid in block_of.items():
        for pad in fps[ref].Pads():
            if pad.GetNetname():
                per_net.setdefault(pad.GetNetname(), set()).add(bid)
    rails = {n.net for n in c.nets}
    out, gnd_done = {}, set()
    for net, bids in sorted(per_net.items()):
        for a, b in itertools.combinations(sorted(bids), 2):
            if _is_gnd(net):
                if (a, b) in gnd_done:
                    continue
                gnd_done.add((a, b))
                w = RAIL_WEIGHT
            else:
                w = RAIL_WEIGHT if net in rails else 1
            out[(a, b)] = out.get((a, b), 0) + w
    return out


def edge_clearance_mm(board, board_path):
    """Copper-to-edge clearance: project rule, else the board's design settings, else 0.5 mm."""
    pro = Path(board_path).with_suffix(".kicad_pro")
    if pro.is_file():
        try:
            v = json.loads(pro.read_text(encoding="utf-8"))["board"]["design_settings"]["rules"]["min_copper_edge_clearance"]
            if v and float(v) > 0:
                return float(v)
        except (KeyError, ValueError, TypeError):
            pass
    v = _mm(board.GetDesignSettings().m_CopperEdgeClearance)
    return v if v > 0 else FALLBACK_EDGE_CLEARANCE_MM


def board_area(board, board_path):
    area = pn.SHAPE_POLY_SET()
    if not board.GetBoardPolygonOutlines(area, True) or area.OutlineCount() == 0:
        raise Exit(2, "the board has no closed outline on Edge.Cuts")
    area.Deflate(pn.FromMM(edge_clearance_mm(board, board_path)), pn.CORNER_STRATEGY_CHAMFER_ALL_CORNERS,
                 pn.FromMM(0.01))
    if area.OutlineCount() == 0:
        raise Exit(4, "the board is too small: nothing is left inside the copper-to-edge clearance")
    return area


def _save(board, path):
    pro = Path(path).with_suffix(".kicad_pro")
    keep = pro.read_bytes() if pro.exists() else None       # SaveBoard rewrites the project file
    try:
        pn.SaveBoard(str(path), board)
    finally:
        if keep is not None:
            pro.write_bytes(keep)


class Plan:
    """Per-block bookkeeping between the placement stages."""

    def __init__(self, blk, eff, pinned):
        self.blk, self.eff, self.pinned = blk, eff, pinned
        self.poses = {}          # pinned: board poses; unpinned: block-local poses (anchor at the origin)
        self.geom = None


def _pieces(name, plans, fps):
    """A keep-apart side as [(owner, [Rect])]: owner is the id of the unpinned block whose parts it covers (rects
    relative to the block origin, from the in-block poses) or None (pinned block or a part that stays: board
    coordinates). A ref is its courtyard rectangle; 'net:<name>' is a square round each of the net's pads, wide
    enough to hold the pad at any rotation."""
    where = {}
    for pl in plans:
        for ref, pose in pl.poses.items():
            where[ref] = (None if pl.pinned else pl.blk.id, pose)

    def pose_of(ref):
        if ref in where:
            return where[ref]
        f = fps[ref]
        return None, (pn.ToMM(f.GetPosition().x), pn.ToMM(f.GetPosition().y), f.GetOrientationDegrees())

    out = {}
    if name.startswith("net:"):
        net = name[4:]
        for ref, f in fps.items():
            if not any(p.GetNetname() == net for p in f.Pads()):
                continue
            owner, (x, y, rot) = pose_of(ref)
            for num, n, px, py in geom.local_model(f, rot)[1]:
                if n != net:
                    continue
                s = f.FindPadByNumber(num).GetSize()
                h = math.hypot(pn.ToMM(s.x), pn.ToMM(s.y)) / 2
                out.setdefault(owner, []).append(geom.Rect(x + px - h, y + py - h, x + px + h, y + py + h))
    elif name in fps:
        owner, (x, y, rot) = pose_of(name)
        r = geom.local_model(fps[name], rot)[0].moved(x, y) if name in where else geom.courtyard_rect(fps[name])
        out[owner] = [r]
    return list(out.items())


def hard_apart(c, plans, fps):
    """The keep-apart rules between parts of different blocks as inter.HardApart (ruling R26: a hard limit, not a
    cost). Pieces of one rule inside the same block stay the in-block placer's concern; two fixed pieces are left to
    the gate."""
    out = []
    for k in c.keep_apart:
        for oa, ra in _pieces(k.a, plans, fps):
            for ob, rb in _pieces(k.b, plans, fps):
                if (oa is None and ob is None) or oa == ob:
                    continue
                out.append(inter.HardApart(oa, ra, ob, rb, float(k.min_mm), "%s ~ %s" % (k.a, k.b)))
    return out


def arrange(board, c, scratch, seed):
    """Run intra and inter placement on the in-memory `board`. Returns (final poses {ref: (x, y, rot)}, plans, block_of,
    ids of the keep-near rules enforced by intra, unmet keep-near [(ref, to_ref, pad, d, max)])."""
    seen = {}
    for blk in c.blocks:
        for r in dict.fromkeys([blk.anchor] + list(blk.members)):
            if r in seen:
                raise ValueError("part %s is listed in two blocks (%s and %s)" % (r, seen[r], blk.id))
            seen[r] = blk.id
    fps = {f.GetReference(): f for f in board.GetFootprints()}
    block_of = {}
    for blk in c.blocks:
        for r in [blk.anchor] + list(blk.members):
            block_of.setdefault(r, blk.id)

    plans = []
    for blk in c.blocks:
        free = [m for m in dict.fromkeys(blk.members) if m != blk.anchor and not fps[m].IsLocked()]
        plans.append(Plan(blk, replace(blk, members=[blk.anchor] + free), fps[blk.anchor].IsLocked()))

    # parts this run does not place (locked, or in no block) stay where they are: obstacles for everything else, on
    # the side(s) they occupy (THT parts on both); rule-area keepouts too
    locked_fps = [f for f in board.GetFootprints() if f.IsLocked() or f.GetReference() not in block_of]
    # the rule areas of parts that stay (a locked radio module's RF keepout) bind every placed part, its own block too
    keepouts = keepout_obstacles(board, locked_fps)
    area = board_area(board, scratch)
    enforced = set()                       # id() of the keep-near rules handed to intra
    unmet = []
    placed_rects = []                    # (courtyard, sides) of already placed members of pinned blocks
    for pl in sorted(plans, key=lambda p: not p.pinned):
        blk, eff = pl.blk, pl.eff
        members = set(eff.members)
        loops = [lp for lp in c.loops if lp.block == blk.id]
        sides = frozenset().union(*(geom.fp_sides(fps[r]) for r in members))
        try:
            if pl.pinned:
                # target in the block or locked (ruling R10); a locked non-anchor member is an obstacle and a target (R11)
                near = [k for k in c.keep_near if k.ref in members and (k.to_ref in members or fps[k.to_ref].IsLocked())]
                enforced.update(id(k) for k in near)
                obstacles = [_tagged_courtyard(f) for f in locked_fps if f.GetReference() not in members]
                obstacles += [(_rect_poly(r), s) for r, s in placed_rects] + keepouts
                pl.poses = intra.place_block(board, eff, loops, near, _pose(fps[blk.anchor]), obstacles, area)
                for ref, (x, y, rot) in pl.poses.items():
                    placed_rects.append((geom.local_model(fps[ref], rot)[0].moved(x, y), geom.fp_sides(fps[ref])))
                pl.geom = inter.BlockGeom(blk.id, intra.block_outline(board, pl.poses), True, (0.0, 0.0, 0.0), sides)
            else:
                # the block-local frame cannot honour a keep-near target outside the block, those are checked by the gate
                near = [k for k in c.keep_near if k.ref in members and k.to_ref in members]
                enforced.update(id(k) for k in near)
                pl.poses = intra.place_block(board, eff, loops, near, None, [])
                pl.geom = inter.BlockGeom(blk.id, intra.block_outline(board, pl.poses), False, (0.0, 0.0, 0.0), sides)
        except intra.PlacementError as e:
            raise Exit(4, "block %s cannot be placed: %s" % (e.block or blk.id, e))
        unmet += pl.poses.unmet

    ids = {pl.blk.id for pl in plans}
    apart = []
    for k in c.keep_apart:
        a, b = block_of.get(k.a), block_of.get(k.b)
        if a and b and a != b and a in ids and b in ids:
            apart.append(cons.KeepApart(a, b, max(0.0, k.min_mm - KEEP_APART_BLOCK_SLACK_MM), k.source))
    pinned_anchors = {pl.blk.anchor for pl in plans if pl.pinned}
    obstacles = [_tagged_courtyard(f) for f in locked_fps if f.GetReference() not in pinned_anchors] + keepouts
    hard = hard_apart(c, plans, fps)
    try:
        block_poses = inter.place_blocks([pl.geom for pl in plans], list(c.flow), area, obstacles,
                                         apart, block_nets(c, fps, block_of), seed, hard)
    except inter.NoFit as e:
        if len(e.args) > 1:
            raise Exit(4, "block %s has no legal place on the board: %s cannot be met (move or unlock the part it "
                          "keeps away from, enlarge the board or loosen the rule)" % (e.args[0], e.args[1]))
        raise Exit(4, "block %s does not fit on the board (no room inside the outline for its rectangle)" % e.args[0])

    final = {}
    for pl in plans:
        if pl.pinned:
            final.update(pl.poses)
            continue
        bx, by, brot = block_poses[pl.blk.id]
        for ref, (x, y, rot) in pl.poses.items():
            rx, ry = _rot_point(x, y, brot)
            final[ref] = (bx + rx, by + ry, rot + brot)
    return final, plans, block_of, enforced, unmet


def apply_poses(board, final):
    for f in board.GetFootprints():
        ref = f.GetReference()
        if ref in final and not f.IsLocked():
            x, y, rot = final[ref]
            f.SetPosition(_vec(x, y))
            f.SetOrientationDegrees(rot)


def apply_sides(board, c):
    """Flip members of blocks whose `side` differs from their current side (locked parts never move).
    The footprint list is read once, before any flip, so no live GetFootprints() iteration runs across flips. (The
    untyped SwigPyObjects first seen here on laemp came from strip.strip_copper's old BOARD.Remove, not from Flip.)"""
    by_ref = {f.GetReference(): f for f in list(board.GetFootprints())}
    for blk in c.blocks:
        if blk.side not in ("F", "B"):
            continue
        for ref in sorted(set(blk.members) | {blk.anchor}):
            f = by_ref.get(ref)
            if f is not None and not f.IsLocked() and f.IsFlipped() != (blk.side == "B"):
                f.Flip(f.GetPosition(), pn.FLIP_DIRECTION_TOP_BOTTOM)


def _mst_len(pts):
    if len(pts) < 2:
        return 0.0
    seen, best, total = {0}, {i: math.hypot(pts[i][0] - pts[0][0], pts[i][1] - pts[0][1]) for i in range(1, len(pts))}, 0.0
    while best:
        i = min(best, key=best.get)
        total += best.pop(i)
        seen.add(i)
        for j in best:
            best[j] = min(best[j], math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1]))
    return total


def report_md(board_name, cfile, scratch, c, results, block_of, enforced, moved, locked, unassigned, seed,
              source=None, unmet=(), widened=None, sw_long=()):
    g = gatectx.GateCtx(scratch)
    L = ["# Placement report", "", "- Board: `%s`" % board_name, "- Constraints: `%s`" % cfile,
         "- Seed: %d" % seed,
         "- Parts: %d moved, %d locked (not moved), %d not in any block (left where they were)"
         % (moved, locked, unassigned)]
    if source:
        L.append("- Source board: `%s`, sha256 `%s` (taken before the scratch copy; pass it to apply_candidate)"
                 % (source["board"], source["sha256"]))
    L.append("")
    if unmet:
        L += ["## Keep-near unmet", ""]
        L += ["- keep-near unmet: %s → %s.%s %.2f mm > %g mm" % u for u in unmet]
        L.append("")
    if sw_long:
        L += ["## Switching node over its limit", "",
              "The best pose found leaves the switching node (spanning tree of its pad centres) over max_sw_len_mm:", ""]
        L += ["- switching node over limit: %s (%s) %.2f mm > %g mm" % s for s in sw_long]
        L.append("")
    if widened:
        L += ["## Placed beyond the %g mm search" % intra.SEARCH_MM, "",
              "Nothing fitted within %g mm of where these parts belong; they were placed in a wider search ring:"
              % intra.SEARCH_MM, ""]
        L += ["- %s: %g mm" % (ref, r) for ref, r in sorted(widened.items())]
        L.append("")
    L += ["## Placement gate", "", "| check | value | limit | pass |", "|---|---|---|---|"]
    for r in results:
        L.append("| %s | %s | %s | %s |" % (r.name, gate._fmt(r.value), gate._fmt(r.limit), "yes" if r.passed else "NO"))
    L.append("")
    for r in results:
        if not r.passed:
            L += ["Failing %s (%d):" % (r.name, len(r.offenders))]
            for o in r.offenders[:10]:
                at = " at (%.2f, %.2f) mm" % (o.x, o.y) if o.x is not None and o.y is not None else ""
                L.append("- %s%s: %s" % (o.what, at, o.detail))
            L.append("")

    L += ["## Switching loops (pad-centre polygon; switching node: spanning tree of its pad centres)", "",
          "| loop | block | area mm2 | limit mm2 | sw node mm | limit mm | ok |", "|---|---|---|---|---|---|---|"]
    for lp in c.loops:
        poly = gate_loops.loop_polygon(g, lp, routed=False)
        sw = gate_loops.sw_node_pad_length(g, lp.sw_net) if lp.sw_net else None
        sw_ok = sw is None or sw <= lp.max_sw_len_mm + 1e-9
        sw_s, sw_lim = ("%.2f" % sw, "%g" % lp.max_sw_len_mm) if sw is not None else ("-", "-")
        if len(poly) < 3:
            L.append("| %s | %s | - | %g | %s | %s | not checked (<3 pads) |"
                     % (lp.id, lp.block, lp.max_area_mm2, sw_s, sw_lim))
            continue
        a = gate_loops.polygon_area(poly)
        L.append("| %s | %s | %.2f | %g | %s | %s | %s |" % (lp.id, lp.block, a, lp.max_area_mm2, sw_s, sw_lim,
                                                             "yes" if a <= lp.max_area_mm2 and sw_ok else "NO"))
    if not c.loops:
        L.append("| (none) | | | | | | |")
    L.append("")

    L += ["## Keep-near (pad centre to pad centre)", "", "| part | target | distance mm | max mm | ok | note |",
          "|---|---|---|---|---|---|"]
    for k in c.keep_near:
        fp = next((f for f in g.rc.fps if f.GetReference() == k.ref), None)
        try:                                     # as the gate: nearest pad of a to_pads set, from the part's pads on
            ts = [g.pad(k.to_ref, n) for n in k.target_pads()]                  # the target pad's net
            d = min(math.hypot(_mm(p.GetPosition().x - t.GetPosition().x), _mm(p.GetPosition().y - t.GetPosition().y))
                    for t in ts for p in proximity.keep_near_pads(list(fp.Pads()), t.GetNetname()))
        except (KeyError, ValueError, AttributeError):
            L.append("| %s | %s | - | %g | NO | target or pads missing |" % (k.ref, k.target_label(), k.max_mm))
            continue
        if id(k) in enforced:
            note = ""
        elif k.ref not in block_of and k.to_ref not in block_of:
            note = "neither part is in a block, checked by gate"
        elif block_of.get(k.ref) != block_of.get(k.to_ref):
            note = "cross-block, checked by gate"
        else:
            note = "not enforced by the placer (target locked), checked by gate"
        L.append("| %s | %s | %.2f | %g | %s | %s |" % (k.ref, k.target_label(), d, k.max_mm,
                                                        "yes" if d <= k.max_mm else "NO", note))
    if not c.keep_near:
        L.append("| (none) | | | | | |")
    L.append("")

    L += ["## Keep-apart (edge to edge)", "", "| a | b | distance mm | min mm | ok |", "|---|---|---|---|---|"]
    for k in c.keep_apart:
        sa, sb = proximity._side(g, k.a), proximity._side(g, k.b)
        if sa is None or sb is None:
            L.append("| %s | %s | - | %g | not measurable |" % (k.a, k.b, k.min_mm))
            continue
        d = min(proximity._shape_dist(s1, s2) for s1 in sa[0] for s2 in sb[0])
        L.append("| %s | %s | %.2f | %g | %s |" % (k.a, k.b, d, k.min_mm, "yes" if d >= k.min_mm else "NO"))
    if not c.keep_apart:
        L.append("| (none) | | | | |")
    L.append("")

    total, unrouted = 0.0, 0
    for net in sorted(g.nets()):
        pads = g.pads_of_net(net)
        if len(pads) >= 2:
            total += _mst_len([(_mm(p.GetPosition().x), _mm(p.GetPosition().y)) for p in pads])
            unrouted += 1
    L += ["## Connection length", "",
          "Total minimum spanning tree length of pad centres, %d nets: %.1f mm." % (unrouted, total), ""]
    L += ["## TBD currents", ""] + (["- %s" % n for n in c.tbd] or ["- none"]) + [""]
    return "\n".join(L)


def run(board, cfile, work, seed=1, lock_refs=None):
    board, work = Path(board), Path(work)
    if not board.is_file():
        raise Exit(2, "board not found: %s" % board)
    c = cons.load_constraints(cfile)
    source = {"board": str(board.resolve()), "sha256": safewrite.file_hash(board)}     # before anything is copied
    scratch = safewrite.scratch_copy(board, work)
    probe = pn.LoadBoard(str(scratch))
    errs = cons.validate(c, {f.GetReference() for f in probe.GetFootprints()},
                         {n.GetNetname() for n in probe.GetNetInfo().NetsByNetcode().values() if n.GetNetname()},
                         cons.pad_table(probe.GetFootprints()))
    if errs:
        raise gate.StaleConstraints(errs)
    (work / "source.json").write_text(json.dumps(source, indent=2), encoding="utf-8")
    if lock_refs:
        locks.apply_locks(scratch, lock_refs)
    b = pn.LoadBoard(str(scratch))
    if not locks.locked_refs(b):
        prop = locks.propose_locks(b, c)
        raise Exit(3, "no footprint is locked, so nothing anchors the placement.\n"
                      "Proposed locks: %s\nRe-run with --lock \"%s\" (or lock parts in KiCad) after the user agrees."
                      % (", ".join(prop) or "(none found: choose the parts whose position is fixed)", ",".join(prop)))

    before = {f.GetReference(): _pose(f) for f in b.GetFootprints()}
    strip.strip_copper(b)
    apply_sides(b, c)
    final, plans, block_of, enforced, unmet = arrange(b, c, scratch, seed)
    widened = {r: rad for pl in plans for r, rad in pl.poses.widened.items()}
    sw_long = [s for pl in plans for s in pl.poses.sw_long]
    apply_poses(b, final)
    _save(b, scratch)

    results = gate.run_gate(scratch, c, [], "placement")
    after = {f.GetReference(): (_pose(f), f.IsLocked()) for f in pn.LoadBoard(str(scratch)).GetFootprints()}
    moved = sum(1 for r, (p, lk) in after.items() if not lk and any(abs(a - b_) > 1e-4 for a, b_ in zip(p, before[r])))
    locked = sum(1 for _p, lk in after.values() if lk)
    unassigned = sum(1 for r in after if r not in block_of)
    (work / "placement.md").write_text(report_md(board.name, cfile, scratch, c, results, block_of, enforced, moved,
                                                 locked, unassigned, seed, source, unmet, widened, sw_long),
                                       encoding="utf-8")
    for u in unmet:
        print("keep-near unmet: %s -> %s.%s %.2f mm > %g mm" % u)
    for s in sw_long:
        print("switching node over limit: %s (%s) %.2f mm > %g mm" % s)
    for ref, rad in sorted(widened.items()):
        print("placed beyond %g mm: %s (search radius %g mm)" % (intra.SEARCH_MM, ref, rad))
    render_blocks.render(scratch, c, work / "top.png", "top")
    render_blocks.render(scratch, c, work / "bottom.png", "bottom")
    failed = [r for r in results if not r.passed]
    for r in results:
        print("%-12s %-4s value=%s limit=%s" % (r.name, "ok" if r.passed else "FAIL", gate._fmt(r.value), gate._fmt(r.limit)))
    print("placed %d parts (%d locked); report: %s" % (moved, locked, work / "placement.md"))
    return 1 if failed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("board")
    ap.add_argument("--constraints", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--lock", default="", help="comma separated refs to lock on the scratch copy before placing")
    a = ap.parse_args(argv)
    refs = [r.strip() for r in a.lock.split(",") if r.strip()]
    try:
        return run(a.board, a.constraints, a.work, a.seed, refs)
    except Exit as e:
        print(str(e), file=sys.stderr)
        return e.code
    except gate.StaleConstraints as e:
        print("constraints do not match the board (stale or invalid):", file=sys.stderr)
        for m in e.errors:
            print("  " + m, file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001
        print("place error: %s" % e, file=sys.stderr)
        return 2


NOISE = re.compile(r"memory leak|image handler")


def main_filtered(argv=None):
    """main() with KiCad's native noise lines removed from stdout/stderr (they are written below Python's streams,
    so the file descriptors are captured and replayed through a filter)."""
    import tempfile
    sys.stdout.flush()
    sys.stderr.flush()
    saved = {fd: os.dup(fd) for fd in (1, 2)}
    tmp = {fd: tempfile.TemporaryFile() for fd in (1, 2)}
    try:
        for fd, f in tmp.items():
            os.dup2(f.fileno(), fd)
        return main(argv)
    finally:                    # runs on every path (SystemExit from argparse, KeyboardInterrupt, tracebacks)
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:  # noqa: BLE001
            pass
        for fd, orig in saved.items():
            os.dup2(orig, fd)
            os.close(orig)
        for fd, f in tmp.items():
            f.seek(0)
            text = f.read().decode("utf-8", "replace")
            f.close()
            out = "".join(ln for ln in text.splitlines(True) if not NOISE.search(ln))
            stream = sys.stdout if fd == 1 else sys.stderr
            stream.write(out)
            stream.flush()


if __name__ == "__main__":
    sys.exit(main_filtered())
