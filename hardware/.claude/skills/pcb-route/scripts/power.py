"""Stage 2: power tracks. Every net with a NetRule that is not poured is joined pad to pad in minimum-spanning-tree
order on the allowed layers at the rule width."""
import sys

sys.dont_write_bytecode = True

import netroute  # noqa: E402
from routelog import RouteLog  # noqa: E402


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
        width = float(rule.min_width_mm or 0.0) or netroute.class_width(ctx, net)
        netroute.route_net(ctx, net, allowed, width, log)
    return log
