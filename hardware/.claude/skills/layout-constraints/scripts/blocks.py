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


def rail_nets(sch):
    """GND + nets named like power rails or touching >= 8 pins."""
    out = set()
    for name, net in _nets(sch).items():
        if is_ground(name) or RAIL_RE.match(base_name(name)) or len(_pins(net)) >= 8:
            out.add(name)
    return out


def regulators(sch):
    """{ic_ref: finding} for power-regulator findings."""
    regs = {}
    for f in sch.get("findings") or []:
        if not isinstance(f, dict):
            continue
        if "power_regulator" in str(f.get("detector", "")).lower() or "topology" in f:
            ic = f.get("ic") or f.get("reference") or f.get("ref")
            if isinstance(ic, dict):
                ic = _ref(ic)
            if ic:
                regs[ic] = f
    return regs


def _reg_kind(finding):
    t = str(finding.get("topology", "")).lower()
    if "ldo" in t or "linear" in t:
        return "ldo"
    if "boost" in t:
        return "boost"
    if "buck" in t:
        return "buck"
    return None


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


def find_blocks(sch, board_refs, rail_nets):
    types = {_ref(c): str(c.get("type", "")).lower() for c in sch.get("components") or []}
    pnets, pads = _part_nets(sch)
    regs = regulators(sch)
    parts = sorted(set(board_refs), key=natkey)

    anchors = {}
    for r in parts:
        t = types.get(r, "")
        if t in ANCHOR_TYPES or (t == "led" and pads.get(r, 0) >= 4):
            if r in regs and _reg_kind(regs[r]):
                kind = _reg_kind(regs[r])
            elif t == "connector":
                kind = "connector"
            elif t == "led":
                kind = "led"
            elif t in ("module", "ic") and pads.get(r, 0) >= 20:
                kind = "mcu"
            else:
                kind = "ic"
            anchors[r] = kind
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
    for sub in sch.get("subcircuits") or []:
        center = sub.get("center_ic") or sub.get("center") or sub.get("ic")
        if center not in anchors:
            continue
        for m in sub.get("neighbor_components") or []:
            if m in set(parts) and m not in anchors:
                claims.setdefault(m, set()).add(center)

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
    decoup = {}
    for f in sch.get("findings") or []:
        if isinstance(f, dict) and "decoupling" in str(f.get("detector", "")).lower():
            ic = f.get("ic") or f.get("reference") or f.get("ref")
            if isinstance(ic, dict):
                ic = _ref(ic)
            caps = []
            for key in ("caps", "capacitors", "components"):
                for c in f.get(key) or []:
                    caps.append(_ref(c) if isinstance(c, dict) else c)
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
