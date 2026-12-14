import _paths  # noqa: F401
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

from blocks import find_blocks, rail_nets
from flow import flow_order
from pcbkit import testing

FIX = Path(__file__).resolve().parent / "fixtures"


def refs_of(sch):
    return {c["reference"] for c in sch["components"]}


class BlocksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        _board, path = testing.boost_fixture(cls.tmp.name)
        cls.sch = json.loads(Path(path).read_text(encoding="utf-8"))
        cls.refs = refs_of(cls.sch)
        cls.sch2 = json.loads((FIX / "two_cells_sch.json").read_text(encoding="utf-8"))
        cls.refs2 = refs_of(cls.sch2)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_boost_block_holds_its_loop_parts(self):
        blocks = find_blocks(self.sch, self.refs, rail_nets(self.sch))
        u1 = next(b for b in blocks if b.anchor == "U1")
        self.assertEqual(u1.kind, "boost")
        self.assertEqual(u1.id, "U1")
        self.assertEqual(u1.source.kind, "heuristic")
        self.assertTrue({"L1", "D1", "C1", "C2", "R1", "R2", "C3"} <= set(u1.members))

    def test_every_part_in_exactly_one_block(self):
        members = [m for b in find_blocks(self.sch, self.refs, rail_nets(self.sch))
                   for m in [b.anchor, *b.members]]
        self.assertEqual(sorted(members), sorted(self.refs))

    def test_two_cells_share_nothing(self):
        blocks = find_blocks(self.sch2, self.refs2, rail_nets(self.sch2))
        self.assertEqual(len([b for b in blocks if b.kind == "boost"]), 2)
        b1 = next(b for b in blocks if b.anchor == "U1")
        b3 = next(b for b in blocks if b.anchor == "U3")
        self.assertEqual(set(b1.members), {"L1", "D1", "C1", "C2", "R1", "R2", "C3"})
        self.assertEqual(set(b3.members), {"L2", "D2", "C4", "C5", "R3", "R4", "C6"})
        members = [m for b in blocks for m in [b.anchor, *b.members]]
        self.assertEqual(sorted(members), sorted(self.refs2))

    def test_rail_nets(self):
        rails = rail_nets(self.sch)
        self.assertTrue({"GND", "VIN", "VOUT"} <= rails)
        self.assertFalse({"SW", "FB"} & rails)

    def test_unconnected_part_goes_to_misc(self):
        sch = json.loads(json.dumps(self.sch))
        sch["components"] += [{"reference": "R9", "type": "resistor"},
                              {"reference": "R8", "type": "resistor"}]
        refs = self.refs | {"R8", "R9"}
        blocks = find_blocks(sch, refs, rail_nets(sch))
        misc = [b for b in blocks if b.kind == "misc"]
        self.assertEqual(len(misc), 1)
        self.assertEqual((misc[0].id, misc[0].anchor, misc[0].members), ("misc", "R8", ["R9"]))
        self.assertFalse([b for b in find_blocks(self.sch, self.refs, rail_nets(self.sch))
                          if b.kind == "misc"])

    def test_rail_and_ground_match_after_hierarchical_prefix(self):
        sch = {"components": [], "nets": {"/power/+15V": {"pins": []}, "/power/GND": {"pins": []},
                                          "/power/SW": {"pins": []}}}
        self.assertEqual(rail_nets(sch), {"/power/+15V", "/power/GND"})

    def test_missing_optional_keys(self):
        sch = {"components": [{"reference": "U1", "type": "ic"}, {"reference": "R1", "type": "resistor"}],
               "nets": {}}
        blocks = find_blocks(sch, {"U1", "R1"}, set())
        self.assertEqual(sorted(b.id for b in blocks), ["U1", "misc"])
    def test_rail_cap_on_rail_consumed_by_u2_goes_to_u2(self):
        sch = json.loads(json.dumps(self.sch))
        sch["components"].append({"reference": "C9", "type": "capacitor"})
        sch["nets"]["VOUT"]["pins"].append({"component": "C9", "pin_number": "1", "pin_type": "passive"})
        sch["nets"]["GND"]["pins"].append({"component": "C9", "pin_number": "2", "pin_type": "passive"})
        blocks = find_blocks(sch, self.refs | {"C9"}, rail_nets(sch))
        by = {b.id: b for b in blocks}
        self.assertIn("C9", by["U2"].members)
        self.assertNotIn("C9", by["U1"].members)
        self.assertIn("C3", by["U1"].members)

    def test_rail_only_round_robin_without_findings(self):
        sch = json.loads(json.dumps(self.sch2))
        sch["findings"] = [f for f in sch["findings"] if f["detector"] != "decoupling"]
        blocks = find_blocks(sch, self.refs2, rail_nets(sch))
        by = {b.id: b for b in blocks}
        self.assertIn("C3", by["U1"].members)
        self.assertIn("C6", by["U3"].members)
        self.assertEqual(by["U1"].source.ref, "heuristic: rail-only part")


class FlowTest(unittest.TestCase):
    def test_flow_input_before_converter_before_mcu(self):
        with tempfile.TemporaryDirectory() as tmp:
            _b, path = testing.boost_fixture(tmp)
            sch = json.loads(Path(path).read_text(encoding="utf-8"))
        blocks = find_blocks(sch, refs_of(sch), rail_nets(sch))
        order = flow_order(blocks, sch)
        self.assertLess(order.index("J1"), order.index("U1"))
        self.assertLess(order.index("U1"), order.index("U2"))
        self.assertEqual(sorted(order), sorted(b.id for b in blocks))

    def test_two_cells_flow(self):
        sch = json.loads((FIX / "two_cells_sch.json").read_text(encoding="utf-8"))
        blocks = find_blocks(sch, refs_of(sch), rail_nets(sch))
        order = flow_order(blocks, sch)
        self.assertEqual(order[0], "J1")
        self.assertEqual(sorted(order), ["J1", "U1", "U3"])


if __name__ == "__main__":
    unittest.main()

