import _paths  # noqa: F401
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

import board_rules
import build_constraints
from pcbkit import testing
from pcbkit.constraints import load_constraints, validate


def run_build(board, sch_path, layout_dir, out=None):
    out = out or Path(layout_dir) / "constraints.yaml"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = build_constraints.main([str(board), "--schematic-json", str(sch_path),
                                     "--layout-dir", str(layout_dir), "--out", str(out)])
    return buf.getvalue(), rc


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.board, self.sch = testing.boost_fixture(self.tmp.name)
        self.layout = Path(self.tmp.name) / "proj" / "layout"
        self.layout.mkdir()
        self.refs = {"U1", "L1", "D1", "C1", "C2", "C3", "R1", "R2", "U2", "J1"}
        self.nets = {"SW", "GND", "FB", "VIN", "VOUT", "SIG_A", "SIG_B", "SIG_C", "SIG_D"}

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        (self.layout / name).write_text(text, encoding="utf-8")

    def test_build_writes_valid_file_and_lists_tbd(self):   # Review Focus 5
        self.write("board_rules.yaml", "currents:\n  VOUT: 1.5\n")
        out, rc = run_build(self.board, self.sch, self.layout)
        self.assertEqual(rc, 0, out)
        self.assertIn("TBD", out)
        self.assertIn("VIN", out.split("TBD", 1)[1])
        c = load_constraints(self.layout / "constraints.yaml")
        self.assertEqual(validate(c, self.refs, self.nets), [])
        self.assertEqual(c.tbd, ["VIN"])
        vout = next(n for n in c.nets if n.net == "VOUT")
        self.assertAlmostEqual(vout.min_width_mm, 0.525, delta=0.005)
        self.assertIn("J1", c.fixed)                          # locked on the board
        self.assertEqual(len(c.loops), 1)
        self.assertEqual(c.flow.index("J1") < c.flow.index("U1"), True)

    def test_missing_rule_files_are_empty(self):
        out, rc = run_build(self.board, self.sch, self.layout)
        self.assertEqual(rc, 0, out)
        c = load_constraints(self.layout / "constraints.yaml")
        self.assertEqual(sorted(c.tbd), ["VIN", "VOUT"])
        # net-class width of the Power class is the floor
        self.assertEqual(next(n for n in c.nets if n.net == "VIN").min_width_mm, 0.5)

    def test_datasheet_rule_overrides_heuristic(self):
        self.write("datasheet_rules.yaml",
                   "- kind: keep_near\n  ref: C3\n  to_ref: U1\n  to_pad: '5'\n  max_mm: 1.0\n"
                   "  source: TPS61023 datasheet p.18\n"
                   "- kind: loop_target\n  block: U1\n  max_area_mm2: 12\n"
                   "  source: TPS61023 datasheet p.18\n"
                   "- kind: heat_copper\n  ref: U1\n  pad: '2'\n  min_area_mm2: 40\n  vias: 4\n"
                   "  source: TPS61023 datasheet p.19\n")
        out, rc = run_build(self.board, self.sch, self.layout)
        self.assertEqual(rc, 0, out)
        c = load_constraints(self.layout / "constraints.yaml")
        ks = [k for k in c.keep_near if k.ref == "C3"]
        self.assertEqual(len(ks), 1)
        self.assertEqual((ks[0].max_mm, ks[0].source.kind), (1.0, "datasheet"))
        self.assertEqual(ks[0].source.ref, "TPS61023 datasheet p.18")
        self.assertEqual(c.loops[0].max_area_mm2, 12)
        self.assertEqual(c.loops[0].source.kind, "datasheet")
        self.assertEqual([(h.ref, h.vias) for h in c.heat], [("U1", 4)])
        self.assertIn("datasheet rules applied: 3", out)

    def test_bad_datasheet_entries_are_skipped_and_listed(self):
        self.write("datasheet_rules.yaml",
                   "- kind: keep_near\n  ref: C3\n  to_ref: U1\n  to_pad: '5'\n  max_mm: 1.0\n"
                   "  source: X datasheet p.1\n"
                   "- kind: keep_near\n  ref: C99\n  to_ref: U1\n  to_pad: '5'\n  max_mm: 1.0\n"
                   "  source: X datasheet p.1\n"
                   "- kind: keep_near\n  ref: C3\n  to_ref: U1\n  to_pad: '9'\n  max_mm: 1.0\n"
                   "  source: X datasheet p.1\n"
                   "- kind: keep_near\n  ref: C3\n  to_ref: U1\n  to_pad: '5'\n  max_mm: 1.0\n")
        out, rc = run_build(self.board, self.sch, self.layout)
        self.assertEqual(rc, 0, out)
        self.assertIn("datasheet rules applied: 1, skipped: 3", out)
        self.assertIn("SKIPPED", out)
        self.assertIn("C99", out)
        self.assertIn("pad 9", out)
        self.assertIn("no source", out)
        c = load_constraints(self.layout / "constraints.yaml")
        self.assertEqual([k.source.kind for k in c.keep_near if k.ref == "C3"], ["datasheet"])

    def test_malformed_yaml_exits_2_naming_the_file(self):
        self.write("board_rules.yaml", "currents: {VOUT: [1\n")
        out, rc = run_build(self.board, self.sch, self.layout)
        self.assertEqual(rc, 2)
        self.assertIn("board_rules.yaml", out)
        self.assertFalse((self.layout / "constraints.yaml").exists())
        self.write("board_rules.yaml", "")
        self.write("datasheet_rules.yaml", "- kind: [\n")
        out, rc = run_build(self.board, self.sch, self.layout)
        self.assertEqual(rc, 2)
        self.assertIn("datasheet_rules.yaml", out)

    def test_wrong_typed_current_exits_2(self):
        self.write("board_rules.yaml", "currents:\n  VOUT: [1, 2]\n")
        out, rc = run_build(self.board, self.sch, self.layout)
        self.assertEqual(rc, 2)
        self.assertIn("VOUT", out)

    def test_existing_constraints_are_backed_up(self):
        run_build(self.board, self.sch, self.layout)
        path = self.layout / "constraints.yaml"
        path.write_text(path.read_text(encoding="utf-8") + "# hand edit\n", encoding="utf-8")
        out, rc = run_build(self.board, self.sch, self.layout)
        self.assertEqual(rc, 0, out)
        self.assertIn("constraints.yaml.bak", out)
        self.assertIn("# hand edit", (self.layout / "constraints.yaml.bak").read_text(encoding="utf-8"))
        self.assertNotIn("# hand edit", path.read_text(encoding="utf-8"))

    def test_pour_on_missing_layer_and_bad_side_are_fatal(self):
        self.write("board_rules.yaml", "pours:\n  - {net: GND, layers: [In1.Cu]}\nsides: {U2: top}\n")
        out, rc = run_build(self.board, self.sch, self.layout)
        self.assertEqual(rc, 1)
        self.assertIn("In1.Cu", out)
        self.assertIn("F or B", out)

    def test_stale_board_rules_fail_validation(self):
        self.write("board_rules.yaml", "currents:\n  NOPE: 1.0\nfixed: [Q9]\n")
        out, rc = run_build(self.board, self.sch, self.layout)
        self.assertEqual(rc, 1)
        self.assertIn("NOPE", out)
        self.assertIn("Q9", out)

    def test_user_rules_pours_layers_sides(self):
        self.write("board_rules.yaml",
                   "currents: {VOUT: 1.5}\nsides: {U2: B}\nsensitive: [U1]\nfixed: [U2]\n"
                   "layers:\n  - {layer: F.Cu, no_tracks: false, forbidden_netclasses: [Power]}\n"
                   "pours:\n  - {net: GND, layers: [B.Cu], feeds_blocks: [U1]}\n")
        out, rc = run_build(self.board, self.sch, self.layout)
        self.assertEqual(rc, 0, out)
        c = load_constraints(self.layout / "constraints.yaml")
        self.assertEqual(next(b for b in c.blocks if b.id == "U2").side, "B")
        self.assertEqual(c.fixed, ["J1", "U2"])
        self.assertEqual((c.pours[0].net, c.pours[0].layers, c.pours[0].source.kind),
                         ("GND", ["B.Cu"], "user"))
        self.assertEqual(c.layers[0].forbidden_netclasses, ["Power"])
        self.assertTrue(next(n for n in c.nets if n.net == "VOUT").current_a == 1.5)


class BoardRulesTest(unittest.TestCase):
    def test_missing_file_is_empty(self):
        r = board_rules.load(Path("does-not-exist.yaml"))
        self.assertEqual((r["currents"], r["layers"], r["pours"], r["sides"], r["sensitive"], r["fixed"]),
                         ({}, [], [], {}, [], []))

    def test_pour_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.yaml"
            p.write_text("pours:\n  - {net: GND, layers: [In1.Cu]}\n", encoding="utf-8")
            (pour,) = board_rules.load(p)["pours"]
        self.assertEqual((pour.min_neck_mm, pour.one_piece, pour.priority, pour.feeds_blocks),
                         (1.0, True, 0, []))
        self.assertIsNone(pour.one_piece_layers)
        self.assertTrue(pour.one_piece_on("In1.Cu"))

    def test_one_piece_layers(self):                                     # pcb-route ruling R28 (laemp GND)
        from pcbkit import constraints as cons
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.yaml"
            p.write_text("pours:\n  - {net: GND, layers: [F.Cu, In1.Cu, B.Cu], one_piece_layers: [In1.Cu]}\n",
                         encoding="utf-8")
            (pour,) = board_rules.load(p)["pours"]
            self.assertEqual(pour.one_piece_layers, ["In1.Cu"])
            self.assertEqual([pour.one_piece_on(l) for l in ("F.Cu", "In1.Cu", "B.Cu")], [False, True, False])
            out = Path(d) / "c.yaml"
            cons.save_constraints(cons.Constraints(board="b", pours=[pour]), out)
            (back,) = cons.load_constraints(out).pours
            self.assertEqual(back.one_piece_layers, ["In1.Cu"])
            pour.one_piece_layers = ["In2.Cu"]                               # not one of the pour's layers
            errs = cons.validate(cons.Constraints(board="b", pours=[pour]), set(), {"GND"})
            self.assertTrue(any("one_piece_layers names In2.Cu" in e for e in errs), errs)
            pour.one_piece_layers = None                                     # unset: not written, old shape kept
            cons.save_constraints(cons.Constraints(board="b", pours=[pour]), out)
            self.assertNotIn("one_piece_layers", out.read_text(encoding="utf-8"))


class StackTest(unittest.TestCase):
    TEXT = ('(kicad_pcb (stackup (layer "F.Cu" (type "copper") (thickness 0.035)) '
            '(layer "dielectric 1" (type "core") (thickness 1.0)) '
            '(layer "In1.Cu" (type "copper") (thickness 0.0175)) '
            '(layer "B.Cu" (type "copper") (thickness 0.035))) (other))')

    def test_stack_from_text(self):
        self.assertEqual(build_constraints.stack_from_text(self.TEXT),
                         {"F.Cu": 35.0, "In1.Cu": 17.5, "B.Cu": 35.0})

    def test_no_stackup(self):
        self.assertIsNone(build_constraints.stack_from_text("(kicad_pcb (other))"))

    def test_default_thickness(self):
        self.assertEqual(build_constraints.default_stack(["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]),
                         {"F.Cu": 35.0, "In1.Cu": 15.0, "In2.Cu": 15.0, "B.Cu": 35.0})


if __name__ == "__main__":
    unittest.main()
