import _paths  # noqa: F401
import json
import tempfile
import unittest
from pathlib import Path

import pcbnew

from pcbkit import testing


class TestingFixtureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_boost_fixture_loads_with_nets_and_lock(self):
        board_path, sch = testing.boost_fixture(self.tmp)
        b = pcbnew.LoadBoard(str(board_path))
        refs = {f.GetReference(): f for f in b.GetFootprints()}
        self.assertTrue({"U1", "L1", "D1", "C1", "C2", "C3", "R1", "R2", "U2", "J1"} <= set(refs))
        self.assertTrue(refs["J1"].IsLocked())
        self.assertEqual(refs["L1"].FindPadByNumber("1").GetNetname(), "VIN")
        self.assertIn("SW", json.loads(sch.read_text())["nets"])

    def test_boost_fixture_schematic_shape_and_four_layers(self):
        board_path, sch = testing.boost_fixture(self.tmp, layers=4)
        self.assertEqual(pcbnew.LoadBoard(str(board_path)).GetCopperLayerCount(), 4)
        d = json.loads(sch.read_text())
        self.assertEqual({"reference", "value", "footprint", "type"}, set(d["components"][0]))
        pin = d["nets"]["SW"]["pins"][0]
        self.assertEqual({"component", "pin_number", "pin_name", "pin_type"}, set(pin))
        reg = [f for f in d["findings"] if f["detector"] == "power_regulators"][0]
        self.assertEqual((reg["topology"], reg["ic"], reg["inductor"]), ("boost", "U1", {"reference": "L1"}))
        self.assertTrue(d["subcircuits"][0]["center_ic"])

    def test_netclass_widths_are_read_by_rc_common_format(self):
        board = testing.make_board(self.tmp, netclasses={"Power": {"track_width": 0.5, "clearance": 0.25, "nets": ["VIN"]}})
        pro = json.loads(board.with_suffix(".kicad_pro").read_text())
        cls = {c["name"]: c for c in pro["net_settings"]["classes"]}
        self.assertEqual(cls["Power"]["track_width"], 0.5)
        self.assertIn("Default", cls)
        self.assertEqual(pro["net_settings"]["netclass_patterns"], [{"netclass": "Power", "pattern": "VIN"}])
        testing.add_fp(board, "R1", "Resistor_SMD", "R_0603_1608Metric", (10, 10), nets={"1": "VIN", "2": "GND"})
        pro2 = json.loads(board.with_suffix(".kicad_pro").read_text())   # board edits must not drop the net classes
        self.assertIn("Power", {c["name"] for c in pro2["net_settings"]["classes"]})

    def test_helpers_track_zone_shoelace(self):
        board = testing.make_board(self.tmp)
        testing.add_fp(board, "R1", "Resistor_SMD", "R_0603_1608Metric", (10, 10), rot=90, side="B", nets={"1": "A"})
        testing.add_track(board, "A", [(10, 10), (20, 10), (20, 20)], 0.3)
        testing.add_zone(board, "GND", "F.Cu", (5, 5, 15, 15))
        testing.add_zone(board, "", "F.Cu", (30, 30, 40, 40), rule_area=True)
        b = pcbnew.LoadBoard(str(board))
        self.assertEqual(len(list(b.Tracks())), 2)
        self.assertEqual(sorted(z.GetIsRuleArea() for z in b.Zones()), [False, True])
        fp = b.FindFootprintByReference("R1")
        self.assertEqual(fp.GetLayer(), pcbnew.B_Cu)
        self.assertAlmostEqual(abs(testing.shoelace([(0, 0), (4, 0), (4, 3), (0, 3)])), 12.0)


if __name__ == "__main__":
    unittest.main()