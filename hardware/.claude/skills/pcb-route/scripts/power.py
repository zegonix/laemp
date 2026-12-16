"""Stage 2: power tracks. Every net with a NetRule that is not poured is joined pad to pad in minimum-spanning-tree
order on the allowed layers at the rule width. A block pour's fed pads that its fill does not reach are joined by a
track to the nearest pad of the net (route_uncovered_pour_pads)."""
import sys

sys.dont_write_bytecode = True

import netroute  # noqa: E402
import pours  # noqa: E402
from checks import pours as gate_pours  # noqa: E402  (layout-gate/scripts on sys.path, ruling R1)
from rc_common import P, dist  # noqa: E402
from routelog import RouteLog  # noqa: E402
import widthsnap  # noqa: E402

UNCOVERED_TRIES = 3               # nearest pads of the net tried per uncovered pad


def route_power(ctx, c, skip_nets):
    log = RouteLog()
    pour_nets = {p.net for p in c.pours}
    for rule in sorted(c.nets, key=lambda r: r.net):
        net = rule.net
        if rule.pour or net in skip_nets or net in pour_nets:
            continue
        allowed = netroute.allowed_layers(ctx, c, net)
        if not allowed:
            log.fail(net, "no copper layer is left for it (layers_allowed %s, layer rules %s)"
                     % (rule.layers_allowed, [lr.layer for lr in c.layers]))
            continue
        width = netroute.trunk_width(ctx, c, net)            # one width per net trunk (ruling R28)
        netroute.route_net(ctx, net, allowed, width, log)
    route_uncovered_pour_pads(ctx, c, log, skip_nets)
    widthsnap.snap_ctx(ctx, c, own=True)                 # one width per run past every junction (ruling R28)
    return log


def _uncovered(ctx, c, rule):
    """Fed pads of a block pour that its fill on their layer does not touch (the gate's 'not covered' test)."""
    out = []
    for p in pours._fed_pads(ctx.b, c, rule):
        for name in rule.layers:
            lid = ctx.b.GetLayerID(name)
            if lid < 0 or not p.IsOnLayer(lid):
                continue
            fill = pours._fill_of(ctx.b, rule, lid)
            if not gate_pours._touches(fill, gate_pours._pad_poly(p, lid, gate_pours.COVER_EPS_MM)):
                out.append(p)
            break
    return out


def route_uncovered_pour_pads(ctx, c, log, skip_nets=()):
    """A block pour (feeds_blocks) whose fill misses a fed pad leaves that pad to nobody: the power stage skips pour
    nets and the pad is no loop leg (laemp: the LED drivers' VIN pins U3.6/U4.6/U6.6 on +15V, boxed in by stage-1
    copper before Freerouting came). Each such pad is joined by a locked track, one run at the net's trunk width or the
    pad's branch width (ruling R28), to the nearest of up to UNCOVERED_TRIES pads of the net. Call after the pours are filled."""
    for rule in sorted(c.pours, key=lambda r: r.net):
        net = rule.net
        if not rule.feeds_blocks or net in skip_nets:
            continue
        miss = _uncovered(ctx, c, rule)
        if not miss:
            continue
        allowed = netroute.allowed_layers(ctx, c, net)
        width = netroute.trunk_width(ctx, c, net)
        pads = [p for p in ctx.pads if p.GetNetname() == net]
        failed = []
        reached = [q for q in pads if q not in miss]         # covered by the fill, or not fed: the pour's side
        for p in miss:
            # targets on the pour's side only: two uncovered pins joined to each other are still cut off
            others = sorted(reached, key=lambda q: dist(P(p.GetPosition()), P(q.GetPosition())))
            done, why = False, None
            for q in others[:UNCOVERED_TRIES]:
                if len({netroute.components(ctx, net, [p, q]).find(i) for i in (0, 1)}) == 1:
                    done = True
                    break
                ok, w = netroute.route_leg(ctx, net, p, q, allowed, width)
                if ok:
                    done = True
                    break
                why = why or w
            if done:
                reached.append(p)
            else:
                failed.append("pad %s.%s not reached by the %s pour: %s" % (
                    p.GetParentFootprint().GetReference(), p.GetNumber(), net, why or "no pad to join"))
        if failed:
            log.fail(net, "; ".join(failed))
        else:
            log.ok(net)
            log.notes.append("%s: %d fed pad(s) the pour does not reach joined by tracks (%s)" % (
                net, len(miss), ", ".join("%s.%s" % (p.GetParentFootprint().GetReference(), p.GetNumber())
                                          for p in miss)))
