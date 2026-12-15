"""Keep-near (decoupling, feedback) and keep-apart (switching node vs sensitive parts) rules."""
import re
import sys

sys.dont_write_bytecode = True

from blocks import is_ground, natkey, regulators
from loops import comp_types, comp_values, pin_table
from pcbkit.constraints import KeepApart, KeepNear, Source

DECOUPLING_MM = 2.0
FEEDBACK_MM = 3.0
APART_MM = 5.0
FB_RE = re.compile(r"^(FB|VFB|ADJ)\d*$", re.I)
VIN_NAME_RE = re.compile(r"^(P?VIN|IN|VI|VCC|VDD)\d*$", re.I)


def _src(text):
    return Source("heuristic", text)


_UNIT = {"p": 1e-12, "P": 1e-12, "n": 1e-9, "N": 1e-9, "u": 1e-6, "U": 1e-6, "µ": 1e-6, "μ": 1e-6,
         "m": 1e-3}
_CAP_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*([pPnNuUµμm])?(\d+)?\s*(F)?(?![A-Za-z])")


def cap_farads(value):
    """Capacitance of a value text in farads ('2.2uF', '100nF', '4u7', '47uF 50V', '0.1 uF'); None if unknown.
    A bare number without unit and without 'F' is unknown."""
    m = _CAP_RE.match(str(value or ""))
    if not m or (m.group(2) is None and m.group(4) is None):
        return None
    num = float(m.group(1).replace(",", "."))
    if m.group(3):                                       # RKM: 4u7 = 4.7 u
        num = float("%s.%s" % (m.group(1).split(".")[0].split(",")[0], m.group(3)))
    return num * (_UNIT[m.group(2)] if m.group(2) else 1.0)


def rules(blocks, loops, sch, sensitive=(), bodies=None):
    """(keep_near, keep_apart). sensitive: extra refs treated like MCU blocks (user-named). bodies: {ref: longer side
    (mm) of the courtyard bounding box}, used for the bulk-cap limits.

    Decoupling: a cap between a supply rail of the anchor and ground is kept near the anchor's supply pads on that
    rail (`to_pads`: the nearest of them counts). Per anchor and rail the smallest capacitance (the HF bypass; with
    unknown or equal values the smallest body) keeps DECOUPLING_MM; every other cap on that rail gets
    DECOUPLING_MM + half the longer side of its courtyard bbox (a big electrolytic cannot sit 2 mm from the pin)."""
    pins, types, values = pin_table(sch), comp_types(sch), comp_values(sch)
    bodies = bodies or {}
    near, apart = [], []
    for b in blocks:
        if b.kind == "misc":
            continue
        first = len(near)
        ic = pins.get(b.anchor, [])
        supply = {}                       # net -> supply pads of the anchor on it
        for num, net in _supply_pins(sch, b.anchor):
            supply.setdefault(net, []).append(num)
        fb = next(((n, net) for n, nm, net in ic if FB_RE.match(nm)), None)
        caps = {}                         # rail -> [cap refs]
        for m in sorted(b.members, key=natkey):
            mp = pins.get(m, [])
            if types.get(m) == "capacitor" and len(mp) == 2:
                for _n, _nm, net in mp:
                    other = [x for x in mp if x[2] != net]
                    if net in supply and other and is_ground(other[0][2]):
                        caps.setdefault(net, []).append(m)
            if fb and types.get(m) == "resistor" and any(net == fb[1] for _n, _nm, net in mp):
                near.append(KeepNear(m, b.anchor, fb[0], FEEDBACK_MM,
                                     _src("heuristic: feedback divider close to FB pin")))
        for net, refs in caps.items():
            pads = supply[net]
            inf = float("inf")
            hf = min(refs, key=lambda r: (cap_farads(values.get(r)) if cap_farads(values.get(r)) is not None else inf,
                                          bodies.get(r, inf), natkey(r)))
            for m in refs:
                if m == hf or m not in bodies:
                    mx, text = DECOUPLING_MM, "heuristic: decoupling cap close to supply pin"
                    if m == hf and len(refs) > 1:
                        text += " (HF bypass: smallest cap on %s)" % net
                else:
                    mx = round(DECOUPLING_MM + 0.5 * bodies[m], 2)
                    text = "heuristic: bulk cap: %g + half its body (%.2f mm)" % (DECOUPLING_MM, bodies[m])
                near.append(KeepNear(m, b.anchor, pads[0], mx, _src(text), list(pads) if len(pads) > 1 else None))
        near[first:] = sorted(near[first:], key=lambda k: natkey(k.ref))     # member order, as before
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
