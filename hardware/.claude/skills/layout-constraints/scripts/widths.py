"""Per-net width rules from currents, copper thickness and the net-class floor."""
import sys

sys.dont_write_bytecode = True

from blocks import is_ground, natkey, rail_nets
from pcbkit.constraints import NetRule, Source
from pcbkit.ipc import SOURCE_TEXT, min_width_mm

OUTER_ONLY_FROM_A = 0.5
DEFAULT_WIDTH_MM = 0.2


def net_rules(sch, board_stack, currents, netclass_width):
    """NetRule per power net (rails minus ground) and per net named in currents.

    board_stack: copper layer -> thickness in um, ordered top to bottom.
    A net with current >= 0.5 A is kept to the outer layers; its width is the IPC-2221 width on the
    thinnest copper it may use (inner copper uses the lower inner k), never below the net-class width.
    """
    layers = list(board_stack)
    outer = [layers[0], layers[-1]] if len(layers) > 1 else layers
    nets = {n for n in rail_nets(sch) if not is_ground(n)} | set(currents)
    out = []
    for net in sorted(nets, key=natkey):
        floor = float(netclass_width.get(net, DEFAULT_WIDTH_MM))
        amps = currents.get(net)
        if amps is None:
            out.append(NetRule(net=net, current_a=None, min_width_mm=floor, layers_allowed=None,
                               pour=False, source=Source("heuristic", "current unknown (TBD): net-class width")))
            continue
        allowed = list(outer) if amps >= OUTER_ONLY_FROM_A else None
        use = allowed or layers
        need = max(min_width_mm(amps, board_stack[ly], internal=ly not in outer) for ly in use)
        out.append(NetRule(net=net, current_a=float(amps), min_width_mm=round(max(need, floor), 4),
                           layers_allowed=allowed, pour=False, source=Source("standard", SOURCE_TEXT)))
    return out
