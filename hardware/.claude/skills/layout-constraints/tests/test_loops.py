import _paths  # noqa: F401
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

from blocks import find_blocks, rail_nets
from loops import find_loops, loops_unknown
from pcbkit import testing


def refs_of(sch):
    return {c["reference"] for c in sch["components"]}


def rename_pin(sch, ref, old, new):
    sch = json.loads(json.dumps(sch))
    for net in sch["nets"].values():
        for p in net["pins"]:
            if p["component"] == ref and p["pin_name"] == old:
                p["pin_name"] = new
    return sch


class LoopsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        _board, path = testing.boost_fixture(cls.tmp.name)
        cls.sch = json.loads(Path(path).read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def blocks(self, sch):
        return find_blocks(sch, refs_of(sch), rail_nets(sch))

    def test_boost_loop_order(self):
        (loop,) = find_loops(self.blocks(self.sch), self.sch)
        self.assertEqual([r for r, _ in loop.pads], ["U1", "D1", "D1", "C2", "C2", "U1"])
        # SW pad, diode anode (on SW), diode cathode, Cout+ (on VOUT), Cout- (GND), IC GND
        self.assertEqual([p for _, p in loop.pads], ["1", "2", "1", "1", "2", "2"])
        self.assertEqual(loop.sw_net, "SW")
        self.assertEqual(loop.max_area_mm2, 30)
        self.assertEqual(loop.max_sw_len_mm, 5)
        self.assertEqual(loop.block, "U1")
        self.assertEqual(loop.source.kind, "heuristic")

    def test_loop_unknown_when_sw_pin_missing(self):
        sch = rename_pin(self.sch, "U1", "SW", "P5")
        blocks = self.blocks(sch)
        self.assertEqual(find_loops(blocks, sch), [])
        self.assertEqual(loops_unknown(blocks, []), ["U1"])

    def test_sync_boost_without_diode(self):
        sch = json.loads(json.dumps(self.sch))
        sch["components"] = [c for c in sch["components"] if c["reference"] != "D1"]
        for net in sch["nets"].values():
            net["pins"] = [p for p in net["pins"] if p["component"] != "D1"]
        sch["nets"]["VOUT"]["pins"].append(
            {"component": "U1", "pin_number": "6", "pin_name": "VOUT", "pin_type": "power_out"})
        (loop,) = find_loops(self.blocks(sch), sch)
        self.assertEqual(loop.pads, [("U1", "1"), ("U1", "6"), ("C2", "1"), ("C2", "2"), ("U1", "2")])

    def test_buck_async_and_sync(self):
        sch = json.loads(json.dumps(self.sch))
        sch["findings"][0]["topology"] = "buck"
        sch["findings"][0]["input_rail"], sch["findings"][0]["output_rail"] = "VIN", "VOUT"
        # D1 becomes the freewheel diode: cathode (pad 1) on SW, anode (pad 2) on GND
        for net in sch["nets"].values():
            for p in net["pins"]:
                if p["component"] == "D1":
                    p["pin_name"] = "A" if p["pin_number"] == "2" else "K"
        sch["nets"]["VOUT"]["pins"] = [p for p in sch["nets"]["VOUT"]["pins"] if p["component"] != "D1"]
        sch["nets"]["SW"]["pins"] = [p for p in sch["nets"]["SW"]["pins"] if p["component"] != "D1"]
        sch["nets"]["SW"]["pins"].append({"component": "D1", "pin_number": "1", "pin_name": "K",
                                          "pin_type": "passive"})
        sch["nets"]["GND"]["pins"].append({"component": "D1", "pin_number": "2", "pin_name": "A",
                                           "pin_type": "passive"})
        blocks = self.blocks(sch)
        self.assertEqual(next(b for b in blocks if b.id == "U1").kind, "buck")
        (loop,) = find_loops(blocks, sch)
        # Cin = smallest cap on VIN among block members: C3 (100nF) beats C1 (10uF)
        self.assertEqual(loop.pads, [("C3", "1"), ("U1", "5"), ("U1", "1"), ("D1", "1"),
                                     ("D1", "2"), ("C3", "2")])
        # synchronous: no diode
        sync = json.loads(json.dumps(sch))
        sync["components"] = [c for c in sync["components"] if c["reference"] != "D1"]
        for net in sync["nets"].values():
            net["pins"] = [p for p in net["pins"] if p["component"] != "D1"]
        (loop,) = find_loops(self.blocks(sync), sync)
        self.assertEqual(loop.pads, [("C3", "1"), ("U1", "5"), ("U1", "2"), ("C3", "2")])
        self.assertEqual(loop.sw_net, "SW")


if __name__ == "__main__":
    unittest.main()
