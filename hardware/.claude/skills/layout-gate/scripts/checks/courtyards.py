"""Courtyard overlap between footprints on the same side."""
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
