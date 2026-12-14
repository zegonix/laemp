"""Function-block grouping from the schematic analyzer JSON."""
import re
import sys
from collections import deque

sys.dont_write_bytecode = True

from pcbkit.constraints import Block, Source

ANCHOR_TYPES = {"ic", "module", "connector"}
GROUND_RE = re.compile(r"^[A-Z]?(GND|VSS)[A-Z0-9_]*$|^GROUND$", re.I)
RAIL_RE = re.compile(
    r"^[+-]?(\d+V\d*|V\d+|VCC\w*|VDD\w*|VEE\w*|VBUS|VBAT\w*|VIN\w*|VOUT\w*|VSYS|VREG\w*|VPP|VREF)$"
    r"|^[+-]?\d+(\.\d+)?V$", re.I)
MAX_DEPTH = 3
SOURCE = ("heuristic", "schematic topology")


def natkey(ref):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", ref)]


def base_name(net):
    """Net name without its hierarchical sheet path ('/power/+15V' -> '+15V')."""
    return (net or "").rsplit("/", 1)[-1]


def is_ground(net):
    return bool(GROUND_RE.match(base_name(net)))


def _nets(sch):
    return sch.get("nets") or {}


def _pins(net):
    return (net or {}).get("pins") or []


def _ref(d):
    return d.get("reference") or d.get("ref")


def ref_of(x):
    """A part reference from an analyzer entry: a plain string, or a dict with 'ref' / 'reference' (the real analyzer
    writes {ref, value, type} dicts in subcircuits[].neighbor_components and may write either form elsewhere)."""
    if isinstance(x, dict):
        return x.get("ref") or x.get("reference")
    return x if isinstance(x, str) and x else None


SW_PIN_RE = re.compile(r"^(SW|LX|PH)\d*$", re.I)


def rail_nets(sch):
    """GND + nets named like power rails or touching >= 8 pins."""
    out = set()
    for name, net in _nets(sch).items():
        if is_ground(name) or RAIL_RE.match(base_name(name)) or len(_pins(net)) >= 8:
            out.add(name)
    return out


def regulators(sch):
    """{ic_ref: finding} for power-regulator findings (detector detect_power_regulators; a finding without a detector
    counts when it has a topology). Other detectors that carry a 'topology' key (design observations) are not
    regulators."""
    regs = {}
    for f in sch.get("findings") or []:
        if not isinstance(f, dict):
            continue
        det = str(f.get("detector") or "").lower()
        if "power_regulator" in det or (not det and "topology" in f):
            ic = ref_of(f.get("ic")) or ref_of(f.get("ref")) or ref_of(f.get("reference"))
            if ic:
                regs[ic] = f
    return regs


def _sub_topology(finding):
    pd = finding.get("power_dissipation")
    return str(pd.get("sub_topology") or "").lower() if isinstance(pd, dict) else ""


def is_switching(finding):
    """A switching converter (buck, boost, buck-boost or plain 'switching'), not an LDO or charge pump."""
    t = str(finding.get("topology") or "").lower()
    return any(k in t for k in ("switch", "buck", "boost")) or bool(_sub_topology(finding))


def _pin_nets(sch, ref):
    out = []
    for net, data in _nets(sch).items():
        for p in _pins(data):
            if (p.get("component") or p.get("reference") or p.get("ref")) == ref:
                out.append((str(p.get("pin_name") or ""), net))
    return out


def reg_kind(finding, sch):
    """'ldo', 'buck', 'boost' or None. The real analyzer writes topology 'switching' for both converter kinds; the
    kind is the topology when it names one, else power_dissipation.sub_topology, else derived from the inductor: a
    terminal on the regulator's input_rail makes a boost, one on its output_rail a buck. Buck-boost / inverting and
    anything undecidable give None (the block stays 'ic' and, when switching, is listed in loops_unknown)."""
    t = str(finding.get("topology") or "").lower()
    if "ldo" in t or "linear" in t:
        return "ldo"
    for text in (t, _sub_topology(finding)):
        if "buck-boost" in text or "buck_boost" in text or "sepic" in text or "invert" in text:
            return None
        if "boost" in text:
            return "boost"
        if "buck" in text:
            return "buck"
    if not is_switching(finding):
        return None
    coil = ref_of(finding.get("inductor"))
    nets = {n for _nm, n in _pin_nets(sch, coil)} if coil else set()
    if finding.get("input_rail") and finding["input_rail"] in nets:
        return "boost"
    if finding.get("output_rail") and finding["output_rail"] in nets:
        return "buck"
    return None


def switching_refs(sch):
    """Refs of the switching regulators in the analyzer findings."""
    return {r for r, f in regulators(sch).items() if is_switching(f)}


def _part_nets(sch):
    """{ref: {net: pin count}} and {ref: pad count}."""
    by_ref, pads = {}, {}
    for net, data in _nets(sch).items():
        for p in _pins(data):
            r = p.get("component") or p.get("reference") or p.get("ref")
            if not r:
                continue
            by_ref.setdefault(r, {})
            by_ref[r][net] = by_ref[r].get(net, 0) + 1
            pads[r] = pads.get(r, 0) + 1
    return by_ref, pads


def find_blocks(sch, board_refs, rail_nets, kinds=None):
    """One block per anchor part plus 'misc'. kinds: {anchor ref: kind} overrides (board_rules `kinds:`), applied
    before the members are assigned."""
    kinds = kinds or {}
    types = {_ref(c): str(c.get("type", "")).lower() for c in sch.get("components") or []}
    pnets, pads = _part_nets(sch)
    regs = regulators(sch)
    parts = sorted(set(board_refs), key=natkey)

    anchors = {}
    for r in parts:
        t = types.get(r, "")
        if t in ANCHOR_TYPES or (t == "led" and pads.get(r, 0) >= 4):
            if r in regs and reg_kind(regs[r], sch):
                kind = reg_kind(regs[r], sch)
            elif t == "connector":
                kind = "connector"
            elif t == "led":
                kind = "led"
            elif t in ("module", "ic") and pads.get(r, 0) >= 20:
                kind = "mcu"
            else:
                kind = "ic"
            anchors[r] = kinds.get(r, kind)
    anchor_list = sorted(anchors, key=natkey)

    def signal(r):
        return {n for n in pnets.get(r, {}) if n not in rail_nets}

    # adjacency of parts over non-rail nets
    on_net = {}
    for r in parts:
        for n in signal(r):
            on_net.setdefault(n, set()).add(r)

    def shared(a, b):
        return len(signal(a) & signal(b))

    def dists(anchor):
        d = {anchor: 0}
        q = deque([anchor])
        while q:
            cur = q.popleft()
            if d[cur] >= MAX_DEPTH or (cur != anchor and cur in anchors):
                continue
            for n in signal(cur):
                for nb in on_net[n]:
                    if nb not in d:
                        d[nb] = d[cur] + 1
                        q.append(nb)
        return d

    dist = {a: dists(a) for a in anchor_list}

    # subcircuit seeds
    claims = {}
    part_set = set(parts)
    for sub in sch.get("subcircuits") or []:
        if not isinstance(sub, dict):
            continue
        center = ref_of(sub.get("center_ic")) or ref_of(sub.get("center")) or ref_of(sub.get("ic"))
        if center not in anchors:
            continue
        for m in (ref_of(x) for x in sub.get("neighbor_components") or []):
            if m in part_set and m not in anchors:
                claims.setdefault(m, set()).add(center)
    # a boost's hot loop runs through the output diode into the output cap; the cap sits on the diode's far net, two
    # hops from the IC, and is often closer to the load (an LED, a connector): claim the diode, and the output caps
    # when the subcircuit gave the block none
    for a, kind in anchors.items():
        if kind != "boost":
            continue
        sw = {n for nm, n in _pin_nets(sch, a) if SW_PIN_RE.match(nm)}
        sw |= {regs[a]["sw_net"]} if a in regs and regs[a].get("sw_net") else set()
        for d in parts:
            if types.get(d) != "diode" or d in anchors or not sw & set(pnets.get(d, {})):
                continue
            claims.setdefault(d, set()).add(a)
            for far in set(pnets.get(d, {})) - sw:
                if is_ground(far):
                    continue
                caps = [cap for cap in parts
                        if types.get(cap) == "capacitor" and cap not in anchors and far in pnets.get(cap, {})
                        and len(pnets[cap]) == 2 and any(is_ground(n) for n in pnets[cap])]
                if not any(a in claims.get(cap, ()) for cap in caps):
                    for cap in caps:
                        claims.setdefault(cap, set()).add(a)

    owner = {}
    for m, cands in claims.items():
        owner[m] = min(cands, key=lambda a: (-shared(m, a), dist[a].get(m, 99), natkey(a)))

    for r in parts:
        if r in anchors or r in owner:
            continue
        cands = [a for a in anchor_list if r in dist[a]]
        if cands:
            owner[r] = min(cands, key=lambda a: (dist[a][r], -shared(r, a), natkey(a)))

    # rail-only passives (every pin on a rail net): findings, then power_in anchor, then misc
    power_in = {}
    for net, data in _nets(sch).items():
        for p in _pins(data):
            if str(p.get("pin_type", "")).lower() == "power_in":
                r = p.get("component") or p.get("reference") or p.get("ref")
                power_in.setdefault(net, set()).add(r)
    # a regulator is supplied from its input rail even when its symbol types the VIN pins 'input'
    for r, f in regs.items():
        if f.get("input_rail"):
            power_in.setdefault(f["input_rail"], set()).add(r)
    decoup = {}
    for f in sch.get("findings") or []:
        if isinstance(f, dict) and "decoupling" in str(f.get("detector", "")).lower():
            ic = ref_of(f.get("ic")) or ref_of(f.get("reference")) or ref_of(f.get("ref"))
            caps = []
            for key in ("caps", "capacitors", "components"):
                for c in f.get(key) or []:
                    caps.append(ref_of(c))
            for c in caps:
                if ic in anchors:
                    decoup.setdefault(c, ic)
    rr_blocks, turn = set(), 0
    for r in parts:
        if r in anchors or r in owner:
            continue
        nets = pnets.get(r, {})
        if not nets or any(n not in rail_nets for n in nets):
            continue
        if r in decoup:
            owner[r] = decoup[r]
            continue
        cands = sorted({a for n in nets if not is_ground(n) for a in power_in.get(n, ())
                        if a in anchors}, key=natkey)
        if len(cands) == 1:
            owner[r] = cands[0]
        elif cands:
            owner[r] = cands[turn % len(cands)]
            turn += 1
            rr_blocks.add(owner[r])
    groups = {a: [] for a in anchor_list}
    misc = []
    for r in parts:
        if r in anchors:
            continue
        (groups[owner[r]] if r in owner else misc).append(r)

    src = Source(*SOURCE)
    blocks = [Block(id=a, kind=anchors[a], anchor=a, members=sorted(groups[a], key=natkey),
                    side=None,
                    source=Source("heuristic", "heuristic: rail-only part") if a in rr_blocks else src)
              for a in anchor_list]
    if misc:
        blocks.append(Block(id="misc", kind="misc", anchor=misc[0], members=misc[1:],
                            side=None, source=src))
    return blocks
