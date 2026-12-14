"""Track width checks: per-net minimum width and mixed widths inside one run."""
import sys

sys.dont_write_bytecode = True

import gatectx  # noqa: E402,F401  (sets up sys.path for pcbkit / rc_common)
from pcbkit.results import CheckResult, Offender  # noqa: E402
from rc_common import U  # noqa: E402


def check_min_width(g, c):
    """Every track segment is at least its net's required width. Required width is NetRule.min_width_mm; for a
    net without a rule, or with unknown current (TBD), it is the net-class width. Pad necks are exempt."""
    rules = {n.net: n for n in c.nets}
    offenders, notes, tbd_seen = [], [], set()
    n_seg = 0
    for ch in g.chains():
        rule = rules.get(ch.net)
        if rule is not None and rule.current_a is None:
            tbd_seen.add(ch.net)
        for i, seg in enumerate(ch.segs):
            n_seg += 1
            w = U(seg.GetWidth())
            if rule is not None and rule.current_a is not None:
                need = float(rule.min_width_mm)
            else:
                need = g.class_width(ch.net)
            if w < need - 1e-3 and not g.is_neck(ch, i):
                x, y = ch.pts[i]
                offenders.append(Offender(ch.net, round(x, 3), round(y, 3),
                                          "width %.3f mm < required %.3f mm on %s"
                                          % (w, need, g.board.GetLayerName(ch.layer))))
    for net in sorted(set(c.tbd)):
        if net in tbd_seen:
            notes.append("TBD current on %s: checked at net-class width" % net)
        else:
            notes.append("TBD current on %s: no tracks, not checked" % net)
    offenders.sort(key=lambda o: o.detail)
    return CheckResult("width", not offenders, len(offenders), 0, offenders, notes)


def check_mixed(g, c):
    """Zero mixed-width runs, except short necks at fine-pitch pads (neck <= 1.2 mm). Reuses route_audit."""
    mixed = g.audit()["details"]["mixed"]
    offenders = [Offender(m["net"], m["at"][0], m["at"][1],
                          "widths %s mm over %.2f mm on %s" % (m["widths"], m["length"], m["layer"]))
                 for m in mixed]
    return CheckResult("mixed_width", not offenders, len(offenders), 0, offenders, [])

