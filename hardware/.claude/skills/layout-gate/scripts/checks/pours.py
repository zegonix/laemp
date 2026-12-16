"""Pour checks: every rule layer has a filled zone, fed pads are covered, one-piece pours are one piece, necks are wide."""
import sys

sys.dont_write_bytecode = True

import gatectx  # noqa: E402,F401
import pcbnew as pn  # noqa: E402
from pcbkit.results import CheckResult, Offender  # noqa: E402
from rc_common import P  # noqa: E402

# a fed pad is covered when its copper, grown by this, meets the fill (thermal-relief spokes touch the pad)
COVER_EPS_MM = 0.05


def _pad_poly(pad, lid, grow_mm):
    poly = pn.SHAPE_POLY_SET(pad.GetEffectivePolygon(lid, pn.ERROR_INSIDE))
    if grow_mm > 0:
        poly.Inflate(int(round(pn.FromMM(grow_mm))), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS,
                     int(round(pn.FromMM(0.005))))
    return poly


def _touches(a, b):
    inter = pn.SHAPE_POLY_SET(a)
    inter.BooleanIntersection(b)
    return inter.OutlineCount() > 0


def _relief_gap_mm(pad, lid):
    """Thermal-relief gap (mm) between `pad` and the fill of its zone on layer `lid`; 0 when the pad is joined solid,
    not joined, or no zone of its net is found. A pad's own gap override wins over the zone's gap."""
    board = pad.GetParentFootprint().GetBoard() if pad.GetParentFootprint() is not None else None
    if board is None:
        return 0.0
    zone = None
    for z in board.Zones():
        if not z.GetIsRuleArea() and z.GetNetname() == pad.GetNetname() and z.IsOnLayer(lid):
            zone = z
            break
    if zone is None:
        return 0.0
    conn = pad.GetLocalZoneConnection()
    if conn == pn.ZONE_CONNECTION_INHERITED:
        conn = zone.GetPadConnection()
    thermal = conn == pn.ZONE_CONNECTION_THERMAL or (
        conn == pn.ZONE_CONNECTION_THT_THERMAL and pad.GetAttribute() == pn.PAD_ATTRIB_PTH)
    if not thermal:
        return 0.0
    over = pad.GetLocalThermalGapOverride()
    if over is not None and not isinstance(over, bool) and int(over) > 0:
        return pn.ToMM(int(over))
    return pn.ToMM(zone.GetThermalReliefGap())


def neck_ok(zone_poly, pads, width_mm):
    """True when all `pads` are joined by copper at least `width_mm` wide: deflate the fill by width/2 - 0.01 mm and
    require every pad to touch the same outline of the result. The neck is a property of the pour body, not of the
    thermal spokes (ruling R12): a thermally relieved pad is matched with its copper grown by the zone's relief gap
    as well as width/2 + 0.05 mm; a pad joined solid keeps width/2 + 0.05."""
    p = pn.SHAPE_POLY_SET(zone_poly)
    amount = width_mm / 2.0 - 0.01
    if amount > 0:
        p.Inflate(-int(round(pn.FromMM(amount))), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS,
                  int(round(pn.FromMM(0.005))))
    seen = set()
    for pad in pads:
        # thermal-relief pads sit in a hole of the fill, joined by spokes: a pad belongs to the outline its copper
        # (grown by half the neck width, which is what the deflation took off the spoke ends) touches
        near = _pad_poly(pad, pad.GetLayer(), _relief_gap_mm(pad, pad.GetLayer()) + width_mm / 2.0 + 0.05)
        hit = [i for i in range(p.OutlineCount()) if _touches(p.UnitSet(i), near)]
        if not hit:
            return False
        seen.add(hit[0])
    return len(seen) <= 1


def _fill(g, net, lid):
    """Union of the stored fills of the net's zones on a layer: (SHAPE_POLY_SET, zone count)."""
    out, n = pn.SHAPE_POLY_SET(), 0
    for z in g.rc.zones:
        if z.GetIsRuleArea() or z.GetNetname() != net or not z.IsOnLayer(lid):
            continue
        n += 1
        if z.HasFilledPolysForLayer(lid):
            out.BooleanAdd(z.GetFilledPolysList(lid))
    return out, n


def _fed_pads(g, rule, blocks):
    pads = g.pads_of_net(rule.net)
    if not rule.feeds_blocks:
        return pads
    members = set()
    for b in blocks:
        if b.id in rule.feeds_blocks:
            members.update(b.members or [])
            members.add(b.anchor)
    return [p for p in pads if p.GetParentFootprint().GetReference() in members]


def _pieces_reach_plane(g, r, lid, name, fill):
    """On a layer that may be pieces (not in one_piece_layers): every pad of the net in the fill must be connected to
    the net's zone on a one-piece layer (the plane), through vias or tracks. One offender per cut-off pad."""
    board = g.board
    board.BuildConnectivity()
    con = board.GetConnectivity()
    joined = set()
    for z in board.Zones():
        if not z.GetIsRuleArea() and z.GetNetname() == r.net and any(
                board.GetLayerName(l) in r.one_piece_layers for l in z.GetLayerSet().CuStack()):
            joined |= {i.m_Uuid.AsString() for i in con.GetConnectedItems(z)}
    out = []
    for p in g.pads_of_net(r.net):
        if not p.IsOnLayer(lid) or not _touches(fill, _pad_poly(p, lid, COVER_EPS_MM)):
            continue
        if p.m_Uuid.AsString() not in joined:
            x, y = P(p.GetPosition())
            out.append(Offender(r.net, round(x, 3), round(y, 3), "pad %s.%s: its %s piece on %s does not reach %s" % (
                p.GetParentFootprint().GetReference(), p.GetNumber(), r.net, name, "/".join(r.one_piece_layers))))
    return out


def check_pours(g, c):
    """Per rule layer: a zone exists and has a fill; one_piece when set. A block pour (feeds_blocks) also needs every
    fed pad covered and the fed pads joined at min_neck_mm. A whole-board pour (no feeds_blocks) skips the per-pad
    coverage and neck checks: an outer fill cut by tracks is normal, and the routed connectivity is the DRC's job."""
    offenders, notes = [], []
    for r in c.pours:
        fed_all = _fed_pads(g, r, c.blocks)
        for name in r.layers:
            lid = g.layer_id(name)
            if lid < 0:
                notes.append("layer %s not on this board: pour rule for %s not applicable" % (name, r.net))
                continue
            fill, nzones = _fill(g, r.net, lid)
            if nzones == 0:
                offenders.append(Offender(r.net, None, None, "no zone of net %s on %s" % (r.net, name)))
                continue
            if fill.OutlineCount() == 0:
                offenders.append(Offender(r.net, None, None, "zone of net %s on %s has no fill" % (r.net, name)))
                continue
            pads = [p for p in fed_all if p.IsOnLayer(lid)] if r.feeds_blocks else []
            uncovered = []
            for p in pads:
                if not _touches(fill, _pad_poly(p, lid, COVER_EPS_MM)):
                    x, y = P(p.GetPosition())
                    uncovered.append(p)
                    offenders.append(Offender(r.net, round(x, 3), round(y, 3), "pad %s.%s not covered by the %s fill on %s" % (
                        p.GetParentFootprint().GetReference(), p.GetNumber(), r.net, name)))
            if r.one_piece_on(name) and fill.OutlineCount() > 1:
                x, y = P(fill.Outline(1).CPoint(0))
                offenders.append(Offender(r.net, round(x, 3), round(y, 3), "%s fill on %s is %d pieces, must be one" % (
                    r.net, name, fill.OutlineCount())))
            if getattr(r, "one_piece_layers", None) and name not in r.one_piece_layers:
                offenders += _pieces_reach_plane(g, r, lid, name, fill)
            covered = [p for p in pads if p not in uncovered]
            if len(covered) > 1 and not neck_ok(fill, covered, r.min_neck_mm):
                x, y = P(covered[0].GetPosition())
                offenders.append(Offender(r.net, round(x, 3), round(y, 3), "%s pour on %s has a neck narrower than %.2f mm "
                                          "between fed pads" % (r.net, name, r.min_neck_mm)))
    return CheckResult("pours", not offenders, len(offenders), 0, offenders, notes)
