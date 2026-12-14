"""Layer rules: no tracks on plane layers, forbidden net classes, per-net allowed layers."""
import sys

sys.dont_write_bytecode = True

import gatectx  # noqa: E402,F401
from pcbkit.results import CheckResult, Offender  # noqa: E402
from rc_common import P  # noqa: E402


def _off(t, why):
    x, y = P(t.GetStart())
    return Offender(t.GetNetname(), round(x, 3), round(y, 3), why)


def check_layers(g, c):
    offenders, notes = [], []
    tracks = g.rc.tracks()
    for lr in c.layers:
        lid = g.layer_id(lr.layer)
        if lid < 0:
            notes.append("layer %s not on this board: rule not applicable" % lr.layer)
            continue
        for t in tracks:
            if t.GetLayer() != lid:
                continue
            if lr.no_tracks:
                offenders.append(_off(t, "track on %s (no tracks allowed)" % lr.layer))
            elif g.netclass_of(t.GetNetname()) in (lr.forbidden_netclasses or []):
                offenders.append(_off(t, "net class %s forbidden on %s"
                                      % (g.netclass_of(t.GetNetname()), lr.layer)))
    for nr in c.nets:
        if not nr.layers_allowed:
            continue
        allowed = {g.layer_id(n) for n in nr.layers_allowed} - {-1}
        for t in g.tracks_of_net(nr.net):
            if t.GetLayer() not in allowed:
                offenders.append(_off(t, "net %s on %s, allowed: %s" % (
                    nr.net, g.board.GetLayerName(t.GetLayer()), ", ".join(nr.layers_allowed))))
    return CheckResult("layers", not offenders, len(offenders), 0, offenders, notes)
