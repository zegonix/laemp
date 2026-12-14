"""Switching hot loops of buck and boost converters, as ordered pad lists."""
import re
import sys

sys.dont_write_bytecode = True

from blocks import _ref, is_ground, natkey
from pcbkit.constraints import Loop, Source

MAX_AREA_MM2 = 30
MAX_SW_LEN_MM = 5
SOURCE = ("heuristic", "default switching-loop limit, no datasheet value")

SW_RE = re.compile(r"^(SW|LX)\d*$", re.I)
VIN_RE = re.compile(r"^(VIN|IN|VI)\d*$", re.I)
VOUT_RE = re.compile(r"^(VOUT|OUT|VO)\d*$", re.I)
GND_RE = re.compile(r"^(PGND|GND)\d*$", re.I)
_UNITS = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1.0}


def pin_table(sch):
    """{ref: [(pin_number, pin_name, net)]} from the analyzer nets."""
    out = {}
    for net, data in (sch.get("nets") or {}).items():
        for p in (data or {}).get("pins") or []:
            ref = p.get("component") or p.get("reference") or p.get("ref")
            if ref:
                out.setdefault(ref, []).append(
                    (str(p.get("pin_number", "")), str(p.get("pin_name", "")), net))
    for pins in out.values():
        pins.sort(key=lambda t: natkey(t[0]))
    return out


def comp_types(sch):
    return {_ref(c): str(c.get("type", "")).lower() for c in sch.get("components") or []}


def comp_values(sch):
    return {_ref(c): str(c.get("value", "")) for c in sch.get("components") or []}


def farads(text):
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([pnuµm]?)F?\b", text or "", re.I)
    if not m:
        return float("inf")
    return float(m.group(1)) * _UNITS[m.group(2).lower().replace("µ", "u")]


def find_pin(pins, regex, prefer=None):
    """First pin of one IC whose name matches regex. prefer: a regex tried first."""
    for rx in ([prefer] if prefer else []) + [regex]:
        for num, name, net in pins:
            if rx.match(name):
                return num, net
    return None


def rail_cap(cands, pins, rail):
    """Capacitor between rail and ground: (ref, plus_pad, minus_pad); smallest value when tied."""
    best = None
    for ref, value in cands:
        plus = [n for n, _nm, net in pins.get(ref, []) if net == rail]
        minus = [n for n, _nm, net in pins.get(ref, []) if is_ground(net)]
        if len(pins.get(ref, [])) != 2 or not plus or not minus:
            continue
        key = (value, natkey(ref))
        if best is None or key < best[0]:
            best = (key, (ref, plus[0], minus[0]))
    return best[1] if best else None


def _loop(block, sch, pins, types, values):
    a = block.anchor
    ic = pins.get(a, [])
    sw = find_pin(ic, SW_RE)
    gnd = find_pin(ic, GND_RE, prefer=re.compile(r"^PGND\d*$", re.I))
    if not sw:
        return None
    sw_net = sw[1]
    members = [m for m in block.members if types.get(m) == "capacitor"]
    cands = [(m, farads(values.get(m))) for m in members]
    diode = next((m for m in block.members if types.get(m) == "diode"
                  and any(net == sw_net for _n, _nm, net in pins.get(m, []))), None)
    d_sw = d_other = None
    if diode:
        dp = pins[diode]
        d_sw = next(n for n, _nm, net in dp if net == sw_net)
        d_other = next((n for n, _nm, net in dp if n != d_sw), None)
        if d_other is None:
            return None
    pads = None
    if block.kind == "boost":
        if not gnd:
            return None
        if diode:
            rail = next(net for n, _nm, net in pins[diode] if n == d_other)
            cap = rail_cap(cands, pins, rail)
            if cap:
                pads = [(a, sw[0]), (diode, d_sw), (diode, d_other), (cap[0], cap[1]),
                        (cap[0], cap[2]), (a, gnd[0])]
        else:
            vout = find_pin(ic, VOUT_RE)
            cap = rail_cap(cands, pins, vout[1]) if vout else None
            if cap:
                pads = [(a, sw[0]), (a, vout[0]), (cap[0], cap[1]), (cap[0], cap[2]), (a, gnd[0])]
    elif block.kind == "buck":
        vin = find_pin(ic, VIN_RE)
        cap = rail_cap(cands, pins, vin[1]) if vin else None
        if cap and diode:
            pads = [(cap[0], cap[1]), (a, vin[0]), (a, sw[0]), (diode, d_sw), (diode, d_other),
                    (cap[0], cap[2])]
        elif cap and not diode and gnd:
            pads = [(cap[0], cap[1]), (a, vin[0]), (a, gnd[0]), (cap[0], cap[2])]
    if not pads:
        return None
    return Loop(id=a + "_loop", block=block.id, pads=pads, max_area_mm2=MAX_AREA_MM2,
                sw_net=sw_net, max_sw_len_mm=MAX_SW_LEN_MM, source=Source(*SOURCE))


def find_loops(blocks, sch):
    """One hot loop per buck/boost block whose pins can all be identified."""
    pins, types, values = pin_table(sch), comp_types(sch), comp_values(sch)
    out = []
    for b in blocks:
        if b.kind in ("buck", "boost"):
            lp = _loop(b, sch, pins, types, values)
            if lp:
                out.append(lp)
    return out


def loops_unknown(blocks, loops):
    """Ids of converter blocks for which no loop could be built."""
    have = {lp.block for lp in loops}
    return [b.id for b in blocks if b.kind in ("buck", "boost") and b.id not in have]
