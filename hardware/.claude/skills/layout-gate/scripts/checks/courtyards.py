"""Courtyard overlap between footprints on the same side, and courtyards inside the board outline."""
import sys

sys.dont_write_bytecode = True

import gatectx  # noqa: E402,F401
import pcbnew as pn  # noqa: E402
from pcbkit.results import CheckResult, Offender  # noqa: E402

MIN_OVERLAP_MM2 = 1e-4   # touching courtyards are fine


def check_courtyards(g, c):
    items, missing = [], []
    for fp in g.rc.fps:
        back = fp.GetLayer() == pn.B_Cu
        cy = fp.GetCourtyard(pn.B_CrtYd if back else pn.F_CrtYd)
        if cy.OutlineCount() == 0:
            missing.append(fp.GetReference())
            continue
        items.append((fp.GetReference(), back, cy, cy.BBox()))
    offenders = []
    for i in range(len(items)):
        ra, sa, pa, ba = items[i]
        for j in range(i + 1, len(items)):
            rb, sb, pb, bb = items[j]
            if sa != sb or not ba.Intersects(bb):
                continue
            inter = pn.SHAPE_POLY_SET(pa)
            inter.BooleanIntersection(pb)
            if inter.OutlineCount() == 0 or pn.ToMM(pn.ToMM(inter.Area())) < MIN_OVERLAP_MM2:
                continue
            ib = inter.BBox()
            x, y = pn.ToMM(ib.GetCenter().x), pn.ToMM(ib.GetCenter().y)
            offenders.append(Offender("~".join(sorted((ra, rb))), round(x, 3), round(y, 3),
                                      "courtyards overlap by %.2f mm2" % pn.ToMM(pn.ToMM(inter.Area()))))
    notes = ["no courtyard: %s (not checked)" % ", ".join(sorted(missing))] if missing else []
    return CheckResult("courtyards", not offenders, len(offenders), 0, offenders, notes)


def check_outline(g, c):
    """Every courtyard lies inside Edge.Cuts deflated by the copper-to-edge clearance. Locked footprints are the
    user's choice (a connector may overhang the edge on purpose): they are listed in the notes, not failed."""
    area = g.board_area()
    if area is None or area.OutlineCount() == 0:
        return CheckResult("outline", False, None, None,
                           [Offender("Edge.Cuts", None, None, "no closed board outline (or nothing left inside the "
                                                              "copper-to-edge clearance)")], [])
    offenders, missing, locked_out = [], [], []
    for fp in g.rc.fps:
        cy = fp.GetCourtyard(pn.B_CrtYd if fp.GetLayer() == pn.B_Cu else pn.F_CrtYd)
        if cy.OutlineCount() == 0:
            missing.append(fp.GetReference())
            continue
        out = pn.SHAPE_POLY_SET(cy)
        out.BooleanSubtract(area)
        mm2 = pn.ToMM(pn.ToMM(out.Area())) if out.OutlineCount() else 0.0
        if mm2 < MIN_OVERLAP_MM2:
            continue
        if fp.IsLocked():
            locked_out.append(fp.GetReference())
            continue
        ob = out.BBox()
        offenders.append(Offender(fp.GetReference(), round(pn.ToMM(ob.GetCenter().x), 3),
                                  round(pn.ToMM(ob.GetCenter().y), 3),
                                  "courtyard %.2f mm2 outside the board outline less %.2f mm edge clearance"
                                  % (mm2, g.edge_clearance_mm())))
    notes = []
    if locked_out:
        notes.append("locked, courtyard outside the outline (not failed, the user placed them): %s"
                     % ", ".join(sorted(locked_out)))
    if missing:
        notes.append("no courtyard: %s (not checked)" % ", ".join(sorted(missing)))
    offenders.sort(key=lambda o: o.what)
    return CheckResult("outline", not offenders, len(offenders), 0, offenders, notes)
