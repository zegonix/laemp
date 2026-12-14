"""The real analyzer JSON shape (final review C1, C2): dict neighbor_components, topology 'switching', regulator
findings keyed 'ref', 'inductor' as a string, sub_topology only sometimes, analyzer net names that differ from the
board's (unnamed nets, sheet paths)."""
import _paths  # noqa: F401
import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

import build_constraints  # noqa: E402
from blocks import find_blocks, rail_nets, reg_kind  # noqa: E402
from loops import find_loops, loops_unknown  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import load_constraints  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "real_shape_sch.json"
POS = {"J1": (4, 10), "J2": (55, 10), "J3": (55, 30), "U1": (15, 15), "U2": (40, 20), "C1": (10, 22),
       "C2": (14, 26), "C3": (20, 10), "C4": (26, 18), "C5": (34, 28), "C6": (48, 14), "C7": (40, 30),
       "L1": (22, 22), "L2": (34, 14), "D1": (44, 12), "R1": (20, 30), "R2": (24, 32), "R3": (46, 26)}
# the board names nets the way KiCad does; the analyzer has its own names for unnamed and sheet-local nets
BOARD_NET = {"__unnamed_50": "Net-(C3-Pad2)", "__unnamed_49": "Net-(U1-BOOT)", "__unnamed_59": "Net-(U1-FB)",
             "__unnamed_60": "Net-(D1-A)", "__unnamed_55": "Net-(U2-COMP)", "LED_RED+": "/power/LED_RED+",
             "LED_RED-": "/power/LED_RED-"}


def load():
    return json.loads(FIX.read_text(encoding="utf-8"))


def refs_of(sch):
    return {c["reference"] for c in sch["components"]}


def real_board(tmp, sch):
    board = testing.make_board(tmp, (60.0, 40.0), 2,
                               {"Power": {"track_width": 0.5, "nets": ["+24V", "+15V", "GND"]}})
    pads = {}
    for net, data in sch["nets"].items():
        for p in data["pins"]:
            if not p["component"].startswith("#"):
                pads.setdefault(p["component"], {})[p["pin_number"]] = BOARD_NET.get(net, net)
    for comp in sch["components"]:
        ref = comp["reference"]
        lib, name = comp["footprint"].split(":")
        testing.add_fp(board, ref, lib, name, POS[ref], nets=pads.get(ref, {}), locked=(ref == "J1"))
    return board


class RealShapeBlocksTest(unittest.TestCase):
    def test_blocks_do_not_crash_and_kinds_are_derived(self):                 # C1 (was TypeError) + C2
        sch = load()
        blocks = {b.id: b for b in find_blocks(sch, refs_of(sch), rail_nets(sch))}
        self.assertEqual(blocks["U1"].kind, "buck")                              # power_dissipation.sub_topology
        self.assertEqual(blocks["U2"].kind, "boost")                             # inductor on the input rail
        self.assertTrue({"C3", "L1", "R1", "R2"} <= set(blocks["U1"].members))   # dict neighbor_components
        self.assertTrue({"C1", "C2"} <= set(blocks["U1"].members))               # input rail of the regulator
        self.assertTrue({"D1", "L2", "C6"} <= set(blocks["U2"].members))         # boost output cap is a loop part
        members = [m for b in blocks.values() for m in [b.anchor, *b.members]]
        self.assertEqual(sorted(members), sorted(refs_of(sch)))

    def test_reg_kind_sources(self):
        sch = load()
        u1, u2 = (next(f for f in sch["findings"] if f.get("ref") == r) for r in ("U1", "U2"))
        self.assertEqual(reg_kind(u1, sch), "buck")
        self.assertEqual(reg_kind(u2, sch), "boost")
        no_sub = copy.deepcopy(u1)
        del no_sub["power_dissipation"]
        self.assertEqual(reg_kind(no_sub, sch), "buck")                          # inductor on the output rail
        sub = copy.deepcopy(u2)
        sub["power_dissipation"] = {"topology": "switching", "sub_topology": "buck"}
        self.assertEqual(reg_kind(sub, sch), "buck")                             # sub_topology wins
        as_dict = copy.deepcopy(u2)
        as_dict["inductor"] = {"ref": "L2", "value": "22uH"}
        self.assertEqual(reg_kind(as_dict, sch), "boost")
        lost = copy.deepcopy(u2)
        lost["input_rail"] = None
        self.assertIsNone(reg_kind(lost, sch))                                   # cannot tell
        self.assertEqual(reg_kind({"ref": "U9", "topology": "LDO"}, sch), "ldo")
        self.assertIsNone(reg_kind({"ref": "U9", "topology": "switching",
                                    "power_dissipation": {"sub_topology": "buck-boost"}}, sch))

    def test_loops_on_real_shape(self):
        sch = load()
        blocks = find_blocks(sch, refs_of(sch), rail_nets(sch))
        loops = {lp.block: lp for lp in find_loops(blocks, sch)}
        # sync buck: Cin+ (smallest input cap), VIN, PGND (preferred over AGND, which has the lower pin number), Cin-
        self.assertEqual(loops["U1"].pads, [("C1", "1"), ("U1", "3"), ("U1", "9"), ("C1", "2")])
        self.assertEqual(loops["U1"].sw_net, "__unnamed_50")
        self.assertEqual(loops["U2"].pads, [("U2", "4"), ("D1", "2"), ("D1", "1"), ("C6", "1"), ("C6", "2"),
                                            ("U2", "3")])
        self.assertEqual(loops_unknown(blocks, list(loops.values()), sch), [])

    def test_switching_regulator_of_unknown_kind_is_listed(self):
        sch = load()
        u2 = next(f for f in sch["findings"] if f.get("ref") == "U2")
        u2["input_rail"] = None
        blocks = find_blocks(sch, refs_of(sch), rail_nets(sch))
        self.assertEqual(next(b for b in blocks if b.id == "U2").kind, "ic")
        self.assertEqual(loops_unknown(blocks, find_loops(blocks, sch), sch), ["U2"])


class RealShapeBuildTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.sch = load()
        self.board = real_board(self.tmp, self.sch)
        self.layout = self.tmp / "proj" / "layout"
        self.layout.mkdir()

    def build(self, sch=None, rules=None):
        p = self.tmp / "sch.json"
        p.write_text(json.dumps(sch or self.sch), encoding="utf-8")
        if rules is not None:
            (self.layout / "board_rules.yaml").write_text(rules, encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = build_constraints.main([str(self.board), "--schematic-json", str(p), "--layout-dir",
                                         str(self.layout), "--out", str(self.layout / "constraints.yaml")])
        return rc, buf.getvalue()

    def test_build_maps_analyzer_nets_to_board_nets(self):
        rc, out = self.build()
        self.assertEqual(rc, 0, out)
        c = load_constraints(self.layout / "constraints.yaml")
        loops = {lp.block: lp for lp in c.loops}
        self.assertEqual(loops["U1"].sw_net, "Net-(C3-Pad2)")
        self.assertEqual(loops["U2"].sw_net, "Net-(D1-A)")
        self.assertEqual(c.loops_unknown, [])
        self.assertEqual({b.id: b.kind for b in c.blocks if b.id in ("U1", "U2")}, {"U1": "buck", "U2": "boost"})
        self.assertTrue({"+24V", "+15V"} <= {n.net for n in c.nets})

    def test_unknown_switching_regulator_reaches_constraints_and_summary(self):
        sch = copy.deepcopy(self.sch)
        next(f for f in sch["findings"] if f.get("ref") == "U2")["input_rail"] = None
        rc, out = self.build(sch)
        self.assertEqual(rc, 0, out)
        c = load_constraints(self.layout / "constraints.yaml")
        self.assertEqual(c.loops_unknown, ["U2"])
        self.assertIn("U2", out.split("Loop unknown", 1)[1].splitlines()[0])

    def test_kinds_override_and_user_loop(self):
        sch = copy.deepcopy(self.sch)
        next(f for f in sch["findings"] if f.get("ref") == "U2")["input_rail"] = None
        rules = ("kinds: {U2: boost}\n"
                 "loops:\n"
                 "  - {id: U1_hot, block: U1, pads: [C2.1, U1.8, U1.9, C2.2], sw_net: Net-(C3-Pad2), max_area_mm2: 12}\n")
        rc, out = self.build(sch, rules)
        self.assertEqual(rc, 0, out)
        c = load_constraints(self.layout / "constraints.yaml")
        self.assertEqual(next(b for b in c.blocks if b.id == "U2").kind, "boost")
        self.assertEqual(c.loops_unknown, [])
        u1 = [lp for lp in c.loops if lp.block == "U1"]
        self.assertEqual(len(u1), 1)                                               # the user loop replaces ours
        self.assertEqual((u1[0].id, u1[0].pads, u1[0].max_area_mm2, u1[0].source.kind),
                         ("U1_hot", [("C2", "1"), ("U1", "8"), ("U1", "9"), ("C2", "2")], 12.0, "user"))
        self.assertEqual(u1[0].max_sw_len_mm, 5)

    # ---- analyzer -> board net mapping never guesses (residual fix 1) --------------------------------------------
    def move_pin(self, sch, ref, num, to_net):
        for data in sch["nets"].values():
            data["pins"] = [p for p in data["pins"] if (p["component"], p["pin_number"]) != (ref, num)]
        sch["nets"].setdefault(to_net, {"name": to_net, "pins": []})["pins"].append(
            {"component": ref, "pin_number": num, "pin_name": "", "pin_type": "passive"})

    def test_split_analyzer_net_is_an_error(self):
        sch = copy.deepcopy(self.sch)
        self.move_pin(sch, "R1", "2", "__unnamed_50")                 # R1.2 sits on Net-(U1-FB) on the board
        rc, out = self.build(sch)
        self.assertEqual(rc, 1, out)
        self.assertFalse((self.layout / "constraints.yaml").exists())
        self.assertIn("analyzer net __unnamed_50 lands on 2 board nets", out)
        self.assertIn("Net-(C3-Pad2) (U1.1, U1.7, C3.2, L1.1)", out)
        self.assertIn("Net-(U1-FB) (R1.2)", out)

    def test_tied_analyzer_net_is_an_error_not_a_coin_toss(self):
        sch = copy.deepcopy(self.sch)
        sch["nets"]["TIE"] = {"name": "TIE", "pins": []}
        self.move_pin(sch, "J3", "1", "TIE")                          # board: CTRL_RED
        self.move_pin(sch, "R3", "1", "TIE")                          # board: /power/LED_RED-
        rc, out = self.build(sch)
        self.assertEqual(rc, 1, out)
        self.assertIn("analyzer net TIE lands on 2 board nets: /power/LED_RED- (R3.1); CTRL_RED (J3.1)", out)

    def test_merge_of_two_ruled_nets_is_an_error(self):
        sch = copy.deepcopy(self.sch)
        for num_ref in (("U2", "6"), ("C5", "1")):                    # both still on +15V on the board
            self.move_pin(sch, num_ref[0], num_ref[1], "+15V_B")
        next(f for f in sch["findings"] if f.get("ref") == "U2")["input_rail"] = "+15V_B"
        rc, out = self.build(sch)
        self.assertEqual(rc, 1, out)
        self.assertIn("analyzer nets +15V, +15V_B all map to board net +15V; rules depend on", out)
        self.assertIn("+15V_B (U2 input_rail)", out)
        self.assertIn("U1 output_rail", out)

    def test_merge_with_an_unruled_net_is_a_note(self):
        sch = copy.deepcopy(self.sch)
        self.move_pin(sch, "R1", "1", "VSENSE")                       # still +15V on the board, nothing uses it
        rc, out = self.build(sch)
        self.assertEqual(rc, 0, out)
        self.assertIn("analyzer nets +15V, VSENSE all map to board net +15V (merged)", out)

    def test_unmapped_net_with_a_rule_is_an_error_and_without_one_a_note(self):
        sch = copy.deepcopy(self.sch)
        sch["components"].append({"reference": "U9", "value": "LDO", "type": "ic", "footprint": "x:y"})
        sch["nets"]["+12V"] = {"name": "+12V", "pins": [
            {"component": "U9", "pin_number": "1", "pin_name": "VOUT", "pin_type": "power_out"}]}
        rc, out = self.build(sch)
        self.assertEqual(rc, 1, out)
        self.assertIn("analyzer net +12V is on no board pad, but these rules depend on it: net rule (power rail)", out)
        sch["nets"]["SPARE"] = sch["nets"].pop("+12V")
        rc, out = self.build(sch)
        self.assertEqual(rc, 0, out)
        self.assertIn("analyzer net SPARE is on no board pad (no rule depends on it)", out)
        self.assertIn("U9.1 (U9 is not on the board)", out)

    def test_bad_kind_and_bad_loop_entries(self):
        rc, out = self.build(rules="kinds: {U7: buck}\n")
        self.assertEqual(rc, 1, out)
        self.assertIn("U7", out)
        rc, out = self.build(rules="kinds: {U1: flyback}\n")
        self.assertEqual(rc, 1, out)
        self.assertIn("flyback", out)
        rc, out = self.build(rules="loops:\n  - {id: X, block: U1, pads: [C2-1, U1.8, U1.9]}\n")
        self.assertEqual(rc, 2, out)
        self.assertIn("C2-1", out)
        rc, out = self.build(rules="loops:\n  - {id: X, block: U1, pads: [C2.1, U1.8, U1.77]}\n")
        self.assertEqual(rc, 1, out)
        self.assertIn("U1.77", out)


if __name__ == "__main__":
    unittest.main()
