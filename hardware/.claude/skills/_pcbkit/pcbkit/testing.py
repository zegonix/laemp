"""Test fixtures: small synthetic KiCad boards built with pcbnew. All passives are 0603 or larger."""
import json
import sys
from pathlib import Path

import pcbnew as pn

sys.dont_write_bytecode = True

FP_ROOT = Path(r"C:\Program Files\KiCad\10.0\share\kicad\footprints")


def _mm(v):
    return pn.FromMM(v)


def _vec(x, y):
    return pn.VECTOR2I(int(round(_mm(x))), int(round(_mm(y))))


def _netclass(name, track=0.2, clearance=0.2, priority=2147483647):
    return {"bus_width": 12, "clearance": clearance, "diff_pair_gap": 0.25, "diff_pair_via_gap": 0.25,
            "diff_pair_width": 0.2, "line_style": 0, "microvia_diameter": 0.3, "microvia_drill": 0.1,
            "name": name, "priority": priority, "track_width": track, "via_diameter": 0.6, "via_drill": 0.3,
            "wire_width": 6}


def make_board(tmp, size=(50.0, 50.0), layers=2, netclasses=None):
    """Write tmp/proj/proj.kicad_pcb + .kicad_pro. netclasses: {name: {track_width, clearance, nets: [patterns]}}."""
    proj = Path(tmp) / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    classes, patterns = [_netclass("Default")], []
    for i, (name, spec) in enumerate((netclasses or {}).items()):
        classes.append(_netclass(name, spec.get("track_width", 0.2), spec.get("clearance", 0.2), i + 1))
        patterns += [{"netclass": name, "pattern": n} for n in spec.get("nets", [])]
    pro = {"board": {"design_settings": {"rules": {"min_copper_edge_clearance": 0.5}}},
           "meta": {"filename": "proj.kicad_pro", "version": 3},
           "net_settings": {"classes": classes, "meta": {"version": 4}, "netclass_assignments": None,
                            "netclass_patterns": patterns}}
    path = proj / "proj.kicad_pcb"
    b = pn.CreateEmptyBoard()
    b.SetCopperLayerCount(layers)
    w, h = size
    corners = [(0, 0), (w, 0), (w, h), (0, h)]
    for i in range(4):
        s = pn.PCB_SHAPE(b)
        s.SetShape(pn.SHAPE_T_SEGMENT)
        s.SetLayer(pn.Edge_Cuts)
        s.SetWidth(_mm(0.1))
        s.SetStart(_vec(*corners[i]))
        s.SetEnd(_vec(*corners[(i + 1) % 4]))
        b.Add(s)
    pn.SaveBoard(str(path), b)
    (proj / "proj.kicad_pro").write_text(json.dumps(pro, indent=2), encoding="utf-8")   # after SaveBoard, which writes its own
    return path


def _net(b, name):
    n = b.FindNet(name)
    if n is None:
        n = pn.NETINFO_ITEM(b, name)
        b.Add(n)
    return n


def _edit(board, fn):
    pro = Path(board).with_suffix(".kicad_pro")
    keep = pro.read_bytes() if pro.exists() else None   # SaveBoard rewrites the project file; keep ours
    b = pn.LoadBoard(str(board))
    fn(b)
    pn.SaveBoard(str(board), b)
    if keep is not None:
        pro.write_bytes(keep)


def add_fp(board, ref, lib, name, pos, rot=0.0, side="F", nets=None, locked=False):
    def go(b):
        fp = pn.FootprintLoad(str(FP_ROOT / (lib + ".pretty")), name)
        if fp is None:
            raise ValueError("footprint %s:%s not found" % (lib, name))
        fp.SetReference(ref)
        fp.SetValue(name)
        b.Add(fp)
        fp.SetPosition(_vec(*pos))
        if rot:
            fp.SetOrientationDegrees(rot)
        if side == "B":
            fp.Flip(fp.GetPosition(), pn.FLIP_DIRECTION_TOP_BOTTOM)
        for num, net in (nets or {}).items():
            pad = fp.FindPadByNumber(str(num))
            if pad is None:
                raise ValueError("%s has no pad %s" % (ref, num))
            pad.SetNet(_net(b, net))
        fp.SetLocked(bool(locked))
    _edit(board, go)


def add_track(board, net, pts, width, layer="F.Cu"):
    def go(b):
        n = _net(b, net)
        lid = b.GetLayerID(layer)
        for a, c in zip(pts, pts[1:]):
            t = pn.PCB_TRACK(b)
            t.SetStart(_vec(*a))
            t.SetEnd(_vec(*c))
            t.SetWidth(_mm(width))
            t.SetLayer(lid)
            t.SetNet(n)
            b.Add(t)
    _edit(board, go)


def add_zone(board, net, layer, rect, rule_area=False):
    def go(b):
        z = pn.ZONE(b)
        z.SetLayer(b.GetLayerID(layer))
        x0, y0, x1, y1 = rect
        ol = pn.SHAPE_LINE_CHAIN()
        for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            ol.Append(_vec(*p))
        ol.SetClosed(True)
        z.Outline().AddOutline(ol)
        if rule_area:
            z.SetIsRuleArea(True)
            z.SetDoNotAllowZoneFills(True)
            z.SetDoNotAllowTracks(True)
            z.SetDoNotAllowVias(True)
        else:
            z.SetNet(_net(b, net))
        b.Add(z)
    _edit(board, go)


def shoelace(pts):
    """Signed polygon area in mm^2 (positive counter-clockwise)."""
    n = len(pts)
    return 0.5 * sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))


_R, _C = ("Resistor_SMD", "R_0603_1608Metric"), ("Capacitor_SMD", "C_1206_3216Metric")
_C06 = ("Capacitor_SMD", "C_0603_1608Metric")

# ref, value, lib, footprint, pos, rot, {pad: (net, pin_name, pin_type)}, locked
_BOOST = [
    ("U1", "BOOST", "Package_TO_SOT_SMD", "SOT-23-6", (22, 25), 0,
     {"1": ("SW", "SW", "power_out"), "2": ("GND", "GND", "power_in"), "3": ("FB", "FB", "input"),
      "4": ("VIN", "EN", "input"), "5": ("VIN", "VIN", "power_in")}, False),
    ("L1", "4.7uH", "Inductor_SMD", "L_1210_3225Metric", (22, 17), 0,
     {"1": ("VIN", "1", "passive"), "2": ("SW", "2", "passive")}, False),
    ("D1", "SS14", "Diode_SMD", "D_SOD-123", (30, 25), 0,
     {"1": ("VOUT", "K", "passive"), "2": ("SW", "A", "passive")}, False),
    ("C1", "10uF", "Capacitor_SMD", "C_1206_3216Metric", (14, 30), 0,
     {"1": ("VIN", "1", "passive"), "2": ("GND", "2", "passive")}, False),
    ("C2", "22uF", "Capacitor_SMD", "C_1206_3216Metric", (34, 31), 0,
     {"1": ("VOUT", "1", "passive"), "2": ("GND", "2", "passive")}, False),
    ("C3", "100nF", "Capacitor_SMD", "C_0603_1608Metric", (38, 33), 0,
     {"1": ("VOUT", "1", "passive"), "2": ("GND", "2", "passive")}, False),
    ("R1", "100k", "Resistor_SMD", "R_0603_1608Metric", (26, 32), 90,
     {"1": ("VOUT", "1", "passive"), "2": ("FB", "2", "passive")}, False),
    ("R2", "10k", "Resistor_SMD", "R_0603_1608Metric", (26, 36), 90,
     {"1": ("FB", "1", "passive"), "2": ("GND", "2", "passive")}, False),
    ("U2", "MCU", "Package_SO", "SOIC-8_3.9x4.9mm_P1.27mm", (40, 40), 0,
     {"1": ("SIG_A", "PA0", "bidirectional"), "2": ("SIG_B", "PA1", "bidirectional"),
      "3": ("SIG_C", "PA2", "bidirectional"), "4": ("GND", "GND", "power_in"),
      "5": ("SIG_D", "PA3", "bidirectional"), "8": ("VOUT", "VCC", "power_in")}, False),
    ("J1", "VIN", "Connector_PinHeader_2.54mm", "PinHeader_1x02_P2.54mm_Vertical", (5, 22), 0,
     {"1": ("VIN", "1", "passive"), "2": ("GND", "2", "passive")}, True),
]


def boost_fixture(tmp, layers=2):
    """Boost converter board + analyzer-style schematic JSON. Returns (board_path, schematic_json_path)."""
    board = make_board(tmp, (50.0, 50.0), layers,
                       {"Power": {"track_width": 0.5, "clearance": 0.2, "nets": ["VIN", "VOUT", "GND", "SW"]}})
    nets, comps = {}, []
    for ref, val, lib, name, pos, rot, pads, locked in _BOOST:
        add_fp(board, ref, lib, name, pos, rot, "F", {p: v[0] for p, v in pads.items()}, locked)
        comps.append({"reference": ref, "value": val, "footprint": lib + ":" + name,
                      "type": {"U": "ic", "L": "inductor", "D": "diode", "C": "capacitor",
                               "R": "resistor", "J": "connector"}[ref[0]]})
        for p, (net, pname, ptype) in pads.items():
            nets.setdefault(net, {"pins": []})["pins"].append(
                {"component": ref, "pin_number": p, "pin_name": pname, "pin_type": ptype})
    sch = {"components": comps, "nets": nets,
           "subcircuits": [{"center_ic": "U1", "neighbor_components": ["L1", "D1", "C1", "C2", "R1", "R2"]}],
           "findings": [{"detector": "power_regulators", "topology": "boost", "input_rail": "VIN",
                         "output_rail": "VOUT", "inductor": {"reference": "L1"}, "ic": "U1"}]}
    out = Path(tmp) / "proj" / "boost_schematic.json"
    out.write_text(json.dumps(sch, indent=2), encoding="utf-8")
    return board, out