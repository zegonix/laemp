"""Agent-made copper pours.

make_pours(board, c) creates one zone per (PourRule, layer) named "pcb-route:<net>:<layer>" ("...:plane" appended for a
whole-board rule; re-running replaces zones with these names), fills them and widens a rule's corridors up to MAX_WIDEN times when the gate's neck check fails.
Problems that do not stop the run (a rule layer the board lacks, a net the board lacks, an empty outline, a neck that
stays too narrow) are appended to the module-level list `notes`, which is cleared at the start of every make_pours
call; callers (the orchestrator) report it. No layer name is hard-coded: layers come from the rules and the board.
"""
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

import gatectx  # noqa: E402
import pcbnew as pn  # noqa: E402
import rc_common  # noqa: E402
from checks import pours as gate_pours  # noqa: E402

notes = []

HULL_MARGIN_MM = 1.0          # courtyard inflation of a fed block
MIN_CORRIDOR_MM = 2.0
MAX_WIDEN = 3                 # neck-retry rounds, 1 mm of extra corridor width each
FALLBACK_EDGE_MM = 0.5
NAME_PREFIX = "pcb-route"


widenings = {}                # zone name -> corridor widenings the last make_pours needed (0 = first fill passed)


def zone_name(net, layer_name, plane=False):
    """Zone name; a whole-board rule (no feeds_blocks) gets ':plane' so it never shares a name with a block pour."""
    return "%s:%s:%s%s" % (NAME_PREFIX, net, layer_name, ":plane" if plane else "")


def _nm(mm):
    return int(round(pn.FromMM(mm)))


# ---- project rules (net classes come from the .kicad_pro: LoadBoard under -I applies none) -----------------------
FALLBACK_MIN_TRACK_MM = 0.2


def min_track_width(board, board_path):
    """The board's minimum track width: the .kicad_pro design rule, else the board's design settings, else 0.2 mm."""
    pro = Path(board_path).with_suffix(".kicad_pro")
    if pro.is_file():
        try:
            v = json.loads(pro.read_text(encoding="utf-8"))["board"]["design_settings"]["rules"]["min_track_width"]
            if v and float(v) > 0:
                return float(v)
        except (KeyError, ValueError, TypeError):
            pass
    v = pn.ToMM(board.GetDesignSettings().m_TrackMinWidth)
    return v if v > 0 else FALLBACK_MIN_TRACK_MM


class Rules:
    def __init__(self, board):
        name = board.GetFileName() or "unsaved.kicad_pcb"
        self.classes, edge = rc_common.load_rules(name)
        self.edge_mm = edge if edge and edge > 0 else FALLBACK_EDGE_MM
        self.min_track_mm = min_track_width(board, name)
        self._g = gatectx.GateCtx.from_board(board, name)

    def cls(self, net):
        return self.classes.get(self._g.netclass_of(net), self.classes["Default"])

    def clearance(self, net):
        return float(self.cls(net).get("clearance") or 0.2)

    def track_width(self, net):
        return float(self.cls(net).get("track_width") or 0.2)

    def via(self, net):
        c = self.cls(net)
        return float(c.get("via_diameter") or 0.6), float(c.get("via_drill") or 0.3)


# ---- geometry ----------------------------------------------------------------------------------------------------
def board_area(board, edge_mm):
    """Edge.Cuts interior deflated by the copper-to-edge clearance (empty set when there is no closed outline)."""
    area = pn.SHAPE_POLY_SET()
    if not board.GetBoardPolygonOutlines(area, True) or area.OutlineCount() == 0:
        return pn.SHAPE_POLY_SET()
    area.Deflate(_nm(edge_mm), pn.CORNER_STRATEGY_CHAMFER_ALL_CORNERS, _nm(0.01))
    return area


def _rect_poly(pts):
    ch = pn.SHAPE_LINE_CHAIN()
    for x, y in pts:
        ch.Append(rc_common.V(x, y))
    ch.SetClosed(True)
    ps = pn.SHAPE_POLY_SET()
    ps.AddOutline(ch)
    return ps


def _corridor(a, b, width):
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = (dx * dx + dy * dy) ** 0.5
    if n < 1e-9:
        return pn.SHAPE_POLY_SET()
    nx, ny = -dy / n * width / 2.0, dx / n * width / 2.0
    return _rect_poly([(a[0] + nx, a[1] + ny), (b[0] + nx, b[1] + ny), (b[0] - nx, b[1] - ny), (a[0] - nx, a[1] - ny)])


def _centre(ps, i):
    bb = ps.Outline(i).BBox()
    return (rc_common.U(bb.GetCenter().x), rc_common.U(bb.GetCenter().y))


def _mst_pairs(centres):
    """Prim minimum spanning tree over points: list of (i, j)."""
    if len(centres) < 2:
        return []
    inside, out = {0}, set(range(1, len(centres)))
    pairs = []
    while out:
        d, i, j = min((rc_common.dist(centres[i], centres[j]), i, j) for i in inside for j in out)
        pairs.append((i, j))
        inside.add(j)
        out.discard(j)
    return pairs


def _courtyard(fp):
    ps = pn.SHAPE_POLY_SET(fp.GetCourtyard(pn.F_CrtYd if fp.GetLayer() == pn.F_Cu else pn.B_CrtYd))
    if ps.OutlineCount() == 0:                                     # no courtyard drawn: use the part's bounding box
        bb = fp.GetBoundingBox(False)
        u = rc_common.U
        ps = _rect_poly([(u(bb.GetLeft()), u(bb.GetTop())), (u(bb.GetRight()), u(bb.GetTop())),
                         (u(bb.GetRight()), u(bb.GetBottom())), (u(bb.GetLeft()), u(bb.GetBottom()))])
    return ps


def _fed_refs(c, rule):
    refs = set()
    for b in c.blocks:
        if b.id in rule.feeds_blocks:
            refs.update(b.members or [])
            refs.add(b.anchor)
    return refs


def _fed_pads(board, c, rule):
    pads = [p for f in board.GetFootprints() for p in f.Pads() if p.GetNetname() == rule.net]
    if not rule.feeds_blocks:
        return pads
    refs = _fed_refs(c, rule)
    return [p for p in pads if p.GetParentFootprint().GetReference() in refs]


def _hull(board, c, rule, lid, extra_mm=0.0):
    """Union of every fed member's courtyard (on the part's own side, whatever the pour layer: a pour under or over
    the block is wanted too), inflated."""
    refs = _fed_refs(c, rule)
    hull = pn.SHAPE_POLY_SET()
    for fp in board.GetFootprints():
        if fp.GetReference() not in refs:
            continue
        cy = _courtyard(fp)
        cy.Inflate(_nm(HULL_MARGIN_MM + extra_mm), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS, _nm(0.02))
        hull.BooleanAdd(cy)
    return hull


def _keepouts(board, lid):
    out = pn.SHAPE_POLY_SET()
    for z in board.Zones():
        if z.GetIsRuleArea() and z.GetDoNotAllowZoneFills() and z.IsOnLayer(lid):
            out.BooleanAdd(pn.SHAPE_POLY_SET(z.Outline()))
    return out


def build_outline(board, c, rule, lid, area, extra_mm=0.0):
    """Pour outline for one rule on one layer (see the module docstring); an empty set when nothing is left."""
    if rule.feeds_blocks:
        poly = _hull(board, c, rule, lid, extra_mm)
        n = poly.OutlineCount()
        if n == 0:
            return poly
        width = max(2.0 * rule.min_neck_mm, MIN_CORRIDOR_MM) + extra_mm
        centres = [_centre(poly, i) for i in range(n)]
        for i, j in _mst_pairs(centres):
            poly.BooleanAdd(_corridor(centres[i], centres[j], width))
        poly.BooleanIntersection(area)
    else:
        poly = pn.SHAPE_POLY_SET(area)
    ko = _keepouts(board, lid)
    if ko.OutlineCount():
        poly.BooleanSubtract(ko)
    return poly


# ---- zones -------------------------------------------------------------------------------------------------------
def _new_zone(board, rule, lid, layer_name, poly, rules, priority):
    z = pn.ZONE(board)
    z.SetLayer(lid)
    z.SetNet(board.FindNet(rule.net))
    z.SetAssignedPriority(priority)
    z.SetFillMode(pn.ZONE_FILL_MODE_POLYGONS)
    z.SetPadConnection(pn.ZONE_CONNECTION_THERMAL)
    # the board's minimum track width, not the net-class width: a 0.8 mm minimum would starve fine-pitch pads (the
    # neck width is checked separately by the gate's neck_ok)
    z.SetMinThickness(_nm(rules.min_track_mm))
    z.SetLocalClearance(_nm(rules.clearance(rule.net)))
    z.SetZoneName(zone_name(rule.net, layer_name, not rule.feeds_blocks))
    _set_outline(z, poly)
    board.Add(z)
    return z


def _set_outline(z, poly):
    """Copy `poly` into the zone's own outline (ZONE.SetOutline keeps a pointer to a temporary, leaving it empty)."""
    ol = z.Outline()
    ol.RemoveAllContours()
    for i in range(poly.OutlineCount()):
        ol.AddOutline(poly.Outline(i))
        for h in range(poly.HoleCount(i)):
            ol.AddHole(poly.Hole(i, h), i)


def refill(board):
    """Rebuild connectivity and fill every zone of the board. make_pours already fills what it makes; call this after
    later copper changes (routing, vias) so the fills follow."""
    board.BuildConnectivity()
    pn.ZONE_FILLER(board).Fill(board.Zones())


def _fill_of(board, rule, lid):
    out = pn.SHAPE_POLY_SET()
    for z in board.Zones():
        if not z.GetIsRuleArea() and z.GetNetname() == rule.net and z.IsOnLayer(lid) and z.HasFilledPolysForLayer(lid):
            out.BooleanAdd(z.GetFilledPolysList(lid))
    return out


def _neck_fails(board, c, rule, lid):
    pads = [p for p in _fed_pads(board, c, rule) if p.IsOnLayer(lid)]
    return len(pads) > 1 and not gate_pours.neck_ok(_fill_of(board, rule, lid), pads, rule.min_neck_mm)


def make_pours(board, c):
    """Create, fill and neck-check the pours of c.pours. Returns the zones made (see `notes` for skipped rules)."""
    del notes[:]
    widenings.clear()
    if not c.pours:
        return []
    rules = Rules(board)
    area = board_area(board, rules.edge_mm)
    cu = list(board.GetEnabledLayers().CuStack())
    for z in list(board.Zones()):                                  # snapshot: re-running replaces our own zones
        if z.GetZoneName().startswith(NAME_PREFIX + ":") and not z.GetIsRuleArea():
            board.Delete(z)                                        # never Remove: see freeroute._remove_pour_net_items
    made = []                                                      # (zone, rule, lid, layer_name)
    for rule in c.pours:
        if board.FindNet(rule.net) is None:
            notes.append("net %s not on this board: pour rule skipped" % rule.net)
            continue
        for name in rule.layers:
            lid = board.GetLayerID(name)
            if lid not in cu:
                notes.append("layer %s not on this board: pour rule for %s skipped there" % (name, rule.net))
                continue
            if rule.feeds_blocks and _hull(board, c, rule, lid).OutlineCount() == 0:
                notes.append("pour %s on %s: no part of blocks %s is on the board" % (
                    rule.net, name, ", ".join(rule.feeds_blocks)))
                continue
            poly = build_outline(board, c, rule, lid, area)
            if poly.OutlineCount() == 0:
                notes.append("pour %s on %s: nothing left after clipping to the board outline and keepouts" % (
                    rule.net, name))
                continue
            z = _new_zone(board, rule, lid, name, poly, rules, rule.priority if rule.feeds_blocks else 0)
            made.append((z, rule, lid, name))
    if not made:
        return []
    refill(board)
    for z, rule, lid, name in made:
        widen = 0
        while _neck_fails(board, c, rule, lid) and rule.feeds_blocks and widen < MAX_WIDEN:
            widen += 1
            _set_outline(z, build_outline(board, c, rule, lid, area, float(widen)))
            refill(board)
        widenings[z.GetZoneName()] = widen
        if _neck_fails(board, c, rule, lid):
            notes.append("%s pour on %s: neck narrower than %.2f mm between fed pads%s" % (
                rule.net, name, rule.min_neck_mm, " after %d corridor widenings" % widen if widen else ""))
    return [m[0] for m in made]

