"""Width per branch (the user's rule, ruling R28), shared by layout-gate and pcb-route (ruling R1).

A run is copper between a pad, a junction (T or branch point) or a via; it has one width. A net's trunk has one width:
the net rule's width (from its current), else the net-class width, and for a pour net (GND, +15V, +5V ...) at least
POUR_MIN_MM. A run that ends on a pad which cannot take the trunk width (its smaller dimension is below it: a fine-pitch
pad) is a branch: one width from that pad to its junction, no wider than the pad (a track as wide as the pad's narrow
side, entering along its long side, keeps the pad's own clearance to its neighbours), sized for the branch's current.
Width changes only at a junction or a via: no necks or tapers inside a run.

Branch current: the downstream share of the net current. When the net's pour feeds blocks, the current is split evenly
over the fed blocks (+15V's 2.2 A over U1/U2/U3/U4/U6: 0.44 A a branch); otherwise the full net current. The width a
current needs scales the rule width by IPC-2221 (width ~ I^(1/0.725) at the same copper and rise), so no copper
thickness is assumed. A net without a known current has no current need."""
import sys

sys.dont_write_bytecode = True

from rc_common import pad_min_dim  # noqa: E402

POUR_MIN_MM = 0.5
EPS_MM = 0.005
IPC_EXP = 1.0 / 0.725


def pour_nets(c):
    return {p.net for p in c.pours}


def trunk_width(c, net, class_w):
    """The one width of `net`'s trunk, mm."""
    w = float(class_w or 0.0)
    for r in c.nets:
        if r.net == net and r.min_width_mm:
            w = max(w, float(r.min_width_mm))
    if net in pour_nets(c):
        w = max(w, POUR_MIN_MM)
    return round(w, 4)


def pad_accept(pad, layer):
    """Widest track the pad takes, mm: its smaller dimension on that layer."""
    return pad_min_dim(pad, layer)


def fed_blocks(c, net):
    """Ids of the blocks the net's pours feed (empty: no feed list)."""
    out = []
    for p in c.pours:
        if p.net == net:
            out += [b for b in (p.feeds_blocks or []) if b not in out]
    return out


def branch_current(c, net):
    """(amps, how) a branch of `net` is sized for, or (None, why) when the net's current is not known."""
    rule = next((r for r in c.nets if r.net == net), None)
    if rule is None or rule.current_a is None:
        return None, "current not known"
    fed = fed_blocks(c, net)
    if fed:
        return float(rule.current_a) / len(fed), "%.3g A over %d fed blocks (%s)" % (
            float(rule.current_a), len(fed), "/".join(fed))
    return float(rule.current_a), "the full net current"


def width_for(c, net, amps):
    """Width (mm) `amps` needs on `net`: the rule width scaled by IPC-2221, or 0 when the current is not known."""
    rule = next((r for r in c.nets if r.net == net), None)
    if rule is None or not rule.current_a or amps is None or not rule.min_width_mm:
        return 0.0
    return float(rule.min_width_mm) * (float(amps) / float(rule.current_a)) ** IPC_EXP


def run_limits(c, net, class_w, end_pads, layer):
    """What a run of `net` ending on `end_pads` (pads at its ends) may be: (kind, lo, hi, pad). kind 'trunk': exactly
    the trunk width (lo == hi). kind 'branch': one width in [lo, hi], hi = the narrowest end pad's width, lo = the
    branch current's need (0 when unknown); `pad` is that pad."""
    trunk = trunk_width(c, net, class_w)
    narrow = None
    for p in end_pads:
        a = pad_accept(p, layer)
        if a < trunk - EPS_MM and (narrow is None or a < narrow[0]):
            narrow = (a, p)
    if narrow is None:
        return "trunk", trunk, trunk, None
    amps, _how = branch_current(c, net)
    return "branch", width_for(c, net, amps), narrow[0], narrow[1]


def pad_name(p):
    return "%s.%s" % (p.GetParentFootprint().GetReference(), p.GetNumber())
