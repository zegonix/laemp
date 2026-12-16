"""Track width checks, width per branch (ruling R28, see branchwidth): every run (copper between a pad, a junction or
a via) has one width; a trunk run is exactly its net's trunk width; a branch run (ending on a pad narrower than the
trunk) is no wider than that pad and, when the net's current is known, at least what the branch's share needs."""
import sys

sys.dont_write_bytecode = True

import gatectx  # noqa: E402,F401  (sets up sys.path for pcbkit / rc_common)
import branchwidth as bw  # noqa: E402
from pcbkit.results import CheckResult, Offender  # noqa: E402
from rc_common import U  # noqa: E402

EPS_MM = bw.EPS_MM


def _end_pads(ch):
    return [ch.term[k][1] for k in (0, 1) if ch.term[k][0] == "pad"]


def _inside_one_pad(ch):
    """Copper wholly inside one pad (both ends on the same pad, e.g. a track's last stretch to the pad centre) is part
    of the pad, not a run of its own."""
    a, b = ch.term
    return a[0] == "pad" and b[0] == "pad" and a[1].m_Uuid.AsString() == b[1].m_Uuid.AsString()


def check_min_width(g, c):
    """Per run: a trunk run is exactly the trunk width (rule width from the current, else the class width; a pour net
    at least 0.5 mm), so a 0.2 mm Freerouting default on GND or a stray 0.891 piece fails; a branch run is no wider than
    its pad. A branch whose pad cannot take its current share at the widest width that fits is a finding naming the
    pad. One offender per run (the first wrong segment)."""
    offenders, notes, tbd_seen, found = [], [], set(), set()
    for ch in g.chains():
        if _inside_one_pad(ch):
            continue
        rule = next((r for r in c.nets if r.net == ch.net), None)
        if rule is not None and rule.current_a is None:
            tbd_seen.add(ch.net)
        kind, lo, hi, pad = bw.run_limits(c, ch.net, g.class_width(ch.net), _end_pads(ch), ch.layer)
        layer = g.board.GetLayerName(ch.layer)
        for i, seg in enumerate(ch.segs):
            w = U(seg.GetWidth())
            x, y = ch.pts[i]
            if kind == "trunk" and abs(w - hi) > EPS_MM:
                offenders.append(Offender(ch.net, round(x, 3), round(y, 3), "width %.3f mm, the %s trunk is %.3f mm "
                                          "(one width per trunk) on %s" % (w, ch.net, hi, layer)))
                break
            if kind == "branch" and w > hi + EPS_MM:
                offenders.append(Offender(ch.net, round(x, 3), round(y, 3), "width %.3f mm on the branch to pad %s, "
                                          "wider than the %.3f mm the pad takes, on %s" % (w, bw.pad_name(pad), hi, layer)))
                break
            if kind == "branch" and hi >= lo - EPS_MM and w < lo - EPS_MM:
                offenders.append(Offender(ch.net, round(x, 3), round(y, 3), "width %.3f mm on the branch to pad %s, "
                                          "below the %.3f mm its current share needs, on %s"
                                          % (w, bw.pad_name(pad), lo, layer)))
                break
        if kind == "branch" and hi < lo - EPS_MM and (ch.net, bw.pad_name(pad)) not in found:
            found.add((ch.net, bw.pad_name(pad)))
            amps, how = bw.branch_current(c, ch.net)
            x, y = ch.pts[0]
            offenders.append(Offender(ch.net, round(x, 3), round(y, 3), "pad %s takes at most %.3f mm, its branch "
                                      "needs %.3f mm for %.3g A (%s): finding, no neck"
                                      % (bw.pad_name(pad), hi, lo, amps, how)))
    for net in sorted(set(c.tbd)):
        if net in tbd_seen:
            notes.append("TBD current on %s: checked at net-class width" % net)
        else:
            notes.append("TBD current on %s: no tracks, not checked" % net)
    offenders.sort(key=lambda o: o.detail)
    return CheckResult("width", not offenders, len(offenders), 0, offenders, notes)


def check_mixed(g, c):
    """Zero runs whose width changes inside the run: a run is copper between a pad, a junction or a via, so a neck or
    taper anywhere along it fails (ruling R28: width changes only at a junction or a via)."""
    offenders = []
    for ch in g.chains():
        if _inside_one_pad(ch):
            continue
        ws = sorted({round(w, 3) for w in ch.widths()})
        if len(ws) > 1 and ws[-1] - ws[0] > EPS_MM:
            mid = ch.pts[len(ch.pts) // 2]
            offenders.append(Offender(ch.net, round(mid[0], 2), round(mid[1], 2), "widths %s mm in one run over %.2f mm "
                                      "on %s" % (ws, ch.length(), g.board.GetLayerName(ch.layer))))
    return CheckResult("mixed_width", not offenders, len(offenders), 0, offenders, [])
