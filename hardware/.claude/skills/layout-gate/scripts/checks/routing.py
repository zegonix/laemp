"""Routing quality: detours, via hops, single-layer vias, acute corners (from route_audit)."""
import sys

sys.dont_write_bytecode = True

import gatectx  # noqa: E402,F401
from pcbkit.results import CheckResult, Offender  # noqa: E402
from rc_common import turn_deg  # noqa: E402


def check_routing(g, c):
    d = g.audit()["details"]
    offenders = []
    for x in d["detours"]:
        offenders.append(Offender(x["net"], x["at"][0], x["at"][1],
                                  "detour: %.2f mm routed vs %.2f mm direct" % (x["length"], x["direct"])))
    for x in d["hops"]:
        offenders.append(Offender(x["net"], x["at"][0], x["at"][1], "via hop, %.2f mm between vias" % x["length"]))
    for x in d["single_vias"]:
        offenders.append(Offender(x["net"], x["at"][0], x["at"][1], "via used on a single layer"))
    for x in d["sharp"]:
        offenders.append(Offender(x["net"], x["at"][0], x["at"][1], "acute corner, turn %.1f deg" % x["turn_deg"]))
    right = 0
    for ch in g.chains():
        for j in range(1, len(ch.pts) - 1):
            if abs(turn_deg(ch.pts[j - 1], ch.pts[j], ch.pts[j + 1]) - 90.0) <= 0.5:
                right += 1
    notes = ["%d 90-degree corner(s) (reported, not failing)" % right] if right else []
    return CheckResult("routing", not offenders, len(offenders), 0, offenders, notes)
