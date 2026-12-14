"""Track width checks: per-net minimum width and mixed widths inside one run."""
import sys

sys.dont_write_bytecode = True

import gatectx  # noqa: E402,F401  (sets up sys.path for pcbkit / rc_common)
from pcbkit.results import CheckResult, Offender  # noqa: E402
from rc_common import P, U, dist, key, pad_min_dim  # noqa: E402

EPS_MM = 1e-3


def _wide_at(g):
    """{(net, layer, point key): widest track width (mm) with an end at that point}, and the same per (net, key) over
    every layer (a via joins the layers)."""
    per_layer, any_layer = {}, {}
    for t in g.rc.tracks():
        w = U(t.GetWidth())
        for p in (P(t.GetStart()), P(t.GetEnd())):
            k = (t.GetNetname(), t.GetLayer(), key(p))
            per_layer[k] = max(per_layer.get(k, 0.0), w)
            k2 = (t.GetNetname(), key(p))
            any_layer[k2] = max(any_layer.get(k2, 0.0), w)
    return per_layer, any_layer


def _body_beyond(ch, end, need, wide):
    """True when the copper the chain meets at its `end` (0 first, 1 last) is at least `need` wide: a T on a wide
    track, a junction with a wide track, or a via with a wide track on any layer."""
    kind, item = ch.term[end]
    pt = ch.pts[0] if end == 0 else ch.pts[-1]
    per_layer, any_layer = wide
    if kind == "T":
        return U(item.GetWidth()) >= need - EPS_MM
    if kind == "junction":                       # the thin segment itself is below need, so a hit is another track
        return per_layer.get((ch.net, ch.layer, key(pt)), 0.0) >= need - EPS_MM
    if kind == "via":
        c, r = P(item.GetPosition()), U(item.GetWidth(ch.layer)) / 2 + EPS_MM
        return any(w >= need - EPS_MM for (n, k), w in any_layer.items() if n == ch.net and dist(k, c) <= r)
    return False


def is_width_neck(g, ch, i, need, wide):
    """Segment i of chain ch may be thinner than `need`: it is an end segment no longer than the neck length, it touches
    a pad whose smaller dimension is below `need` (a fine-pitch pad a full-width track cannot enter), and the run has a
    body at >= `need`: another segment of the chain, or the copper it joins at its far end. A thin pad-to-pad run between
    big pads, or a run that is thin all along, is not a neck."""
    n = len(ch.segs)
    if dist(ch.pts[i], ch.pts[i + 1]) > g.neck:
        return False
    for end, idx in ((0, 0), (1, n - 1)):
        if i != idx or ch.term[end][0] != "pad":
            continue
        if pad_min_dim(ch.term[end][1], ch.layer) >= need - EPS_MM:
            continue
        others = [s for j, s in enumerate(ch.segs) if j != i]
        if any(U(s.GetWidth()) >= need - EPS_MM for s in others):
            return True
        if n == 1 and _body_beyond(ch, 1 - end, need, wide):
            return True
    return False


def check_min_width(g, c):
    """Every track segment is at least its net's required width. Required width is NetRule.min_width_mm; for a
    net without a rule, or with unknown current (TBD), it is the net-class width. Only true necks at fine-pitch pads are
    exempt (see is_width_neck); kicad-route-cleanup's looser is_neck is not used here."""
    rules = {n.net: n for n in c.nets}
    offenders, notes, tbd_seen = [], [], set()
    n_seg = 0
    wide = _wide_at(g)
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
            if w < need - EPS_MM and not is_width_neck(g, ch, i, need, wide):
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

