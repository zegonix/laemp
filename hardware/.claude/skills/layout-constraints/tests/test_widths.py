import _paths  # noqa: F401
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

from widths import net_rules
from pcbkit import testing
from pcbkit.ipc import SOURCE_TEXT


class WidthsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        _board, path = testing.boost_fixture(cls.tmp.name)
        cls.sch = json.loads(Path(path).read_text(encoding="utf-8"))
        cls.stack = {"F.Cu": 35, "In2.Cu": 15, "B.Cu": 35}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_width_uses_thinnest_allowed_copper_and_class_floor(self):
        rules = {r.net: r for r in net_rules(
            self.sch, self.stack, {"VOUT": 1.5, "FB": None}, {"VOUT": 0.2, "FB": 0.2})}
        self.assertAlmostEqual(rules["VOUT"].min_width_mm, 0.525, delta=0.005)
        self.assertEqual(rules["VOUT"].layers_allowed, ["F.Cu", "B.Cu"])
        self.assertEqual(rules["VOUT"].source.kind, "standard")
        self.assertEqual(rules["VOUT"].source.ref, SOURCE_TEXT)
        self.assertIsNone(rules["FB"].current_a)
        self.assertEqual(rules["FB"].min_width_mm, 0.2)
        self.assertEqual(rules["FB"].source.kind, "heuristic")

    def test_small_current_may_use_inner_copper(self):
        (r,) = [r for r in net_rules(self.sch, self.stack, {"SIG_A": 0.36}, {"SIG_A": 0.2})
                if r.net == "SIG_A"]
        self.assertAlmostEqual(r.min_width_mm, 0.446, delta=0.005)
        self.assertIsNone(r.layers_allowed)

    def test_class_width_is_a_floor(self):
        rules = {r.net: r for r in net_rules(self.sch, self.stack, {"VOUT": 0.1}, {"VOUT": 0.5})}
        self.assertEqual(rules["VOUT"].min_width_mm, 0.5)

    def test_power_nets_without_current_are_tbd_and_ground_is_skipped(self):
        rules = {r.net: r for r in net_rules(self.sch, self.stack, {"VOUT": 1.5}, {"VIN": 0.5})}
        self.assertEqual(set(rules), {"VIN", "VOUT"})      # rails minus GND
        self.assertIsNone(rules["VIN"].current_a)
        self.assertEqual(rules["VIN"].min_width_mm, 0.5)    # net-class width

    def test_two_layer_board_has_outer_only(self):
        rules = {r.net: r for r in net_rules(self.sch, {"F.Cu": 35, "B.Cu": 35}, {"VOUT": 2.2}, {})}
        self.assertAlmostEqual(rules["VOUT"].min_width_mm, 0.891, delta=0.005)


if __name__ == "__main__":
    unittest.main()
