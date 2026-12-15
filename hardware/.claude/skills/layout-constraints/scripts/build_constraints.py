"""Build <project>/layout/constraints.yaml from the schematic JSON, the board and the per-board rule files.

  python build_constraints.py <board.kicad_pcb> --schematic-json sch.json --layout-dir <project>/layout \
         --out <project>/layout/constraints.yaml

Run with KiCad's bundled Python (pcbnew). Exit 0 = valid file written, 1 = validation errors (nothing
written), 2 = unreadable or malformed input file. Bad datasheet_rules.yaml entries are skipped and listed in the summary.
"""
import argparse
import copy
import fnmatch
import json
import re
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True
_SKILLS = Path(__file__).resolve().parents[2]
for _p in (Path(__file__).resolve().parent, _SKILLS / "_pcbkit", _SKILLS / "kicad-route-cleanup" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import board_rules  # noqa: E402
import datasheet_rules  # noqa: E402
import loops as loops_mod  # noqa: E402
import pcbnew as pn  # noqa: E402
import proximity  # noqa: E402
import rc_common  # noqa: E402
import widths  # noqa: E402
from blocks import find_blocks, is_ground, natkey, rail_nets  # noqa: E402
from flow import flow_order  # noqa: E402
from pcbkit.constraints import Constraints, pad_table, save_constraints, validate  # noqa: E402

OUTER_UM, INNER_UM = 35.0, 15.0


# ---- board reading -----------------------------------------------------------------------------
def _children(text, start):
    """Top-level '(...)' children of the s-expression whose opening paren is at text[start]."""
    out, depth, i, quote = [], 0, start, False
    child = None
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == '"':
                quote = False
        elif ch == '"':
            quote = True
        elif ch == "(":
            depth += 1
            if depth == 2:
                child = i
        elif ch == ")":
            if depth == 2:
                out.append(text[child:i + 1])
            depth -= 1
            if depth == 0:
                break
        i += 1
    return out


def stack_from_text(text):
    """{copper layer: thickness um} from the board's (stackup ...) block, or None when absent."""
    m = re.search(r"\(stackup\b", text)
    if not m:
        return None
    stack = {}
    for ch in _children(text, m.start()):
        if not ch.startswith("(layer"):
            continue
        name = re.match(r'\(layer\s+"([^"]+)"', ch)
        if not name or not re.search(r'\(type\s+"copper"\)', ch):
            continue
        th = re.search(r"\(thickness\s+([0-9.]+)\)", ch)
        stack[name.group(1)] = float(th.group(1)) * 1000.0 if th else None
    return stack or None


def default_stack(layers):
    return {ly: (OUTER_UM if i in (0, len(layers) - 1) else INNER_UM) for i, ly in enumerate(layers)}


def board_stack(board_path, copper_layers):
    """Copper layer -> um: from the stackup text when present, else 35 um outer / 15 um inner."""
    base = default_stack(copper_layers)
    from_text = stack_from_text(Path(board_path).read_text(encoding="utf-8", errors="replace"))
    if not from_text:
        return base
    names = list(from_text) if all(n in from_text for n in copper_layers) else copper_layers
    return {n: (from_text.get(n) or base.get(n, INNER_UM)) for n in names}


def body_mm(fp):
    """Longer side (mm) of the footprint's courtyard bounding box; the footprint's bounding box (no text) when it has
    no courtyard."""
    lay = pn.B_CrtYd if fp.GetLayer() == pn.B_Cu else pn.F_CrtYd
    cy = fp.GetCourtyard(lay)
    bb = cy.BBox() if cy.OutlineCount() else fp.GetBoundingBox(False)
    return round(max(pn.ToMM(bb.GetWidth()), pn.ToMM(bb.GetHeight())), 3)


class BoardInfo:
    def __init__(self, path):
        self.path = Path(path)
        b = pn.LoadBoard(str(self.path))
        fps = list(b.GetFootprints())
        self.refs = {f.GetReference() for f in fps}
        self.locked = sorted((f.GetReference() for f in fps if f.IsLocked()), key=natkey)
        self.nets = {n.GetNetname() for n in b.GetNetInfo().NetsByNetcode().values() if n.GetNetname()}
        self._pads = pad_table(fps)
        self.padnet = {(f.GetReference(), str(p.GetNumber())): p.GetNetname() for f in fps for p in f.Pads()
                       if p.GetNetname()}
        self.copper = [b.GetLayerName(i) for i in b.GetEnabledLayers().CuStack()]
        self.stack = board_stack(self.path, self.copper)
        self.bodies = {f.GetReference(): body_mm(f) for f in fps}       # bulk-cap keep-near limits

    def pad_ok(self, ref, pad):
        return str(pad) in self._pads.get(ref, ())


def netclass_widths(board_path, nets):
    """{net: net-class track width mm} from the project's .kicad_pro (as layout-gate's GateCtx does)."""
    classes, _edge = rc_common.load_rules(str(board_path))
    exact, pats = {}, []
    pro = Path(board_path).with_suffix(".kicad_pro")
    if pro.is_file():
        ns = json.loads(pro.read_text(encoding="utf-8")).get("net_settings", {})
        for k, v in (ns.get("netclass_assignments") or {}).items():
            exact[k] = v[0] if isinstance(v, list) and v else v
        pats = [(p["pattern"], p["netclass"]) for p in ns.get("netclass_patterns") or []]

    def cls(net):
        if net in exact:
            return exact[net]
        return next((c for pat, c in pats if fnmatch.fnmatchcase(net, pat)), "Default")

    return {n: float((classes.get(cls(n)) or classes["Default"]).get("track_width") or 0.2) for n in nets}


# ---- analyzer JSON -> board names ---------------------------------------------------------------
_NET_KEYS = ("input_rail", "output_rail", "sw_net", "fb_net", "rail", "net")


def _pin_ref(p):
    return p.get("component") or p.get("reference") or p.get("ref")


class NetMap:
    """Analyzer net name -> board net name, from the board nets the analyzer net's pins (ref, pin number) sit on.
    The analyzer names unnamed nets '__unnamed_<n>' and drops sheet paths ('LED_RED+' where the board has
    '/power/LED_RED+'). Nothing is guessed:
      tr        {analyzer net: board net} for nets whose board pins all sit on one board net
      split     [error text] for analyzer nets whose pins land on more than one board net
      unmapped  analyzer nets with component pins none of which is on a board pad with a net
      notes     ignored pins (part not on the board, pad missing or without a net), pinless nets"""

    def __init__(self, sch, padnet, board_refs, board_pads):
        self.tr, self.split, self.unmapped, self.notes = {}, [], [], []
        self.pins = {}                                   # analyzer net -> {(ref, pin number)}
        for name, data in (sch.get("nets") or {}).items():
            hits, ignored = {}, []
            pins = [(_pin_ref(p), str(p.get("pin_number", ""))) for p in (data or {}).get("pins") or []]
            pins = [(r, n) for r, n in pins if r and not r.startswith("#")]       # power symbols are not parts
            self.pins[name] = set(pins)
            for ref, num in pins:
                if ref not in board_refs:
                    ignored.append("%s.%s (%s is not on the board)" % (ref, num, ref))
                elif num not in board_pads.get(ref, ()):
                    ignored.append("%s.%s (no such pad on the board)" % (ref, num))
                elif not padnet.get((ref, num)):
                    ignored.append("%s.%s (the board pad has no net)" % (ref, num))
                else:
                    hits.setdefault(padnet[(ref, num)], []).append("%s.%s" % (ref, num))
            if ignored:
                self.notes.append("analyzer net %s: pins ignored for the board-net match: %s"
                                  % (name, ", ".join(ignored)))
            if len(hits) > 1:
                self.split.append("analyzer net %s lands on %d board nets: %s" % (name, len(hits), "; ".join(
                    "%s (%s)" % (bn, ", ".join(ps)) for bn, ps in sorted(hits.items()))))
            elif hits:
                self.tr[name] = next(iter(hits))
            elif pins:
                self.unmapped.append(name)
            else:
                self.notes.append("analyzer net %s has no part pins (power symbols only)" % name)

    def merged(self):
        """{board net: [analyzer nets]} for board nets that two or more analyzer nets map to."""
        inv = {}
        for a, b in self.tr.items():
            inv.setdefault(b, []).append(a)
        return {b: sorted(a) for b, a in inv.items() if len(a) > 1}


def net_dependencies(sch, nm, c, pours, currents):
    """{analyzer net: [generated rule that depends on it]}, from the original analyzer JSON: regulator rails, switch
    and feedback nets, decoupling rails, power-rail net rules, loop pads and switch nodes, keep-near target pads,
    pours."""
    deps = {}

    def add(net, what):
        deps.setdefault(net, []).append(what)
    for f in sch.get("findings") or []:
        if isinstance(f, dict):
            for k in _NET_KEYS:
                if isinstance(f.get(k), str) and f[k] in nm.pins:
                    add(f[k], "%s %s" % (f.get("ref") or f.get("detector") or "finding", k))
    for a in rail_nets(sch):
        if a in nm.pins and not is_ground(a):
            add(a, "net rule (power rail)")
    for a, b in nm.tr.items():
        if b in currents:
            add(a, "net rule (currents: %s)" % b)
    for a, pins in nm.pins.items():
        for lp in c.loops:
            add_pads = ["%s.%s" % rp for rp in lp.pads if tuple(rp) in pins]
            if add_pads:
                add(a, "loop %s pads %s" % (lp.id, ", ".join(add_pads)))
            if lp.sw_net == a:
                add(a, "loop %s sw_net" % lp.id)
        for k in c.keep_near:
            if any((k.to_ref, p) in pins for p in k.target_pads()):
                add(a, "keep-near %s -> %s" % (k.ref, k.target_label()))
        if a in {p.net for p in pours}:
            add(a, "pour %s" % a)
    return deps


def mapping_problems(nm, deps):
    """(errors, notes) of the net mapping: split nets; merges where two or more of the merged analyzer nets carry
    rules; unmapped nets a rule depends on. Merges and unmapped nets without dependent rules are notes."""
    errors, notes = list(nm.split), list(nm.notes)
    for b, srcs in sorted(nm.merged().items()):
        ruled = [a for a in srcs if deps.get(a)]
        text = "analyzer nets %s all map to board net %s" % (", ".join(srcs), b)
        if len(ruled) >= 2:
            errors.append(text + "; rules depend on " + "; ".join("%s (%s)" % (a, ", ".join(deps[a])) for a in ruled))
        else:
            notes.append(text + " (merged)")
    for a in sorted(nm.unmapped):
        if deps.get(a):
            errors.append("analyzer net %s is on no board pad, but these rules depend on it: %s"
                          % (a, ", ".join(deps[a])))
        else:
            notes.append("analyzer net %s is on no board pad (no rule depends on it)" % a)
    return errors, notes


def normalize_sch(sch, tr):
    """A copy of the analyzer JSON with board net names (`tr`) everywhere a net is named (nets, regulator rails and
    switch nodes, decoupling rails). Nets without a mapping keep their name."""
    sch = copy.deepcopy(sch)
    nets = {}
    for name, data in (sch.get("nets") or {}).items():
        new = tr.get(name, name)
        if new in nets:                                     # two analyzer nets on one board net: merge the pins
            nets[new] = dict(nets[new], pins=list(nets[new].get("pins") or []) + list((data or {}).get("pins") or []))
        else:
            nets[new] = data
    sch["nets"] = nets
    for f in sch.get("findings") or []:
        if isinstance(f, dict):
            for k in _NET_KEYS:
                if isinstance(f.get(k), str) and f[k] in tr:
                    f[k] = tr[f[k]]
    return sch


# ---- build ------------------------------------------------------------------------------------
def build(board, sch, layout_dir):
    """(Constraints, info dict, errors). info feeds the printed summary."""
    layout_dir = Path(layout_dir)
    errors = []
    rules = board_rules.load(layout_dir / "board_rules.yaml")
    sch0 = sch
    nm = NetMap(sch0, board.padnet, board.refs, board._pads)
    sch = normalize_sch(sch0, nm.tr)
    rails = rail_nets(sch)
    kinds = rules["kinds"]
    errors += ["board_rules kinds: block '%s' kind must be one of %s, got %r" % (k, ", ".join(board_rules.KINDS), v)
               for k, v in kinds.items() if v not in board_rules.KINDS]
    blocks = find_blocks(sch, board.refs, rails, kinds={k: v for k, v in kinds.items() if v in board_rules.KINDS})
    errors += ["board_rules kinds: unknown block '%s'" % k for k in kinds if k not in {b.id for b in blocks}]
    for b in blocks:
        if b.id in rules["sides"]:
            b.side = rules["sides"][b.id]
    for bid in rules["sides"]:
        if bid not in {b.id for b in blocks}:
            errors.append("board_rules sides: unknown block '%s'" % bid)
    block_ids = {b.id for b in blocks}
    for p in rules["pours"]:
        errors += ["board_rules pour %s: unknown block '%s' in feeds_blocks" % (p.net, x)
                   for x in p.feeds_blocks if x not in block_ids]

    copper = set(board.copper)
    for p in rules["pours"]:
        errors += ["board_rules pour %s: layer '%s' is not a copper layer of the board" % (p.net, ly)
                   for ly in p.layers if ly not in copper]
    errors += ["board_rules layers: layer '%s' is not a copper layer of the board" % lr.layer
               for lr in rules["layers"] if lr.layer not in copper]
    errors += ["board_rules sides: block '%s' side must be F or B, got %r" % (k, v)
               for k, v in rules["sides"].items() if v not in ("F", "B")]

    flow = flow_order(blocks, sch)
    loops = loops_mod.find_loops(blocks, sch)
    user_loops = rules["loops"]
    errors += ["board_rules loop %s: unknown block '%s'" % (lp.id, lp.block) for lp in user_loops
               if lp.block not in block_ids]
    ids = [lp.id for lp in user_loops]
    errors += ["board_rules loops: id '%s' used twice" % i for i in sorted({i for i in ids if ids.count(i) > 1})]
    user_blocks = {lp.block for lp in user_loops}
    loops = [lp for lp in loops if lp.block not in user_blocks] + list(user_loops)   # the user's loop wins
    not_switching = {k for k, v in kinds.items() if v not in ("buck", "boost")}
    unknown = loops_mod.loops_unknown(blocks, loops, sch, not_switching)
    near, apart = proximity.rules(blocks, loops, sch, sensitive=rules["sensitive"], bodies=board.bodies)

    currents = dict(rules["currents"])
    net_rules = [r for r in widths.net_rules(sch, board.stack, currents, netclass_widths(board.path, board.nets | set(currents)))
                 if r.net in board.nets or r.net in currents]
    pour_nets = {p.net for p in rules["pours"]}
    for r in net_rules:
        r.pour = r.net in pour_nets

    c = Constraints(board=board.path.name, flow=flow, blocks=blocks, loops=loops, nets=net_rules,
                    keep_near=near, keep_apart=apart, layers=rules["layers"], pours=rules["pours"],
                    fixed=sorted(set(rules["fixed"]) | set(board.locked), key=natkey), loops_unknown=unknown)
    applied, ds_errors = datasheet_rules.apply(c, layout_dir / "datasheet_rules.yaml",
                                               refs=board.refs, pad_ok=board.pad_ok)
    errors += validate(c, board.refs, board.nets, board._pads)
    map_errors, map_notes = mapping_problems(nm, net_dependencies(sch0, nm, c, rules["pours"], currents))
    errors = map_errors + errors
    info = {"applied": applied, "skipped": ds_errors, "loop_unknown": unknown, "net_notes": map_notes}
    return c, info, errors


def summary(c, info):
    lines = ["Blocks (%d), in flow order:" % len(c.blocks)]
    by = {b.id: b for b in c.blocks}
    for bid in c.flow:
        b = by.get(bid)
        if b:
            lines.append("  %s (%s): %d members" % (b.id, b.kind, len(b.members)))
    lines.append("Loops (%d): %s" % (len(c.loops), ", ".join(
        "%s <= %g mm2" % (lp.id, lp.max_area_mm2) for lp in c.loops) or "none"))
    if info["loop_unknown"]:
        lines.append("Loop unknown (switching regulator without a loop rule; the gate fails on each until "
                     "board_rules `loops:` or `kinds:` resolves it): " + ", ".join(info["loop_unknown"]))
    lines.append("Net rules (%d): %s" % (len(c.nets), ", ".join(
        "%s %.3f mm" % (n.net, n.min_width_mm) for n in c.nets) or "none"))
    lines.append("TBD currents (net-class width used): " + (", ".join(c.tbd) or "none"))
    lines.append("Keep-near %d, keep-apart %d, pours %d, fixed %d"
                 % (len(c.keep_near), len(c.keep_apart), len(c.pours), len(c.fixed)))
    lines += ["  keep-near %s -> %s <= %g mm (%s)" % (k.ref, k.target_label(), k.max_mm, k.source.ref if k.source else "")
              for k in c.keep_near]
    lines.append("datasheet rules applied: %d, skipped: %d" % (len(info["applied"]), len(info["skipped"])))
    lines += ["  " + a for a in info["applied"]]
    lines += ["  SKIPPED " + s for s in info["skipped"]]
    notes = info.get("net_notes") or []
    if notes:
        lines.append("Analyzer -> board net notes (%d):" % len(notes))
        lines += ["  " + n for n in notes]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board")
    ap.add_argument("--schematic-json", required=True)
    ap.add_argument("--layout-dir", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        sch = json.loads(Path(a.schematic_json).read_text(encoding="utf-8"))
        board = BoardInfo(a.board)
        c, info, errors = build(board, sch, a.layout_dir)
    except (OSError, ValueError, TypeError) as ex:
        print("error: %s" % ex)
        return 2
    if errors:
        print("constraints NOT written; %d error(s):" % len(errors))
        for e in errors:
            print("  " + e)
        return 1
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if out.is_file():
        backup = out.with_name(out.name + ".bak")
        shutil.copy2(out, backup)
    save_constraints(c, a.out)
    print(summary(c, info))
    if backup:
        print("previous constraints saved as %s" % backup)
    print("wrote %s" % a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
