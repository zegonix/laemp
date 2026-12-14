"""Pour checks: every rule layer has a filled zone, fed pads are covered, one-piece pours are one piece, necks are wide."""
import sys

sys.dont_write_bytecode = True

import gatectx  # noqa: E402,F401
import pcbnew as pn  # noqa: E402
from pcbkit.results import CheckResult, Offender  # noqa: E402
from rc_common import P  # noqa: E402


def _vec(p):
    return pn.VECTOR2I(int(round(pn.FromMM(p[0]))), int(round(pn.FromMM(p[1]))))


def neck_ok(zone_poly, pads, width_mm):
    """True when all `pads` are joined by copper at least `width_mm` wide: deflate the fill by width/2 - 0.01 mm and
    require every pad centre to lie in the same outline of the result."""
    p = pn.SHAPE_POLY_SET(zone_poly)
    amount = width_mm / 2.0 - 0.01
    if amount > 0:
        p.Inflate(-int(round(pn.FromMM(amount))), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS,
                  int(round(pn.FromMM(0.005))))
    seen = set()
    for pad in pads:
        v = pad.GetPosition()
        hit = [i for i in range(p.OutlineCount()) if p.Contains(v, i)]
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


def check_pours(g, c):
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
            pads = [p for p in fed_all if p.IsOnLayer(lid)]
            uncovered = []
            for p in pads:
                if not fill.Contains(p.GetPosition()):
                    x, y = P(p.GetPosition())
                    uncovered.append(p)
                    offenders.append(Offender(r.net, round(x, 3), round(y, 3), "pad %s.%s not covered by the %s fill on %s" % (
                        p.GetParentFootprint().GetReference(), p.GetNumber(), r.net, name)))
            if r.one_piece and fill.OutlineCount() > 1:
                x, y = P(fill.Outline(1).CPoint(0))
                offenders.append(Offender(r.net, round(x, 3), round(y, 3), "%s fill on %s is %d pieces, must be one" % (
                    r.net, name, fill.OutlineCount())))
            covered = [p for p in pads if p not in uncovered]
            if len(covered) > 1 and not neck_ok(fill, covered, r.min_neck_mm):
                x, y = P(covered[0].GetPosition())
                offenders.append(Offender(r.net, round(x, 3), round(y, 3), "%s pour on %s has a neck narrower than %.2f mm "
                                          "between fed pads" % (r.net, name, r.min_neck_mm)))
    return CheckResult("pours", not offenders, len(offenders), 0, offenders, notes)
