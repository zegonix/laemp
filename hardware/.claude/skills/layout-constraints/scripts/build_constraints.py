"""Build <project>/layout/constraints.yaml from the schematic JSON, the board and the per-board rule files.

  python build_constraints.py <board.kicad_pcb> --schematic-json sch.json --layout-dir <project>/layout \
         --out <project>/layout/constraints.yaml

Run with KiCad's bundled Python (pcbnew). Exit 0 = valid file written, 1 = validation errors (nothing
written), 2 = unreadable or malformed input file. Bad datasheet_rules.yaml entries are skipped and listed in the summary.
"""
import argparse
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
from blocks import find_blocks, natkey, rail_nets  # noqa: E402
from flow import flow_order  # noqa: E402
from pcbkit.constraints import Constraints, save_constraints, validate  # noqa: E402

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


class BoardInfo:
    def __init__(self, path):
        self.path = Path(path)
        b = pn.LoadBoard(str(self.path))
        fps = list(b.GetFootprints())
        self.refs = {f.GetReference() for f in fps}
        self.locked = sorted((f.GetReference() for f in fps if f.IsLocked()), key=natkey)
        self.nets = {n.GetNetname() for n in b.GetNetInfo().NetsByNetcode().values() if n.GetNetname()}
        self._pads = {f.GetReference(): {p.GetNumber() for p in f.Pads()} for f in fps}
        self.copper = [b.GetLayerName(i) for i in b.GetEnabledLayers().CuStack()]
        self.stack = board_stack(self.path, self.copper)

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


# ---- build ------------------------------------------------------------------------------------
def build(board, sch, layout_dir):
    """(Constraints, info dict, errors). info feeds the printed summary."""
    layout_dir = Path(layout_dir)
    errors = []
    rules = board_rules.load(layout_dir / "board_rules.yaml")
    rails = rail_nets(sch)
    blocks = find_blocks(sch, board.refs, rails)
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
    near, apart = proximity.rules(blocks, loops, sch, sensitive=rules["sensitive"])

    currents = dict(rules["currents"])
    net_rules = [r for r in widths.net_rules(sch, board.stack, currents, netclass_widths(board.path, board.nets | set(currents)))
                 if r.net in board.nets or r.net in currents]
    pour_nets = {p.net for p in rules["pours"]}
    for r in net_rules:
        r.pour = r.net in pour_nets

    c = Constraints(board=board.path.name, flow=flow, blocks=blocks, loops=loops, nets=net_rules,
                    keep_near=near, keep_apart=apart, layers=rules["layers"], pours=rules["pours"],
                    fixed=sorted(set(rules["fixed"]) | set(board.locked), key=natkey))
    applied, ds_errors = datasheet_rules.apply(c, layout_dir / "datasheet_rules.yaml",
                                               refs=board.refs, pad_ok=board.pad_ok)
    errors += validate(c, board.refs, board.nets)
    info = {"applied": applied, "skipped": ds_errors, "loop_unknown": loops_mod.loops_unknown(blocks, loops)}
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
        lines.append("Loop unknown (pins not identified): " + ", ".join(info["loop_unknown"]))
    lines.append("Net rules (%d): %s" % (len(c.nets), ", ".join(
        "%s %.3f mm" % (n.net, n.min_width_mm) for n in c.nets) or "none"))
    lines.append("TBD currents (net-class width used): " + (", ".join(c.tbd) or "none"))
    lines.append("Keep-near %d, keep-apart %d, pours %d, fixed %d"
                 % (len(c.keep_near), len(c.keep_apart), len(c.pours), len(c.fixed)))
    lines.append("datasheet rules applied: %d, skipped: %d" % (len(info["applied"]), len(info["skipped"])))
    lines += ["  " + a for a in info["applied"]]
    lines += ["  SKIPPED " + s for s in info["skipped"]]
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
