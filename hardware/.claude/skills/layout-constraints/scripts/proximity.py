"""Keep-near (decoupling, feedback) and keep-apart (switching node vs sensitive parts) rules."""
import re
import sys

sys.dont_write_bytecode = True

from blocks import is_ground, natkey, regulators
from loops import comp_types, pin_table
from pcbkit.constraints import KeepApart, KeepNear, Source

DECOUPLING_MM = 2.0
FEEDBACK_MM = 3.0
APART_MM = 5.0
FB_RE = re.compile(r"^(FB|VFB|ADJ)\d*$", re.I)
VIN_NAME_RE = re.compile(r"^(P?VIN|IN|VI|VCC|VDD)\d*$", re.I)


def _src(text):
    return Source("heuristic", text)


def rules(blocks, loops, sch, sensitive=()):
    """(keep_near, keep_apart). sensitive: extra refs treated like MCU blocks (user-named)."""
    pins, types = pin_table(sch), comp_types(sch)
    near, apart = [], []
    for b in blocks:
        if b.kind == "misc":
            continue
        ic = pins.get(b.anchor, [])
        supply = {}                       # net -> first supply pad of the anchor
        for num, net in _supply_pins(sch, b.anchor):
            supply.setdefault(net, num)
        fb = next(((n, net) for n, nm, net in ic if FB_RE.match(nm)), None)
        for m in sorted(b.members, key=natkey):
            mp = pins.get(m, [])
            if types.get(m) == "capacitor" and len(mp) == 2:
                for _n, _nm, net in mp:
                    other = [x for x in mp if x[2] != net]
                    if net in supply and other and is_ground(other[0][2]):
                        near.append(KeepNear(m, b.anchor, supply[net], DECOUPLING_MM,
                                             _src("heuristic: decoupling cap close to supply pin")))
            if fb and types.get(m) == "resistor" and any(net == fb[1] for _n, _nm, net in mp):
                near.append(KeepNear(m, b.anchor, fb[0], FEEDBACK_MM,
                                     _src("heuristic: feedback divider close to FB pin")))
    victims = [b.anchor for b in blocks if b.kind == "mcu"]
    victims += [r for r in sensitive if r not in victims]
    for lp in loops:
        block = next((b for b in blocks if b.id == lp.block), None)
        coils = [m for m in (block.members if block else []) if types.get(m) == "inductor"
                 and lp.sw_net and any(net == lp.sw_net for _n, _nm, net in pins.get(m, []))]
        for v in victims:
            if lp.sw_net:
                apart.append(KeepApart("net:" + lp.sw_net, v, APART_MM,
                                       _src("heuristic: keep switching node away from sensitive part")))
            for coil in coils:
                apart.append(KeepApart(coil, v, APART_MM,
                                       _src("heuristic: keep inductor away from sensitive part")))
    return near, apart


def _supply_pins(sch, ref):
    """(pin number, net) of the part's supply pins: power_in pins, plus a regulator's pins on its input rail (vendor
    symbols often type VIN 'input')."""
    reg = regulators(sch).get(ref) or {}
    vin = reg.get("input_rail")
    out = []
    for net, data in (sch.get("nets") or {}).items():
        if is_ground(net):
            continue
        for p in (data or {}).get("pins") or []:
            r = p.get("component") or p.get("reference") or p.get("ref")
            if r == ref and (str(p.get("pin_type", "")).lower() == "power_in"
                             or (vin and net == vin and VIN_NAME_RE.match(str(p.get("pin_name") or "")))):
                out.append((str(p.get("pin_number", "")), net))
    return sorted(out, key=lambda t: natkey(t[0]))
